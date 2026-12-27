"""Checks of what happens to an urgent problem that nobody takes, of the quiet hours, and of who hears that somebody took it. The clock is set by hand."""

import json
import unittest
from datetime import datetime
from unittest import mock

from backend import alerts, care, d_aquila, hears, messages
from backend.alerts import Problem
from tests.test_alerts import TOKEN, SettingsCase, WebServer
from tests.test_care import DAY, HOUR, SEOUL, CareCase, at, disk, node


HOT = Problem("gpu.hot", "n3", "n3 GPU 91°C", server="n3")
MINUTE = 60


class AgainTests(CareCase):
    def setUp(self):
        super().setUp()
        self.options["again"] = 30

    def test_once_more_after_the_time_and_then_never(self):
        web = self.web(urgent_only=["slack"])
        self.until(at(2, 1, 25), [node("n1"), HOT])
        self.assertEqual(self.subjects, ["[D-aquila] 장애: n1 꺼짐 외 1건"])
        self.until(at(2, 8, 55), [node("n1"), HOT])
        self.assertEqual(self.subjects[1:], ["[D-aquila] 아직 아무도 맡지 않은 장애: n1 꺼짐"])
        self.assertEqual([asked["text"] for _, asked in web.heard], ["🔴 장애: n1 꺼짐", "🔴 아직 아무도 맡지 않은 장애: n1 꺼짐"])
        text = self.server.mails[-1][1].get_body(("plain",)).get_content()
        self.assertIn("Demo에서 급한 장애 1건이 이어지는데 맡은 사람이 없습니다.", text)
        self.assertNotIn("GPU", text)
        self.until(at(2, 9, 30), [node("n1"), HOT])  # The reminder in the morning comes as before.
        self.assertEqual(self.subjects[2:], ["[D-aquila] 아직 남은 장애: n1 꺼짐"])

    def test_when(self):
        self.until(at(2, 3), [node("n1")])
        first, second = [step["time"] for row in self.watcher.problems.stories() for step in row["story"] if step["what"] in {"told", "again"}]
        self.assertAlmostEqual(second - first, 30 * MINUTE, delta=MINUTE)

    def test_never_where_nobody_switched_it_on(self):
        self.options["remind"] = False
        for again in (None, 0, 7, "30", True):
            self.options["again"] = again
            self.until(self.now + 3 * HOUR, [node("n1")])
        self.assertEqual(len(self.subjects), 1)

    def test_what_somebody_took_is_silent_and_what_was_let_go_gets_its_time_again(self):
        self.until(at(2, 1, 20), [node("n1"), node("n2")])
        self.watcher.problems.take("node.down:n1", "alice", self.now)
        self.until(at(2, 3), [node("n1"), node("n2")])
        self.assertEqual(self.subjects[1:], ["[D-aquila] 아직 아무도 맡지 않은 장애: n2 꺼짐"])
        self.watcher.problems.take("node.down:n1", None, self.now)
        self.watcher = self.make()
        self.until(at(2, 3, 28), [node("n1"), node("n2")])
        self.assertEqual(len(self.subjects), 2)
        self.until(at(2, 4), [node("n1"), node("n2")])
        self.assertEqual(self.subjects[2:], ["[D-aquila] 아직 아무도 맡지 않은 장애: n1 꺼짐"])

    def test_a_pause_and_maintenance_silence_it(self):
        self.until(at(2, 1, 20), [node("n1"), node("n2")])
        self.watcher.pauses.add("n1", at(2, 4), "alice", "", self.now)
        self.watcher.resting = {"n2"}
        self.until(at(2, 3, 50), [node("n1"), node("n2")])
        self.assertEqual(len(self.subjects), 1)
        self.until(at(2, 5), [node("n1"), node("n2")])
        self.assertEqual(self.subjects[1:], ["[D-aquila] 아직 아무도 맡지 않은 장애: n1 꺼짐"])

    def test_what_comes_due_together_is_one_message(self):
        self.until(at(2, 1, 3), [node("n1")])
        self.until(at(2, 1, 5), [node("n1"), node("n2")])
        self.until(at(2, 3), [node("n1"), node("n2")])
        self.assertEqual(self.subjects, ["[D-aquila] 장애: n1 꺼짐", "[D-aquila] 장애: n2 꺼짐", "[D-aquila] 아직 아무도 맡지 않은 장애: n1 꺼짐 외 1건"])

    def test_a_restart_repeats_nothing(self):
        self.until(at(2, 2), [node("n1")])
        for _ in range(3):
            self.watcher = self.make()
            self.until(self.now + HOUR, [node("n1")])
        self.assertEqual(len(self.subjects), 2)

    def test_what_is_over_by_then_or_over_and_there_again(self):
        self.until(at(2, 1, 20), [node("n1")])
        self.until(at(2, 3))
        self.assertEqual(self.subjects, ["[D-aquila] 장애: n1 꺼짐", "[D-aquila] 해결: n1 꺼짐"])
        self.until(at(2, 5), [node("n1")])  # Another time gets its own.
        self.assertEqual(self.subjects[2:], ["[D-aquila] 장애: n1 꺼짐", "[D-aquila] 아직 아무도 맡지 않은 장애: n1 꺼짐"])

    def test_what_got_worse_is_told_as_bad_as_it_is(self):
        warm, hot = (Problem("room.hot", f"room{more}", f"서버실 {degrees}°C") for more, degrees in (("", 36), (" severe", 41)))
        self.until(at(2, 1, 20), [warm])
        self.until(at(2, 3), [warm, hot])
        self.until(at(2, 4), [warm])
        self.assertEqual([subject for subject in self.subjects if "맡지" in subject], ["[D-aquila] 아직 아무도 맡지 않은 장애: 서버실 41°C"])
        self.until(at(2, 5), [disk("n1", " weak")])
        self.assertEqual(len([subject for subject in self.subjects if "맡지" in subject]), 1)

    def test_a_way_that_does_not_work_tells_it_later(self):
        web = self.web()
        self.until(at(2, 1, 20), [node("n1")])
        self.server.refuse = {"ops@example.com"}
        self.until(at(2, 1, 50), [node("n1")])
        self.assertEqual(([asked["text"] for _, asked in web.heard][1:], len(self.subjects)), (["🔴 아직 아무도 맡지 않은 장애: n1 꺼짐"], 1))
        self.server.refuse = set()
        self.until(at(2, 3), [node("n1")])
        self.assertEqual((len(web.heard), self.subjects[1:]), (2, ["[D-aquila] 아직 아무도 맡지 않은 장애: n1 꺼짐"]))

    def test_the_time_goes_with_a_clock_that_is_put_right(self):
        """Ten minutes after people were told, the clock is set back by three hours. The rest of the time is twenty minutes, not three hours more."""
        self.until(at(2, 1, 13), [node("n1")])
        self.now -= 3 * HOUR
        self.until(self.now + 15 * MINUTE, [node("n1")])
        self.assertEqual(len(self.subjects), 1)
        self.until(self.now + 10 * MINUTE, [node("n1")])
        self.assertEqual(self.subjects[1:], ["[D-aquila] 아직 아무도 맡지 않은 장애: n1 꺼짐"])

    def test_the_clock_was_years_behind_after_a_power_failure(self):
        self.until(at(2, 1))
        self.watcher, clock = self.make(), at(2, 2) - 4000 * DAY
        self.found = alerts.Findings([node("n1")])
        with mock.patch.object(alerts, "started_at", lambda: clock - 90):
            for turn in range(100):
                clock += 30 + (4000 * DAY if turn == 30 else 0)
                self.watcher.step(clock, passed=30)
        times = [step["time"] for row in self.watcher.problems.stories() if row["kind"] == "node.down" for step in row["story"] if step["what"] in {"told", "again"}]
        self.assertAlmostEqual(times[1] - times[0], 30 * MINUTE, delta=MINUTE)

    def test_nobody_watched_for_a_while(self):
        """The time in which this server was off was no time to take something. And until a look has seen it again, nobody knows whether it goes on."""
        self.until(at(2, 1, 10), [node("n1")])
        self.watcher, self.now, bad = self.make(), at(2, 3, 30), self.found
        self.found = alerts.Findings()  # Slurm does not answer yet.
        for _ in range(40):
            self.watcher.step(self.now)
            self.now += 60
        self.assertEqual([subject for subject in self.subjects if "n1" in subject], ["[D-aquila] 장애: n1 꺼짐"])
        self.found = bad
        self.watcher.step(self.now)
        self.assertIn("맡지 않은 장애: n1 꺼짐", self.subjects[-1])

    def test_the_time_goes_on_after_nobody_watched(self):
        self.until(at(2, 1, 10), [node("n1")])
        self.watcher, self.now = self.make(), at(2, 3, 30)
        self.until(at(2, 3, 45), [node("n1")])
        self.assertEqual([subject for subject in self.subjects if "맡지" in subject], [])
        self.until(at(2, 4), [node("n1")])
        self.assertEqual(len([subject for subject in self.subjects if "맡지" in subject]), 1)

    def test_nobody_watched_and_then_the_clock_was_years_behind(self):
        """Eight minutes went by before the power failed at ten past one. It comes back at half past three, and a quarter of an hour later the clock is put right."""
        self.until(at(2, 1, 10), [node("n1")])
        self.watcher, clock = self.make(), at(2, 3, 30) - 4000 * DAY
        with mock.patch.object(alerts, "started_at", lambda: clock - 90):
            for turn in range(100):
                self.watcher.step(clock, passed=30)
                clock += 30 + (4000 * DAY if turn == 30 else 0)
        [when] = [step["time"] for row in self.watcher.problems.stories() if row["kind"] == "node.down" for step in row["story"] if step["what"] == "again"]
        self.assertAlmostEqual(when, at(2, 3, 52), delta=2 * MINUTE)

    def test_the_morning_says_it_once(self):
        """Paused until nine, the usual choice of the page. The reminder of the morning is the second message, and nothing else comes with it or right after it."""
        self.until(at(2, 1, 10), [node("n1")])
        self.watcher.pauses.add("n1", at(2, 9), "alice", "", self.now)
        self.until(at(2, 12), [node("n1")])
        self.assertEqual(self.subjects[1:], ["[D-aquila] 아직 남은 장애: n1 꺼짐"])

    def test_the_morning_is_silent_about_what_was_told_again_right_before(self):
        self.until(at(2, 1, 10), [node("n1"), node("n2")])
        self.watcher.problems.take("node.down:n1", "alice", self.now)
        self.until(at(2, 8, 10), [node("n1"), node("n2")])
        self.watcher.problems.take("node.down:n1", None, self.now)
        self.until(at(2, 12), [node("n1"), node("n2")])
        self.assertEqual([subject.removeprefix("[D-aquila] ") for subject in self.subjects[1:]], ["아직 아무도 맡지 않은 장애: n2 꺼짐", "아직 아무도 맡지 않은 장애: n1 꺼짐", "아직 남은 장애: n2 꺼짐"])

    def test_whoever_lets_go_of_it_starts_the_time_anew(self):
        self.options["remind"] = False
        self.until(at(2, 1, 40), [node("n1")])
        self.watcher.problems.take("node.down:n1", "alice", self.now)
        self.until(at(2, 1, 50), [node("n1")])
        self.watcher.problems.take("node.down:n1", None, self.now)
        self.until(at(2, 2, 18), [node("n1")])
        self.assertEqual(len(self.subjects), 2)
        self.until(at(2, 8), [node("n1")])
        self.assertEqual(self.subjects[1:], ["[D-aquila] 아직 아무도 맡지 않은 장애: n1 꺼짐"] * 2)

    def test_what_another_cluster_says_about_who_takes_care(self):
        far = lambda cared: Problem("cluster.problem", "abc:node.down:n1", "먼 곳: n1 꺼짐", cared=cared)  # noqa: E731
        for cared in (True, None):  # An older version does not say it.
            self.until(self.now + 2 * HOUR, [far(cared)])
        self.assertEqual(self.subjects, ["[D-aquila] 장애: 먼 곳: n1 꺼짐"])
        self.until(self.now + 28 * MINUTE, [far(False)])
        self.assertEqual(len(self.subjects), 1)
        self.until(self.now + 10 * MINUTE, [far(False)])
        self.assertEqual(self.subjects[1:], ["[D-aquila] 아직 아무도 맡지 않은 장애: 먼 곳: n1 꺼짐"])

    def test_a_file_that_somebody_wrote_into(self):
        self.until(at(2, 1, 20), [node("n1")])
        path = self.folder / "alerts.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        data["problems"]["node.down:n1"].update(again="yes", freed="now")
        path.write_text(json.dumps(data), encoding="utf-8")
        self.watcher = self.make()
        self.until(at(2, 3), [node("n1")])
        self.assertEqual(len(self.subjects), 2)


