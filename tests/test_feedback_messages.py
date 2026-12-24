"""Feedback travels separately from confirmed labels and technical reports."""

import io
import json
import re
import sqlite3
from datetime import datetime
from threading import Event
from types import SimpleNamespace
from zipfile import ZipFile

import pytest
from test_desktop_web import appdir, client  # noqa: F401
from test_feedback import channel, decrypt, example  # noqa: F401

from giwrvu import feedback
from giwrvu.cli import main
from giwrvu.desktop import sharing, support
from giwrvu.intake import connect
from giwrvu.privacy import identifiers


@pytest.fixture
def mac(appdir, channel):  # noqa: F811
    owner, uploads = channel
    return appdir, owner, uploads


def saved(store):
    with connect(store.db, read_only=True) as db:
        return db.execute("SELECT * FROM feedback_messages ORDER BY rowid").fetchall()


def reference(store, key):
    with connect(store.db, read_only=True) as db:
        return db.execute(
            "SELECT reference FROM feedback_receipts WHERE case_id=?", (key,)
        ).fetchone()[0]


def test_links_only_pass_page_names_and_messages_leave_sharing_off(mac):
    store, owner, uploads = mac
    example(store.db)
    with client(store) as web:
        for url, page in (
            ("/add", "Add%20cases"),
            ("/setup", "Setup"),
            ("/review", "Review"),
            ("/month?month=2099-04", "Month"),
            ("/month/print?month=2099-04", "Month"),
            ("/settings", "Settings"),
            ("/guide", "Guide"),
            ("/credentials", "Credentials"),
            ("/visits", "Visits"),
            ("/accuracy", "Accuracy"),
            ("/sharing/preview", "Sharing"),
        ):
            html = web.get(url).text
            assert f'href="/feedback?page={page}"' in html and "Give feedback" in html
        form = web.get("/feedback?page=/month?month=2099-04").text
        assert 'name="page" value="Other"' in form and "2099-04" not in form
        assert "What happened, or what would you change?" in form
        assert "Asad can read what you save. Leave out patient details." in form
        assert 'maxlength="2000"' in form and "Attach this case" not in form
        text = "x" * 2000
        result = web.post(
            "/feedback", data={"page": "/month?month=2099-04", "text": text}
        )
        assert "Saved. It goes to Asad automatically." in result.text
        web.app.state.desktop.messages.wait()
        assert not web.app.state.desktop.sharing.enabled
        assert "Sharing is off" in web.get("/settings?section=sharing").text
    (row,) = saved(store)
    (sealed,) = uploads
    assert text.encode() not in sealed
    assert re.fullmatch("[a-f0-9]{32}", row["id"])
    assert datetime.fromisoformat(row["sent_at"]) >= datetime.fromisoformat(
        row["created_at"]
    )
    assert json.loads(decrypt(owner, sealed)) == {
        "kind": "feedback",
        "schema": 1,
        "id": row["id"],
        "created_at": row["created_at"],
        "page": "Other",
        "version": "v0.11.0",
        "text": text,
        "attachment": None,
    }


def test_empty_oversize_and_identifier_blocks_cannot_be_overridden(mac, caplog):
    store, _, uploads = mac
    with client(store) as web:
        for text in ("", "  \n", "a" * 2001):
            assert (
                "Nothing has been saved"
                in web.post("/feedback", data={"text": text}).text
            )
        for phrase in ("MRN: 321", "7654321", "03/04/2099"):
            text = f"indigo {phrase} issue"
            (found,) = identifiers(text)
            html = web.post(
                "/feedback", data={"text": text, "accepted": found.token}
            ).text
            assert text in html and f"<mark>{phrase}</mark>" in html
            assert found.kind in html and 'name="accepted"' not in html
            assert text not in caplog.text
        assert not saved(store) and not uploads
        assert not (store.home / "logs/events.jsonl").exists()


