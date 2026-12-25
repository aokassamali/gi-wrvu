"""Entirely offline quarterly imports and licence decisions."""

import json
import re
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from io import BytesIO
from urllib.request import Request
from zipfile import BadZipFile, ZipFile

import pytest
from fastapi.testclient import TestClient

from giwrvu.catalog import load_catalog
from giwrvu.contract import read_contract
from giwrvu.desktop.medicare import Medicare
from giwrvu.desktop.reference import load_local
from giwrvu.desktop.storage import Store
from giwrvu.desktop.web import Desktop
from giwrvu.engine.check import Line, check
from giwrvu.intake import connect, intake
from giwrvu.refdata import cms
from giwrvu.review import Review, ReviewError
from giwrvu.settings import PROJECT_ROOT, load_settings
from giwrvu.web.app import create_app

HOST = "https://www.cms.gov"
DAY = date(2027, 3, 2)
PAIR = "quarter,col1,col2,modifier_indicator,effective,deleted\n"
LIMIT = "quarter,code,max_units\n"
TERMS = "<main><h1>License for Use of Current Procedural Terminology</h1><p>Test terms &amp; conditions</p><script>evil()</script><style>hidden</style></main>"


def archive(member, body):
    data = BytesIO()
    with ZipFile(data, "w") as z:
        z.writestr(member, body)
    return data.getvalue()


def fee(amount):
    body = bytearray(b" " * 193)
    body[:5], body[57], body[59:65] = b"Z0001", ord("A"), amount.rjust(6).encode()
    return body


def bundle(q, amount="1.00", version="v900r1"):
    quarter = f"2027Q{q}"
    marker = "2027q1" if q == 1 else "q2-2027"
    letter = "AB"[q - 1]
    prefix = f"medicare-ncci-{marker}-practitioner-"
    return {
        f"rvu27{letter.lower()}-new.zip": archive(f"PPRRVU27{letter}.TXT", fee(amount)),
        **{
            f"{prefix}ptp-edits-ccipra-{version}-f{i}.zip": archive(
                f"CCIPRA-{version}-F{i}.txt",
                PAIR + f"{quarter},Z000{i},Z0010,{q - 1},20270101,\n",
            )
            for i in range(1, 5)
        },
        f"{prefix}services-mue-table.zip": archive(
            "mue.csv", LIMIT + f"{quarter},Z0001,{q}\n"
        ),
    }


def listing(files):
    pages = {cms.LICENCE: TERMS, cms.LISTING: "", cms.PTP_PAGE: "", cms.MUE_PAGE: ""}
    for name in files:
        url = "/files/zip/" + name
        if name.startswith("rvu"):
            key = name[:6]
            pages[cms.LISTING] += f'<a href="/fees/{key}">{key}</a>'
            pages[HOST + "/fees/" + key] = f'<a href="{url}">{key} updated</a>'
        elif "ptp" in name:
            pages[cms.PTP_PAGE] += (
                f'<a href="/license/ama?file={url}">Practitioner PTP Edits</a>'
            )
        else:
            pages[cms.MUE_PAGE] += (
                f'<a href="{url}">Practitioner Services MUE Table</a>'
            )
    pages[cms.PTP_PAGE] += (
        pages[cms.PTP_PAGE]
        .replace("practitioner", "hospital")
        .replace("Practitioner", "Hospital")
    )
    pages[cms.MUE_PAGE] += pages[cms.MUE_PAGE].replace(
        "table.zip", "quarterly-additions.zip"
    )
    return pages


class Site:
    def __init__(self):
        self.files = bundle(1) | bundle(2, "2.00")
        self.pages = listing(self.files)
        self.calls = []
        self.stamp = "Monday"
        self.oversize = False

    def open(self, request, timeout):
        assert 0 < timeout <= 60
        url = request if isinstance(request, str) else request.full_url
        method = "GET" if isinstance(request, str) else request.get_method()
        self.calls.append((method, url))
        assert url.startswith(HOST + "/")
        if url.endswith(".zip"):
            body = self.files[url.rsplit("/", 1)[1]]
        else:
            body = self.pages[url].encode()
        response = BytesIO(body if method == "GET" else b"")
        response.headers = {
            "Content-Length": str(
                10**10 if self.oversize and url.endswith(".zip") else len(body)
            ),
            "Last-Modified": self.stamp,
            "Content-Type": "application/zip" if url.endswith(".zip") else "text/html",
        }
        response.status = 200
        response.url = url
        return response

    def pairs(self):
        return [url for _, url in self.calls if "ccipra" in url]


@pytest.fixture
def site(monkeypatch):
    site = Site()
    monkeypatch.setattr(cms.OPENER, "open", site.open)
    monkeypatch.setattr("giwrvu.desktop.medicare.today", lambda: DAY)
    return site


@pytest.fixture
def store(tmp_path):
    store = Store(tmp_path)
    store.prepare()
    (tmp_path / "release.json").write_text(
        json.dumps({"version": "v0.0.0", "commit": "0" * 40})
    )
    return store


def review(store):
    return Review(
        store.db,
        load_catalog(PROJECT_ROOT / "sample/catalog"),
        load_settings(example=True),
    )


def installed(store, **options):
    return Desktop(store, store.home, options, lambda: None)


def dump(store):
    with connect(store.db) as db:
        return {
            table: [tuple(row) for row in db.execute(f"SELECT * FROM {table}")]
            for table in (
                "fee_schedule",
                "ptp_edits",
                "unit_limits",
                "cases",
                "case_lines",
            )
        }


