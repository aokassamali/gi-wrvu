"""Use confirmed snapshots. Only price a whole case when a calculation is needed."""

import json
from dataclasses import dataclass
from decimal import Decimal

from giwrvu.engine.check import Line
from giwrvu.engine.value import hospital_modifiers, value
from giwrvu.refdata.fee_schedule import release_loaded


@dataclass(frozen=True)
class Price:
    full: Decimal | None
    adjusted: Decimal | None

    def credit(self, mode):
        return self.full if mode == "full" else self.adjusted


def codes(active):
    return [
        Line(row["code"], tuple(json.loads(row["modifiers"])), row["units"])
        for row in active
    ]


def reprice(db, active, release, mode="full"):
    agreed = {
        i: Decimal(row["agreed_wrvu"])
        for i, row in enumerate(active)
        if row["agreed_wrvu"] is not None
    }
    return value(
        codes(active), release, mode, database=db, agreed_values=agreed, both=True
    )


def line_credits(db, active, *, draft_release=None, case_reasons=()):
    """Missing legacy modes need all siblings, even when credited in different months."""
    calculated = {}
    prices = []
    for i, row in enumerate(active):
        release = draft_release or row["release"]
        full, adjusted = row["wrvu_full"], row["wrvu_adjusted"]
        hospital = hospital_modifiers(json.loads(row["modifiers"]))
        agreed = row["agreed_wrvu"]
        if release != row["release"] and (hospital or agreed is None):
            full = adjusted = None
        # Earlier versions could store an automatic adjustment here. Only
        # the hospital's answer on this line establishes adjusted credit.
        if hospital:
            adjusted = Decimal(agreed) * row["units"] if agreed is not None else None
        # An explicit missing fee or an unvalued comparison is a saved decision.
        missing = (
            full is None
            and adjusted is None
            and (
                "check:fees_unavailable" in case_reasons
                or any(
                    key in row["reasons"]
                    for key in ("comparison_answered", "needs:manual_value")
                )
            )
        )
        if (full is None or (adjusted is None and not hospital)) and (
            draft_release or not missing
        ):
            if release not in calculated:
                calculated[release] = (
                    reprice(db, active, release).lines
                    if release_loaded(db, release)
                    else None
                )
            if lines := calculated[release]:
                if full is None:
                    full = lines[i].full
                if adjusted is None and not hospital:
                    adjusted = lines[i].adjusted
        prices.append(
            Price(
                Decimal(full) if full is not None else None,
                Decimal(adjusted) if adjusted is not None else None,
            )
        )
    return prices
