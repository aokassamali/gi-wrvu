"""The Review inventory in docs/notes/M12.md, including ordinary form posts."""

import csv
import json
import re

import pytest
from fastapi.testclient import TestClient
from test_reader_labels import add
from test_reader_labels import work as review_log
from test_review import line
from test_review_undo import snapshot, submit, undo
from test_review_undo import web as review_web
from test_web import SAMPLE, project  # noqa: F401

from giwrvu.catalog import load_catalog
from giwrvu.demo import demo_settings, seed
from giwrvu.intake import connect, intake
from giwrvu.refdata.fee_schedule import load_fee_schedule
from giwrvu.review import Review
from giwrvu.settings import PROJECT_ROOT
from giwrvu.web.app import create_app
from giwrvu.web.guide import Guide
from giwrvu.web.wording import MODIFIER_NAMES

work = review_log
web = review_web


def sections(page, key=1):
    body = page.text.split(f'id="case-{key}"', 1)[1].split('class="case-actions"', 1)[0]
    return re.split(
        r'(?=<(?:div|form) class="(?:line(?: omitted)?|editor)")', body, maxsplit=1
    )


def test_every_short_modifier_name_has_a_guide_entry():
    guide = Guide(PROJECT_ROOT / "catalog/learn.csv")
    assert list(MODIFIER_NAMES) == ["59", "XS", "52", "53", "22"]
    for code in MODIFIER_NAMES:
        assert guide.modifiers[code] in guide.titles.values()


@pytest.mark.parametrize("mode", ["full", "modifier_adjusted"])
@pytest.mark.parametrize("mod", ["59", "XS", "52", "53", "22", "Q7"])
def test_modifier_changes_and_undo(work, web, mode, mod):
    prices = work.database.parent / "sample/fee_schedule.csv"
    with prices.open("a") as f:
        f.write("SAMPLE,Z0001,53,SYN,0.50,0.10,0.05,0.01,,2,,,0\n")
    load_fee_schedule(prices, work.database, "SAMPLE")
    web.post("/settings/contract", data={"credit_mode": mode})
    add(work)
    before = snapshot(work)
    _, edit = sections(web.get("/review"))
    assert edit.count(">Modifier</summary>") == 1
    assert "Another modifier" in edit
    number = line(work, 1)["line_id"]
    for code, label in MODIFIER_NAMES.items():
        assert f'name="add_{number}_{code}"> {code} · {label}' in edit
    assert not re.search(r'name="add_\d+_(26|PT|33|51)"', edit)
    field = {f"other_{number}": mod} if mod == "Q7" else {f"add_{number}_{mod}": "on"}
    page = edit_case(web, hx=True, **field)
    assert page.is_success
    card, edit = sections(page)
    assert "Entered during review" in edit
    assert "This edit differs" not in card and "Check the added separate" not in card
    hospital = mod == "52" and mode == "modifier_adjusted"
    assert page.context["cards"][0]["group"] == ("needs" if hospital else "check")
    if hospital:
        assert "How many wRVUs does your hospital give for Z0001-52?" in card
    elif mod == "53":
        assert "0.50 wRVU" in page.text
    else:
        assert "1.00 wRVU" in page.text
    remove = f"drop_{line(work, 1)['line_id']}_{mod}"
    assert f'name="{remove}"' in edit
    after = snapshot(work)
    removed = edit_case(web, **{remove: "on"})
    assert removed.is_success and "1.00 wRVU" in removed.text
    assert "drop_" not in sections(removed)[1]
    restored = undo(web, removed)
    assert snapshot(work) == after and remove in sections(restored)[1]
    again = undo(web, restored, headers={"HX-Request": "true"})
    assert again.is_success and snapshot(work) == before


def test_add_search_without_scripts_and_manual_code(work, web):
    add(work)
    before = snapshot(work)
    _, edit = sections(web.get("/review"))
    assert edit.count('name="query"') == 1 and '/manual"' not in edit
    results = edit_case(web, intent="add", query="double tok")
    assert "double" not in str(results.url)
    assert 'name="action" value="stamp"' in sections(results)[1]
    staged = edit_case(web, intent="", action="stamp")
    assert 'name="addition" value="action:stamp"' in staged.text
    assert snapshot(work) == before and not staged.context["undo"]
    page = edit_case(web, addition="action:stamp")
    assert "Written in the note?" in sections(page)[1]
    assert undo(web, page).is_success and snapshot(work) == before
    page = edit_case(web, query="z0006")
    assert line(work, 1, "manual")["code"] == "Z0006"
    assert undo(web, page).is_success and snapshot(work) == before