def manual(store, files):
    for name, data in files.items():
        (store.home / "refdata" / name).write_bytes(data)
    load_local(store, review(store))


def test_synthetic_quarters_date_selection_and_manual_names(store):
    manual(store, bundle(1))
    manual(store, bundle(2, "2.00"))
    with connect(store.db) as db:
        assert (
            read_contract(db, review(store).settings).fee_schedule_release == "RVU27A"
        )
        for month, reason in ((3, "never_together"), (4, "allowed_with_modifier")):
            result = check(
                [Line("Z0001"), Line("Z0010")], date(2027, month, 1), database=store.db
            )
            assert result[0].reason == reason
    assert len(dump(store)["fee_schedule"]) == 2


@pytest.mark.parametrize(
    "problem",
    [
        "missing",
        "version",
        "quarter",
        "truncated",
        "expanded",
        "path",
        "rows",
        "columns",
        "release",
        "duplicate",
        "wrong_member",
        "backup",
        "refresh",
    ],
)
def test_bad_batch_leaves_every_table_intact(store, problem, monkeypatch):
    manual(store, bundle(1))
    original = dump(store)
    files = bundle(2)
    fees, part, *_, units = files
    if problem == "missing":
        del files[part]
    elif problem == "version":
        files[part.replace("v900", "v901")] = files.pop(part)
    elif problem == "quarter":
        files[units] = archive("mue.csv", LIMIT + "2027Q1,Z0001,5\n")
    elif problem == "truncated":
        files[units] = files[units][:-5]
    elif problem == "expanded":
        monkeypatch.setattr(cms, "MAX_EXPANDED", 120)
    elif problem == "path":
        files[fees] = archive("../PPRRVU27B.txt", fee("3.00"))
    elif problem == "rows":
        files[units] = archive(
            "mue.csv", LIMIT + "".join(f"2027Q2,Z000{i},1\n" for i in range(9))
        )
    elif problem == "columns":
        files[units] = archive("mue.csv", "unknown,code,value\n2027Q2,Z0001,1\n")
    elif problem == "release":
        files[fees] = archive("PPRRVU27A.txt", fee("3.00"))
    elif problem == "duplicate":
        files[fees.replace("new", "other")] = files[fees]
    elif problem == "wrong_member":
        files[part] = archive("hospital.txt", PAIR + "2027Q2,Z0001,Z0010,0,20270101,\n")
    elif problem == "backup":
        monkeypatch.setattr(
            store, "backup", lambda *_, **__: (_ for _ in ()).throw(OSError())
        )
    elif problem == "refresh":
        monkeypatch.setattr(
            Review, "refresh_references", lambda *_: (_ for _ in ()).throw(ValueError())
        )
    with pytest.raises((OSError, ValueError, BadZipFile)):
        manual(store, files)
    assert dump(store) == original


def test_discovery_rejects_ambiguous_sets_and_unsafe_redirects(site):
    assert ("User-agent", "GI-Log") in cms.OPENER.addheaders
    for quarter in ("2027Q1", "2027Q2"):
        files = cms.discover(quarter)
        assert len(files) == 6
        assert all("hospital" not in f.url and "additions" not in f.url for f in files)
    pages = site.pages.copy()
    for key, bad in [
        (cms.PTP_PAGE, pages[cms.PTP_PAGE].replace("f1.zip", "f2.zip")),
        (cms.PTP_PAGE, pages[cms.PTP_PAGE].replace("v900r1-f1", "v800r1-f1")),
        (cms.PTP_PAGE, pages[cms.PTP_PAGE].replace("q2-2027", "q3-2027")),
        (cms.MUE_PAGE, pages[cms.MUE_PAGE].replace("q2-2027", "q3-2027")),
        (
            cms.MUE_PAGE,
            pages[cms.MUE_PAGE] + pages[cms.MUE_PAGE].replace("q2-2027", "2027q2"),
        ),
    ]:
        site.pages = pages | {key: bad}
        with pytest.raises(ValueError):
            cms.discover("2027Q2")
    for url in ("http://cms.gov/file.zip", "https://cms.gov.example.org/file.zip"):
        with pytest.raises(ValueError):
            cms.CmsRedirects().redirect_request(Request(HOST), None, 302, "", {}, url)
    assert not site.pairs()


def test_licence_text_decision_daily_check_and_hash_gate(site, store):
    state = installed(store)
    with TestClient(create_app(store.db, desktop=state)) as web:
        job = state.medicare
        job.wait()
        assert not site.pairs()
        page = web.get("/settings?section=medicare").text
        assert "Test terms &amp; conditions" in page and "evil()" not in page
        assert "Test terms" in web.post("/desktop/setup", data={"step": "5"}).text
        digest = re.search('name="digest" value="([0-9a-f]+)"', page)[1]
        url = "/desktop/medicare/licence"
        assert web.post(url, data={"digest": digest}).status_code == 400
        assert (
            web.post(url, data={"digest": "old", "choice": "accept"}).status_code == 400
        )
        assert web.post(url, data={"digest": digest, "choice": "decline"}).is_success
        assert "Load local Medicare files" in web.get("/settings?section=medicare").text
        job.check(date(2027, 3, 3))
        assert not site.pairs()
        site.pages[cms.LICENCE] = (
            "<nav>new menu</nav>"
            + TERMS.replace("Test terms", "Test  \nterms")
            + "<footer>new footer</footer>"
        )
        assert web.post(url, data={"digest": digest, "choice": "accept"}).is_success
        job.wait()
        assert len(dump(store)["ptp_edits"]) == 8
        assert "Medicare files updated for April to June 2027" in web.get("/add").text
        assert not list(store.home.glob("**/rvu*.zip"))
        site.calls.clear()
        Medicare(state, review(store)).check(date(2027, 3, 3))
        assert not site.calls
        site.pages[cms.LICENCE] = TERMS.replace("conditions", "revised conditions")
        job.check(date(2027, 3, 4))
        assert not site.pairs()
        assert "revised conditions" in web.get("/settings?section=medicare").text


