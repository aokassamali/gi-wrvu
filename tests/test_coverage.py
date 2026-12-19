import shutil
import sqlite3
from io import StringIO
from pathlib import Path

import pytest

from giwrvu.catalog import load_catalog
from giwrvu.cli import main
from giwrvu.refdata.fee_schedule import DATABASE_PATH, load_fee_schedule
from giwrvu.refdata.ncci import load_ptp_edits, load_unit_limits
from giwrvu.reports.coverage import context_for_sheet, measure
from giwrvu.settings import load_settings

SAMPLE = Path(__file__).resolve().parents[1] / "sample"


@pytest.fixture
def project(tmp_path):
    shutil.copytree(SAMPLE / "catalog", tmp_path / "catalog")
    return tmp_path


def test_per_sheet_counts_shares_and_phrase_frequency():
    with (SAMPLE / "coverage.csv").open(newline="") as source:
        report = measure(source, load_catalog(SAMPLE / "catalog"))
    assert report.total.cases == 4
    assert report.total.explicit == 3
    assert report.total.coded == 4
    assert report.total.no_unmapped == 3
    assert report.total.fully_mapped == 1
    assert report.total.history_mentions == 1
    assert report.unmapped == {"odd phrase": 1}
    assert report.extra == {"hazy": 1}
    assert report.not_coded == {"odd phrase": 1}
    markdown = report.markdown()
    assert (
        "| Sheet | Cases | With an explicit coded action | With a coded action including implied ones | No unmapped text | Fully mapped | With check:history_mention |"
        in markdown
    )
    assert "| Colonoscopy | 2 | 100.0% | 100.0% | 100.0% | 50.0% | 50.0% |" in markdown
    assert "| Group B | 2 | 50.0% | 100.0% | 50.0% | 0.0% | 0.0% |" in markdown
    assert "| Total | 4 | 75.0% | 100.0% | 75.0% | 25.0% | 25.0% |" in markdown
    unmapped, not_coded = markdown.split("## Most common not_coded phrases")
    not_coded, history = not_coded.split("## Most common history spans")
    assert "## Most common unmapped phrases" in unmapped
    unmapped, extra = unmapped.split("## Most common extra phrases")
    assert "| hazy | 1 |" in extra
    assert "| odd phrase | 1 |" in unmapped and "| odd phrase | 1 |" in not_coded
    assert "| hx emr | 1 | colon_emr |" in history
    assert "sp whipple" not in markdown


def test_history_counts_cases_once_and_groups_span_ids_across_sheets():
    cases = (
        "sheet,year,text\n"
        "Colonoscopy,2099,hx token | HX  TOKEN\n"
        "EGD,2099,hx token\n"
        "ERCP,2099,prior dilation and stent placement | hx of rygb\n"
    )
    report = measure(StringIO(cases), load_catalog(SAMPLE / "catalog"))
    assert report.total.cases == report.total.history_mentions == 3
    flags = report.markdown().split("## Flags\n")[1]
    assert "| check:history_mention | 1 | 1 | 1 | 3 |" in flags
    assert report.total.explicit == 0
    assert report.total.coded == report.total.fully_mapped == 3
    assert report.sheets["Colonoscopy"].history_mentions == 1
    assert not report.unmapped and not report.not_coded
    markdown = report.markdown()
    assert "| hx token | 3 | piece, scope |" in markdown
    assert (
        "| prior dilation and stent placement | 1 | ercp_dilation, ercp_stent_place |"
        in markdown
    )
    assert "hx of rygb" not in markdown


def test_top_50_history_spans_by_frequency():
    cases = "sheet,year,text\n"
    cases += "".join(f"Colonoscopy,2099,prior emr item{n}\n" for n in range(55))
    cases += "Colonoscopy,2099,PRIOR EMR ITEM54\n"
    result = measure(StringIO(cases), load_catalog(SAMPLE / "catalog"))
    markdown = result.markdown()
    assert markdown.count("| prior emr") == 50
    assert "| prior emr item54 | 2 | colon_emr |" in markdown
    assert "| prior emr item53 |" not in markdown


