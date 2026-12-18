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
    assert bool(result.unmapped) == (not ids)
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
    assert result.extra[0].text == "blue"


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
def test_starting_context_implies_one_base_without_a_check(matcher, context, base):
    result = matcher.match("unknown words", context)
    (exam,) = result.actions
    assert (exam.action_id, exam.context, exam.origin, exam.span) == (
        base,
        context,
        "implied",
        None,
    )
    assert not exam.flags
    assert result.unmapped[0].text == "unknown words"
    assert "needs:unmapped" in result.flags and not result.not_coded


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
        ("flxe sig", "sig", "sig_diagnostic"),
    ],
)
def test_procedure_typos_keep_the_original_span(matcher, word, context, base):
    text = "EGD | " + word
    result = matcher.match(text)
    last = result.actions[-1]
    assert (last.context, last.action_id, last.fuzzy) == (context, base, True)
    assert text[slice(*last.span)] == word


@pytest.mark.parametrize("word", ["EGDD", "EUSS", "flx sig", "UES"])
def test_short_tokens_must_match_exactly(matcher, word):
    result = matcher.match("EGD | " + word)
    assert not any(a.fuzzy for a in result.actions)
    assert not any(
        a.action_id in {"eus_exam", "sig_diagnostic"} for a in result.actions
    )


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
def test_negative_material_never_crosses_a_bar(matcher, text):
    result = matcher.match(text, "ercp")
    sweep = result.actions[0]
    assert "needs:nothing_removed" not in sweep.flags
    assert not sweep.not_done and not sweep.markers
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
def test_markers_only_reach_their_target(matcher, marker):
    local = matcher.match(f"{marker} pin", "ercp")
    assert local.actions[0].not_done
    assert ("check:attempted" in local.actions[0].flags) == (
        marker in {"failed", "attempted", "attempt", "aborted"}
    )
    assert not local.unmapped
    previous = matcher.match(f"pin | {marker}", "ercp").actions[0]
    assert not previous.not_done and "check:count_and_duct" in previous.flags


@pytest.mark.parametrize("word", ["stone", "stones", "sludge", "debris"])
def test_sweep_retains_negative_action_and_clears_only_on_positive_evidence(
    matcher, word
):
    negative = matcher.match(f"sweep, no {word}", "ercp")
    action = negative.actions[0]
    assert action.action_id == "ercp_stone_removal"
    assert "needs:nothing_removed" in action.flags and not action.not_done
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
    assert [gap.text for gap in result.extra] == ["obscure"]
    assert [gap.text for gap in result.not_coded] == ["unrelated words"]
    assert {"check:extra_words", "check:not_coded"} <= set(result.flags)
    assert all(
        text[slice(*gap.span)] == gap.text for gap in result.extra + result.not_coded
    )
    assert matcher.match("unknown words").unmapped[0].text == "unknown words"


def test_history_before_procedure_keeps_original_offsets(matcher):
    text = "polyp sp emr | colonoscopy | snare"
    result = matcher.match(text)
    assert [a.action_id for a in result.actions] == ["colon_diagnostic", "colon_snare"]
    (past,) = result.history
    assert text[slice(*past.span)] == past.text == "sp emr"
    assert past.action_ids == ["colon_emr"]
    assert "check:history_mention" in result.flags
    assert not result.unmapped
    assert [gap.text for gap in result.not_coded] == ["polyp"]
    assert text[slice(*result.actions[-1].span)] == "snare"


def test_history_covers_comma_and_connectors_without_leaking_alias_flags(matcher):
    text = "stricture s/p dilation, and stent placement | ercp | exchange"
    result = matcher.match(text)
    assert [a.action_id for a in result.actions] == [
        "ercp_diagnostic",
        "ercp_stent_exchange",
    ]
    (past,) = result.history
    assert past.text == "s/p dilation, and stent placement"
    assert past.action_ids == ["ercp_dilation", "ercp_stent_place"]
    assert result.flags.count("check:history_mention") == 1
    assert not {"check:variant", "check:count_and_duct"} & set(result.flags)
    assert not result.unmapped
    assert [gap.text for gap in result.not_coded] == ["stricture"]


@pytest.mark.parametrize("label", ["sp whipple", "hx of rygb", "prior unknown"])
def test_history_without_actions_needs_no_review(matcher, label):
    result = matcher.match(f"{label} | ercp | sweep")
    (past,) = result.history
    assert past.text == label and not past.action_ids
    assert "check:history_mention" not in result.flags
    assert [a.action_id for a in result.actions] == [
        "ercp_diagnostic",
        "ercp_stone_removal",
    ]
    assert not result.unmapped and not result.not_coded


