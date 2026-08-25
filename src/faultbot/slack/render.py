"""Message text. Pure functions: values in, Slack text out.

Everything the bot says goes through here, so the wording lives in one place and the flow module never builds
strings. Grouped by which flow says it.
"""

from __future__ import annotations

from ..claude.report import Report

NAME = "faultbot"


# ---------------------------------------------------------- investigation


def investigating() -> str:
    return f":mag: {NAME} investigating…"


def progress(crumb: str) -> str:
    return f":mag: {NAME} {crumb}"


def diagnosis(report: Report) -> str:
    """Findings, most confident first.

    The confidence is shown because it has been checked against the work — see `claude/report.py` — so it
    carries information rather than tone.
    """
    if report.prose:
        return f":white_check_mark: *{NAME}*\n\n{report.prose}"

    out = [f":white_check_mark: *{NAME}*", report.summary or "_no summary_"]
    for i, f in enumerate(report.findings, 1):
        block = [f"*{i}. {f.hypothesis}*", f"`{_bar(f.confidence)}` *{f.confidence:.0%}*", f.reasoning]
        if f.code_refs:
            block.append("*code:* " + ", ".join(f"`{c}`" for c in f.code_refs))
        if f.sources:
            block.append("*from:* " + ", ".join(f.sources))
        if f.next_checks:
            block.append("*next:* " + "; ".join(f.next_checks))
        out.append("\n".join(block))
    out.append("_LLM output — verify before acting. Reply in thread, tagging me, to dig deeper._")
    return "\n\n".join(out)


# ------------------------------------------------------------- follow-up


def thinking() -> str:
    return f":thought_balloon: {NAME} thinking…"


def answer(text: str) -> str:
    """A follow-up answers a question, so it carries no banner of its own."""
    return text


# ---------------------------------------------------------------- shared


def failed(reason: str) -> str:
    return f":warning: {NAME} failed: {reason}"


def _bar(confidence: float) -> str:
    filled = round(confidence * 10)
    return "█" * filled + "░" * (10 - filled)
