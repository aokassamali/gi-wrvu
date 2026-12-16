import json
import shutil
import sqlite3
from dataclasses import replace
from datetime import date
from pathlib import Path

import pytest

from giwrvu.catalog import load_catalog
from giwrvu.intake import initialize, intake
from giwrvu.privacy import identifiers
from giwrvu.refdata.fee_schedule import load_fee_schedule
from giwrvu.settings import load_settings

ROOT = Path(__file__).resolve().parents[1]
DAY = date(2099, 1, 12)


@pytest.fixture
def store(tmp_path):
    shutil.copytree(ROOT / "sample", tmp_path / "sample")
    db = tmp_path / "drafts.sqlite3"
    load_fee_schedule(ROOT / "sample/fee_schedule.csv", db, "SAMPLE")
    initialize(db)
    initialize(db)
    return {
        "database": db,
        "settings": load_settings(tmp_path),
        "catalog": load_catalog(ROOT / "sample/catalog"),
    }


def rows(store, table):
    with sqlite3.connect(store["database"]) as db:
        db.row_factory = sqlite3.Row
        return db.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall()


def test_three_drafts_preserve_fees_spans_flags_and_dropped_lines(store):
    text = "Colonoscopy | sp emr | snare 18 mm\n \n token hazy | context \ntriangle\n"
    saved = intake(text, 1, DAY, "colon", **store)
    assert len(saved.case_ids) == 3 and not saved.findings
    first, second, third = rows(store, "cases")
    assert [row["status"] for row in (first, second, third)] == ["draft"] * 3
    assert first["service_date"] == "2099-01" and first["site_id"] == 1
    assert [row["flag_level"] for row in (first, second, third)] == [
        "check",
        "needs",
        "check",
    ]
    assert second["raw_text"] == " token hazy | context "
    assert "check:history_mention" in json.loads(first["reasons"])
    assert "needs:unmapped" in json.loads(second["reasons"])
    seen = {}
    for case in (first, second, third):
        for span in json.loads(case["spans"]):
            seen[case["raw_text"][span["start"] : span["end"]]] = span["class"]
    assert (
        seen.items()
        >= {
            "sp emr": "history",
            "snare": "coded",
            "18 mm": "size",
            "hazy": "unmapped",
            "context": "not_coded",
        }.items()
    )
    lines = rows(store, "case_lines")
    assert {line["case_id"] for line in lines} == set(saved.case_ids)
    (active,) = [
        line
        for line in lines
        if line["case_id"] == first["case_id"] and not line["dropped"]
    ]
    assert active["code"] == "Z0004" and active["action_id"] == "colon_snare"
    assert active["label"] == "Circle" and active["origin"] == "suggested"
    assert active["wrvu_full"] == active["wrvu_credited"] == "4.00"
    assert active["release"] == "SAMPLE" and active["units"] == 1
    assert active["flag_level"] == "check" and "check:unreviewed" in json.loads(
        active["reasons"]
    )
    assert "snare" in [
        first["raw_text"][slice(*s)] for s in json.loads(active["spans"])
    ]
    (dropped,) = [
        line
        for line in lines
        if line["case_id"] == first["case_id"] and line["dropped"]
    ]
    assert dropped["code"] == "Z0001" and dropped["drop_reason"] == "family_base"
    assert dropped["wrvu_credited"] is None and json.loads(dropped["spans"]) == [
        [0, 11]
    ]
    assert not rows(store, "corrections")


@pytest.mark.parametrize(
    ("precision", "stored"),
    [("day", "2099-01-12"), ("month", "2099-01"), ("year", "2099")],
)
def test_store_only_service_date_precision(store, precision, stored):
    store["settings"] = replace(store["settings"], date_precision=precision)
    intake("token", 1, DAY, "colon", **store)
    (case,) = rows(store, "cases")
    assert case["service_date"] == stored
    if precision != "day":
        assert DAY.isoformat() not in str(list(case))


