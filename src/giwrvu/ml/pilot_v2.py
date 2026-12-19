"""The single M6b-4 pilot, isolated from the v1 sweep and its adapters."""

import hashlib
import json

from giwrvu.extract.benchmark import BenchmarkError
from giwrvu.ml import adapters, pause, sweep
from giwrvu.ml.inference import offline
from giwrvu.ml.language import Prompts, parse_answer
from giwrvu.ml.snapshots import local
from giwrvu.ml.stage_a import MODES, SEED, _predict, apply_limits, available_mib, save
from giwrvu.reports.benchmark import MODES as HEADINGS
from giwrvu.reports.benchmark_v2 import (
    PILOT_READER,
    Validation,
    base_suppression,
    eligible,
)


class Pilot(sweep.Run):
    @property
    def key(self):
        return PILOT_READER

    def adapter(self, root):
        return local(root, f"private/models/m6b4/{self.key}")


RUN = Pilot("qwen35_08b", 5000, rate=0.0002, control="long")
OUT = "bench/out/v2/m6b4"


def frozen_rows(path, meta, split, size):
    if split not in {"train", "val"} or meta["sealed"] or meta["rows"] != size:
        raise BenchmarkError("Expected the frozen v2 training or validation split.")
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != meta["sha256"]:
        raise BenchmarkError(f"Input hash mismatch for {path.name}.")
    rows = [json.loads(line) for line in data.splitlines()]
    if (
        len(rows) != size
        or len({r["id"] for r in rows}) != size
        or any(
            r["bench_version"] != 2 or not r["id"].startswith(split + "-") for r in rows
        )
    ):
        raise BenchmarkError("Check v2 row count, split and unique IDs.")
    return rows


def inputs(root, catalog):
    manifest = json.loads(local(root, "bench/out/v2/manifest.json").read_bytes())
    if manifest["bench_version"] != 2 or manifest["seed"] != SEED:
        raise BenchmarkError("Use the frozen seed-7 benchmark v2 manifest.")
    for name in ("catalog/actions.csv", "catalog/aliases.csv", "bench/action_sets.csv"):
        if (
            hashlib.sha256(local(root, name).read_bytes()).hexdigest()
            != manifest["inputs"][name]
        ):
            raise BenchmarkError(f"Catalog or prompt source changed at {name}.")
    prompts = Prompts(catalog, root / "bench/action_sets.csv")
    config = {
        "train_sha256": manifest["files"]["train-5000.jsonl"]["sha256"],
        "prompt_sha256": sweep.digest(
            [prompts.render("", c, long=True) for c in prompts.lists]
        ),
        "seed": SEED,
        "micro": 2,
        "accumulation_steps": 4,
    }
    return manifest["files"], prompts, config


def train(root, catalog):
    offline(root)
    files, prompts, config = inputs(root, catalog)
    path = local(root, f"{OUT}/train.json")
    state = sweep.resume(path, RUN, sweep.run_signature(config, RUN))
    if state.get("trained"):
        print(f"{RUN.key} already trained.")
        return
    rows = frozen_rows(
        local(root, "bench/out/v2/train-5000.jsonl"),
        files["train-5000.jsonl"],
        "train",
        RUN.size,
    )
    if any(
        a not in prompts.ids for r in rows for ids in r["labels"].values() for a in ids
    ):
        raise BenchmarkError("The current catalog does not cover all training labels.")
    state.update(config)
    import torch

    checkpoint = sweep.timed(state, lambda: save(path, state))
    torch.manual_seed(SEED)
    model, tokenizer = sweep.load_base(root, RUN, state, "training")
    try:
        with pause.interruptible():
            adapters.train(
                model,
                tokenizer,
                RUN,
                rows,
                prompts,
                RUN.adapter(root),
                state,
                checkpoint,
            )
    except pause.Paused as stop:
        print(stop, flush=True)


def _trained(root, config):
    path = local(root, f"{OUT}/train.json")
    state = sweep.resume(path, RUN, sweep.run_signature(config, RUN))
    if not state.get("trained") or state.get("trained_notes") != RUN.size:
        raise BenchmarkError("Finish the v2 5k pilot before scoring.")
    return hashlib.sha256(
        (RUN.adapter(root) / "adapter_model.safetensors").read_bytes()
    ).hexdigest()


def _generate(root, prompts, rows_by_mode, state, write, *, run):
    offline(root)
    checkpoint = sweep.timed(state, write)
    apply_limits(state, run.name, available_mib())
    model, tokenizer = sweep.inference(root, run, state)
    for mode, rows in rows_by_mode.items():
        _predict(model, tokenizer, rows, prompts, mode, state, checkpoint, long=True)


def _done(raw, ids):
    answer, _ = parse_answer(raw, ids)
    if answer.abstained:
        return None
    return answer.actions - answer.history - answer.planned - answer.not_done


def report(root, catalog, rows, answers):
    norm = base_suppression(root, catalog)
    result = Validation(PILOT_READER)
    ids = frozenset(catalog.actions)
    for mode, heading in zip(MODES, HEADINGS, strict=True):
        given = mode == "with_type"
        for row in rows:
            if eligible(row, given):
                actions = _done(answers[mode][row["id"]], ids)
                result.add(
                    heading, row, norm(actions, row["context"] if given else None)
                )
    return result


def validate(root, catalog, data):
    if data != local(root, "bench/out/v2/val-500.jsonl"):
        raise BenchmarkError("The pilot accepts only bench/out/v2/val-500.jsonl.")
    files, prompts, config = inputs(root, catalog)
    meta = files[data.name]
    rows = frozen_rows(data, meta, "val", 500)
    signature = sweep.run_signature(
        [config, _trained(root, config), meta["sha256"]], RUN
    )
    path = local(root, f"{OUT}/validation.json")
    state = sweep.resume(path, RUN, signature)
    if not state.get("complete"):
        by_mode = {
            mode: [row for row in rows if eligible(row, mode == "with_type")]
            for mode in MODES
        }
        _generate(root, prompts, by_mode, state, lambda: save(path, state), run=RUN)
        state["complete"] = True
        save(path, state)
    return report(root, catalog, rows, state["answers"])


def reviewed(root, catalog, rows):
    """Only the local reviewed worksheet. No disk cache or output of model replies."""
    from contextlib import redirect_stdout
    from io import StringIO

    _, prompts, config = inputs(root, catalog)
    _trained(root, config)
    state = sweep.initial(RUN, None)
    with redirect_stdout(StringIO()):
        _generate(root, prompts, {"with_type": rows}, state, lambda: None, run=RUN)
    return {
        i: _done(raw, prompts.ids) for i, raw in state["answers"]["with_type"].items()
    }
