"""Invented phrases for the general M6b-8 reading rules."""

import pytest

from giwrvu.catalog import load_catalog
from giwrvu.engine.coding import code_match
from giwrvu.engine.resolve import ERCP_DEFAULTS, IMAGE
from giwrvu.extract.display import displayed
from giwrvu.extract.matcher import Matcher
from giwrvu.settings import CodingSettings

CAT = load_catalog()
MATCHER = Matcher(CAT)


def read(text, context="ercp"):
    match = MATCHER.match(text, context)
    return match, displayed(match, CAT)


def code(text, **settings):
    return code_match(MATCHER.match(text, "ercp"), CAT, CodingSettings(**settings))


def test_eus_fallback_keeps_scope_and_spans():
    text = "FNA | NJT | celiac block"
    match, result = read(text, "eus")
    assert result.actions == {"eus_fna", "upper_tube_placement", "eus_injection"}
    tube = next(a for a in match.actions if a.action_id == "upper_tube_placement")
    assert text[slice(*tube.span)] == "NJT"
    assert match.context == "eus"
    assert not match.extra and not match.not_coded


def test_eus_precedes_egd_and_does_not_steal_inference():
    assert read("liver biopsy", "eus")[1].actions == {"eus_fna"}
    assert read("EGD | bx", "eus")[1].actions == {"eus_fna"}
    assert read("njt", None)[0].context == "egd"
    assert "upper_tube_placement" not in read("njt", "colon")[1].actions


def test_eus_fallback_respects_time():
    _, result = read("prior njt | fnb | plan for PEG", "eus")
    assert result.actions == {"eus_fna"}
    assert result.history == {"upper_tube_placement"}
    assert result.planned == {"upper_peg"}


@pytest.mark.parametrize(
    "context,target", [("colon", "colon_emr"), ("egd", "upper_emr")]
)
@pytest.mark.parametrize("phrase", ["uEmR", "underwater EMR"])
def test_emr_aliases_cover_whole_phrase(context, target, phrase):
    raw, result = read(phrase, context)
    assert result.actions == {target}
    assert not raw.unmapped and not raw.extra
    assert next(a.span for a in raw.actions if a.action_id == target) == (
        0,
        len(phrase),
    )


def test_peg_closure_uses_longer_alias_and_same_attributes():
    raw, result = read("EGD | PEG closure", "egd")
    assert result.actions == {"fistula_closure"}

    def closure(match):
        return next(a for a in match.actions if a.action_id == "fistula_closure")

    a = closure(raw)
    b = closure(read("EGD | PEG site closure", "egd")[0])
    assert a.alias_flag == b.alias_flag == "needs:unlisted"
    assert a.attrs == b.attrs


@pytest.mark.parametrize(
    "marker",
    [
        "unable to go past",
        "unable to reach",
        "could not reach",
        "unable to pass",
        "unable to advance",
    ],
)
def test_access_failure_scoped_to_exam(marker):
    for ctx in ("ercp", "egd", "eus", "colon", "sig"):
        raw, result = read(f"normal | {marker} the marker", ctx)
        if ctx == "ercp":
            assert not result.actions and result.not_done == {"ercp_diagnostic"}
            assert raw.interrupted and "needs:incomplete_exam" in raw.flags
        else:
            assert result.actions and not result.not_done
            assert not raw.interrupted and "check:attempted" in raw.flags


@pytest.mark.parametrize("prefix", ["history of", "previous", "plan for"])
def test_other_times_do_not_abort_today(prefix):
    raw, result = read(f"{prefix} unable to pass | ERCP")
    assert not raw.interrupted and result.actions == {"ercp_diagnostic"}


@pytest.mark.parametrize("boundary", ["here for", "presents for", "NOW"])
def test_return_to_today_resumes_aliases(boundary):
    text = f"prior placement, exchange {boundary} removal"
    raw, result = read(text)
    assert result.actions == {"ercp_stent_removal"}
    assert result.history == {"ercp_stent_place", "ercp_stent_exchange"}
    assert raw.history[0].text == "prior placement, exchange"
    assert not raw.extra


