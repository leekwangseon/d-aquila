"""Remembers for which servers people want no messages for a while, because somebody works on them.

A pause stops only the messages: the screens and the records show everything all the same. It ends by itself, so that
nobody has to remember it. Who takes a problem is kept with the problem, see ProblemBook in alerts.py.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import secrets
import threading
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

from backend import watched


log = logging.getLogger("uvicorn.error")

LONGEST = 30 * 86400
LONGEST_WHY = 200
# More steps than this belong to a problem that nobody can tell the course of any more. The first one stays.
LONGEST_STORY = 60
STEPS = {"noticed", "told", "again", "next", "told-over", "taken", "released", "paused"}


def one_name(server: str) -> str:
    """The same server is "gpu01" in one list and "gpu01.cluster" in another. A switch or a UPS ("gear:192.0.2.21") stays whole."""
    name = server.strip().lower()
    return name if ":" in name or watched.is_address(name) else name.split(".")[0]


def _is_time(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def trouble_id(kind: str, place: str, since: float) -> str:
    """The same in every list, and fit for an address: a place can have any letter in it."""
    return hashlib.sha256(f"{kind}\n{place}\n{int(since)}".encode("utf-8", "replace")).hexdigest()[:12]


def report_id(kind: str, place: str, since: float) -> str:
    """The report about it. The troubles that another cluster told of have theirs at the D-aquila over there."""
    return "" if kind.startswith("cluster.") else trouble_id(kind, place, since)


def checked_story(steps: Any) -> list[dict[str, Any]]:
    """What people did about a problem, out of the file. An older version did not write it down, and somebody may have changed the file by hand."""
    found = []
    for step in steps if isinstance(steps, list) else []:
        if not isinstance(step, dict) or step.get("what") not in STEPS or not _is_time(step.get("time")) or not isinstance(step.get("who"), str):
            continue
        if step["what"] == "paused" and not (_is_time(step.get("until")) and isinstance(step.get("pause"), str) and _is_time(step.get("written", 0))):
            continue
        found.append(step)
    return found


def _checked(row: Any) -> dict[str, Any] | None:
    """A pause out of the file, or None. Somebody may have written into it, and a pause without an end would keep everything silent."""
    if not isinstance(row, dict) or not all(isinstance(row.get(key), str) for key in ("id", "server", "by")) or not row["id"]:
        return None
    if not _is_time(row.get("since")) or not _is_time(row.get("until")) or not 0 < row["until"] - row["since"] <= LONGEST + 60:
        return None
    return {**{key: row[key] for key in ("id", "server", "since", "until", "by")}, "why": str(row.get("why") or "")[:LONGEST_WHY]}


def covers(pause: dict[str, Any]) -> Callable[[str], bool]:
    """Tells for a server whether this pause is about it. A plan can be about several."""
    names = {one_name(name) for name in pause.get("servers") or [pause["server"]] if name.strip()}
    return lambda server: not pause["server"] or bool(server) and one_name(server) in names


class Pauses:
    """server "" is everything. There is one pause at most for each server, and besides those the ones that plans make (planned.py)."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.Lock()
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        rows = data.get("pauses") if isinstance(data, dict) else None
        self._rows = [row for row in map(_checked, rows if isinstance(rows, list) else []) if row]
        self._planned: list[dict[str, Any]] = []

    def now(self, now: float) -> list[dict[str, Any]]:
        """Those that go on, the first one to end first."""
        planned = [row for row in self._planned if row["since"] <= now < row["until"]]
        return sorted([*self._typed(now), *map(dict, planned)], key=lambda row: (row["until"], row["server"]))

    def _typed(self, now: float) -> list[dict[str, Any]]:
        """Without those of the plans. One from the future was made while the clock was wrong."""
        return [dict(row) for row in self._rows if row["since"] - 3600 <= now < row["until"]]

    def follow(self, planned: list[dict[str, Any]]) -> None:
        """What the plans want at this moment. They are asked in each round, so nothing of it is written down."""
        self._planned = planned

    def add(self, server: str, until: float, by: str, why: str, now: float) -> dict[str, Any]:
        """A new one for the same server takes the place of the old one."""
        row = {"id": secrets.token_hex(8), "server": server, "since": now, "until": until, "by": by, "why": " ".join(why.split())[:LONGEST_WHY]}
        with self._lock:
            self._keep([*(other for other in self._typed(now) if one_name(other["server"]) != one_name(server)), row])
        return row

    def rename(self, old: str, new: str) -> None:
        with self._lock:
            if any(row["server"] == old for row in self._rows):
                self._keep([{**row, "server": new} if row["server"] == old else row for row in self._rows])

    def set_back(self, now: float, by: float) -> None:
        """See ProblemBook.set_back in alerts.py. A pause lasts as long as somebody wanted it to, whatever the clock said."""
        self._move(-by, lambda since: since > now)

    def go_on(self, after: float, by: float) -> None:
        self._move(by, lambda since: since >= after)

    def _move(self, by: float, wrong: Callable[[float], bool]) -> None:
        with self._lock:
            if any(wrong(row["since"]) for row in self._rows):
                self._keep([{**row, "since": row["since"] + by, "until": row["until"] + by} if wrong(row["since"]) else row for row in self._rows])

    def end(self, pause: str, now: float) -> dict[str, Any] | None:
        """Returns the one that was ended. None when it was over already."""
        with self._lock:
            rows = self._typed(now)
            found = next((row for row in rows if row["id"] == pause), None)
            if found:
                self._keep([row for row in rows if row is not found])
        return found

    def _keep(self, rows: list[dict[str, Any]]) -> None:
        self._rows = rows
        temporary = self.path.with_suffix(".tmp")
        try:
            handle = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(handle, "w", encoding="utf-8") as stream:
                json.dump({"pauses": rows}, stream, ensure_ascii=False)
                stream.flush()
                os.fsync(stream.fileno())  # See own_files.py.
            os.replace(temporary, self.path)
        except OSError as exc:  # The disk is full or read-only. Until the next start the pause counts all the same.
            log.warning("Could not write %s: %s", self.path, exc)

    def hushed(self, now: float, resting: Iterable[str] = ()) -> Callable[[str], bool]:
        """Tells for a server whether nobody wants to hear of it now. resting: the ones in maintenance."""
        rows = self.now(now)
        everything = any(not row["server"] for row in rows)
        names = {one_name(name) for name in (*(name for row in rows for name in row.get("servers") or [row["server"]]), *resting) if name.strip()}
        return lambda server: everything or (bool(server) and one_name(server) in names)
