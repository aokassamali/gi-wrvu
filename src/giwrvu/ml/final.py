"""Only this last stage can open test notes. Never feed its scores back to training."""

import json
from functools import partial
from pathlib import Path
from random import Random
from tempfile import NamedTemporaryFile
from time import perf_counter

from giwrvu.catalog import SPECIAL
from giwrvu.extract.benchmark import BenchmarkError
from giwrvu.extract.reader import MatcherReader
from giwrvu.ml.language import CANDIDATES
from giwrvu.ml.snapshots import local
from giwrvu.ml.stage_a import MODES, SEED, save, signature_for, validation
from giwrvu.ml.sweep import (
    Run,
    digest,
    environment,
    evaluate,
    frozen,
    output,
    plan,
    requests,
    resume,
    timed,
)
from giwrvu.reports.sweep import Comparison


def locked(root, prompts, bases):
    """Collect all timings, including the losing C rates. Only score the winners."""
    frozen(root, "D")
    valid = validation(root)
    sample = digest([valid[:500], bases])
    selected = {s: frozen(root, s, sample) for s in "BCD"}
    runs = {
        "A": [Run(name, 0) for name in CANDIDATES],
        "B": plan("B"),
        "C": plan("C", selected["B"]),
        "D": plan("D", selected["C"]),
    }
    timings = []
    readers = []
    for stage, trials in runs.items():
        if stage != "A":
            manifest = json.loads(output(root, stage, "selection").read_text())
            if len(selected[stage]) != len({r.name for r in trials}) or not set(
                selected[stage]
            ) <= set(trials):
                raise BenchmarkError(f"Check the Stage {stage} selection.")
        for run in trials:
            if stage == "A":
                source = output(root, "stage-a", run.name)
                state = json.loads(source.read_text())
                signature = signature_for(
                    CANDIDATES[run.name], state["versions"], valid, prompts
                )
            else:
                state = json.loads(output(root, stage, run.key).read_text())
                signature = manifest["signatures"][run.key]
            if not state.get("complete") or state["signature"] != signature:
                raise BenchmarkError(f"Finish {run.key} before final scoring.")
            timings.append((stage, run, state))
            if stage != "C" or run in selected["C"]:
                readers.append((stage, run, state))
    return readers, timings


def test_rows(root):
    with local(root, "bench/out/test.jsonl").open(encoding="utf-8") as f:
        full = [json.loads(line) for line in f]
    ids = {r["id"] for r in full}
    if (
        len(full) != 5000
        or len(ids) != 5000
        or not all(key.startswith("test-") for key in ids)
    ):
        raise BenchmarkError(
            "Final scoring requires the original 5,000 distinct test notes."
        )
    gold = json.loads((root / "tests/golden/golden_cases.json").read_text())["cases"]
    if len(gold) != 10 or len(ids.union(r["id"] for r in gold)) != 5010:
        raise BenchmarkError("Check the ten golden notes.")
    for r in gold:
        r["gold_actions"] = sorted({a["action_id"] for a in r["actions"]} - SPECIAL)
    return full, Random(SEED).sample(full, 1000), gold


def predictions(root, stage, run, source, full, sample, gold, prompts, bases):
    jobs = {m: rows + gold for m, rows in requests(stage, full, sample).items()}
    signature = digest([source["signature"], source["quantized"], environment(), jobs])
    path = output(root, "test", run.key)
    state = resume(path, run, signature)
    if state.get("complete"):
        print(f"{run.key} · test already complete", flush=True)
    else:
        state["quantized"] = source["quantized"]
        checkpoint = timed(state, partial(save, path, state))
        evaluate(root, run, state, jobs, prompts, bases, checkpoint)
    return state


def baselines(root, catalog, report, rows):
    from giwrvu.ml.tfidf import TfidfReader

    matcher = MatcherReader(catalog)
    tfidf = TfidfReader.load(local(root, "private/models/m6b1/tfidf-50000.npz"))
    for name, reader in (("matcher", matcher), ("tfidf 50000", tfidf)):
        answers = {}
        start = perf_counter()
        for mode in MODES:
            pairs = [
                (r["text"], r["context"] if mode == "with_type" else None) for r in rows
            ]
            values = (
                reader.predict(pairs)
                if reader is tfidf
                else (reader.read(*p) for p in pairs)
            )
            answers[mode] = {r["id"]: v for r, v in zip(rows, values, strict=True)}
        report.baseline(name, answers, perf_counter() - start)


def final(root, catalog, prompts, bases):
    readers, timings = locked(root, prompts, bases)
    full, sample, gold = test_rows(root)
    report = Comparison(full, sample, gold, prompts.ids, bases)
    baselines(root, catalog, report, full + gold)
    for stage, run, source in readers:
        state = predictions(
            root, stage, run, source, full, sample, gold, prompts, bases
        )
        report.add(stage, run, state)
        if stage == "D":
            from giwrvu.ml.export import cpu_check

            export = cpu_check(root, run, state, sample[:100], prompts)
    path = local(root, "bench/out/report-m6b2.md")
    with NamedTemporaryFile(
        "w", encoding="utf-8", dir=path.parent, delete_on_close=False
    ) as f:
        f.write(report.markdown(timings, export))
        f.close()
        Path(f.name).replace(path)
    print("Final scores written to bench/out/report-m6b2.md")
