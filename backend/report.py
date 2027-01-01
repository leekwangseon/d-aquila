"""The report that is handed over every month: what it says, the Excel file, the mail.

The numbers come from ledger.py and what is there now from d_aquila.py. The page makes the sentences out of codes
and numbers. Only the advice has its words here, because the Excel file and the mail need them as well.
What nobody knows is None, and "missing" says why.
"""

from __future__ import annotations

import io
import json
import logging
import math
import re
import threading
import time
import zipfile
from collections import Counter
from collections.abc import Callable, Collection, Iterable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, tzinfo
from functools import lru_cache
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape

from backend import alerts, capacity, exchanged, gear, gear_days, handled, inside, inventory, language, ledger, service_days, services, signs, upkeep
from backend import planned as planned_work
from backend.hardware import BOX, has_disk, natural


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
# Minutes. A shorter silence of Slurm costs nobody a job, and one of a restart is none. After so many urgent ones no time was without trouble.
SLURM_AWAY, URGENT_LONG = 10, 60
# Percent of the time that somebody has to have looked, before two times are compared.
KNOWN_ENOUGH = 50
# Sums such as kWh need nearly all of it.
NEARLY_ALL = 0.9
# Days. A report that is at least two months long tells of every month by itself.
MONTHS_FROM = 62


def days_between(begin: date, end: date) -> list[date]:
    return [begin + timedelta(days=number) for number in range((end - begin).days + 1)]


def month_of(day: date) -> date:
    return day.replace(day=1)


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
class Fall:
    """Hours in a row in which a server was away. It can have stopped several times in them, see STOPS in ledger.py."""

    minutes: float = 0.0
    stops: float = 0.0
    fell: float = 0.0
    longest: float = 0.0
    off: bool = False  # and not only drained

    @property
    def times(self) -> int:
        return max(1, round(self.stops))


@dataclass
class One:
    """What one server did in the time of the report."""

    kind: str = ""
    minutes: Counter[str] = field(default_factory=Counter)
    # Percent for each day that is known.
    days: dict[date, list[float]] = field(default_factory=dict)
    # The times when it was away.
    falls: list[Fall] = field(default_factory=list)
    away: bool = False
    means: dict[str, Mean] = field(default_factory=lambda: {name: Mean() for name in ledger.MEANS})
    most: dict[str, float | None] = field(default_factory=lambda: dict.fromkeys(ledger.HIGHEST))
    kwh: float | None = None
    hot_hours: int = 0
    # Hours in which it was busy, and on how many of the days that are known its memory was nearly full.
    busy: dict[str, int] = field(default_factory=lambda: {"cpu": 0, "gpu": 0})
    full_days: list[int] = field(default_factory=lambda: [0, 0])


# What is known of the whole cluster for each hour. "gpu_open" is what jobs were given of the cards that they could use, and
# "away" the percent of the cores or cards that no job could use, because their servers were drained or off.
OF_AN_HOUR = ("cpu", "memory", "gpu", "gpu_given", "network", "gpu_open", "cpu_away", "gpu_away")


def of_open_servers(cells: ledger.Cells, cards: Any) -> ledger.Cells:
    """What the words about adding more need of one server and day. A drained server has nothing to give, so its idle cards are no room. cards: whether it has any."""
    away = [None if usable is None or not seen else max(0.0, 100 - 100 * usable / seen) for usable, seen in zip(cells["usable"], cells["seen"])]
    given = [None if (gone or 0) > 2 else value for value, gone in zip(cells["gpu_given"], away)]  # A minute of 60 is only the edge of a look.
    return {"cpu_away": away, "gpu_away": away if cards or any([value is not None for value in cells["gpu_given"]]) else [None] * 24, "gpu_open": given}


def silent_slurm(book: ledger.Ledger, begin: float, end: float, wanted: planned_work.Works | None = None) -> dict[tuple[date, int], float]:
    """For how many minutes of every hour Slurm did not answer. wanted: only those in which somebody worked on it."""
    found: dict[tuple[date, int], float] = {}
    rows = [row for row in book.troubles(begin, end) if row["kind"] == "slurm.down" and not row["place"].startswith("slurmdbd")]
    spans = []
    for row in rows:
        since, ended = max(row["since"], begin), min(row["ended"] if row["ended"] is not None else end, end)
        if (row["ended"] or end) - row["since"] >= SLURM_AWAY * 60:  # As a whole: a report that begins in the middle of it says the same as one that does not.
            spans += [(max(since, first), min(ended, last)) for first, last in wanted.wanted("", row["since"])] if wanted else [(since, ended)]
    for since, ended in spans:
        while since < ended:
            local = datetime.fromtimestamp(int(since), book.zone)
            until = min(ended, since - since % 1 - local.minute * 60 - local.second + 3600)  # By this clock: in some countries it is half an hour off.
            key = (local.date(), local.hour)
            found[key] = found.get(key, 0.0) + (until - since) / 60
            since = until
    return found


def in_local_hours(rows: Iterable[tuple[int, dict[str, float]]], zone: tzinfo | None) -> list[tuple[tuple[date, int], dict[str, float | None]]]:
    """The graphs keep the hours of UTC. Where the clock is half an hour off, each of them is shared by two hours of the day."""
    sums: dict[tuple[date, int], dict[str, Mean]] = {}
    for moment, row in rows:
        local = datetime.fromtimestamp(moment, zone)
        late = local.minute / 60
        for hour, part in ((local, 1 - late), (local + timedelta(hours=1), late)):
            if part:
                place = sums.setdefault((hour.date(), hour.hour), {})
                for name, value in row.items():
                    place.setdefault(name, Mean()).add(value, part)
    return [(key, {name: mean.value for name, mean in place.items()}) for key, place in sums.items()]


class Measured:
    """All that the ledger knows about the servers between two days, looked through once."""

    def __init__(self, book: ledger.Ledger, begin: date, end: date, graphs: Callable[[float, float], list[tuple[int, dict[str, float]]]], step: Callable[[float], None] = lambda _part: None, limits: alerts.Limits = alerts.Limits(), now: float | None = None) -> None:
        self.begin, self.end, self.limits = begin, end, limits
        self.days = days_between(begin, end)
        self.known_servers = book.servers()
        self.servers: dict[str, One] = {}
        self.hours: dict[tuple[date, int], dict[str, Mean]] = {}
        self.watts: dict[tuple[date, int], float] = {}
        # For each hour of a day the watts of all, who told them, and who was seen and not off: only these can have drawn anything. The servers are
        # bits of a number. As names in sets they were half a gigabyte for a year of 500 servers.
        self._drawn: dict[date, tuple[dict[int, float], list[int], list[int]]] = {}
        self._bits: dict[str, int] = {}
        self.first: date | None = None  # when somebody first looked at the servers
        self.span = (ledger.start_of(begin, book.zone), min(ledger.start_of(end + timedelta(days=1), book.zone), now or math.inf))
        self.silent = silent_slurm(book, *self.span)
        self.silent_at_work = silent_slurm(book, *self.span, planned_work.works_around(book, *self.span)) if self.silent else {}
        # A mean by size is only right when the size of every server is known. Otherwise all of them count the same.
        # That is asked for each month by itself, as is all that would make a month look different in the report of the year and in its own.
        self.unsized: set[tuple[date, str]] = set()
        self.seen: dict[date, Counter[str]] = {}  # The minutes in which somebody looked at each server,
        self.told_watts: dict[date, int] = {}  # and the servers that told their watts, as bits.
        self.looked: set[date] = set()  # Days on which somebody saw for half of the time whether a server was on.
        # Percent of the cards that jobs had and used, only from servers and hours of which both are known, and the days of these.
        self.held, self.held_days = (Mean(), Mean()), set[date]()
        # The storage and the login server would make a cluster look idle that is not.
        nodes = {name for name, known in self.known_servers.items() if known["kind"] == "slurm"}
        self.of_nodes = bool(nodes)
        self._sums: dict[date, dict[str, tuple[list[float], ...]]] = {}
        for day, name, cells in book.hours(begin, end):
            self.first = self.first or day
            self._server(day, name, cells, not nodes or name in nodes)
            step(((day - begin).days + 1) / len(self.days))
        for day, sums in self._sums.items():
            for hour in range(24):
                self.hours[day, hour] = {field: Mean(lines[2][hour], lines[3][hour]) if (month_of(day), field) in self.unsized else Mean(lines[0][hour], lines[1][hour]) for field, lines in sums.items()}
        self.watts.update({(day, hour): value for day, (watts, _, _) in self._drawn.items() for hour, value in watts.items()})
        self._too_few = self._without_most_meters()
        self._from_graphs(book, graphs)

    def _server(self, day: date, name: str, cells: ledger.Cells, counts: bool) -> None:
        """Column by column and not hour by hour: a year of 300 servers has two million hours."""
        known = self.known_servers.get(name) or {"kind": "", "about": {}}
        one = self.servers.setdefault(name, One(kind=known["kind"] or ""))
        about, month = known["about"], month_of(day)
        for field in (*ledger.MINUTES, ledger.AT_WORK):
            if one.kind in ledger.BESIDE_SLURM and field in ledger.OF_SLURM:
                continue
            minutes = sum([value for value in cells[field] if value is not None])
            one.minutes[field] += minutes
            if field == "seen":
                self.seen.setdefault(month, Counter())[name] += minutes
        if day not in self.looked and sum([value or 0 for value in (*cells["up"], *cells["off"])]) >= 720:
            self.looked.add(day)
        if one.kind in ledger.BESIDE_SLURM:
            cells = {**cells, **{field: [None] * 24 for field in ledger.OF_SLURM}}  # Its days in the list of Slurm say nothing.
        self._falls(one, day, cells)
        for field in ledger.MEANS:
            values = [value for value in cells[field] if value is not None]
            one.means[field].total += sum(values)
            one.means[field].weight += len(values)
            if field in one.busy:
                one.busy[field] += sum([value >= capacity.BUSY for value in values])
        for field in ledger.HIGHEST:
            most = max([value for value in cells[field] if value is not None], default=None)
            one.most[field] = highest(one.most[field], most)
            if field == "memory_max" and most is not None:
                one.full_days[0] += most >= capacity.FULL
                one.full_days[1] += 1
        one.hot_hours += sum([value is not None and value >= self.limits.gpu for value in cells["gpu_heat"]])
        bit = self._bits.setdefault(name, 1 << len(self._bits))
        watts, told, still = self._drawn.setdefault(day, ({}, [0] * 24, [0] * 24))
        for hour, (value, seen, off, down, work) in enumerate(zip(*(cells[field] for field in ("watts", "seen", "off", "down", ledger.AT_WORK)))):
            if value is not None:
                one.kwh = (one.kwh or 0.0) + value / 1000
                watts[hour] = watts.get(hour, 0.0) + value
                told[hour] |= bit
            if (seen or value is not None) and not off and not down and not work:
                still[hour] |= bit
        weights = {"cpu": about.get("cores"), "memory": about.get("memory_mb"), "gpu": about.get("gpus"), "gpu_given": about.get("gpus"), "gpu_open": about.get("gpus"), "cpu_away": about.get("cores"), "gpu_away": about.get("gpus")} if counts else {}
        if counts:
            cells = {**cells, **of_open_servers(cells, about.get("gpus"))}
            both = [pair for pair in zip(cells["gpu_given"], cells["gpu"]) if None not in pair]
            for mean, values in zip(self.held, zip(*both)):
                mean.add(sum(values) / len(both), len(both) * (about.get("gpus") or 1))
            if len(both) >= 12:
                self.held_days.add(day)
        sums = self._sums.setdefault(day, {field: tuple([0.0] * 24 for _ in range(4)) for field in OF_AN_HOUR})
        for field, weight in {**weights, "network": 1}.items():
            (totals, whole, plain, number), line, size = sums[field], cells[field], weight or 1
            if not weight and any([value is not None for value in line]):
                self.unsized.add((month, field))
            for hour, value in enumerate(line):
                if value is not None:
                    totals[hour] += value * size
                    whole[hour] += size
                    plain[hour] += value
                    number[hour] += 1

    def _without_most_meters(self) -> set[tuple[date, int]]:
        """Hours in which most of the servers that have a meter told nothing, because Prometheus did not answer. The rest is not what the cluster drew."""
        found, with_meter, month = set(), 0, None  # Those that told something in this month until this hour.
        for day, (_, told_in, still_in) in sorted(self._drawn.items()):
            if month != month_of(day):
                with_meter, month = 0, month_of(day)
            for hour, (told, still) in enumerate(zip(told_in, still_in)):
                with_meter |= told
                if told and 3 * told.bit_count() < 2 * (told | still & with_meter).bit_count():
                    found.add((day, hour))
                    del self.watts[day, hour]
            self.told_watts[month] = self.told_watts.get(month, 0) | with_meter
        self._drawn.clear()
        return found

    def _falls(self, one: One, day: date, cells: ledger.Cells) -> None:
        """For a node counts whether jobs could use it. For the others only whether they were on."""
        of_day = [0.0, 0.0]
        for hour, (usable, down, drained, up, off) in enumerate(zip(*(cells[field] for field in ("usable", "down", "drained", "up", "off")))):
            if usable is not None:
                good, fallen, bad = usable, down or 0.0, (down or 0.0) + (drained or 0.0)
            else:
                good, fallen, bad = up or 0.0, off or 0.0, off or 0.0
            seen, work = cells["seen"][hour] or 0.0, cells[ledger.AT_WORK][hour] or 0.0
            if work:  # What the accounting filled in for the same time does not know of the work.
                bad = min(bad, max(0.0, seen - work))
                good, fallen = min(good, max(0.0, seen - work - bad)), min(fallen, bad)
            # While Slurm did not answer nobody could start a job. That is no stop of this server.
            silent = self.silent.get((day, hour), 0.0) if one.kind == "slurm" else 0.0
            if silent:
                unknown = max(0.0, seen - good - bad - (cells["planned"][hour] or 0.0) - work)
                lost = min(good, max(0.0, silent - unknown - bad))
                good -= lost
                at_work = min(1.0, round(self.silent_at_work.get((day, hour), 0.0) / silent, 6))
                silent = lost + min(silent, unknown)
                one.minutes["planned"] += silent * at_work
                silent *= 1 - at_work
            if not good and not bad and not silent:
                continue
            of_day[0] += good
            of_day[1] += bad + silent
            one.minutes["silent"] += silent
            if usable is not None or silent:
                one.minutes["ready"] += good
                one.minutes["unready"] += bad + silent
            if bad >= 1:
                if not one.away:
                    one.falls.append(Fall())
                fall = one.falls[-1]
                fall.minutes += bad
                fall.stops += cells["stops"][hour] or 0.0
                fall.fell += cells["fell"][hour] or 0.0
                fall.longest = max(fall.longest, cells["stopped"][hour] or 0.0)
                fall.off = fall.off or fallen >= 1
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
        # How many servers somebody looked at, and how many of them have a meter for their power. Boards that stand under their address count as well.
        self.met, self.meters = (sum(1 for one in self.servers.values() if has(one)) for has in (lambda one: one.minutes["seen"] >= 60, lambda one: one.kwh is not None))
        rows = [row for row in in_local_hours(graphs(ledger.start_of(self.begin, book.zone) - 3600, ledger.start_of(self.end + timedelta(days=1), book.zone)), book.zone) if self.begin <= row[0][0] <= self.end]
        # Where only the graphics cards are measured, they stand for the whole, and the report says so.
        meter = "power" if self.watts or any(row.get("power") for _, row in rows) else "gpu_power" if any(row.get("gpu_power") for _, row in rows) else ""
        if meter:
            self.watts_from = "server" if meter == "power" else "gpu"
        powered = {month_of(day) for day, _ in self.watts} | {month_of(key[0]) for key, row in rows if row.get("power")}
        met = {month: sum(minutes >= 60 for minutes in seen.values()) for month, seen in self.seen.items()}
        # When not every server has a meter in a month, the graphics cards of all can use more than the servers with one. They are a part of the whole as well.
        some = lambda month: month not in powered or 0 < self.told_watts.get(month, 0).bit_count() < met.get(month, 0)
        for key, row in rows:
            place = self.hours.setdefault(key, {name: Mean() for name in OF_AN_HOUR})
            for ours, theirs in names.items():
                if theirs in row and (ours not in place or not place[ours].weight):
                    place.setdefault(ours, Mean()).add(row[theirs])
            if key in self._too_few:
                continue
            if meter and row.get(meter) is not None:
                self.watts.setdefault(key, row[meter])
            if meter == "power" and some(month_of(key[0])) and (row.get("gpu_power") or 0) > self.watts.get(key, 0):
                self.watts[key], self.watts_from = row["gpu_power"], "mixed"

    # --- sums ---

    def values(self, name: str) -> list[float]:
        """The mean of the cluster in every hour in which it is known."""
        return [place[name].value for place in self.hours.values() if name in place and place[name].weight]

    def known_days(self, name: str) -> set[date]:
        """The days of which it is known for at least half of the time."""
        hours = Counter(day for (day, _), place in self.hours.items() if name in place and place[name].weight)
        return {day for day, number in hours.items() if number >= 12}

    def still_there(self, server: str) -> bool:
        """Nobody lists a server any more that was taken away. One that is only off is still on the lists."""
        newest = max((known["last"] for known in self.known_servers.values()), default=0)
        return server in self.known_servers and newest - self.known_servers[server]["last"] <= 86400

    def mean(self, name: str) -> float | None:
        values = self.values(name)
        return rounded(sum(values) / len(values)) if values else None

    def counted(self, name: str) -> tuple[int, int]:
        """Of how many servers this is known for at least a tenth of their time, and how many of them there are."""
        there = [(self.known_servers.get(server) or {"about": {}}, one) for server, one in self.servers.items() if one.minutes["up"] + one.minutes["usable"] >= 60 and (one.kind == "slurm" or not self.of_nodes)]
        of = [one for known, one in there if name != "gpu" or known["about"].get("gpus") or one.means["gpu"].weight]
        return sum(1 for one in of if one.means[name].weight >= max(one.minutes["up"], one.minutes["usable"]) / 600), len(of)

    def known_share(self, month: date | None = None, span: tuple[float, float] | None = None) -> float | None:
        """Percent of the time of all servers in which somebody looked. span: that of the month."""
        begin, end = span or self.span
        there = {name: seen for name, seen in (self.seen.get(month, {}) if month else {name: one.minutes["seen"] for name, one in self.servers.items()}).items() if seen}
        if not there:
            return None
        spans = {name: (self.known_servers[name]["first"], self.known_servers[name]["last"]) if name in self.known_servers else (begin, end) for name in there}
        came, left = min(first for first, _ in spans.values()), max(last for _, last in spans.values())
        # Of a server that came later or was taken away nobody expects more than its own time.
        whole = sum(ledger.overlap(begin, end, first if first > came + 86400 else begin, last if last < left - 86400 else end) for first, last in spans.values())
        return share(sum(there.values()), whole / 60)


