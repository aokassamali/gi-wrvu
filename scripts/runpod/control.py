"""Local CLI. Produces provider requests for review, never submits them."""

import argparse
import ipaddress
import json
import re
import time
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

from scripts.runpod import bundle, common

IMAGE = "runpod/pytorch:3.1.0-cu1320-torch2150-ubuntu2404"
GPUS = (
    "NVIDIA RTX A5000",
    "NVIDIA RTX A6000",
    "NVIDIA A40",
    "NVIDIA GeForce RTX 3090",
    "NVIDIA GeForce RTX 4090",
)
DISK = Decimal("0.015")  # $10/month, rounded up even for a 28-day month
LIMITS = {"20k": 24, "50k": 16, "short": 2, "v21": 6, "v21-4b": 14}
V21_BUDGETS = {"v21": Decimal(5), "v21-4b": Decimal(9)}


def utc(stamp):
    return (
        datetime.fromtimestamp(stamp, UTC)
        .isoformat(timespec="seconds")
        .replace("+00:00", "Z")
    )


def validate_remote(host, port, digest):
    if (
        str(ipaddress.IPv4Address(host)) != host
        or not 0 < port <= 65535
        or not re.fullmatch("[a-f0-9]{64}", digest)
    ):
        raise ValueError("Invalid transfer target.")
    return True


def hourly(price):
    if not price.is_finite() or price <= 0 or price + DISK > Decimal("0.95"):
        raise ValueError("Recheck the current all-in hourly quote.")
    return price + DISK


def request(cycle, gpu, dc, price, hours, now, digest, spent=Decimal(0)):
    if (
        gpu not in GPUS
        or not re.fullmatch("[A-Z]{2}-[A-Z0-9]+-[0-9]+", dc)
        or not re.fullmatch("[a-f0-9]{64}", digest)
    ):
        raise ValueError("Unexpected GPU, location or payload.")
    if cycle in V21_BUDGETS and (
        gpu not in ("NVIDIA A40", "NVIDIA RTX A6000")
        or hourly(price) * hours > V21_BUDGETS[cycle]
    ):
        raise ValueError(
            f"The v2.1 fit needs an approved GPU within ${V21_BUDGETS[cycle]}."
        )
    if cycle == "short" and (
        gpu != "NVIDIA A40" or dc != "CA-MTL-1" or hourly(price) > Decimal("0.605")
    ):
        raise ValueError(
            "Replacement approval covers only the Montréal A40 at up to $0.605/h."
        )
    reserve = Decimal(
        18 if cycle != "50k" else 3
    )  # $15 for later, $3 for retention/retrieval
    if (
        not 0 < hours <= LIMITS[cycle]
        or not spent.is_finite()
        or spent < 0
        or (cycle == "50k" and spent == 0)
        or hourly(price) * hours + spent + reserve > 40
    ):
        raise ValueError("Insufficient remaining budget or invalid runtime.")
    body = {
        "name": f"m6b2-{cycle}-{digest[:10]}",
        "image": IMAGE,
        "cloud": "SECURE",
        "gpu": {"id": gpu, "count": 1, "minCudaVersion": "13.2"},
        "dataCenterIds": [dc],
        "disk": 40,
        "mounts": {"persistent": {"path": "/workspace", "size": 60}},
        "startSsh": True,
        "startJupyter": False,
        "ports": ["22/tcp"],
        "globalNetworking": False,
        "restarts": {"policy": "NEVER", "terminateOnExit": False},
        "stopAt": utc(now + hours * 3600),
        "env": {"M6B2_MANIFEST": digest, "M6B2_SECONDS": str(hours * 3600)},
        "entrypoint": ["python3", "-I", "-u", "-c"],
        "cmd": [Path(__file__).with_name("guard.py").read_text()],
    }
    return {"Idempotency-Key": f"m6b2-{digest}-{now}", "body": body}


