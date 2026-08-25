"""Everything we tell Claude, assembled from markdown under `knowledge/`.

`prompts/alert.md` states the parsed alert. `prompts/method.md` always
applies. `prompts/contract.md` applies to an investigation, whose answer is parsed
and checked by `report.py` — the two describe the same shape, so editing one means editing the other.
`prompts/prose.md` applies to a follow-up, which answers a person rather than producing a record. The runbooks
sit alongside in `knowledge/*.md`.

All of it is read fresh each run, so edits need no restart.
"""

from __future__ import annotations

from pathlib import Path

from ..alert import Alert

KNOWLEDGE = Path("knowledge")
PROMPTS = KNOWLEDGE / "prompts"


def _text(name: str) -> str:
    path = PROMPTS / name
    if not path.is_file():
        # An empty system prompt would still run, and would quietly produce a
        # different bot. Better to fail where the cause is obvious.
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
        # Say it once, up front. Otherwise the agent discovers each outage by
        # calling into it, and may read a silence as an absence of trouble.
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

    The thread already holds what a follow-up follows up to: the alert that started it and the diagnosis
    being questioned.
    """
    thread = "\n".join(f"{m['user']}: {m['text']}" for m in transcript)
    return f"THREAD SO FAR:\n{thread}\n\nAnswer the follow-up. Q: {question}"
