"""Undo through the ordinary Review forms, against a synthetic log."""

import json
import re
import sqlite3
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient
from test_case_delete import confirm_fields, credit
from test_reader_labels import add, deliver, row
from test_reader_labels import work as review_log
from test_review import line
from test_web import form, project  # noqa: F401

from giwrvu import labels
from giwrvu.intake import connect
from giwrvu.web.app import create_app

work = review_log


@pytest.fixture
def web(work):
    with TestClient(create_app(work.database, root=work.database.parent)) as browser:
        yield browser


def snapshot(work):
    # Compare the whole log, including other drafts refreshed by a saved choice.
    # Revisions must advance to invalidate stale forms. History is append-only.
    with connect(work.database) as db:
        tables = {
            table: [
                {k: v for k, v in dict(r).items() if k != "revision"}
                for r in db.execute(f"SELECT * FROM {table} ORDER BY rowid")
            ]
            for table in (
                "cases",
                "case_lines",
                "case_readings",
                "feedback_receipts",
                "reviewed_rows",
                "personal_aliases",
                "hospital_values",
                "comparison_answers",
                "agreed_values",
                "app_settings",
            )
        }
    return tables, credit(work)


def corrections(work, key):
    with connect(work.database) as db:
        return [
            tuple(r)
            for r in db.execute(
                "SELECT before,after FROM corrections WHERE case_id=? ORDER BY correction_id",
                (key,),
            )
        ]


def undo(web, page, **kwargs):
    step = page.context["undo"]
    return web.post(
        f"/review/{step['id']}/undo", data={"undo": step["token"]}, **kwargs
    )


def submit(web, html, operation, *, key=1, hx=False, **values):
    """Use the posted form's revision, line, source and editing context."""
    url = f"/review/{key}/{operation}"
    forms = re.findall(f'<form [^>]*action="{url}".*?</form>', html, re.DOTALL)
    candidates = []
    for markup in forms:
        hidden = dict(re.findall(r'type="hidden" name="(\w+)" value="([^"]*)"', markup))
        if all(
            f'name="{k}"' in markup and hidden.get(k, str(v)) == str(v)
            for k, v in values.items()
        ):
            candidates.append(hidden)
    # Count presets and a typed count can submit the same line and revision.
    assert candidates and all(fields == candidates[0] for fields in candidates)
    fields = candidates[0]
    return web.post(
        url, data=fields | values, headers={"HX-Request": "true"} if hx else {}
    )


def stored_case(work, key):
    log, total = snapshot(work)
    for item in log["case_lines"]:
        item.pop("line_id")  # New allocations are local to each database.
    return (
        log["cases"],
        log["case_lines"],
        log["case_readings"],
        corrections(work, key),
        total,
    )


def check_step(work, web, key, operation, expected="", **fields):
    before = snapshot(work)
    previous = corrections(work, key)
    revision = row(work, key)["revision"]
    # Compare the rendered route with the original Review operation on the same log.
    baseline = replace(work, database=work.database.with_name("before.sqlite3"))
    with connect(work.database) as db, connect(baseline.database) as copy:
        db.backup(copy)
    baseline.change(key, operation, **fields)
    html = web.get(f"/review?case_id={key}").text
    if (
        operation
        in {
            "add",
            "manual",
            "reset",
            "units",
            "remove",
            "modifier_add",
            "modifier_remove",
            "written",
            "remember_phrase",
            "reopen",
        }
        or (operation == "details" and "lesion" in fields)
        or (operation == "variant" and f'action="/review/{key}/variant"' not in html)
    ):
        # Existing individual commands remain compatible with older open pages.
        # The single-form route and its combined Undo are covered in test_review_edit.
        page = web.post(
            f"/review/{key}/{operation}", data=dict(fields, revision=revision)
        )
    else:
        page = submit(web, html, operation, key=key, **fields)
    assert page.is_success
    assert stored_case(work, key) == stored_case(baseline, key)
    assert page.context["undo"] and page.text.count("data-undo") == 1
    assert expected in page.context["undo"]["message"]
    assert snapshot(work) != before
    result = undo(web, page)
    assert result.is_success and result.context["opened"] == key
    assert snapshot(work) == before
    assert row(work, key)["revision"] > revision + 1
    history = corrections(work, key)
    assert history[:-2] == previous and history[-1] == history[-2][::-1]


