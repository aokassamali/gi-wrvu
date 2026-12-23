"""Explicit price changes reuse saved codes, modifiers, units and agreed amounts."""

import json
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal

from giwrvu.contract import releases
from giwrvu.engine.visits import visit_price
from giwrvu.pricing import reprice
from giwrvu.reports.hospital_lines import credit_dates
from giwrvu.reports.month import month_report


def _text(number):
    return str(number) if number is not None else None


def active_lines(db, key):
    return db.execute(
        "SELECT * FROM case_lines WHERE case_id=? AND NOT dropped ORDER BY line_id",
        (key,),
    ).fetchall()


def apply_case(db, row, release):
    key = row["case_id"]
    active = active_lines(db, key)
    result = reprice(db, active, release, row["credit_mode"])
    fields = ("line_id", "release", "wrvu_full", "wrvu_adjusted")

    def record(lines):
        return json.dumps([{k: r[k] for k in fields} for r in lines])

    db.execute(
        "UPDATE cases SET release=?,credited_unrounded=?,revision=revision+1 WHERE case_id=?",
        (release, _text(result.credited_unrounded), key),
    )
    for line, price in zip(active, result.lines, strict=True):
        db.execute(
            """UPDATE case_lines SET release=?,wrvu_full=?,wrvu_adjusted=?,
            wrvu_credited=?,family_base=? WHERE line_id=?""",
            (
                release,
                _text(price.full),
                _text(price.adjusted),
                _text(price.credited),
                price.family_base,
                line["line_id"],
            ),
        )
    db.execute(
        "UPDATE case_lines SET release=? WHERE case_id=? AND dropped", (release, key)
    )
    after = record(active_lines(db, key))
    db.execute(
        "INSERT INTO corrections(case_id,before,after) VALUES (?,?,?)",
        (key, record(active), after),
    )
    return after


def _visit(db, row, release, contract):
    modifier = next(iter(json.loads(row["modifiers"])), "")
    price = visit_price(db, release, row["code"], modifier, contract.credit_uplift)
    fields = (
        "release",
        "wrvu_plain",
        "wrvu_uplift",
        "wrvu_full",
        "wrvu_credited",
        "price_source",
    )
    values = (
        release,
        _text(price.plain),
        _text(price.uplift),
        _text(price.full),
        _text(price.credited),
        price.source,
    )
    db.execute(
        """UPDATE visits SET release=?,wrvu_plain=?,wrvu_uplift=?,wrvu_full=?,wrvu_credited=?,
                 price_source=?,revision=revision+1 WHERE visit_id=?""",
        (*values, row["visit_id"]),
    )
    after = json.dumps(dict(zip(fields, values, strict=True)))
    db.execute(
        "INSERT INTO corrections(visit_id,before,after) VALUES (?,?,?)",
        (row["visit_id"], json.dumps({k: row[k] for k in fields}), after),
    )
    return after


def _periods(db, contract):
    dates = credit_dates(db, contract.credit_date_basis)
    periods = defaultdict(set)
    for (
        key,
        day,
        line_id,
    ) in db.execute("""SELECT case_id,service_date,line_id FROM cases JOIN case_lines USING(case_id)
        WHERE status='confirmed' AND NOT dropped AND length(service_date)>=7"""):
        periods[key].add(dates.get(line_id, (day,))[0][:7])
    visits = {
        key: day[:7]
        for key, day in db.execute(
            "SELECT visit_id,service_date FROM visits WHERE length(service_date)>=7"
        )
    }
    return periods, visits


def months(db, contract):
    periods, visits = _periods(db, contract)
    return sorted(set(visits.values()).union(*periods.values()), reverse=True)


@dataclass(frozen=True)
class Difference:
    period: str
    old: Decimal | None
    new: Decimal | None

    @property
    def delta(self):
        if self.new is not None and self.old is not None:
            return self.new - self.old


def calculate(db, contract, catalog, target, chosen):
    """Run under a savepoint for preview and under the write lock for acceptance."""
    if not chosen or target not in releases(db) or chosen - set(months(db, contract)):
        raise ValueError(
            "Choose a loaded release and at least one month with saved work."
        )
    periods, visits = _periods(db, contract)
    cases = {key for key, dates in periods.items() if dates & chosen}
    missing = set().union(*(periods[k] for k in cases)) - chosen
    if missing:
        raise ValueError(
            "A case spans credit months. Also select "
            + ", ".join(sorted(missing))
            + "."
        )

    def total(month):
        return month_report(db, month, contract, catalog).month.total

    before = {month: total(month) for month in sorted(chosen)}
    changed = []
    for key in cases:
        row = db.execute("SELECT * FROM cases WHERE case_id=?", (key,)).fetchone()
        changed.append(("case", key, row["revision"], apply_case(db, row, target)))
    for key, month in visits.items():
        if month in chosen:
            row = db.execute("SELECT * FROM visits WHERE visit_id=?", (key,)).fetchone()
            changed.append(
                ("visit", key, row["revision"], _visit(db, row, target, contract))
            )
    return [
        Difference(month, old, total(month)) for month, old in before.items()
    ], changed
