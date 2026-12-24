"""Local desktop data, consistent snapshots and reversible replacements."""

import fcntl
import json
import re
import shutil
import sqlite3
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile

from giwrvu.engine.choices import ReviewError
from giwrvu.extract.local_reader import fingerprint
from giwrvu.intake import MIGRATION, connect, initialize
from giwrvu.refdata.ncci import history_index
from giwrvu.settings import pin_date_precision

DEFAULT_HOME = Path.home() / "Library/Application Support/GI Log"
DATABASE = "giwrvu.sqlite3"
ATTACHMENT = re.compile(r"files/[0-9a-f]{32}\.(?:jpg|jpeg|pdf|png)")
BACKUP = re.compile(r"(?:daily|manual|before|update)-[0-9T-]+\.zip")
REFERENCE_TABLES = ("fee_schedule", "ptp_edits", "unit_limits")
WORK_PREFIX = "medicare-work-"


@contextmanager
def case_copy_lock(database, *, deleting=False):
    """Exclude deletion until all temporary copies of the case log are gone."""
    # Keep this separate from SQLite locks. Ordinary saves and pages never
    # need it, and the OS releases it if the app exits unexpectedly.
    with Path(database).with_suffix(".lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | (fcntl.LOCK_NB if deleting else 0))
        except BlockingIOError as exc:
            raise ReviewError("The log is busy. Try again in a minute.") from exc
        yield


def atomic(path, data):
    part = path.with_suffix(path.suffix + ".new")
    part.write_text(data, encoding="utf-8")
    part.chmod(0o600)
    part.replace(path)


def validate(path):
    with connect(path, read_only=True) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        tables = {
            r[0]
            for r in db.execute("SELECT name FROM sqlite_schema WHERE type='table'")
        }
        if (
            not {"cases", "case_lines", "sites", "app_settings"} <= tables
            or db.execute("PRAGMA quick_check").fetchone()[0] != "ok"
            or db.execute("PRAGMA foreign_key_check").fetchone()
        ):
            raise ValueError("This backup is damaged or incomplete.")


def migrate(path):
    new_log = initialize(path)
    with connect(path) as db:
        pin_date_precision(db, new_log, path.parent)
        for script in ("001_fee_schedule.sql", "002_ncci.sql", "medicare.sql"):
            db.executescript(MIGRATION.with_name(script).read_text())
        if not history_index(db):
            db.executescript(MIGRATION.with_name("003_ptp_history.sql").read_text())
        # A pinned reader (including a backup) can coexist with case saves.
        db.execute("PRAGMA journal_mode=WAL")


def discard_reference_tables(path, *, temporary=False):
    """Only these six private working names can ever hold discarded CMS rows."""
    with connect(path) as db:
        names = {
            r[0]
            for r in db.execute("SELECT name FROM sqlite_schema WHERE type='table'")
        }
        if temporary:
            # A retry copied both sets of tables. Do not force that entire
            # disposable file to disk while removing the unpublished set.
            db.execute("PRAGMA main.synchronous=OFF")
        db.execute("PRAGMA main.secure_delete=OFF")
        discarded = False
        for prefix in ("medicare_new_", "medicare_old_"):
            for table in REFERENCE_TABLES:
                name = prefix + table
                if name in names:
                    db.execute(f"DROP TABLE {name}")
                    discarded = True
        return discarded


def snapshot(database, output, *, temporary=False):
    with (
        connect(database, read_only=True) as source,
        closing(sqlite3.connect(output)) as copy,
    ):
        source.execute("BEGIN")
        source.execute("SELECT 1 FROM sqlite_schema LIMIT 1").fetchone()
        if temporary:
            # A large sync on the disposable working copy stalls unrelated saves.
            copy.execute("PRAGMA synchronous=OFF")
        source.backup(copy)
        copy.execute("PRAGMA journal_mode=DELETE")
    if discard_reference_tables(output, temporary=temporary):
        # A backup taken mid-import must not carry a second set of CMS files.
        with connect(output) as db:
            if temporary:
                db.execute("PRAGMA synchronous=OFF")
            db.execute("VACUUM")
    validate(output)


class Store:
    def __init__(self, home=DEFAULT_HOME, *, demo=False):
        self.home = Path(home).absolute()
        self.data = self.home / ("demo" if demo else "data")
        self.db = self.data / ("demo.sqlite3" if demo else DATABASE)
        self.spare = self.home / "previous-data"
        self.usage = None

    def prepare(self):
        self.home.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.home.chmod(0o700)
        if self.spare.exists() and not self.data.exists():
            self.spare.rename(self.data)
        for directory in ("backups", "logs", "models", "exports", "refdata"):
            (self.home / directory).mkdir(mode=0o700, exist_ok=True)
        migrate(self.db)
        discard_reference_tables(self.db)
        for path in self.home.glob(WORK_PREFIX + "*"):
            if path.is_dir() and not path.is_symlink():
                shutil.rmtree(path)

    def backups(self):
        return sorted(
            (
                p
                for p in (self.home / "backups").glob("*.zip")
                if BACKUP.fullmatch(p.name) and not p.is_symlink()
            ),
            key=lambda p: p.stat().st_mtime_ns,
            reverse=True,
        )

    def daily(self, day=None):
        day = day or datetime.now(UTC).astimezone().date()
        path = self.home / "backups" / f"daily-{day}.zip"
        if not path.exists():
            self.backup("daily", day)
        for old in sorted(path.parent.glob("daily-????-??-??.zip"), reverse=True)[14:]:
            old.unlink()
        return path

    def backup(self, kind="manual", day=None, *, prepared=None):
        try:
            path = self._backup(kind, day, prepared=prepared)
        except Exception as exc:
            if self.usage:
                self.usage.outcome("backup", exc)
            raise
        if self.usage:
            self.usage.outcome("backup")
        return path

    def _backup(self, kind, day, *, prepared=None):
        if kind not in ("daily", "manual", "move", "before", "update"):
            raise ValueError("Unknown snapshot type.")
        stamp = (
            day.isoformat()
            if day
            else datetime.now(UTC).astimezone().strftime("%Y-%m-%dT%H%M%S%f")
        )
        dest = (
            self.home
            / ("exports" if kind == "move" else "backups")
            / f"{kind}-{stamp}.zip"
        )
        with TemporaryDirectory(
            dir=self.home, prefix=WORK_PREFIX if prepared else None
        ) as temp:
            stage = Path(temp)
            if prepared is None:
                prepared = stage / DATABASE
                snapshot(self.db, prepared, temporary=True)
            files = {DATABASE: prepared}
            config = self.data / "settings.toml"
            if config.is_file() and not config.is_symlink():
                files[config.name] = config
            folder = self.data / "files"
            if folder.is_symlink():
                raise ValueError("Use a local attachment folder.")
            if folder.exists():
                for item in folder.iterdir():
                    name = "files/" + item.name
                    if ATTACHMENT.fullmatch(name) and not item.is_symlink():
                        files[name] = item
            with ZipFile(stage / "archive", "x", ZIP_DEFLATED, compresslevel=1) as z:
                for name, src in files.items():
                    z.write(src, name)
                z.writestr(
                    "manifest.json",
                    json.dumps({k: fingerprint(v) for k, v in files.items()}),
                )
            (stage / "archive").replace(dest)
        return dest

    def restore(self, archive, *, move=False, rollback=False):
        """Run with the server stopped. Stage, validate and migrate before the swap."""
        with TemporaryDirectory(dir=self.home) as temp:
            stage = Path(temp) / "incoming"
            stage.mkdir()
            with ZipFile(archive) as z:
                names = set(z.namelist())
                if (
                    len(names) != len(z.namelist())
                    or not {"manifest.json", DATABASE} <= names
                    or z.getinfo("manifest.json").file_size > 4_000_000
                    or sum(f.file_size for f in z.infolist())
                    > shutil.disk_usage(self.home).free
                    or any(
                        k not in (DATABASE, "manifest.json", "settings.toml")
                        and not ATTACHMENT.fullmatch(k)
                        for k in names
                    )
                ):
                    raise ValueError("Invalid backup contents.")
                hashes = json.loads(z.read("manifest.json"))
                if set(hashes) != names - {"manifest.json"}:
                    raise ValueError("Incomplete backup.")
                for name, digest in hashes.items():
                    target = stage / name
                    target.parent.mkdir(exist_ok=True)
                    with z.open(name) as src, target.open("xb") as out:
                        shutil.copyfileobj(src, out)
                    if fingerprint(target) != digest:
                        raise ValueError("Damaged backup.")
            path = stage / DATABASE
            validate(path)
            if not rollback:
                migrate(path)
            if move:
                with connect(path) as db:
                    db.execute(
                        "DELETE FROM app_settings WHERE name IN ('reader.folder','reader.sha256')"
                    )
            validate(path)
            if not rollback:
                self.backup("before")
            if self.spare.exists():
                shutil.rmtree(self.spare)
            # A replacement log requires fresh consent, even on the same Mac.
            (self.home / "sharing-enabled").unlink(missing_ok=True)
            (self.home / "sharing-usage").unlink(missing_ok=True)
            (self.home / "sharing-errors").unlink(missing_ok=True)
            self.data.rename(self.spare)
            try:
                stage.rename(self.data)
            except BaseException:
                self.spare.rename(self.data)
                raise
            shutil.rmtree(self.spare)
