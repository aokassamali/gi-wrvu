"""Local reading snapshots, review evidence and evaluation on confirmed cases."""

import csv
import hashlib
import json
import os
import re
from collections import Counter, defaultdict
from dataclasses import asdict, replace
from decimal import Decimal

from giwrvu.catalog import CONTEXTS, SPECIAL, PersonalAlias
from giwrvu.engine.choices import require
from giwrvu.engine.models import ActionInstance, HistorySpan, Reason
from giwrvu.extract.display import groups
from giwrvu.extract.phrases import BASE, WORD
from giwrvu.privacy import identifiers

DISAGREE = "needs:readers_disagree"
AUDIT = "check:reader_audit"
CHOICES = {"reader_choice", "reader_audit", "written", "remember_phrase"}
TIERS = {
    "audit": "Audited",
    "disagreement": "Disagreements",
    "edited": "Edited",
    "accepted": "Accepted, not checked",
}


def sample(case_id, purpose):
    divisor = {"holdout": 5, "audit": 20}[purpose]
    digest = hashlib.sha256(f"giwrvu:{purpose}:{case_id}".encode()).digest()
    return int.from_bytes(digest) % divisor == 0


def get(db, case_id):
    return db.execute(
        "SELECT * FROM case_readings WHERE case_id=?", (case_id,)
    ).fetchone()


