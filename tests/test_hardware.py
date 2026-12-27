"""Checks of the rack view: heights, racks found from names and switches, and places. They need neither root nor Slurm."""

import sys
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi import HTTPException  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from backend import d_aquila, hardware  # noqa: E402


def server(name, units=2, group=None, seat=None):
    return {"kind": "server", "name": name, "units": units, "units_from": "guess", "group": group, "seat": seat}


def standing(servers):
    return {row["name"]: (row["rack"], row["start_u"]) for row in servers}


class Heights(unittest.TestCase):
    def test_known_models(self):
        for vendor, model, units in (
            ("Dell Inc.", "PowerEdge R650", 1), ("Dell Inc.", "PowerEdge R750xa", 2), ("Dell Inc.", "PowerEdge R7525", 2), ("Dell Inc.", "PowerEdge R6525", 1),
            ("Dell Inc.", "PowerEdge XE9680", 6), ("Dell Inc.", "PowerEdge XE9680L", 4), ("Dell Inc.", "PowerEdge R940", 3), ("Dell Inc.", "PowerEdge R940xa", 4),
            ("HPE", "ProLiant DL360 Gen10", 1), ("HPE", "ProLiant DL380 Gen10 Plus", 2), ("Lenovo", "ThinkSystem SR650 -[7X06CTO1WW]-", 2), ("Lenovo", "ThinkSystem SR670 V2", 3),
            ("NVIDIA", "DGXA100 920-23687-2530-000", 6), ("NVIDIA", "DGXH100", 8),
            ("Supermicro", "SYS-420GP-TNAR", 4), ("Supermicro", "SYS-821GE-TNHR", 8), ("Supermicro", "AS -4124GO-NART", 4), ("Supermicro", "SYS-620P-TRT", 2),
            ("Supermicro", "SYS-6019P-WTR", 1), ("Supermicro", "SYS-6029P-TRT", 2), ("Supermicro", "SYS-2029BT-HNC0R", 1), ("Supermicro", "SYS-521GE-TNRT", 5),
            ("ASUSTeK COMPUTER INC.", "RS720A-E11-RS24U", 2), ("ASUSTeK COMPUTER INC.", "ESC8000A-E11", 4), ("GIGABYTE", "G593-SD0-AAX1", 5), ("GIGABYTE", "R182-Z90-00", 1),
        ):
            self.assertEqual(hardware.height_of(vendor, model), (units, "model"), model)

    def test_unknown_models_are_guessed_and_say_so(self):
        self.assertEqual(hardware.height_of("", ""), (2, "guess"))
        self.assertEqual(hardware.height_of("Somebody", "Box 9000", 8, "a100"), (4, "guess"))
        self.assertEqual(hardware.height_of("Somebody", "Box 9000", 8, "NVIDIA H200"), (8, "guess"))
        self.assertEqual(hardware.height_of("Somebody", "Box 9000", 8, "NVIDIA H100 NVL"), (4, "guess"))
        self.assertEqual(hardware.height_of("QEMU", "Standard PC (Q35 + ICH9, 2009)", 8), (1, "guess"))

    def test_texts_of_mainboard_makers_are_no_names(self):
        for text in ("To Be Filled By O.E.M.", "Default string", "System Product Name", "", None, "Not Specified"):
            self.assertEqual(hardware.clean(text), "", text)
        with tempfile.TemporaryDirectory() as folder:
            for name, text in (("sys_vendor", "ASUSTeK COMPUTER INC.\n"), ("product_name", "System Product Name\n"), ("board_name", "Pro WS W790E-SAGE\n")):
                Path(folder, name).write_text(text)
            self.assertEqual(hardware.own_model(Path(folder)), {"vendor": "ASUSTeK COMPUTER INC.", "model": "Pro WS W790E-SAGE"})
        self.assertEqual(hardware.own_model(Path("/does/not/exist")), {"vendor": "", "model": ""})

    def test_only_disks_count(self):
        self.assertEqual(hardware.count_disks(["sda", "sdb", "nvme0n1", "nvme0c0n1", "dm-0", "loop3", "sr0", "md127", "sdaa"]), 4)


class Shelves(unittest.TestCase):
    def test_only_bays_with_a_disk_count(self):
        """Of a server that is off nobody knows which bays are empty."""
        box = {"id": "a", "host": "", "called": "a", "vendor": "", "model": "", "units": 2, "units_from": "guess", "slots": [{"state": state, "model": model, "serial": ""} for state, model in (("ok", "M"), ("empty", ""), ("unknown", "M"), ("unknown", ""))]}
        self.assertEqual(hardware.shelf(box, None)["disks"], 2)


class Names(unittest.TestCase):
    def test_racks_in_names(self):
        for name, found in (
            ("rack03-gpu1", ("03", None)), ("r03u12", ("03", 12)), ("r3n07", ("3", None)), ("r1i0n4", ("1", None)), ("gpu-r12-03", ("12", None)),
            ("node-rack2-05", ("2", None)), ("a01u12", ("A01", 12)), ("a01-u7.example.org", ("A01", 7)),
        ):
            self.assertEqual(hardware.rack_of_name(name), found, name)

    def test_other_names_have_no_rack(self):
        for name in ("gpu01", "cpu16", "login1", "r740-1", "node001", "tracker1", "rocky9", "n1", "dgx-a100-03", "server-r2d2"):
            self.assertIsNone(hardware.rack_of_name(name), name)

    def test_hosts_of_slurm(self):
        self.assertEqual(hardware.expand_hosts("gpu[01-03,07],login1"), ["gpu01", "gpu02", "gpu03", "gpu07", "login1"])
        self.assertEqual(hardware.expand_hosts("r[1-2]n[1-2]"), ["r1n1", "r1n2", "r2n1", "r2n2"])
        self.assertEqual(hardware.expand_hosts("n[1-999999999]"), [])

    def test_only_leaf_switches_count(self):
        text = "SwitchName=leaf1 Level=0 LinkSpeed=1 Nodes=n[1-2]\nSwitchName=leaf2 Level=0 LinkSpeed=1 Nodes=n3\nSwitchName=top Level=1 LinkSpeed=1 Nodes=n[1-3] Switches=leaf[1-2]\n"
        self.assertEqual(hardware.leaf_switches(text), {"n1": "leaf1", "n2": "leaf1", "n3": "leaf2"})


