"""Quarterly Medicare practitioner pair edits and unit limits."""

import csv
import io
import re
import sqlite3
from contextlib import ExitStack, closing, contextmanager
from dataclasses import dataclass
from datetime import date
from functools import lru_cache
from pathlib import Path
from zipfile import ZipFile

from giwrvu.refdata.cms import practitioner

MIGRATION = Path(__file__).resolve().parents[1] / "migrations/002_ncci.sql"
PTP_HISTORY = MIGRATION.with_name("003_ptp_history.sql")
CODE = re.compile("[A-Z0-9]{5}")


def practitioner_checks_loaded(db, service_date: str) -> bool:
    """Bulk review requires both tables, even if a single line made no pair lookup."""
    if len(service_date) < 7:
        return False
    quarter = f"{service_date[:4]}Q{(int(service_date[5:7]) - 1) // 3 + 1}"
    for table in ("ptp_edits", "unit_limits"):
        if not db.execute(
            "SELECT 1 FROM sqlite_schema WHERE name=?", (table,)
        ).fetchone():
            return False
        if not db.execute(
            f"SELECT 1 FROM {table} WHERE quarter=? LIMIT 1", (quarter,)
        ).fetchone():
            return False
    return True


def quarter_for_release(release: str) -> str:
    match = re.fullmatch(r"RVU([0-9]{2})([A-D])", release.upper())
    if not match:
        raise ValueError("Choose a quarterly fee schedule release such as RVU27A.")
    year, letter = match.groups()
    return f"20{year}Q{'ABCD'.index(letter) + 1}"


@dataclass(frozen=True)
class LoadedEdits:
    quarter: str | None = None
    pairs: bool = False
    limits: bool = False

    @property
    def first_day(self):
        if self.quarter:
            return date(int(self.quarter[:4]), 3 * int(self.quarter[-1]) - 2, 1)
        return None


def latest_edits(database: Path | None) -> LoadedEdits:
    """Use a single bundling quarter for coverage. Do not mix quarterly releases."""
    if not database or not database.is_file():
        return LoadedEdits()
    uri = database.resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        tables = {
            r[0]
            for r in db.execute("SELECT name FROM sqlite_schema WHERE type='table'")
        }
        quarter = None
        if "ptp_edits" in tables:
            quarter = db.execute("SELECT MAX(quarter) FROM ptp_edits").fetchone()[0]
        pairs = bool(quarter)
        limits = False
        if "unit_limits" in tables:
            if not quarter:
                quarter = db.execute("SELECT MAX(quarter) FROM unit_limits").fetchone()[
                    0
                ]
            limits = (
                db.execute(
                    "SELECT 1 FROM unit_limits WHERE quarter=? LIMIT 1", (quarter,)
                ).fetchone()
                is not None
            )
        return LoadedEdits(quarter, pairs, limits)


PART = re.compile(r"ccipra-(v\d+r\d+)-f([1-4])", re.IGNORECASE)


def mue_quarter(stem):
    words = stem.lower().split("_")
    match = re.search(r"_(01|04|07|10)-01-(20\d\d)(?:_r\d+)?$", stem, re.IGNORECASE)
    if match and {"practitionerservices", "mue"} <= set(words):
        return f"{match[2]}Q{(int(match[1]) + 2) // 3}"


