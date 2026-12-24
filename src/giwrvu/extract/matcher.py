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
from giwrvu.extract import scopes
from giwrvu.extract.clinical_phrases import (
    adjacent_balloon,
    contextual_hits,
    diagnosis_hits,
    emr_lift,
)
from giwrvu.extract.phrases import (
    BASE,
    DATE_MASK,
    MARKER,
    SEGMENT_END,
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
PANCREATIC_DUCT = re.compile(
    r"\b(?:erp|pd|pancreatic[ -]+(?:duct|sphincterotomy|stent|leak)s?)\b", re.IGNORECASE
)
BILIARY = re.compile(r"\b(?:biliary|bile|cbd|hepatic|bileducts?)\b", re.IGNORECASE)
MINUTES = re.compile(r"\b(\d+)\s*(?:mins?|minutes?)\b", re.IGNORECASE)
EXTENT = re.compile(r"\b(limited|complete)\b", re.IGNORECASE)
ESOPHAGUS_ONLY = re.compile(r"\b(?:esophagoscopy|esophagus\s+only)\b", re.IGNORECASE)
BOTH_SIDES = re.compile(
    r"\b(?:right and left|left and right) hepatic ducts\b", re.IGNORECASE
)
BALLOON_METHOD = re.compile(
    r"\b(?:balloon|tts|cre|through[ -]+the[ -]+scope|pneumatic(?:[ \t]+balloon)?)\b",
    re.IGNORECASE,
)
METHOD_JOIN = re.compile(
    r"(?:[ \t]*,[ \t]*|[ \t]+(?:with|w/)[ \t]+)(?:a[ \t]+)?", re.IGNORECASE
)
DILATION_BREAK = re.compile(r"\s+(?:then|before|after|followed by)\s+", re.IGNORECASE)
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
    text: str, phrase: Phrase, hit: Hit, start: int, end: int, *, site_choice=False
) -> Attributes:
    attrs: Attributes = {}
    if m := DUCT.search(text, start, end):
        attrs["duct"] = (
            "pancreatic" if m[0].lower() in {"pd", "pancreatic"} else "biliary"
        )
        # Keep anatomy available to longer context phrases until leftovers.
        phrase.anatomy.append(m.span())
    # A catalog site choice must consider all the context words together.
    # Keep explicit alias attributes and the existing lesion evidence elsewhere.
    if not site_choice and (m := SITE.search(text, start, end)):
        site = m[0].lower()
        attrs["site"] = SITES.get(site, site)
        lesion = LESION.match(text, m.end(), end)
        stop = lesion.end() if lesion else m.end()
        attrs["lesion"] = text[m.start() : stop].lower()
        phrase.anatomy.append((m.start(), stop))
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
        if hit := NEGATIVE_MATERIAL.search(text, part.start, part.end):
            if not SEGMENT_END.search(text, action.span[1], hit.start()):
                part.covered.append(hit.span())
                return replace(
                    action,
                    alias_flag="needs:nothing_removed",
                    cleared_flags=("check:debris_found",),
                    markers=(Unmapped(hit[0], hit.span()),),
                )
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
    clean = scopes.unquoted(text)
    for i, phrase in enumerate(phrases):
        following = phrases[i + 1] if i + 1 < len(phrases) else None
        scopes.negate(clean, phrase)
        if marker := scopes.ACCESS_FAILURE.search(clean, phrase.start, phrase.end):
            phrase.access_failure = marker.span()
            phrase.covered.append(marker.span())
        for j, action in enumerate(phrase.actions):
            if action.not_done:
                continue
            if (
                action.action_id == "ercp_stone_removal"
                or action.alias_flag == "check:debris_found"
            ):
                phrase.actions[j] = _sweep(clean, action, phrase, following)
    emr_lift(text, phrases)
    adjacent_balloon(text, phrases)


def _dilation_span(text, phrase, action):
    """Keep the local site even when two steps share one phrase."""
    left, right = phrase.start, phrase.end
    for boundary in DILATION_BREAK.finditer(text, left, right):
        if boundary.end() <= action.span[0]:
            left = boundary.end()
        elif boundary.start() >= action.span[1]:
            right = boundary.start()
            break
    return left, right


