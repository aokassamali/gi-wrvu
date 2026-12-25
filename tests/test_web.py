import re
import shutil
from decimal import Decimal
from html import unescape
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from giwrvu.cli import main
from giwrvu.intake import connect
from giwrvu.refdata.fee_schedule import load_fee_schedule
from giwrvu.refdata.ncci import load_ptp_edits, load_unit_limits
from giwrvu.web.app import create_app, serve

SAMPLE = Path(__file__).resolve().parents[1] / "sample"


@pytest.fixture
def project(tmp_path):
    shutil.copytree(SAMPLE, tmp_path / "sample")
    # Exercise the original month-only log throughout the Review and Summary tests.
    example = tmp_path / "sample/settings.example.toml"
    example.write_text(
        example.read_text().replace(
            'date_precision = "day"', 'date_precision = "month"'
        )
    )
    shutil.copytree(SAMPLE / "catalog", tmp_path / "catalog")
    (tmp_path / "catalog/prompts.csv").write_text(
        "group,attr,value,question,option_label,why,document\n"
        "eus,extent,complete,How much of the shape?,Entire shape,The shape can change.\n"
        "eus,extent,limited,How much of the shape?,One corner,The shape can change.\n"
        "other,scope,stoma,Which path?,Path B,Two paths.\n"
        "upper,scope,egd,Which route?,Route A,Two routes.\n"
        "ercp,count,,How many? {phrase},,One per item.,Record the number.\n"
        "any,procedure_type,colon,Pick a group?,C group,Group reason.\n"
        "any,procedure_type,egd,Pick a group?,G group,Group reason.\n"
        "any,procedure_type,ercp,Pick a group?,R group,Group reason.\n"
        "any,procedure_type,eus,Pick a group?,U group,Group reason.\n"
        "any,procedure_type,sig,Pick a group?,S group,Group reason.\n"
        "ercp,sweep_result,drop,Keep the item?,Discard item,Item reason.\n"
        "ercp,sweep_result,keep,Keep the item?,Retain item,Item reason.\n"
        "any,incomplete_line,,Which row?,,Row reason.\n"
        "colon,colon_extent,past_flexure,Which edge?,Far side,Edge reason.,Save the point.\n"
        "colon,colon_extent,short_of_flexure,Which edge?,Near side,Edge reason.,Save the point.\n"
        "colon,medicare,yes,Which plan?,First plan,Plan reason.\n"
        "colon,medicare,no,Which plan?,Second plan,Plan reason.\n"
        "sedation,sedation_minutes,,How long?,,Time reason.\n"
        "any,extent_reached,,Which point?,,Point reason.\n"
        "unlisted,fistula,round,Which shape?,Round tile,Shape reason.\n"
        "unlisted,fistula,square,Which shape?,Square tile,Shape reason.\n"
        "unlisted,comparator,,Which number?,,Number reason.\n"
        "any,same_lesion,same,Match the two? {phrase} and {other_phrase},Together,Pair reason.,Record both shapes.\n"
        "any,same_lesion,different,Match the two? {phrase} and {other_phrase},Apart,Pair reason.,Record both shapes.\n"
        "ercp,same_duct,same,One route?,Same route,Route reason.\n"
        "ercp,same_duct,different,One route?,Separate routes,Route reason.\n"
        "any,site,left,Which side?,First side,Pick a side.\n"
        "any,site,right,Which side?,Other side,Pick a side.\n"
        "ercp,duct,biliary,Which duct? {phrase},Left,Two choices.,Record the number.\n"
        "ercp,duct,pancreatic,Which duct? {phrase},Right,Two choices.,Record the number.\n"
    )
    with (tmp_path / "catalog/actions.csv").open("a") as file:
        file.write(
            "option,unlisted,Left,site,left,Z0010,,per_site,,needs:unlisted,lead,test,,\n"
        )
        file.write(
            "option,unlisted,Right,site,right,Z0019,,per_site,,needs:unlisted,lead,test,,\n"
        )
        for shape in ("round", "square"):
            file.write(
                f"tile,unlisted,Tile,fistula,{shape},Z0010,,per_site,,needs:unlisted,lead,test,Z0003,\n"
            )
    with (tmp_path / "catalog/aliases.csv").open("a") as file:
        file.write("colon,round tile,tile,fistula=round,needs:unlisted,\n")
        file.write("colon,square tile,tile,fistula=square,needs:unlisted,\n")
        file.write("colon,option,option,,,\n")
        file.write("colon,dotted,_included,,check:variant,Dotted shape hint.\n")
        file.write("colon,striped,_included,,check:variant,Striped shape hint.\n")
    (tmp_path / "catalog/learn.csv").write_text(
        "section,title,body,example\n"
        "Shape notes,The plain exam is included,White circle.,First example.\n"
        "Shape notes,The most extensive service wins on one lesion,Blue rectangle.,\n"
        "Marks,59 or XS: two shapes,Orange triangle.,Try a square.\n"
        "Marks,52 and 53: other shapes,Green dot.,\n"
        "Marks,22: extra shapes,Blue dot.,\n"
        "Marks,PT and 33: more shapes,Red dot.,\n"
        "Marks,51: another shape,Purple dot.,\n"
        "Marks,26: outline,Black dot.,\n"
        "Shape notes,Why two codes do not add up to their sum,Yellow rectangle.,\n"
        "Shape notes,ERCP,Route comparison.,\n"
    )
    database = tmp_path / "test.sqlite3"
    load_fee_schedule(SAMPLE / "fee_schedule.csv", database, "SAMPLE")
    return tmp_path, database


@pytest.fixture
def client(project):
    root, db = project
    with TestClient(create_app(db, root=root)) as browser:
        yield browser


def form(text):
    return {
        "text": text,
        "site_id": "1",
        "service_date": "2099-01-12",
        "context": "colon",
    }


def test_navigation_headers_empty_state_and_local_assets(client):
    assert client.get("/").url.path == "/add"
    page = client.get("/add")
    assert page.status_code == 200 and "no-store" in page.headers["cache-control"]
    assert "default-src 'self'" in page.headers["content-security-policy"]
    # Browsers send Origin: null on ordinary POSTs under no-referrer.
    assert page.headers["referrer-policy"] == "same-origin"
    assert (
        client.post("/settings/contract", headers={"origin": "null"}).status_code == 403
    )
    for label in (
        "Add cases",
        "Review",
        "Summary",
        "Credentials",
        "ERCP",
        "EUS",
        "EGD",
        "Colonoscopy",
        "Flex sig",
        "Work it out",
    ):
        assert label in page.text
    assert (
        "<textarea" in page.text
        and ".txt,.csv" in page.text
        and 'hx-post="/add"' in page.text
    )
    assert "https://" not in page.text and "http://" not in page.text
    assets = re.findall(r'(?:src|href)="(/static/[^"]+)"', page.text)
    assert len([asset for asset in assets if asset.endswith(".css")]) == 1
    assert any("htmx" in path for path in assets)
    for url in assets:
        assert client.get(url).status_code == 200
    assert "No cases" in client.get("/review").text
    assert "Monthly review" in client.get("/month").text
    assert "Download calendar file" in client.get("/credentials").text
    assert client.get("/docs").status_code == 404


