"""In-memory lookup over the same tasks, Guide and messages shown on screen."""

import csv
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from difflib import get_close_matches
from functools import lru_cache
from math import log
from pathlib import Path

from giwrvu.settings import PROJECT_ROOT
from giwrvu.web.guide import Guide
from giwrvu.web.wording import FLAGS, UNKNOWN

HOWTO = Path(__file__).with_name("howto.csv")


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

# A strong task word can still refer to a different system or someone's records.
OUTSIDE = vocabulary("""
colleague coworker partner teammate staff
epic cerner ehr quickbooks outlook payroll insurance portal formula pivot
prescribe prescription medication medicine drug antibiotic treatment dose symptom diagnosis pain
scheduling reschedule booking rota roster
password passcode username login authentication subscription
wifi bluetooth ipad iphone android macos printer monitor battery touchscreen
""")
OTHER_OWNER = re.compile(
    r"\b(?:someone|somebody|anyone|everyone) else|"
    r"\b(?:other|another) (?:doctor|physician|user|provider|person|group)"
)
EVENTS = vocabulary(
    "visit case appointment procedure clinic consult follow followup slot shift call rounds"
)
RESCHEDULE = vocabulary("move swap shift trade delay push postpone switch rearrange")
FUTURE = vocabulary("tomorrow tomorrows next upcoming scheduled")
TIME_WORDS = vocabulary("time start slot date day hour morning afternoon evening")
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
FORMS = {
    "wrvus": "wrvu",
    "rvus": "wrvu",
    "rvu": "wrvu",
    "cpt": "code",
    "appt": "appointment",
    "ptp": "ncci",
    "macbook": "mac",
    "couldnt": "unable",
    "cant": "unable",
    "cannot": "unable",
    "paying": "payment",
    "payments": "payment",
    "reimbursed": "reimbursement",
    "confirmed": "confirm",
    "confirming": "confirm",
    "counting": "count",
    "saved": "save",
    "saving": "save",
    "adding": "add",
    "moving": "move",
    "changing": "change",
    "editing": "edit",
    "deleted": "delete",
    "sharing": "share",
    "shared": "share",
    "using": "use",
    "pasted": "paste",
    "missed": "miss",
    "missing": "miss",
    "answered": "answer",
    "approved": "approve",
    "editable": "edit",
    "completed": "complete",
    "stopping": "stop",
    "covered": "cover",
    "covering": "cover",
    "crashed": "crash",
    "abandoned": "abandon",
    "decided": "decide",
    "added": "add",
    "recognized": "recognize",
    "originally": "original",
    "counted": "count",
    "picked": "pick",
    "suggested": "suggestion",
    "wrote": "write",
    "replacing": "replace",
    "forgotten": "forgot",
    "written": "write",
    "expiry": "expire",
    "expiration": "expire",
    "renewing": "renew",
    "spelling": "spell",
    "abbreviations": "abbreviation",
    "shorthand": "abbreviation",
    "acronym": "abbreviation",
    "restore": "recover",
    "undoing": "undo",
    "accidentally": "accident",
    "phrases": "phrase",
    "cases": "case",
    "answers": "answer",
    "entries": "entry",
    "numbers": "number",
    "units": "unit",
    "codes": "code",
    "hrs": "hours",
    "earned": "earn",
    "recalculating": "recalculate",
    "recalculation": "recalculate",
    "bundled": "included",
    "bundling": "included",
    "bundle": "included",
    "includes": "included",
    "colour": "color",
    "colours": "color",
    "fees": "fee",
    "sending": "send",
    "misses": "miss",
    "received": "receive",
    "gets": "receive",
    "mistakenly": "mistake",
    "dropped": "drop",
    "accepted": "accept",
    "skipped": "skip",
    "downloading": "download",
    "importing": "import",
    "printing": "print",
    "printed": "print",
    "billing": "bill",
    "grey": "gray",
    "grayed": "gray",
    "greyed": "gray",
    "expired": "expire",
}


def tokens(text):
    text = text.lower().replace("’", "").replace("'", "")
    text = CLOCK_OR_DATE.sub(" ", text)
    text = text.replace("×", "x")
    text = re.sub(r"\bback[ -]up\b", "backup", text)
    return re.findall("[a-z0-9]+", text)


