"""The benchmark uses invented text and never touches the working case log."""

import json
import shutil
import sqlite3
from pathlib import Path

import pytest

from giwrvu.catalog import load_catalog
from giwrvu.cli import main
from giwrvu.refdata.fee_schedule import DATABASE_PATH

ROOT = Path(__file__).resolve().parents[1]
TEST = "bench/out/test.jsonl"
TRAIN = "bench/out/train.jsonl"
VAL = "bench/out/val.jsonl"
DISTRACTORS = ("history", "not-done", "planned", "size", "filler", "typo")


@pytest.fixture
def root(tmp_path):
    shutil.copytree(ROOT / "sample/catalog", tmp_path / "catalog")
    bank = tmp_path / "bench"
    bank.mkdir()
    (bank / "action_sets.csv").write_text(
        "context,actions,weight\ncolon,piece;stamp,5\ncolon,combine,1\n"
        "colon,piece;extra,1000\n"
    )
    (bank / "phrases_test.csv").write_text(
        "action_id,context,phrase,tier\n"
        "piece,colon,another token,over\n"
        "stamp,colon,many tokens,under\n"
        "combine,colon,three sides,under\n"
        "colon_diagnostic,colon,first step,under\n"
        "timer,colon,fifth shape,under\n"
        "scope,egd,forbidden,under\n"
    )
    (bank / "frames.csv").write_text(
        "kind,context,value\n"
        "style,any,bar:{ind} | {proc} | {acts_bar}\n"
        'style,any,"comma:{proc}, {acts_comma}"\n'
        "style,any,sentence:{proc} with {acts_and} for {ind}\n"
        "style,any,report:{ind}. {acts_sentences}\n"
        "ind,colon,circle\nproc,colon,shapes\n"
        "history_marker,any,previous\nnegation,any,attempted {x}\n"
        "planned,any,later {x} tomorrow\n"
        "size,any,2 cm\nfiller,any,spare words\n"
    )
    return tmp_path


def build(root, *flags, seed=7, split="test", out=TEST, n=80):
    return main(
        [
            "bench",
            "build",
            "--bench-version",
            "1",
            "--split",
            split,
            "--n",
            str(n),
            "--seed",
            str(seed),
            "--out",
            out,
            *flags,
        ],
        root=root,
    )


def rows(root, path=TEST):
    return [json.loads(line) for line in (root / path).read_text().splitlines()]


def switches(**values):
    return [
        item
        for name in DISTRACTORS
        for item in ("--" + name, str(values.get(name.replace("-", "_"), 1)))
    ]


def test_seeded_file_and_dropped_sets(root, capsys):
    assert build(root) == 0
    assert "Dropped 1" in capsys.readouterr().out
    data = (root / TEST).read_bytes()
    assert build(root) == 0
    assert (root / TEST).read_bytes() == data
    assert build(root, seed=11) == 0
    assert (root / TEST).read_bytes() != data
    cases = rows(root)
    assert len({case["id"] for case in cases}) == len(cases) == 80
    assert {tuple(c["gold_actions"]) for c in cases} == {
        ("piece", "stamp"),
        ("combine",),
    }
    assert sum("piece" in c["gold_actions"] for c in cases) > 50


def test_source_phrases_overlap_and_styles(root):
    assert (
        build(
            root, *switches(history=0, not_done=0, planned=0, size=0, filler=0, typo=0)
        )
        == 0
    )
    examples = {c["style"]: c for c in rows(root) if len(c["gold_actions"]) == 2}
    assert {key: c["text"] for key, c in examples.items()} == {
        "bar": "circle | shapes | another token | many tokens",
        "comma": "shapes, another token, many tokens",
        "sentence": "shapes with another token and many tokens for circle",
        "report": "circle. another token. many tokens.",
    }
    for case in examples.values():
        assert not case["distractors"]
        assert [(p["tier"], p["alias_overlap"]) for p in case["phrases"]] == [
            ("over", True),
            ("under", False),
        ]