def test_browser_line_breaks_count_once_for_limit_identifiers_and_storage(mac):
    store, owner, uploads = mac
    text = "first line\nAdd Cases\n".ljust(2000, "x")
    posted = text.replace("\n", "\r\n")
    token = identifiers(text)[0].token
    with client(store) as web:
        assert (
            "2,000 characters."
            in web.post("/feedback", data={"text": posted + "x"}).text
        )
        warning = web.post("/feedback", data={"text": posted}).text
        assert token in warning and not saved(store)
        result = web.post("/feedback", data={"text": posted, "accepted": token})
        assert "Saved. It goes to Asad automatically." in result.text
        web.app.state.desktop.messages.wait()
    assert saved(store)[0]["text"] == text
    assert json.loads(decrypt(owner, uploads[0]))["text"] == text


def test_every_name_needs_its_own_tick_for_the_exact_text(mac):
    store, owner, uploads = mac
    text = "Add Cases froze. Add Cases again."
    with client(store) as web:

        def post(value, accepted=()):
            return web.post(
                "/feedback", data={"text": value, "accepted": list(accepted)}
            ).text

        html = post(text)
        assert html.count("This is not a person's name") == 2
        first, second = re.findall(r'name="accepted" value="([^"]+)"', html)
        assert [first, second] == [i.token for i in identifiers(text)]
        assert "Nothing has been saved" in post(text, [first])
        assert "Nothing has been saved" in post(text + "!", [first, second])
        assert not saved(store) and not uploads
        assert "Saved. It goes to Asad automatically." in post(text, [first, second])
        web.app.state.desktop.messages.wait()
    assert json.loads(decrypt(owner, uploads[0]))["text"] == text


def test_review_attachment_is_optional_and_scoped_to_one_reading(mac):
    store, owner, uploads = mac
    key = example(store.db, status="draft")
    example(store.db, "other case")
    ref = reference(store, key)
    with client(store) as web:
        url = f"/feedback?page=Review&case={ref}"
        page = web.get(f"/review?case_id={key}&move=open").text
        header, cards = page.split("</nav>", 1)
        assert url.replace("&", "&amp;") in header
        assert f'data-reference="{ref}"' in cards
        assert (
            "Give feedback on this case" not in cards
            and url.replace("&", "&amp;") not in cards
        )
        closed = web.get(f"/review?case_id={key + 1}&move=open").text.split("</nav>")[0]
        assert ref not in closed
        for origin in ("/feedback?page=Review", f"/feedback?page=Month&case={ref}"):
            assert "Attach this case" not in web.get(origin).text
        html = web.get(url).text
        assert "Attach this case" in html and 'name="attach"' in html
        assert not re.search(r'<input[^>]*name="attach"[^>]*checked', html)
        data = {"page": "Review", "case": ref, "text": "try a different layout"}
        web.post("/feedback", data=dict(data, page="Month", attach="yes"))
        assert not saved(store) and not uploads
        web.post("/feedback", data=data)
        web.post("/feedback", data=dict(data, attach="yes"))
        with connect(store.db) as db:
            db.execute(
                "UPDATE case_readings SET second_reading=NULL WHERE case_id=?", (key,)
            )
        web.post("/feedback", data=dict(data, attach="yes"))
        web.app.state.desktop.messages.wait()
        assert not web.app.state.desktop.sharing.enabled
        assert "Case attached" in web.get("/settings?section=sharing").text
    plain, both, first = [json.loads(decrypt(owner, sealed)) for sealed in uploads]
    assert plain["attachment"] is None
    attachment = both["attachment"]
    assert set(attachment) == {"reference", "text", "first_reading", "second_reading"}
    assert attachment["reference"] == ref and attachment["text"] == "indigo"
    assert attachment["first_reading"]["Done"] == ["stamp"]
    assert attachment["second_reading"]["Done"] == ["other"]
    assert first["attachment"] == {
        k: v for k, v in attachment.items() if k != "second_reading"
    }
    assert len({msg["id"] for msg in (plain, both, first)}) == 3


@pytest.mark.parametrize("note", ["Blue Pebble", "record 44", "1234567", "2099-12-01"])
def test_unsafe_attachment_stops_before_storage_and_can_be_left_out(mac, note):
    store, owner, uploads = mac
    ref = reference(store, example(store.db, note))
    data = {"page": "Review", "case": ref, "text": "change the color"}
    with client(store) as web:
        response = web.post(
            "/feedback",
            data=dict(data, attach="yes", accepted=identifiers(note)[0].token),
        )
        assert (
            "save without the case" in response.text and data["text"] in response.text
        )
        assert note not in response.text and "checked" not in response.text
        assert not saved(store) and not uploads
        web.post("/feedback", data=data)
        web.app.state.desktop.messages.wait()
    assert json.loads(decrypt(owner, uploads[0]))["attachment"] is None


