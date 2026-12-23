import json
import sqlite3
from contextlib import closing
from decimal import Decimal
from pathlib import Path

import pytest

from giwrvu.cli import main
from giwrvu.engine.check import Line
from giwrvu.engine.value import value
from giwrvu.refdata.fee_schedule import DATABASE_PATH, load_fee_schedule

SAMPLE = Path(__file__).resolve().parents[1] / "sample"


@pytest.fixture
def db(tmp_path):
    database = tmp_path / DATABASE_PATH
    load_fee_schedule(SAMPLE / "fee_schedule.csv", database, "SAMPLE")
    with closing(sqlite3.connect(database)) as conn, conn:
        conn.executemany(
            """INSERT INTO fee_schedule
               (release, code, modifier, status, work_rvu, global, mult_proc, endo_base)
               VALUES ('SAMPLE', 'Z0002', ?, 'SYN', ?, '', '0', '')""",
            [("26", "0.25"), ("TC", "0.00"), ("53", "1.25")],
        )
    return database


def adjusted(db, *lines):
    return value(lines, "SAMPLE", "modifier_adjusted", database=db)


@pytest.mark.parametrize(
    "mods",
    [
        ("52",),
        ("62",),
        ("80",),
        ("82",),
        ("AS",),
        ("52", "AS"),
        ("80", "26"),
        ("62", "TC"),
        ("82", "53"),
    ],
)
def test_hospital_credit_keeps_full_value_and_reasons(db, mods):
    line = Line("Z0002", mods, 2)
    plain = Line("Z0002", tuple(m for m in mods if m in ("26", "TC", "53")), 2)
    baseline = value([plain], "SAMPLE", "full", database=db)
    for both in (False, True):
        full = value([line], "SAMPLE", "full", database=db, both=both)
        assert full.credited_total == baseline.credited_total
        assert full.lines[0].reasons == baseline.lines[0].reasons
        assert full.lines[0].adjusted is None
    result = adjusted(db, line)
    assert result.full_total == baseline.full_total
    assert result.credited_total is result.lines[0].adjusted is None
    assert any(
        r.code == "needs_manual_value" and "hospital" in r.message
        for r in result.lines[0].reasons
    )
    for mode in ("full", "modifier_adjusted"):
        result = value(
            [line],
            "SAMPLE",
            mode,
            database=db,
            both=True,
            agreed_values={0: Decimal("0.2345")},
        )
        assert result.lines[0].adjusted == Decimal("0.4690")
        assert result.full_total == baseline.full_total
        if mode == "full":
            assert result.lines[0].reasons == baseline.lines[0].reasons
            assert result.credited_total == baseline.credited_total
        else:
            assert result.credited_total == Decimal("0.47")


def test_hospital_answer_does_not_create_a_missing_full_fee(db):
    line = Line("Z0001", ("53", "52"))
    baseline = value([line], "SAMPLE", "full", database=db)
    result = value(
        [line], "SAMPLE", "full", database=db, both=True, agreed_values={0: Decimal(0)}
    )
    assert result.full_total is result.credited_total is None
    assert result.lines[0].reasons == baseline.lines[0].reasons
    assert result.lines[0].adjusted == 0


def test_combined_family_regression(db, tmp_path, capsys):
    path = Path(__file__).parent / "golden/m3_combined_case.json"
    case = json.loads(path.read_text(encoding="utf-8"))
    expected = case["expected"]
    lines = []
    with closing(sqlite3.connect(db)) as conn, conn:
        for family, base, members in zip(
            case["families"],
            ["Z0001", "Z0006"],
            [["Z0002", "Z0003"], ["Z0007"]],
            strict=True,
        ):
            for code, work in zip(
                [base, *members], [family["base_wrvu"], *family["items"]], strict=True
            ):
                conn.execute(
                    "UPDATE fee_schedule SET work_rvu=? WHERE code=?", (work, code)
                )
            lines.extend(Line(code) for code in members)

    full = value(lines, "SAMPLE", "full", database=db)
    assert full.credited_total == Decimal(expected["full"])
    result = adjusted(db, *lines)
    assert sum(line.credited for line in result.lines[:2]) == Decimal(
        expected["family_one_credit"]
    )
    assert result.credited_unrounded == Decimal(expected["adjusted_unrounded"])
    assert (
        main(
            [
                "value",
                *(line.code for line in lines),
                "--release",
                "SAMPLE",
                "--mode",
                "modifier_adjusted",
            ],
            root=tmp_path,
        )
        == 0
    )
    assert f"Credited total: {expected['adjusted_display']}" in capsys.readouterr().out


