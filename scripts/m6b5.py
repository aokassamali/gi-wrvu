"""Validate one Runpod receipt, run offline typed inference, and compare saved readings."""

import argparse
import json
import re
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO

from giwrvu.catalog import load_catalog
from giwrvu.ml import pilot_v2, sweep
from giwrvu.ml.snapshots import local
from giwrvu.reports import benchmark_v2, comparison_v21, real_notes, review_sheet
from giwrvu.reports.benchmark import _table
from giwrvu.reports.v2_metrics import rate
from scripts.runpod import bundle, common, transfer


def downloaded(root, digest):
    if not re.fullmatch("[a-f0-9]{64}", digest):
        raise ValueError("Invalid manifest ID.")
    results = local(root, f"bench/out/m6b2/runpod/v21/results/{digest}")
    receipts = list(results.glob("*/verified.json"))
    if len(receipts) != 1:
        raise ValueError("Need one complete verified download.")
    out = receipts[0].parent
    info = json.loads(common.safe(out, "verified.json").read_bytes())
    if (
        common.sha(json.dumps(info, sort_keys=True).encode()) != out.name
        or info["status"] != "complete"
        or info["jobs"] != {common.V21.key: "finished"}
    ):
        raise ValueError("Unexpected run receipt.")
    names = transfer.result_files(info, digest, [common.V21])
    models = local(root, f"private/models/m6b2/runpod/{digest}/{out.name}")
    for name in names:
        folder = (
            models
            if name.endswith(("adapter_config.json", "adapter_model.safetensors"))
            else out
        )
        if common.sha(common.safe(folder, name).read_bytes()) != info["files"][name]:
            raise ValueError("Changed local artifact.")
    return models / common.V21.key, out / common.V21.key / "record.json"


def verified(root, digest):
    model, path = downloaded(root, digest)
    src = bundle.OUT / "v21" / digest
    manifest = common.verify(src, digest)
    prompts, bases, rows = common.inputs(src)
    record = json.loads(path.read_bytes())
    job = common.V21
    counts = common.counts(job, record, digest)
    if (
        manifest["cycle"] != "v21"
        or record["hashes"] != manifest["files"]
        or record["validation_sample"] != common.V21_VAL
        or job.key != comparison_v21.READER
    ):
        raise ValueError("Inputs do not match the v2.1 run.")
    transfer.check_adapter(model)
    score = common.scorer(job, prompts, bases)
    for mode, rs in common.by_mode(job, rows).items():
        if record["metrics"][mode] != score(mode, rs, record["answers"][mode]):
            raise ValueError("Pod validation differs from saved answers.")
    print(
        "Verified adapter",
        common.sha((model / "adapter_model.safetensors").read_bytes()),
    )
    print(
        "Validation",
        *counts,
        "Training seconds",
        record["train_seconds"],
        "Peak MiB",
        record["peak_mib"],
    )
    return model, record


def infer(root, catalog, model, record):
    """No model download or training entry point. Raw answers stay in memory."""

    class Download(common.V21Run):
        def adapter(self, root):
            return model

    run = Download(**record["run"])
    _, prompts, _ = pilot_v2.inputs(root, catalog)
    norm = benchmark_v2.base_suppression(root, catalog)

    def predict(rows):
        state = sweep.initial(run, None)
        with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            pilot_v2._generate(
                root, prompts, {"with_type": rows}, state, lambda: None, run=run
            )
        answers = state["answers"]["with_type"]
        return {
            r["id"]: comparison_v21.decode(
                answers[r["id"]], prompts.ids, norm, r["context"]
            )
            for r in rows
        }

    comparison_v21.export(root, catalog, predict)