def on_share(minutes: Counter[str]) -> float | None:
    """None when nobody could tell for most of the time, as in the days of which only Slurm knows something."""
    known = minutes["up"] + minutes["off"]
    return share(minutes["up"], known) if known >= 0.95 * (minutes["seen"] - minutes[ledger.AT_WORK]) else None


def usable_share(minutes: Counter[str]) -> float | None:
    return share(minutes["ready"], minutes["ready"] + minutes["unready"])


def stops_in(rows: Iterable[dict[str, Any]], kind: str, now: float) -> list[tuple[float, bool]]:
    """The stops of one server that became a trouble: [seconds, whether it fell]. Times that touch each other are one."""
    found: list[list[Any]] = []
    kinds = {"node.down", "node.drain"} if kind == "slurm" else {"server.down"}
    for row in sorted((row for row in rows if row["kind"] in kinds), key=lambda row: row["since"]):
        ended, fell = row["ended"] or now, row["kind"] != "node.drain"
        if found and row["since"] <= found[-1][1] + 60:
            found[-1][1:] = [max(found[-1][1], ended), found[-1][2] or fell]
        else:
            found.append([row["since"], ended, fell])
    return [(ended - since, fell) for since, ended, fell in found]


def availability(measured: Measured, troubles: Iterable[dict[str, Any]] = (), now: float = 0.0) -> dict[str, Any]:
    of_server: dict[str, list[dict[str, Any]]] = {}
    for row in troubles:
        of_server.setdefault(row["server"], []).append(row)
    rows, whole = [], Counter()
    for name in sorted(measured.servers, key=natural):
        one, minutes = measured.servers[name], measured.servers[name].minutes
        whole.update(minutes)
        if not minutes["good"] + minutes["bad"]:
            continue
        times, fell = sum(fall.times for fall in one.falls), sum(max(1, round(fall.fell)) for fall in one.falls if fall.off)
        longest = max((fall.longest if fall.stops > 1 else fall.minutes for fall in one.falls), default=0)
        told = stops_in(of_server.get(name, ()), one.kind, now) if times else []
        if len(told) > times:  # The hours of an older version have only the minutes. They cannot tell that it came back in between.
            times, fell, longest = len(told), max(fell, sum(1 for _, down in told if down)), min(longest, max(seconds for seconds, _ in told) / 60)
        rows.append({
            "server": name, "kind": one.kind,
            "share": share(minutes["good"], minutes["good"] + minutes["bad"]),
            "on": on_share(minutes),
            "usable": usable_share(minutes),
            "off_minutes": round(minutes["off"]), "down_minutes": round(minutes["down"]), "drained_minutes": round(minutes["drained"]), "planned_minutes": round(minutes["planned"] + minutes[ledger.AT_WORK]),
            "silent_minutes": round(minutes["silent"]), "times": times, "fell": fell, "longest_minutes": round(longest),
            "days": [share(one.days[day][0], sum(one.days[day])) if day in one.days else None for day in measured.days],
        })
    times = sum(row["times"] for row in rows)
    return {
        "share": share(whole["good"], whole["good"] + whole["bad"]),
        "on": on_share(whole),
        "usable": usable_share(whole),
        "silent_minutes": round(whole["silent"] / max(1, sum(row["kind"] == "slurm" for row in rows))),
        "planned_minutes": round(whole["planned"] + whole[ledger.AT_WORK]),
        "times": times,
        "hours_between": round(whole["good"] / 60 / times, 1) if times else None,
        "hours_to_repair": round((whole["bad"] - whole["silent"]) / 60 / times, 2) if times else None,
        "days": [day.isoformat() for day in measured.days],
        "servers": rows,
    }


# ---------------------------------------------------------------------------
# Troubles
# ---------------------------------------------------------------------------


ODD_END = re.compile("( weak| severe|의)$")
REASON = re.compile(r"사유: (.*)$")


def troubles(book: ledger.Ledger, begin: float, end: float, now: float, servers: Collection[str] | None = None, seen_here: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """What D-aquila saw itself, and from the time when it did not watch what Slurm wrote down about its nodes. servers: only of these. seen_here: what book.troubles() gives, where somebody has it already."""
    end = min(end, now)
    rows, works = [], planned_work.noted(book, begin, end)
    planned = [{"servers": work["servers"], "since": work["since"], "ended": work["until"] if work["until"] <= now else None, "reason": work["name"] or work["why"], "by": work["by"], "from": "plan" if work["name"] else "pause"} for work in works]
    for row in without_twins(handled.with_story(book, book.troubles(begin, end, servers) if seen_here is None else seen_here)):
        reason = REASON.search(row["detail"])
        rows.append({**row, "server": server_named(row["server"]), "reason": reason[1] if reason else "", "from": "watch"})
    seen = {}
    for row in rows:
        if row["kind"] in {"node.down", "node.drain", "server.down"}:  # The last one tells of a node while Slurm itself does not answer.
            seen.setdefault(row["server"], []).append(row)
    ends: dict[int, float] = {}
    for event in together(book.slurm(begin, end, servers)):
        until = event["ended"] or now
        if event["condition"] == "planned":
            planned.append({"servers": [event["server"]], **{key: event[key] for key in ("since", "ended", "reason")}, "by": "", "from": "slurm"})
            continue
        same = [row for row in seen.get(event["server"], ()) if row["since"] < until + 60 and (row["ended"] or now) > event["since"] - 60]
        for row in same:
            row["reason"] = row["reason"] or event["reason"]
            ends[id(row)] = max(ends.get(id(row), 0.0), event["ended"] or math.inf)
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
    around = planned_work.works_around(book, begin, end)
    for row in rows:
        # D-aquila was off when it ended, and saw only later that it was over. Slurm wrote down when. Its records are read every hour.
        over, known = ends.get(id(row), math.inf), row["ended"]
        if row["kind"] in {"node.down", "node.drain"} and known and now - known > 7200 and row["since"] < over and (known <= over <= (row.get("latest") or known) or over < known - 600):
            row.update(ended=over, latest=None)
        row["seconds"] = round(ledger.overlap(begin, end, row["since"], row["ended"] or now))
        row["open"] = row["ended"] is None or row["ended"] > end
        row["planned"] = around.goes_on(row["server"], row["since"])
        # Whoever works on a server switches it off. Once it is on again when the work is over, that was no trouble.
        row["wanted"] = row["kind"] in planned_work.AWAY and not row["place"].endswith(" weak") and around.is_wanted(row["server"], row["since"], row["ended"])
    wanted = sum(row["wanted"] for row in rows)
    rows = [row for row in rows if not row.pop("wanted")]
    rows.sort(key=lambda row: row["since"])
    planned.sort(key=lambda row: row["since"])
    kinds, servers = {}, {}
    for row in rows:
        for table, key in ((kinds, row["kind"]), (servers, row["server"])):
            if key:
                place = table.setdefault(key, {"number": 0, "seconds": 0, "longest": 0})
                place["number"] += 1
                place["seconds"] += row["seconds"]
                place["longest"] = max(place["longest"], row["seconds"])
    most = lambda table, name: [{name: key, **table[key]} for key in sorted(table, key=lambda key: (-table[key]["number"], -table[key]["seconds"], natural(key)))]
    return {"number": len(rows), "seconds": sum(row["seconds"] for row in rows), "open": sum(row["ended"] is None for row in rows), "rows": rows, "kinds": most(kinds, "kind"), "servers": most(servers, "server"), "planned": planned, "wanted": wanted, "handled": handled.numbers(rows, begin)}


def server_named(name: str) -> str:
    """An older version cut the names of some servers out of the title of the trouble."""
    name = ODD_END.sub("", name)
    return "" if name in {"NFS", "GPU"} else name


def without_twins(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """A trouble that becomes worse gets another place, such as "gpu01 severe". It is still the same one."""
    found: list[dict[str, Any]] = []
    last: dict[str, dict[str, Any]] = {}
    grave = lambda row: 0 if row["place"].endswith(" weak") else 2 if row["place"].endswith(" severe") else 1
    ended = lambda row: math.inf if row["ended"] is None else row["ended"]
    for row in rows:
        key = f"{row['kind']}:{re.sub(' (weak|severe)$', '', row['place'])}"
        one = last.get(key)
        if not one or one["place"] == row["place"] or row["since"] > ended(one) + 120:
            last[key] = {**row, "worst": grave(row)}
            found.append(last[key])
            continue
        # The words of the worst that it was. The place of the worst that goes on: an advice asks for that.
        if grave(row) > one["worst"]:
            one.update({name: row[name] for name in ("title", "detail", "server")}, worst=grave(row))
        if (ended(row), grave(row)) > (ended(one), grave(one)):
            one["place"] = row["place"]
        if ended(row) > ended(one):
            one.update(ended=row["ended"], latest=row.get("latest"))
        one.update(handled.joined(one, row))
    return [{name: value for name, value in row.items() if name != "worst"} for row in found]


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
        "kwh": rounded(kwh), "mean": round(sum(hours.values()) / len(hours)) if hours else None, "from": measured.watts_from, "meters": measured.meters, "met": measured.met,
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
    eve = (begin - timedelta(days=1)).isoformat()
    for row in book.storage(min(begin - timedelta(days=1), end - timedelta(days=GROWTH_DAYS)), end):
        places.setdefault(row["place"], []).append(row)
    found = []
    for place, rows in places.items():
        inside = [row for row in rows if row["day"] >= begin.isoformat()]
        if not inside:
            continue
        # What the last day before left is where the first day began.
        first, last = next((row for row in rows if row["day"] == eve), inside[0]), inside[-1]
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
            "months": {row["day"][:7]: (row["day"], row["used"], row["total"]) for row in inside},  # The last day of each that is known, for by_month().
        })
    newest = max((row["last_day"] for row in found), default="")
    for row in found:
        # One that is not there any more is told, but it counts for nothing: it was taken away, or has another name now.
        row["gone"] = (date.fromisoformat(newest) - date.fromisoformat(row["last_day"])).days > 2
    return sorted(found, key=lambda row: (row["gone"], -row["percent"], row["place"]))


