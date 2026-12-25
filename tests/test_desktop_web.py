"""Exercise the installed pages with isolated data and offline services."""

import json
from datetime import UTC, datetime, timedelta
from threading import Event
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient
from test_web import form

from giwrvu.desktop import launch, updates
from giwrvu.desktop.server import session
from giwrvu.desktop.storage import Store
from giwrvu.desktop.web import Desktop
from giwrvu.intake import connect


@pytest.fixture
def appdir(tmp_path, monkeypatch):
    # A TestClient must never prompt the developer to choose a real folder.
    monkeypatch.setenv("GI_LOG_FIXTURES", str(tmp_path))
    monkeypatch.setattr("giwrvu.desktop.medicare.Medicare.start", lambda self: None)
    store = Store(tmp_path)
    store.prepare()
    (tmp_path / "release.json").write_text(
        json.dumps({"version": "v0.11.0", "commit": "1" * 40})
    )
    return store


def test_native_folder_dialog_saves_one_copy(appdir, monkeypatch):
    from subprocess import CompletedProcess

    from giwrvu.desktop import web as desktop

    monkeypatch.delenv("GI_LOG_FIXTURES")
    monkeypatch.setattr(desktop.sys, "platform", "darwin")
    selected = appdir.home / "A folder with spaces"
    selected.mkdir()
    calls = []

    def choose(args, **kw):
        calls.append(args[0])
        return CompletedProcess(args, 0, str(selected) + "\n")

    monkeypatch.setattr(desktop.subprocess, "run", choose)
    path = appdir.home / "exports" / "GI-Log-problem-test.zip"
    path.write_bytes(b"demo")
    desktop.export_file(path)
    assert calls == ["/usr/bin/osascript", "/usr/bin/open"]
    assert (selected / path.name).read_bytes() == b"demo"
    assert not path.exists()


def client(store, **options):
    state = Desktop(store, store.home, options, lambda: None)
    return TestClient(session(state))


SAVE_FIRST = "Save anything you are typing in another GI Log tab first."
QUIT_FIRST = (
    "To install it, save anything you are typing, right-click GI Log in the Dock "
    "and choose Quit. Wait 15 seconds, then open GI Log again."
)
READY = "A new version of GI Log is ready"
UPDATED = "GI Log is up to date"
NEWEST = "You have the newest version"
OFFLINE = "Could not check. Try again when you are online."


def test_open_while_running_offers_update_without_blocking_work(appdir):
    with client(appdir, supports_running_updates=True) as web:
        web.post("/desktop/auto", data={"auto": "yes"})
        assert web.get("/add").is_success
        (appdir.home / "latest.json").write_text(
            json.dumps({"tag_name": "v0.12.0", "body": "Friendlier buttons"})
        )
        page = web.get("/open")
        assert page.url.path == "/update" and "Friendlier buttons" in page.text
        assert SAVE_FIRST in page.text and READY in page.text
        assert '<dialog id="update-offer"' in page.text and "v0.12.0" in page.text
        assert "See what changed" not in page.text
        assert "Update now</button>" in page.text and QUIT_FIRST not in page.text
        assert not (appdir.home / "request.json").exists()
        assert web.app.state.desktop.medicare._eligible()
        with web.app.state.desktop.medicare.lock:
            waiting = web.post("/desktop/update")
            assert waiting.status_code == 200 and READY not in waiting.text
            assert "Finishing the Medicare check" in waiting.text
        saved = web.post("/add", data=form("token"))
        assert saved.url.path == "/review" and READY in saved.text
        assert "Friendlier buttons" in saved.text
        assert "data-required" not in saved.text
        assert READY in web.get("/month/print").text
        for headers in ({"HX-Request": "true"}, {"X-GI-Probe": "1"}):
            assert READY not in web.get("/settings", headers=headers).text
        assert READY not in web.get("/desktop/medicare/status?return_to=/review").text
        assert (
            READY
            not in web.post("/add", data=dict(form("token"), action="preview")).text
        )
        with connect(appdir.db) as db:
            assert db.execute("SELECT raw_text FROM cases").fetchone()[0] == "token"


