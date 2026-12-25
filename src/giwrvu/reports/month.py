"""Roll up saved lines once, keeping sibling lines together until after pricing."""

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal
from functools import cache
from itertools import groupby
from typing import NamedTuple

from giwrvu.agreements import line_key, read_agreements
from giwrvu.contract import Contract, releases
from giwrvu.engine.choices import unlisted
from giwrvu.engine.pay import DAY, Pay, Period, Span, pay, rounded, shift, year_start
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
    calls: Decimal
    missing_calls: int
    total: Decimal
    full: Decimal
    modifier_adjusted: Decimal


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
    raw: str = field(default="", repr=False)


class DatedCredit(NamedTuple):
    day: str
    family: str
    amount: Decimal | None
    case_id: int | None = None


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
    trend: list[tuple[date, Decimal]] = field(default_factory=list)
    trend_missing: dict[date, int] = field(default_factory=dict)
    service_missing: int = 0
    service_ytd_missing: int = 0
    service_total: Decimal | None = None
    service_ytd: Decimal | None = None
    fallback_lines: list[DateNote] = field(default_factory=list)
    date_conflicts: list[DateNote] = field(default_factory=list)
    rows: list[Case] = field(default_factory=list)
    credits: list[DatedCredit] = field(default_factory=list)
    call_rates: dict[date, tuple[str, Decimal | None]] = field(default_factory=dict)
    pending_badge: int = 0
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
    complete = all(w.has_work for w in previous)
    if contract.call_week_wrvu is not None:
        return "Fixed value", contract.call_week_wrvu, complete
    source, average = _weekly(contract, previous)
    per_week = rounded(average * Decimal("0.75")) if average is not None else None
    return source if per_week is not None else "No value set", per_week, complete


