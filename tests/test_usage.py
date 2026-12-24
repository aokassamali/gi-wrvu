"""Synthetic Review, delivery and local reports. All uploads stay in memory."""

import io
import json
from datetime import UTC, datetime, timedelta
from threading import Event
from zipfile import ZipFile

import pytest
from fastapi.testclient import TestClient
from test_case_delete import confirm_fields
from test_desktop_web import appdir, client  # noqa: F401
from test_feedback import channel, decrypt, example  # noqa: F401
from test_reader_labels import work  # noqa: F401
from test_web import form, project  # noqa: F401

from giwrvu import feedback, usage
from giwrvu.cli import main
from giwrvu.desktop import sharing, support
from giwrvu.desktop import usage as local
from giwrvu.desktop.web import Desktop
from giwrvu.extract.reader import Reading
from giwrvu.intake import connect
from giwrvu.web.app import create_app

VERSION = "v0.11.3"
REF = "d" * 32


def event(name, **values):
    return dict(
        event=name,
        version=VERSION,
        time=datetime.now(UTC).isoformat(timespec="microseconds"),
        **values,
    )


def envelope(rows):
    return {"kind": "sharing", "schema": 1, "usage": rows, "cases": []}


def samples():
    for name in (
        "case_added",
        "case_edited",
        "case_parked",
        "case_undone",
        "audit_answered",
        "audit_skipped",
    ):
        yield event(name, case=REF)
    yield event("case_confirmed", case=REF, seconds=140.5, capped=False)
    yield event("case_confirmed", case="b" * 32)
    for action in ("shown", "answered", "changed"):
        yield event("question_" + action, question="screening", case=REF)
    yield event("reader_finished", case=REF, seconds=3.25, agreed=True)
    for name in ("reader_timeout", "reader_unavailable"):
        yield event(name, case=REF, seconds=5)
    for name in ("sharing", "update", "backup", "medicare_load"):
        yield event(name, worked=True)
        yield event(name, worked=False, error="other")
    yield event("page_opened", page="Review")


def test_closed_schema_checks_every_event_and_field():
    rows = list(samples())
    for row in rows:
        usage.validate(row)
        for field in (
            "note",
            "code",
            "phrase",
            "site",
            "date",
            "setting",
            "count",
            "action",
            "search",
            "procedure_type",
        ):
            with pytest.raises(ValueError):
                usage.validate(dict(row, **{field: "private words"}))
        for field in row:
            with pytest.raises(ValueError):
                usage.validate(dict(row, **{field: "private words"}))
    for invalid in (
        event("unknown"),
        event("backup", worked=1),
        event("backup", worked=False),
        event("backup", worked=True, error="other"),
        event("page_opened", page="Review", case=REF),
        event("case_confirmed", seconds=1801, capped=True),
        event("case_confirmed", seconds=40, capped=True),
        event("case_confirmed", seconds=False, capped=False),
        event("case_confirmed", seconds=10),
        event("case_confirmed", capped=False),
        event("reader_finished", seconds=1, agreed=1),
        event("reader_timeout", seconds=float("nan")),
        event("reader_unavailable", seconds=-1),
        event("reader_timeout", seconds=float("inf")),
        event("question_changed", question="needs:private"),
        event("case_edited", case="Z0001"),
        dict(rows[0], time="2099-02-03"),
        dict(rows[0], version="v1.2.3 secret"),
        dict(rows[0], case=["wrong"]),
        dict(rows[0], event=[]),
        None,
        [],
    ):
        with pytest.raises(ValueError):
            usage.validate(invalid)


@pytest.fixture
def installed(appdir, work, channel):  # noqa: F811
    appdir.db = work.database
    # The sample log replaces the original database. Run the installed
    # app's migrations on it too, including the Medicare revisions table.
    appdir.prepare()
    desktop = Desktop(appdir, appdir.home, {}, lambda: None)
    return desktop, channel


def open_log(desktop, reader=None, timeout=1):
    return TestClient(
        create_app(
            desktop.store.db,
            root=desktop.store.home,
            desktop=desktop,
            second_reader=reader,
            reader_timeout=timeout,
        )
    )


