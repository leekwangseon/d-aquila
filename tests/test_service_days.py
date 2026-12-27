"""Checks of what the ledger keeps of the services and tasks, of the graphs and of the chapter in the report."""

from __future__ import annotations

import json

from backend import ledger, service_days
from tests.test_report import BEGIN, END, SEOUL, T0, Case


HOUR, DAY = 3600, 86400


def service(name="portal", state="ok", **more):
    return {"id": name, "name": name, "address": f"http://{name}/", "state": state, "why": "refused" if state == "bad" else "", "since": T0 if state == "bad" else None, "ms": 12.34 if state == "ok" else None, "own": False, "lost": False, "until": None, "certificate": True, **more}


def task(name="backup", **more):
    return {"id": name, "name": name, "every": 24, "state": "ok", "last": T0, **more}


class Days(Case):
    def setUp(self):
        super().setUp()
        self.days_of, self.now = service_days.Days(self.book), T0

    def look(self, *rows, times=1, after=60.0, tasks=(), news=None):
        for _ in range(times):
            self.now += after
            self.days_of.look(list(rows), tasks, news or {}, self.now)

    def kept(self, name="portal"):
        return [json.loads(data) for data, in self.book.read("SELECT data FROM services WHERE name = ? ORDER BY day", (name,))]

    def chapter(self, *rows, tasks=(), troubles=(), of_now=True):
        return service_days.chapter(self.book, BEGIN, END, rows, tasks, troubles, self.now, of_now)

    def test_a_day_in_small_form(self):
        self.look(service(), times=11)
        self.look(service(state="bad", since=self.now), times=3)
        self.look(service(ms=40.0), times=5)
        day, = self.kept()
        self.assertEqual((day["ok"], day["silent"], day["speed"]), (15.0, 3.0, [12.3, 12.3, 12.3, 40.0]))
        self.assertEqual(day["away"], [[T0 + 11 * 60, T0 + 14 * 60]])

    def test_what_nobody_knows_is_not_counted(self):
        self.look(service(), service("wiki", state="new"), times=2)
        # Nothing can be reached any more. Then it is this server that has no network.
        lost = [service(name, "bad", why="silent", lost=True) for name in ("portal", "wiki")]
        self.look(*lost, times=10)
        self.look(service(), after=2 * HOUR)
        self.assertEqual([(row["ok"], row.get("silent")) for row in self.kept()], [(1.0, None)])
        self.assertEqual(self.kept("wiki"), [])

    def test_a_night_does_not_end_at_midnight(self):
        self.now = T0 + DAY - 180
        self.look(service(state="bad", since=T0 + DAY - 200), times=6)
        self.assertEqual([row["away"] for row in self.kept()], [[[T0 + DAY - 200, T0 + DAY - 60]], [[T0 + DAY, T0 + DAY + 180]]])
        row, = self.chapter(service())["services"]
        self.assertEqual((row["times"], row["longest"], row["silent_minutes"], row["share"]), (1, 380, 5, 0.0))

    def test_the_graphs(self):
        self.look(service(), times=20)
        self.look(service(state="bad", since=self.now), times=10)
        for days, points in ((1, 289), (30, 361), (365, 366)):
            with self.subTest(days):
                found = service_days.history(self.book, "portal", days, self.now)
                self.assertEqual((found["count"], len(found["series"]["ms"]), found["away"], found["times"], found["share"], found["first"]), (points, points, [[T0 + 1200, T0 + 1800]], 1, 65.52, BEGIN.isoformat()))
                self.assertEqual({value for value in found["series"]["ms"] if value is not None}, {12.3})
        self.assertEqual(service_days.history(self.book, "nobody", 30, self.now)["share"], None)

    def test_the_chapter(self):
        self.look(service(), service("old"), times=30, tasks=[task(), task("copy")], news={"backup": [1, 0]})
        self.look(service(), times=1, tasks=[task()], news={"backup": [2, 1]})
        troubles = [{"kind": "task.late", "place": "backup weak"}, {"kind": "service.down", "place": "portal"}]
        found = self.chapter(service(name="Portal", id="portal", until=T0 + 50 * DAY), service("new", state="new"), tasks=[task(state="late"), task("copy", state="new", last=None)], troubles=troubles)
        self.assertEqual([(row["label"], row["watched"], row["share"], row["state"], row["ms"]) for row in found["services"]], [("new", True, None, "new", None), ("old", False, 100.0, None, 12.3), ("Portal", True, 100.0, "ok", 12.3)])
        self.assertEqual([(row["label"], row["came"], row["failed"], row["late"], row["state"]) for row in found["tasks"]], [("backup", 32, 1, 1, "late"), ("copy", 0, 0, 0, "new")])
        self.assertEqual([(row["until"], row["days"]) for row in found["services"]], [(None, None), (None, None), (ledger.day_of(T0 + 50 * DAY, SEOUL).isoformat(), 49)])
        # What is so now does not belong into a report of last year.
        self.assertEqual([(row["state"], row["until"]) for row in self.chapter(service(until=1.0), of_now=False)["services"] if row["watched"]], [(None, None)])

    def test_what_nobody_watched_then_is_no_zero(self):
        rows, heard = (service(), service("fresh", state="new")), [task(), task("silent"), task("new", state="new", last=None)]
        self.assertEqual(self.chapter(*rows, tasks=heard, of_now=False), {"services": [], "tasks": []})
        found = self.chapter(*rows, tasks=heard)
        self.assertEqual([(row["times"], row["silent_minutes"], row["longest"], row["share"]) for row in found["services"]], [(None,) * 4] * 2)
        self.assertEqual([(row["came"], row["failed"], row["late"]) for row in found["tasks"]], [(None,) * 3] * 3)
        # Somebody waited for a signal, and none came. That is a real 0.
        self.look(tasks=heard, times=2)
        found = self.chapter(tasks=heard, troubles=[{"kind": "task.late", "place": "silent"}])
        self.assertEqual([(row["label"], row["came"], row["failed"], row["late"]) for row in found["tasks"]], [("backup", 0, 0, 0), ("new", None, None, None), ("silent", 0, 0, 1)])

    def test_it_is_kept_for_a_year(self):
        self.look(service(), times=2)
        for day in (295, 415):  # The ledger believes a clock only when there are days before it.
            self.days(begin=ledger.day_of(self.now + day * DAY, SEOUL), number=4)
        self.book.clean(self.now + 300 * DAY)
        self.assertEqual(len(self.kept()), 1)
        self.book.clean(self.now + 420 * DAY)
        self.assertEqual(self.kept(), [])
