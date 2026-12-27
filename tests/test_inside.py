"""What the servers say about themselves (backend/inside.py): stopped services, missing folders, killed programs and restarts."""

from __future__ import annotations

import math
import socket
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fastapi import HTTPException

from backend import alerts, care, d_aquila, inside, spaces


NOW = 1798070400.0
MINUTE, HOUR, DAY = 60, 3600, 86400


def row(name, value, **labels):
    return {"metric": {"__name__": f"d_aquila_states_{name}", **labels}, "value": value}


class Host:
    """What one server writes down."""

    def __init__(self, name, boot="0a0a0a0a", at=NOW - 9 * DAY):
        self.name, self.late, self.parts = name, 0, ["services", "folders", "memory", "start"]
        self.driver, self.kernel = None, ""
        self.stopped, self.folders, self.kills, self.start = {}, {"/home": True}, [], (boot, "yes", "", at)

    def rows(self, now):
        labels = {"instance": f"{self.name}:9100"}
        boot, clean, why, at = self.start
        found = [row("read_seconds", now - self.late), *(row("known", 1.0, part=part) for part in self.parts), row("start", at, boot=boot, clean=clean, why=why)]
        found += [row("service", since, unit=unit, state=state, about=f"About {unit}") for unit, (state, since) in self.stopped.items()]
        found += [row("folder", float(there), folder=folder, kind="nfs4" if folder != "/run/x" else "tmpfs", source=f"nas:{folder}") for folder, there in self.folders.items()]
        found += [row("killed", last, program=program, of=of, unit="", limit=limit) for program, of, limit, last in self.kills]
        found += [row("driver", 1.0, loaded=self.driver[0], installed=self.driver[1])] if self.driver else []
        found += [row("kernel", 1.0, version=self.kernel)] if self.kernel else []
        return [{**one, "metric": {**one["metric"], **labels}} for one in found]


