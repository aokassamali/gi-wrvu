"""Single-use, offline typed readings. Keep note text and raw completions in memory."""

import argparse
import json
import os
import sys
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from time import perf_counter
from xml.etree import ElementTree
from zipfile import ZipFile

from giwrvu.catalog import load_catalog
from giwrvu.engine.coding import code_match
from giwrvu.engine.resolve import IMAGE
from giwrvu.extract.display import displayed
from giwrvu.extract.matcher import Matcher
from giwrvu.ml import pilot_v2, stage_a, sweep
from giwrvu.ml.snapshots import local
from giwrvu.refdata.fee_schedule import DATABASE_PATH
from giwrvu.reports.benchmark_v2 import base_suppression
from giwrvu.reports.comparison_v21 import decode
from giwrvu.settings import DEFAULT_SHEET_CONTEXTS, CodingSettings
from scripts.m6b7 import frozen
from scripts.m6b7 import protocol as p
from scripts.runpod import common

ROOT = frozen.ROOT
REVIEW = local(ROOT, "private/review")
DEST = local(REVIEW, "m6b7")
BOOK = "12.16.26 fresh_notes_template.xlsx"
TYPES = {name.casefold(): key for name, key in DEFAULT_SHEET_CONTEXTS.items()}
TYPES.update({"colonosocpy": "colon", "eus/ercp": "eus", "egd,eus": "eus"})
COMBINED = {"3", "3-ercp"}


def expand(rows, sheets):
    requests = []
    for row, label in zip(rows, sheets, strict=True):
        requests.append(row)
        if label.casefold() == "eus/ercp":
            if row["id"] != "3":
                raise ValueError("Unexpected combined row.")
            requests.append({**row, "id": "3-ercp", "context": "ercp"})
    return requests


def collapse(answers, norm):
    if "3-ercp" not in answers:
        return answers
    joined = answers.copy()
    first = answers["3"]
    second = joined.pop("3-ercp")
    out = {}
    for key in ("done", "engine", "history", "not_done", "planned"):
        if key not in first:
            continue
        if first[key] is None or second[key] is None:
            out[key] = None
            continue
        values = set(first[key]) | set(second[key])
        if key in ("done", "engine"):
            values = norm(values, None)
        out[key] = sorted(values)
    if "engine" in first:
        out["image_added"] = first["image_added"] or second["image_added"]
    joined["3"] = out
    return joined


def view(match, catalog, defer):
    if defer:
        # Preserve the base until both contexts contribute to the union.
        match = replace(
            match, actions=[replace(a, context=None) for a in match.actions]
        )
    return displayed(match, catalog)


def unfiltered(ids, context):
    return ids


def inputs(path, size=37):
    """Only the example marker, procedure type and input cell are selected."""
    rows, sheets = [], []
    with ZipFile(path) as book:
        shared = []
        if "xl/sharedStrings.xml" in book.namelist():
            shared = ElementTree.fromstring(book.read("xl/sharedStrings.xml"))

        def value(cell):
            if cell is None:
                return ""
            if cell.find("{*}f") is not None:
                raise ValueError("Unexpected formula.")
            v = cell.findtext("{*}v") or ""
            if cell.get("t") == "s":
                cell = shared[int(v)]
            elif cell.get("t") != "inlineStr":
                return v
            return "".join(t.text or "" for t in cell.findall(".//{*}t"))

        sheet = ElementTree.fromstring(book.read("xl/worksheets/sheet1.xml"))
        header = False
        for item in sheet.findall(".//{*}row"):
            fields = {c.get("r").rstrip("0123456789"): c for c in item.findall("{*}c")}
            if value(fields.get("A")).strip().casefold() == "example":
                continue
            text = value(fields.get("C"))
            if not text.strip():
                continue
            label = value(fields.get("B")).strip()
            if not header:
                if (label, text.strip()) != (
                    "Procedure type",
                    "Note as you would type it",
                ):
                    raise ValueError("Unexpected header.")
                header = True
                continue
            sheets.append(label)
            rows.append(
                {
                    "id": str(len(rows) + 1),
                    "context": TYPES[label.casefold()],
                    "text": text,
                }
            )
    if len(rows) != size:
        raise ValueError("Wrong note count.")
    return rows, sheets


