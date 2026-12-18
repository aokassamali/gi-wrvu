import sqlite3
from contextlib import closing
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from giwrvu.catalog import load_catalog
from giwrvu.engine.coding import code_case
from giwrvu.engine.models import ActionInstance, CodedLine, Unmapped
from giwrvu.extract.matcher import Matcher
from giwrvu.refdata.fee_schedule import load_fee_schedule
from giwrvu.refdata.ncci import load_ptp_edits, load_unit_limits
from giwrvu.settings import CodingSettings

SAMPLE = Path(__file__).resolve().parents[1] / "sample"
PLACE = "ercp_stent_place"
REMOVE = "ercp_stent_removal"
IMAGE = "ercp_image_interpretation"


@pytest.fixture(scope="module")
def catalog():
    return load_catalog(SAMPLE / "catalog")


@pytest.fixture
def db(tmp_path):
    database = tmp_path / "sample.sqlite"
    load_fee_schedule(SAMPLE / "fee_schedule.csv", database, "SAMPLE")
    load_ptp_edits([SAMPLE / "ptp_edits.csv"], database, "2099Q1")
    load_unit_limits(SAMPLE / "unit_limits.csv", database, "2099Q1")
    return database


def action(name, **attrs):
    return ActionInstance(name, attrs)


@pytest.fixture
def code(catalog):
    def run(*actions, db=None, unmapped=(), **settings):
        # Isolate the inclusion and unit rules from optional ERCP additions.
        settings.setdefault("ercp_sweep_default", False)
        settings.setdefault("ercp_sphincterotomy_default", False)
        return code_case(
            [action(a) if isinstance(a, str) else a for a in actions],
            catalog,
            CodingSettings(**settings),
            unmapped=unmapped,
            database=db,
            release="SAMPLE",
            service_date=date(2099, 1, 1),
        )

    return run


def test_variants_and_unresolved_actions(code):
    result = code("shape", "scope")
    assert [line.code for line in result.lines] == ["Z0007", "Z0006"]
    assert "check:assumed_default" in result.lines[0].flags
    assert result.lines[1].flags == []
    assert code("shape", default_eus_extent="limited").lines[0].code == "Z0008"
    limited = code(action("shape", extent="limited")).lines[0]
    assert limited.flags == ["check:unreviewed"]
    assert code(action("choose", type="new")).lines[0].level == "needs"
    assert "needs:choice" in code("choose").flags
    assert "needs:no_code" in code("blank").flags
    for name in ("choose", "blank", "unknown", action("shape", extent="other")):
        result = code(name)
        assert result.level == "needs" and not result.lines


def test_defaults_and_explicit_imaging(code):
    assert [line.code for line in code("ring").lines] == ["Z0007", "Z0011"]
    image = code(action("ring", duct="pancreatic")).lines[1]
    assert image.code == "Z0012" and image.modifiers == ["26"]
    assert "check:assumed_default" in image.flags
    assert "check:catalog_modifier" not in image.flags
    assert len(code("ring", ercp_image_interpretation_default=False).lines) == 1
    result = code("ring", action(IMAGE, ducts="both"))
    assert [line.code for line in result.lines] == ["Z0007", "Z0012"]
    assert code("ring", IMAGE).lines[1].code == "Z0011"


def test_one_per_technique_keeps_source_spans(code):
    result = code(
        ActionInstance("piece", span=(0, 4)), ActionInstance("piece", span=(6, 10))
    )
    (line,) = result.lines
    assert line.spans == [(0, 4), (6, 10)] and line.units == 1
    assert "repeat_once" in {r.key for r in line.reasons}


@pytest.mark.parametrize("name", [PLACE, "loop"])
def test_per_unit_modifiers_and_distinct_ducts(code, name):
    result = code(
        action(name, count=3),
        separate_service_modifier="XS",
        ercp_image_interpretation_default=False,
    )
    assert [line.modifiers for line in result.lines] == [[], ["XS"], ["XS"]]
    assert all(line.units == 1 for line in result.lines)
    first = action(name, duct="biliary")
    other = action(name, duct="pancreatic")
    result = code(first, first, other, ercp_image_interpretation_default=False)
    assert len(result.lines) == (3 if name == PLACE else 2)
    assert result.lines[-1].modifiers == ["59"]


