"""Audit the saved validation replies using tokenizers only, without loading weights."""

import json
import re
from collections import Counter
from pathlib import Path
from tempfile import NamedTemporaryFile

from giwrvu.extract.benchmark import BenchmarkError
from giwrvu.ml.inference import MAX_ANSWER, offline
from giwrvu.ml.language import CANDIDATES, FIELDS, Prompts, parse_answer
from giwrvu.ml.snapshots import folder, local
from giwrvu.ml.stage_a import MODES as KEYS
from giwrvu.ml.stage_a import save, signature_for, validation
from giwrvu.reports.benchmark import MODES, _pct, _table, action_bases
from giwrvu.reports.stage_a import score_answers

CAUSES = ("fence", "limit", "extra", "thinking", "keys", "other")
FENCE = re.compile(r"^`{3}(?:json)?\s*.*?`{3}$", re.DOTALL | re.IGNORECASE)
THINK = re.compile(
    r"<(?:/?(?:think|thinking|reasoning|analysis)|\|(?:channel|analysis|thought)\|?)>|<\|channel>thought|<thought\|>",
    re.IGNORECASE,
)


def pilot_report(state, rows, ids):
    """Show the first ten typed validation answers in the original seeded order."""
    answers = state["answers"]["with_type"]
    ordered = [answers[r["id"]] for r in rows]
    valid = nonempty = recognized = 0
    for raw in ordered:
        reading, _ = parse_answer(raw, ids)
        if not reading.abstained:
            valid += 1
            nonempty += bool(json.loads(raw)["done"])
            recognized += bool(reading.actions)

    def share(n, total):
        return f"{n}/{total} ({n / total:.2%})" if total else "—"

    exact = state["metrics"]["with_type"]["exact"]
    lines = [
        "# Qwen3.5-0.8B · 1,000-note pilot",
        "",
        f"- Training took {state['train_seconds']:.3f} s. Typed validation took {state['predict_seconds']:.3f} s.",
        f"- Total recorded time was {state['seconds']:.3f} s. Peak allocation was {state['peak_mib']:,} MiB.",
        f"- Strictly valid answers · {share(valid, len(rows))}",
        f"- Valid answers with a nonempty done list · {share(nonempty, valid)}",
        f"- Valid answers with a recognized done ID · {share(recognized, valid)}",
        f"- Normalized exact matches · {share(exact, len(rows))}",
        "",
        "## First ten raw answers in validation order",
        "",
    ]
    for row, raw in zip(rows[:10], ordered[:10], strict=True):
        lines.extend([f"### {row['id']}", "", "~~~~", raw, "~~~~", ""])
    return "\n".join(lines)


def first_object(raw):
    decoder = json.JSONDecoder()
    for start, char in enumerate(raw):
        if char == "{":
            try:
                _, end = decoder.raw_decode(raw, start)
            except (ValueError, RecursionError):
                continue
            return raw[start:end]
    return ""


def lenient(raw, ids):
    # Pass the original substring to the strict decoder, including duplicate keys.
    return parse_answer(first_object(raw), ids)


def diagnose(raw, ids, tokens):
    obj = first_object(raw)
    strict, unknown = parse_answer(raw, ids)
    if not strict.abstained:
        kind = "valid" if any(json.loads(raw).values()) else "empty"
    elif THINK.search(raw):
        kind = "thinking"
    elif FENCE.fullmatch(raw.strip()):
        kind = "fence"
    elif obj and obj != raw.strip():
        kind = "extra"
    elif obj and set(json.loads(obj)) != set(FIELDS):
        kind = "keys"
    else:
        try:
            json.loads(raw)
        except ValueError:
            kind = "limit" if tokens >= MAX_ANSWER else "other"
        else:
            kind = "other"
    return {
        "class": kind,
        "tokens": tokens,
        "array_start": raw.lstrip().startswith("["),
        "unknown": unknown,
        "lenient_valid": not lenient(raw, ids)[0].abstained,
    }


def _examples(answers, details):
    # Show different failure modes before repeating common outputs.
    seen, shown, chosen = set(), set(), []
    for unique_class, unique_text in [(True, True), (False, True), (False, False)]:
        for key, answer in answers.items():
            kind = details[key]["class"]
            if (
                key in chosen
                or (unique_class and kind in seen)
                or (unique_text and answer in shown)
            ):
                continue
            seen.add(kind)
            shown.add(answer)
            chosen.append(key)
            if len(chosen) == 5:
                return chosen
    return chosen


def target_budget(tokenizer, rows):
    compact = [
        json.dumps({k: r["labels"][k] for k in FIELDS}, separators=(",", ":"))
        for r in rows
    ]
    encoded = tokenizer(compact, add_special_tokens=False)["input_ids"]
    lengths = [len(ids) + 1 for ids in encoded]
    return max(lengths), sum(n > MAX_ANSWER for n in lengths)


