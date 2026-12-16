"""Local credential records. All deadlines and requirements come from the log."""

import re
from calendar import monthrange
from datetime import date
from decimal import Decimal
from urllib.parse import urlsplit

from giwrvu.privacy import identifiers

KINDS = (
    "license",
    "registration",
    "certification",
    "membership",
    "profile attestation",
    "permit",
)
STARTERS = (
    ("State medical license", "license"),
    ("Controlled-substance registration", "registration"),
    ("Board certification", "certification"),
    ("Society membership A", "membership"),
    ("Society membership B", "membership"),
    ("Life-support certification", "certification"),
    ("Payer profile attestation", "profile attestation"),
    ("Fluoroscopy permit", "permit"),
)
ZERO = Decimal(0)


class MissingEntry(LookupError):
    """A link or form points to a record that is no longer in this log."""


def _text(fields, key, *, optional=False):
    text = fields.get(key, "").strip()
    if not text and not optional:
        raise ValueError(f"Enter a {key}.")
    if re.search(r"\d{6,}", text):
        raise ValueError(
            "Remove the long digit run. License and registration numbers are not stored here."
        )
    if identifiers(text):
        raise ValueError(
            "Remove full dates or identifying details from free text before saving."
        )
    if len(text) > (2000 if key in {"notes", "note"} else 250) or any(
        ord(c) < 32 and c not in "\r\n\t" for c in text
    ):
        raise ValueError("Use a shorter, plain text entry.")
    return text


def _link(value):
    value = value.strip()
    if not value:
        return ""
    try:
        parts = urlsplit(value)
        if (
            parts.scheme in {"https", "http"}
            and parts.hostname
            and parts.username is None
            and "\\" not in value
            and not re.search(r"[\s\x00-\x1f\x7f]", value)
        ):
            return value
    except ValueError:
        pass
    raise ValueError("Enter a full http or https renewal link without login details.")


def day(value):
    try:
        parsed = date.fromisoformat(value)
        if parsed.isoformat() == value:
            return value
    except (ValueError, TypeError):
        pass
    raise ValueError("Enter a valid calendar date.")


def period(start, end):
    if day(end) < day(start):
        raise ValueError("End date must be on or after the start date.")
    return start, end


def _decimal(text, label):
    text = text.strip()
    if (
        not re.fullmatch(r"(?:[0-9]{1,12}(?:\.[0-9]{0,8})?|\.[0-9]{1,8})", text)
        or Decimal(text) <= 0
    ):
        raise ValueError(f"Enter a positive number for {label}.")
    return str(Decimal(text))


def _checked(fields, key):
    return fields.get(key) in ("on", "yes", "1", True)


def get_credential(db, credential_id):
    row = db.execute(
        "SELECT * FROM credentials WHERE credential_id=?", (credential_id,)
    ).fetchone()
    if not row:
        raise MissingEntry("Credential not found.")
    return row


def save_credential(db, fields, credential_id=None):
    kind = fields.get("kind")
    if kind not in KINDS:
        raise ValueError("Choose a credential kind.")
    cycle = fields.get("cycle_months", "")
    window = fields.get("window_days", "")
    if not re.fullmatch(r"[0-9]{1,8}", cycle) or not int(cycle):
        raise ValueError("Enter the cycle in whole months.")
    if not re.fullmatch(r"[0-9]{1,8}", window):
        raise ValueError("Enter a lead time in whole days, including zero.")
    values = (
        _text(fields, "name"),
        _text(fields, "issuer"),
        kind,
        day(fields.get("expires_on")),
        int(cycle),
        int(window),
        _link(fields.get("url", "")),
        _checked(fields, "reimbursable"),
        _text(fields, "notes", optional=True),
        _checked(fields, "archived"),
    )
    if credential_id is None:
        return db.execute(
            """INSERT INTO credentials (name,issuer,kind,expires_on,cycle_months,window_days,
                url,reimbursable,notes,archived) VALUES (?,?,?,?,?,?,?,?,?,?)""",
            values,
        ).lastrowid
    get_credential(db, credential_id)
    db.execute(
        """UPDATE credentials SET name=?, issuer=?, kind=?, expires_on=?, cycle_months=?,
           window_days=?, url=?, reimbursable=?, notes=?, archived=? WHERE credential_id=?""",
        (*values, credential_id),
    )
    return credential_id


