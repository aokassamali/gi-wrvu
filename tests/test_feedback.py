"""Synthetic feedback from a temporary log to a memory-only GitHub stand-in."""

import base64
import io
import json
import os
import sqlite3
import subprocess
from datetime import UTC, datetime, timedelta
from zipfile import ZipFile

import pytest
from nacl.public import SealedBox
from test_desktop_web import appdir, client  # noqa: F401
from test_reader_labels import add, project, work  # noqa: F401

from giwrvu import feedback, labels
from giwrvu.cli import main
from giwrvu.desktop import sharing
from giwrvu.intake import connect


@pytest.fixture
def channel(tmp_path, monkeypatch):
    owner = tmp_path / "owner"
    owner.mkdir()
    pin = tmp_path / "recipient.pub"
    feedback.keygen(owner, pin)
    key = owner / "private/feedback/recipient.key"
    assert key.stat().st_mode & 0o077 == 0
    with pytest.raises(FileExistsError):
        feedback.keygen(owner, pin)
    monkeypatch.setattr(sharing, "RECIPIENT", pin)
    uploads = []
    monkeypatch.setattr(sharing, "upload", lambda data, **kwargs: uploads.append(data))
    return owner, uploads


def decrypt(owner, sealed):
    return SealedBox(feedback.read_key(owner)).decrypt(sealed)


def example(db, text="indigo", status="confirmed"):
    with connect(db) as connection:
        key = connection.execute(
            """INSERT INTO cases (service_date,site_id,family,raw_text,note,status,
            flag_level,release,credit_mode) VALUES ('2099-02-03',1,'colon',?,
            'hidden-comment',?,'clear','SAMPLE','full')""",
            (text, status),
        ).lastrowid
        connection.execute(
            """INSERT INTO case_readings (case_id,first_reading,matcher_version,
            personal_matches,holdout,alias_from_holdout,second_reading,final_actions,
            outcome,reader_state) VALUES (?,?,?, ?,1,1,?,?,'answered_disagreement','disagreed')""",
            (
                key,
                '{"Done":["stamp"]}',
                "a" * 64,
                '[["colon",0,6,"stamp",1]]',
                '{"Done":["other"]}',
                '[{"action_id":"stamp","source":"read"}]',
            ),
        )
    return key


def test_review_reminder_uses_success_receipts_and_actual_queue(
    appdir,  # noqa: F811
    channel,
    monkeypatch,
):
    def offline(*args, **kwargs):
        raise OSError

    delivered = sharing.upload
    monkeypatch.setattr(sharing, "upload", offline)
    now = datetime.now(UTC)
    old = now - timedelta(days=14)
    marker = "No cases shared in 14 days"
    with client(appdir) as web:
        service = web.app.state.desktop.sharing
        example(appdir.db, "record 12345678")
        example(appdir.db, status="draft")
        example(appdir.db, status="review_later")
        service.choose(True)
        service.wait()
        os.utime(service.consent, (old.timestamp(),) * 2)
        assert marker not in web.get("/review").text
        key = example(appdir.db)
        assert marker not in web.get("/add").text + web.get("/settings").text
        page = web.get("/review").text
        assert page.count(marker) == 1 and 'href="/settings#sharing"' in page
        service.choose(True)
        service.wait()
        assert (
            service.failed
            and marker in web.get("/review", headers={"HX-Request": "true"}).text
        )
        service.choose(False)
        assert marker not in web.get("/review").text
        service.choose(True)
        service.wait()
        assert marker not in web.get("/review").text
        os.utime(service.consent, (old.timestamp(),) * 2)
        monkeypatch.setattr(sharing, "upload", delivered)
        service.start()
        service.wait()
        assert marker not in web.get("/review").text
        example(appdir.db, "violet")
        assert marker not in web.get("/review").text
        with connect(appdir.db) as db:
            receipt = db.execute(
                "SELECT sent_at FROM feedback_receipts WHERE case_id=?", (key,)
            ).fetchone()
            assert datetime.fromisoformat(receipt[0]) >= now
            db.execute(
                "UPDATE feedback_receipts SET sent_at=? WHERE case_id=?",
                (old.isoformat(), key),
            )
        assert marker in web.get("/review").text
        with connect(appdir.db) as db:
            db.execute(
                "UPDATE feedback_receipts SET sent_at=? WHERE case_id=?",
                ((old + timedelta(hours=1)).isoformat(), key),
            )
        assert marker not in web.get("/review").text
        with connect(appdir.db) as db:
            db.execute(
                "UPDATE feedback_receipts SET sent_at=NULL WHERE case_id=?", (key,)
            )
        # A pre-upgrade send has a receipt and a saved local display time.
        assert marker not in web.get("/review").text
        with connect(appdir.db) as db:
            db.execute("UPDATE feedback_receipts SET sent_version=NULL")
        assert marker in web.get("/review").text
    for mode in ("demo", "preview"):
        with client(appdir, **{mode: True}) as web:
            assert marker not in web.get("/review").text