class NextTests(CareCase):
    def setUp(self):
        super().setUp()
        self.options.update(again=30, next_name="Kim", next_mails=["kim@example.com"], next_after=60, remind=False)

    def to(self, address="kim@example.com"):
        return [mail["Subject"] for to, mail in self.server.mails if address in to]

    def steps(self):
        return [(step["what"], step["who"]) for row in self.watcher.problems.stories() for step in row["story"]]

    def test_one_more_person_after_the_second_time_and_the_end_as_well(self):
        self.until(at(2, 2, 25), [node("n1"), HOT])
        self.assertEqual(self.to(), [])
        for _ in range(3):
            self.until(self.now + 40 * MINUTE, [node("n1"), HOT])
            self.watcher = self.make()  # A restart repeats nothing.
        self.assertEqual(self.to(), ["[D-aquila] 아직 아무도 맡지 않은 장애: n1 꺼짐"])
        text = self.server.mails[-1][1].get_content()
        self.assertIn("맡은 사람이 없어 Kim 님께 알려 드립니다", text)
        self.assertNotIn("GPU", text)
        self.until(self.now + HOUR, [HOT])
        self.assertEqual(self.to()[1:], ["[D-aquila] 해결: n1 꺼짐"])
        self.assertEqual(self.to("ops@example.com")[-1], "[D-aquila] 해결: n1 꺼짐")
        self.assertEqual([step for step in self.steps() if step[1] != "mail"], [("noticed", ""), ("next", "Kim"), ("told-over", "Kim"), ("noticed", "")])
        self.assertNotIn("node.down:n1", self.watcher.problems.items)

    def test_not_what_somebody_took_or_paused_and_not_without_the_first_step(self):
        self.until(at(2, 2), [node("n1"), node("n2")])
        self.watcher.problems.take("node.down:n1", "alice", self.now)
        self.watcher.pauses.add("n2", at(2, 9), "alice", "", self.now)
        self.until(at(2, 5), [node("n1"), node("n2")])
        self.assertEqual(self.to(), [])
        for change in ({"again": 0}, {"next_name": ""}, {"next_mails": []}, {"enabled_events": ["disk.failed"]}):
            with mock.patch.dict(self.options, change):
                self.until(self.now + 3 * HOUR, [node("n3")])
        self.assertEqual(self.to(), [])

    def test_an_address_that_is_refused_is_not_the_way_of_the_others(self):
        self.server.refuse = {"kim@example.com"}
        self.until(at(2, 4), [node("n1")])
        status = self.watcher.status()
        self.assertTrue(status["last"]["mail"]["ok"])
        self.assertEqual((status["next"]["ok"], "kim@example.com" in status["next"]["detail"], set(status["last"])), (False, True, {"mail"}))
        self.assertEqual([row["kind"] for row in self.watcher.problems.now(self.now)], ["node.down"])
        self.server.refuse = set()  # Whoever put it right does not wait for the next problem.
        self.until(at(2, 5), [node("n1")])
        self.assertEqual((self.to(), self.watcher.status()["next"]["ok"]), (["[D-aquila] 아직 아무도 맡지 않은 장애: n1 꺼짐"], True))

    def test_when_nobody_else_could_be_told(self):
        self.server.refuse = {"ops@example.com"}
        self.until(at(2, 3), [node("n1")])
        self.assertEqual(self.to(), ["[D-aquila] 아직 아무도 맡지 않은 장애: n1 꺼짐"])

    def test_on_telegram_and_by_mail(self):
        web = WebServer()
        self.addCleanup(web.stop)
        self.options.update(telegram_token=TOKEN, telegram_chats=[], next_chats=[{"id": "7", "name": "Kim"}])
        with mock.patch.object(messages, "TELEGRAM", web.url):
            self.server.refuse = {"kim@example.com"}
            self.until(at(2, 4), [node("n1")])
            self.assertEqual([asked["chat_id"] for _, asked in web.heard], ["7"])
            self.assertTrue(self.watcher.status()["next"]["partly"])
            self.options["next_mails"] = []
            self.until(at(2, 5))
        self.assertEqual([asked["text"].partition("\n")[0] for _, asked in web.heard], ["🔴 <b>아직 아무도 맡지 않은 장애: n1 꺼짐</b>", "🟢 <b>해결: n1 꺼짐</b>"])

    def test_what_got_worse_after_they_heard_of_it(self):
        warm, hot = (Problem("room.hot", f"room{more}", f"서버실 {degrees}°C") for more, degrees in (("", 36), (" severe", 41)))
        self.until(at(2, 1, 10), [warm])
        self.until(at(2, 4), [warm, hot])
        self.until(at(2, 8), [warm])
        self.assertEqual(self.to(), ["[D-aquila] 아직 아무도 맡지 않은 장애: 서버실 41°C", "[D-aquila] 해결: 서버실 41°C"])
        self.assertIn("지금 상태: 서버실 36°C", self.server.mails[-1][1].get_content())
        self.until(at(2, 9))
        self.assertEqual(self.to()[2:], ["[D-aquila] 해결: 서버실 36°C"])


    def when(self, what):
        return [step["time"] for row in self.watcher.problems.stories() for step in row["story"] if step["what"] == what]

    def test_the_second_time_begins_with_the_second_message(self):
        """After a pause as well, and when somebody switches it on for what goes on for hours. People need the time to take it."""
        self.until(at(2, 1, 10), [node("n1")])
        self.watcher.pauses.add("n1", at(2, 5), "alice", "", self.now)
        self.until(at(2, 8), [node("n1")])
        self.assertAlmostEqual(self.when("again")[0], at(2, 5, 30), delta=2 * MINUTE)
        self.assertAlmostEqual(self.when("next")[0] - self.when("again")[0], HOUR, delta=2 * MINUTE)

    def test_switched_on_late(self):
        self.options["again"] = 0
        self.until(at(2, 5), [node("n1")])
        self.options["again"] = 30
        self.until(at(2, 8), [node("n1")])
        self.assertAlmostEqual(self.when("again")[0], at(2, 5), delta=2 * MINUTE)
        self.assertAlmostEqual(self.when("next")[0], at(2, 6), delta=2 * MINUTE)

    def test_the_second_message_did_not_get_out(self):
        self.until(at(2, 1, 20), [node("n1")])
        self.server.refuse = {"ops@example.com"}
        self.until(at(2, 4), [node("n1")])
        self.assertEqual(self.when("again"), [])
        self.assertAlmostEqual(self.when("next")[0], at(2, 2, 32), delta=2 * MINUTE)

    def test_nobody_watched_and_then_it_is_over(self):
        self.until(at(2, 1, 10), [node("n1")])
        self.watcher, self.now = self.make(), at(2, 3, 30)
        self.found, before = alerts.Findings(), self.found
        self.watcher.step(self.now)
        self.found = before
        self.until(at(2, 4))
        self.assertEqual((self.to(), [subject for subject in self.subjects if "맡지" in subject]), ([], []))

    def test_a_next_step_of_it_does_not_take_the_end_away(self):
        """The certificate had a day left and has expired since. Who heard of the first hears that it is well again, also before they heard of the second."""
        certificate = lambda step: Problem("service.certificate", "web", f"web 인증서 {step}일 남음", step=step)  # noqa: E731
        self.until(at(2, 3), [certificate(1)])
        self.until(at(2, 3, 30), [certificate(0)])
        self.until(at(2, 5))
        self.assertEqual(self.to(), ["[D-aquila] 아직 아무도 맡지 않은 장애: web 인증서 1일 남음", "[D-aquila] 해결: web 인증서 0일 남음"])
        self.assertEqual(self.watcher.problems.items, {})

    def test_a_next_step_that_goes_on_is_told_to_them_as_well(self):
        certificate = lambda step: Problem("service.certificate", "web", f"web 인증서 {step}일 남음", step=step)  # noqa: E731
        self.until(at(2, 3), [certificate(1)])
        self.until(at(2, 4, 20), [certificate(0)])
        self.assertEqual(len(self.to()), 1)
        self.until(at(2, 5), [certificate(0)])
        self.assertEqual(self.to()[1:], ["[D-aquila] 아직 아무도 맡지 않은 장애: web 인증서 0일 남음"])

    def test_another_person(self):
        """Nobody hears the end of what they never heard of, and the new one hears of what still goes on."""
        self.until(at(2, 3), [node("n1"), node("n2")])
        self.options.update(next_name="Lee", next_mails=["lee@example.com"])
        self.watcher.problems.another_next()
        self.until(self.now + 5, [node("n2")])
        self.assertEqual(self.to("lee@example.com"), ["[D-aquila] 아직 아무도 맡지 않은 장애: n2 꺼짐"])
        self.until(at(2, 5))
        self.assertEqual(self.to("lee@example.com")[1:], ["[D-aquila] 해결: n2 꺼짐"])

    def test_who_is_another_person(self):
        kim = {"next_name": "Kim", "next_mails": ["kim@example.com"], "next_chats": [{"id": "7", "name": "Kim"}]}
        for change, other in (({}, False), ({"next_mails": ["kim@example.org"], "next_chats": []}, False), ({"next_name": "Kim C."}, False), ({"smtp_host": "other"}, False), ({"next_name": ""}, False),
                              ({"next_name": "Lee", "next_mails": ["lee@example.com"], "next_chats": []}, True)):
            self.assertEqual(hears.another_next(kim, {**kim, **change}), other, change)
        self.assertTrue(hears.another_next({}, kim))


