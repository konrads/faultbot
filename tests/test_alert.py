"""Parsing has to be right about time: a wrong window compares wrong baselines."""

from datetime import UTC, datetime

import pytest

from faultbot.alert import parse, posted_at

POSTED = datetime(2026, 8, 24, 16, 0, tzinfo=UTC)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("at 2026-08-24T14:04:00Z", datetime(2026, 8, 24, 14, 4, tzinfo=UTC)),
        # no zone: UTC, not the host's local time
        ("at 2026-08-24T14:04:00", datetime(2026, 8, 24, 14, 4, tzinfo=UTC)),
        ("at 2026-08-24 14:04:00+02:00", datetime(2026, 8, 24, 12, 4, tzinfo=UTC)),
        ("since 14:04 UTC", datetime(2026, 8, 24, 14, 4, tzinfo=UTC)),
        # a bare time later than now is yesterday's
        ("broke at 23:50Z", datetime(2026, 8, 23, 23, 50, tzinfo=UTC)),
        # nothing to find: fall back to when it was posted
        ("no time here", POSTED),
    ],
)
def test_timestamp(text, expected):
    assert parse(text, POSTED).at == expected


def test_window_reaches_past_the_alert():
    alert = parse("at 2026-08-24T14:04:00Z", POSTED)
    start, end = alert.window
    assert start == datetime(2026, 8, 24, 12, 4, tzinfo=UTC)
    assert end == datetime(2026, 8, 24, 14, 9, tzinfo=UTC)
    assert alert.minutes == 120


def test_service_is_none_when_unrecognised():
    assert parse("something happened", POSTED).service is None


def test_posted_at_reads_a_slack_ts():
    assert posted_at("1787580000.000100") == datetime.fromtimestamp(1787580000.0001, UTC)
