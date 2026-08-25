"""Socket connection, event routing, and the two flows.

Both flows are spawned so the handler acks Slack immediately:

  new message  -> post "investigating", edit in place with the outcome
  thread reply -> post "thinking", edit in place with the answer

The tree each flow works in lives in `sessions`; the in-flight message lives in `progress`; every string
lives in `render`.
"""

from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import Awaitable, Callable, Coroutine

from slack_bolt.adapter.socket_mode.async_handler import AsyncSocketModeHandler
from slack_bolt.async_app import AsyncApp

from .. import alert as alerts
from .. import claude, services, tools
from ..claude import report
from . import render, sessions
from .progress import Progress
from .sessions import Session

log = logging.getLogger(__name__)
app = AsyncApp(token=os.environ["SLACK_BOT_TOKEN"])

# An alert storm delivers everything at once, and each investigation costs an
# agent run, several git operations and real API spend. Beyond this they queue
# rather than all starting at once.
MAX_CONCURRENT = int(os.getenv("MAX_CONCURRENT", "10"))
RUNNING = asyncio.Semaphore(MAX_CONCURRENT)

# Spawned work, held only so the event loop does not garbage-collect a task
# mid-investigation. Discarded once each finishes.
TASKS: set[asyncio.Task] = set()

ME: str | None = None  # our own user id, filled at startup
MY_BOT_ID: str | None = None  # our bot id, for messages we post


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


async def investigate(channel: str, alert_ts: str, text: str) -> None:
    ts = await _post(channel, alert_ts, render.investigating())
    alert = alerts.parse(text, alerts.posted_at(alert_ts))

    if alert.service is None:
        log.warning("unparsed alert: %s", text[:200])
        return await _replace(channel, ts, render.unparsed(list(services.SERVICES)))

    progress = Progress(app.client, channel, ts)
    await progress(f"{alert.service}, window {alert.window[0]:%H:%M}-{alert.window[1]:%H:%M}Z")

    session = await sessions.for_thread(channel, alert_ts, alert)
    missing = await _announce_missing(progress)

    await _run(
        channel,
        ts,
        session,
        claude.investigate(alert, cwd=session.cwd, progress=progress, unavailable=missing),
        _diagnosis_of(session, missing),
    )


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
    session = await sessions.for_thread(channel, thread_ts, alert)
    await _run(
        channel,
        ts,
        session,
        claude.follow_up(
            question.replace(f"<@{ME}>", "").strip(),
            transcript,
            cwd=session.cwd,
            progress=Progress(app.client, channel, ts),
        ),
        render.answer,
    )


async def _run(
    channel: str,
    ts: str,
    session: Session,
    asking: Awaitable[claude.Answer],
    format_success: Callable[[str], render.Message],
) -> None:
    """Run the agent and put the outcome in the message we already posted.

    Both flows share this: the same failure contract (the thread always hears back, whatever went wrong) and
    the same session bookkeeping. They differ only in what they ask and how a success is worded.
    """
    async with RUNNING:
        with session.working():
            try:
                answer = await asking
                reply = format_success(answer.text) if answer.ok else render.Message(render.failed(answer.text))
            except Exception as e:
                log.exception("agent run failed")
                reply = render.Message(render.failed(f"{type(e).__name__}: {e}"))

    await _replace(channel, ts, reply)


def _diagnosis_of(session: Session, missing: dict[str, str]) -> Callable[[str], render.Message]:
    """How this investigation turns the agent's reply into a message.

    Parsing is where the model's confidence gets checked against what it actually did, so it happens before
    anything reaches the channel.
    """

    def diagnosis(body: str) -> render.Message:
        return render.diagnosis(report.parse(body, session.cwd, session.deployed), missing)

    return diagnosis


async def _announce_missing(progress: Progress) -> dict[str, str]:
    """Which tools will not work this run, said once rather than discovered."""
    missing = await tools.unavailable()
    if missing:
        log.warning("investigating without %s", ", ".join(missing))
        await progress(f"without {', '.join(missing)}")
    return missing


# ------------------------------------------------------------- slack calls


def _spawn(coro: Coroutine) -> None:
    """Run work in the background, holding a reference until it finishes.

    Slack must be acked within three seconds and an investigation takes minutes, so handlers spawn. A bare
    create_task keeps only a weak reference, which lets a long investigation be collected mid-run.
    """
    task = asyncio.create_task(coro)
    TASKS.add(task)
    task.add_done_callback(TASKS.discard)


async def _post(channel: str, thread_ts: str, message: render.Message) -> str:
    """Post into a thread; return the new message's ts."""
    res = await app.client.chat_postMessage(
        channel=channel, thread_ts=thread_ts, text=message.text, blocks=message.blocks
    )
    return res["ts"]


async def _replace(channel: str, ts: str, message: render.Message) -> None:
    """Edit a message we posted earlier, and never let that fail silently."""
    try:
        await app.client.chat_update(channel=channel, ts=ts, text=message.text, blocks=message.blocks)
    except Exception as e:
        # A refused send would otherwise escape and leave the thread sitting
        # on "investigating" for ever, which is the one outcome the flows
        # exist to prevent.
        log.exception("could not post the result")
        await app.client.chat_update(channel=channel, ts=ts, text=render.failed(f"could not post the result: {e}"))


async def _transcript(channel: str, thread_ts: str) -> list[dict]:
    """The whole thread, so a terse @mention still carries its context."""
    res = await app.client.conversations_replies(channel=channel, ts=thread_ts, limit=200)
    return [{"user": m.get("user", ""), "text": m.get("text", "")} for m in res["messages"]]


# ---------------------------------------------------------------- lifecycle


async def main() -> None:
    global ME, MY_BOT_ID
    logging.basicConfig(level=logging.INFO)
    me = await app.client.auth_test()
    ME, MY_BOT_ID = me["user_id"], me.get("bot_id")
    log.info("connected as %s (%s)", ME, MY_BOT_ID)
    _spawn(sessions.reap())
    handler = AsyncSocketModeHandler(app, os.environ["SLACK_APP_TOKEN"])
    await handler.start_async()


def run() -> None:
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        log.info("stopped")


if __name__ == "__main__":
    run()