def test_review_order_escaping_line_links_and_confirmation_controls(client, project):
    load_ptp_edits([SAMPLE / "ptp_edits.csv"], project[1], "2099Q1")
    load_unit_limits(SAMPLE / "unit_limits.csv", project[1], "2099Q1")
    text = "Colonoscopy | token\nColonoscopy | sp emr | snare 18 mm | odd\n<script>alert(1)</script>"
    response = client.post("/add", data=form(text), follow_redirects=False)
    assert response.status_code == 303 and response.headers["location"].startswith(
        "/review"
    )
    for key in (1, 2, 3):
        client.post(f"/review/{key}/screening", data={"screening": "none"})
    review = client.get("/review")
    assert review.status_code == 200
    html = review.text
    assert re.findall(r'<section class="card (\w+)"', html) == [
        "needs",
        "check",
        "clear",
    ]
    assert "Local site" in html and "Jan 2099" in html and "2099-01-12" not in html
    assert "<script>alert" not in html and "&lt;" in html and "&gt;" in html
    assert 'class="line omitted"' in html and "Z0001" in html and "Included" in html
    assert 'class="sp history"' in html and "sp emr" in html
    assert 'class="sp size"' in html and "18 mm" in html
    assert 'class="sp unmapped"' in html and 'class="sp not_coded"' in html
    assert "Circle" in html and "Z0004" in html and "4.00" in html
    assert (
        review.context["draft"] == "7.00 wRVU"
        and "0.00 wRVU confirmed this month" in html
    )
    assert "check:unreviewed" not in html and "needs:unmapped" not in html
    assert "<details" in html and "<summary" in html
    assert "Confirm all 1" in html
    # The two script tags are distinct unmapped spans with separate decisions.
    assert re.search(r"<span[^>]*>Answer \d+ to confirm", html)
    assert re.search(r"<button[^>]*data-confirm[^>]*>Confirm</button>", html)
    assert (
        "Add a procedure" in html and "<summary>Set aside for later</summary>" in html
    )
    assert "It was done today, add it" in html
    assert "Pick a procedure" in html and "Not a procedure" in html
    spans = re.findall(r'<span class="sp coded"[^>]*data-lines="([^"]+)"', html)
    lines = re.findall(r'<div class="line[^"]*"[^>]*data-lines="(\d+)"', html)
    assert spans and lines and any(i in group.split() for group in spans for i in lines)
    assert client.post("/review").status_code == 405


def test_warning_escapes_input_and_requires_every_confirmation(client, project):
    data = form("token\nsnare 12345678 | 1/2/2099 </textarea><script>alert(1)</script>")
    page = client.post("/add", data=data)
    assert "<mark>12345678</mark>" in page.text and "<mark>1/2/2099</mark>" in page.text
    assert "<script>alert" not in page.text and "&lt;/textarea&gt;" in page.text
    tokens = re.findall(r'name="accepted" value="([^"]+)"', page.text)
    assert len(tokens) == 2
    partial = client.post("/add", data={**data, "accepted": tokens[0]})
    assert "<mark>" in partial.text
    with connect(project[1]) as db:
        assert db.execute("SELECT COUNT(*) FROM cases").fetchone()[0] == 0
    response = client.post(
        "/add", data={**data, "accepted": tokens}, headers={"HX-Request": "true"}
    )
    assert response.headers["HX-Redirect"].startswith("/review")
    with connect(project[1]) as db:
        assert db.execute("SELECT COUNT(*) FROM cases").fetchone()[0] == 2


def test_review_uses_snapshots_and_separate_date_site_totals(client, project):
    client.post("/add", data=form("token"))
    with connect(project[1]) as db:
        db.execute("UPDATE cases SET status='confirmed', reasons='[\"check:new_key\"]'")
        db.execute("INSERT INTO sites(name) VALUES ('Second')")
    client.post(
        "/add", data={**form("snare"), "site_id": "2", "service_date": "2099-02-01"}
    )
    latest = client.get("/review").text
    assert (
        "4.00" in latest
        and "0.00 wRVU confirmed this month" in latest
        and "Z0002" not in latest
    )
    first = client.get("/review?case_id=1").text
    assert "2.00 wRVU confirmed this month" in first and "check:new_key" not in first
    assert "Review this item." in first
    assert "Z0004" not in first


def test_cross_site_forms_and_invalid_inputs_do_not_write(client, project):
    assert (
        client.post(
            "/add", data=form("token"), headers={"Origin": "https://example.test"}
        ).status_code
        == 403
    )
    for invalid in (
        {"text": " "},
        {"context": "x"},
        {"site_id": "99"},
        {"service_date": "2099-02-31"},
    ):
        response = client.post("/add", data={**form("token"), **invalid})
        assert response.status_code == 400
    with connect(project[1]) as db:
        assert not db.execute("SELECT * FROM cases").fetchall()


def test_server_restricts_binding_and_cli_selects_database(project, monkeypatch):
    root, db = project
    calls = []

    def run(server):
        calls.append(server.config)
        with TestClient(server.config.app) as web:
            assert ">Quit</button>" in web.get("/add").text
            assert not server.should_exit
            assert "GI Log is closed." in web.post("/desktop/quit").text
            assert server.should_exit

    monkeypatch.setattr("uvicorn.Server.run", run)
    for host in ("0.0.0.0", "localhost", "::", "192.0.2.1"):
        with pytest.raises(ValueError):
            serve(db, root=root, host=host)
    assert not calls
    serve(db, root=root, host="0.0.0.0", testing=True)
    assert calls.pop().host == "0.0.0.0"
    assert main(["serve", "--db", str(db), "--port", "8065"], root=root) == 0
    assert calls[0].host == "127.0.0.1" and calls[0].port == 8065
    assert not (root / "private").exists()


def test_review_htmx_choices_and_conflicts(client, project):
    client.post("/add", data=form("hazy"))
    assert "Question 1 of 2" in client.get("/review").text
    assert client.post("/review/1/confirm").status_code == 409
    response = client.post(
        "/review/1/not_procedure",
        data={"start": "0", "revision": "0"},
        headers={"HX-Request": "true"},
    )
    assert response.status_code == 200 and 'id="queue"' in response.text
    assert 'class="sp not_coded"' in response.text and "<html" not in response.text
    assert client.post("/review/1/confirm", data={"revision": "0"}).status_code == 409
    assert client.post("/review/1/screening", data={"screening": "none"}).is_success
    assert "1.00 wRVU confirmed this month" in client.post("/review/1/confirm").text
    assert 'action="/review/1/edit"' in client.get("/review").text
    assert "0.00 wRVU confirmed this month" in client.post("/review/1/reopen").text
    later = client.post("/review/1/later", data={"reason": "<script>ask</script>"})
    assert "Set aside" in later.text and "&lt;script&gt;ask" in later.text
    assert ">Resume</button>" not in later.text
    with connect(project[1]) as db:
        assert db.execute("SELECT status FROM cases").fetchone()[0] == "review_later"


def test_note_warnings_and_acknowledgement(client, project):
    client.post("/add", data=form("token"))
    url = "/review/1/note"
    note = "12345678 <script>sample</script>"
    warning = client.post(url, data={"note": note})
    assert (
        "<mark>12345678</mark>" in warning.text and "<script>sample" not in warning.text
    )
    with connect(project[1]) as db:
        assert db.execute("SELECT note FROM cases").fetchone()[0] == ""
    token = re.search(r'name="accepted" value="([^"]+)"', warning.text)[1]
    assert "Saved" in client.post(url, data={"note": note, "accepted": token}).text
    assert "&lt;script&gt;sample" in client.get("/review").text


def test_review_has_targeted_controls_and_catalog_search(client):
    client.post("/add", data={**form("pin | failed cannulation"), "context": "ercp"})
    page = client.get("/review").text
    for item in (
        "How many?",
        "Which duct?",
        "Reduced",
        "Discontinued",
        "Looks right",
        "Add a procedure",
        "Another modifier",
    ):
        assert item in page
    assert 'data-context="ercp"' in page
    assert (
        "Extent reached"
        in client.post("/review/1/exam_choice", data={"decision": "reduced"}).text
    )
    assert 'name="count"' in page and 'name="duct"' in page
    assert "blue pin" in page
    assert (
        client.post(
            "/review/1/details",
            data={"source": "ercp_stent_place@0", "count": "0", "duct": "biliary"},
        ).status_code
        == 409
    )
    changed = client.post(
        "/review/1/details",
        data={"source": "ercp_stent_place@0", "count": "1", "duct": "biliary"},
    )
    assert 'name="count"' not in changed.text and 'name="duct"' not in changed.text


