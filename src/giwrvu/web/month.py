"""Month and print share the same credit and hospital comparison calculations."""

from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Annotated

from fastapi import Form, Request
from fastapi.responses import PlainTextResponse, RedirectResponse

from giwrvu.contract import DATE_BASES, change_week, read_contract, releases
from giwrvu.engine.pay import Period, rounded, shift
from giwrvu.intake import connect
from giwrvu.reports.hospital import save_month
from giwrvu.reports.hospital_lines import credit_dates
from giwrvu.reports.month import month_report


def number(amount, signed=False):
    if amount is None:
        return "—"
    value = rounded(Decimal(amount))
    return ("+" if signed and value > 0 else "") + f"{value:,.2f}"


def register_month(app, database, settings, catalog, render):
    @app.get("/month")
    @app.get("/month/print")
    def month_page(request: Request, month: str = ""):
        return display(request, month)

    def display(request, month, *, error="", fields=None):
        printing = request.url.path.endswith("/print")
        today = datetime.now(UTC).astimezone().date()
        with connect(database) as db:
            db.execute("BEGIN")
            contract = read_contract(db, settings)
            if not month:
                latest = db.execute(
                    """SELECT max(m) FROM (
                       SELECT max(substr(service_date,1,7)) AS m FROM cases WHERE length(service_date)>=7
                       UNION ALL SELECT max(substr(service_date,1,7)) FROM visits WHERE length(service_date)>=7
                       UNION ALL SELECT max(substr(week_start,1,7)) FROM call_weeks
                       UNION ALL SELECT max(month) FROM hospital_months
                       )"""
                ).fetchone()[0]
                dates = credit_dates(db, contract.credit_date_basis)
                latest_credit = max(
                    (days[0][:7] for days in dates.values() if days), default=""
                )
                month = max(latest or "", latest_credit) or today.isoformat()[:7]
            try:
                Period.for_month(month, contract.start_month, today=today)
            except (ValueError, OverflowError):
                return PlainTextResponse("Choose a month in YYYY-MM format.", 400)
            report = month_report(db, month, contract, catalog, today=today)
            loaded = set(report.release.split(", ")) <= set(releases(db))
        return render(
            request,
            "month.html",
            "Month",
            status=400 if error else 200,
            hospital_error=error,
            hospital_fields=fields or report.hospital.entry,
            report=report,
            month=month,
            printing=printing,
            include_pay=printing and request.query_params.get("include_pay") == "1",
            loaded=loaded,
            mode=contract.credit_mode,
            credit_basis=DATE_BASES[contract.credit_date_basis],
            hospital_basis=contract.credit_date_basis != "service_date",
            credit_uplift=contract.credit_uplift,
            number=number,
            before=shift(report.period.month, -1).isoformat()[:7],
            after=shift(report.period.month, 1).isoformat()[:7],
        )

    @app.post("/month/hospital")
    def hospital(
        request: Request,
        month: Annotated[str, Form()] = "",
        case_count: Annotated[str, Form()] = "",
        wrvu: Annotated[str, Form()] = "",
        visit_count: Annotated[str, Form()] = "",
        source: Annotated[str, Form()] = "",
    ):
        fields = {
            "case_count": case_count,
            "wrvu": wrvu,
            "visit_count": visit_count,
            "source": source,
        }
        try:
            with connect(database) as db:
                save_month(db, month, **fields)
        except ValueError as exc:
            return display(request, month, error=str(exc), fields=fields)
        return RedirectResponse(f"/month?month={month}#hospital", 303)

    @app.post("/month/weeks")
    def weeks(
        week_start: Annotated[str, Form()] = "",
        operation: Annotated[str, Form()] = "add",
    ):
        try:
            day = date.fromisoformat(week_start)
            if week_start != day.isoformat() or not 3 <= day.year <= 9998:
                raise ValueError
        except ValueError:
            return PlainTextResponse("Choose a valid week start date.", 400)
        try:
            with connect(database) as db:
                change_week(db, day, operation)
        except ValueError as exc:
            return PlainTextResponse(str(exc), 400)
        return RedirectResponse(f"/month?month={week_start[:7]}#call-weeks", 303)
