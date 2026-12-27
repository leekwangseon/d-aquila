"""Checks of the chapter "달마다": a month has to say the same in the report of the year as in its own."""

from __future__ import annotations

import json
import random
import shutil
import subprocess
import unittest
from datetime import date, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from backend import ledger, report
from tests.test_report import HOUR, SEOUL, Case, bay, day_of


ROOT = Path(__file__).resolve().parents[1]
FIRST, LAST = date(2026, 1, 1), date(2026, 5, 31)
NOW = ledger.start_of(date(2026, 6, 3), SEOUL) + 5 * HOUR
WHOLE = [(date(2026, month, 1), date(2026, month + 1, 1) - timedelta(days=1)) for month in range(1, 6)]
# What a row is called in the numbers of the report itself.
GLANCED = {"availability": "availability", "troubles": "troubles", "cpu": "cpu", "gpu": "gpu", "jobs": "jobs", "cpu_hours": "cpu_hours", "gpu_hours": "gpu_hours", "kwh": "kwh", "storage": "storage_percent", "replaced": "disks_replaced"}


def summed(number, cores=64, cards=8, waited=0, long=0):
    """A day of jobs: so many ended, and "long" of them had waited for more than an hour."""
    return {"rows": [["alice", "lab", "gpu", "completed", number, 86400, 86400 * cores, 86400 * cards, waited, number]], "waits": [number - long, 0, 0, long, 0, 0]}