def disks_now(boxes: Iterable[dict[str, Any]] | None) -> dict[str, Any]:
    count, rows = Counter(), []
    for box in boxes or []:
        for bay in filter(has_disk, box["slots"]):
            count[bay["state"]] += 1
            if bay["state"] in {"failed", "warn", "rebuild"}:
                rows.append({"name": box["name"], "slot": bay.get("called") or bay["slot"], **{key: bay.get(key) for key in ("state", "why", "model", "serial", "size", "percent")}})
    order = {"failed": 0, "rebuild": 1, "warn": 2}
    ssds = [{"name": box["name"], "slot": bay.get("called") or bay["slot"], **{key: bay.get(key) for key in ("model", "serial", "size", "worn")}} for box in boxes or [] for bay in filter(has_disk, box["slots"]) if bay.get("ssd")]
    worn = sorted((row for row in ssds if row["worn"] is not None), key=lambda row: (-row["worn"], natural(row["name"]), natural(f"{row['slot']}")))
    unknown = sorted((row for row in ssds if row["worn"] is None), key=lambda row: (natural(row["name"]), natural(f"{row['slot']}")))
    return {"worn": worn, "worn_unknown": unknown, "count": sum(count.values()), "states": {key: count[key] for key in ("ok", "spare", "rebuild", "warn", "failed", "unknown")}, "rows": sorted(rows, key=lambda row: (order[row["state"]], natural(row["name"]), row["slot"]))}


# ---------------------------------------------------------------------------
# Month by month
# ---------------------------------------------------------------------------


def by_month(measured: Measured, report: dict[str, Any], jobs: dict[date, dict[str, Any]], now: float, zone: tzinfo | None) -> dict[str, Any] | None:
    """A row for each month, with the numbers that the report of that month alone has. None: the time is too short, or only one month is known."""
    if len(measured.days) < MONTHS_FROM:
        return None
    months: dict[date, list[date]] = {}
    for day in measured.days:
        months.setdefault(month_of(day), []).append(day)
    hours: dict[date, dict[str, list[float]]] = {month: {name: [] for name in ("cpu", "gpu", "watts")} for month in months}
    for (day, _), place in measured.hours.items():
        for name in ("cpu", "gpu"):
            if place[name].weight:
                hours[month_of(day)][name].append(place[name].value)
    for (day, _), watts in measured.watts.items():
        hours[month_of(day)]["watts"].append(watts)
    rows = [month_row(measured, report, jobs, now, zone, days, hours[month]) for month, days in months.items()]
    while rows and not rows[0]["known"]:
        rows.pop(0)  # From before anybody looked.
    if sum(row["known"] for row in rows) < 2:
        return None
    # Only whole months are compared, and only one that is alone at the top stands out.
    whole = [row for row in rows if not row["part"]]

    def most(name: str) -> str | None:
        known = sorted((row for row in whole if row[name] is not None), key=lambda row: -row[name])
        return known[0]["month"] if len(known) > 1 and known[0][name] > known[1][name] else None

    busy = next((name for name in ("gpu_hours", "cpu_hours", "gpu", "cpu") if any(row[name] for row in rows)), "cpu")
    return {"rows": rows, "busiest": most(busy), "worst": most("troubles")}


def month_row(measured: Measured, report: dict[str, Any], jobs: dict[date, dict[str, Any]], now: float, zone: tzinfo | None, days: list[date], hours: dict[str, list[float]]) -> dict[str, Any]:
    month, key = month_of(days[0]), days[0].isoformat()[:7]
    begin, end = ledger.start_of(days[0], zone), ledger.start_of(days[-1] + timedelta(days=1), zone)
    there = [one.days[day] for one in measured.servers.values() for day in days if day in one.days]
    good, bad = sum(good for good, _ in there), sum(bad for _, bad in there)
    troubles = sum(row["since"] < end and (row["ended"] is None or row["ended"] > begin) for row in report["troubles"]["rows"])
    pile, counted, watts = Pile(), [day for day in days if day in jobs], hours["watts"]
    for day in counted:
        for _, _, _, state, *sums in jobs[day]["rows"]:
            pile.add(state, *sums)
    done, space = pile.row(), [row["months"][key] for row in report["storage"]["places"] if key in row["months"]]
    newest = max((date.fromisoformat(day) for day, _, _ in space), default=None)
    space = [(used, total) for day, used, total in space if (newest - date.fromisoformat(day)).days <= 2]
    replaced, since = sum(row["what"] == "replaced" and begin <= row["time"] < end for row in report["storage"]["events"]), report["storage"]["since"]
    row = {
        "availability": share(good, good + bad), "troubles": troubles if troubles or there else None,
        **{name: rounded(sum(hours[name]) / len(hours[name])) if hours[name] else None for name in ("cpu", "gpu")},
        **{name: done[of] if counted else None for name, of in (("jobs", "number"), ("cpu_hours", "cpu_hours"), ("gpu_hours", "gpu_hours"))},
        "kwh": rounded(sum(watts) / 1000) if watts else None, "storage": rounded(100 * sum(used for used, _ in space) / sum(total for _, total in space)) if space else None,
        "replaced": replaced if replaced or since and since < end else None,
    }
    looked = measured.known_share(month, (max(begin, measured.span[0]), min(end, measured.span[1])))
    # A number of less than half of the month is not the one of the month.
    little = (looked or 0) < KNOWN_ENOUGH or any(0 < len(line) < 12 * len(days) for line in hours.values()) or 0 < len(counted) < len(days) / 2
    whole = days[0].day == 1 and (days[-1] + timedelta(days=1)).day == 1 and end <= now
    return {"month": key, "known": any(value is not None for value in row.values()), "part": little or not whole, **row}


# ---------------------------------------------------------------------------
# Whether it is time to add more
# ---------------------------------------------------------------------------


def given_to_jobs(measured: Measured, jobs: dict[date, dict[str, Any]], thing: str) -> capacity.Given:
    """thing: "gpu" or "cpu". The waits are only those of the days of which it is known how much was given: the accounting reaches much further back, and two reasons of different times are none."""
    days, hours = measured.known_days(f"{thing}_given"), []
    for (day, _), place in measured.hours.items():
        if day not in days:
            continue
        if thing == "gpu" and place["gpu_open"].weight:
            hours.append((place["gpu_open"].value, 0.0))
        elif f"{thing}_given" in place and place[f"{thing}_given"].weight:
            hours.append((place[f"{thing}_given"].value, place[f"{thing}_away"].value or 0.0))
    waits = [jobs[day]["waits"] for day in days if day in jobs and jobs[day].get("waits")]
    long = sum(number for of_day in waits for edge, number in zip((*ledger.WAITS, math.inf), of_day) if edge > capacity.LONG_WAIT)
    return capacity.Given(hours, len(days), (long, sum(map(sum, waits))) if len(waits) >= capacity.LEAST_DAYS else None)


def out_of_memory(jobs: dict[date, dict[str, Any]], days: set[date]) -> tuple[int, int]:
    """How many jobs ended because their memory was not enough, and how many ended, on the days of which the memory is known."""
    pile, counted = Pile(), [day for day in days if day in jobs]
    for day in counted:
        for _, _, _, state, *sums in jobs[day]["rows"]:
            pile.add(state, *sums)
    row = pile.row()
    return (row["memory"], row["number"]) if len(counted) >= capacity.LEAST_DAYS else (0, 0)


def room_for(measured: Measured, report: dict[str, Any], jobs: dict[date, dict[str, Any]]) -> dict[str, Any]:
    """Puts together what backend/capacity.py judges. Only what is there has a row."""
    use, slurm, rows, now = report["use"], measured.of_nodes, [], report["facts"]["now"]
    on = {name: measured.known_days(name) for name in USE}
    servers = {name: one for name, one in measured.servers.items() if one.kind == "slurm" or not slurm}
    known, cards = measured.counted("gpu")
    there = ["gpu"] * bool(cards or on["gpu_given"]) + ["cpu"]
    judged = lambda row, days: capacity.of_a_part(row, days, len(measured.days))
    if slurm:
        given = {name: given_to_jobs(measured, jobs, name) for name in there}
        rows += [judged(row, given[row["code"]].days) for row in capacity.by_jobs(given)]
    else:
        rows += [judged(capacity.by_use(name, (sum(one.busy[name] for one in servers.values()), sum(one.means[name].weight for one in servers.values())), use[name], len(on[name])), len(on[name])) for name in there]
    # A server or a device that was taken away needs nothing any more.
    full_days = [one.full_days for name, one in servers.items() if not now or measured.still_there(name)]
    rows.append(judged(capacity.of_memory(full_days, use["memory"], out_of_memory(jobs, on["memory"]) if slurm else None), len(on["memory"])))
    names = lambda level: listed(name for row in full_storage(level)(report) for name in row["servers"])
    places = [row for row in report["storage"]["places"] if not row["gone"] and row["limit"]]  # One that nobody wants to hear of may well be full.
    if places:
        rows.append(capacity.of_storage(places, names("full"), ", ".join(filter(None, map(names, ("high", "grows"))))))
    loads = [row for row in devices_there(report) if row["load_max"] is not None]
    if loads:
        over, close = (listed(row["label"] for row in loads if low <= row["load_max"] < high) for low, high in ((gear.FULL, float("inf")), (gear.BUSY, gear.FULL)))
        highest = max(loads, key=lambda row: row["load_max"])
        rows.append(capacity.of_power(highest["load_max"], highest["load"], over, close))
    # Only what stands drained now can be brought back.
    drained = sorted({row["server"] for row in report["troubles"]["rows"] if row["kind"] == "node.drain" and row["ended"] is None and report["made"]["time"] - row["since"] > capacity.FORGOTTEN and measured.still_there(row["server"])}, key=natural)
    # Where only some of the cards are measured, the others may be the busy ones.
    held = tuple(mean.value for mean in measured.held) if known >= cards * NEARLY_ALL else (None, None)
    first = capacity.before_buying(*held, len(measured.held_days), drained, listed(drained))
    return capacity.table(len(measured.looked.union(*on.values())), rows, first, slurm)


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
    """"full" is over the limit of the alarm that is in the report, "high" comes close to it, and "grows" gets there soon at this speed. Where nobody wants to hear of a storage, the report gives no advice either."""

    def level_of(row: dict[str, Any], limit: int) -> str:
        if not limit:
            return ""
        if row["percent"] >= limit - STORAGE_CLOSE:
            return "full" if row["percent"] >= limit else "high"
        return "grows" if row["full_in"] is not None and row["full_in"] <= STORAGE_SOON else ""

    return lambda report: [{"servers": [row["place"]], "count": 1, "percent": row["percent"], "full_in": row["full_in"]} for row in report["storage"]["places"] if not row["gone"] and level_of(row, row["limit"]) == level]


def warranties(report: dict[str, Any], over: bool) -> list[dict[str, Any]]:
    rows = [row for row in report["equipment"]["ending"] if (row["days"] < 0) == over]
    return one_line([row["label"] for row in rows], until=min((row["until"] for row in rows), default=""))


