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
LOOKBACK = timedelta(minutes=float(os.getenv("LOOKBACK_WINDOW_MINS", "120")))

# A fault is reported slightly after it starts, and the tail of it is as
# telling as the onset, so every window reaches a little past the alert.
TAIL = timedelta(minutes=5)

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
    lookback: timedelta = LOOKBACK

    @property
    def window(self) -> tuple[datetime, datetime]:
        """The span to investigate: back by `lookback`, and a little past the alert."""
        return self.at - self.lookback, self.at + TAIL

    @property
    def minutes(self) -> int:
        """The lookback as the tools take it."""
        return int(self.lookback.total_seconds() // 60)


def _timestamp(text: str, posted: datetime) -> datetime:
    """A timestamp from the alert text, or when it was posted.

    A bare time of day is dated from the posting day, and assumed to be just before it — an alert naming 23:50
    posted at 00:05 is about yesterday.
    """
    for pattern in _STAMPS:
        found = pattern.search(text)
        if not found:
            continue
        raw = found.group(1)
        try:
            if "-" in raw:  # carries a date
                stamp = datetime.fromisoformat(raw.replace(" ", "T"))
                # The zone suffix is optional in the pattern above, and a
                # naive stamp would otherwise be read as the host's local
                # time — shifting the window, and every baseline with it.
                return (stamp.replace(tzinfo=UTC) if stamp.tzinfo is None else stamp).astimezone(UTC)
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
