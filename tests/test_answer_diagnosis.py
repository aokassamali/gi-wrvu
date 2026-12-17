import json

import pytest

from giwrvu.ml.language import parse_answer
from giwrvu.reports.diagnosis import diagnose, lenient

IDS = {"piece"}
GOOD = '{"done":["piece"],"history":[],"not_done":[],"planned":[]}'


@pytest.mark.parametrize(
    ("raw", "tokens", "cause"),
    [
        ("\x60\x60\x60json\n" + GOOD + "\n\x60\x60\x60", 29, "fence"),
        (GOOD[:-1], 64, "limit"),
        ("see " + GOOD + " end", 40, "extra"),
        ("<think>ok</think>" + GOOD, 60, "thinking"),
        ('{"done":[]}', 5, "keys"),
        ('["piece"]', 6, "other"),
        ("truncated", 2, "other"),
    ],
)
def test_invalid_classification(raw, tokens, cause):
    assert parse_answer(raw, IDS)[0].abstained
    assert diagnose(raw, IDS, tokens)["class"] == cause
    assert lenient(raw, IDS)[0].abstained == (
        cause not in {"fence", "extra", "thinking"}
    )


def test_first_object_keeps_schema_and_does_not_count_filtered_ids_as_raw_empty():
    assert lenient('{"wrong":[]}' + GOOD, IDS)[0].abstained
    assert lenient('{"done":[],' + GOOD[1:], IDS)[0].abstained
    assert lenient("noise {broken " + GOOD + " trailing", IDS)[0].actions == {"piece"}
    assert diagnose(GOOD.replace('["piece"]', "[]"), IDS, 20)["class"] == "empty"
    assert diagnose(GOOD.replace("piece", "miss"), IDS, 20)["class"] == "valid"
    assert (
        diagnose(
            GOOD.replace('["piece"]', "[]").replace(
                '"history":[]', '"history":["piece"]'
            ),
            IDS,
            20,
        )["class"]
        == "valid"
    )
    assert diagnose(json.dumps({"done": 0}), IDS, 3)["class"] == "keys"


def test_target_budget_counts_chat_end_and_all_labels():
    from giwrvu.reports.diagnosis import target_budget

    def tokenizer(texts, **kwargs):
        assert kwargs == {"add_special_tokens": False}
        assert texts == [GOOD, GOOD]
        return {"input_ids": [[1] * 63, [1] * 64]}

    rows = [{"labels": json.loads(GOOD)}] * 2
    assert target_budget(tokenizer, rows) == (65, 1)


def test_pilot_nonempty_done_uses_valid_denominator_and_counts_unknown_separately():
    from giwrvu.reports.diagnosis import pilot_report

    answers = {
        "a": GOOD,
        "b": GOOD.replace("piece", "absent"),
        "c": GOOD.replace('["piece"]', "[]"),
        "d": "broken",
    }
    state = {
        "answers": {"with_type": answers},
        "metrics": {"with_type": {"exact": 1}},
        "train_seconds": 1,
        "predict_seconds": 2,
        "seconds": 4,
        "peak_mib": 700,
    }
    text = pilot_report(state, [{"id": i} for i in reversed(answers)], IDS)
    assert "3/4 (75.00%)" in text
    assert "2/3 (66.67%)" in text
    assert "1/3 (33.33%)" in text
    assert "1/4 (25.00%)" in text
    assert text.index("broken") < text.index(GOOD)
