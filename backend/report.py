"""The report that is handed over every month: what it says, the Excel file, the mail.

The numbers come from ledger.py and what is there now from d_aquila.py. The page makes the sentences out of codes
and numbers. Only the advice has its words here, because the Excel file and the mail need them as well.
What nobody knows is None, and "missing" says why.
"""

from __future__ import annotations

import io
import json
import logging
import re
import threading
import time
import zipfile
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, tzinfo
from functools import lru_cache
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape

from backend import alerts, language, ledger, upkeep
from backend.hardware import BOX, natural


log = logging.getLogger("uvicorn.error")

MOST_DAYS = 400
# What is there now is part of a report only while its time is not long over.
STILL_NOW = 45
STORAGE_CLOSE, STORAGE_SOON = 5, 90
OFTEN = 3
# Percent. Cards that jobs have but hardly use.
GIVEN_AT_LEAST, USED_AT_MOST = 50, 20
# Days of the past that say how fast a storage grows, and how many are needed for that.
GROWTH_DAYS, LEAST_GROWTH_DAYS = 60, 7
# Percent of the time that somebody has to have looked, before two times are compared.
KNOWN_ENOUGH = 50
# Sums such as kWh need nearly all of it.
NEARLY_ALL = 0.9


def days_between(begin: date, end: date) -> list[date]:
    return [begin + timedelta(days=number) for number in range((end - begin).days + 1)]


def rounded(value: float | None, digits: int = 1) -> float | None:
    return None if value is None else round(value, digits)


def share(part: float, whole: float) -> float | None:
    """Percent. Just under 100 stays under 100: a server that was away for ten minutes was away."""
    if whole <= 0:
        return None
    value = min(100.0, round(100 * part / whole, 2))  # The day on which the clock is put back has 25 hours.
    return 99.99 if value == 100 and part < whole - 0.5 else value


# ---------------------------------------------------------------------------
# The servers, hour by hour
# ---------------------------------------------------------------------------


class Mean:
    """A mean with weights that knows whether there was anything."""

    __slots__ = ("total", "weight")

    def __init__(self, total: float = 0.0, weight: float = 0.0) -> None:
        self.total, self.weight = total, weight

    def add(self, value: float | None, weight: float = 1.0) -> None:
        if value is not None and weight > 0:
            self.total += value * weight
            self.weight += weight

    @property
    def value(self) -> float | None:
        return self.total / self.weight if self.weight else None


def highest(old: float | None, new: float | None) -> float | None:
    return new if old is None else old if new is None else max(old, new)


@dataclass
class One:
    """What one server did in the time of the report."""

    kind: str = ""
    minutes: Counter[str] = field(default_factory=Counter)
    # Percent for each day that is known.
    days: dict[date, list[float]] = field(default_factory=dict)
    # The times when it was away: [minutes, whether it was off and not only drained].
    falls: list[list[Any]] = field(default_factory=list)
    away: bool = False
    means: dict[str, Mean] = field(default_factory=lambda: {name: Mean() for name in ledger.MEANS})
    most: dict[str, float | None] = field(default_factory=lambda: dict.fromkeys(ledger.HIGHEST))
    kwh: float | None = None
    hot_hours: int = 0


# What is known of the whole cluster for each hour.
OF_AN_HOUR = ("cpu", "memory", "gpu", "gpu_given", "network")


class Measured:
    """All that the ledger knows about the servers between two days, looked through once."""

    def __init__(self, book: ledger.Ledger, begin: date, end: date, graphs: Callable[[float, float], list[tuple[int, dict[str, float]]]], step: Callable[[float], None] = lambda _part: None, limits: alerts.Limits = alerts.Limits()) -> None:
        self.begin, self.end, self.limits = begin, end, limits
        self.days = days_between(begin, end)
        self.known_servers = book.servers()
        self.servers: dict[str, One] = {}
        self.hours: dict[tuple[date, int], dict[str, Mean]] = {}
        self.watts: dict[tuple[date, int], float] = {}
        self.first: date | None = None
        # The storage and the login server would make a cluster look idle that is not.
        nodes = {name for name, known in self.known_servers.items() if known["kind"] == "slurm"}
        self.of_nodes = bool(nodes)
        self._sums: dict[date, dict[str, tuple[list[float], list[float]]]] = {}
        for day, name, cells in book.hours(begin, end):
            self.first = self.first or day
            self._server(day, name, cells, not nodes or name in nodes)
            step(((day - begin).days + 1) / len(self.days))
        for day, sums in self._sums.items():
            for hour in range(24):
                self.hours[day, hour] = {field: Mean(totals[hour], whole[hour]) for field, (totals, whole) in sums.items()}
        self._from_graphs(book, graphs)

    def _server(self, day: date, name: str, cells: ledger.Cells, counts: bool) -> None:
        """Column by column and not hour by hour: a year of 300 servers has two million hours."""
        known = self.known_servers.get(name) or {"kind": "", "about": {}}
        one = self.servers.setdefault(name, One(kind=known["kind"] or ""))
        about = known["about"]
        for field in ledger.MINUTES:
            one.minutes[field] += sum(value for value in cells[field] if value is not None)
        self._falls(one, day, cells)
        for field in ledger.MEANS:
            values = [value for value in cells[field] if value is not None]
            one.means[field].total += sum(values)
            one.means[field].weight += len(values)
        for field in ledger.HIGHEST:
            one.most[field] = highest(one.most[field], max((value for value in cells[field] if value is not None), default=None))
        one.hot_hours += sum(value is not None and value >= self.limits.gpu for value in cells["gpu_heat"])
        for hour, value in enumerate(cells["watts"]):
            if value is not None:
                one.kwh = (one.kwh or 0.0) + value / 1000
                self.watts[day, hour] = self.watts.get((day, hour), 0.0) + value
        weights = {"cpu": about.get("cores") or 1, "memory": about.get("memory_mb") or 1, "gpu": about.get("gpus") or 1, "gpu_given": about.get("gpus") or 1} if counts else {}
        sums = self._sums.setdefault(day, {field: ([0.0] * 24, [0.0] * 24) for field in OF_AN_HOUR})
        for field, weight in {**weights, "network": 1}.items():
            totals, whole = sums[field]
            for hour, value in enumerate(cells[field]):
                if value is not None:
                    totals[hour] += value * weight
                    whole[hour] += weight

    @staticmethod
    def _falls(one: One, day: date, cells: ledger.Cells) -> None:
        """For a node counts whether jobs could use it. For the others only whether they were on."""
        of_day = [0.0, 0.0]
        for usable, down, drained, up, off in zip(*(cells[field] for field in ("usable", "down", "drained", "up", "off"))):
            if usable is not None:
                good, fallen, bad = usable, down or 0.0, (down or 0.0) + (drained or 0.0)
            else:
                good, fallen, bad = up or 0.0, off or 0.0, off or 0.0
            if not good and not bad:
                continue
            of_day[0] += good
            of_day[1] += bad
            if bad >= 1:
                if not one.away:
                    one.falls.append([0.0, False])
                one.falls[-1][0] += bad
                one.falls[-1][1] = one.falls[-1][1] or fallen >= 1
            # Hours that follow each other are one fall. An hour of which nothing is known does not end it.
            one.away = bad >= 1
        if any(of_day):
            one.days[day] = of_day
            one.minutes["good"] += of_day[0]
            one.minutes["bad"] += of_day[1]

    def _from_graphs(self, book: ledger.Ledger, graphs: Callable[[float, float], list[tuple[int, dict[str, float]]]]) -> None:
        """The sums that D-aquila drew before it kept the single servers, and what only they know."""
        names = {"cpu": "cpu", "memory": "memory", "gpu": "gpu", "gpu_given": "gpu_alloc", "cpu_given": "cpu_alloc"}
        self.watts_from = "server" if self.watts else ""
        rows = graphs(ledger.start_of(self.begin, book.zone), ledger.start_of(self.end + timedelta(days=1), book.zone))
        # Where only the graphics cards are measured, they stand for the whole, and the report says so.
        meter = "power" if self.watts or any(row.get("power") for _, row in rows) else "gpu_power" if any(row.get("gpu_power") for _, row in rows) else ""
        if meter:
            self.watts_from = "server" if meter == "power" else "gpu"
        for moment, row in rows:
            local = datetime.fromtimestamp(moment, book.zone)
            key = (local.date(), local.hour)
            if key[0] < self.begin or key[0] > self.end:
                continue
            self.first = min(self.first or key[0], key[0])
            place = self.hours.setdefault(key, {name: Mean() for name in OF_AN_HOUR})
            for ours, theirs in names.items():
                if theirs in row and (ours not in place or not place[ours].weight):
                    place.setdefault(ours, Mean()).add(row[theirs])
            if meter and row.get(meter) is not None:
                self.watts.setdefault(key, row[meter])

    # --- sums ---

    def mean(self, name: str) -> float | None:
        whole = Mean()
        for place in self.hours.values():
            if name in place:
                whole.add(place[name].value)
        return rounded(whole.value)

    def known_share(self) -> float | None:
        """Percent of the time of all servers in which somebody looked."""
        seen = sum(one.minutes["seen"] for one in self.servers.values())
        return share(seen, sum(len(self.days) * 1440 for _ in self.servers)) if self.servers else None


