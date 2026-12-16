"""Score action sets once per context choice, before any coding rules run."""

import csv
import json
from collections import Counter, defaultdict
from dataclasses import dataclass, field, replace
from itertools import islice, zip_longest
from pathlib import Path

from giwrvu.catalog import SPECIAL, Catalog
from giwrvu.extract.benchmark import PROBABILITIES, BenchmarkError
from giwrvu.extract.phrases import BASE
from giwrvu.extract.reader import Reader, Reading
from giwrvu.reports.flags import cell

VIEWS = ("As coded", "Flag-aware")
MODES = ("With type", "Without type")
MENTIONS = {
    "history": "History mentions coded as done",
    "not_done": "Not-done steps coded as done",
    "planned": "Planned steps coded as done",
}
METRICS = (
    "Cases",
    "Exact",
    "Precision",
    "Recall",
    "F1",
    "Abstained",
    "Exact if answered",
)


def action_bases(catalog: Catalog, action_sets: Path) -> dict[str, str]:
    """Use the supplied draw contexts, then catalog family or an unambiguous alias."""
    draws, aliases = defaultdict(set), defaultdict(set)
    with action_sets.open(encoding="utf-8-sig", newline="") as file:
        for row in csv.DictReader(file, strict=True):
            for action in row["actions"].split(";"):
                draws[action.strip()].add(row["context"])
    for alias in catalog.aliases:
        if alias.context in BASE:
            aliases[alias.action_id].add(alias.context)
    bases = {}
    for action in draws.keys() | catalog.actions.keys():
        families = {
            r.family for r in catalog.actions.get(action, ()) if r.family in BASE
        }
        contexts = draws[action] or families or aliases[action]
        if action not in BASE.values() and len(contexts) == 1:
            bases[action] = BASE[next(iter(contexts))]
    return bases


def normalize(actions, bases):
    """Drop a base only when another action in this set has that same context."""
    return actions - {bases[action] for action in actions if action in bases}


def _ratio(n, d):
    return n / d if d else None


def _pct(ratio):
    return "—" if ratio is None else f"{ratio:.2%}"


def _table(header, rows):
    def line(row):
        return "| " + " | ".join(cell(str(value)) for value in row) + " |"

    return [line(header), line(["---"] * len(header)), *map(line, rows), ""]


@dataclass
class Metrics:
    cases: int = 0
    matches: int = 0
    correct: int = 0
    returned: int = 0
    gold: int = 0
    abstained: int = 0
    answered_matches: int = 0

    def add(self, gold, reading):
        exact = gold == reading.actions
        self.cases += 1
        self.matches += exact
        self.correct += len(gold & reading.actions)
        self.returned += len(reading.actions)
        self.gold += len(gold)
        self.abstained += reading.abstained
        self.answered_matches += exact and not reading.abstained

    @property
    def exact(self):
        return _ratio(self.matches, self.cases)

    @property
    def precision(self):
        return _ratio(self.correct, self.returned)

    @property
    def recall(self):
        return _ratio(self.correct, self.gold)

    @property
    def f1(self):
        return _ratio(2 * self.correct, self.returned + self.gold)

    @property
    def abstention(self):
        return _ratio(self.abstained, self.cases)

    @property
    def answered_exact(self):
        return _ratio(self.answered_matches, self.cases - self.abstained)

    def row(self):
        ratios = (
            self.exact,
            self.precision,
            self.recall,
            self.f1,
            self.abstention,
            self.answered_exact,
        )
        return self.cases, *map(_pct, ratios)


def _groups(case, gold):
    yield "Style", case["style"]
    yield "Context", case["context"]
    yield "Gold actions", str(len(gold))
    overlap = [p["alias_overlap"] for p in case["phrases"] if p["action_id"] in gold]
    yield (
        "alias_overlap",
        "none" if not any(overlap) else "all" if all(overlap) else "some",
    )
    for name in case["distractors"] or ["none"]:
        yield "Distractor", name


