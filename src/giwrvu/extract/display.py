"""Four groups shown on a review sheet. Only a performed action can hide its exam."""

from giwrvu.extract.phrases import BASE
from giwrvu.extract.reader import Reading


def groups(result, catalog, *, as_coded=False):
    done, other, hidden = [], [], set()
    for action in result.actions:
        name = action.action_id
        if name not in catalog.actions:
            continue
        if (action.not_done or "check:negated_or_attempted" in action.flags) and not (
            as_coded and name in BASE.values()
        ):
            other.append(name)
        else:
            done.append(name)
            base = BASE.get(action.context)
            if base and name != base:
                hidden.add(base)
    performed = list(dict.fromkeys(name for name in done if name not in hidden))
    yield "Done", performed
    yield "Not done", list(dict.fromkeys(other))
    for title, spans in (
        ("Planned", getattr(result, "planned", ())),
        ("History", result.history),
    ):
        yield title, list(dict.fromkeys(a for span in spans for a in span.action_ids))


def displayed(result, catalog, *, as_coded=False):
    items = dict(groups(result, catalog, as_coded=as_coded))
    return Reading(
        *(frozenset(items[k]) for k in ("Done", "History", "Not done", "Planned"))
    )
