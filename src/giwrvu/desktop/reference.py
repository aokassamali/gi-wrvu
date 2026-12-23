"""Build validated replacements beside the live tables and publish them together."""

import json
import re
import shutil
import sqlite3
from itertools import batched, chain
from pathlib import Path
from tempfile import TemporaryDirectory
from time import sleep
from zipfile import ZipFile

from giwrvu.catalog import load_catalog
from giwrvu.contract import read_contract, releases
from giwrvu.desktop.storage import (
    REFERENCE_TABLES,
    WORK_PREFIX,
    case_copy_lock,
    discard_reference_tables,
    snapshot,
)
from giwrvu.engine.check import MissingData, check
from giwrvu.engine.pay import shift
from giwrvu.intake import connect
from giwrvu.pricing import codes, line_credits, reprice
from giwrvu.recalculation import active_lines
from giwrvu.refdata import cms
from giwrvu.refdata.fee_schedule import find_source, load_fee_schedule
from giwrvu.refdata.ncci import (
    PART,
    LoadedEdits,
    history_index,
    load_unit_limits,
    mue_quarter,
    ncci_sources,
    pair_rows,
    quarter_for_release,
    table_member,
)
from giwrvu.review import Review, _day
from giwrvu.settings import load_settings


def quarter(day):
    return f"{day.year}Q{(day.month - 1) // 3 + 1}"


def _inventory(root, expected, published_fee):
    fees = {}
    periods = set()
    for path in root.iterdir():
        if not path.is_file():
            continue
        if path == published_fee:
            # CMS can rename an archive on revision. Its release page identifies it.
            fees[cms.release_for(expected)] = path
            continue
        if match := re.fullmatch(
            r"(RVU\d\d[A-D])(?:[-_].*)?\.zip", path.name, re.IGNORECASE
        ):
            release = match[1].upper()
            if release in fees:
                raise ValueError("Multiple fee archives for one release.")
            fees[release] = path
        if parsed := cms.practitioner(path.name):
            periods.add(parsed[0])
        if period := mue_quarter(path.stem):
            periods.add(period)
    periods.update(
        p.name for p in (root / "ncci").glob("20[0-9][0-9]Q[1-4]") if p.is_dir()
    )
    for period in periods:
        release = cms.release_for(period)
        if release not in fees:
            try:
                source = find_source(root, release)
            except FileNotFoundError:
                continue
            # A year-only loose table cannot identify a second quarter.
            if (
                re.fullmatch(r"PPRRVU(?:20)?\d\d", source.stem, re.IGNORECASE)
                and sum(q[:4] == period[:4] for q in periods) > 1
            ):
                raise ValueError("Put this fee table under its release name.")
            fees[release] = source
    if not periods or any(quarter_for_release(r) not in periods for r in fees):
        raise FileNotFoundError("Supply a complete set of practitioner files.")
    return periods, fees


def _fee(source, release, work):
    if source.suffix.lower() != ".zip":
        return source
    cms.validate_zip(source)
    folder = work / release
    folder.mkdir()
    with ZipFile(source) as archive:
        for member in archive.infolist():
            name = Path(member.filename).name
            if name.upper().startswith("PPRRVU") and name.lower().endswith(
                (".txt", ".csv")
            ):
                with archive.open(member) as src, (folder / name).open("xb") as out:
                    shutil.copyfileobj(src, out)
    return find_source(folder, release)


def _members(pairs, limit, period):
    versions = set()
    for i, path in enumerate([limit, *pairs]):
        if not path.is_file():
            raise FileNotFoundError("Missing practitioner files.")
        if (parsed := cms.practitioner(path.name)) and parsed[1]:
            versions.add(parsed[1])
        stem = path.stem
        if path.suffix.lower() == ".zip":
            cms.validate_zip(path)
            with ZipFile(path) as archive:
                stem = Path(table_member(archive)).stem
        if i:
            if part := PART.fullmatch(stem):
                if int(part[2]) != i:
                    raise ValueError("Wrong pair part.")
                versions.add(part[1].lower())
            elif stem.lower() not in ("ptp", f"ptp-{i}"):
                raise ValueError("Expected a practitioner pair table.")
        elif stem.lower() != "mue" and mue_quarter(stem) != period:
            raise ValueError("Wrong practitioner unit table.")
    if len(versions) > 1:
        raise ValueError("Mixed practitioner versions.")


