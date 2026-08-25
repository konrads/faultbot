"""What each service is: where its code lives, how to observe it, what it needs.

This is the thing that replaces a human's tribal knowledge of "what else do I
check". Without it the agent has to be told an index and a metric name; with
it, tools take a service name and the dependency walk decides what source to
stage. Keep it in version control and review it like code.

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
import os
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

log = logging.getLogger(__name__)

CONFIG = Path("services.toml")

# How far down the dependency graph to stage source and sweep. Two levels
# covers "the thing it calls, and the thing that calls".
DEPTH = int(os.getenv("DEPENDENCY_DEPTH", "2"))


@dataclass
class Deployment:
    """What is running for one service, as recorded by the deployments repo.

    Lives here rather than in the tool that reads it: `services`, `git`, the
    report parser and the Slack layer all need to name this type, and only
    this module is below all of them.
    """

    service: str
    repo: str
    commit: str


def repo_name(url: str) -> str:
    """The repo's short name, used as its directory inside a checkout.

    This is what the agent sees at the head of every path it cites, so it
    stays readable. A local path like `.` has no usable last component, so
    fall back to what it resolves to.

    Owned here because two unrelated modules depend on the same answer: `git`
    when it stages a tree, and the report parser when it reads a cited path
    back to the repo it came from.
    """
    # An ssh url separates host from path with `:`, not `/`, so a repo with
    # no owner segment — `git@host:api.git` — keeps the host without it.
    name = re.split(r"[/:]", url.rstrip("/"))[-1].removesuffix(".git")
    return name if name not in ("", ".", "..") else Path(url).resolve().name


@dataclass
class Service:
    name: str
    # Fallback only. The deployments repo is authoritative for both the url
    # and the revision; this is for services it does not cover.
    repo: str = ""
    # Browsable url for the repo, if it has one, so a cited file:line can be
    # linked rather than just named. GitHub/GitLab style paths are assumed.
    web: str = ""

    splunk_index: str = ""
    splunk_sourcetype: str = ""
    depends_on: list[str] = field(default_factory=list)

    # Which log lines are worth clustering. Pulling everything drowns the
    # scoring in routine INFO; pulling only ERROR misses the warning that
    # preceded it, so hot_patterns lets specific lower-level lines through.
    log_levels: list[str] = field(default_factory=lambda: ["ERROR", "WARN"])
    hot_patterns: list[str] = field(default_factory=list)

    # Where the log text lives in a Splunk event, if not `message`.
    message_field: str = "message"

    # name -> PromQL. `throughput` is the one the agent reaches for first, so
    # give every service one; `errors`, `latency` and `saturation` are the
    # conventional others.
    metrics: dict[str, str] = field(default_factory=dict)

    def spl(self) -> str:
        """The search that returns this service's interesting log lines."""
        parts = [f"index={self.splunk_index}"]
        if self.splunk_sourcetype:
            parts.append(f"sourcetype={self.splunk_sourcetype}")
        levels = " OR ".join(f"level={lv}" for lv in self.log_levels)
        hot = " OR ".join(f'"{p}"' for p in self.hot_patterns)
        # Either clause is enough: an ERROR, or a line matching a hot pattern
        # whatever its level.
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


def fanout(root: str, depth: int = DEPTH) -> list[str]:
    """Ordered, de-duplicated dependency walk from the alerting service.

    Breadth-first, so the closest dependencies come first — which is also the order they are most likely to be
    the cause.
    """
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


def repos(root: str | None, deployed: dict[str, Deployment] | None = None, depth: int = DEPTH) -> dict[str, str]:
    """{git url: commit} for the services worth having on disk.

    An unrecognised alert stages everything — better a slow investigation than one that cannot read the code.
    `deployed` is what the deployments repo said was running; a service missing from it falls back to its
    configured url at the branch tip, which SOURCES.md then flags as not deployed.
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
