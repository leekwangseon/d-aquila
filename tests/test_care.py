"""Checks of pauses, of who looks after a problem, of the reminder in the morning and of ways that do not work. The clock is set by hand."""

import json
import math
import tempfile
import threading
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

from backend import alerts, care, d_aquila, messages
from backend.alerts import Findings, Problem
from tests.test_alerts import TOKEN, WebServer, WithMailServer


SEOUL = ZoneInfo("Asia/Seoul")
HOUR, DAY = 3600, 86400
at = lambda day, hour, minute=0: datetime(2026, 3, day, hour, minute, tzinfo=SEOUL).timestamp()  # noqa: E731
node = lambda name: Problem("node.down", name, f"{name} 꺼짐", "Slurm 상태 DOWN", server=name)  # noqa: E731
disk = lambda name, more="": Problem("disk.failed", f"{name}/bay:1{more}", f"{name} 1번 디스크 {'이상 징후' if more == ' weak' else '고장'}", server=name)  # noqa: E731


class CareCase(WithMailServer):
    def setUp(self):
        super().setUp()
        self.found = Findings()
        self.options = self.server.settings()
        patch = mock.patch.object(alerts, "started_at", lambda: 0.0)
        patch.start()
        self.addCleanup(patch.stop)
        self.watcher = self.make()
        self.now = at(2, 1)

    def make(self):
        return alerts.Watcher(self.folder, [alerts.Look(lambda: self.found)], lambda: self.options, lambda: alerts.Writer("Demo", SEOUL))

    def until(self, end, bad=(), good=(), every=60):
        """Goes on from where it stands. What was bad before and is not any more is over."""
        gone = {problem.key for problem in self.found.bad} | self.found.good
        self.found = Findings(list(bad), (gone | set(good)) - {problem.key for problem in bad})
        while self.now < end:
            self.watcher.step(self.now)
            self.now += every

    def web(self, **more):
        web = WebServer()
        self.addCleanup(web.stop)
        self.options.update({"slack_webhook_url": f"{web.url}/slack", **more})
        return web

    def shown(self, key):
        return next(row for row in self.watcher.problems.now(self.now) if row["key"] == key)