def test_offline_reopen_without_waiting_and_no_duplicate_attempt(
    mac, monkeypatch, caplog
):
    store, owner, uploads = mac
    text = "purple widget glitch"
    secret = "synthetic provider details"
    persisted = []

    def offline(*args, **kwargs):
        persisted.append(saved(store)[0]["text"])
        raise OSError(secret)

    with monkeypatch.context() as patch:
        patch.setattr(sharing, "upload", offline)
        with client(store) as web:
            support.log(store, "start")
            page = web.post("/feedback", data={"page": "Month", "text": text}).text
            assert (
                "Saved. It goes to Asad automatically." in page and secret not in page
            )
            web.app.state.desktop.messages.wait()
            assert persisted == [text]
            assert saved(store)[0]["sent_at"] is None
            for word in (text, secret):
                assert (
                    word
                    not in (store.home / "logs/events.jsonl").read_text() + caplog.text
                )
                assert (
                    word.encode() not in web.app.state.desktop.usage.path.read_bytes()
                )
    started, release = Event(), Event()

    def blocked(data, **kwargs):
        uploads.append(data)
        started.set()
        assert release.wait(5)

    monkeypatch.setattr(sharing, "upload", blocked)
    with client(store) as web:
        try:
            assert started.wait(2) and web.get("/add").is_success
            web.app.state.desktop.messages.start()
            assert len(uploads) == 1 and not saved(store)[0]["sent_at"]
        finally:
            release.set()
        web.app.state.desktop.messages.wait()
        assert saved(store)[0]["sent_at"]
    with client(store) as web:
        web.app.state.desktop.messages.wait()
    (sealed,) = uploads
    assert json.loads(decrypt(owner, sealed))["text"] == text


def test_keychain_error_keeps_original_snapshot_without_diagnostics(mac, monkeypatch):
    store, owner, uploads = mac
    key = example(store.db, status="draft")
    ref = reference(store, key)
    secret = "test vault problem"

    def locked(*args, **kwargs):
        raise RuntimeError(secret)

    with monkeypatch.context() as patch:
        patch.setattr(sharing, "keychain", locked)
        patch.setattr(sharing, "upload", lambda data, **kwargs: sharing.credential())
        with client(store) as web:
            result = web.post(
                "/feedback",
                data={
                    "page": "Review",
                    "case": ref,
                    "attach": "yes",
                    "text": "purple",
                },
            )
            assert (
                "Saved. It goes to Asad automatically." in result.text
                and secret not in result.text
            )
            assert "not set up" not in result.text
            web.app.state.desktop.messages.wait()
            assert not (store.home / "logs/events.jsonl").exists()
            web.app.state.desktop.usage.wait()
            assert secret.encode() not in web.app.state.desktop.usage.path.read_bytes()
    with connect(store.db) as db:
        db.execute("UPDATE cases SET raw_text='later' WHERE case_id=?", (key,))
    for mode in ({"demo": True}, {"preview": True}):
        with client(store, **mode) as web:
            web.app.state.desktop.messages.start()
            web.post(f"/feedback/{saved(store)[0]['id']}/delete")
            assert not uploads and len(saved(store)) == 1
    with client(store) as web:
        web.app.state.desktop.messages.wait()
    (sealed,) = uploads
    assert json.loads(decrypt(owner, sealed))["attachment"]["text"] == "indigo"


def test_token_saved_during_retry_gets_another_pass_without_overlap(mac, monkeypatch):
    store, _, uploads = mac
    started, release = Event(), Event()

    def missing(*args, **kwargs):
        raise sharing.MissingToken

    with monkeypatch.context() as patch:
        patch.setattr(sharing, "upload", missing)
        with client(store) as web:
            web.post("/feedback", data={"text": "violet"})
            web.app.state.desktop.messages.wait()

    def slow_lookup(data, **kwargs):
        if not started.is_set():
            started.set()
            release.wait(5)
            raise sharing.MissingToken
        uploads.append(data)

    monkeypatch.setattr(sharing, "upload", slow_lookup)
    monkeypatch.setattr(sharing, "configure", lambda: None)
    with client(store) as web:
        try:
            assert started.wait(2)
            web.post("/sharing/token", follow_redirects=False)
            assert not uploads
        finally:
            release.set()
        web.app.state.desktop.messages.wait()
    assert len(uploads) == 1 and saved(store)[0]["sent_at"]


