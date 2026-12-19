"""Resumable zero-shot validation. This stage cannot open test or golden notes."""

import gc
import hashlib
import json
import subprocess
from importlib.metadata import version
from pathlib import Path
from random import Random
from tempfile import NamedTemporaryFile
from time import perf_counter

from giwrvu.extract.benchmark import BenchmarkError
from giwrvu.ml.inference import MAX_ANSWER, encode, generate, load, offline, prefix_plan
from giwrvu.ml.language import CANDIDATES, Prompts, parse_answer
from giwrvu.ml.snapshots import local
from giwrvu.reports.benchmark import action_bases, normalize

SEED = 7
MODES = ("with_type", "without_type")


def validation(root):
    path = local(root, "bench/out/val.jsonl")
    with path.open(encoding="utf-8") as f:
        rows = [json.loads(line) for line in f]
    ids = {row["id"] for row in rows}
    if (
        len(rows) != 2000
        or len(ids) != 2000
        or not all(key.startswith("val-") for key in ids)
    ):
        raise BenchmarkError("Stage A needs the 2,000 distinct M6b1 validation notes.")
    return Random(SEED).sample(rows, 1000)


def summarize(rows, answers, bases, ids):
    exact = invalid = unknown = 0
    for row in rows:
        answer, dropped = parse_answer(answers[row["id"]], ids)
        invalid += answer.abstained
        unknown += dropped
        exact += normalize(answer.actions, bases) == normalize(
            set(row["gold_actions"]), bases
        )
    return {"cases": len(rows), "exact": exact, "invalid": invalid, "unknown": unknown}


def save(path, state):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile("w", dir=path.parent, delete_on_close=False) as f:
        json.dump(state, f, sort_keys=True)
        f.close()
        Path(f.name).replace(path)