def test_combined_units_and_remove_are_staged_together(work, web):
    add(work, "triangle | token")
    work.change(
        1,
        "inclusion",
        line_id=line(work, 1)["line_id"],
        target="piece@11",
        decision="different",
    )
    before = snapshot(work)
    first, second = [
        item["line_id"]
        for item in web.get("/review").context["cards"][0]["lines"]
        if not item["dropped"]
    ]
    fields = {f"units_{first}": "3"}
    staged = edit_case(web, intent=f"remove_{second}", **fields)
    assert f'name="remove_{second}" value="yes"' in staged.text
    assert f'name="units_{first}" min="1" required value="3"' in staged.text
    assert snapshot(work) == before and not staged.context["undo"]
    saved = edit_case(web, hx=True, **fields, **{f"remove_{second}": "yes"})
    assert line(work, 1, "combine")["units"] == 3
    assert [
        item["action_id"]
        for item in saved.context["cards"][0]["lines"]
        if not item["dropped"]
    ] == ["combine"]
    assert undo(web, saved).is_success and snapshot(work) == before


@pytest.mark.parametrize(
    "operation,fields,text,context",
    [
        ("variant", {"variant": "limited"}, "shape", "eus"),
        ("screening", {"screening": "other"}, "token", "colon"),
        ("comparison", {"code": "Z0002"}, "option | north pole", "colon"),
        ("details", {"duct": "biliary"}, "pin", "ercp"),
    ],
)
def test_change_reveals_one_choice_in_place(
    work, web, operation, fields, text, context
):
    add(work, text, context)
    card, edit = sections(web.get("/review"))
    if operation == "variant":
        assert "/variant" not in card
    else:
        assert f'action="/review/1/{operation}"' not in edit
    if operation == "variant":
        saved = edit_case(
            web, **{f"variant_{line(work, 1)['line_id']}": fields["variant"]}
        )
    else:
        saved = submit(web, card + edit, operation, **fields)
    card, edit = sections(saved)
    assert 'class="answer-row"' in card
    assert f'action="/review/1/{operation}"' not in edit
    if operation != "details":
        assert f'action="/review/1/{operation}"' not in card
    if operation == "screening":
        assert "From your answer" in edit and "Screening · Other payer" in edit
    before = snapshot(work)
    changed = submit(web, card, "change_answer", index="0")
    card, edit = sections(changed)
    assert f'action="/review/1/{operation}"' in card
    assert f'action="/review/1/{operation}"' not in edit
    assert re.search(
        r'(?:<details class="look"[^>]* open>|<div class="ask">).*?name="'
        + next(iter(fields))
        + '"',
        card,
        re.DOTALL,
    )
    assert undo(web, changed).is_success and snapshot(work) == before


def test_unlisted_and_plain_notice(work, web):
    add(work, "option | north pole")
    card, edit = sections(web.get("/review"))
    first = edit.split('class="edit-line"')[1]
    assert "Unlisted codes take no modifiers" in first
    assert "/modifier_" not in first
    assert "data-edit" not in card
    assert "/always" in card and "/looks_right" in card


