"""Checks of "늘릴 때가 되었나". Its word is about money, so most of them are about what must not be called short."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import unittest
from datetime import timedelta
from pathlib import Path

from backend import alerts, capacity, language, ledger, report
from tests.test_report import BEGIN, HOUR, SEOUL, Case, device


ROOT = Path(__file__).resolve().parents[1]
END = BEGIN + timedelta(days=19)
NOW = ledger.start_of(END + timedelta(days=1), SEOUL) + 5 * HOUR
FULL, ROOM = [99.0] * 400, [60.0] * 400


def jobs(number, long, memory=0):
    """The jobs of a day. "long" of them had waited for more than an hour, "memory" of them ended because it was not enough."""
    return {"rows": [["alice", "", "gpu", state, count, 3600, 3600, 3600, 0, count] for state, count in (("completed", number - memory), ("out_of_memory", memory)) if count], "waits": [number - long, 0, 0, long, 0, 0]}


def given(hours, waited=(0, 100), away=0.0, days=20):
    return capacity.Given([(value, away) for value in hours], days, waited)


class Judged(unittest.TestCase):
    def test_gpu_and_cpu_that_are_given_to_jobs(self):
        def told(hours, waited, **others):
            row = capacity.by_jobs({"gpu": given(hours, waited, **others)})[0]
            return row["word"], row["waits"], row["numbers"]

        # Full for a fifth of the time and a fifth of the jobs waited, with both numbers as they are shown.
        self.assertEqual(told([95.0] * 80 + [94.9] * 320, (20, 100)), ("short", False, ["꽉 찬 시간 20%", "한 시간 넘게 기다린 작업 20%"]))
        # Full for 19 % or for 5 % of the time. That is no longer often, but there was not always room either.
        self.assertEqual([told([95.0] * hours + [94.9] * (400 - hours), (20, 100))[:2] for hours in (76, 20)], [("tight", False)] * 2)
        # Always full, but nobody waits: a cluster that fills its idle hours with cheap jobs looks like this.
        self.assertEqual(told(FULL, (19, 100))[:2], ("tight", False))
        # Jobs waited although there was room. That is no reason to buy, but one to look at what they asked for.
        self.assertEqual([told(hours, (90, 100))[:2] for hours in (ROOM, [95.0] * 16 + [94.9] * 384)], [("enough", True)] * 2)
        self.assertEqual(told(ROOM, (3, 100)), ("enough", False, ["꽉 찬 시간 0%", "한 시간 넘게 기다린 작업 3%"]))
        # Nobody knows how long jobs waited, or there were hardly any.
        for waited in (None, (0, 0), (19, 19)):
            self.assertEqual((told(FULL, waited), told(ROOM, waited)), (("tight", False, ["꽉 찬 시간 100%"]), ("enough", False, ["꽉 찬 시간 0%"])))
        # Two weeks have to be known, however full they were.
        self.assertEqual(told([99.0] * 312, (90, 100), days=13), ("unknown", False, ["한 시간 넘게 기다린 작업 90%"]))
        # The jobs may have waited for something else that was full.
        row = capacity.by_jobs({"gpu": given(ROOM, (90, 100)), "cpu": given(FULL)})[0]
        self.assertEqual((row["word"], row["waits"], "꽉 찬 CPU를 기다렸을" in row["why"]), ("enough", False, True))
        self.assertNotIn("CPU", capacity.by_jobs({"gpu": given(ROOM, (90, 100)), "cpu": given(ROOM)})[0]["why"])
        self.assertNotIn("CPU", capacity.by_jobs({"gpu": given(ROOM, (90, 100), days=100), "cpu": given(FULL, days=20)})[0]["why"])

    def test_servers_that_nobody_could_use_are_no_room(self):
        def told(waited, away, value=87.5):
            row = capacity.by_jobs({"cpu": given([value] * 400, waited, away)})[0]
            return row["word"], row["waits"], "자리가 있었" in row["why"] and "알 수 없습니다" in row["why"]

        # One of eight was drained, and the others were full. That says neither that there was room nor that there was none.
        self.assertEqual([told(waited, 12.5) for waited in ((60, 100), (1, 100), None)], [("tight", False, True), ("enough", False, False), ("unknown", False, True)])
        # There was room beside them.
        self.assertEqual([told((60, 100), away, value) for away, value in ((0.0, 87.5), (12.5, 60.0))], [("enough", True, False)] * 2)

    def test_less_than_half_of_the_time_is_no_reason_to_buy(self):
        short, tight, unknown = (capacity.by_jobs({"gpu": given(FULL, waited, days=days)})[0] for waited, days in (((50, 100), 20), ((1, 100), 20), ((50, 100), 3)))
        self.assertEqual([capacity.of_a_part(short, 20, days) for days in (20, 40)], [short, short])
        told = capacity.of_a_part(short, 20, 41)
        self.assertEqual((told["word"], told["waits"], told["numbers"][-1]), ("tight", False, "41일 가운데 20일의 기록"))
        self.assertIn("절반도 재지 못했습니다", told["why"])
        self.assertEqual((capacity.of_a_part(tight, 20, 41)["why"], capacity.of_a_part(unknown, 3, 41)), (tight["why"], unknown))

    def test_without_slurm_only_the_use_counts(self):
        rows = [capacity.by_use("cpu", (busy, 400), 61.4, 20) for busy in (40, 80, 200)]
        self.assertEqual([(row["word"], row["numbers"]) for row in rows], [("enough", ["바쁜 시간 10%", "평균 사용률 61%"]), ("tight", ["바쁜 시간 20%", "평균 사용률 61%"]), ("short", ["바쁜 시간 50%", "평균 사용률 61%"])])
        self.assertEqual([capacity.by_use("cpu", (4000, 4000), 99.0, 13)["word"], capacity.by_use("cpu", (0, 0), None, 20)["word"]], ["unknown", "unknown"])
        self.assertFalse([row for row in rows if "작업" in row["why"] or "기다" in row["why"]])

    def test_memory(self):
        often, never = (5, 20), (0, 20)
        told = lambda *asked: tuple(capacity.of_memory(*asked)[key] for key in ("word", "waits", "numbers"))  # noqa: E731
        self.assertEqual(told([often, never, never], 50.0, (10, 100)), ("short", False, ["자주 가득 찬 서버 3대 가운데 1대", "메모리가 모자라 끝난 작업 10%"]))
        self.assertEqual(told([often, never, never], 50.0, (1, 100))[:2], ("tight", False))
        # One server of ten is no reason, and jobs that asked for too little are none either.
        self.assertEqual(told([often, *[never] * 9], 50.0, (1, 100))[0], "enough")
        self.assertEqual(told([never], 50.0, (10, 100))[:2], ("enough", True))
        self.assertEqual(told([often], 50.0, (0, 0)), ("tight", False, ["자주 가득 찬 서버 1대 가운데 1대", "평균 사용률 50%"]))
        # Without Slurm nobody knows of jobs.
        self.assertEqual([told([often], mean, None)[0] for mean in (50.0, 95.0, None)], ["tight", "short", "tight"])
        self.assertEqual([told(days, 99.0, None)[0] for days in ([], [(13, 13)], [(0, 0)])], ["unknown"] * 3)

    def test_storage_and_power(self):
        place = {"place": "/a", "percent": 71.6, "full_in": None, "per_day": None}
        self.assertEqual(capacity.of_storage([place], "", "")["numbers"], ["가장 많이 찬 곳: /a 72%", "언제 가득 차는지는 모름"])
        self.assertEqual(capacity.of_storage([place, {**place, "per_day": -3}], "", "")["numbers"][1], "3년 안에 가득 차지 않음")
        # The fullest place is not always the one that is full first, so each number says whose it is.
        self.assertEqual(capacity.of_storage([{**place, "full_in": 90}, {**place, "place": "/b", "percent": 50, "full_in": 40}], "", "/a")["numbers"], ["가장 많이 찬 곳: /a 72%", "40일 뒤에 가득 참: /b"])
        self.assertEqual([capacity.of_storage([place], *names)["word"] for names in (("/a", "/b"), ("", "/b"), ("", ""))], ["short", "tight", "enough"])
        self.assertEqual([capacity.of_power(90, None, *names)["word"] for names in (("ups", "pdu"), ("", "pdu"), ("", ""))], ["short", "tight", "enough"])

    def test_before_buying(self):
        self.assertEqual([len(capacity.before_buying(had, used, days, drained, "n1")) for had, used, days, drained in ((90, 60, 14, []), (90, 60, 13, []), (90, 61, 14, []), (None, 5, 14, []), (90, None, 14, ["n1"]), (90, 5, 14, ["n1"]))], [1, 0, 0, 0, 1, 2])

    def test_every_sentence_can_be_said_in_english(self):
        rows = [
            *(row for waited in (None, (5, 100), (50, 100)) for hours, days in ((FULL, 20), (ROOM, 20), (ROOM, 1)) for away in (0.0, 40.0) for row in capacity.by_jobs({"gpu": given(hours, waited, away, days), "cpu": given(FULL, waited)}) + capacity.by_jobs({"gpu": given(hours, waited, away, days)})),
            capacity.of_a_part(capacity.by_jobs({"gpu": given(FULL, (50, 100))})[0], 20, 100),
            *(capacity.by_use("cpu", (busy, 400), 50.0, 20) for busy in (0, 80, 200)), capacity.by_use("cpu", (0, 0), None, 0),
            *(capacity.of_memory(days, mean, failed) for days in ([], [(9, 20)], [(0, 20)]) for mean in (None, 95.0) for failed in (None, (0, 100), (50, 100))),
            *(capacity.of_storage([{"place": "/a", "percent": 90, "per_day": per_day, "full_in": full_in}], *names) for per_day, full_in in ((None, None), (1, None), (1, 1), (1, 20)) for names in (("/a, /b", ""), ("", "/a"), ("", ""))),
            *(capacity.of_power(90, 50.0, *names) for names in (("ups01", ""), ("", "ups01"), ("", ""))),
        ]
        lists = [capacity.table(days, rows, capacity.before_buying(90, 10, 20, ["n1"], "n1"), slurm) for days, slurm in ((3, True), (20, True), (20, False))]
        told = {text for row in rows for text in (row["why"], *row["numbers"])} | {text for made in lists for text in (*made["first"], *made["notes"], *(row["thing"] for row in made["rows"]))} | set(capacity.WORDS.values())
        self.assertGreater(len(told), 50)
        self.assertEqual({text for text in told if language.KOREAN.search(language.say(text, "en"))}, set())
        self.assertEqual(language.say("n1: 일주일 넘게 점검 상태인 서버가 1대 있습니다. 다시 쓰게 하면 그만큼 늘어납니다.", "en"), "n1: 1 server has been drained for more than a week. Bringing it back adds as much.")


class InTheReport(Case):
    def make(self, begin=BEGIN, end=END, now=NOW, **more):
        return super().make(begin, end, now, **more)

    def words(self, made=None):
        return {row["code"]: row["word"] for row in (made or self.make())["capacity"]["rows"]}

    def advice(self, made):
        return [(row["code"], row["what"]) for row in made["advice"] if row["code"].startswith("room.") and row["code"] != "room.hot"]

    def test_a_full_cluster(self):
        self.days(number=20, gpu=90.0, gpu_given=99.0, cpu=50.0, memory=40.0, memory_max=60.0)
        self.graphs = [(int(ledger.start_of(BEGIN, SEOUL)) + HOUR * hour, {"cpu_alloc": 50.0}) for hour in range(480)]
        for back in range(20):
            self.book.keep_jobs(BEGIN + timedelta(days=back), jobs(10, 4))
        made = self.make()
        self.assertEqual(self.words(made), {"gpu": "short", "cpu": "enough", "memory": "enough"})
        self.assertEqual(self.advice(made), [("room.short", "GPU를 늘리는 것을 검토하세요.")])
        self.assertEqual((made["capacity"]["first"], made["capacity"]["rows"][0]["numbers"]), ([], ["꽉 찬 시간 100%", "한 시간 넘게 기다린 작업 40%"]))
        # It is one of the plans, so it stands in the mail and changes nothing about the light.
        self.assertNotIn("room.short", made["glance"]["because"])
        self.assertIn("GPU를 늘리는 것을 검토하세요.", report.short_form(made, None, "", "ko")[1])
        self.assertIn("GPU: think about adding more.", report.short_form(made, None, "", "en")[1])
        for which in ("whole", "usage"):
            sheet = next(sheet for sheet in report.sheets_of(made, "en", which) if sheet.title == "Time to add more")
            self.assertEqual(sheet.rows[0][:3], ["GPU", "short", "full for 100% of the time, 40% of the jobs waited longer than an hour"])
            self.assertFalse([value for row in sheet.rows for value in row if value and language.KOREAN.search(value)])
        self.assertNotIn("Time to add more", [sheet.title for sheet in report.sheets_of(made, "en", "devices")])

    def test_two_weeks_have_to_be_known(self):
        self.days(number=13, gpu=90.0, gpu_given=99.0, cpu=50.0)
        made = self.make()
        self.assertEqual((made["capacity"]["rows"], self.advice(made)), ([], []))
        self.assertIn("14일은 되어야 하는데 이 기간에는 13일뿐", made["capacity"]["notes"][0])
        self.days(number=14, gpu=90.0, gpu_given=99.0, cpu=50.0)
        self.assertEqual(self.words(), {"gpu": "tight", "cpu": "unknown", "memory": "unknown"})
        self.assertEqual(super().make(BEGIN, BEGIN, NOW)["capacity"]["rows"], [])

    def test_what_is_there_already_comes_first(self):
        self.days(number=20, gpu=20.0, gpu_given=99.0, cpu=50.0)
        for name in ("n2", "n3", "n10", "n11"):
            self.days(name, number=20)
        self.days("n12", number=17)  # Nobody lists it any more.
        self.book.keep_troubles([{"kind": "node.drain", "place": name, "server": name, "title": "", "detail": "", "since": NOW - days * 86400, "ended": ended} for name, days, ended in (("n2", 8, None), ("n3", 6, None), ("n10", 19, None), ("n11", 19, NOW - 2 * 86400), ("n12", 12, None))], NOW)
        first = self.make()["capacity"]["first"]
        self.assertEqual(first, ["사용률까지 함께 잰 20일 동안, 작업에 준 GPU는 평균 99%인데 실제로 쓴 것은 20%입니다. GPU를 받아 놓고 쓰지 않는 작업부터 찾으세요.", "n2, n10: 일주일 넘게 점검 상태인 서버가 2대 있습니다. 다시 쓰게 하면 그만큼 늘어납니다."])

        # The cards of another server were given as well, and nobody measures whether they work.
        self.days("n4", number=20, gpu_given=99.0, cpu=50.0)
        for moment in (NOW - 60, NOW):
            self.book.add([{"name": name, "kind": "slurm", "on": True, "about": {"gpus": 8}} for name in ("n1", "n4")], moment)
        self.assertEqual(self.make()["capacity"]["first"], first[1:])

    def test_two_reasons_of_different_times_are_none(self):
        """The accounting fills in the year before D-aquila came. In the days that it measured, all cards were given and nobody waited."""
        begin = BEGIN - timedelta(days=92)
        self.days(number=20, gpu=90.0, gpu_given=99.0, cpu=50.0, memory=40.0, memory_max=99.0)
        self.graphs = [(int(ledger.start_of(END - timedelta(days=7), SEOUL)) + HOUR * hour, {"cpu_alloc": 99.0}) for hour in range(8 * 24)]
        for back in range(112):
            self.book.keep_jobs(begin + timedelta(days=back), jobs(10, 8, 5) if back < 92 else jobs(10, 0))
        made = self.make(begin)
        rows = {row["code"]: (row["word"], row["numbers"]) for row in made["capacity"]["rows"]}
        self.assertEqual(rows["gpu"], ("tight", ["꽉 찬 시간 100%", "한 시간 넘게 기다린 작업 0%", "112일 가운데 20일의 기록"]))
        self.assertEqual((rows["cpu"][0], rows["memory"]), ("unknown", ("tight", ["자주 가득 찬 서버 1대 가운데 1대", "메모리가 모자라 끝난 작업 0%", "112일 가운데 20일의 기록"])))
        # Jobs waited in the measured days as well. These alone are short, but they are few of the whole time.
        for back in range(20):
            self.book.keep_jobs(BEGIN + timedelta(days=back), jobs(10, 4))
        self.assertEqual((self.words()["gpu"], self.words(self.make(begin))["gpu"]), ("short", "tight"))
        self.assertNotIn("room.short", [code for code, _ in self.advice(self.make(begin))])

    def test_cards_are_only_called_idle_by_the_hours_that_know_both(self):
        begin = BEGIN - timedelta(days=100)
        for back in range(100):  # Before D-aquila came nearly all cards were given, and nobody knows what they did.
            self.book.keep_jobs(begin + timedelta(days=back), {**jobs(10, 0), "shares": {"gpu": {"given": 90.0, "all": 100.0}}})
        self.days(number=20, gpu=18.0, gpu_given=20.0)
        made = self.make(begin)
        self.assertGreater(made["use"]["gpu_given"], 70)
        self.assertEqual(made["capacity"]["first"], [])

    def test_a_drained_server_is_no_room(self):
        for number in range(1, 9):
            self.days(f"n{number}", number=20, gpu=90.0, gpu_given=100.0, cpu=50.0) if number < 8 else self.days("n8", number=20, gpu=0.0, gpu_given=0.0, usable=0.0, drained=60.0)
        self.graphs = [(int(ledger.start_of(BEGIN, SEOUL)) + HOUR * hour, {"cpu_alloc": 87.5}) for hour in range(480)]
        for back in range(20):
            self.book.keep_jobs(BEGIN + timedelta(days=back), jobs(10, 6))
        made = self.make()
        rows = {row["code"]: row for row in made["capacity"]["rows"]}
        self.assertEqual((rows["gpu"]["word"], rows["gpu"]["numbers"][0], made["use"]["gpu_given"]), ("short", "꽉 찬 시간 100%", 87.5))
        self.assertEqual((rows["cpu"]["word"], rows["cpu"]["waits"]), ("tight", False))
        self.assertIn("서버의 일부를 쓸 수 없던 때도 많아서", rows["cpu"]["why"])
        self.assertEqual([code for code, _ in self.advice(made)], ["room.short", "room.tight"])

    def test_a_cluster_of_which_only_slurm_tells(self):
        self.days(number=20)
        self.graphs = [(int(ledger.start_of(BEGIN, SEOUL)) + HOUR * hour, {"cpu_alloc": 99.0}) for hour in range(480)]
        for back in range(20):
            self.book.keep_storage(BEGIN + timedelta(days=back), [{"place": "/home", "label": "", "kind": "nfs", "total": 100.0, "used": 96.0}])
        self.assertEqual(self.words(), {"cpu": "tight", "memory": "unknown", "storage": "short"})
        self.graphs = []  # Somebody looked at the servers all the same.
        self.assertEqual(self.words(), {"cpu": "unknown", "memory": "unknown", "storage": "short"})

    def test_what_was_taken_away_needs_nothing(self):
        self.days(number=20, cpu=50.0, memory=50.0, memory_max=60.0)
        self.days("n2", number=16, cpu=50.0, memory=97.0, memory_max=99.0)
        rows = [((BEGIN + timedelta(days=day)).isoformat(), f"gear:{name}", json.dumps({"kind": "ups", "ok": 9.0, "load": [9.0 * most, 9.0, most]})) for name, most, day in (("old", 101, 3), ("new", 40, 19))]
        self.book.write(lambda db: db.executemany("INSERT INTO gear VALUES (?, ?, ?)", rows))
        self.facts["gear"] = [device("new", "ups")]
        made = self.make()
        self.assertEqual(self.words(made) | {"cpu": ""}, {"cpu": "", "memory": "enough", "power": "enough"})
        self.assertEqual([row["code"] for row in made["advice"] if row["code"].startswith("ups.")], [])
        # A report about a time long ago speaks of what was there then.
        made = self.make(now=NOW + 60 * 86400)
        self.assertEqual((self.words(made)["memory"], self.words(made)["power"]), ("tight", "short"))
        self.assertEqual([row["servers"] for row in made["advice"] if row["code"] == "ups.full"], [["old"]])

    def test_a_single_server_without_slurm(self):
        self.days(kind="watched", number=20, cpu=95.0, memory=50.0, memory_max=70.0)
        made = self.make()
        self.assertEqual(self.words(made), {"cpu": "short", "memory": "enough"})
        self.assertFalse(re.search("작업|기다|Slurm", json.dumps(made["capacity"], ensure_ascii=False)))
        self.assertEqual(self.advice(made), [("room.short", "CPU를 늘리는 것을 검토하세요.")])

    def test_storage_goes_by_the_advice_and_power_by_the_load(self):
        self.days(number=20, cpu=50.0)
        place = {"place": "/home", "label": "", "kind": "nfs", "total": 100.0}
        for back in range(20):
            self.book.keep_storage(BEGIN + timedelta(days=back), [{**place, "used": 96.0}, {**place, "place": "/data", "used": 50.0 + back}])
        self.book.write(lambda db: db.executemany("INSERT INTO gear VALUES (?, ?, ?)", [(END.isoformat(), f"gear:{name}", json.dumps({"ok": 9.0, "load": [360.0, 9.0, most]})) for name, most in (("ups01", 85), ("pdu01", 60))]))
        self.facts["gear"] = [device("ups01", "ups"), device("pdu01", "pdu"), device("leaf01")]
        made = self.make()
        rows = {row["code"]: row for row in made["capacity"]["rows"]}
        self.assertEqual((rows["storage"]["word"], rows["power"]["word"], rows["power"]["numbers"]), ("short", "tight", ["가장 높은 부하 85%", "평균 부하 40%"]))
        self.assertTrue(rows["storage"]["why"].startswith("/home: ") and rows["power"]["why"].startswith("ups01: "))
        # Both have a line of their own in the advice already.
        self.assertEqual(self.advice(made), [])
        self.assertEqual({row["code"] for row in made["advice"]} & {"storage.full", "ups.full"}, {"storage.full", "ups.full"})
        # An archive that may be full says nothing about whether there is enough room elsewhere.
        rows = {row["code"]: row for row in self.make(limits=alerts.Limits(places={"/home": 0}))["capacity"]["rows"]}
        self.assertEqual((rows["storage"]["word"], rows["storage"]["numbers"][0]), ("tight", "가장 많이 찬 곳: /data 69%"))
        self.assertNotIn("storage", self.words(self.make(limits=alerts.Limits(places={"/home": 0, "/data": 0}))))

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_the_chapter(self):
        page = (ROOT / "report.js").read_text(encoding="utf-8")
        pieces = [page[(begin := page.index(start)):page.index(end, begin) + len(end)] for start, end in (("const REPORT_ROOM = ", ";\n"), ("const reportSign = ", ";\n"), ("const reportPart = ", ";\n"), ("function reportTable(", "\n}\n"), ("function reportCapacity(", "\n}\n"))]
        program = """
            const t = (text, ...values) => (Array.isArray(text) ? String.raw({ raw: text }, ...values) : text), fromServer = (text) => text, capital = fromServer;
            const escapeHtml = (text) => String(text).replace(/&/g, "&amp;").replace(/</g, "&lt;"), REPORT_ROWS = 30;
        """

        def chapter(told):
            done = subprocess.run(["node", "-"], input=f"{program}{''.join(pieces)}console.log(JSON.stringify(reportCapacity({json.dumps({'capacity': told})})));", capture_output=True, encoding="utf-8", timeout=30)
            self.assertEqual((done.returncode, done.stderr), (0, ""))
            self.assertNotRegex(done.stdout, "undefined|NaN|null")
            return json.loads(done.stdout)

        rows = [*capacity.by_jobs({"gpu": given(FULL, (50, 100)), "cpu": given([1.0], days=1)}), capacity.of_storage([{"place": "/<i>", "percent": 97, "per_day": None, "full_in": None}], "/<b>", "")]
        found = chapter(capacity.table(20, rows, capacity.before_buying(90, 10, 20, [], ""), True))
        self.assertLess(found.index("사기 전에 먼저 해 볼 것"), found.index("<table>"))
        for text in ('report-sign bad"><i></i>모자람', 'report-sign off"><i></i>모름', "꽉 찬 시간 100%<br />한 시간 넘게 기다린 작업 50%", "가장 많이 찬 곳: /&lt;i> 97%", "/&lt;b>: 거의 다 찼습니다", "이 표만으로 사지 마세요"):
            self.assertIn(text, found)
        self.assertNotIn("<table>", chapter(capacity.table(3, rows, [], True)))
