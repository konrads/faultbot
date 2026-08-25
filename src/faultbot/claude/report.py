"""The shape of a diagnosis, and the checks that make its numbers mean things.

Lives beside the prompt that asks for this shape: CONTRACT states the fields and the confidence rubric, and
this enforces them. Change one and the other has to follow.

The model's own confidence is not trusted. Every number it produces is capped by what it actually did: a
hypothesis resting on nothing is speculation whatever it claims, and one that never read the code cannot have
established a mechanism. Code references are verified against the worktree, so a confident citation of a file
that does not exist cannot survive.

A reply that is not valid JSON degrades to prose rather than failing — a worse-formatted answer beats no
answer at 3am.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from pathlib import Path

log = logging.getLogger(__name__)

MAX_FINDINGS = 4
MAX_NEXT_CHECKS = 4
CERTAIN = 0.95  # never higher, whatever the model says
NO_MECHANISM = 0.84  # ceiling without code read at the deployed revision
SPECULATION = 0.34  # ceiling with nothing to rest on

_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$", re.MULTILINE)


@dataclass
class Finding:
    hypothesis: str
    confidence: float
    reasoning: str
    sources: list[str] = field(default_factory=list)
    code_refs: list[str] = field(default_factory=list)
    next_checks: list[str] = field(default_factory=list)


@dataclass
class Report:
    summary: str
    findings: list[Finding] = field(default_factory=list)
    prose: str = ""  # set instead of findings when the reply was not JSON


def _strings(value: object, limit: int | None = None) -> list[str]:
    """The strings in what should have been a list of them, and nothing else.

    The reply is model output, so every field is a suggestion rather than a guarantee: a bare string here
    would otherwise be iterated character by character and silently become a list of one-letter entries.
    """
    if not isinstance(value, list):
        return []
    out = [v for v in value if isinstance(v, str)]
    return out[:limit] if limit else out


def _verified(refs: list[str], cwd: Path | None) -> list[str]:
    """Keep only `path:line` references naming a file inside the worktree."""
    root = cwd.resolve() if cwd else None
    out = []
    for ref in refs:
        if ":" not in ref:
            continue
        path = ref.rsplit(":", 1)[0]
        if root is None:
            out.append(ref)
            continue
        # `root / path` yields path itself when it is absolute, so an
        # unresolvable ref could otherwise be "verified" against a file
        # outside the tree entirely.
        target = (root / path).resolve()
        if target.is_relative_to(root) and target.exists():
            out.append(ref)
        else:
            log.info("dropped unresolvable code ref %r", ref)
    return out


def _capped(confidence: float, sources: list[str], refs: list[str]) -> float:
    if confidence != confidence:  # JSON permits NaN; nothing survives it
        return 0.0
    if not sources:
        confidence = min(confidence, SPECULATION)
    elif not refs:
        confidence = min(confidence, NO_MECHANISM)
    return round(min(max(confidence, 0.0), CERTAIN), 2)


def parse(text: str, cwd: Path | None = None) -> Report:
    raw = _FENCE.sub("", text).strip()
    try:
        body = json.loads(raw[raw.index("{") : raw.rindex("}") + 1])
    except (ValueError, json.JSONDecodeError):
        log.warning("reply was not JSON; falling back to prose")
        return Report(summary="", prose=text)

    if not isinstance(body, dict):
        return Report(summary="", prose=text)

    findings = []
    for item in body.get("findings", []) or []:
        if not isinstance(item, dict):
            continue
        sources = _strings(item.get("sources"))
        refs = _verified(_strings(item.get("code_refs")), cwd)
        try:
            claimed = float(item.get("confidence") or 0.0)
        except (TypeError, ValueError):
            claimed = 0.0
        findings.append(
            Finding(
                hypothesis=str(item.get("hypothesis", "?")),
                confidence=_capped(claimed, sources, refs),
                reasoning=str(item.get("reasoning", "")),
                sources=sources,
                code_refs=refs,
                next_checks=_strings(item.get("next_checks"), MAX_NEXT_CHECKS),
            )
        )

    # Rank first, then trim: the cap can reorder findings, so truncating the
    # model's own order would sometimes discard the strongest one.
    findings.sort(key=lambda f: -f.confidence)
    return Report(summary=str(body.get("summary", "")), findings=findings[:MAX_FINDINGS])
