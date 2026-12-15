from io import BytesIO
from zipfile import ZipFile

import pytest

from scripts import fetch_refdata as fetch


def archive(filename="nested/PPRRVU99.CSV"):
    stream = BytesIO()
    with ZipFile(stream, "w") as saved:
        saved.writestr(filename, "Z0001")
    return stream.getvalue()


def fake_cms(monkeypatch, *pages):
    responses = iter(pages)
    requests = []

    def open_page(url, *, timeout):
        requests.append(url)
        return BytesIO(next(responses))

    monkeypatch.setattr(fetch.OPENER, "open", open_page)
    return requests


INDEX = b'<a href="/other">RVU99B</a><a href="/release">RVU99A</a>'
DETAIL = b'<a href="/files/rvu99a-updated.zip">RVU99A - Updated</a>'


def test_fetches_exact_release_and_reuses_saved_zip(monkeypatch, tmp_path):
    requests = fake_cms(monkeypatch, INDEX, DETAIL, archive())
    folder = fetch.fetch_release(tmp_path, "RVU99A")
    assert requests == [
        fetch.LISTING,
        "https://www.cms.gov/release",
        "https://www.cms.gov/files/rvu99a-updated.zip",
    ]
    assert (folder / "nested/PPRRVU99.CSV").is_file()
    assert (tmp_path / "RVU99A.zip").is_file()
    assert fetch.fetch_release(tmp_path, "RVU99A") == folder
    assert len(requests) == 3


@pytest.mark.parametrize(
    "detail",
    [
        b'<a href="/license">I accept</a>',
        b'<form>License agreement <a href="/rvu99a.zip">I accept</a></form>',
        b'<a href="https://other.example/rvu99a.zip">RVU99A</a>',
    ],
)
def test_manual_download_does_not_accept_terms_or_leave_cms(
    monkeypatch, tmp_path, capsys, detail
):
    requests = fake_cms(monkeypatch, INDEX, detail)
    monkeypatch.setattr(fetch, "REFDATA", tmp_path)
    assert fetch.main(["--release", "RVU99A"]) == 1
    message = capsys.readouterr().err
    assert fetch.LISTING in message
    assert "private/refdata/RVU99A.zip" in message
    assert len(requests) == 2
    assert not list(tmp_path.iterdir())


def test_rejects_html_in_place_of_zip(monkeypatch, tmp_path):
    fake_cms(monkeypatch, INDEX, DETAIL, b"<form>Accept license</form>")
    with pytest.raises(ValueError):
        fetch.fetch_release(tmp_path, "RVU99A")
    assert not (tmp_path / "RVU99A.zip").exists()


def test_does_not_extract_outside_release(tmp_path):
    (tmp_path / "RVU99A.zip").write_bytes(archive("../PPRRVU99.csv"))
    with pytest.raises(ValueError):
        fetch.fetch_release(tmp_path, "RVU99A")
    assert not (tmp_path / "PPRRVU99.csv").exists()
