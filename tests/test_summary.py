"""Synthetic periods, dated credit and the Summary workspace."""

import re
import sqlite3
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal as D
from html import unescape
from time import perf_counter

import pytest
from fastapi.testclient import TestClient
from test_month import SAMPLE, log  # noqa: F401
from test_web import client, form, project  # noqa: F401

from giwrvu.contract import Contract, read_contract, save_contract
from giwrvu.engine.pay import Span, rounded, target_for, weekdays
from giwrvu.engine.visits import VisitInput, evaluate, load_visits
from giwrvu.intake import connect
from giwrvu.reports.hospital import save_month
from giwrvu.reports.month import month_report
from giwrvu.reports.summary import charts
from giwrvu.visits import save_visit
from giwrvu.web import month
from giwrvu.web.app import create_app

TODAY = date(2024, 2, 15)
HX = {"HX-Request": "true"}


def summary(log, contract, kind="month", today=TODAY, anchor=""):  # noqa: F811
    db, _, catalog, _ = log
    span = Span.select(kind, contract, today, anchor)
    report = month_report(db, span.month, contract, catalog, today=today, span=span)
    return report, charts(report, span, contract)


def test_contract_optional_values_round_trip_and_validation(log):  # noqa: F811
    db, _, _, settings = log
    blank = read_contract(db, settings)
    assert blank.start_date is blank.length_years is blank.yearly_target is None
    saved = save_contract(
        db,
        settings,
        {
            "start_month": "8",
            "start_date": "2023-09-14",
            "length_years": "2",
            "yearly_target": "526.5",
        },
    )
    assert read_contract(db, settings) == saved
    assert saved.start_date == date(2023, 9, 14)
    assert saved.length_years == 2 and saved.yearly_target == D("526.5")
    for changes in (
        {"start_date": "2024-02-30"},
        {"length_years": "1.2"},
        {"length_years": "0"},
        {"yearly_target": "-1"},
        {"start_date": ""},
    ):
        with pytest.raises(ValueError):
            save_contract(db, settings, changes)
        assert read_contract(db, settings) == saved
    assert save_contract(db, settings, {"yearly_target": ""}).yearly_target is None


def test_contract_periods_leap_day_and_weekdays():
    contract = Contract(start_month=8, start_date=date(2024, 2, 29), length_years=2)
    today = date(2024, 6, 9)
    for kind, first in [
        ("month", date(2024, 6, 1)),
        ("quarter", date(2024, 5, 1)),
        ("half", date(2024, 2, 1)),
        ("year", date(2023, 8, 1)),
        ("contract", date(2024, 2, 29)),
    ]:
        period = Span.select(kind, contract, today)
        assert period.first == first and period.through == today
    previous = Span.select("quarter", contract, today, "2024-04")
    assert previous.first == date(2024, 2, 1) and previous.through == date(2024, 4, 30)
    assert previous.label == "Full quarter"
    assert Span.select("year", contract, today, "2023-07").through == date(2023, 7, 31)
    assert weekdays(date(2024, 1, 1), date(2024, 12, 31)) == 262
    assert weekdays(date(2024, 2, 29), date(2024, 3, 3)) == 2
    assert target_for(D(262), date(2024, 2, 1), date(2024, 2, 29), 1) == 21


def test_empty_log_identical_gap_and_pay_targets(log):  # noqa: F811
    db, add, _, settings = log
    contract = replace(read_contract(db, settings), start_month=2)
    report, view = summary(log, contract)
    assert report.month.total == 0 and report.rows == []
    assert view.value is None and view.pace is None
    add("2024-02-02")
    contract = replace(contract, rate_per_wrvu=D(10), base_salary=D(2620))
    for kind in ("month", "quarter", "half", "year"):
        report, view = summary(log, contract, kind)
        assert view.pace.salary and view.pace.expected == 11
        assert report.pay.month_gap == report.pay.ytd_gap == view.pace.gap == -10
        assert view.value == 10 and view.pace.points[0] == (D(0), D(0))
        assert view.pace.points[-1] == (D(1), D(11))
    _, view = summary(log, replace(contract, yearly_target=D(524)), "year")
    assert not view.pace.salary and view.pace.gap == -21
    assert view.pace.average == D(5) / 11 and view.pace.needed == D(523) * 5 / 251
    assert view.pace.projected == D(262) / 11


def test_contract_sums_each_year_and_recomputes_call_source(log):  # noqa: F811
    db, add, _, settings = log
    contract = replace(
        read_contract(db, settings),
        start_date=date(2023, 1, 1),
        length_years=2,
        yearly_target=D(260),
        benchmark_weekly=D(8),
    )
    for m in range(1, 13):
        add(f"2023-{m:02}-05", "Colonoscopy | snare")
    db.executemany(
        "INSERT INTO call_weeks VALUES (?)", [("2023-01-01",), ("2024-01-01",)]
    )
    report, view = summary(log, contract, "contract", date(2024, 1, 2))
    assert report.month.calls == D("6.69")
    mixed, chart = summary(
        log, replace(contract, benchmark_weekly=None), "contract", date(2024, 1, 2)
    )
    assert mixed.month.calls == D("0.69") and mixed.month.missing_calls == 1
    assert mixed.ytd.missing_calls == 0
    assert mixed.month.total == chart.pace.points[-1][0] == D("48.69")
    assert view.pace.expected == D(260) + D(520) / 262
    assert view.pace.target == 520
    assert view.pace.points[-1][0] == report.month.total == D("54.69")


def visit(db, contract, day):
    book = load_visits(SAMPLE / "catalog/visits.csv")
    entry = VisitInput(day, "office", "new", "time", "other", minutes=10)
    save_visit(
        db,
        entry,
        evaluate(db, book, contract, entry),
        1,
        "month" if len(day) == 7 else "day",
    )


