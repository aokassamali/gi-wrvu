"""Check the published aggregate tables against the stage notes, without reading data."""

import re
from math import comb, sqrt
from pathlib import Path
from statistics import NormalDist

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
        frozen = decisions[reader][2]
        hits, n = map(int, frozen.split()[0].split("/"))
        z = NormalDist().inv_cdf(0.975)
        centre = (hits + z * z / 2) / (n + z * z)
        half = z * sqrt(hits * (n - hits) / n + z * z / 4) / (n + z * z)
        assert [v.replace(",", "") for v in headline] == [
            f"{frozen} · {centre - half:.2%}–{centre + half:.2%}",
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
        a, b = map(int, data[name][3:5])
        paired = 2 * sum(comb(a + b, i) for i in range(min(a, b) + 1)) / 2 ** (a + b)
        assert f"{a} versus {b} (p = {paired:.4f})" in PAGE


def test_error_categories_and_combined_reader_totals():
    categories = rows(PAGE.split("## Error categories")[1].split("## ")[0])[2:]
    assert len(categories) == 10
    assert categories[-1] == ["Total misses", "5", "8"]
    for i, reader in enumerate(("Matcher", "Qwen3.5-4B"), 1):
        misses = sum(int(row[i]) for row in categories[:-1])
        assert misses == int(categories[-1][i])
        headline = table(PAGE.split("## What counted")[0])[reader][0]
        assert int(headline.split("/")[0]) + misses == 37
    assert "all 5 matcher misses" in PAGE


def test_deployed_result_keeps_the_frozen_pair_separate():
    runtime = (NOTES / "M6c.md").read_text()
    development = (NOTES / "M6c_1.md").read_text()
    section = PAGE.split("## Deployed reader")[1].split("## Compute")[0]
    for figure in ["Q4_K_M", "2.55 GiB", "95.73%", "0.446"]:
        assert figure in runtime and figure in section
    pairs = table(section)
    for key in ("Frozen matcher + adapter", "Current matcher + GGUF"):
        assert pairs[key] == table(development)[key]
        m, r, agree, right, diff, first, second, both, neither = (
            int(item.split("/")[0]) for item in pairs[key]
        )
        assert agree + diff == 37
        assert diff == first + second + both + neither
        assert right + first + both == m and right + second + both == r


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
