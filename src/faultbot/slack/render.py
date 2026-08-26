"""Everything the bot says, and how it looks when said.

Pure functions: values in, a `Message` out. Not just a string table — it decides Block Kit structure, sets
code identifiers apart, resolves links, and splits prose small enough that Slack does not collapse it.
Public functions first, one per thing the bot says; the helpers they share follow.
"""

from __future__ import annotations

import re
from typing import NamedTuple

from ..claude.report import Finding, Report


class Message(NamedTuple):
    """`text` is the notification and the fallback; `blocks` is the structure."""

    text: str
    blocks: list[dict] | None = None


NAME = "faultbot"

# Slack's own limits, which it enforces by rejecting the message.
MAX_MESSAGE = 3900  # the `text` field
MAX_SECTION = 2900  # one section's text

# Slack collapses a longer section behind "Show more" and offers no way to
# switch that off, so prose is split to fit. Observed, not documented: lower it
# if messages still collapse.
VISIBLE = 300
MAX_REASONING = 600

# What fits on one context line. Longer lists are cut here, with a note saying so.
MAX_CODE_REFS = 5
MAX_SOURCES = 6
MAX_NEXT_CHECKS = 2


def investigating() -> Message:
    return _working("is investigating…")


def progress(crumb: str) -> Message:
    return _working(f"`{_clip(crumb, 120)}`")


def diagnosis(report: Report, unavailable: dict[str, str] | None = None) -> Message:
    """The finished investigation: summary, ranked findings, and what was missed.

    No header block — Slack already labels the message with the app's name.
    """
    blocks: list[dict] = []

    if report.prose:
        text = _fit(report.prose)
        blocks += [_section(chunk) for chunk in _chunks(text)]
        if unavailable:
            blocks.append(_context(f":warning: ran without: {', '.join(unavailable)}"))
        return Message(text, blocks)

    for chunk in _chunks(_rich(report.summary, report.commits)) or ["_no summary_"]:
        blocks.append(_section(chunk))
    blocks.append({"type": "divider"})
    for position, finding in enumerate(report.findings, 1):
        blocks += _finding(position, finding, report.commits)
        blocks.append({"type": "divider"})

    if unavailable:
        blocks.append(_context(f":warning: ran without: {', '.join(unavailable)}"))
    blocks.append(_context("LLM output — verify before acting. Tag me in thread to dig deeper."))
    return Message(_fit(report.summary or "diagnosis ready"), blocks)


def thinking() -> Message:
    return _working("is thinking…", icon=":thought_balloon:")


def answer(text: str) -> Message:
    """A follow-up answers a question, so it carries no banner and no blocks."""
    return Message(_fit(text))


def unparsed(known: list[str]) -> Message:
    """Refuse an alert that names no known service.

    Alerts are generated, so a malformed one means the alerting is wrong. Better to say so than to sweep
    every service and report nothing obviously broken.
    """
    text = (
        f":warning: {NAME} could not read that as an alert — it names none of "
        f"the services I know about. Known: {', '.join(sorted(known))}."
    )
    return Message(
        text,
        [
            {"type": "section", "text": _mrkdwn(text)},
            _context("An alert should name its service and carry a UTC timestamp."),
        ],
    )


def failed(reason: str) -> str:
    return _fit(f":warning: {NAME} failed: {reason}")


# What is worth setting apart in prose. The commit pattern needs a digit, or
# hex-lettered words — "defaced", "feedbacc" — end up in monospace mid-sentence.
# Narrow on purpose: timestamps and percentages already read as data.
_MARKUP = re.compile(
    r"""(?P<commit>\b(?=[0-9a-f]*\d)[0-9a-f]{7,40}\b)
      | (?P<call>\b[A-Za-z_]\w*\(\))
      | (?P<const>\b[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+\b)
      | (?P<snake>\b[a-z][a-z0-9]*(?:_[a-z0-9]+)+\b)
      | (?P<camel>\b[A-Z][a-z0-9]+(?:[A-Z][a-z0-9]+)+\b)""",
    re.VERBOSE,
)

# Already formatted by the model; rewriting inside either would corrupt it.
_FORMATTED = re.compile(r"`[^`]*`|<[^>]*>")


