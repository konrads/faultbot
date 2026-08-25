"""Stage source at a specific revision, so the agent reads what is running.

Not an agent tool — the agent reads the staged tree with the built-in Read/Grep and runs its own
`git diff` through Bash. This is the bot putting the right revision in front of it.

Bare mirrors are shared and cheap to refresh; a worktree per investigation is near-instant, isolated, and
shares the mirror's object store. Cleanup is a worktree removal, not a directory full of git objects.
"""

from __future__ import annotations

import asyncio
import logging
import os
import shutil
from datetime import datetime
from pathlib import Path

log = logging.getLogger(__name__)

MIRRORS = Path(os.getenv("MIRRORS", "/tmp/faultbot/mirrors"))
WORKTREES = Path(os.getenv("WORKTREES", "/tmp/faultbot/worktrees"))

# Concurrent investigations share mirrors — their dependency walks overlap —
# and two clones of the same url at once leave both of them failed, while two
# fetches race for the same ref locks. One at a time per repo.
_MIRROR_LOCKS: dict[str, asyncio.Lock] = {}


async def _git(cwd: Path | None, *args: str) -> tuple[int, str]:
    p = await asyncio.create_subprocess_exec(
        "git",
        *(["-C", str(cwd)] if cwd else []),
        *args,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    out, _ = await p.communicate()
    # communicate() waits, so returncode is set; -1 rather than 0 if it is not,
    # because an unknown outcome must never read as success.
    code = p.returncode if p.returncode is not None else -1
    return code, out.decode("utf-8", "replace")


async def clone_mirror(url: str) -> Path:
    """A bare clone of `url`, created on first use and refreshed after."""
    path = MIRRORS / (url.rstrip("/").split("/")[-1].removesuffix(".git"))
    async with _MIRROR_LOCKS.setdefault(url, asyncio.Lock()):
        if path.exists():
            await _git(path, "fetch", "--prune", "origin", "+refs/*:refs/*")
        else:
            MIRRORS.mkdir(parents=True, exist_ok=True)
            rc, out = await _git(None, "clone", "--mirror", url, str(path))
            if rc != 0:
                raise RuntimeError(f"mirror clone failed for {url}: {out}")
    return path


async def checkout(repos: dict[str, str], tag: str) -> Path:
    """repos: {url: commit or ""} -> one directory holding a subdir per repo.

    A single cwd with every relevant service in it is what lets the agent follow a call across a service
    boundary.
    """
    root = WORKTREES / tag
    root.mkdir(parents=True, exist_ok=True)
    lines = ["# Source for this investigation", ""]

    for url, commit in repos.items():
        m = await clone_mirror(url)
        dest = root / m.name
        if dest.exists():
            continue
        rc, out = await _git(m, "worktree", "add", "--detach", str(dest), commit or "HEAD")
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
        lines.append(f"- `{m.name}/` — {url} {where}")

    lines += ["", "This tree is read-only. Do not modify anything."]
    (root / "SOURCES.md").write_text("\n".join(lines))
    return root


async def rev_at(url: str, when: datetime) -> str:
    """The newest commit at or before `when`. Blank if there is none."""
    m = await clone_mirror(url)
    rc, out = await _git(m, "rev-list", "-1", f"--before={when.isoformat()}", "HEAD")
    return out.strip() if rc == 0 else ""


async def show(url: str, rev: str, path: str) -> str:
    """One file's contents at one revision."""
    m = await clone_mirror(url)
    rc, out = await _git(m, "show", f"{rev}:{path}")
    if rc != 0:
        raise RuntimeError(f"{path} not found at {rev[:8]}: {out.strip()[:200]}")
    return out


async def history(url: str, path: str, since: datetime, until: datetime) -> list[dict]:
    """Commits touching `path` in a time range, newest first."""
    m = await clone_mirror(url)
    rc, out = await _git(
        m,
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


async def release(tag: str) -> None:
    root = WORKTREES / tag
    if not root.exists():
        return
    for d in root.iterdir():
        if (d / ".git").exists():
            await _git(d, "worktree", "remove", "--force", ".")
    shutil.rmtree(root, ignore_errors=True)
    for m in MIRRORS.iterdir():
        await _git(m, "worktree", "prune")
