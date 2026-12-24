"""Local case intake. All lines in a submission pass the privacy check together."""

import json
import sqlite3
from contextlib import closing, contextmanager
from dataclasses import dataclass, field, replace
from datetime import date
from pathlib import Path
from threading import Lock

from giwrvu import hospital_credit, labels
from giwrvu.agreements import read_agreements
from giwrvu.catalog import CONTEXTS, SPECIAL, Catalog, load_catalog
from giwrvu.contract import read_contract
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
from giwrvu.preferences import coding_defaults, comparison_answers, reviewed_rows
from giwrvu.privacy import Finding, identifiers
from giwrvu.refdata.fee_schedule import DATABASE_PATH
from giwrvu.settings import PROJECT_ROOT, Settings, load_settings

MIGRATION = Path(__file__).parent / "migrations/004_case_log.sql"


@contextmanager
def connect(database: Path, *, read_only=False):
    path = database.resolve().as_uri() + "?mode=ro" if read_only else database
    with closing(sqlite3.connect(path, uri=read_only)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        db.execute("PRAGMA secure_delete = ON")
        yield db


def initialize(
    database: Path, site_name: str = "Local site", *, use_golden_settings=False
) -> bool:
    """Return whether this call created the case log, even in a preloaded fee database."""
    database.parent.mkdir(parents=True, exist_ok=True)
    with connect(database) as db:
        new_log = not db.execute(
            "SELECT 1 FROM sqlite_schema WHERE name='cases'"
        ).fetchone()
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
        for name in (
            "006_review_preferences.sql",
            "007_comparison_answers.sql",
            "011_hospital_months.sql",
            "012_hospital_lines.sql",
            "014_credentials.sql",
            "015_readings.sql",
            "016_feedback.sql",
            "017_feedback_messages.sql",
            "018_hospital_values.sql",
        ):
            db.executescript(MIGRATION.with_name(name).read_text(encoding="utf-8"))
        if not any(
            c["name"] == "sent_at"
            for c in db.execute("PRAGMA table_info(feedback_receipts)")
        ):
            db.executescript(
                MIGRATION.with_name("019_sharing_receipts.sql").read_text(
                    encoding="utf-8"
                )
            )
        if "technical" not in {
            c["name"] for c in db.execute("PRAGMA table_info(feedback_messages)")
        }:
            db.executescript(
                MIGRATION.with_name("020_feedback_details.sql").read_text(
                    encoding="utf-8"
                )
            )
        if not db.execute("SELECT 1 FROM sqlite_schema WHERE name='visits'").fetchone():
            db.executescript(
                MIGRATION.with_name("010_visits.sql").read_text(encoding="utf-8")
            )
        if not db.execute(
            "SELECT 1 FROM sqlite_schema WHERE name='agreed_values'"
        ).fetchone():
            db.executescript(
                MIGRATION.with_name("013_agreed_values.sql").read_text(encoding="utf-8")
            )
        if new_log and not use_golden_settings:
            db.execute(
                "INSERT OR IGNORE INTO app_settings VALUES ('coding.separate_service_modifier','by_situation')"
            )
        db.execute(
            "INSERT INTO sites(name) SELECT ? WHERE NOT EXISTS (SELECT 1 FROM sites)",
            (site_name,),
        )
        return new_log


@dataclass
class IntakeResult:
    case_ids: list[int] = field(default_factory=list)
    previews: list[tuple[dict, list[dict]]] = field(default_factory=list, repr=False)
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
            if action.action_id == "_included":
                flags = [key for key in flags if key in action.flags]
            kind = "not_coded" if action.action_id in SPECIAL else "coded"
            if action.not_done:
                kind = "not_done"
            add(kind, action.span, list(dict.fromkeys(flags)), [action.action_id])
            if action.alias_note and action.alias_flag in flags:
                spans[-1]["note"] = action.alias_note
            for marker in action.markers:
                add("coded", marker.span, flags, [action.action_id])
        for size in action.size_notes:
            add("size", size.span, ids=[action.action_id])
    for size in match.size_notes:
        add("size", size.span)
    for plan in match.planned:
        add(
            "planned",
            plan.span,
            ["check:planned_mention"] if plan.action_ids else [],
            plan.action_ids,
        )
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


def _line_rows(case, release):
    def prepare(line, amount=None, drop=None):
        links = {}
        for reason in line.reasons:
            if reason.pair:
                links.setdefault(reason.key, []).append(reason.pair)
        spans = list(line.spans)
        for action in case.actions:
            if action.span in line.spans:
                spans.extend(marker.span for marker in action.markers)
        return {
            "code": line.code,
            "modifiers": json.dumps(line.modifiers),
            "units": line.units,
            "wrvu_full": _decimal(amount.full) if amount else None,
            "wrvu_credited": _decimal(amount.credited) if amount else None,
            "wrvu_adjusted": _decimal(amount.adjusted) if amount else None,
            "release": release,
            "origin": line.origin,
            "action_id": line.action_ids[0],
            "label": line.label,
            "comparator_code": line.comparator or None,
            "agreed_wrvu": _decimal(line.agreed_wrvu),
            "agreed_on": line.agreed_on,
            "flag_level": line.level,
            "reasons": json.dumps(line.flags),
            "spans": json.dumps(sorted(set(spans))),
            "dropped": drop is not None,
            "drop_reason": drop.reason.key if drop else None,
            "included_by": drop.included_by if drop else None,
            "review_key": line.review_key,
            "links": json.dumps(links),
            "family_base": amount.family_base if amount else None,
        }

    for index, line in enumerate(case.lines):
        yield prepare(line, case.valuation.lines[index] if case.valuation else None)
    for dropped in case.dropped:
        yield prepare(dropped.line, drop=dropped)


def _case_row(raw, site_id, day, match, case, settings, state):
    """Prepare the same evidence for a saved draft or an in-memory preview."""
    state = dict(state or {}, reading=case.reading)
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
            "attempt": "check:attempted" in a.flags,
            "sp": next(
                (
                    h.span
                    for h in match.sp_done
                    if a.action_id in h.action_ids
                    and "check:sp_read_as_done" in a.flags
                ),
                None,
            ),
            "issues": flag_keys(
                [r for r in case.reasons if r.action_id == a.action_id]
            ),
            "span": a.span,
        }
        for a in actions
    ]
    return {
        "service_date": day,
        "site_id": site_id,
        "family": match.context,
        "raw_text": raw,
        "indication": " | ".join(indications) or None,
        "screening": state.get("screening", screening),
        "details": json.dumps(details),
        "sedation_minutes": minutes,
        "flag_level": level(flags),
        "reasons": json.dumps(flag_keys(case.reasons)),
        "spans": json.dumps(spans),
        "release": settings.fee_schedule_release,
        "credit_mode": settings.credit_mode,
        "credited_unrounded": _decimal(case.valuation.credited_unrounded)
        if case.valuation
        else None,
        "review_state": json.dumps(state),
        "extent_reached": state.get("extent_reached"),
    }


