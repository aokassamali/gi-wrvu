from pathlib import Path

import pytest

from giwrvu.catalog import load_catalog
from giwrvu.extract.matcher import Matcher


@pytest.fixture(scope="module")
def matcher():
    return Matcher(load_catalog(Path(__file__).resolve().parents[1] / "sample/catalog"))


def explicit(result):
    return [a for a in result.actions if a.origin != "implied"]


def test_context_keyword_priority_and_explicit_override(matcher):
    assert matcher.match("EGD then colonoscopy token").actions[-1].action_id == "piece"
    assert matcher.match("token EGD", context="colon").actions[0].action_id == "piece"


def test_longest_case_insensitive_match_spans_flags_and_unknown_text(matcher):
    text = "?? Double TOKEN, tokensmith; red + utterly strange"
    result = matcher.match(text, context="colon")
    assert [a.action_id for a in explicit(result)] == ["stamp", "_included"]
    assert [text[slice(*a.span)] for a in explicit(result)] == ["Double TOKEN", "red"]
    assert result.actions[0].alias_flag == "check:variant"
    assert result.actions[0].origin == "rule"
    assert [u.text for u in result.not_coded] == ["tokensmith", "utterly strange"]
    assert not result.unmapped
    assert all(text[slice(*u.span)] == u.text for u in result.not_coded)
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
def test_typo_threshold_and_no_fuzzy_short_general_words(matcher, word, ids):
    result = matcher.match(word, context="colon")
    assert [a.action_id for a in explicit(result)] == ids
    assert bool(result.not_coded) == (not ids)
    assert not explicit(matcher.match("triangl", "egd"))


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
    assert [a.attrs["duct"] for a in explicit(result)] == [
        "biliary",
        "pancreatic",
        "biliary",
        "biliary",
    ]
    a, b = explicit(
        matcher.match("token of sigmoid polyp and triangle of rectal polyp", "colon")
    )
    assert a.attrs["lesion"] != b.attrs["lesion"]
    assert b.attrs["site"] == "rectum"
    assert matcher.match("limited shape", "eus").actions[0].attrs["extent"] == "limited"
    assert matcher.match("timer 35 minutes", "egd").actions[0].attrs["minutes"] == 35
    assert not matcher.match("two stents x 2", "ercp").unmapped
    assert matcher.match("unknown only").unmapped[0].span == (0, 12)


def test_longest_alias_can_start_later_in_a_phrase(matcher):
    result = matcher.match("blue pin removal", "ercp")
    assert [(a.action_id, a.span) for a in explicit(result)] == [
        ("ercp_stent_removal", (5, 16))
    ]
    assert result.unmapped[0].text == "blue"


def test_explicit_extent_applies_to_later_action_in_same_exam(matcher):
    result = matcher.match("limited EUS with shape")
    assert result.actions[-1].attrs["extent"] == "limited"


@pytest.mark.parametrize(
    ("context", "base"),
    [
        ("ercp", "ercp_diagnostic"),
        ("eus", "eus_exam"),
        ("egd", "upper_diagnostic"),
        ("colon", "colon_diagnostic"),
        ("sig", "sig_diagnostic"),
    ],
)
def test_starting_context_implies_one_reviewable_base(matcher, context, base):
    result = matcher.match("unknown words", context)
    (exam,) = result.actions
    assert (exam.action_id, exam.context, exam.origin, exam.span) == (
        base,
        context,
        "implied",
        None,
    )
    assert "check:implied_procedure" in exam.flags
    assert result.not_coded[0].text == "unknown words"
    assert "check:not_coded" in result.flags and not result.unmapped


def test_unique_longest_coverage_no_match_and_ties(matcher):
    result = matcher.match("pin, triangle")
    assert result.context == "colon"
    assert [a.action_id for a in explicit(result)] == ["combine"]
    for text in ("token", "noise", "unknown words"):
        tied = matcher.match(text)
        assert tied.context is None and not tied.actions
        assert "needs:procedure_type" in tied.flags
        assert tied.unmapped[0].text == text and not tied.not_coded


def test_eus_holds_across_egd_then_switches_for_ercp(matcher):
    text = "EUS | EGD with shape and ERCP, pin"
    result = matcher.match(text)
    assert [(a.action_id, a.context) for a in result.actions] == [
        ("eus_exam", "eus"),
        ("_ignore", "eus"),
        ("shape", "eus"),
        ("ercp_diagnostic", "ercp"),
        ("ercp_stent_place", "ercp"),
    ]
    assert all(a.span and text[slice(*a.span)] for a in result.actions)
    assert not result.unmapped and not result.not_coded


