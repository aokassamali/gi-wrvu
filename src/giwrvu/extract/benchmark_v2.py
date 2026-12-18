"""Versioned synthetic notes. Only maintainer-supplied vocabulary is sampled."""

import json
from collections import defaultdict
from dataclasses import asdict
from random import Random

from giwrvu.extract.benchmark import (
    PROBABILITIES,
    ActionSet,
    BenchmarkError,
    Phrase,
    _bank_rows,
    _frames,
    _held_out,
    _join,
    _phrases,
    _rows,
    _typo,
    _words,
    check_aliases,
)
from giwrvu.extract.phrases import BASE, WORD

RATES = {**PROBABILITIES, "finding_negation": 0.15, "exam_aborted": 0.03}
STYLES = {
    ("bar", "bar_noproc", "comma", "sentence", "sentence_lead", "report"): 48,
    ("bare", "proc_acts"): 15,
    ("sp_done", "sp_done_bar", "sp_done_bare"): 8,
    ("exam_only_bar", "exam_only_bar2", "exam_only_bare"): 12,
    ("surveil_sp", "surveil_hx"): 4,
    ("exam_only_normal",): 2,
    ("ercp_log",): 6,
    ("paired",): 5,
}
COLUMNS = {
    "ercp_stent_place": "Placement",
    "ercp_stent_exchange": "Exchange",
    "ercp_stent_removal": "Removal",
    "ercp_stone_removal": "Sweep",
}


class Bank:
    def __init__(self, bank, catalog, split, seed):
        check_aliases(bank, catalog)
        self.frames = frames = _frames(bank / "frames.csv")
        self.templates = dict(v.split(":", 1) for v in frames["style", "any"])
        self.diagnoses = defaultdict(list)
        self.pairs = list(_rows(bank / "paired.csv"))
        fixed = frames["fixed", "any"]
        fixed.extend(COLUMNS.values())
        for r in self.pairs:
            fixed.extend([r["dx"], r["phrase"]])
        # Both learning splits must reserve the same frame words.
        for row in _rows(bank / "diagnoses.csv"):
            if row["split"] == ("test" if split == "test" else "train"):
                self.diagnoses[row["context"]].append(row)
                fixed.append(row["phrase"])
        self.protected = {
            w
            for (k, _), values in frames.items()
            if k not in {"style", "proc", "fixed"}
            for val in values
            for w in WORD.findall(val.casefold())
        }
        phrases, held = _phrases(bank, catalog, split, seed, frames, v2=True)
        self.forbidden = set() if split == "test" else set(_held_out(bank))
        if split == "train":
            self.forbidden.update(held)
        self.aliases = defaultdict(list)
        for a in catalog.aliases:
            self.aliases[a.action_id].append(_words(a.pattern))
        self.pools = {}
        for c in BASE:
            pool = defaultdict(list)
            for source in (c, "any"):
                for name, words in phrases[source].items():
                    pool[name].extend(words)
            self.pools[c] = pool
        self.sets = []
        self.dropped = 0
        for r in _bank_rows(bank, "action_sets", True):
            c = r["context"]
            names = [a.strip() for a in r["actions"].split(";")]
            if not all(k in self.pools[c] for k in names):
                self.dropped += 1
                continue
            self.sets.append(ActionSet(c, names, int(r["weight"])))
        self.columns = [
            s
            for s in self.sets
            if s.context == "ercp" and set(s.actions) <= COLUMNS.keys()
        ]
        self.nonbase = [s for s in self.sets if BASE[s.context] not in s.actions]
        if split == "test":
            self.pairs = [
                r for r in self.pairs if r["action_id"] in self.pools[r["context"]]
            ]
        if not self.nonbase or not self.columns or not self.pairs:
            raise BenchmarkError("Missing action sets for a v2 style.")
        self.options = {
            style: (choices, [x.weight for x in choices])
            for style, choices in (
                ("all", self.sets),
                ("columns", self.columns),
                ("nonbase", self.nonbase),
            )
        }

    version = 2

    def pick(self, rng, context, name):
        return rng.choice(self.pools[context][name])

    def literal(self, name, phrase, tier):
        return Phrase(
            name, phrase, tier, any(k in _words(phrase) for k in self.aliases[name])
        )