def availability(measured: Measured) -> dict[str, Any]:
    rows, whole = [], Counter()
    for name in sorted(measured.servers, key=natural):
        one, minutes = measured.servers[name], measured.servers[name].minutes
        whole.update(minutes)
        if not minutes["good"] + minutes["bad"]:
            continue
        falls = [length for length, _ in one.falls]
        rows.append({
            "server": name, "kind": one.kind,
            "share": share(minutes["good"], minutes["good"] + minutes["bad"]),
            "on": share(minutes["up"], minutes["up"] + minutes["off"]),
            "usable": share(minutes["usable"], minutes["usable"] + minutes["drained"] + minutes["down"]),
            "off_minutes": round(minutes["off"]), "down_minutes": round(minutes["down"]), "drained_minutes": round(minutes["drained"]), "planned_minutes": round(minutes["planned"]),
            "times": len(falls), "fell": sum(1 for _, fell in one.falls if fell), "longest_minutes": round(max(falls, default=0)),
            "days": [share(one.days[day][0], sum(one.days[day])) if day in one.days else None for day in measured.days],
        })
    times = sum(row["times"] for row in rows)
    return {
        "share": share(whole["good"], whole["good"] + whole["bad"]),
        "on": share(whole["up"], whole["up"] + whole["off"]),
        "usable": share(whole["usable"], whole["usable"] + whole["drained"] + whole["down"]),
        "times": times,
        "hours_between": round(whole["good"] / 60 / times, 1) if times else None,
        "hours_to_repair": round(whole["bad"] / 60 / times, 2) if times else None,
        "days": [day.isoformat() for day in measured.days],
        "servers": rows,
    }


# ---------------------------------------------------------------------------
# Troubles
# ---------------------------------------------------------------------------


REASON = re.compile(r"사유: (.*)$")


def troubles(book: ledger.Ledger, begin: float, end: float, now: float) -> dict[str, Any]:
    """What D-aquila saw itself, and from the time when it did not watch what Slurm wrote down about its nodes."""
    end = min(end, now)
    rows, planned = [], []
    for row in book.troubles(begin, end):
        reason = REASON.search(row["detail"])
        rows.append({**row, "reason": reason[1] if reason else "", "from": "watch"})
    seen = {}
    for row in rows:
        if row["kind"] in {"node.down", "node.drain", "server.down"}:  # The last one tells of a node while Slurm itself does not answer.
            seen.setdefault(row["server"], []).append(row)
    for event in together(book.slurm(begin, end)):
        until = event["ended"] or now
        if event["condition"] == "planned":
            planned.append({key: event[key] for key in ("server", "since", "ended", "reason")})
            continue
        same = [row for row in seen.get(event["server"], ()) if row["since"] < until + 60 and (row["ended"] or now) > event["since"] - 60]
        for row in same:
            row["reason"] = row["reason"] or event["reason"]
        # D-aquila may have come to watch only after it began.
        first = min((row for row in same if row["kind"] in ({"node.down", "server.down"} if event["condition"] == "down" else {"node.drain"})), key=lambda row: row["since"], default=None)
        if first:
            first["since"] = min(first["since"], event["since"])
        if same or until - event["since"] < alerts.START_AFTER:
            continue
        name, down = event["server"], event["condition"] == "down"
        detail = f"Slurm 상태 {event['state']}, 사유: {event['reason']}" if event["reason"] else f"Slurm 상태 {event['state']}"
        rows.append({
            "kind": "node.down" if down else "node.drain", "place": name, "since": event["since"], "ended": event["ended"], "server": name,
            "title": f"{name} 꺼짐" if down else f"{name} 점검 상태", "detail": detail, "reason": event["reason"], "from": "slurm",
        })
    for row in rows:
        row["seconds"] = round(ledger.overlap(begin, end, row["since"], row["ended"] or now))
        row["open"] = row["ended"] is None or row["ended"] > end
    rows.sort(key=lambda row: row["since"])
    kinds, servers = {}, {}
    for row in rows:
        for table, key in ((kinds, row["kind"]), (servers, row["server"])):
            if key:
                place = table.setdefault(key, {"number": 0, "seconds": 0, "longest": 0})
                place["number"] += 1
                place["seconds"] += row["seconds"]
                place["longest"] = max(place["longest"], row["seconds"])
    most = lambda table, name: [{name: key, **table[key]} for key in sorted(table, key=lambda key: (-table[key]["number"], -table[key]["seconds"], natural(key)))]
    return {"number": len(rows), "seconds": sum(row["seconds"] for row in rows), "open": sum(row["ended"] is None for row in rows), "rows": rows, "kinds": most(kinds, "kind"), "servers": most(servers, "server"), "planned": planned}


