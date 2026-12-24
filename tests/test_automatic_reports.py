"""Synthetic errors, simulated time and in-memory encrypted deliveries only."""

import json
import socket
import sqlite3
from datetime import UTC, datetime, timedelta
from threading import Event
from urllib.error import URLError

import pytest
from test_desktop_web import appdir, client  # noqa: F401
from test_feedback import channel, decrypt, example  # noqa: F401
from test_feedback_check import receiver  # noqa: F401
from test_usage import enable, entries, envelope, event, send

from giwrvu import usage
from giwrvu.desktop import launch, sharing, support
from giwrvu.desktop import usage as local

MARKERS = ("violet-note-marker", "Z0001", "madeup-phrase-marker", "/tmp/private-marker")


def errors(local_log):
    return [row for row in entries(local_log) if row["event"] == "app_error"]


def agree(web):
    enable(web)
    response = web.post(
        "/sharing/errors", data={"choice": "yes"}, follow_redirects=False
    )
    assert response.status_code == 303


def test_page_error_drops_exception_values_everywhere(
    appdir,  # noqa: F811
    channel,  # noqa: F811
    monkeypatch,
    caplog,
):
    owner, uploads = channel
    with client(appdir) as web:
        state = web.app.state.desktop
        agree(web)

        def crash(*args):
            raise sqlite3.OperationalError(" ".join(MARKERS))

        monkeypatch.setattr("giwrvu.web.settings.row_states", crash)
        page = web.get("/settings?secret=violet-note-marker")
        assert page.status_code == 500
        assert "Something went wrong. Your saved cases are safe." in page.text
        assert "A technical report goes to Asad automatically." in page.text
        assert ">Go back</button>" in page.text
        (row,) = errors(state.usage)
        assert row["page"] == "Settings" and row["error"] == "OperationalError"
        assert row["count"] == 1 and 1 <= len(row["trace"]) <= 8
        assert row["trace"] == support.recent(appdir)[-1]["trace"]
        preview = web.get("/sharing/preview").text
        assert "OperationalError" in preview and row["trace"][-1] in preview
        send(state.sharing)
        report = json.loads(decrypt(owner, uploads[-1]))
        assert row in report["usage"]
        state.usage.wait()
        for marker in MARKERS:
            assert marker not in str(report) + preview + page.text + caplog.text
            for file in (appdir.home / "logs").iterdir():
                assert marker.encode() not in file.read_bytes()


def test_error_schema_is_closed_and_only_real_builtin_classes_are_named(appdir):  # noqa: F811
    local_log = local.UsageLog(appdir, "v1.0.0")
    try:
        fake = type("SecretError", (Exception,), {"__module__": "builtins"})
        local_log.error("Reader", fake(" ".join(MARKERS)))
        (row,) = errors(local_log)
        assert row["error"] == "Error" and row["trace"] == []
        usage.validate(row)
        for change in (
            {"error": "SecretError"},
            {"error": "timeout"},
            {"trace": ["giwrvu.note:1"]},
            {"trace": ["giwrvu.web.app:10"] * 9},
            {"trace": ["giwrvu.web.app:1/path"]},
            {"trace": "text"},
            {"page": "text"},
            {"case": "e" * 32},
            {"count": True},
            {"count": 0},
            {"line": 3},
            {"message": "note"},
            {"value": 4},
        ):
            with pytest.raises(ValueError):
                usage.validate(row | change)
    finally:
        local_log.close()


