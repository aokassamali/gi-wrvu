"""Review GI coding suggestions, practitioner edits and work RVUs locally."""

import argparse
import csv
import json
import re
import sqlite3
import sys
from dataclasses import asdict
from datetime import date
from pathlib import Path
from zipfile import BadZipFile

from giwrvu.bench import add_bench, run_bench
from giwrvu.catalog import CONTEXTS, CatalogError, load_catalog
from giwrvu.engine.check import Line, MissingData, check
from giwrvu.engine.coding import code_match
from giwrvu.engine.models import CodedCase
from giwrvu.engine.value import MODES, CaseValue, value
from giwrvu.extract.matcher import Matcher
from giwrvu.preferences import saved_coding_defaults
from giwrvu.refdata.fee_schedule import (
    DATABASE_PATH,
    MODIFIERS,
    VISIT_MODIFIERS,
    Fee,
    configured_pricing,
    configured_release,
    lookup,
    release_loaded,
)
from giwrvu.refdata.ncci import quarter_for_release
from giwrvu.reports.coverage import write_coverage
from giwrvu.reports.flags import database_flags
from giwrvu.settings import PROJECT_ROOT, CodingSettings, load_settings


def print_fee(fee: Fee) -> None:
    print(f"Release: {fee.release}")
    print(f"Code: {fee.code}")
    print(f"Modifier: {fee.modifier or '-'}")
    print(f"Status: {fee.status}")
    if fee.has_value:
        for label, amount in (
            ("Work", fee.work_rvu),
            ("Facility practice expense", fee.pe_fac),
            ("Non-facility practice expense", fee.pe_nonfac),
            ("Malpractice", fee.mp),
        ):
            print(f"{label} RVU: {amount if amount is not None else '-'}")
    else:
        print("no value in fee schedule")
    print(f"Global period: {fee.global_period or '-'}")
    print(f"Multiple procedure indicator: {fee.mult_proc or '-'}")
    print(f"Endoscopic base code: {fee.endo_base or '-'}")


def print_value(case: CaseValue) -> None:
    print(f"Credit mode: {case.mode}")
    print("Work RVUs by line")
    for number, result in enumerate(case.lines, 1):
        line = result.line
        label = ":".join((line.code, *line.modifiers))
        full = result.full if result.full is not None else "-"
        credited = result.credited if result.credited is not None else "-"
        print(
            f"{number}. {label} x{line.units} ({result.release})  full {full}  credited {credited}"
        )
        for reason in result.reasons:
            print(f"   [{reason.code}] {reason.message}")
    print(
        f"Full total: {case.full_total if case.full_total is not None else 'incomplete'}"
    )
    print(
        f"Credited total: {case.credited_total if case.credited_total is not None else 'incomplete'}"
    )


def print_code(case: CodedCase, context: str | None) -> None:
    print(f"Context: {context or 'unknown'}    Review: {case.level}")
    for title, names in case.reading.items():
        print(f"{title}: {', '.join(names) or '—'}")
    print("Actions")
    for action in case.actions:
        span = f"[{action.span[0]}:{action.span[1]}]" if action.span else "[inferred]"
        attrs = " ".join(f"{key}={val}" for key, val in action.attrs.items())
        flags = " ".join(action.flags)
        source = action.context or action.origin
        print(f"  {span} {source} {action.action_id} {attrs} {flags}".rstrip())
        for marker in action.markers:
            print(f"    [{marker.span[0]}:{marker.span[1]}] {marker.text}")
        for size in action.size_notes:
            print(f"    Size [{size.span[0]}:{size.span[1]}] {size.text}")
    if case.size_notes:
        print("Case sizes")
        for size in case.size_notes:
            print(f"  [{size.span[0]}:{size.span[1]}] {size.text}")
    if case.history:
        print("History")
        for past in case.history:
            ids = f" ({', '.join(past.action_ids)})" if past.action_ids else ""
            print(f"  [{past.span[0]}:{past.span[1]}] {past.text}{ids}")
    for title, gaps in (
        ("Unmapped", case.unmapped),
        ("Extra", case.extra),
        ("Not coded", case.not_coded),
    ):
        print(title)
        for gap in gaps:
            print(f"  [{gap.span[0]}:{gap.span[1]}] {gap.text}")
    print("Absorbed")
    for item in case.absorbed:
        print(
            f"  {item.action_id} by {item.by} [{item.reason.key}] {item.reason.message}"
        )
    print("Provisional lines")
    for line in case.lines:
        code = ":".join([line.code, *line.modifiers])
        comparison = f"  comparator {line.comparator}" if line.comparator else ""
        print(f"  {code} x{line.units}  {line.level}{comparison}")
        for reason in line.reasons:
            print(f"    [{reason.key}] {reason.message}")
    for reason in case.reasons:
        source = f"{reason.action_id} " if reason.action_id else ""
        print(f"  {source}[{reason.key}] {reason.message}")
    if case.valuation:
        print_value(case.valuation)


