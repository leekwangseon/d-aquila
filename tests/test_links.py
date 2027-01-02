"""How servers and switches are connected, and who is hit when a switch fails."""

from __future__ import annotations

import importlib.util
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from backend import links


ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("fabric_links", ROOT / "scripts" / "fabric-links.py")
program = importlib.util.module_from_spec(spec)
spec.loader.exec_module(program)

SAID = """
#
# Topology file: generated on Sat Jan  2 10:00:00 2027
#
vendid=0x2c9
devid=0xd2f0
switchguid=0xb8599f0300000001(b8599f0300000001)
Switch	41 "S-b8599f0300000001"		# "MF0;ib-leaf1:MQM8700/U1" enhanced port 0 lid 1 lmc 0
[1]	"H-b8599f03000000a1"[1](b8599f03000000a1) 		# "gpu01 mlx5_0" lid 5 4xHDR
[2]	"H-b8599f03000000a2"[1](b8599f03000000a2) 		# "gpu02.cluster HCA-1" lid 6 4xHDR
[39]	"S-b8599f0300000009"[1]		# "MF0;ib-core:MQM8700/U1" lid 9 4xHDR
[40]	"S-b8599f0300000009"[2]		# "MF0;ib-core:MQM8700/U1" lid 9 4xHDR
[41]	"H-b8599f03000000ff"[1](b8599f03000000ff) 		# "Mellanox Technologies Aggregation Node" lid 30 4xHDR

Switch	41 "S-b8599f0300000002"		# "MF0;ib-leaf2:MQM8700/U1" enhanced port 0 lid 2 lmc 0
[1]	"H-b8599f03000000a3"[1](b8599f03000000a3) 		# "gpu03 mlx5_0" lid 7 4xHDR
[39]	"S-b8599f0300000009"[3]		# "MF0;ib-core:MQM8700/U1" lid 9 4xHDR

Switch	41 "S-b8599f0300000009"		# "MF0;ib-core:MQM8700/U1" enhanced port 0 lid 9 lmc 0
[1]	"S-b8599f0300000001"[39]		# "MF0;ib-leaf1:MQM8700/U1" lid 1 4xHDR
[2]	"S-b8599f0300000001"[40]		# "MF0;ib-leaf1:MQM8700/U1" lid 1 4xHDR
[3]	"S-b8599f0300000002"[39]		# "MF0;ib-leaf2:MQM8700/U1" lid 2 4xHDR

vendid=0x2c9
Ca	1 "H-b8599f03000000ff"		# "Mellanox Technologies Aggregation Node"
[1](b8599f03000000ff) 	"S-b8599f0300000001"[41]		# lid 30 lmc 0 "MF0;ib-leaf1:MQM8700/U1" lid 1 4xHDR
Ca	1 "H-b8599f03000000a1"		# "gpu01 mlx5_0"
[1](b8599f03000000a1) 	"S-b8599f0300000001"[1]		# lid 5 lmc 0 "MF0;ib-leaf1:MQM8700/U1" lid 1 4xHDR
Ca	1 "H-b8599f03000000a2"		# "gpu02.cluster HCA-1"
[1](b8599f03000000a2) 	"S-b8599f0300000001"[2]		# lid 6 lmc 0 "MF0;ib-leaf1:MQM8700/U1" lid 1 4xHDR
Ca	1 "H-b8599f03000000a3"		# "gpu03 mlx5_0"
[1](b8599f03000000a3) 	"S-b8599f0300000002"[1]		# lid 7 lmc 0 "MF0;ib-leaf2:MQM8700/U1" lid 2 4xHDR
"""
SERVERS = {"gpu01", "gpu02", "gpu03", "cpu01"}
LEAF1, LEAF2, CORE = (f"S-b8599f030000000{number}" for number in (1, 2, 9))


def server_of(name):
    return name if name in SERVERS else ""


def read(said):
    return [dict(zip(("a", "a_name", "a_port", "b", "b_name", "b_port", "speed"), map(str, cable))) for cable in program.cables(said)]


def without(*ends):
    """The same network, and the cables with these ends are gone: (device, port). No port: all of them."""
    return [one for one in read(SAID) if not any(node in one[end] and port in (None, one[f"{end}_port"]) for node, port in ends for end in "ab")]


def switch(name, ports, reach="ok", **more):
    rows = {str(at): {"name": str(at), "type": "ethernet", "state": "up", "level": "ok", "speed": 25e9, "peer": {"name": peer}, **one} for at, (peer, one) in enumerate(ports)}
    return {"name": name, "label": name, "kind": "switch", "reach": reach, "ports": rows, **more}


