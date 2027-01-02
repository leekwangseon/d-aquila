"""The report about one trouble: what happened, what it did, what people did about it, and what they wrote down.

Most of it stands in the ledger already. What the logs, the graphs and Slurm say about that time is asked for when somebody
opens the report. Since they forget, it is kept when the trouble is over and whenever somebody saves the report. The words
for all of it are in incident.js.
"""

from __future__ import annotations

import json
import logging
import math
import re
import threading
import time
import zlib
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, tzinfo
from typing import Any

from backend import alerts, care, gear, kube, ledger, report, services, tasks
from backend.hardware import expand_hosts, natural


log = logging.getLogger("uvicorn.error")

DAY = 86400
# What people can fill in, and how long it may get.
TEXTS = {"title": 200, "writer": 100, "cause": 4000, "done": 4000, "prevent": 4000, "confirmed": 100}
LONGEST_LINE, MOST_LINES = 300, 100
MOST_ROWS, MOST_TOGETHER = 3000, 500
# Troubles that began so close to each other are one event, as long as nobody says otherwise. Of the ones a little further away people decide.
TOGETHER, NEAR = 300, 1800
# One cause, like a power failure, can bring all of these at once. A weak disk or a full storage of the same minute is mostly another matter:
# on its first day D-aquila finds all of them within a minute.
AT_ONCE = {"node.down", "server.down", "server.restarted", "service.failed", "target.down", "storage.down", "link.down", "slurm.down", "aquila.off", "room.hot", "gpu.hot", "ups.power", "gear.down", "service.down", "kube.down", "kube.node"}
# Each of these is a matter of its own, unless it is about the same server.
ALONE = {"disk.failed", "part.failed", "gpu.failed", "disk.full", "rack.power", "clock.wrong", "gear.failed", "memory.out", "service.certificate", "task.late", "task.failed", "kube.pod"}
# These are about no server, but not about the whole cluster either.
OF_THE_LISTS = {*services.KINDS, *tasks.KINDS, *kube.KINDS}
# After a trouble the logs still arrive, and the graphs show how it went on.
SETTLED = 900
# So long after its end a trouble gets its facts kept without being asked. The logs reach back seven days.
KEEP_WITHIN, KEEP_AT_ONCE = 5 * DAY, 10
# What Prometheus and Slurm answered serves everybody who asks the same within this time.
GOOD_FOR = 300
LINES_IN_GRAPH, SERVERS_SHOWN, JOBS_SHOWN, EVENTS_SHOWN, BEFORE_SHOWN = 4, 40, 60, 40, 40
LONGEST_FOR_JOBS = 3 * DAY

# Which numbers say something about it. The first two that anybody knows are drawn.
GRAPHS = {
    "gpu.hot": ("gpu_temp", "gpu"), "gpu.failed": ("gpu_temp", "gpu"), "room.hot": ("air", "power"), "rack.power": ("power",), "disk.full": ("storage",), "slurm.down": ("cpu", "gpu"),
    "storage.down": ("network", "cpu"), "link.down": ("network", "cpu"), "part.failed": ("power", "gpu_temp", "cpu"),
    "node.down": ("cpu", "gpu_temp", "power", "memory"), "node.drain": ("cpu", "gpu_temp", "memory"), "server.down": ("cpu", "power", "memory"), "target.down": ("cpu", "memory"),
    "service.failed": ("cpu", "memory"), "server.restarted": ("power", "cpu", "memory"), "memory.out": ("memory", "cpu"),
    "ups.power": ("charge", "load"), "gear.failed": ("load", "traffic"), "gear.down": ("traffic", "load"),
}
OF_A_DEVICE = {"charge", "load", "traffic"}  # Only switches, UPS and power units have these. See gear.py.
UNITS = {"charge": "%", "load": "%", "traffic": "B/s", "cpu": "%", "memory": "%", "gpu": "%", "storage": "%", "gpu_temp": "°C", "air": "°C", "power": "W", "network": "B/s"}
# The ledger has the hours of three years.
HOURLY = {"cpu": "cpu", "memory": "memory", "gpu": "gpu", "gpu_temp": "gpu_heat", "air": "air", "power": "watts"}
OF_JOBS = {"node.down", "node.drain", "server.down", "server.restarted", "slurm.down", "storage.down", "gpu.failed", "gpu.hot", "room.hot", "link.down", "disk.full", "ups.power", "gear.down"}
ENDED_BADLY = {"failed", "node_fail", "boot_fail", "timeout", "out_of_memory", "deadline"}
JOB_FIELDS = "JobID,User,Partition,State,Eligible,Start,End,NodeList"
STEPS = ("began", "noticed", "told", "again", "next", "taken", "released", "paused", "over", "told-over")

