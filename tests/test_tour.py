"""Walk the real practice forms with plain HTTP, including the two installed apps."""

import asyncio
import re
from html import unescape
from threading import Event
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi.testclient import TestClient
from test_desktop_web import appdir  # noqa: F401
from test_web import form

from giwrvu.desktop.preview import preview
from giwrvu.desktop.server import session
from giwrvu.desktop.web import Desktop
from giwrvu.intake import connect


def stage(response, number):
    assert response.is_success
    panel = response.text.split('id="tour"')[1].split("</aside>")[0]
    assert f"Step {number} of 8" in panel
    for paragraph in re.findall(r"<p\b[^>]*>(.*?)</p>", panel, re.DOTALL):
        assert "<a " not in paragraph
    for label in ("Back", "Skip this step", "End tour", "Start over"):
        assert label in panel
    return panel


def start(web, origin="/help"):
    return web.post("/tour/start", data={"return_to": origin})


def add(web, page):
    stage(page, 1)
    assert page.url.path == "/add"
    text = unescape(
        re.search(r'<textarea id="text"[^>]*>(.*?)</textarea>', page.text, re.DOTALL)[1]
    )
    date = re.search(r'name="service_date" required value="([^"]+)"', page.text)[1]
    assert text and date.startswith("2099-01")
    return web.post(
        "/add",
        data={
            "service_date": date,
            "context": page.context["context"],
            "text": text,
            "site_id": 1,
            "action": "save",
        },
    )


def submit(web, page, operation, **fields):
    case = page.context["opened"]
    url = f"/review/{case}/{operation}"
    forms = re.findall(f'<form [^>]*action="{url}".*?</form>', page.text, re.DOTALL)
    form = next(f for f in forms if all(f'name="{k}"' in f for k in fields))
    hidden = dict(re.findall(r'type="hidden" name="(\w+)" value="([^"]*)"', form))
    return web.post(url, data=hidden | fields)


def test_preview_tour_uses_review_and_doing_the_wrong_thing_does_not_advance(tmp_path):
    with TestClient(preview(tmp_path)) as web:
        web.post("/desktop/later")
        assert "Start tour" in web.post("/desktop/setup", data={"step": 7}).text
        baseline = (tmp_path / "data/giwrvu.sqlite3").read_bytes()
        page = start(web)
        assert "Demo" in page.text and "Practice values" in page.text
        assert 'href="/add">Open Add cases</a>' in stage(web.get("/help"), 1)
        stage(
            web.post(
                "/add",
                data={"service_date": "2099-01-12", "text": "123456789", "site_id": 1},
            ),
            1,
        )
        page = add(web, page)
        assert all(
            name in stage(page, 2)
            for name in ("Change", "Edit", "More", "Set aside for later")
        )
        assert all(page.context["counts"][key] for key in ("needs", "check", "clear"))
        assert f"{page.context['counts']['clear']} cases are ready" in page.text
        assert "How to review a day" not in page.text
        assert "Return to the practice cards</a>" in stage(web.get("/help"), 2)
        page = web.post("/tour/next")
        assert "the card below" in stage(page, 3)
        comparison = page.context["opened"]
        assert "EMR" in page.context["practice_card"]["raw"]
        assert re.findall(r'id="case-(\d+)"', page.text) == [str(comparison)]
        assert "Same lesion" in page.text
        page = submit(web, page, "inclusion", decision="different")
        stage(page, 3)
        page = submit(web, page, "inclusion", decision="same")
        assert "Same lesion" in page.context["undo"]["message"]
        result = stage(page, 3)
        assert "changed" in result.lower()
        assert page.context["practice_card"]["total"] in result
        page = web.post("/tour/next")
        stage(page, 4)
        assert page.context["opened"] == 11
        page = web.get("/review")
        assert (
            page.context["opened"] == 11 and f'id="case-{comparison}"' not in page.text
        )
        assert "Edit" in page.text
        from test_review_edit import edit_case

        line = page.context["practice_card"]["lines"][0]["line_id"]
        page = edit_case(web, 11, **{f"units_{line}": "1"})
        assert "Start over" not in stage(page, 4).split("</h2>")[1]
        page = edit_case(web, 11, **{f"units_{line}": "2"})
        assert "Start over" in stage(page, 4) and "Save" in stage(page, 4)
        page = edit_case(web, 11, intent="reset")
        assert "Save to start over" in page.text
        page = edit_case(web, 11, reset="yes")
        stage(page, 5)
        page = submit(web, page, "confirm")
        assert "Undo" in stage(page, 5) and "again" in stage(page, 5)
        token = page.context["undo"]["token"]
        page = web.post("/review/11/undo", data={"undo": token})
        assert "the ready cases below" in stage(page, 6)
        assert page.context["ready"] > 1
        page = web.post(
            "/review/11/confirm_clear", data={"expected": page.context["ready"]}
        )
        assert "<strong>Summary</strong> at the top" in stage(page, 7)
        assert 'href="/summary"' in page.text
        assert "already confirmed" in stage(web.post("/tour/back"), 6)
        stage(web.post("/tour/skip"), 7)
        page = web.get("/summary")
        assert page.is_success and page.context["report"].month.total > 0
        assert "Help" in stage(page, 8) and "Summary" in stage(page, 8)
        for label in ("All case types", "Hospital check", "Call weeks"):
            assert label in stage(page, 8)
        assert "Confirmed cases" in page.text
        assert "Continue tour" in web.post("/tour/end").text
        resumed = web.post("/tour/resume", data={"return_to": "/help"})
        assert resumed.url.path == "/summary"
        stage(resumed, 8)
        assert "Give feedback" in stage(web.get("/help"), 8)
        assert "Leave demo" in stage(web.get("/feedback"), 8)
        result = web.post("/tour/end")
        assert result.url.path == "/help" and 'id="tour"' not in result.text
        assert "Continue tour" not in result.text
        assert baseline == (tmp_path / "data/giwrvu.sqlite3").read_bytes()


