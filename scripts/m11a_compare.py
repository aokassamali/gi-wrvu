"""Compare local exports against two development keys. Only report aggregates."""

import argparse
import json
import os
from contextlib import closing
from time import perf_counter

from giwrvu.catalog import CONTEXTS, load_catalog
from giwrvu.extract.display import groups
from giwrvu.extract.local_reader import LocalReader, Protocol
from giwrvu.extract.matcher import Matcher
from giwrvu.reports import comparison_v21 as saved
from giwrvu.reports import real_notes as review
from giwrvu.settings import DEFAULT_SHEET_CONTEXTS
from giwrvu.settings import PROJECT_ROOT as ROOT
from scripts.m6b7 import fresh, protocol, report
from scripts.m6c1 import MODEL_SHA
from scripts.m6c_export import destination

SPEED = [
    ("colon", "colonoscopy | snare"),
    ("egd", "egd | biopsy"),
    ("eus", "eus | fna"),
    ("ercp", "ercp | sweep"),
    ("sig", "flex sig | snare"),
]


class Unconstrained(Protocol):
    def request(self, text, context):
        payload = super().request(text, context)
        del payload["grammar"]
        return payload

    def decode(self, raw, context, text=""):
        if not isinstance(raw, str):
            return None
        answer = saved.decode(raw, self.prompts.ids, self.normalize, context)
        return None if answer.abstained else answer


def choose(scores):
    best = max(scores, key=scores.get)
    return best if scores[best] >= scores["q4"] + 5 else "q4"


def inputs():
    folder, path = review._reviewed(ROOT, None)
    excluded = {
        review._number(r["row_id"])
        for r in review._rows(folder / "review_gold_overrides.csv")
        if r["use_for_scoring"].strip().lower() == "no"
    }
    reviewed = [
        {
            "id": review._number(r["Row ID"]),
            "text": r["Her text"],
            "context": DEFAULT_SHEET_CONTEXTS[r["Procedure type"].strip()],
        }
        for r in review._rows(path)
        if review._number(r["Row ID"]) not in excluded
    ]
    rows, sheets = fresh.inputs(fresh.REVIEW / fresh.BOOK)
    models, checked, targets = report.load_private()
    if checked != sheets or len(reviewed) != 155:
        raise ValueError("Check input files")
    return (
        reviewed,
        rows,
        fresh.expand(rows, sheets),
        models[protocol.LARGE],
        [g for g, _ in targets],
    )


def audit(catalog, p, rows):
    matcher = Matcher(catalog)
    missing = {k: set() for k in CONTEXTS}
    for row in rows:
        text, ctx = row["text"], row["context"]
        result = {
            a for _, ids in groups(matcher.match(text, ctx), catalog) for a in ids
        }
        old = {line.partition(":")[0] for line in p.prompts.lists[ctx].splitlines()}
        missing[ctx].update(result - old)
        if not result <= p.vocabulary_for(text, ctx):
            raise ValueError("An action was excluded.")
    return {k: sorted(v) for k, v in missing.items() if v}


def score(catalog, reviewed, rows, targets, answers, predictions, reference, original):
    counts, _, _ = review._score(
        ROOT, catalog, "export", None, False, False, predictions=answers
    )
    hits = counts["Overall"]
    fresh_hits = sum(
        fresh.correct(predictions[row["id"]]["done"], g)
        for row, g in zip(rows, targets, strict=True)
    )
    equal = sum(
        answers[r["id"]] is not None and answers[r["id"]] == reference[r["id"]]
        for r in reviewed
    )
    same = sum(
        r["done"] is not None and r["done"] == original[k]["done"]
        for k, r in predictions.items()
    )
    if hits.total() != 155 or len(rows) != 37:
        raise ValueError("Incomplete data.")
    return {
        "reviewed": hits[True],
        "development": fresh_hits,
        "total": hits[True] + fresh_hits,
        "same_reviewed": equal,
        "same_development": same,
    }


def evaluate(label, catalog, p, path):
    reviewed, rows, expanded, original, targets = inputs()
    ref = saved.saved_review(ROOT, saved.READER_4B, catalog)
    if label == "q4":
        print(
            "Newly permitted IDs by starting context on the two worksheets",
            audit(catalog, p, reviewed + expanded),
        )
        base = score(catalog, reviewed, rows, targets, ref, original, ref, original)
        print("Reference", base)
        if (base["reviewed"], base["development"]) != (121, 29):
            raise ValueError("Unexpected reference.")
    answers = {}
    raw = {}
    norm = p.normalize
    with closing(LocalReader(path, p, timeout=70)) as reader:
        if label != "q8" and reader.version != MODEL_SHA:
            raise ValueError("Unexpected export.")
        for i, row in enumerate(reviewed + expanded, 1):
            key = row["id"]
            is_new = i > len(reviewed)
            p.normalize = fresh.unfiltered if is_new and key in fresh.COMBINED else norm
            answer = reader.read(row["text"], row["context"])
            value = sorted(answer.actions) if answer is not None else None
            if is_new:
                raw[key] = {"done": value}
            else:
                answers[key] = None if value is None else frozenset(value)
            if i % 20 == 0 or i == len(reviewed) + len(expanded):
                print(
                    f"- {label} {i}/{len(reviewed) + len(expanded)} calls", flush=True
                )
    predictions = fresh.collapse(raw, norm)
    return score(catalog, reviewed, rows, targets, answers, predictions, ref, original)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("variant", choices=["q4", "free", "q8"])
    parser.add_argument("--cpu-speed", action="store_true")
    args = parser.parse_args()
    os.umask(0o077)
    catalog = load_catalog()
    label = args.variant
    p = (Unconstrained if label == "free" else Protocol)(catalog, ROOT)
    path = destination("Q8_0" if label == "q8" else "Q4_K_M")
    folder = ROOT / "bench/out/m11a"
    folder.mkdir(exist_ok=True, parents=True)
    result = folder / (label + ("-cpu" if args.cpu_speed else "") + ".json")
    if result.exists():
        print(label, json.loads(result.read_bytes()))
        return
    if args.cpu_speed:
        with closing(LocalReader(path, p, timeout=120, cpu=True)) as reader:
            reader.read("egd", "egd")
            start = perf_counter()
            for ctx, text in SPEED:
                if not reader.read(text, ctx):
                    raise ValueError("Invalid speed check.")
            stats = {
                "cpu_seconds": (perf_counter() - start) / len(SPEED),
                "bytes": path.stat().st_size,
            }
    else:
        stats = evaluate(label, catalog, p, path)
    result.write_text(json.dumps(stats))
    print(label, stats)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:  # noqa: BLE001 - no raw text in diagnostics
        raise SystemExit(f"Comparison stopped ({type(exc).__name__}).") from None