def _balloon_method(text, phrases, span):
    # Longer catalog aliases already supply a separate action. Only use a
    # technique word that has not been consumed by another match.
    method = BALLOON_METHOD.search(text, *span)
    if not method and (join := METHOD_JOIN.match(text, span[1])):
        method = BALLOON_METHOD.match(text, join.end())
    if method:
        for part in phrases:
            if part.start <= method.start() < part.end:
                if any(start <= method.start() < end for start, end in part.covered):
                    return
                part.covered.append(method.span())
                return method[0].casefold()


def _leftovers(text: str, phrase: Phrase, result: MatchResult, coded: bool):
    used = [
        *phrase.covered,
        *phrase.anatomy,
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
    if not coded:
        result.unmapped.extend(gaps)
    elif any(a.action_id not in SPECIAL and a.span for a in phrase.actions):
        result.extra.extend(gaps)
    else:
        result.not_coded.append(
            Unmapped(text[phrase.start : phrase.end], (phrase.start, phrase.end))
        )


class Matcher:
    def __init__(self, catalog: Catalog):
        self.index = AliasIndex(catalog)
        self.catalog = catalog
        self.context_sites = {
            " ".join(word.pattern.casefold().split()): word.site
            for word in catalog.context_words
        }
        patterns = [
            r"[ \t]+".join(map(re.escape, text.split()))
            for text in sorted(self.context_sites, key=len, reverse=True)
        ]
        self.context_pattern = (
            re.compile(r"(?<!\w)(?:" + "|".join(patterns) + r")(?!\w)", re.IGNORECASE)
            if patterns
            else None
        )
        self.coded_ids = {
            key
            for key, rows in catalog.actions.items()
            if any(row.code and row.units_rule != "none" for row in rows)
        }

    def _sites(self, text):
        if not self.context_pattern:
            return set()
        return {
            site
            for hit in self.context_pattern.finditer(text)
            if (site := self.context_sites.get(" ".join(hit[0].casefold().split())))
        }

    def _upper_dilations(self, text, phrases):
        """Resolve only the catalog's unspecified technique, after timing and negation."""
        wires = [
            (p, a)
            for p in phrases
            for a in p.actions
            if a.action_id == "upper_dilation_wire" and not a.not_done
        ]
        if not wires:
            return
        wire_sites = {
            a.span: self._sites(text[slice(*_dilation_span(text, p, a))])
            for p, a in wires
        }
        evidence = {}
        for p in phrases:
            for action in p.actions.copy():
                if (
                    action.action_id != "upper_dilation_balloon"
                    or action.alias_flag != "check:variant"
                    or action.not_done
                ):
                    continue
                span = _dilation_span(text, p, action)
                if method := _balloon_method(text, phrases, span):
                    name = (
                        "upper_dilation_balloon_large"
                        if method.startswith("pneumatic")
                        else action.action_id
                    )
                    p.actions[p.actions.index(action)] = replace(
                        action, action_id=name, alias_flag=""
                    )
                    continue
                sites = self._sites(text[slice(*span)])
                matches = [
                    key
                    for key, other in wire_sites.items()
                    if not sites or not other or sites & other
                ]
                if not matches:
                    # Include the site in the question so it points to the right dilation.
                    p.actions[p.actions.index(action)] = replace(
                        action, alias_flag="needs:dilation_technique", span=span
                    )
                    continue
                p.actions.remove(action)
                nearest = min(matches, key=lambda key: abs(key[0] - action.span[0]))
                evidence.setdefault(nearest, []).append(
                    Unmapped(text[slice(*action.span)], action.span)
                )
        for p, wire in wires:
            if markers := evidence.get(wire.span):
                p.actions[p.actions.index(wire)] = replace(
                    wire, markers=(*wire.markers, *markers)
                )

    def _context(self, text, phrases):
        if not self.context_pattern:
            return
        # Hide consumed characters without joining the words on either side.
        # A context phrase may contain a connector such as "and".
        remaining = list(text)
        for phrase in phrases:
            for start, end in phrase.covered:
                remaining[start:end] = "#" * (end - start)
        for hit in self.context_pattern.finditer("".join(remaining)):
            for phrase in phrases:
                if phrase.start < hit.end() and phrase.end > hit.start():
                    phrase.covered.append(hit.span())
        # The history mask is already in text. A site can be inside an
        # indication or another matched phrase, even though it left no gap.
        sites = self._sites(text)
        return sites.pop() if len(sites) == 1 else None

    def _infer(self, phrases):
        scores = {
            context: sum(
                h.end - h.start
                for p in phrases
                for h in self.index.hits(p, context, infer=True)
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
            if not context and earlier:
                context = earlier[0].context or self._infer(earlier)
            ids = dict.fromkeys(
                hit.alias.action_id
                for phrase in earlier
                for hit in contextual_hits(
                    masked[left:right],
                    phrase,
                    self.index.hits(phrase, phrase.context or context),
                    self.catalog,
                )
                if hit.alias.action_id not in SPECIAL
            )
            yield HistorySpan(original[left:right], (left, right), list(ids))

    def _read(self, text, phrase, extent, result, diagnosis):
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
        hits = contextual_hits(
            text,
            phrase,
            hits,
            self.catalog,
            diagnosis=diagnosis,
            unmapped=result.unmapped,
        )
        hits = diagnosis_hits(text, phrase, hits, self.index, result.history)
        phrase.covered.extend((h.start, h.end) for h in hits)
        for i, hit in enumerate(hits):
            left = hits[i - 1].end if i else phrase.start
            right = phrase.end
            if i + 1 < len(hits) and hits[i + 1].alias.action_id not in SPECIAL:
                right = hits[i + 1].start
            alias = hit.alias
            if alias.action_id == "_incomplete":
                # Bare "aborted" can refer to the next step. Resolve its
                # target first. Whole exams still go through the extent picker.
                if (
                    alias.pattern.casefold() == "aborted"
                    or not scopes.unquoted(text)[hit.start : hit.end].strip()
                ):
                    continue
                if phrase.context == "ercp" and re.search(
                    r"can{1,2}ulat", alias.pattern, re.IGNORECASE
                ):
                    phrase.failed_exam = (hit.start, hit.end)
                result.reasons.append(
                    Reason(alias.flag, "Review the incomplete exam before confirming.")
                )
                continue
            rows = self.catalog.actions.get(alias.action_id)
            attrs = _attributes(
                text,
                phrase,
                hit,
                left,
                right,
                site_choice=bool(
                    self.context_pattern and rows and rows[0].variant_attr == "site"
                ),
            )
            if rows and rows[0].variant_attr == "extent" and extent:
                attrs.setdefault("extent", extent)
            phrase.actions.append(
                ActionInstance(
                    alias.action_id,
                    attrs,
                    (hit.start, hit.end),
                    alias_flag=""
                    if alias.flag == "check:negated_or_attempted"
                    and alias.action_id in SPECIAL
                    else alias.flag,
                    alias_note=alias.notes
                    if alias.action_id == "_included" and alias.flag
                    else "",
                    fuzzy=hit.fuzzy,
                    context="egd" if alias.context == "egd" else phrase.context,
                )
            )

    def _imply_base(self, phrases, context, extent, inferred):
        if not extent:
            extent = next(
                (
                    token.word
                    for p in phrases
                    for token in p.tokens
                    if token.word in ("limited", "complete")
                ),
                None,
            )
        base = BASE[context]
        if base not in self.catalog.actions:
            return
        # Retain a subject for the attempt question even if today's other
        # action includes this exam. Display and inclusion still apply.
        access_failure = any(p.access_failure for p in phrases)
        for phrase in phrases:
            for action in phrase.actions:
                if action.not_done:
                    continue
                if action.action_id == base:
                    return
                if not access_failure and any(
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
                alias_flag="check:implied_procedure" if inferred else "",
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

    def match(
        self, text: str, context: str | None = None, *, case_year: int | None = None
    ) -> MatchResult:
        original = text
        masked = DATE_MASK.sub(lambda m: " " * len(m[0]), text)
        text, history, planned, sp_done = scopes.timing(
            self, original, masked, context, case_year
        )
        phrases = split_phrases(text, context, self.index.vocabulary)
        evidence = phrases
        if not context and not phrases and (history or planned):
            evidence = split_phrases(masked, None, self.index.vocabulary)
        given = context or (evidence[0].context if evidence else None)
        start = given or self._infer(evidence)
        inferred = not given
        result = MatchResult(
            start, [], [], history=history, planned=planned, sp_done=sp_done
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
                    alias_flag="check:implied_procedure" if inferred else "",
                )
            )
        else:
            # An explicit upper action next to EGD belongs to that exam.
            # Otherwise EGD remains an ignored exam word within EUS.
            if start == "eus":
                for phrase in phrases:
                    if phrase.context != "eus" or not re.search(
                        r"\begd\s+(?:with\s+)?$", text[: phrase.start], re.IGNORECASE
                    ):
                        continue
                    if any(
                        h.alias.action_id.startswith("upper_")
                        and h.alias.action_id != "upper_diagnostic"
                        for h in self.index.hits(phrase, "egd")
                    ):
                        phrase.context = "egd"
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
                    self._read(text, phrase, extent, result, masked)
                if name == "egd":
                    self._upper_options(text, group)
            if start == "egd" and len({"eus", "ercp"} & groups.keys()) == 1:
                result = replace(
                    result, context=next(iter({"eus", "ercp"} & groups.keys()))
                )
            _qualify(text, phrases)
            self._upper_dilations(text, phrases)
            for name, group in groups.items():
                if name == "egd" and ({"eus", "ercp"} & groups.keys()):
                    for phrase in group:
                        phrase.actions[:] = [
                            a
                            for a in phrase.actions
                            if a.action_id != "upper_diagnostic"
                        ]
                    continue
                self._imply_base(
                    group,
                    name,
                    next(
                        (
                            a.attrs.get("extent")
                            for p in group
                            for a in p.actions
                            if a.attrs.get("extent")
                        ),
                        None,
                    ),
                    inferred,
                )
            result = replace(
                result, interrupted=scopes.whole_exam(scopes.unquoted(text), phrases)
            )
            if result.interrupted and "needs:incomplete_exam" not in result.flags:
                result.reasons.append(
                    Reason(
                        "needs:incomplete_exam",
                        "Review the incomplete exam before confirming.",
                    )
                )
            if "needs:incomplete_exam" in result.flags:
                result = replace(result, interrupted=True)
            result.actions.extend(a for p in phrases for a in p.actions)
        scopes.qualify_time(result)
        result = replace(
            result,
            prior_ercp=bool(re.search(r"\bstent in place\b", text, re.IGNORECASE))
            or any(
                re.search(r"\b(?:ercp|sphincterotomy|stents?)\b", h.text, re.IGNORECASE)
                for h in history
            ),
            has_sweep=bool(re.search(r"\b(?:sweep|stones?)\b", text, re.IGNORECASE)),
            pancreatic_only=bool(PANCREATIC_DUCT.search(text))
            and not BILIARY.search(text)
            and "biliary" not in self._sites(text),
        )
        if scopes.diagnosis_only(result, text) and not any(
            r.key.startswith("needs:") for r in result.reasons
        ):
            result.reasons.append(
                Reason(
                    "check:diagnosis_only",
                    "This note gives only a diagnosis. Was it an exam only, or was something done?",
                )
            )
        for phrase in phrases:
            _sizes(text, phrase, result)
        _counts(text, phrases)
        result = replace(result, context_site=self._context(text, phrases))
        result.infer_sites(self.catalog)
        coded = any(
            a.origin != "implied" and a.action_id in self.coded_ids
            for a in result.actions
        )
        for phrase in phrases:
            _leftovers(text, phrase, result, coded)
        if result.extra:
            result.reasons.append(
                Reason(
                    "check:extra_words", "Some words beside this procedure had no match"
                )
            )
        if result.not_coded:
            result.reasons.append(
                Reason(
                    "check:not_coded",
                    "Review the context phrases that produced no code.",
                )
            )
        return result
