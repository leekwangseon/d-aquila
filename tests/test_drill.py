"""Checks of the drill: a made-up failure goes the way of a real one, says everywhere that it is none, and nothing counts it. The clock is set by hand."""

import json
import unittest
from unittest import mock

from backend import d_aquila, drill, language, messages
from tests.test_alerts import SettingsCase
from tests.test_care import CareCase, at, node
from tests.test_inspection import facts, rows


class DrillCase(CareCase):
    def make(self):
        watcher = super().make()
        watcher.drill = drill.Drill(self.folder / "alert-drill.json")
        return watcher

    def begin(self, to=None):
        self.watcher.drill.start("n1", "n1 서버 응답 없음", "root", drill.receivers(self.options) if to is None else to, self.now)

    def mails(self):
        return [mail["Subject"].removeprefix("[D-aquila] ") for _to, mail in self.server.mails]


class TheDrill(DrillCase):
    def setUp(self):
        super().setUp()
        self.phone = self.web()
        self.options.update(slack_webhook_url=f"{self.phone.url}/slack", page_url="https://ops.example.com/", next_name="Lee", next_mails=["lee@example.com"], again=5, next=5)
        self.until(at(2, 1))
        self.begin()

    def said(self):
        return [told["text"].lstrip("🔴🟢 ") for _path, told in self.phone.heard]

    def test_from_the_start_to_the_end(self):
        self.until(at(2, 1, 1) - 30)
        self.assertEqual((self.mails(), self.watcher.drill.take("Kim", self.now)), ([], False))
        self.until(at(2, 1, 3))
        self.assertEqual((self.mails(), self.said()), (["[훈련] 장애: n1 서버 응답 없음"],) * 2)
        text = self.server.mails[0][1].get_content()
        self.assertIn("알림 훈련입니다. 실제 장애가 아닙니다.", text)
        self.assertIn("https://ops.example.com/#troubles", text)
        self.assertTrue(self.watcher.drill.take("Kim", self.now))
        self.assertTrue(self.watcher.drill.take("Lee", self.now))  # The first one has it.
        self.until(at(2, 1, 5))
        self.assertEqual(self.said()[1:], ["[훈련] Kim 님이 맡음: n1 서버 응답 없음"])
        self.until(at(2, 1, 10))
        self.assertEqual((self.mails()[1:], self.said()[2:]), (["[훈련] 해결: n1 서버 응답 없음"],) * 2)
        self.assertIn("Kim 님이 3분 만에 맡았습니다.", self.server.mails[1][1].get_content())
        self.assertIsNone(self.watcher.drill.now)
        self.assertEqual({key: self.watcher.drill.before()[key] for key in ("server", "taken", "how", "missed")}, {"server": "n1", "taken": True, "how": "Kim 님이 3분 만에 맡았습니다.", "missed": []})

    def test_nothing_counts_it_and_the_next_person_is_never_called(self):
        self.until(at(2, 1, 30))
        self.assertEqual({tuple(to) for to, _mail in self.server.mails}, {("ops@example.com",)})
        self.assertEqual(self.mails(), ["[훈련] 장애: n1 서버 응답 없음", "[훈련] 해결: n1 서버 응답 없음"])
        self.assertEqual((self.watcher.problems.history(), self.watcher.problems.now(), self.watcher.problems.stories()), ([], [], []))
        self.assertFalse(self.watcher.retry.known["mail"].get("days"))  # How many messages there were last week.
        self.assertEqual((self.watcher.drill.before()["taken"], self.watcher.drill.before()["how"]), (False, "아무도 맡지 않았습니다."))

    def test_a_real_problem_meanwhile_goes_its_own_way(self):
        self.until(at(2, 1, 40), [node("n2")])
        self.assertIn("장애: n2 꺼짐", self.mails())
        self.assertEqual([row["title"] for row in self.watcher.problems.now()], ["n2 꺼짐"])

    def test_one_that_is_stopped(self):
        self.assertTrue(self.watcher.drill.stop())
        self.until(at(2, 1, 5))
        self.assertEqual((self.mails(), self.watcher.drill.now, self.watcher.drill.last), ([], None, None))  # Nobody heard of it.
        self.begin()
        self.until(at(2, 1, 7))
        self.watcher.drill.stop()
        self.until(at(2, 1, 9))
        self.assertEqual(self.mails()[1:], ["[훈련] 해결: n1 서버 응답 없음"])
        self.assertEqual((self.watcher.drill.before()["how"], self.watcher.drill.stop()), ("누군가 훈련을 멈췄습니다.", False))

    def test_only_one_at_a_time(self):
        with self.assertRaises(drill.Refused):
            self.begin()

    def test_whoever_comes_later_gets_nothing(self):
        """The page said who gets a message. Somebody who is added in the next minute was not among them."""
        self.options.update(email_recipients=["ops@example.com", "new@example.com"])
        self.until(at(2, 1, 30))
        self.assertEqual((self.mails(), len(self.said())), ([], 2))
        self.assertEqual([one["id"] for one in self.watcher.drill.before()["missed"]], ["mail"])

    def test_a_way_that_does_not_work(self):
        self.phone.answers["slack"] = (500, {})
        self.until(at(2, 1, 40))
        self.assertEqual([one["id"] for one in self.watcher.drill.before()["missed"]], ["slack"])
        self.assertEqual(self.mails()[2:], ["장애: Slack 알림이 나가지 않음"])  # This one is real.

    def test_one_that_is_stopped_before_its_first_message(self):
        """A round comes only every half minute, so the end of this one falls behind the minute after which people hear of it. Nobody was left out."""
        for stops in (True, False):
            with self.subTest(stops=stops):
                self.watcher.drill._keep(None, {**self.watcher.drill.now, "server": "before"} if self.watcher.drill.now else self.watcher.drill.last)
                self.begin()
                if stops:
                    self.now += 45
                    self.watcher.step(self.now)
                    self.watcher.drill.stop()
                self.now += 30 if stops else 1000  # D-aquila was off until the whole time was over.
                self.watcher.step(self.now)
                self.assertEqual((self.mails(), self.watcher.drill.now, self.watcher.drill.last["server"]), ([], None, "before"))

    def test_a_restart_in_between(self):
        self.until(at(2, 1, 3))
        self.watcher = self.make()
        self.watcher.drill.take("Kim", self.now)
        self.until(at(2, 1, 8))
        self.assertEqual([subject for subject in self.mails() if "훈련" in subject], ["[훈련] 장애: n1 서버 응답 없음", "[훈련] 해결: n1 서버 응답 없음"])

    def test_in_english(self):
        self.options["language"] = "en"
        self.until(at(2, 1, 3))
        self.watcher.drill.take("Kim", self.now)
        self.until(at(2, 1, 6))
        self.assertEqual(self.mails(), ["[Drill] Problem: Server n1 does not answer", "[Drill] Solved: Server n1 does not answer"])
        for _to, mail in self.server.mails:
            self.assertNotRegex(mail.get_content(), "[가-힣]")


