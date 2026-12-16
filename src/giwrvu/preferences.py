"""Local choices are specific to this log, including a separate demo log."""

import sqlite3
from contextlib import closing
from datetime import UTC, datetime

from giwrvu.catalog import Action

REVIEWABLE = {"lead", "unsourced", "disputed"}


def row_key(row: Action):
    # Include the actual mapping so a changed catalog code requires a fresh look.
    return (row.action_id, row.variant_attr, row.variant_value, row.code, row.modifier)


def reviewed_rows(db):
    if not db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='reviewed_rows'"
    ).fetchone():
        return set()
    return {
        tuple(row)
        for row in db.execute(
            "SELECT action_id,attr,value,code,modifier FROM reviewed_rows"
        )
    }


def saved_reviews(database):
    if not database or not database.is_file():
        return set()
    with closing(sqlite3.connect(database)) as db:
        return reviewed_rows(db)


def remember(db, row):
    db.execute(
        """INSERT INTO reviewed_rows(action_id, attr, value, code, modifier, label, reviewed_on)
                  VALUES(?,?,?,?,?,?,?) ON CONFLICT DO NOTHING""",
        (*row_key(row), row.label, datetime.now(UTC).astimezone().date().isoformat()),
    )
