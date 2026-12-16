"""Local case intake. All lines in a submission pass the privacy check together."""

import json
import sqlite3
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from giwrvu.catalog import CONTEXTS, SPECIAL, Catalog, load_catalog
from giwrvu.engine.coding import code_match
from giwrvu.engine.models import (
    CodedCase,
    MatchResult,
    Reason,
    Unmapped,
    flag_keys,
    level,
)
from giwrvu.extract.matcher import Matcher
from giwrvu.preferences import comparison_answers, reviewed_rows
from giwrvu.privacy import Finding, identifiers
from giwrvu.refdata.fee_schedule import DATABASE_PATH
from giwrvu.settings import PROJECT_ROOT, Settings, load_settings

MIGRATION = Path(__file__).parent / "migrations/004_case_log.sql"


@contextmanager
def connect(database: Path):
    with closing(sqlite3.connect(database)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        yield db


def initialize(database: Path, site_name: str = "Local site") -> None:
    database.parent.mkdir(parents=True, exist_ok=True)
    with connect(database) as db:
        db.executescript(MIGRATION.read_text(encoding="utf-8"))
        if not any(
            c["name"] == "review_state" for c in db.execute("PRAGMA table_info(cases)")
        ):
            db.executescript(
                MIGRATION.with_name("005_review.sql").read_text(encoding="utf-8")
            )
        if not any(
            c["name"] == "links" for c in db.execute("PRAGMA table_info(case_lines)")
        ):
            db.executescript(
                MIGRATION.with_name("008_line_evidence.sql").read_text(encoding="utf-8")
            )
        if not any(
            c["name"] == "duration_minutes"
            for c in db.execute("PRAGMA table_info(cases)")
        ):
            db.executescript(
                MIGRATION.with_name("009_month.sql").read_text(encoding="utf-8")
            )
        for name in ("006_review_preferences.sql", "007_comparison_answers.sql"):
            db.executescript(MIGRATION.with_name(name).read_text(encoding="utf-8"))
        db.execute(
            "INSERT INTO sites(name) SELECT ? WHERE NOT EXISTS (SELECT 1 FROM sites)",
            (site_name,),
        )


@dataclass
class IntakeResult:
    case_ids: list[int] = field(default_factory=list)
    findings: list[Finding] = field(default_factory=list)


def _spans(match: MatchResult, case: CodedCase):
    """Snapshot matcher offsets. No string searches are needed to redisplay them."""
    spans = []

    def add(kind, span, flags=(), ids=()):
        spans.append(
            {
                "class": kind,
                "start": span[0],
                "end": span[1],
                "action_ids": ids,
                "reasons": flags,
                "level": level(flags),
            }
        )

    for action in match.actions:
        if action.span and action.action_id != "_ignore":
            flags = []
            for line in [*case.lines, *(drop.line for drop in case.dropped)]:
                if action.span in line.spans:
                    flags.extend(line.flags)
            flags.extend(
                flag_keys([r for r in case.reasons if r.action_id == action.action_id])
            )
            kind = "not_coded" if action.action_id in SPECIAL else "coded"
            add(kind, action.span, list(dict.fromkeys(flags)), [action.action_id])
            for marker in action.markers:
                add("coded", marker.span, flags, [action.action_id])
        for size in action.size_notes:
            add("size", size.span, ids=[action.action_id])
    for size in match.size_notes:
        add("size", size.span)
    for past in match.history:
        add(
            "history",
            past.span,
            ["check:history_mention"] if past.action_ids else [],
            past.action_ids,
        )
    for gap in match.unmapped:
        add("unmapped", gap.span, ["needs:unmapped"])
    for gap in match.extra:
        add("extra", gap.span, ["check:extra_words"])
    for gap in match.not_coded:
        add("not_coded", gap.span, ["check:not_coded"])
    return sorted(spans, key=lambda part: part["start"])


def _decimal(value):
    return str(value) if value is not None else None


def _save_lines(db, case_id, case, release):
    def save(line, amount=None, drop=None):
        links = {}
        for reason in line.reasons:
            if reason.pair:
                links.setdefault(reason.key, []).append(reason.pair)
        spans = list(line.spans)
        for action in case.actions:
            if action.span in line.spans:
                spans.extend(marker.span for marker in action.markers)
        db.execute(
            """INSERT INTO case_lines (
                case_id, code, modifiers, units, wrvu_full, wrvu_credited, release,
                origin, action_id, label, comparator_code, flag_level, reasons, spans,
                dropped, drop_reason, included_by, review_key, links, family_base, wrvu_adjusted
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                case_id,
                line.code,
                json.dumps(line.modifiers),
                line.units,
                _decimal(amount.full) if amount else None,
                _decimal(amount.credited) if amount else None,
                release,
                line.origin,
                line.action_ids[0],
                line.label,
                line.comparator or None,
                line.level,
                json.dumps(line.flags),
                json.dumps(sorted(set(spans))),
                drop is not None,
                drop.reason.key if drop else None,
                drop.included_by if drop else None,
                line.review_key,
                json.dumps(links),
                amount.family_base if amount else None,
                _decimal(amount.adjusted) if amount else None,
            ),
        )

    for index, line in enumerate(case.lines):
        save(line, case.valuation.lines[index] if case.valuation else None)
    for dropped in case.dropped:
        save(dropped.line, drop=dropped)


def save_case(
    db, raw, site_id, day, match, case, settings, *, case_id=None, state=None
):
    """Replace just the computed snapshot on review, leaving notes and status alone."""
    state = state or {}
    spans = _spans(match, case)
    flags = [*case.flags, *(key for part in spans for key in part["reasons"])]
    flags.extend(key for drop in case.dropped for key in drop.line.flags)
    actions = case.actions
    indications = [
        raw[slice(*a.span)] for a in actions if a.action_id == "_indication" and a.span
    ]
    minutes = next((a.attrs["minutes"] for a in actions if "minutes" in a.attrs), None)
    screening = next(
        (a.attrs["screening"] for a in actions if "screening" in a.attrs), None
    )
    defaults = {
        line.review_key.partition("/")[0]
        for line in [*case.lines, *(d.line for d in case.dropped)]
        if any(r.key in {"saved_default", "saved_default_51"} for r in line.reasons)
    }
    details = [
        {
            "action_id": a.action_id,
            "attrs": a.attrs,
            "origin": a.origin,
            "context": a.context,
            "source": a.reference,
            "by_default": a.reference in defaults,
            "issues": flag_keys(
                [r for r in case.reasons if r.action_id == a.action_id]
            ),
            "span": a.span,
        }
        for a in actions
    ]
    cursor = db.execute(
        """INSERT INTO cases (
            service_date, site_id, family, raw_text, indication, screening, details,
            sedation_minutes, flag_level, reasons, spans, release, credit_mode, credited_unrounded,
            case_id, review_state, extent_reached
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(case_id) DO UPDATE SET
            family=excluded.family, indication=excluded.indication, screening=excluded.screening,
            details=excluded.details, sedation_minutes=excluded.sedation_minutes,
            flag_level=excluded.flag_level, reasons=excluded.reasons, spans=excluded.spans,
            credited_unrounded=excluded.credited_unrounded, review_state=excluded.review_state,
            extent_reached=excluded.extent_reached""",
        (
            day,
            site_id,
            match.context,
            raw,
            " | ".join(indications) or None,
            state.get("screening", screening),
            json.dumps(details),
            minutes,
            level(flags),
            json.dumps(flag_keys(case.reasons)),
            json.dumps(spans),
            settings.fee_schedule_release,
            settings.credit_mode,
            _decimal(case.valuation.credited_unrounded) if case.valuation else None,
            case_id,
            json.dumps(state),
            state.get("extent_reached"),
        ),
    )
    if case_id is None:
        case_id = cursor.lastrowid
    else:
        db.execute("DELETE FROM case_lines WHERE case_id=?", (case_id,))
    _save_lines(db, case_id, case, settings.fee_schedule_release)
    return case_id


def _read_cases(matcher, text, context, findings):
    """An accepted date or long number is context, never a procedure count."""
    remaining = iter(findings)
    finding = next(remaining, None)
    offset = 0
    for line in text.splitlines(keepends=True):
        raw = line.splitlines()[0]
        masked = list(raw)
        notes = []
        while finding and finding.start < offset + len(raw):
            start, end = finding.start - offset, finding.end - offset
            notes.append(Unmapped(raw[start:end], (start, end)))
            # Non-word padding keeps offsets and the end of a history span.
            masked[start:end] = "#" * (end - start)
            finding = next(remaining, None)
        offset += len(line)
        if not raw.strip():
            continue
        match = matcher.match("".join(masked), context)
        notes = [
            note
            for note in notes
            if not any(
                p.span[0] <= note.span[0] and p.span[1] >= note.span[1]
                for p in (*match.history, *match.not_coded)
            )
        ]
        if notes:
            match.not_coded.extend(notes)
            if "check:not_coded" not in match.flags:
                match.reasons.append(
                    Reason(
                        "check:not_coded",
                        "Review the accepted text left out of coding.",
                    )
                )
        yield raw, match


def intake(
    text: str,
    site_id: int,
    service_date: date,
    context: str | None = None,
    *,
    accepted=(),
    database: Path = PROJECT_ROOT / DATABASE_PATH,
    catalog: Catalog | None = None,
    settings: Settings | None = None,
) -> IntakeResult:
    """Return pending findings or commit one draft per non-empty line atomically."""
    findings = identifiers(text)
    if any(f.token not in accepted for f in findings):
        return IntakeResult(findings=findings)
    if context is not None and context not in CONTEXTS:
        raise ValueError("Choose a valid procedure type.")
    if not text.strip():
        raise ValueError("Enter at least one case.")
    if isinstance(service_date, str):
        service_date = date.fromisoformat(service_date)
    settings = settings or load_settings()
    catalog = catalog or load_catalog()
    matcher = Matcher(catalog)
    day = service_date.isoformat()[
        : {"day": 10, "month": 7, "year": 4}[settings.date_precision]
    ]
    result = IntakeResult()
    initialize(database)
    with connect(database) as db:
        if not db.execute("SELECT 1 FROM sites WHERE site_id=?", (site_id,)).fetchone():
            raise ValueError("Choose a site.")
        reviewed = reviewed_rows(db)
        comparisons = comparison_answers(db)
        for raw, match in _read_cases(matcher, text, context, findings):
            case = code_match(
                match,
                catalog,
                settings,
                database=database,
                service_date=service_date,
                release=settings.fee_schedule_release,
                mode=settings.credit_mode,
                reviewed=reviewed,
                comparisons=comparisons,
            )
            result.case_ids.append(
                save_case(
                    db,
                    raw,
                    site_id,
                    day,
                    match,
                    case,
                    settings,
                    state={"context": context},
                )
            )
    return result
