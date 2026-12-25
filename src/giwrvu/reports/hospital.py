"""Compare monthly statements with local credit for the same periods."""

import re
from dataclasses import dataclass, field
from decimal import Decimal

from giwrvu.engine.pay import Period, rounded, shift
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
    log: Decimal | None
    gap: Decimal | None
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
class Hospital:
    entry: Statement | None
    month: Comparison | None
    ytd: Comparison | None
    missing_months: list[str]
    possible: Possible
    missing_ytd: list[str] = field(default_factory=list)


def _compare(totals, entries, rate):
    cases = sum(e.case_count for e in entries)
    visits = (
        None
        if any(e.visit_count is None for e in entries)
        else sum(e.visit_count for e in entries)
    )
    wrvu = sum((e.wrvu for e in entries), ZERO)

    def difference(amount):
        if amount is None:
            return Difference(None, None, None)
        gap = amount - wrvu
        return Difference(
            amount, gap, rounded(gap * rate) if rate is not None else None
        )

    return Comparison(
        totals.case_count,
        cases,
        totals.case_count - cases,
        totals.visit_count,
        visits,
        totals.visit_count - visits if visits is not None else None,
        wrvu,
        difference(totals.full),
        difference(totals.modifier_adjusted),
        totals.missing_calls,
    )


def compare(
    report,
    entries,
    matched_ytd,
    rate,
    mode_difference,
    *,
    first=None,
    matched_period=None,
):
    period = report.period
    entry = entries.get(period.month.isoformat()[:7])

    def missing_since(start):
        missing = []
        current = start.replace(day=1)
        while current <= period.month:
            key = current.isoformat()[:7]
            if key not in entries:
                missing.append(key)
            current = shift(current, 1)
        return missing

    if first:
        selected = [v for k, v in entries.items() if k >= first.isoformat()[:7]]
        comparison = _compare(matched_period, selected, rate) if selected else None
    else:
        comparison = _compare(report.month, [entry], rate) if entry else None
    ytd = [v for k, v in entries.items() if k >= period.start.isoformat()[:7]]
    missing_ytd = missing_since(period.start)
    pending = report.drafts + report.later
    return Hospital(
        entry,
        comparison,
        _compare(matched_ytd, ytd, rate) if ytd else None,
        missing_since(first) if first else missing_ytd,
        Possible(
            report.unlisted_estimate,
            len(report.unvalued) + len(report.unvalued_visits),
            len(pending),
            sum((case.credit or ZERO for case in pending), ZERO),
            report.month.uplift,
            mode_difference,
        ),
        missing_ytd,
    )
