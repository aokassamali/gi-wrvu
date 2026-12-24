"""Exact contract math. Only round a result when it is ready to display."""

from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal

from giwrvu.contract import Contract
from giwrvu.engine.value import HUNDREDTH, ZERO


def rounded(amount: Decimal) -> Decimal:
    return amount.quantize(HUNDREDTH, rounding=ROUND_HALF_UP)


def shift(month: date, count: int) -> date:
    year, index = divmod(month.month - 1 + count, 12)
    return date(month.year + year, index + 1, 1)


DAY = timedelta(days=1)
PERIODS = {
    "month": ("Month", 1),
    "quarter": ("Quarter", 3),
    "half": ("6 months", 6),
    "year": ("Year", 12),
}


def year_start(day, start_month):
    return date(day.year - (day.month < start_month), start_month, 1)


def weekdays(first, last):
    """Monday through Friday, inclusive at both ends."""
    weeks, extra = divmod(max(0, (last - first).days + 1), 7)
    return 5 * weeks + sum((first.weekday() + i) % 7 < 5 for i in range(extra))


def target_for(annual, first, last, start_month):
    """Each contract year has its own denominator. Never round a daily amount."""
    total = ZERO
    while first <= last:
        start = year_start(first, start_month)
        end = shift(start, 12) - DAY
        total += annual * weekdays(first, min(last, end)) / weekdays(start, end)
        first = end + DAY
    return total


def projection(total, first, last, end):
    elapsed = weekdays(first, last)
    if total is not None and elapsed:
        return total * weekdays(first, end) / elapsed


@dataclass(frozen=True)
class Span:
    kind: str
    first: date
    through: date
    end: date
    label: str

    @property
    def month(self):
        return self.through.isoformat()[:7]

    @classmethod
    def select(cls, kind, contract, today, anchor=""):
        if kind == "contract":
            first, years = contract.start_date, contract.length_years
            if not first or not years:
                raise ValueError("Set a contract start date and length.")
            # A February 29 start includes February 28 in a non-leap final year.
            end = shift(first, 12 * years) + timedelta(days=first.day - 2)
            through = min(today, end)
            year = (
                through.year
                - first.year
                + ((through.month, through.day) >= (first.month, first.day))
            )
            return cls(kind, first, through, end, f"Year {year} of {years}")
        if kind not in PERIODS:
            raise ValueError("Choose a period.")
        name, size = PERIODS[kind]
        day = (
            Period.for_month(anchor, contract.start_month, today=today).month
            if anchor
            else today
        )
        if day > today or day.year < 4:
            raise ValueError("Choose a current or earlier period.")
        first = shift(day, -((day.month - contract.start_month) % size))
        end = shift(first, size) - DAY
        label = f"Full {name.lower()}" if end < today else f"{name} to date"
        return cls(kind, first, min(end, today), end, label)


@dataclass(frozen=True)
class Period:
    month: date
    start: date
    through: date

    @classmethod
    def for_month(cls, month: str, start_month: int, *, today=None):
        first = date.fromisoformat(month + "-01")
        if first.isoformat()[:7] != month or not 3 <= first.year <= 9998:
            raise ValueError("Choose a month.")
        start = year_start(first, start_month)
        today = today or datetime.now(UTC).astimezone().date()
        end = shift(first, 1) - timedelta(days=1)
        return cls(first, start, today if first <= today <= end else end)

    @property
    def elapsed(self):
        return (self.through - self.start).days + 1

    @property
    def days(self):
        return (shift(self.start, 12) - self.start).days


@dataclass(frozen=True, repr=False)
class Pay:
    performance_month: Decimal | None
    performance_ytd: Decimal | None
    projected_payout: Decimal | None
    year_line: Decimal
    month_line: Decimal
    ytd_line: Decimal
    month_gap: Decimal | None
    ytd_gap: Decimal | None
    year_gap: Decimal | None


def pay(
    contract: Contract,
    month: Decimal | None,
    ytd: Decimal | None,
    period: Period,
    *,
    first: date | None = None,
) -> Pay | None:
    base = contract.base_salary
    rate = contract.effective_rate
    annual = contract.break_even
    if annual is None:
        return None
    monthly = target_for(
        annual, first or period.month, period.through, contract.start_month
    )
    prorated = target_for(annual, period.start, period.through, contract.start_month)
    payout = None
    projected = projection(
        ytd, period.start, period.through, shift(period.start, 12) - DAY
    )
    if projected is not None:
        payout = rounded(max(ZERO, rate * projected - base))
    return Pay(
        performance_month=rounded(rate * month) if month is not None else None,
        performance_ytd=rounded(rate * ytd) if ytd is not None else None,
        projected_payout=payout,
        year_line=rounded(annual),
        month_line=rounded(monthly),
        ytd_line=rounded(prorated),
        month_gap=rounded(month - monthly) if month is not None else None,
        ytd_gap=rounded(ytd - prorated) if ytd is not None else None,
        year_gap=rounded(ytd - annual) if ytd is not None else None,
    )
