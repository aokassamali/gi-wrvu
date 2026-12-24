"""Run the tab adapter in CPython against exactly the log in the static build."""

import asyncio
import csv
import hashlib
import io
import json
import re
import tarfile
import threading
from datetime import date
from html import unescape
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlencode
from zipfile import ZipFile

import anyio.to_thread
import pytest
from fastapi.testclient import TestClient
from test_credentials import entry, item, paid

from giwrvu import webdemo
from giwrvu.desktop.server import session
from giwrvu.desktop.storage import Store
from giwrvu.desktop.web import Desktop
from giwrvu.intake import connect
from giwrvu.settings import PROJECT_ROOT
from scripts import build_web_demo as builder

PREFIX = "/gi-wrvu/s/test-tab"
RELEASE = {"version": "v1.2.3", "commit": "a" * 40}
TODAY = date(2028, 2, 29)


@pytest.fixture(scope="module")
def cache(tmp_path_factory):
    folder = tmp_path_factory.mktemp("cache")
    engine = folder / "pyodide-1.2.3.tgz"
    with tarfile.open(engine, "w:gz") as archive:
        for name in builder.RUNTIME_FILES:
            content = b'{"info":{"python":"3.14.2"},"packages":{}}'
            member = tarfile.TarInfo("package/" + name)
            member.size = len(content)
            archive.addfile(member, io.BytesIO(content))
    wheel = folder / "square-1.0-py3-none-any.whl"
    with ZipFile(wheel, "w") as archive:
        archive.writestr("square-1.0.dist-info/LICENSE", "Example terms")
    packages = [
        {
            "file": path.name,
            "kind": kind,
            "url": f"https://example.test/{path.name}",
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            "licence": licence,
        }
        for path, kind, licence in [
            (engine, "engine", "MPL-2.0"),
            (wheel, "pypi", "MIT"),
        ]
    ]
    return folder, packages


def test_build_checks_cached_and_missing_packages(tmp_path, cache, monkeypatch):
    folder, packages = cache
    bad = packages[1] | {"sha256": "0" * 64}
    with pytest.raises(ValueError, match="SHA-256"):
        builder.build(tmp_path / "site", folder, [packages[0], bad], RELEASE)
    empty = tmp_path / "empty"
    with pytest.raises(ValueError, match="HTTPS"):
        builder.build(
            tmp_path / "site", empty, [bad | {"url": "http://example.test/x"}], RELEASE
        )
    monkeypatch.setattr(builder, "download", lambda url: b"wrong")
    with pytest.raises(ValueError, match="SHA-256"):
        builder.build(tmp_path / "site", empty, [bad], RELEASE)
    assert not (empty / bad["file"]).exists()

    fetched = []

    def download(url):
        fetched.append(url)
        return (folder / packages[1]["file"]).read_bytes()

    monkeypatch.setattr(builder, "download", download)
    for _ in range(2):
        builder.verified(empty, packages[1])
    assert fetched == [packages[1]["url"]]


@pytest.fixture(scope="module")
def release(tmp_path_factory, cache):
    folder, packages = cache
    site = tmp_path_factory.mktemp("site") / "gi-wrvu"
    builder.build(site, folder, packages, RELEASE)
    return site


def test_repeatable_versioned_public_files_only(tmp_path, release, cache):
    folder, packages = cache
    builder.build(tmp_path, folder, packages, RELEASE)

    def files(site):
        return {
            p.relative_to(site): p.read_bytes() for p in site.rglob("*") if p.is_file()
        }

    assert files(tmp_path) == files(release)
    (assets,) = (p for p in release.iterdir() if p.is_dir())
    assert re.fullmatch(r"v1\.2\.3-[a-f0-9]{8,16}", assets.name)
    assert {p.name for p in release.iterdir()} == {
        "404.html",
        "index.html",
        "sw.js",
        assets.name,
    }
    index = (release / "index.html").read_text()
    for name in ("shell.css", "shell.js"):
        assert assets.name + "/" + name in index
    assert "wasm-unsafe-eval" in index and "unsafe-inline" not in index
    assert "Don't enter real patient information" in index
    assert "Start again" in (release / "404.html").read_text()
    licences = (assets / "licences.txt").read_text()
    for label in (
        "Pyodide",
        "MPL-2.0",
        "Python 3.14.2",
        "PSF-2.0",
        "square",
        "1.0",
        "MIT",
    ):
        assert label in licences
    for package in packages:
        assert package["url"] in licences
    wheel = packages[1]["file"]
    assert (assets / wheel).read_bytes() == (folder / wheel).read_bytes()
    with ZipFile(assets / "app.zip") as archive:
        names = archive.namelist()
        assert not any(
            {"private", "tests", "ml", "__pycache__", "bench"} & set(Path(name).parts)
            or "benchmark" in name
            or name.endswith("fee_schedule.csv")
            for name in names
        )
        assert json.loads(archive.read("release.json")) == RELEASE
        assert "src/giwrvu/webdemo.py" in names
        assert "pyproject.toml" in names
        assert "sample/settings.example.toml" in names


