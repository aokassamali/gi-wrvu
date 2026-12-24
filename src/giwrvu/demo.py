"""Seed the practice log from the same made-up cases as the browser demo."""

import csv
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


def examples(root, use):
    with (root / "sample/demo_cases.csv").open(encoding="utf-8", newline="") as source:
        return [row for row in csv.DictReader(source) if row["use"] == use]


def practice_settings(root, release="SAMPLE"):
    return replace(
        load_settings(root, example=True),
        fee_schedule_release=release,
        date_precision="day",
        separate_service_modifier="59",
        modifier_51="off",
        default_eus_extent="complete",
        ercp_image_interpretation_default=True,
    )


def demo_settings(root: Path, database: Path):
    release = DEFAULT_RELEASE if release_loaded(database, DEFAULT_RELEASE) else "SAMPLE"
    return examples(root, "review"), practice_settings(root, release)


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
    new_log = initialize(database, DEMO_SITE, use_demo_settings=True)
    with connect(database) as db:
        site = db.execute(
            "SELECT site_id FROM sites WHERE name=?", (DEMO_SITE,)
        ).fetchone()
        if not site:
            raise ValueError("Choose a separate demo database.")
    release = _reference_data(root, database, synthetic_only=synthetic_only)
    rows, settings = demo_settings(root, database)
    catalog = prepare_examples(database, root, new_log, settings)
    add_examples(database, site[0], rows, catalog, settings)
    return len(rows), release


def prepare_examples(database, root, new_log, settings, *, visit_codes=()):
    catalog = load_catalog(root / "catalog")
    if settings.fee_schedule_release == "SAMPLE":
        _practice_values(database, catalog, settings, visit_codes)
    if new_log:
        with connect(database) as db:
            db.execute(
                "INSERT INTO app_settings VALUES ('desktop.precision', ?)",
                (settings.date_precision,),
            )
    return catalog


def add_examples(database, site_id, rows, catalog, settings):
    """Populate Review without duplicating an existing practice day."""
    day = practice_day(settings.fee_schedule_release)
    with connect(database) as db:
        existing = {
            row[0]
            for row in db.execute(
                "SELECT raw_text FROM cases WHERE site_id=? AND service_date=?",
                (site_id, day.isoformat()),
            )
        }
    for item in rows:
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
    if database.exists():
        with connect(database, read_only=True) as db:
            if not db.execute(
                "SELECT 1 FROM sites WHERE name=?", (DEMO_SITE,)
            ).fetchone():
                raise ValueError("Use a separate demo database.")
            if (
                not reset
                and db.execute(
                    "SELECT 1 FROM app_settings WHERE name='demo.practice' AND value='2'"
                ).fetchone()
            ):
                return database
    # Seed a replacement first so a failed upgrade preserves the old demo.
    folder.mkdir(parents=True, mode=0o700, exist_ok=True)
    with TemporaryDirectory(dir=folder) as tmp:
        fresh = Path(tmp) / "demo.sqlite3"
        seed(fresh, synthetic_only=True)
        with connect(fresh) as db:
            db.execute("INSERT INTO app_settings VALUES ('demo.practice','2')")
        fresh.replace(database)
    (folder / "tour.json").unlink(missing_ok=True)
    return database