def run_code(args, root, catalog):
    settings = CodingSettings()
    release, mode = configured_pricing(root)
    if (root / "private/data/settings.toml").is_file():
        settings = load_settings(root)
    settings = saved_coding_defaults(root / DATABASE_PATH, settings)
    matched = Matcher(catalog).match(args.text, args.context)
    case = code_match(
        matched,
        catalog,
        settings,
        database=root / DATABASE_PATH,
        release=release,
        mode=mode,
    )
    if args.json:
        data = asdict(case)
        data.update(
            context=matched.context, release=release, level=case.level, flags=case.flags
        )
        for past in data["history"]:
            past["class"] = "history"
        for output, action in zip(data["actions"], case.actions, strict=True):
            output["flags"] = action.flags
            del output["extra_flags"], output["cleared_flags"]
        for output, line in zip(data["lines"], case.lines, strict=True):
            output.update(level=line.level, flags=line.flags)
        if case.valuation:
            data["valuation"]["credited_total"] = case.valuation.credited_total
        print(json.dumps(data, default=str, ensure_ascii=False))
    else:
        print_code(case, matched.context)


def parse_line(value: str) -> Line:
    match = re.fullmatch(
        r"([A-Z0-9]{5})(?::([A-Z0-9]{2}))?(?:X([1-9][0-9]*))?", value.upper()
    )
    if not match:
        raise argparse.ArgumentTypeError(
            "Use CODE[:MOD][xUNITS] with positive whole units."
        )
    code, modifier, units = match.groups()
    return Line(code, (modifier,) if modifier else (), int(units or 1))


def parse_day(value: str) -> date:
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        raise argparse.ArgumentTypeError("Use YYYY-MM-DD for the service date.")
    return date.fromisoformat(value)


def run_check(args, root):
    day = args.date
    if day is None:
        try:
            release = configured_release(root)
            quarter = quarter_for_release(release)
            day = date(int(quarter[:4]), 3 * int(quarter[-1]) - 2, 1)
        except (OSError, TypeError, ValueError):
            print(
                "Check fee_schedule_release in local settings or supply --date.",
                file=sys.stderr,
            )
            return 1
    else:
        release = f"RVU{day:%y}{'ABCD'[(day.month - 1) // 3]}"
    try:
        findings = check(args.lines, day, database=root / DATABASE_PATH)
    except MissingData as exc:
        print(
            f"{exc} Run uv run python scripts/fetch_refdata.py --ncci --release {release}",
            file=sys.stderr,
        )
        return 1
    print(f"Practitioner NCCI checks for {day.isoformat()}")
    for finding in findings:
        print(f"[{finding.reason}] {finding.message}")
    if not findings:
        print("No published unit limit was exceeded.")
    return 0


def catalog_check(catalog, database, release):
    rows = sum(map(len, catalog.actions.values()))
    print(f"Catalog valid. {rows} action rows and {len(catalog.aliases)} aliases.")
    if not release_loaded(database, release):
        print(f"Fee schedule {release} not loaded. Price checks skipped.")
        return
    missing, unpriced = catalog.fee_findings(database, release)
    print(f"{release} codes not found: {', '.join(missing) or 'none'}")
    print(f"No value outside the unlisted family: {', '.join(unpriced) or 'none'}")


