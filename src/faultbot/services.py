"""What each service is: where its code lives, how to observe it, what it needs.

The tribal knowledge of "what else do I check", written down. Tools take a service name; the dependency walk
decides what source to stage. Review it like code.

Loaded from `services.toml` in the working directory. Format:

    [block-ingestor]
    repo = "git@github.com:acme/block-ingestor.git"
    web = "https://github.com/acme/block-ingestor"
    splunk_index = "ingest"
    splunk_sourcetype = "k8s:block-ingestor"
    depends_on = ["solana-parser", "rpc-gateway", "kafka"]
    hot_patterns = ["backfill", "reorg"]
    [block-ingestor.metrics]
    throughput = "rate(blocks_ingested_total[1m])"
"""

from __future__ import annotations

import logging
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from .config import settings

log = logging.getLogger(__name__)

CONFIG = Path("services.toml")


@dataclass
class Deployment:
    """What is running for one service, per the deployments repo.

    Lives here, not in the tool that reads it: four modules need to name this type, and only this one is
    below all of them.
    """

    service: str
    repo: str
    commit: str


def repo_name(url: str) -> str:
    """The repo's short name, used as its directory inside a checkout.

    The agent sees this at the head of every path it cites, so it stays readable. A local path like `.` has
    no usable last component, so fall back to what it resolves to.

    Owned here because `git` needs it to stage a tree and the report parser needs it to read a cited path
    back to its repo.
    """
    # An ssh url separates host from path with `:`, so `git@host:api.git`
    # would keep the host if we split on `/` alone.
    name = re.split(r"[/:]", url.rstrip("/"))[-1].removesuffix(".git")
    return name if name not in ("", ".", "..") else Path(url).resolve().name


@dataclass
class Service:
    name: str
    # Fallback only: the deployments repo is authoritative for url and revision.
    repo: str = ""
    # Browsable url, so a cited file:line links rather than just names. GitHub/GitLab paths assumed.
    web: str = ""

    splunk_index: str = ""
    splunk_sourcetype: str = ""
    depends_on: list[str] = field(default_factory=list)

    # Which lines are worth clustering. Everything drowns the scoring in routine
    # INFO; ERROR alone misses the warning before it, so hot_patterns lets named
    # lower-level lines through.
    log_levels: list[str] = field(default_factory=lambda: ["ERROR", "WARN"])
    hot_patterns: list[str] = field(default_factory=list)

    # Where the log text lives in a Splunk event, if not `message`.
    message_field: str = "message"

    # name -> PromQL. The agent reaches for `throughput` first, so give every
    # service one; `errors`, `latency`, `saturation` are the conventional rest.
    metrics: dict[str, str] = field(default_factory=dict)

    def spl(self) -> str:
        """The search that returns this service's interesting log lines."""
        parts = [f"index={self.splunk_index}"]
        if self.splunk_sourcetype:
            parts.append(f"sourcetype={self.splunk_sourcetype}")
        levels = " OR ".join(f"level={lv}" for lv in self.log_levels)
        hot = " OR ".join(f'"{p}"' for p in self.hot_patterns)
        # Either is enough: an ERROR, or a hot pattern at any level.
        clauses = [f"({c})" for c in (levels, hot) if c]
        if clauses:
            parts.append("(" + " OR ".join(clauses) + ")")
        return " ".join(parts) + f" | fields _time,{self.message_field},_raw"


def load(path: str | Path) -> dict[str, Service]:
    path = Path(path)
    if not path.exists():
        log.warning("no service definitions at %s — tools cannot resolve names", path)
        return {}
    out = {}
    for name, body in tomllib.loads(path.read_text()).items():
        try:
            out[name] = Service(name=name, **body)
        except TypeError as e:
            raise ValueError(f"{path}: [{name}]: {e}") from None
    return out


SERVICES: dict[str, Service] = load(CONFIG)


def source_link(service: str, commit: str, path: str, line: str) -> str:
    """A url for one file:line at one commit, or "" if the repo has no web ui.

    The path arrives relative to the staged tree, whose first component is the
    checkout directory, so that component is dropped.
    """
    svc = SERVICES.get(service)
    if not svc or not svc.web:
        return ""
    inside = path.split("/", 1)[1] if "/" in path else path
    at = commit or "HEAD"
    return f"{svc.web.rstrip('/')}/blob/{at}/{inside}#L{line}"


def commit_link(service: str, commit: str) -> str:
    """A url for one commit, or "" if the repo has no web ui."""
    svc = SERVICES.get(service)
    return f"{svc.web.rstrip('/')}/commit/{commit}" if svc and svc.web else ""


def fanout(root: str, depth: int | None = None) -> list[str]:
    """Ordered, de-duplicated dependency walk from the alerting service.

    Breadth-first: closest dependencies first, which is also likeliest-cause order.
    `depth` defaults to `DEPENDENCY_DEPTH`, resolved per call rather than baked
    into the signature at import.
    """
    depth = settings().dependency_depth if depth is None else depth
    order: list[str] = []
    frontier = [(root, 0)]
    while frontier:
        name, distance = frontier.pop(0)
        if name in order or name not in SERVICES:
            continue
        order.append(name)
        if distance < depth:
            frontier += [(dep, distance + 1) for dep in SERVICES[name].depends_on]
    return order


def mentioned(text: str) -> str | None:
    """The service an alert is about, by name match.

    Longest name first, so `solana-parser` wins over a hypothetical `parser`.
    """
    for name in sorted(SERVICES, key=len, reverse=True):
        if name in text:
            return name
    return None


def repos(root: str | None, deployed: dict[str, Deployment] | None = None, depth: int | None = None) -> dict[str, str]:
    """{git url: commit} for the services worth having on disk.

    An unrecognised alert stages everything: better slow than unable to read the code. A service the
    deployments repo does not cover falls back to its configured url at the branch tip, which FAULTBOT-SOURCES.md
    flags as not deployed.
    """
    deployed = deployed or {}
    out = {}
    for name in fanout(root, depth) if root else list(SERVICES):
        record = deployed.get(name)
        if record:
            out[record.repo] = record.commit
        elif SERVICES[name].repo:
            out.setdefault(SERVICES[name].repo, "")
    return out
