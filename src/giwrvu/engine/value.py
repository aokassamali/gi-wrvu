"""Calculate full and contract-selected work RVUs for an already-coded case."""

import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

from giwrvu.engine.check import Line
from giwrvu.refdata.fee_schedule import DATABASE_PATH, MODIFIERS, Fee, lookup
from giwrvu.settings import PROJECT_ROOT

ZERO = Decimal(0)
HALF = Decimal("0.5")
HUNDREDTH = Decimal("0.01")
MODES = ("full", "modifier_adjusted")
HOSPITAL_MODIFIERS = frozenset({"52", "62", "80", "82", "AS"})
HOSPITAL_PROMPT = (
    "Enter the hospital's work RVUs for this code and modifier combination."
)


def hospital_modifiers(modifiers):
    """A combination needs its own answer, even if one modifier has a fee row."""
    if HOSPITAL_MODIFIERS.isdisjoint(modifiers):
        return ()
    return tuple(
        sorted(set(modifiers).intersection(HOSPITAL_MODIFIERS.union(MODIFIERS[1:])))
    )


@dataclass(frozen=True)
class Reason:
    code: str
    message: str


@dataclass
class LineValue:
    line: Line
    release: str
    full: Decimal | None
    credited: Decimal | None
    reasons: list[Reason] = field(default_factory=list)
    family_base: str | None = None
    adjusted: Decimal | None = None

    def manual(self, detail: str) -> None:
        self.credited = None
        self.reasons.append(
            Reason(
                "needs_manual_value", f"This line needs manual value entry. {detail}"
            )
        )


@dataclass(frozen=True)
class CaseValue:
    release: str
    mode: str
    lines: list[LineValue]
    full_total: Decimal | None
    credited_unrounded: Decimal | None

    @property
    def credited_total(self) -> Decimal | None:
        if self.credited_unrounded is None:
            return None
        return self.credited_unrounded.quantize(HUNDREDTH, rounding=ROUND_HALF_UP)


@dataclass
class _Unit:
    result: LineValue
    number: int
    credit: Decimal

    def explain(self, code: str, message: str) -> None:
        self.result.reasons.append(Reason(code, f"Unit {self.number} {message}"))


def _work(fee: Fee | None) -> Decimal | None:
    return fee.work_rvu if fee is not None and fee.has_value else None


def _full_fee(result, database):
    line = result.line
    pricing = set(line.modifiers).intersection(MODIFIERS[1:])
    if len(pricing) > 1:
        result.manual("Multiple pricing modifiers were supplied.")
        return None
    modifier = next(iter(pricing), "")
    fee = (
        lookup(database, result.release, line.code, modifier)
        if database is not None
        else None
    )
    work = _work(fee)
    if work is None:
        result.manual(
            "No matching fee schedule row."
            if fee is None
            else "The row has no work RVU."
        )
        return None
    if fee.mult_proc == "3":
        result.family_base = fee.endo_base or None
    result.full = result.credited = work * line.units
    if modifier:
        result.reasons.append(
            Reason("pricing_modifier", f"Used the fee row for modifier {modifier}.")
        )
    return fee


def _family(
    group: list[_Unit], base: str, database: Path | sqlite3.Connection, release: str
) -> None:
    if len(group) == 1:
        return
    base_work = _work(lookup(database, release, base))
    if base_work is None:
        for unit in group:
            if unit.result.credited is not None:
                unit.result.manual(f"Base {base} has no work RVU for this release.")
        return
    highest = max(group, key=lambda item: item.credit)
    for unit in group:
        if unit is highest:
            continue
        unit.credit = max(ZERO, unit.credit - base_work)
        unit.explain(
            "family_above_base",
            f"receives only the amount above base {base} ({base_work} wRVUs) under the family rule, with a minimum of zero.",
        )


def _rank(groups: list[list[_Unit]]) -> None:
    # Stable ordering lets the first input group win a tie.
    groups.sort(key=lambda group: sum((u.credit for u in group), ZERO), reverse=True)
    for rank, group in enumerate(groups):
        for unit in group:
            if rank:
                unit.credit *= HALF
                unit.explain(
                    "standard_half", "receives 50 percent under the standard rule."
                )
            unit.result.credited += unit.credit


def _total(values) -> Decimal | None:
    total = ZERO
    for amount in values:
        if amount is None:
            return None
        total += amount
    return total


def value(
    lines: Sequence[Line],
    release: str,
    mode: str,
    *,
    database: Path | sqlite3.Connection | None = PROJECT_ROOT / DATABASE_PATH,
    agreed_values: dict[int, Decimal] | None = None,
    both: bool = False,
) -> CaseValue:
    """Apply family adjustments before ranking groups, then recombine each line."""
    if mode not in MODES:
        raise ValueError("Credit mode must be full or modifier_adjusted.")

    results = []
    groups: list[list[_Unit]] = []
    families: dict[str, list[_Unit]] = {}
    for index, line in enumerate(lines):
        result = LineValue(line, release, None, None)
        results.append(result)
        hospital = hospital_modifiers(line.modifiers)
        agreed = agreed_values.get(index) if agreed_values else None
        if agreed is not None and not hospital:
            result.full = result.credited = agreed * line.units
            result.reasons.append(Reason("agreed_value", "agreed value"))
            continue
        fee = _full_fee(result, database)
        if mode == "full" and not both:
            continue
        if hospital:
            # The hospital supplies the final adjusted unit credit. It never
            # replaces the full fee or participates in another reduction.
            result.adjusted = agreed * line.units if agreed is not None else None
            if mode == "modifier_adjusted":
                result.reasons.clear()
                if agreed is None:
                    result.manual(HOSPITAL_PROMPT)
                else:
                    result.credited = result.adjusted
                    result.reasons.append(
                        Reason("hospital_value", "Used the hospital's work value.")
                    )
            continue
        if fee is None:
            continue
        if fee.mult_proc not in ("2", "3"):
            result.reasons.append(
                Reason("exempt", "This line is exempt from group ranking.")
            )
            continue
        if fee.mult_proc == "3" and not fee.endo_base:
            result.manual("The family indicator has no base code.")
            continue

        result.credited = ZERO
        for number in range(1, line.units + 1):
            unit = _Unit(result, number, fee.work_rvu)
            if fee.mult_proc == "2":
                groups.append([unit])
            else:
                if fee.endo_base not in families:
                    families[fee.endo_base] = []
                    groups.append(families[fee.endo_base])
                families[fee.endo_base].append(unit)

    for base, family in families.items():
        _family(family, base, database, release)
    _rank([group for group in groups if group[0].result.credited is not None])

    # A saved case keeps the unrounded amount for both modes. Keep only
    # the selected mode's reasons and warnings in the coding result.
    for result in results:
        if mode == "modifier_adjusted" or (
            both and not hospital_modifiers(result.line.modifiers)
        ):
            result.adjusted = result.credited
        if mode == "full" and both and result.full is not None:
            result.credited = result.full
            result.reasons = [
                r
                for r in result.reasons
                if r.code in {"pricing_modifier", "agreed_value"}
            ]

    # Add the exact unit credits before rounding each displayed line.
    full_total = _total(result.full for result in results)
    credited_unrounded = _total(result.credited for result in results)
    for result in results:
        if result.credited is not None:
            result.credited = result.credited.quantize(
                HUNDREDTH, rounding=ROUND_HALF_UP
            )
    return CaseValue(release, mode, results, full_total, credited_unrounded)
