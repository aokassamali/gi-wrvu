"""Sweep interruption tests use synthetic notes and a tiny local CPU model."""

import json
import random
import signal
import subprocess
import sys
from types import SimpleNamespace

import pytest

from giwrvu.ml import adapters, pause, sweep
from giwrvu.ml.stage_a import save


def test_interrupt_restores_handler_and_stops_the_whole_stage(tmp_path):
    old = signal.getsignal(signal.SIGINT)
    runs = sweep.plan("B")
    seen = []

    def execute(run, state, write):
        seen.append(run.key)
        signal.raise_signal(signal.SIGINT)
        pause.boundary(state, "training", 8, write)

    with pytest.raises(pause.Paused), pause.interruptible():
        sweep.run_stage(tmp_path, "B", runs, "fixed", execute)
    assert seen == [runs[0].key]
    assert signal.getsignal(signal.SIGINT) == old
    assert not pause.requested()
    state = json.loads(sweep.output(tmp_path, "B", runs[0].key).read_text())
    assert state["pauses"][0]["position"] == 8
    assert not sweep.output(tmp_path, "B", "selection").exists()


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX SIGINT exit status")
def test_second_interrupt_exits_before_checkpoint():
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            """
import signal
from giwrvu.ml.pause import interruptible
with interruptible():
    signal.raise_signal(signal.SIGINT)
    print("finishing",flush=True)
    signal.raise_signal(signal.SIGINT)
    print("should not run")
""",
        ],
        check=False,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode in (-signal.SIGINT, 130)
    assert result.stdout.strip() == "finishing"


def test_pause_while_saving_gets_recorded():
    state = {}
    writes = []

    def write():
        writes.append(len(state.get("pauses", [])))
        if len(writes) == 1:
            signal.raise_signal(signal.SIGINT)

    with pytest.raises(pause.Paused), pause.interruptible():
        pause.boundary(state, "validation", 32, write)
    assert writes == [0, 1]
    assert state["pauses"][0]["phase"] == "validation"


class Tokens:
    pad_token_id = 0

    def apply_chat_template(self, *args, **kwargs):
        return "ANSWER!"

    def __call__(self, texts, **kwargs):
        if texts == "!":
            return {"input_ids": [2]}
        return {"input_ids": [[3, 4, 5] for t in texts]}


def tiny_base(torch, hf):
    torch.random.default_generator.manual_seed(19)
    return hf.LlamaForCausalLM(
        hf.LlamaConfig(
            vocab_size=80,
            hidden_size=16,
            intermediate_size=32,
            num_hidden_layers=1,
            num_attention_heads=2,
            num_key_value_heads=1,
            attention_dropout=0.20,
            pad_token_id=0,
            eos_token_id=[2],
        )
    )


def test_tiny_model_64_straight_equals_32_pause_32(tmp_path, monkeypatch):
    torch = pytest.importorskip("torch")
    hf = pytest.importorskip("transformers")
    pytest.importorskip("peft")
    import numpy as np
    from safetensors.torch import load_file

    rows = [
        {"text": str(i), "context": "x", "labels": {k: [] for k in adapters.FIELDS}}
        for i in range(64)
    ]
    prompts = SimpleNamespace(render=lambda text, context, long: text)
    run = sweep.Run("minicpm5_1b", 64)
    monkeypatch.setattr(
        adapters, "encode", lambda t, parts: [[1, 6 + int(p)] for p in parts]
    )
    clock = [0.0]
    monkeypatch.setattr(adapters, "perf_counter", lambda: clock[0])
    original = adapters.backward
    trace = []
    stop = [None]

    def observe(model, batch, pad, denominator):
        trace.extend(ids[1] - 6 for ids, _ in batch)
        clock[0] += 0.25
        # Simulate Ctrl+C in the first of four forwards of optimizer step four.
        if len(trace) == stop[0]:
            signal.raise_signal(signal.SIGINT)
        return original(model, batch, pad, denominator)

    monkeypatch.setattr(adapters, "backward", observe)

    def train(name):
        path = tmp_path / name
        record = tmp_path / (name + ".json")
        state = sweep.resume(record, run, "tiny")
        state["micro"] = 2

        def write():
            clock[0] += 100.0
            save(record, state)

        base = tiny_base(torch, hf)
        with pause.interruptible():
            adapters.train(base, Tokens(), run, rows, prompts, path, state, write)
        return state, load_file(path / "adapter_model.safetensors")

    original_threads = torch.get_num_threads()
    old_python = random.getstate()
    old_np = np.random.get_state()
    try:
        torch.set_num_threads(1)
        with torch.random.fork_rng(devices=[]):
            straight, weights = train("straight")
            expected_rng = torch.get_rng_state()
            expected = trace.copy()
            assert sorted(expected) == list(range(64))
            trace.clear()
            stop[0] = 26
            with pytest.raises(pause.Paused):
                train("split")
            assert trace == expected[:32]
            resume = tmp_path / "split" / "resume.pt"
            saved = torch.load(resume, map_location="cpu", weights_only=True)
            assert saved["offset"] == 32 and saved["scheduler"]["last_epoch"] == 4
            assert saved["optimizer"]["state"] and saved["params"]
            assert len(saved["order"]) == 64
            probes = (random.random(), np.random.random())
            clock[0] += 600
            random.seed(404)
            np.random.seed(404)
            torch.random.default_generator.manual_seed(404)
            stop[0] = None
            split, actual = train("split")
            assert probes == (random.random(), np.random.random())
            assert torch.equal(expected_rng, torch.get_rng_state())
            assert trace == expected
            assert split["steps"] == straight["steps"] == 8
            assert split["train_seconds"] == straight["train_seconds"] == 8
            assert split["loss"] == pytest.approx(straight["loss"], abs=1e-7, rel=0)
            assert actual.keys() == weights.keys()
            for key in weights:
                torch.testing.assert_close(actual[key], weights[key], atol=1e-7, rtol=0)
            assert len(split["pauses"]) == 1
            assert split["pauses"][0]["position"] == 32
            assert not resume.exists()
    finally:
        torch.set_num_threads(original_threads)
        random.setstate(old_python)
        np.random.set_state(old_np)