class PauseTests(CareCase):
    def test_what_begins_in_a_pause_is_told_when_it_is_over(self):
        self.watcher.pauses.add("n1", at(2, 3), "alice", "", self.now)
        self.until(at(2, 2), [node("n1"), node("n2")])
        self.assertEqual(self.subjects, ["[D-aquila] 장애: n2 꺼짐"])
        self.assertEqual((self.shown("node.down:n1")["paused"], self.shown("node.down:n2")["paused"]), (True, False))
        self.watcher = self.make()  # An update in the middle.
        self.until(at(2, 2, 58), [node("n1"), node("n2")])
        self.assertEqual(len(self.subjects), 1)
        self.until(at(2, 3, 10), [node("n1"), node("n2")])
        self.assertEqual(self.subjects[1:], ["[D-aquila] 장애: n1 꺼짐"])
        self.assertFalse(self.shown("node.down:n1")["paused"])

    def test_what_is_over_before_the_pause_ends_is_never_told_but_remembered(self):
        self.watcher.pauses.add("", at(2, 3), "alice", "", self.now)
        self.until(at(2, 2), [node("n1")])
        self.until(at(2, 4))
        self.assertEqual((self.subjects, self.watcher.problems.items), ([], {}))
        self.assertEqual([row["place"] for row in self.watcher.problems.history()], ["n1"])

    def test_the_end_of_what_was_told_comes_in_a_pause_as_well(self):
        self.until(at(2, 2), [node("n1")])
        self.watcher.pauses.add("", at(2, 9), "alice", "", self.now)
        self.until(at(2, 3), [node("n2")])
        self.assertEqual(self.subjects, ["[D-aquila] 장애: n1 꺼짐", "[D-aquila] 해결: n1 꺼짐"])
        text = self.server.mails[1][1].get_content()
        self.assertIn("알림을 잠시 멈춘 장애가 1건 있습니다.", text)
        self.assertNotIn("지금 남은 장애는 없습니다", text)

    def test_one_server_has_many_names(self):
        self.watcher.pauses.add("N1.cluster", at(2, 9), "alice", "", self.now)
        hushed = self.watcher.pauses.hushed(self.now)
        self.assertEqual([hushed(name) for name in ("n1", "n1.other", "n10", "", "10.0.0.1")], [True, True, False, False, False])
        self.watcher.pauses.add("10.0.0.1", at(2, 9), "alice", "", self.now)
        self.assertEqual([self.watcher.pauses.hushed(self.now)(name) for name in ("10.0.0.1", "10.0.0.2")], [True, False])

    def test_maintenance_in_slurm_is_a_pause(self):
        self.watcher.resting = {"n1", "10.0.0.1"}
        self.until(at(2, 2), [disk("n1"), Problem("gpu.failed", "n1", "n1 GPU", server="n1.cluster")])
        self.assertEqual((self.subjects, self.shown("disk.failed:n1/bay:1")["paused"]), ([], True))
        self.watcher.resting = set()
        self.until(at(2, 3), [disk("n1")])
        self.assertEqual(self.subjects, ["[D-aquila] 장애: n1 1번 디스크 고장"])

    def test_the_server_itself_was_off(self):
        """Nobody paused that."""
        self.until(at(2, 2))
        self.watcher.pauses.add("", at(2, 9), "alice", "", self.now)
        self.watcher, self.now = self.make(), at(2, 5)
        self.until(at(2, 5, 10))
        self.assertEqual(self.subjects, ["[D-aquila] D-aquila가 멈췄다가 다시 시작했습니다"])

    def test_a_pause_while_the_clock_is_years_behind(self):
        """After a power failure somebody works on a server and wants two quiet hours. They stay two hours when the clock is put right."""
        years = 4000 * DAY
        self.until(at(2, 2))
        self.watcher, clock = self.make(), at(2, 3) - years
        with mock.patch.object(alerts, "started_at", lambda: clock - 90), mock.patch.object(alerts.time, "time", lambda: clock), mock.patch.object(d_aquila, "WATCHER", self.watcher), \
                mock.patch.object(d_aquila, "carer", return_value="alice"), mock.patch.object(d_aquila, "has_permission", return_value=True), mock.patch.object(d_aquila, "name_to_pause", lambda name: name), mock.patch.object(d_aquila, "audit"):
            self.found = Findings([node("n1")])
            self.watcher.step(clock, passed=30)
            [pause] = d_aquila.pause_alerts(d_aquila.PauseRequest(server="n1", until=clock + 2 * HOUR))["pauses"]
            for _ in range(20):
                clock += 30
                self.watcher.step(clock, passed=30)
            self.assertEqual(([row["paused"] for row in d_aquila.shown_problems("alice")["problems"]], self.subjects), ([True], []))
            clock += years
            for _ in range(10):
                clock += 30
                self.watcher.step(clock, passed=30)
            self.assertEqual([(row["id"], row["until"]) for row in care.Pauses(self.watcher.pauses.path).now(clock)], [(pause["id"], at(2, 5))])
            [story] = [row["story"] for row in self.watcher.problems.stories() if row["kind"] == "node.down"]
            self.assertEqual([step["until"] for step in story if step["what"] == "paused"], [at(2, 5)])
            self.assertEqual([subject for subject in self.subjects if "n1" in subject], [])
            left, clock = at(2, 5) - clock, at(2, 5)
            for passed in (left, 30, 30, 30):
                self.watcher.step(clock, passed=passed)
                clock += 30
            self.assertEqual([subject for subject in self.subjects if "n1" in subject], ["[D-aquila] 장애: n1 꺼짐"])

    def test_a_pause_right_after_the_clock_was_put_right(self):
        """The next look has still to find out. Somebody who pauses in these seconds is told that it counts, so it has to."""
        for behind, off in ((4000 * DAY, HOUR), (2400, 60), (2400, 2 * HOUR)):
            with self.subTest(behind=behind, off=off), tempfile.TemporaryDirectory() as folder:
                self.folder, self.now, self.found = Path(folder), at(2, 1), Findings()
                self.server.mails.clear()
                self.watcher = self.make()
                self.until(at(2, 2))
                self.watcher, clock = self.make(), at(2, 2) + off - behind
                with mock.patch.object(alerts, "started_at", lambda: clock - 90), mock.patch.object(alerts.time, "time", lambda: clock), mock.patch.object(d_aquila, "WATCHER", self.watcher), \
                        mock.patch.object(d_aquila, "carer", return_value="alice"), mock.patch.object(d_aquila, "has_permission", return_value=True), mock.patch.object(d_aquila, "name_to_pause", lambda name: name), mock.patch.object(d_aquila, "audit"):
                    for _ in range(3):
                        clock += 30
                        self.watcher.step(clock, passed=30)
                    clock += behind + 10
                    self.assertEqual(len(d_aquila.pause_alerts(d_aquila.PauseRequest(server="n1", until=clock + 2 * HOUR))["pauses"]), 1)
                    until, clock = clock + 2 * HOUR, clock - 10
                    self.found = Findings([node("n1")])
                    for _ in range(10):
                        clock += 30
                        self.watcher.step(clock, passed=30)
                    [pause] = self.watcher.pauses.now(clock)
                    self.assertAlmostEqual(pause["until"], until, delta=60)
                    self.assertEqual([subject for subject in self.subjects if "n1" in subject], [])

    def test_the_end_of_a_pause_in_the_story_of_what_is_over(self):
        """One that was set by the right clock, before the power failure, ends when it was meant to. One that was set after it moves with the clock."""
        self.until(at(2, 2))
        before = self.watcher.pauses.add("n1", at(2, 9), "alice", "", self.now)
        self.until(at(2, 2, 10))
        self.watcher, clock, right = self.make(), at(2, 3) - 90 * DAY, at(2, 3)
        with mock.patch.object(alerts, "started_at", lambda: clock - 90):
            for turn in range(40):
                clock += 30
                if turn == 20:
                    clock += 90 * DAY
                if turn == 1:
                    later = self.watcher.pauses.add("n2", self.watcher.looked + 6 * HOUR, "bob", "", self.watcher.looked)
                self.found = Findings([node("n1"), node("n2")] if turn < 8 else [], {"node.down:n1", "node.down:n2"} if turn >= 8 else set())
                self.watcher.step(clock, passed=30)
        steps = {step["pause"]: step for row in self.watcher.problems.stories() for step in row["story"] if step["what"] == "paused"}
        self.assertEqual({row["ended"] is None for row in self.watcher.problems.history()}, {False})
        self.assertEqual(steps[before["id"]]["until"], at(2, 9))
        self.assertAlmostEqual(steps[later["id"]]["until"], right + 6 * HOUR, delta=120)

    def test_a_second_pause_takes_the_place_of_the_first(self):
        pauses, now = self.watcher.pauses, self.now
        first = pauses.add("n1", now + 60, "alice", "  a\n b ", now)
        second = pauses.add("n1.cluster", now + HOUR, "bob", "x" * 900, now)
        self.assertEqual((first["why"], [(row["id"], len(row["why"])) for row in pauses.now(now)]), ("a b", [(second["id"], care.LONGEST_WHY)]))
        self.assertIsNone(pauses.end(first["id"], now))
        self.assertEqual((pauses.end(second["id"], now)["by"], pauses.now(now), pauses.end(second["id"], now)), ("bob", [], None))

    def test_two_people_at_once(self):
        pauses, now = self.watcher.pauses, self.now
        threads = [threading.Thread(target=pauses.add, args=(f"n{number}", now + HOUR, "alice", "", now)) for number in range(30)]
        [thread.start() for thread in threads]
        [thread.join() for thread in threads]
        self.assertEqual(len(pauses.now(now)), 30)
        self.assertEqual(len(care.Pauses(pauses.path).now(now)), 30)
        pauses.rename("n3", "gear:leaf-1")  # A switch may get another name while somebody works on it.
        self.assertEqual([row["server"] for row in care.Pauses(pauses.path).now(now) if row["server"] in {"n3", "gear:leaf-1"}], ["gear:leaf-1"])

    def test_a_file_that_somebody_wrote_into(self):
        path = Path(tempfile.mkdtemp(dir=self.folder)) / "pauses.json"
        good = {"id": "a", "server": "n1", "since": 1000, "until": 2000, "by": "alice", "why": None}
        for rows in ("text", [None, 5, {}, {**good, "until": 1000 + 90 * DAY}, {**good, "until": "2000"}, {**good, "since": True}, {**good, "server": None}, {**good, "until": math.inf}, good]):
            path.write_text(json.dumps({"pauses": rows}), encoding="utf-8")
            self.assertEqual([row["id"] for row in care.Pauses(path).now(1500)], ["a"] if isinstance(rows, list) else [])
        for text in ("[]", "{", ""):
            path.write_text(text, encoding="utf-8")
            self.assertEqual(care.Pauses(path).now(1500), [])
        path.write_text(json.dumps({"pauses": [{**good, "since": 1000 + DAY, "until": 2000 + DAY}]}), encoding="utf-8")
        self.assertEqual(care.Pauses(path).now(1500), [])  # The clock was a day ahead when it was made.

    def test_a_disk_that_is_full(self):
        with mock.patch.object(care.os, "replace", side_effect=OSError("full")), self.assertLogs(care.log):
            self.watcher.pauses.add("n1", self.now + HOUR, "alice", "", self.now)
        self.assertEqual(len(self.watcher.pauses.now(self.now)), 1)