def draw(bank, rng, rates, sp_only, keep_exam):
    group = rng.choices(list(STYLES), weights=list(STYLES.values()))[0]
    style = rng.choice(group)
    if rng.random() < rates["exam_aborted"]:
        style = "exam_aborted"
    sp = style.startswith("sp_done")
    mode = (
        "columns"
        if style == "ercp_log"
        else "nonbase"
        if sp or style == "bare"
        else "all"
    )
    selection = rng.choices(*bank.options[mode])[0]
    pair = rng.choice(bank.pairs) if style == "paired" else None
    context = pair["context"] if pair else selection.context
    pool = bank.pools[context]
    base = BASE[context]
    diagnosis = rng.choice(bank.diagnoses[context])
    dx = pair["dx"] if pair else diagnosis["phrase"]

    def frame(kind):
        return rng.choice(bank.frames[kind, context] + bank.frames[kind, "any"])

    proc = frame("proc")
    mentions = []
    applied = []
    final_column = ""
    labels = {"done": [], "history": [], "not_done": [], "planned": []}

    def mention(role, action, literal=None):
        picked = literal or bank.pick(rng, context, action)
        labels[role].append(action)
        mentions.append({"role": "gold" if role == "done" else role, **asdict(picked)})
        return picked.phrase

    def chance(key):
        return rng.random() < rates[key]

    def extra(role):
        candidates = [
            a
            for a in pool
            if a != base and not any(a in ids for ids in labels.values())
        ]
        if candidates and chance(role):
            applied.append(role)
            return mention(role, rng.choice(candidates))
        return ""

    def exam():
        mention(
            "done",
            base,
            bank.literal(base, proc if style != "exam_only_bare" else "", "exam"),
        )

    template = bank.templates.get(style, "")
    if style == "exam_aborted":
        word = frame("exam_aborted")
        mention("not_done", base, bank.literal(base, word, "exam"))
        text = f"{dx} | {proc} | {word}"
        applied.append(style)
    elif style == "ercp_log":
        columns = [
            mention("done", a, bank.literal(a, COLUMNS[a], "column"))
            for a in selection.actions
        ]
        if rng.random() < 0.5:
            final_column = " | " + frame("yn_col")
            applied.append("yn_col")
        text = " | ".join([dx, "ERCP", *columns])
    elif pair:
        sp = rng.random() < 0.5
        role = "history" if sp and sp_only == "history" else "done"
        name = pair["action_id"]
        word = mention(role, name, bank.literal(name, pair["phrase"], "paired"))
        if role == "history":
            exam()
        text = f"{dx} sp {word}" if sp else f"{dx} | {proc} | {word}"
    else:
        acts = []
        hist = ""
        if style.startswith(("exam_only", "surveil")):
            exam()
            if style.startswith("surveil"):
                hist = mention("history", rng.choice([a for a in pool if a != base]))
                applied.append("history")
        else:
            role = "history" if sp and sp_only == "history" else "done"
            acts = [mention(role, a) for a in selection.actions]
            if role == "history":
                exam()
            if chance("size"):
                acts[rng.randrange(len(acts))] += " " + frame("size")
                applied.append("size")
        text = template.format(
            dx=dx,
            proc=proc,
            normal=frame("normal"),
            surveil=frame("surveil"),
            hist=hist,
            acts_bar=" | ".join(acts),
            acts_comma=", ".join(acts),
            acts_and=_join(acts) if acts else "",
            acts_sentences=" ".join(a.rstrip(".") + "." for a in acts),
        )

    if style != "exam_aborted":
        boundary = " | " if "|" in text or "bar" in style else ". "
        if history := extra("history"):
            allow_sp = (
                not sp
                and not style.startswith("surveil")
                and set(labels["done"]) - {base}
            )
            marker = (
                "sp_marker" if allow_sp and rng.random() < 0.5 else "history_marker"
            )
            if marker == "sp_marker":
                applied.append(marker)
            text = frame(marker) + " " + history + boundary + text
        if negative := extra("not_done"):
            text = text.rstrip(".") + boundary + frame("negation").format(x=negative)
            if not keep_exam and labels["done"] == [base]:
                labels["done"].clear()
                mentions[:] = [m for m in mentions if m["role"] != "gold"]
        for kind in ("finding_negation", "filler"):
            if chance(kind):
                text = text.rstrip(".") + boundary + frame(kind)
                applied.append(kind)
        if chance("typo"):
            changed = _typo(text, rng, bank.protected)
            if text != changed:
                text = changed
                applied.append("typo")
        if planned := extra("planned"):
            separator = ", " if style == "comma" else boundary
            text = text.rstrip(".") + separator + frame("planned").format(x=planned)
    return {
        "bench_version": bank.version,
        "context": context,
        "style": style,
        "text": text + final_column,
        "phrases": mentions,
        "confusable_with": "" if pair else diagnosis["confusable_with"],
        "gold_actions": labels["done"],
        "history_actions": labels["history"],
        "not_done_actions": labels["not_done"],
        "planned_actions": labels["planned"],
        "distractors": applied,
        "labels": labels,
    }


