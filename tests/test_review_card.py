"""Review layout and navigation on synthetic cases."""

import re

import pytest
from fastapi.testclient import TestClient
from test_reader_labels import add
from test_reader_labels import work as review_log
from test_review_undo import snapshot, submit, undo
from test_review_undo import web as review_web
from test_web import project  # noqa: F401

from giwrvu.demo import seed
from giwrvu.web.app import create_app

work = review_log
web = review_web


def card_markup(page, key):
    return page.text.split(f'id="case-{key}"', 1)[1].split("</section>", 1)[0]


def test_one_footer_and_more_below_it_for_every_demo_card(tmp_path):
    db = tmp_path / "demo.sqlite3"
    seed(db, synthetic_only=True)
    with TestClient(create_app(db)) as client:
        page = client.get("/review")
        assert page.text.count(">Help</") == 1
        for case in page.context["cards"]:
            key = case["id"]
            body, rest = card_markup(page, key).split('class="case-actions"')
            foot, more = rest.split('class="case-more"')
            actions, reading = more.split('class="case-reading"')
            assert '<ul class="more-list">' in actions
            assert (
                f'<small class="subtle">Fee schedule {case["release"]}</small>'
                in reading
            )
            if case.get("reading") and not case.get("comparison"):
                assert "How GI Log read it" in reading
            assert not re.search(r"<(?:button|a)\b", reading.rsplit("</details>", 1)[0])
            assert 'class="total"' in foot
            buttons = re.findall(r"<button [^>]*>(.*?)</button>", foot)
            assert buttons[:2] == ["Edit", "More"]
            assert len(re.findall(r"<(?:button|a|summary)\b", foot)) <= 4
            assert "Later" not in body + foot and "Reopen" not in foot
            if case["status"] == "confirmed":
                assert len(buttons) == 2 and f"/review/{key}/reopen" in foot
                assert "/later" not in more and "/delete" not in more
            else:
                assert len(buttons) == 3 and "data-confirm" in foot
                ordered = [
                    "Later",
                    "Private note",
                    "This was more complex",
                    "Copy codes",
                    "Report checklist",
                    "Start this case over",
                    "Delete case",
                ]
                positions = [more.index(title) for title in ordered]
                assert positions == sorted(positions)
                assert re.search(
                    r'class="[^"]*danger[^"]*"[^>]*>Delete case</a>\s*</li>\s*</ul>',
                    actions,
                )
                assert 'name="reason"' in more and 'name="reason"' not in body
                assert 'name="note"' in more and 'name="duration_minutes"' in more
            # Native disclosure groups remain exclusive without scripting.
            names = re.findall(r'<details [^>]*name="([^"]+)"', more)
            assert len(names) == (3 if case["status"] == "confirmed" else 4)
            assert set(names) == {f"more-{key}"}


@pytest.mark.parametrize(
    "operation,fields,title",
    [
        ("note", {"note": "amber"}, "Private note"),
        ("complexity", {"duration_minutes": "24"}, "This was more complex"),
    ],
)
def test_plain_more_save_keeps_only_its_own_item_open(
    work, web, operation, fields, title
):
    key = add(work)
    work.change(key, "confirm")
    page = web.post(f"/review/{key}/{operation}", data=fields)
    more = card_markup(page, key).split('class="case-more"')[1]
    assert page.context["opened"] == key and not page.context["undo"]
    assert "Saved" in more
    assert more.count(" open>") == 1
    assert re.search(rf"<details [^>]* open>\s*<summary>{title}</summary>", more)
    partial = web.post(
        f"/review/{key}/{operation}", data=fields, headers={"HX-Request": "true"}
    )
    assert 'id="queue"' not in partial.text and "Saved" in partial.text


def test_later_stays_open_for_a_correction(work, web):
    key = add(work)
    before = snapshot(work)
    page = submit(web, card_markup(web.get("/review"), key), "later", reason="12345678")
    assert page.status_code == 409 and 'role="alert"' in page.text
    more = card_markup(page, key).split('class="case-more"')[1]
    assert 'class="park" open>' in more and "12345678" not in more
    assert snapshot(work) == before
    parked = submit(web, more, "later", reason="check again")
    assert parked.context["cards"][0]["status"] == "review_later"
    assert undo(web, parked).is_success and snapshot(work) == before


