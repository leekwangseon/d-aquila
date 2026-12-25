"""Checks of the report: its numbers, its advice, the Excel file and the monthly mail. No server and no Slurm needed."""

from __future__ import annotations

import io
import random
import tempfile
import time
import unittest
import zipfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest import mock
from xml.etree import ElementTree
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from fastapi.testclient import TestClient

from backend import alerts, d_aquila, ledger, messages, metrics_history, report


SEOUL = timezone(timedelta(hours=9))
BEGIN, END = date(2026, 11, 1), date(2026, 11, 10)
T0 = ledger.start_of(BEGIN, SEOUL)
NOW = ledger.start_of(date(2026, 11, 11), SEOUL) + 3600
HOUR = 3600
SHEET = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"


def day_of(up=60.0, **fields):
    """One day of a node that is well."""
    cells = ledger.no_cells()
    cells.update({"seen": [60.0] * 24, "up": [up] * 24, "off": [60.0 - up] * 24, "usable": [up] * 24, "drained": [0.0] * 24, "down": [60.0 - up] * 24, "planned": [0.0] * 24})
    cells.update({name: [value] * 24 for name, value in fields.items()})
    return cells


def bay(slot, state="ok", **more):
    return {"slot": slot, "state": state, "why": "", "model": "M", "serial": f"S{slot}", "size": 1, "percent": None, **more}


def server(name, **more):
    return {
        "name": name, "label": name, "kind": "slurm", "condition": "ok", "vendor": "Dell", "model": "R760", "virtual": False, "serial": "", "versions": {"kernel": "5.14"},
        "cpu_total": 64, "mem_total_mb": 1024 * 512, "gpu_total": 0, "gpu_model": "", **more,
    }