@pytest.mark.parametrize("off", [None, *DISTRACTORS])
def test_switches_and_distractor_truth(root, off):
    options = {off.replace("-", "_"): 0} if off else {}
    assert build(root, *switches(**options)) == 0
    for case in rows(root):
        assert set(case["distractors"]) == {
            d.replace("-", "_") for d in DISTRACTORS if d != off
        }
        assert (
            (off != "history")
            == bool(case["history_actions"])
            == ("previous " in case["text"])
        )
        assert (
            (off != "not-done")
            == bool(case["not_done_actions"])
            == ("attempted " in case["text"])
        )
        assert (off != "size") == ("2 cm" in case["text"])
        if off == "typo":
            assert "spare words" in case["text"]
        assert (off != "planned") == bool(case["planned_actions"])
        if off != "planned":
            suffix = {"bar": " | ", "comma": ", "}.get(case["style"], ". ")
            assert suffix + "later " in case["text"]
            assert case["text"].rstrip(".").endswith(" tomorrow")
            plan = next(p for p in case["phrases"] if p["role"] == "planned")
            assert [plan["action_id"]] == case["planned_actions"]
            assert (
                plan["tier"]
                and plan["phrase"]
                and isinstance(plan["alias_overlap"], bool)
            )
        distractors = (
            case["history_actions"] + case["not_done_actions"] + case["planned_actions"]
        )
        assert len(distractors) == len(set(distractors))
        assert not set(case["gold_actions"]).intersection(distractors)
        assert "scope" not in distractors
        assert {p["action_id"] for p in case["phrases"]} == set(
            case["gold_actions"] + distractors
        )


def test_train_uses_its_own_bank_and_stops_before_overwriting_on_a_leak(root, capsys):
    assert build(root, split="train", out=TRAIN) == 0
    assert {p["tier"] for c in rows(root, TRAIN) for p in c["phrases"]} == {
        "alias",
        "label",
    }
    path = root / "bench/phrases_train.csv"
    path.write_text("action_id,context,phrase\npiece,colon,square\npiece,colon,star\n")
    assert build(root, split="train", out=TRAIN) == 0
    assert {p["tier"] for c in rows(root, TRAIN) for p in c["phrases"]} == {
        "alias",
        "label",
        "train",
    }
    previous = (root / TRAIN).read_bytes()
    path.write_text("action_id,context,phrase,tier\npiece,colon,Many  TOKENS,train\n")
    assert build(root, split="train", out=TRAIN) == 1
    assert "held-out" in capsys.readouterr().err
    assert (root / TRAIN).read_bytes() == previous


def test_training_and_leak_check_reject_a_new_alias(root):
    from giwrvu.extract.benchmark import check_aliases

    check_aliases(root / "bench", load_catalog(root / "catalog"))
    with (root / "catalog/aliases.csv").open("a") as output:
        output.write("colon,three sides,combine,,,\n")
    with pytest.raises(ValueError, match="held-out"):
        check_aliases(root / "bench", load_catalog(root / "catalog"))
    assert build(root, split="train", out=TRAIN) == 1
    assert not (root / TRAIN).exists()


def test_held_out_bank_is_separate_from_the_catalog():
    from giwrvu.extract.benchmark import check_aliases

    check_aliases(ROOT / "bench", load_catalog(ROOT / "catalog"))


def test_output_stays_under_bench_out(root):
    assert build(root, out="bench/out/../lost.jsonl") == 1
    assert not (root / "bench/lost.jsonl").exists()
    (root / "bench/out").symlink_to(root / "catalog", target_is_directory=True)
    assert build(root) == 1
    assert not (root / "catalog/test.jsonl").exists()


