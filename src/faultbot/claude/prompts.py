"""Everything we tell Claude, as one value per flow.

The briefing is `header.md`, then `investigation.md` or `followup.md`, then `footer.md`. The middle describes
the JSON shape `report.py` enforces, so editing one means editing the other.

Every file is read once, at import, and kept for the life of the process: editing one takes a restart.
A missing or unreadable one is a startup failure, not a 3am one.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import NamedTuple

from ..alert import Alert

# Anchored to this file, not the working directory: a deployable is started by
# whatever supervises it, from wherever that happens to be.
PROMPTS = Path(os.getenv("PROMPTS_DIR") or Path(__file__).resolve().parents[3] / "ai-prompts")

# Every file a flow can ask for. Read at import, so a bad layout fails the
# process rather than the first alert.
FILES = ("header.md", "investigation.md", "followup.md", "footer.md")

# The alert, as the agent is given it. Here rather than in `ai-prompts/`
# because its placeholders have to match the arguments below: an edit that
# renames one is a KeyError at run time, not a differently worded bot.
ALERT = """Diagnose this alert.

ALERT: {raw}

service: {service}
at: {at}
window: {start} .. {end}

Use `at` and minutes={minutes} for tool calls unless you have reason to widen them."""

# Said once, up front: otherwise the agent finds each outage by calling into
# it, and may read the silence as an absence of trouble.
OUTAGE = """

UNAVAILABLE THIS RUN — these tools will fail if you call them:
{tools}
Investigate with what remains, and say plainly in your summary what you could not check and what that leaves
unresolved. An unavailable source is UNKNOWN, never OK."""


class Prompt(NamedTuple):
    """One complete prompt: the standing instructions, and the request itself."""

    briefing: str
    ask: str


def investigation(alert: Alert, unavailable_tools: dict[str, str] | None = None) -> Prompt:
    """Diagnose an alert. `unavailable_tools` maps a tool name to why it will fail."""
    start, end = alert.window
    ask = ALERT.format(
        raw=alert.raw,
        service=alert.service or "not named — work it out",
        at=alert.at.isoformat(),
        start=start.isoformat(),
        end=end.isoformat(),
        minutes=alert.minutes,
    )
    if unavailable_tools:
        ask += OUTAGE.format(tools="\n".join(f"  {tool}: {why}" for tool, why in unavailable_tools.items()))
    briefing = "\n".join([TEXT["header.md"], TEXT["investigation.md"], TEXT["footer.md"]])
    return Prompt(briefing, ask)


def followup(question: str, transcript: list[dict]) -> Prompt:
    """Answer a question about an investigation already done.

    The thread already holds what it follows up to: the alert, and the diagnosis being questioned.
    """
    thread = "\n".join(f"{m['user']}: {m['text']}" for m in transcript)
    briefing = "\n".join([TEXT["header.md"], TEXT["followup.md"], TEXT["footer.md"]])
    return Prompt(briefing, f"THREAD SO FAR:\n{thread}\n\nAnswer the follow-up. Q: {question}")


def _read(name: str) -> str:
    """One prompt file, or a startup failure naming it."""
    path = PROMPTS / name
    if not path.is_file():
        # An empty briefing runs, and quietly produces a different bot.
        raise FileNotFoundError(f"{path} is missing — set PROMPTS_DIR if the prompts live elsewhere")
    return path.read_text(encoding="utf-8")


# Read at import, so a missing file fails the process rather than the first alert.
TEXT = {name: _read(name) for name in FILES}