def build_v2(
    bank,
    catalog,
    output,
    *,
    split,
    n,
    seed,
    probabilities,
    sp_only="done",
    keep_exam=True,
):
    if n < 1 or any(not 0 <= p <= 1 for p in probabilities.values()):
        raise BenchmarkError("Use a positive count and probabilities from 0 to 1.")
    source = Bank(bank, catalog, split, seed)
    return render(source, output, split, n, seed, probabilities, sp_only, keep_exam)


def render(source, output, split, n, seed, probabilities, sp_only, keep_exam):
    rng = Random(f"v2:{split}:{seed}")
    for i in range(1, n + 1):
        for _ in range(100):
            note = draw(source, rng, probabilities, sp_only, keep_exam)
            words = _words(note["text"])
            if not any(key in words for key in source.forbidden):
                break
        else:
            raise BenchmarkError("Rendered notes repeatedly contain held-out wording.")
        output.write(
            json.dumps({"id": f"{split}-{i:06d}", **note}, ensure_ascii=False) + "\n"
        )
    return source.dropped


def freeze(root, catalog, target, seed, sp_only, keep_exam):
    """Build the large prefix once. Publish the checksum manifest last."""
    from hashlib import sha256
    from pathlib import Path
    from tempfile import TemporaryDirectory

    target.mkdir(parents=True, exist_ok=True)
    bank = root / "bench"
    manifest = {
        "bench_version": 2,
        "seed": seed,
        "sp_only": sp_only,
        "keep_exam": keep_exam,
        "rates": RATES,
        "files": {},
        "inputs": {},
        "dropped_sets": {},
    }
    for file in [
        *bank.glob("*.csv"),
        *(
            root / "catalog" / k
            for k in ("actions.csv", "aliases.csv", "context_words.csv")
        ),
    ]:
        manifest["inputs"][str(file.relative_to(root))] = sha256(
            file.read_bytes()
        ).hexdigest()
    with TemporaryDirectory(dir=target) as tmp:
        folder = Path(tmp)
        for split, count in (("train", 50000), ("val", 2000), ("test", 5000)):
            path = folder / (
                "train-50000.jsonl" if split == "train" else f"{split}.jsonl"
            )
            with path.open("w", encoding="utf-8", newline="\n") as out:
                manifest["dropped_sets"][split] = build_v2(
                    bank,
                    catalog,
                    out,
                    split=split,
                    n=count,
                    seed=seed,
                    probabilities=RATES,
                    sp_only=sp_only,
                    keep_exam=keep_exam,
                )
            if split == "train":
                lines = path.read_bytes().splitlines(keepends=True)
                for size in (5000, 20000):
                    (folder / f"train-{size}.jsonl").write_bytes(b"".join(lines[:size]))
            if split == "val":
                sample = Random(seed).sample(
                    path.read_bytes().splitlines(keepends=True), 500
                )
                (folder / "val-500.jsonl").write_bytes(b"".join(sample))
        for path in sorted(folder.glob("*.jsonl")):
            content = path.read_bytes()
            manifest["files"][path.name] = {
                "sha256": sha256(content).hexdigest(),
                "rows": content.count(b"\n"),
                "sealed": path.name == "test.jsonl",
            }
            path.replace(target / path.name)
        file = folder / "manifest.json"
        file.write_text(
            json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        file.replace(target / file.name)