@pytest.mark.parametrize(
    "text,context,operation,fields",
    [
        ("token", "colon", "screening", {"screening": "other"}),
        ("token", None, "context", {"context": "colon"}),
        ("hazy", "colon", "pick", {"start": 0, "action": "piece"}),
        ("hazy", "colon", "not_procedure", {"start": 0}),
        ("sp emr | snare", "colon", "today", {"start": 0}),
        ("pin", "ercp", "details", {"source": "ercp_stent_place@0", "count": 2}),
        ("pin", "ercp", "details", {"source": "ercp_stent_place@0", "duct": "biliary"}),
        (
            "triangle | token",
            "colon",
            "details",
            {"source": "piece@11", "lesion": "blue"},
        ),
        ("shape", "eus", "variant", {"source": "shape@0", "variant": "limited"}),
        ("timer", "egd", "sedation", {"source": "timer@0", "decision": "team"}),
        ("choice", "egd", "omit", {"source": "choose@0"}),
        ("ERCP | failed cannulation", "ercp", "exam_choice", {"decision": "reduced"}),
        ("ERCP | PD leak", "ercp", "held_defaults", {"decision": "no"}),
        ("token", "colon", "add", {"action": "stamp"}),
        ("token", "colon", "manual", {"code": "Z0006"}),
    ],
)
def test_answers_and_edits(work, web, text, context, operation, fields):
    check_step(work, web, add(work, text, context), operation, **fields)


@pytest.mark.parametrize("operation", ["sp_always", "sp_today", "attempt"])
def test_timing(work, web, operation):
    attempt = operation == "attempt"
    key = add(work, "Colonoscopy | " + ("attempted EMR" if attempt else "sp EMR"))
    source = next(
        a["source"]
        for a in json.loads(row(work, key)["details"])
        if a["action_id"] == "colon_emr"
    )
    check_step(
        work,
        web,
        key,
        operation,
        source=source,
        **({"decision": "yes"} if attempt else {}),
    )


def test_provider_then_minutes(work, web):
    key = add(work, "timer", "egd")
    fields = {"source": "timer@0", "decision": "self"}
    check_step(work, web, key, "sedation", **fields)
    work.change(key, "sedation", **fields)
    check_step(work, web, key, "sedation", minutes="15", **fields)


def test_answers_use_the_option_label_and_never_echo_free_text(work, web):
    key = add(work, "colonoscopy | triangle | token")
    question = web.get("/review").context["cards"][0]["questions"][0]
    check_step(
        work,
        web,
        key,
        "inclusion",
        "Together",
        line_id=question["line"]["line_id"],
        target=question["pair"]["target"],
        decision="same",
    )
    key = add(work, "sweep, no stone", "ercp")
    check_step(
        work,
        web,
        key,
        "sweep",
        "Discard item",
        decision="drop",
        line_id=line(work, key, "ercp_stone_removal")["line_id"],
    )
    key = add(work, "ERCP | failed cannulation", "ercp")
    work.change(key, "exam_choice", decision="reduced")
    check_step(work, web, key, "incomplete", "Extent", extent="violet marker")
    page = web.post(
        f"/review/{key}/incomplete",
        data={"decision": "reduced", "extent": "violet marker"},
    )
    assert "violet" not in page.context["undo"]["message"]


def test_line_edits_and_change_answer(work, web):
    key = add(work, "token")
    work.change(key, "screening", screening="other")
    check_step(work, web, key, "change_answer", index="0")
    check_step(work, web, key, "reset")
    item = line(work, key)["line_id"]
    check_step(work, web, key, "units", line_id=item, units="2")
    check_step(work, web, key, "remove", "Z0002 removed", line_id=item)
    check_step(work, web, key, "modifier_add", line_id=item, modifier="XS")
    work.change(key, "modifier_add", line_id=item, modifier="XS")
    check_step(
        work,
        web,
        key,
        "modifier_remove",
        line_id=line(work, key)["line_id"],
        modifier="XS",
    )


def test_future_choices_restore_related_drafts_and_saved_items(work, web):
    key = add(work, "shape complete", "eus")
    add(work, "shape complete", "eus")
    item = line(work, key, "shape")["line_id"]
    check_step(work, web, key, "looks_right", line_id=item)
    check_step(work, web, key, "always", "Yes, every time", line_id=item)
    key = add(work, "option | north pole")
    add(work, "option | north pole")
    fields = {
        "line_id": line(work, key, "option")["line_id"],
        "code": "Z0002",
        "remember": "yes",
    }
    check_step(work, web, key, "comparison", **fields)
    work.change(key, "comparison", **fields)
    work.change(key, "change_answer", index="0")
    check_step(
        work,
        web,
        key,
        "comparison",
        line_id=line(work, key, "option")["line_id"],
        decision="leave",
        remember="yes",
    )


