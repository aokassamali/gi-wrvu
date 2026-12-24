"""Local, preview-first visit entry. Only explicit saves update the log."""

import hashlib
import json
from dataclasses import replace
from datetime import UTC, datetime

from fastapi import Request
from fastapi.responses import PlainTextResponse, RedirectResponse
from starlette.concurrency import run_in_threadpool

from giwrvu.contract import read_contract
from giwrvu.engine.resolve import flag_message
from giwrvu.engine.visits import (
    VisitInput,
    allows_ongoing,
    evaluate,
    load_visits,
    replacement_choices,
    reporting_group,
)
from giwrvu.intake import connect
from giwrvu.preferences import reviewed_rows
from giwrvu.privacy import identifiers
from giwrvu.visits import (
    PRECISION,
    current_price,
    get_visit,
    remember_visit,
    save_visit,
    visit_date,
)
from giwrvu.web.month import number


def _entry(fields, day):
    raw = fields.get("minutes", "").strip()
    if raw and (not raw.isdecimal() or len(raw) > 9):
        raise ValueError("Enter whole minutes.")
    return VisitInput(
        day,
        fields.get("setting", "office"),
        fields.get("kind", ""),
        fields.get("basis", "time"),
        fields.get("payer", ""),
        int(raw) if raw else None,
        fields.get("mdm", ""),
        fields.get("ongoing") == "on",
        fields.get("same_day") == "on",
        fields.get("report_as", ""),
    )


def _edit(row):
    return VisitInput(
        row["service_date"],
        row["consult_setting"] or row["setting"],
        "consult" if row["consult_setting"] else row["kind"],
        row["basis"],
        row["payer"],
        row["minutes"],
        row["mdm"] or "",
        bool(row["ongoing"]),
        bool(row["same_day"]),
        row["kind"] if row["consult_setting"] else "",
    )


def _list(db, day, contract):
    reviewed = reviewed_rows(db)
    visits = []
    for row in db.execute(
        """SELECT v.*,s.name AS site FROM visits v JOIN sites s USING(site_id)
           WHERE service_date=? ORDER BY visit_id DESC""",
        (day,),
    ):
        price = current_price(db, row, contract)
        pending = (
            row["review_key"] and tuple(json.loads(row["review_key"])) not in reviewed
        )
        visits.append(
            dict(
                row,
                display="-".join([row["code"], *json.loads(row["modifiers"])]),
                check=pending,
                credit=price.credited,
            )
        )
    return visits


def _preview_key(result):
    # Detect a changed price or choice between preview and save. The server
    # recomputes every result and never accepts an amount or code from the form.
    return hashlib.sha256(repr(result).encode()).hexdigest()


