"""Measure local matcher coverage. Only aggregate counts go to the terminal."""

import csv
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import TextIO

from giwrvu.catalog import Catalog
from giwrvu.engine.coding import code_match
from giwrvu.extract.matcher import Matcher
from giwrvu.preferences import saved_comparisons, saved_reviews
from giwrvu.refdata.fee_schedule import DEFAULT_RELEASE
from giwrvu.reports.flags import FlagCensus
from giwrvu.reports.flags import cell as _cell
from giwrvu.settings import DEFAULT_SHEET_CONTEXTS, CodingSettings

LOWER_SITE = re.compile(
    r"\b(?:colon|rectal|rectum|sigmoid|cecal|cecum|ascending|transverse|descending)\b",
    re.IGNORECASE,
)


def context_for_sheet(
    sheet: str, text: str, sheet_contexts: dict[str, str] | None = None
) -> str:
    name = sheet.strip().casefold()
    for label, context in (sheet_contexts or DEFAULT_SHEET_CONTEXTS).items():
        if label.strip().casefold() == name:
            return context
    return "colon" if LOWER_SITE.search(text) else "egd"


@dataclass
class Counts:
    cases: int = 0
    explicit: int = 0
    coded: int = 0
    no_unmapped: int = 0
    fully_mapped: int = 0
    history_mentions: int = 0

    def row(self, label: str) -> str:
        denominator = self.cases or 1
        return (
            f"| {_cell(label)} | {self.cases} | {self.explicit / denominator:.1%} "
            f"| {self.coded / denominator:.1%} | {self.no_unmapped / denominator:.1%} "
            f"| {self.fully_mapped / denominator:.1%} | {self.history_mentions / denominator:.1%} |"
        )


@dataclass
class Coverage:
    flags: FlagCensus = field(default_factory=FlagCensus)
    total: Counts = field(default_factory=Counts)
    sheets: dict[str, Counts] = field(default_factory=lambda: defaultdict(Counts))
    unmapped: Counter[str] = field(default_factory=Counter)
    not_coded: Counter[str] = field(default_factory=Counter)
    history: Counter[str] = field(default_factory=Counter)
    history_actions: dict[str, set[str]] = field(
        default_factory=lambda: defaultdict(set)
    )

    def markdown(self) -> str:
        lines = [
            "# Matcher coverage",
            "",
            "A fully mapped case has neither unmapped words nor uncoded context phrases.",
            "",
            "| Sheet | Cases | With an explicit coded action | With a coded action including implied ones | No unmapped text | Fully mapped | With check:history_mention |",
            "| --- | ---: | ---: | ---: | ---: | ---: | ---: |",
            *(counts.row(sheet) for sheet, counts in self.sheets.items()),
            self.total.row("Total"),
            "",
        ]
        for label, phrases in (
            ("unmapped", self.unmapped),
            ("not_coded", self.not_coded),
        ):
            lines.extend(
                [
                    f"## Most common {label} phrases",
                    "",
                    "| Phrase | Count |",
                    "| --- | ---: |",
                    *(
                        f"| {_cell(phrase)} | {count} |"
                        for phrase, count in phrases.most_common(100)
                    ),
                    "",
                ]
            )
        lines.extend(
            [
                "## Most common history spans naming an action",
                "",
                "| History span | Count | Action IDs |",
                "| --- | ---: | --- |",
            ]
        )
        for text, count in self.history.most_common(50):
            ids = ", ".join(sorted(self.history_actions[text]))
            lines.append(f"| {_cell(text)} | {count} | {_cell(ids)} |")
        return "\n".join(lines) + "\n\n" + self.flags.markdown()


def measure(
    source: TextIO,
    catalog: Catalog,
    sheet_contexts: dict[str, str] | None = None,
    *,
    settings=None,
    database=None,
) -> Coverage:
    reader = csv.DictReader(source, strict=True)
    if not {"sheet", "year", "text"}.issubset(reader.fieldnames or []):
        raise ValueError("Missing coverage columns.")
    matcher = Matcher(catalog)
    report = Coverage()
    reviewed = saved_reviews(database)
    comparisons = saved_comparisons(database)
    coding = settings or CodingSettings()
    for row in reader:
        if None in row or None in row.values():
            raise ValueError("Malformed coverage row.")
        context = context_for_sheet(row["sheet"], row["text"], sheet_contexts)
        result = matcher.match(row["text"], context)
        case = code_match(
            result,
            catalog,
            coding,
            database=database,
            reviewed=reviewed,
            comparisons=comparisons,
            release=settings.fee_schedule_release if settings else DEFAULT_RELEASE,
            mode=settings.credit_mode if settings else "full",
        )
        keys = set(case.flags)
        for dropped in case.dropped:
            keys.update(dropped.line.flags)
        report.flags.add(row["sheet"], keys)
        coded = [
            action for action in result.actions if action.action_id in matcher.coded_ids
        ]
        explicit = any(action.origin != "implied" for action in coded)
        mentioned = "check:history_mention" in result.flags
        for counts in (report.total, report.sheets[row["sheet"]]):
            counts.cases += 1
            counts.explicit += explicit
            counts.coded += bool(coded)
            counts.no_unmapped += not result.unmapped
            counts.fully_mapped += not (result.unmapped or result.not_coded)
            counts.history_mentions += mentioned
        for past in result.history:
            if past.action_ids:
                text = " ".join(past.text.casefold().split())
                report.history[text] += 1
                report.history_actions[text].update(past.action_ids)
        for phrases, gaps in (
            (report.unmapped, result.unmapped),
            (report.not_coded, result.not_coded),
        ):
            phrases.update(" ".join(gap.text.casefold().split()) for gap in gaps)
    return report


def write_coverage(
    catalog: Catalog,
    source: Path,
    out: Path,
    private: Path,
    sheet_contexts: dict[str, str] | None = None,
    *,
    settings=None,
    database=None,
) -> Counts:
    private = private.resolve()
    if source.resolve() == out.resolve() or (
        source.resolve().is_relative_to(private)
        and not out.resolve().is_relative_to(private)
    ):
        raise ValueError("Choose a separate private report path.")
    with source.open(encoding="utf-8-sig", newline="") as data:
        report = measure(
            data, catalog, sheet_contexts, settings=settings, database=database
        )
    out.parent.mkdir(parents=True, exist_ok=True)
    # Write a user-only file and replace the previous report only after success.
    with NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=out.parent, delete_on_close=False
    ) as tmp:
        tmp.write(report.markdown())
        tmp.close()
        Path(tmp.name).replace(out)
    return report.total
