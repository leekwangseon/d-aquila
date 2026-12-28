"""Televisions on the wall. They stay signed in, because nobody stands there who could type a password every eight hours.

The television shows a number, and an administrator types that number into the settings. From then on its browser may read what the wall shows, and nothing
else, until somebody takes it off the list. D-aquila keeps only the fingerprint of its key.
"""

from __future__ import annotations

import hmac
import secrets
import threading
import time
from collections.abc import Callable
from typing import Any

from backend.tasks import fingerprint


Row = dict[str, Any]

ROLE = "screen"
MARK = f"{ROLE}:"  # Before its id, where otherwise the name of a person stands. No account of Linux has a colon in its name.
MOST = 20  # Televisions.
MINUTES = 10  # So long a number counts.
WAITING = 50  # Numbers at one time.
WAITING_THERE = 5  # Numbers for one address. A new one takes the place of the oldest, so nobody can use up the numbers of the others.
KEPT = 400 * 86400  # Seconds. No browser keeps a cookie for longer. It begins anew whenever the page is loaded.

# What the wall asks for (wall.js). All the rest is closed to a television, also what comes to D-aquila later.
PAGES = {"/api/history", "/api/jobs", "/api/live", "/api/nodes", "/api/problems", "/api/summary", "/api/system"}
RIGHTS = {"ops.view"}  # So that it shows every problem, and not only those that everybody hears of.
# Everybody who walks by sees a television. Of a job it gets what the picture is made of, and not whose it is.
OF_A_JOB = ("id", "status", "nodelist", "gpus", "array_tasks")


def is_screen(name: str | None) -> bool:
    return bool(name) and str(name).startswith(MARK)


class Screens:
    """listed: the televisions in the settings, {"id", "name", "made", "from", "key" (a fingerprint)}."""

    def __init__(self, listed: Callable[[], list[Row]], clock: Callable[[], float] = time.monotonic) -> None:
        self.listed, self.clock = listed, clock
        self._lock = threading.Lock()
        self._numbers: dict[str, Row] = {}  # What televisions show now, the oldest first: {"key", "from", "until"}.
        self._last: dict[str, float] = {}  # When each was here, since D-aquila started.

    def _waiting(self) -> dict[str, Row]:
        now = self.clock()
        self._numbers = {number: row for number, row in self._numbers.items() if row["until"] > now}
        return self._numbers

    def ask(self, address: str) -> tuple[str, str] | None:
        """A number to show, and the key that counts as soon as an administrator has typed the number in. None: too many wait."""
        with self._lock:
            waiting = self._waiting()
            same = [number for number, row in waiting.items() if row["from"] == address]
            if len(same) >= WAITING_THERE:
                del waiting[same[0]]
            elif len(waiting) >= WAITING:
                return None
            while (number := f"{secrets.randbelow(10**6):06d}") in waiting:
                pass
            key = secrets.token_urlsafe(32)
            waiting[number] = {"key": fingerprint(key), "from": address, "until": self.clock() + MINUTES * 60}
            return number, key

    def shows(self, number: str) -> Row | None:
        """The television with this number on it."""
        with self._lock:
            return self._waiting().get(number)

    def settled(self, number: str) -> None:
        with self._lock:
            self._numbers.pop(number, None)

    def who(self, key: str | None) -> str | None:
        """What stands in the place of a name when a television asks."""
        mark = fingerprint(key) if key else ""
        # Every one is looked at, so the time tells nothing.
        known = [row for row in self.listed() if hmac.compare_digest(str(row.get("key") or "-").encode(), mark.encode())]
        if not known:
            return None
        self._last[known[0]["id"]] = time.time()
        return MARK + known[0]["id"]

    def name(self, who: str) -> str:
        return next((row["name"] for row in self.listed() if MARK + row["id"] == who), "")

    def rows(self) -> list[Row]:
        return [{"id": row["id"], "name": row["name"], "made": row.get("made"), "from": row.get("from") or "", "last": self._last.get(row["id"])} for row in self.listed()]
