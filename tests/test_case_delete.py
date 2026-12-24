"""Permanent deletion from a synthetic local log, including race conditions."""

import json
import re
from threading import Event
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from test_reader_labels import add, work  # noqa: F401
from test_review import snapshot
from test_web import form, project  # noqa: F401

from giwrvu.contract import read_contract
from giwrvu.desktop import messages, sharing
from giwrvu.extract.reader import Reading
from giwrvu.intake import connect, initialize
from giwrvu.reports.month import month_report
from giwrvu.web.app import create_app


@pytest.fixture
def review(work):  # noqa: F811
    return work


@pytest.fixture
def browser(review):
    with TestClient(create_app(review.database, root=review.database.parent)) as web:
        yield web


def confirm_fields(web, key):
    response = web.get(f"/review/{key}/delete")
    assert response.status_code == 200
    return dict(
        re.findall(
            r'name="(revision|confirmation)" value="([^"]+)"',
            response.text.split('class="delete-case"')[1].split("</form>")[0],
        )
    )


def confirmed(review):
    key = add(review, "Colonoscopy")
    review.change(key, "confirm")
    return key


def credit(review):
    with connect(review.database) as db:
        return month_report(
            db, "2099-01", read_contract(db, review.settings), review.catalog
        ).month.total


@pytest.mark.parametrize("wal", [False, True])
def test_delete_erases_rows_and_freed_bytes_but_keeps_confirmed_work_and_phrases(
    review, browser, wal
):
    confirmed(review)
    before = credit(review)
    assert before > 0
    marker = "violetdeletionmarker"
    note = "ambernotemarker"
    with connect(review.database) as db:
        if wal:
            assert db.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal"
        key = add(review, "token " + marker)
        review.note(key, note * 700)
        review.change(key, "screening", screening="none")
        review.change(key, "later", reason="Check later")
        ref = db.execute(
            "SELECT reference FROM feedback_receipts WHERE case_id=?", (key,)
        ).fetchone()[0]
        db.execute(
            "UPDATE feedback_receipts SET sent_version='sent' WHERE case_id=?", (key,)
        )
        db.execute(
            "INSERT INTO personal_aliases(context,phrase,action_id,from_holdout) VALUES('colon','blue','piece',0)"
        )
        attachment = messages.attachment(review.database, ref)
        db.execute(
            """INSERT INTO feedback_messages(id,created_at,page,version,text,attachment)
               VALUES ('id','stamp','Review','v1','keep this',?)""",
            (json.dumps(attachment),),
        )
        db.commit()
        tables = (
            "cases",
            "case_lines",
            "corrections",
            "case_readings",
            "feedback_receipts",
        )

        def counts():
            return [
                db.execute(
                    f"SELECT count(*) FROM {name} WHERE case_id=?", (key,)
                ).fetchone()[0]
                for name in tables
            ]

        assert all(counts())
        assert f'action="/review/{key}/delete"' in browser.get("/review").text
        path = f"/review/{key}/delete"
        page = browser.get(path)
        assert all(
            word in page.text
            for word in (
                marker,
                "Delete this case? This can't be undone.",
                "Delete case</button>",
                "Keep it",
                "backups",
                "sent",
            )
        )
        fields = confirm_fields(browser, key)
        assert int(fields["revision"]) == snapshot(review, key)[0]["revision"]

        def files():
            return list(review.database.parent.glob(review.database.name + "*"))

        assert any(marker.encode() in file.read_bytes() for file in files())
        if wal:
            assert any(
                file.name.endswith("-wal") and marker.encode() in file.read_bytes()
                for file in files()
            )
        result = browser.post(path, data=fields)
        assert result.is_success and result.url.path == "/review"
        assert marker not in result.text and not any(counts())
        assert db.execute("SELECT phrase FROM personal_aliases").fetchone()[0] == "blue"
        assert tuple(
            db.execute("SELECT text,attachment FROM feedback_messages").fetchone()
        ) == ("keep this", None)
        assert not db.execute("PRAGMA foreign_key_check").fetchall()
        for file in files():
            data = file.read_bytes()
            assert (
                marker.encode() not in data
                and note.encode() not in data
                and ref.encode() not in data
            )
    assert credit(review) == before


