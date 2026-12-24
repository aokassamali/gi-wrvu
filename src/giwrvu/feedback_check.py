"""Owner-only receipt tracking and counts-only Windows notifications."""

import hashlib
import json
import sqlite3
import subprocess
import sys
from collections import Counter
from datetime import date, timedelta

from giwrvu import labels


def upgrade(db, day):
    """Older inboxes have no arrival dates. Start their silence clock here."""
    if db.execute("SELECT last_delivery FROM check_state").fetchone()[0] is not None:
        return
    if db.execute("SELECT 1 FROM received LIMIT 1").fetchone():
        with db:
            db.execute("UPDATE check_state SET last_delivery=?", (day.isoformat(),))
            db.execute("""INSERT OR IGNORE INTO gold_receipts
                         SELECT reference,'' FROM cases WHERE json_extract(payload,'$.tier')='gold'""")


def received(db, day, rows, messages, reports, errors):
    """In the delivery transaction, even when a manual pull got there first."""
    db.execute(
        """UPDATE check_state SET last_delivery=?, quiet_sent=0,
                  messages=messages+?, reports=reports+?, errors=errors+?""",
        (day.isoformat(), messages, reports, errors),
    )
    db.executemany(
        "INSERT OR IGNORE INTO gold_receipts VALUES (?,?)",
        ((r["case"], day.isoformat()) for r in rows if r["tier"] == "gold"),
    )


def record_result(db, day, failed):
    with db:
        if not failed:
            db.execute(
                "UPDATE check_state SET failed_on=NULL, failed_days=0, failure_sent=0"
            )
            return
        (previous,) = db.execute("SELECT failed_on FROM check_state").fetchone()
        if previous == day.isoformat():
            return
        if previous == (day - timedelta(days=1)).isoformat():
            db.execute(
                "UPDATE check_state SET failed_on=?, failed_days=failed_days+1",
                (day.isoformat(),),
            )
        else:
            db.execute(
                "UPDATE check_state SET failed_on=?, failed_days=1, failure_sent=0",
                (day.isoformat(),),
            )


def done(reading):
    actions = json.loads(reading)["Done"]
    if not isinstance(actions, list) or not all(isinstance(a, str) for a in actions):
        raise ValueError
    return set(actions)


def _patterns(row):
    """Count each correction at most once per case, even if both readers made it."""
    target = labels.written(row)
    context = row["procedure_type"]
    for field in ("first_reading", "second_reading"):
        if not row[field]:
            continue
        reading = done(row[field])
        if reading == target:
            continue
        missed = target - reading
        phrases = [
            p
            for p in row["saved_phrases"]
            if p["action_id"] in missed and not p["from_holdout"]
        ]
        for p in phrases:
            yield (
                "phrase",
                p["context"],
                " ".join(p["phrase"].casefold().split()),
                p["action_id"],
            )
        if not reading:
            # The export has no unmatched spans. Without a saved phrase,
            # require the entire normalized unread entry to match.
            if not phrases:
                yield (
                    "phrase",
                    context,
                    " ".join(row["text"].casefold().split()),
                    tuple(sorted(missed)),
                )
        else:
            yield (
                "reading",
                context,
                tuple(sorted(reading - target)),
                tuple(sorted(missed)),
            )


def _evidence(db, limits):
    counts = Counter()
    training = held = 0
    # Versions are opaque. Use the last distinct version received per case,
    # and the first gold receipt for the retraining cutoff.
    for payload, first_day in db.execute("""
        SELECT payload,first_day FROM cases JOIN gold_receipts USING(reference)
        WHERE cases.rowid IN (SELECT max(rowid) FROM cases GROUP BY reference)"""):
        row = json.loads(payload)
        if row["tier"] != "gold":
            continue
        new = not limits.last_retrain or first_day > limits.last_retrain
        if row["holdout"]:
            held += new
            continue
        if row["alias_from_holdout"] or any(
            p["from_holdout"] for p in row["saved_phrases"]
        ):
            continue
        try:
            corrections = set(_patterns(row))
        except (KeyError, TypeError, ValueError, AttributeError):
            # Earlier inboxes could accept a malformed reading. Leave that
            # case out of development without blocking unrelated alerts.
            continue
        training += new
        counts.update(corrections)
    sent = {r[0] for r in db.execute("SELECT digest FROM notified_patterns")}
    patterns = {}
    for key, count in counts.items():
        if count >= limits.corrections:
            digest = hashlib.sha256(json.dumps(key).encode()).hexdigest()
            if digest not in sent:
                patterns[digest] = key[0]
    return training, held, patterns


