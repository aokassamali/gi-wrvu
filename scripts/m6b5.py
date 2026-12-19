"""Validate one Runpod receipt, run offline typed inference, and compare saved readings."""

import argparse
import json
import re
import sys
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import asdict
from io import StringIO

from giwrvu.catalog import load_catalog
from giwrvu.ml import pilot_v2, sweep
from giwrvu.ml.snapshots import local
from giwrvu.reports import benchmark_v2, comparison_v21, real_notes, review_sheet
from giwrvu.reports.benchmark import _table
from giwrvu.reports.v2_metrics import rate
from scripts.runpod import bundle, common, transfer


def downloaded(root, digest, cycle="v21"):
    job = common.V21_RUNS[cycle]
    if not re.fullmatch("[a-f0-9]{64}", digest):
        raise ValueError("Invalid manifest ID.")
    results = local(root, f"bench/out/m6b2/runpod/{cycle}/results/{digest}")
    receipts = list(results.glob("*/verified.json"))
    if len(receipts) != 1:
        raise ValueError("Need one complete verified download.")
    out = receipts[0].parent
    info = json.loads(common.safe(out, "verified.json").read_bytes())
    if (
        common.sha(json.dumps(info, sort_keys=True).encode()) != out.name
        or info["status"] != "complete"
        or info["jobs"] != {job.key: "finished"}
    ):
        raise ValueError("Unexpected run receipt.")
    names = transfer.result_files(info, digest, [job])
    models = local(root, f"private/models/m6b2/runpod/{digest}/{out.name}")
    for name in names:
        folder = (
            models
            if name.endswith(("adapter_config.json", "adapter_model.safetensors"))
            else out
        )
        if common.sha(common.safe(folder, name).read_bytes()) != info["files"][name]:
            raise ValueError("Changed local artifact.")
    return models / job.key, out / job.key / "record.json"