class Judging(unittest.TestCase):
    def setUp(self):
        self.hosts = {name: Host(name) for name in ("gpu01", "gpu02", "gpu03", "gpu04", "login01")}
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.book = alerts.ProblemBook(Path(folder.name) / "problems.json")
        self.nodes, self.ignored, self.expected, self.away, self.own = {"gpu01"}, set(), False, False, "mgmt"
        self.now = NOW
        self.look()

    def look(self, later=0):
        self.now += later
        servers = inside.read((one for host in self.hosts.values() for one in host.rows(self.now)), lambda labels: labels["instance"].split(":")[0])
        memory = inside.remembered(self.book.seen)
        known = {key: is_open for key, is_open in self.book.known({*inside.KINDS, inside.FOLDER, inside.DRIVER}).items() if inside.thing_of(key)}
        around = inside.Around(
            own=self.own, nodes=self.nodes, known=known, open=lambda key: key in self.book.items, expected=lambda _server, _at: self.expected, away=lambda _kind, _source: self.away,
            ignored=lambda server, what: (server, what) in self.ignored, when=lambda seconds: f"@{seconds:.0f}",
        )
        found = inside.judge(servers, memory, around, self.now)
        self.book.seen = {word for word in self.book.seen if not inside.is_word(word)} | inside.words(memory)
        self.book.update(found, self.now)
        self.shown = inside.for_the_page(servers, memory, around.ignored, self.now)
        return found

    def watch(self, minutes):
        for _ in range(minutes):
            found = self.look(MINUTE)
        return found

    def opened(self):
        return [item["title"] for item in self.book.open_problems()]

    def test_a_driver_that_was_changed_without_a_restart(self):
        for host in self.hosts.values():
            host.parts.append("driver")
        self.hosts["gpu01"].driver = ("570.86.15", "570.133.07")
        self.watch(8)
        item, = self.book.open_problems()
        self.assertEqual((item["key"], item["title"], item["detail"]), ("gpu.failed:gpu01 driver weak", "gpu01 GPU 드라이버가 바뀌었는데 다시 켜지 않음", "새로 시작하는 GPU 작업이 실패할 수 있습니다. 돌고 있는 작업이 끝나면 서버를 다시 켜세요. · 돌고 있는 버전 570.86.15, 설치된 버전 570.133.07"))
        self.assertFalse(alerts.is_urgent(item["key"]))
        # A server that nobody can ask about it is not well again.
        self.hosts["gpu01"].driver = None
        self.hosts["gpu01"].parts.remove("driver")
        self.watch(20)
        self.assertEqual(len(self.opened()), 1)
        self.hosts["gpu01"].parts.append("driver")
        self.watch(20)
        self.assertEqual(self.opened(), [])

    def test_a_driver_that_was_changed_everywhere_in_one_night(self):
        for name in ("gpu01", "gpu02", "gpu03"):
            self.hosts[name].parts.append("driver")
            self.hosts[name].driver = ("570.86.15", "570.133.07")
        self.watch(8)
        item, = self.book.open_problems()
        self.assertEqual((item["key"], item["title"], item["detail"].split(" · ")[0]), ("gpu.failed:* driver weak", "서버 3대에서 GPU 드라이버가 바뀌었는데 다시 켜지 않음", "gpu01, gpu02, gpu03"))
        self.assertEqual(inside.thing_of(item["key"]), (inside.Thing(inside.DRIVER), "*"))
        self.assertIsNone(inside.thing_of("gpu.failed:gpu01 weak"))
        for name in ("gpu01", "gpu02", "gpu03"):
            self.hosts[name].driver = None
        self.watch(20)
        self.assertEqual(self.opened(), [])

    def test_a_newer_kernel_is_only_shown(self):
        self.hosts["gpu01"].parts.append("kernel")
        self.hosts["gpu02"].parts.append("kernel")
        self.hosts["gpu01"].kernel = "5.14.0-570.el9_6.x86_64"
        self.watch(8)
        self.assertEqual((self.opened(), [self.shown[name]["kernel"] for name in ("gpu01", "gpu02", "gpu03")]), ([], ["5.14.0-570.el9_6.x86_64", "", None]))

    def test_a_cluster_that_is_well(self):
        found = self.look(MINUTE)
        self.assertEqual((found.bad, self.shown["gpu01"]), ([], {"stopped": [], "missing": [], "kernel": None, "driver": False, "start": {"at": NOW - 9 * DAY, "clean": "yes", "why": ""}}))

    def test_what_had_stopped_before_is_shown_and_not_told(self):
        self.hosts["old01"] = Host("old01")
        self.hosts["old01"].stopped = {"lldpd.service": ("failed", NOW - DAY)}
        self.assertEqual(self.watch(10).bad, [])
        self.assertEqual(self.shown["old01"]["stopped"], [{"unit": "lldpd", "state": "failed", "since": NOW - DAY, "before": True, "ignored": False}])
        # Somebody mended it. From now on it is as good as any other.
        self.hosts["old01"].stopped = {}
        self.look(MINUTE)
        self.hosts["old01"].stopped = {"lldpd.service": ("failed", self.now)}
        self.assertEqual([problem.title for problem in self.look(MINUTE).bad], ["old01 lldpd 서비스 멈춤"])

    def test_a_server_that_has_just_started_was_not_looked_at_yet(self):
        new = self.hosts["new01"] = Host("new01")
        new.parts, new.stopped, new.kills = [], {}, [("solver", "service", "own", self.now + 2 * MINUTE)]
        self.watch(4)
        self.assertEqual(self.shown.get("new01"), None)
        new.parts, new.stopped = ["services", "folders", "memory", "start"], {"kdump.service": ("failed", self.now)}
        self.assertEqual(self.watch(10).bad, [])
        self.assertTrue(self.shown["new01"]["stopped"][0]["before"])

    def test_what_always_fails_and_is_tried_once_more(self):
        old = self.hosts["old01"] = Host("old01")
        for state in ("failed", "unsure"):  # Whatever it does at the first look.
            self.book.seen = {word for word in self.book.seen if "old01" not in word}
            old.stopped = {"makecache.service": (state, self.now)}
            self.look(MINUTE)
            for state in ("failed", "unsure", "failed"):
                old.stopped = {"makecache.service": (state, self.now)}
                self.assertEqual(self.watch(8).bad, [])
        old.stopped = {"makecache.service": ("unsure", self.now)}
        self.look(MINUTE)
        self.assertEqual(self.shown["old01"]["stopped"], [])

    def test_a_service_that_is_just_starting_is_neither_good_nor_bad(self):
        self.hosts["login01"].stopped = {"sshd.service": ("failed", self.now)}
        self.watch(3)
        self.hosts["login01"].stopped = {"sshd.service": ("unsure", self.now)}
        self.watch(2)
        self.hosts["login01"].stopped = {"sshd.service": ("failed", self.now)}
        self.watch(1)
        self.assertEqual(self.opened(), ["login01 sshd 서비스 멈춤"])
        self.hosts["login01"].stopped = {"sshd.service": ("unsure", self.now)}
        self.watch(40)
        self.assertEqual(self.opened(), ["login01 sshd 서비스 멈춤"])

    def test_a_service_that_stops_is_told_after_five_minutes(self):
        self.hosts["login01"].stopped = {"sssd.service": ("failed", self.now)}
        self.watch(4)
        self.assertEqual(self.opened(), [])
        problem, = self.watch(3).bad
        self.assertEqual((self.opened(), problem.key, problem.server, alerts.is_urgent(problem.key)), (["login01 sssd 서비스 멈춤"], "service.failed:login01:sssd.service", "login01", True))
        self.assertEqual(problem.detail, "계정을 확인하는 프로그램 · 오류로 멈췄습니다. 그 서버에서 systemctl status sssd 명령을 실행하면 이유가 나옵니다.")
        self.hosts["login01"].stopped = {}
        self.watch(4)
        self.assertEqual(self.opened(), [])

    def test_what_nobody_needs_at_night_is_not_urgent(self):
        self.hosts["login01"].stopped = {"lldpd.service": ("off", self.now)}
        problem, = self.look(MINUTE).bad
        self.assertEqual((problem.key, alerts.is_urgent(problem.key)), ("service.failed:login01:lldpd.service weak", False))
        self.assertTrue(problem.detail.startswith("About lldpd.service · 서버를 켜면 함께 켜지는 서비스인데"))

    def test_the_same_on_many_servers_is_one_problem(self):
        for name in ("gpu01", "gpu02", "gpu03"):
            self.hosts[name].stopped = {"munge.service": ("failed", self.now)}
            self.look(MINUTE)
        self.watch(8)
        self.assertEqual(self.opened(), ["서버 3대에서 munge 서비스 멈춤"])
        self.hosts["gpu04"].stopped = {"munge.service": ("failed", self.now)}
        problem, = self.watch(8).bad
        self.assertEqual((problem.title, problem.server, len(self.book.open_problems())), ("서버 4대에서 munge 서비스 멈춤", "", 1))
        self.assertTrue(problem.detail.startswith("gpu01, gpu02, gpu03, gpu04 · 서버들이 서로를"))
        for name in ("gpu01", "gpu02", "gpu03"):
            self.hosts[name].stopped = {}
        self.watch(4)
        self.assertEqual(self.opened(), ["서버 1대에서 munge 서비스 멈춤"])  # It stays the same problem to its end.
        # While one of them says nothing, nobody knows that all is well.
        self.hosts["gpu04"].stopped, self.hosts["gpu04"].late = {}, HOUR
        self.assertNotIn("service.failed:*:munge.service", self.look(MINUTE).good)
        self.hosts["gpu04"].late = 0
        self.watch(4)
        self.assertEqual(self.opened(), [])

    def fail(self, *names, unit="munge.service"):
        for name in names:
            self.hosts[name].stopped = {unit: ("failed", self.now)}

    def told(self):
        """What would go out now, and it counts as told."""
        started, _ = self.book.news("email", alerts.PROBLEMS, self.now)
        self.book.told(started, "email", self.now)
        return [item["title"] for item in started]

    def test_the_same_much_later_is_news(self):
        self.fail("gpu01", "gpu02", "gpu03")
        self.watch(8)
        self.assertEqual(self.told(), ["서버 3대에서 munge 서비스 멈춤"])
        self.look(20 * DAY)
        self.fail("login01")
        self.watch(8)
        self.assertEqual((self.told(), len(self.opened())), (["login01 munge 서비스 멈춤"], 2))
        # Again so many that they are one, beside the first one.
        for name in ("cpu01", "cpu02", "cpu03"):
            self.hosts[name] = Host(name)
        self.look(MINUTE)
        self.fail("cpu01", "cpu02", "cpu03")
        problems = {problem.key: problem.servers for problem in self.watch(8).bad}
        self.assertEqual(self.told(), ["서버 3대에서 munge 서비스 멈춤"])
        self.assertEqual(problems, {"service.failed:*:munge.service": ("gpu01", "gpu02", "gpu03"), "service.failed:*2:munge.service": ("cpu01", "cpu02", "cpu03"), "service.failed:login01:munge.service": ()})
        self.hosts["cpu01"].stopped = self.hosts["cpu02"].stopped = self.hosts["cpu03"].stopped = {}
        self.watch(4)
        self.assertEqual(sorted(self.opened()), ["login01 munge 서비스 멈춤", "서버 3대에서 munge 서비스 멈춤"])

    def test_whoever_was_mended_and_has_it_again_is_news(self):
        self.fail("gpu01", "gpu02", "gpu03", "gpu04")
        self.watch(8)
        self.told()
        self.hosts["gpu01"].stopped = {}
        self.watch(5)
        self.fail("gpu01")  # It only comes and goes.
        self.watch(40)
        self.assertEqual((self.told(), self.opened()), ([], ["서버 4대에서 munge 서비스 멈춤"]))
        self.hosts["gpu01"].stopped = {}
        self.watch(40)
        self.fail("gpu01")
        self.watch(8)
        self.assertEqual((self.told(), sorted(self.opened())), (["gpu01 munge 서비스 멈춤"], ["gpu01 munge 서비스 멈춤", "서버 3대에서 munge 서비스 멈춤"]))

    def test_several_servers_on_which_somebody_works(self):
        with tempfile.TemporaryDirectory() as folder:
            pauses = care.Pauses(Path(folder) / "pauses.json")
        pauses._keep = lambda rows: setattr(pauses, "_rows", rows)
        self.book.hushed = pauses.hushed
        for name in ("gpu01", "gpu02", "gpu03"):
            pauses.add(name, self.now + HOUR, "olaf", "", self.now)
            self.hosts[name].folders = {"/home": False}
        self.watch(8)
        self.assertEqual((self.told(), [(row["title"], row["paused"]) for row in self.book.now(self.now)]), ([], [("서버 3대에서 /home 연결 안 됨", True)]))
        self.assertEqual((self.book.paused(self.now), self.book.calling(self.now)), (1, set()))
        # The work is over, and nobody connected them again.
        self.look(HOUR)
        self.assertEqual((self.told(), self.book.calling(self.now)), (["서버 3대에서 /home 연결 안 됨"], {"storage.down:* folder /home"}))
        for name in ("gpu01", "gpu02"):
            pauses.add(name, self.now + HOUR, "olaf", "", self.now)
        self.assertEqual(len(self.book.calling(self.now)), 1)  # There is still the third one.

    def test_whoever_was_told_first_stays_alone(self):
        self.hosts["gpu01"].stopped = {"munge.service": ("failed", self.now)}
        self.watch(8)
        for name in ("gpu02", "gpu03", "gpu04"):
            self.hosts[name].stopped = {"munge.service": ("failed", self.now)}
        self.watch(8)
        self.assertEqual(sorted(self.opened()), ["gpu01 munge 서비스 멈춤", "서버 3대에서 munge 서비스 멈춤"])

    def test_slurm_tells_first(self):
        self.hosts["gpu01"].stopped = {"slurmd.service": ("failed", self.now)}
        self.assertEqual(self.watch(10).bad, [])
        self.book.items["node.down:gpu01"] = {"kind": "node.down", "since": self.now, "seen": self.now + DAY, "opened": self.now, "told": [], "title": "gpu01 꺼짐", "detail": ""}
        self.assertEqual(self.watch(20).bad, [])
        del self.book.items["node.down:gpu01"]
        self.assertEqual([problem.title for problem in self.look(MINUTE).bad], ["gpu01 slurmd 서비스 멈춤"])

    def test_old_news_and_a_part_that_nobody_could_look_at(self):
        self.hosts["login01"].stopped = {"sssd.service": ("failed", self.now)}
        self.watch(8)
        for change in ({"late": HOUR}, {"late": 0, "parts": ["folders"]}):
            for name, value in change.items():
                setattr(self.hosts["login01"], name, value)
            self.hosts["login01"].stopped = {}
            found = self.watch(40)
            self.assertEqual((found.bad, [key for key in found.good if "sssd" in key], self.opened()), ([], [], ["login01 sssd 서비스 멈춤"]))

    def test_nobody_wants_to_hear_of_it(self):
        self.hosts["login01"].stopped = {"sssd.service": ("failed", self.now)}
        self.watch(8)
        self.ignored = {("login01", "sssd.service")}
        found = self.look(MINUTE)
        self.assertEqual((found.bad, found.gone), ([], {"service.failed:login01:sssd.service"}))
        self.assertTrue(self.shown["login01"]["stopped"][0]["ignored"])

    def test_a_folder_that_is_missing(self):
        self.hosts["login01"].folders = {"/home": False, "/new": False, "/run/x": False}
        problem, = self.watch(3).bad
        self.assertEqual((problem.title, problem.key, problem.detail), ("login01 /home 연결 안 됨", "storage.down:login01 folder /home", spaces.LEFT_OUT))  # /new was never there.
        self.assertEqual((spaces.place_of(problem.key), spaces.own_place_of(problem.key), self.shown["login01"]["missing"]), ("", "", [{"folder": "/home", "before": False, "ignored": False}, {"folder": "/new", "before": True, "ignored": False}]))
        self.hosts["login01"].folders = {}  # Somebody took it out of /etc/fstab.
        self.watch(4)
        self.assertEqual(self.opened(), [])

    def test_what_nobody_could_look_at_is_not_none(self):
        self.hosts["login01"].parts = ["folders", "memory", "start"]
        self.hosts["gpu01"].parts = ["services"]
        self.look(MINUTE)
        self.assertEqual([(self.shown[name]["stopped"], self.shown[name]["missing"]) for name in ("login01", "gpu01", "gpu02")], [(None, []), ([], None), ([], [])])

    def test_a_folder_is_missing_because_its_server_is_away(self):
        for name in ("gpu01", "gpu02", "gpu03"):
            self.hosts[name].folders = {"/home": False}
        self.away = True
        found = self.look(MINUTE)
        self.assertEqual((found.bad, [key for key in found.good if "folder" in key]), ([], []))
        self.away = False
        self.assertEqual([problem.title for problem in self.look(MINUTE).bad], ["서버 3대에서 /home 연결 안 됨"])

    def test_the_own_folders_are_told_by_somebody_else(self):
        self.own, self.hosts["login01"].folders = "login01", {"/home": False}
        self.assertEqual(self.look(MINUTE).bad, [])
        self.assertEqual(self.shown["login01"]["missing"], [{"folder": "/home", "before": False, "ignored": False}])

    def test_memory_while_nobody_knows_the_nodes(self):
        self.look(HOUR)
        self.hosts["login01"].kills = [("solver", "person", "server", self.now)]
        self.watch(4)
        self.assertEqual(self.opened(), ["login01 메모리가 모자라 프로그램이 종료됨"])
        self.nodes, self.hosts["gpu02"].kills, self.hosts["gpu03"].kills = None, [("solver", "", "server", self.now)], [("sssd", "service", "server", self.now)]
        found = self.look(MINUTE)
        self.assertEqual(([problem.server for problem in found.bad], [key for key in found.good if "login01" in key]), (["gpu03"], []))

    def test_a_clock_that_was_ahead(self):
        self.look(DAY)
        self.hosts["login01"].start = ("0b0b0b0b", "no", "", self.now - 6 * MINUTE)
        self.hosts["new01"] = Host("new01")
        self.assertEqual(len(self.look(MINUTE).bad), 1)
        self.look(-DAY)
        self.hosts["new01"].kills = [("solver", "person", "server", self.now + 1)]
        self.assertEqual([problem.server for problem in self.look(MINUTE).bad], ["login01", "new01"])
        self.assertEqual(self.look(HOUR).bad, [])

    def test_memory_that_ran_out(self):
        self.look(HOUR)
        for name, of, limit, told in (("login01", "person", "server", True), ("login01", "person", "own", False), ("login01", "service", "own", True), ("login01", "", "server", True),
                                      ("login01", "container", "own", False), ("login01", "job", "server", False), ("gpu01", "person", "server", False), ("gpu01", "service", "server", True), ("gpu01", "", "server", False)):
            with self.subTest(name=name, of=of, limit=limit):
                self.hosts[name].kills = [("solver", of, limit, self.now - 10)]
                self.assertEqual([problem.title for problem in self.look(1).bad], [f"{name} 메모리가 모자라 프로그램이 종료됨"] if told else [])
                self.hosts[name].kills = []
        self.hosts["login01"].kills = [("solver", "person", "server", self.now), ("python3", "person", "server", self.now), ("old", "person", "server", NOW - 1)]
        problem, = self.look(MINUTE).bad
        self.assertEqual((problem.detail, alerts.is_urgent(problem.key)), ("Linux가 강제로 끝낸 프로그램: python3, solver", False))
        self.assertEqual(self.look(HOUR).bad, [])

    def test_a_server_that_starts_again_by_itself(self):
        for clean, why, told in (("no", "", "이유는 로그에 없습니다"), ("no", "crash", "운영체제가 오류로"), ("yes", "", ""), ("unknown", "", "")):
            with self.subTest(clean=clean, why=why):
                boot = f"{int(self.now):08x}"[-8:]
                self.hosts["login01"].start = (boot, clean, why, self.now - 6 * MINUTE)
                found = self.look(MINUTE)
                self.assertEqual([problem.title for problem in found.bad], ["login01 저절로 다시 켜짐"] if told else [])
                self.assertIn(told, "".join(problem.detail for problem in found.bad))
                self.assertEqual(self.look(2 * HOUR).bad, [])
        self.assertEqual(self.shown["login01"]["start"]["clean"], "unknown")

    def test_a_restart_that_is_no_news(self):
        for change in ({"expected": True}, {"own": "login01"}, {"at": NOW - 3 * DAY}):
            with self.subTest(change):
                self.expected, self.own = change.get("expected", False), change.get("own", "mgmt")
                self.hosts["login01"].start = (f"{len(str(change)):08x}", "no", "", change.get("at", self.now - 6 * MINUTE))
                self.assertEqual(self.watch(3).bad, [])

    def test_a_power_cut_is_one_message(self):
        for name in ("gpu01", "gpu02", "gpu03", "gpu04"):
            self.hosts[name].start = ("0b0b0b0b", "no", "", self.now)
            self.look(MINUTE)
        problem, = self.watch(6).bad
        self.assertEqual((problem.title, self.opened()), ("서버 4대가 저절로 다시 켜짐", ["서버 4대가 저절로 다시 켜짐"]))
        self.assertIn("정전", problem.detail)

    def test_what_happens_once_is_never_called_solved(self):
        self.hosts["login01"].start = ("0b0b0b0b", "no", "", self.now)
        self.watch(6)
        started, _ = self.book.news("email", alerts.PROBLEMS, self.now)
        self.assertEqual([item["title"] for item in started], ["login01 저절로 다시 켜짐"])
        subject, text = alerts.Writer("Demo").started(started, 0)
        self.assertNotIn("해결되면", text)
        self.book.told(started, "email", self.now)
        self.watch(70)
        self.assertEqual((self.opened(), self.book.news("email", alerts.PROBLEMS, self.now)), ([], ([], [])))
        self.assertEqual([one["title"] for one in self.book.history()], ["login01 저절로 다시 켜짐"])

    def test_the_words_that_are_kept(self):
        memory = inside.remembered({"looked-into:gpu01:12", "stopped-before:gpu01:a@b.service:0", "folder-there:gpu02:/a:b:1", "boot:x", "gpus:gpu01:8", "fell:gpu01:soon"})
        self.assertEqual({kind: table for kind, table in memory.items() if table}, {"looked-into": {"gpu01": 12}, "stopped-before": {"gpu01:a@b.service": 0}, "folder-there": {"gpu02:/a:b": 1}})
        inside.forget_others(memory, {"gpu02"})
        self.assertEqual(inside.words(memory), {"folder-there:gpu02:/a:b:1"})



