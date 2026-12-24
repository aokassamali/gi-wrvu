"""One foreground owner for browser sessions, orderly shutdown and recovery."""

import fcntl
import json
import os
import re
import signal
import socket
import subprocess
import sys
import time
from contextlib import suppress
from http.client import HTTPConnection, HTTPException
from pathlib import Path
from threading import Thread

from giwrvu.desktop import updates
from giwrvu.desktop.storage import Store, atomic
from giwrvu.desktop.support import log
from giwrvu.desktop.usage import UsageLog
from giwrvu.intake import connect

ROLLBACK = "The update could not finish. Your previous version and data are back."
UPDATED = "GI Log was updated. A backup was saved."
CHECK_TIMEOUT = 3.5


def browse(url):
    if sys.platform == "darwin" and not os.environ.get("GI_LOG_FIXTURES"):
        subprocess.Popen(["/usr/bin/open", url])


def release_fixtures():
    path = os.environ.get("GI_LOG_FIXTURES")
    return Path(path) if path else None


class ReleaseCheck:
    """Share one deadline across callers, even if the network outlives it."""

    def __init__(self, installed, fixtures, usage=None):
        self.result = None
        self.succeeded = False
        self.deadline = time.monotonic() + CHECK_TIMEOUT

        def read():
            try:
                offer = updates.available(installed, fixtures)
            except Exception as exc:  # noqa: BLE001 - an offline launch must still work
                if usage:
                    usage.error("Update", exc)
                return
            if time.monotonic() <= self.deadline:
                self.result = offer
                self.succeeded = True
            elif usage:
                usage.error("Update", TimeoutError())

        self.thread = Thread(target=read, daemon=True)
        self.thread.start()

    def wait(self):
        self.thread.join(max(0, self.deadline - time.monotonic()))
        return self.result


def check(installed, fixtures, usage=None):
    return ReleaseCheck(installed, fixtures, usage).wait()