def targets(gold, actual, allowed, norm, context):
    def ids(field):
        result = {v.strip() for v in field.split(";") if v.strip()}
        if not result <= allowed:
            raise ValueError("Unknown label.")
        return result

    primary = [ids(opt) for opt in gold.split("|")]
    extra = ids(actual)
    return primary, [norm(a | extra, context) for a in primary]


def correct(pred, options):
    return pred is not None and set(pred) in options


def performed(match, actions, catalog, defer=False):
    fired = any(a.action_id == IMAGE and a.origin == "implied" for a in actions)
    evidence = replace(match, actions=[a for a in actions if a.action_id != IMAGE])
    return sorted(view(evidence, catalog, defer).actions), fired


def fields(reading):
    return {
        "done": None if reading.abstained else sorted(reading.actions),
        "history": sorted(reading.history),
        "not_done": sorted(reading.not_done),
        "planned": sorted(reading.planned),
    }


def matcher_answers(rows, catalog, state, save):
    matcher = Matcher(catalog)
    settings = CodingSettings(
        ercp_sweep_default=True,
        ercp_sphincterotomy_default=True,
        ercp_image_interpretation_default=True,
    )
    database = local(ROOT, DATABASE_PATH)
    for row in rows:
        match = matcher.match(row["text"], row["context"])
        defer = row["id"] in COMBINED
        record = fields(view(match, catalog, defer))
        case = code_match(match, catalog, settings, database=database, release="RVU27A")
        record["engine"], record["image_added"] = performed(
            match, case.actions, catalog, defer
        )
        state[row["id"]] = record
        save()


def model_answers(name, rows, catalog, answers, save):
    model = frozen.adapter(name)

    class Download(common.V21Run):
        def adapter(self, root):
            return model

    run = Download(name, 20000, control="long")
    state = sweep.initial(run, None)
    _, prompts, _ = pilot_v2.inputs(ROOT, catalog)
    norm = base_suppression(ROOT, catalog)

    def checkpoint():
        raw = state["answers"]["with_type"]
        for r in rows:
            i = r["id"]
            if i in raw and i not in answers:
                answers[i] = fields(
                    decode(
                        raw[i],
                        prompts.ids,
                        unfiltered if i in COMBINED else norm,
                        r["context"],
                    )
                )
        save()

    with open(os.devnull, "w") as sink, redirect_stdout(sink), redirect_stderr(sink):
        pilot_v2._generate(
            ROOT, prompts, {"with_type": rows}, state, checkpoint, run=run
        )
    checkpoint()


def once(name, rows, catalog, dest, signature):
    if name not in p.READERS:
        raise ValueError("Unexpected reader.")
    target = local(dest, name + ".json")
    if target.exists():
        raise FileExistsError("Reading already started.")
    dest.mkdir(mode=0o700, parents=True, exist_ok=True)
    with target.open("x") as f:
        f.write("{}")
    answers = {}
    began = perf_counter()
    console = sys.stdout
    norm = base_suppression(ROOT, catalog)

    def save(finished=False):
        saved = collapse(answers, norm) if finished else answers
        stage_a.save(
            target,
            {
                "signature": signature,
                "reader": name,
                "answers": saved,
                "finished": finished,
                "seconds": perf_counter() - began,
            },
        )
        with redirect_stdout(console):
            p.progress(name, len(answers), len(rows))

    if name == "matcher":
        matcher_answers(rows, catalog, answers, save)
    else:
        model_answers(name, rows, catalog, answers, save)
    p.exact_ids(rows, answers)
    save(True)


def signature():
    return sweep.digest(
        [frozen.REF, common.sha(common.safe(REVIEW, BOOK).read_bytes()), TYPES]
    )


def main():
    from scripts.m6b7 import workflow

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reader", choices=p.READERS)
    args = parser.parse_args()
    os.umask(0o077)
    try:
        frozen.verify()
        launch = json.loads(common.safe(frozen.OUT, "launched.json").read_bytes())
        _, manifest = workflow.verify(launch["manifest"])
        workflow.verified_records(launch["manifest"], manifest)
        rows, sheets = inputs(common.safe(REVIEW, BOOK))
        requests = expand(rows, sheets)
        if len(requests) != 38 or rows[12]["context"] != "eus":
            raise ValueError("Check the combined notes.")
        once(args.reader, requests, load_catalog(ROOT / "catalog"), DEST, signature())
    except Exception as exc:  # noqa: BLE001 - never print a private row or model reply
        raise SystemExit(f"Private scoring stopped ({type(exc).__name__}).") from None


if __name__ == "__main__":
    main()