class Program(unittest.TestCase):
    def test_every_cable_is_told_once(self):
        found = program.cables(SAID)
        self.assertEqual(len(found), 7)
        self.assertIn(("H-b8599f03000000a1", "gpu01 mlx5_0", 1, LEAF1, "MF0;ib-leaf1:MQM8700/U1", 1, "4xHDR"), found)

    def test_a_strange_name_does_not_break_the_file(self):
        text = program.as_text([("H-1", 'a"b\\c\n', 1, "S-1", "", 2, "")], 5)
        self.assertEqual(text, 'd_aquila_fabric_read_seconds 5\nd_aquila_fabric_link{a="H-1",a_name="a\\"b\\\\c ",a_port="1",b="S-1",b_name="",b_port="2",speed=""} 1\n')

    def test_who_asks(self):
        with tempfile.TemporaryDirectory() as folder:
            port = Path(folder, "sys/class/infiniband/mlx5_0/ports/1")
            port.mkdir(parents=True)
            self.assertFalse(program.connected(folder))
            (port / "link_layer").write_text("InfiniBand\n")
            (port / "state").write_text("4: ACTIVE\n")
            self.assertTrue(program.connected(folder))
            (port / "link_layer").write_text("Ethernet\n")
            self.assertFalse(program.connected(folder))  # The same card with Ethernet.
            self.assertFalse(program.manages(folder))
            Path(folder, "proc/77").mkdir(parents=True)
            Path(folder, "proc/77/comm").write_text("opensm\n")
            self.assertTrue(program.manages(folder))

    def test_no_answer_leaves_the_last_one(self):
        with tempfile.TemporaryDirectory() as folder:
            file = Path(folder, "fabric.prom")
            with mock.patch.object(program, "connected", return_value=True), mock.patch.object(program, "ask", return_value=""), mock.patch("sys.argv", ["x", "--always", "--out", str(file)]):
                self.assertEqual((program.main(), file.exists()), (0, False))
                with mock.patch.object(program, "ask", return_value=SAID) as ask:
                    program.main()
                    program.main()  # Not again so soon.
                self.assertEqual((ask.call_count, file.read_text().count("\n")), (1, 8))


