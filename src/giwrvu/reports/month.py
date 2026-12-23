"""Monthly rollups of saved code lines. Original text and private notes stay out."""

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from itertools import groupby
from typing import NamedTuple

from giwrvu.agreements import line_key, read_agreements
from giwrvu.contract import Contract, releases
from giwrvu.engine.choices import unlisted
from giwrvu.engine.pay import Pay, Period, pay, rounded, shift
from giwrvu.engine.value import ZERO
from giwrvu.pricing import line_credits
from giwrvu.refdata.fee_schedule import lookup
from giwrvu.reports.hospital import Hospital, compare, statements
from giwrvu.reports.hospital_lines import DateNote, credit_dates
from giwrvu.visits import current_price


@dataclass
class Work:
    full: Decimal = ZERO
    modifier_adjusted: Decimal = ZERO
    count: int = 0
    visits: Decimal = ZERO
    visit_count: int = 0
    uplift: Decimal = ZERO
    releases: set[str] = field(default_factory=set)

    def add_visit(self, price):
        self.releases.add(price.release)
        self.visit_count += 1
        self.visits += price.credited or ZERO
        self.uplift += price.uplift or ZERO

    @property
    def has_work(self):
        return bool(self.count or self.visit_count)

    def add(self, full, adjusted):
        self.count += 1
        self.full += full or ZERO
        self.modifier_adjusted += adjusted or ZERO

    def credit(self, mode):
        return self.full if mode == "full" else self.modifier_adjusted


@dataclass
class Totals:
    case_count: int
    cases: Decimal
    visits: Decimal
    visit_count: int
    uplift: Decimal
    calls: Decimal | None
    total: Decimal | None
    full: Decimal | None
    modifier_adjusted: Decimal | None


@dataclass
class Case:
    case_id: int
    service_date: str
    family: str
    status: str
    duration: int | None
    reason: str
    credit: Decimal | None
    missing: int
    typical: int | None = None


@dataclass
class MissingLine:
    case_id: int
    status: str
    code: str
    comparison: str | None
    work: Decimal | None
    agreed: Decimal | None = None
    using_agreed: bool = False


@dataclass
class Code:
    code: str
    count: int = 0
    units: int = 0
    credit: Decimal | None = None
    using_agreed: bool = False


class Figures(NamedTuple):
    cases: Decimal
    credit: Decimal
    per_case: Decimal
    share: Decimal | None


@dataclass
class Breakdown:
    family: str
    current: Figures
    previous: Figures
    change: Figures
    per_hour: Decimal | None


@dataclass
class Month:
    period: Period
    release: str
    month: Totals
    ytd: Totals
    pay: Pay | None
    weeks: list[str]
    call_source: str
    per_week: Decimal | None
    prior_complete: bool
    ytd_release: str = ""
    hospital: Hospital | None = None
    drafts: list[Case] = field(default_factory=list)
    later: list[Case] = field(default_factory=list)
    complex_cases: list[Case] = field(default_factory=list)
    ran_long: list[Case] = field(default_factory=list)
    unlisted: list[MissingLine] = field(default_factory=list)
    unvalued: list[MissingLine] = field(default_factory=list)
    unlisted_estimate: Decimal = ZERO
    agreed_estimate: Decimal = ZERO
    agreed_credited: Decimal = ZERO
    by_type: list[Breakdown] = field(default_factory=list)
    top: list[Code] = field(default_factory=list)
    trend: list[tuple[date, Decimal | None]] = field(default_factory=list)
    service_total: Decimal | None = None
    service_ytd: Decimal | None = None
    fallback_lines: list[DateNote] = field(default_factory=list)
    date_conflicts: list[DateNote] = field(default_factory=list)
    year_only: int = 0
    year_only_visits: int = 0
    unvalued_visits: list[tuple[str, str]] = field(default_factory=list)


def _weekly(contract, previous):
    if contract.hospital_weekly is not None:
        return "Hospital", contract.hospital_weekly
    if all(work.has_work for work in previous):
        return "Prior log · estimate", sum(
            (w.credit(contract.credit_mode) + w.visits for w in previous), ZERO
        ) / 52
    return "Benchmark · estimate", contract.benchmark_weekly