def test_top_100_of_each_kind_and_special_actions_are_not_explicit():
    cases = "sheet,year,text\nA,2099,noise\n"
    cases += "".join(f"A,2099,EGD unmapped{n} | context{n}\n" for n in range(110))
    cases += "A,2099,EGD UNMAPPED109 | CONTEXT109\n"
    result = measure(StringIO(cases), load_catalog(SAMPLE / "catalog"))
    assert result.total.cases == result.total.coded == 112
    assert result.total.explicit == 111
    assert result.total.fully_mapped == 1
    markdown = result.markdown()
    for prefix in ("unmapped", "context"):
        assert markdown.count(f"| {prefix}") == 100
        assert f"| {prefix}109 | 2 |" in markdown
        assert f"| {prefix}108 |" not in markdown


@pytest.mark.parametrize(
    ("sheet", "context"),
    [
        ("ERCP", "ercp"),
        ("eus", "eus"),
        (" EGD ", "egd"),
        ("Colonoscopy", "colon"),
        ("Flex sig", "sig"),
    ],
)
def test_sheet_mapping_precedes_site_words(sheet, context):
    assert context_for_sheet(sheet, "cecum") == context


def test_other_sheets_use_whole_site_words():
    for site in [
        "colon",
        "rectal",
        "rectum",
        "sigmoid",
        "cecal",
        "cecum",
        "ascending",
        "transverse",
        "descending",
    ]:
        assert context_for_sheet("misc", f"near {site.upper()}.") == "colon"
    assert context_for_sheet("misc", "unrelated colonist") == "egd"


def test_cli_uses_local_sheet_settings_without_printing_text(project, capsys):
    folder = project / "private/data"
    folder.mkdir(parents=True)
    example = (SAMPLE / "settings.example.toml").read_text()
    (folder / "settings.toml").write_text(example + '\n"Invented" = "ercp"\n')
    source = project / "input.csv"
    source.write_text(
        "sheet,year,text\nInvented,2099,pin\nOther,2099,rectal triangle\n"
    )
    args = [
        "coverage",
        "--input",
        str(source),
        "--out",
        str(project / "private/reports/check.md"),
    ]
    assert main(args, root=project) == 0
    captured = capsys.readouterr()
    assert "With an explicit coded action: 2" in captured.out
    assert "Invented" not in captured.out and "pin" not in captured.out
    assert not captured.err


def test_coverage_cli_writes_report_prints_release_and_totals(project, capsys):
    output = project / "private/reports/coverage.md"
    args = ["coverage", "--input", str(SAMPLE / "coverage.csv"), "--out", str(output)]
    assert main(args, root=project) == 0
    captured = capsys.readouterr()
    assert captured.out == (
        "Fee schedule RVU27A (default, no non-sample release loaded, unavailable).\n"
        "Cases: 4\nWith an explicit coded action: 3\n"
        "With a coded action including implied ones: 4\n"
        "No unmapped text: 3\nFully mapped: 1\nWith check:history_mention: 1\n"
    )
    assert not captured.err
    assert output.is_file() and output.stat().st_size > 0
    report = output.read_text().split("## Flags\n")[1]
    assert "| Sheet | Cases | Needs | Check | Clear |" in report
    assert "| Flag | Colonoscopy | Group B | Total |" in report
    assert "| needs:unmapped | 0 | 1 | 1 |" in report
    assert "| check:not_coded | 1 | 0 | 1 |" in report
    assert "| check:extra_words | 0 | 1 | 1 |" in report
    assert "| Total | 4 | 25.0% | 75.0% | 0.0% |" in report
    assert report.index("| check:not_coded") < report.index("| needs:unmapped")


def test_coverage_runs_the_engine_for_status_checks_and_missing_choices():
    records = StringIO("sheet,year,text\nEUS,2099,shape\nEGD,2099,choice\n")
    flags = (
        measure(records, load_catalog(SAMPLE / "catalog"))
        .markdown()
        .split("## Flags\n")[1]
    )
    assert "| check:unreviewed | 1 | 0 | 1 |" in flags
    assert "| needs:variant | 0 | 1 | 1 |" in flags
    assert "| check:assumed_default | 1 | 0 | 1 |" in flags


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