SEGMENTS = 10


def _mrkdwn(text: str) -> dict:
    return {"type": "mrkdwn", "text": text}


def _section(text: str) -> dict:
    return {"type": "section", "text": _mrkdwn(_clip(text, MAX_SECTION))}


def _finding(position: int, finding: Finding, commits: dict[str, str]) -> list[dict]:
    """One ranked hypothesis: the claim, its reasoning, then where it came from."""
    blocks = [_section(f"*{position}. {finding.hypothesis}*\n`{_bar(finding.confidence)}` *{finding.confidence:.0%}*")]
    blocks += [_section(chunk) for chunk in _chunks(_rich(_clip(finding.reasoning, MAX_REASONING), commits))]
    if finding.code_refs:
        links = [_code_link(finding, ref) for ref in finding.code_refs[:MAX_CODE_REFS]]
        blocks.append(_context("*code:* " + _listed(links, len(finding.code_refs), ", ")))

    provenance = []
    if finding.sources:
        provenance.append("*from:* " + _listed(finding.sources[:MAX_SOURCES], len(finding.sources), ", "))
    if finding.next_checks:
        provenance.append(
            "*next:* " + _listed(finding.next_checks[:MAX_NEXT_CHECKS], len(finding.next_checks), " · ")
        )
    if provenance:
        blocks.append(_context(_clip("\n".join(provenance), MAX_SECTION)))
    return blocks


def _context(text: str) -> dict:
    return {"type": "context", "elements": [_mrkdwn(text)]}


def _listed(shown: list[str], total: int, join: str) -> str:
    """The entries that fit, joined, with a count of those that did not."""
    extra = total - len(shown)
    return join.join(shown) + (f" +{extra} more" if extra > 0 else "")


def _code_link(finding: Finding, ref: str) -> str:
    """`path:line` as a link into the repo where the service has a web url."""
    url = finding.links.get(ref, "")
    return f"<{url}|`{ref}`>" if url else f"`{ref}`"


def _working(what: str, icon: str = ":mag:") -> Message:
    """An in-flight message, as a context block.

    Context is Slack's smallest, greyest text: a stronger "not the answer yet" than italics alone.
    """
    text = f"{icon} {NAME} {what}"
    return Message(text, [_context(f"{icon} _{NAME}_ {what}")])


def _rich(text: str, commits: dict[str, str]) -> str:
    """Set code-like tokens in monospace, and link commit ids we recognise."""

    def mark(m: re.Match) -> str:
        token = m.group()
        url = commits.get(token) if m.lastgroup == "commit" else None
        return f"<{url}|`{token}`>" if url else f"`{token}`"

    out, last = [], 0
    for skip in _FORMATTED.finditer(text):
        out.append(_MARKUP.sub(mark, text[last : skip.start()]))
        out.append(skip.group())
        last = skip.end()
    out.append(_MARKUP.sub(mark, text[last:]))
    return "".join(out)


def _shown(text: str) -> int:
    """How long this looks on screen.

    A link is written `<url|label>` but displays as the label, so the raw string is far longer than what
    Slack measures.
    """
    return len(re.sub(r"<[^|>]*\|([^>]*)>", r"\1", text).replace("`", ""))


def _chunks(text: str, limit: int = VISIBLE) -> list[str]:
    """Split prose into pieces that render without being collapsed.

    Broken at sentence ends; a single sentence over the limit is left alone rather than cut mid-clause.
    """
    chunks: list[str] = []
    for sentence in re.split(r"(?<=[.!?]) +", text.strip()):
        if chunks and _shown(chunks[-1]) + _shown(sentence) + 1 <= limit:
            chunks[-1] += " " + sentence
        else:
            chunks.append(sentence)
    return [c for c in chunks if c]


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _fit(text: str) -> str:
    """A refused message is worse than a shortened one: the thread would sit on "investigating"."""
    return _clip(text, MAX_MESSAGE)


def _bar(confidence: float) -> str:
    """A ten-segment bar, readable before the number beside it is.

    Slack paints a code span one colour whatever it contains, so length carries the meaning, not shade.
    """
    filled = round(confidence * SEGMENTS)
    return "█" * filled + "░" * (SEGMENTS - filled)
