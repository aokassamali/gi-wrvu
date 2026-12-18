"""Shared displayed-Done validation, including the isolated synthetic Pod run."""

from collections import Counter, defaultdict
from dataclasses import dataclass, field

from giwrvu.reports.benchmark import BASE


def eligible(row, given):
    return given or row["style"] not in {"bare", "exam_only_bare"}


def suppression(lists):
    allowed = {
        c: {v.partition(":")[0] for v in lists.get(c, "").splitlines()} for c in BASE
    }

    def normalize(ids, context):
        # A parse failure has no displayed set, even on an empty target.
        if ids is None:
            return None
        hidden = set()
        for name in ids - set(BASE.values()):
            contexts = [c for c in BASE if name in allowed[c]]
            if context in contexts:
                hidden.add(BASE[context])
            elif len(contexts) == 1:
                hidden.add(BASE[contexts[0]])
        return ids - hidden

    return normalize


def rate(a, b):
    return f"{a}/{b} ({a / b:.2%})" if b else "—"


@dataclass
class Counts:
    total: int = 0
    exact: int = 0
    coded: int = 0
    opportunities: Counter = field(default_factory=Counter)
    errors: Counter = field(default_factory=Counter)

    def add(self, row, done, coded):
        self.total += 1
        gold = set(row["gold_actions"])
        self.exact += done == gold
        self.coded += coded == gold
        if done is None:
            done = set()
        for key in ("history", "not_done", "planned"):
            targets = set(row[key + "_actions"])
            self.opportunities[key] += len(targets)
            self.errors[key] += len(targets & done)
        if row["style"].startswith("exam_only"):
            key = "diagnosis read as a procedure"
            self.opportunities[key] += 1
            self.errors[key] += bool(done - set(BASE.values()))
            if target := row.get("confusable_with"):
                specific = "named confusable procedure"
                self.opportunities[specific] += 1
                self.errors[specific] += target in done

    def row(self):
        return [rate(self.exact, self.total), rate(self.coded, self.total)]


def add_group(groups, row, done, coded=None):
    flags = [p["alias_overlap"] for p in row["phrases"] if p["role"] == "gold"]
    overlap = "none" if not any(flags) else "all" if all(flags) else "some"
    for key in ("Overall", row["style"], "alias_overlap " + overlap):
        groups[key].add(row, done, coded)


def summary(mode, rows, answers, prompts):
    from giwrvu.ml.language import parse_answer

    norm = suppression(prompts.lists)
    groups = defaultdict(Counts)
    invalid = unknown = 0
    for row in rows:
        answer, dropped = parse_answer(answers[row["id"]], prompts.ids)
        unknown += dropped
        invalid += answer.abstained
        done = (
            None
            if answer.abstained
            else answer.actions - answer.history - answer.not_done - answer.planned
        )
        context = row["context"] if mode == "with_type" else None
        add_group(groups, row, norm(done, context))
    return {
        "cases": len(rows),
        "exact": groups["Overall"].exact,
        "invalid": invalid,
        "unknown": unknown,
        "groups": {name: vars(group) for name, group in groups.items()},
    }