def test_written_and_phrase(work, web):
    key = add(work, "token | indigo")
    work.change(key, "add", action="stamp")
    check_step(work, web, key, "written", action="stamp", decision="yes")
    work.change(key, "written", action="stamp", decision="yes")
    check_step(work, web, key, "remember_phrase", action="stamp", phrase="indigo")
    page = web.post(
        f"/review/{key}/remember_phrase", data={"action": "stamp", "phrase": "indigo"}
    )
    assert "indigo" not in page.context["undo"]["message"]
    with connect(work.database) as db:
        db.execute("UPDATE personal_aliases SET action_id='piece'")
    assert undo(web, page).is_success
    assert "remembered" not in row(work, key)["review_state"]
    with connect(work.database) as db:
        assert (
            db.execute("SELECT action_id FROM personal_aliases").fetchone()[0]
            == "piece"
        )


def test_hospital_value_replaces_and_restores_a_saved_rule(work, web):
    web.post("/settings/contract", data={"credit_mode": "modifier_adjusted"})
    key = add(work, "token")
    web.post(
        f"/review/{key}/modifier_add",
        data={"line_id": line(work, key)["line_id"], "modifier": "AS"},
    )
    fields = {
        "line_id": line(work, key)["line_id"],
        "work_rvu": "0.875",
        "remember": "on",
    }
    check_step(work, web, key, "hospital_value", **fields)
    with connect(work.database) as db:
        db.execute(
            "INSERT INTO hospital_values(code,modifier,work_rvu) VALUES('Z0002','AS','1.25')"
        )
    check_step(work, web, key, "hospital_value", **fields)


@pytest.mark.parametrize(
    "decision", ["first", "second", "neither", "yes", "edit", "skip"]
)
def test_reading_and_spot_check(work, web, decision):
    if decision in {"first", "second", "neither"}:
        key = add(work, "token")
        deliver(work, key, "combine")
        check_step(work, web, key, "reader_choice", decision=decision)
    else:
        key = add(work)
        while not labels.sample(key, "audit"):
            key = add(work)
        deliver(work, key, "colon_diagnostic")
        check_step(work, web, key, "reader_audit", decision=decision)


def test_set_aside_is_directly_editable_and_start_over_is_in_edit(work, web):
    key = add(work)
    check_step(work, web, key, "later", "Set aside", reason="violet marker")
    parked = web.post(f"/review/{key}/later", data={"reason": "violet marker"})
    assert "violet" not in parked.context["undo"]["message"]
    assert (
        ">Resume</button>" not in parked.text
        and "Reset to suggestion" not in parked.text
    )
    assert (
        "Start over" in parked.text.split('<form class="editor"')[1].split("</form>")[0]
    )
    for operation, fields in [
        ("resume", {}),
        ("screening", {"screening": "other"}),
        ("units", {"line_id": line(work, key)["line_id"], "units": 2}),
        ("confirm", {}),
    ]:
        before = snapshot(work)
        page = web.post(f"/review/{key}/{operation}", data=fields)
        assert page.is_success
        assert row(work, key)["status"] == (
            "confirmed" if operation == "confirm" else "draft"
        )
        assert not row(work, key)["later_reason"]
        assert undo(web, page).is_success
        assert snapshot(work) == before


def test_three_steps_persist_across_navigation_and_open_the_right_case(work, web):
    add(work)
    key = add(work)
    states = []
    url = f"/review/{key}/"
    for op, fields, message in [
        (
            "units",
            {"line_id": line(work, key)["line_id"], "units": 2},
            "Z0001 count changed to 2",
        ),
        ("confirm", {}, "Colonoscopy confirmed, +2.00 wRVU"),
        ("reopen", {}, "Taken out of your total until you confirm it again"),
    ]:
        states.append(snapshot(work))
        page = web.post(url + op, data=fields)
        assert page.is_success and message in page.context["undo"]["message"]
    web.get("/month")
    page = web.get("/review")
    for before in reversed(states):
        page = undo(web, page)
        assert page.is_success and page.context["opened"] == key
        assert re.search(
            rf'id="case-{key}".*?name="open-case" open', page.text, re.DOTALL
        )
        assert snapshot(work) == before
    assert not page.context["undo"] and len(corrections(work, key)) == 6


def test_old_release_and_credit_mode_survive_reopen(work, web):
    key = add(work)
    work.change(key, "confirm")
    with connect(work.database) as db:
        db.execute("UPDATE cases SET release='OLD',credit_mode='modifier_adjusted'")
        db.execute("UPDATE case_lines SET release='OLD'")
    check_step(work, web, key, "reopen")


