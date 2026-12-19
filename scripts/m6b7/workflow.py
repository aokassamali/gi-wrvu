"""Isolated M6b-7 outbound manifest and verified, read-only result collection."""

import argparse
import io
import json
import os
import subprocess
import sys
import tarfile
import tempfile
import time
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

from giwrvu.ml import stage_a
from giwrvu.ml.snapshots import local
from scripts.m6b7 import frozen
from scripts.m6b7 import protocol as p
from scripts.runpod import bundle, common, control, transfer

RECEIPT_IDS = {
    p.SMALL: "b48b7af34f117a77fb7f479780fc7517c447768496da07e61f44257dc73230ad",
    p.LARGE: "2e92a365559fef3e8bb68dd42d3dd6841f2024d1c88a81b104b85a748d6b8c40",
}
MODELS = p.READERS[1:]
OUT = frozen.OUT
SOURCE = frozen.ROOT
RESULTS = OUT / "results"
RUNNER = "scripts/runpod/runner.py"


def request(digest, gpu, dcs, price, spent, now):
    rate = Decimal(price)
    if not dcs or control.hourly(rate) * 5 > Decimal(4):
        raise ValueError("No eligible site or exceeds scoring budget.")
    for dc in dcs:
        spec = control.request("v21", gpu, dc, rate, 5, now, digest, spent)
    spec["body"].update(name="m6b7-" + digest[:10], dataCenterIds=dcs)
    return spec


def adapter_files():
    for name in MODELS:
        _, training = frozen.RECEIPTS[name]
        job = common.V21_RUNS[frozen.RECEIPTS[name][0]]
        for filename, checksum in frozen.ADAPTERS[name].items():
            rel = f"private/models/m6b2/runpod/{training}/{RECEIPT_IDS[name]}/{job.key}/{filename}"
            yield rel, f"adapters/{name}/{filename}", checksum


def names():
    old = common.names("v21") - {common.VALID, "bench/out/train-20000.jsonl"}
    return old | {
        p.TEST,
        "golden.json",
        "scripts/m6b7/protocol.py",
        *(dst for _, dst, _ in adapter_files()),
    }


def prepare():
    frozen.verify()
    blob, test, gold = frozen.inputs()
    inputs = {
        p.TEST: blob,
        "prompts.json": frozen.prompts(),
        "golden.json": json.dumps(gold, sort_keys=True).encode(),
        RUNNER: common.safe(SOURCE, "scripts/m6b7/remote.py").read_bytes(),
    }
    for rel, dst, checksum in adapter_files():
        data = common.safe(SOURCE, rel).read_bytes()
        if common.sha(data) != checksum:
            raise ValueError("Adapter differs from original receipt.")
        inputs[dst] = data
    # The frozen synthetic support modules are unchanged from M6b-6.
    cycle, digest = frozen.RECEIPTS[p.LARGE]
    old = bundle.OUT / cycle / digest
    common.verify(old, digest)
    for name in sorted(names() - inputs.keys()):
        source = (
            old
            if name in {f"src/giwrvu/{key}.py" for key in common.SUPPORT}
            else SOURCE
        )
        inputs[name] = common.safe(source, name).read_bytes()
    manifest = {
        "commit": frozen.REF,
        "cycle": "m6b7",
        "files": {n: common.sha(d) for n, d in sorted(inputs.items())},
        "bootstrap": {
            n: common.sha(common.safe(SOURCE, "scripts/runpod/" + n).read_bytes())
            for n in ("guard.py", "channel.py")
        },
        "ids": {m: [r["id"] for r in rows] for m, rows in p.modes(test, gold).items()},
    }
    raw = json.dumps(manifest, sort_keys=True).encode()
    digest = common.sha(raw)
    dest = local(OUT, "bundle/" + digest)
    for name, data in {**inputs, "manifest.json": raw}.items():
        transfer.save_verified(dest / name, data)
    verify(digest)
    print(digest, len(inputs), "allowlisted files and manifest")
    return digest


