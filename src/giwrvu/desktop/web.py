"""Desktop-only controls. Never expose a filesystem path from a request."""

import json
import os
import re
import shutil
import subprocess
import sys
from collections import deque
from contextlib import suppress
from datetime import timedelta
from pathlib import Path
from threading import Lock, Timer
from typing import Annotated
from uuid import uuid4

from fastapi import Form, Request, UploadFile
from fastapi.responses import FileResponse, PlainTextResponse, RedirectResponse
from starlette.concurrency import run_in_threadpool

from giwrvu import errors, usage
from giwrvu.desktop import launch, messages, sharing
from giwrvu.desktop.delivery import Delivery
from giwrvu.desktop.storage import Store, atomic
from giwrvu.desktop.support import checks, log
from giwrvu.desktop.usage import UsageLog, now
from giwrvu.intake import connect
from giwrvu.privacy import identifiers
from giwrvu.web.tour import Tour


def app_path(path):
    """Allow one local path and its optional query, never a host or scheme."""
    if re.fullmatch(r"/(?:[\w-]+(?:/[\w-]+)*)?(?:\?[^\\\s#]*)?", path, re.ASCII):
        return path
    return "/"


def error_page(path):
    if re.fullmatch(r"/review/[0-9]+/delete", path):
        return "Delete case"
    if path == "/settings/recalculate":
        return "Recalculate past months"
    if path.startswith("/desktop/medicare/") or path == "/desktop/reference":
        return "Medicare files"
    return {
        "add": "Add cases",
        "review": "Review",
        "month": "Month",
        "visits": "Visits",
        "credentials": "Credentials",
        "guide": "Guide",
        "settings": "Settings",
        "help": "Help",
        "feedback": "Give feedback",
        "setup": "Setup",
        "accuracy": "Accuracy",
        "sharing": "Sharing",
        "desktop": "Settings",
        "update": "Update",
        "reader": "Reader",
    }.get(path.removeprefix("/").partition("/")[0], "Other")


def export_file(path, *, repository=None, anchor="support"):
    back = f"/settings?section=backups#{anchor}"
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
        return RedirectResponse(back, 303)
    if result.returncode:
        path.unlink(missing_ok=True)
        return RedirectResponse(back, 303)
    folder = Path(result.stdout.rstrip("\n"))
    if (
        repository
        and folder.resolve().is_relative_to(repository.resolve())
        and not folder.resolve().is_relative_to((repository / "private").resolve())
    ):
        return PlainTextResponse("Choose a folder outside the app folder.", 400)
    if folder.resolve() != path.parent.resolve():
        with (
            path.open("rb") as src,
            os.fdopen(
                os.open(
                    folder / path.name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600
                ),
                "wb",
            ) as dest,
        ):
            shutil.copyfileobj(src, dest)
        path.unlink()
    subprocess.run(["/usr/bin/open", "-R", folder / path.name], check=True)
    return RedirectResponse(back, 303)


