"""Build synthetic reader inputs from the maintainer's phrase banks and frames."""

import csv
import json
import re
from collections import defaultdict
from dataclasses import asdict, dataclass
from pathlib import Path
from random import Random
from typing import TextIO

from giwrvu.catalog import CONTEXTS, SPECIAL, Catalog
from giwrvu.extract.phrases import WORD

# Frozen v1 typo protection. Changes to the production matcher must not
# change a generated v1 split.
HISTORY_MARKER = re.compile(
    r"\b(?:sp|s/p|status[ \t]+post|hx(?:[ \t]+of)?|history[ \t]+of|prior|previous(?:ly)?)\b",
    re.IGNORECASE,
)
MARKER = re.compile(
    r"\b(?:no|neg|negative|not|unable|failed|attempted|attempt|aborted)\b",
    re.IGNORECASE,
)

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


def _validation_phrases(sources, owners, contexts, frames, seed):
    """Reserve distinct phrases by action. Shared phrases must move together."""
    fixed = [_words(value) for values in frames.values() for value in values]
    available = {key for key in owners if not any(key in frame for frame in fixed)}
    independent = {
        key
        for key in available
        if len(owners[key]) == 1
        and not any(key in other for other in owners if key != other)
    }
    needed = {
        name: max(1, (15 * len(choices) + 50) // 100) if len(choices) >= 3 else 0
        for name, choices in sources.items()
    }
    held = set()

    # Handle constrained actions first so another action can count the same holdout.
    def priority(name):
        choices = sources[name].keys()
        return len(choices & independent) - needed[name], len(choices)

    for name in sorted(sources, key=priority):
        if not needed[name]:
            continue
        choices = sources[name]
        eligible = sorted(choices.keys() & independent)
        rng = Random(f"{seed}:{name}")
        rng.shuffle(eligible)
        if contexts[name]:
            active = contexts[name] | {"any"}
            eligible.sort(key=lambda key: not active.intersection(choices[key]))
        if len(eligible) < needed[name]:
            # Small catalogs can have only shared or nested aliases. Prefer longer
            # ones, as every rendered training note still needs to pass the guard.
            shared = sorted((choices.keys() & available) - independent - held)
            rng.shuffle(shared)
            eligible.extend(sorted(shared, key=len, reverse=True))
        for key in eligible:
            if all(needed[owner] for owner in owners[key]):
                held.add(key)
                for owner in owners[key]:
                    needed[owner] -= 1
                if not needed[name]:
                    break
        if needed[name]:
            raise BenchmarkError(f"Too few independent validation phrases for {name}.")
    return held


def _bank_rows(bank, name, v2):
    yield from _rows(bank / f"{name}.csv")
    if v2:
        yield from _rows(bank / f"{name}_add.csv")


def _learning_phrases(bank, catalog, aliases, seed, frames, *, v2=False):
    """Choose whole phrases once, across all contexts and both learning splits."""
    sources = defaultdict(lambda: defaultdict(dict))
    owners = defaultdict(set)
    test = _held_out(bank)
    contexts = defaultdict(set)
    for row in _bank_rows(bank, "action_sets", v2):
        for name in row["actions"].split(";"):
            contexts[name.strip()].add(row["context"])

    def add(action, context, text, tier):
        key = _words(text)
        if any(word in key for word in test):
            raise BenchmarkError("A learning source contains a held-out test phrase.")
        owners[key].add(action)
        sources[action][key].setdefault(context, (text, tier))

    for alias in catalog.aliases:
        if alias.action_id not in SPECIAL:
            add(alias.action_id, alias.context, alias.pattern, "alias")
    path = bank / "phrases_train.csv"
    if v2 and not path.exists():
        raise BenchmarkError(
            "Supply the maintainer's local bench/phrases_train.csv for v2 learning splits."
        )
    if path.exists():
        for row in _bank_rows(bank, "phrases_train", v2):
            add(row["action_id"], row["context"], row["phrase"], "train")
    for name, rows in catalog.actions.items():
        # Preserve the supplied context for unlisted actions too.
        targets = contexts[name] or {r.family for r in rows if r.family in CONTEXTS}
        if not targets:
            targets = {c for group in sources[name].values() for c in group}
        for row in rows:
            for context in sorted(targets or {row.family}):
                add(name, context, row.label, "label")

    held = _validation_phrases(sources, owners, contexts, frames, seed)
    pools = {
        split: defaultdict(lambda: defaultdict(list)) for split in ("train", "val")
    }
    for name, choices in sources.items():
        for key, group in choices.items():
            split = "val" if key in held else "train"
            overlap = any(pattern in key for pattern in aliases[name])
            for context, (text, tier) in group.items():
                pools[split][context][name].append(Phrase(name, text, tier, overlap))
    return pools, held


def _phrases(bank, catalog, split, seed, frames, *, v2=False):
    aliases = defaultdict(list)
    for alias in catalog.aliases:
        aliases[alias.action_id].append(_words(alias.pattern))

    if split != "test":
        pools, held = _learning_phrases(bank, catalog, aliases, seed, frames, v2=v2)
        return pools[split], held

    phrases = defaultdict(lambda: defaultdict(list))
    for row in _rows(bank / "phrases_test.csv"):
        action, text = row["action_id"], row["phrase"]
        words = _words(text)
        overlap = any(pattern in words for pattern in aliases[action])
        phrases[row["context"]][action].append(
            Phrase(action, text, row["tier"], overlap)
        )
    return phrases, set()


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
    rng = Random(seed if split == "test" else f"{split}:{seed}")
    frames = _frames(
        bank / "v1/frames.csv"
        if (bank / "v1/frames.csv").exists()
        else bank / "frames.csv"
    )
    bank_phrases, validation = _phrases(bank, catalog, split, seed, frames)
    forbidden = set(_held_out(bank)) if split != "test" else set()
    if split == "train":
        forbidden.update(validation)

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
        for _ in range(100):
            note = _draw(
                selection, pools[selection.context], frames, rng, probabilities
            )
            if split == "test":
                break
            words = _words(note["text"])
            if not any(key in words for key in forbidden):
                note["labels"] = {
                    "done": note["gold_actions"],
                    "history": note["history_actions"],
                    "not_done": note["not_done_actions"],
                    "planned": note["planned_actions"],
                }
                break
        else:
            raise BenchmarkError("Rendered notes repeatedly contain held-out wording.")
        row = {"id": f"{split}-{i:06d}", **note}
        output.write(json.dumps(row, ensure_ascii=False) + "\n")
    return dropped
