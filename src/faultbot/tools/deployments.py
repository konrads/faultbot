"""What was deployed, read out of a deployments repo.

A GitOps repo is already an append-only, timestamped record of every release,
so no deploy API is needed: a commit touching a service is that service's
deploy, and the file at that commit says which revision went out.

The file is TOML, one table per service, and holds only what a deploy is:

    [block-ingestor]
    repo   = "git@github.com:acme/block-ingestor.git"
    commit = "4f2a1c9d3e..."

Everything is read as of the alert time. HEAD would show the state after any
rollback — code that was not running when the fault happened.
"""

from __future__ import annotations

import logging
import tomllib
from datetime import datetime, timedelta

from .. import alert, git
from ..config import settings
from ..services import Deployment

log = logging.getLogger(__name__)


async def unavailable_reason() -> str:
    """ "" if the deploy record can be read, else why it cannot."""
    repo = settings().deployments_repo
    if not repo:
        return "DEPLOYMENTS_REPO is not set"
    try:
        await git.clone_mirror(repo)
    except Exception as e:  # noqa: BLE001 - any failure means unavailable
        return f"{type(e).__name__}: {e}"
    return ""


async def at(when: datetime) -> dict[str, Deployment]:
    """Everything deployed as of `when`.

    Empty if there is no repo configured or nothing can be read — callers fall back to the branch tip.
    """
    cfg = settings()
    if not cfg.deployments_repo:
        return {}
    try:
        rev = await git.rev_at(cfg.deployments_repo, when)
        if not rev:
            log.warning("deployments repo has no commit before %s", when)
            return {}
        body = tomllib.loads(await git.show(cfg.deployments_repo, rev, cfg.deployments_file))
    except Exception:
        log.warning("could not read %s from the deployments repo", cfg.deployments_file, exc_info=True)
        return {}

    out = {}
    for name, entry in body.items():
        if isinstance(entry, dict) and entry.get("repo"):
            out[name] = Deployment(name, entry["repo"], entry.get("commit", ""))
    return out


async def tracked(service: str, when: datetime) -> bool:
    """Whether the record covers `service` at all.

    Without this, a service the record has never heard of is indistinguishable from one that simply did not
    ship — and the second is evidence while the first is a gap.
    """
    return service in await at(when)


async def history(service: str, when: datetime, lookback: timedelta) -> list[dict]:
    """Deploy commits in the window, newest first, with the commit each set.

    The `commit` of the release before the window is what you diff against — it is the code that was working.
    """
    cfg = settings()
    if not cfg.deployments_repo:
        return []
    rows = await git.history(cfg.deployments_repo, cfg.deployments_file, when - lookback, when + alert.TAIL)
    out = []
    for row in rows:
        try:
            body = tomllib.loads(await git.show(cfg.deployments_repo, row["sha"], cfg.deployments_file))
        except Exception:  # noqa: BLE001
            continue
        entry = body.get(service)
        if isinstance(entry, dict):
            out.append(
                {"at": row["at"], "author": row["author"], "subject": row["subject"], "commit": entry.get("commit", "")}
            )

    # Only commits that actually changed THIS service are deploys of it; the
    # rest are other services sharing the file.
    changed, seen = [], None
    for row in reversed(out):  # oldest first, so we can spot changes
        if row["commit"] != seen:
            changed.append(row)
            seen = row["commit"]
    return list(reversed(changed))