def test_old_launcher_shows_quit_steps_and_cannot_restart_for_running_offer(appdir):
    (appdir.home / "latest.json").write_text('{"tag_name":"v0.12.0"}')
    with client(appdir) as web:
        page = web.get("/open")
        assert page.url.path == "/update" and QUIT_FIRST in page.text
        assert "Update now" not in page.text and SAVE_FIRST not in page.text
        assert "Later</button>" in page.text and "/desktop/update" not in page.text
        assert READY in web.get("/review").text
        response = web.post("/desktop/update", follow_redirects=False)
        assert response.status_code == 303 and response.headers["location"] == "/update"
        with web.app.state.desktop.medicare.lock:
            assert web.post("/desktop/update").url.path == "/update"
        assert not (appdir.home / "request.json").exists()
        assert QUIT_FIRST in web.get("/update").text
        assert web.post("/desktop/later").url.path == "/setup"
        assert READY not in web.get("/review").text


@pytest.mark.parametrize("options", [{}, {"supports_running_updates": True}])
def test_startup_offer_works_with_either_launcher(appdir, options):
    with client(appdir, available=["v0.12.0", "New buttons"], **options) as web:
        page = web.get("/").text
        assert READY in page and "data-required" in page
        assert web.get("/settings").url.path == "/update"
        assert web.post("/desktop/check-updates").status_code == 409
        assert (
            "Update now saves a backup first." in page and "Update now</button>" in page
        )
        assert QUIT_FIRST not in page and SAVE_FIRST not in page
        assert web.post("/desktop/update").is_success
        assert json.loads((appdir.home / "request.json").read_text()) == {
            "operation": "update"
        }


def test_open_without_update_goes_home_silently(appdir, monkeypatch):
    with client(appdir) as web:

        def home():
            response = web.get("/open", follow_redirects=False)
            assert response.status_code == 303 and response.headers["location"] == "/"
            assert "Welcome" in web.get("/").text

        home()  # No local answer (offline).
        (appdir.home / "latest.json").write_text('{"tag_name":"v0.11.0"}')
        home()

        def broken(*args):
            raise RuntimeError("unexpected response")

        monkeypatch.setattr(updates, "available", broken)
        home()
        monkeypatch.setattr(launch, "Thread", Mock(side_effect=RuntimeError))
        home()
        assert not web.app.state.desktop.message


def test_open_timeout_ignores_late_answer_and_shares_the_pending_check(
    appdir, monkeypatch
):
    finish = Event()
    calls = []

    def slow(*args):
        calls.append(args)
        finish.wait(1)
        return "v0.12.0", "Too late"

    monkeypatch.setattr(updates, "available", slow)
    monkeypatch.setattr(launch, "CHECK_TIMEOUT", 0.05)
    with client(appdir) as web:
        try:
            for _ in range(2):
                response = web.get("/open", follow_redirects=False)
                assert (
                    response.status_code == 303 and response.headers["location"] == "/"
                )
            assert len(calls) == 1
        finally:
            finish.set()
        web.app.state.desktop.update_check.thread.join(1)
        assert READY not in web.get("/add").text


def test_later_hides_update_until_local_midnight_or_full_start(appdir, monkeypatch):
    now = datetime.now(UTC).astimezone().replace(hour=23, minute=59)
    monkeypatch.setattr("giwrvu.desktop.web.now", lambda: now)
    (appdir.home / "latest.json").write_text('{"tag_name":"v0.12.0"}')
    with client(appdir) as web:
        start_medicare = Mock()
        monkeypatch.setattr(web.app.state.desktop.medicare, "start", start_medicare)
        assert web.get("/open").url.path == "/update"
        later = web.post("/desktop/later", follow_redirects=False)
        assert later.status_code == 303 and later.headers["location"] == "/"
        start_medicare.assert_not_called()
        assert READY not in web.get("/review").text
        assert web.get("/open").url.path == "/setup"
        assert web.get("/update").url.path == "/setup"
        now += timedelta(minutes=1)
        assert READY in web.get("/review").text
        assert web.get("/open").url.path == "/update"
        web.post("/desktop/later")
    with client(appdir) as web:
        assert web.get("/open").url.path == "/update"


