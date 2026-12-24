"""Arrange the engine's controls on a Review card. No coding decisions here."""

import json

from giwrvu.engine.check import PAIR_MODIFIERS
from giwrvu.engine.choices import OPTION_FLAGS, acknowledgements, unlisted
from giwrvu.engine.resolve import flag_message

PLAIN = {
    "check:diagnosis_only": "Only a diagnosis here. Add anything you did.",
    "check:sp_read_as_done": "Counted as done today.",
    "check:unreviewed": "We haven't confirmed this code with your coding team yet.",
    "needs:manual_value": "No Medicare value for this code.",
    "needs:open": "This code still needs checking.",
    "needs:unsourced": "This code still needs a source.",
    "needs:screening_risk": "Choose the screening risk.",
    "check:reader_audit": "Is this exactly what your note says you did?",
    "check:removal_plus_placement": "Counted as removal.",
    "check:extra_words": "Some words beside this procedure had no match",
}


def _editable(line):
    return not line["dropped"] or bool(
        line["ask_site"] or line["ask_lesion"] or line["written"]
    )


def prepare(card, result, catalog, state):
    """Keep each decision attached to its original source, even for included codes."""
    questions, notices = [], []
    covered = set()
    flags = result.flags
    blocking = result.questions
    card.update(diagnosis="check:diagnosis_only" in flags, blocking=blocking)
    answers = {
        tuple(path): index
        for index, answer in enumerate(card["answers"])
        for path, *_ in answer["changes"]
    }
    variants = {path[1] for path in answers if path[0] == "variants"}
    screening = card["colon"] and not result.screening and ("screening",) not in answers
    if screening:
        card["screening_line"] = next(
            (
                line["review_key"]
                for line in card["lines"]
                if not line["dropped"]
                and any(
                    r.family == "colon"
                    for r in catalog.actions.get(line["action_id"], ())
                )
            ),
            None,
        )
        card["edit_screening"] = True
        card["edit_risk"] = (
            card["risks"]
            and card["screening"] == "medicare"
            and card["risk"]
            and ("risk",) not in answers
        )
    written = {item["action_id"]: item for item in card.get("manual_actions", [])}

    def add(key, kind, subject=None, **info):
        item = dict(key=key, kind=kind, subject=subject or card["subject"], **info)
        (questions if key in blocking else notices).append(item)
        covered.add(key)

    if card.get("comparison"):
        add("needs:readers_disagree", "reading")
    if card["ask_context"]:
        add("needs:procedure_type", "context")
    for part in card["parts"]:
        if part["class"] == "unmapped":
            add("needs:unmapped", "gap", part=part)
        if part["class"] == "extra":
            add("check:extra_words", "gap", part=part, title=PLAIN["check:extra_words"])
        if part["class"] == "history" and part["action_ids"]:
            add("check:history_mention", "history", part=part, title="In history")
    for item in card["timing"]:
        key = "check:attempted" if item["attempt"] else "check:sp_read_as_done"
        add(key, "timing", item, title=PLAIN.get(key, flag_message(key)))
    if "check:default_held" in flags:
        add("check:default_held", "held", title=flag_message("check:default_held"))
    for action in card["unresolved"]:
        key = (
            "needs:sedation_confirmation"
            if action["sedation"]
            else "needs:count"
            if action["count"]
            else "needs:variant"
            if action["variants"]
            else "needs:no_code"
        )
        add(key, "missing", action["subject"], action=action)
    if card["incomplete"]:
        add("needs:incomplete_exam", "exam")
    if result.screening:
        title = (
            "Screening · Payer unspecified"
            if card["screening_known"]
            else "Not screening"
        )
        add("screening", "screening", title=title)
    if card["risks"] and card["screening"] == "medicare" and not card["risk"]:
        add("needs:screening_risk", "risk")

    for line in card["lines"]:
        subject = line["subject"]
        keys = {f["key"] for f in line["flags"]}
        source = line["source"]
        line["written"] = written.pop(line["action_id"], None)
        line["editable"] = _editable(line)
        # A typed code has no action to look up, but the catalog can still
        # identify it as unlisted. Keep the original manual record intact.
        line["unlisted"] = unlisted(catalog, line) or (
            line["action_id"] == "manual"
            and any(
                row.unlisted and row.code == line["code"]
                for rows in catalog.actions.values()
                for row in rows
            )
        )
        line["origins"] = {
            mod: _origin(line, mod, answers, state, catalog)
            for mod in line["modifiers"]
        }
        if line["hospital_modifiers"]:
            amount = line["agreed_wrvu"]
            if amount is None:
                add("needs:manual_value", "hospital_value", subject, line=line)
            else:
                add(
                    "hospital_value",
                    "hospital_value",
                    subject,
                    line=line,
                    title=f"Hospital value · {amount} wRVUs per unit",
                )
        for pair in line["inclusions"]:
            add(
                "check:assumed_" + pair["scope"],
                "inclusion",
                subject,
                line=line,
                pair=pair,
            )
        if line["ask_count"]:
            key = "needs:count" if "needs:count" in keys else "check:count_and_duct"
            add(key, "count", subject, line=line, title="Counted as 1")
        if line["ask_duct"]:
            add("duct", "duct", subject, line=line, title="Duct not specified")
        if line["sweep"] and not line["dropped"]:
            key = (
                "needs:nothing_removed"
                if "needs:nothing_removed" in keys
                else "check:debris_found"
            )
            add(key, "sweep", subject, line=line)
            covered.update({"check:debris_found", "check:negated_or_attempted"})
        changes = (
            keys & OPTION_FLAGS
            if line["choose_variant"] and not line["dropped"]
            else set()
        )
        if changes and source not in variants:
            key = min(changes, key=lambda k: (k not in blocking, k))
            add(key, "option", subject, line=line, title="Counted as " + line["label"])
            covered.update(changes)
            variants.add(source)
        if line["variant_options"] and not line["dropped"] and source not in variants:
            attr = line["attribute"]
            if not line.get("ask_" + attr) and attr != "risk":
                line["edit_variant"] = True
            variants.add(source)
        if line["comparison"] and not line["dropped"]:
            if line["needs_comparison"]:
                add(
                    "needs:unlisted",
                    "comparison",
                    subject,
                    line=line,
                    title=flag_message("needs:unlisted"),
                )
            elif ("comparisons", line["review_key"], "comparator") not in answers:
                add(
                    "comparator",
                    "comparison",
                    subject,
                    line=line,
                    title="Change comparison",
                )
        for flag in line["flags"]:
            key = flag["key"]
            if key == "check:edited" or (
                key == "check:separate_service" and line["origin"] == "edited"
            ):
                covered.add(key)
                continue
            if key in {
                "check:count_and_duct",
                "check:debris_found",
                "needs:nothing_removed",
                "check:sp_read_as_done",
                "check:attempted",
                "needs:count",
                "needs:unlisted",
                "check:reader_audit",
                "needs:readers_disagree",
            }:
                continue
            if key == "needs:manual_value" and (
                line["needs_comparison"] or line["hospital_modifiers"]
            ):
                continue
            if key.startswith("check:assumed_same_") and line["inclusions"]:
                continue
            if key in changes:
                continue
            if key == "needs:dilation_technique":
                add(key, "dilation", subject, line=line)
                continue
            if key == "check:negated_or_attempted" and line["sweep"]:
                continue
            title = PLAIN.get(key, flag["message"])
            if key == "check:removal_plus_placement" and key in blocking:
                title = flag["message"]
            if key == "check:separate_service":
                mod = next(
                    (m for m in line["modifiers"] if m in PAIR_MODIFIERS),
                    None,
                )
                if not mod:
                    covered.add(key)
                    continue
                title = f"We added {mod} because these were separate."
            if key == "check:variant":
                title = "Counted as " + line["label"]
            add(
                key,
                "flag",
                subject,
                line=line,
                flag=flag,
                title=title,
                acknowledge=key
                in acknowledgements([key], has_choices=bool(line["variant_options"])),
            )
        if line["dropped"] and line["included_by"]:
            line["fold"] = True

    card["unplaced"] = list(written.values())
    if card.get("audit"):
        add("check:reader_audit", "audit", title=PLAIN["check:reader_audit"])
    for flag in card["flags"]:
        key = flag["key"]
        if key in covered and not flag.get("note"):
            continue
        if key == "check:diagnosis_only" and "needs:unmapped" in flags:
            continue
        add(
            key,
            "flag",
            flag=flag,
            title=PLAIN.get(key, flag["message"]),
            acknowledge=key in acknowledgements([key]),
        )
    # Never silently turn a new blocking flag into a confirmable card.
    for key in sorted(blocking - covered):
        if key == "needs:manual_value" and "needs:unlisted" in covered:
            continue
        add(key, "flag", title=PLAIN.get(key, flag_message(key)))
    if card["status"] == "confirmed":
        card.update(questions=[], notices=[], needs=0)
        return
    card.update(questions=questions, notices=notices, needs=len(questions))
    card["level"] = "needs" if questions or card.get("waiting") else result.group
    if card["status"] == "draft":
        card["group"] = card["level"]