@pytest.mark.parametrize("with_days", [False, True])
def test_edges_of_period_all_sources_split_case_and_stacks(log, with_days):  # noqa: F811
    db, add, catalog, settings = log
    contract = replace(
        read_contract(db, settings),
        hospital_weekly=D(8),
        start_month=2,
        credit_mode="modifier_adjusted",
        credit_date_basis="claim_posted",
        rate_per_wrvu=D(5),
        incentive=D("0.02"),
        yearly_target=D(262),
    )
    left, right = ("2024-02-01", "2024-04-19") if with_days else ("2024-02", "2024-04")
    split = add("2023-12-12", "Colonoscopy | token | snare")
    for day in ("2024-01-31", left, right, "2024-04-20"):
        key = add(day if with_days or len(day) == 10 else day + "-01")
        db.execute("UPDATE cases SET service_date=? WHERE case_id=?", (day, key))
        visit(db, contract, day)
        db.execute("INSERT INTO call_weeks VALUES (?)", (day,))
        db.commit()
    add("2024-04-08", status="review_later")
    add("2024-04-08", status="draft")
    db.execute("INSERT INTO hospital_imports DEFAULT VALUES")
    db.executemany(
        """INSERT INTO hospital_lines
        (import_id,service_date,site,billed_code,modifiers,units,wrvu,claim_posted)
        VALUES (1,'2023-12-12','','Z0002','[]',1,'0',?),
               (1,'2023-12-12','','Z0004','[]',1,'0',?)""",
        [(left, right)],
    )
    today = date(2024, 4, 19)
    report, view = summary(log, contract, "quarter", today)
    assert report.month.case_count == 3 and len(report.rows) == 5
    assert (
        report.month.cases == 7
        and report.month.visits == 4
        and report.month.calls == 12
    )
    assert report.month.total == report.ytd.total == 23
    assert [c.credit for c in report.rows if c.case_id == split] == [5]
    assert view.value == D("117.30")
    assert view.weekly is with_days
    assert sum(b.total for b in view.bars) == view.pace.points[-1][0] == 23
    assert sum(b.dollars for b in view.bars) == view.value
    assert all(sum(b.parts.values()) == b.total for b in view.bars)
    assert set(view.legend) == {"colon", "visits", "calls"}
    if with_days:
        assert view.bars[0].first == date(2024, 2, 1)
        assert view.bars[0].last == date(2024, 2, 4)
        assert view.bars[-1].last == today
        assert all(b.first.weekday() == 0 for b in view.bars[1:])
        assert all(b.last.weekday() == 6 for b in view.bars[:-1])
    else:
        assert [b.total for b in view.bars] == [10, 0, 13]
        assert view.pace.points[28][0] == 0 and view.pace.points[29][0] == 10
        assert view.pace.points[-2][0] == 10
        assert month_report(db, "2024-02", contract, catalog).month.total == 10
    feb, _ = summary(log, contract, "month", today, "2024-02")
    assert feb.month.cases == 2 and feb.month.case_count == 2

    # Each month gets its own lines, visits and weeks. The period counts the split case once.
    save_month(db, "2024-02", "2", "9", "1")
    save_month(db, "2024-04", "1", "14", "1")
    hospital = summary(log, contract, "quarter", today)[0].hospital
    assert hospital.month.log_cases == 3 and hospital.month.visit_gap == 0
    assert hospital.difference.log == 23 and hospital.difference.gap == 0
    assert hospital.rows["2024-02"].difference.gap == 1
    assert hospital.rows["2024-04"].difference.gap == -1

    # A case without a type belongs in the bars where its lines posted.
    db.execute("UPDATE cases SET family='' WHERE case_id=?", (split,))
    report, _ = summary(log, contract, "quarter", today)
    span = Span.select("quarter", contract, today)
    other = charts(report, span, contract, ("other",))
    assert [b.total for b in other.bars if b.total] == [1, 4]
    assert [[c.case_id for c in b.other] for b in other.bars if b.other] == [
        [split],
        [split],
    ]


def test_type_filters_use_dated_credit_and_round_each_selection_once(log):  # noqa: F811
    db, add, _, settings = log
    contract = replace(
        read_contract(db, settings),
        start_date=date(2023, 5, 1),
        length_years=2,
        yearly_target=D(262),
        rate_per_wrvu=D("3.25"),
        incentive=D("0.02"),
        hospital_weekly=D(8),
    )
    for day in ("2023-06-03", "2023-12-02", "2024-01-02", "2024-02-01", "2024-02-10"):
        add(day)
        add(day, "Flex sig")
        add(day, "EGD")
    add("2024-02-01", "Flex sig", status="draft")
    db.execute("UPDATE case_lines SET wrvu_full='0.075'")
    visit(db, contract, "2024-02-08")
    db.execute("INSERT INTO call_weeks VALUES ('2024-02-12')")

    for period in ("month", "quarter", "half", "year", "contract"):
        report, whole = summary(log, contract, period)
        span = Span.select(period, contract, TODAY)
        assert set(whole.legend) == {"colon", "sig", "egd", "visits", "calls"}
        for types in ((), ("sig",), ("colon", "sig"), ("visits", "calls")):
            view = charts(report, span, contract, types)
            assert view.pace == whole.pace and view.value == whole.value
            assert set(view.legend) == set(types or whole.legend)
            if not types:
                expected = report.month.total
            elif "visits" in types:
                expected = report.month.visits + report.month.calls
            else:
                expected = sum(
                    c.credit
                    for c in report.rows
                    if c.status == "confirmed" and c.family in types
                )
            assert sum(b.total for b in view.bars) == expected
            assert view.peak == max(b.total for b in view.bars)
            assert sum(b.display for b in view.bars) == rounded(expected)
            assert sum(b.dollars for b in view.bars) == rounded(
                expected * contract.effective_rate
            )
            for bar in view.bars:
                assert sum(dict(bar.breakdown(False)).values()) == bar.display
                assert sum(dict(bar.breakdown(True)).values()) == bar.dollars


@pytest.fixture
def web(client, monkeypatch):  # noqa: F811
    monkeypatch.setattr(month, "local_today", lambda: TODAY)
    return client


def test_navigation_settings_periods_detail_pages_and_future_contract(web):
    assert 'href="/summary"' in web.get("/review").text
    page = web.get("/summary")
    assert "Add your rate" in page.text and "Contract</a>" not in page.text
    assert "Feb 1 – Feb 15, 2024" in page.text
    assert web.get("/summary?period=quarter&month=2023-12").is_success
    assert web.get("/summary?period=bad").status_code == 400
    settings = web.post(
        "/settings/contract",
        data={
            "start_date": "2024-07-01",
            "length_years": "2",
            "yearly_target": "500",
            "rate_per_wrvu": "10",
            "base_salary": "900",
            "incentive": "0.01",
        },
    )
    assert "Use the number in your contract" in settings.text
    future = web.get("/summary?period=contract")
    assert "Starts on" in future.text and "Pace to target" not in future.text
    page = web.get("/summary?period=year")
    assert "Projected" in page.text and "Year to date" in page.text
    assert "Pace to target" in page.text and "<svg" in page.text
    assert "stroke-dasharray" in page.text and "Show more" not in page.text
    for path, content in (
        ("pay", "Break-even"),
        ("hospital", "Hospital cases"),
        ("weeks", "My call week starts on"),
        ("detail", "Most frequent codes"),
        ("print", "Procedure summary"),
    ):
        child = web.get(f"/summary/{path}?period=quarter&month=2023-12")
        assert (
            child.is_success
            and content in child.text
            and "Oct 1 – Dec 31, 2023" in child.text
        )
        assert ("My call week starts on" in child.text) == (path == "weeks")
    assert web.get("/month?month=2023-10").is_success