def test_startup_later_becomes_a_running_offer_next_day(appdir, monkeypatch):
    now = datetime.now(UTC).astimezone().replace(hour=23, minute=59)
    monkeypatch.setattr("giwrvu.desktop.web.now", lambda: now)
    with client(appdir, available=["v0.12.0", "New buttons"]) as web:
        assert READY in web.get("/").text
        assert READY not in web.post("/desktop/later").text
        assert READY not in web.get("/settings").text
        now += timedelta(minutes=1)
        page = web.get("/review")
        assert page.url.path == "/review" and READY in page.text
        assert QUIT_FIRST in page.text and "data-required" not in page.text
        assert READY not in web.post("/desktop/later").text


def test_daily_update_check_is_off_request_and_respects_notices(appdir, monkeypatch):
    now = datetime.now(UTC)
    monkeypatch.setattr("giwrvu.desktop.web.now", lambda: now)
    started, finish = Event(), Event()
    calls = []

    def check(*args):
        calls.append(args)
        started.set()
        if finish.wait(1):
            return "v0.12.0", "New buttons"

    monkeypatch.setattr(updates, "available", check)
    with client(appdir) as web:
        state = web.app.state.desktop
        now += timedelta(hours=24) - timedelta(seconds=1)
        web.get("/review")
        now += timedelta(seconds=1)
        for headers in ({"HX-Request": "true"}, {"X-GI-Probe": "1"}):
            web.get("/add", headers=headers)
            web.get("/open", headers=headers)
        web.get("/desktop/medicare/status")
        assert not calls
        try:
            assert READY not in web.get("/review").text
            assert started.wait(1)
            assert READY not in web.get("/add").text
        finally:
            finish.set()
        state.update_check.thread.join(1)
        assert READY in web.get("/review").text
        assert len(calls) == 1

        job = state.medicare
        job.state.update(digest="terms", missing=["2027Q1"])
        state.sharing.consent.write_text("yes")
        usage = web.get("/review").text
        assert "Share future usage with Asad?" not in usage and READY in usage
        with job.lock:
            busy = web.get("/review").text
            assert "Checking Medicare files" in busy and READY in busy
            assert "Start tour" not in busy
        notice = web.get("/review").text
        assert "Medicare files are missing" in notice and READY in notice
        assert (
            "Review the Medicare licence" not in notice and "Start tour" not in notice
        )
        page = web.get("/update").text
        assert "New buttons" in page and QUIT_FIRST in page
        web.post("/desktop/later")
        usage = web.get("/review").text
        assert "Share future usage with Asad?" in usage and READY not in usage
        assert "Review the Medicare licence" not in usage and "Start tour" not in usage
        web.post("/sharing/usage", data={"choice": "no"})
        deferred = web.get("/review").text
        assert READY not in deferred and "Review the Medicare licence" in deferred
        assert "Start tour" not in deferred
        job.state.update(decision="decline")
        assert "Start tour" in web.get("/review").text
        assert len(calls) == 1


def test_update_finished_waits_for_a_real_page_and_outranks_other_prompts(appdir):
    # An existing launcher passes only this status sentence to the new server.
    old = "GI Log was updated. A backup was saved."
    with client(appdir, message=old, available=["v0.12.0", "Changes"]) as web:
        desktop = web.app.state.desktop
        desktop.sharing.consent.write_text("yes")
        desktop.medicare.state.update(digest="terms")
        offer = web.get("/").text
        assert READY in offer and UPDATED not in offer and old not in offer
        web.post("/desktop/later", follow_redirects=False)
        for headers in ({"X-GI-Probe": "1"}, {"HX-Request": "true"}):
            assert UPDATED not in web.get("/", headers=headers).text
        assert UPDATED not in web.get("/desktop/medicare/status").text
        first = web.get("/review").text
        assert '<dialog id="update-finished"' in first and UPDATED in first
        assert (
            "You now have v0.11.0. Your cases are unchanged and a backup was saved."
            in first
        )
        dialog = first.split('id="update-finished"')[1].split("</dialog>")[0]
        assert ">OK</button>" in dialog and dialog.count("<button") == 1
        assert old not in first and "Share future usage with Asad?" not in first
        assert "Review the Medicare licence" not in first and "Start tour" not in first
        next_page = web.get("/review").text
        assert UPDATED not in next_page and "Share future usage with Asad?" in next_page


