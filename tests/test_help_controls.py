"""Walk the how-to tasks on rendered screens with synthetic cases and offline services."""

import csv
import re
from html import unescape

from test_case_delete import confirm_fields
from test_credentials import item, paid
from test_desktop_web import appdir, client  # noqa: F401
from test_feedback import channel, example  # noqa: F401
from test_reader_labels import add, deliver, row
from test_review import line
from test_review_card import card_markup, web, work  # noqa: F401
from test_review_undo import submit, undo
from test_visit_web import fields
from test_web import form, project  # noqa: F401

from giwrvu.desktop import sharing
from giwrvu.web.app import WEB


def labels(markup):
    """Compare the whole label after collapsing whitespace as a browser does."""
    for _, attrs, body in re.findall(
        r"<(button|a|summary|label)\b([^>]*)>(.*?)</\1>", markup, re.DOTALL
    ):
        if not re.search(r"\sdisabled\b", attrs):
            text = unescape(re.sub(r"<[^>]+>", "", body))
            yield " ".join(text.split())


def review_form(markup, operation):
    # A different form on the same card can also have a Save or Remove button.
    return re.search(
        rf'<form [^>]*action="/review/\d+/{operation}".*?</form>', markup, re.DOTALL
    )[0]


def review_screens(web, work):  # noqa: F811
    screens = {}

    def card():
        return card_markup(web.get(f"/review?case_id={key}"), key)

    def change(operation, **values):
        result = submit(web, card(), operation, key=key, **values)
        assert result.is_success, operation
        return result

    def edit(operation, **values):
        return change(operation, line_id=line(work, key)["line_id"], **values)

    # Confirm a pair together, undo it, then edit one confirmed case.
    add_form = web.get("/add").text
    warning = web.post("/add", data=form("token 12345678"))
    assert "Nothing has been saved" in warning.text
    screens["leave-out"] = [warning.text]
    screens["add-day"] = screens["add-file"] = [add_form]
    ready = web.post("/add", data=form("colonoscopy\ncolonoscopy"))
    key = 1
    assert ready.context["ready"] == 2
    group = web.post("/review/2/confirm_clear", data={"expected": 2})
    assert undo(web, group).context["ready"] == 2
    change("confirm")
    confirmed_edit = review_form(card(), "reopen")
    assert "Edit" in labels(confirmed_edit)
    opened = change("reopen")
    assert "Done editing" in labels(opened.text)
    change("confirm")
    path = "/settings/recalculate"
    screens["past-months"] = [
        web.get("/settings").text,
        web.get(path).text,
        web.post(path, data={"target": "SAMPLE", "months": "2099-01"}).text,
    ]
    web.post("/add", data=dict(form("token"), service_date="2099-02-12"))
    selected = web.get(f"/review?case_id={key}").text
    screens["confirm"] = [ready.text, confirmed_edit, selected]
    screens["undo"] = [
        group.text.split('class="review-sub"')[1].split("</form>")[0],
        card_markup(opened, key),
    ]

    # Use a draft with a question, put it aside and come back to answer it.
    key = add(work, "token | indigo")
    draft = card()
    change("later", reason="check again")
    assert row(work, key)["status"] == "review_later"
    change("screening", screening="other")
    answered = card()
    assert row(work, key)["status"] != "review_later"
    change("change_answer", index="0")
    change("screening", screening="none")
    actions = answered.split('class="case-actions"')[1]
    foot, more = actions.split('class="case-more"')
    screens["set-aside"] = [actions]
    screens["card-kinds"] = [draft, answered, ready.text]
    screens["see-words"] = [answered]
    assert "data-words=" in answered and "data-lines=" in answered
    screens["change-answer"] = [
        confirmed_edit,
        review_form(answered, "change_answer"),
        foot,
    ]
    assert re.search(r'data-copy-codes="[^"]+"', more)
    screens["copy-codes"] = [actions]
    screens["private-note"] = [
        foot,
        more.split('class="notes"')[0],
        review_form(more, "note"),
    ]
    screens["more-complex"] = [actions]
    change("note", note="check tomorrow")
    change(
        "complexity", duration_minutes="40", complex="on", complex_reason="extra time"
    )
    saved = card()
    assert "Marked complex" in saved and "check tomorrow" in saved

    edit("units", set_units="2", units="1")
    screens["change-count"] = [answered, card()]
    edit("units", set_units="1", units="2")
    edit("units", units="3")
    assert line(work, key)["units"] == 3
    edit("modifier_add", modifier="22")
    panel = card().split('class="modifiers"', 1)[1].split("</details>")[0]
    assert "Remove" in labels(panel)
    screens["modifiers"] = [foot, panel]
    edit("modifier_remove", modifier="22")
    edit("modifier_add", modifier="Q7")
    edit("modifier_remove", modifier="Q7")
    edit("remove")
    empty = card()
    change("add", query="Z0006")
    assert "Z0006" in card()
    screens["fix-code"] = [
        actions,
        review_form(answered, "remove"),
        review_form(empty, "add"),
    ]
    change("reset")
    matches = change("add", query="double tok")
    assert submit(web, matches.text, "add", key=key, action="stamp").is_success
    written = card()
    change("written", action="stamp", decision="yes")
    phrase = card()
    change("remember_phrase", action="stamp", phrase="indigo")
    settings = web.get("/settings").text.split('id="aliases"')[1].split("</details>")[0]
    assert "indigo" in settings
    screens["add-procedure"] = [
        foot,
        review_form(draft, "add"),
        review_form(written, "written"),
    ]
    screens["teach-phrase"] = [
        foot,
        review_form(written, "written"),
        review_form(phrase, "remember_phrase"),
        settings,
    ]
    assert web.post("/settings/aliases/1/delete").is_success
    path = f"/review/{key}/delete"
    screens["delete-case"] = [confirmed_edit, actions, web.get(path).text]
    assert web.post(path, data=confirm_fields(web, key)).is_success

    web.post("/add", data=dict(form("ERCP | failed cannulation"), context="ercp"))
    key = web.get("/review").context["selected"]["latest"]
    change("exam_choice", decision="reduced")
    extent = card()
    assert "Extent reached" in extent
    change("incomplete", extent="violet marker")
    screens["unfinished-exam"] = [add_form, review_form(extent, "incomplete")]

    web.post("/settings/contract", data={"credit_mode": "modifier_adjusted"})
    key = add(work, "token")
    edit("modifier_add", modifier="AS")
    question = card()
    edit("hospital_value", work_rvu="0.875", remember="on")
    rules = (
        web.get("/settings")
        .text.split('id="hospital-values"')[1]
        .split('id="aliases"')[0]
    )
    screens["hospital-value"] = [
        review_form(question, "hospital_value"),
        rules,
    ]
    assert web.post("/settings/hospital-values/1/delete").is_success
    key = add(work, "shape complete", "eus")
    choice = card()
    screens["card-kinds"].append(choice)
    edit("always")
    screens["coding-defaults"] = [choice, web.get("/settings").text]
    assert web.post("/settings/reviews/1/undo").is_success
    key = add(work, "token")
    deliver(work, key, "combine")
    screens["ai-check"] = [review_form(card(), "reader_choice")]
    assert "Done editing" in labels(change("reader_choice", decision="neither").text)

    screens["log-visit"] = [
        web.get("/visits").text,
        web.post("/visits/preview", data=fields()).text,
    ]
    return screens