def test_date_switch_applies_immediately_and_survives_restart(web, project):  # noqa: F811
    data = dict(form("Colonoscopy"), service_date="2024-02-10")
    web.post("/add", data=data)
    assert "Save full dates from now on" in web.get("/summary").text
    page = web.post("/summary/dates?period=year")
    assert page.url.path == "/summary" and "Year to date" in page.text
    assert "Save full dates from now on" not in page.text
    assert "saved to the day" in web.get("/add").text
    web.post("/add", data=data)
    root, path = project
    with TestClient(create_app(path, root=root)) as restarted:
        assert "saved to the day" in restarted.get("/add").text
    with connect(path) as db:
        assert [
            row[0]
            for row in db.execute("SELECT service_date FROM cases ORDER BY case_id")
        ] == ["2024-02", "2024-02-10"]


def test_review_forms_refresh_summary_preserve_state_and_undo(web, project):  # noqa: F811
    web.post("/add", data=dict(form("Colonoscopy"), service_date="2024-02-10"))
    with connect(project[1]) as db:
        db.execute("UPDATE cases SET status='confirmed'")
    web.post(
        "/add", data=dict(form("Flex sig"), context="sig", service_date="2024-02-10")
    )
    web.post("/settings/contract", data={"yearly_target": "262", "rate_per_wrvu": "10"})
    url = "/summary?period=year&sort=credit&order=asc&status=all&limit=100&types=colon&edit=1"
    page = web.get(url, headers=HX)
    assert 'id="edit-1"' in page.text and 'id="summary"' in page.text
    assert "Saving changes takes this case out" in page.text

    def submit(page, operation, data):
        action = unescape(
            re.search(rf'action="(/review/1/{operation}[^"]*)"', page.text)[1]
        )
        assert "types=colon" in action
        response = web.post(action, data=data, headers=HX)
        assert response.is_success and 'id="summary"' in response.text
        assert (
            "sort=credit" in response.text
            and "order=asc" in response.text
            and "rows=100" in response.text
        )
        return response

    revision = re.search('name="revision" value="(.*?)"', page.text)[1]
    fields = {
        "revision": revision,
        "site_id": "1",
        "service_date": "2024-02",
        "text": "Colonoscopy",
    }
    staged = submit(page, "edit", dict(fields, intent="add", query="double tok"))
    assert 'name="action" value="stamp"' in staged.text and 'id="edit-1"' in staged.text
    changed = submit(
        staged, "edit", dict(fields, intent="save", text="Colonoscopy | token")
    )
    assert changed.context["report"].month.total == 0
    assert changed.context["view"].pace.gap == -34
    assert 'id="edit-1"' in changed.text and "Undo" in changed.text
    restored = submit(changed, "undo", {"undo": changed.context["undo"]["token"]})
    assert restored.context["report"].month.total == 1
    assert restored.context["view"].pace.gap == -33
    assert restored.context["view"].bars[-1].total == 1
    delete = web.get(url.replace("edit=", "delete="), headers=HX)
    assert "Keep it" in delete.text and "Delete case" in delete.text
    stale = submit(delete, "delete", {"revision": "-1", "confirmation": "old"})
    assert 'id="case-1"' in stale.text and 'role="alert"' in stale.text
    assert "Keep it" in stale.text and stale.context["report"].month.total == 1
    deleted = submit(
        delete,
        "delete",
        {
            k: re.search(f'name="{k}" value="(.*?)"', delete.text)[1]
            for k in ["revision", "confirmation"]
        },
    )
    assert deleted.context["report"].month.total == 0
    assert deleted.context["options"]["types"] == ""
    assert [row.family for row in deleted.context["rows"]] == ["sig"]


def test_year_with_1500_cases_is_one_pass_and_paged(web, project, monkeypatch):  # noqa: F811
    with connect(project[1]) as db:
        db.executemany(
            """INSERT INTO cases
            (service_date,site_id,family,raw_text,status,flag_level,release,credit_mode,details)
            VALUES (?,1,'colon',?,?,'clear','SAMPLE','full','[]')""",
            [
                (
                    (date(2023, 1, 1) + timedelta(days=i % 365)).isoformat(),
                    f"Shape {i:04}",
                    "draft" if i % 3 == 0 else "confirmed",
                )
                for i in range(1500)
            ],
        )
        db.execute("""INSERT INTO case_lines
            (case_id,code,modifiers,units,wrvu_full,wrvu_adjusted,release,origin,action_id,label,flag_level)
            SELECT case_id,'Z0001','[]',1,'1','1','SAMPLE','suggested','piece','Shape','clear' FROM cases""")
    web.post(
        "/settings/contract",
        data={"yearly_target": "1200", "rate_per_wrvu": "10", "base_salary": "9000"},
    )
    queries = []
    original = sqlite3.connect

    def traced(*args, **kwargs):
        db = original(*args, **kwargs)
        db.set_trace_callback(queries.append)
        return db

    monkeypatch.setattr(sqlite3, "connect", traced)
    url = "/summary?period=year&month=2023-12"
    start = perf_counter()
    page = web.get(url)
    print(f"Summary GET, 1500 synthetic cases: {perf_counter() - start:.3f}s")
    for table in (
        "cases",
        "case_lines",
        "visits",
        "call_weeks",
        "hospital_months",
        "fee_schedule",
    ):
        assert (
            sum(
                bool(re.search(rf"\b(?:FROM|JOIN) {table}\b", q, re.IGNORECASE))
                for q in queries
            )
            == 1
        )
    assert page.context["report"].month.total == 1000
    assert "Confirmed cases<strong>1,000</strong>" in page.text
    assert "Cases <span>1,500</span>" in page.text
    assert page.text.count("data-case-row=") == 10 and "Show more" not in page.text
    assert "Page 1 of 150" in page.text
    more = web.get(url + "&limit=100&sort=case&order=desc&status=review")
    assert more.text.count("data-case-row=") == 100 and "Shape 1497" in more.text
    assert "Shape 1499" not in more.text
    assert 'aria-sort="descending"' in more.text and "order=asc" in more.text


def test_page_boundaries_at_each_row_size(web, project):  # noqa: F811
    with connect(project[1]) as db:
        previous = 0
        for count in (0, 1, 10, 11, 101):
            db.executemany(
                """INSERT INTO cases
                (service_date,site_id,family,raw_text,status,flag_level,release,credit_mode,details)
                VALUES ('2024-02',1,'sig',?,'confirmed','clear','SAMPLE','full','[]')""",
                [(f"Shape {i}",) for i in range(previous, count)],
            )
            db.commit()
            previous = count
            for size in (10, 25, 50, 100):
                page = web.get(f"/summary?rows={size}&page=999&order=asc")
                pages = (count + size - 1) // size
                assert page.context["pages"] == pages
                assert page.context["options"]["page"] == max(1, pages)
                assert [c.case_id for c in page.context["rows"]] == list(
                    range(max(0, pages - 1) * size + 1, count + 1)
                )
                if count:
                    assert f"Page {pages} of {pages}" in page.text
                else:
                    assert "No cases in this selection" in page.text