def check_locations(page):
    for case in page.context["cards"]:
        card, edit = sections(page, case["id"])
        active = [l for l in case["lines"] if not l["dropped"]]
        assert edit.count('name="query"') == 1
        lines, box = edit.split('<form class="editor"')
        assert 'class="edit-line"' not in lines and 'name="query"' not in lines
        assert "<form" not in box.split("</form>")[0]
        rendered = re.split(r'<div class="line(?: omitted)?" ', lines)[1:]
        expected = sorted(case["lines"], key=lambda line: line["fold"])
        for row, markup in zip(expected, rendered, strict=True):
            assert f'data-lines="{row["line_id"]}"' in markup
            assert markup.count('class="code-number"') == 1
            assert (f'name="units_{row["line_id"]}"' in box) == (not row["dropped"])
            assert (f'value="remove_{row["line_id"]}"' in box) == (not row["dropped"])
        assert edit.count('type="number" name="units_') == len(active)
        assert edit.count(">Modifier</summary>") == sum(
            not l["unlisted"] for l in active
        )
        assert card.count('class="answer-row"') == len(case["answers"])
        assert 'name="units"' not in card and "/modifier_" not in card
        assert "This edit differs from the rule suggestion" not in card
        assert "Check the added separate service modifier" not in card
        paths = {
            tuple(path) for answer in case["answers"] for path, *_ in answer["changes"]
        }
        assert (
            sum(
                (card + edit).count(f'data-prompt="{name}"')
                for name in ("screening", "payer")
            )
            + int(("screening",) in paths)
            <= 1
        )
        assert (card + edit).count('data-prompt="risk"') + int(
            ("risk",) in paths and bool(case["risk"])
        ) <= 1
        for field in ("duct", "site", "lesion"):
            sources = [p[1] for p in paths if p[0] == "attributes" and p[-1] == field]
            for form in re.findall(
                r'action="/review/\d+/details".*?</form>', card + edit, re.DOTALL
            ):
                if f'name="{field}"' in form:
                    sources.append(re.search(r'name="source" value="([^"]+)"', form)[1])
            assert len(sources) == len(set(sources))
        variants = re.findall(
            r'action="/review/\d+/variant".*?name="source" value="([^"]+)"',
            card + edit,
            re.DOTALL,
        )
        variants.extend(p[1] for p in paths if p[0] == "variants")
        variants.extend(
            l["source"]
            for l in case["lines"]
            if f'name="variant_{l["line_id"]}"' in box
        )
        assert len(variants) == len(set(variants))
        for item in active:
            if item["variant_options"] and item["attribute"] != "risk":
                assert item["source"] in variants


@pytest.mark.parametrize("demo", [False, True])
def test_one_place_across_sample_and_demo_states(work, demo):
    root = work.database.parent
    if demo:
        root = PROJECT_ROOT
        db = work.database.with_name("practice.db")
        seed(db, synthetic_only=True)
        work = Review(db, load_catalog(root / "catalog"), demo_settings(root, db)[1])
    else:
        with (SAMPLE / "catalog/aliases.csv").open() as f:
            for row in csv.DictReader(f):
                add(
                    work,
                    row["pattern"],
                    row["context"] if row["context"] != "any" else "colon",
                )
    with TestClient(create_app(work.database, root=root)) as browser:
        page = browser.get("/review")
        check_locations(page)
        for case in page.context["cards"]:
            key = case["id"]
            for item in case["questions"] + case["notices"]:
                if item["kind"] == "gap":
                    work.change(key, "not_procedure", start=item["part"]["start"])
                    break
                if item["kind"] in {"count", "duct"}:
                    value = "biliary" if item["kind"] == "duct" else "2"
                    work.change(
                        key,
                        "details",
                        source=item["line"]["source"],
                        **{item["kind"]: value},
                    )
                    break
                if item["kind"] == "missing":
                    work.change(key, "omit", source=item["action"]["source"])
                    break
                if item["kind"] == "sweep":
                    work.change(
                        key, "sweep", line_id=item["line"]["line_id"], decision="keep"
                    )
                    break
                if item["kind"] == "screening":
                    work.change(key, "screening", screening="other")
                    break
                if item["kind"] == "inclusion":
                    work.change(
                        key,
                        "inclusion",
                        line_id=item["line"]["line_id"],
                        target=item["pair"]["target"],
                        decision="same",
                    )
                    break
            else:
                if case.get("edit_screening"):
                    work.change(key, "screening", screening="other")
                elif choice := next(
                    (
                        l
                        for l in case["lines"]
                        if l["variant_options"] and not l["dropped"]
                    ),
                    None,
                ):
                    work.change(
                        key,
                        "variant",
                        source=choice["source"],
                        variant=next(iter(choice["variant_options"])),
                    )
        page = browser.get("/review")
        check_locations(page)
        for case in page.context["cards"]:
            work.change(case["id"], "later", reason="check")
        page = browser.get("/review")
        check_locations(page)
        for case in page.context["cards"]:
            if item := next((l for l in case["lines"] if not l["dropped"]), None):
                work.change(case["id"], "units", line_id=item["line_id"], units="2")
            else:
                work.change(case["id"], "manual", code="Z0001")
        check_locations(browser.get("/review"))


