import shutil
from pathlib import Path

import pytest

from giwrvu.catalog import CatalogError, load_catalog
from giwrvu.cli import main
from giwrvu.refdata.fee_schedule import DATABASE_PATH, load_fee_schedule

SAMPLE = Path(__file__).resolve().parents[1] / "sample"


@pytest.fixture
def directory(tmp_path):
    return shutil.copytree(SAMPLE / "catalog", tmp_path / "catalog")


def test_typed_catalog(directory):
    catalog = load_catalog(directory)
    row = catalog.actions["combine"][0]
    assert row.code == "Z0005"
    assert row.absorbs == (("piece", "same_lesion"), ("extra", "always"))
    assert next(a for a in catalog.aliases if a.pattern == "blue pin").sets == {
        "duct": "pancreatic"
    }


@pytest.mark.parametrize(
    ("filename", "before", "after", "issue"),
    [
        ("actions", "comparator", "missing", "comparator"),
        ("actions", "Z0001", "Z01", "code"),
        ("actions", "sheet", "guess", "status"),
        ("actions", ",one,", ",magic,", "units_rule"),
        ("actions", "piece@same_lesion", "unknown@same_lesion", "unknown"),
        ("actions", "extra@always", "extra@other", "scope"),
        ("aliases", "pattern", "missing", "pattern"),
        ("aliases", ",piece,", ",lost,", "lost"),
        ("aliases", "_ignore", "_invented", "_invented"),
        ("aliases", "duct=pancreatic", "duct", "sets"),
    ],
)
def test_invalid_catalog(directory, filename, before, after, issue, tmp_path, capsys):
    path = directory / f"{filename}.csv"
    original = path.read_text()
    assert before in original
    path.write_text(original.replace(before, after, 1))
    with pytest.raises(CatalogError, match=issue):
        load_catalog(directory)
    assert main(["catalog", "check"], root=tmp_path) == 1
    assert issue in capsys.readouterr().err


def test_duplicate_variant(directory):
    path = directory / "actions.csv"
    path.write_text(path.read_text() + path.read_text().splitlines()[1] + "\n")
    with pytest.raises(CatalogError, match="uplicate"):
        load_catalog(directory)


def test_catalog_check_can_run_with_or_without_pricing(directory, tmp_path, capsys):
    assert main(["catalog", "check"], root=tmp_path) == 0
    assert "not loaded" in capsys.readouterr().out
    db = tmp_path / DATABASE_PATH
    assert not db.exists()
    load_fee_schedule(SAMPLE / "fee_schedule.csv", db, "SAMPLE")
    shutil.copyfile(SAMPLE / "settings.example.toml", db.parent / "settings.toml")
    original = db.read_bytes()
    assert main(["catalog", "check"], root=tmp_path) == 0
    out = capsys.readouterr().out
    assert "SAMPLE" in out and "Z9999" in out and "Z0010" not in out
    assert db.read_bytes() == original
    path = directory / "actions.csv"
    path.write_text(path.read_text().replace(",unlisted,", ",egd,", 1))
    assert main(["catalog", "check"], root=tmp_path) == 0
    assert "Z0010" in capsys.readouterr().out
