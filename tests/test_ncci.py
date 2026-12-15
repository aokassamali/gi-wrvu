import sqlite3
from contextlib import closing
from pathlib import Path
from zipfile import ZipFile

import pytest

from giwrvu.refdata.ncci import load_ptp_edits, load_unit_limits

SAMPLE = Path(__file__).resolve().parents[1] / "sample"
PAIRS = SAMPLE / "ptp_edits.csv"
LIMITS = SAMPLE / "unit_limits.csv"


def test_reloading_both_sample_files_preserves_other_quarters(tmp_path):
    db = tmp_path / "db"
    for _ in range(2):
        assert load_ptp_edits([PAIRS], db, "2099Q1") == 3
        assert load_unit_limits(LIMITS, db, "2099Q1") == 3
    for sample in (PAIRS, LIMITS):
        (tmp_path / sample.name).write_text(
            sample.read_text().replace("2099Q1", "2099Q2")
        )
    load_ptp_edits([tmp_path / PAIRS.name], db, "2099Q2")
    load_unit_limits(tmp_path / LIMITS.name, db, "2099Q2")
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute("SELECT count(*) FROM ptp_edits").fetchone() == (6,)
        assert conn.execute("SELECT count(*) FROM unit_limits").fetchone() == (6,)
    with pytest.raises(ValueError, match="quarter"):
        load_unit_limits(LIMITS, db, "2099Q2")


def test_old_table_upgrade_keeps_history_and_collapses_only_exact_repeats(tmp_path):
    db = tmp_path / "db"
    old_schema = SAMPLE.parent / "src/giwrvu/migrations/002_ncci.sql"
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.executescript(old_schema.read_text())
        conn.execute(
            "INSERT INTO ptp_edits VALUES ('2098Q4','Z0005','Z0006',0,'2098-10-01',NULL)"
        )
    source = tmp_path / "history.csv"
    source.write_text(
        "quarter,col1,col2,modifier_indicator,effective,deleted\n"
        "2099Q1,Z0002,Z0003,9,2099-01-01,2099-01-01\n"
        "2099Q1,Z0002,Z0003,1,2099-01-01,\n"
        "2099Q1,Z0002,Z0003,1,2099-01-01,\n"
        "2099Q1,Z0005,Z0006,0,2099-01-01,2099-03-01\n"
        "2099Q1,Z0005,Z0006,0,2099-01-01,2099-03-01\n"
    )
    for _ in range(2):
        assert load_ptp_edits([source], db, "2099Q1") == 3
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute("SELECT count(*) FROM ptp_edits").fetchone() == (4,)
        assert conn.execute(
            "SELECT modifier_indicator FROM ptp_edits WHERE col1='Z0002' ORDER BY modifier_indicator"
        ).fetchall() == [(1,), (9,)]


def test_reads_multiple_zips_and_normalizes_dates(tmp_path):
    files = []
    for n, deleted in enumerate(["*", "", "20990201"]):
        path = tmp_path / f"part{n}.zip"
        with ZipFile(path, "w") as saved:
            saved.writestr(
                "pairs.txt",
                "Practitioner PTP Edits\n"
                'Column 1\tColumn 2\tPrior\tEffective Date\tDeletion Date\t"Modifier\nIndicator"\tRationale\n'
                f"Z000{n}\tZ0010\t\t20990101\t{deleted}\t1\t\n",
            )
            saved.writestr("pairs.xlsx", b"")
        files.append(path)
    db = tmp_path / "db"
    assert load_ptp_edits(files, db, "2099Q1") == 3
    with closing(sqlite3.connect(db)) as conn:
        dates = conn.execute(
            "SELECT effective, deleted FROM ptp_edits ORDER BY col1"
        ).fetchall()
        assert dates == [
            ("2099-01-01", None),
            ("2099-01-01", None),
            ("2099-01-01", "2099-02-01"),
        ]


@pytest.mark.parametrize("zipped", [True, False])
def test_split_ptp_header_and_first_data_row(tmp_path, zipped):
    text = (
        "Synthetic test table\n"
        "Column 1\tColumn 2\tPrior\tEffective\tDeletion\tModifier\tNotes\n"
        "\t\t1996\tDate\tDate\t0=not allowed\t\n"
        "\t\t\t\t*=active\t1=allowed\t\n"
        "\t\t\t\t\t9=not applicable\t\n"
        "Z0001\tZ0002\t\t20990101\t*\t1\t\n"
    )
    if zipped:
        source = tmp_path / "part.zip"
        with ZipFile(source, "w") as saved:
            saved.writestr("part.txt", text)
    else:
        source = tmp_path / "part.txt"
        source.write_text(text)
    assert load_ptp_edits([source], tmp_path / "db", "2099Q1") == 1


def test_multiline_mue_header_preserves_zero_limit(tmp_path):
    limits = tmp_path / "limits.zip"
    with ZipFile(limits, "w") as saved:
        saved.writestr(
            "mue.csv",
            '"Test\nfile",,,\n"HCPCS\nCode",Practitioner Services MUE Value,MUE Adjudication Indicator,Rationale\n'
            "Z0001,0,1,\nZ0002,12,2,\n",
        )
    db = tmp_path / "db"
    assert load_unit_limits(limits, db, "2099Q1") == 2
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute(
            "SELECT max_units FROM unit_limits ORDER BY code"
        ).fetchall() == [(0,), (12,)]


@pytest.mark.parametrize("replacement", ["unknown", "-1", "9.5"])
def test_bad_later_part_rolls_back_the_quarter(tmp_path, replacement):
    db = tmp_path / "db"
    load_ptp_edits([PAIRS], db, "2099Q1")
    first = tmp_path / "first.csv"
    first.write_text(PAIRS.read_text().replace("Z00", "Z10"))
    bad = tmp_path / "bad.csv"
    bad.write_text(PAIRS.read_text().replace(",0,", f",{replacement},"))
    with pytest.raises(ValueError):
        load_ptp_edits([first, bad], db, "2099Q1")
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute(
            "SELECT count(*) FROM ptp_edits WHERE col1 LIKE 'Z00%'"
        ).fetchone() == (3,)


def test_rejects_wrong_dataset_and_empty_input(tmp_path):
    with pytest.raises(ValueError, match="header"):
        load_ptp_edits([LIMITS], tmp_path / "db", "2099Q1")
    with pytest.raises(ValueError):
        load_ptp_edits([], tmp_path / "db", "2099Q1")
    other = tmp_path / "other.csv"
    other.write_text("HCPCS Code,Hospital MUE Value\nZ0001,2\n")
    with pytest.raises(ValueError, match="header"):
        load_unit_limits(other, tmp_path / "db", "2099Q1")
