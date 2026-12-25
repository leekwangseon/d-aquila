"""Which storage many servers share, and in how many days it is full when it goes on filling as it did.

How fast it fills comes from report.py, so that the screens and the report never tell two different days.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import date
from typing import Any

from backend import spaces


# Whatever fills in half a year or later is no reason to act now, and nobody can see that far.
MOST_DAYS = 180
# A last value that is older says nothing about today.
OLD_AFTER = 2
SHARED = {*spaces.SHARED, "lustre"}


def kinds_of_mounts(mounts: str) -> dict[str, str]:
    """What is mounted at every place, out of /proc/mounts. The last line of a place is the one that people see: autofs stands before what it connects."""
    found = {}
    for line in mounts.splitlines():
        words = line.split(" ")
        if len(words) > 2:
            found[spaces.plain(words[1])] = words[2]
    return found


def kind_of(disk: dict[str, Any], kinds: dict[str, str]) -> str:
    return disk.get("fstype") or kinds.get(disk["mountpoint"], "")


def days_left(rows: Iterable[dict[str, Any]], today: date) -> dict[str, int]:
    """In how many days each place is full. `rows` are those of report.storage. A place that does not fill, or not soon, is left out."""
    found = {}
    for row in rows:
        passed = (today - date.fromisoformat(row["last_day"])).days
        if row["full_in"] is None or passed > OLD_AFTER:
            continue
        left = max(row["full_in"] - max(passed, 0), 0)
        if left <= MOST_DAYS:
            found[row["place"]] = left
    return found
