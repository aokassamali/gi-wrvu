"""The browser session runs only in the selected release's Python environment."""

import json
import logging
import os
import sys
from pathlib import Path
from threading import Thread
from time import sleep
from urllib.request import ProxyHandler, Request, build_opener

import uvicorn

from giwrvu.demo import seed
from giwrvu.desktop.assets import runtime
from giwrvu.desktop.storage import Store, atomic
from giwrvu.desktop.support import log
from giwrvu.desktop.web import Desktop
from giwrvu.intake import connect
from giwrvu.settings import PROJECT_ROOT
from giwrvu.web.app import create_app


def session(state):
    database = state.store.db
    if state.demo:
        database = state.store.home / "demo/demo.sqlite3"
        if database.exists() and database.samefile(state.store.db):
            raise ValueError("Use a separate demo database.")
        installed = False
        if database.exists():
            with connect(database, read_only=True) as db:
                installed = db.execute(
                    "SELECT 1 FROM app_settings WHERE name='demo.practice'"
                ).fetchone()
        if not installed:
            seed(database, synthetic_only=True)
            with connect(database) as db:
                db.execute(
                    "INSERT OR REPLACE INTO app_settings VALUES ('demo.practice','yes')"
                )
    return create_app(database, desktop=state)


def main():
    os.umask(0o077)
    if sys.platform == "darwin":
        os.environ["PATH"] = f"{runtime(PROJECT_ROOT)}:/usr/bin:/bin:/usr/sbin:/sbin"
    logging.disable(logging.CRITICAL)
    home, port = Path(sys.argv[1]), int(sys.argv[2])
    store = Store(home)
    try:
        store.prepare()

        def stop():
            server.should_exit = True

        state = Desktop(
            store, PROJECT_ROOT, json.loads((home / "open.json").read_text()), stop
        )
        app = session(state)
        server = uvicorn.Server(
            uvicorn.Config(
                app,
                host="127.0.0.1",
                port=port,
                log_config=None,
                access_log=False,
                proxy_headers=False,
                timeout_graceful_shutdown=15,
            )
        )

        def ready():
            client = build_opener(ProxyHandler({}))
            for _ in range(150):
                try:
                    with client.open(
                        Request(
                            f"http://127.0.0.1:{port}/", headers={"X-GI-Probe": "1"}
                        ),
                        timeout=3,
                    ) as response:
                        if response.status == 200 and b"GI Log" in response.read():
                            atomic(home / "ready", "ok")
                            return
                except OSError:
                    pass
                sleep(0.1)
            stop()

        Thread(target=ready, daemon=True).start()
        server.run()
    except Exception as exc:  # noqa: BLE001 - never relay private exception messages
        log(store, "error", exc)
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
