"""The test pass uses only frozen choices. All notes and readings here are synthetic."""

import json

import pytest

from giwrvu.extract.benchmark import BenchmarkError
from giwrvu.extract.reader import Reading
from giwrvu.ml.final import final, requests
from giwrvu.ml.stage_a import MODES
from giwrvu.ml.sweep import SMALL, Run, initial, plan
from giwrvu.reports.sweep import Comparison, choose


def test_test_access_requires_final_selection_first(tmp_path):
    with pytest.raises(BenchmarkError, match="stage D"):
        final(tmp_path, None, None, {})


def test_test_allocations_share_ids_and_never_score_rejected_rates():
    full = list(range(5000))
    sample = full[::5]
    for stage, typed, blind in [
        ("A", full, sample),
        ("B", sample, None),
        ("C", full, None),
        ("D", full, full),
    ]:
        tasks = requests(stage, full, sample)
        assert tasks["with_type"] == typed and tasks.get("without_type") == blind
    assert len(plan("B")) == 8


def test_decision_excludes_worse_golden_and_distractors_before_size_and_speed():
    choices = [
        ("large", 0.755, 4, 0.3, []),
        ("small", 0.745, 1, 0.2, []),
        ("slower", 0.75, 1, 0.8, []),
        ("low", 0.74, 0, 0.01, []),
        ("excluded", 0.9, 0, 0.01, ["history"]),
        ("miss", 0.96, 0, 0.01, ["golden"]),
    ]
    assert choose(choices) == "small"


def answer(*ids):
    return json.dumps({"done": ids, "not_done": [], "history": [], "planned": []})


def test_final_report_reuses_m6a_with_matched_samples_agreements_and_examples():
    rows = [
        {
            "id": str(i),
            "style": "short",
            "text": f"row {i}",
            "context": "ctx",
            "gold_actions": ["hit"],
            "history_actions": ["old"],
            "not_done_actions": [],
            "planned_actions": [],
            "phrases": [{"action_id": "hit", "alias_overlap": False}],
            "distractors": ["history"],
        }
        for i in range(5)
    ]
    gold = [
        {
            "id": "gold",
            "actions": [{"action_id": "hit"}],
            "text": "gold",
            "context": "ctx",
        }
    ]
    right = Reading(frozenset({"hit"}))
    wrong = Reading(frozenset(), leftovers=True, any_flags=True)
    flagged = Reading(frozenset({"hit"}), any_flags=True)
    matcher = {
        m: dict(
            zip(
                ["0", "1", "2", "3", "4", "gold"],
                [wrong, right, flagged, right, wrong, right],
                strict=True,
            )
        )
        for m in MODES
    }
    report = Comparison(rows, rows[:2], gold, {"hit", "old", "base"}, {"hit": "base"})
    report.baseline("matcher", matcher, 0.5)
    report.baseline("tfidf 50000", matcher, 1)
    trials = [("B", r) for r in plan("B") if r.name == SMALL] + [
        ("D", Run(SMALL, 50000))
    ]
    for stage, run in trials:
        state = initial(run, "x")
        for m, items in requests(stage, rows, rows[:2]).items():
            state["answers"][m] = {r["id"]: answer("hit", "base") for r in items + gold}
            state["answers"][m]["1"] = answer("old")
            if stage == "D":
                state["answers"][m]["4"] = "invalid"
        state.update(predict_seconds=2.5, seconds=3)
        report.add(stage, run, state)
    assert report.results["qwen35_08b_ft5k", "with_type"].total.cases == 2
    assert (
        report.results["matcher_then_qwen35_08b_ft50k", "with_type"].total.matches == 4
    )
    assert (
        report.results["matcher_plus_qwen35_08b_ft50k", "with_type"].total.matches == 4
    )
    assert report.agreement["with_type"].same == 3
    assert report.clear["with_type"].cases == 1
    assert "history" in report.exclusions("qwen35_08b_ft5k")
    text = report.markdown([], {"count": 100, "seconds": 12, "raw": 3, "parsed": 1})
    for word in (
        "provisional until",
        "alias_overlap",
        "history",
        "4-bit",
        "long prompt",
        "row 0",
        "row 1",
        "Invalid",
        "0.120",
    ):
        assert word in text
    assert "row 2" not in text


def test_cpu_check_compares_raw_and_parsed_and_resumes(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from giwrvu.ml import export

    run = Run(SMALL, 50000)
    state = {
        "signature": "sig",
        "answers": {"with_type": {"one": answer("a"), "two": answer("a")}},
    }
    rows = [{"id": i, "text": i, "context": "ctx"} for i in ("one", "two")]
    prompts = SimpleNamespace(ids={"a", "b"}, render=lambda t, c, long: t)
    monkeypatch.setattr(export, "cpu_model", lambda *args: (None, None))
    monkeypatch.setattr(export, "encode", lambda tokenizer, texts: texts)
    outputs = iter([" " + answer("a"), answer("b")])
    monkeypatch.setattr(export, "generate", lambda *args: [next(outputs)])
    saved = export.cpu_check(tmp_path, run, state, rows, prompts)
    assert saved["raw"] == 2 and saved["parsed"] == 1
    assert export.cpu_check(tmp_path, run, state, rows, prompts) == saved


def test_locked_test_plan_uses_six_zeros_eight_B_three_C_and_one_D(
    tmp_path, monkeypatch
):
    from giwrvu.ml import final as scoring
    from giwrvu.ml.language import CANDIDATES
    from giwrvu.ml.stage_a import save
    from giwrvu.ml.sweep import digest, frozen, output, run_stage

    valid = [{"id": f"val-{i}"} for i in range(1000)]
    monkeypatch.setattr(scoring, "validation", lambda root: valid)
    monkeypatch.setattr(scoring, "signature_for", lambda *args: "stage-a")
    for name in CANDIDATES:
        save(
            output(tmp_path, "stage-a", name),
            {"versions": {}, "complete": True, "signature": "stage-a"},
        )

    def done(run, state, save):
        count = 100 if run.rate == 0.0002 else 200
        state["metrics"] = {m: {"exact": count} for m in MODES}
        state["complete"] = True
        save()

    prior = ()
    for stage in "BCD":
        run_stage(
            tmp_path,
            stage,
            plan(stage, prior),
            "in",
            done,
            sample=digest([valid[:500], {}]),
        )
        prior = frozen(tmp_path, stage)
    readers, timings = scoring.locked(tmp_path, None, {})
    assert len(timings) == 21
    assert [s for s, r, state in readers] == list("A" * 6 + "B" * 8 + "C" * 3 + "D")
    assert {r.rate for s, r, state in readers if s == "C"} == {0.0001}
