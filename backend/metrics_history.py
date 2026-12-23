"""Keep the numbers of the server and the cluster over time, so the screens can draw graphs.

A sample is taken every 15 seconds and kept for two days. Averages over five minutes are kept
for a quarter of a year. Everything is in one small SQLite file, so graphs survive a restart
and do not need Prometheus.
"""

from __future__ import annotations

import json
import logging
import math
import os
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Callable

import psutil

from backend import network


INTERVAL = 15
FINE_SECONDS = 2 * 86400
COARSE_STEP = 300
COARSE_SECONDS = 92 * 86400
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

    def _open(self) -> sqlite3.Connection:
        if self._db is None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            db = sqlite3.connect(self.path, check_same_thread=False, timeout=10)
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA synchronous=NORMAL")
            db.execute("CREATE TABLE IF NOT EXISTS fine (t INTEGER PRIMARY KEY, data TEXT NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS coarse (t INTEGER PRIMARY KEY, data TEXT NOT NULL)")
            db.commit()
            self._db = db
        return self._db

    def add(self, values: dict[str, float], now: float | None = None) -> None:
        now = time.time() if now is None else now
        clean = {key: round(float(value), 4) for key, value in values.items() if value is not None and math.isfinite(value)}
        with self._lock:
            db = self._open()
            last = db.execute("SELECT MAX(t) FROM fine").fetchone()[0]
            db.execute("INSERT OR REPLACE INTO fine VALUES (?, ?)", (int(now), json.dumps(clean)))
            bucket = int(now) // COARSE_STEP
            if last is not None and last // COARSE_STEP < bucket:
                self._summarise(db, last // COARSE_STEP * COARSE_STEP)
            if now - self._cleaned > 3600:
                db.execute("DELETE FROM fine WHERE t < ?", (int(now) - FINE_SECONDS - COARSE_STEP,))
                db.execute("DELETE FROM coarse WHERE t < ?", (int(now) - COARSE_SECONDS,))
                self._cleaned = now
            db.commit()

    @staticmethod
    def _summarise(db: sqlite3.Connection, start: int) -> None:
        rows = db.execute("SELECT t, data FROM fine WHERE t >= ? AND t < ?", (start, start + COARSE_STEP)).fetchall()
        averages = _buckets(rows, start, COARSE_STEP, 1)
        if averages:
            db.execute("INSERT OR REPLACE INTO coarse VALUES (?, ?)", (start, json.dumps({key: row[0] for key, row in averages.items()})))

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
        return {"start": start, "step": step, "count": count, "series": _buckets(rows, start, step, count)}

    def close(self) -> None:
        with self._lock:
            if self._db is not None:
                self._db.close()
                self._db = None


def _buckets(rows: list[tuple[int, str]], start: int, step: int, count: int) -> dict[str, list[float | None]]:
    totals: dict[str, list[list[float]]] = {}
    for when, text in rows:
        place = (when - start) // step
        if not 0 <= place < count:
            continue
        for key, value in json.loads(text).items():
            if key not in totals:  # setdefault would build all these cells again for every single value.
                totals[key] = [[0.0, 0] for _ in range(count)]
            cell = totals[key][place]
            cell[0] += value
            cell[1] += 1
    return {key: [round(total / number, 3) if number else None for total, number in cells] for key, cells in totals.items()}


class ServerSampler:
    """Read the load of this server. Rates come from the difference to the last call."""

    def __init__(self) -> None:
        self._last: tuple[float, dict[str, float]] | None = None

    def _counters(self) -> dict[str, float]:
        cpu = psutil.cpu_times()
        # Guest time is part of user time on Linux.
        total = sum(cpu) - getattr(cpu, "guest", 0) - getattr(cpu, "guest_nice", 0)
        idle = cpu.idle + getattr(cpu, "iowait", 0)
        disk = psutil.disk_io_counters()
        received, sent = network.counters()
        return {
            "cpu_total": total, "cpu_idle": idle,
            "net_rx": received, "net_tx": sent,
            "disk_read": disk.read_bytes if disk else 0, "disk_write": disk.write_bytes if disk else 0,
        }

    def read(self) -> dict[str, float]:
        now, counters = time.monotonic(), self._counters()
        values: dict[str, float] = {"memory": psutil.virtual_memory().percent}
        if hasattr(os, "getloadavg"):
            values["load1"], values["load5"], values["load15"] = os.getloadavg()
        if self._last:
            before, old = self._last
            seconds = max(now - before, 0.001)
            change = {key: max(counters[key] - old[key], 0) for key in counters}
            if change["cpu_total"] > 0:
                values["cpu"] = min(100.0, 100 * (1 - change["cpu_idle"] / change["cpu_total"]))
            values.update({key: change[key] / seconds for key in ("net_rx", "net_tx", "disk_read", "disk_write")})
        self._last = (now, counters)
        return values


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