@dataclass
class Run:
    raw_matches: int = 0
    total: Metrics = field(default_factory=Metrics)
    golden: Metrics = field(default_factory=Metrics)
    groups: dict = field(default_factory=lambda: defaultdict(Metrics))
    mentions: Counter = field(default_factory=Counter)
    errors: Counter = field(default_factory=Counter)
    support: Counter = field(default_factory=Counter)
    returned: Counter = field(default_factory=Counter)
    correct: Counter = field(default_factory=Counter)
    confusions: Counter = field(default_factory=Counter)

    def add(self, case, gold, groups, reading: Reading):
        self.total.add(gold, reading)
        for group in groups:
            self.groups[group].add(gold, reading)
        done = reading.actions
        self.support.update(gold)
        self.returned.update(done)
        self.correct.update(gold & done)
        for kind in MENTIONS:
            ids = case.get(f"{kind}_actions", [])
            self.mentions[kind] += len(ids)
            self.errors[kind] += sum(action in done for action in ids)
        # Sets have no positional alignment. Count every co-occurring omission and extra.
        for missing in gold - done:
            for extra in done - gold or {"missed"}:
                self.confusions[missing, extra] += 1

    def error_rate(self, kind):
        n, d = self.errors[kind], self.mentions[kind]
        return f"{_pct(_ratio(n, d))} ({n}/{d})"

    def actions(self):
        def order(action):
            support = self.support[action]
            return (self.correct[action] / support if support else 2, action)

        for action in sorted(self.support.keys() | self.returned.keys(), key=order):
            correct, support = self.correct[action], self.support[action]
            yield (
                action,
                support,
                _pct(_ratio(correct, self.returned[action])),
                _pct(_ratio(correct, support)),
            )

    def mistakes(self):
        ordered = sorted(
            self.confusions, key=lambda pair: (-self.confusions[pair], pair)
        )
        for pair in ordered[:30]:
            yield *pair, self.confusions[pair]


def _ids(actions):
    return ", ".join(sorted(actions)) or "∅"


