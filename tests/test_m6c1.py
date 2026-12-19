"""The local development check uses the app reader once and prints only totals."""

import json

import pytest

from giwrvu.catalog import load_catalog
from giwrvu.extract.local_reader import Protocol
from giwrvu.extract.reader import Reading
from giwrvu.settings import PROJECT_ROOT
from scripts.m6c1 import score_once


def test_local_comparison_once_with_alternative_and_union(tmp_path, capsys):
    catalog = load_catalog()
    protocol = Protocol(catalog, PROJECT_ROOT)
    rows = [
        {"id": "1", "context": "colon", "text": "colonoscopy | snare"},
        {"id": "3", "context": "eus", "text": "eus | ercp"},
    ]
    sheets = ["Colonoscopy", "EUS/ERCP"]
    targets = [[{"colon_snare"}, {"colon_emr"}], [{"eus_exam", "ercp_diagnostic"}]]
    calls = []

    class Fake:
        version = "f" * 64

        def read(self, text, context):
            calls.append(context)
            ids = {"colon": "colon_emr", "eus": "eus_exam", "ercp": "ercp_diagnostic"}
            return Reading(frozenset([ids[context]]))

    path = tmp_path / "totals.json"
    args = path, rows, sheets, targets, catalog, protocol, Fake()
    score_once(*args)
    result = json.loads(path.read_bytes())
    assert result["hits"] == {"matcher": 2, "gguf": 2}
    assert result["agreement"] == [1, 1, 0, 0, 1, 0]
    with pytest.raises(FileExistsError):
        score_once(*args)
    assert calls == ["colon", "eus", "ercp"]
    output = capsys.readouterr().out + path.read_text()
    assert all(
        t not in output for t in ("snare", "eus | ercp", "colon_emr", "ercp_diagnostic")
    )
