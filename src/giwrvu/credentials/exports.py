"""Two explicit field lists keep notes and attachments out of downloads."""

import csv
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from io import StringIO
from urllib.parse import quote
from uuid import UUID, uuid4, uuid5

from giwrvu.credentials.ledger import period
from giwrvu.engine.pay import rounded


def _csv_text(value):
    # Quoting a cell alone does not prevent spreadsheet formula evaluation.
    return "'" + value if value.startswith(("=", "+", "-", "@")) else value


def payment_csv(db, start, end):
    output = StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(
        [
            "Credential",
            "Issuer",
            "Paid on",
            "Amount",
            "Covers from",
            "Covers to",
            "Submitted on",
            "Reimbursed on",
            "Reimbursed amount",
        ]
    )
    rows = db.execute(
        """SELECT name,issuer,paid_on,amount,covers_from,covers_to,submitted_on,
           reimbursed_on,reimbursed_amount FROM payments JOIN credentials USING(credential_id)
           WHERE paid_on BETWEEN ? AND ? ORDER BY paid_on,payment_id""",
        period(start, end),
    )
    for name, issuer, paid, amount, first, last, submitted, received, returned in rows:
        writer.writerow(
            [
                _csv_text(name),
                _csv_text(issuer),
                paid,
                rounded(Decimal(amount)),
                first,
                last,
                submitted,
                received,
                rounded(Decimal(returned)) if returned else "",
            ]
        )
    return output.getvalue()


def _escape(value):
    value = value.replace("\r\n", "\n").replace("\r", "\n")
    return (
        value.replace("\\", "\\\\")
        .replace("\n", "\\n")
        .replace(",", "\\,")
        .replace(";", "\\;")
    )


def _fold(line):
    """The continuation space uses one of the 75 octets. Never split a code point."""
    part = bytearray()
    for char in line:
        encoded = char.encode("utf-8")
        if len(part) + len(encoded) > 75:
            yield bytes(part)
            part = bytearray(b" ")
        part.extend(encoded)
    yield bytes(part)


def _revision(db):
    # Take the SQLite write lock before reading the last revision. A separate
    # namespace prevents collisions between the demo and the regular log.
    db.execute(
        "INSERT OR IGNORE INTO app_settings(name,value) VALUES('calendar.namespace',?)",
        (str(uuid4()),),
    )
    saved = dict(
        db.execute("SELECT name,value FROM app_settings WHERE name LIKE 'calendar.%'")
    )
    sequence = int(saved.get("calendar.sequence", "-1")) + 1
    now = datetime.now(UTC).replace(microsecond=0)
    if "calendar.stamp" in saved:
        # RFC 5545 timestamps have a resolution of one second.
        now = max(
            now, datetime.fromisoformat(saved["calendar.stamp"]) + timedelta(seconds=1)
        )
    db.executemany(
        "INSERT OR REPLACE INTO app_settings(name,value) VALUES (?,?)",
        [("calendar.sequence", str(sequence)), ("calendar.stamp", now.isoformat())],
    )
    return UUID(saved["calendar.namespace"]), sequence, now.strftime("%Y%m%dT%H%M%SZ")


def calendar_file(db):
    namespace, sequence, stamp = _revision(db)
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//GI wRVU tracker//Credentials//EN",
        "CALSCALE:GREGORIAN",
    ]
    rows = db.execute(
        """SELECT credential_id,name,expires_on,window_days,url FROM credentials
           WHERE NOT archived ORDER BY expires_on,credential_id"""
    )
    for key, name, expiry, window, url in rows:
        summary = _escape(name) + " expires"
        start = date.fromisoformat(expiry)
        lines.extend(
            [
                "BEGIN:VEVENT",
                f"UID:{uuid5(namespace, str(key))}@giwrvu.local",
                f"SEQUENCE:{sequence}",
                f"DTSTAMP:{stamp}",
                f"DTSTART;VALUE=DATE:{expiry.replace('-', '')}",
            ]
        )
        if start < date.max:
            end = (start + timedelta(days=1)).isoformat().replace("-", "")
            lines.append("DTEND;VALUE=DATE:" + end)
        lines.append("SUMMARY:" + summary)
        if url:
            lines.append("URL:" + quote(url, safe=":/?#[]@!$&'()*+,;=%"))
        for days in (window, 7):
            lines.extend(
                [
                    "BEGIN:VALARM",
                    f"TRIGGER:-P{days}D",
                    "ACTION:DISPLAY",
                    "DESCRIPTION:" + summary,
                    "END:VALARM",
                ]
            )
        lines.append("END:VEVENT")
    lines.append("END:VCALENDAR")
    return b"".join(part + b"\r\n" for line in lines for part in _fold(line))
