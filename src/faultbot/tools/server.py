"""The observability tools, and the in-process MCP server holding them.

Tool descriptions carry the guidance, not the briefing — they are what the agent reads when deciding
what to call and how.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from functools import wraps

from claude_agent_sdk import create_sdk_mcp_server, tool

from .. import alert
from ..config import settings
from ..services import SERVICES, Service, fanout
from . import deployments, prometheus, splunk

log = logging.getLogger(__name__)

# What every tool handler looks like: arguments in, an MCP result out.
Handler = Callable[[dict], Awaitable[dict]]


def _reports_failure(handler: Handler) -> Handler:
    """Turn any exception into a tool error the agent can act on.

    A tool that raised means UNKNOWN, and the agent has to be told so rather than left to infer it.
    """

    @wraps(handler)
    async def wrapper(args: dict) -> dict:
        try:
            return await handler(args)
        except Exception as e:
            # A backend being down is expected, not a crash, and a traceback
            # per tool call buries everything else.
            log.warning("%s failed: %s: %s", handler.__name__, type(e).__name__, e)
            log.debug("%s traceback", handler.__name__, exc_info=e)
            return _error(
                f"{type(e).__name__}: {e} — the tool failed, so this is UNKNOWN, not a clean "
                f"result. Say which checks failed in your conclusion."
            )

    return wrapper


# Deploys reach further back than logs or metrics: a release hours before the
# symptom is still the likeliest cause, and the history is cheap to read.
DEFAULT_DEPLOY_MINUTES = 24 * 60


@tool(
    "logs",
    "Log signatures for a service, ranked by how ANOMALOUS they are rather than how many times they fired. Lines "
    "are clustered with their variable parts collapsed, then scored against the same clock window 1 and 7 days "
    "ago: a signature that never appeared before scores near 1.0, one firing at its usual rate scores 0.0. Start "
    "here, not with a raw search. `at` is ISO8601 UTC; `minutes` is how far back to look.",
    {"service": str, "at": str, "minutes": int},
)
@_reports_failure
async def logs(args: dict) -> dict:
    svc = _service(args["service"])
    if not svc.splunk_index:
        return _result(f"{svc.name} has no splunk_index defined, so its logs cannot be searched. This is UNKNOWN.")
    at, window = _when(args["at"]), _window(args)
    sigs = await splunk.signatures(svc, at, window)
    if not sigs:
        return _result(
            "no log lines in the window — this is not evidence of health; check the service's index and sourcetype."
        )
    top = splunk.worth_reading(sigs)
    head = f"{len(sigs)} signatures, {len(top)} shown"
    link = splunk.search_link(svc.spl(), at - window, at + alert.TAIL)
    if link:
        head += f"\nopen in splunk: {link}"
    if not sigs[0].baselined:
        head += (
            " — WARNING: no baseline window could be read, so these are "
            "ordered by count and nothing here is known to be novel"
        )
    return _result(head + ":\n\n" + "\n".join(s.render() for s in top))


@tool(
    "splunk_search",
    "Run raw SPL when you need something `logs` cannot answer: following a single id across services, checking a "
    "service outside the sweep, or drilling into one signature. Omit the leading `search`. Times are ISO8601 UTC. "
    f"Capped at {splunk.MAX_ROWS} rows — narrow with stats or timechart rather than asking for raw lines.",
    {"spl": str, "earliest": str, "latest": str},
)
@_reports_failure
async def splunk_search(args: dict) -> dict:
    spl, earliest, latest = args["spl"], _when(args["earliest"]), _when(args["latest"])
    rows = await splunk.search(spl, earliest, latest)
    if not rows:
        return _result("no results — the search matched nothing. This is not evidence of health; check the SPL first.")
    link = splunk.search_link(spl, earliest, latest)
    body = json.dumps(rows[: splunk.MAX_ROWS], default=str)[:14000]
    return _result(f"open in splunk: {link}\n\n{body}" if link else body)


@tool(
    "metrics",
    "When a metric changed level, for every series a query returns. Use this to date the onset before reasoning "
    "about cause: the service whose metric turned first is the root candidate, and the ones that turned later are "
    "usually downstream victims. Reports the sharpest sustained change, comparing means either side rather than "
    "adjacent points, so a single scrape blip is not read as an onset. Pass a `service` plus a `metric` name — "
    "`throughput` by default, or whatever else that service records: call `topology` to see. Pass a raw PromQL "
    "`query` instead for anything not covered. `at` is ISO8601 UTC; `minutes` is how far back.",
    {"service": str, "metric": str, "query": str, "at": str, "minutes": int},
)
@_reports_failure
async def metrics(args: dict) -> dict:
    query = args.get("query", "")
    if not query:
        svc = _service(args["service"])
        name = args.get("metric") or "throughput"
        if name not in svc.metrics:
            return _result(
                f"{svc.name} records no {name!r} metric. It has: "
                f"{sorted(svc.metrics) or 'none at all'}. Pass a "
                f"raw `query` if you know the metric name."
            )
        query = svc.metrics[name]
    window = _window(args)
    text = await prometheus.describe_onset(query, _when(args["at"]), window)
    link = prometheus.graph_link(query, int(window.total_seconds() // 60))
    return _result(f"{text}\n\nopen in prometheus: {link}" if link else text)


MAX_SERIES = 10
MAX_POINTS = 200


@tool(
    "promql",
    "Run a raw PromQL range query and get the datapoints back, when you need the shape of a series rather than "
    "just where it turned. Times are ISO8601 UTC; `step` is a Prometheus duration such as 1m or 5m. At most "
    f"{MAX_SERIES} series and {MAX_POINTS} points each — widen `step` or narrow the query rather than reading a "
    "truncated series.",
    {"query": str, "start": str, "end": str, "step": str},
)
@_reports_failure
async def promql(args: dict) -> dict:
    series = await prometheus.query_range(
        args["query"], _when(args["start"]), _when(args["end"]), args.get("step", "1m")
    )
    if not series:
        return _result("the query matched no series — check the metric name.")

    body = "\n\n".join(
        f"{s.name}\n" + "\n".join(f"  {t:%H:%M:%S}  {v:.6g}" for t, v in s.points[:MAX_POINTS])
        for s in series[:MAX_SERIES]
    )
    # Say when the answer is partial: reasoning over a silently cut series is
    # the mistake every other tool here avoids inviting.
    cut = [
        what
        for what, shown, total in (
            ("series", MAX_SERIES, len(series)),
            ("points", MAX_POINTS, max(len(s.points) for s in series)),
        )
        if total > shown
    ]
    if cut:
        body += f"\n\nTRUNCATED — {' and '.join(cut)} were cut."
    return _result(body)


@tool(
    "topology",
    "What a service depends on, and what is known about where to observe it. Use it to decide where to look next: "
    "an ingestion problem is usually caused by something the alerting service depends on, and the services that "
    "depend on IT are usually victims rather than causes. Omit `service` to list everything known.",
    {"service": str},
)
@_reports_failure
async def topology(args: dict) -> dict:
    name = args.get("service", "")
    if not name:
        return _result("known services: " + ", ".join(sorted(SERVICES)))
    svc = _service(name)
    return _result(
        json.dumps(
            {
                "repo": svc.repo,
                "depends_on": svc.depends_on,
                "dependency_walk": fanout(svc.name),
                "depended_on_by": [s.name for s in SERVICES.values() if svc.name in s.depends_on],
                "splunk": {"index": svc.splunk_index, "sourcetype": svc.splunk_sourcetype},
                "metrics": svc.metrics,
                "hot_patterns": svc.hot_patterns,
            },
            indent=2,
        )
    )


@tool(
    "deploys",
    "Releases of a service in the window, newest first, with the commit each one put into production. Check this "
    "early for every service in the chain: a deploy inside the window is the most common cause and the cheapest "
    "to act on. The commit of the release BEFORE the window is the code that was working — `git diff "
    "<that>..<current>` in that service's directory is usually the fastest way to the cause. Correlation is "
    "not proof; say so, but still rank it first when the timing fits. `at` is ISO8601 UTC; `minutes` is how "
    "far back to look; a day by default.",
    {"service": str, "at": str, "minutes": int},
)
@_reports_failure
async def deploys(args: dict) -> dict:
    svc = _service(args["service"])
    window = _window(args, DEFAULT_DEPLOY_MINUTES)
    when = _when(args["at"])
    rows = await deployments.history(svc.name, when, window)
    if not rows:
        if not await deployments.tracked(svc.name, when):
            return _error(
                f"the deployments repo has no record of {svc.name} at all, so whether it was released is "
                f"UNKNOWN. Do not read this as evidence that nothing shipped."
            )
        return _result(
            f"no releases of {svc.name} in the {_hours(window)} before the alert. That is a real finding: "
            f"this fault has no deploy of ours behind it, unless the deployments repo is not the whole story."
        )
    return _result("\n".join(f"{r['at']}  {r['commit'][:12]}  {r['author']}: {r['subject']}" for r in rows))


async def unavailable() -> dict[str, str]:
    """Which tools will not work this run, and why.

    Checked once before the agent starts rather than discovered a turn at a
    time. An investigation can still be worth having without logs; one that
    spends five turns finding out cannot.
    """
    checks = {
        ("logs", "splunk_search"): splunk.unavailable_reason(),
        ("metrics", "promql"): prometheus.unavailable_reason(),
        ("deploys",): deployments.unavailable_reason(),
    }
    results = await asyncio.gather(*checks.values())
    # The reason is a hint, not a diagnosis of our own plumbing; the full
    # error is in the log.
    return {name: why.split(" [")[0][:120] for names, why in zip(checks, results, strict=True) if why for name in names}


MCP_NAME = "obs"
TOOLS = [logs, splunk_search, metrics, promql, topology, deploys]

# Which argument says what a call was about, for the progress crumb; first
# match wins. Beside the tool list, so a tool cannot be added without deciding
# how it reads while it runs.
CRUMB_ARGS = {
    "logs": ("service",),
    "splunk_search": ("spl",),
    "metrics": ("service", "query"),
    "promql": ("query",),
    "topology": ("service",),
    "deploys": ("service",),
}

_undescribed = {t.name for t in TOOLS} - set(CRUMB_ARGS)
if _undescribed:
    raise RuntimeError(f"no crumb argument for {sorted(_undescribed)} — add one to CRUMB_ARGS")

mcp_server = create_sdk_mcp_server(MCP_NAME, tools=TOOLS)

# What `allowed_tools` has to name for these to be callable. Derived from the
# same MCP_NAME the server is registered under, so the two cannot drift.
TOOL_NAMES = [f"mcp__{MCP_NAME}__{t.name}" for t in TOOLS]


def _result(text: str) -> dict:
    return {"content": [{"type": "text", "text": text}], "isError": False}


def _error(text: str) -> dict:
    """A result the agent must read as UNKNOWN rather than as an answer."""
    return {"content": [{"type": "text", "text": text}], "isError": True}


def _window(args: dict, default: int | None = None) -> timedelta:
    """The window the agent named, or the configured alert window.

    The default follows `LOOKBACK_WINDOW_MINS` rather than repeating a literal
    that would drift from it, and is resolved per call, not at import.
    """
    if default is None:
        default = int(settings().lookback.total_seconds() // 60)
    return timedelta(minutes=args.get("minutes", default))


def _hours(window: timedelta) -> str:
    """A window as someone would say it, rather than in minutes."""
    minutes = int(window.total_seconds() // 60)
    return f"{minutes}m" if minutes < 120 else f"{minutes // 60}h"


def _when(value: str) -> datetime:
    return datetime.fromisoformat(value)


def _service(name: str) -> Service:
    """Resolve a service, or raise with the list of names that do exist."""
    if name not in SERVICES:
        raise KeyError(f"unknown service {name!r}. Known: {sorted(SERVICES)}")
    return SERVICES[name]
