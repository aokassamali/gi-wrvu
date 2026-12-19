"""The app can accept cross-context readings without changing training prompts."""

import json

import pytest

from giwrvu.catalog import load_catalog
from giwrvu.extract.local_reader import Protocol
from giwrvu.ml.language import Prompts
from giwrvu.settings import PROJECT_ROOT as ROOT


@pytest.mark.parametrize(
    "context,text,target",
    [
        ("eus", "njt", "upper_tube_placement"),
        ("egd", "lams | gastric bypass", "edge_access"),
        ("ercp", "EGD with snare | ERCP", "upper_snare"),
        ("egd", "EGD with snare | ERCP", "ercp_diagnostic"),
        ("colon", "colonoscopy | flex sig with snare", "sig_snare"),
    ],
)
def test_typed_grammar_covers_matcher_paths(context, text, target):
    catalog = load_catalog()
    p = Protocol(catalog, ROOT)
    query = p.request(text, context)
    body = Prompts(catalog, ROOT / "bench/action_sets.csv").render(
        text, context, long=True
    )
    assert body in query["prompt"]
    assert json.dumps(json.dumps(target)) in query["grammar"]
    raw = json.dumps({"done": [target], "history": [], "not_done": [], "planned": []})
    assert p.decode(raw, context, text).actions == {target}
    assert query["cache_prompt"]


def test_eight_bit_filename_is_separate():
    from scripts.m6c_export import destination

    assert destination("Q8_0").name.endswith("q8_0.gguf")
    assert destination("Q8_0").parent != destination("Q4_K_M").parent


def test_grammar_accepts_performed_and_other_lists_across_catalog():
    from giwrvu.catalog import CONTEXTS
    from giwrvu.extract.display import groups
    from giwrvu.extract.matcher import Matcher

    catalog = load_catalog()
    protocol = Protocol(catalog, ROOT)
    matcher = Matcher(catalog)
    for alias in catalog.aliases:
        for start in CONTEXTS:
            if alias.context not in {start, "any", "egd"}:
                continue
            text = alias.pattern
            if alias.context == "egd" and start == "ercp":
                text = f"EGD with {text} | ERCP"
            emitted = {
                k for _, ids in groups(matcher.match(text, start), catalog) for k in ids
            }
            assert emitted <= protocol.vocabulary_for(text, start)