class Places(unittest.TestCase):
    def test_servers_stand_in_the_order_of_their_names(self):
        servers = [server(f"n{number}") for number in (10, 2, 1)]
        racks = hardware.arrange(servers)
        self.assertEqual(standing(servers), {"n1": ("auto-1", 1), "n2": ("auto-1", 3), "n10": ("auto-1", 5)})
        self.assertEqual([(rack["name"], rack["units"]) for rack in racks], [("랙 1", 42)])

    def test_a_single_server_also_stands_in_a_full_rack(self):
        self.assertEqual([rack["units"] for rack in hardware.arrange([server("a")])], [42])

    def test_nothing_overlaps_in_a_large_cluster(self):
        servers = [server(f"cpu{number:03}", 1 + number % 3) for number in range(300)] + [server(f"gpu{number:02}", 8) for number in range(20)]
        racks = {rack["id"]: rack for rack in hardware.arrange(servers)}
        taken = set()
        for row in servers:
            self.assertLessEqual(row["start_u"] + row["units"] - 1, racks[row["rack"]]["units"])
            for unit in range(row["start_u"], row["start_u"] + row["units"]):
                self.assertNotIn((row["rack"], unit), taken)
                taken.add((row["rack"], unit))

    def test_moving_one_server_leaves_the_others_alone(self):
        before = [server(f"n{number:02}") for number in range(30)]
        hardware.arrange(before)
        after = [server(f"n{number:02}") for number in range(30)]
        hardware.arrange(after, [], [{"name": "n03", "rack": "auto-2", "start_u": 30, "units": 2}])
        changed = {name for name, place in standing(after).items() if place != standing(before)[name]}
        self.assertEqual(changed, {"n03"})
        self.assertEqual(standing(after)["n03"], ("auto-2", 30))
        self.assertEqual([row["name"] for row in after if row["pinned"]], ["n03"])

    def test_a_server_makes_way_for_a_chosen_place(self):
        servers = [server("a"), server("b"), server("c")]
        hardware.arrange(servers, [], [{"name": "c", "rack": "auto-1", "start_u": 1, "units": 2}])
        self.assertEqual(standing(servers), {"c": ("auto-1", 1), "b": ("auto-1", 3), "a": ("auto-1", 5)})

    def test_places_that_cannot_be_are_ignored(self):
        saved = [{"id": "x", "name": "X", "units": 10}]
        for pin in ({"rack": "gone", "start_u": 1}, {"rack": "x", "start_u": 10}, {"rack": "x"}, {}):
            servers = [server("a")]
            hardware.arrange(servers, saved, [{"name": "a", "units": 2, **pin}, "nonsense", {"name": "missing", "rack": "x", "start_u": 1}])
            self.assertEqual((servers[0]["rack"], servers[0]["start_u"], servers[0]["pinned"]), ("x", 1, False), pin)

    def test_places_of_older_versions_are_read(self):
        servers = [server("a"), server("b")]
        hardware.arrange(servers, [], [{"name": "b", "node": "b", "units": 4, "startU": 20, "rackIndex": 0}])
        self.assertEqual(standing(servers)["b"], ("auto-1", 20))
        saved = [{"id": "x", "name": "X", "units": 42}, {"id": "y", "name": "Y", "units": 42}]
        servers = [server("a"), server("b")]
        hardware.arrange(servers, saved, [{"name": "b", "units": 4, "startU": 20, "rackIndex": 1}])
        self.assertEqual((servers[1]["rack"], servers[1]["start_u"], servers[1]["units"], servers[1]["units_from"]), ("y", 20, 4, "saved"))

    def test_a_guessed_rack_is_high_enough_for_the_chosen_places(self):
        for start, units in ((13, 42), (41, 42), (44, 45)):
            servers = [server("a"), server("b")]
            racks = hardware.arrange(servers, [], [{"name": "a", "rack": "auto-1", "start_u": start, "units": 2}])
            self.assertEqual((standing(servers)["a"], racks[0]["units"]), (("auto-1", start), units))

    def test_groups_get_their_own_racks(self):
        servers = [server("r1u5", 2, {"name": "1", "from": "name"}, 5), server("r2n1", 2, {"name": "2", "from": "name"}), server("login", 2)]
        racks = hardware.arrange(servers)
        self.assertEqual(standing(servers), {"r1u5": ("name-1", 5), "r2n1": ("name-2", 1), "login": ("auto-3", 1)})
        self.assertEqual([rack["name"] for rack in racks], ["랙 1", "랙 2", "랙 3"])

    def test_a_switch_with_more_servers_than_a_rack_holds(self):
        servers = [server(f"n{number:02}", 2, {"name": "leaf1", "from": "switch"}) for number in range(50)]
        racks = hardware.arrange(servers)
        self.assertEqual([rack["name"] for rack in racks], ["leaf1", "leaf1 (2)", "leaf1 (3)"])

    def test_saved_racks_stay_even_when_empty(self):
        servers = [server("a", 8)]
        racks = hardware.arrange(servers, [{"id": "low", "name": "Low", "units": 6}, {"id": "b", "name": "B", "units": 20, "pdu_watts": 5000}])
        self.assertEqual([(rack["id"], rack["units"], rack["watts_max"]) for rack in racks], [("low", 6, 0), ("b", 20, 5000)])
        self.assertEqual(standing(servers), {"a": ("b", 1)})


