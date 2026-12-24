"""Build review cards from saved snapshots, without rerunning the engine."""

import csv
import json
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import ROUND_HALF_UP, Decimal
from itertools import pairwise

from giwrvu import labels
from giwrvu.contract import read_contract
from giwrvu.demo import PRACTICE_VALUE
from giwrvu.engine.choices import controls, review_lines
from giwrvu.engine.resolve import flag_message
from giwrvu.engine.review_policy import assess
from giwrvu.engine.value import hospital_modifiers
from giwrvu.preferences import assume_one
from giwrvu.pricing import line_credits
from giwrvu.refdata.ncci import practitioner_checks_loaded
from giwrvu.reports.month import month_report
from giwrvu.web.questions import prepare
from giwrvu.web.wording import FLAGS, UNKNOWN

PROCEDURES = {
    "ercp": "ERCP",
    "eus": "EUS",
    "egd": "EGD",
    "colon": "Colonoscopy",
    "sig": "Flex sig",
}
LEVELS = {"needs": "Question", "check": "Take a look", "clear": "Ready"}


def _date(value):
    if len(value) == 10:
        return date.fromisoformat(value).strftime("%a %d %b %Y")
    if len(value) == 7:
        return date.fromisoformat(value + "-01").strftime("%b %Y")
    return value


def _flags(keys):
    return [
        {
            "key": key,
            "level": key.partition(":")[0],
            "message": FLAGS.get(key, UNKNOWN).sentence,
        }
        for key in sorted(keys, key=lambda k: not k.startswith("needs:"))
        if key != "needs:unmapped"
    ]


def example_card(root, *, practice=False):
    """Render the normal card using only a fake action, phrase and price."""
    sample = root / "sample"
    with (sample / "catalog/actions.csv").open(encoding="utf-8-sig") as source:
        action = next(r for r in csv.DictReader(source) if r["action_id"] == "piece")
    if practice:
        fee = {"release": "SAMPLE", "work_rvu": PRACTICE_VALUE}
    else:
        with (sample / "fee_schedule.csv").open(encoding="utf-8-sig") as source:
            fee = next(r for r in csv.DictReader(source) if r["code"] == action["code"])
    return {
        "level": "check",
        "number": 1,
        "family": "Example",
        "status": "draft",
        "release": fee["release"],
        "words": [
            {"text": "token", "kind": "coded", "links": "1"},
            {"text": " "},
            {"text": "hazy", "kind": "extra"},
        ],
        "flags": [
            {
                "level": "check",
                "message": FLAGS["check:extra_words"].sentence,
            }
        ],
        "lines": [
            {
                "line_id": 1,
                "display": action["code"],
                "code": action["code"],
                "modifiers": [],
                "label": action["label"],
                "phrases": ["token"],
                "units": 1,
                "credit": fee["work_rvu"],
            }
        ],
        "total": _total(fee["work_rvu"]),
    }


@dataclass(frozen=True)
class Subject:
    phrase: str
    label: str
    words: str
    line_id: int | None = None


