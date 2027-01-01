"""Checks of what the reports tell of the switches, UPS and power units: the days in the ledger, the chapter, the Excel tables, the mails and the inspection."""

from __future__ import annotations

import json
import unittest
from datetime import timedelta

from backend import alerts, gear, gear_days, incident, inspection, ledger, report, report_mail
from tests.test_inspection import facts as all_is_well, problem, rows as lines_of, states
from tests.test_report import BEGIN, END, NOW, SEOUL, T0, Case, device, of_a_device


def port(name, state="up", level="ok", what="", **more):
    return {"name": name, "state": state, "level": level, "what": what, "management": False, **more}


class Days(Case):
    def setUp(self):
        super().setUp()
        self.days_of = gear_days.Days(self.book)

    def look(self, *rows, after=60.0, times=1):
        for _ in range(times):
            self.now = getattr(self, "now", T0) + after
            self.days_of.look(rows, self.now)

    def whole(self, name="sw"):
        return gear_days.together(self.book, BEGIN, END).get(f"gear:{name}")

    def test_the_minutes_between_two_looks_are_counted(self):
        self.look(device("sw"))  # What was before the first look, nobody knows.
        self.assertEqual((self.whole()["ok"], self.whole()["silent"]), (0.0, 0.0))
        self.look(device("sw"), times=3)
        self.look(device("sw", reach="silent"), times=2)
        self.assertEqual((self.whole()["ok"], self.whole()["silent"]), (3.0, 2.0))
        # D-aquila was away for an hour. That is no hour in which the switch was well.
        self.look(device("sw"), after=3600.0)
        self.assertEqual(self.whole()["ok"], 3.0)

    def test_somebody_works_on_it(self):
        """That counts apart, as for the servers."""
        self.look(device("sw"), times=11)
        for works in (True, False):
            self.now += 60
            self.days_of.look([device("sw", reach="silent")], self.now, lambda name, works=works: works and name == "gear:sw")
        self.look(device("sw"), times=9)
        self.assertEqual((self.whole()["ok"], self.whole()["silent"], self.whole()["work"]), (19.0, 1.0, 1.0))
        made = self.make()
        [row] = made["devices"]["rows"]
        self.assertEqual((row["share"], row["silent_minutes"], row["planned_minutes"]), (95.0, 1, 1))
        self.assertIn("계획된 작업 (분)", [heading for sheet in report.sheets_of(made, "ko") if sheet.title == "스위치와 전원 장치" for heading, _ in sheet.columns])

    def test_one_that_does_not_take_the_account_is_neither_well_nor_silent(self):
        self.look(device("sw", reach="refused"), device("new", reach="new"), times=3)
        self.assertEqual((self.whole(), self.whole("new")), (None, None))

    def test_the_mean_and_the_highest(self):
        self.look(device("u", "ups", load=10.0, watts=100.0))
        self.look(device("u", "ups", load=20.0, watts=200.0, charge=100.0, heat=25.0), times=3)
        self.look(device("u", "ups", load=60.0, watts=600.0, charge=71.0, heat=31.0))
        self.look(device("u", "ups", load=40.0, charge=90.0, heat=30.0))
        whole = self.whole("u")
        self.assertEqual((whole["load"], whole["watts"], whole["charge"], whole["heat"]), ([160.0, 5.0, 60.0], [1200.0, 4.0, 600.0], 71.0, 31.0))
        self.assertEqual((gear_days.mean_of(whole["load"]), gear_days.mean_of(whole["watts"], 0)), (32.0, 300))

    def test_a_power_unit_is_as_full_as_its_fullest_place(self):
        loads = lambda first, second: {"load": None, "loads": [{"name": "상 L1", "percent": 30.0}, {"name": "뱅크 1", "percent": first}, {"name": "뱅크 2", "percent": second}, {"name": "상 L2", "percent": None}]}  # noqa: E731
        self.look(device("p", "pdu", **loads(50.0, 40.0)), times=2)
        self.look(device("p", "pdu", **loads(50.0, 72.0)))
        self.look(device("p", "pdu", **loads(60.0, 40.0)))
        whole = self.whole("p")
        self.assertEqual((whole["load"][2], whole["at"]), (72.0, "뱅크 2"))
        self.assertEqual(gear_days.numbers_of(device("p", "pdu", loads=[{"name": "상 L1", "percent": None}])), {})

    def test_the_sockets_of_a_switch(self):
        ports = {"1": port("1"), "2": port("2", "down"), "3": port("3", "off"), "4": port("mgmt0", management=True)}
        self.assertEqual(gear_days.numbers_of(device("sw", ports=ports)), {"used": 1, "sockets": 3})
        self.assertEqual(gear_days.numbers_of(device("u", "ups")), {})

    def test_a_day_ends_at_midnight(self):
        self.now = T0 + 86400 - 150
        self.look(device("sw"), times=4)
        found = dict(self.book.read("SELECT day, data FROM gear ORDER BY day", ()))
        self.assertEqual({day: json.loads(data)["ok"] for day, data in found.items()}, {BEGIN.isoformat(): 1.0, (BEGIN + timedelta(days=1)).isoformat(): 2.0})

    def test_the_days_go_along_with_a_new_name(self):
        self.look(device("sw"), device("old"), times=2)
        gear_days.rename(self.book, "gear:sw", "gear:leaf")
        gear_days.rename(self.book, "gear:old", "gear:leaf")  # One that was there under this name keeps its own.
        self.assertEqual((self.whole(), self.whole("leaf")["ok"], self.whole("old")["ok"]), (None, 1.0, 1.0))

    def test_the_troubles_go_along_with_a_new_name(self):
        """One that goes on while the switch gets its new name is one trouble and not two, and it ends when it is over."""
        alarms, silent = alerts.ProblemBook(self.folder / "alerts.json"), lambda name: alerts.Problem("gear.down", name, f"{name} 응답 없음", "", server=f"gear:{name}")  # noqa: E731
        cable = alerts.Problem("link.down", "sw:port 7", "sw 포트 7 연결 끊김", "", server="gear:sw")
        reports = incident.Incidents(self.book, incident.Sources(alarms.history, alarms.stories, *[lambda *_: None] * 5))

        def look(begin, end, bad=(), good=()):
            for minute in range(begin, end):
                alarms.update(alerts.Findings(list(bad), {one.key for one in good}), T0 + 60 * minute)
                self.book.keep_troubles(alarms.history(), T0 + 60 * minute)

        look(0, 60, [cable])
        look(60, 90, [silent("sw")], [cable])
        name = next(incident.id_of(row) for row in reports._fresh() if row["kind"] == "gear.down")
        reports.save(name, {"texts": {"cause": {"text": "전원 케이블이 빠짐", "rev": 0}}, "add": [], "remove": [], "with": {}}, "alice", T0 + 5400)
        alarms.rename("gear:sw", "gear:leaf")
        gear_days.rename(self.book, "gear:sw", "gear:leaf")
        look(90, 100, [silent("leaf")])
        look(100, 110, good=[silent("leaf")])
        reports.look(T0 + 6600)
        made = [(row["kind"], row["place"], row["server"], row["since"] - T0, row["ended"] - T0) for row in report.troubles(self.book, T0, T0 + 86400, T0 + 86400)["rows"]]
        self.assertEqual(made, [("link.down", "leaf:port 7", "gear:leaf", 0, 3600), ("gear.down", "leaf", "gear:leaf", 3600, 6000)])
        shown = reports.overview(7, T0 + 6600)["rows"]
        self.assertEqual([(row["place"], row["ended"] - T0, bool(row["report"])) for row in shown], [("leaf", 6000, True), ("leaf:port 7", 3600, False)])
        written = reports.view(shown[0]["report"]["id"], T0 + 6600)
        self.assertEqual((written["written"]["texts"]["cause"]["text"], written["rows"][0]["ended"] - T0), ("전원 케이블이 빠짐", 6000))

    def test_old_days_are_thrown_away_like_all_others(self):
        old, kept = (END - timedelta(days=ledger.KEEP_DAYS + more) for more in (9, -9))
        for day in (old, kept):
            self.book.write(lambda db, day=day.isoformat(): db.execute("INSERT INTO gear VALUES (?, ?, ?)", (day, "gear:sw", "{}")))
        self.days()
        self.book.clean(NOW)
        self.assertEqual(self.book.read("SELECT day FROM gear", ()), [(kept.isoformat(),)])


