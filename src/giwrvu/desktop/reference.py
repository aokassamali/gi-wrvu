"""Load locally supplied Medicare tables without an app network request."""

import shutil
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from giwrvu.refdata.fee_schedule import DEFAULT_RELEASE, find_source, load_fee_schedule
from giwrvu.refdata.ncci import (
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
        load_ptp_edits(pairs, store.db, quarter)
        load_unit_limits(limit, store.db, quarter)
