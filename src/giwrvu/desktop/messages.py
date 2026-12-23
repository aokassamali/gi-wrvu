"""One encrypted message per delivery. Feedback never scans the case sharing queue."""

import json
import re
import sqlite3
from datetime import UTC, datetime
from threading import Lock, Thread
from uuid import uuid4

from giwrvu.desktop import sharing
from giwrvu.desktop.updates import TAG
from giwrvu.intake import connect
from giwrvu.privacy import identifiers

PAGES = {
    "Add cases",
    "Review",
    "Month",
    "Visits",
    "Credentials",
    "Guide",
    "Help",
    "Settings",
    "Recalculate past months",
    "Accuracy",
    "Setup",
    "Update",
    "Sharing",
    "Give feedback",
    "Reopening",
    "Other",
}
MAX_TEXT = 2000
REFERENCE = re.compile("[a-f0-9]{32}")
GROUPS = ("Done", "Not done", "Planned", "History")


def page_name(page):
    return page if page in PAGES else "Other"


def now():
    return datetime.now(UTC).isoformat(timespec="seconds")


def valid_text(text, limit):
    return isinstance(text, str) and 0 < len(text) <= limit and bool(text.strip())


def check_attachment(case):
    required = {"reference", "text", "first_reading"}
    if (
        not isinstance(case, dict)
        or set(case) not in (required, required | {"second_reading"})
        or not isinstance(case["reference"], str)
        or not REFERENCE.fullmatch(case["reference"])
        or not valid_text(case["text"], 100_000)
        or identifiers(case["text"])
    ):
        raise ValueError
    for field in ("first_reading", "second_reading"):
        if field not in case:
            continue
        reading = case[field]
        if not isinstance(reading, dict) or reading.keys() != set(GROUPS):
            raise ValueError
        for actions in reading.values():
            if not isinstance(actions, list) or len(actions) > 256:
                raise ValueError
            for action in actions:
                if not isinstance(action, str) or not re.fullmatch(
                    "[a-z][a-z0-9_]{0,99}", action
                ):
                    raise ValueError


def validate(message):
    """Validate the wire format. Only possible names in the message can be cleared."""
    if (
        not isinstance(message, dict)
        or set(message)
        != {
            "kind",
            "schema",
            "id",
            "created_at",
            "page",
            "version",
            "text",
            "attachment",
        }
        or message["kind"] != "feedback"
        or type(message["schema"]) is not int
        or message["schema"] != 1
        or not isinstance(message["id"], str)
        or not REFERENCE.fullmatch(message["id"])
        or not isinstance(message["page"], str)
        or message["page"] not in PAGES
        or not valid_text(message["version"], 64)
        or not TAG.fullmatch(message["version"])
        or not valid_text(message["created_at"], 25)
        or not valid_text(message["text"], MAX_TEXT)
        or any(hit.kind != "Possible name" for hit in identifiers(message["text"]))
    ):
        raise ValueError
    stamp = datetime.fromisoformat(message["created_at"])
    if stamp.astimezone(UTC).isoformat(timespec="seconds") != message["created_at"]:
        raise ValueError
    if message["attachment"] is not None:
        if message["page"] != "Review":
            raise ValueError
        check_attachment(message["attachment"])


def attachment(database, reference):
    """Select only the requested note and original readings, including for drafts."""
    with connect(database, read_only=True) as db:
        row = db.execute(
            """
            SELECT reference, raw_text, first_reading, second_reading
            FROM feedback_receipts JOIN case_readings USING(case_id)
            JOIN cases USING(case_id) WHERE reference=?""",
            (reference,),
        ).fetchone()
    if not row:
        raise ValueError
    case = {"reference": row["reference"], "text": row["raw_text"]}
    for field in ("first_reading", "second_reading"):
        if row[field] is not None:
            reading = json.loads(row[field])
            # Older snapshots can omit empty groups.
            if not isinstance(reading, dict) or "Done" not in reading:
                raise ValueError
            case[field] = {key: [] for key in GROUPS} | reading
    check_attachment(case)
    return case


