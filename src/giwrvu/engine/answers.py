"""Remember which choice changed which part of a review, without copying case text."""

from giwrvu.engine.choices import ReviewError

CAPTIONS = {
    "screening": "Screening",
    "exam_choice": "Exam",
    "incomplete": "Extent",
    "held_defaults": "Defaults",
    "attempt": "Discontinued",
    "context": "Procedure type",
    "reader_choice": "Reading",
    "reader_audit": "Spot check",
    "inclusion": "Comparison",
    "comparison": "Comparison code",
    "sweep": "Sweep",
    "sedation": "Sedation",
    "today": "Done today",
    "not_procedure": "Not a procedure",
    "pick": "Procedure",
    "dilation": "Dilation technique",
    "looks_right": "Checked",
    "variant": "Option",
    "details": "Choice",
    "omit": "Omitted",
    "sp_today": "Done today",
}
# These fields are owned by intake, the reading record or the editor.
SKIP = {"reading", "asked", "answers", "review_edit", "written", "remembered"}


def _changes(old, new, path=()):
    for key in sorted(old.keys() | new.keys()):
        if not path and key in SKIP:
            continue
        a, b = old.get(key), new.get(key)
        if a == b and (key in old) == (key in new):
            continue
        if isinstance(b, dict) and (a is None or isinstance(a, dict)):
            yield from _changes(a or {}, b, (*path, key))
        else:
            yield [[*path, key], key in old, a]


def remember_answer(state, old, operation, fields, catalog):
    if operation not in CAPTIONS:
        return
    changes = list(_changes(old, state))
    if not changes:
        return
    label = CAPTIONS[operation]
    answer = (
        fields.get("decision", "")
        if operation
        in {
            "attempt",
            "sweep",
            "reader_audit",
            "exam_choice",
            "inclusion",
            "sedation",
            "held_defaults",
        }
        else ""
    )
    if operation == "details":
        label = next(
            (k for k in ("count", "duct", "lesion", "site") if k in fields), "details"
        ).capitalize()
        answer = fields.get(label.lower(), "")
    elif operation == "reader_choice":
        answer = {"first": "A", "second": "B", "neither": "Edited"}.get(
            fields.get("decision"), ""
        )
    elif operation == "comparison":
        answer = (
            ""
            if fields.get("decision") == "leave"
            else fields.get("code", "").strip().upper()
        )
        answer = answer or "Left without a value"
    elif operation == "screening":
        answer = {
            "none": "Not screening",
            "medicare": "Medicare",
            "other": "Other payer",
        }[state["screening"]]
        if fields.get("risk"):
            label, answer = "Risk", fields["risk"]
    elif operation == "variant":
        option = fields.get("variant")
        source = fields.get("source", "").partition("@")[0]
        answer = next(
            (
                r.label
                for r in catalog.actions.get(source, [])
                if r.variant_value == option
            ),
            option,
        )
    elif operation == "context":
        answer = state["context"].upper()
    elif operation in {"pick", "dilation"}:
        answer = catalog.actions[fields["action"]][0].label
    elif operation == "incomplete":
        answer = state.get("extent_reached", "")
    elif operation == "sedation" and answer == "self" and fields.get("minutes"):
        answer = str(fields["minutes"]) + " min"
    elif operation == "reader_audit" and answer == "skip":
        answer = "Not now"
    elif operation == "inclusion":
        target = fields["target"].partition("@")[0]
        label = catalog.actions[target][0].label
        source = next(path[1] for path, *_ in changes if path[0] == "inclusions")
        scope = state["inclusions"][source][fields["target"]]["scope"].removeprefix(
            "same_"
        )
        answer = f"{answer} {scope}"
    text = label + (" · " + str(answer).replace("_", " ") if answer else "")
    entry = {"label": text, "changes": changes}
    if operation == "reader_audit" and old.get("review_edit"):
        entry["restore_edit"] = True
    state.setdefault("answers", []).append(entry)


def change_answer(state, index):
    answers = state.get("answers", [])
    if not index.isdecimal() or int(index) >= len(answers):
        raise ReviewError("Choose an answer on this case.")
    # Invalidate later choices which depend on the same fields. Keep independent
    # decisions, including answers about another line or a different attribute.
    first = int(index)
    affected = {tuple(path) for path, *_ in answers[first]["changes"]}
    selected = []
    for i in range(first, len(answers)):
        paths = {tuple(path) for path, *_ in answers[i]["changes"]}
        # An extent is recorded after its exam and a risk after its payer.
        exam = any(p[0] == "pending_exam" for p in affected) and any(
            p[0] == "pending_exam" for p in paths
        )
        if (
            affected & paths
            or exam
            or (("screening",) in affected and ("risk",) in paths)
        ):
            affected.update(paths)
            selected.append(i)
    for i in reversed(selected):
        item = answers.pop(i)
        if item.get("restore_edit"):
            state["review_edit"] = True
        for path, existed, value in item["changes"]:
            target = state
            for part in path[:-1]:
                target = target.setdefault(part, {})
            if existed:
                target[path[-1]] = value
            else:
                target.pop(path[-1], None)
