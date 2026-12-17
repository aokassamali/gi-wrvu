"""Strict validation comparison of both prompts using only saved B and B2 replies."""

import json
from dataclasses import asdict

from giwrvu.extract.benchmark import BenchmarkError
from giwrvu.ml import sweep
from giwrvu.ml.adapters import BATCH
from giwrvu.ml.language import CANDIDATES, SIZES
from giwrvu.ml.stage_a import MODES as KEYS
from giwrvu.ml.sweep import TIE_POINTS
from giwrvu.reports.benchmark import MENTIONS, MODES, _pct, _ratio, _table
from giwrvu.reports.stage_a import score_answers


def fraction(hits, total):
    return f"{_pct(_ratio(hits, total))} ({hits}/{total})" if total else "—"


def _feed(state):
    micro = state["micro"]
    return f"{micro} × {state.get('accumulation_steps', BATCH // micro)}"


def _scores(reader, state, rows, ids, bases):
    expected = {r["id"] for r in rows}
    if any(set(state["answers"][m]) != expected for m in KEYS):
        raise BenchmarkError(f"Check the saved validation IDs for {reader.key}.")
    report, _ = score_answers(rows, state, bases, ids)
    results = [report.runs["As coded", mode] for mode in MODES]
    counts = [r.total.matches for r in results]
    if counts != [state["metrics"][m]["exact"] for m in KEYS]:
        raise BenchmarkError(f"Check the saved exact counts for {reader.key}.")
    return results, counts


def validation_table(rows, states, ids, bases, *, superseded=None, heading="#"):
    """Pool the two equal-sized modes for the slices, preserving exact counts."""
    entries, controls, old = [], [], []
    superseded = superseded or {}
    for reader, state in (states | superseded).items():
        results, counts = _scores(reader, state, rows, ids, bases)
        no_overlap = [r.groups["alias_overlap", "none"] for r in results]
        row = (
            reader.key,
            "Long" if reader.long else "Short",
            _feed(state),
            *(fraction(c, len(rows)) for c in counts),
            _pct(sum(counts) / (2 * len(rows))),
            fraction(
                sum(m.matches for m in no_overlap), sum(m.cases for m in no_overlap)
            ),
            *(
                fraction(
                    sum(r.errors[k] for r in results),
                    sum(r.mentions[k] for r in results),
                )
                for k in MENTIONS
            ),
        )
        if reader in superseded:
            old.append(row)
        elif reader.variant == "nf4":
            controls.append(row)
        else:
            entries.append((-sum(counts), row))
    header = (
        "Reader",
        "Prompt",
        "Feed × accumulation",
        "With type",
        "Without type",
        "Mean",
        "alias_overlap none",
        "History coded as done",
        "Not-done coded as done",
        "Planned coded as done",
    )
    lines = [
        f"{heading} Stage B2 · Strict validation exact match",
        "",
        "After Stage B validation, the long-prompt ablation made prompt choice part of selection. Each cell uses one seed (7).",
        "",
        f"Both modes use the same {len(rows)} notes. No-overlap exact match and distractor error rates pool both modes. Distractor denominators count mentions.",
        "",
        *_table(
            ("Rank", *header),
            (
                (rank, *row)
                for rank, (_, row) in enumerate(sorted(entries, key=lambda e: e[0]), 1)
            ),
        ),
    ]
    if controls:
        lines.extend(
            [f"{heading}# 4-bit control · ineligible", "", *_table(header, controls)]
        )
    if old:
        lines.extend(
            [
                f"{heading}# Superseded fits · excluded from selection",
                "",
                *_table(header, old),
            ]
        )
    return "\n".join(lines)


def selection_notes(ranked, states, count):
    """Explain the comparison at the promotion boundary, including size ties."""

    def total(reader):
        return sum(states[reader]["metrics"][k]["exact"] for k in KEYS)

    third, fourth = ranked[2:4]
    gap = abs(total(third) - total(fourth)) * 100 / (2 * count)
    rule = f"The {TIE_POINTS:.1f}-point margin reflects the observed variation at 5,000 notes."
    if gap > TIE_POINTS:
        reason = "The gap exceeds the margin, so the higher score wins."
    elif SIZES[third.name] == SIZES[fourth.name]:
        reason = (
            f"Both are in the {SIZES[third.name]}B class, so the higher score wins."
        )
    else:
        reason = "Within the margin, the smaller model wins."
    lines = [
        "## Stage C finalists",
        "",
        "Keep the better prompt per model by mean strict exact match, then select three different models.",
        "",
        *(
            f"{i}. {run.key} · {_pct(total(run) / (2 * count))}"
            for i, run in enumerate(ranked[:3], 1)
        ),
        "",
        f"{rule} Third ({third.key}) and fourth ({fourth.key}) differ by {gap:.1f} points. {reason}",
        "",
    ]
    if all(r.long for r in ranked[:3]):
        lines.append(
            f"All three use the long prompt. Include one short-prompt comparison for {ranked[0].name} at 20,000 notes."
        )
    return "\n".join(lines) + "\n"


