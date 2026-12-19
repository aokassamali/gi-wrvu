"""One local development pass of the shipped GGUF. Persist only aggregate counts."""

import argparse
import json
import os
from contextlib import closing

from giwrvu.catalog import load_catalog
from giwrvu.extract.local_reader import LocalReader, Protocol, model_file
from giwrvu.extract.matcher import Matcher
from giwrvu.ml.snapshots import local
from giwrvu.settings import PROJECT_ROOT as ROOT
from scripts.m6b7 import fresh, report

MODEL_SHA = "d8a2adeacbdca578cc319114db23a0256caad0f1c7ddd44e6607760da0b5a8ca"


def score_once(path, rows, sheets, targets, catalog, protocol, reader):
    matcher = Matcher(catalog)
    requests = fresh.expand(rows, sheets)
    normalize = protocol.normalize
    first, second = {}, {}
    with path.open("x", encoding="utf-8") as file:
        for i, row in enumerate(requests, 1):
            key = row["id"]
            combined = key in fresh.COMBINED
            text, context = row["text"], row["context"]
            match = matcher.match(text, context)
            first[key] = {"done": sorted(fresh.view(match, catalog, combined).actions)}
            # For the combined entry, suppress base exams once, after taking the union.
            try:
                if combined:
                    protocol.normalize = fresh.unfiltered
                prediction = reader.read(text, context)
            finally:
                protocol.normalize = normalize
            second[key] = {
                "done": sorted(prediction.actions)
                if prediction is not None and not prediction.abstained
                else None
            }
            if i % 5 == 0 or i == len(requests):
                print(f"- Local readings {i}/{len(requests)}", flush=True)

        def done(answers):
            merged = fresh.collapse(answers, normalize)
            return [merged[row["id"]]["done"] for row in rows]

        predictions = {"matcher": done(first), "gguf": done(second)}
        hits, pairs = report.compare(predictions, targets)
        json.dump(
            {
                "model": reader.version,
                "notes": len(rows),
                "alternatives": sum(len(t) > 1 for t in targets),
                "unavailable": predictions["gguf"].count(None),
                "hits": hits,
                "agreement": pairs["gguf"],
            },
            file,
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--run",
        action="store_true",
        help="Start the single local pass. Otherwise show stored counts.",
    )
    args = parser.parse_args()
    os.umask(0o077)
    path = local(ROOT, "private/review/m6c1/totals.json")
    if args.run:
        if path.exists():
            raise SystemExit(
                "Development pass already started. Omit --run to view the stored counts."
            )
        rows, sheets = fresh.inputs(local(fresh.REVIEW, fresh.BOOK))
        _, checked, targets = report.load_private()
        if sheets != checked or len(fresh.expand(rows, sheets)) != 38:
            raise ValueError("Check development inputs.")
        catalog = load_catalog()
        protocol = Protocol(catalog, ROOT)
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        model = model_file(local(ROOT, "private/models/m6c"))
        with closing(LocalReader(model, protocol)) as reader:
            if reader.version != MODEL_SHA:
                raise ValueError("Different model file.")
            score_once(
                path,
                rows,
                sheets,
                [gold for gold, _ in targets],
                catalog,
                protocol,
                reader,
            )
    totals = json.loads(path.read_bytes())
    print(
        "Development notes",
        totals["notes"],
        "with alternatives",
        totals["alternatives"],
    )
    print("Exact matches", totals["hits"], "unavailable", totals["unavailable"])
    print(
        "Agree, correct agreements, then matcher only, GGUF only, both, neither on disagreements",
        totals["agreement"],
    )


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:  # noqa: BLE001 - never expose workbook contents or raw responses
        raise SystemExit(f"Local comparison stopped ({type(exc).__name__}).") from None