class Numbers(unittest.TestCase):
    def test_a_minute_of_silence_is_not_a_hundred(self):
        self.assertEqual([gear_days.share_of(*pair) for pair in ((0, 0), (0.5, 0), (500_000, 0), (500_000, 1), (99, 1), (0, 60))], [None, None, 100.0, 99.99, 99.0, 0.0])

    def test_where_there_was_one_look_the_mean_is_that_one(self):
        self.assertEqual((gear_days.mean_of((0.0, 0.0, 41.26)), gear_days.mean_of((0.0, 0.0, None))), (41.3, None))

    def test_one_blackout_of_many_ups(self):
        cut = lambda since, ended, label: {"since": since, "ended": ended, "label": label}  # noqa: E731
        found = gear_days.blackouts([cut(100, 160, "b"), cut(103, 170, "a"), cut(5000, 5010, "a"), cut(9000, None, "a"), cut(9100, 9200, "b")], 0, 20_000, 10_000)
        self.assertEqual([(one["since"], one["ended"], one["seconds"], one["labels"]) for one in found], [(100, 170, 70, ["a", "b"]), (5000, 5010, 10, ["a"]), (9000, None, 1000, ["a", "b"])])

    def test_models(self):
        rows = [{"kind": kind, "maker": "M", "model": model, "watched": watched} for kind, model, watched in (("switch", "S10", True), ("switch", "S2", True), ("ups", "U", True), ("switch", "S2", True), ("switch", "gone", False))]
        self.assertEqual([(row["kind"], row["model"], row["number"]) for row in gear_days.models_of(rows)], [("switch", "S2", 2), ("switch", "S10", 1), ("ups", "U", 1)])


