"""The visit rules run against synthetic catalog rows and fee values."""

from dataclasses import replace
from decimal import Decimal
from pathlib import Path

import pytest

from giwrvu.contract import Contract
from giwrvu.engine.visits import VisitInput, evaluate, load_visits, visit_price
from giwrvu.intake import connect, initialize
from giwrvu.refdata.fee_schedule import load_fee_schedule

SAMPLE = Path(__file__).resolve().parents[1] / "sample"
D = Decimal


@pytest.fixture
def log(tmp_path):
    dbfile = tmp_path / "visits.sqlite3"
    load_fee_schedule(SAMPLE / "fee_schedule.csv", dbfile, "SAMPLE")
    initialize(dbfile)
    initialize(dbfile)
    catalog = load_visits(SAMPLE / "catalog/visits.csv")
    contract = Contract(fee_schedule_release="SAMPLE")
    with connect(dbfile) as db:
        yield db, catalog, contract


def preview(log, **changes):
    db, catalog, contract = log
    entry = VisitInput("2099-01-12", "office", "new", "time", "other", minutes=10)
    return evaluate(db, catalog, contract, replace(entry, **changes))


@pytest.mark.parametrize(
    "minutes,code,reason",
    [
        (4, None, "below_minimum"),
        (5, "Z0001", None),
        (9, "Z0001", None),
        (10, "Z0002", None),
        (20, "Z0002", None),
        (21, "Z0002", "above_maximum"),
    ],
)
def test_time_thresholds(log, minutes, code, reason):
    result = preview(log, minutes=minutes)
    assert (result.row.code if result.row else None) == code
    assert result.can_save == bool(code)
    assert [r.key for r in result.reasons] == ([reason] if reason else [])
    if reason:
        assert result.reasons[0].message


def test_complexity_must_match_the_catalog_for_this_kind(log):
    result = preview(
        log,
        setting="hospital",
        kind="initial",
        basis="complexity",
        mdm="small or medium",
    )
    assert result.row.code == "Z0007" and result.price.credited == D("2.50")
    assert result.flags == ["check:unreviewed"]
    assert not preview(log, basis="complexity", mdm="small or medium").can_save
    assert "above_maximum" not in [
        r.key
        for r in preview(log, setting="hospital", kind="initial", minutes=200).reasons
    ]


@pytest.mark.parametrize(
    "replacement,setting,code",
    [
        ("new", "office", "Z0002"),
        ("established", "office", "Z0004"),
        ("initial", "hospital", "Z0007"),
        ("subsequent", "hospital", "Z0009"),
    ],
)
def test_medicare_consult_requires_explicit_new_kind(log, replacement, setting, code):
    blocked = preview(log, kind="consult", payer="medicare")
    assert not blocked.can_save and blocked.row is None
    assert blocked.reasons[0].message == "Choose another shape."
    assert not preview(
        log, kind="consult", payer="medicare", report_as="consult"
    ).can_save
    chosen = preview(log, kind="consult", payer="medicare", report_as=replacement)
    assert chosen.can_save and chosen.row.code == code and chosen.row.setting == setting
    assert preview(log, kind="consult").row.code == "Z0005"


def test_ongoing_office_and_same_day_are_mutually_exclusive(log):
    result = preview(log, ongoing=True)
    assert result.modifiers == ("B1",)
    assert result.price.plain == D(2) and result.price.uplift == D("0.32")
    assert result.price.full == result.price.credited == D("2.32")
    same = preview(log, ongoing=True, same_day=True)
    assert same.modifiers == ("25",) and same.price.credited == D("2.00")
    assert "25" in same.reasons[0].message
    assert (
        preview(log, setting="hospital", kind="initial", ongoing=True).modifiers == ()
    )
    assert (
        preview(
            log, kind="consult", payer="medicare", report_as="initial", ongoing=True
        ).modifiers
        == ()
    )


def test_fallback_and_excluded_uplift(log):
    db, _, contract = log
    db.execute("UPDATE fee_schedule SET work_rvu='1.19' WHERE code='Z0002'")
    assert preview(log, ongoing=True).price.full == D("1.38")
    opts = replace(contract, visit_modifier="B2", credit_uplift=False)
    result = preview((db, log[1], opts), ongoing=True)
    assert result.modifiers == ("B2",)
    assert result.price.full == D("1.57")
    assert result.price.uplift == D("0.38")
    assert result.price.credited == D("1.19")
    db.execute("UPDATE fee_schedule SET work_rvu='1.29' WHERE code='Z0002'")
    assert preview(log, ongoing=True).price.full == D("1.50")


def test_fee_modifier_row_takes_precedence_even_if_unvalued(tmp_path):
    source = tmp_path / "fees.csv"
    source.write_text(
        (SAMPLE / "fee_schedule.csv").read_text()
        + "SAMPLE,Z0002,B1,SYN,4.87,0.40,0.60,0.02,,3,Z0001,F1,0\n"
        "SAMPLE,Z0002,B2,NO_VALUE,,,,,,,,,0\n"
    )
    path = tmp_path / "other.db"
    load_fee_schedule(source, path, "SAMPLE")
    with connect(path) as db:
        preferred = visit_price(db, "SAMPLE", "Z0002", "B1", True)
        assert preferred.full == D("4.87") and preferred.uplift == D("2.87")
        assert visit_price(db, "SAMPLE", "Z0002", "B2", True).credited is None
        assert visit_price(db, "SAMPLE", "Z0010", "B1", True).full is None
