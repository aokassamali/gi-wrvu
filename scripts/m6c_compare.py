"""Local GGUF equivalence check. Private files contain only indices, action IDs and metrics."""

import argparse
import hashlib
import json
import os
import subprocess
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from time import perf_counter

from giwrvu.catalog import load_catalog
from giwrvu.extract.local_reader import LocalReader, Protocol, model_file
from giwrvu.ml.snapshots import local
from giwrvu.refdata.fee_schedule import DATABASE_PATH
from giwrvu.reports import comparison_v21, coverage, real_notes
from giwrvu.reports.review_sheet import _write
from giwrvu.settings import PROJECT_ROOT as ROOT
from giwrvu.settings import load_settings

DEST = local(ROOT, "private/review/m6c")
SLOTS = 4


def passed(equal, right, total, reviewed):
    return (
        total == 1055 and reviewed == 155 and equal * 100 >= 95 * total and right >= 117
    )


def save(name, state):
    with _write(local(DEST, name), "utf-8") as f:
        json.dump(state, f, sort_keys=True)


def memory():
    try:
        return int(
            subprocess.check_output(
                [
                    "nvidia-smi",
                    "--query-gpu=memory.used",
                    "--format=csv,noheader,nounits",
                ],
                stderr=subprocess.DEVNULL,
                timeout=3,
                text=True,
            ).splitlines()[0]
        )
    except (OSError, ValueError, IndexError, subprocess.SubprocessError):
        return 0


def rss(pid):
    path = Path(f"/proc/{pid}/status")
    if not path.exists():
        return 0
    return int(path.read_text().split("VmHWM:")[1].split()[0]) / 1024


def infer(reader, rows, state, deadline):
    answers = state["answers"]
    start = perf_counter()
    offset = state["seconds"]
    pending = sorted(
        (r for r in rows if r["id"] not in answers), key=lambda r: r["context"]
    )
    if not pending:
        return

    def one(row, slot):
        if perf_counter() >= deadline:
            raise TimeoutError
        reading = reader.read(row["text"], row["context"], slot=slot)
        if reading is None:
            raise ValueError("Incomplete constrained answer.")
        return sorted(reading.actions)

    with ThreadPoolExecutor(SLOTS) as pool:
        lanes = [iter(pending[i::SLOTS]) for i in range(SLOTS)]
        jobs = {}

        def submit(slot):
            if row := next(lanes[slot], None):
                jobs[pool.submit(one, row, slot)] = (row["id"], slot)

        for slot in range(SLOTS):
            submit(slot)
        while jobs:
            job = next(as_completed(jobs))
            key, slot = jobs.pop(job)
            answers[key] = job.result()
            submit(slot)
            n = len(answers)
            if n % 32 == 0 or n == len(rows):
                state["seconds"] = offset + perf_counter() - start
                state["peak_device_mib"] = max(state["peak_device_mib"], memory())
                state["rss_mib"] = max(state["rss_mib"], rss(reader.process.pid))
                save("predictions.json", state)
                width = n * 24 // len(rows)
                print(
                    f"- {'█' * width}{'░' * (24 - width)} {n}/{len(rows)} · {state['seconds']:.1f}s",
                    flush=True,
                )


def compare(log, reviewed, catalog, state):
    folder = local(ROOT, "private/review/m6b6")
    reference = {
        row["log_row"]: real_notes._ids(row["pilot_done"])
        for row in real_notes._rows(local(folder, "full_log_predictions.csv"))
    }
    invalid = {r["log_row"] for r in real_notes._rows(local(folder, "invalid_ids.csv"))}
    if reference.keys() != log.keys():
        raise ValueError("Mismatched comparison data.")
    predictions = state["answers"]
    equal = sum(i not in invalid and set(predictions[i]) == reference[i] for i in log)
    sheet = {
        i: frozenset(predictions.get("sheet-" + i, predictions[i])) for i in reviewed
    }
    counts, _, _ = real_notes._score(
        ROOT, catalog, "gguf", None, False, False, predictions=sheet
    )
    score = counts["Overall"]
    match = passed(equal, score[True], len(log), score.total())
    stats = {k: v for k, v in state.items() if k not in ("answers", "source")}
    stats.update(
        equal=equal,
        total=len(log),
        right=score[True],
        reviewed=score.total(),
        passed=match,
    )
    save("equivalence.json", stats)
    print(
        "Log agreement",
        equal,
        "/",
        len(log),
        "· Reviewed",
        score[True],
        "/",
        score.total(),
    )
    print("PASS" if match else "STOP")
    return match


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--review-load",
        action="store_true",
        help="Print aggregate Review groups using saved answers only, without inference.",
    )
    parser.add_argument(
        "--flags",
        action="store_true",
        help="Use saved answers only, without inference.",
    )
    parser.add_argument("--seconds", type=int, default=840)
    args = parser.parse_args()
    os.umask(0o077)
    log, reviewed, extra = comparison_v21._source(ROOT)
    rows = list(log.values()) + extra
    catalog = load_catalog()
    protocol = Protocol(catalog, ROOT)
    path = model_file(ROOT / "private/models/m6c")
    source = hashlib.sha256(
        json.dumps([rows, protocol.prompts.lists]).encode()
    ).hexdigest()
    cache = local(DEST, "predictions.json")
    if args.flags or args.review_load:
        from giwrvu.reports.review_load import ReviewLoad

        review_load = ReviewLoad() if args.review_load else None
        state = json.loads(cache.read_bytes())
        result = json.loads(local(DEST, "equivalence.json").read_bytes())
        if (
            not result["passed"]
            or state["source"] != source
            or state["model"] != result["model"]
        ):
            raise ValueError("Missing verified results.")
        settings = load_settings(ROOT)
        with local(ROOT, "private/data/case_text.csv").open(
            encoding="utf-8-sig", newline=""
        ) as f:
            report = coverage.measure(
                f,
                catalog,
                settings.sheet_contexts,
                settings=settings,
                database=ROOT / DATABASE_PATH,
                release="RVU27A",
                second_done=state["answers"],
                review_load=review_load,
            )
        if review_load is not None:
            if report.references[1:] or report.total.cases != len(log):
                raise ValueError("Missing reference data or incomplete log.")
            print(review_load.summary())
            return
        print("Disagreements by type", dict(report.disagreements))
        print(
            "Total",
            report.disagreements.total(),
            "levels",
            dict(report.flags.total.levels),
        )
        return
    used = memory()
    start = perf_counter()
    reader = LocalReader(path, protocol, slots=SLOTS, timeout=40)
    try:
        load = perf_counter() - start
        state = {
            "model": reader.version,
            "source": source,
            "bytes": path.stat().st_size,
            "load_seconds": load,
            "seconds": 0,
            "baseline_device_mib": used,
            "peak_device_mib": memory(),
            "rss_mib": rss(reader.process.pid),
            "answers": {},
        }
        if cache.exists():
            state = json.loads(cache.read_bytes())
            if state["source"] != source or state["model"] != reader.version:
                raise ValueError("The saved predictions used different inputs.")
        print(f"- GGUF ready in {load:.2f}s · {SLOTS} concurrent slots", flush=True)
        infer(reader, rows, state, start + args.seconds)
    finally:
        reader.close()
    if not compare(log, reviewed, catalog, state):
        raise SystemExit(1)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:  # noqa: BLE001 - suppress potentially sensitive exception text
        raise SystemExit(
            f"Local comparison stopped ({type(exc).__name__}). No raw replies logged."
        ) from None
