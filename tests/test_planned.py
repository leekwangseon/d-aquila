"""Checks of planned work: when a plan goes on, which pause it makes, and what is told after its end. The clock is set by hand."""

import json
import math
import shutil
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

from backend import alerts, care, ledger, planned, report
from backend.alerts import Problem
from tests import test_mode, test_troubles_page
from tests.test_care import DAY, HOUR, SEOUL, CareCase, at, disk, node


BERLIN = ZoneInfo("Europe/Berlin")
WAIT = planned.WAIT


def plan(begin="2026-03-02T02:00", end="2026-03-02T04:00", **more):
    return {"id": "p1", "name": "펌웨어", "servers": ["n1"], "repeat": "", "days": [], "nth": 0, "begin": begin, "end": end, "last": "2027-03-01", "by": "alice", "over": {}, **more}


def times(row, begin, end, zone=SEOUL):
    return [(datetime.fromtimestamp(one.begin, zone).strftime("%m-%d %H:%M"), datetime.fromtimestamp(one.end, zone).strftime("%m-%d %H:%M")) for one in planned.times(row, begin, end, zone)]


class TimeTests(unittest.TestCase):
    def test_once(self):
        self.assertEqual(times(plan(), at(1, 0), at(30, 0)), [("03-02 02:00", "03-02 04:00")])
        self.assertEqual(times(plan(end="2026-03-05T04:00"), at(5, 1), at(6, 0)), [("03-02 02:00", "03-05 04:00")])  # It began days ago and still goes on.
        self.assertEqual(times(plan(), at(2, 4), at(6, 0)), [])

    def test_every_week_over_midnight(self):
        row = plan("2026-03-02T23:00", "2026-03-03T05:00", repeat="week", days=[0, 3])  # Mondays and Thursdays.
        self.assertEqual(times(row, at(1, 0), at(12, 0)), [("03-02 23:00", "03-03 05:00"), ("03-05 23:00", "03-06 05:00"), ("03-09 23:00", "03-10 05:00")])
        self.assertEqual(times(row, at(3, 4), at(3, 6)), [("03-02 23:00", "03-03 05:00")])
        self.assertEqual(times({**row, "last": "2026-03-05"}, at(4, 0), at(31, 0)), [("03-05 23:00", "03-06 05:00")])

    def test_every_month_on_a_weekday(self):
        row = plan("2026-03-01T06:00", "2026-03-01T09:00", repeat="month", days=[6], nth=2)
        year = datetime(2026, 6, 1, tzinfo=SEOUL).timestamp()
        self.assertEqual([begin for begin, _ in times(row, at(1, 0), year)], ["03-08 06:00", "04-12 06:00", "05-10 06:00"])
        self.assertEqual([begin for begin, _ in times({**row, "nth": planned.LAST}, at(1, 0), year)], ["03-29 06:00", "04-26 06:00", "05-31 06:00"])

    def test_the_hours_of_a_night_in_which_the_clock_is_changed(self):
        """It begins and ends when the clock on the wall says so, and never before it has begun."""
        row = plan("2026-03-22T01:30", "2026-03-22T04:00", repeat="week", days=[6])
        begin, end = (datetime(2026, 3, day, tzinfo=BERLIN).timestamp() for day in (28, 31))
        [one] = planned.times(row, begin, end, BERLIN)
        self.assertEqual((one.end - one.begin, times(row, begin, end, BERLIN)), (1.5 * HOUR, [("03-29 01:30", "03-29 04:00")]))
        gone = plan("2026-03-29T02:10", "2026-03-29T02:50")  # An hour that does not exist.
        self.assertTrue(all(one.begin < one.end for one in planned.times(gone, begin, end, BERLIN)))

    def test_left_out_and_ended_early(self):
        row = plan("2026-03-02T02:00", "2026-03-02T04:00", repeat="week", days=[0], over={"2026-03-09T02:00": 0, "2026-03-02T02:00": at(2, 3)})
        self.assertEqual(times(row, at(1, 0), at(17, 0)), [("03-02 02:00", "03-02 03:00"), ("03-16 02:00", "03-16 04:00")])
        self.assertEqual(times({**row, "over": {"2026-03-02T02:00": at(3, 3)}}, at(1, 0), at(8, 0)), [("03-02 02:00", "03-02 04:00")])  # Never longer.

    def test_what_the_page_shows(self):
        weekly = plan("2026-03-02T02:00", "2026-03-02T04:00", id="p2", repeat="week", days=[0], last="2027-03-01", over={"2026-03-09T02:00": 0})
        done = plan("2026-02-01T02:00", "2026-02-01T04:00", id="p0")
        rows = planned.shown([done, weekly, plan("2026-03-03T01:00", "2026-03-03T02:00")], at(2, 3), SEOUL)
        self.assertEqual([(row["id"], bool(row["now"]), row["next"] and row["next"]["key"], row["left_out"] and row["left_out"]["key"]) for row in rows],
                         [("p2", True, "2026-03-16T02:00", "2026-03-09T02:00"), ("p1", False, "2026-03-03T01:00", None)])
        self.assertEqual(rows[0]["now"], {"key": "2026-03-02T02:00", "begin": at(2, 2), "end": at(2, 4), "until": at(2, 4) + WAIT})
        [row] = planned.shown([plan()], at(2, 4, 5), SEOUL)  # Over, and waiting for the servers to come up.
        self.assertEqual((row["now"]["end"], row["next"]), (at(2, 4), None))
        self.assertEqual(planned.shown([plan()], at(2, 4, 16), SEOUL), [])


