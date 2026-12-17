"""Report the locked language-reader test runs through the unchanged M6a scorer."""

from collections import defaultdict

from giwrvu.extract.reader import MatcherPlus, MatcherThen
from giwrvu.ml.language import SIZES, parse_answer
from giwrvu.ml.stage_a import MODES
from giwrvu.ml.sweep import requests
from giwrvu.reports.benchmark import (
    MENTIONS,
    METRICS,
    Metrics,
    Report,
    _ids,
    _pct,
    _ratio,
    _table,
    normalize,
)
from giwrvu.reports.benchmark import MODES as TITLES
from giwrvu.reports.learning import Agreement
from giwrvu.reports.stage_a import Pair

LABELS = dict(zip(MODES, TITLES, strict=True))


def choose(choices):
    eligible = [item for item in choices if not item[-1]]
    best = max(score for _, score, *_ in eligible)
    tied = [item for item in eligible if item[1] + 0.01 >= best]
    return min(tied, key=lambda row: (row[2], row[3], -row[1]))[0]


def score(rows, gold, answers, mode, bases):
    report = Report(bases)
    for row in rows + gold:
        reading = answers[row["id"]]
        # Only the requested mode is retained. Never synthesize a missing-mode score.
        report.read(Pair(reading, reading), row, golden="actions" in row)
    return report.runs["As coded", LABELS[mode]]


