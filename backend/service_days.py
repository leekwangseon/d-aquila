"""How the services and the tasks on the lists did over a longer time: for the graphs on the settings screen and for the reports.

Once a minute somebody looks at them for the ledger, like at the switches (gear_days.py). A day of a service is one small row: for how long it answered,
when it was away, and how fast it was, one number every five minutes.
"""

from __future__ import annotations

import json
import sqlite3
from collections import Counter
from collections.abc import Iterable, Mapping
from datetime import date
from typing import Any

from backend import ledger, tasks
from backend.gear_days import rounded, share_of
from backend.hardware import natural


Row = dict[str, Any]

STEP = 300
MOST_AWAY = 200  # In a day. One that comes and goes every minute needs no longer list.
# So long a point of a graph is, by the days that it shows.
STEPS = {1: STEP, 30: 7200, 365: 86400}
MOST_SHOWN = 20


def added(kept: Row, row: Row, minutes: float, now: float, start: float) -> Row:
    """The day of a service with one more look."""
    kept = {**kept, "label": row["name"], "kind": "service"}
    if row["state"] == "ok":
        speed, slot = list(kept.get("speed") or ()), int((now - start) // STEP)
        speed += [None] * (slot + 1 - len(speed))
        speed[slot] = rounded(row["ms"])
        return kept | {"ok": round(kept.get("ok", 0.0) + minutes, 2), "speed": speed}
    away = list(kept.get("away") or ())
    if away and now - away[-1][1] <= ledger.LONGEST_LOOK:
        away[-1] = [away[-1][0], round(now)]
    elif len(away) < MOST_AWAY:
        away.append([round(max(start, min(row["since"], now))), round(now)])
    return kept | {"silent": round(kept.get("silent", 0.0) + minutes, 2), "away": away}


class Days:
    """Adds one look after the other to the day that it belongs to."""

    def __init__(self, book: ledger.Ledger) -> None:
        self.book, self.last = book, 0.0

    def look(self, watched: list[Row], heard: Iterable[Row], news: Mapping[str, list[int]], now: float) -> None:
        """watched, heard: the services and the tasks as they are now. news: how often each task came since the last look, and how often it had failed."""
        rows = [row for row in watched if row["state"] != "new" and not row["lost"]]  # Of a lost one nobody knows whether it is there.
        heard = [row for row in heard if row["state"] != "new" or row["id"] in news]
        minutes = (now - self.last) / 60 if 0 < now - self.last <= ledger.LONGEST_LOOK else 0.0
        today = ledger.day_of(now, self.book.zone)
        self.last, day, start = now, today.isoformat(), ledger.start_of(today, self.book.zone)

        def work(db: sqlite3.Connection) -> None:
            before = {name: json.loads(data) for name, data in db.execute("SELECT name, data FROM services WHERE day = ?", (day,)).fetchall()}
            fresh = {row["id"]: added(before.get(row["id"]) or {}, row, minutes, now, start) for row in rows}
            for row in heard:
                if row["id"] in news or row["id"] not in before:  # A day without a signal is one as well. It says that somebody waited for it.
                    kept, (came, failed) = before.get(row["id"]) or {}, news.get(row["id"]) or (0, 0)
                    fresh[row["id"]] = {"label": row["name"], "kind": "task", "came": kept.get("came", 0) + came, "failed": kept.get("failed", 0) + failed}
            db.executemany("INSERT OR REPLACE INTO services VALUES (?, ?, ?)", [(day, name, json.dumps(data, ensure_ascii=False)) for name, data in fresh.items()])

        if rows or heard:
            self.book.write(work)


def days_of(book: ledger.Ledger, begin: date, end: date, name: str = "") -> dict[str, list[tuple[date, Row]]]:
    found: dict[str, list[tuple[date, Row]]] = {}
    question, values = "SELECT day, name, data FROM services WHERE day >= ? AND day <= ?", (begin.isoformat(), end.isoformat())
    for day, one, data in book.read(f"{question} AND name = ? ORDER BY day" if name else f"{question} ORDER BY day", (*values, name) if name else values):
        found.setdefault(one, []).append((date.fromisoformat(day), json.loads(data)))
    return found


def times_away(days: Iterable[tuple[date, Row]]) -> list[list[float]]:
    """When it was away. A night does not end at midnight."""
    found: list[list[float]] = []
    for _day, data in days:
        for begin, end in data.get("away") or ():
            if found and begin - found[-1][1] <= ledger.LONGEST_LOOK:
                found[-1][1] = end
            else:
                found.append([begin, end])
    return found


def share_in(days: Iterable[tuple[date, Row]]) -> float | None:
    days = list(days)
    return share_of(*(sum(data.get(key, 0.0) for _day, data in days) for key in ("ok", "silent")))


def history(book: ledger.Ledger, name: str, days: int, now: float) -> Row:
    """How fast a service answered in the last days, for a graph, and when it did not."""
    step = STEPS[days]
    start = int(now - days * 86400) // step * step
    found = days_of(book, ledger.day_of(start, book.zone), ledger.day_of(now, book.zone), name).get(name) or []
    count = int(now - start) // step + 1
    sums = [[0.0, 0] for _ in range(count)]
    for day, data in found:
        begin = ledger.start_of(day, book.zone)
        for slot, value in enumerate(data.get("speed") or ()):
            place = int(begin + slot * STEP - start) // step
            if value is not None and 0 <= place < count:
                sums[place][0] += value
                sums[place][1] += 1
    away = [[max(begin, start), end] for begin, end in times_away(found) if end >= start]
    return {
        "start": start, "step": step, "count": count, "series": {"ms": [rounded(total / number) if number else None for total, number in sums]},
        "away": away[-MOST_SHOWN:], "times": len(away), "share": share_in(found), "first": found[0][0].isoformat() if found else None,
    }


def chapter(book: ledger.Ledger, begin: date, end: date, watched: Iterable[Row], heard: Iterable[Row], troubles: Iterable[Row], now: float, of_now: bool) -> Row:
    """What the report has about them. watched, heard: as they are now. of_now: that belongs into this report. What was taken off the list has its days.
    What nobody looked at in that time has None and not 0, and stands only in a report that also tells how it is now."""
    past, late = days_of(book, begin, end), Counter(row["place"].removesuffix(" weak") for row in troubles if row["kind"] == tasks.LATE)
    here = {"service": {row["id"]: row for row in watched}, "task": {row["id"]: row for row in heard}}
    found: dict[str, list[Row]] = {"service": [], "task": []}
    for name in {*past, *here["service"], *here["task"]}:
        days = past.get(name) or []
        if not days and not of_now:
            continue
        kind = days[-1][1]["kind"] if days else "task" if name in here["task"] else "service"
        row = here[kind].get(name) or {}
        about = {"id": name, "label": row.get("name") or days[-1][1]["label"], "watched": bool(row), "state": row["state"] if row and of_now else None}
        if kind == "task":
            came, failed = (sum(data[key] for _day, data in days) if days else None for key in ("came", "failed"))
            found[kind].append({**about, "every": row.get("every"), "came": came, "failed": failed, "late": late[name] if days else None, "last": row.get("last") if of_now else None})
            continue
        away, speeds = times_away(days), [value for _day, data in days for value in data.get("speed") or () if value is not None]
        found[kind].append({
            **about, "share": share_in(days), "silent_minutes": round(sum(data.get("silent", 0.0) for _day, data in days)) if days else None, "times": len(away) if days else None,
            "longest": max((end - begin for begin, end in away), default=0) if days else None,
            "ms": rounded(sum(speeds) / len(speeds)) if speeds else None, "until": None, "days": None,
        })
        if of_now and row.get("until") and row["certificate"]:
            found[kind][-1].update(until=ledger.day_of(row["until"], book.zone).isoformat(), days=int((row["until"] - now) // 86400))
    return {kind: sorted(rows, key=lambda row: natural(row["label"])) for kind, rows in (("services", found["service"]), ("tasks", found["task"]))}
