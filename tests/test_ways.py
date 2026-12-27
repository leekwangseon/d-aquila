"""Checks of the ways to the people themselves: when something arrived there for the last time. The clock is set by hand."""

import json
import threading
import time
import unittest
from datetime import datetime
from unittest import mock

from backend import alerts, d_aquila, forms, hears, messages, ways
from backend.alerts import Findings
from tests.test_alerts import TOKEN, SettingsCase
from tests.test_care import DAY, HOUR, SEOUL, CareCase, at, disk, node


class LastTimes(CareCase):
    def sent(self):
        return self.watcher.status()["sent"]

    def test_the_last_time_outlives_a_restart(self):
        self.assertEqual(self.sent(), {})
        self.until(at(2, 2), [node("n1")])
        self.assertEqual(self.sent(), {"mail": at(2, 1, 2)})
        self.watcher, self.now = self.make(), at(14, 1)
        self.assertEqual((self.sent(), self.watcher.status()["last"]), ({"mail": at(2, 1, 2)}, {}))

    def test_only_what_arrived_counts(self):
        self.until(at(2, 2), [node("n1")])
        self.server.refuse = {"ops@example.com"}
        self.until(at(2, 3))
        self.assertEqual((self.sent(), self.watcher.status()["last"]["mail"]["ok"]), ({"mail": at(2, 1, 2)}, False))
        self.server.refuse = set()
        self.until(at(2, 5))
        self.assertGreater(self.sent()["mail"], at(2, 3))

    def test_one_that_some_got_has_arrived(self):
        self.options["email_recipients"] = ["gone@example.com", "ops@example.com"]
        self.server.refuse = {"gone@example.com"}
        self.until(at(2, 2), [node("n1")])
        self.assertEqual(self.sent(), {"mail": at(2, 1, 2)})

    def test_another_address_has_no_last_time_yet(self):
        self.watcher.retry.record("mail", at(2, 1))
        self.watcher.retry.record("slack", at(2, 1))
        self.watcher.retry.start_over(["mail"])
        self.assertEqual((self.sent(), self.make().status()["sent"]), ({"slack": at(2, 1)},) * 2)

    def test_nobody_who_got_a_mail_about_a_job_stands_in_the_file(self):
        for name in ("mail", hears.NEXT, "kim@example.com", alerts.JOB_MAILS):
            self.watcher.retry.record(name, at(2, 1))
        self.assertEqual(set(json.loads((self.folder / "alert-ways.json").read_text(encoding="utf-8"))["ways"]), {"mail", hears.NEXT})

    def test_a_broken_file_only_forgets(self):
        file = self.folder / "alert-ways.json"
        for text in ("{", "[]", '{"ways": 7}', '{"ways": {"mail": 7, "slack": {"sent": "x"}, "teams": {"sent": true}, "telegram": {"sent": 5.0, "more": 1}, "other": {"sent": 5}}}'):
            file.write_text(text, encoding="utf-8")
            self.assertEqual(self.make().status()["sent"], {"telegram": 5.0} if "telegram" in text else {})

    def test_the_clock_was_wrong(self):
        """It stood 4000 days ahead when the mail went out, and then behind. What is from before the start stays as it is."""
        retry = self.watcher.retry
        retry.record("slack", at(1, 1))
        retry.record("mail", at(2, 2) + 4000 * DAY)
        retry.set_back(at(2, 3), 4000 * DAY)
        self.assertEqual(self.sent(), {"slack": at(1, 1), "mail": at(2, 2)})
        retry.go_on(at(2, 1), HOUR)
        self.assertEqual(self.sent(), {"slack": at(1, 1), "mail": at(2, 3)})


