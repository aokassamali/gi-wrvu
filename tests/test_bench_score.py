"""Small enough to verify every count on paper."""

import json

import pytest

from giwrvu.extract.reader import Reading
from giwrvu.reports.benchmark import score


class FakeReader:
    def __init__(self):
        self.calls = []

    def read(self, text, context=None):
        self.calls.append((text, context))
        if context is None:
            return Reading(frozenset(), abstained=True)
        return {
            "one": Reading(
                frozenset("a"),
                history=frozenset("h"),
                not_done=frozenset("n"),
                planned=frozenset("p"),
            ),
            "two": Reading(frozenset("ahnp"), flagged=frozenset("n")),
            "three": Reading(frozenset("c"), abstained=True),
            "four": Reading(frozenset(), abstained=True),
            "five": Reading(frozenset("cn"), flagged=frozenset("n")),
        }[text]


@pytest.fixture
def results(tmp_path):
    source = tmp_path / "small.jsonl"
    with source.open("w") as file:
        for i, (name, gold, overlap) in enumerate(
            [
                ("one", "a", [True]),
                ("two", "ab", [True, False]),
                ("three", "c", [False]),
                ("four", "b", [False]),
                ("five", "c", [True]),
            ],
            1,
        ):
            row = {
                "text": name,
                "id": str(i),
                "context": "colon",
                "style": "bar" if i <= 2 else "report",
                "gold_actions": list(gold),
                "history_actions": ["h"] if i <= 2 else [],
                "not_done_actions": ["n"] if i in (1, 2, 5) else [],
                "planned_actions": ["p"] if i <= 2 else [],
                "distractors": ["history", "not_done", "planned"]
                if i <= 2
                else (["not_done"] if i == 5 else []),
                "phrases": [
                    {"action_id": action, "alias_overlap": value}
                    for action, value in zip(gold, overlap, strict=True)
                ],
            }
            if i <= 2:
                row["phrases"].append({"action_id": "h", "alias_overlap": False})
            file.write(json.dumps(row) + "\n")
    golden = tmp_path / "golden.json"
    golden.write_text(
        json.dumps(
            {
                "cases": [
                    {
                        "text": "one",
                        "context": "colon",
                        "actions": [
                            {"action_id": "a"},
                            {"action_id": "a"},
                            {"action_id": "_included"},
                        ],
                    }
                ]
            }
        )
    )
    reader = FakeReader()
    report = score(source, reader, golden, bases={})
    assert len(reader.calls) == 12  # Each note and golden text twice, never per view.
    return report


def test_hand_worked_five_cases(results):
    coded = results.runs["As coded", "With type"]
    m = coded.total
    assert m.exact == 2 / 5
    assert m.precision == 4 / 8
    assert m.recall == 4 / 6
    assert m.f1 == pytest.approx(8 / 14)
    assert m.abstention == 2 / 5
    assert m.answered_exact == 1 / 3
    assert coded.golden.exact == 1
    assert coded.mentions == {"history": 2, "not_done": 3, "planned": 2}
    assert coded.errors == {"history": 1, "not_done": 2, "planned": 1}
    assert coded.support == {"a": 2, "b": 2, "c": 2}
    assert coded.correct == {"a": 2, "c": 2}
    assert coded.confusions["b", "missed"] == 1
    assert coded.confusions["b", "p"] == 1
    assert coded.groups["alias_overlap", "all"].cases == 2
    assert coded.groups["alias_overlap", "some"].cases == 1
    assert coded.groups["alias_overlap", "none"].cases == 2
    assert coded.groups["Distractor", "planned"].cases == 2
    assert coded.groups["Gold actions", "2"].cases == 1

    blind = results.runs["As coded", "Without type"]
    assert blind.total.exact == blind.golden.exact == 0
    assert blind.total.abstention == 1
    assert blind.total.answered_exact is None


def test_flag_aware_uses_same_run_and_keeps_planned_errors_separate(results):
    aware = results.runs["Flag-aware", "With type"]
    assert aware.total.exact == 3 / 5
    assert aware.total.precision == aware.total.recall == 4 / 6
    assert aware.total.answered_exact == 2 / 3
    assert aware.errors["planned"] == 1
    assert aware.errors["not_done"] == 0
    assert aware.errors["history"] == 1
    assert aware.mentions["planned"] == 2
    assert aware.confusions["b", "n"] == 0
    markdown = results.markdown()
    assert "40.00%" in markdown and "66.67%" in markdown
    assert "1/2" in markdown and "0/3" in markdown
    assert markdown.index("As coded") < markdown.index("Flag-aware")
    assert "Planned steps coded as done" in markdown
    assert markdown == results.markdown()


@pytest.mark.parametrize(
    ("gold", "returned", "exact"),
    [
        ({"ercp_stent_place"}, {"ercp_diagnostic", "ercp_stent_place"}, True),
        ({"eus_exam"}, {"eus_exam"}, True),
        ({"eus_exam"}, {"eus_exam", "eus_fna"}, False),
        ({"eus_fna"}, {"eus_exam"}, False),
        ({"eus_fna"}, {"ercp_diagnostic", "eus_fna"}, False),
        ({"ercp_diagnostic", "eus_exam"}, {"ercp_diagnostic"}, False),
        ({"eus_exam", "eus_fna"}, {"eus_fna"}, True),
    ],
)
def test_base_normalization_by_context(tmp_path, gold, returned, exact):
    from pathlib import Path

    from giwrvu.catalog import load_catalog
    from giwrvu.reports.benchmark import action_bases, normalize

    sets = tmp_path / "action_sets.csv"
    sets.write_text("context,actions,weight\neus,eus_fna,1\n")
    catalog = load_catalog(Path(__file__).resolve().parents[1] / "sample/catalog")
    bases = action_bases(catalog, sets)
    assert (normalize(gold, bases) == normalize(returned, bases)) is exact


def test_both_views_and_golden_lists_use_normalized_sets(tmp_path):
    class BaseReader:
        def read(self, text, context=None):
            return Reading(
                frozenset({"eus_exam", "eus_fna"}), flagged=frozenset({"eus_fna"})
            )

    source = tmp_path / "example.jsonl"
    source.write_text(
        json.dumps(
            {
                "id": "1",
                "context": "eus",
                "style": "bar",
                "text": "example",
                "gold_actions": ["eus_fna"],
                "distractors": [],
                "phrases": [{"action_id": "eus_fna", "alias_overlap": True}],
            }
        )
    )
    golden = tmp_path / "golden.json"
    golden.write_text(
        json.dumps(
            {
                "cases": [
                    {
                        "context": "eus",
                        "text": "example",
                        "actions": [
                            {"action_id": "eus_exam"},
                            {"action_id": "eus_fna"},
                        ],
                    }
                ]
            }
        )
    )
    report = score(source, BaseReader(), golden, bases={"eus_fna": "eus_exam"})
    assert "without base-action normalization" in report.headline()
    for mode in ("With type", "Without type"):
        coded = report.runs["As coded", mode]
        assert coded.raw_matches == 0
        assert coded.total.exact == coded.total.precision == coded.total.recall == 1
        assert coded.golden.exact == 1
        assert coded.returned == coded.support == {"eus_fna": 1}
        assert not coded.confusions
        aware = report.runs["Flag-aware", mode]
        assert aware.golden.exact == aware.total.exact == 0
        assert aware.confusions == {("eus_fna", "eus_exam"): 1}
        assert aware.returned == {"eus_exam": 1}
