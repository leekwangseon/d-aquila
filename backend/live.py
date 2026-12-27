"""What happens right now, second by second.

Every 15 seconds Prometheus asks the servers, and D-aquila writes its numbers down (metrics_history.py). That is enough
for the past. Whoever looks at the page wants to see the servers at work, so this server is read every second. While
somebody looks, the node_exporters of the others are asked directly as well, for the three things that change that fast:
processors, memory and network. When nobody looks they are left alone.

Nothing here is written down. The time before somebody looked comes from the numbers that were.
"""

from __future__ import annotations

import bisect
import http.client
import logging
import math
import os
import re
import threading
import time
import urllib.parse
from collections import deque
from collections.abc import Callable, Container, Iterable
from concurrent.futures import ThreadPoolExecutor
from typing import NamedTuple

from backend import metrics_history, network, sums


# Seconds from one point of a graph to the next, and how many seconds the graph shows.
PACES = {1: 120, 5: 600, 10: 1200}
KEEP = max(PACES.values()) + 60
LOOKS = 20  # So long after the last question somebody is still there.
HOLD = 45  # So long a value stands until there is a new one: two rounds of Prometheus and a bit.
AT_ONCE = 16
PER_SECOND = 100  # More servers than this are not asked in one second. In a large cluster it takes longer to get around.
SLOWEST = max(PACES)  # Beyond that, asking directly is no better than what Prometheus knows.
WAIT = 2
SLOW_PARTS = 5  # The counters of InfiniBand come from the card itself, so they are read less often.
MOST_BYTES = 8 << 20
COUNTS = ("nodes_", "jobs_")  # Between 3 jobs and 4 jobs there is no 3.5.

log = logging.getLogger("uvicorn.error")

Line = list[tuple[float, float]]  # When, and how much.

QUICK = ("cpu", "meminfo", "netdev")
CPU = re.compile(r'^node_cpu_seconds_total\{[^}\n]*mode="(\w+)"[^}\n]*\} (\S+)', re.M)
MEMORY = re.compile(r"^node_memory_(MemTotal|MemAvailable)_bytes (\S+)", re.M)
CARDS = re.compile(r'^node_network_(receive|transmit)_bytes_total\{[^}\n]*device="([^"\n]*)"[^}\n]*\} (\S+)', re.M)
PORTS = re.compile(r"^node_infiniband_port_data_(received|transmitted)_bytes_total\{[^}\n]*\} (\S+)", re.M)
NOT_REAL = re.compile(network.NOT_REAL)


class Server(NamedTuple):
    """How busy one server is: percent, percent, and bytes per second."""

    cpu: float
    memory: float
    network: float


def understand(text: str) -> dict[str, float]:
    """The counters in an answer of node_exporter: all processors together, and all real network cards."""
    times = [(mode, float(seconds)) for mode, seconds in CPU.findall(text)]
    # A processor that waits for a disk rests, as in every other place here. See sums.py.
    idle = [seconds for mode, seconds in times if mode in {"idle", "iowait"}]
    memory = {name: float(size) for name, size in MEMORY.findall(text)}
    cards = [(way, float(size)) for way, card, size in CARDS.findall(text) if not NOT_REAL.fullmatch(card)]
    ports = [(way, float(size)) for way, size in PORTS.findall(text)]
    return {
        "cores": sum(mode == "idle" for mode, _ in times), "cpu_total": sum(seconds for _, seconds in times), "cpu_idle": sum(idle),
        "memory_total": memory.get("MemTotal", 0.0), "memory_free": memory.get("MemAvailable", 0.0),
        "rx": sum(size for way, size in cards if way == "receive"), "tx": sum(size for way, size in cards if way == "transmit"),
        "port_rx": sum(size for way, size in ports if way == "received"), "port_tx": sum(size for way, size in ports if way == "transmitted"),
    }


