import json
import shutil
from pathlib import Path

import pytest

from giwrvu.cli import main
from giwrvu.intake import connect
from giwrvu.refdata.fee_schedule import DATABASE_PATH

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def project(tmp_path):
    shutil.copytree(ROOT / "sample", tmp_path / "sample")
    shutil.copytree(ROOT / "sample/catalog", tmp_path / "catalog")
    folder = tmp_path / "tests/golden"
    folder.mkdir(parents=True)
    cases = [
        {"text": f"Colonoscopy | token {n}", "context": "colon"} for n in range(1, 11)
    ]
    (folder / "golden_cases.json").write_text(
        json.dumps({"settings": {}, "cases": cases})
    )
    return tmp_path


def test_demo_fallback_is_repeatable_and_never_uses_default(project):
    path = project / "db/demo.sqlite3"
    args = ["demo-seed", "--db", str(path)]
    assert main(args, root=project) == main(args, root=project) == 0
    assert not (project / DATABASE_PATH).exists()
    with connect(path) as db:
        for table in ("fee_schedule", "ptp_edits", "unit_limits"):
            assert db.execute(f"SELECT 1 FROM {table}").fetchone()
        cases = db.execute("SELECT * FROM cases").fetchall()
        assert len(cases) == 10
        assert len({(row["site_id"], row["service_date"]) for row in cases}) == 1
        assert all(row["status"] == "draft" and row["spans"] != "[]" for row in cases)
        assert (
            db.execute(
                "SELECT count(*) FROM case_lines WHERE wrvu_credited = '2.00'"
            ).fetchone()[0]
            == 10
        )


def test_demo_rejects_default_even_through_aliases(project):
    path = project / DATABASE_PATH
    assert main(["demo-seed", "--db", str(path)], root=project) == 1
    assert not path.exists()
    path.parent.mkdir(parents=True)
    path.write_bytes(b"untouched")
    alias = project / "alias.db"
    alias.symlink_to(path)
    hardlink = project / "hard.db"
    hardlink.hardlink_to(path)
    for dest in (alias, hardlink):
        assert main(["demo-seed", "--db", str(dest)], root=project) == 1
    assert path.read_bytes() == b"untouched"
