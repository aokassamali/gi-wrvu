"""Pin and exercise the official Mac runtime before activating a release."""

import subprocess
import tarfile
import tempfile
from pathlib import Path

from giwrvu.desktop.download import download

BUILD = "b13132"
MAC = {
    "arm64": (
        "arm64",
        "32af61fb235f2cced4a291977c425926884e6f2dc59bdd72017fa8285cabe7db",
        17266103,
    ),
    "x86_64": (
        "x64",
        "74bfdbd08e8443ed6773c5027c9b2b9b71a5c557da68e95fffae665fa7d7cc34",
        12840545,
    ),
}


def runtime(folder):
    return folder / "runtime" / ("llama-" + BUILD)


def server(folder, machine):
    if machine not in MAC:
        raise ValueError("This Mac needs a supported chip.")
    chip, sha, size = MAC[machine]
    url = f"https://github.com/ggml-org/llama.cpp/releases/download/{BUILD}/llama-{BUILD}-bin-macos-{chip}.tar.gz"
    with tempfile.TemporaryDirectory(dir=folder) as tmp:
        archive = Path(tmp) / "runtime.tar.gz"
        download(url, archive, sha, size)
        dest = folder / "runtime"
        dest.mkdir(mode=0o700)
        with tarfile.open(archive, "r:gz") as package:
            # Internal dylib symlinks are required. Reject links outside the fresh tree.
            package.extractall(dest, filter="data")
    binary = runtime(folder) / "llama-server"
    # Never override Gatekeeper. An unexpected quarantine needs local review.
    if Path("/usr/bin/xattr").exists():
        result = subprocess.run(
            ["/usr/bin/xattr", "-p", "com.apple.quarantine", binary],
            capture_output=True,
            check=False,
        )
        if result and result.returncode == 0:
            raise RuntimeError(
                "macOS marked the reader for review. Ask your helper before continuing."
            )
    subprocess.run([binary, "--version"], check=True, timeout=25, capture_output=True)
    return binary
