"""Only this last stage can open test notes. Never feed its scores back to training."""

import json
from dataclasses import asdict
from functools import partial
from hashlib import file_digest
from pathlib import Path
from random import Random
from tempfile import NamedTemporaryFile
from time import perf_counter

from giwrvu.catalog import SPECIAL
from giwrvu.extract.benchmark import BenchmarkError
from giwrvu.extract.reader import MatcherReader, Reading
from giwrvu.ml import pause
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
        evaluate(root, run, state, jobs, prompts, bases, checkpoint, phase="test")
    return state


def baseline_answers(path, name, signature, rows, predict):
    """Cache both modes of each CPU reader, including flags used for agreement."""
    state = {
        "signature": signature,
        "reader": name,
        "seconds": 0,
        "answers": {m: {} for m in MODES},
    }
    if path.exists():
        state = json.loads(path.read_text())
        if signature != state["signature"]:
            raise BenchmarkError(f"Check saved test inputs for {name}.")
    write = partial(save, path, state)
    for mode in MODES:
        answers = state["answers"][mode]
        todo = [r for r in rows if r["id"] not in answers]
        for start in range(0, len(todo), 512):
            batch = todo[start : start + 512]
            pairs = [
                (r["text"], r["context"] if mode == "with_type" else None)
                for r in batch
            ]
            before = perf_counter()
            values = list(predict(pairs))
            state["seconds"] += perf_counter() - before
            for row, value in zip(batch, values, strict=True):
                answers[row["id"]] = {
                    k: sorted(v) if isinstance(v, frozenset) else v
                    for k, v in asdict(value).items()
                }
            pause.boundary(state, "test", len(answers), write, mode=mode)

    def decode(values):
        return Reading(
            **{k: frozenset(v) if isinstance(v, list) else v for k, v in values.items()}
        )

    return {
        m: {k: decode(v) for k, v in answers.items()}
        for m, answers in state["answers"].items()
    }, state["seconds"]


def baselines(root, catalog, report, rows):
    from giwrvu.ml.tfidf import TfidfReader

    matcher = MatcherReader(catalog)
    path = local(root, "private/models/m6b1/tfidf-50000.npz")
    tfidf = TfidfReader.load(path)
    with path.open("rb") as file:
        weights = file_digest(file, "sha256").hexdigest()
    catalog_files = {p.name: p.read_text() for p in (root / "catalog").glob("*.csv")}
    for name, source, predict in (
        (
            "matcher",
            catalog_files,
            lambda pairs: (matcher.read(*pair) for pair in pairs),
        ),
        ("tfidf 50000", weights, tfidf.predict),
    ):
        answers, seconds = baseline_answers(
            output(root, "test", name.replace(" ", "-")),
            name,
            digest([source, rows]),
            rows,
            predict,
        )
        report.baseline(name, answers, seconds)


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