def test_preview_skip_back_resume_and_reset(tmp_path):
    with TestClient(preview(tmp_path)) as web:
        web.post("/desktop/later")
        page = start(web, "/month?month=2099-01")
        for n in range(1, 9):
            stage(page, n)
            if n < 8:
                page = web.post("/tour/skip")
        for n in range(8, 0, -1):
            stage(page, n)
            page = web.post("/tour/back")
        assert page.url.path == "/month" and page.url.query == b"month=2099-01"
        stage(add(web, start(web)), 2)
        web.post("/tour/skip")
        web.post("/tour/end")
        assert "Continue tour" in web.get("/help").text
        stage(web.post("/tour/resume", data={"return_to": "/review"}), 3)
        stage(web.post("/tour/reset"), 1)
        stage(web.post("/tour/skip"), 2)
        assert len(web.get("/review").context["cards"]) == 10
        for _ in range(7):
            page = web.post("/tour/skip")
        assert page.url.path == "/review" and 'id="tour"' not in page.text


def test_tour_waits_for_its_practice_card_without_opening_another(tmp_path):
    with TestClient(preview(tmp_path)) as web:
        web.post("/desktop/later")
        start(web)
        web.post("/tour/skip")
        with connect(tmp_path / "demo/demo.sqlite3") as db:
            key = db.execute(
                "SELECT case_id FROM case_lines WHERE action_id='colon_emr'"
            ).fetchone()[0]
            db.execute(
                "UPDATE case_readings SET reader_state='pending' WHERE case_id=?",
                (key,),
            )
        page = web.post("/tour/next")
        stage(page, 3)
        assert page.context["opened"] is None and "Loading…" in page.text
        assert re.findall(r'id="case-(\d+)"', page.text) == [str(key)]
        with connect(tmp_path / "demo/demo.sqlite3") as db:
            db.execute(
                "UPDATE case_readings SET reader_state='unavailable' WHERE case_id=?",
                (key,),
            )
        update = web.get(f"/review/readings?case_id=10&waiting={key}")
        assert "Same lesion" in update.text and "Loading…" not in update.text
        assert 'name="open-case" open' not in update.text
        assert 'id="queue"' not in update.text and "Confirm all" not in update.text
        stage(web.get("/review"), 3)


LOG = "http://127.0.0.1:8101"
DEMO = "http://127.0.0.1:8102"


def destination(response):
    # Both pages restrict form submissions to their own origin. Follow the
    # subsequent same-tab navigation as a browser would.
    assert response.is_success
    assert "form-action 'self'" in response.headers["content-security-policy"]
    return unescape(
        re.search(r'<meta http-equiv="refresh" content="0;url=([^"]+)"', response.text)[
            1
        ]
    )