@pytest.mark.parametrize("tool", ["bx forcep", "biopsy forceps", "snare", "rat tooth"])
@pytest.mark.parametrize("connector", ["w/", "with"])
def test_removal_tool_is_not_another_action(tool, connector):
    raw, result = read(f"ERCP | removal {connector} {tool}")
    assert result.actions == {"ercp_stent_removal"}
    assert not raw.extra and not raw.not_coded
    assert read("removal with biopsy")[1].actions == {
        "ercp_stent_removal",
        "ercp_biopsy",
    }
    assert "ercp_biopsy" in read("ERCP with biopsy forceps")[1].actions


def test_migration_preserves_separate_placement_and_removal():
    assert read("stent migrated | removal")[1].actions == {"ercp_stent_removal"}
    assert read("stent migrated | stent placement")[1].actions == {"ercp_stent_place"}
    _, result = read(
        "history of stent exchange, now removal | stent migrated | sp removal with biopsy forceps"
    )
    assert result.actions == {"ercp_stent_removal"}
    assert result.history == {"ercp_stent_exchange"}


@pytest.mark.parametrize(
    "text",
    [
        "ERCP | failed cannulation",
        "aborted",
        "unable to advance",
        "unable to pass | attempted sphincterotomy",
    ],
)
def test_no_completed_ercp_gets_no_defaults(text):
    case = code(text)
    assert not set(case.reading["Done"])
    assert not any(
        a.action_id in ERCP_DEFAULTS | {IMAGE} and a.origin == "implied"
        for a in case.actions
    )
    assert "check:default_held" not in case.flags


@pytest.mark.parametrize(
    "text",
    ["ERP", "PD stent", "PD leak", "pancreatic sphincterotomy", "pancreatic duct"],
)
def test_pancreatic_only_retains_explicit_work_and_imaging(text):
    result = code(text)
    assert "check:default_held" in result.flags
    assert any(a.action_id == IMAGE for a in result.actions)
    assert not any(
        a.origin == "implied" and a.action_id in ERCP_DEFAULTS for a in result.actions
    )
    if text == "pancreatic sphincterotomy":
        assert "ercp_sphincterotomy" in result.reading["Done"]
    assert (
        "check:default_held"
        not in code(
            text, ercp_sweep_default=False, ercp_sphincterotomy_default=False
        ).flags
    )


@pytest.mark.parametrize(
    "text",
    [
        "biliary stent | PD leak",
        "CBD | pancreatic sphincterotomy",
        "ERCP | pancreatic mass",
        "prior PD stent | ERCP",
        "plan for PD stent | ERCP",
    ],
)
def test_not_pancreatic_only(text):
    result = code(text)
    assert "check:default_held" not in result.flags
    assert any(a.action_id == "ercp_stone_removal" for a in result.actions)


def test_eus_borrowing_respects_general_findings_and_conflicting_aliases():
    assert read("dilated biliary tree | FNA", "eus")[1].actions == {"eus_fna"}
    assert read("EUS | stent", "eus")[1].actions == {"eus_exam"}
    assert read("EUS | NJT", "eus")[1].actions == {"eus_exam", "upper_tube_placement"}
    assert read("stent", "egd")[1].actions == {"upper_stent"}


def test_held_defaults_are_case_specific_choices(tmp_path):
    import json

    from giwrvu.engine.choices import ReviewError
    from giwrvu.intake import connect, intake
    from giwrvu.review import Review
    from giwrvu.settings import load_settings

    db = tmp_path / "log.db"
    settings = load_settings(example=True)
    review = Review(db, CAT, settings)

    def get(case_id):
        with connect(db) as conn:
            row = conn.execute(
                "SELECT details,reasons FROM cases WHERE case_id=?", (case_id,)
            ).fetchone()
        return {a["action_id"] for a in json.loads(row["details"])}, json.loads(
            row["reasons"]
        )

    for choice in ("yes", "no"):
        i = intake(
            "ERCP | PD leak",
            1,
            "2099-04-05",
            "ercp",
            database=db,
            catalog=CAT,
            settings=settings,
        ).case_ids[0]
        actions, flags = get(i)
        assert "check:default_held" in flags and not (actions & ERCP_DEFAULTS)
        review.change(i, "held_defaults", decision=choice)
        actions, flags = get(i)
        assert "check:default_held" not in flags
        assert actions & ERCP_DEFAULTS == (ERCP_DEFAULTS if choice == "yes" else set())
        with pytest.raises(ReviewError):
            review.change(i, "held_defaults", decision="yes")