def test_browser_only_known_page_file_and_line(appdir, channel):  # noqa: F811
    with client(appdir) as web:
        state = web.app.state.desktop
        assert "/static/errors.js" in web.get("/review").text
        url = "/desktop/browser-error"
        data = {"page": "Review", "script": "tracker.js", "line": 42}
        assert (
            web.post(url, json=data, headers={"Origin": "https://invalid"}).status_code
            == 403
        )
        assert web.post(url, json=data, headers={"Origin": "null"}).status_code == 403
        for change in (
            {"line": True},
            {"line": -5},
            {"line": "1"},
            {"line": 1000000},
            {"page": "note"},
            {"script": "../tracker.js"},
            {"script": "unknown.js"},
            {"message": "note"},
            {"text": "note"},
            {"trace": []},
        ):
            assert web.post(url, json=data | change).status_code == 400
        assert web.post(
            url, json=data, headers={"Origin": "http://testserver"}
        ).is_success
        (row,) = errors(state.usage)
        assert {
            k: v for k, v in row.items() if k not in {"event", "time", "version"}
        } == dict(data, count=1)
        script = web.get("/static/errors.js").text
        for key in (
            "error",
            "htmx:responseError",
            "htmx:sendError",
            "htmx:timeout",
            'referrerPolicy: "origin"',
            'mode: "same-origin"',
        ):
            assert key in script
        assert ".message" not in script and ".value" not in script
        assert not channel[1]


@pytest.mark.parametrize("mode", ["demo", "preview"])
def test_no_errors_in_practice(appdir, channel, mode):  # noqa: F811
    with client(appdir, **{mode: True}) as web:
        assert "/static/errors.js" not in web.get("/add").text
        web.post(
            "/desktop/browser-error",
            json={"page": "Review", "script": "tracker.js", "line": 42},
        )
        web.app.state.desktop.error(ValueError("secret"), "Review")
    assert not (appdir.home / "logs/usage.sqlite3").exists()
    assert not channel[1]


@pytest.mark.parametrize("choice", ["yes", "no"])
def test_renew_consent_once_without_backfill_or_changing_old_usage(
    appdir,  # noqa: F811
    channel,  # noqa: F811
    choice,
):
    owner, uploads = channel
    with client(appdir) as web:
        state = web.app.state.desktop
        enable(web)
        state.usage.error("Review", KeyError("secret"))
        web.get("/add")
        send(state.sharing)
        assert all(
            row["event"] != "app_error"
            for row in json.loads(decrypt(owner, uploads[-1]))["usage"]
        )
        assert "/sharing/errors" in web.get("/review").text
        page = web.post("/sharing/errors", data={"choice": choice, "return_to": "/add"})
        assert page.url.path == "/add" and "/sharing/errors" not in page.text
        assert web.post("/sharing/errors", data={"choice": "yes"}).status_code == 400
        state.usage.error("Review", KeyError("secret"))
        visible = state.sharing.pending_usage()
        assert any(e["event"] == "page_opened" for e in visible)
        assert [e["count"] for e in visible if e["event"] == "app_error"] == (
            [1] if choice == "yes" else []
        )
    with client(appdir) as web:
        state = web.app.state.desktop
        state.sharing.wait()
        assert "/sharing/errors" not in web.get("/review").text
        packets = [json.loads(decrypt(owner, item)) for item in uploads]
        assert sum(
            e["count"] for p in packets for e in p["usage"] if e["event"] == "app_error"
        ) == (choice == "yes")
        web.post("/sharing/consent", data={"choice": "pause"})
        assert not state.sharing.pending_usage()
        enable(web)
        assert "/sharing/errors" in web.get("/review").text
        assert not any(e["event"] == "app_error" for e in state.sharing.pending_usage())


def test_error_cap_repeats_rollover_and_retention(appdir, monkeypatch):  # noqa: F811
    current = datetime(2026, 1, 1, tzinfo=UTC)
    monkeypatch.setattr(local, "now", lambda: current)
    local_log = local.UsageLog(appdir, "v1.0.0")
    try:
        for line in [*range(1, 54), 1, 1]:
            local_log.browser("Review", "tracker.js", line)
        rows = errors(local_log)
        assert len(rows) == 50 and rows[0]["count"] == 3
        current += timedelta(days=1)
        local_log.browser("Review", "tracker.js", 1)
        assert len(errors(local_log)) == 51
        current += timedelta(days=90)
        local_log.error("Startup", RuntimeError())
        assert [r["page"] for r in errors(local_log)] == ["Review", "Startup"]
    finally:
        local_log.close()


