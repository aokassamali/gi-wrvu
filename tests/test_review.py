"""Exercise the review service without HTTP or any private reference data."""

import json
import shutil
from dataclasses import replace
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from giwrvu.catalog import load_catalog
from giwrvu.cli import main
from giwrvu.intake import connect, initialize, intake
from giwrvu.refdata.fee_schedule import load_fee_schedule
from giwrvu.refdata.ncci import load_ptp_edits, load_unit_limits
from giwrvu.review import Review, ReviewError
from giwrvu.settings import load_settings
from giwrvu.web.review import review_page

SAMPLE = Path(__file__).resolve().parents[1] / "sample"


@pytest.fixture
def work(tmp_path):
    sample = shutil.copytree(SAMPLE, tmp_path / "sample")
    with (sample / "catalog/actions.csv").open("a") as file:
        file.write(
            "option,unlisted,Left,site,left,Z0010,,per_site,,needs:unlisted,lead,test,,\n"
        )
        file.write(
            "option,unlisted,Right,site,right,Z0019,,per_site,,needs:unlisted,lead,test,,\n"
        )
        file.write(
            "colon_screening_medicare,colon,Plan A,risk,average,Z0006,,one,,check:payer,sheet,test,,\n"
        )
        file.write(
            "colon_screening_medicare,colon,Plan B,risk,high,Z0007,,one,,check:payer,sheet,test,,\n"
        )
    with (sample / "catalog/aliases.csv").open("a") as file:
        file.write("egd,custom,custom,,needs:unlisted,\n")
        file.write("colon,option,option,,,\ncolon,fixed,option,site=right,,\n")
        file.write("colon,north pole clue,_indication,,,\ncolon,south item,piece,,,\n")
    with (sample / "fee_schedule.csv").open("a") as file:
        file.write("SAMPLE,Z0001,53,SYN,0.50,0.10,0.05,0.01,,2,,,0\n")
        file.write("SAMPLE,Z0018,,SYN,6.00,0.10,0.05,0.01,,2,,,0\n")
        file.write("SAMPLE,Z0013,,SYN,1.00,0.10,0.05,0.01,,2,,,0\n")
    db = tmp_path / "review.db"
    initialize(db)
    load_fee_schedule(sample / "fee_schedule.csv", db, "SAMPLE")
    load_ptp_edits([sample / "ptp_edits.csv"], db, "2099Q1")
    load_unit_limits(sample / "unit_limits.csv", db, "2099Q1")
    return Review(db, load_catalog(sample / "catalog"), load_settings(tmp_path))


def add(work, text, context="colon", day=date(2099, 1, 12)):
    return intake(
        text,
        1,
        day,
        context,
        database=work.database,
        settings=work.settings,
        catalog=work.catalog,
    ).case_ids[0]


def snapshot(work, case_id):
    with connect(work.database) as db:
        case = dict(
            db.execute("SELECT * FROM cases WHERE case_id=?", (case_id,)).fetchone()
        )
        lines = [
            dict(r)
            for r in db.execute(
                "SELECT * FROM case_lines WHERE case_id=? AND dropped=0 ORDER BY line_id",
                (case_id,),
            )
        ]
    return case, lines


def line(work, case_id, action=None):
    return next(
        r for r in snapshot(work, case_id)[1] if not action or r["action_id"] == action
    )


def test_unmapped_choices_guard_confirmation_and_rerun_pricing(work):
    unknown = add(work, "hazy")
    with pytest.raises(ReviewError):
        work.change(unknown, "confirm")
    work.change(unknown, "pick", start=0, action="piece")
    work.change(unknown, "screening", screening="none")
    work.change(unknown, "confirm")
    key = add(work, "token hazy")
    assert snapshot(work, key)[0]["flag_level"] == "check"
    work.change(key, "pick", start=6, action="colon_snare")
    case, lines = snapshot(work, key)
    assert {r["code"] for r in lines} == {"Z0002", "Z0004"}
    assert case["credited_unrounded"] == "6.00" and case["flag_level"] == "check"
    assert all(s["class"] == "coded" for s in json.loads(case["spans"]))
    work.change(key, "screening", screening="none")
    work.change(key, "confirm")
    assert snapshot(work, key)[0]["status"] == "confirmed"
    other = add(work, "token hazy")
    work.change(other, "not_procedure", start=6)
    case, lines = snapshot(work, other)
    assert len(lines) == 1 and case["flag_level"] == "check"
    assert json.loads(case["spans"])[1]["class"] == "not_coded"
    assert "check:not_coded" in case["reasons"]


def test_unknown_context_rematches_and_history_restores_only_selected_actions(work):
    key = add(work, "token", None)
    assert "needs:procedure_type" in snapshot(work, key)[0]["reasons"]
    work.change(key, "context", context="colon")
    assert line(work, key)["code"] == "Z0002"
    key = add(work, "sp emr | snare")
    assert "check:history_mention" in snapshot(work, key)[0]["reasons"]
    work.change(key, "today", start=0)
    case, lines = snapshot(work, key)
    assert {r["action_id"] for r in lines} == {"colon_emr", "colon_snare"}
    assert "check:history_mention" not in case["reasons"]
    assert not any(s["class"] == "history" for s in json.loads(case["spans"]))


