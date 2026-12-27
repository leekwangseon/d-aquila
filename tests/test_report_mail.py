"""Checks of the mails with the reports: when they are due, that none goes out twice, and that old settings go on working."""

from __future__ import annotations

import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

from backend import d_aquila, inventory, language, ledger, messages, own_files, report_mail


SEOUL = timezone(timedelta(hours=9))
BERLIN = ZoneInfo("Europe/Berlin")


def row(when, hour=8, to=("a@example.com",)):
    return {"when": when, "hour": hour, "to": list(to)}


class Case(unittest.TestCase):
    zone = SEOUL

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.book = ledger.Ledger(Path(folder.name) / "ledger.sqlite3", self.zone)
        self.addCleanup(self.book.close)
        self.plan, self.sent, self.fails = {"whole": row("month")}, [], False
        self.mails = self.new()

    def new(self, send=None):
        return report_mail.Mails(self.book, lambda: self.plan, send or self.send)

    def send(self, kind, when, begin, end, to):
        if self.fails:
            raise RuntimeError("no mail server")
        self.sent.append((kind, begin.isoformat(), end.isoformat()))

    def when(self, day, hour=8, minute=0, month=12, year=2026):
        return datetime(year, month, day, hour, minute, tzinfo=self.zone).timestamp()

    def at(self, day, hour=8, minute=0, month=12, year=2026):
        self.mails.step(self.when(day, hour, minute, month, year))
        return self.sent

    def minutes(self, begin, count):
        for minute in range(count):
            self.mails.step(begin + 60 * minute)
        return self.sent


class MonthTests(Case):
    """What the monthly report promised before there were other kinds."""

    def test_once_on_the_first_at_eight(self):
        self.assertEqual(self.at(1, 7), [])
        self.assertEqual(self.at(1, 8), [("whole", "2026-11-01", "2026-11-30")])
        self.at(1, 9)
        self.assertEqual(len(self.at(2, 8)), 1)

    def test_a_little_late_but_not_in_the_middle_of_the_month(self):
        self.assertEqual(self.at(6, 9), [])
        self.assertEqual(self.at(5, 0), [])
        self.assertEqual(len(self.at(4, 23, 59)), 1)

    def test_off(self):
        self.plan = {}
        self.assertEqual(self.at(1, 9), [])

    def test_switched_on_in_the_middle_waits_for_the_next(self):
        self.mails.changed({}, self.when(2, 9))
        self.assertEqual(self.at(2, 10), [])
        self.assertEqual(self.at(1, 9, month=1, year=2027), [("whole", "2026-12-01", "2026-12-31")])

    def test_switched_on_before_its_hour_goes_out_today(self):
        self.mails.changed({}, self.when(1, 7))
        self.assertEqual(len(self.at(1, 8)), 1)

    def test_it_is_tried_again(self):
        self.fails = True
        self.at(1, 8)
        self.assertEqual((self.book.fact("report_mail")["ok"], self.book.fact("report_mail")["why"]), (False, "no mail server"))
        self.fails = False
        self.assertEqual(len(self.at(1, 12)), 1)
        self.assertTrue(self.book.fact("report_mail")["ok"])

    def test_it_is_tried_again_when_the_clock_was_days_ahead(self):
        """A server that starts in the morning with the wrong date, before the mail server is there."""
        self.fails = True
        self.minutes(self.when(3, 9), 5)
        self.fails = False
        self.assertEqual(len(self.minutes(self.when(1, 9), 5)), 1)

    def test_on_a_full_disk_it_does_not_go_out_again_and_again(self):
        with mock.patch.object(self.book, "write", return_value=None):
            self.assertEqual(self.minutes(self.when(1), 180), [])
            self.assertIn("기록을 남기지 못해", self.mails.outcome("whole")["why"])
        self.assertEqual(len(self.minutes(self.when(1, 12), 60)), 1)
        self.assertTrue(self.mails.outcome("whole")["ok"])

    def test_a_disk_that_fills_up_while_it_is_sent(self):
        real, self.mails.send = self.book.write, lambda *_: (self.sent.append(1), setattr(self.book, "write", lambda _: None))
        self.assertEqual(len(self.minutes(self.when(1), 180)), 1)
        self.book.write = real

    def test_a_program_that_dies_while_it_makes_the_report_does_not_try_forever(self):
        class Died(BaseException):
            pass

        def send(*_):
            self.sent.append(1)
            raise Died

        for hour in range(9, 21):
            self.mails = self.new(send)  # The container starts it again.
            try:
                self.at(1, hour)
            except Died:
                pass
        outcome = self.mails.outcome("whole")
        self.assertEqual((len(self.sent), outcome["ok"], outcome["time"] - outcome["since"]), (3, False, 8 * 3600))

    def test_since_when_it_goes_wrong(self):
        self.fails = True
        self.assertIsNone(self.mails.outcome("whole"))
        for day, hour in ((1, 8), (1, 20), (2, 20)):
            self.at(day, hour)
        again = self.new()  # After a restart it is still known.
        self.assertEqual((self.mails.outcome("whole")["since"], again.outcome("whole")["since"]), (self.when(1), self.when(1)))
        again.works_again(self.when(4))
        self.assertTrue(again.outcome("whole")["ok"])

    def test_nobody_hears_of_a_mail_that_is_switched_off(self):
        self.fails = True
        self.at(1, 8)
        self.plan = {}
        self.assertIsNone(self.mails.outcome("whole"))
        self.plan = {"whole": row("month")}
        self.mails.changed({}, self.when(2, 9))
        self.assertIsNone(self.mails.outcome("whole"))

    def test_some_addresses_were_refused(self):
        """The others have the mail. Once more would be twice for them."""
        def send(*_):
            self.sent.append(1)
            raise messages.PartlySent("b@example.com")

        self.mails = self.new(send)
        self.assertEqual(len(self.minutes(self.when(1), 180)), 1)
        self.assertEqual((self.mails.outcome("whole")["ok"], self.mails.outcome("whole")["why"]), (True, "b@example.com"))