def test_latest_512_checkpoint_survives_crash_before_run_record(tmp_path, monkeypatch):
    torch = pytest.importorskip("torch")
    hf = pytest.importorskip("transformers")
    pytest.importorskip("peft")
    run = sweep.Run("minicpm5_1b", 1024)
    path = tmp_path / "run.json"
    resume = tmp_path / "resume.pt"
    checkpoints = []
    steps = []

    def step(model, tokenizer, batch, params, optimizer, state):
        steps.append(len(batch))
        for p in params.values():
            p.grad = torch.ones_like(p)
        optimizer.step()
        return torch.tensor(1.0)

    def train():
        state = sweep.resume(path, run, "same")

        def write():
            if not state.get("trained"):
                assert list(tmp_path.glob("resume.*")) == [resume]
                saved = torch.load(resume, map_location="cpu", weights_only=True)
                checkpoints.append(saved["offset"])
                if saved["offset"] == 1024:
                    raise OSError("shutdown before JSON save")
            save(path, state)

        base = tiny_base(torch, hf)
        adapters.train(base, Tokens(), run, range(1024), None, tmp_path, state, write)
        return state

    monkeypatch.setattr(adapters, "_step", step)
    monkeypatch.setattr(
        adapters, "examples", lambda *args, order: [([1], [2]) for _ in order]
    )
    with torch.random.fork_rng(devices=[]):
        with pytest.raises(OSError, match="shutdown"):
            train()
        assert checkpoints == [8, 512, 1024]
        assert json.loads(path.read_text())["trained_notes"] == 512
        state = train()
    assert len(steps) == state["steps"] == 128
    assert state["trained_notes"] == 1024
    assert not resume.exists()


@pytest.mark.parametrize("phase", ["validation", "test"])
def test_language_answers_resume_per_batch_and_mode(tmp_path, monkeypatch, phase):
    torch = pytest.importorskip("torch")
    from giwrvu.ml import stage_a

    monkeypatch.setattr(torch.cuda, "synchronize", lambda: None)
    monkeypatch.setattr(torch.cuda, "memory_reserved", lambda: 0)
    monkeypatch.setattr(sweep, "available_mib", lambda: 8192)
    monkeypatch.setattr(
        sweep,
        "inference",
        lambda *args: (SimpleNamespace(generation_config=SimpleNamespace()), None),
    )
    monkeypatch.setattr(stage_a, "encode", lambda t, texts: [[int(s)] for s in texts])
    seen = []

    def generate(model, tokenizer, items):
        seen.extend(x[0] for x in items)
        if len(seen) in (2, 6):
            signal.raise_signal(signal.SIGINT)
        return ['{"done":["a"],"history":[],"not_done":[],"planned":[]}'] * len(items)

    monkeypatch.setattr(stage_a, "generate", generate)
    run = sweep.Run("minicpm5_1b", 64)
    rows = [
        {"id": str(i), "text": str(i), "context": "ctx", "gold_actions": ["a"]}
        for i in range(4)
    ]
    path = tmp_path / "out.json"

    def evaluate():
        state = sweep.resume(path, run, "same")
        state["batch_limit"] = 2
        prompts = SimpleNamespace(render=lambda text, context, long: text, ids={"a"})
        with pause.interruptible():
            sweep.evaluate(
                tmp_path,
                run,
                state,
                {m: rows for m in sweep.MODES},
                prompts,
                {},
                lambda: save(path, state),
                phase=phase,
            )
        return state

    for count in (2, 6):
        with pytest.raises(pause.Paused):
            evaluate()
        saved = json.loads(path.read_text())
        assert sum(map(len, saved["answers"].values())) == count
    state = evaluate()
    assert state["complete"] and seen == [0, 1, 2, 3] * 2
    assert [(p["phase"], p["mode"]) for p in state["pauses"]] == [
        (phase, m) for m in sweep.MODES
    ]


def test_baseline_test_answers_resume_including_review_flags(tmp_path):
    from giwrvu.extract.reader import Reading
    from giwrvu.ml.final import baseline_answers

    calls = []
    rows = [{"id": str(i), "text": "synthetic", "context": "ctx"} for i in range(3)]
    answer = Reading(
        frozenset({"hit"}), history=frozenset({"old"}), any_flags=True, leftovers=True
    )

    def predict(pairs):
        calls.extend(pairs)
        if len(calls) == 3:
            signal.raise_signal(signal.SIGINT)
        return [answer] * len(pairs)

    def score():
        with pause.interruptible():
            return baseline_answers(
                tmp_path / "base.json", "matcher", "sig", rows, predict
            )

    with pytest.raises(pause.Paused):
        score()
    answers, _ = score()
    assert len(calls) == 6
    assert answers["with_type"]["0"] == answer
    assert answers["without_type"]["2"] == answer
    assert score()[0] == answers
    assert len(calls) == 6
