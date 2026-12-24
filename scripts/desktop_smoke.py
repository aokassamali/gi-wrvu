"""Install the documented release and rehearse an update without a real log or model."""

import csv
import json
import os
import re
import sqlite3
import subprocess
import sys
import time
from contextlib import closing
from datetime import UTC, datetime
from html import unescape
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.error import HTTPError
from urllib.parse import urlencode, urljoin, urlsplit
from urllib.request import ProxyHandler, build_opener


def wait_url(home, process, old=None):
    end = time.monotonic() + 150
    while time.monotonic() < end:
        if (code := process.poll()) is not None:
            raise RuntimeError(
                f"GI Log starter exited with code {code} before startup completed."
            )
        try:
            url = (home / "url").read_text()
            if url != old and url.startswith("http://127.0.0.1:"):
                return url
        except FileNotFoundError:
            pass
        time.sleep(0.2)
    raise RuntimeError("Local server failed to start or complete an update.")


def switch_target(html):
    match = re.search(
        r'<meta http-equiv="refresh" content="0;url=(http://127\.0\.0\.1:[0-9]+/[^"]*)"',
        html,
    )
    assert match, "Expected a local address on the demo switch page"
    return unescape(match[1])


def launcher_running(home):
    command = os.fsencode(f"-m giwrvu.desktop.launch {home}")
    return command in subprocess.check_output(["ps", "-axww", "-o", "command="])


def wait_for_exit(home, process):
    end = time.monotonic() + 30
    code = process.wait(timeout=30)
    # The Mac applet may exit while its launcher is still stopping the server.
    while (home / "url").exists() or launcher_running(home):
        if time.monotonic() >= end:
            raise RuntimeError("Quit left the launcher or its server address behind.")
        time.sleep(0.2)
    return code