def desktop_screens(browser, monkeypatch):
    desktop = browser.app.state.desktop
    update = browser.get("/").text
    browser.post("/desktop/later")
    browser.post("/desktop/backup")
    desktop.medicare.state.update(digest="example", text="Example terms")
    reader = desktop.reader
    monkeypatch.setattr(
        reader, "values", lambda: {"check": "Example", "can_download": True}
    )
    settings = browser.get("/settings").text
    monkeypatch.setattr(
        reader, "values", lambda: {"check": "Example", "verified": True}
    )
    screens = {
        "update-app": [update, settings],
        "medicare-files": [settings, browser.post("/desktop/medicare/downloads").text],
        "ai-check": [settings, browser.get("/settings").text],
        "sharing": [
            settings,
            browser.get("/sharing/preview").text,
            browser.post(
                "/sharing/consent", data={"choice": "on", "usage": "yes"}
            ).text,
        ],
        "backup-restore": [settings],
        "credit-modes": [browser.get("/month").text, settings],
        "print-month": [browser.get("/month").text, browser.get("/month/print").text],
        "compare-hospital": [
            browser.get("/month").text,
            browser.post(
                "/month/hospital",
                data={"month": "2099-01", "case_count": "1", "wrvu": "1.5"},
            ).text,
        ],
    }
    browser.post("/sharing/consent", data={"choice": "pause"})
    credentials = browser.get("/credentials").text
    new = browser.get("/credentials/new").text
    created = browser.post("/credentials", data=item()).text
    browser.post("/credentials/1/payments", data=paid())
    payment = browser.get("/credentials/1").text
    submitted = browser.post(
        "/credentials/payments/1/reimbursement", data={"submitted_on": "2099-01-09"}
    )
    screens["add-credential"] = [credentials, new, created]
    screens["log-education"] = [browser.get("/credentials/education").text, created]
    screens["record-payment"] = [created, payment, submitted.text]

    # Follow the real case link. An offline send also shows the retry controls.
    example(desktop.store.db, status="draft")
    review = browser.get("/review").text
    url = unescape(re.search(r'href="([^"]+)">Give feedback on this case', review)[1])
    message = browser.get(url)
    assert "Attach this case" in message.text

    def offline(*args, **kwargs):
        raise OSError("offline")

    monkeypatch.setattr(sharing, "upload", offline)
    browser.post(
        "/feedback", data=dict(message.url.params, attach="yes", text="try this")
    )
    screens["give-feedback"] = [
        review.split('<details class="more"')[0],
        review.split('class="case-actions"')[1],
        message.text,
        browser.get("/settings")
        .text.split('id="feedback-history"')[1]
        .split("</section>")[0],
    ]
    return screens


def test_howto_controls(web, work, appdir, channel, monkeypatch):  # noqa: F811
    screens = review_screens(web, work)
    with client(appdir, available=["v0.12.0", "Example"]) as browser:
        for task, states in desktop_screens(browser, monkeypatch).items():
            screens.setdefault(task, []).extend(states)
        missing = {}
        with (WEB / "howto.csv").open(encoding="utf-8", newline="") as f:
            for task in csv.DictReader(f):
                key = task["id"]
                if key not in screens:
                    assert task["link"] != "/review", key
                    screens[key] = [browser.get(task["link"]).text]
                actual = {name for markup in screens[key] for name in labels(markup)}
                wanted = set(re.findall(r"\[([^]]+)\]", task["steps"]))
                if wanted - actual:
                    missing[key] = sorted(wanted - actual)
        assert not missing, missing
