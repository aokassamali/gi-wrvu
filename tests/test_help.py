"""The installed Help pages and lookup use only local, public vocabulary."""

import csv
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from test_desktop_web import appdir, client  # noqa: F401

from giwrvu.desktop.preview import preview
from giwrvu.intake import connect
from giwrvu.web.app import WEB
from giwrvu.web.help import search
from giwrvu.web.wording import FLAGS

TASKS = """
add-day add-file try-without-saving leave-out card-kinds see-words change-answer
fix-code add-procedure change-count modifiers hospital-value unfinished-exam more-complex
set-aside confirm-undo reopen delete-case teach-phrase private-note copy-codes read-month
credit-modes compare-hospital call-weeks print-month past-months log-visit add-credential
record-payment log-education contract coding-defaults backup-restore new-mac update-app
medicare-files ai-check sharing give-feedback report-problem
"""


def control_labels(markup):
    return [
        text
        for _, text in re.findall(
            r"<(button|a|summary|label)\b[^>]*>(.*?)</\1>", markup, re.DOTALL
        )
    ]


def test_help_links_and_visible_controls(appdir):  # noqa: F811
    with (WEB / "howto.csv").open(encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f, strict=True))
    assert [row["id"] for row in rows] == TASKS.split()
    assert list(rows[0]) == [
        "id",
        "group",
        "title",
        "steps",
        "link",
        "link_label",
        "search_words",
    ]
    templates = " ".join(
        path.read_text()
        for path in (WEB / "templates").glob("*.html")
        if path.name not in {"tour.html", "help.html", "guide_page.html"}
    )
    labels = control_labels(templates)
    with client(appdir) as web:
        assert 'href="/help"' in web.get("/").text
        page = web.get("/help").text
        assert (
            page.index("What do you want to do?")
            < page.index("Start tour")
            < page.index('id="add-day"')
            < page.index("Your coding team has the final say.")
        )
        assert 'href="/help"' in web.get("/month/print").text
        for row in rows:
            assert 2 <= len(row["steps"].split("|")) <= 6
            assert "!" not in row["steps"] and row["title"] in page
            assert f'id="{row["id"]}"' in page
            assert row["search_words"] and row["link_label"]
            task = page.split(f'id="{row["id"]}"')[1].split("</details>")[0]
            assert f'href="{row["link"]}"' in task
            link, _, section = row["link"].partition("#")
            assert link.startswith("/") and not link.startswith("//")
            screen = web.get(link, follow_redirects=False)
            assert screen.status_code == 200, row
            if section:
                assert f'id="{section}"' in screen.text, row
            # Some labels, including the sharing consent, are supplied at render time.
            controls = labels + control_labels(screen.text)
            for button in re.findall(r"\[([^\]]+)\]", row["steps"]):
                assert any(button in text for text in controls), (row["id"], button)
        guide = web.get("/guide").text
        for anchor in set(re.findall(r'href="/guide#([^"]+)"', page)):
            assert f'id="{anchor}"' in guide


def test_preview_help_does_not_offer_unavailable_actions(tmp_path):
    with TestClient(preview(tmp_path)) as web:
        assert 'href="/help"' in web.get("/").text
        assert web.get("/help").is_success
        web.post("/desktop/later")
        page = web.get("/help").text
        for key in ("medicare-files", "past-months"):
            task = page.split(f'id="{key}"')[1].split("</details>")[0]
            assert "installed Mac" in task and 'help-action" href=' not in task


def test_all_supplied_questions():
    with Path(__file__).with_name("help_questions.csv").open(newline="") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == 40
    missing = []
    for row in rows:
        results = search(row["question"])
        assert len(set(results)) == len(results) <= 3
        if not set(results).intersection(row["pages"].split("|")):
            missing.append((row["question"], results))
    assert missing == []


@pytest.mark.parametrize("split", ["practice", "holdout"])
def test_situations(split):
    """One of each three situations per task or outside topic was set aside."""
    with (
        Path(__file__)
        .with_name("help_situations.csv")
        .open(encoding="utf-8", newline="") as f
    ):
        cases = [row for row in csv.DictReader(f) if row["split"] == split]
    assert {r["page"] for r in cases if r["page"]} == set(TASKS.split())
    assert len({r["question"] for r in cases}) == len(cases)
    factor = 1 if split == "holdout" else 2
    for label, total in [("tasks", 51 * factor), ("unanswerable", 18 * factor)]:
        questions = [r for r in cases if bool(r["page"]) == (label == "tasks")]
        assert len(questions) == total
        misses = []
        for row in questions:
            results = search(row["question"])
            assert len(set(results)) == len(results) <= 3
            found = row["page"] in results if row["page"] else not results
            if not found:
                misses.append((row["question"], row["page"], results))
        print(f"{split} {label} {total - len(misses)}/{total}")
        assert len(misses) * 10 <= total, misses