def _original_table(runs, rows, ids, bases):
    headings = (
        "Reader",
        "Role",
        "Base",
        "Feed × accumulation",
        "With type",
        "Without type",
        "Mean",
        "Training seconds",
        "Peak MiB",
    )
    entries = []
    for run, state in runs.items():
        _, counts = _scores(run, state, rows, ids, bases)
        entries.append(
            (
                run.key,
                {"nf4": "4-bit control", "long": "Long-prompt ablation"}.get(
                    run.variant, "Short"
                ),
                "NF4" if run.quantized else "bf16",
                _feed(state),
                *(fraction(c, len(rows)) for c in counts),
                _pct(sum(counts) / (2 * len(rows))),
                f"{state['train_seconds']:.1f}",
                state["peak_mib"],
            )
        )
    return "\n".join(
        [
            "## Stage B · Original 5,000-note runs",
            "",
            (
                f"Each run used seed 7 and one epoch. Both modes used the first {len(rows)} notes of the Stage A validation draw. "
                "The six short-prompt runs formed the original ranking. The 4-bit control and long-prompt "
                "ablation used a different feed from the original Qwen3.5-0.8B short run."
            ),
            "",
            *_table(headings, entries),
        ]
    )


def _paired_means(ranked, states, count):
    means = {
        (r.name, r.long): sum(s["metrics"][m]["exact"] for m in KEYS) / (2 * count)
        for r, s in states.items()
        if r.variant != "nf4"
    }
    rows = []
    for r in ranked:
        short, long = means[r.name, False], means[r.name, True]
        rows.append(
            (
                CANDIDATES[r.name].repo.split("/")[-1],
                _pct(short),
                _pct(long),
                f"{100 * (long - short):+.1f}",
            )
        )
    return _table(
        ("Model", "Short mean", "Long mean", "Long minus short, points"), rows
    )


def validation_sections(root, rows, ids, bases):
    """Read only the 5k runs named by completed validation selections."""
    sections = {}
    sample = sweep.digest([rows, bases])
    original = sweep.plan("B")
    originals = {}
    for stage in ("B", "B2"):
        path = sweep.output(root, stage, "selection")
        if not path.is_file():
            break
        manifest = json.loads(path.read_text())
        if manifest["sample"] != sample:
            raise BenchmarkError(f"Check the Stage {stage} validation sample.")
        runs = original
        if stage == "B2":
            configs = manifest["configurations"]
            runs = [sweep.Run(**v["run"]) for v in configs.values()]
            expected = original + sweep.plan("B2")
            if len(runs) != len(expected) or {
                sweep.Run(r.name, r.size, r.rate, r.variant) for r in runs
            } != set(expected):
                raise BenchmarkError("Check the Stage B2 prompt pairs.")
        states = {}
        for run in runs:
            source = "B" if run in original else "B2"
            saved = sweep.output(root, source, run.key)
            state = json.loads(saved.read_text())
            if (
                not state.get("complete")
                or not state.get("trained")
                or state["run"] != asdict(run)
                or state["signature"] != manifest["signatures"][run.key]
                or (
                    stage == "B2"
                    and sweep.configuration(stage, run, state) != configs[run.key]
                )
            ):
                raise BenchmarkError(
                    f"Check the saved validation record for {run.key}."
                )
            states[run] = state
        if stage == "B":
            originals = states
            sections[stage] = _original_table(states, rows, ids, bases)
        else:
            ranked = [sweep.Run(**v) for v in manifest["ranked"]]
            if manifest["tie_points"] != TIE_POINTS or manifest["finalists"] != [
                r.key for r in ranked[:3]
            ]:
                raise BenchmarkError("Check the Stage B2 selection.")
            old = {r: s for r, s in originals.items() if r not in states}
            table = validation_table(
                rows, states, ids, bases, superseded=old, heading="##"
            )
            sections[stage] = "\n".join(
                [
                    table,
                    "### Prompt comparison by model",
                    "",
                    "The paired means use the selected feed for each run. Separate feed-size experiments are excluded.",
                    "",
                    *_paired_means(ranked, states, len(rows)),
                    selection_notes(ranked, states, len(rows)),
                ]
            )
    return sections
