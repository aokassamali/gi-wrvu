from datetime import date, timedelta
from zipfile import ZipFile

import pytest

from giwrvu.desktop.storage import Store, validate
from giwrvu.intake import connect


def test_daily_snapshot_and_manual_restore(tmp_path):
    store = Store(tmp_path / "Mac One")
    store.prepare()
    first = store.daily(date(2026, 1, 1))
    assert first == store.daily(date(2026, 1, 1))
    manual = store.backup()
    for i in range(1, 16):
        store.daily(date(2026, 1, 1) + timedelta(days=i))
    assert not first.exists() and len(store.backups()) == 15
    assert manual.exists()
    with connect(store.db) as db:
        db.execute("UPDATE sites SET name='New name'")
    store.restore(manual)
    with connect(store.db) as db:
        assert db.execute("SELECT name FROM sites").fetchone()[0] == "Local site"
    validate(store.db)


def test_moving_keeps_all_settings_and_attachments_but_no_model(tmp_path):
    sender = Store(tmp_path / "Intel")
    sender.prepare()
    with connect(sender.db) as db:
        db.execute("INSERT INTO app_settings VALUES ('contract.base_salary','456')")
        db.execute(
            "INSERT INTO personal_aliases(context,phrase,action_id,from_holdout) VALUES('colon','my example','colon_snare',0)"
        )
        db.execute("INSERT INTO app_settings VALUES('reader.folder','/old/machine')")
    (sender.home / "models" / "weight.gguf").touch()
    target = sender.data / "files" / ("a" * 32 + ".pdf")
    target.parent.mkdir(exist_ok=True)
    target.write_bytes(b"%PDF-test")
    backup = sender.backup("move")
    with ZipFile(backup) as z:
        assert not any("gguf" in path for path in z.namelist())
    new = Store(tmp_path / "Apple")
    new.prepare()
    new.restore(backup, move=True)
    with connect(new.db) as db:
        assert (
            db.execute("SELECT phrase FROM personal_aliases").fetchone()[0]
            == "my example"
        )
        assert (
            db.execute(
                "SELECT value FROM app_settings WHERE name='contract.base_salary'"
            ).fetchone()[0]
            == "456"
        )
        assert (
            db.execute(
                "SELECT 1 FROM app_settings WHERE value='/old/machine'"
            ).fetchone()
            is None
        )
    assert (new.data / "files" / target.name).read_bytes() == target.read_bytes()


def test_import_invalid_or_traversing_never_replaces_working_database(tmp_path):
    s = Store(tmp_path)
    s.prepare()
    src = s.backup()
    with ZipFile(src, "a") as z:
        z.writestr("../file", "no")
    with pytest.raises(ValueError):
        s.restore(src)
    assert not (tmp_path / "file").exists()
    validate(s.db)


@pytest.mark.parametrize(
    "text",
    [
        "Jordan Fairvale | example",
        "MRN: AB-01234",
        "Record no. 23456",
        "10/25/2026",
        "123456789",
    ],
)
def test_pasted_identifier_warning(text):
    from giwrvu.privacy import identifiers

    assert identifiers(text)


def test_problem_zip_and_logs_exclude_values_and_error_messages(tmp_path):
    from giwrvu.desktop.support import log, report

    store = Store(tmp_path)
    store.prepare()
    secrets = (
        "uncopyable text",
        "sample-secret",
        "7654321",
        "sentinel-salary",
        "sensitive-filename",
    )
    with connect(store.db) as db:
        db.execute(
            "INSERT INTO app_settings VALUES ('contract.base_salary',?)", (secrets[3],)
        )
        db.execute(
            "INSERT INTO personal_aliases(context,phrase,action_id,from_holdout) VALUES('colon',?,'colon_snare',0)",
            (secrets[1],),
        )
    try:
        raise ValueError(" ".join(secrets))
    except ValueError as exc:
        log(store, "error", exc)
    logs = store.home / "logs"
    combined = "".join(f.read_text() for f in logs.iterdir())
    assert "ValueError" in combined and all(s not in combined for s in secrets)
    (logs / "ignored.log").write_text(" ".join(secrets))
    with pytest.raises(ValueError):
        report(store, " ".join(secrets), "v1.0.0", "a" * 40)
    problem = report(store, "The page is blank", "v1.0.0", "a" * 40)
    with ZipFile(problem) as archive:
        output = "".join(archive.read(f).decode() for f in archive.namelist())
        assert all(s not in output for s in secrets)
        assert (
            "The page is blank" in output
            and "ValueError" in output
            and "v1.0.0" in output
        )


def test_missing_reference_archive_leaves_data_untouched(tmp_path):
    from giwrvu.desktop.reference import load_local

    store = Store(tmp_path)
    store.prepare()
    with pytest.raises(FileNotFoundError):
        load_local(store)
    validate(store.db)


def test_previous_quarter_loads_alongside_current_without_replacing_it(
    tmp_path, monkeypatch
):
    from giwrvu.desktop.reference import load_local
    from giwrvu.intake import connect

    store = Store(tmp_path)
    store.prepare()
    folder = store.home / "refdata"
    folder.mkdir(exist_ok=True)
    (folder / "PPRRVU27.csv").touch()
    monkeypatch.setattr(
        "giwrvu.desktop.reference.load_fee_schedule", lambda *args: None
    )
    for quarter in ("2026Q4", "2027Q1"):
        q = folder / "ncci" / quarter
        q.mkdir(parents=True)
        (q / "mue.csv").write_text(f"quarter,code,max_units\n{quarter},Z0001,3\n")
        for i in range(1, 5):
            (q / f"ptp-{i}.csv").write_text(
                "quarter,col1,col2,modifier_indicator,effective,deleted\n"
                f"{quarter},Z0001,Z001{i},0,2026-10-01,\n"
            )
    load_local(store)
    with connect(store.db) as db:
        for table in ("ptp_edits", "unit_limits"):
            assert {row[0] for row in db.execute(f"SELECT quarter FROM {table}")} == {
                "2026Q4",
                "2027Q1",
            }
