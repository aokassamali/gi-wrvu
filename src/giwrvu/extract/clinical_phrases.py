"""Resolve only the contextual distinctions supplied with the action catalog."""

import re
from dataclasses import replace

from giwrvu.catalog import SPECIAL, Alias
from giwrvu.engine.models import ActionInstance, HistorySpan, Unmapped
from giwrvu.extract.phrases import BASE, SEGMENT_END, Hit, Phrase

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
WIRE_DILATION = re.compile(
    r"\b(?:wire[ -]+guided\s+)?(?:(?:savary|bougie)\s+)+"
    r"(?:dilation|dilators?(?:\s+over\s+(?:(?:a|the)\s+)?wire)?)\b",
    re.IGNORECASE,
)


def _action_on(noun, verb):
    """Capture the object immediately before or after its verb in one phrase."""
    return re.compile(
        rf"\b(?:({noun})\s+{verb}|{verb}\s+(?:of\s+)?(?:(?:an?|the)\s+)?({noun}))\b",
        re.IGNORECASE,
    )


CONNECTION = r"cystgastro(?:stomy)?|hepaticogastr(?:o(?:stomy)?|ic)|gj"
STENT = (
    r"(?:(?:old|new|biliary|pancreatic|common|bile|duct|pd|cbd|plastic|metal|"
    r"esophageal|duodenal|enteral|gastric|fully|covered|uncovered|colon|"
    r"prophylactic|anastomotic)\s+)*"
    rf"(?:(?:(?:{CONNECTION})\s+)?stents?|"
    r"(?:wallflex|agile|hanaro|[fu]csems|lams|axios)(?:\s+stents?)?)"
)
STENT_REMOVAL = _action_on(STENT, r"remov(?:al|ed)")
STENT_PLACED = _action_on(STENT, r"place(?:ment|d)")
MATERIAL_REMOVAL = _action_on(r"(?:stones?|sludge|debris)", r"remov(?:al|ed)")
STENT_PLACEMENT = {"ercp_stent_place", "upper_stent", "colon_stent", "sig_stent"}


def _stent_removals(text, phrase, hits, catalog, unmapped):
    for m in STENT_REMOVAL.finditer(text, phrase.start, phrase.end):
        # Preserve longer catalog matches, including drainage stents.
        if any(h.start <= m.start() and h.end >= m.end() for h in hits):
            continue
        noun = " ".join((m[1] or m[2]).casefold().split())
        noun = re.sub(r"stents$", "stent", noun)
        noun = noun.removeprefix("old ").removeprefix("new ")
        # Look up the longest removal alias for this object, in this context only.
        patterns = {f"{noun} removal"}
        device = DEVICE.search(noun) or re.search(rf"\b(?:{CONNECTION})\b", noun)
        if device:
            # These have distinct catalog entries. Never fall back to generic removal.
            patterns.add(f"{device[0]} removal")
        elif noun.endswith("stent") or any(
            h.alias.action_id in STENT_PLACEMENT and m.start() <= h.start < m.end()
            for h in hits
        ):
            patterns.add("stent removal")
        alias = max(
            (
                a
                for a in catalog.aliases
                if a.context == phrase.context and a.pattern in patterns
            ),
            key=lambda a: len(a.pattern),
            default=None,
        )
        hits[:] = [h for h in hits if h.end <= m.start() or h.start >= m.end()]
        if alias:
            hits.append(Hit(alias, *m.span(), False))
        elif unmapped is not None:
            # Require a choice even if the exam or a separate step has a code.
            phrase.covered.append(m.span())
            unmapped.append(Unmapped(m[0], m.span()))


