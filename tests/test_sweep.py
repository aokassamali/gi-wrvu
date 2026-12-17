"""Small scheduling and loss checks. No downloads, real models or test notes."""

import json
from types import SimpleNamespace

import pytest

from giwrvu.extract.benchmark import BenchmarkError
from giwrvu.ml.adapters import collate, examples
from giwrvu.ml.language import CANDIDATES, FIELDS
from giwrvu.ml.sweep import frozen, plan, run_stage, select


def test_prune_models_on_both_modes_without_promoting_controls():
    runs = plan("B")
    assert len(runs) == 8
    assert [run.name for run in runs[:6]] == list(CANDIDATES)
    assert {run.size for run in runs} == {5000}
    assert [run.long for run in runs] == [False] * 7 + [True]
    assert [run.quantized for run in runs] == [
        False,
        False,
        True,
        True,
        True,
        True,
        True,
        False,
    ]
    assert {run.rate for run in runs} == {0.0002}
    ranked = select(
        runs,
        [
            (300, 0),
            (100, 400),
            (250, 300),
            (302, 300),
            (100, 1),
            (0, 0),
            (500, 500),
            (500, 500),
        ],
    )
    assert ranked == [runs[i] for i in (3, 2, 1, 0, 4, 5)]
    trials = plan("C", ranked)
    assert len(trials) == 6 and {r.size for r in trials} == {20000}
    assert {r.rate for r in trials} == {0.0002, 0.0001}
    assert [r.name for r in trials] == [r.name for r in ranked[:3] for _ in range(2)]
    winners = select(trials, [(5, 5), (4, 4), (5, 5), (0, 12), (6, 1), (2, 2)])
    assert winners == [trials[3], trials[0], trials[4]]
    (final,) = plan("D", winners)
    assert (final.name, final.size, final.rate) == (trials[3].name, 50000, 0.0002)


def test_resume_skips_complete_and_requires_frozen_predecessor(tmp_path):
    with pytest.raises(BenchmarkError):
        frozen(tmp_path, "C")
    calls = []

    def fake(run, state, save):
        calls.append(run.key)
        if len(calls) == 2:
            raise RuntimeError("unavailable")
        state["metrics"] = {m: {"exact": 2} for m in state["answers"]}
        state["complete"] = True
        save()

    runs = plan("B")
    with pytest.raises(BenchmarkError):
        run_stage(tmp_path, "B", runs, "inputs", fake)
    assert len(calls) == 8
    run_stage(tmp_path, "B", runs, "inputs", fake)
    run_stage(tmp_path, "B", runs, "inputs", fake)
    assert calls[8:] == [runs[1].key]
    assert frozen(tmp_path, "B") == runs[:6]
    with pytest.raises(BenchmarkError, match="changed"):
        run_stage(tmp_path, "B", runs, "different", fake)


def test_answer_only_shift_and_padding():
    batch = [([7, 8, 9], [1, 2, 3]), ([8, 9], [2, 3])]
    tokens, mask, targets = collate(batch, 3)
    assert tokens == [[7, 8, 9, 1, 2], [3, 8, 9, 2, 3]]
    assert targets == [[1, 2, 3], [2, 3, -100]]
    assert mask == [[1, 1, 1, 1, 1], [0, 1, 1, 1, 1]]


def test_four_targets_and_same_seeded_half_with_type(monkeypatch):
    from giwrvu.ml import adapters

    class Prompts:
        def render(self, text, context, long):
            return [context, long, text]

    def tokenizer(texts, **kw):
        return {"input_ids": [[json.loads(text)] for text in texts]}

    monkeypatch.setattr(adapters, "encode", lambda tokenizer, prompts: prompts)
    labels = {key: [key] for key in FIELDS}
    rows = [{"text": str(i), "context": "ctx", "labels": labels} for i in range(8)]
    first = examples(rows, Prompts(), tokenizer, 13, False)
    assert first == examples(rows, Prompts(), tokenizer, 13, False)
    assert sum(prompt[0] == "ctx" for prompt, _ in first) == 4
    assert all(target == [labels, 13] for _, target in first)


def test_a_changed_validation_sample_cannot_promote_previous_results(tmp_path):
    def done(run, state, save):
        state["metrics"] = {m: {"exact": 2} for m in state["answers"]}
        state["complete"] = True
        save()

    run_stage(tmp_path, "B", plan("B"), "train", done, sample="orig")
    assert frozen(tmp_path, "B", sample="orig") == plan("B")[:6]
    with pytest.raises(BenchmarkError, match="validation"):
        frozen(tmp_path, "B", sample="changed")