def verify(digest):
    frozen.verify()
    if len(digest) != 64 or not set(digest) <= set("0123456789abcdef"):
        raise ValueError("Invalid manifest ID.")
    src = local(OUT, "bundle/" + digest)
    raw = common.safe(src, "manifest.json").read_bytes()
    manifest = json.loads(raw)
    files = manifest["files"]
    if (
        common.sha(raw) != digest
        or manifest["commit"] != frozen.REF
        or manifest["cycle"] != "m6b7"
        or files[p.TEST] != p.TEST_SHA
        or files["prompts.json"] != p.PROMPT_SHA
        or any(files[n] != h for _, n, h in adapter_files())
    ):
        raise ValueError("Wrong manifest or frozen input.")
    bundle.verify_bootstrap(manifest)
    common.verify_files(src, files, names())
    return src, manifest


def archive(src, manifest):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, h in {"manifest.json": src.name, **manifest["files"]}.items():
            data = common.safe(src, name).read_bytes()
            if common.sha(data) != h:
                raise ValueError("Transfer digest changed.")
            item = tarfile.TarInfo(name)
            item.size = len(data)
            item.mode = 0o600
            tar.addfile(item, io.BytesIO(data))
    return buf.getvalue()


def check_record(record, name, digest, ids, n_golden=10):
    job = common.V21 if name == p.SMALL else common.V21_4B
    if (
        name not in MODELS
        or record["manifest"] != digest
        or not record["finished"]
        or record["reader"] != job.key
        or not record["long"]
        or record["quantized"] != job.quantized
        or not record["device"]
        or set(record["answers"]) != set(stage_a.MODES)
    ):
        raise ValueError("Wrong run or incomplete answers.")
    for mode in stage_a.MODES:
        answer = record["answers"][mode]
        result = record["metrics"][mode]
        group = result["groups"]["Overall"]
        if (
            set(ids[mode]) != answer.keys()
            or len(ids[mode]) != len(answer)
            or not all(isinstance(v, str) for v in answer.values())
            or not 0 <= result["golden"] <= n_golden
            or result["cases"] != len(answer) - n_golden
            or group["total"] != result["cases"]
            or not 0 <= result["exact"] == group["exact"] <= result["cases"]
        ):
            raise ValueError("Incomplete or inconsistent scoring receipt.")


def verified_records(digest, manifest):
    receipt = json.loads(common.safe(RESULTS, "verified.json").read_bytes())
    if receipt["manifest"] != digest or receipt["status"] != "complete":
        raise ValueError("Missing final receipt.")
    common.verify_files(
        RESULTS, receipt["files"], {f"{name}/record.json" for name in MODELS}
    )
    records = {}
    for name in MODELS:
        data = json.loads(common.safe(RESULTS, name + "/record.json").read_bytes())
        check_record(data, name, digest, manifest["ids"])
        records[name] = data
    return records


def progress(manifest, info, *, verified=False):
    limits = [len(manifest["ids"][m]) for m in stage_a.MODES]
    lines = []
    total = done = 0
    for name in MODELS:
        _, *counts = info.get("progress", {}).get(name, [0, 0, 0])
        lines.append(name)
        for mode, n, size in zip(stage_a.MODES, counts, limits, strict=True):
            if not isinstance(n, int) or not 0 <= n <= size:
                raise ValueError("Invalid progress counters.")
            k = 24 * n // size
            lines.append(
                f"{mode:14} {'█' * k}{'░' * (24 - k)} {n:>5}/{size} {n / size:6.1%}"
            )
            total += size
            done += n
        lines.append("")
    label = (
        "Downloaded and verified"
        if verified
        else (
            "Checking downloads"
            if done == total
            else "Running"
            if done
            else "Preparing"
        )
    )
    now = datetime.now(UTC).strftime("%H:%M:%S UTC")
    view = [
        "# M6b-7 · Synthetic evaluation",
        f"## {done}/{total} answers · {done / total:.1%} · {label}",
        f"Updated {now}. Each pass includes the ten golden texts. The matcher runs separately.",
        "",
        "```text",
        *lines,
        "```",
        "",
    ]
    path = local(OUT, "progress.md")
    tmp = local(OUT, "progress.tmp")
    tmp.write_text("\n".join(view))
    tmp.replace(path)


