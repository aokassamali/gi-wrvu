import shutil
from io import StringIO
from pathlib import Path

import pytest

from giwrvu.catalog import load_catalog
from giwrvu.cli import main
from giwrvu.reports.coverage import measure

SAMPLE = Path(__file__).resolve().parents[1] / "sample"


@pytest.fixture
def project(tmp_path):
    shutil.copytree(SAMPLE / "catalog", tmp_path / "catalog")
    return tmp_path


def test_per_sheet_counts_shares_and_phrase_frequency():
    with (SAMPLE / "coverage.csv").open(newline="") as source:
        report = measure(source, load_catalog(SAMPLE / "catalog"))
    assert report.total.cases == 4
    assert report.total.coded == 3
    assert report.total.fully_mapped == 2
    assert report.phrases == {"odd phrase": 2}
    markdown = report.markdown()
    assert "| Group A | 2 | 100.0% | 50.0% |" in markdown
    assert "| Group B | 2 | 50.0% | 50.0% |" in markdown
    assert "| Total | 4 | 75.0% | 50.0% |" in markdown
    assert "| odd phrase | 2 |" in markdown


def test_top_150_and_no_special_or_blank_as_coded_action():
    cases = "sheet,year,text\nA,2099,noise\nA,2099,\n"
    cases += "".join(f"A,2099,unmapped{n}\n" for n in range(155))
    cases += "A,2099,UNMAPPED154\n"
    result = measure(StringIO(cases), load_catalog(SAMPLE / "catalog"))
    assert result.total.cases == 158 and result.total.coded == 0
    assert result.total.fully_mapped == 0
    markdown = result.markdown()
    assert markdown.count("| unmapped") == 150
    assert "| unmapped154 | 2 |" in markdown
    assert "| unmapped153 |" not in markdown


def test_coverage_cli_writes_report_prints_only_totals(project, capsys):
    output = project / "private/reports/coverage.md"
    args = ["coverage", "--input", str(SAMPLE / "coverage.csv"), "--out", str(output)]
    assert main(args, root=project) == 0
    captured = capsys.readouterr()
    assert captured.out == "Cases: 4\nWith a coded action: 3\nFully mapped: 2\n"
    assert not captured.err
    assert output.is_file() and output.stat().st_size > 0


@pytest.mark.parametrize(
    "rows",
    [
        "sheet,year\nA,2099\n",
        "sheet,year,text\nA,2099,one extra,unquoted\n",
        'sheet,year,text\nA,2099,"never closed',
        "sheet,year,text\nA,2099\n",
    ],
)
def test_bad_input_never_echoes_rows_or_replaces_report(project, capsys, rows):
    source = project / "input.csv"
    source.write_text(rows)
    output = project / "private/reports/coverage.md"
    output.parent.mkdir(parents=True)
    output.write_text("original")
    assert (
        main(["coverage", "--input", str(source), "--out", str(output)], root=project)
        == 1
    )
    captured = capsys.readouterr()
    assert not captured.out
    assert "sheet, year, text" in captured.err
    assert "2099" not in captured.err and "unquoted" not in captured.err
    assert output.stat().st_size == len("original")


def test_private_input_stays_private_and_source_is_protected(project, capsys):
    source = project / "private/input.csv"
    source.parent.mkdir()
    shutil.copy(SAMPLE / "coverage.csv", source)
    for dest in [source, project / "public.md"]:
        assert (
            main(["coverage", "--input", str(source), "--out", str(dest)], root=project)
            == 1
        )
        captured = capsys.readouterr()
        assert not captured.out and "odd phrase" not in captured.err
    assert not (project / "public.md").exists()
    assert source.stat().st_size == (SAMPLE / "coverage.csv").stat().st_size
