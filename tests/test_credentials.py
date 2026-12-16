"""Synthetic credential, payment and education examples."""

from datetime import date
from decimal import Decimal

import pytest

from giwrvu.credentials import ledger
from giwrvu.intake import connect, initialize

TODAY = date(2099, 1, 15)


@pytest.fixture
def db(tmp_path):
    path = tmp_path / "test.db"
    initialize(path)
    initialize(path)
    with connect(path) as db:
        yield db


def item(**changes):
    return dict(
        {
            "name": "Blue circle",
            "issuer": "Shape club",
            "kind": "membership",
            "expires_on": "2099-01-25",
            "cycle_months": "4",
            "window_days": "10",
            "url": "https://example.test/blue",
            "notes": "Sample credential",
            "reimbursable": "on",
        },
        **changes,
    )


def paid(**changes):
    return dict(
        {
            "paid_on": "2099-01-05",
            "amount": "24.15",
            "covers_from": "2099-01-26",
            "covers_to": "2099-05-25",
            "note": "Sample payment",
        },
        **changes,
    )


def entry(**changes):
    return dict(
        {
            "date": "2099-01-15",
            "title": "Shape workshop",
            "hours": "1.25",
            "category": "Circles",
            "note": "Sample entry",
        },
        **changes,
    )


def goal(**changes):
    return dict(
        {
            "hours": "5",
            "period_start": "2099-01-01",
            "period_end": "2099-01-30",
            "category": "",
        },
        **changes,
    )


@pytest.mark.parametrize(
    "days,status", [(11, "fine"), (10, "due soon"), (0, "due soon"), (-1, "overdue")]
)
def test_status_boundaries(days, status):
    assert ledger.status(days, 10) == status


def test_active_summary_and_archive(db):
    later = ledger.save_credential(db, item(name="Later", expires_on="2099-11-01"))
    current = ledger.save_credential(db, item())
    past = ledger.save_credential(db, item(name="Older", expires_on="2099-01-14"))
    assert ledger.due_count(db, TODAY) == 2
    rows = ledger.credentials(db, TODAY)
    assert [r["credential_id"] for r in rows] == [past, current, later]
    assert rows[0]["days"] == -1 and rows[0]["status"] == "overdue"
    ledger.save_credential(db, item(name="Older", archived="on"), past)
    assert ledger.due_count(db, TODAY) == 1
    assert [r["credential_id"] for r in ledger.credentials(db, TODAY)] == [
        current,
        later,
    ]
    assert len(ledger.credentials(db, TODAY, archived=True)) == 3


@pytest.mark.parametrize("key", ["name", "notes"])
def test_long_numbers_are_never_saved(db, key):
    with pytest.raises(ValueError, match="numbers are not stored here"):
        ledger.save_credential(db, item(**{key: "badge123456A"}))
    assert db.execute("SELECT count(*) FROM credentials").fetchone()[0] == 0


@pytest.mark.parametrize(
    "changes",
    [
        {"issuer": "Club 01/12/2099"},
        {"cycle_months": "0"},
        {"window_days": "-1"},
        {"url": "javascript:alert(1)"},
        {"url": "https://user:secret@example.test"},
        {"url": "https://example.test\nBAD:"},
        {"expires_on": "2099-02-29"},
    ],
)
def test_rejects_invalid_credential(db, changes):
    with pytest.raises(ValueError):
        ledger.save_credential(db, item(**changes))


def test_partial_payment_states_and_age(db):
    key = ledger.save_credential(db, item())
    other = ledger.save_credential(db, item(name="Other", reimbursable=""))
    ledger.add_payment(db, other, paid(amount="200"))
    first = ledger.add_payment(db, key, paid())
    ledger.add_payment(db, key, paid(paid_on="2099-01-12", amount="0.10"))
    assert ledger.get_credential(db, key)["expires_on"] == "2099-01-25"
    rows, total = ledger.outstanding(db, TODAY)
    assert total == Decimal("24.25")
    assert [(p["age"], p["state"]) for p in rows] == [(10, "paid"), (3, "paid")]
    ledger.reimburse(db, first, {"submitted_on": "2099-01-07"})
    assert ledger.outstanding(db, TODAY)[0][0]["state"] == "submitted for reimbursement"
    ledger.reimburse(
        db, first, {"reimbursed_on": "2099-01-10", "reimbursed_amount": "8.30"}
    )
    rows, total = ledger.outstanding(db, TODAY)
    assert rows[0]["remaining"] == Decimal("15.85") and total == Decimal("15.95")
    ledger.reimburse(
        db, first, {"reimbursed_on": "2099-01-12", "reimbursed_amount": "24.15"}
    )
    assert ledger.outstanding(db, TODAY)[1] == Decimal("0.10")
    assert (
        next(p for p in ledger.payments(db, TODAY, key) if p["payment_id"] == first)[
            "state"
        ]
        == "reimbursed"
    )


def test_no_invalid_amounts_or_backwards_periods(db):
    key = ledger.save_credential(db, item())
    for data in (
        paid(amount="NaN"),
        paid(amount="-1"),
        paid(covers_to="2099-01-01"),
        paid(note="ID 123456"),
    ):
        with pytest.raises(ValueError):
            ledger.add_payment(db, key, data)
    payment = ledger.add_payment(db, key, paid())
    with pytest.raises(ValueError):
        ledger.reimburse(
            db, payment, {"reimbursed_amount": "10", "reimbursed_on": "2099-01-15"}
        )
    with pytest.raises(ValueError):
        ledger.reimburse(db, payment, {"submitted_on": "2099-01-01"})
    for data in (entry(hours="0"), entry(hours="Inf"), entry(note="Full 2099-01-02")):
        with pytest.raises(ValueError):
            ledger.add_education(db, data)


def test_progress_includes_both_ends_and_counts_an_entry_for_several_goals(db):
    a = ledger.save_credential(db, item())
    b = ledger.save_credential(db, item(name="Red triangle"))
    ledger.add_requirement(db, a, goal(category="Circles"))
    ledger.add_requirement(db, b, goal())
    ledger.add_education(db, entry(date="2098-12-31", hours="90"))
    ledger.add_education(db, entry(date="2099-01-31", hours="90"))
    ledger.add_education(db, entry(date="2099-01-01", hours="1.15"))
    ledger.add_education(db, entry(category="Triangles", hours="1.35"))
    progress = ledger.requirements(db, TODAY)
    assert [(p["done"], p["behind"]) for p in progress] == [
        (Decimal("1.15"), True),
        (Decimal("2.5"), False),
    ]
    ledger.add_education(db, entry(date="2099-01-30", hours="3.85"))
    assert ledger.requirements(db, TODAY, a)[0]["done"] == Decimal("5.00")
    assert ledger.requirements(db, TODAY, b)[0]["done"] == Decimal("6.35")
    assert ledger.categories(db) == ["Circles", "Triangles"]


def test_future_and_past_progress_and_archived_requirements(db):
    key = ledger.save_credential(db, item())
    ledger.add_requirement(db, key, goal(period_end="2099-01-01"))
    assert not ledger.requirements(db, date(2098, 12, 31))[0]["behind"]
    assert ledger.requirements(db, date(2099, 1, 1))[0]["behind"]
    assert ledger.requirements(db, TODAY)[0]["behind"]
    ledger.save_credential(db, item(archived="on"), key)
    assert ledger.requirements(db, TODAY) == []
    assert len(ledger.requirements(db, TODAY, key)) == 1
