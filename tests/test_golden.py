"""Use the supplied expectations unchanged with isolated Medicare data."""

import json
from collections import Counter
from pathlib import Path

import pytest

from giwrvu.catalog import load_catalog
from giwrvu.engine.coding import code_case
from giwrvu.engine.models import ActionInstance
from giwrvu.extract.matcher import Matcher
from giwrvu.refdata.fee_schedule import DATABASE_PATH, find_source, load_fee_schedule
from giwrvu.settings import CodingSettings

pytestmark = pytest.mark.refdata
GOLDEN = json.loads(
    (Path(__file__).parent / "golden/golden_cases.json").read_text(encoding="utf-8")
)
OPTIONS = CodingSettings(**GOLDEN["settings"])
CATALOG = load_catalog()
MATCHER = Matcher(CATALOG)


@pytest.fixture(scope="module")
def database(real_ncci):
    refdata = Path(__file__).resolve().parents[1] / "private/refdata"
    release = "RVU27A"
    directory = refdata / release
    try:
        source = find_source(directory if directory.is_dir() else refdata, release)
    except FileNotFoundError:
        pytest.skip("Unpack RVU27A to run golden cases.")
    db = real_ncci / DATABASE_PATH
    load_fee_schedule(source, db, release)
    return db


@pytest.mark.parametrize("source", ["actions", "text"])
@pytest.mark.parametrize("case", GOLDEN["cases"], ids=lambda c: c["id"])
def test_golden(case, source, database):
    if source == "actions":
        actions = [ActionInstance(**item) for item in case["actions"]]
        gaps = []
    else:
        matched = MATCHER.match(case["text"], case["context"])
        actions, gaps = matched.actions, matched.unmapped
    result = code_case(
        actions, CATALOG, OPTIONS, unmapped=gaps, database=database, release="RVU27A"
    )
    assert result.valuation is not None
    assert "check:ncci_unavailable" not in result.flags
    expected = case["expected_lines"]
    assert Counter((line.code, line.units) for line in result.lines) == Counter(
        (item["code"], item["units"]) for item in expected
    )
    remaining = list(result.lines)
    for item in sorted(expected, key=lambda x: -len(x.get("must_have", []))):
        required = {
            OPTIONS.separate_service_modifier if m == "separate_service" else m
            for m in item.get("must_have", [])
        }
        line = next(
            (
                line
                for line in remaining
                if line.code == item["code"]
                and line.units == item["units"]
                and required.issubset(line.modifiers)
            ),
            None,
        )
        assert line is not None, (item, remaining)
        remaining.remove(line)
    assert set(case.get("expected_absorbed", [])) <= {
        a.action_id for a in result.absorbed
    }
    assert set(case.get("expected_flags", [])) <= set(result.flags)