def normal(word):
    if word in FORMS:
        return FORMS[word]
    if len(word) > 4 and word.endswith("s") and not word.endswith(("ss", "us", "is")):
        return word[:-1]
    return word


def words(text):
    return {normal(w) for w in tokens(text)} - STOP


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


def scheduling(subject):
    """Distinguish arranging future work from correcting the record of a past day."""
    if "schedule" in subject and "fee" not in subject:
        return True
    if not subject & EVENTS:
        return False
    if subject & {"book", "cancel"}:
        return True
    if "call" in subject and subject & {"who", "whos", "trade", "swap", "switch"}:
        return True
    if "appointment" in subject and subject & {"next", "move", "when"}:
        return True
    if (
        subject & FUTURE
        and subject & TIME_WORDS
        and subject & {"change", "when", "what"}
    ):
        return True
    # A shift can itself be the event ("my shift"), not a request to move it.
    moving = subject & RESCHEDULE - {"shift"}
    if "shift" in subject and subject & (EVENTS - {"shift"}):
        moving.add("shift")
    return bool(moving and subject & (FUTURE | (WHEN - {"yesterday", "yesterdays"})))


def outside_scope(parts, subject):
    """Check the subject before a familiar task word can outweigh it."""
    text = " ".join(parts)
    if subject & OUTSIDE or OTHER_OWNER.search(text) or scheduling(subject):
        return True
    if "account" in subject and "account number" not in text:
        return True
    if re.search(r"\b(?:log|sign) (?:in|out)\b", text):
        return True
    if subject & {"sync", "connect", "pair"} and subject & {
        "phone",
        "tablet",
        "keyboard",
        "mouse",
    }:
        return True

    # The log cannot advise on patient care.
    if "patient" in subject and subject & {
        "contact",
        "call",
        "email",
        "return",
        "come",
    }:
        return True
    if subject & {"soon", "often"} and subject & {"repeat", "another", "return"}:
        return True
    if (
        "should" in subject
        and subject & {"give", "take", "order", "many", "much"}
        and not subject & {"modifier", "code", "off", "out"}
    ):
        return True
    return bool(re.search(r"\b(?:medicare|payer) (?:pay|cover)\b", text))


def describes_count(parts):
    """Recognise quantities without a list of devices or procedures."""
    quantities = 0
    for i, word in enumerate(parts):
        if re.fullmatch(r"x\d{1,2}|\d{1,2}x", word):
            return True
        if not (word in NUMBERS or re.fullmatch(r"\d{1,2}", word)):
            continue
        following = parts[i + 1] if i + 1 < len(parts) else ""
        if following in MEASURES:
            continue
        quantities += 1
        if following.isalpha() and following not in NOT_OBJECTS:
            return True
        if word not in {"one", "1"} and following == "of":
            return True
    return quantities >= 2 and bool(CONTRAST.intersection(parts))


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
    pending: bool = False


