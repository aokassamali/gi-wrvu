"""Local alias matching. No case text is retained between calls."""

import re
from collections import defaultdict
from dataclasses import dataclass

from giwrvu.catalog import CONTEXTS, Alias, Catalog
from giwrvu.engine.models import ActionInstance, Attributes, MatchResult, Span, Unmapped

FAMILIES = {
    **{key: key for key in CONTEXTS},
    "colonoscopy": "colon",
    "sigmoidoscopy": "sig",
    "flex sig": "sig",
    "upper endoscopy": "egd",
    "esophagoscopy": "egd",
    "endoscopic ultrasound": "eus",
}
KEYWORD = re.compile(r"\b(?:" + "|".join(FAMILIES) + r")\b", re.IGNORECASE)
PHRASE = re.compile(r"[^,;.+/\n]+")
WORD = re.compile(r"\w+")
COUNTS = {
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
}
COUNT = re.compile(
    r"\b(?:x\s*(\d+)|(\d+)(?=\s+(?!(?:mm|min|minutes|mins)\b)\w+)|("
    + "|".join(COUNTS)
    + r"))\b",
    re.IGNORECASE,
)
DUCT = re.compile(r"\b(biliary|bile duct|cbd|hepatic|pd|pancreatic)\b", re.IGNORECASE)
MINUTES = re.compile(r"\b(\d+)\s*(?:mins?|minutes?)\b", re.IGNORECASE)
EXTENT = re.compile(r"\b(limited|complete)\b", re.IGNORECASE)
NOTHING_REMOVED = re.compile(
    r"\b(?:nothing (?:was )?removed|nothing came out|no (?:stones?|sludge|debris) (?:removed|found))\b",
    re.IGNORECASE,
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


def _close(word: str, pattern: str) -> bool:
    """Bounded Levenshtein distance for a single catalog word."""
    if word == pattern:
        return True
    limit = 2 if len(pattern) >= 7 else 1 if len(pattern) >= 5 else 0
    if not limit or abs(len(word) - len(pattern)) > limit or not word.isalpha():
        return False
    previous = list(range(len(pattern) + 1))
    for i, char in enumerate(word, 1):
        row = [i]
        for j, other in enumerate(pattern, 1):
            row.append(
                min(row[-1] + 1, previous[j] + 1, previous[j - 1] + (char != other))
            )
        if min(row) > limit:
            return False
        previous = row
    return previous[-1] <= limit


@dataclass(frozen=True)
class _Hit:
    alias: Alias
    start: int
    end: int
    fuzzy: bool


def _attributes(
    text: str, start: int, end: int, hit: _Hit, covered: list[Span]
) -> Attributes:
    """Read qualifiers in the local phrase and keep their offsets out of the gaps."""
    attrs: Attributes = {}
    if m := DUCT.search(text, start, end):
        attrs["duct"] = (
            "pancreatic" if m[0].lower() in {"pd", "pancreatic"} else "biliary"
        )
        covered.append(m.span())
    if m := SITE.search(text, start, end):
        site = m[0].lower()
        attrs["site"] = SITES.get(site, site)
        lesion = LESION.match(text, m.end(), end)
        stop = lesion.end() if lesion else m.end()
        attrs["lesion"] = text[m.start() : stop].lower()
        covered.append((m.start(), stop))
    if m := MINUTES.search(text, start, end):
        attrs["minutes"] = int(m[1])
        covered.append(m.span())
    if m := EXTENT.search(text, start, end):
        attrs["extent"] = m[0].lower()
        covered.append(m.span())
    if hit.alias.flag == "check:debris_found" and (
        m := NOTHING_REMOVED.search(text, start, end)
    ):
        attrs["debris_found"] = False
        covered.append(m.span())
    if hit.alias.action_id.endswith("_bleeding_control") and (
        m := PROCEDURE_BLEEDING.search(text, start, end)
    ):
        attrs["procedure_caused"] = True
        covered.append(m.span())
    for m in COUNT.finditer(text, start, end):
        attrs["count"] = COUNTS[m[3].lower()] if m[3] else int(m[1] or m[2])
        covered.append(m.span())
    for key, pattern in (
        ("scope", r"\b(esophagoscopy)\b"),
        ("count", r"\b(?:right and left|left and right) hepatic ducts\b"),
    ):
        if m := re.compile(pattern, re.IGNORECASE).search(text, start, end):
            if key == "count":
                attrs.setdefault(key, 2)
            else:
                attrs[key] = m[0].lower()
            covered.append(m.span())
    attrs.update(hit.alias.sets)
    return attrs


def _gaps(text, phrase, covered):
    start = phrase.start()
    for left, right in sorted(covered) + [(phrase.end(), phrase.end())]:
        words = list(WORD.finditer(text, start, left))
        if words:
            a, b = words[0].start(), words[-1].end()
            yield Unmapped(text[a:b], (a, b))
        start = max(start, right)


class Matcher:
    def __init__(self, catalog: Catalog):
        self.patterns = defaultdict(list)
        self.by_extent = {
            name
            for name, rows in catalog.actions.items()
            if rows[0].variant_attr == "extent"
        }
        # In particular, "removed" in a negative qualifier is not a typo for "removal".
        self.vocabulary = {"removed"}
        for alias in catalog.aliases:
            words = WORD.findall(alias.pattern.casefold())
            self.vocabulary.update(words)
            self.patterns[alias.context].append((words, alias))
        for patterns in self.patterns.values():
            patterns.sort(
                key=lambda pair: (len(pair[0]), len(pair[1].pattern)), reverse=True
            )

    def _hits(self, text, phrase, context):
        tokens = list(WORD.finditer(text, phrase.start(), phrase.end()))
        words = [t[0].casefold() for t in tokens]
        matches = []
        for i in range(len(words)):
            # A known dictionary word in another phrase is not a typo.
            candidates = []
            for pattern, alias in self.patterns.get(context, ()):
                chunk = words[i : i + len(pattern)]
                if len(chunk) == len(pattern) and all(
                    a == b or (a not in self.vocabulary and _close(a, b))
                    for a, b in zip(chunk, pattern, strict=True)
                ):
                    candidates.append((len(pattern), chunk == pattern, alias))
            if not candidates:
                for pattern, alias in self.patterns["any"]:
                    if words[i : i + len(pattern)] == pattern:
                        candidates.append((len(pattern), True, alias))
                        break
            if not candidates:
                continue
            length, exact, alias = max(candidates, key=lambda c: c[:2])
            if not exact and any(
                n == length and row.action_id != alias.action_id
                for n, _, row in candidates
            ):
                continue  # ambiguous typo
            matches.append((i, length, alias, exact))

        # Resolve overlaps across the whole phrase before emitting source spans.
        # A longer alias may start one word into a shorter one.
        matches.sort(
            key=lambda m: (m[2].context == "any", -m[1], not m[3], -len(m[2].pattern))
        )
        used = set()
        selected = []
        for i, length, alias, exact in matches:
            indices = range(i, i + length)
            if used.isdisjoint(indices):
                used.update(indices)
                selected.append(
                    _Hit(
                        alias,
                        tokens[i].start(),
                        tokens[i + length - 1].end(),
                        not exact,
                    )
                )
        return sorted(selected, key=lambda h: h.start)

    def match(self, text: str, context: str | None = None) -> MatchResult:
        if context is None and (key := KEYWORD.search(text)):
            context = FAMILIES[key[0].lower()]
        extents = {m[0].lower() for m in EXTENT.finditer(text)}
        actions, unmapped = [], []
        for phrase in PHRASE.finditer(text):
            hits = self._hits(text, phrase, context)
            covered = [(h.start, h.end) for h in hits]
            for i, hit in enumerate(hits):
                left, right = phrase.start(), phrase.end()
                if i:
                    left = hits[i - 1].end
                    for sep in re.finditer(
                        r"\band\b", text[left : hit.start], re.IGNORECASE
                    ):
                        left = hits[i - 1].end + sep.end()
                if i + 1 < len(hits) and not hits[i + 1].alias.action_id.startswith(
                    "_"
                ):
                    right = hits[i + 1].start
                    if sep := re.search(
                        r"\band\b", text[hit.end : right], re.IGNORECASE
                    ):
                        right = hit.end + sep.start()
                alias = hit.alias
                attrs = _attributes(text, left, right, hit, covered)
                if alias.action_id in self.by_extent and len(extents) == 1:
                    attrs.setdefault("extent", next(iter(extents)))
                actions.append(
                    ActionInstance(
                        alias.action_id,
                        attrs,
                        (hit.start, hit.end),
                        alias_flag=alias.flag,
                        fuzzy=hit.fuzzy,
                    )
                )
            unmapped.extend(_gaps(text, phrase, covered))
        return MatchResult(context, actions, unmapped)
