"""Asad's local receiver. No checkout, commands from incoming files or ZIP extraction."""

import base64
import fcntl
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import sys
from collections import Counter
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import quote

from nacl.public import PrivateKey, SealedBox

from giwrvu import errors, feedback_check, labels, usage
from giwrvu.desktop import messages
from giwrvu.desktop.sharing import RECIPIENT, REPOSITORY
from giwrvu.desktop.updates import GIT_OBJECT_ID
from giwrvu.privacy import identifiers
from giwrvu.settings import FeedbackCheck, load_settings

KEY_FILE = "recipient.key"
MARK = b"GI LOG PRIVATE KEY"


def today():
    return datetime.now(UTC).astimezone().date()


def directory(root):
    folder = root / "private/feedback"
    if folder.resolve() != root.resolve() / "private/feedback":
        raise ValueError
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    folder.chmod(0o700)
    return folder


def keygen(root, pin):
    """Generate once. Never overwrite a receiver's existing identity."""
    if pin.exists() or pin.is_symlink():
        raise FileExistsError
    key = PrivateKey.generate()
    path = directory(root) / KEY_FILE
    with os.fdopen(
        os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb"
    ) as f:
        f.write(b"-----BEGIN " + MARK + b"-----\n")
        f.write(base64.b64encode(bytes(key)))
        f.write(b"\n-----END " + MARK + b"-----\n")
    public = bytes(key.public_key)
    with pin.open("x", encoding="ascii") as f:
        f.write(base64.b64encode(public).decode("ascii") + "\n")
    return hashlib.sha256(public).hexdigest()


def read_key(root):
    path = directory(root) / KEY_FILE
    if (
        path.is_symlink()
        or path.stat().st_mode & 0o077
        or path.stat().st_uid != os.getuid()
    ):
        raise ValueError
    return PrivateKey(
        base64.b64decode(path.read_bytes().splitlines()[1], validate=True)
    )


def github(path):
    # Authenticate with the maintainer's existing GitHub CLI account.
    result = subprocess.run(
        ["gh", "api", "--hostname", "github.com", "repos/" + REPOSITORY + path],
        check=True,
        capture_output=True,
        timeout=60,
    )
    return json.loads(result.stdout)


class DeliveryError(ValueError):
    """An incoming file could not be read or verified."""


def _login_failed(error):
    if not isinstance(error, subprocess.CalledProcessError):
        return False
    if error.returncode == 4:  # GitHub CLI requires authentication.
        return True
    try:
        response = json.loads(error.stdout or b"{}")
    except (TypeError, ValueError):
        return False
    return isinstance(response, dict) and response.get("status") in (401, "401")


def incoming(seen):
    repo = github("")
    if repo["private"] is not True or repo["full_name"] != REPOSITORY:
        raise ValueError
    if not repo["size"] and not repo.get("pushed_at"):
        return
    branch = quote(repo["default_branch"], safe="")
    tree = github(f"/git/trees/{branch}?recursive=1")
    if tree["truncated"]:
        raise ValueError
    for item in tree["tree"]:
        if item["type"] != "blob" or not re.fullmatch(
            r"incoming/[0-9a-f]{32}\.sealed", item["path"]
        ):
            continue
        try:
            sha = item["sha"]
            if not GIT_OBJECT_ID.fullmatch(sha) or item["size"] > 8_000_000:
                raise ValueError
            if sha in seen:
                continue
            blob = github("/git/blobs/" + sha)
            if blob["encoding"] != "base64" or blob["sha"] != sha:
                raise ValueError
            sealed = base64.b64decode(blob["content"])
        except Exception as exc:
            raise DeliveryError from exc
        yield sha, sealed


def ingest(db, row):
    if set(row) != {*labels.EXPORT_FIELDS, "saved_phrases", "case", "version"}:
        raise ValueError
    if (
        not re.fullmatch("[a-f0-9]{32}", row["case"])
        or not re.fullmatch("[a-f0-9]{64}", row["version"])
        or not isinstance(row["procedure_type"], str)
        or row["tier"] not in ("gold", "silver")
        or row["outcome"]
        not in (
            "accepted",
            "edited",
            "answered_disagreement",
            "audit_confirmed",
            "audit_corrected",
        )
        or identifiers(row["text"])
    ):
        raise ValueError
    # A malformed reading must fail just its delivery, before we save it.
    # Otherwise it could prevent every future check of the local inbox.
    feedback_check.done(row["first_reading"])
    if row["second_reading"]:
        feedback_check.done(row["second_reading"])
    if not all(isinstance(action, str) for action in labels.written(row)):
        raise ValueError
    if not db.execute(
        "INSERT OR IGNORE INTO cases VALUES (?,?,?)",
        (row["case"], row["version"], json.dumps(row)),
    ).rowcount:
        return False
    for saved in row["saved_phrases"]:
        phrase = saved["phrase"]
        if not phrase or phrase not in row["text"] or identifiers(phrase):
            raise ValueError
        db.execute(
            """INSERT INTO phrases VALUES (?,?,?,?) ON CONFLICT(context,phrase,action_id)
                DO UPDATE SET from_holdout=max(from_holdout,excluded.from_holdout)""",
            (saved["context"], phrase, saved["action_id"], int(saved["from_holdout"])),
        )
    return True


