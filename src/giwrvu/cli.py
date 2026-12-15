"""Look up the exact code, modifier and release in the local fee schedule."""

import argparse
import sqlite3
import sys
from pathlib import Path

from giwrvu.refdata.fee_schedule import (
    DATABASE_PATH,
    DEFAULT_RELEASE,
    MODIFIERS,
    Fee,
    lookup,
)
from giwrvu.settings import PROJECT_ROOT, load_settings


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


def main(argv=None, *, root: Path = PROJECT_ROOT) -> int:
    parser = argparse.ArgumentParser(prog="giwrvu", description=__doc__)
    commands = parser.add_subparsers(required=True)
    command = commands.add_parser("lookup", help="Look up a local fee schedule row.")
    command.add_argument("code", type=str.upper, metavar="CODE")
    command.add_argument(
        "--modifier", type=str.upper, choices=MODIFIERS[1:], default=""
    )
    command.add_argument(
        "--release", type=str.upper, help="Defaults to local settings or RVU27A."
    )
    args = parser.parse_args(argv)

    release = args.release or DEFAULT_RELEASE
    if not args.release and (root / "private/data/settings.toml").is_file():
        try:
            release = load_settings(root).fee_schedule_release
        except (OSError, TypeError, ValueError):
            print(
                "Check private/data/settings.toml or specify --release.",
                file=sys.stderr,
            )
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