def test_consent_scan_preview_round_trip_edit_and_pull(
    appdir,  # noqa: F811
    channel,
    monkeypatch,
    capsys,
):
    owner, uploads = channel
    key = example(appdir.db)
    example(appdir.db, "record 12345678")
    example(appdir.db, status="draft")
    example(appdir.db, status="review_later")
    with client(appdir) as web:
        service = web.app.state.desktop.sharing
        service.wait()
        assert not uploads
        page = web.get("/settings").text
        assert "Sharing is off" in page and "Held back" in page
        assert "indigo" not in page
        pending = service.pending()
        assert pending.held == 1 and len(pending.rows) == 1
        assert "indigo" in web.get("/sharing/preview").text
        assert "12345678" not in web.get("/sharing/preview").text
        assert web.post("/sharing/consent").status_code == 400
        web.post("/sharing/consent", data={"choice": "on"})
        service.wait()
        assert len(uploads) == 1 and not service.pending().rows
        assert b"indigo" not in uploads[0] and b"stamp" not in uploads[0]
        clear = decrypt(owner, uploads[0])
        assert json.loads(clear) == {
            "kind": "sharing",
            "schema": 1,
            "cases": pending.rows,
            "usage": [],
        }
        for bad in (b"hidden-comment", b"2099", b"12345678", b"Local site"):
            assert bad not in clear
        row = pending.rows[0]
        assert set(row) == {*labels.EXPORT_FIELDS, "case", "version", "saved_phrases"}
        assert row["holdout"] and row["alias_from_holdout"]
        assert row["saved_phrases"][0]["phrase"] == "indigo"
        assert row["tier"] == "gold"
        assert str(key) != row["case"]
    with client(appdir) as web:
        web.app.state.desktop.sharing.wait()
        assert len(uploads) == 1
        web.post("/sharing/consent", data={"choice": "pause"})
        with connect(appdir.db) as db:
            db.execute(
                "UPDATE cases SET raw_text='indigo again',revision=revision+1 WHERE case_id=?",
                (key,),
            )
    with client(appdir) as web:
        web.app.state.desktop.sharing.wait()
        assert len(uploads) == 1
        web.post("/sharing/consent", data={"choice": "on"})
        web.app.state.desktop.sharing.wait()
        (edited,) = json.loads(decrypt(owner, uploads[1]))["cases"]
        assert row["case"] == edited["case"] and row["version"] != edited["version"]
    legacy = sharing.seal(json.dumps(pending.rows).encode())
    monkeypatch.setattr(
        feedback, "incoming", lambda seen: enumerate([legacy, *uploads, uploads[0]])
    )
    assert main(["feedback", "pull"], root=owner) == 0
    out = capsys.readouterr().out
    assert "answered_disagreement 2" in out and "gold 2" in out
    assert "holdout 2" in out and "first 2" in out
    assert out.count("indigo") == 1 and "indigo again" not in out
    assert main(["feedback", "pull"], root=owner) == 0
    out = capsys.readouterr().out
    assert "New case versions 0" in out and "indigo" not in out
    with sqlite3.connect(owner / "private/feedback/feedback.sqlite3") as db:
        assert db.execute("SELECT count(*) FROM cases").fetchone()[0] == 2


