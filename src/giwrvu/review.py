"""Transactional review commands. The engine owns every change to a suggestion."""

import hmac
import json
import secrets
from dataclasses import dataclass, field, replace
from datetime import date
from pathlib import Path

from giwrvu import hospital_credit, labels
from giwrvu.agreements import line_key, read_agreements, save_agreement
from giwrvu.catalog import Catalog
from giwrvu.contract import read_contract
from giwrvu.desktop.storage import case_copy_lock
from giwrvu.desktop.usage import UsageLog
from giwrvu.engine.answers import change_answer, remember_answer
from giwrvu.engine.choices import (
    ReviewError,
    controls,
    record,
    review_lines,
    reviewable_row,
)
from giwrvu.engine.coding import code_match
from giwrvu.engine.review import Decisions
from giwrvu.engine.review_policy import assess
from giwrvu.engine.value import hospital_modifiers
from giwrvu.extract.display import groups
from giwrvu.extract.matcher import Matcher
from giwrvu.intake import _read_cases, connect, save_case
from giwrvu.preferences import (
    assume_one,
    coding_defaults,
    comparison_answers,
    remember,
    remember_comparison,
    remember_entry,
    reviewed_rows,
    sp_key,
)
from giwrvu.privacy import identifiers
from giwrvu.refdata.ncci import practitioner_checks_loaded
from giwrvu.settings import Settings


def _case(db, case_id):
    row = db.execute("SELECT * FROM cases WHERE case_id=?", (case_id,)).fetchone()
    if row is None:
        raise ReviewError("Case not found.")
    return row


def _lines(db, row):
    lines = db.execute(
        "SELECT * FROM case_lines WHERE case_id=? ORDER BY line_id", (row["case_id"],)
    )
    return review_lines(row, lines)


def _snapshot(row, lines):
    # Keep decisions and code evidence, without duplicating free text or private notes.
    return json.dumps(
        {
            "status": row["status"],
            "family": row["family"],
            "screening": row["screening"],
            "extent_reached": row["extent_reached"],
            "sedation_minutes": row["sedation_minutes"],
            "release": row["release"],
            "choices": json.loads(row["review_state"]),
            "reasons": json.loads(row["reasons"]),
            "spans": json.loads(row["spans"]),
            "lines": [
                {k: v for k, v in line.items() if k != "line_id"} for line in lines
            ],
        }
    )


@dataclass(frozen=True)
class Confirmation:
    token: str
    # Prior status and revision, kept only while this page is in use.
    previous: dict[int, tuple[int, str, str]]
    skipped: bool = False

    @classmethod
    def capture(cls, rows, *, skipped=False):
        return cls(
            secrets.token_urlsafe(24),
            {
                r["case_id"]: (r["revision"], r["status"], r["later_reason"])
                for r in rows
            },
            skipped,
        )


def _day(value):
    # Quarter edits are effective at the start of a month. Do not manufacture
    # a quarter for a year-only entry.
    if len(value) == 4:
        return None
    return date.fromisoformat(value + "-01" if len(value) == 7 else value)


