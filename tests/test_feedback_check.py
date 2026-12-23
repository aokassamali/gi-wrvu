"""Offline checks of the maintainer command, with a synthetic private inbox."""

import io
import json
import subprocess
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from threading import Event
from zipfile import ZipFile

import pytest
from test_feedback import channel  # noqa: F401

from giwrvu import feedback
from giwrvu.cli import main
from giwrvu.desktop import sharing
from giwrvu.settings import load_settings

MARKER = "violetprivateword"


def case(n, *, version=1, held=False, alias=False, wrong=False, gold=True):
    return {
        "case": f"{n:032x}",
        "version": f"{version:064x}",
        "text": f"synthetic {n} {MARKER}",
        "procedure_type": "sample",
        "first_reading": json.dumps({"Done": ["before"] if wrong else []}),
        "second_reading": None,
        "final_actions": json.dumps(
            [{"action_id": "after", "source": "manual", "written": True}]
        ),
        "removed": "[]",
        "outcome": "edited" if gold else "accepted",
        "tier": "gold" if gold else "silver",
        "holdout": int(held),
        "audit_skipped": 0,
        "alias_from_holdout": int(alias),
        "matcher_version": "a" * 64,
        "model_version": None,
        "saved_phrases": []
        if wrong
        else [
            {
                "context": "sample",
                "phrase": MARKER,
                "action_id": "after",
                "from_holdout": held or alias,
            }
        ],
    }


def message(n):
    return {
        "kind": "feedback",
        "schema": 1,
        "id": f"{n:032x}",
        "created_at": "2026-02-01T00:00:00+00:00",
        "version": "v0.11.3",
        "page": "Review",
        "text": MARKER,
        "attachment": {
            "reference": "c" * 32,
            "text": MARKER,
            "first_reading": {"Done": [], "Not done": [], "History": [], "Planned": []},
        },
    }


def report():
    contents = io.BytesIO()
    with ZipFile(contents, "w") as archive:
        archive.writestr("report.json", json.dumps({"description": MARKER}))
    return contents.getvalue()


class Receiver:
    def __init__(self, root):
        self.root = root
        self.day = date(2027, 1, 1)
        self.deliveries = {}
        self.toasts = []
        self.commands = []
        self.offline = self.unreachable = False

    def send(self, data):
        payload = data if isinstance(data, bytes) else json.dumps(data).encode()
        key = f"{len(self.deliveries):040x}"
        self.deliveries[key] = sharing.seal(payload)

    def windows(self, args, **kwargs):
        assert args[0].lower().endswith("powershell.exe")
        assert not kwargs.get("shell") and kwargs["timeout"] > 0
        text = kwargs["input"]
        self.toasts.append(text if isinstance(text, str) else text.decode())
        self.commands.append(args)
        if self.unreachable:
            raise FileNotFoundError(MARKER)
        return subprocess.CompletedProcess(args, 0, b"OK", b"")

    def incoming(self, seen):
        if self.offline:
            raise OSError(MARKER)
        yield from (
            (key, data) for key, data in self.deliveries.items() if key not in seen
        )

    def run(self, task="check"):
        return main(["feedback", task], root=self.root)

    def settings(self, fields):
        path = self.root / "private/data/settings.toml"
        path.parent.mkdir(exist_ok=True)
        path.write_text(
            'fee_schedule_release="SAMPLE"\ncredit_mode="full"\ndate_precision="day"\n[feedback_check]\n'
            + fields
        )

    def log(self):
        return (self.root / "private/feedback/check.jsonl").read_text()


@pytest.fixture
def receiver(channel, monkeypatch):  # noqa: F811
    owner, _ = channel
    job = Receiver(owner)
    monkeypatch.setattr(feedback, "today", lambda: job.day, raising=False)
    monkeypatch.setattr(feedback, "incoming", job.incoming)
    monkeypatch.setattr(subprocess, "run", job.windows)
    return job


