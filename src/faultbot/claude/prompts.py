"""Everything we tell Claude, assembled from markdown under `knowledge/`.

`prompts/alert.md` states the parsed alert and `prompts/method.md` always applies. Then either
`prompts/contract.md` for an investigation — whose shape `report.py` enforces, so editing one means editing
the other — or `prompts/prose.md` for a follow-up. The runbooks sit alongside in `knowledge/*.md`.

Read fresh each run, so edits need no restart.
"""

from __future__ import annotations

from pathlib import Path

from ..alert import Alert

KNOWLEDGE = Path("knowledge")
PROMPTS = KNOWLEDGE / "prompts"


def _text(name: str) -> str:
    path = PROMPTS / name
    if not path.is_file():
        # An empty system prompt runs, and quietly produces a different bot.
        raise FileNotFoundError(f"{path} is missing — run from the directory holding knowledge/")
    return path.read_text(encoding="utf-8")


def _runbooks() -> str:
    """Team knowledge, appended to whichever prompts apply."""
    if not KNOWLEDGE.is_dir():
        return ""
    return "\n\n".join(f.read_text() for f in sorted(KNOWLEDGE.glob("*.md")))


def system(investigating: bool) -> str:
    """The system prompt for one run."""
    return "\n".join([_text("method.md"), _text("contract.md" if investigating else "prose.md"), _runbooks()])


def investigation(alert: Alert, unavailable: dict[str, str] | None = None) -> str:
    start, end = alert.window
    prompt = "Diagnose this alert.\n\n" + _text("alert.md").format(
        raw=alert.raw,
        service=alert.service or "not named — work it out",
        at=alert.at.isoformat(),
        start=start.isoformat(),
        end=end.isoformat(),
        minutes=alert.minutes,
    )
    if unavailable:
        # Once, up front: otherwise the agent finds each outage by calling
        # into it, and may read silence as an absence of trouble.
        lines = "\n".join(f"  {tools}: {why}" for tools, why in unavailable.items())
        prompt += (
            "\n\nUNAVAILABLE THIS RUN — these tools will fail if you call them:\n"
            f"{lines}\n"
            "Investigate with what remains, and say plainly in your summary "
            "what you could not check and what that leaves unresolved. An "
            "unavailable source is UNKNOWN, never OK."
        )
    return prompt


def followup(question: str, transcript: list[dict]) -> str:
    """Build the follow-up prompt.

    The thread already holds what it follows up to: the alert, and the diagnosis being questioned.
    """
    thread = "\n".join(f"{m['user']}: {m['text']}" for m in transcript)
    return f"THREAD SO FAR:\n{thread}\n\nAnswer the follow-up. Q: {question}"
