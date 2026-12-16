from decimal import Decimal
from pathlib import Path
from shutil import copyfile

import pytest

from giwrvu.settings import load_settings


@pytest.fixture
def project(tmp_path):
    example = Path("sample/settings.example.toml")
    (tmp_path / "sample").mkdir()
    copyfile(Path(__file__).resolve().parents[1] / example, tmp_path / example)
    return tmp_path


def test_example_without_private_directory(project):
    settings = load_settings(project)
    assert settings.fee_schedule_release == "SAMPLE"
    assert settings.credit_mode == "full"
    assert settings.date_precision == "month"
    assert settings.separate_service_modifier == "59"
    assert settings.modifier_51 == "on"
    assert settings.default_eus_extent == "complete"
    assert settings.default_scope == "egd"
    assert settings.ercp_image_interpretation_default is True
    assert isinstance(settings.rate_per_wrvu, Decimal)
    assert isinstance(settings.incentive_share, Decimal)
    assert isinstance(settings.base_salary, Decimal)
    assert isinstance(settings.avg_weekly_wrvu_prior_year, Decimal)
    assert not (project / "private").exists()


def write_settings(project, *, mode="modifier_adjusted", precision="day", share="0.03"):
    path = project / "private/data/settings.toml"
    path.parent.mkdir(parents=True)
    path.write_text(
        f"""
        fee_schedule_release = "OTHER"
        credit_mode = "{mode}"
        date_precision = "{precision}"
        rate_per_wrvu = 10.11
        incentive_share = {share}
        base_salary = 10000
        avg_weekly_wrvu_prior_year = 1.125
        """,
        encoding="utf-8",
    )


@pytest.mark.parametrize("precision", ["day", "year"])
def test_local_file_takes_precedence_and_keeps_exact_numbers(project, precision):
    write_settings(project, precision=precision)
    settings = load_settings(project)
    assert settings.fee_schedule_release == "OTHER"
    assert settings.credit_mode == "modifier_adjusted"
    assert settings.date_precision == precision
    assert settings.rate_per_wrvu == Decimal("10.11")
    assert settings.incentive_share == Decimal("0.03")
    assert isinstance(settings.base_salary, Decimal)
    assert settings.base_salary == Decimal(10000)
    assert settings.avg_weekly_wrvu_prior_year == Decimal("1.125")


@pytest.mark.parametrize(
    ("overrides", "field"),
    [
        ({"mode": "other"}, "credit_mode"),
        ({"precision": "week"}, "date_precision"),
        ({"share": "0.06"}, "incentive_share"),
        ({"share": "false"}, "incentive_share"),
    ],
)
def test_invalid_local_settings_do_not_fall_back(project, overrides, field):
    write_settings(project, **overrides)
    with pytest.raises(ValueError, match=field):
        load_settings(project)


def test_coding_defaults_are_optional_and_overridable(project):
    write_settings(project)
    assert load_settings(project).modifier_51 == "on"
    path = project / "private/data/settings.toml"
    with path.open("a") as out:
        out.write('separate_service_modifier = "XS"\nmodifier_51 = "off"\n')
    assert load_settings(project).separate_service_modifier == "XS"
    assert load_settings(project).modifier_51 == "off"
    path.write_text(path.read_text().replace('"XS"', '"XX"'))
    with pytest.raises(ValueError, match="separate_service_modifier"):
        load_settings(project)


def test_coverage_sheet_contexts_extend_the_defaults(project):
    expected = {
        "ERCP": "ercp",
        "EUS": "eus",
        "EGD": "egd",
        "Colonoscopy": "colon",
        "Flex sig": "sig",
    }
    assert load_settings(project).sheet_contexts == expected
    write_settings(project)
    assert load_settings(project).sheet_contexts == expected
    path = project / "private/data/settings.toml"
    with path.open("a") as out:
        out.write('\n[sheet_contexts]\n"Group A" = "eus"\n')
    assert load_settings(project).sheet_contexts == {**expected, "Group A": "eus"}
    with path.open("a") as out:
        out.write('"Group B" = "invalid"\n')
    with pytest.raises(ValueError, match="sheet_contexts"):
        load_settings(project)


def test_local_file_can_omit_legacy_pay_examples(project):
    path = project / "private/data/settings.toml"
    path.parent.mkdir(parents=True)
    path.write_text(
        'fee_schedule_release = "SAMPLE"\ncredit_mode = "full"\ndate_precision = "day"\n'
    )
    cfg = load_settings(project)
    assert cfg.rate_per_wrvu is None and cfg.base_salary is None


def test_new_log_uses_situation_while_existing_log_keeps_its_default(project):
    from giwrvu.intake import connect, initialize
    from giwrvu.preferences import coding_defaults

    path = project / "log.db"
    settings = load_settings(project)
    initialize(path)
    with connect(path) as db:
        assert coding_defaults(db, settings).separate_service_modifier == "by_situation"
        db.execute(
            "DELETE FROM app_settings WHERE name='coding.separate_service_modifier'"
        )
    initialize(path)
    with connect(path) as db:
        assert coding_defaults(db, settings).separate_service_modifier == "59"
        db.execute(
            "INSERT INTO app_settings VALUES ('coding.separate_service_modifier','XS')"
        )
    initialize(path)
    with connect(path) as db:
        assert coding_defaults(db, settings).separate_service_modifier == "XS"
