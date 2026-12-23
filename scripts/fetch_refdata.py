"""Fetch or reuse a quarterly fee schedule or practitioner NCCI release."""

import argparse
import csv
import re
import sqlite3
import sys
from http.client import HTTPException
from pathlib import Path
from zipfile import BadZipFile, ZipFile

from giwrvu.refdata.cms import (
    LISTING,
    MUE_PAGE,
    OPENER,  # noqa: F401 - exposed to offline script callers
    PTP_PAGE,
    find_link,
    page_links,
    practitioner_links,
    save_zip,
    validate_zip,
)
from giwrvu.refdata.fee_schedule import (
    DATABASE_PATH,
    configured_release,
    find_source,
    load_fee_schedule,
)
from giwrvu.refdata.ncci import (
    load_ptp_edits,
    load_unit_limits,
    ncci_sources,
    quarter_for_release,
)
from giwrvu.settings import PROJECT_ROOT

REFDATA = PROJECT_ROOT / "private/refdata"
DATABASE = PROJECT_ROOT / DATABASE_PATH


def download_zip(path, release):
    detail = find_link(LISTING, release)
    url = find_link(detail, release, download=True)
    save_zip(path, url)


def fetch_release(directory: Path, release: str) -> Path:
    if not re.fullmatch(r"RVU[0-9]{2}[A-D]", release):
        raise ValueError("Expected a quarterly release such as RVU27A.")
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{release}.zip"
    if not path.is_file():
        download_zip(path, release)

    destination = directory / release
    validate_zip(path)
    with ZipFile(path) as archive:
        for name in archive.namelist():
            target = (destination / name).resolve()
            if "\\" in name or not target.is_relative_to(destination.resolve()):
                raise ValueError("Unsafe path in ZIP archive.")
        archive.extractall(destination)
    return destination


def fetch_ncci(directory: Path, quarter: str) -> tuple[list[Path], Path]:
    pairs, limits = ncci_sources(directory, quarter)
    problems = []
    for page, label, files in (
        (PTP_PAGE, "Practitioner PTP Edits", pairs),
        (MUE_PAGE, "Practitioner Services MUE Table", [limits]),
    ):
        if all(path.is_file() for path in files):
            continue
        try:
            links = page_links(page)
            # Pair downloads require an explicit decision in the installed app.
            if page == MUE_PAGE:
                save_zip(limits, practitioner_links(page, quarter, links)[0].url)
        except (OSError, HTTPException, ValueError) as exc:
            problems.append(f"Cannot fetch {label}. {exc}")
        missing = [p.name for p in files if not p.is_file()]
        if missing:
            problems.append(
                f"Open {page}\nChoose {label} for {quarter}. Save {', '.join(missing)}."
            )
    if problems:
        print(
            "\n".join(problems)
            + f"\nReview any CMS licence yourself. Save the requested ZIPs in private/refdata/ncci/{quarter}/ "
            "or keep original CMS filenames in private/refdata/. Extracted text and CSV tables "
            "are also supported.",
            file=sys.stderr,
        )
    return pairs, limits


def import_ncci(release):
    quarter = quarter_for_release(release)
    pairs, limits = fetch_ncci(REFDATA, quarter)
    # Each table can be updated independently. Never replace a quarter with a partial pair set.
    complete_pairs = all(path.is_file() for path in pairs)
    if limits.is_file():
        load_unit_limits(limits, DATABASE, quarter)
        print(f"Loaded practitioner unit limits for {quarter}.")
    if complete_pairs:
        load_ptp_edits(pairs, DATABASE, quarter)
        print(f"Loaded practitioner pair edits for {quarter}.")
    if not (complete_pairs and limits.is_file()):
        print(
            f"Rerun uv run python scripts/fetch_refdata.py --ncci --release {release}",
            file=sys.stderr,
        )
        return 1
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release", type=str.upper)
    parser.add_argument(
        "--ncci", action="store_true", help="Get practitioner PTP edits and MUEs."
    )
    args = parser.parse_args(argv)
    try:
        release = args.release or configured_release(PROJECT_ROOT)
    except (OSError, TypeError, ValueError):
        print("Check private/data/settings.toml or specify --release.", file=sys.stderr)
        return 1
    if args.ncci:
        try:
            return import_ncci(release)
        except (OSError, BadZipFile, ValueError, csv.Error, sqlite3.Error) as exc:
            print(f"Cannot load practitioner edits. {exc}", file=sys.stderr)
            return 1
    try:
        folder = fetch_release(REFDATA, release)
    except (OSError, HTTPException, BadZipFile, ValueError) as exc:
        print(
            f"Cannot fetch {release}. {exc}\n"
            f"1. Open {LISTING} and select {release}.\n"
            "2. Under Downloads, review any licence and download the release ZIP.\n"
            f"3. Save it as private/refdata/{release}.zip in this project.\n"
            f"4. Rerun uv run python scripts/fetch_refdata.py --release {release}",
            file=sys.stderr,
        )
        return 1
    try:
        source = find_source(folder, release)
        load_fee_schedule(source, DATABASE, release)
    except (OSError, ValueError, csv.Error, sqlite3.Error) as exc:
        print(f"Cannot load {release}. {exc}", file=sys.stderr)
        return 1
    print(f"Loaded {release} into the local fee schedule.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