def together(events: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """Slurm writes a new line for every change. Lines that follow each other are one trouble."""
    found: list[dict[str, Any]] = []
    for event in events:
        condition = ledger.condition_of(event["state"])
        if condition is None:
            continue
        last = found[-1] if found else None
        if last and (last["server"], last["condition"]) == (event["server"], condition) and last["ended"] and event["since"] - last["ended"] <= 60:
            last.update(ended=event["ended"], reason=last["reason"] or event["reason"])
        else:
            found.append({**event, "condition": condition})
    return found


# ---------------------------------------------------------------------------
# Use, power and heat
# ---------------------------------------------------------------------------


USE = ("cpu", "memory", "gpu", "cpu_given", "gpu_given")


def use(measured: Measured, jobs: dict[date, dict[str, Any]]) -> dict[str, Any]:
    days, grid = [], {name: [[Mean() for _ in range(24)] for _ in range(7)] for name in ("cpu", "gpu")}
    of_day: dict[date, dict[str, Mean]] = {}
    for (day, hour), place in measured.hours.items():
        for name in (*USE, "network"):
            if name in place:
                of_day.setdefault(day, {}).setdefault(name, Mean()).add(place[name].value)
        for name, table in grid.items():
            table[day.weekday()][hour].add(place[name].value)
    for day in measured.days:
        means = of_day.get(day, {})
        row = {"day": day.isoformat(), **{name: rounded(means[name].value) if name in means else None for name in (*USE, "network")}}
        shares = (jobs.get(day) or {}).get("shares") or {}
        for name in ("cpu", "gpu"):  # Slurm itself knows best what it gave away, also for the time before D-aquila.
            if name in shares:
                row[f"{name}_given"] = rounded(min(100.0, 100 * shares[name].get("given", 0) / shares[name]["all"]))
        days.append(row)
    servers = [
        {"server": name, "kind": one.kind, **{key: rounded(one.means[key].value) for key in ("cpu", "memory", "gpu", "gpu_given", "network")}, **{key: rounded(one.most[key]) for key in ("cpu_max", "memory_max", "gpu_max")}}
        for name, one in sorted(measured.servers.items(), key=lambda item: natural(item[0])) if one.means["cpu"].weight or one.means["gpu"].weight
    ]

    def over_days(name: str) -> float | None:
        whole = Mean()
        for row in days:
            whole.add(row[name])
        return rounded(whole.value)

    return {
        "of": "nodes" if measured.of_nodes else "all",
        **{name: measured.mean(name) for name in ("cpu", "memory", "gpu", "network")}, **{name: over_days(name) for name in ("cpu_given", "gpu_given")},
        "days": days, "servers": servers,
        "grid": {name: [[rounded(cell.value) for cell in line] for line in table] if any(cell.weight for line in table for cell in line) else None for name, table in grid.items()},
    }


def power(measured: Measured, price: float | None, zone: tzinfo | None) -> dict[str, Any]:
    days = []
    for day in measured.days:
        watts = [measured.watts[day, hour] for hour in range(24) if (day, hour) in measured.watts]
        days.append({"day": day.isoformat(), "kwh": rounded(sum(watts) / 1000) if watts else None, "mean": round(sum(watts) / len(watts)) if watts else None, "peak": round(max(watts)) if watts else None, "hours": len(watts)})
    hours = measured.watts
    kwh = sum(hours.values()) / 1000 if hours else None
    peak = max(hours, key=lambda key: hours[key]) if hours else None
    servers = [
        {"server": name, "kwh": rounded(one.kwh), "mean": rounded(one.means["watts"].value, 0), "peak": rounded(one.most["watts_max"], 0),
         "gpu_heat": rounded(one.most["gpu_heat"], 0), "cpu_heat": rounded(one.most["cpu_heat"], 0), "air": rounded(one.most["air"], 0), "hot_hours": one.hot_hours}
        for name, one in sorted(measured.servers.items(), key=lambda item: natural(item[0])) if one.kwh is not None or any(one.most[key] is not None for key in ("gpu_heat", "cpu_heat", "air"))
    ]
    top = lambda key: max((row[key] for row in servers if row[key] is not None), default=None)
    return {
        "kwh": rounded(kwh), "mean": round(sum(hours.values()) / len(hours)) if hours else None, "from": measured.watts_from,
        "peak": round(hours[peak]) if peak else None, "peak_time": datetime(peak[0].year, peak[0].month, peak[0].day, peak[1], tzinfo=zone).timestamp() if peak else None,
        # Hours without a number are not guessed. The page says how many of them there are.
        "hours": len(hours), "hours_all": 24 * len(measured.days),
        "price": price, "money": round(kwh * price) if kwh is not None and price else None,
        "days": days, "servers": servers,
        "heat": {"limit": measured.limits.gpu, "gpu": top("gpu_heat"), "cpu": top("cpu_heat"), "air": top("air"), "hot_hours": sum(row["hot_hours"] for row in servers)},
    }


# ---------------------------------------------------------------------------
# Jobs
# ---------------------------------------------------------------------------


OUTCOMES = {"completed": "done", "timeout": "timeout", "out_of_memory": "memory", "cancelled": "cancelled"}
RUNNING = {"running", "pending", "suspended", "requeued", "resizing", "completing", "configuring"}


def outcome_of(state: str) -> str:
    return "running" if state in RUNNING else OUTCOMES.get(state, "failed")


class Pile:
    """The jobs of one user, account or partition."""

    def __init__(self) -> None:
        self.outcomes: Counter[str] = Counter()
        self.sums = [0.0] * 5

    def add(self, state: str, number: int, *sums: float) -> None:
        self.outcomes[outcome_of(state)] += number
        for place, value in enumerate(sums):
            self.sums[place] += value

    def row(self) -> dict[str, Any]:
        nodes, cores, cards, waited, started = self.sums
        ended = {name: number for name, number in self.outcomes.items() if name != "running"}
        return {
            "number": sum(ended.values()), **{name: ended.get(name, 0) for name in ("done", "failed", "timeout", "memory", "cancelled")},
            "node_hours": round(nodes / 3600, 1), "cpu_hours": round(cores / 3600, 1), "gpu_hours": round(cards / 3600, 1), "wait": round(waited / started) if started else None,
        }


def job_sums(days: dict[date, dict[str, Any]], asked: list[date]) -> dict[str, Any] | None:
    """None: nobody knows anything about jobs in this time."""
    if not days:
        return None
    whole, tables, by_day = Pile(), {"users": {}, "accounts": {}, "partitions": {}}, []
    lists: dict[str, list[Any]] = {}
    # Many users in a year are many rows. Added up once, they go into the three tables.
    of_all: dict[tuple[str, str, str, str], list[float]] = {}
    for day in asked:
        if day not in days:
            by_day.append({"day": day.isoformat(), "number": None, "cpu_hours": None, "gpu_hours": None})
            continue
        of_day = Pile()
        for user, account, partition, state, *sums in days[day]["rows"]:
            of_day.add(state, *sums)
            old_sums = of_all.setdefault((user, account, partition, state), [0] * len(sums))
            for place, value in enumerate(sums):
                old_sums[place] += value
        by_day.append({"day": day.isoformat(), **{key: of_day.row()[key] for key in ("number", "cpu_hours", "gpu_hours")}})
        for name in ("waits", "lengths", "cores", "nodes", "cards"):
            values = days[day].get(name) or []
            old = lists.setdefault(name, [[0, 0.0] if isinstance(value, list) else 0 for value in values])
            lists[name] = [[one[0] + new[0], one[1] + new[1]] if isinstance(new, list) else one + new for one, new in zip(old, values)]
    for (user, account, partition, state), sums in of_all.items():
        for pile in (whole, *(tables[name].setdefault(key, Pile()) for name, key in (("users", user), ("accounts", account), ("partitions", partition)))):
            pile.add(state, *sums)
    order = lambda table: [{"name": key, **table[key].row()} for key in sorted(table, key=lambda key: (-table[key].sums[2], -table[key].sums[1], natural(key)))]

    def steps(name: str, edges: tuple[int, ...]) -> list[dict[str, Any]]:
        rows = zip((*edges, None), lists.get(name) or [])
        return [{"most": edge, "number": value[0], "cpu_hours": round(value[1] / 3600, 1)} if isinstance(value, list) else {"most": edge, "number": value} for edge, value in rows]

    return {
        **whole.row(), "known_days": len(days), "days": by_day, **{name: order(table) for name, table in tables.items()},
        "waits": steps("waits", ledger.WAITS), "lengths": steps("lengths", ledger.LENGTHS),
        "cores": steps("cores", ledger.CORES), "nodes": steps("nodes", ledger.NODES), "cards": steps("cards", ledger.CARDS),
    }


# ---------------------------------------------------------------------------
# Storage and disks
# ---------------------------------------------------------------------------


def slope(points: list[tuple[int, float]]) -> float | None:
    """How much more there is every day, by the line that fits all points best."""
    if len(points) < LEAST_GROWTH_DAYS or points[-1][0] - points[0][0] < LEAST_GROWTH_DAYS - 1:
        return None
    middle, mean = sum(x for x, _ in points) / len(points), sum(y for _, y in points) / len(points)
    return sum((x - middle) * (y - mean) for x, y in points) / sum((x - middle) ** 2 for x, _ in points)


def storage(book: ledger.Ledger, begin: date, end: date) -> list[dict[str, Any]]:
    places: dict[str, list[dict[str, Any]]] = {}
    for row in book.storage(min(begin, end - timedelta(days=GROWTH_DAYS)), end):
        places.setdefault(row["place"], []).append(row)
    found = []
    for place, rows in places.items():
        inside = [row for row in rows if row["day"] >= begin.isoformat()]
        if not inside:
            continue
        first, last = inside[0], inside[-1]
        recent = [row for row in rows if row["day"] >= (end - timedelta(days=GROWTH_DAYS)).isoformat() and abs(row["total"] - last["total"]) < last["total"] / 100]
        per_day = slope([(date.fromisoformat(row["day"]).toordinal(), row["used"]) for row in recent])
        full_in = (last["total"] - last["used"]) / per_day if per_day and per_day > last["total"] / 1e5 else None
        found.append({
            "place": place, "label": last["label"], "kind": last["kind"], "total": last["total"],
            "first_day": first["day"], "last_day": last["day"], "begin": first["used"], "end": last["used"],
            "begin_percent": rounded(100 * first["used"] / first["total"]), "percent": rounded(100 * last["used"] / last["total"]),
            "growth": last["used"] - first["used"] if first is not last else None, "per_day": round(per_day) if per_day is not None else None,
            # Further ahead nobody can see.
            "full_in": round(full_in) if full_in is not None and full_in < 3 * 365 else None,
            "full_day": (date.fromisoformat(last["day"]) + timedelta(days=round(full_in))).isoformat() if full_in is not None and full_in < 3 * 365 else None,
            "days": [{"day": row["day"], "percent": rounded(100 * row["used"] / row["total"])} for row in inside],
        })
    return sorted(found, key=lambda row: (-row["percent"], row["place"]))


def disks_now(boxes: Iterable[dict[str, Any]] | None) -> dict[str, Any]:
    count, rows = Counter(), []
    for box in boxes or []:
        for bay in box["slots"]:
            count[bay["state"]] += 1
            if bay["state"] in {"failed", "warn", "rebuild"}:
                rows.append({"name": box["name"], "slot": bay.get("called") or bay["slot"], **{key: bay.get(key) for key in ("state", "why", "model", "serial", "size", "percent")}})
    order = {"failed": 0, "rebuild": 1, "warn": 2}
    return {"count": sum(count.values()) - count["empty"], "states": {key: count[key] for key in ("ok", "spare", "rebuild", "warn", "failed", "unknown")}, "rows": sorted(rows, key=lambda row: (order[row["state"]], natural(row["name"]), row["slot"]))}


# ---------------------------------------------------------------------------
# Advice
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Rule:
    """One line of advice: when it is given is in find, what to do and why in plain words."""

    code: str
    urgent: str  # "now", "soon" or "plan"
    find: Callable[[dict[str, Any]], list[dict[str, Any]]]
    what: str
    why: str
    # Speaks of what is there now, so an old report does not have it.
    of_now: bool = True


def listed(names: Iterable[str], most: int = 6) -> str:
    return alerts.listed(sorted(dict.fromkeys(names), key=natural), most)


def one_line(names: list[str], **values: Any) -> list[dict[str, Any]]:
    names = sorted(dict.fromkeys(names), key=natural)
    return [{"servers": names, "count": len(names), **values}] if names else []


def bays_that(state: str) -> Callable[[dict[str, Any]], list[dict[str, Any]]]:
    return lambda report: one_line([f"{row['name']} {row['slot'] if isinstance(row['slot'], str) else '#%s' % row['slot']}" for row in report["storage"]["disks"]["rows"] if row["state"] == state])


def parts_that(level: str) -> Callable[[dict[str, Any]], list[dict[str, Any]]]:
    # A disk has a line of its own.
    return lambda report: one_line([f"{row['server']} {row['name']}" for row in report["hardware"]["health"] or [] if row["level"] == level and row["part"] != "disk"])


def full_storage(level: str) -> Callable[[dict[str, Any]], list[dict[str, Any]]]:
    """"full" is over the limit of the alarm that is in the report, "high" comes close to it, and "grows" gets there soon at this speed."""

    def level_of(row: dict[str, Any], limit: int) -> str:
        if row["percent"] >= limit - STORAGE_CLOSE:
            return "full" if row["percent"] >= limit else "high"
        return "grows" if row["full_in"] is not None and row["full_in"] <= STORAGE_SOON else ""

    return lambda report: [{"servers": [row["place"]], "count": 1, "percent": row["percent"], "full_in": row["full_in"]} for row in report["storage"]["places"] if level_of(row, report["storage"]["limit"]) == level]


def warranties(report: dict[str, Any], over: bool) -> list[dict[str, Any]]:
    rows = [row for row in report["equipment"]["ending"] if (row["days"] < 0) == over]
    return one_line([row["label"] for row in rows], until=min((row["until"] for row in rows), default=""))


def idle_cards(report: dict[str, Any]) -> list[dict[str, Any]]:
    return one_line([row["server"] for row in report["use"]["servers"] if (row["gpu_given"] or 0) >= GIVEN_AT_LEAST and row["gpu"] is not None and row["gpu"] <= row["gpu_given"] * USED_AT_MOST / 100])


def nodes_that(condition: str) -> Callable[[dict[str, Any]], list[dict[str, Any]]]:
    return lambda report: one_line([row["label"] for row in report["equipment"]["servers"] if row["condition"] == condition])


def still(kind: str) -> Callable[[dict[str, Any]], list[dict[str, Any]]]:
    """The servers with a trouble of this kind that was not over yet. A mere sign of one is not among them."""
    return lambda report: one_line([row["server"] for row in report["troubles"]["rows"] if row["kind"] == kind and row["open"] and row["server"] and (kind == "link.down" or not row["place"].endswith(" weak"))])


def hot_rooms(report: dict[str, Any]) -> list[dict[str, Any]]:
    times = sum(row["kind"] == "room.hot" for row in report["troubles"]["rows"])
    return [{"servers": [], "count": times}] if times else []


# The most urgent first. What is not in here is not advised.
RULES = (
    Rule("disk.failed", "now", bays_that("failed"), "고장 난 디스크를 교체하세요.", "{names}: 고장 난 디스크가 {count}개 있습니다. 하나가 더 고장 나면 데이터를 잃을 수 있습니다."),
    Rule("part.bad", "now", parts_that("bad"), "고장 난 부품을 교체하세요.", "{names}: 서버의 관리 보드가 고장으로 알린 부품이 {count}개 있습니다."),
    Rule("gpu.failed", "now", still("gpu.failed"), "고장 난 GPU를 점검하세요.", "{names}: 리포트를 만든 때에 GPU가 고장을 알리거나 보이지 않는 서버가 {count}대 있습니다. 서버를 다시 켜 보고, 그대로이면 제조사에 문의하세요."),
    Rule("node.down", "now", nodes_that("down"), "꺼져 있는 서버를 확인하세요.", "{names}: 리포트를 만든 때에 응답하지 않는 서버가 {count}대 있습니다."),
    Rule("storage.full", "now", full_storage("full"), "저장 공간을 비우거나 늘리세요.", "{names}: {percent}% 찼습니다. 가득 차면 작업이 파일을 쓰지 못하고 멈춥니다.", of_now=False),
    Rule("storage.soon", "soon", full_storage("high"), "저장 공간을 정리하거나 늘릴 계획을 세우세요.", "{names}: {percent}% 찼습니다.", of_now=False),
    Rule("storage.grows", "soon", full_storage("grows"), "저장 공간을 정리하거나 늘릴 계획을 세우세요.", "{names}: {percent}% 찼고, 이 속도면 {full_in}일 뒤에 가득 찹니다.", of_now=False),
    Rule("disk.warn", "soon", bays_that("warn"), "이상 징후가 있는 디스크를 미리 교체하세요.", "{names}: 곧 고장 날 수 있다고 스스로 알린 디스크가 {count}개 있습니다."),
    Rule("part.warn", "soon", parts_that("warn"), "이상을 알린 부품을 확인하세요.", "{names}: 서버의 관리 보드가 주의가 필요하다고 알린 부품이 {count}개 있습니다."),
    Rule("node.often", "soon", lambda report: one_line([row["server"] for row in report["availability"]["servers"] if row["fell"] >= OFTEN], times=OFTEN), "자주 멈추는 서버를 점검하세요.", "{names}: 이 기간에 {times}번 이상 멈춘 서버가 {count}대 있습니다. 메모리, 전원, 온도를 차례로 확인하세요.", of_now=False),
    Rule("node.drained", "soon", nodes_that("warn"), "점검 상태로 남은 노드를 다시 쓸 수 있게 하세요.", "{names}: 점검 상태라서 새 작업을 받지 않는 노드가 {count}대 있습니다."),
    Rule("gpu.hot", "soon", lambda report: one_line([row["server"] for row in report["power"]["servers"] if row["hot_hours"]], limit=report["power"]["heat"]["limit"]), "뜨거워지는 GPU의 냉각을 확인하세요.", "{names}: GPU 온도가 {limit}°C를 넘은 때가 있습니다. 흡기 필터, 팬, 서버실 온도를 확인하세요.", of_now=False),
    Rule("room.hot", "soon", hot_rooms, "서버실의 냉방을 점검하세요.", "이 기간에 서버실이 너무 더웠던 때가 {count}번 있습니다. 더운 곳에서는 부품이 빨리 고장 나고 서버가 스스로 꺼질 수 있습니다.", of_now=False),
    Rule("link.down", "soon", still("link.down"), "끊기거나 느려진 네트워크 연결을 확인하세요.", "{names}: 전에 연결되어 있던 포트가 끊기거나 느려진 서버가 {count}대 있습니다. 케이블과 스위치를 확인하세요."),
    Rule("warranty.over", "soon", lambda report: warranties(report, True), "보증이 끝난 장비의 연장 견적을 받으세요.", "{names}: 보증이 끝난 장비가 {count}대 있습니다. 고장 나면 부품을 따로 사야 합니다."),
    Rule("warranty.ends", "plan", lambda report: warranties(report, False), "보증이 곧 끝나는 장비의 연장 견적을 받으세요.", "{names}: 90일 안에 보증이 끝나는 장비가 {count}대 있습니다. 가장 빠른 날은 {until}입니다."),
    Rule("alarms.none", "soon", lambda report: [] if report["facts"]["alarms"] else [{"servers": [], "count": 0}], "장애 알림을 받을 곳을 정하세요.", "지금은 장애가 나도 아무에게도 알림이 가지 않습니다."),
    Rule("gpu.idle", "plan", idle_cards, "GPU를 받아 놓고 쓰지 않는 작업을 확인하세요.", "{names}: 작업에 준 GPU가 대부분 쉬고 있었던 서버가 {count}대 있습니다.", of_now=False),
    Rule("versions.differ", "plan", lambda report: one_line(report["facts"]["different"]), "서버들의 버전을 맞추세요.", "{names}: 운영체제, 드라이버, 펌웨어 가운데 다른 서버와 버전이 다른 것이 있는 서버가 {count}대 있습니다."),
)
URGENT = ("now", "soon", "plan")


def advice(report: dict[str, Any]) -> list[dict[str, Any]]:
    rows = []
    for rule in RULES:
        if rule.of_now and not report["facts"]["now"]:
            continue
        for found in rule.find(report):
            words = {**found, "names": listed(found["servers"])}
            rows.append({"code": rule.code, "urgent": rule.urgent, **found, "what": rule.what, "why": rule.why.format(**words)})
    return sorted(rows, key=lambda row: URGENT.index(row["urgent"]))


def light(report: dict[str, Any]) -> tuple[str | None, list[str]]:
    """Red, yellow or green, and the reasons as codes. None: nobody looked, and that is not green."""
    urgent = [row["code"] for row in report["advice"] if row["urgent"] == "now"]
    known = report["availability"]["share"]
    if known is not None and known < 97:
        urgent.append("availability")
    if urgent:
        return "bad", list(dict.fromkeys(urgent))
    soon = [row["code"] for row in report["advice"] if row["urgent"] == "soon"]
    if known is not None and known < 99.5:
        soon.append("availability")
    return ("warn", list(dict.fromkeys(soon))) if soon else ("good" if known is not None else None, [])


# ---------------------------------------------------------------------------
# Equipment and changes
# ---------------------------------------------------------------------------


def equipment(servers: list[dict[str, Any]], warranty: dict[str, list[dict[str, Any]]]) -> dict[str, Any]:
    dated = {row["name"]: row for row in warranty.get("servers") or []}
    rows = []
    for server in servers:
        about, versions = dated.get(server["name"]) or {}, server.get("versions") or {}
        rows.append({
            "server": server["name"], "label": server["label"], "kind": server["kind"], "condition": server.get("condition") or "",
            "vendor": server["vendor"], "model": server["model"], "virtual": bool(server.get("virtual")), "tag": about.get("tag") or "", "serial": server.get("serial") or "",
            "until": about.get("until") or "", "days": about.get("days"),
            "cores": server.get("cpu_total") or None, "memory_gb": round(server["mem_total_mb"] / 1024) if server.get("mem_total_mb") else None,
            "gpus": server.get("gpu_total") or 0, "gpu_model": server.get("gpu_model") or "",
            **{key: versions.get(key) or "" for key in upkeep.VERSIONS},
        })
    others = [{"label": row["label"], "tag": row["tag"], "until": row["until"], "days": row["days"]} for row in warranty.get("others") or []]
    ending = [{key: row[key] for key in ("label", "until", "days")} for row in upkeep.ending({key: warranty.get(key) or [] for key in ("servers", "others")}) if row["days"] <= upkeep.SOON]
    nodes = [row for row in rows if row["kind"] != BOX]
    return {"servers": sorted(rows, key=lambda row: natural(row["label"])), "others": others, "ending": ending, "sums": {"servers": len(nodes), "cores": sum(row["cores"] or 0 for row in nodes), "gpus": sum(row["gpus"] for row in nodes), "memory_gb": sum(row["memory_gb"] or 0 for row in nodes)}}


def audit_rows(path: Path, begin: float, end: float) -> dict[str, Any]:
    """What people changed in D-aquila. Who only signed in is counted."""
    rows, logins = [], 0
    try:
        with path.open(encoding="utf-8", errors="replace") as lines:
            for line in lines:
                try:
                    entry = json.loads(line)
                    moment = datetime.fromisoformat(entry["time"]).timestamp()
                except (ValueError, KeyError, TypeError):
                    continue
                if not begin <= moment < end:
                    continue
                action = str(entry.get("action") or "")
                if action.startswith("auth."):
                    logins += action == "auth.login" and entry.get("status") == "ok"
                elif action not in {"report.note", "report.test"}:  # Work on the report itself is no change.
                    detail = entry.get("detail")
                    rows.append({"time": moment, "user": str(entry.get("user") or "")[:64], "action": action[:80], "status": str(entry.get("status") or "")[:20], "detail": detail if isinstance(detail, dict) and len(line) < 4000 else {}})
    except OSError:
        pass
    return {"rows": rows[-1000:], "logins": logins}


def changes(book: ledger.Ledger, path: Path, begin: float, end: float, now: float) -> dict[str, Any]:
    first = book.first_day()
    known = ledger.start_of(date.fromisoformat(first), book.zone) if first else now
    servers = book.servers()
    # Every server is new on the first day of the ledger. That says nothing.
    new = [{"server": name, "time": about["first"]} for name, about in servers.items() if max(begin, known + 2 * 86400) <= about["first"] < end]
    gone = [{"server": name, "time": about["last"]} for name, about in servers.items() if begin <= about["last"] < end and now - about["last"] > 86400]
    order = lambda rows: sorted(rows, key=lambda row: (row["time"], natural(row["server"])))
    return {**audit_rows(path, begin, end), "new": order(new), "gone": order(gone), "versions": book.changes(begin, end)}


# ---------------------------------------------------------------------------
# The whole report
# ---------------------------------------------------------------------------


def make(book: ledger.Ledger, graphs: Callable[[float, float], list[tuple[int, dict[str, float]]]], ask: Callable[[], dict[str, Any]], begin: date, end: date, tell: Callable[[float, str], None] = lambda _part, _step: None, now: float | None = None, limits: alerts.Limits = alerts.Limits()) -> dict[str, Any]:
    """limits: those of today, also for days when others were chosen. ask() gives what is there now: servers, warranty, different, disks, alarms, audit, price, hardware and the name of the cluster."""
    now = time.time() if now is None else now
    zone, today = book.zone, ledger.day_of(now, book.zone)
    end = min(end, today)
    length = (end - begin).days + 1
    before_begin, before_end = begin - timedelta(days=length), begin - timedelta(days=1)
    first, last = ledger.start_of(begin, zone), ledger.start_of(end + timedelta(days=1), zone)
    earlier = ledger.start_of(before_begin, zone)

    measured = Measured(book, begin, end, graphs, lambda part: tell(0.4 * part, "servers"), limits)
    before = Measured(book, before_begin, before_end, graphs, lambda part: tell(0.4 + 0.3 * part, "before"), limits)
    tell(0.72, "jobs")
    days = days_between(begin, end)
    of_days = book.jobs(begin, end)
    tell(0.85, "now")
    facts = ask()
    price = facts.get("price")
    report: dict[str, Any] = {
        "range": {"begin": begin.isoformat(), "end": end.isoformat(), "days": length, "before": {"begin": before_begin.isoformat(), "end": before_end.isoformat()}, "zone": str(getattr(zone, "key", "") or ""), "over": now >= last},
        "made": {"time": now, "version": 1},
        "facts": {"now": (today - end).days <= STILL_NOW, "alarms": bool(facts.get("alarms")), "different": facts.get("different") or []},
        "cluster": facts.get("cluster") or "",
        "availability": availability(measured),
        "troubles": troubles(book, first, last, now),
        "use": use(measured, of_days),
        "jobs": job_sums(of_days, days),
        "storage": {"limit": limits.storage, "places": storage(book, begin, end), "disks": disks_now(facts.get("disks")), "events": book.disks(first, last)},
        "power": power(measured, price, zone),
        "hardware": {"events": None, "health": None, "inventory": None, **(facts.get("hardware") or {})},
        "equipment": equipment(facts.get("servers") or [], facts.get("warranty") or {}),
        "changes": changes(book, facts["audit"], first, last, now),
    }
    del of_days  # Before the other half of a long time comes into memory.
    if not report["facts"]["now"]:
        # What is broken today says nothing about a time long ago.
        report["storage"]["disks"] = disks_now(None)
        report["hardware"] |= {"health": None, "inventory": None}
    report["advice"] = advice(report)
    report["glance"] = glance(report, before, troubles(book, earlier, first, now), book.jobs(before_begin, before_end), storage(book, before_begin, before_end), price, zone)
    report["known"] = known_since(book, measured)
    report["missing"] = missing(book, report, measured)
    tell(1.0, "done")
    return report


def glance(report: dict[str, Any], before: Measured, troubles_before: dict[str, Any], jobs_before: dict[date, dict[str, Any]], storage_before: list[dict[str, Any]], price: float | None, zone: tzinfo | None) -> dict[str, Any]:
    """The key numbers, each with the one of the time before. None there: too little is known of that time to compare."""
    length = report["range"]["days"]
    compare = (before.known_share() or 0) >= KNOWN_ENOUGH
    old_use, old_power, old_there = use(before, jobs_before), power(before, price, zone), availability(before)
    old_jobs = job_sums(jobs_before, before.days) if len(jobs_before) >= length * NEARLY_ALL else None
    hours_known = lambda numbers: numbers["hours"] >= numbers["hours_all"] * NEARLY_ALL

    def pair(value: Any, old: Any, comparable: bool) -> dict[str, Any]:
        return {"value": value, "before": old if comparable else None}

    def growth(rows: list[dict[str, Any]]) -> float | None:
        """None after a single day. That says nothing about how it grows."""
        known = [row["growth"] for row in rows if row["growth"] is not None]
        return sum(known) if known else None

    places, old_places = report["storage"]["places"], storage_before
    same_places = {row["place"] for row in old_places} == {row["place"] for row in places}
    used, total = sum(row["end"] for row in places), sum(row["total"] for row in places)
    colour, because = light(report)
    events = report["storage"]["events"]
    watched = bool(report["availability"]["servers"] or report["troubles"]["rows"])  # No trouble is only good news when somebody looked.
    return {
        "light": colour, "because": because,
        "availability": pair(report["availability"]["share"], old_there["share"], compare),
        "troubles": pair(report["troubles"]["number"] if watched else None, troubles_before["number"], compare),
        "trouble_seconds": pair(report["troubles"]["seconds"] if watched else None, troubles_before["seconds"], compare),
        **{name: pair(report["use"][name], old_use[name], old_use[name] is not None and sum(row[name] is not None for row in old_use["days"]) >= length / 2) for name in USE},
        "jobs": pair(report["jobs"]["number"] if report["jobs"] else None, old_jobs["number"] if old_jobs else None, bool(old_jobs)),
        "cpu_hours": pair(report["jobs"]["cpu_hours"] if report["jobs"] else None, old_jobs["cpu_hours"] if old_jobs else None, bool(old_jobs)),
        "gpu_hours": pair(report["jobs"]["gpu_hours"] if report["jobs"] else None, old_jobs["gpu_hours"] if old_jobs else None, bool(old_jobs)),
        "kwh": pair(report["power"]["kwh"], old_power["kwh"], hours_known(old_power) and old_power["from"] == report["power"]["from"]),
        "money": pair(report["power"]["money"], old_power["money"], hours_known(old_power) and old_power["from"] == report["power"]["from"]),
        "storage_percent": pair(rounded(100 * used / total) if total else None, rounded(100 * sum(row["end"] for row in old_places) / (sum(row["total"] for row in old_places) or 1)) if old_places else None, same_places),
        "storage_growth": pair(growth(places), growth(old_places), same_places and all((date.fromisoformat(row["first_day"]) - before.begin).days <= length * (1 - NEARLY_ALL) for row in old_places)),
        "disks_failed": pair(sum(row["what"].startswith("failed") for row in events), None, False),
        "disks_replaced": pair(sum(row["what"] == "replaced" for row in events), None, False),
        "parts_bad": pair(None if report["hardware"]["health"] is None else sum(row["level"] == "bad" for row in report["hardware"]["health"]), None, False),
        "warranties": pair(len(report["equipment"]["ending"]) if report["facts"]["now"] else None, None, False),
    }


def known_since(book: ledger.Ledger, measured: Measured) -> dict[str, Any]:
    """The first day of which something is known, for each kind."""
    first = lambda question: next((row[0] for row in book.read(question)), None)
    moment = lambda when: ledger.day_of(when, book.zone).isoformat() if when else None
    return {
        "servers": book.first_day(), "storage": first("SELECT MIN(day) FROM storage"), "jobs": first("SELECT MIN(day) FROM jobs"),
        "troubles": moment(min(filter(None, (first("SELECT MIN(since) FROM troubles"), first("SELECT MIN(since) FROM slurm"))), default=None)),
        "disks": moment(first("SELECT MIN(time) FROM disks")), "share": measured.known_share(), "every": ledger.LOOK_EVERY,
    }


def why_not_written(trouble: str) -> str:
    """What SQLite says, for people."""
    if "full" in trouble or "No space" in trouble:
        return "서버의 디스크가 가득 찼습니다."
    return "서버의 디스크에 쓸 수 없습니다." if re.search("readonly|read-only|Read-only|unable to open", trouble) else trouble


def missing(book: ledger.Ledger, report: dict[str, Any], measured: Measured) -> list[dict[str, Any]]:
    """What the report cannot say, and why. The page has a sentence for every code."""
    rows = []

    def tell(chapter: str, code: str, **values: Any) -> None:
        rows.append({"chapter": chapter, "code": code, **values})

    accounting = book.fact("accounting") or {}
    if book.trouble:
        tell("all", "ledger-broken", why=why_not_written(book.trouble))
    if not measured.servers:
        tell("availability", "nothing-yet")
    elif measured.first and measured.first > measured.begin:
        tell("availability", "known-later", since=measured.first.isoformat())
    # The jobs of a day are summed up when it is over.
    over = report["range"]["days"] - (not report["range"]["over"])
    if report["jobs"] is None and not over:
        tell("jobs", "day-not-over")
    elif report["jobs"] is None:
        without = not accounting.get("ok") and not book.filled("jobs")
        tell("jobs", "no-accounting" if without else "no-jobs", why=accounting.get("why") or "" if without else "")
    elif report["jobs"]["known_days"] < over:
        tell("jobs", "some-days", known=report["jobs"]["known_days"], of=over)
    use_of = report["use"]
    if use_of["cpu"] is None:
        tell("use", "no-numbers")
    if use_of["gpu"] is None:
        tell("use", "no-gpu-numbers" if report["equipment"]["sums"]["gpus"] else "no-gpus")
    if not report["storage"]["places"]:
        tell("storage", "no-storage")
    elif all(row["per_day"] is None for row in report["storage"]["places"]):
        tell("storage", "too-few-days", least=LEAST_GROWTH_DAYS)
    if not report["facts"]["now"]:
        tell("storage", "long-ago")
    elif not report["storage"]["disks"]["count"]:
        tell("storage", "no-disks")
    if report["power"]["kwh"] is None:
        tell("power", "no-watts")
    elif report["power"]["from"] == "gpu":
        tell("power", "only-gpus")
    if report["power"]["kwh"] is not None and report["power"]["hours"] < 0.95 * report["power"]["hours_all"] and report["range"]["over"]:
        tell("power", "some-hours", known=report["power"]["hours"], of=report["power"]["hours_all"])
    if not report["facts"]["now"]:
        tell("hardware", "long-ago")
    elif report["hardware"]["health"] is None:
        tell("hardware", "no-parts")
    if not report["facts"]["now"]:
        tell("equipment", "as-of-today")
    return rows


# ---------------------------------------------------------------------------
# Making takes a while, so it runs beside the page
# ---------------------------------------------------------------------------


class Maker:
    """Makes one report after the other and remembers the last ones."""

    KEPT = 6

    def __init__(self, make_one: Callable[[date, date, Callable[[float, str], None]], dict[str, Any]], today: Callable[[], date]) -> None:
        self.make_one = make_one
        self.today = today
        self._known: dict[tuple[date, date], dict[str, Any]] = {}
        self._lock = threading.Lock()
        self._turn = threading.Lock()

    def _good_for(self, end: date) -> float:
        """What is there now is in every report. The numbers of a day that still goes on change all the time."""
        return 300 if end >= self.today() else 1800

    def ask(self, begin: date, end: date, fresh: bool = False) -> dict[str, Any]:
        """{"state": "making", "share", "step"}, {"state": "ready", "report"} or {"state": "failed", "why"}."""
        with self._lock:
            item = self._known.get((begin, end))
            old = item and item["state"] != "making" and (fresh or time.monotonic() - item["at"] > (60 if item["state"] == "failed" else self._good_for(end)))
            if item is None or old:
                item = {"state": "making", "share": 0.0, "step": "waiting", "at": time.monotonic()}
                self._known[begin, end] = item
                for key in sorted((key for key in self._known if self._known[key]["state"] != "making"), key=lambda key: self._known[key]["at"])[:-self.KEPT or None]:
                    del self._known[key]
                threading.Thread(target=self._work, args=(begin, end, item), name="report", daemon=True).start()
            return {key: value for key, value in item.items() if key != "at"}

    def wait(self, begin: date, end: date, most: float = 600) -> dict[str, Any] | None:
        """The report itself, for the file and the mail. None: it could not be made."""
        until = time.monotonic() + most
        while time.monotonic() < until:
            answer = self.ask(begin, end)
            if answer["state"] != "making":
                return answer.get("report")
            time.sleep(0.2)
        return None

    def forget(self) -> None:
        """After somebody changed a setting that is in every report."""
        with self._lock:
            for key in [key for key, item in self._known.items() if item["state"] != "making"]:
                del self._known[key]

    def _work(self, begin: date, end: date, item: dict[str, Any]) -> None:
        def tell(part: float, step: str) -> None:
            item.update(share=round(part, 2), step=step)

        with self._turn:
            try:
                done = {"state": "ready", "report": self.make_one(begin, end, tell)}
            except Exception as exc:  # noqa: BLE001 - the page says so and can try again.
                log.exception("Could not make the report from %s to %s", begin, end)
                done = {"state": "failed", "why": ledger.said(exc) or type(exc).__name__}
        with self._lock:
            item.update(done, at=time.monotonic())


# ---------------------------------------------------------------------------
# The Excel file
# ---------------------------------------------------------------------------


# The place of each kind of cell in the styles below.
STYLES = {"text": 0, "head": 1, "whole": 2, "number": 3, "date": 4, "time": 5, "percent": 6, "raw": 7, "title": 8}
NOT_IN_XML = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")
STYLE_SHEET = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
    '<numFmts count="4"><numFmt numFmtId="164" formatCode="#,##0.0"/><numFmt numFmtId="165" formatCode="yyyy\\-mm\\-dd"/><numFmt numFmtId="166" formatCode="yyyy\\-mm\\-dd\\ hh:mm"/><numFmt numFmtId="167" formatCode="0.0#"/></numFmts>'
    '<fonts count="3"><font><sz val="10"/><name val="Malgun Gothic"/></font><font><b/><sz val="10"/><color rgb="FFFFFFFF"/><name val="Malgun Gothic"/></font><font><b/><sz val="14"/><name val="Malgun Gothic"/></font></fonts>'
    '<fills count="3"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill><fill><patternFill patternType="solid"><fgColor rgb="FF1F5C99"/><bgColor indexed="64"/></patternFill></fill></fills>'
    '<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders><cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
    '<cellXfs count="9"><xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/><xf numFmtId="0" fontId="1" fillId="2" borderId="0" xfId="0" applyFont="1" applyFill="1"/>'
    + "".join(f'<xf numFmtId="{number}" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/>' for number in (3, 164, 165, 166, 167))
    + '<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0" quotePrefix="1"/><xf numFmtId="0" fontId="2" fillId="0" borderId="0" xfId="0" applyFont="1"/></cellXfs></styleSheet>'
)