def ingest_sharing(db, data):
    if (
        set(data) != {"kind", "schema", "cases", "usage"}
        or data["kind"] != "sharing"
        or type(data["schema"]) is not int
        or data["schema"] != 1
        or not isinstance(data["cases"], list)
        or not isinstance(data["usage"], list)
        or len(data["cases"]) > 100
        or len(data["usage"]) > 1000
    ):
        raise ValueError
    added = [r for r in data["cases"] if ingest(db, r)]
    count = 0
    errors = 0
    for event in data["usage"]:
        usage.validate(event)
        if event["event"] == "app_error":
            # Counts are cumulative. A resealed retry or an older delivery
            # arriving out of order cannot inflate the Windows notification.
            prior = 0
            for (payload,) in db.execute(
                "SELECT payload FROM usage_events WHERE json_extract(payload,'$.time')=?",
                (event["time"],),
            ):
                old = json.loads(payload)
                if old | {"count": event["count"]} == event:
                    prior = old["count"]
                    if prior < event["count"]:
                        db.execute(
                            "DELETE FROM usage_events WHERE payload=?", (payload,)
                        )
                    break
            if prior >= event["count"]:
                continue
            errors += event["count"] - prior
        # The original UTC timestamp has microsecond precision and survives
        # retries. Canonical JSON deduplicates even a differently ordered batch.
        count += db.execute(
            "INSERT OR IGNORE INTO usage_events VALUES (?)",
            (json.dumps(event, sort_keys=True, allow_nan=False),),
        ).rowcount
    return added, count, errors


def summary(rows, phrases, reports, message_count, usage_count, *, counts_only=False):
    print("New case versions", len(rows))
    for field in ("outcome", "tier"):
        counts = Counter(r[field] for r in rows)
        print(
            field.capitalize(),
            ", ".join(f"{k} {v}" for k, v in sorted(counts.items())) or "none",
        )
    held = sum(bool(r["holdout"]) for r in rows)
    print(f"holdout {held}, other {len(rows) - held}")
    right = Counter()
    for r in rows:
        if r["second_reading"]:
            first, second = (
                feedback_check.done(r["first_reading"]),
                feedback_check.done(r["second_reading"]),
            )
            if first != second:
                gold = labels.written(r)
                right[
                    "first"
                    if first == gold
                    else "second"
                    if second == gold
                    else "neither"
                ] += 1
    print(
        "Disagreements",
        sum(right.values()),
        "·",
        ", ".join(f"{k} {right[k]}" for k in ("first", "second", "neither")),
    )
    print("New saved phrases", len(phrases))
    if not counts_only:
        for context, phrase, action, held in phrases:
            print(json.dumps([context, phrase, action]), "· holdout" if held else "")
    print("New problem reports", reports)
    print("New messages", message_count)
    print("New usage entries", usage_count)


@contextmanager
def inbox(folder):
    with closing(sqlite3.connect(folder / "feedback.sqlite3")) as db:
        db.executescript(
            (Path(__file__).parent / "migrations/feedback.sql").read_text()
        )
        if "errors" not in {
            row[1] for row in db.execute("PRAGMA table_info(check_state)")
        }:
            db.execute(
                "ALTER TABLE check_state ADD COLUMN errors INTEGER NOT NULL DEFAULT 0"
            )
        yield db


def unique_keys(pairs):
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError
    return data


def read_messages(root, show_case):
    def display(value):
        print("".join(c if c.isprintable() else " " for c in value))

    with inbox(directory(root)) as db:
        for (payload,) in db.execute(
            "SELECT payload FROM messages ORDER BY rowid DESC"
        ):
            msg = json.loads(payload)
            case = msg["attachment"]
            status = "Case attached" if case else "No case attached"
            display(
                f"{msg['created_at'][:10]} · {msg['page']} · {msg['version']} · {status}"
            )
            if "technical" in msg:
                errors.validate(msg["technical"])
                display("App error · " + errors.describe(msg["technical"]))
            display(msg["text"])
            if show_case and case:
                display(f"Case {case['reference']} · {case['text']}")
                display(f"First reading · {json.dumps(case['first_reading'])}")
                if "second_reading" in case:
                    display(f"Second reading · {json.dumps(case['second_reading'])}")
            print()
    return 0