def _verify_carried(db, periods, fees):
    """Check every field, including retired pair records, before publishing."""
    for table in REFERENCE_TABLES:
        column, replaced = (
            ("release", fees) if table == "fee_schedule" else ("quarter", periods)
        )

        def retained(source, column=column, replaced=replaced):
            return {
                key: count
                for key, count in db.execute(
                    f"SELECT {column},count(*) FROM {source} GROUP BY {column}"
                )
                if key not in replaced
            }

        new = "medicare_new_" + table
        counts = retained(table)
        # Keys are unique in both tables. With equal sizes, checking that
        # every old row exists in the replacement also rules out extra rows.
        if counts != retained(new) or any(
            db.execute(
                f"""SELECT * FROM {table} WHERE {column}=?
                    EXCEPT SELECT * FROM {new} WHERE {column}=? LIMIT 1""",
                (key, key),
            ).fetchone()
            for key in counts
        ):
            raise ValueError("A carried Medicare table changed during the load.")


def _counts(db, periods, fees):
    for period in sorted(periods):
        previous = quarter(shift(LoadedEdits(period).first_day, -3))
        for table in REFERENCE_TABLES:
            key, prior, column = period, previous, "quarter"
            if table == "fee_schedule":
                key, prior, column = (
                    cms.release_for(period),
                    cms.release_for(previous),
                    "release",
                )
                if key not in fees:
                    continue

            def count(prefix, tag, table=table, column=column):
                return db.execute(
                    f"SELECT count(*) FROM {prefix}{table} WHERE {column}=?", (tag,)
                ).fetchone()[0]

            baseline = count("", prior) or count("", key)
            if not baseline and previous in periods:
                baseline = count("medicare_new_", prior)
            if (
                baseline
                and not 3 * baseline <= 4 * count("medicare_new_", key) <= 5 * baseline
            ):
                raise ValueError("Reference row count changed by more than 25%.")


def _confirmed(db, periods, fees):
    """Compare exactly the saved codes, without rerunning the reader or changing choices."""
    for row in db.execute("SELECT * FROM cases WHERE status='confirmed'"):
        day = _day(row["service_date"])
        checks = day and quarter(day) in periods
        if not checks and row["release"] not in fees:
            continue
        active = active_lines(db, row["case_id"])
        findings = None
        if checks:
            try:
                findings = check(codes(active), day, database=db, aggregate_units=True)
            except MissingData:
                pass
        previous = (
            line_credits(db, active, case_reasons=row["reasons"])
            if row["release"] in fees
            else None
        )
        yield row, active, findings, previous


def _changes(db, prior):
    for row, active, findings, prices in prior:
        changed = False
        if findings is not None:
            changed = findings != check(
                codes(active),
                _day(row["service_date"]),
                database=db,
                aggregate_units=True,
            )
        if prices is not None:
            result = reprice(db, active, row["release"])
            different = any(
                (a.full, a.adjusted) != (b.full, b.adjusted)
                for a, b in zip(prices, result.lines, strict=True)
            )
        else:
            different = False
        if changed or different:
            db.execute(
                """INSERT INTO medicare_changes VALUES (?,?,?)
                ON CONFLICT(case_id) DO UPDATE SET revision=excluded.revision,
                checks_changed=excluded.checks_changed OR medicare_changes.checks_changed""",
                (row["case_id"], row["revision"], changed),
            )


# Keep every write short and leave a gap for a waiting foreground writer.
BATCH = 16384


def _cleanup(store):
    discard_reference_tables(store.db)


def _create_tables(db):
    # Copy the installed constraints. SQLite's automatic primary-key indexes
    # follow the table name, but the pair history index needs a distinct name.
    db.execute("BEGIN IMMEDIATE")
    for table in REFERENCE_TABLES:
        sql = db.execute(
            "SELECT sql FROM sqlite_schema WHERE name=?", (table,)
        ).fetchone()[0]
        db.execute(f"CREATE TABLE medicare_new_{table} " + sql[sql.index("(") :])
    current = history_index(db)[0]
    name = (
        "ptp_edit_history_next" if current == "ptp_edit_history" else "ptp_edit_history"
    )
    sql = db.execute(
        "SELECT sql FROM sqlite_schema WHERE name=?", (current,)
    ).fetchone()[0]
    db.execute(
        f"CREATE UNIQUE INDEX {name} ON medicare_new_ptp_edits " + sql[sql.index("(") :]
    )
    db.commit()


def _copy_batch(db, table, query, params):
    with db:
        count = db.execute(
            f"INSERT INTO medicare_new_{table} " + query, params
        ).rowcount
    sleep(0.02)
    return count