class Months(Case):
    def make(self, begin=FIRST, end=LAST, now=NOW, **more):
        return super().make(begin, end, now, **more)

    def a_year(self):
        """Five months in which nearly everything changes: servers come and go, some have no size and no meter, Slurm falls silent over midnight at the end of a month."""
        dice = random.Random(5)
        kinds = {"n1": "slurm", "n2": "slurm", "n3": "slurm", "oss01": "storage"}
        for moment in (NOW - 60, NOW):
            self.book.add([{"name": "n1", "kind": "slurm", "on": True, "about": {"cores": 96, "gpus": 8}}, {"name": "n2", "kind": "slurm", "on": True, "about": {"cores": 32, "gpus": 4}}], moment)
        for day in report.days_between(FIRST, LAST):
            found = {}
            for name in kinds:
                if name == "n3" and day.month > 2:  # Nobody knows its size, and it was taken away.
                    continue
                cells = day_of(cpu=dice.uniform(5, 95), gpu=dice.uniform(5, 95))
                if name != "oss01" and dice.random() < 0.1:
                    cells["down"][5], cells["usable"][5] = 40.0, 20.0
                # n1 lost its meter after March, n2 got its own in February and now and then tells nothing. In March every server has one.
                if name == "n1" and day.month <= 3 or name == "n2" and day.month > 1 and dice.random() < 0.9 or name == "oss01" and day.month == 3:
                    cells["watts"] = [dice.uniform(200, 900) for _ in range(24)]
                found[name] = cells
            self.book.fill(day, found, kinds)
            self.book.keep_jobs(day, summed(dice.randint(1, 30), cards=dice.choice((0, 8))))
            self.book.keep_storage(day, [{"place": "/home", "label": "", "kind": "nfs", "total": 1000.0, "used": dice.uniform(300, 700)}, *([{"place": "/old", "label": "", "kind": "nfs", "total": 500.0, "used": 400.0}] if day.month == 1 else [])])
        self.graphs = [(int(ledger.start_of(FIRST, SEOUL)) + HOUR * hour, {"gpu_power": dice.uniform(100, 1500), "cpu": 50.0}) for hour in range(24 * 151)]
        at = lambda month, day, hour=0.0: ledger.start_of(date(2026, month, day), SEOUL) + hour * HOUR  # noqa: E731
        self.book.keep_troubles([
            {"kind": kind, "place": place, "server": place, "title": place, "detail": "", "since": since, "ended": ended} for kind, place, since, ended in (
                ("node.down", "n1", at(1, 20), at(1, 21)), ("node.drain", "n2", at(2, 25), at(4, 2)), ("slurm.down", "slurm", at(3, 31, 23.9), at(4, 1, 0.5)), ("gpu.hot", "n1", at(4, 5), at(4, 6)), ("gpu.hot", "n2", at(4, 7), at(4, 8)),
            )
        ], NOW)
        box = {"id": "b", "name": "oss01", "slots": [bay(1), bay(2)]}
        self.book.keep_disks([box], at(2, 10))
        self.book.keep_disks([{**box, "slots": [bay(1), bay(2, serial="NEW")]}], at(4, 10))
        self.facts["disks"] = [box]

    def test_a_month_says_the_same_as_in_its_own_report(self):
        self.a_year()
        rows = self.make()["months"]["rows"]
        self.assertEqual([row["month"] for row in rows], ["2026-01", "2026-02", "2026-03", "2026-04", "2026-05"])
        for row, (begin, end) in zip(rows, WHOLE):
            alone = self.make(begin, end)
            told = {name: alone["glance"][of]["value"] for name, of in GLANCED.items()}
            told["replaced"] = row["replaced"] if told["replaced"] is None else told["replaced"]  # Months later nobody asks whether there are disks.
            self.assertEqual({name: row[name] for name in GLANCED}, told, row["month"])
            self.assertIsNone(alone["months"])
        self.assertEqual([(row["troubles"], row["replaced"]) for row in rows], [(1, None), (1, 0), (2, 0), (4, 1), (0, 0)])
        self.assertEqual([row["part"] for row in rows], [False] * 5)

    def test_a_month_before_the_servers_had_meters(self):
        for name in ("n1", "n2"):
            self.days(name, FIRST, 90, cpu=50.0)
            self.days(name, date(2026, 4, 1), 61, cpu=50.0, watts=600.0)
        self.graphs = [(int(ledger.start_of(FIRST, SEOUL)) + HOUR * hour, {"gpu_power": 700.0}) for hour in range(24 * 151)]
        made = self.make()
        rows = made["months"]["rows"]
        self.assertEqual([row["kwh"] for row in rows], [self.make(begin, end)["power"]["kwh"] for begin, end in WHOLE])
        self.assertEqual([row["kwh"] for row in rows], [520.8, 470.4, 520.8, 864.0, 892.8])
        # The sum has two kinds of numbers in it, and says so.
        self.assertEqual((made["power"]["from"], [row["code"] for row in made["missing"] if row["chapter"] == "power"]), ("mixed", ["meters-later"]))
        self.assertIn("In months in which not all servers had a power meter", report.short_form(made, None, "", "en")[1])

    def test_the_months_make_the_whole(self):
        self.a_year()
        made = self.make()
        rows = made["months"]["rows"]
        self.assertAlmostEqual(sum(row["kwh"] for row in rows), made["power"]["kwh"], delta=1)
        self.assertEqual((sum(row["jobs"] for row in rows), rows[-1]["storage"]), (made["jobs"]["number"], made["glance"]["storage_percent"]["value"]))

    def test_what_stands_out(self):
        for number, (begin, end) in enumerate(WHOLE):
            self.days("n1", begin, (end - begin).days + 1, cpu=[20.0, 40.0, 90.0, 30.0, 40.0][number])
        since = ledger.start_of(date(2026, 2, 3), SEOUL)
        self.book.keep_troubles([{"kind": "gpu.hot", "place": "n1", "server": "n1", "title": "", "detail": "", "since": since, "ended": since + HOUR}], NOW)
        months = self.make()["months"]
        self.assertEqual((months["busiest"], months["worst"]), ("2026-03", "2026-02"))
        # What jobs used says more than a mean. April has the most, but only a few of its days are known.
        for begin, number, days in ((date(2026, 1, 1), 5, 31), (date(2026, 2, 1), 9, 28), (date(2026, 3, 1), 2, 31), (date(2026, 4, 1), 90, 5)):
            for back in range(days):
                self.book.keep_jobs(begin + timedelta(days=back), {"rows": [["a", "", "gpu", "completed", number, 0, 3600 * number, 0, 0, 0]]})
        months = self.make()["months"]
        self.assertEqual((months["busiest"], [row["part"] for row in months["rows"]]), ("2026-02", [False, False, False, True, False]))
        # Two that are alike do not stand out.
        self.book.keep_troubles([{"kind": "gpu.hot", "place": "n1", "server": "n1", "title": "", "detail": "", "since": since + 28 * 86400, "ended": since + 28 * 86400 + HOUR}], NOW)
        self.assertIsNone(self.make()["months"]["worst"])

    def test_months_that_are_not_whole(self):
        self.days("n1", date(2026, 2, 20), 150, cpu=50.0)
        rows = lambda *days: [(row["month"], row["part"]) for row in self.make(*days)["months"]["rows"]]  # noqa: E731
        # Nobody looked before February 20. June goes on, and a report can begin in the middle of a month.
        self.assertEqual(rows(FIRST, date(2026, 6, 30)), [("2026-02", True), ("2026-03", False), ("2026-04", False), ("2026-05", False), ("2026-06", True)])
        self.assertEqual(rows(date(2026, 3, 10), date(2026, 5, 20)), [("2026-03", True), ("2026-04", False), ("2026-05", True)])

    def test_a_short_time_or_one_known_month_has_no_table(self):
        self.days("n1", date(2026, 4, 1), 60, cpu=50.0)
        self.assertIsNone(self.make(date(2026, 4, 1), date(2026, 5, 31), now=NOW)["months"])  # 61 days.
        self.assertEqual(len(self.make(date(2026, 3, 31), date(2026, 5, 31))["months"]["rows"]), 2)
        self.assertIsNone(self.make(date(2026, 1, 1), date(2026, 4, 30))["months"])

    def test_a_year_ago_and_a_clock_that_changes(self):
        zone = ZoneInfo("America/New_York")
        book = self.book = ledger.Ledger(self.folder / "york.sqlite3", zone)
        self.addCleanup(book.close)
        self.days("n1", date(2025, 11, 1), 120, cpu=50.0, watts=1000.0)
        rows = self.make(date(2025, 11, 1), date(2026, 2, 28))["months"]["rows"]
        self.assertEqual([(row["month"], row["part"], row["kwh"], row["availability"]) for row in rows], [("2025-11", False, 720.0, 100.0), ("2025-12", False, 744.0, 100.0), ("2026-01", False, 744.0, 100.0), ("2026-02", False, 672.0, 100.0)])

    def test_the_sheet_has_only_what_is_known(self):
        for begin, end in WHOLE[:3]:
            self.days("n1", begin, (end - begin).days + 1, kind="watched", cpu=50.0)
        made = self.make(date(2026, 1, 1), date(2026, 3, 20))
        for reader, title, heads, part in (
            ("ko", "달마다", ["달", "가동률 (%)", "장애 건수", "평균 CPU 사용률 (%)", "비고"], "일부만 기록됨"), ("en", "Month by month", ["Month", "Availability (%)", "Troubles", "Mean CPU usage (%)", "Notes"], "Only partly recorded"),
        ):
            sheet = next(sheet for sheet in report.sheets_of(made, reader) if sheet.title == title)
            self.assertEqual([heading for heading, _ in sheet.columns], heads)
            self.assertEqual([row[0] for row in sheet.rows] + [row[-1] for row in sheet.rows], ["2026-01", "2026-02", "2026-03", None, None, part])
        self.assertNotIn("달마다", [sheet.title for sheet in report.sheets_of(self.make(*WHOLE[0]), "ko")])

    def test_the_file_of_a_whole_year(self):
        self.assertEqual([report.file_name(date(2025, 1, 1), end, which) for end, which in ((date(2025, 12, 31), "whole"), (date(2025, 12, 31), "usage"), (date(2025, 12, 30), "whole"))], ["D-aquila-report-2025", "D-aquila-usage-2025", "D-aquila-report-2025-01-01-2025-12-30"])


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class OnThePage(unittest.TestCase):
    def ask(self, code):
        page = (ROOT / "report.js").read_text(encoding="utf-8")
        pieces = [page[(begin := page.index(start)):page.index(end, begin) + len(end)] for start, end in (
            ("const isKnown = ", ";\n"), ("const dayPlus = ", ";\n"), ("const reportMoment = ", ";\n"), ("function reportSays(", "\n}\n"), ("const reportDate = ", ";\n"), ("const reportMonth = ", ";\n"), ("const reportTurns = ", ";\n"), ("const reportSay = ", ";\n"),
            ("const isWholeMonth = ", ";\n"), ("const isWholeYear = ", ";\n"), ("const reportSpanName = ", ";"), ("const reportSpanText = ", ";\n"), ("const hasReportSpan = ", ";\n"), ("function reportSpanDays(", "\n}\n"), ("function reportTable(", "\n}\n"), ("function reportMonths(", "\n}\n"),
        )]
        program = """
            const LANGUAGE = "ko", LOCALE = "ko-KR", REPORT_ROWS = 30;
            const t = (text, ...values) => (Array.isArray(text) ? String.raw({ raw: text }, ...values) : text);
            const reportNumber = String, reportPercent = (value) => `${value}%`;
            let reportSettings = null, reportData = null;
        """
        done = subprocess.run(["node", "-"], input=f"{program}{''.join(pieces)}{code}", capture_output=True, encoding="utf-8", timeout=30)
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        return json.loads(done.stdout)

    def test_this_year_and_last_year(self):
        found = self.ask("""
            const told = [hasReportSpan("lastyear")];
            for (const first_day of [null, "2026-02-03", "2025-12-31"]) { reportSettings = { first_day, months: { last: ["2026-02-01", "2026-02-28"], today: "2026-03-05" } }; told.push(hasReportSpan("lastyear")); }
            console.log(JSON.stringify([told, reportSpanDays("year"), reportSpanDays("lastyear"), reportSpanDays("quarter"), ["2025-01-01 2025-12-31", "2025-02-01 2025-02-28", "2025-01-01 2025-11-30"].map((days) => days.split(" ")).map(([begin, end]) => [reportSpanName({ begin, end }), reportSpanText({ begin, end })])]));
        """)
        self.assertEqual(found, [
            [False, False, False, True], ["2026-01-01", "2026-03-05"], ["2025-01-01", "2025-12-31"], ["2025-12-01", "2026-02-28"],
            [["2025", "2025년"], ["2025-02", "2025년 2월"], ["2025-01-01 ~ 2025-11-30", "2025년 1월 1일 ~ 2025년 11월 30일"]],
        ])

    def test_the_chapter(self):
        row = {"availability": 99.5, "troubles": 2, "cpu": None, "gpu": None, "jobs": 10, "cpu_hours": 5, "gpu_hours": 0, "kwh": None, "storage": None, "replaced": 0, "part": False, "known": True}
        rows = [{**row, "month": "2025-12"}, {**row, "month": "2026-01", "jobs": None, "part": True}]
        chapter = lambda turns, **more: self.ask(f"reportData = {json.dumps({'range': {'begin': '2025-12-01' if turns else '2026-01-01', 'end': '2026-02-10'}})}; console.log(JSON.stringify(reportMonths({json.dumps({'power': {'from': None}, 'months': {'rows': rows, 'busiest': None, 'worst': None, **more}})})));")  # noqa: E731
        found = chapter(True, busiest="2025-12", worst="2025-12")
        for text in ("가장 바빴던 달도, 장애가 가장 많던 달도 2025년 12월입니다.", "2026년 1월 <small>일부만 기록됨</small>", ">CPU 시간<", ">99.5%<", ">교체한 디스크<", ">–<"):
            self.assertIn(text, found)
        for text in ("평균 CPU", "GPU 시간", "전력량", "저장 공간</th>", "null", "undefined"):
            self.assertNotIn(text, found)
        self.assertIn("가장 바빴던 달은 12월, 장애가 가장 많던 달은 1월입니다.", chapter(False, busiest="2025-12", worst="2026-01"))
        self.assertIn("장애가 가장 많던 달은 1월입니다.", chapter(False, worst="2026-01"))
        self.assertNotIn("가장", chapter(False))