class Cables(unittest.TestCase):
    def setUp(self):
        self.fabric = links.Fabric()
        self.fabric.take([(1000, read(SAID))])

    def judge(self, now=5000, **more):
        about = {"server_of": server_of, "off": set(), "told": set(), "watched": set(), "known": ()} | more
        return links.judge(self.fabric, now, **about)

    def test_names(self):
        for node, said, name in (
            ("S-1", "MF0;ib-sw01:MQM8700/U1", "ib-sw01"), ("S-1", "MF0;dir1:CS8500/L03/U1", "dir1/L03"), ("S-1", "SwitchX -  Mellanox Technologies", ""), ("S-1", "core one", "core one"),
            ("H-1", "gpu01 mlx5_0", "gpu01"), ("H-1", "gpu02.cluster HCA-1", "gpu02"), ("H-1", "MT4123 ConnectX6   Mellanox Technologies", ""), ("H-1", "", ""),
        ):
            self.assertEqual(links.name_in_fabric(node, said), name, said)

    def test_all_is_well(self):
        found = self.judge(now=1100)
        self.assertEqual((found.bad, len(found.good)), ([], 3 + 3 + 2))

    def test_a_cable_between_switches(self):
        self.fabric.take([(1600, without((LEAF1, "40")))])
        [problem] = self.judge(now=1700).bad
        self.assertEqual((problem.title, problem.since), ("InfiniBand 스위치 ib-leaf1, ib-core 사이의 케이블 1개가 끊김", 1600))
        self.assertIn("케이블 2개 중 1개가 남아", problem.detail)
        self.assertIn("포트 40에", problem.detail)
        self.assertEqual(self.judge(now=1700, watched={"ib-core"}).bad, [])  # It says so itself.
        self.fabric.take([(2200, read(SAID))])
        self.assertIn(problem.key, self.judge(now=2300).good)

    def test_a_dead_switch_is_one_problem(self):
        for at in (1600, 2200):
            self.fabric.take([(at, without((LEAF2, None)))])
        [problem] = self.judge(now=2300).bad
        self.assertEqual(problem.title, "InfiniBand 스위치 ib-leaf2의 모든 연결이 끊김")
        self.assertIn("gpu03", problem.detail)

    def test_the_cable_of_a_server(self):
        self.fabric.take([(1600, without((LEAF1, "2")))])
        self.assertEqual(self.judge(now=1700).bad, [])  # It may only have been started again.
        self.fabric.take([(2200, without((LEAF1, "2")))])
        self.assertEqual([(one.title, one.server) for one in self.judge(now=2300).bad], [("gpu02 InfiniBand 연결 끊김", "gpu02")])
        self.assertEqual(self.judge(now=2300, off={"gpu02"}).bad, [])
        self.assertEqual(self.judge(now=2300, told={"gpu02"}).bad, [])

    def test_a_cable_that_was_moved_or_given_up(self):
        moved = [{**one, "b_port": "7"} if one["a"].endswith("a2") else one for one in read(SAID)]
        self.fabric.take([(1600, moved)])
        self.assertFalse([one for one in self.fabric.cables.values() if "gone" in one])
        gone = [one for one in moved if not one["a"].endswith("a1")]
        self.fabric.take([(2200, gone)])
        self.fabric.take([(2200 + links.ACCEPT_AFTER, gone)])
        key = "link.down:fabric H-b8599f03000000a1 1"
        found = self.judge(now=2300 + links.ACCEPT_AFTER, known=[key])
        self.assertEqual((found.bad, found.gone), ([], {key}))

    def test_an_old_reading_says_nothing(self):
        self.fabric.take([(1600, without((LEAF1, "2")))])
        found = self.judge(now=1600 + links.OLD + 1, known=["link.down:fabric x"])
        self.assertEqual((found.bad, found.good, found.gone), ([], set(), set()))

    def test_it_is_remembered(self):
        again = links.Fabric()
        again.load(self.fabric.as_data())
        self.assertEqual(again.as_data(), self.fabric.as_data())
        for broken in (None, [], {"cables": 3}, {"cables": {"x": 1}}, {"read": "x", "cables": {}}):
            again.load(broken)
            self.assertEqual(again.cables, {})

    def test_the_newest_of_two_servers_counts(self):
        rows = [{"metric": {"__name__": "d_aquila_fabric_read_seconds", "instance": name}, "value": at} for name, at in (("a", 5.0), ("b", 9.0))]
        rows += [{"metric": {"__name__": "d_aquila_fabric_link", "instance": name, **read(SAID)[at]}, "value": 1.0} for at, name in enumerate("ab")]
        self.assertEqual([(at, [one["a"] for one in several]) for at, several in links.readings(rows)], [(5.0, [read(SAID)[0]["a"]]), (9.0, [read(SAID)[1]["a"]])])
        self.assertEqual(links.readings([]), [])
        self.assertEqual([self.fabric.take([(at, read(SAID))]) for at in (900, 1000, 1001, 1001)], [False, False, True, False])
        self.assertFalse(self.fabric.take([]))  # Nobody could ask.

    def test_two_networks_do_not_know_of_each_other(self):
        """gpu01 has a port in each of them. Each is read by a server of its own, at another time."""
        other = [{"a": "H-b8599f03000000a1", "a_name": "gpu01 mlx5_0", "a_port": "2", "b": "S-x", "b_name": "MF0;st1:MQM8700/U1", "b_port": "1", "speed": ""},
                 {"a": "H-b8599f03000000b9", "a_name": "cpu01 mlx5_0", "a_port": "1", "b": "S-x", "b_name": "MF0;st1:MQM8700/U1", "b_port": "2", "speed": ""}]
        for at in (1300, 1900, 2500):
            for several in ([(at, other), (at - 300, read(SAID))], [(at, other), (at + 300, read(SAID))]):
                self.assertTrue(self.fabric.take(several))
                self.assertFalse(self.fabric.take(several))
                found = self.judge(now=several[1][0] + 305)
                self.assertEqual((found.bad, len(found.good)), ([], 3 + 3 + 2 + 3))
        # One is not read any more. The other is, and what is broken in it is told.
        late = 2800 + links.OLD
        for at in (late, late + 600):
            self.fabric.take([(at, without((LEAF2, None))), (2500, other)])
        found = self.judge(now=late + 605, known=["link.down:fabric S-x"])
        self.assertEqual([one.place for one in found.bad], [f"fabric {LEAF2}"])
        self.assertEqual((found.gone, [key for key in found.good if "S-x" in key or "b9" in key]), (set(), []))
        [net] = links.pictures([], self.fabric, {}, server_of, set(), {}, late + 605)
        self.assertEqual({one["name"]: one["state"] for one in net["switches"]}, {"ib-core": "ok", "ib-leaf1": "ok", "ib-leaf2": "down", "st1": "unknown"})
        # A cable goes from one into the other. The rest of the first one stays as it is.
        moved = [*other, {"a": "H-b8599f03000000a3", "a_name": "gpu03 mlx5_0", "a_port": "1", "b": "S-x", "b_name": "MF0;st1:MQM8700/U1", "b_port": "3", "speed": ""}]
        self.fabric.take([(6000, read(SAID)), (6000, other)])
        self.fabric.take([(6000, read(SAID)), (6300, moved)])
        self.assertEqual([key for key, one in self.fabric.cables.items() if "gone" in one or "a3" in key], ["H-b8599f03000000a3:1-S-x:3"])
        self.fabric.take([(2500 + links.ACCEPT_AFTER + 6300, read(SAID))])
        self.assertEqual(self.judge(now=9000 + links.ACCEPT_AFTER, known=["link.down:fabric S-x"]).gone, {"link.down:fabric S-x"})

    def test_a_network_that_breaks_in_two(self):
        """Each of the two servers that read it sees only its half. Only the cables in between are broken."""
        core = without((LEAF2, None))
        leaf = [one for one in read(SAID) if LEAF2 in (one["a"], one["b"]) and CORE not in (one["a"], one["b"])]
        for turn in range(1, 5):
            for several in ([(1000 + 600 * turn, core), (700 + 600 * turn, leaf)], [(1000 + 600 * turn, core), (1300 + 600 * turn, leaf)]):
                self.fabric.take(several)
                self.assertEqual([one.title for one in self.judge(now=1305 + 600 * turn).bad], ["InfiniBand 스위치 ib-leaf2, ib-core 사이의 케이블 1개가 끊김"], several[1][0])

    def test_two_servers_that_read_the_same_network(self):
        cut = without((LEAF1, "40"))
        self.assertFalse(self.fabric.take([(1000, read(SAID)), (1000, read(SAID))]))
        self.fabric.take([(1600, cut), (1300, read(SAID))])
        self.assertEqual(self.judge(now=1610).bad, [])  # The older one may just not know yet.
        self.fabric.take([(1600, cut), (1900, cut)])
        self.assertEqual([one.since for one in self.judge(now=1910).bad], [1900])
        self.fabric.take([(2200, cut), (1300, read(SAID))])  # The old one again, as after a start of Prometheus.
        self.assertEqual(len(self.judge(now=2210).bad), 1)

    def test_a_switch_that_is_cut_off_altogether(self):
        """Its only cable to the others was taken out, and the port over there is in use again at once."""
        new = {"a": "H-b8599f03000000c7", "a_name": "cpu01 mlx5_0", "a_port": "1", "b": CORE, "b_name": "MF0;ib-core:MQM8700/U1", "b_port": "3", "speed": ""}
        cut = [*without((LEAF2, None)), new]
        for first in ([(1600, cut)], [(1600, cut), (1000, read(SAID))]):  # Prometheus passes on what the server itself knows a minute earlier.
            self.fabric = links.Fabric()
            for several in ([(1000, read(SAID))], first, [(1600, cut), (1600, cut)], [(2200, cut)]):
                self.fabric.take(several)
            self.assertEqual([one.server for one in self.judge(now=2205).bad], ["gpu03"])
            self.assertEqual(sum(LEAF2 in key for key in self.fabric.cables), 1)

    def test_a_server_that_comes_back_gets_time(self):
        for at in (1600, 2200, 2800):  # It is off for half an hour,
            self.fabric.take([(at, without((LEAF1, "2")))])
            self.assertEqual(self.judge(now=at + 5, off={"gpu02"}).bad, [])
        self.assertEqual(self.judge(now=2900).bad, [])  # and is on again before anybody has read the network.
        self.fabric.take([(3400, without((LEAF1, "2")))])
        self.assertEqual(self.judge(now=3405).bad, [])
        self.fabric.take([(4000, without((LEAF1, "2")))])
        self.assertEqual([(one.server, one.since) for one in self.judge(now=4005).bad], [("gpu02", 2805)])

    def test_the_file_of_the_version_before(self):
        before = self.fabric.as_data()
        before = {**before, "cables": {key: {name: value for name, value in one.items() if name != "read"} for key, one in before["cables"].items()}}
        self.fabric.load(before)
        self.fabric.take([(1600, without((LEAF1, "40")))])
        self.assertEqual(len(self.judge(now=1700).bad), 1)


