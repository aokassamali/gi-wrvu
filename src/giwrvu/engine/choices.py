"""Validate and record review choices using catalog and fee schedule evidence."""

import json
import re
from collections import Counter

from giwrvu.catalog import CONTEXTS
from giwrvu.privacy import identifiers
from giwrvu.refdata.fee_schedule import lookup, release_loaded
from giwrvu.refdata.ncci import CODE


class ReviewError(ValueError):
    """The review request cannot safely be applied to this snapshot."""


def require(condition, message="That choice is unavailable for this case."):
    if not condition:
        raise ReviewError(message)


def review_lines(row, lines):
    """M5a snapshots predate stable source keys. Recover them from saved spans."""
    result = []
    seen = Counter()
    for item in lines:
        line = dict(item)
        if not line["review_key"]:
            name = line["action_id"]
            spans = json.loads(line["spans"])
            start = next(
                (
                    s["start"]
                    for s in json.loads(row["spans"])
                    if name in s["action_ids"] and [s["start"], s["end"]] in spans
                ),
                "auto",
            )
            ref = f"{name}@{start}"
            line["review_key"] = f"{ref}/{seen[ref]}"
            seen[ref] += 1
        result.append(line)
    return result


def sources(row, lines):
    """Describe even the actions which could not produce a code yet."""
    actions = {}
    for action in json.loads(row["details"]):
        name = action["action_id"]
        if "source" not in action:
            start = next(
                (
                    s["start"]
                    for s in json.loads(row["spans"])
                    if name in s["action_ids"]
                ),
                "auto",
            )
            action["source"] = f"{name}@{start}"
        actions[action["source"]] = action
    for line in lines:
        ref = line["review_key"].split("/")[0]
        actions.setdefault(
            ref, {"action_id": line["action_id"], "attrs": {}, "source": ref}
        )
    return actions


def variants(catalog, name):
    return {
        row.variant_value: row.label
        for row in catalog.actions.get(name, [])
        if row.variant_attr
    }


def is_colon(row):
    return row["family"] == "colon" or any(
        a["context"] == "colon" for a in json.loads(row["details"])
    )


def unlisted(catalog, line):
    return any(
        r.code == line["code"]
        and (r.family == "unlisted" or r.variant_value == "unlisted")
        for r in catalog.actions.get(line["action_id"], [])
    )


def _positive(value):
    require(re.fullmatch(r"[1-9]\d*", str(value)), "Enter a positive whole number.")
    require(not identifiers(str(value)), "Check that number before saving.")
    return int(value)


def acknowledgements(flags):
    # Acknowledgement never substitutes for evidence, a mandatory choice or
    # an edit to an invalid line.
    dedicated = {
        "needs:unmapped",
        "needs:procedure_type",
        "needs:count",
        "needs:no_code",
        "needs:no_lines",
        "needs:unit_limit_exceeded",
        "needs:never_together",
        "needs:nothing_removed",
        "needs:manual_value",
        "needs:primary",
        "needs:incomplete_exam",
        "needs:choice",
        "needs:screening_risk",
        "needs:variant",
        "needs:sedation_confirmation",
        "needs:unlisted",
        "check:history_mention",
        "check:not_coded",
        "check:count_and_duct",
        "check:debris_found",
    }
    return [k for k in flags if k not in dedicated]


def _acknowledge(state, line, case, flags):
    allowed = acknowledgements(flags)
    require(allowed, "Use the specific review control for this item.")
    target = line["review_key"] if line else "case"
    state.setdefault("accepted", {})[target] = {
        "flags": allowed,
        "signature": signature(line) if line else case["family"],
    }


def signature(line):
    return [line["code"], line["units"], json.loads(line["modifiers"])]


