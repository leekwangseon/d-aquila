"""Memory that goes bad or is missing, and connections that damage what goes through them (backend/signs.py)."""

from __future__ import annotations

import math
import re
import socket
import tempfile
import unittest
from datetime import timezone
from pathlib import Path
from unittest import mock

from fastapi import HTTPException

from backend import alerts, d_aquila, devices, language, signs


NOW = 1798070400.0
DAY = 86400
TODAY = 739600


class Judging(unittest.TestCase):
    """Looks as D-aquila does, every five minutes, and lets the book of the problems decide what is told."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.book = alerts.ProblemBook(Path(folder.name) / "problems.json")
        self.names = [f"n{number}" for number in range(1, 7)]
        self.sizes, self.cores, self.virtual = dict.fromkeys(self.names, 515_000.0), dict.fromkeys(self.names, 128), set()
        self.counted, self.corrected, self.uncorrected, self.lines = set(self.names), set(), set(), {}
        self.down, self.unplugged, self.absent, self.by_switch, self.there = set(), set(), set(), set(), None
        self.now = NOW
        self.look()

    def look(self, later=0):
        self.now += later
        on = [name for name in self.names if name not in self.down]
        seen = signs.Seen(
            {name: self.sizes[name] for name in on}, {name: self.cores[name] for name in on}, None if self.counted is None else self.counted.intersection(on),
            {name: {TODAY + int((self.now - NOW) // DAY)} for name in self.corrected}, set(self.uncorrected),  # The errors of the last hour are known of one that is off as well.
            None if self.lines is None else {place: worst for place, worst in self.lines.items() if place[0] in on},
        )
        memory = signs.remembered(self.book.seen)
        around = signs.Around(
            today=TODAY + int((self.now - NOW) // DAY), there=self.there, real=lambda name: name not in self.virtual, by_switch=self.by_switch,
            known={key: (bool(item["opened"] and not item.get("closed")), (item["server"],) if item["server"] else tuple(item["servers"])) for key, item in self.book.items.items() if item["kind"] in signs.KINDS},
            ports={name: {port: devices.Port((name, port) not in self.unplugged) for port in ("eno1", "eno2", "mlx5_0/1") if (name, port) not in self.absent} for name in on},
        )
        found = signs.judge(seen, memory, around, self.now)
        self.book.seen = {word for word in self.book.seen if not signs.is_word(word)} | devices.words(memory)
        self.book.update(found, self.now)
        return found

    def watch(self, minutes):
        for _ in range(int(minutes // 5)):
            found = self.look(signs.EVERY)
        return found

    def opened(self):
        return [item["title"] for item in self.open()]

    def open(self):
        return [{**item, "key": key} for key, item in self.book.items.items() if item["opened"] and not item.get("closed")]

    def say(self, *problems, good=(), minutes=3):
        """What the board of a server says, for so long that it is told."""
        for _ in range(minutes):
            self.now += 60
            self.book.update(alerts.Findings([*problems], good=set(good)), self.now)

    def test_a_cluster_that_is_well(self):
        self.assertEqual((self.look(300).bad, self.opened()), ([], []))
        self.assertIn("memory-usual:n1:515000:128", self.book.seen)

    # --- memory ---

    def test_an_error_that_could_not_be_corrected(self):
        self.uncorrected = {"n1"}
        self.watch(10)
        problem, = self.open()
        self.assertEqual((problem["key"], problem["title"], alerts.is_urgent(problem["key"])), ("part.failed:n1:memory errors", "n1 메모리 고장", True))
        self.uncorrected = set()
        self.watch(3 * 24 * 60)
        self.uncorrected = {"n1"}  # Once more, and the week begins again.
        self.watch(5)
        self.uncorrected = set()
        self.watch(6.9 * 24 * 60)
        self.assertEqual(self.opened(), ["n1 메모리 고장"])
        self.watch(0.3 * 24 * 60)
        self.assertEqual((self.opened(), self.book.past[-1].get("how"), len(self.book.past)), ([], None, 1))

    def test_corrected_errors_count_only_when_they_come_on_several_days(self):
        self.corrected = {"n1"}
        self.watch(20 * 60)  # One long burst.
        self.corrected = set()
        self.watch(24 * 60)
        self.assertEqual(self.opened(), [])
        self.corrected = {"n1"}
        self.watch(60)
        self.corrected = set()
        self.assertEqual(self.opened(), [])
        self.watch(24 * 60)
        self.corrected = {"n1"}
        self.watch(10)
        problem, = self.open()
        self.assertEqual((problem["key"], problem["title"], alerts.is_urgent(problem["key"])), ("part.failed:n1:memory errors weak", "n1 메모리 이상 징후", False))
        self.corrected = set()
        self.watch(7.1 * 24 * 60)
        self.assertEqual((self.opened(), {word for word in self.book.seen if word.startswith(("memory-day", "memory-errors"))}), ([], set()))

    def test_an_error_that_took_the_server_down(self):
        """It is seen once more, and then the server is silent. After two hours it runs again, and the error is no longer among those of the last hour."""
        self.uncorrected, self.down = {"n1"}, {"n1"}
        self.watch(60)
        self.uncorrected = set()
        self.watch(60)
        self.assertEqual(self.opened(), ["n1 메모리 고장"])
        self.down = set()
        self.watch(6.9 * 24 * 60)
        self.assertEqual(self.opened(), ["n1 메모리 고장"])
        self.watch(0.3 * 24 * 60)
        self.assertEqual(self.opened(), [])

    def test_corrected_errors_of_a_server_that_is_off_are_no_end(self):
        self.book.seen |= {f"memory-day:n1:{TODAY - back}:1" for back in (1, 2)}
        self.corrected, self.down = {"n1"}, {"n1"}
        self.watch(15)
        self.corrected = set()
        found = self.watch(9 * 24 * 60)
        self.assertEqual((self.opened(), {key for key in found.good if ":n1:" in key}), (["n1 메모리 이상 징후"], set()))

    def test_a_mere_sign_from_the_board_hides_nothing_worse(self):
        self.say(alerts.Problem("part.failed", "n1:memory:DIMM A7 weak", "n1 부품 이상 징후: DIMM A7", server="n1"))
        self.corrected, self.sizes["n1"] = {"n1"}, 451_000.0
        self.watch(3 * 24 * 60)
        self.assertEqual(sorted(self.opened()), ["n1 메모리가 503 GB에서 440 GB로 줄어듦", "n1 부품 이상 징후: DIMM A7"])  # The corrected errors are what it speaks of.
        self.uncorrected = {"n1"}
        self.watch(10)
        self.assertIn("n1 메모리 고장", self.opened())

    def test_the_board_names_the_module_later(self):
        board = alerts.Problem("part.failed", "n1:memory:DIMM A7", "n1 부품 고장: DIMM A7", server="n1")
        self.uncorrected, self.sizes["n1"] = {"n1"}, 451_000.0
        self.watch(10)
        self.assertEqual(sorted(self.opened()), ["n1 메모리 고장", "n1 메모리가 503 GB에서 440 GB로 줄어듦"])
        self.say(board)
        self.watch(10)
        self.assertEqual((self.opened(), {self.book.items[f"part.failed:n1:memory {what}"]["how"] for what in ("errors", "size weak")}), (["n1 부품 고장: DIMM A7"], {"gone"}))
        # The module is replaced within the hour. That error is the one that the board told of.
        self.sizes["n1"] = 515_000.0
        self.say(good={board.key})
        self.watch(40)
        self.uncorrected = set()
        self.watch(3 * 24 * 60)
        self.assertEqual(self.opened(), [])
        # This one is new.
        self.uncorrected = {"n1"}
        self.watch(10)
        self.assertEqual(self.opened(), ["n1 메모리 고장"])

    def test_errors_that_go_on_after_the_board_is_content(self):
        board = alerts.Problem("part.failed", "n1:memory:DIMM A7", "n1 부품 고장: DIMM A7", server="n1")
        self.uncorrected = {"n1"}
        self.say(board)
        self.watch(5)
        self.say(good={board.key})
        self.watch(55)
        self.assertEqual(self.opened(), [])
        self.watch(20)
        self.assertEqual(self.opened(), ["n1 메모리 고장"])

    def test_the_worse_of_two_kinds_of_errors_is_told(self):
        self.corrected = {"n1"}
        self.watch(2.1 * 24 * 60)
        self.assertEqual(self.opened(), ["n1 메모리 이상 징후"])
        self.uncorrected = {"n1"}
        self.watch(15)
        self.assertEqual((self.opened(), self.book.items["part.failed:n1:memory errors weak"]["how"]), (["n1 메모리 고장"], "gone"))

    def test_days_that_lie_far_apart_are_no_sign(self):
        for _ in range(5):
            self.corrected = {"n1"}
            self.watch(5)
            self.corrected = set()
            self.watch(4 * 24 * 60)
        self.assertEqual(self.opened(), [])

    def test_a_server_that_is_off_does_not_get_well(self):
        self.uncorrected, self.lines = {"n1"}, {("n1", "eno1"): (signs.BROKEN, 900.0)}
        self.watch(10)
        self.uncorrected, self.lines, self.down = set(), {}, {"n1"}
        self.watch(9 * 24 * 60)
        self.down = set()
        self.watch(60)
        self.assertEqual(sorted(self.opened()), ["n1 네트워크 연결에 전송 오류가 늘고 있음 (eno1)", "n1 메모리 고장"])

    def test_no_answer_changes_nothing(self):
        self.uncorrected, self.lines = {"n1"}, {("n1", "eno1"): (signs.BROKEN, 900.0)}
        self.watch(10)
        before = {word for word in self.book.seen if signs.is_word(word)}
        self.counted, self.lines = None, None
        found = self.watch(60)
        self.assertEqual((found.bad, len(self.opened()), {word for word in self.book.seen if signs.is_word(word)}), ([], 2, before))
        self.assertFalse({key for key in found.good if "errors" in key})

    def test_what_the_board_says_already_is_not_told_twice(self):
        board = alerts.Problem("part.failed", "n1:memory:DIMM A7", "n1 부품 고장: DIMM A7", server="n1")
        self.say(board)
        self.uncorrected, self.sizes["n1"] = {"n1"}, 450_000.0
        self.assertEqual(self.look(60).bad, [])
        # The module was replaced, and all is well.
        self.uncorrected, self.sizes["n1"] = set(), 515_000.0
        self.book.update(alerts.Findings(good={board.key}), self.now)
        self.assertEqual(self.watch(60).bad, [])

    def test_memory_that_became_smaller(self):
        self.sizes["n1"] = 451_000.0
        self.watch(10)
        problem, = self.open()
        self.assertEqual((problem["key"], problem["title"]), ("part.failed:n1:memory size weak", "n1 메모리가 503 GB에서 440 GB로 줄어듦"))
        self.assertIn("메모리 모듈이 빠졌거나", problem["detail"])
        self.sizes["n1"] = 515_000.0
        self.watch(60)
        self.assertEqual(self.opened(), [])

    def test_a_processor_that_is_gone_takes_its_memory_along(self):
        self.sizes["n1"], self.cores["n1"] = 257_000.0, 64
        self.assertIn("CPU 코어도 128개에서 64개로 줄었습니다", self.look(300).bad[0].detail)

    def test_who_took_memory_out_on_purpose_hears_a_week_of_it(self):
        self.sizes["n1"] = 451_000.0
        self.watch(6.9 * 24 * 60)
        self.assertEqual(len(self.opened()), 1)
        self.watch(0.3 * 24 * 60)
        self.assertEqual((self.opened(), self.book.items.get("part.failed:n1:memory size weak", {}).get("how")), ([], "gone"))
        self.sizes["n1"] = 380_000.0
        self.assertEqual(self.look(300).bad[0].title, "n1 메모리가 440 GB에서 371 GB로 줄어듦")

    def test_a_little_less_memory_is_a_new_kernel(self):
        self.sizes.update(n1=505_000.0, n2=512_000.0)
        self.virtual, self.sizes["n3"] = {"n3"}, 100_000.0
        self.assertEqual(self.look(300).bad, [])
        self.names.append("small")
        self.sizes["small"], self.cores["small"] = 8000.0, 4
        self.look(300)
        self.sizes["small"] = 6000.0
        self.assertEqual(self.look(300).bad, [])

    # --- connections ---

    def test_a_connection_that_comes_and_goes(self):
        self.lines = {("n1", "mlx5_0/1"): (signs.MOVING, 6.0)}
        self.watch(5)
        self.lines = {("n1", "mlx5_0/1"): (signs.MOVING, 5.0)}
        self.watch(10)
        problem, = self.open()
        self.assertEqual((problem["key"], problem["title"], alerts.is_urgent(problem["key"])), ("link.down:n1:mlx5_0/1 errors weak", "n1 InfiniBand 연결이 자꾸 끊겼다가 붙음 (mlx5_0)", False))
        self.assertIn("한 시간에 6번", problem["detail"])
        self.lines = {}
        self.watch(23 * 60)
        self.assertEqual(len(self.opened()), 1)  # At night nobody uses it, and in the morning it goes on. That is one problem.
        self.lines = {("n1", "mlx5_0/1"): (signs.MOVING, 5.0)}
        self.watch(5)
        self.lines = {}
        self.watch(23 * 60)
        self.assertEqual((len(self.opened()), self.book.past), (1, []))
        self.watch(2 * 60)
        self.assertEqual(self.opened(), [])

    def test_a_port_that_is_cut_is_told_as_that(self):
        self.lines = {("n1", "eno1"): (signs.MOVING, 9.0)}
        self.unplugged = {("n1", "eno1")}
        self.assertEqual(self.look(300).bad, [])
        # The cable that was bad for days is pulled out. Nobody can say that it is well now.
        self.unplugged = set()
        self.watch(10)
        self.unplugged, self.lines = {("n1", "eno1")}, {}
        self.watch(20 * 60)
        self.assertEqual(len(self.opened()), 1)

    def test_a_port_that_nobody_uses_any_more(self):
        """What the text advises: another card, another port, or the cable taken out for good. Nobody saw it get well, but there is nothing left to look at."""
        for change in (self.unplugged, self.absent):
            with self.subTest("without a cable" if change is self.unplugged else "gone"):
                self.lines = {("n1", "eno1"): (signs.BROKEN, 900.0)}
                self.watch(15)
                self.lines = {}
                change.add(("n1", "eno1"))
                self.watch(23 * 60)
                self.assertEqual(len(self.opened()), 1)
                self.watch(2 * 60)
                self.assertEqual((self.opened(), self.book.items["link.down:n1:eno1 errors weak"]["how"]), ([], "gone"))
                change.clear()
                self.watch(2 * 60)
                self.assertEqual(self.opened(), [])

    def test_a_cable_that_is_plugged_in_again_begins_its_quiet_day_anew(self):
        self.lines = {("n1", "eno1"): (signs.BROKEN, 900.0)}
        self.watch(15)
        self.lines, self.unplugged = {}, {("n1", "eno1")}
        self.watch(20 * 60)
        self.unplugged = set()
        self.watch(23 * 60)
        self.assertEqual(len(self.opened()), 1)
        self.watch(2 * 60)
        self.assertEqual((self.opened(), self.book.past[-1].get("how")), ([], None))

    def test_several_ports_that_nobody_uses_any_more(self):
        self.lines = {(name, "eno1"): (signs.BROKEN, 900.0) for name in ("n1", "n2", "n3")}
        self.watch(15)
        self.unplugged, self.lines = {*self.lines}, {}
        found = self.watch(24 * 60)
        self.book.update(found, self.now + 130)  # Between two looks the last one goes on to count.
        self.assertEqual((self.opened(), {item["how"] for item in self.book.items.values()}), ([], {"gone"}))

    def test_a_port_of_a_server_whose_ports_nobody_knows(self):
        self.lines = {("n1", "eno1"): (signs.BROKEN, 900.0)}
        self.watch(15)
        self.lines, self.absent = {}, {("n1", port) for port in ("eno1", "eno2", "mlx5_0/1")}
        self.watch(25 * 60)
        self.assertEqual(len(self.opened()), 1)

    def test_what_the_switch_says_is_not_told_twice(self):
        self.lines, self.by_switch = {("n1", "eno1"): (signs.BROKEN, 500.0), ("n1", "mlx5_0/1"): (signs.BROKEN, 1500.0)}, {"n1"}
        found = self.look(300)
        self.assertEqual([problem.title for problem in found.bad], ["n1 InfiniBand 연결에 전송 오류가 늘고 있음 (mlx5_0)"])
        self.assertIn("15분에 1,500개", found.bad[0].detail)
        port = lambda what, peer, level="warn": {"what": what, "level": level, "peer": peer}  # noqa: E731
        rows = [{"ports": {"1": port("전송 오류가 늘고 있음", {"name": "n1"}), "2": port("연결 끊김", {"name": "n2"}), "3": port("자꾸 끊겼다가 붙음", None), "4": port("", {"name": "n4"}, "ok")}}]
        self.assertEqual(signs.told_by_switches(rows), {"n1"})

    def test_several_servers_are_one_problem(self):
        self.lines = {(name, "eno1"): (signs.BROKEN, 200.0) for name in ("n1", "n2")}
        self.look(300)
        self.lines |= {(name, "eno1"): (signs.BROKEN, 5000.0) for name in ("n3", "n4")}
        self.now -= 100  # Nobody heard of the first two yet.
        self.watch(10)
        problem, = self.open()
        self.assertEqual((problem["title"], problem["servers"], problem["server"]), ("서버 4대의 네트워크 연결에 전송 오류가 늘고 있음", ["n1", "n2", "n3", "n4"], ""))
        self.assertTrue(problem["detail"].startswith("n1, n2, n3, n4 · "))
        key = problem["key"]
        self.lines[("n5", "eno1")] = (signs.BROKEN, 200.0)
        self.watch(10)
        self.assertEqual([(row["key"], len(row["servers"])) for row in self.open()], [(key, 5)])
        # Hours later it is something else.
        self.watch(120)
        self.lines[("n6", "eno1")] = (signs.BROKEN, 200.0)
        self.watch(10)
        self.assertEqual(sorted(self.opened()), ["n6 네트워크 연결에 전송 오류가 늘고 있음 (eno1)", "서버 5대의 네트워크 연결에 전송 오류가 늘고 있음"])
        self.lines = {}
        self.watch(25 * 60)
        self.assertEqual((self.opened(), {word for word in self.book.seen if word.startswith("line-errors")}), ([], set()))

    def test_two_networks_and_two_ports_of_one_server(self):
        self.lines = {**{(name, "mlx5_0/1"): (signs.MOVING, 5.0) for name in ("n1", "n2", "n3")}, ("n4", "eno1"): (signs.BROKEN, 100.0), ("n4", "eno2"): (signs.BROKEN, 100.0), ("n5", "eno1"): (signs.BROKEN, 100.0)}
        self.assertEqual(sorted(problem.title for problem in self.look(300).bad), [
            "n4 네트워크 연결에 전송 오류가 늘고 있음 (eno1)", "n4 네트워크 연결에 전송 오류가 늘고 있음 (eno2)", "n5 네트워크 연결에 전송 오류가 늘고 있음 (eno1)", "서버 3대의 InfiniBand 연결이 자꾸 끊겼다가 붙음"])

    def test_servers_that_left(self):
        self.lines = {(name, "eno1"): (signs.BROKEN, 200.0) for name in ("n1", "n2", "n3")}
        self.uncorrected = {"n1"}
        self.watch(10)
        self.names, self.there, self.lines = ["n4", "n5", "n6"], {"n4", "n5", "n6"}, {}  # Its error is still among those of the last hour.
        self.watch(10)
        self.assertEqual((self.opened(), {item.get("how") for item in self.book.items.values()}), ([], {"gone"}))
        self.assertFalse([word for word in self.book.seen if signs.is_word(word) and ":n1:" in word])

    # --- the rest ---

    def test_a_restart_forgets_nothing(self):
        memory = signs.remembered({"memory-usual:fe80::1:515000:128", "line-errors:n1:mlx5_0/1:2:6:0:12", "memory-day:n1:739600:1", "memory-asked:*:1798070400:1798066800:0", "gpus:n1:8", "memory-usual:n1", "memory-less:n1:x:1", ""})
        self.assertEqual({kind: table for kind, table in memory.items() if table}, {"memory-usual": {"fe80::1": (515000, 128)}, "line-errors": {"n1:mlx5_0/1": (2, 6, 0, 12)}, "memory-day": {"n1:739600": (1,)}, "memory-asked": {"*": (1798070400, 1798066800, 0)}})
        self.assertEqual((signs.is_word("memory-day:n1:739600:1"), signs.is_word("gpus:n1:8")), (True, False))

    def test_which_problems_are_its_own(self):
        own = ("part.failed:n1:memory errors", "part.failed:n1:memory size weak", "link.down:n1:mlx5_0/1 errors weak", "link.down:*1798070400:Ethernet errors weak")
        others = ("part.failed:n1:memory:DIMM A7", "part.failed:n1:fan:Fan 1 weak", "link.down:n1:eno1 weak", "link.down:sw1:port Eth1/1 weak")
        self.assertEqual(([key for key in own if signs.is_mine(key)], [key for key in others if signs.is_mine(key)]), ([*own], []))

    def test_every_text_has_its_english(self):
        self.uncorrected, self.corrected, self.sizes["n2"], self.sizes["n3"], self.cores["n3"] = {"n1"}, {"n4"}, 451_000.0, 257_000.0, 64
        for day in range(3):
            self.look(DAY)
        said = [*self.look(300).bad]
        for what in (signs.MOVING, signs.BROKEN):
            self.lines = {("n5", "eno1"): (what, 5000.0), **{(name, "mlx5_0/1"): (what, 5000.0) for name in ("n1", "n2", "n3")}}
            said += self.look(300).bad
            self.book.seen = {word for word in self.book.seen if not word.startswith("line-errors")}
        self.assertGreater(len(said), 7)
        for problem in said:
            for text in (problem.title, problem.detail):
                self.assertIsNone(language.KOREAN.search(language.say(text, "en")), text)


class Prometheus:
    """A small cluster. bad: a part of a question -> its rows, as (server, value, more labels). errors: which errors of the memory -> server and time of each."""

    def __init__(self):
        self.names, self.bad, self.asked, self.fails, self.memory, self.cores = ["gpu01", "gpu02", "mgmt"], {}, [], (), {}, {}
        self.errors, self.silent, self.now = {"correctable": [], "uncorrectable": []}, set(), NOW

    def __call__(self, path, params=None):
        query = params["query"]
        self.asked.append(query)
        if any(part in query for part in self.fails):
            raise HTTPException(status_code=503, detail="gone")
        row = lambda value, name, **labels: {"metric": {"instance": f"{name}:9100", **labels}, "value": [0, str(value)]}  # noqa: E731
        if query == signs.SIZES:
            return {"result": [row(self.memory.get(name, 512 << 30), name) for name in self.names if name not in self.silent]}
        if query == signs.CORES:
            return {"result": [row(self.cores.get(name, 128), name, job="node") for name in self.names if name not in self.silent]}
        if query == signs.COUNTED:
            return {"result": [row(1, name) for name in self.names[:2] if name not in self.silent]}
        if within := re.search(r"node_edac_(\w+)_errors_total\[(\d+)s\](?: offset (\d+)s)?", query):
            which, span, back = within[1], int(within[2]), int(within[3] or 0)
            return {"result": [row(1, name) for name, when in self.errors[which] if self.now - back - span < when <= self.now - back]}
        if "node_uname_info" in query:
            return {"result": [row(1, name, nodename=name) for name in self.names]}
        return {"result": [row(value, name, **labels) for part, rows in self.bad.items() if part in query for name, value, labels in rows]}


class Looking(unittest.TestCase):
    """The same with the questions that D-aquila asks."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder, self.cluster, self.now, self.boards = Path(folder.name), Prometheus(), NOW, []
        ports = {name: {"eno1": devices.Port(True, 1e9), "mlx5_0/1": devices.Port(True, 25e9)} for name in self.cluster.names}
        for place, name, value in (
            (d_aquila, "IS_WINDOWS", False), (d_aquila, "prometheus", self.cluster), (d_aquila, "storage_view", lambda: {"filesystems": [], "servers": []}), (d_aquila, "gear_view", lambda: []),
            (d_aquila, "LOOKED", {**d_aquila.LOOKED, "nodes": [{"name": "n-one", "hostname": "gpu01", "addr": "gpu01", "state": "IDLE"}]}), (d_aquila, "DEVICES", {**d_aquila.DEVICES, "ports": {**ports, "n-one": ports["gpu01"]}}),
            (d_aquila, "HARDWARE_FACTS", {"at": 1.0, "servers": {"gpu01": {"vendor": "Dell Inc.", "model": "R760", "cores": 128}, "gpu02": {"vendor": "QEMU", "model": "Standard PC", "cores": 4}}, "names": set(), "switches": {}}),
            (d_aquila, "SIGNS", {**d_aquila.SIGNS, "at": -math.inf}), (d_aquila.LEDGER, "zone", timezone.utc), (socket, "gethostname", lambda: "mgmt.example.org"),
            (d_aquila, "WATCHER", alerts.Watcher(self.folder, [], dict, lambda: alerts.Writer("Demo"))),
        ):
            patch = mock.patch.object(place, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def look(self, later=0):
        self.now += later
        self.cluster.now = self.now
        d_aquila.SIGNS["at"] = -math.inf
        with mock.patch.object(d_aquila.time, "time", lambda: self.now):
            found = d_aquila.look_at_signs()
        d_aquila.WATCHER.problems.update(found, self.now)
        return found

    def test_a_healthy_cluster_is_asked_seldom(self):
        self.assertEqual((self.look().bad, d_aquila.SIGNS["counted"], d_aquila.SIGNS["lines"]), ([], 2, True))
        asked = len(self.cluster.asked)
        self.assertLess(asked, 13)  # It is midnight, so the corrected errors of two days are asked for.
        d_aquila.look_at_signs()
        self.assertEqual(len(self.cluster.asked), asked)

    def test_everything_at_once(self):
        self.look()
        self.cluster.memory = {"gpu01": 448 << 30, "gpu02": 256 << 30}  # The second one is a virtual server.
        self.cluster.errors["uncorrectable"] = [("gpu01", self.now)]
        self.cluster.bad = {
            "carrier_changes": [("gpu02", 7.1, {"device": "eno1"}), ("gpu02", 5, {"device": "strange:name"})],
            "symbol_error": [("gpu01", 640.3, {"device": "mlx5_0", "port": "1"}), ("gpu01", 200, {"device": "mlx5_0", "port": "1"})],
        }
        self.assertEqual(sorted((problem.key, problem.server) for problem in self.look(300).bad), [
            ("link.down:gpu02:eno1 errors weak", "gpu02"), ("link.down:n-one:mlx5_0/1 errors weak", "n-one"), ("part.failed:n-one:memory errors", "n-one"), ("part.failed:n-one:memory size weak", "n-one")])
        self.assertIn("line-errors:n-one:mlx5_0/1:1:640:0:0", d_aquila.WATCHER.problems.seen)
        self.look(300)
        # The boards list none of this, and do not end it.
        with mock.patch.object(d_aquila, "files_were_read", lambda _files: True):
            left = d_aquila.parts_that_left([{"name": "n-one", "source": "bmc", "reach": "ok", "old": False, "parts": {"memory": [{"name": "DIMM A1", "level": "ok"}]}}])
        self.assertEqual(left, set())

    def test_prometheus_that_fails_halfway(self):
        self.look()
        self.cluster.errors["uncorrectable"] = [("gpu02", self.now + 100)]
        self.cluster.bad = {"carrier_changes": [("gpu02", 7, {"device": "eno1"})]}
        self.look(300)
        for part in ("MemTotal", "node_uname", "edac", "carrier", "errs_total"):
            with self.subTest(part):
                self.cluster.fails = (part,)
                self.assertFalse({key for key in self.look(300).good if key.startswith(("link.down:gpu02", "part.failed:gpu02:memory errors")) and not key.endswith("errors weak")})
        self.cluster.fails = ()
        self.assertEqual(len(self.look(300).bad), 2)

    def asks(self, minutes):
        for _ in range(minutes // 5):
            self.look(300)

    def titles(self):
        return [item["title"] for item in d_aquila.WATCHER.problems.items.values() if item["opened"] and not item.get("closed")]

    def test_errors_while_nobody_looked(self):
        """D-aquila was off for a night. Prometheus was not, or was off as well and knows only the numbers from before and after."""
        self.asks(60)
        self.cluster.errors["uncorrectable"] = [("gpu02", self.now + 1800)]
        self.cluster.silent = {"gpu02"}
        self.now += 10 * 3600
        self.asks(10)  # The others were asked again first.
        self.assertEqual(self.titles(), ["gpu02 메모리 고장"])
        self.cluster.silent = set()
        self.asks(120)
        self.assertEqual(self.titles(), ["gpu02 메모리 고장"])
        self.assertEqual(d_aquila.WATCHER.problems.seen & {"memory-errors:gpu02:uncorrected:0:0"}, set())  # The night is over, and quiet looks count again.

    def test_the_first_look_after_a_night_reaches_back_for_an_hour(self):
        self.asks(60)
        before = self.now
        self.now += 10 * 3600
        self.asks(5)
        for later, back in ((30, self.now - before), (45, None)):
            self.cluster.asked.clear()
            self.asks(later)
            span = int(re.search(r"uncorrectable_errors_total\[(\d+)s", " ".join(self.cluster.asked[-20:]))[1])
            self.assertEqual(span > 10 * 3600, back is not None)

    def test_a_burst_before_midnight_is_one_day(self):
        midnight = NOW - NOW % DAY + DAY
        self.cluster.errors["correctable"] = [("gpu01", midnight + day * DAY - 1800) for day in (0, 1)]
        self.asks(int(2 * DAY // 60))
        noted = sorted(word for word in d_aquila.WATCHER.problems.seen if word.startswith("memory-day"))
        self.assertEqual((len(noted), self.titles()), (2, []))
        self.cluster.errors["correctable"].append(("gpu01", self.now + 60))  # A third day.
        self.asks(10)
        self.assertEqual(self.titles(), ["n-one 메모리 이상 징후"])

    def test_corrected_errors_count_for_the_day_on_which_they_came(self):
        self.look()
        self.cluster.errors["correctable"] = [("gpu01", self.now + day * DAY + 3600) for day in range(3)]
        self.now += 3.5 * DAY
        self.asks(10)
        self.assertEqual(self.titles(), ["n-one 메모리 이상 징후"])

    def test_one_server_alone_that_counts_and_is_silent_now(self):
        self.cluster.names = ["gpu02", "mgmt"]
        self.look()
        self.cluster.errors["uncorrectable"], self.cluster.silent = [("gpu02", self.now + 60)], {"gpu02"}
        self.asks(10)
        self.assertEqual((self.titles(), d_aquila.SIGNS["counted"]), (["gpu02 메모리 고장"], 1 if "mgmt" in self.cluster.names[:2] else 0))

    def test_the_cores_are_asked_in_the_same_moment(self):
        """The facts of the servers are some minutes old, and would still say 128."""
        self.look()
        self.cluster.memory, self.cluster.cores = {"gpu01": 256 << 30}, {"gpu01": 64}
        self.assertIn("CPU 코어도 128개에서 64개로", self.look(300).bad[0].detail)

    def test_ports_that_could_not_be_asked_are_not_gone(self):
        before = d_aquila.DEVICES["ports"]
        rows = [{"metric": {"instance": "gpu02:9100"}, "value": 0.0}]
        for fails in (d_aquila.WIRES, d_aquila.INFINIBAND):
            with mock.patch.object(d_aquila, "asked_strictly", lambda query: None if query == fails else rows if "node_time_seconds" in query else []):
                d_aquila.judge_exporters([], devices.remembered(()), self.now)
            self.assertIs(d_aquila.DEVICES["ports"], before)

    def test_windows_has_no_prometheus(self):
        with mock.patch.object(d_aquila, "IS_WINDOWS", True):
            self.assertEqual((self.look(), self.cluster.asked), (alerts.Findings(), []))

    def test_the_questions(self):
        """Only what is too much comes back, never the numbers of all ports."""
        for question in (signs.moving(), *signs.broken(), signs.memory_errors("correctable", 3600), signs.memory_errors("correctable", 600, 300)):
            with self.subTest(question):
                self.assertEqual([question.count(sign) for sign in "({["], [question.count(sign) for sign in ")}]"])
                self.assertEqual(question.count('"') % 2, 0)
                self.assertRegex(question, ">=|> 0")
        self.assertIn("/ 2 >= 5", signs.moving())
        self.assertIn(">= 100 and increase(node_network_receive_errs_total", signs.broken()[0])


if __name__ == "__main__":
    unittest.main()
