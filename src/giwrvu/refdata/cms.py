"""Discover published CMS links. No credentials, cookies, browser content or local data."""

import hashlib
import re
import stat
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import parse_qs, urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener
from zipfile import BadZipFile, ZipFile

LISTING = "https://www.cms.gov/medicare/payment/fee-schedules/physician/pfs-relative-value-files"
NCCI = "https://www.cms.gov/medicare/coding-billing/national-correct-coding-initiative-ncci-edits"
PTP_PAGE = NCCI + "/medicare-ncci-procedure-procedure-ptp-edits"
MUE_PAGE = NCCI + "/medicare-ncci-medically-unlikely-edits-mues"
LICENCE = "https://www.cms.gov/license/ama"
MAX_PAGE = 5 * 1024**2
MAX_ARCHIVE = 100 * 1024**2
MAX_EXPANDED = 512 * 1024**2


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
        source = urlsplit(req.full_url).path.lower()
        target = urlsplit(cms_url(newurl)).path.lower()
        if (target.endswith(".zip") and not source.endswith(".zip")) or (
            "ccipra" in target and "ccipra" not in source
        ):
            raise ValueError("Unexpected CMS download redirect.")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


OPENER = build_opener(ProxyHandler({}), CmsRedirects())
OPENER.addheaders = [("User-agent", "GI-Log")]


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


def _size(response, limit):
    cms_url(getattr(response, "url", LISTING))
    if getattr(response, "status", 200) != 200:
        raise ValueError("Unexpected CMS response.")
    raw = getattr(response, "headers", {}).get("Content-Length")
    if raw is not None and not 0 < int(raw) <= limit:
        raise ValueError("Unexpected CMS file size.")
    return int(raw) if raw is not None else None


def page_text(url):
    with OPENER.open(cms_url(url), timeout=30) as response:
        size = _size(response, MAX_PAGE)
        data = response.read(MAX_PAGE + 1)
        if len(data) > MAX_PAGE or (size is not None and len(data) != size):
            raise ValueError("Incomplete or oversized CMS page.")
        return data.decode("utf-8-sig")


class LicenceText(HTMLParser):
    """Collect only visible paragraphs in the page's main content."""

    def __init__(self):
        super().__init__()
        self.main = None
        self.depth = 0
        self.skip = []
        self.chunks = []

    def handle_starttag(self, tag, attrs):
        role = dict(attrs).get("role")
        if tag in (
            "nav",
            "script",
            "style",
            "noscript",
            "footer",
            "aside",
            "template",
            "form",
        ) or role in ("navigation", "contentinfo"):
            self.skip.append(tag)
        if not self.main and not self.skip and (tag == "main" or role == "main"):
            self.main = tag
        if self.main == tag:
            self.depth += 1
        if (
            self.main
            and not self.skip
            and tag in ("p", "br", "div", "li", "h1", "h2", "h3", "section")
        ):
            self.chunks.append("\n")

    def handle_endtag(self, tag):
        if self.skip and self.skip[-1] == tag:
            self.skip.pop()
        if tag == self.main:
            self.depth -= 1
            if self.depth == 0:
                self.main = None

    def handle_data(self, data):
        if self.main and not self.skip:
            self.chunks.append(data)


def licence():
    parser = LicenceText()
    parser.feed(page_text(LICENCE))
    body = "\n".join(
        " ".join(s.split()) for s in "".join(parser.chunks).splitlines() if s.strip()
    )
    start = re.search(
        r"Licen[cs]e\s+for\s+Use\s+of\s+Current\s+Procedural\s+Terminology",
        body,
        re.IGNORECASE,
    )
    if not start or not body[start.end() :].strip():
        raise ValueError("Cannot identify the CMS licence.")
    body = body[start.start() :]
    return body, hashlib.sha256(" ".join(body.split()).encode()).hexdigest()


def page_links(page):
    html = page_text(page)
    if re.search(r"licen[cs]e agreement|I accept|I agree", html, re.IGNORECASE):
        raise ValueError("CMS requires a manual licence review.")
    parser = Links()
    parser.feed(html)
    return parser.links


class NotListed(ValueError):
    """An absent quarter is different from ambiguous or conflicting files."""


def find_link(page, release, *, download=False, links=None):
    found = set()
    for label, href in page_links(page) if links is None else links:
        path = urlsplit(href).path.lower()
        if download:
            if not path.endswith(".zip") or "/license/" in path or "ccipra" in path:
                continue
            name = Path(path).name
            if not re.match(rf"^{release}\b", label) and not name.startswith(
                release.lower()
            ):
                continue
            if re.match(r"rvu\d\d[a-d]", name) and not name.startswith(release.lower()):
                raise ValueError("Conflicting fee schedule name.")
        elif path.endswith(".zip") or (
            label != release and path.rstrip("/").split("/")[-1] != release.lower()
        ):
            continue
        found.add(cms_url(urljoin(page, href)))
    if not found and not download:
        raise NotListed("Fee release not listed.")
    if len(found) != 1:
        raise ValueError(f"Expected one CMS link for {release}.")
    return found.pop()


def release_for(quarter):
    if not re.fullmatch(r"20\d{2}Q[1-4]", quarter):
        raise ValueError("Invalid quarter.")
    return "RVU" + quarter[2:4] + "ABCD"[int(quarter[-1]) - 1]