def reasons(result):
    return {reason.code for reason in result.reasons}


@pytest.mark.parametrize("mode", ["full", "modifier_adjusted"])
def test_single_line_and_nonpricing_modifier(db, mode):
    line = Line("Z0002", ("XS",))
    case = value([line], "SAMPLE", mode, database=db)
    (result,) = case.lines
    assert result.line == line
    assert result.release == case.release == "SAMPLE"
    assert case.mode == mode
    assert isinstance(result.full, Decimal) and isinstance(result.credited, Decimal)
    assert (
        result.full
        == result.credited
        == case.full_total
        == case.credited_total
        == Decimal("2.00")
    )


def test_three_family_members_use_the_same_base_and_keep_input_order(db):
    lines = [Line("Z0003"), Line("Z0002"), Line("Z0004")]
    case = adjusted(db, *lines)
    assert [item.line for item in case.lines] == lines
    assert [item.credited for item in case.lines] == [
        Decimal(2),
        Decimal(1),
        Decimal(4),
    ]
    assert case.full_total == Decimal(9)
    assert case.credited_total == Decimal(7)
    assert "family_above_base" in reasons(case.lines[0])
    assert "family_above_base" not in reasons(case.lines[2])
    assert all(reason.message for item in case.lines for reason in item.reasons)


def test_rank_by_family_total_then_halve_each_contribution(db):
    # The first family has the largest individual item but a lower group total.
    case = adjusted(db, Line("Z0008"), Line("Z0007"), Line("Z0003"), Line("Z0003"))
    assert case.full_total == Decimal(12)
    assert case.credited_total == Decimal("7.25")
    assert [item.credited for item in case.lines] == [
        Decimal("1.75"),
        Decimal("0.50"),
        Decimal(3),
        Decimal(2),
    ]
    assert {"family_above_base", "standard_half"} <= reasons(case.lines[1])
    assert "standard_half" not in reasons(case.lines[2])


def test_family_standard_group_and_exempt_add_on(db):
    case = adjusted(db, Line("Z0002"), Line("Z0003"), Line("Z0006"), Line("Z0009"))
    assert case.credited_total == Decimal("5.25")
    assert case.lines[2].credited == Decimal("0.75")
    assert case.lines[3].credited == case.lines[3].full == Decimal("0.50")
    assert "standard_half" not in reasons(case.lines[3])


def test_units_are_expanded_before_grouping_and_recombined_afterwards(db):
    lines = [Line("Z0008", units=3), Line("Z0006", units=2)]
    full = value(lines, "SAMPLE", "full", database=db)
    assert full.full_total == full.credited_total == Decimal("13.50")
    assert all(item.full == item.credited for item in full.lines)
    case = adjusted(db, *lines)
    assert case.full_total == full.full_total
    assert len(case.lines) == 2
    assert case.lines[0].credited == Decimal("7.50")
    assert case.lines[1].credited == Decimal("1.50")
    assert case.credited_total == Decimal("9.00")
    assert adjusted(db, Line("Z0006", units=3)).credited_total == Decimal("3.00")


@pytest.mark.parametrize(
    "modifier, expected", [("26", "0.25"), ("TC", "0.00"), ("53", "1.25")]
)
def test_specific_pricing_row_including_a_genuine_zero(db, modifier, expected):
    case = adjusted(db, Line("Z0002", ("XS", modifier)))
    assert case.full_total == case.credited_total == Decimal(expected)
    assert "needs_manual_value" not in reasons(case.lines[0])


@pytest.mark.parametrize("mode", ["full", "modifier_adjusted"])
@pytest.mark.parametrize(
    "unknown", [Line("Z0010"), Line("Z9999"), Line("Z0003", ("53",))]
)
def test_unpriced_lines_never_become_zero_or_fall_back_to_a_blank_row(
    db, mode, unknown
):
    case = value([Line("Z0009"), unknown], "SAMPLE", mode, database=db)
    assert case.lines[0].credited == Decimal("0.50")
    missing = case.lines[1]
    assert missing.full is missing.credited is None
    assert "needs_manual_value" in reasons(missing)
    assert case.full_total is case.credited_total is None