def entries(log):
    log.wait()
    with connect(log.path, read_only=True) as db:
        return [
            dict(
                json.loads(r["payload"]),
                **({"case": r["reference"]} if r["reference"] else {}),
            )
            for r in db.execute("SELECT * FROM events ORDER BY id")
        ]


def enable(web):
    result = web.post(
        "/sharing/consent",
        data={"choice": "on", "usage": "yes"},
        follow_redirects=False,
    )
    assert result.status_code == 303
    web.app.state.desktop.sharing.wait()


def send(service):
    service.start()
    service.wait()
    assert not service.busy


def test_full_review_only_logs_closed_values_and_sends_with_case(
    installed, monkeypatch
):
    desktop, (owner, uploads) = installed
    store = desktop.store
    with connect(store.db) as db:
        db.execute("UPDATE sites SET name='amber-facility'")
        db.execute(
            "INSERT INTO personal_aliases(context,phrase,action_id,from_holdout) VALUES('colon','magentaword','piece',0)"
        )
    with open_log(desktop) as web:
        web.get("/guide")
        page = web.get("/settings")
        assert "usage" in page.text.lower() and 'name="usage" value="yes"' in page.text
        enable(web)
        assert not uploads
        log = desktop.usage
        assert web.post(
            "/settings/contract", data={"base_salary": "87654.32"}
        ).is_success
        review = web.post("/add", data=form("magentaword"))
        assert review.is_success
        assert 'data-question="screening"' in review.text
        web.post("/review/1/shown", data={"question": "screening"})
        web.post("/review/1/shown", data={"question": "unsafe"})
        with connect(store.db) as db:
            ref = db.execute("SELECT reference FROM feedback_receipts").fetchone()[0]
            assert db.execute("SELECT code FROM case_lines").fetchone()[0] == "Z0002"
        web.get("/review", headers={"HX-Request": "true"})
        assert web.post("/review/1/screening", data={"screening": "none"}).is_success
        assert web.post("/review/1/change_answer", data={"index": "0"}).is_success
        web.post("/review/1/shown", data={"question": "screening"})
        assert web.post("/review/1/screening", data={"screening": "none"}).is_success
        assert web.post("/review/1/note", data={"note": "orchidcomment"}).is_success
        web.post("/review/1/later", data={"reason": "chartreusereason"})
        web.post("/review/1/resume")
        confirmed = web.post("/review/1/confirm")
        token = confirmed.context["undo"]["token"]
        assert web.post("/review/1/undo", data={"undo": token}).is_success
        assert web.post("/review/1/confirm").is_success
        page = web.get("/sharing/preview").text
        assert (
            "Case confirmed" in page
            and "Question shown" in page
            and "Screening" in page
        )
        assert "2000-01-01" not in page and "Guide opened" not in page
        send(desktop.sharing)
        assert len(uploads) == 1
        batch = json.loads(decrypt(owner, uploads[0]))
        assert batch["kind"] == "sharing" and batch["schema"] == 1
        assert batch["cases"][0]["case"] == ref
        events = batch["usage"]
        assert all(row.get("case", ref) == ref for row in events)
        assert not any(row.get("page") == "Guide" for row in events)
        names = [r["event"] for r in events]
        assert {
            "case_added",
            "case_edited",
            "case_parked",
            "case_undone",
            "reader_unavailable",
            "question_changed",
        } <= set(names)
        assert names.count("case_confirmed") == 2
        assert (
            sum(
                r.get("question") == "screening" and r["event"] == "question_shown"
                for r in events
            )
            == 2
        )
        assert names.count("question_answered") == 2
        for row in entries(log):
            usage.validate(row)
        for blob in (log.path.read_bytes(), json.dumps(events).encode()):
            for forbidden in (
                b"magentaword",
                b"Z0002",
                b"orchidcomment",
                b"amber-facility",
                b"2099-01-12",
                b"chartreusereason",
                b"87654",
                b"base_salary",
                b"piece",
                b"colon",
            ):
                assert forbidden not in blob
        with connect(log.path) as db:
            assert db.execute("SELECT count(*) FROM events WHERE sent").fetchone()[
                0
            ] == len(events)


