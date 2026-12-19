"""Final evaluation orchestration. Never open a real split or a real workbook here."""

import json
from types import SimpleNamespace

import pytest

from scripts.m6b7 import protocol as p


def fake_row(i, style="plain"):
    return {
        "id": str(i),
        "text": "test words",
        "style": style,
        "context": "egd",
        "gold_actions": ["blue"],
        "phrases": [],
        "history_actions": ["gray"],
        "not_done_actions": ["red"],
        "planned_actions": ["yellow"],
    }


def test_typed_denominators_goldens_and_errors_are_separate():
    test = [
        fake_row(1, "exam_only"),
        fake_row(2, "bare"),
        fake_row(3, "exam_only_bare"),
    ]
    golden = [fake_row(4)]
    prompts = SimpleNamespace(ids={"gray", "red", "blue", "yellow"}, lists={})
    jobs = p.modes(test, golden)
    assert [len(rs) for rs in jobs.values()] == [4, 2]
    rows = jobs["with_type"]
    raw = json.dumps(
        {
            "done": ["gray", "red", "yellow", "blue"],
            "history": ["gray"],
            "not_done": [],
            "planned": [],
        }
    )
    answers = {
        "1": raw,
        "2": "invalid",
        "3": raw,
        "4": json.dumps(
            {"done": ["blue"], "history": [], "not_done": [], "planned": []}
        ),
    }
    scores = p.model_scores("with_type", rows, answers, prompts, len(golden))
    assert scores["cases"] == 3 and scores["invalid"] == 1
    assert scores["golden"] == 1 and scores["exact"] == 0
    assert scores["groups"]["Overall"]["errors"] == {
        "history": 0,
        "not_done": 2,
        "planned": 2,
        "diagnosis read as a procedure": 2,
    }
    with pytest.raises(ValueError):
        p.model_scores("with_type", rows, {"1": raw}, prompts, 1)


def test_decision_uses_raw_counts_and_inclusive_four_points():
    def result(n, gold=8, **errors):
        return {
            "with_type": {
                "golden": gold,
                "groups": {
                    "alias_overlap none": {"total": 100, "exact": n},
                    "Overall": {
                        "errors": errors,
                        "opportunities": dict.fromkeys(p.GATES, 20),
                    },
                },
            }
        }

    base = result(45)

    def winner(small, large):
        return p.decision(dict(zip(p.READERS, (base, small, large), strict=True)))[0]

    assert winner(result(80), result(84)) == p.SMALL
    assert winner(result(80), result(85)) == p.LARGE
    assert winner(result(49), result(48)) == "matcher"
    assert winner(result(80), result(90, gold=7)) == p.SMALL
    for field in p.GATES:
        assert winner(result(81, gold=6), result(96, **{field: 1})) == "matcher"
    assert (
        winner(result(60), result(98, **{"diagnosis read as a procedure": 3}))
        == p.LARGE
    )
    bad = result(94)
    bad["with_type"]["groups"]["Overall"]["opportunities"]["history"] = 19
    with pytest.raises(ValueError):
        winner(result(75), bad)


def test_checkpoint_uses_strict_signature_and_never_scores_a_saved_id(tmp_path):
    path = tmp_path / "matcher.json"
    calls = []

    def read(row, given):
        calls.append(row["id"])
        if len(calls) == 2:
            raise InterruptedError
        return {"done": ["blue"], "coded": ["blue"]}

    rows = {"with_type": [fake_row(1), fake_row(2)], "without_type": []}
    with pytest.raises(InterruptedError):
        p.cpu_answers(path, "freeze", rows, read)
    assert "test words" not in path.read_text()
    with pytest.raises(ValueError):
        p.cpu_answers(path, "other", rows, read)
    p.cpu_answers(path, "freeze", rows, read)
    assert calls == ["1", "2", "2"]
    with pytest.raises(FileExistsError):
        p.cpu_answers(path, "freeze", rows, read)
    assert calls == ["1", "2", "2"]


def test_freeze_manifest_refuses_tampering_and_unknown_ids(tmp_path):
    from scripts.m6b7 import frozen

    root = tmp_path.resolve()
    test = dict(fake_row("test-1"), bench_version=2)
    blob = json.dumps(test).encode() + b"\n"
    assert frozen.verify_test(blob, frozen.sha(blob), 1) == [test]
    with pytest.raises(ValueError):
        frozen.verify_test(blob + b" ", frozen.sha(blob), 1)
    with pytest.raises(ValueError):
        frozen.verify_test(blob * 2, frozen.sha(blob * 2), 2)
    golden = {
        "id": "g1",
        "context": "egd",
        "text": "test words",
        "actions": [{"action_id": "blue"}, {"action_id": "_included"}],
        "expected_lines": [{"code": "Z0001"}],
    }
    gold = frozen.golden_rows([golden], lambda a, c: a, 1)
    assert gold[0]["gold_actions"] == ["blue"]
    assert "Z0001" not in json.dumps(gold)
    link = root / "alias.csv"
    link.symlink_to(root / "absent")
    with pytest.raises(ValueError):
        frozen.verify_files(root, {"alias.csv": "a" * 64}, {"alias.csv"})


