"""Encrypted delivery to GitHub and opt-in confirmed case sharing."""

import base64
import hashlib
import json
import os
import re
import subprocess
import sys
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from http.client import HTTPSConnection
from itertools import batched
from pathlib import Path
from threading import Lock, Thread
from uuid import uuid4

from nacl.public import PublicKey, SealedBox

from giwrvu import labels
from giwrvu.desktop.storage import atomic
from giwrvu.intake import connect
from giwrvu.privacy import identifiers

RECIPIENT = Path(__file__).with_name("recipient.pub")
REPOSITORY = "aokassamali/gi-wrvu-feedback"
SERVICE = "GI Log encrypted feedback"
CONSENT = "Share my confirmed cases with Asad so the app can improve"


def recipient():
    return PublicKey(base64.b64decode(RECIPIENT.read_text().strip(), validate=True))


def seal(data):
    if len(data) > 7_000_000:
        raise ValueError
    return SealedBox(recipient()).encrypt(data)


def keychain():
    if sys.platform != "darwin" or os.environ.get("GI_LOG_FIXTURES"):
        raise ValueError
    # Never fall back to an environment-selected or file-based backend.
    from keyring.backends.macOS import Keyring

    return Keyring()


def configure():
    vault = keychain()
    answer = subprocess.run(
        [
            "/usr/bin/osascript",
            "-e",
            (
                'text returned of (display dialog "Enter the GitHub token for GI Log feedback." '
                'default answer "" with hidden answer with title "GI Log")'
            ),
        ],
        check=False,
        capture_output=True,
        text=True,
        timeout=180,
    )
    token = answer.stdout.strip()
    if answer.returncode or not token.startswith("github_pat_") or not token.isascii():
        raise ValueError
    vault.set_password(SERVICE, REPOSITORY, token)


class MissingToken(ValueError):
    """The Keychain lookup succeeded but no delivery token has been set."""


class ChangedBatch(ValueError):
    """The user paused sharing or changed a case while preparing the send."""


def credential():
    token = keychain().get_password(SERVICE, REPOSITORY)
    if not token:
        raise MissingToken
    return token


def api(method, path, token, body=None):
    # A direct TLS connection to one host. Do not follow redirects with a token.
    conn = HTTPSConnection("api.github.com", timeout=12)
    try:
        conn.request(
            method,
            "/repos/" + REPOSITORY + path,
            json.dumps(body).encode() if body else None,
            headers={
                "Authorization": "Bearer " + token,
                "User-Agent": "GI-Log",
                "Content-Type": "application/json",
            },
        )
        response = conn.getresponse()
        if response.status != (201 if method == "PUT" else 200):
            raise ValueError
        return json.loads(response.read(200_000))
    finally:
        conn.close()


def upload(sealed, *, current=None):
    token = credential()
    repository = api("GET", "", token)
    if repository["private"] is not True or repository["full_name"] != REPOSITORY:
        raise ValueError
    if current is not None and not current():
        raise ChangedBatch
    api(
        "PUT",
        "/contents/incoming/" + uuid4().hex + ".sealed",
        token,
        {
            "message": "Encrypted delivery",
            "content": base64.b64encode(sealed).decode("ascii"),
        },
    )


@dataclass
class Pending:
    rows: list
    held: int
    legacy: int


def phrases(r, aliases):
    """Only spans of this scanned note, never a dump of the personal dictionary."""
    matches = json.loads(r["personal_matches"])
    for action, span in json.loads(r["review_state"]).get("remembered", {}).items():
        if isinstance(span, list):  # Older versions recorded a boolean only.
            matches.append([r["procedure_type"], *span, action, r["holdout"]])
        elif span is True:
            for alias in aliases:
                if (
                    alias["context"] != r["procedure_type"]
                    or alias["action_id"] != action
                ):
                    continue
                pattern = r"(?<!\w)" + re.escape(alias["phrase"]) + r"(?!\w)"
                if hit := re.search(pattern, r["text"], re.IGNORECASE):
                    matches.append(
                        [r["procedure_type"], *hit.span(), action, r["holdout"]]
                    )
    saved = []
    for context, start, end, action, held in matches:
        phrase = r["text"][start:end]
        if phrase and not identifiers(phrase):
            saved.append(
                {
                    "context": context,
                    "phrase": phrase,
                    "action_id": action,
                    "from_holdout": bool(held),
                }
            )
    return saved