@dataclass
class Sheet:
    title: str
    # The heading of each column and what is in it: text, whole, number, percent, date or time.
    columns: list[tuple[str, str]]
    rows: list[list[Any]]


def column_name(number: int) -> str:
    name = ""
    while number >= 0:
        name = chr(65 + number % 26) + name
        number = number // 26 - 1
    return name


def days_of_excel(value: Any, zone: tzinfo | None) -> float | None:
    """Excel counts days from the end of 1899, by the clock on the wall."""
    if isinstance(value, str):
        try:
            return float((date.fromisoformat(value) - date(1899, 12, 30)).days)
        except ValueError:
            return None
    if isinstance(value, (int, float)):
        local = datetime.fromtimestamp(value, zone).replace(tzinfo=None)
        return round((local - datetime(1899, 12, 30)).total_seconds() / 86400, 6)
    return None


def cell(place: str, value: Any, kind: str, zone: tzinfo | None) -> str:
    if value is None or value == "":
        return ""
    if kind in {"date", "time"}:
        number = days_of_excel(value, zone)
        return f'<c r="{place}" s="{STYLES[kind]}"><v>{number}</v></c>' if number is not None else ""
    if kind != "text" and kind != "head" and isinstance(value, (int, float)) and not isinstance(value, bool):
        return f'<c r="{place}" s="{STYLES[kind]}"><v>{value}</v></c>'
    # Excel reads "_x0041_" as an "A".
    text = re.sub("_(?=x[0-9A-Fa-f]{4}_)", "_x005F_", NOT_IN_XML.sub("", str(value))[:2000])
    # Written as a text, it is no formula. The mark keeps it that way when somebody edits the cell.
    style = STYLES["head"] if kind == "head" else STYLES["raw"] if text[:1] in tuple("=+-@\t\r") else STYLES["text"]
    return f'<c r="{place}" s="{style}" t="inlineStr"><is><t xml:space="preserve">{escape(text)}</t></is></c>'


