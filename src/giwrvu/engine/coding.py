"""Apply catalog inclusion, practitioner edits and valuation to a single case."""

import sqlite3
from collections import Counter, defaultdict
from collections.abc import Sequence
from dataclasses import replace
from datetime import date
from itertools import combinations
from pathlib import Path

from giwrvu import hospital_credit
from giwrvu.agreements import key as agreement_key
from giwrvu.agreements import saved_agreements
from giwrvu.catalog import Catalog
from giwrvu.engine.check import PAIR_MODIFIERS, MissingData, check
from giwrvu.engine.models import (
    Absorbed,
    ActionInstance,
    CodedCase,
    DroppedLine,
    MatchResult,
    Reason,
    Unmapped,
)
from giwrvu.engine.resolve import flag_message, resolve
from giwrvu.engine.value import HOSPITAL_PROMPT, hospital_modifiers, value
from giwrvu.extract.display import groups
from giwrvu.preferences import saved_comparisons, saved_reviews, sp_key
from giwrvu.refdata.fee_schedule import DEFAULT_RELEASE, lookup, release_loaded
from giwrvu.refdata.ncci import LoadedEdits, quarter_for_release
from giwrvu.settings import CodingSettings


def _absorb(case, source, target, scope):
    reason = Reason(
        scope,
        f"{source.row.code} includes {target.row.code} under the {scope.replace('_', ' ')} rule.",
    )
    source.line.explain(reason.key, reason.message)
    case.dropped.append(DroppedLine(target.line, reason, source.row.code))
    for action in target.sources:
        case.absorbed.append(
            Absorbed(action.action_id, action.span, source.row.action_id, reason)
        )
    source.line.spans.extend(target.line.spans)
    for name in target.line.action_ids:
        if name not in source.line.action_ids:
            source.line.action_ids.append(name)


def _included(case, items, target, decisions):
    # Check each occurrence before merging repeated techniques. One of two
    # occurrences can be included while the other is on a separate lesion.
    # When two sources can include the target, prefer the one that also
    # includes the other source in that scope, independent of phrase order.
    sources = [
        s for s in items if any(a == target.row.action_id for a, _ in s.row.absorbs)
    ]
    if len(sources) > 1:
        names = {s.row.action_id for s in sources}

        def includes_sibling(source):
            return any(
                name in names and (target.row.action_id, scope) in source.row.absorbs
                for name, scope in source.row.absorbs
            )

        sources.sort(key=includes_sibling, reverse=True)
    for source in sources:
        if source is target:
            continue
        for name, scope in source.row.absorbs:
            if name != target.row.action_id:
                continue
            if scope != "always":
                attr = scope.removeprefix("same_")
                left = source.sources[0].attrs.get(attr)
                right = target.sources[0].attrs.get(attr)
                if left and right and left != right:
                    continue
                answer = (
                    decisions.inclusion(source, target, scope) if decisions else None
                )
                if answer == "different":
                    source.separate_from.add(target.sources[0].reference)
                    source.line.explain(
                        "different_" + attr,
                        f"Reviewed {source.row.code} and {target.row.code} as separate.",
                    )
                    continue
                if (
                    not answer
                    and (not left or not right)
                    and not (
                        scope == "same_duct" and target.sources[0].origin == "implied"
                    )
                ):
                    source.line.explain(
                        f"check:assumed_{scope}",
                        f"Assumed the same {attr} for {source.row.code} and {target.row.code} because a detail is missing.",
                        other=target.line,
                    )
            _absorb(case, source, target, scope)
            return True
    return False


def _separate(item, other, settings):
    if not PAIR_MODIFIERS.isdisjoint(item.line.modifiers):
        return
    mod = settings.separate_service_modifier
    if mod == "by_situation":
        mod = "59" if item.line.code == other.code else "XS"
    if "separate_service_modifier" in settings.saved_defaults:
        item.modify(mod, "saved_default", "Added by your default", other=other)
    else:
        item.modify(
            mod,
            "check:separate_service",
            flag_message("check:separate_service"),
            other=other,
        )


