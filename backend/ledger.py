"""The long memory of the cluster, for the report: three years in one small SQLite file.

The graphs forget the single servers after a while, and the list of problems keeps a week. Here stays, for every
server and hour, how long it was there and how busy it was, and beside it the problems, the storage, the disks and
the jobs of every day. What nobody measured is None, never zero.

The past from before D-aquila is filled in from what the server still has: the numbers of the graphs, Prometheus
and the accounting of Slurm. d_aquila.py brings the functions that ask them.
"""

from __future__ import annotations

import json
import logging
import math
import os
import re
import sqlite3
import sys
import threading
import time
import zlib
from array import array
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, tzinfo
from datetime import time as clock
from pathlib import Path
from typing import Any, TypeVar

from backend import disks, inside, own_files
from backend.hardware import expand_hosts


log = logging.getLogger("uvicorn.error")

KEEP_DAYS = 3 * 366
# So far back the past is looked for. A report can be this long, and what the services answered is kept for it.
PAST_DAYS = 400
# Two looks that are further apart say nothing about the time between them. D-aquila was off.
LONGEST_LOOK = 180
LOOK_EVERY = 60
WRITE_EVERY = 300
DISKS_EVERY = 600
# A RAID controller and the management controller see a new disk at different moments, and so long the old one may still turn up.
SAME_CHANGE = 1800
STORAGE_EVERY = 3600
# A day that is over is asked for a little later. Slurm sums up its hours in the hour after.
SETTLED = 2 * 3600

# How many minutes of the hour somebody looked, the server itself was on or off, and what Slurm said about it.
MINUTES = ("seen", "up", "off", "usable", "drained", "down", "planned")
# Percent, watts, KB per second. "gpu_given" is the share of the graphics cards that jobs have.
MEANS = ("cpu", "memory", "gpu", "gpu_given", "watts", "network")
# The highest of the hour, and what it is the highest of. The last three are °C.
HIGHEST = {"cpu_max": "cpu", "memory_max": "memory", "gpu_max": "gpu", "watts_max": "watts", "gpu_heat": "gpu_heat", "cpu_heat": "cpu_heat", "air": "air"}
# How often it stopped being usable in this hour, how often it fell and was not only drained, and how many minutes the stop had lasted that was the longest by then.
# The minutes alone cannot tell a server that was away for an hour from one that fell again and again.
STOPS = ("stops", "fell", "stopped")
# For how many minutes it was away because somebody worked on it: a pause of the alarms or a plan covered it, see planned.Works. They stand in none of the minutes above.
AT_WORK = "work"
# The order in which they are written. New ones go to the end, then old days stay readable.
FIELDS = (*MINUTES, *MEANS, *HIGHEST, *STOPS, AT_WORK)
OF_SLURM = ("usable", "drained", "down", "planned")
AWAY = ("drained", "down")
# The kinds of servers that Slurm gives no jobs.
BESIDE_SLURM = {"watched", "self", "storage"}
SIZES = ("cores", "memory_mb", "gpus")
# When Slurm does not answer, its nodes look like any other server. After so long without a single node there is no Slurm here any more.
SLURM_GONE = 7 * 86400
# A trouble that nobody looked at for longer than this may have ended at any time in between.
UNSEEN = 900
UNKNOWN = -(2**31)
SCALE = 10
# Seconds. When a server was started is worked out anew at every look, and is never quite the same.
SAME_START = 600
# A start that somebody saw is written down when it still looks the same after so long.
SEEN_START = 120
# Minutes. Somebody looks every minute, and the first and the last look of an hour can lie beside it.
WHOLE_HOUR = 55

Cells = dict[str, list[float | None]]
Result = TypeVar("Result")

TABLES = """
CREATE TABLE IF NOT EXISTS servers (id INTEGER PRIMARY KEY, name TEXT UNIQUE NOT NULL, kind TEXT, first REAL, last REAL, about TEXT);
CREATE TABLE IF NOT EXISTS hours (day TEXT, server INTEGER, data BLOB NOT NULL, PRIMARY KEY (day, server)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS troubles (kind TEXT, place TEXT, since REAL, ended REAL, seen REAL, server TEXT, title TEXT, detail TEXT, PRIMARY KEY (kind, place, since));
CREATE TABLE IF NOT EXISTS stories (kind TEXT, place TEXT, since REAL, data TEXT, PRIMARY KEY (kind, place, since));
CREATE TABLE IF NOT EXISTS incidents (id TEXT PRIMARY KEY, since REAL, data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS incident_facts (id TEXT PRIMARY KEY, since REAL, time REAL, data BLOB NOT NULL);
CREATE TABLE IF NOT EXISTS works (id TEXT PRIMARY KEY, since REAL, until REAL, data TEXT);
CREATE TABLE IF NOT EXISTS slurm (server TEXT, since REAL, ended REAL, state TEXT, reason TEXT, PRIMARY KEY (server, since));
CREATE TABLE IF NOT EXISTS storage (day TEXT, place TEXT, label TEXT, kind TEXT, total REAL, used REAL, PRIMARY KEY (day, place));
CREATE TABLE IF NOT EXISTS gear (day TEXT, name TEXT, data TEXT, PRIMARY KEY (day, name));
CREATE TABLE IF NOT EXISTS services (day TEXT, name TEXT, data TEXT, PRIMARY KEY (day, name));
CREATE TABLE IF NOT EXISTS bays (box TEXT, slot INTEGER, serial TEXT, state TEXT, model TEXT, PRIMARY KEY (box, slot));
CREATE TABLE IF NOT EXISTS disks (time REAL, box TEXT, name TEXT, slot INTEGER, what TEXT, model TEXT, serial TEXT, before TEXT, why TEXT);
CREATE TABLE IF NOT EXISTS jobs (day TEXT PRIMARY KEY, data BLOB NOT NULL);
CREATE TABLE IF NOT EXISTS changes (time REAL, server TEXT, what TEXT, before TEXT, after TEXT);
CREATE TABLE IF NOT EXISTS parts (server TEXT, serial TEXT, kind TEXT, name TEXT, model TEXT, since REAL, gone REAL, PRIMARY KEY (server, serial));
CREATE TABLE IF NOT EXISTS starts (server TEXT, time REAL, PRIMARY KEY (server, time)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS swaps (time REAL, server TEXT, kind TEXT, name TEXT, model TEXT, serial TEXT, before TEXT, before_model TEXT);
CREATE TABLE IF NOT EXISTS filled (kind TEXT, day TEXT, found INTEGER, PRIMARY KEY (kind, day));
CREATE TABLE IF NOT EXISTS notes (begin TEXT, until TEXT, text TEXT, user TEXT, time REAL, PRIMARY KEY (begin, until));
CREATE TABLE IF NOT EXISTS facts (name TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS latest (kind TEXT, place TEXT, since REAL, latest REAL, PRIMARY KEY (kind, place, since));
CREATE TABLE IF NOT EXISTS shared (kind TEXT, place TEXT, since REAL, server TEXT, PRIMARY KEY (kind, place, since, server)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS papers (kind TEXT, number INTEGER, time REAL, user TEXT, brief TEXT, data BLOB NOT NULL, PRIMARY KEY (kind, number));
CREATE TABLE IF NOT EXISTS dropped (kind TEXT, place TEXT, since REAL, how TEXT, PRIMARY KEY (kind, place, since));
"""


@dataclass
class Start:
    """The last start of one server. Its time is reckoned from how long the server runs by its own clock, so it moves when the clock of D-aquila does."""

    known: float | None  # None: nothing stands in the file.
    written: float | None = None  # What was written down since D-aquila runs,
    sure: float = 0  # and until when it follows the clock that is put right. The clock is wrong mostly in the first hour, see alerts.CLOCK_IS_RIGHT_AFTER.
    moved: bool = False  # The clock is not the one of the file. Which of the two is right shows when it goes back.
    compared: bool = False
    uptime: float = 0  # At the last look,
    at: float = 0  # and when that was, by a clock that nobody puts right. "sure" and "since" are by the same one.
    again: bool = False  # It runs for less long than it should.
    waits: float | None = None  # Another start than the known one, and since when it looks like that.
    since: float = 0


# ---------------------------------------------------------------------------
# One day of one server
# ---------------------------------------------------------------------------


def no_cells() -> Cells:
    return {field: [None] * 24 for field in FIELDS}


def packed(cells: Cells) -> bytes:
    """About 300 bytes, so that 500 servers in three years are some 150 MB."""
    whole = array("i", (UNKNOWN if value is None else max(UNKNOWN + 1, min(round(value * SCALE), 2**31 - 1)) for field in FIELDS for value in cells[field]))
    if sys.byteorder == "big":
        whole.byteswap()
    return zlib.compress(whole.tobytes(), 6)


