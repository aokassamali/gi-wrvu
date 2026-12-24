"""Local usage events. Only the writer thread touches this log during review."""

import errno
import json
import socket
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from functools import wraps
from threading import Lock
from urllib.error import HTTPError, URLError

from giwrvu import errors, usage
from giwrvu.engine.answers import CAPTIONS
from giwrvu.intake import MIGRATION, connect


def now():
    return datetime.now(UTC)


def stamp(when):
    return when.isoformat(timespec="microseconds")


def best_effort(function):
    @wraps(function)
    def attempt(self, *args, **kwargs):
        if self.disabled:
            return
        try:
            return function(self, *args, **kwargs)
        except Exception:  # noqa: BLE001 - never report the input or disrupt the app
            return

    return attempt


def error_type(exc):
    # urlopen wraps the socket exception. A response with an HTTP error
    # status is still a failure to investigate.
    if isinstance(exc, URLError) and not isinstance(exc, HTTPError):
        exc = exc.reason
    if isinstance(exc, TimeoutError):
        return "timeout"
    if isinstance(exc, (ConnectionError, socket.gaierror)) or (
        isinstance(exc, OSError)
        and exc.errno
        in {errno.ENETDOWN, errno.ENETUNREACH, errno.EHOSTUNREACH, errno.EHOSTDOWN}
    ):
        return "connection"
    if isinstance(exc, (OSError, sqlite3.Error)):
        return "storage"
    if isinstance(exc, ValueError):
        return "invalid"
    return "other"


def answer_key(operation, supplied, current):
    """Use the key on the rendered control, including a folded choice."""
    if operation not in CAPTIONS and operation not in {
        "always",
        "sp_always",
        "hospital_value",
    }:
        return None
    if supplied:
        return supplied if supplied in usage.QUESTIONS else None
    return {
        "screening": "screening",
        "reader_choice": "needs:readers_disagree",
        "reader_audit": "check:reader_audit",
        "hospital_value": "needs:manual_value",
        "context": "needs:procedure_type",
        "attempt": "check:attempted",
        "held_defaults": "check:default_held",
        "exam_choice": "needs:incomplete_exam",
        "incomplete": "needs:incomplete_exam",
        "comparison": "needs:unlisted",
    }.get(operation, current)


