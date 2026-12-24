"""Turn action instances into provisional lines with their catalog evidence."""

from dataclasses import dataclass, field, replace

from giwrvu.catalog import SPECIAL, Action, Catalog
from giwrvu.engine.models import (
    ActionInstance,
    CodedCase,
    CodedLine,
    DroppedLine,
    Reason,
)
from giwrvu.extract.display import displayed
from giwrvu.preferences import REVIEWABLE, row_key
from giwrvu.refdata.fee_schedule import Fee
from giwrvu.settings import CodingSettings

IMAGE = "ercp_image_interpretation"
FLAG_MESSAGES = {
    "needs:readers_disagree": "Choose a reading or edit the case.",
    "check:reader_audit": "Quick check: is this exactly what you did, as written?",
    "check:extra_words": "Some words beside this procedure had no match",
    "check:assumed_site": "Organ taken from your words",
    "check:assumed_default": "Confirm the assumed default.",
    "check:count_and_duct": "Check the count and duct.",
    "check:debris_found": "Confirm that material was removed.",
    "check:implied_procedure": "Confirm the exam inferred from the procedure type.",
    "check:attempted": "You tried this and stopped. Count it as a discontinued procedure?",
    "check:default_held": "Pancreatic only. Sweep and sphincterotomy were not added. Add them?",
    "check:sp_read_as_done": "Was this done today?",
    "check:planned_mention": "Review the planned step.",
    "check:diagnosis_only": "This note gives only a diagnosis. Was it an exam only, or was something done?",
    "check:negated_or_attempted": "Confirm whether this action was performed.",
    "needs:nothing_removed": "The text says nothing was removed. Review this action before confirming.",
    "check:payer": "Confirm the payer.",
    "check:removal_plus_placement": "Check for a possible exchange in the same duct.",
    "check:variant": "Check the selected option.",
    "needs:choice": "A choice is still required.",
    "needs:dilation_technique": "Which technique did you use for this dilation?",
    "needs:no_code": "No dedicated code is supplied.",
    "needs:incomplete_exam": "Choose reduced or discontinued exam and record the extent reached.",
    "needs:screening_risk": "Choose the screening risk from the catalog.",
    "needs:unlisted": "Choose a comparison code or leave this line without a value.",
    "check:history_mention": "Was this done today instead?",
    "check:not_coded": "Review the context that was left uncoded.",
    "check:typo": "Check the approximate spelling match.",
    "check:model": "Check the suggested action.",
    "check:unreviewed": "Please check this catalog entry.",
    "check:edited": "This edit differs from the rule suggestion.",
    "removed": "Removed during review.",
    "check:assumed_same_duct": "The same duct was assumed.",
    "check:assumed_same_site": "The same site was assumed.",
    "check:assumed_same_lesion": "The same lesion was assumed.",
    "check:screening_modifier": "Check the modifier added for screening.",
    "check:incomplete_modifier": "Check the modifier added for the incomplete exam.",
    "check:modifier_51": "Check the secondary procedure modifier.",
    "check:allowed_with_modifier": "A modifier requires a justified separate service.",
    "check:separate_service": "Check the added separate service modifier.",
    "check:possible_exchange": "Check for a possible exchange in the same duct.",
    "check:ncci_unavailable": "Practitioner checks were unavailable for this date.",
    "check:fees_unavailable": "Work values were unavailable for this release.",
    "needs:unmapped": "Some words could not be matched.",
    "needs:procedure_type": "Choose a procedure type.",
    "needs:count": "Enter a positive number of units.",
    "needs:never_together": "The pair cannot be reported together.",
    "needs:manual_value": "This line needs a manual work value.",
    "needs:variant": "Choose the option that applies.",
    "needs:open": "This catalog entry is still open.",
    "needs:unsourced": "This catalog entry needs a source.",
    "needs:no_lines": "No codes were suggested.",
    "needs:unit_limit_exceeded": "The units exceed the daily limit.",
    "needs:primary": "A primary procedure is missing.",
    "needs:sedation_confirmation": "Check who provided sedation and the minutes.",
    "needs:partial_interval": "Confirm the units for the partial interval.",
    "family_base": "Included in another procedure in the same family.",
    "always": "Included in another procedure.",
    "same_duct": "Included in the procedure on the same duct.",
    "same_lesion": "Included in the procedure on the same lesion.",
    "same_site": "Included in the procedure at the same site.",
    "nothing_removed": "Omitted because nothing was removed.",
    "procedure_bleeding": "Omitted because the procedure caused the bleeding.",
}


