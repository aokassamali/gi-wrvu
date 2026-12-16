"""The benchmark protocol and download safeguards need no model weights or GPU."""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from giwrvu.catalog import load_catalog
from giwrvu.extract.benchmark import BenchmarkError
from giwrvu.extract.reader import Reading
from giwrvu.ml.language import (
    CANDIDATES,
    Prompts,
    parse_answer,
    verify_publisher,
)

ROOT = Path(__file__).resolve().parents[1]
VALID = {
    "done": ["piece"],
    "history": ["extra"],
    "not_done": ["stamp"],
    "planned": ["shape"],
}


def test_verified_pins_and_license_required():
    assert len(CANDIDATES) == 6
    candidate = CANDIDATES["qwen35_08b"]
    info = {
        "id": candidate.repo,
        "sha": candidate.revision,
        "card_data": {"license": "apache-2.0"},
    }
    verify_publisher(candidate, SimpleNamespace(**info))
    for change in (
        {"id": "someone/copy"},
        {"sha": "abc"},
        {"card_data": {}},
        {"card_data": {"license": "other"}},
    ):
        with pytest.raises(BenchmarkError):
            verify_publisher(candidate, SimpleNamespace(**(info | change)))


def test_four_lists_and_unknown_ids():
    ids = {"piece", "extra", "stamp", "shape"}
    reading, dropped = parse_answer(json.dumps(VALID), ids)
    assert reading == Reading(*(frozenset(a) for a in VALID.values()))
    assert dropped == 0
    partly = dict(VALID, done=["piece", "missing"], history=["other", "other"])
    reading, dropped = parse_answer(json.dumps(partly), ids)
    assert reading.actions == {"piece"} and not reading.history
    assert dropped == 3 and not reading.abstained


@pytest.mark.parametrize(
    "raw",
    [
        "[]",
        "null",
        "{}",
        "not json",
        '{"done": []}',
        json.dumps(VALID) + " extra",
        "```json\n" + json.dumps(VALID) + "\n```",
        json.dumps(dict(VALID, x=[])),
        json.dumps(dict(VALID, done=[1])),
        json.dumps(dict(VALID, planned="shape")),
        '{"done":[],' + json.dumps(VALID)[1:],
        json.dumps(VALID) + json.dumps(VALID),
    ],
)
def test_bad_answers_abstain(raw):
    assert parse_answer(raw, {"piece"}) == (Reading(frozenset(), abstained=True), 0)


def test_long_prompt_scopes_actions_and_short_prompt_omits_list(tmp_path):
    catalog = load_catalog(ROOT / "sample/catalog")
    sets = tmp_path / "action_sets.csv"
    sets.write_text("context,actions,weight\ncolon,custom,1\n")
    prompts = Prompts(catalog, sets)
    scoped = prompts.render("my note", "colon", long=True)
    assert "piece: Piece" in scoped and "custom: Custom" in scoped
    assert "shape: Shape" not in scoped and scoped.endswith("my note")
    whole = prompts.render("my note", None, long=True)
    assert whole.count("shape: Shape") == 1 and "piece: Piece" in whole
    short = prompts.render("my note", "colon", long=False)
    assert "colon" in short and short.endswith("my note")
    assert "no Markdown" in short
    assert "piece" not in short and "shape" not in short
    assert short.splitlines()[0] == scoped.splitlines()[0] == whole.splitlines()[0]
    assert not any(
        row.code and row.code in whole
        for rows in catalog.actions.values()
        for row in rows
    )


def test_model_directory_rejects_redirects(tmp_path):
    from giwrvu.ml.snapshots import folder

    p = folder(tmp_path, "qwen35_08b")
    assert p.is_relative_to(tmp_path / "private/models")
    (tmp_path / "private").mkdir()
    (tmp_path / "private/models").symlink_to(tmp_path)
    with pytest.raises(BenchmarkError):
        folder(tmp_path, "qwen35_08b")


