"""Validation reporting must keep the two answers aligned even for repeated notes."""

import json

from giwrvu.ml.stage_a import MODES
from giwrvu.reports.stage_a import render, score_answers


def test_stage_a_uses_ids_and_counts_invalid_empty_and_unknown_separately():
    rows = [
        {
            "id": f"val-{i}",
            "text": "same",
            "style": "bar",
            "context": "colon",
            "gold_actions": ["piece"],
            "history_actions": ["extra"],
            "distractors": ["history"],
            "phrases": [{"action_id": "piece", "alias_overlap": False}],
        }
        for i in range(4)
    ]

    def answer(*ids):
        return json.dumps({"done": ids, "history": [], "not_done": [], "planned": []})

    raw = [answer("piece", "base", "absent"), answer("extra"), answer(), "invalid"]
    state = {
        "reader": "toy_zero",
        "quantized": False,
        "seconds": 1.234,
        "peak_mib": 120,
        "batches": {m: [4] for m in MODES},
        "retries": [],
        "answers": {
            m: {r["id"]: v for r, v in zip(rows, raw, strict=True)} for m in MODES
        },
    }
    report, counts = score_answers(
        rows, state, {"piece": "base"}, {"piece", "extra", "base"}
    )
    run = report.runs["As coded", "With type"]
    assert run.total.matches == 1 and run.total.abstained == 1
    assert run.groups["alias_overlap", "none"].cases == 4
    assert run.errors["history"] == 1
    assert counts["With type"] == (1, 1, 1)
    text = render({"toy_zero": report}, {"toy_zero": counts}, [state], ["second_zero"])
    assert "validation" in text.lower() and "no winner" in text.lower()
    assert "toy_zero" in text and "second_zero" in text
    assert "25.00% (1/4)" in text and "120" in text
    assert "Invalid" in text and "Unknown" in text
    assert "same" not in text


def test_stage_a_always_refuses_short_or_mixed_ids(tmp_path):
    import pytest

    from giwrvu.extract.benchmark import BenchmarkError
    from giwrvu.ml.stage_a import validation

    folder = tmp_path / "bench/out"
    folder.mkdir(parents=True)
    (folder / "val.jsonl").write_text('{"id": "val-1"}\n' * 2000)
    with pytest.raises(BenchmarkError):
        validation(tmp_path)


def test_validation_report_includes_only_completed_5k_stages(tmp_path):
    import pytest

    from giwrvu.extract.benchmark import BenchmarkError
    from giwrvu.ml import sweep
    from giwrvu.reports.prompts import validation_sections

    rows = [
        {
            "id": "val-1",
            "text": "toy",
            "context": "colon",
            "style": "bar",
            "gold_actions": ["piece"],
            "phrases": [{"action_id": "piece", "alias_overlap": False}],
            "distractors": [],
        }
    ]
    sample = sweep.digest([rows, {}])

    def sections():
        return validation_sections(tmp_path, rows, {"piece"}, {})

    def fake(run, state, write):
        if run == sweep.plan("B")[0]:
            state.update(micro=8, accumulation_steps=1)
        hit = run.long or run.variant == "nf4"
        raw = json.dumps(
            {
                "done": ["piece"] if hit else [],
                "history": [],
                "not_done": [],
                "planned": [],
            }
        )
        state.update(
            trained=True,
            complete=True,
            train_seconds=2,
            answers={m: {"val-1": raw} for m in MODES},
            metrics={m: {"exact": int(hit), "cases": 1} for m in MODES},
        )
        write()

    assert not sections()
    sweep.run_stage(tmp_path, "B", sweep.plan("B"), "inputs", fake, sample=sample)
    stage_b = sections()
    assert list(stage_b) == ["B"]
    assert all(r.key in stage_b["B"] for r in sweep.plan("B"))
    assert "8 × 1" in stage_b["B"]
    sweep.run_stage(tmp_path, "B2", sweep.plan("B2"), "inputs", fake, sample=sample)
    before = {p: p.read_bytes() for p in tmp_path.rglob("*.json")}
    combined = sections()
    assert list(combined) == ["B", "B2"]
    assert combined["B"] == stage_b["B"]
    assert all(r.key in combined["B2"] for r in sweep.plan("B2"))
    assert "qwen35_08b_ft5k_feed2" in combined["B2"]
    assert "100.00% (1/1)" in combined["B2"]
    assert "Stage C finalists" in combined["B2"]
    assert "| Qwen3.5-0.8B | 0.00% | 100.00% | +100.0 |" in combined["B2"]
    assert "Superseded" in combined["B2"]
    assert before == {p: p.read_bytes() for p in tmp_path.rglob("*.json")}

    report, _ = score_answers(
        rows, {"answers": {m: {"val-1": "invalid"} for m in MODES}}, {}, {"piece"}
    )
    text = render({"toy_zero": report}, {}, [], [], stages=combined)
    assert "Stages A, B and B2" in text and "validation only" in text
    assert "## Stage A" in text and "## Stage B " in text and "## Stage B2 " in text
    assert "- B ·" not in text and "No winner" in text

    path = sweep.output(tmp_path, "B2", sweep.plan("B2")[0].key)
    state = json.loads(path.read_text())
    state["answers"]["with_type"]["val-1"] = "invalid"
    path.write_text(json.dumps(state))
    with pytest.raises(BenchmarkError, match="exact counts"):
        sections()
