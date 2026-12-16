import json
import shutil
from pathlib import Path

import pytest

from giwrvu.cli import main
from giwrvu.refdata.fee_schedule import DATABASE_PATH, load_fee_schedule

SAMPLE = Path(__file__).resolve().parents[1] / "sample"


@pytest.fixture
def project(tmp_path):
    shutil.copytree(SAMPLE / "catalog", tmp_path / "catalog")
    return tmp_path


def test_code_without_medicare_or_local_settings(project, capsys):
    assert main(["code", "Colonoscopy, token, unknown words, halt"], root=project) == 0
    out = capsys.readouterr().out
    assert "piece" in out and "unknown words" in out
    assert "base" in out and "family_base" in out
    assert "Z0002 x1" in out and "Z0001 x1" not in out
    assert "needs:incomplete_exam" in out and "needs:unmapped" in out
    assert "check:fees_unavailable" in out and "check:ncci_unavailable" in out
    assert not (project / "private").exists()


def test_json_explicit_context_and_spans(project, capsys):
    args = ["code", "token, triangle, ??? Odd", "--context", "colon", "--json"]
    assert main(args, root=project) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["context"] == "colon"
    assert data["actions"][0]["span"] == [0, 5]
    assert data["unmapped"] == [{"text": "Odd", "span": [21, 24]}]
    assert data["level"] == "needs" and "needs:unmapped" in data["flags"]
    assert data["absorbed"][0]["action_id"] == "piece"
    assert data["absorbed"][0]["reason"]["key"] == "same_lesion"
    (line,) = data["lines"]
    assert line["code"] == "Z0005" and line["units"] == 1
    assert line["level"] == "check" and "check:assumed_same_lesion" in line["flags"]
    assert line["modifiers"] == [] and data["valuation"] is None


def test_code_with_configured_fees_mode_and_modifiers(project, capsys):
    db = project / DATABASE_PATH
    load_fee_schedule(SAMPLE / "fee_schedule.csv", db, "SAMPLE")
    example = (SAMPLE / "settings.example.toml").read_text()
    (db.parent / "settings.toml").write_text(
        example.replace('= "full"', '= "modifier_adjusted"')
        .replace('= "59"', '= "XS"')
        .replace(
            "ercp_image_interpretation_default = true",
            "ercp_image_interpretation_default = false",
        )
    )
    args = ["code", "pin x2", "--context", "ercp"]
    assert main(args, root=project) == 0
    output = capsys.readouterr().out
    assert "Z0002:XS x1" in output and "Z0011" not in output
    assert "Full total: 4.00" in output and "Credited total: 3.00" in output
    assert main([*args, "--json"], root=project) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["lines"][1]["modifiers"] == ["XS"]
    prices = data["valuation"]
    assert prices["release"] == "SAMPLE" and prices["mode"] == "modifier_adjusted"
    assert prices["credited_total"] == "3.00" and prices["full_total"] == "4.00"
    assert prices["lines"][1]["credited"] == "1.00"
    assert "check:ncci_unavailable" in data["flags"]


def test_no_match_is_visible(project, capsys):
    assert main(["code", "unmatched", "--json"], root=project) == 0
    data = json.loads(capsys.readouterr().out)
    assert not data["lines"] and not data["actions"]
    assert data["unmapped"][0]["text"] == "unmatched"
    assert data["level"] == "needs"