def retrieval(pod, price, spent, now):
    if not spent.is_finite() or spent < 0 or spent + hourly(price) / 4 > 40:
        raise ValueError("Insufficient remaining budget for recovery.")
    return {"id": pod, "body": {"action": "start", "stopAt": utc(now + 900)}}


def deployment(args):
    src = bundle.OUT / args.cycle / args.bundle
    if (
        not re.fullmatch("[a-f0-9]{64}", args.bundle)
        or common.verify(src, src.name)["cycle"] != args.cycle
    ):
        raise ValueError("Unknown bundle.")
    if args.command == "plan":
        bundle.verify_bootstrap(common.verify(src, src.name))
    now = int(time.time())
    if args.command == "retrieval-plan":
        spec = retrieval(args.pod, args.price, args.spent, now)
        args.hours = Decimal("0.25")
    else:
        spec = request(
            args.cycle,
            args.gpu,
            args.dc,
            args.price,
            args.hours,
            now,
            args.bundle,
            args.spent,
        )
    if args.command == "resume-plan":
        spec = {
            "id": args.pod,
            "body": {"action": "start", "stopAt": spec["body"]["stopAt"]},
        }
    file = src.parent / f"{args.command}-{now}.json"
    with file.open("x") as handle:
        json.dump(spec, handle, indent=2)
    print("Local request only", file.relative_to(bundle.ROOT))
    print(
        "Hard stop",
        spec["body"]["stopAt"],
        "UTC. Running cost ceiling USD",
        hourly(args.price) * args.hours,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    prep = commands.add_parser("prepare")
    choice = prep.add_mutually_exclusive_group(required=True)
    choice.add_argument("--20k", dest="cycle", action="store_const", const="20k")
    choice.add_argument("--approved-50k-winner")
    for cycle in common.V21_RUNS:
        choice.add_argument(
            "--" + cycle, dest="cycle", action="store_const", const=cycle
        )
    choice.add_argument(
        "--short-only", dest="cycle", action="store_const", const="short"
    )
    for name in (
        "plan",
        "resume-plan",
        "retrieval-plan",
        "send",
        "status",
        "pause",
        "pull",
        "collect",
    ):
        cmd = commands.add_parser(name)
        cmd.add_argument("--cycle", choices=LIMITS, required=True)
        cmd.add_argument("--bundle", required=True)
        if name != "plan":
            cmd.add_argument("--pod", required=True)
        if name in ("plan", "resume-plan", "retrieval-plan"):
            if name != "retrieval-plan":
                cmd.add_argument("--gpu", required=True, choices=GPUS)
                cmd.add_argument("--dc", required=True)
            cmd.add_argument("--price", required=True, type=Decimal)
            if name != "retrieval-plan":
                cmd.add_argument("--hours", required=True, type=int)
            cmd.add_argument("--spent", required=True, type=Decimal)
        else:
            cmd.add_argument("--host", required=True)
            cmd.add_argument("--port", required=True, type=int)
            cmd.add_argument("--fingerprint", required=True)
            if name == "pull":
                cmd.add_argument("--finished-only", action="store_true")
            if name in ("send", "collect"):
                cmd.add_argument("--deadline", required=True)
            if name == "send":
                cmd.add_argument("--jobs", type=int, choices=(1, 2, 3), default=1)
    args = parser.parse_args()
    if args.command == "prepare":
        winner = args.approved_50k_winner
        src = bundle.prepare("50k" if winner else args.cycle, winner)
        manifest = common.verify(src, src.name)
        print("Local manifest", (src / "manifest.json").relative_to(bundle.ROOT))
        print(
            len(manifest["files"]),
            "files plus manifest,",
            manifest["bytes"],
            "payload bytes",
        )
        print("Compressed transfer bytes", len(bundle.archive(src)))
    elif args.command in ("plan", "resume-plan", "retrieval-plan"):
        deployment(args)
    else:
        from scripts.runpod import transfer

        validate_remote(args.host, args.port, args.bundle)
        transfer.run(args)


if __name__ == "__main__":
    main()
