"""Keep the numbers of the server and the cluster over time, so the screens can draw graphs.

A sample is taken every 15 seconds and kept for two days. Averages over five minutes are kept
for a quarter of a year, and those over an hour for three years, for the report. Everything is
in one small SQLite file, so graphs survive a restart and do not need Prometheus.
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
from collections import deque
from pathlib import Path
from typing import Any, Callable

import psutil

from backend import network, own_files


INTERVAL = 15
FINE_SECONDS = 2 * 86400
COARSE_STEP = 300
COARSE_SECONDS = 92 * 86400
HOUR = 3600
HOUR_SECONDS = 3 * 366 * 86400
OF_ONE_SERVER = ("watts:", "gear:")  # The ledger keeps the single servers and devices. Here they would make every hour large.
# In a long step the mean says nothing of the minutes in which everything stood still, so the graph has the highest value of these as well.
PEAKS = {
    "cpu", "gpu", "memory", "gpu_memory", "power", "gpu_power", "net_rx", "net_tx", "server_cpu", "server_memory", "server_load1", "server_load5", "server_load15",
    "server_net_rx", "server_net_tx", "server_disk_read", "server_disk_write", "server_cpu_power",
}
HOTTEST = {"gpu_temp", "server_temp"}  # Of a temperature only the highest counts.
PEAK_STEP = 60  # Seconds. In a shorter step the mean and the highest are nearly the same.
RANGES = {"15m": 900, "1h": 3600, "6h": 6 * 3600, "24h": 86400, "7d": 7 * 86400, "30d": 30 * 86400, "90d": 90 * 86400}

log = logging.getLogger("uvicorn.error")


def step_for(begin: float, end: float, points: int, now: float) -> int:
    """Return how many seconds one point of a graph covers."""
    base = INTERVAL if begin >= now - FINE_SECONDS - INTERVAL else COARSE_STEP
    return max(1, math.ceil((end - begin) / points / base)) * base


def period(name: str, begin: float | None, end: float | None, now: float | None = None) -> tuple[float, float]:
    """Turn a choice such as "6h", or two times picked in a graph, into a begin and an end."""
    now = time.time() if now is None else now
    if begin is None or end is None:
        return now - RANGES.get(name, RANGES["6h"]), now
    end = min(max(end, now - COARSE_SECONDS + 300), now)
    return max(min(begin, end - 300), now - COARSE_SECONDS), end


class History:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.Lock()
        self._db: sqlite3.Connection | None = None
        self._cleaned = 0.0
        self.trouble = ""  # Why the last numbers could not be written.

    def _open(self) -> sqlite3.Connection:
        if self._db is None:
            own_files.private_database(self.path)
            try:
                self._db = self._connect()
            except sqlite3.DatabaseError as exc:
                if not own_files.broken_database(exc):
                    raise  # Full, read-only or busy. The file itself is fine.
                # The server went off while the disk was writing. The old file stays for whoever wants to save it.
                log.warning("The numbers of the graphs cannot be read. A new file is started, the old one is %s", self.path.with_suffix(".broken"))
                os.replace(self.path, self.path.with_suffix(".broken"))
                for end in ("-wal", "-shm"):
                    self.path.with_name(self.path.name + end).unlink(missing_ok=True)
                own_files.private_database(self.path)
                self._db = self._connect()
        return self._db

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, check_same_thread=False, timeout=10)
        try:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA synchronous=NORMAL")
            db.execute("CREATE TABLE IF NOT EXISTS fine (t INTEGER PRIMARY KEY, data TEXT NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS coarse (t INTEGER PRIMARY KEY, data TEXT NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS hours (t INTEGER PRIMARY KEY, data TEXT NOT NULL)")
            # The single servers stand by themselves: some hundred of them would make every other question wait, and only one graph needs them.
            db.execute("CREATE TABLE IF NOT EXISTS fine_servers (t INTEGER PRIMARY KEY, data BLOB NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS coarse_servers (t INTEGER PRIMARY KEY, data BLOB NOT NULL)")
            self._missing_hours(db)
            db.commit()
        except BaseException:
            db.close()
            raise
        return db

    def add(self, values: dict[str, float], now: float | None = None) -> None:
        now = time.time() if now is None else now
        clean = {key: round(float(value), 4) for key, value in values.items() if value is not None and math.isfinite(value)}
        servers = {key: clean.pop(key) for key in [key for key in clean if key.startswith(OF_ONE_SERVER)]}
        with self._lock:
            try:
                self._add(self._open(), clean, servers, now)
            except (sqlite3.Error, OSError) as exc:
                self.trouble = str(exc)[:200] or type(exc).__name__
                if self._db is not None:
                    self._db.rollback()
                raise
            self.trouble = ""

    def _add(self, db: sqlite3.Connection, clean: dict[str, float], servers: dict[str, float], now: float) -> None:
        # What was written while the clock was ahead does not count: until that time came, no averages would be made.
        last = db.execute("SELECT MAX(t) FROM fine WHERE t <= ?", (int(now),)).fetchone()[0]
        db.execute("INSERT OR REPLACE INTO fine VALUES (?, ?)", (int(now), json.dumps(clean)))
        if servers:
            db.execute("INSERT OR REPLACE INTO fine_servers VALUES (?, ?)", (int(now), _packed(servers)))
        bucket = int(now) // COARSE_STEP
        if last is not None and last // COARSE_STEP < bucket:
            self._summarise(db, last // COARSE_STEP * COARSE_STEP)
        if last is not None and last // HOUR < int(now) // HOUR:
            self._summarise_hour(db, last // HOUR * HOUR)
        if not 0 <= now - self._cleaned <= 3600:
            today = self._sure(db, int(now))
            for name in ("fine", "fine_servers"):
                db.execute(f"DELETE FROM {name} WHERE t < ?", (today - FINE_SECONDS - COARSE_STEP,))
            for name in ("coarse", "coarse_servers"):
                db.execute(f"DELETE FROM {name} WHERE t < ?", (today - COARSE_SECONDS,))
            db.execute("DELETE FROM hours WHERE t < ?", (today - HOUR_SECONDS,))
            self._cleaned = now
        db.commit()

    @staticmethod
    def _sure(db: sqlite3.Connection, now: int) -> int:
        """The time that counts for throwing away. A clock that jumps years ahead must first have gone on like that for a day, or everything would be gone at once."""
        row = db.execute("SELECT t FROM fine WHERE t <= ? ORDER BY t DESC LIMIT 1 OFFSET ?", (now, 86400 // INTERVAL)).fetchone()
        return min(now, row[0] + 86400 + HOUR) if row else 0

    @staticmethod
    def _summarise(db: sqlite3.Connection, start: int) -> None:
        rows = db.execute("SELECT t, data FROM fine WHERE t >= ? AND t < ?", (start, start + COARSE_STEP)).fetchall()
        averages = _buckets(rows, start, COARSE_STEP, 1)
        if averages:
            db.execute("INSERT OR REPLACE INTO coarse VALUES (?, ?)", (start, json.dumps({key: row[0] for key, row in averages.items()})))
        servers = _buckets(db.execute("SELECT t, data FROM fine_servers WHERE t >= ? AND t < ?", (start, start + COARSE_STEP)).fetchall(), start, COARSE_STEP, 1)
        if servers:
            db.execute("INSERT OR REPLACE INTO coarse_servers VALUES (?, ?)", (start, _packed({key: row[0] for key, row in servers.items()})))

    @staticmethod
    def _summarise_hour(db: sqlite3.Connection, start: int) -> None:
        rows = db.execute("SELECT t, data FROM coarse WHERE t >= ? AND t < ?", (start, start + HOUR)).fetchall()
        averages = {key: row[0] for key, row in _buckets(rows, start, HOUR, 1).items() if not key.startswith(OF_ONE_SERVER)}
        if averages:
            db.execute("INSERT OR REPLACE INTO hours VALUES (?, ?)", (start, json.dumps(averages)))

    def _missing_hours(self, db: sqlite3.Connection) -> None:
        """A version from before the hours were kept has them in its five minutes."""
        for (hour,) in db.execute("SELECT DISTINCT t / ? FROM coarse EXCEPT SELECT t / ? FROM hours", (HOUR, HOUR)).fetchall():
            self._summarise_hour(db, hour * HOUR)

    def read(self, begin: float, end: float, points: int = 360, now: float | None = None) -> dict[str, Any]:
        """Return averages at even distances. A gap, such as while the server was off, is None."""
        now = time.time() if now is None else now
        step = step_for(begin, end, points, now)
        start = int(begin) // step * step + step
        count = max(int(end) - start, 0) // step + 1
        limit = start + count * step
        table = "coarse" if step % COARSE_STEP == 0 and begin < now - FINE_SECONDS - INTERVAL else "fine"
        with self._lock:
            db = self._open()
            rows = db.execute(f"SELECT t, data FROM {table} WHERE t >= ? AND t < ? ORDER BY t", (start, limit)).fetchall()
            if table == "coarse":
                # The five minutes that are not over yet.
                newest = rows[-1][0] + COARSE_STEP if rows else start
                rows += db.execute("SELECT t, data FROM fine WHERE t >= ? AND t < ? ORDER BY t", (max(newest, start), limit)).fetchall()
        cells = _cells(rows, start, step, count)
        highest = {key: [round(most, 3) if number else None for _, number, most in cells[key]] for key in cells if step >= PEAK_STEP and key in PEAKS | HOTTEST}
        series = _means(cells) | {key: line for key, line in highest.items() if key in HOTTEST}
        return {"start": start, "step": step, "count": count, "series": series, **({"peaks": {key: line for key, line in highest.items() if key in PEAKS}} if step >= PEAK_STEP else {})}

    def since(self) -> int | None:
        """When the oldest number that is still there was written down."""
        with self._lock:
            db = self._open()
            return min((when for table in ("fine", "coarse") for when, in db.execute(f"SELECT MIN(t) FROM {table}") if when), default=None)

    def at(self, start: int, step: int, count: int, now: float | None = None, of_servers: bool = False) -> dict[str, list[float | None]]:
        """The numbers at the times of a graph from Prometheus, where a point speaks of the time before it. of_servers: those of single servers as well."""
        now = time.time() if now is None else now
        table = "fine" if start - step >= now - FINE_SECONDS - INTERVAL else "coarse"
        span = (start - step - COARSE_STEP, start + (count - 1) * step)
        with self._lock:
            rows = [row for name in (table, f"{table}_servers")[:2 if of_servers else 1] for row in self._open().execute(f"SELECT t, data FROM {name} WHERE t > ? AND t <= ? ORDER BY t", span)]
        if table == "coarse" and step < COARSE_STEP:
            rows = [(when + later, text) for when, text in rows for later in range(0, COARSE_STEP, step)]
        return _buckets(rows, start - step + 1, step, count)

    def rows(self, since: float) -> list[tuple[int, dict[str, float]]]:
        """Every single look at the numbers since then, oldest first."""
        with self._lock:
            rows = self._open().execute("SELECT t, data FROM fine WHERE t > ? ORDER BY t", (since,)).fetchall()
        return [(when, json.loads(text)) for when, text in rows]

    def hours(self, begin: float, end: float) -> list[tuple[int, dict[str, float]]]:
        """The averages of every hour that began in this time, oldest first."""
        with self._lock:
            rows = self._open().execute("SELECT t, data FROM hours WHERE t >= ? AND t < ? ORDER BY t", (begin, end)).fetchall()
        return [(when, json.loads(text)) for when, text in rows]

    def of_servers(self, begin: float, end: float) -> list[tuple[int, dict[str, float]]]:
        """The averages of five minutes, as far back as they are kept."""
        with self._lock:
            rows, servers = (self._open().execute(f"SELECT t, data FROM {name} WHERE t >= ? AND t < ? ORDER BY t", (begin, end)).fetchall() for name in ("coarse", "coarse_servers"))
        single = dict(servers)
        return [(when, {**json.loads(text), **(_unpacked(single[when]) if when in single else {})}) for when, text in rows]

    def close(self) -> None:
        with self._lock:
            if self._db is not None:
                self._db.close()
                self._db = None


def _packed(values: dict[str, float]) -> bytes:
    """The names of the servers are the same every time, so this takes about a third."""
    return zlib.compress(json.dumps(values).encode(), 1)


def _unpacked(data: str | bytes) -> dict[str, float]:
    return json.loads(zlib.decompress(data) if isinstance(data, bytes) else data)


def _buckets(rows: list[tuple[int, str | bytes]], start: int, step: int, count: int) -> dict[str, list[float | None]]:
    return _means(_cells(rows, start, step, count))


def _means(cells: dict[str, list[list[float]]]) -> dict[str, list[float | None]]:
    return {key: [round(total / number, 3) if number else None for total, number, _ in line] for key, line in cells.items()}


def _cells(rows: list[tuple[int, str | bytes]], start: int, step: int, count: int) -> dict[str, list[list[float]]]:
    """Sum, number and highest of the values in every step."""
    totals: dict[str, list[list[float]]] = {}
    for when, text in rows:
        place = (when - start) // step
        if not 0 <= place < count:
            continue
        for key, value in _unpacked(text).items():
            if (line := totals.get(key)) is None:  # setdefault would build all these cells again for every single value.
                line = totals[key] = [[0.0, 0, -math.inf] for _ in range(count)]
            cell = line[place]
            cell[0] += value
            cell[1] += 1
            if value > cell[2]:
                cell[2] = value
    return totals


def memory_percent() -> float:
    """psutil rounds this to one digit. On a server with a lot of memory that hides what goes on in it."""
    memory = psutil.virtual_memory()
    return 100 * (memory.total - memory.available) / memory.total if memory.total else 0.0


BLOCKS = Path("/sys/block")
LIES_ON_DISKS = re.compile(r"(loop|z?ram|dm-|md|zd|bcache)\d")


def disk_counters() -> dict[str, int]:
    """What the disks of this server count since it started. A volume (LVM, a RAID of Linux, a file that serves as a disk) lies on disks that count the same bytes already."""
    every = psutil.disk_io_counters(perdisk=True) or {}
    if sys.platform == "linux":
        whole = {name: count for name, count in every.items() if (BLOCKS / name.replace("/", "!")).exists()}  # Without the parts of a disk.
        real = {name: count for name, count in whole.items() if (BLOCKS / name.replace("/", "!") / "device").exists()}
        every = real or {name: count for name, count in whole.items() if not LIES_ON_DISKS.match(name)}
    return {key: sum(getattr(count, key) for count in every.values()) for key in ("read_bytes", "write_bytes", "read_count", "write_count")}


def server_counters() -> dict[str, float]:
    """What this server counts since it started."""
    cpu = psutil.cpu_times()
    # Guest time is part of user time on Linux.
    total = sum(cpu) - getattr(cpu, "guest", 0) - getattr(cpu, "guest_nice", 0)
    idle = cpu.idle + getattr(cpu, "iowait", 0)
    disk = disk_counters()
    received, sent = network.counters()
    return {
        "cpu_total": total, "cpu_idle": idle,
        "net_rx": received, "net_tx": sent,
        "disk_read": disk["read_bytes"], "disk_write": disk["write_bytes"],
    }


def rates(before: float, old: dict[str, float], now: float, new: dict[str, float]) -> dict[str, float]:
    """How busy the processors were between two looks, and the bytes per second."""
    seconds = max(now - before, 0.001)
    change = {key: max(new[key] - old[key], 0) for key in new}
    values = {key: change[key] / seconds for key in ("net_rx", "net_tx", "disk_read", "disk_write")}
    if change["cpu_total"] > 0:
        values["cpu"] = min(100.0, 100 * (1 - change["cpu_idle"] / change["cpu_total"]))
    return values


class ServerSampler:
    """Read the load of this server for the graphs. Rates come from the difference to the last call."""

    def __init__(self) -> None:
        self._last: tuple[float, dict[str, float]] | None = None

    def read(self) -> dict[str, float]:
        now, counters = time.monotonic(), server_counters()
        values: dict[str, float] = {"memory": memory_percent()}
        if hasattr(os, "getloadavg"):
            values["load1"], values["load5"], values["load15"] = os.getloadavg()
        if self._last:
            values.update(rates(*self._last, now, counters))
        self._last = (now, counters)
        return values


class Recent:
    """The load of this server in the last seconds, for everybody who opens the page.

    A shorter look says little: on a large server that rests, nothing at all happens in a part of a second.
    """

    def __init__(self, least: float = 4, most: float = 40) -> None:
        self.least, self.most = least, most
        self._looks: deque[tuple[float, dict[str, float]]] = deque(maxlen=60)
        self._lock = threading.Lock()

    def look(self) -> tuple[float, dict[str, float]]:
        now, counters = time.monotonic(), server_counters()
        with self._lock:
            if not self._looks or now - self._looks[-1][0] >= 1:
                self._looks.append((now, counters))
        return now, counters

    def rates(self) -> dict[str, float]:
        now, counters = self.look()
        with self._lock:
            old = [look for look in self._looks if self.least <= now - look[0] <= self.most]
        if not old:
            time.sleep(0.2)
            old, (now, counters) = [(now, counters)], (time.monotonic(), server_counters())
        return rates(*old[-1], now, counters)


def start(history: History, collect: Callable[[], dict[str, float]]) -> None:
    def work() -> None:
        reported = False
        while True:
            time.sleep(INTERVAL - time.time() % INTERVAL)
            try:
                history.add(collect())
                reported = False
            except Exception:  # noqa: BLE001 - graphs must never take the program down.
                if not reported:
                    log.exception("Could not record the numbers for the graphs")
                reported = True

    threading.Thread(target=work, name="metrics-history", daemon=True).start()
