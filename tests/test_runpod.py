"""Offline tests for the synthetic-only Pod workflow. Never call a provider."""

import json
from decimal import Decimal

import pytest

from scripts.runpod import common, control, guard, runner


def test_only_five_after_comparison_and_separate_50k():
    jobs = common.plan("20k")
    assert [r.key for r in jobs] == [
        "qwen35_08b_ft5k_long",
        "minicpm5_2b_ft5k_long",
        "qwen35_08b_ft20k_long",
        "qwen35_4b_ft20k_long",
        "gemma4_e2b_ft20k_long",
        "minicpm5_2b_ft20k_long",
        "qwen35_4b_ft20k",
    ]
    assert all(r.rate == 0.0002 for r in jobs)
    assert [r.quantized for r in jobs] == [False, True, False, True, True, True, True]
    with pytest.raises(ValueError):
        common.plan("50k")
    assert common.plan("50k", jobs[3].key)[0].key == "qwen35_4b_ft50k_long"
    with pytest.raises(ValueError):
        common.plan("50k", jobs[0].key)


@pytest.mark.parametrize(
    "score,passed", [(823, False), (824, True), (864, True), (904, True), (905, False)]
)
def test_strict_comparison_gate(score, passed):
    assert common.comparable((score // 2, score - score // 2)) is passed


def test_allowlist_and_changed_input_rejected(tmp_path):
    names = common.names("20k")
    assert "bench/out/train-20000.jsonl" in names
    assert "bench/out/validation-500.jsonl" in names
    assert not any(
        s in n
        for n in names
        for s in (
            "private",
            "settings",
            "test",
            "50000",
            ".git",
            "sqlite",
            "phrases",
            "catalog/",
        )
    )
    entry = tmp_path / "a"
    entry.write_bytes(b"exact")
    manifest = {"a": common.sha(b"exact")}
    common.verify_files(tmp_path, manifest, {"a"})
    with pytest.raises(ValueError):
        common.verify_files(tmp_path, {**manifest, "extra": "0"}, {"a"})
    entry.write_bytes(b"changed")
    with pytest.raises(ValueError):
        common.verify_files(tmp_path, manifest, {"a"})
    entry.rename(tmp_path / "other")
    entry.symlink_to(tmp_path / "other")
    with pytest.raises(ValueError):
        common.verify_files(tmp_path, manifest, {"a"})


def test_strict_approved_plan(tmp_path):
    now = 1_900_000_000
    request = control.request(
        "20k", "NVIDIA RTX A5000", "US-IL-1", Decimal("0.27"), 24, now, "a" * 64
    )
    body = request["body"]
    assert body["cloud"] == "SECURE" and body["gpu"]["count"] == 1
    assert body["gpu"]["minCudaVersion"] == "13.2"
    assert body["disk"] == 40 and body["mounts"] == {
        "persistent": {"path": "/workspace", "size": 60}
    }
    assert body["ports"] == ["22/tcp"] and not body["startJupyter"] and body["startSsh"]
    assert body["restarts"] == {"policy": "NEVER", "terminateOnExit": False}
    assert body["stopAt"] == control.utc(now + 86400)
    assert "queue" not in body and "spot" not in body
    with pytest.raises(ValueError):
        control.request(
            "20k", "NVIDIA RTX A5000", "US-IL-1", Decimal("0.94"), 12, now, "a" * 64
        )
    with pytest.raises(ValueError):
        control.request(
            "20k", "NVIDIA RTX A5000", "US-IL-1", Decimal("0.27"), 90, now, "a" * 64
        )
    with pytest.raises(ValueError):
        control.request(
            "50k",
            "NVIDIA RTX A5000",
            "US-IL-1",
            Decimal("0.89"),
            16,
            now,
            "a" * 64,
            spent=Decimal(29),
        )


def test_isolated_process_limit_and_shared_base():
    jobs = common.plan("20k")
    assert not runner.can_start(jobs[6], [jobs[3]], 3, 48000, 40000, 100000)
    assert not runner.can_start(jobs[3], [jobs[2]], 3, 16000, 15000, 80000)
    assert not runner.can_start(jobs[3], [jobs[2]], 1, 48000, 35000, 100000)
    assert runner.can_start(jobs[3], [jobs[2]], 2, 48000, 35000, 100000)
    assert not runner.can_start(jobs[4], jobs[1:4], 3, 80000, 50000, 120000)


def test_watchdog_stops_on_failure_and_keeps_secrets_out_of_children(monkeypatch):
    events = []
    monkeypatch.setenv("RUNPOD_API_KEY", "synthetic")
    monkeypatch.setenv("RUNPOD_POD_ID", "podabc123")
    monkeypatch.setenv("HF_TOKEN", "synthetic")

    def fail(pod, key):
        assert "RUNPOD_API_KEY" not in guard.child_env()
        assert "HF_TOKEN" not in guard.child_env()
        raise ValueError

    monkeypatch.setattr(guard, "serve", fail)
    monkeypatch.setattr(guard, "stop", lambda pod, key: events.append(pod))
    with pytest.raises(ValueError):
        guard.main()
    assert events == ["podabc123"]


def test_bounded_deadline_and_download_only():
    now = 1_900_000_000
    assert guard.seconds_left(now + 7200, now, 60) == 60
    assert guard.seconds_left(now + 360, now, 1800) <= 360
    assert guard.seconds_left(now - 1, now, 1800) <= 0
    assert control.validate_remote("203.0.113.1", 2456, "a" * 64)
    with pytest.raises(ValueError):
        control.validate_remote("host; echo no", 2456, "a" * 64)


def test_reject_extra_results_and_corruption(tmp_path):
    run = common.plan("20k")[0]
    names = common.artifacts(run)
    assert all("resume.pt" not in n for n in names)
    assert any(n.endswith("adapter_model.safetensors") for n in names)
    for name in names:
        target = tmp_path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"ok")
    hashes = {n: common.sha(b"ok") for n in names}
    common.verify_files(tmp_path, hashes, names)
    with pytest.raises(ValueError):
        common.verify_files(tmp_path, {**hashes, "../secret": "x"}, names)
    with pytest.raises(ValueError):
        common.verify_files(tmp_path, {**hashes, next(iter(names)): "x"}, names)


def test_queue_gate_and_failure_policy():
    jobs = common.plan("20k")
    attempts = []

    class Job:
        def poll(self):
            return 0

    def launch(job):
        attempts.append(job)
        return Job()

    def queue(scores):
        return runner.schedule(
            jobs,
            1,
            launch,
            lambda job, code: scores.get(job, (400, 400)),
            lambda: False,
            sleep=lambda _: None,
        )

    assert queue({jobs[0]: (410, 413)}) == "comparison_failed"
    assert attempts == jobs[:1]
    attempts.clear()
    assert queue({jobs[0]: (448, 416), jobs[1]: (427, 426)}) == "comparison_failed"
    assert attempts == jobs[:2]
    attempts.clear()
    assert (
        queue({jobs[0]: (448, 416), jobs[1]: (447, 447), jobs[2]: None})
        == "failed_jobs"
    )
    assert attempts == jobs


def test_delivery_is_pinned_and_resume_preserves_checkpoint(tmp_path):
    import io

    from scripts.runpod import bundle, channel

    manifest = {"cycle": "20k", "winner": None, "files": {}}
    for name in common.names("20k"):
        item = tmp_path / name
        item.parent.mkdir(parents=True, exist_ok=True)
        item.write_bytes(b"synthetic")
        manifest["files"][name] = common.sha(b"synthetic")
    blob = json.dumps(manifest).encode()
    digest = common.sha(blob)
    (tmp_path / "manifest.json").write_bytes(blob)
    src = tmp_path.rename(tmp_path.parent / digest)
    data = bundle.archive(src)
    dest = src / "mock-pod"
    channel.install(dest, digest, io.BytesIO(data))
    guard.verify(dest, digest)
    (dest / "checkpoint").write_bytes(b"resume")
    channel.install(dest, digest, io.BytesIO(data))
    assert (dest / "checkpoint").read_bytes() == b"resume"
    with pytest.raises(ValueError):
        channel.install(dest, "0" * 64, io.BytesIO(data))
    (dest / common.VALID).write_bytes(b"corrupt")
    with pytest.raises(ValueError):
        guard.verify(dest, digest)


def test_self_stop_requests_stop_only(monkeypatch):
    seen = []

    class Connection:
        status = 202

        def request(self, verb, path, payload, headers):
            seen.append((verb, path, json.loads(payload)))

        def getresponse(self):
            return self

        def close(self):
            pass

    monkeypatch.setattr(
        guard.http.client, "HTTPSConnection", lambda host, timeout: Connection()
    )
    guard.stop("synthetic", "unused")
    assert seen == [("POST", "/v2/pods/synthetic/action", {"action": "stop"})]


def test_host_identity_and_download_scope():
    import base64
    import hashlib

    from scripts.runpod import transfer

    key = b"synthetic"
    scan = "example ssh-ed25519 " + base64.b64encode(key).decode()
    fingerprint = "SHA256:" + base64.b64encode(
        hashlib.sha256(key).digest()
    ).decode().strip("=")
    assert transfer.host_key(scan, fingerprint) == scan
    with pytest.raises(ValueError):
        transfer.host_key(scan, "different")
    jobs = common.plan("20k")
    receipt = {
        "manifest": "a",
        "jobs": {jobs[0].key: "finished"},
        "status": "failed_jobs",
        "files": dict.fromkeys(common.artifacts(jobs[0]) | {"report.md"}, "hash"),
    }
    assert len(transfer.result_files(receipt, "a", jobs)) == 4
    receipt["status"] = "complete"
    with pytest.raises(ValueError):
        transfer.result_files(receipt, "a", jobs)
    receipt["status"] = "failed_jobs"
    receipt["files"]["../bad"] = "hash"
    with pytest.raises(ValueError):
        transfer.result_files(receipt, "a", jobs)


def test_start_for_retrieval_has_short_hard_stop():
    assert control.retrieval("fake", Decimal("0.89"), Decimal(36), 1900000000) == {
        "id": "fake",
        "body": {"action": "start", "stopAt": control.utc(1900000900)},
    }
    with pytest.raises(ValueError):
        control.retrieval("fake", Decimal("0.89"), Decimal("39.99"), 1900000000)


def test_published_report_and_strict_gate(tmp_path):
    from dataclasses import asdict

    from giwrvu.ml import stage_a, sweep

    job = common.GATE
    record = sweep.initial(job, "b")
    record.update(
        complete=True,
        trained=True,
        manifest="a",
        device="Example GPU",
        trained_notes=5000,
        steps=625,
        train_seconds=123,
        seconds=145,
        run=asdict(job),
    )
    for mode, count in zip(stage_a.MODES, (448, 416), strict=True):
        record["answers"][mode] = {str(i): "synthetic" for i in range(500)}
        record["metrics"][mode] = {"cases": 500, "exact": count}
    assert common.comparable(common.counts(job, record, "a"))
    stage_a.save(tmp_path / job.key / "record.json", record)
    report = runner.make_report(
        tmp_path, [job], {"jobs": {job.key: "finished"}, "status": "complete"}
    )
    assert "86.4%" in report and "Train s (Example GPU)" in report
    record["micro"] = 8
    with pytest.raises(ValueError):
        common.counts(job, record, "a")


def test_job_pause_stops_new_launches():
    import signal

    signals = []

    class Pausing:
        def send_signal(self, sig):
            signals.append(sig)

        def poll(self):
            return 75 if signals else None

    pauses = iter([False, True])
    assert (
        runner.schedule(
            common.plan("20k"),
            3,
            lambda _: Pausing(),
            lambda *_: None,
            lambda: next(pauses),
            sleep=lambda _: None,
            resources=lambda: (48000, 44000, 50000),
        )
        == "paused"
    )
    assert signals == [signal.SIGINT, signal.SIGINT]


def test_result_round_trip_with_fake_tensors(tmp_path, monkeypatch):
    import io
    import tarfile

    torch = pytest.importorskip("torch")
    from safetensors.torch import save_file

    from giwrvu.ml import stage_a, sweep
    from scripts.runpod import bundle, transfer

    # Exercise the same adapter, provenance and answer checks on a tiny fake return.
    job = common.GATE
    payload = tmp_path / "payload"
    output = tmp_path / "worker"
    folder = output / job.key
    folder.mkdir(parents=True)
    state = sweep.initial(job, "signature")
    state.update(
        complete=True,
        trained=True,
        manifest=payload.name,
        device="Example GPU",
        hardware={"gpu": "Example GPU"},
        validation_sample=common.SAMPLE,
        hashes={},
        trained_notes=5000,
        steps=625,
    )
    for mode in stage_a.MODES:
        state["answers"][mode] = {str(i): "synthetic" for i in range(500)}
        state["metrics"][mode] = {"cases": 500, "exact": 432}
    stage_a.save(folder / "record.json", state)
    (folder / "adapter_config.json").write_text(
        json.dumps(
            {
                "peft_type": "LORA",
                "r": 8,
                "lora_alpha": 16,
                "target_modules": ["q_proj", "v_proj"],
            }
        )
    )
    save_file(
        {
            "q_proj.lora_A.weight": torch.ones((8, 12)),
            "q_proj.lora_B.weight": torch.ones((12, 8)),
        },
        folder / "adapter_model.safetensors",
    )
    (output / "report.md").write_text("Synthetic")
    names = common.artifacts(job) | {"report.md"}
    info = {
        "manifest": payload.name,
        "status": "failed_jobs",
        "jobs": {job.key: "finished"},
        "files": {n: common.sha((output / n).read_bytes()) for n in names},
    }

    class Prompts:
        ids = frozenset()

    monkeypatch.setattr(bundle, "ROOT", tmp_path)
    monkeypatch.setattr(common, "inputs", lambda _: (Prompts(), {}, []))
    monkeypatch.setattr(common, "training", lambda *_: ([], "signature"))
    monkeypatch.setattr(stage_a, "summarize", lambda *_: {"cases": 500, "exact": 432})

    early = {n: digest for n, digest in info["files"].items() if "/adapter_" in n}

    def exchange(action, requested):
        assert action == "pull" and set(requested) in (names, early.keys())
        blob = io.BytesIO()
        with tarfile.open(mode="w:", fileobj=blob) as tar:
            for name in requested:
                tar.add(output / name, arcname=name)
        return blob.getvalue()

    receive = tmp_path / "receive"
    receive.mkdir()
    manifest = {"cycle": "20k", "winner": None, "files": {}}
    partial = {"manifest": payload.name, "ready": {job.key: early}}
    transfer.early_copy(payload, manifest, partial, exchange, tmp_path / "early")
    assert len(list((tmp_path / "results").rglob(job.key + ".json"))) == 1
    assert not list((tmp_path / "results").rglob("verified.json"))
    transfer.pull(payload, manifest, info, exchange, receive)
    assert len(list((tmp_path / "results").rglob("verified.json"))) == 1
    (output / "report.md").write_text("Corrupt")
    with pytest.raises(ValueError, match="Hash mismatch"):
        transfer.pull(payload, manifest, info, exchange, tmp_path / "again")


def test_deadline_signals_pause_then_stops_own_queue(tmp_path, monkeypatch):
    import signal

    events = []

    class Process:
        pid = 123

        def poll(self):
            return None

    marker = tmp_path / "pause"
    times = iter([10, 100, 240])
    monkeypatch.setattr(guard, "PAUSE", marker)
    monkeypatch.setattr(guard.time, "monotonic", lambda: next(times))
    monkeypatch.setattr(guard.time, "sleep", lambda _: events.append(marker.exists()))
    monkeypatch.setattr(guard.os, "killpg", lambda pid, sig: events.append((pid, sig)))
    guard.watch(Process(), 280)
    assert events == [False, True, (123, signal.SIGKILL)]


@pytest.mark.parametrize(
    "score,passed", [(853, False), (854, True), (894, True), (934, True), (935, False)]
)
def test_second_gate(score, passed):
    assert (
        common.comparable((score // 2, score - score // 2), common.NF4_GATE) is passed
    )


def test_two_parallel_gates_then_three_jobs_in_order():
    jobs = common.plan("20k")
    active = set()
    starts = []
    peaks = []

    class Job:
        def __init__(self, job):
            self.job = job
            self.remaining = 3 if job == common.NF4_GATE else 1

        def poll(self):
            self.remaining -= 1
            return 0 if self.remaining <= 0 else None

    def launch(job):
        if job.size == 20000:
            assert not active.intersection(common.GATES)
        starts.append(job)
        active.add(job)
        peaks.append(len(active))
        return Job(job)

    def finish(job, code):
        active.remove(job)
        return (447, 447) if job == common.NF4_GATE else (448, 416)

    outcome = runner.schedule(
        jobs,
        3,
        launch,
        finish,
        lambda: False,
        resources=lambda: (48000, 35000, 60000),
        sleep=lambda _: None,
    )
    assert starts == jobs and outcome == "complete" and max(peaks) == 3
    assert not runner.can_start(jobs[4], jobs[2:4], 3, 48000, 21000, 60000)


def test_own_pod_deadline_check_uses_stop_identity(monkeypatch):
    response = {"id": "self", "stopAt": control.utc(1900003600)}
    seen = []

    class Request:
        status = 200

        def request(self, method, url, headers):
            assert headers["Authorization"] == "Bearer synthetic"
            seen.append((method, url))

        def getresponse(self):
            return self

        def read(self):
            return json.dumps(response).encode()

        def close(self):
            pass

    monkeypatch.setattr(
        guard.http.client, "HTTPSConnection", lambda *args, **kw: Request()
    )
    assert guard.authenticate("self", "synthetic", 1900000000, 3600) == 1900003600
    assert seen == [("GET", "/v2/pods/self")]
    for field, value in [
        ("id", "other"),
        ("stopAt", None),
        ("stopAt", control.utc(1900003601)),
        ("stopAt", control.utc(1899999900)),
    ]:
        with pytest.raises(ValueError), monkeypatch.context() as patch:
            patch.setitem(response, field, value)
            guard.authenticate("self", "synthetic", 1900000000, 3600)


def test_gpu_gemma_placement_verified_for_both_phases(monkeypatch):
    from types import SimpleNamespace

    from giwrvu.ml import sweep

    run = next(j for j in common.plan("20k") if j.name == "gemma4_e2b")
    state = {"quantized": True, "gemma_gpu_table": True}
    weight = SimpleNamespace(device="cuda:0")
    model = SimpleNamespace(
        model=SimpleNamespace(embed_tokens_per_layer=SimpleNamespace(weight=weight))
    )

    def load(root, name, quantized, *, gemma_gpu_table):
        assert quantized and gemma_gpu_table
        return model, None

    monkeypatch.setattr(sweep, "load", load)
    for phase in ["training", "validation"]:
        sweep.load_base(None, run, state, phase)
        assert state["per_layer_embedding"][phase] == "cuda:0"
    weight.device = "cpu"
    with pytest.raises(ValueError):
        sweep.load_base(None, run, state, "training")


def test_live_download_is_limited_to_published_artifacts():
    from scripts.runpod import transfer

    jobs = common.plan("20k")
    names = common.artifacts(jobs[0])
    info = {
        "manifest": "ok",
        "status": "running",
        "jobs": {jobs[0].key: "finished", jobs[1].key: "running"},
        "files": dict.fromkeys(names, "hash"),
    }
    with pytest.raises(ValueError):
        transfer.result_files(info, "ok", jobs)
    assert transfer.result_files(info, "ok", jobs, finished_only=True) == names
    info["files"][jobs[1].key + "/record.json"] = "none"
    with pytest.raises(ValueError):
        transfer.result_files(info, "ok", jobs, finished_only=True)


def test_progress_separates_gates_training_and_validation():
    from scripts.runpod import progress

    jobs = common.plan("20k")
    info = {
        "manifest": "example",
        "status": "running",
        "jobs": {r.key: "finished" for r in jobs[:3]},
        "progress": {r.key: [r.size, 500, 500] for r in jobs[:3]},
    }
    info["jobs"].update({r.key: "running" for r in jobs[3:6]})
    info["progress"][jobs[3].key] = [20000, 500, 125]
    info["progress"][jobs[4].key] = [10240, 0, 0]
    info["progress"][jobs[5].key] = [0, 0, 0]
    markdown, html = progress.render(jobs, info, "example", "12:34 PST")
    for doc in (markdown, html):
        assert "50,240 / 100,000" in doc and "50.2%" in doc
        assert "625 / 1,000" in doc and "Waiting" in doc
        assert "MiniCPM5" in doc and "12:34 PST" in doc
        assert "86.4%" not in doc
    assert 'http-equiv="refresh"' in html
    with pytest.raises(ValueError):
        progress.render(jobs, info, "different", "12:34 PST")
    stale, _ = progress.render(jobs, info, "example", "12:34 PST", offline=True)
    assert "Last known" in stale


def test_recovery_only_boot_cannot_start_training():
    from scripts.runpod import recovery

    patch = recovery.request("example")
    assert patch["id"] == "example" and set(patch["body"]) == {"entrypoint", "cmd"}
    command = patch["body"]["cmd"][0]
    compile(command, "retrieve", "exec")
    assert "m6b2.go" not in command and "setup.sh" not in command
    assert "stop(pod, key)" in command
    assert "sshd" in command and "subprocess.Popen" in command
    assert "terminate" not in command and "time.monotonic" in command


def test_completion_waits_for_verified_download_with_bounded_grace(
    monkeypatch, tmp_path
):
    seen = []
    path = tmp_path / "done"
    monkeypatch.setattr(guard.time, "monotonic", lambda: len(seen))
    monkeypatch.setattr(guard.time, "sleep", lambda _: seen.append(1))
    assert not guard.wait_for_copy(path, 65)
    assert len(seen) == 5
    path.touch()
    assert guard.wait_for_copy(path, 100)
    assert len(seen) == 5


def test_acknowledge_only_after_verified_local_copy(tmp_path, monkeypatch):
    from scripts.runpod import transfer

    attempts = []
    info = {"status": "complete", "files": {"report.md": "a"}}

    def exchange(action, options=None):
        attempts.append(action)
        return json.dumps(info).encode()

    def fail(*_):
        raise ValueError

    monkeypatch.setattr(transfer, "pull", fail)
    with pytest.raises(ValueError):
        transfer.collect_once(tmp_path, {}, exchange, tmp_path)
    assert attempts == ["status"]
    monkeypatch.setattr(transfer, "pull", lambda *_: attempts.append("verified"))
    assert transfer.collect_once(tmp_path, {}, exchange, tmp_path)
    assert attempts[-3:] == ["status", "verified", "received"]
    info["status"] = "running"
    assert not transfer.collect_once(tmp_path, {}, exchange, tmp_path)
    assert attempts[-1] == "status"


def test_short_replacement_is_only_preapproved_fit():
    runs = common.plan("short")
    assert len(runs) == 1
    run = runs[0]
    assert run.key == "qwen35_4b_ft20k" and run.quantized and not run.long
    assert sorted(x for x in common.names("short") if x.endswith(".jsonl")) == [
        "bench/out/train-20000.jsonl",
        "bench/out/validation-500.jsonl",
    ]
    control.request(
        "short",
        "NVIDIA A40",
        "CA-MTL-1",
        Decimal("0.59"),
        2,
        1900000000,
        "a" * 64,
        Decimal(8),
    )
    for h, price, gpu in (
        (3, "0.59", "NVIDIA A40"),
        (2, "0.61", "NVIDIA A40"),
        (2, "0.59", "NVIDIA RTX A6000"),
    ):
        with pytest.raises(ValueError):
            control.request(
                "short",
                gpu,
                "CA-MTL-1",
                Decimal(price),
                h,
                1900000000,
                "a" * 64,
                Decimal(8),
            )


def test_publish_adapter_during_validation(tmp_path):
    from giwrvu.ml import stage_a
    from scripts.runpod import channel

    job = common.plan("short")[0]
    folder = job.adapter(tmp_path)
    folder.mkdir(parents=True)
    for name in ("adapter_config.json", "adapter_model.safetensors"):
        (folder / name).write_bytes(b"safe")
    out = tmp_path / common.RESULTS
    stage_a.save(out / "status.json", {"jobs": {job.key: "running"}})
    stage_a.save(
        out / job.key / "record.json",
        {"answers": {"with_type": {}, "without_type": {}}},
    )
    assert not channel.status(out).get("ready")
    common.publish_adapter(tmp_path, job)
    assert channel.status(out)["ready"][job.key] == {
        f"{job.key}/{name}": common.sha(b"safe")
        for name in ("adapter_config.json", "adapter_model.safetensors")
    }


def test_replacement_display_separates_retry_from_main_queue():
    from scripts.runpod import progress

    jobs = common.plan("short")
    info = {
        "manifest": "new",
        "status": "running",
        "jobs": {jobs[0].key: "running"},
        "progress": {jobs[0].key: [512, 0, 0]},
    }
    for view in progress.render(jobs, info, "new", "06:30 PST"):
        assert "512 / 20,000" in view and "Replacement" in view
        assert "100,000" not in view


def test_v21_is_one_isolated_bf16_long_run_with_a_six_hour_five_dollar_ceiling():
    (run,) = common.plan("v21")
    assert (run.name, run.long, run.size, run.quantized, run.rate) == (
        "qwen35_08b",
        True,
        20000,
        False,
        0.0002,
    )
    assert run.key not in {other.key for other in common.plan("20k")}
    assert {n for n in common.names("v21") if n.endswith(".jsonl")} == {
        common.VALID,
        "bench/out/train-20000.jsonl",
    }
    assert not any("private" in n or "test" in n for n in common.names("v21"))

    def ask(hours, price, gpu="NVIDIA A40"):
        return control.request(
            "v21", gpu, "EU-SE-1", Decimal(price), hours, 1000, "a" * 64, Decimal(9)
        )["body"]

    assert ask(6, "0.59")["env"]["M6B2_SECONDS"] == "21600"
    with pytest.raises(ValueError):
        ask(7, "0.59")
    with pytest.raises(ValueError):
        ask(6, "0.83")
    with pytest.raises(ValueError):
        ask(5, "0.70", "NVIDIA GeForce RTX 4090")


def test_v21_validation_uses_display_and_the_pilot_denominators():
    from types import SimpleNamespace

    (run,) = common.plan("v21")
    base = "ercp_diagnostic"
    prompts = SimpleNamespace(
        ids={base, "blue", "green"}, lists={"ercp": "blue: Blue\ngreen: Green"}
    )
    row = {
        "id": "a",
        "style": "bar",
        "context": "ercp",
        "gold_actions": ["blue"],
        "history_actions": ["green"],
        "planned_actions": [],
        "not_done_actions": [],
        "phrases": [{"role": "gold", "alias_overlap": True}],
    }
    validation = [row, dict(row, id="b", style="exam_only_bare", gold_actions=[])]
    split = common.by_mode(run, validation)
    assert [len(v) for v in split.values()] == [2, 1]
    raw = json.dumps(
        {
            "done": [base, "green", "blue"],
            "history": ["green"],
            "not_done": [],
            "planned": [],
        }
    )
    metrics = common.scorer(run, prompts, {})(
        "with_type", validation, {"a": raw, "b": "invalid"}
    )
    assert (metrics["cases"], metrics["exact"], metrics["invalid"]) == (2, 1, 1)
    assert metrics["groups"]["Overall"]["errors"]["history"] == 0
    assert metrics["groups"]["alias_overlap all"]["exact"] == 1
