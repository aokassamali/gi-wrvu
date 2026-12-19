"""Synthetic inputs only. Never start an optimizer or open a real model."""

import hashlib
import json

import pytest

from giwrvu.extract.benchmark import BenchmarkError
from giwrvu.ml import pilot_v2


def test_one_isolated_fit(tmp_path):
    run = pilot_v2.RUN
    assert (run.name, run.size, run.rate) == ("qwen35_08b", 5000, 0.0002)
    assert run.long and not run.quantized
    assert run.adapter(tmp_path).is_relative_to(tmp_path / "private/models/m6b4")
    assert run.key == "qwen35_08b_v2_ft5k_long"


def test_frozen_inputs_check_content_count_and_split(tmp_path):
    row = {"bench_version": 2, "id": "train-000001"}
    path = tmp_path / "train-1.jsonl"
    path.write_text(json.dumps(row))
    meta = {
        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "sealed": False,
        "rows": 1,
    }
    assert pilot_v2.frozen_rows(path, meta, "train", 1) == [row]
    for change in ({"sealed": True}, {"rows": 2}, {"sha256": "changed"}):
        with pytest.raises(BenchmarkError):
            pilot_v2.frozen_rows(path, meta | change, "train", 1)
    with pytest.raises(BenchmarkError):
        pilot_v2.frozen_rows(path, meta, "val", 1)
    path.write_text("changed")
    with pytest.raises(BenchmarkError):
        pilot_v2.frozen_rows(path, meta, "train", 1)


def test_pilot_uses_displayed_done_and_same_v2_denominators(tmp_path):
    from pathlib import Path

    from giwrvu.catalog import load_catalog

    catalog = load_catalog(Path("sample/catalog"))
    (tmp_path / "bench").mkdir()
    (tmp_path / "bench/action_sets.csv").write_text("context,actions\ncolon,piece\n")
    row = {
        "id": "val-1",
        "context": "colon",
        "style": "bare",
        "phrases": [{"role": "gold", "alias_overlap": True}],
        "gold_actions": ["piece"],
        "history_actions": ["stamp"],
        "planned_actions": ["patch"],
        "not_done_actions": ["combine"],
    }
    other = dict(
        row,
        id="val-2",
        style="exam_only",
        phrases=[],
        gold_actions=["colon_diagnostic"],
        confusable_with="piece",
    )
    answer = json.dumps(
        {
            "done": ["colon_diagnostic", "piece", "stamp", "combine", "patch"],
            "history": ["stamp"],
            "not_done": ["combine"],
            "planned": ["patch"],
        }
    )
    answers = {
        "with_type": {"val-1": answer, "val-2": answer},
        "without_type": {"val-2": answer},
    }
    result = pilot_v2.report(tmp_path, catalog, [row, other], answers)
    typed = result.modes["With type"]
    assert typed["Overall"].total == 2 and typed["Overall"].exact == 1
    assert typed["bare"].exact == typed["alias_overlap all"].exact == 1
    assert typed["alias_overlap none"].exact == 0
    for key in ("history", "not_done", "planned"):
        assert typed["Overall"].errors[key] == 0
    assert typed["Overall"].errors["diagnosis read as a procedure"] == 1
    assert typed["Overall"].errors["named confusable procedure"] == 1
    assert result.modes["Without type"]["Overall"].total == 1
    assert "As coded" not in result.markdown()
    assert "alias_overlap all" in result.markdown()


def test_pilot_declines_every_other_split_before_opening_it(tmp_path):
    with pytest.raises(BenchmarkError, match="val-500"):
        pilot_v2.validate(tmp_path, None, tmp_path / "bench/out/v2/other.jsonl")


