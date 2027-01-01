"""What the reports tell of the switches, UPS and power units.

Once a minute somebody looks at them for the ledger, which keeps a row for every device and day. Whatever is said about a longer time comes out of these.
"""

from __future__ import annotations

import json
import sqlite3
from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from datetime import date
from typing import Any

from backend import care, gear, ledger
from backend.hardware import natural


Row = dict[str, Any]

MEANS = ("load", "watts")  # Of these a day keeps the sum, the minutes that it is from, and the highest.
ABOUT = ("label", "kind", "maker", "model", "serial", "firmware")
SILENT, REFUSED = "응답 없음", "계정을 거절함"


def numbers_of(row: Row) -> Row:
    """What one look has for the day. A power unit is as full as the fullest of its phases and banks."""
    fullest = max((load for load in row.get("loads") or () if load.get("percent") is not None), key=lambda load: load["percent"], default=None)
    ports = [port for port in row["ports"].values() if not port.get("management")]
    values = {
        "load": row.get("load") if row.get("load") is not None or not fullest else fullest["percent"], "watts": row.get("watts"), "charge": row.get("charge"), "heat": row.get("heat"),
        "at": fullest["name"] if fullest and row.get("load") is None else None, "used": sum(port["state"] == "up" for port in ports) if ports else None, "sockets": len(ports) or None,
    }
    return {key: value for key, value in values.items() if value is not None}


def added(kept: Row, row: Row, minutes: float, works: bool = False) -> Row:
    """The day with one more look. Of a device that does not take its account nobody knows how it is. works: somebody works on it, and it is away because of that."""
    kept = {**kept, **{key: row[key] for key in ABOUT if row.get(key)}}
    if row["reach"] == "silent":
        away = ledger.AT_WORK if works else "silent"
        kept[away] = round(kept.get(away, 0.0) + minutes, 2)
    if row["reach"] != "ok":
        return kept
    kept["ok"], found = round(kept.get("ok", 0.0) + minutes, 2), numbers_of(row)
    for key in MEANS:
        if key in found:
            total, known, most = kept.get(key) or (0.0, 0.0, None)
            if most is None or found[key] > most:
                most = found[key]
                if key == "load":
                    kept["at"] = found.get("at", "")
            kept[key] = [round(total + found[key] * minutes, 2), round(known + minutes, 2), most]
    for key, worse in (("charge", min), ("heat", max)):
        if key in found:
            kept[key] = worse(found[key], kept.get(key, found[key]))
    return kept | {key: found[key] for key in ("used", "sockets") if key in found}


class Days:
    """Adds one look after the other to the day that it belongs to."""

    def __init__(self, book: ledger.Ledger) -> None:
        self.book, self.last = book, 0.0

    def look(self, rows: Iterable[Row], now: float, on_purpose: Callable[[str], bool] = lambda _name: False) -> None:
        """on_purpose: tells for one that is away whether somebody planned that."""
        rows = [row for row in rows if row["reach"] in {"ok", "silent"}]
        minutes = (now - self.last) / 60 if 0 < now - self.last <= ledger.LONGEST_LOOK else 0.0
        self.last, day = now, ledger.day_of(now, self.book.zone).isoformat()

        def work(db: sqlite3.Connection) -> None:
            before = dict(db.execute("SELECT name, data FROM gear WHERE day = ?", (day,)).fetchall())
            for row in rows:
                kept = added(json.loads(before.get(row["id"]) or "{}"), row, minutes, on_purpose(row["id"]))
                db.execute("INSERT OR REPLACE INTO gear VALUES (?, ?, ?)", (day, row["id"], json.dumps(kept, ensure_ascii=False)))

        if rows:
            self.book.write(work)


