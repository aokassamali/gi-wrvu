"""Build synthetic reader inputs from the maintainer's phrase banks and frames."""

import csv
import json
from collections import defaultdict
from dataclasses import asdict, dataclass
from pathlib import Path
from random import Random
from typing import TextIO

from giwrvu.catalog import SPECIAL, Catalog
from giwrvu.extract.phrases import HISTORY_MARKER, MARKER, WORD

PROBABILITIES = {
    "history": 0.15,
    "not_done": 0.10,
    "planned": 0.10,
    "size": 0.25,
    "filler": 0.20,
    "typo": 0.10,
}


class BenchmarkError(ValueError):
    """An input problem that can be explained without printing any notes."""


def _rows(path):
    with path.open(encoding="utf-8-sig", newline="") as file:
        yield from csv.DictReader(file, strict=True)


def _words(text):
    # Use the matcher's word boundaries. Padding makes substring tests whole-word.
    return " " + " ".join(WORD.findall(text.casefold())) + " "


def _held_out(bank):
    return {
        _words(row["phrase"]): i
        for i, row in enumerate(_rows(bank / "phrases_test.csv"), 2)
    }


def check_aliases(bank: Path, catalog: Catalog):
    held_out = _held_out(bank)
    for alias in catalog.aliases:
        number = held_out.get(_words(alias.pattern))
        if number:
            raise BenchmarkError(
                f"A catalog alias repeats a held-out phrase at phrases_test.csv row {number}."
            )


@dataclass(frozen=True)
class Phrase:
    action_id: str
    phrase: str
    tier: str
    alias_overlap: bool


def _phrases(bank, catalog, split):
    aliases = defaultdict(list)
    for alias in catalog.aliases:
        aliases[alias.action_id].append(_words(alias.pattern))

    phrases = defaultdict(lambda: defaultdict(list))
    if split == "train":
        for alias in catalog.aliases:
            if alias.action_id not in SPECIAL:
                phrases[alias.context][alias.action_id].append(
                    Phrase(alias.action_id, alias.pattern, "alias", True)
                )

    source = bank / f"phrases_{split}.csv"
    if split == "test" or source.exists():
        for row in _rows(source):
            action, text = row["action_id"], row["phrase"]
            words = _words(text)
            overlap = any(pattern in words for pattern in aliases[action])
            phrases[row["context"]][action].append(
                Phrase(action, text, row["tier"], overlap)
            )
    return phrases


def _frames(path):
    frames = defaultdict(list)
    for number, row in enumerate(_rows(path), 2):
        kind, context, value = row["kind"], row["context"], row["value"]
        if kind == "style":
            name, _, template = value.partition(":")
            if not name.strip() or not template.strip():
                raise BenchmarkError(
                    f"Expected name:template at frames.csv row {number}."
                )
        frames[kind, context].append(value)
    return frames


def _join(phrases):
    if len(phrases) == 1:
        return phrases[0]
    return ", ".join(phrases[:-1]) + " and " + phrases[-1]


def _typo(text, rng, protected):
    candidates = [
        m
        for m in WORD.finditer(text)
        if len(m[0]) >= 4
        and m[0].isalpha()
        and m[0].casefold() not in protected
        and not HISTORY_MARKER.fullmatch(m[0])
        and not MARKER.fullmatch(m[0])
    ]
    if not candidates:
        return text
    match = rng.choice(candidates)
    word = match[0]
    pairs = [i for i in range(len(word) - 1) if word[i] != word[i + 1]]
    op = rng.choice(("swap", "drop", "double") if pairs else ("drop", "double"))
    if op == "swap":
        i = match.start() + rng.choice(pairs)
        return text[:i] + text[i : i + 2][::-1] + text[i + 2 :]
    i = match.start() + rng.randrange(len(word))
    return text[:i] + (text[i] * 2 if op == "double" else "") + text[i + 1 :]


@dataclass(frozen=True)
class ActionSet:
    context: str
    actions: list[str]
    weight: int