def status(days, window):
    if days < 0:
        return "overdue"
    return "due soon" if days <= window else "fine"


def credentials(db, today, *, archived=False):
    items = []
    for row in db.execute(
        """SELECT * FROM credentials WHERE NOT archived OR ? ORDER BY expires_on,name,credential_id""",
        (archived,),
    ):
        days = (date.fromisoformat(row["expires_on"]) - today).days
        items.append(dict(row, days=days, status=status(days, row["window_days"])))
    return items


def due_count(db, today):
    return db.execute(
        """SELECT count(*) FROM credentials WHERE NOT archived
            AND julianday(expires_on)-julianday(?)<=window_days""",
        (today.isoformat(),),
    ).fetchone()[0]


def add_payment(db, credential_id, fields, attachment=(None, None)):
    get_credential(db, credential_id)
    start, end = period(fields.get("covers_from"), fields.get("covers_to"))
    return db.execute(
        """INSERT INTO payments(credential_id,paid_on,amount,covers_from,covers_to,
           receipt_path,receipt_label,note) VALUES(?,?,?,?,?,?,?,?)""",
        (
            credential_id,
            day(fields.get("paid_on")),
            _decimal(fields.get("amount", ""), "amount"),
            start,
            end,
            *attachment,
            _text(fields, "note", optional=True),
        ),
    ).lastrowid


def get_payment(db, payment_id):
    row = db.execute(
        """SELECT p.*,c.reimbursable,c.expires_on FROM payments p JOIN credentials c
           USING(credential_id) WHERE payment_id=?""",
        (payment_id,),
    ).fetchone()
    if not row:
        raise MissingEntry("Payment not found.")
    return row


def reimburse(db, payment_id, fields):
    payment = get_payment(db, payment_id)
    if not payment["reimbursable"]:
        raise ValueError("This credential is not marked reimbursable.")
    if not payment["submitted_on"]:
        if not fields.get("submitted_on") or fields.get("reimbursed_on"):
            raise ValueError("Enter the submission date first.")
        _, submitted = period(payment["paid_on"], fields["submitted_on"])
        db.execute(
            "UPDATE payments SET submitted_on=? WHERE payment_id=?",
            (submitted, payment_id),
        )
    else:
        _, received = period(payment["submitted_on"], fields.get("reimbursed_on"))
        amount = _decimal(fields.get("reimbursed_amount", ""), "amount reimbursed")
        db.execute(
            "UPDATE payments SET reimbursed_on=?,reimbursed_amount=? WHERE payment_id=?",
            (received, amount, payment_id),
        )
    return payment["credential_id"]


def payments(db, today, credential_id=None):
    rows = db.execute(
        """SELECT p.*,c.name,c.issuer,c.reimbursable FROM payments p
           JOIN credentials c USING(credential_id) WHERE (? IS NULL OR credential_id=?)
           ORDER BY paid_on DESC,payment_id DESC""",
        (credential_id, credential_id),
    )
    result = []
    for row in rows:
        amount = Decimal(row["amount"])
        returned = Decimal(row["reimbursed_amount"] or 0)
        remaining = max(ZERO, amount - returned) if row["reimbursable"] else ZERO
        state = "paid"
        if row["reimbursed_on"]:
            state = "partially reimbursed" if returned < amount else "reimbursed"
        elif row["submitted_on"]:
            state = "submitted for reimbursement"
        result.append(
            dict(
                row,
                amount=amount,
                remaining=remaining,
                state=state,
                age=(today - date.fromisoformat(row["paid_on"])).days,
            )
        )
    return result


