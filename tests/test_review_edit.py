"""The Review inventory in docs/notes/M12.md, including ordinary form posts."""

import csv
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
from giwrvu.intake import connect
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
    return re.split(r'(?=<div class="(?:line(?: omitted)?|editor)")', body, maxsplit=1)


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
    for code, label in [
        ("59", "same code repeated"),
        ("XS", "different code, separate lesion"),
        ("52", "reduced"),
        ("53", "stopped"),
        ("22", "unusually complex"),
    ]:
        assert f'name="modifier" value="{code}">{code} · {label}</button>' in edit
    assert not re.search('name="modifier" value="(26|PT|33|51)"', edit)
    # The free entry and the preset buttons use the same existing operation.
    form = edit.split("Another modifier")[mod == "Q7"]
    page = submit(web, form, "modifier_add", modifier=mod, hx=True)
    assert page.is_success
    message = page.context["undo"]["message"]
    hospital = mod == "52" and mode == "modifier_adjusted"
    if hospital:
        assert "How many wRVUs does your hospital give for Z0001-52?" in message
    elif mod == "53":
        assert "0.50 wRVU" in message
    else:
        assert "Total unchanged" in message
    card, edit = sections(page)
    assert "Entered during review" in edit
    assert "This edit differs" not in card and "Check the added separate" not in card
    assert page.context["cards"][0]["group"] == ("needs" if hospital else "check")
    assert re.search(r'<details class="modifiers"[^>]* open>', edit)
    assert f'name="modifier" value="{mod}"' in edit
    after = snapshot(work)
    removed = submit(web, edit, "modifier_remove", modifier=mod)
    assert removed.is_success
    expected = "1.00 wRVU" if mod == "53" or hospital else "Total unchanged"
    assert expected in removed.context["undo"]["message"]
    assert "/modifier_remove" not in sections(removed)[1]
    restored = undo(web, removed)
    assert snapshot(work) == after
    assert restored.context["cards"][0]["editing"]
    assert re.search(r'<details class="modifiers"[^>]* open>', sections(restored)[1])
    assert restored.url.fragment == "edit-focus"
    again = undo(web, restored, headers={"HX-Request": "true"})
    assert again.is_success and snapshot(work) == before
    assert again.context["cards"][0]["editing"]
    assert re.search(r'<details class="modifiers"[^>]* open>', sections(again)[1])


def test_add_search_without_scripts_and_manual_code(work, web):
    add(work)
    before = snapshot(work)
    _, edit = sections(web.get("/review"))
    assert edit.count('name="query"') == 1 and '/manual"' not in edit
    assert ">Add</button>" in edit and "Find or add" not in edit
    results = submit(web, edit, "add", query="double tok")
    assert snapshot(work) == before and not results.context["undo"]
    assert "double" not in str(results.url)
    _, choices = sections(results)
    assert 'name="action" value="stamp"' in choices
    page = submit(web, choices, "add", action="stamp")
    lines, box = sections(page)[1].split('class="editor"')
    assert "Written in the note?" in lines and "Written in the note?" not in box
    back = undo(web, page)
    assert back.context["cards"][0]["editing"] and snapshot(work) == before
    assert back.url.fragment == "edit-1"
    page = submit(web, sections(web.get("/review"))[1], "add", query="z0006")
    assert "Z0006 added" in page.context["undo"]["message"]
    assert undo(web, page).is_success and snapshot(work) == before


