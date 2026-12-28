"""Checks of a storage with a limit of its own: whoever judges how full it is has to say the same."""

from __future__ import annotations

import json
import math
import time
import unittest
from unittest import mock

from backend import alerts, d_aquila, spaces
from backend.alerts import Findings, Limits, Problem
from tests.test_forms import FormTest
from tests.test_spaces import read, told


OWN = Limits(places={"/scratch": 95, "/old": 0, "n1:/var": 60, "share nas01:/home": 0})
keys = lambda found: sorted(problem.key for problem in found.bad)  # noqa: E731
room = lambda place, used: {"mountpoint": place, "usage_percent": used, "free_bytes": 1 << 40}  # noqa: E731
lustre = lambda folder, used=50.0, **more: {"name": "fs", "folder": folder, "connected": True, "total_bytes": 1 << 40, "free_bytes": 1, "usage_percent": used, "disks": [], **more}  # noqa: E731


class JudgeTests(unittest.TestCase):
    def test_one_storage_with_a_limit_of_its_own(self):
        found = alerts.judge_space([room("/scratch", 94), room("/home", 94)], OWN)
        self.assertEqual(keys(found), ["disk.full:/home"])
        self.assertEqual(keys(alerts.judge_space([room("/scratch", 96), room("n1:/var", 61)], OWN)), ["disk.full:/scratch", "disk.full:n1:/var"])
        self.assertIn("disk.full:/scratch", alerts.judge_space([room("/scratch", 92)], OWN).good)  # Two below its own.
        self.assertEqual((OWN.at("/home"), OWN.at("/scratch").storage, OWN.at("/scratch").at("/scratch").storage, OWN.at("/scratch").gpu), (OWN, 95, 95, OWN.gpu))

    def test_nobody_wants_to_hear_how_full_it_is(self):
        """That is no good news: the storage is as full as before."""
        for found in (alerts.judge_space([room("/old", 100)], OWN), alerts.judge_files("/old", 100, OWN), alerts.judge_file_systems([lustre("/old", 99.0, files_percent=99.0, disks=[{"name": "OST0000", "usage_percent": 99.0}])], OWN)):
            self.assertEqual((found.bad, found.good, found.gone), ([], set(), alerts.full_keys("/old")))

    def test_the_parts_of_lustre_go_by_it_as_well(self):
        disks = [{"name": "OST0000", "usage_percent": 94.0}, {"name": "OST0001", "usage_percent": 60.0}]
        self.assertEqual(keys(alerts.judge_file_systems([lustre("/scratch", files_percent=94.0, disks=disks)], OWN)), [])
        self.assertEqual(keys(alerts.judge_file_systems([lustre("/work", files_percent=94.0, disks=disks)], OWN)), ["disk.full:/work OST", "disk.full:/work files"])

    def test_what_a_higher_limit_ends(self):
        """Only what was measured, and what the limit moved for."""
        used = alerts.judge_file_systems([lustre("/work", 85.0, files_percent=93.0, disks=[{"name": "OST0000", "usage_percent": 96.0}])]).used
        self.assertEqual(used, {"disk.full:/work": 85.0, "disk.full:/work severe": 85.0, "disk.full:/work OST": 96.0, "disk.full:/work files": 93.0, "disk.full:/work files severe": 93.0})
        over = lambda was, now: {key.removeprefix("disk.full:/work").strip() for key in alerts.over_by_limit("/work", used, Limits(storage=was), Limits(storage=now))}  # noqa: E731
        self.assertEqual([over(90, 94), over(90, 97), over(97, 98), over(90, 90), over(95, 90)], [{"", "files"}, {"", "files", "OST"}, {"", "files", "OST", "severe", "files severe"}, set(), set()])
        self.assertEqual(alerts.over_by_limit("/other", used, Limits(), Limits(storage=99)), set())

    def test_other_servers_and_what_they_share(self):
        found = read(told("n1", "/dev/sda2", "xfs", "/var", 70, files=65), told("n2", "/dev/sda2", "xfs", "/var", 70), told("n2", "nas01:/home", "nfs4", "/home", 99, files=99))
        judged = spaces.judge(spaces.own_disks(found), spaces.shares(found), OWN, set(), set(), {"n1", "n2"})
        self.assertEqual(keys(judged), ["disk.full:n1:/var", "disk.full:n1:/var files"])
        self.assertLessEqual(alerts.full_keys("share nas01:/home"), judged.gone)
        self.assertIn("storage.down:share nas01:/home", judged.good)  # Whether it answers is another question.

    def test_the_disk_that_a_share_is_a_part_of(self):
        found = read(told("nas01", "/dev/sdb1", "xfs", "/srv", 70), told("nas01", "/dev/sda1", "xfs", "/", 20), told("n1", "nas01:/srv/home", "nfs4", "/home", 70), told("n1", "nas01:/tank", "nfs4", "/tank", 30), told("n1", "nas02:/x", "nfs4", "/x", 30))
        disks = spaces.own_disks(found)
        self.assertEqual({share["share"]: spaces.lies_on(share, disks) for share in spaces.shares(found)}, {"nas01:/srv/home": "nas01:/srv", "nas01:/tank": "", "nas02:/x": ""})