class PauseTests(unittest.TestCase):
    def test_a_plan_makes_a_pause_as_long_as_it_says(self):
        row = plan(servers=["n1", "n2"])
        self.assertEqual([len(planned.pauses([row], now, SEOUL)) for now in (at(2, 2) - 1, at(2, 2), at(2, 4) + WAIT - 1, at(2, 4) + WAIT)], [0, 1, 1, 0])
        [pause] = planned.pauses([row], at(2, 3), SEOUL)
        self.assertEqual({key: pause[key] for key in ("server", "servers", "since", "until", "end", "by", "plan", "plan_id")},
                         {"server": "n1", "servers": ["n1", "n2"], "since": at(2, 2), "until": at(2, 4) + WAIT, "end": at(2, 4), "by": "alice", "plan": "펌웨어", "plan_id": "p1"})
        self.assertEqual(pause["id"], planned.pauses([row], at(2, 4), SEOUL)[0]["id"])
        self.assertEqual(planned.pauses([plan(servers=[])], at(2, 3), SEOUL)[0]["server"], "")

    def test_rows_that_somebody_wrote_into(self):
        """Nothing of it may stop the watching, and nothing may be silent that nobody asked for."""
        bad = [None, 5, {}, plan(servers=None), plan(servers=[""]), plan(servers=[5]), plan(begin="tomorrow"), plan(begin=5), plan(end="2026-03-02T01:00"), plan(end="2026-04-02T02:00"), plan(repeat="day"),
               plan(repeat="week", days=[]), plan(repeat="week", days=[9]), plan(repeat="week", days="0"), plan(repeat="month", days=[0], nth=6), plan(repeat="month", days=[0, 1], nth=1), plan(repeat="week", days=[0], end="2026-03-04T02:00"),
               plan(repeat="week", days=[0], last="soon"), plan(id=""), plan(name=None), plan(begin="2026-03-02T02:00+09:00")]
        self.assertEqual([row for row in bad if planned.checked([row])], [])
        self.assertEqual((planned.pauses(bad, at(2, 3), SEOUL), planned.checked("x"), planned.checked(None)), ([], [], []))
        [row] = planned.checked([plan(over={"a": "b", "2026-03-02T02:00": 5, "c": math.nan}, by=None, more=1)])
        self.assertEqual((row["over"], row["by"], "more" in row), ({"2026-03-02T02:00": 5}, "", False))

    def test_a_server_with_a_new_name(self):
        rows = [plan(servers=["n1", "gear:sw1"]), plan(id="p2", servers=["n2"])]
        self.assertEqual([row["servers"] for row in planned.renamed(rows, {"gear:sw1": "gear:leaf"})], [["n1", "gear:leaf"], ["n2"]])


