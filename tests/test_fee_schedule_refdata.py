import sqlite3
from contextlib import closing
from decimal import ROUND_HALF_UP, Decimal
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


def cli_fields(root, capsys, *args):
    assert main([*args, "--release", RELEASE], root=root) == 0
    return dict(
        line.split(": ", 1)
        for line in capsys.readouterr().out.splitlines()
        if ": " in line
    )


def family_inputs(root, capsys, first_code, second_code):
    first = cli_fields(root, capsys, "lookup", first_code)
    second = cli_fields(root, capsys, "lookup", second_code)
    assert (
        first["Multiple procedure indicator"]
        == second["Multiple procedure indicator"]
        == "3"
    )
    base = first["Endoscopic base code"]
    assert base == second["Endoscopic base code"] != "-"
    base_row = cli_fields(root, capsys, "lookup", base)
    high, low = Decimal(first["Work RVU"]), Decimal(second["Work RVU"])
    assert high >= low
    return high, low, Decimal(base_row["Work RVU"])


def assert_totals(root, capsys, lines, full, adjusted):
    for mode, expected in (("full", full), ("modifier_adjusted", adjusted)):
        output = cli_fields(root, capsys, "value", *lines, "--mode", mode)
        assert Decimal(output["Full total"]) == full.quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
        assert Decimal(output["Credited total"]) == expected.quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )


def test_value_with_nonpricing_modifier_matches_lookup(real_fees, capsys):
    root = real_fees[0].parents[2]
    high, low, base = family_inputs(root, capsys, "45385", "45380")
    full = high + low
    adjusted = high + max(Decimal(0), low - base)
    assert_totals(root, capsys, ["45385", "45380:XS"], full, adjusted)


def test_value_with_two_units_and_pricing_modifier_matches_lookup(real_fees, capsys):
    root = real_fees[0].parents[2]
    high, low, base = family_inputs(root, capsys, "43274", "43264")
    component = cli_fields(root, capsys, "lookup", "74328", "--modifier", "26")
    assert component["Multiple procedure indicator"] not in ("2", "3")
    exempt = Decimal(component["Work RVU"])
    full = high * 2 + low + exempt
    adjusted = (
        high + max(Decimal(0), high - base) + max(Decimal(0), low - base) + exempt
    )
    assert_totals(root, capsys, ["43274x2", "43264", "74328:26"], full, adjusted)


@pytest.mark.parametrize(
    "code,plain,b1,b2",
    [
        ("99213", "1.30", "1.51", "1.72"),
        ("99204", "2.60", "3.02", "3.43"),
    ],
)
def test_visit_complexity_work(real_fees, code, plain, b1, b2):
    from giwrvu.engine.visits import visit_price

    database, _ = real_fees
    for modifier, expected in (("B1", b1), ("B2", b2)):
        result = visit_price(database, RELEASE, code, modifier, True)
        assert result.plain == Decimal(plain)
        assert result.credited == result.full == Decimal(expected)
        assert result.uplift == Decimal(expected) - Decimal(plain)
