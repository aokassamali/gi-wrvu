from pathlib import Path
from shutil import copyfile

import pytest

from giwrvu.cli import main
from giwrvu.refdata.fee_schedule import load_fee_schedule

SAMPLE = Path(__file__).resolve().parents[1] / "sample"


@pytest.fixture
def project(tmp_path):
    db = tmp_path / "private/data/giwrvu.sqlite3"
    load_fee_schedule(SAMPLE / "fee_schedule.csv", db, "SAMPLE")
    copyfile(SAMPLE / "settings.example.toml", db.parent / "settings.toml")
    return tmp_path


def test_lookup_uses_settings_and_prints_only_requested_fields(project, capsys):
    assert main(["lookup", "Z0002"], root=project) == 0
    assert capsys.readouterr().out.splitlines() == [
        "Release: SAMPLE",
        "Code: Z0002",
        "Modifier: -",
        "Status: SYN",
        "Work RVU: 2.00",
        "Facility practice expense RVU: 0.40",
        "Non-facility practice expense RVU: 0.60",
        "Malpractice RVU: 0.02",
        "Global period: -",
        "Multiple procedure indicator: 3",
        "Endoscopic base code: Z0001",
    ]


def test_lookup_reports_no_value(project, capsys):
    assert main(["lookup", "Z0010", "--release", "SAMPLE"], root=project) == 0
    output = capsys.readouterr().out
    assert "no value in fee schedule" in output
    assert "0.00" not in output


@pytest.mark.parametrize("flag", [["--modifier", "TC"], ["--release", "RVU99A"]])
def test_missing_row_never_silently_substitutes_defaults(project, capsys, flag):
    assert main(["lookup", "Z0002", *flag], root=project) == 1
    output = capsys.readouterr()
    assert "No matching row" in output.err
    assert not output.out


def test_empty_project_gives_load_command_without_creating_database(tmp_path, capsys):
    assert main(["lookup", "Z0001"], root=tmp_path) == 1
    assert "scripts/fetch_refdata.py" in capsys.readouterr().err
    assert not (tmp_path / "private").exists()