def idle_cards(report: dict[str, Any]) -> list[dict[str, Any]]:
    return one_line([row["server"] for row in report["use"]["servers"] if (row["gpu_given"] or 0) >= GIVEN_AT_LEAST and row["gpu"] is not None and row["gpu"] <= row["gpu_given"] * USED_AT_MOST / 100])


def nodes_that(condition: str) -> Callable[[dict[str, Any]], list[dict[str, Any]]]:
    return lambda report: one_line([row["label"] for row in report["equipment"]["servers"] if row["condition"] == condition and (condition == "down" or row["kind"] != "storage")])


def pools_that(*states: str) -> Callable[[dict[str, Any]], list[dict[str, Any]]]:
    """The RAID and ZFS pools in one of these states, see disks.checks_of()."""
    return lambda report: one_line([f"{row['server']} {row['name']}" for row in report["storage"]["pools"] if row["state"] in states])


def storage_that(state: str) -> Callable[[dict[str, Any]], list[dict[str, Any]]]:
    return lambda report: one_line([row["label"] for row in report["equipment"]["servers"] if row["kind"] == "storage" and row["state"] == state])


def urgent_time(report: dict[str, Any]) -> list[str]:
    """The kinds of urgent troubles that went on for long in this time. A time with them was not without trouble, also when all is well by now."""
    rows = [row for row in report["troubles"]["rows"] if alerts.is_urgent(f"{row['kind']}:{row['place']}")]
    return sorted({row["kind"] for row in rows if sum(one["seconds"] for one in rows if one["kind"] == row["kind"]) >= URGENT_LONG * 60})


def still(kind: str) -> Callable[[dict[str, Any]], list[dict[str, Any]]]:
    """The servers with a trouble of this kind that was not over yet. A mere sign of one is not among them. The switches and power devices are asked themselves, see devices_that()."""
    return lambda report: one_line([
        row["server"] for row in report["troubles"]["rows"] if row["kind"] == kind and row["open"] and row["server"] and not gear.is_gear(row["server"]) and (kind == "link.down" or not row["place"].endswith(" weak")) and not signs.is_mine(f"{kind}:{row['place']}")
    ])


def open_alike(wanted: Callable[[str], Any]) -> Callable[[dict[str, Any]], list[dict[str, Any]]]:
    """The servers with a trouble of this sort that was not over yet. Several servers with the same have one trouble, and get a line of their own."""
    def find(report: dict[str, Any]) -> list[dict[str, Any]]:
        rows = [row for row in report["troubles"]["rows"] if row["open"] and wanted(f"{row['kind']}:{row['place']}")]
        # Their detail begins with the names, and the title with how many there are.
        together = [{"servers": [row["detail"].partition(" · ")[0]], "count": int(re.search(r"\d+", row["title"])[0])} for row in rows if not row["server"]]
        return one_line([row["server"] for row in rows if row["server"]]) + together

    return find


def open_inside(kind: str) -> Callable[[dict[str, Any]], list[dict[str, Any]]]:
    """A stopped service or a missing folder."""
    return open_alike(lambda key: key.startswith(f"{kind}:") and inside.thing_of(key))


def often(kind: str) -> Callable[[dict[str, Any]], list[dict[str, Any]]]:
    """The servers to which this happened again and again."""
    def find(report: dict[str, Any]) -> list[dict[str, Any]]:
        times = Counter(row["server"] for row in report["troubles"]["rows"] if row["kind"] == kind and row["server"])
        return one_line([server for server, number in times.items() if number >= OFTEN], times=OFTEN)

    return find


def devices_there(report: dict[str, Any]) -> list[dict[str, Any]]:
    """Without those that nobody watches any more, unless the report is about a time long ago."""
    return [row for row in report["devices"]["rows"] if row["watched"] or not report["facts"]["now"]]


def devices_that(are: Callable[[dict[str, Any]], Any]) -> Callable[[dict[str, Any]], list[dict[str, Any]]]:
    """The switches, UPS and power units of which this is true."""
    return lambda report: one_line([row["label"] for row in devices_there(report) if are(row)], most=max((row["load_max"] or 0 for row in devices_there(report) if are(row)), default=0))


def is_full(row: dict[str, Any]) -> bool:
    """Somebody has to plan before it is too much. A phase may also be loaded more than the others."""
    return (row["load_max"] or 0) >= gear.BUSY


def on_lists(part: str, are: Callable[[dict[str, Any]], Any]) -> Callable[[dict[str, Any]], list[dict[str, Any]]]:
    """The services or the tasks of which this is true."""
    return lambda report: one_line([row["label"] for row in report["services"][part] if are(row)])


def hot_rooms(report: dict[str, Any]) -> list[dict[str, Any]]:
    times = sum(row["kind"] == "room.hot" for row in report["troubles"]["rows"])
    return [{"servers": [], "count": times}] if times else []


# The most urgent first. What is not in here is not advised.
RULES = (
    Rule("gear.down", "now", devices_that(lambda row: row["wrong"] == [gear_days.SILENT]), "응답하지 않는 스위치나 전원 장치를 확인하세요.", "{names}: 리포트를 만든 시점에 응답하지 않는 장비가 {count}대 있습니다. 그동안은 정전이나 고장이 나도 알 수 없습니다."),
    Rule("gear.bad", "now", devices_that(lambda row: row["level"] == "bad" and row["wrong"] != [gear_days.SILENT]), "고장을 알린 스위치나 전원 장치를 점검하세요.", "{names}: 리포트를 만든 시점에 고장이나 전원 이상을 알리는 장비가 {count}대 있습니다."),
    Rule("disk.failed", "now", bays_that("failed"), "고장 난 디스크를 교체하세요.", "{names}: 고장 난 디스크가 {count}개 있습니다. 하나가 더 고장 나면 데이터를 잃을 수 있습니다."),
    Rule("pool.damaged", "now", pools_that("damaged"), "손상된 데이터를 백업에서 다시 가져오세요.", "{names}: ZFS가 고치지 못한 데이터 오류가 있는 디스크 그룹이 {count}개 있습니다. 어느 파일인지는 그 서버에서 zpool status -v 명령으로 볼 수 있습니다."),
    Rule("part.bad", "now", parts_that("bad"), "고장 난 부품을 교체하세요.", "{names}: 서버의 관리 보드가 고장이라고 알린 부품이 {count}개 있습니다."),
    Rule("gpu.failed", "now", still("gpu.failed"), "고장 난 GPU를 점검하세요.", "{names}: 리포트를 만든 시점에 GPU가 고장을 알리거나 보이지 않는 서버가 {count}대 있습니다. 서버를 다시 켜 보고, 그대로면 제조사에 문의하세요."),
    Rule("memory.failed", "now", open_alike(lambda key: signs.OF_MEMORY.fullmatch(key) and alerts.is_urgent(key)), "고장 난 메모리를 교체하세요.", "{names}: 고치지 못한 메모리 오류가 난 서버가 {count}대 있습니다. 어느 메모리 모듈인지 서버의 관리 보드에서 확인하고 제조사에 교체를 문의하세요."),
    Rule("node.down", "now", nodes_that("down"), "꺼져 있는 서버를 확인하세요.", "{names}: 리포트를 만든 시점에 응답하지 않는 서버가 {count}대 있습니다."),
    Rule("folder.missing", "now", open_inside(inside.FOLDER), "서버에서 빠진 폴더를 다시 연결하세요.", "{names}: 리포트를 만든 시점에, 켜질 때마다 연결하던 폴더가 빠져 있는 서버가 {count}대 있습니다. 작업이 파일을 찾지 못하거나 시스템 디스크에 저장할 수 있습니다."),
    Rule("service.down", "now", on_lists("services", lambda row: row["state"] == "bad"), "응답하지 않는 서비스를 확인하세요.", "{names}: 리포트를 만든 시점에 답하지 않거나 오류를 내는 서비스가 {count}개 있습니다."),
    Rule("task.bad", "now", on_lists("tasks", lambda row: row["state"] in {"late", "failed"}), "끝나지 않은 정기 작업을 확인하세요.", "{names}: 제때 끝났다는 신호가 없거나 실패를 알린 정기 작업이 {count}개 있습니다. 백업이라면 최근 사본이 없을 수 있습니다."),
    Rule("storage.part", "now", storage_that("part"), "저장소 서버의 디스크를 확인하세요.", "{names}: 저장소의 디스크 가운데 일부에 연결되지 않는 서버가 {count}대 있습니다. 그 디스크에 있는 파일은 열리지 않습니다."),
    Rule("storage.full", "now", full_storage("full"), "저장 공간을 비우거나 늘리세요.", "{names}: {percent}% 찼습니다. 가득 차면 작업이 파일을 쓰지 못하고 멈춥니다.", of_now=False),
    Rule("storage.soon", "soon", full_storage("high"), "저장 공간을 정리하거나 늘릴 계획을 세우세요.", "{names}: {percent}% 찼습니다.", of_now=False),
    Rule("storage.grows", "soon", full_storage("grows"), "저장 공간을 정리하거나 늘릴 계획을 세우세요.", "{names}: {percent}% 찼고, 이 속도면 {full_in}일 뒤에 가득 찹니다.", of_now=False),
    Rule("disk.warn", "soon", bays_that("warn"), "이상 징후가 있는 디스크를 미리 교체하세요.", "{names}: 오류가 쌓이거나 수명이 거의 다한 디스크가 {count}개 있습니다."),
    Rule("pool.mended", "soon", pools_that("repaired", "differs"), "검사에서 잘못된 데이터가 나온 디스크 그룹을 지켜보세요.", "{names}: 최근 7일 안에 검사에서 잘못된 데이터가 나온 디스크 그룹이 {count}개 있습니다. 되풀이되면 디스크, 케이블, 메모리를 점검하세요."),
    Rule("disk.hidden", "soon", lambda report: one_line(report["storage"]["hidden"]), "고장을 볼 수 없는 디스크를 볼 수 있게 하세요.", "{names}: 디스크가 RAID 컨트롤러 뒤에 있어서, 고장 나도 알림이 가지 않는 서버가 {count}대 있습니다. 할 일은 관리/설정의 '연결'에 나옵니다."),
    Rule("part.warn", "soon", parts_that("warn"), "이상을 알린 부품을 확인하세요.", "{names}: 서버의 관리 보드가 주의가 필요하다고 알린 부품이 {count}개 있습니다."),
    Rule("memory.wrong", "soon", open_alike(lambda key: signs.OF_MEMORY.fullmatch(key) and not alerts.is_urgent(key)), "이상 징후가 있는 메모리를 점검하세요.", "{names}: 메모리 오류가 여러 날 되풀이되거나 메모리가 줄어든 서버가 {count}대 있습니다."),
    Rule("node.often", "soon", lambda report: one_line([row["server"] for row in report["availability"]["servers"] if row["fell"] >= OFTEN], times=OFTEN), "자주 멈추는 서버를 점검하세요.", "{names}: 이 기간에 {times}번 이상 멈춘 서버가 {count}대 있습니다. 메모리, 전원, 온도를 차례로 확인하세요.", of_now=False),
    Rule("server.restarted", "soon", often(inside.RESTARTED), "저절로 다시 켜지는 서버를 점검하세요.", "{names}: 이 기간에 {times}번 이상 저절로 다시 켜진 서버가 {count}대 있습니다. 전원, 메모리, 온도를 차례로 확인하세요.", of_now=False),
    Rule("service.failed", "soon", open_inside(inside.SERVICE), "멈춘 서비스를 다시 켜세요.", "{names}: 리포트를 만든 시점에 멈춰 있는 서비스가 있습니다. 어느 서비스인지는 장애 목록에 나옵니다."),
    Rule("memory.out", "soon", often(inside.MEMORY), "메모리가 자주 모자라는 서버를 확인하세요.", "{names}: 이 기간에 {times}번 이상 메모리가 모자라 프로그램이 종료된 서버가 {count}대 있습니다. 메모리를 많이 쓰는 프로그램을 옮기거나 메모리를 늘리세요.", of_now=False),
    Rule("node.drained", "soon", nodes_that("warn"), "점검 상태로 남은 노드를 다시 쓸 수 있게 하세요.", "{names}: 점검 상태라서 새 작업을 받지 않는 노드가 {count}대 있습니다."),
    Rule("storage.back", "soon", storage_that("back"), "저장소가 다시 연결될 때까지 지켜보세요.", "{names}: 다시 켜져서 연결을 되찾고 있는 저장소 서버가 {count}대 있습니다. 오래 걸리면 서버의 로그를 확인하세요."),
    Rule("gpu.hot", "soon", lambda report: one_line([row["server"] for row in report["power"]["servers"] if row["hot_hours"]], limit=report["power"]["heat"]["limit"]), "뜨거워지는 GPU의 냉각을 확인하세요.", "{names}: GPU 온도가 {limit}°C를 넘은 때가 있습니다. 흡기 필터, 팬, 서버실 온도를 확인하세요.", of_now=False),
    Rule("room.hot", "soon", hot_rooms, "서버실의 냉방을 점검하세요.", "이 기간에 서버실이 너무 더웠던 때가 {count}번 있습니다. 더운 곳에서는 부품이 빨리 고장 나고 서버가 스스로 꺼질 수 있습니다.", of_now=False),
    Rule("ups.old", "soon", devices_that(lambda row: row["kind"] == gear.UPS and row["old"] and row["level"] != "bad"), "UPS의 배터리를 교체하세요.", "{names}: 배터리가 거의 비었거나 교체할 때가 된 UPS가 {count}대 있습니다. 정전이 나면 버티지 못할 수 있습니다."),
    Rule("ups.cuts", "soon", devices_that(lambda row: row["cuts"] >= OFTEN), "정전이 잦은 이유를 확인하세요.", "{names}: 이 기간에 정전으로 배터리를 여러 번 쓴 UPS가 {count}대 있습니다. 건물의 전기 설비와 UPS의 입력 전원을 점검하세요.", of_now=False),
    Rule("ups.full", "soon", devices_that(lambda row: row["kind"] == gear.UPS and is_full(row)), "UPS에 연결한 장비를 줄이거나 용량을 늘리세요.", "{names}: 부하가 {most}%까지 올랐습니다. 100%를 넘으면 정전 때 서버가 바로 꺼질 수 있습니다.", of_now=False),
    Rule("pdu.full", "soon", devices_that(lambda row: row["kind"] in {gear.PDU, gear.ATS} and is_full(row)), "한쪽으로 몰린 전원선을 나누어 꽂으세요.", "{names}: 가장 많이 쓴 곳이 한계의 {most}%까지 올랐습니다. 차단기가 내려가면 연결된 서버가 모두 꺼집니다.", of_now=False),
    Rule("gear.warn", "soon", devices_that(lambda row: row["level"] == "warn" and not row["old"]), "이상을 알린 스위치나 전원 장치를 확인하세요.", "{names}: 주의가 필요한 장비가 {count}대 있습니다. 하드웨어 화면의 스위치·전원에서 이유를 볼 수 있습니다."),
    Rule("link.down", "soon", still("link.down"), "끊기거나 느려진 네트워크 연결을 확인하세요.", "{names}: 전에 연결되어 있던 포트가 끊기거나 느려진 서버가 {count}대 있습니다. 케이블과 스위치를 확인하세요."),
    Rule("link.errors", "soon", open_alike(signs.OF_A_LINE.fullmatch), "오류가 나는 네트워크 연결을 점검하세요.", "{names}: 연결이 자꾸 끊겼다가 붙거나 전송 오류가 늘고 있는 서버가 {count}대 있습니다. 케이블과 광모듈을 확인하고, 여러 서버에서 함께 생겼으면 스위치부터 확인하세요."),
    Rule("service.certificate", "soon", on_lists("services", lambda row: row["days"] is not None and row["days"] < services.STEPS[0]), "서비스의 인증서를 새것으로 바꾸세요.", "{names}: 인증서의 기간이 끝났거나 30일 안에 끝나는 서비스가 {count}개 있습니다. 끝나면 브라우저가 경고하고, 다른 프로그램은 접속을 거부할 수 있습니다."),
    Rule("warranty.over", "soon", lambda report: warranties(report, True), "보증이 끝난 장비의 연장 견적을 받으세요.", "{names}: 보증이 끝난 장비가 {count}대 있습니다. 고장 나면 부품을 따로 사야 합니다."),
    Rule("warranty.ends", "plan", lambda report: warranties(report, False), "보증이 곧 끝나는 장비의 연장 견적을 받으세요.", "{names}: 90일 안에 보증이 끝나는 장비가 {count}대 있습니다. 가장 빠른 날은 {until}입니다."),
    Rule("alarms.none", "soon", lambda report: [] if report["facts"]["alarms"] else [{"servers": [], "count": 0}], "장애 알림을 받을 곳을 정하세요.", "지금은 장애가 나도 아무에게도 알림이 가지 않습니다."),
    Rule("pool.unchecked", "plan", pools_that("unchecked"), "RAID와 ZFS의 정기 검사를 켜 두세요.", "{names}: 60일 넘게 데이터를 검사하지 않은 디스크 그룹이 {count}개 있습니다. 검사하지 않으면 데이터가 나빠져도 알 수 없습니다."),
    Rule("gpu.idle", "plan", idle_cards, "GPU를 받아 놓고 쓰지 않는 작업을 확인하세요.", "{names}: 작업에 준 GPU가 대부분 쉬고 있었던 서버가 {count}대 있습니다.", of_now=False),
    Rule("room.short", "plan", lambda report: capacity.advised(report["capacity"], "short"), "{thing}를 늘리는 것을 검토하세요.", "{why}", of_now=False),
    Rule("room.tight", "plan", lambda report: capacity.advised(report["capacity"], "tight"), "{thing}가 빠듯한지 지켜보세요.", "{why}", of_now=False),
    Rule("room.other", "plan", lambda report: capacity.advised(report["capacity"], "enough", waits=True), "{thing}를 늘리기 전에 작업의 요청부터 확인하세요.", "{why}", of_now=False),
    Rule("versions.differ", "plan", lambda report: one_line(report["facts"]["different"]), "서버들의 버전을 맞추세요.", "{names}: 운영체제, 드라이버, 펌웨어 가운데 하나라도 버전이 나머지 서버와 다른 서버가 {count}대 있습니다."),
)
URGENT = ("now", "soon", "plan")