def test_legacy_consent_no_or_yes_and_new_opt_in_only_sends_future(appdir, channel):  # noqa: F811
    owner, uploads = channel
    with client(appdir) as web:
        web.get("/accuracy")
        send(web.app.state.desktop.sharing)
        assert not uploads
    (appdir.home / "sharing-enabled").write_text("yes")
    example(appdir.db)
    with client(appdir) as web:
        desktop = web.app.state.desktop
        desktop.sharing.wait()
        assert not json.loads(decrypt(owner, uploads[0]))["usage"]
        assert "/sharing/usage" in web.get("/add").text
        web.post("/sharing/usage", data={"choice": "no"})
        assert desktop.sharing.enabled
        assert "/sharing/usage" not in web.get("/add").text
        example(appdir.db, "purple")
        send(desktop.sharing)
        assert (
            len(uploads) == 2 and not json.loads(decrypt(owner, uploads[-1]))["usage"]
        )
    with client(appdir) as web:
        desktop = web.app.state.desktop
        desktop.sharing.wait()
        assert "/sharing/usage" not in web.get("/review").text
        assert len(uploads) == 2
        web.post("/sharing/consent", data={"choice": "pause"})
        enable(web)
        web.get("/visits")
        send(desktop.sharing)
        packet = json.loads(decrypt(owner, uploads[-1]))
        assert not packet["cases"] and [e["page"] for e in packet["usage"]] == [
            "Visits"
        ]
        web.get("/accuracy")
        web.post("/sharing/consent", data={"choice": "pause"})
        send(desktop.sharing)
        assert len(uploads) == 3
        enable(web)
        web.get("/add")
        send(desktop.sharing)
        assert [
            e["page"] for e in json.loads(decrypt(owner, uploads[-1]))["usage"]
        ] == ["Add cases"]


def test_old_consent_yes_retry_and_case_receipts(appdir, channel, monkeypatch):  # noqa: F811
    owner, uploads = channel
    (appdir.home / "sharing-enabled").write_text("yes")
    with client(appdir) as web:
        desktop = web.app.state.desktop
        web.get("/settings")
        web.post("/sharing/usage", data={"choice": "yes"}, follow_redirects=False)
        desktop.sharing.wait()
        assert "/sharing/usage" not in web.get("/add").text

        def fail(*args, **kwargs):
            raise OSError("privatemarker")

        with monkeypatch.context() as patch:
            patch.setattr(sharing, "upload", fail)
            send(desktop.sharing)
        assert not uploads and desktop.sharing.failed
        send(desktop.sharing)
        payload = json.loads(decrypt(owner, uploads[0]))
        assert not payload["cases"]
        assert [e.get("page") for e in payload["usage"] if "page" in e] == ["Add cases"]
        assert any(
            e["event"] == "sharing" and not e["worked"] for e in payload["usage"]
        )
        assert "privatemarker" not in str(payload)
        assert "desktop.last_sent" not in desktop.prefs()
        assert all(e["event"] == "sharing" for e in desktop.sharing.pending_usage())


@pytest.mark.parametrize("answer", ["yes", "no"])
def test_usage_choice_returns_to_current_page_and_query(installed, answer):
    desktop, _ = installed
    desktop.sharing.consent.write_text("yes")
    with open_log(desktop) as web:
        web.post("/add", data=form("colonoscopy"))
        page = web.get("/review?case_id=1&move=next")
        assert 'name="return_to" value="/review?case_id=1&amp;move=next"' in page.text
        response = web.post(
            "/sharing/usage",
            data={"choice": answer, "return_to": "/review?case_id=1&move=next"},
        )
        desktop.sharing.wait()
        assert (
            response.url.path == "/review"
            and response.url.query == b"case_id=1&move=next"
        )
        assert "/sharing/usage" not in response.text
        notice = (
            "Future usage sharing is on."
            if answer == "yes"
            else "Usage stays on this Mac."
        )
        assert notice in response.text
        assert notice not in web.get("/review").text
        assert desktop.sharing.enabled


