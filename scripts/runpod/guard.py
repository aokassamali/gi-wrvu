"""Container entry point. Standard library only. No interactive session required."""

import hashlib
import http.client
import json
import os
import re
import signal
import subprocess
import time
from datetime import datetime
from pathlib import Path

GO = Path("/tmp/m6b2.go")
PAUSE = Path("/tmp/m6b2.pause")


def child_env():
    allow = (
        "HOME",
        "PATH",
        "LD_LIBRARY_PATH",
        "CUDA_HOME",
        "CUDA_PATH",
        "CUDA_VISIBLE_DEVICES",
        "NVIDIA_VISIBLE_DEVICES",
        "LANG",
        "RUNPOD_POD_ID",
    )
    return {k: os.environ[k] for k in allow if k in os.environ}


def seconds_left(deadline, now, cap):
    return min(cap, deadline - now)


def authenticate(pod, key, now, cap):
    # Exercise exactly the identity and origin used for self-stop. Do not log a response body.
    conn = http.client.HTTPSConnection("api.runpod.io", timeout=10)
    try:
        conn.request(
            "GET", f"/v2/pods/{pod}", headers={"Authorization": "Bearer " + key}
        )
        response = conn.getresponse()
        if response.status != 200:
            raise ValueError(f"Pod authentication failed, HTTP {response.status}.")
        data = json.loads(response.read())
    finally:
        conn.close()
    if data.get("id") != pod or not data.get("stopAt"):
        raise ValueError("Pod identity or stopAt not verified.")
    end = datetime.fromisoformat(data["stopAt"])
    if end.tzinfo is None or not now < end.timestamp() <= now + cap:
        raise ValueError("Invalid provider deadline.")
    return int(end.timestamp())


def stop(pod, key):
    # Runpod injects a Pod-scoped token. Never put it on a command line.
    for delay in (1, 2, 4, 8, 15, 25):
        conn = http.client.HTTPSConnection("api.runpod.io", timeout=6)
        try:
            conn.request(
                "POST",
                f"/v2/pods/{pod}/action",
                b'{"action":"stop"}',
                {"Authorization": "Bearer " + key, "Content-Type": "application/json"},
            )
            if 200 <= conn.getresponse().status < 300:
                return
        except (OSError, http.client.HTTPException):
            pass
        finally:
            conn.close()
        time.sleep(delay)
    print("Self-stop failed. Check provider stopAt immediately.", flush=True)


def ssh():
    home = Path("/root/.ssh")
    home.mkdir(exist_ok=True, mode=0o700)
    keys = os.environ["PUBLIC_KEY"].strip()
    if not keys:
        raise ValueError("No SSH key registered.")
    auth = home / "authorized_keys"
    auth.write_text(keys + "\n")
    auth.chmod(0o600)
    Path("/run/sshd").mkdir(mode=0o755, exist_ok=True)
    subprocess.run(
        ["ssh-keygen", "-A"], check=True, env=child_env(), stdout=subprocess.DEVNULL
    )
    return subprocess.Popen(
        [
            "/usr/sbin/sshd",
            "-D",
            "-e",
            "-o",
            "PasswordAuthentication=no",
            "-o",
            "PermitRootLogin=prohibit-password",
            "-o",
            "KbdInteractiveAuthentication=no",
            "-o",
            "DisableForwarding=yes",
            "-o",
            "AuthenticationMethods=publickey",
        ],
        env=child_env(),
    )


def verify(root, digest):
    raw = (root / "manifest.json").read_bytes()
    if hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError("Invalid bundle.")
    for name, checksum in json.loads(raw)["files"].items():
        entry = root / name
        if (
            entry.resolve() != entry
            or not entry.is_relative_to(root)
            or hashlib.sha256(entry.read_bytes()).hexdigest() != checksum
        ):
            raise ValueError("Payload hash mismatch.")


def wait_for_copy(receipt, end):
    # Keep SSH available briefly for verification. Neither network nor the
    # collector can extend this timeout, even when the laptop disconnects.
    cutoff = min(end - 60, time.monotonic() + 600)
    while time.monotonic() < cutoff and not receipt.is_file():
        time.sleep(1)
    return receipt.is_file()