def test_daily_check_waits_for_update_on_first_open(site, store):
    pending = store.home / "pending.json"
    pending.write_text("{}")
    state = installed(store)
    with TestClient(create_app(store.db, desktop=state)) as web:
        job = state.medicare
        assert "Checking Medicare files" not in web.get("/review").text
        assert not site.calls
        assert not job.lock.locked()
        assert job.thread is not None and job.thread.is_alive()

        pending.replace(store.home / "rollback.json")
        job.thread.join(timeout=1)
        assert not job.thread.is_alive()
        assert site.calls.count(("GET", cms.LICENCE)) == 1
        assert "Review the Medicare licence" in web.get("/review").text


def test_closing_app_stops_wait_for_update(site, store):
    (store.home / "pending.json").write_text("{}")
    state = installed(store)
    with TestClient(create_app(store.db, desktop=state)):
        thread = state.medicare.thread
        assert thread is not None and thread.is_alive()
    thread.join(timeout=1)
    assert not thread.is_alive()
    assert not site.calls


@pytest.mark.parametrize(
    "options", [{"demo": True}, {"preview": True}, {"available": ["v1.0.0", "pending"]}]
)
def test_no_checks_in_demo_preview_or_update(site, store, options):
    state = installed(store, **options)
    with TestClient(create_app(store.db, desktop=state)) as web:
        web.get("/add")
        assert not site.calls

    (store.home / "pending.json").write_text("{}")
    job = Medicare(state, review(store))
    job.start()
    assert job.thread is None
    assert not site.calls


def accept(job):
    job.check(DAY)
    job.decide("accept", job.state["digest"])
    job.wait()


def test_oversize_and_failure_wait_for_tomorrow_and_keep_tables(site, store):
    job = Medicare(installed(store), review(store))
    accept(job)
    before = dump(store)
    site.calls.clear()
    site.stamp = "Tuesday"
    site.oversize = True
    job.check(date(2027, 3, 3))
    assert job.state["failed"] and dump(store) == before
    count = len(site.calls)
    job.check(date(2027, 3, 3))
    assert len(site.calls) == count
    site.oversize = False
    job.check(date(2027, 3, 4))
    assert not job.state["failed"] and dump(store) == before
    assert len(store.backups()) == 2


def test_revision_rechecks_pending_and_offers_choice_for_confirmed(site, store):
    reviewer = review(store)
    state = installed(store)
    job = Medicare(state, reviewer)
    accept(job)
    with connect(store.db) as db:
        settings = read_contract(db, reviewer.settings)

    ids = intake(
        "Colonoscopy\n" * 4,
        1,
        DAY,
        database=store.db,
        catalog=reviewer.catalog,
        settings=replace(
            reviewer.settings, fee_schedule_release=settings.fee_schedule_release
        ),
    ).case_ids
    for key in ids[:2]:
        reviewer.change(key, "screening", screening="none")
        reviewer.change(key, "confirm")
    reviewer.change(ids[2], "later", reason="Check later")
    token = reviewer.last_step.token
    before = dump(store)
    site.stamp = "Wednesday"
    site.files.update(bundle(1, "3.00"))
    job.check(date(2027, 3, 3))
    refreshed = dump(store)
    with pytest.raises(ReviewError, match="changed"):
        reviewer.undo(token)
    assert dump(store) == refreshed
    assert refreshed["cases"][:2] == before["cases"][:2]
    with connect(store.db) as db:
        assert [
            r[0]
            for r in db.execute(
                "SELECT wrvu_full FROM case_lines WHERE NOT dropped ORDER BY case_id"
            )
        ] == ["1.00", "1.00", "3.00", "3.00"]
    with TestClient(create_app(store.db, desktop=installed(store))) as web:
        page = web.get("/settings?section=medicare").text
        assert "2 confirmed cases" in page and "+4.00" in page
        assert web.post(
            "/desktop/medicare/revisions",
            data={"cases": str(ids[0]), "action": "apply"},
        ).is_success
        with connect(store.db) as db:
            assert [
                r[0]
                for r in db.execute(
                    "SELECT wrvu_full FROM case_lines WHERE NOT dropped ORDER BY case_id"
                )
            ] == ["3.00", "1.00", "3.00", "3.00"]