def test_real_notes_uses_scored_rows_in_memory_only(tmp_path, monkeypatch, capsys):
    import csv
    import shutil

    from giwrvu.cli import main
    from giwrvu.reports.review_sheet import HEADERS

    shutil.copytree("sample/catalog", tmp_path / "catalog")
    review = tmp_path / "private/review"
    review.mkdir(parents=True)
    with (review / "review_sheet_12_17.csv").open("w") as file:
        writer = csv.writer(file)
        writer.writerow(HEADERS)
        writer.writerow([1, "Colonoscopy", "piece", "", "Y", "", ""])
        writer.writerow([2, "Colonoscopy", "square", "", "?", "", ""])
    (review / "review_gold_overrides.csv").write_text(
        "row_id,use_for_scoring,gold_text_actions,category\n2,no,,uncertain\n"
    )
    (review / "real_notes_predictions.csv").write_text(
        "row_id,reader,predicted_done\n1,matcher_displayed,piece\n"
    )
    before = set(tmp_path.rglob("*"))

    def local_only(root, catalog, rows):
        assert rows == [{"id": "1", "context": "colon", "text": "piece"}]
        return {"1": {"piece"}}

    monkeypatch.setattr(pilot_v2, "reviewed", local_only)
    argv = ["bench", "real-notes", "--reader", pilot_v2.RUN.key]
    assert main(argv, root=tmp_path) == 0
    out = capsys.readouterr().out
    assert "Overall  1/1" in out and "piece" not in out and "square" not in out
    assert before == set(tmp_path.rglob("*"))
    assert main([*argv, "--before"], root=tmp_path) == 1


def test_invalid_output_is_not_a_correct_empty_done_set(tmp_path):
    from pathlib import Path

    from giwrvu.catalog import load_catalog

    row = {
        "id": "val-1",
        "context": "colon",
        "style": "exam_aborted",
        "phrases": [],
        "gold_actions": [],
        "history_actions": [],
        "planned_actions": [],
        "not_done_actions": ["colon_diagnostic"],
    }
    empty = json.dumps(
        {"done": [], "history": [], "planned": [], "not_done": ["colon_diagnostic"]}
    )
    answers = {"with_type": {"val-1": "{"}, "without_type": {"val-1": empty}}
    result = pilot_v2.report(
        tmp_path, load_catalog(Path("sample/catalog")), [row], answers
    )
    assert result.modes["With type"]["Overall"].exact == 0
    assert result.modes["Without type"]["Overall"].exact == 1


def test_review_batch_is_typed_and_never_saves_replies(monkeypatch, tmp_path, capsys):
    from types import SimpleNamespace

    prompts = SimpleNamespace(ids={"piece", "stamp"})
    monkeypatch.setattr(pilot_v2, "inputs", lambda root, catalog: ({}, prompts, {}))
    monkeypatch.setattr(pilot_v2, "_trained", lambda root, config: "hash")
    rows = [{"id": "1", "text": "toy", "context": "colon"}]

    def generate(root, template, by_mode, state, checkpoint, *, run):
        assert run is pilot_v2.RUN
        assert by_mode == {"with_type": rows}
        assert template is prompts
        print("batch progress")
        state["answers"]["with_type"]["1"] = json.dumps(
            {
                "done": ["piece", "stamp"],
                "history": ["stamp"],
                "not_done": [],
                "planned": [],
            }
        )
        checkpoint()

    monkeypatch.setattr(pilot_v2, "_generate", generate)
    assert pilot_v2.reviewed(tmp_path, None, rows) == {"1": {"piece"}}
    assert not capsys.readouterr().out
    assert not list(tmp_path.iterdir())


def test_bench_defaults_to_matcher_and_requires_explicit_legacy_models():
    import argparse

    from giwrvu.bench import add_bench
    from giwrvu.reports.benchmark_v2 import PILOT_READER

    parser = argparse.ArgumentParser()
    add_bench(parser.add_subparsers())
    assert parser.parse_args(["bench", "real-notes"]).reader == "matcher"
    for op in ("zero", "pilot-v2"):
        with pytest.raises(SystemExit):
            parser.parse_args(["bench", op])
    assert (
        parser.parse_args(["bench", "pilot-v2", "--reader", PILOT_READER]).reader
        == PILOT_READER
    )
    assert parser.parse_args(["bench", "zero", "--models", "qwen35_4b"]).models == [
        "qwen35_4b"
    ]


def test_no_implicit_small_adapter_or_training_queue(monkeypatch):
    import inspect
    import sys

    from giwrvu.ml.pilot_v2 import _generate
    from giwrvu.reports.comparison_v21 import export
    from scripts import m6b5
    from scripts.runpod import bundle, control

    for f, key in (
        (_generate, "run"),
        (export, "reader"),
        (m6b5.downloaded, "cycle"),
        (m6b5.verified, "cycle"),
        (bundle.prepare, "cycle"),
    ):
        assert inspect.signature(f).parameters[key].default is inspect.Parameter.empty
    monkeypatch.setattr(sys, "argv", ["control", "prepare"])
    monkeypatch.setattr(bundle, "prepare", lambda *_: pytest.fail("No implicit queue"))
    with pytest.raises(SystemExit):
        control.main()
