"""Validation-only reader reports. Never render a note or consult the test split."""

import json
from collections import defaultdict

from giwrvu.extract.benchmark import BenchmarkError
from giwrvu.extract.display import displayed
from giwrvu.extract.matcher import Matcher
from giwrvu.reports.benchmark import MODES, _table
from giwrvu.reports.v2_metrics import Counts, add_group, eligible, rate, suppression

PILOT_READER = "qwen35_08b_v2_ft5k_long"


def base_suppression(root, catalog):
    from giwrvu.ml.language import Prompts

    source = root / "bench/action_sets.csv"
    lists = Prompts(catalog, source).lists if source.exists() else {}
    return suppression(lists)


class Validation:
    def __init__(self, reader="Matcher"):
        self.reader = reader
        self.matcher = reader == "Matcher"
        self.modes = {mode: defaultdict(Counts) for mode in MODES}

    def add(self, mode, row, done, coded=None):
        add_group(self.modes[mode], row, done, coded)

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
