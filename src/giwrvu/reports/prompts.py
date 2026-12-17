"""Strict validation comparison of both prompts using only saved B and B2 replies."""

from giwrvu.extract.benchmark import BenchmarkError
from giwrvu.ml.stage_a import MODES as KEYS
from giwrvu.reports.benchmark import MENTIONS, MODES, _pct, _ratio, _table
from giwrvu.reports.stage_a import score_answers


def fraction(hits, total):
    return f"{_pct(_ratio(hits, total))} ({hits}/{total})" if total else "—"


def validation_table(rows, states, ids, bases):
    """Pool the two equal-sized modes for the slices, preserving exact counts."""
    entries = []
    expected = {r["id"] for r in rows}
    for reader, state in states.items():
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
        entries.append((reader.variant == "nf4", -sum(counts), row))
    lines = [
        "# Stage B2 · Strict validation exact match",
        "",
        "After Stage B validation, the long-prompt ablation made prompt choice part of selection. Each cell uses one seed (7) and the same 2 × 4 feed. The third/fourth margin is 4.0 percentage points because the observed 5k spread was about four points.",
        "",
        f"Both modes use the same {len(rows)} notes. No-overlap exact match and distractor error rates pool both modes. Distractor denominators count mentions. The 4-bit control is ineligible for promotion.",
        "",
        *_table(
            (
                "Rank",
                "Reader",
                "Prompt",
                "With type",
                "Without type",
                "Mean",
                "alias_overlap none",
                "History coded as done",
                "Not-done coded as done",
                "Planned coded as done",
            ),
            (
                ("Control" if control else rank, *row)
                for rank, (control, _, row) in enumerate(
                    sorted(entries, key=lambda e: e[:2]), 1
                )
            ),
        ),
    ]
    return "\n".join(lines)
