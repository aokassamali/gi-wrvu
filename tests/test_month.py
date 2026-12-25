"""Month, call weeks and contract math use only invented figures."""

import json
from dataclasses import replace
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from giwrvu.catalog import load_catalog
from giwrvu.contract import Contract, read_contract, save_contract
from giwrvu.engine.pay import Period, pay
from giwrvu.engine.visits import VisitInput, evaluate, load_visits
from giwrvu.intake import connect, initialize, intake
from giwrvu.refdata.fee_schedule import load_fee_schedule
from giwrvu.reports.month import month_report
from giwrvu.settings import load_settings
from giwrvu.visits import save_visit

ROOT = Path(__file__).resolve().parents[1]
SAMPLE = ROOT / "sample"
D = Decimal


@pytest.fixture
def log(tmp_path):
    path = tmp_path / "log.db"
    load_fee_schedule(SAMPLE / "fee_schedule.csv", path, "SAMPLE")
    initialize(path)
    initialize(path)
    settings = replace(
        load_settings(ROOT, example=True), date_precision="day", credit_mode="full"
    )
    catalog = load_catalog(SAMPLE / "catalog")

    def add(when, text="Colonoscopy", status="confirmed", minutes=None):
        (key,) = intake(
            text,
            1,
            date.fromisoformat(when),
            database=path,
            catalog=catalog,
            settings=settings,
        ).case_ids
        with connect(path) as db:
            db.execute(
                "UPDATE cases SET status=?, duration_minutes=? WHERE case_id=?",
                (status, minutes, key),
            )
        return key

    with connect(path) as db:
        yield db, add, catalog, settings


def test_golden_month(log):
    db, add, catalog, settings = log
    case = json.loads((ROOT / "tests/golden/m7_month.json").read_text())
    contract = save_contract(db, settings, case["settings"])
    db.execute(
        "UPDATE fee_schedule SET work_rvu=? WHERE code='Z0001'",
        (case["month"]["confirmed_case_credit"],),
    )
    db.execute("INSERT INTO call_weeks VALUES ('2099-01-08')")
    db.commit()
    add("2099-01-02")
    result = month_report(db, "2099-01", contract, catalog, today=date(2099, 12, 31))
    assert result.month.visits == D(case["month"]["visit_credit"])
    assert len(result.weeks) == case["month"]["call_weeks"]
    observed = {
        "call_week_credit": result.month.calls,
        "month_total": result.month.total,
        "performance_pay_for_month_total": result.pay.performance_month,
        "break_even_year": result.pay.year_line,
        "break_even_month": result.pay.month_line,
        "gap_to_month_break_even": result.pay.month_gap,
    }
    assert {k: str(v) for k, v in observed.items()} == case["expected"]


def test_contract_is_local_and_ignores_example_pay(log):
    db, _, _, settings = log
    blank = read_contract(db, settings)
    assert blank.rate_per_wrvu is blank.base_salary is blank.benchmark_weekly is None
    assert blank.credit_date_basis == "service_date"
    saved = save_contract(
        db,
        settings,
        {
            "rate_per_wrvu": "41.75",
            "base_salary": "25000",
            "benchmark_weekly": "30.25",
            "incentive": "0.025",
            "start_month": "7",
            "credit_mode": "modifier_adjusted",
            "fee_schedule_release": "SAMPLE",
        },
    )
    assert read_contract(db, settings) == saved
    assert saved.rate_per_wrvu == D("41.75") and saved.start_month == 7
    assert "41.75" not in repr(saved)
    assert pay(saved, D("3"), D("4"), Period.for_month("2099-07", 7)) is not None
    assert (
        pay(
            replace(saved, base_salary=None), D(3), D(4), Period.for_month("2099-07", 7)
        )
        is None
    )


