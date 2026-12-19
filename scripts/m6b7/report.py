"""Summarize existing receipts. No reader calls, raw notes or raw model output."""

import csv
import json
import os
from collections import Counter

from giwrvu.catalog import load_catalog
from giwrvu.ml import stage_a
from giwrvu.reports.benchmark import _table
from giwrvu.reports.benchmark_v2 import base_suppression
from giwrvu.reports.review_sheet import _write
from giwrvu.reports.v2_metrics import rate
from scripts.m6b7 import fresh, frozen, workflow
from scripts.m6b7 import protocol as p
from scripts.runpod.common import safe

LABELS = {"matcher": "Matcher", p.SMALL: "Qwen3.5-0.8B", p.LARGE: "Qwen3.5-4B"}


def compare(predictions, gold):
    hits = {}
    pairs = {}
    match = predictions["matcher"]
    for reader, values in predictions.items():
        hits[reader] = sum(
            fresh.correct(v, g) for v, g in zip(values, gold, strict=True)
        )
        if reader == "matcher":
            continue
        c = Counter()
        for a, b, g in zip(match, values, gold, strict=True):
            same = a == b and b is not None
            c[same, fresh.correct(a, g), fresh.correct(b, g)] += 1
        pairs[reader] = [
            c[True, True, True] + c[True, False, False],
            c[True, True, True],
            c[False, True, False],
            c[False, False, True],
            c[False, True, True],
            c[False, False, False],
        ]
    return hits, pairs


def actions(values):
    if values is None:
        return "Invalid"
    return ", ".join(sorted(values)) or "∅"


def cell(pred, options):
    return (
        ("Right" if fresh.correct(pred, options) else "Wrong") + " · " + actions(pred)
    )


def assess(models, sheets, targets):
    keys = [str(i + 1) for i in range(len(sheets))]
    predicted = {r: [models[r][key]["done"] for key in keys] for r in p.READERS}
    gold, actual = zip(*targets, strict=True)
    hits, pairs = compare(predicted, gold)
    reduced = {
        r: [v for i, v in enumerate(vs, 1) if i != 3] for r, vs in predicted.items()
    }
    without, _ = compare(reduced, [g for i, g in enumerate(gold, 1) if i != 3])
    engine = models["matcher"]
    secondary = sum(
        fresh.correct(engine[k]["engine"], g) for k, g in zip(keys, actual, strict=True)
    )
    images = [int(k) for k in keys if engine[k]["image_added"]]
    table = _table(
        [
            "note_no",
            "Sheet",
            "Gold Done",
            *LABELS.values(),
            "Gold with unwritten steps",
            "Engine without image",
        ],
        [
            [
                key,
                s,
                " or ".join(map(actions, g)),
                *(cell(models[r][key]["done"], g) for r in p.READERS),
                " or ".join(map(actions, a)),
                cell(engine[key]["engine"], a),
            ]
            for key, s, g, a in zip(keys, sheets, gold, actual, strict=True)
        ],
    )
    return {
        "hits": hits,
        "pairs": pairs,
        "without": without,
        "secondary": secondary,
        "images": images,
        "table": "\n".join(table),
    }


def load_private():
    rows, sheets = fresh.inputs(safe(fresh.REVIEW, fresh.BOOK))
    catalog = load_catalog(frozen.ROOT / "catalog")
    norm = base_suppression(frozen.ROOT, catalog)
    allowed = catalog.actions.keys()
    signature = fresh.signature()
    models = {}
    for reader in p.READERS:
        data = json.loads(safe(fresh.DEST, reader + ".json").read_bytes())
        if (
            data["reader"] != reader
            or not data["finished"]
            or data["signature"] != signature
        ):
            raise ValueError("Wrong saved predictions.")
        p.exact_ids(rows, data["answers"])
        for record in data["answers"].values():
            for key in ("done", "history", "not_done", "planned", "engine"):
                if not set(record.get(key) or []) <= allowed:
                    raise ValueError("Unexpected action ID.")
        models[reader] = data["answers"]
    targets = []
    with safe(fresh.REVIEW, "fresh_gold.csv").open(
        encoding="utf-8-sig", newline=""
    ) as file:
        answers = list(csv.DictReader(file, strict=True))
    for row, gold, sheet in zip(rows, answers, sheets, strict=True):
        context = row["context"]
        if (
            row["id"] != gold["note_no"]
            or fresh.TYPES[gold["sheet"].casefold()] != context
            or (row["id"] == "3" and sheet.casefold() != "eus/ercp")
        ):
            raise ValueError("Gold and worksheet do not align.")
        targets.append(
            fresh.targets(
                gold["gold_done"],
                gold["also_done_not_written"],
                allowed,
                norm,
                None if row["id"] == "3" else context,
            )
        )
    return models, sheets, targets


def predictions(models, sheets):
    with _write(fresh.DEST / "predictions.csv", "utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(
            [
                "note_no",
                "sheet",
                "reader",
                "valid",
                "done",
                "history",
                "not_done",
                "planned",
                "engine_without_image",
                "image_default",
            ]
        )
        for i, sheet in enumerate(sheets, 1):
            for reader in p.READERS:
                v = models[reader][str(i)]
                w.writerow(
                    [
                        i,
                        sheet,
                        reader,
                        "yes" if v["done"] is not None else "no",
                        *(
                            ";".join(v.get(k) or [])
                            for k in (
                                "done",
                                "history",
                                "not_done",
                                "planned",
                                "engine",
                            )
                        ),
                        ("yes" if v["image_added"] else "no")
                        if reader == "matcher"
                        else "",
                    ]
                )


