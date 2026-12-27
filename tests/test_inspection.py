"""Checks of the inspection report: every area, and above all that nothing is called fine that nobody could see."""

from __future__ import annotations

import json
import time
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from fastapi.testclient import TestClient

from backend import alerts, d_aquila, inspection, language, ledger
from backend.inspection import Facts


NOW = 1_800_000_000.0
SEOUL = timezone(timedelta(hours=9))

FINE = {"stopped": [], "missing": []}


def server(name="n1", **more):
    return {"name": name, "label": name, "on": True, "own": False, "virtual": False, "gpu_total": 0, "gpus": 0, "asleep": False, "planned": False, "hottest": None, **more}


def problem(key, title="something", **more):
    return {"key": key, "kind": key.split(":")[0], "urgent": alerts.is_urgent(key), "sure": True, "server": "", "title": title, "detail": "", "since": NOW - 7200, "taken": None, "paused": False, **more}


def disk(state="ok", place="b:1", **more):
    return {"place": place, "box": "b", "name": f"b {place[-1]}", "state": state, "why": "", "server": "n1", "looked": NOW - 60, **more}


def facts(**more):
    """A small cluster of which everything is known, and all is well."""
    return Facts(**{
        "now": NOW, "zone": SEOUL, "looked": 30.0, "problems": [], "servers": [server("n1", own=True), server("n2")], "prometheus": "ok", "slurm": "ok",
        "nodes": [{"name": name, "condition": "idle", "planned": False} for name in ("n1", "n2")], "links": 2, "links_known": 2, "clocks": 2, "inside": {"n1": FINE, "n2": FINE},
        "spaces": [{"name": "/", "percent": 40.0, "silent": False}, {"name": "n2 /", "percent": 71.0, "silent": False}], "spaces_of": {"n1", "n2"}, "storage": [],
        "disks": [disk(), disk(place="b:2", server="n2")], "parts": [{"name": name, "label": name, "count": 10, "old": False, "bad": [], "warn": []} for name in ("n1", "n2")],
        "air": {"n1": 22.0, "n2": 24.0}, "watts": 1234.0, "programs": [{"name": "n1", "up": True, "answered": True}, {"name": "n2", "up": True, "answered": True}],
        "ways": ["mail"], "ways_last": {"mail": {"time": NOW - 999, "ok": True, "detail": ""}}, "copies": [{"time": NOW - 3600}], "warranty": [{"label": "n1", "until": "2030-01-01", "days": 900}], **more,
    })


def rows(given):
    return [row for group in inspection.make(given)["groups"] for row in group["rows"]]


def states(given, area):
    return [row["state"] for row in rows(given) if row["id"] == area]