def _insert_pairs(db, rows):
    # Bind several rows per statement, respecting SQLite's parameter limit.
    size = min(512, db.getlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER) // 6)
    added = 0
    with db:
        for group in batched(rows, size):
            values = ",".join(["(?,?,?,?,?,?)"] * len(group))
            added += db.execute(
                f"INSERT INTO medicare_new_ptp_edits VALUES {values} ON CONFLICT DO NOTHING",
                tuple(chain.from_iterable(group)),
            ).rowcount
    return added


def _build_pairs(db, parts, cancelled):
    # Only use row numbers from the frozen snapshot. A VACUUM on the live
    # log can renumber its pairs between two batches.
    for (quarter,) in db.execute(
        "SELECT DISTINCT quarter FROM previous.ptp_edits"
    ).fetchall():
        if quarter in parts:
            continue
        low, high = db.execute(
            "SELECT min(rowid), max(rowid) FROM previous.ptp_edits WHERE quarter=?",
            (quarter,),
        ).fetchone()
        for start in range(low, high + 1, BATCH):
            if cancelled():
                raise InterruptedError
            _copy_batch(
                db,
                "ptp_edits",
                """SELECT * FROM previous.ptp_edits NOT INDEXED WHERE rowid BETWEEN ? AND ?
                   AND quarter=?""",
                (start, start + BATCH - 1, quarter),
            )

    # The largest table is parsed only once. Reading the next batch also
    # gives foreground writes time to finish between commits.
    for period, paths in parts.items():
        for path in paths:
            added = 0
            for rows in batched(pair_rows(path, period), BATCH):
                if cancelled():
                    raise InterruptedError
                added += _insert_pairs(db, rows)
            if not added:
                raise ValueError("Empty practitioner table.")


def _build(db, parts, fees, cancelled):
    # Only unpublished CMS rows use NORMAL. The live switch has its own
    # connection with full durability, as do all user saves.
    db.execute("PRAGMA main.synchronous=NORMAL")
    # Checkpoint more often on this connection so the next foreground save
    # has less accumulated WAL data to flush.
    db.execute("PRAGMA wal_autocheckpoint=256")
    _create_tables(db)
    _build_pairs(db, parts, cancelled)
    for table, column, keys in (
        ("fee_schedule", "release", fees),
        ("unit_limits", "quarter", parts),
    ):
        for schema in ("previous", "staged"):
            if not keys and schema == "staged":
                continue
            source = f"{schema}.{table}"
            for (key,) in db.execute(
                f"SELECT DISTINCT {column} FROM {source}"
            ).fetchall():
                if schema == "previous" and key in keys:
                    continue
                offset = 0
                query = f"SELECT * FROM {source} WHERE {column}=? LIMIT ? OFFSET ?"
                while True:
                    if cancelled():
                        raise InterruptedError
                    if _copy_batch(db, table, query, (key, BATCH, offset)) < BATCH:
                        break
                    offset += BATCH


def _log_state(db):
    """Compare actual saved values, including edits which don't bump a case revision."""
    state = {}
    for (name,) in db.execute("SELECT name FROM sqlite_schema WHERE type='table'"):
        if name in REFERENCE_TABLES or name.startswith(
            ("medicare_new_", "medicare_old_", "sqlite_")
        ):
            continue
        quoted = name.replace('"', '""')
        order = " ORDER BY name" if name == "app_settings" else ""
        state[name] = db.execute(
            f'SELECT * FROM "{quoted}" NOT INDEXED{order}'
        ).fetchall()
    return state


def _prepare_cases(path, live, reviewer, periods, fees):
    """Run the engine on the exact snapshot in the backup, outside the live write lock."""
    with connect(path) as db:
        # This working copy is discarded even on success.
        db.execute("PRAGMA main.synchronous=OFF")
        db.execute("PRAGMA main.journal_mode=MEMORY")
        state = _log_state(db)
        selected = read_contract(db, reviewer.settings).fee_schedule_release
        prior = list(_confirmed(db, periods, fees))
        db.execute("ATTACH DATABASE ? AS live", (str(live),))
        for table in REFERENCE_TABLES:
            db.execute(
                f"CREATE TEMP VIEW {table} AS SELECT * FROM live.medicare_new_{table}"
            )
        if selected and selected != "SAMPLE":
            db.execute(
                "INSERT OR IGNORE INTO app_settings VALUES ('contract.fee_schedule_release',?)",
                (selected,),
            )
        _changes(db, prior)
        reviewer.refresh_references(db, periods, fees)
    return state


