"""Checks of the tasks that have to say when they are done."""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from backend import tasks


NOW = 1_800_000_000.0
MINUTE, HOUR, DAY = 60, 3600, 86400


def write(path, text):
    path.write_text(text, encoding="utf-8")
    return True


class Heard(unittest.TestCase):
    zone = timezone.utc

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "tasks.json"
        self.rows = [self.task("backup"), self.task("copy", urgent=False)]
        self.start()

    def task(self, name, **more):
        return {"id": name, "name": name, "every": 24, "late": 60, "urgent": True, "key": tasks.fingerprint(f"key of {name}"), **more}

    def start(self):
        self.tasks = tasks.Tasks(lambda: self.rows, self.path, write, lambda: self.zone)

    def came(self, name="backup", code="0", now=NOW):
        return self.tasks.came(f"key of {name}", code, now)

    def state(self, now, name="backup"):
        return next(row["state"] for row in self.tasks.rows(now) if row["id"] == name)

    def judge(self, now, known=()):
        return tasks.judge(self.tasks.rows(now), known, lambda when: f"{(when - NOW) / HOUR:g}h")

    def test_one_that_was_never_heard_is_no_trouble(self):
        found = self.judge(NOW)
        self.assertEqual((self.state(NOW), found.bad, found.good), ("new", [], set()))

    def test_nothing_comes_in_time(self):
        self.came()
        self.assertEqual([self.state(NOW + hours * HOUR) for hours in (0, 24, 25, 25.1)], ["ok", "ok", "ok", "late"])
        problem, = self.judge(NOW + 26 * HOUR).bad
        self.assertEqual((problem.key, problem.title, problem.detail, problem.since), ("task.late:backup", "backup 정기 작업 소식 없음", "25h까지 와야 할 신호가 오지 않았습니다. 마지막 신호는 0h에 왔습니다.", NOW + 25 * HOUR))
        self.came(now=NOW + 26 * HOUR)
        self.assertIn("task.late:backup", self.judge(NOW + 26 * HOUR).good)

    def test_a_task_that_failed(self):
        self.came("copy", "3")
        self.came("copy", "3", NOW + DAY)
        problem, = self.judge(NOW + DAY).bad
        self.assertEqual((problem.key, problem.detail, problem.since), ("task.failed:copy weak", "24h에 실패했다는 신호가 왔습니다. 종료 코드는 3입니다.", NOW))
        self.came("copy", "$?", NOW + 2 * DAY)  # Somebody made a mistake in the line. It is no success.
        self.assertEqual(self.judge(NOW + 2 * DAY).bad[0].detail, "48h에 실패했다는 신호가 왔습니다.")
        self.came("copy", "0", NOW + 3 * DAY)
        self.assertEqual(self.judge(NOW + 3 * DAY).bad, [])

    def test_a_key_that_nobody_has(self):
        self.assertFalse(self.tasks.came("something", "0", NOW))
        self.assertFalse(self.tasks.came(self.rows[0]["key"], "0", NOW))  # What stands in the settings opens nothing.
        self.assertFalse(self.path.exists())

    def test_what_is_counted_for_the_reports(self):
        for second in range(4):
            self.came(now=NOW + second)  # It calls again and again.
        self.came(code="1", now=NOW + 4)
        self.came(code="1", now=NOW + 60)
        self.assertEqual((self.tasks.counted(), self.tasks.counted()), ({"backup": [3, 2]}, {}))

    def test_one_that_calls_without_end_does_not_keep_the_disk_busy(self):
        written = []
        self.tasks.save = lambda path, text: written.append(json.loads(text)) or write(path, text)
        for call in range(201):
            self.came(code=str(call % 2), now=NOW + call / 50)  # Each time with another code, so none is the same as the one before.
        self.assertEqual((len(written), self.state(NOW + 4)), (1, "ok"))
        self.came(code="7", now=NOW + 4.5)
        self.came("copy", now=NOW + 4.5)  # Another task does not wait for this one, and takes along what is there.
        self.assertEqual([len(written), written[-1]["backup"]["code"], written[-1]["copy"]["code"]], [2, 7, 0])
        # What came last is on the disk soon, also when nothing comes any more.
        self.came(code="0", now=NOW + 4.8)
        self.assertEqual((self.state(NOW + 5), len(written)), ("ok", 2))
        self.assertEqual((self.state(NOW + 30), self.state(NOW + 60), len(written)), ("ok", "ok", 3))
        self.start()
        self.assertEqual(self.state(NOW + 60), "ok")
        self.came(code="1", now=NOW + 60)  # One by itself is written at once.
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8"))["backup"]["code"], 1)
        self.came(now=NOW + 61)
        self.tasks.settle()  # D-aquila goes off.
        self.start()
        self.assertEqual(self.state(NOW + 61), "ok")

    def test_a_restart_forgets_nothing(self):
        self.came(code="2")
        self.came("copy")
        self.start()
        self.assertEqual((self.state(NOW + HOUR), self.state(NOW + HOUR, "copy")), ("failed", "ok"))
        self.rows = self.rows[:1]
        self.tasks.forget()
        self.assertEqual(set(json.loads(self.path.read_text(encoding="utf-8"))), {"backup"})
        self.path.write_text("[1, 2", encoding="utf-8")
        self.start()
        self.assertEqual(self.state(NOW), "new")

    def test_what_may_have_come_while_d_aquila_was_off(self):
        self.came()
        for begin, end, after, state in (
            (23.5, 24.5, 26, "ok"), (23.5, 24.5, 49.1, "late"),  # It was to come at 24. The next one is expected again.
            (10, 11, 25.1, "late"),  # Long before that.
            (26, 27, 27, "late"),  # It was too late already.
            (20, 24 * 7 + 5, 24 * 7 + 6, "ok"), (20, 24 * 7 + 5, 24 * 8 + 1.1, "late"), (23.8, 23.9, 26, "ok"),  # It is not always as quick as the last time.
        ):
            with self.subTest(begin=begin, end=end, after=after):
                self.start()
                self.tasks.was_away(NOW + begin * HOUR, NOW + end * HOUR)
                self.tasks.was_away(NOW, NOW + 1000 * DAY)  # Only once after a start.
                self.assertEqual(self.state(NOW + after * HOUR), state)
                self.came(now=NOW)
                self.came(code="1", now=NOW + 1)
                self.came(now=NOW)

    def test_what_was_late_already_stays_late_after_a_restart(self):
        for late in (60, 180, 1440):
            self.rows = [self.task("backup", late=late)]
            self.came(now=NOW)
            self.came(code="1", now=NOW + 1)
            self.came(now=NOW)
            for begin in (72.49, 96.2, 97):
                with self.subTest(late=late, begin=begin):
                    self.start()
                    self.tasks.was_away(NOW + begin * HOUR, NOW + (begin + 0.01) * HOUR)
                    self.assertEqual(self.state(NOW + (begin + 0.02) * HOUR), "late")
        # Within the time that it may be late it can have come just then.
        self.start()
        self.tasks.was_away(NOW + 47 * HOUR, NOW + 47.1 * HOUR)
        self.assertEqual(self.state(NOW + 48.1 * HOUR), "ok")

    def test_the_night_when_summer_time_ends(self):
        self.zone = zone = ZoneInfo("Europe/Berlin")
        at = lambda day, hour=3, minute=30, month=10: datetime(2026, month, day, hour, minute, tzinfo=zone).timestamp()
        self.rows = [self.task("backup", late=10), self.task("copy", every=6, late=10), self.task("often", every=1, late=10), self.task("weekly", every=168, late=10)]
        for name, last, turn in (("backup", at(24), at(25)), ("copy", at(25, 0), at(25, 6)), ("often", at(24), at(24, 4)), ("weekly", at(20), at(27)), ("backup", at(28, month=3), at(29, 4, month=3)), ("backup", at(1), at(2))):
            with self.subTest(name=name, last=last):
                self.came(name, now=last)
                self.assertEqual([self.state(turn + minutes * 60, name) for minutes in (9, 11)], ["ok", "late"])
        # And a restart just then: the one of that night may have come, so the next one counts.
        self.came(now=at(24))
        self.start()
        self.tasks.was_away(at(25) - 60, at(25) + 60)
        self.assertEqual([self.state(at(26) + minutes * 60) for minutes in (9, 11)], ["ok", "late"])

    def test_another_rule_begins_when_somebody_chooses_it(self):
        def change(hours, **more):
            new = {**self.rows[0], **more}
            self.tasks.changed(self.rows[0], new, NOW + hours * HOUR)
            self.rows[0] = new

        self.came()
        change(20, every=1)
        self.assertEqual([self.state(NOW + hours * HOUR) for hours in (20, 21.9, 22.1)], ["ok", "ok", "late"])
        change(23, late=30)  # By both it is late, and only a signal ends that.
        change(23, urgent=False)
        self.assertEqual(self.state(NOW + 23 * HOUR), "late")
        self.start()
        change(23, every=168)
        self.assertEqual([self.state(NOW + hours * HOUR) for hours in (23, 23 + 168, 23 + 169)], ["ok", "ok", "late"])
        self.came(now=NOW + 24 * HOUR)
        change(30, name="other")
        self.assertEqual(self.tasks.rows(NOW + 30 * HOUR)[0]["until"], NOW + (24 + 168.5) * HOUR)
        self.rows.append(self.task("new"))
        self.tasks.changed(self.rows[-1], {**self.rows[-1], "every": 1}, NOW)
        self.assertEqual(self.state(NOW, "new"), "new")

    def test_a_task_that_was_taken_off_the_list(self):
        self.came()
        found = self.judge(NOW, ["task.late:backup", "task.failed:gone weak", "task.late:gone"])
        self.assertLessEqual({"task.failed:gone weak", "task.late:gone", "task.late:backup weak"}, found.gone)
        self.assertNotIn("task.late:backup", found.gone)

    def test_a_clock_that_was_put_back(self):
        self.came(now=NOW + 400 * DAY)
        self.assertEqual((self.state(NOW), self.state(NOW + 26 * HOUR)), ("ok", "ok"))
        self.came(now=NOW)
        self.assertEqual(self.state(NOW + 26 * HOUR), "late")


if __name__ == "__main__":
    unittest.main()