class Chapter(Case):
    def fill(self, name, days=10, **data):
        for back in range(days):
            self.book.write(lambda db, day=(BEGIN + timedelta(days=back)).isoformat(): db.execute("INSERT INTO gear VALUES (?, ?, ?)", (day, f"gear:{name}", json.dumps({"label": name, "ok": 1440.0, **data}))))

    def rows(self, **more):
        return {row["label"]: row for row in self.make(**more)["devices"]["rows"]}

    def test_no_devices_no_chapter(self):
        made = self.make()
        self.assertEqual((made["devices"], made["glance"]["cuts"]), ({"rows": [], "cuts": []}, {"value": None, "before": None}))
        self.assertFalse([row for row in made["missing"] if row["chapter"] == "devices"])
        self.assertFalse([sheet.title for sheet in report.sheets_of(made, "ko") if "스위치" in sheet.title or "정전" in sheet.title])

    def test_every_device_with_its_numbers(self):
        self.fill("u", kind="ups", load=[43_200.0, 1440.0, 44.0], watts=[1_440_000.0, 1440.0, 1300.0], charge=88.0, heat=27.4)
        self.fill("sw", used=20, sockets=48, silent=14.4)
        self.facts |= {
            "gear": [device("u", "ups", rack="R01 · 1–3U", restarts=[T0 + 5, T0 - 5]), device("sw", restarts=[NOW + 9])],
            "warranty": {"servers": [{"name": "gear:u", "label": "u", "tag": "T1", "until": "2027-01-01", "days": 51}]},
        }
        found = self.rows()
        self.assertEqual(list(found), ["u", "sw"])  # What gives the power comes first.
        self.assertEqual(
            [found["u"][key] for key in ("share", "load", "load_max", "watts", "watts_max", "kwh", "charge", "heat", "place", "tag", "until", "days", "restarts", "level", "sockets")],
            [100.0, 30.0, 44.0, 1000, 1300, 240.0, 88, 27, "R01 · 1–3U", "T1", "2027-01-01", 51, 1, "ok", None],
        )
        self.assertEqual([found["sw"][key] for key in ("share", "silent_minutes", "used", "sockets", "load", "kwh", "restarts")], [99.01, 144, 20, 48, None, None, 0])

    def test_one_that_nobody_watches_any_more(self):
        self.fill("gone", days=3, kind="pdu", maker="Maker", model="P1")
        self.facts["gear"] = [device("sw")]
        found = self.rows()
        self.assertEqual([found["gone"][key] for key in ("watched", "kind", "model", "level", "wrong", "share")], [False, "pdu", "P1", None, [], 100.0])
        self.assertTrue(found["sw"]["watched"])

    def test_right_after_the_start_it_stays_what_it_is(self):
        self.fill("u", kind="ups")
        self.facts["gear"] = [device("u", gear.OTHER, reach="new", level="unknown", maker="", model="")]
        self.assertEqual((self.rows()["u"]["kind"], self.rows()["u"]["level"]), ("ups", "unknown"))

    def test_what_is_wrong_now_belongs_to_a_report_of_now(self):
        self.facts["gear"] = [device("sw", level="bad", parts=[of_a_device("fan", "팬 1", "bad"), of_a_device("fan", "팬 2")], ports={"7": port("Eth7", "down", "bad", "연결 끊김"), "8": port("Eth8")}), device("away", reach="refused", level="unknown")]
        self.assertEqual({name: (row["level"], row["wrong"]) for name, row in self.rows().items()}, {"sw": ("bad", ["팬 1 고장", "포트 Eth7 연결 끊김"]), "away": ("warn", [gear_days.REFUSED])})
        later = self.rows(now=NOW + 60 * 86400)
        self.assertEqual({(row["level"], tuple(row["wrong"])) for row in later.values()}, {(None, ())})

    def test_a_power_supply_that_never_worked(self):
        """No alarm speaks of it, and the switch does its work. But the report does not call it fine without a word."""
        body = of_a_device("other", "본체", "note")  # That says nothing that a part does not say already.
        self.facts["gear"] = [device("sw", level="note", parts=[of_a_device("supply", "PSU 1"), of_a_device("supply", "PSU 2", "note"), body]), device("well", level="note", parts=[body]), device("gone", level="note", reach="silent", parts=[of_a_device("supply", "PSU 2", "note")])]
        made = self.make()
        self.assertEqual({row["label"]: (row["level"], row["wrong"], row["noted"]) for row in made["devices"]["rows"]}, {"sw": ("note", [], ["PSU 2: 처음부터 정상이 아님"]), "well": ("ok", [], []), "gone": ("bad", [gear_days.SILENT], [])})
        sheet = {sheet.title: sheet for sheet in report.sheets_of(made, "ko")}["스위치와 전원 장치"]
        words = [heading for heading, _ in sheet.columns]
        self.assertEqual([[row[words.index(word)] for word in ("이름", "지금 상태", "이유")] for row in sheet.rows if row[0] != "gone"], [["sw", "참고", "PSU 2: 처음부터 정상이 아님"], ["well", "정상", ""]])

    def test_blackouts(self):
        at = T0 + 3600
        self.facts["gear"] = [device("a", "ups", cuts=[[T0 - 900, T0 - 800], [at, at + 30], [at + 7200, at + 7300]]), device("b", "ups", cuts=[[at + 2, at + 31]])]
        made = self.make()
        self.assertEqual((made["glance"]["cuts"]["value"], [one["labels"] for one in made["devices"]["cuts"]]), (2, [["a", "b"], ["a"]]))
        self.assertEqual({row["label"]: (row["cuts"], row["cut_seconds"]) for row in made["devices"]["rows"]}, {"a": (2, 130), "b": (1, 29)})
        # Without a UPS nobody could have seen one, so there is no zero.
        self.facts["gear"] = [device("sw")]
        self.assertIsNone(self.make()["glance"]["cuts"]["value"])
        self.facts["gear"] = [device("a", "ups")]
        self.assertEqual(self.make()["glance"]["cuts"]["value"], 0)

    def test_a_blackout_that_emptied_the_battery_of_the_clock_as_well(self):
        """The server starts with a clock that is years behind. The power did not come back before it was gone."""
        memory = gear.Memory()
        gear.note_cuts({"source": "battery"}, memory, T0 + 3600)
        memory.at = T0 + 3900
        memory = gear.Memory(memory.as_data())
        gear.note_cuts({"source": "normal"}, memory, T0 - 2000 * 86400)
        self.facts["gear"] = [device("a", "ups", cuts=memory.cuts)]
        self.assertEqual([one["seconds"] for one in self.make()["devices"]["cuts"]], [300])

    def test_the_troubles_of_each(self):
        trouble = lambda kind, server, at: {"kind": kind, "place": f"{server}:{at}", "server": server, "title": "", "detail": "", "since": T0 + at, "ended": T0 + at + 60}  # noqa: E731
        self.book.keep_troubles([trouble("gear.failed", "gear:sw", 100), trouble("link.down", "gear:sw", 200), trouble("link.down", "gear:sw", 900), trouble("link.down", "n1", 300)], NOW)
        self.facts["gear"] = [device("sw")]
        self.assertEqual([self.rows()["sw"][key] for key in ("troubles", "links")], [1, 2])
        # Their mark is for the program only.
        sheets = {sheet.title: sheet for sheet in report.sheets_of(self.make(), "ko")}
        self.assertEqual(sorted({value for row in sheets["장애 목록"].rows for value in row if value in {"sw", "n1", "gear:sw"}}), ["n1", "sw"])

    def test_since_when_there_are_days(self):
        self.facts["gear"] = [device("sw")]
        told = lambda: [row.get("since") for row in self.make()["missing"] if row["code"] == "devices-later"]  # noqa: E731
        self.assertEqual(told(), [END.isoformat()])
        self.fill("sw", days=1)
        self.assertEqual(told(), [])

    def test_the_excel_file(self):
        self.fill("u", kind="ups", load=[43_200.0, 1440.0, 44.0])
        self.facts["gear"] = [device("u", "ups", cuts=[[T0 + 60, T0 + 150]]), device("sw", ports={"1": port("1")})]
        made = self.make()
        for which in ("whole", "devices"):
            sheets = {sheet.title: sheet for sheet in report.sheets_of(made, "ko", which)}
            self.assertIn("스위치와 전원 장치", sheets)
            self.assertEqual({len(row) for row in sheets["스위치와 전원 장치"].rows}, {len(sheets["스위치와 전원 장치"].columns)})
            self.assertNotIn("평균 (W)", [heading for heading, _ in sheets["스위치와 전원 장치"].columns])  # Nobody measures it here.
            self.assertEqual([row[:4] for row in sheets["모델별 합"].rows], [["스위치", "Maker", "M1", 1], ["UPS", "Maker", "M1", 1]])
        self.assertEqual({sheet.title: sheet for sheet in report.sheets_of(made, "ko")}["정전 기록"].rows, [[T0 + 60, T0 + 150, 1.5, "u"]])
        for reader in ("ko", "en"):
            self.assertTrue(report.excel(made, reader, SEOUL))

    def test_the_mail_with_what_there_is(self):
        self.facts["gear"] = [device("a"), device("b"), device("u", "ups", model="U9")]
        subject, text = report_mail.short_devices(self.make(), "Demo", "ko")
        self.assertIn("Demo", subject)
        self.assertIn("- 스위치와 전원 장치: 3", text)
        self.assertIn("- 2 x Maker M1", text)


