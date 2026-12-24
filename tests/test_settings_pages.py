"""Settings navigation and date choices in synthetic, offline installations."""

import re

import pytest
from test_desktop_web import appdir, client  # noqa: F401
from test_feedback import example
from test_web import form

from giwrvu.desktop import updates
from giwrvu.desktop.storage import Store
from giwrvu.intake import connect
from giwrvu.web.app import WEB

# Bookmarks, including the original group links and links from notices and Help.
PAGES = {
    "contract": ("My contract", "contract my-setup agreed hospital-values"),
    "coding": ("Coding choices", "coding aliases"),
    "sharing": ("Sharing", "sharing feedback feedback-history"),
    "backups": ("Backups", "support export this-mac"),
    "medicare": ("Medicare files and AI reader", "medicare-files reader"),
    "advanced": ("Advanced", "advanced get-help help"),
}


def test_index_and_old_settings_destinations(appdir):  # noqa: F811
    with client(appdir) as web:
        index = web.get("/settings").text
        assert "Check for updates" in index and 'name="rate_per_wrvu"' not in index
        assert index.count('class="settings-row"') == 6
        anchors = {}
        for key, (label, fragments) in PAGES.items():
            url = f"/settings?section={key}"
            row = re.search(
                rf'<a [^>]*href="{re.escape(url)}"[^>]*>(.*?)</a>', index, re.DOTALL
            )
            assert row and label in row[1] and re.search(r"<small>\S", row[1])
            child = web.get(url)
            assert child.is_success and f"<h1>{label}</h1>" in child.text
            if key == "contract":
                agreed = child.text.split('id="agreed"', 1)[1].split("</details>", 1)[0]
                assert "<details" not in agreed and "agreement-1" in agreed
            assert (
                f'href="/settings#row-{key}">Back</a>' in child.text
                and 'class="settings-row"' not in child.text
            )
            for anchor in fragments.split():
                anchors[anchor] = key
                assert f'id="{anchor}"' in row[1]
                assert f'id="{anchor}"' in child.text
        for path in [WEB / "howto.csv", *(WEB / "templates").glob("*.html")]:
            for section, anchor in re.findall(
                r'/settings(?:\?section=([a-z]+))?#([\w-]+)(?=[",])', path.read_text()
            ):
                assert anchor in anchors, (path, anchor)
                assert not section or anchors[anchor] == section, (
                    path,
                    section,
                    anchor,
                )
        for saved in ("contract", "agreed", "coding", "reader", "recalculated"):
            key = "contract" if saved == "recalculated" else anchors[saved]
            assert web.get(f"/settings?saved={saved}").context["section"] == key
        assert web.get("/settings?section=unknown").status_code == 404


def test_index_shows_current_state_without_running_diagnostics(appdir, monkeypatch):  # noqa: F811
    with client(appdir) as web:
        calls = []
        monkeypatch.setattr(
            "giwrvu.desktop.web.checks", lambda store: calls.append(store) or {}
        )
        before = web.get("/settings").text
        assert "Full dates" in before and "No rate yet" in before
        assert "No backups yet" in before
        web.post("/settings/contract", data={"rate_per_wrvu": "1"})
        web.post("/settings/dates", data={"precision": "month"})
        web.post("/desktop/backup")
        after = web.get("/settings").text
        assert "Month and year" in after and "Rate set" in after and "Latest" in after
        assert not calls
        web.get("/settings?section=advanced")
        assert calls == [appdir]


def assert_dates(store, expected, dates):
    with connect(store.db, read_only=True) as db:
        assert (
            dict(db.execute("SELECT * FROM app_settings"))["desktop.precision"]
            == expected
        )
        assert [
            r[0] for r in db.execute("SELECT service_date FROM cases ORDER BY case_id")
        ] == dates


def old_log(store, saved=None, config=None, empty=False):
    if not empty:
        example(store.db)
    with connect(store.db) as db:
        db.execute("DELETE FROM app_settings WHERE name='desktop.precision'")
        if saved:
            db.execute(
                "INSERT INTO app_settings VALUES ('desktop.precision',?)", (saved,)
            )
    if config:
        (store.data / "settings.toml").write_text(
            f'fee_schedule_release="SAMPLE"\ncredit_mode="full"\ndate_precision="{config}"\n'
        )


