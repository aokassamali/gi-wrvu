"""The optional group runs these tests against tiny, invented notes."""

import json

import pytest

pytest.importorskip("numpy")

from giwrvu.extract.reader import Reading
from giwrvu.ml.tfidf import TfidfReader, fit


def notes():
    examples = [
        ("red square", ["piece"]),
        ("blue triangle", ["stamp"]),
        ("triangle and square", ["stamp", "piece"]),
        ("red square", ["piece"]),
    ]
    return [
        {
            "text": text,
            "context": "colon",
            "gold_actions": labels,
            "history_actions": ["other"],
            "planned_actions": [],
            "not_done_actions": [],
        }
        for text, labels in examples
    ]


def test_round_trip_uses_done_labels_and_only_validation_for_tuning(tmp_path):
    train = notes() * 6
    result, reader = fit(train, notes(), {}, seed=7)
    assert result["validation"] == [1.0, 1.0]
    path = tmp_path / "toy.npz"
    reader.save(path)
    loaded = TfidfReader.load(path)
    for row in notes():
        for ctx in ("colon", None):
            text = row["text"]
            assert (
                loaded.read(text, ctx)
                == reader.read(text, ctx)
                == Reading(frozenset(row["gold_actions"]))
            )
    assert "other" not in loaded.actions


def test_context_token_is_used(tmp_path):
    data = [
        {"text": "same", "context": context, "gold_actions": [action]}
        for context, action in (("colon", "piece"), ("egd", "stamp"))
    ]
    _, model = fit(data * 12, data, {}, seed=7)
    assert model.read("same", "colon").actions == {"piece"}
    assert model.read("same", "egd").actions == {"stamp"}


def test_tiny_training_and_comparison_commands(tmp_path):
    import shutil
    from pathlib import Path

    from giwrvu.cli import main

    shutil.copytree(
        Path(__file__).resolve().parents[1] / "sample/catalog", tmp_path / "catalog"
    )
    bank = tmp_path / "bench"
    out = bank / "out"
    out.mkdir(parents=True)
    golden = tmp_path / "tests/golden/golden_cases.json"
    golden.parent.mkdir(parents=True)
    golden.write_text(
        json.dumps(
            {
                "cases": [
                    {
                        "context": "colon",
                        "text": "token",
                        "actions": [{"action_id": "piece"}],
                    }
                ]
            }
        )
    )
    (bank / "action_sets.csv").write_text(
        "context,actions,weight\ncolon,piece,1\ncolon,stamp,1\n"
    )

    def write(name, split, n):
        with (out / name).open("w") as file:
            for i, row in enumerate((notes() * n)[:n]):
                file.write(
                    json.dumps(
                        dict(
                            row,
                            id=f"{split}-{i + 1:06d}",
                            style="bar",
                            distractors=["history"],
                            phrases=[
                                {"action_id": a, "alias_overlap": False}
                                for a in row["gold_actions"]
                            ],
                        )
                    )
                    + "\n"
                )

    write("val.jsonl", "val", 4)
    for n in (12, 24):
        write(f"train-{n}.jsonl", "train", n)
    assert (
        main(
            [
                "bench",
                "train",
                "--reader",
                "tfidf",
                "--sizes",
                "12",
                "24",
                "--seed",
                "7",
            ],
            root=tmp_path,
        )
        == 0
    )
    folder = tmp_path / "private/models/m6b1"
    selection = (folder / "selection.json").read_bytes()
    assert json.loads(selection)["best_size"] == 12
    assert len(list(folder.glob("*.npz"))) == 2
    # Only the final score command has access to a test file.
    write("test.jsonl", "test", 4)
    for reader, flags in [
        ("tfidf", ["--all-sizes"]),
        ("tfidf", ["--size", "12"]),
        ("matcher_then_tfidf", []),
        ("matcher_plus_tfidf", []),
    ]:
        assert (
            main(
                [
                    "bench",
                    "score",
                    "--bench-version",
                    "1",
                    "--reader",
                    reader,
                    "--data",
                    "bench/out/test.jsonl",
                    "--out",
                    "bench/out/report.md",
                    *flags,
                ],
                root=tmp_path,
            )
            == 0
        )
        text = (out / "report.md").read_text()
        assert "With type" in text and "Without type" in text
        if "--all-sizes" in flags:
            for expected in (
                "tfidf 12",
                "tfidf 24",
                "matcher_then_tfidf",
                "matcher_plus_tfidf",
                "Fallback triggers",
                "alias_overlap",
                "agree_tfidf",
                "Learning curve",
                "Distractor",
                "Per-action recall",
            ):
                assert expected in text
    assert (folder / "selection.json").read_bytes() == selection