def test_counts_only_and_once_even_when_resealed(receiver, capsys):
    job = receiver
    problem = report()
    for _ in range(2):
        job.send(problem)
        job.send(message(1))
    job.send([case(1)])
    job.send({"kind": "sharing", "schema": 1, "cases": [case(2)], "usage": []})
    assert job.run() == job.run() == 0
    assert len(job.toasts) == 1
    assert "Messages 1" in job.toasts[0] and "Problem reports 1" in job.toasts[0]
    job.send(message(2))
    assert job.run() == 0 and len(job.toasts) == 2
    assert "Problem reports" not in job.toasts[-1]
    output = capsys.readouterr()
    assert "New case versions 2" in output.out and "New saved phrases 1" in output.out
    assert job.commands[0] == job.commands[1]
    assert job.toasts[0] not in str(job.commands)
    log = job.log()
    assert len(log.splitlines()) == 3
    for line in log.splitlines():
        assert all(type(value) is int for value in json.loads(line).values())
    for text in (output.out, output.err, log, *job.toasts, str(job.commands)):
        assert MARKER not in text and "a" * 64 not in text and "c" * 32 not in text


def test_retry_after_windows_failure_including_nonzero_exit(
    receiver, monkeypatch, capsys
):
    job = receiver
    job.send(message(1))
    job.unreachable = True
    assert job.run() == 1
    job.unreachable = False
    with monkeypatch.context() as patch:
        patch.setattr(
            subprocess,
            "run",
            lambda args, **kw: subprocess.CompletedProcess(
                args, 1, b"", MARKER.encode()
            ),
        )
        assert job.run() == 1
    assert job.run() == job.run() == 0
    assert job.toasts == ["Messages 1"] * 2
    output = capsys.readouterr()
    assert "Windows" in output.err
    assert MARKER not in output.err + output.out + job.log()


def test_silence_from_delivery_not_successful_check_or_first_start(receiver):
    job = receiver
    assert job.run() == 0
    job.day += timedelta(days=60)
    assert job.run() == 0 and not job.toasts
    job.send([case(1)])
    assert job.run("pull") == 0
    job.day += timedelta(days=13)
    assert job.run() == 0 and not job.toasts
    job.day += timedelta(days=1)
    assert job.run() == 0 and "14 days" in job.toasts[-1]
    job.day += timedelta(days=1)
    assert job.run() == 0 and len(job.toasts) == 1
    job.send([case(2)])
    assert job.run() == 0
    job.day += timedelta(days=14)
    assert job.run() == 0 and len(job.toasts) == 2


def test_consecutive_local_days_and_success_even_on_same_day(receiver, capsys):
    job = receiver
    job.offline = True
    assert job.run() == job.run() == 1 and not job.toasts
    job.day += timedelta(days=1)
    assert job.run() == job.run() == 1
    assert len(job.toasts) == 1 and "2 days" in job.toasts[0]
    job.day += timedelta(days=1)
    assert job.run() == 1 and len(job.toasts) == 1
    job.offline = False
    assert job.run("pull") == 0
    job.offline = True
    assert job.run() == 1 and len(job.toasts) == 1
    job.day += timedelta(days=1)
    assert job.run() == 1 and len(job.toasts) == 2
    output = capsys.readouterr()
    assert MARKER not in output.out + output.err + job.log() + str(job.toasts)


def test_failed_delivery_keeps_valid_arrivals_and_counts_failure(receiver):
    job = receiver
    job.deliveries["f" * 40] = b"broken"
    job.send(message(3))
    assert job.run() == 1 and job.toasts == ["Messages 1"]
    job.day += timedelta(days=1)
    assert job.run() == 1 and "2 days" in job.toasts[-1]
    job.deliveries.pop("f" * 40)
    assert job.run() == 0 and len(job.toasts) == 2