def test_bulk_confirmation_count_is_validated(client, project):
    load_ptp_edits([SAMPLE / "ptp_edits.csv"], project[1], "2099Q1")
    load_unit_limits(SAMPLE / "unit_limits.csv", project[1], "2099Q1")
    client.post("/add", data=form("Colonoscopy"))
    assert client.post("/review/1/screening", data={"screening": "none"}).is_success
    assert (
        client.post("/review/1/confirm_clear", data={"expected": "2"}).status_code
        == 409
    )
    result = client.post("/review/1/confirm_clear", data={"expected": "1"})
    assert (
        "1.00 wRVU confirmed this month" in result.text
        and "All caught up" in result.text
        and "Confirm all " not in result.text
    )


def test_missing_question_falls_back_to_catalog_labels(client):
    html = client.post("/add", data={**form("choice"), "context": "egd"}).text
    assert "Which one applies?" in html and ">Choose</button>" in html
    assert 'name="variant"' in html and 'value="new"' in html
    assert "Omit this action" in html


def test_prompt_uses_matching_rows_with_visible_reason_and_save(client, project):
    page = client.post("/add", data={**form("shape"), "context": "eus"}).text
    for label in (
        "How much of the shape?",
        "Entire shape",
        "One corner",
        "The shape can change.",
    ):
        assert label in page
    from test_review_edit import edit_case

    variant = re.search(r'<select name="(variant_\d+)"', page)[1]
    assert (
        'value="limited"' in page
        and '<p class="reason">The shape can change.</p>' in page
    )
    result = edit_case(client, hx=True, **{variant: "limited"})
    assert "Z0008" in result.text and "<html" not in result.text
    with connect(project[1]) as db:
        assert (
            db.execute(
                "SELECT code FROM case_lines WHERE action_id='shape'"
            ).fetchone()[0]
            == "Z0008"
        )
    body = client.post("/add", data={**form("token"), "context": "egd"}).text
    assert "Which route?" in body and "Route A" in body
    assert "Which path?" not in body


def test_picker_suggestions_and_plain_miss(client):
    client.post("/add", data=form("Colonoscopy snarrrre"))
    page = client.post("/review/1/screening", data={"screening": "none"}).text
    assert "Some words beside this procedure had no match" in page
    assert re.search(r'class="sp extra"[^>]*>snarrrre', page)
    assert "Pick a procedure" in page and "Not a procedure" in page
    assert "data-confirm disabled" not in page
    assert (
        "could not read" not in page and "Some words could not be matched" not in page
    )
    assert 'type="search"' in page and "Include all procedure types" in page
    assert "Suggestions" in page and "All procedures" in page
    suggestions = re.search('data-suggestions="([^"]+)"', page)[1].split()
    assert suggestions[0] == "colon_snare" and len(suggestions) <= 5
    assert 'data-group="colon"' in page and 'data-group="ercp"' in page


def test_review_remember_and_undo(client, project):
    data = {**form("shape complete"), "context": "eus"}
    original = (project[0] / "catalog/actions.csv").read_bytes()
    assert "Yes, every time" in client.post("/add", data=data).text
    with connect(project[1]) as db:
        key = db.execute(
            "SELECT line_id FROM case_lines WHERE action_id='shape'"
        ).fetchone()[0]
    saved = client.post("/review/1/always", data={"line_id": key})
    assert saved.status_code == 200 and ">Yes, every time</button>" not in saved.text
    assert ">Yes, every time</button>" not in client.post("/add", data=data).text
    settings = client.get("/settings?section=advanced").text
    assert "Shape" in settings and "Z0007" in settings
    assert ">Ask me again</button>" in settings and "Undo" not in settings
    assert "question back for future cases" in settings
    assert 'hx-post="/settings/reviews/1/undo"' in settings
    assert ">Ask me again</button>" not in client.post("/settings/reviews/1/undo").text
    assert "Yes, every time" in client.post("/add", data=data).text
    assert (project[0] / "catalog/actions.csv").read_bytes() == original


def test_review_has_one_help_with_or_without_an_old_dismissal(client, project):
    title = "How to review a day"
    page = client.get("/review").text
    assert title not in page and "Got it" not in page
    assert 'href="/guide"' in page and 'href="/settings"' in page
    assert page.count(">Help</") == 1 and 'href="/help"' in page
    assert client.get("/help", follow_redirects=False).status_code == 200
    with connect(project[1]) as db:
        db.execute("INSERT INTO app_settings VALUES ('guide_dismissed','yes')")
    with TestClient(create_app(project[1], root=project[0])) as restarted:
        assert restarted.get("/review").text == page
    client.post("/add", data=form("token mysteryword"))
    help_page = client.get("/help").text
    assert "Review a case" in help_page and "Got it" not in help_page
    assert "mysteryword" not in help_page and "Z000" in help_page
    assert "Keyboard shortcuts" in help_page and "What to do" in help_page
    for key in ("J", "K", "1", "9", "Enter", "E", "L", "Z"):
        assert f"<kbd>{key}</kbd>" in help_page
    assert (
        "Yellow highlights the question. Blue shows which words go with a code."
        in help_page
    )
    assert "Help at the bottom of Review" not in help_page
    assert "choose <strong>Reopen</strong>" not in help_page
    assert "did not match a procedure." in help_page
    entry = client.get("/add").text
    assert (
        "One case per line. Write what you did the way you would in your own notes; leave out names, record numbers and dates of birth."
        in entry
    )
    assert "\n" in re.search(r'<textarea[^>]*placeholder="([^"]+)"', entry)[1]


def test_context_plain_text_and_site_option_label(client):
    page = client.post(
        "/add", data=form("option | north pole\ntoken of the stomach and duodenum")
    ).text
    assert "Organ taken from your words · First side" in page
    assert "stomach and duodenum" in page
    assert 'class="sp extra"' not in page and 'class="sp not_coded"' not in page


def test_saved_default_note_and_separate_status_review(client):
    html = client.post("/add", data={**form("shape"), "context": "eus"}).text
    assert "Added by your default" in html and "Yes, every time" in html
    assert "Confirm the assumed default." not in html
    html = client.post(
        "/review/1/variant", data={"source": "shape@0", "variant": "limited"}
    ).text
    assert "Added by your default" not in html


@pytest.mark.parametrize("decision", ["save", "leave"])
def test_comparison_remember_and_undo_from_settings(client, project, decision):
    data = form("option | north pole")
    page = client.post("/add", data=data).text
    assert "Yes, every time" in page and 'name="remember"' in page
    assert 'name="decision" value="leave"' in page
    with connect(project[1]) as db:
        key = db.execute(
            "SELECT line_id FROM case_lines WHERE action_id='option'"
        ).fetchone()[0]
    response = client.post(
        "/review/1/comparison",
        data={"line_id": key, "code": "Z0002", "remember": "yes", "decision": decision},
    )
    assert response.status_code == 200
    settings = client.get("/settings?section=advanced").text
    assert "First side" in settings
    assert ("Z0002" if decision == "save" else "Leave without a value") in settings
    assert 'hx-post="/settings/comparisons/1/undo"' in settings
    assert ">Ask me again</button>" in settings and "Undo" not in settings
    assert "question back for future cases" in settings
    assert "Choose a comparison code" not in client.post("/add", data=data).text
    assert (
        "/settings/comparisons/1/undo"
        not in client.post("/settings/comparisons/1/undo").text
    )
    assert "Choose a comparison code" in client.post("/add", data=data).text
    with connect(project[1]) as db:
        flags = [
            r[0]
            for r in db.execute(
                "SELECT reasons FROM case_lines WHERE action_id='option' ORDER BY case_id"
            )
        ]
    assert ["needs:unlisted" in flag for flag in flags] == [False, False, True]