def test_manual_picker_and_deadlines_without_permission(site, store, monkeypatch):
    state = installed(store)
    job = Medicare(state, review(store))
    job.check(date(2027, 3, 1))
    assert HOST + "/fees/rvu27b" not in [url for _, url in site.calls]
    job.check(DAY)
    assert "2027Q2" in job.state["links"] and "2027Q2" not in job.state["missing"]
    job.check(date(2027, 3, 25))
    assert "2027Q2" in job.state["missing"]
    monkeypatch.setenv("GI_LOG_FIXTURES", "offline")
    with TestClient(create_app(store.db, desktop=state)) as web:
        page = web.post("/desktop/medicare/downloads")
        assert (
            "/license/ama?file=/files/zip/" in page.text and 'type="file"' in page.text
        )
        files = [
            ("files", (name, content, "application/zip"))
            for name, content in bundle(1).items()
        ]
        result = web.post("/desktop/reference", files=files)
        assert "Medicare files updated for January to March 2027" in result.text
        assert not site.pairs()
        later = web.get("/add").text
        assert "Medicare tables loaded" not in later
        assert "Medicare files updated for" not in later
        assert len(dump(store)["ptp_edits"]) == 4
        assert not list((store.home / "refdata").iterdir())
        assert "Medicare files are missing for 2027Q2" in result.text


def test_help_opens_medicare_and_manual_import_without_a_warning(
    site, store, monkeypatch
):
    monkeypatch.setenv("GI_LOG_FIXTURES", "offline")
    state = installed(store)
    with TestClient(create_app(store.db, desktop=state)) as web:
        job = state.medicare
        accept(job)
        help_page = (
            web.get("/help").text.split('id="medicare-files"')[1].split("</details>")[0]
        )
        assert 'href="/settings?section=medicare#medicare-files"' in help_page
        settings = web.get("/settings?section=medicare#medicare-files").text
        assert "Medicare files are missing" not in settings
        section = settings.split('id="medicare-files"')[1]
        assert "Review licence and change choice" in section
        result = web.post(
            "/desktop/medicare/licence",
            data={
                "choice": "decline",
                "digest": job.state["digest"],
            },
        )
        section = result.text.split('id="medicare-files"')[1]
        assert "Declined" in section
        assert "Open CMS links and import from Downloads" in section
        assert 'action="/desktop/medicare/downloads"' in section
        picker = web.post("/desktop/medicare/downloads")
        assert "Choose ZIPs in Downloads" in picker.text
        assert "Import selected files" in picker.text
        result = web.post(
            "/desktop/reference",
            files=[
                ("files", (name, data, "application/zip"))
                for name, data in bundle(1, amount="3.00").items()
            ],
        )
        assert result.url.path == "/settings"
        assert (
            "Medicare files updated for January to March 2027"
            in result.text.split('id="medicare-files"')[1]
        )


def test_same_hash_renamed_fee_and_revised_unit_check(site, store):
    job = Medicare(installed(store), review(store))
    accept(job)
    old = next(iter(site.files))
    name = old.replace("-new", "-corrected")
    site.files[name] = site.files.pop(old)
    site.pages = listing(site.files)
    site.calls.clear()
    job.check(date(2027, 3, 3))
    assert [
        url for method, url in site.calls if method == "GET" and url.endswith(".zip")
    ] == [HOST + "/files/zip/" + name]
    assert len(store.backups()) == 2
    reviewer = job.reviewer
    key = intake(
        "Colonoscopy",
        1,
        DAY,
        database=store.db,
        catalog=reviewer.catalog,
        settings=replace(reviewer.settings, fee_schedule_release="RVU27A"),
    ).case_ids[0]
    reviewer.change(key, "screening", screening="none")
    reviewer.change(key, "confirm")
    mue = next(k for k in site.files if "2027q1" in k and "mue" in k)
    site.files[mue] = archive("mue.csv", LIMIT + "2027Q1,Z0001,0\n\n")
    job.check(date(2027, 3, 4))
    with connect(store.db) as db:
        assert db.execute("SELECT status FROM cases").fetchone()[0] == "confirmed"
        assert (
            db.execute("SELECT checks_changed FROM medicare_changes").fetchone()[0] == 1
        )
    with TestClient(create_app(store.db, desktop=installed(store))) as web:
        page = web.get("/settings?section=medicare").text
        assert "Needs another review" in page
        assert web.post(
            "/desktop/medicare/revisions", data={"action": "all"}
        ).is_success
        with connect(store.db) as db:
            assert db.execute("SELECT status FROM cases").fetchone()[0] == "draft"


def test_off_site_redirect_and_denied_pairs_preserve_snapshot(site, store, monkeypatch):
    job = Medicare(installed(store), review(store))
    accept(job)
    before = dump(store)
    site.stamp = "Tuesday"

    def failure(request, timeout):
        response = site.open(request, timeout)
        if "ccipra" in response.url:
            if site.stamp == "Tuesday":
                response.url = "https://cms.gov.other.invalid/archive.zip"
            else:
                response.status = 403
        return response

    monkeypatch.setattr(cms.OPENER, "open", failure)
    for day, stamp in [(3, "Tuesday"), (4, "Wednesday")]:
        site.stamp = stamp
        job.check(date(2027, 3, day))
        assert job.state["failed"] and dump(store) == before
    assert len(store.backups()) == 2
    assert not any("/license/ama?" in url for _, url in site.calls)


def test_declining_is_local_and_whitespace_changes_do_not_revoke_permission(
    site, store
):
    job = Medicare(installed(store), review(store))
    accept(job)
    site.calls.clear()
    site.pages[cms.LICENCE] = (
        TERMS.replace("<main>", '<div role="main"><div>Menu</div>')
        .replace("</main>", "</div>")
        .replace("Test terms", "Test \nterms")
    )
    job.check(date(2027, 3, 3))
    assert job.state["decision"] == "accept" and site.pairs()
    job.decide("decline", job.state["digest"])
    site.calls.clear()
    next_open = Medicare(installed(store), review(store))
    next_open.check(date(2027, 3, 4))
    assert not site.pairs() and next_open.state["decision"] == "decline"


