import csv
import re
from decimal import Decimal
from pathlib import Path

SAMPLE = Path(__file__).resolve().parents[1] / "sample"


def rows(filename):
    with (SAMPLE / filename).open(newline="", encoding="utf-8") as source:
        return list(csv.DictReader(source))


def test_synthetic_fee_table():
    fees = rows("fee_schedule.csv")
    codes = {row["code"] for row in fees}
    assert len(fees) == len(codes) == 10
    assert all(re.fullmatch(r"Z[0-9]{4}", code) for code in codes)
    assert {row["release"] for row in fees} == {"SAMPLE"}
    assert all(row["endo_base"] in codes for row in fees if row["endo_base"])
    assert {row["family"] for row in fees if row["endo_base"] == "Z0001"} == {
        "F1",
        "F2",
    }
    assert sum(row["is_add_on"] == "1" for row in fees) == 1
    assert sum(row["work_rvu"] == "" for row in fees) == 1
    assert all(Decimal(row["work_rvu"]) > 0 for row in fees if row["work_rvu"])


def test_synthetic_pairs_limits_and_case_lines_reference_the_fee_table():
    codes = {row["code"] for row in rows("fee_schedule.csv")}
    pairs = rows("ptp_edits.csv")
    assert {row["modifier_indicator"] for row in pairs} == {"0", "1"}
    for pair in pairs:
        assert {pair["col1"], pair["col2"]} <= codes
        assert pair["col1"] != pair["col2"]

    limits = rows("unit_limits.csv")
    assert len(limits) >= 2
    assert all(row["code"] in codes and int(row["max_units"]) > 0 for row in limits)

    lines = rows("case_lines.csv")
    assert len(lines) == 5
    assert all(row["code"] in codes and int(row["units"]) > 0 for row in lines)