class ReminderTests(CareCase):
    def test_once_every_morning_in_one_message(self):
        web = self.web(urgent_only=["slack"], teams_webhook_url="")
        hot = Problem("gpu.hot", "n3", "n3 GPU 91°C", server="n3")
        self.until(at(2, 2), [node("n1"), hot])
        self.until(at(2, 8, 55), [node("n1"), hot, node("n2")])
        told = len(self.subjects)
        self.until(at(2, 23), [node("n1"), hot, node("n2")])
        self.assertEqual(self.subjects[told:], ["[D-aquila] 아직 남은 장애: n1 꺼짐 외 1건"])
        self.assertEqual([asked["text"] for _, asked in web.heard][-1], "🔴 아직 남은 장애: n1 꺼짐 외 1건")
        text = self.server.mails[-1][1].get_content()
        self.assertIn("2026-03-02 01:00부터 8시간째", text)
        self.assertNotIn("GPU", text)
        self.until(at(4, 10), [node("n1"), hot, node("n2")], every=300)
        self.assertEqual(len(self.subjects[told:]), 3)

    def test_what_is_cared_for(self):
        """The other clusters do not hear who it is, and not why."""
        self.until(at(2, 2), [node("n1"), node("n2"), node("n3")])
        self.watcher.problems.take("node.down:n1", "alice", self.now)
        self.watcher.pauses.add("n2", at(2, 9), "alice", "", self.now)
        self.assertEqual(self.watcher.problems.cared(self.now), {"node.down:n1", "node.down:n2"})

    def test_who_heard_of_it_only_just_now_is_not_reminded(self):
        self.until(at(2, 6), [])
        self.until(at(2, 12), [node("n1")])
        self.assertEqual(self.subjects, ["[D-aquila] 장애: n1 꺼짐"])

    def test_what_somebody_took_or_paused_is_left_out(self):
        self.until(at(2, 8), [node("n1"), node("n2"), node("n3")])
        self.assertTrue(self.watcher.problems.take("node.down:n1", "alice", self.now))
        self.watcher.pauses.add("n2", at(2, 12), "alice", "", self.now)
        self.watcher = self.make()
        self.until(at(2, 14), [node("n1"), node("n2"), node("n3")])
        self.assertEqual(self.subjects[1:], ["[D-aquila] 아직 남은 장애: n3 꺼짐"])

    def test_a_restart_while_the_next_way_hangs_does_not_remind_twice(self):
        self.web()
        self.until(at(2, 8, 55), [node("n1")])
        send = messages.send

        def cut(channel, *rest):
            if channel == "slack":
                raise KeyboardInterrupt
            send(channel, *rest)

        with mock.patch.object(messages, "send", cut), self.assertRaises(KeyboardInterrupt):
            self.until(at(2, 9, 30), [node("n1")])
        self.watcher = self.make()
        self.until(at(2, 10), [node("n1")])
        self.assertEqual(self.subjects, ["[D-aquila] 장애: n1 꺼짐", "[D-aquila] 아직 남은 장애: n1 꺼짐"])

    def test_a_restart_at_nine_does_not_tell_twice(self):
        self.until(at(2, 9, 2), [node("n1")])
        self.watcher = self.make()
        self.until(at(2, 11), [node("n1")])
        self.assertEqual(len(self.subjects), 2)

    def test_it_can_be_switched_off(self):
        self.options["remind"] = False
        self.until(at(2, 14), [node("n1")])
        self.assertEqual(len(self.subjects), 1)

    def test_only_the_ways_that_told_it(self):
        self.until(at(2, 8, 30), [node("n1")])
        web = self.web()
        self.until(at(2, 14), [node("n1")])
        self.assertEqual([asked["text"] for _, asked in web.heard], ["🔴 장애: n1 꺼짐"])
        self.assertEqual(len(self.subjects), 2)

    def test_a_file_from_before_and_the_way_back(self):
        """An older version wrote no time and no names, and keeps what it does not know."""
        self.until(at(2, 8), [node("n1")])
        path = self.folder / "alerts.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(set(data), {"problems", "seen", "past", "reminded"})
        del data["reminded"], data["problems"]["node.down:n1"]["heard"]
        path.write_text(json.dumps(data), encoding="utf-8")
        self.watcher = self.make()
        self.until(at(2, 9, 30), [node("n1")])
        self.assertEqual(self.subjects[1:], ["[D-aquila] 아직 남은 장애: n1 꺼짐"])
        data["reminded"], item = ["x"], data["problems"]["node.down:n1"]
        item["heard"], item["taken"] = "yesterday", {"by": 5}
        path.write_text(json.dumps(data), encoding="utf-8")
        self.watcher, self.now = self.make(), at(3, 8, 50)
        self.until(at(3, 10), [node("n1")])
        self.assertEqual(len(self.subjects), 4)  # The first is about the long stop of D-aquila.
        self.assertIsNone(self.shown("node.down:n1")["taken"])