def test_receiver_accumulates_only_new_occurrences_and_sorts_newest_first(
    receiver,  # noqa: F811
    capsys,
):
    first = event(
        "app_error",
        page="Reader",
        error="ValueError",
        trace=["giwrvu.second_reader:101"],
        count=2,
    )
    newer = event("app_error", page="Review", script="tracker.js", line=42, count=1)
    newer["time"] = local.stamp(
        datetime.fromisoformat(first["time"]) + timedelta(days=1)
    )
    receiver.send(envelope([first, newer]))
    assert receiver.run("pull") == 0
    receiver.send(envelope([first]))
    assert receiver.run() == 0 and receiver.toasts == ["Errors 3"]
    receiver.send(envelope([dict(first, count=5)]))
    receiver.send(envelope([first]))
    assert receiver.run() == 0 and receiver.toasts == ["Errors 3", "Errors 3"]
    capsys.readouterr()
    assert receiver.run("usage") == 0
    out = capsys.readouterr().out
    assert out.index("tracker.js:42") < out.index("giwrvu.second_reader:101")
    assert "ValueError" in out and first["version"] in out and "× 5" in out
    receiver.send(envelope([dict(first, message="note")]))
    assert receiver.run() == 1 and len(receiver.toasts) == 2


@pytest.mark.parametrize("when", ["version", "prepare", "server"])
def test_failed_start_and_later_server_stop_wait_for_next_open(
    appdir,  # noqa: F811
    channel,  # noqa: F811
    monkeypatch,
    when,
):
    owner, uploads = channel
    with client(appdir) as web:
        agree(web)
    launcher = launch.Launcher(appdir.home)
    monkeypatch.setattr(launch.signal, "signal", lambda *_: None)
    monkeypatch.setattr(launch, "check", lambda *_: None)
    monkeypatch.setattr(launcher, "installed", lambda: "v0.11.0")

    def fail(*args):
        raise RuntimeError(" ".join(MARKERS))

    if when == "version":
        monkeypatch.setattr(launcher, "installed", fail)
    elif when == "prepare":
        monkeypatch.setattr(launcher.store, "prepare", fail)
    else:

        def server(options):
            launcher.ready.touch()
            fail()

        monkeypatch.setattr(launcher, "server", server)
    with pytest.raises(RuntimeError):
        launcher.run()
    assert not uploads
    with client(appdir) as web:
        web.app.state.desktop.sharing.wait()
        data = json.loads(decrypt(owner, uploads[-1]))
        (error,) = [e for e in data["usage"] if e["event"] == "app_error"]
        assert error["page"] == ("Server" if when == "server" else "Startup")
        if when == "version":
            assert error["version"] == "unknown"
        assert all(marker not in str(error) for marker in MARKERS)


@pytest.mark.parametrize(
    "failure,category",
    [
        (ConnectionResetError(), "connection"),
        (socket.gaierror(), "connection"),
        (TimeoutError(), "timeout"),
        (URLError(TimeoutError()), "timeout"),
    ],
)
def test_offline_delivery_and_update_keep_only_operation_failures(
    appdir,  # noqa: F811
    channel,  # noqa: F811
    monkeypatch,
    failure,
    category,
):
    def offline(*args, **kwargs):
        raise failure

    monkeypatch.setattr(launch.updates, "available", offline)
    monkeypatch.setattr(sharing, "upload", offline)
    with client(appdir) as web:
        state = web.app.state.desktop
        example(appdir.db)
        state.sharing.choose(True)
        state.sharing.wait()
        assert not state.check_updates(background=False)
        monkeypatch.setattr(state.messages, "cutoff", lambda: "9999")
        web.post("/feedback", data={"text": "contrast"})
        state.messages.wait()
        assert not state.messages.history()[0]["sent_at"]
        failed = [r for r in entries(state.usage) if r["event"] == "sharing"]
        assert failed and all(
            not r["worked"] and r["error"] == category for r in failed
        )
        assert not errors(state.usage)
        state.usage.error("Reader", TimeoutError())
        assert [r["page"] for r in errors(state.usage)] == ["Reader"]