@pytest.mark.parametrize("code", ["22", "26", "33", "51", "52", "53", "59"])
def test_modifier_number_opens_task_and_guide(code):
    ids = search(code)
    assert "modifiers" in ids
    assert any(key.startswith("entry-") and code in key.split("-") for key in ids)


@pytest.mark.parametrize("code", ["62", "80", "82"])
def test_modifier_number_without_a_guide(code):
    assert "modifiers" in search(code)


@pytest.mark.parametrize("code", ["12345", "Z0001", "9999T", "CPT 12345"])
def test_code_shaped_input(code):
    assert "fix-code" in search(code)


@pytest.mark.parametrize("thing", ["clips", "stents", "widgets", "baskets"])
def test_count_does_not_depend_on_the_noun(thing):
    assert search(f"i put in 2 {thing} not 1")[0] == "change-count"
    assert "change-count" in search(f"used four {thing} and it shows only one")


@pytest.mark.parametrize(
    "amount", ["two of them", "change 2 to 3", "x4", "three instead of one"]
)
def test_quantity_can_be_a_correction_without_a_noun(amount):
    assert "change-count" in search(amount)


@pytest.mark.parametrize(
    ("story", "wanted"),
    [
        ("the last thing is missing", "add-procedure"),
        ("the card was already closed", "reopen"),
        ("we couldn't finish", "unfinished-exam"),
    ],
)
def test_context_does_not_turn_a_clock_into_a_modifier_or_count(story, wanted):
    question = (
        f"on wednesday around 10:52 we were doing an ercp with a stent and {story}"
    )
    hits = search(question)
    assert wanted in hits
    assert "change-count" not in hits
    assert not any("entry-52" in key for key in hits) or wanted == "unfinished-exam"


def test_visit_is_for_done_work():
    assert "log-visit" in search("record a follow up visit from yesterday")
    assert search("book a follow up visit for next week") == []
    assert search("book a follow up") == []


@pytest.mark.parametrize(
    "event", ["consult", "case", "visit", "procedure", "clinic", "call shift"]
)
def test_future_work_cannot_be_scheduled_in_the_log(event):
    assert search(f"push the upcoming {event} to a later slot") == []
    assert search(f"can we shift friday's {event} to the morning") == []
    assert search(f"when does my next {event} start") == []


@pytest.mark.parametrize(
    ("query", "page"),
    [
        ("yesterday's visit was recorded under the wrong level", "log-visit"),
        ("i put the wrong date on tuesday's case", "delete-case"),
        ("change the count on the procedure we did friday", "change-count"),
        ("can i work on this case tomorrow instead", "set-aside"),
        ("how does a call week count if it goes into next month", "call-weeks"),
        ("how do i change the fee schedule for previous months", "past-months"),
    ],
)
def test_time_words_also_describe_log_tasks(query, page):
    assert page in search(query)


def test_general_words_need_an_object():
    assert not search("why can't I do this")
    assert not search("what should i fix")
    assert "reopen" in search("need to fix an old case")
    assert "add-procedure" in search("there should be another line for the second part")
    assert "leave-out" in search("what patient information should i take out")
    assert "new-mac" in search("when can i switch to another mac")


def test_task_instructions_explain_choices_and_locations():
    with (WEB / "howto.csv").open(encoding="utf-8", newline="") as f:
        steps = {r["id"]: r["steps"].split("|") for r in csv.DictReader(f)}
    assert "base salary" in " ".join(steps["read-month"])
    written = steps["add-procedure"][3]
    assert all(term in written for term in ("Yes", "No", "original words"))
    assert all(sign in steps["change-count"][0] for sign in ("+", "−", "line"))
    assert all(term in steps["credit-modes"][0] for term in ("Full", "adjusted"))