class Desktop:
    feedback_page = staticmethod(messages.page_name)

    def __init__(self, store, release, options, quit_request, *, in_browser=False):
        self.release = release
        self.in_browser = in_browser
        self.today = options.get("today")
        self.demo = options.get("demo", False)
        # Keep the database and usage writer bound to a single app.
        if self.demo:
            store = Store(store.home, demo=True)
        self.store = store
        self.preview = options.get("preview", False)
        self.demo_server = None
        self.log_origin = ""
        self.tour = Tour(store)
        self.start_tour = options.get("tour")
        self.return_to = app_path(options.get("return_to", "/"))
        self.preview_tour = None
        self.info = json.loads((release / "release.json").read_text())
        self.usage = UsageLog(
            store, self.info["version"], disabled=self.preview or self.demo
        )
        store.usage = self.usage
        self.incidents = deque(maxlen=50)
        self.delivery = Delivery()
        self.sharing = sharing.Sharing(
            store, self.usage.disabled, self.usage, self.delivery
        )
        self.messages = messages.Outbox(
            store.db,
            disabled=self.usage.disabled,
            usage=self.usage,
            delivery=self.delivery,
        )
        # Only an offer from the launcher blocks work.
        self.available = options.get("available")
        # An older launcher can still be running after it updates the server.
        self.supports_running_updates = options.get("supports_running_updates") is True
        self.update_lock = Lock()
        self.update_check = None
        self.last_checked = now()
        self.deferred_on = None
        self.deferred_offer = None
        self.message = options.get("message", "")
        # v0.12.1 also sends this message after switching to a new server.
        self.updated = self.message == launch.UPDATED
        if self.updated:
            self.message = ""
        self.usage_notice = ""
        self.quitting = False
        self.quit_request = quit_request
        self.quit_timer = None
        self.reader = None
        self.step = 1 if self.demo else int(self.prefs().get("desktop.step", "1"))

    def can_check_updates(self):
        return not (
            self.demo
            or self.preview
            or self.quitting
            or self.available
            or self.deferred_on == now().astimezone().date()
        )

    @property
    def update_offer(self):
        if not self.can_check_updates():
            return self.available
        return self.update_check.result if self.update_check else self.deferred_offer

    @property
    def launcher_can_install(self):
        return bool(self.available) or self.supports_running_updates

    def page_update(self):
        """Only full page loads can claim the one-time update confirmation."""
        with self.update_lock:
            offer = self.update_offer
            if offer or not self.updated:
                return offer, False
            self.updated = False
            return None, True

    def check_updates(self, *, background, manual=False):
        with self.update_lock:
            if manual:
                self.deferred_on = None
            if not self.can_check_updates():
                return
            if background and now() - self.last_checked < timedelta(hours=24):
                return
            if not self.update_check or not self.update_check.thread.is_alive():
                self.last_checked = now()
                self.deferred_offer = None
                try:
                    self.update_check = launch.ReleaseCheck(
                        self.info["version"], launch.release_fixtures(), self.usage
                    )
                except (OSError, RuntimeError) as exc:
                    self.usage.error("Update", exc)
                    self.update_check = None
                    return
            job = self.update_check
        if not background:
            job.wait()
            return job.succeeded

    def quit(self):
        self.quitting = True
        self.delivery.stop()
        if sys.platform != "darwin":
            self.quit_request()
            return

        # The installed applet owns the launcher, even across an update.
        # Give it a chance to send SIGTERM before stopping the server directly.
        marker = self.store.home / "ci-quit"

        def fallback():
            marker.unlink(missing_ok=True)
            self.quit_request()

        marker.touch()
        self.quit_timer = Timer(15, fallback)
        self.quit_timer.daemon = True
        self.quit_timer.start()

    def clear_quit(self):
        if self.quit_timer:
            self.quit_timer.cancel()
        if not self.demo and not self.preview:
            (self.store.home / "ci-quit").unlink(missing_ok=True)

    def take_usage_notice(self):
        notice, self.usage_notice = self.usage_notice, ""
        return notice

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

    def sharing_status(self):
        pending = self.sharing.pending()
        return {
            "waiting": len(pending.rows),
            "held": pending.held,
            "legacy": pending.legacy,
            "consent": sharing.CONSENT,
            "feedback_overdue": self.messages.overdue(),
            "prefs": self.prefs(),
        }

    def advanced_settings(self):
        return {
            "checks": checks(self.store),
            "prefs": self.prefs(),
            "rollback": (self.store.home / "rollback.json").is_file(),
        }

    def error(self, exc, page="Other"):
        if self.usage.disabled:
            return
        details = self.usage.error(page, exc)
        with suppress(OSError):
            log(self.store, "error", exc)
        if details:
            return self.remember(page, details)

    def remember(self, page, details):
        # Only the random handle goes into the form. Never trust submitted diagnostics.
        key = uuid4().hex
        self.incidents.append((key, page, details))
        return key

    def technical(self, key, page):
        return next(
            (
                details
                for token, screen, details in self.incidents.copy()
                if token == key and screen == page
            ),
            None,
        )

    def guard(self, request):
        path = request.url.path
        if path.startswith("/static/"):
            return None
        if self.in_browser and path.startswith(
            (
                "/desktop/",
                "/reader/",
                "/settings/reader",
                "/settings/export-labels",
                "/sharing",
                "/feedback",
                "/help/feedback",
            )
        ):
            return RedirectResponse("/settings", 303)
        if path == "/open" and (self.demo or self.preview or self.quitting):
            return RedirectResponse("/", 303)
        if self.quitting:
            return PlainTextResponse("GI Log is reopening. Please wait.", 409)
        if self.available and path not in {
            "/",
            "/update",
            "/desktop/later",
            "/desktop/update",
            "/desktop/quit",
            "/desktop/browser-error",
            "/feedback",
            "/help",
            "/help/feedback",
            "/guide",
        }:
            return (
                RedirectResponse("/update", 303)
                if request.method == "GET"
                else PlainTextResponse("Choose Update now or Later first.", 409)
            )
        if (
            self.demo
            and path.startswith(
                ("/desktop/", "/reader/", "/settings/reader", "/sharing/", "/feedback")
            )
            and path != "/desktop/demo"
            and not (path == "/feedback" and request.method == "GET")
        ):
            return PlainTextResponse("Leave the demo first.", 403)
        if (
            self.preview
            and request.method == "POST"
            and path
            in {
                "/reader/download",
                "/reader/local",
                "/reader/test",
                "/settings/reader",
                "/desktop/import",
                "/desktop/reference",
                "/desktop/folder",
                "/desktop/models",
                "/desktop/check-updates",
                "/desktop/quit",
            }
        ):
            return PlainTextResponse(
                "This action is disabled in the temporary preview.", 403
            )
        return None

    def register(self, app, render, worker, reviewer, save_dates):
        if self.in_browser:
            # The tab serves one request at a time and closes SQLite between calls.
            original = self.store.home / "prepared.sqlite3"
            shutil.copyfile(self.store.db, original)

            def restore_practice():
                shutil.copyfile(original, self.store.db)
                save_dates("day")  # Also restore the in-memory intake preference.

            self.tour.restore = restore_practice

        if not self.demo and not self.preview:
            from giwrvu.desktop.server import DemoServer

            self.demo_server = DemoServer(self)
        if not self.demo:
            from giwrvu.desktop.reader import SHA, ReaderSetup

            self.reader = ReaderSetup(self, worker)
            worker.required_hash = SHA
            worker.measure = lambda event, seconds: log(
                self.store, event, seconds=seconds
            )
            self.reader.register(app, render)
            self.reader.refresh()

        def redirect(url="/settings?section=backups#support"):
            return RedirectResponse(url, 303)

        def invalid():
            return PlainTextResponse("Check your choice and try again.", 400)

        def restart(request, operation, **values):
            if self.preview:
                self.message = "Preview only. Your Mac and real log are unchanged."
                return redirect("/setup" if operation == "preferences" else "/")
            self.quitting = True
            self.delivery.stop()
            atomic(
                self.store.home / "request.json",
                json.dumps({"operation": operation, **values}),
            )
            response = render(request, "transition.html", "Reopening")
            self.quit_request()
            return response

        @app.get("/open")
        def reopen(request: Request):
            if "hx-request" in request.headers or "x-gi-probe" in request.headers:
                return redirect("/")
            self.check_updates(background=False)
            return redirect("/update" if self.update_offer else "/")

        @app.get("/update")
        def version(request: Request):
            if not self.update_offer:
                return redirect("/")
            return render(request, "update.html", "Update")

        @app.post("/desktop/check-updates")
        def check_updates():
            if not self.check_updates(background=False, manual=True):
                return redirect("/settings?saved=offline")
            return redirect(
                "/settings" if self.update_offer else "/settings?saved=current"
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
                step=min(7, self.step),
                support={"consent": sharing.CONSENT},
                site=site,
                precision=reviewer.settings.date_precision,
            )

        @app.post("/desktop/import")
        def import_copy(request: Request, archive: UploadFile):
            dest = self.store.home / "incoming.zip"
            with dest.open("wb") as f:
                shutil.copyfileobj(archive.file, f)
            return restart(request, "import")

        @app.get("/sharing/preview")
        def outgoing(request: Request):
            from giwrvu.usage import describe

            return render(
                request,
                "outgoing.html",
                "Sharing",
                batch=self.sharing.pending(),
                entries=[
                    (item, describe(item)) for item in self.sharing.pending_usage()
                ],
            )

        @app.get("/sharing/status")
        def sharing_status(request: Request):
            return render(
                request, "sharing_status.html", "Sharing", support=self.sharing_status()
            )

        @app.post("/sharing/consent")
        def consent(
            choice: str = Form(""), setup: str = Form(""), usage: str = Form("")
        ):
            if setup == "yes" and not choice:
                choice = "pause"
            if choice not in {"on", "pause"}:
                return invalid()
            self.message = ""
            self.sharing.choose(choice == "on", include_usage=usage == "yes")
            if setup == "yes":
                self.step = 8
                self.save("step", self.step)
                return redirect("/")
            return redirect("/settings?section=sharing#sharing")

        @app.post("/sharing/usage")
        def usage_choice(choice: str = Form(""), return_to: str = Form("/")):
            if choice not in {"yes", "no"} or not self.sharing.needs_usage_choice:
                return invalid()
            self.sharing.choose_usage(choice == "yes")
            self.usage_notice = (
                "Future usage sharing is on."
                if choice == "yes"
                else "Usage stays on this Mac."
            )
            return redirect(app_path(return_to))

        @app.post("/sharing/errors")
        def error_choice(choice: str = Form(""), return_to: str = Form("/")):
            if choice not in {"yes", "no"} or not self.sharing.needs_error_choice:
                return invalid()
            self.sharing.choose_errors(choice == "yes")
            self.usage_notice = (
                "Future technical reports will go to Asad automatically."
                if choice == "yes"
                else "Automatic technical reports are off."
            )
            return redirect(app_path(return_to))

        @app.post("/desktop/browser-error")
        async def browser_error(request: Request):
            if self.usage.disabled:
                return PlainTextResponse("", 403)
            try:
                data = await request.json()
                if type(data) is not dict or set(data) != {"page", "script", "line"}:
                    return invalid()
                page = data.pop("page")
                if type(page) is not str or page not in usage.PAGES:
                    return invalid()
                errors.validate(data)
            except ValueError:
                return invalid()
            self.usage.browser(page, **data)
            return PlainTextResponse(self.remember(page, data))

        def switch(request, url):
            # Finish the POST on this origin. A form redirect to another port
            # can be blocked by the browser's form-action 'self' policy.
            return render(request, "switch.html", "GI Log", destination=url)

        def enter_demo(request, origin, mode=None):
            port = request.scope["server"][1]
            return switch(request, self.demo_server.open(port, origin, mode))

        def leave_demo(request, *, skip=False):
            if self.tour.active:
                self.tour.end(skip=skip)
            if not self.log_origin:
                return redirect(self.tour.return_to)
            return switch(request, self.log_origin + self.tour.return_to)

        @app.post("/desktop/demo")
        def demo(request: Request, return_to: str = Form("/")):
            if self.demo:
                return leave_demo(request)
            if self.preview:
                return redirect("/review")
            return enter_demo(request, app_path(return_to))

        @app.post("/tour/{action}")
        def tour_action(
            request: Request, action: str, return_to: str = Form("/review")
        ):
            tour = self.tour
            origin = app_path(return_to)
            if action == "dismiss" and (self.in_browser or not self.demo):
                tour.dismiss()
                return redirect(origin)
            if action in {"start", "resume"} and not tour.active:
                if self.demo_server:
                    return enter_demo(request, origin, action)
                practice = self.preview_tour or tour
                practice.begin(action, tour.return_to if self.log_origin else origin)
                return redirect(practice.destination)
            if not self.demo or not tour.active:
                return PlainTextResponse("Start the practice tour first.", 403)
            if action == "reset":
                tour.begin("start", tour.return_to)
            elif action == "end" or (tour.step, action) in {(1, "back"), (8, "skip")}:
                return leave_demo(request, skip=action == "skip")
            elif action == "back":
                tour.move(tour.step - 1)
            elif action == "skip" or (
                action == "next"
                and (tour.step == 2 or tour.step == 3 and tour.phase == "changed")
            ):
                tour.move(tour.step + 1)
            else:
                return invalid()
            return redirect(tour.destination)

        @app.post("/sharing/token")
        def credential():
            if self.preview:
                self.message = "Preview only. No token is needed."
            else:
                try:
                    sharing.configure()
                    self.message = "Saved in the Mac Keychain."
                    self.messages.start()
                    self.sharing.start()
                except Exception:  # noqa: BLE001 - Keep provider and Keychain errors private.
                    self.message = "Token not saved. Try again or ask Asad for help."
            return redirect("/settings?section=sharing#sharing")

        def feedback_form(request, page, case, **fields):
            if (
                self.demo
                or self.available
                or page != "Review"
                or not messages.REFERENCE.fullmatch(case)
            ):
                case = ""
            elif case:
                with connect(self.store.db, read_only=True) as db:
                    if not db.execute(
                        "SELECT 1 FROM feedback_receipts WHERE reference=?", (case,)
                    ).fetchone():
                        case = ""
            return render(
                request,
                "feedback.html",
                "Give feedback",
                page=messages.page_name(page),
                case=case,
                limit=messages.MAX_TEXT,
                **fields,
            )

        @app.get("/feedback")
        def feedback(
            request: Request,
            page: str = "",
            case: str = "",
            receipt: str = "",
            incident: str = "",
        ):
            result = None
            if not self.messages.disabled and messages.REFERENCE.fullmatch(receipt):
                result = self.messages.receipt(receipt)
            if not self.technical(incident, page):
                incident = ""
            return feedback_form(
                request, page, case, result=result, incident=incident, technical=True
            )

        @app.post("/help/feedback")
        def question_draft(request: Request, question: str = Form("")):
            return feedback_form(
                request, "Help", "", text=question[: messages.MAX_TEXT]
            )

        @app.post("/feedback")
        def submit_feedback(
            request: Request,
            page: str = Form(""),
            text: str = Form(""),
            case: str = Form(""),
            attach: str = Form(""),
            incident: str = Form(""),
            technical: str = Form(""),
            accepted: Annotated[list[str] | None, Form()] = None,
        ):
            text = text.replace("\r\n", "\n").replace("\r", "\n")
            accepted = accepted or []
            details = self.technical(incident, page)
            fields = {
                "text": text,
                "attach": attach == "yes",
                "accepted": accepted,
                "incident": incident if details else "",
                "technical": technical == "yes",
            }
            if not messages.valid_text(text, messages.MAX_TEXT):
                return feedback_form(
                    request,
                    page,
                    case,
                    **fields,
                    error="Enter a message of up to 2,000 characters.",
                )
            findings = identifiers(text)
            if any(
                hit.kind != "Possible name" or hit.token not in accepted
                for hit in findings
            ):
                return feedback_form(request, page, case, **fields, findings=findings)
            try:
                snapshot = None
                if attach == "yes":
                    if (
                        self.available
                        or page != "Review"
                        or not messages.REFERENCE.fullmatch(case)
                    ):
                        raise ValueError
                    snapshot = messages.attachment(self.store.db, case)
                if self.preview:
                    return feedback_form(request, page, case, result="preview")
                key = self.messages.submit(
                    messages.page_name(page),
                    self.info["version"],
                    text,
                    snapshot,
                    details if technical == "yes" else None,
                )
            except ValueError:
                return feedback_form(
                    request,
                    page,
                    "",
                    **fields,
                    findings=findings,
                    error="The case could not be attached. Check for identifiers or save without the case.",
                )
            return redirect(f"/feedback?receipt={key}")

        @app.post("/feedback/{key}/delete")
        def delete_feedback(key: str):
            if self.messages.disabled or not messages.REFERENCE.fullmatch(key):
                return invalid()
            self.messages.delete(key)
            return redirect("/settings?section=sharing#feedback")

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
                offer = self.update_offer
                if not offer:
                    return PlainTextResponse(
                        "This update offer has closed. Open GI Log again to check for updates.",
                        409,
                    )
                if operation == "update":
                    if not self.launcher_can_install:
                        return redirect("/update")
                    if not self.available:
                        return restart(request, "update", recheck=True)
                    self.available = None
                    return restart(request, "update")
                # A startup offer can return tomorrow, but must no longer block work.
                self.deferred_offer = offer
                self.deferred_on = now().astimezone().date()
                self.available = None
                return redirect(app_path(form.get("return_to", "/")))
            if operation == "auto":
                self.save("auto", "yes" if form.get("auto") == "yes" else "no")
                return redirect("/settings?section=advanced#updates")
            if operation == "setup":
                if form.get("step") not in list("12345678"):
                    return invalid()
                self.step = int(form["step"])
                self.save("step", self.step)
                return redirect("/setup" if self.step <= 7 else "/")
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
                save_dates(precision)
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
            if operation in {"folder", "models"} and sys.platform == "darwin":
                folder = "refdata" if operation == "folder" else "models"
                await run_in_threadpool(
                    subprocess.Popen, ["/usr/bin/open", self.store.home / folder]
                )
                if form.get("setup"):
                    return redirect("/setup#reader-local")
                target = "reader-local" if operation == "models" else "medicare-files"
                return redirect("/settings?section=medicare#" + target)
            return invalid()
