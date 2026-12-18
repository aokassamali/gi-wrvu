"""Generate a time-bounded, retrieval-only entry point for an existing Pod."""

import inspect
import os
import time
from pathlib import Path

from scripts.runpod import guard
from scripts.runpod.guard import ssh, stop


def retrieve():
    os.umask(0o077)
    pod = os.environ["RUNPOD_POD_ID"]
    key = os.environ.pop("RUNPOD_API_KEY")
    end = time.monotonic() + 600
    try:
        Path("/tmp/m6b2.id").write_text(pod)
        server = ssh()
        print("Retrieval only. Stopping within ten minutes.", flush=True)
        while time.monotonic() < end and server.poll() is None:
            if Path("/tmp/m6b2.pause").exists():
                break
            time.sleep(1)
    finally:
        stop(pod, key)


def request(pod):
    # Do not change the image, disks, ports, keys or stored environment.
    source = "import http.client, os, subprocess, time\nfrom pathlib import Path\n"
    for function in (guard.child_env, ssh, stop, retrieve):
        source += "\n" + inspect.getsource(function)
    source += "\nretrieve()\n"
    return {
        "id": pod,
        "body": {"entrypoint": ["python3", "-I", "-u", "-c"], "cmd": [source]},
    }