@pytest.fixture
def installed(appdir, monkeypatch):  # noqa: F811
    # Exercise Uvicorn startup and shutdown, replacing only the listening socket.
    listener = Mock(wait_closed=AsyncMock())
    listener.sockets = [Mock()]
    listener.sockets[0].getsockname.return_value = ("127.0.0.1", 8102)
    bind = AsyncMock(return_value=listener)
    monkeypatch.setattr(asyncio.BaseEventLoop, "create_server", bind)
    quit_request = Mock()
    state = Desktop(appdir, appdir.home, {"demo": False}, quit_request)
    with TestClient(session(state), base_url=LOG) as web:
        assert not (appdir.home / "demo").exists()
        bind.assert_not_called()
        yield web, state
        quit_request.assert_not_called()
        assert not state.quitting and not (appdir.home / "request.json").exists()
    bind.assert_awaited_once()
    assert (
        bind.call_args.kwargs["host"] == "127.0.0.1"
        and bind.call_args.kwargs["port"] == 0
    )
    listener.close.assert_called_once()
    listener.wait_closed.assert_awaited_once()
    assert (
        web.app.state.reader.stopped
        and state.demo_server.server.config.app.state.reader.stopped
    )


def test_installed_tour_uses_the_same_demo_and_returns_to_the_original_page(installed):
    web, state = installed
    assert "Start tour" in web.get("/review").text
    web.post("/tour/dismiss")
    assert "Start tour" not in web.get("/review").text
    assert "Start tour" in web.get("/help").text
    assert web.post("/tour/reset").status_code == 403
    assert destination(web.post("/desktop/demo")) == DEMO + "/review"
    demo = TestClient(state.demo_server.server.config.app, base_url=DEMO)
    demo.post("/review/7/later", data={"reason": "parked"})
    demo.post("/review/1/confirm")
    origin = "/review?case_id=1&move=open"
    state.usage.wait()
    before = state.store.db.read_bytes(), state.usage.path.read_bytes()
    assert destination(start(web, origin)) == DEMO + "/add"
    page = demo.get("/add")
    assert "Back to my log" in page.text
    page = add(demo, page)
    stage(page, 2)
    stage(demo.post("/tour/reset"), 1)
    assert len(demo.get("/review").context["cards"]) == 10
    summary = demo.get("/summary").context
    assert summary["contract"].start_date is None
    assert summary["contract"].call_week_wrvu is None
    assert not summary["report"].weeks and not summary["report"].hospital.covered
    assert destination(demo.post("/tour/end")) == LOG + origin
    assert before == (state.store.db.read_bytes(), state.usage.path.read_bytes())
    assert "Continue tour" in web.get("/help").text
    assert (
        destination(web.post("/tour/resume", data={"return_to": "/help"}))
        == DEMO + "/add"
    )
    for _ in range(7):
        demo.post("/tour/skip")
    demo.get("/help")
    assert "Leave demo" in stage(demo.get("/feedback"), 8)
    assert destination(demo.post("/tour/end")) == LOG + "/help"
    assert "Continue tour" not in web.get("/help").text
    with connect(state.store.home / "demo/demo.sqlite3") as db:
        assert not db.execute("SELECT 1 FROM cases WHERE status!='draft'").fetchone()


