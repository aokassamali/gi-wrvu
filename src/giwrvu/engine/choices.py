"""Validate and record review choices using catalog and fee schedule evidence."""

import json
import re
from collections import Counter

from giwrvu.catalog import CONTEXTS
from giwrvu.engine.resolve import ERCP_DEFAULTS, SWEEP_NOTE
from giwrvu.preferences import REVIEWABLE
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


def dilation_options(catalog, line):
    """Offer only existing upper dilation actions for this line's scope."""
    scope = next(
        r.variant_value
        for r in catalog.actions[line["action_id"]]
        if r.code == line["code"]
    )
    return {
        name: r.label
        for name, rows in catalog.actions.items()
        if name.startswith("upper_dilation_")
        for r in rows
        if r.variant_value == scope and r.code
    }


def is_colon(row):
    return row["family"] == "colon" or any(
        a["context"] == "colon" for a in json.loads(row["details"])
    )


def required_inputs(row, lines):
    """Outstanding questions not represented by a needs flag, even on older drafts."""
    missing = set()
    if is_colon(row) and row["screening"] not in (
        "none",
        "medicare",
        "other",
        "0",
        False,
    ):
        missing.add("screening")
    actions = sources(row, lines)
    edits = json.loads(row["review_state"]).get("edits", {})
    for line in lines:
        if "check:count_and_duct" in json.loads(line["reasons"]):
            source = line["review_key"].partition("/")[0]
            if "count" not in actions[source]["attrs"] and "units" not in edits.get(
                line["review_key"], {}
            ):
                missing.add(source)
    return missing


def unlisted(catalog, line):
    return any(
        r.code == line["code"] and r.unlisted
        for r in catalog.actions.get(line["action_id"], [])
    )


def reviewable_row(catalog, line):
    if "check:unreviewed" not in json.loads(line["reasons"]):
        return None
    return next(
        (
            r
            for r in catalog.actions.get(line["action_id"], ())
            if r.code == line["code"]
            and r.status in REVIEWABLE
            and (
                not r.variant_attr
                or r.variant_value == line.get("current", r.variant_value)
            )
        ),
        None,
    )


def _positive(value):
    require(re.fullmatch(r"[1-9]\d*", str(value)), "Enter a positive whole number.")
    require(not identifiers(str(value)), "Check that number before saving.")
    return int(value)


def acknowledgements(flags, *, has_choices=False):
    # Acknowledgement never substitutes for evidence, a mandatory choice or
    # an edit to an invalid line.
    dedicated = {
        "needs:unmapped",
        "needs:procedure_type",
        "needs:count",
        "needs:dilation_technique",
        "needs:no_code",
        "needs:no_lines",
        "needs:unit_limit_exceeded",
        "needs:never_together",
        "needs:nothing_removed",
        "needs:manual_value",
        "needs:primary",
        "needs:incomplete_exam",
        "needs:screening_risk",
        "needs:variant",
        "needs:sedation_confirmation",
        "needs:unlisted",
        "check:history_mention",
        "check:attempted",
        "check:default_held",
        "needs:readers_disagree",
        "check:reader_audit",
        "check:sp_read_as_done",
        "check:not_coded",
        "check:extra_words",
        "check:count_and_duct",
        "check:debris_found",
        "check:assumed_same_duct",
        "check:assumed_same_site",
        "check:assumed_same_lesion",
    }
    if has_choices or "needs:variant" in flags:
        dedicated.update({"needs:choice", "check:payer"})
    return [k for k in flags if k not in dedicated]


def _acknowledge(state, line, case, flags, catalog, chosen=None):
    allowed = acknowledgements(
        flags, has_choices=line and variants(catalog, line["action_id"])
    )
    require(allowed, "Use the specific review control for this item.")
    if chosen:
        allowed = [k for k in allowed if k.partition(":")[2] == chosen]
        require(len(allowed) == 1)
    target = line["review_key"] if line else "case"
    accepted = state.setdefault("accepted", {})
    current = signature(line) if line else case["family"]
    previous = accepted.get(target, {})
    if previous.get("signature") == current:
        allowed.extend(previous["flags"])
    accepted[target] = {"flags": sorted(set(allowed)), "signature": current}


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


