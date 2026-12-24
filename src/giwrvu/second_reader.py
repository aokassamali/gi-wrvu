"""Serialize local inference off the HTTP thread. Queue case keys, never clinical text."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event, Thread
from time import perf_counter

from giwrvu import labels
from giwrvu.catalog import CONTEXTS
from giwrvu.extract.local_reader import LocalReader, Protocol, fingerprint, model_file
from giwrvu.intake import connect
from giwrvu.privacy import identifiers


def settings(db):
    return dict(
        db.execute("SELECT name,value FROM app_settings WHERE name LIKE 'reader.%'")
    )


def configure(db, folder):
    folder = folder.strip()
    if folder:
        path = Path(folder).expanduser()
        if (
            not path.is_absolute()
            or folder.startswith(("//", "\\\\"))
            or "\0" in folder
        ):
            raise ValueError("Enter an absolute local folder or leave it empty.")
        folder = str(path)
    db.execute("DELETE FROM app_settings WHERE name LIKE 'reader.%'")
    if folder:
        db.execute("INSERT INTO app_settings VALUES ('reader.folder',?)", (folder,))


def _save_hash(database, folder, digest):
    with connect(database) as db:
        db.execute("BEGIN IMMEDIATE")
        if settings(db).get("reader.folder") == folder:
            db.execute(
                "INSERT OR REPLACE INTO app_settings VALUES ('reader.sha256',?)",
                (digest,),
            )


def _masked(text):
    chars = list(text)
    for f in identifiers(text):
        chars[f.start : f.end] = "#" * (f.end - f.start)
    return "".join(chars)


class BackgroundReader:
    def __init__(self, database, root, catalog, reader=None, timeout=25):
        self.database = database
        self.root = root
        self.catalog = catalog
        self.injected = reader
        self.timeout = timeout
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="reading")
        self.local = None
        self.identity = None
        self.stopped = False
        self.reading_done = None
        self.required_hash = None
        self.measure = None
        self.usage_log = None
        # A local server restart must not leave an unconfirmable draft.
        self._recover()

    def _recover(self):
        with connect(self.database) as db:
            db.execute(
                "UPDATE case_readings SET reader_state='unavailable' WHERE reader_state='pending'"
            )

    def _unload(self):
        if self.local:
            self.local.close()
            self.local = None
            self.identity = None

    def reload(self):
        self.executor.submit(self._refresh).add_done_callback(self._failure)

    def _failure(self, future):
        if (
            self.usage_log
            and not self.stopped
            and not future.cancelled()
            and (exc := future.exception())
        ):
            self.usage_log.error("Reader", exc)

    def _refresh(self):
        self._unload()
        with connect(self.database) as db:
            folder = settings(db).get("reader.folder")
        if path := model_file(folder):
            _save_hash(self.database, folder, fingerprint(path))

    def enqueue(self, ids):
        with connect(self.database) as db:
            folder = settings(db).get("reader.folder")
            if not self.injected and not model_file(folder):
                if self.usage_log:
                    for key in ids:
                        self.usage_log.case(key, "reader_unavailable", seconds=0)
                return
            active = []
            for key in ids:
                cursor = db.execute(
                    """UPDATE case_readings SET reader_state='pending'
                    WHERE case_id=? AND reader_state='unavailable'
                    AND EXISTS(SELECT 1 FROM cases WHERE case_id=? AND family IS NOT NULL AND status!='confirmed')""",
                    (key, key),
                )
                if cursor.rowcount:
                    active.append(key)
        for key in active:
            self.executor.submit(self._read, key, folder).add_done_callback(
                self._failure
            )

    def _reader(self, folder):
        if self.injected:
            return self.injected
        path = model_file(folder)
        if not path:
            return None
        stat = path.stat()
        identity = (path, stat.st_ino, stat.st_size, stat.st_mtime_ns)
        if self.identity != identity or self.local.process.poll() is not None:
            self._unload()
            if self.required_hash and fingerprint(path) != self.required_hash:
                return None
            if self.stopped:
                return None
            self.local = LocalReader(
                path,
                Protocol(self.catalog, self.root),
                timeout=self.timeout,
                cancelled=lambda: self.stopped,
            )
            self.identity = identity
            _save_hash(self.database, folder, self.local.version)
        return self.local

    def _predict(self, reader, text, context):
        # A timed-out response has no access to SQLite, even if it arrives later.
        results = []
        done = self.reading_done = Event()

        def read():
            try:
                results.append((reader.read(_masked(text), context), False))
            except Exception as exc:  # noqa: BLE001 - exception messages may include note text
                if self.usage_log and not self.stopped and not done.is_set():
                    self.usage_log.error("Reader", exc)
                results.append((None, isinstance(exc, TimeoutError)))
            finally:
                done.set()

        if self.stopped:
            return None, False
        Thread(target=read, daemon=True).start()
        if not done.wait(self.timeout):
            done.set()
            if self.usage_log and not self.stopped:
                self.usage_log.error("Reader", TimeoutError())
            self._unload()
            return None, True
        return results[0] if results else (None, False)

    def _read(self, key, folder):
        start = perf_counter()
        outcome = "reader_unavailable"
        details = {}
        row = None
        try:
            if self.stopped:
                return
            with connect(self.database) as db:
                row = db.execute(
                    "SELECT family,raw_text FROM cases WHERE case_id=?", (key,)
                ).fetchone()
                if (
                    not row
                    or row["family"] not in CONTEXTS
                    or settings(db).get("reader.folder") != folder
                ):
                    return
            reader = self._reader(folder)
            if not reader or self.stopped:
                return
            start = perf_counter()
            answer, timed_out = self._predict(reader, row["raw_text"], row["family"])
            if self.stopped:
                return
            if timed_out:
                outcome = "reader_timeout"
            if self.measure:
                self.measure("reading" if answer else "timeout", perf_counter() - start)
            with connect(self.database) as db:
                if (
                    not self.stopped
                    and settings(db).get("reader.folder") == folder
                    and (record := labels.get(db, key))
                    and record["reader_state"] == "pending"
                ):
                    labels.receive(
                        db,
                        key,
                        answer,
                        reader.version,
                        self.catalog,
                        expected=tuple(row),
                    )
                    if (
                        self.usage_log
                        and (saved := labels.get(db, key))
                        and saved["reader_state"] in {"agreed", "disagreed"}
                    ):
                        outcome = "reader_finished"
                        details["agreed"] = saved["reader_state"] == "agreed"
        except Exception as exc:  # noqa: BLE001 - never log sensitive inference or database errors
            if self.usage_log and not self.stopped:
                self.usage_log.error("Reader", exc)
            self._unload()
        finally:
            if self.usage_log:
                self.usage_log.case(
                    key, outcome, seconds=round(perf_counter() - start, 3), **details
                )
            if row:
                self._clear_pending(key, row)

    def _clear_pending(self, key, row):
        # An edit can queue a new reading under the same case number.
        with connect(self.database) as db:
            db.execute(
                """UPDATE case_readings SET reader_state='unavailable'
                              WHERE case_id=? AND reader_state='pending'
                              AND EXISTS (SELECT 1 FROM cases WHERE case_id=?
                                          AND family IS ? AND raw_text=?)""",
                (key, key, *row),
            )

    def drain(self):
        self.executor.submit(lambda: None).result()

    def cancel(self):
        self.stopped = True
        if self.reading_done:
            self.reading_done.set()

    def close(self):
        self.cancel()
        self.executor.shutdown(cancel_futures=True)
        self._unload()
        self._recover()
