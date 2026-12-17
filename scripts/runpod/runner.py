"""Detached queue supervisor. Work and validation run in isolated processes."""

import fcntl
import json
import os
import shutil
import signal
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

from giwrvu.ml import stage_a
from scripts.runpod import common


def can_start(job, running, limit, total, free, host_free):
    # Never overlap downloads or adapters of the same base. All budgets are MiB.
    return (
        len(running) < min(limit, 3)
        and all(j.name != job.name for j in running)
        and total >= 10240 * (1 + len(running)) + 6144
        and free >= 10240 + 6144
        and host_free >= 14000 + 4096 * len(running)
        and (len(running) < 2 or (total - free + 12288) * 2**20 < 40_000_000_000)
    )


def capacity():
    total, free = map(
        int,
        subprocess.check_output(
            [
                "nvidia-smi",
                "--query-gpu=memory.total,memory.free",
                "--format=csv,noheader,nounits",
            ],
            text=True,
            timeout=10,
        )
        .strip()
        .split(","),
    )
    host = (
        int(Path("/proc/meminfo").read_text().split("MemAvailable:")[1].split()[0])
        // 1024
    )
    return total, free, host


def schedule(
    jobs,
    limit,
    launch,
    finish,
    pausing,
    resources=capacity,
    sleep=time.sleep,
    ready=lambda job: True,
):
    if not 1 <= limit <= 3:
        raise ValueError("Choose 1 to 3 jobs.")
    pending = list(jobs)
    running = {}
    failures = []
    stopping = False
    rejected = False
    deferred = None
    while pending or running:
        if pausing() and not stopping:
            stopping = True
            pending.clear()
            for process in running.values():
                process.send_signal(signal.SIGINT)
        if len(running) == 3 and deferred is None and not stopping:
            total, free, _ = resources()
            if (total - free) * 2**20 >= 36_000_000_000:
                deferred = next(reversed(running))
                running[deferred].send_signal(signal.SIGINT)
                limit = 2
        for job, process in list(running.items()):
            code = process.poll()
            if code is None:
                continue
            del running[job]
            result = finish(job, code)
            if job == deferred:
                deferred = None
                if not stopping and result is None:
                    pending.insert(0, job)
                continue
            if (
                job in common.GATES
                and (result is None or not common.comparable(result, job))
                and not stopping
            ):
                stopping = rejected = True
                pending.clear()
                for peer in running.values():
                    peer.send_signal(signal.SIGINT)
            if result is None:
                failures.append(job.key)
        while pending and len(running) < limit:
            job = pending[0]
            if job not in common.GATES and (
                any(j in common.GATES for j in running)
                or not all(ready(j) for j in running)
            ):
                break
            if running:
                try:
                    if not can_start(job, running, limit, *resources()):
                        break
                except (ValueError, OSError, subprocess.SubprocessError):
                    break
            pending.pop(0)
            try:
                running[job] = launch(job)
            except OSError:
                finish(job, 127)
                if job in common.GATES:
                    for peer in running.values():
                        peer.send_signal(signal.SIGINT)
                    stopping = rejected = True
                    pending.clear()
                    break
                failures.append(job.key)
                continue
        if running:
            sleep(2)
    if rejected:
        return "comparison_failed"
    return "paused" if stopping else ("failed_jobs" if failures else "complete")


def main(bundle, limit):
    root = Path.cwd()
    if root != Path("/workspace/m6b2") / bundle or not os.environ.get("RUNPOD_POD_ID"):
        raise ValueError("Wrong Pod directory.")
    with Path("/workspace/m6b2/run.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        outcome = supervise(root, bundle, limit)
        if outcome != "complete":
            raise SystemExit(
                {"comparison_failed": 20, "failed_jobs": 21, "paused": 75}[outcome]
            )


def supervise(root, bundle, limit):
    manifest = common.verify(root, bundle)
    jobs = common.plan(manifest["cycle"], manifest["winner"])
    out = root / common.RESULTS
    out.mkdir(parents=True, exist_ok=True)
    info = {
        "manifest": bundle,
        "status": "running",
        "jobs": {},
        "files": {},
        "limit": limit,
    }

    def event(job, status):
        info["jobs"][job.key] = status
        now = datetime.now(UTC).isoformat(timespec="seconds")
        print(now, job.key, status, flush=True)
        stage_a.save(out / "status.json", info)

    def launch(job):
        event(job, "running")
        return subprocess.Popen(
            [sys.executable, "-u", "-m", "scripts.runpod.worker", bundle, job.key],
        )

    def finish(job, code):
        if code:
            event(job, "paused" if code == 75 else f"error {code}")
            return None
        try:
            record = json.loads((out / job.key / "record.json").read_bytes())
            counts = common.counts(job, record, bundle)
            for name in ("adapter_config.json", "adapter_model.safetensors"):
                source = common.safe(job.adapter(root), name)
                target = out / job.key / name
                if source.stat().st_size == 0:
                    raise ValueError("Empty adapter.")
                shutil.copyfile(source, target)
            files = {
                n: common.sha(common.safe(out, n).read_bytes())
                for n in common.artifacts(job)
            }
        except (KeyError, OSError, ValueError, TypeError) as exc:
            event(job, f"artifact error {type(exc).__name__}")
            return None
        info["files"].update(files)
        event(job, "finished")
        return counts

    def ready(job):
        # Let an earlier 20k fit complete its first update before starting another.
        record = out / job.key / "record.json"
        return (
            record.is_file()
            and json.loads(record.read_bytes()).get("trained_notes", 0) > 0
        )

    def measure():
        total, free, host = capacity()
        used = total - free
        if used > info.get("gpu_peak_mib", 0):
            info["gpu_peak_mib"] = used
            stage_a.save(out / "status.json", info)
        return total, free, host

    info["status"] = schedule(
        jobs,
        limit,
        launch,
        finish,
        lambda: Path("/tmp/m6b2.pause").exists(),
        resources=measure,
        ready=ready,
    )
    report = make_report(out, jobs, info)
    (out / "report.md").write_text(report)
    info["files"]["report.md"] = common.sha(report.encode())
    stage_a.save(out / "status.json", info)
    print(datetime.now(UTC).isoformat(timespec="seconds"), info["status"], flush=True)
    return info["status"]


def make_report(out, jobs, info):
    lines = ["# M6b2 synthetic validation", "", f"Queue outcome — {info['status']}", ""]
    for job in jobs:
        state = info["jobs"].get(job.key, "skipped")
        if state != "finished":
            lines.append(f"- {job.key} · {state}")
    rows = [
        json.loads((out / job.key / "record.json").read_bytes())
        for job in jobs
        if info["jobs"].get(job.key) == "finished"
    ]
    for device in sorted({r["device"] for r in rows}):
        lines.extend(
            [
                "",
                f"| Run | With type /500 | Without /500 | Mean | Train s ({device}) | Total s ({device}) |",
                "| --- | ---: | ---: | ---: | ---: | ---: |",
            ]
        )
        for record in rows:
            if record["device"] != device:
                continue
            a, b = [record["metrics"][m]["exact"] for m in stage_a.MODES]
            lines.append(
                f"| {record['reader']} | {a} | {b} | {(a + b) / 10:.1f}% | "
                f"{record['train_seconds']:.1f} | {record['seconds']:.1f} |"
            )
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    main(sys.argv[1], int(sys.argv[2]))