def _colon_exam(lines, catalog, target):
    return any(
        line["review_key"] == target
        and any(
            row.family == "colon" for row in catalog.actions.get(line["action_id"], ())
        )
        for line in lines
    )


def _exam_decisions(colon):
    return (
        ("past_flexure", "short_of_flexure") if colon else ("reduced", "discontinued")
    )


def exam_options(lines, catalog):
    choices = {}
    colon_seen = False
    for line in lines:
        if line["dropped"] or unlisted(catalog, line):
            continue
        row = next(
            (
                r
                for r in catalog.actions.get(line["action_id"], ())
                if r.code == line["code"]
            ),
            None,
        )
        if (
            not row
            or row.units_rule == "addon"
            or row.family in {"imaging", "sedation"}
        ):
            continue
        # Rule 15 asks for a single extent across all colonoscopy actions.
        if row.family == "colon":
            if colon_seen:
                continue
            colon_seen = True
        choices[line["review_key"]] = line["code"]
    return choices


def _inclusions(line, lines, actions, state):
    """A single inclusion flag can represent several separate questions."""
    flags = json.loads(line["reasons"])
    if line.get("links") is not None:
        by_key = {other["review_key"]: other for other in lines}
        return [
            {
                "scope": flag.removeprefix("check:assumed_"),
                "target": other_key.partition("/")[0],
                "code": by_key[other_key]["code"],
                "line_key": line_key,
                "other_key": other_key,
            }
            for flag, pairs in json.loads(line["links"]).items()
            if flag in flags and flag.startswith("check:assumed_same_")
            for line_key, other_key in pairs
            if other_key in by_key
        ]
    # M5.2 stored the parent code and the included spans.
    source = line["review_key"].partition("/")[0]
    answers = state.get("inclusions", {}).get(source, {})
    spans = json.loads(line["spans"])
    pending = []
    for other in lines:
        scope = other["drop_reason"]
        if (
            other["included_by"] != line["code"]
            or f"check:assumed_{scope}" not in flags
        ):
            continue
        if any(span not in spans for span in json.loads(other["spans"])):
            continue
        target = other["review_key"].partition("/")[0]
        attr = scope.removeprefix("same_")
        if answers.get(target, {}).get("scope") == scope or (
            actions[source]["attrs"].get(attr) and actions[target]["attrs"].get(attr)
        ):
            continue
        pending.append(
            {
                "scope": scope,
                "target": target,
                "code": other["code"],
                "line_key": line["review_key"],
                "other_key": other["review_key"],
            }
        )
    return pending


def _detail_fields(lines, actions, state):
    """Request missing attributes on both sides of an assumed inclusion."""
    fields = {}
    for line in lines:
        ref = line["review_key"].split("/")[0]
        attrs = actions[ref]["attrs"]
        flags = json.loads(line["reasons"])
        requested = fields.setdefault(ref, set())
        if "check:count_and_duct" in flags:
            requested.update({"count", "duct"} - attrs.keys())
            if "units" in state.get("edits", {}).get(line["review_key"], {}):
                requested.discard("count")
        if "needs:count" in flags:
            requested.add("count")
        for pair in _inclusions(line, lines, actions, state):
            field = pair["scope"].removeprefix("same_")
            if not attrs.get(field):
                requested.add(field)
            target = pair["target"]
            if not actions[target]["attrs"].get(field):
                fields.setdefault(target, set()).add(field)
    return fields


OPTION_FLAGS = {
    "check:variant",
    "check:assumed_default",
    "check:assumed_site",
    "check:payer",
    "needs:choice",
}


