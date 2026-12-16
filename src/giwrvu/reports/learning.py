"""Compare readers on the same cases after model selection is complete."""

from dataclasses import dataclass

from giwrvu.reports.benchmark import (
    MENTIONS,
    METRICS,
    MODES,
    _pct,
    _ratio,
    _table,
    normalize,
)


@dataclass
class Agreement:
    total: int = 0
    same: int = 0
    both_correct: int = 0
    matcher_only: int = 0
    reader_only: int = 0

    def add(self, gold, matcher, reader, bases):
        gold = normalize(gold, bases)
        matcher = normalize(matcher, bases)
        reader = normalize(reader, bases)
        self.total += 1
        if matcher == reader:
            self.same += 1
            self.both_correct += reader == gold
        else:
            self.matcher_only += matcher == gold
            self.reader_only += reader == gold

    def row(self):
        different = self.total - self.same
        return (
            self.total,
            self.same,
            _pct(_ratio(self.same, self.total)),
            _pct(_ratio(self.both_correct, self.same)),
            different,
            _pct(_ratio(self.matcher_only, different)),
            _pct(_ratio(self.reader_only, different)),
        )


class Comparison:
    """Render the as-coded results recorded by the M6a scorer."""

    def __init__(self, selection, reports, agreements, triggers):
        self.selection = selection
        self.reports = reports
        self.agreements = agreements
        self.triggers = triggers

    def _runs(self):
        for name, report in self.reports.items():
            for mode in MODES:
                yield name, mode, report.runs["As coded", mode]

    def headline(self):
        return "\n".join(
            _table(
                ("Reader", "Procedure type", *METRICS, "Golden exact"),
                (
                    (
                        name,
                        mode,
                        *run.total.row(),
                        f"{run.golden.matches}/{run.golden.cases}",
                    )
                    for name, mode, run in self._runs()
                ),
            )
        )

    def _curve(self):
        for model in self.selection["models"]:
            size = model["size"]
            report = self.reports[f"tfidf {size}"]
            rates = []
            for i, mode in enumerate(MODES):
                rates.extend(
                    (
                        _pct(model["validation"][i]),
                        _pct(report.runs["As coded", mode].total.exact),
                    )
                )
            yield size, model["strength"], model["threshold"], *rates

    def _misses(self):
        baseline = self.reports["matcher"].runs["As coded", MODES[0]]
        missed = sorted(a for a in baseline.support if not baseline.correct[a])
        lines = [
            f"## Per-action recall for the {len(missed)} actions with zero matcher recall",
            "",
            (
                "The list uses the as-coded matcher with procedure type supplied. "
                "Support counts test cases containing the action."
            ),
            "",
        ]
        for mode in MODES:
            runs = [r.runs["As coded", mode] for r in self.reports.values()]
            lines.extend(
                [
                    f"### {mode}",
                    "",
                    *_table(
                        ("Action", "Support", *self.reports),
                        (
                            (
                                a,
                                baseline.support[a],
                                *(
                                    _pct(_ratio(r.correct[a], r.support[a]))
                                    for r in runs
                                ),
                            )
                            for a in missed
                        ),
                    ),
                ]
            )
        return lines

    def markdown(self):
        best = self.selection["best_size"]
        cases = self.reports["matcher"].runs["As coded", MODES[0]].total.cases
        lines = [
            "# M6b1 · Reader comparison",
            "",
            (
                f"Validation selected {best:,} training notes for both combined readers. "
                "Each choice maximized mean normalized exact match across both procedure-type runs."
            ),
            "",
            "## Headline",
            "",
            self.headline(),
            (
                "Scores use M6a’s as-coded view and normalize base actions on both sides. "
                "TF-IDF predicts only completed actions. An empty prediction counts as an answer. "
                "A dash indicates an empty denominator."
            ),
            "",
            "## Fallback triggers",
            "",
            (
                "Both combinations consult TF-IDF on abstention, extra words or an uncoded phrase. "
                "matcher_then_tfidf replaces the entire reading. matcher_plus_tfidf takes the union "
                "of the done sets and keeps the matcher’s history, not-done and planned sets."
            ),
            "",
            *_table(
                ("Procedure type", "Cases", "Triggered", "Trigger rate"),
                (
                    (mode, cases, n, _pct(_ratio(n, cases)))
                    for mode, n in self.triggers.items()
                ),
            ),
            "## By alias_overlap",
            "",
            "Groups use the original gold phrases before adding typos.",
            "",
            *_table(
                ("Overlap", "Reader", "Procedure type", *METRICS),
                (
                    (label, name, mode, *run.groups["alias_overlap", label].row())
                    for label in ("all", "some", "none")
                    for name, mode, run in self._runs()
                ),
            ),
            "## Distractor errors",
            "",
            *_table(
                ("Reader", "Procedure type", *MENTIONS.values()),
                (
                    (name, mode, *(run.error_rate(kind) for kind in MENTIONS))
                    for name, mode, run in self._runs()
                ),
            ),
            "## Learning curve",
            "",
            (
                f"Exact action sets on {self.selection['validation_cases']:,} validation notes and the test notes. "
                "L2 and threshold were fixed before testing."
            ),
            "",
            *_table(
                (
                    "Notes",
                    "L2",
                    "Threshold",
                    "Validation with type",
                    "Test with type",
                    "Validation without type",
                    "Test without type",
                ),
                self._curve(),
            ),
            "## Agreement · agree_tfidf",
            "",
            (
                "Agreement means the two normalized sets are identical. The exact rates in the last two "
                "columns use disagreements only. Both readers can be wrong on the same disagreement."
            ),
            "",
            *_table(
                (
                    "Reader",
                    "Procedure type",
                    "Cases",
                    "Agreements",
                    "Agreement rate",
                    "Exact when agreed",
                    "Disagreements",
                    "Matcher exact when different",
                    "TF-IDF exact when different",
                ),
                (
                    (name, mode, *tally.row())
                    for (name, mode), tally in self.agreements.items()
                ),
            ),
            *self._misses(),
        ]
        return "\n".join(lines)
