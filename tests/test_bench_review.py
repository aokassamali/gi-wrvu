"""Exercise the private review commands only with synthetic files."""

import codecs
import csv
import json
import shutil
from pathlib import Path

import pytest

from giwrvu.cli import main

SOURCE = "private/data/case_text.csv"
SHEET = "private/review/review_sheet.csv"
ANSWERS = "private/review/review_answers.json"
HEADERS = [
    "Row ID",
    "Procedure type",
    "Her text",
    "App read this as",
    "Right? (y/n)",
    "If not, what was done",
    "Comment",
]


@pytest.fixture
def root(tmp_path):
    sample = Path(__file__).resolve().parents[1] / "sample"
    shutil.copytree(sample / "catalog", tmp_path / "catalog")
    data = (tmp_path / SOURCE).parent
    data.mkdir(parents=True)
    (data / "settings.toml").write_text(
        (sample / "settings.example.toml").read_text() + '\nShapes = "colon"\n'
    )
    return tmp_path


def source(root, cases):
    with (root / SOURCE).open("w", encoding="utf-8-sig", newline="") as file:
        writer = csv.writer(file)
        writer.writerow(["sheet", "year", "text", "unused"])
        for name, text in cases:
            writer.writerow([name, 2099, text, "never copy"])


def export(root, hard=120, clean=40, seed=7, out=SHEET):
    return main(
        [
            "bench",
            "review-sheet",
            "--input",
            SOURCE,
            "--out",
            str(out),
            "--hard",
            str(hard),
            "--clean",
            str(clean),
            "--seed",
            str(seed),
        ],
        root=root,
    )


def read_sheet(root):
    assert (root / SHEET).read_bytes().startswith(codecs.BOM_UTF8)
    with (root / SHEET).open(encoding="utf-8-sig", newline="") as file:
        reader = csv.reader(file)
        assert next(reader) == HEADERS
        return list(reader)


def test_proportional_sample_prioritizes_flags_and_blinds_the_mix(root, capsys):
    cases = [
        ("Shapes", "odd"),
        ("Shapes", "triangl"),
        ("Shapes", "token | odd"),
        ("Shapes", "prior triangle | token | attempted double token | odd"),
        ("Shapes", "prior triangle | token | attempted double token"),
        ("Shapes", "token | attempted triangle | odd"),
        ("EGD", "odd"),
        ("EGD", "prior token | choice | attempted token | odd"),
        ("EGD", "token | odd"),
    ] + [("Shapes", "token")] * 10
    source(root, cases)
    assert export(root, hard=4, clean=3) == 0
    assert capsys.readouterr().out == "Hard rows: 4\nClean rows: 3\nTotal rows: 7\n"
    rows = read_sheet(root)
    ids = [int(row[0]) for row in rows]
    # Six and three eligible rows give each sheet three and one places respectively.
    assert len(rows) == len(set(ids)) == 7
    assert {i for i in ids if i <= 9} == {
        1,
        4,
        5,
        8,
    }  # The diagnosis-only check now adds a flag on row 1.
    assert any(i > 9 for i in ids[:4]) and any(i <= 9 for i in ids[4:])
    for row in rows:
        sheet, text = cases[int(row[0]) - 1]
        assert row[1] == ("Colonoscopy" if sheet == "Shapes" else "EGD")
        assert row[2] == text
        assert row[4:] == ["", "", ""]
    assert next(row[3] for row in rows if row[0] == "4").splitlines() == [
        "Done — Piece",
        "Not done — Stamp",
        "Planned — None",
        "History — Combine",
    ]
    raw = (root / SHEET).read_bytes()
    for word in (
        b"check:",
        b"needs:",
        b"Z000",
        b"never copy",
        b"_diagnostic",
        b"hard",
        b"clean",
    ):
        assert word not in raw
    assert export(root, hard=4, clean=3) == 0
    assert (root / SHEET).read_bytes() == raw
    assert export(root, hard=4, clean=3, seed=9) == 0
    assert (root / SHEET).read_bytes() != raw


def test_reading_flags_qualify_including_typo_alone(root):
    hard = [
        "odd",
        "token odd",
        "token | odd",
        "prior triangle | token",
        "attempted token",
        "triangl",
    ]
    clean = ["token", "double token", "token | red"]
    source(root, [("Shapes", text) for text in hard + clean + ["  "]])
    assert export(root, clean=0) == 0
    assert sorted(row[2] for row in read_sheet(root)) == sorted(hard)
    assert export(root, hard=0) == 0
    assert sorted(row[2] for row in read_sheet(root)) == sorted(clean)


def test_multiline_text_repeat_actions_and_only_clean_pool(root):
    source(
        root, [("Shapes", "token,\ntriangle"), ("Shapes", "token | attempted token")]
    )
    assert export(root) == 0
    by_text = {row[2]: row[3] for row in read_sheet(root)}
    assert "Piece" in by_text["token,\ntriangle"]
    assert (
        by_text["token | attempted token"]
        == "Done — Piece\nNot done — Piece\nPlanned — None\nHistory — None"
    )
    source(root, [("Shapes", "token")])
    assert export(root) == 0
    assert len(read_sheet(root)) == 1


