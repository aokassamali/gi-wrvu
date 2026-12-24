"""In-memory mapping preview and explicit import of a local hospital report."""

import json
import re
from urllib.parse import unquote

from fastapi import Request
from fastapi.responses import PlainTextResponse
from starlette.concurrency import run_in_threadpool

from giwrvu.contract import read_contract
from giwrvu.intake import connect
from giwrvu.reports.hospital_csv import FIELDS, REQUIRED, columns, import_lines
from giwrvu.reports.hospital_lines import discrepancies
from giwrvu.web.month import number


def register_hospital(app, database, current_settings, render):
    def show(request, period, imported=None):
        settings = current_settings()
        with connect(database, read_only=True) as db:
            db.execute("BEGIN")
            periods = [
                r[0]
                for r in db.execute(
                    "SELECT DISTINCT substr(service_date,1,7) FROM hospital_lines ORDER BY 1 DESC"
                )
            ]
            if not period and periods:
                period = periods[0]
            if period and not re.fullmatch(r"[0-9]{4}(?:-(?:0[1-9]|1[0-2]))?", period):
                return PlainTextResponse("Choose a service month or year.", 400)
            contract = read_contract(db, settings)
            comparison = discrepancies(db, period, contract) if period else None
        return render(
            request,
            "hospital_results.html" if imported else "hospital_lines.html",
            "Month",
            period=period,
            periods=periods,
            imported=imported,
            comparison=comparison,
            precision=settings.date_precision,
            number=number,
            mode=contract.credit_mode,
        )

    @app.get("/month/lines")
    def report(request: Request, period: str = ""):
        return show(request, period)

    def process(request, raw):
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            return PlainTextResponse("Choose a UTF-8 CSV.", 400)
        if request.url.path.endswith("/columns"):
            try:
                headers = columns(text)
            except ValueError as exc:
                return PlainTextResponse(str(exc), 400)
            return render(
                request,
                "hospital_mapping.html",
                "Month",
                headers=headers,
                fields=FIELDS,
                required=REQUIRED,
            )

        try:
            mapping = json.loads(unquote(request.headers.get("x-column-map", "")))
            if not isinstance(mapping, dict):
                raise TypeError
        except (TypeError, ValueError):
            return PlainTextResponse("Choose the columns before importing.", 400)
        try:
            with connect(database) as db:
                result = import_lines(
                    db, text, mapping, current_settings().date_precision
                )
        except ValueError as exc:
            return PlainTextResponse(str(exc), 400)
        return show(request, result.periods[-1], result)

    @app.post("/month/lines/columns")
    @app.post("/month/lines")
    async def upload(request: Request):
        # A raw body avoids multipart temporary files, even for a large upload.
        return await run_in_threadpool(process, request, await request.body())
