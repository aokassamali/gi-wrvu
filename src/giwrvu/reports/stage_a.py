"""Re-score validation snapshots with the M6a scorer, independently of GPU access."""

import json
from dataclasses import dataclass

from giwrvu.extract.benchmark import BenchmarkError
from giwrvu.extract.reader import MatcherReader, Reading
from giwrvu.ml.language import CANDIDATES, Prompts, parse_answer
from giwrvu.ml.snapshots import local
from giwrvu.ml.stage_a import MODES as KEYS
from giwrvu.ml.stage_a import SEED, signature_for, validation
from giwrvu.reports.benchmark import (
    MENTIONS,
    METRICS,
    MODES,
    Report,
    _pct,
    _table,
    action_bases,
)


@dataclass
class Pair:
    """A note can appear more than once. Pair its two answers by row ID."""

    typed: Reading
    blind: Reading

    def read(self, text, context=None):
        return self.typed if context else self.blind


def score_answers(rows, state, bases, ids, parser=parse_answer):
    report = Report(bases)
    counts = {mode: [0, 0, 0] for mode in MODES}
    for row in rows:
        answers = []
        for mode, key in zip(MODES, KEYS, strict=True):
            reading, unknown = parser(state["answers"][key][row["id"]], ids)
            counts[mode][0] += reading.abstained
            counts[mode][1] += unknown
            counts[mode][2] += not reading.abstained and not reading.actions
            answers.append(reading)
        report.read(Pair(*answers), row)
    return report, {key: tuple(values) for key, values in counts.items()}


def render(reports, counts, states, pending, *, stages=None):
    stages = stages or {}
    title = {0: "Stage A", 1: "Stages A and B", 2: "Stages A, B and B2"}[len(stages)]
    runs = [
        (name, mode, report.runs["As coded", mode])
        for name, report in reports.items()
        for mode in MODES
    ]
    n = runs[0][2].total.cases
    lines = [
        f"# M6b2 · {title} · validation only",
        "",
        "**No winner has been selected.** The held-out test set remains sealed.",
        "",
        (
            "Exact match requires the full set of actions after M6a base-action normalization. "
            "Model answers use strict parsing. The mean weights the scores with and without procedure type equally."
        ),
        "",
        *stages.values(),
        "## Stage A · Untrained readers and baselines",
        "",
        (
            f"Each row uses {n:,} synthetic validation notes sampled with seed {SEED}. "
            "TF-IDF was tuned on the larger validation set. Stage A did not eliminate any candidate."
        ),
        "",
        "### Headline",
        "",
        *_table(
            ("Reader", "Procedure type", *METRICS),
            ((name, mode, *run.total.row()) for name, mode, run in runs),
        ),
        "### Mean validation exact match",
        "",
        *_table(
            ("Reader", "With type", "Without type", "Mean"),
            (
                (name, *map(_pct, values), _pct(sum(values) / 2))
                for name, report in reports.items()
                for values in [
                    [report.runs["As coded", mode].total.exact for mode in MODES]
                ]
            ),
        ),
        "### By alias_overlap",
        "",
        *_table(
            ("Overlap", "Reader", "Procedure type", *METRICS),
            (
                (label, name, mode, *run.groups["alias_overlap", label].row())
                for label in ("all", "some", "none")
                for name, mode, run in runs
            ),
        ),
        "### Distractor errors",
        "",
        *_table(
            ("Reader", "Procedure type", *MENTIONS.values()),
            (
                (name, mode, *(run.error_rate(kind) for kind in MENTIONS))
                for name, mode, run in runs
            ),
        ),
        "### Output checks",
        "",
        (
            "Malformed answers abstain. Unknown ID occurrences are counted and removed. "
            "A valid empty done list after filtering still counts as an answer."
        ),
        "",
        *_table(
            (
                "Reader",
                "Procedure type",
                "Invalid",
                "Unknown IDs",
                "Valid with empty done",
            ),
            (
                (name, mode, f"{bad / n:.2%} ({bad}/{n})", unknown, empty)
                for name, by_mode in counts.items()
                for mode, (bad, unknown, empty) in by_mode.items()
            ),
        ),
        "### Time and GPU memory",
        "",
        (
            "Wall time includes model loading and both context modes through each saved batch. "
            "Peak memory covers tensors allocated by PyTorch. Downloads and idle time between runs are excluded."
        ),
        "",
        *_table(
            ("Reader", "Base", "Batch range", "Seconds", "Peak MiB", "Adjustments"),
            (
                (
                    s["reader"],
                    "4-bit NF4" if s["quantized"] else "bf16",
                    f"{min(batches)}–{max(batches)}",
                    f"{s['seconds']:.2f}",
                    s["peak_mib"],
                    " · ".join(s["retries"]) or "—",
                )
                for s in states
                for batches in [s["batches"][KEYS[0]] + s["batches"][KEYS[1]]]
            ),
        ),
        "## Remaining runs",
        "",
    ]
    if pending:
        lines.extend(["Stage A pending · " + ", ".join(pending), ""])
    if "B" not in stages:
        lines.append(
            "- B · six 5k adapters, the Qwen 0.8B NF4 control and its long-prompt ablation."
        )
    if "B2" not in stages:
        lines.append("- B2 · compare short and long prompts at 5k.")
    lines.extend(
        [
            "- C · the three finalists at 20k. D · the best of those at 50k.",
            (
                "- Final test and golden comparisons, combinations, agreement slices, per-action "
                "recall, examples, CPU timing and export verification."
            ),
            "",
            "## Final decision rule",
            "",
            "1. Rank by exact match with procedure type on test notes with no alias overlap.",
            (
                "2. Exclude any reader below the matcher on the ten golden texts or above it on "
                "any of the history, not-done or planned error rates."
            ),
            "3. Within one percentage point, prefer the smaller and faster reader.",
            "4. Label the winner “provisional until scored on the physician's labelled notes”.",
            "",
        ]
    )
    return "\n".join(lines)


def validation_report(root, catalog):
    from giwrvu.ml.sweep import VALIDATION_SIZE
    from giwrvu.ml.tfidf import TfidfReader
    from giwrvu.reports.prompts import validation_sections

    rows = validation(root)
    path = root / "bench/action_sets.csv"
    prompts = Prompts(catalog, path)
    bases = action_bases(catalog, path)
    matcher = MatcherReader(catalog)
    tfidf = TfidfReader.load(local(root, "private/models/m6b1/tfidf-50000.npz"))
    predictions = iter(
        tfidf.predict([(r["text"], ctx) for r in rows for ctx in (r["context"], None)])
    )
    reports = {"matcher": Report(bases), "tfidf 50000": Report(bases)}
    for row in rows:
        reports["matcher"].read(matcher, row)
        reports["tfidf 50000"].read(Pair(next(predictions), next(predictions)), row)
    counts, states, pending = {}, [], []
    for name, spec in CANDIDATES.items():
        source = local(root, f"bench/out/m6b2/stage-a/{name}.json")
        state = json.loads(source.read_text()) if source.is_file() else {}
        if not state.get("complete"):
            pending.append(name + "_zero")
            continue
        if signature_for(spec, state["versions"], rows, prompts) != state["signature"]:
            raise BenchmarkError(f"Validation inputs differ for {name}.")
        report, summary = score_answers(rows, state, bases, prompts.ids)
        reports[state["reader"]] = report
        counts[state["reader"]] = summary
        states.append(state)
    stages = validation_sections(root, rows[:VALIDATION_SIZE], prompts.ids, bases)
    return render(reports, counts, states, pending, stages=stages)
