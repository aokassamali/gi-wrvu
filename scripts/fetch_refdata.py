"""Fetch or reuse a quarterly fee schedule or practitioner NCCI release."""

import argparse
import csv
import re
import sqlite3
import sys
from html.parser import HTMLParser
from http.client import HTTPException
from pathlib import Path
from shutil import copyfileobj
from tempfile import TemporaryDirectory
from urllib.parse import urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, build_opener
from zipfile import BadZipFile, ZipFile, is_zipfile

from giwrvu.refdata.fee_schedule import (
    DATABASE_PATH,
    configured_release,
    find_source,
    load_fee_schedule,
)
from giwrvu.refdata.ncci import ncci_archives, quarter_for_release
from giwrvu.settings import PROJECT_ROOT

LISTING = "https://www.cms.gov/medicare/payment/fee-schedules/physician/pfs-relative-value-files"
NCCI = "https://www.cms.gov/medicare/coding-billing/national-correct-coding-initiative-ncci-edits"
PTP_PAGE = NCCI + "/medicare-ncci-procedure-procedure-ptp-edits"
MUE_PAGE = NCCI + "/medicare-ncci-medically-unlikely-edits-mues"
REFDATA = PROJECT_ROOT / "private/refdata"
DATABASE = PROJECT_ROOT / DATABASE_PATH


def cms_url(url):
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.netloc.lower() not in {
        "www.cms.gov",
        "cms.gov",
    }:
        raise ValueError("Expected an HTTPS link on cms.gov.")
    return url


class CmsRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return super().redirect_request(req, fp, code, msg, headers, cms_url(newurl))


OPENER = build_opener(CmsRedirects())


class Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []
        self.href = None

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self.href = dict(attrs).get("href")
            self.label = ""

    def handle_data(self, data):
        if self.href:
            self.label += data

    def handle_endtag(self, tag):
        if tag == "a" and self.href:
            self.links.append((self.label.strip().upper(), self.href))
            self.href = None


def page_links(page):
    with OPENER.open(cms_url(page), timeout=30) as response:
        html = response.read().decode("utf-8", errors="replace")
    if re.search(r"licen[cs]e agreement|I accept|I agree", html, re.IGNORECASE):
        raise ValueError("CMS requires a manual licence review.")
    parser = Links()
    parser.feed(html)
    return parser.links


def find_link(page, release, *, download=False):
    for label, href in page_links(page):
        if download:
            if not re.match(rf"^{release}\b", label) or not urlsplit(
                href
            ).path.lower().endswith(".zip"):
                continue
        elif label != release:
            continue
        return cms_url(urljoin(page, href))
    raise ValueError(f"No direct CMS link found for {release}.")


def download_zip(path, release):
    detail = find_link(LISTING, release)
    url = find_link(detail, release, download=True)
    save_zip(path, url)


def save_zip(path, url):
    path.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=path.parent) as temp:
        pending = Path(temp) / "download.zip"
        with (
            OPENER.open(cms_url(url), timeout=60) as response,
            pending.open("wb") as out,
        ):
            copyfileobj(response, out)
        if not is_zipfile(pending):
            raise ValueError("CMS did not return a ZIP archive.")
        pending.rename(path)


def fetch_release(directory: Path, release: str) -> Path:
    if not re.fullmatch(r"RVU[0-9]{2}[A-D]", release):
        raise ValueError("Expected a quarterly release such as RVU27A.")
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{release}.zip"
    if not path.is_file():
        download_zip(path, release)

    destination = directory / release
    with ZipFile(path) as archive:
        for name in archive.namelist():
            target = (destination / name).resolve()
            if "\\" in name or not target.is_relative_to(destination.resolve()):
                raise ValueError("Unsafe path in ZIP archive.")
        archive.extractall(destination)
    return destination


def fetch_ncci(directory: Path, quarter: str) -> tuple[list[Path], Path]:
    pairs, limits = ncci_archives(directory, quarter)
    marker = f"q{quarter[-1]}-{quarter[:4]}"
    problems = []
    for page, label, files in (
        (PTP_PAGE, "Practitioner PTP Edits", pairs),
        (MUE_PAGE, "Practitioner Services MUE Table", [limits]),
    ):
        if all(path.is_file() for path in files):
            continue
        try:
            for title, href in page_links(page):
                if not title.startswith(label.upper()):
                    continue
                # Never follow a licence link or extract a download URL from it.
                url = urljoin(page, href)
                path = urlsplit(url).path.lower()
                if (
                    marker not in path
                    or not path.endswith(".zip")
                    or "/license/" in path
                ):
                    continue
                if page == PTP_PAGE:
                    part = re.search(r"-f([1-4])\.zip$", path)
                    if not part:
                        continue
                    target = pairs[int(part[1]) - 1]
                else:
                    target = limits
                if not target.exists():
                    save_zip(target, url)
        except (OSError, HTTPException, ValueError) as exc:
            problems.append(f"Cannot fetch {label}. {exc}")
        missing = [p.name for p in files if not p.is_file()]
        if missing:
            problems.append(
                f"Open {page}\nChoose {label} for {quarter}. Save {', '.join(missing)}."
            )
    if problems:
        raise ValueError(
            "\n".join(problems)
            + f"\nReview any CMS licence yourself. Save the full ZIPs in private/refdata/ncci/{quarter}/ "
            "or keep their original CMS names in private/refdata/."
        )
    return pairs, limits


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
            quarter = quarter_for_release(release)
            fetch_ncci(REFDATA, quarter)
        except ValueError as exc:
            print(
                f"{exc}\nRerun uv run python scripts/fetch_refdata.py --ncci --release {release}",
                file=sys.stderr,
            )
            return 1
        print(f"Downloaded practitioner NCCI data for {quarter}.")
        return 0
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