class AvailabilityTests(unittest.TestCase):
    """Time in which somebody worked on a server counts apart, for servers with and without Slurm."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.book = ledger.Ledger(Path(folder.name) / "ledger.sqlite3", SEOUL)
        self.addCleanup(self.book.close)

    def look(self, begin, end, *rows):
        while begin <= end:
            self.book.add([dict(row) for row in rows], begin)
            begin += 60

    def of_servers(self, now=at(3, 0)):
        facts = {"servers": [], "warranty": {}, "different": [], "disks": [], "alarms": True, "audit": Path("none"), "price": None, "hardware": {}, "cluster": ""}
        self.made = report.make(self.book, lambda _first, _last: [], lambda: facts, datetime.fromtimestamp(at(2, 0), SEOUL).date(), datetime.fromtimestamp(at(2, 0), SEOUL).date(), now=now)
        return {row["server"]: row for row in self.made["availability"]["servers"]}

    def test_what_was_planned_is_neither_good_nor_bad(self):
        server = lambda name, node, **more: {"name": name, "kind": "slurm" if node else "watched", "on": True, "slurm": "usable" if node else None, **more}  # noqa: E731
        fine = [server(name, slurm) for name, slurm in (("n1", True), ("n2", True), ("n3", True), ("w1", False), ("w2", False))]
        away = [
            server("n1", True, on=False, slurm="down", work=True), server("n2", True, slurm="drained", work=True), server("n3", True, on=False, slurm="down", work=False),
            server("w1", False, on=False, work=True), server("w2", False, work=True),  # This one stayed on: time like any other.
        ]
        self.look(at(2, 0), at(2, 2), *fine)
        self.look(at(2, 2) + 60, at(2, 4), *away)
        self.look(at(2, 4) + 60, at(2, 6), *fine)
        rows = self.of_servers()
        self.assertEqual({name: (row["share"], row["times"], row["planned_minutes"], row["on"]) for name, row in rows.items()}, {
            "n1": (100.0, 0, 120, 100.0), "n2": (100.0, 0, 120, 100.0), "n3": (66.67, 1, 0, 66.67), "w1": (100.0, 0, 120, 100.0), "w2": (100.0, 0, 0, 100.0)})
        self.assertEqual((rows["n1"]["off_minutes"], rows["n1"]["down_minutes"], rows["n2"]["drained_minutes"]), (0, 0, 0))
        self.assertEqual(self.made["availability"]["planned_minutes"], 360)

    def test_a_server_that_does_not_come_back_after_the_work_has_stopped_then(self):
        away = {"name": "w1", "kind": "watched", "on": False, "slurm": None}
        self.look(at(2, 0), at(2, 2), {**away, "on": True})
        self.look(at(2, 2) + 60, at(2, 4), {**away, "work": True})
        self.look(at(2, 4) + 60, at(2, 6), away)
        row = self.of_servers()["w1"]
        self.assertEqual((row["share"], row["times"], row["longest_minutes"], row["planned_minutes"], row["off_minutes"]), (50.0, 1, 120, 120, 120))

    def test_which_absence_was_wanted(self):
        """A plan says it by itself. A pause may come because something had failed already."""
        down = lambda name, since: {"kind": "node.down", "server": name, "since": since}  # noqa: E731
        pause = {"id": "x", "server": "n1", "since": at(2, 2), "until": at(2, 9), "by": "bob", "why": ""}
        [work] = planned.pauses([plan(servers=["n1", "n2"])], at(2, 3), SEOUL)
        cases = (([pause], [], True), ([pause], [down("n1.cluster", at(2, 2))], True), ([pause], [down("n1", at(2, 1))], False), ([work], [down("n1", at(2, 1))], True), ([], [], False), ([{**pause, "server": ""}], [], True), ([{**pause, "server": "n5"}], [], False))
        for pauses, problems, wanted in cases:
            with self.subTest(pauses=pauses, problems=problems):
                self.assertEqual(planned.on_purpose(planned.worked(self.book, pauses, at(2, 3)), problems, at(2, 3))("n1"), wanted)
        late = lambda since, now: planned.on_purpose(planned.worked(self.book, [work], now), [down("n2", since)], now)("n2")  # noqa: E731
        # It needs a while to start. What goes off only after the end has nothing to do with the work.
        self.assertEqual((late(at(2, 2, 5), at(2, 4, 14)), late(at(2, 2, 5), at(2, 4, 15)), late(at(2, 4, 5), at(2, 4, 6))), (True, False, False))

    def night(self, pauses, since, ended):
        """Every minute of a night as D-aquila goes through it. pauses: gives those of a moment. since, ended: when the server w1 was off. Returns what the report says."""
        for now in range(int(at(2, 0)), int(at(2, 9)), 60):
            here, down = pauses(now), since <= now < ended
            away = planned.on_purpose(planned.worked(self.book, here, now), [{"kind": "server.down", "server": "w1", "since": since}] if down else [], now)
            self.book.add([{"name": "w1", "kind": "watched", "on": not down, "slurm": None, "work": away("w1")}], now)
            planned.note(self.book, here, now)
        self.book.keep_troubles([{"kind": "server.down", "place": "w1", "server": "w1", "title": "w1 응답 없음", "detail": "", "since": since, "ended": ended}], at(2, 9))
        row, had = self.of_servers()["w1"], self.made["troubles"]
        return row["off_minutes"], row["planned_minutes"], row["times"], had["number"], had["wanted"]

    def test_the_minutes_in_which_it_starts_again(self):
        """The availability and the list of the troubles say the same."""
        work = lambda now: planned.pauses([plan(servers=["w1"])], now, SEOUL)  # noqa: E731
        self.assertEqual(self.night(work, at(2, 2, 5), at(2, 4, 5)), (0, 120, 0, 0, 1))

    def test_one_that_does_not_start_again_has_stopped_after_the_wait(self):
        self.assertEqual(self.night(lambda now: planned.pauses([plan(servers=["w1"])], now, SEOUL), at(2, 2, 5), at(2, 5)), (45, 130, 1, 1, 0))

    def test_one_that_stops_right_after_the_work(self):
        self.assertEqual(self.night(lambda now: planned.pauses([plan(servers=["w1"])], now, SEOUL), at(2, 4, 5), at(2, 4, 12)), (7, 0, 1, 1, 0))

    def test_a_pause_that_was_made_longer_is_one_work(self):
        """The form has an hour at most for tonight, so whoever needs more pauses again."""
        book = care.Pauses(self.book.path.with_name("pauses.json"))

        def pauses(now):
            if now in (at(2, 2), at(2, 2, 50)):
                book.add("w1", now + (HOUR if now == at(2, 2) else 3 * HOUR), "bob", "", now)
            return book.now(now)

        self.assertEqual(self.night(pauses, at(2, 2, 5), at(2, 4, 30)), (0, 145, 0, 0, 1))

    def test_a_pause_because_the_work_takes_longer(self):
        typed = {"id": "x", "server": "w1", "since": at(2, 3, 50), "until": at(2, 6), "by": "bob", "why": ""}
        pauses = lambda now: [*planned.pauses([plan(servers=["w1"])], now, SEOUL), *([typed] if typed["since"] <= now < typed["until"] else [])]  # noqa: E731
        self.assertEqual(self.night(pauses, at(2, 2, 5), at(2, 5, 30)), (0, 205, 0, 0, 1))

    def test_a_pause_because_it_had_failed(self):
        typed = [{"id": name, "server": "w1", "since": at(2, hour), "until": at(2, hour + 1), "by": "bob", "why": ""} for hour, name in ((2, "x"), (3, "y"))]
        self.assertEqual(self.night(lambda now: [row for row in typed if row["since"] <= now < row["until"]], at(2, 1, 30), at(2, 3, 30)), (120, 0, 1, 1, 0))

    def test_work_over_the_edge_of_the_report(self):
        """The first pause belongs to the day before."""
        for name, since, until in (("x", at(1, 22), at(1, 23)), ("y", at(1, 23), at(2, 1))):
            planned.note(self.book, [{"id": name, "server": "w1", "since": since, "until": until, "by": "bob", "why": ""}], since)
        self.book.keep_troubles([{"kind": "server.down", "place": "w1", "server": "w1", "title": "w1 응답 없음", "detail": "", "since": at(1, 22, 5), "ended": at(2, 1, 10)}], at(2, 9))
        self.of_servers()
        self.assertEqual((self.made["troubles"]["number"], self.made["troubles"]["wanted"], len(self.made["troubles"]["planned"])), (0, 1, 1))

    def test_the_plans_and_pauses_as_they_really_were(self):
        row, pause = plan(), {"id": "x", "server": "", "since": at(2, 1), "until": at(2, 9), "by": "bob", "why": "fan"}
        for hour in (1, 2, 3):
            planned.note(self.book, [pause, *planned.pauses([row], at(2, hour), SEOUL)], at(2, hour))
        early = planned.ended(row, at(2, 3, 30), SEOUL)
        planned.note(self.book, planned.pauses([early], at(2, 3, 30), SEOUL), at(2, 3, 30))  # Both ended early.
        planned.note(self.book, planned.pauses([early], at(2, 3, 40), SEOUL), at(2, 3, 40))
        planned.note(self.book, [], at(2, 5))
        self.assertEqual([(work["since"], work["until"], work["name"], work["servers"], work["by"], work["why"]) for work in planned.noted(self.book, at(1, 0), at(9, 0))],
                         [(at(2, 1), at(2, 3, 30), "", [], "bob", "fan"), (at(2, 2), at(2, 3, 30), "펌웨어", ["n1"], "alice", "")])
        self.assertEqual(planned.noted(self.book, at(2, 4), at(9, 0)), [])

    def test_who_works_on_a_server_switches_it_off(self):
        """That is no trouble in the report. A disk that breaks meanwhile is one, and so is a server that does not come back."""
        [pause] = planned.pauses([plan(servers=["w1", "w2", "w3"])], at(2, 2), SEOUL)
        planned.note(self.book, [pause], at(2, 2))
        trouble = lambda kind, name, since, ended: {"kind": kind, "place": name, "server": name, "title": f"{name} 응답 없음", "detail": "", "since": since, "ended": ended}  # noqa: E731
        self.book.keep_troubles([
            trouble("server.down", "w1", at(2, 2, 5), at(2, 4, 10)), trouble("server.down", "w2", at(2, 2, 5), at(2, 9)), trouble("disk.failed", "w3", at(2, 3), at(2, 3, 30)), trouble("server.down", "w4", at(2, 3), at(2, 3, 30)),
        ], at(2, 10))
        self.of_servers()
        had = self.made["troubles"]
        self.assertEqual(([(row["server"], row["planned"]) for row in had["rows"]], had["number"], had["wanted"]), ([("w2", True), ("w3", True), ("w4", False)], 3, 1))
        self.assertEqual([(row["servers"], row["since"], row["ended"], row["reason"], row["by"], row["from"]) for row in had["planned"]], [(["w1", "w2", "w3"], at(2, 2), at(2, 4), "펌웨어", "alice", "plan")])
        sheets = {sheet.title: sheet for sheet in report.sheets_of(self.made, "ko")}
        self.assertEqual(sheets["계획된 작업"].rows[0][0], "w1, w2, w3")


class WishTests(unittest.TestCase):
    def wish(self, now=at(1, 12), before=None, **more):
        return planned.wanted({"name": " Firm\n ware ", "servers": ["n1"], "repeat": "", "days": [], "nth": 0, "begin": "2026-03-02T02:00", "end": "2026-03-02T04:00", **more}, before, "bob", now, SEOUL)

    def test_what_is_kept(self):
        row = self.wish()
        self.assertEqual((row["name"], row["by"], row["last"], row["over"], bool(row["id"])), ("Firm ware", "bob", "", {}, True))
        self.assertEqual(planned.checked([row]), [row])
        weekly = self.wish(repeat="week", days=[3, 0, 0])
        self.assertEqual((weekly["days"], weekly["last"]), ([0, 3], "2027-03-01"))  # Nobody remembers a plan for ever, so it asks for itself after a year.

    def test_what_is_refused(self):
        for text, more in (("이름", {"name": " "}), ("끝나는", {"end": "2026-03-02T02:00"}), ("7일", {"end": "2026-03-09T02:01"}), ("지났습니다", {"begin": "2026-03-01T11:00"}), ("지났습니다", {"begin": "2026-02-01T11:00", "end": "2026-02-01T12:00"}),
                           ("요일", {"repeat": "week"}), ("24시간", {"repeat": "week", "days": [0], "end": "2026-03-03T03:00"}), ("72시간", {"repeat": "week", "days": [0, 1, 2, 3], "end": "2026-03-03T01:00"}),
                           ("날짜", {"begin": "x"}), ("1년", {"begin": "2027-04-02T02:00", "end": "2027-04-02T03:00"}), ("요일", {"repeat": "month", "days": [0], "nth": 0})):
            with self.subTest(more=more), self.assertRaisesRegex(ValueError, text):
                self.wish(**more)

    def test_a_plan_that_goes_on_can_be_made_longer(self):
        before = plan(over={"2026-03-02T02:00": at(2, 3)})
        row = self.wish(at(2, 3), before, begin=before["begin"], end="2026-03-02T06:00")
        self.assertEqual((row["id"], row["over"], row["end"]), ("p1", {}, "2026-03-02T06:00"))
        self.assertEqual(self.wish(at(2, 3), before, begin=before["begin"], end=before["end"])["over"], before["over"])  # Another name does not begin it again.

    def weekly(self, now, over=None, **more):
        """Somebody changes a plan for Mondays from 2 to 4."""
        before = plan(repeat="week", days=[0], over=over or {})
        return self.wish(now, before, **{**{key: before[key] for key in ("repeat", "days", "begin", "end")}, **more})

    def test_a_change_while_it_goes_on_does_not_end_it(self):
        for more, until in (({"days": [0, 3]}, at(2, 4)), ({"begin": "2026-03-02T01:30"}, at(2, 4)), ({"begin": "2026-02-02T02:00", "end": "2026-02-02T05:00"}, at(2, 5)), ({"repeat": "month", "nth": 1}, at(2, 4)), ({"name": "x"}, at(2, 4))):
            with self.subTest(more=more):
                self.assertEqual([pause["end"] for pause in planned.pauses([self.weekly(at(2, 3), **more)], at(2, 3), SEOUL)], [until])
        self.assertEqual(planned.pauses([self.weekly(at(2, 3), days=[3])], at(2, 3), SEOUL), [])  # Somebody took this day out of it.
        self.assertEqual(planned.pauses([self.weekly(at(2, 6), end="2026-03-02T08:00")], at(2, 6), SEOUL), [])  # This one was over already.

    def test_one_that_was_ended_early_stays_ended_until_its_end_is_changed(self):
        over = {"2026-03-02T02:00": at(2, 3)}
        self.assertEqual(self.weekly(at(2, 3, 5), over, days=[0, 3])["over"], over)
        self.assertEqual([pause["end"] for pause in planned.pauses([self.weekly(at(2, 3, 5), over, end="2026-03-02T05:00")], at(2, 3, 5), SEOUL)], [at(2, 5)])

    def test_what_is_left_out_stays_so_when_the_plan_is_changed(self):
        for more, key in (({"end": "2026-03-02T05:00"}, "2026-03-09T02:00"), ({"days": [0, 3]}, "2026-03-09T02:00"), ({"begin": "2026-03-02T01:00"}, "2026-03-09T01:00")):
            with self.subTest(more=more):
                row = self.weekly(at(4, 12), {"2026-03-09T02:00": 0}, **more)
                self.assertEqual((row["over"], planned.pauses([row], at(9, 3), SEOUL)), ({key: 0}, []))
        self.assertEqual(self.weekly(at(4, 12), {"2026-03-09T02:00": 0}, days=[3])["over"], {})

    def test_many_that_are_left_out(self):
        row = plan(repeat="week", days=list(range(7)))
        for day in range(3, 28):
            row = planned.left_out(row, f"2026-03-{day:02}T02:00", at(2, 12), SEOUL)
        self.assertEqual(planned.shown([row], at(2, 12), SEOUL)[0]["next"]["key"], "2026-03-28T02:00")
        row = planned.left_out(row, "2026-04-05T02:00", at(30, 12), SEOUL)
        self.assertEqual(sorted(row["over"]), [*(f"2026-03-{day}T02:00" for day in range(22, 28)), "2026-04-05T02:00"])  # What is long past goes.

    def test_a_weekly_plan_does_not_begin_in_the_middle(self):
        row = self.wish(at(2, 3), repeat="week", days=[0])
        self.assertEqual(planned.pauses([row], at(2, 3), SEOUL), [])
        self.assertEqual(planned.shown([row], at(2, 3), SEOUL)[0]["next"]["key"], "2026-03-09T02:00")


class WatcherTests(CareCase):
    def setUp(self):
        super().setUp()
        self.plans = [plan(servers=["n1", "n2"])]

    def make(self):
        watcher = super().make()
        watcher.plans = lambda now: planned.pauses(self.plans, now, SEOUL)
        return watcher

    def test_one_message_a_while_after_the_end(self):
        self.until(at(2, 2, 30))
        self.until(at(2, 3), [node("n1"), node("n2"), node("n3")])
        self.assertEqual(self.subjects, ["[D-aquila] 장애: n3 꺼짐"])
        self.assertEqual([self.shown(f"node.down:{name}")["paused"] for name in ("n1", "n2", "n3")], [True, True, False])
        self.watcher = self.make()  # An update in the middle.
        self.until(at(2, 4, 14), [node("n1"), node("n2"), node("n3")])
        self.assertEqual(len(self.subjects), 1)
        self.until(at(2, 5, 30), [node("n1"), node("n2"), node("n3")])
        self.assertEqual(self.subjects[1:], ["[D-aquila] 작업 뒤에 남은 장애: n1 꺼짐 외 1건"])
        text = self.server.mails[-1][1].get_content()
        self.assertIn("'펌웨어' 작업이 끝났지만 장애 2건이 남아 있습니다.", text)
        self.assertIn("전에 알려 드린 장애 1건도 아직 이어지고 있습니다.", text)

    def test_what_was_told_before_the_work_is_told_when_it_is_still_there(self):
        """Somebody plans work on a server because it is dead. No message at the end would mean that it is mended."""
        self.until(at(2, 1, 30), [node("n1")])
        self.watcher.problems.take("node.down:n1", "alice", self.now)
        self.until(at(2, 4, 14), [node("n1")])
        self.assertEqual(self.subjects, ["[D-aquila] 장애: n1 꺼짐"])
        self.until(at(2, 5), [node("n1"), node("n2")])
        self.assertEqual(self.subjects[1:], ["[D-aquila] 작업 뒤에 남은 장애: n1 꺼짐", "[D-aquila] 장애: n2 꺼짐"])
        self.watcher = self.make()
        self.until(at(2, 8), [node("n1"), node("n2")])
        self.assertEqual(len(self.subjects), 3)
        self.until(at(2, 8, 30))
        self.assertEqual(self.subjects[3:], ["[D-aquila] 해결: n1 꺼짐 외 1건"])

    def test_what_was_mended_in_the_work_is_only_over(self):
        self.until(at(2, 3), [node("n1")])
        self.until(at(2, 6))
        self.assertEqual(self.subjects, ["[D-aquila] 장애: n1 꺼짐", "[D-aquila] 해결: n1 꺼짐"])

    def test_what_is_left_is_told_late_when_the_way_does_not_work(self):
        self.until(at(2, 1, 30), [node("n1")])
        with mock.patch.object(alerts.messages, "send", side_effect=alerts.messages.SendError("no")):
            self.until(at(2, 7), [node("n1")])
        self.until(at(2, 9), [node("n1")])
        self.assertEqual(self.subjects, ["[D-aquila] 장애: n1 꺼짐", "[D-aquila] 작업 뒤에 남은 장애: n1 꺼짐"])

    def test_a_disk_that_showed_signs_first_is_one_thing_after_the_work(self):
        self.until(at(2, 1, 30), [disk("n1", " weak")])
        self.until(at(2, 6), [disk("n1", " weak"), disk("n1")])
        self.assertEqual(self.subjects[2:], ["[D-aquila] 작업 뒤에 남은 장애: n1 1번 디스크 고장"])
        self.until(at(2, 7), [disk("n1", " weak")])
        self.assertEqual([subject for subject in self.subjects[3:] if "작업 뒤" in subject], [])

    def test_nobody_is_called_a_second_time_while_the_work_goes_on(self):
        """Who should have taken it is working on it. After the work the time begins anew, for the next person as well."""
        self.options.update(again=30, next_name="Kim", next_mails=["kim@example.com"], next_after=30)
        self.until(at(2, 1, 40))
        self.until(at(2, 1, 50), [node("n1")])
        self.assertEqual(self.subjects, ["[D-aquila] 장애: n1 꺼짐"])
        self.until(at(2, 4, 14), [node("n1")])
        self.assertEqual(len(self.subjects), 1)
        self.until(at(2, 4, 40), [node("n1")])
        self.assertEqual(self.subjects[1:], ["[D-aquila] 작업 뒤에 남은 장애: n1 꺼짐"])
        self.until(at(2, 5, 10), [node("n1")])
        self.assertEqual(self.subjects[2:], ["[D-aquila] 아직 아무도 맡지 않은 장애: n1 꺼짐"])
        self.until(at(2, 6), [node("n1")])
        self.assertEqual([to for to, _mail in self.server.mails[3:]], [["kim@example.com"]])

    def test_the_next_person_was_told_before_the_work(self):
        self.options.update(again=15, next_name="Kim", next_mails=["kim@example.com"], next_after=15)
        self.until(at(2, 1, 50), [node("n1")])
        self.assertEqual(len(self.subjects), 3)
        self.until(at(2, 8, 30), [node("n1")])
        self.assertEqual(self.subjects[3:], ["[D-aquila] 작업 뒤에 남은 장애: n1 꺼짐", "[D-aquila] 아직 아무도 맡지 않은 장애: n1 꺼짐"])
        self.until(at(2, 9))
        self.assertEqual(sorted(to[0] for to, _mail in self.server.mails[5:]), ["kim@example.com", "ops@example.com"])

    def test_what_is_left_behind_and_not_urgent_waits_for_the_morning(self):
        self.options.update(quiet=True, quiet_from=22, quiet_to=8)
        self.until(at(2, 1, 30), [disk("n1", " weak"), node("n2")])
        self.until(at(2, 7, 50), [disk("n1", " weak"), node("n2")])
        self.assertEqual(self.subjects, ["[D-aquila] 장애: n2 꺼짐", "[D-aquila] 작업 뒤에 남은 장애: n2 꺼짐"])
        self.until(at(2, 8, 30), [disk("n1", " weak"), node("n2")])
        self.assertEqual(self.subjects[2:], ["[D-aquila] 작업 뒤에 남은 장애: n1 1번 디스크 이상 징후"])

    def test_what_only_happened_before_the_work_is_not_left_behind(self):
        self.options.update(quiet=True, quiet_from=22, quiet_to=8)
        self.until(at(2, 1, 10))
        self.until(at(2, 2, 5), [Problem("server.restarted", "n1", "n1 저절로 다시 켜짐", server="n1")])
        self.until(at(2, 7, 50))
        self.assertEqual(self.subjects, [])
        self.until(at(2, 9))
        self.assertEqual(self.subjects, ["[D-aquila] 장애: n1 저절로 다시 켜짐"])

    def test_nothing_when_all_is_well(self):
        self.until(at(2, 2, 10))
        self.until(at(2, 3, 50), [node("n1")])
        self.until(at(2, 9))
        self.assertEqual(self.subjects, [])
        [story] = [row["story"] for row in self.watcher.problems.stories()]
        self.assertEqual([(step["who"], step["plan"], step["until"]) for step in story if step["what"] == "paused"], [("alice", "펌웨어", at(2, 4) + WAIT)])

    def test_what_began_after_it_is_told_as_ever(self):
        self.until(at(2, 5))
        self.until(at(2, 5, 10), [node("n1")])
        self.assertEqual(self.subjects, ["[D-aquila] 장애: n1 꺼짐"])

    def test_what_has_nothing_to_do_with_it_comes_in_a_message_of_its_own(self):
        self.until(at(2, 2, 10))
        self.until(at(2, 4, 12), [node("n1")])
        self.until(at(2, 5), [node("n1"), node("n3")])
        self.assertEqual(sorted(self.subjects), ["[D-aquila] 작업 뒤에 남은 장애: n1 꺼짐", "[D-aquila] 장애: n3 꺼짐"])

    def test_a_folder_that_is_missing_at_several_servers(self):
        both = Problem("storage.down", "home", "서버 2대에서 /home 연결 안 됨", servers=("n1", "n2"))
        more = Problem("storage.down", "data", "서버 2대에서 /data 연결 안 됨", servers=("n1", "n3"))
        self.until(at(2, 2, 30))
        self.until(at(2, 3), [both, more])
        self.assertEqual(self.subjects, ["[D-aquila] 장애: 서버 2대에서 /data 연결 안 됨"])
        noted = {row["place"]: [step["what"] for step in row["story"]].count("paused") for row in self.watcher.problems.stories()}
        self.assertEqual(noted, {"home": 1, "data": 0})

    def test_a_plan_for_everything(self):
        self.plans = [plan(servers=[])]
        self.until(at(2, 2, 30))
        self.until(at(2, 3), [Problem("slurm.down", "", "Slurm이 답하지 않음"), disk("n7")])
        self.assertEqual(self.subjects, [])

    def test_a_plan_that_somebody_takes_away_is_no_pause_any_more(self):
        self.until(at(2, 2, 30))
        self.until(at(2, 3), [node("n1")])
        self.plans = []
        self.until(at(2, 3, 5), [node("n1")])
        self.assertEqual(self.subjects, ["[D-aquila] 작업 뒤에 남은 장애: n1 꺼짐"])
        self.assertFalse(json.loads(self.watcher.pauses.path.read_text(encoding="utf-8"))["pauses"] if self.watcher.pauses.path.exists() else [])

    def test_a_pause_beside_a_plan(self):
        self.until(at(2, 2, 30))
        kept = self.watcher.pauses.add("n1", at(2, 9), "bob", "", self.now)
        [mine] = [row for row in self.watcher.pauses.now(self.now) if row.get("plan")]
        self.assertIsNone(self.watcher.pauses.end(mine["id"], self.now))  # That is for the plan to say.
        self.assertEqual({row["id"] for row in self.watcher.pauses.now(self.now)}, {kept["id"], mine["id"]})
        self.until(at(2, 6), [node("n1"), node("n2")])
        self.assertEqual(self.subjects, ["[D-aquila] 작업 뒤에 남은 장애: n2 꺼짐"])

    def test_the_clock_is_put_right(self):
        """A plan follows the clock on the wall. While that was wrong it could begin too early, and then it stops being quiet at once."""
        years = 4000 * DAY
        self.until(at(2, 1, 30))
        self.watcher, clock = self.make(), at(2, 1, 40) - years
        with mock.patch.object(alerts, "started_at", lambda: clock - 90):
            for turn in range(60):
                clock += 30 + (years if turn == 20 else 0)
                self.watcher.step(clock, passed=30)
                self.assertEqual(len(self.watcher.pauses.now(self.watcher.looked)), int(at(2, 2) <= self.watcher.looked), turn)
        ahead = self.make()
        ahead.step(at(2, 3))
        self.assertEqual(len(ahead.pauses.now(at(2, 3))), 1)
        ahead.step(at(2, 1), passed=30)
        self.assertEqual(ahead.pauses.now(at(2, 1)), [])


class PageTests(unittest.TestCase):
    """What the page asks for, and who may do what."""

    setUp, start, ask = test_mode.Watching.setUp, test_mode.Watching.start, test_mode.Watching.ask

    def test_from_the_plan_to_its_end(self):
        self.settings.write_text(json.dumps({"access_model": {"operator_users": ["olaf"], "viewer_users": ["vera"]}}), encoding="utf-8")
        answer = self.ask("""
            import time
            from datetime import datetime, timedelta
            from backend import alerts
            now = time.time()
            local = lambda minutes: datetime.fromtimestamp(now + minutes * 60, d_aquila.SERVER_ZONE).strftime("%Y-%m-%dT%H:%M")
            d_aquila.WATCHER = alerts.Watcher(d_aquila.GENERATED_DIR, [], dict, d_aquila.message_writer)
            d_aquila.nodes, d_aquila.disks_view = lambda: {"nodes": [{"name": f"gpu0{number}", "hostname": f"gpu0{number}.cluster", "addr": f"10.0.0.{number}"} for number in (1, 2, 3)]}, lambda: []
            def sign(name):
                client.post("/api/auth/login", json={"username": name, "password": "right"})
            def post(what="", **body):
                return client.post("/api/plans" + what, json=body)
            plan = {"name": "Firmware", "everything": False, "servers": ["gpu03.cluster"], "more": "gpu[01-02]", "begin": local(-1), "end": local(120)}
            bodies = {"": plan, "/skip": {"id": "x", "key": "y"}, "/end": {"id": "x"}, "/remove": {"id": "x"}}
            answer["stranger"] = [post(what, **body).status_code for what, body in bodies.items()]
            for name in ("alice", "vera"):
                sign(name)
                answer[name] = [post(what, **body).status_code for what, body in bodies.items()]
            sign("olaf")
            answer["missing"] = [post(what, **bodies[what]).status_code for what in ("/skip", "/end", "/remove")]
            answer["wrong"] = [post(**{**plan, **more}).status_code for more in ({"servers": [], "more": ""}, {"more": "gpu09"}, {"more": "[1-99999999]"}, {"name": " "}, {"end": local(-120)}, {"id": "gone"}, {"everything": None})]
            seen = post(**plan).json()
            mine = seen["plans"][0]
            answer["plan"] = [mine["servers"], bool(mine["now"]), mine["by"], [pause["plan"] for pause in seen["pauses"]], seen["work"]["all"]]
            answer["paused"] = [d_aquila.WATCHER.problems.hushed(now)(name) for name in ("gpu01", "gpu04", "")]
            answer["away"] = [d_aquila.away_on_purpose()(name) for name in ("gpu01.cluster", "gpu04")]
            d_aquila.KEEPER.sources.beside["work"](now)
            answer["kept"] = [[work["name"], work["servers"], work["by"]] for work in d_aquila.planned.noted(d_aquila.LEDGER, now - 60, now + 60)]
            for name in ("vera", "alice"):
                sign(name)
                seen = client.get("/api/problems").json()
                answer[name + " sees"] = [len(seen["plans"]), len(seen["pauses"]), bool(seen["work"]), "Firmware" in json.dumps(seen)]
            sign("olaf")
            answer["saved"] = [row["name"] for row in json.loads((d_aquila.CONFIG_PATH).read_text(encoding="utf-8"))["planned_work"]]
            d_aquila.rename_servers({"gpu03": "gpu30"})
            answer["renamed"] = d_aquila.RUNTIME_CONFIG["planned_work"][0]["servers"]
            seen = post("/end", id=mine["id"]).json()
            answer["ended"] = [seen["work"], bool(seen["plans"][0]["now"]), len(seen["pauses"]), post("/end", id=mine["id"]).status_code]
            answer["removed"] = [len(post("/remove", id=mine["id"]).json()[what]) for what in ("plans",)] + [post("/remove", id=mine["id"]).status_code, len(d_aquila.WATCHER.pauses.now(now))]
            day = datetime.fromtimestamp(now, d_aquila.SERVER_ZONE).date() + timedelta(days=1)
            weekly = {**plan, "name": "Backup", "everything": True, "repeat": "week", "days": [day.weekday()], "begin": f"{day}T02:00", "end": f"{day}T04:00"}
            mine = post(**weekly).json()["plans"][0]
            answer["weekly"] = [mine["servers"], mine["next"]["key"] == f"{day}T02:00"]
            left = post("/skip", id=mine["id"], key=mine["next"]["key"]).json()["plans"][0]
            answer["skipped"] = [left["next"]["key"] == f"{day + timedelta(days=7)}T02:00", left["left_out"]["key"] == f"{day}T02:00", post("/skip", id=mine["id"], key="2001-01-01T00:00").status_code]
            back = post("/skip", id=mine["id"], key=mine["next"]["key"], skip=False).json()["plans"][0]
            answer["back"] = [back["next"] == mine["next"], back["left_out"]]
            answer["changed"] = [row["name"] for row in post(**{**weekly, "id": mine["id"], "name": "Backups"}).json()["plans"]]
            answer["log"] = [entry["action"] for entry in reversed(d_aquila.read_audit(30)) if entry["action"].startswith("plans.")]
        """, D_AQUILA_LOGIN="everyone")
        self.assertEqual(answer, {
            "stranger": [401] * 4, "alice": [403] * 4, "vera": [403] * 4, "missing": [404] * 3, "wrong": [422, 404, 422, 422, 422, 404, 422],
            "plan": [["gpu01", "gpu02", "gpu03"], True, "olaf", ["Firmware"], False], "paused": [True, False, False],
            "away": [True, False], "kept": [["Firmware", ["gpu01", "gpu02", "gpu03"], "olaf"]], "vera sees": [1, 1, True, True], "alice sees": [0, 0, True, False],
            "saved": ["Firmware"], "renamed": ["gpu01", "gpu02", "gpu30"], "ended": [None, True, 1, 200], "removed": [0, 404, 0],
            "weekly": [[], True], "skipped": [True, True, 409], "back": [True, None], "changed": ["Backups"],
            "log": ["plans.add", "plans.end", "plans.end", "plans.remove", "plans.add", "plans.skip", "plans.unskip", "plans.change"],
        })


FORM = """
  const answers = [], drawTroubles = () => {}, confirms = []; globalThis.window = { confirm: (text) => { confirms.push(text); return true; } };
  const careFor = async (address, payload) => { answers.push([address, payload]); return true; };
  const manyNames = (names, most) => (names.length > most ? `${names.slice(0, most).join(", ")} 외 ${names.length - most}대` : names.join(", ")), setText = () => {}, rackTitle = () => "", closeForm = () => {};
  let clock = 0, came = null, here = []; const serverSeconds = () => clock, lastGood = () => came, pausableNames = (more = []) => [...new Set([...here, ...more])];
  const rememberOpener = () => {}, shownRacks = () => [], rackData = {};
