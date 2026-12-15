import sqlite3
from contextlib import closing
from datetime import date
from pathlib import Path
from shutil import copyfile

import pytest

from giwrvu.cli import main
from giwrvu.engine.check import PAIR_QUERY, Line, MissingData, check
from giwrvu.refdata.fee_schedule import DATABASE_PATH
from giwrvu.refdata.ncci import load_ptp_edits, load_unit_limits

SAMPLE = Path(__file__).resolve().parents[1] / "sample"
DAY = date(2099, 1, 1)


@pytest.fixture
def db(tmp_path):
    database = tmp_path / DATABASE_PATH
    load_unit_limits(SAMPLE / "unit_limits.csv", database, "2099Q1")
    load_ptp_edits([SAMPLE / "ptp_edits.csv"], database, "2099Q1")
    return database


@pytest.mark.parametrize("modifier", ["59", "XE", "XS", "XP", "XU"])
def test_pair_has_cms_direction_even_for_reversed_input(db, modifier):
    lines = [Line("Z0002", ("26", modifier)), Line("Z0004")]
    for order in (lines, lines[::-1]):
        (finding,) = check(order, DAY, database=db)
        assert finding.reason == "allowed_with_modifier"
        assert finding.codes == ("Z0004", "Z0002")
        assert finding.modifier_present is True
        assert "allowed with modifier" in finding.message
        assert finding.quarter == "2099Q1"


def test_checks_all_pairs_and_each_line(db):
    lines = [Line("Z0002", ("26",), 2), Line("Z0004", ("XS",)), Line("Z0003")]
    findings = check(lines, DAY, database=db)
    assert [f.reason for f in findings] == [
        "allowed_with_modifier",
        "never_together",
        "no_edit",
        "unit_limit_exceeded",
    ]
    assert findings[0].modifier_present is False
    assert findings[1].codes == ("Z0003", "Z0002")
    assert "never together" in findings[1].message
    assert findings[3].codes == ("Z0002",)
    assert findings[3].line_number == 1
    assert all(
        f.message and set(f.codes) <= {line.code for line in lines} for f in findings
    )


def test_limit_boundary_and_codes_without_a_published_limit(db):
    assert check([Line("Z0007", units=3)], DAY, database=db) == []
    assert check([Line("Z0099", units=2)], DAY, database=db) == []
    (result,) = check([Line("Z0007", units=4)], DAY, database=db)
    assert result.reason == "unit_limit_exceeded"
    assert "4" in result.message and "3" in result.message


def test_service_dates_and_inapplicable_indicator(db, tmp_path):
    source = tmp_path / "dates.csv"
    source.write_text(
        "quarter,col1,col2,modifier_indicator,effective,deleted\n"
        "2099Q1,Z0003,Z0002,0,2099-01-02,2099-01-04\n"
        "2099Q1,Z0003,Z0002,1,2099-01-06,\n"
        "2099Q1,Z0008,Z0007,9,2099-01-01,\n"
    )
    load_ptp_edits([source], db, "2099Q1")
    lines = [Line("Z0003"), Line("Z0002", ("XS",))]
    assert [
        check(lines, date(2099, 1, d), database=db)[0].reason for d in range(1, 7)
    ] == [
        "no_edit",
        "never_together",
        "never_together",
        "no_edit",
        "no_edit",
        "allowed_with_modifier",
    ]
    (result,) = check([Line("Z0007"), Line("Z0008")], DAY, database=db)
    assert result.reason == "no_edit"


def test_quarter_and_missing_pair_data_fail_clearly(db, tmp_path):
    with pytest.raises(MissingData, match="2099Q2"):
        check([Line("Z0002")], date(2099, 4, 1), database=db)
    partial = tmp_path / "partial"
    load_unit_limits(SAMPLE / "unit_limits.csv", partial, "2099Q1")
    with pytest.raises(MissingData, match="PTP"):
        check([Line("Z0003"), Line("Z0002")], DAY, database=partial)


def test_pair_query_uses_both_codes_in_index(db):
    with closing(sqlite3.connect(db)) as conn:
        plan = conn.execute(
            "EXPLAIN QUERY PLAN " + PAIR_QUERY,
            ("2099Q1", "Z0002", "Z0003", "2099-01-01", "2099-01-01"),
        )
        assert any("col1=? AND col2=?" in row[3] for row in plan)


def test_check_cli_date_modifiers_and_units(db, tmp_path, capsys):
    assert (
        main(["check", "Z0002:XSx2", "Z0004", "--date", "2099-02-01"], root=tmp_path)
        == 0
    )
    output = capsys.readouterr().out
    assert "Z0004 (column one)" in output
    assert "Z0002 (column two)" in output
    assert "modifier present" in output.lower()
    assert "unit_limit_exceeded" in output


def test_default_date_uses_configured_release(db, tmp_path, capsys):
    path = db.parent / "settings.toml"
    copyfile(SAMPLE / "settings.example.toml", path)
    path.write_text(path.read_text().replace('= "SAMPLE"', '= "RVU99A"'))
    assert main(["check", "Z0004", "Z0002"], root=tmp_path) == 0
    output = capsys.readouterr().out
    assert "2099-01-01" in output and "modifier missing" in output.lower()


@pytest.mark.parametrize(
    "bad", ["Z0002x0", "Z0002x-1", "Z0002:", "Z0002:XXY", "Z000", "Z0002x2.5"]
)
def test_rejects_malformed_case_lines(tmp_path, bad):
    with pytest.raises(SystemExit) as exc:
        main(["check", bad], root=tmp_path)
    assert exc.value.code == 2


def test_cli_missing_data_gives_actionable_error(tmp_path, capsys):
    assert main(["check", "Z0001", "Z0002"], root=tmp_path) == 1
    out = capsys.readouterr()
    assert "--ncci" in out.err and "RVU27A" in out.err
    assert "no edit" not in out.out.lower()
    assert not (tmp_path / "private").exists()
