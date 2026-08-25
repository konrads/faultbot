"""The source tree an investigation works in, and how long it is kept.

A cache, not the source of truth. Whether a thread is the bot's is decided by looking at the thread itself,
and a released tree is rebuilt on demand — so losing this to a restart costs a re-checkout, not an
investigation.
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

        A count rather than a flag: two follow-ups can overlap on one thread, and a boolean would be cleared
        by whichever finished first, leaving the reaper free to delete the tree under the other.
        """
        self.runs += 1
        try:
            yield
        finally:
            self.runs -= 1
            self.used = time.monotonic()


SESSIONS: dict[tuple[str, str], Session] = {}


async def for_thread(channel: str, thread_ts: str, alert: Alert) -> Session:
    """The thread's source tree, staged now if it is missing.

    The alerting service's dependency walk decides what to stage, so the agent can follow a call across a
    service boundary.
    """
    key = (channel, thread_ts)
    session = SESSIONS.get(key)
    if session and session.cwd and session.cwd.exists():
        session.used = time.monotonic()
        return session

    # What was running when it broke — not what is running now, which may be
    # a rollback that happened after the alert.
    deployed = await deployments.at(alert.at)
    dirname = f"{channel}-{thread_ts.replace('.', '')}"
    cwd = await git.checkout(services.repos(alert.service, deployed), dirname)
    session = Session(dirname=dirname, cwd=cwd, deployed=deployed)
    SESSIONS[key] = session
    return session


async def reap() -> None:
    """Drop idle trees, for as long as the bot runs.

    A follow-up arriving after its tree has gone simply pays for a re-checkout, which is why this can be
    aggressive.
    """
    while True:
        await asyncio.sleep(REAP_EVERY)
        cutoff = time.monotonic() - TTL
        for key, session in list(SESSIONS.items()):
            if session.busy or session.used > cutoff:
                continue  # never pull a tree out from under a run
            SESSIONS.pop(key, None)
            try:
                await git.release(session.dirname)
            except Exception:
                log.warning("could not release %s", session.dirname, exc_info=True)
