"""Exercise the review service without HTTP or any private reference data."""

import json
import shutil
from datetime import date
from pathlib import Path

import pytest

from giwrvu.catalog import load_catalog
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
            "colon_screening_medicare,colon,Plan A,risk,average,Z0006,,one,,check:payer,sheet,test,,\n"
        )
        file.write(
            "colon_screening_medicare,colon,Plan B,risk,high,Z0007,,one,,check:payer,sheet,test,,\n"
        )
    with (sample / "catalog/aliases.csv").open("a") as file:
        file.write("egd,custom,custom,,needs:unlisted,\n")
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
    key = add(work, "token hazy")
    with pytest.raises(ReviewError):
        work.change(key, "confirm")
    work.change(key, "pick", start=6, action="colon_snare")
    case, lines = snapshot(work, key)
    assert {r["code"] for r in lines} == {"Z0002", "Z0004"}
    assert case["credited_unrounded"] == "6.00" and case["flag_level"] == "check"
    assert all(s["class"] == "coded" for s in json.loads(case["spans"]))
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
    key = add(work, "sweep | no stone", "ercp")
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
    key = add(work, "Colonoscopy | halt")
    with pytest.raises(ReviewError):
        work.change(key, "incomplete", decision=choice, extent="")
    work.change(key, "incomplete", decision=choice, extent="sample point")
    case, (item,) = snapshot(work, key)
    assert modifier in json.loads(item["modifiers"]) and item["wrvu_credited"] == amount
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
    assert case["screening"] == payer and json.loads(item["modifiers"]) == (
        [mod] if mod else []
    )


def test_screening_without_therapy_uses_catalog_risk_and_medicare_incomplete_rule(work):
    key = add(work, "Colonoscopy | halt")
    work.change(key, "screening", screening="medicare")
    assert "needs:screening_risk" in snapshot(work, key)[0]["reasons"]
    with pytest.raises(ReviewError):
        work.change(key, "looks_right")
    work.change(key, "screening", screening="medicare", risk="high")
    assert line(work, key)["code"] == "Z0007"
    work.change(key, "incomplete", decision="reduced", extent="test extent")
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
    second = add(work, "Colonoscopy")
    third = add(work, "token uncertain")
    parked = add(work, "Colonoscopy")
    other = add(work, "Colonoscopy", day=date(2099, 2, 1))
    for key in (first, parked, other):
        work.change(key, "looks_right", line_id=line(work, key)["line_id"])
        assert snapshot(work, key)[0]["flag_level"] == "clear"
    work.change(parked, "later", reason="Ask tomorrow")
    assert work.confirm_clear(first) == 1
    assert [
        snapshot(work, key)[0]["status"]
        for key in (first, second, third, parked, other)
    ] == ["confirmed", "draft", "draft", "review_later", "draft"]
    with connect(work.database) as db:
        page = review_page(db, first)
        assert page["cards"][-1]["later_reason"] == "Ask tomorrow"
        assert page["confirmed"] == "1.00 wRVU" and page["draft"] == "4.00 wRVU"


def test_reopen_requires_confirmation_and_moves_totals(work):
    key = add(work, "Colonoscopy")
    work.change(key, "confirm")
    with pytest.raises(ReviewError):
        work.change(key, "manual", code="Z0003")
    with connect(work.database) as db:
        assert review_page(db, key)["confirmed"] == "1.00 wRVU"
    work.change(key, "reopen")
    with connect(work.database) as db:
        previous, new = db.execute("SELECT before, after FROM corrections").fetchone()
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
