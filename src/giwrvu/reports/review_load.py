"""Count proposed Review decisions without persisting notes or changing the app."""

import json
from collections import Counter
from dataclasses import dataclass, field

from giwrvu import labels
from giwrvu.engine.choices import required_inputs
from giwrvu.intake import _case_row, _line_rows
from giwrvu.reports.coverage import REFERENCE_FLAGS

QUESTIONS = {
    "check:assumed_same_duct",
    "check:assumed_same_site",
    "check:assumed_same_lesion",
    "check:diagnosis_only",
    "check:debris_found",
    "check:default_held",
    "check:attempted",
    "check:negated_or_attempted",
    "check:payer",
    "check:removal_plus_placement",
    "check:possible_exchange",
    labels.AUDIT,
}


@dataclass
class Distribution:
    groups: Counter = field(default_factory=Counter)
    flags: Counter = field(default_factory=Counter)
    reasons: Counter = field(default_factory=Counter)
    alone: Counter = field(default_factory=Counter)

    def add(self, flags, required=(), *, proposed=True):
        flags = set(flags) - REFERENCE_FLAGS
        self.flags.update(flags)
        reasons = {key for key in flags if key.startswith("needs:")}
        reasons.update(flags & (QUESTIONS if proposed else {labels.AUDIT}))
        if "screening" in required:
            reasons.add("screening")
        if set(required) - {"screening"}:
            reasons.add("check:count_and_duct")
        self.reasons.update(reasons)
        if len(reasons) == 1:
            self.alone.update(reasons)
        self.groups["Question" if reasons else "Take a look" if flags else "Ready"] += 1

    @property
    def passes(self):
        return self.groups["Question"] * 2 <= self.groups.total()


@dataclass
class ReviewLoad:
    """Use the M6c denominator. Show audit sampling separately for a fresh import."""

    before: Distribution = field(default_factory=Distribution)
    current: Distribution = field(default_factory=Distribution)
    matcher: Distribution = field(default_factory=Distribution)
    paired: Distribution = field(default_factory=Distribution)
    sampled: Distribution = field(default_factory=Distribution)

    def record(self, index, text, match, case, settings, disagreement):
        row = _case_row(text, 1, "", match, case, settings, None)
        lines = list(_line_rows(case, settings.fee_schedule_release))
        required = required_inputs(row, lines)
        flags = set(case.flags)
        for line in lines:
            flags.update(json.loads(line["reasons"]))
        for span in json.loads(row["spans"]):
            flags.update(span["reasons"])
        self.matcher.add(flags, required)
        if disagreement is None:
            return
        if disagreement:
            flags.add(labels.DISAGREE)
        self.before.add(flags, required, proposed=False)
        self.paired.add(flags, required)
        if not disagreement and labels.sample(index, "audit"):
            flags.add(labels.AUDIT)
        self.current.add(flags, required, proposed=False)
        self.sampled.add(flags, required)

    def summary(self):
        result = ["Cases by view | Ready | Take a look | Question | without a question"]
        for name, view in (
            ("M11c with AI before audits", self.before),
            ("M11c with AI and simulated audits", self.current),
            ("Proposed, matcher alone", self.matcher),
            ("Proposed, with AI before audits", self.paired),
            ("Proposed, with AI and simulated audits", self.sampled),
        ):
            groups = view.groups
            if groups.total():
                free = groups.total() - groups["Question"]
                result.append(
                    f"{name} | {groups['Ready']} | {groups['Take a look']} | "
                    f"{groups['Question']} | {free}/{groups.total()} ({free / groups.total():.2%})"
                )
        result.append(
            "Reason | matcher | with AI | with AI and audits | sole reason in last view"
        )
        for key, count in self.sampled.reasons.most_common():
            result.append(
                f"{key} | {self.matcher.reasons[key]} | {self.paired.reasons[key]} | "
                f"{count} | {self.sampled.alone[key]}"
            )
        if self.sampled.groups:
            result.append(
                "PASS"
                if self.sampled.passes
                else "STOP — fewer than half without questions"
            )
        return "\n".join(result)