def test_start_over_requires_save_and_undo_restores_answers(work, web):
    add(work, "token")
    work.change(1, "screening", screening="none")
    work.change(1, "units", line_id=line(work, 1)["line_id"], units="2")
    before = snapshot(work)
    staged = edit_case(web, intent="reset")
    assert 'name="reset" value="yes"' in staged.text
    assert not staged.context["undo"] and snapshot(work) == before
    assert (
        edit_case(web, intent="cancel", reset="yes").is_success
        and snapshot(work) == before
    )
    saved = edit_case(web, reset="yes")
    assert line(work, 1)["units"] == 1 and not saved.context["cards"][0]["answers"]
    assert undo(web, saved).is_success and snapshot(work) == before


def test_sources_follow_the_answer_and_modifier_override(work, web):
    add(work, "pin", "ercp")
    work.change(1, "details", source="ercp_stent_place@0", count=2)
    work.change(1, "details", source="ercp_stent_place@0", duct="biliary")
    _, editor = sections(web.get("/review"))
    assert "From your answer · Count · 2" in editor
    assert "From the code" in editor
    before = snapshot(work)
    number = next(
        l["line_id"]
        for l in web.get("/review").context["cards"][0]["lines"]
        if "59" in l["modifiers"]
    )
    removed = edit_case(web, **{f"drop_{number}_59": "on"})
    assert "From your answer · Count · 2" not in sections(removed)[1]
    assert undo(web, removed).is_success and snapshot(work) == before

    key = add(work, "ERCP | failed cannulation", "ercp")
    work.change(key, "exam_choice", decision="reduced")
    work.change(key, "incomplete", extent="blue")
    _, editor = sections(web.get("/review"), key)
    assert "From your answer · Exam · reduced" in editor


def test_screening_follows_the_counted_line_and_risk_has_its_own_answer(work):
    with (work.database.parent / "catalog/actions.csv").open("a") as f:
        for name, code in [("average", "Z0006"), ("high", "Z0007")]:
            f.write(
                f"colon_screening_medicare,colon,Plan {name},risk,{name},{code},,one,,check:payer,sheet,test,,\n"
            )
    work.catalog = load_catalog(work.database.parent / "catalog")
    add(work, "colonoscopy | token")
    add(work)
    with TestClient(create_app(work.database, root=work.database.parent)) as client:
        page = client.get("/review")
        assert "Change screening" in sections(page)[1]
        page = edit_case(client, 2, screening="medicare")
        card, edit = sections(page, 2)
        assert 'name="risk"' in card and "/screening" not in edit
        before = snapshot(work)
        page = submit(client, card, "screening", key=2, risk="high")
        card, edit = sections(page, 2)
        assert "Risk · high" in card and 'name="risk"' not in card + edit
        assert undo(client, page).is_success and snapshot(work) == before


def test_demo_notices_and_the_four_code_editor(tmp_path):
    db = tmp_path / "demo.db"
    seed(db, synthetic_only=True)
    # Exercise these regressions independently of the demo inventory.
    fixture = PROJECT_ROOT / "tests/golden/golden_cases.json"
    cases = json.loads(fixture.read_text())["cases"]
    catalog = load_catalog()
    _, settings = demo_settings(PROJECT_ROOT, db)

    def insert(example):
        return intake(
            example["text"],
            1,
            "2099-01-12",
            example["context"],
            database=db,
            catalog=catalog,
            settings=settings,
        ).case_ids[0]

    key, diagnosis = insert(cases[8]), insert(cases[4])
    with TestClient(create_app(db)) as client:
        page = client.get("/review")
        card, editor = sections(page, key)
        assert "We added 59" in card and 'name="flag" value="separate_service"' in card
        assert 'data-question="check:separate_service"' not in card
        assert 'data-question="check:unreviewed"' not in card
        assert 'name="flag" value="unreviewed"' in card and "Yes, every time" in card
        assert 'data-question="duct"' in card and "data-edit" not in card
        assert editor.count(">Modifier</summary>") == 4
        assert editor.count('type="number" name="units_') == 4
        assert "/guide#entry-26-" in editor
        assert card.count('class="link">Looks right</button>') == 2
        assert 'class="link">Yes, every time</button>' in card
        assert editor.count('class="line-action"') == 4
        assert editor.count('class="danger line-action"') == 4
        assert 'class="included" data-editable' not in editor
        assert 'class="included" open' not in editor
        assert "22 · unusually complex" in editor
        assert "From your words" in editor and "From the code" in editor
        assert "data-edit>Add a procedure" in sections(page, diagnosis)[0]


