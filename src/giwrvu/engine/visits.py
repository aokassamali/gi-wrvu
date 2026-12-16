"""Select a catalog visit and calculate its work without mutating the log."""

import csv
import re
import sqlite3
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path

from giwrvu.contract import Contract
from giwrvu.engine.models import Reason, flag_keys
from giwrvu.engine.pay import rounded
from giwrvu.engine.resolve import flag_message
from giwrvu.engine.value import ZERO
from giwrvu.preferences import reviewed_rows
from giwrvu.refdata.fee_schedule import lookup

ONGOING_CARE_START = "2027-01-01"
FACTORS = {"B1": Decimal("1.16"), "B2": Decimal("1.32")}
KINDS = {
    "office": ("new", "established", "consult"),
    "hospital": ("initial", "subsequent", "consult"),
}


@dataclass(frozen=True)
class VisitLevel:
    setting: str
    kind: str
    level: str
    mdm: str
    min_minutes: int
    max_minutes: int | None
    code: str
    status: str
    source: str
    notes: str

    @property
    def review_key(self):
        # A change to either threshold or the complexity description needs a fresh look.
        key = f"visit:{self.setting}:{self.kind}:{self.level}"
        bounds = f"{self.mdm}|{self.min_minutes}|{self.max_minutes}"
        return key, "", bounds, self.code, ""

    @property
    def label(self):
        return f"{self.setting.title()} · {self.kind.title()} · {self.mdm}"


type VisitCatalog = dict[tuple[str, str], list[VisitLevel]]


def load_visits(path: Path) -> VisitCatalog:
    catalog: VisitCatalog = {}
    with path.open(encoding="utf-8-sig", newline="") as source:
        reader = csv.DictReader(source, strict=True)
        if reader.fieldnames != list(VisitLevel.__annotations__):
            raise ValueError("Unexpected visits.csv header.")
        for raw in reader:
            fields = {k: v.strip() for k, v in raw.items() if isinstance(v, str)}
            try:
                fields["min_minutes"] = int(fields["min_minutes"])
                fields["max_minutes"] = (
                    int(fields["max_minutes"]) if fields["max_minutes"] else None
                )
                row = VisitLevel(**fields)
            except (ValueError, TypeError, KeyError) as error:
                raise ValueError(
                    f"Invalid visits.csv row {reader.line_num}."
                ) from error
            group = catalog.setdefault((row.setting, row.kind), [])
            if (
                row.kind not in KINDS.get(row.setting, ())
                or not row.mdm
                or not row.level
                or not re.fullmatch("[A-Z0-9]{5}", row.code)
                or row.status not in {"sheet", "unsourced"}
                or row.min_minutes < 0
                or (row.max_minutes is not None and row.max_minutes < row.min_minutes)
                or any(
                    r.mdm == row.mdm or r.min_minutes == row.min_minutes for r in group
                )
            ):
                raise ValueError(
                    f"Invalid or ambiguous visits.csv row {reader.line_num}."
                )
            group.append(row)
    for group in catalog.values():
        group.sort(key=lambda row: row.min_minutes)
    return catalog


@dataclass(frozen=True)
class VisitInput:
    service_date: str
    setting: str
    kind: str
    basis: str
    payer: str
    minutes: int | None = None
    mdm: str = ""
    ongoing: bool = False
    same_day: bool = False
    report_as: str = ""


@dataclass(frozen=True)
class VisitPrice:
    release: str
    plain: Decimal | None
    uplift: Decimal | None
    full: Decimal | None
    credited: Decimal | None
    source: str


