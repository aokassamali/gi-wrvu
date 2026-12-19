"""Verify the tagged inputs and collect one CPU matcher pass. Never print examples."""

import json
import os
import subprocess
from collections import defaultdict

from giwrvu.catalog import SPECIAL, load_catalog
from giwrvu.extract.display import displayed
from giwrvu.extract.matcher import Matcher
from giwrvu.ml import stage_a
from giwrvu.ml.snapshots import local
from giwrvu.reports.v2_metrics import Counts, add_group, suppression
from scripts import m6b5
from scripts.m6b7 import protocol as p
from scripts.runpod import bundle
from scripts.runpod.common import safe, sha, verify_files

ROOT = bundle.ROOT
OUT = local(ROOT, "bench/out/m6b7")
REF = "2e352a72c9740a899ab37042cf5cb3419ed777da"
RECEIPTS = {
    p.SMALL: (
        "v21",
        "2570c4e13588893a8122030027805ca2dca1c06ec89fda754fcb71798f98b6d9",
    ),
    p.LARGE: (
        "v21-4b",
        "8d77b74bbd2e2f9bf4ba849710d1dde555eabf3bd969b8865bfac6c08243c879",
    ),
}
ADAPTERS = {
    p.SMALL: {
        "adapter_model.safetensors": "64385d7d60f3d36f2d40db8b0e2c95b44dc3b8f20ba887934f841c4f9807c7a5",
        "adapter_config.json": "9c78225df3f4a86271b00ecfd7c5eb19ff7e18db35e19d87e8ae7aa1b243b1b3",
    },
    p.LARGE: {
        "adapter_model.safetensors": "8c4065617d7629a983668cbc8367f6b0351de304204dd0271e77b4084665e0e9",
        "adapter_config.json": "b0aaa4f86da20bee6d1019d7ce038341fb0eaa5ff083cf6352a9facb30451d87",
    },
}


def verify():
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=ROOT).strip()

    paths = (
        "src/giwrvu",
        "catalog",
        "bench/action_sets.csv",
        "tests/golden",
        "pyproject.toml",
        "uv.lock",
    )
    if (
        git("rev-parse", "m6b-freeze^{commit}").decode() != REF
        or git("diff", "--name-only", REF, "--", *paths)
        or git("ls-files", "--others", "--exclude-standard", "--", *paths)
    ):
        raise ValueError("Frozen files changed.")
    for name in RECEIPTS:
        adapter(name)
    if sha(prompts()) != p.PROMPT_SHA:
        raise ValueError("Frozen long prompt differs.")


def adapter(name):
    cycle, digest = RECEIPTS[name]
    path, _ = m6b5.downloaded(ROOT, digest, cycle)
    verify_files(path, ADAPTERS[name], ADAPTERS[name].keys())
    return path


def prompts():
    cycle, digest = RECEIPTS[p.SMALL]
    return safe(bundle.OUT / cycle / digest, "prompts.json").read_bytes()


def verify_test(data, expected=p.TEST_SHA, n=5000):
    if sha(data) != expected:
        raise ValueError("Sealed file checksum differs.")
    rows = [json.loads(line) for line in data.splitlines()]
    if (
        len(rows) != n
        or len({r["id"] for r in rows}) != n
        or any(r["bench_version"] != 2 or not r["id"].startswith("test-") for r in rows)
    ):
        raise ValueError("Expected unique sealed v2 rows.")
    return rows


def golden_rows(cases, norm, n=10):
    if len(cases) != n or len({r["id"] for r in cases}) != n:
        raise ValueError("Expected distinct golden IDs.")
    return [
        {
            "id": r["id"],
            "text": r["text"],
            "context": r["context"],
            "gold_actions": sorted(
                norm({a["action_id"] for a in r["actions"]} - SPECIAL, r["context"])
            ),
            "style": "golden",
            "history_actions": [],
            "not_done_actions": [],
            "planned_actions": [],
            "phrases": [],
        }
        for r in cases
    ]


def inputs():
    meta = json.loads(safe(ROOT, "bench/out/v2/manifest.json").read_bytes())["files"][
        "test.jsonl"
    ]
    if meta != {"rows": 5000, "sealed": True, "sha256": p.TEST_SHA}:
        raise ValueError("The original test manifest is required.")
    blob = safe(ROOT, p.TEST).read_bytes()
    test = verify_test(blob)
    norm = suppression(dict(json.loads(prompts())["lists"]))
    gold = golden_rows(
        json.loads(safe(ROOT, "tests/golden/golden_cases.json").read_bytes())["cases"],
        norm,
    )
    if len({r["id"] for r in test + gold}) != 5010:
        raise ValueError("Golden and synthetic IDs overlap.")
    return blob, test, gold


def cpu_scores(rows, answers, n_golden=10):
    p.exact_ids(rows, answers)
    groups = defaultdict(Counts)
    gold = Counts()
    for i, r in enumerate(rows):
        a = answers[r["id"]]
        done, coded = set(a["done"]), set(a["coded"])
        if i >= len(rows) - n_golden:
            gold.add(r, done, coded)
        else:
            add_group(groups, r, done, coded)
    return {
        "cases": groups["Overall"].total,
        "exact": groups["Overall"].exact,
        "groups": {k: vars(g) for k, g in groups.items()},
        "golden": gold.exact,
        "golden_coded": gold.coded,
    }


def main():
    os.umask(0o077)
    verify()
    path = OUT / "matcher.json"
    if path.exists():
        raise FileExistsError("Matcher already scored.")
    _, test, gold = inputs()
    catalog = load_catalog(ROOT / "catalog")
    matcher = Matcher(catalog)

    def read(row, given):
        match = matcher.match(row["text"], row["context"] if given else None)
        return {
            "done": sorted(displayed(match, catalog).actions),
            "coded": sorted(displayed(match, catalog, as_coded=True).actions),
        }

    jobs = p.modes(test, gold)
    answers, seconds = p.cpu_answers(OUT / "matcher.jsonl", REF, jobs, read)
    scores = {mode: cpu_scores(rows, answers[mode]) for mode, rows in jobs.items()}
    stage_a.save(
        path, {"commit": REF, "test": p.TEST_SHA, "seconds": seconds, "metrics": scores}
    )
    print("Matcher complete. Answers and aggregates saved.", flush=True)


if __name__ == "__main__":
    main()