def test_rows_persist_locally_and_page_follows_filter_sort_and_edit(web, project):  # noqa: F811
    web.post("/add", data=dict(form("Colonoscopy\n" * 12), service_date="2024-01-01"))
    web.post(
        "/add", data=dict(form("Flex sig"), context="sig", service_date="2024-02-02")
    )
    with connect(project[1]) as db:
        db.execute("UPDATE cases SET status='confirmed' WHERE case_id <= 10")
    url = "/summary?period=year&order=asc&types=colon"
    page = web.get(url + "&page=2")
    assert [c.case_id for c in page.context["rows"]] == [11, 12]
    assert page.context["count"] == 12 and "Page 2 of 2" in page.text
    assert "Page 1 of 1" in web.get(url + "&status=review&page=2").text
    for link in re.findall(r'href="(/summary\?[^"]+?)#cases"', page.text):
        assert "page=1" in link and "types=colon" in link
    assert 'name="types" value="colon"' in page.text
    assert page.context["options"]["rows"] == 10
    assert "Page 1 of 2" in web.get(page.context["link"](sort="type")).text
    edited = web.get(url + "&edit=1")
    changed = web.post(
        "/review/1/edit" + edited.context["return_query"],
        data={
            "revision": edited.context["card"]["revision"],
            "site_id": "1",
            "text": "Colonoscopy",
            "intent": "save",
            "service_date": "2024-02",
        },
        headers=HX,
    )
    assert "Page 2 of 2" in changed.text and 'id="edit-1"' in changed.text
    assert [c.case_id for c in changed.context["rows"]] == [12, 1]
    restored = web.post(
        "/review/1/undo" + changed.context["undo_query"],
        data={"undo": changed.context["undo"]["token"]},
        headers=HX,
    )
    assert "Page 1 of 2" in restored.text and 'id="edit-1"' in restored.text
    assert restored.context["options"]["types"] == "colon"
    rows_url = page.context["link"]("rows")
    larger = web.post(rows_url, data={"rows": "25"})
    assert larger.context["count"] == 12 and "Page 1 of 1" in larger.text
    assert larger.context["options"]["rows"] == 25
    assert web.post(rows_url, data={"rows": "0"}).status_code == 400
    root, path = project
    with TestClient(create_app(path, root=root)) as restarted:
        assert restarted.get("/summary").context["options"]["rows"] == 25
        assert restarted.get("/summary?limit=150").context["options"]["rows"] == 100
        assert restarted.get("/summary").context["options"]["rows"] == 25


def test_filter_choices_navigation_and_period_cards(web, project):  # noqa: F811
    for family, when in [
        ("sig", "2024-01-05"),
        ("colon", "2024-02-01"),
        ("egd", "2024-02-02"),
    ]:
        web.post("/add", data=dict(form("token"), context=family, service_date=when))
    with connect(project[1]) as db:
        db.execute("UPDATE cases SET status='confirmed' WHERE family!='egd'")
        db.execute("INSERT INTO call_weeks VALUES ('2024-02-01')")
    web.post(
        "/settings/contract",
        data={"rate_per_wrvu": "3", "hospital_weekly": "8", "yearly_target": "262"},
    )
    url = "/summary?period=year"
    page = web.get(url + "&types=colon&types=sig&types=unknown", headers=HX)
    assert page.context["options"]["types"] == "colon,sig"
    assert [r.family for r in page.context["rows"]] == ["colon", "sig"]
    assert "Colonoscopy, Flex sig" in page.text and "unknown" not in page.text
    assert set(page.context["view"].legend) == {"colon", "sig"}
    assert page.context["view"].pace == web.get(url).context["view"].pace
    assert 'value="egd"' in page.text and 'value="calls"' in page.text
    assert page.context["report"].month.calls == 6
    assert (
        "1 week marked · 6.00 wRVUs" in page.text
        and "No hospital report yet" in page.text
    )
    order = [
        "summary-stats",
        "Pace to target",
        "credit-bars",
        "Hospital check",
        "Call weeks</h2>",
        'id="cases"',
        "/summary/pay",
        "/summary/detail",
    ]
    positions = [page.text.index(label) for label in order]
    assert positions == sorted(positions)
    link = page.context["link"]
    for options in ({"units": "dollars"}, {"sort": "type"}, {"status": "review"}):
        assert web.get(link(**options)).context["options"]["types"] == "colon,sig"
    assert web.get(link(period="month")).context["options"]["types"] == "colon"
    assert web.get(url + "&types=unknown").context["options"]["types"] == ""
    assert web.get(url + "&types=colon,egd,sig,calls").context["options"]["types"] == ""
    assert web.get(url + "&types=sig&all_types=1").context["options"]["types"] == ""
    assert "3 case types" in web.get(url + "&types=sig,colon,calls").text
    calls = web.get(url + "&types=calls")
    assert (
        calls.context["rows"] == []
        and sum(b.total for b in calls.context["view"].bars) == 6
    )
    back = web.get(link("hospital")).context["link"]()
    assert web.get(back).context["options"]["types"] == "colon,sig"
    web.post(link("hospital"), data={"month": "2024-01", "case_count": 1, "wrvu": "3"})
    filtered = web.get(back).text
    assert "1 of 2 months reported" in filtered and "hospital-bar" not in filtered


def test_other_tooltip_counts_distinct_cases_and_escapes_notes(web, project):  # noqa: F811
    web.post("/summary/dates")
    for day in ("05", "08", "06", "07", "13"):
        web.post(
            "/add",
            data=dict(
                form("Colonoscopy | token | snare"), service_date=f"2024-02-{day}"
            ),
        )
    with connect(project[1]) as db:
        db.execute("""UPDATE cases SET family='', status='confirmed',
                       raw_text='<tag> Shape ' || case_id || ' & another ' || printf('%060d',0) || ' tail'""")
        db.execute("UPDATE cases SET family='unrecognized' WHERE case_id=5")
    page = web.get("/summary")
    tooltips = re.findall(r'role="tooltip">(.*?)</li>', page.text, re.DOTALL)
    assert "4 cases" in tooltips[1] and "and 1 more" in tooltips[1]
    assert re.findall(r"Shape (\d+)", tooltips[1]) == ["1", "3", "4"]
    assert "Feb 5, 2024" in tooltips[1] and "&lt;tag&gt; Shape 1 &amp;" in tooltips[1]
    assert "tail" not in tooltips[1] and "<tag>" not in page.text
    assert "1 case" in tooltips[2] and "Shape 5" in tooltips[2]
    assert not any(
        "Shape" in attr
        for attr in re.findall(r'(?:href|action|hx-get)="([^"]*)"', page.text)
    )