@pytest.mark.parametrize("detail", ["site", "lesion"])
def test_details_follow_even_an_included_line(work, detail):
    catalog = work.database.parent / "catalog"
    actions = catalog / "actions.csv"
    actions.write_text(
        actions.read_text().replace("piece@same_lesion", f"piece@same_{detail}")
    )
    work.catalog = load_catalog(catalog)
    add(work, "triangle | token")
    with TestClient(create_app(work.database, root=work.database.parent)) as client:
        _, edit = sections(client.get("/review"))
        folded = next(
            item["line_id"]
            for item in client.get("/review").context["cards"][0]["lines"]
            if item["dropped"]
        )
        field = f"{detail}_{folded}"
        assert f'name="{field}"' in edit and f'name="units_{folded}"' not in edit
        before = snapshot(work)
        saved = edit_case(client, **{field: "blue"})
        card, edit = sections(saved)
        new_id = next(
            item["line_id"]
            for item in saved.context["cards"][0]["lines"]
            if item["action_id"] == "piece"
        )
        assert f'name="{detail}_{new_id}"' not in edit
        after = snapshot(work)
        reopened = submit(client, card, "change_answer", index="0")
        card, edit = sections(reopened)
        assert f'name="{detail}"' in card
        restored = undo(client, reopened)
        assert snapshot(work) == after and not restored.context["cards"][0]["editing"]
        original = undo(client, restored)
        assert original.is_success and snapshot(work) == before
        assert f'name="{field}"' in sections(original)[1]


def test_written_choice_on_an_included_procedure(work, web):
    add(work, "triangle")
    work.change(1, "add", action="extra")
    before = snapshot(work)
    included = next(
        item["line_id"]
        for item in web.get("/review").context["cards"][0]["lines"]
        if item["dropped"]
    )
    _, edit = sections(web.get("/review"))
    assert 'name="written_extra"' in edit and f'name="units_{included}"' not in edit
    saved = edit_case(web, written_extra="yes")
    assert 'value="yes" selected' in sections(saved)[1]
    assert undo(web, saved).is_success and snapshot(work) == before


def test_typed_unlisted_code_has_no_modifier(work, web):
    add(work)
    original = snapshot(work)
    page = edit_case(web, query="Z0010")
    _, edit = sections(page)
    added = edit.split('class="edit-line"')[-1]
    assert "Unlisted codes take no modifiers" in added and "/modifier_" not in added
    assert undo(web, page).is_success and snapshot(work) == original


def test_saved_hospital_value_reports_the_new_whole_case_total(work, web):
    web.post("/settings/contract", data={"credit_mode": "modifier_adjusted"})
    add(work)
    work.change(1, "manual", code="Z0006")
    with connect(work.database) as db:
        db.execute(
            "INSERT INTO hospital_values(code,modifier,work_rvu) VALUES('Z0001','52','1.375')"
        )
    before = snapshot(work)
    page = web.get("/review")
    original = page.context["cards"][0]["total"]
    changed = edit_case(web, **{f"add_{line(work, 1)['line_id']}_52": "on"})
    total = changed.context["cards"][0]["total"]
    assert original != total and total in changed.text
    assert "Hospital value · 1.375 wRVUs per unit" in changed.text
    assert all(
        item["kind"] != "hospital_value"
        for item in changed.context["cards"][0]["questions"]
    )
    assert undo(web, changed).is_success and snapshot(work) == before


@pytest.mark.parametrize("hx", [False, True])
def test_modifier_on_second_line_stays_local(work, web, hx):
    add(work, "triangle | token")
    work.change(
        1,
        "inclusion",
        line_id=line(work, 1)["line_id"],
        target="piece@11",
        decision="different",
    )
    before = snapshot(work)
    number = line(work, 1, "piece")["line_id"]
    saved = edit_case(web, hx=hx, **{f"add_{number}_22": "on"})
    assert "22" in line(work, 1, "piece")["modifiers"]
    assert "22" not in line(work, 1, "combine")["modifiers"]
    assert undo(web, saved).is_success and snapshot(work) == before


def edit_case(web, key=1, *, hx=False, **changes):
    page = web.get(f"/review?case_id={key}&move=edit")
    case = next(c for c in page.context["cards"] if c["id"] == key)
    fields = {
        "revision": case["revision"],
        "text": case["raw"],
        "site_id": page.context["selected"]["site_id"],
        "service_date": page.context["selected"]["service_date"],
        "intent": "save",
        **{
            f"units_{l['line_id']}": l["units"]
            for l in case["lines"]
            if not l["dropped"]
        },
    }
    return web.post(
        f"/review/{key}/edit",
        data=fields | changes,
        headers={"HX-Request": "true"} if hx else {},
    )


