"""Review layout and navigation on synthetic cases."""

import re
from contextlib import contextmanager

import pytest
from fastapi.testclient import TestClient
from test_reader_labels import Fake, add, deliver
from test_reader_labels import work as review_log
from test_review_undo import snapshot, submit, undo
from test_review_undo import web as review_web
from test_web import form, project  # noqa: F401

from giwrvu.demo import seed
from giwrvu.intake import connect
from giwrvu.web.app import create_app

work = review_log
web = review_web


def card_markup(page, key):
    return page.text.split(f'id="case-{key}"', 1)[1].split("</section>", 1)[0]


def test_saved_cases_stay_closed_while_the_reader_is_busy(work):
    reader = Fake("slow")
    app = create_app(work.database, root=work.database.parent, second_reader=reader)
    with TestClient(app) as client:
        try:
            page = client.post("/add", data=form("colonoscopy\ncolonoscopy"))
            assert page.context["opened"] is None
            assert 'name="open-case" open' not in page.text
            assert "Comparing…" not in page.text
            for key in (1, 2):
                card = card_markup(page, key)
                assert "Loading…" in card.partition("</summary>")[0]
                assert "data-confirm disabled" in card and "data-toggle" in card
            assert "Confirm all" not in page.text
        finally:
            reader.wait.set()


def reading_state(work, key, state):
    with connect(work.database) as db:
        db.execute(
            "UPDATE case_readings SET reader_state=? WHERE case_id=?", (state, key)
        )


def test_waiting_button_matches_label_even_with_questions(work, web):
    key = add(work, "pin", "ercp")
    reading_state(work, key, "pending")
    card = card_markup(web.get("/review"), key)
    assert "Loading…" in card.partition("</summary>")[0]
    assert "data-confirm disabled>Loading…</button>" in card
    assert 'role="status" hidden' in card
    assert (
        card.index("The AI has finished reading this case.")
        < card.index("Show result")
        < card.index('data-toggle="edit"')
    )
    reading_state(work, key, "unavailable")
    result = card_markup(web.get("/review"), key)
    assert "data-confirm disabled>Answer to confirm</button>" in result
    assert "Show result" not in result


def test_reading_poll_returns_only_finished_cards_and_current_counts(work, web):
    first, second, third = add(work), add(work), add(work)
    for key in (first, second):
        reading_state(work, key, "pending")
    page = web.get("/review")
    assert page.context["opened"] == third
    assert "Confirm all 1" in page.text
    poll = f"/review/readings?case_id={third}&waiting={first}&waiting={second}"
    assert web.get(poll).status_code == 204
    deliver(work, first, "piece")
    update = web.get(poll)
    assert re.findall(r'id="case-(\d+)"', update.text) == [str(first)]
    assert "Which is right?" in card_markup(update, first)
    assert 'aria-label="1 flagged cases"' in update.text
    assert "3 cases to review" in update.text
    assert (
        'id="queue"' not in update.text and 'name="open-case" open' not in update.text
    )
    reading_state(work, second, "unavailable")
    update = web.get(f"/review/readings?case_id={third}&waiting={second}")
    assert re.findall(r'id="case-(\d+)"', update.text) == [str(second)]
    assert "Loading…" not in update.text and "quick-confirm" in update.text
    assert "2 cases are ready" in update.text and "Confirm all 2" in update.text
    assert 'name="expected" value="2"' in update.text
    confirmed = web.post(f"/review/{third}/confirm_clear", data={"expected": 2})
    assert confirmed.context["remaining"] == 1 and confirmed.context["opened"] == first


def test_readings_change_groups_without_renumbering_cases(work, web):
    check = add(work, "token indigo")
    work.change(check, "screening", screening="none")
    question = add(work)
    for key in (check, question):
        reading_state(work, key, "pending")
    page = web.get("/review")
    numbers = {card["id"]: card["number"] for card in page.context["cards"]}
    deliver(work, question, "piece")
    reading_state(work, check, "unavailable")
    update = web.get(
        f"/review/readings?case_id={question}&waiting={check}&waiting={question}"
    )
    assert "Take a look" in card_markup(update, check)
    assert "Which is right?" in card_markup(update, question)
    for key, number in numbers.items():
        assert f'aria-label="Case {number}"' in card_markup(update, key)


@contextmanager
def reading_page(web):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(viewport={"width": 800, "height": 500})

        def serve(route):
            request = route.request
            response = web.request(
                request.method,
                request.url,
                headers=request.headers,
                content=request.post_data_buffer,
            )
            route.fulfill(
                status=response.status_code,
                body=response.content,
                headers=dict(response.headers),
            )

        page.route("**/*", serve)
        page.goto("http://testserver/review")
        yield page
        browser.close()