@pytest.mark.parametrize("decision", ["keep", "drop"])
def test_sweep_resolution(work, decision):
    key = add(work, "sweep, no stone", "ercp")
    item = line(work, key, "ercp_stone_removal")
    assert "needs:nothing_removed" in item["reasons"]
    work.change(key, "sweep", line_id=item["line_id"], decision=decision)
    case, lines = snapshot(work, key)
    assert any(r["action_id"] == "ercp_stone_removal" for r in lines) == (
        decision == "keep"
    )
    assert "needs:nothing_removed" not in str(case)
    assert all("needs:nothing_removed" not in r["reasons"] for r in lines)


@pytest.mark.parametrize("comparison", ["", "Z0003"])
def test_unlisted_resolution_never_borrows_comparison_value(work, comparison):
    key = add(work, "custom", "egd")
    work.change(
        key, "comparison", line_id=line(work, key, "custom")["line_id"], code=comparison
    )
    item = line(work, key, "custom")
    assert item["comparator_code"] == (comparison or None)
    assert item["wrvu_credited"] is None and item["flag_level"] == "check"
    assert "needs:unlisted" not in str(snapshot(work, key)[0]["spans"])


@pytest.mark.parametrize(
    ("choice", "modifier", "amount"),
    [("reduced", "52", "1.00"), ("discontinued", "53", "0.50")],
)
def test_incomplete_exam(work, choice, modifier, amount):
    key = add(work, "ERCP | failed cannulation", "ercp")
    with pytest.raises(ReviewError):
        work.change(key, "incomplete", decision=choice, extent="")
    work.change(key, "incomplete", decision=choice, extent="sample point")
    case, _ = snapshot(work, key)
    item = line(work, key, "ercp_diagnostic")
    assert modifier in json.loads(item["modifiers"]) and item["wrvu_credited"] == amount
    assert "check:incomplete_modifier" in item["reasons"]
    assert (
        case["extent_reached"] == "sample point"
        and "needs:incomplete_exam" not in case["reasons"]
    )


@pytest.mark.parametrize(
    ("payer", "mod"), [("medicare", "PT"), ("other", "33"), ("none", None)]
)
def test_screening_choices_after_therapy(work, payer, mod):
    key = add(work, "Colonoscopy | token")
    work.change(key, "screening", screening=payer)
    case, (item,) = snapshot(work, key)
    assert ("check:screening_modifier" in item["reasons"]) == bool(mod)
    assert case["screening"] == payer and json.loads(item["modifiers"]) == (
        [mod] if mod else []
    )


def test_screening_without_therapy_uses_catalog_risk_and_colon_extent(work):
    key = add(work, "Colonoscopy | halt")
    work.change(key, "screening", screening="medicare")
    assert "needs:screening_risk" in snapshot(work, key)[0]["reasons"]
    with pytest.raises(ReviewError):
        work.change(key, "looks_right")
    work.change(key, "screening", screening="medicare", risk="high")
    assert line(work, key)["code"] == "Z0007"
    work.change(key, "incomplete", decision="past_flexure", extent="test extent")
    assert "53" in json.loads(line(work, key)["modifiers"])
    assert "needs:manual_value" in line(work, key)["reasons"]


def test_count_duct_and_variant_choices_recheck_daily_limits(work):
    key = add(work, "pin", "ercp")
    work.change(key, "details", source="ercp_stent_place@0", count="2", duct="biliary")
    case, lines = snapshot(work, key)
    pins = [r for r in lines if r["action_id"] == "ercp_stent_place"]
    assert len(pins) == 2 and all(
        "needs:unit_limit_exceeded" in r["reasons"] for r in pins
    )
    assert "check:count_and_duct" not in case["spans"]
    assert json.loads(case["details"])[0]["attrs"]["duct"] == "biliary"
    key = add(work, "shape", "eus")
    with pytest.raises(ReviewError):
        work.change(key, "variant", source="shape@0", variant="wrong")
    work.change(key, "variant", source="shape@0", variant="limited")
    item = line(work, key, "shape")
    assert (
        item["code"] == "Z0008"
        and item["origin"] == "edited"
        and "check:edited" in item["reasons"]
    )


def test_missing_variant_and_sedation_minutes(work):
    key = add(work, "choice", "egd")
    work.change(key, "variant", source="choose@0", variant="new")
    assert line(work, key, "choose")["code"] == "Z9999"
    key = add(work, "timer", "egd")
    work.change(key, "sedation", source="timer@0", decision="self", minutes=15)
    assert line(work, key, "timer")["wrvu_credited"] == "1.00"
    assert snapshot(work, key)[0]["sedation_minutes"] == 15


def test_edits_persist_reprice_and_log_snapshots(work):
    key = add(work, "Colonoscopy")
    work.change(key, "add", action="colon_snare")
    item = line(work, key)
    assert item["origin"] == "edited" and "check:edited" in item["reasons"]
    work.change(key, "units", line_id=item["line_id"], units=2)
    assert line(work, key)["wrvu_credited"] == "8.00"
    work.change(key, "modifier_add", line_id=line(work, key)["line_id"], modifier="XS")
    assert "XS" in line(work, key)["modifiers"]
    work.change(
        key, "modifier_remove", line_id=line(work, key)["line_id"], modifier="XS"
    )
    assert (
        json.loads(line(work, key)["modifiers"]) == [] and line(work, key)["units"] == 2
    )
    work.change(key, "remove", line_id=line(work, key)["line_id"])
    assert line(work, key)["code"] == "Z0001"
    with connect(work.database) as db:
        history = db.execute(
            "SELECT * FROM corrections ORDER BY correction_id"
        ).fetchall()
        assert len(history) == 5
        assert all(
            json.loads(row["before"]) != json.loads(row["after"]) for row in history
        )


