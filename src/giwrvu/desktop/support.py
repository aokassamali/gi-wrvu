"""Opt-in diagnostics with a closed event vocabulary and no raw exception strings."""

import json
import shutil
import sqlite3
import subprocess
import sys
from datetime import UTC, datetime

from giwrvu import errors
from giwrvu.desktop.storage import validate
from giwrvu.intake import connect

EVENTS = {
    "start",
    "stop",
    "backup",
    "restore",
    "update",
    "rollback",
    "error",
    "download",
    "test",
    "timeout",
    "reading",
    "import",
    "demo",
}


def log(store, event, error=None, seconds=None):
    if event not in EVENTS:
        raise ValueError("Unknown event.")
    entry = {"time": datetime.now(UTC).isoformat(timespec="seconds"), "event": event}
    if error is not None:
        # Record only module and line. Never format exceptions, locals, source or paths.
        entry.update(errors.details(error))
    if seconds is not None:
        entry["seconds"] = round(float(seconds), 3)
    path = store.home / "logs" / "events.jsonl"
    if path.exists() and path.stat().st_size > 128 * 1024:
        path.replace(path.with_suffix(".previous"))
    with path.open("a", encoding="utf-8") as f:
        print(json.dumps(entry), file=f)


def recent(store):
    path = store.home / "logs" / "events.jsonl"
    if not path.exists():
        return []
    result = []
    for raw in path.read_text().splitlines()[-100:]:
        try:
            item = json.loads(raw)
            if item["event"] not in EVENTS:
                continue
            safe = {
                "time": datetime.fromisoformat(item["time"]).isoformat(),
                "event": item["event"],
            }
            if "seconds" in item:
                safe["seconds"] = float(item["seconds"])
            if "error" in item:
                details = {"error": item["error"], "trace": item["trace"]}
                errors.validate(details)
                safe.update(details)
            result.append(safe)
        except (TypeError, ValueError, KeyError, AttributeError):
            continue
    return result


def reference_status(db):
    for table in ("fee_schedule", "ptp_edits", "unit_limits"):
        if not db.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone():
            return "Missing"
    return "Loaded"


def checks(store):
    state = {
        "Database": "OK",
        "Reference data": "Missing",
        "Backup": "Available" if store.backups() else "Missing",
        "FileVault": "Check in System Settings",
    }
    try:
        validate(store.db)
        with connect(store.db, read_only=True) as db:
            state["Reference data"] = reference_status(db)
    except (sqlite3.Error, OSError, ValueError):
        state["Database"] = "Needs attention"
    if sys.platform == "darwin" and shutil.which("fdesetup"):
        try:
            if "FileVault is On" in subprocess.check_output(
                ["/usr/bin/fdesetup", "status"],
                text=True,
                timeout=2,
                stderr=subprocess.DEVNULL,
            ):
                state["FileVault"] = "On"
        except (OSError, subprocess.SubprocessError):
            pass
    return state