class Inspection(unittest.TestCase):
    def one(self, name="sw", kind="switch", reach="ok", load=None, wrong=()):
        return {"server": f"gear:{name}", "label": name, "kind": kind, "reach": reach, "load": load, "wrong": list(wrong)}

    def line(self, *devices, **more):
        return [row for row in lines_of(all_is_well(gear=list(devices), **more)) if row["id"] == "gear"]

    def test_where_there_are_none_there_is_no_line(self):
        self.assertEqual(states(all_is_well(), "gear"), [])

    def test_all_is_well(self):
        [row] = self.line(self.one(), self.one("u", "ups", load=41.6))
        self.assertEqual((row["state"], row["count"], len(row["says"])), ("ok", 0, 2))
        self.assertIn("42%", row["says"][1])

    def test_a_problem_stands_here_and_not_with_the_servers(self):
        found = [problem("link.down:gear:sw:7", "sw 포트 7 연결 끊김", server="gear:sw"), problem("ups.power:gear:u", "u 정전", server="gear:u"), problem("link.down:n1:eno1", "n1 eno1", server="n1")]
        devices = [self.one(wrong=[("포트 7 연결 끊김", "bad")]), self.one("u", "ups")]
        [row] = self.line(*devices, problems=found)
        self.assertEqual((row["state"], sorted(one["title"] for one in row["wrong"])), ("bad", ["sw 포트 7 연결 끊김", "u 정전"]))
        self.assertEqual([one["title"] for given in lines_of(all_is_well(gear=devices, problems=found)) if given["id"] == "links" for one in given["wrong"]], ["n1 eno1"])

    def test_what_no_alarm_speaks_of_yet(self):
        [row] = self.line(self.one(wrong=[("팬 1 고장", "bad")]), self.one("p", "pdu", wrong=[("뱅크 2 거의 가득 참", "warn")]))
        self.assertEqual((row["state"], [one["title"] for one in row["wrong"]]), ("bad", ["sw 팬 1 고장", "p 뱅크 2 거의 가득 참"]))

    def test_who_does_not_speak_is_never_called_fine(self):
        rows = self.line(self.one(), self.one("away", reach="refused"), self.one("fresh", reach="new"))
        self.assertEqual([row["state"] for row in rows], ["ok", "unknown", "unknown"])
        self.assertIn("away", rows[1]["says"][0])
        self.assertIn("장비 1대가", rows[0]["says"][0])
        self.assertEqual([row["state"] for row in self.line(self.one(reach="refused"))], ["unknown"])
        self.assertEqual(states(all_is_well(gear=None), "gear"), ["unknown"])

    def test_the_words_are_those_of_the_areas(self):
        self.assertEqual(inspection.AREAS["gear"][0], "room")


if __name__ == "__main__":
    unittest.main()