def exercise(folder):
    home = folder / "Application Support/GI Log"
    fixtures = folder / "fixture tags"
    fixtures.mkdir()

    def run(*args, **options):
        subprocess.run(args, check=True, **options)

    # Leave the installer's version override unset. A stale default must fail.
    (version,) = re.findall(
        r"https://raw\.githubusercontent\.com/aokassamali/gi-wrvu/(v\d+\.\d+\.\d+)/scripts/install\.sh",
        Path("docs/INSTALL.md").read_text(encoding="utf-8"),
    )
    ref = os.environ.get("GITHUB_REF", "")
    if ref.startswith("refs/tags/v"):
        assert ref == f"refs/tags/{version}", "Install guide and pushed tag differ"
    commit = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    archive = fixtures / f"{version}.tar.gz"
    run("git", "archive", "--prefix=gi-log/", "--format=tar.gz", "-o", archive, "HEAD")
    # The update fixture uses the same source under a later version.
    (fixtures / "v90.1.0.tar.gz").hardlink_to(archive)
    env = {
        **os.environ,
        "GI_LOG_HOME": str(home),
        "GI_LOG_FIXTURES": str(fixtures),
    }
    env.pop("GI_LOG_TAG", None)
    if sys.platform == "darwin":
        # Exercise the new-user bootstrap even on a build image with uv installed.
        env["GI_LOG_BOOTSTRAP_UV"] = "yes"
    run("/bin/bash", "scripts/install.sh", env=env)
    assert json.loads((home / "current/release.json").read_text()) == {
        "version": version,
        "commit": commit,
    }
    print(f"Installed {version} at {commit}", flush=True)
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
    starter = app / "Contents/MacOS/applet" if mac else home / "launch"
    process = subprocess.Popen([starter], env=env)
    try:
        url = wait_url(home, process)
        client = build_opener(ProxyHandler({}))

        def page(route="", *, post=False, **fields):
            target = urljoin(url, route)
            body = urlencode(fields).encode() if post or fields else None
            try:
                response = client.open(target, body, timeout=30)
            except HTTPError as exc:
                raise RuntimeError(f"{route or '/'} returned HTTP {exc.code}") from exc
            with response:
                html = response.read().decode()
                assert response.status == 200 and 'id="crash"' not in html, route
                if route and body is None:
                    assert response.geturl() == target, f"Redirected from {route}"
                return html

        def quit_app():
            assert launcher_running(home), "Could not identify the running launcher"
            closed = page("desktop/quit", post=True)
            assert "GI Log is closed." in closed
            code = wait_for_exit(home, process)
            assert code == 0, f"GI Log starter exited with code {code} on Quit"
            with closing(sqlite3.connect(home / "logs/usage.sqlite3")) as conn:
                error = conn.execute(
                    """SELECT 1 FROM events WHERE json_extract(payload,'$.event')='app_error'
                       AND json_extract(payload,'$.page')='Server'"""
                ).fetchone()
                assert not error, "Quit recorded a server error"

        assert "Improved backup controls" in page()
        page("desktop/update", choice="yes")
        url = wait_url(home, process, url)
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
        url = wait_url(home, process, url)
        assert "restored" in page()
        with closing(sqlite3.connect(db)) as conn:
            assert conn.execute("SELECT name FROM sites").fetchone()[0] == "Local site"
        print("Backup and restore passed.", flush=True)
        page("desktop/preferences", precision="month", site="Practice room")
        url = wait_url(home, process, url)
        assert "Review each card" in page()
        print("Setup restarted with saved preferences.", flush=True)
        page("desktop/rollback", choice="yes")
        url = wait_url(home, process, url)
        assert version in page("settings")
        with closing(sqlite3.connect(db)) as conn:
            site_id, name = conn.execute("SELECT site_id, name FROM sites").fetchone()
            assert name == "Local site"
        print("Rollback restored the original log.", flush=True)

        demo_url = switch_target(page("desktop/demo", return_to="/setup"))
        assert urlsplit(demo_url).port != urlsplit(url).port
        demo = page(demo_url)
        assert "Made-up cases" in demo and "Practice values" in demo
        assert demo.count('name="open-case"') == 10
        assert demo.count('name="open-case" open') == 1
        assert (home / "url").read_text() == url
        assert "Local site" in page("add")
        print("Demo and original log are both open.", flush=True)
        back = switch_target(page(urljoin(demo_url, "/desktop/demo"), post=True))
        assert back == url + "setup" and "Welcome" in page(back)
        assert (home / "url").read_text() == url
        print("Returned to the original log.", flush=True)

        with (home / "current/sample/demo_cases.csv").open(
            encoding="utf-8", newline=""
        ) as f:
            sample = next(row for row in csv.DictReader(f) if row["context"] == "egd")
        day = datetime.now(UTC).astimezone().date().isoformat()
        review = page(
            "add",
            action="save",
            text=sample["text"],
            context=sample["context"],
            site_id=site_id,
            service_date=day,
        )
        confirm = re.search(
            r'action="/(review/\d+/confirm)"[^>]*>\s*<input [^>]*name="revision" value="(\d+)"',
            review,
        )
        assert confirm, "Expected a Confirm form for the sample draft"
        page(confirm[1], revision=confirm[2])
        with closing(sqlite3.connect(db)) as conn:
            assert conn.execute(
                "SELECT service_date, status FROM cases"
            ).fetchall() == [(day, "confirmed")]
        print("Saved and confirmed a sample case with its full date.", flush=True)
        page("summary")
        page("summary/pay")
        print("Summary and Pay opened.", flush=True)
        for section in (
            "contract",
            "coding",
            "sharing",
            "backups",
            "medicare",
            "advanced",
        ):
            page(f"settings?section={section}")
        print("All six Settings pages opened.", flush=True)

        quit_app()
        print("Quit stopped the app and launcher.", flush=True)
        process = subprocess.Popen([starter], env=env)
        url = wait_url(home, process)
        assert "Improved backup controls" in page()
        page("desktop/later", post=True)
        assert 'data-group="confirmed"' in page("review")
        assert not (home / "ci-quit").exists()
        print("Reopened the log with its confirmed case.", flush=True)
        quit_app()
        print("Second Quit passed.", flush=True)
    finally:
        if process.poll() is None:
            if mac:
                (home / "ci-quit").touch()
            else:
                process.terminate()
            wait_for_exit(home, process)


if __name__ == "__main__":
    with TemporaryDirectory() as temp:
        exercise(Path(temp).resolve())
