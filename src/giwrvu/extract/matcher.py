"""Read case text against the supplied catalog, retaining original character spans."""

import re
from dataclasses import replace

from giwrvu.catalog import SPECIAL, Catalog
from giwrvu.engine.models import (
    ActionInstance,
    Attributes,
    HistorySpan,
    MatchResult,
    Reason,
    SizeNote,
    Unmapped,
)
from giwrvu.extract.phrases import (
    BASE,
    DATE_MASK,
    MARKER,
    STOP,
    AliasIndex,
    Hit,
    Phrase,
    split_phrases,
)

NUMBERS = [
    "one",
    "two",
    "three",
    "four",
    "five",
    "six",
    "seven",
    "eight",
    "nine",
    "ten",
]
COUNT = re.compile(
    r"\b(?:x\s*)?(\d+|" + "|".join(NUMBERS) + r")\b(?!\s*(?:mins?|minutes?)\b)",
    re.IGNORECASE,
)
NUMBER = r"\d+(?:\.\d+)?"
SIZE_UNITS = ("mm", "cm", "fr")
DIMENSION = rf"{NUMBER}(?:\s*[-–]\s*{NUMBER})*\s*(?:{'|'.join(SIZE_UNITS)})"
SIZE = re.compile(rf"\bx?{DIMENSION}(?:\s*[x×]\s*{DIMENSION})*\b", re.IGNORECASE)
DUCT = re.compile(r"\b(biliary|bile duct|cbd|hepatic|pd|pancreatic)\b", re.IGNORECASE)
MINUTES = re.compile(r"\b(\d+)\s*(?:mins?|minutes?)\b", re.IGNORECASE)
EXTENT = re.compile(r"\b(limited|complete)\b", re.IGNORECASE)
ESOPHAGUS_ONLY = re.compile(r"\b(?:esophagoscopy|esophagus\s+only)\b", re.IGNORECASE)
BOTH_SIDES = re.compile(
    r"\b(?:right and left|left and right) hepatic ducts\b", re.IGNORECASE
)
MATERIAL = re.compile(r"\b(?:stones?|sludge|debris)\b", re.IGNORECASE)
NEGATIVE_MATERIAL = re.compile(r"\bno\s+(?:stones?|sludge|debris)\b", re.IGNORECASE)
NOTHING_REMOVED = re.compile(
    r"\bnothing (?:was removed|removed|came out)\b", re.IGNORECASE
)
PROCEDURE_BLEEDING = re.compile(
    r"\bbleeding caused by (?:the )?procedure(?: itself)?\b", re.IGNORECASE
)
SITE = re.compile(
    r"\b(?:(?:transverse|descending|ascending|sigmoid) colon|sigmoid|rectal|rectum|cecal|cecum|colon|gastric|stomach|duodenum|esophagus|small intestine|liver|pancreas)\b",
    re.IGNORECASE,
)
LESION = re.compile(r"\s+(?:polyp|lesion|ulcer|mass)\b", re.IGNORECASE)
SITES = {
    "rectal": "rectum",
    "cecal": "cecum",
    "gastric": "stomach",
    "small intestine": "small_intestine",
}


def _attributes(
    text: str, phrase: Phrase, hit: Hit, start: int, end: int
) -> Attributes:
    attrs: Attributes = {}
    if m := DUCT.search(text, start, end):
        attrs["duct"] = (
            "pancreatic" if m[0].lower() in {"pd", "pancreatic"} else "biliary"
        )
        phrase.covered.append(m.span())
    if m := SITE.search(text, start, end):
        site = m[0].lower()
        attrs["site"] = SITES.get(site, site)
        lesion = LESION.match(text, m.end(), end)
        stop = lesion.end() if lesion else m.end()
        attrs["lesion"] = text[m.start() : stop].lower()
        phrase.covered.append((m.start(), stop))
    if m := MINUTES.search(text, start, end):
        attrs["minutes"] = int(m[1])
        phrase.covered.append(m.span())
    if m := EXTENT.search(text, start, end):
        attrs["extent"] = m[0].lower()
        phrase.covered.append(m.span())
    if m := re.compile(r"\besophagoscopy\b", re.IGNORECASE).search(text, start, end):
        attrs["scope"] = "esophagoscopy"
        phrase.covered.append(m.span())
    if hit.alias.action_id.endswith("_bleeding_control") and (
        m := PROCEDURE_BLEEDING.search(text, start, end)
    ):
        attrs["procedure_caused"] = True
        phrase.covered.append(m.span())
    attrs.update(hit.alias.sets)
    return attrs


