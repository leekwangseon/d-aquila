"""What happened to one server, for its page: its troubles, its restarts, what changed in it and which parts were exchanged.

All of it stands in the ledger already (ledger.py, exchanged.py), and the troubles are those of the report. Here it is only put together.
"""

from __future__ import annotations

from collections.abc import Callable, Collection
from typing import Any

from backend import alerts, exchanged, incident, inside, ledger, planned, report


Row = dict[str, Any]

MOST_EVENTS = 200
# A restart that was told as a trouble is not told again as a restart. The two times come from different sources.
SAME_RESTART = 900
# The troubles tell of a disk that breaks. Here belongs only what somebody did.
OF_A_DISK = {"replaced", "taken-out"}


def note_in(notes: Any, name: str) -> Row | None:
    """What the people wrote about this server: {"text", "by", "time"}. Somebody may have changed the settings file by hand."""
    note = notes.get(name) if isinstance(notes, dict) else None
    return note if isinstance(note, dict) and isinstance(note.get("text"), str) and note["text"].strip() else None


def first_line(note: Row | None) -> str:
    """What stands in the alarms about this server."""
    return note["text"].strip().splitlines()[0].strip() if note else ""


def troubles_of(book: ledger.Ledger, names: Collection[str], begin: float, now: float) -> list[Row]:
    """As the report counts them, each with the id under which its own report is found."""
    found, known, seen = [], {}, book.troubles(begin, now, names)
    for row in seen:
        known.setdefault(incident.thing_of(row), []).append(row)
    for row in report.troubles(book, begin, now, now, names, seen)["rows"]:
        # The report joins what belongs together, and knows from Slurm that it may have begun earlier.
        own = next((one for one in known.get(incident.thing_of(row), ()) if row["since"] <= one["since"] <= (row["ended"] or now)), None)
        found.append({
            "what": "trouble", "time": row["since"], "ended": row["ended"], "latest": row.get("latest"), "kind": row["kind"], "title": row["title"], "detail": row["detail"],
            "urgent": alerts.is_urgent(f"{row['kind']}:{row['place']}"), "report": incident.id_of(own) if own else "", "planned": row["planned"], "cause": row.get("cause", ""), "done": row.get("done", ""),
        })
    return found


def works_of(book: ledger.Ledger, is_it: Callable[[str], bool], begin: float, now: float) -> list[Row]:
    """The planned work that this server was part of, and the times when somebody paused its alarms. Without servers it was about all of them."""
    return [
        {"what": "work", "time": work["since"], "ended": work["until"] if work["until"] <= now else None, **{key: work[key] for key in ("name", "why", "by")}}
        for work in planned.noted(book, begin, now) if not work["servers"] or any(map(is_it, work["servers"]))
    ]


def events(book: ledger.Ledger, is_it: Callable[[str], bool], boxes: Collection[str], now: float, started: float | None = None, how: Row | None = None) -> list[Row]:
    """The newest first. boxes: those with the disks of this server. started: its last start by its own clock. how: what the server itself says about that one."""
    begin = now - ledger.KEEP_DAYS * 86400
    names = book.names_of(lambda name: is_it(report.server_named(name)))
    found = troubles_of(book, names, begin, now)
    told = [row["time"] for row in found if row["kind"] == inside.RESTARTED]
    starts = [when for _server, when in book.starts(begin, now + 60, names)]
    if started and not any(abs(when - started) < ledger.SAME_START for when in starts):
        starts.append(started)
    last = max(starts, default=0)
    found += [
        {"what": "started", "time": when, "clean": how.get("clean") if how and when == last and abs(how["at"] - when) < SAME_RESTART else None}
        for when in starts if not any(abs(when - other) < SAME_RESTART for other in told)
    ]
    changed: dict[float, Row] = {}
    for row in book.changes(begin, now + 60, names):  # One update changes several versions at once.
        changed.setdefault(row["time"], {"what": "changed", "time": row["time"], "changes": []})["changes"].append({key: row[key] for key in ("what", "before", "after")})
    found += changed.values()
    found += [{"what": "part", **{key: value for key, value in row.items() if key != "server"}} for row in exchanged.between(book, begin, now + 60, names)]
    found += [
        {"what": "disk", "way": row["what"], **{key: row[key] for key in ("time", "name", "slot", "model", "serial", "before")}}
        for row in book.disks(begin, now + 60, boxes) if row["what"] in OF_A_DISK
    ]
    found += works_of(book, is_it, begin, now)
    return sorted(found, key=lambda row: -row["time"])
