"""The installed Help pages and lookup use only local, public vocabulary."""

import csv
import re
from time import perf_counter

import pytest
from fastapi.testclient import TestClient
from test_desktop_web import appdir, client  # noqa: F401
from test_web import project  # noqa: F401

from giwrvu.desktop.preview import preview
from giwrvu.intake import connect
from giwrvu.settings import PROJECT_ROOT
from giwrvu.web.app import WEB, create_app
from giwrvu.web.guide import Guide
from giwrvu.web.help import Help, SampleIndex, features, search

TASKS = """
add-day add-file try-without-saving leave-out card-kinds see-words change-answer
fix-code add-procedure change-count modifiers hospital-value unfinished-exam more-complex
set-aside confirm undo delete-case teach-phrase private-note copy-codes read-month
filter-types browse-cases credit-modes compare-hospital call-weeks print-month past-months
log-visit add-credential
record-payment log-education contract coding-defaults backup-restore new-mac update-app
medicare-files ai-check sharing give-feedback report-problem
"""


def test_help_pages_and_links(appdir):  # noqa: F811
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
        guide = web.get("/guide").text
        for label in ("All case types", "Rows", "Hospital check", "Call weeks"):
            assert label in guide
        updates = page.split('id="update-app"')[1].split("</details>")[0]
        assert "Check for updates" in updates and "Later" in updates
        assert ">Quit<" in guide and "Applications" in guide
        for anchor in set(re.findall(r'href="/guide#([^"]+)"', page)):
            assert f'id="{anchor}"' in guide


def test_preview_help_does_not_offer_unavailable_actions(tmp_path):
    with TestClient(preview(tmp_path)) as web:
        assert 'href="/help"' in web.get("/").text
        assert web.get("/help").is_success
        web.post("/desktop/later")
        page = web.get("/help").text
        for key in ("medicare-files", "past-months", "update-app"):
            task = page.split(f'id="{key}"')[1].split("</details>")[0]
            assert "installed Mac" in task and 'help-action" href=' not in task


@pytest.fixture(scope="module")
def help_index():
    return Help(Guide(PROJECT_ROOT / "catalog/learn.csv"))


def test_leave_one_out():
    """Recompute rarity in each fold. Even an identical title must not give it away."""
    with (WEB / "howto_samples.csv").open(encoding="utf-8", newline="") as f:
        questions = list(csv.DictReader(f, strict=True))
    assert list(questions[0]) == ["question", "pages"]
    assert len({row["question"] for row in questions}) == len(questions) == 205
    assert {p for row in questions for p in row["pages"].split("|")} == set(
        TASKS.split()
    )

    index = Help(Guide(PROJECT_ROOT / "catalog/learn.csv"))
    samples = index.samples.rows
    combined = nearest = 0
    for row in questions:
        query = row["question"]
        wanted = set(row["pages"].split("|"))
        held_out = features(query)
        rest = [(terms, ids) for terms, ids in samples if terms != held_out]
        assert len(rest) < len(samples)
        index.samples = SampleIndex(rest)
        words_and_samples = index.search(query)
        samples_only = index.samples.search(query)
        for results in (words_and_samples, samples_only):
            assert len(set(results)) == len(results) == 3
            assert set(results) <= set(TASKS.split())
        combined += bool(wanted.intersection(words_and_samples))
        nearest += bool(wanted.intersection(samples_only))
    total = len(questions)
    print(f"Words plus samples {combined}/{total} ({combined / total:.1%})")
    print(f"Samples alone {nearest}/{total} ({nearest / total:.1%})")
    assert combined / total >= 0.96
    assert nearest / total >= 0.79
    assert combined > nearest + 2


def test_samples_use_words_pairs_and_pieces_within_words():
    terms = features("abcde fg")
    assert {"abcde", "fg", ("abcde", "fg"), "#cde", "#bcde", "#abcde"} <= terms
    assert "#def" not in terms and ("fg", "abcde") not in terms
    index = SampleIndex(
        [
            (features("reset counter"), ("first", "also-first")),
            (features("reset hours"), ("second",)),
            (features("unrelated"), ("last",)),
        ]
    )
    assert set(index.search("countr")[:2]) == {"first", "also-first"}


def test_rarity_cosine_and_best_sample_per_page():
    # The short rare match beats the longer one. Several common matches
    # for the same page cannot add up to outrank either of them.
    index = SampleIndex(
        [
            ({"rare", "extra"}, ("long",)),
            ({"rare"}, ("short",)),
            ({"common"}, ("repeated",)),
            ({"common", "other"}, ("repeated",)),
            ({"common", "extra"}, ("repeated",)),
            ({"common", "other", "extra"}, ("repeated",)),
        ]
    )
    assert index.search("rare common") == ["short", "long", "repeated"]


def test_word_hits_have_priority_and_samples_fill_the_open_places(help_index):
    for question in ("???", "59", "how do I change a count?"):
        first = help_index.word_matches(question)[:2]
        nearest = help_index.samples.search(question)
        expected = first + [p for p in nearest if p not in first]
        assert help_index.search(question) == expected[:3]


