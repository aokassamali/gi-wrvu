"""Look up fee schedule rows, check practitioner edits and value coded cases."""

import argparse
import csv
import re
import sqlite3
import sys
from datetime import date
from pathlib import Path

from giwrvu.catalog import CatalogError, load_catalog
from giwrvu.engine.check import Line, MissingData, check
from giwrvu.engine.value import MODES, CaseValue, value
from giwrvu.refdata.fee_schedule import (
    DATABASE_PATH,
    MODIFIERS,
    Fee,
    configured_pricing,
    configured_release,
    lookup,
    release_loaded,
)
from giwrvu.refdata.ncci import quarter_for_release
from giwrvu.settings import PROJECT_ROOT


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
    catalog = commands.add_parser("catalog", help="Validate the action catalog.")
    catalog.add_subparsers(dest="operation", required=True).add_parser("check")
    command = commands.add_parser("lookup", help="Look up a local fee schedule row.")
    command.add_argument("code", type=str.upper, metavar="CODE")
    command.add_argument(
        "--modifier", type=str.upper, choices=MODIFIERS[1:], default=""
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
    if args.command == "catalog":
        try:
            catalog_check(
                load_catalog(root / "catalog"),
                root / DATABASE_PATH,
                configured_release(root),
            )
        except CatalogError as exc:
            print(exc, file=sys.stderr)
            return 1
        except (OSError, ValueError, TypeError, csv.Error, sqlite3.Error):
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
    except (OSError, TypeError, ValueError):
        print(
            "Check the release and credit mode in private/data/settings.toml.",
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
