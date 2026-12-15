from pathlib import Path

import pytest

from giwrvu.refdata.ncci import load_unit_limits, ncci_archives

pytestmark = pytest.mark.refdata
QUARTER = "2027Q1"
REFDATA = Path(__file__).resolve().parents[1] / "private/refdata"


def test_practitioner_mue_import(tmp_path):
    _, limits = ncci_archives(REFDATA, QUARTER)
    if not limits.is_file():
        pytest.skip("The 2027Q1 practitioner MUE ZIP is required.")
    assert load_unit_limits(limits, tmp_path / "db", QUARTER) > 0
