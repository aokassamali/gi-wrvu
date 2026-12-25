"""Run the tab adapter in CPython against exactly the log in the static build."""

import asyncio
import csv
import hashlib
import io
import json
import re
import shutil
import tarfile
import threading
from collections import Counter
from datetime import date, timedelta
from decimal import Decimal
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
from giwrvu.catalog import load_catalog
from giwrvu.contract import read_contract
from giwrvu.demo import examples, practice_day, practice_settings
from giwrvu.desktop.server import session
from giwrvu.desktop.storage import Store
from giwrvu.desktop.web import Desktop
from giwrvu.engine.pay import Span, shift, target_for, year_start
from giwrvu.intake import connect
from giwrvu.reports.month import month_report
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


def test_build_checks_cached_and_missing_packages(
    tmp_path, cache, app_root, monkeypatch
):
    # Each bad package reaches verification after the app archive is built.
    # Reuse the real log from the module build for these failure paths.
    monkeypatch.setattr(
        builder,
        "practice_log",
        lambda path: shutil.copyfile(app_root / "demo.sqlite3", path),
    )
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
    for page in (index, (release / "404.html").read_text()):
        assert page.count("Get GI Log for Mac") == 1
        assert re.search(
            r'<a [^>]*href="https://github.com/aokassamali/gi-wrvu/blob/main/docs/INSTALL.md"[^>]*target="_blank"[^>]*rel="noopener noreferrer"',
            page,
        )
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
            "Code-pair checks are off",
            "your own log",
            "Leave demo",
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
            "SELECT raw_text, service_date, status FROM cases WHERE status='draft' ORDER BY case_id"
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


def test_history_rejects_a_question(tmp_path, monkeypatch):
    for folder in ("catalog", "sample"):
        shutil.copytree(PROJECT_ROOT / folder, tmp_path / folder)
    source = tmp_path / "sample/demo_cases.csv"
    with source.open("a", newline="") as output:
        row = next(
            r for r in examples(PROJECT_ROOT, "review") if "exchange" in r["text"]
        )
        csv.writer(output).writerow(["history", row["context"], row["text"]])
    monkeypatch.setattr(builder, "ROOT", tmp_path)
    with pytest.raises(ValueError, match="history.*question"):
        builder.practice_log(tmp_path / "demo.sqlite3")


def contract_report(db, app_root, contract, today):
    span = Span.select("contract", contract, today)
    catalog = load_catalog(app_root / "catalog")
    return month_report(db, span.month, contract, catalog, today=today, span=span)


def test_archive_leaves_dated_examples_for_the_tab(app_root):
    with connect(app_root / "demo.sqlite3", read_only=True) as db:
        contract = read_contract(db, practice_settings(app_root))
        assert contract.call_week_wrvu == Decimal(8)
        end = practice_day("SAMPLE") + timedelta(days=6)
        report = contract_report(db, app_root, contract, end)
        assert not report.weeks and not report.hospital.covered


def test_target_covers_every_calendar_alignment(app_root):
    with connect(app_root / "demo.sqlite3", read_only=True) as db:
        contract = read_contract(db, practice_settings(app_root))
        assert contract.start_date.weekday() == 0
        work = Counter()
        for day, amount in db.execute(
            "SELECT service_date, credited_unrounded FROM cases WHERE status='confirmed'"
        ):
            work[(date.fromisoformat(day) - contract.start_date).days] += Decimal(
                amount
            )

    # The first full reporting month can start up to 30 days after the
    # contract. Every annual denominator is between 260 and 262 weekdays.
    for offset in range(31):
        for weekday in range(7):
            days = range(offset, 35 * 7 + weekday + 1)
            total = sum(work[d] for d in days) + 2 * contract.call_week_wrvu
            target = contract.yearly_target * sum(d % 7 < 5 for d in days)
            assert total > Decimal("1.02") * target / 260
            assert total < Decimal("1.08") * target / 262


