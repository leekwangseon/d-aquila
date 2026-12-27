"""Planned work: at which times somebody works on which servers, once or again and again.

A plan silences nothing by itself. While it goes on it makes an ordinary pause (care.py), and everything that knows pauses goes on working. That
pause is reckoned anew in each round from the plan and the clock and stands in no file, so a clock that jumps leaves none behind.
A plan is written down as people read it from the clock on the wall of the server: "at two in the morning" stays that when summer time begins.
"""

from __future__ import annotations

import json
import math
import re
import secrets
import sqlite3
from collections.abc import Callable, Iterable, Iterator
from datetime import date, datetime, timedelta, tzinfo
from typing import Any, NamedTuple

from backend import care, ledger


Row = dict[str, Any]

WAIT = 900  # Seconds after the end in which the servers may still be starting. What is wrong then is told.
MOST = 50
MOST_SERVERS = 2000
LONGEST_NAME = 60
LAST = 5  # Of the weekdays of a month: the last one, which can be the fourth or the fifth.
REPEATS = ("", "week", "month")
# Nobody watches while a plan goes on, so none may last for long, and one that comes back asks for itself after a year.
LONGEST_ONCE, LONGEST_AGAIN, LONGEST_WEEK = timedelta(days=7), timedelta(days=1), timedelta(days=3)
YEAR = 366
LATE = 900  # Whoever fills in the form for "now" needs a few minutes.
KEPT_AFTER = 30  # Days for which one that is over stays in the settings.
MOMENT = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d")


class Time(NamedTuple):
    key: str
    begin: float
    end: float


def _moment(text: Any) -> datetime | None:
    try:
        return datetime.fromisoformat(text) if isinstance(text, str) and MOMENT.fullmatch(text) else None
    except ValueError:
        return None


def _day(text: Any) -> date | None:
    try:
        return date.fromisoformat(text) if isinstance(text, str) and len(text) == 10 else None
    except ValueError:
        return None


def _trouble(row: Row) -> str:
    """What is wrong with the times of a plan, "" when nothing is."""
    begin, end = _moment(row["begin"]), _moment(row["end"])
    if not begin or not end:
        return "날짜와 시각을 적으세요."
    if end <= begin:
        return "끝나는 시각이 시작 시각보다 늦어야 합니다."
    if not row["repeat"]:
        return "" if end - begin <= LONGEST_ONCE else "점검 하나는 7일까지 잡을 수 있습니다. 더 길면 나누어 적으세요."
    if not row["days"] or row["repeat"] == "month" and not (len(row["days"]) == 1 and 1 <= row["nth"] <= LAST):
        return "요일을 고르세요."
    if end - begin > LONGEST_AGAIN:
        return "되풀이하는 점검은 한 번에 24시간까지 잡을 수 있습니다."
    if row["repeat"] == "week" and (end - begin) * len(row["days"]) > LONGEST_WEEK:
        return "매주 하는 점검은 한 주에 모두 72시간까지 잡을 수 있습니다. 그동안에는 장애를 알리지 않기 때문입니다."
    return ""


def _checked(row: Any) -> Row | None:
    if not isinstance(row, dict) or not all(isinstance(row.get(key), str) and row[key] for key in ("id", "name")) or row.get("repeat") not in REPEATS:
        return None
    servers, days, nth, over = row.get("servers"), row.get("days") or [], row.get("nth") or 0, row.get("over")
    if not isinstance(servers, list) or not all(isinstance(name, str) and name.strip() for name in servers):
        return None  # An empty list is everything. Nobody knows whether that was meant.
    if not isinstance(days, list) or not all(type(day) is int and 0 <= day <= 6 for day in days) or type(nth) is not int:
        return None
    kept = {**{key: row[key] for key in ("id", "name", "repeat")}, "servers": servers, "days": days, "nth": nth, "begin": row.get("begin"), "end": row.get("end")}
    if _trouble(kept) or kept["repeat"] and not _day(row.get("last")):
        return None
    over = {key: when for key, when in over.items() if type(when) in (int, float) and math.isfinite(when)} if isinstance(over, dict) else {}
    return {**kept, "last": row["last"] if kept["repeat"] else "", "by": row["by"] if isinstance(row.get("by"), str) else "", "over": over}


def checked(rows: Any) -> list[Row]:
    """The plans out of the settings. Somebody may have written into the file, and a plan that nobody can read silences nothing."""
    return [row for row in map(_checked, rows if isinstance(rows, list) else []) if row]