def test_units_remove_and_focus_on_second_line(work, web):
    add(work, "triangle | token")
    work.change(
        1,
        "inclusion",
        line_id=line(work, 1)["line_id"],
        target="piece@11",
        decision="different",
    )
    before = snapshot(work)
    _, edit = sections(web.get("/review"))
    second = edit.split('class="edit-line"')[2]
    assert 'name="units"' in second
    page = submit(web, second, "units", units="3", hx=True)
    assert line(work, 1, "piece")["units"] == 3
    second = sections(page)[1].split('class="edit-line"')[2]
    assert "data-edit-focus" in second
    after = snapshot(work)
    removed = submit(web, second, "remove")
    assert removed.context["undo"]["message"] == "Z0002 removed."
    assert "Undo" not in sections(removed)[1]
    restored = undo(web, removed)
    assert snapshot(work) == after
    assert "data-edit-focus" in sections(restored)[1].split('class="edit-line"')[2]
    again = undo(web, restored)
    assert "data-edit-focus" in sections(again)[1].split('class="edit-line"')[2]
    assert again.is_success and snapshot(work) == before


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
    saved = submit(web, card + edit, operation, **fields)
    card, edit = sections(saved)
    assert 'class="answer-row"' in card
    assert f'action="/review/1/{operation}"' not in edit
    if operation != "details":
        assert f'action="/review/1/{operation}"' not in card
    if operation == "screening":
        assert 'href="#answer-1-0"' in edit and "Screening · Other payer" in edit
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
        lines, box = edit.split('class="editor"')
        assert 'class="edit-line"' not in box and 'name="query"' not in lines
        assert 'class="mono"' not in lines
        rendered = re.split(r'<div class="line(?: omitted)?" ', lines)[1:]
        expected = sorted(case["lines"], key=lambda line: line["fold"])
        for row, markup in zip(expected, rendered, strict=True):
            assert f'data-lines="{row["line_id"]}"' in markup
            assert markup.count('class="code-number"') == 1
            changes = bool(
                not row["dropped"]
                or row["ask_site"]
                or row["ask_lesion"]
                or row["written"]
            )
            assert ('class="edit-line"' in markup) == changes
            if changes:
                assert re.search(r'<div class="edit-line"[^>]* hidden>', markup)
            assert ('name="units"' in markup) == (not row["dropped"])
        assert edit.count('type="number" name="units"') == len(active)
        assert edit.count(f'action="/review/{case["id"]}/remove"') == len(active)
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


def test_unit_buttons_share_the_typed_count_and_undo(work, web):
    add(work)
    original = snapshot(work)
    _, editor = sections(web.get("/review"))
    assert 'name="set_units" value="2">+' in editor
    plus = submit(web, editor, "units", units="1", set_units="2")
    assert line(work, 1)["units"] == 2
    increased = snapshot(work)
    _, editor = sections(plus)
    assert 'name="set_units" value="1">−' in editor
    minus = submit(web, editor, "units", units="2", set_units="1")
    assert line(work, 1)["units"] == 1
    restored = undo(web, minus)
    assert snapshot(work) == increased
    assert undo(web, restored).is_success and snapshot(work) == original


def test_sources_follow_the_answer_and_modifier_override(work, web):
    add(work, "pin", "ercp")
    work.change(1, "details", source="ercp_stent_place@0", count=2)
    work.change(1, "details", source="ercp_stent_place@0", duct="biliary")
    _, editor = sections(web.get("/review"))
    assert 'href="#answer-1-0">Count · 2</a>' in editor
    assert "From the code" in editor
    before = snapshot(work)
    removed = submit(web, editor, "modifier_remove", modifier="59")
    assert 'href="#answer-1-0"' not in sections(removed)[1]
    assert undo(web, removed).is_success and snapshot(work) == before

    key = add(work, "ERCP | failed cannulation", "ercp")
    work.change(key, "exam_choice", decision="reduced")
    work.change(key, "incomplete", extent="blue")
    _, editor = sections(web.get("/review"), key)
    assert f'href="#answer-{key}-0">Exam · reduced</a>' in editor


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
        assert "Change screening" in sections(page)[1].split('class="edit-line"')[1]
        page = submit(
            client, sections(page, 2)[1], "screening", key=2, screening="medicare"
        )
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
    with TestClient(create_app(db)) as client:
        page = client.get("/review")
        card, editor = sections(page, 9)
        assert "We added 59" in card and 'name="flag" value="separate_service"' in card
        assert 'data-question="check:separate_service"' not in card
        assert 'data-question="check:unreviewed"' not in card
        assert 'name="flag" value="unreviewed"' in card and "Yes, every time" in card
        assert 'data-question="duct"' in card and "data-edit" not in card
        assert editor.count(">Modifier</summary>") == 4
        assert editor.count('type="number" name="units"') == 4
        assert "/guide#entry-26-" in editor
        assert card.count('class="link">Looks right</button>') == 2
        assert 'class="link">Yes, every time</button>' in card
        assert editor.count('class="line-action"') == 4
        assert editor.count('class="danger line-action"') == 4
        assert 'class="included" data-editable' not in editor
        assert 'class="included" open' not in editor
        assert 'name="modifier" value="22">22 · ' in editor
        assert "From your words" in editor and "From the code" in editor
        assert "data-edit>Add a procedure" in sections(page, 5)[0]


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
        assert re.search(r'<details class="included" data-editable open>', edit)
        source = "piece@11"
        fields = {"source": source, detail: "blue"}
        before = snapshot(work)
        saved = submit(client, edit, "details", **fields)
        card, edit = sections(saved)
        assert f'name="source" value="{source}"' not in edit
        after = snapshot(work)
        reopened = submit(client, card, "change_answer", index="0")
        card, edit = sections(reopened)
        assert (
            f'name="{detail}"' in card and f'name="source" value="{source}"' not in edit
        )
        restored = undo(client, reopened)
        assert snapshot(work) == after and not restored.context["cards"][0]["editing"]
        original = undo(client, restored)
        assert original.is_success and snapshot(work) == before
        included = sections(original)[1].split('<details class="included"')[1]
        assert included.startswith(" data-editable open>")
        assert "data-edit-focus" in included and 'name="units"' not in included