@pytest.mark.parametrize(
    "query",
    [
        "?",
        "i",
        "☃",
        "asdjqlzxv",
        pytest.param("??? " * 10000, id="long punctuation"),
        pytest.param("x" * 10000, id="long word"),
        "كيف أغير هذا؟",
        "こんにちは",
        "请帮我",
        "why can't I do this",
        "reset my password",
        "book a follow up visit for next week",
        "59",
        "print",
    ],
)
def test_three_different_tasks_even_without_a_word_match(query):
    hits = search(query)
    assert len(hits) == len(set(hits)) == 3
    assert set(hits) <= set(TASKS.split())
    assert hits == search(query)


def test_local_lookup_time(help_index):
    start = perf_counter()
    help_index.search("how do i print the total for this month")
    assert perf_counter() - start < 0.1


@pytest.mark.parametrize("code", ["22", "26", "33", "51", "52", "53", "59"])
def test_modifier_number_opens_task_and_guide(code, help_index):
    ids = search(code)
    assert "modifiers" in ids
    guide = help_index.guide_match(code)
    assert guide and code in guide.id.split("-")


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
        ("the card was already closed", "confirm"),
        ("we couldn't finish", "unfinished-exam"),
    ],
)
def test_context_does_not_turn_a_clock_into_a_modifier_or_count(
    story, wanted, help_index
):
    question = (
        f"on wednesday around 10:52 we were doing an ercp with a stent and {story}"
    )
    hits = search(question)
    assert wanted in hits
    assert "change-count" not in hits
    guide = help_index.guide_match(question)
    assert not guide or "entry-52" not in guide.id or wanted == "unfinished-exam"


def test_visit_is_for_done_work():
    assert "log-visit" in search("record a follow up visit from yesterday")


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
    assert "confirm" in search("need to fix an old case")
    assert "add-procedure" in search("there should be another line for the second part")
    assert "leave-out" in search("what patient information should i take out")
    assert "new-mac" in search("when can i switch to another mac")


def test_task_instructions_explain_choices_and_locations():
    with (WEB / "howto.csv").open(encoding="utf-8", newline="") as f:
        steps = {r["id"]: r["steps"].split("|") for r in csv.DictReader(f)}
    assert "base salary" in " ".join(steps["read-month"])
    types = " ".join(steps["filter-types"])
    assert all(term in types for term in ("[All case types]", "Cases", "pace"))
    table = " ".join(steps["browse-cases"])
    assert all(
        term in table for term in ("Type", "Rows", "10", "25", "50", "100", "page")
    )
    assert "wRVUs for each call week" in " ".join(steps["contract"])
    weeks = " ".join(steps["call-weeks"])
    assert all(
        term in weeks for term in ("calendar", "[Open Call weeks]", "[Save value]")
    )
    hospital = " ".join(steps["compare-hospital"])
    for label in (
        "Add",
        "Open Hospital check",
        "More fields",
        "Save",
        "Edit",
        "More detail",
    ):
        assert f"[{label}]" in hospital
    written = " ".join(steps["add-procedure"])
    assert all(term in written for term in ("Yes", "No", "original words"))
    assert all(
        sign in " ".join(steps["change-count"]) for sign in ("type", "[Save]", "line")
    )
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
        ("ask me again", "coding-defaults"),
        ("undo a delete", "delete-case"),
        ("how can I undo my last edit", "undo"),
        ("how do I edit a confirmed case", "confirm"),
        ("resume a case I set aside", "set-aside"),
        ("am I on track for my target", "read-month"),
        ("filter the bars by procedure type", "filter-types"),
        ("show only flex sig cases", "filter-types"),
        ("why hasn't the total changed when I tick two types", "filter-types"),
        ("sort my cases by status", "browse-cases"),
        ("can I see 25 rows per page", "browse-cases"),
        ("how do I go to the next page of cases", "browse-cases"),
        ("where do I set a fixed call week value", "call-weeks"),
        ("change the weekly benchmark in my contract", "contract"),
        ("what are the gray bars on the chart", "compare-hospital"),
        ("edit last month's hospital figures", "compare-hospital"),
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
def test_paraphrases_and_spelling(query, wanted, help_index):
    if wanted.startswith("entry-"):
        guide = help_index.guide_match(query)
        assert guide and guide.id == wanted
    else:
        assert wanted in search(query)


@pytest.mark.parametrize("question", ["", "  ", "\t\n"])
def test_empty_input_asks_for_a_question(appdir, question):  # noqa: F811
    assert search(question) == []
    with client(appdir) as web:
        result = web.post("/help", data={"question": question})
        assert "Enter a question" in result.text
        assert "Closest pages" not in result.text
        assert "Use this question in feedback" not in result.text