def _combine(items, settings):
    merged = {}
    seen = Counter()
    first_units = {}
    for item in items:
        row, attrs = item.row, item.sources[0].attrs
        key = (row.code, row.modifier)
        if row.units_rule == "per_duct":
            key += (attrs.get("duct"),)
        if row.units_rule == "per_site" or item.unlisted:
            key += (attrs.get("site"),)
        # Explicit counts expand into separate units. Repeated references to
        # one named duct without a count are a single unit.
        distinct = row.units_rule == "per_stent" or (
            row.units_rule == "per_duct"
            and (not attrs.get("duct") or attrs.get("count", 1) > 1)
        )
        if distinct:
            key += (seen[row.code],)
        if key in merged:
            merged[key].merge(item)
            continue
        merged[key] = item
        if seen[row.code] and row.units_rule in ("per_stent", "per_duct"):
            _separate(item, first_units[row.code], settings)
        first_units.setdefault(row.code, item.line)
        seen[row.code] += 1
    return list(merged.values())


def _family_bases(case, items, catalog):
    bases = defaultdict(set)
    for item in items:
        if item.fee and item.fee.endo_base:
            bases[item.row.family].add(item.fee.endo_base)
        elif (
            item.fee
            and item.fee.release == "SAMPLE"
            and item.row.action_id == "sig_diagnostic"
        ):
            # Flat practice prices have no endoscopic base, including in older demos.
            bases[item.row.family].add(item.row.code)
    for variants in catalog.actions.values():
        for row in variants:
            if "family base" in row.notes.lower() and row.family not in bases:
                bases[row.family] = {
                    r.code
                    for rows in catalog.actions.values()
                    for r in rows
                    if r.family == row.family and "family base" in r.notes.lower()
                }
    keep = []
    for item in items:
        family = item.row.family
        if item.row.code in bases[family]:
            primary = next(
                (
                    other
                    for other in items
                    if other.row.family == family
                    and other.row.code not in bases[family]
                ),
                None,
            )
            if primary:
                _absorb(case, primary, item, "family_base")
                continue
        keep.append(item)
    return keep


def _check_primary_and_exchange(items):
    primaries = {item.row.family for item in items if item.row.units_rule != "addon"}
    for item in items:
        if item.row.units_rule == "addon" and item.row.family not in primaries:
            item.line.explain(
                "needs:primary",
                f"{item.row.code} needs a primary line from the same family.",
            )
    for left, right in combinations(items, 2):
        if {left.row.action_id, right.row.action_id} != {
            "ercp_stent_removal",
            "ercp_stent_place",
        }:
            continue
        if any(
            a.attrs.get("duct") and a.attrs["duct"] == b.attrs.get("duct")
            for a in left.sources
            for b in right.sources
        ):
            for item in (left, right):
                item.line.explain(
                    "check:possible_exchange",
                    f"Check whether {left.row.code} and {right.row.code} represent an exchange in the same duct.",
                    other=right.line if item is left else left.line,
                )


def _different(left, right):
    if any(
        action.reference in source.separate_from
        for source, other in ((left, right), (right, left))
        for action in other.sources
    ):
        return True
    return any(
        a.attrs.get(key) and b.attrs.get(key) and a.attrs[key] != b.attrs[key]
        for a in left.sources
        for b in right.sources
        for key in ("duct", "lesion")
    )


def _edits(case, items, database, day, settings, coverage_edits):
    try:
        findings = check(
            [item.line.as_line() for item in items],
            day,
            database=database,
            aggregate_units=True,
            coverage_edits=coverage_edits,
        )
    except MissingData:
        case.reasons.append(
            Reason(
                "check:ncci_unavailable",
                "Practitioner checks were unavailable for this quarter.",
            )
        )
        return
    pairs = combinations(items, 2)
    for finding in findings:
        if finding.line_number is not None:
            items[finding.line_number - 1].line.explain(
                "needs:unit_limit_exceeded", finding.message
            )
            continue
        left, right = next(pairs)
        if finding.reason == "never_together":
            for item in (left, right):
                item.line.explain(
                    "needs:never_together",
                    finding.message,
                    other=right.line if item is left else left.line,
                )
        elif finding.reason == "allowed_with_modifier":
            first, second = (
                (left, right) if left.row.code == finding.codes[0] else (right, left)
            )
            if _different(first, second) and not second.unlisted:
                _separate(second, first.line, settings)
            else:
                second.line.explain(
                    "check:allowed_with_modifier",
                    f"Review {first.row.code} and {second.row.code}. A modifier requires a justified separate service.",
                    other=first.line,
                )