def flag_message(key: str) -> str:
    return FLAG_MESSAGES.get(key, "Review this item.")


@dataclass
class Candidate:
    row: Action
    sources: list[ActionInstance]
    line: CodedLine
    fee: Fee | None = None
    separate_from: set[str] = field(default_factory=set)
    no_modifiers: bool = False

    @property
    def unlisted(self) -> bool:
        return self.row.unlisted

    def modify(self, modifier: str, key: str, message: str, *, other=None):
        if (
            not self.unlisted
            and not self.no_modifiers
            and modifier not in self.line.modifiers
        ):
            self.line.modifiers.append(modifier)
            self.line.explain(key, message, other=other)

    def merge(self, other: "Candidate"):
        self.sources.extend(other.sources)
        self.separate_from.update(other.separate_from)
        for action_id in other.line.action_ids:
            if action_id not in self.line.action_ids:
                self.line.action_ids.append(action_id)
        self.line.spans.extend(other.line.spans)
        for reason in other.line.reasons:
            if reason not in self.line.reasons:
                self.line.reasons.append(reason)
        self.line.explain(
            "repeat_once", f"Repeated occurrences of {self.row.code} count once."
        )


def _variant(rows, action, defaults):
    for row in rows:
        attr = row.variant_attr
        if not attr:
            return row, ""
        value = action.attrs.get(attr)
        if (value or defaults.get(attr)) == row.variant_value:
            return row, "" if value else attr
    return None, ""


def _special(case, action):
    key = action.alias_flag
    if action.action_id == "_incomplete":
        key = "needs:incomplete_exam"
    elif action.action_id == "_included":
        case.reasons.append(
            Reason(
                "included",
                "This phrase is included and adds no line.",
                action.action_id,
            )
        )
    if key:
        case.reasons.append(Reason(key, flag_message(key), action.action_id))


def _units(case, row, action):
    """Yield a source and unit count for each provisional line."""
    attrs = action.attrs
    if row.units_rule in ("first_15_min", "each_extra_15_min"):
        minutes = attrs.get("minutes")
        if (
            attrs.get("sedation_by_me") is not True
            or type(minutes) is not int
            or minutes < 1
        ):
            case.reasons.append(
                Reason(
                    "needs:sedation_confirmation",
                    "Confirm who provided sedation and enter minutes before adding a line.",
                    row.action_id,
                )
            )
            return
        if minutes % 15:
            case.reasons.append(
                Reason(
                    "needs:partial_interval",
                    "Confirm units for the partial interval.",
                    row.action_id,
                )
            )
        units = 1 if row.units_rule == "first_15_min" else minutes // 15 - 1
        if units > 0:
            yield action, units
    elif row.units_rule in ("per_stent", "per_duct"):
        count = attrs.get("count", 1)
        if type(count) is not int or count < 1:
            case.reasons.append(
                Reason("needs:count", "Enter a positive unit count.", row.action_id)
            )
            return
        if row.units_rule == "per_duct" and attrs.get("ducts") == "both":
            for duct in ("biliary", "pancreatic"):
                yield replace(action, attrs={**attrs, "duct": duct}), 1
        else:
            for _ in range(count):
                yield action, 1
    else:
        yield action, 1