class Looking(unittest.TestCase):
    """The same with the questions that D-aquila asks, and with what it remembers over a restart."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder, self.hosts, self.ahead, self.here, self.answers = Path(folder.name), {name: Host(name) for name in ("gpu01", "login01")}, {}, None, True
        self.now, self.config = NOW, {"unwatched": []}
        for name, value in (
            ("IS_WINDOWS", False), ("prometheus", self.prometheus), ("hardware_names", lambda: {f"{name}:9100": name for name in self.hosts}), ("own_numbers", lambda _file: self.here),
            ("storage_view", lambda: {"filesystems": [], "servers": []}), ("RUNTIME_CONFIG", self.config), ("save_runtime_config", lambda: None), ("audit", mock.Mock()),
            ("LOOKED", {**d_aquila.LOOKED, "nodes": [{"name": "n-one", "hostname": "gpu01", "addr": "gpu01", "state": "IDLE"}], "reached": {}, "servers": {}, "quiet": set()}),
            ("DEVICES", {**d_aquila.DEVICES, "nodes": [], "there": None}), ("INSIDE", {**d_aquila.INSIDE, "at": -math.inf, "rested": {}, "servers": {}, "programs": {}}),
            ("message_writer", lambda: alerts.Writer("Demo")), ("server_file", lambda _path: ""),
        ):
            patch = mock.patch.object(d_aquila, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        patch = mock.patch.object(socket, "gethostname", lambda: "mgmt.example.org")
        patch.start()
        self.addCleanup(patch.stop)
        self.start()
        self.look()

    def start(self):
        patch = mock.patch.object(d_aquila, "WATCHER", alerts.Watcher(self.folder, [], dict, lambda: alerts.Writer("Demo")))
        patch.start()
        self.addCleanup(patch.stop)

    def prometheus(self, path, params=None):
        if path.endswith("targets"):
            return {"activeTargets": []}
        if not self.answers:
            raise HTTPException(status_code=503, detail="gone")
        if "states" in params["query"]:
            rows = [one for name, host in self.hosts.items() for one in host.rows(self.now + self.ahead.get(name, 0))]
        else:
            rows = [{"metric": {"instance": f"{name}:9100"}, "value": self.ahead.get(name, 0)} for name in self.hosts]
        return {"result": [{**one, "value": [0, str(one["value"])]} for one in rows]}

    def look(self, later=0):
        self.now += later
        rows = d_aquila.asked_strictly(inside.QUESTION)
        found = d_aquila.judge_inside(rows or [], self.here or [], self.now)
        d_aquila.WATCHER.problems.update(found, self.now)
        d_aquila.WATCHER.problems.save()
        return found

    def watch(self, minutes):
        for _ in range(minutes):
            found = self.look(MINUTE)
        return found

    def titles(self):
        return [item["title"] for item in d_aquila.WATCHER.problems.open_problems()]

    def test_the_name_of_slurm_counts_and_a_restart_forgets_nothing(self):
        self.hosts["gpu01"].stopped = {"munge.service": ("failed", self.now)}
        self.watch(2)
        self.start()
        self.watch(8)
        self.assertEqual(self.titles(), ["n-one munge 서비스 멈춤"])

    def test_a_clock_that_is_wrong(self):
        self.ahead = {"login01": 2 * HOUR}
        self.hosts["login01"].stopped = {"sssd.service": ("failed", self.now + 2 * HOUR)}
        self.watch(8)
        self.assertEqual((self.titles(), d_aquila.INSIDE["servers"]["login01"]["stopped"][0]["since"]), (["login01 sssd 서비스 멈춤"], NOW))

    def test_which_program_says_it(self):
        """One that is silent for long is not known any more. One from before says nothing of itself."""
        rows = self.hosts["gpu01"].rows
        self.hosts["gpu01"].rows = lambda now: [*rows(now), {"metric": {"__name__": "d_aquila_states_program", "instance": "gpu01:9100", "print": "0123456789ab"}, "value": 1}]
        self.look()
        self.assertEqual(d_aquila.INSIDE["programs"], {"n-one": "0123456789ab", "login01": ""})
        self.ahead = {"login01": 0}
        self.hosts["login01"].rows = lambda now: Host("login01").rows(now - HOUR)
        self.look()
        self.assertEqual(set(d_aquila.INSIDE["programs"]), {"n-one"})

    def test_this_server_needs_no_prometheus(self):
        self.here = Host("mgmt").rows(self.now)
        self.look(MINUTE)
        self.answers, host = False, Host("mgmt")
        host.stopped = {"munge.service": ("failed", self.now)}
        for _ in range(8):
            self.here = host.rows(self.now + MINUTE)
            self.look(MINUTE)
        self.assertEqual(self.titles(), ["mgmt munge 서비스 멈춤"])

    def test_nobody_answers(self):
        self.answers = False
        with mock.patch.object(d_aquila, "judge_inside", side_effect=AssertionError):
            self.assertEqual(d_aquila.look_at_inside(), alerts.Findings())

    def test_a_restart_during_maintenance(self):
        d_aquila.WATCHER.resting = {"login01"}
        self.watch(2)
        self.hosts["login01"].start = ("0b0b0b0b", "no", "", self.now)
        d_aquila.WATCHER.resting = set()  # Slurm ended it before anybody could look.
        self.assertEqual(self.watch(6).bad, [])
        self.hosts["login01"].start = ("0c0c0c0c", "no", "", self.now + 2 * HOUR)
        self.assertEqual([problem.title for problem in self.look(2 * HOUR + 6 * MINUTE).bad], ["login01 저절로 다시 켜짐"])

    def test_people_heard_already_that_it_was_away(self):
        away = alerts.Findings(bad=[alerts.Problem("server.down", "login01", "login01 서버 응답 없음", "", server="login01")])
        for _ in range(12):
            self.now += MINUTE
            d_aquila.WATCHER.problems.update(away, self.now)
        d_aquila.WATCHER.problems.update(alerts.Findings(good={"server.down:login01"}), self.now + MINUTE)
        self.hosts["login01"].start = ("0b0b0b0b", "no", "", self.now)
        self.assertEqual(self.look(6 * MINUTE).bad, [])

    def trouble(self, kind, minutes):
        """It began now and goes on for so long."""
        for _ in range(minutes):
            d_aquila.WATCHER.problems.update(alerts.Findings(bad=[alerts.Problem(kind, "login01", kind, "", server="login01")]), self.now)
            self.look(MINUTE)

    def test_another_trouble_that_goes_on_for_long_hides_no_restart(self):
        for kind in ("target.down", "node.down"):
            with self.subTest(kind):
                self.trouble(kind, 30)
                self.hosts["login01"].late = 5 * MINUTE  # It is off and starts again.
                self.look(5 * MINUTE)
                self.hosts["login01"].late, self.hosts["login01"].start = 0, (f"{len(kind):08x}", "no", "crash", self.now)
                self.assertEqual([problem.title for problem in self.look(6 * MINUTE).bad], ["login01 저절로 다시 켜짐"])
                self.look(2 * HOUR)

    def test_a_node_that_was_off_for_days_and_that_slurm_still_calls_down(self):
        self.hosts["login01"].parts = []
        with mock.patch.object(inside, "OLD", 0):
            self.hosts["login01"].late = 1
            self.trouble("node.down", 10)
        self.now += 3 * DAY
        self.hosts["login01"].late, self.hosts["login01"].parts, self.hosts["login01"].start = 0, ["start"], ("0b0b0b0b", "no", "", self.now - 6 * MINUTE)
        self.assertEqual(self.look(MINUTE).bad, [])

    def test_the_nodes_are_known_while_slurm_is_away(self):
        nodes, d_aquila.LOOKED["nodes"] = [{"name": "gpu01", "hostname": "gpu01", "addr": "gpu01", "state": "IDLE"}], []
        self.look(HOUR)
        d_aquila.WATCHER.problems.seen.add("slurm")
        self.hosts["gpu01"].kills = [("solver", "", "server", self.now + 1)]
        for known, told in ((nodes, []), ([], [])):
            d_aquila.DEVICES["nodes"] = known
            self.assertEqual(self.look(MINUTE).bad, told)
        d_aquila.WATCHER.problems.seen.discard("slurm")  # There is none here, so every server is one.
        self.assertEqual(len(self.look(MINUTE).bad), 1)

    def test_a_clock_put_right_counts_for_people_as_well(self):
        d_aquila.INSIDE["rested"] = {"login01": self.now + DAY}
        self.look(MINUTE)
        self.hosts["login01"].start = ("0b0b0b0b", "no", "", self.now + 2 * HOUR)
        self.assertEqual([problem.title for problem in self.look(2 * HOUR + 6 * MINUTE).bad], ["login01 저절로 다시 켜짐"])

    def test_the_other_looks_leave_a_missing_folder_alone(self):
        self.hosts["login01"].folders = {"/home": False}
        self.watch(4)
        key = "storage.down:login01 folder /home"
        self.assertIn(key, d_aquila.WATCHER.problems.items)
        with mock.patch.object(d_aquila, "SPACES", {**d_aquila.SPACES, "at": -math.inf}), mock.patch.object(d_aquila, "look_at_slurm", lambda _found: ([], set())), mock.patch.object(d_aquila, "gpu_heat", lambda _names: {}):
            found = d_aquila.look_at_cluster()
            found.add(d_aquila.look_at_spaces())
        self.assertNotIn(key, found.good | found.gone)
        self.assertEqual(d_aquila.gone_from_here(set()), set())

    def test_a_server_that_was_taken_away(self):
        self.hosts["login01"].stopped = {"sssd.service": ("failed", self.now)}
        self.watch(8)
        del self.hosts["login01"]
        self.assertEqual(self.look(MINUTE).gone, set())  # It may be off.
        d_aquila.DEVICES["there"] = {"n-one"}
        self.assertEqual(self.look(MINUTE).gone, {"service.failed:login01:sssd.service"})
        self.assertFalse([word for word in d_aquila.WATCHER.problems.seen if "login01" in word])


if __name__ == "__main__":
    unittest.main()
