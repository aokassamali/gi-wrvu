"""The local comparison consumes only the specified log and reviewed worksheet."""

import csv
import json
import shutil
from pathlib import Path

import pytest

from giwrvu.catalog import load_catalog
from giwrvu.cli import main
from giwrvu.extract.benchmark import BenchmarkError
from giwrvu.extract.reader import Reading
from giwrvu.reports import comparison_v21 as comparison
from giwrvu.reports import real_notes as review
from giwrvu.reports.review_sheet import HEADERS


def test_four_roles_and_invalid_are_separate():
    words = {"blue", "yellow", "pink", "green"}
    raw = json.dumps(
        {
            "done": sorted(words),
            "history": ["yellow"],
            "not_done": ["pink"],
            "planned": ["green"],
        }
    )
    result = comparison.decode(raw, words, lambda ids, c: ids, "egd")
    assert result.actions == {"blue"}
    assert (
        result.history == {"yellow"}
        and result.not_done == {"pink"}
        and result.planned == {"green"}
    )
    assert comparison.decode("", words, lambda ids, c: ids, "egd").abstained


def fake_log(tmp_path):
    shutil.copytree(Path("sample/catalog"), tmp_path / "catalog")
    private = tmp_path / "private"
    folder = private / "review"
    folder.mkdir(parents=True)
    (private / "data").mkdir()
    shutil.copy("sample/settings.example.toml", private / "data/settings.toml")
    (private / "data/case_text.csv").write_text(
        "sheet,year,text\nColonoscopy,2025,piece 12345\nColonoscopy,,square\n"
    )
    with (folder / "review_sheet_12_17.csv").open("w") as file:
        writer = csv.writer(file)
        writer.writerow(HEADERS)
        writer.writerow([1, "Colonoscopy", "piece [code]", "", "Y", "", ""])
    (folder / "review_gold_overrides.csv").write_text(
        "row_id,use_for_scoring,gold_text_actions,category\n"
    )
    (folder / "real_notes_predictions.csv").write_text(
        "row_id,reader,predicted_done\n1,matcher_displayed,piece\n"
    )
    return folder


@pytest.mark.parametrize(
    "reader,subdir",
    [(comparison.READER, "m6b5"), ("qwen35_4b_v21_ft20k_long", "m6b6")],
)
def test_export_uses_the_original_rows_and_masked_sheet_no_text(
    tmp_path, capsys, reader, subdir
):
    folder = fake_log(tmp_path)
    catalog = load_catalog(tmp_path / "catalog")

    def predict(rows):
        assert len(rows) == 3
        assert {r["context"] for r in rows} == {"colon"}
        return {
            r["id"]: Reading(frozenset({"piece"} if "[code]" in r["text"] else ()))
            for r in rows
        }

    other = folder / ("m6b5" if subdir == "m6b6" else "m6b6")
    other.mkdir()
    prior = other / "full_log_predictions.csv"
    prior.write_bytes(b"frozen")
    comparison.export(tmp_path, catalog, predict, reader=reader)
    assert prior.read_bytes() == b"frozen"
    dest = folder / subdir
    path = dest / "full_log_predictions.csv"
    assert path.stat().st_mode & 0o777 == 0o600
    rows = list(review._rows(path))
    assert len(rows) == 2 and list(rows[0]) == comparison.LOG_FIELDS
    assert [r["reviewed"] for r in rows] == ["yes", "no"]
    assert rows[0]["pilot_done"] == ""
    argv = ["bench", "real-notes", "--reader", reader, "--saved"]
    assert main(argv, root=tmp_path) == 0
    out = capsys.readouterr().out
    assert "Overall  1/1" in out
    for text in [out, *(p.read_text() for p in dest.iterdir())]:
        assert "12345" not in text and "[code]" not in text and "square" not in text
    assert main([*argv, "--before"], root=tmp_path) == 1


