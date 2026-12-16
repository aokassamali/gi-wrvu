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
        start = date(first.year - (first.month < start_month), start_month, 1)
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
    performance_month: Decimal
    performance_ytd: Decimal
    projected_payout: Decimal
    year_line: Decimal
    month_line: Decimal
    ytd_line: Decimal
    month_gap: Decimal
    ytd_gap: Decimal
    year_gap: Decimal


def pay(contract: Contract, month: Decimal, ytd: Decimal, period: Period) -> Pay | None:
    base = contract.base_salary
    if contract.rate_per_wrvu is None or base is None:
        return None
    rate = contract.rate_per_wrvu * (1 + contract.incentive)
    annual = base / rate
    monthly = annual / 12
    prorated = annual * period.elapsed / period.days
    projected = rate * ytd * period.days / period.elapsed
    return Pay(
        performance_month=rounded(rate * month),
        performance_ytd=rounded(rate * ytd),
        projected_payout=rounded(max(ZERO, projected - base)),
        year_line=rounded(annual),
        month_line=rounded(monthly),
        ytd_line=rounded(prorated),
        month_gap=rounded(month - monthly),
        ytd_gap=rounded(ytd - prorated),
        year_gap=rounded(ytd - annual),
    )
