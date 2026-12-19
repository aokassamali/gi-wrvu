"""Opt-in diagnostics with a closed event vocabulary and no raw exception strings."""

import json
import platform
import re
import shutil
import sqlite3
import subprocess
import sys
import traceback
from collections import Counter
from datetime import UTC, datetime
from zipfile import ZipFile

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
# Free prose cannot be safely redacted in general. Only allow support vocabulary.
WORDS = frozenset(
    [
        "a",
        "about",
        "after",
        "again",
        "all",
        "am",
        "an",
        "and",
        "app",
        "at",
        "automatic",
        "back",
        "backup",
        "before",
        "blank",
        "box",
        "browser",
        "button",
        "buttons",
        "can",
        "cannot",
        "card",
        "cards",
        "change",
        "check",
        "choose",
        "click",
        "clicked",
        "clicks",
        "close",
        "closed",
        "closes",
        "code",
        "codes",
        "confirm",
        "could",
        "crash",
        "crashed",
        "crashes",
        "data",
        "database",
        "did",
        "do",
        "does",
        "doing",
        "download",
        "downloaded",
        "downloading",
        "edit",
        "empty",
        "error",
        "export",
        "failed",
        "file",
        "first",
        "for",
        "form",
        "freeze",
        "freezes",
        "frozen",
        "from",
        "get",
        "gets",
        "go",
        "grey",
        "gray",
        "had",
        "has",
        "have",
        "help",
        "here",
        "home",
        "i",
        "import",
        "in",
        "install",
        "is",
        "it",
        "just",
        "keeps",
        "last",
        "later",
        "loading",
        "log",
        "longer",
        "mac",
        "missing",
        "move",
        "my",
        "new",
        "no",
        "not",
        "now",
        "of",
        "off",
        "on",
        "one",
        "only",
        "open",
        "opened",
        "opening",
        "or",
        "page",
        "problem",
        "progress",
        "quit",
        "reader",
        "report",
        "restart",
        "restore",
        "review",
        "run",
        "save",
        "saved",
        "saving",
        "screen",
        "second",
        "see",
        "settings",
        "show",
        "showing",
        "shows",
        "slow",
        "speed",
        "start",
        "started",
        "starting",
        "still",
        "stop",
        "stopped",
        "stuck",
        "test",
        "the",
        "then",
        "this",
        "time",
        "timed",
        "timeout",
        "to",
        "try",
        "unavailable",
        "update",
        "upload",
        "wait",
        "waiting",
        "was",
        "went",
        "when",
        "white",
        "will",
        "with",
        "working",
        "works",
        "would",
        "wrong",
        "nothing",
        "out",
        "red",
        "warning",
        "draft",
        "drafts",
        "add",
        "case",
        "cases",
        "month",
        "visits",
        "labels",
        "setup",
        "cannot",
        "find",
        "blank",
        "does",
        "not",
        "respond",
        "response",
        "too",
        "long",
        "takes",
        "failed",
        "fail",
        "every",
        "launch",
        "site",
        "list",
        "tour",
        "demo",
        "disappears",
        "disappears",
        "first",
        "second",
        "spinning",
        "won't",
        "didn't",
        "doesn't",
        "can't",
        "isn't",
        "wasn't",
        "won't",
        "green",
        "blue",
        "accuracy",
        "guide",
        "credentials",
        "repeated",
        "error",
        "message",
        "window",
        "unresponsive",
        "locked",
        "issue",
        "safari",
        "chrome",
        "return",
    ]
)


def log(store, event, error=None, seconds=None):
    if event not in EVENTS:
        raise ValueError("Unknown event.")
    entry = {"time": datetime.now(UTC).isoformat(timespec="seconds"), "event": event}
    if error is not None:
        # Record only module and line. Never format exceptions, locals, source or paths.
        entry["error"] = (
            type(error).__name__
            if type(error).__module__ in ("builtins", "sqlite3")
            else "Error"
        )
        entry["trace"] = [
            f"{module}:{line}"
            for frame, line in traceback.walk_tb(error.__traceback__)
            if (module := frame.f_globals.get("__name__", "")).startswith("giwrvu.")
        ][-8:]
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
            if re.fullmatch(
                "[A-Za-z]+Error|Error|TimeoutExpired", item.get("error", "")
            ):
                safe["error"] = item["error"]
                safe["trace"] = [
                    t
                    for t in item["trace"]
                    if re.fullmatch(r"giwrvu[.a-z_0-9]+:\d+", t)
                ]
            result.append(safe)
        except (TypeError, ValueError, KeyError, AttributeError):
            continue
    return result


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
            if all(
                db.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone()
                for table in ("fee_schedule", "ptp_edits", "unit_limits")
            ):
                state["Reference data"] = "Loaded"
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


def report(store, comment, version, commit):
    text = " ".join(comment.replace("’", "'").split())
    if len(text) > 400 or any(
        w.lower().strip(".,!?") not in WORDS for w in text.split()
    ):
        raise ValueError(
            "Use simple app words only or leave this empty. Try “The page is blank” or “The reader is slow”."
        )
    with connect(store.db, read_only=True) as db:
        if (
            text
            and db.execute(
                """SELECT 1 FROM personal_aliases WHERE instr(lower(?),lower(phrase))>0
           UNION ALL SELECT 1 FROM cases WHERE (length(raw_text)>2 AND instr(lower(?),lower(raw_text))>0)
           OR (length(note)>2 AND instr(lower(?),lower(note))>0) LIMIT 1""",
                (text, text, text),
            ).fetchone()
        ):
            raise ValueError("Leave personal wording out of a report.")
        counts = Counter(
            r[0]
            for r in db.execute("SELECT flag_level FROM cases")
            if r[0] in {"needs", "check", "clear"}
        )
        states = Counter(
            r[0]
            for r in db.execute("SELECT reader_state FROM case_readings")
            if r[0] in {"unavailable", "pending", "agreed", "disagreed"}
        )
        prefs = dict(
            db.execute(
                "SELECT name,value FROM app_settings WHERE name IN ('desktop.seconds','desktop.timeout','reader.sha256')"
            )
        )
        enabled = bool(
            db.execute(
                "SELECT 1 FROM app_settings WHERE name='reader.folder'"
            ).fetchone()
        )
    info = {
        "version": version,
        "commit": commit,
        "macOS": platform.mac_ver()[0],
        "chip": platform.machine(),
        "checks": checks(store),
        "flags": counts,
        "second_reader": {
            "enabled": enabled,
            "states": states,
            "seconds_per_note": float(prefs["desktop.seconds"])
            if "desktop.seconds" in prefs
            else None,
            "timeout": int(prefs.get("desktop.timeout", 25)),
            "hash_checked": "reader.sha256" in prefs,
        },
        "description": text,
    }
    target = (
        store.home
        / "exports"
        / datetime.now(UTC).strftime("GI-Log-problem-%Y%m%d-%H%M%S%f.zip")
    )
    with ZipFile(target, "x") as f:
        f.writestr("report.json", json.dumps(info, indent=2))
        f.writestr("events.json", json.dumps(recent(store), indent=2))
    return target