@pytest.mark.parametrize(
    "value",
    [
        "1234567",
        "A12345678B",
        "2099-01-12",
        "12/1/2099",
        "1.12.99",
        "12 Jan 2099",
        "January 12th, 2099",
        "Jan-12-99",
        "12JAN2099",
        "010299",
        "20990112",
        "12/31/99",
    ],
)
def test_identifier_positions_for_common_formats(value):
    text = f"line\nbefore {value} after"
    (match,) = identifiers(text)
    assert text[match.start : match.end] == value.strip("AB")


def test_measurements_partial_dates_and_codes_do_not_block_intake():
    assert not identifiers("6-7-8 mm | 2099-01 | Z0001 | 10fr x 7cm | 35 minutes")


def test_identifier_gate_is_atomic_per_finding_and_tied_to_original_text(store):
    text = "token\nsnare 12345678\ntriangle 1/12/2099"
    pending = intake(text, 1, DAY, "colon", **store)
    assert not pending.case_ids and not rows(store, "cases")
    a, b = pending.findings
    assert text[a.start : a.end] == "12345678" and text[b.start : b.end] == "1/12/2099"
    assert not intake(text, 1, DAY, "colon", accepted=[a.token], **store).case_ids
    tokens = [a.token, b.token]
    assert not intake(
        text.replace("12345678", "87654321"), 1, DAY, "colon", accepted=tokens, **store
    ).case_ids
    assert not rows(store, "case_lines")
    saved = intake(text, 1, DAY, "colon", accepted=tokens, **store)
    assert len(saved.case_ids) == 3 and not saved.findings
    assert len(intake("token\nsnare\ntriangle", 1, DAY, "colon", **store).case_ids) == 3


def test_unpriced_and_omitted_actions_keep_evidence(store):
    intake("sweep | nothing was removed\nERCP | rinse", 1, DAY, "ercp", **store)
    lines = rows(store, "case_lines")
    assert any(line["drop_reason"] == "nothing_removed" for line in lines)
    assert any(
        line["wrvu_credited"] is None and "needs:manual_value" in line["reasons"]
        for line in lines
    )


def test_accepted_findings_cannot_set_code_units(store):
    text = "token 12345678\r\n\r\npin x2 1/2/04"
    findings = identifiers(text)
    intake(text, 1, DAY, "ercp", accepted=[f.token for f in findings], **store)
    first, second = rows(store, "cases")
    assert (
        first["raw_text"] == "token 12345678" and second["raw_text"] == "pin x2 1/2/04"
    )
    assert "count" not in json.loads(first["details"])[0]["attrs"]
    assert (
        len(
            [
                r
                for r in rows(store, "case_lines")
                if r["action_id"] == "ercp_stent_place"
            ]
        )
        == 2
    )
    assert any(
        span["class"] == "not_coded"
        and second["raw_text"][span["start"] : span["end"]] == "1/2/04"
        for span in json.loads(second["spans"])
    )


def test_accepted_date_inside_history_stays_in_history(store):
    text = "sp emr 12/1/2099 | snare"
    intake(text, 1, DAY, "colon", accepted=[identifiers(text)[0].token], **store)
    (case,) = rows(store, "cases")
    spans = json.loads(case["spans"])
    assert [s["class"] for s in spans] == ["history", "coded"]
    assert text[: spans[0]["end"]] == "sp emr 12/1/2099"


def test_log_schema_and_foreign_keys(store):
    with sqlite3.connect(store["database"]) as db:
        for table, required in {
            "sites": {"site_id", "pos_code", "setting", "name"},
            "cases": {
                "case_id",
                "status",
                "note",
                "extent_reached",
                "sedation_minutes",
                "indication",
                "screening",
                "dx_code",
                "details",
            },
            "case_lines": {
                "comparator_code",
                "wrvu_credited",
                "wrvu_full",
                "modifiers",
                "units",
                "flag_level",
                "spans",
            },
            "corrections": {"case_id", "before", "after", "created_at"},
        }.items():
            columns = {c[1] for c in db.execute(f"PRAGMA table_info({table})")}
            assert required <= columns
            assert columns.isdisjoint(
                {
                    "patient_name",
                    "mrn",
                    "record_number",
                    "birth_date",
                    "dob",
                    "account_number",
                }
            )
    assert len(rows(store, "sites")) == 1
    with pytest.raises(ValueError):
        intake("pin", 100, DAY, **store)
    assert not rows(store, "cases")