"""
LINES = """
  const seoul = (text) => Date.parse(`${text}:00+09:00`) / 1000, time = (key, hours) => ({ key, begin: seoul(key), end: seoul(key) + hours * 3600 });
  const one = { id: "a", name: "<펌웨어>", servers: ["node01", "node02", "node03", "node04"], repeat: "", days: [], nth: 0, now: null, next: time("2026-07-05T02:00", 2), left_out: null, last: "", by: "kim" };
  const text = (html) => html.replace(/<[^>]*>/g, " ").replace(/\\s+/g, " ").trim(), whats = () => [...shown.planRows.matchAll(/data-plan="(.*?)"/g)].map(([, what]) => what);
  troubleAnswer = { may: true, zone: "Asia/Seoul", problems: [], pauses: [], plans: [one], work: null };
"""


@unittest.skipUnless(shutil.which("node"), "needs node")
class ScreenTests(unittest.TestCase):
    def seen(self, commands):
        return test_troubles_page.run_page(self, commands, FORM + (test_troubles_page.ROOT / "plans.js").read_text(encoding="utf-8") + LINES)

    def test_who_opens_any_page_while_it_goes_on_sees_it(self):
        before, during, after, stranger, nothing = self.seen("""
          const look = () => { drawPlans(); return [text(shown.planNote), parts.planNote.hidden, text(shown.planNext)]; };
          const before = look(); one.now = { ...one.next, until: one.next.end + 900 }; one.next = null; clock = one.now.begin + 60; const during = look(); clock = one.now.end + 60; const after = look();
          troubleAnswer = { may: false, zone: "Asia/Seoul", plans: [], work: { until: one.now.end, all: false } }; const stranger = look(); troubleAnswer = {}; tell([before, during, after, stranger, look()]);
        """)
        self.assertEqual(before[:2], ["", True])
        self.assertRegex(before[2], r"다음 점검: &lt;펌웨어>, 7월 5일 .*02:00부터, 계산 1, node02, node03 외 1대")
        self.assertRegex(during[0], r"^계획된 작업 중: &lt;펌웨어> 계산 1, node02, node03 외 1대 · .*04:00까지 · 그동안 여기의 장애는 알리지 않습니다\.")
        self.assertRegex(after[0], r"^계획된 작업이 끝났습니다: .*04:15까지 서버가 켜지기를 기다린 뒤")
        self.assertRegex(stranger[0], r"^일부 서버에서 계획된 작업을 하고 있습니다\. .*04:00까지")
        self.assertEqual((during[1:], stranger[1:], nothing), ([False, ""], [False, ""], ["", True, ""]))

    def test_what_can_be_done_with_a_plan(self):
        found = self.seen("""
          const kinds = []; const look = () => { drawPlans(); kinds.push(whats()); }; look();
          Object.assign(one, { repeat: "month", days: [6], nth: 1, last: "2027-07-01", left_out: one.next, next: time("2026-08-02T02:00", 2) }); look(); const monthly = text(shown.planRows);
          clock = seoul("2026-07-05T03:00"); one.now = { ...one.left_out, until: one.left_out.end + 900 }; one.left_out = null; look(); clock = one.now.end; look();
          troubleAnswer.may = false; look(); troubleAnswer.plans = [one, one, ...Array.from({ length: 6 }, () => ({ ...one, now: null }))]; drawPlans(); const above = text(shown.planRows.split("<details")[0]);
          tell([kinds, monthly, text(shown.planRows).includes("점검 6개 더 보기"), parts.planAdd.hidden, above.split("계산 1").length - 1]);
        """)
        self.assertEqual(found[0], [["edit", "remove"], ["skip", "unskip", "edit", "remove"], ["end", "skip", "edit", "remove"], ["skip", "edit", "remove"], []])
        self.assertRegex(found[1], r"8월 2일 \(일\) 02:00부터 04:00까지 · 계산 1.* · 매달 첫째 일요일 · 7월 5일 .*은 건너뜀 · 2027-07-01까지 되풀이 · kim")
        self.assertEqual(found[2:], [True, True, 2])

    def test_what_the_form_sends(self):
        plans = self.seen("""
          const fill = (values) => Object.entries(values).forEach(([id, value]) => { element(id).value = value; });
          let where = "some"; element("planForm").querySelector = () => ({ value: where });
          element("planNames").querySelectorAll = () => [{ checked: true, value: "node01" }, { checked: false, value: "node02" }]; element("planDays").querySelectorAll = () => [{ value: "6" }];
          fill({ planName: " 펌웨어 ", planMore: "gpu[01-02]", planRepeat: "", planDay: "2026-07-31", planFrom: "22:00", planEndDay: "2026-08-02", planTo: "04:00", planNth: "5", planWeekday: "4" }); const all = [typedPlan()];
          fill({ planRepeat: "week" }); all.push(typedPlan()); fill({ planRepeat: "month", planTo: "23:00" }); where = "all"; all.push(typedPlan()); tell(all);
        """)
        self.assertEqual([[plan[key] for key in ("everything", "servers", "more", "days", "nth", "begin", "end")] for plan in plans], [
            [False, ["node01"], "gpu[01-02]", [], 0, "2026-07-31T22:00", "2026-08-02T04:00"], [False, ["node01"], "gpu[01-02]", [6], 0, "2026-07-31T22:00", "2026-08-01T04:00"],
            [True, [], "", [4], 5, "2026-07-31T22:00", "2026-07-31T23:00"],
        ])

    def test_nobody_silences_everything_without_choosing_it(self):
        """The list of the servers may not have come. Then the form asks as if there were several."""
        found = self.seen("""
          for (const id of ["planForm", "planNames", "planDays", "planName"]) Object.assign(element(id), { reset: () => {}, scrollIntoView: () => {}, focus: () => {}, querySelectorAll: () => [] });
          const chosen = { some: {}, all: {} }, form = element("planForm"), rest = {}; element("planRows").querySelector = () => rest;
          form.querySelector = (what) => (what.includes(":checked") ? { value: chosen.all.checked ? "all" : "some" } : what.includes("submit") ? {} : chosen[what.match(/value="(\\w+)"/)[1]]);
          const open = async (list, names, repeat = "") => {
            [came, here, chosen.some.checked, chosen.all.checked] = [list, names, false, false]; openPlan(); const asks = [element("planWhere").hidden, isForAll()];
            [chosen.all.checked, element("planRepeat").value, confirms.length] = [true, repeat, 0]; await heard["planForm submit"]({ preventDefault: () => {}, target: form }); return [...asks, confirms.length];
          };
          (async () => tell([await open(null, []), await open({}, ["n1"]), await open({}, ["n1"], "week"), await open({}, ["n1", "n2"]), await open({}, []), rest.open]))();
        """)
        self.assertEqual(found, [[False, False, 1], [True, True, 0], [True, True, 1], [False, False, 1], [False, False, 1], True])  # And what was saved can be seen.

    def test_the_servers_come_while_somebody_fills_in_the_form(self):
        first, kept, second = self.seen("""
          let boxes = [{ value: "n1", checked: true }]; element("planNames").querySelectorAll = () => boxes; element("planForm").hidden = false; here = ["n1", "n2"];
          const real = [{ value: "n1" }, { value: "n2" }]; Object.defineProperty(shown, "planNames", { get: () => shown.names, set: (html) => { shown.names = html; boxes = real; } });
          drawPlans(); const first = shown.names.match(/value="(.*?)"/g); shown.names = "as it was"; drawPlans(); tell([first, real.map(({ checked }) => checked), shown.names]);
        """)
        self.assertEqual((first, kept, second), (['value="n1"', 'value="n2"'], [True, False], "as it was"))


class PrintTests(unittest.TestCase):
    def test_the_paper_for_the_customer_has_no_line_about_the_work_of_today(self):
        styles, page = ((test_troubles_page.ROOT / name).read_text(encoding="utf-8") for name in ("styles.css", "index.html"))
        [hidden] = [line for line in styles.split("@media print")[2].splitlines() if ":is(.masthead" in line]
        self.assertIn(".find-note,", hidden)
        self.assertIn('class="find-note plan-note" id="planNote"', page)


if __name__ == "__main__":
    unittest.main()
