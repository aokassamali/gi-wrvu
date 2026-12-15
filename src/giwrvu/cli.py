"""Look up local fee schedule rows and check cases against practitioner edits."""

import argparse
import re
import sqlite3
import sys
from datetime import date
from pathlib import Path

from giwrvu.engine.check import Line, MissingData, check
from giwrvu.refdata.fee_schedule import (
    DATABASE_PATH,
    MODIFIERS,
    Fee,
    configured_release,
    lookup,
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


def main(argv=None, *, root: Path = PROJECT_ROOT) -> int:
    parser = argparse.ArgumentParser(prog="giwrvu", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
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
    args = parser.parse_args(argv)
    if args.command == "check":
        return run_check(args, root)
    try:
        release = args.release or configured_release(root)
    except (OSError, TypeError, ValueError):
        print("Check private/data/settings.toml or specify --release.", file=sys.stderr)
        return 1
    try:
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