def _secondary(items):
    procedures = [
        i
        for i in items
        if not i.unlisted
        and i.row.family not in {"imaging", "sedation"}
        and i.row.units_rule != "addon"
        and i.fee
        and i.fee.has_value
        and i.fee.work_rvu is not None
    ]
    if not procedures:
        return
    highest = max(procedures, key=lambda i: i.fee.work_rvu)
    for item in procedures:
        if (
            item is not highest
            and item.fee.mult_proc in {"2", "3"}
            and PAIR_MODIFIERS.isdisjoint(item.line.modifiers)
        ):
            item.modify(
                "51",
                "saved_default_51",
                "Added by your default",
                other=highest.line,
            )


def _unlisted(item, decisions, comparisons, agreements):
    line = item.line
    site = item.sources[0].attrs.get("site", "")
    answer = decisions.comparison(line, site) if decisions else None
    if answer is None:
        if decisions and decisions.changed_option(line):
            return
        answer = comparisons.get((item.row.action_id, site))
    agreement = agreements.get(agreement_key(item.row))
    if agreement is None and answer is None:
        return
    line.reasons[:] = [
        r for r in line.reasons if r.key not in {"needs:unlisted", "needs:manual_value"}
    ]
    if agreement:
        line.agreed_wrvu = agreement.work_rvu
        line.agreed_on = agreement.agreed_on
        line.comparator = answer or line.comparator
        line.explain("agreed_value", f"Agreed value, entered {agreement.agreed_on}")
    else:
        line.comparator = answer
        line.explain(
            "comparison_answered",
            "Comparison selected." if answer else "Left without a value.",
        )