def test_matcher_metrics_keep_pre_default_gold_separate():
    from scripts.m6b7 import frozen

    rows = [fake_row(1), fake_row(2, "exam_only"), fake_row(3)]
    answers = {
        "1": {"done": ["blue"], "coded": ["blue"]},
        "2": {"done": [], "coded": ["blue"]},
        "3": {"done": ["blue"], "coded": ["blue"]},
    }
    result = frozen.cpu_scores(rows, answers, n_golden=1)
    assert result["cases"] == 2 and result["exact"] == 1 and result["golden"] == 1
    assert result["groups"]["Overall"]["coded"] == 2


def test_only_eval_inputs_and_single_approved_pod(tmp_path):
    from decimal import Decimal

    from scripts.m6b7 import workflow as w

    names = w.names()
    assert {n for n in names if n.endswith(".jsonl")} == {p.TEST}
    assert all("private/" not in n and not n.endswith(".csv") for n in names)
    assert len([n for n in names if n.endswith(".safetensors")]) == 2
    assert "scripts/runpod/runner.py" in names
    req = w.request(
        "a" * 64, "NVIDIA A40", ["CA-MTL-1"], "0.59", Decimal(12), 1_800_000_000
    )
    assert req["body"]["env"]["M6B2_SECONDS"] == "18000"
    assert req["body"]["gpu"]["count"] == 1
    assert req["body"]["ports"] == ["22/tcp"]
    assert (
        req["body"]["disk"] == 40 and req["body"]["mounts"]["persistent"]["size"] == 60
    )
    for price in ("0.79", "-1"):
        with pytest.raises(ValueError):
            w.request(
                "a" * 64,
                "NVIDIA A40",
                ["CA-MTL-1"],
                price,
                Decimal(12),
                1_800_000_000,
            )


def test_remote_receipt_requires_exact_ids_and_eligible_counts():
    from scripts.m6b7 import workflow as w

    job = p.LARGE
    modes = {"with_type": ["a", "b", "g"], "without_type": ["a", "g"]}
    counts = {
        "exact": 1,
        "golden": 1,
        "groups": {"Overall": {"exact": 1, "total": 2}},
        "cases": 2,
    }
    record = {
        "reader": job + "_v21_ft20k_long",
        "manifest": "abc",
        "finished": True,
        "long": True,
        "quantized": True,
        "device": "NVIDIA A40",
        "answers": {k: dict.fromkeys(ids, "{}") for k, ids in modes.items()},
        "metrics": {
            "with_type": counts,
            "without_type": {
                **counts,
                "cases": 1,
                "groups": {"Overall": {"exact": 1, "total": 1}},
            },
        },
    }
    w.check_record(record, job, "abc", modes, n_golden=1)
    with pytest.raises(ValueError):
        w.check_record(record, p.SMALL, "abc", modes, n_golden=1)
    record["answers"]["with_type"]["alien"] = record["answers"]["with_type"].pop("b")
    with pytest.raises(ValueError):
        w.check_record(record, job, "abc", modes, n_golden=1)


def test_collector_waits_for_every_verified_file(tmp_path, monkeypatch):
    from scripts.m6b7 import workflow as w
    from scripts.runpod import common

    monkeypatch.setattr(w, "RESULTS", tmp_path)
    calls = []

    def send(verb, *args):
        calls.append(verb)
        raise AssertionError

    status = {
        "status": "complete",
        "manifest": "f",
        "jobs": {n: "finished" for n in w.MODELS},
        "files": {},
    }
    with pytest.raises(ValueError):
        w.collect_step("f", {}, status, send, tmp_path)
    assert calls == []
    status["files"] = {"unrelated": common.sha(b"")}
    with pytest.raises(ValueError):
        w.collect_step("f", {}, status, send, tmp_path)
    assert "received" not in calls


def test_progress_never_shows_raw_replies_or_mistakes(tmp_path, monkeypatch):
    from scripts.m6b7 import workflow as w

    monkeypatch.setattr(w, "OUT", tmp_path)
    info = {
        "status": "running",
        "jobs": {p.SMALL: "finished", p.LARGE: "running"},
        "progress": {p.SMALL: [0, 21, 20], p.LARGE: [0, 7, 0]},
        "raw": "hidden reply",
    }
    w.progress({"ids": {"with_type": range(21), "without_type": range(20)}}, info)
    view = (tmp_path / "progress.md").read_text()
    assert "48/82" in view and "█" in view and "hidden reply" not in view