class TheLookOfTheDay(CareCase):
    KEY = "aquila.trouble:channel:mail"

    def setUp(self):
        super().setUp()
        self.asked, real = [], messages.look
        look = mock.patch.object(messages, "look", lambda name, settings: (self.asked.append((name, self.now)), real(name, settings)))
        look.start()
        self.addCleanup(look.stop)

    def look(self, name="mail"):
        return self.watcher.status()["looks"].get(name)

    def test_once_a_day_and_nobody_gets_a_message(self):
        self.until(at(4, 1), every=600)
        self.assertEqual((self.asked, self.subjects), ([("mail", at(2, 9)), ("mail", at(3, 9))], []))
        self.assertEqual((self.look()["ok"], self.look()["time"]), (True, at(3, 9)))
        self.watcher = self.make()
        self.assertEqual(self.look()["time"], at(3, 9))

    def test_not_on_a_day_on_which_something_arrived(self):
        self.until(at(2, 20), [node("n1")], every=600)
        self.assertEqual((len(self.subjects), self.asked), (2, []))  # The second one is the reminder in the morning.

    def test_a_server_that_is_away_twice_is_a_problem(self):
        port, self.options["smtp_port"] = self.options["smtp_port"], 1
        web = self.web()
        self.until(at(2, 9, 30), every=600)
        self.assertEqual((self.asked, self.look()["wrong"], self.KEY in self.watcher.problems.items), ([("mail", at(2, 9))], 1, False))
        self.until(at(2, 12), every=600)
        self.assertEqual(self.asked, [("mail", at(2, 9)), ("mail", at(2, 10))])  # And then no more until tomorrow.
        [(_, told)] = web.heard
        self.assertIn("메일 알림이 나가지 않음", json.dumps(told, ensure_ascii=False))
        self.assertIn("미리 연결해 보고", self.watcher.problems.items[self.KEY]["detail"])
        self.watcher, self.now = self.make(), at(2, 11, 51)
        self.options["smtp_port"] = port
        self.until(at(3, 8, 50), every=600)
        self.assertIn(self.KEY, self.watcher.problems.items)  # Nobody has looked since then.
        self.until(at(3, 9, 30))
        self.assertNotIn(self.KEY, self.watcher.problems.items)
        self.assertEqual([told["text"][2:] for _, told in web.heard[1:]], ["아직 남은 장애: 메일 알림이 나가지 않음", "해결: 메일 알림이 나가지 않음"])
        self.assertEqual(self.subjects, [])

    def test_a_refused_sign_in_is_tried_once_a_day(self):
        self.server.login = True
        self.options.update(smtp_username="me", smtp_password="old")
        self.until(at(2, 20), every=600)
        self.assertEqual((self.asked, self.KEY in self.watcher.problems.items), ([("mail", at(2, 9))], False))
        self.until(at(3, 20), every=600)
        self.assertEqual((self.asked[1:], self.KEY in self.watcher.problems.items), ([("mail", at(3, 9))], True))
        self.assertIn("계정이나 비밀번호를 거절", self.watcher.problems.items[self.KEY]["detail"])

    def test_new_settings_are_looked_at_and_end_it(self):
        self.options["smtp_port"] = 1
        self.until(at(2, 11), every=600)
        self.assertIn(self.KEY, self.watcher.problems.items)
        self.options["smtp_port"] = self.server.server_address[1]
        self.watcher.retry.start_over(["mail"])
        self.assertIsNone(self.look())
        self.until(at(2, 11, 10))
        self.assertNotIn(self.KEY, self.watcher.problems.items)

    def test_a_look_does_not_end_what_a_message_has_shown(self):
        """The server lets us in, and refuses every address."""
        self.server.refuse = {"ops@example.com"}
        self.until(at(2, 3), [node("n1")])
        self.assertIn(self.KEY, self.watcher.problems.items)
        self.assertEqual(self.asked, [])
        self.watcher = self.make()  # It does not know any more that nothing gets out.
        self.found, self.now = Findings(), at(2, 9)
        with mock.patch.object(self.watcher, "tell_absence"), mock.patch.object(self.watcher, "tell_problems"), mock.patch.object(self.watcher, "remind"):
            self.until(at(2, 9, 30))
        self.assertEqual((self.look()["ok"], self.KEY in self.watcher.problems.items), (True, True))

    def test_teams_and_slack_are_not_asked(self):
        self.options.clear()
        web = self.web()
        self.options.update(teams_webhook_url=f"{web.url}/teams", webhook_url=f"{web.url}/program")
        self.until(at(3, 1), every=600)
        self.assertEqual((self.asked, web.heard), ([], []))

    def test_telegram(self):
        web = self.web(telegram_token=TOKEN, telegram_chats=[{"id": "1", "name": "Ops"}, {"id": "2", "name": "Kim"}, {"id": "3", "name": "Grown"}])
        del self.options["slack_webhook_url"], self.options["smtp_host"]
        gone = {"1": (200, {"ok": True}), "2": (403, {}), "3": (400, {"parameters": {"migrate_to_chat_id": -100}})}
        web.answers["getChat"] = lambda asked: gone[asked["chat_id"]]
        with mock.patch.object(messages, "TELEGRAM", web.url):
            self.until(at(2, 20), every=600)
            self.assertEqual([path.rsplit("/", 1)[-1] for path, _ in web.heard], ["getMe", "getChat", "getChat", "getChat"])
            self.assertEqual((self.look("telegram")["partly"], self.look("telegram")["wrong"]), (True, 0))
            self.assertIn("Kim: ", self.look("telegram")["detail"])
            gone.update({name: (403, {}) for name in gone})
            self.until(at(3, 20), every=600)
            self.assertEqual((self.look("telegram")["wrong"], "aquila.trouble:channel:telegram" in self.watcher.problems.items), (2, True))