def version(catalog, saved):
    # The version identifies the dictionary, independent of which words matched.
    data = json.dumps(
        [asdict(catalog), [tuple(r) for r in saved]],
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(data.encode()).hexdigest()


def personal(saved, catalog, text):
    # Keep only offsets and IDs for replay. Deletion affects subsequent entries.
    matches = []
    for alias in saved:
        pattern = r"(?<!\w)" + re.escape(alias["phrase"]) + r"(?!\w)"
        if alias["action_id"] in catalog.actions and (
            hit := re.search(pattern, text, re.IGNORECASE)
        ):
            matches.append(
                [
                    alias["context"],
                    *hit.span(),
                    alias["action_id"],
                    alias["from_holdout"],
                ]
            )
    return matches


def augmented(catalog, raw, matches):
    if not matches:
        return catalog
    aliases = [
        PersonalAlias(ctx, raw[start:end], name, {}, "", "")
        for ctx, start, end, name, _ in matches
        if name in catalog.actions
    ]
    return replace(catalog, aliases=aliases + catalog.aliases)


def begin(db, case_id, case, digest, matches):
    # Re-reading changed words keeps the existing sharing reference and receipts.
    db.execute(
        """INSERT INTO case_readings
        (case_id,first_reading,matcher_version,personal_matches,holdout,alias_from_holdout)
        VALUES (?,?,?,?,?,?)
        ON CONFLICT(case_id) DO UPDATE SET
            first_reading=excluded.first_reading, matcher_version=excluded.matcher_version,
            personal_matches=excluded.personal_matches, alias_from_holdout=excluded.alias_from_holdout,
            second_reading=NULL, model_version=NULL, reader_state='unavailable',
            audit=0, audit_skipped=0, final_actions='[]', removed='[]', outcome='accepted'""",
        (
            case_id,
            json.dumps(case.reading),
            digest,
            json.dumps(matches),
            sample(case_id, "holdout"),
            any(item[-1] for item in matches),
        ),
    )


def pending_question(record, state):
    if record["reader_state"] == "disagreed" and not state.get("reader_choice"):
        return DISAGREE
    if record["audit"] and not state.get("reader_audit"):
        return AUDIT
    return None


def receive(db, case_id, answer, model_version, catalog, *, expected=None):
    """Commit a late answer without replacing a single matcher line or review edit."""
    db.execute("BEGIN IMMEDIATE")
    case = db.execute("SELECT * FROM cases WHERE case_id=?", (case_id,)).fetchone()
    record = get(db, case_id)
    if expected is not None and (
        not case
        or (case["family"], case["raw_text"]) != expected
        or not record
        or record["reader_state"] != "pending"
    ):
        return
    if not record or record["reader_state"] not in {"pending", "unavailable"}:
        return
    if (
        case["status"] == "confirmed"
        or answer is None
        or answer.abstained
        or not model_version
        or any(
            name not in catalog.actions
            for items in (
                answer.actions,
                answer.history,
                answer.not_done,
                answer.planned,
            )
            for name in items
        )
    ):
        db.execute(
            "UPDATE case_readings SET reader_state='unavailable' WHERE case_id=?",
            (case_id,),
        )
        return
    done = set(answer.actions - answer.history - answer.not_done - answer.planned)
    if len(done) > 1:
        done.discard(BASE.get(case["family"]))
    reading = {
        "Done": sorted(done),
        "Not done": sorted(answer.not_done),
        "Planned": sorted(answer.planned),
        "History": sorted(answer.history),
    }
    same = done == set(json.loads(record["first_reading"])["Done"])
    audit = same and sample(case_id, "audit")
    db.execute(
        """UPDATE case_readings SET reader_state=?,second_reading=?,model_version=?,audit=?
               WHERE case_id=?""",
        (
            "agreed" if same else "disagreed",
            json.dumps(reading),
            model_version,
            audit,
            case_id,
        ),
    )
    if not same or audit:
        db.execute(
            """UPDATE cases SET reasons=:reasons,flag_level=:flag_level,revision=:revision
               WHERE case_id=:case_id""",
            dict(reading_flags(case, audit), case_id=case_id),
        )


def reading_flags(case, audit):
    flags = json.loads(case["reasons"])
    flags.append(AUDIT if audit else DISAGREE)
    level = "check" if audit and case["flag_level"] != "needs" else "needs"
    return {
        "reasons": json.dumps(flags),
        "flag_level": level,
        "revision": case["revision"] + 1,
    }


def apply_second(match, record):
    """Retain attribute evidence for shared actions. Only the engine supplies codes."""
    second = json.loads(record["second_reading"])
    chosen = set(second["Done"])
    negative = set(second["Not done"])
    actions = [
        a
        for a in match.actions
        if a.action_id in SPECIAL
        or a.action_id
        in (
            negative
            if a.not_done or "check:negated_or_attempted" in a.flags
            else chosen
        )
    ]
    for name in sorted((chosen | negative) - {a.action_id for a in actions}):
        actions.append(
            ActionInstance(
                name, origin="model", context=match.context, not_done=name in negative
            )
        )

    def evidence(spans, names):
        retained = [
            replace(s, action_ids=[n for n in s.action_ids if n in names])
            for s in spans
        ]
        remaining = set(names) - {n for s in retained for n in s.action_ids}
        if remaining:
            retained.append(HistorySpan("", (0, 0), sorted(remaining)))
        return retained

    return replace(
        match,
        actions=actions,
        history=evidence(match.history, second["History"]),
        planned=evidence(match.planned, second["Planned"]),
        unmapped=[],
        not_coded=[],
        extra=[],
        reasons=[
            r
            for r in match.reasons
            if r.key
            not in {
                "needs:unmapped",
                "check:not_coded",
                "check:extra_words",
                "check:diagnosis_only",
                "check:history_mention",
                "check:planned_mention",
                "check:implied_procedure",
            }
        ],
    )


def record_choice(db, row, state, operation, fields):
    record = get(db, row["case_id"])
    require(record is not None)
    decision = fields.get("decision")
    if operation == "reader_choice":
        require(
            pending_question(record, state) == DISAGREE
            and decision in {"first", "second", "neither"}
        )
        state[operation] = decision
    elif operation == "reader_audit":
        require(
            pending_question(record, state) == AUDIT
            and decision in {"yes", "edit", "skip"}
        )
        state[operation] = decision
        if decision == "skip":
            state.pop("review_edit", None)
    else:
        name = fields.get("action")
        manual = {
            a["action_id"]: a
            for a in json.loads(record["final_actions"])
            if a["source"] == "manual"
        }
        require(name in manual)
        if operation == "written":
            require(decision in {"yes", "no"})
            state.setdefault("written", {})[name] = decision == "yes"
            return
        phrase = fields.get("phrase", "").strip()
        match = (
            re.search(
                r"(?<!\w)" + re.escape(phrase) + r"(?!\w)",
                row["raw_text"],
                re.IGNORECASE,
            )
            if 0 < len(phrase) <= 160
            else None
        )
        require(
            state.get("written", {}).get(name, manual[name]["written"])
            and row["family"] in CONTEXTS
            and match
            and WORD.search(phrase)
            and not identifiers(phrase),
            "Select whole words from this note without identifiers.",
        )
        db.execute(
            """INSERT INTO personal_aliases(context,phrase,action_id,from_holdout)
                VALUES (?,?,?,?) ON CONFLICT(context,phrase) DO UPDATE
                SET action_id=excluded.action_id,from_holdout=excluded.from_holdout""",
            (row["family"], phrase, name, record["holdout"]),
        )
        # Offsets keep the original wording inside the note.
        state.setdefault("remembered", {})[name] = list(match.span())
        if record["holdout"]:
            db.execute(
                "UPDATE case_readings SET alias_from_holdout=1 WHERE case_id=?",
                (row["case_id"],),
            )


def update(db, case_id, case, match, catalog, state):
    record = get(db, case_id)
    if not record:
        return
    if question := pending_question(record, state):
        case.reasons.append(Reason(question, "Review the reading before confirmation."))
    # Keep performed actions included in another line. Only explicit removals subtract.
    removed_refs = {
        d.line.review_key.partition("/")[0]
        for d in case.dropped
        if d.reason.key == "removed"
    }
    kept_refs = {line.review_key.partition("/")[0] for line in case.lines}
    actions = [a for a in match.actions if a.reference not in removed_refs - kept_refs]
    # Suppress exams only after removing unwritten actions from the scoring target.
    written_actions = [
        a
        for a in actions
        if a.origin != "manual" or state.get("written", {}).get(a.action_id)
    ]
    done = set(dict(groups(replace(match, actions=written_actions), catalog))["Done"])
    done.update(
        a.action_id
        for a in actions
        if a.origin == "manual" and a.action_id in catalog.actions
    )
    final = {}
    for a in actions:
        name = a.action_id
        if name not in done or a.not_done:
            continue
        if a.origin == "manual":
            final.setdefault(
                name,
                {
                    "action_id": name,
                    "source": "manual",
                    "written": state.get("written", {}).get(name, False),
                },
            )
        else:
            final[name] = {"action_id": name, "source": "read"}
    original = {a.reference for a in match.actions}
    for a in case.actions:
        if (
            a.origin == "implied"
            and a.reference not in original
            and a.reference not in removed_refs - kept_refs
            and a.action_id in catalog.actions
        ):
            final[a.action_id] = {"action_id": a.action_id, "source": "default"}
    previous = {a["action_id"] for a in json.loads(record["final_actions"])}
    removed = (
        (
            set(json.loads(record["removed"]))
            | previous
            | set(json.loads(record["first_reading"])["Done"])
        )
        - set(final)
        - {a.action_id for a in actions if not a.not_done}
    )
    outcome = "edited" if state.get("review_edit") else "accepted"
    if state.get("reader_choice"):
        outcome = "answered_disagreement"
    audit = state.get("reader_audit")
    if audit in {"yes", "edit"}:
        outcome = (
            "audit_corrected"
            if audit == "edit" or state.get("review_edit")
            else "audit_confirmed"
        )
    db.execute(
        """UPDATE case_readings SET final_actions=?,removed=?,outcome=?,audit_skipped=?
               WHERE case_id=?""",
        (
            json.dumps(list(final.values())),
            json.dumps(sorted(removed)),
            outcome,
            audit == "skip",
            case_id,
        ),
    )


def written(record):
    return {
        item["action_id"]
        for item in json.loads(record["final_actions"])
        if item["source"] == "read" or item.get("written")
    }


def accuracy(db):
    """Count written actions only. Keep independent audits separate from acceptance."""
    months = defaultdict(Counter)
    for r in db.execute("""SELECT substr(service_date,1,7) AS month,r.*
           FROM cases LEFT JOIN case_readings r USING(case_id) WHERE status='confirmed'"""):
        stats = months[r["month"]]
        stats["cases"] += 1
        if not r["first_reading"]:
            stats["legacy"] += 1
            continue
        gold = written(r)
        first = set(json.loads(r["first_reading"])["Done"]) == gold
        paired = r["second_reading"] is not None
        second = paired and set(json.loads(r["second_reading"])["Done"]) == gold
        stats["paired"] += int(paired)
        stats["skipped"] += r["audit_skipped"]
        stats["agreed"] += int(r["reader_state"] == "agreed")
        if r["reader_state"] == "disagreed":
            group = "disagreement"
            stats[
                "first_only" if first else "second_only" if second else "neither"
            ] += 1
        elif r["outcome"].startswith("audit_"):
            group = "audit"
            stats["audited"] += 1
            stats["audit_right"] += int(first)
            stats[r["outcome"]] += 1
        else:
            group = r["outcome"]
        if r["holdout"]:
            stats[group + "_cases"] += 1
            stats[group + "_first"] += int(first)
            stats[group + "_paired"] += int(paired)
            stats[group + "_second"] += int(second)
    return [Counter(month=key, **months[key]) for key in sorted(months, reverse=True)]


def estimate(months):
    totals = Counter(first_only=0, second_only=0, agreed=0)
    for month in months:
        totals.update({k: v for k, v in month.items() if k != "month"})
    if totals["audited"] < 20:
        return None
    # Divide by paired cases only. Missing models have no outcome in either group.
    expected = Decimal(totals["audit_right"]) * totals["agreed"] / totals["audited"]
    return {
        **totals,
        **{
            name: (expected + totals[name + "_only"]) / totals["paired"]
            for name in ("first", "second")
        },
    }


EXPORT_FIELDS = (
    "text",
    "procedure_type",
    "first_reading",
    "second_reading",
    "final_actions",
    "removed",
    "outcome",
    "tier",
    "holdout",
    "audit_skipped",
    "alias_from_holdout",
    "matcher_version",
    "model_version",
)


def export_row(r, counts, rejected):
    """The same allowlist, identifier scan and spreadsheet guard for both exports."""
    if r["status"] != "confirmed":
        counts[r["status"]] += 1
        return
    if identifiers(r["text"]):
        rejected.append(r["case_id"])
        return
    if not r["first_reading"]:
        counts["legacy"] += 1
        return
    data = {k: r[k] for k in EXPORT_FIELDS}
    if data["text"].lstrip().startswith(("=", "+", "-", "@")):
        data["text"] = "'" + data["text"]
    counts["exported"] += 1
    return data


def export(db, out):
    """Write one new, owner-only local CSV. Never include the case date or a row key."""
    counts = Counter()
    rejected = []
    sql = """SELECT c.case_id, c.status, c.raw_text AS text, c.family AS procedure_type, r.*
           FROM cases c LEFT JOIN case_readings r USING(case_id) ORDER BY c.case_id"""
    out.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with os.fdopen(
        os.open(out, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600),
        "w",
        encoding="utf-8-sig",
        newline="",
    ) as f:
        writer = csv.DictWriter(f, fieldnames=EXPORT_FIELDS)
        writer.writeheader()
        for r in db.execute(sql):
            if data := export_row(r, counts, rejected):
                writer.writerow(data)
    return counts, rejected
