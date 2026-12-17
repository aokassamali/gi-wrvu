"""Strict validation comparison of both prompts using only saved B and B2 replies."""

from giwrvu.extract.benchmark import BenchmarkError
from giwrvu.ml.language import SIZES
from giwrvu.ml.stage_a import MODES as KEYS
from giwrvu.ml.sweep import TIE_POINTS
from giwrvu.reports.benchmark import MENTIONS, MODES, _pct, _ratio, _table
from giwrvu.reports.stage_a import score_answers


def fraction(hits, total):
    return f"{_pct(_ratio(hits, total))} ({hits}/{total})" if total else "—"


def validation_table(rows, states, ids, bases, *, superseded=None):
    """Pool the two equal-sized modes for the slices, preserving exact counts."""
    entries, controls, old = [], [], []
    superseded = superseded or {}
    expected = {r["id"] for r in rows}
    for reader, state in (states | superseded).items():
        if any(set(state["answers"][m]) != expected for m in KEYS):
            raise BenchmarkError(f"Check the saved validation IDs for {reader.key}.")
        report, _ = score_answers(rows, state, bases, ids)
        results = [report.runs["As coded", mode] for mode in MODES]
        counts = [r.total.matches for r in results]
        if counts != [state["metrics"][m]["exact"] for m in KEYS]:
            raise BenchmarkError(f"Check the saved exact counts for {reader.key}.")
        no_overlap = [r.groups["alias_overlap", "none"] for r in results]
        row = (
            reader.key,
            "Long" if reader.long else "Short",
            f"{state['micro']} × {state.get('accumulation_steps', 8 // state['micro'])}",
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
        "# Stage B2 · Strict validation exact match",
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
        lines.extend(["## 4-bit control · ineligible", "", *_table(header, controls)])
    if old:
        lines.extend(
            ["## Superseded fits · excluded from selection", "", *_table(header, old)]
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