def watch(proc, end):
    # Only the setup process and its descendants share this new process group.
    while proc.poll() is None:
        now = time.monotonic()
        if now >= end - 180 or PAUSE.exists():
            PAUSE.touch()
            end = min(end, now + 180)
        if now >= end - 60:
            print("Deadline reached. Stopping the queue.", flush=True)
            os.killpg(proc.pid, signal.SIGKILL)
            return
        time.sleep(2)


def serve(pod, key):
    started = time.monotonic()
    cap = int(os.environ["M6B2_SECONDS"])
    digest = os.environ["M6B2_MANIFEST"]
    if not re.fullmatch("[a-f0-9]{64}", digest) or not 0 < cap <= 86400:
        raise ValueError("Invalid deployment.")
    root = Path("/workspace/m6b2") / digest
    for retry in range(3):
        try:
            deadline = authenticate(pod, key, time.time(), cap)
            break
        except (OSError, http.client.HTTPException, ValueError):
            if retry == 2:
                raise
            time.sleep(3)
    print("Verified Pod-scoped GET", pod, "and stopAt", deadline, flush=True)
    Path("/tmp/m6b2.verified").write_text(json.dumps({"pod": pod, "stopAt": deadline}))
    # Every boot, even after a crash, waits for fresh authorization to train.
    receipt = Path("/tmp/m6b2.received")
    attached = Path("/tmp/m6b2.collector")
    for path in (GO, PAUSE, receipt, attached):
        path.unlink(missing_ok=True)
    Path("/tmp/m6b2.id").write_text(pod)
    server = ssh()
    print(
        "SSH ready. Waiting up to ten minutes for a verified upload or retrieval.",
        flush=True,
    )
    while not GO.exists():
        if (
            time.monotonic() - started >= min(cap, 600)
            or PAUSE.exists()
            or server.poll() is not None
        ):
            return
        time.sleep(1)
    msg = json.loads(GO.read_bytes())
    jobs = msg["jobs"]
    if msg["pod"] != pod or msg["bundle"] != digest or jobs not in (1, 2, 3):
        raise ValueError("Wrong launch request.")
    if msg["deadline"] != deadline:
        raise ValueError("Launch does not match verified provider deadline.")
    end = time.monotonic() + seconds_left(
        msg["deadline"], time.time(), cap - (time.monotonic() - started)
    )
    if end - time.monotonic() < 240:
        return
    verify(root, digest)
    until = time.monotonic() + 90
    while not attached.is_file():
        if time.monotonic() >= until or PAUSE.exists():
            print("Collector did not attach. Stopping without training.", flush=True)
            return
        time.sleep(1)
    print("Local collector attached", flush=True)
    with (root / "queue.log").open("ab") as log:
        proc = subprocess.Popen(
            ["bash", "scripts/runpod/setup.sh", digest, str(jobs)],
            env=child_env(),
            cwd=root,
            start_new_session=True,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
        )
        watch(proc, end)
        print("Supervisor exited", proc.returncode, flush=True)
        if proc.returncode == 20:
            print(
                "5k comparison failed or incomplete. Remaining training blocked.",
                flush=True,
            )
        for record in sorted((root / "bench/out/pod").glob("*/record.json")):
            state = json.loads(record.read_bytes())
            if state.get("complete"):
                a, b = [
                    int(state["metrics"][mode]["exact"])
                    for mode in ("with_type", "without_type")
                ]
                without = state["metrics"]["without_type"]["cases"]
                print(
                    record.parent.name,
                    a,
                    b,
                    f"{(a / 500 + b / without) / 2:.1%}",
                    flush=True,
                )
        if proc.returncode in (0, 21) and not PAUSE.exists():
            print(
                "Local verification acknowledged",
                wait_for_copy(receipt, end),
                flush=True,
            )


def main():
    os.umask(0o077)
    pod = os.environ["RUNPOD_POD_ID"]
    key = os.environ.pop("RUNPOD_API_KEY")
    if not key or not re.fullmatch("[a-zA-Z0-9_-]+", pod):
        raise ValueError("Missing Pod credentials.")
    try:
        serve(pod, key)
    finally:
        stop(pod, key)


if __name__ == "__main__":
    main()
