"""Review priorities for saved cases and the aggregate old-log check."""

import json
import sqlite3
from dataclasses import dataclass

from giwrvu.engine.check import Line
from giwrvu.engine.choices import required_inputs
from giwrvu.engine.value import value
from giwrvu.refdata.fee_schedule import MODIFIERS, lookup

HEADERS = {"check:ncci_unavailable", "check:fees_unavailable"}
ALWAYS_ASK = {
    "check:assumed_same_duct",
    "check:assumed_same_site",
    "check:assumed_same_lesion",
    "check:debris_found",
    "check:default_held",
    "check:attempted",
    "check:negated_or_attempted",
    "check:possible_exchange",
    "check:reader_audit",
}


def blockers(flags):
    return {key for key in flags if key.startswith("needs:") or key in ALWAYS_ASK}


@dataclass(frozen=True)
class Assessment:
    flags: set
    questions: set
    counts: set
    screening: str = ""
    removal: str = ""
    payer: str = ""

    @property
    def group(self):
        return "needs" if self.questions else "check" if self.flags else "clear"


def _compare(db, release, line, options=()):
    """Compare actual work values including the pricing modifier, never assumed zeroes."""
    if db is None:
        return "unknown"
    pricing = set(json.loads(line["modifiers"])).intersection(MODIFIERS[1:])
    if len(pricing) > 1:
        return "unknown"
    mod = next(iter(pricing), "")
    rows = {(line["code"], mod), *((r.code, r.modifier or mod) for r in options)}
    amounts = set()
    for code, modifier in rows:
        fee = lookup(db, release, code, modifier)
        if not fee or not fee.has_value or fee.work_rvu is None:
            return "unknown"
        amounts.add(fee.work_rvu)
    return "equal" if len(amounts) == 1 else "different"


def _screening(db, release, active, catalog):
    colon = [
        line
        for line in active
        if any(
            r.family == "colon" and not r.unlisted
            for r in catalog.actions.get(line["action_id"], ())
        )
    ]
    if not colon or db is None:
        return "unknown"
    # Decisions.exam only adds non-pricing modifiers to therapeutic lines.
    therapy = [
        line
        for line in colon
        if line["action_id"] not in {"colon_diagnostic", "colon_screening_medicare"}
    ]
    if therapy:
        return (
            "equal"
            if all(_compare(db, release, line) == "equal" for line in therapy)
            else "unknown"
        )
    risks = catalog.actions.get("colon_screening_medicare", ())
    return _compare(db, release, colon[0], risks) if risks else "unknown"


def _removal(db, release, mode, active, catalog):
    """A pair left as two codes must never pass as the cautious alternative."""
    exchanges = catalog.actions.get("ercp_stent_exchange", ())
    if not db or len(exchanges) != 1:
        return "unknown"
    exchange = exchanges[0]
    ids = [line["action_id"] for line in active]
    if ids.count("ercp_stent_removal") != 1:
        return "unknown"
    if "ercp_stent_place" in ids:
        return "two codes"
    if "ercp_stent_exchange" in ids or any(name in ids for name, _ in exchange.absorbs):
        return "other lines"
    index = ids.index("ercp_stent_removal")
    lines = [
        Line(line["code"], tuple(json.loads(line["modifiers"])), line["units"])
        for line in active
    ]
    current = value(lines, release, mode, database=db).credited_unrounded
    lines[index] = Line(exchange.code, lines[index].modifiers, lines[index].units)
    alternative = value(lines, release, mode, database=db).credited_unrounded
    if current is None or alternative is None:
        return "unknown"
    return "lower" if current < alternative else "same or higher"


def assess(row, lines, catalog, db, *, assume_one=False, extra=()):
    flags = set(json.loads(row["reasons"])).union(extra)
    for line in lines:
        flags.update(json.loads(line["reasons"]))
    for span in json.loads(row["spans"]):
        flags.update(span["reasons"])
    flags -= HEADERS
    questions = blockers(flags)
    required = required_inputs(row, lines)
    counts = required - {"screening"}
    if counts and not assume_one:
        questions.add("check:count_and_duct")
    active = [line for line in lines if not line["dropped"]]
    release = row["release"]
    screening = removal = payer = ""
    if (
        db is not None
        and isinstance(db, sqlite3.Connection)
        and not db.execute(
            "SELECT 1 FROM sqlite_schema WHERE name='fee_schedule'"
        ).fetchone()
    ):
        db = None
    if "screening" in required:
        flags.add("screening")
        screening = _screening(db, release, active, catalog)
        if screening != "equal":
            questions.add("screening")
    if "check:payer" in flags:
        outcomes = set()
        for line in active:
            if "check:payer" in json.loads(line["reasons"]):
                options = catalog.actions.get(line["action_id"], ())
                outcomes.add(
                    _compare(db, release, line, options)
                    if len(options) > 1
                    else "unknown"
                )
        payer = (
            "different"
            if "different" in outcomes
            else "equal"
            if outcomes == {"equal"}
            else "unknown"
        )
        if payer != "equal":
            questions.add("check:payer")
    if "check:removal_plus_placement" in flags:
        removal = _removal(db, release, row["credit_mode"], active, catalog)
        if removal != "lower":
            questions.add("check:removal_plus_placement")
    return Assessment(flags, questions, counts, screening, removal, payer)
