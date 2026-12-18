"""SSH transport. The Runpod integration supplies Pod identity and host fingerprint."""

import base64
import hashlib
import io
import json
import re
import shlex
import subprocess
import sys
import tarfile
import tempfile
import time
from datetime import datetime
from pathlib import Path

from giwrvu.ml import adapters
from scripts.runpod import bundle, common
from scripts.runpod.control import LIMITS


def host_key(keyscan, expected):
    for line in keyscan.splitlines():
        fields = line.split()
        if len(fields) != 3 or fields[1] != "ssh-ed25519":
            continue
        digest = hashlib.sha256(base64.b64decode(fields[2], validate=True)).digest()
        if expected == "SHA256:" + base64.b64encode(digest).decode().rstrip("="):
            return line
    raise ValueError("No host key matched the authenticated Runpod fingerprint.")


def connect(args, tmp):
    if not re.fullmatch("[a-zA-Z0-9_-]+", args.pod):
        raise ValueError("Invalid Pod ID.")
    pub = list((Path.home() / ".ssh").glob("*.pub"))
    if len(pub) != 1 or not pub[0].with_suffix("").is_file():
        raise ValueError("Expected a unique registered local SSH identity.")
    scan = subprocess.run(
        ["ssh-keyscan", "-T", "8", "-p", str(args.port), "-t", "ed25519", args.host],
        timeout=20,
        capture_output=True,
        text=True,
        check=True,
    )
    known = tmp / "known_hosts"
    known.write_text(host_key(scan.stdout, args.fingerprint) + "\n")
    ssh = [
        "ssh",
        "-F",
        "/dev/null",
        "-T",
        "-p",
        str(args.port),
        "-i",
        str(pub[0].with_suffix("")),
        "-o",
        "IdentitiesOnly=yes",
        "-o",
        "BatchMode=yes",
        "-o",
        "ForwardAgent=no",
        "-o",
        "ClearAllForwardings=yes",
        "-o",
        "ConnectTimeout=15",
        "-o",
        "StrictHostKeyChecking=yes",
        "-o",
        f"UserKnownHostsFile={known}",
        "-o",
        "GlobalKnownHostsFile=/dev/null",
        "-o",
        "HostKeyAlgorithms=ssh-ed25519",
        "root@" + args.host,
    ]
    src = Path(__file__).with_name("channel.py").read_text()

    def exchange(action, options=None, data=b""):
        command = shlex.join(
            [
                "python3",
                "-I",
                "-c",
                src,
                action,
                args.pod,
                args.bundle,
                json.dumps(options),
            ]
        )
        result = subprocess.run(
            [*ssh, command], input=data, capture_output=True, timeout=300, check=False
        )
        if result.returncode:
            raise RuntimeError(f"SSH {action} failed. Check Pod status through Runpod.")
        return result.stdout

    return exchange


def result_files(info, digest, jobs, *, finished_only=False):
    live = finished_only and info["status"] == "running"
    if info.get("manifest") != digest or (
        not live
        and info["status"]
        not in {
            "complete",
            "failed_jobs",
            "comparison_failed",
            "paused",
        }
    ):
        raise ValueError("Wait for a closed queue record.")
    expected = set() if live else {"report.md"}
    if not info["jobs"].keys() <= {run.key for run in jobs}:
        raise ValueError("Unexpected job.")
    for job in jobs:
        if info["jobs"].get(job.key) == "finished":
            expected.update(common.artifacts(job))
        elif info["status"] == "complete":
            raise ValueError("Missing required adapter.")
    if not expected or expected != info["files"].keys():
        raise ValueError("Unexpected result manifest.")
    return expected


def unpack(data, tmp, hashes):
    remaining = set(hashes)
    with tarfile.open(mode="r:", fileobj=io.BytesIO(data)) as tar:
        for entry in tar:
            if (
                not entry.isreg()
                or entry.name not in remaining
                or entry.size > 128_000_000
            ):
                raise ValueError("Unexpected result file.")
            remaining.remove(entry.name)
            path = tmp / entry.name
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("xb") as file:
                file.write(tar.extractfile(entry).read())
    if remaining:
        raise ValueError("Incomplete result transfer.")
    common.verify_files(tmp, hashes, hashes.keys())