def test_interrupted_pull_keeps_received_counts(receiver, monkeypatch, capsys):
    job = receiver
    job.send(message(1))

    def partial(seen):
        yield from job.incoming(seen)
        raise OSError(MARKER)

    with monkeypatch.context() as patch:
        patch.setattr(feedback, "incoming", partial)
        assert job.run() == 1
    log = json.loads(job.log())
    assert log["messages"] == log["failures"] == 1
    assert job.run() == 0 and job.toasts == ["Messages 1"]
    output = capsys.readouterr()
    assert MARKER not in output.out + output.err + job.log()


def test_invalid_older_reading_cannot_block_a_new_message(receiver, capsys):
    job = receiver
    prior = dict(case(1), first_reading=MARKER)
    with feedback.inbox(feedback.directory(job.root)) as db, db:
        db.execute("INSERT INTO received VALUES ('old')")
        db.execute(
            "INSERT INTO cases VALUES (?,?,?)",
            (prior["case"], prior["version"], json.dumps(prior)),
        )
    job.send(message(1))
    assert job.run() == 0 and job.toasts == ["Messages 1"]
    assert json.loads(job.log())["training_gold"] == 0
    output = capsys.readouterr()
    assert MARKER not in output.out + output.err + job.log()


def test_distinct_corrections_only_without_held_or_inherited_words(receiver, capsys):
    job = receiver
    for i, wrong in ((1, False), (11, True)):
        cases = [
            case(i),
            case(i + 1),
            case(i, version=2),
            case(i + 2, held=True),
            case(i + 3, alias=True),
            case(i + 4, gold=False),
        ]
        if wrong:
            for r in cases:
                r.update(first_reading='{"Done":["before"]}', saved_phrases=[])
        job.send(cases)
    assert job.run() == 0 and not job.toasts
    job.send([case(6)])
    assert job.run() == 0 and job.toasts == ["Repeated phrases 1"]
    job.send([case(7), case(16, wrong=True)])
    assert job.run() == 0 and job.toasts[-1] == "Repeated readings 1"
    assert job.run() == 0 and len(job.toasts) == 2
    out = capsys.readouterr()
    assert MARKER not in out.out + out.err + job.log() + str(job.toasts)


def test_unread_whole_note_and_written_only_target(receiver):
    job = receiver
    rows = [
        dict(case(n), text=MARKER.upper() if n == 1 else MARKER, saved_phrases=[])
        for n in range(1, 4)
    ]
    for n in range(4, 7):
        rows.append(
            dict(
                case(n),
                saved_phrases=[],
                final_actions=json.dumps(
                    [
                        {"action_id": "after", "source": "manual", "written": False},
                        {"action_id": "default", "source": "default"},
                    ]
                ),
            )
        )
    job.send(rows)
    assert job.run() == 0 and job.toasts == ["Repeated phrases 1"]


def test_gold_thresholds_count_cases_once_and_reset_at_retrain(receiver):
    job = receiver
    job.settings(
        "training_gold=2\nholdout_gold=1\ncorrections=10\nquiet_days=5\nfailure_days=3\n"
    )
    assert load_settings(job.root).feedback_check.quiet_days == 5
    job.send(
        [
            case(1),
            case(1, version=2),
            case(2, held=True),
            case(3, gold=False),
            case(4, alias=True),
        ]
    )
    assert job.run() == 0 and not job.toasts
    job.send([case(3, version=2)])
    assert (
        job.run() == 0
        and "Gold labels 2" in job.toasts[0]
        and "holdout 1" in job.toasts[0]
    )
    assert job.run() == 0 and len(job.toasts) == 1
    job.settings(
        'training_gold=2\nholdout_gold=1\ncorrections=10\nlast_retrain="2027-01-01"\n'
    )
    job.day += timedelta(days=1)
    job.send([case(1, version=3), case(5), case(6, held=True)])
    assert job.run() == 0 and len(job.toasts) == 1
    job.send([case(7)])
    assert job.run() == 0 and len(job.toasts) == 2