@pytest.mark.parametrize(
    "marker",
    [
        "h/o",
        "hx",
        "Hx Of",
        "history of",
        "prior",
        "previous",
        "previously",
    ],
)
def test_only_history_keeps_the_implied_exam(matcher, marker):
    text = f"{marker} EMR"
    result = matcher.match(text, "colon")
    (base,) = result.actions
    assert (base.action_id, base.origin) == ("colon_diagnostic", "implied")
    assert set(result.flags) == {"check:history_mention"}
    assert result.history[0].text == text
    assert result.history[0].action_ids == ["colon_emr"]
    assert not result.unmapped and not result.not_coded


@pytest.mark.parametrize("boundary", ["\n", "\r\n", "|", ";", "."])
def test_history_ends_at_segment_and_keeps_current_context(matcher, boundary):
    text = f"token prior ERCP + pin x9{boundary}snare"
    result = matcher.match(text, "colon")
    assert [a.action_id for a in explicit(result)] == ["piece", "colon_snare"]
    assert result.history[0].action_ids == ["ercp_diagnostic", "ercp_stent_place"]
    assert all("count" not in a.attrs for a in result.actions)
    assert not result.unmapped and not result.not_coded


def test_history_and_date_masks_are_whole_tokens(matcher):
    result = matcher.match("sparkle hxfoo priority previouslyx | snare [date]", "colon")
    assert not result.history and not result.unmapped
    assert [p.text for p in result.not_coded] == ["sparkle hxfoo priority previouslyx"]
    assert [a.action_id for a in explicit(result)] == ["colon_snare"]
    assert matcher.match("snare date", "colon").extra[0].text == "date"


def test_history_does_not_supply_current_markers_attributes_or_counts(matcher):
    result = matcher.match("sweep hx no stone, right and left hepatic ducts", "ercp")
    (sweep,) = explicit(result)
    assert sweep.flags == ["check:debris_found"]
    assert not sweep.attrs and not result.unmapped and not result.not_coded
    assert "check:history_mention" not in result.flags


def test_history_indication_alias_can_start_before_marker(matcher):
    result = matcher.match("family hx of token | snare", "colon")
    assert not result.unmapped and not result.not_coded
    assert result.history[0].text == "family hx of token"
    assert not result.history[0].action_ids
    assert "check:history_mention" not in result.flags


def test_history_alone_can_identify_an_unambiguous_exam(matcher):
    result = matcher.match("hx emr")
    assert result.context == "colon"
    (base,) = result.actions
    assert (base.action_id, base.origin) == ("colon_diagnostic", "implied")
    assert result.history[0].action_ids == ["colon_emr"]


def test_ambiguous_context_still_records_general_history_without_guessing(matcher):
    result = matcher.match("prior timer")
    assert not result.actions
    assert result.history[0].action_ids == ["timer"]
    assert set(result.flags) == {"check:history_mention", "needs:procedure_type"}


def test_date_mask_does_not_break_a_history_alias(matcher):
    result = matcher.match("hx stent [date] placement", "ercp")
    assert result.history[0].action_ids == ["ercp_stent_place"]


@pytest.mark.parametrize(
    "size", ["18 mm", "10fr x 7cm", "20mm x 8cm", "10 Fr x 7 cm", "2.5 cm", "6-7-8 mm"]
)
def test_size_without_action_stays_on_case(matcher, size):
    result = matcher.match(size, "ercp")
    assert not result.unmapped and not result.not_coded
    (base,) = result.actions
    assert (
        base.origin == "implied" and not base.size_notes and "count" not in base.attrs
    )
    (note,) = result.size_notes
    assert note.text == size and note.span == (0, len(size))


def test_size_without_context_or_action_is_still_a_note(matcher):
    result = matcher.match("18 mm")
    assert result.flags == ["needs:procedure_type"]
    assert result.size_notes[0].text == "18 mm"
    assert not result.unmapped and not result.not_coded


def test_standalone_ignored_unit_does_not_block_size_or_change_count(matcher):
    result = matcher.match("dilate 6-7-8 mm", "ercp")
    (action,) = explicit(result)
    assert [note.text for note in action.size_notes] == ["6-7-8 mm"]
    assert "count" not in action.attrs and not result.unmapped and not result.not_coded
    assert matcher.match("mm", "ercp").actions[0].action_id == "_ignore"


