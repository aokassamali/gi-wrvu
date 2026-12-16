"""Build review cards from saved snapshots, without rerunning the engine."""

import csv
import json
from collections import Counter
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from itertools import pairwise

from giwrvu.engine.choices import controls, review_lines
from giwrvu.engine.resolve import flag_message
from giwrvu.web.wording import FLAGS, UNKNOWN

PROCEDURES = {
    "ercp": "ERCP",
    "eus": "EUS",
    "egd": "EGD",
    "colon": "Colonoscopy",
    "sig": "Flex sig",
}
LEVELS = {"needs": "Needs you", "check": "Check", "clear": "Clear"}


def _date(value):
    if len(value) == 10:
        return date.fromisoformat(value).strftime("%a %d %b %Y")
    if len(value) == 7:
        return date.fromisoformat(value + "-01").strftime("%b %Y")
    return value


def _flags(keys):
    return [
        {
            "key": key,
            "level": key.partition(":")[0],
            "message": FLAGS.get(key, UNKNOWN).sentence,
        }
        for key in sorted(keys, key=lambda k: not k.startswith("needs:"))
        if key != "needs:unmapped"
    ]


def example_card(root):
    """Render the normal card using only a fake action, phrase and price."""
    sample = root / "sample"
    with (sample / "catalog/actions.csv").open(encoding="utf-8-sig") as source:
        action = next(r for r in csv.DictReader(source) if r["action_id"] == "piece")
    with (sample / "fee_schedule.csv").open(encoding="utf-8-sig") as source:
        fee = next(r for r in csv.DictReader(source) if r["code"] == action["code"])
    return {
        "level": "check",
        "number": 1,
        "family": "Example",
        "status": "draft",
        "release": fee["release"],
        "words": [
            {"text": "token", "kind": "coded", "links": "1"},
            {"text": " "},
            {"text": "hazy", "kind": "extra"},
        ],
        "flags": [
            {
                "level": "check",
                "message": FLAGS["check:extra_words"].sentence,
            }
        ],
        "lines": [
            {
                "line_id": 1,
                "display": action["code"],
                "label": action["label"],
                "phrases": ["token"],
                "units": 1,
                "credit": fee["work_rvu"],
            }
        ],
        "total": _total(fee["work_rvu"]),
    }


def _words(text, spans, lines):
    # Split at every edge so an overlapping size or multiple sources never
    # duplicate characters. Jinja escapes every text fragment individually.
    edges = {0, len(text)}
    for span in spans:
        edges.update((span["start"], span["end"]))
    edges = sorted(edges)
    for start, end in pairwise(edges):
        covering = [s for s in spans if s["start"] <= start and s["end"] >= end]
        kind = (
            min(covering, key=lambda s: s["end"] - s["start"])["class"]
            if covering
            else None
        )
        links = [
            str(line["line_id"])
            for line in lines
            if any(left <= start and right >= end for left, right in line["spans"])
        ]
        yield {"text": text[start:end], "kind": kind, "links": " ".join(links)}


def _amount(value):
    return str(Decimal(value).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def _total(value, missing=0):
    if value is None:
        return "n/a"
    extra = f" + {missing} unvalued" if missing else ""
    return f"{_amount(value)} wRVU{extra}"


def _card(row, lines, number, catalog):
    text = row["raw_text"]
    spans = json.loads(row["spans"])
    options = controls(row, lines, catalog) if catalog else {}
    for line in lines:
        line["spans"] = json.loads(line["spans"])
        line["phrases"] = [text[left:right] for left, right in line["spans"]]
        line["modifiers"] = json.loads(line["modifiers"])
        line["display"] = "-".join([line["code"], *line["modifiers"]])
        line["flags"] = _flags(json.loads(line["reasons"]))
        if line["dropped"]:
            line["why"] = flag_message(line["drop_reason"])
        line["credit"] = (
            _amount(line["wrvu_credited"])
            if line["wrvu_credited"] is not None
            else "n/a"
        )
    active = [line for line in lines if not line["dropped"]]
    known = [
        Decimal(line["wrvu_credited"])
        for line in active
        if line["wrvu_credited"] is not None
    ]
    missing = len(active) - len(known) if active else 1
    exact = row["credited_unrounded"]
    total = Decimal(exact) if exact is not None else sum(known) if known else None
    return {
        **options,
        "id": row["case_id"],
        "context": row["family"],
        "revision": row["revision"],
        "later_reason": row["later_reason"],
        "group": row["flag_level"] if row["status"] == "draft" else row["status"],
        "screening": row["screening"],
        "extent": row["extent_reached"],
        "parts": [dict(s, text=text[s["start"] : s["end"]]) for s in spans],
        "number": number,
        "level": row["flag_level"],
        "status": row["status"],
        "family": PROCEDURES.get(row["family"], "Procedure type needed"),
        "raw": text,
        "words": list(_words(text, spans, lines)),
        "flags": _flags(json.loads(row["reasons"])),
        "lines": lines,
        "codes": " · ".join(line["display"] for line in active),
        "total": _total(total, missing),
        "value": total,
        "missing": missing,
        "note": row["note"],
        "release": row["release"],
    }


def _subtotal(cards, confirmed):
    subset = [card for card in cards if (card["status"] == "confirmed") == confirmed]
    values = [card["value"] for card in subset if card["value"] is not None]
    if subset and not values:
        return "n/a"
    return _total(sum(values, Decimal(0)), sum(card["missing"] for card in subset))


def review_page(db, case_id=None, catalog=None):
    """One site and stored date per view. Select the latest intake by default."""
    sessions = [
        dict(row, label=f"{_date(row['service_date'])} · {row['name']}")
        for row in db.execute(
            """SELECT max(case_id) AS latest, service_date, site_id, name
               FROM cases JOIN sites USING(site_id)
               GROUP BY site_id, service_date ORDER BY latest DESC"""
        )
    ]
    if not sessions:
        return {"cards": []}
    selected = sessions[0]
    if case_id is not None:
        key = db.execute(
            "SELECT site_id, service_date FROM cases WHERE case_id=?", (case_id,)
        ).fetchone()
        if key:
            selected = next(
                s for s in sessions if (s["site_id"], s["service_date"]) == tuple(key)
            )
    cards = []
    for row in db.execute(
        """SELECT * FROM cases WHERE site_id=? AND service_date=?
           ORDER BY CASE status WHEN 'draft' THEN 0 WHEN 'confirmed' THEN 1 ELSE 2 END,
           CASE flag_level WHEN 'needs' THEN 0 WHEN 'check' THEN 1 ELSE 2 END, case_id""",
        (selected["site_id"], selected["service_date"]),
    ):
        lines = db.execute(
            "SELECT * FROM case_lines WHERE case_id=? ORDER BY dropped, line_id",
            (row["case_id"],),
        )
        cards.append(_card(row, review_lines(row, lines), len(cards) + 1, catalog))
    return {
        "sessions": sessions,
        "selected": selected,
        "cards": cards,
        "counts": Counter(card["group"] for card in cards),
        "groups": {**LEVELS, "confirmed": "Confirmed", "review_later": "Review later"},
        "draft": _subtotal(cards, False),
        "confirmed": _subtotal(cards, True),
    }
