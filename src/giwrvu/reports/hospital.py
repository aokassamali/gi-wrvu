"""Compare monthly statements with local credit for the same periods."""

import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from giwrvu.engine.pay import DAY, Period, rounded, shift
from giwrvu.engine.value import ZERO
from giwrvu.privacy import identifiers


def _count(value):
    if not re.fullmatch(r"[0-9]{1,9}", value.strip()):
        raise ValueError("Use whole, non-negative counts.")
    return int(value)


def work_value(value):
    if not re.fullmatch(
        r"-?(?:[0-9]{1,12}(?:\.[0-9]{0,10})?|\.[0-9]{1,10})", value.strip()
    ):
        raise ValueError("Enter wRVUs as a decimal number.")
    return Decimal(value)


def save_month(db, month, case_count, wrvu, visit_count="", source=""):
    Period.for_month(month, 1)
    source = source.strip()
    if identifiers(source):
        raise ValueError(
            "Remove long numbers and full dates from the source before saving."
        )
    db.execute(
        """INSERT INTO hospital_months(month, case_count, wrvu, visit_count, source)
           VALUES (?,?,?,?,?)
           ON CONFLICT(month) DO UPDATE SET
               case_count=excluded.case_count, wrvu=excluded.wrvu,
               visit_count=excluded.visit_count, source=excluded.source,
               entered_at=CURRENT_TIMESTAMP""",
        (
            month,
            _count(case_count),
            str(work_value(wrvu)),
            _count(visit_count) if visit_count.strip() else None,
            source,
        ),
    )


@dataclass
class Statement:
    case_count: int
    wrvu: Decimal
    visit_count: int | None
    source: str = field(repr=False)
    entered_at: str


def statements(db, period, first=None):
    return {
        row["month"]: Statement(
            row["case_count"],
            Decimal(row["wrvu"]),
            row["visit_count"],
            row["source"],
            row["entered_at"],
        )
        for row in db.execute(
            "SELECT * FROM hospital_months WHERE month BETWEEN ? AND ? ORDER BY month",
            (
                min(first or period.start, period.start).isoformat()[:7],
                period.month.isoformat()[:7],
            ),
        )
    }


@dataclass(repr=False)
class Difference:
    log: Decimal
    gap: Decimal
    pay_gap: Decimal | None


@dataclass
class Comparison:
    log_cases: int
    hospital_cases: int
    case_gap: int
    log_visits: int
    hospital_visits: int | None
    visit_gap: int | None
    hospital_wrvu: Decimal
    full: Difference
    modifier_adjusted: Difference
    missing_calls: int


@dataclass
class Possible:
    unlisted: Decimal
    unvalued: int
    pending: int
    provisional: Decimal
    uplift: Decimal
    modes: Decimal


@dataclass
class HospitalRow:
    month: date
    partial: bool
    entry: Statement | None
    difference: Difference | None
    dollars: Decimal | None


@dataclass
class Hospital:
    entry: Statement | None
    month: Comparison | None
    ytd: Comparison | None
    missing_months: list[str]
    possible: Possible
    missing_ytd: list[str]
    rows: dict[str, HospitalRow]
    covered: list[str]
    peak: Decimal
    difference: Difference | None


def _difference(log, hospital, rate):
    gap = log - hospital
    return Difference(log, gap, rounded(gap * rate) if rate is not None else None)


def _compare(totals, case_count, entries, rate):
    if not totals:
        return None
    reported = [entries[key] for key in totals]
    cases = sum(e.case_count for e in reported)
    visits = (
        None
        if any(e.visit_count is None for e in reported)
        else sum(e.visit_count for e in reported)
    )
    wrvu = sum((e.wrvu for e in reported), ZERO)
    months = totals.values()
    log_visits = sum(m.visit_count for m in months)
    return Comparison(
        case_count,
        cases,
        case_count - cases,
        log_visits,
        visits,
        log_visits - visits if visits is not None else None,
        wrvu,
        _difference(sum(m.full for m in months), wrvu, rate),
        _difference(sum(m.modifier_adjusted for m in months), wrvu, rate),
        sum(m.missing_calls for m in months),
    )


def compare(report, entries, contract, selected, cases, ytd, ytd_cases, *, span):
    period = report.period
    rate = contract.rate_per_wrvu
    comparison = _compare(selected, cases, entries, rate)
    rows = {}
    covered = []
    peak = ZERO
    first = span.first if span else period.month
    current = shift(first, 0)
    while current <= period.month:
        key = current.isoformat()[:7]
        following = shift(current, 1)
        partial = first > current or period.through < following - DAY
        entry = entries.get(key)
        difference = dollars = None
        if entry:
            covered.append(current.strftime("%b %Y"))
            amount = selected[key].total
            peak = max(peak, amount, entry.wrvu)
            difference = _difference(amount, entry.wrvu, rate)
            if rate is not None:
                dollars = rounded(entry.wrvu * rate)
        rows[key] = HospitalRow(current, partial, entry, difference, dollars)
        current = following

    missing_ytd = []
    current = period.start
    while current <= period.month:
        key = current.isoformat()[:7]
        if key not in entries:
            missing_ytd.append(key)
        current = shift(current, 1)
    pending = report.drafts + report.later
    return Hospital(
        entries.get(period.month.isoformat()[:7]),
        comparison,
        _compare(ytd, ytd_cases, entries, rate),
        [key for key in rows if key not in entries] if span else missing_ytd,
        Possible(
            report.unlisted_estimate,
            len(report.unvalued) + len(report.unvalued_visits),
            len(pending),
            sum((case.credit or ZERO for case in pending), ZERO),
            report.month.uplift,
            report.month.full - report.month.modifier_adjusted,
        ),
        missing_ytd,
        rows,
        covered,
        peak or Decimal(1),
        getattr(comparison, contract.credit_mode) if comparison else None,
    )
