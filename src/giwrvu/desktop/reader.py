"""Optional offline reader controls. Only aggregate time and verification state leave the worker."""

import json
import math
import os
from contextlib import closing
from pathlib import Path
from threading import Event, Lock, Thread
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


def prepare_model(store, *, update):
    """Stage a verified version. Only the activated release can change the DB."""
    if os.environ.get("GI_LOG_FIXTURES") or not PIN.get("url"):
        return
    if update:
        with connect(store.db, read_only=True) as db:
            prefs = second_reader.settings(db)
        if prefs.get("reader.folder") and prefs.get("reader.sha256") != SHA:
            retrieve(store.home)
        return
    last = -1

    def show(done, total):
        nonlocal last
        if (percent := 100 * done // total) != last:
            print(f"Optional reader · {percent}%", end="\r", flush=True)
            last = percent

    try:
        retrieve(store.home, show)
        print("Optional reader downloaded and verified.")
    except Exception as exc:  # noqa: BLE001 - setup works without the optional reader
        log(store, "error", exc)
        print("The first reader is ready. Resume the optional download in Setup.")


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
        self.cancelled = Event()
        self.testing = None

    def current(self):
        with connect(self.store.db, read_only=True) as db:
            return second_reader.settings(db)

    def refresh(self):
        prefs = self.current()
        folder = prefs.get("reader.folder")
        staged = managed(self.store.home)
        if self.desktop.prefs().get("desktop.disabled") == "yes":
            return
        if (
            folder
            and prefs.get("reader.sha256")
            and prefs.get("reader.sha256") != SHA
            and staged.is_file()
            and not staged.is_symlink()
        ):
            self.start(lambda: self.use(staged))
        elif folder:
            self.worker.reload()
        else:
            for path in (staged, self.store.home / "models" / MODEL):
                if path.is_file() and not path.is_symlink():
                    self.start(lambda path=path: self.use(path))
                    break

    def use(self, path):
        if path.is_symlink() or fingerprint(path) != SHA:
            raise ValueError("Model hash mismatch")
        if self.cancelled.is_set():
            return
        with connect(self.store.db) as db:
            second_reader.configure(db, str(path.parent))
            db.execute(
                "INSERT OR REPLACE INTO app_settings VALUES ('reader.sha256',?)", (SHA,)
            )
        self.desktop.save("disabled", "no")
        self.worker.reload()
        self.status = "File verified. The AI double-check is on."

    def close(self):
        self.cancelled.set()
        if self.testing:
            self.testing.close()
        if self.thread:
            self.thread.join(timeout=1)

    def start(self, fn):
        with self.lock:
            if self.busy:
                return
            self.cancelled.clear()
            self.busy = True
            self.percent = 0

            def job():
                try:
                    fn()
                except Exception as exc:  # noqa: BLE001 - log only structure
                    if not self.cancelled.is_set():
                        self.desktop.error(exc, "Reader")
                    self.status = "Could not finish. Check the file or connection and try again. You can continue with the first reader."
                finally:
                    self.testing = None
                    self.busy = False

            self.thread = Thread(target=job, daemon=True)
            self.thread.start()

    def wait(self):
        if self.thread:
            self.thread.join()

    def fetch(self):
        self.status = "Downloading the AI double-check…"

        def progress(n, size):
            if self.cancelled.is_set():
                raise InterruptedError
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
            self.testing = reader
            for note in EXAMPLES:
                if self.cancelled.is_set():
                    return
                start = perf_counter()
                if not reader.read(note, "colon"):
                    raise ValueError("Invalid test reading.")
                elapsed.append(perf_counter() - start)
                self.percent = len(elapsed) * 20
        mean = sum(elapsed) / len(elapsed)
        if self.cancelled.is_set():
            return
        self.timeout(min(300, max(5, math.ceil(3 * max(elapsed) + 2))))
        self.desktop.save("seconds", f"{mean:.2f}")
        log(self.store, "test", seconds=mean)
        self.status = "Five practice notes completed."

    def register(self, app, render):
        @app.get("/reader/status")
        def status(request: Request, setup: str = ""):
            return render(
                request,
                "reader_status.html",
                "Reader status",
                step=self.desktop.step if setup == "yes" else None,
            )

        @app.post("/reader/timeout")
        def change(seconds: int = Form(...)):
            if not 5 <= seconds <= 300:
                return PlainTextResponse("Use 5 to 300 seconds.", 400)
            self.timeout(seconds)
            return RedirectResponse("/settings?section=medicare#reader-timeout", 303)

        @app.post("/reader/{choice}")
        def run(choice: str, setup: str = Form("")):
            jobs = {
                "test": self.test,
                "local": lambda: self.use(self.store.home / "models" / MODEL),
            }
            if PIN.get("url"):
                jobs["download"] = self.fetch
            if choice not in jobs:
                return PlainTextResponse("Unknown choice.", 400)
            self.start(jobs[choice])
            target = "/setup" if setup else "/settings?section=medicare"
            if choice == "local":
                target += "#reader-local"
            elif not setup:
                target += "#reader"
            return RedirectResponse(target, 303)

    def values(self):
        prefs = self.current()
        digest = prefs.get("reader.sha256")
        selected = model_file(prefs.get("reader.folder"))
        if not selected:
            check = "Off · no local file selected."
        elif digest == SHA:
            check = "SHA-256 matches the release."
        elif digest:
            check = "This file does not match the release. The AI double-check is off."
        else:
            check = "Checking the file…"
        path = managed(self.store.home)
        partial = path.with_suffix(path.suffix + ".part")
        return {
            "check": check,
            "checking": bool(selected and not digest),
            "status": self.status,
            "percent": self.percent,
            "busy": self.busy,
            "timeout": self.worker.timeout,
            "seconds": self.desktop.prefs().get("desktop.seconds"),
            "can_download": bool(PIN.get("url")),
            "verified": bool(selected and digest == SHA),
            "partial": partial.is_file() and not partial.is_symlink(),
        }