@pytest.mark.parametrize(
    "target",
    [
        "https://example.org",
        "//example.org",
        "/\\example.org",
        "/%2fexample.org",
        "/\t/example.org",
        "/../outside",
        "javascript:foo",
    ],
)
def test_usage_choice_rejects_unsafe_return_path(installed, target):
    desktop, _ = installed
    desktop.sharing.consent.write_text("yes")
    with open_log(desktop) as web:
        response = web.post(
            "/sharing/usage",
            data={"choice": "no", "return_to": target},
            follow_redirects=False,
        )
        assert response.status_code == 303 and response.headers["location"] == "/"


def test_clock_correction_cannot_make_earlier_activity_eligible(installed, monkeypatch):
    desktop, (owner, uploads) = installed
    with open_log(desktop) as web:
        ahead = datetime.now(UTC) + timedelta(hours=1)
        with monkeypatch.context() as clock:
            clock.setattr(local, "now", lambda: ahead)
            web.get("/accuracy")
        enable(web)
        web.get("/visits")
        send(desktop.sharing)
        assert len(uploads) == 1
        assert [r["page"] for r in json.loads(decrypt(owner, uploads[0]))["usage"]] == [
            "Visits"
        ]


@pytest.mark.parametrize("lost_log", [False, True])
def test_reopen_with_prior_agreement(appdir, channel, lost_log):  # noqa: F811
    owner, uploads = channel
    with client(appdir) as web:
        web.get("/settings")
        enable(web)
        web.get("/guide")
        path = web.app.state.desktop.usage.path
    if lost_log:
        path.unlink()
    with client(appdir) as web:
        service = web.app.state.desktop.sharing
        service.wait()
        if lost_log:
            assert not uploads
        else:
            rows = json.loads(decrypt(owner, uploads[0]))["usage"]
            assert [row["page"] for row in rows] == ["Guide"]
        web.get("/visits")
        send(service)
        rows = json.loads(decrypt(owner, uploads[-1]))["usage"]
        assert [row["page"] for row in rows if "page" in row] == ["Visits"]


@pytest.mark.parametrize("action", ["pause", "delete"])
def test_changed_queue_stops_upload_before_put(installed, monkeypatch, action):
    desktop, (owner, uploads) = installed
    started, finish = Event(), Event()

    def blocked(data, *, current):
        started.set()
        finish.wait(4)
        if not current():
            raise sharing.ChangedBatch
        uploads.append(data)

    with open_log(desktop) as web:
        enable(web)
        web.post("/add", data=form("colonoscopy"))
        ref = next(e["case"] for e in entries(desktop.usage) if "case" in e)
        monkeypatch.setattr(sharing, "upload", blocked)
        desktop.sharing.start()
        try:
            assert started.wait(2)
            if action == "pause":
                web.post("/sharing/consent", data={"choice": "pause"})
            else:
                web.post("/review/1/delete", data=confirm_fields(web, 1))
        finally:
            finish.set()
        desktop.sharing.wait()
        assert not uploads
        with connect(desktop.usage.path) as db:
            assert not db.execute("SELECT 1 FROM events WHERE sent").fetchone()
        send(desktop.sharing)
        if action == "delete":
            assert len(uploads) == 1 and ref.encode() not in decrypt(owner, uploads[0])
        else:
            assert not uploads


