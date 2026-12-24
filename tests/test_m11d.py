"""Review from end to end, using synthetic prompts and prices."""

import csv
import json
import re

import pytest
from fastapi.testclient import TestClient
from test_reader_labels import add, deliver, row
from test_reader_labels import work as review_log
from test_web import project  # noqa: F401

from giwrvu import labels
from giwrvu.intake import connect
from giwrvu.review import ReviewError
from giwrvu.web.app import create_app
from giwrvu.web.review import review_page

work = review_log


@pytest.fixture
def browser(work):
    with TestClient(create_app(work.database, root=work.database.parent)) as web:
        yield web


def page(work, key):
    with connect(work.database) as db:
        return review_page(db, key, work.catalog)


def test_required_sweep_cannot_be_confirmed_directly_or_by_bulk(work):
    key = add(work, "sweep", "ercp")
    assert page(work, key)["cards"][0]["group"] == "needs"
    with pytest.raises(ReviewError):
        work.change(key, "confirm")
    assert work.confirm_clear(key) == 0


def test_assume_one_is_opt_in_and_explicit_count_wins(work, browser):
    key = add(work, "pin", "ercp")
    choices = {
        "modifier_51": "off",
        "separate_service_modifier": "59",
        "default_eus_extent": "complete",
        "ercp_image_interpretation_default": "off",
        "assume_one": "on",
    }
    assert (
        "Assume one unless my note says more"
        in browser.get("/settings?section=coding").text
    )
    assert browser.post(f"/review/{key}/confirm").status_code == 409
    assert browser.post("/settings/coding", data=choices).is_success
    with connect(work.database) as db:
        assert (
            db.execute(
                "SELECT value FROM app_settings WHERE name='review.assume_one'"
            ).fetchone()[0]
            == "on"
        )
    assert "Counted as 1" in browser.get("/review").text
    assert work.confirm_clear(key) == 0
    assert browser.post(
        f"/review/{key}/details", data={"source": "ercp_stent_place@0", "count": "2"}
    ).is_success
    assert json.loads(row(work, key)["details"])[0]["attrs"]["count"] == 2
    key = add(work, "pin x3", "ercp")
    assert json.loads(row(work, key)["details"])[0]["attrs"]["count"] == 3


def test_equal_screening_shows_change_and_skips_bulk(work, browser):
    key = add(work, "token")
    card = page(work, key)["cards"][0]
    assert card["group"] == "check" and not card["needs"]
    assert work.confirm_clear(key) == 0
    assert "Not screening" in browser.get("/review").text
    work.change(key, "confirm")


def test_answer_change_and_editor_reset_keep_evidence(work, browser):
    key = add(work, "token")
    url = f"/review/{key}/"
    work.change(key, "screening", screening="other")
    assert "Change" in browser.get("/review").text
    work.change(key, "change_answer", index="0")
    assert not row(work, key)["screening"]
    work.change(key, "add", action="stamp")
    work.change(key, "written", action="stamp", decision="yes")
    assert "Remember this phrase" in browser.get("/review").text
    before = row(work, key)
    assert browser.post(url + "reset").is_success
    after = row(work, key)
    assert "stamp" not in after["final_actions"]
    assert after["holdout"] == before["holdout"]
    assert after["first_reading"] == before["first_reading"]
    with connect(work.database) as db:
        assert db.execute("SELECT count(*) FROM corrections").fetchone()[0] >= 4


def test_label_capture_in_edit_and_saved_phrase(work, browser, tmp_path):
    key = add(work, "token | indigo")
    url = f"/review/{key}/"
    page = browser.post(url + "add", data={"action": "stamp"}).text
    assert "Written in the note" in page and 'name="written_stamp"' in page
    assert re.search(r'<option value="no" selected>', page)
    page = browser.post(
        url + "written", data={"action": "stamp", "decision": "yes"}
    ).text
    assert "Remember this phrase" in page
    assert browser.post(
        url + "remember_phrase", data={"action": "stamp", "phrase": "indigo"}
    ).is_success
    assert "indigo" in browser.get("/settings?section=coding").text
    record = row(work, key)
    assert record["outcome"] == "edited" and record["tier"] == "gold"
    assert bool(record["holdout"]) == labels.sample(key, "holdout")
    assert "stamp" in labels.written(record)
    assert browser.post(url + "confirm").is_success
    export = tmp_path / "confirmed.csv"
    with connect(work.database) as db:
        labels.export(db, export)
    with export.open(encoding="utf-8-sig") as stream:
        (saved,) = csv.DictReader(stream)
    assert saved["outcome"] == "edited" and saved["tier"] == "gold"
    assert saved["holdout"] == str(record["holdout"])
    assert {"action_id": "stamp", "source": "manual", "written": True} in json.loads(
        saved["final_actions"]
    )


