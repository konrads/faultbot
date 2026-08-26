"""Turn alert text into the fields the tools need.

Every tool takes an `at` and a `minutes`. Left to invent them, the agent compares the wrong periods and the
scores still look authoritative.

Deterministic on purpose: this has to be right about time, and is trivial to test.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from . import services
from .config import settings

# Faults are reported after they start, and the tail tells as much as the
# onset, so every window reaches past the alert.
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

    # Wide enough to contain the onset of a fault that alerted late, narrow
    # enough that the baselines stay comparable. Per instance, not per import,
    # so `LOOKBACK_WINDOW_MINS` is read when an alert is built.
    lookback: timedelta = field(default_factory=lambda: settings().lookback)

    @property
    def window(self) -> tuple[datetime, datetime]:
        """Back by `lookback`, and a little past the alert."""
        return self.at - self.lookback, self.at + TAIL

    @property
    def minutes(self) -> int:
        """The lookback as the tools take it."""
        return int(self.lookback.total_seconds() // 60)


def parse(text: str, posted: datetime) -> Alert:
    return Alert(raw=text.strip(), service=services.mentioned(text), at=_timestamp(text, posted))


def posted_at(slack_ts: str) -> datetime:
    """Slack message ids are epoch seconds; the fallback alert time."""
    return datetime.fromtimestamp(float(slack_ts), UTC)


def _timestamp(text: str, posted: datetime) -> datetime:
    """A timestamp from the alert text, or when it was posted.

    A bare time is dated from the posting day and assumed to precede it: 23:50 posted at 00:05 is yesterday.
    """
    for pattern in _STAMPS:
        found = pattern.search(text)
        if not found:
            continue
        raw = found.group(1)
        try:
            if "-" in raw:  # carries a date
                stamp = datetime.fromisoformat(raw.replace(" ", "T"))
                # The zone suffix is optional above; a naive stamp read as
                # host-local would shift the window and every baseline.
                return (stamp.replace(tzinfo=UTC) if stamp.tzinfo is None else stamp).astimezone(UTC)
            hh, mm, *ss = (int(p) for p in raw.split(":"))
            at = posted.replace(hour=hh, minute=mm, second=ss[0] if ss else 0, microsecond=0)
            return at - timedelta(days=1) if at > posted else at
        except ValueError:
            continue
    return posted
