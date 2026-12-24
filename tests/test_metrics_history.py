"""Checks of the numbers kept for the graphs."""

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

    def test_old_samples_go(self):
        self.fill(NOW - 3 * 86400, 600)
        self.history._cleaned = 0
        self.history.add({"cpu": 1.0}, now=NOW)
        fine = self.history._db.execute("SELECT COUNT(*) FROM fine").fetchone()[0]
        coarse = self.history._db.execute("SELECT COUNT(*) FROM coarse").fetchone()[0]
        self.assertEqual((fine, coarse), (1, 2))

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