def check_forms(web, expected):
    setup = web.post("/desktop/setup", data={"step": "5"})
    choices = web.get("/settings?section=coding")
    for page in (setup, choices):
        select = page.text.split('name="precision"')[1].split("</select>")[0]
        assert select.count("<option") == 3
        assert f"selected>{expected}</option>" in select
        assert (
            "Dates stay on this Mac and in its backups and are never in shared cases."
            in page.text
        )
    assert f"Dates are saved to the {expected}" in web.get("/add").text


def test_new_install_and_explicit_changes_only_affect_new_entries(appdir):  # noqa: F811
    appdir.prepare()
    with client(appdir) as web:
        for precision in ("day", "month", "year"):
            if precision != "day":
                result = web.post("/settings/dates", data={"precision": precision})
                assert result.is_success and "Coding choices" in result.text
            check_forms(web, precision)
            assert web.post("/add", data=form("Colonoscopy")).is_success
        assert (
            web.post("/settings/dates", data={"precision": "other"}).status_code == 400
        )
    dates = ["2099-01-12", "2099-01", "2099"]
    assert_dates(appdir, "year", dates)
    with client(appdir) as web:
        check_forms(web, "year")
        web.post("/summary/dates")
        check_forms(web, "day")
    assert_dates(appdir, "day", dates)


@pytest.mark.parametrize(
    "saved,config,expected",
    [
        ("day", "month", "day"),
        ("year", "day", "year"),
        ("month", "year", "month"),
        (None, None, "month"),
        (None, "year", "year"),
        (None, "day", "day"),
    ],
)
def test_older_log_keeps_effective_setting(appdir, saved, config, expected):  # noqa: F811
    old_log(appdir, saved, config)
    appdir.prepare()
    appdir.prepare()
    assert_dates(appdir, expected, ["2099-02-03"])
    with client(appdir) as web:
        check_forms(web, expected)


def test_older_empty_log_with_unfinished_setup(appdir):  # noqa: F811
    old_log(appdir, empty=True)
    appdir.prepare()
    assert_dates(appdir, "month", [])
    with client(appdir) as web:
        check_forms(web, "month")


@pytest.mark.parametrize("move", [False, True])
@pytest.mark.parametrize("config,expected", [(None, "month"), ("year", "year")])
def test_older_archive_uses_incoming_setting(appdir, move, config, expected):  # noqa: F811
    old_log(appdir, config=config)
    archive = appdir.backup("move" if move else "manual")
    destination = Store(appdir.home / "another")
    destination.prepare()
    destination.restore(archive, move=move)
    assert_dates(destination, expected, ["2099-02-03"])
    destination.prepare()
    assert_dates(destination, expected, ["2099-02-03"])


def test_rollback_restores_original_log_and_retry_preserves_old_default(appdir):  # noqa: F811
    old_log(appdir)
    before = appdir.backup("update")
    old, new = (appdir.home / "releases" / name for name in ("old", "new"))
    old.mkdir(parents=True)
    new.mkdir()
    updates.activate(appdir.home, old)
    updates.begin(appdir, new, before)
    appdir.prepare()
    assert_dates(appdir, "month", ["2099-02-03"])
    with client(appdir) as web:
        web.post("/summary/dates")
    assert updates.recover(appdir)
    assert (appdir.home / "current").resolve() == old
    # The older version sees its original unsaved month default.
    with connect(appdir.db) as db:
        assert "desktop.precision" not in dict(db.execute("SELECT * FROM app_settings"))
        assert (
            db.execute("SELECT service_date FROM cases").fetchone()[0] == "2099-02-03"
        )
    appdir.prepare()
    assert_dates(appdir, "month", ["2099-02-03"])


