"""Build chart series from the report's dated credit, without reading the log again."""

from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from giwrvu.contract import Contract
from giwrvu.engine.pay import (
    DAY,
    Span,
    projection,
    rounded,
    shift,
    target_for,
    weekdays,
)
from giwrvu.engine.value import ZERO
from giwrvu.reports.month import Month

TYPES = {
    "colon": ("Colonoscopy", "#12A594"),
    "egd": ("EGD", "#5B6FE0"),
    "ercp": ("ERCP", "#F0835A"),
    "eus": ("EUS", "#A565C4"),
    "visits": ("Visits", "#C9930F"),
    "calls": ("Call weeks", "#D65A8A"),
    "other": ("Other", "#8A8F98"),
}


@dataclass
class Bar:
    first: date
    last: date
    parts: dict[str, Decimal]
    previous: Decimal
    rate: Decimal | None

    @property
    def total(self):
        return sum(self.parts.values(), ZERO)

    @property
    def display(self):
        return rounded(self.previous + self.total) - rounded(self.previous)

    @property
    def dollars(self):
        if self.rate is not None:
            return rounded((self.previous + self.total) * self.rate) - rounded(
                self.previous * self.rate
            )

    def breakdown(self, dollars):
        # Differences of rounded running totals keep displayed cents additive
        # across both bars and types, even for fractional credit.
        rate = self.rate if dollars else 1
        running = self.previous
        for key, amount in self.parts.items():
            before = rounded(running * rate)
            running += amount
            yield key, rounded(running * rate) - before


@dataclass
class Pace:
    salary: bool
    expected: Decimal
    target: Decimal
    gap: Decimal
    average: Decimal | None
    needed: Decimal | None
    projected: Decimal | None
    points: list[tuple[Decimal, Decimal]]

    @property
    def scale(self):
        return max(self.target, self.points[-1][0]) or 1

    def lines(self):
        """End labels share a gutter. Separate them even when the lines meet."""
        peak = max(self.points[-1]) or 1
        actual, target = (140 - 120 * value / peak for value in self.points[-1])
        labels = [actual, target]
        if abs(actual - target) < 20:
            labels[0 if actual > target else 1] = max(actual, target) + 20
        for column in range(2):
            path = " ".join(
                f"{8 + 276 * i / (len(self.points) - 1):.2f},{140 - 120 * pair[column] / peak:.2f}"
                for i, pair in enumerate(self.points)
            )
            yield path, labels[column], self.points[-1][column]


@dataclass
class Charts:
    value: Decimal | None
    pace: Pace | None
    weekly: bool
    missing_days: bool
    bars: list[Bar]
    legend: dict
    peak: Decimal


def _pace(span, contract, total, daily):
    annual = contract.yearly_target or contract.break_even
    if annual is None or total is None:
        return None

    def target(last):
        return target_for(annual, span.first, last, contract.start_month)

    points = [(ZERO, ZERO)]
    day = span.first
    while day <= span.through:
        points.append((points[-1][0] + daily.get(day, ZERO), target(day)))
        day += DAY
    expected = points[-1][1]
    goal = target(span.end)
    elapsed = weekdays(span.first, span.through)
    remaining = weekdays(span.through + DAY, span.end)
    return Pace(
        contract.yearly_target is None,
        expected,
        goal,
        rounded(total - expected),
        total * 5 / elapsed if elapsed else None,
        max(ZERO, goal - total) * 5 / remaining if remaining else None,
        projection(total, span.first, span.through, span.end),
        points,
    )


def charts(report: Month, span: Span, contract: Contract) -> Charts:
    missing = any(len(day) == 7 for day, _, _ in report.credits)
    weekly = span.kind in ("month", "quarter") and not missing
    daily = defaultdict(Decimal)
    groups = defaultdict(lambda: defaultdict(Decimal))

    def start(day):
        if weekly:
            return max(day - DAY * day.weekday(), span.first)
        return max(shift(day, 0), span.first)

    for stamp, family, amount in report.credits:
        if amount is None:
            continue
        if len(stamp) == 7:
            day = min(shift(date.fromisoformat(stamp + "-01"), 1) - DAY, span.through)
        else:
            day = date.fromisoformat(stamp)
        daily[day] += amount
        groups[start(day)][family if family in TYPES else "other"] += amount

    rate = contract.effective_rate
    bars = []
    first = span.first
    running = ZERO
    while first <= span.through:
        last = first + DAY * (6 - first.weekday()) if weekly else shift(first, 1) - DAY
        amounts = groups[first]
        bar = Bar(
            first,
            min(span.through, last),
            {k: amounts[k] for k in TYPES if amounts.get(k)},
            running,
            rate,
        )
        running += bar.total
        bars.append(bar)
        first = bar.last + DAY
    legend = {k: v for k, v in TYPES.items() if any(k in b.parts for b in bars)}
    total = report.month.total
    return Charts(
        rounded(rate * total) if rate is not None and total is not None else None,
        _pace(span, contract, total, daily),
        weekly,
        missing,
        bars,
        legend,
        max((b.total for b in bars), default=ZERO) or Decimal(1),
    )