def _subjects(text, number, row, lines, options):
    """Use original action offsets, never the combined spans of an absorbing line."""
    actions = {a.get("source"): a for a in json.loads(row["details"])}
    by_key = {line["review_key"]: line for line in lines}

    def subject(label, span, line_id=None):
        if not span:
            return Subject(label, label, "", line_id)
        start, end = span
        return Subject(text[start:end], label, f"{start}-{end}", line_id)

    def line_subject(line, key):
        source = key.partition("/")[0]
        action = actions.get(source)
        span = action.get("span") if action else None
        if not action:
            # Older snapshots have no per-action reference. Use the stored
            # span matching this action rather than an included line's text.
            span = next(
                (
                    [s["start"], s["end"]]
                    for s in json.loads(row["spans"])
                    if line["action_id"] in s["action_ids"]
                    and [s["start"], s["end"]] in line["spans"]
                ),
                None,
            )
        return subject(line["label"], span, line["line_id"])

    for line in lines:
        line["subject"] = line_subject(line, line["review_key"])
    for line in lines:
        for pair in line["inclusions"]:
            pair["subjects"] = [
                by_key[pair["other_key"]]["subject"],
                line_subject(line, pair["line_key"]),
            ]
        for flag in line["flags"]:
            if flag["key"] in {
                "check:allowed_with_modifier",
                "needs:never_together",
                "check:possible_exchange",
            }:
                links = json.loads(line.get("links") or "{}").get(flag["key"], [])
                flag["pairs"] = [
                    [line_subject(line, key), by_key[other]["subject"]]
                    for key, other in links
                    if other in by_key
                ]
    for action in options["unresolved"]:
        action["subject"] = subject(action["label"], action["span"])

    case = Subject(text, f"Case {number}", "case")
    options["subject"] = case
    exams = {key: by_key[key]["subject"] for key in options["exams"]}
    options["exam_subjects"] = list(exams.values()) or [case]
    selected = options["pending_exam"].get("exam")
    options["exam_subject"] = (
        exams.get(selected) if len(exams) > 1 else options["exam_subjects"][0]
    )
    options["screening_subjects"] = [
        by_key[key]["subject"] for key in options["screening_keys"]
    ] or [case]


def _words(text, spans, lines):
    # Split at every edge so an overlapping size or multiple sources never
    # duplicate characters. Jinja escapes every text fragment individually.
    edges = {0, len(text)}
    for span in spans:
        edges.update((span["start"], span["end"]))
    edges = sorted(edges)
    for start, end in pairwise(edges):
        covering = [s for s in spans if s["start"] <= start and s["end"] >= end]
        kind = (
            min(covering, key=lambda s: s["end"] - s["start"])["class"]
            if covering
            else None
        )
        links = [
            str(line["line_id"])
            for line in lines
            if any(left <= start and right >= end for left, right in line["spans"])
        ]
        words = " ".join(f"{s['start']}-{s['end']}" for s in covering)
        yield {
            "text": text[start:end],
            "kind": kind,
            "links": " ".join(links),
            "words": words,
        }