def _nearest(actions, start, end):
    def distance(action):
        left, right = action.span
        # In "ERCP 2 stents" both spans are equally near. Prefer the item.
        return max(0, start - right, left - end), action.action_id in BASE.values()

    return min(actions, key=distance, default=None)


def _sizes(text: str, phrase: Phrase, result: MatchResult):
    actions = [a for a in phrase.actions if a.span and a.action_id not in SPECIAL]
    # Search only the gaps between hits. A size in an alias belongs to the alias.
    left = phrase.start
    for start, end in [*sorted(phrase.covered), (phrase.end, phrase.end)]:
        for match in SIZE.finditer(text, left, start):
            phrase.covered.append(match.span())
            target = _nearest(actions, *match.span()) or result
            target.size_notes.append(SizeNote(match[0], match.span()))
        left = max(left, end)


def _counts(text, phrases):
    # A standalone count can be in an adjacent phrase. Do not count numbers
    # already used by an alias, a time or a measurement.
    actions = [
        a for p in phrases for a in p.actions if a.action_id not in SPECIAL and a.span
    ]
    for phrase in phrases:
        for match in COUNT.finditer(text, phrase.start, phrase.end):
            if any(start <= match.start(1) < end for start, end in phrase.covered):
                continue
            phrase.covered.append(match.span())
            if target := _nearest(actions, *match.span()):
                word = match[1].lower()
                target.attrs["count"] = (
                    NUMBERS.index(word) + 1 if word in NUMBERS else int(word)
                )
    # Keep the existing two-sided count across the new "and" boundary.
    for match in BOTH_SIDES.finditer(text):
        if target := _nearest(actions, *match.span()):
            target.attrs.setdefault("count", 2)
            target.attrs.setdefault("duct", "biliary")
            for phrase in phrases:
                if phrase.start < match.end() and phrase.end > match.start():
                    phrase.covered.append(match.span())


def _sweep(text, action, phrase, following):
    """Resolve the catalog's material check using just this phrase and the next."""
    for part in (phrase, following):
        if part is None or part.context != phrase.context:
            continue
        if match := NOTHING_REMOVED.search(text, part.start, part.end):
            part.covered.append(match.span())
            action.attrs["debris_found"] = False
            return action
        if action.action_id != "ercp_stone_removal":
            continue
        if MARKER.search(text, part.start, part.end):
            return action
        if match := MATERIAL.search(text, part.start, part.end):
            part.covered.append(match.span())
            action.attrs["debris_found"] = True
            return replace(
                action,
                alias_flag=""
                if action.alias_flag == "check:debris_found"
                else action.alias_flag,
                cleared_flags=("check:debris_found",),
            )
    return action


def _qualify(text, phrases):
    previous = None
    for i, phrase in enumerate(phrases):
        following = phrases[i + 1] if i + 1 < len(phrases) else None
        targets = []
        implied = None
        for index, action in enumerate(phrase.actions):
            if action.action_id in SPECIAL:
                continue
            if action.origin == "implied":
                implied = (phrase, index)
                continue
            if (
                action.action_id == "ercp_stone_removal"
                or action.alias_flag == "check:debris_found"
            ):
                phrase.actions[index] = _sweep(text, action, phrase, following)
            targets.append((phrase, index))
        if not targets and implied:
            targets.append(implied)
        if targets:
            previous = targets[-1]
        elif previous:
            targets = [previous]
        markers = tuple(
            Unmapped(m[0], m.span())
            for m in MARKER.finditer(text, phrase.start, phrase.end)
        )
        if markers and targets:
            phrase.covered.extend(m.span for m in markers)
            negative = NEGATIVE_MATERIAL.search(text, phrase.start, phrase.end)
            for part, index in targets:
                action = part.actions[index]
                flags = (*action.extra_flags, "check:negated_or_attempted")
                if negative and action.action_id == "ercp_stone_removal":
                    # Negative evidence follows the previous action, even across
                    # context-only phrases. Preserve the proposal for review.
                    phrase.covered.append(negative.span())
                    action.attrs.pop("debris_found", None)
                    flags += ("needs:nothing_removed",)
                part.actions[index] = replace(
                    action,
                    extra_flags=flags,
                    markers=action.markers + markers,
                )


