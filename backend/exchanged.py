"""Notices when a part of a server is exchanged: memory, power supplies, cards. The disks have a table of their own in ledger.py.

The management controllers know the serial number of every part. The ledger keeps those of each server: one that is gone and a new one in its
place are an exchange. A controller often answers by halves, so a part that is missing says nothing by itself, and a new number counts only
when it stays.
"""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, replace
from typing import Any

from backend import disks, ledger


Row = dict[str, Any]
Place = tuple[str, str]  # The kind of the part, and what its slot is called.

SURE = 3600.0  # So long a new number has to stay, and the old one to be gone. parts.py keeps the list of the modules for half an hour, so a second look alone may be the same answer.
LATE = 26 * 3600.0  # So long the old number may still be there beside the new one: parts.py asks for one of its two lists of the cards once a day.
FIELDS = ("time", "server", "kind", "name", "model", "serial", "before", "before_model")
# parts.own_names() counts parts with the same name. The others move up when one is missing, so this number is no slot.
COUNTED = re.compile(r" \(\d+\)$")


@dataclass(frozen=True)
class Part:
    kind: str
    name: str
    model: str
    since: float = 0  # Since when a number is there of which nobody knows yet whether it stays, and what it came for. 0: it belongs to the server.
    gone: float = 0  # Since when it is missing.

    @property
    def place(self) -> Place:
        return place_of((self.kind, self.name))


def place_of(slot: Place) -> Place:
    """Parts that only the count tells apart share one place."""
    return slot[0], COUNTED.sub("", slot[1])


def numbers_of(server: Mapping[str, Any]) -> dict[str, tuple[list[Place], str]]:
    """Serial number -> every slot where the controller names it, and its model. The ports of a network card have the number of the card."""
    rows = sorted((serial, kind, str(one["name"]), str(one.get("model") or "")) for kind, several in server["parts"].items() for one in several if (serial := disks.serial_of({"serial": str(one.get("serial") or "")})))
    found: dict[str, tuple[list[Place], str]] = {}
    last = ""
    for serial, kind, name, model in rows:
        slots, known = found.pop(last) if disks.one_serial(last, serial) else ([], "")  # Two lists of one controller may write it in different lengths.
        found[serial], last = ([*slots, (kind, name)], known or model), serial
    return found


class Parts:
    def __init__(self, book: ledger.Ledger) -> None:
        self.book = book
        self._heard: dict[str, float] = {}  # Server -> when its controller gave the answer that was compared last.

    def look(self, servers: Iterable[Mapping[str, Any]], now: float) -> None:
        """servers: what parts.one_server() gives. Only what a controller said just now is compared."""
        new = [server for server in servers if server["reach"] == "ok" and not server.get("old") and server["looked"] != self._heard.get(server["name"])]
        numbers = [(server["name"], numbers_of(server)) for server in new]

        def work(db: sqlite3.Connection) -> bool:
            for name, here in numbers:
                self._compare(db, name, here, now)
            return True

        if new and self.book.write(work):
            self._heard.update({server["name"]: server["looked"] for server in new})

    @staticmethod
    def _compare(db: sqlite3.Connection, server: str, here: dict[str, tuple[list[Place], str]], now: float) -> None:
        known = {serial: Part(kind, name, model, since, gone) for serial, kind, name, model, since, gone in db.execute("SELECT serial, kind, name, model, since, gone FROM parts WHERE server = ?", (server,))}
        forget = lambda serial: db.execute("DELETE FROM parts WHERE server = ? AND serial = ?", (server, serial))
        keep = lambda serial, part: db.execute("INSERT OR REPLACE INTO parts VALUES (?, ?, ?, ?, ?, ?, ?)", (server, serial, part.kind, part.name, part.model, part.since, part.gone))
        left, there = dict(known), {}  # Those that are not in this answer, and those that are, each with all its places.
        for serial, (slots, model) in here.items():
            was = serial if serial in left else next((other for other in left if other not in here and disks.one_serial(serial, other)), "")
            old = left.pop(was, None)
            slot = (old.kind, old.name) if old and (old.kind, old.name) in slots else slots[0]
            part = Part(*slot, model or (old.model if old else ""), min(old.since, now) if old else now if known else 0)
            serial = max(serial, was, key=len)
            there[serial] = part, {place_of(one) for one in slots}
            if was and was != serial:
                forget(was)
            if old != part or was != serial:
                keep(serial, part)
        answered = set().union(*(places for _, places in there.values()))
        gone = {}
        for serial, part in left.items():
            if not part.since:
                gone[serial] = replace(part, gone=min(part.gone or now, now))
                if gone[serial] != part:
                    keep(serial, gone[serial])
            elif part.place in answered:  # It was heard for a while only.
                forget(serial)
        # A slot with a name of its own that holds another part by now, one that somebody only moved.
        counted = {part.place for part in (*known.values(), *(part for part, _ in there.values())) if COUNTED.search(part.name)}
        taken = {part.place for part, _ in there.values() if not part.since} - counted
        for serial, (part, places) in there.items():
            if not part.since or now - part.since < SURE:
                continue
            # The one that left last: another may have been sent in weeks ago.
            before = max((
                (old.place in places, old.gone, old.name == part.name, other) for other, old in gone.items()
                if now - old.gone >= SURE and old.gone <= part.since + LATE and (old.place in places or old.kind == part.kind and old.place in taken)
            ), default=None)
            if before:
                old = gone.pop(before[-1])
                forget(before[-1])
                db.execute("INSERT INTO swaps VALUES (?, ?, ?, ?, ?, ?, ?, ?)", (now, server, part.kind, part.name, part.model, serial, before[-1], old.model))
            if before or part.place not in counted or now - part.since >= LATE:
                keep(serial, replace(part, since=0))


def between(book: ledger.Ledger, begin: float, end: float, servers: Collection[str] | None = None) -> list[Row]:
    """The parts that were exchanged in this time, the oldest first. servers: only of these."""
    which, names = ledger.one_of_them("server", servers)
    return [dict(zip(FIELDS, row)) for row in book.read(f"SELECT {', '.join(FIELDS)} FROM swaps WHERE time >= ? AND time < ?{which} ORDER BY time, kind, name", (begin, end, *names))]
