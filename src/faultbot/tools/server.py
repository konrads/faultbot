"""The observability tools, and the in-process MCP server holding them.

Tool descriptions carry the guidance, not the system prompt — they are what the agent reads when deciding
what to call and how.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta
from functools import wraps

from claude_agent_sdk import create_sdk_mcp_server, tool

from ..services import SERVICES, Service, fanout
from . import deployments, prometheus, splunk

log = logging.getLogger(__name__)


def _result(text: str, is_error: bool = False) -> dict:
    return {"content": [{"type": "text", "text": text}], "isError": is_error}


def _reports_failure(handler):
    """Turn any exception into a tool error the agent can act on.

    Every tool needs this and none should differ: a tool that raised means UNKNOWN, and the agent has to be
    told so in the result rather than left to infer it from a missing answer.
    """

    @wraps(handler)
    async def wrapper(args: dict) -> dict:
        try:
            return await handler(args)
        except Exception as e:
            log.warning("%s failed", handler.__name__, exc_info=e)
            return _result(
                f"{type(e).__name__}: {e} — the tool failed, so this is UNKNOWN, not a clean "
                f"result. Say which checks failed in your conclusion.",
                is_error=True,
            )

    return wrapper


def _when(value: str) -> datetime:
    return datetime.fromisoformat(value)


def _service(name: str) -> Service:
    """Resolve a service, or raise with the list of names that do exist."""
    if name not in SERVICES:
        raise KeyError(f"unknown service {name!r}. Known: {sorted(SERVICES)}")
    return SERVICES[name]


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
    sigs = await splunk.signatures(svc, _when(args["at"]), timedelta(minutes=args.get("minutes", 120)))
    if not sigs:
        return _result(
            "no log lines in the window — this is not evidence of health; check the service's index and sourcetype."
        )
    top = [s for s in sigs if s.score > 0.2][:25] or sigs[:10]
    head = f"{len(sigs)} signatures, {len(top)} shown"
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
    rows = await splunk.search(args["spl"], _when(args["earliest"]), _when(args["latest"]))
    if not rows:
        return _result("no results — the search matched nothing. This is not evidence of health; check the SPL first.")
    return _result(json.dumps(rows[: splunk.MAX_ROWS], default=str)[:14000])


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
    return _result(await prometheus.knee(query, _when(args["at"]), timedelta(minutes=args.get("minutes", 120))))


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
    # Say when the answer is partial. Reasoning over a silently cut series is
    # exactly the mistake every other tool here is careful not to invite.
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
    "<that>..<current>` in that service's directory is usually the fastest way to the mechanism. Correlation is "
    "not proof; say so, but still rank it first when the timing fits. `at` is ISO8601 UTC; `minutes` is how "
    "far back to look; a day by default.",
    {"service": str, "at": str, "minutes": int},
)
@_reports_failure
async def deploys(args: dict) -> dict:
    svc = _service(args["service"])
    minutes = args.get("minutes", 24 * 60)
    rows = await deployments.history(svc.name, _when(args["at"]), timedelta(minutes=minutes))
    if not rows:
        return _result(
            f"no releases of {svc.name} in the {minutes}m before the "
            f"alert. That is a real finding: this fault has no "
            f"deploy of ours behind it, unless the deployments "
            f"repo is not the whole story."
        )
    return _result("\n".join(f"{r['at']}  {r['commit'][:12]}  {r['author']}: {r['subject']}" for r in rows))


MCP_NAME = "obs"
TOOLS = [logs, splunk_search, metrics, promql, topology, deploys]

mcp_server = create_sdk_mcp_server(MCP_NAME, tools=TOOLS)

# What `allowed_tools` has to name for these to be callable. Derived from the
# same MCP_NAME the server is registered under, so the two cannot drift.
TOOL_NAMES = [f"mcp__{MCP_NAME}__{t.name}" for t in TOOLS]