def _totals(work, call_credit, mode):
    calls, missing = call_credit

    def total(credit):
        return credit + work.visits + calls

    return Totals(
        work.count,
        work.credit(mode),
        work.visits,
        work.visit_count,
        work.uplift,
        calls,
        missing,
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
        current = _figures(monthly[None], report.month.total, mode)
        before = [_figures(monthly[m], total, mode) for m, total in report.trend[:3]]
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


def _dated_cases(db, bounds, basis, summary):
    # Use the same rows for hospital matching and pricing. A posting can bring
    # older work into the window, and all siblings must be priced together.
    rows = db.execute(
        """SELECT c.case_id,c.service_date,c.family,c.status,c.duration_minutes,c.details,
                  c.complex,c.complex_reason,c.reasons AS case_reasons,c.flag_level,
                  CASE WHEN ? THEN c.raw_text ELSE '' END AS words,
                  l.line_id,l.code,l.units,l.action_id,l.release,l.modifiers,l.reasons,
                  l.comparator_code,l.wrvu_full,l.wrvu_adjusted,l.review_key,l.agreed_wrvu,l.agreed_on
           FROM cases c LEFT JOIN case_lines l ON l.case_id=c.case_id AND NOT l.dropped
           WHERE (c.service_date>=? AND c.service_date<?) OR (? AND c.status='confirmed')
              OR length(c.service_date)=4 OR (? AND c.status!='confirmed' AND c.flag_level!='clear')
           ORDER BY c.service_date,c.case_id,l.line_id""",
        (summary, *bounds, basis != "service_date", summary),
    )
    if basis != "service_date":
        rows = list(rows)
    dates = credit_dates(db, basis, lines=rows)
    for _, case_rows in groupby(rows, key=lambda row: row["case_id"]):
        grouped = list(case_rows)
        case = grouped[0]
        active = grouped if case["line_id"] is not None else []
        candidates = [dates.get(row["line_id"], ()) for row in active]
        days = [values[0] if values else case["service_date"] for values in candidates]
        yield case, active, days, candidates


def _add_part(work, prices, indices):
    # One case count per period, regardless of how many of its lines landed here.
    work.add(
        sum((prices[i].full or ZERO for i in indices), ZERO),
        sum((prices[i].adjusted or ZERO for i in indices), ZERO),
    )


@dataclass
class _Window:
    """The same selection for the displayed period and the contract year to date."""

    first: str
    last: str
    work: Work = field(default_factory=Work)
    service: Work = field(default_factory=Work)
    reported: dict[str, Work] = field(default_factory=lambda: defaultdict(Work))
    reported_cases: int = 0

    def contains(self, day):
        # A month alone belongs to every window covering any part of that month.
        return self.first[: len(day)] <= day <= self.last

    def add_case(self, service, active, prices, days, entries):
        if self.contains(service):
            _add_part(self.service, prices, range(len(prices)))
        indices = [i for i, day in enumerate(days) if self.contains(day)]
        if not indices and (active or not self.contains(service)):
            return None
        self.work.releases.update(active[i]["release"] for i in indices)
        _add_part(self.work, prices, indices)
        # Split the credit by report month, but count a split case only once.
        covered = defaultdict(list)
        for i in indices:
            key = days[i][:7]
            if key in entries:
                covered[key].append(i)
        if covered or (not active and service[:7] in entries):
            self.reported_cases += 1
        for key, part in covered.items():
            _add_part(self.reported[key], prices, part)
        return indices

    def add_visit(self, day, price, entries):
        if self.contains(day):
            self.work.add_visit(price)
            self.service.add_visit(price)
            if day[:7] in entries:
                self.reported[day[:7]].add_visit(price)


def month_report(
    db,
    month: str,
    contract: Contract,
    catalog,
    *,
    today=None,
    span: Span | None = None,
    available=None,
) -> Month:
    today = today or datetime.now(UTC).astimezone().date()
    period = Period.for_month(
        month, contract.start_month, today=span.through if span else today
    )
    mode = contract.credit_mode
    release = contract.fee_schedule_release
    if available is None:
        available = releases(db)
    first = span.first if span else period.month
    end = shift(period.month, 1)
    # Legacy Month includes scheduled work for the whole month. Summary stops today.
    last = span.through if span else end - DAY
    selected = _Window(first.isoformat(), last.isoformat())
    ytd = _Window(period.start.isoformat(), period.through.isoformat())
    first_month = first.replace(day=1)
    prior = shift(first, -3)
    earliest = shift(year_start(prior, contract.start_month), -12)
    bounds = (earliest.isoformat()[:7], end.isoformat()[:7])
    months = defaultdict(Work)
    service_months = defaultdict(Work)
    groups = defaultdict(lambda: defaultdict(Work))
    timed = defaultdict(lambda: [ZERO, 0])
    entries = statements(db, period, first)
    current, credits = [], []
    fallback_lines, conflicts = [], []
    year_only = year_visits = pending = 0
    basis = contract.credit_date_basis

    @cache
    def stamp(month):
        return date.fromisoformat(month + "-01")

    for row, active, days, candidates in _dated_cases(
        db, bounds, basis, span is not None
    ):
        service = row["service_date"]
        confirmed = row["status"] == "confirmed"
        if not confirmed and row["flag_level"] != "clear":
            pending += 1
        if len(service) == 4:
            year_only += first.year <= int(service) <= last.year
            continue
        if not confirmed and not selected.contains(service):
            continue
        if not any(bounds[0] <= d < bounds[1] for d in [service, *days]):
            continue
        prices = line_credits(
            db,
            active,
            draft_release=None if confirmed else release,
            case_reasons=row["case_reasons"],
        )
        family = row["family"] or "other"
        indices = range(len(active))
        if confirmed:
            _add_part(service_months[stamp(service[:7])], prices, indices)
            parts = defaultdict(list)
            for i, day in enumerate(days):
                parts[stamp(day[:7])].append(i)
            if not active:
                parts[stamp(service[:7])] = []
            for m, part in parts.items():
                _add_part(months[m], prices, part)
                if prior <= m < first_month:
                    _add_part(groups[family][m], prices, part)
            ytd.add_case(service, active, prices, days, entries)
            indices = selected.add_case(service, active, prices, days, entries)
            if indices is None:
                continue
            _add_part(groups[family][None], prices, indices)
            if span and not active:
                credits.append(DatedCredit(service, family, None, row["case_id"]))
            for i in indices:
                if span:
                    credits.append(
                        DatedCredit(
                            days[i], family, prices[i].credit(mode), row["case_id"]
                        )
                    )
                if basis != "service_date" and len(candidates[i]) != 1:
                    note = DateNote(
                        row["case_id"],
                        active[i]["line_id"],
                        active[i]["code"],
                        service,
                        candidates[i],
                    )
                    (conflicts if candidates[i] else fallback_lines).append(note)
        amounts = [prices[i].credit(mode) for i in indices]
        known = [v for v in amounts if v is not None]
        case = Case(
            row["case_id"],
            service,
            family,
            row["status"],
            row["duration_minutes"],
            row["complex_reason"],
            sum(known, ZERO) if known else None,
            len(amounts) - len(known) if amounts else 1,
            catalog.typical(row["details"]),
            row["words"],
        )
        current.append((case, row["complex"], [active[i] for i in indices], amounts))
        if confirmed and case.duration:
            timed[family][0] += case.credit or ZERO
            timed[family][1] += case.duration

    codes = {}
    unvalued_visits = []
    for row in db.execute(
        """SELECT service_date,setting,minutes,code,modifiers,release,
                  wrvu_full,wrvu_plain,wrvu_uplift,price_source
           FROM visits WHERE (service_date>=? AND service_date<?) OR length(service_date)=4
           ORDER BY service_date,visit_id""",
        bounds,
    ):
        day = row["service_date"]
        if len(day) == 4:
            year_visits += first.year <= int(day) <= last.year
            continue
        m = stamp(day[:7])
        price = current_price(db, row, contract)
        months[m].add_visit(price)
        service_months[m].add_visit(price)
        ytd.add_visit(day, price, entries)
        family = row["setting"]
        if prior <= m < first_month:
            groups[family][m].add(price.credited, price.credited)
        if selected.contains(day):
            selected.add_visit(day, price, entries)
            groups[family][None].add(price.credited, price.credited)
            _record_code(codes, row["code"], 1, price.credited)
            if price.credited is None:
                unvalued_visits.append((day, row["code"]))
            if span:
                credits.append(DatedCredit(day, "visits", price.credited))
            if row["minutes"]:
                timed[family][0] += price.credited or ZERO
                timed[family][1] += row["minutes"]

    @cache
    def rate(start, service=False):
        return _call(contract, service_months if service else months, start)

    # Even the full-month view credits only weeks that have started.
    weeks = [
        r[0]
        for r in db.execute(
            """SELECT week_start FROM call_weeks
               WHERE week_start>=? AND week_start<? AND week_start<=?
               ORDER BY week_start""",
            (min(prior, period.start).isoformat()[:7], bounds[1], today.isoformat()),
        )
    ]

    def week_rate(day, service=False):
        return rate(year_start(stamp(day[:7]), contract.start_month), service)[1]

    def calls(days, service=False):
        total, missing = ZERO, 0
        for day in days:
            value = week_rate(day, service)
            if value is None:
                missing += 1
            else:
                total += value
        return total, missing

    selected_weeks = [d for d in weeks if selected.contains(d)]
    elapsed_weeks = [d for d in weeks if ytd.contains(d)]
    monthly = _totals(selected.work, calls(selected_weeks), mode)
    year = _totals(ytd.work, calls(elapsed_weeks), mode)
    figures = pay(contract, monthly.total, year.total, period, first=first)
    source, per_week, complete = rate(period.start)
    service = _totals(selected.service, calls(selected_weeks, True), mode)
    service_ytd = _totals(ytd.service, calls(elapsed_weeks, True), mode)
    if span:
        credits.extend(DatedCredit(d, "calls", week_rate(d)) for d in selected_weeks)
    report = Month(
        period,
        ", ".join(sorted(selected.work.releases)) or release,
        monthly,
        year,
        figures,
        selected_weeks,
        source,
        per_week,
        complete,
        ytd_release=", ".join(sorted(ytd.work.releases)),
        service_total=service.total,
        service_ytd=service_ytd.total,
        service_missing=service.missing_calls,
        service_ytd_missing=service_ytd.missing_calls,
        fallback_lines=fallback_lines,
        date_conflicts=conflicts,
        year_only=year_only,
        year_only_visits=year_visits,
        pending_badge=pending,
        unvalued_visits=unvalued_visits,
        credits=credits,
    )
    estimates = read_agreements(db, include_estimates=True)
    for case, complex_case, active, amounts in current:
        report.rows.append(case)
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
            report, codes, db, active, catalog, amounts, release, available, estimates
        )
    report.top = sorted(codes.values(), key=lambda x: (-x.count, x.code))[:10]
    weeks_by_month = defaultdict(list)
    for day in weeks:
        weeks_by_month[stamp(day[:7])].append(day)
    selected_trend = defaultdict(Decimal)
    for credit in credits:
        m = stamp(credit.day[:7])
        if credit.amount is not None:
            selected_trend[m] += credit.amount
        elif credit.family == "calls":
            report.trend_missing[m] = report.trend_missing.get(m, 0) + 1
    m = prior
    while m < end:
        if m >= first_month:
            start = year_start(m, contract.start_month)
            report.call_rates[start] = rate(start)[:2]
        if span and m >= first_month:
            total = selected_trend[m]
        else:
            item = _totals(months[m], calls(weeks_by_month[m]), mode)
            total = item.total
            if item.missing_calls:
                report.trend_missing[m] = item.missing_calls
        report.trend.append((m, total))
        m = shift(m, 1)

    def matched(window, days):
        by_month = defaultdict(list)
        for day in days:
            by_month[day[:7]].append(day)
        return {
            key: _totals(window.reported[key], calls(by_month[key]), mode)
            for key in entries
            if window.first[:7] <= key <= window.last[:7]
        }

    report.hospital = compare(
        report,
        entries,
        contract,
        matched(selected, selected_weeks),
        selected.reported_cases,
        matched(ytd, elapsed_weeks),
        ytd.reported_cases,
        span=span,
    )
    _breakdown(report, groups, timed, mode)
    return report