def wide(text: Any) -> int:
    """How much room a text needs. A Korean letter takes that of two others."""
    return sum(2 if ord(char) > 0x1100 else 1 for char in str(text))


SHOWN_WIDTH = {"date": 11, "time": 17, "number": 11, "percent": 8, "whole": 10}


def sheet_xml(sheet: Sheet, zone: tzinfo | None) -> str:
    widths = []
    for place, (heading, kind) in enumerate(sheet.columns):
        longest = SHOWN_WIDTH.get(kind) or max((wide(row[place]) for row in sheet.rows[:2000] if row[place] is not None), default=0)
        widths.append(min(max(longest, wide(heading) + 3), 70) + 2)
    lines = ["".join(cell(f"{column_name(place)}1", heading, "head", zone) for place, (heading, _) in enumerate(sheet.columns))]
    for number, row in enumerate(sheet.rows, 2):
        lines.append("".join(cell(f"{column_name(place)}{number}", value, kind, zone) for place, (value, (_, kind)) in enumerate(zip(row, sheet.columns))))
    last = f"{column_name(len(sheet.columns) - 1)}{len(lines)}"
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        '<sheetPr><pageSetUpPr fitToPage="1"/></sheetPr>'
        f'<dimension ref="A1:{last}"/><sheetViews><sheetView workbookViewId="0"><pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" state="frozen"/></sheetView></sheetViews>'
        f'<cols>{"".join(f"""<col min="{place}" max="{place}" width="{width}" customWidth="1"/>""" for place, width in enumerate(widths, 1))}</cols>'
        f'<sheetData>{"".join(f"""<row r="{number}">{line}</row>""" for number, line in enumerate(lines, 1))}</sheetData>'
        f'<autoFilter ref="A1:{last}"/><pageSetup paperSize="9" orientation="landscape" fitToHeight="0"/></worksheet>'
    )