def _call(contract, months, start):
    previous = [months[shift(start, i)] for i in range(-12, 0)]
    source, average = _weekly(contract, previous)
    per_week = rounded(average * Decimal("0.75")) if average is not None else None
    return source, per_week, all(w.has_work for w in previous)


def _totals(work, count, per_week, mode):
    calls = ZERO if not count else None if per_week is None else per_week * count

    def total(credit):
        return None if calls is None else credit + work.visits + calls

    return Totals(
        work.count,
        work.credit(mode),
        work.visits,
        work.visit_count,
        work.uplift,
        calls,
        total(work.credit(mode)),
        total(work.full),
        total(work.modifier_adjusted),
    )


def _figures(work, total, mode):
    credit = work.credit(mode)
    return Figures(
        Decimal(work.count),
        credit,
        credit / work.count if work.count else ZERO,
        None if total is None else credit * 100 / total if total else ZERO,
    )


def _mean(values):
    return None if None in values else sum(values, ZERO) / len(values)


def _breakdown(report, groups, timed, mode):
    for family, monthly in sorted(groups.items()):
        *before, current = [
            _figures(monthly[m], total, mode) for m, total in report.trend
        ]
        previous = Figures(*(_mean(series) for series in zip(*before, strict=True)))
        change = Figures(
            *(
                None if now is None or then is None else now - then
                for now, then in zip(current, previous, strict=True)
            )
        )
        credit, minutes = timed[family]
        report.by_type.append(
            Breakdown(
                family,
                current,
                previous,
                change,
                credit * 60 / minutes if minutes else None,
            )
        )


def _record_code(codes, code, units, amount):
    frequent = codes.setdefault(code, Code(code))
    frequent.count += 1
    frequent.units += units
    if amount is not None:
        frequent.credit = (frequent.credit or ZERO) + amount


def _record_lines(
    report, codes, db, lines, catalog, selected, release, available, estimates
):
    for row, amount in zip(lines, selected, strict=True):
        code = row["code"]
        confirmed = row["status"] == "confirmed"
        using_agreed = row["agreed_on"] is not None
        if confirmed:
            _record_code(codes, code, row["units"], amount)
            if using_agreed:
                codes[code].using_agreed = True
                report.agreed_credited += amount
        comparator = row["comparator_code"]
        listed = (
            using_agreed
            or comparator
            or unlisted(catalog, row)
            or "needs:unlisted" in row["reasons"]
        )
        if not listed and amount is not None:
            continue
        source = row["release"] if confirmed else release
        fee = (
            lookup(db, source, comparator)
            if comparator and source in available
            else None
        )
        work = fee.work_rvu if fee and fee.has_value else None
        line = MissingLine(row["case_id"], row["status"], code, comparator, work)
        if listed:
            report.unlisted.append(line)
            if using_agreed:
                line.agreed = amount
                line.using_agreed = True
                continue
            if work is not None:
                report.unlisted_estimate += work
            agreement = estimates.get(line_key(catalog, row, row["details"]))
            if agreement:
                line.agreed = agreement.work_rvu * row["units"]
                report.agreed_estimate += line.agreed
        else:
            report.unvalued.append(line)


def _dated_cases(db, bounds, basis):
    # Keep all siblings together until after pricing, even those outside the
    # report window. A hospital date can bring an older service into the window.
    dates = credit_dates(db, basis)
    first, end = bounds
    rows = db.execute(
        """SELECT c.case_id,c.service_date,c.family,c.status,c.duration_minutes,c.details,
                  c.complex,c.complex_reason,c.reasons AS case_reasons,l.line_id,l.code,l.units,l.action_id,
                  l.release,l.modifiers,l.reasons,l.comparator_code,l.wrvu_full,l.wrvu_adjusted,
                  l.review_key,l.agreed_wrvu,l.agreed_on
           FROM cases c LEFT JOIN case_lines l ON l.case_id=c.case_id AND NOT l.dropped
           WHERE length(c.service_date)>=7
             AND ((c.service_date>=? AND c.service_date<?) OR (? AND c.status='confirmed'))
           ORDER BY c.service_date,c.case_id,l.line_id""",
        (*bounds, bool(dates)),
    )
    for _, case_rows in groupby(rows, key=lambda row: row["case_id"]):
        grouped = list(case_rows)
        case = grouped[0]
        service = case["service_date"]
        active = grouped if case["line_id"] is not None else []
        candidates = [dates.get(row["line_id"], ()) for row in active]
        days = [values[0] if values else service for values in candidates]
        if first <= service < end or any(first <= d < end for d in days):
            yield case, active, days, candidates


