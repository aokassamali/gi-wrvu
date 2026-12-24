"""One-to-one comparisons of billed lines and active, confirmed log lines."""

import json
from collections import defaultdict, deque
from dataclasses import dataclass
from decimal import Decimal
from itertools import groupby

from giwrvu.contract import DATE_BASES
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
    agreed: bool = False
    release: str = ""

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
                  l.wrvu_full,l.wrvu_adjusted,l.release,l.agreed_wrvu,l.agreed_on,l.reasons,c.reasons AS case_reasons
           FROM cases c JOIN sites s USING(site_id) JOIN case_lines l USING(case_id)
           WHERE c.status='confirmed' AND NOT l.dropped AND substr(c.service_date,1,7)=?
           ORDER BY c.service_date,c.case_id,l.line_id""",
        (period,),
    )
    for case_id, case in groupby(rows, key=lambda row: row["case_id"]):
        lines = list(case)
        prices = line_credits(db, lines, case_reasons=lines[0]["case_reasons"])
        for row, price in zip(lines, prices, strict=True):
            yield Entry(
                row["service_date"],
                row["code"],
                tuple(json.loads(row["modifiers"])),
                row["units"],
                price.credit(contract.credit_mode),
                row["site"],
                case_id,
                row["agreed_on"] is not None,
                row["release"],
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
    confirmed = list(_confirmed(db, period, contract))
    same, local, billed = _pair(confirmed, billed, lambda r: r.detail)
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
        ", ".join(sorted({item.release for item in confirmed}))
        or contract.fee_schedule_release,
        _total_effect(same),
    )


@dataclass(frozen=True)
class DateNote:
    case_id: int
    line_id: int
    code: str
    service_date: str
    dates: tuple[str, ...]


def _details(row):
    return row["units"], tuple(sorted(json.loads(row["modifiers"])))


def _assign_dates(logged, billed, basis):
    """Prefer exact detail matches, then pair remaining occurrences in file order.

    Extra rows for a single occurrence are date candidates, never extra credit.
    """
    by_detail = defaultdict(deque)
    for line in logged:
        by_detail[_details(line)].append(line)
    dates = defaultdict(set)
    extra = []
    for row in billed:
        matches = by_detail[_details(row)]
        if matches:
            dates[matches.popleft()["line_id"]].add(row[basis])
        else:
            extra.append(row)
    waiting = deque(line for line in logged if line["line_id"] not in dates)
    for row in extra:
        if waiting:
            line = waiting.popleft()
        else:
            line = next((r for r in logged if _details(r) == _details(row)), logged[0])
        dates[line["line_id"]].add(row[basis])
    return {
        key: tuple(sorted(d for d in values if d and len(d) >= 7))
        for key, values in dates.items()
    }


def credit_dates(db, basis, *, lines=None):
    if basis == "service_date":
        return {}
    if basis not in DATE_BASES:
        raise ValueError("Unknown credit date basis.")
    billed = defaultdict(list)
    for item in db.execute(
        f"""SELECT service_date,billed_code,modifiers,units,{basis}
            FROM current_hospital_lines ORDER BY line_id"""
    ):
        billed[item["service_date"], item["billed_code"]].append(item)
    if lines is None:
        lines = db.execute(
            """SELECT c.service_date,l.line_id,l.code,l.modifiers,l.units
               FROM cases c JOIN case_lines l USING(case_id)
               WHERE c.status='confirmed' AND NOT l.dropped
               ORDER BY c.service_date,l.code,l.line_id"""
        )
    else:
        lines = sorted(
            (
                line
                for line in lines
                if line["status"] == "confirmed" and line["line_id"] is not None
            ),
            key=lambda line: (line["service_date"], line["code"], line["line_id"]),
        )
    result = {}
    for key, rows in groupby(lines, key=lambda row: (row["service_date"], row["code"])):
        if key in billed:
            result.update(_assign_dates(list(rows), billed[key], basis))
    return result
