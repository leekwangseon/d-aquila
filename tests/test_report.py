"""Checks of the report: its numbers, its advice, the Excel file and what stands in the mail. No server and no Slurm needed."""

from __future__ import annotations

import io
import json
import random
import re
import shutil
import subprocess
import tempfile
import threading
import time
import tracemalloc
import unittest
import zipfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest import mock
from xml.etree import ElementTree
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from fastapi.testclient import TestClient

from backend import alerts, d_aquila, language, ledger, messages, metrics_history, report, report_mail
from tests.test_mail_look import shown, words


ROOT = Path(__file__).resolve().parents[1]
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


def device(name, kind="switch", **more):
    """A switch or a power device that is well, as gear.Devices.rows() has it."""
    return {
        "id": f"gear:{name}", "name": name, "label": name, "kind": kind, "reach": "ok", "level": "ok", "maker": "Maker", "model": "M1", "serial": f"S-{name}", "firmware": "1.0", "parts": [], "ports": {}, "restarts": [], "cuts": [], **more,
    }


def of_a_device(kind, name, level="ok", what=""):
    return {"kind": kind, "name": name, "level": level, "what": what, "why": "", "value": None}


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
            ("availability", "nothing-yet"), ("use", "no-numbers"), ("use", "no-gpus"), ("storage", "no-storage"), ("storage", "no-disks"), ("power", "no-watts"), ("hardware", "no-parts"),
        })
        self.assertEqual((made["glance"]["light"], made["advice"]), (None, []))
        self.assertTrue(report.excel(made, "ko", SEOUL))

    def test_disks_that_nobody_can_see(self):
        """The report counts only those that somebody saw, so it has to say whose are missing. Of a time long ago it says nothing of disks at all."""
        told = lambda made: [(row["code"], row.get("names")) for row in made["missing"] if row["code"] in {"no-disks", "hidden-disks", "long-ago"} and row["chapter"] == "storage"]  # noqa: E731
        self.assertEqual(told(self.make()), [("no-disks", None)])
        self.facts["hidden"] = ["n2", "n10"]
        made = self.make()
        self.assertEqual(told(made), [("hidden-disks", "n2, n10")])
        words = "서버 2대에는 RAID 컨트롤러 뒤에 있어서 볼 수 없는 디스크가 있습니다. 그 디스크는 이 리포트에 없습니다: n2, n10"
        self.assertEqual([words in report.why_missing(made, str, which) for which in ("whole", "devices", "usage")], [True, True, False])
        self.assertIn(words, report_mail.short_devices(made, "Demo", "ko")[1])
        self.assertIn("2 servers have disks behind a RAID controller that cannot be seen.", report_mail.short_devices(made, "Demo", "en")[1])
        # Of the other servers nobody knows a disk either, so the general sentence stays. A virtual one has no disk of its own.
        servers = [{"name": name, "label": name, "kind": "watched", "vendor": "", "model": "", "virtual": virtual} for name, virtual in (("n2", False), ("n10", False), ("vm1", True))]
        self.facts["servers"] = servers
        self.assertEqual(told(self.make()), [("hidden-disks", "n2, n10")])
        self.facts["servers"] = [*servers, {**servers[0], "name": "n3", "label": "n3"}]
        self.assertEqual(told(self.make()), [("no-disks", None), ("hidden-disks", "n2, n10")])
        self.facts["disks"] = [{"name": "n1", "slots": [bay(1)]}]
        self.assertEqual(told(self.make()), [("hidden-disks", "n2, n10")])
        old = self.make(now=NOW + 60 * 86400)
        self.assertEqual((told(old), old["storage"]["hidden"]), ([("long-ago", None)], []))

    def test_a_cluster_without_slurm_misses_no_jobs(self):
        self.days(kind="watched", cpu=50.0)
        told = lambda made: [row["code"] for row in made["missing"] if row["chapter"] == "jobs"]
        headings = lambda made: {heading for sheet in report.sheets_of(made, "ko") for heading, _ in sheet.columns}
        without = self.make()
        self.assertEqual((without["slurm"], told(without)), (False, []))
        self.assertFalse([heading for heading in headings(without) if re.search("Slurm|작업에 준|점검|GPU", heading)])
        self.days(name="n2")
        nodes = self.make()
        self.assertEqual((nodes["slurm"], told(nodes)), (True, ["no-accounting"]))
        self.assertIn("Slurm이 쓸 수 있던 시간 (%)", headings(nodes))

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
        self.assertEqual([row["servers"] for row in found["planned"]], [["n4"]])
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