def workbook(sheets: list[Sheet], zone: tzinfo | None) -> bytes:
    """An Excel file is a zip with a few XML files."""
    names: list[str] = []
    for sheet in sheets:
        name = re.sub(r"[\[\]:*?/\\']", " ", sheet.title).strip()[:28] or "Sheet"
        names.append(name if name.casefold() not in map(str.casefold, names) else f"{name} {len(names) + 1}")
    head = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    kinds, office = "application/vnd.openxmlformats-officedocument.spreadsheetml", "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    package = "http://schemas.openxmlformats.org/package/2006"
    numbers = range(1, len(sheets) + 1)
    files = {
        "[Content_Types].xml": f'{head}<Types xmlns="{package}/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/>'
        f'<Override PartName="/xl/workbook.xml" ContentType="{kinds}.sheet.main+xml"/><Override PartName="/xl/styles.xml" ContentType="{kinds}.styles+xml"/>'
        + "".join(f'<Override PartName="/xl/worksheets/sheet{number}.xml" ContentType="{kinds}.worksheet+xml"/>' for number in numbers) + "</Types>",
        "_rels/.rels": f'{head}<Relationships xmlns="{package}/relationships"><Relationship Id="rId1" Type="{office}/officeDocument" Target="xl/workbook.xml"/></Relationships>',
        "xl/workbook.xml": f'{head}<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="{office}"><sheets>'
        + "".join(f'<sheet name="{escape(name, {chr(34): "&quot;"})}" sheetId="{number}" r:id="rId{number}"/>' for number, name in zip(numbers, names)) + "</sheets><definedNames>"
        + "".join(f"""<definedName name="_xlnm.Print_Titles" localSheetId="{number - 1}">'{escape(name)}'!$1:$1</definedName>""" for number, name in zip(numbers, names)) + "</definedNames></workbook>",
        "xl/_rels/workbook.xml.rels": f'{head}<Relationships xmlns="{package}/relationships">' + "".join(f'<Relationship Id="rId{number}" Type="{office}/worksheet" Target="worksheets/sheet{number}.xml"/>' for number in numbers)
        + f'<Relationship Id="rId{len(sheets) + 1}" Type="{office}/styles" Target="styles.xml"/></Relationships>',
        "xl/styles.xml": STYLE_SHEET,
        **{f"xl/worksheets/sheet{number}.xml": sheet_xml(sheet, zone) for number, sheet in zip(numbers, sheets)},
    }
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, text in files.items():
            archive.writestr(name, text)
    return out.getvalue()