def test_visible_question_and_usage_only_delivery_exclude_case_content(installed):
    desktop, (owner, uploads) = installed
    with open_log(desktop) as web:
        enable(web)
        result = web.post("/add", data=form("ultramarineword"))
        question = result.context["cards"][0]["questions"][0]["key"]
        web.get("/review", headers={"HX-Request": "true"})
        web.get("/review?search=marigoldword")
        web.post("/review/1/shown")
        assert (
            web.post(
                "/review/1/later",
                data={"reason": "vermilionword"},
                follow_redirects=False,
            ).status_code
            == 303
        )
        send(desktop.sharing)
        data = decrypt(owner, uploads[0])
        packet = json.loads(data)
        assert not packet["cases"]
        assert [
            r["question"] for r in packet["usage"] if r["event"] == "question_shown"
        ] == [question]
        for blob in (desktop.usage.path.read_bytes(), data):
            for word in (
                b"ultramarineword",
                b"marigoldword",
                b"vermilionword",
                b"Z0001",
                b"2099-01-12",
                b"colon",
            ):
                assert word not in blob


def test_invalid_local_entries_cannot_supply_a_reference_or_timing(installed):
    desktop, (owner, uploads) = installed
    with open_log(desktop) as web:
        enable(web)
        web.post("/add", data=form("colonoscopy"))
        log = desktop.usage
        log.case(1, "case_confirmed", seconds=123)
        assert not any(e["event"] == "case_confirmed" for e in entries(log))
        with connect(log.path) as db:
            for row in (
                event("case_added", case=REF),
                event("backup", worked=True, text="private"),
            ):
                db.execute(
                    "INSERT INTO events(time,payload) VALUES (?,?)",
                    (row["time"], json.dumps(row)),
                )
        send(desktop.sharing)
        data = decrypt(owner, uploads[0])
        assert REF.encode() not in data and b"private" not in data
        assert any(e["event"] == "case_added" for e in json.loads(data)["usage"])


def test_delayed_writes_survive_deletion_without_a_reference(installed):
    desktop, _ = installed
    with open_log(desktop) as web:
        log = desktop.usage
        finish = Event()
        log.writer.submit(finish.wait, 6)
        try:
            web.post("/add", data=form("colonoscopy"))
            web.post("/review/1/later", data={"reason": "review"})
            assert web.post("/review/1/delete", data=confirm_fields(web, 1)).is_success
            web.post("/add", data=form("colonoscopy"))
            with connect(desktop.store.db) as db:
                ref = db.execute("SELECT reference FROM feedback_receipts").fetchone()[
                    0
                ]
        finally:
            finish.set()
        rows = entries(log)
        assert len([e for e in rows if e["event"] == "case_added"]) == 2
        assert (
            len(
                [e for e in rows if e["event"] == "case_added" and e.get("case") == ref]
            )
            == 1
        )
        assert all("case" not in e for e in rows if e["event"] == "case_parked")


def test_only_full_pages_and_problem_report_unchanged(appdir, channel):  # noqa: F811
    with client(appdir) as web:
        log = web.app.state.desktop.usage
        support.log(appdir, "start")
        expected = support.recent(appdir)
        for _ in range(110):
            web.get("/add?search=chartreuse")
        web.get("/add", headers={"HX-Request": "true"})
        web.get("/settings", headers={"X-GI-Probe": "1"})
        web.get("/static/tracker.js")
        web.get("/sharing/status")
        web.get("/reader/status")
        web.get("/review", headers={"HX-Request": "true"})
        rows = entries(log)
        assert len(rows) == 110 and all(
            e["event"] == "page_opened" and e["page"] == "Add cases" for e in rows
        )
        result = web.post("/desktop/report")
        with ZipFile(io.BytesIO(result.content)) as archive:
            assert set(archive.namelist()) == {"report.json", "events.json"}
            assert json.loads(archive.read("events.json")) == expected
            assert b"usage" not in archive.read(
                "report.json"
            ) and b"page_opened" not in archive.read("events.json")


@pytest.mark.parametrize("mode", ["preview", "demo"])
def test_no_usage_even_locally_in_demo_or_preview(appdir, channel, mode):  # noqa: F811
    with client(appdir, **{mode: True}) as web:
        web.get("/add")
        web.post("/add", data=form("blue"))
        web.post("/desktop/backup")
        web.get("/review")
        web.app.state.desktop.usage.wait()
    assert not (appdir.home / "logs/usage.sqlite3").exists()
    assert not channel[1]


