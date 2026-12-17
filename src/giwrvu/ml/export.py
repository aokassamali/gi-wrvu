"""Stage D only. Merge on the original text weights for portable CPU loading."""

import gc
import json
from time import perf_counter

from giwrvu.extract.benchmark import BenchmarkError
from giwrvu.ml import pause
from giwrvu.ml.adapters import attach
from giwrvu.ml.inference import encode, generate, load
from giwrvu.ml.language import parse_answer
from giwrvu.ml.snapshots import local
from giwrvu.ml.stage_a import save
from giwrvu.ml.sweep import digest, output


def merge(adapter, path):
    model = adapter.merge_and_unload(safe_merge=True)
    model.save_pretrained(path, max_shard_size="2GB")


def cpu_model(root, run, signature):
    import torch
    from transformers import AutoModelForCausalLM, AutoTokenizer

    path = local(root, f"private/models/m6b2/cpu/{run.key}")
    marker = path / "complete.json"
    if not marker.exists():
        base, tokenizer = load(root, run.name, False, cpu=True)
        adapter = attach(base, run.adapter(root))
        merge(adapter, path)
        tokenizer.save_pretrained(path)
        del base, adapter, tokenizer
        gc.collect()
        save(marker, {"signature": signature})
    if json.loads(marker.read_text())["signature"] != signature:
        raise BenchmarkError("Archive the previous CPU export before changing runs.")
    tokenizer = AutoTokenizer.from_pretrained(
        path, local_files_only=True, padding_side="left"
    )
    model = AutoModelForCausalLM.from_pretrained(
        path, local_files_only=True, dtype=torch.float32, device_map={"": "cpu"}
    )
    if any(p.device.type != "cpu" for p in model.parameters()):
        raise BenchmarkError("CPU export loaded on the wrong device.")
    return model.eval(), tokenizer


def cpu_check(root, run, state, rows, prompts):
    path = output(root, "test", "cpu")
    reference = state["answers"]["with_type"]
    signature = digest([state["signature"], rows, [reference[r["id"]] for r in rows]])
    result = {
        "signature": signature,
        "seconds": 0,
        "answers": {},
        "count": 0,
        "raw": 0,
        "parsed": 0,
        "differences": [],
    }
    if path.exists():
        result = json.loads(path.read_text())
        if result["signature"] != signature:
            raise BenchmarkError("The saved CPU comparison used different inputs.")
        if result["count"] == len(rows):
            return result
    model, tokenizer = cpu_model(root, run, signature)
    for row in rows:
        i = row["id"]
        if i in result["answers"]:
            continue
        start = perf_counter()
        prompt = prompts.render(row["text"], row["context"], long=run.long)
        (answer,) = generate(model, tokenizer, encode(tokenizer, [prompt]))
        result["seconds"] += perf_counter() - start
        result["answers"][i] = answer
        result["count"] += 1
        if answer != reference[i]:
            changed = (
                parse_answer(answer, prompts.ids)[0]
                != parse_answer(reference[i], prompts.ids)[0]
            )
            result["raw"] += 1
            result["parsed"] += changed
            result["differences"].append(
                {"id": i, "reading_changed": changed, "gpu": reference[i]}
            )
        pause.boundary(
            result, "CPU scoring", result["count"], lambda: save(path, result)
        )
        if result["count"] % 10 == 0:
            print(f"CPU check {result['count']}/{len(rows)}", flush=True)
    return result
