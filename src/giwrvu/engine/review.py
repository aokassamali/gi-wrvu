"""Replay a reviewer's choices at the corresponding stages of the coding engine."""

from dataclasses import dataclass, replace

from giwrvu.catalog import Action, Catalog
from giwrvu.engine.models import (
    ActionInstance,
    CodedLine,
    DroppedLine,
    Reason,
    Unmapped,
)
from giwrvu.engine.resolve import Candidate, flag_message


def _discard(reasons, keys):
    reasons[:] = [r for r in reasons if r.key not in keys]


def _edited(line, differs=True):
    line.origin = "edited"
    if differs:
        line.explain("check:edited", flag_message("check:edited"))


@dataclass
class Decisions:
    state: dict
    catalog: Catalog

    def apply(self, match, raw):
        """Replay text choices by original offsets, keeping untouched spans."""
        for gaps in (match.unmapped, match.extra):
            self._gaps(match, gaps)
        if not match.extra:
            _discard(match.reasons, {"check:extra_words"})
        self._restore_history(match)
        for index, name in enumerate(self.state.get("added", [])):
            match.actions.append(
                ActionInstance(
                    name,
                    origin="manual",
                    context=match.context,
                    review_id=f"{name}@added{index}",
                )
            )
        self._apply_answers(match, raw)
        match.infer_sites(self.catalog)

    def _gaps(self, match, gaps):
        for gap in gaps.copy():
            start = str(gap.span[0])
            if start not in self.state.get("gaps", {}):
                continue
            gaps.remove(gap)
            name = self.state["gaps"][start]
            if name:
                match.actions.append(
                    ActionInstance(
                        name, span=gap.span, context=match.context, origin="manual"
                    )
                )
            else:
                match.not_coded.append(gap)

    def _restore_history(self, match):
        for past in match.history.copy():
            if past.span[0] in self.state.get("today", []):
                match.history.remove(past)
                for name in past.action_ids:
                    match.actions.append(
                        ActionInstance(
                            name, span=past.span, context=match.context, origin="manual"
                        )
                    )
        if not any(p.action_ids for p in match.history):
            _discard(match.reasons, {"check:history_mention"})

    def _apply_answers(self, match, raw):
        kept = []
        for original in match.actions:
            action = self._attributes(original)
            if (
                action.reference in self.state.get("omit", [])
                or action.attrs.get("sedation_by_me") is False
            ):
                if action.span:
                    match.not_coded.append(
                        Unmapped(raw[slice(*action.span)], action.span)
                    )
            else:
                kept.append(action)
        match.actions[:] = kept
        if match.not_coded and "check:not_coded" not in match.flags:
            match.reasons.append(
                Reason("check:not_coded", flag_message("check:not_coded"))
            )
        if self.state.get("incomplete"):
            _discard(match.reasons, {"needs:incomplete_exam"})

    def _attributes(self, action):
        technique = self.state.get("dilations", {}).get(action.reference)
        if technique and "needs:dilation_technique" in action.flags:
            action = replace(
                action,
                action_id=technique,
                review_id=action.reference,
                alias_flag="",
                origin="manual" if technique != action.action_id else action.origin,
            )
        answers = self.state.get("attributes", {}).get(action.reference, {})
        attrs = action.attrs | answers
        clear = set(action.cleared_flags)
        if action.reference in self.state.get("sp_today", []):
            clear.add("check:sp_read_as_done")
        if action.reference in self.state.get("attempts", {}):
            clear.add("check:attempted")
            if self.state["attempts"][action.reference]:
                action = replace(action, not_done=False)
                attrs["discontinued"] = True
        if "site" in answers:
            clear.add("check:assumed_site")
        if "debris_found" in answers:
            clear.update(
                [
                    "check:debris_found",
                    "needs:nothing_removed",
                    "check:negated_or_attempted",
                ]
            )
        if "count" in attrs and "duct" in attrs:
            clear.add("check:count_and_duct")
        if action.reference in self.state.get("variants", {}):
            clear.update(
                [
                    "check:variant",
                    "needs:choice",
                    "check:assumed_default",
                    "check:payer",
                ]
            )
        return replace(action, attrs=attrs, cleared_flags=tuple(sorted(clear)))

    def defaults(self, case):
        # The engine can supply additional implicit actions, including imaging.
        case.actions[:] = [self._attributes(a) for a in case.actions]

    def short_colon(self, rows):
        return self.state.get("incomplete") == "short_of_flexure" and any(
            r.family == "colon" for r in rows
        )

    def candidates(self, case, items):
        for index, code in enumerate(self.state.get("manual", [])):
            source = ActionInstance(
                "manual", origin="manual", review_id=f"manual@{index}"
            )
            row = Action(
                "manual",
                "manual",
                "Entered by hand",
                "",
                "",
                code,
                "",
                "one",
                (),
                "",
                "confirmed",
                "",
                "",
                "",
            )
            line = CodedLine(
                code,
                action_ids=["manual"],
                label=row.label,
                review_key=f"{source.reference}/0",
            )
            items.append(Candidate(row, [source], line))
        keep = []
        for item in items:
            line = item.line
            edit = self.state.get("edits", {}).get(line.review_key, {})
            if edit.get("removed"):
                line.reasons.clear()
                _edited(line)
                case.dropped.append(
                    DroppedLine(line, Reason("removed", flag_message("removed")))
                )
                continue
            source = item.sources[0]
            if source.origin == "manual":
                _edited(line)
            elif source.reference in self.state.get("variants", {}):
                original = self.state.get("original_codes", {}).get(source.reference)
                _edited(line, original != line.code or self.changed_option(line))
            if "units" in edit:
                _edited(line, edit["units"] != line.units)
                line.units = edit["units"]
            keep.append(item)
        return keep

    def inclusion(self, source, target, scope):
        """An explicit relationship is evidence for just these two actions."""
        answers = self.state.get("inclusions", {}).get(source.sources[0].reference, {})
        answer = answers.get(target.sources[0].reference, {})
        if answer.get("scope") == scope:
            return answer["decision"]
        return None

    def exam(self, case, items):
        """Apply the catalog screening policy and design rule 15 before pricing."""
        colon = [i for i in items if i.row.family == "colon" and not i.unlisted]
        payer = self.state.get("screening")
        therapeutic = [
            i
            for i in colon
            if i.row.action_id not in {"colon_diagnostic", "colon_screening_medicare"}
        ]
        if payer in {"medicare", "other"}:
            for item in therapeutic:
                mod = "PT" if payer == "medicare" else "33"
                item.modify(
                    mod,
                    "check:screening_modifier",
                    flag_message("check:screening_modifier"),
                )
            if payer == "medicare" and colon and not therapeutic:
                risk = self.state.get("risk")
                row = next(
                    (
                        r
                        for r in self.catalog.actions.get(
                            "colon_screening_medicare", []
                        )
                        if r.variant_value == risk
                    ),
                    None,
                )
                if row is None:
                    case.reasons.append(
                        Reason(
                            "needs:screening_risk", flag_message("needs:screening_risk")
                        )
                    )
                else:
                    item = colon[0]
                    item.row = row
                    item.line.code = row.code
                    item.line.action_ids = [row.action_id]
                    item.line.label = row.label
        decision = self.state.get("incomplete")
        if decision == "short_of_flexure":
            return
        if decision == "past_flexure":
            for item in colon:
                item.modify(
                    "53",
                    "check:incomplete_modifier",
                    flag_message("check:incomplete_modifier"),
                )
        elif decision:
            primary = next(
                (
                    i
                    for i in items
                    if i.line.review_key == self.state["exam"] and not i.unlisted
                ),
                None,
            )
            if not primary:
                case.reasons.append(
                    Reason(
                        "needs:incomplete_exam", flag_message("needs:incomplete_exam")
                    )
                )
            else:
                discontinued = self.state["incomplete"] == "discontinued"
                if primary in colon and (
                    payer == "medicare"
                    or (not therapeutic and self.state.get("medicare"))
                ):
                    discontinued = True
                primary.modify(
                    "53" if discontinued else "52",
                    "check:incomplete_modifier",
                    flag_message("check:incomplete_modifier"),
                )

    def modifiers(self, item):
        line = item.line
        overrides = (
            self.state.get("edits", {}).get(line.review_key, {}).get("modifiers", {})
        )
        if not overrides or item.unlisted:
            return
        original = list(line.modifiers)
        for modifier, add in overrides.items():
            if add and modifier not in line.modifiers:
                line.modifiers.append(modifier)
            if not add and modifier in line.modifiers:
                line.modifiers.remove(modifier)
        if "51" not in line.modifiers:
            _discard(line.reasons, {"check:modifier_51", "saved_default_51"})
        _edited(line, original != line.modifiers)

    def changed_option(self, line):
        return line.review_key in self.state.get("changed_options", {})

    def comparison(self, line, site):
        choice = self.state.get("comparisons", {}).get(line.review_key, {})
        if choice.get("code") == line.code and choice.get("site", site) == site:
            return choice["comparator"]
        return None

    def finish(self, case):
        """Apply explicit acknowledgements after checking."""
        accepted = self.state.get("accepted", {})
        for line in case.lines:
            if line.action_ids[0] == "manual" and case.valuation is None:
                line.explain("needs:manual_value", flag_message("needs:manual_value"))
        for line in [*case.lines, *(d.line for d in case.dropped)]:
            approval = accepted.get(line.review_key, {})
            if approval.get("signature") == [line.code, line.units, line.modifiers]:
                _discard(line.reasons, approval["flags"])
        _discard(case.reasons, accepted.get("case", {}).get("flags", []))