@pytest.fixture
def priced(project):
    shutil.copytree(SAMPLE, project / "sample")
    db = project / DATABASE_PATH
    load_fee_schedule(SAMPLE / "fee_schedule.csv", db, "SAMPLE")
    load_ptp_edits([SAMPLE / "ptp_edits.csv"], db, "2099Q1")
    load_unit_limits(SAMPLE / "unit_limits.csv", db, "2099Q1")
    return db


def test_year_only_rows_use_selected_release_and_newest_edits(project, priced, capsys):
    # The same pair was previously prohibited. A stale quarter changes the finding.
    with sqlite3.connect(priced) as db:
        db.execute(
            "INSERT INTO ptp_edits VALUES ('2098Q4','Z0004','Z0002',0,'2098-10-01',NULL)"
        )
        db.execute("INSERT INTO unit_limits VALUES ('2098Q4','Z0002',5)")
    source = project / "years.csv"
    source.write_text(
        "sheet,year,text\nColonoscopy,1995,snare and token\nColonoscopy,2004,emr | token\n"
    )
    output = project / "report.md"
    assert (
        main(["coverage", "--input", str(source), "--out", str(output)], root=project)
        == 0
    )
    assert "snare" not in capsys.readouterr().out
    text = output.read_text()
    assert "SAMPLE" in text and "2099Q1" in text
    assert "| check:allowed_with_modifier | 1 | 1 |" in text
    assert "| needs:never_together | 1 | 1 |" in text
    assert "| check:modifier_51 | 0 | 0 |" in text
    assert "| check:implied_procedure | 0 | 0 |" in text
    assert "check:fees_unavailable" not in text and "check:ncci_unavailable" not in text


def test_coverage_missing_reference_is_one_report_notice(project):
    cases = StringIO(
        "sheet,year,text\nColonoscopy,2000,token\nColonoscopy,1980,token\n"
    )
    report = measure(
        cases, load_catalog(project / "catalog"), database=project / "absent.db"
    )
    assert not (project / "absent.db").exists()
    text = report.markdown()
    assert text.count("Missing reference data") == 1
    assert "Missing reference data" in text.split("| Sheet |")[0]
    assert "fee schedule" in text and "bundling" in text and "unit limits" in text
    assert report.flags.total.levels == {"clear": 2}
    assert "check:fees_unavailable" not in text and "check:ncci_unavailable" not in text


def test_coverage_missing_limits_still_checks_latest_pairs(project, priced):
    with sqlite3.connect(priced) as db:
        db.execute("DELETE FROM unit_limits")
    report = measure(
        StringIO("sheet,year,text\nColonoscopy,1980,emr and token\n"),
        load_catalog(project / "catalog"),
        settings=load_settings(project),
        database=priced,
    )
    assert report.flags.total.flags["needs:never_together"] == 1
    assert "unit limits" in report.markdown().split("| Sheet |")[0]
    assert "check:ncci_unavailable" not in report.markdown()


def test_estimate_recounts_each_case_without_removing_other_manual_values(
    project, priced
):
    with (project / "catalog/aliases.csv").open("a") as f:
        f.write("any,custom,custom,,needs:unlisted,\n")
    data = "sheet,year,text\nEUS,2001,shape\nColonoscopy,2001,custom\nEGD,2001,custom\nColonoscopy,2001,custom hazy\n"
    report = measure(
        StringIO(data),
        load_catalog(project / "catalog"),
        settings=load_settings(project),
        database=priced,
    )
    text = report.markdown()
    assert text.count("| Sheet | Cases | Needs | Check | Clear |") == 2
    before, estimate = text.split("### After one-time answers")
    assert "estimate" in estimate.lower()
    assert "| Total | 4 | 75.0% | 25.0% | 0.0% |" in before
    assert "| Total | 4 | 25.0% | 25.0% | 50.0% |" in estimate
    assert "| EGD | 1 | 100.0% | 0.0% | 0.0% |" in estimate
    assert report.flags.total.flags["needs:manual_value"] == 3