class AndTheWays(DrillCase):
    """A drill stops trying when it is over. What went wrong in it must neither stay for good nor be forgotten."""

    def setUp(self):
        super().setUp()
        self.phone = self.web()
        self.now = at(2, 10)

    def heard(self):
        return [told["text"].lstrip("🔴🟢 ") for _path, told in self.phone.heard if "훈련" not in told["text"]]

    def one_try(self):
        port, self.options["smtp_port"] = self.options["smtp_port"], 1
        self.begin()
        self.until(at(2, 10, 2))
        self.watcher.drill.stop()
        return port

    def test_a_mail_server_that_was_away_for_a_minute(self):
        self.options["smtp_port"] = self.one_try()
        self.assertFalse(self.watcher.status()["last"]["mail"]["ok"])
        self.until(at(3, 12))
        self.assertEqual((self.heard(), self.watcher.problems.history(), self.watcher.retry.failing), ([], [], {}))
        self.assertTrue(self.watcher.status()["looks"]["mail"]["ok"])
        self.assertNotIn("mail", self.watcher.status()["last"])

    def test_a_mail_server_that_stays_away(self):
        self.one_try()
        self.until(at(2, 12))
        self.assertEqual(self.heard(), ["장애: 메일 알림이 나가지 않음"])

    def test_a_sign_in_that_was_refused_is_not_tried_again_today(self):
        self.server.login = True
        self.options.update(smtp_username="me", smtp_password="old")
        self.begin()
        self.until(at(2, 10, 2))
        self.watcher.drill.stop()
        with mock.patch.object(messages, "look", side_effect=messages.NoSignIn("no")) as look:
            self.until(at(2, 20))
            self.assertEqual((look.call_count, self.heard()), (0, []))
            self.until(at(3, 12))
        self.assertEqual((look.call_count, self.heard()), (1, ["장애: 메일 알림이 나가지 않음"]))

    def test_a_messenger_that_failed_once(self):
        """Nobody can ask it, and once can be anything. It is no reason either to keep from it what is wrong with the mail."""
        self.phone.answers["slack"] = (500, {})
        self.begin()
        self.until(at(2, 10, 2))
        self.watcher.drill.stop()
        self.phone.answers.clear()
        self.phone.heard.clear()
        self.until(at(2, 13))
        self.assertEqual((self.mails()[2:], self.watcher.problems.history(), self.watcher.retry.failing), ([], [], {}))