class Looking(unittest.TestCase):
    def setUp(self):
        self.looks = 0
        self.config = {"facility_layout": d_aquila.default_facility_layout(), "access_model": d_aquila.default_access_model()}
        for patch in (
            mock.patch.object(d_aquila, "RUNTIME_CONFIG", self.config), mock.patch.object(d_aquila, "session_user", side_effect=lambda cookie: cookie),
            mock.patch.object(d_aquila, "user_role", side_effect=lambda user: user), mock.patch.object(d_aquila, "save_runtime_config"), mock.patch.object(d_aquila, "audit"),
            mock.patch.object(d_aquila, "hardware_servers", side_effect=self.look), mock.patch.dict(d_aquila.RACKS_SHARED, answer=b""),
        ):
            patch.start()
            self.addCleanup(patch.stop)

    def look(self):
        self.looks += 1
        return [{**server("a"), "watts": None, "watts_from": ""}]

    def ask(self, role, path="/api/hardware", **values):
        return TestClient(d_aquila.app, cookies={d_aquila.SESSION_COOKIE: role}).request("POST" if values else "GET", path, **values)

    def test_everybody_sees_the_racks(self):
        for role in ("admin", "operator", "viewer", "user"):
            answer = self.ask(role)
            self.assertEqual((answer.status_code, [row["name"] for row in answer.json().get("servers", [])]), (200, ["a"]), role)
        self.assertEqual(self.ask("").status_code, 401)

    def test_seeing_is_not_moving_and_not_the_other_pages(self):
        layout = {"version": d_aquila.hardware_view()["version"], "servers": []}
        self.assertEqual(self.ask("user", "/api/hardware/layout", json=layout).status_code, 403)
        for path in ("/api/logs", "/api/history/nodes", "/api/admin"):
            self.assertEqual(self.ask("user", path).status_code, 403, path)

    def test_an_administrator_can_close_the_racks(self):
        self.config["access_model"]["permissions"]["racks.view"] = ["admin", "operator"]
        self.assertEqual([self.ask(role).status_code for role in ("admin", "operator", "viewer", "user")], [200, 200, 403, 403])

    def test_many_readers_share_one_answer_until_something_changes(self):
        for _ in range(5):
            shown = self.ask("user").json()
        self.assertEqual(self.looks, 1)
        moved = [{"name": "a", "rack": "auto-1", "start_u": 9, "units": 2, "pinned": True}]
        self.assertEqual(self.ask("admin", "/api/hardware/layout", json={"version": shown["version"], "servers": moved}).status_code, 200)
        self.assertEqual(standing(self.ask("user").json()["servers"]), {"a": ("auto-1", 9)})

    def test_an_old_answer_is_not_shown_again(self):
        self.ask("user")
        d_aquila.RACKS_SHARED["at"] -= d_aquila.RACKS_SHARED_SECONDS + 1
        self.ask("user")
        self.assertEqual(self.looks, 2)


def device(name, units=1, high=True, near=(), group=None, seat=None):
    return {**server(f"gear:{name}", units, group, seat), "kind": hardware.GEAR, "high": high, "near": list(near)}


