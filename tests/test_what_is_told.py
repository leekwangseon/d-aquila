"""Whole stories: something breaks, changes, nobody can tell, a way out is away, and at last it is over. What do people hear?"""

import json
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend import alerts, clusters, d_aquila, language, messages, own_files  # noqa: E402
from backend.alerts import Findings, Problem  # noqa: E402
from tests.test_alerts import WebServer, WithMailServer  # noqa: E402

HOUR, DAY = 3600, 86400
MAIL = {"smtp_host": "mail", "email_recipients": ["ops@example.com"], "enabled_events": [*alerts.PROBLEMS, "approval.request"], "remind": False}
PHONE = {"telegram_token": f"1234567:{'A' * 35}", "telegram_chats": [{"id": "1", "name": "room"}], "urgent_only": ["telegram"]}


def nodes(**states):
    return alerts.judge_nodes({"name": name, "state": state} for name, state in states.items())


def data(used):
    return alerts.judge_space([{"mountpoint": "/data", "usage_percent": used, "free_bytes": 1 << 33}])


def bay(state):
    return alerts.judge_bays([{"id": "arr1/0", "name": "arr1", "slots": [{"slot": 3, "state": state, "why": "", "model": "", "serial": "", "group": ""}]}])


class Story(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder, self.now, self.settings = Path(folder.name), 1_770_000_000, {**MAIL, **PHONE}
        self.away, self.sent, self.beats, self.found = set(), [], [], Findings()
        for name, value in (("send", self.send), ("beat", lambda url: self.beats.append(self.now)), ("look", self.look)):
            patch = mock.patch.object(messages, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        patch = mock.patch.object(alerts, "started_at", return_value=0.0)
        patch.start()
        self.addCleanup(patch.stop)
        self.start()

    def start(self):
        self.watcher = alerts.Watcher(self.folder, [alerts.Look(lambda: self.found)], lambda: self.settings, lambda: alerts.Writer("Demo"))
        self.book = self.watcher.problems

    def look(self, channel, _settings):
        if channel in self.away:
            raise messages.NoWay("no answer")

    def send(self, channel, settings, subject, text, event, payload):
        self.look(channel, settings)
        self.sent.append((channel, subject, text, payload))

    def run_for(self, seconds, found, every=30):
        self.found = found
        end = self.now + seconds
        while self.now < end:
            self.now = min(self.now + every, end)
            self.watcher.step(self.now)

    def heard(self, channel="mail"):
        """Without what it says about its own mail."""
        return [subject for name, subject, *_ in self.sent if name == channel and "알림이 나가지 않음" not in subject]

    def last(self, channel="mail"):
        return next(text for name, _subject, text, _payload in reversed(self.sent) if name == channel)

    def places(self):
        return [(row["place"], row["ended"] is not None) for row in self.rows()]

    def rows(self):
        return [row for row in self.book.history() if row["kind"] != "aquila.trouble"]

    def items(self):
        return {key: item for key, item in self.book.items.items() if item["kind"] != "aquila.trouble"}


class NobodyKnows(Story):
    def test_between_two_limits_it_goes_on(self):
        self.run_for(HOUR, data(91))
        self.run_for(3 * DAY, data(89), every=600)
        self.run_for(HOUR, data(91))
        self.assertEqual((self.heard(), len(self.book.open_problems())), (["장애: /data 저장 공간 91% 사용"], 1))
        self.run_for(HOUR, data(50))
        self.assertEqual((self.heard()[1:], self.places()), (["해결: /data 저장 공간 91% 사용"], [("/data", True)]))
        self.assertGreater(self.book.past[0]["ended"] - self.book.past[0]["since"], 3 * DAY)

    def test_a_weekend_in_maintenance_and_a_server_that_is_off(self):
        self.run_for(HOUR, nodes(n1="DOWN"))
        self.run_for(HOUR, bay("failed"))
        self.run_for(3 * DAY, nodes(n1="DOWN+MAINT"), every=600)
        self.run_for(HOUR, nodes(n1="IDLE"))
        self.run_for(HOUR, bay("ok"))
        self.assertEqual(self.heard(), ["장애: n1 꺼짐", "장애: arr1 3번 디스크 고장", "해결: n1 꺼짐", "해결: arr1 3번 디스크 고장"])

    def test_thirty_hours_without_power(self):
        self.run_for(HOUR, bay("failed"))
        self.now += 30 * HOUR
        self.start()
        self.run_for(600, bay("unknown"))
        self.run_for(HOUR, bay("failed"))
        self.assertEqual(self.heard(), ["장애: arr1 3번 디스크 고장", "D-aquila가 멈췄다가 다시 시작했습니다"])

    def test_what_was_taken_out_is_not_called_solved(self):
        self.run_for(HOUR, bay("failed"))
        self.run_for(HOUR, Findings(gone={"disk.failed:arr1/0:3", "disk.failed:arr1/0:3 weak"}))
        self.assertEqual(self.heard()[1:], ["알림 끝: arr1 3번 디스크 고장"])
        self.assertIn("고쳐졌다는 뜻은 아닙니다.", self.last())
        self.assertEqual((self.places(), self.items()), ([("arr1/0:3", True)], {}))

    def test_after_a_month_without_a_word_people_hear_that(self):
        self.run_for(HOUR, nodes(n1="DOWN"))
        self.run_for(29 * DAY, Findings(), every=HOUR)
        self.assertEqual(len(self.book.open_problems()), 1)
        self.run_for(2 * DAY, Findings(), every=HOUR)
        self.assertEqual((self.heard()[1:], self.places()), (["알림 끝: n1 꺼짐"], [("n1", True)]))
        self.assertIn("30일 동안 어떤 상태인지 확인하지 못했습니다.", self.last())

    def test_a_long_stop_of_d_aquila_is_no_month_without_a_word(self):
        self.run_for(HOUR, nodes(n1="DOWN"))
        self.now += 40 * DAY
        self.start()
        self.run_for(HOUR, Findings())
        self.run_for(HOUR, nodes(n1="DOWN"))
        self.assertEqual([subject for subject in self.heard() if "n1" in subject], ["장애: n1 꺼짐"])

    def test_all_was_well_the_last_time(self):
        """One good look, and after it nobody can tell any more."""
        self.run_for(HOUR, data(91))
        self.run_for(30, data(80))
        self.run_for(2 * HOUR, data(89))
        self.assertEqual((len(self.heard()), self.items()), (2, {}))

    def test_one_touch_is_forgotten(self):
        for _ in range(3):
            self.run_for(30, data(90))
            self.run_for(5 * HOUR, data(89))
            self.assertEqual(self.book.now(self.now), [])
        self.assertEqual(self.sent, [])
        self.run_for(30, data(90))
        self.run_for(240, data(89))
        self.assertEqual(len(self.book.now(self.now)), 1)

    def test_a_sign_that_nobody_sees_again_holds_up_nobody(self):
        self.run_for(30, data(90))
        self.run_for(90, data(89))
        began = self.now
        self.run_for(alerts.START_AFTER + 30, nodes(n1="DOWN"))
        self.assertEqual((self.heard(), self.now - began), (["장애: n1 꺼짐"], 150))

    def test_a_node_that_came_back_with_less_than_it_should_have(self):
        """Slurm calls it invalid and sends it no jobs, so it must not count as free."""
        for state in ("INVAL", "IDLE+INVALID_REG", "IDLE+CLOUD+INVALID_REG"):
            self.assertEqual(alerts.node_condition(state), "warn", state)
        found = alerts.judge_nodes([{"name": "n1", "state": "IDLE+INVALID_REG", "reason": "gres/gpu count reported lower than configured (3 < 4)"}])
        self.assertEqual([(problem.key, "3 < 4" in problem.detail) for problem in found.bad], [("node.drain:n1", True)])

    def test_a_node_that_wakes_up(self):
        for state, condition in {"ALLOCATED+NOT_RESPONDING+POWERING_UP": "busy", "MIXED+POWERING_UP*": "busy", "IDLE+POWER_UP+NOT_RESPONDING": "idle", "DOWN+POWERING_UP": "down", "IDLE+DRAIN+POWERING_UP": "warn", "IDLE+NOT_RESPONDING": "down", "IDLE*": "down"}.items():
            self.assertEqual(alerts.node_condition(state), condition, state)

    def test_one_disk_of_lustre_stays_full_when_the_whole_fills_up(self):
        def scratch(whole, fullest):
            return alerts.judge_file_systems([{"name": "scratch", "folder": "/scratch", "connected": True, "total_bytes": 1 << 40, "free_bytes": 1, "usage_percent": whole, "disks": [{"name": "OST0001", "usage_percent": fullest}]}])

        self.run_for(HOUR, scratch(70, 95))
        self.run_for(DAY, scratch(91, 97), every=300)
        self.assertEqual(self.heard(), ["장애: /scratch 일부 디스크(OST) 95% 사용", "장애: /scratch 저장 공간 91% 사용"])
        self.run_for(HOUR, scratch(60, 60))
        self.assertEqual(self.heard()[2:], ["해결: /scratch 일부 디스크(OST) 95% 사용 외 1건"])


class OneThing(Story):
    def test_a_disk_that_fills_up_at_once_is_one_problem(self):
        self.run_for(300, data(70))
        self.run_for(HOUR, data(99))
        self.assertEqual((self.heard(), self.heard("telegram")), (["장애: /data 저장 공간이 거의 남지 않음 (99%)"],) * 2)
        self.assertIn("장애 1건이 발생", self.last())
        self.run_for(HOUR, Findings([*data(99).bad, *nodes(n1="DOWN").bad]))
        self.assertIn("전에 알려 드린 장애 1건도", self.last())
        self.run_for(HOUR, Findings(good=data(50).good | nodes(n1="IDLE").good))
        self.assertIn("장애 2건이 해결", self.last())
        self.assertIn("지금 남은 장애는 없습니다.", self.last())
        self.assertEqual(self.items(), {})

    def test_what_gets_better_but_not_well(self):
        self.run_for(HOUR, data(91))
        self.run_for(HOUR, data(99))
        self.assertNotIn("전에 알려 드린", self.last())  # It is the same disk.
        self.run_for(HOUR, data(96))
        self.assertIn("지금 상태: /data 저장 공간 96% 사용", self.last())
        self.assertIn("아직 남은 장애가 1건", self.last())
        self.assertIn("급한 장애는 모두 끝났습니다. 다른 장애가 1건 있습니다.", self.last("telegram"))
        self.run_for(HOUR, data(50))
        self.assertEqual(self.heard()[2:], ["해결: /data 저장 공간이 거의 남지 않음 (99%)", "해결: /data 저장 공간 96% 사용"])

    def test_both_end_together_also_when_one_was_unsteady(self):
        self.run_for(600, bay("warn"))
        for state in ("failed", "warn", "failed"):
            self.run_for(600, bay(state))
        self.run_for(HOUR, bay("ok"))
        self.assertEqual([subject for subject in self.heard() if subject.startswith("해결")][-1:], ["해결: arr1 3번 디스크 고장"])
        self.assertNotIn("외 1건", " ".join(self.heard()))
        self.assertEqual(self.items(), {})

    def test_another_program_hears_the_end_of_each(self):
        self.run_for(600, data(91))
        self.run_for(600, data(99))
        self.run_for(HOUR, data(50))
        self.assertEqual(len(self.sent[-1][3]["problems"]) + len(self.sent[-2][3]["problems"]), 3)  # Mail 2, telephone 1.

    def test_rows_that_are_one_thing(self):
        def row(place, since, ended, kind="disk.failed"):
            return {"kind": kind, "place": place, "title": f"{place} {since}", "since": since, "ended": ended}

        rows = [row("a:3 weak", 0, 100), row("a:3", 50, 90), row("a:3 weak", 500, 600), row("a:3", 700, None), row("a:4", 60, 80), row("/d", 0, 40, "disk.full"), row("/d severe", 40, None, "disk.full"), row("/d files", 41, 50, "disk.full")]
        self.assertEqual([(one["title"], one["since"], one["ended"]) for one in alerts.as_one(rows)],
                         [("a:3 50", 0, 100), ("/d severe 40", 0, None), ("/d files 41", 41, 50), ("a:4 60", 60, 80), ("a:3 weak 500", 500, 600), ("a:3 700", 700, None)])
        self.assertEqual(alerts.as_one([]), [])


class WhoWasTold(Story):
    def test_the_phone_does_not_say_that_all_is_well(self):
        self.run_for(HOUR, nodes(n1="DOWN", n2="IDLE+DRAIN"))
        self.run_for(HOUR, nodes(n1="IDLE", n2="IDLE+DRAIN"))
        self.assertIn("급한 장애는 모두 끝났습니다. 다른 장애가 1건 있습니다.", self.last("telegram"))
        self.assertIn("아직 남은 장애가 1건 있습니다.", self.last())
        self.settings["enabled_events"] = ["node.down"]
        self.run_for(HOUR, nodes(n1="DOWN", n2="IDLE+DRAIN"))
        self.run_for(HOUR, nodes(n1="IDLE", n2="IDLE+DRAIN"))
        self.assertIn("아직 남은 장애가 1건 있습니다.", self.last())

    def test_kinds_that_are_off_are_not_called_well_either(self):
        self.settings["enabled_events"] = ["node.down"]
        self.run_for(HOUR, nodes(n1="DOWN", n2="IDLE+DRAIN"))
        self.run_for(HOUR, nodes(n1="IDLE", n2="IDLE+DRAIN"))
        self.assertIn("알려 드린 장애는 모두 끝났습니다. 다른 장애가 1건 있습니다.", self.last())

    def test_what_came_and_went_while_the_mail_was_away(self):
        self.away = {"mail"}
        self.run_for(HOUR, nodes(n1="DOWN"))
        self.start()  # Not even a restart loses it.
        self.run_for(HOUR, nodes(n1="IDLE"))
        self.assertEqual((self.heard(), self.heard("telegram")), ([], ["장애: n1 꺼짐", "해결: n1 꺼짐"]))
        self.away = set()
        self.run_for(HOUR, nodes(n1="IDLE"))
        self.assertEqual(self.heard(), ["해결: n1 꺼짐"])
        self.assertIn("Slurm 상태 DOWN", self.last())
        self.assertIn("그때 알림을 보내지 못해 이제 알려 드립니다.", self.last())
        self.assertEqual(self.items(), {})

    def test_after_a_day_it_is_no_news(self):
        self.away = {"mail", "telegram"}
        self.run_for(HOUR, nodes(n1="DOWN"))
        self.run_for(25 * HOUR, nodes(n1="IDLE"), every=300)
        self.away = set()
        self.run_for(HOUR, nodes(n1="IDLE"))
        self.assertEqual((self.heard(), self.items(), self.places()), ([], {}, [("n1", True)]))

    def test_nobody_hears_late_of_what_was_not_for_them(self):
        self.away = {"telegram"}
        self.settings["enabled_events"] = ["node.down", "disk.full"]
        self.run_for(HOUR, Findings([*nodes(n1="IDLE+DRAIN").bad, *data(91).bad]))
        self.away = set()
        self.run_for(HOUR, Findings(good={"node.drain:n1", "disk.full:/data"}))
        self.assertEqual(self.heard("telegram"), [])

    def test_days_later_it_is_another_problem(self):
        self.run_for(HOUR, nodes(n1="DOWN"))
        self.away = {"mail"}
        self.run_for(3 * DAY, nodes(n1="IDLE"), every=300)
        first = self.rows()
        self.run_for(30, nodes(n1="DOWN"))
        self.run_for(HOUR, nodes(n1="IDLE"))
        self.assertEqual((self.heard("telegram"), self.rows()), (["장애: n1 꺼짐", "해결: n1 꺼짐"], first))
        self.run_for(HOUR, nodes(n1="DOWN"))
        self.start()
        self.assertEqual(len(self.rows()), 2)
        self.away = set()
        self.run_for(HOUR, nodes(n1="DOWN"))
        self.assertEqual(self.heard(), ["장애: n1 꺼짐", "장애: n1 꺼짐", "해결: n1 꺼짐"])  # The end is the one of the first time.
        self.assertIn("아직 남은 장애가 1건", self.last())
        self.run_for(HOUR, nodes(n1="IDLE"))
        self.assertEqual((len(self.heard()), self.items()), (4, {}))

    def test_strange_words_in_the_file(self):
        self.away = {"mail"}
        self.run_for(HOUR, nodes(n1="DOWN"))
        saved = json.loads((self.folder / "alerts.json").read_text(encoding="utf-8"))
        for strange in ("x", 5, {"a": 1}, [None], [[]]):
            saved["problems"]["node.down:n1"].update(missed=strange, before=strange)
            (self.folder / "alerts.json").write_text(json.dumps(saved), encoding="utf-8")
            self.start()
            self.run_for(HOUR, nodes(n1="IDLE"))
            self.assertEqual(self.places()[-1:], [("n1", True)])

    def test_nobody_is_told_at_all(self):
        for settings in ({}, {"enabled_events": None, "urgent_only": None}, {**MAIL, "enabled_events": []}):
            self.settings = settings
            self.run_for(HOUR, nodes(n1="DOWN"))
            self.run_for(2 * HOUR, nodes(n1="IDLE"))
            self.assertEqual((self.sent, self.book.items), ([], {}))
        self.assertEqual(len(self.book.past), 3)

    def test_a_sign_does_not_lose_an_end_that_waits(self):
        self.run_for(HOUR, nodes(n1="DOWN"))
        self.away = {"mail"}
        self.run_for(3 * HOUR, nodes(n1="IDLE"))
        self.run_for(30, nodes(n1="DOWN"))
        self.start()
        self.away = set()
        self.run_for(HOUR, nodes(n1="IDLE"))
        self.assertEqual(self.heard(), ["장애: n1 꺼짐", "해결: n1 꺼짐"])

    def test_a_request_waits_for_the_mail_server(self):
        self.away = {"mail"}
        for name in ("one", "two"):
            self.watcher.tell_event("approval.request", f"승인 요청: {name}", "요청한 사람: alice", {"name": name}, self.settings, self.now)
        self.run_for(HOUR, Findings())
        self.start()
        self.away = set()
        self.watcher.tell_event("approval.request", "승인 요청: three", "", {}, self.settings, self.now)
        self.run_for(HOUR, Findings())
        self.assertEqual((self.heard(), self.heard("telegram")), (["승인 요청: one", "승인 요청: two", "승인 요청: three"], []))
        self.assertIn("이제 알려 드립니다. (20", self.last())
        self.assertEqual((self.watcher.late.items, json.loads((self.folder / "late-news.json").read_text(encoding="utf-8"))), ([], {"news": []}))

    def test_a_request_is_given_up_after_a_day_and_not_without_a_word(self):
        self.away = {"mail"}
        self.watcher.tell_event("approval.request", "승인 요청: one", "", {}, self.settings, self.now)
        with self.assertLogs(alerts.log) as told:
            self.run_for(25 * HOUR, Findings(), every=600)
        self.assertIn("승인 요청: one", " ".join(told.output))
        self.assertEqual(self.watcher.late.items, [])

    def test_a_file_that_somebody_wrote_into(self):
        good = {"event": "job.submit", "subject": "s", "text": "t", "payload": {}, "time": 1, "channels": ["mail"]}
        for news in ("x", None, [1, {}, {**good, "time": "1"}, {**good, "channels": "mail"}, good]):
            (self.folder / "late-news.json").write_text(json.dumps({"news": news}), encoding="utf-8")
            self.assertEqual(alerts.LateNews(self.folder / "late-news.json").items, [good] if isinstance(news, list) else [])


class WrongClock(Story):
    def test_a_clock_that_is_put_right(self):
        self.settings["alive_url"] = "https://alive.example.com/1"
        self.run_for(DAY, Findings(), every=600)
        right = self.now
        self.now += 9 * HOUR  # The server started again, with the time of its own zone.
        self.start()
        self.away = {"mail"}
        self.run_for(1080, nodes(n1="DOWN", n2="IDLE"))
        self.run_for(60, nodes(n1="DOWN", n2="DOWN"))
        self.now, self.away, self.beats = right + 1200, set(), []
        self.run_for(300, nodes(n1="DOWN", n2="DOWN"))
        self.assertEqual([subject for subject in self.heard() if "n" in subject], ["장애: n1 꺼짐 외 1건"])
        self.assertLess(self.beats[0] - right, 1200 + 120)
        self.run_for(HOUR, nodes(n1="IDLE", n2="IDLE"))
        ended = self.book.past[-2:]
        self.assertTrue(all(right <= row["since"] < row["ended"] <= self.now for row in ended), ended)
        self.assertEqual(self.items(), {})

    def test_the_file_is_from_the_future(self):
        self.now += 9 * HOUR
        self.run_for(HOUR, nodes(n1="DOWN"))
        self.now -= 9 * HOUR
        self.start()
        self.run_for(HOUR, nodes(n1="IDLE"))
        self.assertEqual(self.heard(), ["장애: n1 꺼짐", "해결: n1 꺼짐"])
        self.assertLessEqual(self.book.past[0]["ended"], self.now)


class TwoAtOnce(Story):
    def test_a_page_looks_while_the_watcher_writes(self):
        rack = [f"n{number}" for number in range(40)]
        bad, good, wrong, stop = nodes(**dict.fromkeys(rack, "DOWN")), nodes(**dict.fromkeys(rack, "IDLE")), [], threading.Event()

        def page():
            while not stop.is_set():
                try:
                    self.book.now(), self.book.open_problems(), self.rows(), self.book.known({"node.down"})
                except Exception as exc:  # noqa: BLE001 - whatever it is, the page would be empty.
                    wrong.append(repr(exc))

        readers = [threading.Thread(target=page) for _ in range(3)]
        [reader.start() for reader in readers]
        until = time.monotonic() + 1.5
        while time.monotonic() < until:
            self.now += 30
            self.book.update(bad, self.now)
            self.now += 30
            self.book.update(good, self.now)
        stop.set()
        [reader.join() for reader in readers]
        self.assertEqual(wrong, [])


class OutOfReach(WithMailServer):
    def test_one_try_is_enough_when_the_mail_server_is_away(self):
        watcher = alerts.Watcher(self.folder, [], lambda: self.server.settings(), lambda: alerts.Writer("Demo"))
        for job in range(5):
            watcher.jobs.add(str(job), "train", "alice", f"user{job}@example.com")
            watcher.jobs.items[str(job)].update(ended=1000.0, lost=True)
        tries = []

        def away(_settings, to, *_, **_more):
            tries.append(to)
            raise messages.NoWay("no answer")

        with mock.patch.object(messages, "send_mail", away):
            for now in range(1000, 1000 + HOUR, 30):
                watcher.tell_jobs(now)
        self.assertEqual(len(tries), 6)  # One for all, and always longer waits.
        self.server.refuse = {"user0@example.com"}
        for now in range(10000, 10090, 30):
            watcher.tell_jobs(now)
        self.assertEqual(sorted(to[0] for to, _ in self.server.mails), [f"user{job}@example.com" for job in range(1, 5)])  # One address that is refused holds up nobody.

    def test_what_is_the_same_for_everybody(self):
        def reason(**more):
            with self.assertRaises(messages.SendError) as caught:
                messages.send_mail(self.server.settings(**more), ["a@example.com"], "s", "t")
            return type(caught.exception)

        self.server.refuse = {"a@example.com"}
        self.assertEqual((reason(), reason(smtp_host="no-such-host.invalid"), reason(smtp_tls=True)), (messages.SendError, messages.NoWay, messages.NoWay))
        self.server.login = True
        self.assertEqual(reason(smtp_username="me", smtp_password="x"), messages.NoSignIn)
        with mock.patch.object(messages.smtplib.SMTP, "send_message", side_effect=messages.smtplib.SMTPSenderRefused(553, b"no", "d-aquila@example.com")):
            self.assertEqual(reason(), messages.NoSender)
        self.assertTrue(issubclass(messages.NoSignIn, messages.NoWay) and issubclass(messages.NoSender, messages.NoWay))

    def test_an_address_that_leads_elsewhere(self):
        web = WebServer()
        self.addCleanup(web.stop)
        for code in (301, 302, 303, 307, 308):
            with mock.patch.object(WebServer.Handler, "end_headers", lambda handler: (handler.send_header("Location", "https://new.example.com/secret?key=1"), handler.wfile.write(b"".join(handler._headers_buffer) + b"\r\n"), handler._headers_buffer.clear())[0]):
                web.answers["old"] = (code, {})
                with self.assertRaises(messages.SendError) as caught:
                    messages.post(f"{web.url}/old", {"a": 1})
            self.assertIn("넘어갑니다: https://new.example.com.", str(caught.exception))
            self.assertNotIn("secret", str(caught.exception))
            self.assertNotRegex(language.say(str(caught.exception), "en"), "[가-힣]")
        self.assertEqual({path for path, _ in web.heard}, {"/old"})


class AboutTheOthers(unittest.TestCase):
    """A center that tells the problems of a cluster, which has many."""

    def summary(self, rows):
        with mock.patch.object(d_aquila, "own_troubles", return_value=rows), mock.patch.object(d_aquila, "MEASURED", mock.Mock(take=lambda wait: {})):
            return clusters.checked(json.loads(clusters.in_bytes({**d_aquila.cluster_summary(), "form": 1})))

    @staticmethod
    def row(kind, place, since, detail=""):
        return {"kind": kind, "place": place, "title": f"{place} 꺼짐", "detail": detail, "since": since, "ended": None}

    def test_what_is_urgent_and_new_is_sent_first(self):
        old = [self.row("node.drain", f"n{number}", 1000 + number) for number in range(120)]
        found = self.summary([*old, self.row("slurm.down", "slurm", 5000)])
        self.assertEqual((len(found["problems"]), found["problems"][0]["key"], found["problems"][1]["key"], len(found["more"]), found["problems_all"]), (50, "slurm.down:slurm", "node.drain:n119", 71, 121))
        self.assertEqual(clusters.state_of(clusters.card(found, 9000), 9000, 0), "trouble")

    def test_whether_somebody_looks_after_it_but_not_who(self):
        """A center that does not know it must not say that nobody took it."""
        with mock.patch.object(d_aquila.WATCHER.problems, "cared", return_value={"node.drain:n1"}):
            found = self.summary([self.row("node.drain", "n1", 1000), self.row("node.drain", "n2", 1000)])
        self.assertEqual({row["key"]: row["cared"] for row in found["problems"]}, {"node.drain:n1": True, "node.drain:n2": False})
        shown = clusters.card(found, 9000)
        self.assertNotIn("cared", json.dumps(clusters.each_once(shown)))
        for quiet, more, says in ((0.0, {}, {True, False}), (400.0, {}, {None}), (0.0, {"cared": "no"}, {None})):
            rows = clusters.checked({"problems": [{**row, **more} for row in found["problems"]]})["problems"]
            cluster = {"id": "one", "name": "B", "tell": True, "heard": 1.0, "quiet": quiet, "problems": rows, "problems_all": 2, "more": []}
            known = {f"cluster.problem:one:node.drain:{name}": True for name in ("n1", "n2")}
            judged = alerts.judge_clusters([cluster], known, str, clusters.OLD)
            self.assertEqual({problem.cared for problem in judged.bad if problem.kind == "cluster.problem"}, says)

    def test_the_end_is_known_also_when_not_all_have_room(self):
        old = [self.row("node.drain", f"n{number}", 1000 + number) for number in range(60)]
        found = self.summary(old)
        known = {f"cluster.problem:one:node.drain:n{number}": True for number in range(70)}
        rows = [{"id": "one", "name": "B", "tell": True, "heard": 1.0, "quiet": 0.0, "problems": found["problems"], "problems_all": found["problems_all"], "more": found["more"]}]
        over = {f"cluster.problem:one:node.drain:n{number}" for number in range(60, 70)}
        self.assertEqual(alerts.judge_clusters(rows, known, str, 180).good, {"cluster.silent:one"} | over)
        rows[0]["tell"] = False  # Switched off here: that says nothing about the node.
        found_now = alerts.judge_clusters(rows, known, str, 180)
        self.assertEqual((found_now.good, found_now.gone), ({"cluster.silent:one"}, known.keys()))
        rows[0]["tell"] = True
        rows[0]["more"] = None  # An older version does not name them.
        self.assertEqual(alerts.judge_clusters(rows, known, str, 180).good, {"cluster.silent:one"})

    def test_too_much_for_one_message(self):
        found = self.summary([self.row("node.down", f"{number}{'x' * 100}", number, "가" * 300) for number in range(400)])
        self.assertEqual((len(found["problems"]) + len(found["more"]), found["problems_all"]), (400, 400))
        found = self.summary([self.row("node.down", f"{number}{'x' * 180}", number, "가" * 300) for number in range(900)])
        self.assertTrue(len(found["problems"]) > 10 and "more" not in found)  # Then no end can be told, and none is.
        for strange in ("x", [1], [""], ["a"] * 5000):
            self.assertNotIn("more", clusters.checked({"form": 1, "problems": [], "more": strange}))
        self.assertNotIn("more", clusters.checked({"form": 1, "problems": 5, "more": []}))

    def test_one_disk_counts_once(self):
        found = self.summary([self.row("disk.failed", "a:3 weak", 1), self.row("disk.failed", "a:3", 5), self.row("disk.full", "/d", 6)])
        self.assertEqual((len(found["problems"]), found["problems_all"]), (3, 2))
        self.assertEqual([problem["key"] for problem in clusters.each_once(clusters.card(found, 10))["problems"]], ["disk.failed:a:3", "disk.full:/d"])


class TakenOut(unittest.TestCase):
    """A storage array, an account of a board or a server that somebody took out of the settings."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.watcher = alerts.Watcher(Path(folder.name), [], dict, lambda: alerts.Writer("Demo"))
        self.state, self.silent = {"state": "ok"}, set()
        asked = mock.Mock(last=self.state)
        sources = {name: mock.Mock(never_answered=lambda: self.silent) for name in ("ARRAYS", "BOARD_DISKS")}
        for name, value in {"WATCHER": self.watcher, "ASKED_ARRAYS": asked, "ASKED_BOARDS": asked, "ASKED_PARTS": asked, "DISKS": mock.Mock(last=[1]), **sources}.items():
            patch = mock.patch.object(d_aquila, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def open(self, *keys):
        self.watcher.problems.items.update({key: {"kind": key.split(":")[0], "opened": 1.0, "told": [], "since": 0.0, "seen": 0.0, "title": key, "detail": ""} for key in keys})

    def test_disks(self):
        here, sold, bay_gone = "disk.failed:arr1/0:3", "disk.failed:arr2/0:3 weak", "disk.failed:arr1/0:9"
        worn, worn_sold, worn_gone = (f"disk.failed:{place} worn weak" for place in ("arr1/0:3", "arr2/0:3", "arr1/0:9"))
        self.open(here, sold, bay_gone, worn, worn_sold, worn_gone)
        boxes = [{"id": "arr1/0", "slots": [{"slot": 3}]}]
        self.assertEqual(d_aquila.disks_that_left(boxes), {sold, bay_gone, worn_sold, worn_gone})
        self.silent = {"arr2"}
        self.assertEqual(d_aquila.disks_that_left(boxes), {bay_gone, worn_gone})
        self.state["state"] = "open"
        self.assertEqual(d_aquila.disks_that_left(boxes), set())

    def test_whole_boxes_and_pools(self):
        """What fell in a box all at once, and the pools of a server that miss a disk whose bay nobody knows."""
        box_here, box_sold, pool_here, pool_left = "disk.failed:arr1/0:together", "disk.failed:arr2/0:together weak", "disk.failed:n1:md0 pool", "disk.failed:n2:zfs tank pool"
        self.open(box_here, box_sold, pool_here, pool_left)
        boxes = [{"id": "arr1/0", "slots": [{"slot": 3}]}]
        self.assertEqual(d_aquila.disks_that_left(boxes, {"n1"}), {box_sold, pool_left})
        self.open("target.down:prometheus")  # Then nobody can say whether that server is still there.
        self.assertEqual(d_aquila.disks_that_left(boxes, {"n1"}), {box_sold})

    def test_the_checks_of_pools(self):
        """A pool that somebody destroyed. One of a server that is silent, or that cannot ask zpool, stays as it was."""
        here, left, silent, unsure, sold = (f"disk.failed:{server}:{pool} damaged" for server, pool in (("n1", "zfs tank"), ("n1", "zfs old"), ("n2", "zfs tank"), ("n3", "zfs tank"), ("n4", "zfs tank")))
        self.open(here, left, silent, unsure, sold, "disk.failed:n1:md md0 mended weak")
        checks = {"n1": {"fresh": True, "pools": [{"pool": "zfs tank"}], "unsure": []}, "n2": {"fresh": False, "pools": [], "unsure": []}, "n3": {"fresh": True, "pools": [], "unsure": ["zfs"]}}
        self.assertEqual(d_aquila.disks_that_left([], set(checks), checks), {left, sold, "disk.failed:n1:md md0 mended weak"})
        self.open("target.down:prometheus")
        self.assertEqual(d_aquila.disks_that_left([], set(checks), checks), set())

    def test_parts(self):
        fan, server, account = "part.failed:n1:fan:Fan 9 weak", "part.failed:n2:fan:Fan 1", "part.failed:n3:fan:Fan 1"
        self.open(fan, server, account, "part.failed:n1:fan:Fan 1", "part.failed:n4:fan:Fan 1")
        fans = {"fan": [{"name": "Fan 1"}]}
        rows = [{"name": "n1", "parts": fans, "old": False, "source": "bmc", "reach": "ok"}, {"name": "n3", "parts": fans, "old": True, "source": "bmc", "reach": "none"}, {"name": "n4", "parts": {}, "old": False, "source": "", "reach": "none"}]
        self.assertEqual(d_aquila.parts_that_left(rows), {fan, server, account})
        self.assertEqual(d_aquila.parts_that_left([]), set())
        self.open("slurm.down:slurm")
        self.assertEqual(d_aquila.parts_that_left(rows), set())

    def test_it_has_to_be_missing_for_a_while(self):
        left = alerts.Vanished()
        self.assertEqual([left.gone(missing, now) for missing, now in (({"a", "b"}, 0), ({"a"}, 1800), ({"a", "b"}, 3600), ({"a", "b"}, 5400), ({"a", "b"}, 7200))], [set(), set(), {"a"}, {"a"}, {"a", "b"}])


class OwnFiles(unittest.TestCase):
    def test_what_waits_is_written_when_there_is_room_again(self):
        with tempfile.TemporaryDirectory() as folder:
            lines, path = own_files.Lines(), Path(folder) / "audit.log"
            with mock.patch.object(own_files, "keep_private", side_effect=OSError(28, "No space left on device")), self.assertLogs(own_files.log):
                lines.add(path, "one")
                lines.again(path)
            self.assertTrue(lines.trouble)
            lines.again(path)
            self.assertEqual((lines.trouble, path.read_text(encoding="utf-8")), ("", "one\n"))


class WaysOnThePage(unittest.TestCase):
    def ways(self, **more):
        with mock.patch.object(d_aquila, "RUNTIME_CONFIG", {"alert_channels": {**MAIL, **PHONE, **more}}), mock.patch.object(d_aquila, "alert_events", return_value=alerts.EVENTS):
            return d_aquila.ways_in_use(), d_aquila.alarms_in_use()

    def test_what_each_is_used_for(self):
        self.assertEqual(self.ways(), ({"mail": "all", "telegram": "urgent"}, ["mail", "telegram"]))
        self.assertEqual(self.ways(enabled_events=["approval.request"]), ({"mail": "events", "telegram": ""}, []))
        self.assertEqual(self.ways(enabled_events=[]), ({"mail": "", "telegram": ""}, []))


class Words(unittest.TestCase):
    def test_every_sentence_exists_in_english(self):
        writer = alerts.Writer("Demo")
        writer.language = "en"
        item = {"title": "n1 꺼짐", "detail": "Slurm 상태 DOWN", "since": 0, "ended": HOUR}
        several = [item, {**item, "late": True, "now": "/data 저장 공간 96% 사용"}, {**item, "how": "gone"}, {**item, "how": "unknown"}]
        for text in (*writer.ended(several, 1), *writer.ended(several[2:3], 0, more=2, only_urgent=True), *writer.ended([item], 0, more=1)):
            self.assertNotRegex(text, "[가-힣]")


if __name__ == "__main__":
    unittest.main()