def test_guard_uses_display_even_with_a_retained_action():
    from giwrvu.engine.coding import code_case
    from giwrvu.engine.models import ActionInstance

    retained = ActionInstance(
        "ercp_diagnostic", alias_flag="check:negated_or_attempted"
    )
    case = code_case([retained, ActionInstance("eus_exam")], CAT)
    assert not {a.action_id for a in case.actions} & (ERCP_DEFAULTS | {IMAGE})


def test_pancreatic_question_uses_supplied_wording():
    result = code("ERCP | PD leak")
    assert [r.message for r in result.reasons if r.key == "check:default_held"] == [
        "Pancreatic only. Sweep and sphincterotomy were not added. Add them?"
    ]


def test_only_exact_exclusive_upper_patterns_are_borrowed():
    from dataclasses import replace

    from giwrvu.catalog import Alias
    from giwrvu.extract.phrases import AliasIndex, split_phrases

    aliases = [
        Alias(ctx, pattern, action, {}, "", "")
        for ctx, pattern, action in [
            ("egd", "marble", "blue"),
            ("egd", "marble tile", "_indication"),
            ("egd", "slate", "grey"),
            ("sig", "slate", "grey"),
            ("eus", "tile", "green"),
            ("egd", "sun", "red"),
            ("egd", "sun rise", "_indication"),
        ]
    ]
    index = AliasIndex(replace(CAT, aliases=aliases))

    def ids(text):
        (phrase,) = split_phrases(text, "eus", index.vocabulary)
        return [h.alias.action_id for h in index.hits(phrase, "eus")]

    assert ids("marbls") == []
    assert ids("slate") == []
    assert ids("sun rise") == ["_indication"]
    assert ids("marble tile") == ["blue", "green"]
    assert ids("tile marble") == ["green", "blue"]
    assert read("EUS | PEG leak", "eus")[1].actions == {"eus_exam"}
    assert read("FNA NJT", "eus")[1].actions == {"eus_fna", "upper_tube_placement"}


def test_attempt_question_survives_when_an_intervention_includes_the_exam():
    raw, result = read("FNA | unable to advance", "eus")
    assert result.actions == {"eus_fna"}
    assert not result.not_done
    assert "check:attempted" in raw.flags
    assert "needs:incomplete_exam" not in raw.flags


def test_default_choice_on_the_review_card(tmp_path):
    import shutil

    from fastapi.testclient import TestClient

    from giwrvu.settings import PROJECT_ROOT
    from giwrvu.web.app import create_app

    for folder in ("catalog", "sample"):
        shutil.copytree(PROJECT_ROOT / folder, tmp_path / folder)
    db = tmp_path / "log.db"
    with TestClient(create_app(db, root=tmp_path)) as client:
        data = {
            "site_id": "1",
            "service_date": "2099-04-05",
            "context": "ercp",
            "text": "ERCP | PD leak",
        }
        html = client.post("/add", data=data).text
        assert "Pancreatic only." in html and "/review/1/held_defaults" in html
        assert (
            'name="decision" value="yes"' in html
            and 'name="decision" value="no"' in html
        )
        response = client.post(
            "/review/1/held_defaults",
            data={"revision": "0", "decision": "yes"},
            headers={"HX-Request": "true"},
        )
        assert response.status_code == 200 and 'id="queue"' in response.text
        assert "Pancreatic only." not in response.text
        assert "Added by your default" in response.text