class SwitchesAndPower(unittest.TestCase):
    """What is asked over the network stands in the racks as well, but it comes after the servers."""

    def place(self, servers, devices, racks=(), pins=()):
        rows = [*(dict(row) for row in servers), *(dict(row) for row in devices)]
        self.racks = hardware.arrange(rows, racks, pins)
        return standing(rows)

    def test_a_new_device_moves_no_server(self):
        servers = [server(f"n{number:02d}") for number in range(1, 31)]
        before = self.place(servers, [])
        after = self.place(servers, [device("leaf01", near=["n01"]), device("ups01", 6, high=False), device("spine01", 2)])
        self.assertEqual({name: after[name] for name in before}, before)
        self.assertEqual(len(after), 33)

    def test_a_switch_hangs_at_the_top_of_the_rack_where_most_of_its_servers_stand(self):
        servers = [server(f"n{number:02d}") for number in range(1, 31)]
        where = {name: rack for name, (rack, _start) in self.place(servers, []).items()}
        first, second = where["n01"], where["n30"]
        self.assertNotEqual(first, second)
        behind = [name for name, rack in where.items() if rack == second]
        found = self.place(servers, [device("leaf02", near=[*behind[:5], "n01"]), device("leaf03", near=behind[:3])])
        self.assertEqual((found["gear:leaf02"], found["gear:leaf03"]), ((second, 42), (second, 41)))

    def test_what_gives_power_goes_as_low_as_it_can(self):
        found = self.place([server("a"), server("b")], [device("ups01", 6, high=False), device("ats01", 1, high=False)])
        taken = sorted(unit for name, (_rack, start) in found.items() for unit in range(start, start + {"gear:ups01": 6, "gear:ats01": 1}.get(name, 2)))
        self.assertEqual(taken, sorted(set(taken)), "two in one place")
        self.assertLessEqual(max(taken), 13, "with room below, nothing hangs higher")

    def test_a_name_can_say_the_rack(self):
        racks = [{"id": "west", "name": "Rack 1", "units": 42}, {"id": "east", "name": "Rack 2", "units": 42}]
        found = self.place([server("a")], [device("sw-r02", group={"name": "02", "from": "name"}), device("sw-r02-u10", group={"name": "02", "from": "name"}, seat=10)], racks)
        self.assertEqual(found["gear:sw-r02"][0], "east")
        self.assertEqual(found["gear:sw-r02-u10"], ("east", 10))

    def test_without_room_there_is_one_more_rack(self):
        servers = [server(f"n{number:02d}") for number in range(1, 22)]
        found = self.place(servers, [device("ups01", 6, high=False)])
        self.assertEqual(len(self.racks), 2)
        self.assertNotIn(found["gear:ups01"][0], {rack for name, (rack, _start) in found.items() if name != "gear:ups01"})

    def test_one_that_somebody_moved_stays_there_and_knows_its_automatic_place(self):
        servers = [server("a"), server("b")]
        usual = self.place(servers, [device("leaf01", near=["a"])])["gear:leaf01"]
        rows = [*map(dict, servers), device("leaf01", near=["a"])]
        hardware.arrange(rows, (), [{"name": "gear:leaf01", "rack": usual[0], "start_u": 30, "units": 1}])
        moved = next(row for row in rows if row["name"] == "gear:leaf01")
        self.assertEqual((moved["rack"], moved["start_u"], moved["pinned"]), (usual[0], 30, True))
        self.assertEqual((moved["auto"]["rack"], moved["auto"]["start_u"]), usual)

    def test_how_high_a_device_is(self):
        for model, usual, sockets, stacked, units in (
            ("Smart-UPS SRT 10000 RM 6U", 2, 0, 1, (6, "model")), ("SMT1500RMI2U", 2, 0, 1, (2, "model")), ("5PX 3000i RT2U", 2, 0, 1, (2, "model")), ("Galaxy VS", 2, 0, 1, (2, "guess")),
            ("S5248F-ON", 1, 56, 1, (1, "model")), ("QM9790", 1, 64, 1, (1, "model")), ("DCS-7508", 1, 288, 1, (4, "guess")), ("C9300-48P", 1, 56, 3, (3, "model")), ("", 1, 0, 1, (1, "model")),
        ):
            with self.subTest(model=model):
                self.assertEqual(hardware.device_units(model, usual, sockets, stacked), units)

    def test_nobody_reads_the_inner_name_of_a_device(self):
        names = ["node01", "gear:leaf01", "gear:ups01"]
        for labels in ({"node01": "leaf01"}, {"node01": "LEAF01"}, {"gear:ups01": "leaf01"}, {"gear:leaf01": "ups01"}):
            with self.subTest(labels=labels), self.assertRaises(ValueError) as told:
                hardware.check_labels(labels, names)
            self.assertNotIn("gear:", str(told.exception))
        self.assertEqual(hardware.check_labels({"gear:leaf01": "core switch"}, names), {"gear:leaf01": "core switch"})
        rack = [{"id": "r1", "name": "Rack 1", "units": 10}]
        for rows in ([("gear:ups01", 8, 6)], [("gear:ups01", 1, 6), ("node01", 5, 2)]):
            with self.subTest(rows=rows), self.assertRaises(ValueError) as told:
                hardware.check_layout(rack, [{"name": name, "rack": "r1", "start_u": start, "units": units} for name, start, units in rows])
            self.assertIn("ups01", str(told.exception))
            self.assertNotIn("gear:", str(told.exception))


