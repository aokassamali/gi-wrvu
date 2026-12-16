from pathlib import Path

import pytest

from giwrvu.refdata.fee_schedule import DATABASE_PATH
from giwrvu.refdata.ncci import load_ptp_edits, load_unit_limits, ncci_sources


def _is_data_file(path):
    if path.name.startswith(".") or not path.is_file():
        return False
    if path.suffix.lower() == ".txt":
        # The same directory can also contain plain-text instructions.
        return any(
            tag in path.stem.upper() for tag in ("PPRRVU", "PTP", "CCIPRA", "MUE")
        )
    return path.suffix.lower() in {".zip", ".csv", ".tsv", ".xls", ".xlsx"}


def pytest_collection_modifyitems(config, items):
    marked = [item for item in items if item.get_closest_marker("refdata")]
    directory = config.rootpath / "private/refdata"
    if marked and not any(_is_data_file(path) for path in directory.rglob("*")):
        skip = pytest.mark.skip(reason="No Medicare data files in private/refdata/")
        for item in marked:
            item.add_marker(skip)


@pytest.fixture(scope="session")
def real_ncci(tmp_path_factory):
    quarter = "2027Q1"
    parts, limits = ncci_sources(
        Path(__file__).resolve().parents[1] / "private/refdata", quarter
    )
    missing = [str(n) for n, p in enumerate(parts, 1) if not p.is_file()]
    if missing:
        pytest.skip(f"Missing 2027Q1 practitioner PTP parts {', '.join(missing)}.")
    if not limits.is_file():
        pytest.skip("Missing the 2027Q1 practitioner MUE table.")
    root = tmp_path_factory.mktemp("ncci")
    load_ptp_edits(parts, root / DATABASE_PATH, quarter)
    load_unit_limits(limits, root / DATABASE_PATH, quarter)
    return root