@pytest.mark.parametrize(
    "key,value",
    [
        ("rate_per_wrvu", "0"),
        ("rate_per_wrvu", "-1"),
        ("base_salary", "NaN"),
        ("base_salary", "-4"),
        ("benchmark_weekly", "-1"),
        ("call_week_wrvu", "-1"),
        ("incentive", "-0.001"),
        ("incentive", "0.0501"),
        ("incentive", "Infinity"),
        ("start_month", "0"),
        ("start_month", "13"),
        ("credit_date_basis", "claim_posted"),
        ("credit_mode", "unrecognized"),
        ("fee_schedule_release", "not-loaded"),
    ],
)
def test_invalid_contract_keeps_previous_settings(log, key, value):
    db, _, _, settings = log
    previous = save_contract(db, settings, {"rate_per_wrvu": "7"})
    with pytest.raises(ValueError):
        save_contract(db, settings, {"rate_per_wrvu": "8", key: value})
    assert read_contract(db, settings) == previous


def test_weekday_targets_and_estimated_payout_use_whole_contract_year():
    contract = Contract(rate_per_wrvu=D("2.5"), base_salary=D("915"), start_month=7)
    period = Period.for_month("2024-02", 7, today=date(2024, 2, 4))
    assert period.start == date(2023, 7, 1)
    assert period.days == 366 and period.elapsed == 219
    earned = pay(contract, D("10"), D("438"), period)
    # 155 of 260 weekdays, including two in February.
    assert earned.month_line == D("2.82")
    assert earned.ytd_line == D("218.19")
    assert earned.ytd_gap == D("219.81")
    assert earned.performance_ytd == D("1095.00")
    assert earned.projected_payout == D("921.77")
    assert pay(contract, D("1"), D("1"), period).projected_payout == D("0.00")
    closed = Period.for_month("2024-06", 7, today=date(2024, 7, 1))
    assert closed.elapsed == closed.days == 366
    assert pay(contract, D("0.005"), D("400.002"), closed).projected_payout == D(
        "85.01"
    )


def test_confirmed_case_under_both_modes_and_pending_reopened(log):
    db, add, catalog, settings = log
    key = add("2099-01-04", "Colonoscopy | token | snare")
    draft = add("2099-01-09", status="draft")
    later = add("2099-01-10", status="review_later")
    contract = read_contract(db, settings)

    def report(mode):
        return month_report(db, "2099-01", replace(contract, credit_mode=mode), catalog)

    result = report("full")
    assert result.month.case_count == 1
    assert result.month.cases == result.month.total == result.ytd.total == D("6")
    assert result.month.full == D("6") and result.month.modifier_adjusted == D("5")
    assert report("modifier_adjusted").month.total == D("5")
    assert [(v.case_id, v.credit) for v in result.drafts] == [(draft, D("1"))]
    assert [(v.case_id, v.credit) for v in result.later] == [(later, D("1"))]
    assert result.pay is None
    assert [
        r[0]
        for r in db.execute(
            "SELECT wrvu_adjusted FROM case_lines WHERE case_id=? AND dropped=0 ORDER BY code",
            (key,),
        )
    ] == ["1.00", "4.00"]
    db.execute("UPDATE cases SET status='draft' WHERE case_id=?", (key,))
    assert report("full").month.total == 0


def test_prior_year_or_benchmark_by_contract_year(log):
    db, add, catalog, settings = log
    contract = save_contract(
        db, settings, {"start_month": "7", "benchmark_weekly": "20"}
    )
    db.executemany(
        "INSERT INTO call_weeks VALUES (?)",
        [("2099-07-01",), ("2099-08-31",), ("2098-12-20",)],
    )
    # The prior year has 11 active months. A pending case cannot complete it.
    db.commit()
    for n in range(11):
        add(f"{2098 + (n + 6) // 12}-{(n + 6) % 12 + 1:02}-02", "Colonoscopy | snare")
    key = add("2099-06-10", "Colonoscopy | snare", status="draft")
    add("2099-07-07")

    def run():
        return month_report(db, "2099-08", contract, catalog, today=date(2099, 12, 31))

    assert run().month.calls == D(15)
    assert run().call_source == "Benchmark · estimate"
    assert run().ytd.total == D(31)
    db.execute("UPDATE cases SET status='confirmed' WHERE case_id=?", (key,))
    done = run()
    assert done.prior_complete
    assert done.month.calls == D("0.69")
    assert done.call_source == "Prior log · estimate"
    assert done.ytd.calls == done.month.calls * 2
    assert done.ytd.case_count == 1
    assert done.weeks == ["2099-08-31"]
    override = save_contract(db, settings, {"hospital_weekly": "10.02"})
    preferred = month_report(db, "2099-08", override, catalog, today=date(2099, 12, 31))
    assert preferred.call_source == "Hospital"
    assert preferred.month.calls == D("7.52")
    assert preferred.ytd.calls == D("15.04")
    assert preferred.ytd.total == D("16.04")
    assert (
        month_report(
            db, "2099-09", override, catalog, today=date(2099, 12, 31)
        ).month.calls
        == 0
    )