class Handled(Case):
    """Who was told, who took it, and what people wrote about it."""

    def trouble(self, name, since, minutes, *steps, kind="node.down", place="", detail=""):
        """steps: (what, minutes after the begin, who)."""
        place = place or name
        self.book.keep_stories([{"kind": kind, "place": place, "since": since, "story": [{"time": since + 60 * after, "what": what, "who": who} for what, after, who in steps]}] if steps else [])
        return {"kind": kind, "place": place, "server": name, "title": f"{name} 꺼짐", "detail": detail, "since": since, "ended": minutes and since + 60 * minutes}

    def written(self, name, rows, when=NOW, **texts):
        data = {"texts": {field: {"text": text, "rev": 1, "by": "kim", "time": when} for field, text in texts.items()}, "rows": rows, "with": {}, "lines": [], "first": {"by": "kim", "time": when}, "last": {"by": "kim", "time": when}}
        self.book.write(lambda db: db.execute("INSERT INTO incidents VALUES (?, ?, ?)", (name, rows[0]["since"], json.dumps(data))))

    def test_the_middle_and_not_the_mean(self):
        rows = [
            self.trouble("n1", T0 + HOUR, 60, ("told", 2, "mail"), ("told", 9, "teams"), ("taken", 12, "kim")),
            self.trouble("n2", T0 + 3 * HOUR, 120, ("told", 4, "mail"), ("taken", 5, "lee"), ("released", 6, "lee"), ("taken", 30, "kim")),
            self.trouble("n3", T0 + 9 * HOUR, 3000, ("taken", 1, "kim"), ("told", 3, "mail")),
            self.trouble("n4", T0 + 90 * HOUR, None, ("told", 3, "mail")),
            self.trouble("n5", T0 + 95 * HOUR, 5),  # Over before anybody was told.
        ]
        self.book.keep_troubles(rows, NOW)
        had = self.make()["troubles"]
        self.assertEqual(had["handled"], {
            "number": 5, "left_out": 0, "untold": 1, "unnamed": 2, "told": {"middle": 180, "longest": 240}, "taken": {"middle": 600, "longest": 1560}, "solved": {"middle": 5400, "longest": 180000},
        })
        self.assertEqual([(row["server"], row["by"]) for row in had["rows"]], [("n1", "kim"), ("n2", "kim"), ("n3", "kim"), ("n4", ""), ("n5", "")])

    def test_whoever_gave_it_back_did_not_take_it(self):
        self.book.keep_troubles([
            self.trouble("n1", T0 + HOUR, 60, ("told", 2, "mail"), ("taken", 9, "kim"), ("released", 10, "kim")),
            self.trouble("n2", T0 + HOUR, 60, ("told", 2, "mail"), ("taken", 3, "kim"), ("released", 4, "kim"), ("taken", 20, "lee")),
        ], NOW)
        had = self.make()["troubles"]
        self.assertEqual([(row["by"], row["taken"]) for row in had["rows"]], [("", None), ("lee", T0 + HOUR + 1200)])
        self.assertEqual(had["handled"]["unnamed"], 1)

    def test_two_say_nothing_about_the_usual(self):
        self.book.keep_troubles([self.trouble(name, T0 + HOUR, 60, ("told", 2, "mail"), ("taken", 9, "kim")) for name in ("n1", "n2")], NOW)
        found = self.make()["troubles"]["handled"]
        self.assertEqual((found["number"], found["told"], found["taken"], found["solved"]), (2, None, None, None))

    def test_which_ones_say_nothing_about_the_people(self):
        away = self.trouble("n3", T0 + HOUR, 120)  # D-aquila was off when it ended.
        self.book.keep_troubles([{**away, "ended": None}], T0 + HOUR + 60)
        self.book.keep_troubles([
            self.trouble("n1", T0 + HOUR, 60, ("told", 2, "mail")),
            self.trouble("n2", T0 - HOUR, 120, ("told", 2, "mail")),  # Of the month before.
            self.trouble("w weak", T0 + HOUR, 60, ("told", 2, "mail"), kind="disk.failed"),  # Not urgent.
            away,
        ], NOW)
        self.book.write(lambda db: db.execute("INSERT INTO works VALUES ('p', ?, ?, ?)", (T0 + 20 * HOUR, T0 + 22 * HOUR, json.dumps({"name": "x", "servers": ["n4"], "by": "", "why": ""}))))
        self.book.keep_troubles([self.trouble("n4", T0 + 21 * HOUR, 600)], NOW)
        self.book.keep_slurm([("n9", T0 + 5 * HOUR, T0 + 9 * HOUR, "DOWN", "Not responding")])  # Only Slurm knows of it.
        found = self.make()["troubles"]
        self.assertEqual((found["handled"]["number"], found["handled"]["left_out"]), (1, 3))

    def test_what_people_wrote(self):
        """Also into the report about another trouble of the same event, and before the trouble became worse."""
        first, second, third = self.trouble("n1", T0 + HOUR, 60), self.trouble("n2", T0 + HOUR + 60, 60), self.trouble("n3", T0 + 50 * HOUR, 60)
        full, worse = self.trouble("n5", T0 + 60 * HOUR, 60, kind="disk.full"), self.trouble("n5", T0 + 61 * HOUR, 60, ("told", 1, "mail"), kind="disk.full", place="n5 severe")
        self.book.keep_troubles([first, second, third, full, worse], NOW)
        self.written("a", [first, second], cause="정전 <b>", done="다시 켬")
        self.written("b", [second], when=NOW - 50, cause="older")
        self.written("c", [full], cause="로그가 쌓임 " * 100, prevent="")
        rows = {row["server"]: row for row in self.make()["troubles"]["rows"]}
        self.assertEqual({name: (row["cause"][:7], row["done"], row["prevent"]) for name, row in rows.items()}, {"n1": ("정전 <b>", "다시 켬", ""), "n2": ("정전 <b>", "다시 켬", ""), "n3": ("", "", ""), "n5": ("로그가 쌓임 ", "", "")})
        self.assertEqual((len(rows["n5"]["cause"]), rows["n5"]["cause"][-1], rows["n5"]["told"]), (300, "…", worse["since"] + 60))

    def test_the_columns_in_excel(self):
        self.book.keep_troubles([self.trouble("n1", T0 + HOUR, 60)], NOW)
        headings = lambda: [heading for heading, _ in {sheet.title: sheet for sheet in report.sheets_of(self.make(), "ko")}["장애 목록"].columns]  # noqa: E731
        self.assertNotIn("맡은 사람", headings())
        row = self.trouble("n2", T0 + 5 * HOUR, 60, ("told", 1, "mail"), ("taken", 2, "kim"))
        self.book.keep_troubles([row], NOW)
        self.written("a", [row], cause="fan", done="new fan", prevent="look every month")
        self.assertEqual(headings()[-6:], ["처음 알린 시각", "맡은 시각", "맡은 사람", "원인", "한 일", "다시 생기지 않게 할 일"])


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class OnThePage(Case):
    def chapter(self, name, made):
        page = "".join((ROOT / name).read_text(encoding="utf-8") for name in ("report.js", "report_more.js"))
        pieces = [page[(begin := page.index(start)):page.index(end, begin) + len(end)] for start, end in (
            ("const reportPart = ", ";\n"), ("const reportPair = ", ";\n"), ("const reportSay = ", ";\n"), ("const reportFacts = ", ";\n"), ("function reportTable(", "\n}\n"),
            ("function reportAvailability(", "\n}\n"), ("function reportTroubles(", "\n}\n"), ("function reportHandled(", "\n}\n"), ("const reportWorn = ", ";\n"), ("const reportPools = ", ";\n"), ("function devicesDisks(", "\n}\n"), ("function reportHardware(", "\n}\n"),
        )]
        program = """
            const t = (text, ...values) => (Array.isArray(text) ? String.raw({ raw: text }, ...values) : text);
            const escapeHtml = (text) => String(text).replace(/&/g, "&amp;").replace(/</g, "&lt;"), isKnown = (value) => value !== null && value !== undefined, fromServer = (text) => text;
            const REPORT_ROWS = 40, REPORT_TROUBLES = {}, Charts = { byName: { compare: () => 0 } };
            const reportLasted = (seconds) => `${seconds / 60} min`, reportNumber = String, reportPercent = String, reportTime = String, reportThen = () => "", reportServer = escapeHtml, reportGroup = (names) => names.join("+");
            const hasGraphsOf = () => false, reportTurns = () => false, reportShortDay = String, reportStrip = () => "", reportStripKey = () => "", at = Number, diskSize = String, reportSign = (sign) => sign, REPORT_POOLS = { unchecked: "UNCHECKED" }, REPORT_PARTS = {}, REPORT_LEVELS = {}, REPORT_MISSING = { "no-disks": () => "NO DISKS" };
        """
        done = subprocess.run(["node", "-"], input=f"{program}{''.join(pieces)}console.log(JSON.stringify({name}({json.dumps(made)})));", capture_output=True, encoding="utf-8", timeout=30)
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        found = json.loads(done.stdout)
        self.assertNotRegex(found, "null|undefined|NaN")
        return found

    def test_the_life_of_the_ssds(self):
        some = {"name": "n1", "slot": 0, "worn": 97, "model": "M", "serial": "S", "size": 1}
        self.assertEqual(self.chapter("reportWorn", {"disks": {}}), "")
        nobody = self.chapter("reportWorn", {"disks": {"worn": [], "worn_unknown": [some, some]}})
        self.assertIn("<h3>SSD 수명</h3>", nobody)
        self.assertIn("SSD 2개의 수명을 알 수 없습니다", nobody)
        self.assertNotIn("<table>", nobody)
        self.assertIn("수명을 알려 주지 않는 SSD가 1개 더 있습니다.", self.chapter("reportWorn", {"disks": {"worn": [some], "worn_unknown": [some]}}))

    def test_a_pool_whose_disks_nobody_sees(self):
        """A pool on volumes of a RAID card is in the report about the devices as well."""
        found = self.chapter("devicesDisks", {"equipment": {"disks": []}, "missing": [], "storage": {"disks": {}, "pools": [{"server": "n1", "name": "tank", "last": None, "state": "unchecked"}]}})
        self.assertRegex(found, "(?s)NO DISKS.*tank.*UNCHECKED")

    def test_parts_that_were_never_fine(self):
        """All is fine only where nobody has to know anything about a part."""
        chapter = lambda **more: self.chapter("reportHardware", {"hardware": {"events": None, "health": [], "noted": [], "inventory": None, "looked": 2, "unknown": 0, **more}})  # noqa: E731
        self.assertIn("모든 부품이 정상입니다.", chapter())
        self.assertIn("모든 부품이 정상입니다.", chapter(noted=None))
        cord = {"server": "n1", "part": "power", "name": "PSU 2", "level": "note", "why": "전원이 들어오지 않음"}
        found = chapter(noted=[cord])
        for text in ("고장 난 부품이 없습니다.", "고장은 아니지만 알아 둘 부품이 1개 있습니다.", "<h3>알아 둘 부품</h3>", "PSU 2", "전원이 들어오지 않음"):
            self.assertIn(text, found)
        self.assertNotIn("모든 부품이 정상입니다.", found)
        self.assertIn("확인할 부품이 1개 있고, 그 가운데 1개는 고장입니다.", chapter(noted=[cord], health=[{**cord, "level": "bad"}]))

    def test_planned_work_and_how_troubles_were_handled(self):
        rows = [{"kind": "server.down", "place": name, "server": name, "title": f"{name} 응답 없음", "detail": "", "since": T0 + hour * HOUR, "ended": T0 + (hour + 1) * HOUR} for hour, name in enumerate(("n1", "n2", "n3", "w1"), 1)]
        self.book.keep_troubles(rows, NOW)
        self.book.keep_stories([{**row, "story": [{"time": row["since"] + 120, "what": "told", "who": "mail"}, {"time": row["since"] + 720, "what": "taken", "who": "<kim>"}]} for row in rows[:3]])
        self.book.write(lambda db: db.execute("INSERT INTO incidents VALUES ('a', 1, ?)", (json.dumps({"texts": {"cause": {"text": "<b>fan"}, "done": {"text": "new fan"}}, "rows": rows[:1], "last": {"time": 1}}),)))
        for number, servers in enumerate((["w1", "w2"], [])):
            self.book.write(lambda db, number=number, servers=servers: db.execute("INSERT INTO works VALUES (?, ?, ?, ?)", (str(number), T0 + 4 * HOUR + number, T0 + 6 * HOUR, json.dumps({"name": "" if number else "펌웨어", "servers": servers, "by": "", "why": ""}))))
        self.days("w1", kind="watched", number=1, up=30.0, off=0.0, work=30.0)
        made = self.make()
        troubles = self.chapter("reportTroubles", made)
        for text in ("장애가 3건 있었고", "보통 2 min", "가장 길게 10 min", "보통 60 min", "원인: &lt;b>fan", "한 일: new fan", "&lt;kim> 님이 맡음", "장애 보고서 열기", "원인과 한 일 적기", "<h3>계획된 작업</h3>", "w1+w2", "모든 서버와 장비", "알림 멈춤", "일 1번은 장애로 세지 않았습니다"):
            self.assertIn(text, troubles)
        self.assertNotIn("적혀 있지 않습니다", troubles)
        availability = self.chapter("reportAvailability", made)
        for text in ("계획된 작업 제외", "720 min", "이 기간의 100"):
            self.assertIn(text, availability)
        self.days("w1", kind="watched")
        self.assertNotIn("계획된 작업", self.chapter("reportAvailability", self.make(END, END)))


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
        self.days(begin=END, number=1)
        codes = lambda begin: [row["code"] for row in self.make(begin, date(2026, 11, 11))["missing"] if row["chapter"] == "jobs"]
        self.assertEqual(codes(date(2026, 11, 11)), ["day-not-over"])
        self.book.keep_jobs(END, {"rows": []})
        self.assertEqual(codes(END), [])

    def test_when_a_storage_is_full(self):
        for back in range(30):
            self.book.keep_storage(END - timedelta(days=back), [{"place": "/home", "label": "home", "kind": "nfs", "total": 1000.0, "used": 800.0 - 5 * back}, {"place": "/", "label": "", "kind": "xfs", "total": 100.0, "used": 30.0}])
        home, root = self.make()["storage"]["places"]
        self.assertEqual((home["place"], home["begin"], home["end"], home["growth"], home["per_day"], home["full_in"], home["full_day"]), ("/home", 750.0, 800.0, 50.0, 5, 40, "2026-12-20"))
        self.assertEqual((root["growth"], root["per_day"], root["full_in"]), (0, 0, None))

    def test_a_storage_that_was_made_larger_begins_anew(self):
        for back in range(30):
            self.book.keep_storage(END - timedelta(days=back), [{"place": "/home", "label": "home", "kind": "nfs", "total": 1000.0 if back > 9 else 5000.0, "used": 900.0 + 10 * (9 - back) if back <= 9 else 900.0}])
        self.assertEqual(self.make()["storage"]["places"][0]["per_day"], 10)

    def test_a_storage_with_a_limit_of_its_own(self):
        full = {"/scratch": 94.0, "/home": 94.0, "/old": 99.0}
        self.book.keep_storage(END, [{"place": place, "label": "", "kind": "xfs", "total": 100.0, "used": used} for place, used in full.items()])
        advice = lambda **more: [(row["code"], row["servers"]) for row in self.make(**more)["advice"] if row["code"].startswith("storage")]  # noqa: E731
        columns = lambda **more: [heading for sheet in report.sheets_of(self.make(**more), "ko") if sheet.title == "저장 공간" for heading, _ in sheet.columns]  # noqa: E731
        self.assertEqual(advice(), [("storage.full", ["/old"]), ("storage.full", ["/home"]), ("storage.full", ["/scratch"])])
        self.assertNotIn("알림 기준", columns())
        own = {"limits": alerts.Limits(places={"/scratch": 97, "/old": 0})}
        self.assertEqual(advice(**own), [("storage.full", ["/home"]), ("storage.soon", ["/scratch"])])
        self.assertIn("알림 기준", columns(**own))
        rows = next(sheet.rows for sheet in report.sheets_of(self.make(**own), "ko") if sheet.title == "저장 공간")
        self.assertEqual([(row[0], row[-1]) for row in rows], [("/old", "알리지 않음"), ("/home", "90%"), ("/scratch", "97%")])


