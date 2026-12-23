"""Import only the fee schedule fields used by the tracker."""

import csv
import re
import sqlite3
from contextlib import closing
from decimal import Decimal
from pathlib import Path
from typing import NamedTuple

from giwrvu.settings import load_settings

DEFAULT_RELEASE = "RVU27A"
DATABASE_PATH = Path("private/data/giwrvu.sqlite3")
MIGRATION = Path(__file__).resolve().parents[1] / "migrations/001_fee_schedule.sql"
COLUMNS = "release, code, modifier, status, work_rvu, pe_fac, pe_nonfac, mp, global, mult_proc, endo_base"
MODIFIERS = ("", "26", "TC", "53")
VISIT_MODIFIERS = ("B1", "B2")


def configured_pricing(root: Path) -> tuple[str, str]:
    release, mode = DEFAULT_RELEASE, "full"
    if (root / "private/data/settings.toml").is_file():
        settings = load_settings(root)
        release, mode = settings.fee_schedule_release, settings.credit_mode
    database = root / DATABASE_PATH
    if database.is_file():
        with closing(
            sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)
        ) as db:
            if db.execute(
                "SELECT 1 FROM sqlite_schema WHERE name='app_settings'"
            ).fetchone():
                choices = dict(
                    db.execute("""SELECT name,value FROM app_settings
                    WHERE name IN ('contract.fee_schedule_release','contract.credit_mode')""")
                )
                release = choices.get("contract.fee_schedule_release", release)
                mode = choices.get("contract.credit_mode", mode)
    return release, mode


def configured_release(root: Path) -> str:
    return configured_pricing(root)[0]


class Fee(NamedTuple):
    release: str
    code: str
    modifier: str
    status: str
    work_rvu: Decimal | None
    pe_fac: Decimal | None
    pe_nonfac: Decimal | None
    mp: Decimal | None
    global_period: str
    mult_proc: str
    endo_base: str

    @property
    def has_value(self) -> bool:
        # CMS status definitions distinguish unpriced rows from real zero RVUs.
        if self.status in {"C", "E", "J", "M", "P", "X"}:
            return False
        return any(
            x is not None for x in (self.work_rvu, self.pe_fac, self.pe_nonfac, self.mp)
        )


def find_source(directory: Path, release: str) -> Path:
    """Find the quarterly file, including year/month names in CMS archives."""
    match = re.fullmatch(r"RVU([0-9]{2})([A-D])", release)
    if not match:
        raise ValueError("Expected a quarterly release such as RVU27A.")
    year, quarter = match.groups()
    month = {"A": "JAN", "B": "APR", "C": "JUL", "D": "OCT"}[quarter]
    stem = re.compile(
        rf"PPRRVU(?:20)?{year}(?:[ _-]*(?:{quarter}|{month}))?", re.IGNORECASE
    )
    files = [p for p in directory.rglob("*") if stem.fullmatch(p.stem) and p.is_file()]
    for suffix in (".csv", ".txt"):
        candidates = [p for p in files if p.suffix.lower() == suffix]
        if len(candidates) > 1:
            raise ValueError(f"Multiple {suffix} fee schedules found for {release}.")
        if candidates:
            return candidates[0]
    raise FileNotFoundError(f"No PPRRVU CSV or fixed-width file found for {release}.")


# In database order. CMS splits the column names over two lines.
CSV_FIELDS = {
    0: "HCPCS",
    1: "MOD",
    3: "STATUSCODE",
    5: "WORKRVU",
    8: "FACILITYPERVU",
    6: "NONFACPERVU",
    10: "MPRVU",
    14: "GLOBDAYS",
    18: "MULTPROC",
    23: "ENDOBASE",
}
# Inclusive, one-based positions from the CMS record layout.
POSITIONS = (
    (1, 5),
    (6, 7),
    (58, 58),
    (60, 65),
    (76, 81),
    (67, 72),
    (85, 89),
    (104, 106),
    (116, 116),
    (127, 131),
)


def _csv_rows(source, release):
    reader = csv.reader(source, strict=True)
    previous = []
    sample = release == "SAMPLE"
    for header in reader:
        if sample:
            if header[:11] != COLUMNS.split(", "):
                raise ValueError("Invalid sample fee schedule header.")
            break
        if header and header[0].strip().upper() == "HCPCS":
            if len(header) <= max(CSV_FIELDS):
                raise ValueError("Incomplete CMS CSV header.")
            for index, expected in CSV_FIELDS.items():
                upper = previous[index] if len(previous) == len(header) else ""
                label = re.sub("[^A-Z]", "", (upper + header[index]).upper())
                if label != expected:
                    raise ValueError(
                        f"Unexpected CMS CSV header at column {index + 1}."
                    )
            break
        previous = header
    else:
        raise ValueError("Missing fee schedule CSV header.")

    for row in reader:
        if not row:
            continue
        if len(row) != len(header) or (sample and row[0] != release):
            raise ValueError(f"Invalid fee schedule row at line {reader.line_num}.")
        fields = row[1:11] if sample else [row[i] for i in CSV_FIELDS]
        yield reader.line_num, [field.strip() for field in fields]