def unpacked(data: bytes) -> Cells:
    whole = array("i")
    whole.frombytes(zlib.decompress(data))
    if sys.byteorder == "big":
        whole.byteswap()
    values = [None if value == UNKNOWN else value / SCALE for value in whole]
    return {field: values[place * 24:(place + 1) * 24] or [None] * 24 for place, field in enumerate(FIELDS)}


def one_of(data: bytes, name: str) -> array:
    """The 24 hours of one number as they stand in the file. unpacked() makes all numbers of a day, which is too much work for three months of 500 servers."""
    whole = array("i")
    whole.frombytes(zlib.decompress(data))
    place = FIELDS.index(name) * 24
    found = whole[place:place + 24]
    if sys.byteorder == "big":
        found.byteswap()
    return found


def one_of_them(column: str, wanted: Collection[str] | None) -> tuple[str, tuple[str, ...]]:
    """More of a question for the ledger, and the values for it: only the rows with one of these in the column. None: all of them."""
    return ("", ()) if wanted is None else (f" AND {column} IN ({', '.join('?' * len(wanted))})", tuple(wanted))


def usable_number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return float(value)


def put(cells: Cells, hour: int, row: dict[str, Any], minutes: float, lengths: dict[str, float] | None = None) -> None:
    """Add what one look showed to the hour. The look stands for the minutes since the one before.

    lengths: for how many minutes of this hour each mean is known. After a restart nobody remembers that, and all minutes count.
    """
    lengths = {} if lengths is None else lengths
    before, work = cells["seen"][hour] or 0.0, was_planned(row)
    total = before + minutes
    cells["seen"][hour] = total
    if work:
        cells[AT_WORK][hour] = (cells[AT_WORK][hour] or 0.0) + minutes
    if isinstance(row.get("on"), bool):
        for field, here in (("up", row["on"]), ("off", not row["on"] and not work)):
            cells[field][hour] = (cells[field][hour] or 0.0) + (minutes if here else 0)
    if row.get("slurm") in OF_SLURM:
        for field in OF_SLURM:
            cells[field][hour] = (cells[field][hour] or 0.0) + (minutes if row["slurm"] == field and not (work and field in AWAY) else 0)
    for field in MEANS:
        value, old = usable_number(row.get(field)), cells[field][hour]
        if value is not None:
            known = 0.0 if old is None else lengths.get(field, before)
            cells[field][hour] = value if old is None else (old * known + value * minutes) / (known + minutes)
            lengths[field] = known + minutes
    for field, of in HIGHEST.items():
        value, old = usable_number(row.get(of)), cells[field][hour]
        if value is not None:
            cells[field][hour] = value if old is None else max(old, value)


def was_planned(row: dict[str, Any]) -> bool:
    """Whether a server is away because somebody works on it. While it can be used, that is time like any other."""
    return bool(row.get(AT_WORK)) and (row["slurm"] in AWAY if row.get("slurm") in OF_SLURM else row.get("on") is False)


def stop_of(row: dict[str, Any]) -> str | None:
    """"down", "drained" or "" when it could be used. For a node counts what Slurm says, for the others whether they were on. None: nobody knows, or it was planned."""
    if was_planned(row):
        return None
    if row.get("slurm") in OF_SLURM:
        return {"usable": "", "planned": None}.get(row["slurm"], row["slurm"])
    return ("" if row["on"] else "down") if isinstance(row.get("on"), bool) else None


def put_stop(cells: Cells, hour: int, row: dict[str, Any], minutes: float, before: tuple[str | None, float]) -> tuple[str | None, float]:
    """Count the stops of one server. before: how it was at the look before, and for how many minutes it had been away by then. Returns the same for the next look."""
    state, (was, lasted) = stop_of(row), before
    if state is None:
        return before
    lasted = lasted + minutes if state else 0.0
    # What nobody saw begin is no stop of this hour: D-aquila was started again while the server was away.
    for field, begins in (("stops", bool(state) and was == ""), ("fell", state == "down" and was in {"", "drained"})):
        cells[field][hour] = (cells[field][hour] or 0.0) + begins
    cells["stopped"][hour] = max(cells["stopped"][hour] or 0.0, lasted)
    return state, lasted


def filled_in(cells: Cells, more: Cells) -> bool:
    """Take over what was not known. An hour of which D-aquila itself saw little is taken over as a whole."""
    changed = False
    for hour in range(24):
        better = (cells["seen"][hour] or 0) < 30 < (more["seen"][hour] or 0) if "seen" in more else False
        for field, values in more.items():
            if values[hour] is not None and (cells[field][hour] is None or better):
                cells[field][hour], changed = values[hour], True
    return changed


def hours_of(day: date, zone: tzinfo | None) -> list[tuple[float, float]]:
    """Begin and end of the 24 hours of a day, as the clock of the server shows them."""
    marks = [datetime.combine(day, clock(hour), zone).timestamp() for hour in range(24)]
    return list(zip(marks, [*marks[1:], start_of(day + timedelta(days=1), zone)]))


def steps_of(begin: float, end: float, start: float, step: int, count: int) -> range:
    """The steps of a graph that an hour belongs to: the one with its middle, or all whose middle lies in it where they are shorter."""
    first, last = (math.ceil((when - start) / step - 0.5) for when in (begin, end)) if step < 3600 else (place := math.floor(((begin + end) / 2 - start) / step), place + 1)
    return range(max(first, 0), min(last, count))


def start_of(day: date, zone: tzinfo | None) -> float:
    return datetime.combine(day, clock(), zone).timestamp()


def day_of(when: float, zone: tzinfo | None) -> date:
    return datetime.fromtimestamp(when, zone).date()


def overlap(begin: float, end: float, since: float, until: float) -> float:
    return max(0.0, min(end, until) - max(begin, since))


# ---------------------------------------------------------------------------
# The file
# ---------------------------------------------------------------------------


