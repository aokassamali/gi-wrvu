"""Serve one disposable GI Log session directly from the tab's Python worker."""

import asyncio
import json
import re
import shutil
from datetime import date
from pathlib import Path
from tempfile import mkdtemp
from unittest.mock import patch
from urllib.parse import unquote

from giwrvu.desktop.storage import Store
from giwrvu.desktop.web import Desktop
from giwrvu.intake import connect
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
        db.execute("UPDATE cases SET service_date=?", (today.isoformat(),))
    desktop = Desktop(store, root, {"demo": True}, lambda: None, in_browser=True)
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