def test_no_work_before_thirty_days_and_no_update_during_restore(site, store):
    job = Medicare(installed(store), review(store))
    job.desktop.quitting = True
    job.check()
    assert not site.calls
    job.desktop.quitting = False
    (store.home / "pending.json").write_text("{}")
    job.check()
    assert not site.calls


def test_backup_restore_and_move_do_not_transfer_licence(site, store):
    job = Medicare(installed(store), review(store))
    accept(job)
    copy = store.backup("move")
    destination = Store(store.home / "copy")
    destination.prepare()
    destination.restore(copy, move=True)
    assert not (destination.home / "medicare.json").exists()
    site.calls.clear()
    (destination.home / "release.json").write_text(
        (store.home / "release.json").read_text()
    )
    new = Medicare(installed(destination), review(destination))
    new.check()
    assert not site.pairs() and not new.state["decision"]


def test_busy_check_never_blocks_open_or_overlaps_restore(site, store, monkeypatch):
    from threading import Event

    begun = Event()
    finish = Event()

    def paused():
        begun.set()
        finish.wait(10)
        raise OSError

    monkeypatch.setattr(cms, "licence", paused)
    backup = store.backup()
    state = installed(store)
    with TestClient(create_app(store.db, desktop=state)) as web:
        try:
            assert begun.wait(3)
            assert web.get("/add").is_success
            for operation in ("restore", "rollback", "import"):
                response = web.post(f"/desktop/{operation}", data={"file": backup.name})
                assert response.status_code == 409
                assert response.text == (
                    "Medicare files are being checked. Try again when the check finishes."
                )
            assert not state.quitting
        finally:
            finish.set()
            state.medicare.wait()


def test_update_waits_for_medicare_then_reopens(site, store):
    state = installed(store, supports_running_updates=True)
    state.deferred_offer = ("v1.0.0", "New buttons")
    request = store.home / "request.json"
    with TestClient(create_app(store.db, desktop=state)) as web:
        state.medicare.wait()
        with state.medicare.lock:
            blocked = web.post(
                "/desktop/update", headers={"Sec-Fetch-Site": "cross-site"}
            )
            assert blocked.status_code == 403
            for _ in range(2):
                page = web.post("/desktop/update")
                assert page.status_code == 200
                assert "Finishing the Medicare check" in page.text
                assert '<progress aria-label="' in page.text
                assert page.text.count("<form ") == 1
                assert 'method="post" action="/desktop/later"' in page.text
                assert "Later</button>" in page.text
                assert 'formaction="/desktop/update"' in page.text
                assert "Update now</button>" in page.text
                assert 'id="update-offer"' not in page.text
                assert not state.quitting and not request.exists()
                assert state.update_offer == ("v1.0.0", "New buttons")
        page = web.post("/desktop/update")
        assert "GI Log is reopening" in page.text
        assert state.quitting
        assert json.loads(request.read_text()) == {
            "operation": "update",
            "recheck": True,
        }


def test_later_during_medicare_wait_closes_offer_for_today(site, store):
    state = installed(store, supports_running_updates=True)
    state.deferred_offer = ("v1.0.0", "New buttons")
    state.updated = True
    with TestClient(create_app(store.db, desktop=state)) as web:
        state.medicare.wait()
        with state.medicare.lock:
            page = web.post("/desktop/update")
            assert "Finishing the Medicare check" in page.text
            assert "GI Log is up to date" not in page.text
            later = web.post("/desktop/later")
            assert later.url.path == "/setup"
            assert "GI Log is up to date" in later.text
            assert state.deferred_on == datetime.now(UTC).astimezone().date()
            assert state.update_offer is None
            stale = web.post("/desktop/update")
            assert stale.status_code == 409 and "offer has closed" in stale.text
            assert not state.quitting and not (store.home / "request.json").exists()


def test_installed_preview_reversal_and_real_service_month_checks(site, store):
    reviewer = review(store)
    limits = next(key for key in site.files if "2027q1" in key and "mue" in key)
    site.files[limits] = archive("mue.csv", LIMIT + "2027Q1,Z0001,0\n")
    accept(Medicare(installed(store), reviewer))
    for month in (3, 4):
        key = intake(
            "Colonoscopy",
            1,
            date(2027, month, 1),
            database=store.db,
            catalog=reviewer.catalog,
            settings=replace(reviewer.settings, fee_schedule_release="RVU27A"),
        ).case_ids[0]
        with connect(store.db) as db:
            reasons = db.execute(
                "SELECT reasons FROM case_lines WHERE case_id=? AND NOT dropped", (key,)
            ).fetchone()[0]
            assert ("needs:unit_limit_exceeded" in reasons) == (month == 3)
        if month == 4:
            reviewer.change(key, "screening", screening="none")
            reviewer.change(key, "confirm")
    before = dump(store)
    count = len(store.backups())
    with TestClient(create_app(store.db, desktop=installed(store))) as web:
        path = "/settings/recalculate"
        task = web.get("/help").text.split('id="past-months"')[1].split("</details>")[0]
        assert f'href="{path}"' in task
        assert (
            f'href="{path}">Recalculate past months'
            in web.get("/settings?section=contract").text
        )
        choose = web.get(path)
        for label in ("Fee schedule release", "Months", "2027-04", "Preview totals"):
            assert label in choose.text
        fields = {"months": "2027-04", "target": "RVU27B"}
        page = web.post(path, data=fields)
        for label in (
            "Old total",
            "New total",
            "Difference",
            "+1.00",
            "Confirm recalculation",
        ):
            assert label in page.text
        assert dump(store) == before and len(store.backups()) == count
        token = re.search('name="confirm" value="([^"]+)"', page.text)[1]
        saved = web.post(path, data=dict(fields, confirm=token))
        assert saved.url.path == "/settings"
        assert "Past months recalculated. A backup was saved first." in saved.text
        assert len(store.backups()) == count + 1 and dump(store) != before
    store.restore(store.backups()[0])
    assert dump(store) == before