def run_diagnosis(root, catalog):
    offline(root)
    from transformers import AutoTokenizer

    rows = validation(root)
    sets = root / "bench/action_sets.csv"
    bases = action_bases(catalog, sets)
    prompts = Prompts(catalog, sets)
    scores, breakdown, examples = [], [], []
    details = {}
    budgets = []
    for name, spec in CANDIDATES.items():
        source = local(root, f"bench/out/m6b2/stage-a/{name}.json")
        state = json.loads(source.read_text())
        if (
            not state.get("complete")
            or signature_for(spec, state["versions"], rows, prompts)
            != state["signature"]
        ):
            raise BenchmarkError(f"Check the completed Stage A inputs for {name}.")
        tokenizer = AutoTokenizer.from_pretrained(
            folder(root, name), local_files_only=True, trust_remote_code=False
        )
        budgets.append((state["reader"], *target_budget(tokenizer, rows)))
        strict, _ = score_answers(rows, state, bases, prompts.ids)
        relaxed, _ = score_answers(rows, state, bases, prompts.ids, lenient)
        details[name] = {}
        examples.extend([f"### {state['reader']}", ""])
        for mode, key in zip(MODES, KEYS, strict=True):
            answers = state["answers"][key]
            if answers.keys() != {r["id"] for r in rows}:
                raise BenchmarkError(f"Stage A IDs differ for {name}.")
            lengths = tokenizer(list(answers.values()), add_special_tokens=False)[
                "input_ids"
            ]
            items = details[name][key] = {
                i: diagnose(raw, prompts.ids, len(tokens))
                for (i, raw), tokens in zip(answers.items(), lengths, strict=True)
            }
            counts = Counter(item["class"] for item in items.values())
            runs = [r.runs["As coded", mode] for r in (strict, relaxed)]
            if (
                sum(counts[c] for c in CAUSES) != runs[0].total.abstained
                or runs[0].total.matches != state["metrics"][key]["exact"]
            ):
                raise BenchmarkError("Stage A totals do not reconcile.")
            scores.append(
                (
                    state["reader"],
                    mode,
                    *(
                        value
                        for run in runs
                        for value in (
                            _pct(run.total.exact),
                            _pct(run.total.precision),
                            _pct(run.total.recall),
                            _pct(run.total.f1),
                            run.total.abstained,
                        )
                    ),
                )
            )
            breakdown.append(
                (
                    state["reader"],
                    mode,
                    runs[0].total.abstained,
                    *(counts[k] for k in CAUSES),
                    counts["empty"],
                    sum(
                        d["array_start"] and d["class"] in CAUSES
                        for d in items.values()
                    ),
                )
            )
            for i in _examples(answers, items):
                examples.extend(
                    [
                        f"#### {mode} · {i} · {items[i]['class']}",
                        "",
                        "~~~~",
                        answers[i],
                        "~~~~",
                        "",
                    ]
                )
    lines = [
        "# M6b2 notes · Stage A answer diagnosis",
        "",
        "All counts and normalized scores use the saved 1,000 validation replies per mode. Strict is the headline. Lenient extracts the first complete JSON object, then requires the original schema. Neither parser repairs a partial object or invents keys.",
        "",
        *_table(
            (
                "Reader",
                "Mode",
                *(
                    f"{method} {metric}"
                    for method in ("Strict", "Lenient")
                    for metric in ("exact", "precision", "recall", "F1", "invalid")
                ),
            ),
            scores,
        ),
        "## Invalid and empty answers",
        "",
        "The six causes are exclusive. Tags take priority over a full Markdown wrapper, then surrounding text, wrong keys, likely truncation and other errors. Truncation is inferred from incomplete JSON encoding to at least 64 tokens. Stage A saved strings without token IDs or stop reasons. Retokenization may undercount. Empty counts valid answers with four genuinely empty lists before ID filtering. The last column is a separate count across invalid categories.",
        "",
        *_table(
            (
                "Reader",
                "Mode",
                "Invalid",
                "Fence",
                "Limit",
                "Extra",
                "Thinking",
                "Keys",
                "Other",
                "Empty",
                "Starts with [",
            ),
            breakdown,
        ),
        "## Expected output lengths",
        "",
        f"Compact validation targets include all four lists and one end-of-turn token. The generation budget was {MAX_ANSWER} tokens.",
        "",
        *_table(("Reader", "Longest target", "Targets over budget"), budgets),
        "## Raw replies",
        "",
        "Five per mode for each reader. Selection prefers distinct classes and then distinct text. Each fenced block contains the saved reply verbatim.",
        "",
        *examples,
    ]
    path = local(root, "bench/out/m6b2/diagnostics/stage-a.md")
    save(local(root, "bench/out/m6b2/diagnostics/classes.json"), details)
    with NamedTemporaryFile(
        "w", encoding="utf-8", dir=path.parent, delete_on_close=False
    ) as f:
        f.write("\n".join(lines))
        f.close()
        Path(f.name).replace(path)
    print(
        f"Diagnosed {len(rows) * len(scores)} saved replies. Notes in bench/out/m6b2/diagnostics/stage-a.md"
    )
