import sqlite3
from contextlib import closing
from io import BytesIO
from zipfile import ZipFile

import pytest

from giwrvu.refdata.ncci import quarter_for_release
from scripts import fetch_refdata as fetch


def archive(filename="nested/PPRRVU99.CSV", contents="Z0001"):
    stream = BytesIO()
    with ZipFile(stream, "w") as saved:
        saved.writestr(filename, contents)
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


@pytest.mark.parametrize("letter", "ABCD")
def test_ncci_quarter_follows_release(letter):
    assert quarter_for_release("RVU99" + letter) == f"2099Q{'ABCD'.index(letter) + 1}"


def ptp_page(prefix="/files/zip/"):
    return b"".join(
        (
            f'<a href="{prefix}medicare-ncci-q2-2099-practitioner-ptp-edits-ccipra-v999r0-f{n}.zip">'
            f"Practitioner PTP Edits v999r0 ({n} Records)</a>"
        ).encode()
        for n in range(1, 5)
    )


MUE_PAGE = b"""
    <a href="/q2-2099-changes.zip">Practitioner Services MUE Quarterly Additions</a>
    <a href="/q2-2099-hospital.zip">Hospital Services MUE Table</a>
    <a href="/q1-2099-other.zip">Practitioner Services MUE Table</a>
    <a href="/files/zip/medicare-ncci-q2-2099-practitioner-services-mue-table.zip">Practitioner Services MUE Table_R1 (ZIP)</a>
"""


def test_ncci_fetch_stops_at_license_and_resumes_offline(monkeypatch, tmp_path, capsys):
    db = tmp_path / "fees.sqlite3"
    monkeypatch.setattr(fetch, "DATABASE", db)
    requests = fake_cms(
        monkeypatch,
        ptp_page("/license/ama?file=%2Ffiles%2Fzip%2F"),
        MUE_PAGE,
        archive("mue.csv", "quarter,code,max_units\n2099Q2,Z0001,2\n"),
    )
    monkeypatch.setattr(fetch, "REFDATA", tmp_path)
    assert fetch.main(["--ncci", "--release", "RVU99B"]) == 1
    message = capsys.readouterr().err
    assert "2099Q2" in message and fetch.PTP_PAGE in message
    assert "private/refdata/" in message and "ptp-4.zip" in message
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute("SELECT count(*) FROM unit_limits").fetchone() == (1,)
    assert requests == [
        fetch.PTP_PAGE,
        fetch.MUE_PAGE,
        "https://www.cms.gov/files/zip/medicare-ncci-q2-2099-practitioner-services-mue-table.zip",
    ]
    for n in range(1, 5):
        path = (
            tmp_path
            / f"medicare-ncci-q2-2099-practitioner-ptp-edits-ccipra-v999r0-f{n}.zip"
        )
        path.write_bytes(
            archive(
                "ptp.csv",
                "quarter,col1,col2,modifier_indicator,effective,deleted\n"
                f"2099Q2,Z000{n},Z0010,1,20990401,\n",
            )
        )
    pairs, limits = fetch.fetch_ncci(tmp_path, "2099Q2")
    assert len(pairs) == 4 and all(p.is_file() for p in pairs)
    assert limits.is_file()
    assert fetch.main(["--ncci", "--release", "RVU99B"]) == 0
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute("SELECT count(*) FROM ptp_edits").fetchone() == (4,)
    assert len(requests) == 3


def test_cli_never_downloads_pairs_even_with_direct_links(monkeypatch, tmp_path):
    other = b'<a href="/q2-2099-hospital.zip">Hospital PTP Edits</a>'
    requests = fake_cms(
        monkeypatch,
        other + ptp_page(),
        MUE_PAGE,
        archive("mue.txt"),
    )
    pairs, limits = fetch.fetch_ncci(tmp_path, "2099Q2")
    assert len(pairs) == 4 and not any(p.is_file() for p in pairs)
    assert limits.is_file()
    assert not any("hospital" in url or "ccipra" in url for url in requests)
    assert len(requests) == 3


@pytest.mark.parametrize(
    "table_stem", ["test_PractitionerServices_MUE", "test_MUE_PractitionerServices_TAB"]
)
def test_reuses_extracted_practitioner_files_without_network(
    monkeypatch, tmp_path, table_stem
):
    requests = fake_cms(monkeypatch)
    parts = []
    folder = tmp_path / "ncci/2027Q1"
    folder.mkdir(parents=True)
    for n in range(1, 5):
        part = folder / f"CCIPRA-v330r0-F{n}.TXT"
        part.touch()
        part.with_suffix(".xlsx").touch()
        parts.append(part)
    table = tmp_path / f"{table_stem}_01-01-2027_R1.csv"
    table.touch()
    (tmp_path / "CCIPRA-v323r0-F1.txt").touch()
    (tmp_path / "test_PractitionerServices_MUE_04-01-2027.csv").touch()
    assert fetch.fetch_ncci(tmp_path, "2027Q1") == (parts, table)
    assert not requests


def test_missing_pair_part_does_not_request_saved_mue(monkeypatch, tmp_path, capsys):
    requests = fake_cms(monkeypatch, b"")
    folder = tmp_path / "ncci/2027Q1"
    folder.mkdir(parents=True)
    (folder / "mue.zip").touch()
    for n in range(1, 4):
        (folder / f"CCIPRA-v330r0-F{n}.txt").touch()
    (tmp_path / "CCIPRA-v323r0-F4.txt").touch()
    parts, limits = fetch.fetch_ncci(tmp_path, "2027Q1")
    assert limits.is_file()
    assert [p.is_file() for p in parts] == [True, True, True, False]
    assert requests == [fetch.PTP_PAGE]
    message = capsys.readouterr().err
    assert (
        "ptp-4.zip" in message and "ptp-1.zip" not in message and "MUE" not in message
    )
