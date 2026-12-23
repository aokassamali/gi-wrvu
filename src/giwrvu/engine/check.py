"""Check one case against the practitioner edits for its date of service."""

import sqlite3
from collections import Counter
from collections.abc import Sequence
from contextlib import closing, nullcontext
from dataclasses import dataclass
from datetime import date
from itertools import combinations
from pathlib import Path

from giwrvu.refdata.fee_schedule import DATABASE_PATH
from giwrvu.refdata.ncci import CODE, LoadedEdits
from giwrvu.settings import PROJECT_ROOT

PAIR_MODIFIERS = {"59", "XE", "XS", "XP", "XU"}
PAIR_QUERY = """
    SELECT modifier_indicator FROM ptp_edits
    WHERE quarter = ? AND col1 = ? AND col2 = ?
      AND effective <= ? AND (deleted IS NULL OR deleted > ?)
      AND modifier_indicator IN (0, 1)
    ORDER BY effective DESC LIMIT 1
"""


class MissingData(Exception):
    """An incomplete local release cannot establish that an edit is absent."""


@dataclass(frozen=True)
class Line:
    code: str
    modifiers: tuple[str, ...] = ()
    units: int = 1

    def __post_init__(self):
        if (
            not CODE.fullmatch(self.code)
            or type(self.units) is not int
            or self.units < 1
        ):
            raise ValueError(
                "Each line needs a five-character code and positive whole units."
            )


@dataclass(frozen=True)
class Finding:
    quarter: str
    reason: str
    message: str
    codes: tuple[str, ...]
    modifier_present: bool | None = None
    line_number: int | None = None


def _pair(db, quarter, day, left, right):
    # Probe the composite key in both directions, preserving the CMS column order.
    for first, second in ((left, right), (right, left)):
        row = db.execute(
            PAIR_QUERY, (quarter, first.code, second.code, day, day)
        ).fetchone()
        if row is None:
            continue
        codes = (first.code, second.code)
        pair = f"{first.code} (column one) and {second.code} (column two)"
        if row[0] == 0:
            return Finding(
                quarter,
                "never_together",
                f'The edit for {pair} says "never together".',
                codes,
            )
        present = not PAIR_MODIFIERS.isdisjoint(second.modifiers)
        status = "present" if present else "missing"
        return Finding(
            quarter,
            "allowed_with_modifier",
            f'The edit for {pair} says "allowed with modifier" when justified. '
            f"Modifier {status} on {second.code}.",
            codes,
            modifier_present=present,
        )
    return Finding(
        quarter,
        "no_edit",
        f"There is no edit for {left.code} and {right.code}.",
        (left.code, right.code),
    )


def check(
    lines: Sequence[Line],
    service_date: date,
    *,
    database: Path | sqlite3.Connection = PROJECT_ROOT / DATABASE_PATH,
    aggregate_units: bool = False,
    coverage_edits: LoadedEdits | None = None,
) -> list[Finding]:
    """Return pair findings then unit warnings. Only coverage can use a partial set,
    after reporting the missing tables at the top of the report.
    """
    quarter = f"{service_date.year}Q{(service_date.month - 1) // 3 + 1}"
    day = service_date.isoformat()
    pairs = coverage_edits is None or coverage_edits.pairs
    limits = coverage_edits is None or coverage_edits.limits
    try:
        if isinstance(database, Path):
            uri = database.resolve().as_uri() + "?mode=ro"
            connection = closing(sqlite3.connect(uri, uri=True))
        else:
            connection = nullcontext(database)
        with connection as db:
            if isinstance(database, Path):
                db.execute("BEGIN")
            if (
                pairs
                and len(lines) > 1
                and not db.execute(
                    "SELECT 1 FROM ptp_edits WHERE quarter = ? LIMIT 1", (quarter,)
                ).fetchone()
            ):
                raise MissingData(f"Practitioner PTP edits are missing for {quarter}.")
            if (
                limits
                and not db.execute(
                    "SELECT 1 FROM unit_limits WHERE quarter = ? LIMIT 1", (quarter,)
                ).fetchone()
            ):
                raise MissingData(
                    f"Practitioner unit limits are missing for {quarter}."
                )
            findings = [
                _pair(db, quarter, day, a, b)
                for a, b in combinations(lines, 2)
                if pairs
            ]
            if not limits:
                return findings
            # M4 splits some services into one line per unit. Check the daily
            # total across those lines while retaining each original line number.
            totals = Counter()
            if aggregate_units:
                for line in lines:
                    totals[line.code] += line.units
            for number, line in enumerate(lines, 1):
                row = db.execute(
                    "SELECT max_units FROM unit_limits WHERE quarter = ? AND code = ?",
                    (quarter, line.code),
                ).fetchone()
                units = totals.get(line.code, line.units)
                if row and units > row[0]:
                    subject = (
                        f"The case has {units} units of {line.code}"
                        if aggregate_units
                        else f"Line {number} has {units} units of {line.code}"
                    )
                    findings.append(
                        Finding(
                            quarter,
                            "unit_limit_exceeded",
                            f"{subject}, above the published limit of {row[0]}.",
                            (line.code,),
                            line_number=number,
                        )
                    )
            return findings
    except sqlite3.OperationalError as exc:
        raise MissingData(f"Cannot read the NCCI tables for {quarter}.") from exc
