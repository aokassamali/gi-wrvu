"""Installed and local browsers, with no real AppleScript, model or network."""

from threading import Event
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest
from fastapi.testclient import TestClient
from test_desktop_web import appdir, client  # noqa: F401
from test_web import form

from giwrvu.desktop import web as desktop
from giwrvu.desktop.install import icon
from giwrvu.desktop.server import session
from giwrvu.intake import connect

CLOSED = "GI Log is closed. You can close this tab. Open GI Log from Applications to start again."


def test_page_controls_and_tab_icons(appdir):  # noqa: F811
    with client(appdir) as web:
        for path in ("/setup", "/add", "/review", "/settings", "/help", "/month/print"):
            page = web.get(path)
            assert page.is_success and "<title>GI Log · " in page.text
            assert 'rel="icon"' in page.text and "/static/icon-16.png" in page.text
            assert page.text.count('action="/desktop/quit"') == 1
            assert '<dialog id="quit-dialog"' in page.text
            assert "Quit GI Log? Your cases are saved." in page.text
            assert "unsaved text" in page.text and ">Cancel</button>" in page.text
            if path != "/month/print":
                assert (
                    page.text.index("<summary>More")
                    < page.text.index(">Quit</button>")
                    < page.text.index("</nav>")
                )
        assert "<title>GI Log · Review</title>" in web.get("/review").text
        for size in (16, 32):
            picture = web.get(f"/static/icon-{size}.png")
            assert picture.headers["content-type"] == "image/png"
            assert picture.content == icon(size)


@pytest.mark.parametrize("mode", ["demo", "preview"])
def test_practice_never_quits_the_log(appdir, mode):  # noqa: F811
    with client(appdir, **{mode: True}) as web:
        for path in ("/review", "/month/print"):
            page = web.get(path).text
            assert 'rel="icon"' in page and "<title>GI Log · " in page
            assert "/desktop/quit" not in page and ">Quit</button>" not in page
        assert web.post("/desktop/quit").status_code == 403
        assert not web.app.state.desktop.quitting


@pytest.mark.parametrize("fixtures", [True, False])
def test_quit_is_local_post_only_and_stops_without_an_applet(
    appdir,  # noqa: F811
    monkeypatch,
    fixtures,
):
    stop = Mock()
    state = desktop.Desktop(appdir, appdir.home, {}, stop)
    with TestClient(session(state)) as web:
        monkeypatch.setattr(desktop, "sys", SimpleNamespace(platform="linux"))
        if not fixtures:
            monkeypatch.delenv("GI_LOG_FIXTURES")
        assert web.get("/desktop/quit").status_code == 405
        assert web.post("/desktop/quit", headers={"origin": "null"}).status_code == 403
        stop.assert_not_called()
        page = web.post("/desktop/quit")
        assert page.is_success and CLOSED in page.text
        assert 'rel="icon"' in page.text and "<title>GI Log · Closed" in page.text
        assert web.get("/static/icon-16.png").content == icon(16)
        assert (
            "Quit</button>" not in page.text and not (appdir.home / "ci-quit").exists()
        )
        stop.assert_called_once_with()
        assert (
            state.quitting and web.post("/add", data=form("token")).status_code == 409
        )
        assert not (appdir.home / "request.json").exists()


class Clock:
    def timer(self, delay, action):
        self.remaining = delay
        self.action = action
        return self

    def start(self):
        self.running = True

    def cancel(self):
        self.running = False

    def advance(self, seconds):
        self.remaining -= seconds
        if self.running and self.remaining <= 0:
            self.running = False
            self.action()


@pytest.mark.parametrize("fixtures", [True, False])
@pytest.mark.parametrize("applet_stops", [True, False])
def test_mac_quit_with_v0121_launcher(
    appdir,  # noqa: F811
    monkeypatch,
    applet_stops,
    fixtures,
):
    # The existing launcher has no quit capability flag or quit operation.
    options = {"demo": False, "available": ["v0.12.2", "Example"], "message": ""}
    stop, clock = Mock(), Clock()
    marker = appdir.home / "ci-quit"
    state = desktop.Desktop(appdir, appdir.home, options, stop)
    with TestClient(session(state)) as web:
        assert 'action="/desktop/quit"' in web.get("/").text
        monkeypatch.setattr(desktop, "sys", SimpleNamespace(platform="darwin"))
        if not fixtures:
            monkeypatch.delenv("GI_LOG_FIXTURES")
        monkeypatch.setattr(desktop, "Timer", clock.timer)
        assert CLOSED in web.post("/desktop/quit").text
        assert marker.is_file()
        assert not (appdir.home / "request.json").exists()
        clock.advance(3 if applet_stops else 14.99)
        assert marker.is_file()
        stop.assert_not_called()
        if not applet_stops:
            clock.advance(0.02)
            assert not marker.exists()
            stop.assert_called_once_with()
        # Leaving the lifespan simulates the launcher's ordinary SIGTERM.
    assert not marker.exists()
    clock.advance(20)
    assert stop.call_count == int(not applet_stops)


