"""One resumable stage per invocation. Model promotion sees validation counts only."""

import gc
import hashlib
import json
from dataclasses import asdict, dataclass
from functools import partial
from importlib.metadata import version
from time import perf_counter

from giwrvu.extract.benchmark import BenchmarkError
from giwrvu.ml import adapters, pause
from giwrvu.ml.inference import load, offline
from giwrvu.ml.language import CANDIDATES, Prompts
from giwrvu.ml.snapshots import local
from giwrvu.ml.stage_a import (
    MODES,
    SEED,
    _predict,
    apply_limits,
    available_mib,
    save,
    signature_for,
    summarize,
    validation,
)
from giwrvu.ml.training import _examples
from giwrvu.reports.benchmark import action_bases

RATE = 2e-4
ALT_RATE = 1e-4
SMALL = "qwen35_08b"


@dataclass(frozen=True)
class Run:
    name: str
    size: int
    rate: float = RATE
    control: str = ""

    @property
    def long(self):
        return self.size == 0 or self.control == "long"

    @property
    def quantized(self):
        return self.control == "nf4" or CANDIDATES[self.name].quantized

    @property
    def key(self):
        size = {0: "zero", 96: "pilot"}.get(self.size, f"ft{self.size // 1000}k")
        suffix = "_1e4" if self.rate == ALT_RATE else ""
        return f"{self.name}_{size}{suffix}" + (
            "_" + self.control if self.control else ""
        )

    def adapter(self, root):
        return local(root, f"private/models/m6b2/adapters/{self.key}")


def plan(stage, prior=()):
    if stage == "pilot":
        return [Run(SMALL, 96)]
    if stage == "pilot-1k":
        return [Run(SMALL, 1000)]
    if stage == "B":
        return [Run(name, 5000) for name in CANDIDATES] + [
            Run(SMALL, 5000, control=c) for c in ("nf4", "long")
        ]
    if stage == "C":
        return [
            Run(r.name, 20000, rate) for r in prior[:3] for rate in (RATE, ALT_RATE)
        ]
    if stage == "D":
        return [Run(prior[0].name, 50000)]
    raise BenchmarkError("Unknown training stage.")


def select(runs, counts):
    # Equal-sized modes. Stable ties prefer the main learning rate and prior order.
    ranked = {}
    for run, score in sorted(
        zip(runs, counts, strict=True), key=lambda pair: -sum(pair[1])
    ):
        if not run.control:
            ranked.setdefault(run.name, run)
    return list(ranked.values())


def requests(stage, full, sample):
    if stage == "A":
        return {"with_type": full, "without_type": sample}
    if stage == "B":
        return {"with_type": sample}
    if stage == "C":
        return {"with_type": full}
    if stage == "D":
        return {m: full for m in MODES}
    raise BenchmarkError("Unknown scoring stage.")


def output(root, stage, key):
    return local(root, f"bench/out/m6b2/{stage}/{key}.json")


def frozen(root, stage, sample=None):
    path = output(root, stage, "selection")
    if not path.is_file():
        raise BenchmarkError(f"Complete --stage {stage} first.")
    selection = json.loads(path.read_text())
    if sample is not None and selection.get("sample") != sample:
        raise BenchmarkError("The validation sample or settings changed across stages.")
    return [Run(**data) for data in selection["ranked"]]


def digest(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True).encode()).hexdigest()


def initial(run, signature):
    return {
        "reader": run.key,
        "signature": signature,
        "answers": {m: {} for m in MODES},
        "batches": {m: [] for m in MODES},
        "metrics": {},
        "long": run.long,
        "quantized": run.quantized,
        "batch_limit": 32,
        "token_budget": 5400,
        "cache_budget": 24000,
        "seconds": 0,
        "peak_mib": 0,
        "retries": [],
        "run": asdict(run),
        "seed": SEED,
    }


def resume(path, run, signature):
    if not path.exists():
        return initial(run, signature)
    state = json.loads(path.read_text())
    if state["signature"] != signature:
        raise BenchmarkError(
            f"Inputs changed for {run.key}. Archive the old run first."
        )
    return state


def run_stage(root, stage, runs, inputs, execute, *, sample=None, modes=MODES):
    scores, missing, signatures = [], [], {}
    for run in runs:
        path = output(root, stage, run.key)
        signature = signatures[run.key] = digest(
            [inputs, asdict(run), CANDIDATES[run.name].revision]
        )
        state = resume(path, run, signature)
        if state.get("complete"):
            print(f"{run.key} · already complete", flush=True)
        else:
            print(f"Starting {run.key} · {run.rate:g}", flush=True)
            try:
                execute(run, state, partial(save, path, state))
            except (OSError, RuntimeError, ValueError) as exc:
                print(f"{run.key} failed · {exc}", flush=True)
            if not state.get("complete"):
                missing.append(run.key)
                continue
        counts = [state["metrics"][m]["exact"] for m in modes]
        scores.append(counts)
        print(f"{run.key} validation exact counts {counts}", flush=True)
    if missing:
        raise BenchmarkError("Rerun this stage to finish " + ", ".join(missing))
    if stage == "pilot-1k":
        return
    ranking = select(runs, scores)
    save(
        output(root, stage, "selection"),
        {
            "ranked": [asdict(r) for r in ranking],
            "signatures": signatures,
            "sample": sample,
        },
    )
    print("Validation order · " + ", ".join(r.key for r in ranking))