class Outbox:
    def __init__(self, database, *, disabled):
        self.database = database
        self.disabled = disabled
        self.needs_token = False
        self.delivery = Lock()
        self.start_lock = Lock()
        self.thread = None
        self.next_pass = None

    def history(self):
        if self.disabled:
            return []
        with connect(self.database, read_only=True) as db:
            return [
                dict(
                    row,
                    date=datetime.fromisoformat(row["created_at"]).astimezone().date(),
                )
                for row in db.execute("""
                    SELECT id, created_at, page, text, attachment IS NOT NULL AS attached, sent_at
                    FROM feedback_messages ORDER BY created_at DESC, rowid DESC""")
            ]

    def submit(self, page, version, text, case):
        if self.disabled:
            raise ValueError
        key = uuid4().hex
        with connect(self.database) as db:
            if case:
                # The case could have been deleted after the form was checked.
                db.execute("BEGIN IMMEDIATE")
                if not db.execute(
                    "SELECT 1 FROM feedback_receipts WHERE reference=?",
                    (case["reference"],),
                ).fetchone():
                    raise ValueError
            db.execute(
                """INSERT INTO feedback_messages(id,created_at,page,version,text,attachment)
                        VALUES (?,?,?,?,?,?)""",
                (key, now(), page, version, text, json.dumps(case) if case else None),
            )
        # Commit before touching the Keychain. Only wait for this message.
        self._deliver(key)
        self.start(exclude=key)
        return key

    def delete(self, key):
        with self.delivery, connect(self.database) as db:
            db.execute(
                "DELETE FROM feedback_messages WHERE id=? AND sent_at IS NULL", (key,)
            )

    def receipt(self, key):
        with connect(self.database, read_only=True) as db:
            row = db.execute(
                "SELECT sent_at FROM feedback_messages WHERE id=?", (key,)
            ).fetchone()
        if row:
            return (
                "sent" if row["sent_at"] else "setup" if self.needs_token else "waiting"
            )

    @property
    def busy(self):
        return self.thread is not None

    def start(self, *, exclude=""):
        if self.disabled:
            return
        with self.start_lock:
            # A token can be replaced during a slow lookup. Remember the trigger
            # and let the same worker recheck the queue after the current pass.
            self.next_pass = exclude
            if not self.busy:
                self.thread = Thread(target=self._retry, daemon=True)
                self.thread.start()

    def wait(self):
        thread = self.thread
        if thread:
            thread.join(timeout=5)

    def _retry(self):
        while True:
            with self.start_lock:
                if self.next_pass is None:
                    self.thread = None
                    return
                exclude, self.next_pass = self.next_pass, None
            try:
                with connect(self.database, read_only=True) as db:
                    waiting = db.execute(
                        "SELECT id FROM feedback_messages WHERE sent_at IS NULL AND id!=? ORDER BY rowid",
                        (exclude,),
                    ).fetchall()
                for row in waiting:
                    self._deliver(row["id"])
                    if self.needs_token:
                        break
            except sqlite3.Error:
                # The log may be closing. Unsent entries remain queued.
                continue

    def _still_attached(self, key):
        with connect(self.database, read_only=True) as db:
            return bool(
                db.execute(
                    "SELECT 1 FROM feedback_messages WHERE id=? AND attachment IS NOT NULL",
                    (key,),
                ).fetchone()
            )

    def _deliver(self, key):
        # Serialize foreground sends and retries. Never hold a SQLite transaction during upload.
        with self.delivery:
            with connect(self.database, read_only=True) as db:
                row = db.execute(
                    """
                    SELECT id, created_at, page, version, text, attachment
                    FROM feedback_messages WHERE id=? AND sent_at IS NULL""",
                    (key,),
                ).fetchone()
            if not row:
                return
            try:
                message = dict(row, kind="feedback", schema=1)
                if row["attachment"]:
                    message["attachment"] = json.loads(row["attachment"])
                validate(message)
                sealed = sharing.seal(json.dumps(message).encode())
                if row["attachment"]:
                    sharing.upload(sealed, current=lambda: self._still_attached(key))
                else:
                    sharing.upload(sealed)
                self.needs_token = False
                with connect(self.database) as db:
                    db.execute(
                        "UPDATE feedback_messages SET sent_at=? WHERE id=?",
                        (now(), key),
                    )
            except Exception as exc:  # noqa: BLE001 - No provider or Keychain errors in diagnostics.
                self.needs_token = isinstance(exc, sharing.MissingToken)