class NightTests(CareCase):
    def setUp(self):
        super().setUp()
        self.options.update(quiet=True, quiet_from=22, quiet_to=8, quiet_weekend=False, remind=False)
        self.now = at(2, 21)

    def test_what_is_not_urgent_waits_for_the_morning_and_comes_in_one_message(self):
        web = self.web()
        cold = Problem("gpu.hot", "n4", "n4 GPU 88°C", server="n4")
        self.until(at(2, 23), [])
        self.until(at(3, 3), [HOT])
        self.until(at(3, 5), [HOT, cold, disk("n5", " weak")])
        self.assertEqual((self.subjects, web.heard), ([], []))
        self.watcher = self.make()
        self.until(at(3, 7, 59), [HOT, cold])  # The disk is well again.
        self.assertEqual((self.subjects, web.heard), ([], []))
        self.until(at(3, 9), [HOT, cold])
        self.assertEqual((self.subjects, len(web.heard)), (["[D-aquila] 장애: n3 GPU 91°C 외 1건"], 1))
        self.assertIn("2026-03-02 23:00", self.server.mails[0][1].get_content())
        self.assertEqual(sorted(row["place"] for row in self.watcher.problems.history()), ["n3", "n4", "n5/bay:1 weak"])

    def test_what_is_urgent_comes_at_once(self):
        self.until(at(3, 1), [])
        self.until(at(3, 2), [node("n1"), HOT])
        self.until(at(3, 3), [HOT])
        self.assertEqual(self.subjects, ["[D-aquila] 장애: n1 꺼짐", "[D-aquila] 해결: n1 꺼짐"])

    def test_an_end_waits_as_well(self):
        self.until(at(2, 22, 30), [HOT])
        self.until(at(3, 7, 50))
        self.assertEqual(self.subjects, ["[D-aquila] 장애: n3 GPU 91°C"])
        self.until(at(3, 9))
        self.assertEqual(self.subjects[1:], ["[D-aquila] 해결: n3 GPU 91°C"])

    def test_what_only_happens_is_told_in_the_morning(self):
        """A server that restarted by itself is well again an hour later, and nobody would ever hear of it."""
        restarted = Problem("server.restarted", "n1", "n1 저절로 다시 켜짐", server="n1")
        web = self.web(urgent_only=["slack"])
        self.until(at(2, 23), [])
        self.until(at(3, 0), [restarted])
        self.until(at(3, 4), [])
        self.until(at(3, 5), [restarted])
        self.watcher = self.make()
        self.until(at(3, 7, 50), [])
        self.assertEqual(self.subjects, [])
        self.server.refuse = {"ops@example.com"}  # And it does not get out at once.
        self.until(at(3, 8, 10), [HOT])
        self.server.refuse = set()
        self.until(at(3, 12), [HOT])
        self.assertEqual((self.subjects, web.heard), (["[D-aquila] 장애: n3 GPU 91°C 외 2건"], []))
        self.assertEqual(self.server.mails[0][1].get_body(("plain",)).get_content().count("n1 저절로 다시 켜짐"), 2)
        self.assertEqual(set(self.watcher.problems.items), {"gpu.hot:n3"})

    def test_what_only_happens_on_a_quiet_weekend(self):
        self.options["quiet_weekend"] = True
        self.now = at(7, 3)
        self.until(at(7, 4), [Problem("memory.out", "n1", "n1 메모리가 모자랐음", server="n1")])
        self.until(at(9, 7, 50), every=300)
        self.assertEqual(self.subjects, [])
        self.until(at(9, 12))
        self.assertEqual(self.subjects, ["[D-aquila] 장애: n1 메모리가 모자랐음"])

    def test_a_next_step_at_night(self):
        certificate = lambda step: Problem("service.certificate", "web weak", f"web 인증서 {step}일 남음", step=step)  # noqa: E731
        self.until(at(2, 22, 30), [certificate(30)])
        self.until(at(3, 2), [certificate(14)])
        self.until(at(3, 9))
        self.assertEqual(self.subjects, ["[D-aquila] 장애: web 인증서 30일 남음", "[D-aquila] 해결: web 인증서 14일 남음"])

    def test_a_disk_that_fails_at_night(self):
        self.until(at(2, 23), [])
        self.until(at(3, 1), [disk("n1", " weak")])
        self.until(at(3, 2), [disk("n1", " weak"), disk("n1")])
        self.until(at(3, 9), [disk("n1", " weak"), disk("n1")])
        self.assertEqual(self.subjects, ["[D-aquila] 장애: n1 1번 디스크 고장"])

    def test_the_weekend(self):
        self.options["quiet_weekend"] = True
        self.now = at(7, 7)  # A Saturday.
        self.until(at(9, 7, 50), [HOT], every=300)
        self.assertEqual(self.subjects, [])
        self.until(at(9, 9), [HOT])
        self.assertEqual(len(self.subjects), 1)

    def test_the_hours(self):
        hour = lambda day, hour: hears.is_quiet(self.options, datetime(2026, 3, day, hour, tzinfo=SEOUL))  # noqa: E731
        self.assertEqual([hour(2, number) for number in (7, 8, 21, 22, 0)], [True, False, False, True, True])
        self.options.update(quiet_from=1, quiet_to=6)
        self.assertEqual([hour(2, number) for number in (0, 1, 5, 6, 23)], [False, True, True, False, False])
        self.assertFalse(hour(7, 12))
        self.options["quiet_weekend"] = True
        self.assertEqual([hour(day, 12) for day in (6, 7, 8, 9)], [False, True, True, False])
        self.assertEqual([hour(9, number) for number in (0, 5, 6, 23)], [True, True, False, False])  # The morning of Monday, and not its midnight.
        self.options["quiet_from"] = "late"
        self.assertFalse(hour(7, 3))
        self.assertFalse(hears.is_quiet({}, datetime(2026, 3, 2, 3)))