def code_case(
    actions: Sequence[ActionInstance],
    catalog: Catalog,
    settings: CodingSettings | None = None,
    *,
    unmapped: Sequence[Unmapped] = (),
    database: Path | sqlite3.Connection | None = None,
    release: str = DEFAULT_RELEASE,
    service_date: date | None = None,
    mode: str = "full",
    decisions=None,
    reviewed=None,
    comparisons=None,
    agreements=None,
    hospital_rules=None,
    review_state=None,
    coverage_edits: LoadedEdits | None = None,
    match: MatchResult | None = None,
) -> CodedCase:
    """Keep the evidence for every provisional line. No case is saved."""
    if settings is None:
        settings = CodingSettings()
    case = CodedCase(list(actions), list(unmapped))
    if unmapped:
        case.reasons.append(Reason("needs:unmapped", "Review the unmatched text."))
    if reviewed is None:
        reviewed = saved_reviews(database)
    items = resolve(
        case, catalog, settings, decisions=decisions, reviewed=reviewed, match=match
    )
    if decisions:
        items = decisions.candidates(case, items)
    items = _combine(
        [i for i in items if not _included(case, items, i, decisions)], settings
    )
    priced = database is not None and release_loaded(database, release)
    if priced:
        for item in items:
            item.fee = lookup(database, release, item.row.code, item.row.modifier)
    items = _family_bases(case, items, catalog)
    if decisions:
        decisions.exam(case, items)
    _check_primary_and_exchange(items)
    if not items:
        case.reasons.append(
            Reason("needs:no_lines", "There are no coded lines to confirm.")
        )
        return case
    # A synthetic release has no calendar quarter. Tests can supply a date.
    if coverage_edits is not None:
        service_date = coverage_edits.first_day
    elif service_date is None and release != "SAMPLE" and not decisions:
        quarter = quarter_for_release(release)
        service_date = date(int(quarter[:4]), 3 * int(quarter[-1]) - 2, 1)
    if (
        database is not None
        and (isinstance(database, sqlite3.Connection) or database.is_file())
        and service_date is not None
    ):
        _edits(
            case,
            items,
            database,
            service_date,
            settings,
            coverage_edits,
        )
    else:
        case.reasons.append(
            Reason("check:ncci_unavailable", "Practitioner checks are unavailable.")
        )
    if settings.modifier_51 == "on":
        _secondary(items)
    for item in items:
        if decisions:
            decisions.modifiers(item)
        if item.unlisted:
            item.line.explain("needs:unlisted", flag_message("needs:unlisted"))
        case.lines.append(item.line)
    if comparisons is None:
        comparisons = saved_comparisons(database)
    if agreements is None and any(item.unlisted for item in items):
        agreements = saved_agreements(database)
    agreed_values = {}
    for index, item in enumerate(items):
        if item.unlisted:
            _unlisted(item, decisions, comparisons, agreements)
        elif review_state is not None:
            item.line.agreed_wrvu = hospital_credit.unit_value(
                item.line, review_state, hospital_rules or {}, mode
            )
        if item.line.agreed_wrvu is not None:
            agreed_values[index] = item.line.agreed_wrvu
    if priced or agreed_values:
        case.valuation = value(
            [line.as_line() for line in case.lines],
            release,
            mode,
            database=database if priced else None,
            agreed_values=agreed_values,
            both=True,
        )
    for index, line in enumerate(case.lines):
        if mode == "modifier_adjusted" and hospital_modifiers(line.modifiers):
            if line.agreed_wrvu is None:
                line.explain("needs:manual_value", HOSPITAL_PROMPT)
        elif (
            priced
            and case.valuation.lines[index].credited is None
            and not any(r.key == "comparison_answered" for r in line.reasons)
        ):
            line.explain(
                "needs:manual_value", f"{line.code} needs a manual work value."
            )
    if not priced:
        case.reasons.append(
            Reason(
                "check:fees_unavailable",
                "Work values are unavailable for this release.",
            )
        )
    return case


def code_match(
    matched: MatchResult, catalog: Catalog, settings: CodingSettings, **options
) -> CodedCase:
    """Keep text evidence with the coded result, including flags on absorbed actions."""
    if matched.sp_done:
        if options.get("reviewed") is None:
            options["reviewed"] = saved_reviews(options.get("database"))
        for i, action in enumerate(matched.actions):
            if sp_key(action.action_id) in options["reviewed"]:
                matched.actions[i] = replace(
                    action,
                    cleared_flags=(*action.cleared_flags, "check:sp_read_as_done"),
                )
    case = code_case(
        matched.actions,
        catalog,
        settings,
        unmapped=matched.unmapped,
        match=matched,
        **options,
    )
    case.reading = dict(groups(matched, catalog))
    case.extra.extend(matched.extra)
    case.not_coded.extend(matched.not_coded)
    case.history.extend(matched.history)
    case.planned.extend(matched.planned)
    case.size_notes.extend(matched.size_notes)
    case.reasons.extend(matched.reasons)
    reported = set(case.flags)
    # A dropped source keeps its review flags on the dropped line. An explicit
    # removal must not resurrect those flags as new, unresolvable case issues.
    dropped = {drop.line.review_key.split("/")[0] for drop in case.dropped}
    answered = [
        line
        for line in case.lines
        if line.agreed_on or any(r.key == "comparison_answered" for r in line.reasons)
    ]
    for action in matched.actions:
        if options.get("decisions") and action.reference in dropped:
            continue
        for key in action.flags:
            if key in {"needs:unlisted", "needs:manual_value"} and any(
                action.action_id in line.action_ids
                and (
                    action.span in line.spans
                    or action.reference == line.review_key.partition("/")[0]
                )
                for line in answered
            ):
                continue
            if key not in reported:
                case.reasons.append(Reason(key, flag_message(key), action.action_id))
                reported.add(key)
    if decisions := options.get("decisions"):
        decisions.finish(case)
    return case
