"""Build the exact synthetic payload locally. No filesystem recursion or Git archive."""

import inspect
import io
import json
import tarfile
from pathlib import Path

from giwrvu.catalog import CONTEXTS, load_catalog
from giwrvu.extract.benchmark import BenchmarkError
from giwrvu.extract.phrases import BASE
from giwrvu.extract.reader import Reading
from giwrvu.ml import stage_a, sweep
from giwrvu.ml.language import Prompts
from giwrvu.reports.benchmark import action_bases, normalize
from scripts.runpod import common

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "bench/out/m6b2/runpod"
# Fingerprints of the original M6b1 synthetic inputs. Never pack a replacement silently.
ORIGINAL = {
    "train-50000.jsonl": "ad34a14533be98d17768a8bd92777ed168b0189acd68de24111012335aba8d8b",
    "train-5000.jsonl": "24647fdf6547177b405cc19e5cc135c936fe01bc5154ccb62176a92474937cf6",
    "train-20000.jsonl": "7c9ee4b42c83b009f1884a1895a11ecce99faaa34d4a3251b29699639094b50c",
    "val.jsonl": "f9a55d1b459a3821f0da034eb67a6425a65cef33d55c67660416f16fab559d0e",
}


def generated(cycle="20k"):
    # Keep these source definitions intact without transitively importing the app,
    # its settings loader, fee schedule, web layer or the rule matcher on the Pod.
    support = {
        "catalog": f"CONTEXTS = {CONTEXTS!r}\n",
        "extract/benchmark": inspect.getsource(BenchmarkError),
        "extract/reader": "from dataclasses import dataclass, replace\n"
        + inspect.getsource(Reading),
        "reports/benchmark": (
            "from __future__ import annotations\nimport csv\nfrom collections import defaultdict\n"
            f"BASE = {BASE!r}\n"
            + inspect.getsource(action_bases)
            + "\n"
            + inspect.getsource(normalize)
        ),
    }
    catalog = load_catalog(ROOT / "catalog")
    sets = ROOT / "bench/action_sets.csv"
    prompts = Prompts(catalog, sets)
    bases = action_bases(catalog, sets)
    return {
        **{
            f"src/giwrvu/{name}.py": source.encode() for name, source in support.items()
        },
        common.VALID: validation(cycle, bases),
        "prompts.json": json.dumps(
            {
                "ids": sorted(prompts.ids),
                "lists": list(prompts.lists.items()),
                "bases": bases,
            },
            sort_keys=True,
        ).encode(),
    }


def validation(cycle, bases):
    if cycle in common.V21_RUNS:
        return common.safe(ROOT, "bench/out/v2/val-500.jsonl").read_bytes()
    raw = common.safe(ROOT, "bench/out/val.jsonl").read_bytes()
    if common.sha(raw) != ORIGINAL["val.jsonl"]:
        raise ValueError("Validation source changed.")
    selected = stage_a.validation(ROOT)[:500]
    if sweep.digest([selected, bases]) != common.SAMPLE:
        raise ValueError("Not the frozen B2 sample.")
    lines = {json.loads(line)["id"]: line for line in raw.splitlines(keepends=True)}
    return b"".join(lines[r["id"]] for r in selected)


def verify_bootstrap(manifest):
    paths = {
        f"scripts/runpod/{name}": value for name, value in manifest["bootstrap"].items()
    }
    common.verify_files(
        ROOT, paths, {"scripts/runpod/guard.py", "scripts/runpod/channel.py"}
    )


def prepare(cycle="20k", winner=None):
    jobs = common.plan(cycle, winner)
    output = OUT / cycle
    if output.resolve() != output:
        raise ValueError("Refusing redirected paths.")
    output.mkdir(mode=0o700, parents=True, exist_ok=True)
    parts = generated(cycle)
    if cycle in common.V21_RUNS:
        source = "bench/out/v2.1/"
        meta = json.loads(common.safe(ROOT, source + "manifest.json").read_bytes())
        for path in (
            "catalog/actions.csv",
            "catalog/aliases.csv",
            "bench/action_sets.csv",
        ):
            if common.sha(common.safe(ROOT, path).read_bytes()) != meta["inputs"][path]:
                raise ValueError("Prompt source changed.")
        train = common.safe(ROOT, source + "train-20000.jsonl").read_bytes()
        if (
            common.sha(train) != common.V21_TRAIN
            or common.sha(parts[common.VALID]) != common.V21_VAL
        ):
            raise ValueError("Expected frozen v2.1 train and v2 validation.")
        parts["bench/out/train-20000.jsonl"] = train
    for name in sorted(common.names(cycle) - parts.keys()):
        data = common.safe(ROOT, name).read_bytes()
        digest = ORIGINAL.get(Path(name).name)
        if digest and common.sha(data) != digest:
            raise ValueError(f"Unrecognized training source: {name}")
        parts[name] = data
    manifest = {
        "cycle": cycle,
        "winner": winner,
        "files": {k: common.sha(v) for k, v in sorted(parts.items())},
        "bytes": sum(map(len, parts.values())),
        "sample": common.V21_VAL if cycle in common.V21_RUNS else common.SAMPLE,
        "bootstrap": {
            name: common.sha(common.safe(ROOT, "scripts/runpod/" + name).read_bytes())
            for name in ("guard.py", "channel.py")
        },
    }
    data = (json.dumps(manifest, sort_keys=True, indent=2) + "\n").encode()
    digest = common.sha(data)
    dest = output / digest
    if dest.resolve() != dest:
        raise ValueError("Unsafe output directory.")
    dest.mkdir(mode=0o700, exist_ok=True)
    for name, blob in {**parts, "manifest.json": data}.items():
        path = dest / name
        if path.resolve() != path:
            raise ValueError("Unsafe payload path.")
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.exists():
            with path.open("xb") as file:
                file.write(blob)
    common.verify(dest, digest)
    prompts, _, valid = common.inputs(dest)
    for run in jobs:
        common.training(dest, run, prompts, valid)
    return dest


def archive(dest):
    manifest = common.verify(dest, dest.name)
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name in ["manifest.json", *sorted(manifest["files"])]:
            data = common.safe(dest, name).read_bytes()
            expected = dest.name if name == "manifest.json" else manifest["files"][name]
            if common.sha(data) != expected:
                raise ValueError("Payload changed during packing.")
            item = tarfile.TarInfo(name)
            item.size = len(data)
            item.mode = 0o600
            tar.addfile(item, io.BytesIO(data))
    return buf.getvalue()