def test_unpriced_call_keeps_known_totals_pay_and_hospital_differences(log):
    from giwrvu.reports.hospital import save_month

    db, add, catalog, settings = log
    add("2024-02-01")
    contract = save_contract(db, settings, {"rate_per_wrvu": "60", "base_salary": "10"})
    save_month(db, "2024-02", "1", "3")

    def report():
        return month_report(db, "2024-02", contract, catalog, today=date(2024, 2, 15))

    before = report()
    db.executemany(
        "INSERT INTO call_weeks VALUES (?)", [("2024-01-31",), ("2024-02-15",)]
    )
    after = report()
    assert after.month.total == before.month.total == 1
    assert after.ytd.total == before.ytd.total == 1
    assert after.pay == before.pay
    assert after.pay.performance_month == 60
    assert after.trend == before.trend
    assert after.month.calls == 0 and after.month.missing_calls == 1
    assert after.ytd.missing_calls == 2
    for comparison in (after.hospital.month, after.hospital.ytd):
        assert comparison.missing_calls == 1
        assert comparison.full == before.hospital.month.full
        assert comparison.modifier_adjusted == before.hospital.month.modifier_adjusted
        assert comparison.full.pay_gap == -120


def test_unlisted_and_other_missing_values_never_enter_credit(log):
    db, add, catalog, settings = log
    key = add("2099-02-15", "Colonoscopy | token | snare")
    also = add("2099-02-16", "Colonoscopy")
    missing = add("2099-02-17", "EGD")
    db.execute("""UPDATE case_lines SET code='Z0010', action_id='custom', comparator_code='Z0003',
                wrvu_full=NULL,wrvu_credited=NULL,wrvu_adjusted=NULL WHERE code IN ('Z0002','Z0001') AND NOT dropped""")
    result = month_report(db, "2099-02", read_contract(db, settings), catalog)
    assert [line.case_id for line in result.unlisted] == [key, also]
    assert result.unlisted[0].work == D("3.00")
    assert result.unlisted_estimate == D("6.00")
    assert [line.case_id for line in result.unvalued] == [missing]
    assert result.month.total == D("4.00")


def test_type_trend_durations_and_code_rank_exclude_pending(log):
    db, add, catalog, settings = log
    add("2098-12-01", "Colonoscopy | snare")
    for m in ("01", "02", "03"):
        add(f"2099-{m}-01", "Colonoscopy | token")
    key = add("2099-04-01", "Colonoscopy | snare", minutes=30)
    add("2099-04-02", "Colonoscopy | snare")
    add("2099-04-03", "Colonoscopy | token", status="draft", minutes=120)
    db.execute(
        "UPDATE cases SET complex=1,complex_reason='extra shapes' WHERE case_id=?",
        (key,),
    )
    report = month_report(db, "2099-04", read_contract(db, settings), catalog)
    assert report.ytd.cases == D(14)
    (group,) = report.by_type
    assert group.current.cases == 2 and group.current.credit == D(8)
    assert group.current.per_case == D(4) and group.current.share == D(100)
    assert group.previous.credit == group.previous.per_case == D(2)
    assert group.change.cases == 1 and group.change.credit == D(6)
    assert group.per_hour == D(8)
    assert report.complex_cases[0].reason == "extra shapes"
    assert [(r.code, r.count, r.credit) for r in report.top] == [("Z0004", 2, D(8))]


