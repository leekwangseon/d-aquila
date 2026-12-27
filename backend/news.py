"""What is new since the last update, for the administrators: a few entries in news.json, each with what is to do, in both languages.

They are shown until somebody has read them. Whoever installs D-aquila for the first time sees none of them, because to him everything is new.
A release adds its entries at the top and takes old ones away. An entry is worth it when somebody has to do or to know something.
"""

from __future__ import annotations

import json
import logging
import threading
from collections.abc import Callable, Iterable
from datetime import date
from pathlib import Path
from typing import Any


log = logging.getLogger("uvicorn.error")

Row = dict[str, Any]

FILE = Path(__file__).with_name("news.json")
OLD = 180  # Days. After that there is most likely a newer version, and D-aquila itself never asks on the internet.
MOST_KEPT = 500


def written(file: Path = FILE) -> list[Row]:
    try:
        return json.loads(file.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        log.warning("Could not read what is new: %s", exc)
        return []


class News:
    def __init__(self, entries: list[Row], path: Path, save: Callable[[Path, str], None]) -> None:
        self.entries, self.path, self.save = entries, path, save
        self._lock = threading.Lock()

    def _known(self) -> list[str] | None:
        """The entries that somebody read, also those of older versions: after going back and forth nothing is shown twice. None: nothing is written down."""
        try:
            found = json.loads(self.path.read_text(encoding="utf-8"))["read"]
            return [name for name in found if isinstance(name, str)]
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def begin(self, fresh: bool) -> None:
        """When D-aquila starts. fresh: nobody has ever used it here."""
        if fresh and self._known() is None:
            try:
                self.read(row["id"] for row in self.entries)
            except OSError as exc:
                log.warning("Could not write down that nothing is new here: %s", exc)

    def read(self, names: Iterable[str]) -> None:
        """Raises an OSError when it cannot be written down. They would come back at once, and whoever has read them wants to know why."""
        here = {row["id"] for row in self.entries}
        with self._lock:
            known = self._known() or []
            self.save(self.path, json.dumps({"read": [*known, *(name for name in names if name in here and name not in known)][-MOST_KEPT:]}))

    def rows(self) -> list[Row]:
        known = set(self._known() or [])
        return [{**row, "new": row["id"] not in known} for row in self.entries]


def days_old(day: str, today: date) -> int | None:
    """How old this version is, once that is worth saying."""
    try:
        days = (today - date.fromisoformat(day)).days
    except ValueError:
        return None
    return days if days >= OLD else None
