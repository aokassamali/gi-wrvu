"""Exercise the local screen with a temporary log and synthetic attachments."""

import re
import shutil
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from test_credentials import entry, goal, item, paid

from giwrvu.credentials.files import MAX_BYTES
from giwrvu.credentials.ledger import STARTERS
from giwrvu.intake import connect
from giwrvu.web.app import create_app

SAMPLE = Path(__file__).resolve().parents[1] / "sample"
RECEIPT = ("slip.pdf", b"%PDF-1.5\nsynthetic\n%%EOF", "application/pdf")
CERTIFICATE = ("badge.png", b"\x89PNG\r\n\x1a\nsynthetic", "image/png")


@pytest.fixture
def project(tmp_path):
    root = tmp_path / "repo"
    shutil.copytree(SAMPLE, root / "sample")
    shutil.copytree(SAMPLE / "catalog", root / "catalog")
    return root, root / "private" / "sample.db"


@pytest.fixture
def client(project):
    with TestClient(create_app(project[1], root=project[0])) as browser:
        yield browser


def test_overview_starters_create_edit_and_archive(client, project):
    page = client.get("/credentials")
    for heading in (
        "Next due",
        "To be reimbursed",
        "Education",
        "Starter list",
        "Add credential",
    ):
        assert heading in page.text
    assert len(STARTERS) == 8
    for i, (name, kind) in enumerate(STARTERS):
        assert name in page.text
        starter = client.get(f"/credentials/new?starter={i}")
        assert starter.context["fields"] == {"name": name, "kind": kind}
    with connect(project[1]) as db:
        assert db.execute("SELECT count(*) FROM credentials").fetchone()[0] == 0
    today = datetime.now(UTC).astimezone().date()
    tomorrow = (today + timedelta(days=1)).isoformat()
    invalid = client.post("/credentials", data=item(name="123456"))
    assert invalid.status_code == 400 and "numbers are not stored here" in invalid.text
    page = client.post("/credentials", data=item(expires_on=tomorrow))
    assert page.is_success and page.url.path == "/credentials/1"
    assert 'href="https://example.test/blue"' in page.text
    client.post("/credentials", data=item(name="Another", expires_on=today.isoformat()))
    overview = client.get("/credentials").text
    assert "Due soon" in overview and overview.index("Another") < overview.index(
        "Blue circle"
    )
    assert 'id="credential-due"' in client.get("/settings").text
    assert re.search(r'id="credential-due"[^>]*>2</span>', client.get("/add").text)
    edited = client.post("/credentials/1/edit", data=item(archived="on", name="Box"))
    assert edited.is_success
    overview = client.get("/credentials").text
    assert "Box" not in overview and "Box" in client.get("/credentials?archived=1").text
    assert re.search(r'id="credential-due"[^>]*>1</span>', overview)
    assert client.get("/credentials/1/edit").context["fields"]["name"] == "Box"


