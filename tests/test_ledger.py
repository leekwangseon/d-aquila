"""Checks of the long memory behind the report. They need neither a server nor Slurm."""

from __future__ import annotations

import random
import sqlite3
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

from backend import ledger


SEOUL = timezone(timedelta(hours=9))
DAY = date(2026, 11, 10)
T0 = ledger.start_of(DAY, SEOUL)


def row(name="n1", on=True, slurm="usable", **values):
    return {"name": name, "kind": "slurm" if slurm else "watched", "on": on, "slurm": slurm, **values}


class Book(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "ledger.sqlite3"
        self.book = ledger.Ledger(self.path, SEOUL)
        self.addCleanup(self.book.close)

    def look(self, begin, minutes, *rows, book=None):
        for minute in range(minutes + 1):
            (book or self.book).add([dict(one) for one in rows], begin + 60 * minute)

    def cells(self, day=DAY, name="n1"):
        return next(cells for when, server, cells in self.book.hours(day, day) if server == name)


class Hours(Book):
    def test_an_hour_of_a_server(self):
        self.look(T0 + 3600, 30, row(cpu=20.0, watts=300.0, gpu_heat=60))
        self.look(T0 + 3600 + 1800, 30, row(cpu=80.0, watts=500.0, gpu_heat=91, slurm="down", on=False))
        cells = self.cells()
        self.assertEqual([round(cells[field][1]) for field in ("seen", "up", "off", "usable", "down", "drained")], [60, 30, 30, 30, 30, 0])
        self.assertEqual((cells["cpu"][1], cells["cpu_max"][1], cells["watts"][1], cells["watts_max"][1], cells["gpu_heat"][1]), (50.0, 80.0, 400.0, 500.0, 91.0))
        # Nobody looked in the other hours, and nobody measured the memory. Neither is zero.
        self.assertEqual((cells["seen"][0], cells["cpu"][2], cells["memory"][1]), (None, None, None))

    def test_the_time_when_d_aquila_was_off_is_unknown(self):
        self.look(T0, 10, row())
        self.look(T0 + 1800, 10, row())
        self.assertEqual(round(self.cells()["up"][0]), 20)

    def test_a_power_failure_after_the_clock_was_ahead_loses_a_few_minutes_only(self):
        self.look(T0 + 9 * 3600, 2, row())
        self.look(T0, 20, row())
        self.book = ledger.Ledger(self.path, SEOUL)  # What the next start finds. Nobody closed the other one.
        self.addCleanup(self.book.close)
        self.assertGreaterEqual(round(self.cells()["up"][0] or 0), 15)

    def test_a_restart_in_the_middle_of_an_hour_loses_nothing(self):
        self.look(T0, 20, row(cpu=10.0))
        self.book.close()
        again = ledger.Ledger(self.path, SEOUL)
        self.addCleanup(again.close)
        self.look(T0 + 1800, 20, row(cpu=30.0), book=again)
        self.book = again
        cells = self.cells()
        self.assertEqual((round(cells["up"][0]), round(cells["cpu"][0])), (40, 20))

    def test_days_begin_at_midnight_of_the_server(self):
        self.look(T0 - 600, 20, row())
        self.assertEqual([(day.day, round(cells["up"][23] or 0), round(cells["up"][0] or 0)) for day, _, cells in self.book.hours(DAY - timedelta(days=1), DAY)], [(9, 10, 0), (10, 0, 10)])

    def test_one_number_of_every_server_for_a_long_graph(self):
        self.look(T0, 180, row(cpu=20.0, gpu_heat=60), row("n2", cpu=5.0))
        self.look(T0 + 4 * 3600, 60, row(cpu=80.0, gpu_heat=91))
        # Two hours in each step. The first has both of its hours, the second one of them, and in the last nobody looked.
        self.assertEqual(self.book.lines("cpu", T0, 7200, 4), {"n1": [20.0, 20.0, 80.0, None], "n2": [5.0, 5.0, None, None]})
        self.assertEqual(self.book.lines("gpu_heat", T0, 4 * 3600, 2), {"n1": [60.0, 91.0]})
        self.assertEqual(self.book.lines("memory", T0, 7200, 4), {})

    def test_steps_shorter_than_an_hour_have_the_number_of_their_hour(self):
        self.look(T0, 60, row(cpu=20.0))
        self.look(T0 + 3600, 30, row(cpu=40.0))
        self.look(T0 + 5400, 30, row(cpu=None, on=False))
        # Nobody knows any more in which half of the second hour it was on, so there is a gap and no number that was never there.
        self.assertEqual(self.book.lines("cpu", T0 - 1800, 1800, 6)["n1"], [None, 20.0, 20.0, None, None, None])

    def test_a_long_graph_on_the_days_when_the_clock_changes(self):
        zone = ZoneInfo("Europe/Berlin")
        book = ledger.Ledger(self.path.with_name("berlin.sqlite3"), zone)
        self.addCleanup(book.close)
        for day, length in ((date(2026, 3, 29), 23), (date(2026, 10, 25), 25)):
            begin = ledger.start_of(day, zone)
            book.fill(day, {"n1": {"cpu": [None if length == 23 and hour == 2 else float(hour) for hour in range(24)]}})
            line = book.lines("cpu", begin, 3600, length)["n1"]
            self.assertEqual((line[0], line[-1], len(line)), (0.0, 23.0, length))
            self.assertLessEqual(line.count(None), 1)

    def test_nobody_knows_whether_it_is_on(self):
        self.look(T0, 10, row(on=None, slurm=None, cpu=float("nan"), memory="much"))
        cells = self.cells()
        self.assertEqual((round(cells["seen"][0]), cells["up"][0], cells["usable"][0], cells["cpu"][0], cells["memory"][0]), (10, None, None, None, None))

    def test_a_day_is_small(self):
        dice, cells = random.Random(1), ledger.no_cells()
        for field in ledger.FIELDS:
            cells[field] = [60.0 if field in ledger.MINUTES else dice.random() * 100 for _ in range(24)]
        self.assertLess(len(ledger.packed(cells)), 900)
        self.assertAlmostEqual(ledger.unpacked(ledger.packed(cells))["cpu"][5], cells["cpu"][5], places=1)

    def test_a_field_that_came_later(self):
        with mock.patch.object(ledger, "FIELDS", ledger.FIELDS[:8]):
            old = ledger.packed(ledger.no_cells())
        self.assertEqual(ledger.unpacked(old)["air"], [None] * 24)

    def test_filling_in_the_past_does_not_touch_what_was_seen(self):
        self.look(T0 + 3600, 60, row(cpu=50.0))
        self.look(T0 + 5 * 3600, 5, row(cpu=50.0))
        self.book.fill(DAY, {"n1": {"seen": [60.0] * 24, "up": [60.0] * 24, "cpu": [7.0] * 24, "watts": [100.0] * 24}, "old1": {"up": [None] * 23 + [30.0]}, "none": {"up": [None] * 24}})
        cells = self.cells()
        self.assertEqual((cells["cpu"][0], cells["cpu"][1], cells["watts"][1]), (7.0, 50.0, 100.0))
        self.assertEqual((cells["seen"][5], cells["cpu"][5]), (60.0, 7.0))  # Five minutes say less about the hour than the others know.
        self.assertEqual(sorted(self.book.servers()), ["n1", "old1"])
        self.assertEqual(self.book.servers()["n1"]["first"], T0)

    def test_another_version_is_noted(self):
        about = {"cores": 64, "gpus": 8, "versions": {"kernel": "a", "bios": "1"}}
        self.look(T0, 1, row(about=about))
        self.look(T0 + 120, 1, row(about={"cores": 0, "versions": {"kernel": "a"}}))  # Off: nothing is known, and nothing changed.
        self.look(T0 + 240, 1, row(about={**about, "gpus": 7, "versions": {"kernel": "b"}}))
        self.assertEqual([(change["what"], change["before"], change["after"]) for change in self.book.changes(T0, T0 + 9999)], [("gpus", "8", "7"), ("kernel", "a", "b")])

    def test_old_days_go(self):
        for ago in (1200, 2, 1, 0):
            self.book.fill(DAY - timedelta(days=ago), {"n1": {"up": [60.0] * 24}})
        self.book.clean(T0)
        self.assertEqual(self.book.first_day(), (DAY - timedelta(days=2)).isoformat())

    def test_a_clock_that_jumps_years_ahead_does_not_throw_everything_away(self):
        for ago in range(60):
            self.book.fill(DAY - timedelta(days=ago), {"n1": {"up": [60.0] * 24}})
        for later in range(3):
            wrong = DAY + timedelta(days=20 * 365 + later)
            self.book.fill(wrong, {"n1": {"up": [60.0] * 24}})
            self.assertEqual(self.book.first_day(), (DAY - timedelta(days=59)).isoformat(), later)
            self.book.clean(ledger.start_of(wrong, SEOUL) + 60)
        self.assertEqual(self.book.first_day(), (DAY + timedelta(days=20 * 365)).isoformat())  # Two whole days went on like that. Now it is believed.


class BrokenDisks(Book):
    def test_a_file_that_cannot_be_written_disturbs_nobody(self):
        self.look(T0, 5, row())
        self.book.flush()
        with mock.patch.object(self.book, "_db", mock.Mock(wraps=self.book._db)) as db:
            db.executemany.side_effect = sqlite3.OperationalError("database or disk is full")
            self.look(T0 + 360, 10, row())
            self.book.flush()
            self.assertIn("full", self.book.trouble)
        self.look(T0 + 1020, 5, row())
        self.book.flush()  # The disk has room again, and what stayed in memory is written now.
        self.assertEqual((self.book.trouble, round(self.cells()["up"][0])), ("", 22))

    def test_a_day_that_could_not_be_written_does_not_stop_the_next(self):
        self.look(T0 - 600, 5, row(), row("gone"))
        with mock.patch.object(self.book, "write", return_value=None):
            self.look(T0, 5, row())
        self.look(T0 + 600, 5, row())
        self.book.flush()
        self.assertEqual((self.book.trouble, self.cells()["seen"][0] > 4), ("", True))

    def test_a_read_only_disk_still_shows_the_past(self):
        self.look(T0, 10, row(cpu=30.0))
        self.book.close()
        again = ledger.Ledger(self.path, SEOUL)
        self.addCleanup(again.close)
        # As SQLite and the system answer on such a disk.
        with mock.patch.object(again, "_connect", side_effect=sqlite3.OperationalError("unable to open database file")), mock.patch.object(ledger.os, "access", return_value=False):
            self.assertEqual([(name, cells["cpu"][0]) for _, name, cells in again.hours(DAY, DAY)], [("n1", 30.0)])
            self.assertIn("unable to open", again.trouble)
            self.assertFalse(again.keep_note(DAY, DAY, "x", "root", T0))
        self.assertTrue(again.keep_note(DAY, DAY, "x", "root", T0))
        self.assertEqual((again.note(DAY, DAY)["text"], again.trouble), ("x", ""))

    def test_no_folder_to_write_into(self):
        file = self.path.parent / "file"
        file.write_text("x")
        book = ledger.Ledger(file / "ledger.sqlite3", SEOUL)
        self.look(T0, 5, row(), book=book)
        book.keep_troubles([], T0)
        self.assertEqual((list(book.hours(DAY, DAY)), book.fact("x"), bool(book.trouble)), ([], None, True))

    def test_a_file_that_is_no_longer_readable_is_put_aside(self):
        self.path.write_bytes(b"no database at all" * 100)
        self.look(T0, 5, row())
        self.assertEqual(round(self.cells()["up"][0]), 5)
        self.assertTrue(self.path.with_suffix(".broken").exists())


class Stops(Book):
    def test_every_stop_is_counted_and_how_long_it_was(self):
        states = ["usable"] * 10 + ["down"] * 5 + ["usable"] * 5 + ["drained"] * 3 + ["down"] * 8 + ["usable"] * 10
        for minute, state in enumerate(states):
            self.book.add([row(slurm=state)], T0 + 60 * minute)
        cells = self.cells()
        self.assertEqual([cells[field][0] for field in ("stops", "fell", "stopped")], [2, 2, 11])  # Drained first and then down is one stop.

    def test_one_that_was_away_when_d_aquila_started_is_no_new_stop(self):
        self.look(T0, 10, row())
        self.book.close()
        self.book = ledger.Ledger(self.path, SEOUL)
        self.addCleanup(self.book.close)
        self.look(T0 + 900, 10, row(slurm="down"))
        cells = self.cells()
        self.assertEqual([cells[field][0] for field in ("stops", "fell", "stopped")], [0, 0, 10])

    def test_planned_work_and_what_nobody_knows_change_nothing(self):
        for minute, slurm in enumerate(["usable", "planned", "planned", "usable", None, "usable"]):
            self.book.add([row(slurm=slurm, on=None)], T0 + 60 * minute)
        self.assertEqual([self.cells()[field][0] for field in ("stops", "stopped")], [0, 0])


class MeansOfAnHour(Book):
    def test_a_value_weighs_as_long_as_it_was_known(self):
        self.look(T0, 50, row(on=False))
        self.look(T0 + 51 * 60, 0, row(cpu=100.0))
        self.look(T0 + 52 * 60, 7, row(cpu=0.0))
        self.assertAlmostEqual(self.cells()["cpu"][0], 100 / 9, places=1)


class Slurm(Book):
    def look_once(self, moment, *rows):
        self.book.add(rows, moment)

    def test_a_node_stays_one_while_slurm_does_not_answer(self):
        node, other = {"cores": 64, "memory_mb": 500000}, {"cores": 128, "memory_mb": 515000}
        for moment in (T0 - 60, T0):
            self.look_once(moment, row(about=node), row("n2"))
        self.look_once(T0 + 60, row(slurm=None, about=other), row("n2", slurm=None))
        servers = self.book.servers()
        self.assertEqual((servers["n1"]["kind"], servers["n1"]["about"]["cores"], self.book.changes(0, T0 + 999)), ("slurm", 64, []))
        self.look_once(T0 + 120, row(about=node), row("n2", slurm=None))  # Slurm answers and does not have it any more.
        self.assertEqual([self.book.servers()[name]["kind"] for name in ("n1", "n2")], ["slurm", "watched"])
        for moment in (86400, 9 * 86400, 9 * 86400 + 60):
            self.look_once(T0 + moment, row(slurm=None))
        self.assertEqual(self.book.servers()["n1"]["kind"], "watched")  # There is no Slurm here any more.

    def test_another_way_to_measure_is_no_change(self):
        for moment in (T0 - 60, T0):
            self.look_once(moment, row(slurm=None, about={"memory_mb": 515000}), row("n2"))
        self.look_once(T0 + 60, row(about={"memory_mb": 500000}), row("n2"))
        self.look_once(T0 + 120, row(about={"memory_mb": 499900}), row("n2"))
        self.assertEqual(self.book.changes(T0, T0 + 999), [])
        self.look_once(T0 + 180, row(about={"memory_mb": 250000}), row("n2"))
        self.assertEqual([(change["what"], change["after"]) for change in self.book.changes(T0, T0 + 999)], [("memory_mb", "250000")])

    def test_a_change_that_only_the_counting_made(self):
        """Older versions had the number of slices (MIG) as that of the cards."""
        for moment in (T0 - 60, T0):
            self.look_once(moment, row(about={"gpus": 14}), row("n2", about={"gpus": 8}))
        for moment in (T0 + 60, T0 + 120):
            self.look_once(moment, row(about={"gpus": 2}, slices=14), row("n2", about={"gpus": 8}))
        self.assertEqual((self.book.servers()["n1"]["about"]["gpus"], self.book.changes(0, T0 + 999)), (2, []))
        self.look_once(T0 + 180, row(about={"gpus": 1}, slices=7), row("n2", about={"gpus": 7}))
        self.assertEqual([(change["server"], change["before"], change["after"]) for change in self.book.changes(0, T0 + 999)], [("n1", "2", "1"), ("n2", "8", "7")])


class Names(Book):
    def test_they_stay_and_follow_a_server(self):
        self.book.keep_names({"10.0.0.1": "n1", "10.0.0.2": "n2"})
        self.book.keep_names({"10.0.0.1": "n1"})
        self.book.keep_names({"10.0.0.9": "n1", "": "x", "10.0.0.8": ""})
        self.book.close()
        self.assertEqual(ledger.Ledger(self.path, SEOUL).names(), {"10.0.0.2": "n2", "10.0.0.9": "n1"})

    def test_a_strange_file(self):
        self.book.remember("names", ["x"])
        self.assertEqual(self.book.names(), {})


class OldStorage(Book):
    """The days that an older version wrote down, with the whole size as the total."""

    def setUp(self):
        super().setUp()
        self.day = lambda number: (DAY + timedelta(days=number)).isoformat()
        self.write = lambda rows: self.book.write(lambda db: db.executemany("INSERT INTO storage VALUES (?, ?, '', 'ext4', ?, ?)", rows))
        self.now = {"place": "/home", "label": "", "kind": "ext4", "total": 950, "used": 500, "size": 1000}

    def test_the_total_is_what_can_be_used(self):
        # Two days out of Prometheus with the room of root as used, one out of the graphs, and two that D-aquila saw.
        for number in (-2, -1):
            self.book.mark("storage", DAY + timedelta(days=number), True)
        self.book.mark("storage", DAY + timedelta(days=0), True)
        self.write([(self.day(-2), "/home", 1000, 530), (self.day(-1), "/home", 1000, 540), (self.day(0), "/home", 1000, 1000 * 0.5123), (self.day(1), "/home", 1000, 495), (self.day(2), "/home", 1000, 500), (self.day(1), "/", 77, 7)])
        for _ in range(2):  # Twice is the same as once.
            self.book.mend_storage([self.now])
        rows = [(one["total"], round(one["used"], 1)) for one in self.book.storage(DAY - timedelta(days=9), DAY + timedelta(days=9)) if one["place"] == "/home"]
        self.assertEqual(rows, [(950, 480), (950, 490), (950, round(950 * 0.5123, 1)), (950, 495), (950, 500)])

    def test_one_disk_under_two_folders_is_one(self):
        self.write([(self.day(number), place, 1000, 400 + number) for number in range(3) for place in ("/home", "/srv/homes")] + [(self.day(number), "/scratch", 1000, 100 + number) for number in range(3)])
        self.book.mend_storage([self.now])
        self.assertEqual({one["place"] for one in self.book.storage(DAY, DAY + timedelta(days=9))}, {"/home", "/scratch"})

    def test_an_older_version_can_go_on_with_the_file(self):
        self.look(T0, 5, row(cpu=5.0))
        cells = ledger.packed(self.cells())
        with mock.patch.object(ledger, "FIELDS", (*ledger.MINUTES, *ledger.MEANS, *ledger.HIGHEST)):
            self.assertEqual(ledger.unpacked(cells)["cpu"][0], 5.0)


class Troubles(Book):
    def trouble(self, ended=None, **more):
        return {"kind": "node.down", "place": "n1", "title": "n1 꺼짐", "detail": "Slurm 상태 DOWN", "since": T0, "ended": ended, **more}

    def test_one_that_goes_on_and_ends(self):
        self.book.keep_troubles([self.trouble()], T0 + 60)
        self.assertIsNone(self.book.troubles(T0, T0 + 100)[0]["ended"])
        self.book.keep_troubles([self.trouble(T0 + 500)], T0 + 700)
        # After a week the book of the alarms forgets it. The ledger does not.
        self.book.keep_troubles([], T0 + 9e5)
        self.assertEqual([(one["server"], one["ended"]) for one in self.book.troubles(T0, T0 + 100)], [("n1", T0 + 500)])
        self.assertEqual(self.book.troubles(T0 + 600, T0 + 700), [])

    def test_one_that_nobody_knows_any_more_ended_when_it_was_last_seen(self):
        for minute in range(60):
            self.book.keep_troubles([self.trouble()], T0 + 60 * minute)
        self.book.keep_troubles([], T0 + 9e5)
        ended = self.book.troubles(T0, T0 + 1)[0]["ended"]
        self.assertTrue(T0 + 2700 <= ended <= T0 + 3600)

    def test_one_that_begins_while_the_clock_is_years_behind(self):
        """The alarms go on from the time of the last look, and this book is told by the clock."""
        wrong = T0 - 2000 * 86400
        self.book.keep_troubles([self.trouble()], wrong)
        self.book.keep_troubles([self.trouble(T0 + 600)], wrong + 600)
        self.assertEqual([(one["since"], one["ended"], one["latest"]) for one in self.book.troubles(T0, T0 + 86400)], [(T0, T0 + 600, None)])

    def test_one_that_was_written_down_while_the_clock_was_ahead(self):
        """The alarms put its time right as soon as the clock is. It is one trouble all the same."""
        self.book.keep_troubles([self.trouble(since=T0 + 9 * 3600)], T0 + 9 * 3600 + 120)
        self.book.keep_troubles([self.trouble()], T0 + 180)
        self.book.keep_troubles([self.trouble(T0 + 600)], T0 + 720)
        self.assertEqual([(one["since"], one["ended"]) for one in self.book.troubles(T0, T0 + 86400)], [(T0, T0 + 600)])

    def test_one_that_was_over_before_the_clock_was_put_right(self):
        ahead, first, second = 9 * 3600, self.trouble(T0 + 300.25), self.trouble(T0 + 900.5, since=T0 + 600)
        self.book.keep_troubles([self.trouble(row["ended"] + ahead, since=row["since"] + ahead) for row in (first, second)], T0 + ahead + 1000)
        self.book.keep_troubles([first, second], T0 + 1060)
        self.assertEqual([(one["since"], one["ended"]) for one in self.book.troubles(T0, T0 + 86400)], [(T0, T0 + 300.25), (T0 + 600, T0 + 900.5)])
        # While the clock is behind all of them lie in the future, and nothing is wrong with them.
        self.book.keep_troubles([second], T0 - 86400)
        self.assertEqual([(one["since"], one["ended"]) for one in self.book.troubles(T0, T0 + 86400)], [(T0, T0 + 300.25), (T0 + 600, T0 + 900.5)])

    def test_which_server_it_was(self):
        for kind, place, title, server in (
            ("gpu.hot", "gpu01", "gpu01 GPU 90°C", "gpu01"), ("target.down", "10.0.0.3", "node03 수집 중단", "node03"), ("disk.failed", "0x5:3", "oss01 3번 디스크 고장", "oss01"),
            ("disk.full", "/home", "/home 저장 공간 91% 사용", ""), ("storage.down", "/scratch", "/scratch 연결 끊김", ""), ("slurm.down", "slurm", "Slurm 응답 없음", ""),
            ("server.down", "10.0.0.5", "nas01 서버 응답 없음", "nas01"), ("storage.down", "share nas01:/home", "nas01:/home 저장소 응답 없음", ""),
            ("service.failed", "*:munge.service", "서버 3대에서 munge 서비스 멈춤", ""), ("storage.down", "gpu01 folder /home", "gpu01 /home 연결 안 됨", "gpu01"), ("storage.down", "* folder /home", "서버 3대에서 /home 연결 안 됨", ""),
        ):
            self.assertEqual(ledger.server_in_trouble({"kind": kind, "place": place, "title": title}), server)
        self.assertEqual(ledger.server_in_trouble({"kind": "disk.full", "place": "gpu02:/var", "title": "gpu02 /var 저장 공간 93% 사용", "server": "gpu02"}), "gpu02")


class Disks(Book):
    def look_at(self, now, *bays):
        self.book.keep_disks([{"id": "box", "name": "oss01", "slots": [{"slot": slot, "serial": serial, "state": state, "model": "M", "why": ""} for slot, serial, state in bays]}], now)

    def found(self):
        return [(event["slot"], event["what"], event["before"], event["serial"]) for event in self.book.disks(0, 9e9)]

    def test_a_disk_breaks_and_another_one_comes(self):
        self.look_at(1, (0, "A", "ok"), (1, "B", "failed"))
        self.look_at(2, (0, "A", "failed"), (1, "B", "failed"))
        self.look_at(3, (0, "", "empty"), (1, "", "unknown"))
        self.look_at(4, (0, "C", "ok"), (1, "B", "ok"))
        self.assertEqual(self.found(), [(1, "failed-already", "", "B"), (0, "failed", "", "A"), (0, "taken-out", "", "A"), (0, "replaced", "A", "C"), (1, "well", "", "B")])

    def test_a_change_that_not_everybody_has_seen(self):
        """The management controller knows the new disk, and the tool of the RAID controller was asked before. For some minutes the bay goes back and forth."""
        for now, serial, state in ((0, "OLD", "failed"), (60, "NEW", "rebuild"), (120, "OLD", "failed"), (180, "NEW", "rebuild"), (240, "OLD", "failed"), (300, "NEW", "ok"), (360, "NEXT", "ok")):
            self.look_at(1000 + now, (0, serial, state))
        self.assertEqual(self.found(), [(0, "failed-already", "", "OLD"), (0, "replaced", "OLD", "NEW"), (0, "replaced", "NEW", "NEXT")])
        self.look_at(9000, (0, "OLD", "ok"))
        self.assertEqual(self.found()[3:], [(0, "replaced", "NEXT", "OLD")], "somebody really put it back")

    def test_one_serial_number_in_two_lengths(self):
        """Linux knows more letters than the tool of the RAID controller, and one that is no number says nothing."""
        whole = "ZL2P{:04}0000C123ABCD".format
        self.look_at(1, *((slot, whole(slot)[:8], "ok") for slot in range(4)))
        self.look_at(2, *((slot, whole(slot), "ok") for slot in range(4)))
        self.look_at(3, (0, whole(0)[:8], "failed"), (1, whole(2)[:8], "ok"), (2, whole(1), "ok"), (3, "N/A", "ok"))
        self.assertEqual(self.found(), [(0, "failed", "", whole(0))])
        self.look_at(4, (3, "ZL9NEW33", "ok"))
        self.assertEqual(self.found()[1:], [(3, "replaced", whole(3), "ZL9NEW33")])

    def test_disks_that_were_only_counted_in_another_order(self):
        self.look_at(1, (0, "A", "ok"), (1, "B", "ok"))
        self.look_at(2, (0, "B", "ok"), (1, "A", "ok"))
        self.assertEqual(self.found(), [])

    def test_since_when_somebody_looked(self):
        self.book.keep_disks([], 1)
        self.assertIsNone(self.book.disks_since())
        self.look_at(5, (0, "A", "ok"))
        self.look_at(9, (0, "A", "failed"))
        self.assertEqual(self.book.disks_since(), 5)

    def test_an_older_version_did_not_write_since_when(self):
        self.look_at(T0 + 5 * 86400, (0, "A", "failed"))
        self.book.write(lambda db: db.execute("DELETE FROM facts WHERE name = 'disks_since'"))
        for back in range(30):
            self.book.mark("storage", DAY - timedelta(days=back), True)
        self.look_at(T0 + 9 * 86400, (0, "A", "failed"))
        self.assertEqual(self.book.fact("disks_since"), T0 + 86400)


# What Slurm 22.05 really answers, with other names.
EVENTS = """c|n[1-3]||2026-11-10T08:00:00+0900|2026-11-10T10:00:00+0900||Cluster Registered TRES
c|n[1-2]||2026-11-10T10:00:00+0900|Unknown||Cluster Registered TRES
c||n1|2026-11-10T08:30:00+0900|2026-11-10T09:15:00+0900|DOWN*|disk | broken
c||n2|2026-11-10T09:00:00+0900|2026-11-10T09:30:00+0900|DRAIN|Low RealMemory (reported:2307 < 100.00% of configured:6000)
c||n2|2026-11-10T11:00:00+0900|Unknown|MAINT|
nonsense
"""
JOBS = """alice|lab|gpu|COMPLETED|1|16|billing=16,cpu=16,gres/gpu:a100=2,gres/gpu=2,node=1|2026-11-10T01:00:00+0900|2026-11-10T01:00:00+0900|2026-11-10T02:00:00+0900|2026-11-10T04:00:00+0900
alice|lab|cpu|CANCELLED by 1000|1|0||2026-11-10T01:00:00+0900|2026-11-10T01:00:00+0900|None|2026-11-10T03:00:00+0900
bob|lab|cpu|TIMEOUT|2|64|cpu=64,node=2|2026-11-08T01:00:00+0900|2026-11-08T01:00:00+0900|2026-11-09T22:00:00+0900|2026-11-10T01:00:00+0900
bob|lab|cpu|RUNNING|1|32|cpu=32,node=1|2026-11-10T20:00:00+0900|2026-11-10T22:00:00+0900|2026-11-10T23:00:00+0900|Unknown
bob|lab|cpu|PENDING|1|16||2026-11-10T20:00:00+0900|Unknown|Unknown|Unknown
broken line
"""
SHARES = """--------------------------------------------------------------------------------
Cluster Utilization 2026-11-10T00:00:00 - 2026-11-10T23:59:59
Usage reported in TRES Seconds
--------------------------------------------------------------------------------
Cluster|TRES Name|Allocated|Down|PLND Down|Idle|Planned|Reported
c|cpu|5086|3752|0|245998|38558|293394
c|gres/gpu|74|2328|0|193018|0|195420
"""


class Accounting(unittest.TestCase):
    def test_nodes_that_were_away(self):
        events, periods = ledger.read_events(EVENTS, SEOUL)
        self.assertEqual(events[0], ("n1", T0 + 8.5 * 3600, T0 + 9.25 * 3600, "DOWN*", "disk | broken"))
        found = ledger.slurm_minutes(DAY, SEOUL, periods, [dict(zip(("server", "since", "ended", "state", "reason"), event)) for event in events], T0 + 12.5 * 3600)
        self.assertEqual(sorted(found), ["n1", "n2", "n3"])
        self.assertEqual([found["n1"][field][8] for field in ledger.OF_SLURM], [30, 0, 30, 0])
        self.assertEqual([found["n2"][field][9] for field in ledger.OF_SLURM], [30, 30, 0, 0])
        self.assertEqual([found["n2"][field][11] for field in ledger.OF_SLURM], [0, 0, 0, 60])
        # Before the accounting began, after a node was taken away and after now, nobody knows anything.
        self.assertEqual((found["n1"]["usable"][7], found["n3"]["usable"][9], found["n3"]["usable"][10], found["n1"]["usable"][13]), (None, 60, None, None))
        self.assertEqual(found["n1"]["usable"][12], 30)

    def test_states(self):
        self.assertEqual([ledger.condition_of(state) for state in ("DOWN", "DRAIN", "DRAINED", "FAIL", "INVAL", "MAINT", "POWERED_DOWN", "DOWN+DRAIN", "REBOOT")], ["down", "drained", "drained", "drained", "drained", "planned", None, "down", "planned"])

    def test_the_jobs_of_a_day(self):
        found = ledger.sum_jobs(JOBS, T0, T0 + 86400, SEOUL)
        rows = {tuple(row[:4]): row[4:] for row in found["rows"]}
        self.assertEqual(rows["alice", "lab", "gpu", "completed"], [1, 7200, 16 * 7200, 2 * 7200, 3600, 1])
        self.assertEqual(rows["alice", "lab", "cpu", "cancelled"][:2], [1, 0])
        self.assertEqual(rows["bob", "lab", "cpu", "timeout"], [1, 7200, 64 * 3600, 0, 0, 0])  # Two of its three hours belong to the day before.
        self.assertEqual(rows["bob", "lab", "cpu", "running"], [0, 3600, 32 * 3600, 0, 3600, 1])  # It waited from when it was allowed to start.
        self.assertEqual((len(rows), found["waits"], found["lengths"]), (4, [0, 0, 2, 0, 0, 0], [0, 0, 2, 0, 0, 0]))
        self.assertEqual(found["cards"][2], [1, 16 * 7200])

    def test_what_slurm_gave_to_jobs(self):
        found = ledger.read_shares(SHARES)
        self.assertEqual((found["cpu"]["given"], found["gpu"]["all"], found["cpu"]["kept"]), (5086, 195420, 38558))
        self.assertEqual(ledger.read_shares("sreport: error"), {})

    def test_times(self):
        self.assertEqual(ledger.when("2026-11-10T00:00:00", SEOUL), T0)
        self.assertEqual(ledger.when("2026-11-09T15:00:00+0000", SEOUL), T0)
        self.assertEqual([ledger.when(text, None) for text in ("Unknown", "None", "", "2026-99-99T00:00:00")], [None] * 4)


class FillingIn(Book):
    def sources(self, **others):
        nothing = {"servers": list, "troubles": list, "storage": list, "disks": list, "graphs": lambda day: {}, "prometheus": lambda day: {}, "old_storage": lambda begin, end: {}, "slurm": self.slurm}
        return ledger.Sources(**{**nothing, **others})

    def slurm(self, command, _timeout):
        self.asked.append(command)
        if self.away:
            raise RuntimeError("Slurm accounting storage is disabled")
        return {"sacctmgr": EVENTS, "sacct": JOBS, "sreport": SHARES}[command[0]]

    def setUp(self):
        super().setUp()
        self.asked, self.away = [], False

    def test_day_after_day_back(self):
        prometheus = []
        past = ledger.Past(self.book, self.sources(prometheus=lambda day: prometheus.append(day) or {"n1": {"seen": [60.0] * 24, "up": [60.0] * 24}}))
        with mock.patch.object(ledger, "PAST_DAYS", 5):
            now = T0 + 86400 + 3 * 3600
            while past.step(now):
                pass
            self.assertEqual(prometheus, [DAY - timedelta(days=back) for back in range(5)])
            self.assertEqual(self.book.jobs(DAY, DAY)[DAY]["shares"]["cpu"]["given"], 5086)
            cells = next(cells for _, name, cells in self.book.hours(DAY, DAY) if name == "n1")
            self.assertEqual((cells["down"][8], cells["up"][8]), (30, 60))  # Slurm called it down, and it was on.
            self.assertFalse(ledger.Past(self.book, self.sources()).step(now))  # All of it is done, also after a restart.
            self.assertTrue(ledger.Past(self.book, self.sources()).step(now + 86400))

    def test_the_day_is_only_asked_for_when_slurm_has_summed_it_up(self):
        past = ledger.Past(self.book, self.sources())
        self.assertEqual(past._next(T0 + 86400 + 1800)[1], DAY - timedelta(days=1))
        self.assertEqual(past._next(T0 + 86400 + 3 * 3600)[1], DAY)

    def test_days_that_were_not_over_while_the_clock_was_ahead(self):
        """A server that starts with its clock some days ahead takes days for over that have only begun, until it has asked for the time."""
        asked = lambda: [command[command.index("-S") + 1][:10] for command in self.asked if command[0] == "sacct"]  # noqa: E731
        past, evening = ledger.Past(self.book, self.sources()), T0 + 18 * 3600
        with mock.patch.object(ledger, "PAST_DAYS", 4):
            while past.step(evening + 2 * 86400):
                pass
            self.assertIn(DAY.isoformat(), asked())
            self.asked.clear()
            while past.step(evening):
                pass
            self.assertLess(max(self.book.filled("jobs")), DAY.isoformat())
            self.assertNotIn(DAY.isoformat(), asked())
            while past.step(T0 + 86400 + 3 * 3600):
                pass
        self.assertEqual(asked().count(DAY.isoformat()), 1)

    def test_what_is_due_does_not_wait_for_a_time_that_was_wrong(self):
        keeper = ledger.Keeper(self.book, self.sources(storage=lambda: [{"place": "/home", "label": "home", "kind": "nfs", "total": 100, "used": 40}]))
        keeper.look(T0 + 400 * 86400)
        keeper.look(T0)
        self.assertEqual([one["used"] for one in self.book.storage(DAY, DAY)], [40])

    def test_without_accounting(self):
        self.away = True
        past = ledger.Past(self.book, self.sources())
        with mock.patch.object(ledger, "PAST_DAYS", 3):
            for _ in range(20):
                past.step(T0)
        self.assertEqual(self.book.fact("accounting"), {"ok": False, "why": "Slurm accounting storage is disabled"})
        self.assertEqual(self.book.jobs(DAY - timedelta(days=9), DAY), {})
        self.assertLessEqual(len(self.asked), 2)  # Not again and again.

    def test_a_night_and_a_weekend_without_accounting(self):
        """The database of Slurm was stopped just when its jobs were asked for. It still has them when it is back."""
        past = ledger.Past(self.book, self.sources(slurm=lambda command, timeout: self.slurm(command, timeout) if command[0] == "sacct" else ""))
        ended = lambda day: ledger.start_of(day + timedelta(days=1), self.book.zone)

        def night(now, hours):
            for quarter in range(4 * hours):
                past.step(now + 900 * quarter)

        with mock.patch.object(ledger, "PAST_DAYS", 30), mock.patch.object(ledger.Past, "KINDS", ("jobs",)):
            night(ended(DAY - timedelta(days=1)) + 3 * 3600, 12)
            before = self.book.filled("jobs")
            self.assertEqual(len(before), 30)
            self.away = True
            night(ended(DAY) + 3 * 3600, 60)
            self.assertLess(len(self.asked), 80)  # Now and then, not again and again.
            self.assertEqual(self.book.filled("jobs"), before)
            self.away = False
            night(ended(DAY + timedelta(days=2)) + 15 * 3600, 7)
            self.assertEqual(set(self.book.filled("jobs")) - set(before), {(DAY + timedelta(days=more)).isoformat() for more in range(3)})

    def test_a_day_that_is_too_much_is_given_up_in_the_end(self):
        def slurm(command, _timeout):
            if command[0] == "sacct" and f"{DAY:%Y-%m-%d}" in command[command.index("-S") + 1]:
                raise TimeoutError("too much")
            return self.slurm(command, _timeout)

        past = ledger.Past(self.book, self.sources(slurm=slurm))
        with mock.patch.object(ledger, "PAST_DAYS", 40), mock.patch.object(ledger.Past, "KINDS", ("jobs",)):
            for hour in range(3, 24 * 20):
                past.step(T0 + 86400 + 3600 * hour)
        self.assertIs(self.book.filled("jobs")[DAY.isoformat()], False)
        self.assertTrue(self.book.filled("jobs")[(DAY - timedelta(days=1)).isoformat()])

    def test_one_part_that_fails_does_not_stop_the_others(self):
        def broken():
            raise RuntimeError("x")

        keeper = ledger.Keeper(self.book, self.sources(servers=broken, storage=lambda: [{"place": "/home", "label": "home", "kind": "nfs", "total": 100, "used": 40}]))
        with self.assertLogs("uvicorn.error", "ERROR") as said:
            keeper.look(T0)
            keeper.look(T0 + 60)
        self.assertEqual(len(said.output), 1)
        self.assertEqual([one["used"] for one in self.book.storage(DAY, DAY)], [40])


class Clocks(unittest.TestCase):
    def test_a_day_with_23_hours(self):
        zone = ZoneInfo("Europe/Berlin")
        hours = ledger.hours_of(date(2026, 3, 29), zone)
        self.assertEqual((len(hours), hours[-1][1] - hours[0][0]), (24, 23 * 3600))
        self.assertEqual(datetime.fromtimestamp(hours[12][0], zone).hour, 12)


if __name__ == "__main__":
    unittest.main()
