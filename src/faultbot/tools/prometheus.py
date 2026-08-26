"""Prometheus: when did the symptom start, and a raw query escape hatch.

`describe_onset` is the important one: ordering anomalies by first occurrence separates the service that
broke from the ones downstream that merely went quiet, and that ordering is only as good as the onset time.
"""

from __future__ import annotations

import logging
import urllib.parse
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import aiohttp

from .. import alert
from ..config import settings

log = logging.getLogger(__name__)

# The preflight is short, because it delays every investigation — including
# ones that can proceed without metrics.
PREFLIGHT = aiohttp.ClientTimeout(total=3)

MIN_SIDE = 3  # points either side of a candidate knee
MIN_CHANGE = 0.25  # ignore movement smaller than this, in either direction


async def unavailable_reason() -> str:
    """ "" if queries will work, else why they will not."""
    url = settings().prometheus_url
    if not url:
        return "PROMETHEUS_URL is not set"
    try:
        async with (
            aiohttp.ClientSession(timeout=PREFLIGHT) as session,
            session.get(f"{url}/api/v1/query", params={"query": "1"}) as res,
        ):
            # Any answer proves the host is good, so only a refused credential
            # means a query would really fail.
            return f"prometheus rejected the request ({res.status})" if res.status in (401, 403) else ""
    except Exception as e:  # noqa: BLE001 - any failure means unavailable
        return f"{type(e).__name__}: {e}"


def graph_link(query: str, minutes: int) -> str:
    """A url opening this query in the Prometheus graph UI."""
    url = settings().prometheus_url
    if not url:
        return ""
    params = urllib.parse.urlencode({"g0.expr": query, "g0.range_input": f"{minutes}m", "g0.tab": "0"})
    return f"{url}/graph?{params}"


@dataclass
class Series:
    labels: dict[str, str]
    points: list[tuple[datetime, float]]

    @property
    def name(self) -> str:
        return self.labels.get("__name__") or ",".join(f"{k}={v}" for k, v in sorted(self.labels.items()) if k != "job")


@dataclass
class Knee:
    at: datetime
    before: float
    after: float

    @property
    def drop(self) -> float:
        """Fractional change. Positive is a fall, negative is a rise."""
        return (self.before - self.after) / self.before if self.before else 0.0

    def render(self) -> str:
        verb = "fell" if self.drop > 0 else "rose"
        return f"{verb} {abs(self.drop):.0%} at {self.at:%Y-%m-%d %H:%M:%S}Z ({self.before:.4g} -> {self.after:.4g})"


async def query_range(query: str, start: datetime, end: datetime, step: str = "1m") -> list[Series]:
    """Run a PromQL range query. Raises on transport or query failure."""
    cfg = settings()
    if not cfg.prometheus_url:
        raise RuntimeError("PROMETHEUS_URL is not set")
    params = {"query": query, "step": step, "start": str(start.timestamp()), "end": str(end.timestamp())}
    timeout = aiohttp.ClientTimeout(total=cfg.http_timeout)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        async with session.get(f"{cfg.prometheus_url}/api/v1/query_range", params=params) as res:
            body = await res.json()
    if body.get("status") != "success":
        raise RuntimeError(f"prometheus: {body.get('error', 'unknown error')}")

    return [
        Series(
            labels=r.get("metric", {}),
            points=[(datetime.fromtimestamp(float(t), UTC), float(v)) for t, v in r.get("values", [])],
        )
        for r in body["data"]["result"]
    ]


def find_knee(points: list[tuple[datetime, float]]) -> Knee | None:
    """The sharpest sustained level change in a series, if there is one.

    Compares the mean before each candidate split against the mean after, and keeps the largest relative
    change. Means, not adjacent points, so a single scrape blip does not read as an onset.
    """
    if len(points) < 2 * MIN_SIDE:
        return None

    values = [v for _, v in points]
    prefix = [0.0]
    for v in values:
        prefix.append(prefix[-1] + v)

    best: Knee | None = None
    for i in range(MIN_SIDE, len(values) - MIN_SIDE + 1):
        before = prefix[i] / i
        after = (prefix[-1] - prefix[i]) / (len(values) - i)
        if not before:
            continue
        change = abs(before - after) / before
        if change >= MIN_CHANGE and (best is None or change > abs(best.drop)):
            best = Knee(at=points[i][0], before=before, after=after)
    return best


async def describe_onset(query: str, at: datetime, lookback: timedelta) -> str:
    """Human-readable onset for every series the query returns."""
    series = await query_range(query, at - lookback, at + alert.TAIL)
    if not series:
        return "the query matched no series — check the metric name"

    lines = []
    for s in series:
        k = find_knee(s.points)
        lines.append(f"{s.name}: {k.render() if k else 'no clear change'}")
    return "\n".join(lines)
