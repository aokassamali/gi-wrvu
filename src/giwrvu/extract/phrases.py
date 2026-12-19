"""Find phrasing and procedure boundaries without changing character offsets."""

import re
from dataclasses import dataclass, field

from giwrvu.catalog import Alias, Catalog, PersonalAlias
from giwrvu.engine.models import ActionInstance, Span

WORD = re.compile(r"\w+")
BREAK = re.compile(
    r"(?<!\d)\.|\.(?!\d)|[\r\n|,;+]|\b(?:with\b|and\b|w/|w\b)", re.IGNORECASE
)
DATE_MASK = re.compile(r"\[date\]", re.IGNORECASE)
HISTORY_MARKER = re.compile(
    r"\b(?:sp|s/p|status[ \t]+post|h/o|hx(?:[ \t]+of)?|history[ \t]+of|prior|previous(?:ly)?)\b",
    re.IGNORECASE,
)
# A decimal point inside a measurement is not a full stop.
SEGMENT_END = re.compile(r"[\r\n|;]|(?<!\d)\.|\.(?!\d)")
TODAY = re.compile(r"\b(?:here[ \t]+for|presents[ \t]+for|now)\b", re.IGNORECASE)
HISTORY_END = re.compile(SEGMENT_END.pattern + "|" + TODAY.pattern, re.IGNORECASE)
STOP = re.compile(
    r"\b(?:with|w|and|for|of|the|a|an|sp|s/p|hx|in|on|to|x|from|post|was|is|at|by|status)\b",
    re.IGNORECASE,
)
MARKER = re.compile(
    r"\b(?:no|neg|negative|not|unable|failed|attempted|attempt|aborted)\b",
    re.IGNORECASE,
)
PROCEDURES = {
    "ercp": "ercp",
    "eus": "eus",
    "egd": "egd",
    "colonoscopy": "colon",
    "sigmoidoscopy": "sig",
}
BASE = {
    "ercp": "ercp_diagnostic",
    "eus": "eus_exam",
    "egd": "upper_diagnostic",
    "colon": "colon_diagnostic",
    "sig": "sig_diagnostic",
}


def _close(word: str, pattern: str, limit: int) -> bool:
    """Bounded Levenshtein distance for a single word."""
    if word == pattern:
        return True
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
class Token:
    word: str
    start: int
    end: int
    corrected: bool = False


@dataclass(frozen=True)
class Hit:
    alias: Alias
    start: int
    end: int
    fuzzy: bool


@dataclass
class Phrase:
    tokens: list[Token]
    context: str | None
    actions: list[ActionInstance] = field(default_factory=list)
    covered: list[Span] = field(default_factory=list)
    anatomy: list[Span] = field(default_factory=list)
    failed_exam: Span | None = None
    access_failure: Span | None = None

    @property
    def start(self):
        return self.tokens[0].start

    @property
    def end(self):
        return self.tokens[-1].end


def _procedure_word(word, expected, vocabulary):
    if word == expected:
        return True
    if (
        word in vocabulary
        or min(len(word), len(expected)) <= 3
        or STOP.fullmatch(word)
        or MARKER.fullmatch(word)
    ):
        return False
    # Four-letter procedure names still allow a transposition.
    if (
        len(expected) <= 4
        and len(word) == len(expected)
        and any(
            word[:i] + word[i : i + 2][::-1] + word[i + 2 :] == expected
            for i in range(len(word) - 1)
        )
    ):
        return True
    return _close(word, expected, 2 if len(expected) >= 7 else 1)


def _procedure(tokens, index, vocabulary):
    word = tokens[index].word
    if index + 1 < len(tokens):
        second = tokens[index + 1].word
        if _procedure_word(word, "flex", vocabulary) and _procedure_word(
            second, "sig", vocabulary
        ):
            return "sig", ("flex", "sig")
        if (word, second) in {
            ("upper", "endoscopy"),
            ("endoscopic", "ultrasound"),
            ("flexible", "sigmoidoscopy"),
        }:
            return {"upper": "egd", "endoscopic": "eus", "flexible": "sig"}[word], (
                word,
                second,
            )
    for name, context in PROCEDURES.items():
        if _procedure_word(word, name, vocabulary):
            return context, (name,)
    return None, ()


def split_phrases(text: str, context: str | None, vocabulary: set[str]) -> list[Phrase]:
    phrases = []
    start = 0
    for end, after in [
        *(m.span() for m in BREAK.finditer(text)),
        (len(text), len(text)),
    ]:
        tokens = [
            Token(m[0].casefold(), m.start(), m.end())
            for m in WORD.finditer(text, start, end)
        ]
        start = after
        left = i = 0
        while i < len(tokens):
            new, names = _procedure(tokens, i, vocabulary)
            if not new:
                i += 1
                continue
            if not (context == "eus" and new == "egd"):
                if context and new != context and left < i:
                    phrases.append(Phrase(tokens[left:i], context))
                    left = i
                context = new
            for name in names:
                token = tokens[i]
                tokens[i] = Token(name, token.start, token.end, token.word != name)
                i += 1
        if tokens:
            phrases.append(Phrase(tokens[left:], context))
    # Words before the first named procedure belong to that starting context.
    if first := next((p.context for p in phrases if p.context), None):
        for phrase in phrases:
            if not phrase.context:
                phrase.context = first
    return phrases