def test_coverage_uses_newest_loaded_release_unless_overridden(project, priced, capsys):
    with sqlite3.connect(priced) as db:
        # Keep the sample fees, and make one fake code unavailable in the latest copy.
        for release in ("RVU97D", "RVU98B", "RVU98A"):
            db.execute(
                """INSERT INTO fee_schedule SELECT ?, code, modifier, status,
                       work_rvu, pe_fac, pe_nonfac, mp, global, mult_proc, endo_base
                       FROM fee_schedule WHERE release='SAMPLE'""",
                (release,),
            )
        db.execute("DELETE FROM fee_schedule WHERE release='RVU98B' AND code='Z0002'")
    source = project / "text.csv"
    source.write_text("sheet,year,text\nColonoscopy,2001,token\n")
    output = project / "report.md"
    args = ["coverage", "--input", str(source), "--out", str(output)]
    for extra, explanation, missing in [
        ([], "RVU98B (newest loaded non-sample release)", 1),
        (["--release", "rvu97d"], "RVU97D (selected by --release)", 0),
        (["--release", "SAMPLE"], "SAMPLE (selected by --release)", 0),
        (["--release", "RVU99A"], "RVU99A (selected by --release, unavailable)", 0),
    ]:
        assert main(args + extra, root=project) == 0
        message = capsys.readouterr().out
        report = output.read_text()
        assert explanation in message and explanation in report
        assert "token" not in message
        assert f"| needs:manual_value | {missing} | {missing} |" in report
        assert ("Missing reference data" in report) == ("unavailable" in explanation)


def test_review_groups_follow_saved_answers_and_missing_inputs(project, priced):
    from giwrvu.intake import initialize
    from giwrvu.preferences import remember_entry, sp_key
    from giwrvu.reports.review_load import ReviewLoad

    initialize(priced)
    catalog = load_catalog(project / "catalog")
    text = "sheet,year,text\nColonoscopy,2099,colonoscopy\nERCP,2099,pin\nERCP,2099,pin x2\n"
    counts = ReviewLoad()
    measure(
        StringIO(text),
        catalog,
        settings=load_settings(project),
        database=priced,
        review_load=counts,
        second_done={"1": ["colon_diagnostic"], "2": [], "3": ["ercp_stent_place"]},
    )
    assert counts.matcher.reasons["screening"] == 1
    assert counts.matcher.reasons["check:count_and_duct"] == 1
    assert counts.paired.reasons["needs:readers_disagree"] == 1
    assert counts.paired.groups.total() == 3
    assert "pin" not in counts.summary()
    assert "STOP" in counts.summary()

    source = "sheet,year,text\nColonoscopy,2099,colonoscopy | sp token\n"
    first = ReviewLoad()
    measure(
        StringIO(source),
        catalog,
        settings=load_settings(project),
        database=priced,
        review_load=first,
    )
    assert first.matcher.flags["check:sp_read_as_done"] == 1
    with sqlite3.connect(priced) as db:
        remember_entry(db, sp_key("piece"), "Piece")
    saved = ReviewLoad()
    measure(
        StringIO(source),
        catalog,
        settings=load_settings(project),
        database=priced,
        review_load=saved,
    )
    assert "check:sp_read_as_done" not in saved.matcher.flags


def test_review_load_counts_cases_once_and_applies_the_sixty_percent_rule():
    from giwrvu.reports.review_load import Distribution

    tally = Distribution()
    tally.add({"check:sp_read_as_done"})
    tally.add({"check:something_new", "check:ncci_unavailable"})
    tally.add({"check:fees_unavailable"})
    tally.add({"check:diagnosis_only"})
    tally.add({"needs:choice", "check:diagnosis_only"})
    tally.add({"check:assumed_same_site"})
    tally.add({"check:default_held"})
    tally.add(set())
    assert tally.groups == {"Ready": 2, "Take a look": 3, "Question": 3}
    assert tally.reasons.total() == 3
    assert tally.passes
    tally.add({"check:reader_audit"})
    assert not tally.passes
