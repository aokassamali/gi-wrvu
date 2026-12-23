"""Integration checks for Medicare updates, hospital credit, deletion and usage."""

# ruff: noqa: F811
import hashlib
import json
from dataclasses import replace
from datetime import date
from decimal import Decimal
from pathlib import Path
from zipfile import ZipFile

import pytest
from fastapi.testclient import TestClient
from test_medicare import (
    DAY,
    accept,
    bundle,
    installed,
    listing,
    manual,
    review,
    site,  # noqa: F401
    store,  # noqa: F401
)

from giwrvu.contract import read_contract
from giwrvu.desktop import medicare_web, messages, reference
from giwrvu.desktop.medicare import Medicare
from giwrvu.desktop.storage import DATABASE, Store, snapshot
from giwrvu.intake import MIGRATION, connect, intake
from giwrvu.pricing import line_credits
from giwrvu.recalculation import active_lines, calculate
from giwrvu.refdata import cms
from giwrvu.reports.hospital_lines import _confirmed
from giwrvu.reports.month import month_report
from giwrvu.review import Review, ReviewError
from giwrvu.settings import PROJECT_ROOT
from giwrvu.web.app import create_app
from giwrvu.web.review import review_page


def add(store, day=DAY):
    reviewer = review(store)
    return intake(
        "Colonoscopy",
        1,
        day,
        database=store.db,
        catalog=reviewer.catalog,
        settings=reviewer.settings,
        use_contract=True,
    ).case_ids[0]


def load_next(store):
    root = store.home / "next"
    root.mkdir()
    for name, data in bundle(2).items():
        (root / name).write_bytes(data)
    reference.load_local(store, review(store), root=root)


def events(state, name):
    state.usage.wait()
    with connect(state.usage.path) as db:
        rows = [
            json.loads(r[0])
            for r in db.execute("SELECT payload FROM events ORDER BY id")
        ]
    return [r for r in rows if r["event"] == name]


def test_credit_on_every_saved_line_path(store):
    manual(store, bundle(1))
    manual(store, bundle(2, "4.00"))
    reviewer = review(store)
    first, second = add(store), add(store)
    with connect(store.db) as db:
        db.execute("UPDATE cases SET status='confirmed'")
        db.execute("""UPDATE case_lines SET modifiers='["52"]', wrvu_adjusted='1.00'""")
        db.execute(
            "UPDATE case_lines SET agreed_wrvu='0.35' WHERE case_id=?", (second,)
        )
        db.execute(
            "INSERT INTO hospital_values(code,modifier,work_rvu) VALUES('Z0001','52','0.92')"
        )
        contract = replace(
            read_contract(db, reviewer.settings),
            credit_mode="modifier_adjusted",
            fee_schedule_release="RVU27B",
        )
        month = month_report(db, "2027-03", contract, reviewer.catalog)
        assert month.month.full == 2 and month.month.total == Decimal(".35")
        assert len(month.unvalued) == 1 and not month.unlisted
        lines = list(_confirmed(db, "2027-03", contract))
        assert [(line.release, line.amount, line.agreed) for line in lines] == [
            ("RVU27A", None, False),
            ("RVU27A", Decimal(".35"), False),
        ]
        cards = review_page(db, first, reviewer.catalog, contract=contract)["cards"]
        assert [(c["release"], c["value"]) for c in cards] == [
            ("RVU27A", None),
            ("RVU27A", Decimal(".35")),
        ]
        for key, expected in ((first, None), (second, Decimal(".35"))):
            for mod in ("52", "62", "80", "82", "AS"):
                row = dict(active_lines(db, key)[0], modifiers=json.dumps([mod]))
                price = line_credits(db, [row], draft_release="RVU27B")[0]
                assert (price.full, price.adjusted) == (4, expected)
                row["units"] = 2
                assert line_credits(db, [row])[0].adjusted == (
                    expected * 2 if expected is not None else None
                )
    # An old automatic adjustment does not count as a change on an identical reload.
    manual(store, bundle(1))
    with connect(store.db) as db:
        assert not db.execute("SELECT 1 FROM medicare_changes").fetchone()
    manual(store, bundle(1, "3.00"))
    with connect(store.db) as db:
        offers, _ = medicare_web.changes(db, contract.credit_mode)
        assert [(d.old, d.new) for _, d in offers] == [
            (0, 0),
            (Decimal(".35"), Decimal(".35")),
        ]
        totals, _ = calculate(db, contract, reviewer.catalog, "RVU27B", {"2027-03"})
        assert totals[0].new == totals[0].old == Decimal(".35")
        assert [
            tuple(r)
            for r in db.execute(
                "SELECT release,wrvu_full,wrvu_adjusted FROM case_lines ORDER BY case_id"
            )
        ] == [("RVU27B", "4.00", None), ("RVU27B", "4.00", "0.35")]