@pytest.mark.parametrize(
    ("text", "context", "question", "answer", "why"),
    [
        ("token", "", "Pick a group?", "G group", "Group reason."),
        ("sweep", "ercp", "Keep the item?", "Discard item", "Item reason."),
        (
            "option | north pole",
            "colon",
            "Which number?",
            "Comparison code",
            "Number reason.",
        ),
        ("triangle | token", "colon", "Match the two?", "Apart", "Pair reason."),
        ("pin | cannulation", "ercp", "One route?", "Separate routes", "Route reason."),
    ],
)
def test_supplied_review_questions(client, text, context, question, answer, why):
    page = client.post("/add", data={**form(text), "context": context}).text
    assert question in page and answer in page and why in page
    if "triangle" in text:
        assert page.index("Apart") < page.index('name="lesion_')
        assert 'value="different"' in page and 'name="target"' in page


def test_empty_prompt_value_preserves_dynamic_options_and_input_names(client):
    page = client.post("/add", data=form("Colonoscopy | halt | EGD")).text
    assert "Which row?" in page and "Row reason." in page
    assert 'name="exam" value="colon_diagnostic@0/0">Z0001' in page
    page = client.post(
        "/review/1/exam_choice", data={"exam": "colon_diagnostic@0/0"}
    ).text
    assert (
        "Which edge?" in page
        and "Far side" in page
        and 'data-prompt="incomplete"' not in page
    )
    page = client.post("/review/1/exam_choice", data={"decision": "past_flexure"}).text
    assert "Which plan?" not in page and "Save the point." in page
    assert (
        "Which point?" in page and "Point reason." in page and 'name="extent"' in page
    )
    client.post("/add", data=form("timer"))
    page = client.post(
        "/review/2/sedation", data={"source": "timer@0", "decision": "self"}
    ).text
    assert "How long?" in page and "Time reason." in page and 'name="minutes"' in page


def questions(html):
    return [
        unescape(part)
        for part in re.findall(r'<div class="question".*?</div>', html, re.DOTALL)
    ]


def checklist(html):
    return re.search(
        r'<details class="report-checklist"[^>]*>\s*<summary>Report reminders</summary>(.*?)</details>',
        html,
        re.DOTALL,
    )[1]


def test_pair_uses_original_phrases_and_labels_not_the_absorbed_spans(client):
    page = client.post("/add", data=form("Colonoscopy | Triangle | token")).text
    (pair,) = [q for q in questions(page) if "Match the two?" in q]
    assert 'About "token" · Piece' in pair and '"Triangle" · Combine' in pair
    assert "Match the two? token and Triangle" in pair
    assert 'tabindex="0"' in pair
    keys = set(re.search(r'data-words="([^"]+)"', pair)[1].split())
    assert keys == {"14-22", "25-30"}
    for phrase, key in [("Triangle", "14-22"), ("token", "25-30")]:
        assert re.search(rf'<span [^>]*data-words="{key}"[^>]*>{phrase}</span>', page)
    assert "In your report · Record both shapes." in pair
    assert checklist(page).count("Record both shapes.") == 1
    parent_id = re.search(
        r'action="/review/1/inclusion".*?name="line_id" value="(\d+)"', page, re.DOTALL
    )[1]
    updated = client.post(
        "/review/1/inclusion",
        data={"line_id": parent_id, "target": "piece@25", "decision": "same"},
        headers={"HX-Request": "true"},
    ).text
    assert "Match the two?" not in updated
    assert checklist(updated).count("Record both shapes.") == 1
    assert client.post("/review/1/screening", data={"screening": "none"}).is_success
    confirmed = client.post("/review/1/confirm")
    assert confirmed.status_code == 200 and 'action="/review/1/edit"' in confirmed.text
    assert checklist(confirmed.text).count("Record both shapes.") == 1


def test_subject_for_count_and_default_and_deduplicated_documents(client):
    page = client.post("/add", data={**form("Pin"), "context": "ercp"}).text
    (count,) = [q for q in questions(page) if "How many?" in q]
    assert 'About "Pin" · Pin' in count and "How many? Pin" in count
    assert "In your report · Record the number." in count
    assert any('About "Image"' in q for q in questions(page))
    assert page.count("In your report · Record the number.") == 2
    assert checklist(page).count("Record the number.") == 1
    for data in ({"count": "1"}, {"duct": "biliary"}):
        page = client.post(
            "/review/1/details", data={"source": "ercp_stent_place@0", **data}
        ).text
    assert "How many?" not in page and "Which duct?" not in page
    assert checklist(page).count("Record the number.") == 1


def test_question_for_action_without_a_line_quotes_the_original_words(client):
    page = client.post("/add", data={**form("EGD | TIMER"), "context": "egd"}).text
    assert any('About "TIMER" · Timer' in q for q in questions(page))


def test_question_without_document_has_no_report_sentence(client):
    page = client.post("/add", data={**form("shape"), "context": "eus"}).text
    assert questions(page)
    assert all("For your report:" not in q for q in questions(page))
    assert "Report reminders" not in page


def test_guide_keeps_help_first_and_all_entries_grouped_in_file_order(client):
    response = client.get("/guide")
    assert response.status_code == 200
    page = response.text
    assert 'href="/guide" class="on" aria-current="page">Guide' in page
    assert "A plain-language summary. Your coding team has the final say." in page
    assert page.index("Review a case") < page.index("White circle.")
    bodies = [
        "White circle.",
        "Blue rectangle.",
        "Yellow rectangle.",
        "Route comparison.",
        "Orange triangle.",
        "Green dot.",
        "Red dot.",
        "Purple dot.",
        "Black dot.",
    ]
    assert all(page.count(body) == 1 for body in bodies)
    assert [page.index(body) for body in bodies] == sorted(
        page.index(body) for body in bodies
    )
    assert (
        page.count("Example:") == 2
        and "First example." in page
        and "Try a square." in page
    )


@pytest.mark.parametrize(
    "modifier,title",
    [
        ("59", "59 or XS"),
        ("XS", "59 or XS"),
        ("52", "52 and 53"),
        ("53", "52 and 53"),
        ("PT", "PT and 33"),
        ("33", "PT and 33"),
        ("51", "51:"),
        ("26", "26:"),
    ],
)
def test_each_modifier_links_to_the_entry_that_names_it(
    client, project, modifier, title
):
    client.post("/add", data=form("token"))
    with connect(project[1]) as db:
        key = db.execute("SELECT line_id FROM case_lines WHERE dropped=0").fetchone()[0]
    page = client.post(
        "/review/1/modifier_add", data={"line_id": key, "modifier": modifier}
    ).text
    dest = re.search(rf'Z0002-<a href="/guide#([^"]+)"[^>]*>{modifier}</a>', page)[1]
    text = client.get("/guide").text.split(f'id="{dest}"')[1].split("</article>")[0]
    assert title in text


def test_guide_links_depend_on_drop_reason_and_credited_fee_family(client):
    page = client.post("/add", data=form("Colonoscopy | triangle | token")).text
    guide = client.get("/guide").text
    for title in (
        "The plain exam is included",
        "The most extensive service wins on one lesion",
    ):
        anchor = re.search(r'<article id="([^"]+)"[^>]*>\s*<h3>' + title, guide)[1]
        assert f'href="/guide#{anchor}"' in page
    total = re.search(r'<article id="([^"]+)"[^>]*>\s*<h3>Why two codes', guide)[1]
    assert f'href="/guide#{total}"' not in page
    same = client.post("/add", data=form("token | snare")).text
    assert re.search(rf'<a [^>]*href="/guide#{total}"[^>]*>[^<]+wRVU</a>', same)
    separate = client.post(
        "/add", data={**form("token | EUS | shape"), "service_date": "2099-02-15"}
    ).text
    assert f'href="/guide#{total}"' not in separate