class TakenTests(CareCase):
    def heard(self, web):
        return [asked["text"].removeprefix("🔴 ").removeprefix("🟢 ") for _, asked in web.heard]

    def test_the_messengers_hear_who_took_it_and_the_mails_do_not(self):
        web = self.web(urgent_only=["slack"], webhook_url="")
        self.until(at(2, 2), [node("n1"), node("n2"), HOT])
        self.watcher.problems.take("node.down:n1", "alice", self.now)
        self.watcher.problems.take("node.down:n2", "alice", self.now)
        self.watcher.problems.take("gpu.hot:n3", "bob", self.now)  # Nobody heard of this one here.
        self.until(at(2, 2, 10), [node("n1"), node("n2"), HOT])
        self.watcher = self.make()
        self.until(at(2, 4), [node("n1"), node("n2"), HOT])
        self.assertEqual(self.heard(web), ["장애: n1 꺼짐 외 1건", "alice 님이 맡음: n1 꺼짐 외 1건"])
        self.assertIn("alice 님이 Demo의 장애 2건을 보고 있습니다.", json.dumps(web.heard[1][1], ensure_ascii=False))
        self.assertEqual(self.subjects, ["[D-aquila] 장애: n1 꺼짐 외 2건"])

    def test_another_one_takes_it_over(self):
        web = self.web()
        self.until(at(2, 2), [node("n1")])
        for who in ("alice", None, "alice", None, "bob"):
            self.watcher.problems.take("node.down:n1", who, self.now)
            self.until(self.now + 5 * MINUTE, [node("n1")])
        self.assertEqual(self.heard(web)[1:], [f"{who} 님이 {what}: n1 꺼짐" for who, what in (("alice", "맡음"), ("alice", "맡기를 취소함"), ("alice", "맡음"), ("alice", "맡기를 취소함"), ("bob", "맡음"))])

    def test_who_heard_that_somebody_has_it_hears_that_nobody_has_it_any_more(self):
        web = self.web(webhook_url="")
        self.until(at(2, 2), [node("n1"), node("n2")])
        for name in ("n1", "n2"):
            self.watcher.problems.take(f"node.down:{name}", "alice", self.now)
        self.until(at(2, 2, 10), [node("n1"), node("n2")])
        for name in ("n1", "n2"):
            self.watcher.problems.take(f"node.down:{name}", None, self.now)
        self.watcher = self.make()
        self.until(at(2, 4), [node("n1"), node("n2")])
        self.assertEqual(self.heard(web)[2:], ["alice 님이 맡기를 취소함: n1 꺼짐 외 1건"])
        self.assertIn("Demo의 장애 2건을 이제 맡은 사람이 없습니다.", json.dumps(web.heard[2][1], ensure_ascii=False))
        self.assertEqual(len(self.subjects), 1)

    def test_what_was_taken_is_over_and_there_again(self):
        """Nobody let go of it."""
        web = self.web()
        self.until(at(2, 2), [node("n1")])
        self.watcher.problems.take("node.down:n1", "alice", self.now)
        self.until(at(2, 2, 10), [node("n1")])
        self.until(at(2, 2, 30))
        self.until(at(2, 4), [node("n1")])
        self.assertEqual([text for text in self.heard(web) if "취소" in text], [])

    def test_who_let_go_at_once_was_never_there(self):
        web = self.web()
        self.until(at(2, 2), [node("n1")])
        self.watcher.problems.take("node.down:n1", "alice", self.now - 5)
        self.watcher.step(self.now)
        self.watcher.problems.take("node.down:n1", None, self.now)
        self.until(at(2, 3), [node("n1")])
        self.assertEqual(len(web.heard), 1)

    def test_what_was_taken_long_ago_is_no_news(self):
        """After an update nobody hears of what people took last week."""
        self.until(at(2, 2), [node("n1")])
        self.watcher.problems.take("node.down:n1", "alice", self.now)
        self.until(at(2, 4), [node("n1")])
        web = self.web()
        self.watcher.problems.items["node.down:n1"]["told"].append("slack")
        self.until(at(2, 5), [node("n1")])
        self.assertEqual(web.heard, [])

    def test_a_pause_and_the_night(self):
        web = self.web(quiet=True, quiet_from=2, quiet_to=8)
        self.until(at(2, 2), [node("n1"), HOT])
        self.watcher.pauses.add("n1", at(2, 3), "alice", "", self.now)
        self.watcher.problems.take("node.down:n1", "alice", self.now)
        self.watcher.problems.take("gpu.hot:n3", "alice", self.now)
        self.until(at(2, 9), [node("n1"), HOT])
        self.assertEqual(len(web.heard), 1)

    def test_the_next_person_hears_it_on_telegram_only(self):
        web = WebServer()
        self.addCleanup(web.stop)
        self.options.update(again=15, next_name="Kim", next_mails=["kim@example.com"], next_after=15, telegram_token=TOKEN, telegram_chats=[], next_chats=[{"id": "7", "name": "Kim"}])
        with mock.patch.object(messages, "TELEGRAM", web.url):
            self.until(at(2, 2), [node("n1")])
            self.watcher.problems.take("node.down:n1", "alice", self.now)
            self.until(at(2, 2, 10), [node("n1")])
        self.assertEqual([asked["text"].partition("\n")[0] for _, asked in web.heard], ["🔴 <b>아직 아무도 맡지 않은 장애: n1 꺼짐</b>", "<b>alice 님이 맡음: n1 꺼짐</b>"])
        self.assertEqual(len([to for to, _ in self.server.mails if to == ["kim@example.com"]]), 1)


