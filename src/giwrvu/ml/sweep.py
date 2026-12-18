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
from giwrvu.ml.language import CANDIDATES, SIZES, Prompts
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
VALIDATION_SIZE = 500
TIE_POINTS = 4
B2_MODELS = ("minicpm5_1b", "minicpm5_2b", "gemma4_e2b", "qwen35_2b", "qwen35_4b")


@dataclass(frozen=True)
class Run:
    name: str
    size: int
    rate: float = RATE
    control: str = ""

    @property
    def variant(self):
        # The feed suffix keeps refits separate from the original adapters.
        return self.control.removesuffix("feed2").rstrip("_")

    @property
    def long(self):
        return self.size == 0 or self.variant == "long"

    @property
    def quantized(self):
        return self.variant == "nf4" or CANDIDATES[self.name].quantized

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
    if stage == "B2":
        return [Run(name, 5000, control="long") for name in B2_MODELS]
    if stage == "C":
        finalists = prior[:3]
        trials = [
            Run(r.name, 20000, rate, r.variant)
            for r in finalists
            for rate in (RATE, ALT_RATE)
        ]
        if len(finalists) == 3 and all(r.long for r in finalists):
            trials.append(Run(finalists[0].name, 20000, control="short_reference"))
        return trials
    if stage == "D":
        return [Run(prior[0].name, 50000, control=prior[0].variant)]
    raise BenchmarkError("Unknown training stage.")


def select(runs, counts, *, stage="B"):
    # Stable ties retain the original short prompt, then the main rate in C.
    eligible = ("", "long") if stage in ("B2", "C", "D") else ("",)
    totals = {r: sum(pair) for r, pair in zip(runs, counts, strict=True)}
    ranked = {}
    for run in sorted(totals, key=totals.get, reverse=True):
        if run.variant in eligible:
            ranked.setdefault(run.name, run)
    winners = list(ranked.values())
    if stage == "B2":
        third, fourth = winners[2:4]
        # Compare integer counts across the two equal-sized modes.
        gap = totals[third] - totals[fourth]
        if (
            100 * gap <= TIE_POINTS * (2 * VALIDATION_SIZE)
            and SIZES[fourth.name] < SIZES[third.name]
        ):
            winners[2:4] = fourth, third
    return winners


def requests(stage, full, sample):
    if stage == "A":
        return {"with_type": full, "without_type": sample}
    if stage in ("B", "B2"):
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
        "micro": adapters.FEED,
        "accumulation_steps": adapters.BATCH // adapters.FEED,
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


def run_signature(inputs, run):
    return digest([inputs, asdict(run), CANDIDATES[run.name].revision])


def matched_runs(root, inputs, sample):
    """Reuse the frozen Stage B runs at the fixed feed and refit the others."""
    frozen(root, "B", sample)
    matched = []
    for run in plan("B"):
        path = output(root, "B", run.key)
        state = resume(path, run, run_signature(inputs, run))
        if not state.get("complete"):
            raise BenchmarkError(f"Complete Stage B for {run.key} first.")
        if state.get("micro") != adapters.FEED:
            print(
                f"{run.key} · original feed {state.get('micro')} · separate refit",
                flush=True,
            )
            run = Run(
                run.name, run.size, run.rate, (run.control + "_feed2").lstrip("_")
            )
        matched.append(run)
    return matched


def configuration(stage, run, state):
    """Describe exactly which saved adapter and validation record to use later."""
    fallback = stage == "B2" and state.get("feed_fallback") and run not in plan("B")
    feed = 1 if fallback else adapters.FEED
    if (
        state.get("micro") != feed
        or state.get("accumulation_steps", 4) != adapters.BATCH // feed
        or state.get("seed") != SEED
        or state.get("quantized") != run.quantized
        or state.get("long") != run.long
    ):
        raise BenchmarkError(f"Check the training settings for {run.key}.")
    source = "B" if stage == "B2" and run in plan("B") else stage
    return {
        "run": asdict(run),
        "source": source,
        "prompt": "long" if run.long else "short",
        "quantized": run.quantized,
        "seed": SEED,
        "micro": feed,
        "accumulation_steps": adapters.BATCH // feed,
    }


def run_stage(root, stage, runs, inputs, execute, *, sample=None, modes=MODES):
    scores, missing, signatures = [], [], {}
    states = {}
    if stage == "B2":
        runs = matched_runs(root, inputs, sample) + runs
    for run in runs:
        source = "B" if stage == "B2" and run in plan("B") else stage
        path = output(root, source, run.key)
        signature = signatures[run.key] = run_signature(inputs, run)
        state = resume(path, run, signature)
        if state.get("complete"):
            print(f"{run.key} · already complete", flush=True)
        else:
            print(
                f"Starting {run.key} · {run.rate:g} · feed {state['micro']} × {state['accumulation_steps']} · seed {SEED}",
                flush=True,
            )
            try:
                execute(run, state, partial(save, path, state))
            except pause.Paused:
                raise
            except Exception as exc:  # noqa: BLE001 - isolate failures of any model backend.
                failure = f"{type(exc).__name__}: {exc}"
                print(f"{run.key} failed · {failure}", flush=True)
                state["complete"] = False
                state.setdefault("failures", []).append(failure)
                save(path, state)
            if not state.get("complete"):
                missing.append(run.key)
                continue
        if stage in ("B2", "C", "D"):
            states[run] = state
        counts = [state["metrics"][m]["exact"] for m in modes]
        scores.append(counts)
        print(f"{run.key} validation exact counts {counts}", flush=True)
    if missing:
        raise BenchmarkError("Rerun this stage to finish " + ", ".join(missing))
    if stage == "pilot-1k":
        return
    ranking = select(runs, scores, stage=stage)
    manifest = {
        "ranked": [asdict(r) for r in ranking],
        "signatures": signatures,
        "sample": sample,
    }
    if states:
        manifest["configurations"] = {
            r.key: configuration(stage, r, s) for r, s in states.items()
        }
    if stage == "B2":
        manifest["tie_points"] = TIE_POINTS
        manifest["finalists"] = [r.key for r in ranking[:3]]
    save(output(root, stage, "selection"), manifest)
    print("Selection order · " + ", ".join(r.key for r in ranking))
    return states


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


