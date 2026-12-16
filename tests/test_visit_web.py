"""End-to-end visit entry with a synthetic catalog and fee table."""

import json
import re
import shutil
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from giwrvu.intake import connect
from giwrvu.refdata.fee_schedule import load_fee_schedule
from giwrvu.web.app import create_app

SAMPLE = Path(__file__).resolve().parents[1] / "sample"
DAY = "2099-01-08"


@pytest.fixture
def project(tmp_path):
    shutil.copytree(SAMPLE, tmp_path / "sample")
    shutil.copytree(SAMPLE / "catalog", tmp_path / "catalog")
    (tmp_path / "catalog/learn.csv").write_text(
        "section,title,body,example\n"
        "visits,Visit level by time or by complexity,First shape.,\n"
        "visits,B1 and B2: two circles,Second shape.,\n"
        "visits,Consults and hospital visits,Third shape.,\n"
    )
    config = tmp_path / "sample/settings.example.toml"
    config.write_text(
        config.read_text().replace('date_precision = "month"', 'date_precision = "day"')
    )
    database = tmp_path / "log.db"
    load_fee_schedule(SAMPLE / "fee_schedule.csv", database, "SAMPLE")
    return tmp_path, database


@pytest.fixture
def client(project):
    with TestClient(create_app(project[1], root=project[0])) as browser:
        yield browser


def fields(**changes):
    return {
        "service_date": DAY,
        "site_id": "1",
        "setting": "office",
        "kind": "new",
        "basis": "time",
        "minutes": "10",
        "payer": "other",
        **changes,
    }


def quote(client, data):
    html = client.post("/visits/preview", data=data)
    assert html.is_success
    return re.search(r'name="preview_key" value="([^"]+)"', html.text)[1]


def save(client, data):
    return client.post(
        "/visits", data={**data, "action": "save", "preview_key": quote(client, data)}
    )


def test_page_catalog_controls_and_links(client):
    assert 'href="/visits"' in client.get("/add").text
    page = client.get("/visits?date=" + DAY).text
    assert "Same-day procedure (modifier 25)" in page
    assert "Ongoing care of a serious or complex condition" in page
    guide = client.get("/guide").text
    for prefix in ("entry-visit-level", "entry-b1-and-b2"):
        link = re.search('href="/guide#(' + prefix + '[^"]+)"', page)[1]
        assert f'id="{link}"' in guide
    hospital = client.post(
        "/visits/preview",
        data=fields(setting="hospital", kind="initial", basis="complexity"),
    ).text
    assert "small or medium" in hospital and 'name="ongoing"' not in hospital
    assert "entry-consults" in hospital
    assert "Visit-complexity modifier" in client.get("/settings").text


def test_preview_is_read_only_and_stale_preview_cannot_save(client, project):
    data = fields(ongoing="on")
    page = client.post("/visits/preview", data=data)
    assert "Z0002-B1" in page.text and "2.32" in page.text
    assert (
        client.post(
            "/visits",
            data={
                **data,
                "minutes": "6",
                "action": "save",
                "preview_key": quote(client, data),
            },
        ).status_code
        == 409
    )
    below = client.post("/visits", data=fields(minutes="2", action="save"))
    assert "No code" in below.text and "preview_key" not in below.text
    with connect(project[1]) as db:
        assert db.execute("SELECT count(*) FROM visits").fetchone()[0] == 0
    assert (
        "Prolonged-service"
        in client.post("/visits/preview", data=fields(minutes="21")).text
    )


def test_consult_and_missing_fee_are_explicit(client, project):
    data = fields(kind="consult", payer="medicare")
    check = client.post("/visits", data={**data, "action": "save"})
    assert "Choose another shape." in check.text and 'name="report_as"' in check.text
    assert "preview_key" not in check.text
    with connect(project[1]) as db:
        assert not db.execute("SELECT 1 FROM visits").fetchone()
    assert save(client, {**data, "report_as": "established"}).is_success
    with connect(project[1]) as db:
        assert tuple(db.execute("SELECT setting,kind,code FROM visits").fetchone()) == (
            "office",
            "established",
            "Z0004",
        )
    assert (
        "No value in fee schedule"
        in save(client, fields(setting="hospital", kind="consult")).text
    )


def test_visit_saves_immediately_edit_and_delete_change_month(client, project):
    data = fields(ongoing="on", note="a private shape")
    saved = save(client, data)
    assert (
        saved.is_success
        and "Z0002-B1" in saved.text
        and "a private shape" in saved.text
    )
    assert "a private shape" not in client.get("/visits?date=2099-01-09").text
    page = client.get("/month")
    assert "Office visits" in page.text and "Visit uplift" in page.text
    assert page.context["report"].month.total == Decimal("2.32")
    assert "a private shape" not in client.get("/month/print?month=2099-01").text
    assert "a private shape" in client.get("/visits?edit=1").text
    changed = save(
        client,
        fields(
            visit_id="1",
            revision="0",
            basis="complexity",
            mdm="small",
            ongoing="on",
            same_day="on",
        ),
    )
    assert "Z0001-25" in changed.text
    with connect(project[1]) as db:
        assert json.loads(db.execute("SELECT modifiers FROM visits").fetchone()[0]) == [
            "25"
        ]
        assert db.execute("SELECT visit_id FROM corrections").fetchone()[0] == 1
        assert not db.execute("SELECT 1 FROM cases").fetchone()
    assert client.get("/month").context["report"].month.total == 1
    assert client.post("/visits/1/delete", data={"revision": "0"}).status_code == 409
    assert client.post("/visits/1/delete", data={"revision": "1"}).is_success
    assert client.get("/month?month=2099-01").context["report"].month.total == 0


