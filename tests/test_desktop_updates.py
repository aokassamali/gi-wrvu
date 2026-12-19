"""Synthetic release metadata only."""

import io
import tarfile

import pytest

from giwrvu.desktop.updates import candidate, unpack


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


def test_launch_bundle_uses_local_paths_and_icon():
    from giwrvu.desktop.install import applet, icon

    script = applet("/Users/Example User/Library/Application Support/GI Log")
    assert "on quit" in script and "kill -TERM" in script and "quoted form" in script
    assert icon(64).startswith(b"\x89PNG\r\n")


def test_failed_migration_rolls_back_the_databases_and_release(tmp_path):
    from giwrvu.desktop.storage import Store
    from giwrvu.desktop.updates import activate, begin, recover
    from giwrvu.intake import connect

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