class Exporter:
    """One node_exporter. The connection stays open from one question to the next."""

    def __init__(self, url: str) -> None:
        self.url = url
        self.busy = False
        self.fresh = False  # There is an answer that nobody took yet.
        self.when = -math.inf
        self.now: dict[str, float] = {}
        self.rest = -math.inf  # Not asked again before that.
        self._failed = 0
        self._has_ports = True
        self._line: http.client.HTTPConnection | None = None
        self._last: tuple[float, dict[str, float]] | None = None
        self._ports: tuple[float, dict[str, float]] | None = None
        self._over_ports = {"port_rx": 0.0, "port_tx": 0.0}

    def _get(self, *parts: str) -> tuple[int, str]:
        place = urllib.parse.urlsplit(self.url)
        if place.scheme != "http" or not place.hostname:
            raise OSError("only plain addresses are asked directly")
        if self._line is None:
            self._line = http.client.HTTPConnection(place.hostname, place.port or 80, timeout=WAIT)
        query = "&".join(filter(None, (place.query, *(f"collect[]={part}" for part in parts))))
        self._line.request("GET", f"{place.path or '/metrics'}?{query}")
        answer = self._line.getresponse()
        return answer.status, answer.read(MOST_BYTES).decode("utf-8", errors="replace")

    def _read(self, with_ports: bool) -> dict[str, float]:
        status, text = self._get(*QUICK, *(["infiniband"] if with_ports else []))
        if status == 400 and with_ports:
            self._has_ports = False  # It was started without this part, or is too old to know it.
            status, text = self._get(*QUICK)
        if status != 200:
            raise OSError(f"HTTP {status}")
        found = understand(text)
        if not all(map(math.isfinite, found.values())):
            raise ValueError("a counter without a number")
        return found

    def look(self) -> None:
        now = time.monotonic()
        with_ports = self._has_ports and (self._ports is None or now - self._ports[0] >= SLOW_PARTS)
        try:
            found = self._read(with_ports)
        except (OSError, http.client.HTTPException, ValueError):
            self.close()
            self._failed += 1
            self.rest = now + min(2 ** self._failed, 60)
            return
        self._failed = 0
        if with_ports:
            before, self._ports = self._ports, (now, found)
            if before and now - before[0] <= HOLD:
                self._over_ports = {key: max(found[key] - before[1][key], 0) / (now - before[0]) for key in self._over_ports}
        last, self._last = self._last, (now, found)
        if not last or now - last[0] > HOLD or found["cpu_total"] <= last[1]["cpu_total"]:
            return  # The first answer after a while, or the server has just started again.
        seconds = max(now - last[0], 0.001)
        change = {key: max(found[key] - last[1][key], 0) for key in ("cpu_total", "cpu_idle", "rx", "tx")}
        self.now = {
            **{key: found[key] for key in ("cores", "memory_total", "memory_free")},
            "cpu": 100 * (1 - min(change["cpu_idle"] / change["cpu_total"], 1)),
            "net_rx": change["rx"] / seconds + self._over_ports["port_rx"], "net_tx": change["tx"] / seconds + self._over_ports["port_tx"],
        }
        self.when, self.fresh = now, True

    def close(self) -> None:
        if self._line is not None:
            self._line.close()
            self._line = None


def of_the_cluster(answers: dict[str, dict[str, float]], counts: Container[str] | None = None) -> dict[str, float]:
    """The servers together, added up like the numbers of Prometheus."""
    if not answers:
        return {}
    now = sums.together(answers, counts)
    values = {"cpu": now["cpu"], "memory": now["memory"], **{key: sum(answer[key] for answer in answers.values()) for key in ("net_rx", "net_tx")}}
    return {key: value for key, value in values.items() if value is not None}


def of_one(answer: dict[str, float]) -> Server:
    whole = answer["memory_total"]
    return Server(answer["cpu"], 100 * (1 - answer["memory_free"] / whole) if whole else 0.0, answer["net_rx"] + answer["net_tx"])


# ---------------------------------------------------------------------------
# Lines of a graph
# ---------------------------------------------------------------------------


class Grid(NamedTuple):
    """The points of a graph. Each speaks of the time since the one before."""

    start: int
    step: int
    count: int

    @property
    def end(self) -> int:
        return self.start + (self.count - 1) * self.step

    @property
    def since(self) -> int:
        """Older values cannot matter for it."""
        return self.start - self.step - HOLD


def by_name(rows: Iterable[tuple[float, dict[str, float]]]) -> dict[str, Line]:
    lines: dict[str, Line] = {}
    for when, values in rows:
        for name, value in values.items():
            lines.setdefault(name, []).append((when, value))
    return lines


def together(kept: Line, fresh: Line) -> Line:
    """What was measured just now, and what was written down for the times when nobody looked."""
    if not fresh or not kept:
        return fresh or kept
    times = [when for when, _ in fresh]

    def alone(when: float) -> bool:
        place = bisect.bisect(times, when)
        return all(abs(when - other) > metrics_history.INTERVAL for other in times[max(place - 1, 0):place + 1])

    return sorted([*fresh, *(point for point in kept if alone(point[0]))])


