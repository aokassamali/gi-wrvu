"""Build the self-contained GI Log site. Only pinned build inputs may be fetched."""

import argparse
import hashlib
import json
import random
import re
import shutil
import subprocess
import tarfile
import tomllib
from collections import defaultdict
from datetime import timedelta
from http.client import HTTPSConnection
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from giwrvu.contract import save_contract
from giwrvu.demo import (
    DEMO_SITE,
    add_examples,
    examples,
    practice_day,
    practice_settings,
    prepare_examples,
)
from giwrvu.engine.visits import load_visits
from giwrvu.intake import MIGRATION, connect, initialize, intake
from giwrvu.refdata.ncci import load_ptp_edits, load_unit_limits
from giwrvu.review import Review, ReviewError
from giwrvu.settings import PROJECT_ROOT as ROOT

WEB = ROOT / "webdemo"
WEEKS = 35
FIRST_MONDAY = practice_day("SAMPLE") - timedelta(weeks=WEEKS)
RUNTIME_FILES = (
    "pyodide.mjs",
    "pyodide.asm.mjs",
    "pyodide.asm.wasm",
    "python_stdlib.zip",
    "pyodide-lock.json",
)
SITE_FILES = ("index.html", "404.html", "sw.js")
# Keep the build independent of local environments, data and test fixtures.
SOURCES = (
    "pyproject.toml",
    "catalog/*.csv",
    "sample/settings.example.toml",
    "sample/catalog/actions.csv",
    "src/giwrvu/*.py",
    "src/giwrvu/credentials/*.py",
    "src/giwrvu/engine/*.py",
    "src/giwrvu/extract/*.py",
    "src/giwrvu/refdata/*.py",
    "src/giwrvu/migrations/*.sql",
    "src/giwrvu/web/*.py",
    "src/giwrvu/web/howto*.csv",
    "src/giwrvu/web/templates/*.html",
    "src/giwrvu/web/static/*",
    "src/giwrvu/reports/__init__.py",
    "src/giwrvu/reports/hospital*.py",
    "src/giwrvu/reports/month.py",
    "src/giwrvu/reports/summary.py",
    *(
        f"src/giwrvu/desktop/{name}.py"
        for name in (
            "__init__",
            "delivery",
            "launch",
            "messages",
            "sharing",
            "storage",
            "support",
            "updates",
            "usage",
            "web",
        )
    ),
)
OMIT = {
    "bench.py",
    "cli.py",
    "feedback.py",
    "feedback_check.py",
    "recalculation.py",
    "recalculate.py",
    "errors.js",
}


def download(url):
    source = urlsplit(url)
    connection = HTTPSConnection(source.netloc, timeout=60)
    try:
        connection.request("GET", source.path)
        response = connection.getresponse()
        if response.status != 200:
            raise ValueError(f"Download failed (HTTP {response.status}) for {url}")
        return response.read()
    finally:
        connection.close()


def verified(cache, package):
    name = package["file"]
    if Path(name).name != name or urlsplit(package["url"]).scheme != "https":
        raise ValueError("Use a filename and an HTTPS source for each package.")
    path = cache / name
    missing = not path.exists()
    data = download(package["url"]) if missing else path.read_bytes()
    if hashlib.sha256(data).hexdigest() != package["sha256"]:
        raise ValueError(f"SHA-256 mismatch for {name}")
    if missing:
        path.write_bytes(data)
    return path


def runtime(assets, cache, packages):
    cache.mkdir(parents=True, exist_ok=True)
    licences = []
    wheels = []
    native = []
    for package in packages:
        source = verified(cache, package)
        if package["kind"] == "engine":
            name, version = "Pyodide", source.name.removesuffix(".tgz").split("-")[1]
            with tarfile.open(source) as archive:
                for file in RUNTIME_FILES:
                    (assets / file).write_bytes(
                        archive.extractfile("package/" + file).read()
                    )
        else:
            name, version, _ = source.name.split("-", 2)
            name = name.replace("_", "-")
            shutil.copyfile(source, assets / source.name)
            if package["kind"] == "pyodide":
                native.append(name)
            else:
                wheels.append(source.name)
        licences.append(f"{name} {version} · {package['licence']} · {package['url']}")
    python = json.loads((assets / "pyodide-lock.json").read_bytes())["info"]["python"]
    licences.append(
        f"Python {python} · PSF-2.0 · https://github.com/python/cpython/tree/v{python}"
    )
    licences.append(
        "htmx 2.0.8 · Zero-Clause BSD · https://github.com/bigskysoftware/htmx/tree/v2.0.8"
    )
    (assets / "licences.txt").write_text("\n".join(licences) + "\n", encoding="utf-8")
    sizes = {
        p.name: p.stat().st_size
        for p in sorted(assets.iterdir())
        if p.suffix in {".whl", ".wasm", ".zip", ".json"}
    }
    (assets / "runtime.json").write_text(
        json.dumps({"packages": native, "wheels": wheels, "sizes": sizes})
    )