def _leftovers(text: str, phrase: Phrase, result: MatchResult, coded: bool):
    used = [
        *phrase.covered,
        *(m.span() for m in STOP.finditer(text, phrase.start, phrase.end)),
    ]
    gaps = []
    first = last = None
    for token in phrase.tokens:
        if any(left <= token.start < right for left, right in used):
            if first is not None:
                gaps.append(Unmapped(text[first:last], (first, last)))
                first = None
        else:
            first = token.start if first is None else first
            last = token.end
    if first is not None:
        gaps.append(Unmapped(text[first:last], (first, last)))
    if not gaps:
        return
    if coded and not any(a.action_id not in SPECIAL and a.span for a in phrase.actions):
        result.not_coded.append(
            Unmapped(text[phrase.start : phrase.end], (phrase.start, phrase.end))
        )
    else:
        result.unmapped.extend(gaps)


class Matcher:
    def __init__(self, catalog: Catalog):
        self.index = AliasIndex(catalog)
        self.catalog = catalog
        self.coded_ids = {
            key
            for key, rows in catalog.actions.items()
            if any(row.code and row.units_rule != "none" for row in rows)
        }

    def _infer(self, phrases):
        scores = {
            context: sum(
                h.end - h.start for p in phrases for h in self.index.hits(p, context)
            )
            for context in BASE
        }
        best = max(scores.values())
        winners = [name for name, score in scores.items() if score == best]
        return winners[0] if best and len(winners) == 1 else None

    def _history(self, original, masked, spans, phrases, start):
        """Use local alias matches for review only. Never run coding or counts here."""
        for left, right in spans:
            context = next(
                (p.context for p in reversed(phrases) if p.end <= left and p.context),
                start,
            )
            earlier = split_phrases(masked[left:right], context, self.index.vocabulary)
            if not context:
                context = earlier[0].context or self._infer(earlier)
            ids = dict.fromkeys(
                hit.alias.action_id
                for phrase in earlier
                for hit in self.index.hits(phrase, phrase.context or context)
                if hit.alias.action_id not in SPECIAL
            )
            yield HistorySpan(original[left:right], (left, right), list(ids))

    def _read(self, text, phrase, extent, result):
        # A bare unit can be an ignore alias. Leave it with its number so the
        # whole measurement survives until _sizes. Longer aliases still win.
        hits = [
            hit
            for hit in self.index.hits(phrase, phrase.context)
            if not (
                hit.alias.action_id == "_ignore"
                and hit.alias.pattern.casefold() in SIZE_UNITS
                and text[phrase.start : hit.start].rstrip()[-1:].isdigit()
            )
        ]
        phrase.covered.extend((h.start, h.end) for h in hits)
        for i, hit in enumerate(hits):
            left = hits[i - 1].end if i else phrase.start
            right = phrase.end
            if i + 1 < len(hits) and hits[i + 1].alias.action_id not in SPECIAL:
                right = hits[i + 1].start
            alias = hit.alias
            if alias.action_id == "_incomplete":
                result.reasons.append(
                    Reason(alias.flag, "Review the incomplete exam before confirming.")
                )
                continue
            attrs = _attributes(text, phrase, hit, left, right)
            rows = self.catalog.actions.get(alias.action_id)
            if rows and rows[0].variant_attr == "extent" and extent:
                attrs.setdefault("extent", extent)
            phrase.actions.append(
                ActionInstance(
                    alias.action_id,
                    attrs,
                    (hit.start, hit.end),
                    alias_flag=alias.flag,
                    fuzzy=hit.fuzzy,
                    context=phrase.context,
                )
            )

    def _imply_base(self, phrases, context, extent):
        base = BASE[context]
        if base not in self.catalog.actions:
            return
        for phrase in phrases:
            for action in phrase.actions:
                if action.action_id == base or any(
                    (base, "always") in row.absorbs
                    for row in self.catalog.actions.get(action.action_id, ())
                ):
                    return
        attrs = {"extent": extent} if extent and context == "eus" else {}
        phrases[0].actions.append(
            ActionInstance(
                base,
                attrs,
                origin="implied",
                context=context,
                alias_flag="check:implied_procedure",
            )
        )

    def _upper_options(self, text, group):
        # A separate phrase can supply the extent of the same upper exam.
        evidence = [
            (p, m) for p in group for m in ESOPHAGUS_ONLY.finditer(text, p.start, p.end)
        ]
        for phrase in group:
            for i, action in enumerate(phrase.actions):
                options = {
                    r.variant_value
                    for r in self.catalog.actions.get(action.action_id, ())
                    if r.family == "egd" and r.variant_attr == "scope"
                }
                if evidence and "esophagoscopy" in options:
                    for source, match in evidence:
                        source.covered.append(match.span())
                    phrase.actions[i] = replace(
                        action, attrs={**action.attrs, "scope": "esophagoscopy"}
                    )
                elif (
                    not evidence
                    and "egd" in options
                    and "scope" not in action.attrs
                    and "check:variant" in action.flags
                ):
                    phrase.actions[i] = replace(
                        action, cleared_flags=(*action.cleared_flags, "check:variant")
                    )

    def match(self, text: str, context: str | None = None) -> MatchResult:
        original = text
        masked = DATE_MASK.sub(lambda m: " " * len(m[0]), text)
        text, spans = self.index.separate_history(masked)
        phrases = split_phrases(text, context, self.index.vocabulary)
        # When history is all we have, rule 1 can still identify the base exam.
        evidence = phrases
        if not context and not phrases and spans:
            evidence = split_phrases(masked, None, self.index.vocabulary)
        start = (
            context
            or (evidence[0].context if evidence else None)
            or self._infer(evidence)
        )
        result = MatchResult(start, [], [])
        result.history.extend(self._history(original, masked, spans, phrases, start))
        if any(past.action_ids for past in result.history):
            result.reasons.append(
                Reason(
                    "check:history_mention",
                    "Review earlier procedures and add back any performed today.",
                )
            )
        if not start:
            result.reasons.append(
                Reason("needs:procedure_type", "Choose a procedure type before coding.")
            )
        elif not phrases:
            result.actions.append(
                ActionInstance(
                    BASE[start],
                    origin="implied",
                    context=start,
                    alias_flag="check:implied_procedure",
                )
            )
        else:
            groups = {}
            for phrase in phrases:
                phrase.context = phrase.context or start
                groups.setdefault(phrase.context, []).append(phrase)
            for name, group in groups.items():
                extents = {
                    m[0].lower()
                    for p in group
                    for m in EXTENT.finditer(text, p.start, p.end)
                }
                extent = next(iter(extents)) if len(extents) == 1 else None
                for phrase in group:
                    self._read(text, phrase, extent, result)
                self._imply_base(group, name, extent)
                if name == "egd":
                    self._upper_options(text, group)
            _qualify(text, phrases)
            result.actions.extend(a for p in phrases for a in p.actions)
        for phrase in phrases:
            _sizes(text, phrase, result)
        _counts(text, phrases)
        coded = any(a.action_id in self.coded_ids for a in result.actions)
        for phrase in phrases:
            _leftovers(text, phrase, result, coded)
        if result.not_coded:
            result.reasons.append(
                Reason(
                    "check:not_coded",
                    "Review the context phrases that produced no code.",
                )
            )
        return result