class DayAndWeekTests(Case):
    def test_every_day_once(self):
        self.plan = {"check": row("day")}
        self.assertEqual(len(self.minutes(self.when(1, 0), 3 * 1440)), 3)

    def test_a_server_that_was_off_at_eight(self):
        self.plan = {"check": row("day")}
        self.assertEqual(len(self.at(1, 13)), 1)
        self.assertEqual(len(self.at(2, 21)), 1)  # So late the next one is closer.
        self.assertEqual(len(self.at(3, 8)), 2)

    def test_the_hour_is_changed_at_one_minute_to_eight(self):
        self.plan = {"check": row("day", 8)}
        self.at(1, 7, 59)
        before, self.plan = self.plan, {"check": row("day", 9)}
        self.mails.changed(before, self.when(1, 7, 59))
        self.assertEqual(self.at(1, 8), [])
        self.assertEqual(len(self.at(1, 9)), 1)
        # And back to an earlier one, after it went out: not a second time.
        before, self.plan = self.plan, {"check": row("day", 7)}
        self.mails.changed(before, self.when(1, 9, 1))
        self.assertEqual(len(self.minutes(self.when(1, 9, 1), 600)), 1)
        # To an earlier one before it went out: today's is not lost.
        before, self.plan = self.plan, {"check": row("day", 6)}
        self.mails.changed(before, self.when(2, 6, 30))
        self.assertEqual(len(self.minutes(self.when(2, 6, 30), 60)), 2)

    def test_the_week(self):
        self.plan = {"usage": row("week")}
        self.assertEqual(self.at(6, 23), [])  # A Sunday, long after the Monday before it.
        self.assertEqual(self.at(7, 8), [("usage", "2026-11-30", "2026-12-06")])
        self.assertEqual(len(self.at(8, 9)), 1)

    def test_the_first_of_the_month_is_a_monday_and_all_are_due_in_the_same_minute(self):
        self.plan = {"check": row("day"), "whole": row("month"), "usage": row("week"), "devices": row("month")}
        self.at(1, 8, month=2, year=2027)
        self.assertEqual(self.sent, [("check", "2027-01-31", "2027-01-31"), ("devices", "2027-01-01", "2027-01-31"), ("usage", "2027-01-25", "2027-01-31"), ("whole", "2027-01-01", "2027-01-31")])
        self.assertEqual(len(self.minutes(self.when(1, 8, 1, month=2, year=2027), 60)), 4)

    def test_one_that_fails_does_not_hold_up_the_others(self):
        self.plan = {"check": row("day"), "whole": row("month")}

        def send(kind, *more):
            if kind == "check":
                raise RuntimeError("no")
            self.send(kind, *more)

        self.mails = self.new(send)
        self.at(1, 8)
        self.assertEqual([kind for kind, *_ in self.sent], ["whole"])
        self.assertEqual((self.mails.outcome("check")["ok"], self.mails.outcome("whole")["ok"], self.mails.worst()["ok"]), (False, True, False))

    def test_another_rhythm_waits_for_its_own_next_turn(self):
        self.plan = {"check": row("day")}
        self.at(2, 8)
        before, self.plan = self.plan, {"check": row("week")}
        self.mails.changed(before, self.when(2, 9))
        self.assertEqual(len(self.minutes(self.when(2, 9), 1440)), 1)
        self.assertEqual(len(self.at(7, 8)), 2)

    def test_the_first_look_comes_first(self):
        self.plan, knows = {"check": row("day")}, []
        self.mails.ready = lambda kind: bool(knows)
        self.assertEqual(self.at(1, 8), [])
        knows.append(1)
        self.assertEqual(len(self.at(1, 8, 2)), 1)