def advice(report: dict[str, Any]) -> list[dict[str, Any]]:
    rows = []
    for rule in RULES:
        if rule.of_now and not report["facts"]["now"]:
            continue
        for found in rule.find(report):
            words = {**found, "names": listed(found["servers"])}
            rows.append({"code": rule.code, "urgent": rule.urgent, **found, "what": rule.what.format(**words), "why": rule.why.format(**words)})
    return sorted(rows, key=lambda row: URGENT.index(row["urgent"]))


def light(report: dict[str, Any]) -> tuple[str | None, list[str]]:
    """Red, yellow or green, and the reasons as codes. None: nobody looked, and that is not green."""
    urgent = [row["code"] for row in report["advice"] if row["urgent"] == "now"]
    known = report["availability"]["share"]
    if known is not None and known < 97:
        urgent.append("availability")
    if urgent:
        return "bad", list(dict.fromkeys(urgent))
    soon = [row["code"] for row in report["advice"] if row["urgent"] == "soon"] + [f"was.{kind}" for kind in urgent_time(report)]
    if known is not None and known < 99.5:
        soon.append("availability")
    # Somebody who looked for a day cannot say that the month was good.
    return ("warn", list(dict.fromkeys(soon))) if soon else ("good" if known is not None and (report["known"]["share"] or 0) >= KNOWN_ENOUGH else None, [])


# ---------------------------------------------------------------------------
# Equipment and changes
# ---------------------------------------------------------------------------


def equipment(servers: list[dict[str, Any]], warranty: dict[str, list[dict[str, Any]]]) -> dict[str, Any]:
    dated = {row["name"]: row for row in warranty.get("servers") or []}
    rows = []
    for server in servers:
        about, versions, size = dated.get(server["name"]) or {}, server.get("versions") or {}, server.get("measured_size") or {}
        rows.append({
            "server": server["name"], "label": server["label"], "kind": server["kind"], "condition": server.get("condition") or "", "state": server.get("state") or "",
            "vendor": server["vendor"], "model": server["model"], "virtual": bool(server.get("virtual")), "tag": about.get("tag") or "", "serial": server.get("serial") or "",
            "until": about.get("until") or "", "days": about.get("days"), "place": server.get("place") or "",
            "cores": server.get("cpu_total") or size.get("cores") or None, "memory_gb": round((server.get("mem_total_mb") or size.get("memory_mb") or 0) / 1024) or None,
            "gpus": server.get("gpu_total") or 0, "gpu_model": server.get("gpu_model") or "",
            **{key: versions.get(key) or "" for key in upkeep.VERSIONS},
        })
    others = [{"label": row["label"], "tag": row["tag"], "until": row["until"], "days": row["days"]} for row in warranty.get("others") or []]
    ending = [{key: row[key] for key in ("label", "until", "days")} for row in upkeep.ending({key: warranty.get(key) or [] for key in ("servers", "others")}) if row["days"] <= upkeep.SOON]
    nodes = [row for row in rows if row["kind"] != BOX]
    # The sum of the servers of which it is known, and how many these are. None: of nobody.
    of = lambda key: sum(row[key] or 0 for row in nodes) or None
    sums = {"servers": len(nodes), "cores": of("cores"), "gpus": sum(row["gpus"] for row in nodes), "memory_gb": of("memory_gb"), "sized": min(sum(row[key] is not None for row in nodes) for key in ("cores", "memory_gb"))}
    return {"servers": sorted(rows, key=lambda row: natural(row["label"])), "others": others, "ending": ending, "sums": sums}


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
                elif action not in {"report.note", "report.test", "report.check", "report.handover"}:  # Work on the report itself is no change.
                    detail = entry.get("detail")
                    rows.append({"time": moment, "user": str(entry.get("user") or "")[:64], "action": action[:80], "status": str(entry.get("status") or "")[:20], "detail": detail if isinstance(detail, dict) and len(line) < 4000 else {}})
    except OSError:
        pass
    return {"rows": rows[-1000:], "logins": logins}


def changes(book: ledger.Ledger, path: Path, begin: float, end: float, now: float) -> dict[str, Any]:
    servers = book.servers()
    # Every server is new on the first day of the one who tells of it: Slurm remembers its nodes for longer than Prometheus the others. That says nothing.
    source = lambda about: about["kind"] if about["kind"] in {"slurm", "self"} else ""
    known: dict[str, float] = {}
    for about in servers.values():
        known[source(about)] = min(known.get(source(about), math.inf), about["first"])
    new = [{"server": name, "time": about["first"]} for name, about in servers.items() if max(begin, known[source(about)] + 2 * 86400) <= about["first"] < end]
    gone = [{"server": name, "time": about["last"]} for name, about in servers.items() if begin <= about["last"] < end and now - about["last"] > 86400]
    order = lambda rows: sorted(rows, key=lambda row: (row["time"], natural(row["server"])))
    return {**audit_rows(path, begin, end), "new": order(new), "gone": order(gone), "versions": book.changes(begin, end), "parts": exchanged.between(book, begin, end)}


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

    measured = Measured(book, begin, end, graphs, lambda part: tell(0.4 * part, "servers"), limits, now)
    before = Measured(book, before_begin, before_end, graphs, lambda part: tell(0.4 + 0.3 * part, "before"), limits, now)
    tell(0.72, "jobs")
    days = days_between(begin, end)
    of_days = book.jobs(begin, end)
    tell(0.85, "now")
    facts = ask()
    price = facts.get("price")
    had = troubles(book, first, last, now)
    report: dict[str, Any] = {
        "range": {"begin": begin.isoformat(), "end": end.isoformat(), "days": length, "before": {"begin": before_begin.isoformat(), "end": before_end.isoformat()}, "zone": str(getattr(zone, "key", "") or ""), "over": now >= last},
        "made": {"time": now, "version": 1},
        "facts": {"now": (today - end).days <= STILL_NOW, "alarms": bool(facts.get("alarms")), "different": facts.get("different") or []},
        "cluster": facts.get("cluster") or "",
        "slurm": measured.of_nodes or bool(of_days) or bool(book.filled("jobs")),  # Without it, no page speaks of jobs.
        "availability": availability(measured, had["rows"], now),
        "troubles": had,
        "use": use(measured, of_days),
        "jobs": job_sums(of_days, days),
        "storage": {"limit": limits.storage, "places": [{**row, "limit": limits.at(row["place"]).storage} for row in storage(book, begin, end)], "disks": disks_now(facts.get("disks")), "hidden": facts.get("hidden") or [], "pools": facts.get("pools") or [], "events": book.disks(first, last), "since": book.disks_since()},
        "power": power(measured, price, zone),
        "hardware": {"events": None, "health": None, "noted": None, "inventory": None, **(facts.get("hardware") or {})},
        "equipment": inventory.with_sums(equipment(facts.get("servers") or [], facts.get("warranty") or {}), facts.get("disks")),
        "changes": changes(book, facts["audit"], first, last, now),
    }
    report["devices"] = gear_days.chapter(book, (begin, end), (first, last), facts.get("gear") or [], had["rows"], (facts.get("warranty") or {}).get("servers") or [], now, report["facts"]["now"])
    report["services"] = service_days.chapter(book, begin, end, facts.get("services") or [], facts.get("tasks") or [], had["rows"], now, report["facts"]["now"])
    report["months"] = by_month(measured, report, of_days, now, zone)
    report["capacity"] = room_for(measured, report, of_days)
    for row in report["storage"]["places"]:
        del row["months"]
    del of_days  # Before the other half of a long time comes into memory.
    if not report["facts"]["now"]:
        # What is broken today says nothing about a time long ago.
        report["storage"] |= {"disks": disks_now(None), "hidden": [], "pools": []}
        report["hardware"] |= {"health": None, "noted": None, "inventory": None}
    report["advice"] = advice(report)
    report["known"] = known_since(book, measured)
    report["glance"] = glance(report, before, troubles(book, earlier, first, now), book.jobs(before_begin, before_end), storage(book, before_begin, before_end), price, zone)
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

    over = report["range"]["over"]  # A sum that still grows is not compared with one of a whole time.
    places, old_places = ([row for row in rows if not row["gone"]] for rows in (report["storage"]["places"], storage_before))
    same_places = {row["place"] for row in old_places} == {row["place"] for row in places}
    used, total = sum(row["end"] for row in places), sum(row["total"] for row in places)
    colour, because = light(report)
    events, since = report["storage"]["events"], report["storage"]["since"]
    bays = bool(events or report["storage"]["disks"]["count"] and since and ledger.day_of(since, zone) <= date.fromisoformat(report["range"]["end"]))  # Else nobody would know that one broke.
    here = report["power"]
    whole = all(not numbers["meters"] or numbers["meters"] >= numbers["met"] for numbers in (old_power, here))
    same_meters = over and hours_known(old_power) and old_power["from"] == here["from"] and (whole or old_power["meters"] == here["meters"])
    watched = bool(report["availability"]["servers"] or report["troubles"]["rows"])  # No trouble is only good news when somebody looked.
    return {
        "light": colour, "because": because,
        "enough": report["availability"]["share"] is not None and (report["known"]["share"] or 0) >= KNOWN_ENOUGH,  # To say how the whole time was.
        "availability": pair(report["availability"]["share"], old_there["share"], compare),
        "troubles": pair(report["troubles"]["number"] if watched else None, troubles_before["number"], over and compare),
        "trouble_seconds": pair(report["troubles"]["seconds"] if watched else None, troubles_before["seconds"], over and compare),
        **{name: pair(report["use"][name], old_use[name], old_use[name] is not None and sum(row[name] is not None for row in old_use["days"]) >= length / 2) for name in USE},
        "jobs": pair(report["jobs"]["number"] if report["jobs"] else None, old_jobs["number"] if old_jobs else None, over and bool(old_jobs)),
        "cpu_hours": pair(report["jobs"]["cpu_hours"] if report["jobs"] else None, old_jobs["cpu_hours"] if old_jobs else None, over and bool(old_jobs)),
        "gpu_hours": pair(report["jobs"]["gpu_hours"] if report["jobs"] else None, old_jobs["gpu_hours"] if old_jobs else None, over and bool(old_jobs)),
        "kwh": pair(report["power"]["kwh"], old_power["kwh"], same_meters),
        "money": pair(report["power"]["money"], old_power["money"], same_meters),
        "storage_percent": pair(rounded(100 * used / total) if total else None, rounded(100 * sum(row["end"] for row in old_places) / (sum(row["total"] for row in old_places) or 1)) if old_places else None, same_places),
        "storage_growth": pair(growth(places), growth(old_places), over and same_places and all((date.fromisoformat(row["first_day"]) - before.begin).days <= length * (1 - NEARLY_ALL) for row in old_places)),
        "disks_failed": pair(sum(row["what"].startswith("failed") for row in events) if bays else None, None, False),
        "disks_replaced": pair(sum(row["what"] == "replaced" for row in events) if bays else None, None, False),
        "cuts": pair(len(report["devices"]["cuts"]) if any(row["kind"] == gear.UPS for row in report["devices"]["rows"]) else None, None, False),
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
        "disks": moment(book.disks_since()), "devices": first("SELECT MIN(day) FROM gear"), "services": first("SELECT MIN(day) FROM services"), "share": measured.known_share(), "every": ledger.LOOK_EVERY,
    }