def test_closest_pages_are_collapsed_with_guide_and_feedback_below(appdir):  # noqa: F811
    with client(appdir) as web:
        for question in ("what does modifier 59 mean", "print my cases", "zzzzqqqq"):
            result = web.post("/help", data={"question": question})
            matches = result.text.split('id="results"')[1].split("</section>")[0]
            tasks = result.context["matches"]
            assert [p.id for p in tasks] == search(question)
            assert matches.count("Closest pages") == 1
            assert len(tasks) == 3 and all(p.steps for p in tasks)
            assert not re.search(r"<details[^>]*\bopen\b", matches)
            headings = re.findall(r"<summary>([^<]+)", matches)
            assert [h.strip() for h in headings[:3]] == [p.title for p in tasks]
            assert matches.index("</details>") < matches.index("Not what you need?")
            assert matches.index("Not what you need?") < matches.index(
                "Use this question in feedback"
            )
            assert 'action="/help/feedback" method="post"' in matches
            assert f'name="question" value="{question}"' in matches
            if "59" in question:
                assert len(headings) == 4 and "59 or XS" in headings[-1]
                assert "Your coding team has the final say." in matches
                assert matches.index("59 or XS") < matches.index("Not what you need?")
            else:
                assert len(headings) == 3
            draft = web.post("/help/feedback", data={"question": question})
            assert question in draft.text and "Save feedback" in draft.text
        with connect(appdir.db) as db:
            assert not db.execute("SELECT * FROM feedback_messages").fetchall()


def test_ask_is_private_until_feedback_is_explicitly_sent(appdir, caplog):  # noqa: F811
    question = "Chartreusequartz <script> 123456789"
    with client(appdir) as web:
        result = web.post("/help", data={"question": question})
        assert result.url.query == b"" and question not in result.text
        assert "Closest pages" in result.text
        assert "Use this question in feedback" in result.text
        draft = web.post("/help/feedback", data={"question": question})
        assert (
            draft.url.query == b"" and "Chartreusequartz &lt;script&gt;" in draft.text
        )
        assert "Save feedback" in draft.text
        blocked = web.post("/feedback", data={"page": "Help", "text": question})
        assert "Remove" in blocked.text
        web.app.state.desktop.usage.wait()
    with connect(appdir.db) as db:
        assert not db.execute("SELECT * FROM feedback_messages").fetchall()
    assert "Chartreusequartz" not in caplog.text
    for path in appdir.home.rglob("*"):
        if path.is_file():
            assert b"Chartreusequartz" not in path.read_bytes()


def test_source_help_offers_a_draft_but_cannot_send(project):  # noqa: F811
    root, database = project
    with TestClient(create_app(database, root=root)) as web:
        question = {"question": "how do i print a month"}
        result = web.post("/help", data=question)
        assert "Use this question in feedback" in result.text
        draft = web.post("/help/feedback", data=question)
        assert question["question"] in draft.text and "installed Mac" in draft.text
        assert "Save feedback" not in draft.text


def test_usage_does_not_record_ask_or_tour_in_demo(appdir):  # noqa: F811
    from giwrvu.desktop.server import session
    from giwrvu.desktop.web import Desktop

    desktop = Desktop(appdir, appdir.home, {"demo": True}, lambda: None)
    with TestClient(session(desktop)) as web:
        page = web.post("/help", data={"question": "how do I print a month"})
        assert 'id="results"' in page.text and "Print summary" in page.text
        draft = web.post("/help/feedback", data={"question": "violetword"})
        assert "violetword" in draft.text and "Save feedback" not in draft.text
        assert web.post("/feedback", data={"text": "violetword"}).status_code == 403
    assert not desktop.usage.path.exists()


def test_old_review_names_are_gone():
    docs = PROJECT_ROOT / "docs"
    sources = [
        *(WEB / "templates").rglob("*.html"),
        WEB / "wording.py",
        WEB.parent / "review.py",
        *WEB.glob("howto*.csv"),
        PROJECT_ROOT / "catalog/learn.csv",
        *PROJECT_ROOT.glob("*.md"),
        *(
            p
            for p in docs.rglob("*")
            if p.suffix in {".md", ".html"}
            and "notes" not in p.parts
            and p.name != "simpler-review.md"
        ),
    ]
    retired = re.compile(
        r"\b(Reopen|Resume|Reset to suggestion|Enter a code or modifier|How to review a day"
        r"|Done editing|[Ee]dit codes|More → Later)\b"
    )
    assert not [
        (str(path.relative_to(PROJECT_ROOT)), name)
        for path in sources
        for name in retired.findall(" ".join(path.read_text(encoding="utf-8").split()))
    ]


def test_undo_and_modifier_help(help_index):
    undo = help_index.pages["undo"]
    assert undo.title == "How does Undo work?"
    copy = " ".join(undo.steps)
    for phrase in (
        "50",
        "again",
        "GI Log closes",
        "[Edit]",
        "[Start over]",
        "[Save]",
        "[Delete]",
    ):
        assert phrase in copy
    modifier = help_index.pages["modifiers"]
    assert "GI Log adds most" in modifier.steps[0]
    assert modifier.guide


def test_current_settings_and_date_instructions(appdir):  # noqa: F811
    with client(appdir) as web:
        for path in ("/help", "/guide"):
            page = web.get(path).text
            assert "My setup" not in page and "This Mac →" not in page
            assert "Coding choices" in page and "full date" in page
            assert "My contract" in page and "Summary" in page
        assert "coding-defaults" in search("how do I save full dates")