class ThatAllIsWell(CareCase):
    """2026-03-02 is a Monday."""

    def setUp(self):
        super().setUp()
        self.options["calm"] = "week"
        self.watcher.count_servers = lambda: 18

    def told(self):
        return [(mail["Subject"].removeprefix("[D-aquila] "), mail.get_content()) for _, mail in self.server.mails]

    def test_every_monday(self):
        self.until(at(17, 1), every=600)
        self.assertEqual([subject for subject, _ in self.told()], ["정기 알림: 이상 없음"] * 3)
        first, second = self.told()[0][1], self.told()[1][1]
        self.assertIn("Demo의 D-aquila가 서버 18대를 지켜보고 있습니다.\n지금 이어지는 장애는 없습니다.", first)
        self.assertNotIn("7일 동안", first)  # Nobody has counted for so long.
        self.assertIn("지난 7일 동안 이 방법으로 보낸 알림은 없습니다.", second)
        self.assertIn("이 알림은 매주 월요일 아침에 옵니다. 오지 않으면", second)

    def test_what_goes_on_and_how_many_messages(self):
        self.until(at(8, 1), every=600)
        self.server.mails.clear()
        self.until(at(8, 2), [node("n1")])
        self.until(at(8, 3), [disk("n2")])
        self.watcher.pauses.add("n3", at(20, 1), "alice", "", self.now)
        self.until(at(9, 8), [disk("n2"), node("n3")], every=600)
        self.server.mails.clear()
        self.watcher = self.make()
        self.until(at(9, 9, 5), [disk("n2"), node("n3")], every=600)
        [(subject, text)] = [row for row in self.told() if "정기" in row[0]]
        self.assertEqual(subject, "정기 알림: 이어지는 장애 1건")
        self.assertIn("- n2 1번 디스크 고장\n  시작: 2026-03-08 02:00", text)
        self.assertNotIn("n3", text)
        self.assertIn("알림을 잠시 멈춘 장애가 1건 있습니다.", text)
        self.assertIn("보낸 알림은 4건입니다.", text)  # n1 broken and fine again, n2 broken, and its reminder in the morning.

    def test_a_mail_does_not_say_that_mails_do_not_get_out(self):
        """Another place takes the same mail server. When this message arrives there, the server works."""
        self.options["places"] = {"way:storage1": {"name": "Kim", "way": "mail", "mails": ["kim@example.com"], "groups": ["storage"]}}
        self.watcher.retry.keep("mail", look={"time": at(8, 23), "ok": False, "detail": "no", "partly": False, "refused": True, "away": True, "wrong": 2, "since": at(7, 9)})
        self.now = at(9, 8)
        with mock.patch.object(messages, "look", side_effect=messages.NoSignIn("no")):
            self.until(at(9, 9, 5), every=300)
        self.assertIn("aquila.trouble:channel:mail", self.watcher.problems.items)
        self.assertEqual([subject for subject, _ in self.told() if "정기" in subject], ["정기 알림: 이상 없음"] * 2)

    def test_the_first_of_a_month_and_where_it_was_off_at_that_time(self):
        """It starts in the night. Nobody has to wake up for this."""
        self.options["calm"] = "month"
        self.watcher.retry.keep("mail", counted="2026-02-01", calm="2026-02-01")
        self.now = at(2, 1)
        self.until(at(2, 9))
        self.assertEqual(self.told(), [])
        self.until(at(2, 9, 15))
        self.assertEqual([subject for subject, _ in self.told()], ["정기 알림: 이상 없음"])
        self.until(at(31, 20), every=600)
        self.assertEqual(len(self.told()), 1)

    def test_where_the_whole_day_is_quiet(self):
        """They work at night. A message that never comes would tell them that something is broken."""
        self.options.update(quiet=True, quiet_from=8, quiet_to=20)
        self.until(at(3, 8), every=600)
        self.assertEqual(len(self.told()), 1)
        self.assertEqual(datetime.fromtimestamp(self.watcher.status()["sent"]["mail"], SEOUL).hour, 20)

    def test_a_new_address_waits_for_the_next_monday(self):
        self.until(at(2, 10))
        self.options["email_recipients"] = ["ops@example.com", "kim@example.com"]
        self.watcher.retry.start_over(["mail"])
        self.until(at(4, 2), every=600)
        self.options["places"] = {"way:storage1": {"name": "Lee", "way": "mail", "mails": ["lee@example.com"], "groups": ["storage"]}}
        self.until(at(9, 8), every=600)
        self.assertEqual([to for to, _ in self.server.mails], [["ops@example.com"]])
        self.until(at(9, 10))
        self.assertEqual(sorted(to[0] for to, _ in self.server.mails[1:]), ["lee@example.com", "ops@example.com"])

    def test_not_at_once_when_it_is_switched_on_and_not_in_quiet_hours(self):
        self.options.update(calm_from=at(2, 12), quiet=True, quiet_from=22, quiet_to=11)
        self.now = at(2, 12)
        self.until(at(9, 10, 50), every=600)
        self.assertEqual(self.told(), [])
        self.until(at(9, 11, 10))
        self.assertEqual(len(self.told()), 1)

    def test_a_way_that_was_away_gets_it_later_and_a_program_never(self):
        web = self.web()
        self.options["webhook_url"] = f"{web.url}/program"
        port, self.options["smtp_port"] = self.options["smtp_port"], 1
        self.until(at(2, 10))
        self.assertEqual((self.told(), [message["text"] for path, message in web.heard if path == "/slack"]), ([], ["🟢 정기 알림: 이상 없음", "🔴 장애: 메일 알림이 나가지 않음"]))
        self.options["smtp_port"] = port
        self.until(at(2, 13))
        self.assertEqual([subject for subject, _ in self.told()], ["정기 알림: 이상 없음"])
        self.assertEqual([message["event"] for path, message in web.heard if path == "/program"], ["alert.started", "alert.ended"])

    def test_never_by_itself(self):
        del self.options["calm"]
        self.until(at(3, 1), every=600)
        self.assertEqual((self.told(), d_aquila.default_alert_channels()["calm"]), ([], ""))


