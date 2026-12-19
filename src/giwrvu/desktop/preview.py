"""A disposable, offline walk-through of installed Mac screens."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory

import uvicorn

from giwrvu.demo import seed
from giwrvu.desktop.server import session
from giwrvu.desktop.storage import Store
from giwrvu.desktop.web import Desktop
from giwrvu.intake import connect


def preview(folder):
    store = Store(folder)
    seed(store.db, synthetic_only=True)
    store.prepare()
    with connect(store.db) as db:
        db.execute("UPDATE sites SET name='Practice'")
        db.execute("UPDATE cases SET status='confirmed' WHERE case_id IN (1,2)")
    (folder / "release.json").write_text(
        json.dumps({"version": "Preview", "commit": "demo"})
    )
    options = {
        "preview": True,
        "available": [
            "Preview",
            "Try the new Review screen with made-up cases. Choose Later, then Try demo.",
        ],
    }
    return session(Desktop(store, folder, options, lambda: None))


def serve(port):
    with TemporaryDirectory(prefix="gi-log-preview-") as tmp:
        app = preview(Path(tmp))
        print(
            f"Open http://127.0.0.1:{port}/ · Ctrl+C removes the preview.", flush=True
        )
        uvicorn.run(
            app, host="127.0.0.1", port=port, access_log=False, proxy_headers=False
        )
