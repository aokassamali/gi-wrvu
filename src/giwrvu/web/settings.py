"""Settings pages and the bookmarks that used to share one long screen."""

from calendar import month_name

from giwrvu import agreements, second_reader
from giwrvu.contract import DATE_BASES, available_bases, read_contract, releases
from giwrvu.desktop.support import reference_status
from giwrvu.extract.local_reader import MODEL
from giwrvu.preferences import assume_one, coding_defaults, extent_options

PAGES = {
    "contract": (
        "My contract",
        ("contract", "my-setup", "agreed", "hospital-values", "recalculated"),
    ),
    "coding": ("Coding choices", ("coding", "aliases", "dates")),
    "sharing": ("Sharing", ("sharing", "feedback", "feedback-history")),
    "backups": ("Backups", ("support", "export", "this-mac")),
    "medicare": ("Medicare files and AI reader", ("medicare-files", "reader")),
    "advanced": ("Advanced", ("advanced", "get-help", "help", "updates")),
}
DESTINATIONS = {
    anchor: key for key, (_, anchors) in PAGES.items() for anchor in anchors
}


def row_states(db, settings, desktop):
    contract = read_contract(db, settings)
    credit = "Full" if contract.credit_mode == "full" else "Adjusted"
    rate = "No rate yet" if contract.rate_per_wrvu is None else "Rate set"
    dates = {"day": "Full dates", "month": "Month and year", "year": "Year only"}
    saved = db.execute(
        "SELECT (SELECT count(*) FROM reviewed_rows) + (SELECT count(*) FROM comparison_answers)"
    ).fetchone()[0]
    sharing = "Off"
    backups = "Local export"
    files = "Local files"
    if desktop:
        if desktop.sharing.enabled:
            sharing = "Paused" if desktop.sharing.failed else "On"
        copies = desktop.store.backups()
        backups = (
            "Latest · " + copies[0].stem.partition("-")[2][:10]
            if copies
            else "No backups yet"
        )
        files = reference_status(db)
        reader = desktop.reader.values()
        ai = "ready" if reader["verified"] else "off"
        if reader["busy"] or reader["checking"]:
            ai = "checking"
    else:
        ai = "ready" if second_reader.settings(db).get("reader.sha256") else "off"
    return {
        "contract": f"{credit} credit · {rate}",
        "coding": dates[settings.date_precision],
        "sharing": sharing,
        "backups": backups,
        "medicare": f"{files} · AI {ai}",
        "advanced": f"{saved:,} saved {'answer' if saved == 1 else 'answers'}",
    }


def page_data(db, section, settings, catalog, prompts, desktop):
    """Keep the lists of saved answers, phrases and reports off the index."""
    if not section:
        return {"states": row_states(db, settings, desktop)}
    if section == "contract":
        agreed = agreements.read_agreements(db, include_estimates=True)
        return {
            "contract": read_contract(db, settings),
            "month_names": month_name,
            "releases": releases(db),
            "bases": available_bases(db),
            "date_bases": DATE_BASES,
            "count_agreed": agreements.enabled(db),
            "agreed_rows": [
                (r, agreed.get(agreements.key(r))) for r in agreements.options(catalog)
            ],
            "hospital_values": db.execute(
                "SELECT * FROM hospital_values ORDER BY code,modifier"
            ).fetchall(),
        }
    if section == "coding":
        extents = extent_options(catalog)
        return {
            "coding": coding_defaults(db, settings),
            "assume_one": assume_one(db),
            "extents": prompts("extent", extents, "eus").options if extents else {},
            "aliases": [
                dict(r, label=catalog.actions[r["action_id"]][0].label)
                for r in db.execute(
                    "SELECT * FROM personal_aliases ORDER BY context,phrase"
                )
                if r["action_id"] in catalog.actions
            ],
        }
    if section == "sharing" and desktop:
        return {
            "messages": desktop.messages.history(),
            "support": desktop.sharing_status(),
        }
    if section == "backups" and desktop:
        return {"support": {"backups": desktop.store.backups()}}
    if section == "medicare":
        changes = None
        if desktop and getattr(desktop, "medicare", None):
            from giwrvu.desktop.medicare_web import changes as revisions

            changes = revisions(db, read_contract(db, settings).credit_mode)
        return {
            "support": {"files": reference_status(db)} if desktop else None,
            "revision_info": changes,
            "model_name": MODEL,
            "reader": second_reader.settings(db),
        }
    if section == "advanced":
        return {
            "support": desktop.advanced_settings() if desktop else None,
            "entries": db.execute(
                "SELECT * FROM reviewed_rows ORDER BY reviewed_on DESC, label"
            ).fetchall(),
            "comparisons": db.execute(
                "SELECT * FROM comparison_answers ORDER BY reviewed_on DESC, label, site"
            ).fetchall(),
        }
    return {}