# No shell interpolation. Only the fixed script is passed on the command line.
_TOAST = r"""
$ErrorActionPreference = 'Stop'
$body = [Console]::In.ReadToEnd()
$app = Get-StartApps | Where-Object {
    $_.AppID -like '*\WindowsPowerShell\v1.0\powershell.exe' -or $_.Name -eq 'Windows PowerShell'
} | Select-Object -First 1
if (!$app.AppID) { exit 1 }
$manager = [Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType=WindowsRuntime]
$notifier = $manager::CreateToastNotifier($app.AppID)
if ($notifier.Setting.ToString() -ne 'Enabled') { exit 1 }
$xml = $manager::GetTemplateContent([Windows.UI.Notifications.ToastTemplateType]::ToastText02)
$lines = $xml.GetElementsByTagName('text')
[void]$lines.Item(0).AppendChild($xml.CreateTextNode('GI Log'))
[void]$lines.Item(1).AppendChild($xml.CreateTextNode($body))
$notifier.Show([Windows.UI.Notifications.ToastNotification]::new($xml))
[Console]::Out.Write('OK')
"""


def notify(text):
    result = subprocess.run(
        [
            "powershell.exe",
            "-NoLogo",
            "-NoProfile",
            "-NonInteractive",
            "-WindowStyle",
            "Hidden",
            "-Command",
            _TOAST,
        ],
        input=text.encode("ascii"),
        capture_output=True,
        check=False,
        timeout=20,
    )
    return result.returncode == 0 and result.stdout.strip() == b"OK"


def finish(folder, db, day, limits, counts):
    db.row_factory = sqlite3.Row
    state = db.execute("SELECT * FROM check_state").fetchone()
    training, held, patterns = _evidence(db, limits)
    kinds = Counter(patterns.values())
    quiet = (
        (day - date.fromisoformat(state["last_delivery"])).days
        if state["last_delivery"]
        else 0
    )
    alert_quiet = quiet >= limits.quiet_days and not state["quiet_sent"]
    alert_failure = (
        state["failed_days"] >= limits.failure_days and not state["failure_sent"]
    )
    alert_gold = (
        training >= limits.training_gold
        and held >= limits.holdout_gold
        and state["gold_sent"] != limits.last_retrain
    )
    notices = []
    for title, total in (
        ("Messages", state["messages"]),
        ("Errors", state["errors"]),
        ("Problem reports", state["reports"]),
        ("Repeated phrases", kinds["phrase"]),
        ("Repeated readings", kinds["reading"]),
    ):
        if total:
            notices.append(f"{title} {total}")
    if alert_quiet:
        notices.append(f"No deliveries for {quiet} days")
    if alert_failure:
        notices.append(f"Pull failed for {state['failed_days']} days")
    if alert_gold:
        notices.append(f"Gold labels {training}, holdout {held}")

    print(f"Gold labels {training}, holdout {held}")
    accepted = False
    if notices:
        body = ". ".join(notices)
        print(body)
        try:
            accepted = notify(body)
        except (OSError, subprocess.SubprocessError):
            pass
        if accepted:
            with db:
                db.executemany(
                    "INSERT INTO notified_patterns VALUES (?)",
                    ((key,) for key in patterns),
                )
                db.execute(
                    """UPDATE check_state SET messages=0, reports=0, errors=0,
                    quiet_sent=max(quiet_sent,?), failure_sent=max(failure_sent,?),
                    gold_sent=coalesce(?, gold_sent)""",
                    (
                        alert_quiet,
                        alert_failure,
                        limits.last_retrain if alert_gold else None,
                    ),
                )
        else:
            print(
                "Windows could not accept the notification. Run the check again.",
                file=sys.stderr,
            )
    counts.update(
        training_gold=training,
        holdout_gold=held,
        repeated_phrases=kinds["phrase"],
        repeated_readings=kinds["reading"],
        quiet_days=max(0, quiet),
        failed_days=state["failed_days"],
        notifications=int(accepted),
        notification_failures=int(bool(notices) and not accepted),
    )
    with (folder / "check.jsonl").open("a", encoding="utf-8") as log:
        print(json.dumps(counts), file=log)
    return int(bool(counts["failures"] or counts["notification_failures"]))
