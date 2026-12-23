"""Arrange the engine's controls on a Review card. No coding decisions here."""

from giwrvu.engine.choices import OPTION_FLAGS, acknowledgements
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


def prepare(card, result):
    """Keep each decision attached to its original source, even for included codes."""
    questions, notices = [], []
    covered = set()
    flags = result.flags
    blocking = result.questions
    card.update(diagnosis="check:diagnosis_only" in flags, blocking=blocking)
    if card["status"] == "confirmed":
        card.update(questions=[], notices=[], needs=0)
        return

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
        if changes:
            key = min(changes, key=lambda k: (k not in blocking, k))
            add(key, "option", subject, line=line, title="Counted as " + line["label"])
            covered.update(changes)
        if line["comparison"] and not line["dropped"]:
            if line["needs_comparison"]:
                add(
                    "needs:unlisted",
                    "comparison",
                    subject,
                    line=line,
                    title=flag_message("needs:unlisted"),
                )
            else:
                add(
                    "comparator",
                    "comparison",
                    subject,
                    line=line,
                    title="Change comparison",
                )
        for flag in line["flags"]:
            key = flag["key"]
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
            if key == "check:negated_or_attempted" and line["sweep"]:
                continue
            title = PLAIN.get(key, flag["message"])
            if key == "check:removal_plus_placement" and key in blocking:
                title = flag["message"]
            if key == "check:separate_service":
                mod = next(
                    (
                        m
                        for m in line["modifiers"]
                        if m in {"59", "XS", "XE", "XU", "XP"}
                    ),
                    None,
                )
                if mod:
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
    card.update(questions=questions, notices=notices, needs=len(questions))
    card["level"] = "needs" if questions or card.get("waiting") else result.group
    if card["status"] == "draft":
        card["group"] = card["level"]
