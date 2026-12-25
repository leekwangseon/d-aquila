"""Which D-aquila this is: the day and the short number of its commit, for example to read it out on the telephone.

It stands in the file VERSION. The installer writes it there, and so does GitHub into an archive. Where nobody did,
nobody knows it. Then the screens say so: a guess would be worse.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path


# Day, number, when exactly (in seconds), and a word when somebody changed files after fetching them.
LINE = re.compile(r"(\d{4}-\d\d-\d\d) ([0-9a-f]{7,40})(?: (\d{9,11}))?( changed)?")


@dataclass(frozen=True)
class Version:
    day: str
    number: str
    time: int = 0
    changed: bool = False

    @property
    def line(self) -> str:
        """As it stands in the file, and as one D-aquila tells it to another."""
        return f"{self.day} {self.number}{f' {self.time}' if self.time else ''}{' changed' if self.changed else ''}"

    @property
    def shown(self) -> str:
        return f"{self.day} · {self.number}{'+' if self.changed else ''}"


def read(text: object) -> Version | None:
    found = LINE.fullmatch(text.strip()) if isinstance(text, str) else None
    return Version(found[1], found[2], int(found[3] or 0), bool(found[4])) if found else None


def of_folder(folder: Path) -> Version | None:
    try:
        return read((folder / "VERSION").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def shown(one: Version | None) -> str:
    return one.shown if one else ""


def compare(theirs: Version | None, ours: Version | None) -> str:
    """"same", "older" (theirs is), "newer", "other" when nobody can say which one is older, "" when one of them is not known."""
    if not theirs or not ours:
        return ""
    if theirs.number.startswith(ours.number) or ours.number.startswith(theirs.number):
        return "same" if theirs.changed == ours.changed else "other"
    one, other = (theirs.time, ours.time) if theirs.time and ours.time else (theirs.day, ours.day)
    return "other" if one == other else "older" if one < other else "newer"