def _delivery(folder, db, sha, plain):
    added = []
    new_report = 0
    new_message = 0
    new_usage = 0
    new_errors = 0
    with db:
        if plain.startswith(b"PK\x03\x04"):
            dest = folder / ("problem-" + hashlib.sha256(plain).hexdigest() + ".zip")
            if not dest.exists():
                with dest.open("xb") as f:
                    f.write(plain)
                new_report = 1
        else:
            data = json.loads(plain, object_pairs_hook=unique_keys)
            if isinstance(data, list):
                added = [r for r in data if ingest(db, r)]
            elif isinstance(data, dict) and data.get("kind") == "sharing":
                added, new_usage, new_errors = ingest_sharing(db, data)
            else:
                messages.validate(data)
                new_message = db.execute(
                    "INSERT OR IGNORE INTO messages VALUES (?,?)",
                    (data["id"], json.dumps(data)),
                ).rowcount
        if db.execute("INSERT OR IGNORE INTO received VALUES (?)", (sha,)).rowcount:
            feedback_check.received(
                db, today(), added, new_message, new_report, new_errors
            )
    return added, new_report, new_message, new_usage, new_errors


def _receive(root, folder, db, *, counts_only):
    rows = []
    reports = 0
    message_count = 0
    usage_count = 0
    error_count = 0
    failed = 0
    seen = {r[0] for r in db.execute("SELECT sha FROM received")}
    before = db.execute("SELECT coalesce(max(rowid),0) FROM phrases").fetchone()[0]
    interrupted = False
    problem = "Could not open the private key."
    try:
        box = SealedBox(read_key(root))
        problem = "Could not read the private repository."
        for sha, sealed in incoming(seen):
            try:
                added, new_report, new_message, new_usage, new_errors = _delivery(
                    folder, db, sha, box.decrypt(sealed)
                )
            except Exception:  # noqa: BLE001 - Never display untrusted plaintext or exception values.
                failed += 1
                continue
            seen.add(sha)
            reports += new_report
            rows.extend(added)
            message_count += new_message
            usage_count += new_usage
            error_count += new_errors
    except Exception as error:  # noqa: BLE001 - Never print key or remote errors.
        interrupted = True
        if isinstance(error, DeliveryError):
            problem = "Could not read a delivery."
            error = error.__cause__
        if _login_failed(error):
            problem = "Check your GitHub login."
        print("Pull failed.", problem, file=sys.stderr)
    phrases = db.execute("SELECT * FROM phrases WHERE rowid>?", (before,)).fetchall()
    summary(rows, phrases, reports, message_count, usage_count, counts_only=counts_only)
    print("New errors", error_count)
    if failed:
        noun = "delivery" if failed == 1 else "deliveries"
        print(f"Could not open {failed} {noun}. Kept for retry.", file=sys.stderr)
    return {
        "cases": len(rows),
        "phrases": len(phrases),
        "reports": reports,
        "messages": message_count,
        "usage": usage_count,
        "errors": error_count,
        "failures": failed + interrupted,
    }


def pull(root, *, check=False):
    folder = directory(root)
    # Serialize discovery, all receipt writes and the notification decision.
    # No SQLite transaction is held during a network or Windows call.
    with (folder / "pull.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if check:
            try:
                limits = (
                    load_settings(root).feedback_check
                    if (root / "private/data/settings.toml").exists()
                    else FeedbackCheck()
                )
            except (ValueError, TypeError, OSError):
                print("Check the feedback settings.", file=sys.stderr)
                return 1
        with inbox(folder) as db:
            feedback_check.upgrade(db, today())
            counts = _receive(root, folder, db, counts_only=check)
            failed = bool(counts["failures"])
            day = today()
            feedback_check.record_result(db, day, failed)
            if check:
                return feedback_check.finish(folder, db, day, limits, counts)
            return int(failed)


def command(root, task, *, show_case=False):
    mask = os.umask(0o077)
    try:
        if task == "keygen":
            digest = keygen(root, RECIPIENT)
            print("Public recipient", RECIPIENT.read_text().strip())
            print("Public SHA-256", digest)
            return 0
        if task == "messages":
            return read_messages(root, show_case)
        if task == "usage":
            with inbox(directory(root)) as db:
                usage.summary(
                    json.loads(payload)
                    for (payload,) in db.execute(
                        "SELECT payload FROM usage_events ORDER BY json_extract(payload,'$.time')"
                    )
                )
            return 0
        return pull(root, check=task == "check")
    except Exception as error:  # noqa: BLE001 - Keep local file details private.
        if task == "keygen" and isinstance(error, FileExistsError):
            print("Key or pin already exists. Nothing overwritten.", file=sys.stderr)
        elif task == "keygen":
            print("Could not create the private key.", file=sys.stderr)
        else:
            print("Could not use the local inbox.", file=sys.stderr)
    finally:
        os.umask(mask)
    return 1
