"""Local commands for the synthetic benchmark and the private log count."""

import argparse
import csv
import sqlite3
import sys
from collections import Counter
from contextlib import closing
from pathlib import Path
from tempfile import NamedTemporaryFile

from giwrvu.catalog import load_catalog
from giwrvu.extract.benchmark import PROBABILITIES, BenchmarkError, build_notes
from giwrvu.extract.reader import MatcherReader
from giwrvu.refdata.fee_schedule import DATABASE_PATH
from giwrvu.reports.benchmark import action_bases, score
from giwrvu.reports.benchmark_v2 import PILOT_READER
from giwrvu.reports.review_sheet import ReviewError, review_import, review_sheet


def add_bench(commands):
    command = commands.add_parser("bench", help="Benchmark readers on synthetic notes.")
    operations = command.add_subparsers(dest="operation", required=True)
    pilot = operations.add_parser(
        "pilot-v2", help="Reproduce the archived v2 5k pilot."
    )
    pilot.add_argument("--reader", choices=(PILOT_READER,), required=True)
    build = operations.add_parser("build", help="Generate synthetic notes.")
    build.add_argument("--split", choices=("test", "train", "val"), required=True)
    build.add_argument("--n", type=int, default=5000)
    build.add_argument("--seed", type=int, default=7)
    build.add_argument("--out", type=Path, required=True)
    from giwrvu.extract.benchmark_v2 import RATES

    operations.add_parser(
        "freeze-v21", help="Build only the three v2.1 training prefixes."
    )
    freeze = operations.add_parser(
        "freeze", help="Build and hash all benchmark v2 splits in bench/out/v2/."
    )
    freeze.add_argument("--seed", type=int, default=7)
    for command in (build, freeze):
        command.add_argument("--sp-only", choices=("done", "history"), default="done")
        command.add_argument(
            "--keep-exam", action=argparse.BooleanOptionalAction, default=True
        )
    for name, default in RATES.items():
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
    from giwrvu.ml.language import CANDIDATES

    zero = operations.add_parser(
        "zero", help="Run M6b2 Stage A on validation notes only."
    )
    zero.add_argument("--models", nargs="+", choices=tuple(CANDIDATES), required=True)
    zero.add_argument(
        "--max-batch", type=int, help="Reduce batch size on a shared GPU."
    )
    operations.add_parser(
        "diagnose", help="Audit saved Stage A replies offline without generation."
    )
    sweep = operations.add_parser("sweep", help="Resume one offline M6b2 stage.")
    sweep.add_argument(
        "--stage",
        choices=("pilot", "pilot-1k", "B", "B2", "C", "D", "test"),
        required=True,
    )
    sweep.add_argument(
        "--all-5k",
        action="store_true",
        help="With --stage test, include all 5k prompt pairs and the 4-bit control.",
    )
    interim = operations.add_parser(
        "zero-report",
        help="Report validation for Stage A and completed B and B2 runs.",
    )
    interim.add_argument("--out", type=Path, default=Path("bench/out/report-m6b2.md"))
    train = operations.add_parser(
        "train", help="Fit a reader and select it on validation notes."
    )
    train.add_argument("--reader", choices=("tfidf",), required=True)
    train.add_argument(
        "--sizes", nargs="+", type=int, default=[1000, 5000, 20000, 50000]
    )
    train.add_argument("--seed", type=int, default=7)
    scoring = operations.add_parser(
        "score", help="Compare reader actions with synthetic answers."
    )
    scoring.add_argument(
        "--reader",
        choices=(
            "matcher",
            "tfidf",
            "matcher_then_tfidf",
            "matcher_plus_tfidf",
            PILOT_READER,
        ),
        required=True,
    )
    selection = scoring.add_mutually_exclusive_group()
    selection.add_argument(
        "--size", type=int, help="Training size, defaulting to the validation winner."
    )
    selection.add_argument(
        "--all-sizes",
        action="store_true",
        help="Compare all sizes, matcher, fallback and agreement.",
    )
    for command in (build, scoring):
        command.add_argument("--bench-version", choices=(1, 2), type=int, default=2)
    scoring.add_argument("--data", type=Path, required=True)
    scoring.add_argument("--out", type=Path, required=True)
    real = operations.add_parser(
        "real-notes", help="Score the physician-reviewed workbook locally."
    )
    real.add_argument(
        "--before",
        action="store_true",
        help="Use frozen pre-M6b-3 readings and keep NEW labels unreachable.",
    )
    real.add_argument(
        "--saved",
        action="store_true",
        help="Reuse displayed v2 or v2.1 worksheet predictions.",
    )
    real.add_argument("--reader", default="matcher")
    real.add_argument("--input", type=Path)
    agree = operations.add_parser(
        "agree", help="Count log cases with confirmed answers."
    )
    agree.add_argument("--input", type=Path, required=True)
    sheet = operations.add_parser(
        "review-sheet", help="Sample a private physician review sheet."
    )
    sheet.add_argument("--input", type=Path, required=True)
    sheet.add_argument("--out", type=Path, required=True)
    sheet.add_argument("--hard", type=int, default=120)
    sheet.add_argument("--clean", type=int, default=40)
    sheet.add_argument("--seed", type=int, default=7)
    collect = operations.add_parser(
        "review-import", help="Save private review answers by row ID."
    )
    collect.add_argument("--input", type=Path, required=True)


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


