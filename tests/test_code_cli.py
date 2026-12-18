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
    assert "needs:incomplete_exam" in out and "check:not_coded" in out
    assert "Not coded" in out and "needs:unmapped" not in out
    assert "check:fees_unavailable" in out and "check:ncci_unavailable" in out
    assert not (project / "private").exists()


def test_json_explicit_context_and_spans(project, capsys):
    args = ["code", "token, triangle, ??? Odd", "--context", "colon", "--json"]
    assert main(args, root=project) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["context"] == "colon"
    assert data["actions"][0]["span"] == [0, 5]
    assert not data["unmapped"]
    assert data["not_coded"] == [{"text": "Odd", "span": [21, 24]}]
    assert data["level"] == "check" and "check:not_coded" in data["flags"]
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
        .replace("ercp_sweep_default = true", "ercp_sweep_default = false")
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
    assert "needs:procedure_type" in data["flags"]


def test_json_shows_marker_evidence_and_distinguishes_positive_sweep(project, capsys):
    def read(text):
        assert main(["code", text, "--context", "ercp", "--json"], root=project) == 0
        return json.loads(capsys.readouterr().out)

    negative = read("sweep, no stone")
    assert negative["level"] == "needs"
    assert "needs:nothing_removed" in negative["flags"]
    assert not negative["actions"][0]["not_done"]
    assert negative["actions"][0]["markers"] == [{"text": "no stone", "span": [7, 15]}]
    assert "needs:nothing_removed" in negative["lines"][0]["flags"]
    positive = read("sweep | debris")
    assert "check:debris_found" not in positive["flags"]
    assert "check:debris_found" in read("sweep")["flags"]
    assert "check:implied_procedure" not in read("pin")["flags"]
    implied = read("failed cannulation")
    assert implied["actions"][0]["origin"] == "implied"
    assert {"check:negated_or_attempted"} <= set(implied["lines"][0]["flags"])


def test_code_keeps_both_procedures_and_inline_leftovers(project, capsys):
    text = "EUS with shape odd | ERCP with pin"
    assert main(["code", text, "--json"], root=project) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["extra"] == [{"text": "odd", "span": [15, 18]}]
    assert data["level"] == "check" and "check:extra_words" in data["flags"]
    assert {a["context"] for a in data["actions"] if a["span"]} == {"eus", "ercp"}
    assert {"Z0007", "Z0002"} <= {line["code"] for line in data["lines"]}


def test_code_separates_history_and_shows_action_and_case_sizes(project, capsys):
    text = "sp emr | snare 6-7-8 mm | 18 mm"
    args = ["code", text, "--context", "colon"]
    assert main([*args, "--json"], root=project) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["history"] == [
        {
            "class": "history",
            "text": "sp emr",
            "span": [0, 6],
            "action_ids": ["colon_emr"],
        }
    ]
    assert "check:history_mention" in data["flags"]
    assert not data["unmapped"] and not data["not_coded"]
    assert all(a["action_id"] != "colon_emr" for a in data["actions"])
    assert all("colon_emr" not in line["action_ids"] for line in data["lines"])
    snare = next(a for a in data["actions"] if a["action_id"] == "colon_snare")
    assert snare["size_notes"] == [{"text": "6-7-8 mm", "span": [15, 23]}]
    assert data["size_notes"] == [{"text": "18 mm", "span": [26, 31]}]
    assert main(args, root=project) == 0
    out = capsys.readouterr().out
    assert "History" in out and "sp emr" in out and "colon_emr" in out
    assert "6-7-8 mm" in out and "18 mm" in out


def test_incomplete_exam_is_a_case_flag_in_json(project, capsys):
    args = ["code", "failed cannulation", "--context", "ercp", "--json"]
    assert main(args, root=project) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["level"] == "needs" and "needs:incomplete_exam" in data["flags"]
    assert not {"_incomplete", "ring"} & {a["action_id"] for a in data["actions"]}
    assert all(a["span"] is None for a in data["actions"])


def test_saved_pricing_and_coding_choices_apply_without_printing_pay(project, capsys):
    from giwrvu.catalog import load_catalog
    from giwrvu.contract import save_contract
    from giwrvu.intake import connect, initialize
    from giwrvu.preferences import save_coding_defaults
    from giwrvu.settings import load_settings

    db = project / DATABASE_PATH
    load_fee_schedule(SAMPLE / "fee_schedule.csv", db, "SAMPLE")
    initialize(db)
    with connect(db) as conn:
        save_contract(
            conn,
            load_settings(example=True),
            {
                "credit_mode": "modifier_adjusted",
                "fee_schedule_release": "SAMPLE",
                "rate_per_wrvu": "41.91",
            },
        )
        save_coding_defaults(
            conn,
            load_catalog(project / "catalog"),
            {
                "default_eus_extent": "limited",
                "separate_service_modifier": "XS",
                "modifier_51": "off",
                "ercp_image_interpretation_default": "off",
            },
        )
    assert main(["code", "Colonoscopy | snare | token", "--json"], root=project) == 0
    output = capsys.readouterr().out
    data = json.loads(output)
    assert "41.91" not in output
    assert data["valuation"]["credited_total"] == "5.00"
    assert all("51" not in line["modifiers"] for line in data["lines"])
    assert main(["value", "Z0004", "Z0002"], root=project) == 0
    assert "Credited total: 5.00" in capsys.readouterr().out