def test_payment_receipt_outstanding_and_csv(client, project):
    client.post("/credentials", data=item())
    offered = client.post(
        "/credentials/1/payments", data=paid(), files={"receipt": RECEIPT}
    )
    assert offered.is_success and "Move the expiry date to 2099-05-25?" in offered.text
    with connect(project[1]) as db:
        assert (
            db.execute("SELECT expires_on FROM credentials").fetchone()[0]
            == "2099-01-25"
        )
        payment = db.execute("SELECT * FROM payments").fetchone()
        path = payment["receipt_path"]
        assert "slip" not in path and payment["receipt_label"] == "slip.pdf"
    assert (project[1].parent / "files" / path).read_bytes() == RECEIPT[1]
    assert client.get("/files/" + path).status_code == 404
    assert client.get("/credentials/payments/1/file").content == RECEIPT[1]
    assert client.post("/credentials/payments/1/expiry", data={}).status_code == 400
    assert "2099-01-25" in client.get("/credentials").text
    moved = client.post(
        "/credentials/payments/1/expiry",
        data={"confirm": "yes", "previous": "2099-01-25"},
    )
    assert moved.is_success and "2099-05-25" in client.get("/credentials").text
    assert "$24.15" in client.get("/credentials").text
    submitted = client.post(
        "/credentials/payments/1/reimbursement", data={"submitted_on": "2099-01-09"}
    )
    assert "Submitted for reimbursement" in submitted.text
    part = client.post(
        "/credentials/payments/1/reimbursement",
        data={"reimbursed_on": "2099-01-10", "reimbursed_amount": "4.05"},
    )
    assert part.is_success and "Partially reimbursed" in part.text
    for url in ("/credentials", "/credentials/reimbursements"):
        assert "$20.10" in client.get(url).text
    response = client.get("/credentials/payments.csv?start=2099-01-01&end=2099-01-31")
    assert response.headers["content-type"].startswith("text/csv")
    assert "attachment" in response.headers["content-disposition"]
    assert "24.15" in response.text and "4.05" in response.text
    assert all(
        s not in response.text for s in ("slip.pdf", path, "receipt", "Sample payment")
    )
    assert "Blue circle" in client.get("/credentials/ledger").text
    assert client.get("/credentials/payments.csv?start=b&end=c").status_code == 400


def test_education_progress_categories_and_certificate(client, project):
    client.post("/credentials", data=item())
    goal_data = goal(period_start="2000-01-01", period_end="2000-01-31")
    assert client.post("/credentials/1/requirements", data=goal_data).is_success
    page = client.post(
        "/credentials/education",
        data=entry(date="2000-01-01"),
        files={"certificate": CERTIFICATE},
    )
    assert (
        page.is_success and "Shape workshop" in page.text and "badge.png" in page.text
    )
    assert '<option value="Circles"' in page.text and "Behind" in page.text
    assert "1.25 / 5" in client.get("/credentials/1").text
    assert client.get("/credentials").context["behind"] == 1
    assert client.get("/credentials/education/1/file").content == CERTIFICATE[1]


@pytest.mark.parametrize(
    ("group", "file", "fields"),
    [("payments", RECEIPT, paid()), ("education", CERTIFICATE, entry())],
)
def test_download_and_delete_require_an_existing_record_and_explicit_consent(
    client, project, group, file, fields
):
    client.post("/credentials", data=item())
    if group == "payments":
        page = client.post(
            "/credentials/1/payments", data=fields, files={"receipt": file}
        )
    else:
        page = client.post(
            "/credentials/education", data=fields, files={"certificate": file}
        )
    path = f"/credentials/{group}/1"
    assert path + "/delete" in page.text and path + "/file" in page.text
    response = client.get(path + "/file")
    assert response.headers["content-type"] == file[2]
    assert file[0] in response.headers["content-disposition"]
    assert "no-store" in response.headers["cache-control"]
    assert file[0] in client.get(path + "/delete").text
    assert client.post(path + "/delete", data={}).status_code == 400
    assert client.get(path + "/file").content == file[1]
    assert client.post(path + "/delete", data={"confirm": "yes"}).is_success
    assert client.get(path + "/file").status_code == 404
    assert not list((project[1].parent / "files").iterdir())


def test_block_uploads_in_public_tree_without_blocking_the_ledger(project):
    root, _ = project
    with TestClient(create_app(root / "sample.db", root=root)) as browser:
        page = browser.get("/credentials/education")
        assert "private/" in page.text and 'type="file"' not in page.text
        refused = browser.post(
            "/credentials/education", data=entry(), files={"certificate": CERTIFICATE}
        )
        assert refused.status_code == 400 and "private/" in refused.text
        assert not (root / "files").exists()
        assert browser.post("/credentials/education", data=entry()).is_success