def test_undo_is_atomic_scoped_to_latest_step_and_preserves_parked_reason(
    work, browser
):
    a, b, c = [add(work) for _ in range(3)]
    work.change(c, "later", reason="later")
    result = browser.post(f"/review/{a}/confirm_clear", data={"expected": "2"})
    assert result.is_success and "Undo" in result.text
    token = result.context["undo"]["token"]
    assert "2.00 wRVU confirmed this month" in result.text
    assert browser.post(f"/review/{a}/undo", data={"undo": "bad"}).status_code == 409
    result = browser.post(f"/review/{a}/undo", data={"undo": token})
    assert "0.00 wRVU confirmed this month" in result.text
    assert all(row(work, i)["status"] == "draft" for i in (a, b))
    with connect(work.database) as db:
        assert (
            db.execute(
                "SELECT count(*) FROM corrections WHERE case_id IN (?,?)", (a, b)
            ).fetchone()[0]
            == 4
        )
    result = browser.post(f"/review/{c}/confirm")
    token = result.context["undo"]["token"]
    assert browser.post(f"/review/{c}/undo", data={"undo": token}).is_success
    assert (row(work, c)["status"], row(work, c)["later_reason"]) == (
        "review_later",
        "later",
    )
    first = browser.post(f"/review/{a}/confirm").context["undo"]["token"]
    second = browser.post(f"/review/{b}/confirm").context["undo"]["token"]
    assert first != second
    assert browser.post(f"/review/{a}/undo", data={"undo": first}).status_code == 409
    browser.get("/month")
    assert browser.get("/review").context["undo"]["token"] == second
    assert browser.post(f"/review/{b}/undo", data={"undo": second}).is_success


def test_undo_after_reopening_one_of_a_bulk_group_cannot_partially_undo(work):
    one, two = add(work), add(work)
    work.confirm_clear(one, expected=2)
    token = work.last_step.token
    work.change(two, "reopen")
    with pytest.raises(ReviewError):
        work.undo(token)
    assert row(work, one)["status"] == "confirmed"


def test_question_order_audit_wording_and_unchanged_skip(work, browser):
    key = next(i for i in range(1, 500) if labels.sample(i, "audit"))
    for _ in range(key):
        add(work)
    deliver(work, key, "colon_diagnostic")
    page = browser.get("/review").text
    assert "Is this exactly what your note says you did?" in page
    assert "Answer 1 to confirm" in page
    assert page.count('name="open-case" open') == 1
    result = browser.post(f"/review/{key}/reader_audit", data={"decision": "skip"})
    assert "Undo" in result.text
    assert row(work, key)["audit_skipped"]
    assert row(work, key)["status"] == "confirmed"


def test_disagreement_and_diagnosis_have_plain_words(work, browser):
    key = add(work, "token")
    deliver(work, key, "stamp")
    result = browser.get("/review").text
    assert "Here are two ways to read your note. Which is right?" in result
    assert "First reading" not in result and "Second reading" not in result
    assert browser.post(f"/review/{key}/confirm").status_code == 409
    assert browser.post(
        f"/review/{key}/reader_choice", data={"decision": "neither"}
    ).is_success
    key = add(work, "hazy")
    assert "Only a diagnosis here. Add anything you did." in browser.get("/review").text
    assert row(work, key)["status"] == "draft"


def test_diagnosis_only_is_individual_and_count_preference_cannot_hide_needs(work):
    from giwrvu.engine.review_policy import ALWAYS_ASK, blockers

    key = add(work, "colonoscopy | pin board")
    flags = {
        "check:attempted",
        "check:negated_or_attempted",
        "check:assumed_same_duct",
        "check:assumed_same_lesion",
        "check:debris_found",
        "check:default_held",
        "check:reader_audit",
    }
    assert flags <= ALWAYS_ASK
    assert blockers(
        {"check:diagnosis_only", "check:sp_read_as_done", "check:new", "needs:new"}
    ) == {"needs:new"}
    with connect(work.database) as db:
        db.execute(
            "INSERT OR REPLACE INTO app_settings VALUES ('review.assume_one','on')"
        )
    assert json.loads(row(work, key)["reasons"]) == ["check:diagnosis_only"]
    assert page(work, key)["cards"][0]["group"] == "check"
    assert work.confirm_clear(key) == 0
    work.change(key, "confirm")
    with connect(work.database) as db:
        db.execute(
            "UPDATE cases SET status='draft',reasons=?,flag_level='needs' WHERE case_id=?",
            (json.dumps(["needs:count"]), key),
        )
    with pytest.raises(ReviewError):
        work.change(key, "confirm")


