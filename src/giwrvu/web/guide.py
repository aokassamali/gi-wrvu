"""Index the maintainer's guide in file order. Only link to entries that exist."""

import csv
import re
from dataclasses import dataclass

MODIFIERS = re.compile(r"\b(?:59|XS|51|52|53|22|26|PT|33|B1|B2)\b")
PLAIN = "The plain exam is included"
EXTENSIVE = "The most extensive service wins on one lesion"
FAMILY = "Why two codes do not add up to their sum"


@dataclass(frozen=True)
class Entry:
    anchor: str
    title: str
    body: str
    example: str


class Guide:
    def __init__(self, path):
        self.sections: dict[str, list[Entry]] = {}
        self.modifiers: dict[str, str] = {}
        self.titles: dict[str, str] = {}
        if not path.is_file():
            return
        with path.open(encoding="utf-8-sig", newline="") as source:
            for row in csv.DictReader(source, strict=True):
                title = row["title"].strip()
                anchor = "entry-" + re.sub("[^a-z0-9]+", "-", title.casefold()).strip(
                    "-"
                )
                if anchor in self.titles.values():
                    anchor += f"-{len(self.titles) + 1}"
                entry = Entry(
                    anchor, title, row["body"].strip(), row["example"].strip()
                )
                self.sections.setdefault(row["section"].strip(), []).append(entry)
                self.titles[title] = anchor
                prefix = title.partition(":")[0]
                if MODIFIERS.match(prefix):
                    for modifier in MODIFIERS.findall(prefix):
                        self.modifiers[modifier] = anchor

    @property
    def visit_levels(self):
        return self.titles.get("Visit level by time or by complexity")

    @property
    def consults(self):
        return self.titles.get("Consults and hospital visits")

    def inclusion(self, reason):
        if reason in {"family_base", "always"}:
            return self.titles.get(PLAIN)
        if reason == "same_duct":
            return self.titles.get("ERCP")
        if reason in {"same_lesion", "same_site"}:
            return self.titles.get(EXTENSIVE)
        return None

    @property
    def family(self):
        return self.titles.get(FAMILY)
