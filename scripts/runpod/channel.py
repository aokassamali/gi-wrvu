"""Small standard-library transfer endpoint sent over host-pinned SSH."""

import hashlib
import json
import sys
import tarfile
from pathlib import Path


def file_at(root, name):
    path = root / name
    if path.resolve() != path or not path.is_relative_to(root):
        raise ValueError("Refused redirected path.")
    return path


def install(root, digest, stream):
    # Manifest first. Never call extractall, and never replace a checkpoint.
    expected = {"manifest.json": digest}
    with tarfile.open(fileobj=stream, mode="r|gz") as tar:
        for entry in tar:
            if (
                entry.name not in expected
                or not entry.isreg()
                or entry.size > 100_000_000
            ):
                raise ValueError("Unexpected transfer entry.")
            data = tar.extractfile(entry).read()
            if hashlib.sha256(data).hexdigest() != expected.pop(entry.name):
                raise ValueError("Transfer checksum mismatch.")
            if entry.name == "manifest.json":
                expected.update(json.loads(data)["files"])
            path = file_at(root, entry.name)
            path.parent.mkdir(parents=True, exist_ok=True)
            temp = file_at(root, entry.name + ".upload")
            temp.write_bytes(data)
            temp.replace(path)
    if expected:
        raise ValueError("Truncated upload.")


def status(out):
    path = out / "status.json"
    if not path.exists():
        return {"status": "waiting_for_queue", "jobs": {}}
    result = json.loads(path.read_bytes())
    progress = {}
    for name, state in result["jobs"].items():
        record = file_at(out, name + "/record.json")
        if state in ("running", "finished", "paused") and record.is_file():
            data = json.loads(record.read_bytes())
            progress[name] = [
                data.get("trained_notes", 0),
                *(len(data["answers"][m]) for m in ("with_type", "without_type")),
            ]
    result["progress"] = progress
    return result


def main(action, pod, digest, options):
    if Path("/tmp/m6b2.id").read_text() != pod:
        raise ValueError("Unexpected Pod.")
    root = Path("/workspace/m6b2") / digest
    out = root / "bench/out/pod"
    if action == "send":
        go = Path("/tmp/m6b2.go")
        if go.exists() or Path("/tmp/m6b2.pause").exists():
            raise ValueError("Already authorized this boot.")
        install(root, digest, sys.stdin.buffer)
        temp = go.with_suffix(".upload")
        temp.write_text(json.dumps(dict(pod=pod, bundle=digest, **options)))
        temp.replace(go)
        print(digest)
    elif action == "pause":
        Path("/tmp/m6b2.pause").touch()
    elif action == "status":
        print(json.dumps(status(out)))
    elif action == "pull":
        with tarfile.open(mode="w|", fileobj=sys.stdout.buffer) as tar:
            for name in options:
                path = file_at(out, name)
                if not path.is_file() or path.stat().st_size > 128_000_000:
                    raise ValueError("Invalid output.")
                tar.add(path, arcname=name, recursive=False)
    else:
        raise ValueError("Unknown action.")


if __name__ == "__main__":
    main(*sys.argv[1:4], json.loads(sys.argv[4]))