def test_agree_counts_only_confirmed_text_matches_in_a_synthetic_database(root, capsys):
    database = root / DATABASE_PATH
    database.parent.mkdir(parents=True)
    source = database.parent / "case_text.csv"
    source.write_text("sheet,year,text\na,2027,first\na,2027,first\na,2027,second\n")
    with sqlite3.connect(database) as db:
        db.execute("CREATE TABLE cases(raw_text TEXT, status TEXT)")
        db.executemany(
            "INSERT INTO cases VALUES (?, ?)",
            [("first", "confirmed"), ("second", "draft"), ("unrelated", "confirmed")],
        )
    db.close()
    assert main(["bench", "agree", "--input", str(source)], root=root) == 0
    result = capsys.readouterr()
    assert result.out == "Cases: 3\nConfirmed: 1\n"
    assert not result.err
    source.write_text("oops\nsecret\n")
    assert main(["bench", "agree", "--input", str(source)], root=root) == 1
    result = capsys.readouterr()
    assert "secret" not in result.out + result.err


@pytest.mark.parametrize("invalid", ["{acts_bar}", ":{acts_bar}", "bar:"])
def test_unnamed_or_empty_style_stops_the_build(root, invalid, capsys):
    with (root / "bench/frames.csv").open("a") as f:
        f.write(f"style,any,{invalid}\n")
    assert build(root) == 1
    assert "frames.csv row" in capsys.readouterr().err
    assert not (root / TEST).exists()


def test_new_alias_for_a_different_action_also_fails(root):
    from giwrvu.extract.benchmark import check_aliases

    with (root / "catalog/aliases.csv").open("a") as f:
        f.write("egd,MANY TOKENS,scope,,,\n")
    with pytest.raises(ValueError, match="held-out"):
        check_aliases(root / "bench", load_catalog(root / "catalog"))


def test_matcher_reader_separates_history_flags_and_abstentions(root):
    from giwrvu.extract.reader import MatcherReader

    reader = MatcherReader(load_catalog(root / "catalog"))
    answer = reader.read(
        "previous triangle | token | attempted double token | red", "colon"
    )
    assert answer.actions == {"piece", "stamp", "colon_diagnostic"}
    assert answer.history == {"combine"}
    assert not answer.planned
    assert answer.flag_aware().actions == {"piece", "colon_diagnostic"}
    assert answer.flag_aware().not_done == {"stamp"}
    assert not answer.abstained
    assert reader.read("something unknown").abstained
    assert reader.read("something unknown", "colon").abstained
    repeat = reader.read("token | attempted token", "colon")
    assert "piece" in repeat.flag_aware().actions
    assert "piece" in repeat.flag_aware().not_done


def test_no_planned_step_when_alternatives_used_up(root):
    (root / "bench/action_sets.csv").write_text(
        "context,actions,weight\ncolon,piece;stamp,1\n"
    )
    (root / "bench/phrases_test.csv").write_text(
        "action_id,context,phrase,tier\npiece,colon,circle,test\n"
        "stamp,colon,square,test\ncombine,colon,triangle edge,test\n"
    )
    assert build(root, *switches(history=1, not_done=0)) == 0
    for note in rows(root):
        assert not note["planned_actions"] and "planned" not in note["distractors"]
    assert build(root, *switches(history=0, not_done=0)) == 0
    assert all(note["planned_actions"] == ["combine"] for note in rows(root))


def test_score_command_includes_golden_and_examples_across_styles(root, capsys):
    golden = root / "tests/golden/golden_cases.json"
    golden.parent.mkdir(parents=True)
    golden.write_text(
        json.dumps(
            {
                "cases": [
                    {
                        "context": "colon",
                        "text": "token",
                        "actions": [
                            {"action_id": "piece"},
                            {"action_id": "colon_diagnostic"},
                        ],
                    }
                ]
            }
        )
    )
    assert build(root, n=160) == 0
    out = "bench/out/report-matcher.md"
    args = [
        "bench",
        "score",
        "--bench-version",
        "1",
        "--reader",
        "matcher",
        "--data",
        TEST,
        "--out",
        out,
    ]
    assert main(args, root=root) == 0
    stdout = capsys.readouterr().out
    assert "Golden" in stdout and "1/1" in stdout
    assert "As coded" in stdout and "Flag-aware" in stdout
    report = (root / out).read_text()
    assert (
        "alias_overlap" in report and "Confusions" in report and "Per action" in report
    )
    examples = report.split("## Failed examples")[1]
    assert examples.count("| test-") == 60
    assert all(
        f"| {style} |" in examples for style in ("bar", "comma", "sentence", "report")
    )
    assert r"\|" in examples
    assert main([*args[:-1], TEST], root=root) == 1
    assert len(rows(root)) == 160


