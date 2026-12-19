"""Optional offline reader controls. Only aggregate time and verification state leave the worker."""

import json
import math
from contextlib import closing
from pathlib import Path
from threading import Lock, Thread
from time import perf_counter

from fastapi import Form, Request
from fastapi.responses import PlainTextResponse, RedirectResponse

from giwrvu import second_reader
from giwrvu.desktop.download import download
from giwrvu.desktop.support import log
from giwrvu.extract.local_reader import (
    MODEL,
    LocalReader,
    Protocol,
    fingerprint,
    model_file,
)
from giwrvu.intake import connect

PIN = json.loads(Path(__file__).with_name("model.json").read_text())
SHA = PIN["sha256"]
# Consecutive requests share a procedure type, slot and the exact trained prefix.
EXAMPLES = (
    "colonoscopy",
    "colonoscopy | snare",
    "colonoscopy | biopsy",
    "colonoscopy | emr",
    "colonoscopy | no biopsy",
)


def managed(home):
    return home / "models" / SHA / MODEL


def retrieve(home, progress=None, *, force=False):
    path = managed(home)
    if (
        not force
        and path.is_file()
        and not path.is_symlink()
        and fingerprint(path) == SHA
    ):
        return path
    if not PIN.get("url"):
        raise ValueError("No published file is configured.")
    download(PIN["url"], path, SHA, PIN["bytes"], progress=progress)
    return path


class ReaderSetup:
    def __init__(self, desktop, worker):
        self.desktop = desktop
        self.worker = worker
        self.store = desktop.store
        self.busy = False
        self.percent = 0
        self.status = ""
        self.thread = None
        self.lock = Lock()

    def current(self):
        with connect(self.store.db, read_only=True) as db:
            return second_reader.settings(db)

    def refresh(self):
        prefs = self.current()
        folder = prefs.get("reader.folder")
        if folder:
            self.worker.reload()
        elif self.desktop.prefs().get("desktop.disabled") != "yes":
            for path in (managed(self.store.home), self.store.home / "models" / MODEL):
                if path.is_file() and not path.is_symlink():
                    self.start(lambda path=path: self.use(path))
                    break

    def use(self, path):
        if fingerprint(path) != SHA:
            raise ValueError("Model hash mismatch")
        with connect(self.store.db) as db:
            second_reader.configure(db, str(path.parent))
            db.execute(
                "INSERT OR REPLACE INTO app_settings VALUES ('reader.sha256',?)", (SHA,)
            )
        self.desktop.save("disabled", "no")
        self.worker.reload()
        self.status = "Download verified. The second reader is on."

    def start(self, fn):
        with self.lock:
            if self.busy:
                return
            self.busy = True
            self.percent = 0

            def job():
                try:
                    fn()
                except Exception as exc:  # noqa: BLE001 - log only structure
                    log(self.store, "error", exc)
                    self.status = "Could not finish. Check the file or connection and try again. You can continue with the first reader."
                finally:
                    self.busy = False

            self.thread = Thread(target=job, daemon=True)
            self.thread.start()

    def wait(self):
        if self.thread:
            self.thread.join()

    def fetch(self):
        self.status = "Downloading the second reader…"

        def progress(n, size):
            self.percent = min(99, 100 * n // size)

        self.use(retrieve(self.store.home, progress, force=True))
        self.percent = 100
        log(self.store, "download")

    def open_test_reader(self):
        path = model_file(self.current().get("reader.folder"))
        if not path or fingerprint(path) != SHA:
            raise ValueError("Missing or mismatched model.")
        return LocalReader(
            path, Protocol(self.worker.catalog, self.worker.root), timeout=180
        )

    def timeout(self, seconds):
        self.desktop.save("timeout", seconds)
        self.worker.timeout = seconds
        self.worker.reload()

    def test(self):
        self.status = "Testing five practice notes…"
        self.worker.reload()
        self.worker.drain()
        elapsed = []
        with closing(self.open_test_reader()) as reader:
            for note in EXAMPLES:
                start = perf_counter()
                if not reader.read(note, "colon"):
                    raise ValueError("Invalid test reading.")
                elapsed.append(perf_counter() - start)
                self.percent = len(elapsed) * 20
        mean = sum(elapsed) / len(elapsed)
        self.timeout(min(300, max(5, math.ceil(3 * max(elapsed) + 2))))
        self.desktop.save("seconds", f"{mean:.2f}")
        log(self.store, "test", seconds=mean)
        self.status = "Five practice notes completed."

    def register(self, app, render):
        @app.get("/reader/status")
        def status(request: Request):
            return render(
                request, "reader_status.html", "Reader status", reader=self.current()
            )

        @app.post("/reader/timeout")
        def change(seconds: int = Form(...)):
            if not 5 <= seconds <= 300:
                return PlainTextResponse("Use 5 to 300 seconds.", 400)
            self.timeout(seconds)
            return RedirectResponse("/settings#reader", 303)

        @app.post("/reader/{choice}")
        def run(choice: str, setup: str = Form("")):
            if choice not in ("test", "download"):
                return PlainTextResponse("Unknown choice.", 400)
            self.start(self.test if choice == "test" else self.fetch)
            return RedirectResponse("/setup" if setup else "/settings#reader", 303)

    def values(self):
        prefs = self.current()
        digest = prefs.get("reader.sha256")
        if not model_file(prefs.get("reader.folder")):
            check = "Off · no local file selected."
        elif digest == SHA:
            check = "SHA-256 matches the release."
        elif digest:
            check = "This file does not match the release. The second reader is off."
        else:
            check = "Checking the file…"
        return {
            "check": check,
            "status": self.status,
            "percent": self.percent,
            "busy": self.busy,
            "timeout": self.worker.timeout,
            "seconds": self.desktop.prefs().get("desktop.seconds"),
            "can_download": bool(PIN.get("url")),
        }