def register_visits(
    app, database, current_settings, catalog_path, render, warning_parts
):
    catalog = load_visits(catalog_path) if catalog_path.is_file() else {}

    def entry_page(request, fields, accepted):
        settings = current_settings()
        posted = request.method == "POST"
        partial = request.url.path == "/visits/preview"
        saving = posted and not partial and fields.get("action") == "save"
        raw_id = fields.get("visit_id") if posted else request.query_params.get("edit")
        today = datetime.now(UTC).astimezone().date().isoformat()
        with connect(database, read_only=not saving) as db:
            db.execute("BEGIN IMMEDIATE" if saving else "BEGIN")
            visit_id = int(raw_id) if raw_id else None
            saved = get_visit(db, visit_id) if visit_id is not None else None
            precision = settings.date_precision
            if saved:
                precision = next(
                    p for p, n in PRECISION.items() if n == len(saved["service_date"])
                )
            sites = db.execute(
                "SELECT site_id,name FROM sites ORDER BY site_id"
            ).fetchall()
            dates = [
                r[0]
                for r in db.execute(
                    "SELECT DISTINCT service_date FROM visits ORDER BY service_date DESC"
                )
            ]
            if posted:
                if saved and str(saved["revision"]) != fields.get("revision"):
                    return PlainTextResponse(
                        "This visit changed. Reload before editing.", 409
                    )
                day = visit_date(fields.get("service_date", ""), precision)
                entry = _entry(fields, day)
                note = fields.get("note", "")
                site_id = int(fields.get("site_id", "0"))
            elif saved:
                entry = _edit(saved)
                day = entry.service_date
                note = saved["note"]
                site_id = saved["site_id"]
            else:
                selected = request.query_params.get("date") or today
                # Keep older records browsable at their original precision. The new
                # entry form never fabricates a missing month or day for a record.
                if selected in dates:
                    day = selected
                    size = PRECISION[precision]
                    entry = _entry({}, day[:size] if len(day) >= size else today[:size])
                else:
                    day = visit_date(selected, precision)
                    entry = _entry({}, day)
                site_id = sites[0]["site_id"]
                note = ""
            contract = read_contract(db, settings)
            if saved:
                contract = replace(contract, fee_schedule_release=saved["release"])
            result = evaluate(db, catalog, contract, entry)
            if (
                saved
                and result.row
                and saved["code"] == result.row.code
                and tuple(json.loads(saved["modifiers"])) == result.modifiers
            ):
                result.price = current_price(db, saved, contract)
                if result.price.credited is not None:
                    result.reasons = [
                        reason for reason in result.reasons if reason.key != "no_value"
                    ]
            preview_key = _preview_key(result) if result.can_save else ""
            findings = identifiers(note) if saving else []
            error = ""
            status = 200
            if saving and result.can_save:
                if fields.get("preview_key") != preview_key:
                    status = 409
                    error = "The preview changed. Check it before saving."
                elif all(f.token in accepted for f in findings):
                    key = save_visit(
                        db,
                        entry,
                        result,
                        site_id,
                        precision,
                        note=note,
                        accepted=accepted,
                        visit_id=visit_id,
                        revision=fields.get("revision"),
                    )
                    if (
                        fields.get("remember") == "on"
                        and "check:unreviewed" in result.flags
                    ):
                        remember_visit(db, key, catalog)
                    return RedirectResponse(f"/visits?date={day}#visit-{key}", 303)
            elif saving:
                status = 400
            group = reporting_group(catalog, entry)
            visits = _list(db, day, contract)
        return render(
            request,
            "visit_workspace.html" if partial else "visits.html",
            "Visits",
            status=status,
            sites=sites,
            site_id=site_id,
            entry=entry,
            saved=saved,
            precision=precision,
            day=day,
            dates=dates,
            visits=visits,
            choices=list(dict.fromkeys(s for s, k in catalog)),
            kinds=[k for s, k in catalog if s == entry.setting],
            report_as=replacement_choices(catalog)
            if entry.kind == "consult" and entry.payer == "medicare"
            else {},
            visit_levels=catalog.get(group, ()),
            office=group[0] == "office",
            eligible=allows_ongoing(group[0], entry.service_date),
            modifier=contract.visit_modifier,
            result=result,
            preview_key=preview_key,
            number=number,
            review_message=flag_message("check:unreviewed"),
            note=note,
            findings=findings,
            parts=warning_parts(note, findings),
            accepted=accepted,
            error=error,
            remember=fields.get("remember") == "on"
            and fields.get("preview_key") == preview_key,
        )

    def process(request, fields, accepted):
        try:
            return entry_page(request, fields, accepted)
        except (ValueError, OverflowError):
            return PlainTextResponse("Check the visit date, site and entry.", 400)

    @app.get("/visits")
    def page(request: Request):
        return process(request, {}, ())

    @app.post("/visits")
    @app.post("/visits/preview")
    async def submit(request: Request):
        form = await request.form()
        fields = {k: v for k, v in form.items() if isinstance(v, str)}
        return await run_in_threadpool(
            process, request, fields, form.getlist("accepted")
        )

    def update(visit_id, operation, revision):
        with connect(database) as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT service_date,revision FROM visits WHERE visit_id=?", (visit_id,)
            ).fetchone()
            if not row:
                return PlainTextResponse("Visit not found.", 404)
            if str(row["revision"]) != revision:
                return PlainTextResponse(
                    "This visit changed. Reload before continuing.", 409
                )
            if operation == "delete":
                db.execute("DELETE FROM visits WHERE visit_id=?", (visit_id,))
            elif operation == "always":
                try:
                    remember_visit(db, visit_id, catalog)
                except ValueError as error:
                    return PlainTextResponse(str(error), 409)
            else:
                return PlainTextResponse("Choose a visit action.", 400)
        return RedirectResponse(f"/visits?date={row['service_date']}", 303)

    @app.post("/visits/{visit_id}/{operation}")
    async def change(request: Request, visit_id: int, operation: str):
        form = await request.form()
        return await run_in_threadpool(
            update, visit_id, operation, form.get("revision")
        )