@pytest.mark.parametrize("hx", [False, True])
def test_confirmed_edit_open_cancel_noop_and_one_undo(work, web, hx):
    from test_review_undo import corrections

    key = add(work)
    work.change(key, "confirm")
    before = snapshot(work)
    history = corrections(work, key)
    page = web.get(f"/review?case_id={key}&move=edit")
    assert page.context["cards"][0]["editing"]
    form = sections(page)[1].split('<form class="editor"')[1].split("</form>")[0]
    assert all(
        word in form
        for word in (
            "Date",
            "Site",
            "What you did",
            "Count",
            "Remove",
            "Modifier",
            "Add a procedure",
            "Start over",
            "Cancel",
            "Save",
            "How GI Log read it",
            "replaces",
            "out of your total",
        )
    )
    assert "<form" not in form
    number = line(work, key)["line_id"]
    edits = {f"units_{number}": "2", f"other_{number}": "22", "addition": "code:Z0006"}
    for result in (
        edit_case(web, hx=hx, intent="cancel", **edits),
        edit_case(web, hx=hx),
    ):
        assert result.is_success and result.context["opened"] == key
        assert not result.context["undo"] and snapshot(work) == before
        assert corrections(work, key) == history
    saved = edit_case(web, hx=hx, **edits)
    assert saved.is_success and "0.00 wRVU confirmed this month" in saved.text
    assert saved.context["cards"][0]["status"] == "draft"
    assert "until you confirm" in saved.context["undo"]["message"]
    assert len(corrections(work, key)) == len(history) + 1
    assert line(work, key)["units"] == 2 and "22" in line(work, key)["modifiers"]
    assert line(work, key, "manual")["code"] == "Z0006"
    restored = undo(web, saved)
    assert snapshot(work) == before and not restored.context["undo"]
    assert "1.00 wRVU confirmed this month" in restored.text


def test_editor_rejects_stale_or_invalid_changes_atomically(work, web):
    key = add(work)
    before = snapshot(work)
    for values in (
        {"revision": -1},
        {"site_id": 99},
        {"service_date": "2099-02-30"},
        {"text": "  "},
        {"text": "one\ntwo"},
        {"other_1": "!"},
        {"units_1": "0"},
    ):
        page = edit_case(web, **({"service_date": "2099-02-10"} | values))
        assert page.status_code == 409 and not page.context["undo"]
        assert snapshot(work) == before
    assert key == 1


def test_changed_words_refresh_readings_answers_and_shared_version(work, web):
    import json
    from types import SimpleNamespace

    from test_reader_labels import deliver, row
    from test_review_undo import corrections

    from giwrvu.desktop.sharing import Sharing

    key = add(work, "token")
    work.change(key, "screening", screening="none")
    deliver(work, key, "combine")
    work.change(key, "reader_choice", decision="first")
    work.change(key, "confirm")
    work.note(key, "blue")
    work.complexity(key, "45", True, "violet")
    sharing = Sharing(SimpleNamespace(db=work.database, home=work.database.parent))
    (old,) = sharing.pending().rows
    with connect(work.database) as db:
        db.execute("UPDATE feedback_receipts SET sent_version=?", (old["version"],))
    before = snapshot(work)
    saved = edit_case(web, text="colonoscopy", units_1="3")
    r = row(work, key)
    assert r["raw_text"] == "colonoscopy" and r["status"] == "draft"
    assert (
        r["note"] == "blue"
        and r["complex_reason"] == "violet"
        and r["duration_minutes"] == 45
    )
    assert not json.loads(r["review_state"]).get("answers")
    assert json.loads(r["first_reading"])["Done"] == ["colon_diagnostic"]
    assert not r["second_reading"] and not r["model_version"] and not r["audit"]
    assert not sharing.pending().rows
    a, b = map(json.loads, corrections(work, key)[-1])
    assert a["raw_text"] == "token" and b["raw_text"] == "colonoscopy"
    assert undo(web, saved).is_success and snapshot(work) == before
    edit_case(web, text="colonoscopy")
    assert web.post(f"/review/{key}/confirm").is_success
    (new,) = sharing.pending().rows
    assert old["case"] == new["case"] and old["version"] != new["version"]
    assert new["text"] == "colonoscopy"