def test_reopens_report_once_after_commit_including_revisions(store, monkeypatch):
    monkeypatch.setenv("GI_LOG_FIXTURES", "offline")
    manual(store, bundle(1))
    manual(store, bundle(2, "4.00"))
    keys = [add(store) for _ in range(3)]
    with connect(store.db) as db:
        db.execute("UPDATE cases SET status='confirmed'")
        db.execute(
            "INSERT OR REPLACE INTO app_settings VALUES ('contract.fee_schedule_release','RVU27B')"
        )
        db.execute(
            "INSERT INTO medicare_changes SELECT case_id,revision,1 FROM cases WHERE case_id>1"
        )
    state = installed(store)
    seen = []
    original = state.usage.case

    def capture(key, name, **fields):
        if name == "case_edited":
            with connect(store.db) as db:
                seen.append(
                    (
                        key,
                        *db.execute(
                            "SELECT status,release FROM cases WHERE case_id=?", (key,)
                        ).fetchone(),
                    )
                )
        original(key, name, **fields)

    monkeypatch.setattr(state.usage, "case", capture)
    with TestClient(create_app(store.db, desktop=state)) as web:
        assert web.post("/review/1/reopen", follow_redirects=False).status_code == 303
        with connect(store.db) as db:
            db.execute("""CREATE TRIGGER block_revision BEFORE DELETE ON medicare_changes
                        BEGIN SELECT RAISE(ABORT, 'synthetic failure'); END""")
        assert (
            web.post("/desktop/medicare/revisions", data={"action": "all"}).status_code
            == 500
        )
        assert seen == [(keys[0], "draft", "RVU27B")]
        with connect(store.db) as db:
            db.execute("DROP TRIGGER block_revision")
        assert web.post(
            "/desktop/medicare/revisions", data={"action": "all"}
        ).is_success
        assert seen == [(k, "draft", "RVU27B") for k in keys]
        assert len(events(state, "case_edited")) == 3


def test_contract_refreshes_once(store, monkeypatch):
    manual(store, bundle(1))
    manual(store, bundle(2, "4.00"))
    keys = [add(store) for _ in range(3)]
    with connect(store.db) as db:
        db.execute("""UPDATE case_lines SET modifiers='["52"]' WHERE case_id=1""")
        db.execute("UPDATE cases SET status='review_later' WHERE case_id=2")
        db.execute("UPDATE cases SET status='confirmed' WHERE case_id=3")
    calls = []
    previous = Review._recalculate

    def track(self, db, row, state):
        calls.append(row["case_id"])
        previous(self, db, row, state)

    monkeypatch.setenv("GI_LOG_FIXTURES", "offline")
    with TestClient(create_app(store.db, desktop=installed(store))) as web:
        monkeypatch.setattr(Review, "_recalculate", track)
        url = "/settings/contract"
        assert web.post(url, data={"credit_mode": "modifier_adjusted"}).is_success
        assert calls == keys[:1]
        calls.clear()
        assert web.post(
            url, data={"credit_mode": "full", "fee_schedule_release": "RVU27B"}
        ).is_success
        assert sorted(calls) == keys[:2]
        calls.clear()
        assert web.post(url, data={"fee_schedule_release": "RVU27B"}).is_success
        assert not calls


def test_prepared_backup_and_usage_categories(store):
    state = installed(store)
    try:
        path = store.home / "prepared.sqlite3"
        snapshot(store.db, path)
        with connect(store.db) as db:
            db.execute("UPDATE sites SET name='Later edit'")
        copy = store.backup("before", prepared=path)
        with ZipFile(copy) as z, connect(Path(z.extract(DATABASE, store.home))) as db:
            assert db.execute("SELECT name FROM sites").fetchone()[0] == "Local site"
        with pytest.raises(ValueError):
            store.backup("unknown")
        assert [(r["worked"], r.get("error")) for r in events(state, "backup")] == [
            (True, None),
            (False, "invalid"),
        ]
    finally:
        state.usage.close()


