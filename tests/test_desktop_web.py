"""Exercise the installed pages with isolated data and offline services."""

import json

import pytest
from fastapi.testclient import TestClient

from giwrvu.desktop.storage import Store
from giwrvu.desktop.web import Desktop
from giwrvu.intake import connect
from giwrvu.web.app import create_app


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
    return TestClient(create_app(store.db, desktop=state))


def test_open_only_update_and_resume_wizard(appdir):
    with client(appdir, available=["v0.12.0", "Friendlier buttons"]) as web:
        start = web.get("/")
        assert "Friendlier buttons" in start.text and "Later" in start.text
        assert web.post("/add").status_code == 409
        assert "Welcome" in web.post("/desktop/later").text
        assert web.post("/desktop/setup", data={"step": 2}).url.path == "/setup"
        assert web.post("/desktop/update").status_code == 409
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
                    "More",
                    "Later",
                    "Undo",
                    "Edit",
                ):
                    assert label in page.text
        assert web.get("/").url.path == "/add"
        page = web.get("/settings").text
        for part in (
            "v0.11.0",
            "1111111",
            "Back up now",
            "Restore from a backup",
            "Report a problem",
            "Open setup",
            "Try demo",
            "Test AI double-check",
        ):
            assert part in page
        assert web.post("/desktop/backup").status_code == 200
        assert len(appdir.backups()) == 1
        assert web.post("/desktop/auto", data={"auto": "yes"}).status_code == 200
        problem = web.post("/desktop/report", data={"comment": "The page is blank"})
        assert problem.status_code == 200
        assert len(list((appdir.home / "exports").glob("*problem*.zip"))) == 1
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
    from giwrvu.desktop.server import session

    state = Desktop(appdir, appdir.home, {"demo": True}, lambda: None)
    with TestClient(session(state)) as web:
        start = web.get("/")
        assert start.url.path == "/review" and "Synthetic examples" in start.text
        assert start.text.count('name="open-case"') == 10
        assert start.text.count('name="open-case" open') == 1
        assert "Take a look" in start.text and "Confirm all 3" in start.text
        assert web.post("/desktop/backup").status_code == 403
        assert web.post("/desktop/export").status_code == 403
    with connect(appdir.db) as db:
        assert not db.execute("SELECT 1 FROM cases").fetchone()
    assert (appdir.home / "demo" / "demo.sqlite3").is_file()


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
        assert "Download again" in web.get("/settings").text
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
        assert "Update available" in web.get("/").text
        assert "Welcome" in web.post("/desktop/later").text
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
            "My setup",
            "This Mac",
            "Help",
            "Advanced",
            "Send to Asad",
            "AI double-check",
            "Sharing is on",
            "Show what will be sent",
        ):
            assert label in page
        assert "Second reader" not in page
        assert page.count('<details class="settings-group" open>') == 1
        assert page.count('<details class="settings-group">') == 3
        assert web.post("/sharing/token").is_success
        assert web.post("/desktop/report", data={"send": "yes"}).is_success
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

    from giwrvu.desktop.server import session

    state = Desktop(appdir, appdir.home, {"demo": True}, lambda: None)
    with TestClient(session(state)) as web:
        page = web.get("/review").text
        assert "Practice values" in page and "manual work value" not in page
        assert web.post("/review/8/confirm").status_code == 409
        assert web.post("/review/7/confirm").status_code == 409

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

        for case in range(1, 11):
            if case == 7:
                submit(case, "inclusion", decision="same")
            if case in (7, 9):
                submit(case, "inclusion", decision="same")
            if case == 8:
                submit(case, "details", count="2")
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


def test_existing_installed_demo_reprices_drafts_without_resetting_edits(
    appdir, monkeypatch
):
    from giwrvu import demo
    from giwrvu.desktop.server import session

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
            == "review_later"
        )
        assert not db.execute(
            "SELECT 1 FROM case_lines WHERE reasons LIKE '%needs:manual_value%'"
        ).fetchone()