def test_failure_inside_logging_and_slow_writes_cannot_block_confirmation(
    installed, monkeypatch
):
    desktop, _ = installed
    with open_log(desktop) as web:
        start, finish = Event(), Event()

        def broken(*args):
            start.set()
            finish.wait(4)
            raise OSError("lost")

        monkeypatch.setattr(desktop.usage, "_write", broken)
        try:
            web.post("/add", data=form("colonoscopy"))
            assert start.wait(2)
            assert web.post("/review/1/confirm").is_success
            with connect(desktop.store.db) as db:
                assert (
                    db.execute("SELECT status FROM cases").fetchone()[0] == "confirmed"
                )
        finally:
            finish.set()
        desktop.usage.wait()
        assert not desktop.usage.path.exists() or not entries(desktop.usage)


def test_bulk_confirm_timers_cap_and_delete_only_scrubs_pending(installed, monkeypatch):
    desktop, (owner, uploads) = installed
    with open_log(desktop) as web:
        enable(web)
        log = desktop.usage
        web.post("/add", data=form("colonoscopy\ncolonoscopy"))
        assert not web.post(
            "/review/1/confirm_clear", data={"expected": "3"}
        ).is_success
        assert not [r for r in entries(log) if r["event"] == "case_confirmed"]
        later = datetime.now(UTC) + timedelta(hours=9)
        monkeypatch.setattr(local, "now", lambda: later)
        page = web.post("/review/1/confirm_clear", data={"expected": "2"})
        rows = [r for r in entries(log) if r["event"] == "case_confirmed"]
        assert len(rows) == 2 and rows[0]["capped"] and rows[0]["seconds"] == 1800
        assert "seconds" not in rows[1] and "capped" not in rows[1]
        preview = web.get("/sharing/preview").text
        assert (
            "Case confirmed without opening" in preview
            and "1800 seconds (capped)" in preview
        )
        send(desktop.sharing)
        delivered = json.loads(decrypt(owner, uploads[0]))["usage"]
        assert rows == [e for e in delivered if e["event"] == "case_confirmed"]
        token = page.context["undo"]["token"]
        web.post("/review/1/undo", data={"undo": token})
        ref = rows[0]["case"]
        assert web.post("/review/1/delete", data=confirm_fields(web, 1)).is_success
        pending = desktop.sharing.pending_usage()
        assert any(e["event"] == "case_undone" and "case" not in e for e in pending)
        assert all(e.get("case") != ref for e in pending)
        assert any(r.get("case") == ref for r in entries(log))
        with connect(log.path) as db:
            assert not db.execute(
                "SELECT 1 FROM events WHERE reference=? AND NOT sent", (ref,)
            ).fetchone()


@pytest.mark.parametrize("open_second", [False, True])
def test_only_open_cards_are_timed_from_first_open(installed, monkeypatch, open_second):
    desktop, _ = installed
    clock = datetime.now(UTC)
    monkeypatch.setattr(local, "now", lambda: clock)
    with open_log(desktop) as web:
        page = web.post("/add", data=form("\n".join(["colonoscopy"] * 4)))
        assert page.context["opened"] == 1
        clock += timedelta(seconds=30)
        web.get("/review")
        if open_second:
            web.post("/review/2/shown")
        clock += timedelta(seconds=6)
        if open_second:
            web.post("/review/2/shown")
        web.post("/review/3/shown", data={"question": "invalid"})
        clock += timedelta(seconds=4)
        assert web.post("/review/1/confirm_clear", data={"expected": "4"}).is_success
        rows = [r for r in entries(desktop.usage) if r["event"] == "case_confirmed"]
        timed = [40, 10] if open_second else [40]
        assert len(rows) == 4
        assert [r["seconds"] for r in rows[: len(timed)]] == timed
        assert all(not r["capped"] for r in rows[: len(timed)])
        for row in rows[len(timed) :]:
            assert "seconds" not in row and "capped" not in row