class LinkTests(CareCase):
    def links(self):
        return [mail.get_content().rpartition("화면 열기: ")[2].strip() for _, mail in self.server.mails]

    def test_a_message_about_one_problem_leads_to_it(self):
        self.options.update(page_url="http://192.0.2.9:8000/#view", again=15)
        self.until(at(2, 2), [node("n1")])
        self.until(at(2, 3))
        [row] = self.watcher.problems.history()
        self.assertEqual(self.links(), [f"http://192.0.2.9:8000/#report/incident/{care.report_id(row['kind'], row['place'], row['since'])}"] * 3)

    def test_one_about_several_leads_to_the_first_screen(self):
        self.options["page_url"] = "http://192.0.2.9:8000"
        self.until(at(2, 2), [node("n1"), node("n2")])
        self.until(at(2, 3), [Problem("cluster.problem", "abc:node.down:n1", "먼 곳: n1 꺼짐")])  # Its report is over there.
        self.assertEqual(self.links(), ["http://192.0.2.9:8000"] * 3)

    def test_without_an_address_there_is_no_link(self):
        self.until(at(2, 2), [node("n1")])
        self.assertNotIn("#report", self.server.mails[0][1].as_string())

    def test_a_disk_that_showed_signs_first(self):
        self.options["page_url"] = "http://192.0.2.9:8000"
        self.until(at(2, 2), [disk("n1", " weak")])
        self.until(at(2, 3), [disk("n1", " weak"), disk("n1")])
        self.until(at(2, 4))
        failed = next(row for row in self.watcher.problems.history() if not row["place"].endswith(" weak"))
        self.assertTrue(self.links()[-1].endswith(care.report_id(failed["kind"], failed["place"], failed["since"])))


