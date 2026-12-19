"""Local, read-only views of the checkpoint counts from the existing SSH channel."""

import argparse
import html
import json
import subprocess
import tempfile
import time
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

from scripts.runpod import bundle, common, control, transfer

LABELS = {
    "qwen35_08b": "Qwen3.5 0.8B",
    "qwen35_4b": "Qwen3.5 4B",
    "minicpm5_2b": "MiniCPM5 2B",
    "gemma4_e2b": "Gemma 4 E2B",
}
CSS = """
:root{color-scheme:dark;font:16px/1.45 system-ui,sans-serif;background:#0c151e;color:#e4eff9}
body{margin:5vh auto;max-width:920px;padding:0 4vw}
h1{font-size:clamp(30px,5vw,44px);letter-spacing:-.04em;line-height:1.15;margin:.45em 0}
h2{font-size:18px;margin:1.7em 0 .6em}
header,article{border:1px solid #304150;border-radius:14px;padding:1.25rem;background:#12212f}
header{margin:1rem 0}
small,footer{color:#a9bed0;font-size:14px}
b{color:#62dfc5;font-weight:600;font-variant-numeric:tabular-nums}
div{display:flex;justify-content:space-between;gap:.5rem;flex-wrap:wrap}
progress{appearance:none;width:100%;height:9px;border:none;border-radius:6px;overflow:hidden;background:#30465b}
progress::-webkit-progress-bar{background:#30465b}
progress::-webkit-progress-value{background:#5edcc5}
progress::-moz-progress-bar{background:#5edcc5}
section{display:grid;grid-template-columns:repeat(auto-fit,minmax(280px,1fr));gap:12px}
footer{margin:1.5rem 0}
"""


def render(jobs, info, digest, stamp, *, offline=False, cost=""):
    if info.get("manifest") != digest:
        raise ValueError("Different queue.")

    v21 = all(isinstance(job, common.V21Run) for job in jobs)
    without_type = 452 if v21 else 500

    def counts(job):
        trained, a, b = info.get("progress", {}).get(job.key, [0, 0, 0])
        if not (0 <= trained <= job.size and 0 <= a <= 500 and 0 <= b <= without_type):
            raise ValueError("Invalid progress.")
        return trained, a + b

    work = [j for j in jobs if j not in common.GATES]
    total = sum(j.size for j in work)
    done = sum(counts(j)[0] for j in work)
    status = (
        "Last known · disconnected"
        if offline
        else info["status"].replace("_", " ").capitalize()
    )
    title = f"{100 * done / total:.1f}% · {done:,} / {total:,} notes"
    scope = "Replacement · " if jobs == common.plan("short") else ""
    caption = f"{scope}{status} · {stamp} {cost}"
    label = "Benchmark v2.1" if v21 else "M6b2"
    md = [f"# {label} training", caption, "", f"## {title}", ""]
    refresh = '<meta http-equiv="refresh" content="45">' if status != "Complete" else ""
    page = [
        '<!doctype html><html lang="en"><meta charset="utf-8">',
        '<meta name="viewport" content="width=device-width,initial-scale=1">',
        refresh,
        f"<title>{label} progress</title><style>" + CSS + "</style><body>",
        f"<b>{label.upper()} &nbsp; / &nbsp; RUNPOD</b><h1>Training progress</h1><small>"
        + html.escape(caption)
        + "</small>",
        f'<header><div><strong>{title}</strong><small>Training only</small></div><progress value="{done}" max="{total}"></progress></header>',
    ]
    for heading, group in (
        ("Training queue", work),
        ("5k comparisons", [j for j in jobs if j in common.GATES]),
    ):
        if not group:
            continue
        md.extend(["## " + heading, "", "```text"])
        page.append(f"<h2>{heading}</h2><section>")
        for job in group:
            n, scored = counts(job)
            phase = info["jobs"].get(job.key, "waiting")
            if phase == "running":
                phase = (
                    "validating" if n == job.size else "training" if n else "preparing"
                )
            name = LABELS[job.name] + (" long" if job.long else " short")
            pct = n / job.size
            width = int(pct * 18)
            bar = "█" * width + "░" * (18 - width)
            detail = f"{n:,} / {job.size:,} · {phase.capitalize()}"
            if scored:
                detail += f" · {scored:,} / {500 + without_type:,} validated"
            md.append(f"{name:20} {bar} {100 * pct:5.1f}%  {detail}")
            page.append(
                f"<article><div><strong>{name}</strong><b>{100 * pct:.1f}%</b></div>"
                f'<progress aria-label="{name}" value="{n}" max="{job.size}"></progress><br><small>{html.escape(detail)}</small></article>'
            )
        md.extend(["```", ""])
        page.append("</section>")
    note = (
        "The top count covers training only. Training updates at saved checkpoints, "
        "usually every 512 notes. "
        f"Validation uses 500 notes with type and {without_type} without type."
    )
    md.append(note)
    page.append("<footer>" + note + "</footer></body></html>")
    return "\n".join(md) + "\n", "\n".join(page) + "\n"


def publish(jobs, info, digest, stamp, **options):
    views = render(jobs, info, digest, stamp, **options)
    for suffix, text in zip(("md", "html"), views, strict=True):
        file = bundle.OUT / ("progress." + suffix)
        tmp = file.with_suffix("." + suffix + ".tmp")
        if file.resolve() != file or tmp.resolve() != tmp:
            raise ValueError("Unsafe output.")
        tmp.write_text(text)
        tmp.replace(file)
    print(views[0], flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("bundle", "host", "fingerprint", "pod", "deadline", "started"):
        parser.add_argument("--" + name, required=True)
    parser.add_argument("--cycle", choices=control.LIMITS, required=True)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--hourly", type=Decimal, required=True)
    args = parser.parse_args()
    control.validate_remote(args.host, args.port, args.bundle)
    start = datetime.fromisoformat(args.started).timestamp()
    end = datetime.fromisoformat(args.deadline).timestamp()
    if not 0 < end - start <= 86400 or not 0 < args.hourly <= Decimal("0.95"):
        raise ValueError("Invalid reporting window.")
    src = bundle.OUT / args.cycle / args.bundle
    manifest = common.verify(src, args.bundle)
    jobs = common.plan(manifest["cycle"], manifest["winner"])
    misses = 0
    last = None
    while time.time() < end and misses < 4:
        try:
            with tempfile.TemporaryDirectory() as tmp:
                exchange = transfer.connect(args, Path(tmp))
                info = json.loads(exchange("status"))
            if info.get("status") == "waiting_for_queue":
                info = {"status": "starting", "jobs": {}, "manifest": args.bundle}
            now = datetime.now(ZoneInfo("America/Los_Angeles"))
            stamp = now.strftime("%b %d · %I:%M:%S %p %Z")
            cost = args.hourly * Decimal(int(now.timestamp() - start)) / 3600
            label = f"· ~${cost:.2f} running cost"
            publish(jobs, info, args.bundle, stamp, cost=label)
            last = (info, stamp, label)
            misses = 0
            if info["status"] not in ("running", "starting"):
                return
        except (OSError, subprocess.SubprocessError, RuntimeError, ValueError):
            misses += 1
            if last:
                publish(jobs, last[0], args.bundle, last[1], offline=True, cost=last[2])
        time.sleep(60)


if __name__ == "__main__":
    main()