def test_reading_poll_does_not_time_a_case_or_show_a_question(installed):
    desktop, _ = installed
    finish = Event()

    class Reader:
        version = "a" * 64

        def read(self, text, context):
            finish.wait(5)
            return Reading(frozenset(["piece"]))

    with open_log(desktop, Reader(), timeout=6) as web:
        try:
            page = web.post("/add", data=form("colonoscopy"))
            assert page.context["opened"] is None
        finally:
            finish.set()
        web.app.state.reader.drain()
        log = desktop.usage
        before = entries(log)
        response = web.get("/review/readings?case_id=1&waiting=1")
        assert "Which is right?" in response.text and entries(log) == before
        with connect(log.path, read_only=True) as db:
            assert not db.execute("SELECT 1 FROM timers").fetchone()
        web.post("/review/1/shown")
        assert entries(log)[-1]["question"] == "needs:readers_disagree"


def test_first_confirmation_controls_unopened_count_and_timing_threshold(capsys):
    rows = [
        event("case_confirmed", case=f"{i:032x}", seconds=i, capped=False)
        for i in range(4)
    ]
    rows.extend(
        [
            event("case_confirmed", case=REF),
            event("case_undone", case=REF),
            event("case_confirmed", case=REF, seconds=500, capped=False),
            event("case_confirmed", case="0" * 32),
        ]
    )
    usage.summary(rows)
    output = capsys.readouterr().out
    assert "Median seconds to confirm not enough data yet" in output
    assert "Confirmed without opening 1" in output
    usage.summary(
        [*rows, event("case_confirmed", case="a" * 32, seconds=4, capped=False)]
    )
    assert "Median seconds to confirm 2\n" in capsys.readouterr().out


def test_90_day_cleanup_only_once_daily_and_closed_runtime(appdir, monkeypatch):  # noqa: F811
    current = datetime.now(UTC)
    monkeypatch.setattr(local, "now", lambda: current)
    log = local.UsageLog(appdir, VERSION)
    try:
        log.emit("page_opened", page="Add cases")
        current += timedelta(days=2)
        log.emit("page_opened", page="Month")
        log.wait()
        current += timedelta(days=89)
        log.emit("page_opened", page="Review")
        log.emit("bad", date="secret")
        log.emit("page_opened", page="invalid")
        log.emit("case_added", case="wrong")
        log.emit("backup", worked=True, code="Z0001")
        assert [row["page"] for row in entries(log)] == ["Month", "Review"]
        with connect(log.path) as db:
            db.execute(
                "UPDATE events SET time=? WHERE id=(SELECT min(id) FROM events)",
                ((current - timedelta(days=91)).isoformat(),),
            )
        log.emit("page_opened", page="Guide")
        assert len(entries(log)) == 3
        current += timedelta(days=1)
        log.emit("page_opened", page="Settings")
        assert [r["page"] for r in entries(log)] == ["Review", "Guide", "Settings"]
    finally:
        log.close()


