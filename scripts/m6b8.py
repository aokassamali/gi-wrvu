"""Local matcher regressions. Store only action IDs, row numbers and counts."""

import argparse
import json
import os

from giwrvu.catalog import load_catalog
from giwrvu.extract.display import displayed
from giwrvu.extract.matcher import Matcher
from giwrvu.ml.snapshots import local
from giwrvu.refdata.fee_schedule import DATABASE_PATH
from giwrvu.reports import comparison_v21, coverage, real_notes
from giwrvu.reports.benchmark_v2 import base_suppression
from giwrvu.reports.review_sheet import _write
from giwrvu.settings import PROJECT_ROOT as ROOT
from giwrvu.settings import load_settings
from scripts.m6b7 import fresh, report

DEST = local(ROOT, "private/review/m6b8")


def differences(old, new, before, after):
    if old.keys() != new.keys() or before.keys() != after.keys():
        raise ValueError("Mismatched row IDs.")
    return {
        "reading": sorted(int(i) for i in old if old[i] != new[i]),
        "done": sorted(int(i) for i in old if old[i]["done"] != new[i]["done"]),
        "gained": sorted(int(i) for i in before if after[i] and not before[i]),
        "lost": sorted(int(i) for i in before if before[i] and not after[i]),
    }


def save(name, data):
    with _write(local(DEST, name), "utf-8") as f:
        f.write(data.rstrip() + "\n")


def snapshot(catalog, phase):
    matcher = Matcher(catalog)
    if phase == "control":
        # Isolate just the EGD fallback with all other changes held fixed.
        matcher.index.egd_only.clear()
    reviewed = {}
    counts, _, _ = real_notes._score(
        ROOT,
        catalog,
        "matcher",
        None,
        False,
        False,
        row_results=reviewed,
        matcher=matcher,
    )
    print(phase, "reviewed", counts["Overall"][True], "/", len(reviewed))
    log, _, _ = comparison_v21._source(ROOT)
    readings = {}
    for key, row in log.items():
        raw = matcher.match(row["text"], row["context"], case_year=row["year"])
        readings[key] = fresh.fields(displayed(raw, catalog))
        if len(readings) % 200 == 0 or len(readings) == len(log):
            print(phase, "log", len(readings), "/", len(log))
    if len(readings) != 1055 or len(reviewed) != 155:
        raise ValueError("Check the two cohorts.")
    data = {
        "log": readings,
        "reviewed": reviewed,
        "eus": [int(i) for i, row in log.items() if row["context"] == "eus"],
    }
    if phase in ("baseline", "final"):
        settings = load_settings(ROOT)
        with local(ROOT, "private/data/case_text.csv").open(
            encoding="utf-8-sig", newline=""
        ) as f:
            flags = coverage.measure(
                f,
                catalog,
                settings.sheet_contexts,
                settings=settings,
                database=ROOT / DATABASE_PATH,
                release="RVU27A",
            ).flags.total
        data.update(flags=flags.flags, levels=flags.levels)
        print(phase, "flag levels", dict(flags.levels))
    return data


def regression(catalog):
    # Qwen columns are archived answers, never model calls.
    models, sheets, targets = report.load_private()
    old = models["matcher"]
    rows, _ = fresh.inputs(local(fresh.REVIEW, fresh.BOOK))
    answers = {}
    fresh.matcher_answers(fresh.expand(rows, sheets), catalog, answers, lambda: None)
    current = fresh.collapse(answers, base_suppression(ROOT, catalog))
    models["matcher"] = current
    scores = report.assess(models, sheets, targets)
    images = ", ".join(map(str, scores["images"])) or "none"
    save("matcher.json", json.dumps(current, sort_keys=True))
    table = scores["table"].replace("Qwen3.5-", "Saved Qwen3.5-")
    content = [
        "# M6b-8 · Development regression check",
        "These 37 notes have informed development. Both model columns are unchanged M6b-7 predictions. Only the matcher and engine ran again.",
        "Note 13 uses EUS. Note 3 combines the intact EUS and ERCP readings before plain-exam suppression. The engine includes absorbed actions and excludes image interpretation. ∅ means an empty set.",
        f"Matcher {scores['hits']['matcher']}/37, excluding note 3 {scores['without']['matcher']}/36. Engine with all three defaults {scores['secondary']}/37.",
        "Image interpretation added by default, unscored · " + images,
        table,
    ]
    for key in ("done", "engine"):
        changed = [i for i in current if current[i][key] != old[i][key]]
        content.append(
            f"Changed {key} predictions since M6b-7 · "
            + (", ".join(sorted(changed, key=int)) or "none")
        )
        print(key, "changes", len(changed))
    print(content[3])
    return content


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=("baseline", "eus", "final"))
    phase = parser.parse_args().phase
    os.umask(0o077)
    catalog = load_catalog(ROOT / "catalog")
    path = local(DEST, "baseline.json")
    if phase == "baseline":
        if path.exists():
            raise FileExistsError("Baseline already recorded.")
        before = snapshot(catalog, phase)
        save(path.name, json.dumps(before, sort_keys=True))
        return
    before = (
        snapshot(catalog, "control")
        if phase == "eus"
        else json.loads(path.read_bytes())
    )
    now = snapshot(catalog, phase)
    changes = differences(
        before["log"], now["log"], before["reviewed"], now["reviewed"]
    )
    print(phase, "changes", {k: len(v) for k, v in changes.items()})
    if phase == "eus":
        changes["eus_rows"] = [i for i in changes["reading"] if i in now["eus"]]
        changes["added"] = {
            str(i): sorted(
                set(now["log"][str(i)]["done"]) - set(before["log"][str(i)]["done"])
            )
            for i in changes["reading"]
        }
        print("EUS changed", len(changes["eus_rows"]), "/", len(now["eus"]))
    save(phase + "-changes.json", json.dumps(changes, indent=2))
    if phase == "eus" and (changes["lost"] or changes["gained"]):
        raise ValueError("EUS borrowing changed a reviewed result.")
    if phase == "final":
        save("final.json", json.dumps(now, sort_keys=True))
        content = regression(catalog)
        content.append("## Full log and reviewed rows")
        content.append(
            f"Reviewed exact matches · {sum(before['reviewed'].values())}/155 before, {sum(now['reviewed'].values())}/155 after. {len(now['eus'])} of {len(now['log'])} log rows start in EUS."
        )
        content.append(
            "Log row numbers start at one after the header. Review Row IDs use the same numbers. Reading covers all four displayed lists."
        )
        for label, items in (
            (
                "EUS fallback alone",
                json.loads(local(DEST, "eus-changes.json").read_bytes()),
            ),
            ("All changes", changes),
        ):
            content.append("### " + label)
            for key, values in items.items():
                if key == "added":
                    for row, actions in values.items():
                        content.append(
                            f"Row {row} · added Done actions · "
                            + (", ".join(actions) or "none")
                        )
                    continue
                title = {
                    "eus_rows": "EUS rows",
                    "gained": "Reviewed wrong to right",
                    "lost": "Reviewed right to wrong",
                }.get(key, key.capitalize())
                content.append(
                    f"{title} ({len(values)}) · "
                    + (", ".join(map(str, values)) or "none")
                )
        save("report.md", "\n\n".join(content))
        if sum(now["reviewed"].values()) < 139 or changes["lost"]:
            raise ValueError("Reviewed reading regression.")


if __name__ == "__main__":
    main()