def test_training_partitions_exclude_each_others_held_out_words(root):
    from giwrvu.extract.benchmark import _words

    bank = root / "bench"
    (bank / "action_sets.csv").write_text(
        "context,actions,weight\ncolon,piece;stamp,1\ncolon,combine,1\n"
    )
    (bank / "phrases_train.csv").write_text(
        "action_id,context,phrase\n"
        + "".join(
            f"{action},colon,{prefix}{i}\n"
            for action, prefix in [("piece", "violet"), ("stamp", "orange")]
            for i in range(18)
        )
        + "stamp,colon,ORANGE1\n"
    )
    assert build(root, split="train", out=TRAIN, n=400) == 0
    assert build(root, split="val", out=VAL, n=120) == 0
    train, validation = rows(root, TRAIN), rows(root, VAL)
    held = {_words(p["phrase"]) for c in validation for p in c["phrases"]}
    assert len(held) == 6  # 3 of each of the two sets of 20 unique phrases.
    assert all(c["gold_actions"] == ["piece", "stamp"] for c in validation)
    assert any(c["gold_actions"] == ["combine"] for c in train)
    for case in train:
        assert not any(word in _words(case["text"]) for word in held)
        assert not {_words(p["phrase"]) for p in case["phrases"]} & held
    for case in train + validation:
        assert not any(
            s in _words(case["text"])
            for s in (
                " another token ",
                " many tokens ",
                " three sides ",
                " first step ",
            )
        )
        assert case["labels"] == {
            "done": case["gold_actions"],
            "history": case["history_actions"],
            "not_done": case["not_done_actions"],
            "planned": case["planned_actions"],
        }
    first = (root / VAL).read_bytes()
    assert build(root, split="val", out=VAL, n=120) == 0
    assert (root / VAL).read_bytes() == first
    assert build(root, split="val", out=VAL, n=120, seed=8) == 0
    assert {_words(p["phrase"]) for c in rows(root, VAL) for p in c["phrases"]} != held


@pytest.mark.parametrize("split", ["train", "val"])
def test_rendered_text_check_across_phrase_boundary(root, split, capsys):
    (root / "bench/phrases_train.csv").write_text(
        "action_id,context,phrase\npiece,colon,lilac\nstamp,colon,white\n"
    )
    (root / "bench/frames.csv").write_text(
        "kind,context,value\nstyle,any,bar:{ind} | {proc} | {acts_bar}\n"
        "ind,colon,three\nproc,colon,sides\n"
    )
    assert (
        build(
            root,
            *switches(history=0, not_done=0, planned=0, size=0, filler=0, typo=0),
            split=split,
            out=TRAIN,
        )
        == 1
    )
    assert "held-out" in capsys.readouterr().err
    assert not (root / TRAIN).exists()


def test_shared_only_wording_stays_on_one_side_across_contexts(root):
    from giwrvu.catalog import Alias, Catalog
    from giwrvu.extract.benchmark import _phrases

    aliases = [
        Alias(context, word, action, {}, "", "")
        for context, action in [("egd", "scope"), ("colon", "piece")]
        for word in ("blue square", "yellow star", "orange circle")
    ]
    # Both actions have the very same three choices. Reserve one jointly.
    shared = Catalog({}, aliases)
    train, held = _phrases(root / "bench", shared, "train", 7, {})
    val, same = _phrases(root / "bench", shared, "val", 7, {})
    assert held == same and len(held) == 1
    assert val["colon"]["piece"][0].phrase == val["egd"]["scope"][0].phrase
    assert len(train["colon"]["piece"]) == len(train["egd"]["scope"]) == 2
    assert {p.phrase for p in train["colon"]["piece"]}.isdisjoint(
        p.phrase for p in val["egd"]["scope"]
    )