def test_typed_code_has_to_have_value_even_after_looks_right(work):
    key = add(work, "Colonoscopy")
    work.change(key, "manual", code="Z0006")
    item = line(work, key, "manual")
    assert item["origin"] == "edited" and item["wrvu_full"] == "1.50"
    assert "check:edited" in item["reasons"]
    work.change(key, "manual", code="Z0010")
    item = next(r for r in snapshot(work, key)[1] if r["code"] == "Z0010")
    assert "needs:manual_value" in item["reasons"]
    work.change(key, "looks_right", line_id=item["line_id"])
    with pytest.raises(ReviewError):
        work.change(key, "confirm")


def test_confirm_all_clear_is_scoped_and_skips_checks_needs_and_parked(work):
    first = add(work, "Colonoscopy")
    second = add(work, "Colonoscopy | hx emr")
    third = add(work, "uncertain")
    parked = add(work, "Colonoscopy")
    other = add(work, "Colonoscopy", day=date(2099, 2, 1))
    for key in (first, parked, other):
        work.change(key, "screening", screening="none")
        assert snapshot(work, key)[0]["flag_level"] == "clear"
    work.change(parked, "later", reason="Ask tomorrow")
    assert work.confirm_clear(first) == 1
    assert [
        snapshot(work, key)[0]["status"]
        for key in (first, second, third, parked, other)
    ] == ["confirmed", "draft", "draft", "review_later", "draft"]
    with connect(work.database) as db:
        page = review_page(db, first)
        assert [c for c in page["cards"] if c["status"] != "confirmed"][-1][
            "later_reason"
        ] == "Ask tomorrow"
        assert page["confirmed"] == "1.00 wRVU" and page["draft"] == "3.00 wRVU"


def test_reopen_requires_confirmation_and_moves_totals(work):
    key = add(work, "Colonoscopy")
    work.change(key, "screening", screening="none")
    work.change(key, "confirm")
    with pytest.raises(ReviewError):
        work.change(key, "manual", code="Z0003")
    with connect(work.database) as db:
        assert review_page(db, key)["confirmed"] == "1.00 wRVU"
    work.change(key, "reopen")
    with connect(work.database) as db:
        previous, new = db.execute(
            "SELECT before, after FROM corrections ORDER BY correction_id DESC"
        ).fetchone()
        assert (
            json.loads(previous)["status"] == "confirmed"
            and json.loads(new)["status"] == "draft"
        )
        assert review_page(db, key)["confirmed"] == "0.00 wRVU"


def test_notes_are_independent_and_require_acceptance(work):
    key = add(work, "Colonoscopy")
    before = snapshot(work, key)
    findings = work.note(key, "sample 12345678")
    assert len(findings) == 1 and snapshot(work, key) == before
    assert work.note(key, "sample 12345678", accepted=[findings[0].token]) == []
    case, lines = snapshot(work, key)
    assert case["note"] == "sample 12345678" and lines == before[1]
    work.note(key, "corrected")
    assert snapshot(work, key)[0]["note"] == "corrected"
    with pytest.raises(ReviewError):
        work.change(key, "later", reason="12345678")


def card(work, key):
    with connect(work.database) as db:
        return next(
            c for c in review_page(db, key, work.catalog)["cards"] if c["id"] == key
        )


def test_only_ask_for_the_missing_detail_and_recheck_inclusions(work):
    key = add(work, "2 pin | cannulation", "ercp")
    pins = [r for r in card(work, key)["lines"] if r["action_id"] == "ercp_stent_place"]
    assert not pins[0]["ask_count"] and pins[0]["ask_duct"]
    with pytest.raises(ReviewError):
        work.change(key, "details", source=pins[0]["source"], count="1")
    work.change(key, "details", source=pins[0]["source"], duct="biliary")
    ring = next(r for r in card(work, key)["lines"] if r["action_id"] == "ring")
    assert ring["dropped"] and ring["ask_duct"]
    work.change(key, "details", source=ring["source"], duct="pancreatic")
    assert line(work, key, "ring")["code"] == "Z0007"
    assert (
        "check:assumed_same_duct" not in line(work, key, "ercp_stent_place")["reasons"]
    )


def test_lesion_details_allow_included_line_to_be_reconsidered(work):
    key = add(work, "triangle | token")
    for action, lesion in (("combine", "first"), ("piece", "second")):
        item = next(r for r in card(work, key)["lines"] if r["action_id"] == action)
        assert item["ask_lesion"]
        work.change(key, "details", source=item["source"], lesion=lesion)
    assert len(snapshot(work, key)[1]) == 2


def test_incomplete_multiple_exams_uses_reviewed_line(work):
    key = add(work, "Colonoscopy | halt | EGD")
    assert len(card(work, key)["exams"]) == 2
    target = line(work, key, "colon_diagnostic")
    with pytest.raises(ReviewError):
        work.change(key, "incomplete", decision="reduced", extent="partial")
    work.change(
        key,
        "incomplete",
        decision="past_flexure",
        extent="partial",
        exam=target["review_key"],
    )
    assert "53" in line(work, key, "colon_diagnostic")["modifiers"]
    assert "53" not in line(work, key, "upper_diagnostic")["modifiers"]