def test_fixed_sample_and_validation_only(tmp_path):
    from giwrvu.ml.stage_a import validation

    data = tmp_path / "bench/out"
    data.mkdir(parents=True)

    def put(split):
        (data / "val.jsonl").write_text(
            "".join(json.dumps({"id": f"{split}-{i}"}) + "\n" for i in range(2000))
        )

    put("val")
    sample = validation(tmp_path)
    assert len({row["id"] for row in sample}) == 1000
    assert sample == validation(tmp_path)
    put("test")
    with pytest.raises(BenchmarkError):
        validation(tmp_path)


def test_chat_disables_thinking_and_uses_generation_prompt():
    from giwrvu.ml.inference import chat

    class Tokenizer:
        def apply_chat_template(self, messages, **options):
            assert options["enable_thinking"] is False
            assert options["add_generation_prompt"] and not options["tokenize"]
            return messages

    assert chat(Tokenizer(), "prompt") == [{"role": "user", "content": "prompt"}]


def test_validation_scores_use_normalization_and_count_abstentions():
    from giwrvu.ml.stage_a import summarize

    rows = [
        {"id": "v1", "gold_actions": ["piece"]},
        {"id": "v2", "gold_actions": ["extra"]},
    ]
    answers = {
        "v1": json.dumps(dict(VALID, done=["piece", "base", "unknown"])),
        "v2": "{",
    }
    assert summarize(
        rows, answers, {"piece": "base"}, {"piece", "base", "stamp", "extra", "shape"}
    ) == {"cases": 2, "exact": 1, "invalid": 1, "unknown": 1}


def test_stops_include_the_chat_end_even_if_the_model_uses_a_different_eos():
    from giwrvu.ml.inference import stops

    assert stops(11, 12) == [11, 12]
    assert stops([11, 12], 12) == [11, 12]
    assert stops(None, 10) == [10]


def test_reuse_requires_the_same_prefix_and_left_padding():
    from giwrvu.ml.inference import prefix_plan

    a = list(range(256))
    rows = [a + [1], a + [2], a + [2, 3], [99] + a[1:] + [3]]
    length, originals, indices = prefix_plan(rows)
    assert originals == [0, 2, 3] and indices == [0, 0, 1, 2]
    assert length == 194


def test_existing_validation_batches_survive_smaller_memory_budget():
    from giwrvu.ml.stage_a import apply_limits

    state = {
        "answers": {"with_type": {"val-1": "{}"}},
        "batch_limit": 64,
        "token_budget": 14000,
        "cache_budget": 72000,
        "retries": [],
    }
    apply_limits(state, "qwen35_08b", 4200)
    assert state["batch_limit"] < 64
    assert state["token_budget"] < 14000
    assert state["cache_budget"] < 72000
    assert state["answers"]["with_type"] == {"val-1": "{}"}
    assert state["retries"]


def test_memory_retry_reduces_batch_before_prompt_chunk_size():
    from giwrvu.ml.stage_a import smaller_batch

    state = {"batch_limit": 8, "retries": []}
    assert smaller_batch(state, 8, "with_type")
    assert state["batch_limit"] == 4 and "chunk" not in state
    assert smaller_batch(state, 4, "with_type")
    assert smaller_batch(state, 2, "with_type")
    assert state["batch_limit"] == 1 and "chunk" not in state
    for chunk in (512, 256, 128, 64):
        assert smaller_batch(state, 1, "with_type")
        assert state["chunk"] == chunk
    assert not smaller_batch(state, 1, "with_type")


def test_wsl_override_cannot_expand_a_previous_memory_limit():
    from giwrvu.ml.stage_a import apply_limits

    state = {"batch_limit": 32, "retries": []}
    apply_limits(state, "minicpm5_1b", 7000, 24)
    assert state["batch_limit"] == 24
    apply_limits(state, "minicpm5_1b", 7000, 64)
    assert state["batch_limit"] == 24
    with pytest.raises(BenchmarkError):
        apply_limits(state, "minicpm5_1b", 7000, 0)