def test_group_skips_deleted_case_and_restores_every_survivor(work, web):
    keys = [add(work) for _ in range(4)]
    before, month = snapshot(work)
    page = web.post("/review/1/confirm_clear", data={"expected": len(keys)})
    assert "4 cases confirmed" in page.context["undo"]["message"]
    web.post("/review/1/reopen")
    page = web.post("/review/1/delete", data=confirm_fields(web, 1))
    assert "3 cases confirmed" in page.context["undo"]["message"]
    page = undo(web, page)
    assert page.context["opened"] in keys[1:]
    after, total = snapshot(work)
    for table in ("cases", "case_lines", "case_readings", "feedback_receipts"):
        before[table] = [r for r in before[table] if r["case_id"] != 1]
    before["app_settings"].append({"name": "next_case_id", "value": "2"})
    assert (before, month) == (after, total)
    assert all(len(corrections(work, k)) == 2 for k in keys[1:])
    assert not page.context["undo"]


def test_medicare_refresh_refuses_older_steps_only_for_affected_case(work, web):
    other, key = add(work), add(work)
    web.post(f"/review/{other}/confirm")
    web.post(f"/review/{key}/later", data={"reason": "later"})
    page = web.post(f"/review/{key}/resume")
    with connect(work.database) as db:
        work.refresh_references(db)
    before = snapshot(work)
    result = undo(web, page)
    assert result.status_code == 409 and "changed" in result.text
    assert snapshot(work) == before
    assert result.context["undo"]["id"] == other
    assert undo(web, result).is_success


def test_two_windows_stale_button_and_atomic_group_conflict(work, web):
    a, b = add(work), add(work)
    old = web.post(f"/review/{a}/later", data={"reason": "later"})
    web.post(f"/review/{a}/resume")
    group = web.post(f"/review/{a}/confirm_clear", data={"expected": 2})
    assert undo(web, old).status_code == 409
    assert web.get("/review").context["undo"] == group.context["undo"]
    with TestClient(create_app(work.database, root=work.database.parent)) as other:
        assert other.post(f"/review/{b}/reopen").is_success
    before = snapshot(work)
    history = corrections(work, a)
    conflict = undo(web, group, headers={"HX-Request": "true"})
    assert 'role="alert"' in conflict.text and "changed" in conflict.text
    assert snapshot(work) == before and corrections(work, a) == history


def test_late_double_check_is_kept_across_multiple_undos(work, web):
    key = add(work)
    web.post(f"/review/{key}/later", data={"reason": "later"})
    page = web.post(
        f"/review/{key}/units", data={"line_id": line(work, key)["line_id"], "units": 2}
    )
    deliver(work, key, "stamp")
    late = row(work, key)
    for status in ("review_later", "draft"):
        page = undo(web, page)
        assert page.is_success
        saved = row(work, key)
        assert saved["status"] == status and line(work, key)["units"] == 1
        assert saved["second_reading"] == late["second_reading"]
        assert saved["model_version"] == late["model_version"]
        assert (
            labels.DISAGREE in json.loads(saved["reasons"])
            and saved["flag_level"] == "needs"
        )
        assert saved["reader_state"] == "disagreed"


def test_independent_saves_survive_undo(work, web):
    key = add(work)
    page = web.post(f"/review/{key}/later", data={"reason": "later"})
    web.post(f"/review/{key}/note", data={"note": "indigo"})
    web.post(
        f"/review/{key}/complexity",
        data={"duration_minutes": 42, "complex": "on", "complex_reason": "blue"},
    )
    assert web.get("/review").context["undo"] == page.context["undo"]
    assert undo(web, page).is_success
    saved = row(work, key)
    assert (
        saved["note"],
        saved["duration_minutes"],
        saved["complex"],
        saved["complex_reason"],
    ) == ("indigo", 42, 1, "blue")


def test_failed_restore_rolls_back_case_saved_choice_and_history(work):
    key = add(work, "shape complete", "eus")
    work.change(key, "always", line_id=line(work, key, "shape")["line_id"])
    before = snapshot(work)
    history = corrections(work, key)
    with connect(work.database) as db:
        db.execute(
            "CREATE TRIGGER fail BEFORE INSERT ON corrections BEGIN SELECT RAISE(ABORT,'blocked'); END"
        )
    with pytest.raises(sqlite3.IntegrityError):
        work.undo(work.last_step.token)
    assert snapshot(work) == before and history == corrections(work, key)
    with connect(work.database) as db:
        db.execute("DROP TRIGGER fail")
    work.undo(work.last_step.token)
    assert not snapshot(work)[0]["reviewed_rows"]