ERCP_DEFAULTS = {"ercp_stone_removal", "ercp_sphincterotomy"}
SWEEP_NOTE = (
    "Whether a sweep with only sludge supports this code is with the coding team."
)


def _ercp_defaults(case, catalog, settings, match, decisions):
    # Check the displayed reading before any default can count as evidence.
    done = displayed(case, catalog).actions
    if not any(
        row.family == "ercp" for name in done for row in catalog.actions.get(name, ())
    ):
        return
    ids = {a.action_id for a in case.actions}
    _procedure_defaults(case, catalog, settings, match, decisions, ids)
    if settings.ercp_image_interpretation_default and IMAGE not in ids:
        case.actions.append(ActionInstance(IMAGE, origin="implied"))


def _procedure_defaults(case, catalog, settings, match, decisions, ids):
    if match and (match.interrupted or "needs:incomplete_exam" in match.flags):
        return
    if "_incomplete" in ids:
        return
    prior = bool(ids & {"ercp_stent_exchange", "ercp_stent_removal"}) or (
        match and match.prior_ercp
    )
    # An explicit negative, plan or removal by the reviewer always takes priority.
    if match:
        ids.update(k for p in match.planned for k in p.action_ids)
    for name, add in (
        (
            "ercp_stone_removal",
            settings.ercp_sweep_default and not (match and match.has_sweep),
        ),
        ("ercp_sphincterotomy", settings.ercp_sphincterotomy_default and not prior),
    ):
        if add and name in catalog.actions and name not in ids:
            if match and match.pancreatic_only:
                answer = decisions.state.get("held_defaults") if decisions else None
                if answer is None:
                    key = "check:default_held"
                    case.reasons.append(Reason(key, flag_message(key)))
                if not answer:
                    return
            case.actions.append(
                ActionInstance(
                    name,
                    origin="implied",
                    context="ercp",
                    cleared_flags=("check:debris_found",),
                )
            )


def _defaults(case, catalog, settings):
    any_pancreatic = any(
        a.attrs.get("duct") == "pancreatic"
        or a.attrs.get("ducts") in ("pancreatic", "both")
        for a in case.actions
        if not a.not_done
    )
    defaults = {
        "extent": settings.default_eus_extent,
        "scope": settings.default_scope,
        "ducts": "both" if any_pancreatic else "biliary",
    }
    ids = {a.action_id for a in case.actions}
    extras = [
        name
        for name, rows in catalog.actions.items()
        if rows[0].units_rule == "each_extra_15_min"
    ]
    if len(extras) == 1 and extras[0] not in ids:
        for source in case.actions:
            rows = catalog.actions.get(source.action_id)
            if (
                rows
                and rows[0].units_rule == "first_15_min"
                and source.attrs.get("sedation_by_me") is True
                and isinstance(source.attrs.get("minutes"), int)
                and source.attrs["minutes"] >= 30
            ):
                case.actions.append(replace(source, action_id=extras[0], origin="rule"))
                break
    return defaults


def _line(row, source, units=1):
    return CodedLine(
        row.code,
        units=units,
        action_ids=[row.action_id],
        comparator=row.comparator,
        spans=[source.span] if source.span is not None else [],
        label=row.label,
        review_key=f"{source.reference}/0",
    )