class Ledger:
    """Whoever writes gets no error: a disk that is full or read-only costs a chapter of the report, not the monitoring."""

    def __init__(self, path: Path, zone: tzinfo | None = None) -> None:
        self.path = path
        self.zone = zone
        self.trouble = ""  # Why the last thing could not be written or read.
        self._lock = threading.RLock()
        self._db: sqlite3.Connection | None = None
        self._still: sqlite3.Connection | None = None  # The file on a disk that nobody can write to.
        self._ids: dict[str, int] = {}
        self._known: dict[str, dict[str, Any]] = {}
        self._day: date | None = None
        self._today: dict[str, Cells] = {}
        self._touched: set[str] = set()
        self._last: float | None = None
        self._hour: tuple[date, int] | None = None
        self._lengths: dict[str, dict[str, float]] = {}  # See put(), for the hour that goes on.
        self._stops: dict[str, tuple[str | None, float]] = {}  # See put_stop().
        self._slurm_at: float | None = None  # When Slurm named a node for the last time.
        self._names: dict[str, str] | None = None
        self._apart: set[str] = set()  # Places in the storage that are none of the disks of today under another name.
        self._starts: dict[str, Start] = {}
        self.steady: Callable[[], float] = time.monotonic
        self._written = 0.0
        self._warned = -math.inf

    # --- opening, writing, reading ---

    def _open(self) -> sqlite3.Connection:
        if self._db is None:
            own_files.private_database(self.path)
            try:
                self._db = self._connect()
            except sqlite3.DatabaseError as exc:
                if not own_files.broken_database(exc):
                    raise  # Full, read-only or busy. The file itself is fine.
                # The server went off while the disk was writing. The old file stays for whoever wants to save it.
                log.warning("The ledger cannot be read. A new one is started, the old one is %s", self.path.with_suffix(".broken"))
                os.replace(self.path, self.path.with_suffix(".broken"))
                for end in ("-wal", "-shm"):
                    self.path.with_name(self.path.name + end).unlink(missing_ok=True)
                own_files.private_database(self.path)
                self._db = self._connect()
        return self._db

    def _reader(self) -> sqlite3.Connection:
        """On a disk that is read-only the file opens only as one that never changes. So the past stays readable."""
        try:
            db = self._open()
        except sqlite3.OperationalError as exc:
            if not self.path.exists() or os.access(self.path.parent, os.W_OK):
                raise
            self.trouble = str(exc)[:200]
            if self._still is None:
                self._still = sqlite3.connect(f"{self.path.resolve().as_uri()}?immutable=1", uri=True, check_same_thread=False)
                self._read_names(self._still)
            return self._still
        if self._still is not None:
            self._still.close()
            self._still = None
        return db

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, check_same_thread=False, timeout=10)
        try:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA synchronous=NORMAL")
            db.executescript(TABLES)
            self._read_names(db)
        except BaseException:
            db.close()
            raise
        return db

    def _read_names(self, db: sqlite3.Connection) -> None:
        self._ids, self._known, self._starts = {}, {}, {}
        for number, name, kind, first, last, about in db.execute("SELECT id, name, kind, first, last, about FROM servers"):
            self._ids[name] = number
            self._known[name] = {"kind": kind, "first": first, "last": last, "about": json.loads(about or "{}")}

    def write(self, action: Callable[[sqlite3.Connection], Result]) -> Result | None:
        """One short piece of work, whole or not at all. None: it was not written."""
        with self._lock:
            try:
                db = self._open()
                try:
                    result = action(db)
                    db.commit()
                except BaseException:
                    db.rollback()
                    self._read_names(db)  # A server that was just met is not in the file.
                    raise
            except (sqlite3.Error, OSError) as exc:
                if time.monotonic() - self._warned > 3600:
                    self._warned = time.monotonic()
                    log.warning("Could not write the ledger: %s", exc)
                self.trouble = str(exc)[:200] or type(exc).__name__
                return None
            self.trouble = ""
            return result

    def read(self, question: str, values: tuple[Any, ...] = ()) -> list[tuple[Any, ...]]:
        with self._lock:
            try:
                return self._reader().execute(question, values).fetchall()
            except (sqlite3.Error, OSError) as exc:
                self.trouble = str(exc)[:200] or type(exc).__name__
                return []

    def close(self) -> None:
        with self._lock:
            self.flush()
            for db in filter(None, (self._db, self._still)):
                db.close()
            self._db = self._still = None

    def fact(self, name: str, default: Any = None) -> Any:
        rows = self.read("SELECT value FROM facts WHERE name = ?", (name,))
        return json.loads(rows[0][0]) if rows else default

    def remember(self, name: str, value: Any) -> bool:
        return self.write(lambda db: db.execute("INSERT OR REPLACE INTO facts VALUES (?, ?)", (name, json.dumps(value, ensure_ascii=False)))) is not None

    def names(self) -> dict[str, str]:
        """Address -> name of every server that was ever met. Prometheus forgets the name of one that is off, and it is off all the same."""
        with self._lock:
            if self._names is None:
                found = self.fact("names")
                self._names = {str(host): str(name) for host, name in found.items()} if isinstance(found, dict) else {}
            return dict(self._names)

    def keep_names(self, fresh: dict[str, str]) -> None:
        """What Prometheus knows right now. A server that has another address now is not at the old one any more."""
        with self._lock:
            old, here = self.names(), set(fresh.values())
            new = {**{host: name for host, name in old.items() if name not in here}, **{host: name for host, name in fresh.items() if host and name}}
            if new != old:
                self._names = new
                self.remember("names", new)

    # --- the servers, hour by hour ---

    def _number_of(self, db: sqlite3.Connection, name: str, kind: str, when: float) -> int:
        if name not in self._ids:
            self._ids[name] = db.execute("INSERT INTO servers (name, kind, first, last, about) VALUES (?, ?, ?, ?, '{}')", (name, kind, when, when)).lastrowid or 0
            self._known[name] = {"kind": kind, "first": when, "last": when, "about": {}}
        return self._ids[name]

    def _load(self, db: sqlite3.Connection, day: date, name: str) -> Cells:
        row = db.execute("SELECT data FROM hours WHERE day = ? AND server = ?", (day.isoformat(), self._ids.get(name, -1))).fetchone()
        return unpacked(row[0]) if row else no_cells()

    def add(self, rows: Iterable[dict[str, Any]], now: float) -> None:
        """One look at all servers. It counts for the time since the look before, unless that was long ago."""
        with self._lock:
            last, self._last = self._last, now
            if last is None or not 0 < now - last <= LONGEST_LOOK:
                return
            middle = datetime.fromtimestamp((last + now) / 2, self.zone)
            if middle.date() != self._day:
                self.flush()
                # What could not be written is lost. A server that is gone by now must not keep the others from being written.
                self._touched.clear()
                self._day, self._today = middle.date(), {}
            rows = list(rows)
            self.write(lambda db: self._meet(db, rows, now))
            if (self._day, middle.hour) != self._hour:
                self._hour, self._lengths = (self._day, middle.hour), {}
            for row in rows:
                name, minutes = row["name"], (now - last) / 60
                if name not in self._ids:
                    continue
                if name not in self._today:
                    self._today[name] = self._load(self._open(), self._day, name)
                put(self._today[name], middle.hour, row, minutes, self._lengths.setdefault(name, {}))
                self._stops[name] = put_stop(self._today[name], middle.hour, row, minutes, self._stops.get(name, (None, 0.0)))
                self._touched.add(name)
            if not 0 <= now - self._written < WRITE_EVERY:  # A last time that is still to come is from a clock that was ahead.
                self._written = now
                self.flush()

    def _meet(self, db: sqlite3.Connection, rows: list[dict[str, Any]], now: float) -> None:
        """Note servers that are new, and what is another version or size than it was."""
        answers = any(row.get("kind") == "slurm" for row in rows)
        if answers or self._slurm_at is None:
            self._slurm_at = now
        silent = not answers and now - self._slurm_at < SLURM_GONE
        for row in rows:
            name, kind = row["name"], str(row.get("kind") or "")
            number = self._number_of(db, name, kind, now)
            known = self._known[name]
            old = known["about"]
            stays = silent and known["kind"] == "slurm" and kind != "slurm"
            new = {**old, **{key: value for key, value in (row.get("about") or {}).items() if value not in (None, "", 0, {}) and not (stays and key in SIZES and old.get(key))}}
            new["versions"] = {**(old.get("versions") or {}), **(new.get("versions") or {})}
            if new != old:
                for what in SIZES if kind == known["kind"] else ():  # Slurm and the server itself measure the same memory differently.
                    if what == "gpus" and old.get(what) == row.get("slices"):
                        continue  # Older versions took every slice of a card for a card. Nobody changed anything on the server.
                    # What the kernel leaves of the memory is a little more or less in every version of it.
                    if old.get(what) and (abs(new[what] - old[what]) > old[what] / 50 if what == "memory_mb" else new[what] != old[what]):
                        db.execute("INSERT INTO changes VALUES (?, ?, ?, ?, ?)", (now, name, what, str(old[what]), str(new[what])))
                for what, version in new["versions"].items():
                    before = (old.get("versions") or {}).get(what)
                    if before and before != version:
                        db.execute("INSERT INTO changes VALUES (?, ?, ?, ?, ?)", (now, name, what, before, version))
                known["about"] = new
                db.execute("UPDATE servers SET about = ? WHERE id = ?", (json.dumps(new, ensure_ascii=False), number))
            if kind and kind != known["kind"] and not stays:
                known["kind"] = kind
                db.execute("UPDATE servers SET kind = ? WHERE id = ?", (kind, number))
            known["last"] = now
            if row.get("uptime") is not None:
                self._note_start(db, name, row["uptime"], now)

    def _note_start(self, db: sqlite3.Connection, name: str, uptime: float, now: float) -> None:
        """Write down when this server was started. A clock of D-aquila that is wrong, or put right, makes no start: then the server runs for as long as before."""
        at, started = self.steady(), now - uptime
        one = self._starts.get(name)
        if one is None:
            one = self._starts[name] = Start(db.execute("SELECT MAX(time) FROM starts WHERE server = ?", (name,)).fetchone()[0])
        elif uptime < one.uptime + at - one.at - SAME_START:
            one.again = True
        one.uptime, one.at = uptime, at
        if one.known is None or abs(started - one.known) > SAME_START:
            there = db.execute("SELECT time FROM starts WHERE server = ? AND time BETWEEN ? AND ? ORDER BY time DESC LIMIT 1", (name, started - SAME_START, started + SAME_START)).fetchone()
            if not there:
                self._note_another_start(db, name, one, started)
                return
            if one.written not in {None, there[0]} and not one.again:  # The clock is right again, and this is the start from before.
                db.execute("DELETE FROM starts WHERE server = ? AND time = ?", (name, one.written))
                one.written = None
            one.known, one.moved = there[0], False
        one.compared, one.again, one.waits = True, False, None

    @staticmethod
    def _note_another_start(db: sqlite3.Connection, name: str, one: Start, started: float) -> None:
        """It counts only when it stays the same for a while."""
        if one.waits is None or abs(started - one.waits) > SAME_START:
            one.waits, one.since = started, one.at
        if one.at - one.since < (SEEN_START if one.again else SAME_START):
            return
        # At the first look it may have been started while D-aquila was off. One before the known start only tells that the clock is behind.
        if one.again or one.known is None or not one.compared and started > one.known:
            db.execute("INSERT OR IGNORE INTO starts VALUES (?, ?)", (name, started))
            one.written, one.sure = started, math.inf if one.moved else one.at + 3600
        elif one.written is not None and one.at < one.sure:
            db.execute("UPDATE starts SET time = ? WHERE server = ? AND time = ?", (started, name, one.written))
            one.written, one.sure, one.moved = started, one.at + 3600, False
        else:
            one.moved = True
        one.known, one.compared, one.again, one.waits = started, True, False, None

    def starts(self, begin: float, end: float, servers: Collection[str] | None = None) -> list[tuple[str, float]]:
        """When which server was started. The first one that is written down can be from before D-aquila."""
        which, names = one_of_them("server", servers)
        return self.read(f"SELECT server, time FROM starts WHERE time >= ? AND time < ?{which} ORDER BY time", (begin, end, *names))

    def flush(self) -> None:
        """Write down the hours that are only in memory."""
        with self._lock:
            if not self._touched or self._day is None:
                return
            day, names = self._day.isoformat(), [name for name in self._touched if name in self._ids]

            def work(db: sqlite3.Connection) -> bool:
                db.executemany("INSERT OR REPLACE INTO hours VALUES (?, ?, ?)", [(day, self._ids[name], packed(self._today[name])) for name in names])
                db.executemany("UPDATE servers SET last = ? WHERE id = ?", [(self._known[name]["last"], self._ids[name]) for name in names])
                return True

            if self.write(work):
                self._touched.clear()

    def fill(self, day: date, found: dict[str, Cells], kinds: dict[str, str] | None = None) -> None:
        """Hours that others remember. What D-aquila saw itself stays."""
        begin, end = start_of(day, self.zone), start_of(day + timedelta(days=1), self.zone)

        def work(db: sqlite3.Connection) -> None:
            for name, more in found.items():
                if not any(value is not None for values in more.values() for value in values):
                    continue
                number = self._number_of(db, name, (kinds or {}).get(name, ""), begin)
                known = self._known[name]
                if not known["kind"] and (kinds or {}).get(name):
                    known["kind"] = kinds[name]
                    db.execute("UPDATE servers SET kind = ? WHERE id = ?", (known["kind"], number))
                if day == self._day and name in self._today:
                    if filled_in(self._today[name], more):
                        self._touched.add(name)
                else:
                    cells = self._load(db, day, name)
                    if filled_in(cells, more):
                        db.execute("INSERT OR REPLACE INTO hours VALUES (?, ?, ?)", (day.isoformat(), number, packed(cells)))
                if begin < known["first"] or end > known["last"]:
                    known["first"], known["last"] = min(begin, known["first"]), max(min(end, time.time()), known["last"])
                    db.execute("UPDATE servers SET first = ?, last = ? WHERE id = ?", (known["first"], known["last"], number))

        with self._lock:
            self.write(work)

    def hours(self, begin: date, end: date) -> Iterator[tuple[date, str, Cells]]:
        """Day, server and its 24 hours, a month at a time so that a year does not stand in memory as a whole."""
        self.flush()
        while begin <= end:
            until = min(begin + timedelta(days=30), end)
            for day, name, data in self.read("SELECT day, name, data FROM hours JOIN servers ON id = server WHERE day >= ? AND day <= ? ORDER BY day", (begin.isoformat(), until.isoformat())):
                yield date.fromisoformat(day), name, unpacked(data)
            begin = until + timedelta(days=1)

    def lines(self, name: str, start: float, step: int, count: int, only: Iterable[str] | None = None) -> dict[str, list[float | None]]:
        """One number of every server at even distances, for a graph: the mean of the hours in each step, or the highest one of what is in HIGHEST.

        A step that is shorter than an hour has the number of its hour. Then only hours count in which the server was on all the time: nobody knows any
        more in which minutes of the others it was off, and the graph would show a number there.
        only: the names of the servers that somebody wants to see. The others are not even read.
        """
        self.flush()
        wanted = None if only is None else sorted(only)
        whole, highest = step < 3600, name in HIGHEST
        sums: dict[str, tuple[list[int], list[int]]] = {}  # What the hours of each step make together, and how many they are.
        day, last = day_of(start, self.zone), day_of(start + step * count - 1, self.zone)
        while day <= last:
            until = min(day + timedelta(days=30), last)
            which = "" if wanted is None else f" AND name IN ({', '.join('?' * len(wanted))})"
            rows = self.read(f"SELECT day, name, data FROM hours JOIN servers ON id = server WHERE day >= ? AND day <= ?{which}", (day.isoformat(), until.isoformat(), *(wanted or ())))
            days = [day + timedelta(days=more) for more in range((until - day).days + 1)]
            places = {one.isoformat(): [(hour, place) for hour, span in enumerate(hours_of(one, self.zone)) for place in steps_of(*span, start, step, count)] for one in days}
            for one, server, data in rows:
                values, up = one_of(data, name), one_of(data, "up") if whole else None
                if server not in sums:
                    sums[server] = ([0] * count, [0] * count)
                total, number = sums[server]
                for hour, place in places[one]:
                    value = values[hour]
                    if value != UNKNOWN and (up is None or up[hour] >= WHOLE_HOUR * SCALE):
                        total[place] = max(total[place], value) if highest and number[place] else total[place] + value
                        number[place] += 1
            day = until + timedelta(days=1)
        return {server: [round(value / SCALE / (1 if highest else known), 2) if known else None for value, known in zip(*both)] for server, both in sums.items() if any(both[1])}

    def servers(self) -> dict[str, dict[str, Any]]:
        self.read("SELECT 1")
        with self._lock:
            return {name: dict(known) for name, known in self._known.items()}

    def first_day(self) -> str | None:
        rows = self.read("SELECT MIN(day) FROM hours")
        return rows[0][0] if rows else None

    # --- problems ---

    def keep_troubles(self, rows: Iterable[dict[str, Any]], now: float) -> None:
        """What alerts.ProblemBook.history() gives. One that goes on has no end yet."""
        rows = list(rows)

        def work(db: sqlite3.Connection) -> None:
            open_ones = {tuple(key): seen for *key, seen in db.execute("SELECT kind, place, since, seen FROM troubles WHERE ended IS NULL")}
            ends = {tuple(key): ended for *key, ended in db.execute("SELECT kind, place, since, ended FROM troubles NATURAL JOIN latest")}
            for row in rows:
                if "was" in row:  # The clock was behind when it was written down.
                    for table in ("troubles", "stories", "latest", "shared", "dropped"):
                        db.execute(f"DELETE FROM {table} WHERE kind = ? AND place = ? AND since = ?", (row["kind"], row["place"], row["was"]))
            for row in rows:
                key, ended = (row["kind"], row["place"], row["since"]), row["ended"]
                if key in ends:
                    ended = ends[key]
                elif ended is not None and ended - open_ones.get(key, ended) > UNSEEN:
                    # It was over when D-aquila came back. When it ended nobody saw, only that it was still there at the last look.
                    db.execute("INSERT OR REPLACE INTO latest VALUES (?, ?, ?, ?)", (*key, ended))
                    ended = open_ones[key]
                db.execute(
                    "INSERT INTO troubles VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT DO UPDATE SET ended = excluded.ended, seen = excluded.seen, title = excluded.title, detail = excluded.detail"
                    " WHERE ended IS NOT excluded.ended OR title != excluded.title OR detail != excluded.detail OR (excluded.ended IS NULL AND excluded.seen - seen > 600)",
                    (*key, ended, max(now, row["since"]), server_in_trouble(row), str(row["title"])[:200], str(row["detail"])[:500]),  # Right after a start the clock can be years behind, see alerts.CLOCK_IS_RIGHT_AFTER.
                )
                db.executemany("INSERT OR IGNORE INTO shared VALUES (?, ?, ?, ?)", [(*key, server) for server in row.get("servers", ())])
                if row.get("how"):
                    db.execute("INSERT OR REPLACE INTO dropped VALUES (?, ?, ?, ?)", (*key, row["how"]))
                else:
                    db.execute("DELETE FROM dropped WHERE kind = ? AND place = ? AND since = ?", key)
            there = {(row["kind"], row["place"], row["since"]) for row in rows}
            # The clock was ahead when these were written down. Now they stand there with their right time as well, and the ones that are over lasted just as long.
            lasted: dict[tuple[str, str], list[float | None]] = {}
            for row in rows:
                lasted.setdefault((row["kind"], row["place"]), []).append(None if row["ended"] is None else row["ended"] - row["since"])
            for *key, ended in db.execute("SELECT kind, place, since, ended FROM troubles WHERE since > ? AND since < ?", (now, now + PAST_DAYS * 86400)).fetchall():
                if tuple(key) not in there and any(ended is None or one is not None and abs(ended - key[2] - one) < 1e-5 for one in lasted.get((key[0], key[1]), ())):
                    db.execute("DELETE FROM troubles WHERE kind = ? AND place = ? AND since = ?", key)
            # Nobody knows about these any more, for example because the server was taken away. They ended when they were seen last.
            for key in db.execute("SELECT kind, place, since FROM troubles WHERE ended IS NULL").fetchall():
                if key not in there:
                    db.execute("UPDATE troubles SET ended = seen WHERE kind = ? AND place = ? AND since = ?", key)
                    db.execute("INSERT OR REPLACE INTO dropped VALUES (?, ?, ?, 'unknown')", key)

        self.write(work)

    def troubles(self, begin: float, end: float, servers: Collection[str] | None = None) -> list[dict[str, Any]]:
        """latest: nobody saw it end. It was still there at "ended", and over at "latest". servers: only what these had, alone or together with others."""
        names = ("kind", "place", "since", "ended", "server", "title", "detail", "latest")
        which, wanted = one_of_them("server", servers)
        if servers is not None:
            which, wanted = f" AND (1{which} OR (kind, place, since) IN (SELECT kind, place, since FROM shared WHERE 1{which}))", wanted * 2
        return [dict(zip(names, row)) for row in self.read(f"SELECT {', '.join(names)} FROM troubles NATURAL LEFT JOIN latest WHERE since < ? AND (ended IS NULL OR ended > ?){which} ORDER BY since", (end, begin, *wanted))]

    def names_of(self, is_it: Callable[[str], bool]) -> list[str]:
        """Every name under which something about one server stands here."""
        tables = " UNION ".join(f"SELECT server FROM {table}" for table in ("troubles", "shared", "slurm", "changes", "starts", "swaps"))
        return [name for (name,) in self.read(tables) if name and is_it(name)]

    def ends(self, begin: float) -> list[tuple[str, str, str, float, str]]:
        """Kind, place, server, when, and how each problem ended since then: "" when it was well again, "gone" when only the alarm ended (accepted, no longer watched, taken off a list), "unknown" when nobody could say anything for too long.

        That stands in a table of its own, because an older version of D-aquila knows the columns of the problems.
        """
        return [(*about, how or "") for *about, how in self.read(
            "SELECT kind, place, server, COALESCE(latest, ended), how FROM troubles NATURAL LEFT JOIN latest NATURAL LEFT JOIN dropped WHERE COALESCE(latest, ended) >= ?", (begin,))]

    def keep_stories(self, rows: Iterable[dict[str, Any]]) -> None:
        """What alerts.ProblemBook.stories() gives: what people did about each problem. Beside the problems, because an older version of D-aquila knows their columns."""
        values = [(row["kind"], row["place"], row["since"], json.dumps(row["story"], ensure_ascii=False)) for row in rows]
        self.write(lambda db: db.executemany("INSERT INTO stories VALUES (?, ?, ?, ?) ON CONFLICT DO UPDATE SET data = excluded.data WHERE data != excluded.data", values))

    # --- what Slurm remembers of its nodes ---

    def keep_slurm(self, rows: Iterable[tuple[str, float, float | None, str, str]]) -> None:
        rows = list(rows)
        self.write(lambda db: db.executemany("INSERT OR REPLACE INTO slurm VALUES (?, ?, ?, ?, ?)", rows))

    def slurm(self, begin: float, end: float, servers: Collection[str] | None = None) -> list[dict[str, Any]]:
        names = ("server", "since", "ended", "state", "reason")
        which, wanted = one_of_them("server", servers)
        return [dict(zip(names, row)) for row in self.read(f"SELECT server, since, ended, state, reason FROM slurm WHERE since < ? AND (ended IS NULL OR ended > ?){which} ORDER BY server, since", (end, begin, *wanted))]

    # --- storage and disks ---

    def keep_storage(self, day: date, rows: Iterable[dict[str, Any]], again: bool = True) -> None:
        """again: a later look at the same day counts more."""
        values = [(day.isoformat(), row["place"], row["label"], row["kind"], row["total"], row["used"]) for row in rows if row["total"]]
        self.write(lambda db: db.executemany(f"INSERT OR {'REPLACE' if again else 'IGNORE'} INTO storage VALUES (?, ?, ?, ?, ?, ?)", values))

    def mend_storage(self, rows: Iterable[dict[str, Any]]) -> None:
        """Bring the days that an older version wrote down in line with those of today. rows: what is there now, with "size", the whole of the disk.

        They have the whole size as the total, also what only root may use, so that they were less full than every screen said. And a folder on a disk
        that has another folder as well was a second storage.
        """
        rows = [row for row in rows if row["total"]]

        def work(db: sqlite3.Connection) -> None:
            # The days before the first look of the ledger were filled in together, in the first of these rows. There the room of root counts as used on top.
            before = db.execute("SELECT COALESCE(MAX(day), '') FROM (SELECT day FROM filled WHERE kind = 'storage' ORDER BY rowid LIMIT 30)").fetchone()[0]
            for row in rows:
                size, total = row.get("size") or 0, row["total"]
                if size > total:
                    # Out of the graphs came percent of the wrong total. Only such a number of bytes is not a whole one.
                    db.execute("UPDATE storage SET total = ?, used = CASE WHEN used != CAST(used AS INTEGER) THEN used * ? / ? WHEN day <= ? THEN MAX(0, used - ?) ELSE MIN(used, ?) END WHERE place = ? AND total = ?", (total, total, size, before, size - total, total, row["place"], size))
            here = {row["place"] for row in rows}
            others = [place for (place,) in db.execute("SELECT DISTINCT place FROM storage") if place not in here | self._apart]
            days_of = {place: {day: (total, used) for day, total, used in db.execute("SELECT day, total, used FROM storage WHERE place = ?", (place,))} for place in (*others, *here)} if others else {}
            for place in others:
                if any(all(day in days_of[one] and same_disk(numbers, days_of[one][day]) for day, numbers in days_of[place].items()) for one in here):
                    db.execute("DELETE FROM storage WHERE place = ?", (place,))
                else:
                    self._apart.add(place)

        if rows:
            self.write(work)

    def storage(self, begin: date, end: date) -> list[dict[str, Any]]:
        names = ("day", "place", "label", "kind", "total", "used")
        return [dict(zip(names, row)) for row in self.read("SELECT day, place, label, kind, total, used FROM storage WHERE day >= ? AND day <= ? ORDER BY day", (begin.isoformat(), end.isoformat()))]

    def keep_disks(self, boxes: Iterable[dict[str, Any]], now: float) -> None:
        """Compare every bay with what was in it: another serial number is another disk."""
        boxes = list(boxes)
        since = self.disks_since(now) if any(box["slots"] for box in boxes) else None

        def work(db: sqlite3.Connection) -> None:
            if since is not None:
                db.execute("INSERT OR IGNORE INTO facts VALUES ('disks_since', ?)", (json.dumps(since),))
            for box in boxes:
                known = {slot: (serial, state, model) for slot, serial, state, model in db.execute("SELECT slot, serial, state, model FROM bays WHERE box = ?", (box["id"],))}
                in_box = {serial for serial, *_ in known.values() if serial}
                for bay in box["slots"]:
                    self._compare_bay(db, box, bay, known.get(bay["slot"]), in_box, now)

        self.write(work)

    def disks_since(self, now: float | None = None) -> float | None:
        """Since when the disks are looked at. Before that nobody knows whether one broke. An older version did not write it down: then it is the first day that was not filled in."""
        if isinstance(since := self.fact("disks_since"), (int, float)):
            return since
        if not self.read("SELECT 1 FROM bays LIMIT 1"):
            return now
        filled = next((day for (day,) in self.read("SELECT MAX(day) FROM (SELECT day FROM filled WHERE kind = 'storage' ORDER BY rowid LIMIT 30)")), None)
        known = [start_of(date.fromisoformat(filled) + timedelta(days=1), self.zone)] if filled else []
        return min(known + [row[0] for row in self.read("SELECT MIN(time) FROM disks") if row[0]], default=now)

    @staticmethod
    def _compare_bay(db: sqlite3.Connection, box: dict[str, Any], bay: dict[str, Any], old: tuple[str, str, str] | None, in_box: set[str], now: float) -> None:
        serial, state = disks.serial_of({"serial": str(bay.get("serial") or "")}), str(bay.get("state") or "unknown")
        if state == "unknown":
            return
        was, before, model = old or ("", "", "")
        what, slot = "", bay.get("called") or bay["slot"]
        if disks.one_serial(serial, was):
            serial = was = max(serial, was, key=len)  # Whoever speaks today may print only the beginning of it.
        elif serial and was and any(disks.one_serial(serial, taken) for taken, in db.execute("SELECT before FROM disks WHERE box = ? AND slot = ? AND what = 'replaced' AND time > ?", (box["id"], slot, now - SAME_CHANGE))):
            return  # The disk from before is back: one of those who know this bay has not looked again since the change.
        # A server that started again can count its disks in another order. Then the disk is known, only its bay is not.
        if serial and was and serial != was and not any(disks.one_serial(serial, other) for other in in_box):
            what = "replaced"
        elif state in {"failed", "warn"} and state != before:
            what = state if old else f"{state}-already"
        elif state in {"ok", "spare"} and before in {"failed", "warn"}:
            what = "well"
        elif state == "empty" and before not in {"", "empty"}:
            what = "taken-out"
        if what:
            db.execute("INSERT INTO disks VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", (now, box["id"], box.get("name") or box["id"], slot, what, str(bay.get("model") or model), serial or was, was if what == "replaced" else "", str(bay.get("why") or "")[:200]))
        if old != (serial or was, state, str(bay.get("model") or model)):
            # An empty bay keeps the number of its last disk, so that the next one is seen as a new one.
            db.execute("INSERT OR REPLACE INTO bays VALUES (?, ?, ?, ?, ?)", (box["id"], bay["slot"], serial or was, state, str(bay.get("model") or model)))

    def disks(self, begin: float, end: float, boxes: Collection[str] | None = None) -> list[dict[str, Any]]:
        names = ("time", "box", "name", "slot", "what", "model", "serial", "before", "why")
        which, wanted = one_of_them("box", boxes)
        return [dict(zip(names, row)) for row in self.read(f"SELECT time, box, name, slot, what, model, serial, before, why FROM disks WHERE time >= ? AND time < ?{which} ORDER BY time", (begin, end, *wanted))]

    # --- jobs, changes, notes ---

    def keep_jobs(self, day: date, summed: dict[str, Any]) -> None:
        self.write(lambda db: db.execute("INSERT OR REPLACE INTO jobs VALUES (?, ?)", (day.isoformat(), zlib.compress(json.dumps(summed, ensure_ascii=False).encode()))))

    def jobs(self, begin: date, end: date) -> dict[date, dict[str, Any]]:
        rows = self.read("SELECT day, data FROM jobs WHERE day >= ? AND day <= ? ORDER BY day", (begin.isoformat(), end.isoformat()))
        return {date.fromisoformat(day): json.loads(zlib.decompress(data)) for day, data in rows}

    def changes(self, begin: float, end: float, servers: Collection[str] | None = None) -> list[dict[str, Any]]:
        names = ("time", "server", "what", "before", "after")
        which, wanted = one_of_them("server", servers)
        return [dict(zip(names, row)) for row in self.read(f"SELECT time, server, what, before, after FROM changes WHERE time >= ? AND time < ?{which} ORDER BY time", (begin, end, *wanted))]

    def note(self, begin: date, end: date) -> dict[str, Any] | None:
        rows = self.read("SELECT text, user, time FROM notes WHERE begin = ? AND until = ?", (begin.isoformat(), end.isoformat()))
        return dict(zip(("text", "user", "time"), rows[0])) if rows else None

    def keep_note(self, begin: date, end: date, text: str, user: str, now: float) -> bool:
        """An empty note takes the old one away."""
        def work(db: sqlite3.Connection) -> bool:
            db.execute("DELETE FROM notes WHERE begin = ? AND until = ?", (begin.isoformat(), end.isoformat()))
            if text:
                db.execute("INSERT INTO notes VALUES (?, ?, ?, ?, ?)", (begin.isoformat(), end.isoformat(), text, user, now))
            return True

        return bool(self.write(work))

    # --- what was filled in, and what is too old ---

    def filled(self, kind: str) -> dict[str, bool]:
        return {day: bool(found) for day, found in self.read("SELECT day, found FROM filled WHERE kind = ?", (kind,))}

    def mark(self, kind: str, day: date, found: bool) -> None:
        self.write(lambda db: db.execute("INSERT OR REPLACE INTO filled VALUES (?, ?, ?)", (kind, day.isoformat(), int(found))))

    def unmark(self, after: date) -> None:
        self.write(lambda db: db.execute("DELETE FROM filled WHERE day > ?", (after.isoformat(),)))

    def _sure(self, now: float) -> float:
        """The time that counts for throwing away. A clock that jumps years ahead must first have gone on like that for two days, or everything would be gone at once."""
        days = self.read("SELECT DISTINCT day FROM hours WHERE day <= ? ORDER BY day DESC LIMIT 1 OFFSET 2", (day_of(now, self.zone).isoformat(),))
        return min(now, start_of(date.fromisoformat(days[0][0]), self.zone) + 3 * 86400) if days else 0.0

    def clean(self, now: float) -> None:
        now = self._sure(now)
        if now < KEEP_DAYS * 86400:
            return  # The first days of a new installation.
        day, moment = (day_of(now, self.zone) - timedelta(days=KEEP_DAYS)).isoformat(), now - KEEP_DAYS * 86400

        def work(db: sqlite3.Connection) -> None:
            for table in ("hours", "storage", "gear", "jobs", "filled"):
                db.execute(f"DELETE FROM {table} WHERE day < ?", (day,))
            db.execute("DELETE FROM services WHERE day < ?", ((day_of(now, self.zone) - timedelta(days=PAST_DAYS)).isoformat(),))
            for table in ("troubles", "slurm"):
                db.execute(f"DELETE FROM {table} WHERE ended < ?", (moment,))
            db.execute("DELETE FROM latest WHERE latest < ?", (moment,))
            db.execute("DELETE FROM works WHERE until < ?", (moment,))
            db.execute("DELETE FROM shared WHERE (kind, place, since) NOT IN (SELECT kind, place, since FROM troubles)")
            for table in ("disks", "changes", "swaps", "starts"):
                db.execute(f"DELETE FROM {table} WHERE time < ?", (moment,))
            for table in ("stories", "dropped"):
                db.execute(f"DELETE FROM {table} WHERE since < ?", (moment - 366 * 86400,))
            # The reports that somebody wrote stay for good, and so does what D-aquila knew about their troubles.
            db.execute("DELETE FROM incident_facts WHERE since < ? AND id NOT IN (SELECT id FROM incidents)", (moment,))

        self.write(work)