def check_adapter(folder):
    import torch
    from safetensors import safe_open

    config = json.loads((folder / "adapter_config.json").read_bytes())
    if (
        config["peft_type"] != "LORA"
        or config["r"] != adapters.RANK
        or config["lora_alpha"] != adapters.ALPHA
        or set(config["target_modules"]) != set(adapters.TARGETS)
    ):
        raise ValueError("Wrong adapter parameters.")
    with safe_open(
        folder / "adapter_model.safetensors", framework="pt", device="cpu"
    ) as contents:
        keys = set(contents.keys())
        if not keys or not any(".lora_B." in name for name in keys):
            raise ValueError("No adapter found.")
        for key in keys:
            tensor = contents.get_tensor(key)
            if (
                tensor.ndim != 2
                or adapters.RANK not in tensor.shape
                or not torch.isfinite(tensor).all().item()
            ):
                raise ValueError("Invalid adapter tensor.")


def save_verified(path, data):
    if path.resolve() != path:
        raise ValueError("Redirected local destination.")
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        if path.read_bytes() != data:
            raise ValueError("Refusing to overwrite an existing result.")
        return
    with path.open("xb") as file:
        file.write(data)


def pull(src, manifest, info, exchange, tmp, *, finished_only=False):
    jobs = common.plan(manifest["cycle"], manifest["winner"])
    names = result_files(info, src.name, jobs, finished_only=finished_only)
    unpack(exchange("pull", sorted(names)), tmp, info["files"])
    prompts, bases, valid = common.inputs(src)
    for job in jobs:
        if info["jobs"].get(job.key) != "finished":
            continue
        folder = tmp / job.key
        record = json.loads((folder / "record.json").read_bytes())
        counts = common.counts(job, record, src.name)
        _, signature = common.training(src, job, prompts, valid)
        if (
            record["signature"] != signature
            or record["validation_sample"] != manifest.get("sample", common.SAMPLE)
            or record["hashes"] != manifest["files"]
            or not record["hardware"]["gpu"]
        ):
            raise ValueError("Training provenance differs.")
        score = common.scorer(job, prompts, bases)
        for mode, rows in common.by_mode(job, valid).items():
            if record["metrics"][mode] != score(mode, rows, record["answers"][mode]):
                raise ValueError("Strict validation mismatch.")
        if (
            job in common.GATES
            and not common.comparable(counts, job)
            and info["status"] != "comparison_failed"
        ):
            raise ValueError("Invalid comparison outcome.")
        check_adapter(folder)
        print(job.key, "verified", *counts)
    receipt = common.sha(json.dumps(info, sort_keys=True).encode())
    out = src.parent / "results" / src.name / receipt
    models = bundle.ROOT / "private/models/m6b2/runpod" / src.name / receipt
    for name in sorted(names):
        dest = models if Path(name).name.startswith("adapter_") else out
        save_verified(dest / name, (tmp / name).read_bytes())
        if common.sha(common.safe(dest, name).read_bytes()) != info["files"][name]:
            raise ValueError("Local copy failed verification.")
    filename = "partial.json" if info["status"] == "running" else "verified.json"
    save_verified(out / filename, json.dumps(info, indent=2, sort_keys=True).encode())
    print(
        info["status"],
        "verified receipt",
        (out / filename).relative_to(bundle.ROOT),
    )


