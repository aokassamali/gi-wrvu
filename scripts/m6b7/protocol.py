"""One-pass evaluation of the frozen readers. No training or prompt selection."""

import fcntl
import json
import os
from fractions import Fraction
from time import perf_counter

from giwrvu.ml import stage_a
from giwrvu.reports import v2_metrics as metrics

SMALL = "qwen35_08b"
LARGE = "qwen35_4b"
READERS = ("matcher", SMALL, LARGE)
GATES = ("history", "not_done", "planned")
DIAGNOSIS = "diagnosis read as a procedure"
TEST = "bench/out/v2/test.jsonl"
TEST_SHA = "c31f9e4d0e2ca1c687bd7cefabac59953259d53979cb786a3d3ee672e14df919"
PROMPT_SHA = "59055bb41823c1c0efe0a75c31f6cab1ca6976053182f947b21fc16c05a3154a"


def modes(test, golden):
    return {
        mode: [r for r in test if metrics.eligible(r, mode == "with_type")] + golden
        for mode in stage_a.MODES
    }


def exact_ids(rows, answers):
    if len(rows) != len(answers) or {r["id"] for r in rows} != answers.keys():
        raise ValueError("Missing or unexpected answer IDs.")


def model_scores(mode, rows, answers, prompts, n_golden=10):
    """Score on the Pod. Golden items never enter test denominators."""
    exact_ids(rows, answers)
    result = metrics.summary(mode, rows[:-n_golden], answers, prompts)
    gold = metrics.summary(mode, rows[-n_golden:], answers, prompts)
    result.update(golden=gold["exact"], golden_invalid=gold["invalid"])
    return result


def cpu_answers(path, signature, jobs, read):
    """Commit each CPU answer before calling the next reader. No free text."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    answers = {m: {} for m in jobs}
    seconds = 0.0
    with path.open("a+", encoding="utf-8") as f:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        f.seek(0)
        for line in f:
            row = json.loads(line)
            if row["signature"] != signature:
                raise ValueError("Changed input to sealed scoring.")
            if row.get("finished"):
                raise FileExistsError("Completed scoring cannot be repeated.")
            mode, key = row["mode"], row["id"]
            if key in answers[mode]:
                raise ValueError("Repeated answer ID.")
            answers[mode][key] = row["prediction"]
            seconds = row["seconds"]

        def save(**record):
            f.write(json.dumps(dict(signature=signature, **record)) + "\n")
            f.flush()
            os.fsync(f.fileno())

        for mode, rows in jobs.items():
            saved = answers[mode]
            for r in rows:
                key = r["id"]
                if key in saved:
                    continue
                start = perf_counter()
                saved[key] = read(r, mode == "with_type")
                seconds += perf_counter() - start
                save(mode=mode, id=key, prediction=saved[key], seconds=seconds)
                if len(saved) % 100 == 0 or len(saved) == len(rows):
                    progress(mode, len(saved), len(rows))
            exact_ids(rows, saved)
        save(finished=True)
    return answers, seconds


def progress(phase, n, total):
    width = n * 24 // total
    print(
        f"{phase}  {'█' * width}{'░' * (24 - width)} {n:,}/{total:,}  {n / total:.1%}",
        flush=True,
    )


def decision(scores):
    """Use equal cohorts and exact fractions. Sizes are distinct in this freeze."""
    typed = {r: scores[r]["with_type"] for r in READERS}
    base = typed["matcher"]
    overall = base["groups"]["Overall"]
    ranks, failures = {}, {}
    for reader, result in typed.items():
        group = result["groups"]["alias_overlap none"]
        total = group["total"]
        all_rows = result["groups"]["Overall"]
        if not total or total != base["groups"]["alias_overlap none"]["total"]:
            raise ValueError("Different no-overlap denominators.")
        ranks[reader] = Fraction(group["exact"], total)
        failures[reader] = ["golden"] if result["golden"] < base["golden"] else []
        for field in GATES:
            if all_rows["opportunities"][field] != overall["opportunities"][field]:
                raise ValueError("Different distractor denominators.")
            if all_rows["errors"].get(field, 0) > overall["errors"].get(field, 0):
                failures[reader].append(field)
    best = max(v for r, v in ranks.items() if not failures[r])
    winner = next(
        r for r in READERS if not failures[r] and best - ranks[r] <= Fraction(4, 100)
    )
    return winner, sorted(READERS, key=ranks.get, reverse=True), failures