def main(argv=None, *, root: Path = PROJECT_ROOT) -> int:
    parser = argparse.ArgumentParser(prog="giwrvu", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    add_bench(commands)
    feedback = commands.add_parser(
        "feedback", help="Manage private feedback on Asad's machine."
    )
    feedback.set_defaults(show_case=False)
    tasks = feedback.add_subparsers(dest="task", required=True)
    tasks.add_parser("keygen")
    tasks.add_parser("pull")
    tasks.add_parser(
        "check",
        help="Pull feedback and send a counts-only Windows notification if needed.",
    )
    tasks.add_parser(
        "usage", help="Summarize received usage without showing individual events."
    )
    messages = tasks.add_parser(
        "messages", help="Read local feedback in a private terminal."
    )
    messages.add_argument(
        "--case", dest="show_case", action="store_true", help="Show attached cases."
    )
    preview = commands.add_parser(
        "preview-mac",
        help="Try the installed Mac screens with temporary, made-up data.",
    )
    preview.add_argument("--port", type=int, default=8011)
    demo = commands.add_parser("demo-seed", help="Seed a separate local review demo.")
    demo.add_argument("--db", type=Path, required=True, metavar="PATH")
    flags = commands.add_parser("flags", help="Count flags in a saved case log.")
    flags.add_argument("--db", type=Path, required=True, metavar="PATH")
    export = commands.add_parser(
        "export-labels", help="Export confirmed local reading labels."
    )
    export.add_argument("--db", type=Path, default=root / DATABASE_PATH)
    export.add_argument("--out", type=Path, required=True, help="A new local CSV file")
    server = commands.add_parser("serve", help="Open the local tracker on 127.0.0.1.")
    server.add_argument("--db", type=Path, default=root / DATABASE_PATH, metavar="PATH")
    server.add_argument("--port", type=int, default=8000)
    catalog = commands.add_parser("catalog", help="Validate the action catalog.")
    catalog.add_subparsers(dest="operation", required=True).add_parser("check")
    coding = commands.add_parser("code", help="Suggest provisional lines for one case.")
    coding.add_argument("text", metavar="TEXT")
    coding.add_argument("--context", choices=CONTEXTS)
    coding.add_argument("--json", action="store_true", help="Print structured results.")
    coverage = commands.add_parser(
        "coverage", help="Measure matcher coverage on a local CSV."
    )
    coverage.add_argument("--input", type=Path, required=True, metavar="PATH")
    coverage.add_argument("--out", type=Path, required=True, metavar="PATH")
    coverage.add_argument(
        "--release",
        type=str.upper,
        help="Override the newest loaded non-sample release.",
    )
    command = commands.add_parser("lookup", help="Look up a local fee schedule row.")
    command.add_argument("code", type=str.upper, metavar="CODE")
    command.add_argument(
        "--modifier",
        type=str.upper,
        choices=MODIFIERS[1:] + VISIT_MODIFIERS,
        default="",
    )
    command.add_argument(
        "--release", type=str.upper, help="Defaults to local settings or RVU27A."
    )
    checks = commands.add_parser("check", help="Check code pairs and line units.")
    checks.add_argument(
        "lines", nargs="+", type=parse_line, metavar="CODE[:MOD][xUNITS]"
    )
    checks.add_argument(
        "--date",
        type=parse_day,
        metavar="YYYY-MM-DD",
        help="Defaults to the first day of the configured fee schedule quarter.",
    )
    pricing = commands.add_parser("value", help="Calculate work RVUs for a coded case.")
    pricing.add_argument(
        "lines", nargs="+", type=parse_line, metavar="CODE[:MOD][xUNITS]"
    )
    pricing.add_argument(
        "--mode", choices=MODES, help="Defaults to the configured credit mode or full."
    )
    pricing.add_argument(
        "--release", type=str.upper, help="Defaults to local settings or RVU27A."
    )
    args = parser.parse_args(argv)
    if args.command == "preview-mac":
        from giwrvu.desktop.preview import serve

        serve(args.port)
        return 0
    if args.command == "feedback":
        from giwrvu.feedback import command

        return command(root, args.task, show_case=args.show_case)
    if args.command == "bench":
        return run_bench(args, root)
    if args.command == "export-labels":
        from giwrvu.intake import connect
        from giwrvu.labels import export

        try:
            path = args.out.expanduser().resolve()
            if path.suffix.lower() != ".csv" or (
                path.is_relative_to(root.resolve())
                and not path.is_relative_to((root / "private").resolve())
            ):
                raise ValueError
            with connect(args.db, read_only=True) as db:
                counts, rejected = export(db, path)
        except (ValueError, OSError, sqlite3.Error):
            print(
                "Choose a local log and a new CSV under private/ or outside the repository.",
                file=sys.stderr,
            )
            return 1
        print(
            f"Exported {counts['exported']}. Left out {counts['draft']} drafts, "
            f"{counts['review_later']} parked and {counts['legacy']} without saved readings."
        )
        if rejected:
            print("Identifier scan refused case IDs", ", ".join(map(str, rejected)))
        return 0
    if args.command == "flags":
        try:
            print(database_flags(args.db).markdown(), end="")
        except (sqlite3.Error, OSError, ValueError, KeyError, TypeError):
            print("Cannot read flags. Choose a local case database.", file=sys.stderr)
            return 1
        return 0
    if args.command == "serve":
        from giwrvu.web.app import serve

        try:
            serve(args.db, root=root, port=args.port)
        except (OSError, ValueError, sqlite3.Error):
            print("Check the local database, settings and catalog.", file=sys.stderr)
            return 1
        return 0
    if args.command == "demo-seed":
        from giwrvu.demo import seed

        try:
            count, release = seed(args.db, root)
        except (OSError, ValueError, BadZipFile, csv.Error, sqlite3.Error) as exc:
            print(f"Cannot prepare demo. {exc}", file=sys.stderr)
            return 1
        print(f"Demo ready with {count} cases ({release}).")
        return 0
    if args.command in ("catalog", "code", "coverage"):
        try:
            table = load_catalog(root / "catalog")
            if args.command == "code":
                run_code(args, root, table)
            elif args.command == "coverage":
                settings = None
                if (root / "private/data/settings.toml").is_file() or (
                    root / "sample/settings.example.toml"
                ).is_file():
                    settings = load_settings(root)
                report = write_coverage(
                    table,
                    args.input,
                    args.out,
                    root / "private",
                    settings.sheet_contexts if settings else None,
                    settings=settings,
                    database=root / DATABASE_PATH,
                    release=args.release,
                )
                print(report.release_message)
                counts = report.total
                print(f"Cases: {counts.cases}")
                print(f"With an explicit coded action: {counts.explicit}")
                print(f"With a coded action including implied ones: {counts.coded}")
                print(f"No unmapped text: {counts.no_unmapped}")
                print(f"Fully mapped: {counts.fully_mapped}")
                print(f"With check:history_mention: {counts.history_mentions}")
            else:
                catalog_check(table, root / DATABASE_PATH, configured_release(root))
        except CatalogError as exc:
            print(exc, file=sys.stderr)
            return 1
        except (OSError, ValueError, TypeError, csv.Error, sqlite3.Error):
            if args.command == "coverage":
                print(
                    "Cannot generate coverage. Check the catalog and CSV columns "
                    "(sheet, year, text) and choose a separate output in private/reports/.",
                    file=sys.stderr,
                )
                return 1
            print("Cannot read the catalog, settings or fee schedule.", file=sys.stderr)
            return 1
        return 0
    if args.command == "check":
        return run_check(args, root)
    try:
        if args.command == "value" and not (args.release and args.mode):
            release, mode = configured_pricing(root)
            release = args.release or release
            args.mode = args.mode or mode
        else:
            release = args.release or configured_release(root)
    except (OSError, TypeError, ValueError, sqlite3.Error):
        print(
            "Check the local release and credit mode settings.",
            file=sys.stderr,
        )
        return 1
    try:
        if args.command == "value":
            case = value(args.lines, release, args.mode, database=root / DATABASE_PATH)
            print_value(case)
            return 0
        fee = lookup(root / DATABASE_PATH, release, args.code, args.modifier)
    except sqlite3.Error:
        print(
            "Cannot read the fee schedule. Load it with "
            f"uv run python scripts/fetch_refdata.py --release {release}",
            file=sys.stderr,
        )
        return 1
    if fee is None:
        print("No matching row for this code, modifier and release.", file=sys.stderr)
        return 1
    print_fee(fee)
    return 0
