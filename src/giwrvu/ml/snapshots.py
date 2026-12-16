"""Explicit opt-in download of the six public snapshots. All other runs are offline."""

import os
from pathlib import Path

from giwrvu.extract.benchmark import BenchmarkError
from giwrvu.ml.language import CANDIDATES, verify_publisher


def local(root, relative):
    path = root.resolve() / relative
    if path.resolve() != path:
        raise BenchmarkError(
            "Use local benchmark and model directories without symlinks."
        )
    return path


def folder(root, name):
    return local(root, f"private/models/m6b2/{name}/{CANDIDATES[name].revision}")


def environment(root):
    base = local(root, "private/models/m6b2")
    os.environ.update(
        HF_HOME=str(base / "hub"),
        HF_HUB_DISABLE_TELEMETRY="1",
        HF_HUB_DISABLE_IMPLICIT_TOKEN="1",
        HF_HUB_DISABLE_PROGRESS_BARS="1",
        TRITON_CACHE_DIR=str(base / "triton"),
        TORCHINDUCTOR_CACHE_DIR=str(base / "inductor"),
        CUDA_CACHE_PATH=str(base / "cuda"),
    )


def fetch(root, names):
    environment(root)
    import httpx
    from huggingface_hub import HfApi, snapshot_download

    api = HfApi(token=False)
    failed = []
    for name in names:
        spec = CANDIDATES[name]
        try:
            info = api.model_info(spec.repo, revision=spec.revision)
            verify_publisher(spec, info)
            print(f"{name} · verified {info.id} at {info.sha} · Apache 2.0", flush=True)
            target = folder(root, name)
            snapshot_download(
                repo_id=spec.repo,
                revision=spec.revision,
                token=False,
                local_dir=target,
                max_workers=2,
                allow_patterns=[
                    "model*.safetensors",
                    "model.safetensors.index.json",
                    "config.json",
                    "generation_config.json",
                    "tokenizer*.json",
                    "special_tokens_map.json",
                    "chat_template.jinja",
                    "merges.txt",
                    "vocab.json",
                    "LICENSE",
                    "README.md",
                ],
            )
            (target / ".complete").write_text(spec.revision)
            print(f"{name} · ready", flush=True)
        except (OSError, RuntimeError, ValueError, httpx.HTTPError) as exc:
            # Hub failures can contain signed URLs. Keep those out of logs.
            print(f"{name} · unavailable ({type(exc).__name__})", flush=True)
            failed.append(name)
    if failed:
        raise BenchmarkError("Check the downloads for " + ", ".join(failed))


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("models", nargs="*", help=", ".join(CANDIDATES))
    names = parser.parse_args().models or list(CANDIDATES)
    if not set(names) <= CANDIDATES.keys():
        parser.error("Choose a listed candidate.")
    try:
        fetch(Path.cwd(), names)
    except BenchmarkError as exc:
        parser.error(str(exc))