def draw(grid: Grid, line: Line, smooth: bool = True) -> list[float | None]:
    """The line at the points of a graph.

    What came in since the point before counts on average. From there the line goes straight to the next value, or stays
    where it is for a while when there is none.
    """
    sums, numbers = [0.0] * grid.count, [0] * grid.count
    points: Line = []
    for when, value in line:
        place = math.ceil((when - grid.start) / grid.step)
        if place < 0:
            points = [(when, value)]
        elif place < grid.count:
            sums[place] += value
            numbers[place] += 1
    points += [(grid.start + place * grid.step, sums[place] / number) for place, number in enumerate(numbers) if number]
    cells: list[float | None] = [None] * grid.count
    for (when, value), (later, following) in zip(points, [*points[1:], (math.inf, 0.0)]):
        slope = (following - value) / (later - when) if smooth and later - when <= HOLD else 0.0
        for place in range(max(math.ceil((when - grid.start) / grid.step), 0), grid.count):
            moment = grid.start + place * grid.step
            if moment >= later or moment - when > HOLD:
                break
            cells[place] = value + slope * (moment - when)
    return [None if cell is None else round(cell, 3) if abs(cell) < 1000 else round(cell) for cell in cells]


# ---------------------------------------------------------------------------
# Reading and answering
# ---------------------------------------------------------------------------


