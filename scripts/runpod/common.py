"""Shared checks for the detached, validation-only M6b2 jobs."""

import hashlib
import json
from pathlib import Path

from giwrvu.ml import adapters, stage_a, sweep
from giwrvu.ml.language import CANDIDATES, Prompts
from giwrvu.ml.training import _examples

GATE = sweep.Run(sweep.SMALL, 5000, control="long")
NF4_GATE = sweep.Run("minicpm5_2b", 5000, control="long")
GATES = {GATE: 864, NF4_GATE: 894}
NF4_SIGNATURE = "088803f80f2cfe38a23cc9a9760f8faf6a9c05d9650181bd0f2941232d50980c"
GATE_SIGNATURE = "18e81719e88cdd48cad6d85734e84ade3f8d1e6ab46b499b443e8e99c6f4876e"
SAMPLE = "f4679db41119e0dc2f96cc71b016d4bbfd477a5a669e86701ebafd88532f4ebf"
MODULES = (
    "adapters",
    "inference",
    "language",
    "pause",
    "restart",
    "snapshots",
    "stage_a",
    "sweep",
    "training",
)
SUPPORT = ("catalog", "extract/benchmark", "extract/reader", "reports/benchmark")
RESULTS = Path("bench/out/pod")
VALID = "bench/out/validation-500.jsonl"


def plan(cycle, winner=None):
    jobs = [
        sweep.Run(name, 20000, control="long")
        for name in (sweep.SMALL, "qwen35_4b", "gemma4_e2b", "minicpm5_2b")
    ]
    jobs.append(sweep.Run("qwen35_4b", 20000))
    if cycle == "20k" and winner is None:
        return [*GATES, *jobs]
    if cycle == "short" and winner is None:
        return [jobs[-1]]
    if cycle == "50k":
        for job in jobs:
            if job.key == winner:
                return [sweep.Run(job.name, 50000, control=job.control)]
    raise ValueError("Choose 20k or one separately approved 20k winner for 50k.")


def comparable(counts, job=GATE):
    # Each reader has a separate two-mode baseline and a four-point margin.
    return (
        len(counts) == 2
        and all(0 <= n <= 500 for n in counts)
        and abs(sum(counts) - GATES[job]) <= 40
    )


def names(cycle):
    if cycle not in ("20k", "50k", "short"):
        raise ValueError("Unexpected cycle.")
    return {
        "pyproject.toml",
        "uv.lock",
        "prompts.json",
        VALID,
        *(
            f"bench/out/train-{n}.jsonl"
            for n in {"20k": (5000, 20000), "short": (20000,), "50k": (50000,)}[cycle]
        ),
        *(f"src/giwrvu/ml/{m}.py" for m in MODULES),
        *(f"src/giwrvu/{m}.py" for m in SUPPORT),
        *(
            f"scripts/runpod/{m}"
            for m in ("common.py", "worker.py", "runner.py", "setup.sh")
        ),
    }


def publish_adapter(root, job):
    out = root / RESULTS
    folder = out / job.key
    folder.mkdir(parents=True, exist_ok=True)
    hashes = {}
    for name in ("adapter_config.json", "adapter_model.safetensors"):
        data = safe(job.adapter(root), name).read_bytes()
        if not data:
            raise ValueError("Empty adapter.")
        path = folder / name
        temp = folder / (name + ".tmp")
        temp.write_bytes(data)
        temp.replace(path)
        hashes[f"{job.key}/{name}"] = sha(data)
    stage_a.save(folder / "ready.json", hashes)


def artifacts(run):
    return {
        f"{run.key}/{f}"
        for f in ("record.json", "adapter_model.safetensors", "adapter_config.json")
    }


def sha(data):
    return hashlib.sha256(data).hexdigest()


def safe(root, name):
    file = root / name
    if file.resolve() != file or not file.is_relative_to(root) or not file.is_file():
        raise ValueError(f"Unsafe or missing file: {name}")
    return file


def verify_files(root, hashes, expected):
    if set(hashes) != set(expected):
        raise ValueError("File list differs from allowlist.")
    for name, digest in hashes.items():
        if sha(safe(root, name).read_bytes()) != digest:
            raise ValueError(f"Hash mismatch: {name}")


def verify(root, expected_hash):
    raw = safe(root, "manifest.json").read_bytes()
    if sha(raw) != expected_hash:
        raise ValueError("Wrong manifest.")
    manifest = json.loads(raw)
    cycle = manifest["cycle"]
    plan(cycle, manifest["winner"])
    verify_files(root, manifest["files"], names(cycle))
    return manifest


def inputs(root):
    # Rehydrate the exact locally rendered lists, without sending the catalog.
    data = json.loads((root / "prompts.json").read_bytes())
    prompts = Prompts.__new__(Prompts)
    prompts.ids = frozenset(data["ids"])
    prompts.lists = dict(data["lists"])
    bases = data["bases"]
    rows = [json.loads(line) for line in (root / VALID).read_bytes().splitlines()]
    if len(rows) != 500 or sweep.digest([rows, bases]) != SAMPLE:
        raise ValueError("B2 validation sample mismatch.")
    return prompts, bases, rows


def training(root, run, prompts, valid):
    rows = _examples(root / "bench/out", "train", run.size)
    # Match the existing local sweep signature, including the exact prompt order.
    digest = sweep.digest(
        [
            stage_a.signature_for(
                CANDIDATES[sweep.SMALL], sweep.environment(), valid, prompts
            ),
            rows,
            stage_a.SEED,
            adapters.RANK,
            adapters.ALPHA,
            adapters.TARGETS,
            adapters.BATCH,
            1,
        ]
    )
    signature = sweep.run_signature(digest, run)
    if (
        run in GATES
        and signature != {GATE: GATE_SIGNATURE, NF4_GATE: NF4_SIGNATURE}[run]
    ):
        raise ValueError("The gate no longer matches the local 5k run.")
    return rows, signature


def counts(run, record, bundle):
    if not (
        record["complete"]
        and record["trained"]
        and record["reader"] == run.key
        and record["manifest"] == bundle
        and record["device"]
        and record["trained_notes"] == run.size
        and record["steps"] == run.size // 8
        and record["quantized"] == run.quantized
        and record["long"] == run.long
        and record["run"]["rate"] == 0.0002
        and record["seed"] == 7
        and record["micro"] == 2
        and record["accumulation_steps"] == 4
    ):
        raise ValueError("Wrong training configuration or incomplete run.")
    if run.name == "gemma4_e2b" and record.get("per_layer_embedding") != {
        "training": "cuda:0",
        "validation": "cuda:0",
    }:
        raise ValueError("Unverified Gemma table location.")
    result = []
    for mode in stage_a.MODES:
        m = record["metrics"][mode]
        if (
            m["cases"] != 500
            or len(record["answers"][mode]) != 500
            or not 0 <= m["exact"] <= 500
        ):
            raise ValueError("Incomplete validation.")
        result.append(m["exact"])
    return tuple(result)
