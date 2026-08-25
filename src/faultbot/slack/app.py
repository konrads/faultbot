"""Socket connection, event routing, and the message lifecycle.

Two flows, both spawned so the handler acks Slack immediately:

  new message  -> post "investigating", edit in place with the outcome
  thread reply -> post "thinking", edit in place with the answer
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import time
from collections.abc import Callable, Coroutine
from dataclasses import dataclass, field
from pathlib import Path

from slack_bolt.adapter.socket_mode.async_handler import AsyncSocketModeHandler
from slack_bolt.async_app import AsyncApp

from .. import alert as alerts
from .. import claude, git, services
from ..claude import report
from ..tools import deployments
from . import render

log = logging.getLogger(__name__)
app = AsyncApp(token=os.environ["SLACK_BOT_TOKEN"])


SESSION_TTL = float(os.getenv("SESSION_TTL", "3600"))
REAP_EVERY = 600.0


@dataclass
class Session:
    """A checked-out source tree, kept around in case a follow-up wants it."""

    tag: str
    cwd: Path | None = None
    busy: bool = False  # work in flight
    used: float = field(default_factory=time.monotonic)

    @contextlib.contextmanager
    def working(self):
        """Hold the tree for the duration of a run.

        The reaper leaves a held tree alone, and it is marked idle again however the run ends.
        """
        self.busy = True
        try:
            yield
        finally:
            self.busy = False
            self.used = time.monotonic()


# A cache, not the source of truth. Whether a thread is ours is decided by
# looking at the thread itself, and a released tree is rebuilt on demand — so
# losing this dict to a restart costs a re-checkout, not an investigation.
SESSIONS: dict[tuple[str, str], Session] = {}

# Spawned work, held only so the event loop does not garbage-collect a task
# mid-investigation. Discarded once each finishes.
TASKS: set[asyncio.Task] = set()

ME: str | None = None  # our own user id, filled at startup
MY_BOT_ID: str | None = None  # our bot id, for messages we post


class Progress:
    """Edits one Slack message as the investigation moves.

    Coalescing, not queueing: `chat.update` rate-limits around 1/s, and a backlog of stale crumbs is worse
    than none — only the latest is ever sent. Progress is never load-bearing, so failures are logged and
    dropped.
    """

    def __init__(self, channel: str, ts: str, min_interval: float = 1.2):
        self.channel, self.ts = channel, ts
        self.min_interval = min_interval
        self._pending: str | None = None
        self._last = 0.0
        self._task: asyncio.Task | None = None

    async def __call__(self, crumb: str) -> None:
        self._pending = crumb
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._flush())

    async def _flush(self) -> None:
        wait = self.min_interval - (time.monotonic() - self._last)
        if wait > 0:
            await asyncio.sleep(wait)
        crumb, self._pending = self._pending, None
        if crumb is None:
            return
        self._last = time.monotonic()
        try:
            await app.client.chat_update(channel=self.channel, ts=self.ts, text=render.progress(crumb))
        except Exception:
            log.debug("progress update dropped", exc_info=True)


async def _run(
    channel: str, ts: str, session: Session, progress: Progress, succeeded: Callable[[str], str], **question
) -> None:
    """Run the agent and put the outcome in the message we already posted.

    Both flows share this: the same failure contract (the thread always hears back, whatever went wrong) and
    the same session bookkeeping. They differ only in what they ask and how a success is worded.
    """
    with session.working():
        try:
            ok, body = await claude.ask(cwd=session.cwd, progress=progress, **question)
            text = succeeded(body) if ok else render.failed(body)
        except Exception as e:
            log.exception("agent run failed")
            text = render.failed(f"{type(e).__name__}: {e}")
    await app.client.chat_update(channel=channel, ts=ts, text=text)


async def investigate(channel: str, alert_ts: str, text: str) -> None:
    ts = await _post(channel, alert_ts, render.investigating())
    alert = alerts.parse(text, alerts.posted_at(alert_ts))
    progress = Progress(channel, ts)
    await progress(f"{alert.service or 'unknown service'}, window {alert.window[0]:%H:%M}-{alert.window[1]:%H:%M}Z")
    session = await _session(channel, alert_ts, alert)

    def diagnosis(body: str) -> str:
        # Parsing is where the model's confidence gets checked against what it
        # actually did, so it happens before anything reaches the channel.
        return render.diagnosis(report.parse(body, session.cwd))

    await _run(channel, ts, session, progress, diagnosis, alert=alert)


async def followup(channel: str, thread_ts: str, question: str) -> None:
    # Read the thread before posting, so our own placeholder is not in it, and
    # because our presence in it is what makes the thread ours to answer.
    transcript = await _transcript(channel, thread_ts)
    if not any(m["user"] == ME for m in transcript):
        return

    ts = await _post(channel, thread_ts, render.thinking())
    # The alert is the message that started the thread, so a session whose
    # tree has been reaped can be rebuilt without any stored state.
    alert = alerts.parse(transcript[0]["text"], alerts.posted_at(thread_ts))
    session = await _session(channel, thread_ts, alert)
    await _run(
        channel,
        ts,
        session,
        Progress(channel, ts),
        render.answer,
        question=question.replace(f"<@{ME}>", "").strip(),
        transcript=transcript,
    )


@app.event("message")
async def on_message(event) -> None:
    # Edits, deletions and joins are not work. A bot_message may well be — an
    # alerting integration posting the incident — but never our own.
    if event.get("subtype") not in (None, "bot_message"):
        return
    if event.get("user") == ME or event.get("bot_id") == MY_BOT_ID:
        return

    # One rule for everything: we act only when tagged. An incident message
    # tags several people, us among them; a follow-up tags us again. Anything
    # untagged is the team talking to each other, and stays undisturbed.
    text = event.get("text", "")
    if f"<@{ME}>" not in text:
        return

    thread_ts = event.get("thread_ts")
    if thread_ts:
        _spawn(followup(event["channel"], thread_ts, text))
    else:
        # No thread yet — posting our reply against this message starts one.
        _spawn(investigate(event["channel"], event["ts"], text))


# ------------------------------------------------------------- slack calls


def _spawn(coro: Coroutine) -> None:
    """Run work in the background, holding a reference until it finishes.

    Slack must be acked within three seconds and an investigation takes minutes, so handlers spawn. A bare
    create_task keeps only a weak reference, which lets a long investigation be collected mid-run.
    """
    task = asyncio.create_task(coro)
    TASKS.add(task)
    task.add_done_callback(TASKS.discard)


async def _session(channel: str, thread_ts: str, alert: alerts.Alert) -> Session:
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
    tag = f"{channel}-{thread_ts.replace('.', '')}"
    cwd = await git.checkout(services.repos(alert.service, deployed), tag)
    session = Session(tag=tag, cwd=cwd)
    SESSIONS[key] = session
    return session


async def _post(channel: str, thread_ts: str, text: str) -> str:
    """Post into a thread; return the new message's ts."""
    res = await app.client.chat_postMessage(channel=channel, thread_ts=thread_ts, text=text)
    return res["ts"]


