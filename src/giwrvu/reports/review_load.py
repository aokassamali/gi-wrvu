"""Count Review decisions without persisting notes or changing saved choices."""

from collections import Counter
from dataclasses import dataclass, field

from giwrvu import labels
from giwrvu.engine.review_policy import HEADERS, assess, blockers
from giwrvu.intake import _case_row, _line_rows


@dataclass
class Distribution:
    groups: Counter = field(default_factory=Counter)
    flags: Counter = field(default_factory=Counter)
    reasons: Counter = field(default_factory=Counter)
    alone: Counter = field(default_factory=Counter)

    def add(self, flags, questions=None):
        flags = set(flags) - HEADERS
        self.flags.update(flags)
        reasons = blockers(flags) if questions is None else questions
        self.reasons.update(reasons)
        if len(reasons) == 1:
            self.alone.update(reasons)
        self.groups["Question" if reasons else "Take a look" if flags else "Ready"] += 1

    @property
    def passes(self):
        n = self.groups.total()
        return n > 0 and self.groups["Question"] * 5 <= n * 2


@dataclass
class ReviewLoad:
    """Same cached comparisons and ID simulation for both count preferences."""

    matcher: Distribution = field(default_factory=Distribution)
    paired: Distribution = field(default_factory=Distribution)
    sampled: Distribution = field(default_factory=Distribution)
    matcher_saved: Distribution = field(default_factory=Distribution)
    paired_saved: Distribution = field(default_factory=Distribution)
    sampled_saved: Distribution = field(default_factory=Distribution)
    alternatives: Counter = field(default_factory=Counter)

    def record(
        self, index, text, match, case, settings, disagreement, catalog, database
    ):
        row = _case_row(text, 1, "", match, case, settings, None)
        lines = list(_line_rows(case, settings.fee_schedule_release))
        result = assess(row, lines, catalog, database)
        for name in ("screening", "payer", "removal"):
            if outcome := getattr(result, name):
                self.alternatives[name, outcome] += 1

        def count(off, on, extra):
            flags = result.flags | extra
            questions = result.questions | extra
            off.add(flags, questions)
            on.add(flags, questions - {"check:count_and_duct"})

        count(self.matcher, self.matcher_saved, set())
        if disagreement is None:
            return
        extra = {labels.DISAGREE} if disagreement else set()
        count(self.paired, self.paired_saved, extra)
        if not disagreement and labels.sample(index, "audit"):
            extra.add(labels.AUDIT)
        count(self.sampled, self.sampled_saved, extra)

    def summary(self):
        result = ["Cases by view | Ready | Take a look | Question | without a question"]
        for name, view in (
            ("Matcher, ask", self.matcher),
            ("Matcher, assume one", self.matcher_saved),
            ("AI before audits, ask", self.paired),
            ("AI before audits, assume one", self.paired_saved),
            ("AI and simulated audits, ask", self.sampled),
            ("AI and simulated audits, assume one", self.sampled_saved),
        ):
            groups = view.groups
            if groups.total():
                free = groups.total() - groups["Question"]
                result.append(
                    f"{name} | {groups['Ready']} | {groups['Take a look']} | "
                    f"{groups['Question']} | {free}/{groups.total()} ({free / groups.total():.2%})"
                )
        for (name, comparison), count in sorted(self.alternatives.items()):
            result.append(f"{name} | {comparison} | {count}")
        result.append("Reason | ask | assume one | sole reason with assumed count")
        for key, count in self.sampled.reasons.most_common():
            result.append(
                f"{key} | {count} | {self.sampled_saved.reasons[key]} | "
                f"{self.sampled_saved.alone[key]}"
            )
        if self.sampled.groups:
            result.append(
                "PASS"
                if self.sampled_saved.passes
                else "STOP — fewer than 60% without questions"
            )
        return "\n".join(result)