class UsageLog:
    def __init__(self, store, version, *, disabled=False):
        self.path = store.home / "logs/usage.sqlite3"
        self.database = store.db
        self.version = version
        self.disabled = disabled
        self.writer = ThreadPoolExecutor(max_workers=1, thread_name_prefix="usage")
        self.lock = Lock()
        self.cards = {}
        self.visible = set()
        self.initialized = False
        self.closed = False

    @contextmanager
    def _db(self):
        with connect(self.path) as db:
            if not self.initialized:
                db.executescript(MIGRATION.with_name("usage.sql").read_text())
                self.initialized = True
            yield db

    @best_effort
    def _store(self, function, *args):
        with self._db() as db:
            function(db, *args)

    def _submit(self, function, *args):
        self.writer.submit(self._store, function, *args)

    def wait(self):
        if not self.disabled and not self.closed:
            self.writer.submit(lambda: None).result()

    def close(self):
        self.writer.shutdown()
        self.closed = True

    @staticmethod
    def _prune(db, when):
        # One UTC day number for the whole log, including sent rows.
        day = when.date().toordinal()
        if db.execute("PRAGMA user_version").fetchone()[0] >= day:
            return
        cutoff = stamp(when - timedelta(days=90))
        db.execute("BEGIN IMMEDIATE")
        # The launcher and the app can both see the start of a new day.
        if db.execute("PRAGMA user_version").fetchone()[0] >= day:
            return
        db.execute("DELETE FROM events WHERE time<?", (cutoff,))
        db.execute("DELETE FROM timers WHERE time<?", (cutoff,))
        db.execute(f"PRAGMA user_version={day}")

    def _write(self, db, when, event, fields, case_id):
        ref = None
        if event in usage.CASE_EVENTS:
            # Numeric case IDs only select an existing receipt. They never
            # enter the event, even if the case disappears while work is queued.
            with connect(self.database, read_only=True) as source:
                row = source.execute(
                    "SELECT reference FROM feedback_receipts WHERE case_id=?",
                    (case_id,),
                ).fetchone()
            # Deletion can finish before this worker catches up. Keep the
            # activity anonymous, just as for entries already in the log.
            ref = row[0] if row else None
            if event == "case_confirmed":
                started = db.execute(
                    "SELECT time FROM timers WHERE reference=?", (ref,)
                ).fetchone()
                if started:
                    elapsed = when - datetime.fromisoformat(started[0])
                    seconds = max(0, elapsed.total_seconds())
                    fields = {
                        "seconds": min(usage.LIMIT, round(seconds, 3)),
                        "capped": seconds > usage.LIMIT,
                    }
        payload = {
            "event": event,
            "time": stamp(when),
            "version": self.version,
            **fields,
        }
        usage.validate(dict(payload, case=ref) if ref else payload)
        self._prune(db, when)
        db.execute(
            "INSERT INTO events(time,reference,payload) VALUES(?,?,?)",
            (payload["time"], ref, json.dumps(payload)),
        )
        if event == "case_confirmed":
            db.execute("DELETE FROM timers WHERE reference=?", (ref,))

    @best_effort
    def error(self, page, exc):
        # Drop the exception (including its locals) before queueing anything.
        details = errors.details(exc)
        if page in {"Update", "Sharing", "Give feedback"} and error_type(exc) in {
            "connection",
            "timeout",
        }:
            return details
        self._submit(self._error, now(), page, details)
        return details

    @best_effort
    def browser(self, page, script, line):
        self._submit(self._error, now(), page, {"script": script, "line": line})

    def _error(self, db, when, page, details):
        item = dict(
            event="app_error",
            page=page,
            version=self.version,
            time=stamp(when),
            count=1,
            **details,
        )
        usage.validate(item)
        self._prune(db, when)
        if not db.in_transaction:
            db.execute("BEGIN IMMEDIATE")
        day = when.date().isoformat()
        place = json.dumps([self.version, page, errors.place(details)])
        previous = db.execute(
            """SELECT id,payload FROM error_groups JOIN events ON event_id=id
               WHERE day=? AND place=?""",
            (day, place),
        ).fetchone()
        if previous:
            # Never fold pre-consent occurrences into a new agreement.
            boundary = db.execute("SELECT after_id FROM error_start").fetchone()
            if not boundary or previous["id"] > boundary[0]:
                item = json.loads(previous["payload"])
                item["count"] += 1
                usage.validate(item)
                db.execute(
                    "UPDATE events SET payload=?, sent=0 WHERE id=?",
                    (json.dumps(item), previous["id"]),
                )
                return
        elif (
            db.execute(
                "SELECT count(*) FROM error_groups WHERE day=?", (day,)
            ).fetchone()[0]
            >= 50
        ):
            return
        key = db.execute(
            "INSERT INTO events(time,payload) VALUES(?,?)",
            (item["time"], json.dumps(item)),
        ).lastrowid
        db.execute(
            "INSERT OR REPLACE INTO error_groups VALUES(?,?,?)", (day, place, key)
        )

    @best_effort
    def emit(self, event, **fields):
        if (
            event == "app_error"
            or event in usage.CASE_EVENTS
            or set(fields) & {"time", "version", "case"}
        ):
            return
        self._submit(self._write, now(), event, fields, None)

    @best_effort
    def case(self, case_id, event, **fields):
        if type(case_id) is not int or case_id <= 0:
            return
        if event == "case_confirmed" and fields:
            return
        if event not in usage.CASE_EVENTS or set(fields) & {
            "time",
            "version",
            "case",
            "capped",
        }:
            return
        self._submit(self._write, now(), event, fields, case_id)

    @best_effort
    def outcome(self, event, exc=None, *, report=True):
        if exc is None:
            self.emit(event, worked=True)
        else:
            self.emit(event, worked=False, error=error_type(exc))
            if report:
                self.error(
                    {
                        "backup": "Backup",
                        "sharing": "Sharing",
                        "update": "Update",
                        "medicare_load": "Medicare files",
                    }[event],
                    exc,
                )

    @staticmethod
    def _start(db, ref, when):
        db.execute(
            "INSERT OR IGNORE INTO timers(reference,time) VALUES (?,?)",
            (ref, stamp(when)),
        )

    @best_effort
    def review(self, cards, opened):
        # Remember the collapsed cards so the browser can report a later open.
        with self.lock:
            for card in cards:
                key = card["id"]
                ref = card["reference"]
                if (
                    not ref
                    or not usage.REFERENCE.fullmatch(ref)
                    or card["status"] == "confirmed"
                ):
                    self.cards.pop(key, None)
                    continue
                first = card["questions"][0]["key"] if card["questions"] else None
                notices = {item["key"] for item in card["notices"]}
                self.cards[key] = (card["revision"], first, notices, ref)
        if opened:
            self.shown(opened)

    @best_effort
    def shown(self, key, notice=""):
        with self.lock:
            if key not in self.cards:
                return
            revision, question, notices, ref = self.cards[key]
            if notice:
                if notice not in notices:
                    return
                question = notice
            # Ready cases have no question but still need a timer when opened.
            self._submit(self._start, ref, now())
            if not question or (key, revision, question) in self.visible:
                return
            self.visible.add((key, revision, question))
        self.case(key, "question_shown", question=question)

    @best_effort
    def question(self, key, operation, supplied):
        with self.lock:
            current = self.cards[key][1] if key in self.cards else None
        return answer_key(operation, supplied, current)

    @best_effort
    def changed(self, key, operation, question, skipped, confirmed):
        if operation == "reader_audit":
            self.case(key, "audit_skipped" if skipped else "audit_answered")
        if question and not skipped:
            action = (
                "question_changed"
                if operation == "change_answer"
                else "question_answered"
            )
            self.case(key, action, question=question)
        if confirmed:
            self.case(key, "case_confirmed")
        elif operation == "later":
            self.case(key, "case_parked")
        elif not question and operation not in {"resume", "reader_audit"}:
            self.case(key, "case_edited")

    @best_effort
    def forget(self, key):
        with self.lock:
            self.cards.pop(key, None)
            self.visible = {r for r in self.visible if r[0] != key}
        self._submit(self._unlink)

    def _unlink(self, db):
        # Also recover a deletion interrupted by a shutdown or a failed write.
        with connect(self.database, read_only=True) as source:
            existing = {
                row[0]
                for row in source.execute("SELECT reference FROM feedback_receipts")
            }
        refs = db.execute("""SELECT reference FROM events WHERE NOT sent AND reference IS NOT NULL
                           UNION SELECT reference FROM timers""").fetchall()
        missing = [(ref,) for (ref,) in refs if ref not in existing]
        db.executemany(
            "UPDATE events SET reference=NULL WHERE NOT sent AND reference=?", missing
        )
        db.executemany("DELETE FROM timers WHERE reference=?", missing)

    @best_effort
    def begin_delivery(self, since):
        # Use the same ordered writer as the events. The clock can be set
        # back between an earlier event and agreeing to share future ones.
        self._submit(self._boundary, since)

    @best_effort
    def begin_errors(self, since):
        self._submit(self._boundary, since, "error_start")

    @staticmethod
    def _boundary(db, since, table="delivery_start"):
        db.execute(f"DELETE FROM {table}")
        db.execute(
            f"INSERT INTO {table} SELECT ?, coalesce(max(id), 0) FROM events",
            (since,),
        )

    def pending(self, since, errors_since=None, *, errors_only=False):
        if self.disabled or not since:
            return []
        self.wait()
        with self._db() as db:
            self._prune(db, now())
            if not errors_only:
                self._unlink(db)
            boundary = db.execute(
                "SELECT after_id FROM delivery_start WHERE time=?", (since,)
            ).fetchone()
            if boundary is None:
                # If the log was lost, the old boundary cannot be proved.
                # Leave anything already here local and resume with new entries.
                self._boundary(db, since)
            error_boundary = None
            if errors_since:
                error_boundary = db.execute(
                    "SELECT after_id FROM error_start WHERE time=?", (errors_since,)
                ).fetchone()
                if error_boundary is None:
                    self._boundary(db, errors_since, "error_start")
            if boundary is None or (errors_only and not error_boundary):
                return []
            rows = db.execute(
                "SELECT * FROM events WHERE sent=0 AND time>=? AND id>? "
                + (
                    "AND id IN (SELECT event_id FROM error_groups) "
                    if errors_only
                    else ""
                )
                + "ORDER BY id",
                (max(since, stamp(now() - timedelta(days=90))), boundary[0]),
            )
            result = []
            for row in rows:
                try:
                    item = json.loads(row["payload"])
                    if not isinstance(item, dict) or "case" in item:
                        continue
                    if row["reference"] is not None:
                        item["case"] = row["reference"]
                    usage.validate(item)
                except (ValueError, TypeError):
                    continue
                if item["event"] == "app_error":
                    if (
                        not error_boundary
                        or row["id"] <= error_boundary[0]
                        or row["time"] < errors_since
                    ):
                        continue
                elif errors_only:
                    continue
                if item["time"] == row["time"]:
                    result.append((row["id"], item))
            return result

    @best_effort
    def claim_errors(self):
        """Limit attempts across scheduled sends, manual retries and restarts."""
        with self._db() as db:
            when = now()
            return (
                db.execute(
                    """INSERT INTO error_attempt VALUES(1,?) ON CONFLICT(id)
                   DO UPDATE SET time=excluded.time WHERE time<=?""",
                    (stamp(when), stamp(when - timedelta(minutes=10))),
                ).rowcount
                == 1
            )

    @best_effort
    def delivered(self, rows):
        if rows:
            with self._db() as db:
                db.executemany(
                    """UPDATE events SET sent=1 WHERE id=? AND reference IS ?
                       AND (? IS NULL OR json_extract(payload,'$.count')=?)""",
                    [
                        (key, event.get("case"), event.get("count"), event.get("count"))
                        for key, event in rows
                    ],
                )