class SheetTests(unittest.TestCase):
    def test_memory_errors_and_damaged_connections(self):
        said = lambda given, area: [text for row in rows(given) if row["id"] == area for text in row["says"]]  # noqa: E731
        fine = "자꾸 끊기거나 전송 오류가 늘고 있는 연결도 없습니다."
        self.assertNotIn(fine, said(facts(), "links"))
        self.assertIn(fine, said(facts(damage=True), "links"))
        broken = problem("link.down:n1:eno1 errors weak", server="n1")
        self.assertEqual((states(facts(damage=True, problems=[broken]), "links"), fine in said(facts(damage=True, problems=[broken]), "links")), (["warn"], False))
        self.assertIn("서버 2대의 메모리 오류 기록도 확인했습니다.", said(facts(counted=2), "parts"))
        self.assertIn("서버 2대의 메모리 오류 기록에 고장 징후가 없습니다.", said(facts(counted=2, parts=[]), "parts"))
        bad = problem("part.failed:n1:memory errors", server="n1")
        self.assertEqual((states(facts(counted=2, parts=[], problems=[bad]), "parts"), said(facts(counted=2, parts=[], problems=[bad]), "parts")), (["bad"], ["서버 2대의 메모리 오류 기록을 확인했습니다."]))

    def test_a_problem_with_a_part_where_nobody_can_count_the_parts(self):
        """Less memory is seen without any board. And right after a start nobody knows the parts yet."""
        less = problem("part.failed:n1:memory size weak", server="n1", urgent=False)
        silent = [{"name": "n1", "label": "n1", "count": 0, "old": False, "bad": [], "warn": []}]
        for parts in (silent, [], None):
            with self.subTest(parts):
                first, *others = [row for row in rows(facts(parts=parts, problems=[less])) if row["id"] == "parts"]
                self.assertEqual((first["state"], first["says"], [one["title"] for one in first["wrong"]]), ("warn", ["서버 1대의 부품에 문제가 있습니다."], [less["title"]]))
                self.assertEqual([row["state"] for row in others], ["unknown"] if parts != [] else [])

    def test_a_good_day(self):
        made = inspection.make(facts())
        self.assertEqual((made["result"]["state"], made["result"]["unknown"]), ("ok", 0))
        self.assertEqual({row["state"] for row in rows(facts())}, {"ok"})
        self.assertIn("서버 2대가 모두 켜져 있고 응답합니다.", [text for row in rows(facts()) for text in row["says"]])
        self.assertEqual([group["id"] for group in made["groups"]], ["cluster", "storage", "room", "aquila"])

    def test_what_goes_on_inside_the_servers(self):
        found = [problem("service.failed:n1:munge.service", "n1 munge 서비스 멈춤"), problem("storage.down:n2 folder /data", "n2 /data 연결 안 됨"), problem("server.restarted:n2", "n2 저절로 다시 켜짐")]
        given = facts(problems=found, storage=[{"name": "oss01", "state": "ok"}])
        self.assertEqual((states(given, "inside"), states(given, "storage"), states(given, "servers")), (["bad"], ["ok"], ["ok"]))
        self.assertEqual(states(facts(problems=found[2:]), "inside"), ["warn"])
        before = next(row for row in rows(facts(inside={"n1": {"stopped": ["lldpd"], "missing": ["/data"]}, "n2": FINE})) if row["id"] == "inside")
        self.assertEqual((before["state"], before["says"][1:]), ("ok", ["D-aquila가 살펴보기 전부터 멈춰 있던 서비스가 1개 있습니다: n1 lldpd", "D-aquila가 살펴보기 전부터 빠져 있던 폴더가 1개 있습니다: n1 /data"]))
        # A server without the program is not called fine, and neither is one that is off.
        self.assertEqual((states(facts(inside={"n1": FINE}), "inside"), states(facts(inside=None), "inside")), (["ok", "unknown"], ["unknown"]))

    def test_what_is_not_there_has_no_line(self):
        there = {row["id"] for row in rows(facts(slurm="none", nodes=[]))}
        self.assertFalse(there & {"slurm", "gpus", "storage"})
        self.assertNotIn("slurm", {row["id"] for row in rows(facts(nodes=[]))})  # It has nothing but login servers.

    def test_nothing_known_is_never_fine(self):
        """Every question went wrong. No area may say that it is fine."""
        empty = Facts(now=NOW, prometheus="away", slurm="away")
        self.assertNotIn("ok", {row["state"] for row in rows(empty)})
        self.assertEqual(inspection.make(empty)["result"]["state"], "unknown")

    def test_two_servers_with_nothing_but_node_exporter(self):
        given = facts(slurm="none", nodes=[], disks=[], parts=[{"name": name, "label": name, "count": 0, "old": False, "bad": [], "warn": []} for name in ("n1", "n2")], air={}, watts=None, warranty=[], undated=2)
        made = inspection.make(given)
        unknown = {row["id"] for row in rows(given) if row["state"] == "unknown"}
        self.assertEqual(unknown, {"disks", "parts", "room", "warranty"})
        self.assertTrue(all(row["needs"] for row in rows(given) if row["state"] == "unknown"))
        # What was never set up is told, but it does not raise the alarm every morning.
        self.assertEqual((made["result"]["state"], made["result"]["unknown"]), ("ok", 4))

    def test_prometheus_away(self):
        """What it told before is not known now. That must not look like a good day."""
        given = facts(
            prometheus="away", programs=None, slurm="none", nodes=[], servers=[server("n1", own=True)], noted=["n2"], spaces=[{"name": "/", "percent": 40.0, "silent": False}], spaces_of=set(),
            links=None, clocks=None, gpus={"n2": 4}, disks=[disk(looked=NOW - 60), disk(place="b:2", server="n2", looked=NOW - 86400)],
        )
        made = inspection.make(given)
        for area in ("links", "clocks", "collecting"):
            self.assertEqual(states(given, area), ["unknown"], area)
        for area in ("servers", "space", "disks"):
            self.assertEqual(states(given, area), ["ok", "unknown"], area)
        self.assertEqual(states(given, "gpus"), ["unknown"])
        self.assertEqual(made["result"]["state"], "unknown")
        self.assertTrue(inspection.short_form(made, "Demo", "ko", SEOUL)[0].startswith("[확인 필요] "))

    def test_a_problem_stands_in_one_line_only(self):
        given = facts(
            servers=[server("n1"), server("n2", on=False), server("n3")], nodes=[{"name": "n1", "condition": "idle", "planned": False}, {"name": "n2", "condition": "down", "planned": False}, {"name": "n3", "condition": "down", "planned": False}],
            problems=[problem("node.down:n2", "n2 꺼짐", server="n2"), problem("node.down:n3", "n3 Slurm", server="n3"), problem("aquila.trouble:channel:mail", "메일"), problem("brand.new:x", "모르는 것")], spaces_of={"n1", "n2", "n3"},
        )
        told = [(row["id"], one["title"]) for row in rows(given) for one in row["wrong"]]
        self.assertEqual(told, [("servers", "n2 꺼짐"), ("slurm", "n3 Slurm"), ("slurm", "작업에 쓸 수 없는 노드 1대"), ("watching", "모르는 것"), ("alarms", "메일")])
        self.assertEqual(inspection.make(given)["result"]["state"], "bad")

    def test_disks_behind_a_raid_controller(self):
        """Nobody would hear of it when one of them breaks. The servers that do not see all their disks say so themselves, and one without any disk has none."""
        row = {"servers": ["n2"], "card": "PERC H965i Front", "why": "…", "todo": "do this"}
        lines = lambda **more: [(one["state"], one["says"], one["needs"]) for one in rows(facts(**more)) if one["id"] == "disks"]  # noqa: E731
        told = ("unknown", ["서버 1대는 디스크가 RAID 컨트롤러(PERC H965i Front) 뒤에 있어서 고장이 있는지 볼 수 없습니다: n2"], "do this")
        self.assertEqual(lines(disks=[disk()], hidden=[row], tells={"n1", "n2"}), [("ok", ["디스크 1개가 모두 정상입니다."], ""), told])
        self.assertEqual(lines(disks=[disk(), disk(place="b:2", server="n2")], hidden=[row], tells={"n2"})[1:], [told])
        self.assertEqual(lines(disks=[disk()], tells={"n2"}), [("ok", ["디스크 1개가 모두 정상입니다."], "")])
        self.assertEqual([says for state, says, _ in lines(disks=[disk()]) if state == "unknown"], [["서버 1대의 디스크에 고장이 있는지 볼 수 없습니다: n2"]])
        self.assertIn("RAID controller (PERC H965i Front)", language.say(told[1][0], "en"))

    def test_a_server_that_is_off_before_any_alarm(self):
        self.assertEqual(states(facts(servers=[server("n1"), server("n2", on=False)]), "servers"), ["bad"])
        self.assertEqual(states(facts(servers=[server("n1"), server("n2", on=False, asleep=True)]), "servers"), ["ok"])
        self.assertEqual(states(facts(servers=[server("n1"), server("n2", on=False, planned=True)]), "servers"), ["ok"])
        self.assertEqual(states(facts(servers=[server("n1"), server("n2", on=None)]), "servers"), ["ok", "unknown"])

    def test_what_has_just_begun_says_so(self):
        """Otherwise a server is broken before the first alarm, only to be watched right after it, and broken again."""
        told = [(row["state"], row["wrong"][0]["new"]) for row in rows(facts(problems=[problem("server.down:n2", server="n2", sure=False)])) if row["wrong"]]
        self.assertEqual(told, [("bad", True)])

    def test_gpus(self):
        eight = server("n1", gpu_total=8, gpus=8, hottest=61.0)
        self.assertEqual(states(facts(servers=[eight]), "gpus"), ["ok"])
        self.assertEqual(states(facts(servers=[eight, server("n2", gpu_total=8)]), "gpus"), ["ok", "unknown"])
        self.assertEqual(states(facts(servers=[eight, server("n2", gpu_total=8, on=False)]), "gpus"), ["ok", "unknown"])
        lost = facts(servers=[server("n1", gpu_total=8, gpus=7)], gpus={"n1": 8}, problems=[problem("gpu.failed:n1", server="n1")])
        self.assertEqual(states(lost, "gpus"), ["bad"])

    def test_disks(self):
        self.assertEqual(states(facts(disks=[disk("failed"), disk(place="b:2", server="n2")]), "disks"), ["bad"])
        told = facts(disks=[disk("warn"), disk(place="b:2", server="n2")], problems=[problem("disk.failed:b:1 weak")])
        self.assertEqual([row["count"] for row in rows(told) if row["id"] == "disks"], [1])
        self.assertEqual(states(facts(disks=[disk("unknown"), disk(place="b:2", server="n2")]), "disks"), ["ok", "unknown"])
        self.assertEqual(states(facts(disks=[disk("unknown", looked=NOW - 9000), disk(place="b:2", server="n2")]), "disks"), ["ok", "unknown"])

    def test_space(self):
        full = [{"name": "/scratch", "percent": 97.0, "silent": False}, {"name": "/home", "percent": None, "silent": True}]
        self.assertEqual(states(facts(spaces=full), "space"), ["warn", "unknown"])

    def test_nobody_hears_of_an_alarm(self):
        self.assertEqual(states(facts(ways=[]), "alarms"), ["warn"])
        self.assertEqual(states(facts(ways_last={}), "alarms"), ["unknown"])
        self.assertEqual(states(facts(ways_last={"mail": {"time": NOW, "ok": False, "detail": "no"}}), "alarms"), ["warn"])

    def test_an_alarm_that_only_some_got(self):
        """Nobody writes that it did not go out when one of several addresses was refused, and a way that is really broken comes first."""
        some, none = {"time": NOW - 60, "ok": False, "partly": True, "detail": "gone@example.com"}, {"time": NOW - 90, "ok": False, "detail": "no"}
        for ways, title, last in (({"mail": some}, "마지막 알림이 일부에게만 나감", True), ({"mail": some, "slack": none}, "마지막 알림이 나가지 않음", True), ({"slack": none}, "마지막 알림이 나가지 않음", False)):
            row = next(row for row in rows(facts(ways=list(ways), ways_last=ways)) if row["id"] == "alarms")
            self.assertEqual([one["title"] for one in row["wrong"]], [title])
            self.assertEqual("마지막으로 보낸 시각" in json.dumps(row, ensure_ascii=False), last)

    def test_a_copy_that_is_old(self):
        self.assertEqual(states(facts(copies=[{"time": NOW - 5 * 86400}]), "copies"), ["warn"])
        self.assertEqual(states(facts(copies=[]), "copies"), ["unknown"])

    def test_what_was_bought_together_is_one_line(self):
        ended = [{"label": f"n{number}", "until": "2026-01-01", "days": -5} for number in range(1, 5)]
        self.assertEqual([(one["title"], one["detail"]) for row in rows(facts(warranty=ended)) for one in row["wrong"]], [("보증이 끝남: 2026-01-01", "n1, n2, n3, n4")])

    def test_right_after_the_start_nobody_is_sent_to_check_a_program(self):
        early = facts(looked=None, links=None, clocks=None)
        self.assertEqual({row["needs"] for row in rows(early) if row["state"] == "unknown"}, {inspection.IN_A_MOMENT})

    def test_the_watching_that_stands_still(self):
        for looked in (None, 4000.0):
            self.assertEqual(inspection.make(facts(looked=looked))["result"]["state"], "unknown")

    def test_a_strange_value_costs_one_area_only(self):
        with self.assertLogs("uvicorn.error", "ERROR"):
            made = rows(facts(warranty=[{"label": "n1", "until": "x", "days": None}]))
        self.assertEqual([row["state"] for row in made if row["id"] == "warranty"], ["unknown"])
        self.assertEqual({row["state"] for row in made if row["id"] != "warranty"}, {"ok"})

    def test_a_long_list_is_cut_but_counted(self):
        many = facts(warranty=[{"label": f"n{number}", "until": f"{number}", "days": -5} for number in range(300)])
        row = next(row for row in rows(many) if row["id"] == "warranty")
        self.assertEqual((len(row["wrong"]), row["count"], inspection.make(many)["result"]["warn"]), (inspection.MOST_WRONG, 300, 300))