def history(path, site, catalog, settings):
    """Include every sample at least once, including on builds with new rows."""
    rng = random.Random(13)
    days = []
    for week in range(WEEKS + 1):
        if week in (11, 26):
            continue
        # Work every weekday, with extra cases scattered through the week.
        offsets = [*range(5), *rng.choices(range(5), k=rng.randint(5, 11))]
        days.extend(
            FIRST_MONDAY + timedelta(weeks=week, days=d) for d in sorted(offsets)
        )

    rows = examples(ROOT, "history")
    groups = defaultdict(list)
    for row in rows:
        groups[row["context"]].append(row)
    mix = rng.choices(
        ["colon", "egd", "ercp", "eus", "sig"],
        weights=[50, 32, 7, 7, 4],
        k=len(days) - len(rows),
    )
    rows.extend(rng.choice(groups[family]) for family in mix)
    rng.shuffle(rows)
    review = Review(path, catalog, settings)
    for day, row in zip(days, rows, strict=True):
        result = intake(
            row["text"],
            site,
            day,
            row["context"],
            database=path,
            catalog=catalog,
            settings=settings,
        )
        if result.findings or len(result.case_ids) != 1:
            raise ValueError("Each history row must add one practice case.")
        try:
            review.change(result.case_ids[0], "confirm")
        except ReviewError as exc:
            raise ValueError("A history case has an unanswered question.") from exc


def practice_log(path):
    settings = practice_settings(ROOT)
    visits = load_visits(ROOT / "catalog/visits.csv")
    new_log = initialize(path, DEMO_SITE, use_demo_settings=True)
    with connect(path) as db:
        db.executescript(MIGRATION.with_name("001_fee_schedule.sql").read_text())
        site = db.execute("SELECT site_id FROM sites").fetchone()[0]
    load_ptp_edits([ROOT / "sample/ptp_edits.csv"], path, "2099Q1")
    load_unit_limits(ROOT / "sample/unit_limits.csv", path, "2099Q1")
    catalog = prepare_examples(
        path,
        ROOT,
        new_log,
        settings,
        visit_codes=[v.code for group in visits.values() for v in group],
    )
    history(path, site, catalog, settings)
    # Review opens the most recently entered session, even at weekends.
    add_examples(path, site, examples(ROOT, "review"), catalog, settings)
    with connect(path) as db:
        save_contract(
            db,
            settings,
            {
                "start_date": FIRST_MONDAY.isoformat(),
                "length_years": "2",
                "rate_per_wrvu": "60",
                "base_salary": "0",
                # Keep the example just ahead of pace with two paid weeks.
                "yearly_target": "714",
                "call_week_wrvu": "8",
            },
        )
        # No build-time undo history, timestamps or random references in the site.
        db.execute("DELETE FROM corrections")
        db.execute("DELETE FROM feedback_receipts")
        db.commit()
        db.execute("VACUUM")


def application(target, release):
    with TemporaryDirectory() as tmp, ZipFile(target, "w") as archive:

        def put(name, data):
            # ZipInfo's fixed timestamp keeps the archive independent of checkout time.
            archive.writestr(ZipInfo(name), data, compress_type=ZIP_DEFLATED)

        database = Path(tmp) / "demo.sqlite3"
        practice_log(database)
        put(database.name, database.read_bytes())
        put("release.json", json.dumps(release, sort_keys=True))
        for pattern in SOURCES:
            for path in sorted(ROOT.glob(pattern)):
                if path.name in OMIT or path.name.startswith("benchmark"):
                    continue
                if path.resolve() != path:
                    raise ValueError("The demo needs ordinary source files.")
                data = path.read_bytes()
                if path.match("htmx-*.min.js"):
                    # HTMX probes sessionStorage and records the URL even with
                    # historyCacheSize=0. Scope its storage fallback to this script.
                    data = b"{ const sessionStorage = null;\n" + data + b"\n}\n"
                put(path.relative_to(ROOT).as_posix(), data)


def version():
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=ROOT, text=True).strip()

    commit = git("rev-parse", "HEAD")
    tag = git("describe", "--tags", "--always", "--abbrev=0", "--match", "v[0-9]*")
    if not re.fullmatch(r"v\d+\.\d+\.\d+", tag):
        tag = (
            "v"
            + tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]
        )
    return {"version": tag, "commit": commit}


def build(output, cache, packages=None, release=None):
    if packages is None:
        packages = json.loads((WEB / "packages.json").read_bytes())
    release = release or version()
    output.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output) as tmp:
        assets = Path(tmp)
        application(assets / "app.zip", release)
        runtime(assets, cache, packages)
        shutil.copyfile(
            ROOT / "src/giwrvu/web/static/icon-32.png", assets / "icon-32.png"
        )
        for file in ("shell.js", "shell.css", "worker.js"):
            shutil.copyfile(WEB / file, assets / file)
        digest = hashlib.sha256()
        for path in [*sorted(assets.iterdir()), *(WEB / name for name in SITE_FILES)]:
            digest.update(path.name.encode() + b"\0" + path.read_bytes())
        folder = release["version"] + "-" + digest.hexdigest()[:12]
        shutil.copytree(assets, output / folder, dirs_exist_ok=True)
        for file in SITE_FILES:
            content = (
                (WEB / file).read_text(encoding="utf-8").replace("__ASSETS__", folder)
            )
            if file == "sw.js":
                expired = (output / "404.html").read_text(encoding="utf-8")
                content = content.replace('"__EXPIRED__"', json.dumps(expired))
            (output / file).write_text(content, encoding="utf-8")
    for old in output.iterdir():
        if old.name != folder and re.fullmatch(
            r"v\d+\.\d+\.\d+-[0-9a-f]{12}", old.name
        ):
            shutil.rmtree(old)
    return folder


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "dist/web-demo/gi-wrvu")
    parser.add_argument("--cache", type=Path, default=ROOT / "build/web-demo-cache")
    args = parser.parse_args()
    print("Built", args.output / build(args.output, args.cache))
