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


def test_review_order_escaping_line_links_and_confirmation_controls(client, project):
    text = "Colonoscopy | token\nColonoscopy | sp emr | snare 18 mm\ntoken <script>alert(1)</script> | odd"
    response = client.post("/add", data=form(text), follow_redirects=False)
    assert response.status_code == 303 and response.headers["location"].startswith(
        "/review"
    )
    # Today's catalog flags every line for review. Simulate a reviewed clear card.
    with connect(project[1]) as db:
        db.execute(
            "UPDATE cases SET flag_level='clear', reasons='[]', spans='[]' WHERE case_id=1"
        )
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
    # The two script tags are distinct unmapped spans with separate decisions.
    assert re.search(r"<button[^>]*disabled[^>]*>Confirm.*2 left", html)
    assert re.search(r"<button[^>]*data-confirm[^>]*>Confirm</button>", html)
    assert "Edit codes" in html and "Review later" in html
    assert "It was done today, add it" in html
    assert "Pick a procedure" in html and "Not a procedure" in html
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


def test_review_htmx_choices_and_conflicts(client, project):
    client.post("/add", data=form("token hazy"))
    assert "Confirm · 1 left" in client.get("/review").text
    assert client.post("/review/1/confirm").status_code == 409
    response = client.post(
        "/review/1/not_procedure",
        data={"start": "6", "revision": "0"},
        headers={"HX-Request": "true"},
    )
    assert response.status_code == 200 and 'id="queue"' in response.text
    assert 'class="sp not_coded"' in response.text and "<html" not in response.text
    assert client.post("/review/1/confirm", data={"revision": "0"}).status_code == 409
    assert "confirmed 2.00" in client.post("/review/1/confirm").text
    assert "Reopen" in client.get("/review").text
    assert "confirmed 0.00" in client.post("/review/1/reopen").text
    later = client.post("/review/1/later", data={"reason": "<script>ask</script>"})
    assert "Review later" in later.text and "&lt;script&gt;ask" in later.text
    assert "Resume" in later.text
    with connect(project[1]) as db:
        assert db.execute("SELECT status FROM cases").fetchone()[0] == "review_later"


def test_note_warnings_and_acknowledgement(client, project):
    client.post("/add", data=form("token"))
    url = "/review/1/note"
    note = "12345678 <script>sample</script>"
    warning = client.post(url, data={"note": note})
    assert (
        "<mark>12345678</mark>" in warning.text and "<script>sample" not in warning.text
    )
    with connect(project[1]) as db:
        assert db.execute("SELECT note FROM cases").fetchone()[0] == ""
    token = re.search(r'name="accepted" value="([^"]+)"', warning.text)[1]
    assert "Saved" in client.post(url, data={"note": note, "accepted": token}).text
    assert "&lt;script&gt;sample" in client.get("/review").text


def test_review_has_targeted_controls_and_catalog_search(client):
    client.post("/add", data={**form("pin | failed cannulation"), "context": "ercp"})
    page = client.get("/review").text
    for item in (
        "Count",
        "Duct",
        "Reduced",
        "Discontinued",
        "Extent reached",
        "Looks right",
        "Edit codes",
        "Add action",
        "Enter code",
    ):
        assert item in page
    assert 'data-context="ercp"' in page
    assert 'name="count"' in page and 'name="duct"' in page
    assert "blue pin" in page
    assert (
        client.post(
            "/review/1/details",
            data={"source": "ercp_stent_place@0", "count": "0", "duct": "biliary"},
        ).status_code
        == 409
    )
    changed = client.post(
        "/review/1/details",
        data={"source": "ercp_stent_place@0", "count": "1", "duct": "biliary"},
    )
    assert 'name="count"' not in changed.text and 'name="duct"' not in changed.text


def test_bulk_confirmation_count_is_validated(client, project):
    client.post("/add", data=form("Colonoscopy"))
    with connect(project[1]) as db:
        db.execute("UPDATE cases SET flag_level='clear', reasons='[]',spans='[]'")
        db.execute("UPDATE case_lines SET flag_level='clear',reasons='[]'")
    assert (
        client.post("/review/1/confirm_clear", data={"expected": "2"}).status_code
        == 409
    )
    result = client.post("/review/1/confirm_clear", data={"expected": "1"})
    assert "confirmed 1.00" in result.text and "Confirm all clear (0)" in result.text


def test_missing_variant_requests_the_catalog_attribute(client):
    html = client.post("/add", data={**form("choice"), "context": "egd"}).text
    assert "Choose" in html and "<label>Type" in html
    assert 'name="variant"' in html and 'value="new"' in html
    assert "Omit this action" in html