def same_disk(one: tuple[float, float], other: tuple[float, float]) -> bool:
    """(total, used) of two places on the same day. Either as much is used or as much is left: one of them may count what only root may use."""
    whole = max(one[0], other[0])
    return min(one[0], other[0]) > whole * 0.7 and (abs(one[1] - other[1]) <= whole / 1e5 or abs((one[0] - one[1]) - (other[0] - other[1])) <= whole / 1e5)


OF_A_NAME = re.compile("의$")


def in_title(title: str) -> str:
    """The name that a title begins with. Some begin with what is broken."""
    word = OF_A_NAME.sub("", title.split(" ")[0])
    return "" if word in {"NFS", "GPU", "BeeGFS", "Lustre"} else word


def server_in_trouble(row: dict[str, Any]) -> str:
    """The server that a problem belongs to. Its place can be an address, a folder or the number of a bay."""
    if row.get("server"):
        return str(row["server"])
    kind, place, title = row["kind"], str(row["place"]), str(row["title"])
    if kind in {"gpu.failed", "link.down", "clock.wrong", "gear.down", "gear.failed", "ups.power", "service.down", "service.certificate", "task.late", "task.failed", "kube.down", "kube.node", "kube.pod", *inside.KINDS}:
        return str(row.get("server") or "")
    if kind in {"node.down", "node.drain", "gpu.hot"}:
        return re.sub(" (weak|severe)$", "", place)
    if kind in {"disk.failed", "target.down", "server.down", "storage.down", "part.failed"} and not title.startswith("/") and not place.startswith(("share ", inside.SEVERAL)):
        return in_title(title)
    return ""


