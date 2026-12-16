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

    def shares(self, label):
        n = self.levels.total()
        shares = " | ".join(
            f"{self.levels[key] / (n or 1):.1%}" for key in ("needs", "check", "clear")
        )
        return f"| {cell(label)} | {n} | {shares} |"


@dataclass
class FlagCensus:
    sheets: dict[str, Tally] = field(default_factory=lambda: defaultdict(Tally))
    total: Tally = field(default_factory=Tally)

    def add(self, sheet, keys, saved_level=None):
        flags = set(keys)
        for tally in (self.sheets[sheet], self.total):
            tally.levels[saved_level or level(flags)] += 1
            tally.flags.update(flags)

    def markdown(self):
        headings = [*(cell(sheet) for sheet in self.sheets), "Total"]
        lines = [
            "## Flags",
            "",
            "| Sheet | Cases | Needs | Check | Clear |",
            "| --- | ---: | ---: | ---: | ---: |",
            *(counts.shares(sheet) for sheet, counts in self.sheets.items()),
            self.total.shares("Total"),
            "",
            "| Flag | " + " | ".join(headings) + " |",
            "| --- |" + " ---: |" * len(headings),
        ]
        keys = {k for k in FLAG_MESSAGES if k.startswith(("check:", "needs:"))}
        for key in sorted(
            keys | self.total.flags.keys(), key=lambda k: (-self.total.flags[k], k)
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
            for (stored,) in db.execute(
                "SELECT reasons FROM case_lines WHERE case_id=?", (case_id,)
            ):
                keys.update(json.loads(stored))
            report.add(names.get(family, "Unknown"), keys, saved_level)
    return report
