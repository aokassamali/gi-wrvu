import sqlite3
from contextlib import closing
from datetime import date
from pathlib import Path

import pytest

from giwrvu.cli import main
from giwrvu.engine.check import Line, check
from giwrvu.refdata.fee_schedule import DATABASE_PATH
from giwrvu.refdata.ncci import load_ptp_edits, load_unit_limits, ncci_sources

pytestmark = pytest.mark.refdata
QUARTER = "2027Q1"
REFDATA = Path(__file__).resolve().parents[1] / "private/refdata"


def test_practitioner_mue_import(tmp_path):
    _, limits = ncci_sources(REFDATA, QUARTER)
    if not limits.is_file():
        pytest.skip("Missing the 2027Q1 practitioner MUE table.")
    db = tmp_path / "db"
    assert load_unit_limits(limits, db, QUARTER) > 0
    with closing(sqlite3.connect(db)) as conn:
        code, limit = conn.execute(
            "SELECT code, max_units FROM unit_limits WHERE quarter = ? AND max_units > 0 LIMIT 1",
            (QUARTER,),
        ).fetchone()
    day = date(2027, 1, 1)
    assert not check([Line(code, units=limit)], day, database=db)
    findings = check([Line(code, units=limit + 1)], day, database=db)
    assert [item.reason for item in findings] == ["unit_limit_exceeded"]


@pytest.fixture(scope="module")
def real_ncci(tmp_path_factory):
    parts, limits = ncci_sources(REFDATA, QUARTER)
    missing = [str(n) for n, p in enumerate(parts, 1) if not p.is_file()]
    if missing:
        pytest.skip(f"Missing 2027Q1 practitioner PTP parts {', '.join(missing)}.")
    if not limits.is_file():
        pytest.skip("Missing the 2027Q1 practitioner MUE table.")
    root = tmp_path_factory.mktemp("ncci")
    load_ptp_edits(parts, root / DATABASE_PATH, QUARTER)
    load_unit_limits(limits, root / DATABASE_PATH, QUARTER)
    return root


@pytest.mark.parametrize(
    "second, expected",
    [("45380", "modifier missing"), ("45380:XS", "modifier present")],
)
def test_real_check(real_ncci, capsys, second, expected):
    assert main(["check", "45385", second], root=real_ncci) == 0
    output = capsys.readouterr().out.lower()
    assert "45385 (column one)" in output
    assert "45380 (column two)" in output
    assert "allowed with modifier" in output
    assert expected in output
