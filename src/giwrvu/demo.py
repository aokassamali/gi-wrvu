"""Seed the local review demo from the golden texts, never from expected codes."""

import json
from dataclasses import replace
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from giwrvu.catalog import load_catalog
from giwrvu.intake import connect, initialize, intake
from giwrvu.refdata.fee_schedule import (
    DATABASE_PATH,
    DEFAULT_RELEASE,
    MODIFIERS,
    VISIT_MODIFIERS,
    find_source,
    load_fee_schedule,
    release_loaded,
)
from giwrvu.refdata.ncci import (
    load_ptp_edits,
    load_unit_limits,
    ncci_sources,
    quarter_for_release,
)
from giwrvu.settings import PROJECT_ROOT, load_settings

DEMO_SITE = "Demo site"
PRACTICE_VALUE = "1.00"


def _practice_values(database, catalog, settings, visit_codes=()):
    """Fill missing demo codes only, including the pricing variants used in Edit."""
    from giwrvu.review import Review

    codes = {
        item.code for rows in catalog.actions.values() for item in rows if item.code
    }
    prices = {(code, modifier) for code in codes for modifier in MODIFIERS}
    prices.update((code, mod) for code in visit_codes for mod in ("", *VISIT_MODIFIERS))
    with connect(database) as db:
        if not db.execute("SELECT 1 FROM sites WHERE name=?", (DEMO_SITE,)).fetchone():
            raise ValueError("Practice values require a separate demo.")
        db.executemany(
            """INSERT OR IGNORE INTO fee_schedule
               (release,code,modifier,status,work_rvu,global,mult_proc,endo_base)
               VALUES ('SAMPLE',?,?,'SYN',?,'','','')""",
            [(code, mod, PRACTICE_VALUE) for code, mod in sorted(prices)],
        )
    Review(database, catalog, settings).refresh_missing_checks(practice=True)


def _reference_data(root: Path, database: Path, *, synthetic_only=False) -> str:
    if synthetic_only:
        sample = root / "sample"
        load_fee_schedule(sample / "fee_schedule.csv", database, "SAMPLE")
        load_ptp_edits([sample / "ptp_edits.csv"], database, "2099Q1")
        load_unit_limits(sample / "unit_limits.csv", database, "2099Q1")
        return "SAMPLE"
    folder = root / "private/refdata"
    release = DEFAULT_RELEASE
    try:
        source = find_source(
            folder / release if (folder / release).is_dir() else folder, release
        )
    except FileNotFoundError:
        archive = folder / f"{release}.zip"
        if not archive.is_file():
            return _reference_data(root, database, synthetic_only=True)
        with TemporaryDirectory() as tmp, ZipFile(archive) as zipfile:
            zipfile.extractall(tmp)
            load_fee_schedule(find_source(Path(tmp), release), database, release)
    else:
        load_fee_schedule(source, database, release)
    quarter = quarter_for_release(release)
    pairs, limits = ncci_sources(folder, quarter)
    if all(path.is_file() for path in pairs):
        load_ptp_edits(pairs, database, quarter)
    if limits.is_file():
        load_unit_limits(limits, database, quarter)
    return release


def demo_settings(root: Path, database: Path):
    golden = json.loads(
        (root / "tests/golden/golden_cases.json").read_text(encoding="utf-8")
    )
    release = DEFAULT_RELEASE if release_loaded(database, DEFAULT_RELEASE) else "SAMPLE"
    settings = replace(
        load_settings(root, example=True),
        fee_schedule_release=release,
        date_precision="day",
        **golden["settings"],
    )
    return golden["cases"], settings


def practice_day(release):
    return date(2099 if release == "SAMPLE" else 2027, 1, 12)


def seed(
    database: Path, root: Path = PROJECT_ROOT, *, synthetic_only=False
) -> tuple[int, str]:
    default = root / DATABASE_PATH
    if database.resolve() == default.resolve() or (
        database.exists() and default.exists() and database.samefile(default)
    ):
        raise ValueError("Use a separate demo database.")
    new_log = initialize(database, DEMO_SITE, use_golden_settings=True)
    with connect(database) as db:
        site = db.execute(
            "SELECT site_id FROM sites WHERE name=?", (DEMO_SITE,)
        ).fetchone()
        if not site:
            raise ValueError("Choose a separate demo database.")
    release = _reference_data(root, database, synthetic_only=synthetic_only)
    examples, settings = demo_settings(root, database)
    return add_examples(database, root, site[0], new_log, examples, settings, release)


def add_examples(
    database, root, site_id, new_log, examples, settings, release, *, visit_codes=()
):
    """Populate a separate demo from the caller's examples and coding choices."""
    day = practice_day(release)
    catalog = load_catalog(root / "catalog")
    if release == "SAMPLE":
        _practice_values(database, catalog, settings, visit_codes)
    with connect(database) as db:
        if new_log:
            db.execute(
                "INSERT INTO app_settings VALUES ('desktop.precision', ?)",
                (settings.date_precision,),
            )
        existing = {
            row[0]
            for row in db.execute(
                "SELECT raw_text FROM cases WHERE site_id=? AND service_date=?",
                (site_id, day.isoformat()),
            )
        }
    for item in examples:
        if item["text"] in existing:
            continue
        result = intake(
            item["text"],
            site_id,
            day,
            item["context"],
            database=database,
            catalog=catalog,
            settings=settings,
        )
        if result.findings:
            raise ValueError("A demo case requires an identifier check.")
    return len(examples), release


def practice(store, *, reset=False):
    """Keep the desktop practice log separate, including during a tour reset."""
    folder = store.home / "demo"
    database = folder / "demo.sqlite3"
    if (
        folder.is_symlink()
        or database.is_symlink()
        or (database.exists() and database.stat().st_nlink > 1)
    ):
        raise ValueError("Use a separate demo database.")
    if database.exists() and not reset:
        with connect(database, read_only=True) as db:
            if db.execute(
                "SELECT 1 FROM app_settings WHERE name='demo.practice'"
            ).fetchone():
                return database
    if reset:
        # Seed a replacement first so a failed reset preserves the old demo.
        folder.mkdir(parents=True, mode=0o700, exist_ok=True)
        with TemporaryDirectory(dir=folder) as tmp:
            fresh = Path(tmp) / "demo.sqlite3"
            _install_practice(fresh)
            fresh.replace(database)
    else:
        _install_practice(database)
    return database


def _install_practice(database):
    seed(database, synthetic_only=True)
    with connect(database) as db:
        db.execute("INSERT OR REPLACE INTO app_settings VALUES ('demo.practice','yes')")