def test_only_fifty_steps_and_nothing_after_restart(work, web):
    key = add(work)
    for i in range(51):
        work.change(key, "later", reason=f"reason {i}")
    for _ in range(50):
        work.undo(work.last_step.token)
    assert work.last_step is None and row(work, key)["later_reason"] == "reason 0"
    web.post(f"/review/{key}/resume")
    with TestClient(create_app(work.database, root=work.database.parent)) as restarted:
        assert not restarted.get("/review").context["undo"]


def test_matching_undo_emits_one_status_and_opens_case_without_script(work, web):
    key = add(work)
    page = web.post(f"/review/{key}/confirm", headers={"HX-Request": "true"})
    assert page.text.count("data-undo") == 1
    assert 'aria-keyshortcuts="Z"' in page.text
    assert '<form class="undo" method="post"' in page.text
    assert 'id="undo-status" role="status"' in web.get("/review").text
    assert (
        'id="undo-status"'
        not in web.get("/review", headers={"HX-Request": "true"}).text
    )
    result = undo(web, page, follow_redirects=False)
    assert result.status_code == 303 and result.headers["location"].endswith(
        f"#case-{key}"
    )


def test_stale_window_does_not_undo_a_new_action_on_the_same_card(work, web):
    key = add(work)
    old = web.post(f"/review/{key}/later", data={"reason": "later"})
    newer = web.post(f"/review/{key}/resume")
    page = undo(web, old)
    assert page.status_code == 409 and "changed" in page.text
    assert page.context["undo"] == newer.context["undo"]
    assert not undo(web, page).context["undo"]
    assert undo(web, newer).status_code == 409


def test_new_step_cannot_hide_a_refresh_even_if_an_ai_result_arrives(work, web):
    key = add(work)
    web.post(f"/review/{key}/later", data={"reason": "later"})
    with connect(work.database) as db:
        work.refresh_references(db)
    page = web.post(f"/review/{key}/resume")
    deliver(work, key, "stamp")
    page = undo(web, page)
    assert page.is_success and row(work, key)["status"] == "review_later"
    conflict = undo(web, page)
    assert conflict.status_code == 409 and not conflict.context["undo"]


@pytest.mark.parametrize("empty", [True, False])
def test_start_over_then_add_unrelated_case_preserves_both(work, web, empty):
    if empty:
        key = add(work, "token", None)
        web.post(f"/review/{key}/context", data={"context": "colon"})
    else:
        key = add(work)
        web.post(f"/review/{key}/manual", data={"code": "Z0006"})
    before = snapshot(work)[0]["case_lines"]
    page = web.post(f"/review/{key}/reset")
    other = add(work)
    unrelated = line(work, other)
    result = undo(web, page)
    assert result.is_success and line(work, other) == unrelated
    assert [r for r in snapshot(work)[0]["case_lines"] if r["case_id"] == key] == before
    assert undo(web, result).is_success


def test_undo_nonconfirmation_does_not_log_confirmation_undone(work):
    from unittest.mock import Mock

    key = add(work)
    work.change(key, "later", reason="later")
    work.usage_log = Mock()
    work.undo(work.last_step.token)
    work.usage_log.case.assert_not_called()


def test_recalculation_invalidates_confirmation_even_with_the_same_release(work, web):
    from giwrvu.recalculation import apply_case

    key = add(work)
    page = web.post(f"/review/{key}/confirm")
    with connect(work.database) as db:
        case = db.execute("SELECT * FROM cases WHERE case_id=?", (key,)).fetchone()
        apply_case(db, case, case["release"])
    before = snapshot(work)
    conflict = undo(web, page)
    assert conflict.status_code == 409 and "changed" in conflict.text
    assert not conflict.context["undo"] and snapshot(work) == before


def test_undo_across_sessions_skips_deleted_steps(work, web):
    first = add(work)
    one = web.post(f"/review/{first}/later", data={"reason": "later"})

    web.post("/add", data={**form("colonoscopy"), "service_date": "2099-02-01"})
    web.post("/review/2/later", data={"reason": "later"})
    removed = work.deletion(2)
    work.delete(2, removed["revision"], removed["confirmation"])
    assert web.get("/review").context["undo"] == one.context["undo"]
    web.post("/add", data={**form("colonoscopy"), "service_date": "2099-02-01"})
    newest = web.get("/review")
    assert newest.context["month"] == "2099-02"
    result = undo(web, newest)
    assert result.context["month"] == "2099-01" and result.context["opened"] == first