def test_background_failures_are_closed(appdir, channel, monkeypatch):  # noqa: F811
    from test_web import form

    from giwrvu.desktop import storage, updates

    def fail(*args, **kwargs):
        raise OSError(" ".join(MARKERS))

    with client(appdir) as web:
        state = web.app.state.desktop
        agree(web)
        worker = web.app.state.reader
        worker.injected = type("Reader", (), {"read": fail, "version": "a" * 64})()
        web.post("/add", data=form("colonoscopy"))
        worker.drain()
        monkeypatch.setattr(storage, "snapshot", fail)
        with pytest.raises(OSError):
            appdir.backup()
        monkeypatch.setattr(state.medicare, "_accepted", fail)
        state.medicare.check()
        monkeypatch.setattr(updates, "available", fail)
        state.check_updates(background=False)
        monkeypatch.setattr(sharing, "upload", fail)
        send(state.sharing)
        rows = errors(state.usage)
        assert {row["page"] for row in rows} >= {
            "Backup",
            "Reader",
            "Medicare files",
            "Update",
            "Sharing",
        }
        assert all(marker not in str(rows) for marker in MARKERS)


def test_quick_error_pass_throttles_across_reopen_and_preserves_inflight_repeats(
    appdir,  # noqa: F811
    channel,  # noqa: F811
    monkeypatch,
):
    owner, uploads = channel
    current = datetime.now(UTC) + timedelta(minutes=1)
    monkeypatch.setattr(local, "now", lambda: current)
    with client(appdir) as web:
        state = web.app.state.desktop
        agree(web)
        example(appdir.db)
        state.usage.error("Reader", ValueError())
        original = sharing.upload

        def repeat(packet, *, current):
            state.usage.error("Reader", ValueError())
            state.usage.wait()
            assert current()
            original(packet)

        with monkeypatch.context() as patch:
            patch.setattr(sharing, "upload", repeat)
            state.sharing.start(errors_only=True)
            state.sharing.wait()
        packet = json.loads(decrypt(owner, uploads[0]))
        assert not packet["cases"] and [e["event"] for e in packet["usage"]] == [
            "app_error"
        ]
        assert len(state.sharing.pending().rows) == 1
        assert errors(state.usage)[0]["count"] == 2
        state.sharing.start(errors_only=True)
        state.sharing.wait()
        assert len(uploads) == 1
    current += timedelta(minutes=9)
    with client(appdir) as web:
        state = web.app.state.desktop
        state.sharing.wait()
        assert not any(
            e["event"] == "app_error"
            for e in json.loads(decrypt(owner, uploads[-1]))["usage"]
        )
        current += timedelta(minutes=1)
        state.sharing.start(errors_only=True)
        state.sharing.wait()
        (error,) = json.loads(decrypt(owner, uploads[-1]))["usage"]
        assert error["event"] == "app_error" and error["count"] == 2
        assert not any(e["event"] == "app_error" for e in state.sharing.pending_usage())