def test_manual_check_shows_version_result_and_overrides_later(appdir):
    latest = appdir.home / "latest.json"
    with client(appdir, supports_running_updates=True) as web:
        page = web.get("/settings").text
        assert (
            page.index("GI Log v0.11.0")
            < page.index("Check for updates")
            < page.index('<div class="settings-list"')
        )
        assert 'action="/desktop/check-updates"' in page
        assert NEWEST not in page and OFFLINE not in page
        web.app.state.desktop.sharing.consent.write_text("yes")
        page = web.get("/settings").text
        assert page.index("Check for updates") < page.index(
            "Share future usage with Asad?"
        )
        web.app.state.desktop.sharing.consent.unlink()
        for contents in (None, "bad JSON", "{}", '{"tag_name":"v0.11.0"}'):
            if contents:
                latest.write_text(contents)
            page = web.post("/desktop/check-updates").text
            top = page.split('<div class="settings-list"')[0]
            assert (NEWEST if contents and "tag_name" in contents else OFFLINE) in top
            assert READY not in page
        note = "<em>New</em> " + "x" * 1500
        latest.write_text(json.dumps({"tag_name": "v0.12.0", "body": note}))
        for _ in range(2):
            page = web.post("/desktop/check-updates")
            assert page.url.path == "/settings" and READY in page.text
            assert "v0.12.0" in page.text and "&lt;em&gt;New&lt;/em&gt;" in page.text
            assert (
                'class="release-notes"' in page.text
                and "Update now</button>" in page.text
            )
            assert OFFLINE not in page.text and NEWEST not in page.text
            assert (
                READY
                not in web.post("/desktop/later", data={"return_to": "/settings"}).text
            )
            assert READY not in web.get("/open").text


def test_manual_check_timeout_is_not_success(appdir, monkeypatch):
    finish = Event()
    monkeypatch.setattr(launch, "CHECK_TIMEOUT", 0.02)
    monkeypatch.setattr(updates, "available", lambda *_: finish.wait(2))
    try:
        with client(appdir) as web:
            page = web.post("/desktop/check-updates").text
            assert OFFLINE in page and NEWEST not in page
    finally:
        finish.set()


@pytest.mark.parametrize("mode", ["demo", "preview", "quitting"])
def test_no_update_checks_outside_active_log(appdir, monkeypatch, mode):
    calls = []
    monkeypatch.setattr(updates, "available", lambda *args: calls.append(args))
    with client(appdir, **{mode: True}) as web:
        state = web.app.state.desktop
        state.quitting = mode == "quitting"
        state.last_checked -= timedelta(hours=24)
        response = web.get("/open", follow_redirects=False)
        assert response.status_code == 303 and response.headers["location"] == "/"
        assert web.post("/desktop/check-updates").status_code in (403, 409)
        assert "Check for updates</button>" not in web.get("/settings").text
        web.get("/review")
        assert not calls


