import hashlib
from io import BytesIO

import pytest

from giwrvu.desktop.download import download
from giwrvu.desktop.updates import GIT_OBJECT_ID


def test_release_download_has_an_immutable_public_revision():
    import re

    from giwrvu.desktop.reader import MODEL, PIN

    revision = PIN["revision"]
    assert GIT_OBJECT_ID.fullmatch(revision)
    assert PIN["url"] == (
        f"https://huggingface.co/asadkass/gi-wrvu-readers/resolve/{revision}/{MODEL}"
    )
    assert re.fullmatch("[a-f0-9]{64}", PIN["sha256"])
    assert PIN["bytes"] > 0


def test_release_installer_and_walkthrough_target_the_same_tag():
    import re
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    script = (root / "scripts/install.sh").read_text()
    version = re.search(r"GI_LOG_TAG:-(v\d+\.\d+\.\d+)", script).group(1)
    assert f"/{version}/scripts/install.sh" in (root / "docs/INSTALL.md").read_text()


class Stream(BytesIO):
    def __init__(self, data, offset=0):
        super().__init__(data[offset:])
        self.status = 206 if offset else 200
        self.headers = {"Content-Range": f"bytes {offset}-{len(data) - 1}/{len(data)}"}


@pytest.mark.parametrize("honors_range", [True, False])
def test_resumable_upgrade_switches_only_after_verification(tmp_path, honors_range):
    dest = tmp_path / "weights.gguf"
    dest.write_bytes(b"working version")
    body = b"new verified file"
    sha = hashlib.sha256(body).hexdigest()
    calls = []

    def open_stream(req, timeout):
        calls.append(req.get_header("Range"))
        assert dest.read_bytes() == b"working version"
        return Stream(body, 4 if honors_range else 0)

    dest.with_suffix(".gguf.part").write_bytes(body[:4])
    download("https://example.org/file", dest, sha, len(body), opener=open_stream)
    assert calls == ["bytes=4-"]
    assert dest.read_bytes() == body


def test_bad_hash_does_not_overwrite_existing_file(tmp_path):
    dest = tmp_path / "local.gguf"
    dest.write_bytes(b"good")
    with pytest.raises(ValueError):
        download(
            "https://example.org/file",
            dest,
            "f" * 64,
            3,
            opener=lambda *a, **kw: Stream(b"bad"),
        )
    assert dest.read_bytes() == b"good"
    assert not dest.with_suffix(".gguf.part").exists()


def test_interruption_resumes_without_accepting_truncated_file(tmp_path):
    target = tmp_path / "a"
    sha = hashlib.sha256(b"abcd").hexdigest()
    with pytest.raises(OSError):
        download(
            "https://example.org/file",
            target,
            sha,
            4,
            opener=lambda *a, **kw: Stream(b"ab"),
        )
    assert not target.exists()
    download(
        "https://example.org/file",
        target,
        sha,
        4,
        opener=lambda *a, **kw: Stream(b"abcd", 2),
    )
    assert target.read_bytes() == b"abcd"


@pytest.mark.parametrize("machine,chip", [("x86_64", "x64"), ("arm64", "arm64")])
def test_server_for_chip(tmp_path, monkeypatch, machine, chip):
    import tarfile

    from giwrvu.desktop import assets

    def fetch(url, archive, digest, size):
        assert (
            url.endswith(f"-macos-{chip}.tar.gz")
            and len(digest) == 64
            and size > 1_000_000
        )
        with tarfile.open(archive, "w:gz") as f:
            header = tarfile.TarInfo(f"llama-{assets.BUILD}/llama-server")
            header.mode = 0o755
            header.size = 4
            f.addfile(header, BytesIO(b"test"))

    monkeypatch.setattr(assets, "download", fetch)
    monkeypatch.setattr(assets.subprocess, "run", lambda *a, **kw: None)
    path = assets.server(tmp_path, machine)
    assert path.read_bytes() == b"test"
    assert path.parent == assets.runtime(tmp_path)


def test_no_unverified_server(tmp_path, monkeypatch):
    from giwrvu.desktop import assets

    def bad(*args):
        raise ValueError("bad checksum")

    monkeypatch.setattr(assets, "download", bad)
    with pytest.raises(ValueError):
        assets.server(tmp_path, "x86_64")
    assert not assets.runtime(tmp_path).exists()
    with pytest.raises(ValueError):
        assets.server(tmp_path, "x86")
