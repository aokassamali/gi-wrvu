"""Load the maintainer's action table and phrase dictionary without editing them."""

import csv
import json
from dataclasses import dataclass, field, fields
from pathlib import Path

from giwrvu.refdata.fee_schedule import lookup
from giwrvu.refdata.ncci import CODE
from giwrvu.settings import PROJECT_ROOT

CONTEXTS = ("ercp", "eus", "egd", "colon", "sig")
SPECIAL = {"_indication", "_ignore", "_included", "_incomplete"}
STATUSES = {"confirmed", "sheet", "lead", "disputed", "open", "unsourced"}
UNITS = {
    "one",
    "per_stent",
    "per_duct",
    "per_site",
    "addon",
    "first_15_min",
    "each_extra_15_min",
    "none",
}


class CatalogError(ValueError):
    """Invalid catalog data with a location the maintainer can check."""


@dataclass(frozen=True)
class Action:
    action_id: str
    family: str
    label: str
    variant_attr: str
    variant_value: str
    code: str
    modifier: str
    units_rule: str
    absorbs: tuple[tuple[str, str], ...]
    flag: str
    status: str
    source: str
    comparator: str
    notes: str

    @property
    def unlisted(self):
        return self.family == "unlisted" or self.variant_value == "unlisted"


@dataclass(frozen=True)
class Alias:
    context: str
    pattern: str
    action_id: str
    sets: dict[str, str | bool]
    flag: str
    notes: str


class PersonalAlias(Alias):
    """A physician-selected phrase is exact and specific to its procedure type."""


@dataclass(frozen=True)
class ContextWord:
    pattern: str
    kind: str
    site: str


@dataclass(frozen=True)
class Typical:
    action_id: str
    typical_minutes: int
    source: str


@dataclass(frozen=True)
class Catalog:
    actions: dict[str, list[Action]]
    aliases: list[Alias]
    context_words: tuple[ContextWord, ...] = ()
    typical_minutes: dict[str, int] = field(default_factory=dict)

    def typical(self, details):
        return (
            max(
                (
                    self.typical_minutes.get(a["action_id"], 0)
                    for a in json.loads(details)
                ),
                default=0,
            )
            or None
        )

    def fee_findings(self, database: Path, release: str) -> tuple[list[str], list[str]]:
        missing, unpriced = set(), set()
        for variants in self.actions.values():
            for row in variants:
                if not row.code:
                    continue
                fee = lookup(database, release, row.code, row.modifier)
                label = row.code + (f":{row.modifier}" if row.modifier else "")
                if fee is None:
                    missing.add(label)
                elif row.family != "unlisted" and not fee.has_value:
                    unpriced.add(label)
        return sorted(missing), sorted(unpriced)


def _rows(path, record):
    columns = [field.name for field in fields(record)]
    with path.open(encoding="utf-8-sig", newline="") as source:
        reader = csv.DictReader(source, strict=True)
        missing = set(columns).difference(reader.fieldnames or [])
        if missing:
            raise CatalogError(
                f"{path.name} is missing columns {', '.join(sorted(missing))}."
            )
        for row in reader:
            where = f"{path.name} line {reader.line_num}"
            required = "pattern" if record is ContextWord else "action_id"
            if None in row or None in row.values() or not row[required].strip():
                raise CatalogError(f"{where} needs a complete row and {required}.")
            yield where, {k: row[k].strip() for k in columns}


def _absorption(value, where):
    for item in value.split(";") if value else ():
        target, _, scope = item.partition("@")
        if scope not in {"always", "same_duct", "same_lesion", "same_site"}:
            raise CatalogError(f"{where} has an invalid absorbs scope.")
        yield target, scope


def _attributes(value, where):
    result = {}
    for item in value.split(";") if value else ():
        name, _, attr = item.partition("=")
        if not name or not attr:
            raise CatalogError(f"{where} has invalid sets.")
        result[name] = {"true": True, "false": False}.get(attr, attr)
    return result


def load_catalog(directory: Path = PROJECT_ROOT / "catalog") -> Catalog:
    actions: dict[str, list[Action]] = {}
    keys = set()
    for where, data in _rows(directory / "actions.csv", Action):
        data["absorbs"] = tuple(_absorption(data["absorbs"], where))
        row = Action(**data)
        key = (row.action_id, row.variant_attr, row.variant_value)
        if key in keys:
            raise CatalogError(f"{where} has a duplicate action and variant.")
        keys.add(key)
        if bool(row.variant_attr) != bool(row.variant_value):
            raise CatalogError(f"{where} needs both variant fields or neither.")
        if row.status not in STATUSES or row.units_rule not in UNITS:
            raise CatalogError(f"{where} has an invalid status or units_rule.")
        for code in (row.code, row.comparator):
            if code and not CODE.fullmatch(code):
                raise CatalogError(f"{where} needs a five-character code.")
        actions.setdefault(row.action_id, []).append(row)

    for variants in actions.values():
        for row in variants:
            for target, _ in row.absorbs:
                if target not in actions:
                    raise CatalogError(
                        f"{row.action_id} absorbs unknown action {target}."
                    )

    aliases = []
    for where, data in _rows(directory / "aliases.csv", Alias):
        data["sets"] = _attributes(data["sets"], where)
        alias = Alias(**data)
        if alias.action_id not in actions and alias.action_id not in SPECIAL:
            raise CatalogError(f"{where} points to unknown action {alias.action_id}.")
        if not alias.pattern or alias.context not in (*CONTEXTS, "any"):
            raise CatalogError(f"{where} needs a pattern and a valid context.")
        aliases.append(alias)
    words = directory / "context_words.csv"
    context_words = (
        tuple(ContextWord(**data) for _, data in _rows(words, ContextWord))
        if words.is_file()
        else ()
    )
    times = {}
    path = directory / "typical_minutes.csv"
    if path.is_file():
        for where, data in _rows(path, Typical):
            name = data["action_id"]
            minutes = data["typical_minutes"]
            if (
                name not in actions
                or name in times
                or not minutes.isdecimal()
                or int(minutes) < 1
            ):
                raise CatalogError(
                    f"{where} needs a unique action and positive whole minutes."
                )
            times[name] = int(minutes)
    return Catalog(actions, aliases, context_words, times)
