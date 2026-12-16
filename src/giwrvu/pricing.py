"""Read both credits, valuing legacy or different-release rows without recoding."""

import json
from dataclasses import dataclass
from decimal import Decimal

from giwrvu.engine.check import Line
from giwrvu.engine.value import value


@dataclass(frozen=True)
class Price:
    full: Decimal | None
    adjusted: Decimal | None

    def credit(self, mode):
        return self.full if mode == "full" else self.adjusted


def line_credits(db, active, release, available):
    if available and any(
        row["release"] != release or row["wrvu_adjusted"] is None for row in active
    ):
        # Reprice the entire case together, including every active family member.
        codes = [
            Line(row["code"], tuple(json.loads(row["modifiers"])), row["units"])
            for row in active
        ]
        # The per-unit amount is part of the line snapshot, even if the
        # hospital agreement or the active fee release has since changed.
        agreed = {
            i: Decimal(row["agreed_wrvu"])
            for i, row in enumerate(active)
            if row["agreed_wrvu"] is not None
        }
        result = value(
            codes, release, "modifier_adjusted", database=db, agreed_values=agreed
        )
        return [Price(item.full, item.adjusted) for item in result.lines]
    return [
        Price(
            Decimal(row["wrvu_full"]) if row["wrvu_full"] is not None else None,
            Decimal(row["wrvu_adjusted"]) if row["wrvu_adjusted"] is not None else None,
        )
        if row["release"] == release or row["agreed_wrvu"] is not None
        else Price(None, None)
        for row in active
    ]