class Saving(unittest.TestCase):
    def setUp(self):
        self.config = {"facility_layout": d_aquila.default_facility_layout(), "access_model": d_aquila.default_access_model()}
        self.names = ["a", "b", "c"]
        for patch in (
            mock.patch.object(d_aquila, "RUNTIME_CONFIG", self.config), mock.patch.object(d_aquila, "save_runtime_config"), mock.patch.object(d_aquila, "audit"),
            mock.patch.object(d_aquila, "session_user", side_effect=lambda cookie: cookie), mock.patch.object(d_aquila, "has_permission", side_effect=lambda user, _key: user == "root"),
            mock.patch.object(d_aquila, "hardware_servers", side_effect=lambda: [{**server(name), "watts": None, "watts_from": ""} for name in self.names]),
        ):
            patch.start()
            self.addCleanup(patch.stop)

    def save(self, moves=None, user="root", version=None, **values):
        """Sends what the screen shows, with some servers moved."""
        view = d_aquila.hardware_view()
        servers = [{key: row[key] for key in ("name", "rack", "start_u", "units", "pinned")} for row in view["servers"]]
        for row in servers:
            row.update({**(moves or {}).get(row["name"], {}), **({"pinned": True} if row["name"] in (moves or {}) else {})})
        return d_aquila.set_hardware_layout(d_aquila.RackLayoutRequest(version=version or view["version"], servers=servers, **values), user)

    def refused(self, status, *args, **values):
        with self.assertRaises(HTTPException) as caught:
            self.save(*args, **values)
        self.assertEqual(caught.exception.status_code, status, caught.exception.detail)
        return caught.exception.detail

    def test_only_administrators_may_move_servers(self):
        self.refused(403, {"b": {"start_u": 9}}, user="operator")
        self.assertEqual(d_aquila.default_permission_matrix()["racks.arrange"], ["admin"])
        self.assertEqual(self.config["facility_layout"]["devices"], [])

    def test_a_place_is_kept_and_shown_to_everyone(self):
        shown = self.save({"b": {"start_u": 9}})
        self.assertEqual(standing(shown["servers"]), {"a": ("auto-1", 1), "b": ("auto-1", 9), "c": ("auto-1", 5)})
        self.assertEqual(standing(d_aquila.hardware_view()["servers"]), standing(shown["servers"]))
        self.assertEqual([row["name"] for row in self.config["facility_layout"]["devices"]], ["b"])

    def test_two_people_do_not_overwrite_each_other(self):
        old = d_aquila.hardware_view()["version"]
        self.save({"b": {"start_u": 9}})
        self.refused(409, {"a": {"start_u": 7}}, version=old)

    def test_servers_that_are_away_keep_their_place_and_name(self):
        self.config["facility_layout"].update(devices=[{"name": "away", "rack": "auto-1", "start_u": 7, "units": 2}], labels={"away": "Repair"})
        self.save({"b": {"start_u": 9}}, labels={"a": "First"})
        self.assertEqual([row["name"] for row in self.config["facility_layout"]["devices"]], ["b", "away"])
        self.assertEqual(self.config["facility_layout"]["labels"], {"away": "Repair", "a": "First"})

    def test_bad_places_are_refused(self):
        racks = [{"id": "auto-1", "name": "X", "units": 20}]
        for moves in ({"a": {"start_u": 4}}, {"a": {"start_u": 20}}, {"a": {"start_u": 0}}, {"a": {"start_u": 1000}}, {"a": {"start_u": "7"}}, {"a": {"rack": ""}}, {"a": {"units": 0}}):
            self.refused(422, moves, racks=racks)
        self.refused(422, racks=[{"id": "x"}, {"id": "x"}])

    def test_other_fields_of_a_rack_stay(self):
        self.config["facility_layout"]["racks"] = [{"id": "x", "name": "X", "units": 42, "room_id": "room-a", "pdu_watts": 1}]
        self.save(racks=[{"id": "x", "name": "Y", "units": 20, "pdu_watts": 9000}, {"id": "z", "name": "Z", "units": 42}])
        self.assertEqual(self.config["facility_layout"]["racks"][0], {"id": "x", "name": "Y", "units": 20, "room_id": "room-a", "pdu_watts": 9000})
        self.assertEqual(self.config["facility_layout"]["rooms"], d_aquila.default_facility_layout()["rooms"])

    def test_what_is_on_the_screen_is_what_stays(self):
        # A lower first rack would push servers into the next one. They stay where the administrator saw them.
        self.names = [f"n{number:02}" for number in range(25)]
        view = d_aquila.hardware_view()
        before = standing(view["servers"])
        self.assertEqual(before["n20"], ("auto-1", 41))
        shown = self.save(racks=[{"id": "auto-1", "name": "A", "units": 60}, {"id": "auto-2", "name": "B", "units": 42}])
        self.assertEqual(standing(shown["servers"]), before)
        self.assertEqual({row["name"] for row in shown["servers"] if row["pinned"]}, {"n21", "n22", "n23", "n24"})

    def test_a_changed_height_does_not_move_the_others(self):
        shown = self.save({"b": {"start_u": 7, "units": 4}})
        self.assertEqual(standing(shown["servers"]), {"a": ("auto-1", 1), "b": ("auto-1", 7), "c": ("auto-1", 5)})
        again = self.save({"a": {"start_u": 3}})
        self.assertEqual({row["name"]: row["units"] for row in again["servers"]}, {"a": 2, "b": 4, "c": 2})
        self.assertEqual([row["name"] for row in self.config["facility_layout"]["devices"]], ["a", "b"])

    def test_names_for_the_picture(self):
        shown = self.save(labels={"a": "  Big \u202e one\n", "b": "b", "c": ""})
        self.assertEqual({row["name"]: row["label"] for row in shown["servers"]}, {"a": "Big one", "b": "b", "c": "c"})
        self.assertEqual(self.config["facility_layout"]["labels"], {"a": "Big one"})
        shown = self.save(labels={})
        self.assertEqual(shown["servers"][0]["label"], "a")

    def test_no_name_is_used_twice(self):
        self.assertIn("b", self.refused(422, labels={"a": "B"}))
        self.refused(422, labels={"a": "Same", "b": "same"})

    def name(self, name, label, user="root"):
        rows = [{"name": name} for name in self.names]
        with mock.patch.object(d_aquila, "nodes", return_value={"nodes": rows[:2], "others": rows[2:]}), mock.patch.object(d_aquila, "gear_view", return_value=[{"id": "gear:leaf01"}]):
            return d_aquila.set_server_name(d_aquila.ServerNameRequest(name=name, label=label), user)

    def test_one_server_gets_a_name_without_the_edit_mode(self):
        self.config["facility_layout"]["labels"] = {"b": "Second", "away": "Repair"}
        before = d_aquila.hardware_view()["version"]
        answer = self.name("c", " Big  storage ")
        self.assertEqual(answer["labels"], {"b": "Second", "away": "Repair", "c": "Big storage"})
        shown = d_aquila.hardware_view()
        self.assertEqual({row["name"]: row["label"] for row in shown["servers"]}, {"a": "a", "b": "Second", "c": "Big storage"})
        # The page needs both to go on with an edit of the racks that was open at the same time.
        self.assertEqual((answer["before"], answer["version"]), (before, shown["version"]))
        self.assertEqual(self.name("b", "")["labels"], {"away": "Repair", "c": "Big storage"})

    def test_a_switch_gets_a_name_in_the_same_way(self):
        self.assertEqual(self.name("gear:leaf01", "Top switch")["labels"], {"gear:leaf01": "Top switch"})
        with self.assertRaises(HTTPException) as caught:
            self.name("a", "top switch")
        self.assertEqual(caught.exception.status_code, 422)

    def test_a_name_for_one_server_that_does_not_fit_is_refused(self):
        self.config["facility_layout"]["labels"] = {"away": "Repair"}
        for status, values in ((403, ("a", "First", "operator")), (404, ("x", "First")), (422, ("a", "B")), (422, ("a", "repair"))):
            with self.assertRaises(HTTPException) as caught:
                self.name(*values)
            self.assertEqual(caught.exception.status_code, status)
        self.assertEqual(self.config["facility_layout"]["labels"], {"away": "Repair"})


