"""Reweight the two wording sources without re-splitting the v2 vocabulary."""

import json
from collections import Counter, defaultdict
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from giwrvu.extract.benchmark import (
    BenchmarkError,
    Phrase,
    _bank_rows,
    _held_out,
    _words,
)
from giwrvu.extract.benchmark_v2 import RATES, Bank, render
from giwrvu.extract.phrases import BASE

PAIRED = {_words("lams"), _words("axios")}


def alias_pool(catalog, held, test):
    groups = defaultdict(lambda: defaultdict(list))
    counts = Counter(dict.fromkeys(("paired", "validation", "test", "eligible"), 0))
    for alias in catalog.aliases:
        if alias.action_id not in catalog.actions:
            continue
        key = _words(alias.pattern)
        if key in PAIRED:
            counts["paired"] += 1
        elif key in test:
            counts["test"] += 1
        elif key in held:
            counts["validation"] += 1
        else:
            counts["eligible"] += 1
            groups[alias.context][alias.action_id].append(alias.pattern)
    return groups, counts


def choose(rng, name, bank, aliases):
    if aliases and (not bank or rng.random() < 0.5):
        text = rng.choice(aliases)
        return Phrase(
            name, rng.choice((text, text.lower(), text.capitalize())), "alias", True
        )
    return rng.choice(bank)


class AliasBank(Bank):
    version = 2.1

    def __init__(self, bank, catalog, seed):
        test = set(_held_out(bank))
        # Keep v2's exact validation reservations, including any aliases it held.
        safe = replace(
            catalog,
            aliases=[a for a in catalog.aliases if _words(a.pattern) not in test],
        )
        super().__init__(bank, safe, "train", seed)
        groups, self.counts = alias_pool(catalog, self.forbidden - test, test)
        self.alias_pool = {}
        for context in BASE:
            choices = defaultdict(list)
            for c in (context, "any"):
                for name, words in groups[c].items():
                    choices[name].extend(words)
            self.alias_pool[context] = choices
            for name, options in self.pools[context].items():
                options[:] = [
                    p
                    for p in options
                    if p.tier != "alias" and _words(p.phrase) not in PAIRED
                ]
                if not options and not choices[name]:
                    raise BenchmarkError("No eligible wording for an action.")
        # v2 deduplicated a bank phrase against an identical alias. Give it
        # its own chance in the bank half of the draw when both sources list it.
        for row in _bank_rows(bank, "phrases_train", True):
            name, word = row["action_id"], row["phrase"]
            key = _words(word)
            if key in self.forbidden or key in PAIRED:
                continue
            for c in BASE if row["context"] == "any" else (row["context"],):
                options = self.pools[c][name]
                if all(_words(p.phrase) != key for p in options):
                    options.append(self.literal(name, word, "train"))

    def pick(self, rng, context, name):
        return choose(
            rng, name, self.pools[context][name], self.alias_pool[context][name]
        )


def freeze_training(root, catalog):
    base = root / "bench/out/v2"
    target = root / "bench/out/v2.1"
    prior = json.loads((base / "manifest.json").read_bytes())
    if prior["seed"] != 7 or prior["bench_version"] != 2:
        raise BenchmarkError("Expected seed-7 v2 manifest.")
    for name, fingerprint in prior["inputs"].items():
        path = root / name
        if (
            path.resolve() != path
            or path.parent not in (root / "bench", root / "catalog")
            or sha256(path.read_bytes()).hexdigest() != fingerprint
        ):
            raise BenchmarkError("Frozen benchmark inputs changed.")
    if (
        sha256((base / "val-500.jsonl").read_bytes()).hexdigest()
        != prior["files"]["val-500.jsonl"]["sha256"]
    ):
        raise BenchmarkError("Frozen v2 validation sample changed.")
    bank = AliasBank(root / "bench", catalog, 7)
    if target.resolve() != target:
        raise BenchmarkError("Use a local v2.1 directory.")
    target.mkdir(parents=True, exist_ok=True)
    manifest = {
        "bench_version": 2.1,
        "seed": 7,
        "rates": RATES,
        "sp_only": "done",
        "keep_exam": True,
        "inputs": prior["inputs"],
        "alias_rows": bank.counts,
        "dropped_sets": bank.dropped,
        "unchanged_v2": {
            n: d for n, d in prior["files"].items() if not n.startswith("train-")
        },
        "files": {},
    }
    with TemporaryDirectory(dir=target) as tmp:
        work = Path(tmp)
        big = work / "train-50000.jsonl"
        with big.open("w", encoding="utf-8", newline="\n") as output:
            render(bank, output, "train", 50000, 7, RATES, "done", True)
        totals = Counter()
        with big.open("rb") as stream:
            for i, line in enumerate(stream, 1):
                row = json.loads(line)
                mentions = row["phrases"]
                totals["notes_with_alias"] += any(
                    p["tier"] == "alias" for p in mentions
                )
                for p in mentions:
                    if p["tier"] in {"train", "label", "alias"}:
                        totals[
                            "alias_draws" if p["tier"] == "alias" else "bank_draws"
                        ] += 1
                if i in (5000, 20000, 50000):
                    name = f"train-{i}.jsonl"
                    content = big.read_bytes()[: stream.tell()]
                    if i != 50000:
                        (work / name).write_bytes(content)
                    manifest["files"][name] = {
                        "rows": i,
                        "sha256": sha256(content).hexdigest(),
                        "sealed": False,
                        **totals,
                    }
        for name in manifest["files"]:
            (work / name).replace(target / name)
        path = work / "manifest.json"
        path.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
        path.replace(target / path.name)
    return manifest