def test_repeated_references_do_not_create_extra_controls_or_survive_removal(work):
    key = add(work, "Colonoscopy | token | token")
    assert not card(work, key)["unresolved"]
    work.change(key, "remove", line_id=line(work, key, "piece")["line_id"])
    assert [item["code"] for item in snapshot(work, key)[1]] == ["Z0001"]


def test_removing_a_line_does_not_revive_its_alias_flag(work):
    key = add(work, "EGD | custom", "egd")
    work.change(key, "remove", line_id=line(work, key, "custom")["line_id"])
    assert "needs:unlisted" not in snapshot(work, key)[0]["reasons"]


def test_confirming_default_variant_is_not_a_difference(work):
    key = add(work, "shape", "eus")
    work.change(key, "variant", source="shape@0", variant="complete")
    item = line(work, key, "shape")
    assert item["origin"] == "edited" and "check:edited" not in item["reasons"]


def test_sedation_team_and_omission_preserve_text_without_adding_lines(work):
    key = add(work, "EGD | timer", "egd")
    work.change(key, "sedation", source="timer@6", decision="team")
    assert [item["action_id"] for item in snapshot(work, key)[1]] == [
        "upper_diagnostic"
    ]
    assert "needs:sedation_confirmation" not in snapshot(work, key)[0]["reasons"]
    key = add(work, "EGD | choice", "egd")
    work.change(key, "omit", source="choose@6")
    assert not card(work, key)["unresolved"]
    assert "not_coded" in snapshot(work, key)[0]["spans"]


def test_changing_an_unlisted_code_requires_a_fresh_decision(work):
    key = add(work, "Colonoscopy")
    work.change(key, "add", action="option")
    source = card(work, key)["unresolved"][0]["source"]
    work.change(key, "variant", source=source, variant="left")
    item = line(work, key, "option")
    with pytest.raises(ReviewError):
        work.change(key, "comparison", line_id=item["line_id"], code="Z0010")
    work.change(key, "comparison", line_id=item["line_id"], code="Z0002")
    work.change(key, "screening", screening="none")
    work.change(key, "confirm")
    work.change(key, "reopen")
    work.change(key, "variant", source=source, variant="right")
    other = line(work, key, "option")
    assert other["comparator_code"] is None and "needs:unlisted" in other["reasons"]
    with pytest.raises(ReviewError):
        work.change(key, "confirm")


def test_removing_an_unknown_hand_entry_without_a_schedule_unblocks_review(work):
    with connect(work.database) as db:
        db.execute("DELETE FROM fee_schedule")
    key = add(work, "Colonoscopy")
    work.change(key, "screening", screening="none")
    work.change(key, "manual", code="Z9999")
    with pytest.raises(ReviewError):
        work.change(key, "confirm")
    work.change(key, "remove", line_id=line(work, key, "manual")["line_id"])
    work.change(key, "confirm")
    assert snapshot(work, key)[0]["status"] == "confirmed"


def test_changes_invalidate_line_approval_and_are_checked_against_pairs(work):
    key = add(work, "token")
    work.change(key, "units", line_id=line(work, key)["line_id"], units=3)
    work.change(key, "looks_right", line_id=line(work, key)["line_id"])
    work.change(key, "units", line_id=line(work, key)["line_id"], units=2)
    assert "check:edited" in line(work, key)["reasons"]
    work.change(key, "manual", code="Z0003")
    assert all("needs:never_together" in r["reasons"] for r in snapshot(work, key)[1])
    with pytest.raises(ReviewError):
        work.change(key, "confirm")


def test_line_acknowledgement_cannot_clear_an_unmapped_phrase(work):
    key = add(work, "uncertain")
    work.change(key, "screening", screening="none")
    work.change(key, "modifier_add", line_id=line(work, key)["line_id"], modifier="XS")
    work.change(key, "looks_right", line_id=line(work, key)["line_id"])
    assert card(work, key)["needs"] == 1
    work.change(key, "looks_right")  # diagnosis-only check
    assert card(work, key)["needs"] == 1
    with pytest.raises(ReviewError):
        work.change(key, "looks_right")
    with pytest.raises(ReviewError):
        work.change(key, "confirm")


def test_generic_choice_without_catalog_options_uses_looks_right(work):
    key = add(work, "Colonoscopy | standstill")
    assert "needs:choice" in snapshot(work, key)[0]["reasons"]
    assert card(work, key)["acknowledge"]
    work.change(key, "looks_right")
    work.change(key, "screening", screening="none")
    work.change(key, "confirm")
    assert snapshot(work, key)[0]["status"] == "confirmed"


