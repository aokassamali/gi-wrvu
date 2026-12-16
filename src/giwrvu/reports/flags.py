"""One vote per case per flag, regardless of how many lines share the flag."""

import json
import sqlite3
from collections import Counter, defaultdict
from contextlib import closing
from dataclasses import dataclass, field
from html import escape
from pathlib import Path

from giwrvu.engine.models import level
from giwrvu.engine.resolve import FLAG_MESSAGES
from giwrvu.settings import DEFAULT_SHEET_CONTEXTS


def cell(value: str) -> str:
    return escape(" ".join(value.split())).replace("|", r"\|").replace("[", r"\[")


@dataclass
class Tally:
    levels: Counter = field(default_factory=Counter)
    flags: Counter = field(default_factory=Counter)
    estimated: Counter = field(default_factory=Counter)

    def shares(self, label, estimate):
        counts = self.estimated if estimate else self.levels
        n = counts.total()
        shares = " | ".join(
            f"{counts[key] / (n or 1):.1%}" for key in ("needs", "check", "clear")
        )
        return f"| {cell(label)} | {n} | {shares} |"


@dataclass
class FlagCensus:
    sheets: dict[str, Tally] = field(default_factory=lambda: defaultdict(Tally))
    total: Tally = field(default_factory=Tally)

    def add(self, sheet, keys, saved_level=None, *, line_flags=()):
        flags = set(keys).union(*line_flags)
        # Answering an unlisted line also resolves its own missing price.
        # Another unpriced line on the same case must still block confirmation.
        remaining = flags - {"check:unreviewed", "needs:unlisted"}
        unpriced = [row for row in line_flags if "needs:manual_value" in row]
        if unpriced and all("needs:unlisted" in row for row in unpriced):
            remaining.discard("needs:manual_value")
        for tally in (self.sheets[sheet], self.total):
            tally.levels[saved_level or level(flags)] += 1
            tally.estimated[level(remaining)] += 1
            tally.flags.update(flags)

    def _levels(self, estimate=False):
        return [
            "| Sheet | Cases | Needs | Check | Clear |",
            "| --- | ---: | ---: | ---: | ---: |",
            *(counts.shares(sheet, estimate) for sheet, counts in self.sheets.items()),
            self.total.shares("Total", estimate),
            "",
        ]

    def markdown(self, *, exclude=()):
        headings = [*(cell(sheet) for sheet in self.sheets), "Total"]
        lines = [
            "## Flags",
            "",
            *self._levels(),
            "### After one-time answers",
            "",
            "Estimate assuming every status check is marked Right every time and every unlisted action has a remembered answer.",
            "",
            *self._levels(estimate=True),
            "### Flags on the original cases",
            "",
            "| Flag | " + " | ".join(headings) + " |",
            "| --- |" + " ---: |" * len(headings),
        ]
        keys = {k for k in FLAG_MESSAGES if k.startswith(("check:", "needs:"))}
        for key in sorted(
            (keys | self.total.flags.keys()) - set(exclude),
            key=lambda k: (-self.total.flags[k], k),
        ):
            counts = [str(t.flags[key]) for t in (*self.sheets.values(), self.total)]
            lines.append(f"| {cell(key)} | " + " | ".join(counts) + " |")
        return "\n".join(lines) + "\n"


def database_flags(path: Path):
    """A log has procedure types instead of spreadsheet names. Read snapshots only."""
    names = {context: label for label, context in DEFAULT_SHEET_CONTEXTS.items()}
    report = FlagCensus()
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        for case_id, family, saved_level, reasons, spans in db.execute(
            "SELECT case_id,family,flag_level,reasons,spans FROM cases ORDER BY case_id"
        ):
            keys = set(json.loads(reasons))
            for part in json.loads(spans):
                keys.update(part["reasons"])
            lines = db.execute(
                "SELECT reasons FROM case_lines WHERE case_id=?", (case_id,)
            )
            report.add(
                names.get(family, "Unknown"),
                keys,
                saved_level,
                line_flags=[json.loads(stored) for (stored,) in lines],
            )
    return report