def test_offline_and_failed_token_retry_on_next_open(
    appdir,  # noqa: F811
    channel,
    monkeypatch,
    caplog,
    capsys,
):
    example(appdir.db)
    _, uploads = channel
    secret = "not-a-real-credential"

    def offline(_, **kwargs):
        raise OSError(secret)

    with monkeypatch.context() as m:
        m.setattr(sharing, "upload", offline)
        with client(appdir) as web:
            web.post("/sharing/consent", data={"choice": "on"})
            web.app.state.desktop.sharing.wait()
            page = web.get("/settings").text
            assert "Sharing is paused" in page and secret not in page
            assert len(web.app.state.desktop.sharing.pending().rows) == 1
            zip_data = web.post("/desktop/report").content
            with ZipFile(io.BytesIO(zip_data)) as archive:
                assert all(
                    secret.encode() not in archive.read(n) for n in archive.namelist()
                )
    assert secret not in caplog.text + str(capsys.readouterr())
    assert all(
        secret.encode() not in p.read_bytes()
        for p in appdir.home.rglob("*")
        if p.is_file()
    )
    with client(appdir) as web:
        web.app.state.desktop.sharing.wait()
        assert len(uploads) == 1
        assert "Sharing is paused" not in web.get("/settings").text
        assert "Last sent" in web.get("/settings").text


def test_send_report_separate_consent_and_unchanged_zip(appdir, channel, monkeypatch):  # noqa: F811
    owner, uploads = channel
    example(appdir.db)
    with client(appdir) as web:
        page = web.post(
            "/desktop/report", data={"send": "yes", "comment": "The page is blank"}
        )
        assert "sent" in page.text
        assert not web.app.state.desktop.sharing.enabled
        assert len(uploads) == 1
        data = decrypt(owner, uploads[0])
        with ZipFile(io.BytesIO(data)) as archive:
            assert set(archive.namelist()) == {"report.json", "events.json"}
            assert (
                json.loads(archive.read("report.json"))["description"]
                == "The page is blank"
            )
        assert b"indigo" not in data and b"hidden-comment" not in data
        web.post("/desktop/report", data={"send": "yes", "comment": "indigo"})
        assert len(uploads) == 1
    monkeypatch.setattr(feedback, "incoming", lambda seen: enumerate(uploads))
    assert main(["feedback", "pull"], root=owner) == 0
    (report,) = (owner / "private/feedback").glob("*.zip")
    assert report.read_bytes() == data


def test_upload_private_only_no_redirects(monkeypatch):
    calls = []

    def api(method, path, token, body=None):
        calls.append((method, path, token, body))
        if method == "GET":
            return {"full_name": sharing.REPOSITORY, "private": private}
        return {}

    monkeypatch.setattr(sharing, "api", api)
    monkeypatch.setattr(sharing, "credential", lambda: "fake")
    private = False
    with pytest.raises(ValueError):
        sharing.upload(b"cipher")
    assert len(calls) == 1
    private = True
    sharing.upload(b"cipher")
    method, path, secret, body = calls[-1]
    assert method == "PUT" and path.startswith("/contents/incoming/")
    assert secret == "fake" and base64.b64decode(body["content"]) == b"cipher"


def test_unconfirmed_and_confirmed_csv_from_settings(work, monkeypatch):  # noqa: F811
    monkeypatch.setenv("GI_LOG_FIXTURES", "yes")
    from fastapi.testclient import TestClient

    from giwrvu.web.app import create_app

    key = add(work)
    work.change(key, "confirm")
    add(work, "indigo")
    with TestClient(create_app(work.database, root=work.database.parent)) as web:
        assert "Give feedback" not in web.get("/add").text
        assert web.post("/feedback", data={"text": "demo"}).status_code == 404
        response = web.post("/settings/export-labels")
        assert response.status_code == 200
        assert "attachment" in response.headers["content-disposition"]
        path = work.database.parent / "reference.csv"
        with connect(work.database) as db:
            labels.export(db, path)
        assert response.content == path.read_bytes()


def test_key_tripwire_rejects_renamed_key_without_echoing_it(tmp_path, channel):
    from giwrvu.settings import PROJECT_ROOT

    owner, _ = channel
    repo = tmp_path / "repo"
    subprocess.run(["git", "init", "-q", repo], check=True)
    path = repo / "renamed.txt"
    path.write_bytes((owner / "private/feedback/recipient.key").read_bytes())
    subprocess.run(["git", "add", "renamed.txt"], cwd=repo, check=True)
    run = subprocess.run(
        ["python", PROJECT_ROOT / "scripts/check_keys.py"],
        cwd=repo,
        check=False,
        capture_output=True,
    )
    assert run.returncode == 1 and b"private key" in run.stderr
    assert path.read_bytes().splitlines()[1] not in run.stderr + run.stdout


