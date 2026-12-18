"""Validation-only matcher report. Never render a note or consult the test split."""

import json
from collections import Counter, defaultdict
from dataclasses import dataclass, field

from giwrvu.extract.benchmark import BenchmarkError
from giwrvu.extract.display import displayed
from giwrvu.extract.matcher import Matcher
from giwrvu.extract.phrases import BASE
from giwrvu.reports.benchmark import MODES, _table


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
    def __init__(self):
        self.modes = {mode: defaultdict(Counts) for mode in MODES}

    def headline(self):
        return "\n".join(
            f"{key} · Displayed Done {v['Overall'].row()[0]} · As coded {v['Overall'].row()[1]}"
            for key, v in self.modes.items()
        )

    def markdown(self):
        sections = [
            "# Matcher · benchmark v2 validation",
            self.headline(),
            "Earlier synthetic reports use benchmark v1. The style mixture and reading conventions changed for benchmark v2.",
            "Exact match uses displayed Done, before coding defaults. The secondary column counts retained incomplete exams. Bare and exam_only_bare require a supplied type.",
            "A diagnosis read as a procedure means any non-base action displayed as Done on an exam_only style, including normal findings. This can include a distractor. The narrower rate counts only the action named in confusable_with among exam-only rows where that field is populated. History, not_done and planned count individual distractor actions displayed as Done.",
        ]
        for mode, values in self.modes.items():
            main = values["Overall"]
            sections.extend(
                [
                    f"## {mode}",
                    _table(
                        ["Group", "Displayed Done", "As coded"],
                        [
                            [name, *values[name].row()]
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
            flags = [p["alias_overlap"] for p in row["phrases"] if p["role"] == "gold"]
            overlap = "none" if not any(flags) else "all" if all(flags) else "some"
            for mode, values in result.modes.items():
                given = mode == MODES[0]
                if not given and row["style"] in {"bare", "exam_only_bare"}:
                    continue
                match = matcher.match(row["text"], row["context"] if given else None)
                done = displayed(match, catalog).actions
                coded = displayed(match, catalog, as_coded=True).actions
                for key in ("Overall", row["style"], "alias_overlap " + overlap):
                    values[key].add(row, done, coded)
    if not seen:
        raise BenchmarkError("No validation cases.")
    return result