def _amount(value):
    return str(Decimal(value).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def _total(value, missing=0):
    if value is None:
        return "n/a"
    extra = f" + {missing} unvalued" if missing else ""
    return f"{_amount(value)} wRVU{extra}"


def _case_flags(row, spans):
    text = row["raw_text"]
    for flag in _flags(json.loads(row["reasons"])):
        attached = [s for s in spans if s.get("note") and flag["key"] in s["reasons"]]
        if not attached:
            yield flag
        for span in attached:
            start, end = span["start"], span["end"]
            yield {
                **flag,
                "note": span["note"],
                "phrase": text[start:end],
                "words": f"{start}-{end}",
            }


def _card(row, lines, number, catalog):
    text = row["raw_text"]
    spans = json.loads(row["spans"])
    options = controls(row, lines, catalog) if catalog else {}
    level = "needs" if options.get("needs") else row["flag_level"]
    if row["status"] == "confirmed":
        level = "confirmed"
    if catalog:
        reading = json.loads(row["review_state"]).get("reading", {})
        options["reading"] = {
            title: [
                catalog.actions[key][0].label for key in ids if key in catalog.actions
            ]
            for title, ids in reading.items()
        }
        prompts = []
        for action in json.loads(row["details"]):
            if not (action.get("attempt") or action.get("sp")):
                continue
            left, right = action.get("sp") or action["span"]
            prompts.append(
                {
                    "source": action["source"],
                    "attempt": action.get("attempt"),
                    "words": f"{left}-{right}",
                    "phrase": text[left:right],
                    "label": catalog.actions[action["action_id"]][0].label,
                }
            )
        options["timing"] = prompts
    for line in lines:
        line["spans"] = json.loads(line["spans"])
        line["phrases"] = [text[left:right] for left, right in line["spans"]]
        line["modifiers"] = json.loads(line["modifiers"])
        line["hospital_modifiers"] = (
            hospital_modifiers(line["modifiers"])
            if row["credit_mode"] == "modifier_adjusted" and not line["dropped"]
            else ()
        )
        line["display"] = "-".join([line["code"], *line["modifiers"]])
        line["flags"] = _flags(json.loads(line["reasons"]))
        if line["dropped"]:
            line["why"] = flag_message(line["drop_reason"])
        # A dropped line can still need review. Fold only quiet inclusions.
        line["fold"] = bool(
            line["dropped"]
            and line["included_by"]
            and not line["flags"]
            and not any(
                line.get(k)
                for k in (
                    "inclusions",
                    "acknowledge",
                    "ask_duct",
                    "ask_count",
                    "ask_site",
                    "ask_lesion",
                )
            )
        )
        line["credit"] = (
            _amount(line["wrvu_credited"])
            if line["wrvu_credited"] is not None
            else "n/a"
        )
    if catalog:
        _subjects(text, number, row, lines, options)
    active = [line for line in lines if not line["dropped"]]
    families = Counter(
        line["family_base"]
        for line in active
        if line.get("family_base") and line["wrvu_credited"] is not None
    )
    total, missing = _values(active, row["credited_unrounded"])
    return {
        **options,
        "id": row["case_id"],
        "context": row["family"],
        "revision": row["revision"],
        "answers": json.loads(row["review_state"]).get("answers", []),
        "later_reason": row["later_reason"],
        "group": level if row["status"] == "draft" else row["status"],
        "screening": row["screening"],
        "extent": row["extent_reached"],
        "parts": [dict(s, text=text[s["start"] : s["end"]]) for s in spans],
        "number": number,
        "level": level,
        "status": row["status"],
        "family": PROCEDURES.get(row["family"], "Procedure type needed"),
        "raw": text,
        "words": list(_words(text, spans, lines)),
        "flags": [
            f
            for f in _case_flags(row, spans)
            if f["key"]
            not in {
                "check:sp_read_as_done",
                "check:attempted",
                "check:ncci_unavailable",
                "check:fees_unavailable",
                labels.AUDIT,
                labels.DISAGREE,
            }
        ],
        "lines": lines,
        "codes": " · ".join(line["display"] for line in active),
        "total": _total(total, missing),
        "shared_family": any(n >= 2 for n in families.values()),
        "value": total,
        "missing": missing,
        "note": row["note"],
        "duration": row["duration_minutes"],
        "typical": catalog.typical(row["details"]) if catalog else None,
        "complex": row["complex"],
        "reason": row["complex_reason"],
        "copy_codes": "\n".join(
            f"{line['display']} x{line['units']}" for line in active
        ),
        "release": row["release"],
    }


def preview_cards(previews, catalog):
    """Supply transient display ids without touching persisted review sessions."""
    cards = []
    for number, (row, lines) in enumerate(previews, 1):
        row = dict(
            row,
            case_id=number,
            revision=0,
            later_reason="",
            status="preview",
            note="",
            duration_minutes=None,
            complex=False,
            complex_reason="",
        )
        lines = [
            dict(line, line_id=n, case_id=number) for n, line in enumerate(lines, 1)
        ]
        cards.append(_card(row, lines, number, catalog))
    return cards


def _subtotal(cards, confirmed):
    subset = [card for card in cards if (card["status"] == "confirmed") == confirmed]
    values = [card["value"] for card in subset if card["value"] is not None]
    if subset and not values:
        return "n/a"
    return _total(sum(values, Decimal(0)), sum(card["missing"] for card in subset))


def _values(active, exact=None):
    known = [
        Decimal(line["wrvu_credited"])
        for line in active
        if line["wrvu_credited"] is not None
    ]
    missing = len(active) - len(known) if active else 1
    return (
        Decimal(exact) if exact is not None else sum(known) if known else None
    ), missing


def _contract_prices(db, row, lines, contract):
    active = [line for line in lines if not line["dropped"]]
    draft = contract.fee_schedule_release if row["status"] != "confirmed" else None
    prices = line_credits(db, active, draft_release=draft, case_reasons=row["reasons"])
    for line, price in zip(active, prices, strict=True):
        line["wrvu_credited"] = price.credit(contract.credit_mode)
    return dict(
        row,
        release=draft or row["release"],
        credit_mode=contract.credit_mode,
        credited_unrounded=None,
    )


def _readings(record, row, catalog):
    if not record or not catalog:
        return {}
    state = json.loads(row["review_state"])
    question = labels.pending_question(record, state)

    def describe(value):
        return {
            group: [catalog.actions[n][0].label for n in names if n in catalog.actions]
            for group, names in json.loads(value).items()
        }

    return {
        "waiting": record["reader_state"] == "pending",
        "audit": question == labels.AUDIT,
        "comparison": [
            describe(record["first_reading"]),
            describe(record["second_reading"]),
        ]
        if question == labels.DISAGREE
        else [],
        "manual_actions": [
            dict(
                a,
                label=catalog.actions[a["action_id"]][0].label,
                remembered=a["action_id"] in state.get("remembered", {}),
            )
            for a in json.loads(record["final_actions"])
            if a["source"] == "manual" and a["action_id"] in catalog.actions
        ],
    }


def review_card(db, row, catalog, contract, default_count):
    """Prepare one editor without loading every other case in its session."""
    lines = db.execute(
        "SELECT * FROM case_lines WHERE case_id=? ORDER BY dropped, line_id",
        (row["case_id"],),
    )
    lines = review_lines(row, lines)
    if contract:
        row = _contract_prices(db, row, lines, contract)
    if catalog:
        result = assess(row, lines, catalog, db, assume_one=default_count)
        for line in lines:
            if line["label"] == "Her own reading of the ERCP fluoroscopy images":
                line["label"] = "Your own reading of the ERCP images"
    card = _card(row, lines, row["case_id"], catalog)
    card["reference"] = row["reference"]
    card.update(_readings(labels.get(db, row["case_id"]), row, catalog))
    if catalog:
        prepare(card, result, catalog, json.loads(row["review_state"]))
    return card


def undo_info(step):
    if not step:
        return None
    message = step.message
    if step.operation == "confirm_clear":
        count = len(step.before)
        message = f"{count} case{'s' if count != 1 else ''} confirmed"
    return {
        "id": step.key,
        "token": step.token,
        "message": message if message.endswith("?") else message.rstrip(".") + ".",
    }


def review_page(db, case_id=None, catalog=None, *, contract=None, today=None):
    """One site and stored date per view. Select the latest intake by default."""
    sessions = [
        dict(row, label=f"{_date(row['service_date'])} · {row['name']}")
        for row in db.execute(
            """SELECT max(case_id) AS latest, service_date, site_id, name
               FROM cases JOIN sites USING(site_id)
               GROUP BY site_id, service_date ORDER BY latest DESC"""
        )
    ]
    if not sessions:
        return {"cards": [], "groups": {}}
    selected = sessions[0]
    if case_id is not None:
        key = db.execute(
            "SELECT site_id, service_date FROM cases WHERE case_id=?", (case_id,)
        ).fetchone()
        if key:
            selected = next(
                s for s in sessions if (s["site_id"], s["service_date"]) == tuple(key)
            )
    cards = []
    warnings = set()
    default_count = assume_one(db)
    # The accessible case number follows the case across dates and sites.
    for row in db.execute(
        """SELECT cases.*, feedback_receipts.reference
           FROM cases LEFT JOIN feedback_receipts USING(case_id)
           WHERE site_id=? AND service_date=?
           ORDER BY case_id""",
        (selected["site_id"], selected["service_date"]),
    ):
        if row["status"] != "confirmed":
            warnings.update(json.loads(row["reasons"]))
        card = review_card(db, row, catalog, contract, default_count)
        cards.append(card)
    groups = {**LEVELS, "review_later": "Set aside", "confirmed": "Confirmed"}
    cards.sort(key=lambda c: (list(groups).index(c["group"]), c["id"]))
    day = selected["service_date"]
    loaded = practitioner_checks_loaded(db, day)
    today = today or datetime.now(UTC).astimezone().date()
    month = day[:7] if len(day) >= 7 else today.isoformat()[:7]
    month_total = (
        month_report(db, month, contract, catalog, today=today).month.total
        if contract and catalog
        else None
    )
    period = (
        date.fromisoformat(day[:7] + "-01").strftime("%B %Y") if len(day) >= 7 else day
    )
    return {
        "missing_pairs": not loaded or "check:ncci_unavailable" in warnings,
        "missing_fees": "check:fees_unavailable" in warnings,
        "period": period,
        "sessions": sessions,
        "sites": db.execute(
            "SELECT site_id,name FROM sites ORDER BY site_id"
        ).fetchall(),
        "selected": selected,
        "cards": cards,
        "waiting": any(card.get("waiting") for card in cards),
        "ready": sum(c["group"] == "clear" and not c.get("waiting") for c in cards)
        if loaded
        else 0,
        "counts": Counter(card["group"] for card in cards),
        "groups": groups,
        "month": month,
        "month_total": _total(month_total),
        "remaining": sum(c["status"] != "confirmed" for c in cards),
        "draft": _subtotal(cards, False),
        "confirmed": _subtotal(cards, True),
    }


def _modifier_effect(db, before, after, line, contract):
    """Price both snapshots just as the card does, keeping Undo's rows untouched."""

    def totals(case):
        active = [dict(item) for item in case.lines if not item["dropped"]]
        _contract_prices(db, case.row, active, contract)
        return _values(active)

    if contract.credit_mode == "modifier_adjusted":
        for item in after.lines:
            if item["review_key"] != line["review_key"] or item["dropped"]:
                continue
            mods = json.loads(item["modifiers"])
            needed = hospital_modifiers(mods)
            if (
                needed
                and item["agreed_wrvu"] is None
                and (
                    line["agreed_wrvu"] is not None
                    or needed != hospital_modifiers(json.loads(line["modifiers"]))
                )
            ):
                display = "-".join([item["code"], *mods])
                return f"How many wRVUs does your hospital give for {display}?"
    new = totals(after)
    return "Total unchanged" if new == totals(before) else f"Total now {_total(*new)}"


def step_message(db, step, fields, *, catalog, prompts, settings):
    """Describe validated choices only. Never display case text or typed explanations."""
    op = step.operation
    before = step.before[step.key]
    after = step.after[step.key]
    row = after.row
    state = json.loads(row["review_state"])
    decision = fields.get("decision")
    lines = {str(item["line_id"]): item for item in before.lines}
    line = lines.get(str(fields.get("line_id")))

    def option(attr, value, fallback=None):
        fallback = fallback or value.replace("_", " ").capitalize()
        return prompts(attr, {value: fallback}, row["family"]).options[value]

    if row["status"] == "confirmed":
        mode = read_contract(db, settings).credit_mode
        active = [item for item in after.lines if not item["dropped"]]
        amounts = [
            p.credit(mode)
            for p in line_credits(db, active, case_reasons=row["reasons"])
        ]
        total = (
            f", +{_amount(sum(amounts))} wRVU"
            if amounts and None not in amounts
            else ""
        )
        prefix = "Spot check · Not now. " if op == "reader_audit" else ""
        return f"{prefix}{PROCEDURES.get(row['family'], 'Case')} confirmed{total}"
    if op == "edit":
        if before.row["status"] == "confirmed":
            return "Taken out of your total until you confirm it again"
        return "Case edited"
    if op in {"remove", "units", "modifier_add", "modifier_remove"}:
        code = line["code"]
        if op == "remove":
            return f"{code} removed"
        if op == "units":
            return f"{code} count changed to {int(fields['units'])}"
        modifier = fields["modifier"].strip().upper()
        verb = "added to" if op == "modifier_add" else "removed from"
        effect = _modifier_effect(db, before, after, line, read_contract(db, settings))
        return f"Modifier {modifier} {verb} {code}. {effect}"
    if op == "manual":
        return f"{state['manual'][-1]} added"
    if op in {"add", "pick"}:
        return f"{catalog.actions[fields['action']][0].label} added"
    if op == "dilation":
        return catalog.actions[fields["action"]][0].label
    if op == "inclusion":
        scope = next(
            pairs[fields["target"]]["scope"]
            for pairs in state["inclusions"].values()
            if fields["target"] in pairs
        )
        return option(scope, decision)
    if op == "context":
        return option(
            "procedure_type", state["context"], PROCEDURES.get(state["context"])
        )
    if op == "variant":
        source = line["action_id"] if line else fields["source"].partition("@")[0]
        choice = next(
            r for r in catalog.actions[source] if r.variant_value == fields["variant"]
        )
        return option(choice.variant_attr, choice.variant_value, choice.label)
    if op == "screening":
        if fields.get("risk"):
            return option("risk", state["risk"])
        if (
            before.row["screening"] not in (None, "none", "medicare", "other")
            and state["screening"] != "none"
        ):
            return option("payer", state["screening"])
        fallback = {
            "none": "Not screening",
            "medicare": "Screening, Medicare",
            "other": "Screening, other payer",
        }
        return option("screening", state["screening"], fallback[state["screening"]])
    if op == "details":
        if "count" in fields:
            return f"Count changed to {int(fields['count'])}"
        if "duct" in fields:
            return option("duct", fields["duct"])
        return "Site saved" if "site" in fields else "Lesion saved"
    if op == "comparison":
        code = "" if decision == "leave" else fields["code"].strip().upper()
        return f"Comparison code {code}" if code else "Left without a value"
    if op == "exam_choice":
        answer = state["pending_exam"].get("decision")
        if not answer:
            exam = state["pending_exam"]["exam"]
            return next(
                (
                    f"{item['code']} selected"
                    for item in before.lines
                    if item["review_key"] == exam
                ),
                "Exam selected",
            )
        return option("colon_extent" if "flexure" in answer else "incomplete", answer)
    if op == "sedation":
        if decision == "self" and "minutes" in fields:
            return f"Sedation · {int(fields['minutes'])} min"
        return option(
            "provider",
            decision,
            "I provided it" if decision == "self" else "Team provided it",
        )
    if op == "sweep":
        return option(
            "sweep_result", decision, "Keep line" if decision == "keep" else "Drop line"
        )
    if op == "reader_choice":
        return {
            "first": "Reading A",
            "second": "Reading B",
            "neither": "Neither · edit",
        }[decision]
    if op == "reader_audit":
        return (
            "Spot check · "
            + {"skip": "Not now", "yes": "Yes", "edit": "Edit"}[decision]
        )
    if op in {"attempt", "held_defaults", "written"}:
        title = {
            "attempt": "Discontinued",
            "held_defaults": "Defaults",
            "written": "Written in the note",
        }[op]
        return f"{title} · {decision.capitalize()}"
    return {
        "change_answer": "Answer cleared",
        "later": "Set aside",
        "resume": "Back in review",
        "reset": "Case started over",
        "reopen": "Taken out of your total until you confirm it again",
        "always": "Yes, every time",
        "sp_always": "Yes, every time",
        "sp_today": "Looks right",
        "looks_right": "Looks right",
        "remember_phrase": "Phrase remembered",
        "hospital_value": "Hospital value saved",
        "not_procedure": "Not a procedure",
        "today": "Done today",
        "omit": "Action omitted",
        "incomplete": "Extent saved",
    }[op]