def controls(row, lines, catalog):
    """Tell the UI what evidence is missing, including actions without a line."""
    flags = json.loads(row["reasons"])
    actions = sources(row, lines)
    state = json.loads(row["review_state"])
    details = _detail_fields(lines, actions, state)
    missing = []
    required = required_inputs(row, lines)
    needs = sum(k.startswith("needs:") for k in flags) + len(required)
    gaps = sum(s["class"] == "unmapped" for s in json.loads(row["spans"]))
    needs += max(0, gaps - 1)
    for line in lines:
        reasons = json.loads(line["reasons"])
        needs += sum(k.startswith("needs:") for k in reasons)
        source = line["review_key"].split("/")[0]
        action = actions[source]
        requested = details.pop(source, set())
        name = action["action_id"]
        choices = variants(catalog, name)
        row_options = catalog.actions.get(name, [])
        current = next(
            (r.variant_value for r in row_options if r.code == line["code"]), None
        )
        line.update(
            source=source,
            dilations=dilation_options(catalog, line)
            if "needs:dilation_technique" in reasons
            else {},
            by_default=action.get("by_default", False),
            sweep_note=SWEEP_NOTE
            if name in ERCP_DEFAULTS and action.get("origin") == "implied"
            else "",
            inclusions=_inclusions(line, lines, actions, state),
            acknowledge=bool(acknowledgements(reasons, has_choices=bool(choices))),
            sweep=bool(
                {"check:debris_found", "needs:nothing_removed"}.intersection(reasons)
            ),
            comparison=unlisted(catalog, line) and not line.get("agreed_on"),
            needs_comparison="needs:unlisted" in reasons,
            variant_options=choices,
            attribute=row_options[0].variant_attr if row_options else "",
            current=action["attrs"].get(row_options[0].variant_attr, current)
            if row_options and row_options[0].variant_attr
            else current,
            choose_variant=bool(choices and OPTION_FLAGS.intersection(reasons)),
            ask_count="count" in requested,
            ask_duct="duct" in requested,
            ask_site="site" in requested,
            ask_lesion="lesion" in requested,
        )
        line["remember"] = reviewable_row(catalog, line) is not None
    for ref, action in actions.items():
        name = action["action_id"]
        rows = catalog.actions.get(name, [])
        if not rows or any(line["source"] == ref for line in lines):
            continue
        if not {
            "needs:variant",
            "needs:no_code",
            "needs:sedation_confirmation",
            "needs:count",
        }.intersection(action.get("issues", flags)):
            continue
        missing.append(
            {
                "source": ref,
                "span": action.get("span"),
                "label": rows[0].label,
                "variants": variants(catalog, name),
                "attribute": rows[0].variant_attr,
                "sedation": rows[0].units_rule in {"first_15_min", "each_extra_15_min"}
                and "needs:sedation_confirmation" in action.get("issues", flags),
                "minutes": action["attrs"].get("minutes", ""),
                "by_me": action["attrs"].get("sedation_by_me") is True,
                "count": rows[0].units_rule in {"per_stent", "per_duct"}
                and "needs:count" in flags,
            }
        )
    screening_keys = [
        line["review_key"]
        for line in lines
        if line["action_id"] in {"colon_diagnostic", "colon_screening_medicare"}
    ]
    if not screening_keys:
        screening_keys = [
            line["review_key"]
            for line in lines
            if not line["dropped"]
            and any(
                r.family == "colon" for r in catalog.actions.get(line["action_id"], ())
            )
        ]
    exams = exam_options(lines, catalog)
    pending = state.get("pending_exam", {})
    target = pending.get("exam") or (next(iter(exams)) if len(exams) == 1 else None)
    colon_extent = _colon_exam(lines, catalog, target)
    if pending.get("decision") not in _exam_decisions(colon_extent):
        pending = {k: v for k, v in pending.items() if k == "exam"}
    options = {
        "colon_extent": colon_extent,
        "screening_keys": screening_keys,
        "needs": max(needs, int(row["flag_level"] == "needs")),
        "unresolved": missing,
        "colon": is_colon(row),
        "ask_screening": "screening" in required and row["screening"] is None,
        "screening_known": "screening" in required and row["screening"] is not None,
        "risks": variants(catalog, "colon_screening_medicare")
        if any(
            not line["dropped"]
            and line["action_id"] in {"colon_diagnostic", "colon_screening_medicare"}
            for line in lines
        )
        else {},
        "risk": state.get("risk", ""),
        "acknowledge": bool(acknowledgements(flags)),
        "ask_context": "needs:procedure_type" in flags,
        "incomplete": "needs:incomplete_exam" in flags,
        "pending_exam": pending,
        "exams": exams,
    }
    # Keep identifiers only. Report text stays in the local prompt file and
    # cannot become input to pricing or coding decisions.
    asked = [tuple(key) for key in state.get("asked", ())]
    options["asked"] = list(
        dict.fromkeys([*asked, *_questions(options, lines, row["screening"])])
    )
    return options