def test_absorption_always_same_missing_and_distinct(code):
    result = code(
        action("combine", lesion="A"),
        action("piece", lesion="A"),
        action("piece", lesion="B"),
        "extra",
    )
    assert {line.code for line in result.lines} == {"Z0002", "Z0005"}
    assert {a.action_id for a in result.absorbed} == {"piece", "extra"}
    assert all(a.reason.message for a in result.absorbed)
    assert "check:assumed_same_lesion" in code("combine", "piece").flags
    assert "check:assumed_same_duct" in code(PLACE, "ring").flags
    assert not code(
        action(PLACE, duct="biliary"), action("ring", duct="pancreatic")
    ).absorbed


def test_fee_schedule_base_precedes_notes_and_offline_falls_back(code, db):
    assert [a.action_id for a in code("base", "piece").absorbed] == ["base"]
    with closing(sqlite3.connect(db)) as conn, conn:
        # Promote Z0003 to a base, removing its old link back to Z0001.
        conn.execute(
            "UPDATE fee_schedule SET endo_base='', mult_proc='2' WHERE code='Z0003'"
        )
        conn.execute("UPDATE fee_schedule SET endo_base='Z0003' WHERE code='Z0002'")
    result = code("base", "extra", "piece", db=db)
    assert [a.action_id for a in result.absorbed] == ["extra"]
    assert {line.code for line in result.lines} == {"Z0001", "Z0002"}


def test_addon_and_exchange_require_review_not_conversion(code):
    assert "needs:primary" in code("patch", "scope").flags
    assert "needs:primary" not in code("patch", "piece").flags
    remove = action(REMOVE, duct="biliary")
    placed = action(PLACE, duct="biliary")
    result = code(remove, placed, ercp_image_interpretation_default=False)
    assert {line.code for line in result.lines} == {"Z0006", "Z0002"}
    assert all("check:possible_exchange" in line.flags for line in result.lines)
    assert (
        "check:possible_exchange"
        not in code(remove, action(PLACE, duct="pancreatic")).flags
    )


def test_edits_in_both_orders_no_automatic_modifier_without_evidence(code, db):
    for attr in ("lesion", "duct"):
        a, b = action("piece", **{attr: "A"}), action("stamp", **{attr: "B"})
        for ordered in ((a, b), (b, a)):
            result = code(*ordered, db=db, separate_service_modifier="XS")
            assert {line.code: line.modifiers for line in result.lines} == {
                "Z0002": ["XS"],
                "Z0004": [],
            }
            assert result.valuation.full_total == Decimal(6)
    result = code("piece", "stamp", db=db, modifier_51="off")
    assert "check:allowed_with_modifier" in result.flags
    assert not any(line.modifiers for line in result.lines)
    never = code("piece", "extra", db=db)
    assert len(never.lines) == 2
    assert all("needs:never_together" in line.flags for line in never.lines)


def test_aggregate_unit_limit_across_split_lines(code, db):
    result = code(
        action(PLACE, count=2), db=db, ercp_image_interpretation_default=False
    )
    assert len(result.lines) == 2
    assert all("needs:unit_limit_exceeded" in line.flags for line in result.lines)


def test_modifier_51_and_exempt_lines(code, db):
    result = code("stamp", "scope", "patch", "custom", db=db, modifier_51="on")
    assert [line.modifiers for line in result.lines] == [[], ["51"], [], []]
    assert "check:modifier_51" not in result.lines[1].flags
    assert "Added by your default" in [r.message for r in result.lines[1].reasons]
    assert "needs:manual_value" in result.flags
    assert code("stamp", "scope", db=db, modifier_51="off").lines[1].modifiers == []


def test_unlisted_comparator_grouping_and_level(code):
    a = action("custom", site="A")
    result = code(a, a, action("custom", site="B"))
    assert len(result.lines) == 2
    assert all(
        line.comparator == "Z0007" and line.level == "needs" and not line.modifiers
        for line in result.lines
    )
    assert "needs:unlisted" in result.flags


