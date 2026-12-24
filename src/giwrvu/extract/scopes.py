"""Segment boundaries and the physician's timing conventions, before coding."""

import re
from dataclasses import replace

from giwrvu.catalog import SPECIAL
from giwrvu.engine.models import Reason, Unmapped
from giwrvu.extract.clinical_phrases import contextual_hits, diagnosis_hits
from giwrvu.extract.phrases import BASE, SEGMENT_END, STOP, TODAY, split_phrases

SP = re.compile(r"\b(?:s/p|sp|status[ \t]+post)\b", re.IGNORECASE)
PAST = re.compile(
    r"\b(?:previously|in the past|last year|years ago|before)\b", re.IGNORECASE
)
SURVEILLANCE = re.compile(
    r"\b(?:surveillance|follow[- ]up|f/u|recheck)\b", re.IGNORECASE
)
PLAN = re.compile(
    r"\b(?:plan for|will need|consider|referred for|planned|can discuss|repeat(?=[^.;|\n]*?\bin \d+ (?:weeks?|months?)\b))\b|->",
    re.IGNORECASE,
)
WHOLE = re.compile(
    r"\b(?:aborted|failed cannulation|cancelled)\b",
    re.IGNORECASE,
)
ACCESS_FAILURE = re.compile(
    r"\b(?:unable to (?:go past|reach|pass|advance)|could not reach)\b", re.IGNORECASE
)
REMOVAL_TOOL = re.compile(
    r"\b(?:removal|removed|pulled)(?:[ \t]+of[ \t]+(?:the[ \t]+)?stent)?"
    r"[ \t]+(?:with\b|w/)[ \t]*(?P<tool>(?:bx|biopsy)[ \t]+forceps?|snare|rat[ -]tooth(?:[ \t]+forceps?)?)\b",
    re.IGNORECASE,
)
QUOTED = re.compile(r"""["“][^"”\n]*["”]|(?<!\w)['‘][^'’\n]*['’](?!\w)""")
PREFIX = re.compile(
    r"\b(?:no|neg|negative|not|without|could not complete|unsuccessful|aborted|deferred|unable(?: to(?: complete)?)?|failed(?: to)?|attempt(?:ed)?(?: to)?|not (?:a )?(?:suitable|good window) for|not(?:\s+\w+){0,4}?\s+to)\s*$",
    re.IGNORECASE,
)
SUFFIX = re.compile(
    r"\s+(?:not (?:attempted|performed|done)|deferred|unsuccessful|failed|attempted|aborted)\b",
    re.IGNORECASE,
)
WIRE_UNUSED = re.compile(
    r"\s+(?:(?:was|were)\s+)?not\s+(?:used|done|performed)\b", re.IGNORECASE
)
COLUMN = re.compile(
    r"(?<![^|\n\r])[ \t]*(?:no|yes|n|y)[ \t]*(?=[|\r\n]|$)", re.IGNORECASE
)
NORMAL = re.compile(r"\b(?:normal|unremarkable|no abnormality)\b", re.IGNORECASE)


def mask(text, spans):
    chars = list(text)
    for start, end in spans:
        if end > start:
            chars[start:end] = "|" + " " * (end - start - 1)
    return "".join(chars)


def plan_spans(text):
    spans = []
    start = 0
    for stop in (*SEGMENT_END.finditer(text), None):
        end = stop.start() if stop else len(text)
        hit = PLAN.search(text, start, end)
        if hit:
            left = hit.start()
            if hit[0].lower() == "planned":
                # Postpositive "X planned" includes X, but not an earlier clause.
                before = text[start:left]
                cut = list(re.finditer(r",|\+|\band\b|\bwith\b", before, re.IGNORECASE))
                left = start + (cut[-1].end() if cut else 0)
                left += len(text[left:end]) - len(text[left:end].lstrip())
            right = end
            # A postpositive plan belongs to its technique. A preceding
            # plan marker needs explicit evidence that work resumed today.
            following = re.search(
                r"(?:,|\band\b)\s*(?:esophageal\s+)?dilation\b(\s+(?:done|performed)\b)?",
                text[hit.end() : end],
                re.IGNORECASE,
            )
            if following:
                boundary = hit.end() + following.start()
                prefix = text[left : boundary if following[1] else hit.start()]
                if re.search(r"\b(?:savary|bougie)\b", prefix, re.IGNORECASE):
                    right = boundary
            spans.append((left, left + len(text[left:right].rstrip())))
        start = end + 1
    return spans


