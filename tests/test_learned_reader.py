"""The ordinary test suite uses a synthetic matcher and does not need ML packages."""

import subprocess
import sys
from pathlib import Path

import pytest

from giwrvu.catalog import load_catalog
from giwrvu.extract.reader import MatcherPlus, MatcherReader, MatcherThen, Reading

ROOT = Path(__file__).resolve().parents[1]


def test_app_imports_without_learning_dependencies():
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            """
import sys
class Block:
    def find_spec(self, fullname, path, target=None):
        if fullname.split('.')[0] in ('sklearn','scipy','numpy','joblib','threadpoolctl',
                                      'torch','transformers','peft','bitsandbytes','fla','einops',
                                      'huggingface_hub','accelerate'):
            raise AssertionError(fullname)
sys.meta_path.insert(0, Block())
import giwrvu.cli
import giwrvu.web.app
import giwrvu.ml.sweep
import giwrvu.ml.final
""",
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr


class Other:
    def __init__(self):
        self.calls = []

    def read(self, text, context=None):
        self.calls.append((text, context))
        return Reading(frozenset({"alternative"}))


@pytest.mark.parametrize("combine", [MatcherThen, MatcherPlus])
def test_cascade_keeps_clean_flagged_and_history_only_readings(combine):
    matcher = MatcherReader(load_catalog(ROOT / "sample/catalog"))
    other = Other()
    combined = combine(matcher, other)
    for text in (
        "token",
        "double token",
        "prior triangle | token",
        "attempted token",
        "triangl",
        "token 6 mm",
        "reason | token",
        "token | noise",
    ):
        assert combined.read(text, "colon") == matcher.read(text, "colon")
    assert not other.calls
    for text, context in [
        ("unknown", None),
        ("unknown", "colon"),
        ("token unknown", "colon"),
        ("token | unknown", "colon"),
    ]:
        answer = combined.read(text, context)
        expected = {"alternative"}
        if combine == MatcherPlus:
            expected.update(matcher.read(text, context).actions)
        assert answer.actions == expected
        assert other.calls[-1] == (text, context)
    assert len(other.calls) == 4


def test_agreement_normalizes_both_sets_and_counts_each_disagreement():
    from giwrvu.reports.learning import Agreement

    rate = Agreement()
    bases = {"piece": "base"}
    cases = [
        ({"piece"}, {"piece", "base"}, {"piece"}),
        ({"piece"}, {"stamp"}, {"stamp"}),
        ({"piece"}, {"piece"}, {"stamp"}),
        ({"piece"}, {"stamp"}, {"piece"}),
        ({"piece"}, {"stamp"}, {"other"}),
    ]
    for gold, first, second in cases:
        rate.add(gold, first, second, bases)
    assert rate.row() == (5, 2, "40.00%", "50.00%", 3, "33.33%", "33.33%")


def test_agreement_handles_no_disagreements():
    from giwrvu.reports.learning import Agreement

    rate = Agreement()
    rate.add({"piece"}, {"piece"}, {"piece"}, {})
    assert rate.row() == (1, 1, "100.00%", "100.00%", 0, "—", "—")


def test_union_preserves_matcher_categories_and_replacement_uses_whole_reading():
    first = Reading(
        frozenset({"piece", "stamp"}),
        history=frozenset({"past"}),
        not_done=frozenset({"skipped"}),
        planned=frozenset({"later"}),
        abstained=True,
    )
    second = Reading(frozenset({"stamp", "new"}), history=frozenset({"other"}))

    class Fixed:
        def __init__(self, reading):
            self.reading = reading

        def read(self, text, context=None):
            return self.reading

    assert MatcherThen(Fixed(first), Fixed(second)).read("note") == second
    result = MatcherPlus(Fixed(first), Fixed(second)).read("note")
    assert result.actions == {"piece", "stamp", "new"}
    assert (result.history, result.not_done, result.planned) == (
        first.history,
        first.not_done,
        first.planned,
    )
    assert not result.abstained