# ---------------------------------------------------------------------------
# What Slurm remembers
# ---------------------------------------------------------------------------


def condition_of(state: str) -> str | None:
    """Sort the state of a node as Slurm wrote it into its accounting, like alerts.node_condition does with what it says now. None: the node only slept to save power."""
    text = state.upper()
    if re.search("MAINT|REBOOT|PLANNED", text):
        return "planned"
    # With FAIL, ERROR or INVAL the server is on and Slurm gives it no jobs, for example because a GPU is missing.
    if re.search("DOWN|RESP|UNKNOWN", re.sub(r"POWER(ED|ING)?_DOWN", "", text)):
        return "down"
    return None if "POWER" in text else "drained"


def when(text: str, zone: tzinfo | None) -> float | None:
    """A time of Slurm in seconds. "Unknown" and "None" are none."""
    match = re.fullmatch(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:([+-]\d\d):?(\d\d))?", text.strip())
    if not match:
        return None
    try:
        if match[2]:
            return datetime.fromisoformat(f"{match[1]}{match[2]}:{match[3]}").timestamp()
        return datetime.fromisoformat(match[1]).replace(tzinfo=zone).timestamp()
    except (ValueError, OverflowError):
        return None


EVENT_FIELDS = "Cluster,ClusterNodes,NodeName,TimeStart,TimeEnd,State,Reason"


