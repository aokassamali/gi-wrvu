import sqlite3
from contextlib import closing
from decimal import Decimal
from pathlib import Path

import pytest

from giwrvu.cli import main
from giwrvu.refdata.fee_schedule import find_source, load_fee_schedule, lookup

pytestmark = pytest.mark.refdata
RELEASE = "RVU27A"


@pytest.fixture(scope="module")
def real_fees(tmp_path_factory):
    refdata = Path(__file__).resolve().parents[1] / "private/refdata"
    directory = refdata / RELEASE
    try:
        source = find_source(directory if directory.is_dir() else refdata, RELEASE)
    except FileNotFoundError:
        pytest.skip("Unpack RVU27A to run the 2027 integration tests.")
    database = tmp_path_factory.mktemp("fees") / "private/data/giwrvu.sqlite3"
    load_fee_schedule(source, database, RELEASE)
    return database, source


@pytest.mark.parametrize(
    ("code", "expected"), [("99213", "1.30"), ("99214", "1.92"), ("99204", "2.60")]
)
def test_january_work_rvus(real_fees, code, expected):
    database, _ = real_fees
    assert lookup(database, RELEASE, code).work_rvu == Decimal(expected)


def test_modifier_and_endoscopic_base(real_fees):
    database, _ = real_fees
    assert lookup(database, RELEASE, "74328", "26") is not None
    fee = lookup(database, RELEASE, "45385")
    assert fee.mult_proc == "3"
    assert fee.endo_base


def test_contractor_priced_lookup(real_fees, capsys):
    database, _ = real_fees
    assert main(["lookup", "43499"], root=database.parents[2]) == 0
    output = capsys.readouterr().out
    assert "no value in fee schedule" in output
    assert "0.00" not in output


def test_both_formats_produce_the_same_table(real_fees):
    database, source = real_fees
    text_files = [
        p
        for p in source.parent.glob("*")
        if p.stem == source.stem and p.suffix.lower() == ".txt"
    ]
    if source.suffix.lower() != ".csv" or not text_files:
        pytest.skip("Both CMS file formats are required for comparison.")
    second = database.with_name("fixed.sqlite3")
    load_fee_schedule(text_files[0], second, RELEASE)
    with closing(sqlite3.connect(database)) as db:
        db.execute("ATTACH DATABASE ? AS fixed", (str(second),))
        assert db.execute(
            "SELECT count(*) FROM (SELECT * FROM main.fee_schedule EXCEPT SELECT * FROM fixed.fee_schedule)"
        ).fetchone() == (0,)
        assert db.execute(
            "SELECT count(*) FROM (SELECT * FROM fixed.fee_schedule EXCEPT SELECT * FROM main.fee_schedule)"
        ).fetchone() == (0,)
