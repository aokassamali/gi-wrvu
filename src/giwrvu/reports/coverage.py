"""Measure local matcher coverage. Only aggregate counts go to the terminal."""

import csv
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field, replace
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import TextIO

from giwrvu.agreements import saved_agreements
from giwrvu.catalog import Catalog
from giwrvu.engine.coding import code_match
from giwrvu.extract.matcher import Matcher
from giwrvu.extract.scopes import year
from giwrvu.preferences import saved_coding_defaults, saved_comparisons, saved_reviews
from giwrvu.refdata.fee_schedule import DEFAULT_RELEASE, loaded_releases
from giwrvu.refdata.ncci import latest_edits
from giwrvu.reports.flags import FlagCensus
from giwrvu.reports.flags import cell as _cell
from giwrvu.settings import DEFAULT_SHEET_CONTEXTS, CodingSettings

REFERENCE_FLAGS = {"check:ncci_unavailable", "check:fees_unavailable"}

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
    disagreements: Counter = field(default_factory=Counter)
    total: Counts = field(default_factory=Counts)
    sheets: dict[str, Counts] = field(default_factory=lambda: defaultdict(Counts))
    unmapped: Counter[str] = field(default_factory=Counter)
    not_coded: Counter[str] = field(default_factory=Counter)
    extra: Counter[str] = field(default_factory=Counter)
    release_message: str = ""
    references: list[str] = field(default_factory=list)
    history: Counter[str] = field(default_factory=Counter)
    history_actions: dict[str, set[str]] = field(
        default_factory=lambda: defaultdict(set)
    )

    def markdown(self) -> str:
        lines = [
            "# Matcher coverage",
            "",
            _cell(self.release_message),
            *self.references,
            "",
            "A fully mapped case has no unmapped words, extra words or uncoded context phrases.",
            "",
            "| Sheet | Cases | With an explicit coded action | With a coded action including implied ones | No unmapped text | Fully mapped | With check:history_mention |",
            "| --- | ---: | ---: | ---: | ---: | ---: | ---: |",
            *(counts.row(sheet) for sheet, counts in self.sheets.items()),
            self.total.row("Total"),
            "",
        ]
        for label, phrases in (
            ("unmapped", self.unmapped),
            ("extra", self.extra),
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
        return "\n".join(lines) + "\n\n" + self.flags.markdown(exclude=REFERENCE_FLAGS)


def _select_release(database, requested, settings):
    available = loaded_releases(database)
    latest = next((name for name in available if name != "SAMPLE"), None)
    if requested:
        return requested, "selected by --release", requested in available
    if latest:
        return latest, "newest loaded non-sample release", True
    if settings:
        release = settings.fee_schedule_release
        source = "configured"
    else:
        release = "SAMPLE" if "SAMPLE" in available else DEFAULT_RELEASE
        source = "default"
    return release, f"{source}, no non-sample release loaded", release in available


def measure(
    source: TextIO,
    catalog: Catalog,
    sheet_contexts: dict[str, str] | None = None,
    *,
    settings=None,
    database=None,
    release=None,
    second_done=None,
    review_load=None,
) -> Coverage:
    reader = csv.DictReader(source, strict=True)
    if not {"sheet", "year", "text"}.issubset(reader.fieldnames or []):
        raise ValueError("Missing coverage columns.")
    matcher = Matcher(catalog)
    report = Coverage()
    reviewed = saved_reviews(database)
    comparisons = saved_comparisons(database)
    agreed = saved_agreements(database)
    coding = saved_coding_defaults(database, settings or CodingSettings())
    personal = []
    if review_load is not None:
        from giwrvu import labels
        from giwrvu.intake import connect

        with connect(database, read_only=True) as db:
            if (
                settings
                and db.execute(
                    "SELECT 1 FROM sqlite_schema WHERE name='app_settings'"
                ).fetchone()
            ):
                from giwrvu.contract import read_contract

                coding = replace(
                    coding, credit_mode=read_contract(db, settings).credit_mode
                )
            if db.execute(
                "SELECT 1 FROM sqlite_schema WHERE name='personal_aliases'"
            ).fetchone():
                personal = db.execute(
                    """SELECT context,phrase,action_id,from_holdout
                       FROM personal_aliases ORDER BY alias_id DESC"""
                ).fetchall()
    release, why, loaded = _select_release(database, release, settings)
    report.release_message = (
        f"Fee schedule {release} ({why}{'' if loaded else ', unavailable'})."
    )
    edits = latest_edits(database)
    missing = []
    if not loaded:
        missing.append("fee schedule")
    if not edits.pairs:
        missing.append("bundling pairs")
    if not edits.limits:
        missing.append("unit limits")
    report.references.append(f"Reference quarter {edits.quarter or 'unavailable'}.")
    if missing:
        report.references.append(
            "**Missing reference data** — " + ", ".join(missing) + "."
        )
    for index, row in enumerate(reader, 1):
        if None in row or None in row.values():
            raise ValueError("Malformed coverage row.")
        context = context_for_sheet(row["sheet"], row["text"], sheet_contexts)
        active = matcher
        if personal and (hits := labels.personal(personal, catalog, row["text"])):
            active = Matcher(labels.augmented(catalog, row["text"], hits))
        result = active.match(row["text"], context, case_year=year(row["year"]))
        case = code_match(
            result,
            catalog,
            coding,
            database=database,
            reviewed=reviewed,
            comparisons=comparisons,
            agreements=agreed,
            release=release,
            coverage_edits=edits,
            mode=coding.credit_mode if settings else "full",
        )
        line_flags = [line.flags for line in case.lines] + [
            d.line.flags for d in case.dropped
        ]
        flags = set(case.flags) - REFERENCE_FLAGS
        disagreement = None
        if second_done is not None:
            disagreement = set(second_done[str(index)]) != set(case.reading["Done"])
        if disagreement:
            report.disagreements[context] += 1
            flags.add("needs:readers_disagree")
        if review_load is not None:
            review_load.record(
                index,
                row["text"],
                result,
                case,
                replace(coding, fee_schedule_release=release),
                disagreement,
                catalog,
                database if loaded else None,
            )
        report.flags.add(row["sheet"], flags, line_flags=line_flags)
        coded = [
            action
            for action in result.actions
            if not action.not_done and action.action_id in matcher.coded_ids
        ]
        explicit = any(action.origin != "implied" for action in coded)
        mentioned = "check:history_mention" in result.flags
        for counts in (report.total, report.sheets[row["sheet"]]):
            counts.cases += 1
            counts.explicit += explicit
            counts.coded += bool(coded)
            counts.no_unmapped += not result.unmapped
            counts.fully_mapped += not (
                result.unmapped or result.extra or result.not_coded
            )
            counts.history_mentions += mentioned
        for past in result.history:
            if past.action_ids:
                text = " ".join(past.text.casefold().split())
                report.history[text] += 1
                report.history_actions[text].update(past.action_ids)
        for phrases, gaps in (
            (report.unmapped, result.unmapped),
            (report.extra, result.extra),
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
    release=None,
) -> Coverage:
    private = private.resolve()
    if source.resolve() == out.resolve() or (
        source.resolve().is_relative_to(private)
        and not out.resolve().is_relative_to(private)
    ):
        raise ValueError("Choose a separate private report path.")
    with source.open(encoding="utf-8-sig", newline="") as data:
        report = measure(
            data,
            catalog,
            sheet_contexts,
            settings=settings,
            database=database,
            release=release,
        )
    out.parent.mkdir(parents=True, exist_ok=True)
    # Write a user-only file and replace the previous report only after success.
    with NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=out.parent, delete_on_close=False
    ) as tmp:
        tmp.write(report.markdown())
        tmp.close()
        Path(tmp.name).replace(out)
    return report
