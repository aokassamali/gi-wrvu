"""Reader outputs before any coding rules, defaults or pricing."""

from dataclasses import dataclass, replace
from typing import Protocol

from giwrvu.catalog import SPECIAL, Catalog
from giwrvu.extract.matcher import Matcher
from giwrvu.extract.phrases import BASE


@dataclass(frozen=True)
class Reading:
    actions: frozenset[str]
    history: frozenset[str] = frozenset()
    not_done: frozenset[str] = frozenset()
    planned: frozenset[str] = frozenset()
    abstained: bool = False
    flagged: frozenset[str] = frozenset()
    repeated_unflagged: frozenset[str] = frozenset()
    leftovers: bool = False
    any_flags: bool = False

    @property
    def needs_fallback(self):
        return self.abstained or self.leftovers

    def flag_aware(self):
        """Move flagged occurrences, preserving any other occurrence of the same id."""
        return replace(
            self,
            actions=(self.actions - self.flagged) | self.repeated_unflagged,
            not_done=self.not_done | self.flagged,
        )


class Reader(Protocol):
    def read(self, text: str, context: str | None = None) -> Reading: ...


class MatcherReader:
    def __init__(self, catalog: Catalog):
        self.matcher = Matcher(catalog)

    def read(self, text: str, context: str | None = None) -> Reading:
        result = self.matcher.match(text, context)
        done, flagged = set(), set()
        for action in result.actions:
            if action.action_id in SPECIAL:
                continue
            if action.not_done or "check:negated_or_attempted" in action.flags:
                flagged.add(action.action_id)
            else:
                done.add(action.action_id)
        flags = set(result.flags)
        return Reading(
            actions=frozenset(done | (flagged & set(BASE.values()))),
            not_done=frozenset(flagged - set(BASE.values())),
            history=frozenset(a for span in result.history for a in span.action_ids),
            planned=frozenset(a for span in result.planned for a in span.action_ids),
            abstained=bool(flags & {"needs:unmapped", "needs:procedure_type"}),
            flagged=frozenset(flagged),
            any_flags=bool(flags),
            repeated_unflagged=frozenset(done & flagged),
            leftovers=bool(flags & {"check:extra_words", "check:not_coded"}),
        )


@dataclass
class MatcherThen:
    matcher: Reader
    fallback: Reader

    def read(self, text: str, context: str | None = None) -> Reading:
        first = self.matcher.read(text, context)
        if first.needs_fallback:
            return self.fallback.read(text, context)
        return first


@dataclass
class MatcherPlus:
    matcher: Reader
    fallback: Reader

    def read(self, text: str, context: str | None = None) -> Reading:
        first = self.matcher.read(text, context)
        if not first.needs_fallback:
            return first
        other = self.fallback.read(text, context)
        return replace(
            first,
            actions=first.actions | other.actions,
            abstained=first.abstained and other.abstained,
        )
