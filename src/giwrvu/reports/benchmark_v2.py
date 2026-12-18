"""Validation-only reader reports. Never render a note or consult the test split."""

import json
from collections import Counter, defaultdict
from dataclasses import dataclass, field

from giwrvu.extract.benchmark import BenchmarkError
from giwrvu.extract.display import displayed
from giwrvu.extract.matcher import Matcher
from giwrvu.extract.phrases import BASE
from giwrvu.reports.benchmark import MODES, _table

PILOT_READER = "qwen35_08b_v2_ft5k_long"


def eligible(row, given):
    return given or row["style"] not in {"bare", "exam_only_bare"}


def base_suppression(root, catalog):
    from giwrvu.ml.language import Prompts

    source = root / "bench/action_sets.csv"
    lists = Prompts(catalog, source).lists if source.exists() else {c: "" for c in BASE}
    allowed = {c: {v.partition(":")[0] for v in lists[c].splitlines()} for c in BASE}

    def normalize(ids, context):
        # A parse failure has no displayed set, even on an empty target.
        if ids is None:
            return None
        hidden = set()
        for name in ids - set(BASE.values()):
            contexts = [c for c in BASE if name in allowed[c]]
            if context in contexts:
                hidden.add(BASE[context])
            elif len(contexts) == 1:
                hidden.add(BASE[contexts[0]])
        return ids - hidden

    return normalize


def rate(a, b):
    return f"{a}/{b} ({a / b:.2%})" if b else "—"


@dataclass
class Counts:
    total: int = 0
    exact: int = 0
    coded: int = 0
    opportunities: Counter = field(default_factory=Counter)
    errors: Counter = field(default_factory=Counter)

    def add(self, row, done, coded):
        self.total += 1
        gold = set(row["gold_actions"])
        self.exact += done == gold
        self.coded += coded == gold
        if done is None:
            done = set()
        for key in ("history", "not_done", "planned"):
            targets = set(row[key + "_actions"])
            self.opportunities[key] += len(targets)
            self.errors[key] += len(targets & done)
        if row["style"].startswith("exam_only"):
            key = "diagnosis read as a procedure"
            self.opportunities[key] += 1
            self.errors[key] += bool(done - set(BASE.values()))
            if target := row.get("confusable_with"):
                specific = "named confusable procedure"
                self.opportunities[specific] += 1
                self.errors[specific] += target in done

    def row(self):
        return [rate(self.exact, self.total), rate(self.coded, self.total)]


class Validation:
    def __init__(self, reader="Matcher"):
        self.reader = reader
        self.matcher = reader == "Matcher"
        self.modes = {mode: defaultdict(Counts) for mode in MODES}

    def add(self, mode, row, done, coded=None):
        flags = [p["alias_overlap"] for p in row["phrases"] if p["role"] == "gold"]
        overlap = "none" if not any(flags) else "all" if all(flags) else "some"
        for key in ("Overall", row["style"], "alias_overlap " + overlap):
            self.modes[mode][key].add(row, done, coded)

    def headline(self):
        return "\n".join(
            f"{key} · Displayed Done {v['Overall'].row()[0]}"
            + (f" · As coded {v['Overall'].row()[1]}" if self.matcher else "")
            for key, v in self.modes.items()
        )

    def markdown(self):
        columns = ["Displayed Done", "As coded"] if self.matcher else ["Displayed Done"]
        note = (
            "The secondary column counts retained incomplete exams."
            if self.matcher
            else "Invalid replies count as misses even when the expected Done set is empty."
        )
        sections = [
            f"# {self.reader} · benchmark v2 validation",
            self.headline(),
            "Earlier synthetic reports use benchmark v1. The style mixture and reading conventions changed for benchmark v2.",
            f"Exact match uses displayed Done, before coding defaults. {note} Bare and exam_only_bare require a supplied type.",
            "A diagnosis read as a procedure means any non-base action displayed as Done on an exam_only style, including normal findings. This can include a distractor. The narrower rate counts only the action named in confusable_with among exam-only rows where that field is populated. History, not_done and planned count individual distractor actions displayed as Done.",
        ]
        for mode, values in self.modes.items():
            main = values["Overall"]
            sections.extend(
                [
                    f"## {mode}",
                    _table(
                        ["Group", *columns],
                        [
                            [name, *values[name].row()[: len(columns)]]
                            for name in [
                                "Overall",
                                *sorted(values.keys() - {"Overall"}),
                            ]
                        ],
                    ),
                    _table(
                        ["Error", "Displayed Done"],
                        [
                            [k, rate(main.errors[k], n)]
                            for k, n in main.opportunities.items()
                        ],
                    ),
                ]
            )
        return (
            "\n\n".join(
                "\n".join(item) if isinstance(item, list) else item for item in sections
            )
            + "\n"
        )


def validate(data, catalog):
    if data.stem.lower().startswith("test"):
        raise BenchmarkError("The benchmark v2 test split is sealed.")
    matcher = Matcher(catalog)
    result = Validation()
    seen = set()
    with data.open(encoding="utf-8") as source:
        for line in source:
            row = json.loads(line)
            if (
                row.get("bench_version") != 2
                or not row["id"].startswith("val-")
                or row["id"] in seen
            ):
                raise BenchmarkError("Choose distinct benchmark v2 validation rows.")
            seen.add(row["id"])
            for mode in result.modes:
                given = mode == MODES[0]
                if not eligible(row, given):
                    continue
                match = matcher.match(row["text"], row["context"] if given else None)
                done = displayed(match, catalog).actions
                coded = displayed(match, catalog, as_coded=True).actions
                result.add(mode, row, done, coded)
    if not seen:
        raise BenchmarkError("No validation cases.")
    return result