def test_count_choice_applies_to_existing_draft_but_never_overrules_units(
    work, browser
):
    # This tiny fee table only covers the named action.
    from dataclasses import replace

    work.settings = replace(
        work.settings,
        ercp_sweep_default=False,
        ercp_image_interpretation_default=False,
        ercp_sphincterotomy_default=False,
    )
    with connect(work.database) as db:
        db.executemany(
            "INSERT OR REPLACE INTO app_settings VALUES (?, 'off')",
            [
                (f"coding.ercp_{k}_default",)
                for k in ("sweep", "image_interpretation", "sphincterotomy")
            ],
        )
    key = add(work, "pin", "ercp")
    url = f"/review/{key}/"
    assert browser.post(url + "confirm").status_code == 409
    with connect(work.database) as db:
        db.execute(
            "INSERT OR REPLACE INTO app_settings VALUES ('review.assume_one','on')"
        )
    assert "Counted as 1" in browser.get("/review").text
    assert browser.post(url + "confirm").is_success
    assert browser.post(url + "reopen").is_success
    with connect(work.database) as db:
        line_id = db.execute(
            "SELECT line_id FROM case_lines WHERE action_id='ercp_stent_place'"
        ).fetchone()[0]
    edit = browser.post(url + "units", data={"line_id": line_id, "units": 2})
    assert "Counted as 1" not in edit.text and "× 2" in edit.text


def test_individual_inclusions_and_different_answers_can_be_changed_independently(
    work, browser
):
    key = add(work, "colonoscopy | triangle | token")
    target = page(work, key)["cards"][0]["questions"][0]
    assert target["kind"] == "inclusion"
    url = f"/review/{key}/"
    assert browser.post(url + "confirm").status_code == 409
    browser.post(url + "looks_right", data={"line_id": target["line"]["line_id"]})
    assert browser.post(url + "confirm").status_code == 409
    target = page(work, key)["cards"][0]["questions"][0]
    result = browser.post(
        url + "inclusion",
        data={
            "line_id": target["line"]["line_id"],
            "target": target["pair"]["target"],
            "decision": "same",
        },
    )
    assert result.is_success and 'class="answer-row"' in result.text
    work.change(key, "add", action="stamp")
    work.change(key, "change_answer", index="0")
    assert "stamp" in row(work, key)["final_actions"]
    assert page(work, key)["cards"][0]["questions"][0]["kind"] == "inclusion"


def test_undo_audit_skip_returns_the_audit_and_label(work):
    key = next(i for i in range(1, 500) if labels.sample(i, "audit"))
    for _ in range(key):
        add(work)
    deliver(work, key, "colon_diagnostic")
    work.change(key, "reader_audit", decision="skip")
    work.undo(work.last_step.token)
    saved = row(work, key)
    assert saved["status"] == "draft" and not saved["audit_skipped"]
    assert page(work, key)["cards"][0]["audit"]
    with pytest.raises(ReviewError):
        work.change(key, "confirm")


def test_remember_applies_to_existing_drafts_in_same_batch(work, browser):
    for _ in range(2):
        add(work, "shape complete", "eus")
    initial = browser.get("/review")
    assert initial.text.count("Yes, every time") == 2
    first = initial.context["cards"][0]
    shape = next(line for line in first["lines"] if line["remember"])
    after = browser.post(
        f"/review/{first['id']}/always", data={"line_id": shape["line_id"]}
    )
    assert ">Yes, every time</button>" not in after.text
    assert row(work, 2)["revision"] > 0


def test_ready_row_opens_to_confirm_and_undo(work, browser):
    key = add(work)
    page = browser.get("/review").text
    assert "quick-confirm" not in page and "data-confirm" in page
    result = browser.post(
        f"/review/{key}/confirm", data={"revision": 0}, headers={"HX-Request": "true"}
    )
    assert (
        "All caught up" in result.text
        and "1.00 wRVU confirmed this month" in result.text
    )
    token = result.context["undo"]["token"]
    undone = browser.post(
        f"/review/{key}/undo", data={"undo": token}, headers={"HX-Request": "true"}
    )
    assert "0.00 wRVU confirmed this month" in undone.text
    assert "quick-confirm" not in undone.text and "data-confirm" in undone.text


def test_explicit_screening_is_editable_and_suppresses_the_question(work, browser):
    add(work)
    card = browser.get("/review")
    assert "Change screening" in card.text
    assert not card.context["cards"][0]["questions"]
    assert not card.context["cards"][0]["notices"]
