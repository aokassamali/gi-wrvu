"""Local forms, downloads and confirmations for the credential ledger."""

from datetime import UTC, datetime

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import (
    FileResponse,
    PlainTextResponse,
    RedirectResponse,
    Response,
)
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser

from giwrvu.credentials import ledger
from giwrvu.credentials.exports import calendar_file, payment_csv
from giwrvu.credentials.files import FORMATS, MAX_BYTES, Attachments
from giwrvu.intake import connect
from giwrvu.web.month import number

ROOT = "/credentials"


def local_day():
    return datetime.now(UTC).astimezone().date()


def _redirect(path=""):
    return RedirectResponse(ROOT + path, 303)


def _hours(value):
    whole, dot, fraction = format(value, "f").partition(".")
    return whole + dot + fraction.rstrip("0") if fraction.rstrip("0") else whole


async def _bounded(request):
    # Limit multipart overhead as well as the actual file, including chunked requests.
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > MAX_BYTES + 65536:
            raise ValueError("Each file must be 10 MB or smaller.")
        yield chunk


def _record(db, group, key):
    if group == "payments":
        record = db.execute(
            """SELECT receipt_path AS path,receipt_label AS label,credential_id,
               paid_on AS title FROM payments WHERE payment_id=?""",
            (key,),
        ).fetchone()
    elif group == "education":
        record = db.execute(
            """SELECT certificate_path AS path,certificate_label AS label,title
               FROM education WHERE education_id=?""",
            (key,),
        ).fetchone()
    else:
        record = None
    if not record:
        raise HTTPException(404, "Entry not found.")
    return record