class SavedSettings(unittest.TestCase):
    def test_new_installations_have_it_and_those_that_exist_do_not(self):
        self.assertEqual(d_aquila.default_alert_channels()["again"], 30)
        for stored in ({}, {"known_problems": ["node.down"]}, {"smtp_host": "mail", "email_recipients": ["ops@example.com"]}):
            self.assertEqual(d_aquila.complete_alert_channels(stored)["again"], 0)
        self.assertEqual(d_aquila.complete_alert_channels({"again": 60})["again"], 60)

    def test_a_page_from_before_an_update_changes_nothing(self):
        with mock.patch.dict(d_aquila.RUNTIME_CONFIG, {"alert_channels": {**d_aquila.default_alert_channels(), "again": 60}}):
            self.assertEqual(d_aquila.read_alert_form(d_aquila.AlertChannelsRequest())["again"], 60)
            self.assertEqual(d_aquila.read_alert_form(d_aquila.AlertChannelsRequest(again=0))["again"], 0)

    def test_a_name_without_an_address_and_the_other_way_round(self):
        for fields, says in (({"next_name": "Kim"}, "Kim 님께 알릴"), ({"next_mails": ["kim@example.com"]}, "이름도 적으세요"), ({"next_name": "Kim", "next_mails": ["kim"]}, "메일 주소가 올바르지")):
            with self.assertRaises(d_aquila.HTTPException) as caught:
                d_aquila.read_alert_form(d_aquila.AlertChannelsRequest(again=30, **fields))
            self.assertIn(says, caught.exception.detail)
        d_aquila.read_alert_form(d_aquila.AlertChannelsRequest(again=0, next_name="Kim"))  # The page does not show it then, so nobody can put it right.

    def test_the_quiet_hours(self):
        self.assertFalse(d_aquila.default_alert_channels()["quiet"])
        with self.assertRaises(d_aquila.HTTPException):
            d_aquila.read_alert_form(d_aquila.AlertChannelsRequest(quiet=True, quiet_from=8, quiet_to=8))
        kept = d_aquila.read_alert_form(d_aquila.AlertChannelsRequest(quiet=True))
        self.assertEqual([kept[name] for name in ("quiet", "quiet_from", "quiet_to", "quiet_weekend")], [True, 22, 8, False])


