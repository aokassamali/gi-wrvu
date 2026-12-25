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
from test_review_edit import edit_case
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
    confirmed_edit = card()
    assert "Edit" in labels(confirmed_edit)
    opened = web.get(f"/review?case_id={key}&move=edit")
    assert row(work, key)["status"] == "confirmed"
    assert edit_case(
        web, key, **{f"units_{line(work, key)['line_id']}": "2"}
    ).is_success
    assert row(work, key)["status"] == "draft"
    change("confirm")
    path = "/settings/recalculate"
    screens["past-months"] = [
        web.get("/settings?section=contract").text,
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

    def save_line(name, value):
        field = name.format(line(work, key)["line_id"])
        assert edit_case(web, key, **{field: value}).is_success

    save_line("units_{}", "3")
    assert line(work, key)["units"] == 3
    screens["change-count"] = [answered, card()]
    save_line("add_{}_22", "on")
    panel = card().split('class="modifiers"', 1)[1].split("</details>")[0]
    assert "Remove 22" in panel
    screens["modifiers"] = [answered, card()]
    save_line("drop_{}_22", "on")
    save_line("other_{}", "Q7")
    save_line("drop_{}_Q7", "on")
    save_line("remove_{}", "yes")
    empty = card()
    assert edit_case(web, key, query="Z0006").is_success
    assert "Z0006" in card()
    screens["fix-code"] = [answered, empty]
    assert edit_case(web, key, reset="yes").is_success
    matches = edit_case(web, key, query="double tok", intent="add")
    assert 'name="action" value="stamp"' in matches.text
    assert edit_case(web, key, addition="action:stamp").is_success
    written = card()
    assert edit_case(
        web, key, written_stamp="yes", remember_stamp="on", phrase_stamp="indigo"
    ).is_success
    settings = (
        web.get("/settings?section=coding")
        .text.split('id="aliases"')[1]
        .split("</details>")[0]
    )
    assert "indigo" in settings
    screens["add-procedure"] = [draft, written]
    screens["teach-phrase"] = [written, settings]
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
    save_line("other_{}", "AS")
    question = card()
    edit("hospital_value", work_rvu="0.875", remember="on")
    rules = (
        web.get("/settings?section=contract")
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
    screens["coding-defaults"] = [
        choice,
        web.get("/settings?section=coding").text,
        web.get("/settings?section=advanced").text,
    ]
    assert web.post("/settings/reviews/1/undo").is_success
    key = add(work, "token")
    deliver(work, key, "combine")
    screens["ai-check"] = [review_form(card(), "reader_choice")]
    opened = change("reader_choice", decision="neither")
    assert next(c for c in opened.context["cards"] if c["id"] == key)["editing"]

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
    values = dict(reader.values(), check="Example", can_download=True, verified=False)
    monkeypatch.setattr(reader, "values", lambda: values)

    def settings(section=""):
        page = browser.get("/settings", params={"section": section})
        assert page.is_success
        return page.text

    medicare = settings("medicare")
    values["verified"] = True
    screens = {
        "update-app": [update, settings(), settings("advanced")],
        "medicare-files": [medicare, browser.post("/desktop/medicare/downloads").text],
        "ai-check": [medicare, settings("medicare")],
        "sharing": [
            settings("sharing"),
            browser.get("/sharing/preview").text,
            browser.post(
                "/sharing/consent", data={"choice": "on", "usage": "yes"}
            ).text,
        ],
        "backup-restore": [settings("backups")],
        "credit-modes": [browser.get("/summary/pay").text, settings("contract")],
        "print-month": [
            browser.get("/summary/detail").text,
            browser.get("/summary/print").text,
        ],
    }
    summary = browser.get("/summary")
    screens["call-weeks"] = [summary.text, browser.get("/summary/weeks").text]
    hospital = summary.context["link"]("hospital")
    empty = browser.get(hospital)
    saved = browser.post(
        hospital,
        data={"month": summary.context["span"].month, "case_count": "1", "wrvu": "1.5"},
    )
    assert saved.is_success
    screens["compare-hospital"] = [
        summary.text,
        empty.text,
        saved.text,
        browser.get("/summary").text,
    ]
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

    # Follow the case link and check the saved message while offline.
    example(desktop.store.db, status="draft")
    review = browser.get("/review").text
    url = unescape(
        re.search(
            r'href="(/feedback\?page=Review&amp;case=[^"]+)">Give feedback', review
        )[1]
    )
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
        browser.get("/settings?section=sharing")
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