def test_open_only_update_and_resume_wizard(appdir, monkeypatch):
    with client(appdir, available=["v0.12.0", "Friendlier buttons"]) as web:
        start_medicare = Mock()
        monkeypatch.setattr(web.app.state.desktop.medicare, "start", start_medicare)
        start = web.get("/")
        assert "Friendlier buttons" in start.text and "Later" in start.text
        assert SAVE_FIRST not in start.text
        assert web.post("/add").status_code == 409
        assert "Welcome" in web.post("/desktop/later").text
        start_medicare.assert_called_once_with()
        assert web.post("/desktop/setup", data={"step": 2}).url.path == "/setup"
        for url in ("/desktop/update", "/desktop/later"):
            closed = web.post(url)
            assert closed.status_code == 409
            assert (
                closed.text
                == "This update offer has closed. Open GI Log again to check for updates."
            )
    with client(appdir) as web:
        assert "What to paste" in web.get("/").text
        for step in [3, 4, 5, 6, 7, 8]:
            page = web.post("/desktop/setup", data={"step": step})
            assert page.status_code == 200
            if step == 6:
                for label in (
                    "Question",
                    "Take a look",
                    "Ready",
                    "Change",
                    "More → Set aside for later",
                    "Undo",
                    "Edit",
                ):
                    assert label in page.text
        assert web.get("/").url.path == "/add"
        page = web.get("/settings").text + "".join(
            web.get(f"/settings?section={key}").text
            for key in ("advanced", "backups", "medicare")
        )
        for part in (
            "v0.11.0",
            "1111111",
            "Back up now",
            "Restore from a backup",
            "Give feedback",
            "Open setup",
            "Try demo",
            "Test AI double-check",
        ):
            assert part in page
        assert web.post("/desktop/backup").status_code == 200
        assert len(appdir.backups()) == 1
        assert web.post("/desktop/auto", data={"auto": "yes"}).status_code == 200
        assert "Report a problem" not in page and "Save problem ZIP" not in page
        assert (
            web.post(
                "/desktop/report", data={"comment": "The page is blank"}
            ).status_code
            == 400
        )
        assert not list((appdir.home / "exports").glob("*problem*.zip"))
        assert (
            web.post("/desktop/restore", data={"file": "../test.zip"}).status_code
            == 400
        )
        assert (
            web.post(
                "/desktop/restore", data={"file": appdir.backups()[0].name}
            ).status_code
            == 200
        )
        assert (
            json.loads((appdir.home / "request.json").read_text())["operation"]
            == "restore"
        )


def test_demo_has_separate_data_and_cannot_restore_or_export_real_data(appdir):
    # Even reading the setup step from the main database must be unnecessary.
    isolated = Store(appdir.home)
    isolated.db = appdir.home / "absent" / "log.sqlite3"
    state = Desktop(isolated, appdir.home, {"demo": True}, lambda: None)
    with TestClient(session(state)) as web:
        start = web.get("/")
        assert start.url.path == "/review" and "Made-up cases" in start.text
        assert start.text.count('name="open-case"') == 10
        assert start.text.count('name="open-case" open') == 1
        assert "Take a look" in start.text and start.context["ready"] == 2
        assert "Confirm all 2" in start.text
        assert web.post("/desktop/backup").status_code == 403
        assert web.post("/desktop/export").status_code == 403
    with connect(appdir.db) as db:
        assert not db.execute("SELECT 1 FROM cases").fetchone()
    assert (appdir.home / "demo" / "demo.sqlite3").is_file()
    assert not isolated.db.exists()


def test_identifier_guard_in_installed_app(appdir):
    with client(appdir) as web:
        for text in ("Jordan Fairvale", "MRN: 1234", "02/12/2027"):
            page = web.post(
                "/add",
                data={
                    "text": text,
                    "site_id": 1,
                    "context": "colon",
                    "service_date": "2027-01-10",
                },
            )
            assert "Nothing has been saved" in page.text
    with connect(appdir.db) as db:
        assert db.execute("SELECT count(*) FROM cases").fetchone()[0] == 0


def test_wizard_test_speed_and_custom_timeout(appdir, monkeypatch):
    from giwrvu.desktop import reader as tool
    from giwrvu.extract.reader import Reading

    calls = []

    class Fake:
        def read(self, text, context):
            calls.append(context)
            return Reading(frozenset())

        def close(self):
            pass

    monkeypatch.setattr(tool.ReaderSetup, "open_test_reader", lambda self: Fake())
    with client(appdir) as web:
        web.post("/desktop/setup", data={"step": "4"})
        assert web.post("/reader/test").status_code == 200
        web.app.state.desktop.reader.wait()
        assert calls == ["colon"] * 5
        assert "seconds per note" in web.get("/reader/status").text
        assert 5 <= web.app.state.reader.timeout <= 300
        assert web.post("/reader/timeout", data={"seconds": "43"}).status_code == 200
        assert web.app.state.reader.timeout == 43
        assert web.post("/reader/timeout", data={"seconds": "0"}).status_code == 400
    with client(appdir) as web:
        assert web.app.state.reader.timeout == 43