@dataclass
class Review:
    database: Path
    catalog: Catalog
    settings: Settings
    last_confirmation: Confirmation | None = None
    usage_log: UsageLog | None = None
    _delete_key: bytes = field(
        default_factory=lambda: secrets.token_bytes(32), repr=False
    )

    def _deletion(self, db, case_id):
        row = _case(db, case_id)
        if row["status"] not in {"draft", "review_later"}:
            raise ReviewError("Reopen this case before deleting it.")
        # Notes and effort edits intentionally leave the coding revision alone.
        # Bind the confirmation to those fields too, without sending them back.
        token = hmac.digest(
            self._delete_key, json.dumps(tuple(row)).encode(), "sha256"
        ).hex()
        return row, token

    def deletion(self, case_id):
        with connect(self.database, read_only=True) as db:
            row, token = self._deletion(db, case_id)
            return {
                "case_id": case_id,
                "raw": row["raw_text"],
                "revision": row["revision"],
                "confirmation": token,
            }

    def delete(self, case_id, revision, confirmation):
        def check(db):
            row, token = self._deletion(db, case_id)
            if (
                revision != row["revision"]
                or not confirmation.isascii()
                or not secrets.compare_digest(confirmation, token)
            ):
                raise ReviewError("This case changed. Review it again before deleting.")

        with case_copy_lock(self.database, deleting=True), connect(self.database) as db:
            db.execute("PRAGMA journal_size_limit=0")
            wal = db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
            # Do not start a deletion while an older snapshot pins the log.
            if wal and db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]:
                raise ReviewError("The log is busy. Try deleting the case again.")
            if db.execute(
                "SELECT 1 FROM app_settings WHERE name='case_cleanup_pending'"
            ).fetchone():
                # Only on the first deletion after upgrading. SQLite cannot
                # VACUUM inside a transaction, so validate again under the lock.
                check(db)
                db.execute("VACUUM")
            db.execute("BEGIN IMMEDIATE")
            check(db)
            db.execute("DELETE FROM app_settings WHERE name='case_cleanup_pending'")
            # Never reuse a deleted number for a new case while old tabs or
            # a background reader may still be working with that number.
            db.execute(
                """INSERT INTO app_settings(name,value) VALUES ('next_case_id',?)
                   ON CONFLICT(name) DO UPDATE SET value=max(CAST(value AS INTEGER),?)""",
                (case_id + 1, case_id + 1),
            )
            db.execute(
                """UPDATE feedback_messages SET attachment=NULL
                   WHERE json_extract(attachment,'$.reference')=
                     (SELECT reference FROM feedback_receipts WHERE case_id=?)""",
                (case_id,),
            )
            db.execute("DELETE FROM corrections WHERE case_id=?", (case_id,))
            db.execute("DELETE FROM case_lines WHERE case_id=?", (case_id,))
            # Readings and their sharing receipts cascade in this transaction.
            removed = db.execute("DELETE FROM cases WHERE case_id=?", (case_id,))
            if removed.rowcount != 1:
                raise ReviewError("The case could not be deleted. Nothing changed.")
            db.commit()
            if self.usage_log:
                self.usage_log.forget(case_id)
            batch = self.last_confirmation
            if batch:
                batch.previous.pop(case_id, None)
            if wal:
                # Give reads that started during the write time to release
                # their snapshots. Each checkpoint waits up to five seconds.
                for _ in range(3):
                    if not db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]:
                        return
                raise ReviewError(
                    "The case was deleted. Close and reopen GI Log to finish clearing the busy log file."
                )

    def _guard(self, db, row, lines):
        reading = labels.get(db, row["case_id"])
        if reading and (
            reading["reader_state"] == "pending"
            or labels.pending_question(reading, json.loads(row["review_state"]))
        ):
            return "needs"
        contract = read_contract(db, self.settings)
        snapshot = dict(
            row, release=contract.fee_schedule_release, credit_mode=contract.credit_mode
        )
        verdict = assess(snapshot, lines, self.catalog, db, assume_one=assume_one(db))
        if "needs" in [row["flag_level"], *(line["flag_level"] for line in lines)]:
            return "needs"
        if verdict.group == "clear" and row["flag_level"] != "clear":
            return "check"
        return verdict.group

    def undo(self, token):
        """Restore the whole last batch or none of it, with a correction per row."""
        with connect(self.database) as db:
            db.execute("BEGIN IMMEDIATE")
            batch = self.last_confirmation
            if (
                not batch
                or not token.isascii()
                or not secrets.compare_digest(batch.token, token)
            ):
                raise ReviewError("That confirmation is no longer available.")
            restored = []
            for key, (revision, status, reason) in batch.previous.items():
                row = db.execute(
                    "SELECT * FROM cases WHERE case_id=?", (key,)
                ).fetchone()
                if not row:
                    continue
                restored.append(key)
                if row["status"] != "confirmed" or row["revision"] != revision + 1:
                    raise ReviewError(
                        "A confirmed case changed. Reopen it individually."
                    )
                before = _snapshot(row, _lines(db, row))
                db.execute(
                    """UPDATE cases SET status=?, later_reason=?, revision=revision+1
                              WHERE case_id=?""",
                    (status, reason, key),
                )
                if batch.skipped:
                    state = json.loads(row["review_state"])
                    change_answer(state, str(len(state["answers"]) - 1))
                    self._recalculate(db, row, state)
                current = _case(db, key)
                db.execute(
                    "INSERT INTO corrections(case_id,before,after) VALUES (?,?,?)",
                    (key, before, _snapshot(current, _lines(db, current))),
                )
            self.last_confirmation = None
        if self.usage_log:
            for key in restored:
                self.usage_log.case(key, "case_undone")
        return next(iter(restored), None)

    def refresh_references(self, db, quarters=None, releases=()):
        """Use the same transaction as the new tables or contract selection."""
        contract = read_contract(db, self.settings)
        rows = db.execute("SELECT * FROM cases WHERE status!='confirmed'").fetchall()
        for row in rows:
            day = _day(row["service_date"])
            period = f"{day.year}Q{(day.month - 1) // 3 + 1}" if day else None
            if (
                quarters is not None
                and period not in quarters
                and contract.fee_schedule_release not in releases
                and row["release"] == contract.fee_schedule_release
            ):
                continue
            self._recalculate(db, row, json.loads(row["review_state"]))
            db.execute(
                "UPDATE cases SET revision=revision+1 WHERE case_id=?",
                (row["case_id"],),
            )

    def _current(self, db, row):
        if row["release"] != read_contract(db, self.settings).fee_schedule_release:
            self._recalculate(db, row, json.loads(row["review_state"]))
            return _case(db, row["case_id"])
        return row

    def refresh_missing_checks(self, *, practice=False):
        """Recheck affected drafts after a reference import. Never rewrite confirmations."""
        keys = ["check:ncci_unavailable", "check:fees_unavailable"]
        if practice:
            keys.append("needs:manual_value")
        with connect(self.database) as db:
            db.execute("BEGIN IMMEDIATE")
            rows = db.execute(
                "SELECT * FROM cases WHERE status!='confirmed'"
            ).fetchall()
            for row in rows:
                if not (
                    set(keys) & set(json.loads(row["reasons"]))
                    or (
                        practice
                        and any(
                            "needs:manual_value" in line["reasons"]
                            for line in _lines(db, row)
                        )
                    )
                ):
                    continue
                self._recalculate(db, row, json.loads(row["review_state"]))
                db.execute(
                    "UPDATE cases SET revision=revision+1 WHERE case_id=?",
                    (row["case_id"],),
                )

    def note(self, case_id, text, accepted=()):
        findings = identifiers(text)
        if any(f.token not in accepted for f in findings):
            return findings
        with connect(self.database) as db:
            _case(db, case_id)
            db.execute("UPDATE cases SET note=? WHERE case_id=?", (text, case_id))
        if self.usage_log:
            self.usage_log.case(case_id, "case_edited")
        return []

    def complexity(self, case_id, minutes, marked, reason, accepted=()):
        """Timing and effort are reporting evidence, independent of coding."""
        if minutes and (
            not minutes.isdecimal() or len(minutes) > 9 or int(minutes) < 1
        ):
            raise ReviewError(
                "Enter a positive whole number of minutes or leave it blank."
            )
        if len(reason) > 240:
            raise ReviewError("Keep the reason to 240 characters or fewer.")
        findings = identifiers(reason)
        if any(f.token not in accepted for f in findings):
            return findings
        with connect(self.database) as db:
            _case(db, case_id)
            db.execute(
                "UPDATE cases SET duration_minutes=?, complex=?, complex_reason=? WHERE case_id=?",
                (int(minutes) if minutes else None, marked, reason, case_id),
            )
        if self.usage_log:
            self.usage_log.case(case_id, "case_edited")
        return []

    def update_agreements(self, db, fields):
        # Only recalculate unconfirmed cases whose effective agreement changed.
        before = read_agreements(db)
        save_agreement(db, self.catalog, fields)
        after = read_agreements(db)
        changed = {
            k for k in before.keys() | after.keys() if before.get(k) != after.get(k)
        }
        if not changed:
            return
        rows = db.execute(
            """SELECT c.case_id,c.details,l.action_id,l.code,l.review_key
               FROM cases c JOIN case_lines l USING(case_id)
               WHERE c.status!='confirmed' AND NOT l.dropped"""
        )
        cases = {
            r["case_id"]
            for r in rows
            if line_key(self.catalog, r, r["details"]) in changed
        }
        for case_id in cases:
            row = _case(db, case_id)
            self._recalculate(db, row, json.loads(row["review_state"]))
            db.execute(
                "UPDATE cases SET revision=revision+1 WHERE case_id=?", (case_id,)
            )

    def refresh_credit(self, db):
        """Refresh affected drafts on a mode change or upgrade, never confirmations."""
        mode = read_contract(db, self.settings).credit_mode
        rows = db.execute(
            """SELECT c.case_id,c.credit_mode,l.modifiers,l.agreed_wrvu,l.reasons
               FROM cases c JOIN case_lines l USING(case_id)
               WHERE c.status!='confirmed' AND NOT l.dropped AND l.modifiers!='[]'"""
        )
        affected = {
            row["case_id"]
            for row in rows
            if hospital_modifiers(json.loads(row["modifiers"]))
            and (
                row["credit_mode"] != mode
                or (
                    mode == "modifier_adjusted"
                    and row["agreed_wrvu"] is None
                    and "needs:manual_value" not in row["reasons"]
                )
            )
        }
        for case_id in affected:
            row = _case(db, case_id)
            self._recalculate(db, row, json.loads(row["review_state"]))
            db.execute(
                "UPDATE cases SET revision=revision+1 WHERE case_id=?", (case_id,)
            )

    def confirm_clear(self, case_id, expected=None):
        """Bulk confirmation is scoped to exactly the displayed site and date."""
        with connect(self.database) as db:
            db.execute("BEGIN IMMEDIATE")
            current = _case(db, case_id)
            available = practitioner_checks_loaded(db, current["service_date"])
            rows = db.execute(
                """SELECT * FROM cases WHERE site_id=? AND service_date=?
                   AND status='draft' AND flag_level='clear'
                   AND NOT EXISTS (SELECT 1 FROM case_readings r
                       WHERE r.case_id=cases.case_id AND r.reader_state='pending')""",
                (current["site_id"], current["service_date"]),
            )
            clear = []
            if available:
                for row in rows.fetchall():
                    row = self._current(db, row)
                    if self._guard(db, row, _lines(db, row)) == "clear":
                        clear.append(row)
            if expected is not None and len(clear) != expected:
                raise ReviewError(
                    "The ready count changed. Review the new count before confirming."
                )
            db.executemany(
                "UPDATE cases SET status='confirmed', revision=revision+1 WHERE case_id=?",
                [(r["case_id"],) for r in clear],
            )
            if clear:
                self.last_confirmation = Confirmation.capture(clear)
        if self.usage_log:
            for row in clear:
                self.usage_log.case(row["case_id"], "case_confirmed")
        return len(clear)

    def change(self, case_id, operation, *, revision=None, **fields):
        question, confirmed = self._change(case_id, operation, revision, fields)
        if self.usage_log:
            self.usage_log.changed(
                case_id,
                operation,
                question,
                operation == "reader_audit" and fields.get("decision") == "skip",
                confirmed,
            )

    def _change(self, case_id, operation, revision, fields):
        question = None
        with connect(self.database) as db:
            db.execute("BEGIN IMMEDIATE")
            row = _case(db, case_id)
            if revision is not None and revision != row["revision"]:
                raise ReviewError("This case changed. Reload it before editing.")
            if operation == "reopen":
                if row["status"] != "confirmed":
                    raise ReviewError("Only confirmed cases can be reopened.")
                self.reopen(db, row)
                return None, False
            if operation == "confirm" and row["status"] != "confirmed":
                row = self._current(db, row)
            lines = _lines(db, row)
            if row["status"] == "confirmed":
                raise ReviewError("Reopen the case before editing it.")
            if operation == "confirm":
                reading = labels.get(db, case_id)
                if reading and (
                    reading["reader_state"] == "pending"
                    or labels.pending_question(reading, json.loads(row["review_state"]))
                ):
                    raise ReviewError("Finish the reading check before confirming.")
                if self._guard(db, row, lines) == "needs":
                    raise ReviewError(
                        "Answer the questions on this case before confirming."
                    )
                db.execute(
                    "UPDATE cases SET status='confirmed', later_reason='' WHERE case_id=?",
                    (case_id,),
                )
            elif operation == "later":
                reason = fields.get("reason", "").strip()
                if not reason or len(reason) > 240 or identifiers(reason):
                    raise ReviewError(
                        "Give a short reason without identifiers or full dates."
                    )
                db.execute(
                    "UPDATE cases SET status='review_later', later_reason=? WHERE case_id=?",
                    (reason, case_id),
                )
            elif operation == "resume":
                if row["status"] != "review_later":
                    raise ReviewError("Only parked cases can be resumed.")
                db.execute(
                    "UPDATE cases SET status='draft', later_reason='' WHERE case_id=?",
                    (case_id,),
                )
            else:
                before = _snapshot(row, lines)
                question = self._rerun(db, row, lines, operation, fields)
                if operation == "reader_audit" and fields.get("decision") == "skip":
                    current = _case(db, case_id)
                    # Skipping the audit cannot resolve another required choice.
                    if self._guard(db, current, _lines(db, current)) != "needs":
                        db.execute(
                            "UPDATE cases SET status='confirmed',later_reason='' WHERE case_id=?",
                            (case_id,),
                        )
                updated = _case(db, case_id)
                after = _snapshot(updated, _lines(db, updated))
                if before != after:
                    db.execute(
                        "INSERT INTO corrections(case_id,before,after) VALUES (?,?,?)",
                        (case_id, before, after),
                    )
            db.execute(
                "UPDATE cases SET revision=revision+1 WHERE case_id=?", (case_id,)
            )

            confirmed = operation == "confirm" or (
                operation == "reader_audit" and updated["status"] == "confirmed"
            )
            if confirmed:
                self.last_confirmation = Confirmation.capture(
                    [row], skipped=operation == "reader_audit"
                )
        return question, confirmed

    def reopen(self, db, row):
        """Apply current settings and service-date checks to a new draft."""
        key = row["case_id"]
        # Undo checks the status and revision of every remaining member.
        # Keep the batch so a subsequent deletion can remove just this case.
        before = _snapshot(row, _lines(db, row))
        db.execute(
            "UPDATE cases SET status='draft',revision=revision+1 WHERE case_id=?",
            (key,),
        )
        self._recalculate(db, row, json.loads(row["review_state"]))
        current = _case(db, key)
        db.execute(
            "INSERT INTO corrections(case_id,before,after) VALUES (?,?,?)",
            (key, before, _snapshot(current, _lines(db, current))),
        )

    def _rerun(self, db, row, lines, operation, fields):
        state = json.loads(row["review_state"])
        state["asked"] = controls(row, lines, self.catalog)["asked"]
        old = json.loads(row["review_state"])
        if operation == "reset":
            self._recalculate(
                db,
                row,
                {
                    "context": state.get(
                        "original_context", state.get("context", row["family"])
                    )
                },
            )
            return
        if operation == "change_answer":
            index = fields.get("index", "")
            change_answer(state, index)
            self._recalculate(db, row, state)
            return old["answers"][int(index)].get("question_key")
        if operation == "context":
            state.setdefault("original_context", state.get("context"))
        saved_action = None
        if operation in labels.CHOICES:
            labels.record_choice(db, row, state, operation, fields)
        elif operation == "hospital_value":
            hospital_credit.record(
                db, state, lines, fields, read_contract(db, self.settings).credit_mode
            )
        elif operation == "sp_always":
            action = next(
                (
                    a
                    for a in json.loads(row["details"])
                    if a.get("sp") and a["source"] == fields.get("source")
                ),
                None,
            )
            if action is None:
                raise ReviewError("Check the current case.")
            name = saved_action = action["action_id"]
            remember_entry(
                db, sp_key(name), "sp · " + self.catalog.actions[name][0].label
            )
        elif operation == "always":
            line = next(
                (r for r in lines if str(r["line_id"]) == str(fields.get("line_id"))),
                None,
            )
            selected = reviewable_row(self.catalog, line) if line else None
            if not selected:
                raise ReviewError(
                    "This entry cannot be remembered. Check the current case."
                )
            remember(db, selected)
            saved_action = selected.action_id
        else:
            answer = record(
                state, row, lines, operation, fields, self.catalog, self.database
            )
            if answer:
                remember_comparison(db, *answer)
                saved_action = answer[0]
        if operation not in labels.CHOICES | {
            "always",
            "looks_right",
            "sp_always",
            "sp_today",
        }:
            state["review_edit"] = True
        remember_answer(state, old, operation, fields, self.catalog)
        question = None
        if self.usage_log:
            question = self.usage_log.question(
                row["case_id"], operation, fields.get("question_key")
            )
            if question and len(state.get("answers", [])) > len(old.get("answers", [])):
                state["answers"][-1]["question_key"] = question
        self._recalculate(db, row, state)
        if saved_action:
            # Other drafts in the same paste may already be asking the same question.
            others = db.execute(
                """SELECT * FROM cases WHERE status!='confirmed'
                  AND case_id!=? AND EXISTS (SELECT 1 FROM case_lines l
                    WHERE l.case_id=cases.case_id AND action_id=?)""",
                (row["case_id"], saved_action),
            ).fetchall()
            for other in others:
                self._recalculate(db, other, json.loads(other["review_state"]))
                db.execute(
                    "UPDATE cases SET revision=revision+1 WHERE case_id=?",
                    (other["case_id"],),
                )
        return question

    def _recalculate(self, db, row, state):
        decisions = Decisions(state, self.catalog)
        raw = row["raw_text"]
        record = labels.get(db, row["case_id"])
        personal = json.loads(record["personal_matches"]) if record else []
        _, match = next(
            _read_cases(
                Matcher(labels.augmented(self.catalog, raw, personal)),
                raw,
                state.get("context", row["family"]),
                identifiers(raw),
                split=False,
                case_year=int(row["service_date"][:4]),
            )
        )
        if record and state.get("reader_choice") == "second":
            match = labels.apply_second(match, record)
        if (
            record
            and not row["family"]
            and match.context
            and not record["second_reading"]
        ):
            # The original abstention is in corrections. Compare the first typed
            # reading with the second reader using the very same procedure type.
            db.execute(
                "UPDATE case_readings SET first_reading=? WHERE case_id=?",
                (json.dumps(dict(groups(match, self.catalog))), row["case_id"]),
            )
        decisions.apply(match, raw)
        contract = read_contract(db, self.settings)
        settings = replace(
            coding_defaults(db, self.settings),
            fee_schedule_release=contract.fee_schedule_release,
            credit_mode=contract.credit_mode,
        )
        case = code_match(
            match,
            self.catalog,
            settings,
            database=db,
            service_date=_day(row["service_date"]),
            release=settings.fee_schedule_release,
            mode=settings.credit_mode,
            decisions=decisions,
            reviewed=reviewed_rows(db),
            comparisons=comparison_answers(db),
            agreements=read_agreements(db),
            hospital_rules=hospital_credit.rules(db),
            review_state=state,
        )
        labels.update(db, row["case_id"], case, match, self.catalog, state)
        save_case(
            db,
            raw,
            row["site_id"],
            row["service_date"],
            match,
            case,
            settings,
            case_id=row["case_id"],
            state=state,
        )