def test_privacy_and_usage_pages(store, monkeypatch):
    rule = [
        s
        for s in (PROJECT_ROOT / "DESIGN.md").read_text().splitlines()
        if s.startswith("4. **Local by default.")
    ]
    assert len(rule) == 1
    for phrase in (
        "cms.gov",
        "GitHub",
        "model",
        "case sharing",
        "usage",
        "feedback",
        "telemetry",
    ):
        assert phrase in rule[0]
    monkeypatch.setenv("GI_LOG_FIXTURES", "offline")
    state = installed(store)
    with TestClient(create_app(store.db, desktop=state)) as web:
        title = "Recalculate past months"
        assert web.get("/settings/recalculate").is_success
        assert messages.page_name(title) == title
        assert [r["page"] for r in events(state, "page_opened")] == [title]


def test_load_events_skip_no_change_and_count_failures(store, site):
    state = installed(store)
    job = Medicare(state, review(store))

    def results():
        return [(r["worked"], r.get("error")) for r in events(state, "medicare_load")]

    try:
        accept(job)
        assert results() == [(True, None)] * 2
        job.check(date(2027, 3, 3))
        site.stamp = "changed headers"
        job.check(date(2027, 3, 4))
        assert results() == [(True, None)] * 2
        # Header checks alone never attempt a load.
        site.oversize = True
        job.check(date(2027, 3, 5))
        assert results() == [(True, None)] * 2
        site.oversize = False
        for name in site.files:
            if name.startswith("rvu"):
                site.files[name] = b"broken archive"
        job.check(date(2027, 3, 6))
        assert results()[2:] == [(False, "invalid")] * 2
        with pytest.raises(FileNotFoundError):
            job.manual()
        for name, data in bundle(1).items():
            (store.home / "refdata" / name).write_bytes(data)
        job.manual()
        assert results()[4:] == [(False, "storage"), (True, None)]
    finally:
        state.usage.close()


def test_picker_records_rejected_and_accepted_attempts_once(store, monkeypatch):
    monkeypatch.setenv("GI_LOG_FIXTURES", "offline")
    state = installed(store)
    with TestClient(create_app(store.db, desktop=state)) as web:
        for files in ({"invalid.txt": b"invalid"}, bundle(1)):
            response = web.post(
                "/desktop/reference",
                files=[("files", (name, data)) for name, data in files.items()],
                follow_redirects=False,
            )
            assert response.status_code == 303
        assert [
            (r["worked"], r.get("error")) for r in events(state, "medicare_load")
        ] == [(False, "invalid"), (True, None)]


@pytest.mark.parametrize(
    "loaded,has_case,warn",
    [(True, True, False), (False, False, False), (False, True, True)],
)
def test_replaced_current_unit_table(store, site, monkeypatch, loaded, has_case, warn):
    # The current four parts still appear beside a complete next quarter.
    del site.files[next(n for n in site.files if "2027q1" in n and "mue" in n)]
    site.pages = listing(site.files)
    if loaded:
        manual(store, bundle(1))
    if has_case:
        add(store)
    else:
        add(store, date(2027, 4, 2))
    monkeypatch.setenv("GI_LOG_FIXTURES", "offline")
    state = installed(store)
    with TestClient(create_app(store.db, desktop=state)) as web:
        job = state.medicare
        accept(job)
        assert not job.state["failed"] and not job.state["missing"]
        page = web.get("/add").text
        assert ("already replaced" in page) == warn
        assert "try again on the next day" not in page
        assert "2027Q2" in job.state["links"]
        with connect(store.db) as db:
            assert db.execute(
                "SELECT 1 FROM unit_limits WHERE quarter='2027Q2'"
            ).fetchone()
        if warn:
            manual(store, bundle(1))
            assert "already replaced" not in web.get("/add").text