def catalog_options(catalog):
    """Expose the maintainer's labels and alias vocabulary, grouped by context."""
    entries = []
    for name, rows in catalog.actions.items():
        aliases = [a for a in catalog.aliases if a.action_id == name]
        entries.append(
            {
                "id": name,
                "label": " / ".join(dict.fromkeys(r.label for r in rows)),
                "phrases": " · ".join(a.pattern for a in aliases),
                "contexts": " ".join(
                    sorted({rows[0].family, *(a.context for a in aliases)})
                ),
            }
        )
    return sorted(entries, key=lambda x: x["label"].casefold())


def controls(row, lines, catalog):
    """Tell the UI what evidence is missing, including actions without a line."""
    flags = json.loads(row["reasons"])
    actions = sources(row, lines)
    missing = []
    needs = sum(k.startswith("needs:") for k in flags)
    gaps = sum(s["class"] == "unmapped" for s in json.loads(row["spans"]))
    needs += max(0, gaps - 1)
    for line in lines:
        reasons = json.loads(line["reasons"])
        needs += sum(k.startswith("needs:") for k in reasons)
        source = line["review_key"].split("/")[0]
        action = actions[source]
        attrs = action["attrs"]
        name = action["action_id"]
        choices = variants(catalog, name)
        row_options = catalog.actions.get(name, [])
        current = next(
            (r.variant_value for r in row_options if r.code == line["code"]), None
        )
        line.update(
            source=source,
            acknowledge=bool(acknowledgements(reasons)),
            sweep=bool(
                {"check:debris_found", "needs:nothing_removed"}.intersection(reasons)
            ),
            comparison=unlisted(catalog, line),
            variant_options=choices,
            current=current,
            choose_variant=bool(
                choices
                and {
                    "check:variant",
                    "check:assumed_default",
                    "needs:choice",
                    "check:payer",
                }.intersection(reasons)
            ),
            ask_count=("check:count_and_duct" in reasons and "count" not in attrs)
            or "needs:count" in reasons,
            ask_duct="check:count_and_duct" in reasons and "duct" not in attrs,
        )
    for ref, action in actions.items():
        name = action["action_id"]
        rows = catalog.actions.get(name, [])
        if not rows or any(line["source"] == ref for line in lines):
            continue
        missing.append(
            {
                "source": ref,
                "label": rows[0].label,
                "variants": variants(catalog, name),
                "sedation": rows[0].units_rule == "first_15_min",
                "minutes": action["attrs"].get("minutes", ""),
                "count": rows[0].units_rule in {"per_stent", "per_duct"}
                and "needs:count" in flags,
            }
        )
    return {
        "needs": needs,
        "unresolved": missing,
        "colon": is_colon(row),
        "risks": variants(catalog, "colon_screening_medicare"),
        "risk": json.loads(row["review_state"]).get("risk", ""),
        "acknowledge": bool(acknowledgements(flags)),
        "ask_context": "needs:procedure_type" in flags,
        "incomplete": "needs:incomplete_exam" in flags,
    }