KINDS_OF_SERVERS = {"slurm": "계산 노드", "storage": "저장소 서버", "watched": "다른 서버", "self": "이 서버", "windows": "이 서버", BOX: "디스크 상자"}
URGENT_WORDS = {"now": "바로", "soon": "곧", "plan": "계획"}
DISK_WORDS = {
    "failed": "고장", "failed-already": "처음 볼 때 이미 고장", "warn": "이상 징후", "warn-already": "처음 볼 때 이미 이상 징후",
    "replaced": "교체됨", "taken-out": "빼냄", "well": "다시 정상", "rebuild": "복구 중",
}
STATUS_WORDS = {"ok": "됨", "denied": "거절됨"}
LEVEL_WORDS = {"bad": "고장", "warn": "주의", "info": "알림"}
CHANGED_WORDS = {"cores": "CPU 코어 수", "memory_mb": "메모리 (MB)", "gpus": "GPU 수", "kernel": "커널", "os": "운영체제", "nvidia_driver": "GPU 드라이버", "slurm": "Slurm", "bios": "BIOS", "bmc": "BMC"}
WEEKDAYS = ("월요일", "화요일", "수요일", "목요일", "금요일", "토요일", "일요일")
GLANCE_WORDS = (
    ("availability", "가동률 (%)"), ("troubles", "장애 건수"), ("trouble_seconds", "장애 시간의 합 (시간)"), ("cpu", "평균 CPU 사용률 (%)"), ("memory", "평균 메모리 사용률 (%)"), ("gpu", "평균 GPU 사용률 (%)"),
    ("cpu_given", "작업에 준 CPU (%)"), ("gpu_given", "작업에 준 GPU (%)"), ("jobs", "끝난 작업"), ("cpu_hours", "CPU 사용 시간 (코어·시간)"), ("gpu_hours", "GPU 사용 시간 (장·시간)"), ("kwh", "전력량 (kWh)"), ("money", "전기 요금 (원)"),
    ("storage_percent", "저장 공간 사용률 (%)"), ("storage_growth", "늘어난 저장 공간 (TB)"), ("disks_failed", "고장 난 디스크"), ("disks_replaced", "교체한 디스크"), ("parts_bad", "고장 난 부품"), ("warranties", "보증이 끝났거나 90일 안에 끝나는 장비"),
)
TERABYTE = 1024**4
PAGE_LOG = Path(__file__).resolve().parents[1] / "logs.js"


@lru_cache(maxsize=1)
def names_of_actions() -> dict[str, str]:
    """What the codes of the change log are called. The page has the list, see AUDIT_NAMES in logs.js."""
    source = PAGE_LOG.read_text(encoding="utf-8").partition("const AUDIT_NAMES = {")[2].partition("\n};")[0]
    return {action: f"{word}|{more}" if more else word for action, word, more in re.findall(r'"([\w.]+)": t\("([^"]+)"(?:, "(\w+)")?\)', source)}


def sheets_of(report: dict[str, Any], reader: str) -> list[Sheet]:
    """A sheet for every table that has something in it."""
    say = lambda text: language.say(text, reader)
    hours = lambda seconds: None if seconds is None else round(seconds / 3600, 2)
    tera = lambda size: None if size is None else round(size / TERABYTE, 2)
    found: list[Sheet] = []

    def sheet(title: str, columns: list[tuple[str, str]], rows: Iterable[list[Any]]) -> None:
        rows = [[say(value) if isinstance(value, str) else value for value in row] for row in rows]
        if rows:
            found.append(Sheet(say(title), [(say(heading), kind) for heading, kind in columns], rows))

    kind = lambda name: KINDS_OF_SERVERS.get(name, "")
    scaled = {"trouble_seconds": hours, "storage_growth": tera}
    glanced = report["glance"]
    sheet("요약", [("항목", "text"), ("이 기간", "number"), ("앞 기간", "number"), ("차이", "number")], [
        [words, *(scaled.get(name, lambda value: value)(glanced[name][key]) for key in ("value", "before")), None] for name, words in GLANCE_WORDS if glanced[name]["value"] is not None
    ])
    for row in found[-1].rows if found else []:
        if row[2] is not None:
            row[3] = round(row[1] - row[2], 2)
    sheet("권고", [("언제", "text"), ("할 일", "text"), ("이유", "text")], [[URGENT_WORDS[row["urgent"]], row["what"], row["why"]] for row in report["advice"]])
    there = report["availability"]
    sheet("서버별 가동률", [("서버", "text"), ("종류", "text"), ("가동률 (%)", "percent"), ("서버가 켜진 시간 (%)", "percent"), ("Slurm이 쓸 수 있던 시간 (%)", "percent"), ("멈춘 횟수", "whole"), ("꺼진 시간 (분)", "whole"), ("Slurm에서 꺼짐 (분)", "whole"), ("점검 상태 (분)", "whole"), ("계획된 점검 (분)", "whole"), ("가장 길게 멈춤 (분)", "whole")], [
        [row["server"], kind(row["kind"]), row["share"], row["on"], row["usable"], row["times"], row["off_minutes"], row["down_minutes"], row["drained_minutes"], row["planned_minutes"], row["longest_minutes"]] for row in there["servers"]
    ])
    sheet("날짜별 가동률", [("서버", "text"), *((day, "percent") for day in there["days"])], [[row["server"], *row["days"]] for row in there["servers"]])
    sheet("장애 목록", [("시작", "time"), ("끝", "time"), ("이 기간의 길이 (시간)", "number"), ("서버", "text"), ("종류", "text"), ("내용", "text"), ("자세히", "text"), ("Slurm에 적힌 이유", "text")], [
        [row["since"], row["ended"], hours(row["seconds"]), row["server"], alerts.PROBLEMS.get(row["kind"], row["kind"]), row["title"], row["detail"], row["reason"]] for row in report["troubles"]["rows"]
    ])
    sheet("계획된 점검", [("서버", "text"), ("시작", "time"), ("끝", "time"), ("Slurm에 적힌 이유", "text")], [[row["server"], row["since"], row["ended"], row["reason"]] for row in report["troubles"]["planned"]])
    used = report["use"]
    sheet("날짜별 사용률", [("날짜", "date"), ("CPU (%)", "percent"), ("메모리 (%)", "percent"), ("GPU (%)", "percent"), ("작업에 준 CPU (%)", "percent"), ("작업에 준 GPU (%)", "percent"), ("서버 한 대의 네트워크 (MB/s)", "number")], [
        [row["day"], *(row[name] for name in USE), None if row["network"] is None else round(row["network"] / 1024, 2)] for row in used["days"] if any(row[name] is not None for name in USE)
    ])
    for name, title in (("cpu", "바쁜 시간 CPU"), ("gpu", "바쁜 시간 GPU")):
        sheet(title, [("요일", "text"), *((str(hour), "percent") for hour in range(24))], [[WEEKDAYS[day], *line] for day, line in enumerate(used["grid"][name] or [])])
    sheet("서버별 사용률", [("서버", "text"), ("종류", "text"), ("CPU (%)", "percent"), ("CPU 최고 (%)", "percent"), ("메모리 (%)", "percent"), ("메모리 최고 (%)", "percent"), ("GPU (%)", "percent"), ("작업에 준 GPU (%)", "percent"), ("네트워크 (MB/s)", "number")], [
        [row["server"], kind(row["kind"]), row["cpu"], row["cpu_max"], row["memory"], row["memory_max"], row["gpu"], row["gpu_given"], None if row["network"] is None else round(row["network"] / 1024, 2)] for row in used["servers"]
    ])
    jobs = report["jobs"] or {}
    counted = [("끝난 작업", "whole"), ("성공", "whole"), ("실패", "whole"), ("제한 시간 초과", "whole"), ("메모리 부족", "whole"), ("취소", "whole"), ("노드 시간", "number"), ("CPU 시간", "number"), ("GPU 시간", "number"), ("평균 대기 (분)", "number")]
    for key, title, heading in (("users", "작업 사용자별", "사용자"), ("accounts", "작업 계정별", "계정"), ("partitions", "작업 파티션별", "파티션")):
        rows = [[row["name"], *(row[name] for name in ("number", "done", "failed", "timeout", "memory", "cancelled", "node_hours", "cpu_hours", "gpu_hours")), None if row["wait"] is None else round(row["wait"] / 60, 1)] for row in jobs.get(key) or []]
        if rows:  # Names that people chose stay as they are.
            found.append(Sheet(say(title), [(say(words), form) for words, form in [(heading, "text"), *counted]], rows))
    sheet("작업 날짜별", [("날짜", "date"), ("끝난 작업", "whole"), ("CPU 시간", "number"), ("GPU 시간", "number")], [[row["day"], row["number"], row["cpu_hours"], row["gpu_hours"]] for row in jobs.get("days") or [] if row["number"] is not None])
    sheet("저장 공간", [("위치", "text"), ("전체 (TB)", "number"), ("처음 (TB)", "number"), ("끝 (TB)", "number"), ("끝 (%)", "percent"), ("늘어난 양 (TB)", "number"), ("하루에 (TB)", "number"), ("이 속도로 가득 차는 날", "date")], [
        [row["place"], tera(row["total"]), tera(row["begin"]), tera(row["end"]), row["percent"], tera(row["growth"]), tera(row["per_day"]), row["full_day"]] for row in report["storage"]["places"]
    ])
    sheet("저장 공간 날짜별", [("날짜", "date"), ("위치", "text"), ("사용률 (%)", "percent")], [[day["day"], row["place"], day["percent"]] for row in report["storage"]["places"] for day in row["days"]])
    sheet("디스크 기록", [("시각", "time"), ("장비", "text"), ("자리", "whole"), ("무슨 일", "text"), ("모델", "text"), ("일련번호", "text"), ("전의 일련번호", "text"), ("이유", "text")], [
        [row["time"], row["name"], row["slot"], DISK_WORDS.get(row["what"], row["what"]), row["model"], row["serial"], row["before"], row["why"]] for row in report["storage"]["events"]
    ])
    sheet("확인할 디스크", [("장비", "text"), ("자리", "whole"), ("상태", "text"), ("이유", "text"), ("모델", "text"), ("일련번호", "text")], [
        [row["name"], row["slot"], DISK_WORDS.get(row["state"], row["state"]), row["why"], row["model"], row["serial"]] for row in report["storage"]["disks"]["rows"]
    ])
    energy = report["power"]
    sheet("전력 날짜별", [("날짜", "date"), ("전력량 (kWh)", "number"), ("평균 (W)", "whole"), ("최고 (W)", "whole"), ("잰 시간", "whole")], [[row["day"], row["kwh"], row["mean"], row["peak"], row["hours"]] for row in energy["days"] if row["hours"]])
    sheet("전력과 온도 서버별", [("서버", "text"), ("전력량 (kWh)", "number"), ("평균 (W)", "whole"), ("최고 (W)", "whole"), ("GPU 최고 (°C)", "whole"), ("CPU 최고 (°C)", "whole"), ("흡기 최고 (°C)", "whole"), (f"GPU가 {energy['heat']['limit']}°C를 넘은 시간", "whole")], [
        [row["server"], row["kwh"], row["mean"], row["peak"], row["gpu_heat"], row["cpu_heat"], row["air"], row["hot_hours"]] for row in energy["servers"]
    ])
    hardware = report["hardware"]
    sheet("부품 상태", [("서버", "text"), ("부품", "text"), ("상태", "text"), ("이유", "text")], [[row["server"], row["name"], LEVEL_WORDS.get(row["level"], ""), row["why"]] for row in hardware["health"] or []])
    sheet("하드웨어 기록", [("시각", "time"), ("서버", "text"), ("정도", "text"), ("내용", "text")], [[row["time"], row["server"], LEVEL_WORDS.get(row["level"], ""), row["text"]] for row in hardware["events"] or []])
    sheet("펌웨어", [("서버", "text"), ("이름", "text"), ("버전", "text")], [[row["server"], part.get("name"), part.get("version")] for row in hardware["inventory"] or [] for part in row.get("firmware") or []])
    sheet("장비", [("이름", "text"), ("종류", "text"), ("제조사", "text"), ("모델", "text"), ("서비스 태그", "text"), ("일련번호", "text"), ("보증 끝", "date"), ("CPU 코어", "whole"), ("메모리 (GB)", "whole"), ("GPU 수", "whole"), ("GPU 모델", "text"), ("운영체제", "text"), ("커널", "text"), ("GPU 드라이버", "text"), ("Slurm", "text"), ("BIOS", "text"), ("BMC", "text")], [
        [row["label"], kind(row["kind"]), row["vendor"], row["model"], row["tag"], row["serial"], row["until"] or None, row["cores"], row["memory_gb"], row["gpus"] or None, row["gpu_model"], *(row[key] for key in ("os", "kernel", "nvidia_driver", "slurm", "bios", "bmc"))] for row in report["equipment"]["servers"]
    ] + [[row["label"], "", "", "", row["tag"], "", row["until"] or None, *[None] * 10] for row in report["equipment"]["others"]])
    changed = report["changes"]
    sheet("서버의 변화", [("시각", "time"), ("서버", "text"), ("무엇이", "text"), ("바뀌기 전", "text"), ("바뀐 뒤", "text")], sorted(
        [[row["time"], row["server"], "새 서버", "", ""] for row in changed["new"]] + [[row["time"], row["server"], "사라진 서버", "", ""] for row in changed["gone"]]
        + [[row["time"], row["server"], CHANGED_WORDS.get(row["what"], row["what"]), row["before"], row["after"]] for row in changed["versions"]], key=lambda row: row[0]))
    sheet("D-aquila 설정 변경", [("시각", "time"), ("사용자", "text"), ("바꾼 것", "text"), ("결과", "text")], [
        [row["time"], {"system": "D-aquila", "(unknown)": "모르는 이름"}.get(row["user"], row["user"]), language.of_page(names_of_actions().get(row["action"], row["action"]), reader), STATUS_WORDS.get(row["status"], "실패")] for row in changed["rows"]
    ])
    return found