@pytest.mark.parametrize("include", [False, True])
def test_crash_feedback_is_optional_checked_and_linked_only_on_save(
    appdir,  # noqa: F811
    channel,  # noqa: F811
    monkeypatch,
    include,
    capsys,
):
    import re

    from giwrvu import feedback
    from giwrvu.cli import main

    owner, uploads = channel
    with client(appdir) as web:
        state = web.app.state.desktop

        def crash(*args):
            raise ValueError(" ".join(MARKERS))

        monkeypatch.setattr("giwrvu.web.settings.row_states", crash)
        page = web.get("/settings", headers={"HX-Request": "true"})
        assert page.status_code == 500
        assert "What were you doing?" in page.text and "Save feedback" in page.text
        assert (
            "Include technical details" in page.text
            and 'value="yes" checked' in page.text
        )
        assert "goes to Asad automatically" not in page.text
        incident = re.search('name="incident" value="([a-f0-9]{32})"', page.text)[1]
        data = {
            "incident": incident,
            "page": "Settings",
            "technical": "yes" if include else "",
        }
        assert (
            "Nothing has been saved"
            in web.post("/feedback", data=dict(data, text="1234567")).text
        )
        assert not state.messages.history() and not uploads
        result = web.post("/feedback", data=dict(data, text="tapped a button"))
        assert "Saved. It goes to Asad automatically." in result.text
        state.messages.wait()
        assert not state.sharing.enabled
    (sealed,) = uploads
    msg = json.loads(decrypt(owner, sealed))
    assert ("technical" in msg) == include
    if include:
        assert msg["technical"]["error"] == "ValueError"
        assert msg["technical"]["trace"]
    assert all(marker not in str(msg) for marker in MARKERS)
    monkeypatch.setattr(feedback, "incoming", lambda seen: enumerate(uploads))
    assert main(["feedback", "pull"], root=owner) == 0
    assert main(["feedback", "messages"], root=owner) == 0
    output = capsys.readouterr().out
    assert "tapped a button" in output and ("ValueError" in output) == include


def test_saved_feedback_is_immediate_and_serial_with_cases_and_quit(
    appdir,  # noqa: F811
    channel,  # noqa: F811
    monkeypatch,
):
    owner, uploads = channel
    entered, release, finished = Event(), Event(), Event()

    def slow(data, **kwargs):
        uploads.append(json.loads(decrypt(owner, data)))
        entered.set()
        if not release.wait(5):
            finished.set()

    monkeypatch.setattr(sharing, "upload", slow)
    try:
        with client(appdir) as web:
            state = web.app.state.desktop
            agree(web)
            result = web.post(
                "/feedback", data={"page": "Guide", "text": "better contrast"}
            )
            assert entered.wait(2) and not finished.is_set()
            assert "Saved. It goes to Asad automatically." in result.text
            assert state.messages.history()[0]["text"] == "better contrast"
            example(appdir.db)
            state.sharing.start()
            assert web.get("/add").is_success
            assert web.post("/desktop/quit").is_success
        assert not finished.is_set() and [item["kind"] for item in uploads] == [
            "feedback"
        ]
    finally:
        release.set()
        state.messages.wait()


def test_timer_delivers_only_waiting_work_and_paused_feedback(
    appdir,  # noqa: F811
    channel,  # noqa: F811
    monkeypatch,
):
    owner, uploads = channel
    with client(appdir) as web:
        state = web.app.state.desktop
        agree(web)
        example(appdir.db)
        state.usage.emit("page_opened", page="Accuracy")
        state.usage.error("Review", ValueError())
        first_due = state.delivery.next_pass
        state.delivery.tick(first_due - 4 * 3600 + 60)
        state.sharing.wait()
        (error_packet,) = [json.loads(decrypt(owner, data)) for data in uploads]
        assert error_packet["cases"] == []
        assert [r["event"] for r in error_packet["usage"]] == ["app_error"]
        state.delivery.tick(first_due)
        state.sharing.wait()
        assert state.delivery.next_pass == first_due + 4 * 3600
        packet = json.loads(decrypt(owner, uploads[-1]))
        assert len(packet["cases"]) == 1
        assert any(r["event"] == "page_opened" for r in packet["usage"])
        state.delivery.tick(state.delivery.next_pass)
        state.sharing.wait()
        assert len(uploads) == 2
        state.sharing.choose(False)
        example(appdir.db, "orchid")
        with monkeypatch.context() as patch:
            patch.setattr(
                sharing, "upload", lambda *a, **kw: (_ for _ in ()).throw(OSError())
            )
            web.post("/feedback", data={"text": "contrast"})
            state.messages.wait()
            assert not state.messages.history()[0]["sent_at"]
        state.delivery.tick(state.delivery.next_pass)
        state.messages.wait()
        assert (
            len(uploads) == 3
            and json.loads(decrypt(owner, uploads[-1]))["text"] == "contrast"
        )
        state.delivery.tick(state.delivery.next_pass)
        state.messages.wait()
        assert len(uploads) == 3