class WhatWasWrong(Case):
    """Numbers that said something else than what had happened. Each of these was in a report once."""

    def trouble(self, kind, place, since, ended, **more):
        return {"kind": kind, "place": place, "server": place.split(" ")[0], "title": place, "detail": "", "since": since, "ended": ended, **more}

    def test_a_clock_that_is_half_an_hour_off(self):
        """India, and others. An hour there begins in the middle of one of the graphs, which keep hours of UTC."""
        zone = ZoneInfo("Asia/Kolkata")
        begin = ledger.start_of(BEGIN, zone)
        book = ledger.Ledger(self.folder / "half.sqlite3", zone)
        self.addCleanup(book.close)
        book.keep_troubles([self.trouble("slurm.down", "slurm", begin + 10 * HOUR + 600, begin + 13 * HOUR + 900, server="")], NOW)
        self.assertEqual(report.silent_slurm(book, begin, begin + 86400), {(BEGIN, 10): 50.0, (BEGIN, 11): 60.0, (BEGIN, 12): 60.0, (BEGIN, 13): 15.0})
        # From 09:30 to 10:30 the servers draw 1000 W, and nothing before and after.
        rows = [(int(begin) + hour * HOUR + 1800, {"power": 1000.0 if hour == 9 else 0.0, "cpu": 80.0 if hour == 9 else 0.0}) for hour in range(-1, 24)]
        seen = report.Measured(book, BEGIN, BEGIN, lambda first, last: [row for row in rows if first <= row[0] < last])
        self.assertEqual([seen.watts[BEGIN, hour] for hour in (0, 8, 9, 10, 11, 23)], [0.0, 0.0, 500.0, 500.0, 0.0, 0.0])
        self.assertEqual([seen.hours[BEGIN, hour]["cpu"].value for hour in (8, 9, 10, 11)], [0.0, 40.0, 40.0, 0.0])
        self.assertEqual((len(seen.watts), sum(seen.watts.values())), (24, 1000.0))

    def test_slurm_away_is_time_in_which_no_job_could_start(self):
        for number in range(10):
            cells = day_of()
            if number in {3, 4}:
                cells = {name: values if name in {"seen", "up", "off"} else [None] * 24 for name, values in cells.items()}
            self.book.fill(BEGIN + timedelta(days=number), {"n1": cells, "oss01": {name: values for name, values in day_of().items() if name not in ledger.OF_SLURM}}, {"n1": "slurm", "oss01": "storage"})
        self.book.keep_troubles([self.trouble("slurm.down", "slurm", T0 + 3 * 86400, T0 + 5 * 86400, server=""), self.trouble("slurm.down", "slurmdbd weak", T0, T0 + 86400, server="")], NOW)
        made = self.make()
        there = {row["server"]: row for row in made["availability"]["servers"]}
        self.assertEqual((there["n1"]["share"], there["n1"]["usable"], there["n1"]["times"], there["n1"]["on"], there["oss01"]["share"]), (80.0, 80.0, 0, 100.0, 100.0))
        self.assertEqual((made["availability"]["days"][3], there["n1"]["days"][3], made["availability"]["usable"], made["availability"]["hours_to_repair"]), ("2026-11-04", 0.0, 80.0, None))
        self.assertIn({"chapter": "availability", "code": "silent-slurm", "hours": 48.0}, made["missing"])

    def test_slurm_away_within_an_hour(self):
        cells = day_of()
        cells["usable"][5] = 40.0  # The accounting says nothing of the other twenty minutes.
        self.book.fill(BEGIN, {"n1": cells}, {"n1": "slurm"})
        self.book.keep_troubles([self.trouble("slurm.down", "slurm", T0 + 5 * HOUR + 1200, T0 + 5 * HOUR + 3000, server=""), self.trouble("slurm.down", "slurm", T0 + 9 * HOUR, T0 + 9 * HOUR + 300, server="")], NOW)
        self.assertEqual(self.make(BEGIN, BEGIN)["availability"]["share"], report.share(1410, 1440))  # Five minutes of a restart cost nobody a job.

    def test_slurm_that_was_switched_off_on_purpose(self):
        """The nodes stay on while somebody updates Slurm. That is planned work, unless it had failed before somebody paused the alarms."""
        silent = {name: values if name in {"seen", "up", "off"} else [None if hour in {2, 3} else value for hour, value in enumerate(values)] for name, values in day_of().items()}
        self.book.fill(BEGIN, {"n1": silent}, {"n1": "slurm"})
        self.book.keep_troubles([self.trouble("slurm.down", "slurm", T0 + 2 * HOUR, T0 + 4 * HOUR + 300, server="")], NOW)
        for name, servers, since, found in (("Slurm", [], 2, (100.0, 0, 125, 0, 1)), ("", [], 2, (100.0, 0, 125, 0, 1)), ("Slurm", [], 3, (95.64, 60, 65, 1, 0)), ("", [], 3, (91.32, 125, 0, 1, 0)), ("Slurm", ["n1"], 2, (91.32, 125, 0, 1, 0))):
            with self.subTest(name=name, servers=servers, since=since):
                self.book.write(lambda db: db.execute("INSERT OR REPLACE INTO works VALUES ('p', ?, ?, ?)", (T0 + since * HOUR, T0 + 4 * HOUR, json.dumps({"name": name, "servers": servers, "by": "", "why": ""}))))
                made = self.make(BEGIN, BEGIN)
                [row], had = made["availability"]["servers"], made["troubles"]
                self.assertEqual((row["share"], row["silent_minutes"], row["planned_minutes"], had["number"], had["wanted"]), found)
                self.assertEqual("silent-slurm" in [one["code"] for one in made["missing"]], bool(row["silent_minutes"]))

    def test_slurm_and_its_nodes_off_in_the_same_work(self):
        """The accounting takes them for usable in that time, because nobody told it anything else."""
        cells = day_of()
        cells["up"][2], cells["work"][2] = 0.0, 60.0
        self.book.fill(BEGIN, {"n1": cells}, {"n1": "slurm"})
        self.book.keep_troubles([self.trouble("slurm.down", "slurm", T0 + 2 * HOUR, T0 + 3 * HOUR, server="")], NOW)
        self.book.write(lambda db: db.execute("INSERT INTO works VALUES ('p', ?, ?, ?)", (T0 + 2 * HOUR, T0 + 3 * HOUR, json.dumps({"name": "x", "servers": [], "by": "", "why": ""}))))
        [row] = self.make(BEGIN, BEGIN)["availability"]["servers"]
        self.assertEqual((row["share"], row["planned_minutes"], row["silent_minutes"]), (100.0, 60, 0))

    def test_a_time_with_long_troubles_is_not_called_one_without(self):
        self.days("n1")
        self.days("oss01", kind="storage")
        self.book.keep_troubles([self.trouble("storage.down", "oss01", T0 + HOUR, T0 + 3 * HOUR), self.trouble("server.down", "oss02", T0 + HOUR, T0 + HOUR + 600)], NOW)
        glance = self.make()["glance"]
        self.assertEqual((glance["light"], glance["because"]), ("warn", ["was.storage.down"]))

    def test_the_power_of_some_servers_is_not_that_of_all(self):
        self.days("login1", watts=200.0)
        for name in ("n1", "n2", "n3"):
            self.days(name)
        self.graphs = [(int(T0) + HOUR * hour, {"power": 200.0, "gpu_power": 1000.0 if hour >= 24 else 100.0}) for hour in range(240)]
        made = self.make()
        self.assertEqual((made["power"]["kwh"], made["power"]["from"], made["power"]["days"][0]["kwh"], made["power"]["days"][1]["kwh"]), (220.8, "mixed", 4.8, 24.0))
        self.assertIn({"chapter": "power", "code": "some-meters-gpus", "known": 1, "of": 4}, made["missing"])
        self.graphs = []
        self.assertIn({"chapter": "power", "code": "some-meters", "known": 1, "of": 4}, self.make()["missing"])

    def test_power_is_only_compared_when_as_many_servers_were_measured(self):
        for begin, meters in ((BEGIN - timedelta(days=10), ("n1",)), (BEGIN, ("n1", "n2"))):
            for name in ("n1", "n2", "n3"):
                self.days(name, begin=begin, **({"watts": 100.0} if name in meters else {}))
        self.assertEqual(self.make()["glance"]["kwh"], {"value": 48.0, "before": None})

    def test_a_long_time_does_not_fill_the_memory(self):
        """For every hour of the report the names of all servers were kept twice. For a year of 500 servers that was half a gigabyte."""
        names, days = [f"n{number}" for number in range(100)], 8
        for back in range(days):
            self.book.fill(BEGIN + timedelta(days=back), {name: day_of(watts=400.0) for name in names}, dict.fromkeys(names, "slurm"))
        tracemalloc.start()
        self.addCleanup(tracemalloc.stop)
        made = report.Measured(self.book, BEGIN, BEGIN + timedelta(days=days - 1), lambda *_: [], now=NOW)
        self.assertEqual((made.watts[BEGIN, 0], len(made.watts)), (40000.0, days * 24))
        self.assertLess(tracemalloc.get_traced_memory()[1] / len(names) / days, 2000, "bytes for one server and one day")

    def test_boards_that_stand_under_their_address(self):
        for name in ("n1", "n2"):
            self.days(name)
        for name in ("10.0.1.1", "10.0.1.2"):
            for number in range(10):
                self.book.fill(BEGIN + timedelta(days=number), {name: {"watts": [500.0] * 24}})
        made = self.make()
        self.assertEqual((made["known"]["share"], made["power"]["from"], [row["code"] for row in made["missing"] if row["chapter"] == "power"]), (100.0, "server", []))

    def test_the_size_of_one_server_does_not_weigh_against_servers_without(self):
        self.days("n1", kind="watched", cpu=80.0)
        self.days("n2", kind="watched", cpu=80.0)
        self.days("head", kind="self", cpu=5.0)
        for moment in (NOW, NOW + 60):
            self.book.add([{"name": "head", "kind": "self", "on": True, "about": {"cores": 64}}], moment)
        self.assertEqual(self.make()["glance"]["cpu"]["value"], 55.0)
        for moment in (NOW + 120, NOW + 180):
            self.book.add([{"name": name, "kind": "watched", "on": True, "about": {"cores": 32}} for name in ("n1", "n2")], moment)
        self.assertEqual(self.make()["glance"]["cpu"]["value"], 42.5)

    def test_sizes_that_nobody_knows_are_no_zeros(self):
        self.facts["servers"] = [server("n1"), server("n2", cpu_total=0, mem_total_mb=0), server("n3", cpu_total=0, mem_total_mb=0, measured_size={"cores": 16, "memory_mb": 65536})]
        made = self.make()
        self.assertEqual({key: made["equipment"]["sums"][key] for key in ("servers", "cores", "memory_gb")}, {"servers": 3, "cores": 80, "memory_gb": 576})
        self.assertIn({"chapter": "equipment", "code": "some-sizes", "known": 2, "of": 3}, made["missing"])
        self.facts["servers"] = [server("n2", cpu_total=0, mem_total_mb=0)]
        made = self.make()
        self.assertEqual((made["equipment"]["sums"]["cores"], [row["code"] for row in made["missing"] if row["chapter"] == "equipment"]), (None, ["no-sizes"]))

    def test_a_server_that_falls_again_and_again(self):
        """Every ten minutes it is away for six of them, for five hours. For the hours that is one long fall."""
        moments = [T0 + 60 * minute for minute in range(6 * 60)]
        for moment in moments:
            minute = round((moment - T0) / 60)
            down = 30 <= minute < 330 and minute % 10 < 6
            self.book.add([{"name": "n1", "kind": "slurm", "on": not down, "slurm": "down" if down else "usable"}], moment)
        row = self.make(BEGIN, BEGIN)["availability"]["servers"][0]
        self.assertEqual((row["times"], row["fell"], row["longest_minutes"], row["down_minutes"]), (30, 30, 6, 180))
        self.assertIn("node.often", [row["code"] for row in self.make(BEGIN, BEGIN)["advice"]])

    def test_hours_of_an_older_version_take_the_number_from_the_troubles(self):
        cells = day_of()
        for hour in range(3, 8):
            cells["down"][hour], cells["usable"][hour] = 30.0, 30.0
        self.book.fill(BEGIN, {"n1": cells}, {"n1": "slurm"})
        self.assertEqual(self.make(BEGIN, BEGIN)["availability"]["servers"][0]["times"], 1)
        self.book.keep_troubles([self.trouble("node.down", "n1", T0 + (3 + number / 2) * HOUR, T0 + (3 + number / 2) * HOUR + 900) for number in range(10)], NOW)
        row = self.make(BEGIN, BEGIN)["availability"]["servers"][0]
        self.assertEqual((row["times"], row["fell"], row["longest_minutes"]), (10, 10, 15))

    def test_one_trouble_that_became_worse(self):
        at = T0 + HOUR
        rows = [self.trouble("gpu.hot", "n1", at, at + 1800, title="n1 GPU 88°C"), self.trouble("gpu.hot", "n1 severe", at + 1800, at + 3600, title="n1 GPU 97°C"), self.trouble("gpu.hot", "n1", at + 3600, at + 7200, title="n1 GPU 87°C"),
                self.trouble("gpu.hot", "n1", at + 9 * HOUR, at + 10 * HOUR), self.trouble("gpu.failed", "n2:0 weak", at, None, server="n2"), self.trouble("gpu.failed", "n2:0", at + 60, at + 120, server="n2")]
        self.book.keep_troubles(rows, NOW)
        found = self.make()["troubles"]
        self.assertEqual([(row["kind"], row["title"], row["seconds"], row["place"]) for row in found["rows"] if row["kind"] == "gpu.hot"], [("gpu.hot", "n1 GPU 97°C", 7200, "n1"), ("gpu.hot", "n1", HOUR, "n1")])
        self.assertEqual((found["number"], [row["place"] for row in found["rows"] if row["kind"] == "gpu.failed"]), (3, ["n2:0 weak"]))  # Only the sign of it goes on.
        self.assertNotIn("gpu.failed", [row["code"] for row in self.make()["advice"]])

    def test_one_that_ended_while_d_aquila_was_off(self):
        """Down for three hours on Friday, and D-aquila was off until Monday."""
        since, back = T0 + 20 * HOUR, T0 + 81 * HOUR
        for kind, place in (("node.down", "n1"), ("storage.down", "oss01")):
            self.book.keep_troubles([self.trouble(kind, place, since, None)], since + 600)
            self.book.keep_troubles([self.trouble(kind, place, since, back)], back)
            self.book.keep_troubles([self.trouble(kind, place, since, back)], back + 60)
        self.book.keep_slurm([("n1", since, since + 3 * HOUR, "DOWN", "")])
        rows = {row["server"]: row for row in self.make()["troubles"]["rows"]}
        self.assertEqual((rows["n1"]["seconds"], rows["n1"]["latest"]), (3 * HOUR, None))
        self.assertEqual((rows["oss01"]["seconds"], rows["oss01"]["latest"]), (600, back))
        sheet = next(sheet for sheet in report.sheets_of(self.make(), "ko") if sheet.title == "장애 목록")
        self.assertEqual(sheet.columns[2], ("늦어도 이 시각에는 끝남", "time"))

    def test_an_older_ledger_says_that_it_went_on_until_d_aquila_came_back(self):
        since = T0 + 20 * HOUR
        self.book.keep_troubles([self.trouble("node.down", "n1", since, since + 61 * HOUR)], NOW)
        self.book.keep_slurm([("n1", since, since + 3 * HOUR, "DOWN", "")])
        self.assertEqual(self.make()["troubles"]["seconds"], 3 * HOUR)

    def test_names_that_an_older_version_cut_out_of_a_title(self):
        rows = [("gpu.hot", "n1 severe", "n1 severe"), ("disk.failed", "0x5:3", "gpu02의"), ("disk.failed", "0x6:3", "NFS")]
        self.book.write(lambda db: db.executemany("INSERT INTO troubles VALUES (?, ?, ?, ?, ?, ?, ?, ?)", [(kind, place, T0, T0 + 60, T0, server, "", "") for kind, place, server in rows]))
        self.assertEqual({row["server"] for row in self.make()["troubles"]["rows"]}, {"n1", "gpu02", ""})

    def test_a_storage_server_is_no_node_in_maintenance(self):
        self.facts["servers"] = [server("oss01", kind="storage", condition="warn", state="part"), server("oss02", kind="storage", condition="warn", state="back"), server("n1", condition="warn", state="DRAIN")]
        self.assertEqual([(row["code"], row["urgent"], row["servers"]) for row in self.make()["advice"]], [("storage.part", "now", ["oss01"]), ("node.drained", "soon", ["n1"]), ("storage.back", "soon", ["oss02"])])

    def test_a_storage_that_was_taken_away(self):
        for number in range(10):
            rows = [{"place": "/data", "label": "", "kind": "xfs", "total": 1000.0, "used": 400.0}] + ([{"place": "/old", "label": "", "kind": "xfs", "total": 1000.0, "used": 950.0}] if number < 3 else [])
            self.book.keep_storage(BEGIN + timedelta(days=number), rows)
        made = self.make()
        self.assertEqual(([(row["place"], row["gone"], row["last_day"]) for row in made["storage"]["places"]], made["glance"]["storage_percent"]["value"], made["advice"]), ([("/data", False, "2026-11-10"), ("/old", True, "2026-11-03")], 40.0, []))

    def test_growth_begins_where_the_day_before_ended(self):
        for number in range(-10, 10):
            self.book.keep_storage(BEGIN + timedelta(days=number), [{"place": "/data", "label": "", "kind": "xfs", "total": 1000.0, "used": 500.0 + 10 * number}])
        self.assertEqual([self.make(END - timedelta(days=back), END)["storage"]["places"][0]["growth"] for back in (0, 6, 9)], [10.0, 70.0, 100.0])

    def test_nobody_can_say_that_no_disk_broke(self):
        self.days()
        glance = self.make()["glance"]
        self.assertEqual((glance["disks_failed"]["value"], glance["disks_replaced"]["value"]), (None, None))
        self.facts["disks"] = [{"id": "oss01", "name": "oss01", "slots": [bay(1)]}]
        self.assertIsNone(self.make()["glance"]["disks_failed"]["value"])  # Those of today. Nobody looked at that time.
        self.book.keep_disks(self.facts["disks"], T0 + 9 * 86400)
        made = self.make()
        self.assertEqual((made["glance"]["disks_failed"]["value"], [row["since"] for row in made["missing"] if row["code"] == "disks-later"]), (0, ["2026-11-10"]))
        self.assertIsNone(self.make(BEGIN - timedelta(days=30), BEGIN - timedelta(days=1))["glance"]["disks_failed"]["value"])

    def test_the_time_before_is_not_compared_with_half_a_day(self):
        self.days(begin=BEGIN - timedelta(days=10), number=21, watts=100.0)
        self.facts["price"] = 100.0
        for number in range(-10, 10):
            self.book.keep_jobs(BEGIN + timedelta(days=number), {"rows": [["alice", "lab", "cpu", "completed", 1, 60, 60, 0, 0, 1]]})
            self.book.keep_storage(BEGIN + timedelta(days=number), [{"place": "/", "label": "", "kind": "xfs", "total": 1000.0, "used": 500.0 + number}])
        whole, part = self.make()["glance"], self.make(now=ledger.start_of(END, SEOUL) + HOUR)["glance"]
        sums = ("troubles", "trouble_seconds", "jobs", "cpu_hours", "kwh", "money", "storage_growth")
        self.assertNotIn(None, [whole[name]["before"] for name in sums])
        self.assertEqual({part[name]["before"] for name in sums}, {None})
        self.assertEqual(part["availability"]["before"], 100.0)

    def test_nobody_knows_whether_it_was_on(self):
        cells = day_of()
        cells["up"][2:], cells["off"][2:] = [None] * 22, [None] * 22
        self.book.fill(BEGIN, {"n1": cells}, {"n1": "slurm"})
        there = self.make()["availability"]
        self.assertEqual((there["on"], there["servers"][0]["on"], there["servers"][0]["usable"]), (None, None, 100.0))

    def test_new_is_only_what_came_later_than_the_first_of_its_kind(self):
        old, begin = BEGIN - timedelta(days=100), BEGIN + timedelta(days=2)
        self.days("n1", begin=old, number=1)
        for name, kind, later in (("w1", "watched", 0), ("oss01", "storage", 0), ("head", "self", 1), ("w2", "watched", 4), ("n2", "slurm", 0)):
            self.days(name, begin=begin + timedelta(days=later), number=1, kind=kind)
        self.assertEqual([row["server"] for row in self.make()["changes"]["new"]], ["n2", "w2"])

    def test_the_graphs_are_older_than_the_record_of_the_servers(self):
        self.days(begin=BEGIN + timedelta(days=4), number=6)
        self.graphs = [(T0 + hour * HOUR, {"cpu": 20.0}) for hour in range(240)]
        self.assertEqual([(row["code"], row["since"]) for row in self.make()["missing"] if row["chapter"] == "availability"], [("known-later", "2026-11-05")])

    def test_a_mean_of_few_servers_says_so(self):
        self.days("n1", cpu=50.0, gpu=20.0)
        self.days("n2")
        for moment in (NOW, NOW + 60):
            self.book.add([{"name": name, "kind": "slurm", "on": True, "about": {"gpus": 8}} for name in ("n1", "n2")], moment)
        self.assertLessEqual({("some-servers", 1, 2), ("some-gpus", 1, 2)}, {(row["code"], row.get("known"), row.get("of")) for row in self.make()["missing"]})

    def test_one_day_is_not_a_good_month(self):
        self.days(begin=BEGIN + timedelta(days=9), number=1)
        self.days("n2", begin=BEGIN + timedelta(days=9), number=1)
        made = self.make()
        self.assertEqual((made["glance"]["light"], made["glance"]["enough"], made["availability"]["share"], made["known"]["share"]), (None, False, 100.0, 10.0))
        self.assertIn({"chapter": "availability", "code": "little-time", "percent": 10}, made["missing"])

    def test_a_server_that_came_later_was_watched_all_its_time(self):
        self.days("n1")
        self.days("n2", begin=BEGIN + timedelta(days=5), number=5)
        self.assertEqual(self.make()["known"]["share"], 100.0)

    def test_a_server_to_sign_in_that_slurm_lists(self):
        self.book.fill(BEGIN, {"login1": {**day_of(), "usable": [0.0] * 24, "down": [60.0] * 24}, "n1": day_of()}, {"login1": "watched", "n1": "slurm"})
        there = {row["server"]: row for row in self.make(BEGIN, BEGIN)["availability"]["servers"]}
        self.assertEqual((there["login1"]["share"], there["login1"]["usable"], there["login1"]["down_minutes"], there["n1"]["usable"]), (100.0, None, 0, 100.0))

    def test_the_first_sheet_shows_each_number_in_its_way(self):
        self.days(cpu=50.0)
        sheet = report.sheets_of(self.make(), "ko")[0]
        self.assertEqual([(row[0], kind) for row, kind in zip(sheet.rows, sheet.kinds)], [("가동률 (%)", "percent"), ("장애 건수", "whole"), ("장애 시간의 합 (시간)", "number"), ("평균 CPU 사용률 (%)", "percent"), ("보증이 끝났거나 90일 안에 끝나는 장비", "whole")])
        self.assertIn('<c r="B2" s="6"><v>100.0</v></c>', report.sheet_xml(sheet, SEOUL))

    def test_the_mail_calls_the_power_of_the_cards_by_its_name(self):
        self.days()
        self.graphs = [(int(T0) + HOUR * hour, {"gpu_power": 1000.0}) for hour in range(240)]
        made = self.make()
        text = report.short_form(made, None, "Demo", "ko")[1]
        for words in ("- GPU 전력량 (kWh): 240.0", "급히 할 일은 없습니다.", "서버 전체의 전력을 알 수 없어서 GPU의 전력만 더했습니다."):
            self.assertIn(words, text)
        sheets = {sheet.title: sheet for sheet in report.sheets_of(made, "ko")}
        self.assertEqual((sheets["날짜별 전력"].columns[1][0], sheets["날짜별 전력"].columns[3][0]), ("GPU 전력량 (kWh)", "한 시간 평균의 최고 (W)"))
        self.assertIn(["저장 공간을 잰 기록이 없습니다."], sheets["알 수 없었던 것"].rows)
        self.assertIn("no-gpu-numbers", [row["code"] for row in made["missing"]])  # They use power, so they are there.

    def test_the_other_kinds_say_what_is_missing_of_theirs(self):
        self.days()
        self.graphs = [(int(T0) + HOUR * hour, {"gpu_power": 1000.0}) for hour in range(240)]
        made = self.make()
        disks, power = "디스크 하나하나의 상태는 알 수 없습니다.", "서버 전체의 전력을 알 수 없어서"
        for which, theirs, others in (("usage", "저장 공간을 잰 기록이 없습니다.", (disks, power)), ("devices", disks, ("저장 공간을 잰 기록이 없습니다.", power))):
            sheet, = [sheet for sheet in report.sheets_of(made, "ko", which) if sheet.title == "알 수 없었던 것"]
            text = " ".join(reason for reason, in sheet.rows)
            self.assertIn(theirs, text)
            for other in others:
                self.assertNotIn(other, text, which)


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
            trouble("service.failed", "n4:lldpd.service weak", "n4"), {**trouble("storage.down", "* folder /data", ""), "title": "서버 3대에서 /data 연결 안 됨", "detail": "n5, n6, n7 · 빠져 있습니다."},
            trouble("part.failed", "n6:memory errors", "n6"), trouble("part.failed", "n7:memory errors weak", "n7"), trouble("part.failed", "n8:memory size weak", "n8"), trouble("part.failed", "n9:memory:DIMM A7", "n9"), trouble("part.failed", "n9:memory errors", "n9", ledger.start_of(END, SEOUL) + 900),
            trouble("link.down", "n8:mlx5_0/1 errors weak", "n8"), {**trouble("link.down", "*1798070400:Ethernet errors weak", ""), "title": "서버 3대의 네트워크 연결에 전송 오류가 늘고 있음", "detail": "n5, n6, n7 · 많을 때는"},
            *({**trouble(kind, "n4", "n4", ledger.start_of(END, SEOUL) + hour * 3600 + 900), "since": ledger.start_of(END, SEOUL) + hour * 3600} for kind in ("server.restarted", "memory.out") for hour in range(3)),
        ], NOW)
        cut = ledger.start_of(END, SEOUL)
        self.book.write(lambda db: db.executemany("INSERT INTO gear VALUES (?, ?, ?)", [(END.isoformat(), f"gear:{name}", json.dumps({"ok": 9.0, "load": [810.0, 9.0, most]})) for name, most in (("ups-full", 91), ("pdu-full", 85), ("ups-old", 40))]))
        self.facts |= {
            "gear": [
                device("silent", reach="silent", level="unknown"), device("broken", level="bad", parts=[of_a_device("fan", "팬 1", "bad")]), device("sick", level="warn", parts=[of_a_device("temperature", "온도", "warn", "온도가 높음")]), device("fine"),
                device("ups-old", "ups", level="warn", parts=[of_a_device("battery", "배터리", "warn", "배터리를 교체할 때")]), device("ups-cuts", "ups", cuts=[[cut + hour * 3600, cut + hour * 3600 + 9] for hour in range(3)]), device("ups-full", "ups"), device("pdu-full", "pdu"),
            ],
            "services": [{"id": name, "name": name, "state": state, "until": until, "certificate": True} for name, state, until in (("portal", "bad", None), ("wiki", "ok", NOW + 86400), ("mail", "ok", NOW + 90 * 86400))],
            "tasks": [{"id": name, "name": name, "state": state} for name, state in (("backup", "late"), ("copy", "failed"), ("clean", "ok"), ("later", "new"))],
            "servers": [server("n1", condition="down"), server("n2", condition="warn"), server("n3"), server("oss01", kind="storage", condition="warn", state="part"), server("oss02", kind="storage", condition="warn", state="back")], "different": ["n3"], "alarms": False,
            "disks": [{"name": "oss01", "slots": [bay(1, "failed"), bay(2, "warn"), bay(3), bay(4, "empty")]}], "hidden": ["n3"],
            "pools": [{"server": "n1", "name": state, "last": None, "damaged": None, "state": state} for state in ("damaged", "repaired", "differs", "unchecked", "ok", "unknown")],
            "hardware": {"health": [{"server": "n1", "part": "fan", "name": "Fan 1", "level": "bad", "why": ""}, {"server": "n1", "part": "disk", "name": "Disk 1", "level": "bad", "why": ""}, {"server": "n2", "part": "memory", "name": "B3", "level": "warn", "why": ""}]},
            "warranty": {"servers": [{"name": "n1", "label": "n1", "tag": "ABC1234", "until": "2026-10-01", "days": -40}, {"name": "n2", "label": "n2", "tag": "", "until": "2026-12-01", "days": 20}, {"name": "n3", "label": "n3", "tag": "", "until": "2028-12-01", "days": 800}], "others": []},
        }
        self.assertEqual(self.codes(), [
            ("gear.down", "now", ["silent"]), ("gear.bad", "now", ["broken"]), ("disk.failed", "now", ["oss01 #1"]), ("pool.damaged", "now", ["n1 damaged"]), ("part.bad", "now", ["n1 Fan 1"]), ("gpu.failed", "now", ["n1"]), ("memory.failed", "now", ["n6"]), ("node.down", "now", ["n1"]), ("folder.missing", "now", ["n5, n6, n7"]), ("service.down", "now", ["portal"]), ("task.bad", "now", ["backup", "copy"]), ("storage.part", "now", ["oss01"]), ("storage.full", "now", ["/full"]),
            ("storage.soon", "soon", ["/soon"]), ("storage.grows", "soon", ["/grows"]), ("disk.warn", "soon", ["oss01 #2"]), ("pool.mended", "soon", ["n1 differs", "n1 repaired"]), ("disk.hidden", "soon", ["n3"]), ("part.warn", "soon", ["n2 B3"]), ("memory.wrong", "soon", ["n7", "n8"]), ("node.often", "soon", ["n1"]), ("server.restarted", "soon", ["n4"]), ("service.failed", "soon", ["n4"]), ("memory.out", "soon", ["n4"]), ("node.drained", "soon", ["n2"]), ("storage.back", "soon", ["oss02"]), ("gpu.hot", "soon", ["n1"]), ("room.hot", "soon", []), ("ups.old", "soon", ["ups-old"]), ("ups.cuts", "soon", ["ups-cuts"]), ("ups.full", "soon", ["ups-full"]), ("pdu.full", "soon", ["pdu-full"]), ("gear.warn", "soon", ["sick"]), ("link.down", "soon", ["n2"]), ("link.errors", "soon", ["n8"]), ("link.errors", "soon", ["n5, n6, n7"]), ("service.certificate", "soon", ["wiki"]), ("warranty.over", "soon", ["n1"]), ("alarms.none", "soon", []),
            ("warranty.ends", "plan", ["n2"]), ("pool.unchecked", "plan", ["n1 unchecked"]), ("gpu.idle", "plan", ["n1"]), ("versions.differ", "plan", ["n3"]),
        ])
        # With other limits for the alarms, the report speaks of these. The kept numbers stay the same.
        chosen = {"limits": alerts.Limits(gpu=95, storage=60)}
        self.assertEqual([row for row in self.codes(**chosen) if row[0].startswith(("storage.full", "storage.soon", "storage.grows", "gpu.hot"))], [("storage.full", "now", ["/full"]), ("storage.full", "now", ["/soon"]), ("storage.full", "now", ["/grows"])])
        made = self.make(**chosen)
        self.assertEqual((made["power"]["heat"]["limit"], made["power"]["heat"]["hot_hours"], made["storage"]["limit"]), (95, 0, 60))
        self.assertEqual(self.make(limits=alerts.Limits(gpu=50))["power"]["heat"]["hot_hours"], 72)
        made = self.make()
        # Ten days are too few to say that something is short, see tests/test_capacity.py.
        self.assertEqual({rule.code for rule in report.RULES} - {"room.short", "room.tight", "room.other"}, {row["code"] for row in made["advice"]})
        self.assertEqual((made["glance"]["light"], made["glance"]["because"][0], made["storage"]["disks"]["count"]), ("bad", "gear.down", 3))
        self.assertFalse([row for row in made["advice"] if "{" in row["what"] + row["why"]])
        # Months later nobody can say what was broken then, only what the numbers of that time say.
        self.assertEqual([code for code, *_ in self.codes(now=NOW + 60 * 86400)], ["storage.full", "storage.soon", "storage.grows", "node.often", "server.restarted", "memory.out", "gpu.hot", "room.hot", "ups.cuts", "ups.full", "pdu.full", "gpu.idle"])

    def test_parts_that_were_never_fine_stand_apart(self):
        """A power supply that nobody plugged in is nothing to do, but the report may not say that all parts are fine."""
        self.facts["hardware"] = {"health": [], "noted": [{"server": "n1", "part": "power", "name": "PSU 1", "level": "note", "why": "전원이 들어오지 않음"}], "looked": 1, "unknown": 0}
        made = self.make()
        self.assertEqual((made["hardware"]["noted"][0]["name"], made["glance"]["parts_bad"]["value"], [row["code"] for row in made["advice"] if row["code"].startswith("part")]), ("PSU 1", 0, []))
        for which in ("whole", "devices"):
            sheet, = [one for one in report.sheets_of(made, "ko", which) if one.title == "부품 상태"]
            self.assertEqual(sheet.rows, [["n1", "PSU 1", "참고", "전원이 들어오지 않음"]])
        self.assertIsNone(self.make(now=NOW + 60 * 86400)["hardware"]["noted"])

    def test_only_bays_with_a_disk_count(self):
        """Of a server that is off nobody knows which bays are empty."""
        found = report.disks_now([{"name": "oss01", "slots": [bay(0), bay(1, "unknown"), bay(2, "unknown", model="", serial=""), bay(3, "empty")]}])
        self.assertEqual((found["count"], found["states"]["unknown"]), (2, 1))

    def test_the_most_worn_ssd_comes_first(self):
        ssd = lambda slot, worn, **more: {**bay(slot, "warn" if (worn or 0) >= 90 else "ok"), "ssd": True, "worn": worn, **more}  # noqa: E731
        self.facts["disks"] = [{"name": "gpu02", "slots": [ssd(1, 40), ssd(2, 97), bay(3), ssd(4, None)]}, {"name": "gpu01", "slots": [ssd(0, 40, called="nvme0n1"), bay(5, "empty")]}]
        made = self.make()
        found = made["storage"]["disks"]
        self.assertEqual(([(row["name"], row["slot"], row["worn"]) for row in found["worn"]], [(row["name"], row["slot"]) for row in found["worn_unknown"]]), ([("gpu02", 2, 97), ("gpu01", "nvme0n1", 40), ("gpu02", 1, 40)], [("gpu02", 4)]))
        for which in ("whole", "devices"):
            sheet, = [one for one in report.sheets_of(made, "ko", which) if one.title == "SSD 수명"]
            self.assertEqual([row[:3] for row in sheet.rows], [["gpu02", "2", 97], ["gpu01", "nvme0n1", 40], ["gpu02", "1", 40], ["gpu02", "4", None]])

    def test_ssds_of_which_nobody_knows_the_life(self):
        """Otherwise it looks as if there were none, or as if all were well."""
        self.facts["disks"] = [{"name": "n1", "slots": [{**bay(slot), "ssd": True} for slot in (0, 1)]}]
        sheet, = [one for one in report.sheets_of(self.make(), "ko") if one.title == "SSD 수명"]
        self.assertEqual([row[:3] for row in sheet.rows], [["n1", "0", None], ["n1", "1", None]])

    def test_a_report_about_long_ago_does_not_speak_of_today(self):
        self.days()
        self.facts |= {
            "disks": [{"name": "oss01", "slots": [bay(1, "failed")]}], "servers": [server("n1")],
            "hardware": {"events": [], "health": [{"server": "n1", "part": "fan", "name": "Fan 1", "level": "bad", "why": ""}], "inventory": []},
            "warranty": {"servers": [{"name": "n1", "label": "n1", "tag": "", "until": "2026-10-01", "days": -40}], "others": []}, "pools": [{"server": "n1", "name": "tank", "last": None, "damaged": 1, "state": "damaged"}],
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
        self.assertEqual((made["advice"], made["glance"]["light"], made["glance"]["enough"]), ([], "good", True))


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

    def test_a_part_that_was_exchanged(self):
        self.days("gpu07")
        self.book.write(lambda db: db.executemany("INSERT INTO swaps VALUES (?, 'gpu07', ?, ?, ?, ?, ?, ?)", [
            (T0 + HOUR, "power", "PSU 2", "PWR-2400", "NEW1", "OLD1", "PWR-2000"), (T0 + 2 * HOUR, "memory", "A1", "", "NEW2", "", ""), (T0 - HOUR, "memory", "A1", "", "EARLY", "", ""),
        ]))
        made = self.make()
        self.assertEqual([row["serial"] for row in made["changes"]["parts"]], ["NEW1", "NEW2"])
        for reader, title, words in (("ko", "서버의 변화", ["전원 장치 교체: PSU 2", "메모리 교체: A1"]), ("en", "Changes of the servers", ["Power supply replaced: PSU 2", "Memory replaced: A1"])):
            cells = Excel.read(self, report.excel(made, reader, SEOUL))[title]
            rows = [[cells.get(f"{column}{row}") for column in "CDE"] for row in range(2, 9) if str(cells.get(f"E{row}", "")).find("NEW") >= 0]
            self.assertEqual(rows, [[words[0], "PWR-2000 (OLD1)", "PWR-2400 (NEW1)"], [words[1], None, "NEW2"]])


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
        self.assertEqual({value for place, value in sheets["사용자별 작업"].items() if place[0] == "A" and place != "A1"}, {"=1+1", strange[1], "@SUM(A1)", "-2", "_x005F_x0041_", "가" * 64, "a\nb\tc", None})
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

    def test_one_that_was_made_before_its_last_day_was_over(self):
        """Somebody looks at this month shortly before it ends. What goes out right after midnight has to have all of it."""
        today = [END]
        maker = report.Maker(lambda begin, end, tell: {"over": end < today[0]}, lambda: today[0])
        self.assertEqual(self.ask(maker, BEGIN, END), {"state": "ready", "share": 0.0, "step": "waiting", "report": {"over": False}})
        today[0] = END + timedelta(days=1)
        self.assertEqual([self.ask(maker, BEGIN, END)["report"] for _ in range(2)], [{"over": True}, {"over": True}])

    def test_what_went_wrong_is_said(self):
        def broken(*_):
            raise RuntimeError("no luck")

        with self.assertLogs("uvicorn.error", "ERROR"):
            self.assertEqual(self.ask(report.Maker(broken, lambda: NOW_DAY), BEGIN, END), {"state": "failed", "share": 0.0, "step": "waiting", "why": "no luck"})

    def test_a_server_without_a_process_left_makes_it_later(self):
        """This report would have been 'being made' until somebody restarted D-aquila."""
        maker = report.Maker(lambda begin, end, tell: {"n": 1}, lambda: NOW_DAY)
        with mock.patch.object(threading.Thread, "start", side_effect=RuntimeError("can't start new thread")), self.assertRaises(RuntimeError):
            maker.ask(BEGIN, END)
        self.assertEqual(self.ask(maker, BEGIN, END)["report"], {"n": 1})


NOW_DAY = date(2026, 11, 11)


class TextTests(Case):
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
            "RUNTIME_CONFIG": self.config, "LEDGER": self.book, "REPORTS": self.maker, "MONTHLY": report_mail.Mails(self.book, lambda: report_mail.wanted(d_aquila.report_settings()), lambda *_: None), "server_day": lambda: NOW_DAY,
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
        self.assertIsNone(answer["first_day"])
        self.days(cpu=50.0)
        self.assertEqual(self.ask("GET", "/api/report/settings").json()["first_day"], "2026-11-01")  # So the page starts with this month and not with an empty one.
        # Whoever switches it on waits for the next first of the month.
        self.assertIsNone(d_aquila.MONTHLY.due("whole", time.time()))
        self.assertRegex(self.book.fact("report_sent"), r"^\d{4}-\d\d$")
        self.assertEqual((answer["mails"]["whole"], answer["mails"]["check"]["when"]), ({"when": "month", "hour": 8, "to": []}, "off"))

    def test_a_table_of_mails(self):
        body = {"recipients": ["a@example.com"], "mails": {"check": {"when": "day", "hour": 7, "to": ["b@example.com", "b@example.com"]}, "usage": {"when": "week"}}}
        answer = self.ask("POST", "/api/report/settings", json=body).json()
        self.assertEqual((answer["mails"]["check"], answer["mails"]["usage"]["when"], answer["monthly"]), ({"when": "day", "hour": 7, "to": ["b@example.com"]}, "week", False))
        for wrong, status in (({"devices": {"when": "day"}}, 400), ({"check": {"when": "day", "hour": 24}}, 422), ({"check": {"when": "never"}}, 422), ({"other": {}}, 422), ({"check": {"to": ["nobody"]}}, 400)):
            self.assertEqual(self.ask("POST", "/api/report/settings", json={**body, "mails": wrong}).status_code, status, wrong)
        # Only the kind that goes out needs people. With a list of its own the common one can be empty.
        self.assertEqual(self.ask("POST", "/api/report/settings", json={"mails": {"check": {"when": "day"}}}).status_code, 400)
        self.assertEqual(self.ask("POST", "/api/report/settings", json={"mails": {"check": {"when": "day", "to": ["b@example.com"]}, "usage": {}}}).status_code, 200)
        # A kind that is not named stays as it is.
        answer = self.ask("POST", "/api/report/settings", json={"recipients": ["a@example.com"], "mails": {"devices": {"when": "month"}}}).json()
        self.assertEqual((answer["mails"]["devices"]["when"], answer["mails"]["check"]), ("month", {"when": "day", "hour": 8, "to": ["b@example.com"]}))
        # A page that was open during the update knows only the old switch. The other kinds stay as they are.
        answer = self.ask("POST", "/api/report/settings", json={"monthly": True, "recipients": ["a@example.com"]}).json()
        self.assertEqual((answer["mails"]["whole"]["when"], answer["mails"]["check"]["when"]), ("month", "day"))

    def test_one_mail_of_each_kind_to_try(self):
        self.days(cpu=50.0)
        with mock.patch.object(messages, "mail_ready", return_value=True), mock.patch.object(messages, "send_mail") as send, mock.patch.dict(d_aquila.INSPECTED, clear=True):
            for kind, start, files in (("check", "[", []), ("devices", "[D-aquila] ", ["D-aquila-devices-2026-11-11.xlsx"]), ("usage", "[D-aquila] ", ["D-aquila-usage-2026-10.xlsx"])):
                answer = self.ask("POST", "/api/report/test", json={"recipients": ["a@example.com"], "kind": kind, "language": "en"})
                self.assertEqual(answer.json(), {"sent": True, "partly": False, "detail": "a@example.com"}, kind)
                _, to, subject, text, more = send.call_args.args
                self.assertEqual((to, subject.startswith(start), list(more or [])), (["a@example.com"], True, files), kind)
                self.assertFalse([char for char in subject + text if "가" <= char <= "힣"], text)
                self.assertLessEqual(words(text), shown(send.call_args.kwargs["drawn"]), kind)
        with mock.patch.object(d_aquila, "send_report") as send:  # An inspection to try looks back from today, and not from the first of last month.
            self.ask("POST", "/api/report/test", json={"recipients": ["a@example.com"], "kind": "check"})
        self.assertEqual(send.call_args.args[2:4], (NOW_DAY, NOW_DAY))

    def test_the_file_of_each_kind(self):
        self.days(cpu=50.0)
        for kind, name, there, away in (("devices", "D-aquila-devices-2026-11-10.xlsx", "모델별 합", "요약"), ("usage", "D-aquila-usage-2026-11-01-2026-11-10.xlsx", "서버별 사용률", "장비")):
            self.facts["servers"] = [server("n1")]
            answer = self.ask("GET", f"/api/report.xlsx?begin=2026-11-01&end=2026-11-10&kind={kind}")
            self.assertIn(name, answer.headers["content-disposition"])
            answer.read()
            with zipfile.ZipFile(io.BytesIO(answer.content)) as file:
                names = [sheet.get("name") for sheet in ElementTree.fromstring(file.read("xl/workbook.xml")).iter(f"{SHEET}sheet")]
            self.assertEqual((there in names or language.say(there, "en") in names, away in names or language.say(away, "en") in names), (True, False), names)
        self.assertEqual(self.ask("GET", "/api/report.xlsx?begin=2026-11-01&end=2026-11-10&kind=other").status_code, 422)

    def test_a_mail_to_try(self):
        body = {"recipients": ["a@example.com"]}
        self.assertEqual(self.ask("POST", "/api/report/test", json=body).json()["sent"], False)
        with mock.patch.object(messages, "mail_ready", return_value=True), mock.patch.object(messages, "send_mail") as send:
            self.assertEqual(self.ask("POST", "/api/report/test", json=body).json(), {"sent": True, "partly": False, "detail": "a@example.com"})
        _, to, subject, text, files = send.call_args.args
        self.assertEqual((to, subject.startswith("[D-aquila] "), list(files), next(iter(files.values()))[:2]), (["a@example.com"], True, ["D-aquila-report-2026-10.xlsx"], b"PK"))
        self.assertLessEqual(words(text), shown(send.call_args.kwargs["drawn"]))

    def test_a_mail_leads_to_the_reports(self):
        """Only when somebody wrote down under which address people reach D-aquila."""
        with mock.patch.object(messages, "mail_ready", return_value=True), mock.patch.object(messages, "send_mail") as send:
            for page, there in (("", False), ("https://aquila:8443/#old", True)):
                with mock.patch.dict(d_aquila.RUNTIME_CONFIG["alert_channels"], page_url=page):
                    self.ask("POST", "/api/report/test", json={"recipients": ["a@example.com"]})
                self.assertEqual(("리포트 열기: https://aquila:8443/#report" in send.call_args.args[3], 'href="https://aquila:8443/#report"' in send.call_args.kwargs["drawn"]), (there, there), page)

    def test_a_mail_to_try_that_some_got(self):
        """The mail server refuses one address for good. The others have the mail, so the way works again."""
        body = {"recipients": ["a@example.com", "gone@example.com"]}
        with mock.patch.object(messages, "mail_ready", return_value=True), mock.patch.object(messages, "send_mail") as send, mock.patch.object(d_aquila.MONTHLY, "works_again") as works:
            send.side_effect = messages.SendError("no")
            self.assertEqual((self.ask("POST", "/api/report/test", json=body).json(), works.called), ({"sent": False, "detail": "no"}, False))
            send.side_effect = messages.PartlySent("gone@example.com")
            self.assertEqual((self.ask("POST", "/api/report/test", json=body).json(), works.called), ({"sent": True, "partly": True, "detail": "gone@example.com"}, True))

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
        for name, value in {"every_server": lambda: {"nodes": []}, "LEDGER": mock.Mock(zone=SEOUL, names=dict)}.items():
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

    def test_a_board_known_only_by_its_address_is_no_other_server(self):
        line = lambda instance, watts: {"metric": {"instance": instance}, "values": [[T0 + HOUR, str(watts)]]}
        name = {"metric": {"instance": "n1:9100", "nodename": "n1"}, "value": [0, "1"]}
        air = {"ipmi_temperature_celsius": [line("10.0.1.1", 22)]}
        with mock.patch.object(d_aquila, "BOARDS_AT", {"servers": {}}):
            with mock.patch.object(d_aquila, "prometheus", answers({"node_uname_info": [name], "ipmi_dcmi": [line("10.0.1.1", 500), line("n1:9100", 495)], **air})):
                found = d_aquila.past_of_prometheus(BEGIN)
            self.assertEqual((list(found), found["n1"]["watts"][0]), (["n1"], 495))
            # Where the servers have no meter, the boards are the only ones who know the power.
            with mock.patch.object(d_aquila, "prometheus", answers({"node_uname_info": [name], "ipmi_dcmi": [line("10.0.1.1", 500)], **air})):
                self.assertEqual(d_aquila.past_of_prometheus(BEGIN)["10.0.1.1"]["watts"][0], 500)

    def test_the_graphs_know_the_watts(self):
        with tempfile.TemporaryDirectory() as folder:
            history = metrics_history.History(Path(folder) / "m.sqlite3")
            with mock.patch.object(history, "of_servers", return_value=[(int(T0) + 300 * number, {"server_cpu": 10.0, "watts:n1": 100.0 + 100 * number}) for number in range(3)]), mock.patch.object(d_aquila, "HISTORY", history), mock.patch.object(d_aquila.socket, "gethostname", return_value="head.example.com"):
                found = d_aquila.past_of_graphs(BEGIN)
        self.assertEqual((found["n1"]["watts"][0], found["n1"]["watts_max"][0], found["n1"]["watts"][1]), (200.0, 300.0, None))
        self.assertEqual((found["head"]["up"][0], found["head"]["cpu"][0]), (15.0, 10.0))
        self.assertEqual(found["head"]["seen"][0], 15.0)  # Without this nobody counts it.

    def test_a_server_that_is_off_for_weeks_keeps_its_name(self):
        with tempfile.TemporaryDirectory() as folder:
            book = ledger.Ledger(Path(folder) / "l.sqlite3", SEOUL)
            self.addCleanup(book.close)
            asked, here = [], [{"metric": {"instance": "10.0.0.1:9100", "nodename": "n1"}, "value": [0, "1"]}]
            gone = [{"metric": {"instance": "10.0.0.3:9100", "nodename": "n3.example.org"}, "value": [0, "1"]}]

            def prometheus(path, params):
                asked.append(params["query"])
                return {"result": (here + gone if "30d" in params["query"] else here) if "node_uname_info" in params["query"] else []}

            with mock.patch.object(d_aquila, "LEDGER", book), mock.patch.object(d_aquila, "prometheus", prometheus), mock.patch.object(d_aquila, "prom_series_value", return_value=[]), mock.patch.object(d_aquila, "hardware_servers", return_value=[]), mock.patch.object(d_aquila, "IS_WINDOWS", False):
                self.assertNotIn("10.0.0.3", d_aquila.hardware_names())
                for _ in range(3):
                    d_aquila.ledger_servers()
                self.assertEqual({host: name for host, name in d_aquila.hardware_names().items() if host.startswith("10.0.0.")}, {"10.0.0.1": "n1", "10.0.0.3": "n3"})
            self.assertEqual(sum("30d" in query for query in asked), 1)

    def test_what_the_ledger_hears_of_a_server(self):
        of = lambda name, **more: {"name": name, "kind": "slurm", "state": "IDLE", "condition": "idle", "on": True, "gpus": [], "gpu_total": 0, "gpu_alloc": 0, "cpu_usage_percent": 5.0, "memory_usage_percent": 6.0, "watts": None, "watts_from": "", "vendor": "", "model": "", "serial": "", "gpu_model": "", "versions": {}, "cpu_total": 0, "mem_total_mb": 0, **more}
        servers = [of("n1", cpu_total=64), of("login1", state="MONITORED", condition="watched"), of("w1", kind="watched", state="MONITORED", measured_size={"cores": 32, "memory_mb": 64000})]
        with mock.patch.object(d_aquila, "hardware_servers", return_value=servers), mock.patch.object(d_aquila, "hardware_names", return_value={}), mock.patch.object(d_aquila, "names_in_prometheus", return_value=None), mock.patch.object(d_aquila, "LEDGER", mock.Mock(names=dict, read=lambda *_: [])):
            rows = d_aquila.ledger_servers()
            with mock.patch.object(d_aquila, "away_on_purpose", return_value=lambda name: name == "w1"):
                at_work = [row["name"] for row in d_aquila.ledger_servers() if row["work"]]
        self.assertEqual([(row["name"], row["kind"], row["slurm"], row["about"]["cores"], row["about"]["memory_mb"]) for row in rows], [("n1", "slurm", "usable", 64, None), ("login1", "watched", None, None, None), ("w1", "watched", None, 32, 64000)])
        self.assertEqual(at_work, ["w1"])

    def test_how_full_a_storage_was_is_counted_as_today(self):
        """The file system has 1000, of which 50 are kept for root. Every day 10 more are used."""
        disk = {"mountpoint": "/home", "label": "", "fstype": "ext4", "total_bytes": 1000, "used_bytes": 500, "free_bytes": 450}
        own = d_aquila.socket.gethostname().split(".")[0]
        at = lambda number: ledger.start_of(BEGIN + timedelta(days=number + 1), SEOUL) - 60
        line = lambda *values: [{"metric": {"instance": "10.0.0.1:9100", "mountpoint": "/home"}, "values": [[at(number), str(value)] for number, value in enumerate(values)]}]
        prometheus = answers({"filesystem_size": line(1000, 1000, 1000), "filesystem_free": line(530, 520, "NaN"), "filesystem_avail": line(480, 470, 460)})
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(d_aquila, "every_disk", return_value=[disk]), mock.patch.object(d_aquila, "hardware_names", return_value={"10.0.0.1": own}), mock.patch.object(d_aquila, "prometheus", prometheus), mock.patch.object(d_aquila, "storage_view", return_value={"filesystems": [], "servers": []}), mock.patch.object(d_aquila, "HISTORY", metrics_history.History(Path(folder) / "m.sqlite3")):
            self.assertEqual([(row["total"], row["used"], row["size"]) for row in d_aquila.storage_now()], [(950, 500, 1000)])
            found = d_aquila.past_of_storage(BEGIN, BEGIN + timedelta(days=2))
        self.assertEqual([(day.day, rows[0]["total"], rows[0]["used"]) for day, rows in sorted(found.items())], [(1, 950, 470), (2, 950, 480)])

    def test_an_hour_stays_where_it_was_when_the_clock_changes(self):
        zone, day = ZoneInfo("America/New_York"), date(2026, 3, 8)
        at = lambda hour: datetime(2026, 3, 8, hour, tzinfo=zone).timestamp() + HOUR
        prometheus = answers({"node_uname_info": [{"metric": {"instance": "n1:9100", "nodename": "n1"}, "value": [0, "1"]}], "node_memory": [{"metric": {"instance": "n1:9100"}, "values": [[at(1), "10"], [at(23), "50"]]}]})
        with mock.patch.object(d_aquila, "prometheus", prometheus), mock.patch.object(d_aquila, "LEDGER", mock.Mock(zone=zone, names=dict)):
            line = d_aquila.past_of_prometheus(day)["n1"]["memory"]
        self.assertEqual((line[1], line[22], line[23]), (10.0, None, 50.0))


if __name__ == "__main__":
    unittest.main()