def test_legacy_missing_mode_uses_the_saved_release_and_keeps_known_values(log):
    db, add, catalog, settings = log
    add("2099-03-01", "Colonoscopy | token | snare")
    db.execute("UPDATE case_lines SET wrvu_adjusted=NULL,wrvu_full='8'")
    contract = read_contract(db, settings)
    assert month_report(db, "2099-03", contract, catalog).month.modifier_adjusted == D(
        5
    )
    db.execute(
        """INSERT INTO fee_schedule SELECT 'SECOND',code,modifier,status,'7',pe_fac,pe_nonfac,mp,global,mult_proc,endo_base FROM fee_schedule WHERE release='SAMPLE'"""
    )
    result = month_report(
        db, "2099-03", replace(contract, fee_schedule_release="SECOND"), catalog
    )
    assert result.month.full == 16 and result.month.modifier_adjusted == 5
    assert db.execute("SELECT DISTINCT release FROM cases").fetchone()[0] == "SAMPLE"


def test_half_cents_are_only_rounded_after_adding_the_cases(log):
    db, add, catalog, settings = log
    db.execute("UPDATE fee_schedule SET work_rvu='1.01' WHERE code='Z0001'")
    db.commit()
    for day in ("01", "02"):
        key = add(f"2099-05-{day}", "Colonoscopy | snare")
        db.execute(
            "UPDATE case_lines SET dropped=0,drop_reason=NULL WHERE case_id=?", (key,)
        )
        db.commit()
    contract = replace(read_contract(db, settings), credit_mode="modifier_adjusted")
    result = month_report(db, "2099-05", contract, catalog)
    assert result.month.total == D("9.01")


def test_prior_average_uses_selected_mode_even_in_side_by_side_totals(log):
    db, add, catalog, settings = log
    for n in range(1, 13):
        add(f"2098-{n:02}-01", "Colonoscopy | snare | token")
    db.execute("INSERT INTO call_weeks VALUES ('2099-01-02')")
    contract = replace(read_contract(db, settings), credit_mode="modifier_adjusted")
    report = month_report(db, "2099-01", contract, catalog, today=date(2099, 12, 31))
    assert report.month.calls == D("0.87")
    assert report.month.full == report.month.modifier_adjusted == D("0.87")
    assert month_report(
        db,
        "2099-01",
        replace(contract, credit_mode="full"),
        catalog,
        today=date(2099, 12, 31),
    ).month.calls == D("1.04")


def test_current_month_counts_weeks_as_of_start_and_ytd_through_today(log):
    db, add, catalog, settings = log
    add("2099-01-03")
    add("2099-01-24")
    db.executemany(
        "INSERT INTO call_weeks VALUES (?)", [("2099-01-01",), ("2099-01-21",)]
    )
    contract = replace(read_contract(db, settings), hospital_weekly=D("8"))
    report = month_report(db, "2099-01", contract, catalog, today=date(2099, 1, 10))
    assert report.ytd.total == 7 and report.month.total == 8
    assert report.weeks == ["2099-01-01"]
    assert report.trend[-1][1] == 8
    assert (
        month_report(
            db, "2099-01", contract, catalog, today=date(2099, 1, 21)
        ).month.total
        == 14
    )
    assert report.period.elapsed == 10


def test_pending_work_never_in_by_type_averages_and_missing_months_count(log):
    db, add, catalog, settings = log
    add("2099-01-10", "Colonoscopy | token")
    add("2099-02-10", "Colonoscopy | snare", status="review_later")
    add("2099-04-05", "Colonoscopy | snare", minutes=20)
    add("2099-04-06", "Colonoscopy | token", minutes=40)
    db.execute("INSERT INTO call_weeks VALUES ('2099-04-10')")
    report = month_report(
        db, "2099-04", read_contract(db, settings), catalog, today=date(2099, 12, 31)
    )
    (group,) = report.by_type
    assert group.previous.credit == D(2) / 3 and group.previous.cases == D(1) / 3
    assert group.current.share == 100 and group.change.share is not None
    assert group.per_hour == D(6)