def test_three_day_warning_only_in_sharing_and_failure_has_no_text(
    appdir,  # noqa: F811
    channel,  # noqa: F811
    monkeypatch,
):
    from giwrvu.desktop import messages

    current = datetime.now(UTC)
    monkeypatch.setattr(messages, "now", lambda: current.isoformat(timespec="seconds"))

    def offline(*args, **kwargs):
        raise sharing.MissingToken(" ".join(MARKERS))

    warning = "Feedback has been waiting for 3 days or more"
    with client(appdir) as web:
        state = web.app.state.desktop
        with monkeypatch.context() as patch:
            patch.setattr(sharing, "upload", offline)
            state.message = "Token not saved. Try again."
            page = web.post("/feedback", data={"text": "violet note"}).text
            state.messages.wait()
            assert "Saved. It goes to Asad automatically." in page
            assert all(
                word not in page.lower()
                for word in ("token", "delivery", "try again", "set up")
            )
            current += timedelta(days=3, seconds=-1)
            assert warning not in web.get("/settings?section=sharing").text
            assert not errors(state.usage)
            current += timedelta(seconds=1)
            state.delivery.tick(state.delivery.next_pass)
            state.messages.wait()
            settings = web.get("/settings?section=sharing").text
            assert settings.count(warning) == 1 and settings.index(
                'id="sharing"'
            ) < settings.index(warning)
            assert warning not in web.get("/feedback").text + web.get("/add").text
            rows = errors(state.usage)
            assert len(rows) == 1 and rows[0]["page"] == "Give feedback"
            assert all(secret not in str(rows) for secret in (*MARKERS, "violet note"))
        state.delivery.tick(state.delivery.next_pass)
        state.messages.wait()
        assert warning not in web.get("/settings?section=sharing").text


def test_browser_feedback_never_takes_diagnostics_from_a_form(
    appdir,  # noqa: F811
    channel,  # noqa: F811
):
    owner, uploads = channel
    with client(appdir) as web:
        data = {"page": "Review", "script": "tracker.js", "line": 42}
        ticket = web.post("/desktop/browser-error", json=data).text
        form = {"page": "Review", "incident": ticket}
        assert "Include technical details" in web.get("/feedback", params=form).text
        form.update(technical="yes", text="tried the button", trace="secret")
        web.post("/feedback", data=form)
        web.post("/feedback", data=dict(form, incident="e" * 32))
        web.app.state.desktop.messages.wait()
    linked, plain = [json.loads(decrypt(owner, packet)) for packet in uploads]
    assert linked["technical"] == {"script": "tracker.js", "line": 42}
    assert "technical" not in plain and "secret" not in str(linked)


def test_pause_during_error_delivery_blocks_put_and_restore_resets_choices(
    appdir,  # noqa: F811
    channel,  # noqa: F811
    monkeypatch,
):
    checked = []

    with client(appdir) as web:
        state = web.app.state.desktop
        agree(web)
        state.usage.error("Reader", ValueError())

        def stop(data, *, current):
            state.sharing.choose(False)
            checked.append(current())
            raise sharing.ChangedBatch

        monkeypatch.setattr(sharing, "upload", stop)
        state.sharing.start(errors_only=True)
        state.sharing.wait()
        assert checked == [False]
        agree(web)
        assert not state.sharing.pending_usage()
    appdir.restore(appdir.backup())
    with client(appdir) as web:
        sharing_state = web.app.state.desktop.sharing
        assert not sharing_state.enabled and not sharing_state.errors.exists()
        assert not channel[1]