def _apply_cases(db):
    # Only draft/parked cases touched by refresh_references gained a revision.
    db.execute("""CREATE TEMP TABLE rechecked AS SELECT c.case_id
        FROM cases c JOIN prepared.cases p USING(case_id) WHERE c.revision!=p.revision""")
    for table in ("cases", "case_readings"):
        # table_info omits generated columns. Updating in place preserves receipts.
        columns = ",".join(
            r["name"]
            for r in db.execute(f"PRAGMA table_info({table})")
            if r["name"] != "case_id"
        )
        db.execute(f"""UPDATE main.{table} SET ({columns})=(
            SELECT {columns} FROM prepared.{table} p WHERE p.case_id={table}.case_id)
            WHERE case_id IN rechecked""")
    db.execute("DELETE FROM case_lines WHERE case_id IN rechecked")
    db.execute(
        "INSERT INTO case_lines SELECT * FROM prepared.case_lines WHERE case_id IN rechecked"
    )
    db.execute(
        "INSERT OR REPLACE INTO medicare_changes SELECT * FROM prepared.medicare_changes"
    )
    db.execute("""INSERT OR IGNORE INTO app_settings SELECT * FROM prepared.app_settings
        WHERE name='contract.fee_schedule_release'""")


def _publish(store, path, state, periods, metadata, cancelled):
    with connect(store.db) as db:
        db.execute("ATTACH DATABASE ? AS prepared", (str(path),))
        # Compare the log as a reader. SQLite's connection-local data_version
        # tells us if another writer committed before we acquired the lock.
        while not cancelled():
            version = db.execute("PRAGMA main.data_version").fetchone()[0]
            if _log_state(db) != state:
                return False
            db.execute("BEGIN IMMEDIATE")
            if db.execute("PRAGMA main.data_version").fetchone()[0] == version:
                break
            db.rollback()
        else:
            raise InterruptedError
        for table in REFERENCE_TABLES:
            db.execute(f"ALTER TABLE {table} RENAME TO medicare_old_{table}")
            db.execute(f"ALTER TABLE medicare_new_{table} RENAME TO {table}")
        _apply_cases(db)
        for period in periods:
            db.execute(
                "INSERT OR REPLACE INTO app_settings VALUES (?,?)",
                ("medicare.files." + period, json.dumps(metadata or [])),
            )
        if cancelled():
            raise InterruptedError
    return True


def _install(store, reviewer, stage, parts, fees, metadata, cancelled):
    periods = set(parts)
    path = stage.with_name("prepared.sqlite3")
    _cleanup(store)
    try:
        with connect(store.db) as db:
            db.execute("ATTACH DATABASE ? AS staged", (str(stage),))
            if not fees and not releases(db):
                raise FileNotFoundError("Supply a fee schedule.")
            # Take a consistent copy before adding working tables. Only archive
            # it once all the incoming files have passed validation.
            snapshot(store.db, path, temporary=True)
            db.execute("ATTACH DATABASE ? AS previous", (str(path),))
            _build(db, parts, fees, cancelled)
            db.execute("DETACH DATABASE previous")
            _counts(db, periods, fees)
            _verify_carried(db, periods, fees)
            while not cancelled():
                backup = store.backup("before", prepared=path)
                state = _prepare_cases(path, store.db, reviewer, periods, fees)
                if _publish(store, path, state, periods, metadata, cancelled):
                    return
                # A save won the race. Keep the finished CMS tables and refresh
                # the snapshot, including the backup, before trying the switch.
                backup.unlink()
                path.unlink()
                snapshot(store.db, path, temporary=True)
            raise InterruptedError
    finally:
        # A committed switch stays successful even if the disk is busy.
        # Startup and the next load both retry disposal of these names.
        try:
            _cleanup(store)
        except sqlite3.Error:
            pass


def load_local(
    store,
    reviewer=None,
    *,
    root=None,
    expected=None,
    published_fee=None,
    metadata=None,
    cancelled=lambda: False,
):
    root = root or store.home / "refdata"
    if reviewer is None:
        reviewer = Review(store.db, load_catalog(), load_settings(data=store.data))
    periods, fees = _inventory(root, expected, published_fee)
    if expected and (periods != {expected} or set(fees) != {cms.release_for(expected)}):
        raise ValueError("Wrong CMS quarter or release.")
    with (
        case_copy_lock(store.db),
        TemporaryDirectory(dir=store.home, prefix=WORK_PREFIX) as tmp,
    ):
        work = Path(tmp)
        stage = work / "tables.sqlite3"
        for release, source in fees.items():
            load_fee_schedule(_fee(source, release, work), stage, release)
        parts = {}
        for period in periods:
            pairs, limit = ncci_sources(root, period)
            _members(pairs, limit, period)
            parts[period] = pairs
            load_unit_limits(limit, stage, period)
        _install(store, reviewer, stage, parts, fees, metadata, cancelled)
    return sorted(periods)
