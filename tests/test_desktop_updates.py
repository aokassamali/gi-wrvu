"""Synthetic release metadata only."""

import io
import json
import tarfile
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest
from fastapi.testclient import TestClient
from test_desktop_web import appdir  # noqa: F401
from test_web import form

from giwrvu.desktop import launch
from giwrvu.desktop.server import session
from giwrvu.desktop.storage import Store
from giwrvu.desktop.updates import activate, candidate, unpack
from giwrvu.desktop.web import Desktop
from giwrvu.intake import connect


def test_check_is_silent_offline_and_only_installs_strict_newer_versions():
    d = {"tag_name": "v0.11.0", "body": "Save your work."}
    assert candidate("v0.9.9", d) == ("v0.11.0", "Save your work.")
    for invalid in (
        dict(d, draft=True),
        dict(d, prerelease=True),
        dict(d, tag_name="../../file"),
        dict(d, tag_name="v0.9.9"),
        {},
    ):
        assert candidate("v0.9.9", invalid) is None


@pytest.mark.parametrize(
    "name", ["../escape", "sub/../../outside", "/absolute", "private/records"]
)
def test_install_does_not_extract_traversal_or_tables(tmp_path, name):
    path = tmp_path / "release.tar.gz"
    with tarfile.open(path, "w:gz") as f:
        info = tarfile.TarInfo("project/" + name)
        info.size = 4
        f.addfile(info, io.BytesIO(b"test"))
    with pytest.raises(ValueError):
        unpack(path, tmp_path / "new")
    assert not (tmp_path / "escape").exists()


@pytest.mark.parametrize(
    "commit", ["f" * n for n in (39, 40, 41, 63, 64, 65)] + ["G" * 40, "A" * 64]
)
def test_release_archive_requires_a_full_git_object_id(tmp_path, commit):
    archive = tmp_path / "release.tar.gz"
    with tarfile.open(archive, "w:gz", pax_headers={"comment": commit}) as package:
        package.addfile(tarfile.TarInfo("project/uv.lock"))
    if commit in ("f" * 40, "f" * 64):
        assert unpack(archive, tmp_path / "new") == commit
    else:
        with pytest.raises(ValueError, match="Missing release identity"):
            unpack(archive, tmp_path / "new")


def test_launch_bundle_uses_local_paths_and_icon():
    from giwrvu.desktop.install import applet, icon

    script = applet("/Users/Example User/Library/Application Support/GI Log")
    assert "on quit" in script and "kill -TERM" in script and "quoted form" in script
    assert icon(64).startswith(b"\x89PNG\r\n")


def test_second_launcher_opens_running_server(tmp_path, monkeypatch):
    opened = []
    listener = Mock()
    listener.getresponse.return_value.status = 303
    connect_local = Mock(return_value=listener)
    monkeypatch.setattr(launch, "HTTPConnection", connect_local)
    (tmp_path / "url").write_text("http://127.0.0.1:8011/")
    monkeypatch.setattr(launch.sys, "argv", ["launch", str(tmp_path), "--reopen"])
    monkeypatch.setattr(launch.os, "umask", lambda _: None)
    monkeypatch.setattr(launch, "browse", opened.append)
    with (tmp_path / "lock").open("a") as lock:
        launch.fcntl.flock(lock, launch.fcntl.LOCK_EX)
        launch.main()
    assert opened == ["http://127.0.0.1:8011/open"]
    assert connect_local.call_args.args == ("127.0.0.1", 8011)
    assert listener.request.call_args.kwargs["headers"] == {"X-GI-Probe": "1"}
    listener.close.assert_called_once()


@pytest.mark.parametrize("reason", ["missing", "offline", "closing", "timeout"])
def test_reopen_waits_for_the_closing_owner(tmp_path, monkeypatch, reason):
    elapsed = 0
    opened, started = [], []
    listener = Mock()
    if reason == "offline":
        listener.request.side_effect = ConnectionRefusedError
    else:
        listener.getresponse.return_value.status = 409
    if reason != "missing":
        (tmp_path / "url").write_text("http://127.0.0.1:8011/")

    def advance(seconds):
        nonlocal elapsed
        elapsed += seconds
        if reason != "timeout" and elapsed >= 1:
            launch.fcntl.flock(lock, launch.fcntl.LOCK_UN)

    monkeypatch.setattr(launch, "HTTPConnection", Mock(return_value=listener))
    monkeypatch.setattr(
        launch, "time", SimpleNamespace(monotonic=lambda: elapsed, sleep=advance)
    )
    monkeypatch.setattr(launch.sys, "argv", ["launch", str(tmp_path)])
    monkeypatch.setattr(launch.os, "umask", lambda _: None)
    monkeypatch.setattr(launch, "browse", opened.append)
    monkeypatch.setattr(launch.Launcher, "run", lambda self: started.append(self.home))
    with (tmp_path / "lock").open("a") as lock:
        launch.fcntl.flock(lock, launch.fcntl.LOCK_EX)
        launch.main()
    assert not opened
    if reason == "timeout":
        assert elapsed == pytest.approx(20) and not started
    else:
        assert 1 <= elapsed < 2 and started == [tmp_path]