Row = dict[str, Any]


@dataclass
class Sources:
    """Who knows something. Each may raise: then this part is not known for now."""

    troubles: Callable[[], list[Row]]  # alerts.ProblemBook.history()
    stories: Callable[[], list[Row]]
    # One number of every server at these times: metric, first, step, count.
    lines: Callable[[str, int, int, int], dict[str, list[float | None]]]
    # How full a place was, in the same way.
    storage: Callable[[str, int, int, int], list[float | None]]
    # What the logs say between two times about these servers, "" is this one: {"whole", "silent", "events"}. None: they do not reach so far.
    logs: Callable[[float, float, set[str]], dict[str, Any] | None]
    slurm: Callable[[list[str], int], str]
    # The servers as they are now: name, model, serial, until, versions.
    servers: Callable[[], list[Row]]


def key_of(row: Row) -> tuple[str, str, float]:
    return row["kind"], row["place"], row["since"]


def id_of(row: Row) -> str:
    return care.trouble_id(*key_of(row))


def thing_of(row: Row) -> tuple[str, str]:
    """A disk that was weak and then failed is one thing, and so is a storage that filled up more and more."""
    return row["kind"], row["place"].removesuffix(" weak").removesuffix(" severe")


def distance(one: Row, other: Row) -> float:
    """How far apart two troubles began, in seconds."""
    if thing_of(one) == thing_of(other) and other["since"] <= (one["ended"] or math.inf) and one["since"] <= (other["ended"] or math.inf):
        return 0.0
    apart = [abs(one["since"] - other["since"])]
    for away, seen in ((one, other), (other, one)):
        if away["kind"] == "aquila.off" and away["ended"]:  # What went out together with D-aquila was noticed when it came back.
            apart.append(abs(seen["since"] - away["ended"]))
    return min(apart)


def belongs(one: Row, other: Row) -> bool:
    """Whether they are one event as long as nobody says otherwise."""
    if distance(one, other) > TOGETHER:
        return False
    if one["kind"] == other["kind"]:
        return one["kind"] not in ALONE or bool(one["server"]) and one["server"] == other["server"] or thing_of(one) == thing_of(other)
    return {one["kind"], other["kind"]} <= AT_ONCE


def clean_text(text: str, most: int, lines: bool = True) -> str:
    text = re.sub(r"[^\S\n]*\n", "\n", text.replace("\r\n", "\n")) if lines else " ".join(text.split())
    return "".join(letter for letter in text if letter == "\n" or letter.isprintable())[:most].strip()


# What stands in the detail about the port of a switch, see gear.findings().
BEHIND = re.compile(r"(?:^| · )연결된 장비: (.+?)(?= · |$)")


def shown_row(row: Row) -> Row:
    behind = BEHIND.search(str(row.get("detail") or ""))
    return {
        "id": id_of(row), "kind": row["kind"], "place": str(row["place"])[:300], "server": str(row.get("server") or "")[:200], "title": str(row["title"])[:200],
        "detail": str(row.get("detail") or "")[:300], "since": row["since"], "ended": row["ended"], "latest": row.get("latest"),
        "urgent": alerts.is_urgent(f"{row['kind']}:{row['place']}"), "behind": behind[1][:200] if behind else "",
    }


