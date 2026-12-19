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


def test_workbook_feeds_only_context_text_and_number_in_order(tmp_path):
    from zipfile import ZipFile

    from scripts.m6b7 import fresh

    def row(i, *values):
        return (
            "<row>"
            + "".join(
                f'<c r="{k}{i}" t="inlineStr"><is><t>{v}</t></is></c>'
                for k, v in zip("ABCDE", values)
            )
            + "</row>"
        )

    content = row(
        1, "", "Procedure type", "Note as you would type it", "secret", "extra"
    )
    content += row(2, "Example", "EGD", "ignored", "leak")
    content += row(3, "", "egd", "first example", "leak", "leak")
    content += row(4, "", "ERCP", "", "leak")
    content += row(5, "", "EUS", "second example", "leak")
    path = tmp_path / "toy.xlsx"
    with ZipFile(path, "w") as book:
        book.writestr(
            "xl/worksheets/sheet1.xml", "<worksheet>" + content + "</worksheet>"
        )
    rows, sheets = fresh.inputs(path, 2)
    assert sheets == ["egd", "EUS"]
    assert rows == [
        {"id": "1", "context": "egd", "text": "first example"},
        {"id": "2", "context": "eus", "text": "second example"},
    ]
    with pytest.raises(ValueError):
        fresh.inputs(path, 3)


def test_fresh_alternatives_no_answer_and_engine_suppression():
    from scripts.m6b7 import fresh

    allowed = {"blue", "red", "extra", "base"}
    norm = lambda actions, c: actions - {"base"} if "extra" in actions else actions
    assert fresh.targets("base|blue;red", "extra", allowed, norm, "egd") == (
        [{"base"}, {"blue", "red"}],
        [{"extra"}, {"blue", "red", "extra"}],
    )
    assert fresh.targets("", "", allowed, norm, "egd") == ([set()], [set()])
    with pytest.raises(ValueError):
        fresh.targets("bogus", "", allowed, norm, "egd")
    assert fresh.correct([], [set()]) and not fresh.correct(None, [set()])
    assert fresh.correct(["red", "blue"], [{"red", "blue"}, {"blue"}])


def test_final_action_list_keeps_absorbed_removes_image_and_excludes_negated():
    from giwrvu.engine.models import ActionInstance, MatchResult
    from giwrvu.engine.resolve import IMAGE
    from giwrvu.extract.phrases import BASE
    from scripts.m6b7 import fresh

    cat = SimpleNamespace(
        actions=dict.fromkeys([BASE["ercp"], IMAGE, "red", "blue", "gray"])
    )
    base = ActionInstance(BASE["ercp"], context="ercp")
    m = MatchResult("ercp", [base], [])
    actions = [
        base,
        ActionInstance(IMAGE, origin="implied"),
        ActionInstance("red", context="ercp", origin="implied"),
        ActionInstance("blue", context="ercp"),
        ActionInstance("gray", context="ercp", not_done=True),
    ]
    assert fresh.performed(m, actions, cat) == (["blue", "red"], True)
    assert fresh.performed(m, [base, ActionInstance(IMAGE, context="ercp")], cat) == (
        [BASE["ercp"]],
        False,
    )
    assert m.actions == [base]


def test_fresh_answers_are_persisted_once_without_raw_model_text(
    tmp_path, monkeypatch, capsys
):
    from giwrvu.ml import pilot_v2
    from scripts.m6b7 import fresh

    notes = [{"id": "1", "context": "egd", "text": "hidden example"}]
    prompts = SimpleNamespace(ids={"blue", "red"})
    monkeypatch.setattr(fresh.frozen, "adapter", lambda _: tmp_path)
    monkeypatch.setattr(pilot_v2, "inputs", lambda *args: (None, prompts, None))
    monkeypatch.setattr(fresh, "base_suppression", lambda *_: lambda ids, c: ids)

    def generate(root, prompt, jobs, state, write, *, run):
        assert run.name == p.LARGE and run.quantized and run.long
        assert run.adapter(root) == tmp_path and jobs == {"with_type": notes}
        state["answers"]["with_type"]["1"] = json.dumps(
            {
                "done": ["red", "hidden example", "blue"],
                "history": ["red"],
                "not_done": [],
                "planned": [],
            }
        )
        print("hidden example")
        write()

    monkeypatch.setattr(pilot_v2, "_generate", generate)
    fresh.once(p.LARGE, notes, None, tmp_path, "sig")
    raw = (tmp_path / (p.LARGE + ".json")).read_text()
    assert json.loads(raw)["answers"]["1"]["done"] == ["blue"]
    assert "hidden example" not in raw + capsys.readouterr().out
    with pytest.raises(FileExistsError):
        fresh.once(p.LARGE, notes, None, tmp_path, "sig")


