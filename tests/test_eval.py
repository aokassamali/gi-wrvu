"""Check the published aggregate tables against the stage notes, without reading data."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PAGE = (ROOT / "docs/EVAL.md").read_text()
NOTES = ROOT / "docs/notes"


def rows(md):
    return [
        [v.strip().replace("**", "") for v in line.strip("|").split("|")]
        for line in md.splitlines()
        if line.startswith("|")
    ]


def table(md):
    return {k: v for k, *v in rows(md)}


def test_headline_matches_frozen_counts_and_readme():
    note = (NOTES / "M6b7.md").read_text()
    typed = table(note.split("### With type")[1].split("### Without type")[0])
    decisions = table(note.split("### Why the matcher")[0])
    for col, reader in enumerate(("Matcher", "Qwen3.5-0.8B", "Qwen3.5-4B")):
        headline = table(PAGE.split("## What counted")[0])[reader]
        assert headline == table((ROOT / "README.md").read_text())[reader]
        assert [v.replace(",", "") for v in headline] == [
            decisions[reader][2],
            typed["Overall"][col],
            typed["alias_overlap none"][col],
            typed["Golden"][col].split()[0],
        ]
    assert "(docs/EVAL.md)" in (ROOT / "README.md").read_text()


def test_sealed_and_agreement_tables():
    note = (NOTES / "M6b7.md").read_text()
    with_type, without = note.split("### Without type")
    both = [
        table(with_type.split("### With type")[1]),
        table(without.split("## Fresh agreement")[0]),
    ]
    data = table(PAGE.split("## Sealed test")[1])
    keys = [
        "Overall",
        "alias_overlap none",
        "alias_overlap some",
        "alias_overlap all",
        "Error · history",
        "Error · not_done",
        "Error · planned",
        "Error · diagnosis read as a procedure",
        "Golden",
    ]
    for key, title in zip(
        keys,
        (
            "Overall",
            "No overlap",
            "Some overlap",
            "All overlap",
            "History errors",
            "Not-done errors",
            "Planned errors",
            "Diagnosis errors",
            "Golden readings",
        ),
        strict=True,
    ):
        assert data[title] == [
            " · ".join(x.split()[0] for x in pair)
            for pair in zip(*(t[key] for t in both), strict=True)
        ]
    agreement = table(note.split("## Fresh agreement")[1].split("## Run records")[0])
    for name in ("4B", "0.8B"):
        assert data[name] == [v.split()[0] for v in agreement["Qwen3.5-" + name]]


def test_sweep_and_validation_tables():
    note = (NOTES / "M6b2.md").read_text()
    b = table(note.split("### Stage B2 results")[1].split("### Overnight")[0])
    large = table(
        note.split("### Verified 20k results")[1].split("Each row represents")[0]
    )
    zero = {
        k: vals[1]
        for k, *vals in rows(note.split("## Stage A diagnosis")[1].split("### Why")[0])
        if vals[0] == "Yes"
    }
    sweep = table(PAGE.split("## Selection before")[1].split("## Sealed test")[0])
    for name, baseline in zero.items():
        short = large.get(name + " short, replacement")
        long = large.get(name + " long")
        assert sweep[name] == [
            baseline,
            *b[name][:2],
            short[2] if short else "—",
            long[2] if long else "—",
        ]
    verified = table((NOTES / "M6b6.md").read_text())
    for key in ("With type", "Without type"):
        assert sweep[key] == verified[key]


def test_aggregate_only():
    assert not re.search(
        r"(?:note_no|row_id|private/|predicted_done|gold_done|also_done_not_written)",
        PAGE,
    )
    assert not re.search(r"\b(?:ercp|eus|upper|colon|sig)_[a-z_]+\b", PAGE)


def test_secondary_fresh_results_and_source_figures():
    frozen = (NOTES / "M6b7.md").read_text()
    decisions = table(frozen.split("### Why the matcher")[0])
    sentence = PAGE.split("Excluding the combined entry gave ")[1].split(". The")[0]
    assert re.findall(r"\d+/36", sentence) == [
        decisions[reader][3].split()[0]
        for reader in ("Matcher", "Qwen3.5-0.8B", "Qwen3.5-4B")
    ]
    checks = {
        "M6b1": ["28.78%", "41.82%", "41.46%", "44.04%"],
        "M6b2": ["65.5%", "0.0002", "rank 8", "alpha 16"],
        "M6b5": ["$0.78"],
        "M6b6": ["$2.22"],
        "M6b7": ["$0.43", "0.713 hours", "$12.26 of $40", "31/37"],
        "M6b8": ["139/155", "37/37", "94", "61"],
    }
    for stage, figures in checks.items():
        source = (NOTES / f"{stage}.md").read_text()
        for value in figures:
            assert value in source and value in PAGE, (stage, value)
