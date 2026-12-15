"""Quarterly Medicare practitioner pair edits and unit limits."""

import csv
import io
import re
import sqlite3
from contextlib import ExitStack, closing, contextmanager
from datetime import date
from functools import lru_cache
from pathlib import Path
from zipfile import ZipFile

MIGRATION = Path(__file__).resolve().parents[1] / "migrations/002_ncci.sql"
CODE = re.compile("[A-Z0-9]{5}")


def quarter_for_release(release: str) -> str:
    match = re.fullmatch(r"RVU([0-9]{2})([A-D])", release.upper())
    if not match:
        raise ValueError("Choose a quarterly fee schedule release such as RVU27A.")
    year, letter = match.groups()
    return f"20{year}Q{'ABCD'.index(letter) + 1}"


def ncci_archives(directory: Path, quarter: str) -> tuple[list[Path], Path]:
    """Accept CMS download names or the short names in the manual instructions."""
    folder = directory / "ncci" / quarter
    pairs = [folder / f"ptp-{n}.zip" for n in range(1, 5)]
    limits = folder / "mue.zip"
    prefix = f"medicare-ncci-q{quarter[-1]}-{quarter[:4]}-practitioner-"
    for path in directory.glob("*"):
        name = path.name.lower()
        if not name.startswith(prefix) or not path.is_file():
            continue
        if match := re.fullmatch(
            r"ptp-edits-ccipra-v\d+r\d+-f([1-4])\.zip", name[len(prefix) :]
        ):
            pairs[int(match[1]) - 1] = path
        elif name == prefix + "services-mue-table.zip":
            limits = path
    return pairs, limits


@contextmanager
def _table(source):
    """Stream just the delimited table, including quoted multiline headings."""
    with ExitStack() as stack:
        if source.suffix.lower() == ".zip":
            archive = stack.enter_context(ZipFile(source))
            for suffix in (".csv", ".txt", ".tsv"):
                names = [
                    name for name in archive.namelist() if name.lower().endswith(suffix)
                ]
                if names:
                    break
            if len(names) != 1:
                raise ValueError(
                    "Expected one delimited practitioner table in the ZIP."
                )
            raw = stack.enter_context(archive.open(names[0]))
        else:
            raw = stack.enter_context(source.open("rb"))
        prefix = raw.peek(4096)
        encoding = (
            "utf-16" if prefix.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig"
        )
        # Only ASCII codes, dates, and integers are consumed. Older notices use Windows text.
        text = stack.enter_context(
            io.TextIOWrapper(raw, encoding=encoding, errors="replace", newline="")
        )
        delimiter = "\t" if b"\t" in prefix or source.suffix.lower() == ".tsv" else ","
        yield csv.reader(text, delimiter=delimiter)


def _header(reader, pairs):
    """Map the CMS fields by name, or use the tagged synthetic sample layout."""
    for row in reader:
        if reader.line_num > 60:
            break
        fields = [re.sub("[^a-z0-9]", "", s.lower()) for s in row]
        if pairs:
            if fields == [
                "quarter",
                "col1",
                "col2",
                "modifierindicator",
                "effective",
                "deleted",
            ]:
                return (1, 2, 3, 4, 5), True
            if fields[:2] == ["column1", "column2"]:
                if (
                    fields[3:5] == ["effectivedate", "deletiondate"]
                    and len(fields) >= 6
                    and fields[5].startswith("modifier")
                ):
                    return (0, 1, 5, 3, 4), False
                break
        else:
            if fields == ["quarter", "code", "maxunits"]:
                return (1, 2), True
            if (
                len(fields) >= 2
                and "hcpcs" in fields[0]
                and fields[1]
                in ("practitionerservicesmuevalue", "practitionerservicesmuevalues")
            ):
                return (0, 1), False
    raise ValueError("Missing or unexpected practitioner table header.")


@lru_cache(maxsize=2048)
def _day(value):
    return date.fromisoformat(value).isoformat()


def _rows(reader, quarter, pairs):
    indexes, tagged = _header(reader, pairs)
    for row in reader:
        if not row or not any(row):
            continue
        if tagged and row[0].strip() != quarter:
            raise ValueError(f"Wrong quarter on line {reader.line_num}.")
        try:
            fields = [row[i].strip() for i in indexes]
            if not CODE.fullmatch(fields[0]):
                raise ValueError
            if pairs:
                col1, col2, indicator, start, end = fields
                if not CODE.fullmatch(col2) or indicator not in ("0", "1", "9"):
                    raise ValueError
                effective = _day(start)
                deleted = None if end in ("", "*") else _day(end)
                if deleted and deleted < effective:
                    raise ValueError
                yield quarter, col1, col2, int(indicator), effective, deleted
            else:
                code, limit = fields
                if not limit.isdecimal():
                    raise ValueError
                yield quarter, code, int(limit)
        except (ValueError, IndexError):
            raise ValueError(
                f"Invalid practitioner data on line {reader.line_num}."
            ) from None


def _load(sources, database, quarter, *, pairs):
    if not re.fullmatch(r"[0-9]{4}Q[1-4]", quarter) or not sources:
        raise ValueError("A quarter and at least one source file are required.")
    if pairs:
        delete = "DELETE FROM ptp_edits WHERE quarter = ?"
        insert = "INSERT INTO ptp_edits VALUES (?, ?, ?, ?, ?, ?)"
    else:
        delete = "DELETE FROM unit_limits WHERE quarter = ?"
        insert = "INSERT INTO unit_limits VALUES (?, ?, ?)"
    database.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(database)) as db, db:
        db.executescript(MIGRATION.read_text(encoding="utf-8"))
        db.execute(delete, (quarter,))
        count = 0
        for source in sources:
            with _table(source) as reader:
                added = db.executemany(insert, _rows(reader, quarter, pairs)).rowcount
                if not added:
                    raise ValueError("Empty practitioner table.")
                count += added
    return count


def load_ptp_edits(sources: list[Path], database: Path, quarter: str) -> int:
    """Replace all practitioner pair parts together, keeping other quarters."""
    return _load(sources, database, quarter, pairs=True)


def load_unit_limits(source: Path, database: Path, quarter: str) -> int:
    return _load([source], database, quarter, pairs=False)
