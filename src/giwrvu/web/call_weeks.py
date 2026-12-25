"""Calendar rows are a view of saved seven-day intervals, never their keys."""

from calendar import Calendar, day_name
from dataclasses import dataclass
from datetime import date

from giwrvu.contract import change_week, save_contract
from giwrvu.engine.pay import DAY, Period, shift
from giwrvu.web.summary import date_label


@dataclass
class Week:
    days: list[date]
    operation: str
    label: str


def _dates(first):
    return f"{date_label(first)} – {date_label(first + 6 * DAY)}"


def calendar_view(db, args, report, today):
    center = report.period.month
    if args.get("calendar"):
        center = Period.for_month(args["calendar"], 1).month
    preference = db.execute(
        "SELECT value FROM app_settings WHERE name='summary.first_weekday'"
    ).fetchone()
    calendar = Calendar(int(preference[0]) if preference else 0)
    marked = {}
    legacy = []
    upcoming = 0
    first, last = shift(center, -1), shift(center, 1)
    for (key,) in db.execute("SELECT week_start FROM call_weeks ORDER BY week_start"):
        upcoming += key > today.isoformat()
        if len(key) == 7:
            if (
                key in report.weeks
                or first.isoformat()[:7] <= key <= last.isoformat()[:7]
            ):
                legacy.append(key)
            continue
        start = date.fromisoformat(key)
        if first - 12 * DAY <= start < shift(last, 1) + 6 * DAY:
            for i in range(7):
                marked[start + i * DAY] = start

    months = {}
    conflicts = {}
    for month in (first, center, last):
        rows = []
        for days in calendar.monthdatescalendar(month.year, month.month):
            start = days[0]
            saved = sorted({marked[d] for d in days if d in marked})
            if saved == [start]:
                operation, label = "remove", f"On call · {_dates(start)} · Remove"
            elif saved:
                operation = "inspect"
                label = f"{_dates(start)} · On call " + ", ".join(map(_dates, saved))
                if args.get("inspect") == start.isoformat():
                    conflicts = {d: _dates(d) for d in saved}
            else:
                operation, label = "add", f"Mark on call · {_dates(start)}"
            rows.append(Week(days, operation, label))
        months[month] = rows

    return {
        "center": center.isoformat()[:7],
        "previous": shift(center, -3).isoformat()[:7] if center.year > 3 else None,
        "following": shift(center, 3).isoformat()[:7] if center.year < 9998 else None,
        "weekdays": list(day_name),
        "first_weekday": calendar.firstweekday,
        "headings": [day_name[i][:3] for i in calendar.iterweekdays()],
        "months": months,
        "marked": marked,
        "upcoming": upcoming,
        "legacy": legacy,
        "conflicts": conflicts,
    }


def save_week(db, settings, operation, week_start, first_weekday, value):
    if operation == "weekday":
        if first_weekday not in {str(n) for n in range(7)}:
            raise ValueError("Choose a day of the week.")
        db.execute(
            "INSERT OR REPLACE INTO app_settings VALUES ('summary.first_weekday', ?)",
            (first_weekday,),
        )
    elif operation == "value":
        db.execute("BEGIN IMMEDIATE")
        save_contract(db, settings, {"call_week_wrvu": value})
    elif operation == "remove" and len(week_start) == 7:
        Period.for_month(week_start, 1)
        change_week(db, week_start, operation)
    else:
        try:
            day = date.fromisoformat(week_start)
            if day.isoformat() != week_start or not 3 <= day.year <= 9998:
                raise ValueError
        except ValueError:
            raise ValueError("Choose a valid week start date.") from None
        if operation != "inspect":
            change_week(db, day, operation)