def why_not_written(trouble: str) -> str:
    """What SQLite says, for people."""
    if "full" in trouble or "No space" in trouble:
        return "D-aquila 서버의 디스크가 가득 찼습니다."
    return "D-aquila 서버의 디스크에 쓸 수 없습니다." if re.search("readonly|read-only|Read-only|unable to open", trouble) else trouble


def missing(book: ledger.Ledger, report: dict[str, Any], measured: Measured) -> list[dict[str, Any]]:
    """What the report cannot say, and why. The page has a sentence for every code."""
    rows = []

    def tell(chapter: str, code: str, **values: Any) -> None:
        rows.append({"chapter": chapter, "code": code, **values})

    accounting, hidden = book.fact("accounting") or {}, report["storage"]["hidden"]
    if book.trouble:
        tell("all", "ledger-broken", why=why_not_written(book.trouble))
    if not measured.servers:
        tell("availability", "nothing-yet")
    elif measured.first and measured.first > measured.begin:
        tell("availability", "known-later", since=measured.first.isoformat())
    if measured.servers and (report["known"]["share"] or 0) < KNOWN_ENOUGH:
        tell("availability", "little-time", percent=round(report["known"]["share"] or 0))
    if report["availability"]["silent_minutes"]:
        tell("availability", "silent-slurm", hours=round(report["availability"]["silent_minutes"] / 60, 1))
    # The jobs of a day are summed up when it is over.
    over = report["range"]["days"] - (not report["range"]["over"])
    if report["jobs"] is None and not report["slurm"]:
        pass  # There is nothing to miss.
    elif report["jobs"] is None and not over:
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
        there = report["equipment"]["sums"]["gpus"] or report["power"]["from"] in {"gpu", "mixed"} or report["power"]["heat"]["gpu"] is not None
        tell("use", "no-gpu-numbers" if there else "no-gpus")
    for code, name in (("some-servers", "cpu"), ("some-gpus", "gpu")):
        known, of = measured.counted(name)
        if known < of and use_of[name] is not None:
            tell("use", code, known=known, of=of)
    if not report["storage"]["places"]:
        tell("storage", "no-storage")
    elif all(row["per_day"] is None for row in report["storage"]["places"]):
        tell("storage", "too-few-days", least=LEAST_GROWTH_DAYS)
    if not report["facts"]["now"]:
        tell("storage", "long-ago")
    elif report["storage"]["disks"]["count"]:
        if report["known"]["disks"] and report["known"]["disks"] > report["range"]["begin"]:
            tell("storage", "disks-later", since=report["known"]["disks"])
    elif not hidden or any(row["kind"] != BOX and not row["virtual"] and row["label"] not in hidden for row in report["equipment"]["servers"]):
        tell("storage", "no-disks")
    if hidden:
        tell("storage", "hidden-disks", count=len(hidden), names=listed(hidden))
    if report["power"]["kwh"] is None:
        tell("power", "no-watts")
    elif report["power"]["from"] == "gpu":
        tell("power", "only-gpus")
    elif report["power"]["from"] == "mixed" and report["power"]["meters"] >= report["power"]["met"]:
        tell("power", "meters-later")
    elif report["power"]["from"] == "mixed":
        tell("power", "some-meters-gpus", known=report["power"]["meters"], of=report["power"]["met"])
    elif 0 < report["power"]["meters"] < report["power"]["met"]:
        tell("power", "some-meters", known=report["power"]["meters"], of=report["power"]["met"])
    if report["power"]["kwh"] is not None and report["power"]["hours"] < 0.95 * report["power"]["hours_all"] and report["range"]["over"]:
        tell("power", "some-hours", known=report["power"]["hours"], of=report["power"]["hours_all"])
    if not report["facts"]["now"]:
        tell("hardware", "long-ago")
    elif report["hardware"]["health"] is None:
        tell("hardware", "no-parts")
    if report["devices"]["rows"] and (report["known"]["devices"] or report["range"]["end"]) > report["range"]["begin"]:
        tell("devices", "devices-later", since=report["known"]["devices"] or report["range"]["end"])
    if any(report["services"].values()) and (report["known"]["services"] or report["range"]["end"]) > report["range"]["begin"]:
        tell("services", "services-later", since=report["known"]["services"] or report["range"]["end"])
    if not report["facts"]["now"]:
        tell("equipment", "as-of-today")
    sums = report["equipment"]["sums"]
    if sums["sized"] < sums["servers"]:
        tell("equipment", "some-sizes" if sums["sized"] else "no-sizes", known=sums["sized"], of=sums["servers"])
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
            item, today = self._known.get((begin, end)), self.today()
            # One that was begun before its last day was over is not the whole report, however new it is.
            old = item and item["state"] != "making" and (fresh or item["day"] <= end < today or time.monotonic() - item["at"] > (60 if item["state"] == "failed" else self._good_for(end)))
            if item is None or old:
                item = {"state": "making", "share": 0.0, "step": "waiting", "at": time.monotonic(), "day": today}
                threading.Thread(target=self._work, args=(begin, end, item), name="report", daemon=True).start()
                self._known[begin, end] = item  # Only now. A server without a process left refuses the thread, and nobody would ever make this report.
                for key in sorted((key for key in self._known if self._known[key]["state"] != "making"), key=lambda key: self._known[key]["at"])[:-self.KEPT or None]:
                    del self._known[key]
            return {key: value for key, value in item.items() if key not in {"at", "day"}}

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
    # The kind of the numbers of each row, where the column alone does not tell it.
    kinds: list[str] = field(default_factory=list)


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
        lines.append("".join(cell(f"{column_name(place)}{number}", value, sheet.kinds[number - 2] if sheet.kinds and kind == "number" else kind, zone) for place, (value, (_, kind)) in enumerate(zip(row, sheet.columns))))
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
POOL_WORDS = {"damaged": "손상된 데이터 있음", "repaired": "잘못된 데이터를 고침", "differs": "맞지 않는 데이터 있음", "unchecked": "60일 넘게 검사 안 함", "ok": "정상", "unknown": "모름"}
STATUS_WORDS = {"ok": "됨", "denied": "거절됨"}
LEVEL_WORDS = {"bad": "고장", "warn": "주의", "note": "참고", "info": "알림"}
DEVICE_WORDS = {"bad": "문제 있음", "warn": "주의", "ok": "정상", "note": "참고", "unknown": "알 수 없음"}
SERVICE_WORDS = {"ok": "정상", "bad": "문제 있음", "late": "늦음", "failed": "실패", "new": "알 수 없음"}
EXCHANGED_WORDS = {"power": "전원 장치", "memory": "메모리", "processor": "CPU", "card": "확장 카드", "network": "네트워크 카드", "fan": "팬", "battery": "배터리"}
CHANGED_WORDS = {"cores": "CPU 코어 수", "memory_mb": "메모리 (MB)", "gpus": "GPU 수", "kernel": "커널", "os": "운영체제", "nvidia_driver": "GPU 드라이버", "slurm": "Slurm", "bios": "BIOS", "bmc": "BMC"}
WEEKDAYS = ("월요일", "화요일", "수요일", "목요일", "금요일", "토요일", "일요일")
GLANCE_WORDS = (
    ("availability", "가동률 (%)"), ("troubles", "장애 건수"), ("trouble_seconds", "장애 시간의 합 (시간)"), ("cpu", "평균 CPU 사용률 (%)"), ("memory", "평균 메모리 사용률 (%)"), ("gpu", "평균 GPU 사용률 (%)"),
    ("cpu_given", "작업에 준 CPU (%)"), ("gpu_given", "작업에 준 GPU (%)"), ("jobs", "끝난 작업"), ("cpu_hours", "CPU 사용 시간 (코어·시간)"), ("gpu_hours", "GPU 사용 시간 (장·시간)"), ("kwh", "전력량 (kWh)"), ("money", "전기 요금 (원)"),
    ("storage_percent", "저장 공간 사용률 (%)"), ("storage_growth", "늘어난 저장 공간 (TB)"), ("disks_failed", "이 기간에 고장 난 디스크"), ("disks_replaced", "교체한 디스크"), ("cuts", "정전 횟수"), ("parts_bad", "고장 난 부품"), ("warranties", "보증이 끝났거나 90일 안에 끝나는 장비"),
)
TERABYTE = 1024**4
# Why something is not in the report, for the file and the mail. The page has the same sentences, see REPORT_MISSING in report.js.
MISSING_WORDS = {
    "ledger-broken": "기록을 저장하지 못한 때가 있어서 빠진 값이 있을 수 있습니다: {why}",
    "nothing-yet": "이 기간에는 서버를 지켜본 기록이 없습니다.",
    "known-later": "{since}부터 기록이 있습니다. 그 전은 알 수 없습니다.",
    "little-time": "서버를 지켜본 시간이 이 기간의 {percent}%뿐이어서, 가동률과 장애는 지켜본 동안의 것만 나옵니다.",
    "silent-slurm": "Slurm이 응답하지 않은 {hours}시간은 어느 계산 노드도 쓸 수 없던 시간으로 셉니다.",
    "no-accounting": "Slurm이 끝난 작업을 기록하지 않아서(accounting 없음) 작업에 대해서는 알 수 없습니다.",
    "no-jobs": "이 기간의 작업 기록이 없습니다.",
    "day-not-over": "작업은 하루가 끝난 뒤에 셉니다. 내일부터 보입니다.",
    "some-days": "{of}일 가운데 {known}일의 작업만 기록이 있습니다.",
    "no-numbers": "CPU와 메모리 사용률을 잰 기록이 없습니다.",
    "no-gpu-numbers": "GPU 사용률을 잰 기록이 없습니다. GPU 서버에 GPU 측정 프로그램이 있어야 잴 수 있습니다.",
    "no-gpus": "이 클러스터에는 GPU가 없습니다.",
    "some-servers": "CPU와 메모리 사용률은 서버 {of}대 가운데 {known}대에서만 쟀습니다. 평균도 그 서버들의 것입니다.",
    "some-gpus": "GPU 사용률은 GPU 서버 {of}대 가운데 {known}대에서만 쟀습니다. 평균도 그 서버들의 것입니다.",
    "no-storage": "저장 공간을 잰 기록이 없습니다.",
    "too-few-days": "저장 공간이 차는 속도는 {least}일이 지나야 알 수 있습니다.",
    "no-disks": "디스크 하나하나의 상태는 알 수 없습니다. 서버에 측정 프로그램이나 관리 보드(BMC)의 계정이 있어야 합니다.",
    "disks-later": "디스크가 고장 나거나 바뀐 일은 {since}부터 알 수 있습니다.",
    "hidden-disks": "서버 {count}대에는 RAID 컨트롤러 뒤에 있어서 볼 수 없는 디스크가 있습니다. 그 디스크는 이 리포트에 없습니다: {names}",
    "no-watts": "전력을 잰 기록이 없습니다. 서버의 관리 보드(BMC)나 전력계가 있어야 잴 수 있습니다.",
    "only-gpus": "서버 전체의 전력을 알 수 없어서 GPU의 전력만 더했습니다. 실제로는 더 많이 씁니다.",
    "some-meters": "전력을 재는 서버는 {of}대 가운데 {known}대뿐입니다. 실제로는 더 많이 씁니다.",
    "some-meters-gpus": "전력을 재는 서버는 {of}대 가운데 {known}대뿐이라서, 모든 GPU가 쓴 전력이 그보다 많은 시간에는 대신 GPU의 전력을 더했습니다. 실제로는 더 많이 씁니다.",
    "meters-later": "서버의 전력을 모두 재지 못한 달에는, 모든 GPU가 쓴 전력이 더 많은 시간에 대신 GPU의 전력을 더했습니다. 그달에는 실제로 더 많이 썼습니다.",
    "some-hours": "{of}시간 가운데 {known}시간만 전력을 쟀습니다. 재지 못한 시간은 더하지 않았습니다.",
    "no-parts": "팬, 전원 장치, 메모리 같은 부품의 상태를 알 수 없습니다. 서버의 관리 보드(BMC)의 계정이 있어야 합니다.",
    "devices-later": "스위치와 전원 장치의 기록은 {since}부터 있습니다.",
    "services-later": "서비스와 정기 작업의 기록은 {since}부터 있습니다.",
    "long-ago": "디스크와 부품의 상태는 지금 것만 알 수 있어서, 오래전 기간의 리포트에는 적지 않습니다.",
    "as-of-today": "장비 목록은 리포트를 만든 날의 것입니다.",
    "no-sizes": "서버의 CPU 코어 수나 메모리 크기를 알 수 없습니다.",
    "some-sizes": "CPU 코어와 메모리의 합은 서버 {of}대 가운데 크기를 아는 {known}대의 것입니다.",
}