def test_agreement_uses_new_matcher_and_dev_requires_unreviewed_old_disagreements():
    old = [
        {
            "log_row": "1",
            "sheet": "EGD",
            "reviewed": "no",
            "agree": "no",
            "matcher_done": "blue",
            "pilot_done": "red",
        }
    ]
    current = [{**old[0], "matcher_done": "red", "pilot_done": "green"}]
    labels = [{"log_row": "1", "gold_done": "red", "right_reader": "pilot"}]
    result = comparison.compare_logs(old, current, labels)
    assert result.changes == 1
    assert result.agreements["All"] == (1, 1, 0)
    assert result.dev["pilot"] == (1, 1, 1, 0)
    with pytest.raises(BenchmarkError):
        comparison.compare_logs(old, current, labels * 2)
    old[0]["reviewed"] = current[0]["reviewed"] = "yes"
    with pytest.raises(BenchmarkError):
        comparison.compare_logs(old, current, labels)


@pytest.mark.parametrize("cycle", ["v21", "v21-4b"])
def test_download_requires_receipt_and_verified_adapter_and_result(tmp_path, cycle):
    from scripts.m6b5 import downloaded
    from scripts.runpod import common

    digest = "b" * 64
    (job,) = common.plan(cycle)
    blobs = {name: name.encode() for name in common.artifacts(job) | {"report.md"}}
    info = {
        "manifest": digest,
        "jobs": {job.key: "finished"},
        "status": "complete",
        "files": {name: common.sha(data) for name, data in blobs.items()},
    }
    raw = json.dumps(info, sort_keys=True).encode()
    receipt = common.sha(raw)
    results = tmp_path / "bench/out/m6b2/runpod" / cycle / "results" / digest / receipt
    models = tmp_path / "private/models/m6b2/runpod" / digest / receipt
    for name, data in blobs.items():
        out = (models if Path(name).name.startswith("adapter_") else results) / name
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(data)
    with pytest.raises(ValueError):
        downloaded(tmp_path, digest, cycle)
    (results / "verified.json").write_bytes(raw)
    assert downloaded(tmp_path, digest, cycle) == (
        models / job.key,
        results / job.key / "record.json",
    )
    for where, name in [
        (models, "adapter_model.safetensors"),
        (results, "record.json"),
    ]:
        file = where / job.key / name
        data = file.read_bytes()
        file.write_bytes(b"changed")
        with pytest.raises(ValueError):
            downloaded(tmp_path, digest, cycle)
        file.write_bytes(data)


def test_comparison_headlines_distinguish_dev_checks_and_accuracy():
    from collections import Counter

    from giwrvu.reports.benchmark_v2 import Validation
    from scripts.m6b5 import report_rows

    matcher = Validation()
    v = {
        "gold_actions": ["piece"],
        "style": "exam_only",
        "history_actions": ["other"],
        "not_done_actions": [],
        "planned_actions": [],
        "phrases": [],
    }
    for mode in matcher.modes:
        matcher.add(mode, v, {"piece"})
    counts = {
        "Overall": Counter({True: 1}),
        "Confirmed": Counter({True: 1}),
        "Overrides": Counter(),
    }
    reviews = [(counts, counts, Counter({(True, True, True): 1}))] * 3
    logs = comparison.Comparison(1, 0, {"All": (2, 1, 0)}, {"All": (1, 1, 0, 1)})
    rows = {k: v for k, *v in report_rows([matcher] * 3, reviews, logs)}
    assert rows["Full log · All"][0] == "—"
    assert "1/2" in rows["Full log · All"][1]
    assert "1/1" in rows["Assistant labels · All"][2]
    assert "1/1" in rows["Reviewed · Overall"][0]