def year(value):
    """Use a recorded four-digit year only. Never default to today's year."""
    token = str(value).strip()
    return int(token) if re.fullmatch(r"[0-9]{4}", token) else None


def timing(reader, original, text, context, case_year=None):
    # First read outside all tentative spans so an earlier word cannot switch
    # procedure type for the rest of the case.
    text = COLUMN.sub(lambda m: " " * len(m[0]), text)
    # Exclude a named tool before either the tentative history pass or today's
    # pass can mistake it for a procedure. Preserve all original offsets.
    text = REMOVAL_TOOL.sub(
        lambda m: m[0][: -len(m["tool"])] + " " * len(m["tool"]), text
    )
    plans = plan_spans(text)
    active = mask(text, plans)
    outside, spans = reader.index.separate_history(active)
    phrases = split_phrases(outside, context, reader.index.vocabulary)
    start = context or next((p.context for p in phrases if p.context), None)
    if not start and phrases:
        start = reader._infer(phrases)
    planned = list(reader._history(original, text, plans, phrases, start))
    if not spans:
        return active, [], planned, []
    earlier = list(reader._history(original, active, spans, phrases, start))
    # A diagnosis cannot be evidence of a separate procedure done today.
    outside_ids = set()
    for phrase in phrases:
        if not phrase.context:
            phrase.context = start
        hits = contextual_hits(
            outside, phrase, reader.index.hits(phrase, phrase.context), reader.catalog
        )
        if phrase.context:
            hits = diagnosis_hits(outside, phrase, hits, reader.index, [])
        outside_ids.update(
            h.alias.action_id
            for h in hits
            if h.alias.action_id not in SPECIAL
            and h.alias.action_id not in BASE.values()
        )
    history = []
    today = []
    for past in earlier:
        if (
            not SP.match(past.text)
            or PAST.search(past.text)
            or (
                case_year is not None
                and any(
                    int(y) < case_year for y in re.findall(r"\b[0-9]{4}\b", past.text)
                )
            )
            or SURVEILLANCE.search(text)
        ):
            history.append(past)
        elif not past.action_ids:
            # Surgery and anatomy are indications. Retain the span for review.
            history.append(past)
        elif not outside_ids or outside_ids.intersection(past.action_ids):
            today.append(past)
        else:
            history.append(past)
    current = mask(active, [h.span for h in history])
    return TODAY.sub(lambda m: " " * len(m[0]), current), history, planned, today


def qualify_time(result):
    # A longer catalog phrase can start before the marker. Keep its final
    # action ID when the full phrase wins over the shorter suffix alias.
    result.sp_done[:] = [
        replace(
            h,
            action_ids=list(
                dict.fromkeys(
                    a.action_id
                    for a in result.actions
                    if a.span
                    and a.span[1] > h.span[0]
                    and a.span[0] < h.span[1]
                    and not a.not_done
                    and a.action_id not in SPECIAL
                )
            ),
        )
        for h in result.sp_done
    ]
    present = {a.action_id for a in result.actions if not a.not_done}
    result.history[:] = [
        replace(h, action_ids=[k for k in h.action_ids if k not in present])
        for h in result.history
    ]
    if any(h.action_ids for h in result.history):
        result.reasons.append(
            Reason("check:history_mention", "Was this done today instead?")
        )
    result.planned[:] = [
        replace(
            h,
            action_ids=[
                k
                for k in h.action_ids
                if k not in BASE.values() or k not in present or len(h.action_ids) == 1
            ],
        )
        for h in result.planned
    ]
    if any(h.action_ids for h in result.planned):
        result.reasons.append(
            Reason("check:planned_mention", "Review the planned step.")
        )
    keep = []
    seen = set()
    targets = {k for h in result.sp_done for k in h.action_ids}
    # Keep a single occurrence when repeated on both sides of an sp marker.
    for a in result.actions:
        if not a.not_done and a.action_id in targets and a.action_id in present:
            if a.action_id in seen:
                continue
            seen.add(a.action_id)
            a = replace(a, extra_flags=(*a.extra_flags, "check:sp_read_as_done"))
        keep.append(a)
    result.actions[:] = keep
    result.sp_done[:] = [
        replace(h, action_ids=[k for k in h.action_ids if k in seen])
        for h in result.sp_done
        if seen.intersection(h.action_ids)
    ]