def test_status_checks_and_remembered_row_only(work):
    for text in ("Colonoscopy", "Colonoscopy | token"):
        key = add(work, text)
        assert snapshot(work, key)[0]["flag_level"] == "clear"
        with pytest.raises(ReviewError):
            work.change(key, "always", line_id=line(work, key)["line_id"])
    stamp = add(work, "Colonoscopy")
    work.change(stamp, "add", action="stamp")
    assert "check:unreviewed" not in line(work, stamp, "stamp")["reasons"]
    first = add(work, "shape", "eus")
    item = line(work, first, "shape")
    assert json.loads(item["reasons"]) == ["check:unreviewed"]
    work.change(first, "always", line_id=item["line_id"])
    for key in (first, add(work, "shape", "eus")):
        assert not json.loads(line(work, key, "shape")["reasons"])
    other = add(work, "shape limited", "eus")
    assert json.loads(line(work, other, "shape")["reasons"]) == ["check:unreviewed"]
    assert (
        "check:unreviewed"
        in line(work, add(work, "ercp", "ercp"), "ercp_image_interpretation")["reasons"]
    )
    with connect(work.database) as db:
        reviewed = db.execute("SELECT * FROM reviewed_rows").fetchall()
        assert (
            len(reviewed) == 1
            and reviewed[0]["reviewed_on"]
            == datetime.now(UTC).astimezone().date().isoformat()
        )


def test_upper_egd_option_does_not_need_confirmation(work):
    upper = work.catalog.actions["scope"][0]
    first = replace(upper, action_id="upper_diagnostic")
    work.catalog.actions["upper_diagnostic"] = [
        first,
        replace(first, variant_value="esophagoscopy", code="Z0004"),
    ]
    key = add(work, "EGD", "egd")
    selected = line(work, key, "upper_diagnostic")
    assert selected["code"] == "Z0006" and not json.loads(selected["reasons"])
    assert snapshot(work, key)[0]["flag_level"] == "clear"
    key = add(work, "EGD | esophagus only", "egd")
    assert line(work, key, "upper_diagnostic")["code"] == "Z0004"
    key = add(work, "shape", "eus")
    assert "check:assumed_default" not in line(work, key, "shape")["reasons"]


def test_database_census_counts_cases_once_including_dropped_and_confirmed(
    work, capsys
):
    first = add(work, "Colonoscopy")
    work.change(first, "screening", screening="none")
    work.change(first, "confirm")
    add(work, "shape", "eus")
    add(work, "hazy")
    add(work, "Colonoscopy | sp snare")
    assert main(["flags", "--db", str(work.database)]) == 0
    result = capsys.readouterr().out
    assert "| Total | 4 | 25.0% | 50.0% | 25.0% |" in result
    assert "| Colonoscopy | 3 | 33.3% | 33.3% | 33.3% |" in result
    assert "| Flag | Colonoscopy | EUS | Total |" in result
    assert "| check:unreviewed | 0 | 1 | 1 |" in result
    assert "| needs:unmapped | 1 | 0 | 1 |" in result
    assert "token" not in result and "hazy" not in result and "Z000" not in result
    missing = work.database.with_name("absent.db")
    assert main(["flags", "--db", str(missing)]) == 1 and not missing.exists()


def test_one_answer_at_a_time_does_not_clear_missing_inputs(work):
    key = add(work, "pin", "ercp")
    work.change(key, "details", source="ercp_stent_place@0", duct="biliary")
    pin = next(
        r for r in card(work, key)["lines"] if r["action_id"] == "ercp_stent_place"
    )
    assert pin["ask_count"] and not pin["ask_duct"]
    work.change(key, "details", source=pin["source"], count="1")
    assert "check:count_and_duct" not in line(work, key, "ercp_stent_place")["reasons"]
    exam = add(work, "ERCP | failed cannulation", "ercp")
    work.change(exam, "exam_choice", decision="reduced")
    assert card(work, exam)["pending_exam"]["decision"] == "reduced"
    with pytest.raises(ReviewError):
        work.change(exam, "confirm")
    work.change(exam, "incomplete", extent="test point")
    assert "52" in line(work, exam)["modifiers"]
    second = add(work, "Colonoscopy | halt")
    with pytest.raises(ReviewError):
        work.change(second, "exam_choice", decision="reduced")
    with pytest.raises(ReviewError):
        work.change(second, "exam_choice", medicare="yes")
    work.change(second, "exam_choice", decision="past_flexure")
    assert card(work, second)["pending_exam"]["decision"] == "past_flexure"
    work.change(second, "incomplete", extent="test point")
    assert "53" in line(work, second)["modifiers"]
    clock = add(work, "timer", "egd")
    work.change(clock, "sedation", source="timer@0", decision="self")
    assert "needs:sedation_confirmation" in snapshot(work, clock)[0]["reasons"]
    work.change(clock, "sedation", source="timer@0", decision="self", minutes="15")
    assert line(work, clock, "timer")["code"] == "Z0013"


@pytest.mark.parametrize(
    "text,site",
    [
        ("option | north pole | NORTH pole", "left"),
        ("option south", "right"),
        ("option | north pole | sp south", "left"),
        ("option | north pole | snare", None),
        ("option | NORTH pole clue", "left"),
        ("option | south item", "right"),
        ("option | north pole clue | sp south item", "left"),
        ("option | sp north pole clue", None),
        ("option", None),
        ("option north pole and south", None),
    ],
)
def test_only_one_context_site_can_supply_a_missing_site(work, text, site):
    key = add(work, text)
    case, lines = snapshot(work, key)
    if site is None:
        assert "needs:variant" in case["reasons"]
        assert not any(r["action_id"] == "option" for r in lines)
    else:
        item = line(work, key, "option")
        assert item["code"] == {"left": "Z0010", "right": "Z0019"}[site]
        assert "check:assumed_site" in item["reasons"]
        work.change(key, "variant", source="option@0", variant="right")
        assert "check:assumed_site" not in line(work, key, "option")["reasons"]
    fixed = line(work, add(work, "fixed | north pole"), "option")
    assert fixed["code"] == "Z0019" and "check:assumed_site" not in fixed["reasons"]