@pytest.fixture(scope="module")
def app_root(tmp_path_factory, release):
    root = tmp_path_factory.mktemp("unpacked")
    with ZipFile(next(release.glob("*/app.zip"))) as archive:
        archive.extractall(root)
    return root


@pytest.fixture
def request_app(app_root, tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Browser demo started a thread or process")

    monkeypatch.setattr(threading.Thread, "start", forbidden)
    monkeypatch.setattr("subprocess.Popen", forbidden)
    original = anyio.to_thread.run_sync
    handle = webdemo.adapter(PREFIX, app_root, tmp_path, TODAY)

    def call(path, data=None, headers=()):
        method = "GET" if data is None else "POST"
        fields = list(headers)
        if data is not None:
            fields.append(("content-type", "application/x-www-form-urlencoded"))
        status, response, body = asyncio.run(
            handle(method, path, fields, urlencode(data or {}).encode())
        )
        assert anyio.to_thread.run_sync is original
        return status, dict(response), body

    return call


class Addresses(HTMLParser):
    def handle_starttag(self, tag, attrs):
        for name, value in attrs:
            if value and value.startswith("/") and name != "value":
                assert value.startswith(PREFIX + "/"), (tag, name, value)


def test_pages_and_fragments(request_app):
    assert request_app("/credentials", item())[0] == 303
    assert request_app("/credentials/1/payments", paid())[0] == 303
    assert request_app("/credentials/education", entry())[0] == 303
    pages = [
        "/review",
        "/add",
        "/review?case_id=1&move=edit",
        "/review/1/delete",
        "/summary",
        "/summary/pay",
        "/summary/weeks",
        "/summary/hospital",
        "/summary/detail",
        "/summary/print",
        "/month",
        "/month/print",
        "/month/lines",
        "/settings",
        "/settings?section=coding",
        "/settings?section=contract",
        "/settings?section=advanced",
        "/help",
        "/guide",
        "/visits",
        "/accuracy",
        "/credentials",
        "/credentials/new",
        "/credentials/1",
        "/credentials/1/edit",
        "/credentials/education",
        "/credentials/education/1/delete",
        "/credentials/payments/1/delete",
        "/credentials/ledger",
        "/credentials/reimbursements",
    ]
    for path in pages:
        status, headers, body = request_app(path)
        assert status == 200, path
        assert headers["content-security-policy"] == (
            "default-src 'self'; object-src 'none'; frame-ancestors 'self'; "
            "base-uri 'none'; form-action 'self'"
        )
        assert headers["cache-control"] == "no-store"
        page = body.decode()
        assert "Practice values" in page
        Addresses().feed(page)
        for absent in (
            "Give feedback",
            "Back to my log",
            "Check for updates",
            "Start tour",
            "/tour/",
            "/feedback",
            "Demo. Made-up cases.",
            "?section=sharing",
            "?section=medicare",
            "?section=backups",
            'href="https://example.test',
        ):
            assert absent not in page, (path, absent)
    for path in [
        "/review",
        "/summary",
        "/review/1/delete",
        "/review/readings?case_id=1&waiting=1",
    ]:
        status, headers, body = request_app(path, headers=[("hx-request", "true")])
        assert status == 200 and b"<html" not in body
        Addresses().feed(body.decode())
    for path in [
        "/static/tracker.css",
        "/static/icon-32.png",
        "/static/hospital.js",
        "/credentials/calendar.ics",
        "/credentials/payments.csv?start=2099-01-01&end=2099-01-31",
    ]:
        status, headers, body = request_app(path)
        assert status == 200 and body, path
    assert b"/help/feedback" not in request_app("/help", {"question": "help"})[2]


def test_other_redirect_headers():
    for name in ("hx-location", "hx-push-url", "hx-replace-url"):
        assert webdemo._header(name, "/review", PREFIX) == PREFIX + "/review"
        assert webdemo._header(name, "false", PREFIX) == "false"
    location = json.dumps({"path": "/summary", "target": "#summary"})
    assert json.loads(webdemo._header("hx-location", location, PREFIX)) == {
        "path": PREFIX + "/summary",
        "target": "#summary",
    }


def test_seed_and_fresh_tab(request_app, app_root, tmp_path):
    with (PROJECT_ROOT / "sample/demo_cases.csv").open(newline="") as source:
        expected = [
            row["text"] for row in csv.DictReader(source) if row["use"] == "review"
        ]
    db_path = Store(tmp_path, demo=True).db
    with connect(db_path, read_only=True) as db:
        cases = db.execute(
            "SELECT raw_text, service_date, status FROM cases ORDER BY case_id"
        )
        assert [tuple(r) for r in cases] == [
            (text, TODAY.isoformat(), "draft") for text in expected
        ]
        assert [
            tuple(r)
            for r in db.execute("SELECT DISTINCT release,work_rvu FROM fee_schedule")
        ] == [("SAMPLE", "1.00")]
    request_app("/add", {"text": "EGD | biopsy", "site_id": 1, "service_date": TODAY})
    other = webdemo.adapter(PREFIX + "2", app_root, tmp_path / "other", TODAY)
    status, _, body = asyncio.run(other("GET", "/review", [], b""))
    assert status == 200 and b"EGD | biopsy" not in body
    assert b"EGD | biopsy" in request_app("/review")[2]
    assert not list(tmp_path.rglob("usage.sqlite3"))


def test_posts_and_untouched_words(request_app):
    status, headers, _ = request_app("/")
    assert status == 303 and headers["location"] == PREFIX + "/review"
    text = """EGD | biopsy href="/review" <a action='/add'>"""
    fields = {"text": text, "site_id": 1, "service_date": TODAY}
    status, headers, _ = request_app(
        "/add",
        fields,
        [("origin", "https://example.test"), ("sec-fetch-site", "cross-site")],
    )
    assert status == 303 and headers["location"].startswith(PREFIX + "/review?case_id=")
    assert text in unescape(request_app("/review")[2].decode())
    status, headers, _ = request_app("/add", fields, [("HX-Request", "true")])
    assert status == 200 and headers["hx-redirect"].startswith(
        PREFIX + "/review?case_id="
    )
    status, headers, _ = request_app("/settings/dates", {"precision": "year"})
    assert (
        status == 303
        and headers["location"] == PREFIX + "/settings?section=coding&saved=dates#dates"
    )


def test_hidden_destinations(request_app):
    for path in (
        "/feedback",
        "/sharing/preview",
        "/sharing/status",
        "/settings?section=sharing",
        "/settings?section=backups",
        "/settings?section=medicare",
        "/settings?saved=reader",
        "/desktop/medicare/status",
        "/settings/reader",
    ):
        status, headers, _ = request_app(path)
        assert status == 303 and headers["location"] == PREFIX + "/settings", path
    for path in (
        "/desktop/demo",
        "/tour/start",
        "/help/feedback",
        "/feedback",
        "/settings/reader",
    ):
        status, headers, _ = request_app(path, {})
        assert status == 303 and headers["location"] == PREFIX + "/settings"


@pytest.mark.parametrize("demo", [False, True])
def test_local_apps_keep_controls_and_post_protection(tmp_path, demo, monkeypatch):
    monkeypatch.setattr("giwrvu.desktop.medicare.Medicare.start", lambda self: None)
    store = Store(tmp_path)
    store.prepare()
    (tmp_path / "release.json").write_text(json.dumps(RELEASE))
    desktop = Desktop(store, tmp_path, {"demo": demo}, lambda: None)
    assert not desktop.in_browser
    client = TestClient(session(desktop))
    page = client.get("/review?in_browser=true")
    assert "frame-ancestors 'none'" in page.headers["content-security-policy"]
    assert "Give feedback" in page.text
    assert ("Back to my log" in page.text) == demo
    assert 'href="/settings?section=sharing"' in client.get("/settings").text
    assert (
        client.post("/add", headers={"Origin": "https://example.test"}).status_code
        == 403
    )