@pytest.mark.parametrize(
    "today",
    [
        *(date(2026, 12, 21) + timedelta(days=i) for i in range(7)),
        date(2027, 1, 1),
        TODAY,
        date(2028, 3, 1),
        date(2027, 4, 1),
        date(2027, 4, 30),
        date(2027, 3, 14),
    ],
)
def test_shifted_history_and_pace(tmp_path, app_root, today):
    handle = webdemo.adapter(PREFIX, app_root, tmp_path, today)
    path = Store(tmp_path, demo=True).db
    with connect(path, read_only=True) as db:
        assert not db.execute("PRAGMA foreign_key_check").fetchall()
        contract = read_contract(db, practice_settings(app_root))
        first = today - timedelta(weeks=35, days=today.weekday())
        assert contract.start_date == first and contract.length_years == 2
        assert contract.rate_per_wrvu == 60 and contract.base_salary == 0
        assert {
            r[0]
            for r in db.execute("SELECT service_date FROM cases WHERE status='draft'")
        } == {today.isoformat()}
        rows = db.execute("""SELECT service_date, family, raw_text, credited_unrounded
            FROM cases WHERE status='confirmed'""").fetchall()
        assert {r["raw_text"] for r in rows} == {
            r["text"] for r in examples(PROJECT_ROOT, "history")
        }
        dates = [date.fromisoformat(r["service_date"]) for r in rows]
        assert all(first <= day <= today and day.weekday() < 5 for day in dates)
        weeks = Counter((day - first).days // 7 for day in dates)
        assert len(weeks) == 34 and len(set(weeks.values())) > 4
        assert 12 <= sum(weeks.values()) / len(weeks) <= 14
        mix = Counter(r["family"] for r in rows)
        assert 0.45 < mix["colon"] / len(rows) < 0.55
        assert 0.28 < mix["egd"] / len(rows) < 0.38
        assert set(mix) == {"colon", "egd", "eus", "ercp", "sig"}
        monday = today - timedelta(days=today.weekday())
        starts = [monday - timedelta(weeks=n) for n in (7, 3)]
        assert all(day in dates for day in starts)
        summary = contract_report(db, app_root, contract, today)
        assert summary.weeks == [day.isoformat() for day in starts]
        assert contract.call_week_wrvu == Decimal(8)
        assert summary.month.calls == Decimal("16.00")
        reports = {
            key: row.entry for key, row in summary.hospital.rows.items() if row.entry
        }
        months = [shift(today, i).isoformat()[:7] for i in (-3, -2, -1)]
        assert list(reports) == months
        for month, report in reports.items():
            amounts = [
                Decimal(row["credited_unrounded"])
                for row in rows
                if row["service_date"].startswith(month)
            ]
            calls = sum(day.isoformat().startswith(month) for day in starts)
            gap = sum(amounts) + calls * contract.call_week_wrvu - report.wrvu
            assert summary.hospital.rows[month].difference.gap == gap
            if month == months[0]:
                assert 0 < gap <= 5 and 0 < len(amounts) - report.case_count <= 5
            else:
                assert gap == 0 and report.case_count == len(amounts)
        for start in (year_start(today, contract.start_month), first):
            total = sum(
                Decimal(r["credited_unrounded"])
                for r, day in zip(rows, dates)
                if day >= start
            )
            total += 2 * contract.call_week_wrvu
            expected = target_for(
                contract.yearly_target, start, today, contract.start_month
            )
            assert Decimal("1.02") < total / expected < Decimal("1.08")
    page = asyncio.run(handle("GET", "/summary?period=contract", [], b""))[2].decode()
    assert f"<strong>{total:,.2f}</strong>" in page
    assert "2 weeks marked · 16.00 wRVUs" in page
    assert page.count('class="hospital-bar"') == 3
    weeks = asyncio.run(handle("GET", "/summary/weeks?period=contract", [], b""))[2]
    assert weeks.decode().count("Fixed value · 8.00 wRVUs per week") == 1
    assert f"Expected {expected:,.2f}" in page
    assert f"{today:%b} {today.day}, {today.year}" in page


def test_summary_filters_and_row_preference_in_the_demo_tab(request_app):
    url = "/summary?period=contract&types=sig"
    status, _, body = request_app(url, headers=[("hx-request", "true")])
    assert status == 200
    page = body.decode()
    Addresses().feed(page)
    assert 'id="case-types"' in page and f'hx-get="{PREFIX}/summary"' in page
    assert "Flex sig" in page and "types=sig" in page
    assert page.count("data-case-row=") == 10
    action = unescape(re.search(r'action="([^"]+/summary/rows\?[^"]*)"', page)[1])
    status, headers, _ = request_app(action.removeprefix(PREFIX), {"rows": "25"})
    assert status == 303 and headers["location"].startswith(PREFIX + "/summary?")
    assert "types=sig" in headers["location"]
    assert request_app("/summary?period=contract")[2].count(b"data-case-row=") == 25


def test_summary_and_pay_agree_for_each_period(request_app):
    counts = []
    for period in ("month", "quarter", "half", "year", "contract"):
        page = request_app("/summary?period=" + period)[2].decode()
        stats = page.split('class="summary-stats"')[1].split("</div>\n    </div>")[0]
        work, value, confirmed, drafts = re.findall(r"<strong>(.*?)</strong>", stats)[
            :4
        ]
        counts.append(int(confirmed.replace(",", "")))
        assert counts[-1] > 0 and int(drafts) == 10
        assert value == f"${Decimal(work.replace(',', '')) * 60:,.2f}"
        assert "Pace to target" in page
        pay = request_app("/summary/pay?period=" + period)[2].decode()
        assert "no base salary" in pay
        assert (
            pay.split("Performance pay</h2>")[1]
            .split("<strong>")[1]
            .split("</strong>")[0]
            == value
        )
    assert counts == sorted(counts)


def test_offer_dismiss_tour_reset_and_finish_at_help(
    request_app, tmp_path, monkeypatch
):
    def view(path):
        status, _, body = request_app(path)
        assert status == 200
        text = body.decode()
        for word in (
            "your own log",
            "leave demo",
            "give feedback",
            "code-pair checks are off",
        ):
            assert word not in text.lower()
        return text

    def post(path, **data):
        status, headers, body = request_app(path, data)
        if data.get("intent") == "reset":
            assert status == 200
            return body.decode()
        assert status == 303
        return view(headers["location"].removeprefix(PREFIX))

    first = view("/review")
    assert "Start tour" in first and "No thanks" in first
    assert "Start tour" not in post("/tour/dismiss")
    assert "Start tour" in view("/help")
    assert request_app("/settings/dates", {"precision": "year"})[0] == 303
    monkeypatch.setattr(
        "giwrvu.demo.seed", lambda *a, **kw: pytest.fail("rebuilt the demo")
    )
    form = post("/tour/start")
    assert "Step 1 of 8" in form and TODAY.isoformat() in form
    assert "Dates are saved to the day" in form
    text = unescape(
        re.search(r'<textarea id="text"[^>]*>(.*?)</textarea>', form, re.DOTALL)[1]
    )
    assert text in {row["text"] for row in examples(PROJECT_ROOT, "review")}
    page = post(
        "/add", text=text, site_id=1, context="egd", service_date=TODAY, action="save"
    )
    assert "Step 2 of 8" in page
    assert "Step 1 of 8" in post("/tour/reset")
    with connect(Store(tmp_path, demo=True).db, read_only=True) as db:
        assert (
            db.execute("SELECT count(*) FROM cases WHERE status='draft'").fetchone()[0]
            == 10
        )
        assert (
            db.execute(
                "SELECT count(*) FROM cases WHERE status='confirmed'"
            ).fetchone()[0]
            > 350
        )
    assert "Step 2 of 8" in post(
        "/add", text=text, site_id=1, context="egd", service_date=TODAY, action="save"
    )

    def submit(page, operation, **inputs):
        action, body = re.search(
            rf'<form [^>]*action="{PREFIX}(/review/\d+/{operation})"[^>]*>(.*?)</form>',
            page,
            re.DOTALL,
        ).groups()
        hidden = dict(re.findall(r'type="hidden" name="(\w+)" value="([^"]*)"', body))
        return post(action, **(hidden | inputs))

    page = post("/tour/next")
    assert "Step 3 of 8" in page and "EMR" in page and "Different lesions" in page
    page = submit(page, "inclusion", decision="different")
    assert "Same lesion" in page
    page = submit(page, "inclusion", decision="same")
    assert "Try editing a count" in page
    page = post("/tour/next")
    assert "Step 4 of 8" in page and text in page
    units = re.search(r'name="(units_\d+)"', page)[1]
    fields = {"text": text, "site_id": 1, "service_date": TODAY, "intent": "save"}
    page = submit(page, "edit", **fields, **{units: "2"})
    assert "The count changed" in page
    page = submit(page, "edit", **(fields | {"intent": "reset"}))
    assert "Save to start over" in page
    page = submit(page, "edit", **fields)
    assert "Step 5 of 8" in page
    page = submit(page, "confirm")
    assert "Undo" in page
    page = submit(page, "undo")
    assert "Step 6 of 8" in page and "Confirm all" in page
    page = submit(page, "confirm_clear")
    assert "Step 7 of 8" in page
    summary = view("/summary").split('id="tour"')[1].split("</aside>")[0]
    for label in ("Step 8 of 8", "All case types", "Hospital check", "Call weeks"):
        assert label in summary
    end = view("/help")
    assert "Get GI Log" in end and 'target="_blank"' in end and "Keep exploring" in end
    assert 'id="tour"' not in post("/tour/end")
    assert "Continue tour" not in view("/help")