def register_credentials(app, database, root, render):
    router = APIRouter(prefix=ROOT)
    files = Attachments(database, root)

    @app.exception_handler(ledger.MissingEntry)
    async def missing(request, error):
        return PlainTextResponse(str(error), 404)

    def page(request, view, *, error="", fields=None, **options):
        try:
            files.folder()
            upload_error = ""
        except ValueError as exc:
            upload_error = str(exc)
        return render(
            request,
            "credentials.html",
            "Credentials",
            status=400 if error else 200,
            view=view,
            fields=fields or {},
            error=error,
            today=local_day().isoformat(),
            number=number,
            hours=_hours,
            starters=ledger.STARTERS,
            kinds=ledger.KINDS,
            upload_error=upload_error,
            **options,
        )

    @router.get("")
    def overview(request: Request, archived: bool = False):
        today = local_day()
        with connect(database, read_only=True) as db:
            rows = ledger.credentials(db, today, archived=archived)
            unpaid, total = ledger.outstanding(db, today)
            goals = ledger.requirements(db, today)
        return page(
            request,
            "overview",
            rows=rows,
            archived=archived,
            upcoming=next((r for r in rows if not r["archived"]), None),
            total=total,
            unpaid=len(unpaid),
            behind=sum(r["behind"] for r in goals),
            goals=len(goals),
        )

    @router.get("/new")
    def new(request: Request, starter: int | None = None):
        fields = {}
        if starter is not None and 0 <= starter < len(ledger.STARTERS):
            name, kind = ledger.STARTERS[starter]
            fields = {"name": name, "kind": kind}
        return page(request, "edit", fields=fields)

    @router.get("/{credential_id:int}/edit")
    def edit(request: Request, credential_id: int):
        with connect(database, read_only=True) as db:
            row = ledger.get_credential(db, credential_id)
        return page(request, "edit", credential_id=credential_id, fields=dict(row))

    def detail(request, credential_id, *, payment=None, previous="", **options):
        today = local_day()
        with connect(database, read_only=True) as db:
            credential = ledger.get_credential(db, credential_id)
            payments = ledger.payments(db, today, credential_id)
            goals = ledger.requirements(db, today, credential_id)
            categories = ledger.categories(db)
            proposed = ledger.next_periods(db, credential, previous)
        offer = next(
            (
                p
                for p in payments
                if p["payment_id"] == payment
                and p["covers_to"] != credential["expires_on"]
            ),
            None,
        )
        return page(
            request,
            "detail",
            credential=credential,
            payments=payments,
            goals=goals,
            categories=categories,
            offer=offer,
            previous=previous,
            proposed=proposed,
            **options,
        )

    @router.get("/{credential_id:int}")
    def show(
        request: Request,
        credential_id: int,
        payment: int | None = None,
        previous: str = "",
    ):
        try:
            return detail(request, credential_id, payment=payment, previous=previous)
        except ValueError as exc:
            raise HTTPException(404, str(exc)) from None

    @router.get("/education")
    def education(request: Request):
        return education_page(request)

    def education_page(request, **options):
        with connect(database, read_only=True) as db:
            goals = ledger.requirements(db, local_day())
            categories = ledger.categories(db)
            entries = db.execute(
                "SELECT * FROM education ORDER BY date DESC,education_id DESC"
            ).fetchall()
        return page(
            request,
            "education",
            entries=entries,
            goals=goals,
            categories=categories,
            **options,
        )

    @router.get("/reimbursements")
    def reimbursements(request: Request):
        with connect(database, read_only=True) as db:
            rows, total = ledger.outstanding(db, local_day())
        return page(request, "reimbursements", payments=rows, total=total)

    @router.get("/ledger")
    def history(request: Request):
        with connect(database, read_only=True) as db:
            rows = ledger.payments(db, local_day())
        return page(request, "ledger", payments=rows)

    @router.get("/calendar.ics")
    def calendar():
        with connect(database) as db:
            data = calendar_file(db)
        return Response(
            data,
            media_type="text/calendar; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="credentials.ics"'},
        )

    @router.get("/payments.csv")
    def export(start: str, end: str):
        try:
            with connect(database, read_only=True) as db:
                data = payment_csv(db, start, end)
        except ValueError as exc:
            return PlainTextResponse(str(exc), 400)
        return Response(
            data,
            media_type="text/csv",
            headers={"Content-Disposition": 'attachment; filename="payments.csv"'},
        )

    def save(request, action, fields, credential_id=None, upload=None):
        previous = ""
        try:
            with files.copy(upload) as attachment, connect(database) as db:
                db.execute("BEGIN IMMEDIATE")
                if action == "edit":
                    if credential_id:
                        previous = ledger.get_credential(db, credential_id)[
                            "expires_on"
                        ]
                    credential_id = ledger.save_credential(db, fields, credential_id)
                elif action == "payment":
                    payment = ledger.add_payment(db, credential_id, fields, attachment)
                    return _redirect(f"/{credential_id}?payment={payment}")
                elif action == "education":
                    ledger.add_education(db, fields, attachment)
                    return _redirect("/education")
                elif action == "requirement":
                    ledger.add_requirement(db, credential_id, fields)
        except (ValueError, OSError) as exc:
            error = (
                str(exc)
                if isinstance(exc, ValueError)
                else "Unable to save the attachment beside the database."
            )
            if action == "edit":
                return page(
                    request,
                    "edit",
                    fields=fields,
                    credential_id=credential_id,
                    error=error,
                )
            if action == "education":
                return education_page(request, fields=fields, error=error)
            return detail(
                request, credential_id, fields=fields, error=error, retry=action
            )
        return _redirect(
            f"/{credential_id}"
            + (
                f"?previous={previous}"
                if previous and previous < fields["expires_on"]
                else ""
            )
        )

    @router.post("")
    @router.post("/{credential_id:int}/edit")
    async def save_credential(request: Request):
        credential_id = request.path_params.get("credential_id")
        fields = dict(await request.form())
        return await run_in_threadpool(save, request, "edit", fields, credential_id)

    @router.post("/{credential_id:int}/requirements")
    async def requirement(request: Request, credential_id: int):
        return await run_in_threadpool(
            save, request, "requirement", dict(await request.form()), credential_id
        )

    @router.post("/{credential_id:int}/requirements/copy")
    async def copy(request: Request, credential_id: int):
        fields = await request.form()
        if fields.get("confirm") != "yes":
            return PlainTextResponse("Confirm the proposed dates before copying.", 400)
        with connect(database) as db:
            db.execute("BEGIN IMMEDIATE")
            row = ledger.get_credential(db, credential_id)
            if fields.get("expires_on") != row["expires_on"]:
                return PlainTextResponse("Expiry changed. Reload this credential.", 409)
            ledger.copy_requirements(db, row, fields.get("previous"))
        return _redirect(f"/{credential_id}")

    @router.post("/{credential_id:int}/payments")
    @router.post("/education")
    async def upload_entry(request: Request):
        credential_id = request.path_params.get("credential_id")
        is_payment = credential_id is not None
        key = "receipt" if is_payment else "certificate"
        try:
            if (
                request.headers.get("content-type", "")
                .lower()
                .startswith("multipart/form-data")
            ):
                files.folder()
                form = await MultiPartParser(
                    request.headers, _bounded(request), max_files=1, max_fields=10
                ).parse()
            else:
                form = await request.form()
        except (ValueError, MultiPartException) as exc:
            return PlainTextResponse(
                str(exc) if isinstance(exc, ValueError) else "Check the upload.", 400
            )
        try:
            fields = {k: v for k, v in form.items() if isinstance(v, str)}
            upload = form.get(key)
            return await run_in_threadpool(
                save,
                request,
                "payment" if is_payment else "education",
                fields,
                credential_id,
                upload if isinstance(upload, UploadFile) else None,
            )
        finally:
            await form.close()

    @router.post("/payments/{payment_id:int}/reimbursement")
    async def update_payment(request: Request, payment_id: int):
        fields = dict(await request.form())
        try:
            with connect(database) as db:
                credential_id = ledger.reimburse(db, payment_id, fields)
        except ValueError as exc:
            return PlainTextResponse(str(exc), 400)
        if fields.get("return_to") == "reimbursements":
            return _redirect("/reimbursements")
        return _redirect(f"/{credential_id}")

    @router.post("/payments/{payment_id:int}/expiry")
    async def expiry(request: Request, payment_id: int):
        fields = await request.form()
        if fields.get("confirm") != "yes":
            return PlainTextResponse("Confirm the expiry change first.", 400)
        with connect(database) as db:
            db.execute("BEGIN IMMEDIATE")
            payment = ledger.get_payment(db, payment_id)
            key = payment["credential_id"]
            previous = payment["expires_on"]
            if previous != fields.get("previous"):
                return PlainTextResponse("Expiry changed. Reload this credential.", 409)
            db.execute(
                "UPDATE credentials SET expires_on=? WHERE credential_id=?",
                (payment["covers_to"], key),
            )
        return _redirect(f"/{key}?previous={previous}")

    @router.get("/{group}/{key:int}/file")
    def download(group: str, key: int):
        with connect(database, read_only=True) as db:
            row = _record(db, group, key)
        if not row["path"]:
            raise HTTPException(404, "No attachment.")
        try:
            path = files.path(row["path"])
        except ValueError:
            raise HTTPException(404, "Invalid attachment.") from None
        if not path.is_file():
            raise HTTPException(404, "Attachment not found.")
        return FileResponse(
            path, filename=row["label"], media_type=FORMATS[path.suffix][0]
        )

    @router.get("/{group}/{key:int}/delete")
    def confirm_delete(request: Request, group: str, key: int):
        with connect(database, read_only=True) as db:
            record = _record(db, group, key)
        return page(request, "delete", record=record, group=group, key=key)

    @router.post("/{group}/{key:int}/delete")
    async def delete(request: Request, group: str, key: int):
        if (await request.form()).get("confirm") != "yes":
            return PlainTextResponse(
                "Confirm deletion of this entry and its attachment first.", 400
            )
        try:
            with connect(database) as db:
                db.execute("BEGIN IMMEDIATE")
                row = _record(db, group, key)
                if group == "payments":
                    db.execute("DELETE FROM payments WHERE payment_id=?", (key,))
                    target = f"/{row['credential_id']}"
                else:
                    db.execute("DELETE FROM education WHERE education_id=?", (key,))
                    target = "/education"
                if row["path"]:
                    files.path(row["path"]).unlink(missing_ok=True)
        except (ValueError, OSError):
            return PlainTextResponse(
                "Could not delete the file. The entry is still in the log.", 400
            )
        return _redirect(target)

    app.include_router(router)
