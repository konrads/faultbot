"""Stage source at a specific revision, so the agent reads what is running.

Not an agent tool — the agent reads the staged tree with the built-in Read/Grep and runs its own
`git diff` through Bash. This is the bot putting the right revision in front of it.

Bare mirrors are shared and cheap to refresh; a worktree per investigation is near-instant, isolated, and
shares the mirror's object store. Cleanup is a worktree removal, not a directory full of git objects.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import shutil
from datetime import datetime
from pathlib import Path

from .services import repo_name

log = logging.getLogger(__name__)

MIRRORS = Path(os.getenv("MIRRORS", "/tmp/faultbot/mirrors"))
WORKTREES = Path(os.getenv("WORKTREES", "/tmp/faultbot/worktrees"))

# Concurrent investigations share mirrors — their dependency walks overlap —
# and two clones of the same url at once leave both of them failed, while two
# fetches race for the same ref locks. One at a time per repo; the dict is
# bounded by the number of repos ever staged, which is the number configured.
_MIRROR_LOCKS: dict[str, asyncio.Lock] = {}


async def _git(cwd: Path | None, *args: str) -> tuple[int, str]:
    process = await asyncio.create_subprocess_exec(
        "git",
        *(["-C", str(cwd)] if cwd else []),
        *args,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    out, _ = await process.communicate()
    # communicate() waits, so returncode is set; -1 rather than 0 if it is not,
    # because an unknown outcome must never read as success.
    code = process.returncode if process.returncode is not None else -1
    return code, out.decode("utf-8", "replace")


def _mirror_name(url: str) -> str:
    """Where a repo is mirrored on disk, unique to the whole url.

    The short name alone is not enough: `acme/api` and `other/api` would share
    a mirror, and the second checkout would find the directory already there
    and silently stage the first one's code. Mirrors are never shown to
    anyone, so a digest costs nothing here.
    """
    return f"{repo_name(url)}-{hashlib.sha1(url.encode()).hexdigest()[:8]}"


async def clone_mirror(url: str) -> Path:
    """A bare clone of `url`, created on first use and refreshed after."""
    path = MIRRORS / _mirror_name(url)
    async with _MIRROR_LOCKS.setdefault(url, asyncio.Lock()):
        if path.exists():
            await _git(path, "fetch", "--prune", "origin", "+refs/*:refs/*")
        else:
            MIRRORS.mkdir(parents=True, exist_ok=True)
            rc, out = await _git(None, "clone", "--mirror", url, str(path))
            if rc != 0:
                raise RuntimeError(f"mirror clone failed for {url}: {out}")
    return path


async def checkout(repos: dict[str, str], dirname: str) -> Path:
    """Stage every repo into one directory, each at the commit it maps to.

    A single cwd with every relevant service in it is what lets the agent follow a call across a service
    boundary. An empty commit means the branch tip, which `SOURCES.md` then flags as not the deployed
    revision.

    Raises if there is nothing to stage or if nothing could be staged: an empty tree must not be mistaken
    for a successful checkout.
    """
    if not repos:
        raise RuntimeError("no repos to stage — is services.toml configured?")

    root = WORKTREES / dirname
    root.mkdir(parents=True, exist_ok=True)
    lines = ["# Source for this investigation", ""]

    for url, commit in repos.items():
        mirror = await clone_mirror(url)
        dest = root / repo_name(url)
        if dest.exists():
            log.warning("two repos share the name %s; skipping %s", dest.name, url)
            continue
        rc, out = await _git(mirror, "worktree", "add", "--detach", str(dest), commit or "HEAD")
        if rc != 0:
            log.warning("worktree %s@%s failed: %s", url, commit or "HEAD", out)
            continue
        # The agent must know whether it is reading the deployed revision or
        # merely the tip of the branch — a file:line means different things.
        where = (
            f"@ {commit[:12]} (deployed)"
            if commit
            else "@ HEAD (NOT the deployed revision — no deployment record for this service)"
        )
        lines.append(f"- `{dest.name}/` — {url} {where}")

    if len(lines) == 2:
        raise RuntimeError(f"no source could be staged for {', '.join(repos)}")

    lines += ["", "This tree is read-only. Do not modify anything."]
    (root / "SOURCES.md").write_text("\n".join(lines))
    return root


async def rev_at(url: str, when: datetime) -> str:
    """The newest commit at or before `when`. Blank if there is none."""
    mirror = await clone_mirror(url)
    rc, out = await _git(mirror, "rev-list", "-1", f"--before={when.isoformat()}", "HEAD")
    return out.strip() if rc == 0 else ""


async def show(url: str, rev: str, path: str) -> str:
    """One file's contents at one revision."""
    mirror = await clone_mirror(url)
    rc, out = await _git(mirror, "show", f"{rev}:{path}")
    if rc != 0:
        raise RuntimeError(f"{path} not found at {rev[:8]}: {out.strip()[:200]}")
    return out


async def history(url: str, path: str, since: datetime, until: datetime) -> list[dict]:
    """Commits touching `path` in a time range, newest first."""
    mirror = await clone_mirror(url)
    rc, out = await _git(
        mirror,
        "log",
        f"--since={since.isoformat()}",
        f"--until={until.isoformat()}",
        "--format=%H%x00%aI%x00%an%x00%s",
        "--",
        path,
    )
    if rc != 0:
        return []
    rows = []
    for line in out.splitlines():
        parts = line.split("\0")
        if len(parts) == 4:
            rows.append(dict(zip(("sha", "at", "author", "subject"), parts, strict=True)))
    return rows


async def release(dirname: str) -> None:
    """Remove one investigation's trees, and tidy only the mirrors they used.

    Pruning every mirror would race with other investigations adding worktrees
    to those same mirrors, so each tree names its own: a worktree's `.git` is a
    file pointing back at the mirror that owns it.
    """
    root = WORKTREES / dirname
    if not root.exists():
        return

    mirrors = set()
    for tree in root.iterdir():
        pointer = tree / ".git"
        if not pointer.is_file():
            continue
        mirrors.add(_owner(pointer.read_text()))
        await _git(tree, "worktree", "remove", "--force", ".")

    shutil.rmtree(root, ignore_errors=True)
    for mirror in mirrors:
        if mirror:
            await _git(mirror, "worktree", "prune")


def _owner(pointer: str) -> Path | None:
    """The mirror a worktree belongs to, read from its `.git` pointer file."""
    prefix = "gitdir:"
    if not pointer.startswith(prefix):
        return None
    # .../<mirror>/worktrees/<name> -> .../<mirror>
    gitdir = Path(pointer[len(prefix) :].strip())
    return gitdir.parent.parent if gitdir.parent.name == "worktrees" else None