def _insert(table, row):
    # Column names come only from _case_row and _line_rows. Bind every value.
    placeholders = ", ".join(":" + key for key in row)
    return f"INSERT INTO {table} ({', '.join(row)}) VALUES ({placeholders})"


# A removed line can still belong to an in-memory Undo step. SQLite otherwise
# reuses the highest deleted number, even for an unrelated new draft.
_line_numbers: dict[Path, int] = {}
_line_lock = Lock()


def _reserve_lines(db, database, count):
    highest = db.execute("SELECT coalesce(max(line_id),0) FROM case_lines").fetchone()[
        0
    ]
    path = database.resolve()
    # A Medicare refresh can prepare another copy of this log concurrently.
    with _line_lock:
        start = max(highest, _line_numbers.get(path, 0))
        _line_numbers[path] = start + count
    return start + 1


def save_case(
    db, raw, site_id, day, match, case, settings, *, database, case_id=None, state=None
):
    """Replace just the computed snapshot on review, leaving notes and status alone."""
    row = _case_row(raw, site_id, day, match, case, settings, state)
    row["case_id"] = case_id
    if case_id is None:
        if not db.in_transaction:
            db.execute("BEGIN IMMEDIATE")
        row["case_id"] = db.execute(
            """SELECT max(coalesce((SELECT CAST(value AS INTEGER) FROM app_settings
                                    WHERE name='next_case_id'),1),
                          coalesce((SELECT max(case_id)+1 FROM cases),1))"""
        ).fetchone()[0]
    cursor = db.execute(
        _insert("cases", row)
        + """
        ON CONFLICT(case_id) DO UPDATE SET
            family=excluded.family, indication=excluded.indication, screening=excluded.screening,
            details=excluded.details, sedation_minutes=excluded.sedation_minutes,
            flag_level=excluded.flag_level, reasons=excluded.reasons, spans=excluded.spans,
            release=excluded.release, credit_mode=excluded.credit_mode,
            credited_unrounded=excluded.credited_unrounded, review_state=excluded.review_state,
            extent_reached=excluded.extent_reached""",
        row,
    )
    start = _reserve_lines(db, database, len(case.lines) + len(case.dropped))
    if case_id is None:
        case_id = cursor.lastrowid
    else:
        db.execute("DELETE FROM case_lines WHERE case_id=?", (case_id,))
    for number, line in enumerate(
        _line_rows(case, settings.fee_schedule_release), start
    ):
        line.update(case_id=case_id, line_id=number)
        db.execute(_insert("case_lines", line), line)
    return case_id