def practitioner(name):
    """Return the quarter, version and part (zero for limits) of a full table."""
    match = re.fullmatch(
        r"medicare-ncci-(?:q([1-4])-(20\d\d)|(20\d\d)q([1-4]))-practitioner-"
        r"(?:ptp-edits-ccipra-(v\d+r\d+)-f([1-4])|services-mue-table(?:-r\d+)?)\.zip",
        name.lower(),
    )
    if match:
        return (
            f"{match[2] or match[3]}Q{match[1] or match[4]}",
            match[5],
            int(match[6] or 0),
        )


@dataclass(frozen=True)
class File:
    url: str
    manual: str

    @property
    def name(self):
        return Path(urlsplit(self.url).path).name


def practitioner_links(page, quarter, links):
    parts = {}
    versions = set()
    for label, href in links:
        if re.search(
            r"HOSPITAL|ADDITIONS|DELETIONS|QUARTERLY CHANGES|QUARTERLY REVISIONS", label
        ):
            continue
        manual = urljoin(page, href)
        parts_url = urlsplit(manual)
        url = manual
        if parts_url.path == "/license/ama" and page == PTP_PAGE:
            target = parse_qs(parts_url.query).get("file", [])
            if len(target) != 1:
                continue
            url = urljoin(page, target[0])
        path = urlsplit(url).path
        parsed = practitioner(Path(path).name)
        if not parsed or parsed[0] != quarter or not path.startswith("/files/zip/"):
            continue
        if (
            parsed[1]
            and (listed := re.search(r"\bV\d+R\d+\b", label))
            and listed[0].lower() != parsed[1]
        ):
            raise ValueError("Conflicting practitioner version.")
        _, version, part = parsed
        if bool(part) != (page == PTP_PAGE):
            continue
        versions.add(version)
        file = File(cms_url(url), cms_url(manual))
        if part in parts and parts[part] != file:
            raise ValueError("Ambiguous practitioner files.")
        parts[part] = file
    required = [1, 2, 3, 4] if page == PTP_PAGE else [0]
    if not parts:
        raise NotListed("Practitioner files not listed.")
    if len(versions) != 1 or sorted(parts) != required:
        raise ValueError("Incomplete or mixed practitioner files.")
    return [parts[k] for k in required]


def unit_table_replaced(current, following, links):
    """Only infer a rollover from a valid successor on the same listing."""
    try:
        practitioner_links(MUE_PAGE, current, links)
    except NotListed:
        try:
            practitioner_links(MUE_PAGE, following, links)
        except ValueError:
            return False
        return True
    except ValueError:
        pass
    return False


def discover(quarter, listings=None):
    release = release_for(quarter)
    if listings is None:
        listings = {page: page_links(page) for page in (LISTING, PTP_PAGE, MUE_PAGE)}
    detail = find_link(LISTING, release, links=listings[LISTING])
    fee = find_link(detail, release, download=True)
    return [
        File(fee, fee),
        *practitioner_links(PTP_PAGE, quarter, listings[PTP_PAGE]),
        *practitioner_links(MUE_PAGE, quarter, listings[MUE_PAGE]),
    ]


def validate_zip(path):
    if path.stat().st_size > MAX_ARCHIVE:
        raise ValueError("Oversized ZIP.")
    with ZipFile(path) as archive:
        total = 0
        names = set()
        for item in archive.infolist():
            name = item.orig_filename
            total += item.file_size
            if (
                not name
                or name.startswith("/")
                or "\\" in name
                or ":" in name
                or "\0" in name
                or any(part in ("", ".", "..") for part in name.rstrip("/").split("/"))
                or stat.S_ISLNK(item.external_attr >> 16)
                or name.casefold() in names
                or item.flag_bits & 1
                or item.file_size > 200 * item.compress_size
                or total > MAX_EXPANDED
                or len(names) >= 1000
            ):
                raise ValueError("Unsafe ZIP archive.")
            names.add(name.casefold())
        if not names or archive.testzip():
            raise ValueError("Damaged ZIP archive.")


def metadata(url):
    with OPENER.open(Request(cms_url(url), method="HEAD"), timeout=30) as response:
        size = _size(response, MAX_ARCHIVE)
        return {
            "url": url,
            "size": size,
            "modified": response.headers.get("Last-Modified"),
        }


def save_zip(path, url, expected=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=path.parent) as temp:
        pending = Path(temp) / "download.zip"
        digest = hashlib.sha256()
        with (
            OPENER.open(cms_url(url), timeout=60) as response,
            pending.open("wb") as out,
        ):
            size = _size(response, MAX_ARCHIVE)
            while chunk := response.read(256 * 1024):
                if out.tell() + len(chunk) > MAX_ARCHIVE:
                    raise ValueError("Oversized CMS archive.")
                out.write(chunk)
                digest.update(chunk)
            if any(n is not None and n != out.tell() for n in (size, expected)):
                raise ValueError("Incomplete CMS archive.")
        try:
            validate_zip(pending)
        except BadZipFile as exc:
            raise ValueError("CMS did not return a ZIP archive.") from exc
        pending.replace(path)
        return digest.hexdigest()
