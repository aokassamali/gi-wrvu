"""Local unlisted agreements. Matching a code alone is never sufficient."""

import json
import re
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from giwrvu.privacy import identifiers


@dataclass(frozen=True, repr=False)
class Agreement:
    work_rvu: Decimal
    source: str
    agreed_on: str


def key(row):
    return row.action_id, row.variant_attr, row.variant_value, row.code


def options(catalog):
    return [row for rows in catalog.actions.values() for row in rows if row.unlisted]


def line_key(catalog, line, details):
    """Recover the selected catalog option, even when several share a code."""
    rows = [
        r
        for r in catalog.actions.get(line["action_id"], ())
        if r.unlisted and r.code == line["code"]
    ]
    if not rows:
        return None
    ref = (line["review_key"] or "").partition("/")[0]
    attrs = next(
        (a["attrs"] for a in json.loads(details) if a.get("source") == ref), {}
    )
    return next(
        (
            key(r)
            for r in rows
            if not r.variant_attr or attrs.get(r.variant_attr) == r.variant_value
        ),
        None,
    )


def enabled(db):
    return bool(
        db.execute(
            "SELECT 1 FROM app_settings WHERE name='count_agreed_values' AND value='on'"
        ).fetchone()
    )


def read_agreements(db, *, include_estimates=False):
    if not db.execute(
        "SELECT 1 FROM sqlite_schema WHERE name='agreed_values'"
    ).fetchone():
        return {}
    if not include_estimates and not enabled(db):
        return {}
    return {
        (action, attr, option, code): Agreement(Decimal(amount), source, day)
        for action, attr, option, code, amount, source, day in db.execute(
            "SELECT action_id,variant_attr,variant_value,code,work_rvu,source,agreed_on FROM agreed_values"
        )
    }


def saved_agreements(database):
    if not database or not database.is_file():
        return {}
    with closing(
        sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)
    ) as db:
        return read_agreements(db)


def save_agreement(db, catalog, fields):
    operation = fields.get("operation")
    if operation == "toggle":
        db.execute(
            "INSERT OR REPLACE INTO app_settings(name,value) VALUES ('count_agreed_values',?)",
            ("on" if fields.get("enabled") == "on" else "off",),
        )
        return
    target = tuple(
        fields.get(name, "")
        for name in ("action_id", "variant_attr", "variant_value", "code")
    )
    if target not in {key(row) for row in options(catalog)}:
        raise ValueError("Select an unlisted option from the current catalog.")
    if operation == "delete":
        db.execute(
            "DELETE FROM agreed_values WHERE action_id=? AND variant_attr=? AND variant_value=? AND code=?",
            target,
        )
        return
    amount = fields.get("work_rvu", "").strip()
    if operation != "save" or not re.fullmatch(
        r"(?:[0-9]{1,7}(?:\.[0-9]{1,8})?|\.[0-9]{1,8})", amount
    ):
        raise ValueError("Enter a nonnegative work value.")
    source = fields.get("source", "").strip()
    if not source or len(source) > 160 or identifiers(source):
        raise ValueError("Enter a short source note without identifiers or full dates.")
    try:
        day = date.fromisoformat(fields.get("agreed_on", "")).isoformat()
    except ValueError:
        raise ValueError("Enter the date of the agreement.") from None
    db.execute(
        """INSERT OR REPLACE INTO agreed_values
           (action_id,variant_attr,variant_value,code,work_rvu,source,agreed_on)
           VALUES(?,?,?,?,?,?,?)""",
        (*target, str(Decimal(amount)), source, day),
    )
