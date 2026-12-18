"""Resolve only the contextual distinctions supplied with the action catalog."""

import re

from giwrvu.catalog import SPECIAL, Alias
from giwrvu.engine.models import ActionInstance
from giwrvu.extract.phrases import BASE, SEGMENT_END, Hit

SIZE = r"\d+(?:\.\d+)?\s*(?:mm|cm|fr)\b"
DUCT = r"(?:duct|cbd|pd|biliary)"
FINDING = re.compile(
    rf"\b(?:{DUCT}\s+(?:dilation|dilated)|(?:dilation|dilated)\s+{DUCT})\b",
    re.IGNORECASE,
)
SIZED = re.compile(
    rf"\b(?:dilated\s+(?:to\s+)?{SIZE}|balloon\s+(?:to\s+)?{SIZE}|{SIZE}\s+balloon)\b",
    re.IGNORECASE,
)
DEVICE = re.compile(r"\b(?:lams|axios)\b", re.IGNORECASE)
DEVICE_ACTIONS = (
    (
        re.compile(r"\b(?:\w*cyst|collection|necrosis)\b", re.IGNORECASE),
        "eus_cyst_drainage",
    ),
    (re.compile(r"\b(?:gastric bypass|rygb)\b", re.IGNORECASE), "edge_access"),
    (
        re.compile(r"\b(?:outlet obstruction|goo|stricture|stenosis)\b", re.IGNORECASE),
        "upper_stent",
    ),
)
SAMPLING = re.compile(
    r"\b(?:not (?:a )?good window for (fn[ab])|not organized to (drain))\b",
    re.IGNORECASE,
)


def contextual_hits(text, phrase, hits, catalog, *, diagnosis=None):
    start, end = phrase.start, phrase.end

    def assign(left, right, name, flag=""):
        if name not in catalog.actions:
            return
        hits[:] = [h for h in hits if h.end <= left or h.start >= right]
        hits.append(
            Hit(
                Alias(phrase.context, text[left:right], name, {}, flag, ""),
                left,
                right,
                False,
            )
        )

    for match in re.compile(r"\bclose to\b", re.IGNORECASE).finditer(text, start, end):
        hits[:] = [h for h in hits if not (match.start() <= h.start < match.end())]
        phrase.covered.append(match.span())
    if phrase.context == "ercp":
        for finding in re.compile(r"\bstent in place\b", re.IGNORECASE).finditer(
            text, start, end
        ):
            hits[:] = [
                h
                for h in hits
                if h.alias.action_id != "ercp_stent_place" or h.start != finding.start()
            ]
            phrase.covered.append(finding.span())
        for finding in FINDING.finditer(text, start, end):
            if not re.search(
                rf"\b(?:balloon|dilate)\b|{SIZE}", text[start:end], re.IGNORECASE
            ):
                phrase.covered.append(finding.span())
                hits[:] = [
                    h
                    for h in hits
                    if h.alias.action_id != "ercp_dilation"
                    or h.start >= finding.end()
                    or h.end <= finding.start()
                ]
        for m in re.compile(
            r"\b(?:dilat(?:e|ed|ion)\s+(?:with\s+)?balloon|balloon\s+dilated?)\b",
            re.IGNORECASE,
        ).finditer(text, start, end):
            assign(*m.span(), "ercp_dilation")
        for m in SIZED.finditer(text, start, end):
            assign(*m.span(), "ercp_dilation")
    if phrase.context == "eus":
        for m in SAMPLING.finditer(text, start, end):
            assign(*m.span(m.lastindex), "eus_fna" if m[1] else "eus_cyst_drainage")
    if phrase.context in ("egd", "eus"):
        for m in DEVICE.finditer(text, start, end):
            match = next((h for h in hits if h.start <= m.start() < h.end), None)
            if match and match.alias.pattern.casefold() not in (
                "lams",
                "axios",
                "lams stent",
            ):
                continue
            if any(
                h != match
                and h.alias.action_id not in SPECIAL
                and h.alias.action_id not in BASE.values()
                for h in hits
            ):
                continue
            resolved = {
                k for pattern, k in DEVICE_ACTIONS if pattern.search(diagnosis or text)
            }
            left, right = (match.start, match.end) if match else m.span()
            if len(resolved) == 1:
                assign(left, right, resolved.pop())
            else:
                assign(
                    left,
                    right,
                    "eus_cyst_drainage" if phrase.context == "eus" else "upper_stent",
                    "check:variant",
                )
    return sorted(hits, key=lambda h: h.start)


LIFT = re.compile(r"\b(?:lift|injection)\b", re.IGNORECASE)


def emr_lift(text, phrases):
    """Retain the words as included without emitting another action or question."""
    resections = [
        a
        for p in phrases
        for a in p.actions
        if a.span and not a.not_done and a.action_id.endswith("_emr")
    ]
    for p in phrases:
        for word in LIFT.finditer(text, p.start, p.end):
            if not any(
                b.context == p.context
                and not SEGMENT_END.search(text, *sorted([word.start(), b.span[0]]))
                for b in resections
            ):
                continue
            target = next(
                (
                    a
                    for a in p.actions
                    if a.span and a.span[0] <= word.start() < a.span[1]
                ),
                None,
            )
            if target:
                if target.not_done or not target.action_id.endswith(
                    "_submucosal_injection"
                ):
                    continue
                p.actions.remove(target)
            span = target.span if target else word.span()
            p.covered.append(span)
            p.actions.append(ActionInstance("_included", span=span, context=p.context))


def adjacent_balloon(text, phrases):
    """A connector can separate a balloon from the dilation it qualifies."""
    for p in phrases:
        for a in p.actions.copy():
            if (
                p.context != "ercp"
                or a.not_done
                or a.action_id != "ercp_stone_removal"
                or not a.span
                or text[slice(*a.span)].casefold() != "balloon"
            ):
                continue
            for q in phrases:
                for b in q.actions:
                    if b.action_id != "ercp_dilation" or b.not_done or not b.span:
                        continue
                    left, right = sorted((a.span, b.span))
                    if re.fullmatch(
                        r"\s*with\s*", text[left[1] : right[0]], re.IGNORECASE
                    ):
                        p.actions.remove(a)
                        break
                if a not in p.actions:
                    break