def test_settings_does_not_enable_unverified_reader(appdir):
    from giwrvu.extract.local_reader import MODEL

    folder = appdir.home / "models"
    (folder / MODEL).write_bytes(b"damaged")
    with client(appdir) as web:
        web.post("/settings/reader", data={"folder": str(folder)})
        web.app.state.reader.drain()
        assert "does not match" in web.get("/reader/status").text.lower()
        assert web.app.state.reader._reader(str(folder)) is None


def test_reader_pin_upgrade_stages_before_switch_and_preserves_opt_out(
    appdir, monkeypatch
):
    import hashlib

    from giwrvu import second_reader
    from giwrvu.desktop import reader

    old = appdir.home / "previous"
    old.mkdir()
    (old / reader.MODEL).write_bytes(b"old")
    with connect(appdir.db) as db:
        second_reader.configure(db, str(old))
        db.execute(
            "INSERT INTO app_settings VALUES('reader.sha256',?)",
            (hashlib.sha256(b"old").hexdigest(),),
        )
    monkeypatch.delenv("GI_LOG_FIXTURES")
    monkeypatch.setattr(reader, "SHA", hashlib.sha256(b"new").hexdigest())
    monkeypatch.setitem(reader.PIN, "url", "https://example.org/model")

    def bad(*a, **kw):
        raise OSError("offline")

    monkeypatch.setattr(reader, "download", bad)
    with pytest.raises(OSError):
        reader.prepare_model(appdir, update=True)
    with connect(appdir.db) as db:
        assert second_reader.settings(db)["reader.folder"] == str(old)

    def good(_, path, *args, **kw):
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_bytes(b"new")

    monkeypatch.setattr(reader, "download", good)
    reader.prepare_model(appdir, update=True)
    with connect(appdir.db) as db:
        assert second_reader.settings(db)["reader.folder"] == str(old)
    with client(appdir) as web:
        setup = web.app.state.desktop.reader
        setup.wait()
        assert setup.current()["reader.folder"] == str(
            reader.managed(appdir.home).parent
        )
        assert "SHA-256 matches" in web.get("/reader/status").text
        assert web.post("/settings/reader", data={"folder": ""}).status_code == 200
    monkeypatch.setattr(reader, "retrieve", bad)
    reader.prepare_model(appdir, update=True)
    with client(appdir) as web:
        web.app.state.desktop.reader.wait()
        assert web.app.state.desktop.reader.current() == {}


def test_first_download_failure_leaves_a_usable_matcher(appdir, monkeypatch):
    from giwrvu.desktop import reader

    monkeypatch.delenv("GI_LOG_FIXTURES")
    monkeypatch.setitem(reader.PIN, "url", "https://example.org/model")

    def bad(*a, **kw):
        raise OSError("offline")

    monkeypatch.setattr(reader, "download", bad)
    reader.prepare_model(appdir, update=False)
    with client(appdir) as web:
        assert "Welcome" in web.get("/").text
        assert web.post("/reader/download").status_code == 200
        web.app.state.desktop.reader.wait()
        assert "first reader" in web.get("/reader/status").text
        assert web.app.state.desktop.reader.current() == {}


def test_manual_model_copy_in_open_wizard(appdir, monkeypatch):
    import hashlib

    from giwrvu.desktop import reader

    monkeypatch.setattr(reader, "SHA", hashlib.sha256(b"verified").hexdigest())
    monkeypatch.delitem(reader.PIN, "url", raising=False)
    with client(appdir) as web:
        wizard = web.post("/desktop/setup", data={"step": "3"})
        assert "Check copied file" in wizard.text
        assert "Download AI double-check" not in wizard.text
        (appdir.home / "models" / reader.MODEL).write_bytes(b"verified")
        response = web.post("/reader/local", data={"setup": "yes"})
        assert response.url.path == "/setup"
        web.app.state.desktop.reader.wait()
        assert "SHA-256 matches" in web.get("/reader/status").text
        assert "Download verified" in web.get("/setup").text
        assert web.post("/reader/download").status_code == 400
        assert web.post("/settings/reader", data={"folder": ""}).status_code == 200
        assert "AI double-check is on" not in web.get("/reader/status").text


