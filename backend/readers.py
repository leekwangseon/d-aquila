"""Other programs, such as Prometheus, Grafana or Zabbix, read here how the cluster is: GET /metrics, in the words of Prometheus.

Nobody can read anything until an administrator makes a key, one for each program. D-aquila keeps only the fingerprint of a key.
What nobody measured is left out. A 0 would be read as "all is well" or as "all is gone".
"""

from __future__ import annotations

import hmac
import math
import re
import threading
import time
from collections import deque
from collections.abc import Callable, Iterable
from typing import Any

from backend.tasks import fingerprint


Row = dict[str, Any]

PATH = "/metrics"
KIND = "text/plain; version=0.0.4; charset=utf-8"
MOST = 10  # Programs.
MINUTE = 60
READS = 60  # In a minute, for each program. The numbers are not renewed as often.
MISTAKES = 60  # In a minute, of all who have no key that is known here.
TROUBLES = 500  # Lines for single servers.
OLD = 300  # Seconds. After that nobody knows whether something is wrong.
LONGEST = 200
UNSEEN = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]+")
MILDER = re.compile(r"( files| OST)?( weak| severe)?$")


class Readers:
    """Who may read, and who did. A program on the list: {"id", "name", "made", "key" (a fingerprint)}."""

    def __init__(self, asked: Callable[[], list[Row]], clock: Callable[[], float] = time.monotonic) -> None:
        self.asked, self.clock = asked, clock
        self._lock = threading.Lock()
        self._last: dict[str, float] = {}  # Since D-aquila started.
        self._asked: dict[str, deque[float]] = {}

    def _too_many(self, who: str, most: int) -> bool:
        now = self.clock()
        with self._lock:
            times = self._asked.setdefault(who, deque(maxlen=most))
            if len(times) == most and now - times[0] < MINUTE:
                return True
            times.append(now)
        return False

    def let_in(self, header: str) -> int:
        """What to answer to this "Authorization": 200, 401 without a key that is known, 429 for somebody who asks too often, 404 where nobody has a key."""
        rows = self.asked()
        if not rows:
            return 404
        way, _, key = header.partition(" ")
        mark = fingerprint(key.strip()) if way.lower() == "bearer" else ""
        # Every one is looked at, so the time tells nothing. Mistakes of one program do not keep out another.
        known = [row for row in rows if hmac.compare_digest(str(row["key"]), mark)]
        if not known:
            return 429 if self._too_many("", MISTAKES) else 401
        if self._too_many(known[0]["id"], READS):
            return 429
        with self._lock:
            self._last[known[0]["id"]] = time.time()
        return 200

    def forget(self, wanted: str) -> None:
        """This key does not count any more, neither does who read with it."""
        with self._lock:
            self._last.pop(wanted, None)
            self._asked.pop(wanted, None)

    def rows(self) -> list[Row]:
        with self._lock:
            return [{"id": row["id"], "name": row["name"], "made": row.get("made"), "last": self._last.get(row["id"])} for row in self.asked()]


def label(value: Any) -> str:
    """A name between quotes. Whatever somebody called a server, the next line stays the next line."""
    text = UNSEEN.sub(" ", str(value)).strip()[:LONGEST].encode("utf-8", "replace").decode("utf-8")
    return text.replace("\\", "\\\\").replace('"', '\\"')


class Page:
    def __init__(self) -> None:
        self.lines: list[str] = []

    def add(self, name: str, about: str, values: Iterable[tuple[dict[str, Any], Any]]) -> None:
        """One number with its explanation. Two lines with the same names would make the reader refuse the whole page, so the first one counts."""
        found: dict[str, str] = {}
        for names, value in values:
            if isinstance(value, (int, float)) and math.isfinite(value):
                inside = ",".join(f'{key}="{label(text)}"' for key, text in names.items())
                found.setdefault(f"d_aquila_{name}{{{inside}}}" if inside else f"d_aquila_{name}", f"{value:.15g}")
        if found:
            self.lines += [f"# HELP d_aquila_{name} {about}", f"# TYPE d_aquila_{name} gauge", *(f"{line} {value}" for line, value in found.items())]

    def one(self, name: str, about: str, value: Any) -> None:
        self.add(name, about, [({}, value)])

    def states(self, name: str, about: str, states: dict[str, Any]) -> None:
        self.add(name, about, (({"state": state}, value) for state, value in states.items()))


