"""Display questions and help with the same vocabulary as the review cards."""

import csv
from collections import defaultdict
from dataclasses import dataclass
from difflib import SequenceMatcher

from giwrvu.engine.choices import catalog_options
from giwrvu.engine.resolve import FLAG_MESSAGES, flag_message

# Short choices for the modifiers explained in the Guide.
MODIFIER_NAMES = {
    "59": "same code repeated",
    "XS": "different code, separate lesion",
    "52": "reduced",
    "53": "stopped",
    "22": "unusually complex",
}


@dataclass(frozen=True)
class Question:
    question: str
    options: dict[str, str]
    why: str
    document: str = ""

    def about(self, subjects):
        first, *others = subjects
        values = {"phrase": first.phrase}
        if others:
            values["other_phrase"] = others[0].phrase
        return self.question.format_map(values)


class Prompts:
    def __init__(self, path):
        self.rows = defaultdict(dict)
        self.documents = defaultdict(dict)
        if path.is_file():
            with path.open(encoding="utf-8-sig", newline="") as source:
                for row in csv.DictReader(source):
                    row["document"] = (row.get("document") or "").strip()
                    self.rows[row["attr"], row["value"]][row["group"]] = row
                    self.documents[row["attr"]][row["value"]] = row["document"]

    def checklist(self, keys):
        sentences = {}
        for attr, value in keys:
            choices = self.documents.get(attr, {})
            # Option rows share their group's sentence. An attribute such as
            # scope can have several groups, identified by the offered value.
            if value:
                sentence = choices.get(value) or choices.get("")
            else:
                sentence = next(iter(choices.values()), "")
            if sentence:
                sentences[sentence] = None
        return list(sentences)

    def __call__(self, attr, choices, group=""):
        """Only use a group to disambiguate complete matches for the offered values."""
        matches = [self.rows.get((attr, value), {}) for value in choices]
        groups = set.intersection(*(set(m) for m in matches)) if matches else set()
        if len(groups) == 1:
            group = next(iter(groups))
        if group not in groups:
            # A question without catalog values labels a typed answer or
            # options generated from the current case, such as exam lines.
            generic = self.rows.get((attr, ""), {})
            row = generic.get(group) or generic.get("any")
            if not row and len(generic) == 1:
                row = next(iter(generic.values()))
            if row:
                return Question(row["question"], choices, row["why"], row["document"])
            return Question("Which one applies?", choices, "")
        rows = [m[group] for m in matches]
        return Question(
            rows[0]["question"],
            {r["value"]: r["option_label"] or choices[r["value"]] for r in rows},
            rows[0]["why"],
            rows[0]["document"],
        )


class Picker:
    def __init__(self, catalog):
        self.groups = defaultdict(list)
        self.phrases = defaultdict(list)
        for option in catalog_options(catalog):
            self.groups[catalog.actions[option["id"]][0].family].append(option)
        for alias in catalog.aliases:
            if alias.action_id in catalog.actions:
                self.phrases[alias.action_id].append(
                    (alias.context, alias.pattern.casefold())
                )

    def matches(self, query, context):
        """Use the same labels, aliases and local-first order as the live picker."""
        return sorted(
            (
                entry
                for entries in self.groups.values()
                for entry in entries
                if query
                and query.casefold()
                in (entry["label"] + " " + entry["phrases"]).casefold()
            ),
            key=lambda entry: not ({context, "any"} & set(entry["contexts"].split())),
        )

    def suggestions(self, text, context):
        target = " ".join(text.casefold().split())
        scores = {}
        for name, phrases in self.phrases.items():
            for family, phrase in phrases:
                if context and family not in {context, "any"}:
                    continue
                score = SequenceMatcher(None, target, phrase).ratio()
                if score > scores.get(name, 0):
                    scores[name] = score
        return sorted(scores, key=lambda name: -scores[name])[:5]


# Instructions describe review controls. Medical explanations come from the CSV.
ACTIONS = {
    "needs:unmapped": "Pick a procedure or mark the words as Not a procedure.",
    "needs:procedure_type": "Choose the procedure type and check the new suggestions.",
    "needs:unlisted": "Save a comparison code or choose Leave without a value.",
    "needs:nothing_removed": "Answer whether the sweep brought anything out.",
    "needs:incomplete_exam": "Choose an option, enter how far the exam got and save.",
    "needs:variant": "Choose one of the options on the card.",
    "needs:choice": "Answer the question or use Looks right if no options are shown.",
    "needs:dilation_technique": "Choose the technique for the highlighted dilation.",
    "needs:count": "Enter the count and save.",
    "needs:screening_risk": "Answer the risk question on the card.",
    "needs:sedation_confirmation": "Choose who gave it and enter minutes if asked.",
    "needs:partial_interval": "Check units in Edit codes and use Looks right.",
    "needs:manual_value": "Check the code and modifiers. Use the comparison choice if offered, or review later.",
    "needs:no_code": "Choose Omit this action and add the correct entry if appropriate, or review later.",
    "needs:no_lines": "Answer the questions or add a code under Edit codes.",
    "needs:never_together": "Check the pair and correct or remove a line.",
    "needs:primary": "Check for a missing action or remove the line.",
    "needs:unit_limit_exceeded": "Check the units across all lines and correct them in Edit codes.",
    "check:attempted": "Leave No selected unless you choose to count it.",
    "check:default_held": "Choose Yes or No for this case.",
    "check:sp_read_as_done": "Use Looks right or Right every time.",
    "check:planned_mention": "Review the step under Planned.",
    "check:diagnosis_only": "Check the exam or use Edit codes.",
    "check:history_mention": "Add it if it was done today. Otherwise leave it in history.",
    "check:extra_words": "Pick a procedure, mark Not a procedure or confirm after checking the words.",
    "check:assumed_site": "Check the organ and choose another option if needed.",
    "check:not_coded": "Confirm if these words can stay as context.",
    "check:count_and_duct": "Answer each question shown under the code.",
    "check:debris_found": "Answer whether the sweep brought anything out.",
    "check:unreviewed": "Use Looks right this time or Right every time to remember the entry in Settings.",
    "check:edited": "Compare the change with your words and correct it if needed.",
    "check:fees_unavailable": "Check that the release is loaded or review later.",
    "check:ncci_unavailable": "Check the date and local reference files or review later.",
}
for key in ("assumed_same_duct", "assumed_same_site", "assumed_same_lesion"):
    ACTIONS["check:" + key] = (
        "Choose whether the two procedures were at the same place."
    )
for key in (
    "screening_modifier",
    "incomplete_modifier",
    "modifier_51",
    "separate_service",
    "allowed_with_modifier",
):
    ACTIONS["check:" + key] = "Check the modifiers. Use Edit codes to change them."
for key in ("assumed_default", "variant", "payer"):
    ACTIONS["check:" + key] = "Choose the applicable option or use Looks right."


@dataclass(frozen=True)
class Guidance:
    sentence: str
    action: str


DEFAULT_ACTION = "Compare the line with your words. Use Edit codes or Looks right."
UNKNOWN = Guidance(
    "Review this item.",
    "Check the case and use the available controls or review later.",
)
FLAGS = {
    key: Guidance(flag_message(key), ACTIONS.get(key, DEFAULT_ACTION))
    for key in FLAG_MESSAGES
    if key.startswith(("needs:", "check:"))
}
FLAGS["needs:unmapped"] = Guidance(
    '"{phrase}" did not match a procedure.', ACTIONS["needs:unmapped"]
)