class Report:
    def __init__(self, bases):
        self.bases = bases
        self.runs = {(view, mode): Run() for view in VIEWS for mode in MODES}
        self.failures = defaultdict(list)

    def read(self, reader, case, *, golden=False):
        raw_gold = (
            {a["action_id"] for a in case["actions"]} - SPECIAL
            if golden
            else set(case["gold_actions"])
        )
        gold = normalize(raw_gold, self.bases)
        groups = [] if golden else list(_groups(case, gold))
        predictions = []
        for mode, context in zip(MODES, (case["context"], None), strict=True):
            coded = reader.read(case["text"], context)
            for view, answer in zip(VIEWS, (coded, coded.flag_aware()), strict=True):
                run = self.runs[view, mode]
                normalized = replace(
                    answer, actions=normalize(answer.actions, self.bases)
                )
                if golden:
                    run.golden.add(gold, normalized)
                else:
                    run.raw_matches += raw_gold == answer.actions
                    run.add(case, gold, groups, normalized)
                    if view == "As coded":
                        predictions.append(normalized.actions)
        if not golden and any(p != gold for p in predictions):
            examples = self.failures[case["style"]]
            if len(examples) < 60:
                examples.append(
                    (
                        case["id"],
                        case["style"],
                        case["context"],
                        case["text"],
                        _ids(gold),
                        *map(_ids, predictions),
                    )
                )

    def headline(self):
        lines = _table(
            ("View", "Procedure type", *METRICS, "Golden exact"),
            (
                (*key, *run.total.row(), f"{run.golden.matches}/{run.golden.cases}")
                for key, run in self.runs.items()
            ),
        )
        raw = ["Exact match without base-action normalization (with / without type)"]
        for view in VIEWS:
            runs = (self.runs[view, mode] for mode in MODES)
            rates = " / ".join(
                _pct(_ratio(run.raw_matches, run.total.cases)) for run in runs
            )
            raw.append(f"{view} {rates}")
        return "\n".join([*lines, " · ".join(raw), ""])

    def _breakdown(self, name, values):
        return _table(
            (name, "View", "Procedure type", *METRICS),
            (
                (label, *key, *run.groups[name, label].row())
                for label in values
                for key, run in self.runs.items()
            ),
        )

    def _failures(self):
        # Round-robin sampling keeps common styles from crowding out rare ones.
        batches = zip_longest(*(self.failures[s] for s in sorted(self.failures)))
        return islice((row for batch in batches for row in batch if row), 60)

    def markdown(self):
        lines = [
            "# Reader benchmark",
            "",
            self.headline(),
            (
                "As coded keeps flagged actions. Flag-aware moves occurrences marked "
                "`check:negated_or_attempted` to the not-done set."
            ),
            (
                "Precision, recall and F1 pool all action decisions. Only the last synthetic "
                "metric excludes abstentions. A dash means the denominator is zero."
            ),
            (
                "Golden exact compares distinct action ids before coding defaults and rules. "
                "Both views exclude special catalog markers. Each set keeps a base action "
                "only when it is the sole action in its context."
            ),
            "",
            "## Distractor errors",
            "",
            *_table(
                ("View", "Procedure type", *MENTIONS.values()),
                (
                    (*key, *(run.error_rate(kind) for kind in MENTIONS))
                    for key, run in self.runs.items()
                ),
            ),
        ]
        groups = next(iter(self.runs.values())).groups
        for name in ("Style", "Context", "Gold actions", "alias_overlap", "Distractor"):
            lines.extend([f"## {name}", ""])
            if name == "alias_overlap":
                lines.extend(
                    [
                        (
                            "Overlap uses the original gold phrases before typos. "
                            "A match requires consecutive words from an alias for the same action."
                        ),
                        "",
                    ]
                )
                values = ("all", "some", "none")
            elif name == "Distractor":
                lines.extend(["A note contributes to each distractor it contains.", ""])
                values = (*PROBABILITIES, "none")
            else:
                values = sorted(label for group, label in groups if group == name)
            lines.extend(self._breakdown(name, values))

        lines.extend(
            [
                "## Per action",
                "",
                (
                    "Support counts gold occurrences. "
                    "Actions returned without gold support appear last."
                ),
                "",
            ]
        )
        for (view, mode), run in self.runs.items():
            lines.extend(
                [
                    f"### {view} · {mode}",
                    "",
                    *_table(
                        ("Action", "Support", "Precision", "Recall"), run.actions()
                    ),
                ]
            )
        lines.extend(
            [
                "## Confusions",
                "",
                (
                    "Each missing gold action is paired with each extra action on that note. "
                    "A miss without an extra is labelled missed."
                ),
                "",
            ]
        )
        for mode in MODES:
            lines.extend(
                [
                    f"### As coded · {mode}",
                    "",
                    *_table(
                        ("Gold", "Returned instead", "Count"),
                        self.runs["As coded", mode].mistakes(),
                    ),
                ]
            )
        lines.extend(
            [
                "## Failed examples",
                "",
                "Up to 60 notes with an as-coded error in either run, rotating across styles.",
                "",
                *_table(
                    ("ID", "Style", "Context", "Text", "Gold", *MODES), self._failures()
                ),
            ]
        )
        return "\n".join(lines)


def score(data: Path, reader: Reader, golden: Path, *, bases: dict[str, str]) -> Report:
    report = Report(bases)
    with data.open(encoding="utf-8") as file:
        for line in file:
            if line.strip():
                report.read(reader, json.loads(line))
    if not next(iter(report.runs.values())).total.cases:
        raise BenchmarkError("The benchmark file has no cases.")
    for case in json.loads(golden.read_text(encoding="utf-8"))["cases"]:
        report.read(reader, case, golden=True)
    return report