def test_detail_posts_stay_in_period_and_print_does_not_leak_money(web):
    options = "?period=quarter&month=2023-12"
    web.post(
        "/settings/contract",
        data={"rate_per_wrvu": "10", "base_salary": "9000", "hospital_weekly": "4"},
    )
    calls = web.post("/summary/weeks" + options, data={"week_start": "2023-10-15"})
    assert (
        calls.context["report"].month.total == 3
        and "Oct 1 – Dec 31, 2023" in calls.text
    )
    for month_name in ("2023-10", "2023-12"):
        page = web.post(
            "/summary/hospital" + options,
            data={"month": month_name, "case_count": 0, "wrvu": "1"},
        )
        assert (
            page.context["month"] == month_name and page.url.path == "/summary/hospital"
        )
    assert page.context["report"].hospital.month.full.gap == 1
    assert "2023-11" in page.context["report"].hospital.missing_months
    assert "Edit" in page.text and "Hospital wRVUs" in page.text
    for include in (False, True):
        printed = web.get(
            "/summary/print" + options + ("&include_pay=1" if include else "")
        )
        assert (
            "Complex cases" in printed.text
            and "What the hospital reported" in printed.text
        )
        assert ("$10.00" in printed.text) == include


def test_short_first_month_and_weekend_start(log):  # noqa: F811
    db, add, _, settings = log
    contract = replace(
        read_contract(db, settings),
        start_date=date(2024, 1, 20),
        length_years=1,
        rate_per_wrvu=D(5),
        base_salary=D(1310),
    )
    add("2024-01-19")
    add("2024-01-20")
    add("2024-01-21")
    report, view = summary(log, contract, "contract", date(2024, 1, 21))
    assert report.month.total == 2 and report.ytd.total == 3
    assert view.pace.target == D(247) + D(262) * 13 / 261
    assert (
        view.pace.expected == 0
        and view.pace.average is None
        and view.pace.projected is None
    )
    assert report.pay.month_line == 0 and report.pay.month_gap == view.pace.gap == 2
    assert report.trend[-1][1] == 2


def test_fractional_credit_display_and_missing_call_credit(log):  # noqa: F811
    db, add, _, settings = log
    for day in (1, 8):
        add(f"2024-02-{day:02}")
    db.execute("UPDATE case_lines SET wrvu_full='0.075'")
    contract = replace(
        read_contract(db, settings), rate_per_wrvu=D(1), yearly_target=D(262)
    )
    report, view = summary(log, contract)
    assert sum(b.display for b in view.bars) == report.month.total == D("0.15")
    assert sum(b.dollars for b in view.bars) == view.value == D("0.15")
    db.execute("INSERT INTO call_weeks VALUES ('2024-02')")
    report, view = summary(log, contract)
    assert report.month.total == view.value == view.pace.points[-1][0] == D("0.15")
    assert report.month.missing_calls == 1 and report.trend[-1][1] == D("0.15")
    assert view.missing_days and not view.weekly


def test_bar_breakdowns_add_up_after_rounding(web, project):  # noqa: F811
    web.post("/summary/dates")
    for day in ("01", "08"):
        web.post("/add", data=dict(form("Colonoscopy"), service_date=f"2024-02-{day}"))
    with connect(project[1]) as db:
        db.execute("UPDATE cases SET status='confirmed'")
        db.execute("UPDATE case_lines SET wrvu_full='0.075'")
    web.post("/settings/contract", data={"rate_per_wrvu": "3"})
    for unit, expected in (("work", ["0.08", "0.07"]), ("dollars", ["0.23", "0.22"])):
        page = web.get("/summary?units=" + unit)
        bars = page.text.split('class="credit-bars"')[1].split("</ul>")[0]
        for amount in expected:
            assert bars.count(amount) == 2  # Label and single-type breakdown.


def test_type_dropdown_keyboard_mouse_and_small_screen(web):
    from test_review_card import reading_page

    for family in ("colon", "sig", "egd"):
        web.post(
            "/add", data=dict(form("Shape"), context=family, service_date="2024-02-02")
        )
    with reading_page(web) as page:
        page.set_viewport_size({"width": 390, "height": 800})
        page.goto("http://testserver/summary")
        menu = page.locator("#case-types")
        toggle = menu.locator("summary")
        toggle.focus()
        page.keyboard.press("Enter")
        assert not menu.get_by_role("button", name="Show").is_visible()

        def tick(name, expected, count):
            box = menu.get_by_role("checkbox", name=name, exact=True)
            box.press("Space")
            page.wait_for_selector(
                f'#summary:not(.htmx-settling) #case-types[open] summary:text-is("{expected}")'
            )
            assert box.evaluate("el => el === document.activeElement")
            assert page.locator("[data-case-row]").count() == count
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            assert menu.get_by_label("All case types").is_checked() == (
                expected == "All case types"
            )

        tick("Colonoscopy", "Colonoscopy", 1)
        tick("Flex sig", "Colonoscopy, Flex sig", 2)
        tick("EGD", "All case types", 3)
        tick("Flex sig", "Flex sig", 1)
        tick("Flex sig", "All case types", 3)
        tick("EGD", "EGD", 1)
        tick("All case types", "All case types", 3)
        page.keyboard.press("Escape")
        assert toggle.evaluate(
            "el => el === document.activeElement && !el.parentElement.open"
        )
        toggle.click()
        page.locator("#credit-bars h2").click()
        assert not menu.evaluate("el => el.open")
        page.get_by_label("Rows", exact=True).select_option("25")
        page.wait_for_selector(
            'select[name=rows] option[value="25"][selected]', state="attached"
        )

        # Exercise the plain GET with the initially checked All still present.
        page.route("**/static/*.js", lambda route: route.fulfill(body=""))
        page.goto("http://testserver/summary")
        toggle.click()
        menu.get_by_label("Flex sig").check()
        menu.get_by_role("button", name="Show").click()
        assert toggle.inner_text() == "Flex sig"
        assert page.locator("[data-case-row]").count() == 1
        toggle.click()
        menu.get_by_label("All case types").check()
        menu.get_by_role("button", name="Show").click()
        assert toggle.inner_text() == "All case types"
        assert page.locator("[data-case-row]").count() == 3