def early_copy(src, manifest, info, exchange, tmp):
    if info["manifest"] != src.name:
        raise ValueError("Wrong bundle.")
    for job in common.plan(manifest["cycle"], manifest["winner"]):
        hashes = info["ready"].get(job.key)
        if not hashes:
            continue
        expected = common.artifacts(job) - {job.key + "/record.json"}
        if set(hashes) != expected:
            raise ValueError("Unexpected adapter files.")
        base = bundle.ROOT / "private/models/m6b2/runpod" / src.name / "early"
        receipt = src.parent / "results" / src.name / "early" / (job.key + ".json")
        if receipt.exists():
            if json.loads(receipt.read_bytes()) != hashes:
                raise ValueError("Published adapter changed.")
            continue
        unpack(exchange("pull", sorted(expected)), tmp, hashes)
        check_adapter(tmp / job.key)
        for name in expected:
            save_verified(base / name, (tmp / name).read_bytes())
        common.verify_files(base, hashes, expected)
        save_verified(receipt, json.dumps(hashes, sort_keys=True).encode())
        print(job.key, "local adapter hashes and tensors verified", flush=True)


def collect_once(src, manifest, exchange, tmp):
    info = json.loads(exchange("status"))
    if info["status"] in ("complete", "failed_jobs"):
        pull(src, manifest, info, exchange, tmp)
        exchange("received", info["files"])
        print("Verified results acknowledged", flush=True)
        return True
    if info["status"] in ("comparison_failed", "paused"):
        return True
    if info.get("ready"):
        early_copy(src, manifest, info, exchange, tmp)
    return False


def collect(args, src, manifest):
    deadline = datetime.fromisoformat(args.deadline).timestamp()
    attached = False
    while time.time() < deadline:
        try:
            with tempfile.TemporaryDirectory() as directory:
                tmp = Path(directory)
                exchange = connect(args, tmp)
                if not attached:
                    exchange("attach")
                    attached = True
                    print("Collector attached", flush=True)
                if collect_once(src, manifest, exchange, tmp):
                    return
        except (
            OSError,
            RuntimeError,
            subprocess.SubprocessError,
            ValueError,
            KeyError,
        ) as exc:
            print("Retrying collection", type(exc).__name__, flush=True)
        time.sleep(20 if attached else 5)


def detach_collector(args, src):
    command = [sys.executable, "-u", "-m", "scripts.runpod.control", "collect"]
    for option in ("cycle", "bundle", "pod", "host", "port", "fingerprint", "deadline"):
        command.extend(["--" + option, str(getattr(args, option))])
    with (src.parent / (src.name + ".collector.log")).open("ab") as log:
        subprocess.Popen(
            command,
            cwd=bundle.ROOT,
            stdout=log,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            start_new_session=True,
        )


def run(args):
    src = bundle.OUT / args.cycle / args.bundle
    manifest = common.verify(src, args.bundle)
    if manifest["cycle"] != args.cycle:
        raise ValueError("Wrong cycle.")
    if args.command == "collect":
        collect(args, src, manifest)
        return
    with tempfile.TemporaryDirectory() as directory:
        exchange = connect(args, Path(directory))
        if args.command == "send":
            bundle.verify_bootstrap(manifest)
            end = datetime.fromisoformat(args.deadline)
            if (
                end.tzinfo is None
                or not 300 < end.timestamp() - time.time() <= 3600 * LIMITS[args.cycle]
            ):
                raise ValueError("Use the active Pod stopAt deadline.")
            response = exchange(
                "send",
                {"jobs": args.jobs, "deadline": int(end.timestamp())},
                bundle.archive(src),
            )
            if response.decode().strip() != src.name:
                raise ValueError("Missing upload acknowledgement.")
            detach_collector(args, src)
            print("Payload verified. Training waits for the detached collector.")
        elif args.command == "pause":
            exchange("pause")
            print("Checkpoint and stop requested.")
        else:
            info = json.loads(exchange("status"))
            if args.command == "pull":
                pull(
                    src,
                    manifest,
                    info,
                    exchange,
                    Path(directory),
                    finished_only=args.finished_only,
                )
            else:
                if info.get("manifest", src.name) != src.name:
                    raise ValueError("Wrong queue.")
                print(info["status"], "· trained / with type / without type")
                for job in common.plan(args.cycle, manifest["winner"]):
                    print(
                        job.key,
                        info["jobs"].get(job.key, "waiting"),
                        *info.get("progress", {}).get(job.key, []),
                    )