def test_year_boundary_replacement_and_genuine_listing_failure(store, site):
    day = date(2026, 12, 20)
    files = {
        name.replace("2027q1", "2026q4").replace("rvu27a", "rvu26d"): data
        for name, data in bundle(1).items()
        if "mue" not in name
    }
    site.pages = listing(files | bundle(1))
    state = installed(store)
    job = Medicare(state, review(store))
    try:
        job.check(day)
        assert not job.state["failed"] and not job.status()["unavailable"]
        add(store, day)
        assert job.status()["unavailable"] == "October to December 2026"
        assert "2027Q1" in job.state["links"]
        # A broken listing with no replacement still needs a normal failure.
        site.pages[cms.MUE_PAGE] = ""
        job.check(date(2026, 12, 21))
        assert job.state["failed"] and not job.status()["unavailable"]
    finally:
        state.usage.close()


def test_busy_delete_waits_for_working_copies_then_clears_everything(
    store, monkeypatch
):
    manual(store, bundle(1))
    reviewer = review(store)
    key = add(store)
    marker = "syntheticdeletemarker"
    assert not reviewer.note(key, marker)
    with connect(store.db) as db:
        db.execute(
            "INSERT OR REPLACE INTO app_settings VALUES ('case_cleanup_pending','yes')"
        )
    attempted = []
    original = reference._build_pairs

    def delete_during_copy(*args):
        case = reviewer.deletion(key)
        with pytest.raises(ReviewError, match="minute"):
            reviewer.delete(key, case["revision"], case["confirmation"])
        attempted.append(key)
        return original(*args)

    monkeypatch.setattr(reference, "_build_pairs", delete_during_copy)
    load_next(store)
    assert attempted == [key]
    with connect(store.db) as db:
        assert db.execute("SELECT note FROM cases").fetchone()[0] == marker
    case = reviewer.deletion(key)
    reviewer.delete(key, case["revision"], case["confirmation"])
    assert not list(store.home.glob("medicare-work-*"))
    assert all(
        marker.encode() not in path.read_bytes()
        for path in store.data.iterdir()
        if path.is_file()
    )


def test_renumbering_live_rows_between_batches_cannot_skip_pairs(store, monkeypatch):
    manual(store, bundle(1))
    query = "SELECT * FROM ptp_edits WHERE quarter='2027Q1' ORDER BY col1"
    with connect(store.db) as db:
        before = list(db.execute(query))
    original = reference._copy_batch
    copied = 0

    def renumber(db, table, query, params):
        nonlocal copied
        count = original(db, table, query, params)
        if table == "ptp_edits":
            if not copied:
                # Simulate a row-number change even on SQLite builds where
                # VACUUM preserves row numbers in indexed tables.
                with connect(store.db) as live:
                    live.execute("UPDATE ptp_edits SET rowid=rowid+100")
            copied += count
        return count

    monkeypatch.setattr(reference, "BATCH", 1)
    monkeypatch.setattr(reference, "_copy_batch", renumber)
    load_next(store)
    assert copied == len(before)
    with connect(store.db) as db:
        assert list(db.execute(query)) == before


@pytest.mark.parametrize(
    "table,change",
    [
        (
            "ptp_edits",
            "UPDATE medicare_new_ptp_edits SET modifier_indicator=1 WHERE quarter='2027Q1'",
        ),
        ("unit_limits", "DELETE FROM medicare_new_unit_limits WHERE quarter='2027Q1'"),
        (
            "fee_schedule",
            "UPDATE medicare_new_fee_schedule SET work_rvu='8' WHERE release='RVU27A'",
        ),
    ],
)
def test_carried_rows_verified_even_at_same_count(store, monkeypatch, table, change):
    manual(store, bundle(1))
    with connect(store.db) as db:
        before = list(db.execute(f"SELECT * FROM {table}"))
    old = reference._build

    def corrupt(db, *args):
        old(db, *args)
        with db:
            db.execute(change)

    monkeypatch.setattr(reference, "_build", corrupt)
    with pytest.raises(ValueError, match="carried"):
        load_next(store)
    with connect(store.db) as db:
        assert list(db.execute(f"SELECT * FROM {table}")) == before
        assert not db.execute(
            "SELECT 1 FROM unit_limits WHERE quarter='2027Q2'"
        ).fetchone()