def _add_part(work, prices, indices):
    # One case count per period, regardless of how many of its lines landed here.
    work.add(
        sum((prices[i].full or ZERO for i in indices), ZERO),
        sum((prices[i].adjusted or ZERO for i in indices), ZERO),
    )


def month_report(db, month: str, contract: Contract, catalog, *, today=None) -> Month:
    period = Period.for_month(month, contract.start_month, today=today)
    mode = contract.credit_mode
    release = contract.fee_schedule_release
    available = releases(db)
    first = period.month
    start = period.start
    prior = shift(first, -3)
    # The three comparison months can straddle a contract boundary.
    earliest = shift(start, -24 if prior < start else -12)
    end = shift(first, 1)
    bounds = (earliest.isoformat()[:7], end.isoformat()[:7])
    months = defaultdict(Work)
    groups = defaultdict(lambda: defaultdict(Work))
    timed = defaultdict(lambda: [ZERO, 0])
    ytd = Work()
    statements_by_month = statements(db, period)
    reported_ytd = Work()
    current = []
    service_months = defaultdict(Work)
    service_year = Work()
    fallback_lines, conflicts = [], []
    through = period.through.isoformat()
    basis = contract.credit_date_basis
    for row, active, days, candidates in _dated_cases(db, bounds, basis):
        service = row["service_date"]
        service_month = date.fromisoformat(service[:7] + "-01")
        confirmed = row["status"] == "confirmed"
        if not confirmed and service_month != first:
            continue
        prices = line_credits(
            db,
            active,
            draft_release=None if confirmed else release,
            case_reasons=row["case_reasons"],
        )
        family = row["family"] or "other"
        parts = defaultdict(list)
        for i, day in enumerate(days):
            stamp = date.fromisoformat(day[:7] + "-01")
            parts[stamp].append(i)
            if (
                confirmed
                and stamp == first
                and basis != "service_date"
                and len(candidates[i]) != 1
            ):
                note = DateNote(
                    row["case_id"],
                    active[i]["line_id"],
                    active[i]["code"],
                    service,
                    candidates[i],
                )
                (conflicts if candidates[i] else fallback_lines).append(note)
        if not active:
            parts[service_month] = []
        if confirmed:
            _add_part(service_months[service_month], prices, range(len(prices)))
            if service_month >= start and service <= through:
                _add_part(service_year, prices, range(len(prices)))
            for stamp, indices in parts.items():
                months[stamp].releases.update(active[i]["release"] for i in indices)
                _add_part(months[stamp], prices, indices)
                if prior <= stamp <= first:
                    _add_part(groups[family][stamp], prices, indices)
            elapsed = [
                i
                for i, day in enumerate(days)
                if start.isoformat()[:7] <= day <= through
            ]
            empty_case = not active and service_month >= start and service <= through
            if elapsed or empty_case:
                ytd.releases.update(active[i]["release"] for i in elapsed)
                _add_part(ytd, prices, elapsed)
                covered = [i for i in elapsed if days[i][:7] in statements_by_month]
                if covered or (empty_case and service[:7] in statements_by_month):
                    _add_part(reported_ytd, prices, covered)
        if first in parts:
            indices = parts[first]
            selected = [prices[i].credit(mode) for i in indices]
            known = [v for v in selected if v is not None]
            case = Case(
                row["case_id"],
                service,
                family,
                row["status"],
                row["duration_minutes"],
                row["complex_reason"],
                sum(known, ZERO) if known else None,
                len(selected) - len(known) if selected else 1,
                catalog.typical(row["details"]),
            )
            current.append(
                (case, row["complex"], [active[i] for i in indices], selected)
            )
            if confirmed and case.duration:
                timed[family][0] += case.credit or ZERO
                timed[family][1] += case.duration

    codes = {}
    unvalued_visits = []
    for row in db.execute(
        """SELECT service_date,setting,minutes,code,modifiers,release,
                  wrvu_full,wrvu_plain,wrvu_uplift,price_source
           FROM visits WHERE service_date>=? AND service_date<? AND length(service_date)>=7
           ORDER BY service_date,visit_id""",
        bounds,
    ):
        day = row["service_date"]
        stamp = date.fromisoformat(day[:7] + "-01")
        price = current_price(db, row, contract)
        months[stamp].add_visit(price)
        service_months[stamp].add_visit(price)
        if stamp >= start and day <= period.through.isoformat():
            ytd.add_visit(price)
            service_year.add_visit(price)
            if day[:7] in statements_by_month:
                reported_ytd.add_visit(price)
        family = row["setting"]
        if stamp >= prior:
            groups[family][stamp].add(price.credited, price.credited)
        if stamp == first:
            _record_code(codes, row["code"], 1, price.credited)
            if price.credited is None:
                unvalued_visits.append((day, row["code"]))
            if row["minutes"]:
                timed[family][0] += price.credited or ZERO
                timed[family][1] += row["minutes"]

    weeks = [
        r[0]
        for r in db.execute(
            "SELECT week_start FROM call_weeks WHERE week_start>=? AND week_start<? ORDER BY week_start",
            (min(prior, start).isoformat(), end.isoformat()),
        )
    ]
    counts = Counter(d[:7] for d in weeks)
    source, per_week, complete = _call(contract, months, start)
    selected_weeks = [d for d in weeks if d.startswith(month)]
    monthly = _totals(months[first], len(selected_weeks), per_week, mode)
    elapsed_weeks = sum(
        start.isoformat() <= d <= period.through.isoformat() for d in weeks
    )
    year = _totals(ytd, elapsed_weeks, per_week, mode)
    figures = pay(contract, monthly.total, year.total, period)
    service_rate = _call(contract, service_months, start)[1]
    report = Month(
        period,
        ", ".join(sorted(months[first].releases)) or release,
        monthly,
        year,
        figures,
        selected_weeks,
        source,
        per_week,
        complete,
        ytd_release=", ".join(sorted(ytd.releases)),
        service_total=_totals(
            service_months[first], len(selected_weeks), service_rate, mode
        ).total,
        service_ytd=_totals(service_year, elapsed_weeks, service_rate, mode).total,
        fallback_lines=fallback_lines,
        date_conflicts=conflicts,
    )
    report.year_only = db.execute(
        "SELECT count(*) FROM cases WHERE service_date=?", (month[:4],)
    ).fetchone()[0]
    report.unvalued_visits = unvalued_visits
    report.year_only_visits = db.execute(
        "SELECT count(*) FROM visits WHERE service_date=?", (month[:4],)
    ).fetchone()[0]
    estimates = read_agreements(db, include_estimates=True)
    for case, complex_case, active, selected in current:
        if case.status == "draft":
            report.drafts.append(case)
        elif case.status == "review_later":
            report.later.append(case)
        if complex_case:
            report.complex_cases.append(case)
        if (
            case.status == "confirmed"
            and case.duration
            and case.typical
            and case.duration * 2 >= case.typical * 3
        ):
            report.ran_long.append(case)
        _record_lines(
            report, codes, db, active, catalog, selected, release, available, estimates
        )
    report.top = sorted(codes.values(), key=lambda x: (-x.count, x.code))[:10]
    for i in range(-3, 1):
        m = shift(first, i)
        rate = per_week if m >= start else _call(contract, months, shift(start, -12))[1]
        report.trend.append(
            (m, _totals(months[m], counts[m.isoformat()[:7]], rate, mode).total)
        )
    reported_weeks = sum(
        d[:7] in statements_by_month and d <= period.through.isoformat() for d in weeks
    )
    report.hospital = compare(
        report,
        statements_by_month,
        _totals(reported_ytd, reported_weeks, per_week, mode),
        contract.rate_per_wrvu if report.pay else None,
        months[first].full - months[first].modifier_adjusted,
    )
    _breakdown(report, groups, timed, mode)
    return report
