"""Summary navigation, the cases table and its single Review editor."""

from datetime import date
from urllib.parse import urlencode

from giwrvu.engine.pay import DAY, PERIODS
from giwrvu.preferences import assume_one
from giwrvu.reports.summary import TYPES, type_key
from giwrvu.web.review import review_card, undo_info

SECTIONS = {
    "pay": "Pay",
    "hospital": "Hospital check",
    "weeks": "Call weeks",
    "detail": "More detail",
}
COLUMNS = {
    "date": "Date",
    "case": "Case",
    "type": "Type",
    "credit": "wRVUs",
    "status": "Status",
}
FILTERS = {"all": "All", "confirmed": "Confirmed", "review": "To review"}
STATUS = {"confirmed": "Confirmed", "draft": "To review", "review_later": "Set aside"}
ROW_SIZES = (10, 25, 50, 100)


def _integer(value, default=0):
    return int(value) if value and value.isdecimal() and len(value) <= 18 else default


def _row_size(args, db):
    size = _integer(args.get("rows"))
    if size in ROW_SIZES:
        return size
    if "limit" in args:
        return 100 if _integer(args["limit"]) >= 100 else 50
    if db is not None:
        saved = db.execute(
            "SELECT value FROM app_settings WHERE name='summary.rows'"
        ).fetchone()
        if saved and _integer(saved[0]) in ROW_SIZES:
            return int(saved[0])
    return ROW_SIZES[0]


def state(args, db=None):
    """Carry only known display choices across form submissions."""
    # Checkboxes send repeated fields. Links and hidden inputs use a single list.
    requested = set(",".join(args.getlist("types")).split(","))
    if args.get("all_types") == "1":
        requested.clear()
    return {
        "period": args.get("period", "month"),
        "month": args.get("month", ""),
        "sort": args.get("sort") if args.get("sort") in COLUMNS else "date",
        "order": "asc" if args.get("order") == "asc" else "desc",
        "status": args.get("status") if args.get("status") in FILTERS else "all",
        "types": ",".join(key for key in TYPES if key in requested),
        "rows": _row_size(args, db),
        "page": max(1, _integer(args.get("page"))),
        "units": "dollars" if args.get("units") == "dollars" else "work",
    }


def url(options, section="", **changes):
    path = "/summary" + ("/" + section if section else "")
    if changes.keys() & {"sort", "status", "types", "rows", "period", "month"}:
        changes["page"] = 1
    return path + "?" + urlencode(options | changes)


def review_query(options, place):
    return "?" + urlencode(options | {"summary": 1, "place": place})


def date_label(day, year=True):
    return f"{day:%b} {day.day}" + (f", {day.year}" if year else "")


def service_date_label(stamp):
    if len(stamp) == 7:
        return date.fromisoformat(stamp + "-01").strftime("%b %Y")
    if len(stamp) == 10:
        return date_label(date.fromisoformat(stamp))
    return stamp


def navigation(span, contract, today):
    periods = {key: name for key, (name, _) in PERIODS.items()}
    if contract.length_years:
        periods["contract"] = "Contract"
    first, last = span.first, span.through
    return {
        "span": span,
        "periods": periods,
        "sections": SECTIONS,
        "dates": f"{date_label(first, first.year != last.year)} – {date_label(last)}",
        "starts": date_label(first) if first > today else None,
        "before": (first - DAY).isoformat()[:7] if first.year > 4 else None,
        "after": (span.end + DAY).isoformat()[:7] if span.end < today else None,
        "date_label": date_label,
        "service_date_label": service_date_label,
    }


def type_label(case):
    return TYPES[type_key(case.family)][0]


def cases_table(
    db, reviewer, contract, report, options, args, focus, move, selected_types
):
    status = options["status"]
    rows = [
        r
        for r in report.rows
        if (not selected_types or type_key(r.family) in selected_types)
        and (status == "all" or (r.status == "confirmed") == (status == "confirmed"))
    ]
    key = {
        "date": lambda r: r.service_date,
        "case": lambda r: r.raw.casefold(),
        "type": type_label,
        "credit": lambda r: (r.credit is not None, r.credit),
        "status": lambda r: STATUS[r.status],
    }[options["sort"]]
    rows.sort(key=lambda r: (key(r), r.case_id), reverse=options["order"] == "desc")

    if focus is None:
        focus = _integer(args.get("edit") or args.get("delete"))
        if focus:
            move = "delete" if "delete" in args else "edit"
    places = {row.case_id: index for index, row in enumerate(rows)}
    place = places.get(focus)
    size = options["rows"]
    pages = (len(rows) + size - 1) // size
    # A changed sort key can move the open case in either direction.
    options["page"] = (
        place // size + 1 if place is not None else min(options["page"], pages or 1)
    )
    start = (options["page"] - 1) * size
    visible = rows[start : start + size]
    anchor = focus
    if focus and place is None:
        index = min(max(0, _integer(args.get("place")) - start), len(visible) - 1)
        anchor = visible[index].case_id if visible else None

    step = reviewer.last_step
    undo = (
        undo_info(step)
        if step
        and (step.key == focus or any(r.case_id == step.key for r in report.rows))
        else None
    )
    data = {
        "rows": visible,
        "columns": COLUMNS,
        "type_label": type_label,
        "filters": FILTERS,
        "statuses": STATUS,
        "count": len(rows),
        "pages": pages,
        "row_sizes": ROW_SIZES,
        "undo": undo,
        "undo_query": review_query(
            options, places.get(step.key, _integer(args.get("place")))
        )
        if undo
        else None,
        "focus": anchor,
        "move": move,
        "card": None,
    }
    if place is None or move in ("cancel", "deleted"):
        return data
    if move == "delete":
        card = {"id": focus, "deletion": reviewer.deletion(focus)}
    else:
        selected = db.execute(
            "SELECT *, NULL AS reference FROM cases WHERE case_id=?", (focus,)
        ).fetchone()
        card = review_card(db, selected, reviewer.catalog, contract, assume_one(db))
        card["editing"] = True
        data.update(
            selected=selected,
            sites=db.execute(
                "SELECT site_id,name FROM sites ORDER BY site_id"
            ).fetchall(),
        )
    data.update(card=card, return_query=review_query(options, place))
    return data
