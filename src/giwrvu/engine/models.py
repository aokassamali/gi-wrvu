"""Source offsets are half-open character offsets in the original case text."""

from dataclasses import dataclass, field, replace
from decimal import Decimal
from typing import Literal

from giwrvu.engine.check import Line
from giwrvu.engine.value import CaseValue

type Span = tuple[int, int]
type Attributes = dict[str, str | int | bool]
type Level = Literal["needs", "check", "clear"]


@dataclass(frozen=True)
class SizeNote:
    text: str
    span: Span


@dataclass(frozen=True)
class ActionInstance:
    action_id: str
    attrs: Attributes = field(default_factory=dict)
    span: Span | None = None
    origin: Literal["rule", "model", "manual", "implied"] = "rule"
    alias_flag: str = ""
    fuzzy: bool = False
    context: str | None = None
    extra_flags: tuple[str, ...] = ()
    cleared_flags: tuple[str, ...] = ()
    markers: tuple["Unmapped", ...] = ()
    size_notes: list[SizeNote] = field(default_factory=list)
    review_id: str = ""
    alias_note: str = ""
    not_done: bool = False

    @property
    def reference(self) -> str:
        """Keep a choice attached to the original action across recalculations."""
        position = self.span[0] if self.span else "auto"
        return self.review_id or f"{self.action_id}@{position}"

    @property
    def flags(self) -> list[str]:
        return list(
            dict.fromkeys(
                key
                for key in (self.alias_flag, *self.extra_flags)
                if key and key not in self.cleared_flags
            )
        )


@dataclass(frozen=True)
class Unmapped:
    text: str
    span: Span


@dataclass(frozen=True)
class HistorySpan:
    text: str
    span: Span
    action_ids: list[str]


@dataclass(frozen=True)
class MatchResult:
    context: str | None
    actions: list[ActionInstance]
    unmapped: list[Unmapped]
    not_coded: list[Unmapped] = field(default_factory=list)
    reasons: list["Reason"] = field(default_factory=list)
    history: list[HistorySpan] = field(default_factory=list)
    extra: list[Unmapped] = field(default_factory=list)
    size_notes: list[SizeNote] = field(default_factory=list)
    context_site: str | None = None
    planned: list[HistorySpan] = field(default_factory=list)
    sp_done: list[HistorySpan] = field(default_factory=list)
    prior_ercp: bool = False
    has_sweep: bool = False
    interrupted: bool = False
    pancreatic_only: bool = False

    def infer_sites(self, catalog):
        """Use the same evidence for named actions and a later manual pick."""
        if not self.context_site:
            return
        for i, action in enumerate(self.actions):
            if (
                not action.not_done
                and not action.attrs.get("site")
                and any(
                    row.variant_attr == "site"
                    and row.variant_value == self.context_site
                    for row in catalog.actions.get(action.action_id, ())
                )
            ):
                self.actions[i] = replace(
                    action,
                    attrs={**action.attrs, "site": self.context_site},
                    extra_flags=(*action.extra_flags, "check:assumed_site"),
                )

    @property
    def flags(self) -> list[str]:
        keys = flag_keys(self.reasons)
        if self.unmapped:
            keys.append("needs:unmapped")
        return list(
            dict.fromkeys(
                keys + [key for action in self.actions for key in action.flags]
            )
        )


@dataclass(frozen=True)
class Reason:
    key: str
    message: str
    action_id: str = ""
    pair: tuple[str, str] | None = None


@dataclass(frozen=True)
class Absorbed:
    action_id: str
    span: Span | None
    by: str
    reason: Reason


def level(flags: list[str]) -> Level:
    if any(flag.startswith("needs:") for flag in flags):
        return "needs"
    return "check" if flags else "clear"


def flag_keys(reasons: list[Reason]) -> list[str]:
    return list(
        dict.fromkeys(r.key for r in reasons if r.key.startswith(("check:", "needs:")))
    )


@dataclass
class CodedLine:
    code: str
    modifiers: list[str] = field(default_factory=list)
    units: int = 1
    action_ids: list[str] = field(default_factory=list)
    spans: list[Span] = field(default_factory=list)
    comparator: str = ""
    reasons: list[Reason] = field(default_factory=list)
    label: str = ""
    review_key: str = ""
    origin: Literal["suggested", "edited"] = "suggested"
    agreed_wrvu: Decimal | None = None
    agreed_on: str | None = None

    @property
    def flags(self) -> list[str]:
        return flag_keys(self.reasons)

    @property
    def level(self) -> Level:
        return level(self.flags)

    def explain(self, key: str, message: str, *, other=None) -> None:
        pair = (self.review_key, other.review_key) if other else None
        reason = Reason(key, message, pair=pair)
        if reason not in self.reasons:
            self.reasons.append(reason)

    def as_line(self) -> Line:
        return Line(self.code, tuple(self.modifiers), self.units)


@dataclass(frozen=True)
class DroppedLine:
    line: CodedLine
    reason: Reason
    included_by: str | None = None


@dataclass
class CodedCase:
    actions: list[ActionInstance]
    unmapped: list[Unmapped] = field(default_factory=list)
    lines: list[CodedLine] = field(default_factory=list)
    absorbed: list[Absorbed] = field(default_factory=list)
    reasons: list[Reason] = field(default_factory=list)
    valuation: CaseValue | None = None
    dropped: list[DroppedLine] = field(default_factory=list)
    reading: dict[str, list[str]] = field(default_factory=dict)
    planned: list[HistorySpan] = field(default_factory=list)
    not_coded: list[Unmapped] = field(default_factory=list)
    history: list[HistorySpan] = field(default_factory=list)
    extra: list[Unmapped] = field(default_factory=list)
    size_notes: list[SizeNote] = field(default_factory=list)

    @property
    def flags(self) -> list[str]:
        return flag_keys(
            self.reasons + [r for line in self.lines for r in line.reasons]
        )

    @property
    def level(self) -> Level:
        return level(self.flags)
