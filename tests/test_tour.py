"""Walk the real practice forms with plain HTTP, including the Mac restart."""

import json
import re
from html import unescape

from fastapi.testclient import TestClient
from test_desktop_web import appdir  # noqa: F401

from giwrvu.desktop.preview import preview
from giwrvu.desktop.server import session
from giwrvu.desktop.web import Desktop
from giwrvu.intake import connect


def stage(response, number):
    assert response.is_success
    panel = response.text.split('id="tour"')[1].split("</aside>")[0]
    assert f"Step {number} of 8" in panel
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
        stage(
            web.post(
                "/add",
                data={"service_date": "2099-01-12", "text": "123456789", "site_id": 1},
            ),
            1,
        )
        page = add(web, page)
        assert all(
            name in stage(page, 2) for name in ("Change", "Edit", "More", "Later")
        )
        assert all(page.context["counts"][key] for key in ("needs", "check", "clear"))
        assert f"{page.context['counts']['clear']} cases are ready" in page.text
        assert "How to review a day" not in page.text
        page = web.post("/tour/next")
        stage(page, 3)
        assert page.context["opened"] == 7
        assert re.findall(r'id="case-(\d+)"', page.text) == ["7"]
        assert "Same lesion" in page.text
        page = submit(web, page, "inclusion", decision="different")
        stage(page, 3)
        page = submit(web, page, "inclusion", decision="same")
        assert "Same lesion" in page.context["undo"]["message"]
        comparison = stage(page, 3)
        assert "changed" in comparison.lower()
        assert page.context["practice_card"]["total"] in comparison
        page = web.post("/tour/next")
        stage(page, 4)
        assert page.context["opened"] == 11
        page = web.get("/review")
        assert page.context["opened"] == 11 and 'id="case-7"' not in page.text
        assert "Edit" in page.text
        page = submit(web, page, "units", units="1")
        assert "Start this case over" not in stage(page, 4)
        page = submit(web, page, "units", units="2")
        assert "Start this case over" in stage(page, 4) and "More" in stage(page, 4)
        page = submit(web, page, "reset")
        stage(page, 5)
        page = submit(web, page, "confirm")
        assert "Undo" in stage(page, 5) and "again" in stage(page, 5)
        token = page.context["undo"]["token"]
        page = web.post("/review/11/undo", data={"undo": token})
        stage(page, 6)
        assert page.context["ready"] > 1
        page = web.post(
            "/review/11/confirm_clear", data={"expected": page.context["ready"]}
        )
        stage(page, 7)
        assert "already confirmed" in stage(web.post("/tour/back"), 6)
        stage(web.post("/tour/skip"), 7)
        page = web.get("/month")
        assert page.context["report"].month.total > 0
        assert "Help" in stage(page, 8)
        assert "Continue tour" in web.post("/tour/end").text
        stage(web.post("/tour/resume", data={"return_to": "/help"}), 8)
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


def test_installed_start_and_end_use_demo_restart_and_never_write_real_log(appdir):  # noqa: F811
    home = appdir.home

    def state(**options):
        return Desktop(appdir, home, options, lambda: None)

    with TestClient(session(state(demo=True))) as web:
        web.post("/review/7/later", data={"reason": "parked"})
        web.post("/review/1/confirm")
    with TestClient(session(state())) as web:
        assert "Start tour" in web.get("/review").text
        web.post("/tour/dismiss")
        assert "Start tour" not in web.get("/review").text
        assert "Start tour" in web.get("/help").text
        assert web.post("/tour/reset").status_code == 403
        assert start(web, "/review?case_id=1").is_success
    request = json.loads((home / "request.json").read_text())
    assert request["operation"] == "demo" and request["tour"] == "start"
    before = appdir.db.read_bytes()
    log = (home / "logs/usage.sqlite3").read_bytes()
    with TestClient(session(state(demo=True, **request))) as web:
        page = web.get("/")
        page = add(web, page)
        stage(page, 2)
        stage(web.post("/tour/reset"), 1)
        assert appdir.db.read_bytes() == before
        assert len(web.get("/review").context["cards"]) == 10
        assert web.post("/tour/end").is_success
    assert log == (home / "logs/usage.sqlite3").read_bytes()
    request = json.loads((home / "request.json").read_text())
    assert (
        request["operation"] == "demo" and request["return_to"] == "/review?case_id=1"
    )
    with TestClient(session(state(**request))) as web:
        assert web.get("/", headers={"X-GI-Probe": "1"}).is_success
        page = web.get("/")
        assert page.url.path == "/review" and page.url.query == b"case_id=1"
        assert "Start tour" not in page.text
        assert web.get("/").url.query == b""
    with connect(home / "demo/demo.sqlite3") as db:
        assert not db.execute("SELECT 1 FROM cases WHERE status!='draft'").fetchone()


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