class SettingTests(FormTest):
    """The address behind the button at a storage, and what the file keeps."""

    PATH = "/api/storage/limit"

    def setUp(self):
        super().setUp()
        self.book, self.now = alerts.ProblemBook(self.path.with_name("alerts.json")), 1_800_000_000.0
        self.used, self.files = 93.0, None  # /data, and the files of n1:/var. None: nobody can read it.
        watcher = mock.Mock(drill=None, problems=self.book, pauses=mock.Mock(now=lambda _now: []), looked=1.0, time=lambda: self.now)
        for name, value in {
            "WATCHER": watcher, "every_disk": lambda **_: [room("/data", 0.0)], "storage_view": lambda: {"filesystems": [], "servers": []}, "REPORTS": mock.Mock(),
            "SPACES": {"at": -math.inf, "servers": {}}, "HOW_FULL": {"here": {"at": -math.inf, "used": {}, "places": set()}, "afar": {"at": -math.inf, "used": {}, "places": set(), "moved": {}}},
        }.items():
            patch = mock.patch.object(d_aquila, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def look(self, times=1):
        for _ in range(times):
            limits = d_aquila.alert_limits()
            here, afar = alerts.judge_space([room("/data", self.used)] if self.used else [], limits), alerts.judge_space([room("n1:/var", 91.0)], limits)
            if self.files:
                afar.add(alerts.judge_files("n1:/var", self.files, limits))
            d_aquila.HOW_FULL["here"].update(at=time.monotonic(), used=dict(here.used), places={"/data"})
            d_aquila.HOW_FULL["afar"].update(at=time.monotonic(), used=dict(afar.used), places={"n1:/var"})
            here.add(afar)
            self.book.update(here, self.now)
            self.now += 60

    def shown(self):
        return sorted(row["key"] for row in self.book.now(self.now))

    def test_chosen_changed_and_taken_back(self):
        self.look(4)
        self.assertEqual(self.shown(), ["disk.full:/data", "disk.full:n1:/var"])
        answer = self.save(self.PATH, {"place": "n1:/var", "limit": 95})
        self.assertEqual(answer["limits"]["places"], {"n1:/var": 95})
        self.assertEqual([row["key"] for row in answer["problems"]], ["disk.full:/data"])
        self.assertEqual(self.save(self.PATH, {"place": "/data", "limit": 0})["own_limits"], [{"place": "/data", "limit": 0, "gone": False, "now": ""}, {"place": "n1:/var", "limit": 95, "gone": False, "now": ""}])
        self.look(4)
        # What ended because of another limit is over. What nobody wants to hear of is not: it is as full as before.
        self.assertEqual({row["place"]: row.get("how") for row in self.book.past}, {"n1:/var": None, "/data": "gone"})
        self.assertEqual(json.loads(d_aquila.CONFIG_PATH.read_text(encoding="utf-8"))["storage_limits"], {"n1:/var": 95, "/data": 0})
        self.assertEqual(self.save(self.PATH, {"place": "/data", "limit": None})["limits"]["places"], {"n1:/var": 95})
        self.look(4)
        self.assertEqual(self.shown(), ["disk.full:/data"])
        self.assertEqual([(about[0], about[2]) for about in self.written], [("alerts.limit", {"name": name, "limit": limit}) for name, limit in (("n1:/var", 95), ("/data", 0), ("/data", None))])
        self.assertEqual(d_aquila.REPORTS.forget.call_count, 3)

    def test_a_problem_that_goes_on_stays(self):
        self.look(4)
        since = self.book.now()[0]["since"]
        self.assertEqual(len(self.save(self.PATH, {"place": "/data", "limit": 92})["problems"]), 2)
        self.look()
        self.assertEqual((self.book.now()[0]["since"], len(self.book.now())), (since, 2))

    def test_a_value_just_below_the_new_limit_ends_it(self):
        """Between a limit and the end of its problem nothing changes, and there it would stay for ever."""
        self.look(4)
        self.save(self.PATH, {"place": "/data", "limit": 94})
        self.look(40)
        self.assertEqual(([row["place"] for row in self.book.past if row["place"] == "/data"], self.shown()), (["/data"], ["disk.full:n1:/var"]))

    def test_what_nobody_can_read_is_not_solved(self):
        """A file server that hangs, and the first minute after a start. Its last word was that it is too full."""
        self.look(4)
        self.used = None
        self.look()
        for limit in (92, 97, None):
            self.assertIn("disk.full:/data", [row["key"] for row in self.save(self.PATH, {"place": "/data", "limit": limit})["problems"]])
        d_aquila.HOW_FULL["afar"].update(at=-math.inf, used={}, places=set())
        self.save(self.PATH, {"place": "/data", "limit": 0})
        with mock.patch.object(d_aquila, "is_storage", lambda _place: True):
            self.assertEqual([row["key"] for row in self.save(self.PATH, {"place": "n1:/var", "limit": 95})["problems"]], ["disk.full:n1:/var"])
        self.assertIsNone(self.book.items["disk.full:n1:/var"]["ended"])

    def test_old_numbers_say_nothing(self):
        self.look(4)
        d_aquila.HOW_FULL["here"]["at"] -= d_aquila.JUST_MEASURED + 1
        self.assertIn("disk.full:/data", [row["key"] for row in self.save(self.PATH, {"place": "/data", "limit": 97})["problems"]])

    def test_the_number_of_files_of_another_server(self):
        self.files = 95.0
        self.look(4)
        self.assertEqual([row["key"] for row in self.save(self.PATH, {"place": "n1:/var", "limit": 92})["problems"] if "n1" in row["key"]], ["disk.full:n1:/var files"])
        self.assertEqual([row["key"] for row in self.save(self.PATH, {"place": "n1:/var", "limit": 96})["problems"]], ["disk.full:/data"])

    def test_another_limit_does_not_end_what_goes_by_something_else(self):
        """The last room begins at 98 % for every limit below that, and ends below 97 %."""
        self.used = 98.5
        self.look(4)
        self.used = 97.5
        self.look()
        self.assertEqual(self.shown(), ["disk.full:/data severe", "disk.full:n1:/var"])
        self.save(self.PATH, {"place": "/data", "limit": 95})
        self.look(40)
        self.assertEqual(self.shown(), ["disk.full:/data severe", "disk.full:n1:/var"])
        self.save(self.PATH, {"place": "/data", "limit": 98})  # Now the last room begins at 99.
        self.assertEqual(self.shown(), ["disk.full:n1:/var"])

    def test_the_same_limit_once_more_changes_nothing(self):
        self.look(4)
        self.used = 89.0
        self.look()
        for limit in (None, 90, 85):
            self.save(self.PATH, {"place": "/data", "limit": limit})
            self.assertIn("disk.full:/data", self.shown())

    def test_the_list_of_problems_waits_for_no_disk(self):
        self.look()
        self.save(self.PATH, {"place": "/data", "limit": 95})
        with mock.patch.object(d_aquila, "every_disk", side_effect=AssertionError), mock.patch.object(d_aquila, "storage_view", side_effect=AssertionError):
            self.assertEqual(self.get("/api/problems")["own_limits"], [{"place": "/data", "limit": 95, "gone": False, "now": ""}])
            self.save(self.PATH, {"place": "n1:/var", "limit": 95})

    def test_what_is_wrong_is_refused(self):
        for limit in (49, 100, -1, 1):
            self.assertIn("50%부터 99%까지", self.save(self.PATH, {"place": "/data", "limit": limit}, status=400)["detail"])
        self.save(self.PATH, {"place": "/nowhere", "limit": 95}, status=404)
        self.save(self.PATH, {"place": "/data", "limit": "much"}, status=422)
        self.save(self.PATH, {"place": "/data"}, status=422)  # Nobody said what.
        with mock.patch.object(d_aquila, "has_permission", lambda _user, key: key != "alerts.manage"):
            self.save(self.PATH, {"place": "/data", "limit": 95}, status=403)
        self.assertEqual(d_aquila.alert_limits().places, {})

    def test_two_people_at_once(self):
        self.save(self.PATH, {"place": "/data", "limit": 95}, {"limit": None})
        answer = self.save(self.PATH, {"place": "/data", "limit": 70}, {"limit": None}, 409)
        self.assertEqual((answer["clash"][0]["now"], answer["clash"][0]["mine"]), ({"limit": 95}, {"limit": 70}))
        self.save(self.PATH, {"place": "/data", "limit": 95}, {"limit": None})  # Both chose the same.

    def test_a_storage_that_is_gone_stays_in_the_list(self):
        self.look()
        self.save(self.PATH, {"place": "n1:/var", "limit": 95})
        d_aquila.HOW_FULL["afar"].update(at=-math.inf, places=set())
        gone = lambda: self.get("/api/problems")["own_limits"][0]["gone"]  # noqa: E731
        self.assertFalse(gone())  # Nobody has looked yet.
        d_aquila.HOW_FULL["afar"]["at"] = 5.0
        self.assertTrue(gone())
        self.assertEqual(self.save(self.PATH, {"place": "n1:/var", "limit": None})["own_limits"], [])

    def test_a_drive_of_windows_that_was_taken_away(self):
        """There D-aquila never looks at the disks of other servers."""
        drive = {**room("C:\\", 40), "fstype": "NTFS"}
        with mock.patch.dict(d_aquila.RUNTIME_CONFIG, storage_limits={"C:\\": 95, "E:\\": 95}):
            self.assertEqual([row["gone"] for row in d_aquila.own_limits(d_aquila.alert_limits())], [False, False])  # Nobody has looked yet.
            with mock.patch.object(d_aquila, "IS_WINDOWS", True), mock.patch.object(d_aquila, "read_filesystems", lambda: [drive]):
                d_aquila.look_at_disks()
            self.assertEqual(d_aquila.HOW_FULL["here"]["used"], {"disk.full:C:\\": 40, "disk.full:C:\\ severe": 40})
            self.assertEqual([(row["place"], row["gone"]) for row in d_aquila.own_limits(d_aquila.alert_limits())], [("C:\\", False), ("E:\\", True)])

    def test_a_share_whose_file_server_is_measured_since_then(self):
        def told_by(server, device, kind, folder, used):
            values = {"size_bytes": 100, "free_bytes": 100 - used, "avail_bytes": 100 - used}
            return [{"metric": {"__name__": f"node_filesystem_{key}", "instance": f"{server}:9100", "device": device, "fstype": kind, "mountpoint": folder}, "value": [0, str(value)]} for key, value in values.items()]

        def look(rows):
            d_aquila.SPACES["at"] = -math.inf
            with mock.patch.object(d_aquila, "prometheus", lambda *_args, **_more: {"result": rows}), mock.patch.object(d_aquila, "server_file", lambda _path: ""):
                return d_aquila.look_at_spaces(), [(row["gone"], row["now"]) for row in d_aquila.own_limits(d_aquila.alert_limits())]

        share, disk = told_by("n1", "nas01:/home", "nfs4", "/home", 95), told_by("nas01", "/dev/sdb1", "xfs", "/home", 95)
        looked = {**d_aquila.LOOKED, "servers": {"n1": "n1", "nas01": "nas01"}, "own_places": {}, "reached": {}, "quiet": set()}
        d_aquila.SPACES.update(shares=set(), called={})
        with mock.patch.dict(d_aquila.RUNTIME_CONFIG, storage_limits={"share nas01:/home": 0}), mock.patch.object(d_aquila, "LOOKED", looked), mock.patch.object(d_aquila, "WATCHER", mock.Mock(drill=None, problems=self.book)), mock.patch.object(d_aquila, "MISSING", spaces.Missing()):
            found, own = look(share)
            self.assertEqual((keys(found), own), ([], [(False, "")]))
            found, own = look(share + disk)
            self.assertEqual((keys(found), own), (["disk.full:nas01:/home"], [(False, "nas01:/home")]))
            self.assertEqual(d_aquila.HOW_FULL["afar"]["used"], {"disk.full:nas01:/home": 95.0, "disk.full:nas01:/home severe": 95.0})
            self.assertEqual(look(share)[1], [(False, "")])  # And back again.
            self.assertEqual(look(told_by("n1", "/dev/sda1", "xfs", "/", 10))[1], [(True, "")])

    def test_only_who_may_change_them_gets_the_list(self):
        self.look()
        for place in ("/data", "n1:/var"):
            self.save(self.PATH, {"place": place, "limit": 95})
        with mock.patch.object(d_aquila, "has_permission", lambda _user, key: key != "alerts.manage"):
            both = self.get("/api/problems")
            d_aquila.HOW_FULL["afar"].update(at=5.0, places=set())
            one = self.get("/api/problems")
        self.assertEqual((both["own_limits"], both["limits"]["places"]), ([], {"/data": 95, "n1:/var": 95}))  # The colours are for everybody.
        self.assertEqual((one["own_limits"], one["limits"]["places"]), ([], {"/data": 95}))  # What is gone is only in the list of who can take it back.
        self.assertEqual(self.get("/api/problems")["limits"]["places"], {"/data": 95, "n1:/var": 95})

    def test_somebody_wrote_into_the_file(self):
        for wrong in (None, [], "x", {"/a": "95", "/b": 12, "/c": 120, "/d": False, "/e": None, "/f": 95.0, "/g": 0}):
            with mock.patch.dict(d_aquila.RUNTIME_CONFIG, storage_limits=wrong):
                self.assertEqual(d_aquila.alert_limits().places, {"/f": 95, "/g": 0} if isinstance(wrong, dict) else {})
        self.assertEqual(d_aquila.complete_settings({})["storage_limits"], {})


if __name__ == "__main__":
    unittest.main()
