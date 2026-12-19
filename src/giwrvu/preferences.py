"""Local choices are specific to this log, including a separate demo log."""

import sqlite3
from contextlib import closing
from dataclasses import replace
from datetime import UTC, datetime

from giwrvu.catalog import Action
from giwrvu.settings import SEPARATE_MODIFIERS

REVIEWABLE = {"lead", "unsourced", "disputed"}


def sp_key(name):
    return (name, "sp", "done", "", "")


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
    remember_entry(db, row_key(row), row.label)


def remember_entry(db, key, label):
    db.execute(
        """INSERT INTO reviewed_rows(action_id, attr, value, code, modifier, label, reviewed_on)
                  VALUES(?,?,?,?,?,?,?) ON CONFLICT DO NOTHING""",
        (*key, label, datetime.now(UTC).astimezone().date().isoformat()),
    )


def comparison_answers(db):
    if not db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='comparison_answers'"
    ).fetchone():
        return {}
    return {
        (action, site): comparator
        for action, site, comparator in db.execute(
            "SELECT action_id,site,comparator FROM comparison_answers"
        )
    }


def saved_comparisons(database):
    if not database or not database.is_file():
        return {}
    with closing(
        sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)
    ) as db:
        return comparison_answers(db)


def remember_comparison(db, action_id, site, label, comparator):
    db.execute(
        """INSERT INTO comparison_answers(action_id, site, label, comparator, reviewed_on)
           VALUES(?,?,?,?,?)
           ON CONFLICT(action_id,site) DO UPDATE SET
           label=excluded.label, comparator=excluded.comparator, reviewed_on=excluded.reviewed_on""",
        (
            action_id,
            site,
            label,
            comparator,
            datetime.now(UTC).astimezone().date().isoformat(),
        ),
    )


def extent_options(catalog):
    return {
        row.variant_value: row.variant_value.replace("_", " ").capitalize()
        for rows in catalog.actions.values()
        for row in rows
        if row.family == "eus" and row.variant_attr == "extent" and row.variant_value
    }


def save_coding_defaults(db, catalog, values):
    choices = {
        "modifier_51": ("off", "on"),
        "separate_service_modifier": SEPARATE_MODIFIERS,
        "default_eus_extent": extent_options(catalog),
        "ercp_image_interpretation_default": ("off", "on"),
    }
    for key in ("ercp_sweep_default", "ercp_sphincterotomy_default"):
        if key in values:
            choices[key] = ("off", "on")
    if any(values.get(k) not in options for k, options in choices.items()):
        raise ValueError("Choose one of the listed options for each coding default.")
    if "assume_one" in values:
        if values["assume_one"] not in {"on", "off"}:
            raise ValueError("Choose whether to assume one.")
        db.execute(
            "INSERT OR REPLACE INTO app_settings VALUES ('review.assume_one', ?)",
            (values["assume_one"],),
        )
    db.executemany(
        "INSERT OR REPLACE INTO app_settings(name,value) VALUES (?,?)",
        [(f"coding.{key}", values[key]) for key in choices],
    )


def assume_one(db):
    return bool(
        db.execute(
            "SELECT 1 FROM app_settings WHERE name='review.assume_one' AND value='on'"
        ).fetchone()
    )


def coding_defaults(db, settings):
    if not db.execute(
        "SELECT 1 FROM sqlite_schema WHERE name='app_settings'"
    ).fetchone():
        return settings
    saved = {
        name.removeprefix("coding."): v
        for name, v in db.execute(
            "SELECT name,value FROM app_settings WHERE name LIKE 'coding.%'"
        )
    }
    for key in (
        "ercp_image_interpretation_default",
        "ercp_sweep_default",
        "ercp_sphincterotomy_default",
    ):
        if key in saved:
            saved[key] = saved[key] == "on"
    return replace(
        settings, **saved, saved_defaults=settings.saved_defaults | frozenset(saved)
    )


def saved_coding_defaults(database, settings):
    if not database or not database.is_file():
        return settings
    with closing(
        sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)
    ) as db:
        return coding_defaults(db, settings)