def test_written_choice_on_an_included_procedure_keeps_its_focus(work, web):
    add(work, "triangle")
    work.change(1, "add", action="extra")
    before = snapshot(work)
    _, edit = sections(web.get("/review"))
    included = edit.split('<details class="included" data-editable open>')[1]
    page = submit(web, included, "written", action="extra", decision="yes")
    for response in (page, undo(web, page)):
        _, active, folded = sections(response)[1].split('class="edit-line"')
        assert "data-edit-focus" not in active and "data-edit-focus" in folded
        assert "Written in the note?" in folded and 'name="units"' not in folded
    assert snapshot(work) == before


def test_typed_unlisted_code_has_no_modifier(work, web):
    add(work)
    original = snapshot(work)
    page = submit(web, sections(web.get("/review"))[1], "add", query="Z0010")
    _, edit = sections(page)
    added = next(part for part in edit.split('<div class="line"') if "Z0010" in part)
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
    editor = sections(page)[1].split('class="edit-line"')[1]
    changed = submit(
        web, editor.split("Another modifier")[0], "modifier_add", modifier="52"
    )
    total = changed.context["cards"][0]["total"]
    assert original != total and total in changed.context["undo"]["message"]
    assert "hospital" not in changed.context["undo"]["message"]
    assert undo(web, changed).is_success and snapshot(work) == before


@pytest.mark.parametrize("hx", [False, True])
def test_undo_reopens_the_modifier_on_the_same_line_only(work, web, hx):
    add(work, "triangle | token")
    work.change(
        1,
        "inclusion",
        line_id=line(work, 1)["line_id"],
        target="piece@11",
        decision="different",
    )
    first = sections(web.get("/review"))[1].split('class="edit-line"')
    page = submit(
        web, first[2].split("Another modifier")[0], "modifier_add", modifier="22", hx=hx
    )
    restored = undo(web, page, headers={"HX-Request": "true"} if hx else {})
    assert restored.context["cards"][0]["editing"]
    _, a, b = sections(restored)[1].split('class="edit-line"')
    assert "data-edit-focus" not in a and "data-edit-focus" in b
    assert not re.search(r'<details class="modifiers"[^>]* open>', a)
    assert re.search(r'<details class="modifiers"[^>]* open>', b)
    assert 'id="edit-1" hidden' not in b


def test_undo_distinguishes_edit_from_a_card_answer(work, web):
    add(work, "shape", "eus")
    page = submit(web, sections(web.get("/review"))[1], "variant", variant="limited")
    restored = undo(web, page)
    assert "data-edit-focus" in sections(restored)[1]
    assert restored.context["cards"][0]["editing"]
    changed = submit(web, sections(restored)[1], "variant", variant="limited")
    reopened = submit(web, sections(changed)[0], "change_answer", index="0")
    answered = submit(web, sections(reopened)[0], "variant", variant="complete")
    assert not undo(web, answered).context["cards"][0]["editing"]