@pytest.mark.parametrize("cycle,subdir", [("v21", "m6b5"), ("v21-4b", "m6b6")])
def test_local_inference_uses_only_the_received_adapter_and_current_prompts(
    tmp_path, monkeypatch, capsys, cycle, subdir
):
    from dataclasses import asdict
    from types import SimpleNamespace

    from giwrvu.ml import pilot_v2
    from scripts import m6b5
    from scripts.runpod import common

    folder = fake_log(tmp_path)
    cat = load_catalog(tmp_path / "catalog")
    (job,) = common.plan(cycle)
    model = tmp_path / "verified"
    prompts = SimpleNamespace(ids=cat.actions.keys())
    monkeypatch.setattr(pilot_v2, "inputs", lambda *_: (None, prompts, None))

    def generate(root, prompt, by_mode, state, write, *, run):
        assert root == tmp_path and prompt is prompts
        assert run.key == job.key and run.adapter(root) == model
        assert run.long and run.quantized == (cycle == "v21-4b")
        assert set(by_mode) == {"with_type"}
        for row in by_mode["with_type"]:
            assert set(row) == {"id", "text", "context"}
            print(row["text"])
            state["answers"]["with_type"][row["id"]] = "invalid reply"
        state["seconds"] = 1.5
        write()

    monkeypatch.setattr(pilot_v2, "_generate", generate)
    m6b5.infer(tmp_path, cat, model, {"run": asdict(job)})
    out = capsys.readouterr().out
    assert "Local inference 3/3 · 1.5 s" in out and "100.0%" in out and "█" in out
    assert "12345" not in out and "square" not in out and "invalid reply" not in out
    assert (
        "invalid reply"
        not in (folder / subdir / "full_log_predictions.csv").read_text()
    )
    assert comparison.saved_review(tmp_path, job.key, cat) == {"1": None}


def test_saved_pod_aggregates_have_pilot_denominators_and_survive_json_round_trip():
    from scripts.m6b5 import pod_validation

    groups = {
        "Overall": {
            "total": 1,
            "exact": 1,
            "coded": 0,
            "opportunities": {"history": 1},
            "errors": {"history": 0},
        }
    }
    result = pod_validation(
        {"metrics": {key: {"groups": groups} for key in ("with_type", "without_type")}}
    )
    assert list(result.modes) == ["With type", "Without type"]
    for mode in result.modes.values():
        assert mode["Overall"].total == 1 and mode["Overall"].errors["history"] == 0


def test_four_reader_table_compares_identical_rows_and_counts_invalid_answers():
    from collections import Counter

    from giwrvu.reports.benchmark_v2 import Validation
    from scripts.m6b5 import report_rows

    old = [
        {
            "log_row": str(i),
            "sheet": "EGD",
            "reviewed": "no",
            "agree": "no",
            "matcher_done": "red",
            "pilot_done": "blue",
        }
        for i in (1, 2)
    ]
    small = [dict(row, matcher_done="green", pilot_done="blue") for row in old]
    large = [dict(row, pilot_done="green") for row in small]
    labels = [{"log_row": "1", "right_reader": "matcher", "gold_done": "green"}]
    logs = comparison.compare_logs(old, small, labels, extra=[(large, ["2"])])
    assert logs.agreements["EGD"] == (2, 0, 0, 1)
    assert logs.dev["All"] == (1, 1, 0, 0, 1)
    assert logs.dev["matcher"] == logs.dev["All"]
    v = Validation()
    for mode in v.modes:
        v.add(
            mode,
            {
                "gold_actions": ["p"],
                "style": "exam_only",
                "history_actions": [],
                "not_done_actions": [],
                "planned_actions": [],
                "phrases": [],
            },
            {"p"},
        )
    totals = {key: Counter({True: 1}) for key in ("Overall", "Confirmed", "Overrides")}
    reviews = [(totals, totals, Counter({(True, True, True): 1}))] * 4
    table = {k: row for k, *row in report_rows([v] * 4, reviews, logs)}
    assert all(len(row) == 4 for row in table.values())
    assert "1/2" in table["Full log · EGD"][3]
    assert "1/1" in table["Assistant labels · All"][3]
    for key in ("log_row", "sheet", "reviewed", "matcher_done", "matcher_history"):
        bad = [dict(large[0], **{key: "changed"}), large[1]]
        with pytest.raises(BenchmarkError):
            comparison.compare_logs(old, small, labels, extra=[(bad, [])])


def test_differences_cover_all_display_groups_and_both_review_directions():
    from scripts.m6b8 import differences

    old = {
        str(i): {key: [] for key in ("done", "history", "not_done", "planned")}
        for i in (1, 2, 3, 10)
    }
    new = {
        **old,
        "1": dict(old["1"], history=["blue"]),
        "10": dict(old["10"], done=["green"]),
    }
    changes = differences(old, new, {"1": False, "10": True}, {"1": True, "10": False})
    assert changes == {"reading": [1, 10], "done": [10], "gained": [1], "lost": [10]}
    with pytest.raises(ValueError):
        differences(old, {}, {}, {})