def test_receipts_strict_validation_and_summary(channel, monkeypatch, capsys):  # noqa: F811
    owner, _ = channel

    def seal(value):
        return sharing.seal(json.dumps(value).encode())

    rows = list(samples())
    deliveries = [seal([]), seal(envelope(rows)), seal(envelope(rows))]
    monkeypatch.setattr(feedback, "incoming", lambda seen: enumerate(deliveries))
    assert main(["feedback", "pull"], root=owner) == 0
    pulled = capsys.readouterr().out
    assert (
        f"New usage entries {len(rows)}" in pulled
        and REF not in pulled
        and "reader_timeout" not in pulled
    )
    assert main(["feedback", "usage"], root=owner) == 0
    out = capsys.readouterr().out
    assert "not enough data yet" in out and REF not in out and VERSION not in out
    invalid = [
        dict(envelope(rows), extra=1),
        dict(envelope(rows), schema=True),
        dict(envelope(rows), schema=2),
        dict(envelope(rows), kind="unknown"),
        dict(envelope(rows), cases={}),
        envelope([event("case_added", case="f" * 32), dict(rows[1], note="private")]),
        envelope([event("question_shown", question="unsafe")]),
        envelope([event("case_confirmed", seconds=2)]),
        envelope([event("case_confirmed", capped=True)]),
    ]
    deliveries[:] = [seal(item) for item in invalid]
    assert main(["feedback", "pull"], root=owner) == 1
    output = capsys.readouterr()
    assert (
        "New usage entries 0" in output.out and "private" not in output.out + output.err
    )
    with feedback.inbox(feedback.directory(owner)) as db:
        assert db.execute("SELECT count(*) FROM usage_events").fetchone()[0] == len(
            rows
        )
    more = []
    for i in range(4):
        ref = f"{i:032x}"
        more.extend(
            [
                event("case_added", case=ref),
                event("case_confirmed", case=ref, seconds=10 * (i + 1), capped=False),
            ]
        )
    more.append(event("reader_finished", case=REF, seconds=5, agreed=False))
    deliveries[:] = [seal(envelope(more))]
    assert main(["feedback", "pull"], root=owner) == 0
    capsys.readouterr()
    assert main(["feedback", "usage"], root=owner) == 0
    out = capsys.readouterr().out
    for label in (
        "Cases per week",
        "Median seconds to confirm 30",
        "Confirmed without opening 1",
        "Screening",
        "50%",
        "Timeouts 1",
        "other",
        "Days since last open 0",
    ):
        assert label in out
    assert REF not in out and VERSION not in out


def test_reader_results_audits_and_operations(installed, monkeypatch):
    from giwrvu import labels

    desktop, _ = installed

    class Reader:
        version = "a" * 64

        def read(self, text, context):
            if text == "violet":
                raise TimeoutError
            return Reading(frozenset(["piece"]))

    monkeypatch.setattr(labels, "sample", lambda key, kind: kind == "audit")
    with open_log(desktop, Reader()) as web:
        for case in ("token", "token", "colonoscopy", "violet"):
            web.post("/add", data=form(case))
        web.app.state.reader.drain()
        web.post("/review/1/reader_audit", data={"decision": "yes"})
        web.post("/review/2/reader_audit", data={"decision": "skip"})
        web.post("/desktop/backup")
        desktop.usage.outcome("medicare_load")
        desktop.usage.outcome("medicare_load", OSError("unsafe"))
        desktop.usage.outcome("update", ValueError("unsafe"))
        rows = entries(desktop.usage)
        assert [r["agreed"] for r in rows if r["event"] == "reader_finished"] == [
            True,
            True,
            False,
        ]
        assert {
            "reader_timeout",
            "audit_answered",
            "audit_skipped",
            "backup",
            "update",
            "medicare_load",
        } <= {r["event"] for r in rows}
        assert "unsafe" not in str(rows)
        assert [e["worked"] for e in rows if e["event"] == "medicare_load"] == [
            True,
            False,
        ]


def test_installed_backup_and_update_failure_types(appdir, monkeypatch):  # noqa: F811
    from giwrvu.desktop import launch, storage

    (appdir.home / "current").mkdir()
    (appdir.home / "current/release.json").write_bytes(
        (appdir.home / "release.json").read_bytes()
    )
    launcher = launch.Launcher(appdir.home)
    monkeypatch.setattr(launch.signal, "signal", lambda *_: None)
    monkeypatch.setattr(launch, "check", lambda *_: ("v0.12.0", "new"))
    monkeypatch.setattr(launcher, "server", lambda *_: None)

    def broken(*args, **kwargs):
        raise OSError("privatemarker")

    monkeypatch.setattr(launch.updates, "fetch", broken)
    with connect(appdir.db) as db:
        db.execute("INSERT INTO app_settings VALUES ('desktop.auto','yes')")
    launcher.run()
    with client(appdir) as web:
        monkeypatch.setattr(storage, "snapshot", broken)
        with pytest.raises(OSError):
            appdir.backup()
        rows = entries(web.app.state.desktop.usage)
    assert any(r["event"] == "update" and not r["worked"] for r in rows)
    assert [r["worked"] for r in rows if r["event"] == "backup"] == [True, True, False]
    assert "privatemarker" not in str(rows)