@pytest.mark.parametrize("width", [390, 1280])
def test_editor_focus_in_browser(web, project, width):  # noqa: F811
    """Optional Playwright check. The test client handles every request locally."""
    from test_review_card import reading_page

    web.post("/add", data=dict(form("Colonoscopy\n" * 12), service_date="2024-01-02"))
    with connect(project[1]) as db:
        db.execute("UPDATE cases SET status='confirmed'")
    web.post("/settings/contract", data={"yearly_target": "262", "rate_per_wrvu": "10"})
    with reading_page(web) as page:
        page.set_viewport_size({"width": width, "height": 800})
        page.goto("http://testserver/summary?period=year&sort=date&order=asc")

        def fits():
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")

        fits()
        assert page.locator(".pace figure").evaluate("""figure => {
            const size = getComputedStyle(figure.querySelector("figcaption")).fontSize;
            return [...figure.querySelectorAll(".pace-label")].length === 4 &&
              [...figure.querySelectorAll(".pace-label")].every(label =>
                getComputedStyle(label).fontSize === size);
        }""")
        page.locator("#row-9 button").click()

        def check(move):
            page.wait_for_selector(f'#summary[data-move="{move}"]:not(.htmx-settling)')
            fits()
            assert page.locator("#case-9").evaluate("""card => {
                const header = document.querySelector(".case-tools").getBoundingClientRect();
                const row = document.querySelector("#row-9").getBoundingClientRect();
                const field = document.activeElement.getBoundingClientRect();
                return card.contains(document.activeElement) && row.top >= header.bottom - 1 &&
                    field.top >= row.bottom - 1 && field.bottom <= innerHeight;
            }""")

        check("edit")
        page.locator("#case-9 [value=reset]").click()
        page.wait_for_selector("#case-9 [name=reset]", state="attached")
        check("edit")
        page.locator("#case-9 input[name=service_date]").fill("2024-02")
        page.locator("#case-9 button[value=save]").click()
        check("saved")
        assert "Page 2 of 2" in page.locator("#cases").inner_text()
        page.locator("[data-undo]").click()
        check("undo")
        assert "Page 1 of 2" in page.locator("#cases").inner_text()
        page.locator("#case-9 .danger").first.click()
        check("delete")
        page.get_by_role("button", name="Keep it").click()
        check("edit")
        page.locator("#case-9 .danger").first.click()
        check("delete")
        page.get_by_role("button", name="Delete case", exact=True).click()
        page.wait_for_selector('#summary[data-move="deleted"]:not(.htmx-settling)')
        assert page.locator("#row-10 button").evaluate("e=>e===document.activeElement")
        fits()


def test_past_contract_stops_on_its_final_day(log):  # noqa: F811
    db, add, _, settings = log
    contract = replace(
        read_contract(db, settings),
        start_date=date(2023, 2, 14),
        length_years=1,
        base_salary=D(262),
        rate_per_wrvu=D(1),
    )
    add("2024-02-13")
    add("2024-02-14")
    report, view = summary(log, contract, "contract")
    assert report.period.through == date(2024, 2, 13)
    assert report.ytd.total == report.month.total == 1
    assert report.pay.month_gap == view.pace.gap


def test_moving_out_of_filter_keeps_undo_and_date_change_out_of_old_total(web, project):  # noqa: F811
    web.post(
        "/add", data=dict(form("Colonoscopy\nColonoscopy"), service_date="2024-02-05")
    )
    with connect(project[1]) as db:
        db.execute("UPDATE cases SET status='confirmed'")
    page = web.get("/summary?status=confirmed&sort=case&edit=2")
    action = unescape(re.search(r'action="(/review/2/edit[^"]*)"', page.text)[1])
    values = {
        "revision": page.context["card"]["revision"],
        "site_id": "1",
        "text": "Colonoscopy",
        "intent": "save",
        "service_date": "2024-01",
    }
    changed = web.post(action, data=values, headers=HX)
    assert [c.case_id for c in changed.context["rows"]] == [1]
    assert changed.context["focus"] == 1 and changed.context["undo"]["id"] == 2
    assert changed.context["report"].month.total == 1
    undo = unescape(re.search(r'action="(/review/2/undo[^"]*)"', changed.text)[1])
    restored = web.post(
        undo, data={"undo": changed.context["undo"]["token"]}, headers=HX
    )
    assert restored.context["report"].month.total == 2
    assert restored.context["focus"] == 2 and restored.context["card"]["editing"]
    assert restored.context["options"]["status"] == "confirmed"


def test_rate_without_salary_and_dollar_switch(web, project):  # noqa: F811
    web.post("/add", data=dict(form("Colonoscopy"), service_date="2024-02-05"))
    with connect(project[1]) as db:
        db.execute("UPDATE cases SET status='confirmed'")
    web.post("/settings/contract", data={"rate_per_wrvu": "2.5", "incentive": "0.05"})
    page = web.get("/summary")
    assert (
        "$2.63" in page.text and "#12A594" in page.text and "#5B6FE0" not in page.text
    )
    assert "Add a yearly target" in page.text and "Pace to target" not in page.text
    money = web.get("/summary?units=dollars")
    assert "type-legend" not in money.text and "$2.63" in money.text
    assert (
        'aria-label="Monthly dollars"' in money.text and 'role="tooltip"' in money.text
    )


def test_summary_uses_readable_dates_but_sorts_by_saved_date(web):
    web.post("/add", data=dict(form("Colonoscopy"), service_date="2023-12-11"))
    web.post("/summary/dates")
    for day in ("2023-02-12", "2023-02-02"):
        web.post("/add", data=dict(form("Colonoscopy"), service_date=day))
    url = "/summary?period=year&month=2023-12&sort=date&order="
    labels = ["Feb 2, 2023", "Feb 12, 2023", "Dec 2023"]
    for order, expected in (("asc", labels), ("desc", labels[::-1])):
        table = web.get(url + order).text.split('id="cases"')[1]
        assert (
            re.findall(r'data-case-row="\d+">\s*<td role="cell">([^<]+)', table)
            == expected
        )


def test_future_call_does_not_change_pace_pay_or_chart(log):  # noqa: F811
    db, add, _, settings = log
    add("2024-02-01")
    contract = replace(
        read_contract(db, settings),
        call_week_wrvu=D("9.125"),
        rate_per_wrvu=D(10),
        base_salary=D(100),
    )
    before, chart = summary(log, contract, "year")
    db.execute("INSERT INTO call_weeks VALUES ('2024-02-16')")
    after, future_chart = summary(log, contract, "year")
    assert (after.month, after.ytd, after.pay, future_chart) == (
        before.month,
        before.ytd,
        before.pay,
        chart,
    )
    started, _ = summary(log, contract, "year", date(2024, 2, 16))
    assert started.month.calls == D("9.125")


