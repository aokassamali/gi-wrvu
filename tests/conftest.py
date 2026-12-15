import pytest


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
