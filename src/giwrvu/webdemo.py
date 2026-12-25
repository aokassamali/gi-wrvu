"""Serve one disposable GI Log session directly from the tab's Python worker."""

import asyncio
import json
import re
import shutil
from collections import Counter
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from tempfile import mkdtemp
from unittest.mock import patch
from urllib.parse import unquote

from giwrvu.catalog import load_catalog
from giwrvu.contract import change_week, read_contract, save_contract
from giwrvu.demo import practice_day, practice_settings
from giwrvu.desktop.storage import Store
from giwrvu.desktop.web import Desktop
from giwrvu.engine.pay import DAY, Span, shift
from giwrvu.intake import connect
from giwrvu.reports.hospital import save_month
from giwrvu.reports.month import month_report
from giwrvu.settings import PROJECT_ROOT
from giwrvu.web.app import create_app

# Jinja escapes markup in case text. Only inspect opening tags, and only
# attributes that carry addresses (never a form value or textarea contents).
TAG = re.compile(rb"<[a-zA-Z][^<>]*>")
ADDRESS = re.compile(
    rb"""(\s(?:href|src|action|formaction|hx-get|hx-post|hx-push-url|hx-replace-url|"""
    rb"""data-shown|data-reading|content)\s*=\s*["'])/(?!/)"""
)
REDIRECTS = {"location", "hx-redirect", "hx-location", "hx-push-url", "hx-replace-url"}


def _calendar(db, root, today):
    """Slide the prepared Monday-to-Friday weeks into this tab's calendar."""
    monday = today - timedelta(days=today.weekday())
    offset = (monday - practice_day("SAMPLE")).days
    db.execute(
        "UPDATE cases SET service_date=date(service_date, ?)", (f"{offset} days",)
    )
    db.execute(
        "UPDATE cases SET service_date=? WHERE status='draft'", (today.isoformat(),)
    )
    db.execute(
        "DELETE FROM case_lines WHERE case_id IN (SELECT case_id FROM cases WHERE service_date>?)",
        (today.isoformat(),),
    )
    db.execute("DELETE FROM cases WHERE service_date>?", (today.isoformat(),))

    # Use the same fictitious checks as the installed tour for bulk confirmation.
    quarter = (today.month - 1) // 3
    code = f"{today.year}Q{quarter + 1}"
    start = today.replace(month=quarter * 3 + 1, day=1)
    db.execute("UPDATE ptp_edits SET quarter=?, effective=?", (code, start.isoformat()))
    db.execute("UPDATE unit_limits SET quarter=?", (code,))
    settings = practice_settings(root)
    first = read_contract(db, settings).start_date + timedelta(days=offset)
    # Start the annual reporting periods with the first full month.
    annual_start = first if first.day == 1 else shift(first, 1)
    contract = save_contract(
        db,
        settings,
        {
            "start_date": first.isoformat(),
            "start_month": str(annual_start.month),
        },
    )

    # Each change_week starts its own write transaction in this disposable copy.
    for weeks in (7, 3):
        db.commit()
        change_week(db, monday - timedelta(weeks=weeks), "add")

    # One report gives both the dated cases and the trend including call credit.
    last = shift(today, 0) - DAY
    span = Span("quarter", shift(today, -3), last, last, "Last three full months")
    report = month_report(
        db, span.month, contract, load_catalog(root / "catalog"), today=today, span=span
    )
    counts = Counter(
        row.service_date[:7] for row in report.rows if row.status == "confirmed"
    )
    for month, total in report.trend:
        if month < span.first:
            continue
        key = month.isoformat()[:7]
        count = counts[key]
        if month == span.first:
            count -= 2
            total -= Decimal("3.00")
        save_month(db, key, str(count), str(total), source="Practice report")


def _header(name, value, prefix):
    if name == "content-security-policy":
        return value.replace("frame-ancestors 'none'", "frame-ancestors 'self'")
    if name in REDIRECTS:
        if name == "hx-location" and value.startswith("{"):
            location = json.loads(value)
            location["path"] = _header("location", location["path"], prefix)
            return json.dumps(location)
        if value.startswith("http://localhost/"):
            value = value.removeprefix("http://localhost")
        if value.startswith("/") and not value.startswith("//"):
            return prefix + value
    return value


async def _direct(func, *args, **options):
    """AnyIO's thread options don't apply in a single-threaded worker."""
    return func(*args)


def adapter(prefix: str, root: Path, home: Path, today: date):
    """Copy the build's practice log to this tab's temporary filesystem."""
    store = Store(home, demo=True)
    store.data.mkdir(parents=True)
    shutil.copyfile(root / "demo.sqlite3", store.db)
    with connect(store.db) as db:
        _calendar(db, root, today)
    desktop = Desktop(
        store, root, {"demo": True, "today": today}, lambda: None, in_browser=True
    )
    app = create_app(store.db, root=root, desktop=desktop)
    base = prefix.encode() + b"/"

    async def handle(method, target, headers, body):
        path, _, query = target.partition("?")
        # Construct a local ASGI request. Only the form, HTMX and CSV metadata
        # are needed. Browser host, cookies and origin never enter the app.
        fields = [(b"host", b"localhost"), (b"content-length", str(len(body)).encode())]
        fields.extend(
            (key.lower().encode(), value.encode("latin-1"))
            for key, value in headers
            if key.lower() in {"content-type", "hx-request", "x-column-map", "accept"}
        )
        scope = {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": "2.4"},
            "http_version": "1.1",
            "method": method,
            "path": unquote(path),
            "raw_path": path.encode(),
            "query_string": query.encode(),
            "root_path": "",
            "scheme": "http",
            "server": ("localhost", 80),
            "client": ("127.0.0.1", 0),
            "headers": fields,
        }
        sent = False
        response = {}
        chunks = []

        async def receive():
            nonlocal sent
            if sent:
                await asyncio.Event().wait()
            sent = True
            return {"type": "http.request", "body": body}

        async def send(message):
            if message["type"] == "http.response.start":
                response.update(message)
            elif message["type"] == "http.response.body":
                chunks.append(message.get("body", b""))

        # Both FastAPI sync routes and Starlette's threadpool use this hook.
        # The worker handles one request at a time. Restore it even on failure.
        with patch("anyio.to_thread.run_sync", _direct):
            await app(scope, receive, send)
        result = [
            (key.decode(), _header(key.decode(), value.decode("latin-1"), prefix))
            for key, value in response["headers"]
            if key != b"content-length"
        ]
        data = b"".join(chunks)
        if dict(result).get("content-type", "").startswith("text/html"):
            data = TAG.sub(lambda tag: ADDRESS.sub(rb"\g<1>" + base, tag[0]), data)
        return response["status"], result, data

    return handle


def start(prefix, today):
    """Convert objects only at the JavaScript boundary."""
    from pyodide.ffi import to_js

    handle = adapter(prefix, PROJECT_ROOT, Path(mkdtemp()), date.fromisoformat(today))

    async def request(method, path, headers, body):
        return to_js(await handle(method, path, headers.to_py(), bytes(body.to_py())))

    return request
