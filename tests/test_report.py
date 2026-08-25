"""The model's confidence is not trusted; these are the checks that lower it."""

import json
import pathlib
import tempfile

import pytest

from faultbot.claude.report import CERTAIN, NO_CAUSE, SPECULATION, parse
from faultbot.services import SERVICES, Deployment, Service


@pytest.fixture
def catalog():
    """Restore the global catalog, so one test cannot fail another file."""
    original = dict(SERVICES)
    yield SERVICES
    SERVICES.clear()
    SERVICES.update(original)


TREE = pathlib.Path(tempfile.mkdtemp()).resolve()
(TREE / "svc").mkdir()
(TREE / "svc" / "pool.py").write_text("x")
(TREE / "FAULTBOT-SOURCES.md").write_text("x")
(TREE / "svc" / "SOURCES.md").write_text("x")


def reply(**finding):
    return json.dumps({"summary": "s", "findings": [{"hypothesis": "h", **finding}]})


def test_no_sources_is_speculation():
    report = parse(reply(confidence=0.99), TREE)
    assert report.findings[0].confidence == SPECULATION


def test_evidence_without_code_cannot_establish_a_cause():
    report = parse(reply(confidence=0.99, sources=["logs"]), TREE)
    assert report.findings[0].confidence == NO_CAUSE


def test_code_read_allows_the_top_band_but_never_certainty():
    report = parse(reply(confidence=1.0, sources=["logs"], code_refs=["svc/pool.py:1"]), TREE)
    assert report.findings[0].confidence == CERTAIN


def test_citing_our_manifest_does_not_pass_for_reading_code():
    report = parse(reply(confidence=0.99, sources=["logs"], code_refs=["FAULTBOT-SOURCES.md:1"]), TREE)
    assert report.findings[0].code_refs == []
    assert report.findings[0].confidence == NO_CAUSE


def test_a_staged_repo_may_have_its_own_sources_file():
    report = parse(reply(confidence=0.9, sources=["logs"], code_refs=["svc/SOURCES.md:1"]), TREE)
    assert report.findings[0].code_refs == ["svc/SOURCES.md:1"]


def test_a_reference_to_a_missing_file_is_discarded():
    report = parse(reply(confidence=0.95, sources=["logs"], code_refs=["svc/ghost.py:1"]), TREE)
    assert report.findings[0].code_refs == []
    assert report.findings[0].confidence == NO_CAUSE


def test_a_reference_outside_the_tree_is_discarded():
    report = parse(reply(confidence=0.95, sources=["logs"], code_refs=["/etc/passwd:1"]), TREE)
    assert report.findings[0].code_refs == []


def test_nan_is_not_a_confidence():
    report = parse('{"summary":"s","findings":[{"hypothesis":"h","confidence":NaN}]}', TREE)
    assert report.findings[0].confidence == 0.0


def test_a_string_where_a_list_belongs_is_ignored():
    """ "logs" must not be read as four one-letter sources."""
    report = parse(reply(confidence=0.9, sources="logs"), TREE)
    assert report.findings[0].sources == []
    assert report.findings[0].confidence == SPECULATION


def test_non_json_degrades_to_prose():
    report = parse("I could not do this.", TREE)
    assert report.prose == "I could not do this."
    assert report.findings == []


def test_findings_are_ranked_before_they_are_trimmed():
    weak = [{"hypothesis": f"h{i}", "confidence": 0.1, "sources": ["l"]} for i in range(5)]
    best = {"hypothesis": "BEST", "confidence": 0.8, "sources": ["l"]}
    report = parse(json.dumps({"summary": "s", "findings": [*weak, best]}), TREE)
    assert report.findings[0].hypothesis == "BEST"


def test_a_code_ref_links_to_its_own_repo(catalog):
    catalog["one"] = Service(name="one", web="https://host/one")
    catalog["two"] = Service(name="two", web="https://host/two")
    deployed = {
        "one": Deployment("one", "git@host:one.git", "aaa1111"),
        "two": Deployment("two", "git@host:two.git", "bbb2222"),
    }
    report = parse(reply(confidence=0.9, sources=["l"], code_refs=["two/pool.py:5"]), None, deployed)
    assert report.findings[0].links["two/pool.py:5"] == "https://host/two/blob/bbb2222/pool.py#L5"