@pytest.mark.parametrize("trigger", ["token", "new", "scheduled"])
def test_history_automatic_retry_and_delete_only_waiting(mac, monkeypatch, trigger):
    store, owner, uploads = mac
    with client(store) as web:
        service = web.app.state.desktop.messages
        with monkeypatch.context() as patch:
            patch.setattr(sharing, "upload", lambda *a, **kw: sharing.credential())
            patch.setattr(
                sharing,
                "keychain",
                lambda: SimpleNamespace(get_password=lambda *a: None),
            )
            for text in ("older words", "newer words"):
                page = web.post("/feedback", data={"page": "Guide", "text": text}).text
                assert "Saved. It goes to Asad automatically." in page
                assert "token" not in page and "not set up" not in page
                service.wait()
            history = web.get("/settings?section=sharing").text
            assert history.index("newer words") < history.index("older words")
            assert "Waiting" not in history and "Send now" not in history
            older, newer = saved(store)
            url = f"/feedback/{newer['id']}/delete"
            assert url in history and "Delete" in history
            assert "newer words" not in web.post(url).text
        if trigger == "new":
            web.post("/feedback", data={"text": "third message"})
        elif trigger == "token":
            monkeypatch.setattr(sharing, "configure", lambda: None)
            web.post("/sharing/token")
        else:
            delivery = web.app.state.desktop.delivery
            delivery.tick(delivery.next_pass)
        service.wait()
        assert not web.app.state.desktop.sharing.enabled
        assert sorted(json.loads(decrypt(owner, s))["text"] for s in uploads) == (
            ["older words", "third message"] if trigger == "new" else ["older words"]
        )
        sent = web.post(f"/feedback/{older['id']}/delete").text
        assert "older words" in sent and "Send now" not in sent
        assert all(r["sent_at"] for r in saved(store))


def test_demo_preview_and_update_screen(mac):
    store, _, uploads = mac
    with client(store, available=["v1.0.0", "test"]) as web:
        assert 'href="/feedback?page=Update"' in web.get("/").text
        assert "<textarea" in web.get("/feedback?page=Update").text
        assert web.post("/add").status_code == 409
    for mode in ("demo", "preview"):
        with client(store, **{mode: True}) as web:
            form = web.get("/feedback").text
            page = web.post("/feedback", data={"text": "quiet mode"}).text
            if mode == "demo":
                assert "Leave the demo" in form and "Leave the demo" in page
            else:
                assert "<textarea" in form and "Preview only" in page
            web.app.state.desktop.messages.start()
            assert not saved(store) and not uploads


def test_migration_preserves_existing_log_and_receipts(mac):
    store, _, _ = mac
    key = example(store.db)
    ref = reference(store, key)
    with connect(store.db) as db:
        db.execute("DROP TABLE feedback_messages")
    store.prepare()
    assert not saved(store) and reference(store, key) == ref
    with connect(store.db) as db:
        assert db.execute("SELECT raw_text FROM cases").fetchone()[0] == "indigo"


