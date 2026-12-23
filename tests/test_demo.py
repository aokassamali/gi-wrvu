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
        for key in (1, 2, 3, 10):
            client.post(f"/review/{key}/screening", data={"screening": "none"})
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
        questions = re.findall(r'<div class="question".*?</div>', html, re.DOTALL)
        assert questions
        for question in questions:
            assert "{" not in question
            assert re.search(r'<small class="subject">About "[^"]+"', question)
        assert all(
            term in html
            for term in (
                'action="/review/10/reopen"',
                "Start this case over",
                "card check",
                "card needs",
                "card clear",
            )
        )
        for page in (html, client.get("/help").text, client.get("/settings").text):
            parser = VisibleText()
            parser.feed(page)
            visible = " ".join(parser.text)
            forbidden = r"\b(?:variants?|attributes?|details|aliases|alias|spans?|unmapped)\b|\b(?:needs|check):\w+"
            assert not re.search(forbidden, visible, re.IGNORECASE)
            assert not re.search(r"\bApply\b", visible)


def test_every_review_question_has_a_subject_and_resolved_placeholders(project):
    """Exercise every question type, including follow-ups, with only made-up data."""
    fields = {
        "scope",
        "extent",
        "ducts",
        "duct",
        "count",
        "technique",
        "site",
        "type",
        "risk",
        "payer",
        "screening",
        "incomplete",
        "provider",
        "procedure_type",
        "sweep_result",
        "incomplete_line",
        "colon_extent",
        "sedation_minutes",
        "extent_reached",
        "comparator",
        "same_lesion",
        "same_site",
        "same_duct",
    }
    folder = project / "catalog"
    with (folder / "prompts.csv").open("w") as output:
        output.write("group,attr,value,question,option_label,why,document\n")
        for field in sorted(fields):
            other = " or {other_phrase}" if field.startswith("same_") else ""
            output.write(
                f"any,{field},,Choose for {{phrase}}{other}?,,Reason.,Record the choice.\n"
            )
    with (folder / "actions.csv").open("a") as output:
        output.write(
            "option,unlisted,Option,site,left,Z0010,,per_site,,needs:unlisted,lead,test,,\n"
        )
        output.write("plan,colon,Plan,payer,first,Z0002,,one,,,sheet,test,,\n")
        output.write("style,colon,Style,technique,round,Z0003,,one,,,sheet,test,,\n")
        output.write("group,colon,Group,,,Z0005,,one,piece@same_site,,sheet,test,,\n")
        output.write(
            "colon_screening_medicare,colon,Start,risk,average,Z0006,,one,,,sheet,test,,\n"
        )
    with (folder / "aliases.csv").open("a") as output:
        output.write(
            "colon,option,option,site=left,,\ncolon,plan,plan,,,\ncolon,style,style,,,\ncolon,bundle,group,,,\n"
        )
    db = project / "demo.db"
    assert main(["demo-seed", "--db", str(db)], root=project) == 0
    seen = set()

    def inspect(page):
        assert page.status_code == 200
        prompts = re.findall(r'<div class="question".*?</div>', page.text, re.DOTALL)
        assert len(prompts) == page.text.count('class="question"') > 0
        for prompt in prompts:
            assert "{" not in prompt
            assert re.search(r'<small class="subject">About "[^"]+"', prompt)
            seen.add(re.search('data-prompt="([^"]+)"', prompt)[1])

    with TestClient(create_app(db, root=project)) as client:
        inspect(client.get("/review"))
        for context, text in [
            ("colon", "Colonoscopy | halt | EGD"),
            ("egd", "timer"),
            ("colon", "Colonoscopy"),
            ("", "unknown"),
            ("egd", "choice"),
            ("egd", "token"),
            ("eus", "shape"),
            ("ercp", "pin | cannulation | sweep"),
            ("colon", "triangle | token"),
            ("colon", "bundle | token"),
            ("colon", "plan | style | option"),
            ("ercp", "ERCP | failed cannulation"),
        ]:
            inspect(
                client.post(
                    "/add",
                    data={
                        "site_id": 1,
                        "service_date": "2099-01-12",
                        "context": context,
                        "text": text,
                    },
                )
            )
        inspect(
            client.post("/review/11/exam_choice", data={"exam": "colon_diagnostic@0/0"})
        )
        inspect(
            client.post("/review/11/exam_choice", data={"decision": "past_flexure"})
        )
        inspect(
            client.post(
                "/review/12/sedation", data={"source": "timer@0", "decision": "self"}
            )
        )
        inspect(client.post("/review/13/screening", data={"screening": "medicare"}))
        assert seen == fields