def excel(report: dict[str, Any], reader: str, zone: tzinfo | None) -> bytes:
    return workbook(sheets_of(report, reader), zone)


# ---------------------------------------------------------------------------
# The mail on the first day of the month
# ---------------------------------------------------------------------------


def last_month(today: date) -> tuple[date, date]:
    end = today.replace(day=1) - timedelta(days=1)
    return end.replace(day=1), end


def file_name(begin: date, end: date) -> str:
    whole_month = begin.day == 1 and (end + timedelta(days=1)).day == 1 and (end - begin).days < 31
    return f"D-aquila-report-{begin:%Y-%m}" if whole_month else f"D-aquila-report-{begin}-{end}"


def short_form(report: dict[str, Any], note: dict[str, Any] | None, place: str, reader: str) -> tuple[str, str]:
    """The subject and the text of the mail: the most important numbers, what to do, and the opinion of the engineer."""
    say = lambda text: language.say(text, reader)
    begin, end, numbers = report["range"]["begin"], report["range"]["end"], report["glance"]
    first = {"good": "특별히 할 일은 없습니다.", "warn": "살펴볼 것이 있습니다.", "bad": "바로 확인할 것이 있습니다."}.get(numbers["light"], "이 기간의 기록이 없습니다.")
    lines = [say(f"{place}의 {begin}부터 {end}까지의 리포트입니다."), say(first), ""]
    shown = {"availability", "troubles", "cpu", "gpu", "jobs", "kwh", "storage_percent", "disks_failed"}
    for name, words in GLANCE_WORDS:
        value, old = numbers[name]["value"], numbers[name]["before"]
        if name in shown and value is not None:
            lines.append(f"- {say(words)}: {value:,}" + (f" ({say('앞 기간')} {old:,})" if old is not None else ""))
    if report["advice"]:
        lines += ["", say("할 일")]
        for row in report["advice"][:8]:
            lines += [f"- [{say(URGENT_WORDS[row['urgent']])}] {say(row['what'])}", f"  {say(row['why'])}"]
    if note:
        lines += ["", say("담당자 의견"), note["text"]]
    lines += ["", say("자세한 표는 붙인 Excel 파일에 있습니다. 인쇄할 리포트는 D-aquila의 리포트 화면에서 엽니다.")]
    return say(f"{place} 리포트 {begin} ~ {end}"), "\n".join(lines)


class Monthly:
    """Sends last month's report on the first day at 08:00. When the server was off then, it is sent up to three days later."""

    HOUR = 8
    LATEST_DAY = 4
    MOST_LOST = 3  # Tries whose end nobody knows, because the program ended in the middle. The mail may have gone out each time.

    def __init__(self, book: ledger.Ledger, wanted: Callable[[], bool], send: Callable[[date, date], None]) -> None:
        self.book = book
        self.wanted = wanted
        self.send = send
        self.retry = alerts.Retry()
        self.sent = ""  # The month that went out, also when that cannot be written down.
        self.last: dict[str, Any] | None = None  # The same for what came of the last try.

    def due(self, now: float) -> str:
        """The month that is waiting to be sent, or ""."""
        local = datetime.fromtimestamp(now, self.book.zone)
        if not self.wanted() or local.day > self.LATEST_DAY or (local.day == 1 and local.hour < self.HOUR):
            return ""
        month = f"{last_month(local.date())[0]:%Y-%m}"
        return "" if month in {self.sent, self.book.fact("report_sent")} else month

    def switched_on(self, now: float) -> None:
        """Whoever switches it on wants the next one, not the one of the month before."""
        local = datetime.fromtimestamp(now, self.book.zone)
        if (local.day, local.hour) >= (1, self.HOUR):
            self.sent = f"{last_month(local.date())[0]:%Y-%m}"
            self.book.remember("report_sent", self.sent)
        self.last = None  # What went wrong with the old settings says nothing about the new ones.
        self.book.remember("report_mail", None)

    def outcome(self) -> dict[str, Any] | None:
        """What came of the last try, and since when it goes wrong. None: nothing was ever tried, or nobody wants the mail any more."""
        return (self.last or self.book.fact("report_mail")) if self.wanted() else None

    def works_again(self, now: float) -> None:
        """Somebody sent one by hand, and it went out."""
        if (self.outcome() or {}).get("ok") is False:
            self._came_of(now, "")

    def _came_of(self, now: float, why: str) -> None:
        before = self.outcome() or {}
        self.retry.note("mail", now, why)
        self.last = {"time": now, "ok": not why, "why": why}
        if why:
            self.last["since"] = before.get("since", before.get("time", now)) if before.get("ok") is False else now
        self.book.remember("report_mail", self.last)

    def step(self, now: float | None = None) -> None:
        now = time.time() if now is None else now
        month = self.due(now)
        if not month or not self.retry.ready("mail", now):
            return
        begin, end = last_month(ledger.day_of(now, self.book.zone))
        before = self.book.fact("report_try") or {}
        lost = int(before.get("lost") or 0) if before.get("month") == month else 0
        if lost >= self.MOST_LOST:
            self._came_of(now, "리포트를 만드는 도중에 D-aquila가 여러 번 멈췄습니다.")
            return
        # Written down before it goes out. On a disk that is full, the customer would otherwise get the same report every minute.
        if not self.book.remember("report_try", {"month": month, "lost": lost + 1}):
            self._came_of(now, "D-aquila가 기록을 남기지 못해 보내지 않았습니다. 서버의 저장 공간을 확인하세요.")
            return
        try:
            self.send(begin, end)
        except Exception as exc:  # noqa: BLE001 - it is tried again later, and the screen says what was wrong.
            self.book.remember("report_try", {"month": month, "lost": 0})
            self._came_of(now, ledger.said(exc) or type(exc).__name__)
            return
        self.sent = month
        self.book.remember("report_sent", month)
        self._came_of(now, "")

    def start(self) -> None:
        def work() -> None:
            while True:
                time.sleep(60)
                try:
                    self.step()
                except Exception:  # noqa: BLE001
                    log.exception("Could not look whether the monthly report is due")

        threading.Thread(target=work, name="monthly-report", daemon=True).start()
