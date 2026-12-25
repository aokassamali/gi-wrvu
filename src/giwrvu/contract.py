"""Database-local contract choices. Example TOML amounts are never pay inputs."""

import re
from dataclasses import dataclass, fields
from datetime import date
from decimal import Decimal

from giwrvu.engine.value import MODES, ZERO
from giwrvu.refdata.fee_schedule import VISIT_MODIFIERS
from giwrvu.settings import Settings

DATE_BASES = {
    "service_date": "Date of service",
    "claim_submitted": "Claim submitted",
    "claim_posted": "Claim posted",
    "payment_posted": "Payment posted",
}


def available_bases(db):
    # A year alone cannot assign work to a month.
    available = {"service_date"}
    for basis in DATE_BASES.keys() - available:
        if db.execute(
            f"SELECT 1 FROM current_hospital_lines WHERE length({basis}) >= 7 LIMIT 1"
        ).fetchone():
            available.add(basis)
    return available


@dataclass(frozen=True, repr=False)
class Contract:
    rate_per_wrvu: Decimal | None = None
    base_salary: Decimal | None = None
    incentive: Decimal = ZERO
    benchmark_weekly: Decimal | None = None
    hospital_weekly: Decimal | None = None
    credit_mode: str = "full"
    credit_date_basis: str = "service_date"
    fee_schedule_release: str = ""
    start_month: int = 1
    visit_modifier: str = "B1"
    credit_uplift: bool = True
    start_date: date | None = None
    length_years: int | None = None
    yearly_target: Decimal | None = None
    call_week_wrvu: Decimal | None = None

    @property
    def effective_rate(self):
        if self.rate_per_wrvu is not None:
            return self.rate_per_wrvu * (1 + self.incentive)

    @property
    def break_even(self):
        if self.effective_rate is not None and self.base_salary is not None:
            return self.base_salary / self.effective_rate


def releases(db):
    if not db.execute(
        "SELECT 1 FROM sqlite_schema WHERE name='fee_schedule'"
    ).fetchone():
        return []
    return [
        r[0]
        for r in db.execute(
            "SELECT DISTINCT release FROM fee_schedule ORDER BY release DESC"
        )
    ]


def _number(value):
    if not value:
        return None
    if not re.fullmatch(r"(?:[0-9]{1,12}(?:\.[0-9]{0,10})?|\.[0-9]{1,10})", value):
        raise ValueError(
            "Enter non-negative numbers without currency symbols or separators."
        )
    return Decimal(value)


def _parse(values, settings, available):
    rate = _number(values.get("rate_per_wrvu"))
    if rate == ZERO:
        raise ValueError("The rate per wRVU must be greater than zero.")
    incentive = _number(values.get("incentive")) or ZERO
    if incentive > Decimal("0.05"):
        raise ValueError("Enter an incentive from 0 to 0.05.")
    start = values.get("start_month", "1")
    if not re.fullmatch(r"[1-9]|1[0-2]", start):
        raise ValueError("Choose the month the contract year starts.")
    day = values.get("start_date")
    try:
        first = date.fromisoformat(day) if day else None
        if first and (first.isoformat() != day or not 4 <= first.year <= 9998):
            raise ValueError
    except ValueError:
        raise ValueError("Choose a valid contract start date.") from None
    length = values.get("length_years")
    if length:
        if not first:
            raise ValueError("Enter the contract start date to use a contract length.")
        if not re.fullmatch(r"[1-9][0-9]?", length) or first.year + int(length) > 9999:
            raise ValueError("Enter a contract length of 1 to 99 whole years.")
    target = _number(values.get("yearly_target"))
    if target == ZERO:
        raise ValueError("Enter a positive yearly target or leave it blank.")
    mode = values.get("credit_mode", settings.credit_mode)
    if mode not in MODES:
        raise ValueError("Choose a credit mode.")
    basis = values.get("credit_date_basis", "service_date")
    if basis not in DATE_BASES:
        raise ValueError("Choose a credit date basis.")
    default = settings.fee_schedule_release
    if default == "SAMPLE":
        default = next((r for r in available if r != "SAMPLE"), default)
    modifier = values.get("visit_modifier", "B1")
    include = values.get("credit_uplift", "yes")
    if modifier not in VISIT_MODIFIERS or include not in ("yes", "no"):
        raise ValueError("Choose a visit modifier and whether to include the uplift.")
    return Contract(
        credit_date_basis=basis,
        visit_modifier=modifier,
        credit_uplift=include == "yes",
        rate_per_wrvu=rate,
        base_salary=_number(values.get("base_salary")),
        incentive=incentive,
        benchmark_weekly=_number(values.get("benchmark_weekly")),
        hospital_weekly=_number(values.get("hospital_weekly")),
        start_month=int(start),
        start_date=first,
        length_years=int(length) if length else None,
        yearly_target=target,
        call_week_wrvu=_number(values.get("call_week_wrvu")),
        credit_mode=mode,
        fee_schedule_release=values.get("fee_schedule_release", default),
    )


def _stored(db):
    return {
        k.removeprefix("contract."): v
        for k, v in db.execute(
            "SELECT name,value FROM app_settings WHERE name LIKE 'contract.%'"
        )
    }


def read_contract(db, settings: Settings, *, available=None) -> Contract:
    return _parse(
        _stored(db), settings, releases(db) if available is None else available
    )


def save_contract(db, settings: Settings, form) -> Contract:
    previous = _stored(db)
    available = releases(db)
    current = _parse(previous, settings, available)
    values = {f.name: form[f.name].strip() for f in fields(Contract) if f.name in form}
    updated = _parse(previous | values, settings, available)
    if (
        updated.credit_date_basis != "service_date"
        and updated.credit_date_basis not in available_bases(db)
    ):
        raise ValueError("The hospital lines do not supply that date.")
    if updated.fee_schedule_release not in {*available, current.fee_schedule_release}:
        raise ValueError("Choose a loaded fee schedule.")

    def encode(value):
        if value is None:
            return ""
        if isinstance(value, bool):
            return "yes" if value else "no"
        return format(value, "f") if isinstance(value, Decimal) else str(value)

    db.executemany(
        "INSERT OR REPLACE INTO app_settings(name,value) VALUES (?,?)",
        [
            (f"contract.{f.name}", encode(getattr(updated, f.name)))
            for f in fields(Contract)
        ],
    )
    return updated


def change_week(db, start, operation):
    """Check both sides of a seven-day interval under the same write lock."""
    db.execute("BEGIN IMMEDIATE")
    if operation == "remove":
        db.execute("DELETE FROM call_weeks WHERE week_start=?", (str(start),))
    elif operation == "add":
        day = start.isoformat()
        if db.execute(
            """SELECT 1 FROM call_weeks
               WHERE length(week_start)=10 AND week_start BETWEEN date(?, '-6 days') AND date(?, '+6 days')""",
            (day, day),
        ).fetchone():
            raise ValueError(
                "Call weeks cannot overlap. Choose a start at least seven days apart."
            )
        db.execute("INSERT INTO call_weeks(week_start) VALUES (?)", (day,))
    else:
        raise ValueError("Choose Add or Remove.")