def test_contract_form_persists_only_in_its_log_and_changes_credit(
    client, project, caplog
):
    root, database = project
    page = client.get("/settings?section=contract").text
    for label in (
        "Contract",
        "Weekly average from the hospital",
        "Weekly benchmark",
        "Credit mode",
        "Date of service",
        "Contract year starts",
        "Fee schedule release",
    ):
        assert label in page
    for label in ("Claim submitted", "Claim posted", "Payment posted"):
        assert re.search(r"<option[^>]*disabled[^>]*>" + label, page)
    page = client.get("/month?month=2099-01").text
    assert "Pay figures need" in page and "$" not in page
    client.post("/add", data=form("Colonoscopy | token | snare"))
    assert client.post("/review/1/screening", data={"screening": "none"}).is_success
    assert client.post("/review/1/confirm").is_success
    data = {
        "rate_per_wrvu": "62.75",
        "base_salary": "123456.00",
        "credit_mode": "modifier_adjusted",
        "incentive": "0.025",
        "start_month": "4",
        "benchmark_weekly": "17",
        "hospital_weekly": "51",
    }
    saved = client.post("/settings/contract", data=data)
    assert saved.is_success and 'value="62.75"' in saved.text
    assert (
        client.post("/settings/contract", data={"incentive": "0.07"}).status_code == 400
    )
    assert "62.75" not in caplog.text and "123456" not in caplog.text
    with TestClient(create_app(database, root=root)) as restarted:
        page = restarted.get("/month?month=2099-01")
        assert page.context["report"].month.total == 5
        assert page.context["report"].month.full == 6
        assert "Pay figures need" not in page.text and "Projected payout" in page.text
        assert "Modifier-adjusted" in page.text and "Full" in page.text
        assert "5.00 wRVU" in restarted.get("/review").text
        restarted.post("/add", data=form("token | snare"))
    with connect(database) as db:
        assert (
            db.execute("SELECT credit_mode FROM cases WHERE case_id=2").fetchone()[0]
            == "modifier_adjusted"
        )
    with TestClient(create_app(root / "another.db", root=root)) as other:
        assert "Pay figures need" in other.get("/month").text


def test_coding_defaults_apply_to_new_cases_and_reruns(client, project):
    assert "Coding defaults" in client.get("/settings?section=coding").text
    assert (
        'value="by_situation" selected' in client.get("/settings?section=coding").text
    )
    chosen = {
        "modifier_51": "on",
        "separate_service_modifier": "XS",
        "default_eus_extent": "limited",
        "ercp_image_interpretation_default": "off",
    }
    assert client.post("/settings/coding", data=chosen).is_success
    page = client.post("/add", data=form("Colonoscopy | token | snare")).text
    assert "Added by your default" in page and ">51</a>" in page
    assert "Check the secondary procedure modifier" not in page
    assert (
        client.post(
            "/settings/coding", data={**chosen, "modifier_51": "invalid"}
        ).status_code
        == 400
    )
    with TestClient(create_app(project[1], root=project[0])) as restarted:
        page = restarted.get("/settings?section=coding").text
        assert 'value="XS" selected' in page
        restarted.post("/add", data={**form("EUS | shape"), "context": "eus"})
        restarted.post("/add", data={**form("ERCP | sweep"), "context": "ercp"})
        restarted.post("/settings/coding", data={**chosen, "modifier_51": "off"})
        restarted.post("/review/1/screening", data={"screening": "none"})
    with connect(project[1]) as db:
        assert db.execute(
            "SELECT 1 FROM case_lines WHERE case_id=2 AND code='Z0008' AND NOT dropped"
        ).fetchone()
        assert not db.execute(
            "SELECT 1 FROM case_lines WHERE case_id=3 AND action_id='ercp_image_interpretation'"
        ).fetchone()
        assert not db.execute(
            """SELECT 1 FROM case_lines WHERE case_id=1 AND modifiers LIKE '%51%'"""
        ).fetchone()


def test_same_duct_links_to_ercp(client):
    page = client.post(
        "/add", data={**form("ERCP | pin | cannulation"), "context": "ercp"}
    )
    assert 'href="/guide#entry-ercp"' in page.text


def test_nonoverlapping_call_weeks_by_start_date_only(client, project, monkeypatch):
    from datetime import date

    monkeypatch.setattr("giwrvu.web.month.local_today", lambda: date(2099, 3, 1))
    client.post("/settings/contract", data={"hospital_weekly": "10.02"})

    def call(day, operation="add"):
        return client.post(
            "/month/weeks", data={"week_start": day, "operation": operation}
        )

    page = call("2099-01-31")
    assert page.is_success and "Hospital" in page.text
    assert "7.52" in page.text
    for invalid in ("2099-01-31", "2099-01-25", "2099-02-06", "bad", "2099-02-29"):
        assert call(invalid).status_code == 400
    assert call("2099-02-07").is_success
    page = client.get("/month?month=2099-02")
    assert str(page.context["report"].month.calls) == "7.52"
    assert str(page.context["report"].ytd.calls) == "15.04"
    assert call("2099-01-31", "remove").context["report"].month.calls == 0
    assert client.get("/month?month=2099-00").status_code == 400


def test_month_and_print_are_independent_of_private_fields(client, project):
    client.post(
        "/add", data=form("Colonoscopy | snare secretoriginal\ntoken\ntriangle")
    )
    with connect(project[1]) as db:
        db.execute("""UPDATE cases SET note='secretnote',status='confirmed', duration_minutes=45,
            complex=1,complex_reason='More shapes' WHERE case_id=1""")
        db.execute(
            "UPDATE cases SET status='review_later',later_reason='secretlater' WHERE case_id=3"
        )
    screen = client.get("/month?month=2099-01")
    assert screen.is_success
    for label in (
        "Monthly review",
        "Pending work",
        "Review later",
        "Draft",
        "wRVUs per hour",
        "Complex cases",
        "Earned nothing",
        "Most frequent codes",
        "Print summary",
    ):
        assert label in screen.text
    assert screen.context["report"].month.total == 4
    printed = client.get("/month/print?month=2099-01")
    assert printed.is_success
    for hidden in (
        "secretoriginal",
        "secretnote",
        "secretlater",
        "<form",
        "/review/",
        "Pending work",
    ):
        assert hidden not in printed.text
    for label in (
        "More shapes",
        "45",
        "Colonoscopy",
        "By procedure type",
        "Unlisted",
        "4.00",
        "Prepared from my own procedure log. Codes are my working record, not a billing statement.",
    ):
        assert label in printed.text


def test_call_week_when_benchmark_is_unknown_and_estimate_label(client, monkeypatch):
    from datetime import date

    monkeypatch.setattr("giwrvu.web.month.local_today", lambda: date(2099, 3, 31))
    response = client.post(
        "/month/weeks", data={"week_start": "2099-03-02", "operation": "add"}
    )
    assert (
        "1 call week is not counted yet" in response.text
        and "Pay figures need" in response.text
    )
    client.post("/settings/contract", data={"benchmark_weekly": "125"})
    estimate = client.get("/month?month=2099-03").text
    assert "Benchmark · estimate" in estimate and "93.75" in estimate
    assert "Pay figures need" in estimate


def test_duration_and_complex_reason_are_independent_of_confirmation_and_coding(
    client, project
):
    page = client.post("/add", data=form("token"))
    assert (
        "More complex than usual" in page.text
        and 'name="duration_minutes"' in page.text
    )
    assert client.post("/review/1/screening", data={"screening": "none"}).is_success
    assert client.post("/review/1/confirm").is_success

    def snapshot():
        with connect(project[1]) as db:
            row = db.execute("SELECT * FROM cases").fetchone()
            fields = (row["duration_minutes"], row["complex"], row["complex_reason"])
            lines = [tuple(r) for r in db.execute("SELECT * FROM case_lines")]
            return fields, (
                row["revision"],
                row["status"],
                row["reasons"],
                row["flag_level"],
                row["credited_unrounded"],
                lines,
            )

    _, before = snapshot()
    url = "/review/1/complexity"
    data = {
        "duration_minutes": "48",
        "complex": "on",
        "complex_reason": "extra 12345678",
    }
    warning = client.post(url, data=data)
    assert "<mark>12345678</mark>" in warning.text
    assert snapshot()[0] == (None, 0, "")
    token = re.search('name="accepted" value="([^"]+)"', warning.text)[1]
    client.post(
        url, data={**data, "accepted": token, "complex_reason": "other 12345678"}
    )
    assert snapshot()[0] == (None, 0, "")
    client.post(url, data={**data, "accepted": token})
    assert snapshot()[0] == (48, 1, "extra 12345678")
    assert client.post(url, data={"duration_minutes": "-2"}).status_code == 400
    assert client.post(url, data={"duration_minutes": "2.5"}).status_code == 400
    client.post(url, data={**data, "complex_reason": "More shapes"})
    assert snapshot() == ((48, 1, "More shapes"), before)
    assert "More shapes" in client.get("/month/print?month=2099-01").text
    client.post(url, data={"duration_minutes": "25"})
    assert snapshot() == ((25, 0, ""), before)
    client.post(url, data={"duration_minutes": ""})
    assert snapshot() == ((None, 0, ""), before)