def report_rows(validations, reviews, logs):
    for mode in validations[0].modes:
        scores = [result.modes[mode] for result in validations]
        for key in (
            "Overall",
            "alias_overlap none",
            "alias_overlap some",
            "alias_overlap all",
        ):
            yield [
                f"{mode} · {key}",
                *(rate(group[key].exact, group[key].total) for group in scores),
            ]
        for key in ("history", "not_done", "planned", "diagnosis read as a procedure"):
            yield [
                f"{mode} · error · {key}",
                *(
                    rate(g.errors[key], g.opportunities[key])
                    for g in (v["Overall"] for v in scores)
                ),
            ]
    order = ["Overall", "Confirmed", "Overrides"]
    for key in [*order, *sorted(reviews[0][0].keys() - set(order))]:
        yield [
            "Reviewed · " + key,
            *(rate(scores[key][True], scores[key].total()) for scores, _, _ in reviews),
        ]
    pair_scores = []
    for _, _, p in reviews[1:]:
        same = sum(n for (agree, _, _), n in p.items() if agree)
        diff = p.total() - same
        pair_scores.append(
            [
                rate(same, p.total()),
                rate(p[True, True, True], same),
                *(
                    rate(p[False, matcher, model], diff)
                    for matcher, model in (
                        (True, False),
                        (False, True),
                        (True, True),
                        (False, False),
                    )
                ),
            ]
        )
    for label, *scores in zip(
        (
            "Agreement",
            "Right when agreeing",
            "Disagree · matcher only",
            "Disagree · model only",
            "Disagree · both right",
            "Disagree · neither right",
        ),
        *pair_scores,
        strict=True,
    ):
        yield ["Reviewed · " + label, "—", *scores]
    for name, (total, a, b) in logs.agreements.items():
        yield ["Full log · " + name, "—", rate(a, total), rate(b, total)]
    for name, (total, *hits) in logs.dev.items():
        yield ["Assistant labels · " + name, *(rate(k, total) for k in hits)]


def pod_validation(record):
    """Use the verified Pod counts directly, including the distractor denominators."""
    result = benchmark_v2.Validation(comparison_v21.READER)
    for mode, heading in zip(("with_type", "without_type"), result.modes, strict=True):
        for name, group in record["metrics"][mode]["groups"].items():
            result.modes[heading][name] = benchmark_v2.Counts(**group)
    return result


def report(root, catalog, record):
    data = local(root, "bench/out/v2/val-500.jsonl")
    files, _, _ = pilot_v2.inputs(root, catalog)
    rows = pilot_v2.frozen_rows(data, files[data.name], "val", 500)
    old = json.loads(local(root, "bench/out/v2/m6b4/validation.json").read_bytes())
    validations = [
        benchmark_v2.validate(data, catalog),
        pilot_v2.report(root, catalog, rows, old["answers"]),
        pod_validation(record),
    ]
    readers = ("matcher", benchmark_v2.PILOT_READER, comparison_v21.READER)
    reviews = [
        real_notes._score(root, catalog, reader, None, False, reader != "matcher")
        for reader in readers
    ]
    logs = comparison_v21.logs(root)
    lines = [
        "# M6b-5 reader comparison",
        "",
        "All three columns use displayed Done. The frozen v2 validation set excludes the two bare styles without type. Error rows count individual distractors, or exam-only notes for diagnoses. Lower error rates are better.",
        "",
        "The worksheet uses the current overrides. Agreement compares each model to the updated matcher. Disagreement rows use only disagreements as the denominator. Either accepted alternative can be right.",
        "",
        "Full log rows measure agreement only. Reviewed includes all rows on the sheet, even those without a score. Assistant labels cover a selected subset of earlier unreviewed disagreements. The split uses the original right_reader. These labels have no physician review.",
        "",
        f"Updated matcher readings changed on {logs.changes} log rows, including {logs.reviewed_changes} on the worksheet.",
        "",
        *_table(
            ["Measure", "Matcher after Part A", "v2 · 5k", "v2.1 · 20k"],
            report_rows(validations, reviews, logs),
        ),
        "The two fits differ in both training size and wording mix. The pilot already used aliases. This comparison cannot isolate the effect of sampling.",
    ]
    path = local(root, "private/review/m6b5/report.md")
    with review_sheet._write(path, "utf-8") as file:
        file.write("\n".join(lines) + "\n")
    print("\n".join(lines))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("verify", "export", "report"))
    parser.add_argument("--bundle", required=True)
    args = parser.parse_args()
    root = bundle.ROOT
    model, record = verified(root, args.bundle)
    if args.action == "verify":
        return
    catalog = load_catalog(root / "catalog")
    try:
        if args.action == "export":
            infer(root, catalog, model, record)
            print("Saved private predictions.")
        else:
            report(root, catalog, record)
    except Exception as exc:  # noqa: BLE001 - redact all private inputs and model replies
        raise SystemExit(f"Local comparison failed ({type(exc).__name__}).") from None


if __name__ == "__main__":
    main()