def test_new_words_require_exact_identifier_acknowledgement(work, web):
    from test_reader_labels import row

    key = add(work)
    before = snapshot(work)
    warning = edit_case(web, text="token 12345678")
    assert "Nothing has been saved" in warning.text and "12345678" not in str(
        warning.url
    )
    token = re.search(r'name="accepted" value="([^"]+)"', warning.text)[1]
    changed = edit_case(web, text="token 12345679", accepted=token)
    assert "Nothing has been saved" in changed.text and snapshot(work) == before
    assert edit_case(web, text="token 12345678", accepted=token).is_success
    assert row(work, key)["raw_text"] == "token 12345678"


@pytest.mark.parametrize(
    "extra_release", [False, True], ids=["contract-only", "multiple"]
)
@pytest.mark.parametrize(
    "start,end,alternate",
    [
        ("2099-01-12", "2099-01-13", "RVU99A"),
        ("2099-01-31", "2099-02-01", "RVU99A"),
        ("2099-03-31", "2099-04-01", "RVU99B"),
        ("2098-12-31", "2099-01-01", "RVU99A"),
    ],
    ids=["day", "month", "quarter", "year"],
)
def test_date_edit_matches_adding_on_new_date(
    work, start, end, alternate, extra_release
):
    from test_web import form

    root = work.database.parent
    with connect(work.database) as db:
        db.execute("UPDATE fee_schedule SET release='RVU97A'")
        db.execute(
            "INSERT INTO app_settings VALUES('contract.fee_schedule_release','RVU97A')"
        )
        if extra_release:
            db.execute(
                """INSERT INTO fee_schedule SELECT ?,code,modifier,status,'7',pe_fac,
                    pe_nonfac,mp,global,mult_proc,endo_base FROM fee_schedule WHERE release='RVU97A'""",
                (alternate,),
            )

    def result(key):
        with connect(work.database) as db:
            case = db.execute(
                """SELECT service_date,release,credited_unrounded,flag_level,reasons,spans
                   FROM cases WHERE case_id=?""",
                (key,),
            ).fetchone()
            lines = [
                {
                    name: value
                    for name, value in dict(item).items()
                    if name not in ("case_id", "line_id")
                }
                for item in db.execute(
                    "SELECT * FROM case_lines WHERE case_id=? ORDER BY line_id", (key,)
                )
            ]
        return dict(case), lines

    with TestClient(create_app(work.database, root=root)) as client:
        assert client.post("/settings/dates", data={"precision": "day"}).is_success
        data = form("sp token 2098" if start[:4] != end[:4] else "token | double token")
        before = client.post("/add", data=dict(data, service_date=start))
        saved = edit_case(client, service_date=end)
        assert saved.is_success
        edited = result(1)
        added = client.post("/add", data=dict(data, service_date=end))
        assert edited == result(2)
        assert edited[0]["service_date"] == end and edited[0]["release"] == "RVU97A"
        assert edited[1] and all(line["release"] == "RVU97A" for line in edited[1])
        assert saved.context["cards"][0]["total"] == next(
            c["total"] for c in added.context["cards"] if c["id"] == 2
        )
        assert saved.context["missing_pairs"] == (end >= "2099-04-01")
        if start[:4] != end[:4]:
            assert (
                before.context["cards"][0]["reading"]
                != saved.context["cards"][0]["reading"]
            )


def test_date_and_site_move_and_undo_across_hospital_months(work, web):
    import json

    from test_reader_labels import row
    from test_review_undo import corrections

    from giwrvu.contract import read_contract
    from giwrvu.reports.month import month_report

    key = add(work)
    work.change(key, "manual", code="Z0006")
    work.change(key, "confirm")
    with connect(work.database) as db:
        db.execute("INSERT INTO sites(name) VALUES('Second')")
        db.execute(
            "INSERT INTO app_settings VALUES('contract.credit_date_basis','claim_posted')"
        )
        db.execute("INSERT INTO hospital_imports DEFAULT VALUES")
        db.execute("""INSERT INTO hospital_lines(import_id,service_date,site,billed_code,modifiers,units,wrvu,claim_posted)
            SELECT 1,'2099-01','',code,modifiers,units,wrvu_full,
                   CASE code WHEN 'Z0001' THEN '2099-01-20' ELSE '2099-02-01' END FROM case_lines""")

    def totals():
        with connect(work.database) as db:
            return [
                month_report(
                    db, m, read_contract(db, work.settings), work.catalog
                ).month.total
                for m in ("2099-01", "2099-02", "2099-04")
            ]

    before = snapshot(work)
    old = totals()
    assert old[0] and old[1] and not old[2]
    saved = edit_case(web, service_date="2099-04-02", site_id=2)
    assert (
        saved.context["selected"]["site_id"] == 2
        and saved.context["month"] == "2099-04"
    )
    assert saved.context["cards"][0]["total"] == f"{sum(old):.2f} wRVU"
    assert row(work, key)["release"] == "SAMPLE" and saved.context["missing_pairs"]
    a, b = map(json.loads, corrections(work, key)[-1])
    assert a["service_date"] == "2099-01" and b["site_id"] == 2
    assert totals() == [0, 0, 0]
    confirmed = web.post(f"/review/{key}/confirm")
    assert confirmed.is_success and totals() == [0, 0, sum(old)]
    reverted = undo(web, undo(web, confirmed))
    assert reverted.context["month"] == "2099-01" and snapshot(work) == before
    assert totals() == old


