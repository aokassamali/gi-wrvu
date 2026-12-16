"""Local commands for the synthetic benchmark and the private log count."""

import csv
import sqlite3
import sys
from collections import Counter
from contextlib import closing
from pathlib import Path
from tempfile import NamedTemporaryFile

from giwrvu.catalog import load_catalog
from giwrvu.extract.benchmark import PROBABILITIES, BenchmarkError, build_notes
from giwrvu.refdata.fee_schedule import DATABASE_PATH


def add_bench(commands):
    command = commands.add_parser("bench", help="Benchmark readers on synthetic notes.")
    operations = command.add_subparsers(dest="operation", required=True)
    build = operations.add_parser("build", help="Generate synthetic notes.")
    build.add_argument("--split", choices=("test", "train"), required=True)
    build.add_argument("--n", type=int, default=5000)
    build.add_argument("--seed", type=int, default=7)
    build.add_argument("--out", type=Path, required=True)
    for name, default in PROBABILITIES.items():
        option = name.replace("_", "-")
        build.add_argument(
            f"--{option}",
            f"--p-{option}",
            dest=name,
            type=float,
            default=default,
            metavar="P",
            help=f"Probability from 0 to 1 (default {default}).",
        )
    agree = operations.add_parser(
        "agree", help="Count log cases with confirmed answers."
    )
    agree.add_argument("--input", type=Path, required=True)


def _counts(source, database):
    with source.open(encoding="utf-8-sig", newline="") as file:
        data = csv.DictReader(file, strict=True)
        if not data.fieldnames or "text" not in data.fieldnames:
            raise ValueError
        cases = Counter(
            row["text"] for row in data if row["text"] and row["text"].strip()
        )
    confirmed = 0
    if database.is_file():
        with closing(
            sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)
        ) as db:
            # An answer can account for at most one occurrence of the same text.
            for text, count in db.execute(
                "SELECT raw_text, count(*) FROM cases WHERE status = 'confirmed' GROUP BY raw_text"
            ):
                confirmed += min(cases[text], count)
    return cases.total(), confirmed


def _bench_path(root, path):
    folder = root.resolve() / "bench/out"
    target = (root / path).resolve()
    if folder.resolve() != folder or folder not in target.parents:
        raise BenchmarkError("Choose a file inside bench/out/.")
    return target


def run_bench(args, root):
    if args.operation == "agree":
        try:
            cases, confirmed = _counts(root / args.input, root / DATABASE_PATH)
        except (OSError, csv.Error, ValueError, sqlite3.Error):
            print(
                "Cannot count cases. Check the CSV and local database.", file=sys.stderr
            )
            return 1
        print(f"Cases: {cases}\nConfirmed: {confirmed}")
        return 0
    try:
        out = _bench_path(root, args.out)
        catalog = load_catalog(root / "catalog")
        out.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="\n",
            dir=out.parent,
            delete_on_close=False,
        ) as tmp:
            dropped = build_notes(
                root / "bench",
                catalog,
                tmp,
                split=args.split,
                n=args.n,
                seed=args.seed,
                probabilities={name: getattr(args, name) for name in PROBABILITIES},
            )
            summary = (
                f"Dropped {dropped} sets with missing phrases.\n"
                f"Generated {args.n} {args.split} cases."
            )
            tmp.close()
            Path(tmp.name).replace(out)
        print(summary)
        return 0
    except BenchmarkError as exc:
        print(exc, file=sys.stderr)
    except (OSError, csv.Error, KeyError, ValueError, TypeError):
        print("Check the benchmark inputs, catalog and output path.", file=sys.stderr)
    return 1