def test_historical_practitioner_only_quarter_and_renamed_listed_fee(
    site, store, monkeypatch
):
    monkeypatch.setattr("giwrvu.desktop.medicare.today", lambda: date(2027, 4, 3))
    manual(store, bundle(2))
    manual(store, {key: value for key, value in bundle(1).items() if "rvu" not in key})
    name = "rvu27a-new.zip"
    site.files["renamed.zip"] = site.files.pop(name)
    site.pages[HOST + "/fees/rvu27a"] = site.pages[HOST + "/fees/rvu27a"].replace(
        name, "renamed.zip"
    )
    job = Medicare(installed(store), review(store))
    job.check(date(2027, 4, 3))
    assert "2027Q1" in job.state["links"]
    job.decide("accept", job.state["digest"])
    job.wait()
    assert not job.state["failed"]
    with connect(store.db) as db:
        assert read_contract(db, job.reviewer.settings).fee_schedule_release == "RVU27B"
        assert db.execute("SELECT count(*) FROM fee_schedule").fetchone()[0] == 2


def test_page_and_save_between_batches_only_see_complete_tables(store, monkeypatch):
    from giwrvu.desktop import reference

    manual(store, bundle(1))
    revised = bundle(1, "3.00")
    for name in revised:
        if "mue" in name:
            revised[name] = archive("mue.csv", LIMIT + "2027Q1,Z0001,2\n")
        if "ptp" in name:
            part = name[-5]
            revised[name] = archive(
                f"ptp-{part}.txt", PAIR + f"2027Q1,Z000{part},Z0010,1,20270101,\n"
            )

    observations = []
    monkeypatch.setenv("GI_LOG_FIXTURES", "offline")
    monkeypatch.setattr(reference, "BATCH", 2)
    with TestClient(create_app(store.db, desktop=installed(store))) as web:

        def probe():
            assert web.get("/add").is_success
            with connect(store.db) as db:
                assert db.execute("PRAGMA secure_delete").fetchone()[0] == 1
                db.execute("PRAGMA busy_timeout=0")
                db.execute("BEGIN IMMEDIATE")
                observations.append(
                    tuple(
                        db.execute("""SELECT
                    (SELECT work_rvu FROM fee_schedule),
                    (SELECT sum(modifier_indicator) FROM ptp_edits),
                    (SELECT max_units FROM unit_limits)""").fetchone()
                    )
                )
                db.execute(
                    "INSERT OR REPLACE INTO app_settings VALUES ('test','saved')"
                )

        def watch(original):
            def wrapped(*args, **kwargs):
                result = original(*args, **kwargs)
                probe()
                return result

            return wrapped

        for name in (
            "snapshot",
            "_counts",
            "_copy_batch",
            "_insert_pairs",
            "_prepare_cases",
            "_publish",
            "_cleanup",
        ):
            monkeypatch.setattr(reference, name, watch(getattr(reference, name)))
        monkeypatch.setattr(store, "backup", watch(store.backup))
        with connect(store.db, read_only=True) as reader:
            reader.execute("BEGIN")
            assert (
                reader.execute("SELECT work_rvu FROM fee_schedule").fetchone()[0]
                == "1.00"
            )
            manual(store, revised)
            assert (
                reader.execute("SELECT max_units FROM unit_limits").fetchone()[0] == 1
            )
    assert len(observations) >= 9
    assert observations[:-2] == [("1.00", 0, 1)] * (len(observations) - 2)
    assert observations[-2:] == [("3.00", 4, 2)] * 2


def test_late_edits_confirmation_and_new_case_match_backup_and_recheck(
    store, monkeypatch
):
    from giwrvu.desktop import reference

    manual(store, bundle(1))
    reviewer = review(store)

    def add():
        return intake(
            "Colonoscopy",
            1,
            DAY,
            database=store.db,
            catalog=reviewer.catalog,
            settings=replace(reviewer.settings, fee_schedule_release="RVU27A"),
        ).case_ids[0]

    first, second = add(), add()
    original = reference._prepare_cases
    snapshots = []

    def prepare(*args, **kwargs):
        result = original(*args, **kwargs)
        if not snapshots:
            reviewer.change(first, "screening", screening="none")
            reviewer.change(first, "confirm")
            reviewer.change(second, "later", reason="Check later")
            reviewer.note(second, "Keep this edit")
            add()
            snapshots.append(dump(store))
        return result

    monkeypatch.setattr(reference, "_prepare_cases", prepare)
    manual(store, bundle(1, "3.00"))
    with connect(store.db) as db:
        assert [
            tuple(r)
            for r in db.execute("""
            SELECT status,note,wrvu_full FROM cases JOIN case_lines USING(case_id)
            WHERE NOT dropped ORDER BY case_id
        """)
        ] == [
            ("confirmed", "", "1.00"),
            ("review_later", "Keep this edit", "3.00"),
            ("draft", "", "3.00"),
        ]
        assert [r[0] for r in db.execute("SELECT case_id FROM medicare_changes")] == [
            first
        ]
    assert len(store.backups()) == 2
    store.restore(store.backups()[0])
    assert dump(store) == snapshots[0]