class Picture(unittest.TestCase):
    def draw(self, gears=(), fabric=None, leaves=None, off=(), now=1100):
        return links.pictures(list(gears), fabric or links.Fabric(), leaves or {}, server_of, set(off), {"gpu01": "첫째"}, now)

    def test_servers_on_the_same_switches_stand_together(self):
        both = [("gpu01", {}), ("gpu02", {}), ("core", {})]
        [net] = self.draw([switch("leaf1", both), switch("leaf2", both), switch("core", [("leaf1", {}), ("leaf2", {}), ("campus", {})])])
        self.assertEqual([(one["name"], one["tier"], one["lost"], one["slower"]) for one in net["switches"]], [("core", 2, [], []), ("leaf1", 1, [], ["gpu01", "gpu02"]), ("leaf2", 1, [], ["gpu01", "gpu02"])])
        self.assertEqual([(one["kind"], one["switches"], [member["label"] for member in one["members"]]) for one in net["groups"]], [("other", ["core"], ["campus"]), ("server", ["leaf1", "leaf2"], ["첫째", "gpu02"])])
        self.assertEqual([(one["a"], one["b"], one["count"]) for one in net["links"]], [("core", "leaf1", 1), ("core", "leaf2", 1)])  # Told by both, and still one cable.

    def test_who_is_cut_off(self):
        gears = [switch("leaf1", [("gpu01", {}), ("gpu02", {}), ("core", {})]), switch("leaf2", [("gpu03", {}), ("core", {})]), switch("core", [("leaf1", {}), ("leaf2", {})])]
        [net] = self.draw(gears)
        hit = {one["name"]: (one["lost"], one["slower"]) for one in net["switches"]}
        self.assertEqual(hit, {"core": (["gpu03"], []), "leaf1": (["gpu01", "gpu02"], []), "leaf2": (["gpu03"], [])})
        self.assertEqual(links.only_way(gears, "leaf1", server_of), ["gpu01", "gpu02"])
        self.assertEqual(links.only_way(gears, "nobody", server_of), [])

    def test_states(self):
        cut = {"state": "down", "level": "bad", "speed": None}
        leaf = [("gpu01", {}), ("gpu02", cut), ("gpu03", {"state": "down", "level": "free"}), ("cpu01", {})]
        [net] = self.draw([switch("leaf1", leaf)], off=["cpu01"])
        self.assertEqual({one["name"]: one["state"] for one in net["groups"][0]["members"]}, {"gpu01": "ok", "gpu02": "cut", "cpu01": "off"})
        unknown = {"state": "unknown", "level": "unknown"}
        [net] = self.draw([switch("leaf1", [("gpu01", unknown)], reach="silent"), switch("leaf2", [("gpu01", {})])])
        self.assertEqual(([one["state"] for one in net["switches"]], net["groups"][0]["members"][0]["state"]), (["down", "ok"], "part"))

    def test_infiniband(self):
        fabric = links.Fabric()
        fabric.take([(1000, read(SAID))])
        [net] = self.draw([switch("sw-a", [], called="ib-leaf1")], fabric)
        self.assertEqual((net["kind"], [(one["name"], one["tier"], one["state"], one.get("gear")) for one in net["switches"]]), ("infiniband", [("ib-core", 2, "ok", None), ("ib-leaf1", 1, "ok", "sw-a"), ("ib-leaf2", 1, "ok", None)]))
        self.assertEqual(sorted((one["count"], one["speed"]) for one in net["links"]), [(1, 200e9), (2, 200e9)])
        fabric.take([(1600, without((LEAF2, None)))])
        [net] = self.draw([], fabric, now=1700)
        self.assertEqual([(one["state"], one["lost"]) for one in net["switches"] if one["name"] == "ib-leaf2"], [("down", ["gpu03"])])  # Also now that all its cables look cut.
        [net] = self.draw([], fabric, now=1600 + links.OLD + 1)
        self.assertEqual({one["state"] for one in net["switches"]}, {"unknown"})

    def test_slurm_only_where_nobody_else_knows(self):
        leaves = {"gpu01": "s1", "gpu02": "s1", "gpu03": "s2"}
        [net] = self.draw(leaves=leaves)
        self.assertEqual((net["kind"], [(one["name"], one["lost"]) for one in net["switches"]]), ("slurm", [("s1", ["gpu01", "gpu02"]), ("s2", ["gpu03"])]))
        self.assertEqual({member["state"] for group in net["groups"] for member in group["members"]}, {"unknown"})
        self.assertEqual([one["kind"] for one in self.draw([switch("leaf1", [("gpu01", {})])], leaves=leaves)], ["ethernet"])
        self.assertEqual(self.draw(), [])

    def test_a_large_cluster_is_quick(self):
        import time
        names = [f"n{number:04}" for number in range(1000)]
        gears = [switch(f"leaf{at:02}", [(name, {}) for name in names[at * 25:at * 25 + 25]] + [(f"core{one}", {}) for one in range(4)]) for at in range(40)] + [switch(f"core{one}", [(f"leaf{at:02}", {}) for at in range(40)]) for one in range(4)]
        begun = time.process_time()
        [net] = links.pictures(gears, links.Fabric(), {}, lambda name: name, set(), {}, 0)
        self.assertLess(time.process_time() - begun, 5)
        self.assertEqual((len(net["groups"]), {len(one["lost"]) for one in net["switches"] if one["tier"] == 1}, {len(one["lost"]) for one in net["switches"] if one["tier"] == 2}), (40, {25}, {0}))


