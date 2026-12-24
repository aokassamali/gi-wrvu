"""The browser session runs only in the selected release's Python environment."""

import json
import logging
import os
import sys
from pathlib import Path
from threading import Lock, Thread
from time import sleep
from urllib.request import ProxyHandler, Request, build_opener

import uvicorn

from giwrvu.demo import practice
from giwrvu.desktop.assets import runtime
from giwrvu.desktop.storage import Store, atomic
from giwrvu.desktop.support import log
from giwrvu.desktop.web import Desktop
from giwrvu.settings import PROJECT_ROOT
from giwrvu.web.app import create_app


def session(state):
    database = state.store.db
    if state.demo:
        if state.start_tour:
            state.tour.begin(state.start_tour, state.return_to)
        database = practice(state.store)
    return create_app(database, desktop=state)


def local_server(app, port):
    return uvicorn.Server(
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


class DemoServer:
    """One lazy loopback listener owned by the installed app, never the launcher."""

    def __init__(self, desktop):
        self.desktop = desktop
        self.lock = Lock()
        self.server = None

    def open(self, log_port, return_to, mode=None):
        with self.lock:
            if not self.server:
                self.demo = Desktop(
                    self.desktop.store,
                    self.desktop.release,
                    {"demo": True, "tour": mode, "return_to": return_to},
                    lambda: None,
                )
                self.demo.log_origin = f"http://127.0.0.1:{log_port}"
                server = local_server(session(self.demo), 0)
                self.thread = Thread(target=server.run, daemon=True)
                self.thread.start()
                while not server.started:
                    if not self.thread.is_alive():
                        raise RuntimeError("Could not open the practice log.")
                    sleep(0.01)
                self.server = server
            elif mode:
                self.demo.tour.begin(mode, return_to)
            if not mode:
                self.demo.tour.active = False
                self.demo.tour.return_to = return_to
            port = self.server.servers[0].sockets[0].getsockname()[1]
            path = self.demo.tour.destination if mode else "/review"
            return f"http://127.0.0.1:{port}{path}"

    def close(self):
        with self.lock:
            if self.server:
                self.server.should_exit = True
                self.thread.join()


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
        server = local_server(app, port)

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