def test_oversize_and_mismatched_file_do_not_save_the_entry(client, project):
    for data in (b"bad", RECEIPT[1].ljust(MAX_BYTES + 1, b" ")):
        page = client.post(
            "/credentials/education",
            data=entry(),
            files={"certificate": ("bad.pdf", data, "application/pdf")},
        )
        assert page.status_code == 400
    with connect(project[1]) as db:
        assert db.execute("SELECT count(*) FROM education").fetchone()[0] == 0
    assert not list((project[1].parent / "files").glob("*"))


def test_calendar_download_is_local_and_revises_an_existing_event(client):
    client.post("/credentials", data=item())
    page = client.get("/credentials/calendar.ics")
    assert page.headers["content-type"].startswith("text/calendar")
    assert "attachment" in page.headers["content-disposition"]
    assert b"SUMMARY:Blue circle expires\r\n" in page.content
    assert b"SEQUENCE:0\r\n" in page.content
    assert b"SEQUENCE:1\r\n" in client.get("/credentials/calendar.ics").content


@pytest.mark.parametrize("method", ["edit", "payment"])
def test_next_requirements_are_offered_only_on_advance_and_copied_once(
    client, project, method
):
    client.post("/credentials", data=item())
    for data in (
        goal(category="Circles"),
        goal(hours="8"),
        goal(period_start="2098-01-01", period_end="2098-01-30"),
    ):
        assert client.post("/credentials/1/requirements", data=data).is_success
    if method == "payment":
        offered = client.post("/credentials/1/payments", data=paid())
        assert "Copy requirements" not in offered.text
        advanced = client.post(
            "/credentials/payments/1/expiry",
            data={"previous": "2099-01-25", "confirm": "yes"},
        )
    else:
        advanced = client.post(
            "/credentials/1/edit", data=item(expires_on="2099-05-25")
        )
    assert "Copy requirements" in advanced.text and "2099-05-01" in advanced.text
    with connect(project[1]) as db:
        assert (
            db.execute("SELECT count(*) FROM education_requirements").fetchone()[0] == 3
        )
    request = {"previous": "2099-01-25", "expires_on": "2099-05-25"}
    url = "/credentials/1/requirements/copy"
    assert client.post(url, data=request).status_code == 400
    for _ in range(2):
        assert client.post(url, data={**request, "confirm": "yes"}).is_success
    with connect(project[1]) as db:
        new = db.execute(
            "SELECT period_start,period_end,category,hours FROM education_requirements WHERE requirement_id>3 ORDER BY category"
        ).fetchall()
        assert list(map(tuple, new)) == [
            ("2099-05-01", "2099-05-30", "", "8"),
            ("2099-05-01", "2099-05-30", "Circles", "5"),
        ]
    earlier = client.post("/credentials/1/edit", data=item())
    assert "Copy requirements" not in earlier.text
    assert client.post(url, data={**request, "confirm": "yes"}).status_code == 409


def test_next_period_clamps_nonexistent_days(client):
    client.post("/credentials", data=item(cycle_months="1"))
    client.post("/credentials/1/requirements", data=goal(period_end="2099-01-31"))
    response = client.post(
        "/credentials/1/edit", data=item(cycle_months="1", expires_on="2099-02-25")
    )
    assert "2099-02-28" in response.text


def test_stale_forms_and_credential_ids_in_query_strings(client, project):
    assert client.get("/credentials/404/edit").status_code == 404
    assert (
        client.post(
            "/credentials/404/payments", data=paid(), files={"receipt": RECEIPT}
        ).status_code
        == 404
    )
    assert not list((project[1].parent / "files").glob("*"))
    assert (
        client.post(
            "/credentials/payments/404/expiry", data={"confirm": "yes"}
        ).status_code
        == 404
    )
    client.post("/credentials", data=item())
    created = client.post("/credentials?credential_id=1", data=item(name="Triangle"))
    assert created.url.path == "/credentials/2"
    assert client.get("/credentials/1/edit").context["fields"]["name"] == "Blue circle"
    assert client.post(
        "/credentials/education?credential_id=1", data=entry()
    ).is_success