def _read_cases(matcher, text, context, findings, *, split=True, case_year=None):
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
        match = matcher.match("".join(masked), context, case_year=case_year)
        if split:
            exams = [
                (a.span[0], a.context)
                for a in match.actions
                if a.span
                and a.context in {"eus", "ercp"}
                and a.action_id not in SPECIAL
            ]
            if len({c for _, c in exams}) == 2:
                first = exams[0][1]
                boundary = next(i for i, c in exams if c != first)
                # Keep local offsets and avoid re-splitting a previously stored entry.
                for left, right, c in (
                    (0, boundary, context),
                    (boundary, len(raw), None),
                ):
                    part = raw[left:right]
                    local = identifiers(part)
                    yield from _read_cases(
                        matcher, part, c, local, split=False, case_year=case_year
                    )
                continue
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
    preview: bool = False,
    use_contract: bool = False,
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
    day = service_date.isoformat()[
        : {"day": 10, "month": 7, "year": 4}[settings.date_precision]
    ]
    result = IntakeResult()
    if not preview:
        initialize(database)
    with connect(database, read_only=preview) as db:
        # Keep the checks, valuation and save on one side of a Medicare switch.
        db.execute("BEGIN" if preview else "BEGIN IMMEDIATE")
        if not db.execute("SELECT 1 FROM sites WHERE site_id=?", (site_id,)).fetchone():
            raise ValueError("Choose a site.")
        if use_contract:
            contract = read_contract(db, settings)
            settings = replace(
                settings,
                credit_mode=contract.credit_mode,
                fee_schedule_release=contract.fee_schedule_release,
            )
        settings = coding_defaults(db, settings)
        reviewed = reviewed_rows(db)
        comparisons = comparison_answers(db)
        agreed = read_agreements(db)
        hospital_rules = hospital_credit.rules(db)
        saved = db.execute("""SELECT context,phrase,action_id,from_holdout
                           FROM personal_aliases ORDER BY alias_id DESC""").fetchall()
        matches = labels.personal(saved, catalog, text)
        active = labels.augmented(catalog, text, matches)
        matcher = Matcher(active)
        digest = labels.version(catalog, saved) if not preview else None
        for raw, match in _read_cases(
            matcher, text, context, findings, case_year=service_date.year
        ):
            # A second entry may have switched away from the selected type.
            state = {"context": match.context if context else None}
            case = code_match(
                match,
                catalog,
                settings,
                database=db,
                service_date=service_date,
                release=settings.fee_schedule_release,
                mode=settings.credit_mode,
                reviewed=reviewed,
                comparisons=comparisons,
                agreements=agreed,
                hospital_rules=hospital_rules,
                review_state=state,
            )
            if preview:
                row = _case_row(raw, site_id, day, match, case, settings, state)
                lines = list(_line_rows(case, settings.fee_schedule_release))
                result.previews.append((row, lines))
                continue
            result.case_ids.append(
                save_case(
                    db,
                    raw,
                    site_id,
                    day,
                    match,
                    case,
                    settings,
                    database=database,
                    state=state,
                )
            )
            key = result.case_ids[-1]
            local_matches = labels.personal(saved, catalog, raw) if matches else []
            labels.begin(db, key, case, digest, local_matches)
            labels.update(db, key, case, match, catalog, state)
    return result
