"""Rendering has to fit inside limits Slack does not tell you about."""

import json

from faultbot.claude.report import Finding, parse
from faultbot.slack import render


def test_a_link_is_measured_by_what_it_displays():
    """`<url|label>` shows as the label, so the raw string is not the length."""
    shown = render._shown("see <https://example.com/a/very/long/path/indeed|pool.py:10> and `x`")
    assert shown == len("see pool.py:10 and x")


def test_prose_is_split_into_pieces_that_render_whole():
    text = " ".join(f"Sentence number {i} with some words in it." for i in range(12))
    chunks = render._chunks(text)
    assert len(chunks) > 1
    assert all(render._shown(chunk) <= render.VISIBLE for chunk in chunks)
    assert " ".join(chunks) == text


def test_a_single_long_sentence_is_not_cut_mid_clause():
    sentence = "word " * 200
    assert render._chunks(sentence.strip()) == [sentence.strip()]


def test_identifiers_are_set_apart_and_commits_linked():
    out = render._rich(
        "release() raises PoolExhausted when max_idle is 0; see 8c047d8",
        {"8c047d8": "https://host/commit/8c047d8"},
    )
    assert "`release()`" in out
    assert "`PoolExhausted`" in out
    assert "`max_idle`" in out
    assert "<https://host/commit/8c047d8|`8c047d8`>" in out


def test_hex_words_are_not_commits():
    assert render._rich("the pool was defaced", {}) == "the pool was defaced"


def test_already_formatted_spans_are_left_alone():
    text = "see `max_idle` and <https://x|metrics: gateway_pool_utilisation>"
    assert render._rich(text, {}) == text


def test_an_over_long_message_is_cut_to_fit():
    assert len(render.failed("e" * 9000)) <= render.MAX_MESSAGE


def test_a_diagnosis_names_what_it_could_not_check():
    report = parse(json.dumps({"summary": "s", "findings": []}))
    message = render.diagnosis(report, {"logs": "unreachable"})
    assert any("ran without: logs" in str(block) for block in message.blocks)


def _provenance(finding) -> str:
    """The context line carrying sources and next checks."""
    blocks = render._finding(1, finding, {})
    return blocks[-1]["elements"][0]["text"]


def test_a_list_that_fits_is_shown_whole():
    finding = Finding("h", 0.9, "r", sources=[f"s{i}" for i in range(render.MAX_SOURCES)])
    line = _provenance(finding)
    assert "more" not in line
    assert line.endswith(f"s{render.MAX_SOURCES - 1}")


def test_a_longer_list_is_cut_and_says_how_many_it_dropped():
    """Silent truncation reads as an absence of evidence, so the count is part of the answer."""
    finding = Finding("h", 0.9, "r", sources=[f"s{i}" for i in range(render.MAX_SOURCES + 2)])
    line = _provenance(finding)
    assert line.endswith("+2 more")
    assert f"s{render.MAX_SOURCES}" not in line
