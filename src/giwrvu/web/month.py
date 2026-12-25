"""Month and print share the same credit and hospital comparison calculations."""

from datetime import UTC, datetime
from decimal import Decimal
from functools import partial
from typing import Annotated
from urllib.parse import urlencode

from fastapi import Form, Request
from fastapi.responses import PlainTextResponse, RedirectResponse

from giwrvu.contract import DATE_BASES, read_contract, releases
from giwrvu.engine.pay import Period, Span, rounded, shift
from giwrvu.intake import connect
from giwrvu.reports.hospital import save_month
from giwrvu.reports.hospital_lines import credit_dates
from giwrvu.reports.month import month_report
from giwrvu.reports.summary import charts, period_types
from giwrvu.web.call_weeks import calendar_view, save_week
from giwrvu.web.summary import ROW_SIZES, SECTIONS, cases_table, navigation, state, url


def number(amount, signed=False):
    if amount is None:
        return "—"
    value = rounded(Decimal(amount))
    return ("+" if signed and value > 0 else "") + f"{value:,.2f}"


def local_today():
    return datetime.now(UTC).astimezone().date()


def register_month(
    app, reviewer, render, edit_fields, save_dates, practice, browser_day=None
):
    database, catalog = reviewer.database, reviewer.catalog

    @app.get("/summary")
    @app.get("/summary/{section}")
    def summary_page(request: Request, section: str = ""):
        if section and section not in SECTIONS and section != "print":
            return PlainTextResponse("Choose a Summary page.", 404)
        return summary(request, section)

    @app.post("/summary/dates")
    def dates(request: Request):
        save_dates("day")
        return RedirectResponse(url(state(request.query_params)) + "#credit-bars", 303)

    @app.post("/summary/rows")
    def rows(request: Request, rows: Annotated[int, Form()]):
        if rows not in ROW_SIZES:
            return PlainTextResponse("Choose a listed number of rows.", 400)
        with connect(database) as db:
            db.execute(
                "INSERT OR REPLACE INTO app_settings VALUES ('summary.rows', ?)",
                (str(rows),),
            )
        return RedirectResponse(
            url(state(request.query_params), rows=rows) + "#cases", 303
        )

    def summary(
        request,
        section="",
        *,
        focus=None,
        move="",
        edit=None,
        findings=(),
        query=None,
        error="",
        fields=None,
        submitted_month=None,
    ):
        args = request.query_params
        today = browser_day or local_today()
        if practice:
            today = max(today, practice)
        fragment = not section and request.headers.get("HX-Request") == "true"
        template = (
            "month.html"
            if section
            else "summary_content.html"
            if fragment
            else "summary.html"
        )
        with reviewer.history.lock, connect(database, read_only=True) as db:
            db.execute("BEGIN")
            options = state(args, db)
            available = releases(db)
            contract = read_contract(db, reviewer.settings, available=available)
            try:
                span = Span.select(options["period"], contract, today, options["month"])
            except (ValueError, OverflowError):
                return PlainTextResponse("Choose a valid period.", 400)
            if contract.rate_per_wrvu is None:
                options["units"] = "work"
            options["month"] = span.month
            values = navigation(span, contract, today)
            if span.first > today:
                template = "summary_content.html" if fragment else "summary.html"
                options["types"] = ""
            else:
                report = month_report(
                    db,
                    span.month,
                    contract,
                    catalog,
                    today=today,
                    span=span,
                    available=available,
                )
                choices = period_types(report)
                requested = options["types"].split(",")
                selected_types = tuple(key for key in choices if key in requested)
                if len(selected_types) == len(choices):
                    selected_types = ()
                options["types"] = ",".join(selected_types)
                values.update(
                    report=report,
                    pending_badge=report.pending_badge,
                    loaded=set(report.release.split(", ")) <= set(available),
                )
                if section == "weeks":
                    try:
                        values["calendar"] = calendar_view(db, args, report, today)
                    except ValueError:
                        return PlainTextResponse("Choose a valid calendar month.", 400)
                if section:
                    entry = submitted_month or args.get("entry")
                    entry = entry if entry in report.hospital.rows else span.month
                    values.update(
                        month=entry,
                        hospital_error=error,
                        hospital_fields=fields,
                    )
                else:
                    values.update(
                        type_choices=choices,
                        selected_types=selected_types,
                        view=charts(report, span, contract, selected_types),
                    )
                    values.update(
                        cases_table(
                            db,
                            reviewer,
                            contract,
                            report,
                            options,
                            args,
                            focus,
                            move,
                            selected_types,
                        )
                    )
                    if values["card"] and not values["card"].get("deletion"):
                        edit_fields(values["card"], edit, findings, query)

        return render(
            request,
            template,
            "Month",
            status=400 if error and section else 200,
            summary=True,
            section=section,
            partial=fragment,
            error=error,
            link=partial(url, options),
            options=options,
            printing=section == "print",
            include_pay=section == "print" and args.get("include_pay") == "1",
            contract=contract,
            precision=reviewer.settings.date_precision,
            mode=contract.credit_mode,
            credit_basis=DATE_BASES[contract.credit_date_basis],
            hospital_basis=contract.credit_date_basis != "service_date",
            credit_uplift=contract.credit_uplift,
            number=number,
            **values,
        )

    @app.get("/month")
    @app.get("/month/print")
    def month_page(request: Request, month: str = ""):
        return display(request, month)

    def display(request, month, *, error="", fields=None):
        printing = request.url.path.endswith("/print")
        today = browser_day or local_today()
        with connect(database) as db:
            db.execute("BEGIN")
            available = releases(db)
            contract = read_contract(db, reviewer.settings, available=available)
            if not month:
                latest = db.execute(
                    """SELECT max(m) FROM (
                       SELECT max(substr(service_date,1,7)) AS m FROM cases WHERE length(service_date)>=7
                       UNION ALL SELECT max(substr(service_date,1,7)) FROM visits WHERE length(service_date)>=7
                       UNION ALL SELECT max(substr(week_start,1,7)) FROM call_weeks WHERE week_start<=?
                       UNION ALL SELECT max(month) FROM hospital_months
                       )""",
                    (today.isoformat(),),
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
            report = month_report(
                db, month, contract, catalog, today=today, available=available
            )
            loaded = set(report.release.split(", ")) <= set(available)
            try:
                calendar = (
                    None
                    if printing
                    else calendar_view(db, request.query_params, report, today)
                )
            except ValueError:
                return PlainTextResponse("Choose a valid calendar month.", 400)
        return render(
            request,
            "month.html",
            "Month",
            status=400 if error else 200,
            hospital_error=error,
            hospital_fields=fields,
            report=report,
            contract=contract,
            calendar=calendar,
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

    @app.post("/summary/hospital")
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
            if request.url.path == "/summary/hospital":
                return summary(
                    request,
                    "hospital",
                    error=str(exc),
                    fields=fields,
                    submitted_month=month,
                )
            return display(request, month, error=str(exc), fields=fields)
        if request.url.path == "/summary/hospital":
            return RedirectResponse(
                url(state(request.query_params), "hospital", entry=month)
                + f"#hospital-{month}",
                303,
            )
        return RedirectResponse(f"/month?month={month}#hospital-{month}", 303)

    @app.post("/summary/weeks")
    @app.post("/month/weeks")
    def weeks(
        request: Request,
        week_start: Annotated[str, Form()] = "",
        operation: Annotated[str, Form()] = "add",
        first_weekday: Annotated[str, Form()] = "",
        call_week_wrvu: Annotated[str, Form()] = "",
    ):
        args = request.query_params
        extra = {}
        try:
            if args.get("calendar"):
                Period.for_month(args["calendar"], 1)
                extra["calendar"] = args["calendar"]
            if operation == "inspect":
                extra["inspect"] = week_start
            if request.url.path == "/summary/weeks":
                destination = url(state(args), "weeks", **extra)
            else:
                month = (
                    args.get("month") or week_start[:7] or local_today().isoformat()[:7]
                )
                Period.for_month(month, 1)
                destination = "/month?" + urlencode({"month": month, **extra})
            with connect(database) as db:
                save_week(
                    db,
                    reviewer.settings,
                    operation,
                    week_start,
                    first_weekday,
                    call_week_wrvu,
                )
        except ValueError as exc:
            return PlainTextResponse(str(exc), 400)
        anchor = "#week-overlap" if operation == "inspect" else "#call-weeks"
        return RedirectResponse(destination + anchor, 303)

    return summary