class SomebodyElsesPrometheus(unittest.TestCase):
    """Exporters are asked by an address, several behind one of them, and boards by an address that nobody knows."""

    def setUp(self):
        self.known, self.last, self.values = [], [], {}
        for name, value in (
            ("prometheus", self.prometheus), ("BOARDS_AT", {"servers": {}}), ("own_numbers", lambda _file: []), ("READINGS", mock.Mock(watts=lambda: {})), ("BOARDS", mock.Mock(take=lambda wait: d_aquila.NO_BOARDS)),
            ("WATCHER", mock.Mock(problems=mock.Mock(seen=set()))), ("METERED", {"count": 0, "own": set(), "servers": 0}), ("STARTED", time.monotonic() - 100),
        ):
            patch = mock.patch.object(d_aquila, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        patch = mock.patch.object(d_aquila.power, "meter", return_value=None)
        patch.start()
        self.addCleanup(patch.stop)

    def prometheus(self, _path, params):
        query = params["query"]
        if self.known is None and "node_uname_info" in query:
            raise HTTPException(status_code=503, detail="busy")
        if "node_uname_info" in query:
            named = self.last if "timestamp" in query else self.known
            return {"result": [{"metric": {"instance": instance, "nodename": name}, "value": [0, str(when)]} for instance, name, when in named]}
        return {"result": [row for word, rows in self.values.items() if word in query for row in rows]}

    def disks(self, instance, *serials):
        labels = {"instance": instance, "job": "node"}
        self.values.setdefault("d_aquila_disks", []).extend([{"metric": {"__name__": "d_aquila_disks_read_seconds", **labels}, "value": [0, str(time.time())]}, {"metric": {"__name__": "d_aquila_disk_box", **labels, "box": "raid0-32", "bays": str(len(serials)), "inside": "1", "whole": "1"}, "value": [0, "1"]}] + [
            {"metric": {"__name__": "d_aquila_disk", **labels, "box": "raid0-32", "slot": str(slot), "serial": serial, "model": "M", "state": "ok"}, "value": [0, "1"]} for slot, serial in enumerate(serials)])

    def draw(self, query, **watts):
        self.values[query] = [{"metric": {"instance": instance.replace("_", ".")}, "value": [0, str(value)]} for instance, value in watts.items()]

    def test_several_servers_behind_one_address(self):
        self.known = [("head:9101", "node01.example.org", 1), ("head:9102", "node02", 1), ("10.0.0.3:9100", "node03", 1)]
        names = d_aquila.hardware_names()
        self.assertEqual(names, {"head:9101": "node01", "head:9102": "node02", "10.0.0.3": "node03"})
        self.values["node_hwmon"] = [{"metric": {"instance": instance}, "value": [0, str(value)]} for instance, value in (("head:9101", 400), ("head:9102", 700), ("10.0.0.3:9100", 100))]
        self.assertEqual(d_aquila.hardware_power(names), {"node01": 400, "node02": 700, "node03": 100})
        self.disks("head:9101", "A")
        self.disks("head:9102", "B")
        last = {}
        self.assertEqual({box["host"]: box["slots"][0]["serial"] for box in d_aquila.disks_of_servers(last)}, {"node01": "A", "node02": "B"})
        # Which of them answers, and that one that is off for weeks does not leave its address to the others.
        self.values["(up)"] = [{"metric": {"instance": instance}, "value": [0, value]} for instance, value in (("head:9101", "0"), ("head:9102", "1"))]
        found = d_aquila.beside_slurm([], names, {}, {"filesystems": [], "servers": []}, d_aquila.answers_of(names))
        self.assertEqual([(row["name"], row["state"]) for row in found if row["kind"] == "watched"], [("node01", "DOWN"), ("node02", "MONITORED")])
        rows = [{"instance": instance, "job": "node-exporter", "answered": True} for instance in ("head:9101", "head:9102", "10.0.0.3:9100")]
        d_aquila.WATCHER.problems.seen.add("server:head node02")  # From before.
        self.assertEqual(d_aquila.note_servers(rows, names), {"head": "head", "10.0.0.3": "node03"})
        del self.known[0]
        self.assertEqual(d_aquila.hardware_names(), names)
        d_aquila.note_servers(rows[1:], names)
        self.assertEqual({key: name for key, name in d_aquila.hardware_names().items() if name != "head"}, {"head": "node02", "10.0.0.3": "node03"})

    def test_the_newest_name_of_an_address(self):
        """Prometheus gives both names of the last day, in the order of the alphabet."""
        self.last = [("10.0.0.11:9100", "old01", 1000), ("10.0.0.11:9100", "new01", 2000)]
        for order in (1, -1):
            self.known = [("10.0.0.11:9100", "new01", 1), ("10.0.0.11:9100", "old01", 1)][::order]
            self.assertEqual(d_aquila.hardware_names(), {"10.0.0.11": "new01"})
        self.last = self.last[:1]  # The other one came in a minute ago.
        self.assertEqual(d_aquila.hardware_names(), {"10.0.0.11": "new01"})

    def test_a_question_for_the_names_that_fails(self):
        self.known = [("10.0.0.11:9100", "node01", 1)]
        self.disks("10.0.0.11:9100", "A", "B")
        last = {}
        self.assertEqual([box["host"] for box in d_aquila.disks_of_servers(last)], ["node01"])
        self.known = None
        self.assertEqual([box["host"] for box in d_aquila.disks_of_servers(last)], ["node01"])
        # What was filed under the address by an older D-aquila goes as soon as the name is known.
        self.known = []
        d_aquila.disks_of_servers(last)
        self.assertEqual(set(last), {"node01", "10.0.0.11"})
        self.known = [("10.0.0.11:9100", "node01", 1)]
        self.assertEqual([box["host"] for box in d_aquila.disks_of_servers(last)], ["node01"])
        self.assertEqual(set(last), {"node01"})

    def test_a_board_known_only_by_its_address_is_not_another_server(self):
        self.known = [("node01:9100", "node01", 1), ("node02:9100", "node02", 1)]
        self.values["node_hwmon"] = [{"metric": {"instance": f"node0{number}:9100"}, "value": [0, "495"]} for number in (1, 2)]
        self.enterContext(mock.patch.object(d_aquila.socket, "gethostname", return_value="node01"))
        self.draw("ipmi_dcmi", **{"10_0_1_1": 500, "10_0_1_2": 510})
        self.assertEqual(d_aquila.power_numbers(), {"watts:node01": 495, "watts:node02": 495, "power": 1010})
        self.assertEqual(d_aquila.METERED["count"], 2)
        # Only one of the boards is asked: then the servers know more.
        self.draw("ipmi_dcmi", **{"10_0_1_1": 500})
        self.assertEqual(d_aquila.power_numbers()["power"], 990)
        # Three servers, and only the first has a meter: these may be the boards of the other two.
        self.known.append(("node03:9100", "node03", 1))
        del self.values["node_hwmon"][1]
        self.draw("ipmi_dcmi", **{"10_0_1_2": 500, "10_0_1_3": 600})
        self.assertEqual(d_aquila.power_numbers(), {"watts:10.0.1.2": 500, "watts:10.0.1.3": 600, "watts:node01": 495, "power": 1595})
        self.draw("ipmi_dcmi", **{"10_0_1_1": 500})
        # Nobody else knows the power: then the boards are all there is.
        del self.values["node_hwmon"]
        d_aquila.WATCHER.problems.seen.clear()
        self.assertEqual(d_aquila.power_numbers(), {"watts:10.0.1.1": 500, "power": 500})
        # An administrator wrote down whose board it is.
        d_aquila.BOARDS_AT["servers"] = {"10.0.1.1": "node01"}
        self.assertEqual(d_aquila.power_numbers(), {"watts:node01": 500, "power": 500})


class Finding(unittest.TestCase):
    def setUp(self):
        # The machine that runs these tests may have a storage and sensors of its own. test_lustre.py and test_power.py are about those.
        for patch in (mock.patch.object(d_aquila, "server_has", return_value=False), mock.patch.object(d_aquila, "BOARDS", d_aquila.InTime(lambda: d_aquila.NO_BOARDS, d_aquila.NO_BOARDS))):
            patch.start()
            self.addCleanup(patch.stop)

    def test_servers_are_put_together_from_every_source(self):
        answers = {
            "last_over_time(node_uname_info[1d])": [({"instance": f"10.0.0.{last}:9100", "nodename": name}, 1) for last, name in ((1, "gpu01.example.org"), (9, "store1"), (8, "store2"), (7, "sold"))],
            "last_over_time(node_dmi_info[1d])": [({"instance": "10.0.0.1:9100", "system_vendor": "Dell Inc.", "product_name": "PowerEdge XE9680", "product_serial": "ABC1234"}, 1)],
            "node_uname_info": [({"instance": "10.0.0.1:9100", "release": "5.14.0"}, 1)],
            "node_dmi_info": [({"instance": "10.0.0.1:9100", "bios_version": "2.4.4"}, 1), ({"instance": "10.0.0.8:9100", "bios_version": "Default string"}, 1)],
            "ipmi_bmc_info": [({"instance": "gpu01-bmc", "firmware_revision": "7.10"}, 1)],
            "group by (instance, Hostname, DCGM_FI_DRIVER_VERSION) (DCGM_FI_DEV_GPU_TEMP)": [({"instance": "10.0.0.1:9400", "Hostname": "3f2a", "DCGM_FI_DRIVER_VERSION": "550.90"}, 1)],
            "group by (instance, device) (last_over_time(node_disk_info[1d]))": [({"instance": "10.0.0.1:9100", "device": device}, 1) for device in ("nvme0n1", "nvme1n1", "dm-0")],
            "max by (instance) (up)": [({"instance": "10.0.0.1:9100"}, 1), ({"instance": "10.0.0.9:9100"}, 0), ({"instance": "10.0.0.8:9100"}, 1), ({"instance": "10.0.0.8:9400"}, 0)],
            "max by (instance, Hostname, gpu, modelName) (DCGM_FI_DEV_GPU_UTIL)": [({"instance": "10.0.0.1:9400", "Hostname": "3f2a", "gpu": str(index), "modelName": "NVIDIA H100"}, 50 + index) for index in (0, 1, 10)],
            "max by (instance, Hostname, gpu, modelName) (DCGM_FI_DEV_POWER_USAGE)": [({"instance": "10.0.0.1:9400", "gpu": "0", "modelName": "NVIDIA H100"}, 300)],
            "max by (instance) (ipmi_dcmi_power_consumption_watts)": [({"instance": "gpu01-bmc"}, 4200)],
        }

        def answer(_path, params=None):
            return {"result": [{"metric": labels, "value": [0, str(value)]} for labels, value in answers.get(params["query"], [])]}

        slurm = [{"name": "gpu01", "hostname": "gpu01", "addr": "gpu01", "state": "MIXED", "gres": "gpu:h100:8(S:0-1)", "gpu_total": 8, "gpu_alloc": 3, "cpu_total": 96, "version": "26.05.6"}]
        with mock.patch.object(d_aquila, "prometheus", side_effect=answer), mock.patch.object(d_aquila, "slurm_node_rows", return_value=slurm), mock.patch.object(
            d_aquila, "run_command", return_value=""
        ), mock.patch.object(d_aquila.socket, "gethostname", return_value="head"), mock.patch.object(d_aquila, "HARDWARE_FACTS", {"at": 0.0, "servers": {}, "names": set(), "switches": {}}):
            found = {row["name"]: row for row in d_aquila.hardware_servers()}
            # They are kept for some minutes. A server that comes in meanwhile does not have to wait for that.
            answers["last_over_time(node_dmi_info[1d])"].append(({"instance": "10.0.0.6:9100", "system_vendor": "Dell Inc.", "product_name": "PowerEdge R760xd2"}, 1))
            self.assertNotIn("new1", d_aquila.hardware_facts(d_aquila.hardware_names()))
            answers["last_over_time(node_uname_info[1d])"].append(({"instance": "10.0.0.6:9100", "nodename": "new1"}, 1))
            self.assertEqual(d_aquila.hardware_facts(d_aquila.hardware_names())["new1"]["model"], "PowerEdge R760xd2")
        self.assertEqual(set(found), {"gpu01", "store1", "store2", "head"})
        gpu01 = found["gpu01"]
        self.assertEqual((gpu01["model"], gpu01["units"], gpu01["units_from"], gpu01["disks"], gpu01["condition"]), ("PowerEdge XE9680", 6, "model", 2, "busy"))
        self.assertEqual([gpu["index"] for gpu in gpu01["gpus"]], ["0", "1", "10"])
        self.assertEqual((gpu01["watts"], gpu01["watts_from"], gpu01["gpu_model"]), (4200, "server", "NVIDIA H100"))
        self.assertEqual((gpu01["serial"], gpu01["versions"]), ("ABC1234", {"kernel": "5.14.0", "bios": "2.4.4", "bmc": "7.10", "nvidia_driver": "550.90", "slurm": "26.05.6"}))
        self.assertEqual(found["store2"]["versions"], {})
        self.assertEqual((found["store1"]["kind"], found["store1"]["condition"]), ("watched", "down"))
        self.assertEqual(found["store2"]["condition"], "watched")
        self.assertEqual(found["head"]["kind"], "self")

    def test_whether_a_server_is_on_is_another_question_than_the_one_slurm_answers(self):
        names, hour = {"10.0.0.1": "n1"}, {"n1": {"uptime_seconds": 3600}}
        heard, silent = {"10.0.0.1": True}, {"10.0.0.1": False}

        def look(state, names=None, usage=None, answers=None, **more):
            row = {"name": "n1", "addr": "10.0.0.1", "state": state, **more}
            with mock.patch.object(d_aquila.socket, "gethostname", return_value="head.example.org"):
                d_aquila.add_uptime([row], names, usage or {}, answers or {})
            return row["on"], row["uptime_seconds"]

        self.assertEqual(look("IDLE", names, hour, heard), (True, 3600))
        self.assertEqual(look("DOWN+NOT_RESPONDING", names, hour, heard), (True, 3600))  # Only the program of Slurm has stopped.
        self.assertEqual(look("DOWN", names, {}, heard), (True, None))  # The exporter of the GPUs answers, and does not know since when.
        self.assertEqual(look("DOWN", names, {}, silent), (False, None))
        self.assertEqual(look("DOWN"), (None, None))  # There is nobody else to ask.
        self.assertEqual(look("IDLE", names, {}, silent), (True, None))  # The exporter has stopped, and Slurm still hears the node.
        for state in ("IDLE+POWERED_DOWN", "IDLE+POWERING_DOWN", "IDLE+POWER"):
            self.assertEqual(look(state, names, {}, silent), (False, None), state)
        self.assertEqual(look("ALLOCATED+POWERING_UP"), (None, None))
        booted = datetime.fromtimestamp(time.time() - 7200, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S%z")
        on, seconds = look("MIXED", boot_time=booted)
        self.assertTrue(on)
        self.assertAlmostEqual(seconds, 7200, delta=5)
        self.assertEqual(look("MIXED", boot_time="None"), (True, None))
        self.assertEqual([look(state, kind="storage")[0] for state in ("ok", "spare", "part", "away")], [True, True, True, None])
        self.assertEqual([look(state, names, {}, {"10.0.0.1": state != "DOWN"}, kind="watched")[0] for state in ("MONITORED", "DOWN")], [True, False])
        with mock.patch.dict(d_aquila.LOOKED, at=time.monotonic(), reached={"10.0.0.1": True}):  # Only its exporter has stopped.
            self.assertEqual(look("SILENT", names, {}, silent, kind="watched"), (True, None))
        own = {"name": "head", "state": "DOWN"}
        with mock.patch.object(d_aquila.socket, "gethostname", return_value="head.example.org"), mock.patch.object(d_aquila.psutil, "boot_time", return_value=time.time() - 60):
            d_aquila.add_uptime([own], None, {}, {})
        self.assertTrue(own["on"])
        self.assertAlmostEqual(own["uptime_seconds"], 60, delta=5)

    def test_without_slurm_and_prometheus_the_own_server_is_left(self):
        failing = HTTPException(status_code=503, detail="away")
        with mock.patch.object(d_aquila, "prometheus", side_effect=failing), mock.patch.object(d_aquila, "slurm_node_rows", side_effect=failing), mock.patch.object(
            d_aquila, "run_command", side_effect=failing
        ), mock.patch.object(d_aquila.socket, "gethostname", return_value="alone.example.org"), mock.patch.object(d_aquila, "HARDWARE_FACTS", {"at": 0.0, "servers": {}, "names": set(), "switches": {}}):
            view = d_aquila.hardware_view()
        self.assertEqual([row["name"] for row in view["servers"]], ["alone"])
        self.assertEqual(len(view["racks"]), 1)


if __name__ == "__main__":
    unittest.main()