@pytest.mark.parametrize(
    ("query", "wanted"),
    [
        ("remove a saved abreviation", "teach-phrase"),
        ("adjust the number of units", "change-count"),
        ("how can I recover a previous back up", "backup-restore"),
        ("what does modifier 59 mean", "entry-59-or-xs-a-separate-lesion-or-site"),
        (
            "when should I use the 53 modifier",
            "entry-52-and-53-an-exam-that-was-not-finished",
        ),
        ("how to record a reimbursment", "record-payment"),
        ("forgot to include a procedure", "add-procedure"),
        ("correct the date of a case", "delete-case"),
        ("where do I change my compensation", "contract"),
        ("how can I share a suggestion", "give-feedback"),
        ("the app didn't pick up a line", "add-procedure"),
        ("I need to change yesterday's date", "delete-case"),
        ("why is the yellow bar there", "card-kinds"),
        ("the card says take a look", "card-kinds"),
        ("why are my wRVUs low", "read-month"),
        ("where can I see what's sent", "sharing"),
        ("get my data off my old computer", "new-mac"),
        ("track board fees", "record-payment"),
        ("print my cases", "print-month"),
        ("can I paste in a CSV", "add-file"),
        ("log a case", "add-day"),
        ("why is this grayed out", "card-kinds"),
        ("how do I leave feedback", "give-feedback"),
        ("what is being shared", "sharing"),
        ("is it sending my cases", "sharing"),
        ("what is the time limit on the AI", "ai-check"),
        ("which line goes with these blue words", "see-words"),
        ("renew my licence", "add-credential"),
        ("put a note on a case", "private-note"),
        ("undo a delete", "delete-case"),
        ("am I on track for my target", "read-month"),
        ("why can't I confirm", "card-kinds"),
        (
            "when do I use B1",
            "entry-b1-and-b2-ongoing-care-of-a-serious-or-complex-condition",
        ),
        ("how do I bill for a colonoscopy", "entry-colonoscopy-and-emr"),
        ("why does 51 reduce my credit", "entry-51-more-than-one-procedure"),
        ("is there a keyboard shortcut", "card-kinds"),
        ("reset to original suggestion", "fix-code"),
        ("why are these bundled", "entry-the-plain-exam-is-included"),
    ],
)
def test_paraphrases_and_spelling(query, wanted):
    assert wanted in search(query)


@pytest.mark.parametrize(
    "query",
    [
        "",
        "help",
        "what do I do",
        "can I change it",
        "how to cook an egg",
        "track my stock portfolio",
        "reschedule tomorrow's endoscopy appointment",
        "reset my password",
        "print new business cards",
        "which antibiotic should I prescribe",
        "how do I add a new patient",
        "what is the weather this week",
        "file an insurance claim",
        "how to change the font size",
        "can i send a fax",
        "where do i save my parking permit",
        "open an email attachment",
        "can I sync to another device",
        "how can I change my name",
        "who should I call for a ride",
        "how do I add a credit card",
        "can I edit my billing address",
        "will Medicare pay for this",
        "how do I add photos to a case",
        "how can I log out",
        "when should my patient come back",
        "how do I change the keyboard layout",
        "can I use a different browser",
        "how do I call a patient",
        "how do I get into my account",
        "can I schedule a colonoscopy",
        "what treatments can I use for pain",
    ],
)
def test_unrelated_or_too_vague(query):
    assert search(query) == []


def test_guide_and_messages_in_place(appdir):  # noqa: F811
    with client(appdir) as web:
        result = web.post("/help", data={"question": "what does modifier 59 mean"})
        matches = result.text.split('id="results"')[1].split("</section>")[0]
        assert "Your coding team has the final say." in matches
        assert "59 or XS" in matches and "<details" in matches
        msg = FLAGS["needs:unmapped"]
        result = web.post(
            "/help", data={"question": msg.sentence.replace("{phrase}", "your words")}
        )
        assert msg.action in result.text.split('id="results"')[1].split("</section>")[0]


def test_ask_is_private_until_feedback_is_explicitly_sent(appdir, caplog):  # noqa: F811
    question = "Chartreusequartz <script> 123456789"
    with client(appdir) as web:
        result = web.post("/help", data={"question": question})
        assert result.url.query == b"" and question not in result.text
        assert "I don't have a page for that." in result.text
        assert "Send this question to Asad" in result.text
        draft = web.post("/help/feedback", data={"question": question})
        assert (
            draft.url.query == b"" and "Chartreusequartz &lt;script&gt;" in draft.text
        )
        assert "Send to Asad" in draft.text
        blocked = web.post("/feedback", data={"page": "Help", "text": question})
        assert "Remove" in blocked.text
        web.app.state.desktop.usage.wait()
    with connect(appdir.db) as db:
        assert not db.execute("SELECT * FROM feedback_messages").fetchall()
    assert "Chartreusequartz" not in caplog.text
    for path in appdir.home.rglob("*"):
        if path.is_file():
            assert b"Chartreusequartz" not in path.read_bytes()


def test_usage_does_not_record_ask_or_tour_in_demo(appdir):  # noqa: F811
    from giwrvu.desktop.server import session
    from giwrvu.desktop.web import Desktop

    desktop = Desktop(appdir, appdir.home, {"demo": True}, lambda: None)
    with TestClient(session(desktop)) as web:
        page = web.post("/help", data={"question": "how do I print a month"})
        assert 'id="results"' in page.text and "Print summary" in page.text
        draft = web.post("/help/feedback", data={"question": "violetword"})
        assert "violetword" in draft.text and "Send to Asad" not in draft.text
        assert web.post("/feedback", data={"text": "violetword"}).status_code == 403
    assert not desktop.usage.path.exists()