def read_events(text: str, zone: tzinfo | None) -> tuple[list[tuple[str, float, float | None, str, str]], list[tuple[float, float | None, str]]]:
    """What "sacctmgr show event" says: the times when nodes were away, and from when to when the cluster had which nodes."""
    events, periods = [], []
    for line in text.splitlines():
        parts = line.split("|", 6)
        if len(parts) < 7:
            continue
        _cluster, nodes, name, begin, end, state, reason = parts
        since, ended = when(begin, zone), when(end, zone)
        if since is None:
            continue
        if name:
            events.append((name, since, ended, state[:60], reason.strip().rstrip("|")[:300]))
        elif nodes:
            periods.append((since, ended, nodes))
    return events, sorted(periods, key=lambda row: row[0])


def slurm_minutes(day: date, zone: tzinfo | None, periods: Iterable[tuple[float, float | None, str]], events: Iterable[dict[str, Any]], now: float) -> dict[str, Cells]:
    """How long each node was usable in every hour of a day, by the accounting alone."""
    hours, nodes = hours_of(day, zone), {}
    begin, end = hours[0][0], min(hours[-1][1], now)
    for since, until, names in periods:
        if since < end and (until is None or until > begin):
            for name in expand_hosts(names):
                nodes.setdefault(name, []).append((since, until or now))
    away: dict[str, list[tuple[float, float, str]]] = {}
    for event in events:
        condition = condition_of(event["state"])
        if condition:
            away.setdefault(event["server"], []).append((event["since"], event["ended"] or now, condition))
    found: dict[str, Cells] = {}
    for name, there in nodes.items():
        cells = {field: [None] * 24 for field in ("seen", *OF_SLURM)}
        for hour, (first, last) in enumerate(hours):
            known = sum(overlap(first, min(last, now), since, until) for since, until in there) / 60
            if known < 1:
                continue
            spent: Counter[str] = Counter()
            for since, until, condition in away.get(name, ()):
                spent[condition] += overlap(first, last, since, until) / 60
            spent["usable"] = max(0.0, known - sum(spent.values()))
            cells["seen"][hour] = known
            for field in OF_SLURM:
                cells[field][hour] = min(spent[field], known)
        found[name] = cells
    return found