def contextual_hits(text, phrase, hits, catalog, *, diagnosis=None, unmapped=None):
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
    if phrase.context in ("egd", "eus"):
        for m in WIRE_DILATION.finditer(text, start, end):
            assign(*m.span(), "upper_dilation_wire")
    if phrase.context == "ercp":
        for m in MATERIAL_REMOVAL.finditer(text, start, end):
            assign(*m.span(), "ercp_stone_removal")
        for m in STENT_PLACED.finditer(text, start, end):
            # One placement can match both the verb and the named stent.
            placements = [
                h
                for h in hits
                if h.alias.action_id in STENT_PLACEMENT
                and m.start() <= h.start
                and h.end <= m.end()
            ]
            if placements:
                hits[:] = [h for h in hits if h.end <= m.start() or h.start >= m.end()]
                hits.append(replace(placements[-1], start=m.start(), end=m.end()))
        for finding in re.compile(
            r"\b(stent) (?:in place|migrated)\b", re.IGNORECASE
        ).finditer(text, start, end):
            hits[:] = [
                h
                for h in hits
                if h.alias.action_id != "ercp_stent_place" or h.end != finding.end(1)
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
    # A removal also supersedes any placement inferred from the device name.
    _stent_removals(text, phrase, hits, catalog, unmapped)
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


OUTCOME = {"bleed", "bleeding", "pancreatitis", "perforation"}
BLEED = re.compile(r"\bbleed(?:ing)?\b", re.IGNORECASE)
TREATMENT = re.compile(
    r"\b(?:clips?|epinephrine|cautery|hemospray|banding|coagulation|controlled|hemostasis)\b",
    re.IGNORECASE,
)


def diagnosis_hits(text, phrase, hits, index, history):
    """Give local diagnostic wording priority over overlapping procedure aliases."""
    tokens = phrase.tokens

    def indication(start, end):
        hits[:] = [h for h in hits if h.end <= start or h.start >= end]
        hits.append(
            Hit(
                Alias(phrase.context, text[start:end], "_indication", {}, "", ""),
                start,
                end,
                False,
            )
        )

    for i, token in enumerate(tokens):
        if not i or token.word not in OUTCOME:
            continue
        # A longer alias can swallow the procedure, e.g. post X bleed.
        prefix = index.hits(Phrase(tokens[:i], phrase.context), phrase.context)
        if not prefix or prefix[-1].end != tokens[i - 1].end:
            continue
        hit = prefix[-1]
        if hit.alias.action_id in SPECIAL or hit.alias.action_id in BASE.values():
            continue
        post = re.search(
            r"\bpost[\s-]*$", text[phrase.start : hit.start], re.IGNORECASE
        )
        if not post and token.word not in {"bleed", "bleeding"}:
            continue
        start = phrase.start + post.start() if post else hit.start
        history.append(
            HistorySpan(text[start : hit.end], (start, hit.end), [hit.alias.action_id])
        )
        # A treatment alias can begin at the outcome word itself.
        overlaps = any(
            h.start == token.start
            and h.end > token.end
            and h.alias.action_id not in SPECIAL
            for h in hits
        )
        indication(start, hit.end if overlaps else token.end)

    for hit in hits.copy():
        name = hit.alias.action_id
        if name in SPECIAL or name in BASE.values():
            continue
        after = text[hit.end : phrase.end]
        if re.match(r"\s+site\b", after, re.IGNORECASE) or (
            text[hit.start : hit.end].casefold() == "peg"
            and re.match(r"\s+fistula\b", after, re.IGNORECASE)
        ):
            indication(hit.start, hit.end)
        elif name in STENT_PLACEMENT:
            left = text[: hit.start]
            paren = left.rfind("(")
            if (
                re.search(
                    r"\bindwelling\s+(?:\w+\s+)*$",
                    text[phrase.start : hit.start],
                    re.IGNORECASE,
                )
                or re.match(r"\s+in place\b", after, re.IGNORECASE)
                or (
                    paren > left.rfind(")")
                    and not SEGMENT_END.search(left)
                    and ")" in text[hit.end :]
                )
            ):
                indication(hit.start, hit.end)

    # Reuse the catalog's hemostasis mapping only when the note names treatment.
    if BLEED.search(text):
        treatment = TREATMENT.search(text, phrase.start, phrase.end)
        if treatment and not any(
            (
                h.alias.action_id not in SPECIAL
                or h.start < treatment.start()
                or h.end > treatment.end()
            )
            and h.start < treatment.end()
            and h.end > treatment.start()
            for h in hits
        ):
            alias = next(
                (
                    a
                    for words, a in index.patterns[phrase.context]
                    if words == ["hemostasis"]
                ),
                None,
            )
            if alias:
                hits = [
                    h
                    for h in hits
                    if h.end <= treatment.start() or h.start >= treatment.end()
                ]
                hits.append(Hit(alias, *treatment.span(), False))
    return sorted(hits, key=lambda h: h.start)
