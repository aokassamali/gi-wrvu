"""Local lookup over the public tasks, examples and Guide. Never cache a question."""

import csv
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from functools import lru_cache
from itertools import pairwise
from math import fsum, log, sqrt
from pathlib import Path

from giwrvu.settings import PROJECT_ROOT
from giwrvu.web.guide import Guide

HOWTO = Path(__file__).with_name("howto.csv")
SAMPLES = HOWTO.with_name("howto_samples.csv")


def features(text):
    """Count a word, adjacent pair or fragment at most once per sample."""
    words = re.findall(r"[^\W_]+", text.casefold().replace("’", "").replace("'", ""))
    pieces = {
        "#" + word[i : i + size]
        for word in words
        for size in (3, 4, 5)
        for i in range(len(word) - size + 1)
    }
    return set(words) | set(pairwise(words)) | pieces


class SampleIndex:
    def __init__(self, rows):
        self.rows = rows
        frequency = Counter(term for terms, _ in rows for term in terms)
        # Both vectors use the same inverse document frequency, so each
        # shared feature contributes its squared weight to the dot product.
        self.squared_idf = {
            term: log(1 + len(rows) / count) ** 2 for term, count in frequency.items()
        }
        self.lengths = [self.length(terms) for terms, _ in rows]

    def length(self, terms):
        return sqrt(fsum(self.squared_idf[t] for t in terms)) or 1

    def search(self, question):
        query = features(question) & self.squared_idf.keys()
        length = self.length(query)
        scores = {}
        for (terms, pages), norm in zip(self.rows, self.lengths):
            dot = fsum(self.squared_idf[t] for t in query & terms)
            similarity = dot / (length * norm)
            for page in pages:
                scores[page] = max(scores.get(page, 0), similarity)
        # Stable sort breaks ties (including no shared words) in task order.
        return sorted(scores, key=scores.get, reverse=True)[:3]


def vocabulary(text):
    return frozenset(text.split())


STOP = vocabulary("""
a an the am is was be are been were do does did i me my mine myself we he she it its
you your they them their there here this that those these in at of on to for or from by
and so as if than with about how can could would should may will why which what when where
please need like want have has had just get make let tell show help trying some something
mean means meaning explain stands stand
app gi gilog whats theres im ive id dont doesnt didnt says saying being use
really very quite also actually pretty usual anymore somehow lately
still yet next first last ago bit recently currently then but only somewhere anything enough whole lot right
doing used around getting got
""")
WHEN = vocabulary("""
tonight morning afternoon evening monday tuesday wednesday thursday friday saturday sunday
january february march april may june july august september october november december
yesterday today tomorrow todays yesterdays tomorrows am pm
""")
STOP |= WHEN
# These describe many different tasks. They can support a more telling word.
BROAD = vocabulary("""
add edit reset remove change enter save find set new another record use put copy print send open
close turn off stop take check write look read see work time case code note thing day week
month patient hospital card number data now more other again instead correct name credit
go come back out log start line screen second include one two three item button
up down same wrong different not never without into after example text step
file year part information report amount question list keep previous site called
date small old little form leave detail error place type before original
bill track chart email test keyboard whether appointment pay mac unable fix
""")

NUMBERS = vocabulary(
    "one two three four five six seven eight nine ten eleven twelve dozen"
)
MEASURES = vocabulary("""
day days week weeks month months year years am pm minutes minute mins min hours hour hrs
second seconds ago dollar dollars wrvu wrvus rvu rvus times percent case cases credit credits
cme education visits dates totals forms calls cards answers questions
""")
NOT_OBJECTS = STOP | BROAD | MEASURES | NUMBERS | vocabulary("vs than instead too")
CONTRAST = vocabulary("not vs instead only rather but says shows should change from to")
CLOCK_OR_DATE = re.compile(
    r"\b(?:\d{1,2}:\d\d(?:\s*[ap]m)?|\d{1,2}\s*[ap]m|\d{1,4}[/-]\d{1,2}[/-]\d{1,4})\b"
)
CODE_SHAPE = re.compile(r"(?:cpt)?(?:\d{5}|[a-z]\d{4}|\d{4}[a-z])")


def tokens(text):
    text = text.casefold().replace("’", "").replace("'", "").replace("×", "x")
    text = re.sub(r"\bback[ -]up\b", "backup", CLOCK_OR_DATE.sub(" ", text))
    return re.findall("[a-z0-9]+", text)


def normal(word):
    """Fold common inflections for word matching. Samples keep the endings."""
    if word in {"bundle", "bundled", "bundling", "includes"}:
        word = "included"
    if word in {"rvus", "rvu"}:
        return "wrvu"
    return re.sub(r"(?<=[a-z]{3})(?:ing|ed|(?<![siu])s)$", "", word)


def words(text):
    return {normal(w) for w in tokens(text) if w not in STOP}


NEGATIVE = vocabulary(
    "isnt arent wasnt werent didnt doesnt dont couldnt wont hasnt havent shouldnt"
)
FILLER = WHEN | vocabulary(
    "a an the my i we is was were are this that it these those just really actually"
)