def test_sizes_stay_in_phrase_and_on_nearest_explicit_action(matcher):
    text = "dilate 6-7-8 mm       pin 10fr x 7cm | 18 mm"
    result = matcher.match(text, "ercp")
    first, second = explicit(result)
    assert not result.unmapped and not result.not_coded
    assert all("count" not in a.attrs for a in result.actions)
    for notes, size in (
        (first.size_notes, "6-7-8 mm"),
        (second.size_notes, "10fr x 7cm"),
        (result.size_notes, "18 mm"),
    ):
        (note,) = notes
        assert text[slice(*note.span)] == note.text == size


def test_size_does_not_overwrite_an_explicit_count(matcher):
    result = matcher.match("pin x2 10 Fr x 7 cm, dilate x 6-7-8 mm", "ercp")
    pin, stretch = explicit(result)
    assert pin.attrs["count"] == 2
    assert "count" not in stretch.attrs
    assert stretch.size_notes[0].text == "6-7-8 mm"
    assert not result.unmapped and not result.not_coded
    compact = matcher.match("pin x2 x18 mm", "ercp")
    (item,) = explicit(compact)
    assert item.attrs["count"] == 2 and len(item.size_notes) == 1
    assert not compact.unmapped


def test_alias_with_size_wins_before_measurements(matcher):
    result = matcher.match("30 mm balloon", "egd")
    (action,) = explicit(result)
    assert action.action_id == "upper_dilation_balloon_large"
    assert "count" not in action.attrs
    assert not action.size_notes and not result.size_notes
    assert not result.unmapped and not result.not_coded
    mixed = matcher.match("15 mm x 30 mm balloon", "egd")
    (balloon,) = explicit(mixed)
    assert [note.text for note in balloon.size_notes] == ["15 mm"]
    assert not mixed.unmapped and "count" not in balloon.attrs


def test_history_size_never_becomes_a_current_size_or_count(matcher):
    result = matcher.match("hx dilation 5.5 cm, pin 10 Fr. dilate 6-7-8 mm", "ercp")
    (action,) = explicit(result)
    assert action.action_id == "ercp_dilation"
    assert "count" not in action.attrs and not result.size_notes
    assert [note.text for note in action.size_notes] == ["6-7-8 mm"]
    assert result.history[0].text == "hx dilation 5.5 cm, pin 10 Fr"


def test_failed_cannulation_raises_incomplete_exam_without_an_action(matcher):
    result = matcher.match("failed cannulation", "ercp")
    assert not explicit(result)
    assert "needs:incomplete_exam" in result.flags
    assert not result.unmapped and not result.not_coded
    earlier = matcher.match("prior failed cannulation", "ercp")
    assert not earlier.flags


@pytest.mark.parametrize("context", ["ercp", "egd", "eus", "colon", "sig"])
def test_incomplete_uses_flag_from_alias_in_any_context(matcher, context):
    result = matcher.match("standstill", context)
    assert not explicit(result)
    assert set(result.flags) == {"needs:choice"}
    assert not result.unmapped and not result.not_coded


def test_plain_context_is_silent_after_matching_and_measurements(matcher):
    result = matcher.match("token of the STOMACH and duodenum | north 18 mm", "colon")
    assert [a.action_id for a in explicit(result)] == ["piece"]
    assert not result.flags
    assert not (result.extra or result.unmapped or result.not_coded)
    assert result.size_notes[0].text == "18 mm"
    assert matcher.match("token southward", "colon").extra[0].text == "southward"
    assert matcher.match("token | NORTH   pole", "colon").flags == []
    assert "needs:nothing_removed" in matcher.match("sweep, no stone", "ercp").flags
    assert "check:debris_found" not in matcher.match("sweep | sludge", "ercp").flags


def test_only_inferred_type_flags_an_implied_exam(matcher):
    assert "check:implied_procedure" in matcher.match("triangle").flags
    assert not matcher.match("triangle", "colon").flags
    assert set(matcher.match("obscure", "colon").flags) == {
        "needs:unmapped",
        "check:diagnosis_only",
    }
    assert matcher.match("token obscure", "colon").flags == ["check:extra_words"]
    assert matcher.match("north and south 10fr x 7cm", "colon").flags == [
        "check:diagnosis_only"
    ]