def verified(root, digest, cycle="v21"):
    model, path = downloaded(root, digest, cycle)
    src = bundle.OUT / cycle / digest
    manifest = common.verify(src, digest)
    prompts, bases, rows = common.inputs(src)
    record = json.loads(path.read_bytes())
    job = common.V21_RUNS[cycle]
    counts = common.counts(job, record, digest)
    if (
        manifest["cycle"] != cycle
        or record["run"] != asdict(job)
        or record["hashes"] != manifest["files"]
        or record["validation_sample"] != common.V21_VAL
        or job.key not in comparison_v21.FOLDERS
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
        console = sys.stdout
        reported = 0

        def progress():
            nonlocal reported
            count = len(state["answers"]["with_type"])
            if count >= reported + 32 or count == len(rows):
                reported = count
                width = 24 * count // len(rows)
                bar = "█" * width + "░" * (24 - width)
                print(
                    f"{bar} {count / len(rows):5.1%}  "
                    f"Local inference {count}/{len(rows)} · {state['seconds']:.1f} s",
                    file=console,
                    flush=True,
                )

        with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            pilot_v2._generate(
                root, prompts, {"with_type": rows}, state, progress, run=run
            )
        answers = state["answers"]["with_type"]
        return {
            r["id"]: comparison_v21.decode(
                answers[r["id"]], prompts.ids, norm, r["context"]
            )
            for r in rows
        }

    comparison_v21.export(root, catalog, predict, reader=run.key)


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
    for name, (total, *hits) in logs.agreements.items():
        yield ["Full log · " + name, "—", *(rate(k, total) for k in hits)]
    for name, (total, *hits) in logs.dev.items():
        yield ["Assistant labels · " + name, *(rate(k, total) for k in hits)]


def pod_validation(record):
    """Use the verified Pod counts directly, including the distractor denominators."""
    result = benchmark_v2.Validation(record.get("reader", comparison_v21.READER))
    for mode, heading in zip(("with_type", "without_type"), result.modes, strict=True):
        for name, group in record["metrics"][mode]["groups"].items():
            result.modes[heading][name] = benchmark_v2.Counts(**group)
    return result


def report(root, catalog, record, *, previous=None):
    include_4b = previous is not None
    pod_records = [previous, record] if include_4b else [record]
    expected = [comparison_v21.READER]
    if include_4b:
        expected.append(comparison_v21.READER_4B)
    if [r["reader"] for r in pod_records] != expected:
        raise ValueError("Wrong reader order for the comparison.")
    data = local(root, "bench/out/v2/val-500.jsonl")
    files, _, _ = pilot_v2.inputs(root, catalog)
    rows = pilot_v2.frozen_rows(data, files[data.name], "val", 500)
    old = json.loads(local(root, "bench/out/v2/m6b4/validation.json").read_bytes())
    validations = [
        benchmark_v2.validate(data, catalog),
        pilot_v2.report(root, catalog, rows, old["answers"]),
        *(pod_validation(r) for r in pod_records),
    ]
    readers = ("matcher", benchmark_v2.PILOT_READER, *expected)
    reviews = [
        real_notes._score(root, catalog, reader, None, False, reader != "matcher")
        for reader in readers
    ]
    logs = comparison_v21.logs(root, include_4b=include_4b)
    headers = ["Measure", "Matcher after Part A", "0.8B v2 · 5k", "0.8B v2.1 · 20k"]
    if include_4b:
        headers.append("4B v2.1 · 20k")
    lines = [
        "# M6b-6 reader comparison" if include_4b else "# M6b-5 reader comparison",
        "",
        "All readers use displayed Done. The frozen v2 validation set excludes the two bare styles without type. Error rows count individual distractors, or exam-only notes for diagnoses. Lower error rates are better.",
        "",
        "The worksheet uses the current overrides. Agreement compares each model to the updated matcher. Disagreement rows use only disagreements as the denominator. Either accepted alternative can be right.",
        "",
        "Full log rows measure agreement only. Reviewed includes all rows on the sheet, even those without a score. Assistant labels cover a selected subset of earlier unreviewed disagreements. The split uses the original right_reader. These labels have no physician review.",
        "",
        f"Updated matcher readings changed on {logs.changes} log rows, including {logs.reviewed_changes} on the worksheet.",
        "",
        *_table(headers, report_rows(validations, reviews, logs)),
        "The 0.8B fits differ in both training size and wording mix. The pilot already used aliases. This comparison cannot isolate the effect of sampling.",
    ]
    if include_4b:
        lines.append(
            "Both 20k fits use the same notes and long prompt. The 0.8B fit uses bf16 LoRA and the 4B fit uses 4-bit QLoRA, so model size and precision both change."
        )
    folder = comparison_v21.FOLDERS[record["reader"]]
    path = local(root, f"private/review/{folder}/report.md")
    with review_sheet._write(path, "utf-8") as file:
        file.write("\n".join(lines) + "\n")
    print("\n".join(lines))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("verify", "export", "report"))
    parser.add_argument("--bundle", required=True)
    parser.add_argument("--cycle", choices=common.V21_RUNS, default="v21")
    parser.add_argument(
        "--previous-bundle", help="Verified 0.8B manifest for the 4B report."
    )
    args = parser.parse_args()
    if bool(args.previous_bundle) != (
        args.action == "report" and args.cycle == "v21-4b"
    ):
        parser.error("Supply --previous-bundle only for the v21-4b report.")
    root = bundle.ROOT
    model, record = verified(root, args.bundle, args.cycle)
    if args.action == "verify":
        return
    catalog = load_catalog(root / "catalog")
    try:
        if args.action == "export":
            infer(root, catalog, model, record)
            print("Saved private predictions.")
        else:
            previous = (
                verified(root, args.previous_bundle)[1]
                if args.previous_bundle
                else None
            )
            report(root, catalog, record, previous=previous)
    except Exception as exc:  # noqa: BLE001 - redact all private inputs and model replies
        raise SystemExit(f"Local comparison failed ({type(exc).__name__}).") from None


if __name__ == "__main__":
    main()
