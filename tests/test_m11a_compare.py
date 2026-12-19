"""Local comparison safeguards, synthetic notes only."""

from giwrvu.catalog import load_catalog
from giwrvu.settings import PROJECT_ROOT
from scripts.m11a_compare import Unconstrained, choose


def test_unknown_ids_discarded_only_in_unconstrained_reference():
    p = Unconstrained(load_catalog(), PROJECT_ROOT)
    assert "grammar" not in p.request("snare", "colon")
    raw = '{"done":["upper_snare","missing"],"history":[],"not_done":[],"planned":[]}'
    assert p.decode(raw, "colon", "snare").actions == {"upper_snare"}
    assert p.decode("{}", "colon", "snare") is None


def test_threshold_counts_both_keys():
    assert choose({"q4": 152, "free": 156, "q8": 156}) == "q4"
    assert choose({"q4": 152, "free": 155, "q8": 157}) == "q8"
    assert choose({"q4": 152, "free": 157, "q8": 156}) == "free"