def test_quitting_interrupts_active_and_queued_readings(appdir):  # noqa: F811
    started, finish, timed_out = Event(), Event(), Event()

    def read(*args):
        started.set()
        if not finish.wait(4):
            timed_out.set()

    try:
        with client(appdir) as web:
            worker = web.app.state.reader
            worker.injected = Mock(version="a" * 64, read=Mock(side_effect=read))
            web.post("/add", data=form("token\ntoken"))
            assert started.wait(2)
            assert CLOSED in web.post("/desktop/quit").text
            assert worker.stopped
        assert not timed_out.is_set()
        worker.injected.read.assert_called_once()
        with connect(appdir.db) as db:
            assert [
                tuple(row)
                for row in db.execute(
                    "SELECT reader_state,second_reading FROM case_readings"
                )
            ] == [("unavailable", None)] * 2
    finally:
        finish.set()


def test_quit_during_first_read_stops_model_startup(appdir, monkeypatch):  # noqa: F811
    from giwrvu import second_reader
    from giwrvu.extract import local_reader

    folder = appdir.home / "models"
    (folder / local_reader.MODEL).write_bytes(b"example")
    process = Mock()
    process.poll.return_value = None
    monkeypatch.setattr(local_reader, "shutil", Mock(which=lambda _: "example"))
    monkeypatch.setattr(local_reader, "socket", MagicMock())
    monkeypatch.setattr(
        local_reader, "subprocess", Mock(Popen=Mock(return_value=process))
    )
    checking, respond = Event(), Event()

    def health(*args, **kwargs):
        checking.set()
        respond.wait(4)
        raise OSError

    probe = Mock(side_effect=health)
    monkeypatch.setattr(local_reader.LocalReader, "_call", probe)
    with client(appdir) as web:
        worker = web.app.state.reader
        worker.required_hash = local_reader.fingerprint(folder / local_reader.MODEL)
        worker.timeout = 2
        with connect(appdir.db) as db:
            second_reader.configure(db, str(folder))
        try:
            web.post("/add", data=form("token"))
            assert checking.wait(2)
            assert CLOSED in web.post("/desktop/quit").text
        finally:
            respond.set()
    probe.assert_called_once()
    process.terminate.assert_called_once()
    with connect(appdir.db) as db:
        assert (
            db.execute("SELECT reader_state FROM case_readings").fetchone()[0]
            == "unavailable"
        )


def test_dialogs_at_phone_width_with_keyboard(appdir):  # noqa: F811
    from test_review_card import reading_page

    def focused_dialog(page, name):
        dialog = page.locator(f"dialog#{name}:modal")
        dialog.wait_for()
        assert page.locator("dialog:modal").count() == 1
        assert dialog.evaluate(
            "d => d.contains(document.activeElement) && d.scrollWidth <= d.clientWidth"
        )
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        return dialog

    with (
        client(appdir, supports_running_updates=True) as web,
        reading_page(web) as page,
    ):
        page.set_viewport_size({"width": 390, "height": 800})
        page.goto("http://testserver/add")
        quit_button = page.locator("nav #quit")
        quit_button.click()
        dialog = focused_dialog(page, "quit-dialog")
        assert "unsaved text" not in dialog.inner_text()
        page.keyboard.press("Escape")
        assert not dialog.count()
        page.locator("#text").fill("token")
        quit_button.click()
        assert "unsaved text" in focused_dialog(page, "quit-dialog").inner_text()
        dialog.get_by_text("Cancel").click()
        assert page.locator("#text").input_value() == "token"
        (appdir.home / "latest.json").write_text(
            '{"tag_name":"v0.12.0","body":"' + "x" * 1750 + '"}'
        )
        web.get("/open")
        page.locator('button[value="preview"]').click()
        page.locator("#lookup-results").wait_for()
        assert not page.locator("dialog:modal").count()
        quit_button.click()
        assert "unsaved text" in focused_dialog(page, "quit-dialog").inner_text()
        page.keyboard.press("Escape")
        page.goto("http://testserver/review")
        update = focused_dialog(page, "update-offer")
        assert update.locator(".release-notes").evaluate(
            "n => n.scrollHeight > n.clientHeight"
        )
        page.keyboard.press("Escape")
        assert not update.count()
        quit_button.click()
        focused_dialog(page, "quit-dialog").get_by_role("button", name="Quit").click()
        page.get_by_text(CLOSED).wait_for()

    with client(appdir, available=["v0.12.0", "New"]) as web, reading_page(web) as page:
        page.set_viewport_size({"width": 390, "height": 800})
        page.keyboard.press("Escape")
        focused_dialog(page, "update-offer")
    with (
        client(appdir, message="GI Log was updated. A backup was saved.") as web,
        reading_page(web) as page,
    ):
        page.set_viewport_size({"width": 390, "height": 800})
        finished = focused_dialog(page, "update-finished")
        page.keyboard.press("Escape")
        assert not finished.count()