def test_verified_installer_download_does_not_ask_for_a_second_copy(
    appdir, monkeypatch
):
    import hashlib

    from giwrvu.desktop import reader

    monkeypatch.delenv("GI_LOG_FIXTURES")
    data = b"synthetic model"
    monkeypatch.setattr(reader, "SHA", hashlib.sha256(data).hexdigest())
    monkeypatch.setitem(reader.PIN, "bytes", len(data))
    monkeypatch.setitem(reader.PIN, "url", "https://example.org/model")
    downloads = []

    def fake(url, path, sha, size, *, progress):
        downloads.append(url)
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_bytes(data)
        progress(size, size)

    monkeypatch.setattr(reader, "download", fake)
    reader.prepare_model(appdir, update=False)
    with client(appdir) as web:
        web.app.state.desktop.reader.wait()
        wizard = web.post("/desktop/setup", data={"step": "3"})
        assert "SHA-256 matches" in wizard.text
        assert "Download AI double-check" not in wizard.text
        assert "Download again" not in wizard.text
        assert "Download again" in web.get("/settings?section=medicare").text
        assert "Download again" not in web.get("/reader/status?setup=yes").text
        assert not web.app.state.desktop.reader.busy
    assert downloads == ["https://example.org/model"]


def test_reader_setup_offers_to_resume_after_interruption(appdir, monkeypatch):
    import hashlib

    from giwrvu.desktop import reader

    data = b"synthetic model"
    monkeypatch.setattr(reader, "SHA", hashlib.sha256(data).hexdigest())
    monkeypatch.setitem(reader.PIN, "bytes", len(data))
    monkeypatch.setitem(reader.PIN, "url", "https://example.org/model")
    target = reader.managed(appdir.home)
    target.parent.mkdir(parents=True)
    part = target.with_suffix(".gguf.part")
    part.write_bytes(data[:3])

    def resume(url, path, sha, size, *, progress):
        assert part.read_bytes() == data[:3]
        path.write_bytes(data)
        part.unlink()
        progress(size, size)

    monkeypatch.setattr(reader, "download", resume)
    with client(appdir) as web:
        wizard = web.post("/desktop/setup", data={"step": "3"})
        assert "Continue download" in wizard.text
        web.post("/reader/download", data={"setup": "yes"})
        web.app.state.desktop.reader.wait()
        result = web.get("/reader/status?setup=yes").text
        assert "SHA-256 matches" in result and "100%" in result
        assert "Continue download" not in result
        assert "Download again" in web.get("/reader/status").text


def test_preview_isolated_setup_and_sharing_no_network(tmp_path, monkeypatch):
    from giwrvu.desktop import sharing
    from giwrvu.desktop.preview import preview

    monkeypatch.setattr(sharing, "upload", lambda _: pytest.fail("upload in preview"))
    monkeypatch.setattr(
        sharing, "configure", lambda: pytest.fail("Keychain in preview")
    )
    with TestClient(preview(tmp_path)) as web:
        assert READY in web.get("/").text
        assert "Welcome" in web.post("/desktop/later").text
        step = web.post("/desktop/setup", data={"step": 5})
        assert 'value="day" selected>day' in step.text
        demo = web.post("/desktop/demo")
        assert demo.url.path == "/review"
        assert "Practice values" in demo.text
        assert demo.text.count('name="open-case" open') == 1
        page = web.post("/desktop/setup", data={"step": 7})
        assert "Share my confirmed cases and future usage log with Asad" in page.text
        assert 'name="usage" value="yes"' in page.text
        assert 'value="on" checked' not in page.text
        assert web.post(
            "/sharing/consent", data={"choice": "on", "usage": "yes", "setup": "yes"}
        ).is_success
        page = web.get("/settings").text
        for label in (
            "My contract",
            "Coding choices",
            "Medicare files and AI reader",
            "Backups",
            "Help",
            "Advanced",
            "Give feedback",
            "Sharing",
        ):
            assert label in page
        assert "Second reader" not in page
        assert page.count('class="settings-row"') == 6
        sharing = web.get("/settings?section=sharing").text
        assert "Sharing is on" in sharing and "Show what will be sent" in sharing
        assert "AI double-check" in web.get("/settings?section=medicare").text
        assert web.post("/sharing/token").is_success
        assert web.post("/feedback", data={"text": "preview"}).is_success
        assert web.post("/reader/download").status_code == 403
        assert web.post("/desktop/backup").is_success
        assert len(web.app.state.desktop.sharing.pending().rows) > 0