def _origin(line, mod, answers, state, catalog):
    """Use the recorded edit, answer or default. An edited line can have all three."""
    key, source = line["review_key"], line["source"]
    if state.get("edits", {}).get(key, {}).get("modifiers", {}).get(mod):
        return "Entered during review", None
    if any(
        r.code == line["code"] and r.modifier == mod
        for r in catalog.actions.get(line["action_id"], ())
    ):
        return "From the code", None
    index = None
    if mod in {"PT", "33"}:
        index = answers.get(("screening",))
    elif mod in {"52", "53"}:
        index = answers.get(("attempts", source))
        if index is None:
            index = answers.get(
                ("pending_exam", "decision"), answers.get(("incomplete",))
            )
    elif mod in PAIR_MODIFIERS:
        links = json.loads(line.get("links") or "{}")
        paths = []
        for a, b in links.get("check:separate_service", []) + links.get(
            "saved_default", []
        ):
            left, right = a.split("/")[0], b.split("/")[0]
            # Two units of one action share its duct, site and lesion answers.
            if left == right:
                continue
            for x, y in ((left, right), (right, left)):
                paths.append(("inclusions", x, y, "decision"))
                paths.extend(
                    ("attributes", x, attr) for attr in ("duct", "lesion", "site")
                )
        if key.split("/")[-1] != "0":
            paths.append(("attributes", source, "count"))
        index = max((answers[p] for p in paths if p in answers), default=None)
    if index is not None:
        return "From your answer", index
    if line["by_default"]:
        return "Added by your default", None
    return ("From your words" if line["phrases"] else "Added by GI Log"), None


