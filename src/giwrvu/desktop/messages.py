"""One encrypted message per delivery. Feedback never scans the case sharing queue."""

import json
import re
from datetime import UTC, datetime, timedelta
from threading import Lock
from uuid import uuid4

from giwrvu import errors, usage
from giwrvu.desktop import sharing
from giwrvu.desktop.delivery import Delivery
from giwrvu.desktop.updates import TAG
from giwrvu.intake import connect
from giwrvu.privacy import identifiers

PAGES = usage.PAGES | {"Reopening", "Reader", "Other"}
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
        or set(message) - {"technical"}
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
    if "technical" in message:
        errors.validate(message["technical"])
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
    def __init__(self, database, *, disabled, usage=None, delivery=None):
        self.database = database
        self.disabled = disabled
        self.usage = usage
        self.delivery = delivery or Delivery()
        self.lock = Lock()
        self.sending = None

    @staticmethod
    def cutoff():
        return (datetime.fromisoformat(now()) - timedelta(days=3)).isoformat()

    def overdue(self):
        if self.disabled:
            return False
        with connect(self.database, read_only=True) as db:
            return bool(
                db.execute(
                    "SELECT 1 FROM feedback_messages WHERE sent_at IS NULL AND created_at<=? LIMIT 1",
                    (self.cutoff(),),
                ).fetchone()
            )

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

    def submit(self, page, version, text, case, technical=None):
        if self.disabled:
            raise ValueError
        key = uuid4().hex
        created = now()
        message = {
            "kind": "feedback",
            "schema": 1,
            "id": key,
            "created_at": created,
            "page": page,
            "version": version,
            "text": text,
            "attachment": case,
        }
        if technical is not None:
            message["technical"] = technical
        validate(message)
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
                """INSERT INTO feedback_messages(id,created_at,page,version,text,attachment,technical)
                        VALUES (?,?,?,?,?,?,?)""",
                (
                    key,
                    created,
                    page,
                    version,
                    text,
                    json.dumps(case) if case else None,
                    json.dumps(technical) if technical else None,
                ),
            )
        self.start()
        return key

    def delete(self, key):
        with self.lock:
            if self.sending == key or self.disabled:
                return
            with connect(self.database) as db:
                db.execute(
                    "DELETE FROM feedback_messages WHERE id=? AND sent_at IS NULL",
                    (key,),
                )

    def receipt(self, key):
        with connect(self.database, read_only=True) as db:
            if db.execute(
                "SELECT 1 FROM feedback_messages WHERE id=?", (key,)
            ).fetchone():
                return "saved"

    @property
    def busy(self):
        return self.delivery.busy(self._retry)

    def start(self):
        if not self.disabled:
            self.delivery.submit(self._retry)

    def wait(self):
        self.delivery.wait()

    def _retry(self):
        try:
            with connect(self.database, read_only=True) as db:
                waiting = db.execute(
                    "SELECT id FROM feedback_messages WHERE sent_at IS NULL ORDER BY rowid"
                ).fetchall()
            for row in waiting:
                if self.delivery.stopped.is_set() or self.disabled:
                    return
                if not self._deliver(row["id"]):
                    break
        except Exception as exc:  # noqa: BLE001 - keep the background sender available
            if self.usage:
                self.usage.error("Give feedback", exc)

    def _current(self, key, attached):
        # Check again after the network lookup. A case or the message itself
        # could have been deleted. Never hold a lock during the upload.
        with self.lock, connect(self.database, read_only=True) as db:
            if (
                self.delivery.stopped.is_set()
                or not db.execute(
                    """SELECT 1 FROM feedback_messages WHERE id=? AND sent_at IS NULL
                   AND (attachment IS NOT NULL)=?""",
                    (key, attached),
                ).fetchone()
            ):
                return False
            self.sending = key
            return True

    def _deliver(self, key):
        with connect(self.database, read_only=True) as db:
            row = db.execute(
                """SELECT id,created_at,page,version,text,attachment,technical
                   FROM feedback_messages WHERE id=? AND sent_at IS NULL""",
                (key,),
            ).fetchone()
        if not row:
            return True
        try:
            message = dict(row, kind="feedback", schema=1)
            if row["attachment"]:
                message["attachment"] = json.loads(row["attachment"])
            if details := message.pop("technical"):
                message["technical"] = json.loads(details)
            validate(message)
            sealed = sharing.seal(json.dumps(message).encode())
            sharing.upload(
                sealed, current=lambda: self._current(key, bool(row["attachment"]))
            )
            with connect(self.database) as db:
                db.execute(
                    "UPDATE feedback_messages SET sent_at=? WHERE id=?",
                    (now(), key),
                )
            return True
        except sharing.ChangedBatch:
            return True
        except Exception as exc:  # noqa: BLE001 - no provider or Keychain text in diagnostics
            if self.usage and row["created_at"] <= self.cutoff():
                self.usage.error("Give feedback", exc)
            return not isinstance(exc, sharing.MissingToken)
        finally:
            with self.lock:
                self.sending = None