def test_default_gold_limits_and_bad_local_configuration(receiver, capsys):
    job = receiver
    job.settings("corrections=false")
    assert job.run() == 1 and not job.toasts
    job.settings("corrections=300")
    job.send([case(n, held=n >= 200) for n in range(249)])
    assert job.run() == 0 and not job.toasts
    job.send([case(249, held=True)])
    assert (
        job.run() == 0
        and "Gold labels 200" in job.toasts[0]
        and "holdout 50" in job.toasts[0]
    )
    assert MARKER not in job.log() + capsys.readouterr().out


def test_parallel_pull_and_checks_preserve_notifications(receiver, monkeypatch):
    job = receiver
    job.send(message(7))
    entered, release = Event(), Event()

    def slow(seen):
        entered.set()
        assert release.wait(5)
        yield from job.incoming(seen)

    monkeypatch.setattr(feedback, "incoming", slow)
    with ThreadPoolExecutor(3) as pool:
        pull = pool.submit(job.run, "pull")
        assert entered.wait(3)
        checks = [pool.submit(job.run) for _ in range(2)]
        release.set()
        assert pull.result(timeout=5) == 0
        assert [c.result(timeout=5) for c in checks] == [0, 0]
    assert job.toasts == ["Messages 1"]


def test_existing_inbox_preserves_receipts_and_starts_clock_on_upgrade(receiver):
    job = receiver
    with feedback.inbox(feedback.directory(job.root)) as db, db:
        db.execute("INSERT INTO received VALUES ('old')")
        db.execute("INSERT INTO messages VALUES ('old',?)", (json.dumps(message(1)),))
        for row in (case(1), case(2, held=True)):
            db.execute(
                "INSERT INTO cases VALUES (?,?,?)",
                (row["case"], row["version"], json.dumps(row)),
            )
        for table in ("gold_receipts", "check_state", "notified_patterns"):
            db.execute(f"DROP TABLE {table}")
    job.settings("training_gold=1\nholdout_gold=1")
    assert job.run() == 0
    assert job.toasts == ["Gold labels 1, holdout 1"]
    job.day += timedelta(days=14)
    assert job.run() == 0
    assert job.toasts[-1] == "No deliveries for 14 days"


def test_later_version_removes_a_correction_and_two_readers_count_once(receiver):
    job = receiver

    def wrong(n):
        r = case(n, wrong=True)
        return dict(r, second_reading=r["first_reading"])

    job.send([wrong(1), wrong(2)])
    assert job.run() == 0 and not job.toasts
    job.send([dict(case(2, version=2), first_reading='{"Done":["after"]}'), wrong(3)])
    assert job.run() == 0 and not job.toasts
    job.send([wrong(4)])
    assert job.run() == 0 and job.toasts == ["Repeated readings 1"]


def test_no_receipt_on_failed_combined_notification(receiver, capsys):
    job = receiver
    job.settings("training_gold=1\nholdout_gold=1\ncorrections=1")
    job.send([case(1), case(2, held=True)])
    job.send(report())
    job.unreachable = True
    assert job.run() == 1
    job.unreachable = False
    assert job.run() == job.run() == 0
    assert len(job.toasts) == 2 and job.toasts[0] == job.toasts[1]
    for category in ("Problem reports 1", "Repeated phrases 1", "Gold labels 1"):
        assert category in job.toasts[-1]
    output = capsys.readouterr()
    assert MARKER not in output.out + output.err + str(job.toasts) + job.log()


def test_corrupt_delivery_does_not_poison_later_checks(receiver, capsys):
    job = receiver
    job.send([dict(case(1), first_reading=MARKER)])
    assert job.run() == 1
    job.deliveries.clear()
    job.send(message(1))
    assert job.run() == 0 and job.toasts == ["Messages 1"]
    output = capsys.readouterr()
    assert MARKER not in output.out + output.err + job.log()