def environment():
    return {
        p: version(p)
        for p in (
            "torch",
            "transformers",
            "bitsandbytes",
            "accelerate",
            "peft",
            "huggingface-hub",
        )
    }


def timed(state, write):
    import torch

    if not torch.cuda.is_available() or not torch.cuda.is_bf16_supported():
        raise BenchmarkError("Use the WSL CUDA device with bf16 support.")
    gc.collect()
    torch.cuda.empty_cache()
    torch.cuda.reset_peak_memory_stats()
    state.update(device=torch.cuda.get_device_name(), versions=environment())
    previous = state["seconds"]
    start = perf_counter()

    def checkpoint():
        state["seconds"] = round(previous + perf_counter() - start, 3)
        state["peak_mib"] = max(
            state["peak_mib"], round(torch.cuda.max_memory_allocated() / 2**20)
        )
        write()

    return checkpoint


def inference(root, run, state):
    model, tokenizer = load(root, run.name, state["quantized"])
    if run.size:
        model = adapters.attach(model, run.adapter(root))
    return model.eval(), tokenizer


def evaluate(
    root, run, state, by_mode, prompts, bases, checkpoint, *, phase="validation"
):
    import torch

    apply_limits(state, run.name, available_mib())
    model, tokenizer = inference(root, run, state)
    torch.cuda.synchronize()
    start = perf_counter()
    previous = state.get("predict_seconds", 0)

    def record(mode):
        state["predict_seconds"] = round(previous + perf_counter() - start, 3)
        pause.boundary(state, phase, len(state["answers"][mode]), checkpoint, mode=mode)

    for mode, rows in by_mode.items():
        if pause.requested():
            record(mode)
        _predict(
            model,
            tokenizer,
            rows,
            prompts,
            mode,
            state,
            partial(record, mode),
            long=run.long,
        )
        state["metrics"][mode] = summarize(
            rows, state["answers"][mode], bases, prompts.ids
        )
    state["complete"] = True
    record(mode)


def fit(root, run, rows, by_mode, prompts, bases, state, write):
    import torch

    checkpoint = timed(state, write)
    path = run.adapter(root)
    while not state.get("trained"):
        try:
            torch.manual_seed(SEED)
            model, tokenizer = load(root, run.name, state["quantized"])
            adapters.train(
                model, tokenizer, run, rows, prompts, path, state, checkpoint
            )
        except torch.cuda.OutOfMemoryError:
            if state["quantized"]:
                checkpoint()
                raise
            state["quantized"] = True
            state["retries"].append("Restarted in NF4 after exhausting bf16 memory")
            (path / "resume.pt").unlink(missing_ok=True)
            checkpoint()
        model = tokenizer = None
        gc.collect()
        torch.cuda.empty_cache()
    evaluate(root, run, state, by_mode, prompts, bases, checkpoint)


def sweep(root, catalog, stage):
    try:
        with pause.interruptible():
            _sweep(root, catalog, stage)
    except pause.Paused as stop:
        print(stop, flush=True)


def _sweep(root, catalog, stage):
    offline(root)
    sets = root / "bench/action_sets.csv"
    prompts = Prompts(catalog, sets)
    bases = action_bases(catalog, sets)
    if stage == "test":
        from giwrvu.ml.final import final

        return final(root, catalog, prompts, bases)
    prior = {"C": "B", "D": "C"}.get(stage)
    valid = validation(root)[: {"pilot": 32, "pilot-1k": 200}.get(stage, 500)]
    modes = ("with_type",) if stage == "pilot-1k" else MODES
    by_mode = {mode: valid for mode in modes}
    sample = digest([valid, bases])
    runs = plan(stage, frozen(root, prior, sample) if prior else ())
    size = runs[0].size
    rows = _examples(
        root.resolve() / "bench/out", "train", 5000 if stage == "pilot" else size
    )[:size]
    inputs = digest(
        [
            signature_for(CANDIDATES[SMALL], environment(), valid, prompts),
            rows,
            SEED,
            adapters.RANK,
            adapters.ALPHA,
            adapters.TARGETS,
            adapters.BATCH,
            1,
        ]
    )

    def execute(run, state, write):
        fit(root, run, rows, by_mode, prompts, bases, state, write)

    run_stage(root, stage, runs, inputs, execute, sample=sample, modes=modes)
    if stage == "pilot-1k":
        from giwrvu.reports.diagnosis import pilot_report

        state = json.loads(output(root, stage, runs[0].key).read_text())
        report = pilot_report(state, valid, prompts.ids)
        local(root, "bench/out/m6b2/pilot-1k/summary.md").write_text(
            report, encoding="utf-8"
        )
        print(report)
