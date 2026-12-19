"""Exercise two isolated release tags on a clean account. No real log or model."""

import json
import os
import sqlite3
import subprocess
import sys
import time
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlencode
from urllib.request import ProxyHandler, build_opener


def wait_url(home, old=None):
    end = time.monotonic() + 150
    while time.monotonic() < end:
        try:
            url = (home / "url").read_text()
            if url != old and url.startswith("http://127.0.0.1:"):
                return url
        except FileNotFoundError:
            pass
        time.sleep(0.2)
    raise RuntimeError("Local server failed to start or complete an update.")


def exercise(folder):
    home = folder / "Application Support/GI Log"
    fixtures = folder / "fixture tags"
    fixtures.mkdir()
    repo = folder / "isolated"

    def run(*args, **options):
        subprocess.run(args, check=True, **options)

    run("git", "clone", "--no-hardlinks", "--no-checkout", "--quiet", ".", repo)
    for tag in ("v90.0.0", "v90.1.0"):
        run("git", "tag", tag, cwd=repo)
        run(
            "git",
            "archive",
            "--prefix=gi-log/",
            "--format=tar.gz",
            "-o",
            fixtures / (tag + ".tar.gz"),
            tag,
            cwd=repo,
        )
    env = {
        **os.environ,
        "GI_LOG_HOME": str(home),
        "GI_LOG_FIXTURES": str(fixtures),
        "GI_LOG_TAG": "v90.0.0",
    }
    if sys.platform == "darwin":
        # Exercise the new-user bootstrap even on a build image with uv installed.
        env["GI_LOG_BOOTSTRAP_UV"] = "yes"
    run("/bin/bash", "scripts/install.sh", env=env)
    (fixtures / "latest.json").write_text(
        json.dumps({"tag_name": "v90.1.0", "body": "Improved backup controls."})
    )
    app = home / "Applications/GI Log.app"
    mac = sys.platform == "darwin"
    if mac:
        assert Path((home / "uv-path").read_text().strip()) == home / "tools/uv"
        run("/usr/bin/codesign", "--verify", app)
        assert (app / "Contents/Resources/applet.icns").stat().st_size > 0
        run(home / "current/runtime/llama-b13132/llama-server", "--version")
    process = subprocess.Popen(
        [app / "Contents/MacOS/applet" if mac else home / "launch"], env=env
    )
    try:
        url = wait_url(home)
        client = build_opener(ProxyHandler({}))

        def page(route="", **fields):
            body = urlencode(fields).encode() if fields else None
            with client.open(url + route, body, timeout=30) as response:
                return response.read().decode()

        assert "Improved backup controls" in page()
        page("desktop/update", choice="yes")
        url = wait_url(home, url)
        assert "Welcome" in page()
        assert "v90.1.0" in page("settings")
        if mac:
            run(home / "current/runtime/llama-b13132/llama-server", "--version")
        print("Updated on", sys.platform, flush=True)
        page("desktop/backup", choice="now")
        backup = next((home / "backups").glob("manual-*.zip"))
        db = home / "data/giwrvu.sqlite3"
        with closing(sqlite3.connect(db)) as conn, conn:
            conn.execute("UPDATE sites SET name='Changed after backup'")
        page("desktop/restore", file=backup.name)
        url = wait_url(home, url)
        assert "restored" in page()
        with closing(sqlite3.connect(db)) as conn:
            assert conn.execute("SELECT name FROM sites").fetchone()[0] == "Local site"
        page("desktop/preferences", precision="month", site="Practice room")
        url = wait_url(home, url)
        assert "Review each card" in page()
        page("desktop/rollback", choice="yes")
        url = wait_url(home, url)
        assert "v90.0.0" in page("settings")
        with closing(sqlite3.connect(db)) as conn:
            assert conn.execute("SELECT name FROM sites").fetchone()[0] == "Local site"
        print("Wizard restart and rollback passed.", flush=True)
        page("desktop/demo", choice="demo")
        url = wait_url(home, url)
        assert "Synthetic examples" in page()
        print(
            "Home, backup, restore and demo passed. Skipping full model inference in CI. No model weights on runners.",
            flush=True,
        )
    finally:
        if mac:
            (home / "ci-quit").touch()
        else:
            process.terminate()
        process.wait(timeout=30)
        for _ in range(80):
            if not (home / "url").exists():
                break
            time.sleep(0.25)
        assert not (home / "url").exists(), "Quitting the app must stop its server"


if __name__ == "__main__":
    with TemporaryDirectory() as temp:
        exercise(Path(temp).resolve())
