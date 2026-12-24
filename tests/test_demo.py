import csv
import json
import re
import shutil
from html.parser import HTMLParser
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from giwrvu.catalog import load_catalog
from giwrvu.cli import main
from giwrvu.demo import demo_settings, seed
from giwrvu.engine.resolve import FLAG_MESSAGES
from giwrvu.engine.review_policy import assess
from giwrvu.extract.display import displayed
from giwrvu.extract.matcher import Matcher
from giwrvu.intake import connect, intake
from giwrvu.privacy import identifiers
from giwrvu.refdata.fee_schedule import DATABASE_PATH
from giwrvu.review import Review, ReviewError
from giwrvu.web.app import create_app

ROOT = Path(__file__).resolve().parents[1]


def test_demo_cases_pass_identifier_check_and_match_each_step_once():
    catalog = load_catalog()
    matcher = Matcher(catalog)
    with (ROOT / "sample/demo_cases.csv").open(newline="") as source:
        rows = list(csv.DictReader(source))
    assert len(rows) == 30
    # Check the corrected readings and every multi-step entry before defaults.
    expected = {
        3: {"ercp_sphincterotomy", "ercp_stone_removal", "ercp_stent_place"},
        7: {"sig_biopsy"},
        9: {"ercp_stent_exchange", "ercp_brushing"},
        15: {"colon_snare", "colon_biopsy"},
        21: {"upper_dilation_wire"},
        26: {"ercp_sphincterotomy", "ercp_stone_removal"},
        27: {"ercp_sphincterotomy", "ercp_stone_removal"},
        28: {"ercp_brushing"},
        29: {"sig_snare"},
    }
    for number, row in enumerate(rows, 1):
        assert not identifiers(row["text"]), number
        raw = matcher.match(row["text"], row["context"])
        done = displayed(raw, catalog).actions
        if number in expected:
            assert done == expected[number], number
        elif number == 5:
            assert {"colon_emr", "colon_ablation"} <= done
            assert not raw.extra
        else:
            assert len(done) == 1, number
        assert sum(a.action_id in done for a in raw.actions) == len(done), number


@pytest.fixture
def practice(tmp_path):
    path = tmp_path / "demo.db"
    seed(path, synthetic_only=True)
    _, settings = demo_settings(ROOT, path)
    return path, load_catalog(), settings


def test_installed_practice_uses_only_review_samples(practice):
    path, _, settings = practice
    with (ROOT / "sample/demo_cases.csv").open(newline="") as source:
        rows = [r["text"] for r in csv.DictReader(source) if r["use"] == "review"]
    with connect(path) as db:
        assert [
            r[0] for r in db.execute("SELECT raw_text FROM cases ORDER BY case_id")
        ] == rows
    assert settings.modifier_51 == "off"
    assert settings.separate_service_modifier == "59"
    assert settings.default_eus_extent == "complete"
    assert settings.ercp_image_interpretation_default


def test_sig_practice_credit_includes_the_exam_once(practice):
    path, catalog, settings = practice
    for phrase, expected in [("with snare", "sig_snare"), ("normal", "sig_diagnostic")]:
        (key,) = intake(
            f"Flexible sigmoidoscopy {phrase}",
            1,
            "2099-01-12",
            "sig",
            database=path,
            catalog=catalog,
            settings=settings,
        ).case_ids
        with connect(path) as db:
            lines = db.execute(
                "SELECT action_id, wrvu_credited FROM case_lines WHERE case_id=? AND NOT dropped",
                (key,),
            )
            assert [tuple(row) for row in lines] == [(expected, "1.00")]


def test_review_still_requires_stent_decisions(practice):
    path, catalog, settings = practice
    samples = [
        ("Colonoscopy with colon stent removal", "needs:unmapped"),
        (
            "ERCP with biliary stent removal and metal stent placement",
            "check:removal_plus_placement",
        ),
        (
            "ERCP, old plastic stent removed, new metal stent placed in the bile duct",
            "check:removal_plus_placement",
        ),
    ]
    for text, required in samples:
        ((row, lines),) = intake(
            text,
            1,
            "2099-01-12",
            database=path,
            catalog=catalog,
            settings=settings,
            preview=True,
        ).previews
        with connect(path) as db:
            assert required in assess(row, lines, catalog, db).questions


def test_review_requires_and_applies_the_technique_for_the_other_site(practice):
    path, catalog, settings = practice
    (key,) = intake(
        "EGD with dilation of the pylorus and bougie dilation of the esophagus",
        1,
        "2099-01-12",
        "egd",
        database=path,
        catalog=catalog,
        settings=settings,
    ).case_ids
    service = Review(path, catalog, settings)
    with pytest.raises(ReviewError):
        service.change(key, "confirm")
    with TestClient(create_app(path)) as client:
        url = f"/review/{key}"
        page = client.get("/review")
        card = next(c for c in page.context["cards"] if c["id"] == key)
        assert card["group"] == "needs"
        (item,) = card["questions"]
        assert "pylorus" in item["subject"].phrase
        assert "Which technique" in page.text and f'{url}/dilation"' in page.text
        line_id = item["line"]["line_id"]
        with pytest.raises(ReviewError):
            service.change(key, "dilation", line_id=line_id, action="upper_biopsy")
        with pytest.raises(ReviewError):
            service.change(key, "looks_right", line_id=line_id)
        answer = client.post(
            f"{url}/dilation",
            data={"line_id": line_id, "action": "upper_dilation_gastroduodenal"},
        )
        updated = next(c for c in answer.context["cards"] if c["id"] == key)
        assert not updated["questions"]
        assert {
            line["action_id"] for line in updated["lines"] if not line["dropped"]
        } == {"upper_dilation_wire", "upper_dilation_gastroduodenal"}
        changed = client.post(f"{url}/change_answer", data={"index": "0"})
        changed_card = next(c for c in changed.context["cards"] if c["id"] == key)
        (question,) = changed_card["questions"]
        assert question["key"] == "needs:dilation_technique"
        service.change(
            key,
            "dilation",
            line_id=question["line"]["line_id"],
            action="upper_dilation_balloon",
        )
        assert service.change(key, "confirm")


def write_examples(root, examples):
    with (root / "sample/demo_cases.csv").open("w", newline="") as output:
        writer = csv.writer(output)
        writer.writerow(["use", "context", "text"])
        writer.writerows(("review", context, text) for context, text in examples)


@pytest.fixture
def project(tmp_path):
    shutil.copytree(ROOT / "sample", tmp_path / "sample")
    shutil.copytree(ROOT / "sample/catalog", tmp_path / "catalog")
    write_examples(
        tmp_path, [("colon", f"Colonoscopy | token {n}") for n in range(1, 11)]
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
    write_examples(project, examples)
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
                'action="/review/10/edit"',
                "Start over",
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
