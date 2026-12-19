"""Runpod-only synthetic inference. The bundle installs this as scripts.runpod.runner."""

import json
import os
import subprocess
import sys
from pathlib import Path

from giwrvu.ml import inference, snapshots, stage_a, sweep
from giwrvu.ml.language import Prompts
from scripts.m6b7 import protocol as p
from scripts.runpod import common, worker


class FrozenRun(common.V21Run):
    def adapter(self, root):
        return snapshots.local(root, f"adapters/{self.name}")


def load_job(root, digest):
    data = common.safe(root, "manifest.json").read_bytes()
    manifest = json.loads(data)
    if (
        common.sha(data) != digest
        or manifest["cycle"] != "m6b7"
        or manifest["files"][p.TEST] != p.TEST_SHA
        or manifest["files"]["prompts.json"] != p.PROMPT_SHA
    ):
        raise ValueError("Wrong evaluation manifest.")
    common.verify_files(root, manifest["files"], manifest["files"].keys())
    test = [json.loads(line) for line in (root / p.TEST).read_bytes().splitlines()]
    gold = json.loads((root / "golden.json").read_bytes())
    jobs = p.modes(test, gold)
    if (
        len(test) != 5000
        or len(gold) != 10
        or any(
            [r["id"] for r in rows] != manifest["ids"][mode]
            for mode, rows in jobs.items()
        )
    ):
        raise ValueError("Wrong evaluation cohort.")
    data = json.loads((root / "prompts.json").read_bytes())
    prompts = Prompts.__new__(Prompts)
    prompts.ids = frozenset(data["ids"])
    prompts.lists = dict(data["lists"])
    return jobs, prompts


def evaluate(root, digest, name):
    if name not in p.READERS[1:]:
        raise ValueError("Unknown reader.")
    jobs, prompts = load_job(root, digest)
    info = worker.hardware()
    snapshots.environment(root)
    run = FrozenRun(name, 20000, control="long")
    path = root / common.RESULTS / name / "record.json"
    state = sweep.resume(path, run, sweep.digest([digest, name]))
    if state.get("finished"):
        return
    state.update(manifest=digest, hardware=info)
    snapshot = snapshots.folder(root, name) / ".complete"
    if (
        not snapshot.is_file()
        or snapshot.read_text() != snapshots.CANDIDATES[name].revision
    ):
        subprocess.run(
            [sys.executable, "-m", "giwrvu.ml.snapshots", name],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=1800,
        )
    inference.offline(root)

    def save():
        # Publish a scoring receipt, distinct from a completed training job.
        record = state.copy()
        record["finished"] = record.pop("complete", False)
        stage_a.save(path, record)

    def score(mode, rows, answers):
        if mode in state["metrics"]:
            return state["metrics"][mode]
        return p.model_scores(mode, rows, answers, prompts)

    checkpoint = sweep.timed(state, save)
    sweep.evaluate(
        root, run, state, jobs, prompts, {}, checkpoint, phase="test", score=score
    )


def queue(root, digest):
    load_job(root, digest)
    out = root / common.RESULTS
    target = out / "status.json"
    state = {
        "manifest": digest,
        "status": "running",
        "jobs": dict.fromkeys(p.READERS[1:], "waiting"),
        "files": {},
    }
    if target.exists():
        state = json.loads(target.read_bytes())
        if state["manifest"] != digest or state["status"] == "complete":
            raise ValueError("Closed or foreign evaluation.")
    for name in p.READERS[1:]:
        if state["jobs"][name] == "finished":
            continue
        state["jobs"][name] = "running"
        state["status"] = "running"
        stage_a.save(target, state)
        print(name, "loading for inference", flush=True)
        result = subprocess.run(
            [sys.executable, "-u", "-m", "scripts.runpod.runner", digest, name],
            check=False,
        )
        if result.returncode:
            state["status"] = "failed_jobs"
            state["jobs"][name] = "failed"
            stage_a.save(target, state)
            return 21
        rel = name + "/record.json"
        data = common.safe(out, rel).read_bytes()
        if not json.loads(data)["finished"]:
            raise ValueError("Missing completion marker.")
        state["files"][rel] = common.sha(data)
        state["jobs"][name] = "finished"
        stage_a.save(target, state)
    state["status"] = "complete"
    stage_a.save(target, state)
    return 0


def main():
    root = Path.cwd()
    digest, arg = sys.argv[1:]
    if (
        not os.environ.get("RUNPOD_POD_ID")
        or root.parent != Path("/workspace/m6b2")
        or root.name != digest
    ):
        raise RuntimeError("Pod workspace required.")
    if arg == "1":
        return queue(root, digest)
    evaluate(root, digest, arg)
    return 0


if __name__ == "__main__":
    try:
        rc = main()
    except Exception as exc:  # noqa: BLE001 - redact model responses and download URLs
        tb = exc.__traceback__
        while tb.tb_next:
            tb = tb.tb_next
        print(
            type(exc).__name__,
            Path(tb.tb_frame.f_code.co_filename).name,
            tb.tb_lineno,
            flush=True,
        )
        rc = 1
    sys.exit(rc)
