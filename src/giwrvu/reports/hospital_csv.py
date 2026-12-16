"""Read a hospital CSV in memory. Never stage files, headers or unmapped cells."""

import csv
import io
import json
import re
import unicodedata
from dataclasses import dataclass

from giwrvu.privacy import identifiers
from giwrvu.reports.hospital import work_value
from giwrvu.visits import visit_date

FIELDS = {
    "service_date": "Service date",
    "code": "Code",
    "modifiers": "Modifiers",
    "units": "Units",
    "wrvu": "Work value",
    "site": "Site",
    "claim_submitted": "Claim submitted",
    "claim_posted": "Claim posted",
    "payment_posted": "Payment posted",
}
REQUIRED = {"service_date", "code", "units", "wrvu"}


def identifier_header(header):
    """Check the original header even when a client bypasses the mapping form."""
    text = unicodedata.normalize("NFKD", header).casefold()
    compact = re.sub("[^a-z0-9]", "", text)
    return bool(
        re.search(
            r"(?:name|patient|account|acct|mrn|medicalrecord|record|birth|dob|ssn|identifier|socialsecurity)",
            compact,
        )
        or re.search(
            r"(?:^|[^a-z0-9])(?:id|mr|pt|first|last|acc|acnt)(?:[^a-z0-9]|$)", text
        )
        or re.search(r"(?:id|idno|idnumber|idnum|number|num|no)$", compact)
        or re.match(
            r"(?:pt|member|encounter|chart|guarantor|subscriber|person|pat|mr|fin)(?:id|no|num|number|$)",
            compact,
        )
        or "#" in text
        or identifiers(header)
    )


def _reader(text):
    return csv.reader(io.StringIO(text.removeprefix("\ufeff"), newline=""), strict=True)


def _headers(reader):
    try:
        fields = [name.strip() for name in next(reader)]
    except (StopIteration, csv.Error) as exc:
        raise ValueError("Choose a CSV with a header row.") from exc
    if (
        not fields
        or not all(fields)
        or len({name.casefold() for name in fields}) != len(fields)
    ):
        raise ValueError("Give each CSV column a distinct, nonempty header.")
    return fields


def columns(text):
    headers = _headers(_reader(text))
    return [(name, identifier_header(name)) for name in headers]


def _indices(headers, mapping):
    indices = {}
    for field, name in mapping.items():
        if field not in FIELDS or not isinstance(name, str):
            raise ValueError("Choose a valid mapping.")
        if not name:
            continue
        if name not in headers or headers.index(name) in indices.values():
            raise ValueError("Map each field to a different CSV column.")
        if identifier_header(name):
            raise ValueError("A column that looks like an identifier cannot be mapped.")
        indices[field] = headers.index(name)
    if not REQUIRED.issubset(indices):
        raise ValueError("Map the service date, code, units and work value.")
    return indices


def _line(data, precision):
    code = data["code"].upper()
    modifiers = [
        m for m in re.split(r"[, /|;\-]+", data.get("modifiers", "").upper()) if m
    ]
    site = data.get("site", "")
    if (
        not re.fullmatch("[A-Z0-9]{5}", code)
        or any(not re.fullmatch("[A-Z0-9]{2}", mod) for mod in modifiers)
        or not re.fullmatch("[0-9]{1,6}", data["units"])
        or int(data["units"]) == 0
        or identifiers(site)
    ):
        raise ValueError("Check the mapped values.")
    dates = [
        visit_date(data[key], precision) if data.get(key) else None
        for key in ("claim_submitted", "claim_posted", "payment_posted")
    ]
    return (
        visit_date(data["service_date"], precision),
        site,
        code,
        json.dumps(modifiers),
        int(data["units"]),
        str(work_value(data["wrvu"])),
        *dates,
    )


@dataclass
class Imported:
    import_id: int
    count: int
    dropped: list[str]
    periods: list[str]


def import_lines(db, text, mapping, precision):
    reader = _reader(text)
    headers = _headers(reader)
    indices = _indices(headers, mapping)
    dropped = [name for i, name in enumerate(headers) if i not in indices.values()]
    clean = []
    try:
        for cells in reader:
            if not cells:
                continue
            if len(cells) != len(headers):
                raise ValueError
            # Only projected fields reach the validator and the transaction.
            clean.append(
                _line({key: cells[i].strip() for key, i in indices.items()}, precision)
            )
    except (csv.Error, ValueError):
        raise ValueError(
            f"Check the CSV format and mapped values at line {reader.line_num}."
        ) from None
    if not clean:
        raise ValueError("No lines to import.")

    db.execute("SAVEPOINT hospital_upload")
    try:
        key = db.execute("INSERT INTO hospital_imports DEFAULT VALUES").lastrowid
        db.executemany(
            """INSERT INTO hospital_lines(
                import_id,service_date,site,billed_code,modifiers,units,wrvu,
                claim_submitted,claim_posted,payment_posted
            ) VALUES (?,?,?,?,?,?,?,?,?,?)""",
            ((key, *row) for row in clean),
        )
    except Exception:
        db.execute("ROLLBACK TO hospital_upload")
        raise
    finally:
        db.execute("RELEASE hospital_upload")
    return Imported(key, len(clean), dropped, sorted({row[0][:7] for row in clean}))
