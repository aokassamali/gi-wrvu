"""Preview month totals on the server. Only an unchanged preview can be applied."""

import hmac
import secrets
from datetime import UTC, datetime
from typing import Annotated

from fastapi import Form, Request
from fastapi.responses import PlainTextResponse, RedirectResponse

from giwrvu.contract import read_contract, releases
from giwrvu.desktop.storage import snapshot
from giwrvu.intake import connect
from giwrvu.recalculation import calculate, months
from giwrvu.web.month import number


def register(app, render, reviewer, desktop):
    secret = secrets.token_bytes()
    path = reviewer.database

    @app.get("/settings/recalculate")
    def choose(request: Request):
        with connect(path, read_only=True) as db:
            db.execute("BEGIN")
            contract = read_contract(db, reviewer.settings)
            return render(
                request,
                "recalculate.html",
                "Recalculate past months",
                available=releases(db),
                periods=months(db, contract),
            )

    @app.post("/settings/recalculate")
    def recalculate(
        request: Request,
        target: str = Form(""),
        months: Annotated[list[str], Form()] = (),
        confirm: str = Form(""),
    ):
        chosen = set(months)
        with connect(path) as db:
            db.execute("BEGIN IMMEDIATE")
            contract = read_contract(db, reviewer.settings)
            db.execute("SAVEPOINT preview")
            try:
                rows, changes = calculate(
                    db, contract, reviewer.catalog, target, chosen
                )
            except ValueError as exc:
                return PlainTextResponse(str(exc), 400)
            finally:
                db.execute("ROLLBACK TO preview")
                db.execute("RELEASE preview")
            signature = hmac.digest(
                secret, repr((target, rows, changes)).encode(), "sha256"
            ).hex()
            if not confirm:
                return render(
                    request,
                    "recalculate.html",
                    "Recalculate past months",
                    target=target,
                    rows=rows,
                    signature=signature,
                    number=number,
                )
            if not confirm.isascii() or not secrets.compare_digest(signature, confirm):
                return PlainTextResponse(
                    "The figures have changed. Preview these months again.", 400
                )
            if desktop:
                desktop.store.backup("before")
            else:
                stamp = datetime.now(UTC).astimezone().strftime("%Y-%m-%dT%H%M%S%f")
                snapshot(path, path.with_name(f"before-{stamp}.sqlite3"))
            calculate(db, contract, reviewer.catalog, target, chosen)
        return RedirectResponse(
            "/settings?section=contract&saved=recalculated#recalculated", 303
        )