def test_public_pin_is_installed():
    assert len(bytes(sharing.recipient())) == 32


def test_token_enters_only_via_hidden_mac_prompt(monkeypatch, caplog, capsys):
    from subprocess import CompletedProcess
    from types import SimpleNamespace

    secret = "github_pat_" + "x" * 20
    saved = {}

    def prompt(args, **kw):
        assert "hidden answer" in args[-1] and secret not in repr(args)
        assert kw["capture_output"] and "env" not in kw
        return CompletedProcess(args, 0, secret + "\n")

    monkeypatch.setattr(sharing.subprocess, "run", prompt)
    monkeypatch.setattr(
        sharing,
        "keychain",
        lambda: SimpleNamespace(
            set_password=lambda service, user, value: saved.update(
                {(service, user): value}
            ),
            get_password=lambda service, user: saved[(service, user)],
        ),
    )
    sharing.configure()
    assert sharing.credential() == secret
    assert secret not in caplog.text + str(capsys.readouterr())


@pytest.mark.parametrize("cancel", ["pause", "reopen"])
def test_work_continues_and_last_minute_cancellation(appdir, monkeypatch, cancel):  # noqa: F811
    from threading import Event

    example(appdir.db)
    started, done = Event(), Event()
    calls = []

    def blocked(method, path, token, body=None):
        calls.append(method)
        started.set()
        assert done.wait(5)
        return {"private": True, "full_name": sharing.REPOSITORY}

    monkeypatch.setattr(sharing, "api", blocked)
    monkeypatch.setattr(sharing, "credential", lambda: "fake")
    with client(appdir) as web:
        web.post("/sharing/consent", data={"choice": "on"}, follow_redirects=False)
        try:
            assert started.wait(2)
            assert web.get("/add").is_success
            if cancel == "pause":
                web.post("/sharing/consent", data={"choice": "pause"})
            else:
                with connect(appdir.db) as db:
                    db.execute("UPDATE cases SET status='draft',revision=revision+1")
        finally:
            done.set()
        web.app.state.desktop.sharing.wait()
    assert calls == ["GET"]


def mock_inbox(monkeypatch, sha, sealed):
    downloads = []
    blob = {
        "encoding": "base64",
        "sha": sha,
        "content": base64.b64encode(sealed).decode(),
    }

    def incoming(path):
        if not path:
            return {
                "full_name": sharing.REPOSITORY,
                "private": True,
                "size": 3,
                "default_branch": "main",
            }
        if path == "/git/trees/main?recursive=1":
            return {
                "truncated": False,
                "tree": [
                    {"type": "blob", "path": "README.md"},
                    {"type": "blob", "path": "incoming/../../ignore.sealed"},
                    {
                        "type": "blob",
                        "path": "incoming/" + "a" * 32 + ".sealed",
                        "sha": sha,
                        "size": len(sealed),
                    },
                ],
            }
        assert path == "/git/blobs/" + sha
        downloads.append(sha)
        return blob

    monkeypatch.setattr(feedback, "github", incoming)
    return downloads, blob


@pytest.mark.parametrize("length,first", [(40, "pull"), (64, "check")])
def test_pull_only_reads_expected_sealed_files_and_rejects_tampering(
    channel, monkeypatch, capsys, length, first
):
    owner, _ = channel
    sha = "a" * length
    report = io.BytesIO()
    with ZipFile(report, "w") as archive:
        archive.writestr("report.json", "{}")
    sealed = sharing.seal(report.getvalue())
    downloads, blob = mock_inbox(monkeypatch, sha, sealed)
    monkeypatch.setattr(feedback.feedback_check, "notify", lambda _: True)
    assert list(feedback.incoming({sha})) == []
    original = blob["content"]
    blob["content"] = base64.b64encode(sealed[:-1] + bytes([sealed[-1] ^ 1])).decode()
    assert main(["feedback", "pull"], root=owner) == 1
    assert "Kept for retry" in capsys.readouterr().err
    blob["content"] = original
    downloads.clear()
    for task, count in [(first, 1), ("check", 0), ("pull", 0)]:
        assert main(["feedback", task], root=owner) == 0
        assert f"New problem reports {count}" in capsys.readouterr().out
    assert downloads == [sha]
    with feedback.inbox(feedback.directory(owner)) as db:
        assert db.execute("SELECT sha FROM received").fetchall() == [(sha,)]