class PastTests(unittest.TestCase):
    def test_what_broke_and_what_was_mended(self):
        begin = NOW - 86400
        troubles = [
            {"title": "a", "reason": "", "since": begin - 500, "ended": begin + 500}, {"title": "b", "reason": "", "since": begin + 100, "ended": None}, {"title": "c", "reason": "", "since": begin + 200, "ended": begin + 900},
        ]
        disks = [{"name": "box", "slot": 3, "what": "replaced", "time": begin + 5}, {"name": "box", "slot": 4, "what": "failed", "time": begin + 5}]
        past = inspection.past(troubles, disks, begin, NOW, 0, begin)
        self.assertEqual(past["says"], ["새로 생긴 장애 2건, 해결된 장애 2건, 아직 이어지는 장애 1건입니다."])
        self.assertEqual(([row["title"] for row in past["rows"]], [row["title"] for row in past["disks"]], past["whole"]), (["b", "c", "a"], ["box 3: 디스크를 바꿈"], True))

    def test_the_hour_that_is_just_over_is_written_down_a_little_later(self):
        """The mail of eight o'clock is made in the first seconds after eight."""
        full = int(NOW // 3600) * 3600
        history = mock.Mock(hours=lambda begin, end: [(when, {}) for when in range(int(begin), full - 3600, 3600)])
        with mock.patch.multiple(d_aquila, HISTORY=history, LEDGER=mock.Mock(disks=lambda begin, end: [])), mock.patch.object(d_aquila.report, "troubles", return_value={"rows": []}):
            for later, off in ((1, False), (100, False), (200, True)):
                says = " ".join(d_aquila.inspection_past(1, full + later)["says"])
                self.assertEqual("꺼져 있어서" in says, off, later)

    def test_each_mail_goes_on_where_the_last_one_ended(self):
        """A month has 31 days, a mail can be late or never go out, and a day on which the clocks go back has 25 hours. What happened then has to be in one of the mails."""
        berlin, eight = ZoneInfo("Europe/Berlin"), lambda zone, *day: datetime(*day, 8, tzinfo=zone).timestamp()
        for when, begin, now, zone, since, *went in (
            ("month", date(2026, 12, 1), eight(SEOUL, 2027, 1, 1), SEOUL, eight(SEOUL, 2026, 12, 1)),
            ("month", date(2027, 2, 1), eight(SEOUL, 2027, 3, 1), SEOUL, eight(SEOUL, 2027, 1, 30)),
            ("day", date(2026, 12, 31), eight(SEOUL, 2027, 1, 1) + 7 * 3600, SEOUL, eight(SEOUL, 2026, 12, 31)),
            ("day", date(2026, 12, 31), eight(SEOUL, 2027, 1, 1), SEOUL, eight(SEOUL, 2026, 12, 31)),
            ("week", date(2027, 10, 25), eight(berlin, 2027, 11, 1), berlin, eight(berlin, 2027, 10, 25)),
            ("day", date(2026, 12, 31), eight(SEOUL, 2027, 1, 1), SEOUL, eight(SEOUL, 2026, 12, 29), eight(SEOUL, 2026, 12, 29)),
            ("day", date(2026, 12, 31), eight(SEOUL, 2027, 1, 1), SEOUL, eight(SEOUL, 2026, 12, 31), eight(SEOUL, 2026, 12, 31) + 60),
        ):
            here = {"SERVER_ZONE": zone, "INSPECTED": {}, "HISTORY": mock.Mock(hours=lambda begin, end: []), "LEDGER": mock.Mock(disks=lambda begin, end: [], fact=dict(zip(["report_until:check"], went)).get), "inspection_facts": lambda: facts(now=now)}  # noqa: B023
            with (
                mock.patch.multiple(d_aquila, **here), mock.patch.object(d_aquila.time, "time", lambda: now), mock.patch.object(d_aquila.report, "troubles", return_value={"rows": []}) as troubles,  # noqa: B023
                mock.patch.object(d_aquila.messages, "mail_ready", return_value=True), mock.patch.object(d_aquila.messages, "send_mail"),
            ):
                d_aquila.send_report("check", when, begin, begin, ["a@example.com"], "ko")
            self.assertEqual(troubles.call_args.args[1:], (since, now, now), (when, begin))

    def test_a_time_in_which_nobody_watched(self):
        begin = NOW - 86400
        self.assertIn("5시간", inspection.past([], [], begin, NOW, 5, begin)["says"][1])
        for known in (None, NOW - 3600):
            past = inspection.past([], [], begin, NOW, 0, known)
            self.assertEqual((past["whole"], len(past["says"])), (False, 2))


class MailTests(unittest.TestCase):
    def test_the_subject_tells_the_result(self):
        subject, text = inspection.short_form(inspection.make(facts()), "Demo", "ko", SEOUL)
        self.assertEqual(subject, "[정상] Demo 점검 보고서 2027-01-15")
        self.assertIn("서버 2대가 모두", text)
        subject, text = inspection.short_form(inspection.make(facts(copies=[])), "Demo", "ko", SEOUL)
        self.assertEqual(subject, "[정상] Demo 점검 보고서 2027-01-15 (확인 못 함 1)")

    def test_what_was_never_set_up_is_short(self):
        """The same nine things every morning. What was lost says what to do."""
        _, text = inspection.short_form(inspection.make(facts(air={}, looked=9000.0)), "Demo", "ko", SEOUL)
        self.assertNotIn("BMC", text)
        self.assertIn("- 서버실 온도와 전력: 서버실의 온도를 볼 수 없습니다.", text)
        self.assertIn("D-aquila를 다시 켜고", text)

    def test_names_at_the_end_do_not_run_into_the_next_sentence(self):
        _, text = inspection.short_form(inspection.make(facts(inside={"n1": {"stopped": ["lldpd"], "missing": ["/data"]}, "n2": FINE})), "Demo", "ko", SEOUL)
        self.assertRegex(text, r"1개 있습니다: n1 lldpd\. D-aquila가 .* 1개 있습니다: n1 /data\n")

    def test_english(self):
        begin = NOW - 86400
        given = facts(problems=[problem("server.down:n2", "n2 서버 응답 없음", server="n2")], copies=[], undated=3, disks=[], ways=[], air={}, spaces=[{"name": "/x", "percent": 99.0, "silent": False}, {"name": "/y", "percent": None, "silent": True}])
        made = inspection.make(given) | {"past": inspection.past([{"title": "n2 서버 응답 없음", "reason": "", "since": begin + 5, "ended": None}], [], begin, NOW, 3, begin)}
        subject, text = inspection.short_form(made, "Demo", "en", SEOUL)
        self.assertTrue(subject.startswith("[Needs a look] Demo inspection"), subject)
        self.assertEqual([line for line in text.splitlines() if language.KOREAN.search(line)], [])


class AddressTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        book = ledger.Ledger(Path(folder.name) / "ledger.sqlite3", SEOUL)
        self.addCleanup(book.close)
        roles = {"root": "admin", "op": "operator", "alice": "user"}
        for name, value in {"LEDGER": book, "INSPECTED": {}, "session_user": lambda cookie: cookie, "user_role": lambda user: roles.get(user, "user")}.items():
            patch = mock.patch.object(d_aquila, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.client = TestClient(d_aquila.app)

    def ask(self, user="op", query="days=1"):
        return self.client.get(f"/api/inspection?{query}", headers={"Cookie": f"{d_aquila.SESSION_COOKIE}={user}"})

    def test_who_may_see_it(self):
        with mock.patch.object(d_aquila, "inspection_facts", lambda: facts(now=time.time())):
            self.assertEqual([self.ask(user).status_code for user in ("root", "op", "alice")], [200, 200, 403])
            self.assertEqual(self.ask(query="days=5").status_code, 422)
            self.assertEqual(self.ask().json()["result"]["state"], "ok")

    def test_on_a_server_where_nothing_answers(self):
        """The real gathering, with every question going wrong."""
        def broken(*_args, **_more):
            raise HTTPException(status_code=503, detail="no")

        def strange(*_args, **_more):
            raise ValueError("strange")

        with mock.patch.multiple(d_aquila, prometheus=broken, run_command=broken, upkeep_servers=strange, every_disk=strange, disks_view=strange, parts_view=strange, storage_view=strange, alarms_in_use=strange):
            answer = self.ask(query="days=7&fresh=true")
        self.assertEqual(answer.status_code, 200, answer.text)
        made = answer.json()
        self.assertEqual(made["result"]["state"] in {"unknown", "warn", "bad"}, True)
        told = {row["id"]: row["state"] for group in made["groups"] for row in group["rows"]}
        for area in ("servers", "space", "storage", "disks", "parts", "alarms"):
            self.assertEqual(told.get(area), "unknown", area)


if __name__ == "__main__":
    unittest.main()