class Comparison:
    def __init__(self, rows, sample, gold, ids, bases, *, all_5k=False):
        self.all_5k = all_5k
        self.rows, self.sample, self.gold = rows, sample, gold
        self.ids, self.bases = ids, bases
        self.results = {}
        self.invalid = []
        self.cost = {}
        self.timings = []
        self.agreement = defaultdict(Agreement)
        self.clear = defaultdict(Metrics)
        self.examples = defaultdict(list)
        self.triggers = defaultdict(int)

    def baseline(self, name, answers, seconds):
        self.cost[name] = (
            0 if name == "matcher" else 0.001,
            seconds / sum(map(len, answers.values())),
        )
        for mode in MODES:
            self.results[name, mode] = score(
                self.rows, self.gold, answers[mode], mode, self.bases
            )
        if name == "matcher":
            self.matcher = answers
            self.sample_matcher = score(
                self.sample, self.gold, answers[MODES[0]], MODES[0], self.bases
            )

    def add(self, stage, run, state):
        name = run.key
        self.timings.append((stage, run, state))
        n = sum(map(len, state["answers"].values()))
        self.cost[name] = (SIZES[run.name], state["predict_seconds"] / n)
        for mode, rows in requests(stage, self.rows, self.sample).items():
            answers = {}
            unknown = 0
            for row in rows + self.gold:
                key = row["id"]
                reading, dropped = parse_answer(state["answers"][mode][key], self.ids)
                answers[key] = reading
                if "actions" not in row:
                    unknown += dropped
            result = self.results[name, mode] = score(
                rows, self.gold, answers, mode, self.bases
            )
            self.invalid.append(
                (
                    name,
                    LABELS[mode],
                    len(rows),
                    result.total.abstained,
                    _pct(result.total.abstention),
                    unknown,
                )
            )
            if stage == "D":
                self.combinations(name, mode, answers)

    def combinations(self, name, mode, answers):
        for kind, reader in (("then", MatcherThen), ("plus", MatcherPlus)):
            combined = {}
            for row in self.rows + self.gold:
                i = row["id"]
                first = self.matcher[mode][i]
                second = answers[i]
                adapter = reader(Pair(first, first), Pair(second, second))
                combined[i] = adapter.read(row["text"], row["context"])
            key = f"matcher_{kind}_{name}"
            self.results[key, mode] = score(
                self.rows, self.gold, combined, mode, self.bases
            )
            size, speed = self.cost[name]
            self.cost[key] = (size, speed + self.cost["matcher"][1])
        for row in self.rows:
            i = row["id"]
            first = self.matcher[mode][i]
            second = answers[i]
            self.triggers[mode] += first.needs_fallback
            gold, left, right = (
                normalize(value, self.bases)
                for value in (set(row["gold_actions"]), first.actions, second.actions)
            )
            self.agreement[mode].add(gold, left, right, self.bases)
            if left == right and not first.any_flags:
                self.clear[mode].add(gold, first)
            if mode == MODES[0] and (left == gold) != (right == gold):
                examples = self.examples[right == gold]
                if len(examples) < 40:
                    examples.append(
                        (
                            i,
                            row["context"],
                            row["text"],
                            _ids(gold),
                            _ids(left),
                            _ids(right),
                        )
                    )

    def exclusions(self, name):
        mine = self.results[name, MODES[0]]
        baseline = self.results["matcher", MODES[0]]
        if mine.total.cases != baseline.total.cases:
            baseline = self.sample_matcher
        reasons = ["golden"] if mine.golden.matches < baseline.golden.matches else []
        reasons.extend(k for k in MENTIONS if mine.errors[k] > baseline.errors[k])
        return reasons

    def decision(self):
        choices = []
        for name, mode in self.results:
            if mode == MODES[0]:
                rate = self.results[name, mode].groups["alias_overlap", "none"].exact
                if rate is not None:
                    choices.append(
                        (name, rate, *self.cost[name], self.exclusions(name))
                    )
        winner = choose(choices)
        return [
            "# M6b2 · Reader comparison",
            "",
            "1. Rank normalized exact match with procedure type on test notes with alias_overlap none.",
            "2. Exclude readers below the matcher on the ten golden texts or above it on any history, not-done or planned error rate. Each check uses the same test IDs as that reader.",
            "3. Within one percentage point of the leading eligible score, prefer smaller model class, then faster inference. CPU baselines precede language models by size. Combination times include both readers.",
            "4. Confirm the decision on physician-labelled notes before relying on it.",
            "",
            f"**{winner}** · provisional until scored on the physician's labelled notes.",
            "",
            *_table(
                (
                    "Reader",
                    "No overlap",
                    "Test notes",
                    "Seconds per note",
                    "Exclusions",
                ),
                (
                    (
                        name,
                        _pct(rate),
                        self.results[name, MODES[0]].total.cases,
                        f"{speed:.5f}",
                        ", ".join(reasons) or "—",
                    )
                    for name, rate, _, speed, reasons in sorted(
                        choices, key=lambda v: -v[1]
                    )
                ),
            ),
        ]

    def recall(self):
        base = self.results["matcher", MODES[0]]
        missed = sorted(a for a in base.support if not base.correct[a])
        lines = [
            f"## Recall for the {len(missed)} actions the matcher never found with type",
            "",
            "Each cell uses that reader’s test subset. A dash means no support.",
            "",
        ]
        for mode in MODES:
            scores = {name: r for (name, m), r in self.results.items() if m == mode}
            lines.extend(
                [
                    f"### {LABELS[mode]}",
                    "",
                    *_table(
                        ("Action", "Full support", *scores),
                        (
                            (
                                a,
                                base.support[a],
                                *(
                                    _pct(_ratio(r.correct[a], r.support[a]))
                                    for r in scores.values()
                                ),
                            )
                            for a in missed
                        ),
                    ),
                ]
            )
        return lines

    def curves(self, timings):
        """Include all validation rows, even when no matching test was requested."""
        pairs, others = [], []
        for stage, run, state in timings:
            metrics = state["metrics"]
            valid = [metrics[m]["exact"] / metrics[m]["cases"] for m in MODES]
            test = [
                _pct(self.results[run.key, m].total.exact)
                if (run.key, m) in self.results
                else "—"
                for m in MODES
            ]
            target = pairs if run.size == 5000 and run.variant != "nf4" else others
            target.append(
                (
                    run.name,
                    "Long" if run.long else "Short",
                    stage,
                    run.key,
                    run.size,
                    run.rate,
                    *map(_pct, valid),
                    _pct(sum(valid) / 2),
                    *test,
                    "scored"
                    if (run.key, MODES[0]) in self.results
                    else "validation only",
                )
            )
        header = (
            "Model",
            "Prompt",
            "Stage",
            "Reader",
            "Train",
            "LR",
            "Val with",
            "Val without",
            "Val mean",
            "Test with",
            "Test without",
            "Test status",
        )
        scope = (
            "Expanded scoring used `--all-5k` for all six prompt pairs and the 4-bit control."
            if self.all_5k
            else "Default scoring covers both prompts for each of the three finalists. Other 5k models and the 4-bit control have validation only."
        )
        return [
            "## Stage B2 · 12 configurations at 5,000 notes",
            "",
            "After Stage B validation and before test access, the long prompt became a selection variable. Each cell uses one seed (7) and a 2 × 4 feed. A third/fourth gap within 4.0 points favored the smaller model class because of the observed spread across seeds.",
            "",
            scope,
            "",
            *_table(header, sorted(pairs)),
            "## 4-bit control and learning curves at 20,000 and 50,000 notes",
            "",
            "Every Stage C trial is scored, including the additional short-prompt comparison when present. All configurations keep the prompt used for training.",
            "",
            *_table(header, sorted(others)),
        ]

    def markdown(self, timings, export):
        rows = [(name, LABELS[m], r) for (name, m), r in self.results.items()]
        lines = [
            *self.decision(),
            "## Headline · strict, as coded",
            "",
            "Seed 7 fixes one shared 1,000-note typed test sample for the 5k configurations. Every Stage C trial uses all 5,000 notes with type. Stage D uses all 5,000 in both modes. Golden cases are separate.",
            "",
            *_table(
                ("Reader", "Procedure type", *METRICS, "Golden exact"),
                (
                    (name, mode, *r.total.row(), f"{r.golden.matches}/{r.golden.cases}")
                    for name, mode, r in rows
                ),
            ),
            "## By alias_overlap",
            "",
            *_table(
                ("Reader", "Procedure type", "Overlap", *METRICS),
                (
                    (name, mode, overlap, *r.groups["alias_overlap", overlap].row())
                    for name, mode, r in rows
                    for overlap in ("none", "some", "all")
                ),
            ),
            "## Distractors coded as done",
            "",
            *_table(
                ("Reader", "Procedure type", *MENTIONS.values()),
                ((n, m, *(r.error_rate(k) for k in MENTIONS)) for n, m, r in rows),
            ),
            *self.curves(timings),
            "## Invalid outputs",
            "",
            *_table(
                (
                    "Reader",
                    "Procedure type",
                    "Cases",
                    "Invalid",
                    "Rate",
                    "Unknown IDs dropped",
                ),
                self.invalid,
            ),
            *self.recall(),
            "## Time and memory",
            "",
            *_table(
                (
                    "Phase",
                    "Reader",
                    "Base",
                    "Training s",
                    "Prediction s",
                    "Total s",
                    "Peak MiB",
                    "Adjustments",
                ),
                (
                    (
                        phase,
                        run.key,
                        "NF4" if s["quantized"] else "bf16",
                        s.get("train_seconds", "—"),
                        s.get("predict_seconds", "—"),
                        s["seconds"],
                        s["peak_mib"],
                        " · ".join(s["retries"]) or "—",
                    )
                    for phase, run, s in [
                        *timings,
                        *(
                            ("test " + stage, r, state)
                            for stage, r, state in self.timings
                        ),
                    ]
                ),
            ),
            "## CPU export",
            "",
            (
                f"Reloaded merged float32 Safetensors on CPU. {export['count']} typed notes at {export['seconds'] / export['count']:.3f} seconds per note. "
                f"{export['raw']} raw answers and {export['parsed']} parsed readings differed from the original GPU adapter. "
                "Differences include precision, batching and device changes. Local details are in bench/out/m6b2/test/cpu.json."
            ),
            "",
            "## Stage D agreement with the matcher",
            "",
            *_table(
                (
                    "Procedure type",
                    "Fallback triggers",
                    "Cases",
                    "Agreed",
                    "Agreement",
                    "Exact when agreed",
                    "Disagreed",
                    "Matcher exact when different",
                    "Reader exact when different",
                    "Agreed without flags",
                    "Exact then",
                ),
                (
                    (
                        LABELS[m],
                        self.triggers[m],
                        *self.agreement[m].row(),
                        self.clear[m].cases,
                        _pct(self.clear[m].exact),
                    )
                    for m in MODES
                ),
            ),
        ]
        for won, title in (
            (True, "Stage D right and matcher wrong"),
            (False, "Matcher right and Stage D wrong"),
        ):
            lines.extend(
                [
                    f"## {title} · first {len(self.examples[won])} with type",
                    "",
                    *_table(
                        ("ID", "Type", "Note", "Gold", "Matcher", "Stage D"),
                        self.examples[won],
                    ),
                ]
            )
        return "\n".join(lines)