class Sharing:
    """A durable queue derived from confirmed readings minus acknowledged versions."""

    def __init__(self, store, preview=False):
        self.store = store
        self.preview = preview
        self.consent = store.home / "sharing-enabled"
        self.lock = Lock()
        self.thread = None
        self.failed = False

    @property
    def enabled(self):
        try:
            return not self.consent.is_symlink() and self.consent.read_bytes() == b"yes"
        except OSError:
            return False

    @property
    def busy(self):
        return self.thread is not None and self.thread.is_alive()

    def choose(self, on):
        if on:
            # A retry must not reset the start of the current consent period.
            if not self.enabled:
                atomic(self.consent, "yes")
            self.start()
        else:
            self.consent.unlink(missing_ok=True)
            self.failed = False

    def overdue(self):
        if self.preview or not self.enabled:
            return False
        cutoff = datetime.now(UTC) - timedelta(days=14)
        try:
            if self.consent.stat().st_mtime > cutoff.timestamp():
                return False
        except OSError:
            return False
        with connect(self.store.db, read_only=True) as db:
            last, count = db.execute(
                "SELECT max(sent_at),count(*) FROM feedback_receipts WHERE sent_version IS NOT NULL"
            ).fetchone()
            if last and datetime.fromisoformat(last) > cutoff:
                return False
            if count and not last:
                # Earlier receipts only stored the version. The batch's local
                # display time was committed in the same transaction.
                legacy = db.execute(
                    "SELECT value FROM app_settings WHERE name='desktop.last_sent'"
                ).fetchone()
                if legacy:
                    try:
                        local = datetime.strptime(
                            legacy[0][:16], "%Y-%m-%d %H:%M"
                        ).astimezone(UTC)
                        if local > cutoff:
                            return False
                    except ValueError:
                        pass
        return bool(self.pending().rows)

    def pending(self, references=None):
        counts = Counter()
        rejected = []
        rows = []
        with connect(self.store.db, read_only=True) as db:
            aliases = db.execute(
                "SELECT * FROM personal_aliases ORDER BY alias_id"
            ).fetchall()
            confirmed = db.execute("""
                SELECT c.case_id, c.revision, c.review_state, c.status, c.family AS procedure_type,
                       c.raw_text AS text, r.*, f.reference, f.sent_version
                FROM cases c LEFT JOIN case_readings r USING(case_id)
                LEFT JOIN feedback_receipts f USING(case_id)
                WHERE c.status='confirmed' ORDER BY c.case_id""").fetchall()
        # Do the scans and encryption outside the SQLite read lock.
        for r in confirmed:
            if references is not None and r["reference"] not in references:
                continue
            data = labels.export_row(r, counts, rejected)
            if not data:
                continue
            data.update(case=r["reference"], saved_phrases=phrases(r, aliases))
            version = hashlib.sha256(
                json.dumps([r["revision"], data], sort_keys=True).encode()
            ).hexdigest()
            if version != r["sent_version"]:
                rows.append(dict(data, version=version))
        return Pending(rows, len(rejected), counts["legacy"])

    def start(self):
        with self.lock:
            if self.preview or not self.enabled or self.busy:
                return
            self.thread = Thread(target=self._send, daemon=True)
            self.thread.start()

    def wait(self):
        if self.thread:
            self.thread.join(timeout=5)

    def current(self, batch):
        if not self.enabled:
            return False
        subset = self.pending({r["case"] for r in batch})
        ready = {r["case"]: r["version"] for r in subset.rows}
        return all(ready.get(r["case"]) == r["version"] for r in batch) and self.enabled

    def _send(self):
        try:
            self.failed = False
            sent = 0
            # New confirmations wait until the next launch.
            for batch in batched(self.pending().rows, 100):
                sealed = seal(json.dumps(batch).encode())
                if not self.enabled:
                    return
                try:
                    upload(sealed, current=lambda batch=batch: self.current(batch))
                except ChangedBatch:
                    continue
                now = datetime.now(UTC)
                with connect(self.store.db) as db:
                    recorded = db.executemany(
                        "UPDATE feedback_receipts SET sent_version=?,sent_at=? WHERE reference=?",
                        [
                            (row["version"], now.isoformat(), row["case"])
                            for row in batch
                        ],
                    ).rowcount
                    if not recorded:
                        continue
                    sent += recorded
                    db.executemany(
                        "INSERT OR REPLACE INTO app_settings VALUES (?,?)",
                        [
                            (
                                "desktop.last_sent",
                                now.astimezone().strftime("%Y-%m-%d %H:%M %Z"),
                            ),
                            ("desktop.sent_count", str(sent)),
                        ],
                    )
        except Exception:  # noqa: BLE001 - No network or Keychain exception text may reach a log.
            self.failed = self.enabled