class Launcher:
    def __init__(self, home):
        self.home = home
        self.store = Store(home)
        self.stopped = False
        self.process = None
        self.ready = home / "ready"
        self.request = home / "request.json"
        self.fixtures = release_fixtures()
        self.in_server = False
        self.demo = False

    def installed(self):
        return json.loads((self.home / "current/release.json").read_text())["version"]

    def stop(self, *_):
        self.stopped = True
        if self.process and self.process.poll() is None:
            self.process.terminate()

    def server(self, options):
        """Do not mark an update complete until the new process has served its home page."""
        home = self.home
        self.ready.unlink(missing_ok=True)
        self.request.unlink(missing_ok=True)
        (home / "server-reported").unlink(missing_ok=True)
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        url = f"http://127.0.0.1:{port}/"
        atomic(home / "open.json", json.dumps(options))
        self.process = subprocess.Popen(
            [
                home / "current/.venv/bin/python",
                "-I",
                "-m",
                "giwrvu.desktop.server",
                home,
                str(port),
            ],
            cwd=home,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        start = time.monotonic()
        while self.process.poll() is None and time.monotonic() - start < 90:
            if self.ready.exists():
                marker = home / "pending.json"
                if marker.exists():
                    marker.replace(home / "rollback.json")
                    self.store.usage.outcome("update")
                atomic(home / "url", url)
                browse(url)
                self.process.wait()
                (home / "url").unlink(missing_ok=True)
                if (
                    self.request.exists()
                    and not self.stopped
                    and self.process.returncode == 0
                ):
                    return json.loads(self.request.read_text())
                if not self.stopped:
                    if self.process.returncode:
                        raise RuntimeError("GI Log stopped.")
                    # A deliberate Quit leaves an empty request. A clean
                    # process exit without a request is still unexpected.
                    if not self.demo:
                        self.store.usage.error("Server", RuntimeError())
                return None
            time.sleep(0.1)
        if self.process.poll() is None:
            self.process.terminate()
            self.process.wait(timeout=10)
        raise RuntimeError("Unable to open the new version.")

    def update(self, tag):
        backup = self.store.backup("update")
        folder = updates.fetch(self.home, tag, self.fixtures)
        # Run release-specific preflight while the old store is still untouched.
        subprocess.run(
            [
                folder / ".venv/bin/python",
                "-I",
                "-m",
                "giwrvu.desktop.install",
                self.home,
                folder,
                "--update",
            ],
            cwd=folder,
            check=True,
            timeout=1200,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        updates.begin(self.store, folder, backup)
        log(self.store, "update")

    def run(self):
        try:
            self._run()
        except Exception as exc:
            if not self.stopped and not self.demo:
                with suppress(OSError):
                    (self.home / "logs").mkdir(mode=0o700, exist_ok=True)
                    if not self.store.usage:
                        # Release metadata itself may be missing or unreadable.
                        self.store.usage = UsageLog(self.store, "unknown")
                    if (
                        not self.in_server
                        or not (self.home / "server-reported").exists()
                    ):
                        page = (
                            "Server"
                            if self.in_server and self.ready.exists()
                            else "Startup"
                        )
                        self.store.usage.error(page, exc)
            raise
        finally:
            if self.store.usage:
                self.store.usage.close()

    def _run(self):
        (self.home / "ci-quit").unlink(missing_ok=True)
        signal.signal(signal.SIGTERM, self.stop)
        signal.signal(signal.SIGINT, self.stop)
        home = self.home
        info = ROLLBACK if updates.recover(self.store) else ""
        installed = self.installed()
        self.store.usage = UsageLog(self.store, installed)
        self.store.prepare()
        log(self.store, "start")
        if info == ROLLBACK:
            self.store.usage.outcome("update", RuntimeError())
        try:
            self.store.daily()
        except Exception as exc:  # noqa: BLE001
            log(self.store, "error", exc)
            info = "The daily backup failed. Check free space and use Back up now."
        available = None if info else check(installed, self.fixtures, self.store.usage)
        with connect(self.store.db, read_only=True) as db:
            auto = db.execute(
                "SELECT 1 FROM app_settings WHERE name='desktop.auto' AND value='yes'"
            ).fetchone()
        action = {"operation": "update"} if available and auto else {}
        demo = False
        while not self.stopped:
            op = action.get("operation")
            try:
                if op == "update":
                    # The server may have dismissed an earlier startup offer.
                    if not available or action.get("recheck"):
                        available = check(
                            self.installed(), self.fixtures, self.store.usage
                        )
                    if available:
                        self.update(available[0])
                        info = UPDATED
                    else:
                        info = "Could not get the update. Nothing was changed. Open GI Log again to retry."
                    available = None
                if op == "demo":
                    demo = not demo
                if op in {"restore", "import"}:
                    source = (
                        home / "incoming.zip"
                        if op == "import"
                        else home / "backups" / action["file"]
                    )
                    if op == "restore" and source not in self.store.backups():
                        raise ValueError("Unknown backup.")
                    self.store.restore(source, move=op == "import")
                    info = "Your data was restored. A copy of the previous log is in Backups."
                    log(self.store, op)
                if op == "rollback":
                    self.store.backup("before")
                    (home / "rollback.json").rename(home / "pending.json")
                    updates.recover(self.store)
                    info = "Previous version and its data restored. Your newer data is in Backups."
            except Exception as exc:  # noqa: BLE001 - no exception messages in the log
                log(self.store, "error", exc)
                if op == "update":
                    self.store.usage.outcome("update", exc)
                else:
                    self.store.usage.error("Backup", exc)
                updates.recover(self.store)
                info = (
                    ROLLBACK
                    if op == "update"
                    else "Could not restore that copy. Your original log is still here."
                )
                available = None
            finally:
                (home / "incoming.zip").unlink(missing_ok=True)
            if self.stopped:
                break
            try:
                options = {
                    "demo": demo,
                    "available": available,
                    "message": info,
                    "supports_running_updates": True,
                }
                if op == "demo":
                    for key in ("tour", "return_to"):
                        if key in action:
                            options[key] = action[key]
                self.in_server = True
                self.demo = demo
                action = self.server(options)
                self.in_server = False
            except Exception as exc:
                log(self.store, "error", exc)
                if not updates.recover(self.store):
                    raise
                log(self.store, "rollback")
                self.store.usage.outcome("update", exc)
                info = ROLLBACK
                action = {}
                available = None
                continue
            if not action:
                break
            info = ""
            if action["operation"] != "update":
                available = None
        log(self.store, "stop")


def running_url(home, timeout):
    """Probe only the launcher's loopback address, without following redirects."""
    try:
        url = (home / "url").read_text().strip()
    except FileNotFoundError:
        return None
    match = re.fullmatch(r"http://127\.0\.0\.1:([0-9]{1,5})/", url)
    if not match or not 0 < int(match[1]) <= 65535:
        return None
    client = HTTPConnection("127.0.0.1", int(match[1]), timeout=timeout)
    try:
        client.request("GET", "/", headers={"X-GI-Probe": "1"})
        if 200 <= client.getresponse().status < 400:
            return url
    except (OSError, HTTPException):
        pass
    finally:
        client.close()
    return None


def main():
    home = Path(sys.argv[1])
    os.umask(0o077)
    with (home / "lock").open("a") as lock:
        deadline = time.monotonic() + 20
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return
                if url := running_url(home, min(1, remaining)):
                    browse(url + "open")
                    return
                time.sleep(max(0, min(0.1, deadline - time.monotonic())))
            else:
                Launcher(home).run()
                return


if __name__ == "__main__":
    main()