def test_launcher_removes_leftover_quit_before_recovery(appdir, monkeypatch):  # noqa: F811
    marker = appdir.home / "ci-quit"
    marker.touch()
    launcher = launch.Launcher(appdir.home)
    monkeypatch.setattr(launch.signal, "signal", lambda *_: None)

    def recover(store):
        assert not marker.exists()
        return False

    monkeypatch.setattr(launch.updates, "recover", recover)
    monkeypatch.setattr(launcher, "installed", lambda: "v0.12.1")
    monkeypatch.setattr(launcher, "server", lambda options: None)
    launcher.run()
    assert not marker.exists()


@pytest.mark.parametrize("startup_offer", [False, True])
def test_running_update_and_failed_recheck_keep_cases(
    appdir,  # noqa: F811
    monkeypatch,
    startup_offer,
):
    home = appdir.home
    old = home / "releases" / "old"
    old.mkdir(parents=True)
    (home / "release.json").replace(old / "release.json")
    activate(home, old)
    (home / "uv-path").write_text("uv")
    with tarfile.open(
        home / "v0.12.0.tar.gz", "w:gz", pax_headers={"comment": "2" * 40}
    ) as archive:
        archive.addfile(tarfile.TarInfo("project/uv.lock"))

    # Use the launcher's actual handoff files and switch. Stand in for the
    # listening socket, environment setup and subprocesses on both platforms.
    def start_server(*args, **kwargs):
        (home / "ready").touch()
        return Mock(returncode=0, poll=lambda: None)

    monkeypatch.setattr(launch.signal, "signal", lambda *_: None)
    monkeypatch.setattr(launch, "socket", MagicMock())
    processes = Mock(Popen=start_server)
    monkeypatch.setattr(launch, "subprocess", processes)
    monkeypatch.setattr(launch.updates, "subprocess", processes)
    latest = home / "latest.json"
    if startup_offer:
        latest.write_text('{"tag_name":"v0.11.1"}')
    versions, cases = [], []

    def browse(url):
        options = json.loads((home / "open.json").read_text())
        assert options["supports_running_updates"] is True
        state = Desktop(Store(home), home / "current", options, lambda: None)
        versions.append(state.info["version"])
        with TestClient(session(state)) as web:
            page = web.get("/")
            if len(versions) == 1:
                if startup_offer:
                    assert page.url.path == "/update"
                    web.post("/desktop/later")
                    state.deferred_on = None  # Next day in the same launcher.
                assert web.post("/add", data=form("token")).is_success
                latest.write_text('{"tag_name":"v0.12.0"}')
            elif len(versions) == 2:
                assert "GI Log is up to date" in page.text
                assert (
                    "You now have v0.12.0. Your cases are unchanged and a backup was saved."
                    in page.text
                )
                assert "GI Log is up to date" not in web.get("/").text
                assert (home / "rollback.json").exists()
                latest.write_text('{"tag_name":"v0.13.0"}')
            with connect(appdir.db) as db:
                cases.append([tuple(row) for row in db.execute("SELECT * FROM cases")])
            if len(versions) == 3:
                assert (
                    "Could not get the update. Nothing was changed. Open GI Log again to retry."
                    in page.text
                )
                return
            assert web.get("/open").url.path == "/update"
            assert web.post("/desktop/update").is_success
            request = json.loads((home / "request.json").read_text())
            assert request["operation"] == "update" and "tag" not in request
            if len(versions) == 2:
                if startup_offer:
                    # The offer disappeared. Compare against the version just installed.
                    latest.write_text('{"tag_name":"v0.12.0"}')
                else:
                    latest.unlink()  # Offline at install time.

    monkeypatch.setattr(launch, "browse", browse)
    launch.Launcher(home).run()
    assert versions == ["v0.11.0", "v0.12.0", "v0.12.0"]
    assert len(cases[0]) == 1 and cases[0] == cases[1] == cases[2]
    assert len(list((home / "backups").glob("update-*.zip"))) == 1
    assert processes.run.call_count == 2
    assert processes.run.call_args.args[0][-1] == "--update"


def test_failed_migration_rolls_back_the_databases_and_release(tmp_path):
    from giwrvu.desktop.updates import begin, recover

    old, new = tmp_path / "releases" / "old", tmp_path / "releases" / "new"
    old.mkdir(parents=True)
    new.mkdir()
    store = Store(tmp_path)
    store.prepare()
    activate(tmp_path, old)
    begin(store, new, store.backup("update"))
    assert (tmp_path / "current").resolve() == new
    with connect(store.db) as db:
        db.execute("UPDATE sites SET name='Wrong migration'")
    assert recover(store)
    with connect(store.db) as db:
        assert db.execute("SELECT name FROM sites").fetchone()[0] == "Local site"
    assert (tmp_path / "current").resolve() == old
    assert not recover(store)
