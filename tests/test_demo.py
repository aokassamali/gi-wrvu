import json
import re
import shutil
from html.parser import HTMLParser
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from giwrvu.cli import main
from giwrvu.engine.resolve import FLAG_MESSAGES
from giwrvu.intake import connect
from giwrvu.refdata.fee_schedule import DATABASE_PATH
from giwrvu.web.app import create_app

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


class VisibleText(HTMLParser):
    def __init__(self):
        super().__init__()
        self.text = []
        self.in_field = False

    def handle_starttag(self, tag, attrs):
        if tag in {"label", "legend"}:
            self.in_field = True

    def handle_endtag(self, tag):
        if tag in {"label", "legend"}:
            self.in_field = False

    def handle_data(self, data):
        if self.in_field:
            assert data.strip().casefold().strip(":") != "scope"
        self.text.append(data)


def test_every_demo_card_state_and_flag_use_visible_language(project):
    examples = [
        ("colon", "Colonoscopy"),
        ("colon", "token hazy"),
        ("colon", "Colonoscopy | sp emr | snare"),
        ("ercp", "pin | failed cannulation"),
        ("egd", "choice"),
        ("eus", "shape"),
        ("egd", "token"),
        ("ercp", "sweep | no stone"),
        ("egd", "timer"),
        ("colon", "Colonoscopy | token"),
    ]
    path = project / "tests/golden/golden_cases.json"
    path.write_text(
        json.dumps(
            {
                "settings": {},
                "cases": [{"context": c, "text": t} for c, t in examples],
            }
        )
    )
    database = project / "demo.db"
    assert main(["demo-seed", "--db", str(database)], root=project) == 0
    with TestClient(create_app(database, root=project)) as client:
        client.post("/review/10/confirm")
        client.post("/review/3/later", data={"reason": "Review soon"})
        with connect(database) as db:
            flags = [k for k in FLAG_MESSAGES if k.startswith(("check:", "needs:"))]
            db.execute(
                "UPDATE cases SET reasons=? WHERE case_id=2",
                (json.dumps(flags + ["needs:unknown"]),),
            )
        html = client.get("/review").text
        assert html.count('<section class="card ') == 10
        assert all(
            term in html
            for term in ("Reopen", "Resume", "card check", "card needs", "card clear")
        )
        for page in (html, client.get("/help").text, client.get("/settings").text):
            parser = VisibleText()
            parser.feed(page)
            visible = " ".join(parser.text)
            forbidden = r"\b(?:variants?|attributes?|details|aliases|alias|spans?|unmapped)\b|\b(?:needs|check):\w+"
            assert not re.search(forbidden, visible, re.IGNORECASE)
            assert not re.search(r"\bApply\b", visible)