def aggregate(scores, real):
    winner, ranked, failed = p.decision(scores)
    lines = [
        "## Final decision",
        "",
        f"**{LABELS[winner]} wins under the frozen rule.** Fresh results are independent of the ranking.",
        "",
        *_table(
            [
                "Reader in typed no-overlap order",
                "No overlap",
                "Exclusions",
                "Fresh · all",
                "Fresh · excluding note 3",
            ],
            [
                [
                    LABELS[r],
                    rate(g["exact"], g["total"]),
                    ", ".join(failed[r]) or "Eligible",
                    rate(real["hits"][r], 37),
                    rate(real["without"][r], 36),
                ]
                for r in ranked
                for g in [scores[r]["with_type"]["groups"]["alias_overlap none"]]
            ],
        ),
        "## Sealed synthetic test",
        "",
        "Exact match uses displayed Done. Lower rates are better on the four error rows. History, not-done and planned errors count individual distractors. The diagnosis rate counts exam-only notes with an extra non-base action. The golden and invalid rows report their own denominators.",
        "",
    ]
    for mode in stage_a.MODES:
        values = [scores[r][mode] for r in p.READERS]
        rows = []
        for label in (
            "Overall",
            "alias_overlap none",
            "alias_overlap some",
            "alias_overlap all",
        ):
            rows.append(
                [
                    label,
                    *(
                        rate(v["groups"][label]["exact"], v["groups"][label]["total"])
                        for v in values
                    ),
                ]
            )
        for key in (*p.GATES, p.DIAGNOSIS):
            rows.append(
                [
                    "Error · " + key,
                    *(
                        rate(g["errors"][key], g["opportunities"][key])
                        for v in values
                        for g in [v["groups"]["Overall"]]
                    ),
                ]
            )
        rows.append(["Golden", *(rate(v["golden"], 10) for v in values)])
        rows.append(
            [
                "Invalid replies",
                "—",
                *(rate(v["invalid"], v["cases"]) for v in values[1:]),
            ]
        )
        group = values[0]["groups"]["Overall"]
        lines.extend(
            [
                "### " + mode.replace("_", " ").capitalize(),
                "",
                *_table(["Measure", *LABELS.values()], rows),
                f"Secondary matcher as coded · {rate(group['coded'], group['total'])} overall and {values[0]['golden_coded']}/10 golden.",
                "",
            ]
        )
    pairrows = []
    for name, (same, both, a, b, c, d) in real["pairs"].items():
        diff = 37 - same
        pairrows.append(
            [LABELS[name], rate(same, 37), rate(both, same), diff, a, b, c, d]
        )
    lines.extend(
        [
            "## Fresh agreement with the matcher",
            "",
            *_table(
                [
                    "Model",
                    "Agree",
                    "Right when agreeing",
                    "Disagree",
                    "Matcher only right",
                    "Model only right",
                    "Both right",
                    "Neither right",
                ],
                pairrows,
            ),
            "The last four counts divide the disagreements. Two different readings can both be accepted alternatives.",
            "",
            f"Secondary matcher plus full coding engine · {rate(real['secondary'], 37)} against the written and unwritten actions. All three ERCP defaults were enabled. The action list includes absorbed actions. Image interpretation is removed before comparison because the gold does not cover it. That default fired on {len(real['images'])} notes. Note numbers appear only in the private report.",
            "",
        ]
    )
    return "\n".join(lines)


def main():
    os.umask(0o077)
    frozen.verify()
    launch = json.loads(safe(frozen.OUT, "launched.json").read_bytes())
    digest = launch["manifest"]
    _, manifest = workflow.verify(digest)
    records = workflow.verified_records(digest, manifest)
    baseline = json.loads(safe(frozen.OUT, "matcher.json").read_bytes())
    if baseline["commit"] != frozen.REF or baseline["test"] != p.TEST_SHA:
        raise ValueError("Wrong matcher receipt.")
    scores = {
        "matcher": baseline["metrics"],
        **{name: r["metrics"] for name, r in records.items()},
    }
    models, sheets, targets = load_private()
    real = assess(models, sheets, targets)
    public = aggregate(scores, real)
    text = "\n".join(
        [
            "# M6b-7 · Final evaluation",
            "",
            public,
            "## Fresh notes",
            "",
            "Note 13 uses EUS. Note 3 keeps its text intact in two contexts, EUS and ERCP. Each reader combines its answers and suppresses plain exams on the union. A blank gold set means no performed action. ∅ is the empty set.",
            "",
            "Image interpretation was added by default on these note numbers (unscored) · "
            + (", ".join(map(str, real["images"])) or "none"),
            "",
            real["table"],
        ]
    )
    predictions(models, sheets)
    with _write(fresh.DEST / "report.md", "utf-8") as file:
        file.write(text)
    with _write(frozen.OUT / "aggregates.md", "utf-8") as file:
        file.write(public)
    print(text)


if __name__ == "__main__":
    main()
