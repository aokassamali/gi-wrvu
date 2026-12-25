"""Server-rendered case entry and review on the local loopback interface."""

import json
import sqlite3
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, date, datetime
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Annotated

import uvicorn
from fastapi import FastAPI, Form, Query, Request
from fastapi.responses import PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.concurrency import run_in_threadpool
from starlette.middleware.trustedhost import TrustedHostMiddleware

from giwrvu import labels
from giwrvu import second_reader as readers
from giwrvu.catalog import load_catalog
from giwrvu.contract import read_contract, save_contract
from giwrvu.credentials.ledger import due_count
from giwrvu.demo import DEMO_SITE, demo_settings, practice_day, practice_settings
from giwrvu.intake import connect, initialize, intake
from giwrvu.preferences import save_coding_defaults
from giwrvu.refdata.fee_schedule import DATABASE_PATH
from giwrvu.refdata.ncci import CODE
from giwrvu.review import Review, ReviewError
from giwrvu.settings import PROJECT_ROOT, load_settings, pin_date_precision
from giwrvu.web.credentials import register_credentials
from giwrvu.web.guide import Guide
from giwrvu.web.help import Help
from giwrvu.web.hospital import register_hospital
from giwrvu.web.month import register_month
from giwrvu.web.questions import focus_change
from giwrvu.web.review import (
    LEVELS,
    PROCEDURES,
    example_card,
    preview_cards,
    review_page,
    step_message,
    undo_info,
)
from giwrvu.web.settings import DESTINATIONS, PAGES, page_data
from giwrvu.web.visits import register_visits
from giwrvu.web.wording import FLAGS, MODIFIER_NAMES, UNKNOWN, Picker, Prompts

WEB = Path(__file__).parent
TEMPLATES = Jinja2Templates(directory=WEB / "templates")
LOCAL = "127.0.0.1"


def _warning_parts(text, findings):
    cursor = 0
    for finding in findings:
        yield text[cursor : finding.start], False
        yield text[finding.start : finding.end], True
        cursor = finding.end
    yield text[cursor:], False


