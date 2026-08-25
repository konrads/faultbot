"""Turn alert text into the fields the tools need.

Every observability tool takes an `at` and a `minutes`. Without this the agent invents them, and a window that
is off by an hour makes the baselines compare the wrong periods — which is worse than no baseline, because the
scores still look authoritative.

Deliberately deterministic. An LLM pass would read more formats, but this runs before the agent, has to be
right about time, and is trivial to test.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from . import services

# How far back a tool query reaches by default. Wide enough to contain the
# onset of a fault that alerted late, narrow enough that the baselines compare
# comparable periods.
WINDOW = timedelta(minutes=float(os.getenv("LOOKBACK_WINDOW_MINS", "120")))

# Ordered: the most explicit format wins.
_STAMPS = [
    # 2026-08-23T14:04:00Z / 2026-08-23 14:04:00+00:00
    re.compile(
        r"\b(\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(:\d{2})?"
        r"(Z|[+-]\d{2}:?\d{2})?)\b"
    ),
    # 14:04Z, 14:04 UTC, 14:04:33 UTC — a time of day, no date
    re.compile(r"\b(\d{2}:\d{2}(:\d{2})?)\s*(?:Z|UTC)\b", re.IGNORECASE),
]


@dataclass
class Alert:
    raw: str
    service: str | None  # None when no known service is named
    at: datetime  # when the fault happened, UTC
    lookback: timedelta = WINDOW

    @property
    def window(self) -> tuple[datetime, datetime]:
        return self.at - self.lookback, self.at + timedelta(minutes=5)

    def render(self) -> str:
        a, b = self.window
        minutes = int(self.lookback.total_seconds() // 60)
        return (
            f"ALERT: {self.raw}\n\n"
            f"service: {self.service or 'not named — work it out'}\n"
            f"at: {self.at.isoformat()}\n"
            f"window: {a.isoformat()} .. {b.isoformat()}\n"
            f"Use `at` and minutes={minutes} for tool calls unless you "
            f"have reason to widen them."
        )


def _timestamp(text: str, posted: datetime) -> datetime:
    """A timestamp from the alert text, or when it was posted.

    A bare time of day is dated from the posting day, and assumed to be just before it — an alert naming 23:50
    posted at 00:05 is about yesterday.
    """
    for pattern in _STAMPS:
        m = pattern.search(text)
        if not m:
            continue
        raw = m.group(1)
        try:
            if "-" in raw:  # carries a date
                return datetime.fromisoformat(raw.replace(" ", "T")).astimezone(UTC)
            hh, mm, *ss = (int(p) for p in raw.split(":"))
            at = posted.replace(hour=hh, minute=mm, second=ss[0] if ss else 0, microsecond=0)
            return at - timedelta(days=1) if at > posted else at
        except ValueError:
            continue
    return posted


def parse(text: str, posted: datetime) -> Alert:
    return Alert(raw=text.strip(), service=services.mentioned(text), at=_timestamp(text, posted))


def posted_at(slack_ts: str) -> datetime:
    """Slack message ids are epoch seconds, and are the fallback alert time."""
    return datetime.fromtimestamp(float(slack_ts), UTC)