async def _transcript(channel: str, thread_ts: str) -> list[dict]:
    """The whole thread, so a terse @mention still carries its context."""
    res = await app.client.conversations_replies(channel=channel, ts=thread_ts, limit=200)
    return [{"user": m.get("user", ""), "text": m.get("text", "")} for m in res["messages"]]


# ---------------------------------------------------------------- lifecycle


async def reaper() -> None:
    """Worktrees are cheap but not free.

    Drop idle ones; a follow-up that arrives later just pays for a re- checkout.
    """
    while True:
        await asyncio.sleep(REAP_EVERY)
        cutoff = time.monotonic() - SESSION_TTL
        for key, session in list(SESSIONS.items()):
            if session.busy or session.used > cutoff:
                continue  # never pull a tree out from under a run
            SESSIONS.pop(key, None)
            try:
                await git.release(session.tag)
            except Exception:
                log.warning("could not release %s", session.tag, exc_info=True)


async def main() -> None:
    global ME, MY_BOT_ID
    logging.basicConfig(level=logging.INFO)
    me = await app.client.auth_test()
    ME, MY_BOT_ID = me["user_id"], me.get("bot_id")
    log.info("connected as %s (%s)", ME, MY_BOT_ID)
    _spawn(reaper())
    handler = AsyncSocketModeHandler(app, os.environ["SLACK_APP_TOKEN"])
    await handler.start_async()


def run() -> None:
    asyncio.run(main())


if __name__ == "__main__":
    run()