def visit_price(database, release, code, modifier, credit_uplift) -> VisitPrice:
    if (
        isinstance(database, sqlite3.Connection)
        and not database.execute(
            "SELECT 1 FROM sqlite_schema WHERE name='fee_schedule'"
        ).fetchone()
    ):
        return VisitPrice(release, None, None, None, None, "unavailable")
    base = lookup(database, release, code)
    plain = base.work_rvu if base and base.has_value else None
    if modifier not in FACTORS:
        return VisitPrice(release, plain, ZERO, plain, plain, "plain")
    fee = lookup(database, release, code, modifier)
    if fee is not None:
        full = fee.work_rvu if fee.has_value else None
        source = "fee_row"
    else:
        full = rounded(plain * FACTORS[modifier]) if plain is not None else None
        source = "multiplier"
    uplift = full - plain if full is not None and plain is not None else None
    return VisitPrice(
        release, plain, uplift, full, full if credit_uplift else plain, source
    )


@dataclass
class VisitResult:
    row: VisitLevel | None = None
    price: VisitPrice | None = None
    modifiers: tuple[str, ...] = ()
    reasons: list[Reason] = field(default_factory=list)

    @property
    def can_save(self):
        return self.row is not None

    @property
    def flags(self):
        return flag_keys(self.reasons)


def replacement_choices(catalog):
    return {kind: setting for setting, kind in catalog if kind != "consult"}


def reporting_group(catalog, entry):
    if entry.kind == "consult" and entry.payer == "medicare":
        return replacement_choices(catalog).get(entry.report_as), entry.report_as
    return entry.setting, entry.kind


def allows_ongoing(setting, service_date):
    return (
        setting == "office" and service_date >= ONGOING_CARE_START[: len(service_date)]
    )


def _select(rows, entry):
    if entry.basis == "time" and entry.minutes is not None and entry.minutes >= 0:
        return next((r for r in reversed(rows) if r.min_minutes <= entry.minutes), None)
    if entry.basis == "complexity":
        return next((r for r in rows if r.mdm == entry.mdm), None)
    return None


def evaluate(
    db, catalog: VisitCatalog, contract: Contract, entry: VisitInput
) -> VisitResult:
    result = VisitResult()
    original = catalog.get((entry.setting, entry.kind))
    if not original or entry.payer not in ("medicare", "other"):
        result.reasons.append(
            Reason("missing_kind", "Choose the setting, kind and payer.")
        )
        return result
    group = reporting_group(catalog, entry)
    if group != (entry.setting, entry.kind):
        consult = _select(original, entry) or original[0]
        result.reasons.append(Reason("consult", consult.notes))
        if not group[0]:
            return result
    rows = catalog[group]
    row = _select(rows, entry)
    if not row:
        if entry.basis == "time" and entry.minutes is not None and entry.minutes >= 0:
            result.reasons.append(
                Reason("below_minimum", f"No code below {rows[0].min_minutes} minutes.")
            )
        else:
            result.reasons.append(
                Reason("missing_level", "Enter minutes or choose a complexity level.")
            )
        return result

    result.row = row
    if (
        entry.basis == "time"
        and row == rows[-1]
        and row.max_minutes is not None
        and entry.minutes > row.max_minutes
    ):
        result.reasons.append(
            Reason(
                "above_maximum",
                "Prolonged-service codes exist and are not in the catalog.",
            )
        )
    if row.status == "unsourced" and row.review_key not in reviewed_rows(db):
        result.reasons.append(
            Reason("check:unreviewed", flag_message("check:unreviewed"))
        )
    ongoing = entry.ongoing and allows_ongoing(row.setting, entry.service_date)
    if entry.same_day:
        result.modifiers = ("25",)
        if ongoing:
            result.reasons.append(
                Reason(
                    "same_day",
                    f"{contract.visit_modifier} omitted · Same-day procedure (modifier 25)",
                )
            )
    elif ongoing:
        result.modifiers = (contract.visit_modifier,)
    result.price = visit_price(
        db,
        contract.fee_schedule_release,
        row.code,
        next(iter(result.modifiers), ""),
        contract.credit_uplift,
    )
    if result.price.credited is None:
        result.reasons.append(Reason("no_value", "No value in fee schedule."))
    return result