def _draw(selection, pool, frames, rng, probabilities):
    context, gold = selection.context, selection.actions

    def frame(kind):
        options = frames[kind, context] + frames[kind, "any"]
        if not options:
            raise BenchmarkError(f"No {kind} frame for {context}.")
        return rng.choice(options)

    applied = [name for name, p in probabilities.items() if rng.random() < p]
    mentions = []

    def phrase(action, role):
        choice = rng.choice(pool[action])
        mentions.append({"role": role, **asdict(choice)})
        return choice.phrase

    acts = [phrase(action, "gold") for action in gold]
    if "size" in applied:
        acts[rng.randrange(len(acts))] += " " + frame("size")
    style, template = frame("style").split(":", 1)
    text = template.format(
        ind=frame("ind") if "{ind}" in template else "",
        proc=frame("proc") if "{proc}" in template else "",
        acts_bar=" | ".join(acts),
        acts_comma=", ".join(acts),
        acts_and=_join(acts),
        acts_sentences=" ".join(a.rstrip(".") + "." for a in acts),
    )

    other = [action for action in pool if action not in gold]
    distractors = {"history": [], "not_done": [], "planned": []}

    def extra(kind):
        if kind not in applied:
            return None
        if not other:
            applied.remove(kind)
            return None
        action = rng.choice(other)
        other.remove(action)
        distractors[kind].append(action)
        return phrase(action, kind)

    boundary = " | " if "{acts_bar}" in template else ". "
    if history := extra("history"):
        text = frame("history_marker") + " " + history + boundary + text
    if not_done := extra("not_done"):
        text = text.rstrip(".") + boundary + frame("negation").format(x=not_done)
    if "filler" in applied:
        text = text.rstrip(".") + ". " + frame("filler").rstrip(".") + "."
    if "typo" in applied:
        protected = {
            word
            for (kind, _), values in frames.items()
            if kind in ("history_marker", "negation")
            for value in values
            for word in WORD.findall(value.casefold())
        }
        changed = _typo(text, rng, protected)
        if text == changed:
            applied.remove("typo")
        text = changed
    # Render the final segment after typo injection to preserve the planned template.
    if planned := extra("planned"):
        separator = ", " if "{acts_comma}" in template else boundary
        text = text.rstrip(".") + separator + frame("planned").format(x=planned)
        if separator == ". ":
            text = text.rstrip(".") + "."
    return {
        "context": context,
        "style": style,
        "text": text,
        "gold_actions": gold,
        **{f"{kind}_actions": ids for kind, ids in distractors.items()},
        "distractors": applied,
        "phrases": mentions,
    }


def build_notes(
    bank: Path,
    catalog: Catalog,
    output: TextIO,
    *,
    split: str,
    n: int,
    seed: int,
    probabilities: dict[str, float],
) -> int:
    """Write one JSON object per draw and return the number of unusable sets."""
    if n < 1 or any(not 0 <= p <= 1 for p in probabilities.values()):
        raise BenchmarkError("Use a positive count and probabilities from 0 to 1.")
    check_aliases(bank, catalog)
    rng = Random(seed)
    bank_phrases = _phrases(bank, catalog, split)
    frames = _frames(bank / "frames.csv")
    held_out = _held_out(bank) if split == "train" else {}

    def guard(text):
        words = _words(text)
        if any(phrase in words for phrase in held_out):
            raise BenchmarkError("Training would include a held-out phrase.")

    if split == "train":
        for by_action in bank_phrases.values():
            for choices in by_action.values():
                for phrase in choices:
                    guard(phrase.phrase)

    pools = {}
    sets = []
    dropped = 0
    for row in _rows(bank / "action_sets.csv"):
        context = row["context"]
        actions = [a.strip() for a in row["actions"].split(";")]
        if context not in pools:
            pool = defaultdict(list)
            for source in (context, "any"):
                for action, choices in bank_phrases[source].items():
                    pool[action].extend(choices)
            pools[context] = pool
        if not all(action in pools[context] for action in actions):
            dropped += 1
            continue
        sets.append(ActionSet(context, actions, int(row["weight"])))
    if not sets:
        raise BenchmarkError(
            f"Dropped {dropped} sets. No complete sets for this split."
        )
    weights = [s.weight for s in sets]
    for i in range(1, n + 1):
        selection = rng.choices(sets, weights=weights)[0]
        note = _draw(selection, pools[selection.context], frames, rng, probabilities)
        if split == "train":
            guard(note["text"])
        row = {"id": f"{split}-{i:06d}", **note}
        output.write(json.dumps(row, ensure_ascii=False) + "\n")
    return dropped