def _on(row: Row, day: date) -> bool:
    if not row["repeat"]:
        return True
    if day.weekday() not in row["days"]:
        return False
    if row["repeat"] == "week":
        return True
    return (day + timedelta(days=7)).month != day.month if row["nth"] == LAST else (day.day - 1) // 7 + 1 == row["nth"]


def _all_times(row: Row, begin: float, end: float, zone: tzinfo | None) -> Iterator[Time]:
    """Also those that are left out. One of them ends as soon as it begins."""
    first, last = _moment(row["begin"]), _moment(row["end"])
    lasts = last - first
    if row["repeat"]:
        day = max(first.date(), datetime.fromtimestamp(begin, zone).date() - lasts - timedelta(days=1))
        final = min(_day(row["last"]), datetime.fromtimestamp(end, zone).date())
    else:
        day = final = first.date()
    while day <= final:
        if _on(row, day):
            starts = datetime.combine(day, first.time())
            time = Time(starts.isoformat(timespec="minutes"), starts.replace(tzinfo=zone).timestamp(), (starts + lasts).replace(tzinfo=zone).timestamp())
            if time.key in row["over"]:  # Left out, or ended early.
                time = time._replace(end=max(time.begin, min(time.end, row["over"][time.key])))
            if time.begin < end and time.end > begin:
                yield time
        day += timedelta(days=1)


def times(row: Row, begin: float, end: float, zone: tzinfo | None) -> Iterator[Time]:
    """When this plan goes on between these two moments, the first one first."""
    return (time for time in _all_times(row, begin, end, zone) if time.end > time.begin)


def _running(row: Row, now: float, zone: tzinfo | None) -> Time | None:
    """The time that goes on, or has ended so recently that the servers may still be starting."""
    found = [time for time in times(row, now - WAIT, now + 1, zone) if time.begin <= now < time.end + WAIT]
    return found[-1] if found else None


def pauses(rows: Any, now: float, zone: tzinfo | None) -> list[Row]:
    """The pauses that the plans make at this moment, as care.Pauses.follow() wants them."""
    return [
        {
            "id": f"{row['id']}-{time.key}", "server": (row["servers"] or [""])[0], "servers": row["servers"], "since": time.begin, "until": time.end + WAIT, "end": time.end,
            "by": row["by"], "why": row["name"], "plan": row["name"], "plan_id": row["id"],
        }
        for row in checked(rows) if (time := _running(row, now, zone))
    ]


def shown(rows: Any, now: float, zone: tzinfo | None) -> list[Row]:
    """The plans for the page, the next one first. Those that are over are not shown any more."""
    found = []
    for row in checked(rows):
        running, coming, left_out = _running(row, now, zone), None, None
        for time in _all_times(row, now, math.inf if not row["repeat"] else now + (YEAR + 1) * 86400, zone):
            if time.begin > now:
                if time.end > time.begin:
                    coming = time
                    break
                left_out = left_out or time
        if running or coming or left_out:
            found.append({
                **{key: row[key] for key in ("id", "name", "servers", "repeat", "days", "nth", "begin", "end", "last", "by")},
                "now": {**running._asdict(), "until": running.end + WAIT} if running else None, "next": coming and coming._asdict(), "left_out": left_out and left_out._asdict(),
            })
    return sorted(found, key=lambda row: (row["now"] or row["next"] or row["left_out"])["begin"])


def wanted(wish: Row, before: Row | None, by: str, now: float, zone: tzinfo | None) -> Row:
    """A new plan, or what becomes of one that is here (before). Raises ValueError with what to do."""
    today = datetime.fromtimestamp(now, zone).date()
    again = wish["repeat"] in ("week", "month")
    row = {
        "id": before["id"] if before else secrets.token_hex(6), "name": " ".join(wish["name"].split())[:LONGEST_NAME], "servers": wish["servers"], "repeat": wish["repeat"],
        "days": sorted(set(wish["days"])) if again else [], "nth": wish["nth"] if wish["repeat"] == "month" else 0, "begin": wish["begin"], "end": wish["end"],
        "last": (today + timedelta(days=YEAR - 1)).isoformat() if again else "", "by": by, "over": {},
    }
    if not row["name"]:
        raise ValueError("점검 이름을 적으세요.")
    if trouble := _trouble(row):
        raise ValueError(trouble)
    if _moment(row["begin"]).date() > today + timedelta(days=YEAR):
        raise ValueError("1년 안의 날짜를 고르세요.")
    if again:
        row["over"] = _still_over(row, before, now, zone)
        return row
    same = lambda *keys: bool(before) and all(row[key] == before[key] for key in keys)  # noqa: E731
    if same("begin", "end", "repeat"):
        row["over"] = before["over"]
    [begin, end] = [_moment(row[key]).replace(tzinfo=zone).timestamp() for key in ("begin", "end")]
    if end <= now or begin < now - LATE and not same("begin", "repeat"):
        raise ValueError("고른 시각이 이미 지났습니다. 지금부터 하는 점검이면 지금 시각을 적으세요.")
    return row