def test_return_to_same_section_after_saves_and_errors(appdir):  # noqa: F811
    with client(appdir) as web:
        for path, section, fields in [
            ("/desktop/backup", "backups", {}),
            ("/desktop/auto", "advanced", {"auto": "yes"}),
            ("/settings/contract", "contract", {"rate_per_wrvu": "1"}),
            ("/sharing/consent", "sharing", {"choice": "pause"}),
            ("/reader/timeout", "medicare", {"seconds": "20"}),
        ]:
            response = web.post(path, data=fields, follow_redirects=False)
            assert response.headers["location"].startswith(
                "/settings?section=" + section
            )
            fragment = response.headers["location"].split("#")[1]
            landing = web.get(response.headers["location"])
            assert f'id="{fragment}"' in landing.text
            if section == "contract":
                assert f'id="{fragment}" role="status">Contract saved' in landing.text
        for name, section in [
            ("coding", "coding"),
            ("contract", "contract"),
            ("reader", "medicare"),
        ]:
            response = web.post(
                "/settings/" + name,
                data={"incentive": "1", "folder": "relative", "modifier_51": "invalid"},
            )
            assert response.status_code == 400 and 'role="alert"' in response.text
            assert response.context["section"] == section

        with connect(appdir.db) as db:
            db.execute("""INSERT INTO comparison_answers(action_id,site,label,comparator,reviewed_on)
                          VALUES ('piece','','Shape','Z0001','2099-01-01')""")
        advanced = web.get("/settings?section=advanced").text
        assert 'hx-target="#advanced"' in advanced
        result = web.post(
            "/settings/comparisons/1/undo", headers={"HX-Request": "true"}
        )
        assert result.context["section"] == "advanced"
        assert (
            'id="comparisons"' in result.text
            and "No saved comparison choices" in result.text
        )


@pytest.mark.parametrize("width", [390, 1280])
def test_settings_bookmarks_and_keyboard_in_browser(appdir, width):  # noqa: F811
    from test_review_card import reading_page

    with client(appdir) as web, reading_page(web) as page:
        page.set_viewport_size({"width": width, "height": 800})
        for key, (label, fragments) in PAGES.items():
            page.goto("http://testserver/settings")
            page.locator(f"#row-{key}").press("Enter")
            page.get_by_role("heading", name=label, exact=True).first.wait_for()
            page.get_by_role("link", name="Back", exact=True).click()
            page.locator(f"#row-{key}").wait_for()
            for name in fragments.split():
                page.goto("http://testserver/settings#" + name)
                page.wait_for_url(f"**/settings?section={key}#{name}")
                target = page.locator(
                    ".settings-page #" + name + ", .settings-page#" + name
                )
                target.wait_for()
                assert target.evaluate("""el => {
                    const rect = el.getBoundingClientRect();
                    return rect.top >= -1 && rect.top < innerHeight &&
                        !el.closest('details:not([open])') &&
                        document.documentElement.scrollWidth <= innerWidth;
                }"""), name
        with connect(appdir.db) as db:
            db.execute("""INSERT INTO comparison_answers(action_id,site,label,comparator,reviewed_on)
                          VALUES ('piece','','Shape','Z0001','2099-01-01')""")
        page.goto("http://testserver/settings?section=advanced")
        page.locator("#comparisons button").press("Enter")
        page.wait_for_function("document.activeElement.id === 'comparisons'")
        assert page.locator("#comparisons").evaluate(
            "e => e.getBoundingClientRect().top < innerHeight"
        )
        page.goto("http://testserver/settings?section=contract#agreed")
        page.locator("#agreed table").wait_for()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        for path in (
            "/add",
            "/visits",
            "/credentials",
            "/accuracy",
            "/help",
            "/guide",
            "/setup",
        ):
            page.goto("http://testserver" + path)
            assert page.evaluate("""() => document.documentElement.scrollWidth <= innerWidth &&
                [...document.querySelectorAll("a, button, summary")].every(node =>
                    !node.getClientRects().length ||
                    (getComputedStyle(node).borderTopWidth !== "0px" &&
                     getComputedStyle(node).textDecorationLine !== "underline"))"""), (
                path
            )
