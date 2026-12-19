"""Typed, offline development comparison. Persist action IDs only."""

import csv
from collections import Counter, defaultdict
from dataclasses import dataclass, replace

from giwrvu.extract.benchmark import BenchmarkError
from giwrvu.extract.display import displayed
from giwrvu.extract.matcher import Matcher
from giwrvu.extract.scopes import year
from giwrvu.ml.language import FIELDS, parse_answer
from giwrvu.ml.snapshots import local
from giwrvu.reports import real_notes as review
from giwrvu.reports import review_sheet as sheet
from giwrvu.reports.benchmark_v2 import PILOT_READER
from giwrvu.reports.coverage import context_for_sheet
from giwrvu.settings import DEFAULT_SHEET_CONTEXTS, load_settings

READER = "qwen35_08b_v21_ft20k_long"
READER_4B = "qwen35_4b_v21_ft20k_long"
FOLDERS = {READER: "m6b5", READER_4B: "m6b6"}
LOG_FIELDS = [
    "log_row",
    "sheet",
    *(f"{reader}_{role}" for reader in ("matcher", "pilot") for role in FIELDS),
    "agree",
    "reviewed",
]


def decode(raw, ids, norm, context):
    answer, _ = parse_answer(raw, ids)
    done = answer.actions - answer.history - answer.not_done - answer.planned
    return replace(answer, actions=frozenset(norm(done, context)))


def _fields(reading, allowed):
    groups = (reading.actions, reading.history, reading.not_done, reading.planned)
    if any(not group <= allowed for group in groups):
        raise BenchmarkError("Unrecognized action ID.")
    return [";".join(sorted(group)) for group in groups]


def _source(root):
    _, path = review._reviewed(root, None)
    reviewed = {}
    for row in review._rows(path):
        i = review._number(row["Row ID"])
        if i in reviewed:
            raise BenchmarkError("Repeated review ID.")
        reviewed[i] = (
            row["Her text"],
            DEFAULT_SHEET_CONTEXTS[row["Procedure type"].strip()],
        )
    mapping = load_settings(root).sheet_contexts
    log = {}
    extra = []
    source = local(root, "private/data/case_text.csv")
    for n, row in enumerate(sheet._rows(source, ("sheet", "year", "text")), 1):
        i = str(n)
        name, text = row["sheet"], row["text"]
        if name not in set(mapping) | {"ESD", "EMR"} or name.lstrip().startswith(
            ("-", "+", "@", "=")
        ):
            raise BenchmarkError("Check the configured sheet names.")
        context = context_for_sheet(name, text, mapping)
        log[i] = {
            "id": i,
            "text": text,
            "context": context,
            "sheet": name,
            "year": year(row["year"]),
        }
        if i in reviewed:
            if reviewed[i] != (sheet._cell(text), context):
                raise BenchmarkError("Review worksheet and log do not align.")
            if reviewed[i][0] != text:
                # The review sheet masks some cells. Score the actual text in each view.
                extra.append(
                    {"id": "sheet-" + i, "text": reviewed[i][0], "context": context}
                )
    if not reviewed or not reviewed.keys() <= log.keys():
        raise BenchmarkError("Unknown review IDs.")
    return log, reviewed, extra


def export(root, catalog, predict, *, reader=READER):
    folder = local(root, "private/review/" + FOLDERS[reader])
    log, reviewed, extra = _source(root)
    matcher = Matcher(catalog)
    rows = [{k: r[k] for k in ("id", "text", "context")} for r in log.values()]
    outputs = predict(rows + extra)
    if outputs.keys() != {r["id"] for r in rows + extra}:
        raise BenchmarkError("Incomplete local predictions.")
    allowed = set(catalog.actions)
    invalid = []
    with sheet._write(
        review._file(folder, "full_log_predictions.csv"), "utf-8-sig"
    ) as file:
        writer = csv.writer(file)
        writer.writerow(LOG_FIELDS)
        for i, r in log.items():
            match = displayed(
                matcher.match(r["text"], r["context"], case_year=r["year"]), catalog
            )
            pred = outputs[i]
            if pred.abstained:
                invalid.append(i)
            agrees = not pred.abstained and match.actions == pred.actions
            writer.writerow(
                [
                    i,
                    r["sheet"],
                    *_fields(match, allowed),
                    *_fields(pred, allowed),
                    "yes" if agrees else "no",
                    "yes" if i in reviewed else "no",
                ]
            )
    with sheet._write(review._file(folder, "invalid_ids.csv"), "utf-8") as file:
        writer = csv.writer(file)
        writer.writerow(["log_row"])
        writer.writerows([i] for i in invalid)
    with sheet._write(
        review._file(folder, "review_predictions.csv"), "utf-8-sig"
    ) as file:
        writer = csv.writer(file)
        writer.writerow(
            ["row_id", "reader", *("predicted_" + k for k in FIELDS), "valid"]
        )
        for i in reviewed:
            pred = outputs.get("sheet-" + i, outputs[i])
            writer.writerow(
                [i, reader, *_fields(pred, allowed), "no" if pred.abstained else "yes"]
            )