def test_missing_call_notices_and_shared_value(web):
    web.post("/settings/contract", data={"rate_per_wrvu": "60", "base_salary": "1000"})
    web.post(
        "/summary/hospital", data={"month": "2024-02", "case_count": "1", "wrvu": "5"}
    )
    web.post("/summary/weeks", data={"week_start": "2024-02-05"})
    notice = "1 call week is not counted yet"
    for path in ("", "/pay", "/detail", "/hospital", "/print?include_pay=1"):
        page = web.get("/summary" + path)
        assert (
            page.text.count(notice)
            == page.text.count('class="resolve check call-notice"')
            == 1
        )
        assert page.text.count("Set its value") == (not path.startswith("/print"))
        if not path:
            assert "1 week marked · not counted yet" in page.text
            assert (
                page.text.index("summary-stats")
                < page.text.index(notice)
                < page.text.index("credit-bars")
            )
            assert "Open Call weeks" in page.text
        if path == "/hospital" or path.startswith("/print"):
            assert "−$300.00" in page.text
    trend = web.get("/summary/detail").text.split('class="trend"')[1]
    assert "1 not counted yet" in trend and "Set its value" not in trend
    for path in ("/month", "/month/print"):
        assert web.get(path + "?month=2024-02").text.count(notice) == 1
    web.post(
        "/settings/contract", data={"hospital_weekly": "10", "call_week_wrvu": "7"}
    )
    assert web.get("/summary/weeks").context["report"].month.calls == 7
    page = web.post(
        "/summary/weeks", data={"operation": "value", "call_week_wrvu": "0"}
    )
    assert page.context["report"].month.calls == 0
    assert notice not in web.get("/summary").text
    assert (
        'name="call_week_wrvu" value="0"' in web.get("/settings?section=contract").text
    )
    assert (
        web.post(
            "/summary/weeks", data={"operation": "value", "call_week_wrvu": "-1"}
        ).status_code
        == 400
    )
    page = web.post("/summary/weeks", data={"operation": "value", "call_week_wrvu": ""})
    assert page.context["report"].month.calls == D("7.50")


def test_calendar_crossings_preference_overlap_and_legacy(web, project):  # noqa: F811
    url = "/summary/weeks?period=quarter&month=2023-12&calendar=2024-01"
    web.post("/settings/contract", data={"call_week_wrvu": "5"})
    page = web.post(url, data={"week_start": "2023-12-29"})
    assert "Oct 1 – Dec 31, 2023" in page.text
    assert page.context["report"].month.calls == 5
    assert web.get("/summary?month=2024-01").context["report"].month.calls == 0
    assert 'value="2023-12-25"' in page.text
    assert 'value="2024-01-01"' in page.text
    assert web.post(url, data={"week_start": "2024-01-04"}).status_code == 400
    page = web.post(url, data={"operation": "weekday", "first_weekday": "4"})
    assert page.text.count('aria-label="On call') == 2
    assert page.text.count('value="2023-12-29"') == 2
    assert page.text.count('aria-pressed="true"') == 2
    assert "Dec 2023 – Feb 2024" in page.text
    assert "December 2023" in page.text and "February 2024" in page.text
    assert "calendar=2024-04" in page.text
    page = web.post(url, data={"operation": "weekday", "first_weekday": "0"})
    assert page.text.count('class="call-day marked') >= 7
    overlap = web.post(url, data={"operation": "inspect", "week_start": "2024-01-01"})
    assert "Remove" in overlap.text and "Dec 29, 2023" in overlap.text
    assert "Jan 4, 2024" in overlap.text
    assert (
        web.post(url, data={"operation": "weekday", "first_weekday": "7"}).status_code
        == 400
    )
    with connect(project[1]) as db:
        assert (
            db.execute("SELECT week_start FROM call_weeks").fetchone()[0]
            == "2023-12-29"
        )
        db.execute("INSERT INTO call_weeks VALUES ('2024-01')")
    page = web.post(url, data={"operation": "remove", "week_start": "2023-12-29"})
    assert "2024-01" in page.text and "Month only" in page.text
    page = web.post(url, data={"operation": "remove", "week_start": "2024-01"})
    assert "Month only" not in page.text
    page = web.post("/summary/weeks", data={"week_start": "2024-02-19"}, headers=HX)
    assert "1 coming up" in page.text and page.context["report"].month.calls == 0
    assert "hx-post=" in page.text and 'id="call-weeks"' in page.text
    assert (
        "1 coming up"
        not in web.post(
            "/summary/weeks", data={"week_start": "2024-02-19", "operation": "remove"}
        ).text
    )


def test_future_week_keeps_default_month_on_known_credit(web):
    web.post("/settings/contract", data={"call_week_wrvu": "5"})
    web.post("/month/weeks", data={"week_start": "2024-01-29"})
    web.post("/month/weeks", data={"week_start": "2024-03-04"})
    page = web.get("/month")
    assert page.context["month"] == "2024-01"
    assert page.context["report"].month.total == 5
    assert "1 coming up" in page.text


def test_call_week_status_and_plural_notice(web):
    page = web.get("/summary/weeks")
    assert "0 weeks marked</p>" in web.get("/summary").text
    assert "0 call weeks so far</p>" in page.text and "0 coming up" not in page.text
    assert 'type="hidden" name="operation" value="weekday"' in page.text
    assert "Save day" in page.text
    for start in ("2024-02-05", "2024-02-12", "2024-02-19"):
        page = web.post("/summary/weeks", data={"week_start": start})
    assert "2 call weeks so far · 1 coming up" in page.text
    summary_page = web.get("/summary").text
    assert summary_page.count("2 call weeks are not counted yet") == 1
    assert summary_page.count("Set their value") == 1
    assert "2 weeks marked · not counted yet" in summary_page
    page = web.post(
        "/summary/weeks", data={"operation": "value", "call_week_wrvu": "8"}
    )
    assert "2 call weeks so far · 16.00 wRVUs · 1 coming up" in page.text
    assert "Fixed value · 8.00 wRVUs per week" in page.text
    page = web.post(
        "/summary/weeks", data={"operation": "value", "call_week_wrvu": "0"}
    )
    assert "2 call weeks so far · 1 coming up" in page.text
    assert "2 weeks marked · 0.00 wRVUs" in web.get("/summary").text


def test_call_week_card_with_only_some_weeks_valued(web, project):  # noqa: F811
    web.post(
        "/settings/contract", data={"start_date": "2023-01-01", "length_years": "2"}
    )
    with connect(project[1]) as db:
        db.executemany(
            """INSERT INTO cases
            (service_date,site_id,family,raw_text,status,flag_level,release,credit_mode,details)
            VALUES (?,1,'colon','Shape','confirmed','clear','SAMPLE','full','[]')""",
            [(f"2023-{m:02}-01",) for m in range(1, 13)],
        )
        db.execute("""INSERT INTO case_lines
            (case_id,code,modifiers,units,wrvu_full,wrvu_adjusted,release,origin,action_id,label,flag_level)
            SELECT case_id,'Z0001','[]',1,'52','52','SAMPLE','suggested','piece','Shape','clear' FROM cases""")
        db.executemany(
            "INSERT INTO call_weeks VALUES (?)", [("2023-01-02",), ("2024-01-01",)]
        )
    page = web.get("/summary?period=contract")
    assert "2 weeks marked · 9.00 wRVUs · 1 not counted yet" in page.text