def test_extra_spans_resolve_separately_and_do_not_block_confirmation(work):
    key = add(work, "token hazy | snare obscure")
    work.change(key, "not_procedure", start=6)
    assert "check:extra_words" in snapshot(work, key)[0]["reasons"]
    work.change(key, "not_procedure", start=19)
    assert "check:extra_words" not in snapshot(work, key)[0]["reasons"]
    work.change(key, "screening", screening="none")
    work.change(key, "confirm")


def test_picking_action_can_use_the_same_context_evidence(work):
    key = add(work, "obscure | north pole")
    work.change(key, "pick", start=0, action="option")
    assert "check:assumed_site" in line(work, key, "option")["reasons"]


def test_review_rerun_keeps_inferred_context_distinct(work):
    key = add(work, "triangle hazy", None)
    work.change(key, "not_procedure", start=9)
    assert "check:implied_procedure" in str(card(work, key)["lines"])


def test_saved_image_uses_quiet_note_even_if_row_has_default_flag(work):
    name = "ercp_image_interpretation"
    work.catalog.actions[name] = [
        replace(row, flag="check:assumed_default", status="confirmed")
        for row in work.catalog.actions[name]
    ]
    key = add(work, "ercp", "ercp")
    image = next(r for r in card(work, key)["lines"] if r["action_id"] == name)
    assert image["by_default"]
    # The sample has no value for this code. Its separate warning still applies.
    assert json.loads(image["reasons"]) == ["needs:manual_value"]
    assert json.loads(line(work, key, name)["modifiers"]) == ["26"]
    work.change(key, "variant", source=image["source"], variant="both")
    assert "check:assumed_default" not in line(work, key, name)["reasons"]


@pytest.mark.parametrize("answer", ["Z0003", ""])
def test_remembered_comparison_is_scoped_and_can_be_overridden(work, answer):
    first = add(work, "option | north pole")
    item = line(work, first, "option")
    with pytest.raises(ReviewError):
        work.change(
            first, "comparison", line_id=item["line_id"], code="Z0010", remember="yes"
        )
    work.change(
        first, "comparison", line_id=item["line_id"], code=answer, remember="yes"
    )
    with connect(work.database) as db:
        (saved,) = db.execute("SELECT * FROM comparison_answers").fetchall()
        assert (saved["action_id"], saved["site"], saved["comparator"]) == (
            "option",
            "left",
            answer,
        )
        assert saved["reviewed_on"] == datetime.now(UTC).astimezone().date().isoformat()
    second = add(work, "option | north pole")
    picked = line(work, second, "option")
    assert picked["comparator_code"] == (answer or None)
    assert picked["wrvu_credited"] is None
    assert (
        "needs:unlisted" not in picked["reasons"]
        and "needs:manual_value" not in picked["reasons"]
    )
    assert "check:assumed_site" in picked["reasons"]
    work.change(second, "comparison", line_id=picked["line_id"], code="Z0004")
    assert line(work, second, "option")["comparator_code"] == "Z0004"
    work.change(second, "screening", screening="none")
    work.change(second, "confirm")
    assert line(work, add(work, "option | north pole"), "option")[
        "comparator_code"
    ] == (answer or None)
    for text, context, action in (
        ("option south", "colon", "option"),
        ("custom", "egd", "custom"),
    ):
        assert (
            "needs:unlisted" in line(work, add(work, text, context), action)["reasons"]
        )


def test_remembered_no_site_choice_resolves_alias_and_row_flags(work):
    key = add(work, "custom", "egd")
    work.change(
        key,
        "comparison",
        line_id=line(work, key, "custom")["line_id"],
        code="Z0007",
        decision="leave",
        remember="yes",
    )
    for case_id in [
        key,
        add(work, "custom", "egd"),
        add(work, "custom | custom", "egd"),
    ]:
        case, lines = snapshot(work, case_id)
        assert "needs:unlisted" not in case["reasons"] + case["spans"]
        assert not line(work, case_id, "custom")["comparator_code"]
        assert not any("needs:unlisted" in row["reasons"] for row in lines)
        # The separate implied exam has no price in the synthetic table.
        assert (
            "needs:manual_value" in line(work, case_id, "upper_diagnostic")["reasons"]
        )
        with pytest.raises(ReviewError):
            work.change(case_id, "confirm")


@pytest.mark.parametrize("scope", ["same_lesion", "same_site", "same_duct"])
@pytest.mark.parametrize("answer", ["same", "different"])
def test_inclusion_choice_is_specific_to_the_named_pair(work, scope, answer):
    row = work.catalog.actions["combine"][0]
    work.catalog.actions["combine"] = [
        replace(row, code="Z0004", absorbs=(("piece", scope),))
    ]
    key = add(work, "triangle | token")
    primary = line(work, key, "combine")
    opts = next(r for r in card(work, key)["lines"] if r["action_id"] == "combine")
    (choice,) = opts["inclusions"]
    assert choice["scope"] == scope and choice["code"] == "Z0002"
    with pytest.raises(ReviewError):
        work.change(
            key,
            "inclusion",
            line_id=primary["line_id"],
            target="missing",
            decision=answer,
        )
    work.change(
        key,
        "inclusion",
        line_id=primary["line_id"],
        target=choice["target"],
        decision=answer,
    )
    case, lines = snapshot(work, key)
    assert "check:assumed_" + scope not in case["spans"]
    assert len(lines) == (2 if answer == "different" else 1)
    if answer == "different":
        second = line(work, key, "piece")
        assert "XS" in json.loads(second["modifiers"])
        assert "check:separate_service" not in second["reasons"]
    assert all(not action["attrs"] for action in json.loads(case["details"]))
    work.change(key, "screening", screening="none")
    assert len(snapshot(work, key)[1]) == len(lines)