def test_pressure_can_only_shorten_the_long_list():
    from giwrvu.ml.adapters import shorten

    class Text:
        def decode(self, tokens, **kw):
            return "".join(tokens)

        def __call__(self, text, **kw):
            return {"input_ids": list(text)}

    text = "instruction\nAllowed actions:\na: x\nb: y\nc: z\nNote: " + "n" * 600
    cropped = shorten(Text(), [(list(text), [4, 5])])
    assert "".join(cropped[0][0]) == text.replace("b: y\nc: z\n", "")
    assert cropped[0][1] == [4, 5]
    assert shorten(Text(), cropped) == cropped


def test_pilot_1k_uses_its_own_file_and_only_typed_validation(tmp_path, monkeypatch):
    from giwrvu.ml import sweep

    valid = [{"id": f"val-{i}"} for i in range(1000)]
    monkeypatch.setattr(sweep, "offline", lambda root: None)
    monkeypatch.setattr(sweep, "validation", lambda root: valid)
    monkeypatch.setattr(sweep, "Prompts", lambda *args: SimpleNamespace(ids={"piece"}))
    monkeypatch.setattr(sweep, "action_bases", lambda *args: {})
    monkeypatch.setattr(sweep, "signature_for", lambda *args: "signature")
    monkeypatch.setattr(sweep, "environment", dict)
    folder = tmp_path / "bench/out"
    folder.mkdir(parents=True)
    (folder / "train-1000.jsonl").write_text(
        "".join(json.dumps({"id": f"train-{i}"}) + "\n" for i in range(1000))
    )
    calls = []

    def fake(root, run, rows, by_mode, prompts, bases, state, write):
        assert run == sweep.Run(sweep.SMALL, 1000)
        assert not run.quantized and not run.long
        assert run.rate == plan("B")[0].rate
        assert len(rows) == 1000 and rows[-1]["id"] == "train-999"
        assert by_mode == {"with_type": valid[:200]}
        calls.append(run.key)
        state["answers"]["with_type"] = {
            row["id"]: "bad" for row in by_mode["with_type"]
        }
        state["metrics"] = {"with_type": {"exact": 0}}
        state["train_seconds"] = 1.0
        state["predict_seconds"] = 2.0
        state["complete"] = True
        write()

    monkeypatch.setattr(sweep, "fit", fake)
    for _ in range(2):
        sweep.sweep(tmp_path, None, "pilot-1k")
    assert calls == ["qwen35_08b_ft1k"]
    assert not sweep.output(tmp_path, "B", "selection").exists()
    text = (folder / "m6b2/pilot-1k/summary.md").read_text()
    assert text.count("\nbad\n") == 10
    assert "0/200" in text


def test_microbatches_group_by_length_without_changing_optimizer_groups():
    from giwrvu.ml.adapters import microbatches

    batch = [([n] * n, [n]) for n in (10, 100, 11, 101, 14, 104, 13, 103)]
    groups = microbatches(batch, 2)
    assert [len(g) for g in groups] == [2] * 4
    assert sorted(pair for group in groups for pair in group) == sorted(batch)
    assert all(abs(len(a[0]) - len(b[0])) == 1 for a, b in groups)
    assert microbatches(batch, 8) == [batch]
    assert microbatches(batch, 1) == [[pair] for pair in batch]


def test_grouping_bounds_both_prompt_and_target_padding_in_partial_batch():
    from giwrvu.ml.adapters import microbatches

    batch = [([0] * p, [1] * a) for p, a in [(2, 8), (4, 9), (2, 1), (4, 1), (4, 2)]]
    groups = microbatches(batch, 2)
    assert sorted(pair for group in groups for pair in group) == sorted(batch)
    assert sum(len(collate(g, 0)[0][0]) * len(g) for g in groups) <= 2 * 12 + 2 * 4 + 5


def test_qwen_records_selected_kernels_and_resume_position(monkeypatch):
    from giwrvu.ml.adapters import record_training_path

    def fallback():
        pass

    def bind(implementation):
        def dispatch():
            return implementation()

        return dispatch

    def chunk():
        pass

    chunk.__module__ = "fla.ops.gated_delta_rule.chunk"
    rules = SimpleNamespace(
        torch_chunk_gated_delta_rule=bind(chunk),
        torch_recurrent_gated_delta_rule=bind(fallback),
        causal_conv1d_fn=bind(fallback),
    )
    state = {}
    monkeypatch.setattr("giwrvu.ml.adapters.version", lambda name: "0.6.1")
    record_training_path(state, 2048, rules)
    assert state["training_paths"] == [
        {"offset": 2048, "chunk": "fla 0.6.1", "recurrent": "torch", "conv1d": "torch"}
    ]