def focus_change(card, move, step):
    """Follow the same source through a rerun, even when all line IDs change."""
    kind, _, number = move.partition("-")
    if not number.isdecimal() or len(number) > 18:
        return
    before = step.before[card["id"]] if step and step.key == card["id"] else None
    if kind == "change" and before and step.operation in {"change_answer", "edit"}:
        state = json.loads(before.row["review_state"])
        if int(number) < len(state.get("answers", [])):
            _revisit(card, int(number), state)
    elif kind in {"edit", "modifier"}:
        old = (
            {str(row["line_id"]): row["review_key"] for row in before.lines}
            if before
            else {}
        )
        active = [line for line in card["lines"] if not line["dropped"]]
        target = next(
            (
                line
                for line in card["lines"]
                if str(line["line_id"]) == number
                or line["review_key"] == old.get(number)
            ),
            None,
        )
        if number == "0":
            target = next(
                (line for line in active if line["review_key"] not in old.values()),
                None,
            )
        if target and not target["editable"]:
            target = active[0] if active else None
        if target:
            target["focus"] = kind


def _answer_path(item):
    """Identify the part of review_state that this choice answers."""
    kind = item["kind"]
    line = item.get("line", {})
    source = line.get("source")
    if kind == "gap":
        return "gaps", str(item["part"]["start"])
    if kind == "history":
        return "today", item["part"]["start"]
    if kind == "timing":
        return ("attempts" if item["subject"]["attempt"] else "sp_today"), item[
            "subject"
        ]["source"]
    if kind == "missing":
        return "attributes", item["action"]["source"]
    if kind == "inclusion":
        return (
            "inclusions",
            item["pair"]["line_key"].split("/")[0],
            item["pair"]["target"],
        )
    if kind in {"count", "duct", "sweep"}:
        return "attributes", source, "debris_found" if kind == "sweep" else kind
    if kind == "option":
        return "variants", source
    if kind == "dilation":
        return "dilations", source
    if kind == "comparison":
        return "comparisons", line["review_key"]
    if kind == "flag":
        return "accepted", line.get("review_key", "case"), item["key"]
    return (
        {
            "exam": "pending_exam",
            "reading": "reader_choice",
            "audit": "reader_audit",
            "held": "held_defaults",
        }.get(kind, kind),
    )


def _revisit(card, index, state):
    """Put the newly available question in the space left by its answer."""
    paths = set()
    for path, _, old in state["answers"][index]["changes"]:
        if path[0] in {"today", "sp_today", "omit"}:
            # Each such answer appended a single entry to a list.
            key = "attributes" if path[0] == "omit" else path[0]
            paths.add((key, state[path[0]][len(old or [])]))
        elif path[0] == "accepted" and path[-1] == "flags":
            for flag in set(state["accepted"][path[1]]["flags"]) - set(old or []):
                paths.add(("accepted", path[1], flag))
        else:
            paths.update(tuple(path[:n]) for n in range(1, len(path) + 1))
    for group in (card["questions"], card["notices"]):
        for item in group:
            if _answer_path(item) in paths:
                group.remove(item)
                card["questions"].insert(0, item)
                card.update(changing=item, change_index=index)
                return
    # A choice originally offered only in Edit has no outstanding question.
    if ("screening",) in paths and card.get("edit_screening"):
        card.update(
            edit_screening=False, changing={"kind": "screening"}, change_index=index
        )
        return
    for line in card["lines"]:
        source = line["source"]
        for field, kind, path in (
            ("edit_variant", "option", ("variants", source)),
            ("ask_site", "site", ("attributes", source, "site")),
            ("ask_lesion", "lesion", ("attributes", source, "lesion")),
        ):
            if line.get(field) and path in paths:
                line[field] = False
                line["editable"] = _editable(line)
                card.update(
                    changing={"kind": kind, "line": line, "subject": line["subject"]},
                    change_index=index,
                )
                return