def load_base(root, run, state, phase):
    if run.name != "gemma4_e2b" or not state.get("gemma_gpu_table"):
        return load(root, run.name, state["quantized"])
    model, tokenizer = load(root, run.name, state["quantized"], gemma_gpu_table=True)
    device = str(model.model.embed_tokens_per_layer.weight.device)
    state.setdefault("per_layer_embedding", {})[phase] = device
    if device != "cuda:0":
        raise BenchmarkError("Expected the per-layer embedding table on GPU 0.")
    return model, tokenizer


def inference(root, run, state):
    model, tokenizer = load_base(root, run, state, "validation")
    if run.size:
        model = adapters.attach(model, run.adapter(root))
    return model.eval(), tokenizer


def evaluate(
    root,
    run,
    state,
    by_mode,
    prompts,
    bases,
    checkpoint,
    *,
    phase="validation",
    score=None,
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
        answers = state["answers"][mode]
        state["metrics"][mode] = (
            score(mode, rows, answers)
            if score
            else summarize(rows, answers, bases, prompts.ids)
        )
    state["complete"] = True
    record(mode)


def fit(root, run, rows, by_mode, prompts, bases, state, write, *, score=None):
    import torch

    checkpoint = timed(state, write)
    path = run.adapter(root)
    if not state.get("trained"):
        torch.manual_seed(SEED)
        model, tokenizer = load_base(root, run, state, "training")
        adapters.train(model, tokenizer, run, rows, prompts, path, state, checkpoint)
        del model, tokenizer
        gc.collect()
        torch.cuda.empty_cache()
    evaluate(root, run, state, by_mode, prompts, bases, checkpoint, score=score)


def b2_fit(run, state, write, execute):
    """On a training OOM only, restart the whole fit once at one note per pass."""
    import torch

    try:
        return execute()
    except torch.cuda.OutOfMemoryError as error:
        if state.get("trained") or state["micro"] != adapters.FEED:
            raise
        reason = f"CUDA OOM at 2 × 4 after {state.get('trained_notes', 0)} saved notes. {error}"
    # Leave the old checkpoint intact. A fresh adapter keeps the entire run at 1 × 8.
    print(f"{run.key} · {reason} · restarting at 1 × 8", flush=True)
    new = initial(run, state["signature"])
    new.update(micro=1, accumulation_steps=8, feed_fallback=reason)
    for key in ("pauses", "failures"):
        if key in state:
            new[key] = state[key]
    state.clear()
    state.update(new)
    write()
    return execute()


def sweep(root, catalog, stage, *, all_5k=False):
    if all_5k and stage != "test":
        raise BenchmarkError("Use --all-5k only with --stage test.")
    try:
        with pause.interruptible():
            _sweep(root, catalog, stage, all_5k=all_5k)
    except pause.Paused as stop:
        print(stop, flush=True)


def _sweep(root, catalog, stage, *, all_5k=False):
    offline(root)
    sets = root / "bench/action_sets.csv"
    prompts = Prompts(catalog, sets)
    bases = action_bases(catalog, sets)
    if stage == "test":
        from giwrvu.ml.final import final

        return final(root, catalog, prompts, bases, all_5k=all_5k)
    prior = {"C": "B2", "D": "C"}.get(stage)
    valid = validation(root)[
        : {"pilot": 32, "pilot-1k": 200}.get(stage, VALIDATION_SIZE)
    ]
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
        train_run = partial(fit, root, run, rows, by_mode, prompts, bases, state, write)
        if stage == "B2":
            return b2_fit(run, state, write, train_run)
        return train_run()

    states = run_stage(root, stage, runs, inputs, execute, sample=sample, modes=modes)
    if stage == "B2":
        from giwrvu.reports.prompts import selection_notes, validation_table

        ranked = frozen(root, stage, sample)
        replaced = {
            r: json.loads(output(root, "B", r.key).read_text())
            for r in plan("B")
            if r not in states
        }
        report = validation_table(
            valid, states, prompts.ids, bases, superseded=replaced
        )
        report += "\n" + selection_notes(ranked, states, len(valid))
        local(root, "bench/out/m6b2/B2/validation.md").write_text(
            report, encoding="utf-8"
        )
        print(report, flush=True)
    if stage == "pilot-1k":
        from giwrvu.reports.diagnosis import pilot_report

        state = json.loads(output(root, stage, runs[0].key).read_text())
        report = pilot_report(state, valid, prompts.ids)
        local(root, "bench/out/m6b2/pilot-1k/summary.md").write_text(
            report, encoding="utf-8"
        )
        print(report)