class Live:
    """`find` names the node_exporters that answer, {server: address}. `cards` reads the graphics cards of this server, where nobody else does.
    `counts` names the servers of which the use of the cluster is the mean, see sums.py. None: all."""

    def __init__(self, name: str, recent: metrics_history.Recent, find: Callable[[], dict[str, str]], cards: Callable[[], dict[str, float]], counts: Callable[[], Container[str] | None] = lambda: None) -> None:
        self.name, self.recent, self.find, self.cards, self.counts = name, recent, find, cards, counts
        self._counts: Container[str] | None = None
        self._rows: deque[tuple[int, dict[str, float], dict[str, Server]]] = deque(maxlen=KEEP)
        self.looks = 0  # How many seconds were written down. As long as this is the same, so is every line.
        self._lock = threading.Lock()
        self._wanted: dict[int, float] = {}  # When somebody last asked for this pace.
        self._exporters: dict[str, Exporter] = {}
        self._found = self._round = self._asked_cards = self._no_cards_until = -math.inf
        self._finding = False
        self._new_cards: dict[str, float] = {}
        self._before: tuple[float, dict[str, float]] | None = None
        self._pool = ThreadPoolExecutor(max_workers=AT_ONCE, thread_name_prefix="live")

    def pace(self) -> int | None:
        """How often the others are asked, in seconds. None while nobody looks."""
        now = time.monotonic()
        wanted = [every for every, when in list(self._wanted.items()) if now - when < LOOKS + every]
        return max(min(wanted), math.ceil(len(self._exporters) / PER_SECOND)) if wanted else None

    def _own(self) -> dict[str, float]:
        moment, counters = self.recent.look()
        values = {"memory": metrics_history.memory_percent()}
        if hasattr(os, "getloadavg"):
            values["load1"], values["load5"], values["load15"] = os.getloadavg()
        if self._before and moment > self._before[0]:
            values.update(metrics_history.rates(*self._before, moment, counters))
        self._before = (moment, counters)
        return {f"server_{key}": value for key, value in values.items()}

    def hears(self, name: str) -> bool:
        """Whether this server answered a moment ago. Only while somebody looks."""
        exporter = self._exporters.get(name)
        return exporter is not None and time.monotonic() - exporter.when < 30

    def _learn(self) -> None:
        try:
            found = self.find()
            self._counts = self.counts()
        except Exception:  # noqa: BLE001 - Prometheus is away or says something new. The others are asked directly, so they go on.
            self._found, self._finding = time.monotonic(), False
            return
        old = self._exporters
        self._exporters = {name: old[name] if name in old and old[name].url == url else Exporter(url) for name, url in found.items()}
        self._found, self._finding = time.monotonic(), False

    def _ask(self, exporter: Exporter) -> None:
        try:
            exporter.look()
        except Exception:  # noqa: BLE001 - one strange answer must not end the others.
            exporter.close()
        finally:
            exporter.busy = False

    def _look_at_cards(self) -> None:
        try:
            self._new_cards = self.cards()
        except Exception:  # noqa: BLE001
            self._new_cards = {}
        if not self._new_cards:
            self._no_cards_until = time.monotonic() + 60

    def _others(self, every: int) -> None:
        """Send the next questions. The answers are taken a second later."""
        now = time.monotonic()
        if now - self._found > 30 and not self._finding:
            self._finding = True
            self._pool.submit(self._learn)
        if now - self._round >= every - 0.5 and every <= SLOWEST:
            self._round = now
            for exporter in self._exporters.values():
                if not exporter.busy and now >= exporter.rest:
                    exporter.busy = True
                    self._pool.submit(self._ask, exporter)
        if now - self._asked_cards >= max(every, 5) - 0.5 and now > self._no_cards_until:
            self._asked_cards = now
            self._pool.submit(self._look_at_cards)

    def tick(self, when: int) -> None:
        """What is done every second."""
        values, nodes, every = self._own(), {}, self.pace()
        if every:
            limit = time.monotonic() - max(3 * every, 6)
            there = {name: exporter for name, exporter in self._exporters.items() if exporter.when > limit}
            nodes = {name: of_one(exporter.now) for name, exporter in there.items() if exporter.fresh}
            # One that misses a question changes little. With many missing, the numbers would be those of another cluster.
            if nodes and len(there) >= 0.9 * len(self._exporters):
                values.update(of_the_cluster({name: exporter.now for name, exporter in there.items()}, self._counts))
            for exporter in there.values():
                exporter.fresh = False
            cards, self._new_cards = self._new_cards, {}
            values.update(cards)
            self._others(every)
        if "server_cpu" in values:
            nodes[self.name] = Server(values["server_cpu"], values["server_memory"], values["server_net_rx"] + values["server_net_tx"])
        with self._lock:
            self._rows.append((when, values, nodes))
            self.looks += 1

    def _since(self, begin: float) -> list[tuple[int, dict[str, float], dict[str, Server]]]:
        with self._lock:
            return [row for row in self._rows if row[0] > begin]

    def grid(self, every: int) -> Grid:
        """The points of a graph that ends now. Asking for it says that somebody looks."""
        self._wanted[every] = time.monotonic()
        with self._lock:
            newest = self._rows[-1][0] if self._rows else int(time.time())
        count = PACES[every] // every
        return Grid(newest // every * every - (count - 1) * every, every, count)

    def wait(self, grid: Grid) -> float:
        """Seconds until there is a new point. The clock of whoever looks may be wrong, so it is told how long, not when."""
        return round(min(max(grid.end + grid.step + 0.1 - time.time(), 0.2), grid.step), 2)

    def lines(self, grid: Grid, kept: Iterable[tuple[float, dict[str, float]]] = ()) -> dict[str, list[float | None]]:
        """This server, and all servers together. `kept` are the numbers that were written down, by the time."""
        fresh, old = by_name((when, values) for when, values, _ in self._since(grid.since)), by_name(kept)
        return {name: draw(grid, together(old.get(name, []), fresh.get(name, [])), not name.startswith(COUNTS)) for name in {**old, **fresh}}

    def servers(self, metric: str, grid: Grid, kept: dict[str, Line]) -> dict[str, list[float | None]]:
        """The same for one number of every single server. Only what Server has is measured here, the rest is `kept`."""
        fresh: dict[str, Line] = {}
        if metric in Server._fields:
            fresh = by_name((when, {name: getattr(server, metric) for name, server in nodes.items()}) for when, _, nodes in self._since(grid.since))
        return {name: draw(grid, together(kept.get(name, []), fresh.get(name, []))) for name in {**kept, **fresh}}

    def newest(self, every: int) -> dict[str, dict[str, float]]:
        """What every single server does now."""
        found: dict[str, Server] = {}
        for _, _, nodes in self._since(time.time() - max(3 * every, 10)):
            found.update(nodes)
        return {name: {key: round(value, 2) for key, value in server._asdict().items()} for name, server in found.items()}


def start(live: Live) -> None:
    def work() -> None:
        reported = False
        while True:
            time.sleep(1.02 - time.time() % 1)  # Not before the second is over, or it would be read twice.
            try:
                live.tick(int(time.time()))
                reported = False
            except Exception:  # noqa: BLE001 - the page must work without this as well.
                if not reported:
                    log.exception("Could not read the numbers of this second")
                reported = True

    threading.Thread(target=work, name="live", daemon=True).start()