def test_demo_beside_running_log_isolates_same_id_posts_and_background_work(installed):
    web, state = installed
    started, finish = Event(), Event()

    def read(*args):
        started.set()
        finish.wait(10)

    reader = web.app.state.reader
    reader.injected = Mock(version="a" * 64, read=read)
    sharing = state.sharing
    try:
        web.post("/add", data=form("colonoscopy"))
        assert started.wait(2)
        for path in ("/setup", "/settings?section=advanced"):
            page = web.get(path)
            assert (
                f'name="return_to" value="{path}"'
                in page.text.split('action="/desktop/demo"')[1].split("</form>")[0]
            )
        with state.medicare.lock:
            enter = web.post(
                "/desktop/demo", data={"return_to": "/settings?saved=contract"}
            )
            assert destination(enter) == DEMO + "/review"
            assert not state.medicare.stopping.is_set()
        assert not reader.stopped and not state.quitting
        assert state.store.usage is state.usage and state.sharing is sharing
        demo = TestClient(state.demo_server.server.config.app, base_url=DEMO)
        other = demo.app.state.desktop
        assert other.store.db == state.store.home / "demo/demo.sqlite3"
        assert other.store.db == demo.app.state.reader.database
        assert other.demo and other.usage.disabled and other.messages.disabled
        assert other.sharing.preview and not hasattr(other, "medicare")
        assert not other.can_check_updates()
        for path in (
            "/review",
            "/settings",
            "/add",
            "/help",
            "/month/print?month=2099-01",
        ):
            page = demo.get(path)
            assert "Demo. Made-up cases. Your own log is not changed." in page.text
            assert "Back to my log" in page.text
        assert "Back to my log" not in web.get("/review").text
        assert web.get("/open").url.path == "/setup"
        for client, foreign in ((web, DEMO), (demo, LOG)):
            assert (
                client.get("/review", headers={"Host": "untrusted.test"}).status_code
                == 400
            )
            assert (
                client.post(
                    "/review/1/note",
                    data={"note": "wrong"},
                    headers={"Origin": foreign},
                ).status_code
                == 403
            )
        assert web.post(
            "/review/1/note", data={"note": "local"}, headers={"Origin": LOG}
        ).is_success
        assert demo.post(
            "/review/1/note", data={"note": "practice"}, headers={"Origin": DEMO}
        ).is_success
        assert web.get("/review").context["cards"][0]["note"] == "local"
        with connect(state.store.home / "demo/demo.sqlite3") as db:
            assert (
                db.execute("SELECT note FROM cases WHERE case_id=1").fetchone()[0]
                == "practice"
            )
        assert demo.post("/sharing/consent", data={"choice": "on"}).status_code == 403
        assert (
            destination(demo.post("/desktop/demo")) == LOG + "/settings?saved=contract"
        )
        assert (
            destination(
                web.post("/desktop/demo", data={"return_to": "//elsewhere.test"})
            )
            == DEMO + "/review"
        )
        assert destination(demo.post("/desktop/demo")) == LOG + "/"
        with connect(state.store.db) as db:
            assert (
                db.execute("SELECT reader_state FROM case_readings").fetchone()[0]
                == "pending"
            )
    finally:
        finish.set()
    reader.drain()
    assert not web.get("/review").context["waiting"]


def test_tour_can_start_the_demo_and_the_banner_returns_to_setup(installed):
    web, state = installed
    assert destination(start(web, "/setup")) == DEMO + "/add"
    demo = TestClient(state.demo_server.server.config.app, base_url=DEMO)
    stage(demo.get("/add"), 1)
    assert destination(demo.post("/desktop/demo")) == LOG + "/setup"
    assert "Continue tour" in web.get("/help").text


def test_new_practice_log_clears_undo_without_resetting_the_other_log(tmp_path):
    with TestClient(preview(tmp_path)) as web:
        web.post("/desktop/later")
        original = web.post("/review/1/reopen").context["undo"]
        start(web)
        page = web.post("/tour/skip")
        assert not page.context["undo"]
        assert web.post("/review/1/confirm").context["undo"]
        web.post("/tour/end")
        assert web.get("/review").context["undo"] == original
        start(web)
        assert not web.post("/tour/skip").context["undo"]


def test_existing_practice_log_and_old_progress_are_replaced_once(appdir):  # noqa: F811
    from giwrvu.demo import practice, seed

    folder = appdir.home / "demo"
    old = folder / "demo.sqlite3"
    seed(old, synthetic_only=True)
    with connect(old) as db:
        db.execute("INSERT OR REPLACE INTO app_settings VALUES ('demo.practice','yes')")
        db.execute("UPDATE cases SET raw_text='Old practice case'")
    progress = folder / "tour.json"
    progress.write_text('{"step": 3, "added": 11, "phase": ""}')
    original = appdir.db.read_bytes()
    state = Desktop(appdir, appdir.home, {"demo": True}, lambda: None)
    assert not state.tour.saved
    assert practice(appdir) == old
    assert not progress.exists()
    with connect(old) as db:
        assert not db.execute(
            "SELECT 1 FROM cases WHERE raw_text='Old practice case'"
        ).fetchone()
        db.execute("UPDATE cases SET note='Keep this edit'")
    assert practice(appdir) == old
    with connect(old) as db:
        assert (
            db.execute(
                "SELECT count(*) FROM cases WHERE note='Keep this edit'"
            ).fetchone()[0]
            == 10
        )
    assert original == appdir.db.read_bytes()


def test_tour_reads_only_the_practice_database(tmp_path):
    from giwrvu.desktop.storage import Store
    from giwrvu.web.tour import Tour

    store = Store(tmp_path)
    tour = Tour(store)
    tour.begin("start", "/review")
    assert tour.entry()["text"]
    assert not store.db.exists()
