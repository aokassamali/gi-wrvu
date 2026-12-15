import csv
import sqlite3
from contextlib import closing
from decimal import Decimal
from pathlib import Path
from zipfile import ZipFile

import pytest

from giwrvu.refdata.fee_schedule import find_source, load_fee_schedule, lookup
from scripts import fetch_refdata

SAMPLE = Path(__file__).resolve().parents[1] / "sample/fee_schedule.csv"


def test_sample_round_trip_and_repeat_import(tmp_path):
    db = tmp_path / "fees.sqlite3"
    for _ in range(2):
        assert load_fee_schedule(SAMPLE, db, "SAMPLE") == 10
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute("SELECT count(*) FROM fee_schedule").fetchone() == (10,)
        columns = {row[1] for row in conn.execute("PRAGMA table_info(fee_schedule)")}
        assert "description" not in columns
    fee = lookup(db, "SAMPLE", "Z0002")
    assert fee.release == "SAMPLE"
    assert fee.work_rvu == Decimal("2.00")
    assert fee.pe_fac == Decimal("0.40")
    assert fee.pe_nonfac == Decimal("0.60")
    assert fee.mp == Decimal("0.02")
    assert fee.mult_proc == "3"
    assert fee.endo_base == "Z0001"
    assert lookup(db, "SAMPLE", "Z0010").work_rvu is None
    assert lookup(db, "SAMPLE", "Z0002", "26") is None
    assert lookup(db, "SAMPLE", "Z9999") is None


def write_csv(path, *, work="2.00", header="WORK"):
    # Synthetic split header with empty unused columns, including the text column.
    upper = [""] * 24
    lower = [""] * 24
    lower[:4] = ["HCPCS", "MOD", "DESCRIPTION", "CODE"]
    upper[3] = "STATUS"
    upper[5:11] = [header, "NON-FAC", "", "FACILITY", "", "MP"]
    lower[5:11] = ["RVU", "PE RVU", "", "PE RVU", "", "RVU"]
    upper[14], lower[14] = "GLOB", "DAYS"
    upper[18], lower[18] = "MULT", "PROC"
    upper[23], lower[23] = "ENDO", "BASE"
    row = [""] * 24
    row[0], row[3] = "Z0002", "A"
    row[5:11] = [work, "0.60", "", "0.40", "", "0.02"]
    row[14], row[18], row[23] = "010", "3", "Z0001"
    with path.open("w", newline="", encoding="utf-8-sig") as file:
        writer = csv.writer(file)
        writer.writerows([[""], upper, lower, row])
        row[1], row[5] = "26", "0.00"
        writer.writerow(row)


def fixed_row():
    row = bytearray(b" " * 193)
    row[:7] = b"Z000226"
    row[57:58] = b"A"
    row[59:65] = b"  2.00"
    row[66:72] = b"  0.60"
    row[75:81] = b"  0.40"
    row[84:89] = b" 0.02"
    row[103:106] = b"010"
    row[115:116] = b"3"
    row[126:131] = b"Z0001"
    return bytes(row)


def test_fetch_script_loads_saved_archive_offline(tmp_path, monkeypatch, capsys):
    db = tmp_path / "db.sqlite3"
    monkeypatch.setattr(fetch_refdata, "REFDATA", tmp_path)
    monkeypatch.setattr(fetch_refdata, "DATABASE", db)
    with ZipFile(tmp_path / "RVU99A.zip", "w") as archive:
        archive.writestr("PPRRVU99.txt", fixed_row())
    assert fetch_refdata.main(["--release", "RVU99A"]) == 0
    assert lookup(db, "RVU99A", "Z0002", "26").work_rvu == Decimal("2.00")
    assert "Loaded" in capsys.readouterr().out


@pytest.mark.parametrize("status", ["C", "E", "J", "M", "P", "X"])
def test_unpriced_status_overrides_zero_placeholders(tmp_path, status):
    source = tmp_path / "PPRRVU99.txt"
    row = bytearray(fixed_row())
    row[57] = ord(status)
    for start in (61, 68, 77, 85):
        row[start : start + 4] = b"0.00"
    source.write_bytes(row)
    load_fee_schedule(source, tmp_path / "db", "RVU99A")
    assert not lookup(tmp_path / "db", "RVU99A", "Z0002", "26").has_value


def test_prefers_csv_and_keeps_releases_and_modifiers_separate(tmp_path):
    db = tmp_path / "fees.sqlite3"
    text = tmp_path / "PPRRVU99.TXT"
    text.write_bytes(b"HDR ".ljust(50) + b"\r\n" + fixed_row())
    assert find_source(tmp_path, "RVU99A") == text
    load_fee_schedule(text, db, "RVU99A")
    csv_file = tmp_path / "PPRRVU2099_APR.csv"
    write_csv(csv_file)
    assert find_source(tmp_path, "RVU99B") == csv_file
    assert load_fee_schedule(csv_file, db, "RVU99B") == 2

    first = lookup(db, "RVU99A", "Z0002", "26")
    second = lookup(db, "RVU99B", "Z0002")
    assert first._replace(release="RVU99B", modifier="") == second
    assert first.global_period == "010"
    assert first.pe_fac == Decimal("0.40")
    assert first.pe_nonfac == Decimal("0.60")
    zero = lookup(db, "RVU99B", "Z0002", "26")
    assert zero.has_value
    assert zero.work_rvu == Decimal("0.00")
    assert lookup(db, "RVU99A", "Z0002") is None


def test_bad_header_rejects_csv_even_if_text_exists(tmp_path):
    (tmp_path / "PPRRVU99.txt").write_bytes(fixed_row())
    write_csv(tmp_path / "PPRRVU99.csv", header="UNKNOWN")
    with pytest.raises(ValueError, match="header"):
        load_fee_schedule(find_source(tmp_path, "RVU99A"), tmp_path / "db", "RVU99A")


@pytest.mark.parametrize(
    "bad",
    [fixed_row()[:120], b" " + fixed_row(), fixed_row().replace(b"2.00", b"oops")],
)
def test_bad_fixed_positions_roll_back_whole_release(tmp_path, bad):
    db = tmp_path / "fees.sqlite3"
    original = tmp_path / "PPRRVU99.csv"
    write_csv(original)
    load_fee_schedule(original, db, "RVU99A")
    text = tmp_path / "PPRRVU99.txt"
    text.write_bytes(fixed_row() + b"\n" + bad)
    with pytest.raises(ValueError, match="line 2"):
        load_fee_schedule(text, db, "RVU99A")
    assert lookup(db, "RVU99A", "Z0002").work_rvu == Decimal("2.00")
    assert lookup(db, "RVU99A", "Z0002", "26").work_rvu == Decimal("0.00")
