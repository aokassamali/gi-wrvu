"""Scan a whole submission before any case in it can be stored."""

import hashlib
import re
from dataclasses import dataclass

MONTH = (
    r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|"
    r"jul(?:y)?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\.?"
)
DAY = r"(?:0?[1-9]|[12]\d|3[01])"
NUM_MONTH = r"(?:0?[1-9]|1[0-2])"
YEAR = r"(?:\d{4}|'?\d{2})"
SEP = r"(?:[ \t]*[-./,][ \t]*|[ \t]+)"
NAMED_DAY = rf"{DAY}(?:st|nd|rd|th)?"
TWO_DIGIT_DAY = r"(?:0[1-9]|[12]\d|3[01])"
TWO_DIGIT_MONTH = r"(?:0[1-9]|1[0-2])"
# Do not join numbers across case boundaries. Accept either day/month order.
PATTERN = re.compile(
    rf"(?P<record>\b(?i:mrn|(?:medical\s+)?record|account|patient\s+id)\b[ \t]*(?i:number|no\.?)?[ \t]*[:#-]?[ \t]*(?:[A-Za-z]+-?)?\d[\w-]*)|"
    rf"(?P<digits>\d{{7,}})|(?<!\d)(?:"
    rf"\d{{4}}{SEP}(?:{NUM_MONTH}|{MONTH}){SEP}{DAY}|"
    rf"{DAY}{MONTH}{YEAR}|{MONTH}{DAY}{YEAR}|"
    rf"(?:{TWO_DIGIT_MONTH}{TWO_DIGIT_DAY}|{TWO_DIGIT_DAY}{TWO_DIGIT_MONTH})\d{{2}}|"
    rf"{DAY}{SEP}{NUM_MONTH}{SEP}{YEAR}|{NUM_MONTH}{SEP}{DAY}{SEP}{YEAR}|"
    rf"{MONTH}{SEP}{NAMED_DAY}{SEP}{YEAR}|{NAMED_DAY}{SEP}{MONTH}{SEP}{YEAR}"
    rf")(?!\d)|(?P<person>\b(?-i:[A-Z][a-z]{{1,}}(?:['-][A-Z]?[a-z]+)?(?:,?[ \t]+(?:[A-Z]\. ?)?[A-Z][a-z]{{1,}}(?:['-][A-Z]?[a-z]+)?)+)\b"
    rf"|\b(?:name|patient|pt)\s*[:=][ \t]*[a-z][a-z' -]*)",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class Finding:
    kind: str
    start: int
    end: int
    token: str


def identifiers(text: str) -> list[Finding]:
    """An acknowledgement applies to one occurrence in this exact submission."""
    version = hashlib.sha256(text.encode()).hexdigest()
    return [
        Finding(
            "Possible name"
            if match["person"]
            else "Record number"
            if match["record"]
            else "Long number"
            if match["digits"]
            else "Full date",
            match.start(),
            match.end(),
            f"{version}-{match.start()}-{match.end()}",
        )
        for match in PATTERN.finditer(text)
    ]
