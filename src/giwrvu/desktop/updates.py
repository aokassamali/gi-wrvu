"""Tagged source archives. This file is also run by the installer before uv sync."""

import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path
from urllib.request import Request, urlopen

REPO = "aokassamali/gi-wrvu"
TAG = re.compile(r"v(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)")
GIT_OBJECT_ID = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
MAX_RELEASE = 96 * 1024**2


def candidate(installed, release):
    if (
        not isinstance(release, dict)
        or release.get("draft")
        or release.get("prerelease")
    ):
        return None
    name = release.get("tag_name")
    match = TAG.fullmatch(name) if isinstance(name, str) else None
    if not match or tuple(map(int, match.groups())) <= tuple(
        map(int, TAG.fullmatch(installed).groups())
    ):
        return None
    return name, str(release.get("body") or "An update is available.")[:1800]


def available(installed, fixtures=None):
    """Let ReleaseCheck distinguish an unanswered check from a current release."""
    if fixtures:
        release = json.loads((fixtures / "latest.json").read_text())
    else:
        request = Request(
            f"https://api.github.com/repos/{REPO}/releases/latest",
            headers={"User-Agent": "GI-Log-Update"},
        )
        with urlopen(request, timeout=3) as response:
            release = json.loads(response.read(256 * 1024))
    if not isinstance(release, dict) or not TAG.fullmatch(release.get("tag_name", "")):
        raise ValueError("Missing release version.")
    return candidate(installed, release)


def unpack(archive, target):
    target.mkdir(parents=True, exist_ok=True)
    with tarfile.open(archive, "r:gz") as package:
        size = 0
        for item in package:
            name = item.name.partition("/")[2]
            path = Path(name)
            size += item.size
            if (
                size > MAX_RELEASE
                or item.name.startswith("/")
                or name.startswith("/")
                or ".." in item.name.split("/")
                or "private" in path.parts
                or ".venv" in path.parts
                or not (item.isfile() or item.isdir())
            ):
                raise ValueError("Unsafe release file.")
            if not name or item.isdir():
                continue
            dest = target / path
            dest.parent.mkdir(parents=True, exist_ok=True)
            with package.extractfile(item) as src, dest.open("xb") as output:
                shutil.copyfileobj(src, output)
            if item.mode & 0o111:
                dest.chmod(0o700)
        sha = package.pax_headers.get("comment", "")
        if not GIT_OBJECT_ID.fullmatch(sha) or not (target / "uv.lock").is_file():
            raise ValueError("Missing release identity.")
        return sha


def stage(home, tag, archive, uv):
    if not TAG.fullmatch(tag):
        raise ValueError("Invalid tag.")
    releases = home / "releases"
    releases.mkdir(mode=0o700, parents=True, exist_ok=True)
    # Virtual environments contain absolute paths. Build in a new permanent folder.
    folder = Path(tempfile.mkdtemp(prefix=tag + "-", dir=releases))
    try:
        sha = unpack(archive, folder)
        (folder / "release.json").write_text(
            json.dumps({"version": tag, "commit": sha})
        )
        env = {
            k: v
            for k, v in os.environ.items()
            if k
            not in {"VIRTUAL_ENV", "PYTHONPATH", "UV_PROJECT_ENVIRONMENT", "UV_PYTHON"}
        }
        subprocess.run(
            [
                uv,
                "sync",
                "--locked",
                "--no-dev",
                "--no-group",
                "ml",
                "--python",
                "3.12",
            ],
            cwd=folder,
            env=env,
            check=True,
            timeout=300,
        )
        return folder
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)
        raise


def fetch(home, tag, fixtures=None):
    if not TAG.fullmatch(tag):
        raise ValueError("Invalid release tag.")
    with tempfile.TemporaryDirectory(dir=home) as tmp:
        archive = Path(tmp) / "release.tar.gz"
        if fixtures:
            archive = fixtures / (tag + ".tar.gz")
        else:
            url = f"https://codeload.github.com/{REPO}/tar.gz/refs/tags/{tag}"
            with urlopen(url, timeout=30) as source, archive.open("xb") as f:
                content = source.read(MAX_RELEASE + 1)
                if len(content) > MAX_RELEASE:
                    raise ValueError("Release too large.")
                f.write(content)
        return stage(home, tag, archive, (home / "uv-path").read_text().strip())


def activate(home, folder):
    link = home / "switch"
    link.unlink(missing_ok=True)
    link.symlink_to(folder.resolve(), target_is_directory=True)
    link.replace(home / "current")


def begin(store, folder, backup):
    from giwrvu.desktop.storage import atomic

    home = store.home
    old = (home / "current").resolve()
    atomic(
        home / "pending.json", json.dumps({"previous": old.name, "backup": backup.name})
    )
    activate(home, folder)


def recover(store):
    home = store.home
    marker = home / "pending.json"
    if not marker.exists():
        return False
    previous = json.loads(marker.read_text())
    old = home / "releases" / previous["previous"]
    if old.resolve().parent != home / "releases" or not old.is_dir():
        raise ValueError("Missing previous release.")
    activate(home, old)
    backup = home / "backups" / previous["backup"]
    if backup not in store.backups():
        raise ValueError("Missing update backup.")
    store.restore(backup, rollback=True)
    marker.unlink()
    return True


if __name__ == "__main__":
    _, root, version, package, uv = sys.argv
    print(stage(Path(root), version, Path(package), uv))