def rename(book: ledger.Ledger, old: str, new: str) -> None:
    """Its days go with it. One that had the new name before keeps its own.

    So do its troubles, and what people wrote about them. The alarms know them by the new name from now on, and every one would be there twice.
    """
    was, called = old.removeprefix(gear.PREFIX), new.removeprefix(gear.PREFIX)

    def work(db: sqlite3.Connection) -> None:
        db.execute("UPDATE OR IGNORE gear SET name = ? WHERE name = ?", (new, old))
        ids = {}
        for kind, place, since in db.execute("SELECT kind, place, since FROM troubles WHERE server = ?", (old,)).fetchall():
            there = f"{called}{place.removeprefix(was)}"
            ids[care.trouble_id(kind, place, since)] = care.trouble_id(kind, there, since)
            for table in ("troubles", "latest", "stories"):
                db.execute(f"UPDATE OR REPLACE {table} SET place = ? WHERE kind = ? AND place = ? AND since = ?", (there, kind, place, since))
        db.execute("UPDATE troubles SET server = ? WHERE server = ?", (new, old))
        for name, text in db.execute("SELECT id, data FROM incidents").fetchall():
            data = json.loads(text)
            mine = [row for row in data["rows"] if row["server"] == old]
            for row in mine:
                row.update(server=new, place=f"{called}{row['place'].removeprefix(was)}")
            if mine:
                data["with"] = {ids.get(one, one): on for one, on in data["with"].items()}
                db.execute("UPDATE OR REPLACE incidents SET id = ?, data = ? WHERE id = ?", (ids.get(name, name), json.dumps(data, ensure_ascii=False), name))
        db.executemany("UPDATE OR REPLACE incident_facts SET id = ? WHERE id = ?", [(other, one) for one, other in ids.items()])

    book.write(work)


def together(book: ledger.Ledger, begin: date, end: date) -> dict[str, Row]:
    """All days of each device as one."""
    found: dict[str, Row] = {}
    for name, data in book.read("SELECT name, data FROM gear WHERE day >= ? AND day <= ? ORDER BY day", (begin.isoformat(), end.isoformat())):
        day = json.loads(data)
        whole = found.setdefault(name, {"ok": 0.0, "silent": 0.0, ledger.AT_WORK: 0.0, **{key: [0.0, 0.0, None] for key in MEANS}})
        whole.update({key: day[key] for key in (*ABOUT, "used", "sockets") if key in day})
        for key in ("ok", "silent", ledger.AT_WORK):
            whole[key] += day.get(key, 0.0)
        for key in MEANS:
            if key in day:
                total, known, most = day[key]
                if whole[key][2] is None or most > whole[key][2]:
                    whole[key][2] = most
                    if key == "load":
                        whole["at"] = day.get("at", "")
                whole[key][0] += total
                whole[key][1] += known
        for key, worse in (("charge", min), ("heat", max)):
            if key in day:
                whole[key] = worse(day[key], whole.get(key, day[key]))
    return found


def wrong_now(row: Row) -> list[str]:
    if row["reach"] in {"silent", "refused"}:
        return [SILENT if row["reach"] == "silent" else REFUSED]
    ports = [gear.of_a_port(port) for port in row["ports"].values() if port["level"] in gear.TROUBLES]
    return [gear.in_a_title(row["kind"], one) for one in row["parts"] if one["level"] in gear.TROUBLES] + ports


def noted_now(row: Row) -> list[str]:
    """What was not well from the beginning, see gear.never_fine(). Of a device that says nothing now nobody can tell it."""
    return [f"{one['name']}: 처음부터 정상이 아님" for one in gear.never_fine(row)] if row["reach"] == "ok" else []


def cuts_in(row: Row, first: float, last: float, now: float) -> list[Row]:
    """How often the power was gone in this time, and for how long. Also what was over so soon that nobody was told."""
    return [
        {"server": row["id"], "label": row["label"], "since": since, "ended": ended, "seconds": round(ledger.overlap(first, min(last, now), since, ended or now))}
        for since, ended in row.get("cuts") or () if since < last and (ended or now) > first
    ]


def blackouts(cuts: Iterable[Row], first: float, last: float, now: float) -> list[Row]:
    """When the power is gone, every UPS says so. That is one blackout."""
    found: list[Row] = []
    for cut in cuts:
        before = found[-1] if found else None
        if before and (before["ended"] is None or cut["since"] <= before["ended"] + 60):
            before["labels"] = sorted({*before["labels"], cut["label"]}, key=natural)
            before["ended"] = None if None in (before["ended"], cut["ended"]) else max(before["ended"], cut["ended"])
        else:
            found.append({"since": cut["since"], "ended": cut["ended"], "labels": [cut["label"]]})
    return [{**one, "seconds": round(ledger.overlap(first, min(last, now), one["since"], one["ended"] or now))} for one in found]


