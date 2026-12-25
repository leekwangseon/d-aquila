"""What D-aquila does when nothing new comes: a program that was removed, a clock that is wrong, an answer that got old, a disk that is not there any more."""

import math
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from fastapi import HTTPException

from backend import alerts, d_aquila, sight

DAY = 86400
AWAY = HTTPException(status_code=503, detail="gone")


class WithWatcher(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.replace(d_aquila, "IS_WINDOWS", False)
        self.replace(d_aquila, "session_user", lambda cookie: "admin")
        self.replace(d_aquila, "require_permission", mock.Mock())
        self.replace(d_aquila, "audit", mock.Mock())
        self.restart()

    def replace(self, where, name, value):
        patch = mock.patch.object(where, name, value)
        patch.start()
        self.addCleanup(patch.stop)

    def restart(self):
        """D-aquila starts again, with what it wrote down."""
        if hasattr(self, "book"):
            self.book.save()
        self.replace(d_aquila, "WATCHER", alerts.Watcher(self.folder, [], dict, lambda: alerts.Writer("Demo")))
        self.book, self.seen = d_aquila.WATCHER.problems, d_aquila.WATCHER.problems.seen


class SlurmThatIsAway(WithWatcher):
    def setUp(self):
        super().setUp()
        self.commands = ["host"]
        self.replace(d_aquila.slurm_jobs, "clients", lambda: self.commands)

    def look(self, nodes, now=1_000_000.0):
        found = alerts.Findings()
        with mock.patch.object(d_aquila, "slurm_node_rows", side_effect=[nodes]), mock.patch.object(d_aquila.time, "time", return_value=now):
            rows, quiet = d_aquila.look_at_slurm(found)
        self.book.update(found, now)
        return found, quiet

    @staticmethod
    def node(name, state="IDLE"):
        return {"name": name, "hostname": name, "addr": name, "state": state, "reason": ""}

    def test_who_slept_is_still_known_after_a_restart(self):
        self.look([self.node("n1"), self.node("n2", "IDLE+POWERED_DOWN"), self.node("n3", "MAINT")])
        self.assertEqual(self.look(AWAY)[1], {"n2", "n3"})
        self.restart()
        self.assertEqual(self.look(AWAY)[1], {"n2", "n3"})
        self.look([self.node("n1"), self.node("n2"), self.node("n3", "MAINT")])
        self.assertEqual(self.look(AWAY)[1], {"n3"})

    def test_it_was_removed(self):
        """Its commands are gone for a whole day. The alarm ends, and those of its nodes with it."""
        self.look([self.node("n1", "DOWN")])
        self.commands = []
        for hour in range(24):
            self.assertEqual([item.key for item in self.look(AWAY, 1_000_000.0 + hour * 3600)[0].bad], ["slurm.down:slurm"], hour)
        self.restart()  # That does not begin the day again.
        self.assertEqual(self.look(AWAY, 1_000_000.0 + DAY)[0].bad, [])
        self.assertEqual(([key for key, item in self.book.items.items() if not item.get("ended")], self.seen & {"slurm"}), ([], set()))
        self.look([self.node("n1")])
        self.assertIn("slurm", self.seen)

    def test_the_controller_is_off_for_a_week(self):
        self.look([self.node("n1")])
        for day in range(8):
            self.assertEqual([item.key for item in self.look(AWAY, 1_000_000.0 + day * DAY)[0].bad], ["slurm.down:slurm"], day)

    def test_the_commands_are_on_a_storage_that_is_away(self):
        self.look([self.node("n1")])
        self.commands = []
        lost = alerts.Problem("storage.down", "share nas01:/opt", "nas01:/opt 저장소 응답 없음")
        for day in range(3):
            self.book.update(alerts.Findings(bad=[lost]), 1_000_000.0 + day * DAY)
            found, _ = self.look(AWAY, 1_000_000.0 + day * DAY)
            self.assertEqual([item.key for item in found.bad], ["slurm.down:slurm"], day)

    def test_a_clock_that_went_back(self):
        self.look([self.node("n1")])
        self.commands = []
        self.look(AWAY, 9_000_000.0)
        self.assertTrue(self.look(AWAY, 1_000_000.0)[0].bad)
        self.assertTrue(self.look(AWAY, 1_000_000.0 + DAY / 2)[0].bad)
        self.assertFalse(self.look(AWAY, 1_000_000.0 + DAY + 1)[0].bad)

    def test_somebody_says_that_it_is_not_used_any_more(self):
        forget = lambda name: d_aquila.forget_program(d_aquila.ProgramRequest(name=name), "")  # noqa: E731
        for state in ("never there", "answers"):
            with self.assertRaises(HTTPException) as refused:
                forget("slurm")
            self.assertEqual(refused.exception.status_code, 409, state)
            self.look([self.node("n1", "DOWN")])
        self.look(AWAY)
        self.assertEqual(forget("slurm"), {"forgotten": "slurm"})
        with self.assertRaises(HTTPException):
            forget("slurm")  # Two people at once.
        self.assertEqual(self.look(AWAY)[0].bad, [])
        self.assertEqual([key for key, item in self.book.items.items() if not item.get("ended")], [])

    def test_a_prometheus_of_somebody_else(self):
        self.seen.add("prometheus")
        self.book.items["target.down:prometheus"] = {"since": 1.0}
        for collects, answer in ((True, 409), (False, None)):
            with mock.patch.object(d_aquila, "MODE", mock.Mock(collects=collects)):
                try:
                    d_aquila.forget_program(d_aquila.ProgramRequest(name="prometheus"), "")
                    status = None
                except HTTPException as exc:
                    status = exc.status_code
            self.assertEqual(status, answer)
        self.assertNotIn("prometheus", self.seen)


class ClocksOfServers(unittest.TestCase):
    """A server writes down when it looked at its disks, by its own clock."""

    def ask(self, wrong, silent_since=0.0):
        now = time.time()

        def answer(query):
            if query.startswith("node_time_seconds"):
                return [{"metric": {"instance": "oss01:9100"}, "value": wrong}]
            labels = {"instance": "oss01:9100"}
            return [
                {"metric": {**labels, "__name__": "d_aquila_disks_read_seconds"}, "value": now + wrong - silent_since},
                {"metric": {**labels, "__name__": "d_aquila_disk", "shelf": "s", "bay": "0", "slot": "0", "serial": "ZZDUMMY0", "state": "ok", "why": ""}, "value": 1.0},
            ]

        last = {}
        with mock.patch.object(d_aquila, "hardware_names", return_value={}), mock.patch.object(d_aquila, "own_disks", return_value=[]), mock.patch.object(d_aquila, "prom_series_value", side_effect=answer):
            d_aquila.disks_of_servers(last)
        rows, = last.values()
        return round(now - next(row["value"] for row in rows if row["metric"]["__name__"].endswith("read_seconds")))

    def test_the_age_of_the_news(self):
        for wrong in (0.0, 5.0, -3600.0, 3600.0, 400 * DAY):
            for since in (0.0, 1800.0):
                self.assertAlmostEqual(self.ask(wrong, since), since, delta=6, msg=(wrong, since))


class WhatNobodySees(WithWatcher):
    def ages(self, **ages):
        self.book.update(sight.judge(ages, self.now, str), self.now)
        return sorted(key for key, item in self.book.items.items() if item["opened"] and not item.get("ended"))

    def test_after_a_while_it_is_told(self):
        self.now = 1000.0
        self.assertEqual(self.ages(lustre=0), [])
        for minute in range(1, 40):
            self.now = 1000.0 + 60 * minute
            told = self.ages(lustre=60 * minute, disks=10)
            self.assertEqual(told, ["aquila.trouble:sight lustre weak"] if minute >= 15 else [], minute)
        self.assertFalse(alerts.is_urgent("aquila.trouble:sight lustre weak"))
        for minute in range(1, 6):
            self.now += 60
            told = self.ages(lustre=5)
        self.assertEqual(told, [])

    def test_a_slow_answer_ends_nothing_and_begins_nothing(self):
        found = sight.judge({"disks": 500, "somebody else": 9999}, 1000.0, str)
        self.assertEqual((found.bad, found.good), ([], set()))

    def last_seen(self, **ages):
        """Which of them are older than the alarm wants, when D-aquila runs for an hour."""
        now = time.monotonic()
        self.replace(d_aquila, "STARTED", now - 3600)
        self.replace(d_aquila, "server_has", lambda name: True)
        for name, look in d_aquila.LOOKS.items():
            self.replace(look, "seen", now - ages.get(name, 0))
        for name in ("DISKS", "PARTS"):
            answer = d_aquila.InTime(list, [])
            answer._told = now - ages.get(name, 0)
            self.replace(d_aquila, name, answer)
        self.replace(d_aquila, "SPACES", {"at": now - ages.get("SPACES", 0)})
        self.replace(d_aquila, "STORAGE_SEEN", {"at": now - ages.get("STORAGE", 0)})
        return sorted(name for name, age in d_aquila.last_seen().items() if age >= sight.PATIENCE)

    def test_what_counts_as_seen(self):
        old = 3000
        self.replace(d_aquila, "STORAGE_KNOWN", {"filesystems": {"scratch": {}}})
        self.assertEqual(self.last_seen(), [])
        self.assertEqual(self.last_seen(servers=old), ["servers"])
        self.assertEqual(self.last_seen(DISKS=old, PARTS=old), ["disks", "parts"])
        self.assertEqual(self.last_seen(STORAGE=old), ["lustre"])
        self.assertEqual(self.last_seen(SPACES=old), [])  # Here is no Prometheus.
        self.seen.add("prometheus")
        self.assertEqual(self.last_seen(SPACES=old), ["spaces"])
        self.book.items["target.down:prometheus"] = {"since": 1.0}
        self.assertEqual(self.last_seen(SPACES=old), [])  # That it does not answer at all is told already.
        self.book.items[alerts.DISKS_SILENT.key] = {"since": 1.0}
        self.assertEqual(self.last_seen(space=old), [])

    def test_what_could_never_be_seen(self):
        """A server where lctl never says how the servers of the storage are. Nothing broke, so nobody is woken up."""
        self.replace(d_aquila, "STORAGE_KNOWN", {"filesystems": {"scratch": {}}})
        self.assertEqual(self.last_seen(STORAGE=math.inf), [])
        self.last_seen()
        self.restart()
        self.last_seen()
        self.assertEqual(self.last_seen(STORAGE=math.inf), ["lustre"])

    def test_a_look_that_fails_has_not_seen(self):
        look = alerts.Look(mock.Mock(side_effect=[alerts.Findings(), ValueError("x")]))
        look.seen = 0
        look._work()
        self.assertGreater(look.seen, 0)
        look.seen = 0
        with self.assertLogs(alerts.log, "ERROR"):
            look._work()
        self.assertEqual(look.seen, 0)


class OldAnswers(WithWatcher):
    def setUp(self):
        super().setUp()
        self.boxes = [{"id": "me5-1/0", "name": "me5-1", "called": "me5-1", "host": "", "inside": False, "slots": [
            {"slot": 0, "state": "ok", "serial": "ZZDUMMY0", "model": "", "group": "", "why": "", "heat": 30, "percent": None},
            {"slot": 1, "state": "failed", "serial": "ZZDUMMY1", "model": "", "group": "", "why": "쓰기 오류 12번", "heat": None, "percent": None, "gone": True},
            {"slot": 2, "state": "empty", "serial": "", "model": "", "group": "", "why": "", "heat": None, "percent": None},
        ]}]
        self.answer = d_aquila.InTime(mock.Mock(side_effect=AWAY), self.boxes)
        self.replace(d_aquila, "DISKS", self.answer)
        self.replace(d_aquila, "rack_layout", lambda: ([], [], [], {}))

    def test_disks_that_nobody_looked_at_for_long(self):
        self.answer._told = time.monotonic() - 200
        self.assertEqual([bay["state"] for bay in d_aquila.disks_view()[0]["slots"]], ["ok", "failed", "empty"])
        self.assertNotIn("unseen", d_aquila.disks_in_short())
        self.answer._told = time.monotonic() - 400
        bays = d_aquila.disks_view()[0]["slots"]
        self.assertEqual([bay["state"] for bay in bays], ["unknown", "unknown", "empty"])
        self.assertRegex(bays[1]["why"], r"부터 새 소식 없음 · 쓰기 오류 12번 \(그 전 상태\)$")
        self.assertEqual((bays[1]["gone"], self.boxes[0]["slots"][1]["state"]), (False, "failed"))
        self.assertTrue(d_aquila.disks_in_short()["unseen"])
        found = d_aquila.look_at_bays()
        self.assertEqual((found.bad, {key for key in found.good if ":2" not in key}), ([], set()))  # It neither begins nor ends anything.
        self.boxes[0]["slots"][0]["lost"] = self.boxes[0]["slots"][1]["lost"] = "gone"  # Neither does what concerns the whole box.
        self.assertEqual(d_aquila.look_at_bays().bad, [])

    def test_parts_that_nobody_looked_at_for_long(self):
        answer = d_aquila.InTime(mock.Mock(side_effect=AWAY), [{"name": "n1", "old": False, "kinds": {"fan": {"count": 4}}, "parts": {}, "troubles": []}])
        self.replace(d_aquila, "PARTS", answer)
        for age, old in ((200, False), (400, True)):
            answer._told = time.monotonic() - age
            self.assertEqual((d_aquila.parts_view(0)[0]["old"], d_aquila.parts_in_short().get("unseen", False)), (old, old))


class BaysThatStayEmpty(WithWatcher):
    """The whole way: an array lists two disks less, and somebody says that this is on purpose."""

    def setUp(self):
        super().setUp()
        self.listed = {0, 1, 2, 3}
        self.replace(d_aquila, "DISKS_KNOWN", {})
        self.replace(d_aquila, "DISKS_SAVED", {"states": ""}) if isinstance(d_aquila.DISKS_SAVED, dict) else None
        self.replace(d_aquila, "DISKS_PATH", self.folder / "disks.json")
        self.replace(d_aquila, "DISKS", d_aquila.InTime(d_aquila.read_disks, None))
        self.replace(d_aquila, "rack_layout", lambda: ([], [], [], {}))
        self.replace(d_aquila, "ARRAYS", mock.Mock(boxes=self.array))
        self.replace(d_aquila, "BOARD_DISKS", mock.Mock(boxes=list))
        self.replace(d_aquila, "ASKED_ARRAYS", mock.Mock())
        self.replace(d_aquila, "ASKED_BOARDS", mock.Mock())
        self.replace(d_aquila, "disks_of_servers", lambda last: [])
        self.now = time.time()

    def array(self):
        disks = d_aquila.disks
        bays = [disks.make_bay(slot, "ok", model="X", serial=f"ZZDUMMY{slot}") if slot in self.listed else disks.make_bay(slot, "empty") for slot in range(4)]
        return [disks.make_box("me5-1/0", "array", self.now, bays, disks.shape_of("DELL", "ME5084", 4), vendor="DELL", model="ME5084")]

    def bays(self, later=0.0):
        self.now += later
        for _ in range(2):  # One look may be under way already.
            d_aquila.DISKS.take(5)
        return [(bay["state"], bay.get("gone", False)) for bay in d_aquila.disks_view()[0]["slots"]]

    def empty(self, *slots, box="me5-1/0"):
        return d_aquila.keep_bays_empty(d_aquila.EmptyBays(box=box, slots=list(slots)), "")

    def test_somebody_took_them_out(self):
        self.assertEqual(self.bays(), [("ok", False)] * 4)
        self.listed = {0, 3}
        self.assertEqual(self.bays(600), [("ok", False), ("failed", True), ("failed", True), ("ok", False)])
        for slots, box in (([0], "me5-1/0"), ([99, -1], "me5-1/0"), ([1], "somewhere else")):
            with self.assertRaises(HTTPException) as refused:
                self.empty(*slots, box=box)
            self.assertEqual(refused.exception.status_code, 409)
        self.assertEqual(self.empty(1, 0), {"slots": [1]})  # The first one is there, so nothing is said about it.
        self.assertEqual(self.bays(), [("ok", False), ("empty", False), ("failed", True), ("ok", False)])
        with self.assertRaises(HTTPException):
            self.empty(1)
        self.listed = {0, 1, 3}
        self.assertEqual(self.bays(60)[1], ("ok", False))
        self.listed = {0, 3}
        self.assertEqual(self.bays(600)[1], ("failed", True))  # A new disk is missed again.


if __name__ == "__main__":
    unittest.main()
