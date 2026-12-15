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
