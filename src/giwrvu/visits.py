"""Persist evaluated visits in the local log, independently of case confirmation."""

import json
from datetime import UTC, date, datetime
from decimal import Decimal

from giwrvu.engine.visits import (
    VisitInput,
    VisitPrice,
    VisitResult,
    allows_ongoing,
    visit_price,
)
from giwrvu.preferences import remember_entry
from giwrvu.privacy import identifiers

PRECISION = {"day": 10, "month": 7, "year": 4}


def visit_date(value, precision):
    size = PRECISION[precision]
    if len(value) not in {size, 10}:
        raise ValueError("Choose a valid visit date.")
    try:
        suffix = {4: "-01-01", 7: "-01", 10: ""}[len(value)]
        day = date.fromisoformat(value + suffix)
    except ValueError as error:
        raise ValueError("Choose a valid visit date.") from error
    if day.isoformat()[: len(value)] != value:
        raise ValueError("Choose a valid visit date.")
    return value[:size]


def get_visit(db, visit_id):
    row = db.execute("SELECT * FROM visits WHERE visit_id=?", (visit_id,)).fetchone()
    if row is None:
        raise ValueError("Visit not found.")
    return row


def remember_visit(db, visit_id, catalog):
    row = get_visit(db, visit_id)
    for item in catalog.get((row["setting"], row["kind"]), ()):
        if item.status == "unsourced" and row["review_key"] == json.dumps(
            item.review_key
        ):
            remember_entry(db, item.review_key, item.label)
            return
    raise ValueError("Review the current catalog entry before saving this choice.")


def _snapshot(row):
    record = dict(row)
    record.pop("note")
    return json.dumps(record)


def _text(value):
    return None if value is None else str(value)


def save_visit(
    db,
    entry: VisitInput,
    result: VisitResult,
    site_id,
    precision,
    *,
    note="",
    accepted=(),
    visit_id=None,
    revision=None,
):
    """Write the server's selection. No client-supplied codes or amounts are used."""
    row, price = result.row, result.price
    if not row or not price:
        raise ValueError("Choose a visit level before saving.")
    if not db.execute("SELECT 1 FROM sites WHERE site_id=?", (site_id,)).fetchone():
        raise ValueError("Choose a site.")
    if any(warning.token not in accepted for warning in identifiers(note)):
        raise ValueError("Check your note for identifiers.")
    now = datetime.now(UTC).isoformat()
    fields = {
        "service_date": visit_date(entry.service_date, precision),
        "site_id": site_id,
        "setting": row.setting,
        "kind": row.kind,
        "basis": entry.basis,
        "minutes": entry.minutes if entry.basis == "time" else None,
        "mdm": row.mdm if entry.basis == "complexity" else None,
        "level": row.level,
        "code": row.code,
        "modifiers": json.dumps(result.modifiers),
        "payer": entry.payer,
        "ongoing": entry.ongoing and allows_ongoing(row.setting, entry.service_date),
        "same_day": entry.same_day,
        "consult_setting": entry.setting
        if entry.kind == "consult" and row.kind != "consult"
        else None,
        "release": price.release,
        "wrvu_plain": _text(price.plain),
        "wrvu_uplift": _text(price.uplift),
        "wrvu_full": _text(price.full),
        "wrvu_credited": _text(price.credited),
        "price_source": price.source,
        "review_key": json.dumps(row.review_key) if row.status == "unsourced" else None,
        "note": note,
        "edited_at": now,
    }
    if visit_id is None:
        fields["created_at"] = now
        names = ", ".join(fields)
        parameters = ", ".join(":" + key for key in fields)
        return db.execute(
            f"INSERT INTO visits ({names}) VALUES ({parameters})", fields
        ).lastrowid

    before = get_visit(db, visit_id)
    changes = ", ".join(f"{key}=:{key}" for key in fields)
    updated = db.execute(
        f"""UPDATE visits SET {changes},revision=revision+1
                       WHERE visit_id=:visit_id AND revision=:revision""",
        dict(fields, visit_id=visit_id, revision=revision),
    )
    if not updated.rowcount:
        raise ValueError("Visit changed. Reload it before editing.")
    db.execute(
        "INSERT INTO corrections(visit_id,before,after) VALUES (?,?,?)",
        (visit_id, _snapshot(before), _snapshot(get_visit(db, visit_id))),
    )
    return visit_id


def current_price(db, row, contract):
    """Keep the saved modifier. Apply the selected release and current uplift policy."""
    release = contract.fee_schedule_release
    if row["release"] != release or row["wrvu_full"] is None:
        modifier = next(iter(json.loads(row["modifiers"])), "")
        return visit_price(db, release, row["code"], modifier, contract.credit_uplift)

    def amount(key):
        return Decimal(row[key]) if row[key] is not None else None

    plain, full = amount("wrvu_plain"), amount("wrvu_full")
    return VisitPrice(
        release,
        plain,
        amount("wrvu_uplift"),
        full,
        full if contract.credit_uplift else plain,
        row["price_source"],
    )
