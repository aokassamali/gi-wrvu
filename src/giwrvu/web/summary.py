"""Summary navigation, the cases table and its single Review editor."""

from datetime import date
from urllib.parse import urlencode

from giwrvu.engine.pay import DAY, PERIODS
from giwrvu.preferences import assume_one
from giwrvu.web.review import review_card, undo_info

SECTIONS = {
    "pay": "Pay",
    "hospital": "Hospital check",
    "weeks": "Call weeks",
    "detail": "More detail",
}
COLUMNS = {"date": "Date", "case": "Case", "credit": "wRVUs", "status": "Status"}
FILTERS = {"all": "All", "confirmed": "Confirmed", "review": "To review"}
STATUS = {"confirmed": "Confirmed", "draft": "To review", "review_later": "Set aside"}


def _integer(value, default=0):
    return int(value) if value and value.isdecimal() and len(value) <= 18 else default


def state(args):
    """Carry only known display choices across form submissions."""
    return {
        "period": args.get("period", "month"),
        "month": args.get("month", ""),
        "sort": args.get("sort") if args.get("sort") in COLUMNS else "date",
        "order": "asc" if args.get("order") == "asc" else "desc",
        "status": args.get("status") if args.get("status") in FILTERS else "all",
        "limit": max(50, _integer(args.get("limit"))),
        "units": "dollars" if args.get("units") == "dollars" else "work",
    }


def url(options, section="", **changes):
    path = "/summary" + ("/" + section if section else "")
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


def cases_table(db, reviewer, contract, report, options, args, focus, move):
    status = options["status"]
    rows = [
        r
        for r in report.rows
        if status == "all" or (r.status == "confirmed") == (status == "confirmed")
    ]
    key = {
        "date": lambda r: r.service_date,
        "case": lambda r: r.raw.casefold(),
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
    if place is not None and place >= options["limit"]:
        # A changed sort key may move the open case beyond the last visible page.
        options["limit"] = (place // 50 + 1) * 50
    visible = rows[: options["limit"]]
    anchor = focus
    if focus and place is None:
        index = min(_integer(args.get("place")), len(visible) - 1)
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
        "filters": FILTERS,
        "statuses": STATUS,
        "count": len(rows),
        "more": rows[options["limit"]].case_id if len(rows) > len(visible) else None,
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