class UntilTests(Case):
    def test_when_the_last_one_went_out(self):
        """The inspection goes on from there, see d_aquila.send_report. One that never got out must not leave a hole."""
        self.plan = {"check": row("day")}
        self.at(10)
        self.fails = True
        self.minutes(self.when(11), 3)
        self.assertEqual(self.book.fact("report_until:check"), self.when(10))
        self.fails, self.plan = False, {"check": row("week")}
        self.mails.changed({"check": row("day")}, self.when(11, 9))
        self.assertEqual(self.book.fact("report_until:check"), self.when(10))
        self.mails.changed({}, self.when(11, 10))  # It was switched off in the meantime.
        self.assertIsNone(self.book.fact("report_until:check"))


class LastDayTests(unittest.TestCase):
    """The jobs of a day are counted two hours after it. A report that is due at midnight must not go out without them."""

    def ready(self, kind, hour, filled=(), accounting=None):
        book = mock.Mock(zone=None, fact=lambda name: accounting, filled=lambda name: dict.fromkeys(filled, True))
        clock = mock.Mock(wraps=datetime, now=lambda zone=None: datetime(2026, 12, 28, hour, 1))
        with mock.patch.multiple(d_aquila, LEDGER=book, datetime=clock, server_day=lambda: date(2026, 12, 28)):
            return d_aquila.ready_to_send(kind)

    def test_it_waits_for_the_jobs_of_the_last_day(self):
        fine = {"ok": True, "why": ""}
        for kind in ("usage", "whole"):
            self.assertFalse(self.ready(kind, 0, ["2026-12-26"], fine))
            self.assertTrue(self.ready(kind, 2, ["2026-12-26", "2026-12-27"], fine))
            self.assertTrue(self.ready(kind, 3, ["2026-12-26"], fine), "not for ever")
            self.assertTrue(self.ready(kind, 0, [], {"ok": False, "why": "no accounting"}), "nobody counts jobs here")
        self.assertTrue(self.ready("devices", 0, [], fine))