class AliasIndex:
    def __init__(self, catalog: Catalog):
        self.patterns = {name: [] for name in (*BASE, "any")}
        self.vocabulary = {"removed", *PROCEDURES, "flex", "sig"}
        history_starts = [HISTORY_MARKER.pattern]
        other_patterns = set()
        for alias in catalog.aliases:
            words = WORD.findall(alias.pattern.casefold())
            if alias.context != "egd":
                other_patterns.add(tuple(words))
            self.vocabulary.update(words)
            self.patterns[alias.context].append((words, alias))
            # Keep a whole indication together when the marker is inside it.
            marker = HISTORY_MARKER.search(alias.pattern)
            if alias.action_id == "_indication" and marker and marker.start():
                pattern = r"[ \t]+".join(map(re.escape, alias.pattern.split()))
                history_starts.append(rf"\b{pattern}\b")
        self.history_start = re.compile("|".join(history_starts), re.IGNORECASE)
        self.egd_only = {}
        for words, alias in self.patterns["egd"]:
            if tuple(words) not in other_patterns and not isinstance(
                alias, PersonalAlias
            ):
                self.egd_only.setdefault(words[0], []).append((words, alias))

    def separate_history(self, text: str) -> tuple[str, list[Span]]:
        """Mask earlier segments without shifting offsets in the current case."""
        current = list(text)
        spans = []
        for marker in self.history_start.finditer(text):
            if spans and marker.start() < spans[-1][1]:
                continue
            start = marker.start()
            boundary = HISTORY_END.search(text, marker.end())
            end = boundary.start() if boundary else len(text)
            end = start + len(text[start:end].rstrip())
            spans.append((start, end))
            # Preserve a phrase boundary even when the segment ends at a period.
            current[start:end] = "|" + " " * (end - start - 1)
        return "".join(current), spans

    def _matches(self, word, pattern, general):
        if word == pattern:
            return True
        if (
            len(word) <= 3
            or word in self.vocabulary
            or len(pattern) < (9 if general else 5)
        ):
            return False
        # Two changed initial letters and a shared suffix are weak evidence.
        limit = 2 if len(pattern) >= 7 and word[0] == pattern[0] else 1
        return _close(word, pattern, limit)

    def hits(self, phrase: Phrase, context: str | None, *, infer=False) -> list[Hit]:
        tokens = phrase.tokens
        candidates = []
        groups = (context, "any") if context else ("any",)
        for i, token in enumerate(tokens):
            for group in groups:
                for pattern, alias in self.patterns[group]:
                    if i + len(pattern) > len(tokens) or not self._matches(
                        token.word, pattern[0], group == "any"
                    ):
                        continue
                    chunk = tokens[i : i + len(pattern)]
                    if not all(
                        self._matches(t.word, w, group == "any")
                        for t, w in zip(chunk[1:], pattern[1:], strict=True)
                    ):
                        continue
                    fuzzy = any(
                        t.corrected or t.word != w
                        for t, w in zip(chunk, pattern, strict=True)
                    )
                    if fuzzy and isinstance(alias, PersonalAlias):
                        continue
                    candidates.append(Hit(alias, token.start, chunk[-1].end, fuzzy))

        # A longer general phrase can contain a shorter context-specific one.
        # Resolve overlaps before returning the remaining hits in text order.
        # A known EUS entry may also name an upper action or indication.
        # Protect EUS spans, then let a longer borrowed indication win over
        # a general word. Borrowed wording never votes on procedure type.
        if context == "eus" and not infer:
            native = [h for h in candidates if h.alias.context == "eus"]
            for i, token in enumerate(tokens):
                for pattern, alias in self.egd_only.get(token.word, ()):
                    chunk = tokens[i : i + len(pattern)]
                    if [t.word for t in chunk] != pattern or any(
                        t.corrected for t in chunk
                    ):
                        continue
                    if not any(
                        h.start < chunk[-1].end and token.start < h.end for h in native
                    ):
                        candidates.append(Hit(alias, token.start, chunk[-1].end, False))
        candidates.sort(
            key=lambda h: (h.start - h.end, h.alias.context == "any", h.fuzzy)
        )
        selected = []
        for hit in candidates:
            if any(
                other.start < hit.end and hit.start < other.end for other in selected
            ):
                continue
            if hit.fuzzy and any(
                (h.start, h.end, h.alias.context)
                == (hit.start, hit.end, hit.alias.context)
                and h.alias.action_id != hit.alias.action_id
                for h in candidates
            ):
                continue  # Ambiguous spelling. Leave it visible for review.
            selected.append(hit)
        return sorted(selected, key=lambda h: h.start)
