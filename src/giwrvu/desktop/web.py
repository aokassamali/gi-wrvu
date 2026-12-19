"""Desktop-only controls. Never expose a filesystem path from a request."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

from fastapi import Form, Request, UploadFile
from fastapi.responses import FileResponse, PlainTextResponse, RedirectResponse
from starlette.concurrency import run_in_threadpool

from giwrvu.desktop.storage import atomic
from giwrvu.desktop.support import checks, log, report
from giwrvu.intake import connect


def export_file(path):
    if sys.platform != "darwin" or os.environ.get("GI_LOG_FIXTURES"):
        return FileResponse(path, filename=path.name)
    try:
        result = subprocess.run(
            [
                "/usr/bin/osascript",
                "-e",
                'POSIX path of (choose folder with prompt "Where should GI Log save this copy?")',
            ],
            capture_output=True,
            check=False,
            text=True,
            timeout=300,
        )
    except subprocess.TimeoutExpired:
        path.unlink(missing_ok=True)
        return RedirectResponse("/settings#support", 303)
    if result.returncode:
        path.unlink(missing_ok=True)
        return RedirectResponse("/settings#support", 303)
    folder = Path(result.stdout.rstrip("\n"))
    if folder.resolve() != path.parent.resolve():
        with path.open("rb") as src, (folder / path.name).open("xb") as dest:
            shutil.copyfileobj(src, dest)
        path.unlink()
    subprocess.run(["/usr/bin/open", "-R", folder / path.name], check=True)
    return RedirectResponse("/settings#support", 303)


class Desktop:
    def __init__(self, store, release, options, quit_request):
        self.store = store
        self.release = release
        self.demo = options.get("demo", False)
        self.available = options.get("available")
        self.message = options.get("message", "")
        self.info = json.loads((release / "release.json").read_text())
        self.quitting = False
        self.quit_request = quit_request
        self.reader = None
        self.step = int(self.prefs().get("desktop.step", "1"))

    def prefs(self):
        with connect(self.store.db, read_only=True) as db:
            return dict(
                db.execute(
                    "SELECT name,value FROM app_settings WHERE name LIKE 'desktop.%'"
                )
            )

    def save(self, name, value):
        with connect(self.store.db) as db:
            db.execute(
                "INSERT OR REPLACE INTO app_settings VALUES (?,?)",
                ("desktop." + name, str(value)),
            )

    def settings(self):
        return {
            "backups": self.store.backups(),
            "checks": checks(self.store),
            "prefs": self.prefs(),
            "rollback": (self.store.home / "rollback.json").is_file(),
        }

    def error(self, exc):
        log(self.store, "error", exc)

    def guard(self, request):
        path = request.url.path
        if self.quitting:
            return PlainTextResponse("GI Log is reopening. Please wait.", 409)
        if (
            self.available
            and not path.startswith("/static/")
            and path not in {"/", "/update", "/desktop/later", "/desktop/update"}
        ):
            return (
                RedirectResponse("/update", 303)
                if request.method == "GET"
                else PlainTextResponse("Choose Update now or Later first.", 409)
            )
        if (
            self.demo
            and path.startswith(("/desktop/", "/reader/"))
            and path != "/desktop/demo"
        ):
            return PlainTextResponse("Leave the demo first.", 403)
        return None

    def register(self, app, render, worker):
        if not self.demo:
            from giwrvu.desktop.reader import SHA, ReaderSetup

            self.reader = ReaderSetup(self, worker)
            worker.required_hash = SHA
            worker.measure = lambda event, seconds: log(
                self.store, event, seconds=seconds
            )
            self.reader.register(app, render)
            self.reader.refresh()

        def redirect(url="/settings#support"):
            return RedirectResponse(url, 303)

        def invalid():
            return PlainTextResponse("Check your choice and try again.", 400)

        def restart(request, operation, **values):
            self.quitting = True
            atomic(
                self.store.home / "request.json",
                json.dumps({"operation": operation, **values}),
            )
            response = render(request, "transition.html", "Reopening")
            self.quit_request()
            return response

        @app.get("/update")
        def version(request: Request):
            if not self.available:
                return redirect("/")
            return render(
                request,
                "update.html",
                "Update",
                version=self.available[0],
                changes=self.available[1],
            )

        @app.get("/setup")
        def setup(request: Request):
            if self.demo:
                return redirect("/")
            with connect(self.store.db, read_only=True) as db:
                site = db.execute(
                    "SELECT name FROM sites ORDER BY site_id LIMIT 1"
                ).fetchone()[0]
            return render(
                request,
                "setup.html",
                "Setup",
                step=min(6, self.step),
                support=self.settings(),
                site=site,
            )

        @app.post("/desktop/import")
        def import_copy(request: Request, archive: UploadFile):
            dest = self.store.home / "incoming.zip"
            with dest.open("wb") as f:
                shutil.copyfileobj(archive.file, f)
            return restart(request, "import")

        @app.post("/desktop/report")
        def problem(comment: str = Form("")):
            try:
                path = report(
                    self.store, comment, self.info["version"], self.info["commit"]
                )
            except ValueError as exc:
                self.message = str(exc)
                return redirect("/settings#report")
            self.message = "Your problem report is ready. Nothing was sent."
            return export_file(path)

        @app.post("/desktop/export")
        def move():
            return export_file(self.store.backup("move"))

        @app.post("/desktop/backup")
        def backup():
            self.store.backup()
            log(self.store, "backup")
            self.message = "Backup saved on this computer."
            return redirect()

        @app.post("/desktop/{operation}")
        async def act(request: Request, operation: str):
            form = await request.form()
            self.message = ""
            if operation in ("later", "update"):
                if not self.available:
                    return PlainTextResponse(
                        "Updates are only available before opening the log.", 409
                    )
                self.available = None
                if operation == "update":
                    return restart(request, "update")
                return redirect("/")
            if operation == "auto":
                self.save("auto", "yes" if form.get("auto") == "yes" else "no")
                return redirect()
            if operation == "setup":
                if form.get("step") not in list("1234567"):
                    return invalid()
                self.step = int(form["step"])
                self.save("step", self.step)
                return redirect("/setup" if self.step <= 6 else "/")
            if operation == "preferences":
                precision = form.get("precision")
                name = form.get("site", "").strip()
                if (
                    precision not in ("day", "month", "year")
                    or name == "Demo site"
                    or not 0 < len(name) <= 60
                ):
                    return invalid()
                with connect(self.store.db) as db:
                    db.execute(
                        "UPDATE sites SET name=? WHERE site_id=(SELECT min(site_id) FROM sites)",
                        (name,),
                    )
                self.save("precision", precision)
                self.step = 6
                self.save("step", self.step)
                return restart(request, "preferences")
            if operation == "restore":
                name = form.get("file")
                if name not in {p.name for p in self.store.backups()}:
                    return invalid()
                return restart(request, "restore", file=name)
            if (
                operation == "rollback"
                and (self.store.home / "rollback.json").is_file()
            ):
                return restart(request, "rollback")
            if operation == "demo":
                return restart(request, "demo")
            if operation == "reference":
                from giwrvu.desktop.reference import load_local

                try:
                    await run_in_threadpool(load_local, self.store)
                    self.message = "Medicare tables loaded."
                except Exception as exc:  # noqa: BLE001
                    self.error(exc)
                    self.message = "Check all six Medicare files in the reference folder and try again."
                return redirect()
            if operation in {"folder", "models"} and sys.platform == "darwin":
                folder = "refdata" if operation == "folder" else "models"
                await run_in_threadpool(
                    subprocess.Popen, ["/usr/bin/open", self.store.home / folder]
                )
                if form.get("setup"):
                    return redirect("/setup")
                return redirect()
            return invalid()
