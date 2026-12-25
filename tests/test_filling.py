"""Checks of the storage that many servers share: which one that is, what the graph keeps of it, and in how many days it is full."""

from __future__ import annotations

import tempfile
import time
import unittest
from datetime import date, timedelta, timezone
from pathlib import Path
from unittest import mock

from fastapi import HTTPException
from fastapi.testclient import TestClient

from backend import d_aquila, filling, ledger, metrics_history


TODAY = date(2026, 11, 10)
MOUNTS = """/dev/sda2 / xfs rw 0 0
systemd-1 /home autofs rw 0 0
10.0.0.5:/home /home nfs4 rw 0 0
/dev/sdb1 /data xfs rw 0 0
10.0.0.6:/big /big\\040files nfs rw 0 0
"""


def disk(place, percent=50.0, kind=""):
    used = int(10 * percent)
    return {"label": place, "mountpoint": place, "device": "", "fstype": kind,
            "total_bytes": 1000, "used_bytes": used, "free_bytes": 1000 - used, "usage_percent": percent}


class WhatIsShared(unittest.TestCase):
    def test_what_is_mounted_where(self):
        kinds = filling.kinds_of_mounts(MOUNTS)
        self.assertEqual(kinds, {"/": "xfs", "/home": "nfs4", "/data": "xfs", "/big files": "nfs"})
        self.assertEqual(filling.kind_of(disk("/home"), kinds), "nfs4")
        self.assertEqual(filling.kind_of(disk("/scratch", kind="lustre"), kinds), "lustre")
        self.assertEqual(filling.kind_of(disk("/gone"), kinds), "")

    def test_nothing_to_read(self):
        self.assertEqual(filling.kinds_of_mounts(""), {})
        self.assertEqual(filling.kinds_of_mounts("odd\n\nx y\n"), {})


class DaysLeft(unittest.TestCase):
    def left(self, full_in, ago=0):
        return filling.days_left([{"place": "/home", "last_day": (TODAY - timedelta(days=ago)).isoformat(), "full_in": full_in}], TODAY).get("/home")

    def test_the_days_that_passed_are_gone(self):
        self.assertEqual((self.left(40), self.left(40, 1), self.left(40, 2), self.left(1, 2)), (40, 39, 38, 0))

    def test_only_what_somebody_can_foresee(self):
        self.assertEqual((self.left(None), self.left(180), self.left(181), self.left(40, 3)), (None, 180, None, None))


class Case(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.book = ledger.Ledger(Path(folder.name) / "report.sqlite3", timezone.utc)
        self.history = metrics_history.History(Path(folder.name) / "metrics.sqlite3")
        self.addCleanup(self.book.close)
        self.addCleanup(self.history.close)
        self.disks = [disk("/", 30.0), disk("/home", 80.0), disk("/data", 20.0)]
        self.filesystems = d_aquila.InTime(lambda: self.disks, [])
        self.known = d_aquila.InTime(d_aquila.read_days_left, {}, good_for=3600)
        for name, value in {
            "LEDGER": self.book, "HISTORY": self.history, "FILESYSTEMS": self.filesystems, "DAYS_LEFT": self.known, "IS_WINDOWS": False,
            "server_day": lambda: TODAY, "server_file": lambda path: MOUNTS if path == "/proc/1/mounts" else "",
            "storage_view": lambda: {"filesystems": [], "servers": []},
        }.items():
            patch = mock.patch.object(d_aquila, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def fill(self, days, per_day=5.0):
        for back in range(days):
            home = {"place": "/home", "label": "", "kind": "nfs4", "total": 1000.0, "used": 800.0 - per_day * back}
            self.book.keep_storage(TODAY - timedelta(days=back), [home, {"place": "/", "label": "", "kind": "xfs", "total": 100.0, "used": 30.0}])

    def screen(self):
        return {row["mountpoint"]: (row["shared"], row["days_left"]) for row in d_aquila.disks_for_screens()}


class OnTheScreens(Case):
    def test_the_same_day_as_in_the_report(self):
        self.fill(30)
        self.assertEqual(self.screen(), {"/": (False, None), "/home": (True, 40), "/data": (False, None)})

    def test_a_few_days_tell_nothing(self):
        self.fill(6)
        self.assertEqual(self.screen()["/home"], (True, None))
        self.known.forget()
        self.fill(7)
        self.assertEqual(self.screen()["/home"], (True, 40))

    def test_the_ledger_is_asked_once_an_hour(self):
        with mock.patch.object(d_aquila.report, "storage", return_value=[]) as asked:
            for _ in range(5):
                self.screen()
        self.assertEqual(asked.call_count, 1)

    def test_a_broken_ledger_hides_no_disk(self):
        with mock.patch.object(d_aquila.report, "storage", side_effect=OSError("disk")), self.assertLogs("uvicorn.error", "ERROR"):
            self.assertEqual(self.screen()["/home"], (True, None))

    def test_everybody_gets_it_with_the_disks(self):
        self.fill(30)
        with mock.patch.object(d_aquila, "session_user", lambda token: "bob"):
            answer = TestClient(d_aquila.app).get("/api/system")
        self.assertEqual([(row["mountpoint"], row["shared"], row["days_left"]) for row in answer.json()["filesystems"]][1], ("/home", True, 40))


class InTheGraph(Case):
    def test_what_is_kept(self):
        kept = {f"storage:{row['mountpoint']}": row["usage_percent"] for row in d_aquila.shared_disks()}
        self.assertEqual(kept, {"storage:/home": 80.0})
        with mock.patch.object(d_aquila, "prom_value", return_value=float("nan")), mock.patch.object(d_aquila, "own_cards", dict), \
                mock.patch.object(d_aquila, "power_numbers", dict), mock.patch.object(d_aquila, "slurm_node_rows", side_effect=HTTPException(503, "no")):
            self.assertEqual({key: value for key, value in d_aquila.collect_metrics().items() if key.startswith("storage:")}, kept)

    def test_lustre_goes_by_its_name_only(self):
        self.disks = [disk("/scratch", 70.0, "lustre")]
        self.assertEqual(d_aquila.shared_disks(), [])

    def test_a_dead_storage_leaves_a_gap(self):
        self.assertEqual(len(d_aquila.shared_disks()), 1)
        self.filesystems.ask = lambda: time.sleep(1)
        self.filesystems._answered -= 100
        with mock.patch.object(self.filesystems, "take", lambda wait: self.filesystems.last):
            self.assertEqual(d_aquila.shared_disks(), [])

    def test_the_days_before_come_out_of_the_graph(self):
        first = ledger.start_of(TODAY, timezone.utc)
        for t in range(int(first), int(first) + 7200, metrics_history.INTERVAL):
            self.history.add({"storage:/home": 60.0, "storage:/gone": 10.0}, now=t)
        with mock.patch.object(d_aquila, "hardware_names", dict):
            days = d_aquila.past_of_storage(TODAY, TODAY)
        self.assertEqual([(row["place"], row["used"]) for row in days[TODAY]], [("/home", 600.0)])


if __name__ == "__main__":
    unittest.main()