@pytest.mark.parametrize(
    "sha",
    ["a" * n for n in (0, 39, 41, 52, 63, 65)] + ["A" * 40, "g" * 64, "0" * 40 + "\n"],
)
def test_invalid_object_id_blocks_download(channel, monkeypatch, capsys, sha):
    owner, _ = channel
    downloads, _ = mock_inbox(monkeypatch, sha, sharing.seal(b"[]"))
    assert main(["feedback", "pull"], root=owner) == 1
    assert not downloads
    assert "delivery" in capsys.readouterr().err.lower()


@pytest.mark.parametrize(
    "step", ["private key", "GitHub login", "repository", "delivery"]
)
def test_pull_names_only_the_failed_step(channel, monkeypatch, capsys, step):
    owner, _ = channel
    secret = "local-error-detail"

    def fail(*args, **kwargs):
        if step == "GitHub login":
            raise subprocess.CalledProcessError(4, secret, stderr=secret)
        raise OSError(secret)

    if step == "private key":
        monkeypatch.setattr(feedback, "read_key", fail)
    elif step == "delivery":
        _, blob = mock_inbox(monkeypatch, "b" * 40, sharing.seal(b"[]"))
        blob["sha"] = secret
    else:
        monkeypatch.setattr(feedback, "github", fail)
    assert main(["feedback", "pull"], root=owner) == 1
    output = capsys.readouterr()
    assert secret not in output.err + output.out
    for name in ("private key", "GitHub login", "repository", "delivery"):
        assert (name in output.err) == (name == step)


@pytest.mark.parametrize("status,step", [(401, "GitHub login"), (404, "repository")])
def test_github_error_status_is_reported_without_response_text(
    channel, monkeypatch, capsys, status, step
):
    owner, _ = channel

    def fail(*args, **kwargs):
        output = json.dumps({"message": "hidden-detail", "status": str(status)})
        raise subprocess.CalledProcessError(
            1, "gh", output=output, stderr="hidden-detail"
        )

    monkeypatch.setattr(subprocess, "run", fail)
    assert main(["feedback", "check"], root=owner) == 1
    output = capsys.readouterr()
    assert step in output.err
    assert "hidden-detail" not in output.err + output.out


def test_inbox_setup_failure_is_separate_from_github(channel, monkeypatch, capsys):
    owner, _ = channel

    def fail(folder):
        raise OSError("local-error-detail")

    monkeypatch.setattr(feedback, "inbox", fail)
    assert main(["feedback", "pull"], root=owner) == 1
    output = capsys.readouterr()
    assert "local inbox" in output.err and "GitHub" not in output.err
    assert "local-error-detail" not in output.err + output.out


def test_newly_remembered_phrase_and_legacy_marker(work):  # noqa: F811
    from types import SimpleNamespace

    key = add(work, "token | indigo")
    work.change(key, "add", action="stamp")
    work.change(key, "written", action="stamp", decision="yes")
    work.change(key, "remember_phrase", action="stamp", phrase="indigo")
    store = SimpleNamespace(db=work.database, home=work.database.parent)
    service = sharing.Sharing(store)
    with connect(work.database) as db:
        db.execute("UPDATE cases SET status='confirmed'")
        db.execute(
            "INSERT INTO personal_aliases(context,phrase,action_id,from_holdout) VALUES ('colon','unrelated','stamp',0)"
        )
    assert [r["phrase"] for r in service.pending().rows[0]["saved_phrases"]] == [
        "indigo"
    ]
    with connect(work.database) as db:
        db.execute(
            "UPDATE cases SET review_state=?",
            (json.dumps({"remembered": {"stamp": True}}),),
        )
    assert [r["phrase"] for r in service.pending().rows[0]["saved_phrases"]] == [
        "indigo"
    ]


def test_keychain_backend_on_mac(monkeypatch):
    import sys

    monkeypatch.delenv("GI_LOG_FIXTURES", raising=False)
    if sys.platform == "darwin":
        # Construct the native backend. No Keychain item is read or written.
        assert sharing.keychain().__class__.__module__.startswith(
            "keyring.backends.macOS"
        )
    else:
        with pytest.raises(ValueError):
            sharing.keychain()