class Places(CareCase):
    """More places than the usual ways, each with kinds of its own."""

    STORAGE, NIGHT = "way:storage1", "way:night001"

    def place(self, name, way="mail", groups=("storage",), **more):
        return {"name": name, "way": way, "mails": [f"{name.lower()}@example.com"] if way == "mail" else [], "url": "", "chats": [], "groups": [*groups], "urgent": False, **more}

    def to(self, address):
        return [mail["Subject"].removeprefix("[D-aquila] ") for to, mail in self.server.mails if to == [address]]

    def test_every_kind_stands_in_one_group(self):
        kinds = [kind for _label, kinds in ways.GROUPS.values() for kind in kinds]
        self.assertEqual(sorted(kinds), sorted(alerts.PROBLEMS))
        self.assertEqual(len(ways.GROUPS), 6)

    def test_each_place_hears_of_its_own_kinds(self):
        self.options["places"] = {self.STORAGE: self.place("Kim")}
        self.until(at(2, 2), [node("n1"), disk("n1")])
        self.until(at(2, 3), [node("n1")])
        self.assertEqual(self.to("ops@example.com"), ["장애: n1 꺼짐 외 1건", "해결: n1 1번 디스크 고장"])
        self.assertEqual(self.to("kim@example.com"), ["장애: n1 1번 디스크 고장", "해결: n1 1번 디스크 고장"])
        [story] = [row["story"] for row in self.watcher.problems.stories() if row["kind"] == "disk.failed"]
        self.assertEqual(sorted(step["who"] for step in story if step["what"] == "told"), ["Kim", "mail"])

    def test_a_place_that_comes_later_changes_nothing_for_the_others(self):
        self.until(at(2, 2), [node("n1"), disk("n1")])
        self.options["places"] = {self.STORAGE: self.place("Kim")}
        self.watcher = self.make()
        self.until(at(2, 3), [node("n1"), disk("n1")])
        self.assertEqual((self.to("ops@example.com"), self.to("kim@example.com")), (["장애: n1 꺼짐 외 1건"], ["장애: n1 1번 디스크 고장"]))

    def test_another_slack_that_wants_only_what_is_urgent(self):
        web = self.web()
        self.options["slack_webhook_url"] = ""
        self.options["places"] = {self.NIGHT: self.place("Night", "slack", ways.GROUPS, url=f"{web.url}/night", urgent=True)}
        self.until(at(2, 2), [disk("n1", " weak"), node("n2")])
        self.assertEqual([(path, told["text"][2:]) for path, told in web.heard], [("/night", "장애: n2 꺼짐")])
        self.watcher.problems.take("node.down:n2", "alice", self.now)
        self.until(at(2, 2, 10), [disk("n1", " weak"), node("n2")])
        self.assertEqual([path for path, _ in web.heard], ["/night"] * 2)

    def test_a_place_that_is_told_again_and_in_the_morning(self):
        self.options.update(again=30, email_recipients=[], places={self.STORAGE: self.place("Kim")})
        self.until(at(2, 2), [node("n1"), disk("n1")])
        self.assertEqual(self.to("kim@example.com"), ["장애: n1 1번 디스크 고장", "아직 아무도 맡지 않은 장애: n1 1번 디스크 고장"])
        self.until(at(2, 9, 10), [node("n1"), disk("n1")])
        self.assertEqual(self.to("kim@example.com")[2:], ["아직 남은 장애: n1 1번 디스크 고장"])

    def test_a_place_that_does_not_work(self):
        web = self.web()
        web.answers["night"] = (404, {})
        self.options["slack_webhook_url"] = ""
        self.options["places"] = {self.NIGHT: self.place("Night", "slack", url=f"{web.url}/night")}
        self.until(at(2, 2), [disk("n1")])
        self.assertEqual(self.to("ops@example.com"), ["장애: n1 1번 디스크 고장", "장애: 'Night' 알림이 나가지 않음"])
        self.assertEqual(self.watcher.status()["last"][self.NIGHT]["ok"], False)
        del self.options["places"]
        self.until(at(2, 3), [disk("n1")])
        self.assertEqual(self.to("ops@example.com")[2:], ["알림 끝: 'Night' 알림이 나가지 않음"])

    def test_one_mail_server_that_is_away_is_one_problem(self):
        self.options.update(smtp_port=1, places={self.STORAGE: self.place("Kim"), self.NIGHT: self.place("Lee")})
        self.until(at(2, 2), [disk("n1")])
        self.assertEqual([key for key in self.watcher.problems.items if key.startswith("aquila")], ["aquila.trouble:channel:mail"])

    def test_one_password_that_was_changed_is_one_problem_and_one_try_a_day(self):
        """The other place takes the same account, so it cannot tell that the account is broken, and would only be refused as well."""
        self.server.login = True
        self.options.update(smtp_username="me", smtp_password="old", again=30, next_after=30, next_name="Lee", next_mails=["lee@example.com"], places={self.STORAGE: self.place("Kim", groups=ways.GROUPS)})
        web, tries, connect = self.web(), [], messages._connect
        with mock.patch.object(messages, "_connect", lambda *about: (tries.append(self.now), connect(*about))[1]):
            self.until(at(4, 8), every=300)
        self.assertEqual(tries, [at(2, 9), at(3, 9)])
        self.assertEqual([key for key in self.watcher.problems.items if key.startswith("aquila")], ["aquila.trouble:channel:mail"])
        self.assertEqual([told["text"][2:] for _path, told in web.heard], ["장애: 메일 알림이 나가지 않음", "아직 아무도 맡지 않은 장애: 메일 알림이 나가지 않음"])

    def test_a_mail_server_that_was_away_in_the_morning(self):
        """Whatever was tried meanwhile, on the next day it is over."""
        self.options["places"] = {self.STORAGE: self.place("Kim", groups=ways.GROUPS)}
        web, port, self.options["smtp_port"] = self.web(), self.options["smtp_port"], 1
        for begin in (8, 10):  # The second time with a message that was on its way, and whose problem is over before the server is back.
            with self.subTest(begin=begin):
                self.now = at(2, begin)
                self.options["smtp_port"] = 1
                if begin == 10:
                    self.found = Findings([disk("n1")])
                    self.watcher.pauses.add("n1", at(4, 1), "alice", "", at(2, 10, 45))
                self.until(at(2, 11), [disk("n1")] if begin == 10 else ())
                self.options["smtp_port"] = port
                self.until(at(3, 10))
                self.assertEqual([key for key in self.watcher.problems.items if key.startswith("aquila")], [])
                self.watcher = self.make()
        self.assertTrue([told for _path, told in web.heard if "메일 알림이 나가지 않음" in told["text"]])

    def test_a_way_that_worked_since_the_start_and_does_not_any_more(self):
        self.options["places"] = {self.STORAGE: self.place("Kim")}
        self.until(at(2, 2), [disk("n1")])
        self.options["smtp_port"] = 1
        self.found = Findings()
        self.watcher.problems.items.clear()
        self.until(at(3, 12), every=600)
        self.assertEqual(list(self.watcher.problems.items), ["aquila.trouble:channel:mail"])

    def test_an_address_that_is_refused_is_told_by_the_other_one(self):
        self.options["places"] = {self.STORAGE: self.place("Kim", groups=ways.GROUPS)}
        self.server.refuse = {"ops@example.com"}
        self.until(at(2, 3), [node("n1")])
        self.assertEqual(self.to("kim@example.com"), ["장애: n1 꺼짐", "장애: 메일 알림이 나가지 않음"])

    def test_a_sender_that_is_refused_is_not_mended_by_a_look(self):
        """The server lets us in and still takes no mail. It is one problem for all, and only a mail that gets out ends it."""
        self.options["places"] = {self.STORAGE: self.place("Kim", groups=ways.GROUPS)}
        with mock.patch.object(messages, "send_mail", side_effect=messages.NoSender("no")):
            self.until(at(2, 3), [node("n1")])
            self.watcher.problems.items.pop("node.down:n1")  # Nothing is left to be told.
            self.found = Findings()
            self.until(at(3, 12), every=600)
        self.assertEqual((list(self.watcher.problems.items), self.watcher.status()["looks"]["mail"]["ok"]), (["aquila.trouble:channel:mail"], True))

    def test_one_bot_that_telegram_does_not_know_any_more(self):
        web = self.web(telegram_token=TOKEN, telegram_chats=[{"id": "1", "name": "Ops"}])
        self.options.update(smtp_host="", places={self.STORAGE: self.place("Kim", "telegram", ways.GROUPS, chats=[{"id": "2", "name": "Kim"}])})
        web.answers.update({name: (401, {}) for name in ("getMe", "getChat", "sendMessage")})
        with mock.patch.object(messages, "TELEGRAM", web.url):
            self.until(at(2, 20), every=600)
            self.assertEqual([key for key in self.watcher.problems.items], ["aquila.trouble:channel:telegram"])
            self.assertEqual([path for path, _ in web.heard if path.endswith("sendMessage")], [])
            web.answers.clear()
            self.until(at(3, 12), every=600)
            self.assertEqual(self.watcher.problems.items, {})
            # A chat that is gone is something else: the bot can tell the others.
            web.heard.clear()
            web.answers["getChat"] = web.answers["sendMessage"] = lambda asked: (403, {}) if asked["chat_id"] == "1" else (200, {})
            self.until(at(6, 12), every=600)
            self.assertIn("2", [told["chat_id"] for path, told in web.heard if path.endswith("sendMessage") and "텔레그램" in told["text"]])

    def test_many_places_whose_server_says_nothing(self):
        """Each of them would hold the round for as long as one slow way may, and whoever stands behind them hears of it that much later."""
        web, gate, send = self.web(), threading.Event(), messages.send
        self.addCleanup(gate.set)
        self.options["slack_webhook_url"] = ""
        self.options["places"] = {**{f"way:mail{number:04}": self.place(f"m{number}", groups=ways.GROUPS) for number in range(19)}, self.NIGHT: self.place("Night", "slack", ways.GROUPS, url=f"{web.url}/night")}

        def hang(channel, *rest):
            if channel == "mail":
                gate.wait(30)
            send(channel, *rest)

        with mock.patch.object(messages, "send", hang), mock.patch.object(alerts, "SLOW_WAY", 0.4):
            began = time.monotonic()
            self.until(at(2, 1, 5), [node("n1")])
            took = time.monotonic() - began
            for thread in list(self.watcher.retry.on_the_way.values()):
                if not self.server.mails and web.heard:
                    break
                thread.join(5)
            self.assertLess(took, 6)  # One after the other it was 8 seconds for the mails alone.
            self.assertEqual([told["text"][2:] for _path, told in web.heard], ["장애: n1 꺼짐"])
            gate.set()
            for thread in list(self.watcher.retry.on_the_way.values()):
                thread.join(20)
        self.until(at(2, 1, 10), [node("n1")])
        self.assertEqual(len(self.server.mails), 20)
        self.assertNotIn("missed", self.watcher.problems.items["node.down:n1"])

    def test_one_look_a_day_for_one_account(self):
        self.options.update(places={self.STORAGE: self.place("Kim"), self.NIGHT: self.place("Lee")})
        with mock.patch.object(messages, "look") as look:
            self.until(at(2, 12), every=600)
        self.assertEqual([call.args[0] for call in look.call_args_list], ["mail"])

    def test_what_somebody_wrote_into_the_file_by_hand(self):
        good = self.place("Kim")
        for places in (7, {self.STORAGE: 7}, {self.STORAGE: {**good, "way": "fax"}}, {self.STORAGE: {**good, "groups": 0}}, {self.STORAGE: {**good, "groups": ["x"]}}):
            self.assertEqual([way.kinds for way in ways.of({**self.options, "places": places}) if way.called and way.kinds], [])

    def test_what_reaches_nobody(self):
        kinds = ["node.down", "node.drain", "disk.full"]
        lost = lambda **more: ways.unheard({**self.options, "email_recipients": [], "enabled_events": kinds, **more}, kinds, alerts.CAN_BE_URGENT)  # noqa: E731
        self.assertEqual(lost(), kinds)
        self.assertEqual(lost(email_recipients=["ops@example.com"]), [])
        self.assertEqual(lost(email_recipients=["ops@example.com"], urgent_only=["mail"]), ["node.drain"])
        self.assertEqual(lost(places={self.STORAGE: self.place("Kim")}), ["node.down", "node.drain"])