class TheFile(DrillCase):
    def test_a_broken_file_only_forgets(self):
        self.begin()
        good = json.loads((self.folder / "alert-drill.json").read_text(encoding="utf-8"))
        self.assertEqual(self.make().drill.now, good["now"])
        for text in ("{", "[]", '{"now": 7, "last": []}', json.dumps({"now": {**good["now"], "to": [7]}}), json.dumps({"now": {**good["now"], "taken": {"by": 1}}}), json.dumps({"now": {**good["now"], "begun": None}})):
            (self.folder / "alert-drill.json").write_text(text, encoding="utf-8")
            self.assertEqual((self.make().drill.now, self.make().drill.last), (None, None))

    def test_the_clock_was_wrong(self):
        self.now = at(3, 1)
        self.begin()
        self.watcher.drill.set_back(at(2, 1), 86400)
        self.assertEqual(self.watcher.drill.now["begun"], at(2, 1))
        self.watcher.drill.go_on(at(2, 0), 3600)
        self.assertEqual(self.watcher.drill.now["begun"], at(2, 2))


class TheScreens(SettingsCase):
    def setUp(self):
        super().setUp()
        rows = {"nodes": [{"name": "gpu01", "kind": ""}], "others": [{"name": "store.cluster", "kind": "server"}]}
        for patch in (
            mock.patch.object(d_aquila, "nodes", return_value=rows), mock.patch.object(d_aquila, "names_of", lambda row: [row["name"]]), mock.patch.object(d_aquila.WATCHER, "drill", drill.Drill(self.folder / "alert-drill.json"))
        ):
            patch.start()
            self.addCleanup(patch.stop)

    def start(self, server="gpu01", to=None):
        return d_aquila.start_drill(d_aquila.DrillRequest(server=server, to=drill.receivers(d_aquila.told_here()) if to is None else to), "t")

    def refused(self, *about, **more):
        with self.assertRaises(d_aquila.HTTPException) as caught:
            self.start(*about, **more)
        return caught.exception.status_code

    def test_the_page_says_who_gets_a_message(self):
        d_aquila.RUNTIME_CONFIG["alert_channels"].update(slack_webhook_url="https://example.com/S3CRET", places={"way:storage1": {"name": "Kim", "way": "mail", "mails": ["kim@example.com"], "groups": ["storage"]}})
        shown = d_aquila.get_alert_channels("t")["drill"]
        self.assertEqual([(row["id"], row["where"]) for row in shown["to"]], [("mail", "ops@example.com"), ("slack", "")])  # Whoever hears only of the storage is not among them.
        self.assertNotIn("S3CRET", json.dumps(shown))
        with mock.patch.object(d_aquila, "has_permission", return_value=False):
            self.assertIsNone(d_aquila.get_alert_channels("t")["drill"])

    def test_start_take_and_stop(self):
        self.assertEqual(self.start("STORE")["drill"]["now"]["server"], "store.cluster")
        self.assertEqual(self.refused(), 409)
        shown = d_aquila.problems_now("t")
        self.assertEqual((shown["drill"]["title"], shown["drill"]["told"]), ("store.cluster 서버 응답 없음", False))
        self.assertNotIn("ops@example.com", json.dumps(shown["drill"]))
        self.assertFalse([row for row in shown["problems"] if row["server"] == "store.cluster"])
        with self.assertRaises(d_aquila.HTTPException):
            d_aquila.take_drill("t")  # Nobody was told yet.
        d_aquila.WATCHER.drill._told("started", "mail", d_aquila.WATCHER.drill.now["begun"], 0)
        self.assertEqual(d_aquila.take_drill("t")["drill"]["taken"]["by"], "root")
        self.assertTrue(d_aquila.stop_drill("t")["drill"]["stopped"])

    def test_what_is_refused(self):
        self.assertEqual((self.refused("nobody"), self.refused(""), self.refused(to=[])), (404, 404, 409))
        with mock.patch.object(d_aquila.WATCHER.problems, "hushed", lambda _now: lambda _server: True):
            self.assertEqual(self.refused(), 409)
        with mock.patch.object(d_aquila.WATCHER.problems, "now", return_value=[{"server": "gpu01"}]):
            self.assertEqual(self.refused(), 409)
        shown = drill.receivers(d_aquila.told_here())
        d_aquila.RUNTIME_CONFIG["alert_channels"]["email_recipients"] = ["other@example.com"]
        self.assertEqual(self.refused(to=shown), 409)
        d_aquila.RUNTIME_CONFIG["alert_channels"]["enabled_events"] = ["disk.failed"]
        self.assertEqual(self.refused(), 409)
        self.assertIsNone(d_aquila.WATCHER.drill.now)

    def test_who_may(self):
        asked = []
        with mock.patch.object(d_aquila, "require_permission", side_effect=lambda _user, name: asked.append(name)):
            self.start()
            for press in (d_aquila.take_drill, d_aquila.stop_drill):
                try:
                    press("t")
                except d_aquila.HTTPException:
                    pass
        self.assertEqual(asked, ["alerts.manage"] + ["ops.view", "alerts.care"] * 2)
        self.assertTrue({"/api/drill", "/api/drill/take", "/api/drill/stop"} <= d_aquila.WATCHING["POST"])

    def test_the_inspection_knows_the_last_one(self):
        last = {"server": "gpu01", "title": "gpu01 서버 응답 없음", "by": "root", "begun": 100.0, "to": [], "started": ["mail"], "taken": {"by": "Kim", "since": 280.0}, "knows": [], "over": [], "stopped": False, "ended": 400.0}
        d_aquila.WATCHER.drill.last = last
        self.assertEqual(d_aquila.inspection_facts().drill, last)
        [row] = [row for row in rows(facts(drill=last)) if row["id"] == "alarms"]
        said = next(line for line in row["says"] if line.startswith("마지막 알림 훈련: "))
        self.assertTrue(said.endswith(" · 누군가 3분 만에 맡았습니다."), said)  # It goes into the file for a helper as well, which promises that it names no account.
        self.assertRegex(language.say(said, "en"), r"^Last drill of the alerts: .+ · Somebody took it after 3 min\.$")
        with mock.patch.object(d_aquila, "INSPECTED", {}):
            self.assertNotIn("Kim", d_aquila.support_text("ko"))


if __name__ == "__main__":
    unittest.main()