def test_copy_codes_is_plain_text_for_active_lines_only(client, project):
    client.post("/add", data=form("Colonoscopy | snare | token"))
    with connect(project[1]) as db:
        db.execute(
            """UPDATE case_lines SET units=3,modifiers='["XS","26"]' WHERE code='Z0002'"""
        )
    html = client.get("/review").text
    assert "Copy codes" in html
    payload = unescape(re.search(r'data-copy-codes="([^"]+)"', html)[1])
    assert payload.splitlines() == ["Z0004 x1", "Z0002-XS-26 x3"]
    assert "Z0001" not in payload


def test_quick_lookup_writes_nothing_even_after_identifier_warning(client, project):
    database = project[1]
    client.post("/add", data=form("token"))
    original = database.read_bytes()
    fields = {
        **form("Colonoscopy | snare | token\nColonoscopy | 12345678"),
        "action": "preview",
    }
    headers = {"HX-Request": "true"}
    warning = client.post("/add", data=fields, headers=headers)
    assert (
        "<mark>12345678</mark>" in warning.text and 'class="card ' not in warning.text
    )
    token = re.search('name="accepted" value="([^"]+)"', warning.text)[1]
    page = client.post("/add", data={**fields, "accepted": token}, headers=headers)
    assert page.is_success and "HX-Redirect" not in page.headers
    assert "Look up without saving" in page.text
    preview = page.text.split('id="lookup-results"')[1]
    assert "Nothing was saved" in preview and preview.count('class="card ') == 2
    assert "Z0004" in preview and "Z0002" in preview and "6.00 wRVU" in preview
    assert "Z0001" in preview and "dropped" in preview
    assert all(
        x not in preview
        for x in (
            "<form",
            "Confirm",
            "Review later",
            "Reopen",
            "Edit codes",
            "Your note",
        )
    )
    assert database.read_bytes() == original
    fresh = client.post("/add", data={**form("snare"), "action": "preview"})
    assert "4.00 wRVU" in fresh.text and database.read_bytes() == original
    assert "lookup-results" not in client.get("/add").text


def test_printed_unlisted_comparison_is_separate_from_active_work(client, project):
    client.post("/add", data=form("option | north pole"))
    with connect(project[1]) as db:
        key = db.execute(
            "SELECT line_id FROM case_lines WHERE action_id='option'"
        ).fetchone()[0]
    assert client.post(
        "/review/1/comparison", data={"line_id": key, "code": "Z0003"}
    ).is_success
    assert client.post("/review/1/screening", data={"screening": "none"}).is_success
    assert client.post("/review/1/confirm").is_success
    for route in ("/month", "/month/print"):
        response = client.get(route + "?month=2099-01")
        result = response.context["report"]
        assert result.unlisted_estimate == 3
        # The only credited line is the implied synthetic base exam.
        assert [(line.code, line.credit) for line in result.top] == [
            ("Z0001", 1),
            ("Z0010", None),
        ]
        assert result.month.total == 1
        assert all(
            s in response.text
            for s in ("Z0010", "Z0003", "3.00 wRVUs", "Estimate of unvalued work")
        )
        assert "north pole" not in response.text


def test_hospital_figures_in_month_and_print(client, project):
    page = client.get("/month?month=2099-01")
    assert "What the hospital reported" in page.text
    assert "Possible explanations" not in page.text
    client.post("/add", data=form("Colonoscopy | snare"))
    with connect(project[1]) as db:
        db.execute("UPDATE cases SET status='confirmed'")
    data = {
        "month": "2099-01",
        "case_count": "0",
        "wrvu": "2.25",
        "visit_count": "",
        "source": "synthetic report",
    }
    first = client.post("/month/hospital", data=data)
    assert first.is_success and "$" not in first.text
    assert "Possible explanations" in first.text
    assert first.context["report"].hospital.month.full.gap == 1.75
    client.post(
        "/settings/contract", data={"rate_per_wrvu": "20", "base_salary": "1000"}
    )
    updated = client.post(
        "/month/hospital", data={**data, "wrvu": "2.50", "visit_count": "0"}
    )
    assert "synthetic report" in updated.text and "$30.00" in updated.text
    for label in (
        "Cases still unconfirmed",
        "Visit uplift",
        "Difference between credit modes",
        "Other lines with no value",
        "Estimate of unvalued work",
    ):
        assert label in updated.text
    printed = client.get("/month/print?month=2099-01")
    for label in ("What the hospital reported", "Possible explanations", "+1.50"):
        assert label in printed.text
    for private in ("synthetic report", "<form", "Performance pay"):
        assert private not in printed.text


def test_hospital_source_is_checked_and_invalid_totals_do_not_replace_an_entry(
    client, project
):
    data = {"month": "2099-02", "case_count": "3", "wrvu": "9.10"}
    assert client.post("/month/hospital", data=data).is_success
    for change in (
        {"source": "paper 12345678"},
        {"source": "sheet 2/4/2099"},
        {"case_count": "-1"},
        {"month": "2099-13"},
        {"wrvu": "Inf"},
    ):
        response = client.post("/month/hospital", data={**data, **change})
        assert response.status_code == 400
    with connect(project[1]) as db:
        (row,) = db.execute("SELECT * FROM hospital_months")
        assert (
            row["source"] == ""
            and row["case_count"] == 3
            and row["visit_count"] is None
        )
    assert "2099-02" == client.get("/month").context["month"]


def test_print_hospital_pay_gap_is_an_estimate_only_when_selected(client):
    client.post(
        "/settings/contract", data={"rate_per_wrvu": "22", "base_salary": "10000"}
    )
    client.post(
        "/month/hospital", data={"month": "2099-01", "case_count": "1", "wrvu": "1.5"}
    )
    url = "/month/print?month=2099-01"
    default = client.get(url).text
    assert "Include pay figures" in default and 'name="include_pay"' in default
    assert "$" not in default and "checked" not in default
    assert (
        "What the hospital reported" in default and "Possible explanations" in default
    )
    selected = client.get(url + "&include_pay=1").text
    assert "Include pay figures" in selected and "checked" in selected
    assert (
        "$33.00" in selected and "Gap at my rate" in selected and "estimate" in selected
    )
    assert "Performance pay" not in selected and "10,000" not in selected
    assert "$" not in client.get(url).text


def test_included_checks_and_notes_stay_on_their_own_phrases(client, project):
    import json

    page = client.post("/add", data=form("token | dotted | red | striped")).text
    assert "Dotted shape hint." in page and "Striped shape hint." in page
    assert 'data-words="8-14"' in page and 'data-words="23-30"' in page
    with connect(project[1]) as db:
        saved = db.execute("SELECT spans,reasons FROM cases").fetchone()
        included = [
            part
            for part in json.loads(saved["spans"])
            if part["action_ids"] == ["_included"]
        ]
        assert [s["reasons"] for s in included] == [
            ["check:variant"],
            [],
            ["check:variant"],
        ]
        assert "check:variant" in saved["reasons"]
        assert (
            db.execute("SELECT count(*) FROM case_lines WHERE NOT dropped").fetchone()[
                0
            ]
            == 1
        )
    accepted = client.post("/review/1/looks_right").text
    assert (
        "Dotted shape hint." not in accepted and "Striped shape hint." not in accepted
    )