def saved_review(root, reader, catalog):
    names = {
        **{key: f"{folder}/review_predictions.csv" for key, folder in FOLDERS.items()},
        PILOT_READER: "m6b4/pilot_predictions.csv",
    }
    if reader not in names:
        raise BenchmarkError("Choose a saved v2 or v2.1 reading.")
    predictions = {}
    for row in review._rows(local(root, "private/review/" + names[reader])):
        if row["reader"] == reader:
            i = review._number(row["row_id"])
            done = review._ids(row["predicted_done"])
            if i in predictions or not done <= catalog.actions.keys():
                raise BenchmarkError("Check the saved reader predictions.")
            predictions[i] = None if row.get("valid") == "no" else done
    return predictions


@dataclass
class Comparison:
    changes: int
    reviewed_changes: int
    agreements: dict
    dev: dict


def compare_logs(old, current, labels, invalid=(), *, extra=()):
    """Align each v2.1 export with the pilot and the same updated matcher."""
    streams = [(current, invalid), *extra]
    exclusions = [set(bad) for _, bad in streams]
    columns = 1 + len(streams)
    changes = reviewed_changes = 0
    agreements = defaultdict(Counter)
    dev = defaultdict(Counter)
    candidates = {}
    aligned = zip(old, *(rows for rows, _ in streams), strict=True)
    for n, (past, *rows) in enumerate(aligned, 1):
        row = rows[0]
        i = str(n)
        if row["log_row"] != i or any(
            past[k] != r[k] for r in rows for k in ("log_row", "sheet", "reviewed")
        ):
            raise BenchmarkError("Log rows changed since the pilot.")
        if any(
            review._ids(r.get("matcher_" + k, ""))
            != review._ids(row.get("matcher_" + k, ""))
            for r in rows[1:]
            for k in FIELDS
        ):
            raise BenchmarkError("Different matcher readings in the v2.1 exports.")
        reviewed = row["reviewed"] == "yes"
        if any(
            review._ids(past.get("matcher_" + k, ""))
            != review._ids(row.get("matcher_" + k, ""))
            for k in FIELDS
        ):
            changes += 1
            reviewed_changes += reviewed
        matcher = review._ids(row["matcher_done"])
        models = [review._ids(past["pilot_done"])]
        for r, bad in zip(rows, exclusions, strict=True):
            models.append(None if i in bad else review._ids(r["pilot_done"]))
        for group in ("All", "Reviewed" if reviewed else "Unreviewed", row["sheet"]):
            counts = agreements[group]
            counts["rows"] += 1
            for j, guess in enumerate(models):
                counts[j] += matcher == guess
        if not reviewed and past["agree"] == "no":
            candidates[i] = (matcher, *models)
    for label in labels:
        key = label["right_reader"]
        i = label["log_row"]
        if key not in {"pilot", "matcher"} or i not in candidates:
            raise BenchmarkError(
                "Check the development IDs against original unreviewed disagreements."
            )
        gold = review._ids(label["gold_done"])
        predictions = candidates.pop(i)
        for group in ("All", key):
            dev[group]["rows"] += 1
            for j, guess in enumerate(predictions):
                dev[group][j] += guess == gold
    return Comparison(
        changes,
        reviewed_changes,
        {
            k: (v["rows"], *(v[j] for j in range(columns)))
            for k, v in agreements.items()
        },
        {k: (v["rows"], *(v[j] for j in range(columns + 1))) for k, v in dev.items()},
    )


def logs(root, *, include_4b=False):
    def read(name):
        return review._rows(local(root, "private/review/" + name))

    def stream(reader):
        folder = FOLDERS[reader]
        return read(f"{folder}/full_log_predictions.csv"), (
            r["log_row"] for r in read(f"{folder}/invalid_ids.csv")
        )

    small, invalid = stream(READER)
    return compare_logs(
        read("m6b4/full_log_predictions.csv"),
        small,
        read("second_dev_labels.csv"),
        invalid,
        extra=[stream(READER_4B)] if include_4b else [],
    )