def _questions(options, lines, screening):
    """Identify questions on the snapshot, including the choices in Edit codes."""
    if options["ask_context"]:
        yield "procedure_type", ""
    for action in options["unresolved"]:
        if action["sedation"]:
            yield "provider", ""
            if action["by_me"]:
                yield "sedation_minutes", ""
        elif action["count"]:
            yield "count", ""
        elif action["variants"]:
            yield action["attribute"], next(iter(action["variants"]))
    if options["incomplete"]:
        multiple = len(options["exams"]) > 1
        if multiple:
            yield "incomplete_line", ""
        pending = options["pending_exam"]
        if not multiple or pending.get("exam"):
            yield "colon_extent" if options["colon_extent"] else "incomplete", ""
            if pending.get("decision"):
                yield "extent_reached", ""
    if options["colon"]:
        yield "screening", ""
        if options["risks"] and screening == "medicare":
            yield "risk", ""
    for line in lines:
        for pair in line["inclusions"]:
            yield pair["scope"], ""
        for name in ("count", "duct"):
            if line["ask_" + name]:
                yield name, ""
        if line["dropped"]:
            continue
        if line["sweep"]:
            yield "sweep_result", ""
        if line["dilations"]:
            yield "dilation_technique", ""
        if line["comparison"]:
            yield "comparator", ""
        if line["variant_options"]:
            yield line["attribute"], next(iter(line["variant_options"]))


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
        _acknowledge(state, line, row, reasons, catalog, fields.get("flag"))
    elif operation == "dilation":
        require(line and "needs:dilation_technique" in reasons)
        require(name in dilation_options(catalog, line))
        state.setdefault("dilations", {})[source] = name
    elif operation == "attempt":
        require(actions.get(source, {}).get("attempt") and decision in ("yes", "no"))
        state.setdefault("attempts", {})[source] = decision == "yes"
    elif operation == "held_defaults":
        require("check:default_held" in reasons and decision in ("yes", "no"))
        state["held_defaults"] = decision == "yes"
    elif operation == "sp_today":
        require(actions.get(source, {}).get("sp"))
        state.setdefault("sp_today", []).append(source)
    elif operation == "context":
        require("needs:procedure_type" in reasons and fields.get("context") in CONTEXTS)
        state["context"] = fields["context"]
    elif operation in ("pick", "not_procedure", "today"):
        kinds = {"history"} if operation == "today" else {"unmapped", "extra"}
        part = next(
            (
                p
                for p in json.loads(row["spans"])
                if p["class"] in kinds and str(p["start"]) == str(fields.get("start"))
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
        risk = fields.get("risk", state.get("risk", ""))
        require(not risk or risk in variants(catalog, "colon_screening_medicare"))
        state["risk"] = risk if payer == "medicare" else ""
    elif operation in {"exam_choice", "incomplete"}:
        require("needs:incomplete_exam" in reasons)
        exams = exam_options(lines, catalog)
        pending = state.get("pending_exam", {})
        target = (
            fields.get("exam")
            or pending.get("exam")
            or (next(iter(exams)) if len(exams) == 1 else "")
        )
        require(target in exams, "Choose the exam that was incomplete.")
        if operation == "exam_choice" and "exam" in fields:
            state["pending_exam"] = {"exam": target}
        else:
            colon = _colon_exam(lines, catalog, target)
            answer = decision or fields.get("colon_extent")
            if (
                operation == "incomplete"
                and not answer
                and pending.get("exam", target) == target
            ):
                answer = pending.get("decision")
            require(answer in _exam_decisions(colon))
            if operation == "exam_choice":
                state["pending_exam"] = {"exam": target, "decision": answer}
            else:
                extent = fields.get("extent", "").strip()
                require(
                    extent and len(extent) <= 160 and not identifiers(extent),
                    "Enter the extent without identifiers or full dates.",
                )
                state.pop("pending_exam", None)
                state.update(incomplete=answer, exam=target, extent_reached=extent)
    elif operation == "add":
        require(name in catalog.actions)
        state.setdefault("added", []).append(name)
    elif operation == "manual":
        require(CODE.fullmatch(code), "Enter a five-character code.")
        state.setdefault("manual", []).append(code)
    elif operation in {"variant", "details", "sedation", "sweep", "omit"}:
        require(source in actions and actions[source]["action_id"] in catalog.actions)
        name = actions[source]["action_id"]
        attrs = state.setdefault("attributes", {}).setdefault(source, {})
        if operation == "variant":
            choice = fields.get("variant")
            require(
                choice in variants(catalog, name), "Choose one of the listed options."
            )
            attr = catalog.actions[name][0].variant_attr
            if actions[source]["attrs"].get(attr) != choice:
                for existing in lines:
                    key = existing["review_key"]
                    if key.startswith(source + "/") and unlisted(catalog, existing):
                        # A different option may share the original code and site.
                        state.get("comparisons", {}).pop(key, None)
                        state.setdefault("changed_options", {})[key] = choice
            attrs[attr] = choice
            original = next(
                (r["code"] for r in lines if r["review_key"].startswith(source + "/")),
                None,
            )
            state.setdefault("original_codes", {}).setdefault(source, original)
            state.setdefault("variants", {})[source] = choice
        elif operation == "details":
            wanted = _detail_fields(lines, actions, state).get(source, set())
            if "needs:count" in actions[source].get("issues", reasons):
                wanted.add("count")
            provided = fields.keys() & {"count", "duct", "lesion", "site"}
            require(
                provided and provided <= wanted,
                "Answer only the questions shown on this card.",
            )
            if "count" in fields:
                attrs["count"] = _positive(fields["count"])
            if "duct" in fields:
                require(fields["duct"] in {"biliary", "pancreatic"})
                attrs["duct"] = fields["duct"]
            for key in provided & {"site", "lesion"}:
                value = fields[key].strip().lower()
                require(
                    value and len(value) <= 60 and not identifiers(value),
                    "Enter a short detail without identifiers.",
                )
                attrs[key] = value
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
            require(
                any(
                    r.units_rule in {"first_15_min", "each_extra_15_min"}
                    for r in catalog.actions[name]
                )
            )
            require(decision in {"self", "team"})
            attrs["sedation_by_me"] = decision == "self"
            if decision == "self" and "minutes" in fields:
                attrs["minutes"] = _positive(fields.get("minutes"))
        else:
            require(not any(r["review_key"].startswith(source + "/") for r in lines))
            state.setdefault("omit", []).append(source)
    elif line and operation == "inclusion":
        target = fields.get("target")
        choice = next(
            (
                c
                for c in _inclusions(line, lines, actions, state)
                if c["target"] == target
            ),
            None,
        )
        require(choice and decision in {"same", "different"})
        source = choice["line_key"].partition("/")[0]
        state.setdefault("inclusions", {}).setdefault(source, {})[target] = {
            "scope": choice["scope"],
            "decision": decision,
        }
    elif line and operation == "comparison":
        require(
            unlisted(catalog, line)
            and not line.get("agreed_on")
            and ("code" in fields or decision == "leave")
        )
        if decision == "leave":
            code = ""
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
        site = actions[source]["attrs"].get("site", "")
        state.setdefault("comparisons", {})[key] = {
            "code": line["code"],
            "site": site,
            "comparator": code,
        }
        if fields.get("remember") in ("yes", "on", "1", True):
            return line["action_id"], site, line["label"], code
    elif line and operation in {"remove", "units", "modifier_add", "modifier_remove"}:
        edit = state.setdefault("edits", {}).setdefault(key, {})
        if operation == "remove":
            edit["removed"] = True
            # A repeated reference may be part of the very same displayed line.
            spans = json.loads(line["spans"])
            for ref, action in actions.items():
                if (
                    ref != source
                    and action["action_id"] == line["action_id"]
                    and action.get("span") in spans
                ):
                    state["edits"].setdefault(ref + "/0", {})["removed"] = True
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
