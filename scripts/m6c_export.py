"""Merge the verified v2.1 text adapter locally and produce one portable GGUF."""

import argparse
import hashlib
import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from giwrvu.ml.snapshots import local
from giwrvu.settings import PROJECT_ROOT


def publish(candidate, dest):
    if dest.exists():
        raise FileExistsError(dest)
    with candidate.open("rb") as file:
        if file.read(4) != b"GGUF":
            raise ValueError("Expected a GGUF model")
    os.link(candidate, dest)


def destination(quantization):
    folder = "m6c" if quantization == "Q4_K_M" else "m11a"
    return local(
        PROJECT_ROOT,
        f"private/models/{folder}/giwrvu-qwen35-4b-v21-{quantization.lower()}.gguf",
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--converter", type=Path, required=True)
    parser.add_argument("--quantization", choices=["Q4_K_M", "Q8_0"], default="Q4_K_M")
    args = parser.parse_args()
    os.umask(0o077)
    os.environ.update(CUDA_VISIBLE_DEVICES="", HF_HUB_OFFLINE="1", DO_NOT_TRACK="1")
    from giwrvu.ml.adapters import attach
    from giwrvu.ml.export import merge
    from giwrvu.ml.inference import load, offline
    from scripts.m6b7 import frozen, protocol

    offline(PROJECT_ROOT)
    dest = destination(args.quantization)
    out = dest.parent
    out.mkdir(mode=0o700, parents=True, exist_ok=True)
    if dest.exists() or not args.converter.is_file():
        parser.error("Supply the local llama.cpp converter and an unused destination.")
    path = frozen.adapter(protocol.LARGE)
    print(
        "Verified 4B adapter and training receipt. Loading text weights on CPU.",
        flush=True,
    )
    with TemporaryDirectory(dir=out) as tmp:
        folder = Path(tmp)
        hf = folder / "text"
        base, tokenizer = load(PROJECT_ROOT, protocol.LARGE, False, cpu=True)
        if any(p.device.type != "cpu" for p in base.parameters()):
            raise ValueError("CPU merge required.")
        print("Merging adapter", flush=True)
        merge(attach(base, path), hf)
        tokenizer.save_pretrained(hf)
        del base, tokenizer
        print("Converting text weights", flush=True)
        raw = folder / "merged.gguf"
        subprocess.run(
            [
                sys.executable,
                str(args.converter),
                str(hf),
                "--outtype",
                "f16",
                "--outfile",
                str(raw),
            ],
            check=True,
        )
        print("Quantizing on CPU", flush=True)
        quantized = folder / "candidate.gguf"
        subprocess.run(
            ["llama-quantize", str(raw), str(quantized), args.quantization, "6"],
            check=True,
        )
        publish(quantized, dest)
    with dest.open("rb") as f:
        print(
            dest.name, dest.stat().st_size, hashlib.file_digest(f, "sha256").hexdigest()
        )


if __name__ == "__main__":
    main()