def test_typical_length_survives_duration_save_and_month_links_to_review(client):
    page = client.post("/add", data=form("token | snare"))
    assert "Typical: 40 min" in page.text
    saved = client.post(
        "/review/1/complexity",
        data={"duration_minutes": "60"},
        headers={"HX-Request": "true"},
    )
    assert "Typical: 40 min" in saved.text
    assert client.post("/review/1/screening", data={"screening": "none"}).is_success
    assert client.post("/review/1/confirm").is_success
    month = client.get("/month?month=2099-01").text
    section = month.split("Ran long", 1)[1].split("</section>", 1)[0]
    assert (
        "60 min" in section and "40 min" in section and "/review?case_id=1" in section
    )


def agreement(**fields):
    return {
        "operation": "save",
        "action_id": "tile",
        "variant_attr": "fistula",
        "variant_value": "round",
        "code": "Z0010",
        "work_rvu": "6.25",
        "source": "Synthetic agreement",
        "agreed_on": "2098-12-17",
        **fields,
    }


def set_agreed_credit(client, enabled):
    data = {"operation": "toggle"}
    if enabled:
        data["enabled"] = "on"
    assert client.post("/settings/agreed", data=data).is_success


def tile(project, case_id=1):
    with connect(project[1]) as db:
        return db.execute(
            "SELECT * FROM case_lines WHERE action_id='tile' AND case_id=?", (case_id,)
        ).fetchone()


def test_agreed_setting_off_keeps_choices_and_separates_estimates(client, project):
    page = client.get("/settings?section=contract").text
    assert "Count agreed values toward credit" in page
    assert "Round tile" in page and "Square tile" in page
    saved = client.post("/settings/agreed", data=agreement())
    assert saved.is_success and "Synthetic agreement" in saved.text
    client.post("/add", data=form("round tile"))
    line = tile(project)
    assert line["wrvu_credited"] is None
    assert all(k in line["reasons"] for k in ("needs:unlisted", "needs:manual_value"))
    assert client.post(
        "/review/1/comparison", data={"line_id": line["line_id"], "code": "Z0003"}
    ).is_success
    assert client.post("/review/1/screening", data={"screening": "none"}).is_success
    assert client.post("/review/1/confirm").is_success
    for url in ("/month", "/month/print"):
        page = client.get(url + "?month=2099-01")
        result = page.context["report"]
        assert result.month.total == 1
        assert result.unlisted_estimate == 3
        assert result.agreed_estimate == Decimal("6.25")
        assert result.agreed_credited == 0
        assert "6.25 wRVUs" in page.text and "3.00 wRVUs" in page.text
        assert "Synthetic agreement" not in page.text
    set_agreed_credit(client, True)
    assert client.get("/month?month=2099-01").context["report"].month.total == 1


def test_agreed_credit_units_flags_subtotal_and_confirmation_snapshot(client, project):
    assert client.post("/settings/agreed", data=agreement()).is_success
    set_agreed_credit(client, True)
    preview = client.post("/add", data={**form("round tile"), "action": "preview"})
    assert "Agreed value, entered 2098-12-17" in preview.text
    page = client.post("/add", data=form("round tile"))
    assert "Agreed value, entered 2098-12-17" in page.text
    assert "Unlisted codes take no modifiers" in page.text
    assert "Comparator Z0003" in page.text and "Which number?" not in page.text
    line = tile(project)
    assert "check:unreviewed" in line["reasons"]
    assert "needs:unlisted" not in line["reasons"]
    assert "needs:manual_value" not in line["reasons"]
    assert Decimal(line["wrvu_credited"]) == Decimal("6.25")
    updated = client.post(
        "/review/1/units", data={"line_id": line["line_id"], "units": "2"}
    )
    assert "12.50" in updated.text
    assert client.post("/review/1/screening", data={"screening": "none"}).is_success
    assert client.post("/review/1/confirm").is_success
    assert client.post("/settings/agreed", data=agreement(work_rvu="9.75")).is_success
    for url in ("/month", "/month/print"):
        page = client.get(url + "?month=2099-01")
        result = page.context["report"]
        assert result.agreed_credited == Decimal("12.50")
        assert result.unlisted_estimate == result.agreed_estimate == 0
        assert result.month.full == result.month.modifier_adjusted == Decimal("13.50")
        assert result.ytd.total == Decimal("13.50")
        assert "agreed value" in page.text and "12.50 wRVUs" in page.text
        assert "Synthetic agreement" not in page.text
    assert "12.50" in client.get("/review").text
    assert client.post("/review/1/reopen").is_success
    assert Decimal(tile(project)["wrvu_credited"]) == Decimal("19.50")
    assert client.post("/review/1/confirm").is_success
    assert client.post(
        "/settings/agreed", data=agreement(operation="delete")
    ).is_success
    assert "19.50" in client.get("/review").text
    assert client.post("/review/1/reopen").is_success
    assert "needs:unlisted" in tile(project)["reasons"]
    assert tile(project)["wrvu_credited"] is None


def test_agreed_value_is_specific_to_option_and_edits_ask_again(client, project):
    client.post("/settings/agreed", data=agreement())
    set_agreed_credit(client, True)
    client.post("/add", data=form("round tile\nsquare tile"))
    assert tile(project, 2)["wrvu_credited"] is None
    assert "needs:unlisted" in tile(project, 2)["reasons"]
    assert client.post(
        "/settings/agreed", data=agreement(variant_value="square", work_rvu="8")
    ).is_success
    assert Decimal(tile(project, 2)["wrvu_credited"]) == 8
    page = client.post(
        "/review/1/variant", data={"source": "tile@0", "variant": "square"}
    )
    assert page.is_success and "Which number?" in page.text
    assert "needs:unlisted" in tile(project)["reasons"]
    assert tile(project)["wrvu_credited"] is None
    assert not client.post("/review/1/confirm").is_success


@pytest.mark.parametrize(
    "change",
    [
        {"source": ""},
        {"source": "12345678"},
        {"work_rvu": "NaN"},
        {"work_rvu": "-2"},
        {"agreed_on": "2098-02-31"},
        {"variant_value": "unknown"},
        {"code": "Z0003"},
    ],
)
def test_agreed_value_checks_inputs(client, project, change):
    assert client.post("/settings/agreed", data=agreement(**change)).status_code == 400
    with connect(project[1]) as db:
        assert db.execute("SELECT count(*) FROM agreed_values").fetchone()[0] == 0


def test_agreed_credit_keeps_remembered_comparison_and_fresh_choice_for_a_code_edit(
    client,
    project,
):
    data = form("option | north pole")
    client.post("/add", data=data)
    with connect(project[1]) as db:
        key = db.execute(
            "SELECT line_id FROM case_lines WHERE action_id='option'"
        ).fetchone()[0]
    assert client.post(
        "/review/1/comparison",
        data={"line_id": key, "code": "Z0004", "remember": "yes"},
    ).is_success
    assert client.post("/review/1/screening", data={"screening": "none"}).is_success
    assert client.post("/review/1/confirm").is_success
    for side, code in (("left", "Z0010"), ("right", "Z0019")):
        assert client.post(
            "/settings/agreed",
            data=agreement(
                action_id="option", variant_attr="site", variant_value=side, code=code
            ),
        ).is_success
    set_agreed_credit(client, True)
    client.post("/add", data=data)
    with connect(project[1]) as db:
        line = db.execute(
            "SELECT * FROM case_lines WHERE case_id=2 AND action_id='option'"
        ).fetchone()
        assert line["comparator_code"] == "Z0004" and line["wrvu_credited"] == "6.25"
        assert "check:assumed_site" in line["reasons"]
    for side in ("right", "left"):
        page = client.post(
            "/review/2/variant", data={"source": "option@0", "variant": side}
        )
        assert page.is_success and "Which number?" in page.text
        assert not client.post("/review/2/confirm").is_success