def test_answering_one_inclusion_leaves_only_the_other_pair(work):
    row = work.catalog.actions["combine"][0]
    work.catalog.actions["combine"] = [
        replace(row, absorbs=(("piece", "same_lesion"), ("colon_emr", "same_lesion")))
    ]
    key = add(work, "triangle | token | emr")

    def primary():
        return next(
            item for item in card(work, key)["lines"] if item["action_id"] == "combine"
        )

    assert len(primary()["inclusions"]) == 2
    work.change(
        key,
        "inclusion",
        line_id=primary()["line_id"],
        target="piece@11",
        decision="same",
    )
    (remaining,) = primary()["inclusions"]
    assert remaining["target"] == "colon_emr@19"
    piece = next(
        item for item in card(work, key)["lines"] if item["action_id"] == "piece"
    )
    assert not piece["ask_lesion"]
    with pytest.raises(ReviewError):
        work.change(
            key,
            "inclusion",
            line_id=primary()["line_id"],
            target="piece@11",
            decision="different",
        )
    work.change(
        key,
        "inclusion",
        line_id=primary()["line_id"],
        target=remaining["target"],
        decision="different",
    )
    assert not primary()["inclusions"] and not primary()["ask_lesion"]


def test_site_evidence_does_not_depend_on_phrase_boundary(work):
    for text in ["option | common bile duct", "option common bile duct"]:
        key = add(work, text)
        assert "check:assumed_site" in line(work, key, "option")["reasons"]
        assert "check:extra_words" not in snapshot(work, key)[0]["reasons"]


def test_engine_records_both_lines_for_inclusions_and_bundling(work):
    key = add(work, "triangle | token | emr")
    with connect(work.database) as db:
        rows = {
            item["action_id"]: item
            for item in db.execute("SELECT * FROM case_lines WHERE case_id=?", (key,))
        }
    assert json.loads(rows["combine"]["links"])["check:assumed_same_lesion"] == [
        [rows["combine"]["review_key"], rows["piece"]["review_key"]]
    ]
    other = add(work, "snare | token")
    pair = line(work, other, "piece")
    assert json.loads(pair["links"])["check:allowed_with_modifier"] == [
        [pair["review_key"], line(work, other, "colon_snare")["review_key"]]
    ]
    assert pair["family_base"] == "Z0001"


def test_two_identical_codes_only_link_the_assuming_line(work):
    key = add(work, "2 pin | cannulation", "ercp")
    pins = [
        item
        for item in card(work, key)["lines"]
        if item["action_id"] == "ercp_stent_place"
    ]
    first, second = pins
    assert first["inclusions"][0]["other_key"] == "ring@8/0"
    assert first["inclusions"][0]["line_key"] == first["review_key"]
    assert not second["inclusions"]


def test_short_incomplete_case_substitutes_every_action_and_records_extent(work):
    key = add(work, "Colonoscopy | snare | halt")
    assert card(work, key)["colon_extent"]
    with pytest.raises(ReviewError):
        work.change(key, "incomplete", decision="short_of_flexure", extent="")
    work.change(key, "incomplete", decision="short_of_flexure", extent="sample point")
    case, (item,) = snapshot(work, key)
    assert item["action_id"] == "sig_snare" and item["code"] == "Z0008"
    assert json.loads(item["modifiers"]) == []
    assert (
        case["extent_reached"] == "sample point"
        and "needs:incomplete_exam" not in case["reasons"]
    )
    assert item["wrvu_credited"] == "3.50"


def test_missing_short_counterpart_leaves_no_line_for_the_action(work):
    key = add(work, "snare | emr | halt")
    work.change(key, "incomplete", decision="short_of_flexure", extent="point")
    case, lines = snapshot(work, key)
    assert [row["action_id"] for row in lines] == ["sig_snare"]
    assert "needs:no_code" in case["reasons"]
    assert {r["source"] for r in card(work, key)["unresolved"]} == {"colon_emr@8"}
    with pytest.raises(ReviewError):
        work.change(key, "confirm")


def test_colon_extent_applies_to_all_colon_lines_and_leaves_other_exams_alone(work):
    key = add(work, "snare | emr | halt")
    assert len(card(work, key)["exams"]) == 1
    work.change(key, "incomplete", decision="past_flexure", extent="point")
    lines = snapshot(work, key)[1]
    assert {r["code"] for r in lines} == {"Z0003", "Z0004"}
    assert all("53" in json.loads(r["modifiers"]) for r in lines)
    other = add(work, "Colonoscopy | halt | EGD")
    work.change(
        other, "exam_choice", exam=line(work, other, "upper_diagnostic")["review_key"]
    )
    assert not card(work, other)["colon_extent"]
    work.change(other, "incomplete", decision="reduced", extent="point")
    assert "52" in line(work, other, "upper_diagnostic")["modifiers"]
    assert "52" not in line(work, other, "colon_diagnostic")["modifiers"]