def resolve(
    case: CodedCase,
    catalog: Catalog,
    settings: CodingSettings,
    *,
    decisions=None,
    reviewed=(),
    match=None,
) -> list[Candidate]:
    _ercp_defaults(case, catalog, settings, match, decisions)
    defaults = _defaults(case, catalog, settings)
    if decisions:
        decisions.defaults(case)
    candidates = []
    for action in case.actions:
        name = action.action_id
        if action.not_done and "check:negated_or_attempted" not in action.flags:
            continue
        if name in SPECIAL:
            _special(case, action)
            continue
        rows = catalog.actions.get(name, [])
        short = bool(decisions and decisions.short_colon(rows))
        if short:
            counterpart = "sig_" + name.removeprefix("colon_")
            rows = (
                catalog.actions.get(counterpart, [])
                if name.startswith("colon_")
                else []
            )
        row, assumed = _variant(rows, action, defaults)
        if row is None or not row.code or row.units_rule == "none":
            key = "needs:variant" if rows and not row else "needs:no_code"
            message = (
                "Choose a valid variant."
                if key == "needs:variant"
                else flag_message(key)
            )
            case.reasons.append(Reason(key, message, name))
            for flag in dict.fromkeys([*action.flags, *(r.flag for r in rows)]):
                if flag and flag != key:
                    case.reasons.append(Reason(flag, flag_message(flag), name))
            continue
        if (
            row.flag == "check:debris_found"
            and action.attrs.get("debris_found") is False
        ):
            reason = Reason(
                "nothing_removed",
                f"Omitted {row.code} because nothing was removed.",
                name,
            )
            case.reasons.append(reason)
            case.dropped.append(DroppedLine(_line(row, action), reason))
            continue
        if (
            name.endswith("_bleeding_control")
            and action.attrs.get("procedure_caused") is True
        ):
            reason = Reason(
                "procedure_bleeding",
                f"Omitted {row.code} because the procedure caused the bleeding.",
                name,
            )
            case.reasons.append(reason)
            case.dropped.append(DroppedLine(_line(row, action), reason))
            continue
        for index, (source, units) in enumerate(_units(case, row, action)):
            line = _line(row, source, units)
            line.review_key = f"{source.reference}/{index}"
            item = Candidate(row, [source], line, no_modifiers=short)
            saved = (
                assumed == "extent"
                and row.family == "eus"
                and "default_eus_extent" in settings.saved_defaults
            ) or (
                name == IMAGE
                and source.origin == "implied"
                and assumed == "ducts"
                and "ercp_image_interpretation_default" in settings.saved_defaults
            )
            if name in ERCP_DEFAULTS and source.origin == "implied":
                line.explain("saved_default", "Added by your default")
                line.explain("sweep_note", SWEEP_NOTE)
            if source.attrs.get("discontinued"):
                item.modify("53", "discontinued", "Discontinued procedure.")
            if saved:
                line.explain("saved_default", "Added by your default")
            elif assumed and not (
                assumed == "scope"
                and row.family == "egd"
                and row.variant_value == "egd"
            ):
                line.explain(
                    "check:assumed_default",
                    f"Assumed {assumed} {defaults[assumed]} for {row.code}.",
                )
            if row.modifier:
                item.modify(
                    row.modifier,
                    "catalog_modifier",
                    f"The catalog adds {row.modifier} to {row.code}.",
                )
            if row.units_rule in ("per_stent", "per_duct"):
                line.explain(
                    row.units_rule, f"Each unit of {row.code} gets a separate line."
                )
            if row.units_rule in ("first_15_min", "each_extra_15_min"):
                line.explain(
                    row.units_rule,
                    f"Used the recorded minutes for {units} unit(s) of {row.code}.",
                )
            for flag in action.flags:
                if flag != "check:sp_read_as_done":
                    line.explain(flag, flag_message(flag))
            if action.fuzzy:
                line.explain("check:typo", "Confirm the approximate phrase match.")
            if action.origin == "model":
                line.explain("check:model", "Confirm the model's suggested action.")
            if (
                row.flag
                and row.flag != "check:assumed_default"
                and row.flag not in line.flags
                and row.flag not in action.cleared_flags
            ):
                line.explain(row.flag, flag_message(row.flag))
            if row.status == "open":
                line.explain(
                    f"needs:{row.status}",
                    f"The catalog entry for {row.code} is {row.status}.",
                )
            elif row.status in REVIEWABLE and row_key(row) not in reviewed:
                line.explain(
                    "check:unreviewed", f"The coding team has not reviewed {row.code}."
                )
            candidates.append(item)
    return candidates
