"""All file and repository roots in these tests are temporary."""

from io import BytesIO
from pathlib import Path

import pytest
from starlette.datastructures import Headers, UploadFile

from giwrvu.credentials.files import MAX_BYTES, Attachments

PDF = b"%PDF-1.7\nsynthetic\n%%EOF"
PNG = b"\x89PNG\r\n\x1a\nsynthetic"
JPEG = b"\xff\xd8\xff\xe0synthetic\xff\xd9"


def upload(name="slip.pdf", data=PDF, mime="application/pdf"):
    return UploadFile(
        BytesIO(data), filename=name, headers=Headers({"content-type": mime})
    )


def test_repository_rejected_before_touching_the_upload(tmp_path):
    repo = tmp_path / "repo"
    folder = repo / "docs"
    folder.mkdir(parents=True)
    store = Attachments(folder / "demo.db", repo)
    doc = upload()
    with pytest.raises(ValueError, match="private/"), store.copy(doc):
        pytest.fail()
    assert doc.file.tell() == 0 and not (folder / "files").exists()
    alias = tmp_path / "alias"
    alias.symlink_to(folder, target_is_directory=True)
    with pytest.raises(ValueError, match="private/"):
        Attachments(alias / "a.db", repo).folder()


@pytest.mark.parametrize(
    ("name", "mime", "data"),
    [
        ("../../Slip.pdf", "application/pdf", PDF),
        ("pic.PNG", "image/png", PNG),
        ("pic.jpg", "image/jpeg", JPEG),
        ("pic.jpeg", "image/jpeg", JPEG),
    ],
)
def test_generated_names_and_local_label(tmp_path, name, mime, data):
    folder = tmp_path / "private" / "log"
    folder.mkdir(parents=True)
    store = Attachments(folder / "test.db", tmp_path)
    with store.copy(upload(name, data, mime)) as (filename, label):
        assert label == Path(name).name
        assert Path(filename).name == filename and filename != label
        assert store.path(filename).parent == folder / "files"
    assert store.path(filename).read_bytes() == data
    with store.copy(upload(name, data, mime)) as (second, _):
        assert filename != second


def test_no_file_remains_if_saving_the_entry_fails(tmp_path):
    store = Attachments(tmp_path / "test.db", tmp_path / "repo")
    with pytest.raises(RuntimeError), store.copy(upload()):
        raise RuntimeError("fail")
    assert list(store.folder().iterdir()) == []


@pytest.mark.parametrize(
    ("name", "mime", "data"),
    [
        ("wrong.txt", "text/plain", b"text"),
        ("pic.jpg", "image/jpeg", PDF),
        ("slip.pdf", "application/pdf", b"<html>"),
        ("pic.png", "text/html", PNG),
        ("pic.exe", "image/png", PNG),
        ("pic.png", "image/png", b""),
    ],
)
def test_invalid_upload(tmp_path, name, mime, data):
    store = Attachments(tmp_path / "test.db", tmp_path / "repo")
    with pytest.raises(ValueError, match="PDF"), store.copy(upload(name, data, mime)):
        pytest.fail()


def test_file_size_limit_is_inclusive(tmp_path):
    store = Attachments(tmp_path / "test.db", tmp_path / "repo")
    with store.copy(upload(data=PDF.ljust(MAX_BYTES, b" "))) as (name, _):
        assert store.path(name).stat().st_size == 10 * 1024 * 1024
    with (
        pytest.raises(ValueError, match="10 MB"),
        store.copy(upload(data=PDF.ljust(MAX_BYTES + 1, b" "))),
    ):
        pytest.fail()


def test_reject_symlinks_and_path_traversal(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    store = Attachments(tmp_path / "test.db", repo)
    with pytest.raises(ValueError):
        store.path("../anything.pdf")
    with store.copy(upload()) as (name, _):
        pass
    link = store.folder() / ("a" * 32 + ".pdf")
    link.symlink_to(store.path(name))
    with pytest.raises(ValueError):
        store.path(link.name)
    unsafe = tmp_path / "elsewhere"
    unsafe.mkdir()
    (unsafe / "files").symlink_to(repo, target_is_directory=True)
    with pytest.raises(ValueError):
        Attachments(unsafe / "test.db", repo).folder()