@pytest.mark.parametrize("pair_history", [False, True])
def test_upgrade_from_v0113_and_rollback(tmp_path, monkeypatch, pair_history):
    old = Store(tmp_path)
    old.data.mkdir()
    (old.home / "backups").mkdir()
    (old.home / "release.json").write_text(
        json.dumps({"version": "v0.0.0", "commit": "0" * 40})
    )
    # SHA-256 of 001 through 016 in order from git show v0.11.3:<path>.
    # Use these exact scripts even when CI has no tags or source history.
    scripts = {
        i: next(MIGRATION.parent.glob(f"{i:03}_*.sql")).read_bytes()
        for i in range(1, 17)
    }
    assert (
        hashlib.sha256(b"".join(scripts.values())).hexdigest()
        == "a548074bb8e7cd73c7730354ad00ac185aaa399af407fd8307c2a3022fe1f617"
    )

    def wording(db):
        return [
            tuple(r)
            for r in db.execute(
                "SELECT status,raw_text,note,review_state,later_reason FROM cases ORDER BY case_id"
            )
        ]

    with connect(old.db) as db:
        for i in (4, 5, 8, 9, 6, 7, 11, 12, 14, 15, 16, 10, 13, 1, 2):
            db.executescript(scripts[i].decode())
        if pair_history:
            db.executescript(scripts[3].decode())
        db.executescript("""
            INSERT INTO sites(name) VALUES ('Sample');
            INSERT INTO app_settings VALUES('contract.credit_mode','modifier_adjusted'),('contract.fee_schedule_release','RVU27A');
            INSERT INTO fee_schedule VALUES ('RVU27A','Z0001','','A','2.00',NULL,NULL,NULL,'','','');
            INSERT INTO ptp_edits VALUES('2027Q1','Z0001','Z0010',0,'20270101',NULL);
            INSERT INTO unit_limits VALUES('2027Q1','Z0001',1);
        """)
        for key, status in enumerate(
            ("confirmed", "confirmed", "confirmed", "draft", "review_later"), 1
        ):
            answer = {
                "screening": "none",
                "answers": [
                    {
                        "label": "Screening",
                        "answer": "Not screening",
                        "changes": [[["screening"], False, None]],
                    }
                ],
            }
            db.execute(
                """INSERT INTO cases(service_date,site_id,raw_text,note,status,flag_level,release,credit_mode,credited_unrounded,review_state,later_reason)
                          VALUES(?,1,?,?,?,'clear','RVU27A','modifier_adjusted','2.00',?,?)""",
                (
                    "2027-02-02" if key == 1 else "2027-03-02",
                    f"synthetic words {key}",
                    f"note {key}",
                    status,
                    json.dumps(answer),
                    "hold" if key == 5 else "",
                ),
            )
            db.execute(
                """INSERT INTO case_lines(case_id,code,modifiers,units,wrvu_full,wrvu_credited,wrvu_adjusted,release,origin,action_id,label,flag_level)
                          VALUES(?,'Z0001',?,1,'2.00','2.00','2.00','RVU27A','suggested','sample','sample','clear')""",
                (key, '["52"]' if key == 3 else "[]"),
            )
        before = wording(db)
        totals = dict(
            db.execute(
                "SELECT substr(service_date,1,7),sum(credited_unrounded) FROM cases WHERE status='confirmed' GROUP BY 1"
            )
        )
    saved = old.backup("update")
    old.prepare()
    monkeypatch.setenv("GI_LOG_FIXTURES", "offline")
    with TestClient(create_app(old.db, desktop=installed(old))), connect(old.db) as db:
        assert wording(db) == before
        reviewer = review(old)
        contract = read_contract(db, reviewer.settings)
        for month, prior in totals.items():
            report = month_report(db, month, contract, reviewer.catalog)
            assert report.month.full == prior
            assert report.month.total == prior - (2 if month == "2027-03" else 0)
        for table in ("ptp_edits", "unit_limits", "fee_schedule"):
            assert db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 1
    old.restore(saved, rollback=True)
    with connect(old.db) as db:
        assert wording(db) == before
        assert not db.execute(
            "SELECT 1 FROM sqlite_schema WHERE name='hospital_values'"
        ).fetchone()
        assert (
            dict(
                db.execute(
                    "SELECT substr(service_date,1,7),sum(credited_unrounded) FROM cases WHERE status='confirmed' GROUP BY 1"
                )
            )
            == totals
        )