def smaller_batch(state, batch, mode):
    """First shrink batches. Then process the complete prompt in shorter chunks."""
    if batch > 1:
        limit = state["batch_limit"] = max(1, batch // 2)
        state["retries"].append(f"{mode} batch {batch} to {limit}")
        return True
    if state.get("chunk", 1024) > 64:
        state["batch_limit"] = 1
        state["chunk"] = state.get("chunk", 1024) // 2
        state["retries"].append(f"{mode} prompt chunks of {state['chunk']} tokens")
        return True
    return False


def _predict(model, tokenizer, rows, prompts, mode, state, checkpoint, *, long=True):
    import torch

    answers = state["answers"][mode]
    todo = [r for r in rows if r["id"] not in answers]
    if not todo:
        return
    inputs = encode(
        tokenizer,
        [
            prompts.render(
                row["text"], row["context"] if mode == "with_type" else None, long=long
            )
            for row in todo
        ],
    )
    pairs = sorted(zip(todo, inputs, strict=True), key=lambda pair: len(pair[1]))
    limit = state["batch_limit"]
    # Bound the temporary prefill tensors. Never truncate the allowed list or a note.
    token_budget = state["token_budget"]
    while pairs:
        batch = min(limit, len(pairs))
        while batch > 1:
            width = len(pairs[batch - 1][1])
            if width * batch <= token_budget:
                break
            length, originals, _ = prefix_plan([tokens for _, tokens in pairs[:batch]])
            if (
                width * batch <= state["cache_budget"]
                and length * len(originals) <= token_budget
                and batch * 64 <= token_budget
            ):
                break
            batch -= 1
        try:
            model.generation_config.prefill_chunk_size = state.get("chunk")
            values = generate(model, tokenizer, [tokens for _, tokens in pairs[:batch]])
        except torch.cuda.OutOfMemoryError:
            if not smaller_batch(state, batch, mode):
                raise
            limit = state["batch_limit"]
            checkpoint()
        else:
            for (row, _), value in zip(pairs[:batch], values, strict=True):
                answers[row["id"]] = value
            del pairs[:batch]
            state["batches"][mode].append(batch)
            checkpoint()
            if torch.cuda.memory_reserved() > 3500 * 2**20:
                torch.cuda.empty_cache()
            if len(answers) == batch or len(answers) % 100 < batch or not pairs:
                print(
                    f"{state['reader']} {mode} {len(answers)}/{len(rows)} · "
                    f"{state['seconds']:.1f} s · {state['peak_mib']} MiB",
                    flush=True,
                )
            continue
        gc.collect()
        torch.cuda.empty_cache()


def available_mib():
    """WSL can report much more virtual space to CUDA than the device has free."""
    try:
        result = subprocess.run(
            [
                "nvidia-smi",
                "--id=0",
                "--query-gpu=memory.free",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            check=True,
            timeout=10,
        )
        return int(result.stdout.strip())
    except (OSError, ValueError, subprocess.SubprocessError):
        import torch

        return torch.cuda.mem_get_info()[0] // 2**20


def apply_limits(state, name, free, max_batch=None):
    if max_batch is not None:
        if max_batch < 1:
            raise BenchmarkError("Use a positive batch limit.")
        if max_batch < state["batch_limit"]:
            state["retries"].append(
                f"Batch cap {max_batch} after {sum(map(len, state.get('answers', {}).values()))} answers"
            )
            state["batch_limit"] = max_batch
    if free >= 5500:
        return
    # Physical headroom for the prompt tensors and the per-note attention state.
    batch, tokens, cached = {
        "qwen35_08b": (40, 8500, 42000),
        "minicpm5_1b": (48, 8200, 42000),
        "qwen35_2b": (32, 4800, 35000),
        "minicpm5_2b": (28, 4400, 23000),
        "qwen35_4b": (12, 2600, 9500),
        "gemma4_e2b": (18, 3500, 21000),
    }[name]
    if state["cache_budget"] > cached:
        state["retries"].append(f"Reduced batch limits with {free} MiB free")
        state["batch_limit"] = min(state["batch_limit"], batch)
        state["token_budget"] = tokens
        state["cache_budget"] = cached


def signature_for(spec, versions, rows, prompts):
    return hashlib.sha256(
        json.dumps(
            [
                spec.revision,
                versions,
                MAX_ANSWER,
                rows,
                [prompts.render("", key, long=True) for key in prompts.lists],
            ],
            sort_keys=True,
        ).encode()
    ).hexdigest()


def run_one(root, name, rows, prompts, bases, max_batch):
    import torch

    path = local(root, f"bench/out/m6b2/stage-a/{name}.json")
    spec = CANDIDATES[name]
    versions = {
        pkg: version(pkg)
        for pkg in (
            "torch",
            "transformers",
            "bitsandbytes",
            "accelerate",
            "peft",
            "huggingface-hub",
        )
    }
    signature = signature_for(spec, versions, rows, prompts)
    state = {
        "reader": name + "_zero",
        "signature": signature,
        "revision": spec.revision,
        "device": torch.cuda.get_device_name(),
        "versions": versions,
        "seed": SEED,
        "answers": {mode: {} for mode in MODES},
        "batches": {mode: [] for mode in MODES},
        "metrics": {},
        "seconds": 0,
        "peak_mib": 0,
        "retries": ["Per-layer embedding on CPU"] if name == "gemma4_e2b" else [],
        "quantized": spec.quantized,
        "batch_limit": 64 if not spec.quantized else 40,
        "token_budget": 14000 if not spec.quantized else 6500,
        "cache_budget": {
            "qwen35_08b": 72000,
            "minicpm5_1b": 74000,
            "qwen35_2b": 60000,
            "minicpm5_2b": 41000,
            "qwen35_4b": 24000,
            "gemma4_e2b": 48000,
        }[name],
    }
    if path.exists():
        state = json.loads(path.read_text())
        if state["signature"] != signature:
            raise BenchmarkError(
                f"{name} validation inputs changed. Archive this run first."
            )
        if state.get("complete"):
            print(f"{name} · already complete", flush=True)
            return
    torch.cuda.empty_cache()
    apply_limits(state, name, available_mib(), max_batch)
    torch.cuda.reset_peak_memory_stats()
    previous = state["seconds"]
    start = perf_counter()

    def checkpoint():
        state["seconds"] = round(previous + perf_counter() - start, 3)
        state["peak_mib"] = max(
            state["peak_mib"], round(torch.cuda.max_memory_allocated() / 2**20)
        )
        save(path, state)

    while True:
        try:
            torch.manual_seed(SEED)
            model, tokenizer = load(root, name, state["quantized"])
            for mode in MODES:
                _predict(model, tokenizer, rows, prompts, mode, state, checkpoint)
                result = summarize(rows, state["answers"][mode], bases, prompts.ids)
                state["metrics"][mode] = result
                print(state["reader"], mode, result, flush=True)
            state["complete"] = True
            checkpoint()
            return
        except torch.cuda.OutOfMemoryError:
            if state["quantized"]:
                checkpoint()
                raise
            state["quantized"] = True
            state["retries"].append("bf16 exhausted memory. Restarted in NF4.")
            for mode in MODES:
                state["answers"][mode].clear()
                state["batches"][mode].clear()
            state["metrics"].clear()
            checkpoint()
        model = tokenizer = None
        gc.collect()
        torch.cuda.empty_cache()


def stage_a(root, catalog, names, max_batch=None):
    if not names:
        raise BenchmarkError("Select the models to run.")
    offline(root)
    import torch

    if not torch.cuda.is_available() or not torch.cuda.is_bf16_supported():
        raise BenchmarkError("Stage A needs the WSL CUDA device with bf16 support.")
    rows = validation(root)
    sets = root / "bench/action_sets.csv"
    prompts = Prompts(catalog, sets)
    bases = action_bases(catalog, sets)
    failed = []
    for name in names:
        print(f"Starting {name}", flush=True)
        try:
            run_one(root, name, rows, prompts, bases, max_batch)
        except (ValueError, RuntimeError, OSError) as exc:
            print(f"{name} failed: {exc}", flush=True)
            failed.append(name)
        gc.collect()
        torch.cuda.empty_cache()
    if failed:
        raise BenchmarkError("Unfinished Stage A runs: " + ", ".join(failed))