class InTheProgram(unittest.TestCase):
    """What backend/d_aquila.py makes of it."""

    def setUp(self):
        from backend import d_aquila

        self.d_aquila, folder = d_aquila, tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "fabric.json"
        self.patch(FABRIC=links.Fabric(), FABRIC_PATH=self.path, FABRIC_LOOK={"at": -1e9, "found": None, "read": False}, FABRIC_SECONDS=0, IS_WINDOWS=False, asked_strictly=lambda *_: [], own_numbers=lambda _: self.rows,
                   gear_view=lambda: self.gears, server_called=lambda: server_of, servers_off=lambda: set(), rack_layout=lambda: ({}, [], [], {}), jobs_on_servers=lambda: {"gpu01": ["7"]},
                   LOOKED={"nodes": [{"name": "gpu01"}]}, HARDWARE_FACTS={**d_aquila.HARDWARE_FACTS, "switches": {}, "servers": {}})
        self.gears, self.rows = [], self.reading(time.time() - 60)

    def patch(self, **values):
        for name, value in values.items():
            patched = mock.patch.object(self.d_aquila, name, value)
            patched.start()
            self.addCleanup(patched.stop)

    def reading(self, at, *gone):
        cables = without(*gone)
        return [{"metric": {"__name__": "d_aquila_fabric_read_seconds"}, "value": at}, *({"metric": {"__name__": "d_aquila_fabric_link", **cable}, "value": 1.0} for cable in cables)]

    def test_a_cable_that_is_gone_is_told_also_after_a_restart(self):
        self.assertFalse(self.d_aquila.has_links())
        self.assertEqual(self.d_aquila.look_at_fabric().bad, [])
        self.assertTrue(self.d_aquila.has_links())
        self.patch(FABRIC=links.Fabric(), FABRIC_LOOK={"at": -1e9, "found": None, "read": False})  # The program starts again and has only the file.
        for ago in (30, 20):  # One reading alone can miss a cable.
            self.rows = self.reading(time.time() - ago, (LEAF1, "1"))
            self.d_aquila.look_at_fabric()
        self.assertEqual([(problem.kind, problem.server) for problem in self.d_aquila.look_at_fabric().bad], [("link.down", "gpu01")])

    def test_the_page_gets_the_nets_and_the_jobs(self):
        self.d_aquila.look_at_fabric()
        asked = []
        self.patch(session_user=lambda _: {"username": "kim"}, require_permission=lambda _, right: asked.append(right), has_permission=lambda *_: True)
        answer = self.d_aquila.get_links(username="")
        self.assertEqual(([net["kind"] for net in answer["nets"]], answer["jobs"], asked), (["infiniband"], {"gpu01": ["7"]}, ["ops.view"]))
        self.patch(has_permission=lambda *_: False)
        self.assertEqual(self.d_aquila.get_links(username="")["jobs"], {})  # Somebody who may not see the jobs.
        self.patch(FABRIC=links.Fabric())
        self.assertEqual(self.d_aquila.get_links(username=""), {"nets": [], "read": None, "jobs": {}})


if __name__ == "__main__":
    unittest.main()