# The last one has no edge. Seconds.
WAITS = (60, 600, 3600, 6 * 3600, 86400)
LENGTHS = (600, 3600, 6 * 3600, 86400, 3 * 86400)
# How many cores, nodes or graphics cards at most.
CORES = (1, 8, 32, 128, 512)
NODES = (1, 4, 16, 64)
CARDS = (0, 1, 4, 8, 32)
JOB_FIELDS = "User,Account,Partition,State,NNodes,AllocCPUS,AllocTRES,Submit,Eligible,Start,End"


def step_of(value: float, edges: tuple[int, ...]) -> int:
    return next((place for place, edge in enumerate(edges) if value <= edge), len(edges))


def cards_of(tres: str) -> int:
    whole = re.search(r"(?:^|,)gres/gpu=(\d+)", tres)
    return int(whole[1]) if whole else sum(int(count) for count in re.findall(r"(?:^|,)gres/gpu:[^=,]+=(\d+)", tres))


def sum_jobs(text: str, begin: float, end: float, zone: tzinfo | None) -> dict[str, Any]:
    """The jobs of one day. One that ran over several days gives each of them its part of the work, and counts on the day it ended."""
    rows: dict[tuple[str, str, str, str], list[float]] = {}
    tables = {"waits": [0] * (len(WAITS) + 1), "lengths": [0] * (len(LENGTHS) + 1)}
    sizes = {name: [[0, 0.0] for _ in range(len(edges) + 1)] for name, edges in (("cores", CORES), ("nodes", NODES), ("cards", CARDS))}
    for line in text.splitlines():
        parts = line.split("|")
        if len(parts) != 11:
            continue
        user, account, partition, state, nodes, cores, tres, submit, eligible, start, stop = parts
        started, ended, asked = when(start, zone), when(stop, zone), when(submit, zone)
        words = state.lower().split()
        count = [int(number) if number.isdigit() else 0 for number in (nodes, cores)]
        cards = cards_of(tres)
        seconds = overlap(begin, end, started, ended or end) if started is not None else 0.0
        over = ended is not None and begin <= ended < end
        began = started is not None and begin <= started < end and bool(count[1])
        if not seconds and not over and not began:
            continue
        row = rows.setdefault((user[:64], account[:64], partition[:64], words[0].rstrip("+") if words else "unknown"), [0, 0, 0, 0, 0, 0])
        row[0] += over
        for place, size in ((1, count[0]), (2, count[1]), (3, cards)):
            row[place] += seconds * size
        if began and asked is not None:
            waited = max(0.0, started - max(asked, min(when(eligible, zone) or asked, started)))
            row[4] += waited
            row[5] += 1
            tables["waits"][step_of(waited, WAITS)] += 1
        if over and started is not None and count[1]:
            tables["lengths"][step_of(ended - started, LENGTHS)] += 1
            for name, size, edges in (("cores", count[1], CORES), ("nodes", count[0], NODES), ("cards", cards, CARDS)):
                sizes[name][step_of(size, edges)][0] += 1
        if count[1]:
            for name, size, edges in (("cores", count[1], CORES), ("nodes", count[0], NODES), ("cards", cards, CARDS)):
                sizes[name][step_of(size, edges)][1] += round(seconds * count[1])
    return {"rows": [[*key, *(round(value) for value in values)] for key, values in rows.items()], **tables, **sizes}


# What "sreport cluster utilization" calls the parts of the time, and what they are called here.
SHARES = {"Allocated": "given", "Down": "down", "PLND Down": "planned", "Idle": "idle", "Planned": "kept", "Reserved": "kept", "Reported": "all"}


def read_shares(text: str) -> dict[str, dict[str, float]]:
    """How much of the cores and cards Slurm gave to jobs, in seconds. The columns have other names in other versions."""
    found: dict[str, dict[str, float]] = {}
    columns: list[str] = []
    for line in text.splitlines():
        parts = [part.strip() for part in line.split("|")]
        if parts[0] == "Cluster":
            columns = parts
        elif columns and len(parts) == len(columns):
            row = dict(zip(columns, parts))
            name = {"cpu": "cpu", "gres/gpu": "gpu"}.get(row.get("TRES Name", "cpu"))
            values = {ours: float(row[theirs].split("(")[0]) for theirs, ours in SHARES.items() if re.fullmatch(r"[\d.]+(\(.*\))?", row.get(theirs, ""))}
            if name and values.get("all"):
                found[name] = values
    return found


# ---------------------------------------------------------------------------
# The two threads
# ---------------------------------------------------------------------------


@dataclass
class Sources:
    """Who knows something. Each may raise: then this part is not known for now."""

    servers: Callable[[], list[dict[str, Any]]]
    troubles: Callable[[], list[dict[str, Any]]]
    storage: Callable[[], list[dict[str, Any]]]
    disks: Callable[[], list[dict[str, Any]]]
    # The numbers of the graphs from begin to end: {server: hours}.
    graphs: Callable[[date], dict[str, Cells]]
    # The same from Prometheus.
    prometheus: Callable[[date], dict[str, Cells]]
    # The storage in the past, a list for each day.
    old_storage: Callable[[date, date], dict[date, list[dict[str, Any]]]]
    # A question to Slurm and how long it may take. Raises when there is no answer.
    slurm: Callable[[list[str], int], str]
    # What people did about the problems, see alerts.ProblemBook.stories().
    stories: Callable[[], list[dict[str, Any]]] = list
    # Who writes something into the ledger beside this, at every look. See gear_days.py.
    beside: Mapping[str, Callable[[float], None]] = field(default_factory=dict)