def _fixed_rows(source):
    started = False
    for number, raw in enumerate(source, 1):
        line = raw.rstrip(b"\r\n")
        if not started and line.startswith(b"HDR ") and len(line) == 50:
            continue
        started = True
        if len(line) < 131 or any(line[i - 1] != 32 for i in (66, 75, 84, 90)):
            raise ValueError(f"Invalid fixed-width layout at line {number}.")
        yield (
            number,
            [line[a - 1 : b].strip().decode("ascii", "replace") for a, b in POSITIONS],
        )


def _validated(fields, release, number):
    code, modifier, status, work, fac, nonfac, mp, period, multiple, base = fields
    sample = release == "SAMPLE"
    if not (
        re.fullmatch("[A-Z0-9]{5}", code)
        and modifier in MODIFIERS + VISIT_MODIFIERS
        and (status in ("SYN", "NO_VALUE") if sample else re.fullmatch("[A-Z]", status))
        and re.fullmatch(r"(?:[0-9]{3}|[A-Z]{3})?", period)
        and re.fullmatch("[0-9]?", multiple)
        and re.fullmatch("(?:[A-Z0-9]{5})?", base)
    ):
        raise ValueError(f"Invalid fee schedule fields at line {number}.")
    amounts = []
    for raw in (work, fac, nonfac, mp):
        if not raw:
            amounts.append(None)
        elif re.fullmatch(r"[0-9]{1,3}\.[0-9]{2}", raw):
            amounts.append(str(Decimal(raw)))
        else:
            raise ValueError(f"Invalid RVU at line {number}.")
    return (release, code, modifier, status, *amounts, period, multiple, base)


def load_fee_schedule(source: Path, database: Path, release: str) -> int:
    """Replace one release in a transaction. Reject incomplete or duplicate imports."""
    database.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(database)) as db, db:
        db.executescript(MIGRATION.read_text(encoding="utf-8"))
        db.execute("DELETE FROM fee_schedule WHERE release = ?", (release,))
        is_csv = source.suffix.lower() == ".csv"
        stream = (
            source.open(encoding="utf-8-sig", newline="")
            if is_csv
            else source.open("rb")
        )
        with stream:
            rows = _csv_rows(stream, release) if is_csv else _fixed_rows(stream)
            count = 0
            for number, fields in rows:
                db.execute(
                    f"INSERT INTO fee_schedule ({COLUMNS}) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    _validated(fields, release, number),
                )
                count += 1
            if not count:
                raise ValueError("Empty fee schedule.")
        return count


def loaded_releases(database: Path | None) -> list[str]:
    """Quarterly release names sort by year and then by quarter letter."""
    if not database or not database.is_file():
        return []
    with closing(
        sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)
    ) as db:
        if not db.execute(
            "SELECT 1 FROM sqlite_schema WHERE name='fee_schedule'"
        ).fetchone():
            return []
        return [
            r[0]
            for r in db.execute(
                "SELECT DISTINCT release FROM fee_schedule ORDER BY release DESC"
            )
        ]


def release_loaded(database: Path | sqlite3.Connection, release: str) -> bool:
    """Probe an optional release without creating a database on a clean clone."""
    if isinstance(database, Path):
        if not database.is_file():
            return False
        uri = database.resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as db:
            return release_loaded(db, release)
    return bool(
        database.execute(
            "SELECT 1 FROM sqlite_schema WHERE name='fee_schedule'"
        ).fetchone()
        and database.execute(
            "SELECT 1 FROM fee_schedule WHERE release = ? LIMIT 1", (release,)
        ).fetchone()
    )


def lookup(
    database: Path | sqlite3.Connection, release: str, code: str, modifier: str = ""
) -> Fee | None:
    if isinstance(database, Path):
        uri = database.resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as db:
            return lookup(db, release, code, modifier)
    row = database.execute(
        f"SELECT {COLUMNS} FROM fee_schedule WHERE release = ? AND code = ? AND modifier = ?",
        (release, code, modifier),
    ).fetchone()
    if row is None:
        return None
    values = [Decimal(x) if x is not None else None for x in row[4:8]]
    return Fee(*row[:4], *values, *row[8:])