def test_reading_refreshes_open_card_without_moving_it_or_focus(work, web):
    for _ in range(10):
        reading_state(work, add(work), "pending")
    with reading_page(web) as page:
        card = page.locator("#case-5")
        card.locator(".case-title").click()
        button = card.locator("[data-toggle=more]")
        button.focus()
        total = card.locator(".total")
        expected = total.inner_text()
        total.evaluate("el => el.textContent = 'old total'")
        before = page.evaluate("scrollY")
        reading_state(work, 5, "unavailable")
        card.locator("[data-confirm]:enabled").wait_for()
        assert card.locator(".compact[open]").count() == 1
        assert card.locator(".level").first.text_content() != "Loading…"
        assert "Loading…" not in card.locator(".case-body").inner_text()
        assert total.inner_text() == expected
        assert button.evaluate("el => el === document.activeElement")
        assert page.evaluate("scrollY") == before
        assert page.locator('[data-review-group="needs"] #case-5').count()
        card.locator(".case-title").click()
        page.wait_for_selector('[data-review-group="clear"] #case-5 .quick-confirm')
        page.locator("#case-3 .case-title").click()
        deliver(work, 3, "piece")
        page.wait_for_selector("#case-3 .reader-compare")
        assert (
            page.locator("#case-3 [data-confirm]").inner_text() == "Answer to confirm"
        )


def test_reading_poll_preserves_open_card_and_edits_in_browser(work, web):
    for _ in range(10):
        reading_state(work, add(work), "pending")
    with reading_page(web) as page:
        assert not page.locator(".compact[open]").count()
        page.locator("#case-1 .case-title").click()
        page.locator("#case-1 .case-title").click()
        page.locator("#case-5 .case-title").click()
        page.locator("#case-5 [data-toggle=edit]").click()
        field = page.locator("#case-5 [data-procedure]")
        field.fill("indigo")
        field.evaluate("""el => {
            el.setSelectionRange(1, 4);
            window.before = [scrollY, el, document.querySelector('#case-1')];
        }""")
        reading_state(work, 5, "unavailable")
        reading_state(work, 8, "unavailable")
        deliver(work, 9, "piece")
        page.wait_for_selector("#case-8 .quick-confirm")
        page.wait_for_selector("#case-9 .reader-compare", state="attached")
        assert page.locator("#pending").text_content() == "1"
        assert page.locator("#case-5 .level").first.text_content() != "Loading…"
        assert page.locator("#case-5 .reading-finished").is_visible()
        assert page.locator("#case-5 [data-confirm]").inner_text() == "Loading…"
        assert page.locator(".compact[open]").count() == 1
        assert field.evaluate("""el =>
            scrollY === before[0] && el === before[1] && el === document.activeElement &&
            el.value === 'indigo' && el.selectionStart === 1 && el.selectionEnd === 4 &&
            document.querySelector('#case-1') === before[2]""")
        page.locator("#case-5 .case-title").click()
        page.wait_for_selector("#case-5 .quick-confirm")
        assert not page.locator(".compact[open]").count()
        assert page.locator("#ready-group button").inner_text() == "Confirm all 2"
        assert page.locator("#ready-group [name=expected]").input_value() == "2"
        assert page.locator(".card.clear").evaluate_all(
            "rows => rows.map(r => r.id)"
        ) == ["case-5", "case-8"]
        title = page.locator("#case-2 .case-title")
        title.focus()
        deliver(work, 2, "piece")
        page.wait_for_selector("#case-2 .reader-compare", state="attached")
        assert title.evaluate("el => el === document.activeElement")
        assert not page.locator(".compact[open]").count()


@pytest.mark.parametrize("busy", ["more", "question", "field", "selection"])
def test_open_card_offers_result_without_interrupting_work(work, web, busy):
    if busy == "field":
        key = add(work, "option | north pole")
        work.change(key, "screening", screening="none")
    elif busy == "question":
        key = add(work, "token")
    else:
        key = add(work)
    reading_state(work, key, "pending")
    with reading_page(web) as page:
        card = page.locator(f"#case-{key}")
        card.locator(".case-title").click()
        if busy == "more":
            card.locator("[data-toggle=more]").click()
            card.get_by_text("Private note", exact=True).click()
        elif busy == "question":
            card.locator(".look summary").first.click()
        elif busy == "field":
            card.locator(".ask input[name=code]").fill("Z00")
        else:
            card.locator(".words").first.evaluate(
                "el => getSelection().selectAllChildren(el)"
            )
        body = card.locator(".case-body")
        body.evaluate("el => window.before = el")
        reading_state(work, key, "unavailable")
        show = card.get_by_role("button", name="Show result")
        show.wait_for()
        assert card.locator(".level").first.text_content() != "Loading…"
        assert body.evaluate("el => el === before")
        if busy == "more":
            card.locator("input[name=note]").fill("draft")
            show.focus()
            card.locator(".private-note").wait_for()
        elif busy == "question":
            assert card.locator(".look[open]").count() == 1
        elif busy == "field":
            assert page.evaluate("document.activeElement.value") == "Z00"
        elif busy == "selection":
            assert page.evaluate("getSelection().toString()") == "colonoscopy"
        show.click()
        assert body.evaluate("el => el !== before")
        assert not show.count() and card.locator(".compact[open]").count()
        if busy == "more":
            assert card.locator("input[name=note]").input_value() == "draft"
            assert card.locator(".private-note span").text_content() == "draft"
            assert card.locator("[data-confirm]").is_enabled()
            assert page.locator('[data-review-group="needs"] .card').count()
            card.locator(".case-title").click()
            page.wait_for_selector('[data-review-group="clear"] .quick-confirm')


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