def test_mixed_inbox_counts_only_and_safe_private_display(mac, monkeypatch, capsys):
    store, owner, uploads = mac
    ref = reference(store, example(store.db, "indigo\x1b[2J\r\u202e"))
    example(store.db, "separate label")
    text = "Add Cases \x1b[31m violet\x07\r\x9b\u202e"
    with client(store) as web:
        web.post(
            "/feedback",
            data={
                "page": "Review",
                "text": text,
                "case": ref,
                "attach": "yes",
                "accepted": identifiers(text.replace("\r", "\n"))[0].token,
            },
        )
        web.app.state.desktop.messages.wait()
        batch = web.app.state.desktop.sharing.pending().rows
        uploads.append(
            sharing.seal(
                json.dumps([next(r for r in batch if r["case"] != ref)]).encode()
            )
        )
        # Older encrypted ZIP deliveries still arrive alongside new feedback.
        legacy = io.BytesIO()
        with ZipFile(legacy, "w") as archive:
            archive.writestr("report.json", "{}")
        uploads.append(sharing.seal(legacy.getvalue()))
    uploads.append(uploads[0])
    monkeypatch.setattr(feedback, "incoming", lambda seen: enumerate(uploads))
    for new in (1, 0):
        assert main(["feedback", "pull"], root=owner) == 0
        out = capsys.readouterr().out
        assert f"New messages {new}" in out and f"New problem reports {new}" in out
        assert f"New case versions {new}" in out
        assert "indigo" not in out and "violet" not in out and ref not in out
    with sqlite3.connect(owner / "private/feedback/feedback.sqlite3") as db:
        assert db.execute("SELECT count(*) FROM cases").fetchone()[0] == 1
        assert not db.execute(
            "SELECT 1 FROM cases WHERE reference=?", (ref,)
        ).fetchone()
        assert db.execute("SELECT count(*) FROM messages").fetchone()[0] == 1
    for option in ([], ["--case"]):
        assert main(["feedback", "messages", *option], root=owner) == 0
        out = capsys.readouterr().out
        assert out.count("violet") == 1 and "Case attached" in out
        assert all(
            s in out
            for s in (
                "Review",
                "v0.11.0",
                "Add Cases",
                saved(store)[0]["created_at"][:10],
            )
        )
        assert all(s not in out for s in "\x1b\x07\r\x9b\u202e")
        for s in ("indigo", ref, "stamp", "other"):
            assert (s in out) == bool(option)


def test_receiver_rejects_bad_shapes_types_limits_and_identifiers(
    mac, monkeypatch, capsys
):
    store, owner, uploads = mac
    ref = reference(store, example(store.db))
    with client(store) as web:
        web.post(
            "/feedback",
            data={"page": "Review", "text": "violet", "case": ref, "attach": "yes"},
        )
        web.app.state.desktop.messages.wait()
    msg = json.loads(decrypt(owner, uploads[0]))
    case = msg["attachment"]
    bad = [
        {},
        dict(msg, extra=1),
        {k: v for k, v in msg.items() if k != "attachment"},
        dict(msg, kind="cases"),
        dict(msg, schema=True),
        dict(msg, schema=2),
        dict(msg, id="g" * 32),
        dict(msg, id=3),
        dict(msg, id="a" * 33),
        dict(msg, version="x" * 200),
        dict(msg, created_at="bad date"),
        dict(msg, page="/add?"),
        dict(msg, page="Guide"),
        dict(msg, text=" "),
        dict(msg, text="x" * 2001),
        dict(msg, text=1),
        dict(msg, text="record 33"),
        dict(msg, text="2099-01-02"),
        dict(msg, text="1234567"),
        dict(msg, attachment=[]),
        dict(msg, technical={"error": "Error", "trace": [], "message": "note"}),
        dict(msg, technical={"script": "tracker.js?secret", "line": 1}),
        dict(msg, technical={"error": "Error", "trace": ["giwrvu.web.app:1/file"]}),
        dict(msg, technical=None),
        *(
            dict(msg, attachment=dict(case, **change))
            for change in (
                {"reference": "wrong"},
                {"site": "bad"},
                {"text": "Blue Pebble"},
                {"text": "MRN 345"},
                {"first_reading": {"Done": ["stamp"], "note": "hidden"}},
                {"second_reading": None},
                {"first_reading": {"Done": [1]}},
                {"first_reading": {"Done": ["x" * 500]}},
            )
        ),
    ]
    raw = [json.dumps(item).encode() for item in bad]
    raw.append(b'{"id":"bad",' + json.dumps(msg).encode()[1:])
    monkeypatch.setattr(
        feedback, "incoming", lambda seen: enumerate(map(sharing.seal, raw))
    )
    assert main(["feedback", "pull"], root=owner) == 1
    output = capsys.readouterr()
    assert f"Could not open {len(raw)} deliveries" in output.err
    assert "New messages 0" in output.out and "violet" not in str(output)
    with sqlite3.connect(owner / "private/feedback/feedback.sqlite3") as db:
        for table in ("messages", "cases", "received"):
            assert not db.execute(f"SELECT * FROM {table}").fetchall()