def test_visits_count_once_by_setting_and_uplift_policy(log):
    db, add, _, settings = log
    add("2099-01-02", "Colonoscopy | token")
    add("2099-01-03", "Colonoscopy | snare", status="draft")
    book = load_visits(SAMPLE / "catalog/visits.csv")
    contract = read_contract(db, settings)
    office = VisitInput(
        "2099-01-07", "office", "new", "time", "other", minutes=10, ongoing=True
    )
    hospital = VisitInput(
        "2099-01-08",
        "hospital",
        "subsequent",
        "complexity",
        "other",
        mdm="small or medium",
    )
    for entry in (office, hospital, replace(office, service_date="2099-02-10")):
        save_visit(
            db, entry, evaluate(db, book, contract, entry), 1, "day", note="hidden"
        )
    report = month_report(db, "2099-01", contract, log[2])
    assert report.month.visits == D("2.82") and report.month.uplift == D("0.32")
    assert report.month.visit_count == 2 and report.month.case_count == 1
    assert report.month.cases == D("2.00") and report.month.total == D("4.82")
    assert (
        report.ytd.total
        == report.month.modifier_adjusted
        == report.month.full
        == D("4.82")
    )
    by_type = {g.family: g for g in report.by_type}
    assert by_type["office"].current.credit == D("2.32")
    assert by_type["hospital"].current.credit == D("0.50")
    assert by_type["hospital"].current.cases == 1
    assert "hidden" not in repr(report)
    later = month_report(db, "2099-02", replace(contract, credit_uplift=False), log[2])
    assert later.month.total == D("2") and later.ytd.total == D("6.50")
    assert later.ytd.visits == D("4.5") and later.ytd.uplift == D("0.64")


def test_visits_supply_complete_prior_year_for_call_credit(log):
    db, _, catalog, settings = log
    contract = read_contract(db, settings)
    book = load_visits(SAMPLE / "catalog/visits.csv")
    for m in range(1, 13):
        entry = VisitInput(
            f"2098-{m:02}-02", "office", "new", "time", "other", minutes=5, ongoing=True
        )
        save_visit(db, entry, evaluate(db, book, contract, entry), 1, "month")
    db.execute("INSERT INTO call_weeks VALUES ('2099-01-01')")
    result = month_report(db, "2099-01", contract, catalog, today=date(2099, 12, 31))
    assert result.prior_complete and result.month.calls == D("0.20")
    assert month_report(
        db,
        "2099-01",
        replace(contract, credit_uplift=False),
        catalog,
        today=date(2099, 12, 31),
    ).month.calls == D("0.17")


def test_hospital_month_and_contract_ytd_gaps_at_the_rate(log):
    from giwrvu.reports.hospital import save_month

    db, add, catalog, settings = log
    add("2098-11-30", "Colonoscopy | snare")
    add("2098-12-09")
    add("2099-01-12", "Colonoscopy | token | snare")
    add("2099-01-13", status="draft")
    contract = save_contract(
        db,
        settings,
        {
            "start_month": "12",
            "rate_per_wrvu": "10",
            "incentive": "0.04",
            "base_salary": "1000",
            "hospital_weekly": "4",
        },
    )
    db.execute("INSERT INTO call_weeks VALUES ('2098-12-12')")
    save_month(db, "2098-11", "50", "50")
    save_month(db, "2098-12", "0", "3.25")
    save_month(db, "2099-01", "1", "99")
    save_month(db, "2099-01", "2", "5.125", "0", "paper totals")
    assert db.execute("SELECT count(*) FROM hospital_months").fetchone()[0] == 3
    report = month_report(db, "2099-01", contract, catalog, today=date(2099, 12, 31))
    result = report.hospital
    assert result.entry.source == "paper totals" and result.entry.entered_at
    assert result.month.case_gap == -1 and result.month.visit_gap == 0
    assert result.month.full.gap == D("0.875")
    assert result.month.full.pay_gap == D("8.75")
    assert result.month.modifier_adjusted.gap == D("-0.125")
    assert result.month.modifier_adjusted.pay_gap == D("-1.25")
    assert result.ytd.case_gap == 0 and result.ytd.visit_gap is None
    assert result.ytd.hospital_wrvu == D("8.375")
    assert result.ytd.full.gap == D("1.625") and result.ytd.full.pay_gap == D("16.25")
    assert result.ytd.modifier_adjusted.pay_gap == D("6.25")
    assert report.ytd.total == 10 and result.missing_months == []