def whose(problem: Row) -> str:
    """Several problems of a kind on one server, or in one box with disks, are one on the screens. This is whoseTrouble in troubles.js."""
    kind, _, place = problem["key"].partition(":")
    if kind == "disk.failed":
        return f"{kind}:{place.rpartition(':')[0]}"
    return f"{kind}:{problem['server']}" if problem["server"] else MILDER.sub("", problem["key"])


def as_on_the_screen(problems: list[Row]) -> list[Row]:
    """One row for each of them, the urgent ones first."""
    groups: dict[str, list[Row]] = {}
    for row in problems:
        groups.setdefault(whose(row), []).append(row)
    # The worst one speaks for the others, and before that one whose alarms are not paused.
    rows = [{**min(group, key=lambda row: (bool(row.get("paused")), not row["urgent"])), "since": min(row["since"] for row in group)} for group in groups.values()]
    return sorted(rows, key=lambda row: (not row["urgent"], row["since"]))


def write(cluster: str, version: str, measured: Row, problems: list[Row], looked: float | None, now: float) -> str:
    """measured: see measured_summary() in d_aquila.py. problems: rows of the watcher. looked: when it saw the cluster for the last time."""
    page = Page()
    part: Callable[[str], Row] = lambda name: measured.get(name) or {}
    page.add("info", "The name of the cluster and the version of D-aquila.", [({"cluster": cluster, "version": version}, 1)])
    page.one("last_look_timestamp_seconds", "When D-aquila looked for problems for the last time.", looked)

    if looked is not None and now - looked <= OLD:
        sure = as_on_the_screen([row for row in problems if row["sure"] and not row["kind"].startswith("cluster.")])
        places: dict[tuple[str, str], list[float]] = {}
        for row in sure:
            places.setdefault((row["kind"], row["server"]), []).append(row["since"])
        some = sorted(list(places.items())[:TROUBLES], key=lambda one: min(one[1]))
        page.add("problems", "How many problems there are now.", (({"urgent": word}, sum(bool(row["urgent"]) is urgent for row in sure)) for word, urgent in (("yes", True), ("no", False))))
        page.add("problems_by_kind", "How many problems of this kind there are on this server.", (({"kind": kind, "server": server}, len(times)) for (kind, server), times in some))
        page.add("problem_since_timestamp_seconds", "Since when this kind of problem has been there on this server.", (({"kind": kind, "server": server}, min(times)) for (kind, server), times in some))

    nodes, servers = part("nodes"), part("servers")
    if nodes:
        states = {state: nodes[state] for state in ("idle", "busy", "drained", "down")}
        page.states("nodes", "Nodes of Slurm.", {**states, "other": nodes["all"] - sum(states.values())})
    if servers:
        page.states("servers", "All servers. Of some nobody knows whether they are on.", {"up": servers["up"], "down": servers["all"] - servers["up"] - servers["unknown"], "unknown": servers["unknown"]})
    for name, words in (("cpu", "processor cores"), ("gpu", "graphics cards")):
        page.one(f"{name}_usage_percent", f"How busy the {words} are.", part(name).get("percent"))
        page.one(f"{name}s", f"All {words}.", part(name).get("all"))
        page.one(f"{name}s_allocated", f"The {words} that Slurm gave to jobs.", part(name).get("used"))
    page.one("memory_usage_percent", "Memory in use.", part("memory").get("percent"))
    page.one("memory_bytes", "Memory of all servers.", part("memory").get("total_bytes"))
    page.states("jobs", "Jobs of Slurm.", {state: part("jobs").get(state) for state in ("running", "waiting")})
    hottest = part("hottest")
    page.add("hottest_celsius", "The server that is the hottest.", [({"server": hottest["server"]}, hottest["celsius"])] if hottest else [])
    page.one("power_watts", "What the servers need, as far as it is measured.", measured.get("watts"))
    storage = measured.get("storage") or []
    page.add("storage_usage_percent", "How full a storage is.", (({"name": row["name"]}, row["percent"]) for row in storage))
    page.add("storage_bytes", "How large a storage is.", (({"name": row["name"]}, row["total_bytes"]) for row in storage))
    for name, words in (("disks", "Disks"), ("parts", "Fans, power supplies, memory and other parts")):
        if found := part(name):
            page.states(name, f"{words} in the servers.", {"ok": found["all"] - found["failed"] - found["warn"], "warn": found["warn"], "failed": found["failed"]})
    return "\n".join([*page.lines, ""])