def unquoted(text):
    return QUOTED.sub(lambda m: " " * len(m[0]), text)


def negate(text, phrase):
    """The marker must touch its target within the same phrase."""
    real = [a for a in phrase.actions if a.action_id not in SPECIAL and a.span]
    for i, a in enumerate(phrase.actions):
        if a not in real or a.action_id in BASE.values():
            continue
        left, right = a.span
        start = max(
            (
                b.span[1]
                for b in real
                if b.span[1] <= left and b.action_id not in BASE.values()
            ),
            default=phrase.start,
        )
        prefix = PREFIX.search(text, start, left)
        suffix = SUFFIX.match(text, right, phrase.end)
        if a.action_id == "upper_dilation_wire" and not suffix:
            suffix = WIRE_UNUSED.match(text, right, phrase.end)
        marker = prefix or suffix
        if not marker:
            continue
        span = (
            marker.start() + len(marker[0]) - len(marker[0].lstrip()),
            marker.start() + len(marker[0].rstrip()),
        )
        phrase.covered.append(span)
        attempt = (
            marker[0]
            .strip()
            .lower()
            .startswith(
                ("attempt", "failed", "unsuccessful", "aborted", "could not complete")
            )
        )
        phrase.actions[i] = replace(
            a,
            not_done=True,
            alias_flag="",
            extra_flags=("check:attempted",) if attempt else (),
            markers=(Unmapped(marker[0].strip(), span),),
        )


def whole_exam(text, phrases):
    scoped = {
        m.span[0] for p in phrases for a in p.actions if a.not_done for m in a.markers
    }
    hits = {m.span() for m in WHOLE.finditer(text) if m.start() not in scoped}
    # The catalog recognizes several equivalent failed-cannulation phrases.
    hits.update(p.failed_exam for p in phrases if p.failed_exam)
    attempts = {p.context: p.access_failure for p in phrases if p.access_failure}
    if ercp := attempts.pop("ercp", None):
        hits.add(ercp)
    for part in phrases:
        if marker := attempts.get(part.context):
            # Other exams remain performed. Give the attempt control a
            # subject even when the exam itself came from the sheet.
            for i, a in enumerate(part.actions):
                if a.action_id == BASE.get(part.context):
                    part.actions[i] = replace(
                        a,
                        span=a.span or marker,
                        extra_flags=(*a.extra_flags, "check:attempted"),
                    )
    for span in sorted(hits):
        p = next((p for p in phrases if p.start <= span[0] < p.end), None)
        if not p:
            continue
        p.covered.append(span)
        for part in phrases:
            if part.context != p.context:
                continue
            for i, a in enumerate(part.actions):
                if a.action_id == BASE.get(part.context):
                    part.actions[i] = replace(
                        a,
                        not_done=True,
                        extra_flags=(*a.extra_flags, "check:negated_or_attempted"),
                        markers=(Unmapped(text[slice(*span)], span),),
                    )
    return bool(hits)


def diagnosis_only(result, text):
    if (
        not result.context
        or result.interrupted
        or "check:attempted" in result.flags
        or NORMAL.search(text)
        or "needs:incomplete_exam" in result.flags
        or any(
            a.action_id not in SPECIAL and a.action_id not in BASE.values()
            for a in result.actions
        )
        or any(a.not_done for a in result.actions)
    ):
        return False
    remaining = mask(
        text,
        [a.span for a in result.actions if a.span and a.action_id in BASE.values()],
    )
    remaining = re.sub(
        r"\b(?:egd|eus|ercp|colonoscopy|sigmoidoscopy|flex sig)\b",
        " ",
        remaining,
        flags=re.IGNORECASE,
    )
    return bool(re.search(r"\w", STOP.sub(" ", remaining)))