def create_app(
    database: Path | None = None,
    *,
    root: Path = PROJECT_ROOT,
    second_reader=None,
    reader_timeout=25,
    desktop=None,
    quit_request=None,
) -> FastAPI:
    database = database or root / DATABASE_PATH
    new_log = initialize(database)
    with connect(database) as db:
        demo = bool(
            db.execute("SELECT 1 FROM sites WHERE name=?", (DEMO_SITE,)).fetchone()
        )
        if not demo:
            data = desktop.store.data if desktop else root / "private/data"
            pin_date_precision(db, new_log, data, root)
        prefs = dict(
            db.execute(
                "SELECT name,value FROM app_settings WHERE name LIKE 'desktop.%'"
            )
        )
    if desktop and demo:
        desktop.demo = True
        desktop.messages.disabled = True
        desktop.usage.disabled = True
        desktop.sharing.preview = True
    if desktop:
        quit_request = None if desktop.demo or desktop.preview else desktop.quit
    if demo:
        quit_request = None
    usage_log = desktop.usage if desktop and not desktop.usage.disabled else None
    tour = desktop.tour if desktop and desktop.demo and demo else None
    in_browser = bool(desktop and desktop.in_browser)
    browser_day = desktop.today if in_browser else None
    if in_browser:
        settings = practice_settings(root)
    elif demo:
        settings = demo_settings(root, database)[1]
    else:
        settings = load_settings(root, data=data)
    settings = replace(
        settings,
        date_precision=prefs.get("desktop.precision", settings.date_precision),
    )
    if desktop and not demo:
        reader_timeout = int(prefs.get("desktop.timeout", reader_timeout))
    catalog = load_catalog(root / "catalog")
    reviewer = Review(database, catalog, settings, usage_log=usage_log)
    if tour:
        tour.history = reviewer.history
    with connect(database) as db:
        db.execute("BEGIN IMMEDIATE")
        reviewer.refresh_credit(db)
    picker = Picker(catalog)
    prompts = Prompts(root / "catalog/prompts.csv")
    reviewer.describe = partial(
        step_message, catalog=catalog, prompts=prompts, settings=settings
    )
    guidebook = Guide(root / "catalog/learn.csv")
    help_index = Help(guidebook)
    worker = readers.BackgroundReader(
        database, root, catalog, second_reader, reader_timeout
    )
    worker.usage_log = usage_log

    @asynccontextmanager
    async def lifespan(app):
        try:
            if usage_log:
                desktop.delivery.open(desktop.sharing, desktop.messages)
            yield
        finally:
            if desktop:
                desktop.delivery.stop()
                desktop.clear_quit()
            reviewer.history.clear()
            if desktop and desktop.demo_server:
                await run_in_threadpool(desktop.demo_server.close)
            if desktop and desktop.reader:
                await run_in_threadpool(desktop.reader.close)
            await run_in_threadpool(worker.close)
            if desktop:
                await run_in_threadpool(desktop.usage.close)

    app = FastAPI(
        lifespan=lifespan,
        openapi_url=None,
        docs_url=None,
        redoc_url=None,
        telemetry={
            "tracing": False,
            "metrics": False,
            "logs": False,
            "auto_configure": False,
        },
    )
    app.state.reader = worker
    app.state.desktop = desktop
    app.mount("/static", StaticFiles(directory=WEB / "static"), name="static")

    async def local_only(request: Request, call_next):
        if request.method == "POST":
            origin = request.headers.get("origin")
            if (
                origin and origin != f"http://{request.headers['host']}"
            ) or request.headers.get("sec-fetch-site") == "cross-site":
                return PlainTextResponse("Use the local Add cases page.", 403)
        if desktop and (guard := desktop.guard(request)):
            return guard
        try:
            response = await call_next(request)
        except Exception as exc:
            if not desktop:
                raise
            from giwrvu.desktop.web import error_page

            page = error_page(request.url.path)
            incident = desktop.error(exc, page)
            # Stay independent of the database and ordinary page loading.
            response = TEMPLATES.TemplateResponse(
                request,
                "crash.html",
                {
                    "page": page,
                    "incident": incident,
                    "technical": True,
                    "automatic": bool(incident and desktop.sharing.errors_since),
                },
                status_code=500,
                headers={"X-GI-Crash": "1"},
            )
        response.headers["Cache-Control"] = "no-store"
        response.headers["Referrer-Policy"] = "same-origin"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; object-src 'none'; frame-ancestors 'none'; "
            "base-uri 'none'; form-action 'self'"
        )
        return response

    def render(request, template, title, status=200, **values):
        active = tour if tour and tour.active else None
        if (
            active
            and request.method == "GET"
            and status == 200
            and "x-gi-probe" not in request.headers
        ):
            active.opened(request.url.path, values)
        with connect(database) as db:
            release = (
                (
                    values.get("contract") or read_contract(db, settings)
                ).fee_schedule_release
                if demo
                else settings.fee_schedule_release
            )
            due = due_count(db, datetime.now(UTC).astimezone().date())
            pending = values.pop("pending_badge", None)
            if pending is None:
                pending = db.execute(
                    "SELECT count(*) FROM cases WHERE status!='confirmed' AND flag_level!='clear'"
                ).fetchone()[0]
        full_page = (
            desktop
            and request.method == "GET"
            and status == 200
            and "hx-request" not in request.headers
            and "x-gi-probe" not in request.headers
            and template
            in {
                "add.html",
                "review.html",
                "month.html",
                "summary.html",
                "visits.html",
                "credentials.html",
                "guide_page.html",
                "settings.html",
                "recalculate.html",
                "accuracy.html",
                "setup.html",
                "update.html",
                "outgoing.html",
                "feedback.html",
                "hospital_lines.html",
            }
        )
        offer, updated = desktop.page_update() if full_page else (None, False)
        response = TEMPLATES.TemplateResponse(
            request,
            template,
            dict(
                title=title,
                pending=pending,
                due=due,
                procedures=PROCEDURES,
                headings=PROCEDURES
                | {
                    "imaging": "Imaging",
                    "sedation": "Sedation",
                    "unlisted": "Unlisted procedures",
                },
                question=prompts,
                guidebook=guidebook,
                modifier_names=MODIFIER_NAMES,
                picker=picker,
                no_match=FLAGS["needs:unmapped"].sentence,
                levels=LEVELS,
                demo=demo,
                in_browser=in_browser,
                desktop=desktop,
                can_quit=quit_request is not None,
                update_offer=offer,
                update_finished=updated,
                tour=active,
                release=release,
                **values,
            ),
            status_code=status,
        )
        if full_page:
            desktop.check_updates(background=True)
            if usage_log:
                usage_log.emit("page_opened", page=title)
        return response

    @app.post("/desktop/quit")
    def quit_log(request: Request):
        if quit_request is None:
            return PlainTextResponse("Quit is unavailable here.", 403)
        response = TEMPLATES.TemplateResponse(request, "closed.html")
        worker.cancel()
        quit_request()
        return response

    @app.get("/")
    def home(request: Request):
        if tour and tour.active:
            return RedirectResponse(tour.destination, 303)
        if desktop and not demo:
            if desktop.available:
                return RedirectResponse("/update", 303)
            if desktop.return_to != "/":
                destination = desktop.return_to
                if "x-gi-probe" not in request.headers:
                    desktop.return_to = "/"
                return RedirectResponse(destination, 303)
            if desktop.step <= 7:
                return RedirectResponse("/setup", 303)
        with connect(database) as db:
            filled = db.execute("SELECT 1 FROM cases LIMIT 1").fetchone()
        return RedirectResponse("/review" if filled else "/add", 303)

    def entry(
        request,
        *,
        text="",
        site_id="",
        service_date="",
        context="",
        findings=(),
        accepted=(),
        preview=False,
        cards=(),
        error="",
    ):
        with connect(database) as db:
            sites = db.execute(
                "SELECT site_id, name FROM sites ORDER BY site_id"
            ).fetchall()
        partial = request.headers.get("HX-Request") == "true"
        return render(
            request,
            "form.html" if partial else "add.html",
            "Add cases",
            status=400 if error and not partial else 200,
            sites=sites,
            preview=preview,
            cards=cards,
            site_id=site_id,
            service_date=service_date
            or (browser_day or datetime.now(UTC).astimezone().date()).isoformat(),
            precision=settings.date_precision,
            context=context,
            text=text,
            findings=findings,
            parts=_warning_parts(text, findings),
            accepted=accepted,
            error=error,
        )

    @app.get("/add")
    def add(request: Request):
        if tour and tour.active and tour.step == 1:
            return entry(request, **tour.entry())
        with connect(database, read_only=True) as db:
            last = dict(
                db.execute(
                    "SELECT name,value FROM app_settings WHERE name IN ('entry.site','entry.context')"
                )
            )
        return entry(
            request,
            site_id=last.get("entry.site", ""),
            context=last.get("entry.context", ""),
        )

    @app.post("/add")
    def submit(
        request: Request,
        text: Annotated[str, Form()] = "",
        site_id: Annotated[str, Form()] = "",
        service_date: Annotated[str, Form()] = "",
        context: Annotated[str, Form()] = "",
        action: Annotated[str, Form()] = "save",
        accepted: Annotated[list[str] | None, Form()] = None,
    ):
        if action not in ("preview", "save"):
            return PlainTextResponse("Choose Save or Look up.", 400)
        fields = {
            "preview": action == "preview",
            "text": text,
            "site_id": site_id,
            "service_date": service_date,
            "context": context,
        }
        try:
            day = date.fromisoformat(service_date)
            result = intake(
                text,
                int(site_id),
                day,
                context or None,
                accepted=accepted or (),
                database=database,
                settings=settings,
                use_contract=True,
                catalog=catalog,
                preview=action == "preview",
            )
        except (ValueError, OverflowError):
            return entry(
                request,
                **fields,
                error="Check the case text, site, date and procedure type.",
            )
        if result.findings:
            return entry(
                request, **fields, findings=result.findings, accepted=accepted or ()
            )
        if action == "preview":
            cards = preview_cards(result.previews, catalog)
            for card in cards:
                card["checklist"] = prompts.checklist(card["asked"])
            return entry(request, **fields, cards=cards)
        with connect(database) as db:
            db.executemany(
                "INSERT OR REPLACE INTO app_settings VALUES (?,?)",
                [("entry.site", site_id), ("entry.context", context)],
            )
        if usage_log:
            for key in result.case_ids:
                usage_log.case(key, "case_added")
        worker.enqueue(result.case_ids)
        if tour and tour.active and tour.step == 1:
            tour.added(result.case_ids[0])
            return RedirectResponse(tour.destination, 303)
        target = f"/review?case_id={result.case_ids[0]}"
        if request.headers.get("HX-Request") == "true":
            return Response(headers={"HX-Redirect": target})
        return RedirectResponse(target, 303)

    def edit_fields(card, edit, findings, query):
        if edit is not None:
            card["form"] = edit
            card["findings"] = findings
            card["warning_parts"] = _warning_parts(edit.get("text", ""), findings)
            card["additions"] = [
                (
                    value,
                    catalog.actions[value[7:]][0].label
                    if value.startswith("action:") and value[7:] in catalog.actions
                    else value[5:],
                )
                for value in edit["addition"]
            ]
        if query is not None:
            card["matches"] = picker.matches(query, card["context"])
            card["query"] = query

    def queue(
        request,
        case_id,
        *,
        error="",
        focus=None,
        move="",
        query=None,
        edit=None,
        findings=(),
        deletion=None,
    ):
        if request.query_params.get("summary") == "1":
            return summary(
                request,
                focus=case_id,
                move=move,
                edit=edit,
                findings=findings,
                query=query,
                error=error,
            )
        partial = request.headers.get("HX-Request") == "true"
        with reviewer.history.lock, connect(database) as db:
            db.execute("BEGIN")
            snapshot = review_page(
                db,
                case_id,
                catalog,
                contract=read_contract(db, settings),
                today=browser_day,
            )
            step = reviewer.history.available(db)
            undo = undo_info(step)
            for card in snapshot["cards"]:
                card["checklist"] = prompts.checklist(card["asked"])
                if card["id"] == focus:
                    card["editing"] = move.partition("-")[0] in {"edit", "modifier"}
                    card["deletion"] = deletion
                    focus_change(card, move, step)
                    edit_fields(card, edit, findings, query)
        cards = snapshot["cards"]
        next_id = next(
            (
                c["id"]
                for c in cards
                if c["status"] != "confirmed" and not c.get("waiting")
            ),
            None,
        )
        if move == "next":
            focus = next_id
        practice_card = None
        if tour and tour.active:
            if tour.step in (3, 4, 5):
                practice_card = next((c for c in cards if c["id"] == tour.target), None)
                if practice_card:
                    focus = tour.target
                    next_id = None
            if any(c["id"] == focus and c.get("waiting") for c in cards):
                focus = None
        opened = None if move == "closed" else focus or next_id
        if usage_log and "x-gi-probe" not in request.headers:
            usage_log.review(cards, opened)
        return render(
            request,
            "queue.html" if partial else "review.html",
            "Review",
            status=409 if error and not partial else 200,
            error=error,
            focus=focus,
            opened=opened,
            feedback_case=next(
                (c["reference"] for c in cards if c["id"] == opened), None
            ),
            practice_card=practice_card,
            move=move,
            undo=undo,
            sharing_overdue=desktop
            and not demo
            and not desktop.demo
            and desktop.sharing.overdue(),
            partial=partial,
            **snapshot,
        )

    @app.get("/review")
    def review(request: Request, case_id: int | None = None, move: str = ""):
        return queue(request, case_id, focus=case_id if move else None, move=move)

    @app.get("/review/readings")
    def readings(
        request: Request, case_id: int, waiting: Annotated[list[int], Query()]
    ):
        # Most ticks need only a state check. Read the result and group counts
        # from the same snapshot when one or more readings are complete.
        with connect(database, read_only=True) as db:
            db.execute("BEGIN")
            if not db.execute(
                """SELECT 1 FROM case_readings
                   WHERE case_id IN (SELECT value FROM json_each(?))
                     AND reader_state!='pending' LIMIT 1""",
                (json.dumps(waiting),),
            ).fetchone():
                return Response(status_code=204)
            snapshot = review_page(
                db,
                case_id,
                catalog,
                contract=read_contract(db, settings),
                today=browser_day,
            )
        requested = set(waiting)
        finished = [
            card
            for card in snapshot["cards"]
            if card["id"] in requested and not card.get("waiting")
        ]
        for card in finished:
            card["checklist"] = prompts.checklist(card["asked"])
        if usage_log:
            usage_log.review(finished, opened=None)
        return render(
            request,
            "readings.html",
            "Review",
            finished=finished,
            practice_card=tour and tour.active and tour.step in (3, 4, 5),
            **snapshot,
        )

    @app.get("/accuracy")
    def accuracy(request: Request):
        with connect(database, read_only=True) as db:
            months = labels.accuracy(db)
        return render(
            request,
            "accuracy.html",
            "Accuracy",
            months=months,
            estimate=labels.estimate(months),
            tiers=labels.TIERS,
        )

    @app.post("/settings/export-labels")
    def export_confirmed():
        from giwrvu.desktop.web import export_file

        with TemporaryDirectory() as folder:
            name = datetime.now(UTC).strftime("GI-Log-confirmed-%Y%m%d-%H%M%S%f.csv")
            path = Path(folder) / name
            with connect(database, read_only=True) as db:
                labels.export(db, path)
            result = export_file(path, repository=root, anchor="export")
            if not path.exists() or result.status_code != 200:
                return result
            return Response(
                path.read_bytes(),
                media_type="text/csv",
                headers={"Content-Disposition": f'attachment; filename="{name}"'},
            )

    pages = PAGES
    if in_browser:
        pages = {key: PAGES[key] for key in ("contract", "coding", "advanced")}

    @app.get("/settings")
    def preferences(request: Request, section: str = "", saved: str = ""):
        if section and section not in PAGES:
            return PlainTextResponse("Choose a Settings page.", 404)
        return settings_page(
            request, section or DESTINATIONS.get(saved, ""), saved=saved
        )

    def settings_page(request, section, *, saved="", error="", focus=""):
        if section and section not in pages:
            return RedirectResponse("/settings", 303)
        installed = desktop if desktop and not demo and not desktop.demo else None
        with connect(database, read_only=True) as db:
            db.execute("BEGIN")
            values = page_data(db, section, settings, catalog, prompts, installed)
        return render(
            request,
            "settings.html",
            "Settings",
            status=400 if error else 200,
            error=error,
            saved=saved,
            settings_focus=focus,
            section=section,
            pages=pages,
            precision=settings.date_precision,
            **values,
        )

    def save_dates(precision):
        nonlocal settings
        with connect(database) as db:
            db.execute(
                "INSERT OR REPLACE INTO app_settings VALUES ('desktop.precision',?)",
                (precision,),
            )
        settings = replace(settings, date_precision=precision)
        reviewer.settings = settings

    @app.post("/settings/dates")
    def change_dates(request: Request, precision: str = Form("")):
        if precision not in ("day", "month", "year"):
            return settings_page(
                request, "coding", error="Choose day, month or year.", focus="dates"
            )
        save_dates(precision)
        return RedirectResponse("/settings?section=coding&saved=dates#dates", 303)

    if not demo and not (desktop and (desktop.demo or desktop.preview)):
        from giwrvu.web import recalculate

        recalculate.register(app, render, reviewer, desktop)
        if desktop:
            from giwrvu.desktop import medicare_web

            medicare_web.register(app, render, reviewer, desktop)

    def save_preferences(request, group, fields):
        section = DESTINATIONS[group]
        focus = "reader-folder" if group == "reader" else group
        if group == "agreed" and fields.get("row", "").isdecimal():
            focus = f"agreement-{fields['row']}"
        try:
            with connect(database) as db:
                if group == "coding":
                    save_coding_defaults(db, catalog, fields)
                elif group == "reader":
                    readers.configure(db, fields.get("folder", ""))
                elif group == "agreed":
                    reviewer.update_agreements(db, fields)
                else:
                    db.execute("BEGIN IMMEDIATE")
                    previous = read_contract(db, settings)
                    updated = save_contract(db, settings, fields)
                    if updated.fee_schedule_release != previous.fee_schedule_release:
                        reviewer.refresh_references(db)
                    elif updated.credit_mode != previous.credit_mode:
                        reviewer.refresh_credit(db)
        except ValueError as exc:
            return settings_page(request, section, error=str(exc), focus=focus)
        if group == "reader":
            if desktop and not demo:
                if desktop.reader.busy:
                    desktop.reader.cancelled.set()
                desktop.reader.status = ""
                desktop.save(
                    "disabled", "no" if fields.get("folder", "").strip() else "yes"
                )
            worker.reload()
        if group in ("coding", "contract"):
            focus = group + "-saved"
        return RedirectResponse(
            f"/settings?section={section}&saved={group}#{focus}", 303
        )

    @app.post("/settings/reader")
    @app.post("/settings/agreed")
    @app.post("/settings/contract")
    @app.post("/settings/coding")
    async def save_choices(request: Request):
        group = request.url.path.rsplit("/", 1)[-1]
        fields = {k: v for k, v in (await request.form()).items() if isinstance(v, str)}
        return await run_in_threadpool(save_preferences, request, group, fields)

    @app.post("/settings/aliases/{alias_id}/delete")
    def delete_alias(alias_id: int):
        with connect(database) as db:
            db.execute("DELETE FROM personal_aliases WHERE alias_id=?", (alias_id,))
        return RedirectResponse("/settings?section=coding#aliases", 303)

    @app.post("/settings/hospital-values/{rule_id}/delete")
    def delete_hospital_value(rule_id: int):
        with connect(database) as db:
            db.execute("DELETE FROM hospital_values WHERE rule_id=?", (rule_id,))
        return RedirectResponse("/settings?section=contract#hospital-values", 303)

    @app.post("/settings/comparisons/{answer_id}/undo")
    def undo_comparison(answer_id: int):
        with connect(database) as db:
            db.execute("DELETE FROM comparison_answers WHERE answer_id=?", (answer_id,))
        return RedirectResponse("/settings?section=advanced#comparisons", 303)

    @app.post("/settings/reviews/{review_id}/undo")
    def undo(review_id: int):
        with connect(database) as db:
            db.execute("DELETE FROM reviewed_rows WHERE review_id=?", (review_id,))
        return RedirectResponse("/settings?section=advanced#reviews", 303)

    @app.get("/help")
    @app.get("/guide")
    def guide_page(request: Request):
        return help_page(request)

    @app.post("/help")
    def ask(request: Request, question: str = Form("")):
        return help_page(request, question.strip()[:2000])

    if not desktop:
        # Only the installed app has a feedback sender.
        @app.post("/help/feedback")
        def question_draft(request: Request, question: str = Form("")):
            return render(
                request, "feedback.html", "Give feedback", text=question[:2000]
            )

    def help_page(request, question=None):
        example = example_card(root, practice=in_browser)
        results = help_index.search(question) if question else []
        return render(
            request,
            "guide_page.html",
            "Help" if request.url.path == "/help" else "Guide",
            groups=help_index.groups,
            asked_text=question,
            matches=[help_index.pages[key] for key in results],
            guide_match=help_index.guide_match(question) if question else None,
            cards=[example],
            card=example,
            example=True,
            guidance=[*FLAGS.values(), UNKNOWN],
        )

    @app.post("/review/{case_id}/note")
    def note(
        request: Request,
        case_id: int,
        note: Annotated[str, Form()] = "",
        accepted: Annotated[list[str] | None, Form()] = None,
    ):
        try:
            findings = reviewer.note(case_id, note, accepted or ())
        except ReviewError as exc:
            return PlainTextResponse(str(exc), 409)
        if not findings and request.headers.get("HX-Request") != "true":
            return RedirectResponse(
                f"/review?case_id={case_id}&move=note#notes-{case_id}", 303
            )
        return render(
            request,
            "note.html",
            "Review",
            card={"id": case_id, "note": note},
            findings=findings,
            parts=_warning_parts(note, findings),
            accepted=accepted or (),
            saved=not findings,
        )

    @app.post("/review/{case_id}/complexity")
    def complexity(
        request: Request,
        case_id: int,
        duration_minutes: Annotated[str, Form()] = "",
        complex_reason: Annotated[str, Form()] = "",
        marked: Annotated[bool, Form(alias="complex")] = False,
        accepted: Annotated[list[str] | None, Form()] = None,
    ):
        error = ""
        findings = []
        try:
            findings = reviewer.complexity(
                case_id,
                duration_minutes.strip(),
                marked,
                complex_reason,
                accepted or (),
            )
        except ReviewError as exc:
            error = str(exc)
        if not error and not findings and request.headers.get("HX-Request") != "true":
            return RedirectResponse(
                f"/review?case_id={case_id}&move=complexity#effort-{case_id}", 303
            )
        with connect(database, read_only=True) as db:
            case = db.execute(
                "SELECT details FROM cases WHERE case_id=?", (case_id,)
            ).fetchone()
        return render(
            request,
            "complexity.html",
            "Review",
            status=400
            if error and request.headers.get("HX-Request") != "true"
            else 200,
            card={
                "id": case_id,
                "duration": duration_minutes,
                "typical": catalog.typical(case["details"]) if case else None,
                "complex": marked,
                "reason": complex_reason,
            },
            error=error,
            findings=findings,
            parts=_warning_parts(complex_reason, findings),
            accepted=accepted or (),
            saved=not error and not findings,
            open_panel=True,
        )

    @app.post("/review/{case_id}/shown")
    def shown(case_id: int, question: str = Form("")):
        if usage_log:
            usage_log.shown(case_id, question)
        return Response(status_code=204)

    @app.get("/review/{case_id}/delete")
    def confirm_delete(request: Request, case_id: int):
        try:
            case = reviewer.deletion(case_id)
        except ReviewError as exc:
            return PlainTextResponse(str(exc), 409)
        return queue(request, case_id, focus=case_id, move="delete", deletion=case)

    @app.post("/review/{case_id}/delete")
    def delete_case(
        request: Request,
        case_id: int,
        revision: str = Form(""),
        confirmation: str = Form(""),
    ):
        try:
            reviewer.delete(case_id, int(revision), confirmation)
        except ReviewError as exc:
            error = str(exc)
        except (ValueError, OverflowError, sqlite3.Error):
            error = "Could not delete this case. Return to Review and try again."
        else:
            error = ""
        if request.query_params.get("summary") == "1":
            return summary(
                request,
                focus=case_id,
                move="delete" if error else "deleted",
                error=error,
            )
        if error:
            return PlainTextResponse(error, 409)
        return RedirectResponse("/review?move=open", 303)

    @app.post("/review/{case_id}/edit")
    async def edit_case(request: Request, case_id: int):
        form = await request.form()
        fields = {k: v for k, v in form.items() if isinstance(v, str)}
        for name in ("accepted", "addition"):
            fields[name] = [v for v in form.getlist(name) if isinstance(v, str)]
        move = "open"
        intent = fields.pop("intent", "")
        query = fields.pop("query", "").strip()
        action = fields.pop("action", "")
        render_edit = partial(
            queue, request, case_id, focus=case_id, move="edit", edit=fields
        )
        try:
            if intent == "cancel":
                if request.query_params.get("summary") == "1":
                    return await run_in_threadpool(
                        summary, request, focus=case_id, move="cancel"
                    )
            elif intent == "reset":
                fields.update(reset="yes", addition=[])
                return await run_in_threadpool(render_edit)
            elif intent.startswith(("remove_", "change_", "discard_")):
                kind, number = intent.split("_", 1)
                if not number.isdecimal():
                    raise ValueError
                if kind == "discard":
                    fields["addition"].pop(int(number))
                elif kind == "change":
                    fields["change"] = number
                else:
                    fields[intent] = "yes"
                return await run_in_threadpool(render_edit)
            else:
                if action:
                    if action not in catalog.actions:
                        raise ReviewError("Choose a listed procedure.")
                    fields["addition"].append("action:" + action)
                elif query and not fields.get("reset"):
                    if CODE.fullmatch(query.upper()) and (
                        not query.isalpha()
                        or "code" in fields
                        or not picker.matches(query, None)
                    ):
                        fields["addition"].append("code:" + query.upper())
                    else:
                        return await run_in_threadpool(render_edit, query=query)
                if intent != "save":
                    return await run_in_threadpool(render_edit)
                result = await run_in_threadpool(reviewer.save_edit, case_id, fields)
                if isinstance(result, list):
                    return await run_in_threadpool(render_edit, findings=result)
                if result == "reread":
                    await run_in_threadpool(worker.enqueue, [case_id])
                elif result == "saved" and fields.get("change"):
                    move = f"change-{int(fields['change'])}"
                if tour and tour.active:
                    if result != "unchanged":
                        units = next(
                            (v for k, v in fields.items() if k.startswith("units_")),
                            None,
                        )
                        tour.reviewed(
                            case_id, "reset" if fields.get("reset") else "units", units
                        )
                    return RedirectResponse(tour.destination, 303)
        except ReviewError as exc:
            return await run_in_threadpool(render_edit, error=str(exc))
        except (IndexError, ValueError, OverflowError):
            return await run_in_threadpool(
                render_edit, error="Check the values and try again."
            )
        if request.query_params.get("summary") == "1":
            return await run_in_threadpool(
                summary, request, focus=case_id, move="saved"
            )
        if request.headers.get("HX-Request") != "true":
            return RedirectResponse(
                f"/review?case_id={case_id}&move={move}#case-{case_id}", 303
            )
        return await run_in_threadpool(
            queue, request, case_id, focus=case_id, move=move
        )

    @app.post("/review/{case_id}/{operation}")
    async def change(request: Request, case_id: int, operation: str):
        form = await request.form()
        fields = {k: v for k, v in form.items() if isinstance(v, str)}
        editor = fields.pop("editor", "")
        editor = int(editor) if editor.isdecimal() and len(editor) <= 18 else None
        if operation == "add" and "query" in fields:
            query = fields.pop("query").strip()
            if not fields.get("action"):
                if CODE.fullmatch(query.upper()) and (
                    not query.isalpha()
                    or "code" in fields
                    or not picker.matches(query, None)
                ):
                    operation, fields["code"] = "manual", query
                else:
                    return await run_in_threadpool(
                        queue,
                        request,
                        case_id,
                        focus=case_id,
                        move="edit-add",
                        query=query,
                    )
        if operation == "units" and "set_units" in fields:
            fields["units"] = fields.pop("set_units")
        error = ""
        confirmed = False
        try:
            if operation == "undo":
                undone = await run_in_threadpool(
                    reviewer.undo_step, fields.get("undo", ""), case_id
                )
                if undone is None:
                    if request.query_params.get("summary") == "1":
                        return await run_in_threadpool(
                            summary, request, focus=case_id, move="deleted"
                        )
                    return RedirectResponse("/review", 303)
                case_id, editor = undone.key, undone.editor
                before = undone.before[case_id]
                if (
                    before.row["raw_text"] != undone.after[case_id].row["raw_text"]
                    and before.reading.get("reader_state") == "pending"
                ):
                    await run_in_threadpool(worker.enqueue, [case_id])
            elif operation == "confirm_clear":
                await run_in_threadpool(
                    reviewer.confirm_clear, case_id, int(fields.get("expected", ""))
                )
            else:
                revision = int(fields.pop("revision")) if "revision" in fields else None
                for reserved in ("operation", "case_id", "self"):
                    fields.pop(reserved, None)
                confirmed = await run_in_threadpool(
                    reviewer.change,
                    case_id,
                    operation,
                    revision=revision,
                    editor=editor,
                    **fields,
                )
        except ReviewError as exc:
            error = str(exc)
        except (ValueError, OverflowError):
            error = "Check the values and try again."
        if operation == "undo" and request.query_params.get("summary") == "1":
            return await run_in_threadpool(
                summary, request, focus=case_id, move="undo", error=error
            )
        if not error and operation == "context":
            await run_in_threadpool(worker.enqueue, [case_id])
        move = "answer"
        if confirmed or operation in {"confirm_clear", "later"}:
            move = "next"
        elif operation == "reopen" or (
            operation in {"reader_choice", "reader_audit"}
            and fields.get("decision") in {"neither", "edit"}
        ):
            move = "edit"
        elif operation in {"undo", "resume"}:
            move = "open"
        elif operation == "change_answer" and not error:
            move = f"change-{int(fields['index'])}"
        if error:
            move = "later" if operation == "later" else "error"
        if editor is not None and not (operation == "undo" and error):
            action = undone.operation if operation == "undo" else operation
            panel = (
                "modifier" if action in {"modifier_add", "modifier_remove"} else "edit"
            )
            move = (
                "edit-add"
                if operation == "undo" and not editor
                else f"{panel}-{editor}"
            )
        if tour and tour.active and not error:
            tour.reviewed(case_id, operation, fields.get("units"))
            if operation != "reopen":
                return RedirectResponse(tour.destination, 303)
        if not error and request.headers.get("HX-Request") != "true":
            target = f"/review?case_id={case_id}&move={move}"
            if move == "edit-add":
                target += f"#edit-{case_id}"
            elif editor is not None:
                target += "#edit-focus"
            elif operation in {"change_answer", "undo", "reopen"}:
                target += f"#case-{case_id}"
            return RedirectResponse(target, 303)
        return await run_in_threadpool(
            queue, request, case_id, error=error, focus=case_id, move=move
        )

    # The demo and preview use a separate practice log seeded in a future month.
    practice = None
    if not in_browser and (demo or (desktop and desktop.preview)):
        practice = practice_day(settings.fee_schedule_release if demo else "SAMPLE")
    summary = register_month(
        app, reviewer, render, edit_fields, save_dates, practice, browser_day
    )
    register_hospital(app, database, lambda: settings, render)
    register_visits(
        app,
        database,
        lambda: settings,
        root / "catalog/visits.csv",
        render,
        _warning_parts,
    )

    register_credentials(app, database, root, render)
    if desktop:
        desktop.register(app, render, worker, reviewer, save_dates)

    # Run the local request checks before Medicare can serve an auto-retrying page.
    app.add_middleware(
        TrustedHostMiddleware, allowed_hosts=[LOCAL, "localhost", "testserver"]
    )
    app.middleware("http")(local_only)
    return app


def serve(database=None, *, root=PROJECT_ROOT, host=LOCAL, port=8000, testing=False):
    if host != LOCAL and not testing:
        raise ValueError("The tracker only listens on 127.0.0.1.")

    def stop():
        server.should_exit = True

    config = uvicorn.Config(
        create_app(database, root=root, quit_request=stop),
        host=host,
        port=port,
        access_log=False,
        proxy_headers=False,
    )
    server = uvicorn.Server(config)
    server.run()
