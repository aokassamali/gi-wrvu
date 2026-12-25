"""Desktop-only licence, local imports and decisions on revised reference data."""

import os
import subprocess
import sys
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Annotated

from fastapi import APIRouter, Form, Request, UploadFile
from fastapi.responses import PlainTextResponse, RedirectResponse

from giwrvu.desktop.medicare import Medicare, period_name
from giwrvu.desktop.storage import WORK_PREFIX
from giwrvu.desktop.web import app_path
from giwrvu.engine.value import ZERO
from giwrvu.intake import connect
from giwrvu.pricing import line_credits, reprice
from giwrvu.recalculation import Difference, active_lines, apply_case
from giwrvu.refdata import cms
from giwrvu.web.month import number


def _pending(db):
    return db.execute("""SELECT c.*,m.checks_changed FROM cases c JOIN medicare_changes m
        ON c.case_id=m.case_id AND c.revision=m.revision WHERE c.status='confirmed'
        ORDER BY c.case_id""").fetchall()


def changes(db, mode):
    rows = []
    for row in _pending(db):
        active = active_lines(db, row["case_id"])
        old = sum(
            (
                p.credit(mode) or ZERO
                for p in line_credits(db, active, case_reasons=row["reasons"])
            ),
            ZERO,
        )
        new = reprice(db, active, row["release"], mode)
        amount = sum(
            ((p.full if mode == "full" else p.adjusted) or ZERO for p in new.lines),
            ZERO,
        )
        rows.append((row, Difference(row["service_date"], old, amount)))
    return rows, number


def _links(job):
    links = job.state.get("links", {})
    periods = job.state.get("missing") or links
    found = {}
    for q in periods:
        if q not in links:
            continue
        found[period_name(q)] = [
            cms.PTP_PAGE
            if 1 <= i <= 4
            and "/license/" not in url
            and job.state.get("decision") != "accept"
            else cms.cms_url(url)
            for i, url in enumerate(links[q])
        ]
    return found or {"CMS listings": [cms.LISTING, cms.PTP_PAGE, cms.MUE_PAGE]}


@contextmanager
def _selected(job, files):
    with TemporaryDirectory(dir=job.store.home, prefix=WORK_PREFIX) as tmp:
        for item in files:
            name = item.filename or ""
            if (
                not name.lower().endswith(".zip")
                or Path(name).name != name
                or "\\" in name
            ):
                raise ValueError("Choose original CMS ZIPs.")
            with (Path(tmp) / name).open("xb") as out:
                while block := item.file.read(256 * 1024):
                    if out.tell() + len(block) > cms.MAX_ARCHIVE:
                        raise ValueError("Large archive.")
                    out.write(block)
        yield Path(tmp)


def register(app, render, reviewer, desktop):
    job = desktop.medicare = Medicare(desktop, reviewer)
    back = "/settings?section=medicare#medicare-files"

    @asynccontextmanager
    async def lifespan(app):
        job.start()
        try:
            yield
        finally:
            job.stopping.set()

    router = APIRouter(lifespan=lifespan)

    @app.middleware("http")
    async def coordinate(request, call_next):
        if request.method == "POST" and job.lock.locked():
            if (
                request.url.path == "/desktop/update"
                and desktop.launcher_can_install
                and desktop.update_offer
            ):
                return render(
                    request, "update_wait.html", "Update", waiting_for_update=True
                )
            if request.url.path in {
                "/desktop/import",
                "/desktop/restore",
                "/desktop/rollback",
            }:
                return PlainTextResponse(
                    "Medicare files are being checked. Try again when the check finishes.",
                    409,
                )
        # Only the startup offer held the Medicare job back.
        resume = request.url.path == "/desktop/later" and desktop.available
        response = await call_next(request)
        if resume and response.status_code == 303:
            job.start()
        return response

    @router.get("/desktop/medicare/status")
    def status(request: Request, return_to: str = "/"):
        return render(
            request,
            "notices.html",
            "Medicare files",
            ms=job.status(),
            polling=True,
            return_to=app_path(return_to),
        )

    @router.post("/desktop/medicare/later")
    def later(digest: str = Form(""), return_to: str = Form("/")):
        try:
            job.remind_later(digest)
        except ValueError:
            return PlainTextResponse("Review the current licence.", 400)
        return RedirectResponse(app_path(return_to), 303)

    @router.post("/desktop/medicare/licence")
    def decision(choice: str = Form(""), digest: str = Form(""), setup: str = Form("")):
        try:
            job.decide(choice, digest)
        except ValueError:
            return PlainTextResponse(
                "Review the current licence and choose an option.", 400
            )
        return RedirectResponse("/setup" if setup else back, 303)

    @router.post("/desktop/medicare/downloads")
    def downloads(request: Request):
        links = _links(job)
        if sys.platform == "darwin" and not os.environ.get("GI_LOG_FIXTURES"):
            urls = dict.fromkeys(url for group in links.values() for url in group)
            subprocess.Popen(["/usr/bin/open", *urls])
        return render(request, "medicare_downloads.html", "Medicare files", links=links)

    @router.post("/desktop/reference")
    def manual(files: list[UploadFile] | None = None):
        try:
            job.manual(selected=_selected(job, files) if files else None)
            # The load has its own one-time notice. Clear any earlier import error.
            desktop.message = ""
        except Exception as exc:  # noqa: BLE001 - show no filenames or file contents
            desktop.error(exc, "Medicare files")
            desktop.message = "Check the fee schedule and all five practitioner files for each quarter, then try again."
        return RedirectResponse(back, 303)

    @router.post("/desktop/medicare/revisions")
    def revisions(action: str = Form("keep"), cases: Annotated[list[int], Form()] = ()):
        if action not in ("keep", "apply", "all"):
            return PlainTextResponse("Choose which cases to change.", 400)
        reopened = []
        with job.lock, connect(job.store.db) as db:
            db.execute("BEGIN IMMEDIATE")
            pending = _pending(db)
            ids = {r["case_id"] for r in pending}
            if not set(cases) <= ids:
                return PlainTextResponse(
                    "The list has changed. Review the cases again.", 409
                )
            selected = (
                ids if action == "all" else set(cases) if action == "apply" else set()
            )
            if selected:
                job.store.backup("before")
            for row in pending:
                key = row["case_id"]
                if key in selected:
                    if row["checks_changed"]:
                        reviewer.reopen(db, row)
                        reopened.append(key)
                    else:
                        apply_case(db, row, row["release"])
            db.execute("DELETE FROM medicare_changes")
        if reviewer.usage_log:
            for key in reopened:
                reviewer.usage_log.case(key, "case_edited")
        desktop.message = (
            "Your choices were saved. Other confirmed cases kept their original credit."
        )
        return RedirectResponse(back, 303)

    app.include_router(router)