class Case(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.book = ledger.Ledger(self.folder / "ledger.sqlite3", SEOUL)
        self.addCleanup(self.book.close)
        self.facts = {"servers": [], "warranty": {}, "different": [], "disks": [], "alarms": True, "audit": self.folder / "audit.log", "price": None, "hardware": {}, "cluster": "Demo"}
        self.graphs = []

    def days(self, name="n1", begin=BEGIN, number=10, kind="slurm", **fields):
        for back in range(number):
            self.book.fill(begin + timedelta(days=back), {name: day_of(**fields)}, {name: kind})

    def make(self, begin=BEGIN, end=END, now=NOW, **more):
        return report.make(self.book, lambda first, last: [row for row in self.graphs if first <= row[0] < last], lambda: self.facts, begin, end, now=now, **more)


class NothingKnown(Case):
    def test_an_empty_report_draws_no_zeros(self):
        made = self.make()
        self.assertEqual((made["availability"]["share"], made["use"]["cpu"], made["jobs"], made["power"]["kwh"], made["storage"]["places"]), (None, None, None, None, []))
        self.assertEqual([value["value"] for name, value in made["glance"].items() if name in {"availability", "troubles", "trouble_seconds", "cpu", "jobs", "kwh", "storage_percent"}], [None] * 7)
        self.assertEqual({(row["chapter"], row["code"]) for row in made["missing"]}, {
            ("availability", "nothing-yet"), ("jobs", "no-accounting"), ("use", "no-numbers"), ("use", "no-gpus"), ("storage", "no-storage"), ("storage", "no-disks"), ("power", "no-watts"), ("hardware", "no-parts"),
        })
        self.assertEqual((made["glance"]["light"], made["advice"]), (None, []))
        self.assertTrue(report.excel(made, "ko", SEOUL))

    def test_half_a_report_is_compared_with_nothing(self):
        self.days(cpu=50.0)
        self.days(begin=BEGIN - timedelta(days=2), number=2, cpu=10.0)
        made = self.make()
        self.assertEqual(made["glance"]["availability"], {"value": 100.0, "before": None})
        self.assertEqual(made["glance"]["cpu"], {"value": 50.0, "before": None})
        self.days(begin=BEGIN - timedelta(days=10), number=8, cpu=10.0)
        self.assertEqual(self.make()["glance"]["cpu"], {"value": 50.0, "before": 10.0})


class Availability(Case):
    def test_what_one_fall_costs(self):
        self.days("n1")
        self.days("n2")
        broken = day_of()
        for hour, minutes in ((22, 30.0), (23, 60.0)):
            broken["down"][hour], broken["usable"][hour] = minutes, 60.0 - minutes
        after = day_of()
        after["down"][0], after["usable"][0] = 15.0, 45.0
        for place, cells in ((3, broken), (4, after)):  # Over midnight: one fall, on two days.
            self.book.write(lambda db: db.execute("UPDATE hours SET data = ? WHERE day = ? AND server = (SELECT id FROM servers WHERE name = 'n2')", (ledger.packed(cells), (BEGIN + timedelta(days=place)).isoformat())))
        there = self.make()["availability"]
        first, second = there["servers"]
        self.assertEqual((first["share"], first["times"], first["days"]), (100.0, 0, [100.0] * 10))
        self.assertEqual((second["times"], second["fell"], second["longest_minutes"], second["on"], second["down_minutes"]), (1, 1, 105, 100.0, 105))
        self.assertEqual((second["days"][3], second["days"][4], second["days"][5]), (93.75, 98.96, 100.0))
        self.assertEqual((there["times"], there["hours_to_repair"], there["hours_between"]), (1, 1.75, 478.2))

    def test_a_few_minutes_never_become_100(self):
        self.assertEqual((report.share(99999, 100000), report.share(100000, 100000), report.share(1, 0)), (99.99, 100.0, None))

    def test_planned_work_is_no_fall(self):
        self.book.fill(BEGIN, {"n1": {**day_of(), "usable": [0.0] * 24, "planned": [60.0] * 24}}, {"n1": "slurm"})
        self.assertEqual(self.make()["availability"]["share"], None)

    def test_a_server_that_is_not_in_slurm_counts_by_itself(self):
        cells = {name: values for name, values in day_of(up=45.0).items() if name not in ledger.OF_SLURM}
        self.book.fill(BEGIN, {"oss01": cells}, {"oss01": "storage"})
        row = self.make()["availability"]["servers"][0]
        self.assertEqual((row["share"], row["usable"], row["times"]), (75.0, None, 1))


class Troubles(Case):
    def test_slurm_tells_the_reason_and_what_nobody_watched(self):
        self.days()
        self.book.keep_troubles([{"kind": "node.down", "place": "n1", "title": "n1 꺼짐", "detail": "Slurm 상태 DOWN", "since": T0 + 5 * HOUR, "ended": T0 + 6 * HOUR}], NOW)
        self.book.keep_slurm([
            ("n1", T0 + 5 * HOUR - 100, T0 + 6 * HOUR, "DOWN", "Not responding"),
            ("n2", T0 - HOUR, T0 + HOUR, "DRAIN", "fan"), ("n2", T0 + HOUR, T0 + 2 * HOUR, "DRAINED", ""),
            ("n3", T0, T0 + 60, "DOWN", "short"), ("n4", T0, T0 + HOUR, "MAINT", "half year"),
        ])
        found = self.make()["troubles"]
        self.assertEqual([(row["server"], row["kind"], row["from"], row["reason"], row["seconds"]) for row in found["rows"]], [("n2", "node.drain", "slurm", "fan", 2 * HOUR), ("n1", "node.down", "watch", "Not responding", HOUR + 100)])
        self.assertEqual([row["server"] for row in found["planned"]], ["n4"])
        self.assertEqual((found["number"], found["seconds"], found["kinds"][0]["kind"]), (2, 3 * HOUR + 100, "node.drain"))

    def test_a_trouble_that_began_before_d_aquila_watched(self):
        self.book.keep_troubles([
            {"kind": "node.drain", "place": "n1", "title": "n1 점검 상태", "detail": "", "since": NOW - 600, "ended": None},
            {"kind": "node.down", "place": "n2", "title": "n2 꺼짐", "detail": "", "since": NOW - 600, "ended": None},
        ], NOW)
        self.book.keep_slurm([(name, NOW - 5 * HOUR, None, "DRAIN", "disk") for name in ("n1", "n2")])
        found = self.make(END, END + timedelta(days=1))["troubles"]
        self.assertEqual({row["server"]: row["seconds"] for row in found["rows"]}, {"n1": 5 * HOUR, "n2": 600})

    def test_a_node_that_fell_silent_together_with_slurm(self):
        self.book.keep_troubles([{"kind": "server.down", "place": "10.0.0.1", "server": "n1", "title": "n1 서버 응답 없음", "detail": "", "since": NOW - 600, "ended": NOW - 300}], NOW)
        self.book.keep_slurm([("n1", NOW - 700, NOW - 200, "DOWN", "Not responding")])
        found = self.make(END, END + timedelta(days=1))["troubles"]
        self.assertEqual([(row["server"], row["kind"]) for row in found["rows"]], [("n1", "server.down")])  # Told once.

    def test_one_that_goes_on(self):
        self.book.keep_troubles([{"kind": "node.down", "place": "n1", "title": "n1 꺼짐", "detail": "Slurm 상태 DOWN, 사유: x", "since": NOW - 2 * HOUR, "ended": None}], NOW)
        found = self.make(END, END + timedelta(days=1))["troubles"]
        self.assertEqual((found["open"], found["rows"][0]["open"], found["rows"][0]["seconds"], found["rows"][0]["reason"]), (1, True, 2 * HOUR, "x"))


class Numbers(Case):
    def test_power_is_not_guessed(self):
        self.days("n1", watts=500.0, watts_max=800.0)
        self.days("n2", number=5, watts=1500.0)
        self.facts["price"] = 100.0
        power = self.make()["power"]
        self.assertEqual((power["kwh"], power["money"], power["from"], power["peak"], power["hours"], power["hours_all"]), (300.0, 30000, "server", 2000, 240, 240))
        self.assertEqual((power["days"][0]["kwh"], power["days"][9]["kwh"]), (48.0, 12.0))

    def test_before_the_ledger_the_graphs_know_the_sums(self):
        self.days(begin=BEGIN + timedelta(days=5), number=5, cpu=50.0, watts=1000.0)
        self.graphs = [(int(T0) + HOUR * hour, {"cpu": 20.0, "gpu": 40.0, "power": 2000.0}) for hour in range(5 * 24 + 1)]
        made = self.make()
        self.assertEqual((made["use"]["days"][0]["cpu"], made["use"]["days"][9]["cpu"], made["use"]["days"][0]["gpu"]), (20.0, 50.0, 40.0))
        self.assertEqual(made["power"]["kwh"], 5 * 24 * 2 + 5 * 24)

    def test_only_the_graphics_cards_are_measured(self):
        self.graphs = [(int(T0) + HOUR * hour, {"gpu_power": 1000.0}) for hour in range(240)]
        made = self.make()
        self.assertEqual((made["power"]["from"], made["power"]["kwh"]), ("gpu", 240.0))
        self.assertIn("only-gpus", [row["code"] for row in made["missing"]])

    def test_large_servers_weigh_more_and_storage_does_not_count(self):
        self.days("n1", cpu=100.0)
        self.days("n2", cpu=0.0)
        self.days("oss01", kind="storage", cpu=0.0)
        for moment in (NOW, NOW + 60):
            self.book.add([{"name": "n1", "kind": "slurm", "on": True, "about": {"cores": 96}}, {"name": "n2", "kind": "slurm", "on": True, "about": {"cores": 32}}], moment)
        self.assertEqual(self.make()["glance"]["cpu"]["value"], 75.0)

    def test_the_jobs(self):
        summed = {"rows": [["alice", "lab", "gpu", "completed", 3, 7200, 7200 * 8, 7200, 90, 3], ["bob", "lab", "cpu", "running", 0, 3600, 3600, 0, 0, 0], ["bob", "lab", "cpu", "node_fail", 1, 60, 60, 0, 0, 1], ["bob", "lab", "cpu", "out_of_memory", 1, 0, 0, 0, 0, 0]],
                  "waits": [4, 0, 0, 0, 0, 0], "lengths": [4, 0, 0, 0, 0, 1], "cores": [[4, 3600.0]] + [[0, 0.0]] * 5, "nodes": [[4, 0.0]] * 5, "cards": [[1, 0.0]] * 6, "shares": {"gpu": {"given": 50, "all": 200}}}
        self.book.keep_jobs(BEGIN, summed)
        self.book.keep_jobs(BEGIN + timedelta(days=1), summed)
        made = self.make()
        jobs = made["jobs"]
        self.assertEqual([jobs[name] for name in ("number", "done", "failed", "memory", "cancelled", "gpu_hours", "wait", "known_days")], [10, 6, 2, 2, 0, 4.0, 22, 2])
        self.assertEqual([(row["name"], row["number"]) for row in jobs["users"]], [("alice", 6), ("bob", 4)])
        self.assertEqual((jobs["waits"][0], jobs["lengths"][5], jobs["cores"][0]), ({"most": 60, "number": 8}, {"most": None, "number": 2}, {"most": 1, "number": 8, "cpu_hours": 2.0}))
        self.assertEqual((made["use"]["gpu_given"], jobs["days"][2]["number"]), (25.0, None))
        self.assertIn({"chapter": "jobs", "code": "some-days", "known": 2, "of": 10}, made["missing"])

    def test_a_day_that_goes_on_misses_no_jobs(self):
        codes = lambda begin: [row["code"] for row in self.make(begin, date(2026, 11, 11))["missing"] if row["chapter"] == "jobs"]
        self.assertEqual(codes(date(2026, 11, 11)), ["day-not-over"])
        self.book.keep_jobs(END, {"rows": []})
        self.assertEqual(codes(END), [])

    def test_when_a_storage_is_full(self):
        for back in range(30):
            self.book.keep_storage(END - timedelta(days=back), [{"place": "/home", "label": "home", "kind": "nfs", "total": 1000.0, "used": 800.0 - 5 * back}, {"place": "/", "label": "", "kind": "xfs", "total": 100.0, "used": 30.0}])
        home, root = self.make()["storage"]["places"]
        self.assertEqual((home["place"], home["begin"], home["end"], home["growth"], home["per_day"], home["full_in"], home["full_day"]), ("/home", 755.0, 800.0, 45.0, 5, 40, "2026-12-20"))
        self.assertEqual((root["growth"], root["per_day"], root["full_in"]), (0, 0, None))

    def test_a_storage_that_was_made_larger_begins_anew(self):
        for back in range(30):
            self.book.keep_storage(END - timedelta(days=back), [{"place": "/home", "label": "home", "kind": "nfs", "total": 1000.0 if back > 9 else 5000.0, "used": 900.0 + 10 * (9 - back) if back <= 9 else 900.0}])
        self.assertEqual(self.make()["storage"]["places"][0]["per_day"], 10)


class Clocks(Case):
    """The sums against a count by hand, over the days on which a year or the clock changes."""

    def test_every_minute_is_counted_once(self):
        for zone, begin, end in (("Asia/Seoul", date(2026, 12, 31), date(2027, 1, 1)), ("America/New_York", date(2026, 3, 8), date(2026, 3, 8)), ("America/New_York", date(2026, 11, 1), date(2026, 11, 1)), ("Australia/Lord_Howe", date(2026, 4, 5), date(2026, 4, 5))):
            with self.subTest(zone=zone, begin=begin):
                book = ledger.Ledger(self.folder / f"{begin}{zone[:3]}.sqlite3", ZoneInfo(zone))
                self.addCleanup(book.close)
                first, last = ledger.start_of(begin, book.zone), ledger.start_of(end + timedelta(days=1), book.zone)
                dice, state, usable = random.Random(4), "usable", 0
                for number in range(round((last - first) / 300) + 1):
                    if dice.random() < 0.05:
                        state = dice.choice(("usable", "down", "drained"))
                    usable += number > 0 and state == "usable"
                    with mock.patch.object(ledger, "LONGEST_LOOK", 300):
                        book.add([{"name": "n1", "kind": "slurm", "on": True, "slurm": state}], first + 300 * number)
                made = report.make(book, lambda *_: [], lambda: self.facts, begin, end, now=last + HOUR)
                self.assertAlmostEqual(made["availability"]["share"], 100 * usable * 300 / (last - first), delta=0.01)
                self.assertLessEqual(made["known"]["share"], 100)

    def test_a_job_of_three_weeks_is_counted_on_every_day_and_ends_once(self):
        zone = ZoneInfo("America/New_York")
        book = ledger.Ledger(self.folder / "jobs.sqlite3", zone)
        self.addCleanup(book.close)
        begin, end = date(2026, 10, 20), date(2026, 11, 12)
        text = "alice|lab|gpu|COMPLETED|2|64|cpu=64,gres/gpu=8|2026-10-20T11:00:00|2026-10-20T11:00:00|2026-10-20T12:00:00|2026-11-10T12:00:00\nbob|lab|cpu|TIMEOUT|1|10|cpu=10|2026-10-31T22:00:00|2026-10-31T22:00:00|2026-10-31T23:00:00|2026-11-01T03:00:00"
        for day in report.days_between(begin, end):
            book.keep_jobs(day, ledger.sum_jobs(text, ledger.start_of(day, zone), ledger.start_of(day + timedelta(days=1), zone), zone))
        jobs = report.make(book, lambda *_: [], lambda: self.facts, begin, end, now=NOW + 5 * 86400)["jobs"]
        # The clock is put back on the first of November: 21 days and one hour, and four hours and one.
        self.assertEqual({row["name"]: (row["number"], row["cpu_hours"], row["gpu_hours"], row["wait"]) for row in jobs["users"]}, {"alice": (1, 64 * 505.0, 8 * 505.0, 3600), "bob": (1, 50.0, 0.0, 3600)})
        for name in ("users", "accounts", "partitions", "days"):
            self.assertEqual((sum(row["number"] for row in jobs[name]), round(sum(row["cpu_hours"] for row in jobs[name]), 1)), (jobs["number"], jobs["cpu_hours"]), name)
        november = report.make(book, lambda *_: [], lambda: self.facts, date(2026, 11, 1), end, now=NOW + 5 * 86400)["jobs"]
        self.assertEqual((november["number"], november["cpu_hours"]), (2, 64 * 229.0 + 10 * 4))


class Advice(Case):
    def codes(self, **more):
        return [(row["code"], row["urgent"], row["servers"]) for row in self.make(**more)["advice"]]

    def test_every_rule(self):
        for number in (1, 2, 3):
            self.book.fill(BEGIN + timedelta(days=number), {"n1": {**day_of(gpu_given=90.0, gpu=5.0), "down": [0.0] * 5 + [60.0] + [0.0] * 18, "gpu_heat": [90.0] + [50.0] * 23}}, {"n1": "slurm"})
        for place, percent in (("/full", 95.0), ("/soon", 86.0), ("/fine", 50.0)):
            self.book.keep_storage(END, [{"place": place, "label": "", "kind": "nfs", "total": 100.0, "used": percent}])
        for back in range(10):
            self.book.keep_storage(END - timedelta(days=back), [{"place": "/grows", "label": "", "kind": "nfs", "total": 100.0, "used": 70.0 - back}])
        trouble = lambda kind, place, server, ended=None: {"kind": kind, "place": place, "server": server, "title": "", "detail": "", "since": ledger.start_of(END, SEOUL) + 60, "ended": ended}  # noqa: E731
        self.book.keep_troubles([
            trouble("gpu.failed", "n1", "n1"), trouble("gpu.failed", "n3:GPU-1 weak", "n3"), trouble("gpu.failed", "n2", "n2", ledger.start_of(END, SEOUL) + 900), trouble("room.hot", "room", "", ledger.start_of(END, SEOUL) + 900), trouble("link.down", "n2:eno1 weak", "n2"),
        ], NOW)
        self.facts |= {
            "servers": [server("n1", condition="down"), server("n2", condition="warn"), server("n3")], "different": ["n3"], "alarms": False,
            "disks": [{"name": "oss01", "slots": [bay(1, "failed"), bay(2, "warn"), bay(3), bay(4, "empty")]}],
            "hardware": {"health": [{"server": "n1", "part": "fan", "name": "Fan 1", "level": "bad", "why": ""}, {"server": "n1", "part": "disk", "name": "Disk 1", "level": "bad", "why": ""}, {"server": "n2", "part": "memory", "name": "B3", "level": "warn", "why": ""}]},
            "warranty": {"servers": [{"name": "n1", "label": "n1", "tag": "ABC1234", "until": "2026-10-01", "days": -40}, {"name": "n2", "label": "n2", "tag": "", "until": "2026-12-01", "days": 20}, {"name": "n3", "label": "n3", "tag": "", "until": "2028-12-01", "days": 800}], "others": []},
        }
        self.assertEqual(self.codes(), [
            ("disk.failed", "now", ["oss01 #1"]), ("part.bad", "now", ["n1 Fan 1"]), ("gpu.failed", "now", ["n1"]), ("node.down", "now", ["n1"]), ("storage.full", "now", ["/full"]),
            ("storage.soon", "soon", ["/soon"]), ("storage.grows", "soon", ["/grows"]), ("disk.warn", "soon", ["oss01 #2"]), ("part.warn", "soon", ["n2 B3"]), ("node.often", "soon", ["n1"]), ("node.drained", "soon", ["n2"]), ("gpu.hot", "soon", ["n1"]), ("room.hot", "soon", []), ("link.down", "soon", ["n2"]), ("warranty.over", "soon", ["n1"]), ("alarms.none", "soon", []),
            ("warranty.ends", "plan", ["n2"]), ("gpu.idle", "plan", ["n1"]), ("versions.differ", "plan", ["n3"]),
        ])
        # With other limits for the alarms, the report speaks of these. The kept numbers stay the same.
        chosen = {"limits": alerts.Limits(gpu=95, storage=60)}
        self.assertEqual([row for row in self.codes(**chosen) if row[0].startswith(("storage", "gpu.hot"))], [("storage.full", "now", ["/full"]), ("storage.full", "now", ["/soon"]), ("storage.full", "now", ["/grows"])])
        made = self.make(**chosen)
        self.assertEqual((made["power"]["heat"]["limit"], made["power"]["heat"]["hot_hours"], made["storage"]["limit"]), (95, 0, 60))
        self.assertEqual(self.make(limits=alerts.Limits(gpu=50))["power"]["heat"]["hot_hours"], 72)
        made = self.make()
        self.assertEqual({rule.code for rule in report.RULES}, {row["code"] for row in made["advice"]})
        self.assertEqual((made["glance"]["light"], made["glance"]["because"][0], made["storage"]["disks"]["count"]), ("bad", "disk.failed", 3))
        self.assertFalse([row for row in made["advice"] if "{" in row["what"] + row["why"]])
        # Months later nobody can say what was broken then, only what the numbers of that time say.
        self.assertEqual([code for code, *_ in self.codes(now=NOW + 60 * 86400)], ["storage.full", "storage.soon", "storage.grows", "node.often", "gpu.hot", "room.hot", "gpu.idle"])

    def test_a_report_about_long_ago_does_not_speak_of_today(self):
        self.days()
        self.facts |= {
            "disks": [{"name": "oss01", "slots": [bay(1, "failed")]}], "servers": [server("n1")],
            "hardware": {"events": [], "health": [{"server": "n1", "part": "fan", "name": "Fan 1", "level": "bad", "why": ""}], "inventory": []},
            "warranty": {"servers": [{"name": "n1", "label": "n1", "tag": "", "until": "2026-10-01", "days": -40}], "others": []},
        }
        now, later = self.make(), self.make(now=NOW + 60 * 86400)
        seen = lambda made: (made["glance"]["parts_bad"]["value"], made["glance"]["warranties"]["value"], made["storage"]["disks"]["count"], made["hardware"]["events"], made["glance"]["light"])
        self.assertEqual((seen(now), seen(later)), ((1, 1, 1, [], "bad"), (None, None, 0, [], "good")))
        self.assertEqual({row["code"] for row in later["missing"] if row["chapter"] in {"storage", "hardware"}}, {"no-storage", "long-ago"})

    def test_growth_is_only_compared_with_a_whole_time(self):
        keep = lambda first, used: [self.book.keep_storage(first + timedelta(days=number), [{"place": "/home", "label": "", "kind": "nfs", "total": 1000.0, "used": used + number}]) for number in range(2)]
        keep(END - timedelta(days=1), 500.0)
        self.assertEqual(self.make()["glance"]["storage_growth"], {"value": 1.0, "before": None})
        keep(BEGIN - timedelta(days=3), 400.0)
        self.assertEqual((self.make()["glance"]["storage_growth"]["before"], self.make()["glance"]["storage_percent"]["before"]), (None, 40.1))
        keep(BEGIN - timedelta(days=10), 300.0)
        self.assertEqual(self.make()["glance"]["storage_growth"]["before"], 101.0)

    def test_all_is_well(self):
        self.days(gpu=60.0, gpu_given=80.0, gpu_heat=60.0)
        self.facts["servers"] = [server("n1")]
        made = self.make()
        self.assertEqual((made["advice"], made["glance"]["light"]), ([], "good"))


class Changes(Case):
    def test_who_changed_what(self):
        at = lambda hour: datetime.fromtimestamp(T0 + hour * HOUR, SEOUL).isoformat()
        self.facts["audit"].write_text("\n".join([
            '{"time": "%s", "user": "root", "action": "auth.login", "status": "ok", "detail": {}}' % at(1), "half a li",
            '{"time": "%s", "user": "root", "action": "upkeep.warranty", "status": "ok", "detail": {"servers": 3}}' % at(2),
            '{"time": "%s", "user": "root", "action": "too.early", "status": "ok"}' % at(-2), "[1]", '{"time": 5}',
        ]), encoding="utf-8")
        self.days("n1", begin=BEGIN - timedelta(days=20), number=30)
        self.days("new", begin=BEGIN + timedelta(days=5), number=5)
        self.days("gone", begin=BEGIN - timedelta(days=20), number=25)
        found = self.make()["changes"]
        self.assertEqual(([row["action"] for row in found["rows"]], found["logins"]), (["upkeep.warranty"], 1))
        self.assertEqual(([row["server"] for row in found["new"]], [row["server"] for row in found["gone"]]), (["new"], ["gone"]))


class Excel(Case):
    def read(self, content):
        archive = zipfile.ZipFile(io.BytesIO(content))
        self.assertIsNone(archive.testzip())
        for name in archive.namelist():
            ElementTree.fromstring(archive.read(name))
        names = [sheet.get("name") for sheet in ElementTree.fromstring(archive.read("xl/workbook.xml")).iter(f"{SHEET}sheet")]
        sheets = {}
        for number, name in enumerate(names, 1):
            cells = {}
            for place in ElementTree.fromstring(archive.read(f"xl/worksheets/sheet{number}.xml")).iter(f"{SHEET}c"):
                text = place.find(f"{SHEET}is/{SHEET}t")
                cells[place.get("r")] = text.text if text is not None else float(place.find(f"{SHEET}v").text)
                self.assertIsNone(place.find(f"{SHEET}f"))
            sheets[name] = cells
        return sheets

    def test_cells(self):
        rows = [["=1+1", 5, date(2026, 11, 1).isoformat(), T0 + 90 * 60], ["a\x00<b>&", None, "", None], [None, 1.5, "nonsense", None]]
        content = report.workbook([report.Sheet("가: 나/다", [("글", "text"), ("수", "number"), ("날", "date"), ("때", "time")], rows), report.Sheet("가: 나/다", [("x", "text")], [["y"]])], SEOUL)
        sheets = self.read(content)
        self.assertEqual(list(sheets), ["가  나 다", "가  나 다 2"])
        self.assertEqual(sheets["가  나 다"], {"A1": "글", "B1": "수", "C1": "날", "D1": "때", "A2": "=1+1", "B2": 5.0, "C2": 46327.0, "D2": 46327.0625, "A3": "a<b>&", "B4": 1.5})
        self.assertIn(b's="7" t="inlineStr"', zipfile.ZipFile(io.BytesIO(content)).read("xl/worksheets/sheet1.xml"))
        self.assertEqual([report.column_name(number) for number in (0, 25, 26, 701, 702)], ["A", "Z", "AA", "ZZ", "AAA"])

    def test_a_sheet_for_every_table_in_both_languages(self):
        self.days(cpu=50.0, watts=400.0)
        self.facts["servers"] = [server("n1", serial="+123")]
        made = self.make()
        korean, english = (self.read(report.excel(made, reader, SEOUL)) for reader in ("ko", "en"))
        self.assertEqual(len(korean), len(english))
        self.assertIn("서버별 가동률", korean)
        self.assertEqual((english["Availability by server"]["A1"], english["Availability by server"]["A2"], english["Availability by server"]["C2"]), ("Server", "n1", 100.0))
        self.assertFalse([value for cells in english.values() for value in cells.values() if isinstance(value, str) and any("가" <= char <= "힣" for char in value)])


    def test_strange_names(self):
        strange = ["=1+1", "<b>\"x\" & 'y',;|", "@SUM(A1)", "-2", "_x0041_", "\x0b\uffff", "가" * 10000, "", "a\nb\tc"]
        self.book.keep_jobs(BEGIN, {"rows": [[name[:64], name[:64], name[:64], "completed", 1, 60, 60, 0, 0, 1] for name in strange]})
        self.book.keep_slurm([(name, T0 + 600 * number, T0 + 600 * number + 590, "DOWN", name) for number, name in enumerate(strange[:7])])
        sheets = self.read(report.excel(self.make(), "ko", SEOUL))
        self.assertEqual({value for place, value in sheets["작업 사용자별"].items() if place[0] == "A" and place != "A1"}, {"=1+1", strange[1], "@SUM(A1)", "-2", "_x005F_x0041_", "가" * 64, "a\nb\tc", None})
        self.assertEqual(sheets["장애 목록"]["H2"], "=1+1")
        self.assertLessEqual(max(len(value) for value in sheets["장애 목록"].values() if isinstance(value, str)), 2000)

    def test_what_was_changed_has_its_name(self):
        line = '{"time": "%s", "user": "%s", "action": "%s", "status": "%s", "detail": {"added": 2}}'
        at = datetime.fromtimestamp(T0 + HOUR, SEOUL).isoformat()
        self.facts["audit"].write_text("\n".join(line % (at, *row) for row in (("root", "alerts.update", "ok"), ("(unknown)", "job.submit", "denied"), ("system", "of.later", "error"), ("root", "report.note", "ok"))), encoding="utf-8")
        for reader, title, names in (("ko", "D-aquila 설정 변경", [["root", "장애 알림 바꾸기", "됨"], ["모르는 이름", "작업 제출", "거절됨"], ["D-aquila", "of.later", "실패"]]), ("en", "Changes in D-aquila", [["root", "Change the problem alerts", "Done"], ["Unknown name", "Job submission", "Refused"], ["D-aquila", "of.later", "Failed"]])):
            cells = self.read(report.excel(self.make(), reader, SEOUL))[title]
            self.assertEqual([[cells[f"{column}{row}"] for column in "BCD"] for row in (2, 3, 4)], names)
            self.assertNotIn("B5", cells)


class MakerTests(unittest.TestCase):
    def ask(self, maker, *args, **more):
        for _ in range(200):
            answer = maker.ask(*args, **more)
            more = {}
            if answer["state"] != "making":
                return answer
            time.sleep(0.01)
        self.fail("never ready")

    def test_made_once_and_remembered(self):
        made = []
        maker = report.Maker(lambda begin, end, tell: made.append(begin) or {"n": len(made)}, lambda: NOW_DAY)
        self.assertEqual(self.ask(maker, BEGIN, END)["report"], {"n": 1})
        self.assertEqual(self.ask(maker, BEGIN, END)["report"], {"n": 1})
        self.assertEqual(self.ask(maker, BEGIN, END, fresh=True)["report"], {"n": 2})
        maker.forget()
        self.assertEqual(maker.wait(BEGIN, END), {"n": 3})
        for number in range(12):
            self.ask(maker, BEGIN - timedelta(days=number), END)
        self.assertLessEqual(len(maker._known), maker.KEPT + 1)

    def test_what_went_wrong_is_said(self):
        def broken(*_):
            raise RuntimeError("no luck")

        with self.assertLogs("uvicorn.error", "ERROR"):
            self.assertEqual(self.ask(report.Maker(broken, lambda: NOW_DAY), BEGIN, END), {"state": "failed", "share": 0.0, "step": "waiting", "why": "no luck"})


NOW_DAY = date(2026, 11, 11)


class MonthlyTests(Case):
    def setUp(self):
        super().setUp()
        self.sent, self.on, self.fails = [], True, False
        self.monthly = report.Monthly(self.book, lambda: self.on, self.send)

    def send(self, begin, end):
        if self.fails:
            raise RuntimeError("no mail server")
        self.sent.append((begin.isoformat(), end.isoformat()))

    def at(self, day, hour, month=12):
        self.monthly.step(datetime(2026, month, day, hour, tzinfo=SEOUL).timestamp())
        return self.sent

    def test_once_on_the_first_at_eight(self):
        self.assertEqual(self.at(1, 7), [])
        self.assertEqual(self.at(1, 8), [("2026-11-01", "2026-11-30")])
        self.at(1, 9)
        self.assertEqual(len(self.at(2, 8)), 1)

    def test_a_little_late_but_not_in_the_middle_of_the_month(self):
        self.assertEqual(self.at(6, 9), [])
        self.assertEqual(len(self.at(3, 0)), 1)

    def test_off(self):
        self.on = False
        self.assertEqual(self.at(1, 9), [])

    def test_switched_on_in_the_middle_waits_for_the_next(self):
        self.monthly.switched_on(datetime(2026, 12, 2, 9, tzinfo=SEOUL).timestamp())
        self.assertEqual(self.at(2, 10), [])
        self.monthly.step(datetime(2027, 1, 1, 9, tzinfo=SEOUL).timestamp())
        self.assertEqual(self.sent, [("2026-12-01", "2026-12-31")])

    def test_it_is_tried_again(self):
        self.fails = True
        self.at(1, 8)
        self.assertEqual((self.book.fact("report_mail")["ok"], self.book.fact("report_mail")["why"]), (False, "no mail server"))
        self.fails = False
        self.assertEqual(len(self.at(1, 12)), 1)
        self.assertTrue(self.book.fact("report_mail")["ok"])

    def minutes(self, count, day=1, hour=8):
        begin = datetime(2026, 12, day, hour, tzinfo=SEOUL).timestamp()
        for minute in range(count):
            self.monthly.step(begin + 60 * minute)
        return len(self.sent)

    def test_on_a_full_disk_it_does_not_go_out_again_and_again(self):
        with mock.patch.object(self.book, "write", return_value=None):
            self.assertEqual(self.minutes(180), 0)
            self.assertIn("기록을 남기지 못해", self.monthly.outcome()["why"])
        self.assertEqual(self.minutes(60, hour=12), 1)
        self.assertTrue(self.monthly.outcome()["ok"])

    def test_a_disk_that_fills_up_while_it_is_sent(self):
        real, self.monthly.send = self.book.write, lambda *_: (self.sent.append(1), setattr(self.book, "write", lambda _: None))
        self.assertEqual(self.minutes(180), 1)
        self.book.write = real

    def test_a_program_that_dies_while_it_makes_the_report_does_not_try_forever(self):
        class Died(BaseException):
            pass

        def send(*_):
            self.sent.append(1)
            raise Died

        for hour in range(9, 21):
            self.monthly = report.Monthly(self.book, lambda: self.on, send)  # The container starts it again.
            try:
                self.at(1, hour)
            except Died:
                pass
        self.assertEqual(len(self.sent), 3)
        self.assertEqual((self.monthly.outcome()["ok"], self.monthly.outcome()["time"] - self.monthly.outcome()["since"]), (False, 8 * 3600))

    def test_since_when_it_goes_wrong(self):
        self.fails = True
        self.assertIsNone(self.monthly.outcome())
        for day, hour in ((1, 8), (1, 20), (2, 20)):
            self.at(day, hour)
        first = datetime(2026, 12, 1, 8, tzinfo=SEOUL).timestamp()
        self.assertEqual(self.monthly.outcome()["since"], first)
        again = report.Monthly(self.book, lambda: self.on, self.send)  # After a restart it is still known.
        self.assertEqual(again.outcome()["since"], first)
        again.works_again(first + 3 * 86400)
        self.assertTrue(again.outcome()["ok"])

    def test_nobody_hears_of_a_mail_that_is_switched_off(self):
        self.fails = True
        self.at(1, 8)
        self.on = False
        self.assertIsNone(self.monthly.outcome())
        self.on = True
        self.monthly.switched_on(datetime(2026, 12, 2, 9, tzinfo=SEOUL).timestamp())
        self.assertIsNone(self.monthly.outcome())

    def test_the_text(self):
        self.days(cpu=50.0)
        self.facts["alarms"] = False
        made = self.make()
        subject, text = report.short_form(made, {"text": "모두 좋습니다."}, "Demo", "ko")
        self.assertEqual(subject, "Demo 리포트 2026-11-01 ~ 2026-11-10")
        for part in ("가동률 (%): 100.0", "[곧] 장애 알림을 받을 곳을 정하세요.", "모두 좋습니다."):
            self.assertIn(part, text)
        subject, text = report.short_form(made, None, "Demo", "en")
        self.assertEqual(subject, "Demo report 2026-11-01 to 2026-11-10")
        self.assertFalse([char for char in text if "가" <= char <= "힣"])
        self.assertEqual((report.file_name(date(2026, 11, 1), date(2026, 11, 30)), report.file_name(BEGIN, END)), ("D-aquila-report-2026-11", "D-aquila-report-2026-11-01-2026-11-10"))


class Addresses(Case):
    def setUp(self):
        super().setUp()
        self.config = {"alert_channels": {}}
        self.maker = report.Maker(lambda begin, end, tell: self.make(begin, end), lambda: NOW_DAY)
        roles = {"root": "admin", "op": "operator", "alice": "user"}
        for name, value in {
            "RUNTIME_CONFIG": self.config, "LEDGER": self.book, "REPORTS": self.maker, "MONTHLY": report.Monthly(self.book, lambda: False, lambda *_: None), "server_day": lambda: NOW_DAY,
            "session_user": lambda cookie: cookie, "user_role": lambda user: roles.get(user, "user"), "save_runtime_config": mock.Mock(), "audit": mock.Mock(),
        }.items():
            patch = mock.patch.object(d_aquila, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.client = TestClient(d_aquila.app)

    def ask(self, method, path, user="root", **more):
        return self.client.request(method, path, headers={"Cookie": f"{d_aquila.SESSION_COOKIE}={user}", "Origin": "http://testserver"}, **more)

    def report(self, user="root", query="begin=2026-11-01&end=2026-11-10"):
        for _ in range(300):
            answer = self.ask("GET", f"/api/report?{query}", user)
            if answer.status_code != 200 or answer.json()["state"] != "making":
                return answer
            time.sleep(0.02)
        self.fail("never ready")

    def test_the_report_with_the_note_and_the_cover(self):
        self.days(cpu=50.0)
        self.assertEqual(self.ask("POST", "/api/report/note", json={"begin": "2026-11-01", "end": "2026-11-10", "text": " fine \n"}).json()["note"]["text"], "fine")
        self.config["report"] = {"customer": "Demo University"}
        made = self.report().json()["report"]
        self.assertEqual((made["note"]["user"], made["cover"]["customer"], made["made"]["by"], made["glance"]["cpu"]["value"]), ("root", "Demo University", "root", 50.0))
        self.ask("POST", "/api/report/note", json={"begin": "2026-11-01", "end": "2026-11-10", "text": ""})
        self.assertIsNone(self.report().json()["report"]["note"])

    def test_who_may_do_what(self):
        self.assertEqual(self.report("alice").status_code, 403)
        for path in ("/api/report.xlsx?begin=2026-11-01&end=2026-11-02", "/api/report/settings"):
            self.assertEqual(self.ask("GET", path, "alice").status_code, 403)
        for path, body in (("note", {"begin": "2026-11-01", "end": "2026-11-02"}), ("settings", {}), ("test", {"recipients": ["a@example.com"]})):
            self.assertEqual(self.ask("POST", f"/api/report/{path}", "op", json=body).status_code, 403, path)

    def test_days_that_make_no_sense(self):
        for query in ("begin=2026-11-05&end=2026-11-01", "begin=2025-01-01&end=2026-11-01", "begin=2026-12-01&end=2026-12-31", "begin=x&end=2026-11-01", "begin=2026-11-01"):
            self.assertEqual(self.ask("GET", f"/api/report?{query}").status_code, 422, query)
        self.assertEqual(self.report(query="begin=2026-11-01&end=2026-11-30").json()["report"]["range"]["end"], "2026-11-11")

    def test_the_file(self):
        self.days(cpu=50.0)
        answer = self.ask("GET", "/api/report.xlsx?begin=2026-11-01&end=2026-11-10")
        self.assertEqual((answer.status_code, answer.content[:2]), (200, b"PK"))
        self.assertIn("D-aquila-report-2026-11-01-2026-11-10.xlsx", answer.headers["content-disposition"])

    def test_settings(self):
        body = {"customer": "  Demo   University ", "price": 120.5, "monthly": True, "recipients": ["b@example.com", "a@example.com", "a@example.com"], "language": "en"}
        self.assertEqual(self.ask("POST", "/api/report/settings", json={**body, "recipients": []}).status_code, 400)
        self.assertEqual(self.ask("POST", "/api/report/settings", json={**body, "recipients": ["nobody"]}).status_code, 400)
        self.assertEqual(self.ask("POST", "/api/report/settings", json={**body, "price": -1}).status_code, 422)
        self.assertNotIn("report", self.config)
        answer = self.ask("POST", "/api/report/settings", json=body).json()
        self.assertEqual((answer["customer"], answer["price"], answer["recipients"], answer["mail_ready"], answer["last"]), ("Demo University", 120.5, ["a@example.com", "b@example.com"], False, None))
        self.assertEqual(answer["months"], {"last": ["2026-10-01", "2026-10-31"], "today": "2026-11-11"})
        self.assertEqual(self.book.fact("report_sent"), f"{report.last_month(datetime.now(SEOUL).date())[0]:%Y-%m}")

    def test_a_mail_to_try(self):
        body = {"recipients": ["a@example.com"]}
        self.assertEqual(self.ask("POST", "/api/report/test", json=body).json()["sent"], False)
        with mock.patch.object(messages, "mail_ready", return_value=True), mock.patch.object(messages, "send_mail") as send:
            self.assertEqual(self.ask("POST", "/api/report/test", json=body).json(), {"sent": True, "detail": "a@example.com"})
        _, to, subject, text, files = send.call_args.args
        self.assertEqual((to, subject.startswith("[D-aquila] "), list(files), next(iter(files.values()))[:2]), (["a@example.com"], True, ["D-aquila-report-2026-10.xlsx"], b"PK"))

    def test_settings_survive_a_restart(self):
        with mock.patch.object(d_aquila, "CONFIG_PATH", self.folder / "config.json"):
            (self.folder / "config.json").write_text('{"report": {"price": 90}, "storage_arrays": [{"name": "me5"}]}', encoding="utf-8")
            loaded = d_aquila.load_runtime_config()
        self.assertEqual((loaded["report"]["price"], loaded["report"]["monthly"], loaded["storage_arrays"]), (90, False, [{"name": "me5"}]))


def answers(rows):
    """What Prometheus says to a question over a day."""
    def ask(path, params):
        query = params["query"]
        for part, result in rows.items():
            if part in query:
                if isinstance(result, Exception):
                    raise result
                return {"result": result}
        return {"result": []}
    return ask


class ThePast(unittest.TestCase):
    """Where the first values of the ledger come from."""

    def setUp(self):
        for name, value in {"every_server": lambda: {"nodes": []}, "LEDGER": mock.Mock(zone=SEOUL)}.items():
            patch = mock.patch.object(d_aquila, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def test_a_day_out_of_prometheus(self):
        at = lambda hour: T0 + (hour + 1) * HOUR
        line = lambda instance, *values, **labels: {"metric": {"instance": instance, **labels}, "values": [[at(hour), str(value)] for hour, value in values]}
        prometheus = answers({
            "node_uname_info": [{"metric": {"instance": "10.0.0.1:9100", "nodename": "n1"}, "value": [0, "1"]}, {"metric": {"instance": "10.0.0.2:9100", "nodename": "n2"}, "value": [0, "1"]}],
            "avg_over_time(up": [line("10.0.0.1:9100", (0, 1), (1, 0.5)), line("10.0.0.2:9100", (0, 1)), line("n1-bmc", (0, 1))], "count_over_time(up": [line("10.0.0.1:9100", (0, 240), (1, 120)), line("10.0.0.2:9100", (0, 20))],
            "max_over_time((100 - avg by (instance) (rate(node_cpu": HTTPException(503, "too much"), "node_cpu_seconds_total": [line("10.0.0.1:9100", (0, 40), (1, "NaN"))],
        })
        with mock.patch.object(d_aquila, "prometheus", prometheus):
            found = d_aquila.past_of_prometheus(BEGIN)
        self.assertEqual(sorted(found), ["n1", "n2"])
        self.assertEqual(found["n2"]["seen"][0], 5.0)  # Seen for a moment, not for an hour.
        cells = found["n1"]
        self.assertEqual((cells["seen"][:3], cells["up"][:2], cells["off"][:2], cells["cpu"][:2]), ([60.0, 30.0, None], [60.0, 15.0], [0.0, 15.0], [40.0, None]))

    def test_the_graphs_know_the_watts(self):
        with tempfile.TemporaryDirectory() as folder:
            history = metrics_history.History(Path(folder) / "m.sqlite3")
            with mock.patch.object(history, "of_servers", return_value=[(int(T0) + 300 * number, {"server_cpu": 10.0, "watts:n1": 100.0 + 100 * number}) for number in range(3)]), mock.patch.object(d_aquila, "HISTORY", history), mock.patch.object(d_aquila.socket, "gethostname", return_value="head.example.com"):
                found = d_aquila.past_of_graphs(BEGIN)
        self.assertEqual((found["n1"]["watts"][0], found["n1"]["watts_max"][0], found["n1"]["watts"][1]), (200.0, 300.0, None))
        self.assertEqual((found["head"]["up"][0], found["head"]["cpu"][0]), (15.0, 10.0))
        self.assertEqual(found["head"]["seen"][0], 15.0)  # Without this nobody counts it.

    def test_an_hour_stays_where_it_was_when_the_clock_changes(self):
        zone, day = ZoneInfo("America/New_York"), date(2026, 3, 8)
        at = lambda hour: datetime(2026, 3, 8, hour, tzinfo=zone).timestamp() + HOUR
        prometheus = answers({"node_uname_info": [{"metric": {"instance": "n1:9100", "nodename": "n1"}, "value": [0, "1"]}], "node_memory": [{"metric": {"instance": "n1:9100"}, "values": [[at(1), "10"], [at(23), "50"]]}]})
        with mock.patch.object(d_aquila, "prometheus", prometheus), mock.patch.object(d_aquila, "LEDGER", mock.Mock(zone=zone)):
            line = d_aquila.past_of_prometheus(day)["n1"]["memory"]
        self.assertEqual((line[1], line[22], line[23]), (10.0, None, 50.0))


if __name__ == "__main__":
    unittest.main()