def test_unsourced_choice_persists_and_undo_reinstates_check(client, project):
    data = fields(setting="hospital", kind="initial")
    page = save(client, data)
    assert (
        "Please check this catalog entry." in page.text
        and "Right every time" in page.text
    )
    assert "Hospital visits" in client.get("/month").text
    assert client.get("/month").context["report"].month.total == Decimal("2.50")
    assert client.post("/visits/1/always", data={"revision": "1"}).status_code == 409
    assert client.post("/visits/1/always", data={"revision": "0"}).is_success
    with TestClient(create_app(project[1], root=project[0])) as again:
        assert "Right every time" not in again.post("/visits/preview", data=data).text
        assert "Z0007" in again.get("/settings").text
        again.post("/settings/reviews/1/undo")
        assert "Right every time" in again.post("/visits/preview", data=data).text


def test_credit_setting_can_exclude_uplift_without_erasing_modifier(client, project):
    assert client.post(
        "/settings/contract", data={"visit_modifier": "B2", "credit_uplift": "no"}
    ).is_success
    assert (
        client.post("/settings/contract", data={"visit_modifier": "bad"}).status_code
        == 400
    )
    result = save(client, fields(ongoing="on"))
    assert "Z0002-B2" in result.text
    with connect(project[1]) as db:
        stored = db.execute(
            "SELECT wrvu_full,wrvu_credited,wrvu_uplift FROM visits"
        ).fetchone()
        assert tuple(stored) == ("2.64", "2.00", "0.64")
    page = client.get("/month")
    assert (
        page.context["report"].month.total == 2 and "Excluded from credit" in page.text
    )
    client.post("/settings/contract", data={"credit_uplift": "yes"})
    assert client.get("/month").context["report"].month.total == Decimal("2.64")


def test_note_identifier_guard_applies_before_saving(client, project):
    data = fields(note="shape 12345678")
    warning = save(client, data)
    assert "<mark>12345678</mark>" in warning.text
    with connect(project[1]) as db:
        assert not db.execute("SELECT 1 FROM visits").fetchone()
    token = re.search('name="accepted" value="([^"]+)"', warning.text)[1]
    assert save(client, {**data, "accepted": token}).is_success
    with connect(project[1]) as db:
        assert db.execute("SELECT note FROM visits").fetchone()[0] == data["note"]


@pytest.mark.parametrize(
    "precision,after,before",
    [
        ("day", "2027-01-01", "2026-12-31"),
        ("month", "2027-01", "2026-12"),
        ("year", "2027", "2026"),
    ],
)
def test_date_boundary_on_entry_and_edit(project, precision, after, before):
    root, database = project
    file = root / "sample/settings.example.toml"
    file.write_text(
        file.read_text().replace(
            'date_precision = "day"', f'date_precision = "{precision}"'
        )
    )
    with TestClient(create_app(database, root=root)) as browser:
        unavailable = browser.get("/visits?date=" + before).text
        assert re.search(r'name="ongoing"[^>]*disabled', unavailable)
        assert (
            "Available for visits from 1 January 2027. Before then this was reported with a "
            "separate add-on code, which the app does not handle."
        ) in unavailable
        assert save(browser, fields(service_date=after, ongoing="on")).is_success
        assert save(
            browser,
            fields(service_date=before, ongoing="on", visit_id="1", revision="0"),
        ).is_success
        with connect(database) as db:
            row = db.execute("SELECT * FROM visits").fetchone()
            assert row["service_date"] == before and not row["ongoing"]
            assert (
                json.loads(row["modifiers"]) == [] and Decimal(row["wrvu_uplift"]) == 0
            )
            assert row["wrvu_credited"] == row["wrvu_plain"] == "2.00"
            original, edited = db.execute(
                "SELECT before,after FROM corrections WHERE visit_id=1"
            ).fetchone()
            assert json.loads(original)["service_date"] == after and "B1" in original
            assert json.loads(edited)["service_date"] == before and "B1" not in edited


def test_right_every_time_stays_with_the_previewed_row(client):
    data = fields(setting="hospital", kind="initial")
    preview = quote(client, data)
    changed = client.post(
        "/visits/preview",
        data={**data, "minutes": "20", "preview_key": preview, "remember": "on"},
    )
    assert 'name="remember"' in changed.text
    assert not re.search(r'name="remember"[^>]*checked', changed.text)


def test_recorded_dates_remain_accessible_when_precision_changes(project):
    root, database = project
    config = root / "sample/settings.example.toml"
    initial = config.read_text()
    config.write_text(
        initial.replace('date_precision = "day"', 'date_precision = "month"')
    )
    with TestClient(create_app(database, root=root)) as browser:
        assert save(
            browser, fields(service_date="2099-02", note="first shape")
        ).is_success
    config.write_text(initial)
    with TestClient(create_app(database, root=root)) as browser:
        page = browser.get("/visits?date=2099-02")
        assert page.is_success and "first shape" in page.text
        assert page.context["precision"] == "day"
        assert browser.get("/visits?edit=1").context["precision"] == "month"
        assert save(browser, fields(note="second shape")).is_success
    config.write_text(
        initial.replace('date_precision = "day"', 'date_precision = "month"')
    )
    with TestClient(create_app(database, root=root)) as browser:
        page = browser.get("/visits?date=" + DAY)
        assert page.is_success and "second shape" in page.text
        assert browser.get("/visits?edit=2").context["precision"] == "day"