def _generate(args, root, catalog, tmp):
    generate = build_notes
    options = {}
    rates = PROBABILITIES
    if args.bench_version == 2:
        from giwrvu.extract.benchmark_v2 import RATES, build_v2

        generate = build_v2
        rates = RATES
        options = {"sp_only": args.sp_only, "keep_exam": args.keep_exam}
    dropped = generate(
        root / "bench",
        catalog,
        tmp,
        split=args.split,
        n=args.n,
        seed=args.seed,
        probabilities={name: getattr(args, name) for name in rates},
        **options,
    )
    return (
        f"Dropped {dropped} sets with missing phrases.\n"
        f"Generated {args.n} {args.split} cases."
    )


def _review(args, root):
    source = root / args.input
    try:
        if args.operation == "review-sheet":
            hard, clean = review_sheet(
                root, source, args.out, args.hard, args.clean, args.seed
            )
            print(f"Hard rows: {hard}\nClean rows: {clean}\nTotal rows: {hard + clean}")
        else:
            counts = review_import(root, source)
            for name in ("right", "wrong", "unsure", "blank"):
                print(f"{name.title()}: {counts[name]}")
        return 0
    except ReviewError as exc:
        print(exc, file=sys.stderr)
    except (OSError, csv.Error, TypeError, ValueError, KeyError):
        print("Check the review files and local settings.", file=sys.stderr)
    return 1