def test_flags_special_actions_and_unmapped(code):
    assert CodedLine("Z0002").level == "clear"
    assert code("piece").lines[0].level == "clear"
    result = code(
        ActionInstance("piece", alias_flag="check:variant"),
        "_included",
        "_incomplete",
        "_indication",
        "_ignore",
    )
    (line,) = result.lines
    assert not line.modifiers and "check:variant" in line.flags
    assert "needs:incomplete_exam" in result.flags and result.level == "needs"
    assert "included" in {r.key for r in result.reasons}
    assert "needs:unmapped" in code("piece", unmapped=[Unmapped("odd", (3, 6))]).flags
    assert all(r.key and r.message for r in result.reasons + line.reasons)


def test_sedation_requires_confirmation_and_time(code):
    assert not code(action("timer", minutes=30)).lines
    assert not code(action("timer", sedation_by_me=True)).lines
    result = code(action("timer", minutes=45, sedation_by_me=True))
    assert [(line.code, line.units) for line in result.lines] == [
        ("Z0013", 1),
        ("Z0014", 2),
    ]


def test_explicit_exclusions_keep_action_and_reason(catalog, code):
    matcher = Matcher(catalog)
    for context, text, reason in [
        ("ercp", "rinse with nothing removed", "nothing_removed"),
        (
            "egd",
            "fix for bleeding caused by the procedure itself",
            "procedure_bleeding",
        ),
    ]:
        matched = matcher.match(text, context)
        # Test the exclusions in isolation from the separately implied base exam.
        result = code(
            *(a for a in matched.actions if a.origin != "implied"),
            ercp_image_interpretation_default=False,
        )
        assert not result.lines
        assert result.actions and reason in {r.key for r in result.reasons}
        complete = code(*matched.actions, ercp_image_interpretation_default=False)
        (base,) = complete.lines
        assert base.action_ids == [
            "ercp_diagnostic" if context == "ercp" else "upper_diagnostic"
        ]
        assert reason in {r.key for r in complete.reasons}
    assert "check:debris_found" in code("rinse").flags
    assert len(code("upper_bleeding_control", "upper_bleeding_control").lines) == 1


@pytest.mark.parametrize(
    "policy, repeat, distinct",
    [
        ("by_situation", "59", "XS"),
        ("59", "59", "59"),
        ("XS", "XS", "XS"),
    ],
)
def test_separate_service_setting_on_repeats_and_pairs(
    code, db, policy, repeat, distinct
):
    config = {
        "separate_service_modifier": policy,
        "ercp_image_interpretation_default": False,
        "saved_defaults": frozenset({"separate_service_modifier"}),
    }
    result = code(action(PLACE, count=2), **config)
    assert [line.modifiers for line in result.lines] == [[], [repeat]]
    for first, second in [("piece", "stamp"), ("stamp", "piece")]:
        result = code(
            action(first, lesion="x"), action(second, lesion="y"), db=db, **config
        )
        assert {line.code: line.modifiers for line in result.lines} == {
            "Z0004": [],
            "Z0002": [distinct],
        }
        assert "check:separate_service" not in result.flags
        assert "saved_default" in [r.key for line in result.lines for r in line.reasons]


def test_exchange_absorbs_only_the_same_duct_in_either_order(code):
    exchange = action("ercp_stent_exchange", duct="x")
    for duct in ("x", "y"):
        place = action(PLACE, duct=duct)
        dilation = action("ercp_dilation", duct="x" if duct == "x" else "z")
        for ordered in [(exchange, place, dilation), (dilation, place, exchange)]:
            result = code(*ordered, ercp_image_interpretation_default=False)
            if duct == "x":
                assert [line.action_ids[0] for line in result.lines] == [
                    "ercp_stent_exchange"
                ]
                assert {a.by for a in result.absorbed} == {"ercp_stent_exchange"}
                assert {a.action_id for a in result.absorbed} == {
                    PLACE,
                    "ercp_dilation",
                }
            else:
                assert {line.action_ids[0] for line in result.lines} == {
                    "ercp_stent_exchange",
                    PLACE,
                    "ercp_dilation",
                }
                assert not result.absorbed


def test_by_situation_does_not_add_a_second_separate_modifier_to_a_repeat(code, db):
    result = code(
        action(PLACE, duct="a", count=2),
        action("stamp", duct="b"),
        db=db,
        separate_service_modifier="by_situation",
        ercp_image_interpretation_default=False,
    )
    assert [line.modifiers for line in result.lines if line.code == "Z0002"] == [
        ["XS"],
        ["59"],
    ]