def chapter(book: ledger.Ledger, days: tuple[date, date], span: tuple[float, float], rows: Iterable[Row], troubles: Iterable[Row], warranty: Iterable[Row], now: float, of_now: bool) -> Row:
    """What the report has about them. rows: as they are now, see gear.Devices.rows(). of_now: that belongs into this report.

    Of a device that nobody watches any more there is what the days have.
    """
    here, past, dated = {row["id"]: row for row in rows}, together(book, *days), {row["name"]: row for row in warranty}
    told = Counter((row["server"], row["kind"] == gear.LINK_KIND) for row in troubles if gear.is_gear(row["server"]))
    cuts = sorted((cut for row in here.values() for cut in cuts_in(row, *span, now)), key=lambda cut: cut["since"])
    found = []
    for name in {*here, *past}:
        day, row, date_of = past.get(name) or {}, here.get(name) or {}, dated.get(name) or {}
        known, mine = {**{key: day.get(key) for key in ABOUT}, **{key: row[key] for key in ABOUT if row.get(key)}}, [cut for cut in cuts if cut["server"] == name]
        if known["kind"] == gear.OTHER and day.get("kind"):  # Right after the start nobody has asked it yet, but the days know what it is.
            known["kind"] = day["kind"]
        answered, silent = day.get("ok", 0.0), day.get("silent", 0.0)
        load, watts = (day.get(key) or (0.0, 0.0, None) for key in MEANS)
        found.append({
            "server": name, "label": known["label"] or name.removeprefix(gear.PREFIX), "kind": known["kind"] or gear.OTHER, "watched": bool(row), **{key: known[key] or "" for key in ("maker", "model", "serial", "firmware")},
            "place": row.get("rack") or "", "tag": date_of.get("tag") or "", "until": date_of.get("until") or "", "days": date_of.get("days"),
            "share": share_of(answered, silent), "silent_minutes": round(silent), "planned_minutes": round(day.get(ledger.AT_WORK, 0.0)), "restarts": sum(span[0] <= at < span[1] for at in row.get("restarts") or ()),
            "load": mean_of(load), "load_max": rounded(load[2]), "load_at": day.get("at") or "", "watts": mean_of(watts, 0), "watts_max": rounded(watts[2], 0), "kwh": rounded(watts[0] / 60_000) if watts[1] >= 1 else None,
            "charge": rounded(day.get("charge"), 0), "heat": rounded(day.get("heat"), 0), "used": day.get("used"), "sockets": day.get("sockets"),
            "cuts": len(mine), "cut_seconds": sum(cut["seconds"] for cut in mine), "troubles": told[name, False], "links": told[name, True],
            "level": state_of(row) if of_now and row else None, "wrong": wrong_now(row) if of_now and row else [], "noted": noted_now(row) if of_now and row else [],
            "old": [one["kind"] for one in row.get("parts") or () if of_now and one["kind"] == "battery" and one["level"] in gear.TROUBLES],
        })
    order = [gear.UPS, gear.ATS, gear.PDU, gear.SWITCH, gear.OTHER]
    return {"rows": sorted(found, key=lambda row: (order.index(row["kind"]) if row["kind"] in order else len(order), natural(row["label"]))), "cuts": blackouts(cuts, *span, now)}


def state_of(row: Row) -> str:
    """"note" only where the report says what it is about. A port that never was as fast as it could be is nothing for a report."""
    level = "ok" if row["level"] == "note" and not noted_now(row) else row["level"]
    return {"silent": "bad", "refused": "warn", "new": "unknown"}.get(row["reach"], level)


def rounded(value: float | None, digits: int = 1) -> float | None:
    return None if value is None else round(value, digits) if digits else round(value)


def mean_of(numbers: Any, digits: int = 1) -> float | None:
    """The mean of a day or more. Where there was only one look, the highest is all that is known."""
    total, known, most = numbers
    return rounded(total / known if known > 0 else most, digits)


def share_of(answered: float, silent: float) -> float | None:
    """How much of the time it answered, in percent. A minute of silence in a year is not a hundred."""
    if answered + silent < 1:
        return None
    value = round(100 * answered / (answered + silent), 2)
    return 99.99 if value == 100 and silent >= 0.5 else value


def models_of(rows: Iterable[Mapping[str, Any]]) -> list[Row]:
    """How many there are of each model."""
    found = Counter((row["kind"], row["maker"], row["model"]) for row in rows if row["watched"])
    return [{"kind": kind, "maker": maker, "model": model, "number": number} for (kind, maker, model), number in sorted(found.items(), key=lambda item: (item[0][0], -item[1], natural(f"{item[0][1]} {item[0][2]}")))]
