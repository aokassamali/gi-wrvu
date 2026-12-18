"""Exercise the v2 bank with invented notes from the supplied examples."""

import json
from io import StringIO
from pathlib import Path

import pytest

from giwrvu.catalog import load_catalog
from giwrvu.extract.benchmark import BenchmarkError, _held_out, _words
from giwrvu.extract.benchmark_v2 import COLUMNS, RATES, STYLES, build_v2
from giwrvu.extract.phrases import BASE
from giwrvu.reports.benchmark_v2 import validate


@pytest.fixture
def bank(tmp_path):
    import shutil

    for path in Path("bench").glob("*.csv"):
        if path.name != "phrases_train.csv":
            shutil.copy(path, tmp_path)
    (tmp_path / "phrases_train.csv").write_text("action_id,context,phrase\n")
    return tmp_path


def notes(bank, n=600, **kwargs):
    f = StringIO()
    build_v2(
        bank, load_catalog(), f, split="val", n=n, seed=7, probabilities=RATES, **kwargs
    )
    return list(map(json.loads, f.getvalue().splitlines()))


def test_composition_and_roles(bank):
    rows = notes(bank)
    assert rows[:5] == notes(bank, 5)
    assert {row["style"] for row in rows} == {
        s for choices in STYLES for s in choices
    } | {"exam_aborted"}
    for row in rows:
        gold = set(row["gold_actions"])
        assert row["labels"]["done"] == row["gold_actions"]
        for key in ("planned", "history", "not_done"):
            assert not gold.intersection(row[key + "_actions"])
        if row["style"] == "exam_aborted":
            assert not gold and row["not_done_actions"] == [BASE[row["context"]]]
        if row["style"].startswith(("exam_only", "surveil")):
            assert gold == {BASE[row["context"]]}
        if row["style"].startswith("sp_done"):
            assert gold and "sp_marker" not in row["distractors"]
        if row["style"] == "ercp_log":
            assert gold <= COLUMNS.keys()
        if row["style"] == "paired":
            assert len(gold) == 1
    test = _held_out(Path("bench"))
    assert not any(k in _words(r["text"]) for r in rows for k in test)


def test_convention_switches(bank):
    rows = notes(bank, sp_only="history", keep_exam=False)
    assert any(
        row["style"].startswith("sp_done")
        and row["history_actions"]
        and row["gold_actions"] == [BASE[row["context"]]]
        for row in rows
    )
    assert any(
        row["style"].startswith("exam_only")
        and row["not_done_actions"]
        and not row["gold_actions"]
        for row in rows
    )


def test_validation_only(tmp_path, bank):
    with pytest.raises(BenchmarkError):
        validate(tmp_path / "test.jsonl", load_catalog())
    data = tmp_path / "val.jsonl"
    rows = notes(bank, 100)
    data.write_text("".join(json.dumps(row) + "\n" for row in rows))
    result = validate(data, load_catalog())
    assert result.modes["With type"]["Overall"].total == 100
    assert result.modes["Without type"]["Overall"].total == sum(
        r["style"] not in {"bare", "exam_only_bare"} for r in rows
    )
    for key in (
        "Displayed",
        "As coded",
        "diagnosis read as a procedure",
        "alias_overlap",
        "planned",
        "history",
        "not_done",
    ):
        assert key in result.markdown()