def test_interrupted_swap_rolls_back_and_restart_removes_only_unused_tables(
    store, monkeypatch
):
    from giwrvu.desktop import reference

    manual(store, bundle(1))
    before = dump(store)

    def fail(*args):
        raise RuntimeError("interrupted during switch")

    with monkeypatch.context() as patch:
        patch.setattr(reference, "_apply_cases", fail)
        with pytest.raises(RuntimeError):
            manual(store, bundle(1, "3.00"))
    assert dump(store) == before
    with connect(store.db) as db:
        # A process exit can leave either unfinished or retired Medicare tables.
        db.execute(
            "CREATE TABLE IF NOT EXISTS medicare_new_ptp_edits AS SELECT * FROM ptp_edits"
        )
        db.execute(
            "CREATE TABLE medicare_old_fee_schedule AS SELECT * FROM fee_schedule"
        )
    abandoned = store.home / "medicare-work-abandoned"
    abandoned.mkdir(exist_ok=True)
    (abandoned / "tables.sqlite3").touch()
    store.prepare()
    with connect(store.db) as db:
        assert not db.execute("""SELECT 1 FROM sqlite_schema
            WHERE name GLOB 'medicare_new_*' OR name GLOB 'medicare_old_*'""").fetchone()
    assert not abandoned.exists() and dump(store) == before
    manual(store, bundle(1, "3.00"))
    store.prepare()
    assert dump(store)["fee_schedule"][0][4] == "3.00"


def test_quit_just_before_commit_keeps_live_tables(store, monkeypatch):
    from giwrvu.desktop import reference

    manual(store, bundle(1))
    before = dump(store)
    state = installed(store)
    job = Medicare(state, review(store))
    apply = reference._apply_cases

    def quit_now(db):
        apply(db)
        state.quitting = True

    monkeypatch.setattr(reference, "_apply_cases", quit_now)
    for name, data in bundle(1, "3.00").items():
        (store.home / "refdata" / name).write_bytes(data)
    with pytest.raises(InterruptedError):
        job.manual()
    assert dump(store) == before


def test_save_can_win_between_final_comparison_and_switch(store, monkeypatch):
    from giwrvu.desktop import reference

    manual(store, bundle(1))
    original = reference._log_state
    saved = False

    def compare(db):
        nonlocal saved
        result = original(db)
        if not saved and any(
            row[1] == "prepared" for row in db.execute("PRAGMA database_list")
        ):
            with connect(store.db) as writer:
                writer.execute("PRAGMA busy_timeout=0")
                writer.execute("UPDATE sites SET name='Late save' WHERE site_id=1")
            saved = True
        return result

    monkeypatch.setattr(reference, "_log_state", compare)
    manual(store, bundle(1, "3.00"))
    assert saved
    store.restore(store.backups()[0])
    with connect(store.db) as db:
        assert db.execute("SELECT name FROM sites").fetchone()[0] == "Late save"
        assert db.execute("SELECT work_rvu FROM fee_schedule").fetchone()[0] == "1.00"


def test_first_install_finishes_as_case_is_submitted(store, monkeypatch):
    from giwrvu.web import app

    def submit(*args, **kwargs):
        manual(store, bundle(1))
        return intake(*args, **kwargs)

    monkeypatch.setenv("GI_LOG_FIXTURES", "offline")
    monkeypatch.setattr(app, "intake", submit)
    with TestClient(create_app(store.db, desktop=installed(store))) as web:
        result = web.post(
            "/add",
            data={
                "text": "Colonoscopy",
                "site_id": "1",
                "service_date": DAY.isoformat(),
            },
            follow_redirects=False,
        )
        assert result.status_code == 303
    with connect(store.db) as db:
        assert db.execute("SELECT release FROM cases").fetchone()[0] == "RVU27A"


def test_update_notice_is_only_for_next_page_and_remains_in_settings(
    site, store, monkeypatch
):
    monkeypatch.setenv("GI_LOG_FIXTURES", "offline")
    state = installed(store)
    notice = "Medicare files updated for April to June 2027"
    with TestClient(create_app(store.db, desktop=state)) as web:
        job = state.medicare
        accept(job)
        for url, headers in (
            ("/desktop/medicare/status", {}),
            ("/add", {"x-gi-probe": "1"}),
            ("/add", {"HX-Request": "true"}),
        ):
            assert notice not in web.get(url, headers=headers).text
        assert web.get("/add").text.count(notice) == 1
        job._save(missing=["2026Q4"])
        for url in ("/review", "/month", "/add"):
            page = web.get(url).text
            assert notice not in page
            assert "Choose release" in page and "missing for 2026Q4" in page
        settings = web.get("/settings?section=medicare").text
        assert settings.count(notice) == 1
        assert notice in settings.split('id="medicare-files"')[1]
        job.check(date(2027, 3, 3))
        assert notice not in web.get("/add").text
        assert notice in web.get("/settings?section=medicare").text
    with TestClient(create_app(store.db, desktop=installed(store))) as web:
        assert notice not in web.get("/add").text
        assert notice in web.get("/settings?section=medicare").text


