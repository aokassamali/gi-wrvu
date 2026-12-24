"""Translate one Review form into validated choices against one saved snapshot."""

import json
from copy import deepcopy
from datetime import date

from giwrvu import labels
from giwrvu.engine.answers import change_answer, remember_answer
from giwrvu.engine.choices import ReviewError, controls, record, require


def service_date(value, original):
    # A month or year from an older log must never grow an invented day.
    try:
        complete = value + {4: "-01-01", 7: "-01", 10: ""}[len(value)]
        parsed = date.fromisoformat(complete)
        if parsed.isoformat() != complete or len(value) < len(original):
            raise ValueError
    except (KeyError, ValueError):
        raise ReviewError("Check the service date.") from None
    return value[: len(original)]


def original(state, family):
    return {"context": state.get("original_context", state.get("context", family))}


def edit_state(db, row, lines, fields, catalog, database):
    state = json.loads(row["review_state"])
    if fields.get("reset"):
        fresh = original(state, row["family"])
        if any(k not in {*fresh, "reading", "asked"} and v for k, v in state.items()):
            return fresh, True
        return state, False

    options = controls(row, lines, catalog)
    before = deepcopy(state)
    if index := fields.get("change"):
        change_answer(state, index)

    def apply(operation, **values):
        previous = deepcopy(state)
        if operation in labels.CHOICES:
            labels.record_choice(db, row, state, operation, values)
        else:
            record(state, row, lines, operation, values, catalog, database)
            remember_answer(state, previous, operation, values, catalog)

    for line in lines:
        key = line["line_id"]
        if fields.get(f"remove_{key}"):
            apply("remove", line_id=key)
            continue
        units = fields.get(f"units_{key}", str(line["units"]))
        if units != str(line["units"]):
            apply("units", line_id=key, units=units)
        for mod in json.loads(line["modifiers"]):
            if fields.get(f"drop_{key}_{mod}"):
                apply("modifier_remove", line_id=key, modifier=mod)
        additions = [
            name.removeprefix(f"add_{key}_")
            for name in fields
            if name.startswith(f"add_{key}_")
        ]
        if extra := fields.get(f"other_{key}", "").strip().upper():
            additions.append(extra)
        for mod in dict.fromkeys(additions):
            apply("modifier_add", line_id=key, modifier=mod)
        choice = fields.get(f"variant_{key}")
        if choice and choice != line["current"]:
            apply("variant", source=line["source"], variant=choice)
        for attr in ("site", "lesion"):
            if detail := fields.get(f"{attr}_{key}"):
                apply("details", source=line["source"], **{attr: detail})

    screening = fields.get("screening") or row["screening"]
    risk = fields.get("risk")
    if (screening != row["screening"]) or (risk and risk != options["risk"]):
        apply("screening", screening=screening, **({"risk": risk} if risk else {}))
    for addition in fields.get("addition", []):
        kind, _, value = addition.partition(":")
        require(kind in ("code", "action"))
        if kind == "code":
            apply("manual", code=value)
        else:
            apply("add", action=value)
    for name, decision in fields.items():
        if name.startswith("written_"):
            action = name.removeprefix("written_")
            if (decision == "yes") != state.get("written", {}).get(action, False):
                apply("written", action=action, decision=decision)
            if decision == "yes" and fields.get(f"remember_{action}"):
                apply(
                    "remember_phrase",
                    action=action,
                    phrase=fields.get(f"phrase_{action}", ""),
                )
    if state == before:
        return state, False
    state["asked"] = options["asked"]
    state["review_edit"] = True
    return state, True