class TakeTests(CareCase):
    def test_the_name_stays_until_it_is_over(self):
        self.until(at(2, 2), [disk("n1", " weak")])
        self.assertTrue(self.watcher.problems.take("disk.failed:n1/bay:1 weak", "alice", self.now))
        self.assertTrue(self.watcher.problems.take("disk.failed:n1/bay:1 weak", "bob", self.now + 5))
        taken = {"by": "alice", "since": self.now}
        self.assertEqual(self.shown("disk.failed:n1/bay:1 weak")["taken"], taken)
        # It gets worse. That is told, and it is still the disk that alice looks after.
        self.until(at(2, 10), [disk("n1", " weak"), disk("n1")])
        self.assertEqual((self.shown("disk.failed:n1/bay:1")["taken"], len(self.subjects)), (taken, 2))
        self.until(at(2, 11))
        self.until(at(2, 12), [disk("n1")])
        self.assertIsNone(self.shown("disk.failed:n1/bay:1")["taken"])

    def test_letting_go(self):
        self.until(at(2, 2), [node("n1")])
        self.watcher.problems.take("node.down:n1", "alice", self.now)
        self.assertTrue(self.watcher.problems.take("node.down:n1", None, self.now))
        self.assertIsNone(self.shown("node.down:n1")["taken"])
        self.until(at(2, 2, 1))
        for key in ("node.down:n1", "node.down:n9", ""):
            self.assertFalse(self.watcher.problems.take(key, "alice", self.now))


