"""M6b-5 examples supplied by the maintainer."""

import pytest

from giwrvu.catalog import load_catalog
from giwrvu.extract.display import displayed
from giwrvu.extract.matcher import Matcher

CATALOG = load_catalog()
MATCHER = Matcher(CATALOG)


@pytest.mark.parametrize(
    "ctx,text,done,history",
    [
        ("ercp", "post sphincterotomy bleed", "ercp_diagnostic", "ercp_sphincterotomy"),
        (
            "ercp",
            "post sphincterotomy bleed | ERCP | Placement",
            "ercp_stent_place",
            "ercp_sphincterotomy",
        ),
        (
            "ercp",
            "post ampullectomy bleed | ERCP | Exchange",
            "ercp_stent_exchange",
            "ampullectomy",
        ),
        (
            "ercp",
            "chronic pancreatitis (PD stent) | ERCP | Exchange | Sweep",
            "ercp_stent_exchange ercp_stone_removal",
            "",
        ),
        (
            "ercp",
            "stones, indwelling CBD stent | ERCP | Exchange | Sweep",
            "ercp_stent_exchange ercp_stone_removal",
            "",
        ),
        ("egd", "peg fistula closure", "fistula_closure", ""),
        ("egd", "achalasia sp poem 2019", "upper_diagnostic", "poem"),
        ("egd", "ulcer bleed | clip and epinephrine", "upper_bleeding_control", ""),
        ("ercp", "sphincterotomy bleed", "ercp_diagnostic", "ercp_sphincterotomy"),
        (
            "ercp",
            "post sphincterotomy bleeding",
            "ercp_diagnostic",
            "ercp_sphincterotomy",
        ),
        (
            "ercp",
            "post sphincterotomy pancreatitis",
            "ercp_diagnostic",
            "ercp_sphincterotomy",
        ),
        (
            "ercp",
            "post sphincterotomy perforation",
            "ercp_diagnostic",
            "ercp_sphincterotomy",
        ),
        ("ercp", "PD stent in place", "ercp_diagnostic", ""),
        ("egd", "peg site", "upper_diagnostic", ""),
        ("egd", "peg site closure", "fistula_closure", ""),
        ("egd", "ulcer bleed | clip", "upper_bleeding_control", ""),
        (
            "ercp",
            "post sphincterotomy bleed | hemostasis",
            "upper_bleeding_control",
            "ercp_sphincterotomy",
        ),
        ("ercp", "ERCP | (PD stent)", "ercp_stent_place", ""),
    ],
)
def test_diagnosis(ctx, text, done, history):
    result = MATCHER.match(text, ctx, case_year=2025)
    reading = displayed(result, CATALOG)
    assert reading.actions == set(done.split())
    assert reading.history == set(history.split())
    for span in result.history:
        assert span.text == text[slice(*span.span)]


@pytest.mark.parametrize("suffix", ["2025", "2026", "| 2019", "12019"])
def test_year_must_precede_case_and_be_in_scope(suffix):
    match = MATCHER.match("achalasia sp poem " + suffix, "egd", case_year=2025)
    assert displayed(match, CATALOG).actions == {"poem"}


def test_diagnostic_words_are_not_other_actions_for_sp_timing():
    raw = MATCHER.match("post sphincterotomy bleed | ERCP | sp placement", "ercp")
    result = displayed(raw, CATALOG)
    assert result.actions == {"ercp_stent_place"}
    assert result.history == {"ercp_sphincterotomy"}


def test_specific_clip_alias_keeps_its_catalog_meaning():
    result = MATCHER.match("ulcer bleed | clip for marking", "egd")
    assert displayed(result, CATALOG).actions == {"upper_diagnostic"}


def test_diagnosis_does_not_hide_a_longer_control_alias():
    result = MATCHER.match("post peg bleeding control", "egd")
    reading = displayed(result, CATALOG)
    assert reading.actions == {"upper_bleeding_control"}
    assert reading.history == {"upper_peg"}