def outstanding(db, today):
    rows = [row for row in reversed(payments(db, today)) if row["remaining"]]
    return rows, sum((r["remaining"] for r in rows), ZERO)


def add_education(db, fields, attachment=(None, None)):
    return db.execute(
        """INSERT INTO education(date,title,hours,category,certificate_path,certificate_label,note)
           VALUES (?,?,?,?,?,?,?)""",
        (
            day(fields.get("date")),
            _text(fields, "title"),
            _decimal(fields.get("hours", ""), "hours"),
            _text(fields, "category"),
            *attachment,
            _text(fields, "note", optional=True),
        ),
    ).lastrowid


def categories(db):
    return [
        r[0]
        for r in db.execute(
            """SELECT category FROM education UNION SELECT category FROM education_requirements
           WHERE category!='' ORDER BY category COLLATE NOCASE"""
        )
    ]


def add_requirement(db, credential_id, fields):
    get_credential(db, credential_id)
    start, end = period(fields.get("period_start"), fields.get("period_end"))
    cursor = db.execute(
        """INSERT INTO education_requirements(credential_id,hours,category,period_start,period_end)
            VALUES (?,?,?,?,?) ON CONFLICT DO NOTHING""",
        (
            credential_id,
            _decimal(fields.get("hours", ""), "hours"),
            _text(fields, "category", optional=True),
            start,
            end,
        ),
    )
    if not cursor.rowcount:
        raise ValueError("This requirement is already saved.")
    return cursor.lastrowid


def requirements(db, today, credential_id=None):
    rows = db.execute(
        """SELECT r.*,c.name FROM education_requirements r JOIN credentials c USING(credential_id)
           WHERE (NOT c.archived AND ? IS NULL) OR r.credential_id=?
           ORDER BY r.period_end,r.requirement_id""",
        (credential_id, credential_id),
    )
    result = []
    for row in rows:
        start, end = row["period_start"], row["period_end"]
        category = row["category"]
        matches = db.execute(
            """SELECT hours FROM education WHERE date BETWEEN ? AND ?
               AND (?='' OR category=? COLLATE NOCASE)""",
            (start, end, category, category),
        )
        done = sum((Decimal(r[0]) for r in matches), ZERO)
        hours = Decimal(row["hours"])
        first = date.fromisoformat(start)
        days = (date.fromisoformat(end) - first).days + 1
        elapsed = min(days, max(0, (today - first).days + 1))
        # Compare the two fractions exactly, including both ends of the period.
        result.append(
            dict(row, hours=hours, done=done, behind=done * days < hours * elapsed)
        )
    return result


def _shift_date(value, months):
    original = date.fromisoformat(value)
    year, index = divmod(original.month - 1 + months, 12)
    year += original.year
    month = index + 1
    last = monthrange(year, month)[1]
    return date(year, month, min(last, original.day)).isoformat()


def next_periods(db, credential, previous):
    """Preview the requirements covering the old expiry, one entered cycle later."""
    if not previous or previous >= credential["expires_on"]:
        return []
    key = credential["credential_id"]
    months = credential["cycle_months"]
    rows = db.execute(
        """SELECT category,hours,period_start,period_end FROM education_requirements
           WHERE credential_id=? AND ? BETWEEN period_start AND period_end
           ORDER BY requirement_id""",
        (key, day(previous)),
    )
    return [
        dict(
            row,
            period_start=_shift_date(row["period_start"], months),
            period_end=_shift_date(row["period_end"], months),
        )
        for row in rows
    ]


def copy_requirements(db, credential, previous):
    for row in next_periods(db, credential, previous):
        db.execute(
            """INSERT INTO education_requirements(credential_id,hours,category,period_start,period_end)
               VALUES(?,?,?,?,?) ON CONFLICT DO NOTHING""",
            (
                credential["credential_id"],
                row["hours"],
                row["category"],
                row["period_start"],
                row["period_end"],
            ),
        )