def _still_over(row: Row, before: Row | None, now: float, zone: tzinfo | None) -> dict[str, float]:
    """What was left out or ended early stays so when the plan is changed. A day has one of its times at most, so they are found by their day, also when the hour is another one now."""
    over: dict[str, float] = {}
    was = before["over"] if before and before["repeat"] else {}
    for key, end in _recent(was, now, zone).items():
        # Whoever changes the end of one that was ended early wants to go on with it.
        if (day := _day(key[:10])) and _on(row, day) and (not end or row["end"][11:] == before["end"][11:]):
            over[f"{day}{row['begin'][10:]}"] = end
    running = _running(before, now, zone) if before else None
    for time in times({**row, "over": over}, now, now + 1, zone):
        # Whoever makes a plan for every Monday on a Monday afternoon means the next one, when its hour has gone by. What goes on already goes on.
        if time.begin < now - LATE and not (running and running.key[:10] == time.key[:10]):
            over[time.key] = 0
    return over


def _recent(over: dict[str, float], now: float, zone: tzinfo | None) -> dict[str, float]:
    """Without the times that are past. One that is still to come may never get lost here, or it would be quiet in a night in which nobody works."""
    old = (datetime.fromtimestamp(now, zone).date() - LONGEST_ONCE - timedelta(days=1)).isoformat()
    return {key: end for key, end in over.items() if key >= old}


def ended(row: Row, now: float, zone: tzinfo | None) -> Row | None:
    """The time that goes on is over from now on, also when it comes back. None when there is none."""
    time = _running(row, now, zone)
    return left_out(row, time.key, now, zone, now) if time and now < time.end else None


def left_out(row: Row, key: str, now: float, zone: tzinfo | None, end: float | None = 0) -> Row:
    """This one time is left out. end: when it was ended instead. None: it is not left out after all."""
    over = {name: when for name, when in _recent(row["over"], now, zone).items() if name != key}
    return {**row, "over": over if end is None else {**over, key: end}}


def kept(rows: list[Row], now: float, zone: tzinfo | None) -> list[Row]:
    """Without those that have long been over."""
    old = datetime.fromtimestamp(now, zone).date() - timedelta(days=KEPT_AFTER)
    return [row for row in rows if (_day(row["last"]) if row["repeat"] else _moment(row["end"]).date()) >= old]


def renamed(rows: list[Row], names: dict[str, str]) -> list[Row]:
    return [{**row, "servers": [names.get(name, name) for name in row["servers"]]} for row in rows]


# --- what was planned, for the reports ------------------------------------------------------------

ABSENT = {"node.down", "node.drain", "server.down"}
AWAY = ABSENT | {"gear.down", "slurm.down"}  # Switches and power devices, and Slurm itself, can be away on purpose as well.

Spans = list[tuple[float, float]]


def _together(spans: Iterable[tuple[float, float]], gap: float = 0) -> Spans:
    """Those that touch each other, or nearly do, as one."""
    found: Spans = []
    for begin, end in sorted(spans):
        if found and begin <= found[-1][1] + gap:
            found[-1] = (found[-1][0], max(end, found[-1][1]))
        else:
            found.append((begin, end))
    return found