@pytest.mark.parametrize(
    ("word", "context", "base"),
    [
        ("colonscopy", "colon", "colon_diagnostic"),
        ("sigmodoscopy", "sig", "sig_diagnostic"),
        ("ECRP", "ercp", "ercp_diagnostic"),
        ("EGDD", "egd", "upper_diagnostic"),
        ("EUSS", "eus", "eus_exam"),
        ("flx sig", "sig", "sig_diagnostic"),
    ],
)
def test_procedure_typos_keep_the_original_span(matcher, word, context, base):
    text = "EGD | " + word
    result = matcher.match(text)
    last = result.actions[-1]
    assert (last.context, last.action_id, last.fuzzy) == (context, base, True)
    assert text[slice(*last.span)] == word


def test_separators_stopwords_and_counts_are_not_gaps(matcher):
    text = (
        "ERCP\npin | 3; loop, pin 2 + pin with pin w/ pin w pin and pin "
        "for of the a an sp s/p hx hx of in on to x from post was is at by status"
    )
    result = matcher.match(text)
    assert not result.unmapped and not result.not_coded
    # The 3 is closer to loop than to the first pin.
    assert result.actions[2].attrs["count"] == 3
    assert result.actions[3].attrs["count"] == 2
    assert len(result.actions) == 9
    assert matcher.match("pin w/ 2", "ercp").actions[0].attrs["count"] == 2
    assert matcher.match("r/o", "egd").actions[0].action_id == "_ignore"


def test_count_between_exam_and_action_applies_to_action(matcher):
    exam, item = matcher.match("ERCP 2 stents").actions
    assert "count" not in exam.attrs
    assert item.attrs["count"] == 2


@pytest.mark.parametrize(
    "text", ["sweep stone | no stone", "sweep | notes | no stones"]
)
def test_negative_material_attaches_to_previous_action_despite_context(matcher, text):
    result = matcher.match(text, "ercp")
    sweep = result.actions[0]
    assert {"needs:nothing_removed", "check:negated_or_attempted"} <= set(sweep.flags)
    assert "debris_found" not in sweep.attrs
    assert [p.text for p in result.not_coded] == (["notes"] if "notes" in text else [])
    assert not matcher.match("sweep | pin | no stone", "ercp").actions[0].markers


def test_long_general_typo_and_longest_pattern_across_contexts(matcher):
    assert matcher.match("quicksilvr", "egd").actions[0].fuzzy
    assert not explicit(matcher.match("noisa", "egd"))
    assert matcher.match("pin board", "ercp").actions[0].action_id == "_indication"
    assert matcher.match("stone token", "colon").actions[0].action_id == "_indication"
    assert matcher.match("double token", "colon").actions[0].action_id == "stamp"


@pytest.mark.parametrize(
    "marker",
    [
        "no",
        "neg",
        "negative",
        "not",
        "unable",
        "failed",
        "attempted",
        "attempt",
        "aborted",
    ],
)
def test_markers_local_and_following_phrase(matcher, marker):
    local = matcher.match(f"{marker} cannulation", "ercp")
    assert "check:negated_or_attempted" in local.actions[0].flags
    assert not local.unmapped
    previous = matcher.match(f"pin | {marker}", "ercp").actions[0]
    assert {"check:negated_or_attempted", "check:count_and_duct"} <= set(previous.flags)


@pytest.mark.parametrize("word", ["stone", "stones", "sludge", "debris"])
def test_sweep_retains_negative_action_and_clears_only_on_positive_evidence(
    matcher, word
):
    negative = matcher.match(f"sweep | no {word}", "ercp")
    action = negative.actions[0]
    assert action.action_id == "ercp_stone_removal"
    assert {"needs:nothing_removed", "check:negated_or_attempted"} <= set(action.flags)
    assert "check:debris_found" in matcher.match("sweep", "ercp").actions[0].flags
    for sep in (" ", " | ", " with "):
        positive = matcher.match(f"sweep{sep}{word}", "ercp")
        assert "check:debris_found" not in positive.actions[0].flags
        assert not positive.unmapped
    assert (
        "check:debris_found"
        in matcher.match(f"sweep, pin, {word}", "ercp").actions[0].flags
    )


def test_leftover_text_preserves_phrase_and_word_spans(matcher):
    text = "token obscure | unrelated words"
    result = matcher.match(text, "colon")
    assert [gap.text for gap in result.unmapped] == ["obscure"]
    assert [gap.text for gap in result.not_coded] == ["unrelated words"]
    assert {"needs:unmapped", "check:not_coded"} <= set(result.flags)
    assert all(
        text[slice(*gap.span)] == gap.text for gap in result.unmapped + result.not_coded
    )
    assert matcher.match("unknown words").unmapped[0].text == "unknown words"