def test_status_overrides_numeric_placeholder_and_release_is_exact(db):
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute(
            "UPDATE fee_schedule SET status='C', work_rvu='0.00' WHERE code='Z0009'"
        )
    assert adjusted(db, Line("Z0009")).credited_total is None
    other = value([Line("Z0003")], "OTHER", "full", database=db)
    assert other.lines[0].release == "OTHER"
    assert other.full_total is None


def test_family_increment_floors_at_zero_and_missing_base_needs_review(db):
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("UPDATE fee_schedule SET work_rvu='2.75' WHERE code='Z0001'")
    lines = [Line("Z0003"), Line("Z0002")]
    assert adjusted(db, *lines).credited_total == Decimal(3)
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("DELETE FROM fee_schedule WHERE code='Z0001'")
    case = adjusted(db, *lines)
    assert case.full_total == Decimal(5)
    assert case.credited_total is None
    assert "needs_manual_value" in reasons(case.lines[1])


def test_round_half_up_only_after_adding_unrounded_unit_credits(db):
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("UPDATE fee_schedule SET work_rvu='1.01' WHERE code='Z0001'")
    single = adjusted(db, Line("Z0006"), Line("Z0001"))
    assert single.lines[1].credited == Decimal("0.51")
    assert single.credited_total == Decimal("2.01")
    twice = adjusted(db, Line("Z0006"), Line("Z0001", units=2))
    assert twice.lines[1].credited == Decimal("1.01")
    assert twice.credited_total == Decimal("2.51")
    separate = adjusted(db, Line("Z0006"), Line("Z0001"), Line("Z0001"))
    assert separate.credited_total == twice.credited_total


def test_unknown_credit_mode_rejected(db):
    with pytest.raises(ValueError, match="mode"):
        value([Line("Z0001")], "SAMPLE", "unknown", database=db)


def test_conflicting_pricing_modifiers_require_review(db):
    case = adjusted(db, Line("Z0002", ("TC", "26")))
    assert case.credited_total is None
    assert "needs_manual_value" in reasons(case.lines[0])


def test_standard_groups_can_outrank_families_and_exempt_items_do_not_compete(db):
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("UPDATE fee_schedule SET work_rvu='6.00' WHERE code='Z0006'")
        conn.execute("UPDATE fee_schedule SET work_rvu='9.00' WHERE code='Z0009'")
    case = adjusted(db, Line("Z0002"), Line("Z0003"), Line("Z0006"), Line("Z0009"))
    assert [item.credited for item in case.lines] == [
        Decimal("0.50"),
        Decimal("1.50"),
        Decimal(6),
        Decimal(9),
    ]


def test_value_cli_uses_settings_then_honors_overrides(db, tmp_path, capsys):
    example = (SAMPLE / "settings.example.toml").read_text()
    (db.parent / "settings.toml").write_text(
        example.replace('= "full"', '= "modifier_adjusted"')
    )
    args = ["value", "Z0003x2", "Z0002:26"]
    assert main(args, root=tmp_path) == 0
    output = capsys.readouterr().out
    assert "modifier_adjusted" in output
    assert "Z0003 x2 (SAMPLE)  full 6.00  credited 5.00" in output
    assert "Z0002:26 x1 (SAMPLE)  full 0.25  credited 0.25" in output
    assert "[family_above_base]" in output
    assert "Full total: 6.25" in output and "Credited total: 5.25" in output
    assert main([*args, "--mode", "full"], root=tmp_path) == 0
    assert "Credited total: 6.25" in capsys.readouterr().out
    assert main([*args, "--release", "OTHER"], root=tmp_path) == 0
    output = capsys.readouterr().out
    assert "(OTHER)" in output and "needs manual value" in output
    assert "Full total: incomplete" in output
    assert "Credited total: incomplete" in output


def test_value_cli_default_mode_and_manual_flag(db, tmp_path, capsys):
    assert main(["value", "Z0010", "--release", "SAMPLE"], root=tmp_path) == 0
    output = capsys.readouterr().out
    assert "Credit mode: full" in output
    assert "[needs_manual_value]" in output and "needs manual value" in output
    assert "0.00" not in output


def test_missing_database_gives_load_command(tmp_path, capsys):
    assert main(["value", "Z0001"], root=tmp_path) == 1
    assert "scripts/fetch_refdata.py --release RVU27A" in capsys.readouterr().err
    assert not (tmp_path / "private").exists()
