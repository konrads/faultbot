"""The shape of a diagnosis, and the checks that make its numbers mean things.

`knowledge/prompts/contract.md` asks for this shape; this enforces it. Change one and the other follows.

The model's confidence is not trusted. Every number is capped by what it actually did: a hypothesis resting
on nothing is speculation whatever it claims, and one that never read code has established no cause. Code refs
are checked against the worktree, so a confident citation of a file that does not exist cannot survive.

A reply that is not valid JSON degrades to prose — a worse-formatted answer beats none at 3am.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from pathlib import Path

from ..git import MANIFEST
from ..services import Deployment, commit_link, repo_name, source_link

log = logging.getLogger(__name__)

# How much of each field survives. One decision, here; render shows what it is given.
MAX_FINDINGS = 4
MAX_NEXT_CHECKS = 2
MAX_SOURCES = 6
MAX_CODE_REFS = 5
CERTAIN = 0.95  # never higher, whatever the model says
NO_CAUSE = 0.84  # ceiling without code read at the deployed revision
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
    # `path:line` -> browsable url, filled in where the repo has a web ui.
    links: dict[str, str] = field(default_factory=dict)


@dataclass
class Report:
    summary: str
    findings: list[Finding] = field(default_factory=list)
    # commit id -> url, keyed by full sha and short form, since the model
    # writes whichever it saw.
    commits: dict[str, str] = field(default_factory=dict)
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
    """Keep only `path:line` references naming source inside the worktree.

    Our own manifest is refused even though it resolves: we wrote it, it is always there, and citing it
    would pass for having read code and lift the cap that says otherwise. Matched by path rather than by
    name, so a staged repo's own file of that name still counts.
    """
    root = cwd.resolve() if cwd else None
    out = []
    for ref in refs:
        if ":" not in ref:
            continue
        path = ref.rsplit(":", 1)[0]
        if root is None:
            out.append(ref)
            continue
        # `root / path` yields path itself when absolute, so a ref could
        # otherwise be "verified" against a file outside the tree.
        target = (root / path).resolve()
        if target == root / MANIFEST:
            log.info("dropped code ref to our own manifest %r", ref)
            continue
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
        confidence = min(confidence, NO_CAUSE)
    return round(min(max(confidence, 0.0), CERTAIN), 2)


def _links(refs: list[str], deployed: dict[str, Deployment]) -> dict[str, str]:
    """A browsable url per `path:line`, where the repo has a web ui.

    The path's first component is the checkout directory, so it decides which service's url and commit the
    ref belongs to. Matching on anything else links a file into a repo it is not in.
    """
    by_directory = {repo_name(record.repo): (name, record) for name, record in deployed.items()}
    out = {}
    for ref in refs:
        path, _, line = ref.rpartition(":")
        directory = path.split("/", 1)[0]
        if directory not in by_directory:
            continue
        name, record = by_directory[directory]
        url = source_link(name, record.commit, path, line)
        if url:
            out[ref] = url
    return out


def _commits(deployed: dict[str, Deployment]) -> dict[str, str]:
    out = {}
    for name, record in deployed.items():
        url = commit_link(name, record.commit)
        if url:
            out[record.commit] = url
            out[record.commit[:7]] = url
            out[record.commit[:12]] = url
    return out


def parse(text: str, cwd: Path | None = None, deployed: dict[str, Deployment] | None = None) -> Report:
    raw = _FENCE.sub("", text).strip()
    try:
        body = json.loads(raw[raw.index("{") : raw.rindex("}") + 1])
    except (ValueError, json.JSONDecodeError):
        log.warning("reply was not JSON; falling back to prose")
        return Report(summary="", prose=text, commits=_commits(deployed or {}))

    if not isinstance(body, dict):
        return Report(summary="", prose=text, commits=_commits(deployed or {}))

    findings = []
    for item in body.get("findings", []) or []:
        if not isinstance(item, dict):
            continue
        sources = _strings(item.get("sources"), MAX_SOURCES)
        refs = _verified(_strings(item.get("code_refs"), MAX_CODE_REFS), cwd)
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
                links=_links(refs, deployed or {}),
            )
        )

    # Rank, then trim: the caps reorder findings, so trimming the model's own
    # order would sometimes discard the strongest.
    findings.sort(key=lambda f: -f.confidence)
    return Report(
        summary=str(body.get("summary", "")),
        findings=findings[:MAX_FINDINGS],
        commits=_commits(deployed or {}),
    )
