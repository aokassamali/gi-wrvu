"""One fresh Python process per fit. No stage selection or test-set entry point."""

import json
import os
import subprocess
import sys
from importlib.metadata import version
from pathlib import Path

from giwrvu.ml import inference, pause, snapshots, stage_a, sweep
from scripts.runpod import common


def hardware():
    import torch

    gpu, driver = (
        subprocess.check_output(
            ["nvidia-smi", "--query-gpu=name,driver_version", "--format=csv,noheader"],
            text=True,
            timeout=15,
        )
        .strip()
        .split(", ")
    )
    if (
        sys.version_info[:2] != (3, 12)
        or version("torch") != "2.15.0"
        or torch.version.cuda != "13.2"
        or torch.cuda.device_count() != 1
        or not torch.cuda.is_bf16_supported()
    ):
        raise ValueError("Expected one CUDA 13.2 device, Python 3.12 and torch 2.15.0.")
    x = torch.ones((16, 16), device="cuda", dtype=torch.bfloat16, requires_grad=True)
    (x @ x).sum().backward()
    torch.cuda.synchronize()
    return {
        "gpu": gpu,
        "driver": driver,
        "cuda": torch.version.cuda,
        "torch": torch.__version__,
        "python": sys.version.split()[0],
        "triton": version("triton"),
        "fla": version("fla-core"),
    }


def execute(root, bundle, job):
    info = hardware()
    manifest = common.verify(root, bundle)
    run = next(
        r for r in common.plan(manifest["cycle"], manifest["winner"]) if r.key == job
    )
    prompts, bases, valid = common.inputs(root)
    train, signature = common.training(root, run, prompts, valid)
    path = root / common.RESULTS / job / "record.json"
    state = sweep.resume(path, run, signature)
    if (
        state.get("manifest", bundle) != bundle
        or state.get("hardware", {}).get("gpu", info["gpu"]) != info["gpu"]
    ):
        raise ValueError("Resume requires the original inputs and GPU type.")
    if state.get("complete"):
        common.counts(run, state, bundle)
        return
    state.update(
        hardware=info,
        manifest=bundle,
        validation_sample=manifest["sample"],
        hashes=manifest["files"],
        device=info["gpu"],
        gemma_gpu_table=run.name == "gemma4_e2b",
    )

    published = False

    def write():
        nonlocal published
        if state.get("trained") and not published:
            common.publish_adapter(root, run)
            published = True
        if state.get("trained_notes") == 512 and "first_512_seconds" not in state:
            state["first_512_seconds"] = state["train_seconds"]
            print(job, "first 512 training seconds", state["train_seconds"], flush=True)
        stage_a.save(path, state)

    write()
    snapshot = snapshots.folder(root, run.name) / ".complete"
    if (
        not snapshot.is_file()
        or snapshot.read_text() != snapshots.CANDIDATES[run.name].revision
    ):
        # Fresh process. Only the existing public, pinned downloader may go online.
        print(job, "fetching publisher snapshot", flush=True)
        subprocess.run(
            [sys.executable, "-m", "giwrvu.ml.snapshots", run.name],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=2700,
        )
    inference.offline(root)
    with pause.interruptible():
        sweep.fit(
            root,
            run,
            train,
            common.by_mode(run, valid),
            prompts,
            bases,
            state,
            write,
            score=common.scorer(run, prompts, bases),
        )
    counts = common.counts(run, state, bundle)
    print(job, info["gpu"], "strict exact counts", counts, flush=True)


def main():
    root = Path.cwd()
    if not os.environ.get("RUNPOD_POD_ID") or root.parent != Path("/workspace/m6b2"):
        raise RuntimeError("Only run inside the designated Pod workspace.")
    snapshots.environment(root)
    if sys.argv[1:] == ["check"]:
        print(json.dumps(hardware()), flush=True)
        return
    try:
        execute(root, *sys.argv[1:])
    except pause.Paused:
        sys.exit(75)
    except Exception as exc:  # noqa: BLE001 - redact third-party exception messages
        # HTTP errors can include signed URLs. Preserve location and class only.
        frame = exc.__traceback__
        while frame.tb_next:
            frame = frame.tb_next
        print(
            "Failed",
            type(exc).__name__,
            Path(frame.tb_frame.f_code.co_filename).name,
            frame.tb_lineno,
            flush=True,
        )
        sys.exit(1)


if __name__ == "__main__":
    main()