def test_confirmation_required_and_old_tabs_cannot_delete_edits_or_new_cases(
    review, browser
):
    key = confirmed(review)
    path = f"/review/{key}/delete"
    assert ">Delete</button>" in browser.get("/review").text
    assert browser.get(path).context["opened"] == key
    assert (
        browser.post(
            path, data={"revision": snapshot(review, key)[0]["revision"]}
        ).status_code
        == 409
    )
    review.change(key, "reopen")
    assert ">Delete</button>" in browser.get("/review").text
    fields = confirm_fields(browser, key)
    for bad in ({}, {"revision": fields["revision"]}, dict(fields, revision="bad")):
        assert browser.post(path, data=bad).status_code == 409
    review.note(key, "blue")
    assert browser.post(path, data=fields).status_code == 409
    fields = confirm_fields(browser, key)
    review.change(key, "later", reason="purple")
    assert browser.post(path, data=fields).status_code == 409
    fields = confirm_fields(browser, key)
    review.change(key, "confirm")
    assert browser.post(path, data=fields).status_code == 409
    review.change(key, "reopen")
    fields = confirm_fields(browser, key)
    assert browser.post(path, data=fields).is_success
    new_key = add(review, "token")
    assert new_key != key
    assert browser.post(path, data=fields).status_code == 409
    assert snapshot(review, new_key)[0]["status"] == "draft"


@pytest.mark.parametrize("failure", ["ABORT,'synthetic failure'", "IGNORE"])
def test_delete_failure_rolls_back_all_tables(review, browser, failure):
    key = confirmed(review)
    review.change(key, "reopen")
    review.note(key, "orchid")
    before = snapshot(review, key)
    with connect(review.database) as db:
        db.execute(f"""CREATE TRIGGER stop_delete BEFORE DELETE ON cases
                    BEGIN SELECT RAISE({failure}); END""")
        rows = list(db.iterdump())
    result = browser.post(f"/review/{key}/delete", data=confirm_fields(browser, key))
    assert result.status_code == 409
    assert snapshot(review, key) == before
    with connect(review.database) as db:
        assert list(db.iterdump()) == rows


def test_upgrade_erases_fragments_freed_before_secure_delete(review):
    key = add(review, "token")
    marker = "legacyfreedpagemarker"
    with connect(review.database) as db:
        db.execute("ALTER TABLE feedback_receipts DROP COLUMN sent_at")
        db.execute("PRAGMA secure_delete=OFF")
        for text in (marker * 1000, "orchid"):
            db.execute("UPDATE cases SET note=? WHERE case_id=?", (text, key))
            db.commit()
    assert marker.encode() in review.database.read_bytes()
    initialize(review.database)
    with TestClient(create_app(review.database, root=review.database.parent)) as web:
        result = web.post(f"/review/{key}/delete", data=confirm_fields(web, key))
        assert result.is_success
    assert marker.encode() not in review.database.read_bytes()


def test_deleting_case_during_feedback_upload_drops_attachment(
    review, browser, monkeypatch
):
    key = add(review, "token")
    with connect(review.database) as db:
        ref = db.execute("SELECT reference FROM feedback_receipts").fetchone()[0]
    attachment = messages.attachment(review.database, ref)
    outbox = messages.Outbox(review.database, disabled=False)
    calls = []

    def fake_api(method, path, token, body=None):
        calls.append(method)
        if method == "GET":
            browser.post(f"/review/{key}/delete", data=confirm_fields(browser, key))
        return {"private": True, "full_name": sharing.REPOSITORY}

    monkeypatch.setattr(sharing, "api", fake_api)
    monkeypatch.setattr(sharing, "credential", lambda: "synthetic")
    outbox.submit("Review", "v0.11.0", "orchid", attachment)
    outbox.wait()
    assert calls == ["GET"]
    assert not outbox.history()[0]["attached"]
    with pytest.raises(ValueError):
        outbox.submit("Review", "v0.11.0", "orchid", attachment)
    assert len(outbox.history()) == 1