def why_missing(report: dict[str, Any], say: Callable[[str], str], which: str = "whole") -> list[str]:
    """Each reason once: two chapters can lack something for the same one. which: one of SHEETS, or the whole report."""
    about = {
        "devices": lambda row: row["chapter"] in {"equipment", "hardware", "devices"} or row["code"] in {"no-disks", "hidden-disks"},
        "usage": lambda row: row["chapter"] in {"use", "jobs", "storage"} and row["code"] not in {"no-disks", "hidden-disks", "disks-later"},
    }.get(which, lambda row: True)
    rows = [say(MISSING_WORDS[row["code"]].format(**{name: say(value) if isinstance(value, str) else value for name, value in row.items()})) for row in report["missing"] if about(row)]
    return list(dict.fromkeys(rows))


def glance_name(name: str, words: str, report: dict[str, Any]) -> str:
    """The power of the graphics cards alone is not the one of the cluster."""
    return {"kwh": "GPU 전력량 (kWh)", "money": "GPU 전기 요금 (원)"}.get(name, words) if report["power"]["from"] == "gpu" else words


def glance_kind(name: str) -> str:
    if name in {"trouble_seconds", "storage_growth"}:
        return "number"
    return "percent" if dict(GLANCE_WORDS)[name].endswith("(%)") else "whole"
PAGE_LOG = Path(__file__).resolve().parents[1] / "logs.js"


def numbered(model: str, serial: str) -> str:
    """A part, so that nobody takes it for another one."""
    return f"{model} ({serial})" if model and serial else model or serial


@lru_cache(maxsize=1)
def names_of_actions() -> dict[str, str]:
    """What the codes of the change log are called. The page has the list, see AUDIT_NAMES in logs.js."""
    source = PAGE_LOG.read_text(encoding="utf-8").partition("const AUDIT_NAMES = {")[2].partition("\n};")[0]
    return {action: f"{word}|{more}" if more else word for action, word, more in re.findall(r'"([\w.]+)": t\("([^"]+)"(?:, "(\w+)")?\)', source)}


# The other kinds of reports are made of the same tables. Each has only its own, and says only what could not be known of these.
SHEETS = {
    "devices": frozenset({"장비", "모델별 합", "스위치와 전원 장치", "모델별 디스크", "확인할 디스크", "SSD 수명", "RAID와 ZFS 검사", "부품 상태", "펌웨어"}),
    "usage": frozenset({"늘릴 때가 되었나", "날짜별 사용률", "바쁜 시간 CPU", "바쁜 시간 GPU", "서버별 사용률", "사용자별 작업", "계정별 작업", "파티션별 작업", "날짜별 작업", "저장 공간", "날짜별 저장 공간"}),
}


# Columns that only stand there when one of the rows has something in them.
OF_SOME, OF_SLURM = re.compile("Slurm|작업에 준|GPU|BIOS|BMC|계획된 작업|알림 기준"), re.compile("Slurm|작업에 준|점검")


HANDLED_WORDS = (("told", "처음 알린 시각", "time"), ("taken", "맡은 시각", "time"), ("by", "맡은 사람", "text"), ("cause", "원인", "text"), ("done", "한 일", "text"), ("prevent", "다시 생기지 않게 할 일", "text"))
PLANNED_IN = {"plan": "점검 일정", "pause": "알림 멈춤", "slurm": "Slurm"}


