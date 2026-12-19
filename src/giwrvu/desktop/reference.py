"""Load locally supplied Medicare tables without an app network request."""

import shutil
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from giwrvu.refdata.fee_schedule import DEFAULT_RELEASE, find_source, load_fee_schedule
from giwrvu.refdata.ncci import (
    PTP_VERSIONS,
    load_ptp_edits,
    load_unit_limits,
    ncci_sources,
    quarter_for_release,
)


def load_local(store):
    root = store.home / "refdata"
    release = DEFAULT_RELEASE
    quarter = quarter_for_release(release)
    pairs, limit = ncci_sources(root, quarter)
    if not all(path.is_file() for path in (*pairs, limit)):
        raise FileNotFoundError("Missing practitioner files.")
    quarters = {quarter: (pairs, limit)}
    for previous in PTP_VERSIONS:
        if previous == quarter:
            continue
        parts, units = ncci_sources(root, previous)
        supplied = [path.is_file() for path in (*parts, units)]
        if any(supplied):
            if not all(supplied):
                raise FileNotFoundError("Incomplete practitioner quarter.")
            quarters[previous] = (parts, units)
    with TemporaryDirectory(dir=store.home) as work:
        try:
            source = find_source(root, release)
        except FileNotFoundError:
            with ZipFile(root / f"{release}.zip") as z:
                for member in z.infolist():
                    name = Path(member.filename).name
                    if name.upper().startswith("PPRRVU") and name.lower().endswith(
                        (".txt", ".csv")
                    ):
                        with (
                            z.open(member) as src,
                            (Path(work) / name).open("xb") as out,
                        ):
                            shutil.copyfileobj(src, out)
            source = find_source(Path(work), release)
        store.backup("before")
        load_fee_schedule(source, store.db, release)
        for period, (parts, units) in quarters.items():
            load_ptp_edits(parts, store.db, period)
            load_unit_limits(units, store.db, period)