@pytest.mark.parametrize("hx", [False, True])
def test_confirmed_edit_opens_directly_and_undo_restores_credit(work, web, hx):
    key = add(work)
    work.change(key, "confirm")
    before = snapshot(work)
    confirmed = web.get("/review")
    foot = card_markup(confirmed, key).split('class="case-actions"')[1]
    assert "data-reopen" in foot and ">Edit</button>" in foot
    page = submit(web, foot, "reopen", hx=hx)
    assert page.context["opened"] == key
    assert page.context["cards"][0]["editing"]
    assert 'class="edit-line" hidden' not in page.text
    assert "0.00 wRVU confirmed this month" in page.text
    assert (
        page.context["undo"]["message"]
        == "Taken out of your total until you confirm it again."
    )
    restored = undo(web, page, headers={"HX-Request": "true"} if hx else {})
    assert snapshot(work) == before
    assert restored.context["cards"][0]["status"] == "confirmed"
    assert "1.00 wRVU confirmed this month" in restored.text
    assert 'class="edit-line"' not in restored.text


@pytest.mark.parametrize(
    "text,context,operation,values,notice",
    [
        (
            "shape",
            "eus",
            "variant",
            {"source": "shape@0", "variant": "limited"},
            'class="notice"',
        ),
        ("token indigo", "colon", "screening", {"screening": "none"}, 'class="look"'),
    ],
)
def test_take_a_look_precedes_answers_and_note(
    work, web, text, context, operation, values, notice
):
    key = add(work, text, context)
    work.note(key, "amber")
    work.change(key, operation, **values)
    page = web.get("/review")
    assert page.context["cards"][0]["group"] == "check"
    card = card_markup(page, key)
    assert (
        card.index('class="words"')
        < card.index(notice)
        < card.index('class="answer-row"')
    )
    assert card.index(notice) < card.index("amber")
    changed = submit(web, card, "change_answer", index="0")
    assert 'class="ask"' in card_markup(changed, key)


@pytest.mark.parametrize("width", [390, 1280])
def test_review_width_sticky_foot_and_shortcuts(tmp_path, width):
    """Optional browser check. All requests are fulfilled by the local test app."""
    playwright = pytest.importorskip("playwright.sync_api")
    db = tmp_path / "practice.sqlite3"
    seed(db, synthetic_only=True)
    with TestClient(create_app(db)) as client, playwright.sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(viewport={"width": width, "height": 800})

        def serve(route):
            response = client.get(route.request.url)
            route.fulfill(
                status=response.status_code,
                body=response.content,
                content_type=response.headers["content-type"],
            )

        page.route("**/*", serve)
        page.goto("http://testserver/review?case_id=9&move=open")
        card = page.locator("#case-9")
        foot = card.locator(".case-actions")

        def fits():
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            box = foot.bounding_box()
            heading = page.locator(".review-top").bounding_box()
            assert box["y"] >= heading["y"] + heading["height"] - 1
            assert box["y"] + box["height"] <= 801

        fits()
        before = page.evaluate("scrollY")
        page.keyboard.press("e")
        assert page.evaluate("scrollY") == before
        assert (
            card.locator(".edit-line")
            .first.locator("button:enabled, input[name=units]")
            .first.evaluate("el => el === document.activeElement")
        )
        fits()
        card.locator(".modifiers > summary").first.click()
        fits()
        page.keyboard.press("l")
        assert card.locator("input[name=reason]").evaluate(
            "el => el === document.activeElement"
        )
        fits()
        card.get_by_text("Private note", exact=True).click()
        assert not card.locator("input[name=reason]").is_visible()
        assert card.locator("input[name=note]").is_visible()
        rows = card.locator(".more-list summary, .more-list .more-action")
        sizes = rows.evaluate_all("""nodes => nodes.map(node => {
            const rect = node.getBoundingClientRect(), style = getComputedStyle(node);
            return [rect.x, rect.height, style.fontSize, style.fontWeight];
        })""")
        assert len(sizes) == 7 and len(set(map(tuple, sizes))) == 1
        assert sizes[0][1] >= 44
        assert rows.first.evaluate(
            "row => parseFloat(getComputedStyle(row).outlineOffset) <= -2"
        )
        fits()
        page = browser.new_page(
            viewport={"width": width, "height": 800}, java_script_enabled=False
        )
        page.route("**/*", serve)
        page.goto("http://testserver/review?case_id=9&move=open")
        card = page.locator("#case-9")
        foot = card.locator(".case-actions")
        card.locator(".case-title").scroll_into_view_if_needed()
        assert card.locator("[name=units]").first.is_visible()
        assert card.locator(".case-more textarea[readonly]").is_visible()
        card.get_by_text("Later", exact=True).click()
        assert card.locator("[name=reason]").is_visible()
        card.get_by_text("Report checklist", exact=True).click()
        assert not card.locator("[name=reason]").is_visible()
        fits()
        browser.close()
