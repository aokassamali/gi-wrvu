"""Measure local matcher coverage. Only aggregate counts go to the terminal."""

import csv
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from html import escape
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import TextIO

from giwrvu.catalog import Catalog
from giwrvu.extract.matcher import Matcher


def _cell(value: str) -> str:
    # Keep case fragments in one Markdown cell, including any markup-like text.
    return escape(" ".join(value.split())).replace("|", r"\|").replace("[", r"\[")


@dataclass
class Counts:
    cases: int = 0
    coded: int = 0
    fully_mapped: int = 0

    def row(self, label: str) -> str:
        denominator = self.cases or 1
        return (
            f"| {_cell(label)} | {self.cases} | {self.coded / denominator:.1%} "
            f"| {self.fully_mapped / denominator:.1%} |"
        )


@dataclass
class Coverage:
    total: Counts = field(default_factory=Counts)
    sheets: dict[str, Counts] = field(default_factory=lambda: defaultdict(Counts))
    phrases: Counter[str] = field(default_factory=Counter)

    def markdown(self) -> str:
        lines = [
            "# Matcher coverage",
            "",
            "A fully mapped case has at least one coded action and no unmatched text.",
            "",
            "| Sheet | Cases | With a coded action | Fully mapped |",
            "| --- | ---: | ---: | ---: |",
            *(counts.row(sheet) for sheet, counts in self.sheets.items()),
            self.total.row("Total"),
            "",
            "## Most common unmapped phrases",
            "",
            "| Phrase | Count |",
            "| --- | ---: |",
            *(
                f"| {_cell(phrase)} | {count} |"
                for phrase, count in self.phrases.most_common(150)
            ),
        ]
        return "\n".join(lines) + "\n"


def measure(source: TextIO, catalog: Catalog) -> Coverage:
    reader = csv.DictReader(source, strict=True)
    if not {"sheet", "year", "text"}.issubset(reader.fieldnames or []):
        raise ValueError("Missing coverage columns.")
    matcher = Matcher(catalog)
    coded_ids = {
        key
        for key, rows in catalog.actions.items()
        if any(row.code and row.units_rule != "none" for row in rows)
    }
    report = Coverage()
    for row in reader:
        if None in row or None in row.values():
            raise ValueError("Malformed coverage row.")
        result = matcher.match(row["text"])
        coded = any(action.action_id in coded_ids for action in result.actions)
        for counts in (report.total, report.sheets[row["sheet"]]):
            counts.cases += 1
            counts.coded += coded
            counts.fully_mapped += coded and not result.unmapped
        report.phrases.update(
            " ".join(gap.text.casefold().split()) for gap in result.unmapped
        )
    return report


def write_coverage(catalog: Catalog, source: Path, out: Path, private: Path) -> Counts:
    private = private.resolve()
    if source.resolve() == out.resolve() or (
        source.resolve().is_relative_to(private)
        and not out.resolve().is_relative_to(private)
    ):
        raise ValueError("Choose a separate private report path.")
    with source.open(encoding="utf-8-sig", newline="") as data:
        report = measure(data, catalog)
    out.parent.mkdir(parents=True, exist_ok=True)
    # Write a user-only file and replace the previous report only after success.
    with NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=out.parent, delete_on_close=False
    ) as tmp:
        tmp.write(report.markdown())
        tmp.close()
        Path(tmp.name).replace(out)
    return report.total