def run_bench(args, root):
    if args.operation in ("review-sheet", "review-import"):
        return _review(args, root)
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
        if args.operation == "real-notes" and args.input is not None:
            from giwrvu.reports.real_notes import _reviewed

            _reviewed(root, args.input)
        archive = root / "bench/v1/catalog"
        legacy = getattr(args, "bench_version", None) == 1 or args.operation in {
            "zero",
            "zero-report",
            "sweep",
            "diagnose",
            "train",
        }
        catalog = load_catalog(
            archive if legacy and archive.is_dir() else root / "catalog"
        )
        if args.operation == "pilot-v2":
            from giwrvu.ml.pilot_v2 import train

            train(root, catalog)
            return 0
        if args.operation == "freeze-v21":
            from giwrvu.extract.benchmark_v21 import freeze_training

            result = freeze_training(root.resolve(), catalog)
            print("Alias rows", dict(result["alias_rows"]))
            for name, info in result["files"].items():
                print(
                    name,
                    info["notes_with_alias"],
                    f"{info['notes_with_alias'] / info['rows']:.2%}",
                    info["sha256"],
                )
            return 0
        if args.operation == "freeze":
            from giwrvu.extract.benchmark_v2 import freeze

            freeze(
                root,
                catalog,
                _bench_path(root, Path("bench/out/v2")),
                args.seed,
                args.sp_only,
                args.keep_exam,
            )
            print(
                "Benchmark v2 splits and SHA-256 manifest written under bench/out/v2/."
            )
            return 0
        if args.operation == "real-notes":
            from giwrvu.reports.real_notes import score_review

            print(
                score_review(
                    root,
                    catalog,
                    args.reader,
                    args.input,
                    before=args.before,
                    use_saved=args.saved,
                )
            )
            return 0
        if args.operation == "sweep":
            from giwrvu.ml.sweep import sweep

            sweep(root, catalog, args.stage, all_5k=args.all_5k)
            return 0
        if args.operation == "diagnose":
            from giwrvu.reports.diagnosis import run_diagnosis

            run_diagnosis(root, catalog)
            return 0
        if args.operation == "zero":
            from giwrvu.ml.stage_a import stage_a

            stage_a(root, catalog, args.models, args.max_batch)
            return 0
        if args.operation == "train":
            from giwrvu.ml.training import train

            train(root, catalog, args.sizes, args.seed)
            return 0
        out = _bench_path(root, args.out)
        if (
            getattr(args, "bench_version", None) == 2
            and out.exists()
            and out.parent == root.resolve() / "bench/out"
            and (
                out.name
                in (
                    "test.jsonl",
                    "val.jsonl",
                    "report-matcher.md",
                    "report-m6b1.md",
                    "report-m6b2.md",
                    "report-m6b2-20k.md",
                )
                or out.name.startswith("train-")
            )
        ):
            raise BenchmarkError(
                "Keep benchmark v1 files. Choose a path inside bench/out/v2/."
            )
        out.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="\n",
            dir=out.parent,
            delete_on_close=False,
        ) as tmp:
            if args.operation == "zero-report":
                from giwrvu.reports.stage_a import validation_report

                tmp.write("**Benchmark v1**\n\n" + validation_report(root, catalog))
                summary = "M6b2 validation report written."
            elif args.operation == "build":
                summary = _generate(args, root, catalog, tmp)
            else:
                data = _bench_path(root, args.data)
                if (
                    args.bench_version == 1
                    and root.resolve() / "bench/out/v2" in data.parents
                ):
                    raise BenchmarkError("Use --bench-version 2 for v2 validation.")
                if data == out:
                    raise BenchmarkError(
                        "Choose a report path separate from the notes."
                    )
                if args.reader == PILOT_READER:
                    if (
                        args.bench_version != 2
                        or args.size is not None
                        or args.all_sizes
                    ):
                        raise BenchmarkError(
                            "The pilot uses one fixed v2 training size."
                        )
                    from giwrvu.ml.pilot_v2 import validate

                    report = validate(root, catalog, data)
                elif args.bench_version == 2:
                    from giwrvu.reports.benchmark_v2 import validate

                    if args.reader != "matcher" or args.size or args.all_sizes:
                        raise BenchmarkError(
                            "Choose the matcher or the v2 pilot for validation."
                        )
                    report = validate(data, catalog)
                elif args.reader == "matcher":
                    if args.size or args.all_sizes:
                        raise BenchmarkError(
                            "Choose tfidf for a training-size comparison."
                        )
                    report = score(
                        data,
                        MatcherReader(catalog),
                        root / "tests/golden/golden_cases.json",
                        bases=action_bases(catalog, root / "bench/action_sets.csv"),
                    )
                else:
                    from giwrvu.ml.evaluation import evaluate

                    report = evaluate(
                        root, catalog, data, args.reader, args.size, args.all_sizes
                    )
                if args.bench_version == 1:
                    tmp.write("**Benchmark v1**\n\n")
                tmp.write(report.markdown())
                summary = report.headline()
            tmp.close()
            Path(tmp.name).replace(out)
        print(summary)
        return 0
    except ModuleNotFoundError as exc:
        print(
            f"Missing {exc.name}. Run uv sync --group ml for learned readers.",
            file=sys.stderr,
        )
    except BenchmarkError as exc:
        print(exc, file=sys.stderr)
    except (OSError, csv.Error, KeyError, ValueError, TypeError):
        print("Check the benchmark inputs, catalog and output path.", file=sys.stderr)
    return 1
