"""Feed sizes and prompt selection use synthetic run records and no held-out file."""

import json
from types import SimpleNamespace

import pytest

from giwrvu.extract.benchmark import BenchmarkError
from giwrvu.ml import adapters, sweep
from giwrvu.ml.stage_a import MODES
from giwrvu.ml.sweep import Run, frozen, output, plan, run_stage


def test_b2_order_and_method():
    runs = plan("B2")
    assert [r.name for r in runs] == [
        "minicpm5_1b",
        "minicpm5_2b",
        "gemma4_e2b",
        "qwen35_2b",
        "qwen35_4b",
    ]
    assert all(r.size == 5000 and r.rate == sweep.RATE and r.long for r in runs)
    assert [r.quantized for r in runs] == [False, True, True, True, True]
    assert len({r.key for r in plan("B") + runs}) == 13


@pytest.mark.parametrize("gap, third", [(40, "minicpm5_1b"), (41, "gemma4_e2b")])
def test_one_prompt_per_model_and_four_point_cutoff(gap, third):
    runs = plan("B") + plan("B2")
    # Both prompts of the first model are ahead of the second-best model.
    totals = {
        "qwen35_08b_ft5k_nf4": 1000,
        "qwen35_4b_ft5k_long": 980,
        "qwen35_4b_ft5k": 970,
        "qwen35_08b_ft5k_long": 920,
        "gemma4_e2b_ft5k": 900,
        "minicpm5_1b_ft5k_long": 900 - gap,
    }
    counts = [[v // 2, v - v // 2] for v in (totals.get(r.key, 400) for r in runs)]
    ranked = sweep.select(runs, counts, stage="B2")
    assert len({r.name for r in ranked}) == len(ranked) == 6
    assert [r.name for r in ranked[:3]] == ["qwen35_4b", "qwen35_08b", third]
    assert ranked[0].long and ranked[1].long
    assert [r.name for r in ranked[-2:]] == ["qwen35_2b", "minicpm5_2b"]
    assert not any(r.long for r in ranked[-2:])


def test_long_finalists_keep_prompt_and_get_one_short_comparison():
    winners = plan("B2")[:3]
    trials = plan("C", winners)
    assert len(trials) == 7
    assert all(r.long and r.size == 20000 for r in trials[:6])
    assert len({r.key for r in trials}) == 7
    reference = trials[-1]
    assert not reference.long and reference.name == winners[0].name
    assert reference.rate == sweep.RATE
    scores = [[i, i] for i in range(7)]
    ranked = sweep.select(trials, scores, stage="C")
    assert ranked == [trials[5], trials[3], trials[1]]
    (winner,) = plan("D", ranked)
    assert winner.name == trials[5].name and winner.long
    assert winner.rate == sweep.RATE and winner.size == 50000
    mixed = plan("C", [*winners[:2], Run("qwen35_2b", 5000)])
    assert [r.long for r in mixed] == [True] * 4 + [False] * 2


def test_b2_requires_b_reuses_it_and_resumes_missing_only(tmp_path):
    calls = []

    def fake(run, state, write):
        calls.append(run.key)
        if len(calls) == 10:
            raise RuntimeError("stop once")
        if run in plan("B2"):
            assert state["micro"] == 2
        state.setdefault("micro", 2)
        state.update(
            complete=True,
            metrics={m: {"exact": 399 if run.long else 300} for m in MODES},
        )
        write()

    def stage(name, inputs="same"):
        run_stage(tmp_path, name, plan(name), inputs, fake, sample="fixed")

    with pytest.raises(BenchmarkError, match="stage B"):
        stage("B2")
    assert calls == []
    stage("B")
    orig = {
        p: p.read_bytes()
        for p in output(tmp_path, "B", "selection").parent.glob("*.json")
    }
    with pytest.raises(BenchmarkError, match="changed"):
        stage("B2", "changed")
    with pytest.raises(BenchmarkError, match="Rerun"):
        stage("B2")
    assert not output(tmp_path, "B2", "selection").exists()
    stage("B2")
    stage("B2")
    assert calls == [r.key for r in plan("B") + plan("B2")] + [plan("B2")[1].key]
    assert all(p.read_bytes() == v for p, v in orig.items())
    ranked = frozen(tmp_path, "B2", "fixed")
    assert len(ranked) == 6 and all(r.long for r in ranked)
    manifest = json.loads(output(tmp_path, "B2", "selection").read_text())
    assert manifest["finalists"] == [r.key for r in ranked[:3]]
    assert len(manifest["configurations"]) == 13
    assert all(
        v["micro"] == 2 and v["accumulation_steps"] == 4
        for v in manifest["configurations"].values()
    )
    assert Run(sweep.SMALL, 5000, control="long") in ranked
    assert (
        "stop once"
        in json.loads(output(tmp_path, "B2", plan("B2")[1].key).read_text())[
            "failures"
        ][0]
    )


def test_b2_repairs_wrong_feeds_once_without_overwriting_b(tmp_path):
    original = plan("B")
    calls = []

    def fake(run, state, write):
        if run in original[:2]:
            state["micro"] = 8
            state["accumulation_steps"] = 1
        else:
            assert (state["micro"], state["accumulation_steps"], state["seed"]) == (
                2,
                4,
                7,
            )
        calls.append(run.key)
        state.update(
            complete=True,
            metrics={m: {"exact": 450 if state["micro"] == 8 else 222} for m in MODES},
        )
        write()

    run_stage(tmp_path, "B", original, "inputs", fake)
    calls.clear()
    for _ in range(2):
        states = run_stage(tmp_path, "B2", plan("B2"), "inputs", fake)
    assert calls == [r.key + "_feed2" for r in original[:2]] + [
        r.key for r in plan("B2")
    ]
    assert len(states) == 13 and all(s["micro"] == 2 for s in states.values())
    for r in original[:2]:
        assert json.loads(output(tmp_path, "B", r.key).read_text())["micro"] == 8
    assert len({r.name for r in frozen(tmp_path, "B2")}) == 6
    assert "qwen35_08b_ft5k_feed2" in {r.key for r in frozen(tmp_path, "B2")}


def test_fixed_feed_never_shrinks_or_changes_the_prompt(monkeypatch):
    torch = pytest.importorskip("torch")
    state = sweep.initial(Run(sweep.SMALL, 5000, control="long"), "signature")
    seen = []

    def fail(model, group, pad, denominator):
        seen.append(len(group))
        raise torch.cuda.OutOfMemoryError("too little memory")

    monkeypatch.setattr(adapters, "backward", fail)
    with pytest.raises(torch.cuda.OutOfMemoryError):
        adapters._step(
            None,
            SimpleNamespace(pad_token_id=0),
            [([1], [2])] * 8,
            {},
            SimpleNamespace(zero_grad=lambda **kwargs: None),
            state,
        )
    assert seen == [2]


def test_validation_table_pools_both_modes_and_excludes_control():
    from giwrvu.reports.prompts import validation_table

    def answer(*actions):
        return json.dumps(
            {"done": actions, "history": [], "not_done": [], "planned": []}
        )

    rows = [
        {
            "id": "a",
            "context": "ctx",
            "text": "demo",
            "style": "x",
            "gold_actions": ["hit"],
            "phrases": [{"action_id": "hit", "alias_overlap": False}],
            "history_actions": ["old"],
            "not_done_actions": ["failed"],
            "planned_actions": ["later"],
            "distractors": ["history", "not_done", "planned"],
        }
    ]
    runs = plan("B") + plan("B2")
    states = {}
    for run in runs:
        state = sweep.initial(run, "demo")
        state["answers"] = {
            "with_type": {"a": answer("hit", "base")},
            "without_type": {"a": answer("old", "failed", "later")},
        }
        state["metrics"] = {"with_type": {"exact": 1}, "without_type": {"exact": 0}}
        states[run] = state
    old = runs[0]
    states[Run(old.name, old.size, control="feed2")] = states.pop(old)
    superseded = {old: dict(states[runs[1]], micro=8, accumulation_steps=1)}
    text = validation_table(
        rows,
        states,
        {"hit", "old", "failed", "later", "base"},
        {"hit": "base"},
        superseded=superseded,
    )
    assert text.count("100.00%") == 14
    assert "alias_overlap" in text and "not-done" in text.lower()
    main, extra = text.split("## 4-bit control")
    assert len([l for l in main.splitlines() if l.startswith("| ")]) == 14
    assert main.count("| 2 × 4 |") == 12 and "| Feed × accumulation |" in main
    assert "ft5k_nf4" not in main and "ft5k_nf4" in extra
    assert "## Superseded" in extra and "| 8 × 1 |" in extra
    assert all(r.key in text for r in runs)
    assert "ineligible" in text.lower()
    assert "50.00% (1/2)" in text
    assert "demo" not in text
    assert "one seed" in text and "2 × 4" in text


def test_fixed_runs_keep_the_requested_precision_on_failure(tmp_path, monkeypatch):
    torch = pytest.importorskip("torch")
    run = Run("minicpm5_1b", 5000, control="long")
    state = sweep.initial(run, "sig")
    tries = []

    def fail(root, name, quantized):
        tries.append(quantized)
        raise torch.cuda.OutOfMemoryError("too little memory")

    monkeypatch.setattr(sweep, "timed", lambda state, write: write)
    monkeypatch.setattr(sweep, "load", fail)
    monkeypatch.setattr(torch, "manual_seed", lambda seed: None)
    with pytest.raises(torch.cuda.OutOfMemoryError):
        sweep.fit(tmp_path, run, [], {}, None, {}, state, lambda: None)
    assert tries == [False] and not state["quantized"]


def test_stage_c_requires_the_new_validation_choice(tmp_path, monkeypatch):
    monkeypatch.setattr(sweep, "offline", lambda root: None)
    monkeypatch.setattr(sweep, "Prompts", lambda *args: None)
    monkeypatch.setattr(sweep, "validation", lambda root: [])
    monkeypatch.setattr(sweep, "action_bases", lambda *args: {})
    with pytest.raises(BenchmarkError, match="stage B2"):
        sweep.sweep(tmp_path, None, "C")


def test_overnight_orders_keep_seed_seven_assignments():
    from random import Random

    original = adapters.note_order(5000)
    assert adapters.training_order(5000, 7) == original
    for seed in (8, 11):
        rng = Random(seed)
        expected = original.copy()
        for i in (0, 1):
            slots = original[i::2]
            rng.shuffle(slots)
            expected[i::2] = slots
        assert adapters.training_order(5000, seed) == expected
        assert expected != original


def test_b2_only_restarts_training_once_on_cuda_oom():
    torch = pytest.importorskip("torch")
    run = plan("B2")[1]
    state = sweep.initial(run, "sig")
    calls, snapshots = [], []

    def execute():
        calls.append((state["micro"], state["accumulation_steps"]))
        if len(calls) == 1:
            state.update(trained_notes=512, steps=64)
            raise torch.cuda.OutOfMemoryError("too little memory")
        assert "trained_notes" not in state
        assert state["long"] and state["quantized"] and state["seed"] == 7

    sweep.b2_fit(run, state, lambda: snapshots.append(state.copy()), execute)
    assert calls == [(2, 4), (1, 8)]
    assert snapshots[-1]["feed_fallback"] and snapshots[-1]["micro"] == 1
    assert sweep.configuration("B2", run, state)["accumulation_steps"] == 8
    with pytest.raises(BenchmarkError):
        sweep.configuration("C", run, state)

    def fail():
        raise torch.cuda.OutOfMemoryError("still too large")

    with pytest.raises(torch.cuda.OutOfMemoryError):
        sweep.b2_fit(run, state, lambda: None, fail)
    state = sweep.initial(run, "sig")
    state.update(trained=True)
    with pytest.raises(torch.cuda.OutOfMemoryError):
        sweep.b2_fit(run, state, lambda: None, fail)
    assert state["micro"] == 2


def test_selection_explains_tie_using_size_class():
    from giwrvu.reports.prompts import selection_notes

    runs = plan("B2")
    ranked = [runs[i] for i in (4, 2, 1, 3, 0)]
    states = {
        run: {"metrics": {mode: {"exact": score} for mode in MODES}}
        for run, score in zip(ranked, [462, 450, 446, 440, 399], strict=True)
    }
    report = selection_notes(ranked, states, 500)
    assert all(run.key in report for run in ranked[:4])
    assert "1.2" in report and "4.0" in report and "2B" in report
    assert "short" in report.lower()
