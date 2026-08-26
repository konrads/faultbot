"""The source tree an investigation works in, and how long it is kept.

A cache, not the source of truth: thread ownership is read from the thread, and a released tree is rebuilt
on demand. Losing this to a restart costs a re-checkout, not an investigation.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import time
from dataclasses import dataclass, field
from pathlib import Path

from .. import git, services
from ..alert import Alert
from ..services import Deployment
from ..tools import deployments

log = logging.getLogger(__name__)

TTL = float(os.getenv("SESSION_TTL", "3600"))
REAP_EVERY = 600.0


@dataclass
class Session:
    """A checked-out source tree, kept around in case a follow-up wants it."""

    dirname: str
    cwd: Path | None = None
    deployed: dict[str, Deployment] = field(default_factory=dict)
    runs: int = 0  # how many runs currently hold this tree
    used: float = field(default_factory=time.monotonic)

    @property
    def busy(self) -> bool:
        return self.runs > 0

    @contextlib.contextmanager
    def working(self):
        """Hold the tree for the duration of a run.

        A count, not a flag: two follow-ups can overlap on one thread, and the first to finish would clear
        a boolean while the other still ran.
        """
        self.runs += 1
        try:
            yield
        finally:
            self.runs -= 1
            self.used = time.monotonic()


SESSIONS: dict[tuple[str, str], Session] = {}

# One per thread, so that two runs starting together stage the tree once. Without it both reach
# `git.checkout` with the same dirname, where the second finds every worktree already there, stages
# nothing, and raises — failing a follow-up on a thread whose tree is fine.
_STAGING: dict[tuple[str, str], asyncio.Lock] = {}


async def for_thread(channel: str, thread_ts: str, alert: Alert) -> Session:
    """The thread's source tree, staged now if missing.

    The alerting service's dependency walk decides what to stage, so a call can be followed across a
    service boundary.
    """
    key = (channel, thread_ts)
    if session := _staged(key):
        return session

    async with _STAGING.setdefault(key, asyncio.Lock()):
        # Checked again: whoever held the lock was most likely staging this very tree.
        if session := _staged(key):
            return session

        # What was running when it broke, not what is now — which may be a
        # rollback made after the alert.
        deployed = await deployments.at(alert.at)
        dirname = f"{channel}-{thread_ts.replace('.', '')}"
        cwd = await git.checkout(services.repos(alert.service, deployed), dirname)
        session = Session(dirname=dirname, cwd=cwd, deployed=deployed)
        SESSIONS[key] = session
        return session


async def reap() -> None:
    """Drop idle trees, for as long as the bot runs.

    A follow-up arriving after its tree has gone just pays for a re-checkout, so this can be aggressive.
    """
    while True:
        await asyncio.sleep(REAP_EVERY)
        cutoff = time.monotonic() - TTL
        for key, session in list(SESSIONS.items()):
            if session.busy or session.used > cutoff:
                continue  # never pull a tree out from under a run
            SESSIONS.pop(key, None)
            # Only when idle: a held lock means a run is staging this key right now, and dropping
            # the lock it waits on would let the next caller stage the same tree alongside it.
            if (lock := _STAGING.get(key)) and not lock.locked():
                del _STAGING[key]
            try:
                await git.release(session.dirname)
            except Exception:
                log.warning("could not release %s", session.dirname, exc_info=True)


def _staged(key: tuple[str, str]) -> Session | None:
    """The thread's session, if it still has a tree on disk."""
    session = SESSIONS.get(key)
    if session and session.cwd and session.cwd.exists():
        session.used = time.monotonic()
        return session
    return None