@pytest.mark.parametrize(
    "mode,log_total,words,signed",
    [
        ("full", 6, "0.50 fewer", "+0.50"),
        ("modifier_adjusted", 5, "0.50 more", "-0.50"),
    ],
)
def test_hospital_check_agrees_across_views(
    web,
    project,  # noqa: F811
    mode,
    log_total,
    words,
    signed,
):
    web.post("/summary/dates")
    web.post("/settings/contract", data={"credit_mode": mode})
    for day, text in (
        ("2023-10-05", "Colonoscopy | token | snare"),
        ("2023-11-04", "Colonoscopy"),
    ):
        web.post("/add", data=dict(form(text), service_date=day))
    with connect(project[1]) as db:
        db.execute("UPDATE cases SET status='confirmed'")
    query = "?period=year&month=2023-12"
    path = "/summary/hospital" + query
    for m, value in (("10", "8.125"), ("12", "-2.625")):
        result = web.post(
            path, data={"month": "2023-" + m, "case_count": "1", "wrvu": value}
        )
        assert result.is_success
        assert result.history[0].headers["location"].endswith("#hospital-2023-" + m)
    h = result.context["report"].hospital
    assert h.month.log_cases == 1
    assert h.month.hospital_wrvu == D("5.50")
    rows = [row for row in h.rows.values() if row.entry]
    assert sum(row.difference.log for row in rows) == log_total
    assert sum(row.difference.gap for row in rows) == D(signed)
    assert f"The hospital has {words} wRVUs than your log" in result.text
    assert f"<td>{signed}</td>" in result.text
    assert "Oct 2023, Dec 2023" in result.text
    assert "-2.63" in result.text and 'width="-' not in result.text
    assert "$" not in result.text and "Worth checking first" not in result.text
    assert "Report month" not in result.text and "More detail" in result.text
    assert 'href="/month/lines?period=2023-12"' in result.text
    card = web.get("/summary" + query)
    assert (
        f"{words} than your log" in card.text and "2 of 12 months reported" in card.text
    )
    view = card.context["view"]
    assert view.peak == D("8.125")
    assert [b.hospital for b in view.bars if b.hospital] == rows
    assert card.text.count('class="hospital-bar"') == 2 and 'width="-' not in card.text
    assert "Hospital 8.13 wRVUs" in card.text and "Hospital -2.63 wRVUs" in card.text
    weekly = web.get("/summary?period=quarter&month=2023-12")
    assert weekly.context["view"].weekly and "hospital-bar" not in weekly.text
    assert (
        "2 of 3 months reported" in weekly.text and "Hospital</li>" not in weekly.text
    )
    assert (
        "2.63 fewer than your log" in card.text
        and "2.63 fewer than your log" in result.text
    )
    web.post("/settings/contract", data={"rate_per_wrvu": "10", "incentive": "0.05"})
    check = web.get(path)
    assert check.context["report"].pay is None
    assert "$5.00 at your rate" in check.text and "Gap at my rate" in check.text
    dollars = web.get("/summary" + query + "&units=dollars")
    assert "Hospital $81.25" in dollars.text and "Hospital −$26.25" in dollars.text
    assert "$26.25 less" in dollars.text
    assert dollars.context["view"].bars[9].dollars == log_total * 10
    assert "type-legend" in dollars.text and "Hospital</li>" in dollars.text
    printed = web.get("/summary/print" + query).text
    assert 'class="numbers hospital-gaps"' in printed and signed in printed
    assert "The hospital has" not in printed and "hospital-bar" not in printed


def test_hospital_partial_month_match_and_inline_error(web):
    web.post("/settings/contract", data={"start_date": "2023-12-16", "length_years": 1})
    path = "/summary/hospital?period=contract"
    page = web.get(path)
    assert re.findall(r'id="hospital-(\d{4}-\d{2})"', page.text) == [
        "2024-02",
        "2024-01",
        "2023-12",
    ]
    assert "Partial month" not in page.text
    assert page.text.count('class="hospital-editor" open') == 1
    assert 'class="hospital-editor" open' in page.text.split('id="hospital-2024-02"')[1]
    data = {
        "month": "2023-12",
        "case_count": "3",
        "wrvu": "0",
        "visit_count": "2",
        "source": "test",
    }
    saved = web.post(path, data=data)
    assert "The hospital and your log match" in saved.text
    assert "The hospital and your log match" in web.get("/summary?period=contract").text
    assert "Worth checking first" not in saved.text
    assert saved.text.count("Partial month") == 1
    assert "Partial month" in saved.text.split('id="hospital-2023-12"')[1]
    assert 'aria-label="Edit December 2023 report">Edit</summary>' in saved.text
    assert 'aria-label="Add January 2024 report">Add</summary>' in saved.text
    assert "The hospital and your log match" in web.get("/month?month=2023-12").text
    invalid = web.post(
        path, data=dict(data, wrvu="bad", visit_count="oops", source="A & B")
    )
    assert invalid.status_code == 400
    rest, row = invalid.text.split('id="hospital-2023-12"')
    row = row.split("</article>", 1)[0]
    assert 'class="hospital-editor" open' in row and "<details open>" in row
    assert "Enter wRVUs" in row and "Enter wRVUs" not in rest
    for value in ("3", "bad", "oops", "A &amp; B"):
        assert f'value="{value}"' in row and f'value="{value}"' not in rest
    assert web.get(path).context["report"].hospital.month.hospital_wrvu == 0


def test_hospital_checks_link_to_pending_and_unvalued_work(web, project):  # noqa: F811
    web.post("/add", data=dict(form("Colonoscopy\nEGD"), service_date="2024-02-05"))
    with connect(project[1]) as db:
        db.execute("UPDATE cases SET status='confirmed' WHERE case_id=2")
    web.post("/summary/weeks", data={"week_start": "2024-02-05"})
    page = web.post(
        "/summary/hospital",
        data={"month": "2024-02", "case_count": "1", "wrvu": "1"},
    )
    checks = page.text.split("Worth checking first")[1].split("More detail")[0]
    assert "1 case still to review" in checks and "status=review" in checks
    assert "1 line with no value" in checks and "#unvalued" in checks
    assert checks.count("1 call week is not counted yet") == 1
    assert "#call-value" in checks and "overlap" in checks
    assert page.text.count("Set its value") == 1
