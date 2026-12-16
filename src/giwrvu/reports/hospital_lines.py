"""One-to-one comparisons of billed lines and active, confirmed log lines."""

import json
from collections import defaultdict, deque
from dataclasses import dataclass
from decimal import Decimal
from itertools import groupby

from giwrvu.contract import DATE_BASES, releases
from giwrvu.engine.value import ZERO
from giwrvu.pricing import line_credits


@dataclass
class Entry:
    day: str
    code: str
    modifiers: tuple[str, ...]
    units: int
    amount: Decimal | None
    site: str
    case_id: int | None = None

    @property
    def detail(self):
        return self.day, self.code, self.units, tuple(sorted(self.modifiers))


@dataclass
class Pair:
    local: Entry | None
    hospital: Entry | None

    @property
    def effect(self):
        local = self.local.amount if self.local else ZERO
        hospital = self.hospital.amount if self.hospital else ZERO
        return local - hospital if local is not None else None


@dataclass
class Group:
    label: str
    items: list[Pair]

    @property
    def effect(self):
        return _total_effect(self.items)


def _total_effect(items):
    amounts = [item.effect for item in items]
    return None if None in amounts else sum(amounts, ZERO)


@dataclass
class Discrepancies:
    import_id: int
    total_lines: int
    matched: int
    groups: list[Group]
    release: str
    matched_effect: Decimal | None


def _confirmed(db, period, contract):
    rows = db.execute(
        """SELECT c.case_id,c.service_date,s.name AS site,l.code,l.modifiers,l.units,
                  l.wrvu_full,l.wrvu_adjusted,l.release
           FROM cases c JOIN sites s USING(site_id) JOIN case_lines l USING(case_id)
           WHERE c.status='confirmed' AND NOT l.dropped AND substr(c.service_date,1,7)=?
           ORDER BY c.service_date,c.case_id,l.line_id""",
        (period,),
    )
    release = contract.fee_schedule_release
    available = release in releases(db)
    for case_id, case in groupby(rows, key=lambda row: row["case_id"]):
        lines = list(case)
        prices = line_credits(db, lines, release, available)
        for row, price in zip(lines, prices, strict=True):
            yield Entry(
                row["service_date"],
                row["code"],
                tuple(json.loads(row["modifiers"])),
                row["units"],
                price.credit(contract.credit_mode),
                row["site"],
                case_id,
            )


def _pair(local, hospital, key):
    # Consume each occurrence at most once, including repeated codes on one date.
    remaining = defaultdict(deque)
    for item in hospital:
        remaining[key(item)].append(item)
    paired, unmatched = [], []
    for item in local:
        candidates = remaining.get(key(item))
        if candidates:
            paired.append(Pair(item, candidates.popleft()))
        else:
            unmatched.append(item)
    return paired, unmatched, [r for batch in remaining.values() for r in batch]


def discrepancies(db, period, contract):
    rows = db.execute(
        """SELECT * FROM current_hospital_lines
           WHERE substr(service_date,1,7)=? ORDER BY service_date,line_id""",
        (period,),
    ).fetchall()
    if not rows:
        return None
    billed = [
        Entry(
            row["service_date"],
            row["billed_code"],
            tuple(json.loads(row["modifiers"])),
            row["units"],
            Decimal(row["wrvu"]),
            row["site"],
        )
        for row in rows
    ]
    same, local, billed = _pair(
        _confirmed(db, period, contract), billed, lambda r: r.detail
    )
    changed, local, billed = _pair(local, billed, lambda r: (r.day, r.code))
    different, local, billed = _pair(local, billed, lambda r: r.day)
    return Discrepancies(
        rows[0]["import_id"],
        len(rows),
        len(same),
        [
            Group("In the hospital file only", [Pair(None, r) for r in billed]),
            Group("In my log only", [Pair(r, None) for r in local]),
            Group("Same date, different code", different),
            Group("Same code, different units or modifiers", changed),
        ],
        contract.fee_schedule_release,
        _total_effect(same),
    )


def dated_cases(basis):
    """SQL relation shared by the month picker and totals. Never mutate service dates."""
    if basis == "service_date":
        return "(SELECT *,service_date AS credit_date,0 AS fallback FROM cases)"
    if basis not in DATE_BASES:
        raise ValueError("Unknown credit date basis.")
    # A different-code candidate is never a source for a credit date.
    # Avoid assigning a single hospital row to several same-day cases.
    return f"""(
        WITH local AS (
            SELECT DISTINCT c.case_id, c.service_date, l.code
            FROM cases c JOIN case_lines l USING(case_id)
            WHERE c.status='confirmed' AND NOT l.dropped
        ), needed AS (
            SELECT service_date,code,count(*) AS n FROM local GROUP BY service_date,code
        ), billed AS (
            SELECT service_date,billed_code AS code,min({basis}) AS earliest,
                   max({basis}) AS latest,count(*) AS n
            FROM current_hospital_lines WHERE length({basis})>=7
            GROUP BY service_date,billed_code
        ), agreed AS (
            SELECT local.case_id,min(billed.earliest) AS credit_date
            FROM local JOIN needed USING(service_date,code)
            JOIN billed USING(service_date,code)
            GROUP BY local.case_id
            HAVING min(billed.earliest)=max(billed.latest) AND min(billed.n-needed.n)>=0
        )
        SELECT c.*,coalesce(a.credit_date,c.service_date) AS credit_date,
               (c.status='confirmed' AND a.credit_date IS NULL) AS fallback
        FROM cases c LEFT JOIN agreed a USING(case_id)
    )"""