def test_fresh_summary_accepts_both_alternatives_and_separates_agreement():
    from scripts.m6b7 import report

    preds = {
        "matcher": [["blue"], ["red"], ["blue"], ["gray"], ["gray"], ["yellow"]],
        p.SMALL: [["blue"], ["red"], ["gray"], ["blue"], ["yellow"], ["blue"]],
        p.LARGE: [["blue"]] * 6,
    }
    gold = [[{"blue"}]] * 5 + [[{"blue"}, {"yellow"}]]
    hits, pairs = report.compare(preds, gold)
    assert hits == {"matcher": 3, p.SMALL: 3, p.LARGE: 6}
    assert pairs[p.SMALL] == [2, 1, 1, 1, 1, 1]
    assert pairs[p.LARGE] == [2, 2, 0, 3, 1, 0]


def test_report_is_read_only_and_counts_agreement_against_supplied_gold():
    from scripts.m6b7 import report

    raw = {"done": ["blue"], "history": [], "not_done": [], "planned": []}
    models = {r: {"1": raw.copy()} for r in p.READERS}
    models["matcher"]["1"].update(engine=["red", "blue"], image_added=True)
    result = report.assess(models, ["EGD"], [([{"blue"}], [{"blue", "red"}])])
    assert result["images"] == [1] and result["secondary"] == 1
    assert result["hits"][p.SMALL] == 1
    assert "Right" in result["table"] and "blue" in result["table"]
    assert raw == models[p.LARGE]["1"]


def test_combined_note_keeps_intact_text_and_normalizes_after_union():
    from scripts.m6b7 import fresh

    rows = [
        {"id": "3", "context": "eus", "text": "a complete example"},
        {"id": "13", "context": "eus", "text": "second example"},
    ]
    expanded = fresh.expand(rows, ["EUS/ERCP", "EGD,EUS"])
    assert [r["context"] for r in expanded] == ["eus", "ercp", "eus"]
    assert expanded[0]["text"] == expanded[1]["text"] == rows[0]["text"]
    assert fresh.TYPES["egd,eus"] == "eus"
    seen = []

    def norm(ids, context):
        seen.append(ids)
        assert context is None
        return ids - {"base"}

    first = {
        "done": ["base", "blue"],
        "engine": ["blue", "base"],
        "image_added": False,
        "history": [],
        "not_done": [],
        "planned": [],
    }
    second = {
        **first,
        "done": ["red"],
        "engine": ["red", "yellow"],
        "image_added": True,
    }
    joined = fresh.collapse({"3": first, "3-ercp": second}, norm)
    assert set(joined) == {"3"} and joined["3"]["done"] == ["blue", "red"]
    assert joined["3"]["image_added"] and joined["3"]["engine"] == [
        "blue",
        "red",
        "yellow",
    ]
    assert seen == [{"base", "blue", "red"}, {"base", "blue", "red", "yellow"}]
    assert first["done"] == ["base", "blue"]


def test_public_summary_contains_only_aggregate_labels_and_one_winner():
    from scripts.m6b7 import report

    groups = {
        "Overall": {
            "opportunities": dict.fromkeys([*p.GATES, p.DIAGNOSIS], 10),
            "errors": dict.fromkeys([*p.GATES, p.DIAGNOSIS], 1),
            "exact": 5,
            "total": 10,
            "coded": 5,
        },
        **{
            f"alias_overlap {label}": {"total": 5, "exact": 4}
            for label in ("all", "some", "none")
        },
    }
    result = {
        "cases": 10,
        "groups": groups,
        "invalid": 0,
        "golden": 7,
        "golden_coded": 6,
    }
    scores = {r: {"with_type": result, "without_type": result} for r in p.READERS}
    real = {
        "hits": dict.fromkeys(p.READERS, 20),
        "without": dict.fromkeys(p.READERS, 19),
        "pairs": {k: [31, 19, 1, 1, 0, 4] for k in p.READERS[1:]},
        "images": [1, 2, 4],
        "secondary": 22,
        "table": "hidden table",
    }
    public = report.aggregate(scores, real)
    assert "hidden table" not in public and "1, 2, 4" not in public
    assert "Matcher wins" in public and "20/37" in public and "19/36" in public
    assert "22/37" in public and "alias_overlap none" in public
    assert p.DIAGNOSIS in public and "7/10" in public