def test_restore_does_not_enable_or_inherit_consent(appdir):
    archive = appdir.backup("move")
    (appdir.home / "sharing-enabled").write_text("yes")
    (appdir.home / "sharing-usage").write_text("2026-01-01T00:00:00.000000+00:00")
    appdir.restore(archive, move=True)
    assert not (appdir.home / "sharing-enabled").exists()
    assert not (appdir.home / "sharing-usage").exists()


def test_installed_practice_can_finish_every_card_using_review_controls(appdir):
    import re

    state = Desktop(appdir, appdir.home, {"demo": True}, lambda: None)
    with TestClient(session(state)) as web:
        review = web.get("/review")
        page = review.text
        assert "Practice values" in page and "manual work value" not in page
        cards = review.context["cards"]
        assert len(cards) == 10
        assert sum(len(c["questions"]) for c in cards) == 4

        def submit(case, operation, **choice):
            nonlocal page
            target = f"/review/{case}/{operation}"
            forms = re.findall(
                f'<form [^>]*action="{target}".*?</form>', page, re.DOTALL
            )
            form = next(f for f in forms if all(f'name="{key}"' in f for key in choice))
            assert not re.search(r"<button [^>]*\bdisabled\b", form)
            hidden = dict(
                re.findall(r'type="hidden" name="(\w+)" value="([^"]*)"', form)
            )
            response = web.post(target, data=hidden | choice)
            assert response.status_code == 200
            page = response.text

        for card in cards:
            case = card["id"]
            if card["questions"]:
                assert web.post(f"/review/{case}/confirm").status_code == 409
            for question in card["questions"]:
                if question["kind"] == "inclusion":
                    submit(case, "inclusion", decision="same")
                else:
                    assert question["kind"] == "count"
                    submit(case, "details", count="1")
            submit(case, "confirm")
        assert 'class="level confirmed"' in page
        assert 'class="level check"' not in page
    path = appdir.home / "demo" / "demo.sqlite3"
    with connect(path) as db:
        assert (
            db.execute(
                "SELECT count(*) FROM cases WHERE status='confirmed'"
            ).fetchone()[0]
            == 10
        )
        assert {
            r[0]
            for r in db.execute(
                "SELECT work_rvu FROM fee_schedule JOIN case_lines USING (code,release) WHERE NOT dropped"
            )
        } == {"1.00"}
    with connect(appdir.db) as db:
        assert not db.execute("SELECT 1 FROM cases").fetchone()
        assert not db.execute("SELECT 1 FROM fee_schedule").fetchone()


def test_unversioned_practice_log_is_replaced_with_priced_samples(appdir, monkeypatch):
    from giwrvu import demo

    path = appdir.home / "demo/demo.sqlite3"
    with monkeypatch.context() as patch:
        patch.setattr(demo, "_practice_values", lambda *args: None)
        demo.seed(path, synthetic_only=True)
    with connect(path) as db:
        assert db.execute(
            "SELECT 1 FROM case_lines WHERE reasons LIKE '%needs:manual_value%'"
        ).fetchone()
        db.execute(
            "UPDATE cases SET status='review_later',later_reason='Later' WHERE case_id=1"
        )
    state = Desktop(appdir, appdir.home, {"demo": True}, lambda: None)
    for _ in range(2):
        with TestClient(session(state)) as web:
            assert "Practice values" in web.get("/review").text
    with connect(path) as db:
        assert db.execute("SELECT count(*) FROM cases").fetchone()[0] == 10
        assert (
            db.execute("SELECT status FROM cases WHERE case_id=1").fetchone()[0]
            == "draft"
        )
        assert not db.execute(
            "SELECT 1 FROM case_lines WHERE reasons LIKE '%needs:manual_value%'"
        ).fetchone()
