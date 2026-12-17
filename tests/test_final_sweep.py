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


def test_test_allocations_share_5k_ids_for_both_prompts():
    full = list(range(5000))
    sample = full[::5]
    for stage, typed, blind in [
        ("A", full, sample),
        ("B", sample, None),
        ("B2", sample, None),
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

    run = Run(SMALL, 50000, control="long")
    state = {
        "signature": "sig",
        "answers": {"with_type": {"one": answer("a"), "two": answer("a")}},
    }
    rows = [{"id": i, "text": i, "context": "ctx"} for i in ("one", "two")]

    def render(t, c, *, long):
        assert long
        return t

    prompts = SimpleNamespace(ids={"a", "b"}, render=render)
    monkeypatch.setattr(export, "cpu_model", lambda *args: (None, None))
    monkeypatch.setattr(export, "encode", lambda tokenizer, texts: texts)
    outputs = iter([" " + answer("a"), answer("b")])
    monkeypatch.setattr(export, "generate", lambda *args: [next(outputs)])
    saved = export.cpu_check(tmp_path, run, state, rows, prompts)
    assert saved["raw"] == 2 and saved["parsed"] == 1
    assert export.cpu_check(tmp_path, run, state, rows, prompts) == saved


@pytest.fixture
def finished(tmp_path, monkeypatch):
    from giwrvu.ml import final as scoring
    from giwrvu.ml.sweep import digest, frozen, output, run_stage

    valid = [{"id": f"val-{i}"} for i in range(1000)]
    monkeypatch.setattr(scoring, "validation", lambda root: valid)

    def done(run, state, save):
        if run in plan("B")[:2]:
            state.update(micro=8, accumulation_steps=1)
        count = (100 if run.rate == 0.0002 else 200) + (100 if run.long else 0)
        state["metrics"] = {m: {"exact": count, "cases": 500} for m in MODES}
        state["answers"] = {
            m: {r["id"]: answer("hit") for r in valid[:500]} for m in MODES
        }
        state["complete"] = state["trained"] = True
        save()

    prior = ()
    for stage in ("B", "B2", "C", "D"):
        run_stage(
            tmp_path,
            stage,
            plan(stage, prior),
            "in",
            done,
            sample=digest([valid[:500], {}]),
        )
        prior = frozen(tmp_path, stage)
    return {s: output(tmp_path, s, "selection") for s in ("B", "B2", "C", "D")}


def test_frozen_test_plan_pairs_finalist_prompts_includes_all_c_and_preserves_records(
    tmp_path, finished
):
    from giwrvu.ml import final as scoring
    from giwrvu.ml.sweep import frozen

    before = {s: p.read_bytes() for s, p in finished.items()}
    readers, timings = scoring.locked(tmp_path, None, {})
    assert len(timings) == 21
    assert [s for s, _, _ in readers].count("C") == 7
    assert len(readers) == 14
    assert sum(r.control == "short_reference" for _, r, _ in readers) == 1
    assert {r.rate for s, r, _ in readers if s == "C"} == {0.0001, 0.0002}
    assert [r.long for s, r, _ in readers if s == "D"] == [True]
    assert {(r.name, r.long) for _, r, _ in readers if r.size == 5000} == {
        (r.name, long) for r in frozen(tmp_path, "B2")[:3] for long in (True, False)
    }
    assert all(r.variant != "nf4" for _, r, _ in readers)
    assert all(state["micro"] == 2 for _, _, state in timings)
    all_readers, _ = scoring.locked(tmp_path, None, {}, all_5k=True)
    assert len(all_readers) == 21
    assert sum(r.size == 5000 for _, r, _ in all_readers) == 13
    assert {s: p.read_bytes() for s, p in finished.items()} == before


@pytest.mark.parametrize(
    "missing", ["finalists", "prompt", "micro", "accumulation_steps", "signatures", "D"]
)
def test_reject_incomplete_selection_before_opening_test(
    tmp_path, finished, missing, monkeypatch
):
    from giwrvu.ml import final as scoring
    from giwrvu.ml.stage_a import save

    def forbid(*args):
        pytest.fail("reached test rows")

    monkeypatch.setattr(scoring, "test_rows", forbid)
    path = finished["B2"]
    record = json.loads(path.read_text())
    if missing == "D":
        path = finished["D"]
        record = json.loads(path.read_text())
        record["configurations"] = {}
    elif missing in ("finalists", "signatures"):
        del record[missing]
    else:
        del next(iter(record["configurations"].values()))[missing]
    save(path, record)
    with pytest.raises(BenchmarkError):
        scoring.final(tmp_path, None, None, {})


def test_final_validation_table_discloses_sample_and_unscored_readers(
    tmp_path, finished
):
    from giwrvu.ml import final as scoring

    readers, timings = scoring.locked(tmp_path, None, {})
    report = Comparison([], [], [], set(), {})
    from types import SimpleNamespace

    for _, run, _ in readers:
        report.results[run.key, "with_type"] = SimpleNamespace(
            total=SimpleNamespace(exact=0.8)
        )
    text = "\n".join(report.curves(timings))
    assert "validation only" in text and "—" in text
    assert "one seed" in text and "4.0" in text
    assert "B2" in text and "12" in text
    assert all(run.key in text for _, run, _ in timings)
    expanded = Comparison([], [], [], set(), {}, all_5k=True)
    assert "--all-5k" in "\n".join(expanded.curves(timings))


def test_all_5k_switch_is_test_only(monkeypatch, tmp_path):
    import argparse

    from giwrvu.bench import add_bench
    from giwrvu.ml import sweep

    parser = argparse.ArgumentParser()
    add_bench(parser.add_subparsers())
    opts = parser.parse_args(["bench", "sweep", "--stage", "test", "--all-5k"])
    assert opts.all_5k
    with pytest.raises(BenchmarkError, match="--stage test"):
        sweep.sweep(tmp_path, None, "B2", all_5k=True)