def record(state, row, lines, operation, fields, catalog, database):
    """Only normalized, validated choices go into the SQLite review state."""
    actions = sources(row, lines)
    reasons = json.loads(row["reasons"])
    source = fields.get("source")
    name = fields.get("action")
    decision = fields.get("decision")
    code = fields.get("code", "").strip().upper()
    line = None
    if "line_id" in fields:
        line = next(
            (item for item in lines if str(item["line_id"]) == str(fields["line_id"])),
            None,
        )
        require(line is not None, "This line changed. Reload the case.")
        key = line["review_key"]
        source = key.split("/")[0]
        reasons = json.loads(line["reasons"])
        require(not line["dropped"] or operation == "looks_right")
    if operation == "looks_right":
        _acknowledge(state, line, row, reasons)
    elif operation == "context":
        require("needs:procedure_type" in reasons and fields.get("context") in CONTEXTS)
        state["context"] = fields["context"]
    elif operation in ("pick", "not_procedure", "today"):
        kind = "history" if operation == "today" else "unmapped"
        part = next(
            (
                p
                for p in json.loads(row["spans"])
                if p["class"] == kind and str(p["start"]) == str(fields.get("start"))
            ),
            None,
        )
        require(part is not None)
        if operation == "today":
            require(part["action_ids"])
            state.setdefault("today", []).append(part["start"])
        else:
            require(operation == "not_procedure" or name in catalog.actions)
            state.setdefault("gaps", {})[str(part["start"])] = (
                name if operation == "pick" else None
            )
    elif operation == "screening":
        payer = fields.get("screening")
        require(is_colon(row) and payer in {"none", "medicare", "other"})
        state["screening"] = payer
        risk = fields.get("risk", "")
        require(not risk or risk in variants(catalog, "colon_screening_medicare"))
        state["risk"] = risk if payer == "medicare" else ""
    elif operation == "incomplete":
        require(
            "needs:incomplete_exam" in reasons
            and decision in ("reduced", "discontinued")
        )
        extent = fields.get("extent", "").strip()
        require(
            extent and len(extent) <= 160 and not identifiers(extent),
            "Enter the extent without identifiers or full dates.",
        )
        state.update(
            incomplete=decision,
            extent_reached=extent,
            medicare=fields.get("medicare") == "yes",
        )
    elif operation == "add":
        require(name in catalog.actions)
        state.setdefault("added", []).append(name)
    elif operation == "manual":
        require(CODE.fullmatch(code), "Enter a five-character code.")
        state.setdefault("manual", []).append(code)
    elif operation in {"variant", "details", "sedation", "sweep", "omit"}:
        require(source in actions)
        name = actions[source]["action_id"]
        attrs = state.setdefault("attributes", {}).setdefault(source, {})
        if operation == "variant":
            choice = fields.get("variant")
            require(
                choice in variants(catalog, name), "Choose a variant from the catalog."
            )
            attrs[catalog.actions[name][0].variant_attr] = choice
            state.setdefault("variants", {})[source] = choice
        elif operation == "details":
            require("count" in fields or "duct" in fields)
            if "count" in fields:
                attrs["count"] = _positive(fields["count"])
            if "duct" in fields:
                require(fields["duct"] in {"biliary", "pancreatic"})
                attrs["duct"] = fields["duct"]
        elif operation == "sweep":
            require(
                line
                and decision in {"drop", "keep"}
                and {"needs:nothing_removed", "check:debris_found"}.intersection(
                    reasons
                )
            )
            attrs["debris_found"] = decision == "keep"
        elif operation == "sedation":
            require(any(r.units_rule == "first_15_min" for r in catalog.actions[name]))
            require(decision in {"self", "team"})
            attrs["sedation_by_me"] = decision == "self"
            if decision == "self":
                attrs["minutes"] = _positive(fields.get("minutes"))
        else:
            require(not any(r["review_key"].startswith(source + "/") for r in lines))
            state.setdefault("omit", []).append(source)
    elif line and operation == "comparison":
        require(unlisted(catalog, line) and "code" in fields)
        if code:
            require(
                CODE.fullmatch(code) and release_loaded(database, row["release"]),
                "Choose a valued comparison code.",
            )
            fee = lookup(database, row["release"], code)
            require(
                fee and fee.has_value and fee.work_rvu is not None,
                "Choose a comparison code with a work value.",
            )
        state.setdefault("comparisons", {})[key] = code
    elif line and operation in {"remove", "units", "modifier_add", "modifier_remove"}:
        edit = state.setdefault("edits", {}).setdefault(key, {})
        if operation == "remove":
            edit["removed"] = True
        elif operation == "units":
            edit["units"] = _positive(fields.get("units"))
        else:
            modifier = fields.get("modifier", "").strip().upper()
            require(
                not unlisted(catalog, line), "Unlisted codes cannot carry modifiers."
            )
            require(
                re.fullmatch("[A-Z0-9]{2}", modifier), "Enter a two-character modifier."
            )
            add = operation == "modifier_add"
            require(
                (modifier in json.loads(line["modifiers"])) != add,
                "Check the modifier on this line.",
            )
            edit.setdefault("modifiers", {})[modifier] = add
    else:
        raise ReviewError("Choose a review action for this case.")
