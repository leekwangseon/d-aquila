"""Checks of the numbers kept for the graphs."""

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend import metrics_history as mh  # noqa: E402


NOW = 1_800_000_000  # A multiple of 300.


class HistoryTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "metrics.sqlite3"
        self.history = mh.History(self.path)
        self.addCleanup(self.history.close)

    def fill(self, start, seconds, value=lambda t: 10.0):
        for t in range(start, start + seconds, mh.INTERVAL):
            self.history.add({"cpu": value(t)}, now=t)

    def test_even_points_and_gaps(self):
        self.fill(NOW - 900, 300)
        self.fill(NOW - 300, 300, lambda t: 50.0)
        data = self.history.read(NOW - 1 - 900, NOW - 1, 60, now=NOW - 1)
        cpu = data["series"]["cpu"]
        self.assertEqual((data["step"], data["count"], len(cpu)), (15, 60, 60))
        self.assertEqual((cpu[0], cpu[30], cpu[-1]), (10.0, None, 50.0))

    def test_points_are_averages(self):
        self.fill(NOW - 3600, 3600, lambda t: 0.0 if t // 15 % 2 else 100.0)
        cpu = self.history.read(NOW - 1 - 3600, NOW - 1, 60, now=NOW - 1)["series"]["cpu"]
        self.assertEqual(set(cpu), {50.0})

    def test_long_ranges_use_five_minute_averages(self):
        self.fill(NOW - 3 * 86400, 3600)
        self.fill(NOW - 600, 615, lambda t: 80.0)
        data = self.history.read(NOW - 7 * 86400, NOW, 360, now=NOW)
        cpu = [value for value in data["series"]["cpu"] if value is not None]
        self.assertEqual(data["step"], 1800)
        self.assertEqual((cpu[0], cpu[-1]), (10.0, 80.0))

    def whole_days(self, start, days):
        """As fill() does, only at once."""
        db = self.history._open()
        db.executemany("INSERT INTO fine VALUES (?, ?)", ((t, '{"cpu": 20.0}') for t in range(start, start + days * 86400, mh.INTERVAL)))
        db.commit()

    def kept(self, table):
        return [t for (t,) in self.history._db.execute(f"SELECT t FROM {table} ORDER BY t")]

    def test_old_samples_go(self):
        self.fill(NOW - 5 * 86400, 600)
        self.whole_days(NOW - 86400 - 3600, 1)
        self.history._cleaned = 0
        self.history.add({"cpu": 1.0}, now=NOW - 3600)
        self.assertEqual((self.kept("fine")[0], len(self.kept("coarse"))), (NOW - 86400 - 3600, 2))

    def test_a_clock_that_was_ahead_for_a_moment_leaves_no_hole(self):
        self.fill(NOW, 600)
        self.fill(NOW + 9 * 3600, 60, lambda t: 99.0)
        self.fill(NOW + 600, 7200)
        self.assertEqual(self.kept("coarse"), list(range(NOW, NOW + 7800 - 300, 300)))
        self.assertEqual(set(self.history.read(NOW, NOW + 7200, 60, now=NOW + 7200)["series"]["cpu"]), {10.0})

    def test_a_clock_that_jumps_years_ahead_does_not_throw_everything_away(self):
        self.whole_days(NOW - 2 * 86400, 2)
        self.fill(NOW, 900)
        much_later = NOW + 20 * 365 * 86400
        for start in (much_later, much_later + 7200):  # The next look at what is too old comes after an hour.
            self.history._cleaned = 0
            self.fill(start, 60)
        self.assertLess(self.kept("fine")[0], NOW - 86400)
        self.assertIn(NOW + 300, self.kept("coarse"))
        self.whole_days(much_later + 10800, 1)
        self.history._cleaned = 0
        self.fill(much_later + 10800 + 86400, 15)
        self.assertGreater(self.kept("fine")[0], much_later - 1)  # Now it is believed.

    def test_single_servers_stand_by_themselves(self):
        """Some hundred of them would make every graph wait that does not show them."""
        many = {f"watts:n{number}": float(number) for number in range(400)}
        start = NOW - 600
        for t in range(start, NOW + 15, 15):
            self.history.add({"cpu": 10.0, **many}, now=t)
        self.assertEqual(set(self.history.read(start, NOW, now=NOW)["series"]), {"cpu"})
        self.assertEqual({key for _, row in self.history.rows(start) for key in row}, {"cpu"})
        self.assertEqual(set(self.history.at(start, 15, 10, now=NOW)), {"cpu"})
        found = self.history.at(start, 15, 10, now=NOW, of_servers=True)
        self.assertEqual((len(found), found["watts:n399"][1:], found["cpu"][1:]), (401, [399.0] * 9, [10.0] * 9))
        # The five minutes as well, for the graph of a month and for the report.
        month = self.history.at(NOW - 20 * 86400, 86400, 21, now=NOW, of_servers=True)
        self.assertEqual((month["watts:n7"][-1], month["cpu"][-1]), (7.0, 10.0))
        self.assertEqual([(t, len(row), row["watts:n7"]) for t, row in self.history.of_servers(start, NOW)], [(start, 401, 7.0), (start + 300, 401, 7.0)])

    def test_what_an_earlier_version_wrote_stays(self):
        """It had the single servers beside all the rest."""
        self.history.add({"cpu": 1.0}, now=NOW - 60)
        self.history._db.execute("INSERT INTO fine VALUES (?, ?)", (NOW - 30, '{"cpu": 3.0, "watts:n1": 200.0}'))
        self.history._db.commit()
        found = self.history.at(NOW - 45, 15, 4, now=NOW, of_servers=True)
        self.assertEqual((found["watts:n1"][1], found["cpu"][1]), (200.0, 3.0))

    def test_old_single_servers_go(self):
        self.history.add({"watts:n1": 5.0}, now=NOW - 5 * 86400)
        self.whole_days(NOW - 86400 - 3600, 1)
        self.history._cleaned = 0
        self.history.add({"watts:n1": 5.0}, now=NOW)
        self.assertEqual(self.history._db.execute("SELECT COUNT(*) FROM fine_servers").fetchone()[0], 1)

    def test_hours_are_kept_for_the_report(self):
        start = NOW // 3600 * 3600 - 7200
        for t in range(start, start + 7300, 60):
            self.history.add({"cpu": 10.0 if t < start + 3600 else 30.0, "watts:n1": 5.0}, now=t)
        self.assertEqual([(t - start, row) for t, row in self.history.hours(start, start + 9999)], [(0, {"cpu": 10.0}), (3600, {"cpu": 30.0})])
        self.assertEqual(self.history.of_servers(start, start + 300), [(start, {"cpu": 10.0, "watts:n1": 5.0})])
        # An installation from before has only the five minutes.
        self.history._db.execute("DROP TABLE hours")
        self.history._db.commit()
        self.history.close()
        again = mh.History(self.path)
        self.addCleanup(again.close)
        self.assertEqual([row["cpu"] for _, row in again.hours(start, start + 7200)], [10.0, 30.0])
        # So has one that somebody went back to for a while.
        again._db.execute("DELETE FROM hours WHERE t = ?", (start + 3600,))
        again._db.commit()
        again.close()
        third = mh.History(self.path)
        self.addCleanup(third.close)
        self.assertEqual([row["cpu"] for _, row in third.hours(start, start + 7200)], [10.0, 30.0])

    def test_survives_a_restart(self):
        self.fill(NOW - 60, 60)
        self.history.close()
        again = mh.History(self.path)
        self.addCleanup(again.close)
        self.assertIn(10.0, again.read(NOW - 900, NOW, 60, now=NOW)["series"]["cpu"])

    def test_values_that_are_not_numbers_are_left_out(self):
        self.history.add({"cpu": float("nan"), "memory": None, "load1": 1}, now=NOW)
        self.assertEqual(list(self.history.read(NOW - 900, NOW, 60, now=NOW)["series"]), ["load1"])

    def test_a_part_picked_in_a_graph(self):
        self.fill(NOW - 3 * 86400, 3600, lambda t: 30.0)
        self.fill(NOW - 7200, 7200, lambda t: 70.0)
        old = self.history.read(NOW - 3 * 86400, NOW - 3 * 86400 + 3600, 60, now=NOW)
        self.assertEqual((old["step"], set(old["series"]["cpu"]) - {None}), (300, {30.0}))
        new = self.history.read(NOW - 3600, NOW - 2700, 60, now=NOW)
        self.assertEqual((new["step"], set(new["series"]["cpu"]), new["count"]), (15, {70.0}, 60))

    def test_a_long_step_keeps_its_highest_value(self):
        """The mean of six hours says nothing of the ten minutes in which everything stood still."""
        begin = NOW - 20 * 86400
        self.history._open().executemany("INSERT INTO coarse VALUES (?, ?)", ((t, json.dumps({"cpu": 98.0 if t == begin + 600 else 10.0, "gpu_temp": 91.0 if t == begin + 900 else 50.0, "jobs_running": 3.0})) for t in range(begin, begin + 4 * 3600, 300)))
        found = self.history.read(begin - 3600, begin + 82800, 24, now=NOW)
        self.assertEqual((found["step"], round(found["series"]["cpu"][0], 1), found["peaks"]["cpu"][:5]), (3600, 17.3, [98.0, 10.0, 10.0, 10.0, None]))
        # A temperature is always the highest one, as on every other screen, and nobody needs the peak of what is only counted.
        self.assertEqual((found["series"]["gpu_temp"][:2], set(found["peaks"])), ([91.0, 50.0], {"cpu"}))

    def test_where_every_value_is_drawn_there_is_no_other_peak(self):
        self.fill(NOW - 900, 900)
        self.assertNotIn("peaks", self.history.read(NOW - 900, NOW, now=NOW))

    def test_since_when_there_are_records(self):
        self.assertIsNone(self.history.since())
        self.history.add({"cpu": 1.0}, now=NOW)
        self.assertEqual(self.history.since(), NOW)
        self.history._db.execute("INSERT INTO coarse VALUES (?, '{}')", (NOW - 30 * 86400,))
        self.assertEqual(self.history.since(), NOW - 30 * 86400)

    def test_no_graph_has_more_than_four_hundred_points(self):
        for span in (300, 86400, 3 * 86400, 7 * 86400, 30 * 86400, 92 * 86400):
            self.assertLessEqual(self.history.read(NOW - span, NOW, now=NOW)["count"], 400, span)

    def test_periods(self):
        self.assertEqual(mh.period("1h", None, None, NOW), (NOW - 3600, NOW))
        self.assertEqual(mh.period("nonsense", None, None, NOW), (NOW - 6 * 3600, NOW))
        self.assertEqual(mh.period("", NOW - 60, NOW + 999, NOW), (NOW - 300, NOW))
        begin, end = mh.period("", 0, 5, NOW)
        self.assertTrue(NOW - mh.COARSE_SECONDS <= begin < end <= NOW)

    def test_empty(self):
        self.assertEqual(self.history.read(NOW - 3600, NOW, now=NOW)["series"], {})
        self.assertEqual(self.history.at(NOW - 3600, 60, 60, now=NOW), {})

    def test_at_the_times_of_another_graph(self):
        self.fill(NOW - 900, 915, lambda t: float((t - NOW) // 15))
        # A point speaks of the minute before it.
        self.assertEqual(self.history.at(NOW - 120, 60, 3, now=NOW)["cpu"], [-9.5, -5.5, -1.5])

    def test_no_holes_between_five_minute_averages(self):
        self.fill(NOW - 3 * 86400, 3600, lambda t: 30.0)
        for step in (15, 135, 600):
            cells = self.history.at(NOW - 3 * 86400 + 600, step, 1800 // step, now=NOW)["cpu"]
            self.assertEqual((len(cells), set(cells)), (1800 // step, {30.0}), step)


class SamplerTests(unittest.TestCase):
    def test_rates_need_two_readings(self):
        sampler = mh.ServerSampler()
        self.assertNotIn("cpu", sampler.read())
        sum(range(3_000_000))
        second = sampler.read()
        self.assertTrue(0 <= second["cpu"] <= 100)
        self.assertGreaterEqual(second["net_rx"], 0)

    def test_memory_is_not_rounded(self):
        with mock.patch.object(mh.psutil, "virtual_memory", return_value=mock.Mock(total=1000, available=983.57)):
            self.assertAlmostEqual(mh.memory_percent(), 1.643)


@unittest.skipUnless(sys.platform == "linux", "Windows knows only whole disks")
class DiskTests(unittest.TestCase):
    """A disk counts once, whatever lies on it."""

    def counted(self, there, real=()):
        with tempfile.TemporaryDirectory() as name:
            for disk in there:
                (Path(name) / disk).mkdir()
            for disk in real:
                (Path(name) / disk / "device").mkdir()
            count = mock.Mock(read_bytes=10, write_bytes=7, read_count=2, write_count=1)
            with mock.patch.object(mh, "BLOCKS", Path(name)), mock.patch.object(mh.psutil, "disk_io_counters", return_value={disk.replace("!", "/"): count for disk in [*there, "sda1", "nvme0n1p2"]}):
                return mh.disk_counters()["read_bytes"]

    def test_volumes_and_parts_lie_on_disks(self):
        self.assertEqual(self.counted(["sda", "nvme0n1", "cciss!c0d0", "dm-0", "dm-1", "md127", "loop0", "zram0"], real=["sda", "nvme0n1", "cciss!c0d0"]), 30)

    def test_a_server_whose_disk_comes_over_the_network(self):
        self.assertEqual(self.counted(["rbd0", "loop0", "dm-0"]), 10)
        self.assertEqual(self.counted([]), 0)

    def test_no_disk_at_all(self):
        with mock.patch.object(mh.psutil, "disk_io_counters", return_value=None):
            self.assertEqual(mh.disk_counters(), {"read_bytes": 0, "write_bytes": 0, "read_count": 0, "write_count": 0})


class RecentTests(unittest.TestCase):
    """The numbers of the last seconds, for the page of this server."""

    def setUp(self):
        self.now, self.slept, self.counted = 100.0, [], {"cpu_total": 0.0, "cpu_idle": 0.0, "net_rx": 0, "net_tx": 0, "disk_read": 0, "disk_write": 0}
        self.recent = mh.Recent()
        for target, name, value in (
            (mh.time, "monotonic", lambda: self.now), (mh.time, "sleep", self.later), (mh, "server_counters", lambda: dict(self.counted)),
        ):
            patch = mock.patch.object(target, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def later(self, seconds, busy=0.01):
        """48 processors, and a part of one of them has something to do."""
        self.slept.append(seconds)
        self.now += seconds
        self.counted["cpu_total"] += 48 * seconds
        self.counted["cpu_idle"] += 48 * seconds * (1 - busy)
        self.counted["net_rx"] += 1000 * seconds

    def test_the_first_visitor_waits_a_moment(self):
        found = self.recent.rates()
        self.assertEqual(self.slept, [0.2])
        self.assertAlmostEqual(found["cpu"], 1)
        self.assertAlmostEqual(found["net_rx"], 1000)

    def test_nobody_waits_after_that(self):
        self.recent.look()
        self.later(10, busy=0.0004)
        self.slept.clear()
        self.assertAlmostEqual(self.recent.rates()["cpu"], 0.04)
        self.later(2, busy=0.0004)  # Two seconds are not enough, so this counts from the first look.
        self.assertAlmostEqual(self.recent.rates()["net_rx"], 1000)
        self.assertEqual(self.slept, [2])

    def test_an_old_look_says_nothing_about_now(self):
        self.recent.look()
        self.later(3600, busy=0.5)
        self.slept.clear()
        self.assertAlmostEqual(self.recent.rates()["cpu"], 1)
        self.assertEqual(self.slept, [0.2])


if __name__ == "__main__":
    unittest.main()