class Works:
    """When somebody worked on what. The availability, the list of troubles and the page ask here, so that they say the same. rows: see noted() and worked()."""

    def __init__(self, rows: list[Row]) -> None:
        self._rows = [(care.covers({"server": (row["servers"] or [""])[0], "servers": row["servers"]}), row) for row in rows]
        self._known: dict[str, tuple[Spans, Spans]] = {}

    def _of(self, server: str) -> tuple[Spans, Spans]:
        """The plans about this server ("" is what belongs to none), and all of its work. What follows each other is one work there: somebody needed longer, and paused the alarms once more."""
        if server not in self._known:
            mine = [row for covers, row in self._rows if covers(server)]
            self._known[server] = [(row["since"], row["until"]) for row in mine if row["name"]], _together(((row["since"], row["until"]) for row in mine), WAIT)
        return self._known[server]

    def wanted(self, server: str, since: float) -> Spans:
        """In which times it was meant to be away, when it went away then. It may need a while to start after the end.

        A plan says so by itself. Who only paused the alarms may have done that because something had failed already, so there it has to have begun in the work.
        """
        plans, works = self._of(server)
        return _together((begin, end + WAIT) for begin, end in [*(plan for plan in plans if since < plan[1]), *(work for work in works if work[0] - 60 <= since < work[1])])

    def is_wanted(self, server: str, since: float, ended: float | None) -> bool:
        """Whether all of an absence was meant to be."""
        return ended is not None and any(begin - 60 <= since and ended <= end for begin, end in self.wanted(server, since))

    def goes_on(self, server: str, moment: float) -> bool:
        """Whether somebody worked on it then, or had just come to the end."""
        return any(begin - 60 <= moment < end + WAIT for begin, end in self._of(server)[1])


def on_purpose(rows: list[Row], problems: list[Row], now: float) -> Callable[[str], bool]:
    """Tells for a server that is away now whether somebody planned that. rows: see worked()."""
    began: dict[str, float] = {}
    for row in problems:
        if row["kind"] in AWAY and row["server"]:
            name = care.one_name(row["server"])
            began[name] = min(began.get(name, now), row["since"])
    works = Works(rows)
    return lambda server: any(begin <= now < end for begin, end in works.wanted(server, began.get(care.one_name(server), now)))


def _as_kept(pause: Row) -> Row:
    return {
        "since": pause["since"], "until": pause.get("end", pause["until"]), "name": pause.get("plan") or "", "servers": pause.get("servers") or [pause["server"]] * bool(pause["server"]),
        "by": pause["by"], "why": "" if "plan" in pause else pause["why"],
    }


def worked(book: ledger.Ledger, pauses: list[Row], now: float) -> list[Row]:
    """The work of the last time, with what goes on now. pauses: those of this moment. The ledger hears only a minute later that one of them has begun, or has ended."""
    before = {row["id"]: {**row, "until": min(row["until"], now)} for row in noted(book, now - care.LONGEST, now)}
    return [*{**before, **{pause["id"]: _as_kept(pause) for pause in pauses}}.values()]


def note(book: ledger.Ledger, pauses: list[Row], now: float) -> None:
    """Keep every plan and every pause as it really was. One that somebody ended early ends then. now: by the same clock as the pauses."""
    fresh = {}
    for pause in pauses:
        row = _as_kept(pause)
        fresh[pause["id"]] = (row.pop("since"), row.pop("until"), json.dumps(row, ensure_ascii=False))
    there = {row[0]: row[1:] for row in book.read("SELECT id, since, until, data FROM works WHERE until > ?", (now,))}
    changed = {name: row for name, row in fresh.items() if there.get(name) != row and (name in there or row[1] > now)}
    gone = there.keys() - fresh.keys()
    if not changed and not gone:
        return

    def work(db: sqlite3.Connection) -> None:
        db.executemany("INSERT OR REPLACE INTO works VALUES (?, ?, ?, ?)", [(name, *row) for name, row in changed.items()])
        db.executemany("UPDATE works SET until = ? WHERE id = ?", [(now, name) for name in gone if there[name][0] < now])
        db.executemany("DELETE FROM works WHERE id = ?", [(name,) for name in gone if there[name][0] >= now])  # Written down while the clock was ahead.

    book.write(work)


def noted(book: ledger.Ledger, begin: float, end: float) -> list[Row]:
    rows = book.read("SELECT id, since, until, data FROM works WHERE until > ? AND since < ? ORDER BY since", (begin, end))
    return [{"id": name, "since": since, "until": until, **json.loads(data)} for name, since, until, data in rows]


def works_around(book: ledger.Ledger, begin: float, end: float) -> Works:
    """For what was away in this time. Its work may have begun long before, and may have been made longer after it."""
    return Works(noted(book, begin - care.LONGEST, end + care.LONGEST))
