"""Splunk: log signatures ranked by novelty, plus a raw search escape hatch.

The ranking is the point. Raw log volume is unreadable and the loudest errors are usually the ones that are
always loud. What matters is which signatures are NEW relative to the same clock window on previous days — a
line that fired twelve times and never before is the story; one that fired ten thousand times and also fired
ten thousand times last week is furniture.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import math
import os
import re
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta

import aiohttp

log = logging.getLogger(__name__)

HOST = os.getenv("SPLUNK_HOST", "")
PORT = int(os.getenv("SPLUNK_PORT", "8089"))
TOKEN = os.getenv("SPLUNK_TOKEN", "")
VERIFY_SSL = os.getenv("SPLUNK_VERIFY_SSL", "1") != "0"
TIMEOUT = aiohttp.ClientTimeout(total=float(os.getenv("SPLUNK_TIMEOUT", "60")))

MAX_ROWS = 120  # what a raw search returns to the agent
BASELINE_DAYS = (1, 7)  # same clock window, this many days back

# Collapse the variable parts of a line so near-identical lines cluster.
_SUBS = [
    (re.compile(r"\b0x[0-9a-f]{6,}\b", re.IGNORECASE), "<hex>"),
    (re.compile(r"\b[1-9A-HJ-NP-Za-km-z]{32,44}\b"), "<id>"),
    (
        re.compile(
            r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-"
            r"[0-9a-f]{4}-[0-9a-f]{12}\b",
            re.IGNORECASE,
        ),
        "<uuid>",
    ),
    (re.compile(r"\b\d{4}-\d{2}-\d{2}[T ][\d:.]+\b"), "<ts>"),
    (re.compile(r"\b\d+(\.\d+)?(ms|s|us|ns|MB|GB|KB)\b"), "<dur>"),
    (re.compile(r"\b\d+\.\d+\.\d+\.\d+(:\d+)?\b"), "<ip>"),
    # Every standalone integer, not just long ones: counts like "8 idle of
    # 64" vary run to run and are exactly what should cluster together.
    (re.compile(r"\b\d+\b"), "<n>"),
]


def normalise(line: str) -> str:
    s = line.strip()
    for pat, rep in _SUBS:
        s = pat.sub(rep, s)
    return re.sub(r"\s+", " ", s)[:300]


@dataclass
class Signature:
    sig: str
    example: str
    count: int
    baseline: float  # mean count across the baseline windows
    first_seen: datetime | None
    baselined: bool = True  # False when no baseline window could be read

    @property
    def score(self) -> float:
        """0..1. Novel signatures win; multiples of a baseline win less."""
        if not self.baselined:
            # No baseline loaded, so novelty is unknown. Scoring it as novel
            # would turn a failed query into the strongest evidence there is.
            return 0.0
        if self.baseline <= 0.5:
            # Genuinely new. Damped by how few times it actually fired, so a
            # single stray line does not outrank a new error firing steadily.
            return min(1.0, 0.75 + 0.25 * math.tanh(self.count / 20))
        ratio = self.count / self.baseline
        if ratio <= 1.5:
            return 0.0
        return min(0.7, 0.25 * math.log2(ratio))

    def render(self) -> str:
        seen = f" first@{self.first_seen:%H:%M:%SZ}" if self.first_seen else ""
        base = "UNKNOWN" if not self.baselined else "never" if self.baseline <= 0.5 else f"{self.baseline:.0f}"
        return f"[{self.score:.2f}] x{self.count} (baseline {base}){seen}\n    {self.example[:220]}"


async def search(spl: str, earliest: datetime, latest: datetime) -> list[dict]:
    """Run SPL and return result rows. Raises on transport or auth failure."""
    if not HOST or not TOKEN:
        raise RuntimeError("SPLUNK_HOST / SPLUNK_TOKEN are not set")
    url = f"https://{HOST}:{PORT}/services/search/jobs/export"
    data = {
        "search": spl if spl.strip().startswith("|") else f"search {spl}",
        "earliest_time": earliest.isoformat(),
        "latest_time": latest.isoformat(),
        "output_mode": "json",
    }
    async with aiohttp.ClientSession(timeout=TIMEOUT) as session:
        async with session.post(url, data=data, ssl=VERIFY_SSL, headers={"Authorization": f"Bearer {TOKEN}"}) as res:
            if res.status != 200:
                raise RuntimeError(f"splunk {res.status}: {(await res.text())[:200]}")
            body = await res.text()

    rows = []
    for line in body.splitlines():  # export streams one JSON per line
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if "result" in row:
            rows.append(row["result"])
    return rows


def _messages(rows: list[dict], field: str = "message") -> list[tuple[datetime | None, str]]:
    out = []
    for r in rows:
        msg = r.get(field) or r.get("_raw") or ""
        ts = None
        if r.get("_time"):
            with contextlib.suppress(ValueError):
                ts = datetime.fromisoformat(r["_time"])
        if msg:
            out.append((ts, msg))
    return out


async def signatures(service, at: datetime, lookback: timedelta) -> list[Signature]:
    """Cluster the window's log lines and score each against its baselines.

    `service` is a services.Service — it owns the query shape, so nothing site-specific lives in this module.
    """
    spl = service.spl()
    window = (at - lookback, at + timedelta(minutes=5))

    windows = [window] + [(window[0] - timedelta(days=d), window[1] - timedelta(days=d)) for d in BASELINE_DAYS]
    results = await asyncio.gather(*[search(spl, a, b) for a, b in windows], return_exceptions=True)

    if isinstance(results[0], BaseException):
        raise results[0]

    current = _messages(results[0], service.message_field)
    counts: Counter[str] = Counter()
    example: dict[str, str] = {}
    first: dict[str, datetime] = {}
    for ts, msg in current:
        s = normalise(msg)
        counts[s] += 1
        example.setdefault(s, msg)
        if ts and (s not in first or ts < first[s]):
            first[s] = ts

    # A baseline window that failed to load is dropped rather than counted as
    # zero — treating it as zero would make every signature look novel.
    baselines = [
        Counter(normalise(m) for _, m in _messages(r, service.message_field))
        for r in results[1:]
        if not isinstance(r, BaseException)
    ]

    out = [
        Signature(
            sig=s,
            example=example[s],
            count=n,
            baseline=(sum(b.get(s, 0) for b in baselines) / len(baselines) if baselines else 0.0),
            first_seen=first.get(s),
            baselined=bool(baselines),
        )
        for s, n in counts.items()
    ]
    return sorted(out, key=lambda x: (-x.score, -x.count))