def phrase(parts):
    # Keep short words that distinguish "left out" from "left early".
    return " ".join(
        "not" if w in NEGATIVE else normal(w) for w in parts if w not in FILLER
    )


def describes_count(parts):
    """Recognise quantities without a list of devices or procedures."""
    if any(re.fullmatch(r"x\d{1,2}|\d{1,2}x", w) for w in parts):
        return True
    quantities = [
        (number, noun)
        for number, noun in pairwise([*parts, ""])
        if (number in NUMBERS or re.fullmatch(r"\d{1,2}", number))
        and noun not in MEASURES
    ]
    if len(quantities) >= 2 and CONTRAST.intersection(parts):
        return True
    return any(
        (noun.isalpha() and noun not in NOT_OBJECTS)
        or (noun == "of" and number not in {"one", "1"})
        for number, noun in quantities
    )


@dataclass(frozen=True)
class Page:
    id: str
    title: str
    kind: str
    body: str = ""
    example: str = ""
    steps: tuple = ()
    link: str = ""
    label: str = ""
    guide: str | None = None


class Help:
    def __init__(self, guide):
        self.groups = defaultdict(list)
        self.pages = {}
        self.index = {}
        self.phrases = {}
        self.frequency = Counter()
        self.modifiers = {code.lower(): key for code, key in guide.modifiers.items()}
        for title, key in guide.titles.items():
            prefix, separator, _ = title.partition(":")
            if separator and re.fullmatch(r"\d\d", prefix):
                self.modifiers[prefix] = key
        sections = {
            name: f"section-{i}" for i, name in enumerate(guide.sections, start=1)
        }
        related = {
            "credit-modes": guide.family,
            "modifiers": sections.get("modifiers"),
            "unfinished-exam": guide.modifiers.get("53"),
            "hospital-value": guide.modifiers.get("52"),
            "more-complex": self.modifiers.get("22"),
            "log-visit": guide.visit_levels,
        }
        samples = []
        with HOWTO.open(encoding="utf-8", newline="") as f:
            for row in csv.DictReader(f, strict=True):
                page = Page(
                    row["id"],
                    row["title"],
                    "How to",
                    steps=tuple(row["steps"].split("|")),
                    link=row["link"],
                    label=row["link_label"],
                    guide=related.get(row["id"]),
                )
                self.groups[row["group"]].append(page)
                self.add(page, row["search_words"])
                for text in (page.title, row["search_words"]):
                    samples.append((features(text), (page.id,)))
        with SAMPLES.open(encoding="utf-8", newline="") as f:
            for row in csv.DictReader(f, strict=True):
                samples.append((features(row["question"]), row["pages"].split("|")))
        self.samples = SampleIndex(samples)
        for entries in guide.sections.values():
            for entry in entries:
                self.add(
                    Page(entry.anchor, entry.title, "Guide", entry.body, entry.example)
                )

    def add(self, page, keywords=""):
        self.pages[page.id] = page
        keywords, *hints = keywords.split("|")
        self.phrases[page.id] = {
            f" {key} " for hint in hints if (key := phrase(tokens(hint)))
        }
        title, tags = words(page.title), words(keywords)
        terms = title | tags | words(page.body + " " + page.example)
        terms |= words(" ".join(page.steps)) - BROAD
        self.index[page.id] = (title, tags, terms)
        self.frequency.update(terms)

    def word_matches(self, question, *, guide=False):
        parts = tokens(question)
        cues = set()
        if guide:
            for word in parts:
                if word in self.modifiers:
                    return [self.modifiers[word]]
        else:
            if len(parts) == 1 and (
                re.fullmatch(r"\d\d", parts[0]) or parts[0] in self.modifiers
            ):
                return ["modifiers"]
            if any(CODE_SHAPE.fullmatch(w) for w in parts):
                cues.add("fix-code")
            if describes_count(parts):
                cues.add("change-count")

        sentence = f" {phrase(parts)} "
        query = words(question)
        scores = {}
        for key, (title, tags, terms) in self.index.items():
            if (self.pages[key].kind == "Guide") != guide:
                continue
            # Generic words support an explicit title, keyword or phrase match.
            hint = any(h in sentence for h in self.phrases[key])
            if key not in cues and not hint and not (query & (title | tags) - BROAD):
                continue
            score = fsum(
                (1.4 if w in title else 1 if w in tags else 0.35)
                * (0.35 if w in BROAD else 1)
                * log(1 + len(self.pages) / self.frequency[w])
                for w in query & terms
            )
            scores[key] = score + (10 if key in cues else 6 if hint else 0)
        return sorted(scores, key=scores.get, reverse=True)

    def guide_match(self, question):
        entries = self.word_matches(question, guide=True)
        return self.pages[entries[0]] if entries else None

    def search(self, question):
        question = question.strip()[:2000]
        if not question:
            return []
        first = self.word_matches(question)[:2]
        return list(dict.fromkeys(first + self.samples.search(question)))[:3]


@lru_cache(maxsize=1)
def _catalog():
    return Help(Guide(PROJECT_ROOT / "catalog/learn.csv"))


def search(question):
    """Return three task IDs for a non-empty question. Only the public index is cached."""
    return _catalog().search(question)