@pytest.mark.parametrize("size", (1, 2))
def test_undo_pending_confirmation_skips_deleted_member(review, browser, size):
    ids = [add(review, "Colonoscopy") for _ in range(size)]
    path = f"/review/{ids[0]}"
    result = browser.post(path + "/confirm_clear", data={"expected": size})
    token = result.context["undo"]["token"]
    browser.post(path + "/reopen")
    assert browser.post(
        path + "/delete", data=confirm_fields(browser, ids[0])
    ).is_success
    result = browser.post(path + "/undo", data={"undo": token})
    assert result.is_success
    with connect(review.database) as db:
        assert [
            tuple(row) for row in db.execute("SELECT case_id,status FROM cases")
        ] == [(i, "draft") for i in ids[1:]]


def test_late_ai_answer_cannot_recreate_deleted_case(review):
    start, release = Event(), Event()

    class Reader:
        version = "f" * 64

        def read(self, text, context):
            start.set()
            release.wait(5)
            return Reading(frozenset(["piece"]))

    app = create_app(
        review.database, root=review.database.parent, second_reader=Reader()
    )
    with TestClient(app) as web:
        web.post("/add", data=form("token"))
        assert start.wait(3)
        try:
            assert web.post("/review/1/delete", data=confirm_fields(web, 1)).is_success
            other = add(review, "snare")
        finally:
            release.set()
        app.state.reader.drain()
    with connect(review.database) as db:
        assert [
            tuple(r)
            for r in db.execute("SELECT case_id,second_reading FROM case_readings")
        ] == [(other, None)]


@pytest.mark.parametrize("during_put", [False, True])
def test_sharing_handles_disappearance_before_or_during_upload(
    review, browser, monkeypatch, during_put
):
    key = confirmed(review)
    service = sharing.Sharing(
        SimpleNamespace(db=review.database, home=review.database.parent)
    )
    sent = []
    deleted = []

    def fake_api(method, path, token, body=None):
        if method == ("PUT" if during_put else "GET"):
            browser.post(f"/review/{key}/reopen")
            deleted.append(
                browser.post(
                    f"/review/{key}/delete", data=confirm_fields(browser, key)
                ).status_code
            )
        sent.append(method)
        return {"private": True, "full_name": sharing.REPOSITORY}

    monkeypatch.setattr(sharing, "api", fake_api)
    monkeypatch.setattr(sharing, "credential", lambda: "synthetic")
    service.choose(True)
    service.wait()
    assert deleted == [200]
    assert ("PUT" in sent) == during_put
    assert not service.failed and not service.pending().rows
    with connect(review.database) as db:
        assert not db.execute("SELECT * FROM feedback_receipts").fetchone()
        assert not db.execute(
            "SELECT 1 FROM app_settings WHERE name='desktop.last_sent'"
        ).fetchone()


def test_confirmed_case_deletes_directly_after_inline_check(review, browser):
    key = confirmed(review)
    before = credit(review)
    page = browser.get(f"/review/{key}/delete")
    case = page.text.split(f'id="case-{key}"')[1].split("</section>")[0]
    assert "Delete this case? This can't be undone." in case and "Keep it" in case
    assert credit(review) == before > 0
    assert '<button form="keep-' in case and 'class="case-actions"' not in case
    assert browser.get(f"/review?case_id={key}&move=open").context["opened"] == key
    assert credit(review) == before
    assert browser.post(
        f"/review/{key}/delete", data=confirm_fields(browser, key)
    ).is_success
    assert credit(review) == 0