class WrongClockTests(Case):
    def test_none_goes_out_while_the_clock_is_known_to_be_behind(self):
        """After a power failure, with an empty battery of the clock, it can be last year for some minutes. The mail of that day went out long ago, and after it the one of today would go out once more."""
        self.plan, self.mails.ready = {"check": row("day")}, d_aquila.ready_to_send
        self.book.remember("report_sent:check", "2026-12-27")
        with mock.patch.dict(d_aquila.LOOKED, at=1.0):
            with mock.patch.object(d_aquila.WATCHER, "behind", 1e7):
                self.at(15, 14, month=7, year=2025)
            self.assertEqual(self.at(27, 14), [])
            self.assertEqual(self.at(28), [("check", "2026-12-27", "2026-12-27")])


class SummerTimeTests(Case):
    zone = BERLIN

    def test_by_the_clock_on_the_wall(self):
        """2027-03-28: 02:00 to 03:00 does not exist. 2027-10-31: it comes twice."""
        for hour in (2, 8):
            self.plan = {"check": row("day", hour)}
            for month, day in ((3, 28), (10, 31)):
                self.mails, self.sent = self.new(), []
                begin = datetime(2027, month, day - 1, 12, tzinfo=BERLIN).timestamp()
                self.mails.sent["check"] = f"2027-{month:02}-{day - 1:02}"
                times = []
                self.mails.send = lambda *_: times.append(now)
                for minute in range(24 * 60):
                    now = begin + 60 * minute
                    self.mails.step(now)
                self.assertEqual(len(times), 1, (hour, month))
                local = datetime.fromtimestamp(times[0], BERLIN)
                self.assertEqual((local.day, local.hour, local.minute), (day, 3 if (hour, month) == (2, 3) else hour, 0))


class SettingsTests(unittest.TestCase):
    def test_settings_of_the_old_form(self):
        old = {"monthly": True, "recipients": ["a@example.com"]}
        self.assertEqual(report_mail.wanted(old), {"whole": {"when": "month", "hour": 8, "to": ["a@example.com"]}})
        self.assertEqual(report_mail.wanted({**old, "monthly": False}), {})
        self.assertEqual(report_mail.wanted({**old, "recipients": []}), {})

    def test_the_way_back_and_forth(self):
        """An older version reads `monthly`, and when it saves its form, it drops the table. Then its switch counts."""
        new = d_aquila.read_report_form(d_aquila.ReportSettingsRequest(recipients=["a@example.com"], mails={"whole": {"when": "month", "hour": 6}, "check": {"when": "day"}}))
        self.assertTrue(new["monthly"])
        old = {key: value for key, value in new.items() if key != "mails"} | {"monthly": False}
        self.assertEqual(report_mail.wanted(old), {})

    def test_nonsense_that_somebody_wrote_by_hand(self):
        for mails in ([], "x", {"check": 3}, {"check": {"when": "hourly", "hour": "8", "to": "a"}}, {"check": {"when": ["day"], "hour": 99}}, {"check": {"when": "day", "hour": True, "to": [1, None]}}):
            table = report_mail.table({"mails": mails, "recipients": None})
            self.assertEqual((table["check"]["hour"], table["check"]["to"], report_mail.wanted({"mails": mails, "recipients": 7})), (8, [], {}))

    def test_a_list_of_its_own(self):
        settings = {"recipients": ["all@example.com"], "mails": {"check": {"when": "day", "to": ["own@example.com"]}, "whole": {"when": "week"}}}
        self.assertEqual({kind: one["to"] for kind, one in report_mail.wanted(settings).items()}, {"check": ["own@example.com"], "whole": ["all@example.com"]})

    def test_the_alarm_after_a_day(self):
        found = own_files.judge_own("", {}, {"ok": False, "why": "no", "since": 1000, "time": 90000}, 100000, str)
        self.assertEqual([problem.key for problem in found.bad], ["aquila.trouble:report weak"])


