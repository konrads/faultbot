"""Everything the bot says, and how it looks when said.

Pure functions: values in, a `Message` out. The wording lives in one place and the flow module never builds
strings — but this is a rendering layer, not a string table. It also decides Block Kit structure, sets code
identifiers apart, resolves links, and splits prose into pieces small enough that Slack does not collapse
them. Grouped by which flow says it.
"""

from __future__ import annotations

import re
from typing import NamedTuple

from ..claude.report import Finding, Report


class Message(NamedTuple):
    """What every render function returns.

    `text` is the notification and the fallback for clients that cannot draw
    blocks; `blocks` is the structure. Named because nine functions return it
    and every call site was unpacking it by hand.
    """

    text: str
    blocks: list[dict] | None = None


NAME = "faultbot"

# Slack's own limits, which it enforces by rejecting the message.
MAX_MESSAGE = 3900  # the `text` field
MAX_SECTION = 2900  # one section's text

# Slack collapses a section longer than roughly this behind "Show more", and
# there is no way to switch that off — so prose is split across sections small
# enough to render whole. Inferred from observation, not documented: lower it
# if messages still collapse.
VISIBLE = 300
MAX_REASONING = 600


# ---------------------------------------------------------- investigation


def investigating() -> Message:
    return _working("is investigating…")


def progress(crumb: str) -> Message:
    return _working(f"`{_clip(crumb, 120)}`")


def diagnosis(report: Report, unavailable: dict[str, str] | None = None) -> Message:
    """The finished investigation: summary, ranked findings, and what was missed.

    Blocks give the structure a single text blob cannot. There is no header
    block — Slack already labels the message with the app's name, and one
    repeating it just says "faultbot" twice.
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


def _mrkdwn(text: str) -> dict:
    return {"type": "mrkdwn", "text": text}


def _section(text: str) -> dict:
    return {"type": "section", "text": _mrkdwn(_clip(text, MAX_SECTION))}


def _finding(position: int, finding: Finding, commits: dict[str, str]) -> list[dict]:
    """One ranked hypothesis: the claim, its reasoning, then where it came from."""
    blocks = [_section(f"*{position}. {finding.hypothesis}*\n`{_bar(finding.confidence)}` *{finding.confidence:.0%}*")]
    blocks += [_section(chunk) for chunk in _chunks(_rich(_clip(finding.reasoning, MAX_REASONING), commits))]
    if finding.code_refs:
        blocks.append(_context("*code:* " + ", ".join(_code_link(finding, ref) for ref in finding.code_refs)))

    provenance = []
    if finding.sources:
        provenance.append("*from:* " + ", ".join(finding.sources))
    if finding.next_checks:
        provenance.append("*next:* " + " · ".join(finding.next_checks))
    if provenance:
        blocks.append(_context(_clip("\n".join(provenance), MAX_SECTION)))
    return blocks


def _context(text: str) -> dict:
    return {"type": "context", "elements": [_mrkdwn(text)]}


def _code_link(finding: Finding, ref: str) -> str:
    """`path:line` as a link into the repo where the service has a web url."""
    url = finding.links.get(ref, "")
    return f"<{url}|`{ref}`>" if url else f"`{ref}`"


# ------------------------------------------------------------- follow-up


def thinking() -> Message:
    return _working("is thinking…", icon=":thought_balloon:")


def _working(what: str, icon: str = ":mag:") -> Message:
    """An in-flight message, as a context block.

    Context is Slack's smallest, greyest text — a stronger signal that this is
    not the answer than italics alone, and visibly different from the header
    and sections a finished diagnosis is built from.
    """
    text = f"{icon} {NAME} {what}"
    return Message(text, [_context(f"{icon} _{NAME}_ {what}")])


def answer(text: str) -> Message:
    """A follow-up answers a question, so it carries no banner and no blocks."""
    return Message(_fit(text))


# ---------------------------------------------------------------- shared


def unparsed(known: list[str]) -> Message:
    """Refuse an alert that names no known service.

    Alerts are generated, so a malformed one means the alerting is wrong, not
    the reader. Better to say so than to sweep every service and report that
    nothing is obviously broken.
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


# What is worth setting apart in prose. The commit pattern requires a digit,
# or ordinary words spelled from hex letters — "defaced", "feedbacc" — would
# be set in monospace mid-sentence. Deliberately narrow: highlighting
# everything is the same as highlighting nothing, and timestamps and
# percentages already read as data without help.
_MARKUP = re.compile(
    r"""(?P<commit>\b(?=[0-9a-f]*\d)[0-9a-f]{7,40}\b)
      | (?P<call>\b[A-Za-z_]\w*\(\))
      | (?P<const>\b[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+\b)
      | (?P<snake>\b[a-z][a-z0-9]*(?:_[a-z0-9]+)+\b)
      | (?P<camel>\b[A-Z][a-z0-9]+(?:[A-Z][a-z0-9]+)+\b)""",
    re.VERBOSE,
)

# Spans the model already formatted: a code span, or a <url|label> link.
# Rewriting inside either would corrupt it.
_FORMATTED = re.compile(r"`[^`]*`|<[^>]*>")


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

    A link is written `<url|label>` but displays as the label alone, so the
    raw string is far longer than what Slack measures for truncation.
    """
    return len(re.sub(r"<[^|>]*\|([^>]*)>", r"\1", text).replace("`", ""))


def _chunks(text: str, limit: int = VISIBLE) -> list[str]:
    """Split prose into pieces that render without being collapsed.

    Broken at sentence ends so each chunk reads as a whole thought; a single
    sentence longer than the limit is left alone rather than cut mid-clause.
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
    """Slack refuses an over-long message, and a refused message is worse than
    a shortened one — the thread would be left on "investigating"."""
    return _clip(text, MAX_MESSAGE)


SEGMENTS = 10


def _bar(confidence: float) -> str:
    """A ten-segment bar, readable before the number beside it is.

    Block characters in a code span, which Slack paints one colour whatever
    they contain — the length carries the meaning, not the shade.
    """
    filled = round(confidence * SEGMENTS)
    return "█" * filled + "░" * (SEGMENTS - filled)
