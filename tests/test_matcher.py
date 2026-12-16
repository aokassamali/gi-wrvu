from pathlib import Path

import pytest

from giwrvu.catalog import load_catalog
from giwrvu.extract.matcher import Matcher


@pytest.fixture(scope="module")
def matcher():
    return Matcher(load_catalog(Path(__file__).resolve().parents[1] / "sample/catalog"))


def test_context_keyword_priority_and_explicit_override(matcher):
    assert matcher.match("token").actions[0].action_id == "_ignore"
    assert matcher.match("EGD then colonoscopy token").actions[-1].action_id == "scope"
    assert matcher.match("token EGD", context="colon").actions[0].action_id == "piece"


def test_longest_case_insensitive_match_spans_flags_and_unknown_text(matcher):
    text = "?? Double TOKEN, tokensmith; red + utterly strange"
    result = matcher.match(text, context="colon")
    assert [a.action_id for a in result.actions] == ["stamp", "_included"]
    assert [text[slice(*a.span)] for a in result.actions] == ["Double TOKEN", "red"]
    assert result.actions[0].alias_flag == "check:variant"
    assert result.actions[0].origin == "rule"
    assert [u.text for u in result.unmapped] == ["tokensmith", "utterly strange"]
    assert all(text[slice(*u.span)] == u.text for u in result.unmapped)
    assert matcher.match("double, token", "colon").actions[0].action_id != "stamp"


@pytest.mark.parametrize(
    ("word", "ids"),
    [
        ("tokan", ["piece"]),
        ("tikan", []),
        ("triangxx", ["combine"]),
        ("triangxxx", []),
        ("rod", []),
        ("noisa", []),
        ("noise", ["_ignore"]),
        ("tokenizer", []),
        ("triangl", ["combine"]),
    ],
)
def test_typo_threshold_and_no_fuzzy_any(matcher, word, ids):
    result = matcher.match(word, context="colon")
    assert [a.action_id for a in result.actions] == ids
    assert bool(result.unmapped) == (not ids)
    assert not matcher.match("triangl", "egd").actions


@pytest.mark.parametrize(
    "phrase",
    [
        "pin x 2",
        "two stents",
        "2 stents",
        "pin x2",
        "stents in right and left hepatic ducts",
    ],
)
def test_counts_and_alias_sets(matcher, phrase):
    result = matcher.match(phrase, "ercp")
    assert result.actions[0].attrs["count"] == 2
    assert matcher.match("blue pin", "ercp").actions[0].attrs["duct"] == "pancreatic"
    assert matcher.match("reason", "colon").actions[0].attrs["screening"] is True


def test_attribute_capture_is_local(matcher):
    result = matcher.match("CBD pin, PD loop; pin in bile duct; hepatic pin", "ercp")
    assert [a.attrs["duct"] for a in result.actions] == [
        "biliary",
        "pancreatic",
        "biliary",
        "biliary",
    ]
    a, b = matcher.match(
        "token of sigmoid polyp and triangle of rectal polyp", "colon"
    ).actions
    assert a.attrs["lesion"] != b.attrs["lesion"]
    assert b.attrs["site"] == "rectum"
    assert matcher.match("limited shape", "eus").actions[0].attrs["extent"] == "limited"
    assert matcher.match("timer 35 minutes").actions[0].attrs["minutes"] == 35
    assert not matcher.match("two stents x 2", "ercp").unmapped
    assert matcher.match("unknown only").unmapped[0].span == (0, 12)


def test_longest_alias_can_start_later_in_a_phrase(matcher):
    result = matcher.match("blue pin removal", "ercp")
    assert [(a.action_id, a.span) for a in result.actions] == [
        ("ercp_stent_removal", (5, 16))
    ]
    assert result.unmapped[0].text == "blue"


def test_explicit_extent_applies_to_later_action_in_same_exam(matcher):
    result = matcher.match("limited EUS with shape")
    assert result.actions[-1].attrs["extent"] == "limited"
