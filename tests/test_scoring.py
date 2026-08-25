"""Log novelty and metric onset — the two judgements code makes, not the model."""

from datetime import UTC, datetime, timedelta

from faultbot.tools.prometheus import find_knee
from faultbot.tools.splunk import Signature, normalise

START = datetime(2026, 8, 24, 13, 0, tzinfo=UTC)


def test_variable_parts_collapse_into_one_signature():
    a = normalise("slot 312441 timed out after 1500ms from 10.0.0.1:8899")
    b = normalise("slot 312442 timed out after 1600ms from 10.0.0.2:8899")
    assert a == b


def test_small_counts_collapse_too():
    assert normalise("8 idle of 64") == normalise("0 idle of 8")


def test_a_novel_signature_scores_high():
    assert Signature("x", count=12, baseline=0.0, first_seen=None).score > 0.85


def test_a_signature_at_its_usual_rate_scores_zero():
    assert Signature("x", count=10000, baseline=10000, first_seen=None).score == 0.0


def test_a_spike_scores_between():
    score = Signature("x", count=400, baseline=100, first_seen=None).score
    assert 0.0 < score < 0.85


def test_an_unbaselined_signature_is_unknown_not_novel():
    """A failed baseline query must not become the strongest evidence there is."""
    signature = Signature("x", count=12, baseline=0.0, first_seen=None, baselined=False)
    assert signature.score == 0.0
    assert "UNKNOWN" in signature.render()


def points(before, after, at=10, total=30):
    return [(START + timedelta(minutes=i), before if i < at else after) for i in range(total)]


def test_a_step_is_found_at_the_step():
    knee = find_knee(points(1240.0, 180.0))
    assert knee is not None
    assert knee.at == START + timedelta(minutes=10)
    assert round(knee.drop, 2) == 0.85


def test_a_flat_series_has_no_onset():
    assert find_knee(points(1200.0, 1200.0)) is None


def test_a_rise_is_an_onset_too():
    knee = find_knee(points(40.0, 1200.0))
    assert knee is not None and knee.drop < 0


def test_too_few_points_to_judge():
    assert find_knee(points(1.0, 2.0, at=1, total=3)) is None