def test_manual_update_notice_rearms_for_same_period_and_survives_restart(
    store, monkeypatch
):
    monkeypatch.setenv("GI_LOG_FIXTURES", "offline")
    notice = "Medicare files updated for January to March 2027"
    for name, data in bundle(1).items():
        (store.home / "refdata" / name).write_bytes(data)
    state = installed(store)
    with TestClient(create_app(store.db, desktop=state)) as web:
        state.medicare.manual()
        assert notice in web.get("/settings?section=medicare").text
        assert notice not in web.get("/add").text
        state.medicare.manual()
    state = installed(store)
    with TestClient(create_app(store.db, desktop=state)) as web:
        assert notice in web.get("/review").text
        assert notice not in web.get("/review").text


def test_upgrade_offers_one_question_at_a_time_and_keeps_warnings(
    site, store, monkeypatch
):
    monkeypatch.setenv("GI_LOG_FIXTURES", "offline")
    usage = "Share future usage with Asad?"
    licence = "Review the Medicare licence"
    tour = "Take a five-minute tour"
    warning = "Medicare files are missing for 2027Q1"
    update = "Update installed."
    path = "/review?move=next"

    def check(page, expected):
        assert page.is_success and page.url.path == "/review"
        assert page.url.query == b"move=next"
        assert [q for q in (usage, licence, tour) if q in page.text] == expected
        assert warning in page.text
        if usage in page.text:
            assert page.text.index(usage) < page.text.index(warning)
        if tour in page.text:
            assert (
                page.text.index(warning)
                < page.text.index(tour)
                < page.text.index(update)
            )

    state = installed(store, message=update)
    with TestClient(create_app(store.db, desktop=state)) as web:
        state.sharing.consent.write_text("yes")
        job = state.medicare
        job.check(DAY)
        check(web.get(path), [usage])
        assert licence not in web.get("/desktop/medicare/status").text
        answered = web.post("/sharing/usage", data={"choice": "no", "return_to": path})
        check(answered, [licence])
        assert "Usage stays on this Mac." in answered.text
        assert (
            "Not now" in answered.text
            and 'action="/desktop/medicare/later"' in answered.text
        )
        assert 'name="return_to" value="/review?move=next"' in answered.text
        fields = {"digest": job.state["digest"], "return_to": path}
        check(web.post("/desktop/medicare/later", data=fields), [tour])
        assert not job.state["decision"] and not site.pairs()
        assert "Accept" in web.get("/settings?section=medicare#medicare-files").text
        check(web.post("/tour/dismiss", data={"return_to": path}), [])
        assert tour in web.get("/help").text

    state = installed(store)
    with TestClient(create_app(store.db, desktop=state)) as web:
        for days, prompts in ((6, []), (7, [licence])):
            day = DAY + timedelta(days=days)
            monkeypatch.setattr("giwrvu.desktop.medicare.today", lambda day=day: day)
            state.medicare.check(day)
            check(web.get(path), prompts)
            assert (licence in web.get("/add").text) == bool(prompts)
        assert not site.pairs()


def test_licence_defer_is_local_to_shown_terms_and_cannot_override_a_decision(
    site, store, monkeypatch
):
    monkeypatch.setenv("GI_LOG_FIXTURES", "offline")
    state = installed(store)
    later = "/desktop/medicare/later"
    with TestClient(create_app(store.db, desktop=state)) as web:
        job = state.medicare
        job.check(DAY)
        fields = {"digest": job.state["digest"], "return_to": "//elsewhere.invalid"}
        result = web.post(later, data=fields, follow_redirects=False)
        assert result.status_code == 303 and result.headers["location"] == "/"
        assert "Review the Medicare licence" not in web.get("/add").text
        site.pages[cms.LICENCE] = TERMS.replace("conditions", "changed terms")
        job.check(DAY + timedelta(days=1))
        assert web.post(later, data=fields).status_code == 400
        assert "Review the Medicare licence" in web.get("/review").text
        fields["digest"] = job.state["digest"]
        assert web.post(
            "/desktop/medicare/licence", data=dict(fields, choice="decline")
        ).is_success
        assert web.post(later, data=fields).status_code == 400
        assert "Start tour" in web.get("/review").text
        assert job.state["decision"] == "decline"


def test_review_poll_offers_only_the_next_prompt_and_keeps_the_return_path(
    site, store, monkeypatch
):
    monkeypatch.setenv("GI_LOG_FIXTURES", "offline")
    state = installed(store)
    with TestClient(create_app(store.db, desktop=state)) as web:
        job = state.medicare
        path = "/review?move=next"
        with job.lock:
            waiting = web.get(path).text
            assert "Start tour" not in waiting
            poll = re.search('hx-get="(/desktop/medicare/status[^"]*)"', waiting)[1]
        job.check(DAY)
        prompt = web.get(poll).text
        assert "Review the Medicare licence" in prompt and "Start tour" not in prompt
        assert f'name="return_to" value="{path}"' in prompt
        job.decide("decline", job.state["digest"])
        invitation = web.get(poll).text
        assert "Review the Medicare licence" not in invitation
        assert "Start tour" in invitation and "No thanks" in invitation
        assert f'name="return_to" value="{path}"' in invitation
