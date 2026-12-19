"""M6b-6 checks use fake runs and synthetic labels only."""

from decimal import Decimal
from types import SimpleNamespace

import pytest

from scripts.runpod import common, control


def test_v21_4b_is_an_isolated_single_fit_with_frozen_inputs(tmp_path):
    (job,) = common.plan("v21-4b")
    assert job.name == "qwen35_4b" and job.size == 20_000
    assert job.long and job.quantized and job.rate == 0.0002
    assert job.key == "qwen35_4b_v21_ft20k_long"
    assert job.adapter(tmp_path).parent == tmp_path / "private/models/m6b6"
    assert job.key not in {r.key for r in [*common.plan("20k"), common.V21]}
    assert common.names("v21-4b") == common.names("v21")
    assert common.plan("v21") == [common.V21]
    with pytest.raises(ValueError):
        common.plan("v21-4b", common.V21.key)
    rows = [{"style": key} for key in ("bar", "exam_only_bare", "bare")]
    assert common.by_mode(job, rows) == {"with_type": rows, "without_type": rows[:1]}
    template = SimpleNamespace(lists={}, ids={"blue"})
    score = common.scorer(job, template, {})
    row = {
        **rows[0],
        "id": "a",
        "context": "egd",
        "phrases": [],
        "gold_actions": [],
        "history_actions": [],
        "not_done_actions": [],
        "planned_actions": [],
    }
    result = score("with_type", [row], {"a": "invalid"})
    assert result["invalid"] == 1 and result["exact"] == 0
    assert "Overall" in result["groups"]


def test_v21_4b_separate_caps_and_single_gpu():
    def plan(hours, price="0.59", gpu="NVIDIA A40", spent=10):
        return control.request(
            "v21-4b",
            gpu,
            "CA-MTL-1",
            Decimal(price),
            hours,
            1_800_000_000,
            "a" * 64,
            Decimal(spent),
        )["body"]

    pod = plan(14)
    assert pod["env"]["M6B2_SECONDS"] == "50400" and pod["stopAt"] == control.utc(
        1_800_050_400
    )
    assert pod["gpu"]["count"] == 1 and pod["ports"] == ["22/tcp"]
    assert pod["disk"] == 40 and pod["mounts"] == {
        "persistent": {"size": 60, "path": "/workspace"}
    }
    for bad in (
        {"hours": 15},
        {"hours": 14, "price": "0.63"},
        {"hours": 10, "gpu": "NVIDIA GeForce RTX 4090"},
        {"hours": 14, "spent": 35},
    ):
        with pytest.raises(ValueError):
            plan(**bad)
    with pytest.raises(ValueError):
        control.request(
            "v21",
            "NVIDIA A40",
            "CA-MTL-1",
            Decimal("0.59"),
            14,
            1_800_000_000,
            "b" * 64,
        )


@pytest.mark.parametrize("cycle", ["v21", "v21-4b"])
def test_v21_progress_displays_the_eligible_validation_total(cycle):
    from scripts.runpod import progress

    jobs = common.plan(cycle)
    key = jobs[0].key
    status = {
        "manifest": "sample",
        "status": "running",
        "jobs": {key: "running"},
        "progress": {key: [20_000, 500, 200]},
    }
    for doc in progress.render(jobs, status, "sample", "12:34 PST"):
        assert "700 / 952 validated" in doc
        assert "452 without type" in doc and "Validating" in doc
    status["progress"][key][2] = 453
    with pytest.raises(ValueError):
        progress.render(jobs, status, "sample", "12:34 PST")