def collect_step(digest, manifest, info, send, tmp):
    if info.get("manifest") != digest or set(info["jobs"]) != set(MODELS):
        raise ValueError("Unexpected queue.")
    complete = info["status"] == "complete"
    expected = {n + "/record.json" for n in MODELS if info["jobs"][n] == "finished"}
    if info["files"].keys() != expected or (complete and len(expected) != len(MODELS)):
        raise ValueError("Unexpected result set.")
    for rel in sorted(expected):
        name = rel.split("/")[0]
        h = info["files"][rel]
        path = local(RESULTS, rel)
        if not path.exists():
            transfer.unpack(send("pull", [rel]), tmp, {rel: h})
            data = common.safe(tmp, rel).read_bytes()
            check_record(json.loads(data), name, digest, manifest["ids"])
            transfer.save_verified(path, data)
            print("Verified", name, flush=True)
        if common.sha(path.read_bytes()) != h:
            raise ValueError("Downloaded answer file changed.")
    if complete:
        receipt = {k: info[k] for k in ("manifest", "status", "files", "jobs")}
        transfer.save_verified(
            RESULTS / "verified.json", json.dumps(receipt, sort_keys=True).encode()
        )
        verified_records(digest, manifest)
        send("received", info["files"])
        print("All results acknowledged", flush=True)
    return complete


def collect(args, manifest):
    deadline = datetime.fromisoformat(args.deadline).timestamp()
    attached = False
    while time.time() < deadline:
        try:
            with tempfile.TemporaryDirectory() as directory:
                tmp = Path(directory)
                send = transfer.connect(args, tmp)
                if not attached:
                    send("attach")
                    attached = True
                    print("Collector attached", flush=True)
                info = json.loads(send("status"))
                if info["status"] == "waiting_for_queue":
                    progress(manifest, info)
                else:
                    complete = collect_step(args.bundle, manifest, info, send, tmp)
                    progress(manifest, info, verified=complete)
                    if complete:
                        return
                    if info["status"] == "failed_jobs":
                        print("Stopped after error", flush=True)
                        return
        except (
            OSError,
            ValueError,
            KeyError,
            RuntimeError,
            subprocess.SubprocessError,
        ) as exc:
            print("Retrying retrieval", type(exc).__name__, flush=True)
        time.sleep(20 if attached else 4)
    raise TimeoutError("Deadline passed.")


def launch(args, src, manifest):
    deadline = datetime.fromisoformat(args.deadline)
    if deadline.tzinfo is None or not 300 < deadline.timestamp() - time.time() <= 18000:
        raise ValueError("Not the five-hour provider deadline.")
    if (RESULTS / "verified.json").exists():
        raise FileExistsError("Scoring already finished.")
    with tempfile.TemporaryDirectory() as directory:
        exchange = transfer.connect(args, Path(directory))
        payload = archive(src, manifest)
        # Create the local marker before sending the only start command.
        with (OUT / "launched.json").open("x") as f:
            json.dump(
                {"pod": args.pod, "manifest": src.name, "deadline": args.deadline}, f
            )
        response = exchange(
            "send", {"jobs": 1, "deadline": int(deadline.timestamp())}, payload
        )
        if response.decode().strip() != args.bundle:
            raise ValueError("No verified upload receipt.")
    cmd = [
        sys.executable,
        "-u",
        "-m",
        "scripts.m6b7.workflow",
        "collect",
        *sys.argv[2:],
    ]
    with (OUT / "collector.log").open("ab") as log:
        subprocess.Popen(
            cmd,
            cwd=SOURCE,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    print("Detached evaluation and collector. See bench/out/m6b7/progress.md.")


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("prepare")
    for name in ("send", "collect", "verify"):
        cmd = sub.add_parser(name)
        cmd.add_argument("--bundle", required=True)
        if name != "verify":
            for arg in ("pod", "host", "fingerprint", "deadline"):
                cmd.add_argument("--" + arg, required=True)
            cmd.add_argument("--port", type=int, required=True)
    args = parser.parse_args()
    if args.command == "prepare":
        digest = prepare()
        _, manifest = verify(digest)
        progress(manifest, {})
        return
    src, manifest = verify(args.bundle)
    if args.command == "verify":
        for name, r in verified_records(args.bundle, manifest).items():
            print(
                name,
                r["device"],
                "verified",
                *[len(r["answers"][m]) for m in stage_a.MODES],
            )
        return
    control.validate_remote(args.host, args.port, args.bundle)
    if args.command == "send":
        launch(args, src, manifest)
    else:
        collect(args, manifest)


if __name__ == "__main__":
    main()
