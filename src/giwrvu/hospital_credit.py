"""Keep a line's adjusted unit credit independent of the rules for future cases."""

import json
import re
from decimal import Decimal

from giwrvu.engine.choices import ReviewError
from giwrvu.engine.value import hospital_modifiers


def rules(db):
    return {
        (code, modifier): amount
        for code, modifier, amount in db.execute(
            "SELECT code,modifier,work_rvu FROM hospital_values"
        )
    }


def pricing_inputs(lines, release):
    """Keep prior confirmations intact while ignoring old automatic adjustments."""
    result = []
    for line in lines:
        if line["modifiers"] != "[]" and hospital_modifiers(
            json.loads(line["modifiers"])
        ):
            if line["agreed_wrvu"] is None:
                line = dict(line, wrvu_adjusted=None)
            elif line["release"] != release:
                # The entered adjustment carries over. A full fee still
                # requires a row in the requested release.
                line = dict(line, wrvu_full=None)
        result.append(line)
    return result


def _key(review_key, code, modifiers):
    return "/".join((review_key, code, *modifiers))


def unit_value(line, state, saved, mode):
    modifiers = hospital_modifiers(line.modifiers)
    if not modifiers:
        return None
    key = _key(line.review_key, line.code, modifiers)
    amount = state.get("hospital_values", {}).get(key)
    if amount is None and len(modifiers) == 1 and mode == "modifier_adjusted":
        amount = saved.get((line.code, modifiers[0]))
        if amount is not None:
            state.setdefault("hospital_values", {})[key] = amount
    return Decimal(amount) if amount is not None else None


def record(db, state, lines, fields, mode):
    line = next(
        (
            r
            for r in lines
            if not r["dropped"] and str(r["line_id"]) == str(fields.get("line_id"))
        ),
        None,
    )
    modifiers = hospital_modifiers(json.loads(line["modifiers"])) if line else ()
    if mode != "modifier_adjusted" or not modifiers:
        raise ReviewError("Check the current code, modifiers and credit mode.")
    amount = fields.get("work_rvu", "").strip()
    if not re.fullmatch(r"(?:[0-9]{1,7}(?:\.[0-9]{1,8})?|\.[0-9]{1,8})", amount):
        raise ReviewError("Enter a nonnegative work value in wRVUs per unit.")
    amount = str(Decimal(amount))
    if fields.get("remember") == "on":
        if len(modifiers) != 1:
            raise ReviewError("Enter a value just for this combination.")
        db.execute(
            "INSERT OR REPLACE INTO hospital_values(code,modifier,work_rvu) VALUES(?,?,?)",
            (line["code"], modifiers[0], amount),
        )
    key = _key(line["review_key"], line["code"], modifiers)
    state.setdefault("hospital_values", {})[key] = amount
