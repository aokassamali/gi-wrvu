"""Fixed publisher revisions and the four-set contract for local language readers."""

import csv
import json
from collections import defaultdict
from dataclasses import dataclass

from giwrvu.catalog import CONTEXTS
from giwrvu.extract.benchmark import BenchmarkError
from giwrvu.extract.reader import Reading


@dataclass(frozen=True)
class Candidate:
    repo: str
    revision: str
    quantized: bool


SIZES = {
    "qwen35_08b": 0.8,
    "qwen35_2b": 2,
    "qwen35_4b": 4,
    "minicpm5_1b": 1,
    "minicpm5_2b": 2,
    "gemma4_e2b": 2,
}

CANDIDATES = {
    "qwen35_08b": Candidate(
        "Qwen/Qwen3.5-0.8B", "2fc06364715b967f1860aea9cf38778875588b17", False
    ),
    "minicpm5_1b": Candidate(
        "openbmb/MiniCPM5-1B", "ac83f813ba7da263c51a9f3ec37c2072597e54af", False
    ),
    "qwen35_2b": Candidate(
        "Qwen/Qwen3.5-2B", "15852e8c16360a2fea060d615a32b45270f8a8fc", True
    ),
    "minicpm5_2b": Candidate(
        "openbmb/MiniCPM5-2B", "42433e90dad95123ab87729fd7011e7110629556", True
    ),
    "qwen35_4b": Candidate(
        "Qwen/Qwen3.5-4B", "851bf6e806efd8d0a36b00ddf55e13ccb7b8cd0a", True
    ),
    "gemma4_e2b": Candidate(
        "google/gemma-4-E2B-it", "4adf15748de9e1a0097b6274cee9c15836c41c37", True
    ),
}


def verify_publisher(candidate, info):
    if (
        info.id != candidate.repo
        or info.sha != candidate.revision
        or not info.card_data
        or info.card_data.get("license") != "apache-2.0"
    ):
        raise BenchmarkError(
            f"Could not confirm publisher, revision and license for {candidate.repo}."
        )


FIELDS = ("done", "history", "not_done", "planned")
INSTRUCTION = (
    "Extract actions from the note. Return raw compact JSON only, no Markdown or code fences. "
    "Use one object with four lists of action IDs: "
    '"done" (performed today), "history" (past), "not_done" (attempted or negated), '
    'and "planned" (future). Use [] for missing categories.'
)


class Prompts:
    def __init__(self, catalog, action_sets):
        contexts = defaultdict(set)
        with action_sets.open(encoding="utf-8-sig", newline="") as f:
            for row in csv.DictReader(f):
                for action in row["actions"].split(";"):
                    contexts[action.strip()].add(row["context"])
        for alias in catalog.aliases:
            contexts[alias.action_id].add(alias.context)
        labels = {}
        for name, rows in catalog.actions.items():
            contexts[name].update(row.family for row in rows if row.family in CONTEXTS)
            labels[name] = rows[0].label
        self.ids = frozenset(labels)
        self.lists = {
            context: "\n".join(
                f"{name}: {label}"
                for name, label in labels.items()
                if context is None or contexts[name] & {context, "any"}
            )
            for context in (*CONTEXTS, None)
        }

    def render(self, text, context, *, long):
        parts = [INSTRUCTION]
        if context:
            parts.append(f"Procedure type: {context}")
        if long:
            parts.extend(("Allowed actions:", self.lists[context]))
        parts.append(f"Note: {text}")
        return "\n".join(parts)


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("Duplicate JSON key")
    return obj


def parse_answer(raw, ids):
    """Reject malformed answers as a whole. Count unknown IDs before deduplication."""
    invalid = Reading(frozenset(), abstained=True), 0
    try:
        obj = json.loads(raw, object_pairs_hook=_unique)
    except (ValueError, RecursionError):
        return invalid
    if not isinstance(obj, dict) or obj.keys() != set(FIELDS):
        return invalid
    if any(
        not isinstance(values, list) or not all(isinstance(v, str) for v in values)
        for values in obj.values()
    ):
        return invalid
    dropped = sum(value not in ids for values in obj.values() for value in values)
    return Reading(*(frozenset(obj[key]) & ids for key in FIELDS)), dropped