def test_old_reader_cannot_overwrite_new_words_or_undo(work):
    import json
    from threading import Event

    from test_reader_labels import row
    from test_web import form

    from giwrvu.extract.reader import Reading

    started, release = Event(), Event()

    class Reader:
        version = "a" * 64

        def read(self, text, context):
            if text == "token":
                started.set()
                release.wait(5)
                return Reading(frozenset(["piece"]))
            return Reading(frozenset(["colon_diagnostic"]))

    app = create_app(work.database, root=work.database.parent, second_reader=Reader())
    with TestClient(app) as client:
        try:
            client.post("/add", data=dict(form("token"), context="colon"))
            assert started.wait(3)
            saved = edit_case(client, text="colonoscopy")
            assert saved.is_success and row(work, 1)["reader_state"] == "pending"
        finally:
            release.set()
        app.state.reader.drain()
        r = row(work, 1)
        assert r["reader_state"] == "agreed"
        assert json.loads(r["second_reading"])["Done"] == ["colon_diagnostic"]
        assert undo(client, saved).is_success
        app.state.reader.drain()
        r = row(work, 1)
        assert r["raw_text"] == "token" and r["reader_state"] == "agreed"
        assert json.loads(r["second_reading"])["Done"] == ["piece"]


@pytest.mark.parametrize("hx", [False, True])
def test_confirmed_change_is_staged_until_saved(work, web, hx):
    add(work, "token")
    work.change(1, "screening", screening="other")
    work.change(1, "confirm")
    before = snapshot(work)
    staged = edit_case(web, intent="change_0", hx=hx)
    assert 'name="change" value="0"' in staged.text and snapshot(work) == before
    saved = edit_case(web, change="0", hx=hx)
    card = saved.context["cards"][0]
    assert card["status"] == "draft" and card["changing"]["kind"] == "screening"
    assert "Question 1 of 1" in saved.text
    assert undo(web, saved).is_success and snapshot(work) == before


def test_moving_second_case_keeps_its_number_and_saved_reading(work, web):
    from test_reader_labels import deliver, row

    add(work)
    key = add(work)
    deliver(work, key, "colon_diagnostic")
    before = snapshot(work)
    reading = row(work, key)["second_reading"]
    saved = edit_case(web, key, service_date="2099-02")
    (moved,) = saved.context["cards"]
    assert moved["number"] == moved["id"] == key
    assert row(work, key)["second_reading"] == reading
    assert undo(web, saved).is_success and snapshot(work) == before


def test_edit_cannot_silently_split_one_entry_into_two(work, web):
    add(work, "eus shape", "eus")
    before = snapshot(work)
    refused = edit_case(web, text="eus shape | ercp removal")
    assert refused.status_code == 409 and "two cases" in refused.text
    assert not refused.context["undo"] and snapshot(work) == before


def test_confirmed_change_button_uses_the_original_revision(work, web):
    add(work, "token")
    work.change(1, "screening", screening="none")
    work.change(1, "confirm")
    before = snapshot(work)
    card = (
        web.get("/review?case_id=1&move=open")
        .text.split('class="answer-row"')[1]
        .split("</div>")[0]
    )
    assert 'action="/review/1/edit"' in card and 'value="change_0"' in card
    revision = re.search(r'name="revision" value="(\d+)"', card)[1]
    page = web.post("/review/1/edit", data={"revision": revision, "intent": "change_0"})
    assert 'name="change" value="0"' in page.text and snapshot(work) == before