class TheNextPerson(SettingsCase):
    def test_a_test_for_them_alone(self):
        person = {"next_name": "Kim", "next_mails": ["kim@example.com"], "again": 30}
        d_aquila.set_alert_channels(self.form(**person), "t")
        with mock.patch.object(d_aquila.WATCHER, "retry", alerts.Retry()):
            d_aquila.test_alert_channels(self.form(**person), "t")
            self.assertEqual([to for to, _ in self.server.mails], [["ops@example.com"]])
            self.assertTrue(d_aquila.test_next_person(self.form(**person), "t")["sent"])
            self.assertEqual((self.server.mails[-1][0], d_aquila.WATCHER.status()["next"]["ok"]), (["kim@example.com"], True))
            self.server.refuse = {"kim@example.com"}
            answer = d_aquila.test_next_person(self.form(**person), "t")
            self.assertEqual((answer["sent"], "kim@example.com" in answer["detail"], d_aquila.WATCHER.status()["last"]["mail"]["ok"]), (False, True, True))
            d_aquila.set_alert_channels(self.form(**person), "t")
            self.assertFalse(d_aquila.WATCHER.status()["next"]["ok"])
            d_aquila.set_alert_channels(self.form(**{**person, "next_mails": ["lee@example.com"]}), "t")
            self.assertIsNone(d_aquila.WATCHER.status()["next"])
        with self.assertRaises(d_aquila.HTTPException):
            d_aquila.test_next_person(self.form(next_name="", next_mails=[]), "t")

    def test_the_end_does_not_go_to_somebody_who_never_heard_of_it(self):
        kim, lee = {"next_name": "Kim", "next_mails": ["kim@example.com"], "again": 30}, {"next_name": "Lee", "next_mails": ["lee@example.com"], "again": 30}
        d_aquila.set_alert_channels(self.form(**kim), "t")
        book = alerts.ProblemBook(self.folder / "alerts.json")
        for when in (1000, 1200):
            book.update(alerts.Findings([node("n1")]), when)
        item = book.items["node.down:n1"]
        item["told"] = ["mail", hears.NEXT]
        with mock.patch.object(d_aquila.WATCHER, "problems", book):
            d_aquila.set_alert_channels(self.form(**{**kim, "next_mails": ["kim@example.org"]}), "t")
            self.assertEqual(item["told"], ["mail", hears.NEXT])
            d_aquila.set_alert_channels(self.form(**lee), "t")
            self.assertEqual(item["told"], ["mail"])

    def test_who_may_not_change_the_alarms_does_not_see_the_addresses(self):
        d_aquila.set_alert_channels(self.form(next_name="Kim", next_mails=["kim@example.com"]), "t")
        refused = {"next": {"time": 1.0, "ok": False, "detail": "kim@example.com: no such user"}}
        with mock.patch.object(d_aquila.WATCHER, "status", return_value=refused):
            self.assertIn("no such user", json.dumps(d_aquila.get_alert_channels("t")))
            with mock.patch.object(d_aquila, "has_permission", return_value=False):
                self.assertNotRegex(json.dumps(d_aquila.get_alert_channels("t")), "(?i)kim")


if __name__ == "__main__":
    unittest.main()
