"""Remembers for which servers people want no messages for a while, because somebody works on them.

A pause stops only the messages: the screens and the records show everything all the same. It ends by itself, so that
nobody has to remember it. Who takes a problem is kept with the problem, see ProblemBook in alerts.py.
"""

from __future__ import annotations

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


def one_name(server: str) -> str:
    """The same server is "gpu01" in one list and "gpu01.cluster" in another."""
    name = server.strip().lower()
    return name if watched.is_address(name) else name.split(".")[0]


def _is_time(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _checked(row: Any) -> dict[str, Any] | None:
    """A pause out of the file, or None. Somebody may have written into it, and a pause without an end would keep everything silent."""
    if not isinstance(row, dict) or not all(isinstance(row.get(key), str) for key in ("id", "server", "by")) or not row["id"]:
        return None
    if not _is_time(row.get("since")) or not _is_time(row.get("until")) or not 0 < row["until"] - row["since"] <= LONGEST + 60:
        return None
    return {**{key: row[key] for key in ("id", "server", "since", "until", "by")}, "why": str(row.get("why") or "")[:LONGEST_WHY]}


class Pauses:
    """server "" is everything. There is one pause at most for each server."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.Lock()
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        rows = data.get("pauses") if isinstance(data, dict) else None
        self._rows = [row for row in map(_checked, rows if isinstance(rows, list) else []) if row]

    def now(self, now: float) -> list[dict[str, Any]]:
        """Those that go on, the first one to end first. One from the future was made while the clock was wrong."""
        rows = [row for row in self._rows if row["since"] - 3600 <= now < row["until"]]
        return sorted((dict(row) for row in rows), key=lambda row: (row["until"], row["server"]))

    def add(self, server: str, until: float, by: str, why: str, now: float) -> dict[str, Any]:
        """A new one for the same server takes the place of the old one."""
        row = {"id": secrets.token_hex(8), "server": server, "since": now, "until": until, "by": by, "why": " ".join(why.split())[:LONGEST_WHY]}
        with self._lock:
            self._keep([*(other for other in self.now(now) if one_name(other["server"]) != one_name(server)), row])
        return row

    def end(self, pause: str, now: float) -> dict[str, Any] | None:
        """Returns the one that was ended. None when it was over already."""
        with self._lock:
            rows = self.now(now)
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
        names = {one_name(name) for name in (*(row["server"] for row in rows), *resting) if name.strip()}
        return lambda server: everything or (bool(server) and one_name(server) in names)