def sheets_of(report: dict[str, Any], reader: str, which: str = "whole") -> list[Sheet]:
    """A sheet for every table that has something in it. which: one of SHEETS, or the whole report."""
    say = lambda text: language.say(text, reader)
    hours = lambda seconds: None if seconds is None else round(seconds / 3600, 2)
    tera = lambda size: None if size is None else round(size / TERABYTE, 2)
    found: list[Sheet] = []
    only, unknown = SHEETS.get(which), "알 수 없었던 것"

    def sheet(title: str, columns: list[tuple[str, str]], rows: Iterable[list[Any]], sparse: bool = False) -> None:
        """sparse: no two rows have the same, so every column that is empty is left out."""
        rows = [[say(value) if isinstance(value, str) else value for value in row] for row in rows]
        if rows and (only is None or title in only or title == unknown):
            # Not every cluster has Slurm, graphics cards or board managements.
            empty = {
                place for place, (heading, _) in enumerate(columns)
                if OF_SLURM.search(heading) and not report["slurm"] or (sparse or OF_SOME.search(heading)) and all(row[place] in (None, "") for row in rows)
            }
            keep = lambda line: [value for place, value in enumerate(line) if place not in empty]
            found.append(Sheet(say(title), keep([(say(heading), kind) for heading, kind in columns]), list(map(keep, rows))))

    kind = lambda name: KINDS_OF_SERVERS.get(name, "")
    scaled = {"trouble_seconds": hours, "storage_growth": tera}
    glanced = report["glance"]
    sheet("요약", [("항목", "text"), ("이 기간", "number"), ("앞 기간", "number"), ("차이", "number")], [
        [glance_name(name, words, report), *(scaled.get(name, lambda value: value)(glanced[name][key]) for key in ("value", "before")), None] for name, words in GLANCE_WORDS if glanced[name]["value"] is not None
    ])
    if found:
        found[0].kinds = [glance_kind(name) for name, _ in GLANCE_WORDS if glanced[name]["value"] is not None]
    for row in found[-1].rows if found else []:
        if row[2] is not None:
            row[3] = round(row[1] - row[2], 2)
    sheet("달마다", [("달", "text"), ("가동률 (%)", "percent"), ("장애 건수", "whole"), ("평균 CPU 사용률 (%)", "percent"), ("평균 GPU 사용률 (%)", "percent"), ("끝난 작업", "whole"), ("CPU 시간", "number"), ("GPU 시간", "number"), (glance_name("kwh", "전력량 (kWh)", report), "number"), ("저장 공간 사용률 (%)", "percent"), ("교체한 디스크", "whole"), ("비고", "text")], [
        [row["month"], *(row[name] for name in ("availability", "troubles", "cpu", "gpu", "jobs", "cpu_hours", "gpu_hours", "kwh", "storage", "replaced")), "일부만 기록됨" if row["part"] else None] for row in (report["months"] or {"rows": []})["rows"]
    ], sparse=True)
    sheet("권고", [("언제", "text"), ("할 일", "text"), ("이유", "text")], [[URGENT_WORDS[row["urgent"]], row["what"], row["why"]] for row in report["advice"]])
    sheet(unknown, [("이유", "text")], [[text] for text in why_missing(report, say, which)])
    there = report["availability"]
    room = report["capacity"]
    sheet("늘릴 때가 되었나", [("항목", "text"), ("판단", "text"), ("근거", "text"), ("설명", "text")], [
        *(["사기 전에 먼저 해 볼 것", None, None, text] for text in room["first"]), *([row["thing"], capacity.WORDS[row["word"]], ", ".join(map(say, row["numbers"])), row["why"]] for row in room["rows"]), *([None, None, None, text] for text in room["notes"]),
    ])
    sheet("서버별 가동률", [("서버", "text"), ("종류", "text"), ("가동률 (%)", "percent"), ("서버가 켜진 시간 (%)", "percent"), ("Slurm이 쓸 수 있던 시간 (%)", "percent"), ("멈춘 횟수", "whole"), ("꺼진 시간 (분)", "whole"), ("Slurm에서 꺼짐 (분)", "whole"), ("점검 상태 (분)", "whole"), ("계획된 작업 (분)", "whole"), ("가장 길게 멈춤 (분)", "whole")], [
        [row["server"], kind(row["kind"]), row["share"], row["on"], row["usable"], row["times"], row["off_minutes"], row["down_minutes"], row["drained_minutes"], row["planned_minutes"] or None, row["longest_minutes"]] for row in there["servers"]
    ])
    sheet("날짜별 가동률", [("서버", "text"), *((day, "percent") for day in there["days"])], [[row["server"], *row["days"]] for row in there["servers"]])
    latest = any(row.get("latest") for row in report["troubles"]["rows"])  # D-aquila was off when it ended.
    told = [(name, heading, form) for name, heading, form in HANDLED_WORDS if any(row.get(name) for row in report["troubles"]["rows"])]
    sheet("장애 목록", [("시작", "time"), ("끝", "time"), *([("늦어도 이 시각에는 끝남", "time")] if latest else []), ("이 기간 안의 길이 (시간)", "number"), ("서버", "text"), ("종류", "text"), ("내용", "text"), ("자세히", "text"), ("Slurm에 적힌 이유", "text"), *((heading, form) for _, heading, form in told)], [
        [row["since"], row["ended"], *([row.get("latest")] if latest else []), hours(row["seconds"]), row["server"].removeprefix(gear.PREFIX), alerts.PROBLEMS.get(row["kind"], row["kind"]), row["title"], row["detail"], row["reason"], *(row.get(name) or None for name, _, _ in told)] for row in report["troubles"]["rows"]
    ])
    sheet("계획된 작업", [("서버", "text"), ("시작", "time"), ("끝", "time"), ("무슨 작업", "text"), ("누가", "text"), ("어디에 적힌 것", "text")], [
        [", ".join(name.removeprefix(gear.PREFIX) for name in row["servers"]) or "모든 서버와 장비", row["since"], row["ended"], row["reason"], row["by"], PLANNED_IN[row["from"]]] for row in report["troubles"]["planned"]
    ])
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
    for key, title, heading in (("users", "사용자별 작업", "사용자"), ("accounts", "계정별 작업", "계정"), ("partitions", "파티션별 작업", "파티션")):
        rows = [[row["name"], *(row[name] for name in ("number", "done", "failed", "timeout", "memory", "cancelled", "node_hours", "cpu_hours", "gpu_hours")), None if row["wait"] is None else round(row["wait"] / 60, 1)] for row in jobs.get(key) or []]
        if rows and (only is None or title in only):  # Names that people chose stay as they are.
            found.append(Sheet(say(title), [(say(words), form) for words, form in [(heading, "text"), *counted]], rows))
    sheet("날짜별 작업", [("날짜", "date"), ("끝난 작업", "whole"), ("CPU 시간", "number"), ("GPU 시간", "number")], [[row["day"], row["number"], row["cpu_hours"], row["gpu_hours"]] for row in jobs.get("days") or [] if row["number"] is not None])
    apart = any(row["limit"] != report["storage"]["limit"] for row in report["storage"]["places"])  # Some have a limit of their own.
    sheet("저장 공간", [("위치", "text"), ("전체 (TB)", "number"), ("처음 (TB)", "number"), ("끝 (TB)", "number"), ("끝 (%)", "percent"), ("늘어난 양 (TB)", "number"), ("하루에 (TB)", "number"), ("이 속도로 가득 차는 날", "date"), ("마지막으로 잰 날", "date"), ("알림 기준", "text")], [
        [row["place"], tera(row["total"]), tera(row["begin"]), tera(row["end"]), row["percent"], tera(row["growth"]), tera(row["per_day"]), row["full_day"], row["last_day"], (f"{row['limit']}%" if row["limit"] else "알리지 않음") if apart else None] for row in report["storage"]["places"]
    ])
    sheet("날짜별 저장 공간", [("날짜", "date"), ("위치", "text"), ("사용률 (%)", "percent")], [[day["day"], row["place"], day["percent"]] for row in report["storage"]["places"] for day in row["days"]])
    sheet("디스크 기록", [("시각", "time"), ("장비", "text"), ("슬롯", "whole"), ("무슨 일", "text"), ("모델", "text"), ("일련번호", "text"), ("이전 일련번호", "text"), ("이유", "text")], [
        [row["time"], row["name"], row["slot"], DISK_WORDS.get(row["what"], row["what"]), row["model"], row["serial"], row["before"], row["why"]] for row in report["storage"]["events"]
    ])
    sheet("확인할 디스크", [("장비", "text"), ("슬롯", "whole"), ("상태", "text"), ("이유", "text"), ("모델", "text"), ("일련번호", "text")], [
        [row["name"], row["slot"], DISK_WORDS.get(row["state"], row["state"]), row["why"], row["model"], row["serial"]] for row in report["storage"]["disks"]["rows"]
    ])
    sheet("SSD 수명", [("장비", "text"), ("슬롯", "text"), ("쓴 수명 (%)", "whole"), ("모델", "text"), ("크기 (TB)", "number"), ("일련번호", "text")], [
        [row["name"], f"{row['slot']}", row["worn"], row["model"], None if row["size"] is None else round(row["size"] / 1000**4, 2), row["serial"]] for part in ("worn", "worn_unknown") for row in report["storage"]["disks"][part]
    ])
    sheet("RAID와 ZFS 검사", [("서버", "text"), ("디스크 그룹", "text"), ("마지막 검사", "time"), ("상태", "text"), ("고치지 못한 오류", "whole")], [
        [row["server"], row["name"], row["last"], POOL_WORDS[row["state"]], row["damaged"]] for row in report["storage"]["pools"]
    ])
    energy = report["power"]
    # An hour is the smallest piece here. What a server needed for a moment is in the sheet of the servers.
    sheet("날짜별 전력", [("날짜", "date"), (glance_name("kwh", "전력량 (kWh)", report), "number"), ("평균 (W)", "whole"), ("한 시간 평균의 최고 (W)", "whole"), ("잰 시간", "whole")], [[row["day"], row["kwh"], row["mean"], row["peak"], row["hours"]] for row in energy["days"] if row["hours"]])
    sheet("서버별 전력과 온도", [("서버", "text"), ("전력량 (kWh)", "number"), ("평균 (W)", "whole"), ("최고 (W)", "whole"), ("GPU 최고 (°C)", "whole"), ("CPU 최고 (°C)", "whole"), ("흡기 최고 (°C)", "whole"), (f"GPU가 {energy['heat']['limit']}°C를 넘은 시간 수", "whole")], [
        [row["server"], row["kwh"], row["mean"], row["peak"], row["gpu_heat"], row["cpu_heat"], row["air"], row["hot_hours"]] for row in energy["servers"]
    ])
    named = lambda name: gear.KINDS.get(name, "")
    sheet("스위치와 전원 장치", [
        ("이름", "text"), ("종류", "text"), ("랙과 자리", "text"), ("제조사", "text"), ("모델", "text"), ("서비스 태그", "text"), ("일련번호", "text"), ("펌웨어", "text"), ("보증 끝", "date"), ("응답한 시간 (%)", "percent"), ("응답이 없던 시간 (분)", "whole"), ("계획된 작업 (분)", "whole"),
        ("장애", "whole"), ("끊긴 연결", "whole"), ("다시 시작한 횟수", "whole"), ("평균 부하 (%)", "percent"), ("최고 부하 (%)", "percent"), ("가장 많이 쓴 곳", "text"), ("평균 (W)", "whole"), ("최고 (W)", "whole"), ("전력량 (kWh)", "number"),
        ("정전 횟수", "whole"), ("배터리로 버틴 시간 (분)", "number"), ("배터리 최저 (%)", "whole"), ("배터리 최고 온도 (°C)", "whole"), ("쓰는 포트", "whole"), ("전체 포트", "whole"), ("지금 상태", "text"), ("이유", "text"),
    ], [
        [row["label"], named(row["kind"]), row["place"], row["maker"], row["model"], row["tag"], row["serial"], row["firmware"], row["until"] or None, row["share"], row["silent_minutes"], row["planned_minutes"] or None, row["troubles"],
         row["links"] if row["sockets"] else None, row["restarts"], row["load"], row["load_max"], row["load_at"], row["watts"], row["watts_max"], row["kwh"], row["cuts"] if row["kind"] == gear.UPS else None, round(row["cut_seconds"] / 60, 1) if row["kind"] == gear.UPS else None,
         row["charge"], row["heat"], row["used"], row["sockets"], DEVICE_WORDS.get(row["level"] or "", ""), ", ".join(map(say, [*row["wrong"], *row["noted"]]))] for row in report["devices"]["rows"]
    ], sparse=True)
    sheet("정전 기록", [("시작", "time"), ("끝", "time"), ("길이 (분)", "number"), ("UPS", "text")], [[row["since"], row["ended"], round(row["seconds"] / 60, 1), ", ".join(row["labels"])] for row in report["devices"]["cuts"]])
    sheet("서비스", [
        ("이름", "text"), ("응답한 시간 (%)", "percent"), ("답하지 않은 시간 (분)", "whole"), ("답하지 않은 횟수", "whole"), ("가장 오래 답하지 않은 시간 (분)", "whole"), ("평균 응답 속도 (ms)", "number"), ("인증서가 끝나는 날", "date"), ("지금 상태", "text"),
    ], [[row["label"], row["share"], row["silent_minutes"], row["times"], None if row["longest"] is None else round(row["longest"] / 60), row["ms"], row["until"], SERVICE_WORDS.get(row["state"] or "", "")] for row in report["services"]["services"]])
    sheet("정기 작업", [("이름", "text"), ("끝났다는 신호", "whole"), ("그중 실패", "whole"), ("늦은 횟수", "whole"), ("마지막 신호", "time"), ("지금 상태", "text")], [
        [row["label"], row["came"], row["failed"], row["late"], row["last"], SERVICE_WORDS.get(row["state"] or "", "")] for row in report["services"]["tasks"]
    ])
    hardware = report["hardware"]
    sheet("부품 상태", [("서버", "text"), ("부품", "text"), ("상태", "text"), ("이유", "text")], [[row["server"], row["name"], LEVEL_WORDS.get(row["level"], ""), row["why"]] for row in [*(hardware["health"] or []), *(hardware["noted"] or [])]])
    sheet("하드웨어 기록", [("시각", "time"), ("서버", "text"), ("정도", "text"), ("내용", "text")], [[row["time"], row["server"], LEVEL_WORDS.get(row["level"], ""), row["text"]] for row in hardware["events"] or []])
    sheet("펌웨어", [("서버", "text"), ("이름", "text"), ("버전", "text")], [[row["server"], part.get("name"), part.get("version")] for row in hardware["inventory"] or [] for part in row.get("firmware") or []])
    sheet("장비", [("이름", "text"), ("종류", "text"), ("랙과 자리", "text"), ("제조사", "text"), ("모델", "text"), ("서비스 태그", "text"), ("일련번호", "text"), ("보증 끝", "date"), ("CPU 코어", "whole"), ("메모리 (GB)", "whole"), ("GPU 수", "whole"), ("GPU 모델", "text"), ("운영체제", "text"), ("커널", "text"), ("GPU 드라이버", "text"), ("Slurm", "text"), ("BIOS", "text"), ("BMC", "text")], [
        [row["label"], kind(row["kind"]), row["place"], row["vendor"], row["model"], row["tag"], row["serial"], row["until"] or None, row["cores"], row["memory_gb"], row["gpus"] or None, row["gpu_model"], *(row[key] for key in ("os", "kernel", "nvidia_driver", "slurm", "bios", "bmc"))] for row in report["equipment"]["servers"]
    ] + [[row["label"], "", "", "", "", row["tag"], "", row["until"] or None, *[None] * 10] for row in report["equipment"]["others"]])
    sheet("모델별 합", [("종류", "text"), ("제조사", "text"), ("모델", "text"), ("대수", "whole"), ("CPU 코어", "whole"), ("메모리 (GB)", "whole"), ("GPU 수", "whole"), ("GPU 모델", "text")], [
        ["디스크 상자" if row["box"] else "서버", row["vendor"], row["model"], row["number"], row["cores"], row["memory_gb"], row["gpus"] or None, row["gpu_model"]] for row in report["equipment"]["models"]
    ] + [[named(row["kind"]), row["maker"], row["model"], row["number"], None, None, None, ""] for row in gear_days.models_of(report["devices"]["rows"])])
    sheet("모델별 디스크", [("모델", "text"), ("크기 (TB)", "number"), ("개수", "whole"), ("고장", "whole"), ("이상 징후", "whole"), ("있는 곳", "text")], [
        [row["model"], None if row["size"] is None else round(row["size"] / 1000**4, 2), row["number"], row["failed"], row["warn"], ", ".join(row["places"])] for row in report["equipment"]["disks"]
    ])
    changed = report["changes"]
    sheet("서버의 변화", [("시각", "time"), ("서버", "text"), ("무엇이", "text"), ("바뀌기 전", "text"), ("바뀐 뒤", "text")], sorted(
        [[row["time"], row["server"], "새 서버", "", ""] for row in changed["new"]] + [[row["time"], row["server"], "사라진 서버", "", ""] for row in changed["gone"]]
        + [[row["time"], row["server"], CHANGED_WORDS.get(row["what"], row["what"]), row["before"], row["after"]] for row in changed["versions"]]
        + [[row["time"], row["server"], f"{EXCHANGED_WORDS.get(row['kind'], '부품')} 교체: {row['name']}", numbered(row["before_model"], row["before"]), numbered(row["model"], row["serial"])] for row in changed.get("parts", ())], key=lambda row: row[0]))
    sheet("D-aquila 설정 변경", [("시각", "time"), ("사용자", "text"), ("바꾼 것", "text"), ("결과", "text")], [
        [row["time"], {"system": "D-aquila", "(unknown)": "모르는 이름"}.get(row["user"], row["user"]), language.of_page(names_of_actions().get(row["action"], row["action"]), reader), STATUS_WORDS.get(row["status"], "실패")] for row in changed["rows"]
    ])
    return found


def excel(report: dict[str, Any], reader: str, zone: tzinfo | None, which: str = "whole") -> bytes:
    """which: one of SHEETS, or the whole report. A file without any table would not open, so it says that there is nothing."""
    nothing = "아직 표로 만들 것이 없습니다."
    return workbook(sheets_of(report, reader, which) or [Sheet("D-aquila", [(language.say(nothing, reader), "text")], [])], zone)


# ---------------------------------------------------------------------------
# The mail on the first day of the month
# ---------------------------------------------------------------------------


def last_month(today: date) -> tuple[date, date]:
    end = today.replace(day=1) - timedelta(days=1)
    return end.replace(day=1), end


def file_name(begin: date, end: date, which: str = "whole") -> str:
    whole_month = begin.day == 1 and (end + timedelta(days=1)).day == 1 and (end - begin).days < 31
    whole_year = (begin, end) == (date(end.year, 1, 1), date(end.year, 12, 31))
    name = "D-aquila-report" if which == "whole" else f"D-aquila-{which}"
    return f"{name}-{end}" if which == "devices" else f"{name}-{begin:%Y-%m}" if whole_month else f"{name}-{end.year}" if whole_year else f"{name}-{begin}-{end}"


def short_form(report: dict[str, Any], note: dict[str, Any] | None, place: str, reader: str) -> tuple[str, str]:
    """The subject and the text of the mail: the most important numbers, what to do, and the opinion of the engineer."""
    say = lambda text: language.say(text, reader)
    begin, end, numbers = report["range"]["begin"], report["range"]["end"], report["glance"]
    first = {"good": "급히 할 일은 없습니다.", "warn": "살펴볼 것이 있습니다.", "bad": "바로 확인할 것이 있습니다."}.get(numbers["light"], "이 기간의 기록이 없습니다." if numbers["availability"]["value"] is None else "기록이 적어서 이 기간이 어땠는지 판단하지 않습니다.")
    lines = [say(f"{place}의 {begin}부터 {end}까지의 리포트입니다."), say(first), ""]
    shown = {"availability", "troubles", "cpu", "gpu", "jobs", "kwh", "storage_percent", "disks_failed"}
    for name, words in GLANCE_WORDS:
        value, old = numbers[name]["value"], numbers[name]["before"]
        if name in shown and value is not None:
            lines.append(f"- {say(glance_name(name, words, report))}: {value:,}" + (f" ({say('앞 기간')} {old:,})" if old is not None else ""))
    unknown = why_missing(report, say)
    if unknown:
        lines += ["", say("알 수 없었던 것"), *(f"- {text}" for text in unknown)]
    if report["advice"]:
        lines += ["", say("할 일")]
        for row in report["advice"][:8]:
            lines += [f"- [{say(URGENT_WORDS[row['urgent']])}] {say(row['what'])}", f"  {say(row['why'])}"]
    if note:
        lines += ["", say("담당자 의견"), note["text"]]
    lines += ["", say("자세한 표는 첨부한 Excel 파일에 있습니다. 인쇄할 리포트는 D-aquila의 리포트 화면에서 엽니다.")]
    return say(f"{place} 리포트 {begin} ~ {end}"), "\n".join(lines)