def test_screening_is_required_even_on_a_flag_free_snapshot(work):
    key = add(work, "Colonoscopy")
    assert card(work, key)["group"] == "needs"
    assert work.confirm_clear(key) == 0
    with pytest.raises(ReviewError):
        work.change(key, "confirm")
    work.change(key, "screening", screening="none")
    assert card(work, key)["group"] == "clear"
    assert work.confirm_clear(key) == 1


def test_screening_in_note_only_needs_payer_not_screening_again(work):
    key = add(work, "Colonoscopy | reason")
    assert card(work, key)["screening_known"]
    assert not card(work, key)["ask_screening"]
    with pytest.raises(ReviewError):
        work.change(key, "confirm")
    work.change(key, "screening", screening="other")
    work.change(key, "confirm")


def test_recheck_only_affected_drafts_after_local_load(work):
    day = date(2026, 12, 1)
    key = add(work, "Colonoscopy", "colon", day)
    work.change(key, "screening", screening="none")
    settled = add(work, "Colonoscopy", "colon", day)
    work.change(settled, "screening", screening="none")
    work.change(settled, "confirm")
    assert work.confirm_clear(key) == 0
    with connect(work.database) as db:
        for table in ("ptp_edits", "unit_limits"):
            db.execute(f"UPDATE {table} SET quarter='2026Q4'")
    work.refresh_missing_checks()
    assert "check:ncci_unavailable" in snapshot(work, settled)[0]["reasons"]
    assert "check:ncci_unavailable" not in snapshot(work, key)[0]["reasons"]
    assert work.confirm_clear(key) == 1


def test_no_bulk_even_for_one_line_when_only_the_unit_file_is_present(work):
    key = add(work, "Colonoscopy")
    work.change(key, "screening", screening="none")
    with connect(work.database) as db:
        db.execute("DELETE FROM ptp_edits")
        page = review_page(db, key, work.catalog)
    assert page["missing_pairs"] and page["ready"] == 0
    assert work.confirm_clear(key) == 0
    work.change(key, "confirm")


def test_work_comparisons_for_review_do_not_rewrite_codes(work):
    from giwrvu.engine.review_policy import assess

    def check(key):
        row, lines = snapshot(work, key)
        with connect(work.database) as db:
            return assess(row, lines, work.catalog, db)

    exam = add(work, "Colonoscopy")
    assert check(exam).screening == "different"
    therapy = add(work, "Colonoscopy | token")
    assert check(therapy).screening == "equal"
    assert check(therapy).group == "check"
    before = snapshot(work, exam)
    with connect(work.database) as db:
        db.execute(
            "UPDATE fee_schedule SET work_rvu='1.00' WHERE code IN ('Z0006','Z0007')"
        )
    assert check(exam).screening == "equal"
    assert snapshot(work, exam) == before
    with connect(work.database) as db:
        db.execute("DELETE FROM fee_schedule WHERE code='Z0007'")
    assert check(exam).screening == "unknown"
    assert "screening" in check(exam).questions


def test_removal_is_optional_only_with_a_proven_lower_default(work):
    from giwrvu.engine.review_policy import assess

    def check(key):
        row, lines = snapshot(work, key)
        with connect(work.database) as db:
            return assess(row, lines, work.catalog, db)

    from dataclasses import replace

    work.settings = replace(work.settings, ercp_image_interpretation_default=False)
    name = "ercp_stent_removal"
    work.catalog.actions[name][0] = replace(
        work.catalog.actions[name][0], flag="check:removal_plus_placement"
    )
    alone = add(work, "removal", "ercp")
    assert check(alone).removal == "lower"
    pair = add(work, "removal | pin", "ercp")
    assert "check:removal_plus_placement" in check(pair).questions
    with connect(work.database) as db:
        db.execute("UPDATE fee_schedule SET work_rvu='0.25' WHERE code='Z0008'")
    assert "check:removal_plus_placement" in check(alone).questions


def test_payer_depends_on_every_price_and_cannot_be_bypassed(work):
    from giwrvu.engine.review_policy import assess

    work.catalog.actions["shape"] = [
        replace(r, flag="check:payer") for r in work.catalog.actions["shape"]
    ]
    key = add(work, "shape complete", "eus")
    current, lines = snapshot(work, key)
    assert "check:payer" in lines[0]["reasons"]
    with connect(work.database) as db:
        result = assess(current, lines, work.catalog, db)
        assert result.payer == "different" and "check:payer" in result.questions
    with pytest.raises(ReviewError):
        work.change(key, "confirm")
    with pytest.raises(ReviewError):
        work.change(key, "looks_right", line_id=lines[0]["line_id"], flag="payer")
    with connect(work.database) as db:
        db.execute("UPDATE fee_schedule SET work_rvu='2.50' WHERE code='Z0008'")
        result = assess(current, lines, work.catalog, db)
        assert result.payer == "equal" and "check:payer" not in result.questions
        db.execute("DELETE FROM fee_schedule WHERE code='Z0008'")
        result = assess(current, lines, work.catalog, db)
        assert result.payer == "unknown" and "check:payer" in result.questions