class WayTests(CareCase):
    def test_the_others_tell_that_a_way_does_not_work(self):
        web = self.web(urgent_only=["slack"])
        self.server.refuse = {"ops@example.com"}
        self.until(at(2, 1, 20), [node("n1")])
        self.assertEqual([row["kind"] for row in self.watcher.problems.now(self.now)], ["node.down"])
        self.until(at(2, 2), [node("n1")])
        self.assertEqual([asked["text"] for _, asked in web.heard], ["🔴 장애: n1 꺼짐", "🔴 장애: 메일 알림이 나가지 않음"])
        row = self.shown("aquila.trouble:channel:mail")
        self.assertTrue(row["urgent"] and row["sure"])
        self.assertIn("메일 서버가 받는 사람 주소를 거절했습니다.", row["detail"])
        self.server.refuse = set()
        self.until(at(2, 3), [node("n1")])
        self.assertEqual(self.subjects, ["[D-aquila] 장애: n1 꺼짐"])  # Not a word about itself.
        self.assertEqual([asked["text"] for _, asked in web.heard][2:], ["🟢 해결: 메일 알림이 나가지 않음"])

    def test_a_way_that_works_again_for_all_but_one(self):
        """An address that is gone is refused for ever. The others get their mails, so the trouble is over."""
        web = self.web(urgent_only=["slack"])
        self.options["email_recipients"] = ["ops@example.com", "gone@example.com"]
        self.server.refuse = {"ops@example.com", "gone@example.com"}
        self.until(at(2, 2), [node("n1")])
        self.server.refuse = {"gone@example.com"}
        self.until(at(2, 3), [node("n1")])
        self.assertEqual([asked["text"] for _, asked in web.heard], ["🔴 장애: n1 꺼짐", "🔴 장애: 메일 알림이 나가지 않음", "🟢 해결: 메일 알림이 나가지 않음"])
        self.assertFalse(self.watcher.retry.last["mail"]["ok"])  # The settings go on showing which address it is.

    def test_a_way_that_is_not_used_any_more(self):
        web = self.web()
        web.answers["slack"] = (404, {})
        self.until(at(2, 2), [node("n1")])
        self.assertEqual(self.subjects, ["[D-aquila] 장애: n1 꺼짐", "[D-aquila] 장애: Slack 알림이 나가지 않음"])
        self.watcher = self.make()  # It is not forgotten in an update, and nothing is told twice.
        self.until(at(2, 2, 20), [node("n1")])
        self.options["slack_webhook_url"] = ""
        self.watcher.retry.start_over(["slack"])
        self.until(at(2, 3), [node("n1")])
        self.assertEqual(self.subjects[2:], ["[D-aquila] 알림 끝: Slack 알림이 나가지 않음"])

    def test_when_the_network_is_away_nobody_hears_of_every_way(self):
        web = self.web()
        self.options["teams_webhook_url"] = f"{web.url}/teams"
        self.server.refuse, web.answers = {"ops@example.com"}, {"slack": (500, {}), "teams": (500, {})}
        self.until(at(2, 3), [node("n1")])
        self.assertEqual(len(self.watcher.problems.now(self.now)), 4)
        self.server.refuse, web.answers, web.heard[:] = set(), {}, []
        self.until(at(2, 5), [node("n1")])
        self.assertEqual((self.subjects, [asked.get("text", "teams") for _, asked in web.heard]), (["[D-aquila] 장애: n1 꺼짐"], ["teams", "🔴 장애: n1 꺼짐"]))

    def test_telegram_and_one_bad_test(self):
        """A test that fails says nothing about messages that wait. One that arrives ends the trouble."""
        self.options.update(telegram_token=TOKEN, telegram_chats=[{"id": "7", "name": "Kim"}])
        retry = self.watcher.retry
        retry.record("telegram", self.now, "no")
        self.until(at(2, 3))
        self.assertEqual(self.watcher.problems.now(self.now), [])
        with mock.patch.object(alerts.messages, "telegram", side_effect=alerts.messages.Refused("no")):
            self.until(at(2, 4), [node("n1")])
        self.assertEqual(self.subjects, ["[D-aquila] 장애: n1 꺼짐", "[D-aquila] 장애: 텔레그램 알림이 나가지 않음"])
        with mock.patch.object(alerts.messages, "telegram", return_value={}) as sent:
            retry.record("telegram", self.now)
            self.until(at(2, 4, 10), [node("n1")])
        self.assertEqual((sent.call_count, self.subjects[2:]), (1, ["[D-aquila] 해결: 텔레그램 알림이 나가지 않음"]))

    def test_the_words_exist_in_english(self):
        for title in ("메일 알림이 나가지 않음", "텔레그램 알림이 나가지 않음"):
            self.assertNotRegex(alerts.language.say(title, "en"), "[가-힣]")
        writer = alerts.Writer("Demo", SEOUL)
        writer.language = "en"
        items = [{"title": "n1 꺼짐", "detail": "메일 서버가 받는 사람 주소를 거절했습니다. (no) 고친 뒤에 관리/설정의 '장애 알림'에서 시험 알림을 보내 보세요.", "since": self.now - 9 * HOUR}]
        for text in (*writer.still(items, self.now), *writer.ended([{**items[0], "ended": self.now}], 0, paused=2)):
            self.assertNotRegex(text, "[가-힣]")
        # As the version before wrote them down.
        for text in ("이메일 알림이 나가지 않습니다", "메일 서버가 받는 사람을 거절했습니다. (no) 고친 뒤에 관리/설정의 장애 알림에서 시험 알림을 보내 보세요."):
            self.assertNotRegex(writer.say(text), "[가-힣]")


class LimitTests(unittest.TestCase):
    def limits(self, stored):
        with mock.patch.object(d_aquila, "RUNTIME_CONFIG", {"alert_channels": {"limits": stored}}):
            return d_aquila.alert_limits()

    def test_only_what_makes_sense(self):
        usual = alerts.Limits()
        for strange in (None, "x", [], {"gpu": "80"}, {"gpu": True}, {"gpu": math.nan}, {"gpu": 500}, {"gpu": 59}, {"other": 5}):
            self.assertEqual(self.limits(strange), usual, strange)
        self.assertEqual(self.limits({"gpu": 70.0, "storage": 99, "room": 20}), alerts.Limits(70, 99, 20))


if __name__ == "__main__":
    unittest.main()