class Help:
    def __init__(self, guide):
        self.groups = defaultdict(list)
        self.pages = {}
        self.index = {}
        self.phrases = {}
        self.frequency = Counter()
        self.modifiers = {code.lower(): key for code, key in guide.modifiers.items()}
        sections = {
            name: f"section-{i}" for i, name in enumerate(guide.sections, start=1)
        }
        related = {
            "credit-modes": guide.family,
            "modifiers": sections.get("modifiers"),
            "unfinished-exam": guide.modifiers.get("53"),
            "hospital-value": guide.modifiers.get("52"),
            "more-complex": next(
                (
                    anchor
                    for title, anchor in guide.titles.items()
                    if title.startswith("22:")
                ),
                None,
            ),
            "log-visit": guide.visit_levels,
        }
        if related["more-complex"]:
            self.modifiers["22"] = related["more-complex"]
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
                    pending=bool(row["pending"]),
                )
                self.groups[row["group"]].append(page)
                self.add(page, row["search_words"])
        for chapter, entries in guide.sections.items():
            for entry in entries:
                self.add(
                    Page(entry.anchor, entry.title, "Guide", entry.body, entry.example),
                    chapter,
                )
        for key, msg in [*FLAGS.items(), ("other", UNKNOWN)]:
            self.add(
                Page(
                    "message-" + key.replace(":", "-"),
                    msg.sentence.replace("{phrase}", "your words"),
                    "Case message",
                    msg.action,
                )
            )

    def add(self, page, keywords=""):
        self.pages[page.id] = page
        title = words(page.title)
        # The first field is a bag of search words. Each following field is a
        # short expression such as "signed off", matched in word order.
        keywords, *hints = keywords.split("|")
        self.phrases[page.id] = {
            f" {key} " for hint in hints if (key := phrase(tokens(hint)))
        }
        tags = words(keywords)
        # Repeated instructions such as "save" and "leave out patient
        # information" should not turn up every task in the app.
        steps = words(" ".join(page.steps)) - BROAD
        terms = title | tags | words(page.body + " " + page.example) | steps
        self.index[page.id] = (title, tags, terms)
        self.frequency.update(terms)

    def query_words(self, parts):
        query = set()
        for word in {normal(w) for w in parts} - STOP:
            if word not in self.frequency and 5 <= len(word) <= 24:
                close = get_close_matches(word, self.frequency, n=1, cutoff=0.85)
                if close:
                    word = close[0]
            query.add(word)
        return query

    def search(self, question):
        question = question[:2000]
        parts = tokens(question)
        subject = set(parts) | {normal(w) for w in parts}
        if outside_scope(parts, subject):
            return []

        # Bare numbers are navigation hints, never code recommendations.
        if len(parts) == 1:
            item = parts[0]
            if re.fullmatch(r"\d\d", item) or item in self.modifiers:
                return ["modifiers"] + (
                    [self.modifiers[item]] if item in self.modifiers else []
                )
        cues = set()
        if any(CODE_SHAPE.fullmatch(w) for w in parts):
            cues.add("fix-code")
        if describes_count(parts):
            cues.add("change-count")
        if (
            "case" in subject
            and subject & {"tomorrow", "later"}
            and subject & {"review", "work", "check", "finish", "decide", "handle"}
        ):
            cues.add("set-aside")
        sentence = f" {phrase(parts)} "
        query = self.query_words(parts)
        billing = re.search(
            r"\b(mean|meaning|explain|use|why|bill|billing)\b", question, re.IGNORECASE
        )
        named_entries = {
            self.modifiers[word] for word in query if word in self.modifiers
        }
        ranked = []
        for key, (title, tags, terms) in self.index.items():
            guide = self.pages[key].kind == "Guide"
            # A request to bill can retrieve an existing Guide explanation.
            # The verb by itself supplies no evidence for a particular entry.
            topic = query - {"bill"} if guide else query
            hits = topic & terms
            anchors = hits & (title | tags)
            cue = key in cues or any(hint in sentence for hint in self.phrases[key])
            # Look for a distinctive word or a phrase naming the action.
            # Extra words never subtract points, even when the device is unfamiliar.
            if not (cue or key in named_entries or anchors - BROAD):
                continue
            # Rare terms carry more weight than words shared by many pages.
            # Words from the instructions are weaker than titles or search words.
            score = sum(
                (1.4 if w in title else 1 if w in tags else 0.35)
                * (0.35 if w in BROAD else 1)
                * log(1 + len(self.pages) / self.frequency[w])
                for w in sorted(hits)
            )
            # A short phrase is worth about two specific words. A code or
            # quantity pattern is even stronger than that phrase.
            if key in cues:
                score += 10
            elif cue:
                score += 6
            if guide and billing:
                score *= 1.6
            if score >= 1.8 or key in named_entries:
                ranked.append((score, key))
        ranked.sort(key=lambda match: match[0], reverse=True)
        return [key for score, key in ranked[:3] if score >= ranked[0][0] * 0.32]


@lru_cache(maxsize=1)
def _catalog():
    return Help(Guide(PROJECT_ROOT / "catalog/learn.csv"))


def search(question):
    """Return up to three page IDs. Only the public index is cached."""
    return _catalog().search(question)