def ncci_sources(directory: Path, quarter: str) -> tuple[list[Path], Path]:
    """Match full downloads or short names in a quarter-specific directory."""
    folder = directory / "ncci" / quarter
    files = {}
    versions = set()
    loose = []

    def add(index, path, version=None):
        if index in files:
            raise ValueError("Multiple files for one practitioner part.")
        files[index] = path
        if version:
            versions.add(version)

    for parent in (folder, directory):
        for path in parent.glob("*"):
            if not path.is_file():
                continue
            stem = path.stem.lower()
            suffix = path.suffix.lower()
            if parsed := practitioner(path.name):
                if parsed[0] == quarter:
                    add(parsed[2], path, parsed[1])
            elif suffix in (".zip", ".txt", ".csv", ".tsv"):
                if parent == folder and re.fullmatch(r"ptp-[1-4]|mue", stem):
                    add(0 if stem == "mue" else int(stem[-1]), path)
                elif mue_quarter(stem) == quarter:
                    add(0, path)
                elif part := PART.fullmatch(stem):
                    if parent == folder:
                        add(int(part[2]), path, part[1])
                    else:
                        loose.append((int(part[2]), path, part[1]))
    # Legacy loose exports have only a version. Never combine versions or
    # assign them to multiple dated sets. Prefer explicitly grouped files.
    if loose and files.keys() == {0}:
        dated = {q for p in directory.iterdir() if (q := mue_quarter(p.stem))}
        dated.update(
            p.name for p in (directory / "ncci").glob("20??Q[1-4]") if p.is_dir()
        )
        if dated == {quarter} and len({v for _, _, v in loose}) == 1:
            for args in loose:
                add(*args)
    if len(versions) > 1:
        raise ValueError("Mixed practitioner pair versions.")
    return [files.get(i, folder / f"ptp-{i}.zip") for i in range(1, 5)], files.get(
        0, folder / "mue.zip"
    )


def table_member(archive):
    for suffix in (".csv", ".txt", ".tsv"):
        names = [name for name in archive.namelist() if name.lower().endswith(suffix)]
        if names:
            if len(names) == 1:
                return names[0]
            break
    raise ValueError("Expected one delimited practitioner table in the ZIP.")


@contextmanager
def _table(source):
    """Stream just the delimited table, including quoted multiline headings."""
    with ExitStack() as stack:
        if source.suffix.lower() == ".zip":
            archive = stack.enter_context(ZipFile(source))
            raw = stack.enter_context(archive.open(table_member(archive)))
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


def _labels(row):
    return [re.sub("[^a-z0-9]", "", s.lower()) for s in row]


def _ptp_header(fields, reader):
    if fields[3:6] == ["effective", "deletion", "modifier"]:
        # The text export continues the dates and modifier legend on three rows.
        extra = [_labels(next(reader, [])) for _ in range(3)]
        return extra[0][3:5] == ["date", "date"] and [
            row[5] for row in extra if len(row) > 5
        ] == ["0notallowed", "1allowed", "9notapplicable"]
    return (
        len(fields) >= 6
        and fields[3:5] == ["effectivedate", "deletiondate"]
        and fields[5].startswith("modifier")
    )


def _header(reader, pairs):
    """Map the CMS fields by name, or use the tagged synthetic sample layout."""
    for row in reader:
        if reader.line_num > 60:
            break
        fields = _labels(row)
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
                if _ptp_header(fields, reader):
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


def pair_rows(source, quarter):
    """Validate and stream a practitioner part without holding a database lock."""
    with _table(source) as reader:
        yield from _rows(reader, quarter, True)


def history_index(db):
    # SQLite keeps an explicit index's name when its table is renamed.
    return db.execute("""SELECT name FROM sqlite_schema
        WHERE type='index' AND tbl_name='ptp_edits'
        AND name IN ('ptp_edit_history','ptp_edit_history_next')""").fetchone()


def _load(sources, database, quarter, *, pairs):
    if not re.fullmatch(r"[0-9]{4}Q[1-4]", quarter) or not sources:
        raise ValueError("A quarter and at least one source file are required.")
    if pairs:
        delete = "DELETE FROM ptp_edits WHERE quarter = ?"
        insert = (
            "INSERT INTO ptp_edits VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT DO NOTHING"
        )
    else:
        delete = "DELETE FROM unit_limits WHERE quarter = ?"
        insert = "INSERT INTO unit_limits VALUES (?, ?, ?)"
    database.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(database)) as db, db:
        db.executescript(MIGRATION.read_text(encoding="utf-8"))
        if pairs and not history_index(db):
            db.executescript(PTP_HISTORY.read_text(encoding="utf-8"))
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