def test_agreed_review_and_remember_use_the_selected_option_for_a_shared_code(
    client, project
):
    client.post("/settings/agreed", data=agreement(variant_value="square"))
    set_agreed_credit(client, True)
    client.post("/add", data=form("square tile"))
    assert client.post(
        "/review/1/always", data={"line_id": tile(project)["line_id"]}
    ).is_success
    assert "check:unreviewed" not in tile(project)["reasons"]
    client.post("/add", data=form("round tile"))
    assert "check:unreviewed" in tile(project, 2)["reasons"]
    assert tile(project, 2)["agreed_wrvu"] is None


def test_agreed_snapshot_survives_a_new_release_and_a_disabled_setting(client, project):
    client.post("/settings/agreed", data=agreement())
    set_agreed_credit(client, True)
    client.post("/add", data=form("round tile"))
    assert client.post("/review/1/screening", data={"screening": "none"}).is_success
    assert client.post("/review/1/confirm").is_success
    before = client.get("/month?month=2099-01").context["report"].month
    set_agreed_credit(client, False)
    with connect(project[1]) as db:
        db.execute(
            """INSERT INTO fee_schedule
               SELECT 'SECOND',code,modifier,status,'7',pe_fac,pe_nonfac,mp,global,mult_proc,endo_base
               FROM fee_schedule WHERE release='SAMPLE'"""
        )
    assert client.post(
        "/settings/contract", data={"fee_schedule_release": "SECOND"}
    ).is_success
    report = client.get("/month?month=2099-01").context["report"]
    assert report.agreed_credited == Decimal("6.25")
    assert report.month == before
    assert client.post("/review/1/reopen").is_success
    assert "needs:unlisted" in tile(project)["reasons"]


def test_agreed_draft_revaluation_leaves_unrelated_needs_in_place(client, project):
    client.post("/add", data=form("round tile"))
    assert client.post("/review/1/manual", data={"code": "Z0099"}).is_success
    client.post("/settings/agreed", data=agreement())
    set_agreed_credit(client, True)
    assert tile(project)["wrvu_credited"] == "6.25"
    with connect(project[1]) as db:
        manual = db.execute(
            "SELECT reasons FROM case_lines WHERE code='Z0099'"
        ).fetchone()
        assert "needs:manual_value" in manual["reasons"]
    assert not client.post("/review/1/confirm").is_success
    set_agreed_credit(client, False)
    assert "needs:unlisted" in tile(project)["reasons"]
    assert tile(project)["wrvu_credited"] is None


def test_four_reading_groups_and_timing_controls(client):
    client.post("/add", data=form("Colonoscopy | sp EMR"))
    html = client.get("/review").text
    assert "<dt>Done</dt>" in html
    assert "<dt>Not done</dt>" not in html and "<dt>Planned</dt>" not in html
    assert "sp EMR" in html and "sp_always" in html and "Yes, every time" in html
    client.post("/add", data=form("Colonoscopy | attempted EMR"))
    html = client.get("/review").text
    assert "<dt>Not done</dt>" in html
    assert "Count it as a discontinued procedure?" in html
    assert "Whether an attempted step can be reported is with the coding team." in html
    assert "No (default)" in html


def test_daily_navigation_compact_review_and_last_used_choices(client, project):
    page = client.get("/add").text
    assert "GI wRVU tracker" not in page and "GI Log" in page
    daily, extra = page.split("<summary>More</summary>")
    assert all(f'href="/{item}"' in daily for item in ("add", "review", "summary"))
    more = ["visits", "credentials", "guide", "settings", "accuracy"]
    positions = [extra.index(f'href="/{item}"') for item in more]
    assert positions == sorted(positions)
    assert all(f'href="/{item}"' not in daily for item in more)
    assert 'class="text-link"' in page
    with connect(project[1]) as db:
        db.execute("INSERT INTO sites(name) VALUES ('Second')")
    body = client.post("/add", data={**form("Colonoscopy | token"), "site_id": 2}).text
    assert "1 code already included" in body and body.count(">Help</") == 1
    assert "How to review a day" not in body and "Got it" not in body
    add = client.get("/add").context
    assert add["site_id"] == "2" and add["context"] == "colon"
    client.post("/add", data={**form("token"), "context": "egd", "action": "preview"})
    assert client.get("/add").context["context"] == "colon"


def test_review_warns_once_for_the_missing_quarter_and_excludes_bulk(client):
    page = client.post(
        "/add",
        data={**form("EGD\nEGD"), "context": "egd", "service_date": "2026-12-15"},
    ).text
    assert (
        page.count(
            "Code-pair checks are off for December 2026, so totals may be too high."
        )
        == 1
    )
    assert 'href="/settings?section=medicare#medicare-files"' in page
    assert "Practitioner checks were unavailable" not in page
    assert (
        client.post("/review/1/confirm_clear", data={"expected": "2"}).status_code
        == 409
    )


def test_change_release_freezes_confirmations_and_visits_until_explicit_preview(
    client, project
):
    from giwrvu.contract import read_contract
    from giwrvu.engine.visits import VisitInput, evaluate, load_visits
    from giwrvu.settings import load_settings
    from giwrvu.visits import save_visit

    root, database = project
    client.post("/settings/contract", data={"fee_schedule_release": "SAMPLE"})
    for day in ("2099-01-12", "2099-02-01", "2099-02-02"):
        client.post("/add", data=dict(form("Colonoscopy"), service_date=day))
    for key in (1, 2, 3):
        client.post(f"/review/{key}/screening", data={"screening": "none"})
        if key != 3:
            assert client.post(f"/review/{key}/confirm").is_success
    with connect(database) as db:
        entry = VisitInput("2099-01-12", "office", "new", "time", "other", minutes=5)
        book = load_visits(SAMPLE / "catalog/visits.csv")
        contract = read_contract(db, load_settings(root))
        save_visit(db, entry, evaluate(db, book, contract, entry), 1, "day")
        db.execute("""INSERT INTO fee_schedule
            SELECT 'RVU99B',code,modifier,status,'7',pe_fac,pe_nonfac,mp,global,mult_proc,endo_base
            FROM fee_schedule WHERE release='SAMPLE'""")

    def report(month):
        return client.get("/month/print?month=2099-" + month).context["report"]

    before = [report(m).month for m in ("01", "02")]
    assert client.post(
        "/settings/contract", data={"fee_schedule_release": "RVU99B"}
    ).is_success
    assert [report(m).month for m in ("01", "02")] == before
    assert report("02").ytd.total == 3
    assert report("02").drafts[0].credit == 7
    assert "1.00 wRVUs" in client.get("/visits?date=2099-01-12").text
    assert client.get("/visits?edit=1").context["result"].price.release == "SAMPLE"
    assert client.post("/review/3/confirm").is_success
    assert report("02").release == "RVU99B, SAMPLE"
    assert report("02").month.total == 8
    assert client.post("/review/2/reopen").is_success
    assert client.post("/review/2/confirm").is_success
    assert report("02").month.total == 14
    assert "Recalculate past months" in client.get("/settings?section=contract").text
    action = "/settings/recalculate"
    fields = {"months": "2099-01", "target": "RVU99B"}
    assert client.post(action, data=dict(fields, confirm="bad")).status_code == 400
    preview = client.post(action, data=fields)
    assert preview.is_success
    assert all(x in preview.text for x in ("2.00", "14.00", "+12.00"))
    assert report("01").month.total == 2
    token = re.search('name="confirm" value="([^"]+)"', preview.text)[1]
    assert client.post(action, data=dict(fields, confirm=token)).is_success
    assert report("01").month.total == 14 and report("02").ytd.total == 28
    assert list(root.glob("before-*.sqlite3"))
    assert client.post(action, data=dict(fields, confirm=token)).status_code == 400