class Incidents:
    def __init__(self, book: ledger.Ledger, sources: Sources) -> None:
        self.book = book
        self.sources = sources
        self._lock = threading.RLock()  # Two people save at the same time.
        self._asked: dict[tuple[Any, ...], tuple[float, Any]] = {}
        self._wanted: set[str] = set()
        self._wake = threading.Event()
        self._noted: dict[tuple[str, str], float] = {}
        self._said = False

    # --- the troubles ---

    def _fresh(self) -> list[Row]:
        """The ledger hears of a trouble a minute later. But of one that ended while D-aquila was off it alone knows how long somebody saw it."""
        rows = [{**row, "server": ledger.server_in_trouble(row)} for row in self.sources.troubles()]
        over = [row["since"] for row in rows if row["ended"]]
        late = {key_of(row): {"ended": row["ended"], "latest": row["latest"]} for row in self.book.troubles(min(over), max(over) + 1) if row["latest"]} if over else {}
        return [{**row, **late.get(key_of(row), {})} for row in rows]

    def _between(self, begin: float, end: float) -> dict[str, Row]:
        rows = {key_of(row): row for row in self.book.troubles(begin, end)}
        rows |= {key_of(row): row for row in self._fresh() if row["since"] < end and (row["ended"] or math.inf) > begin}
        return {id_of(row): row for row in rows.values()}

    def _find(self, name: str) -> Row | None:
        for row in self._fresh():
            if id_of(row) == name:
                return row
        for kind, place, since in self.book.read("SELECT kind, place, since FROM troubles ORDER BY since DESC"):
            if care.trouble_id(kind, place, since) == name:
                return next((row for row in self.book.troubles(since - 1, since + 1) if key_of(row) == (kind, place, since)), None)
        return next((row for row in (self._written(name) or {}).get("rows", []) if id_of(row) == name), None)

    def _written(self, name: str) -> dict[str, Any] | None:
        rows = self.book.read("SELECT data FROM incidents WHERE id = ?", (name,))
        return json.loads(rows[0][0]) if rows else None

    def _all_written(self) -> dict[str, dict[str, Any]]:
        return {name: json.loads(data) for name, data in self.book.read("SELECT id, data FROM incidents")}

    def _near(self, row: Row, written: dict[str, Any] | None) -> list[dict[str, Any]]:
        """The troubles that may belong to the same event, the nearest first: {"row", "on"}."""
        begin, end = row["since"] - NEAR, (row["ended"] or math.inf) + NEAR
        rows, name, chosen = self._between(begin, end), id_of(row), (written or {}).get("with") or {}
        rows |= {id_of(old): old for old in (written or {}).get("rows", []) if id_of(old) not in rows}
        found = []
        for other, near in rows.items():
            apart = distance(row, near)
            if other != name and (apart <= NEAR or chosen.get(other)):
                # Once somebody wrote into the report, nothing comes into it by itself any more.
                found.append((apart, {"row": near, "on": bool(chosen.get(other)) if written else belongs(row, near)}))
        found.sort(key=lambda item: (item[0] > TOGETHER, item[1]["row"]["since"], natural(item[1]["row"]["title"])))
        return [item for _, item in found[:MOST_TOGETHER]]

    def _rows(self, name: str) -> tuple[list[Row], list[dict[str, Any]], dict[str, Any] | None]:
        """The troubles in a report, the one that it was opened for first. Then those that could be in it, and what people wrote."""
        row, written = self._find(name), self._written(name)
        if row is None:
            return [], [], None
        near = self._near(row, written)
        return [row, *(item["row"] for item in near if item["on"])], near, written

    def overview(self, days: int, now: float) -> dict[str, Any]:
        """The list: what goes on first, then the newest."""
        rows, written = self._between(now - days * DAY, now + 60), self._all_written()
        report_of: dict[str, str] = {}
        for name, data in written.items():
            for row in data["rows"]:
                report_of.setdefault(id_of(row), name)
                if row["since"] > now - days * DAY:  # The ledger keeps three years. What was written stays.
                    rows.setdefault(id_of(row), row)
            report_of[name] = name
        order = sorted(rows.items(), key=lambda item: (item[1]["ended"] is not None, -item[1]["since"]))
        said = {name: {"id": name, **data["last"]} for name, data in written.items()}
        events: list[Row] = []  # The first trouble of each event. Its report is the one to begin with.
        event_of = {}
        for name, row in sorted(rows.items(), key=lambda item: item[1]["since"]):
            if name not in report_of:
                first = next((one for one in reversed(events[-20:]) if belongs(one, row)), None)
                if first is None:
                    events.append(first := row)
                event_of[name] = id_of(first)
        return {
            "now": now, "days": days, "more": max(0, len(order) - MOST_ROWS),
            "rows": [{**shown_row(row), "event": event_of.get(name, ""), "report": said.get(report_of.get(name, ""))} for name, row in order[:MOST_ROWS]],
        }

    # --- one report ---

    def view(self, name: str, now: float) -> dict[str, Any] | None:
        """All that is known at once. A trouble that stands in the report about another one leads to that one."""
        everything = {} if self._written(name) else self._all_written()
        others = [other for other, data in everything.items() if data["with"].get(name)]
        if others:
            name = max(others, key=lambda other: everything[other]["last"]["time"])
        rows, near, written = self._rows(name)
        if not rows:
            return None
        return {
            "id": name, "now": now, "rows": [shown_row(row) for row in rows], "near": [{**shown_row(item["row"]), "on": item["on"]} for item in near],
            "steps": self._steps(rows, now), "written": {key: written[key] for key in ("texts", "lines", "first", "last")} if written else None,
        }

    def _stories(self, rows: list[Row]) -> dict[tuple[str, str, float], list[dict[str, Any]]]:
        begin, end = min(row["since"] for row in rows), max(row["since"] for row in rows)
        found = {key_of(row): row["story"] for row in rows if row.get("story")}
        for kind, place, since, data in self.book.read("SELECT kind, place, since, data FROM stories WHERE since >= ? AND since <= ?", (begin, end)):
            found[kind, place, since] = json.loads(data)
        return found | {key_of(row): row["story"] for row in self.sources.stories()}

    def _with_stories(self, rows: list[Row]) -> list[Row]:
        stories = self._stories(rows)
        return [{**row, "story": stories.get(key_of(row)) or []} for row in rows]

    def _steps(self, rows: list[Row], now: float) -> list[dict[str, Any]]:
        """The course of it: {"time", "what", "who", "row"}. row is the place in the list of troubles."""
        steps = []
        for place, row in enumerate(self._with_stories(rows)):
            steps.append({"time": row["since"], "what": "began", "who": "", "row": place})
            for step in care.checked_story(row["story"]):
                steps.append({key: step[key] for key in ("time", "what", "who", "until", "plan") if key in step} | {"row": place})
            if row["ended"]:
                steps.append({"time": row.get("latest") or row["ended"], "what": "over", "who": "", "row": place})
        boxes = {row["place"].rpartition(":")[0] for row in rows if row["kind"] == "disk.failed"}
        for event in self.book.disks(min(row["since"] for row in rows), max(row["ended"] or now for row in rows) + DAY) if boxes else ():
            if event["box"] in boxes and event["what"] in {"replaced", "taken-out", "well"}:
                steps.append({"time": event["time"], "what": f"disk-{event['what']}", "who": f"{event['name']} #{event['slot']}"[:100], "row": 0})
        return sorted(steps, key=lambda step: (step["time"], STEPS.index(step["what"]) if step["what"] in STEPS else 0))

    # --- what people write ---

    def save(self, name: str, wanted: dict[str, Any], user: str, now: float) -> dict[str, Any] | None:
        """wanted: texts {name: {"text", "rev"}}, add [{"id", "when", "text"}], remove [id], with {id: bool}.

        A text that somebody else changed since it was read is not written over. It comes back as "clash", and the page asks.
        None: there is no such trouble. "saved" is False when the disk does not take it.
        """
        with self._lock:
            rows, near, written = self._rows(name)
            if not rows:
                return None
            data = written or {"with": {id_of(item["row"]): True for item in near if item["on"]}, "texts": {}, "lines": [], "first": {"by": user, "time": now}}
            before, clash = json.dumps(data, sort_keys=True), {}
            for field, new in wanted["texts"].items():
                there, text = data["texts"].get(field) or {"text": "", "rev": 0}, clean_text(new["text"], TEXTS[field], lines=TEXTS[field] > 200)
                if there["text"] == text:
                    continue
                if there["rev"] != new["rev"]:
                    clash[field] = there
                    continue
                data["texts"][field] = {"text": text, "rev": there["rev"] + 1, "by": user, "time": now}
            data["lines"] = self._lines(data["lines"], wanted, user, now)
            can_be = {id_of(item["row"]) for item in near}
            data["with"] |= {other: on for other, on in wanted["with"].items() if other in can_be}
            changed = json.dumps(data, sort_keys=True) != before
            if changed:
                data["last"] = {"by": user, "time": now}
                data["rows"] = self._with_stories([rows[0], *(item["row"] for item in near if data["with"].get(id_of(item["row"])))])
                if not self._write(name, data):
                    return {"saved": False, "changed": False, "clash": {}, "report": None}
                self._wanted.add(name)
                self._wake.set()
        return {"saved": True, "changed": changed, "clash": clash, "report": self.view(name, now)}

    def is_news(self, name: str, user: str, now: float) -> bool:
        """The page saves every few words. In the change log one line in a while is enough."""
        with self._lock:
            before = self._noted.get((name, user), 0.0)
            if now - before < 600:
                return False
            self._noted = {**{key: when for key, when in self._noted.items() if now - when < 600}, (name, user): now}
            return True

    def _write(self, name: str, data: dict[str, Any]) -> bool:
        values = (name, data["rows"][0]["since"], json.dumps(data, ensure_ascii=False))
        return self.book.write(lambda db: db.execute("INSERT OR REPLACE INTO incidents VALUES (?, ?, ?)", values)) is not None

    def _lines(self, lines: list[dict[str, Any]], wanted: dict[str, Any], user: str, now: float) -> list[dict[str, Any]]:
        """What people add to the course. Whoever presses twice, or whose answer got lost, adds it once."""
        lines = [line for line in lines if line["id"] not in wanted["remove"]]
        for new in wanted["add"]:
            text, when = clean_text(new["text"], LONGEST_LINE, lines=False), self._moment(new["when"])
            if text and when is not None and len(lines) < MOST_LINES and all(line["id"] != new["id"] for line in lines):
                lines.append({"id": new["id"], "time": when, "text": text, "by": user, "saved": now})
        return sorted(lines, key=lambda line: line["time"])

    def _moment(self, text: str) -> float | None:
        """By the clock of the servers, whatever the one of the reader says."""
        try:
            when = datetime.fromisoformat(text).replace(tzinfo=self.book.zone).timestamp()
        except (ValueError, OverflowError, OSError):
            return None
        return when if 0 < when < 4e9 else None

    # --- what others know about that time ---

    def facts(self, name: str, now: float) -> dict[str, Any] | None:
        rows, _, _ = self._rows(name)
        return self._facts(name, rows, now) if rows else None

    def _facts(self, name: str, rows: list[Row], now: float) -> dict[str, Any]:
        own, ids = self._kept(name), [id_of(row) for row in rows]
        if own and own["of"] == ids and all(row["ended"] for row in rows) and own["made"] >= max(row["ended"] for row in rows) + SETTLED:
            return own
        found = self._look(rows, now)
        # What nobody knows any more was kept once, for this report or for one of the others that belong to it.
        kept = [one for one in (own, *(self._kept(other) for other in ids[1:20])) if one] if None in (found["logs"], found["jobs"]) or not found["graphs"] else [own] if own else []
        if not found["graphs"] or found["graphs"][0]["step"] >= 3600:
            found["graphs"] = next((one["graphs"] for one in kept if one["graphs"] and len(one["of"]) == len(ids)), found["graphs"])
        if found["logs"] is None:
            told = [one["logs"] for one in kept if one["logs"]]
            events = {event["id"]: event for one in told for event in one["events"]}
            found["logs"] = {"whole": all(one["whole"] for one in told), "silent": [], "more": 0, "events": sorted(events.values(), key=lambda event: event["first"])[:EVENTS_SHOWN]} if told else None
        if found["jobs"] is None:
            found["jobs"] = next((one["jobs"] for one in kept if one["jobs"]), None)
        there = {server["name"]: server for one in reversed(kept) for server in one["servers"]}
        found["servers"] = [{**there.get(server["name"], server), "gone": True} if server["gone"] else server for server in found["servers"]]
        if not found["before"] and own:
            found.update({key: own[key] for key in ("before", "before_count", "known_since")})
        return found

    def _kept(self, name: str) -> dict[str, Any] | None:
        rows = self.book.read("SELECT data FROM incident_facts WHERE id = ?", (name,))
        return json.loads(zlib.decompress(rows[0][0])) if rows else None

    def _keep(self, name: str, rows: list[Row], now: float) -> None:
        data = zlib.compress(json.dumps(self._facts(name, rows, now), ensure_ascii=False).encode())
        self.book.write(lambda db: db.execute("INSERT OR REPLACE INTO incident_facts VALUES (?, ?, ?, ?)", (name, rows[0]["since"], now, data)))

    @staticmethod
    def _try(work: Callable[[], Any]) -> Any:
        try:
            return work()
        except Exception as exc:  # noqa: BLE001 - whoever does not answer costs one chapter.
            log.debug("Could not ask for a report about a trouble: %s", exc)
            return None

    def _ask(self, key: tuple[Any, ...], work: Callable[[], Any]) -> Any:
        """After a power failure a hundred reports want the same numbers."""
        now, old = time.monotonic(), self._asked.get(key)
        if old and now - old[0] < GOOD_FOR:
            return old[1]
        answer = self._try(work)
        if answer is not None:
            self._asked = {**{name: item for name, item in list(self._asked.items())[-30:] if now - item[0] < GOOD_FOR}, key: (now, answer)}
        return answer

    def _look(self, rows: list[Row], now: float) -> dict[str, Any]:
        begin, end = min(row["since"] for row in rows), max(row["ended"] or now for row in rows)
        servers = list(dict.fromkeys(row["server"] for row in rows if row["server"]))
        whole = any(not row["server"] and row["kind"] not in {"aquila.off", *OF_THE_LISTS} for row in rows)
        # Nobody wrote down which servers hang on a UPS or a switch, so it is the whole cluster. One port of a switch says nothing about any job.
        everywhere = whole or any(row["kind"] in {"ups.power", "gear.down"} for row in rows)
        with_jobs = any(row["kind"] in OF_JOBS and not (row["kind"] == "link.down" and gear.is_gear(row["server"])) for row in rows)
        return {
            "made": now, "of": [id_of(row) for row in rows], "servers": self._servers(servers, {row["server"] for row in rows if not row["ended"]}, now), "server_count": len(servers),
            # What is about no server in particular is written into the logs of this one, and concerns every job.
            "logs": self._try(lambda: self._logs(begin, end, now, [*servers, *([""] if whole else [])])),
            "graphs": self._try(lambda: self._graphs(rows, servers, begin, end, now)) or [],
            "jobs": self._try(lambda: self._jobs([] if everywhere else servers, begin, end, now)) if with_jobs else None,
            **(self._try(lambda: self._before(rows, begin)) or {"before": [], "before_count": 0, "known_since": None}),
        }

    def _servers(self, names: list[str], open_now: set[str], moment: float) -> list[Row]:
        now, known = {care.one_name(row["name"]): row for row in self._ask(("servers",), self.sources.servers) or []}, self.book.servers()
        found = []
        for name in names[:SERVERS_SHOWN]:
            row = now.get(care.one_name(name)) or {}
            old = known.get(name) or known.get(care.one_name(name)) or {}
            about = old.get("about") or {}
            found.append({
                # While Slurm or Prometheus does not answer, a server is missing as well. It has gone when nobody saw it for a while.
                "name": name, "gone": bool(now) and not row and name not in open_now and (old.get("last") or 0) < moment - 2 * DAY, "model": row.get("model") or " ".join(filter(None, (about.get("vendor"), about.get("model")))),
                "serial": row.get("serial") or about.get("serial") or "", "until": row.get("until") or "", "versions": row.get("versions") or about.get("versions") or {},
            })
        return found

    def _logs(self, begin: float, end: float, now: float, servers: list[str]) -> dict[str, Any] | None:
        told = self.sources.logs(begin - SETTLED, min(now, end + SETTLED), {care.one_name(name) for name in servers})
        if told is None:
            return None
        fields = ("id", "kind", "level", "topic", "host", "facts", "count", "first", "last", "over", "ended")
        # Of what is no trouble, only that a server was started belongs into the story.
        # What goes on since long ago and said nothing in this time does not either.
        events = [
            {key: event[key] for key in fields} for event in told["events"] if (event["level"] != "info" or event["kind"] == "started") and event["last"] >= begin - SETTLED
        ]
        worst = sorted(events, key=lambda event: (event["level"] == "info", event["level"] != "bad", event["first"]))[:EVENTS_SHOWN]
        return {"whole": told["whole"], "silent": told["silent"], "more": len(events) - len(worst), "events": sorted(worst, key=lambda event: event["first"])}

    # --- the graphs ---

    def _graphs(self, rows: list[Row], servers: list[str], begin: float, end: float, now: float) -> list[dict[str, Any]]:
        around = min(max(3600.0, (end - begin) / 4), DAY)
        last = min(now, end + around)
        step = max(60, math.ceil((last - begin + around) / 160 / 60) * 60)
        first = int(begin - around) // max(step, 300) * max(step, 300)
        count = max(2, int(last - first) // step + 1)
        found: list[dict[str, Any]] = []
        for metric in dict.fromkeys(metric for row in rows for metric in GRAPHS.get(row["kind"], ())):
            if metric == "storage":
                graph = self._of_storage(next(thing_of(row)[1] for row in rows if row["kind"] == "disk.full"), first, step, count, begin, end)
            else:
                asked = None if metric == "air" else self._ask(("lines", metric, first, step, count), lambda: self.sources.lines(metric, first, step, count))  # noqa: B023 - asked at once.
                graph = {"first": first, "step": step, "lines": self._chosen(asked or {}, servers)}
                if not graph["lines"] and metric in HOURLY:
                    graph = self._by_hour(HOURLY[metric], servers, begin, end, now)
            if graph["lines"]:
                found.append({"metric": metric, "unit": UNITS[metric], **graph, "lines": graph["lines"][:LINES_IN_GRAPH], "left_out": max(0, len(graph["lines"]) - LINES_IN_GRAPH)})
            if len(found) == 2:
                break
        return found

    @staticmethod
    def _chosen(lines: dict[str, list[float | None]], servers: list[str]) -> list[dict[str, Any]]:
        """The lines of the servers that it is about, or what all of them did together when it is about none."""
        lines = {care.one_name(name): cells for name, cells in lines.items() if any(cell is not None for cell in cells)}
        if servers or not lines:
            return [{"name": name, "values": lines[care.one_name(name)]} for name in servers if care.one_name(name) in lines]
        known = [[cell for cell in cells if cell is not None] for cells in zip(*lines.values())]
        return [{"name": "", "values": [round(sum(cells) / len(cells), 2) if cells else None for cells in known]}]

    def _by_hour(self, field: str, servers: list[str], begin: float, end: float, now: float) -> dict[str, Any]:
        """What is left when the graphs have forgotten it, and the only one who knows the air of a server room."""
        first, last = int(begin - DAY / 2) // 3600 * 3600, min(end + DAY / 2, begin + 14 * DAY, now)
        count, wanted = int((last - first) // 3600) + 1, {care.one_name(server) for server in servers[:SERVERS_SHOWN]}
        lines: dict[str, list[float | None]] = {}
        for day, name, cells in self.book.hours(ledger.day_of(first, self.book.zone), ledger.day_of(last, self.book.zone)):
            if wanted and care.one_name(name) not in wanted:
                continue
            for (start, _), value in zip(ledger.hours_of(day, self.book.zone), cells[field]):
                place = int(start - first) // 3600
                if value is not None and 0 <= place < count:
                    lines.setdefault(name, [None] * count)[place] = value
        return {"first": first, "step": 3600, "lines": self._chosen(lines, servers)}

    def _of_storage(self, place: str, first: int, step: int, count: int, begin: float, end: float) -> dict[str, Any]:
        values = self._try(lambda: self.sources.storage(place, first, step, count)) or []
        if any(value is not None for value in values):
            return {"first": first, "step": step, "lines": [{"name": place, "values": values}]}
        days = [ledger.day_of(begin, self.book.zone) + timedelta(days=back) for back in range(-14, min(60, int((end - begin) / DAY) + 7))]
        known = {row["day"]: round(100 * row["used"] / row["total"], 2) for row in self.book.storage(days[0], days[-1]) if row["place"] == place and row["total"]}
        return {"first": ledger.start_of(days[0], self.book.zone), "step": DAY, "lines": [{"name": place, "values": [known.get(day.isoformat()) for day in days]}] if known else []}

    # --- the jobs, and the same thing before ---

    def _jobs(self, servers: list[str], begin: float, end: float, now: float) -> dict[str, Any] | None:
        """The jobs of that time, only where Slurm writes them down."""
        until = min(end, begin + LONGEST_FOR_JOBS)
        span = [datetime.fromtimestamp(moment, self.book.zone).strftime("%Y-%m-%dT%H:%M:%S") for moment in ((begin - 600) // 600 * 600, min(now, (until + 660) // 600 * 600))]
        # -D: a job that Slurm started once more after its server went away has the run that failed as well.
        text = self._ask(("jobs", *span), lambda: self.sources.slurm(["sacct", "-a", "-X", "-D", "-n", "-P", "-S", span[0], "-E", span[1], f"--format={JOB_FIELDS}"], 60))
        if text is None:
            return None
        return {**read_jobs(text, {care.one_name(name) for name in servers}, begin, until, now, self.book.zone), "cut": until < end}

    def _before(self, rows: list[Row], begin: float) -> dict[str, Any]:
        """The same kind of trouble at the same place in the year before. Slurm may remember some from before D-aquila was there."""
        things = {thing_of(row) for row in rows}
        ids = {(row["kind"], row["place"], row["ended"]): id_of(row) for row in self.book.troubles(begin - 366 * DAY, begin)}
        ours = {id_of(row) for row in rows}
        found = []
        for row in report.troubles(self.book, begin - 366 * DAY, begin, begin)["rows"]:
            if row["ended"] is None or row["ended"] >= begin:  # Slurm speaks of this very one, and saw it a little earlier.
                continue
            name = ids.get((row["kind"], row["place"], row["ended"]), "")
            if thing_of(row) in things and row["since"] < begin - 1 and name not in ours:
                found.append({**{key: row[key] for key in ("kind", "server", "title", "since", "ended")}, "id": name})
        return {"before": found[::-1][:BEFORE_SHOWN], "before_count": len(found), "known_since": self.book.first_day()}

    # --- keeping it, by itself ---

    def look(self, now: float | None = None) -> None:
        now = time.time() if now is None else now
        for name in list(self._wanted):
            self._wanted.discard(name)
            rows, _, _ = self._rows(name)
            if rows:
                self._keep(name, rows, now)
        self._note_ends()
        kept = dict(self.book.read("SELECT id, time FROM incident_facts"))
        over = [row for row in self._fresh() if row["ended"] and now - KEEP_WITHIN < (row.get("latest") or row["ended"]) < now - SETTLED]
        for row in [row for row in reversed(over) if kept.get(id_of(row), 0) < row["ended"] + SETTLED][:KEEP_AT_ONCE]:
            name = id_of(row)
            self._keep(name, self._rows(name)[0] if self._written(name) else [row], now)

    def _note_ends(self) -> None:
        """Somebody wrote the report while the trouble went on. What stays for good has to know how it ended, too."""
        for (name,) in self.book.read("SELECT id FROM incidents"):
            with self._lock:
                data = self._written(name)
                if not data or all(row["ended"] for row in data["rows"]):
                    continue
                now = self._between(min(row["since"] for row in data["rows"]) - 1, time.time() + 60)
                rows = self._with_stories([{**row, **now.get(id_of(row), {})} for row in data["rows"]])
                if rows != data["rows"]:
                    self._write(name, {**data, "rows": rows})

    def start(self) -> None:
        def work() -> None:
            while True:
                self._wake.wait(60)
                self._wake.clear()
                try:
                    self.look()
                    self._said = False
                except Exception:  # noqa: BLE001 - the watching must go on.
                    if not self._said:
                        log.exception("Could not keep what is known about a trouble")
                    self._said = True
                time.sleep(5)  # Somebody who writes saves often.

        threading.Thread(target=work, name="incidents", daemon=True).start()


def read_jobs(text: str, servers: set[str], begin: float, end: float, now: float, zone: tzinfo | None) -> dict[str, Any]:
    """servers: those that it is about. Without any it was the whole cluster."""
    bad, ran, waited, longest = [], set(), set(), 0.0
    hosts: dict[str, set[str]] = {}
    for line in text.splitlines():
        parts = line.split("|", 7)
        if len(parts) != 8:
            continue
        job, user, partition, state, eligible, start, stop, nodes = parts
        asked, started, ended = (ledger.when(moment, zone) for moment in (eligible, start, stop))
        word = (state.lower().split() or [""])[0].rstrip("+")
        if asked is not None and (started is not None or word == "pending"):
            wait = min(started or now, end) - max(asked, begin)
            if wait >= 300:
                waited.add(job)
                longest = max(longest, wait)
        if started is None or started > end or (ended is not None and ended < begin - 600):
            continue
        if nodes not in hosts:
            hosts[nodes] = {care.one_name(name) for name in expand_hosts(nodes)}
        if servers and not servers & hosts[nodes]:
            continue
        ran.add(job)
        if word in ENDED_BADLY and ended is not None and ended <= end + 60:
            bad.append({"id": job[:40], "user": user[:64], "partition": partition[:64], "state": word, "ended": ended, "nodes": nodes[:120]})
    # A server that went away says more than a program that had a mistake.
    bad.sort(key=lambda row: (row["state"] not in {"node_fail", "boot_fail"}, row["ended"]))
    return {"ran": len(ran), "bad": bad[:JOBS_SHOWN], "bad_count": len(bad), "waited": len(waited), "waited_longest": round(longest)}
