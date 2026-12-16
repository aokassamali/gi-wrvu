"""Sample readings for a private, blinded review and collect the answers by row."""

import csv
import json
import re
from collections import Counter, defaultdict
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from random import Random
from tempfile import NamedTemporaryFile

from giwrvu.catalog import Catalog, load_catalog
from giwrvu.engine.models import MatchResult
from giwrvu.extract.matcher import Matcher
from giwrvu.extract.phrases import BASE
from giwrvu.privacy import identifiers
from giwrvu.reports.coverage import context_for_sheet
from giwrvu.settings import DEFAULT_SHEET_CONTEXTS, load_settings

HARD_FLAGS = {
    "needs:unmapped",
    "check:extra_words",
    "check:not_coded",
    "check:history_mention",
    "check:negated_or_attempted",
    "check:typo",
}
PROCEDURES = {context: name for name, context in DEFAULT_SHEET_CONTEXTS.items()}
ROW_ID = "Row ID"
QUESTIONS = ("Right? (y/n)", "If not, what was done", "Comment")
HEADERS = (ROW_ID, "Procedure type", "Her text", "App read this as", *QUESTIONS)
ANSWERS = {
    "y": "right",
    "yes": "right",
    "n": "wrong",
    "no": "wrong",
    "?": "unsure",
    "": "blank",
}


class ReviewError(ValueError):
    """Report only fixed messages and counts. Never include a cell or path."""


def _destination(root, source, path):
    private = root.resolve() / "private"
    target = (root / path).resolve()
    if (
        private.resolve() != private
        or private not in target.parents
        or target == source.resolve()
    ):
        raise ReviewError("Choose a separate output file inside private/.")
    return target


@contextmanager
def _write(path, encoding):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with NamedTemporaryFile(
        "w", encoding=encoding, newline="", dir=path.parent, delete_on_close=False
    ) as file:
        yield file
        file.close()
        Path(file.name).replace(path)


def _rows(source, required):
    with source.open(encoding="utf-8-sig", newline="") as file:
        data = csv.DictReader(file, strict=True)
        headers = data.fieldnames or []
        if any(headers.count(name) != 1 for name in required):
            raise ReviewError("Check the required CSV headers.")
        for row in data:
            if None in row or any(row[name] is None for name in required):
                raise ReviewError("Check the number of columns in the CSV.")
            yield row


def _cell(value):
    # A pasted note can itself contain a code, a flag or a spreadsheet formula.
    value = re.sub(
        r"\b(?:[a-z]\d{4}|\d{4}[a-z]|\d{5})\b", "[code]", value, flags=re.IGNORECASE
    )
    value = re.sub(r"\b(?:needs|check):\w+", "[flag]", value, flags=re.IGNORECASE)
    return "'" + value if value.lstrip().startswith(("=", "+", "-", "@")) else value


def _summary(result: MatchResult, catalog: Catalog):
    done, not_done = [], []
    bases = set()
    for action in result.actions:
        name = action.action_id
        if name not in catalog.actions:
            continue
        if "check:negated_or_attempted" in action.flags:
            not_done.append(name)
        else:
            done.append(name)
            base = BASE.get(action.context)
            if base and name != base:
                bases.add(base)
    # Keep a standalone exam visible, including when the other step was not done.
    done = [name for name in done if name not in bases]
    history = [name for span in result.history for name in span.action_ids]
    lines = []
    for title, actions in (
        ("Done", done),
        ("History", history),
        ("Not done", not_done),
    ):
        labels = dict.fromkeys(catalog.actions[name][0].label for name in actions)
        if labels:
            lines.append(f"{title} — " + ", ".join(labels))
    return "\n".join(lines) or "No match"


@dataclass(frozen=True)
class Candidate:
    number: int
    context: str
    text: str
    summary: str
    flags: int