def test_hospital_partial_year_compares_only_reported_months_and_omits_unknowns(log):
    from giwrvu.reports.hospital import save_month

    db, add, catalog, settings = log
    add("2099-01-10")
    add("2099-02-11", "Colonoscopy | snare")
    contract = read_contract(db, settings)
    save_month(db, "2099-02", "0", "0.00")
    result = month_report(
        db, "2099-02", contract, catalog, today=date(2099, 12, 31)
    ).hospital
    assert result.missing_months == ["2099-01"]
    assert result.ytd.full.gap == 4 and result.ytd.case_gap == 1
    assert result.month.full.pay_gap is None
    assert result.month.visit_gap is None
    db.execute("INSERT INTO call_weeks VALUES ('2099-02-02')")
    result = month_report(
        db, "2099-03", contract, catalog, today=date(2099, 12, 31)
    ).hospital
    assert result.month is None
    assert result.ytd.full.gap == result.ytd.modifier_adjusted.gap == 4
    assert result.ytd.missing_calls == 1


def test_hospital_possible_explanations_reuse_the_log_without_adding_to_credit(log):
    from giwrvu.reports.hospital import save_month

    db, add, catalog, settings = log
    add("2099-01-01", "Colonoscopy | token | snare")
    add("2099-01-02")
    add("2099-01-03", "EGD")
    add("2099-01-04", "Colonoscopy | snare", status="review_later")
    add("2099-01-05", "Colonoscopy | token", status="draft")
    db.execute("""UPDATE case_lines SET code='Z0010', action_id='custom', comparator_code='Z0003',
                 wrvu_full=NULL,wrvu_credited=NULL,wrvu_adjusted=NULL WHERE code='Z0001' AND NOT dropped""")
    contract = read_contract(db, settings)
    book = load_visits(SAMPLE / "catalog/visits.csv")
    entry = VisitInput(
        "2099-01-07", "office", "new", "time", "other", minutes=10, ongoing=True
    )
    save_visit(db, entry, evaluate(db, book, contract, entry), 1, "day")
    save_month(db, "2099-01", "2", "5", "2")
    report = month_report(db, "2099-01", contract, catalog)
    reasons = report.hospital.possible
    assert reasons.unlisted == D("3") and reasons.unvalued == 1
    assert reasons.pending == 2 and reasons.provisional == 6
    assert reasons.uplift == D("0.32") and reasons.modes == 1
    assert report.hospital.month.visit_gap == -1
    assert report.month.total == D("8.32")


@pytest.mark.parametrize(
    "values",
    [
        ("2099-13", "1", "1"),
        ("2099-02", "-1", "4"),
        ("2099-02", "1", "NaN"),
        ("2099-02", "1", "1.1", "1.1"),
        ("2099-02", "3", "1", "", "paper 12345678"),
    ],
)
def test_invalid_hospital_figures_do_not_save(log, values):
    from giwrvu.reports.hospital import save_month

    with pytest.raises(ValueError):
        save_month(log[0], *values)
    assert not log[0].execute("SELECT 1 FROM hospital_months").fetchone()


def test_ran_long_uses_longest_action_and_inclusive_threshold(log):
    db, add, catalog, settings = log
    key = add("2099-02-01", "token | snare", minutes=60)
    add("2099-02-02", "token | snare", minutes=59)
    add("2099-02-03", "token", minutes=90, status="draft")
    add("2099-02-04", "token", minutes=90, status="review_later")
    add("2099-02-05", "EGD", minutes=150)
    report = month_report(db, "2099-02", read_contract(db, settings), catalog)
    assert [(r.case_id, r.duration, r.typical) for r in report.ran_long] == [
        (key, 60, 40)
    ]
    assert not report.complex_cases
    assert not db.execute(
        "SELECT complex FROM cases WHERE case_id=?", (key,)
    ).fetchone()[0]