class TheSettings(SettingsCase):
    def test_when_somebody_asks_for_a_message_that_all_is_well(self):
        self.assertEqual(d_aquila.set_alert_channels(self.form(), "t")["alert_channels"]["calm"], "")
        first = d_aquila.set_alert_channels(self.form(calm="week"), "t")["alert_channels"]
        self.assertGreater(first["calm_from"], 0)
        self.assertEqual(d_aquila.set_alert_channels(self.form(calm=None, page_url="http://a"), "t")["alert_channels"]["calm_from"], first["calm_from"])
        self.assertGreater(d_aquila.set_alert_channels(self.form(calm="month"), "t")["alert_channels"]["calm_from"], first["calm_from"])


    KIM = {"name": " Kim ", "way": "mail", "mails": ["b@example.com", "a@example.com", "a@example.com"], "url": "https://example.com/left", "groups": ["storage"]}

    def test_a_place_is_kept_and_whoever_may_not_change_it_sees_nothing_of_it(self):
        shown = d_aquila.set_alert_channels(self.form(places={"way:storage1": self.KIM}), "t")
        self.assertEqual(shown["alert_channels"]["places"]["way:storage1"], {"name": "Kim", "way": "mail", "mails": ["a@example.com", "b@example.com"], "url": "", "chats": [], "groups": ["storage"], "urgent": False})
        self.assertEqual((shown["in_use"], shown["ways"]["way:storage1"], shown["lost"], shown["warranty_ways"]), (["mail", "way:storage1"], "all", [], ["mail"]))
        self.assertIn({"id": "storage", "name": "저장소와 디스크", "kinds": ["storage.down", "disk.full", "disk.failed"]}, shown["groups"])
        with mock.patch.object(d_aquila, "has_permission", return_value=False):
            self.assertNotIn("Kim", json.dumps(d_aquila.get_alert_channels("t")))
        self.assertEqual(d_aquila.set_alert_channels(self.form(), "t")["alert_channels"]["places"], shown["alert_channels"]["places"])  # A page from before the update.
        self.assertEqual(d_aquila.set_alert_channels(self.form(places={}), "t")["alert_channels"]["places"], {})

    def test_a_place_that_nothing_would_reach(self):
        slack = {**self.KIM, "way": "slack", "url": "https://example.com/x"}
        for wrong, says in (({**self.KIM, "name": " "}, "이름"), ({**self.KIM, "mails": []}, "주소나 대화방"), ({**self.KIM, "mails": ["x"]}, "올바르지"), ({**self.KIM, "groups": []}, "종류"), ({**slack, "url": "x"}, "올바르지"), ({**self.KIM, "way": "telegram"}, "봇 토큰")):
            with self.assertRaises(d_aquila.HTTPException) as refused:
                d_aquila.set_alert_channels(self.form(places={"way:storage1": wrong}), "t")
            self.assertIn(says, refused.exception.detail)
        with self.assertRaises(d_aquila.HTTPException):
            d_aquila.set_alert_channels(self.form(places={"way:storage1": self.KIM, "way:storage2": {**slack, "name": "kim"}}), "t")
        with self.assertRaises(ValueError):
            self.form(places={"mail": self.KIM})

    def test_two_people_and_the_places(self):
        first = {name: {**self.KIM, "name": name} for name in ("way:aaaaaaaa", "way:bbbbbbbb")}
        before = d_aquila.set_alert_channels(self.form(places=first), "t")["alert_channels"]
        rows = before["places"]
        d_aquila.set_alert_channels(self.form(places={**rows, "way:cccccccc": {**self.KIM, "name": "new"}, "way:bbbbbbbb": {**rows["way:bbbbbbbb"], "urgent": True}}), "t")
        saved = d_aquila.set_alert_channels(self.form(before=before, places={"way:aaaaaaaa": {**rows["way:aaaaaaaa"], "groups": ["room"]}, "way:bbbbbbbb": rows["way:bbbbbbbb"]}), "t")["alert_channels"]["places"]
        self.assertEqual({name: (row["groups"], row["urgent"]) for name, row in saved.items()}, {"way:aaaaaaaa": (["room"], False), "way:bbbbbbbb": (["storage"], True), "way:cccccccc": (["storage"], False)})
        with self.assertRaises(forms.Clash) as clash:  # Meanwhile the other one changed what this one takes away.
            d_aquila.set_alert_channels(self.form(before=before, places={"way:aaaaaaaa": rows["way:aaaaaaaa"]}), "t")
        self.assertEqual([(row["at"], row["mine"], row["now"]["urgent"]) for row in clash.exception.clashes], [(["places", "way:bbbbbbbb"], None, True)])

    def test_a_test_for_one_place_alone(self):
        places = {"way:storage1": {**self.KIM, "mails": ["kim@example.com"]}}
        d_aquila.set_alert_channels(self.form(places=places), "t")
        with mock.patch.object(d_aquila.WATCHER, "retry", alerts.Retry()):
            [row] = d_aquila.test_alert_channels(self.form(places=places), "t", only="way:storage1")["results"]
            self.assertEqual((row["label"], row["way"], row["ok"], [to for to, _ in self.server.mails]), ("Kim", "mail", True, [["kim@example.com"]]))
            self.assertEqual(set(d_aquila.WATCHER.status()["sent"]), {"way:storage1"})
            d_aquila.test_alert_channels(self.form(places=places), "t")
            self.assertEqual(len(self.server.mails), 3)
            d_aquila.set_alert_channels(self.form(places={"way:storage1": {**places["way:storage1"], "name": "Lee"}}), "t")
            self.assertEqual(set(d_aquila.WATCHER.status()["sent"]), {"mail", "way:storage1"})  # Another name is the same place.
            d_aquila.set_alert_channels(self.form(places={"way:storage1": {**places["way:storage1"], "mails": ["lee@example.com"]}}), "t")
            self.assertEqual(set(d_aquila.WATCHER.status()["sent"]), {"mail"})
        with self.assertRaises(d_aquila.HTTPException):
            d_aquila.test_alert_channels(self.form(), "t", only="way:nothing1")


class TheInspection(CareCase):
    def test_it_knows_the_last_times(self):
        self.watcher.retry.record("mail", at(2, 1))
        with mock.patch.object(d_aquila, "WATCHER", self.make()), mock.patch.object(d_aquila, "alarms_in_use", return_value=["mail"]):
            facts = d_aquila.inspection_facts()
        self.assertEqual((facts.ways_last, facts.ways_sent), ({}, {"mail": at(2, 1)}))


if __name__ == "__main__":
    unittest.main()
