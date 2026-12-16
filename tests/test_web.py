import re
import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from giwrvu.cli import main
from giwrvu.intake import connect
from giwrvu.refdata.fee_schedule import load_fee_schedule
from giwrvu.web.app import create_app, serve

SAMPLE = Path(__file__).resolve().parents[1] / "sample"


@pytest.fixture
def project(tmp_path):
    shutil.copytree(SAMPLE, tmp_path / "sample")
    shutil.copytree(SAMPLE / "catalog", tmp_path / "catalog")
    database = tmp_path / "test.sqlite3"
    load_fee_schedule(SAMPLE / "fee_schedule.csv", database, "SAMPLE")
    return tmp_path, database


@pytest.fixture
def client(project):
    root, db = project
    with TestClient(create_app(db, root=root)) as browser:
        yield browser


def form(text):
    return {
        "text": text,
        "site_id": "1",
        "service_date": "2099-01-12",
        "context": "colon",
    }


def test_navigation_headers_empty_state_and_local_assets(client):
    assert client.get("/").url.path == "/add"
    page = client.get("/add")
    assert page.status_code == 200 and "no-store" in page.headers["cache-control"]
    assert "default-src 'self'" in page.headers["content-security-policy"]
    for label in (
        "Add cases",
        "Review",
        "Month",
        "Credentials",
        "ERCP",
        "EUS",
        "EGD",
        "Colonoscopy",
        "Flex sig",
        "Work it out",
    ):
        assert label in page.text
    assert (
        "<textarea" in page.text
        and ".txt,.csv" in page.text
        and 'hx-post="/add"' in page.text
    )
    assert "https://" not in page.text and "http://" not in page.text
    assets = re.findall(r'(?:src|href)="(/static/[^"]+)"', page.text)
    assert len([asset for asset in assets if asset.endswith(".css")]) == 1
    assert any("htmx" in path for path in assets)
    for url in assets:
        assert client.get(url).status_code == 200
    assert "No cases" in client.get("/review").text
    assert "M7" in client.get("/month").text
    assert "M10" in client.get("/credentials").text
    assert client.get("/docs").status_code == 404


def test_review_order_escaping_line_links_and_disabled_controls(client, project):
    text = "Colonoscopy | token\nColonoscopy | sp emr | snare 18 mm\ntoken <script>alert(1)</script> | odd"
    response = client.post("/add", data=form(text), follow_redirects=False)
    assert response.status_code == 303 and response.headers["location"].startswith(
        "/review"
    )
    # Today's catalog flags every line for review. Simulate a reviewed clear card.
    with connect(project[1]) as db:
        db.execute("UPDATE cases SET flag_level='clear', reasons='[]' WHERE case_id=1")
        db.execute(
            "UPDATE case_lines SET flag_level='clear', reasons='[]' WHERE case_id=1"
        )
    review = client.get("/review")
    assert review.status_code == 200
    html = review.text
    assert re.findall(r'<section class="card (\w+)"', html) == [
        "needs",
        "check",
        "clear",
    ]
    assert "Local site" in html and "Jan 2099" in html and "2099-01-12" not in html
    assert "<script>alert" not in html and "&lt;" in html and "&gt;" in html
    assert 'class="line dropped"' in html and "Z0001" in html and "Included" in html
    assert 'class="sp history"' in html and "sp emr" in html
    assert 'class="sp size"' in html and "18 mm" in html
    assert 'class="sp unmapped"' in html and 'class="sp not_coded"' in html
    assert "Circle" in html and "Z0004" in html and "4.00" in html
    assert "Draft total" in html and "8.00" in html and "confirmed 0.00" in html
    assert "check:unreviewed" not in html and "needs:unmapped" not in html
    assert "<details" in html and "<summary" in html
    assert "Confirm all clear (1)" in html
    for button in (
        "Edit codes",
        "Review later",
        "Confirm",
        "Resolve",
        "Confirm all clear",
    ):
        assert re.search(rf"<button[^>]*disabled[^>]*>{button}", html)
    spans = re.findall(r'<span class="sp coded"[^>]*data-lines="([^"]+)"', html)
    lines = re.findall(r'<tr class="line[^"]*"[^>]*data-lines="(\d+)"', html)
    assert spans and lines and any(i in group.split() for group in spans for i in lines)
    assert client.post("/review").status_code == 405


def test_warning_escapes_input_and_requires_every_confirmation(client, project):
    data = form("token\nsnare 12345678 | 1/2/2099 </textarea><script>alert(1)</script>")
    page = client.post("/add", data=data)
    assert "<mark>12345678</mark>" in page.text and "<mark>1/2/2099</mark>" in page.text
    assert "<script>alert" not in page.text and "&lt;/textarea&gt;" in page.text
    tokens = re.findall(r'name="accepted" value="([^"]+)"', page.text)
    assert len(tokens) == 2
    partial = client.post("/add", data={**data, "accepted": tokens[0]})
    assert "<mark>" in partial.text
    with connect(project[1]) as db:
        assert db.execute("SELECT COUNT(*) FROM cases").fetchone()[0] == 0
    response = client.post(
        "/add", data={**data, "accepted": tokens}, headers={"HX-Request": "true"}
    )
    assert response.headers["HX-Redirect"].startswith("/review")
    with connect(project[1]) as db:
        assert db.execute("SELECT COUNT(*) FROM cases").fetchone()[0] == 2


def test_review_uses_snapshots_and_separate_date_site_totals(client, project):
    client.post("/add", data=form("token"))
    with connect(project[1]) as db:
        db.execute("UPDATE cases SET status='confirmed', reasons='[\"check:new_key\"]'")
        db.execute("INSERT INTO sites(name) VALUES ('Second')")
    client.post(
        "/add", data={**form("snare"), "site_id": "2", "service_date": "2099-02-01"}
    )
    latest = client.get("/review").text
    assert "4.00" in latest and "confirmed 0.00" in latest and "Z0002" not in latest
    first = client.get("/review?case_id=1").text
    assert "confirmed 2.00" in first and "check:new_key" in first
    assert "Z0004" not in first


def test_cross_site_forms_and_invalid_inputs_do_not_write(client, project):
    assert (
        client.post(
            "/add", data=form("token"), headers={"Origin": "https://example.test"}
        ).status_code
        == 403
    )
    for invalid in (
        {"text": " "},
        {"context": "x"},
        {"site_id": "99"},
        {"service_date": "2099-02-31"},
    ):
        response = client.post("/add", data={**form("token"), **invalid})
        assert response.status_code == 400
    with connect(project[1]) as db:
        assert not db.execute("SELECT * FROM cases").fetchall()


def test_server_restricts_binding_and_cli_selects_database(project, monkeypatch):
    root, db = project
    calls = []
    monkeypatch.setattr("uvicorn.run", lambda app, **kwargs: calls.append(kwargs))
    for host in ("0.0.0.0", "localhost", "::", "192.0.2.1"):
        with pytest.raises(ValueError):
            serve(db, root=root, host=host)
    assert not calls
    serve(db, root=root, host="0.0.0.0", testing=True)
    assert calls.pop()["host"] == "0.0.0.0"
    assert main(["serve", "--db", str(db), "--port", "8065"], root=root) == 0
    assert calls[0]["host"] == "127.0.0.1" and calls[0]["port"] == 8065
    assert not (root / "private").exists()