class ShortTexts(unittest.TestCase):
    def test_equipment_whose_size_nobody_knows(self):
        row = {"kind": "slurm", "label": "n1", "vendor": "", "model": "", "virtual": False, "cores": 8, "memory_gb": 16, "gpus": 0, "gpu_model": "", "until": ""}
        equipment = inventory.with_sums({"servers": [row, {**row, "label": "n2", "cores": 0, "memory_gb": 0}], "others": [], "ending": [{"label": f"n{number}", "until": "2026-01-01", "days": -3} for number in (1, 2)], "sums": {"servers": 2, "cores": 8, "memory_gb": 16, "gpus": 0}}, None)
        _, text = report_mail.short_devices({"range": {"end": "2026-12-25"}, "equipment": equipment, "devices": {"rows": []}, "storage": {"hidden": []}}, "Demo", "ko")
        self.assertIn("서버 1대는 CPU와 메모리를 알 수 없어서", text)
        self.assertIn("- 2026-01-01: n1, n2", text)
        self.assertNotIn("GPU", text)

    def test_a_long_list_of_equipment_in_english(self):
        row = {"kind": "slurm", "label": "n1", "vendor": "", "model": "", "virtual": False, "cores": 8, "memory_gb": 16, "gpus": 0, "gpu_model": "", "until": ""}
        ending = [{"label": f"n{number}", "until": "2026-01-01", "days": -3} for number in range(1, 9)]
        equipment = inventory.with_sums({"servers": [{**row, "label": f"n{number}", "model": f"M{number}"} for number in range(12)], "others": [], "ending": ending, "sums": {"servers": 12, "cores": 96, "memory_gb": 192, "gpus": 0}}, None)
        subject, text = report_mail.short_devices({"range": {"end": "2026-12-25"}, "equipment": equipment, "devices": {"rows": []}, "storage": {"hidden": []}}, "Demo", "en")
        self.assertIsNone(language.KOREAN.search(subject + text), text)
        self.assertIn("- Servers: 12", text)
        self.assertIn("- 2026-01-01: n1, n2, n3, n4, n5, n6 and 2 more", text)

    def test_usage_says_that_a_day_is_missing(self):
        jobs = {"number": 5, "cpu_hours": 9.0, "gpu_hours": 0, "users": [], "days": []}
        made = {"range": {"begin": "2026-11-23", "end": "2026-11-29"}, "use": {"cpu": 5.0, "memory": None, "gpu": None}, "jobs": jobs, "storage": {"places": []}, "missing": []}
        self.assertNotIn("기록이 있습니다", report_mail.short_usage(made, "Demo", "ko")[1])
        made["missing"] = [{"chapter": "jobs", "code": "some-days", "known": 6, "of": 7}, {"chapter": "use", "code": "no-gpus"}]
        self.assertIn("7일 가운데 6일의 작업만 기록이 있습니다.", report_mail.short_usage(made, "Demo", "ko")[1])
        self.assertIn("The jobs of only 6 of 7 days are on record.", report_mail.short_usage(made, "Demo", "en")[1])

    def test_usage_without_slurm_says_what_is_missing(self):
        made = {"range": {"begin": "2026-11-01", "end": "2026-11-30"}, "use": {"cpu": None, "memory": None, "gpu": None}, "jobs": None, "storage": {"places": []}}
        for reader in ("ko", "en"):
            subject, text = report_mail.short_usage(made, "Demo", reader)
            self.assertIn("Slurm", text)
            self.assertNotIn("0", text.replace("2026-11-01", "").replace("2026-11-30", ""))
            self.assertEqual(bool(language.KOREAN.search(subject + text)), reader == "ko")


if __name__ == "__main__":
    unittest.main()