def test_export_refuses_path_escape_and_input_overwrite(root, capsys):
    source(root, [("Shapes", "secret")])
    original = (root / SOURCE).read_bytes()
    (root / "private/link").symlink_to(root, target_is_directory=True)
    for out in [
        "public.csv",
        "private/../public.csv",
        "private/link/public.csv",
        SOURCE,
    ]:
        assert export(root, out=out) == 1
    assert not (root / "public.csv").exists()
    assert (root / SOURCE).read_bytes() == original
    output = capsys.readouterr()
    assert "secret" not in output.out + output.err


def fill(root, answers):
    with (root / "filled.csv").open("w", encoding="utf-8-sig", newline="") as file:
        writer = csv.writer(file)
        writer.writerow([*HEADERS, "unrelated"])
        for item, answer, correction, comment in answers:
            writer.writerow(
                [
                    item,
                    "Shapes",
                    "hidden",
                    "private reading",
                    answer,
                    correction,
                    comment,
                    "discard me",
                ]
            )


def collect(root):
    return main(["bench", "review-import", "--input", "filled.csv"], root=root)


def test_import_counts_stores_only_the_answers_and_preserves_other_ids(root, capsys):
    fill(
        root,
        [
            ("10", " y ", "", ""),
            ("2", "YES", "", "café"),
            ("3", "N", "revised, words", "private comment"),
            ("4", "nO", "two\nlines", ""),
            ("5", "?", "", "maybe"),
            ("6", "", "", ""),
        ],
    )
    assert collect(root) == 0
    output = capsys.readouterr()
    assert output.out == "Right: 2\nWrong: 2\nUnsure: 1\nBlank: 1\n"
    assert output.err == ""
    data = (root / ANSWERS).read_text()
    assert all(s not in data for s in ("hidden", "private reading", "discard me"))
    stored = json.loads(data)
    assert stored["10"]["answer"] == "right"
    assert stored["2"]["comment"] == "café"
    assert stored["3"] == {
        "answer": "wrong",
        "correction": "revised, words",
        "comment": "private comment",
    }
    assert stored["4"]["correction"] == "two\nlines"
    assert stored["5"]["answer"] == "unsure"
    assert stored["6"]["answer"] == "blank"
    fill(root, [("5", "Yes", "", "")])
    assert collect(root) == 0
    second = json.loads((root / ANSWERS).read_text())
    assert len(second) == 6 and second["5"]["answer"] == "right"


def test_bad_imports_leave_previous_file_intact_and_never_echo_text(root, capsys):
    fill(root, [("1", "y", "", "")])
    assert collect(root) == 0
    original = (root / ANSWERS).read_bytes()
    for row in [
        ("2", "secret", "", ""),
        ("1", "no", "secret", ""),
        ("2", "n", "secret 12345678", ""),
    ]:
        fill(root, [("1", "no", "secret", ""), row])
        assert collect(root) == 1
        assert (root / ANSWERS).read_bytes() == original
        output = capsys.readouterr()
        assert "secret" not in output.out + output.err


def test_import_cannot_follow_private_review_link_outside_private(root):
    (root / "private/review").symlink_to(root, target_is_directory=True)
    fill(root, [("1", "n", "secret", "")])
    assert collect(root) == 1
    assert not (root / "review_answers.json").exists()


def test_spreadsheet_text_does_not_expose_codes_or_evaluate_formulas(root):
    source(root, [("Shapes", "=token Z0002 check:typo"), ("Shapes", "+token")])
    assert export(root) == 0
    for row in read_sheet(root):
        assert row[2].startswith("'")
        assert "Z0002" not in row[2] and "check:typo" not in row[2]


def test_export_checks_free_text_before_writing(root, capsys):
    source(root, [("Shapes", "token 12345678")])
    assert export(root) == 1
    assert not (root / SHEET).exists()
    output = capsys.readouterr()
    assert "12345678" not in output.out + output.err


def test_full_size_sheet_round_trip_after_sorting_in_a_spreadsheet(root, capsys):
    source(
        root,
        [("Shapes", "odd")] * 100
        + [("EGD", "token | unknown")] * 50
        + [("Shapes", "triangle")] * 70,
    )
    assert export(root) == 0
    assert (
        capsys.readouterr().out == "Hard rows: 120\nClean rows: 40\nTotal rows: 160\n"
    )
    rows = read_sheet(root)
    assert len({row[0] for row in rows}) == 160
    assert sum(int(row[0]) <= 100 for row in rows) == 80
    assert sum(100 < int(row[0]) <= 150 for row in rows) == 40
    assert sum(int(row[0]) > 150 for row in rows) == 40
    rows.sort(key=lambda row: int(row[0]))
    with (root / "filled.csv").open("w", encoding="utf-8", newline="") as file:
        writer = csv.writer(file)
        writer.writerow(HEADERS)
        for i, row in enumerate(rows):
            row[4] = ("y", "No", "?", "")[i % 4]
            writer.writerow(row)
    assert collect(root) == 0
    assert capsys.readouterr().out == "Right: 40\nWrong: 40\nUnsure: 40\nBlank: 40\n"
    saved = json.loads((root / ANSWERS).read_text())
    assert len(saved) == 160
    assert saved[rows[1][0]]["answer"] == "wrong"


def test_equal_sheet_remainders_favor_the_more_flagged_reading(root):
    source(
        root,
        [("Shapes", "odd"), ("EGD", "prior token | choice | attempted token | odd")],
    )
    assert export(root, hard=1) == 0
    assert [row[0] for row in read_sheet(root)] == ["2"]
