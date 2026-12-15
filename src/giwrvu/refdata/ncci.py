"""Quarterly Medicare practitioner pair edits and unit limits."""

import re
from pathlib import Path


def quarter_for_release(release: str) -> str:
    match = re.fullmatch(r"RVU([0-9]{2})([A-D])", release.upper())
    if not match:
        raise ValueError("Choose a quarterly fee schedule release such as RVU27A.")
    year, letter = match.groups()
    return f"20{year}Q{'ABCD'.index(letter) + 1}"


def ncci_archives(directory: Path, quarter: str) -> tuple[list[Path], Path]:
    """Accept CMS download names or the short names in the manual instructions."""
    folder = directory / "ncci" / quarter
    pairs = [folder / f"ptp-{n}.zip" for n in range(1, 5)]
    limits = folder / "mue.zip"
    prefix = f"medicare-ncci-q{quarter[-1]}-{quarter[:4]}-practitioner-"
    for path in directory.glob("*"):
        name = path.name.lower()
        if not name.startswith(prefix) or not path.is_file():
            continue
        if match := re.fullmatch(
            r"ptp-edits-ccipra-v\d+r\d+-f([1-4])\.zip", name[len(prefix) :]
        ):
            pairs[int(match[1]) - 1] = path
        elif name == prefix + "services-mue-table.zip":
            limits = path
    return pairs, limits
