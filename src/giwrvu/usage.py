"""The same closed usage vocabulary is checked on both sides of delivery."""

import math
import re
from collections import Counter
from datetime import UTC, datetime
from statistics import median

from giwrvu import errors
from giwrvu.desktop.updates import TAG
from giwrvu.engine.resolve import FLAG_MESSAGES

PAGES = frozenset(
    {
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
        "Delete case",
        "Medicare files",
    }
)
ERROR_PAGES = PAGES | {
    "Startup",
    "Server",
    "Reader",
    "Backup",
    "Other",
}
QUESTIONS = frozenset(
    k for k in FLAG_MESSAGES if k.startswith(("needs:", "check:"))
) | {"screening", "duct", "comparator", "hospital_value"}
ERRORS = {"timeout", "connection", "storage", "token", "invalid", "other"}
OPERATIONS = {"sharing", "update", "backup", "medicare_load"}
LIMIT = 30 * 60
CASE_EVENTS = {
    "case_added": (),
    "case_edited": (),
    "case_parked": (),
    "case_undone": (),
    "case_confirmed": (),
    "question_shown": ("question",),
    "question_answered": ("question",),
    "question_changed": ("question",),
    "audit_answered": (),
    "audit_skipped": (),
    "reader_finished": ("seconds", "agreed"),
    "reader_timeout": ("seconds",),
    "reader_unavailable": ("seconds",),
}
REFERENCE = re.compile("[a-f0-9]{32}")


def validate(row):
    """Reject unrecognized fields, coercions, unbounded strings and arbitrary labels."""
    if type(row) is not dict or type(row.get("event")) is not str:
        raise ValueError
    event = row["event"]
    keys = {"event", "time", "version"}
    if event in CASE_EVENTS:
        keys.update(CASE_EVENTS[event])
        if event == "case_confirmed" and "seconds" in row:
            keys.update(("seconds", "capped"))
        # An unsent event loses its link if the case is deleted.
        if "case" in row:
            keys.add("case")
            if type(row["case"]) is not str or not REFERENCE.fullmatch(row["case"]):
                raise ValueError
    elif event in OPERATIONS:
        keys.add("worked")
        if row.get("worked") is False:
            keys.add("error")
    elif event == "page_opened":
        keys.add("page")
    elif event == "app_error":
        keys.update(("page", "count"))
        if (
            type(row.get("count")) is not int
            or not 1 <= row["count"] <= 2**31 - 1
            or type(row.get("page")) is not str
            or row["page"] not in ERROR_PAGES
        ):
            raise ValueError
        details = {k: v for k, v in row.items() if k not in keys}
        errors.validate(details)
        keys.update(details)
    else:
        raise ValueError
    if set(row) != keys:
        raise ValueError
    for key, allowed in (("question", QUESTIONS), ("page", PAGES), ("error", ERRORS)):
        if (
            event != "app_error"
            and key in row
            and (type(row[key]) is not str or row[key] not in allowed)
        ):
            raise ValueError
    for key in ("agreed", "worked", "capped"):
        if key in row and type(row[key]) is not bool:
            raise ValueError
    version = row["version"]
    if (
        type(version) is not str
        or not version.isascii()
        or len(version) > 32
        or not (
            TAG.fullmatch(version)
            or (
                event == "app_error"
                and row["page"] == "Startup"
                and version == "unknown"
            )
        )
    ):
        raise ValueError
    stamp = row["time"]
    if (
        type(stamp) is not str
        or len(stamp) != 32
        or not stamp.endswith("+00:00")
        or datetime.fromisoformat(stamp).isoformat(timespec="microseconds") != stamp
    ):
        raise ValueError
    if "seconds" in row:
        seconds = row["seconds"]
        if (
            type(seconds) not in (int, float)
            or not 0 <= seconds <= 86400
            or not math.isfinite(seconds)
        ):
            raise ValueError
        if event == "case_confirmed" and (
            seconds > LIMIT or (row["capped"] and seconds != LIMIT)
        ):
            raise ValueError


def question_label(key):
    return key.split(":")[-1].replace("_", " ").capitalize()


def describe(row):
    validate(row)
    event = row["event"]
    if event == "page_opened":
        return row["page"] + " opened"
    if event == "app_error":
        return f"App error · {row['page']} · {errors.describe(row)} · × {row['count']}"
    if event == "case_confirmed" and "seconds" not in row:
        return "Case confirmed without opening"
    label = {
        "reader_finished": "AI double-check finished",
        "reader_timeout": "AI double-check timed out",
        "reader_unavailable": "AI double-check unavailable",
        "audit_answered": "Spot check answered",
        "audit_skipped": "Spot check skipped",
        "medicare_load": "Medicare load",
        "case_undone": "Confirmation undone",
        "case_parked": "Case set aside",
    }.get(event, event.replace("_", " ").capitalize())
    parts = [label]
    if "question" in row:
        parts.append(question_label(row["question"]))
    if "seconds" in row:
        parts.append(
            f"{row['seconds']:g} seconds" + (" (capped)" if row.get("capped") else "")
        )
    if "agreed" in row:
        parts.append("readings agreed" if row["agreed"] else "readings disagreed")
    if "worked" in row:
        parts.append("worked" if row["worked"] else "failed · " + row["error"])
    return " · ".join(parts)


def summary(rows):
    weeks, questions, failures = Counter(), Counter(), Counter()
    counts = Counter()
    latest = {}
    confirmed = set()
    timings = []
    unopened = 0
    compared = disagreements = timeouts = 0
    last = None
    for row in rows:
        validate(row)
        name = row["event"]
        stamp = datetime.fromisoformat(row["time"])
        if name == "case_added":
            weeks[stamp.strftime("%G-W%V")] += 1
        elif name == "case_confirmed":
            ref = row.get("case")
            if ref and ref in confirmed:
                continue
            if ref:
                confirmed.add(ref)
            if "seconds" not in row:
                unopened += 1
            elif ref:
                timings.append(row["seconds"])
        elif name == "question_shown":
            questions[question_label(row["question"])] += 1
        elif name == "reader_finished":
            compared += 1
            disagreements += not row["agreed"]
        elif name == "reader_timeout":
            timeouts += 1
        elif name == "page_opened":
            last = max(last, stamp) if last else stamp
        elif name == "app_error":
            key = row["page"], errors.place(row), row["version"]
            counts[key] += row["count"]
            latest[key] = max(latest.get(key, stamp), stamp)
        elif row.get("worked") is False:
            failures[name, row["error"]] += 1
    print("Cases per week (added, UTC)", sum(weeks.values()))
    for week, n in sorted(weeks.items()):
        print(week, n)
    print(
        "Median seconds to confirm",
        f"{median(timings):g}" if len(timings) >= 5 else "not enough data yet",
    )
    print("Confirmed without opening", unopened)
    print("Most-asked question types", sum(questions.values()))
    for key, n in questions.most_common():
        print(key, n)
    print(
        "Disagreement rate",
        f"{disagreements / compared:.1%}".replace(".0%", "%")
        if compared
        else "not enough data yet",
    )
    print("Timeouts", timeouts)
    print("Failures by type", sum(failures.values()))
    for (operation, error), n in failures.most_common():
        print(operation.replace("_", " "), error, n)
    print("App errors", sum(counts.values()))
    for key in sorted(counts, key=latest.get, reverse=True):
        print(latest[key].strftime("%Y-%m-%d %H:%M UTC"), *key, "×", counts[key])
    print(
        "Days since last open",
        max(0, (datetime.now(UTC).date() - last.date()).days)
        if last
        else "not enough data yet",
    )