class Keeper:
    """Looks at the cluster every minute, and fills in the past beside it. What goes wrong is only missing later."""

    def __init__(self, ledger: Ledger, sources: Sources) -> None:
        self.ledger = ledger
        self.sources = sources
        self._due: dict[str, float] = {}
        self._said: set[str] = set()
        self.past = Past(ledger, sources)

    def _try(self, name: str, work: Callable[[], None]) -> None:
        try:
            work()
            self._said.discard(name)
        except Exception:  # noqa: BLE001 - the report must never take the monitoring down.
            if name not in self._said:
                log.exception("Could not note for the report: %s", name)
            self._said.add(name)

    def _now_and_then(self, name: str, now: float, every: float) -> bool:
        if now < self._due.get(name, 0) <= now + every:  # One that lies further ahead is from a clock that was wrong.
            return False
        self._due[name] = now + every
        return True

    def look(self, now: float | None = None) -> None:
        now = time.time() if now is None else now
        self._try("servers", lambda: self.ledger.add(self.sources.servers(), now))
        self._try("troubles", lambda: self.ledger.keep_troubles(self.sources.troubles(), now))
        self._try("stories", lambda: self.ledger.keep_stories(self.sources.stories()))
        for name, write in self.sources.beside.items():
            self._try(name, lambda write=write: write(now))
        if self._now_and_then("disks", now, DISKS_EVERY):
            self._try("disks", lambda: self.ledger.keep_disks(self.sources.disks(), now))
        if self._now_and_then("storage", now, STORAGE_EVERY):
            self._try("storage", lambda: self._look_at_storage(now))
        if self._now_and_then("clean", now, 86400):
            self.ledger.clean(now)

    def _look_at_storage(self, now: float) -> None:
        rows = self.sources.storage()
        self.ledger.mend_storage(rows)
        self.ledger.keep_storage(day_of(now, self.ledger.zone), rows)

    def start(self) -> None:
        def look() -> None:
            while True:
                time.sleep(LOOK_EVERY - time.time() % LOOK_EVERY)
                self.look()

        def fill() -> None:
            time.sleep(20)  # The page and the first look come first.
            while True:
                began = time.monotonic()
                rest = 60.0
                try:
                    busy = self.past.step()
                    # Whoever answers slowly is asked less often. Nobody waits for the past.
                    rest = min(max(0.5, 2 * (time.monotonic() - began)), 60) if busy else 600
                    self._said.discard("past")
                except Exception:  # noqa: BLE001
                    if "past" not in self._said:
                        log.exception("Could not fill in the past for the report")
                    self._said.add("past")
                time.sleep(rest)

        threading.Thread(target=look, name="ledger", daemon=True).start()
        threading.Thread(target=fill, name="ledger-past", daemon=True).start()


class Past:
    """Fills in day after day, the newest first, from everybody who still remembers it."""

    KINDS = ("graphs", "slurm", "prometheus", "storage", "jobs")
    REST = 3600
    MOST_TRIES = 3
    # Whoever was away for a night or for some days still has the answer later. So long a day is asked for again, now and then.
    RECENT = 14
    LATER = 6 * 3600

    def __init__(self, ledger: Ledger, sources: Sources) -> None:
        self.ledger = ledger
        self.sources = sources
        self._resting: dict[str, float] = {}
        self._tries: Counter[tuple[str, date]] = Counter()
        self._later: dict[tuple[str, date], float] = {}
        self._done: dict[str, set[str]] = {}
        self._events_at = 0.0
        self._looked = 0.0

    def _newest(self, now: float) -> date:
        """The last day that is over, and that Slurm has summed up."""
        return day_of(now - SETTLED, self.ledger.zone) - timedelta(days=1)

    def _next(self, now: float) -> tuple[str, date] | None:
        newest = self._newest(now)
        best: tuple[str, date] | None = None
        for kind in self.KINDS:
            if now < self._resting.get(kind, 0):
                continue
            if kind not in self._done:
                self._done[kind] = set(self.ledger.filled(kind))
            for back in range(PAST_DAYS):
                day = newest - timedelta(days=back)
                if best and day <= best[1]:
                    break
                if day.isoformat() not in self._done[kind] and now >= self._later.get((kind, day), 0):
                    best = (kind, day)
                    break
        return best

    def step(self, now: float | None = None) -> bool:
        """Fill in one day of one kind. False: there is nothing to do."""
        now = time.time() if now is None else now
        if now < self._looked:  # The clock was ahead until now, and days counted as over that were not. They are asked for again when they are.
            self.ledger.unmark(self._newest(now))
            self._done, self._resting, self._later, self._events_at = {}, {}, {}, 0.0
        self._looked = now
        if self.ledger.trouble:
            self.ledger.read("SELECT 1")
        if now - self._events_at > 3600:
            self._events_at = now
            self.read_events(now)
        chosen = self._next(now)
        if not chosen:
            return False
        kind, day = chosen
        try:
            found = getattr(self, kind)(day, now)
        except Exception as exc:  # noqa: BLE001 - whoever is asked may be away, or may never have been there.
            log.debug("Nothing for the ledger from %s for %s: %s", kind, day, exc)
            self._tries[chosen] += 1
            if self._tries[chosen] < self.MOST_TRIES or not any(self.ledger.filled(kind).values()):
                self._resting[kind] = now + self.REST
            elif day_of(now, self.ledger.zone) - day <= timedelta(days=self.RECENT):
                self._later[chosen] = now + self.LATER  # The older days need not wait for it.
            else:
                self._mark(kind, day, False)  # The others were answered. This day is too much for whoever is asked.
            return True
        self._later.pop(chosen, None)
        self._mark(kind, day, found)
        return True

    def _mark(self, kind: str, day: date, found: bool) -> None:
        self._done[kind].add(day.isoformat())
        self.ledger.mark(kind, day, found)

    def graphs(self, day: date, _now: float) -> bool:
        found = self.sources.graphs(day)
        self.ledger.fill(day, found)
        return bool(found)

    def prometheus(self, day: date, _now: float) -> bool:
        found = self.sources.prometheus(day)
        self.ledger.fill(day, found)
        return bool(found)

    def storage(self, day: date, _now: float) -> bool:
        """Asked for a month at a time, because one number for each day is little."""
        begin = day - timedelta(days=29)
        found = self.sources.old_storage(begin, day)
        for one, rows in found.items():
            self.ledger.keep_storage(one, rows, again=False)
        for back in range(1, 30):
            if (day - timedelta(days=back)).isoformat() not in self._done["storage"]:
                self._mark("storage", day - timedelta(days=back), day - timedelta(days=back) in found)
        return day in found

    def read_events(self, now: float) -> None:
        """Everything that Slurm knows about nodes that were away. It is little, so it is asked for at once."""
        known = self.ledger.read("SELECT MIN(COALESCE(ended, since)), COUNT(*) FROM slurm WHERE ended IS NULL OR ended > ?", (now - 3 * 86400,))
        begin = now - PAST_DAYS * 86400 if self.ledger.fact("slurm_periods") is None else min(now - 3 * 86400, known[0][0] or now if known else now)
        try:
            text = self.sources.slurm(["sacctmgr", "-n", "-P", "show", "event", f"start={self._local(begin)}", f"format={EVENT_FIELDS}"], 60)
        except Exception as exc:  # noqa: BLE001 - most clusters without accounting end here.
            self.ledger.remember("accounting", {"ok": False, "why": said(exc)})
            return
        events, periods = read_events(text, self.ledger.zone)
        # Before the accounting there were nodes as well, but nobody wrote down which.
        kept = {row[0]: row for row in self.ledger.fact("slurm_periods") or []} | {row[0]: row for row in periods}
        self.ledger.keep_slurm(events)
        self.ledger.remember("slurm_periods", [kept[since] for since in sorted(kept)][-2000:])
        self.ledger.remember("accounting", {"ok": True, "why": ""})

    def slurm(self, day: date, now: float) -> bool:
        periods = self.ledger.fact("slurm_periods")
        if not periods:
            raise LookupError("no accounting")
        begin, end = start_of(day, self.ledger.zone), start_of(day + timedelta(days=1), self.ledger.zone)
        found = slurm_minutes(day, self.ledger.zone, [tuple(row) for row in periods], self.ledger.slurm(begin, end), now)
        # A server that Slurm has in its list but that is not there for jobs, such as one to sign in, counts by whether it is on.
        others = {name for name, known in self.ledger.servers().items() if known["kind"] in BESIDE_SLURM}
        found = {name: cells for name, cells in found.items() if name not in others}
        self.ledger.fill(day, found, dict.fromkeys(found, "slurm"))
        return bool(found)

    def jobs(self, day: date, now: float) -> bool:
        begin, end = start_of(day, self.ledger.zone), start_of(day + timedelta(days=1), self.ledger.zone)
        span = (self._local(begin), self._local(end))
        try:
            text = self.sources.slurm(["sacct", "-a", "-X", "-n", "-P", "-S", span[0], "-E", span[1], f"--format={JOB_FIELDS}"], 90)
        except Exception as exc:
            self.ledger.remember("accounting", {"ok": False, "why": said(exc)})
            raise
        summed = sum_jobs(text, begin, end, self.ledger.zone)
        try:
            summed["shares"] = read_shares(self.sources.slurm(["sreport", "-P", "cluster", "utilization", f"start={span[0]}", f"end={span[1]}", "-t", "seconds", "-T", "cpu,gres/gpu"], 60))
        except Exception:  # noqa: BLE001 - only one table less.
            summed["shares"] = {}
        found = bool(summed["rows"] or summed["shares"])
        if found:
            self.ledger.keep_jobs(day, summed)
        self.ledger.remember("accounting", {"ok": True, "why": ""})
        return found

    def _local(self, moment: float) -> str:
        """The commands of Slurm read a time by the clock of the server."""
        return datetime.fromtimestamp(moment, self.ledger.zone).strftime("%Y-%m-%dT%H:%M:%S")


def said(exc: Exception) -> str:
    return " ".join(str(getattr(exc, "detail", "") or exc).split())[:300]