def _hard_sample(groups, limit, rng):
    """Use proportional quotas, breaking equal remainders by the next row's flag count."""
    total = sum(map(len, groups.values()))
    count = min(total, limit)
    selected, remaining = [], []
    for rows in groups.values():
        rng.shuffle(rows)  # Randomize ties only.
        rows.sort(key=lambda row: row.flags, reverse=True)
        quota, remainder = divmod(count * len(rows), total)
        selected.extend(rows[:quota])
        if remainder:
            remaining.append((remainder, rows[quota]))
    remaining.sort(key=lambda pair: (pair[0], pair[1].flags), reverse=True)
    selected.extend(row for _, row in remaining[: count - len(selected)])
    return selected


def review_sheet(root: Path, source: Path, out: Path, hard: int, clean: int, seed: int):
    target = _destination(root, source, out)
    if min(hard, clean) < 0:
        raise ReviewError("Sample counts must be nonnegative.")
    mapping = DEFAULT_SHEET_CONTEXTS
    if (root / "private/data/settings.toml").is_file() or (
        root / "sample/settings.example.toml"
    ).is_file():
        mapping = load_settings(root).sheet_contexts
    catalog = load_catalog(root / "catalog")
    matcher = Matcher(catalog)
    groups, clear = defaultdict(list), []
    for number, row in enumerate(_rows(source, ("sheet", "text")), 1):
        text = row["text"]
        if not text.strip():
            continue
        sheet = row["sheet"].strip().casefold()
        context = context_for_sheet(sheet, text, mapping)
        result = matcher.match(text, context)
        flags = HARD_FLAGS.intersection(result.flags)
        # The engine normally turns approximate action matches into this check.
        if any(a.fuzzy and a.action_id in catalog.actions for a in result.actions):
            flags.add("check:typo")
        candidate = Candidate(
            number, context, text, _summary(result, catalog), len(flags)
        )
        if flags:
            groups[sheet].append(candidate)
        else:
            clear.append(candidate)

    rng = Random(seed)
    difficult = _hard_sample(groups, hard, rng)
    easy = rng.sample(clear, min(clean, len(clear)))
    selected = difficult + easy
    rng.shuffle(selected)
    _check_text(sum(bool(identifiers(item.text)) for item in selected))
    with _write(target, "utf-8-sig") as file:
        writer = csv.writer(file)
        writer.writerow(HEADERS)
        for item in selected:
            writer.writerow(
                (
                    item.number,
                    PROCEDURES[item.context],
                    _cell(item.text),
                    _cell(item.summary),
                    "",
                    "",
                    "",
                )
            )
    return len(difficult), len(easy)


def _check_text(count):
    if count:
        raise ReviewError(f"Rows to check for possible identifiers or dates: {count}")


def review_import(root: Path, source: Path):
    target = _destination(root, source, "private/review/review_answers.json")
    if target.parent != root.resolve() / "private/review":
        raise ReviewError("Choose a local private/review/ directory.")
    counts = Counter()
    updates = {}
    warnings = 0
    for row in _rows(source, (ROW_ID, *QUESTIONS)):
        key = row[ROW_ID].strip()
        raw, correction, comment = (row[name] for name in QUESTIONS)
        if not any((key, raw, correction, comment)):
            continue
        if not key.isdecimal() or key in updates:
            raise ReviewError("Check for missing, invalid or duplicate row IDs.")
        answer = ANSWERS.get(raw.strip().casefold())
        if answer is None:
            raise ReviewError("Use y, yes, n, no, ? or a blank answer.")
        warnings += bool(identifiers(correction) or identifiers(comment))
        counts[answer] += 1
        updates[key] = {"answer": answer, "correction": correction, "comment": comment}

    _check_text(warnings)
    saved = json.loads(target.read_text(encoding="utf-8")) if target.exists() else {}
    with _write(target, "utf-8") as file:
        json.dump(saved | updates, file, ensure_ascii=False, indent=2)
        file.write("\n")
    return counts
