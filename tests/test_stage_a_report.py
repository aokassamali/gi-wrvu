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
