"""Checks of the disks in the storage: what arrays, BMCs and servers say about them, and how it comes together.

No real answer of a broken disk was at hand. Those here are put together from what the makers write about them.
"""

import base64
import copy
import gzip
import hashlib
import http.server
import json
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from datetime import timedelta, timezone
from pathlib import Path
from unittest import mock
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend import alerts, disks, power  # noqa: E402


NOW = 1798070400.0  # 2026-12-24 00:00 in Greenwich
HOUR, DAY = 3600, 86400
UTC, SEOUL = timezone.utc, timezone(timedelta(hours=9))
PASSWORD = "Tulip,42 x"

LETTERS = {"ok": "o", "warn": "w", "failed": "F", "rebuild": "r", "spare": "s", "empty": ".", "unknown": "?"}


def picture(box):
    """One letter for every bay, in the order of the numbers."""
    return "".join(LETTERS[bay["state"]] for bay in box["slots"])


def bay(box, slot):
    return next(bay for bay in box["slots"] if bay["slot"] == slot)


def said(bay):
    return bay["state"], bay["why"]


class Shapes(unittest.TestCase):
    def test_boxes_that_somebody_has_described(self):
        for vendor, model, bays, units, groups, order, upright in (
            ("Dell", "PowerVault ME484", 84, 5, [[14, 14, 14]] * 2, "row", False),
            ("Dell", "PowerVault ME5084", 84, 5, [[14, 14, 14]] * 2, "row", False),
            ("LENOVO", "D3284", 84, 5, [[14, 14, 14]] * 2, "row", False),
            ("Dell", "PowerVault ME5024", 24, 2, [[24]], "row", True),
            ("Dell", "PowerVault MD1400", 12, 2, [[4, 4, 4]], "column", False),
            ("HPE", "MSA 2060 FC", 24, 2, [[24]], "row", True),
            ("HPE", "MSA 2060 SAS", 12, 2, [[4, 4, 4]], "row", False),
            ("HPE", "D3710", 25, 2, [[25]], "row", True),
            ("NETAPP", "DE460C", 60, 4, [[4, 4, 4]] * 5, "column", False),
            ("HGST", "H4060-J", 60, 4, [[12] * 5], "row", False),
            ("WDC", "UData60", 60, 4, [[12] * 5], "row", False),
            ("HGST", "H4102-J", 102, 4, [[14, 14, 14, 12, 12, 12, 12, 12]], "row", False),
            ("VikingES", "NDS-41022-BB", 102, 4, [[15, 15, 13, 13, 13, 11, 11, 11]], "row", False),
            ("CELESTIC", "R0904-F0001-01", 60, 4, [[12] * 5], "row", False),
            ("Dell", "PowerEdge R760xd2", 24, 2, [[4, 4, 4]] * 2, "column", False),
        ):
            found = disks.shape_of(vendor, model, bays)
            self.assertEqual((found["units"], found["units_from"]), (units, "model"), model)
            self.assertEqual({name: value for name, value in found["shape"].items() if name != "sure"}, {"groups": groups, "order": order, "upright": upright}, model)

    def test_only_what_stands_in_a_manual_is_sure(self):
        for model, bays, sure in (("PowerVault ME484", 84, True), ("H4102-J", 102, True), ("PowerVault MD1400", 12, False), ("PowerEdge R760xd2", 24, False), ("Something", 24, False)):
            self.assertEqual(disks.shape_of("", model, bays)["shape"]["sure"], sure, model)

    def test_a_box_that_nobody_knows(self):
        for bays, units, height, groups, upright in (
            (12, None, 2, [[4, 4, 4]], False), (16, None, 2, [[16]], True), (24, None, 2, [[24]], True), (25, None, 2, [[25]], True), (24, 4, 4, [[4] * 6], False),
            (45, None, 4, [[12, 12, 12, 9]], False), (60, None, 4, [[12] * 5], False), (70, None, 5, [[14] * 5], False), (84, None, 5, [[14, 14, 14]] * 2, False),
            (90, None, 4, [[15] * 6], False), (102, None, 4, [[14, 14, 14, 12, 12, 12, 12, 12]], False), (106, None, 4, [[14, 14, 13, 13, 13, 13, 13, 13]], False),
            (4, 1, 1, [[4]], False), (10, 1, 1, [[5, 5]], False), (8, 2, 2, [[4, 4]], False),
        ):
            found = disks.shape_of("ACME", "Box", bays, units)
            self.assertEqual((found["units"], found["units_from"]), (height, "model" if units else "guess"), bays)
            self.assertEqual(found["shape"], {"groups": groups, "order": "row", "upright": upright, "sure": False}, bays)

    def test_a_server_with_small_disks(self):
        self.assertEqual(disks.shape_of("Dell", "PowerEdge R750", 8, 2, small=True)["shape"]["groups"], [[8]])
        self.assertEqual(disks.shape_of("Dell", "PowerEdge R750", 12, 2, small=False)["shape"], {"groups": [[4, 4, 4]], "order": "column", "upright": False, "sure": False})

    def test_there_is_room_for_every_bay(self):
        for model in (
            "", "PowerVault ME484", "PowerVault ME5024", "MSA 2060", "D6020", "DE460C", "H4102-J", "NDS-41022-BB", "4U106", "PowerVault MD1400", "SC847",
            "PowerEdge R740xd2", "PowerEdge R750", "PowerEdge XE7100",
        ):
            for units in (None, 1, 2, 4, 5):
                for bays in range(1, 131):
                    shape = disks.shape_of("", model, bays, units)["shape"]
                    self.assertGreaterEqual(sum(map(sum, shape["groups"])), bays, (model, units, bays))
                    self.assertTrue(all(row > 0 for group in shape["groups"] for row in group))
                    if shape["order"] == "column":
                        self.assertTrue(all(len(set(group)) == 1 for group in shape["groups"]))

    def test_nobody_changes_the_table_by_accident(self):
        disks.shape_of("Dell", "PowerVault ME484", 84)["shape"]["groups"][0].append(99)
        self.assertEqual(disks.shape_of("Dell", "PowerVault ME484", 84)["shape"]["groups"], [[14, 14, 14]] * 2)


FILE = """
# The arrays that this site has
user      monitor
password  a,b c

me5-1     10.0.0.21,10.0.0.22
me5-2     10.0.0.23 , 10.0.0.24   other  its own, password
msa1      [fd00::3],fd00::4
me5-3     array3.example.org
nonsense
me5-4     10.0.0.25,-oProxy
"""


class TheFile(unittest.TestCase):
    def test_one_or_two_addresses(self):
        found, wrong = disks.arrays_in(FILE)
        self.assertEqual([tuple(board) for board in found], [
            ("me5-1", "10.0.0.21,10.0.0.22", "monitor", "a,b c", ""), ("me5-2", "10.0.0.23,10.0.0.24", "other", "its own, password", ""),
            ("msa1", "[fd00::3],fd00::4", "monitor", "a,b c", ""), ("me5-3", "array3.example.org", "monitor", "a,b c", ""),
        ])
        self.assertEqual(wrong[0], 10)

    def test_the_accounts_stand_in_another_file(self):
        found, wrong = disks.arrays_in("accounts /etc/site/arrays\nme5-1 10.0.0.21,10.0.0.22\nme5-2 10.0.0.23\n", lambda path: "me5-1 root a,b\n" if path == "/etc/site/arrays" else "")
        self.assertEqual([(board.server, board.address, board.password) for board in found], [("me5-1", "10.0.0.21,10.0.0.22", "a,b")])
        self.assertEqual(wrong, [3])

    def test_an_empty_file(self):
        self.assertEqual(disks.arrays_in(""), ([], []))


# ---------------------------------------------------------------------------
# An array
# ---------------------------------------------------------------------------


# What a real ME5084 with 28 disks says about one of them and about itself, from github.com/edingc/powervault_me5_exporter (Apache License 2.0), cut.
DRIVE = {
    "object-name": "drive", "durable-id": "disk_00.00", "enclosure-id": 0, "drawer-id": 0, "slot": 0, "location": "0.0", "serial-number": "S0DUMMY0X000001", "vendor": "SAMSUNG",
    "model": "MZILG7T6HBLAAD3", "architecture": "SSD", "architecture-numeric": 0, "usage": "VIRTUAL POOL", "usage-numeric": 9, "job-running": "VRSC", "job-running-numeric": 6,
    "current-job-completion": "70%", "drive-down-code": 0, "blocksize": 512, "size": "7681.5GB", "size-numeric": 15002931888, "status": "Up", "recon-state": "N/A", "recon-state-numeric": 0,
    "disk-group": "dgA01", "storage-pool-name": "A", "ssd-life-left-numeric": 100, "led-status": " Online", "led-status-numeric": 1, "temperature": "87 F", "temperature-numeric": 31,
    "extended-status": 0, "health": "OK", "health-numeric": 0, "health-reason": "The component is healthy.", "health-recommendation": "- No action is required.",
}
ENCLOSURE = {
    "object-name": "enclosures", "durable-id": "enclosure_0", "enclosure-id": 0, "name": "", "location": "", "rack-number": 0, "rack-position": 0,
    "number-of-disks": 28, "status": "OK", "status-numeric": 1, "vendor": "DellEMC", "model": "Array584_ME5SAS", "description": "ASSY,CHAS,RKMNT,5U84NPCM",
    "rows": 3, "columns": 14, "slots": 84, "drive-orientation": "horizontal", "drive-orientation-numeric": 1,
    "enclosure-arrangement": "vertical", "enclosure-arrangement-numeric": 0, "midplane-type": "5U84-12G", "midplane-type-numeric": 71, "health": "OK", "health-numeric": 0, "health-reason": "",
    "drawers": [
        {"durable-id": "drawer_0.0", "drawer-id": 0, "name": "Drawer 0", "position": "Top", "rows": 3, "columns": 14, "slots": 42, "number-of-disks": 28, "health-numeric": 0},
        {"durable-id": "drawer_0.1", "drawer-id": 1, "name": "Drawer 1", "position": "Bottom", "rows": 3, "columns": 14, "slots": 42, "number-of-disks": 0, "health-numeric": 0},
    ],
}
SYSTEM = {"object-name": "system-information", "system-name": "Uninitialized Name", "vendor-name": "DELL EMC", "product-id": "ME5084", "product-brand": "PowerVault"}
BROKEN = {
    "usage": "FAILED", "usage-numeric": 7, "job-running": "", "job-running-numeric": 0, "disk-group": "", "storage-pool-name": "", "led-status": " Fault", "led-status-numeric": 4,
    "extended-status": 1024, "health": "Fault", "health-numeric": 2, "health-reason": "The disk has failed.",
}


def drive(slot, enclosure=0, **changes):
    return {**DRIVE, "enclosure-id": enclosure, "slot": slot, "location": f"{enclosure}.{slot}", "serial-number": f"S0DUMMY{enclosure}X{slot:06}", **changes}


def place(slot, enclosure=0, status=1):
    """A bay in the list that names the empty ones as well."""
    return {"enclosure-id": enclosure, "slot": slot, "status": disks.STATUS[status], "status-numeric": status, "vendor": "", "model": "", "serial-number": "", "size": "", "size-numeric": 0}


def places(count, filled, enclosure=0):
    return [place(slot, enclosure, 1 if slot in filled else 5) for slot in range(count)]


def boxes_of(drives, bays=(), enclosures=(ENCLOSURE,), system=SYSTEM, name="me5-1"):
    return disks.boxes_of_an_array(name, system, list(enclosures), list(bays), list(drives), NOW)


class AnArray(unittest.TestCase):
    def test_a_real_one(self):
        box, = boxes_of(map(drive, range(28)), places(84, range(28)))
        self.assertEqual(picture(box), "o" * 28 + "." * 56)
        self.assertEqual({name: value for name, value in box.items() if name != "slots" and name[0] != "_"}, {
            "id": "me5-1/0", "host": "", "inside": False, "name": "me5-1", "vendor": "Dell", "model": "PowerVault ME5084", "units": 5, "units_from": "model",
            "shape": {"groups": [[14, 14, 14], [14, 14, 14]], "order": "row", "upright": False, "sure": True}, "source": "array", "looked": NOW,
        })
        self.assertEqual(box["slots"][7], {
            "slot": 7, "state": "ok", "size": 7681501126656, "model": "MZILG7T6HBLAAD3", "serial": "S0DUMMY0X000007", "heat": 31.0, "why": "", "percent": None, "device": "0.7", "group": "A / dgA01", "ssd": True, "worn": 0,
        })
        self.assertEqual(box["slots"][28], {"slot": 28, "state": "empty", "size": None, "model": "", "serial": "", "heat": None, "why": "", "percent": None, "device": "", "group": ""})

    def test_one_broken_disk_among_them(self):
        box, = boxes_of([drive(slot, **(BROKEN if slot == 7 else {})) for slot in range(28)], places(84, range(28)))
        self.assertEqual(picture(box), "ooooooo" + "F" + "o" * 20 + "." * 56)
        self.assertEqual((said(bay(box, 7)), bay(box, 7)["serial"]), (("failed", "The disk has failed."), "S0DUMMY0X000007"))

    def test_what_the_numbers_mean(self):
        for changes, state, why in (
            ({}, "ok", ""),
            ({"usage-numeric": 0, "usage": "AVAIL"}, "ok", ""),
            ({"usage-numeric": 21, "usage": "A new word"}, "ok", ""),
            ({"usage-numeric": 3, "usage": "GLOBAL SP"}, "spare", ""),
            ({"usage-numeric": 2, "usage": "DEDICATED SP"}, "spare", ""),
            ({"status": "Spun Down"}, "ok", ""),
            ({"usage-numeric": 7, "health-numeric": 0}, "failed", "the array has given it up"),
            ({"health-numeric": 2, "health-reason": "It is broken."}, "failed", "It is broken."),
            ({"health-numeric": 2, "health-reason": "", "extended-status": 0x500}, "failed", "hardware failure, medium errors"),
            ({"led-status-numeric": 4 | 16}, "failed", "fault light"),
            ({"status": "Unrecoverable"}, "failed", "Unrecoverable"),
            ({"health-numeric": 1, "health-reason": "It gets old."}, "warn", "It gets old."),
            ({"led-status-numeric": 8 | 1, "extended-status": 0x200}, "warn", "predicted failure"),
            ({"usage-numeric": 5, "usage": "LEFTOVR"}, "warn", "left over from a disk group"),
            ({"usage-numeric": 8, "usage": "UNUSABLE"}, "warn", "the array cannot use it"),
            ({"status": "Warning"}, "warn", "Warning"),
            ({"health-numeric": 3, "health-reason": ""}, "unknown", "no word about its health"),
            ({"health-numeric": None}, "unknown", "no word about its health"),
            ({"status": "Unknown", "health-numeric": 4, "health-reason": ""}, "unknown", "Unknown"),
            ({"status": "Unknown"}, "unknown", "Unknown"),
        ):
            box, = boxes_of([drive(0, **changes)])
            self.assertEqual(said(bay(box, 0)), (state, why), changes)

    def test_only_the_disk_that_is_filled_is_blue(self):
        """The job stands on every disk of the group. One of them is the target."""
        job = {"job-running": "RCON", "job-running-numeric": 3, "current-job-completion": "45%"}
        box, = boxes_of([drive(0, **job, **{"recon-state-numeric": 1}), drive(1, **job), drive(2, **job, **{"recon-state-numeric": 2}), drive(3, **{"disk-group": "dgB01"})])
        self.assertEqual(picture(box)[:5], "ooro.")
        self.assertEqual([one["percent"] for one in box["slots"][:4]], [None, None, 45, None])
        box, = boxes_of([drive(2, **{**job, "recon-state-numeric": 2, "current-job-completion": "0%"})])
        self.assertEqual((bay(box, 2)["state"], bay(box, 2)["percent"]), ("rebuild", 0))

    def test_a_rebuild_without_a_target(self):
        job = {"job-running": "PRERCON", "job-running-numeric": 15, "current-job-completion": "7%"}
        box, = boxes_of([drive(0, **job), drive(1, **job), drive(2, **{"disk-group": "dgB01"})])
        self.assertEqual(picture(box)[:4], "rro.")

    def test_a_broken_disk_stays_red_while_its_group_is_filled(self):
        job = {"job-running": "RCON", "job-running-numeric": 3, "current-job-completion": "45%"}
        box, = boxes_of([drive(0, **BROKEN), drive(1, **job), drive(2, **job, **{"recon-state-numeric": 2})])
        self.assertEqual(picture(box)[:4], "For.")

    def test_a_bay_that_is_broken_without_a_disk(self):
        box, = boxes_of([drive(0)], [place(0), place(1, status=2), place(2, status=5), place(3, status=6)])
        self.assertEqual([said(one) for one in box["slots"][:4]], [("ok", ""), ("failed", "Error"), ("empty", ""), ("unknown", "not in the list of disks")])

    def test_without_the_list_of_all_bays(self):
        box, = boxes_of([drive(slot) for slot in (3, 5)])
        self.assertEqual(picture(box), "...o.o" + "." * 78)

    def test_an_msa_counts_from_one(self):
        front = {
            "enclosure-id": 1, "vendor": "HPE", "model": "SPS-CHASSIS 2U24", "slots": 24, "rows": 1, "columns": 24, "midplane-type": "2U24-12G",
            "drive-orientation-numeric": 0, "enclosure-arrangement-numeric": 0,
        }
        shelf = {
            **front, "enclosure-id": 2, "name": "", "model": "SPS-CHASSIS 2U12", "slots": 12, "rows": 3, "columns": 4, "midplane-type": "2U12-12G",
            "drive-orientation-numeric": 1, "enclosure-arrangement-numeric": 1,
        }
        drives = [drive(slot, 1) for slot in range(1, 25)] + [drive(slot, 2) for slot in (1, 2, 12)]
        for bays in ([place(slot, 1) for slot in range(1, 25)] + [place(slot, 2, 1 if slot in {1, 2, 12} else 5) for slot in range(1, 13)], []):
            main, other = boxes_of(drives, bays, (shelf, front), {"vendor-name": "HPE", "product-id": "MSA 2060 FC", "product-brand": "MSA Storage"}, "msa1")
            self.assertEqual((main["id"], main["name"], main["model"], main["units"], picture(main)), ("msa1/1", "msa1", "MSA 2060 FC", 2, "o" * 24))
            self.assertEqual((other["id"], other["name"], other["units"], picture(other)), ("msa1/2", "msa1 enclosure 2", 2, "oo.........o"))
            self.assertEqual([(box["slots"][0]["slot"], box["slots"][-1]["slot"]) for box in (main, other)], [(1, 24), (1, 12)])
            self.assertEqual([box["shape"]["groups"] for box in (main, other)], [[[24]], [[4, 4, 4]]])

    def test_an_array_that_nobody_has_described_knows_its_own_rows(self):
        about = {
            "enclosure-id": 0, "vendor": "ACME", "model": "Box", "slots": 48, "rows": 4, "columns": 12, "midplane-type": "4U48-12G",
            "drive-orientation-numeric": 1, "enclosure-arrangement-numeric": 0,
        }
        box, = boxes_of([drive(0)], (), (about,), {})
        self.assertEqual((box["units"], box["shape"]), (4, {"groups": [[12, 12, 12, 12]], "order": "column", "upright": False, "sure": False}))

    def test_strange_answers(self):
        self.assertEqual(boxes_of([], (), ({"enclosure-id": 0},)), [])
        self.assertEqual(boxes_of([{"slot": 1}, {"enclosure-id": 0}, {"enclosure-id": 0, "slot": -1}, {"enclosure-id": 0, "slot": 65535}, {}], (), ()), [])
        box, = boxes_of([{"enclosure-id": "0", "slot": "1", "health-numeric": "0", "size-numeric": "many", "temperature-numeric": {}, "model": ["x"]}], (), ({"enclosure-id": 0, "slots": 10**9},))
        self.assertEqual((len(box["slots"]), bay(box, 1)["state"], bay(box, 1)["size"], bay(box, 1)["model"]), (disks.MOST_BAYS, "ok", None, ""))


# ---------------------------------------------------------------------------
# A network that is made up
# ---------------------------------------------------------------------------


class Network:
    """Who answers at which address. Nobody does at any other."""

    def __init__(self):
        self.there, self.asked = {}, []

    def __call__(self, url, headers, body=None):
        target = urlsplit(url)
        path = target._replace(scheme="", netloc="").geturl()
        self.asked.append(f"{target.hostname} {path}")
        if target.hostname not in self.there:
            raise TimeoutError("timed out")
        return self.there[target.hostname].answer(path, headers, body)


class Array:
    """It gives a key to whoever has the right account, and answers its four questions to whoever has a key."""

    def __init__(self, drives=(), bays=(), enclosures=(ENCLOSURE,), system=SYSTEM, ways=("basic", "hash")):
        self.answers = {
            "/api/show/enclosures": {"enclosures": list(enclosures)}, "/api/show/disks": {"drives": list(drives)},
            "/api/show/disks/encl": {"enclosure-list": list(bays)}, "/api/show/system": {"system": [system]},
        }
        self.ways, self.password, self.keys, self.logins = ways, PASSWORD, set(), 0
        self.forgets = lambda: self.says("Invalid sessionkey", 1)

    @staticmethod
    def says(words, kind, **answer):
        end = {"object-name": "status", "response-type": "Error" if kind else "Success", "response-type-numeric": kind, "response": words, "return-code": kind, "component-id": ""}
        return 200, {}, json.dumps({**answer, "status": [end]})

    def answer(self, path, headers, body):
        if headers.get("datatype") != "json" or body is not None:
            return 200, {}, '<?xml version="1.0"?><RESPONSE VERSION="L100"></RESPONSE>'
        if path.startswith("/api/login"):
            account = "Basic " + base64.b64encode(f"monitor:{self.password}".encode()).decode()
            secret = hashlib.sha256(f"monitor_{self.password}".encode()).hexdigest()
            if ("basic" in self.ways and headers.get("Authorization") == account) or ("hash" in self.ways and path == f"/api/login/{secret}"):
                self.logins += 1
                self.keys = {f"0123key{self.logins}"}
                return self.says(f"0123key{self.logins}", 0)
            return self.says("Authentication Unsuccessful", 1)
        if headers.get("sessionKey") not in self.keys:
            return self.forgets()
        if path not in self.answers:
            return self.says("The command was not recognized.", 1)
        return self.says("Command completed successfully. (2026-12-24 00:00:00)", 0, **self.answers[path])


class Looking(unittest.TestCase):
    """The time stands still until a test says otherwise."""

    KIND = disks.Arrays

    def setUp(self):
        self.now, self.network, self.boards = 0, Network(), {}
        self.sources = self.KIND(self.network, UTC)
        for name, start in (("monotonic", 1000.0), ("time", NOW)):
            patch = mock.patch.object(disks.time, name, side_effect=lambda start=start: start + self.now)
            patch.start()
            self.addCleanup(patch.stop)

    def look(self, later=0, password=PASSWORD):
        """What is asked when the program looks again after a while."""
        self.now, self.network.asked = self.now + later, []
        self.sources.look([power.Board(name, address, "monitor", password, "") for name, address in self.boards.items()])
        return self.network.asked

    def paths(self, *where, **how):
        """The same, without the address when there is only one."""
        return [asked.partition(" ")[2] for asked in self.look(*where, **how)]

    def trouble(self):
        return {state: names for state, names in self.sources.trouble().items() if names}

    def pictures(self):
        return {box["id"]: picture(box) for box in self.sources.boxes()}


QUESTIONS = ["/api/show/enclosures", "/api/show/disks", "/api/show/disks/encl"]
HASH = f"/api/login/{hashlib.sha256(f'monitor_{PASSWORD}'.encode()).hexdigest()}"


class AskingArrays(Looking):
    def setUp(self):
        super().setUp()
        self.array = Array(map(drive, range(28)), places(84, range(28)))
        self.network.there["10.0.0.21"] = self.array
        self.boards["me5-1"] = "10.0.0.21"

    def test_one_login_is_enough(self):
        self.assertEqual(self.paths(), ["/api/login", *QUESTIONS, "/api/show/system"])
        self.assertEqual(self.pictures(), {"me5-1/0": "o" * 28 + "." * 56})
        self.assertEqual((self.sources.boxes()[0]["looked"], self.trouble()), (NOW, {}))
        self.assertEqual(self.paths(30), [])
        self.assertEqual(self.paths(30), QUESTIONS)
        self.assertEqual((self.sources.boxes()[0]["looked"], self.array.logins), (NOW + 60, 1))

    def test_what_the_array_is_called(self):
        """It is asked once a day, and after every trouble, because then somebody may have put another one in its place."""
        self.look()
        self.array.answers["/api/show/system"] = {"system": [{**SYSTEM, "product-id": "ME5224"}]}
        for later, silent, model in ((60, False, "PowerVault ME5084"), (120, True, "PowerVault ME5224")):
            if silent:
                with mock.patch.object(self.array, "answer", side_effect=TimeoutError):
                    self.look(60)
            self.look(later)
            self.assertEqual(self.sources.boxes()[0]["model"], model)
        self.array.answers["/api/show/system"] = {"system": [SYSTEM]}
        self.assertEqual((self.paths(DAY - 60), self.paths(61)), (QUESTIONS, [*QUESTIONS, "/api/show/system"]))
        self.assertEqual(self.sources.boxes()[0]["model"], "PowerVault ME5084")

    def test_whoever_calls_every_minute_is_never_exact(self):
        self.look()
        for later in (59.8, 60.1, 59.9, 60.2):
            self.assertEqual(self.paths(later), QUESTIONS)

    def test_an_older_array_wants_the_hash(self):
        self.array.ways = ("hash",)
        self.assertEqual(self.paths()[:3], ["/api/login", HASH, "/api/show/enclosures"])
        self.array.keys = set()
        self.assertEqual(self.paths(60)[:3], ["/api/show/enclosures", HASH, "/api/show/enclosures"])
        self.assertEqual(self.pictures(), {"me5-1/0": "o" * 28 + "." * 56})

    def test_a_forgotten_key(self):
        for forgets in (lambda: (401, {}, ""), lambda: self.array.says("Invalid sessionkey", 1), lambda: (403, {}, "<html>Forbidden</html>")):
            self.look(1000)
            self.array.forgets, self.array.keys = forgets, set()
            self.assertEqual(self.paths(60), ["/api/show/enclosures", "/api/login", *QUESTIONS])
            self.assertEqual((self.trouble(), self.pictures()), ({}, {"me5-1/0": "o" * 28 + "." * 56}))

    def test_a_wrong_password_is_not_tried_again_and_again(self):
        self.assertEqual(len(self.look(password="wrong")), 2)  # Once in each way.
        self.assertEqual((self.trouble(), self.pictures()), ({"refused": ["me5-1"]}, {}))
        for later in (60, 60, 779, 0.9):
            self.assertEqual(self.look(later, "wrong"), [])
        self.assertEqual(len(self.look(0.1, "wrong")), 2)
        self.assertEqual(self.paths(1), ["/api/login", *QUESTIONS, "/api/show/system"])  # Somebody corrected the file.
        self.assertEqual(self.trouble(), {})

    def test_an_array_that_gives_out_keys_and_does_not_take_them(self):
        self.look()
        with mock.patch.object(self.array, "answer", side_effect=lambda path, headers, body: self.array.says("key", 0) if "login" in path else (401, {}, "")):
            self.assertEqual(self.paths(60), ["/api/show/enclosures", "/api/login", "/api/show/enclosures"])
        self.assertEqual(self.trouble(), {"refused": ["me5-1"]})
        self.assertEqual(self.look(899), [])

    def test_nobody_answers(self):
        self.look()
        del self.network.there["10.0.0.21"]
        self.assertEqual((len(self.look(60)), self.trouble()), (1, {}))  # One missed question is no trouble.
        self.assertEqual((self.look(60), len(self.look(60))), ([], 1))
        self.look(119)
        self.assertEqual(self.pictures(), {"me5-1/0": "o" * 28 + "." * 56})
        self.look(1)
        self.assertEqual((self.pictures(), self.trouble()), ({"me5-1/0": "?" * 84}, {"silent": ["me5-1"]}))
        box, = self.sources.boxes()
        self.assertEqual((said(bay(box, 7)), bay(box, 7)["serial"], bay(box, 7)["heat"], box["looked"]), (("unknown", "no news since 00:00"), "S0DUMMY0X000007", None, NOW))
        self.sources.zone = SEOUL
        self.assertEqual(self.sources.boxes()[0]["slots"][0]["why"], "no news since 09:00")
        self.now += DAY
        self.assertEqual(self.sources.boxes()[0]["slots"][0]["why"], "no news since 2026-12-24 09:00")
        self.network.there["10.0.0.21"] = self.array
        self.look(1)
        self.assertEqual((self.pictures(), self.trouble()), ({"me5-1/0": "o" * 28 + "." * 56}, {}))

    def test_the_second_controller_takes_over(self):
        self.boards["me5-1"] = "10.0.0.20,10.0.0.21"
        self.assertEqual(self.look()[:3], ["10.0.0.20 /api/login", "10.0.0.21 /api/login", "10.0.0.21 /api/show/enclosures"])
        self.assertEqual(self.look(60), [f"10.0.0.21 {path}" for path in QUESTIONS])  # The one that answered comes first.
        self.network.there = {"10.0.0.20": Array([drive(0)])}
        self.assertEqual(self.look(60)[:3], ["10.0.0.21 /api/show/enclosures", "10.0.0.20 /api/login", "10.0.0.20 /api/show/enclosures"])
        self.assertEqual(self.pictures(), {"me5-1/0": "o" + "." * 83})

    def test_the_second_controller_does_not_hear_a_wrong_password(self):
        self.boards["me5-1"] = "10.0.0.21,10.0.0.22"
        self.network.there["10.0.0.22"] = Array()
        self.assertEqual({asked.split()[0] for asked in self.look(password="wrong")}, {"10.0.0.21"})

    def test_addresses_of_the_new_kind(self):
        self.boards["me5-1"], self.network.there = "[fd00::3],fd00::4", {"fd00::4": self.array}
        self.assertEqual(self.look()[:2], ["fd00::3 /api/login", "fd00::4 /api/login"])
        self.assertEqual(self.trouble(), {})

    def test_an_array_that_does_not_know_every_question(self):
        """The disks are enough. A "no" to another question does not cost a login either."""
        for no in (lambda: self.array.says("The command was not recognized.", 1), lambda: self.array.says("The user is not authorized.", 1), lambda: (403, {}, ""), lambda: (500, {}, "")):
            answers = self.array.answer
            with mock.patch.object(self.array, "answer", side_effect=lambda path, headers, body: no() if path in {"/api/show/disks/encl", "/api/show/system"} else answers(path, headers, body)):
                self.look(1000)
                self.assertEqual(self.paths(60), [*QUESTIONS, "/api/show/system"])
                box, = self.sources.boxes()
                self.assertEqual((picture(box), box["model"], box["units"], self.array.logins, self.trouble()), ("o" * 28 + "." * 56, "Array584_ME5SAS", 5, 1, {}))

    def test_an_answer_without_a_verdict(self):
        answers = self.array.answer

        def short(path, headers, body):
            return (200, {}, json.dumps(self.array.answers[path])) if path in self.array.answers else answers(path, headers, body)

        with mock.patch.object(self.array, "answer", side_effect=short):
            self.look()
        self.assertEqual(self.pictures(), {"me5-1/0": "o" * 28 + "." * 56})

    def test_several_verdicts(self):
        """The last one counts, and a key has no blanks in it."""
        answers = self.array.answer

        def chatty(path, headers, body):
            status, _, text = answers(path, headers, body)
            answer = json.loads(text)
            if "login" in path:
                answer["status"].append({"response-type": "Success", "response-type-numeric": 0, "response": "Command completed successfully."})
            else:
                answer["status"].insert(0, {"response-type": "Warning", "response-type-numeric": 3, "response": "A disk is hot."})
            return status, {}, json.dumps(answer)

        with mock.patch.object(self.array, "answer", side_effect=chatty):
            self.look()
        self.assertEqual(self.pictures(), {"me5-1/0": "o" * 28 + "." * 56})

    def test_an_array_that_knows_only_xml(self):
        with mock.patch.object(self.array, "answer", return_value=(200, {}, "<RESPONSE></RESPONSE>")):
            self.look()
            self.assertEqual(self.trouble(), {"without": ["me5-1"]})
            self.assertEqual(self.look(899), [])

    def test_an_array_that_is_starting(self):
        self.look()
        self.array.answers["/api/show/enclosures"] = {"enclosures": []}
        self.look(60)
        self.assertEqual((self.pictures(), self.sources.boxes()[0]["looked"]), ({"me5-1/0": "o" * 28 + "." * 56}, NOW))
        with mock.patch.object(self.array, "answer", return_value=(503, {}, "")):
            self.look(400)
        self.assertEqual(self.trouble(), {"silent": ["me5-1"]})

    def test_the_log_tells_a_strange_answer_once(self):
        for later in (0, 1000):
            with mock.patch.object(disks, "boxes_of_an_array", side_effect=KeyError("S0DUMMY")), self.assertLogs("uvicorn.error") as logs:
                for wait in (later, 120, 120):
                    self.look(wait)
            self.assertEqual((len(logs.output), self.trouble()), (1, {"silent": ["me5-1"]}))
            self.assertRegex(logs.output[0], r"me5-1 .*\(KeyError in line \d+ of disks\.py\)$")
            self.look(120)
            self.assertEqual(self.trouble(), {})

    def test_one_that_left_the_file(self):
        self.look()
        self.boards = {}
        self.assertEqual((self.look(60), self.pictures(), self.trouble()), ([], {}, {}))

    def test_a_look_ends_even_when_somebody_is_very_slow(self):
        def slow(path, headers, body):
            self.now += 60
            return self.array.says("0123key", 0) if "login" in path else self.array.says("Success", 0, **self.array.answers[path])

        with mock.patch.object(self.array, "answer", side_effect=slow):
            self.assertEqual(self.paths(), ["/api/login", "/api/show/enclosures"])
        self.assertEqual(self.trouble(), {"silent": ["me5-1"]})

    def test_thirty_two_at_a_time(self):
        self.boards = {f"me5-{number}": f"10.0.1.{number}" for number in range(64)}
        together, lock, busy, most = threading.Barrier(32, timeout=20), threading.Lock(), [0], [0]

        def ask(url, headers, body=None):
            with lock:
                busy[0] += 1
                most[0] = max(most[0], busy[0])
            together.wait()
            with lock:
                busy[0] -= 1
            raise ConnectionRefusedError

        self.sources.ask = ask
        self.look()
        self.assertEqual((most, len(self.trouble()["silent"])), ([32], 64))


# ---------------------------------------------------------------------------
# The BMC of a server
# ---------------------------------------------------------------------------


def at(place):
    return {"@odata.id": place}


class Bmc:
    """Its answers by place. "ways" is how it can put whole members into a list instead of links to them."""

    def __init__(self, places, ways=()):
        self.places, self.ways, self.password = {name.rstrip("/"): answer for name, answer in places.items()}, ways, PASSWORD
        self.basic, self.sessions, self.tokens = True, True, set()  # Which ways to log in it knows, and who is in.
        self.logins, self.wrong = 0, 0  # How often it had to look up the account. Every question with "Basic" is a login as well.

    def full(self, one):
        return self.places.get(one["@odata.id"].rstrip("/"), one)

    def knows(self, headers):
        if "X-Auth-Token" in headers:
            return headers["X-Auth-Token"] in self.tokens
        self.logins += 1
        right = self.basic and headers.get("Authorization") == "Basic " + base64.b64encode(f"monitor:{self.password}".encode()).decode()
        self.wrong += not right
        return right

    def answer(self, path, headers, body):
        place, _, query = path.partition("?")
        place = place.rstrip("/")
        if place == "/redfish/v1/SessionService/Sessions" and body is not None:
            if not self.sessions:
                return 400, {}, '{"error": {"message": "The maximum number of sessions is reached."}}'
            self.logins += 1
            if json.loads(body) != {"UserName": "monitor", "Password": self.password}:
                self.wrong += 1
                return 401, {}, "{}"
            self.tokens = {f"token{self.logins}"}
            return 201, {"x-auth-token": f"token{self.logins}"}, "{}"
        if place != "/redfish/v1" and not self.knows(headers):
            return 401, {}, '{"error": {"message": "Unable to authenticate."}}'
        answer = self.places.get(place)
        if isinstance(answer, int):
            return answer, {}, '{"error": {"message": "It does not work."}}'
        if answer is None:
            return 404, {}, '{"error": {"message": "There is no such thing."}}'
        if query and query not in self.ways:
            return 400, {}, '{"error": {"message": "The query is not supported."}}'
        if query:
            answer = {name: [self.full(one) for one in value] if name in {"Members", "Drives"} else value for name, value in answer.items()}
        return 200, {}, json.dumps(answer)


ALL, FIRST_LEVEL, DOT = "$expand=*", "$expand=*($levels=1)", "$expand=."


def a_bmc(vendor, system, controllers, expand=None, ways=(), more=None):
    """A BMC with one system and its controllers, each of them with drives."""
    home = system["@odata.id"].rstrip("/")
    places = {
        "/redfish/v1": {
            "RedfishVersion": "1.11.0", "Vendor": vendor, "Systems": at("/redfish/v1/Systems"), "Links": {"Sessions": at("/redfish/v1/SessionService/Sessions")},
            **({"ProtocolFeaturesSupported": {"ExpandQuery": expand}} if expand else {}),
        },
        "/redfish/v1/Systems": {"Members": [at(home)]},
        home: {"PowerState": "On", "Storage": at(f"{home}/Storage"), **system},
        f"{home}/Storage": {"Members": [at(f"{home}/Storage/{name}") for name in controllers]},
        **(more or {}),
    }
    for name, drives in controllers.items():
        drives = [{"@odata.id": f"{home}/Storage/{name}/Drives/{one['Id']}", **one} for one in drives]
        places[f"{home}/Storage/{name}"] = {"@odata.id": f"{home}/Storage/{name}", "Id": name, "Drives": [at(one["@odata.id"]) for one in drives], "Drives@odata.count": len(drives)}
        places.update({one["@odata.id"]: one for one in drives})
    return Bmc(places, ways)


def of_dell(slot, cage="Enclosure.Internal.0-1", controller="RAID.Integrated.1-1", raid="Online", health="OK", **more):
    """A disk behind a PERC in the words of a real iDRAC 9 (github.com/dell/iDRAC-Redfish-Scripting, issue 232), cut."""
    return {
        "Id": f"Disk.Bay.{slot}:{cage}:{controller}", "Name": f"Physical Disk 0:1:{slot}", "CapacityBytes": 4000225165312, "MediaType": "HDD",
        "Model": "TOSHIBA MG04ACA4", "SerialNumber": f"X{cage[10]}DUMMY{slot:03}", "FailurePredicted": False, "HotspareType": "None", "Location": [],
        "PredictedMediaLifeLeftPercent": 0, "PhysicalLocation": {"PartLocation": {"LocationOrdinalValue": slot, "LocationType": "Slot"}},
        "Links": {"Chassis": at(f"/redfish/v1/Chassis/{cage}:{controller}")}, "Operations": [], "Status": {"Health": health, "HealthRollup": health, "State": "Enabled"},
        "Oem": {"Dell": {"DellPhysicalDisk": {
            "Slot": slot, "Connector": 0, "RaidStatus": raid, "PredictiveFailureState": "SmartAlertAbsent", "OperationName": "None", "OperationPercentCompletePercent": 0,
            "PowerStatus": "Spun-Up", "ErrorDescription": None,
        }}}, **more,
    }


def nvme_of_dell(slot):
    """One at the processor (grantcurell.com/get-nvme-drives-from-idrac-redfish), cut."""
    return {
        "Id": f"Disk.Bay.{slot}:Enclosure.Internal.0-1", "Name": f"PCIe SSD in Slot {slot} in Bay 1", "CapacityBytes": 3200631791616, "MediaType": "SSD",
        "Model": "Dell NVMe", "SerialNumber": f"NVDUMMY{slot:03}", "FailurePredicted": False, "HotspareType": "None",
        "PredictedMediaLifeLeftPercent": 100, "PhysicalLocation": {"PartLocation": {"LocationOrdinalValue": slot, "LocationType": "Slot"}},
        "Links": {"Chassis": at("/redfish/v1/Chassis/Enclosure.Internal.0-1")}, "Status": {"Health": "OK", "HealthRollup": "OK", "State": "Enabled"},
        "Oem": {"Dell": {"DellPhysicalDisk": {"Slot": slot, "RaidStatus": None, "PredictiveFailureState": None}, "DellPCIeSSD": {"Slot": slot, "RaidStatus": None}}},
    }


DELL_EXPAND = {"ExpandAll": True, "Levels": True, "Links": True, "MaxLevels": 1, "NoLinks": True}
EMBEDDED = "/redfish/v1/Systems/System.Embedded.1"
SHELF = "Enclosure.External.0-0"


def idrac9(**changes):
    """A storage server: a PERC with the front, another one with a shelf, a disk at the processor, and two small ones to start from."""
    controllers = {
        "RAID.Integrated.1-1": [of_dell(0), of_dell(1), of_dell(2), of_dell(3, raid="Ready", HotspareType="Global")],
        "RAID.Slot.4-1": [of_dell(slot, SHELF, "RAID.Slot.4-1") for slot in range(12) if slot != 5],
        "CPU.1": [nvme_of_dell(21)],
        "BOSS.Slot.6-1": [{**of_dell(number), "Id": f"Disk.Direct.{number}-{number}:BOSS.Slot.6-1", "SerialNumber": f"M2DUMMY{number}", "Links": {}} for number in (0, 1)],
        "AHCI.Embedded.1-1": [],
        **changes,
    }
    more = {
        "/redfish/v1/Chassis/Enclosure.Internal.0-1:RAID.Integrated.1-1": {"Id": "x", "Name": "Backplane 1", "Oem": {"Dell": {"DellEnclosure": {"SlotCount": 24}}}},
        "/redfish/v1/Chassis/Enclosure.Internal.0-1": {"Id": "x", "Oem": {"Dell": {"DellPCIeSSDBackPlane": {"SlotCount": 24}}}},
        f"/redfish/v1/Chassis/{SHELF}:RAID.Slot.4-1": {"Id": "x", "Model": "PowerVault MD1400", "Name": "MD1400 0:0", "Oem": {"Dell": {"DellEnclosure": {"SlotCount": 12}}}},
    }
    system = {**at(EMBEDDED), "Manufacturer": "Dell Inc.", "Model": "PowerEdge R740xd", "Oem": {"Dell": {"DellSystem": {"SystemGeneration": "14G Monolithic"}}}}
    return a_bmc("Dell", system, {name: drives for name, drives in controllers.items() if drives is not None}, DELL_EXPAND, (FIRST_LEVEL,), more)


SMART = "/redfish/v1/Systems/1/SmartStorage"


def of_smart_array(port, box, number, **more):
    return {
        "Id": f"{port}{number}", "Location": f"{port}:{box}:{number}", "LocationFormat": "ControllerPort:Box:Bay", "CapacityMiB": 1144609,
        "Model": "EG001200JWJNQ", "SerialNumber": f"HPDUMMY{port}{number:02}", "CurrentTemperatureCelsius": 33,
        "DiskDriveUse": "Data", "DiskDriveStatusReasons": ["None"], "Status": {"Health": "OK", "State": "Enabled"}, **more,
    }


def ilo5():
    """The disks of its Smart Array are in a corner of their own, and the usual place shows only a controller without any."""
    system = {**at("/redfish/v1/Systems/1/"), "Manufacturer": "HPE", "Model": "ProLiant DL380 Gen10", "Oem": {"Hpe": {"Links": {"SmartStorage": at(f"{SMART}/")}}}}
    first = f"{SMART}/ArrayControllers/0"
    data = [
        of_smart_array("1I", 1, 1), of_smart_array("1I", 1, 2, DiskDriveStatusReasons=["Failed"], Status={"Health": "Critical", "State": "Enabled"}),
        of_smart_array("2I", 1, 5), of_smart_array("2I", 1, 6, DiskDriveUse="Spare"),
    ]
    more = {
        SMART: {"Links": {"ArrayControllers": at(f"{SMART}/ArrayControllers/"), "HostBusAdapters": at(f"{SMART}/HostBusAdapters/")}},
        f"{SMART}/ArrayControllers": {"Members": [at(f"{first}/")]}, f"{SMART}/HostBusAdapters": {"Members": []},
        first: {**at(f"{first}/"), "Links": {
            "PhysicalDrives": at(f"{first}/DiskDrives/"), "UnconfiguredDrives": at(f"{first}/UnconfiguredDrives/"), "StorageEnclosures": at(f"{first}/StorageEnclosures/"),
        }},
        f"{first}/DiskDrives": {"Members": [at(f"{first}/DiskDrives/{number}/") for number in range(4)]},
        f"{first}/UnconfiguredDrives": {"Members": [at(f"{first}/UnconfiguredDrives/0/")]},
        f"{first}/UnconfiguredDrives/0": of_smart_array("2I", 1, 8, DiskDriveUse="Unconfigured"),
        f"{first}/StorageEnclosures": {"Members": [at(f"{first}/StorageEnclosures/0/"), at(f"{first}/StorageEnclosures/1/")]},
        f"{first}/StorageEnclosures/0": {"Location": "1I:1", "DriveBayCount": 4, "Status": {"Health": "OK"}},
        f"{first}/StorageEnclosures/1": {"Location": "2I:1", "DriveBayCount": 4, "Status": {"Health": "OK"}},
        **{f"{first}/DiskDrives/{number}": one for number, one in enumerate(data)},
    }
    return a_bmc("HPE", system, {"DA000000": []}, {"ExpandAll": False, "Levels": False, "Links": False, "NoLinks": True}, (DOT,), more)


def of_lenovo(number, **more):
    """From the description of its maker (pubs.lenovo.com/xcc2-restapi), cut."""
    return {
        "Id": f"Disk.{number}", "Name": "300GB 10K 12Gbps SAS 2.5 HDD", "CapacityBytes": 300000000000, "Model": "ST300MM0048", "SerialNumber": f"LEDUMMY{number:03}",
        "FailurePredicted": False, "StatusIndicator": None, "HotspareType": "None",
        "PhysicalLocation": {"PartLocation": {"LocationType": "Bay", "ServiceLabel": f"Drive {number}", "LocationOrdinalValue": number}, "InfoFormat": "Slot Number", "Info": f"Slot {number}"},
        "Links": {"Chassis": at("/redfish/v1/Chassis/1")}, "Oem": {"Lenovo": {"DriveStatus": "Unconfigured good"}}, "Status": {"State": "Enabled", "Health": "OK"}, **more,
    }


HOME = "/redfish/v1/Systems/1"
XCC, ITS_CONTROLLER = "oss01/bmc/1 RAID_Slot4", f"{HOME}/Storage/RAID_Slot4"
FRONT, DRIVES = "oss01/bmc/box 1", f"{SMART}/ArrayControllers/0/DiskDrives"


def xcc(drives, model="ThinkSystem SR650 V2", vendor="Lenovo", expand=None, ways=(), **others):
    """One chassis for everything, whatever controller a drive belongs to."""
    return a_bmc(vendor, {**at(HOME), "Manufacturer": vendor, "Model": model}, {"RAID_Slot4": drives, **others}, expand, ways)


class AskingBmcs(Looking):
    """One BMC, and what the page gets from it in the end."""

    KIND = disks.Boards

    def put(self, bmc):
        """A new one, of which nobody knows anything yet."""
        self.sources, self.memory = disks.Boards(self.network, UTC), {}
        self.boards["oss01"], self.network.there["10.0.0.31"] = "10.0.0.31", bmc
        return bmc

    def seen(self, *others):
        self.memory = json.loads(json.dumps(self.memory, allow_nan=False))
        return {box["id"]: box for box in disks.together([*self.sources.boxes(), *others], self.memory, UTC)}

    def shown(self, *others):
        return {name: picture(box) for name, box in self.seen(*others).items()}

    def take(self, index, controller=ITS_CONTROLLER):
        """A disk that is not on the list of its controller any more."""
        its = self.network.there["10.0.0.31"].places[controller]
        its["Drives@odata.count"] -= 1
        return its["Drives"].pop(index)


class ABmc(AskingBmcs):
    def test_the_cards_that_a_board_tells_about(self):
        """Linux sees only what these cards made of their disks. Each of them is off the list when the board knows a disk of it, and only then."""
        cards = [{"card": name, "tool": "", "why": "no tool"} for name in ("PERC H740P Mini", "MegaRAID 9580-8i8e", "Dell BOSS")]
        big, other, small = cards
        nobody = {"RAID.Slot.4-1": None, "CPU.1": None}

        def left(*others, state="ok"):
            """After another look, and after somebody has started this program anew."""
            known = disks.known_to_boards(self.sources.boxes(), self.memory, {"oss01": state} if state is not None else {})
            return disks.still_hidden(cards, disks.told_by_boards(known, others).get("oss01", ()))

        bmc = self.put(idrac9(**nobody, **{"RAID.Integrated.1-1": None}))
        self.assertEqual(left(), cards, "nobody has asked it yet")
        self.look()
        self.seen()
        self.assertEqual(left(), [big, other], "it knows only the two small disks to start from")
        # It lists the disks of the PERC as well, and says what this controller is called.
        bmc = self.put(idrac9(**nobody))
        bmc.places[f"{EMBEDDED}/Storage/RAID.Integrated.1-1"]["StorageControllers"] = [{"Name": "PERC H740P Mini", "Model": "PERC H740P Mini"}]
        self.look()
        self.seen()
        self.assertEqual(left(), [other])
        self.assertEqual({disk["by"] for shelf in self.memory["disks"].values() for disk in shelf["disks"].values()}, {"RAID.Integrated.1-1 PERC H740P Mini", "BOSS.Slot.6-1"})
        # The server sees the two small ones itself, so what the board says about them tells nothing about a card.
        own = disks.make_box("oss01/inside", "server", NOW, [disks.make_bay(slot, "ok", serial=f"M2DUMMY{slot}") for slot in (0, 1)], disks.shape_of("", "", 2), vendor="", model="", host="oss01")
        self.assertEqual(left(own), [other, small])
        # Somebody starts this program anew. Until the board has answered, and while its server is off, it counts what it has said before.
        self.sources = disks.Boards(self.network, UTC)
        for state, hidden in (("", [other]), ("ok", [other]), ("silent", cards), ("refused", cards), (None, cards)):
            self.assertEqual(left(state=state), hidden, state)
        # It answers, and then it says nothing for longer than its last word counts.
        self.look()
        self.assertEqual(left(state="silent"), [other])
        self.network.there.pop("10.0.0.31")
        self.look(1200)
        self.assertEqual((self.sources.asked(), left(state="silent")), ({"oss01": "silent"}, cards))

    def test_cards_without_a_name_that_fits(self):
        """Then nobody can say which one the board tells about, so all of them stay on the list until it knows as many controllers as there are cards."""
        cards = [{"card": name, "tool": "", "why": "no tool"} for name in ("MR416i-o Gen11", "NS204i-u Gen11")]
        self.assertEqual(disks.still_hidden(cards, ["DE00A000"]), cards)
        self.assertEqual(disks.still_hidden(cards, ["DE00A000", "DE07B000"]), [])
        self.assertEqual(disks.still_hidden(cards, ["DE00A000 HPE MR416i-o Gen11"]), cards[1:])
        self.assertEqual(disks.still_hidden(cards[:1] * 2, ["1 MR416i-o", "2 MR416i-o"]), [])
        self.assertEqual(disks.still_hidden(cards, ["", "DE00A000 HPE MR416i-o Gen11"]), cards[1:], "one from an older memory has no name, and it may be the same")
        self.assertEqual((disks.still_hidden(cards[:1], ["0"]), disks.still_hidden([], ["0"]), disks.still_hidden(cards, [])), ([], [], cards))

    def test_an_idrac_with_a_raid_controller_and_a_shelf(self):
        self.put(idrac9())
        asked = self.paths()
        self.assertEqual(self.trouble(), {})
        front, small, shelf = sorted(self.sources.boxes(), key=lambda box: (not box["inside"], -len(box["slots"])))
        self.assertEqual((front["id"], front["host"], front["inside"], front["source"]), ("oss01/bmc/Enclosure.Internal.0-1", "oss01", True, "bmc"))
        self.assertEqual((front["vendor"], front["model"], front["units"], front["shape"]["groups"]), ("Dell", "PowerEdge R740xd", 2, [[24]]))
        self.assertEqual(picture(front), "ooos" + "." * 17 + "o..")
        self.assertEqual((small["id"], small["name"], small["inside"], picture(small)), ("oss01/bmc/BOSS.Slot.6-1", "BOSS.Slot.6-1", True, "oo"))
        self.assertEqual((shelf["id"], shelf["inside"], shelf["model"], shelf["units"]), (f"oss01/bmc/{SHELF}:RAID.Slot.4-1", False, "PowerVault MD1400", 2))
        self.assertEqual(picture(shelf), "ooooo.oooooo")
        self.assertEqual(bay(shelf, 4), {
            "slot": 4, "state": "ok", "size": 4000225165312, "model": "TOSHIBA MG04ACA4", "serial": "XEDUMMY004", "heat": None, "why": "", "percent": None, "device": "", "group": "",
            "_by": "RAID.Slot.4-1",
        })
        self.assertNotIn("_by", bay(self.seen()[shelf["id"]], 4), "nobody else needs it")
        self.assertEqual(asked[:5], ["/redfish/v1/", "/redfish/v1/SessionService/Sessions", "/redfish/v1/Systems", EMBEDDED, f"{EMBEDDED}/Storage?{FIRST_LEVEL}"])
        self.assertEqual((len(asked), len(self.paths(299)), len(self.paths(1))), (12, 0, 6))  # Four controllers have drives. The three enclosures are asked once a day.

    def test_a_disk_that_the_raid_controller_has_given_up(self):
        broken = of_dell(5, SHELF, "RAID.Slot.4-1", raid="Failed", health="Critical")
        filled = of_dell(6, SHELF, "RAID.Slot.4-1", raid="Rebuilding")
        filled["Oem"]["Dell"]["DellPhysicalDisk"].update(OperationName="Rebuild", OperationPercentCompletePercent=45)
        self.put(idrac9(**{"RAID.Slot.4-1": [of_dell(4, SHELF, "RAID.Slot.4-1"), broken, filled]}))
        self.look()
        shelf = next(box for box in self.sources.boxes() if not box["inside"])
        self.assertEqual(picture(shelf), "....oFr.....")
        self.assertEqual((bay(shelf, 5)["why"], bay(shelf, 6)["percent"]), ("health Critical, RAID status Failed", 45))

    def test_the_other_words_of_an_idrac_10(self):
        """github.com/dell/dellemc-openmanage-ansible-modules, issue 1149"""
        drives = [of_dell(slot, controller="NonRAID.Integrated.1-1") for slot in range(3)]
        for one, raid in zip(drives, ("NonRAID", "Failed", "NonRAID")):
            one["Oem"] = {"Dell": {"RaidStatus": raid, "DellPCIeSSD": {"RaidStatus": "Unknown"}}}
        system = {**at(EMBEDDED), "Manufacturer": "Dell Inc.", "Model": "PowerEdge R6715", "Oem": {"Dell": {"DellSystem": {"SystemGeneration": "17G Monolithic"}}}}
        self.put(a_bmc("Dell", system, {"NonRAID.Integrated.1-1": drives}, DELL_EXPAND, (FIRST_LEVEL,)))
        self.look()
        box, = self.sources.boxes()
        self.assertEqual((picture(box), said(bay(box, 1)), box["model"], box["units"]), ("oFo", ("failed", "RAID status Failed"), "PowerEdge R6715", 1))

    def test_an_older_idrac_is_not_asked_about_its_enclosures(self):
        bmc = self.put(idrac9())
        bmc.places[EMBEDDED].update(Model="PowerEdge R730xd", Oem={"Dell": {"DellSystem": {"SystemGeneration": "13G Monolithic"}}})
        self.assertFalse([path for path in self.paths() if "Chassis" in path])
        self.assertEqual({box["id"].rpartition("/")[2].partition(":")[0]: picture(box) for box in self.sources.boxes()}, {
            "Enclosure.Internal.0-1": "ooos" + "." * 17 + "o", "Enclosure.External.0-0": "ooooo.oooooo", "BOSS.Slot.6-1": "oo",
        })

    def test_an_ilo_with_a_smart_array(self):
        self.put(ilo5())
        asked = self.paths()
        box, = self.sources.boxes()
        self.assertEqual((box["id"], box["model"], box["units"], picture(box)), ("oss01/bmc/box 1", "ProLiant DL380 Gen10", 2, "oF..os.o"))
        self.assertEqual([one["slot"] for one in box["slots"]], [1, 2, 3, 4, 5, 6, 7, 8])
        self.assertEqual((said(bay(box, 2)), bay(box, 1)["size"], bay(box, 1)["heat"]), (("failed", "health Critical, failed"), 1144609 * 1048576, 33))
        self.assertFalse([path for path in asked if "?" in path and not path.endswith(f"?{DOT}")])

    def test_an_ilo_that_lists_a_disk_in_both_places(self):
        """There they have different sizes, because one place counts in MiB. It is still one disk, also when one of the two does not say where it is."""
        home = f"{HOME}/Storage/DA000000"
        for label in ("Slot=0:Port=1I:Box=1:Bay=1", ""):
            bmc = self.put(ilo5())
            twin = {
                "Id": "0", "SerialNumber": "HPDUMMY1I01", "Model": "HPE EG001200JWJNQ", "CapacityBytes": 1200243695616, "Status": {"Health": "OK", "State": "Enabled"},
                "PhysicalLocation": {"PartLocation": {"ServiceLabel": label}},
            }
            bmc.places[home]["Drives"] = [{**at(f"{home}/Drives/0"), **twin}]
            self.look(1000)
            self.assertEqual(self.pictures(), {"oss01/bmc/box 1": "oF..os.o"}, label)

    def test_an_ilo_without_the_corner(self):
        """servermanagementportal.ext.hpe.com, cut. Newer ones have all drives in the usual place."""
        drives = [{
            "Id": f"CAE913{bay}A", "Name": "Secondary Storage Device", "CapacityBytes": 1000204000000, "MediaType": "HDD", "Model": "MM1000GFJTE", "SerialNumber": f"HPDUMMY{bay}",
            "Location": [{"Info": f"SATA Drive Box 3 Bay {bay}", "InfoFormat": "BayNumber"}],
            "PhysicalLocation": {"PartLocation": {"LocationOrdinalValue": bay, "LocationType": "Bay", "ServiceLabel": f"SATA Drive Box 3 Bay {bay}"}},
            "Oem": {"Hpe": {"DriveStatus": {}, "TemperatureStatus": {}}}, "Status": {"Health": "OK", "State": "Enabled"},
        } for bay in (1, 4)]
        self.put(a_bmc("HPE", {**at("/redfish/v1/Systems/1/"), "Manufacturer": "HPE", "Model": "ProLiant DL380 Gen11"}, {"DA000008": drives}, {"NoLinks": True}, (DOT,)))
        self.look()
        box, = self.sources.boxes()
        self.assertEqual((box["id"], picture(box), said(bay(box, 2))), ("oss01/bmc/box 3", "o??o", ("unknown", "not listed")))

    def test_an_xcc(self):
        self.put(xcc([of_lenovo(1), of_lenovo(2), of_lenovo(4, Status={"State": "Enabled", "Health": "Warning"}, FailurePredicted=True)], expand={"ExpandAll": True}, ways=(ALL,)))
        self.assertEqual(len(self.paths()), 6)
        box, = self.sources.boxes()
        self.assertEqual((box["vendor"], box["model"], picture(box), said(bay(box, 4))), ("Lenovo", "ThinkSystem SR650 V2", "oo?w", ("warn", "health Warning, predicted failure")))

    def test_one_that_gives_only_links(self):
        for expand in (None, {"ExpandAll": False, "Levels": False, "Links": False, "MaxLevels": 0, "NoLinks": False}):
            self.put(xcc([of_lenovo(number) for number in range(4)], "SYS-6029P-TR", "Supermicro", expand))
            asked = self.paths()
            self.assertEqual((len(asked), [path for path in asked if "?" in path]), (6 + 4, []))
            self.assertEqual(self.pictures(), {XCC: "oooo"})
            self.assertEqual(self.sources.boxes()[0]["slots"][0]["slot"], 0)

    def test_one_that_refuses_to_put_all_into_one_answer(self):
        for status, headers, text in ((400, {}, "{}"), (501, {}, ""), (200, {}, '{"error": {"message": "It is not supported."}}')):
            bmc = self.put(xcc([of_lenovo(1), of_lenovo(2)], expand=DELL_EXPAND, ways=(FIRST_LEVEL,)))
            answers = bmc.answer
            with mock.patch.object(bmc, "answer", side_effect=lambda path, headers, body: (status, {}, text) if "?" in path else answers(path, headers, body)):
                self.assertEqual(len([path for path in self.paths(1000) if "?" in path]), 2)  # Once for a list and once for one thing.
                self.assertEqual(self.pictures(), {XCC: "oo"})
                self.assertFalse([path for path in self.paths(300) if "?" in path])
                self.assertEqual(self.pictures(), {XCC: "oo"})
                self.sources._known["oss01"].slow.clear()
                self.assertEqual(len([path for path in self.paths(DAY) if "?" in path]), 2)

    def test_one_that_needs_too_long_for_all_at_once(self):
        bmc = self.put(xcc([of_lenovo(1), of_lenovo(2)], expand=DELL_EXPAND, ways=(FIRST_LEVEL,)))
        answers = bmc.answer

        def slow(path, headers, body):
            if "?" in path:
                raise TimeoutError
            return answers(path, headers, body)

        with mock.patch.object(bmc, "answer", side_effect=slow):
            for later, state in ((0, {"silent": ["oss01"]}), (120, {"silent": ["oss01"]}), (120, {})):
                self.look(later)
                self.assertEqual(self.trouble(), state)
        self.assertEqual(self.pictures(), {XCC: "oo"})

    def test_an_old_one_that_complains_before_it_answers(self):
        bmc = self.put(xcc([of_lenovo(1), of_lenovo(2)]))
        answers = bmc.answer

        def complains(path, headers, body):
            status, answered, text = answers(path, headers, body)
            return status, answered, '{"error": {"message": "No sufficient LICENSE"}}' + text

        with mock.patch.object(bmc, "answer", side_effect=complains):
            self.look()
        self.assertEqual(self.pictures(), {XCC: "oo"})

    def test_a_drive_that_cannot_be_read(self):
        bmc = self.put(xcc([of_lenovo(1), of_lenovo(2)]))
        self.look()
        bmc.places[f"{ITS_CONTROLLER}/Drives/Disk.2"] = 500
        self.look(300)
        box, = self.sources.boxes()
        self.assertEqual((picture(box), said(bay(box, 2)), bay(box, 2)["serial"]), ("o?", ("unknown", "the BMC cannot read it (HTTP 500)"), "LEDUMMY002"))
        self.sources = disks.Boards(self.network, UTC)  # Started anew. Then it knows only the name.
        self.look()
        self.assertEqual([[said(one) for one in box["slots"]] for box in self.sources.boxes()], [[("ok", ""), ("unknown", "the BMC cannot read it (HTTP 500)")]])

    def test_a_drive_that_does_not_answer(self):
        """The others count all the same. Its last answer is good for a while, and then it is an unknown disk in its old bay."""
        for trouble, why in ((503, "HTTP 503"), (429, "HTTP 429"), (TimeoutError, "no answer"), (ConnectionResetError, "no answer")):
            bmc = self.put(xcc([of_lenovo(1), of_lenovo(2), of_lenovo(3)]))
            self.look(1000)
            began, answers = self.now, bmc.answer
            bmc.places[f"{ITS_CONTROLLER}/Drives/Disk.1"]["FailurePredicted"] = True

            def hangs(path, headers, body):
                if not path.endswith("Disk.2"):
                    return answers(path, headers, body)
                if isinstance(trouble, int):
                    return trouble, {}, ""
                raise trouble

            with mock.patch.object(bmc, "answer", side_effect=hangs):
                for later, seen, looked in ((300, "woo", 0), (300, "woo", 0), (300, "w?o", 900)):
                    self.look(later)
                    box, = self.sources.boxes()
                    self.assertEqual((picture(box), box["looked"] - NOW - began, self.trouble()), (seen, looked, {}), why)
                self.assertEqual((said(bay(box, 2)), bay(box, 2)["serial"]), (("unknown", f"the BMC cannot read it ({why})"), "LEDUMMY002"))
            self.look(300)
            self.assertEqual(self.pictures(), {XCC: "woo"})

    def test_a_drive_that_never_answered(self):
        """It has a bay as well, as soon as its name says which."""
        bmc = self.put(xcc([of_lenovo(1), of_lenovo(2)]))
        bmc.places[f"{ITS_CONTROLLER}/Drives/Disk.2"] = 503
        self.look()
        box, = self.sources.boxes()
        self.assertEqual((box["id"], picture(box), said(bay(box, 2)), self.trouble()), (XCC, "o?", ("unknown", "the BMC cannot read it (HTTP 503)"), {}))

    def count(self, bmc, *bays, unread=(), trouble=503):
        """The drives at an iLO, each of them a question of its own. Their addresses are numbers in the order in which it finds them, and say nothing about the bays."""
        bmc.places["/redfish/v1"].pop("ProtocolFeaturesSupported", None)
        bmc.places[f"{SMART}/ArrayControllers/0/UnconfiguredDrives"] = {"Members": []}
        bmc.places[DRIVES] = {"Members": [at(f"{DRIVES}/{number}/") for number in range(len(bays))]}
        bmc.places.update({f"{DRIVES}/{number}": trouble if bay in unread else of_smart_array("1I", 1, bay) for number, bay in enumerate(bays)})
        return bmc

    def test_a_drive_that_cannot_be_read_after_a_new_start(self):
        """The program does not know any more which disk lives at this address. So nobody can say that the one that is missing is gone, however long that takes."""
        bmc = self.put(self.count(ilo5(), 1, 2, 3, 4, 5))
        self.look()
        self.assertEqual(self.shown(), {FRONT: "ooooo..."})
        self.sources = disks.Boards(self.network, UTC)
        self.count(bmc, 1, 2, 3, 4, 5, unread=[3])
        for later in [300] * 10 + [8 * DAY]:
            self.look(later)
            seen = self.seen()
            self.assertEqual({name: picture(box) for name, box in seen.items()}, {FRONT: "oo?oo...", f"{FRONT} loose": "?"})
            self.assertEqual((said(bay(seen[FRONT], 3)), bay(seen[FRONT], 3)["serial"]), (("unknown", "not listed since 2026-12-24 00:05"), "HPDUMMY1I03"))
            self.assertEqual((said(bay(seen[f"{FRONT} loose"], 1)), bay(seen[f"{FRONT} loose"], 1)["device"]), (("unknown", "the BMC cannot read it (HTTP 503)"), "2"))
        self.count(bmc, 1, 2, 3, 4, 5)
        self.look(300)
        self.assertEqual(self.shown(), {FRONT: "ooooo..."})

    def test_the_only_drive_of_a_box_cannot_be_read_after_a_new_start(self):
        bmc = self.put(xcc([of_lenovo(1)], M2=[of_lenovo(0, Id="M2.0", SerialNumber="M2DUMMY0")]))
        self.look()
        self.assertEqual(self.shown(), {XCC: "o", "oss01/bmc/1 M2": "o"})
        self.sources = disks.Boards(self.network, UTC)
        bmc.places[f"{HOME}/Storage/M2/Drives/M2.0"] = 503
        for _ in range(10):
            self.look(300)
            self.assertEqual(self.shown(), {XCC: "o", "oss01/bmc/1 M2": "?", "oss01/bmc/M2 loose": "?"})

    def test_one_disk_is_gone_and_another_one_cannot_be_read(self):
        """They are two disks when the BMC could not read the other one before that already, or has read it since then. Nobody knows it only when both begin at the same time."""
        for trouble, before, looks in (
            *((trouble, [4], [([4], "ooo?F...")]) for trouble in (503, 404, {})),
            (503, [], [([4], "oooo?...")] * 2 + [([4], "ooo??...")] * 6 + [([], "ooooF..."), ([4], "ooooF...")]),
            (503, [2], [([4], "oooo?..."), ([2], "ooooF...")]),
        ):
            bmc = self.put(self.count(ilo5(), 1, 2, 3, 4, 5))
            self.look()
            self.count(bmc, 1, 2, 3, 4, 5, unread=before, trouble=trouble)
            for _ in range(4):
                self.look(300)
                self.shown()
            for unread, seen in looks:
                self.count(bmc, 1, 2, 3, 4, unread=unread, trouble=trouble)
                self.look(300)
                self.assertEqual(self.shown(), {FRONT: seen}, (trouble, before, unread))

    def test_an_address_that_names_the_bay(self):
        """The drive that cannot be read is the one in this bay, so the one that is missing in another bay is gone."""
        for drives in ([of_lenovo(slot) for slot in (1, 2, 3)], [{**of_lenovo(slot), "Id": f"Disk.Bay.{slot}"} for slot in (1, 2, 3)], [of_dell(slot, controller="RAID_Slot4") for slot in (1, 2, 3)]):
            bmc = self.put(xcc(drives))
            self.look()
            self.shown()
            its, _ = self.take(0), self.take(1)
            bmc.places[ITS_CONTROLLER]["Drives"].insert(0, its)
            bmc.places[its["@odata.id"]] = 503
            self.look(300)
            self.assertEqual(list(self.shown().values()), ["ooF"], its)
            self.sources = disks.Boards(self.network, UTC)
            self.look(300)
            self.assertEqual(list(self.shown().values()), ["?oF"], its)

    def test_an_ilo_counts_its_drives_anew(self):
        """One is gone, and all behind it have another address. So the one that cannot be read may be any of those that are missing, also when somebody else could not be read there before."""
        for before in ([], [2]):
            bmc = self.put(self.count(ilo5(), 1, 2, 3, 4, 5))
            self.look()
            self.count(bmc, 1, 2, 3, 4, 5, unread=before)
            for _ in range(4):
                self.look(300)
                self.shown()
            self.count(bmc, 2, 3, 4, 5, unread=[3])
            for _ in range(8):
                self.look(300)
                self.assertEqual(self.shown(), {FRONT: "?o?oo..."}, before)
            self.count(bmc, 2, 3, 4, 5)
            self.look(300)
            self.assertEqual(self.shown(), {FRONT: "Foooo..."}, before)

    def test_a_slow_ilo_counts_its_drives_anew(self):
        """It needs two looks for all of them. After the first one, a part of what is known is still from before."""
        bmc = self.put(self.count(ilo5(), *range(1, 61)))
        answers = bmc.answer

        def slow(path, headers, body):
            self.now += 4
            return answers(path, headers, body)

        with mock.patch.object(bmc, "answer", side_effect=slow):
            for _ in range(3):
                self.look(500)
            self.assertEqual(self.shown(), {FRONT: "o" * 60})
            self.count(bmc, *range(1, 10), *range(11, 61))
            for picture_now in ("o" * 9 + "?" + "o" * 49 + "?", "o" * 9 + "F" + "o" * 50, "o" * 9 + "F" + "o" * 50):
                self.look(500)
                self.assertEqual(self.shown(), {FRONT: picture_now})

    def test_when_no_drive_answers(self):
        """Three in a row are enough to know that. Then it is the BMC, and it is silent."""
        bmc = self.put(xcc([of_lenovo(number) for number in range(8)]))
        for number in range(8):
            bmc.places[f"{ITS_CONTROLLER}/Drives/Disk.{number}"] = 503
        self.assertEqual(len([path for path in self.paths() if "/Drives/" in path]), 3)
        self.assertEqual((self.trouble(), self.pictures()), ({"silent": ["oss01"]}, {}))
        bmc = self.put(xcc([of_lenovo(number) for number in range(8)]))
        self.look()
        for number in range(8):
            bmc.places[f"{ITS_CONTROLLER}/Drives/Disk.{number}"] = 503
        for later in (300, 120, 120, 120, 120, 120):
            self.look(later)
        self.assertEqual((self.trouble(), self.pictures()), ({"silent": ["oss01"]}, {XCC: "????????"}))

    def test_a_slow_one_that_gives_only_links(self):
        """60 drives with four seconds each are more than one look has time for. The next one goes on where this one stopped, and the BMC gets a rest that is as long."""
        bmc = self.put(xcc([of_lenovo(number) for number in range(60)]))
        answers, told = bmc.answer, {}

        def slow(path, headers, body):
            self.now += 4
            told[path] = self.now
            return answers(path, headers, body)

        def look():
            began = self.now = self.now + 1
            self.assertGreater(len(self.look()), 40)
            took = self.now - began
            self.assertLessEqual(took, disks.Boards.LONGEST - disks.REST + 4)
            self.assertEqual(self.look(took - 1), [])
            return {box["id"]: (picture(box), box["looked"] - NOW) for box in self.sources.boxes()}, self.trouble()

        def oldest():
            return min(when for path, when in told.items() if "/Drives/" in path)

        with mock.patch.object(bmc, "answer", side_effect=slow):
            self.assertEqual(look(), ({}, {"silent": ["oss01"]}))
            began = self.now
            self.assertEqual(look(), ({XCC: ("o" * 60, oldest())}, {}))
            self.assertLess(told["/redfish/v1/"], began)  # What it said about itself still counts, so all of the time is for the drives.
            bmc.places[f"{ITS_CONTROLLER}/Drives/Disk.7"]["Status"] = {"Health": "Critical", "State": "Enabled"}
            look()
            self.assertEqual(look(), ({XCC: ("o" * 7 + "F" + "o" * 52, oldest())}, {}))
        self.assertEqual(bmc.logins, 1)

    def test_an_answer_that_says_nothing(self):
        """Its status is good and there is nothing in it. That is no proof that the disk is gone."""
        place = f"{ITS_CONTROLLER}/Drives/Disk.2"
        for nothing in ({}, at(place), {**at(place), "Id": "Disk.2", "Name": "Drive"}, {**at(place), "Status": {}, "SerialNumber": None}, {"error": {"message": "busy"}}, {"Members": []}):
            bmc = self.put(xcc([of_lenovo(1), of_lenovo(2), of_lenovo(3)]))
            self.look(1000)
            self.shown()
            bmc.places[place] = nothing
            self.look(300)
            self.assertEqual(self.shown(), {XCC: "o?o"}, nothing)
            box = self.seen()[XCC]
            self.assertEqual((said(bay(box, 2)), bay(box, 2)["serial"]), (("unknown", "the BMC says nothing about it"), "LEDUMMY002"), nothing)

    def test_a_list_that_is_not_complete(self):
        """It says itself how long it is. A disk that was only left out is not gone. But one that is missing again and again is."""
        bmc = self.put(xcc([of_lenovo(1), of_lenovo(2), of_lenovo(3)]))
        self.look()
        controller = bmc.places[ITS_CONTROLLER]
        controller["Drives"].pop()
        for later, seen, looked in ((300, "ooo", 0), (120, "oo", 420), (300, "oo", 720)):
            self.look(later)
            self.assertEqual((self.pictures(), self.sources.boxes()[0]["looked"]), ({XCC: seen}, NOW + looked))
        controller["Drives"].pop()
        self.look(300)
        self.assertEqual((self.pictures(), self.sources.boxes()[0]["looked"]), ({XCC: "oo"}, NOW + 720))
        controller["Drives@odata.count"] = 1
        self.look(120)
        self.assertEqual(self.pictures(), {XCC: "o"})

    def test_a_list_in_several_pages(self):
        bmc = self.put(xcc([of_lenovo(1)], M2=[of_lenovo(0, Id="M2.0", SerialNumber="M2DUMMY0")], M3=[of_lenovo(0, Id="M3.0", SerialNumber="M3DUMMY0")]))
        home, answers = f"{HOME}/Storage", bmc.answer
        controllers = bmc.places[home]["Members"]

        def pages(path, headers, body):
            if path.partition("?")[0] != home:
                return answers(path, headers, body)
            number = int(path.partition("?$skip=")[2] or 0)
            following = {"Members@odata.nextLink": f"{home}?$skip={number + 1}"} if number < 2 else {}
            return 200, {}, json.dumps({"Members": [controllers[number]], "Members@odata.count": 3, **following})

        with mock.patch.object(bmc, "answer", side_effect=pages):
            self.look()
        self.assertEqual((self.pictures(), self.trouble()), ({XCC: "o", "oss01/bmc/1 M2": "o", "oss01/bmc/1 M3": "o"}, {}))

    def test_a_controller_that_cannot_be_read(self):
        """Then nobody knows whether its disks are still there, so the last complete answer counts."""
        bmc = self.put(xcc([of_lenovo(1), of_lenovo(2)]))
        self.look()
        for broken in (500, None):
            bmc.places[ITS_CONTROLLER] = broken
            self.look(300)
            self.assertEqual((self.pictures(), self.sources.boxes()[0]["looked"]), ({XCC: "oo"}, NOW))

    def test_a_server_that_is_switched_off(self):
        for state in ("Off", "PoweringOff", "PoweringOn"):
            bmc = self.put(xcc([of_lenovo(1), of_lenovo(2)]))
            self.look(1000)
            bmc.places[HOME]["PowerState"] = state
            bmc.places[ITS_CONTROLLER]["Drives"] = []
            self.look(300)
            box, = self.sources.boxes()
            self.assertEqual((picture(box), said(bay(box, 2)), bay(box, 2)["serial"]), ("??", ("unknown", "the server is off"), "LEDUMMY002"), state)
            self.assertEqual((box["looked"], self.trouble()), (NOW + self.now, {}), state)

    def test_a_server_that_is_switched_on_again(self):
        """Its BMC lists the disks one after the other. The ones that are not there yet are no broken ones, until it had enough time."""
        bmc = self.put(xcc([of_lenovo(slot) for slot in range(1, 7)]))
        self.look()
        self.shown()
        bmc.places[HOME]["PowerState"] = "Off"
        self.look(300)
        self.assertEqual(self.shown(), {XCC: "??????"})
        bmc.places[HOME]["PowerState"] = "On"
        late = [self.take(4), self.take(3)]
        for later in (300, 300, 1200):
            self.look(later)
            self.assertEqual(self.shown(), {XCC: "ooo??o"})
        self.assertEqual(said(bay(self.seen()[XCC], 4)), ("unknown", "not listed since 2026-12-24 00:10"))
        bmc.places[ITS_CONTROLLER]["Drives"].append(late[1])
        self.look(600)
        self.assertEqual((self.shown(), said(bay(self.seen()[XCC], 5))), ({XCC: "oooo" + "Fo"}, ("failed", "gone since 2026-12-24 00:10")))
        self.take(0)  # By now it runs, and one that vanishes is a broken one at once.
        self.look(300)
        self.assertEqual(self.shown(), {XCC: "FoooFo"})

    def test_a_server_that_goes_down_slowly(self):
        """Its BMC lists no disks any more some minutes before it says that the server is off. Hours later that is still no proof that they are gone."""
        bmc = self.put(xcc([of_lenovo(slot) for slot in range(1, 5)]))
        its = bmc.places[ITS_CONTROLLER]
        self.look()
        self.shown()
        all_of_them, its["Drives"], its["Drives@odata.count"] = its["Drives"], [], 0
        self.look(300)
        self.assertEqual((self.shown(), said(bay(self.seen()[XCC], 1))), ({XCC: "????"}, ("unknown", "not listed since 2026-12-24 00:05")))
        for state, later in (("Off", 300), ("Off", 2 * HOUR), ("On", 300), ("On", 1500)):
            bmc.places[HOME]["PowerState"] = state
            self.look(later)
            self.assertEqual(self.shown(), {XCC: "????"}, (state, later))
        its["Drives"] = all_of_them[:3]
        self.look(300)
        self.assertEqual((self.shown(), said(bay(self.seen()[XCC], 4))), ({XCC: "oooF"}, ("failed", "gone since 2026-12-24 00:05")))

    def test_a_board_beside_the_server(self):
        """A board with GPUs can be a system of its own. It is on while the server is off, or does not say so, and it has no disks."""
        for power_state in ("On", None):
            bmc = self.put(xcc([of_lenovo(1), of_lenovo(2)]))
            bmc.places["/redfish/v1/Systems"]["Members"].append(at("/redfish/v1/Systems/HGX_Baseboard_0"))
            bmc.places["/redfish/v1/Systems/HGX_Baseboard_0"] = {**at("/redfish/v1/Systems/HGX_Baseboard_0"), "PowerState": power_state, "SystemType": "Physical"}
            self.look(1000)
            self.assertEqual(self.shown(), {XCC: "oo"})
            bmc.places[HOME]["PowerState"] = "Off"
            bmc.places[ITS_CONTROLLER].update({"Drives": [], "Drives@odata.count": 0})
            for later in (300, 1800, 1800):
                self.look(later)
                self.assertEqual((self.shown(), said(bay(self.seen()[XCC], 1)), self.trouble()), ({XCC: "??"}, ("unknown", "the server is off"), {}), power_state)

    def test_two_systems_with_disks(self):
        """The names of their boxes are the same. Each of them has a box of its own, and that one of them is off says nothing about the other."""
        bmc, other = self.put(xcc([of_lenovo(1), of_lenovo(2)])), "/redfish/v1/Systems/2"
        for place, answer in list(bmc.places.items()):
            if place.startswith(HOME):
                bmc.places[place.replace(HOME, other)] = json.loads(json.dumps(answer).replace(HOME, other).replace("LEDUMMY", "ZZDUMMY"))
        bmc.places["/redfish/v1/Systems"]["Members"].append(at(other))
        self.look()
        self.assertEqual(self.shown(), {XCC: "oo", f"{XCC} 2": "oo"})
        for off, seen in ((other, {XCC: "oo", f"{XCC} 2": "??"}), (HOME, {XCC: "??", f"{XCC} 2": "oo"})):
            bmc.places[HOME]["PowerState"] = bmc.places[other]["PowerState"] = "On"
            bmc.places[off]["PowerState"] = "Off"
            self.look(300)
            self.assertEqual(self.shown(), seen)

    def test_one_that_only_knows_ipmi(self):
        for reason in (ConnectionRefusedError(), ssl.SSLError("wrong version number")):
            with mock.patch.object(Network, "__call__", side_effect=reason):
                self.put(None)
                self.look()
                self.assertEqual((self.trouble(), self.look(899)), ({"without": ["oss01"]}, []))
        for status, text in ((404, "<html>Not found</html>"), (200, "<html>{Welcome}</html>"), (200, '{"hello": "world"}')):
            bmc = self.put(mock.Mock())
            bmc.answer.return_value = status, {}, text
            self.assertEqual((self.paths(1000), self.trouble()), (["/redfish/v1/"], {"without": ["oss01"]}))

    def test_one_without_the_licence(self):
        bmc = self.put(xcc([of_lenovo(1)]))
        no, answers = (403, {}, '{"error": {"message": "This needs the SFT-OOB-LIC license"}}'), bmc.answer
        with mock.patch.object(bmc, "answer", side_effect=lambda path, headers, body: answers(path, headers, body) if path == "/redfish/v1/" else no):
            self.look()
        self.assertEqual(self.trouble(), {"without": ["oss01"]})

    def test_a_wrong_password_is_not_tried_again_and_again(self):
        self.put(xcc([of_lenovo(1)]))
        self.assertEqual(self.paths(password="wrong"), ["/redfish/v1/", "/redfish/v1/SessionService/Sessions"])
        self.assertEqual((self.trouble(), self.look(899, "wrong")), ({"refused": ["oss01"]}, []))
        self.assertEqual(len(self.look(1, "wrong")), 2)
        self.look(1)
        self.assertEqual((self.trouble(), self.pictures()), ({}, {XCC: "o"}))

    def test_one_that_says_no_in_other_words(self):
        """An iLO sends 400 to a wrong password. That is no reason to try it once more in another way."""
        bmc = self.put(xcc([of_lenovo(1)]))
        no, answers = (400, {}, '{"error": {"@Message.ExtendedInfo": [{"MessageId": "Base.1.4.UnauthorizedLoginAttempt"}]}}'), bmc.answer
        with mock.patch.object(bmc, "answer", side_effect=lambda path, headers, body: no if body else answers(path, headers, body)):
            self.assertEqual(self.paths(password="wrong"), ["/redfish/v1/", "/redfish/v1/SessionService/Sessions"])
            self.assertEqual((self.trouble(), self.look(899, "wrong")), ({"refused": ["oss01"]}, []))

    def test_a_password_that_is_changed_in_the_middle(self):
        """Then it is tried once, and not once for every drive or enclosure that is left."""
        for sessions in (True, False):
            for where, before in (("/Drives/", 3), ("/Chassis/", 1)):
                bmc, asked = self.put(idrac9()), []
                bmc.places["/redfish/v1"].pop("ProtocolFeaturesSupported")
                bmc.sessions, answers = sessions, bmc.answer
                self.look(1000)

                def changed(path, headers, body):
                    asked.append(path)
                    if len([path for path in asked if where in path]) == before:
                        bmc.password, bmc.tokens = "another", set()
                    return answers(path, headers, body)

                with mock.patch.object(bmc, "answer", side_effect=changed):
                    self.look(DAY + 1)
                self.assertEqual((len([path for path in asked if where in path]), bmc.wrong, self.trouble()), (before, 1, {"refused": ["oss01"]}), (sessions, where))
                self.assertEqual((self.look(899), len(self.look(1)) > 0, bmc.wrong, self.look(899)), ([], True, 2, []), (sessions, where))

    def test_one_login_for_all_questions(self):
        """Newer iDRACs can be told to take nothing else. And where a directory knows the accounts, every login takes seconds."""
        bmc = self.put(xcc([of_lenovo(1)]))
        bmc.basic = False
        self.look()
        self.assertEqual((self.pictures(), bmc.logins), ({XCC: "o"}, 1))
        self.assertFalse([path for path in self.paths(300) if "Session" in path])
        bmc.tokens = set()  # It started anew.
        self.look(300)
        self.assertEqual((self.trouble(), bmc.logins, self.sources.boxes()[0]["looked"]), ({}, 2, NOW + 600))
        self.look(300, "wrong")
        self.assertEqual((self.trouble(), bmc.logins), ({"refused": ["oss01"]}, 3))
        self.assertEqual(self.look(899, "wrong"), [])

    def test_one_that_gives_no_session(self):
        """It knows none, has no room for one more, or does not take the key that it has given out itself. Then the account goes along with every question, for a day."""
        for name, change in (
            ("none", lambda bmc: bmc.places["/redfish/v1"].pop("Links")), ("no room", lambda bmc: setattr(bmc, "sessions", False)),
            ("a key for nothing", lambda bmc: setattr(bmc, "knows", lambda headers: "X-Auth-Token" not in headers and Bmc.knows(bmc, headers))),
        ):
            bmc = self.put(xcc([of_lenovo(1)]))
            change(bmc)
            self.look(1000)
            self.assertEqual((self.trouble(), self.pictures(), bmc.wrong), ({}, {XCC: "o"}, 0), name)
            self.assertFalse([path for path in self.paths(300) if "Session" in path], name)
            self.assertEqual((self.trouble(), self.pictures(), bmc.wrong), ({}, {XCC: "o"}, 0), name)

    def test_a_drive_that_the_account_may_not_see(self):
        """The others still count. One without sessions that says 401 to it seems to mean the password, until it says so again and only there."""
        for no, sessions, first in ((403, True, {}), (401, True, {}), (403, False, {}), (401, False, {"refused": ["oss01"]})):
            bmc = self.put(xcc([of_lenovo(1), of_lenovo(2)]))
            bmc.sessions, bmc.places[f"{ITS_CONTROLLER}/Drives/Disk.1"] = sessions, no
            self.look(1000)
            self.assertEqual(self.trouble(), first, (no, sessions))
            for later in (900, 300):
                self.look(later)
                box, = self.sources.boxes()
                self.assertEqual((picture(box), said(bay(box, 1)), self.trouble()), ("?o", ("unknown", "the BMC cannot read it (not allowed)"), {}), (no, sessions))

    def test_one_that_says_403_when_it_has_forgotten_the_key(self):
        bmc = self.put(xcc([of_lenovo(1)]))
        self.look()
        answers = bmc.answer

        def forbidden(path, headers, body):
            status, answered, text = answers(path, headers, body)
            return (403 if status == 401 else status), answered, text

        bmc.tokens = set()
        with mock.patch.object(bmc, "answer", side_effect=forbidden):
            self.look(300)
        self.assertEqual((self.trouble(), self.sources.boxes()[0]["looked"], bmc.logins, bmc.wrong), ({}, NOW + 300, 2, 0))

    def test_an_account_that_may_not_see_everything(self):
        bmc = self.put(idrac9())
        for name in [name for name in bmc.places if "Chassis" in name]:
            bmc.places[name] = 403
        self.look()
        self.assertEqual((self.trouble(), self.pictures()["oss01/bmc/Enclosure.Internal.0-1"]), ({}, "ooos" + "." * 17 + "o"))
        bmc.places["/redfish/v1/Systems"] = 403
        self.sources = disks.Boards(self.network, UTC)
        self.look()
        self.assertEqual(self.trouble(), {"refused": ["oss01"]})

    def test_one_that_breaks_down_over_its_enclosures(self):
        bmc = self.put(idrac9())
        answers = bmc.answer

        def falls_over(path, headers, body):
            if "Chassis" in path:
                raise ConnectionResetError
            return answers(path, headers, body)

        with mock.patch.object(bmc, "answer", side_effect=falls_over):
            asked = [len([path for path in self.paths(300) if "Chassis" in path]) for _ in range(4)]
        self.assertEqual((asked, self.trouble(), len(self.pictures())), ([1, 1, 1, 0], {}, 3))  # Not more than one in a look, and each of them once a day.

    def test_the_time_is_over_before_a_question(self):
        """That says nothing against the question, so the next look asks it as always."""
        self.put(idrac9())
        always = self.paths()
        for before, question in (("/redfish/v1/", "Sessions"), (EMBEDDED, f"?{FIRST_LEVEL}"), (f"{EMBEDDED}/Storage/BOSS.Slot.6-1?{FIRST_LEVEL}", "Chassis")):
            bmc = self.put(idrac9())
            answers = bmc.answer

            def slow(path, headers, body):
                self.now += 300 if path == before else 0
                return answers(path, headers, body)

            with mock.patch.object(bmc, "answer", side_effect=slow):
                self.assertFalse([path for path in self.paths(1000) if question in path], before)
            self.assertEqual([path for path in self.paths(1000) if question in path], [path for path in always if question in path], before)
            self.assertEqual((self.trouble(), len(self.pictures())), ({}, 3), before)

    def test_its_enclosures_do_not_answer_any_more(self):
        """How many bays they have is known from yesterday, also when the whole BMC was silent in between."""
        for silent in (False, True):
            bmc = self.put(idrac9())
            self.look(1000)
            before, answers = self.pictures(), bmc.answer
            self.assertEqual(sorted(map(len, before.values())), [2, 12, 24])
            if silent:
                del self.network.there["10.0.0.31"]
                self.look(300)
                self.network.there["10.0.0.31"] = bmc

            def hangs(path, headers, body):
                if "Chassis" in path:
                    raise TimeoutError
                return answers(path, headers, body)

            with mock.patch.object(bmc, "answer", side_effect=hangs):
                for later in (DAY + 1, 300):
                    self.look(later)
                    self.assertEqual((self.pictures(), self.trouble()), (before, {}), silent)

    def test_a_link_that_leads_away_is_not_followed(self):
        bmc = self.put(xcc([of_lenovo(1)]))
        bmc.places[ITS_CONTROLLER]["Drives"] += [at("https://192.0.2.9/redfish/v1/x"), at("//192.0.2.9/redfish/v1/x"), at("/api/logout"), at(7)]
        self.look()
        self.assertEqual({asked.split()[0] for asked in self.network.asked}, {"10.0.0.31"})
        self.assertFalse([asked for asked in self.network.asked if "192.0.2.9" in asked or "logout" in asked])
        self.assertEqual(self.pictures(), {XCC: "o"})

    def test_a_server_without_any_disk(self):
        bmc = self.put(xcc([]))
        self.look()
        self.assertEqual((self.trouble(), self.pictures()), ({}, {}))
        del bmc.places[HOME]["Storage"]
        self.look(300)
        self.assertEqual(self.trouble(), {"without": ["oss01"]})

    def test_a_serial_number_that_is_none(self):
        """When one controller names the same one for several disks, they are not one disk."""
        self.put(xcc([of_lenovo(slot, SerialNumber="ABCDEFGH") for slot in range(3)]))
        self.look()
        self.assertEqual(self.shown(), {XCC: "ooo"})

    def test_a_disk_that_two_controllers_list(self):
        """It is one disk. The worse word counts."""
        twin = {**of_dell(3, controller="RAID.Integrated.1-2"), "SerialNumber": of_dell(3)["SerialNumber"], "FailurePredicted": True}
        self.put(idrac9(**{"RAID.Integrated.1-1": [of_dell(3)], "RAID.Integrated.1-2": [twin], "CPU.1": None, "BOSS.Slot.6-1": None, "RAID.Slot.4-1": None}))
        self.look()
        box, = self.sources.boxes()
        self.assertEqual(picture(box), "...w" + "." * 20)

    def test_two_disks_with_the_same_number(self):
        """Every controller may begin with its own first bay. A small disk to start from never covers a dead one of the front, whoever is listed first."""
        for turned in (False, True):
            bmc = self.put(xcc([of_lenovo(slot) for slot in range(4)], M2=[of_lenovo(0, Id="M2.0", SerialNumber="M2DUMMY0", Model="M.2"), {"Id": "Disk.1", "Status": {"State": "Absent"}}]))
            if turned:
                bmc.places[f"{HOME}/Storage"]["Members"].reverse()
            self.look(1000)
            self.assertEqual(self.shown(), {XCC: "oooo", "oss01/bmc/1 M2": "o."}, turned)
            self.take(0)
            for later in (300, 3 * DAY):
                self.look(later)
                self.assertEqual(self.shown(), {XCC: "Fooo", "oss01/bmc/1 M2": "o."}, turned)

    def test_two_controllers_at_one_front(self):
        """They can share its bays. When both name a disk in the same one, each of them gets a box of its own, and nothing moves when one of these disks dies."""
        one, two, front = "RAID.Integrated.1-1", "RAID.Integrated.1-2", "oss01/bmc/Enclosure.Internal.0-1"
        nothing_else, no_disk = {"CPU.1": None, "BOSS.Slot.6-1": None, "RAID.Slot.4-1": None}, {"Status": {"State": "Absent"}, "SerialNumber": None}
        self.put(idrac9(**{one: [of_dell(0), of_dell(1), of_dell(4, **no_disk)], two: [of_dell(4, controller=two), of_dell(5, controller=two)], **nothing_else}))
        self.look()
        self.assertEqual(self.shown(), {front: "oo..oo" + "." * 18})
        self.put(idrac9(**{one: [of_dell(0), of_dell(1)], two: [of_dell(1, controller=two, SerialNumber="ZZDUMMY1"), of_dell(2, controller=two)], **nothing_else}))
        self.look(1000)
        self.assertEqual(self.shown(), {f"{front} {one}": "oo" + "." * 22, f"{front} {two}": ".oo" + "." * 21})
        self.assertEqual({box["name"] for box in self.sources.boxes()}, {f"Backplane 1 {one}", f"Backplane 1 {two}"})
        self.take(1, f"{EMBEDDED}/Storage/{one}")
        for later in (300, 3 * DAY):
            self.look(later)
            self.assertEqual(self.shown(), {f"{front} {one}": "oF" + "." * 22, f"{front} {two}": ".oo" + "." * 21})
        self.look(8 * DAY)  # Nobody has claimed the same bay for a week. So it is one front again, and the dead one is still missed where it was.
        self.assertEqual(self.shown(), {front: "ooo" + "." * 21, f"{front} {one}": ".F" + "." * 22})

    def test_two_disks_of_one_controller_in_one_bay(self):
        """Then nobody knows where they are. The bay is an unknown one, and both disks are still there to see, with the names that the BMC has for them."""
        twins = [of_lenovo(2, Id=f"Twin.{number}", SerialNumber=f"ZZDUMMY{number}") for number in (1, 2)]
        self.put(xcc([of_lenovo(1), *twins, of_lenovo(3)]))
        self.look()
        seen = self.seen()
        self.assertEqual({name: picture(box) for name, box in seen.items()}, {XCC: "o?o", f"{XCC} loose": "oo"})
        self.assertEqual((said(bay(seen[XCC], 2)), [one["device"] for one in seen[f"{XCC} loose"]["slots"]]), (("unknown", "the BMC names two disks for this bay"), ["Twin.1", "Twin.2"]))
        self.take(1)
        self.look(300)
        self.assertEqual(self.shown(), {XCC: "o?o", f"{XCC} loose": "Fo"})
        self.look(8 * DAY)
        self.assertEqual(self.shown(), {XCC: "ooo", f"{XCC} loose": "F"})  # Two places are clear again, and the dead one is still missed.

    def test_disks_without_a_number(self):
        """The numbers are made up, so they must not change: the one that died is red, and the others stay where they are."""
        drives = [{"Id": f"CAE913{letter}", "Name": "Secondary Storage Device", "Model": "MM1000GFJTE", "SerialNumber": f"HPDUMMY{letter}", "Status": {"Health": "OK"}} for letter in "ABCD"]
        self.put(xcc(drives))
        self.look()
        box, = self.seen().values()
        self.assertEqual((box["id"], box["name"], picture(box), bay(box, 2)["device"]), ("oss01/bmc/RAID_Slot4 loose", "RAID_Slot4", "oooo", "CAE913B"))
        self.assertEqual([one["called"] for one in box["slots"]], ["CAE913A", "CAE913B", "CAE913C", "CAE913D"])
        self.take(1)
        self.look(300)
        box, = self.seen().values()
        self.assertEqual((picture(box), bay(box, 2)["serial"], bay(box, 3)["serial"]), ("oFoo", "HPDUMMYB", "HPDUMMYC"))
        self.sources = disks.Boards(self.network, UTC)  # Started anew, and one cannot be read. Its name tells which one that is.
        self.network.there["10.0.0.31"].places[f"{ITS_CONTROLLER}/Drives/CAE913A"] = 503
        self.look(300)
        self.assertEqual(self.shown(), {box["id"]: "?Foo"})

    def test_the_front_and_the_rear_of_a_supermicro(self):
        """Both begin with bay 0, and only the address of a drive tells in which enclosure it is. The one it was asked at does as well as the one in its answer."""
        name = "HA-RAID.0.StorageEnclosure"

        def drive(cage, slot):
            place = f"/redfish/v1/Chassis/{name}.{cage}/Drives/Disk.Bay.{slot}"
            return {**at(place), "Id": str(slot), "Name": f"Disk.Bay.{slot}", "Model": "ST16000NM001G", "SerialNumber": f"ZZDUMMY{cage}{slot}", "Status": {"Health": "OK", "State": "Enabled"}}

        for told in (True, False):
            front, rear = [drive(0, slot) for slot in range(4)], [drive(1, slot) for slot in range(2)]
            self.put(a_bmc("Supermicro", {**at(HOME), "Manufacturer": "Supermicro", "Model": "SSG-640SP-E1CR60"}, {"HA-RAID": front + rear}))
            for one in self.network.there["10.0.0.31"].places.values():
                if "SerialNumber" in one and not told:
                    del one["@odata.id"]
            self.look(1000)
            self.assertEqual(self.shown(), {f"oss01/bmc/{name}.0": "oooo", f"oss01/bmc/{name}.1": "oo"}, told)
            self.take(0, f"{HOME}/Storage/HA-RAID")
            self.look(300)
            self.assertEqual(self.shown(), {f"oss01/bmc/{name}.0": "Fooo", f"oss01/bmc/{name}.1": "oo"}, told)

    def test_a_drive_that_two_controllers_name(self):
        """It is asked once, and it belongs to the first of them."""
        bmc = self.put(xcc([of_lenovo(1), of_lenovo(2)], Other=[]))
        bmc.places[f"{HOME}/Storage/Other"].update({"Drives": [at(f"{ITS_CONTROLLER}/Drives/Disk.1")], "Drives@odata.count": 1})
        self.assertEqual(len([path for path in self.paths() if path.endswith("Disk.1")]), 1)
        self.assertEqual(self.pictures(), {XCC: "oo"})

    def test_a_gap_in_the_numbers(self):
        """The page draws the bays by their place in the list, so every number is there."""
        self.put(xcc([of_lenovo(slot) for slot in (0, 1, 2, 7)]))
        self.look()
        self.assertEqual(self.shown(), {XCC: "ooo????o"})
        self.take(3)
        self.look(300)
        self.assertEqual(self.shown(), {XCC: "ooo????F"})
        self.take(0)
        self.look(300)
        self.assertEqual(self.shown(), {XCC: "Foo????F"})
        self.look(8 * DAY)  # Nobody put another one in, so both are still missed.
        self.assertEqual(self.shown(), {XCC: "Foo????F"})
        for number in ("0", "7"):
            self.memory["disks"][XCC]["disks"][number]["left_empty"] = True
        self.look(300)  # Now nobody misses the two any more, but the other disks are still in the second and the third bay.
        box = self.seen()[XCC]
        self.assertEqual((picture(box), box["slots"][0]["slot"]), ("?oo", 0))

    def test_a_front_that_begins_with_another_number(self):
        """A second cage of a Dell goes on where the first one ends."""
        cage = "Enclosure.Internal.0-2"
        bmc = self.put(idrac9(**{"RAID.Integrated.1-1": [of_dell(slot, cage) for slot in (9, 10, 14)], "CPU.1": None, "BOSS.Slot.6-1": None, "RAID.Slot.4-1": None}))
        bmc.places[f"/redfish/v1/Chassis/{cage}:RAID.Integrated.1-1"] = {"Id": "x", "Oem": {"Dell": {"DellEnclosure": {"SlotCount": 8}}}}
        self.look()
        box, = self.seen().values()
        self.assertEqual((picture(box), box["slots"][0]["slot"]), (".oo...o.", 8))


class TheWordsOfAllMakers(unittest.TestCase):
    def test_how_a_disk_is(self):
        fine = {"Health": "OK", "State": "Enabled"}
        for drive, state, why, percent in (
            ({"Status": fine}, "ok", "", None),
            ({"Status": {"Health": "Critical", "State": "Enabled"}}, "failed", "health Critical", None),
            ({"Status": {"Health": "Warning", "State": "Enabled"}}, "warn", "health Warning", None),
            ({"Status": {"Health": None, "State": "Enabled"}}, "unknown", "no word about its health", None),
            ({}, "unknown", "no word about its health", None),
            ({"Status": {"State": "Absent"}}, "empty", "", None),
            ({"Status": {"Health": "OK", "State": "StandbySpare"}}, "spare", "", None),
            ({"Status": {"Health": "OK", "State": "StandbyOffline"}}, "ok", "", None),
            ({"Status": {"Health": "OK", "State": "Quiesced"}}, "unknown", "state Quiesced", None),
            ({"Status": fine, "FailurePredicted": True}, "warn", "predicted failure", None),
            ({"Status": fine, "MediaType": "HDD", "PredictedMediaLifeLeftPercent": 0}, "ok", "", None),
            ({"Status": fine, "HotspareType": "Dedicated"}, "spare", "", None),
            ({"Status": fine, "StatusIndicator": "InAFailedArray"}, "ok", "", None),
            ({"Status": fine, "StatusIndicator": "Fail"}, "failed", "light Fail", None),
            ({"Status": fine, "StatusIndicator": "PredictiveFailureAnalysis"}, "warn", "light PredictiveFailureAnalysis", None),
            ({"Status": fine, "StatusIndicator": "Rebuild"}, "rebuild", "", None),
            ({"Status": fine, "Operations": [{"OperationName": "Rebuild", "PercentageComplete": 12}]}, "rebuild", "", 12),
            ({"Status": fine, "Operations": [{"OperationName": "Patrol read", "PercentageComplete": 12}]}, "ok", "", None),
            ({"Status": fine, "Oem": {"Dell": {"DellPhysicalDisk": {"RaidStatus": "Rebuilding", "OperationName": "Rebuild", "OperationPercentCompletePercent": 0}}}}, "rebuild", "", 0),
            ({"Status": fine, "Oem": {"Dell": {"DellPhysicalDisk": {"RaidStatus": "Non-RAID"}}}}, "ok", "", None),
            ({"Status": fine, "Oem": {"Dell": {"DellPhysicalDisk": {"RaidStatus": "Foreign"}}}}, "warn", "RAID status Foreign", None),
            ({"Status": fine, "Oem": {"Dell": {"DellPhysicalDisk": {"RaidStatus": "Missing"}}}}, "failed", "RAID status Missing", None),
            ({"Status": fine, "Oem": {"Dell": {"DellPhysicalDisk": {"RaidStatus": "Dancing"}}}}, "unknown", "RAID status Dancing", None),
            ({"Status": fine, "Oem": {"Dell": {"DellPhysicalDisk": {"RaidStatus": "Unknown", "PredictiveFailureState": "SmartAlertPresent"}}}}, "warn", "predicted failure", None),
            ({"Status": fine, "Oem": {"Hpe": {"DriveStatus": {"Health": "Critical", "State": "Enabled"}}}}, "failed", "health Critical", None),
            ({"Status": fine, "DiskDriveStatusReasons": ["None"]}, "ok", "", None),
            ({"Status": {"Health": "Warning", "State": "Enabled"}, "DiskDriveStatusReasons": ["PredictiveFail"]}, "warn", "health Warning, predictive fail", None),
            ({"Status": {"Health": "Warning", "State": "Enabled"}, "DiskDriveStatusReasons": ["Rebuilding"]}, "rebuild", "health Warning", None),
            ({"Status": fine, "Oem": {"Lenovo": {"DriveStatus": "Unconfigured good"}}}, "ok", "", None),
            ({"Status": fine, "Oem": {"Lenovo": {"DriveStatus": "Failed"}}}, "failed", "status Failed", None),
            ({"Status": {"Health": "Warning", "State": "Enabled"}, "Oem": {"Lenovo": {"DriveStatus": "Unconfigured bad"}}}, "failed", "health Warning, status Unconfigured bad", None),
        ):
            self.assertEqual(disks.state_in_a_bmc(drive), (state, why, percent), drive)

    def test_no_word_is_passed_over(self):
        """A good one beside it does not outdo a bad one, and neither one that nobody knows."""
        fine, bad = {"Health": "OK", "State": "Enabled"}, {"Health": "Critical", "State": "Enabled"}

        def lenovo(word, **status):
            return {"Status": {**fine, **status}, "Oem": {"Lenovo": {"DriveStatus": word}}}

        def hpe(status, **own):
            return {"Status": status, "Oem": {"Hpe": own}}

        for drive, state, why in (
            (hpe(bad, DriveStatus=fine), "failed", "health Critical"),
            (hpe(bad, DriveStatus={"State": "Enabled"}), "failed", "health Critical"),
            (hpe(fine, DriveStatus={"Health": "OK", "State": "Degraded"}), "warn", "state Degraded"),
            (hpe({"Health": "Warning", "State": "Enabled"}, DriveStatus=fine), "warn", "health Warning"),
            # When it is only hot, the health of everything about it is bad and its own is not.
            (hpe(bad, DriveStatus=fine, TemperatureStatus={"Health": "Critical"}), "warn", "too hot"),
            (hpe(bad, DriveStatus=bad, TemperatureStatus={"Health": "Critical"}), "failed", "health Critical, too hot"),
            (hpe(bad, TemperatureStatus={"Health": "Critical"}), "failed", "health Critical, too hot"),
            (hpe(fine, FaultLED="Lit"), "warn", "fault light"),
            (hpe(fine, FaultLED="Off"), "ok", ""),
            (hpe(fine, HealthUpdated="Boot"), "unknown", "its health is only read when the server starts"),
            (hpe(bad, HealthUpdated="Boot"), "failed", "health Critical"),
            (hpe(fine, HealthUpdated="Periodic"), "ok", ""),
            ({"Status": fine, "DiskDriveStatusReasons": ["SomethingNew"]}, "unknown", "something new"),
            ({"Status": fine, "DiskDriveStatusReasons": ["SomethingNew", "Failed"]}, "failed", "failed"),
            ({"Status": fine, "DiskDriveStatusReasons": ["EraseInProgress"]}, "ok", ""),
            (lenovo("Dancing"), "unknown", "status Dancing"),
            (lenovo("Dancing", Health="Warning"), "warn", "health Warning"),
            (lenovo("Online"), "ok", ""), (lenovo("JBOD"), "ok", ""), (lenovo(None), "ok", ""), (lenovo("Unknown"), "ok", ""),
            (lenovo("Global Hot Spare"), "spare", ""), (lenovo("Hot Spare"), "spare", ""), (lenovo("Rebuilding"), "rebuild", ""),
            (lenovo("Predicted Failure"), "warn", "status Predicted Failure"), (lenovo("Missing"), "failed", "status Missing"),
            ({"Status": fine, "StatusIndicator": "Blinking"}, "unknown", "light Blinking"),
            ({"Status": {"State": "Absent"}, "SerialNumber": "LEDUMMY001", "Oem": {"Lenovo": {"DriveStatus": "Missing"}}}, "failed", "state Absent, status Missing"),
            ({"Status": {"State": "Absent"}, "Oem": {"Lenovo": {"DriveStatus": "Missing"}}}, "empty", ""),
        ):
            self.assertEqual(disks.state_in_a_bmc(drive)[:2], (state, why), drive)

    def test_where_a_disk_sits(self):
        for drive, where in (
            ({"Id": "Disk.Bay.5:Enclosure.External.0-1:RAID.Slot.1-1"}, ("Enclosure.External.0-1:RAID.Slot.1-1", False, 5)),
            ({"Id": "Disk.Bay.0:Enclosure.Internal.0-1:RAID.Integrated.1-1", "Oem": {"Dell": {"DellPhysicalDisk": {"Slot": 0}}}}, ("Enclosure.Internal.0-1", True, 0)),
            ({"Id": "Disk.Direct.1-1:BOSS.Slot.6-1"}, ("BOSS.Slot.6-1", True, 1)),
            ({"Location": "1I:1:4"}, ("box 1", True, 4)),
            ({"Location": "2E:1:12"}, ("C1:2E:1", False, 12)),
            ({"PhysicalLocation": {"PartLocation": {"ServiceLabel": "Slot=0:Port=1I:Box=1:Bay=4"}}}, ("box 1", True, 4)),
            ({"PhysicalLocation": {"PartLocation": {"ServiceLabel": "Drive 12"}}}, ("", True, 12)),
            ({"PhysicalLocation": {"PartLocation": {"LocationType": "Bay", "LocationOrdinalValue": 0}}, "Name": "Drive 7"}, ("", True, 0)),
            ({"PhysicalLocation": {"PartLocation": {"LocationType": "Bay", "LocationOrdinalValue": 65535}}, "Name": "Drive 7"}, ("", True, 7)),
            ({"PhysicalLocation": {"PartLocation": {"LocationType": "Bay", "LocationOrdinalValue": -1}}}, ("", True, None)),
            ({"Name": "Disk.Bay.3", "Links": {"Chassis": at("/redfish/v1/Chassis/HA-RAID.0.StorageEnclosure.0")}}, ("HA-RAID.0.StorageEnclosure.0 C1", True, 3)),
            ({"Name": "Disk.Bay.3", "Links": {"Chassis": at("/redfish/v1/Chassis/C1.0.StorageEnclosure.0")}}, ("C1.0.StorageEnclosure.0", True, 3)),
            ({"Name": "Disk.Bay.3", "Links": {"Chassis": at("/redfish/v1/Chassis/C10.StorageEnclosure.0")}}, ("C10.StorageEnclosure.0 C1", True, 3)),
            ({**at("/redfish/v1/Chassis/C1.StorageEnclosure.1/Drives/Disk.Bay.3"), "Name": "Disk.Bay.3", "Links": {"Chassis": at("/redfish/v1/Chassis/1")}}, ("C1.StorageEnclosure.1", True, 3)),
            ({**at("/redfish/v1/Systems/1/Storage/C1/Drives/3"), "Name": "Disk.Bay.3", "Links": {"Chassis": at("/redfish/v1/Chassis/1")}}, ("1 C1", True, 3)),
            ({"PhysicalLocation": {"PartLocation": {"ServiceLabel": "Slot=7:Bay=1"}}}, ("", True, 1)),
            ({"Name": "Physical Disk 0:1:5"}, ("", True, 5)),
            ({"Name": "Secondary Storage Device"}, ("", True, None)),
        ):
            self.assertEqual(disks.place_of(drive, "C1"), where, drive)

    def test_two_entries_about_one_disk(self):
        """Whoever knows the bay says where it is, and the worse word counts, whichever of the two comes first."""
        here = disks.disk_of({"Id": "Disk.3", "SerialNumber": "LEDUMMY003", "Status": {"Health": "OK"}}, "C2")
        nowhere = disks.disk_of({"Id": "7A", "SerialNumber": "LEDUMMY003", "Status": {"Health": "Critical"}}, "C1")
        for both in ((here, nowhere), (nowhere, here)):
            one, = disks.each_once(both)
            self.assertEqual((one.slot, one.controller, one.bay["state"]), (3, "C2", "failed"))

    def test_a_disk_that_does_not_say_where_it_is(self):
        """It belongs to the others of its controller, when all of those are in one enclosure."""
        nowhere = disks.disk_of({"Id": "7A", "SerialNumber": "LEDUMMY003"}, "C1")
        for cages, place in ((("one",), ("one", False)), (("one", "two"), ("C1", True)), ((), ("C1", True))):
            others = [nowhere._replace(cage=cage, inside=False, slot=1) for cage in cages]
            self.assertEqual(disks.beside_the_others([nowhere, *others])[0][:2], place)

    def test_several_answers_in_one_text(self):
        for text, answer in (
            ("", {}), ("<html>{}</html>", {}), ("[1, 2]", {}), ('{"a": 1}', {"a": 1}), ('{"error": 1}', {"error": 1}),
            ('{"error": {"a": "}"}}\n{"a": 1}', {"a": 1}), ('{"a": 1} {broken', {"a": 1}), ('{"a": ' * 100000, {}),
        ):
            self.assertEqual(disks.answer_in(text), answer, text[:40])


# ---------------------------------------------------------------------------
# What the servers say themselves
# ---------------------------------------------------------------------------


JBOD = "0x500a098012345678"


def row(kind, value=1.0, server="oss01", **labels):
    return {"metric": {"__name__": kind, "server": server, "instance": "10.0.0.41:9100", "job": "node", **labels}, "value": float(value)}


def disk_row(slot, box=JBOD, server="oss01", state="ok", group="tank / raidz2-0", **labels):
    about = {"device": f"sd{chr(97 + slot % 26)}", "model": "ST16000NM001G", "serial": f"ZZDUMMY{slot:03}", "bytes": "16000900661248", "why": "", **labels}
    return row("d_aquila_disk", server=server, box=box, slot=str(slot), bay=f"SLOT {slot:02}", state=state, group=group, **about)


def a_gap(slot, **labels):
    return disk_row(slot, state="empty", group="", device="", model="", serial="", bytes="", **labels)


def a_shelf(server="oss01", box=JBOD, vendor="DELL", model="ME484", bays=84, inside="0", whole="1", read=NOW - 20):
    return [row("d_aquila_disk_box", server=server, box=box, vendor=vendor, model=model, bays=str(bays), inside=inside, whole=whole), row("d_aquila_disks_read_seconds", read, server)]


def of_servers(*series, now=NOW, zone=UTC):
    return disks.of_servers(series, now, zone)


class Servers(unittest.TestCase):
    def test_a_shelf(self):
        box, = of_servers(
            *a_shelf(), *(disk_row(slot) for slot in range(84) if slot not in {22, 60}), a_gap(60),
            disk_row(22, state="rebuild", why="resilvering"), row("d_aquila_disk_rebuilt_percent", 45, box=JBOD, slot="22"), row("d_aquila_disk_celsius", 31, box=JBOD, slot="21"),
        )
        self.assertEqual({name: value for name, value in box.items() if name not in {"slots", "shape"} and name[0] != "_"}, {
            "id": JBOD, "host": "oss01", "inside": False, "name": "", "vendor": "DELL", "model": "ME484", "units": 5, "units_from": "model", "source": "server", "looked": NOW - 20,
        })
        self.assertEqual(picture(box), "o" * 22 + "r" + "o" * 37 + "." + "o" * 23)
        self.assertEqual(bay(box, 21), {
            "slot": 21, "state": "ok", "size": 16000900661248, "model": "ST16000NM001G", "serial": "ZZDUMMY021", "heat": 31.0, "why": "", "percent": None, "device": "sdv", "group": "tank / raidz2-0",
        })
        self.assertEqual((said(bay(box, 22)), bay(box, 22)["percent"], bay(box, 60)["size"]), (("rebuild", "resilvering"), 45, None))

    def test_a_bay_that_is_not_mentioned(self):
        for whole, name, state in (("1", JBOD, "."), ("0", JBOD, "?"), ("0", "raid0-32", ".")):
            box, = of_servers(*a_shelf(box=name, bays=8, whole=whole), *(disk_row(slot, name) for slot in range(8) if slot != 3))
            self.assertEqual(picture(box), f"ooo{state}oooo")

    def test_every_number_is_there(self):
        """The page draws the bays by their place in the list, so a number that is left out would move all that come after it."""
        for name, bays, slots, first, seen in (
            (JBOD, 20, (*range(10), *range(20, 30)), 0, "o" * 10 + "?" * 10 + "o" * 10), ("raid0-32", 5, (0, 1, 2, 3, 12), 0, "oooo" + "." * 8 + "o"), (JBOD, 0, (3, 5), 1, "??o?o"),
        ):
            box, = of_servers(*a_shelf(box=name, bays=bays, whole="0"), *(disk_row(slot, name) for slot in slots))
            self.assertEqual((picture(box), [one["slot"] for one in box["slots"]]), (seen, list(range(first, first + len(seen)))))
            self.assertGreaterEqual(sum(map(sum, box["shape"]["groups"])), len(seen))

    def test_numbers_that_go_on_where_another_box_ends(self):
        for bays, slots, first in ((8, range(8, 16), 8), (8, (9, 12), 9), (24, range(25, 49), 25), (24, (30, 48), 25), (12, (11, 12), 1), (12, (5, 13), 5)):
            box, = of_servers(*a_shelf(model="Box", vendor="ACME", bays=bays), *map(disk_row, slots))
            self.assertEqual((box["slots"][0]["slot"], len(box["slots"]), [one["slot"] for one in box["slots"] if one["state"] == "ok"]), (first, bays, list(slots)), (bays, slots))

    def test_numbers_from_one(self):
        for vendor, bays, slots, first in (
            ("ACME", 12, range(1, 13), 1), ("ACME", 12, range(12), 0), ("ACME", 12, (3, 5), 0), ("HPE", 12, (3, 5), 1), ("ACME", 12, (3, 12), 1), ("VikingES", 102, range(1, 103), 1),
        ):
            box, = of_servers(*a_shelf(vendor=vendor, model="Box", bays=bays), *map(disk_row, slots))
            self.assertEqual((box["slots"][0]["slot"], len(box["slots"])), (first, bays), (vendor, slots))

    def test_a_shelf_with_102_bays(self):
        """Its rows are not all the same."""
        box, = of_servers(*a_shelf(vendor="HGST", model="H4102-J", bays=102), *map(disk_row, range(102)))
        self.assertEqual((picture(box), box["units"], box["shape"]["groups"]), ("o" * 102, 4, [[14, 14, 14, 12, 12, 12, 12, 12]]))

    def test_old_news(self):
        series = [*a_shelf(bays=2, read=NOW - 301), disk_row(0, state="failed", why="faulted"), disk_row(1)]
        box, = of_servers(*series)
        self.assertEqual([(said(one), one["serial"]) for one in box["slots"]], [(("unknown", "no news since 23:54"), "ZZDUMMY000"), (("unknown", "no news since 23:54"), "ZZDUMMY001")])
        self.assertEqual(of_servers(*series, zone=SEOUL)[0]["slots"][0]["why"], "no news since 08:54")
        self.assertEqual(picture(of_servers(*series, now=NOW - 1)[0]), "Fo")
        self.assertEqual(said(of_servers(disk_row(0))[0]["slots"][0]), ("unknown", "no news"))

    def test_disks_that_fell_together(self):
        """Each of them is unknown, but that they fell is known. When their server is silent, nobody knows even that."""
        gone, taken = "gone since 2026-12-24 00:00, at the same time as 3 others", "taken out, at the same time as 3 others"
        series = [*a_shelf(bays=4), disk_row(0, state="unknown", why=gone), disk_row(1, state="unknown", why=taken), disk_row(2, state="unknown", why="the whole box is gone since 2026-12-24 00:00"), disk_row(3, state="unknown", why="zpool has not answered since 2026-12-24 00:00")]
        for now, marks in ((NOW, ["gone", "taken", "gone", None]), (NOW + 600, [None] * 4)):
            box, = disks.together(of_servers(*series, now=now), {}, UTC)
            self.assertEqual([one.get("lost") for one in box["slots"]], marks)

    def test_the_life_of_an_ssd(self):
        """From 90 % on it is a sign, whatever else is wrong with it. A disk that is broken stays broken, and nobody guesses where the number is missing."""
        series = [*a_shelf(bays=6), *(disk_row(slot) for slot in (0, 1, 2)), disk_row(3, state="warn", why="3 media errors"), disk_row(4, state="failed", why="faulted"), disk_row(5),
                  *(row("d_aquila_disk_worn_percent", used, box=JBOD, slot=str(slot)) for slot, used in ((0, 89), (1, 104), (3, 90), (4, 99))), row("d_aquila_disk_worn_unknown", box=JBOD, slot="2")]
        box, = disks.together(of_servers(*series), {}, UTC)
        self.assertEqual([(bay["state"], bay["why"], bay.get("ssd", False), bay.get("worn"), bay.get("nearly_worn")) for bay in box["slots"]], [
            ("ok", "", True, 89, None), ("warn", "104% of its life is used", True, 104, "alone"), ("ok", "", True, None, None), ("warn", "3 media errors, 90% of its life is used", True, 90, "too"),
            ("failed", "faulted", True, 99, "said"), ("ok", "", False, None, None)])
        # Of a silent server the number stays true, and that is no word about the disk.
        box, = disks.together(of_servers(*series, now=NOW + 3600), {}, UTC)
        self.assertEqual((box["slots"][1]["state"], box["slots"][1]["worn"], box["slots"][1].get("nearly_worn")), ("unknown", 104, None))
        self.assertNotIn("before that", box["slots"][1]["why"])
        # The rebuild goes on, and an array that calls its SSD worn out has said it already.
        for state, why, wanted in (("rebuild", "", ("rebuild", "", "too")), ("spare", "", ("warn", "91% of its life is used", "alone")), ("warn", "the SSD is nearly worn out", ("warn", "the SSD is nearly worn out, 91% of its life is used", "said"))):
            bay = disks.if_nearly_worn(disks.make_bay(1, state, why, worn=91, ssd=True))
            self.assertEqual((bay["state"], bay["why"], bay["nearly_worn"]), wanted)

    def test_a_worn_ssd_does_not_speak_for_its_silent_server(self):
        """Only the server knows that its pool gave the disk up. That the board tells how worn it is ends nothing."""
        about = {"model": "SSD", "serial": "SN000000001"}
        mine = lambda now: of_servers(*a_shelf(box="inside", bays=2, inside="1"), disk_row(0, "inside", state="failed", why="too many errors", **about), now=now)  # noqa: E731
        for worn in (50, 95):
            board = disks.make_box("oss01/bmc/0", "bmc", NOW, [disks.make_bay(0, "ok", ssd=True, worn=worn, **about), disks.make_bay(1, "empty")], disks.shape_of("", "", 2), vendor="", model="", host="oss01", inside=True)
            memory = {}
            for now, state in ((NOW, "failed"), (NOW + 3600, "unknown")):
                box, = disks.together([*mine(now), {**board, "looked": now}], memory, UTC)
                bay = box["slots"][0]
                self.assertEqual((bay["state"], bay["worn"]), (state, worn))
                self.assertIn("too many errors", bay["why"])
                found = alerts.judge_bays([box], {}, {f"disk.failed:{box['id']}:0": True})
                self.assertFalse([one for one in found.good if one.endswith(":0")], (worn, state))

    def test_what_boards_and_arrays_say_of_the_life_of_an_ssd(self):
        """What is left, and 0 where they do not know it. A hard disk is full of such zeros."""
        fine = {"Status": {"Health": "OK", "State": "Enabled"}, "SerialNumber": "A1"}
        for drive, wanted in (({"MediaType": "SSD", "PredictedMediaLifeLeftPercent": 7}, ("ok", 93)), ({"MediaType": "SSD", "PredictedMediaLifeLeftPercent": 100}, ("ok", 0)), ({"MediaType": "SSD", "PredictedMediaLifeLeftPercent": 0}, ("ok", None)),
                              ({"MediaType": "SSD"}, ("ok", None)), ({"MediaType": "HDD", "PredictedMediaLifeLeftPercent": 0}, ("ok", None)), ({"MediaType": "HDD", "PredictedMediaLifeLeftPercent": 5}, ("ok", None))):
            bay = disks.disk_of({**fine, **drive}, "c").bay
            self.assertEqual((bay["state"], bay.get("worn"), bay.get("ssd", False)), (*wanted, drive["MediaType"] == "SSD"), drive)
        for left, kind, wanted in ((4, "SSD", ("ok", 96)), (255, "HDD", ("ok", None)), (255, "SSD", ("ok", None)), (0, "SSD", ("ok", None))):
            bay = disks.bay_of_an_array(0, {**DRIVE, "ssd-life-left-numeric": left, "architecture": kind}, {}, False)
            self.assertEqual((bay["state"], bay.get("worn")), wanted, (left, kind))

    def test_the_checks_of_pools(self):
        day = 86400
        def pool(name, server="oss01", watched=NOW - 90 * day, how="", **more):
            about = {"mended": 0, **more, "watched": watched}
            return [row(f"d_aquila_disk_pool_{what}", value, server, pool=name, **({"called": name.split(" ")[1]} if what == "watched" else {"how": how, "much": "4096"} if what == "mended" else {})) for what, value in about.items() if value is not None]

        well = {"checked": NOW - 9 * day, "damaged": 0}
        series = [*a_shelf(bays=1), *pool("zfs a", **well), *pool("zfs b", **{**well, "damaged": 2, "mended": NOW - day}, how="repaired"), *pool("zfs c", **{**well, "mended": NOW - 6 * day}, how="repaired"),
                  *pool("zfs d", **{**well, "mended": NOW - 8 * day}, how="repaired"), *pool("md md0", checked=NOW - 61 * day), *pool("md md1"), *pool("md md2", watched=NOW - day), *pool("md md3", checked=NOW - day, mended=NOW - day, how="differs"),
                  row("d_aquila_disk_pool", 1.0, pool="zfs", state="unknown"), row("d_aquila_disks_read_seconds", NOW - 900, "oss02"), *pool("zfs z", "oss02", **{**well, "damaged": 2}), row("d_aquila_disks_read_seconds", NOW, "oss03")]
        found = disks.checks_of(series, NOW)
        self.assertEqual({one["name"]: one["state"] for one in found["oss01"]["pools"]}, {
            "a": "ok", "b": "damaged", "c": "repaired", "d": "ok", "md0": "unchecked", "md1": "unchecked", "md2": "unknown", "md3": "differs"})
        # Its checks are over between two looks, so nobody knows when the last one was. What was seen not long ago still counts.
        brief = lambda **more: [{**one, "metric": {**one["metric"], "brief": "1"}} for one in pool("md md0", **more)]  # noqa: E731
        for days, wanted in ((61, (None, "unknown")), (5, (NOW - 5 * day, "ok"))):
            one, = disks.checks_of([*a_shelf(bays=1), *brief(checked=NOW - days * day)], NOW)["oss01"]["pools"]
            self.assertEqual((one["last"], one["state"]), wanted, days)
        self.assertEqual((found["oss01"]["fresh"], found["oss01"]["unsure"], found["oss03"]), (True, ["zfs"], {"fresh": True, "pools": [], "unsure": []}))
        old, = found["oss02"]["pools"]
        self.assertEqual((found["oss02"]["fresh"], old["damaged"], old["last"], old["state"]), (False, None, NOW - 9 * day, "unknown"), "it is silent, and only the day of the check stays true")

    def test_pools_that_miss_a_disk(self):
        """A server with an older program says nothing of them, and one that is silent is not the same as one that misses nothing."""
        pool = lambda name, state="short", called="", server="oss01": row("d_aquila_disk_pool", server=server, pool=name, called=called, missing="1", state=state)  # noqa: E731
        series = [
            *a_shelf(bays=1), disk_row(0), pool("md md0", called="md0 / raid1"), pool("zfs", "unknown"), pool("", "short"), *a_shelf("oss02.example.org"), pool("zfs tank", server="oss03"),
            row("d_aquila_disks_read_seconds", NOW - 301, "oss04"), pool("zfs tank", server="oss04")]
        self.assertEqual(disks.pools_of(series, NOW), {
            "oss01": [{"pool": "md md0", "name": "md0 / raid1", "short": True}, {"pool": "zfs", "name": "zfs", "short": False}], "oss02": [], "oss04": None})
        self.assertEqual(picture(of_servers(*series)[0]), "o")

    def test_cards_that_hide_their_disks(self):
        """A server with an older program does not say whether it has one, and one with a newer program does, also when it has none."""
        card = lambda name, tool="", why="no tool", server="oss01": row("d_aquila_disks_hidden_by", server=server, card="0000:3b:00.0", called=name, volumes="sda", tool=tool, why=why)  # noqa: E731
        series = [
            *a_shelf(bays=1), disk_row(0), row("d_aquila_disks_hidden", 2.0), card("PERC H755 Front", "perccli", "missing"), card("Dell BOSS-N1"),
            *a_shelf("oss02"), row("d_aquila_disks_read_seconds", NOW - 99999, "oss03"), row("d_aquila_disks_hidden", 0.0, "oss03.example.org"), card("", server="oss04")]
        self.assertEqual(disks.hidden_of(series), {
            "oss01": [{"card": "PERC H755 Front", "tool": "perccli", "why": "missing"}, {"card": "Dell BOSS-N1", "tool": "", "why": "no tool"}], "oss03": [], "oss04": [{"card": "RAID", "tool": "", "why": "no tool"}]})
        self.assertEqual(picture(of_servers(*series)[0]), "o")
        # Prometheus asks one server at two addresses. It has not two cards for that, and the board that knows the disks of this one knows all of them.
        twice = disks.hidden_of([{**one, "metric": {**one["metric"], "instance": address}} for address in ("10.0.0.1:9100", "oss01:9100") for one in (row("d_aquila_disks_hidden", 1.0), card("PERC H755 Front"))])
        self.assertEqual(twice, {"oss01": [{"card": "PERC H755 Front", "tool": "", "why": "no tool"}]})
        self.assertEqual(disks.still_hidden(twice["oss01"], ["RAID.SL.3-1 PERC H755 Front"]), [])
        # Two cards of one kind are two.
        pair = [row("d_aquila_disks_hidden_by", card=address, called="MR416i-o Gen11", tool="", why="no tool") for address in ("0000:3b:00.0", "0000:5e:00.0")]
        self.assertEqual(len(disks.hidden_of(pair)["oss01"]), 2)

    def test_the_board_knows_what_the_server_does_not_see(self):
        box = lambda host, *serials: disks.make_box(f"{host}/x", "bmc", NOW, [disks.make_bay(slot, "ok", model="M", serial=serial) for slot, serial in enumerate(serials)], disks.shape_of("", "", len(serials)), vendor="", model="", host=host)  # noqa: E731
        for board, own, told in (
            (["ZL2T0001"], [], True), (["ZL2T0001"], ["ZL2T0001"], False), (["ZL2T0001"], ["ZL2T0001000098765432"], False), (["ZL2T0001", "ZL2T0002"], ["ZL2T0001"], True),
            ([""], ["ZL2T0001"], False), ([""], [], True),
        ):
            with self.subTest(board=board, own=own):
                servers = [box("oss01", *own)] if own else []
                self.assertEqual(disks.told_by_boards(disks.known_to_boards([box("oss01", *board)], {}, {}), [*servers, box("oss02", "ZL2T0009")]), {"oss01": {""}} if told else {})
        empty = disks.make_box("oss01/x", "bmc", NOW, [disks.make_bay(0, "empty")], disks.shape_of("", "", 1), vendor="", model="", host="oss01")
        self.assertEqual(disks.told_by_boards(disks.known_to_boards([empty], {}, {}), []), {})
        # What is old does not count, but a board that says that its server is off speaks now.
        full = box("oss01", "ZL2T0001")
        self.assertEqual([len([*disks.known_to_boards([one], {}, {})]) for one in (full, disks.outdated(full, NOW + 9999, UTC), disks.quiet(full, disks.SERVER_OFF))], [1, 0, 1])
        # The tool of its RAID controller fell silent or was removed, so the server only remembers this disk. What the board says about it is news.
        program = (Path(__file__).parent.parent / "scripts" / "disk-states.py").read_text(encoding="utf-8")
        self.assertIn(disks.SILENT_TOOL.partition(" has ")[2], program)
        self.assertIn(disks.NO_TOOL, program)
        for why, told in ((f"{disks.SILENT_TOOL} 2026-12-24 00:00 UTC", {"oss01": {""}}), (f"{disks.NO_TOOL}, and it did not answer or is not installed", {"oss01": {""}}), ("the system stopped it", {})):
            for read in (NOW, NOW - 9999):  # Somebody can switch off the server after that. Then its last word counts.
                own = of_servers(disk_row(0, "inside", state="unknown", why=why, serial="ZL2T0001"), row("d_aquila_disks_read_seconds", read))
                self.assertEqual(disks.told_by_boards(disks.known_to_boards([box("oss01", "ZL2T0001")], {}, {}), own), told, (why, read))
        # One server with two names: that of Slurm stands in the file with the boards.
        self.assertEqual(disks.told_by_boards(disks.known_to_boards([box("gpu01", "ZL2T0001", "ZL2T0002")], {}, {}), [box("dgxa", "ZL2T0001")], lambda name: {"dgxa": "gpu01"}.get(name, name)), {"gpu01": {""}})
        self.assertEqual(disks.told_by_boards(disks.known_to_boards([box("gpu01", "ZL2T0001")], {}, {}), [box("dgxa", "ZL2T0001")], lambda name: {"dgxa": "gpu01"}.get(name, name)), {})

    def test_the_same_number_at_two_servers(self):
        """A shelf has one name wherever it is seen. What is inside a server is a matter of its own."""
        nothing = "0x0000000000000000"
        for name, inside, ids in (
            (JBOD, "0", [JBOD] * 2), (JBOD.upper().replace("0X", "0x"), "0", [JBOD] * 2), (JBOD, "1", [f"oss01/{JBOD}", f"oss02/{JBOD}"]),
            (nothing, "0", [f"oss01/{nothing}", f"oss02/{nothing}"]), ("raid0-32", "1", ["oss01/raid0-32", "oss02/raid0-32"]),
        ):
            found = of_servers(*(line for server in ("oss01", "oss02") for line in (*a_shelf(server, name, bays=1, inside=inside), disk_row(0, name, server))))
            self.assertEqual([(box["id"], box["host"], box["inside"]) for box in found], [(ids[0], "oss01", inside == "1"), (ids[1], "oss02", inside == "1")])

    def test_a_server_has_one_name(self):
        """The file with the boards and Prometheus may call it by its full name."""
        for name, host in (("oss01.example.org", "oss01"), ("oss01", "oss01"), ("10.0.0.41", "10.0.0.41")):
            box, = of_servers(*a_shelf(name, "raid0-32", bays=1, inside="1"), disk_row(0, "raid0-32", name))
            self.assertEqual((box["host"], box["id"], picture(box)), (host, f"{host}/raid0-32", "o"))
            box = disks.Boards._box(name, {}, "", True, [disks.disk_of(of_lenovo(0), "")], {}, NOW)
            self.assertEqual((box["host"], box["id"]), (host, f"{host}/bmc/disks"))

    def test_plain_disks_without_a_box(self):
        box, = of_servers(row("d_aquila_disks_read_seconds", NOW), disk_row(0, "inside", group=""), disk_row(1, "inside", group=""))
        self.assertEqual((box["id"], box["inside"], picture(box)), ("oss01/inside", True, "oo"))

    def test_nobody_looks_for_a_bay_that_has_no_number(self):
        """Disks that hang on the mainboard have made up numbers. They are found by their own names."""
        rows = [row("d_aquila_disks_read_seconds", NOW), disk_row(0, "inside", group="", device="nvme0n1"), disk_row(1, "inside", group="", device="", serial="XIDUMMY9")]
        box, = disks.together(of_servers(*rows), {}, UTC)
        self.assertEqual([(disks.name_of(one), one["called"]) for one in box["slots"]], [("nvme0n1", "nvme0n1"), ("XIDUMMY9", "XIDUMMY9")])
        box, = disks.together(of_servers(*a_shelf(bays=4), disk_row(0)), {}, UTC)
        self.assertEqual([(disks.name_of(one), one.get("called")) for one in box["slots"]], [("0", None), ("1", None), ("2", None), ("3", None)])

    def test_one_serial_number_in_two_lengths(self):
        for one, other, same in (
            ("ZLDUMMY1", "ZLDUMMY10000C1234567", True), ("ZLDUMMY10000C1234567", "ZLDUMMY1", True), ("ZLDUMMY1", "ZLDUMMY1", True), ("ZLDUMMY1", "ZLDUMMY2", False),
            ("S1", "S1", True), ("S1", "S12", False), ("", "", False), ("", "ZLDUMMY1", False),
        ):
            self.assertEqual(disks.one_serial(one, other), same, (one, other))
        for serial in ("", "0", "000000", "XXXXXXXX", "n/a", "NA", "None", "unknown", "redacted", " Not Available "):
            self.assertEqual(disks.serial_of({"serial": serial}), "", serial)
        self.assertEqual(disks.serial_of({"serial": " zldummy1 "}), "ZLDUMMY1")

    def test_strange_series(self):
        nowhere = [disk_row(2), disk_row(-1), disk_row(100000)]
        nowhere[0]["metric"]["slot"] = "?"
        for twice in ([disk_row(1), disk_row(1, state="failed", why="seen twice")], [disk_row(1, state="failed", why="seen twice"), disk_row(1)]):
            box, = of_servers(*a_shelf(bays=3), disk_row(0, state="dancing"), *twice, *nowhere, row("d_aquila_disk_celsius", float("nan"), box=JBOD, slot="1"), row("up"))
            self.assertEqual([said(one) for one in box["slots"]], [("unknown", 'says "dancing"'), ("failed", "seen twice"), ("empty", "")])
            self.assertIsNone(bay(box, 1)["heat"])
        self.assertEqual(of_servers(), [])


# ---------------------------------------------------------------------------
# All of it together
# ---------------------------------------------------------------------------


class Together(unittest.TestCase):
    def setUp(self):
        self.memory, self.now = {}, NOW

    def together(self, *boxes, later=0):
        """The memory is a file between two calls."""
        self.now += later
        boxes = [{**box, "looked": self.now} for box in boxes]
        before = copy.deepcopy(boxes)
        found = disks.together(boxes, self.memory, UTC)
        self.assertEqual(boxes, before)
        self.memory = json.loads(json.dumps(self.memory))
        self.assertEqual(json.loads(json.dumps(found)), found)
        self.assertEqual(len({box["id"] for box in found}), len(found))
        for box in found:
            self.assertFalse([name for name in box if name.startswith("_")])
            self.assertEqual({tuple(sorted(one.keys() - {"called", "ssd", "worn", "nearly_worn"})) for one in box["slots"]}, {tuple(sorted(disks.make_bay(0, "ok")))})
            numbers = [one["slot"] for one in box["slots"]]
            self.assertEqual(numbers, sorted(set(numbers)) if box["id"].endswith("/inside") else list(range(numbers[0], numbers[0] + len(numbers))))
            self.assertGreaterEqual(sum(map(sum, box["shape"]["groups"])), len(box["slots"]))
        return found


def an_array(slots=range(28), **changes):
    return boxes_of([drive(slot, **changes.get(f"disk{slot}", {})) for slot in slots], places(84, slots))[0]


class ADiskThatVanished(Together):
    def test_it_is_a_broken_one(self):
        self.together(an_array())
        box, = self.together(an_array([slot for slot in range(28) if slot != 7]), later=14 * HOUR + 31 * 60)
        self.assertEqual(picture(box), "ooooooo" + "F" + "o" * 20 + "." * 56)
        self.assertEqual((said(bay(box, 7)), bay(box, 7)["serial"], bay(box, 7)["size"]), (("failed", "gone since 2026-12-24 14:31"), "S0DUMMY0X000007", 7681501126656))
        self.assertEqual(said(bay(self.together(an_array([slot for slot in range(28) if slot != 7]), later=6 * DAY)[0], 7)), ("failed", "gone since 2026-12-24 14:31"))
        # A spare disk may take weeks to arrive. That time passes mends nothing.
        self.assertEqual(said(bay(self.together(an_array([slot for slot in range(28) if slot != 7]), later=30 * DAY)[0], 7)), ("failed", "gone since 2026-12-24 14:31"))

    def test_somebody_said_that_the_bay_stays_empty(self):
        self.together(an_array())
        less = an_array([slot for slot in range(28) if slot != 7])
        self.together(less, later=600)
        self.memory["disks"]["me5-1/0"]["disks"]["7"]["left_empty"] = True
        self.assertEqual(said(bay(self.together(less, later=60)[0], 7)), ("empty", ""))
        self.assertNotIn("7", self.memory["disks"]["me5-1/0"]["disks"])

    def test_the_bay_gets_another_one(self):
        self.together(an_array())
        self.together(an_array([slot for slot in range(28) if slot != 7]), later=60)
        box, = self.together(an_array(disk7={"serial-number": "S0DUMMY9X000007"}), later=60)
        self.assertEqual((said(bay(box, 7)), bay(box, 7)["serial"]), (("ok", ""), "S0DUMMY9X000007"))
        box, = self.together(an_array([slot for slot in range(28) if slot != 7]), later=60)
        self.assertEqual((said(bay(box, 7)), bay(box, 7)["serial"]), (("failed", "gone since 2026-12-24 00:03"), "S0DUMMY9X000007"))

    def test_it_sits_somewhere_else_now(self):
        self.together(an_array([0, 1, 2]))
        box, = self.together(an_array([0, 1, 40], disk40={"serial-number": drive(2)["serial-number"]}), later=60)
        self.assertEqual(picture(box), "oo" + "." * 38 + "o" + "." * 43)

    def test_it_sits_somewhere_else_and_nobody_knows_how_it_is(self):
        self.together(self.bmc(range(4)))
        board = self.bmc([0, 1, 2, 9])
        board["slots"][9].update(state="unknown", why="its health is only read when the server starts", serial="XIDUMMY003")
        self.assertEqual(picture(self.together(board, later=300)[0]), "ooo......?" + "." * 14)

    def test_a_source_that_is_silent_loses_nothing(self):
        self.together(an_array())
        box, = self.together(disks.quiet(an_array(), "no news since 00:00"), later=HOUR)
        self.assertEqual((picture(box)[:28], bay(box, 7)["serial"]), ("?" * 28, "S0DUMMY0X000007"))
        box, = self.together(an_array([slot for slot in range(28) if slot != 7]), later=60)
        self.assertEqual(said(bay(box, 7)), ("failed", "gone since 2026-12-24 01:01"))

    def test_most_of_them_at_once(self):
        """A server that starts lists its disks only after a while."""
        self.together(self.bmc(range(4)))
        for later, state, why in ((300, "?", "not listed since 2026-12-24 00:05"), (1700, "?", "not listed since 2026-12-24 00:05"), (100, "F", "gone since 2026-12-24 00:05")):
            box, = self.together(self.bmc([]), later=later)
            self.assertEqual((picture(box)[:5], bay(box, 0)["why"], bay(box, 0)["serial"]), (f"{state * 4}.", why, "XIDUMMY000"))
        box, = self.together(self.bmc(range(4)), later=60)
        self.assertEqual(picture(box)[:5], "oooo.")

    def test_the_clock_of_a_server_is_wrong(self):
        """It is ahead by months. Nobody forgets the disks of the others because of that."""
        self.together(an_array())
        less, ahead = an_array([slot for slot in range(28) if slot != 7]), OneShelf().seen("oss01")
        for _ in range(2):
            found = disks.together([{**less, "looked": NOW + 60}, {**ahead, "looked": NOW + 100 * DAY}], self.memory, UTC)
            self.assertEqual([said(bay(box, 7)) for box in found if box["id"] == "me5-1/0"], [("failed", "gone since 2026-12-24 00:01")])

    def test_our_own_clock_was_wrong(self):
        """The BMC was silent and came back while the clock was ahead by days. By the right time that is still to come, so nobody waits for it."""
        for board, later in ((self.bmc(range(4)), 0), (disks.quiet(self.bmc(range(4)), "no news since 00:00"), HOUR), (self.bmc(range(4)), 9 * DAY)):
            self.together(board, later=later)
        self.assertEqual(picture(self.together(self.bmc(range(3)), later=-8 * DAY)[0])[:5], "oooF.")

    def test_the_second_disk_of_a_pair(self):
        self.together(self.bmc(range(2)))
        box, = self.together(self.bmc([0]), later=300)
        self.assertEqual((picture(box)[:3], bay(box, 1)["why"]), ("oF.", "gone since 2026-12-24 00:05"))

    def test_a_board_that_does_not_know_its_bays(self):
        """Then a bay that is not mentioned is unknown. One that had a disk is not."""
        def listed(*numbers):
            bays = disks.all_bays([disks.make_bay(number, "ok", model="X", serial=f"LEDUMMY{number:03}") for number in numbers], max(numbers), 1, "unknown")
            return disks.make_box("node07/bmc/1", "bmc", NOW, bays, disks.shape_of("Lenovo", "X", len(bays)), vendor="Lenovo", model="X", host="node07", inside=True)

        self.assertEqual(picture(self.together(listed(1, 2, 4, 5))[0]), "oo?oo")
        for slots, seen in (((1, 4, 5), "oF?oo"), ((1, 4), "oF?oF")):
            box, = self.together(listed(*slots), later=300)
            self.assertEqual(picture(box), seen)
        box, = self.together(disks.quiet(listed(1, 4), "no news since 00:10"), later=300)
        self.assertEqual((picture(box), said(bay(box, 1)), bay(box, 5)["serial"]), ("?????", ("unknown", "no news since 00:10"), "LEDUMMY005"))
        self.assertEqual(said(bay(box, 5)), ("unknown", "no news since 00:10, before that: gone since 2026-12-24 00:10"))
        box, = self.together(listed(1, 4), later=300)
        self.assertEqual((picture(box), bay(box, 5)["why"]), ("oF?oF", "gone since 2026-12-24 00:10"))

    def test_a_whole_shelf(self):
        front, shelf = self.bmc(range(2)), {**self.bmc(range(4), serial="XEDUMMY{:03}"), "id": f"oss01/bmc/{SHELF}:RAID.Slot.4-1", "inside": False}
        self.together(front, shelf)
        self.assertEqual([picture(box)[:5] for box in self.together(front, later=300)], ["oo...", "????."])
        self.assertEqual([picture(box)[:5] for box in self.together(front, later=1800)], ["oo...", "FFFF."])
        self.assertEqual([picture(box)[:5] for box in self.together(front, later=8 * DAY)], ["oo...", "FFFF."])
        for disk in self.memory["disks"][shelf["id"]]["disks"].values():
            disk["left_empty"] = True  # Somebody took it away for good, and said so.
        self.assertEqual([picture(box)[:5] for box in self.together(front, later=60)], ["oo..."])
        self.assertEqual(list(self.memory["disks"]), [front["id"]])

    @staticmethod
    def bmc(slots, server="oss01", serial="XIDUMMY{:03}"):
        """The front of a server, as its BMC sees it."""
        bays = [disks.make_bay(slot, "ok", model="TOSHIBA MG04ACA4", serial=serial.format(slot)) for slot in slots]
        bays, model = disks.all_bays(bays, 24, 0, "empty"), "PowerEdge R740xd"
        return disks.make_box(f"{server}/bmc/Enclosure.Internal.0-1", "bmc", NOW, bays, disks.shape_of("Dell", model, 24, 2), vendor="Dell", model=model, host=server, inside=True)


class OneShelf(Together):
    def seen(self, server, slots=range(4), name=JBOD, bays=4, **labels):
        box, = of_servers(*a_shelf(server, name, bays=bays, model="Box"), *(disk_row(slot, name, server, **labels) for slot in slots))
        return box

    def by_minutes(self, *boxes):
        """The shelf out of views that were not asked at the same time: (box, minutes)."""
        found, = disks.together([{**box, "looked": NOW + 60 * minutes} for box, minutes in boxes], self.memory, UTC)
        return found

    def test_two_servers_see_it(self):
        """The one with the pool is the owner, and only it knows how the disks do."""
        idle, owner = self.seen("oss01", group=""), self.seen("oss02")
        owner["slots"][2].update(state="failed", why="faulted")
        box, = self.together(idle, owner)
        self.assertEqual((box["id"], box["host"], picture(box)), (JBOD, "oss02", "ooFo"))
        self.assertEqual((said(bay(box, 2)), bay(box, 2)["group"]), (("failed", "faulted"), "tank / raidz2-0"))
        box, = self.together(self.seen("oss10", group=""), self.seen("oss9", group=""))
        self.assertEqual(box["host"], "oss9")

    def test_one_side_cannot_read_the_serial_numbers(self):
        """Then the number of the shelf and those of its bays have to do."""
        one, two = self.seen("oss01"), self.seen("oss02", serial="", group="")
        two["slots"][1].update(state="failed", why="does not answer")
        for views in ((one, two), (two, one)):
            box, = self.together(*views)
            self.assertEqual((box["id"], picture(box), bay(box, 1)["serial"]), (JBOD, "oFoo", "ZZDUMMY001"))

    def test_the_worst_word_counts(self):
        one, two = self.seen("oss01"), self.seen("oss02", group="")
        two["slots"][0].update(state="warn", why="12 read errors")
        one["slots"][1].update(state="spare")
        one["slots"][3] = disks.make_bay(3, "empty")
        box, = self.together(one, two)
        self.assertEqual((picture(box), said(bay(box, 0)), bay(box, 0)["group"]), ("wsoo", ("warn", "12 read errors"), "tank / raidz2-0"))

    def test_one_of_them_is_silent(self):
        one, two = self.seen("oss01"), self.seen("oss02", group="")
        box, = self.together(disks.quiet(one, "no news since 00:00"), two)
        self.assertEqual((picture(box), box["host"], bay(box, 0)["group"]), ("oooo", "oss01", "tank / raidz2-0"))
        box, = self.together(disks.quiet(one, "no news since 00:00"), disks.quiet(two, "no news since 00:01"))
        self.assertEqual((picture(box), bay(box, 0)["why"]), ("????", "no news since 00:00"))
        two["slots"][3] = disks.make_bay(3, "empty")
        self.assertEqual(picture(self.together(disks.quiet(one, "no news since 00:00"), two)[0]), "ooo.")

    def test_the_owner_falls_silent_after_a_disk_broke(self):
        """The other server sees no fault, because only the one with the pool knows it. That is no repair."""
        for state, why, before in (("failed", "faulted", "faulted"), ("failed", "", "failed"), ("warn", "12 read errors", "12 read errors"), ("rebuild", "", "rebuild")):
            owner, idle = self.seen("oss01"), self.seen("oss02", group="")
            owner["slots"][2].update(state=state, why=why)
            silent, spare = disks.quiet(owner, "no news since 00:00"), self.seen("oss02", group="", state="spare")
            for views, others in (((silent, idle), "o"), ((idle, silent), "o"), ((silent, spare), "s")):
                box, = self.together(*views)
                self.assertEqual((picture(box), said(bay(box, 2)), bay(box, 2)["serial"]), (f"{others * 2}?{others}", ("unknown", f"no news since 00:00, before that: {before}"), "ZZDUMMY002"))
            box, = self.together(disks.quiet(silent, "the server is off"), idle)
            self.assertEqual(said(bay(box, 2)), ("unknown", f"the server is off, before that: {before}"))
            idle["slots"][2].update(state="failed", why="does not answer")
            self.assertEqual(said(bay(self.together(silent, idle)[0], 2)), ("failed", "does not answer"))
            # The other one has taken over the pool, so now it is the one that knows.
            self.assertEqual([picture(self.together(silent, self.seen("oss02", state=well))[0]) for well in ("ok", "spare")], ["oooo", "ssss"])

    def test_the_owner_falls_silent_after_a_disk_died(self):
        """The other server sees an empty bay. So the disk has not come back, and that nobody misses it any more has nobody said."""
        for why in ("gone since 2026-12-24 00:00", "faulted"):
            owner, idle = self.seen("oss01"), self.seen("oss02", group="")
            owner["slots"][2].update(state="failed", why=why)
            idle["slots"][2] = disks.make_bay(2, "empty")
            self.assertEqual(said(bay(self.together(owner, idle)[0], 2)), ("failed", why))
            silent = disks.quiet(owner, "no news since 00:00")
            for views in ((silent, idle), (idle, silent), (silent, idle, self.of_the_bmc_without(2))):
                box, = self.together(*views, later=2 * DAY)
                self.assertEqual((picture(box), said(bay(box, 2)), bay(box, 2)["serial"]), ("oo?o", ("unknown", f"no news since 00:00, before that: {why}"), "ZZDUMMY002"))
            idle["slots"][2] = {**idle["slots"][3], "slot": 2, "serial": "ZZDUMMY999"}
            box, = self.together(silent, idle)
            self.assertEqual((picture(box), bay(box, 2)["serial"]), ("oooo", "ZZDUMMY999"))

    def test_the_board_falls_silent_after_a_disk_died(self):
        """It remembers nothing itself, this program does. The other server would say for a day what it misses, so then its word counts."""
        server = self.seen("oss01", [0, 1, 3], group="")
        self.together(self.of_the_bmc(), server)
        self.assertEqual(said(bay(self.together(self.of_the_bmc_without(2), server, later=300)[0], 2)), ("failed", "gone since 2026-12-24 00:05"))
        silent = disks.quiet(self.of_the_bmc_without(2), "no news since 00:05")
        for later, seen in ((300, "oo?o"), (DAY - 300, "oo?o"), (60, "oo.o")):
            box, = self.together(silent, server, later=later)
            self.assertEqual(picture(box), seen)
            if seen == "oo?o":
                self.assertEqual((bay(box, 2)["why"], bay(box, 2)["serial"]), ("no news since 00:05, before that: gone since 2026-12-24 00:05", "ZZDUMMY002"))

    def test_the_one_with_the_pool_does_not_know_better(self):
        """It is silent as well, or it does not know how the disk is. Then what the other one had said stays open, whatever the BMC says."""
        idle = self.seen("oss02", group="")
        idle["slots"][3].update(state="failed", why="does not answer")
        for owner in (disks.quiet(self.seen("oss01"), "no news"), self.seen("oss01", state="unknown", why='says "dancing"')):
            box, = self.together(owner, disks.quiet(idle, "no news"), self.of_the_bmc())
            self.assertEqual((picture(box), bay(box, 3)["why"]), ("ooo?", "no news, before that: does not answer"))

    def test_the_owner_is_silent_and_somebody_changed_the_disk(self):
        """One of the others was asked before that and one after it. The later one is right, but it has to have seen a disk."""
        silent, idle, board = disks.quiet(self.seen("oss01", state="rebuild"), "no news"), self.seen("oss02", group=""), self.of_the_bmc()
        board["slots"][1].update(serial="ZZDUMMY888")
        for asked, state, serial in ((5, "unknown", "ZZDUMMY001"), (15, "ok", "ZZDUMMY888")):
            box = self.by_minutes((silent, 0), (idle, 10), (board, asked))
            self.assertEqual((bay(box, 1)["state"], bay(box, 1)["serial"]), (state, serial))
        idle["slots"][1] = disks.make_bay(1, "empty")
        self.assertEqual(said(bay(self.by_minutes((silent, 0), (idle, 10), (board, 5)), 1)), ("ok", ""))

    def test_the_owner_is_silent_and_one_board_is_in_doubt(self):
        """It lists no disk at all at the moment, so it has not seen the old one either."""
        silent, one, two = disks.quiet(self.seen("oss01", state="failed", why="faulted"), "no news"), self.of_the_bmc(), {**self.of_the_bmc(), "id": f"oss02/bmc/{SHELF}:RAID.Slot.4-1", "host": "oss02"}
        self.by_minutes((silent, 0), (one, 0), (two, 0))
        two["slots"][1].update(serial="ZZDUMMY888")
        box = self.by_minutes((silent, 0), ({**one, "slots": [disks.make_bay(slot, "empty") for slot in range(4)]}, 10), (two, 5))
        self.assertEqual((picture(box), bay(box, 1)["serial"]), ("?o??", "ZZDUMMY888"))

    def test_the_owner_is_silent_and_the_next_disk_died_as_well(self):
        """That the other server sees an empty bay at 00:10 does not make the disk that the silent one remembers from 00:00 any younger."""
        silent, idle, board = disks.quiet(self.seen("oss01", state="failed", why="faulted"), "no news"), self.seen("oss02", group=""), self.of_the_bmc()
        board["slots"][1].update(serial="ZZDUMMY888")
        self.by_minutes((silent, 0), (idle, 0), (board, 3))
        idle["slots"][1] = disks.make_bay(1, "empty")
        box = self.by_minutes((silent, 0), (idle, 10), (self.of_the_bmc_without(1), 5))
        self.assertEqual((said(bay(box, 1)), bay(box, 1)["serial"]), (("failed", "gone since 2026-12-24 00:05"), "ZZDUMMY888"))

    def test_a_broken_disk_that_was_moved_while_the_owner_is_silent(self):
        """He remembers it in its old bay. The other server sees by now that it is not there, so what is said about it in the front is no news about the shelf."""
        owner, idle, front = self.seen("oss01"), self.seen("oss02", range(3), group=""), ADiskThatVanished.bmc([3], serial="ZZDUMMY{:03}")
        for box in (owner, front):
            box["slots"][3].update(state="failed", why="faulted")
        found = self.together(disks.quiet(owner, "no news since 00:00"), idle, front)
        self.assertEqual([(box["id"], picture(box)[:4]) for box in found], [(front["id"], "...F"), (JBOD, "ooo?")])
        self.assertEqual(bay(found[1], 3)["why"], "no news since 00:00, before that: faulted")

    def test_a_disk_that_turns_up_while_the_board_is_silent(self):
        """It was gone, and now it is in the front of the other server."""
        board, owner, idle = self.of_the_bmc_without(3), self.seen("oss02", range(3)), self.seen("oss01", range(3), group="")
        self.together(self.of_the_bmc(), self.seen("oss02"), self.seen("oss01", group=""))
        self.assertEqual([picture(box) for box in self.together(board, owner, idle, later=300)], ["oooF"])
        front, silent = ADiskThatVanished.bmc([3], "oss02", serial="ZZDUMMY{:03}"), disks.quiet(board, "no news since 00:05")
        self.assertEqual([picture(box)[:4] for box in self.together(silent, owner, idle, later=300)], ["ooo?"])
        self.assertEqual([(box["id"], picture(box)[:4]) for box in self.together(silent, owner, idle, front, later=300)], [(front["id"], "...o"), (JBOD, "ooo.")])

    def test_two_silent_ones_and_both_had_said_something(self):
        """The one with the pool knew best."""
        owner, idle, board = self.seen("oss01"), self.seen("oss02", group=""), self.of_the_bmc()
        owner["slots"][1].update(state="failed", why="faulted")
        board["slots"][1].update(state="warn", why="predicted failure")
        for views in ((owner, board), (owner, idle, board)):
            box, = self.together(*(box if box is idle else disks.quiet(box, "no news since 00:00") for box in views))
            self.assertEqual(said(bay(box, 1)), ("unknown", "no news since 00:00, before that: faulted"))

    def test_the_owner_is_silent_and_a_board_does_not_list_the_disk(self):
        """The other server sees it, so the bay is not empty and the disk is not gone. Only how it is remains open."""
        owner, idle, board = self.seen("oss01"), self.seen("oss02", group=""), self.of_the_bmc()
        owner["slots"][3].update(state="rebuild")
        self.together(owner, idle, board)
        for later in (300, 300, 8 * DAY):
            box, = self.together(disks.quiet(owner, "no news since 00:00"), idle, self.of_the_bmc_without(3), later=later)
            self.assertEqual((picture(box), said(bay(box, 3)), bay(box, 3)["serial"]), ("ooo?", ("unknown", "no news since 00:00, before that: rebuild"), "ZZDUMMY003"))

    def test_its_two_sides_have_names_of_their_own(self):
        one, two = self.seen("oss01", name="0x500a0980000000aa"), self.seen("oss02", name="0x500a0980000000bb", group="")
        self.assertEqual([box["id"] for box in self.together(two, one)], ["0x500a0980000000aa"])
        self.assertEqual([box["id"] for box in self.together(two)], ["0x500a0980000000aa"])  # Its place in the rack hangs on the name.
        other = self.seen("oss02", range(4, 8), "0x500a0980000000bb", 8)
        self.assertEqual({box["id"] for box in self.together(one, other)}, {"0x500a0980000000aa", "0x500a0980000000bb"})

    def test_the_name_stays(self):
        """Whoever comes to see it later or falls silent, whoever owns the pool, and whichever name comes first in the alphabet."""
        one, two = self.seen("oss02", name="0x500a0980000000bb"), self.seen("oss01", name="0x500a0980000000aa")
        for views in ((one,), (one, two), (two, one), (two,), (disks.quiet(one, "no news since 00:00"), two), (two, self.of_the_bmc()), (self.of_the_bmc(),), (one,)):
            self.assertEqual([box["id"] for box in self.together(*views, later=300)], ["0x500a0980000000bb"])

    def test_two_names_become_one(self):
        """One of the two servers can read the serial numbers only now. The older name stays."""
        old, new = "0x500a0980000000bb", "0x500a0980000000aa"
        one, two = self.seen("oss02", name=old), self.seen("oss01", name=new, group="")
        nameless = {**two, "slots": [{**one, "serial": ""} for one in two["slots"]]}
        for views, names in (((one,), {old}), ((one, nameless), {old, new}), ((one, two), {old}), ((two,), {old})):
            self.assertEqual({box["id"] for box in self.together(*views)}, names)

    def test_two_bmcs_at_one_shelf(self):
        """That neither of them lists a disk any more is no proof that somebody took it out."""
        one, two = self.of_the_bmc(), {**self.of_the_bmc(), "id": f"oss02/bmc/{SHELF}:RAID.Slot.4-1", "host": "oss02"}
        less = [{**box, "slots": [*box["slots"][:3], disks.make_bay(3, "empty")]} for box in (one, two)]
        self.assertEqual([(box["id"], picture(box)) for box in self.together(one, two)], [(one["id"], "oooo")])
        self.assertEqual([picture(box) for box in self.together(less[0], two, later=60)], ["oooo"])  # They are not asked at the same time.
        for later, seen in ((300, "oooF"), (2 * DAY, "oooF"), (4 * DAY, "oooF"), (2 * DAY, "oooF")):
            self.assertEqual([(box["id"], picture(box)) for box in self.together(*less, later=later)], [(one["id"], seen)])

    def test_two_shelves_with_the_same_number(self):
        """Not every maker gives each of them one of its own. Then none of them may hide the other."""
        one, two = self.seen("oss01"), self.seen("oss02", range(4, 8), bays=8)
        two["slots"][7].update(state="failed", why="faulted")
        found = self.together(one, two)
        self.assertEqual([(box["id"], picture(box)) for box in found], [(JBOD, "oooo"), (f"oss02/{JBOD}", "....oooF")])
        found = self.together(one, two, self.seen("oss03", range(4, 8), bays=8, group=""), self.seen("oss04", group=""))
        self.assertEqual([(box["id"], picture(box)) for box in found], [(JBOD, "oooo"), (f"oss02/{JBOD}", "....oooF")])
        # A third server cannot read the serial numbers. Nobody can say which of the two it sees, so it is not added to any of them.
        found = self.together(one, two, self.seen("oss05", serial="", state="failed", why="does not answer"))
        self.assertEqual([(box["id"], picture(box)) for box in found], [(JBOD, "oooo"), (f"oss02/{JBOD}", "....oooF"), (f"oss05/{JBOD}", "FFFF")])
        # Each of them keeps its name, also while the other one is not to be seen.
        self.assertEqual([(box["id"], picture(box)) for box in self.together(two)], [(f"oss02/{JBOD}", "....oooF")])
        self.assertEqual([(box["id"], picture(box)) for box in self.together(disks.quiet(one, "no news since 00:00"), two)], [(JBOD, "????"), (f"oss02/{JBOD}", "....oooF")])
        self.assertEqual([(box["id"], picture(box)) for box in self.together(one)], [(JBOD, "oooo")])

    def test_a_disk_that_was_moved_between_two_looks(self):
        one, two = self.seen("oss01", range(6), bays=8), self.seen("oss02", range(6), bays=8, group="")
        two["slots"][7], two["slots"][5] = {**two["slots"][5], "slot": 7}, disks.make_bay(5, "empty")
        two["slots"][0].update(state="failed", why="faulted")
        box, = self.together(one, two)
        self.assertEqual(picture(box), "Fooooo.o")

    def test_two_shelves_with_some_disks_in_common(self):
        """Somebody carried them from one to the other. That does not make them one."""
        for ours, theirs in ((range(8), range(7, 15)), (range(8), range(6, 14)), (range(2), range(1, 5))):
            self.memory = {}
            self.assertEqual(len(self.together(self.seen("oss01", ours, "0x500a0980000000aa", 16), self.seen("oss02", theirs, "0x500a0980000000bb", 16))), 2, theirs)

    def test_a_server_that_counts_the_other_way_round(self):
        """Then only the serial numbers tell which bay is which."""
        one, two = self.seen("oss01"), self.seen("oss02", group="")
        two["slots"] = [{**bay, "slot": 3 - bay["slot"]} for bay in reversed(two["slots"])]
        two["slots"][0].update(state="failed", why="does not answer")
        box, = self.together(one, two)
        self.assertEqual((picture(box), [bay["serial"] for bay in box["slots"]]), ("oooF", [f"ZZDUMMY{slot:03}" for slot in range(4)]))

    @staticmethod
    def of_the_bmc():
        """The same shelf, as the BMC of the server sees it."""
        bays = [disks.make_bay(slot, "ok", model="ST16000NM001G", serial=f"ZZDUMMY{slot:03}") for slot in range(4)]
        return disks.make_box(f"oss01/bmc/{SHELF}:RAID.Slot.4-1", "bmc", NOW, bays, disks.shape_of("Dell", "PowerVault MD1400", 4), vendor="Dell", model="PowerVault MD1400", host="oss01")

    def of_the_bmc_without(self, slot):
        box = self.of_the_bmc()
        box["slots"][slot] = disks.make_bay(slot, "empty")
        return box

    def test_a_server_and_its_bmc(self):
        """The name that the server reads from the shelf is the better one."""
        view = self.of_the_bmc()
        view["slots"][1].update(state="warn", why="predicted failure")
        box, = self.together(view, self.seen("oss01"))
        self.assertEqual((box["id"], picture(box), said(bay(box, 1)), bay(box, 1)["group"]), (JBOD, "owoo", ("warn", "predicted failure"), "tank / raidz2-0"))
        self.assertEqual([one["id"] for one in self.together(view)], [JBOD])

    def test_the_board_misses_what_the_server_sees(self):
        self.together(self.of_the_bmc(), self.seen("oss01"))
        box, = self.together(self.of_the_bmc_without(3), self.seen("oss01"), later=300)
        self.assertEqual(picture(box), "oooo")


class OneFront(Together):
    @staticmethod
    def server(slots, name="raid0-32", bays=24, first=0, serial="XIDUMMY{:03}", **labels):
        box, = of_servers(*a_shelf("oss01", name, "DELL", "PERC H755", bays, "1", "0"), *(disk_row(slot + first, name, serial=serial.format(slot), group="VD 0", **labels) for slot in slots))
        return box

    def test_the_same_disks_are_one_box(self):
        board = ADiskThatVanished.bmc(range(4))
        board["slots"][2]["heat"] = 30.0
        for first in (0, 1):  # The number on the metal is the one that the BMC says.
            server = self.server(range(4), first=first)
            server["slots"][2 + first].update(state="failed", why="12 media errors")
            box, = self.together(board, server)
            self.assertEqual((box["id"], box["model"], picture(box)), ("oss01/bmc/Enclosure.Internal.0-1", "PowerEdge R740xd", "ooFo" + "." * 20))
            self.assertEqual((said(bay(box, 2)), bay(box, 2)["group"], bay(box, 2)["heat"], bay(box, 2)["size"]), (("failed", "12 media errors"), "VD 0", 30, 16000900661248))

    def test_a_board_that_has_not_answered_since_the_start(self):
        """After every update the word of the server is there minutes before that of its BMC. The front keeps its name and its numbers all the same, or people would hear of a broken disk once more."""
        board, broken = ADiskThatVanished.bmc(range(4)), dict(state="failed", why="12 media errors")
        for name, first in (("raid0-32", 0), ("raid0-32", 1), ("inside", 2)):  # The last one counts plain disks that are at no enclosure.
            self.memory = {}
            server = self.server(range(4), name, first=first)
            server["slots"][[one["serial"] for one in server["slots"]].index("XIDUMMY002")].update(broken)
            before = self.together(board, server)
            self.memory = json.loads(json.dumps(self.memory))
            after = self.together(server, later=3 * DAY)
            self.assertEqual([(box["id"], picture(box)[:4]) for box in after], [(box["id"], picture(box)[:4]) for box in before], name)
            self.assertEqual((said(bay(after[0], 2)), bay(after[0], 2)["serial"]), (("failed", "12 media errors"), "XIDUMMY002"))
            # What was changed meanwhile, the server knows.
            server["slots"][[one["serial"] for one in server["slots"]].index("XIDUMMY002")].update(serial="ZZDUMMY777", state="rebuild", why="")
            if name != "inside":
                self.assertEqual((picture(self.together(server, later=60)[0])[:4], bay(self.together(server)[0], 2)["serial"]), ("ooro", "ZZDUMMY777"))
        # Nobody speaks for a server without the program, and what is older than a week counts no more.
        self.assertEqual(self.together(later=60), [])
        self.assertEqual([box["id"] for box in self.together(server, later=8 * DAY)], ["oss01/inside"])

    def test_the_only_disk_died(self):
        """The BMC counts from 0 and the server from 1, so only the serial number that the BMC once said tells which bay it is."""
        self.together(ADiskThatVanished.bmc([0]), self.server([0], first=1))
        dead = self.server([0], first=1, state="failed", why="gone since 2026-12-24 00:04")
        box, = self.together(ADiskThatVanished.bmc([]), dead, later=300)
        self.assertEqual((picture(box), said(bay(box, 0))), ("F" + "." * 23, ("failed", "gone since 2026-12-24 00:04")))

    def test_without_serial_numbers(self):
        board, server = ADiskThatVanished.bmc(range(4)), self.server(range(4), serial="")
        for one in board["slots"]:
            one["serial"] = "redacted" if one["serial"] else ""
        server["slots"][3].update(state="warn", why="3 media errors")
        box, = self.together(board, server)
        self.assertEqual((picture(box)[:5], bay(box, 3)["why"]), ("ooow.", "3 media errors"))
        for one in server["slots"]:
            one["slot"] += 1  # It counts from 1 and the board from 0. Nobody can say which bay is which.
        self.assertEqual([picture(box)[:5] for box in self.together(board, server)], ["oooo.", "ooow."])

    def test_without_serial_numbers_and_another_controller(self):
        """Two disks at a second controller have the numbers 0 and 1 as well. Nobody can say that they are those of the front."""
        def nameless(box):
            return {**box, "slots": [{**one, "serial": ""} for one in box["slots"]]}

        board, front = nameless(ADiskThatVanished.bmc(range(8))), nameless(self.server(range(8)))
        rear = nameless(self.server(range(2), "raid1-252", 2))
        rear["slots"][1].update(state="failed", why="8 media errors")
        self.assertEqual([(box["id"], picture(box)[:9]) for box in self.together(board, rear)], [("oss01/bmc/Enclosure.Internal.0-1", "oooooooo."), ("oss01/raid1-252", "oF")])
        seen = {box["id"]: picture(box)[:9] for box in self.together(board, front, rear)}
        self.assertEqual(seen, {"oss01/bmc/Enclosure.Internal.0-1": "oooooooo.", "oss01/raid0-32": "oooooooo.", "oss01/raid1-252": "oF"})

    def test_the_board_falls_silent_after_a_disk_broke(self):
        """Its controller expected more of the disk than Linux does."""
        board, server = ADiskThatVanished.bmc(range(4)), self.server(range(4))
        board["slots"][1].update(state="failed", why="RAID status Failed")
        for sees in (server, {**server, "slots": [disks.make_bay(1, "empty") if one["slot"] == 1 else one for one in server["slots"]]}):  # A dead disk may be none at all for Linux.
            box, = self.together(disks.quiet(board, "no news since 00:00"), sees)
            self.assertEqual((picture(box)[:5], bay(box, 1)["why"]), ("o?oo.", "no news since 00:00, before that: RAID status Failed"))

    def test_a_health_that_the_board_does_not_know(self):
        """The server can still know it."""
        board, server = ADiskThatVanished.bmc(range(4)), self.server(range(4))
        board["slots"][1].update(state="unknown", why="its health is only read when the server starts")
        self.assertEqual(picture(self.together(board)[0])[:5], "o?oo.")
        self.assertEqual(picture(self.together(board, server)[0])[:5], "oooo.")
        server["slots"][1].update(state="failed", why="faulted")
        self.assertEqual(picture(self.together(board, server)[0])[:5], "oFoo.")

    def test_a_silent_board_and_other_disks(self):
        """The numbers are the same by chance. The serial numbers say that these are other disks."""
        board, plain = disks.quiet(ADiskThatVanished.bmc(range(2)), "no news since 00:00"), self.server(range(2), "inside", 2, serial="ZZDUMMY{:03}")
        self.assertEqual([(box["id"], picture(box)[:3]) for box in self.together(board, plain)], [("oss01/bmc/Enclosure.Internal.0-1", "???"), ("oss01/inside", "oo")])

    def test_plain_disks_have_numbers_that_mean_nothing(self):
        """Only the serial number tells where they are."""
        plain = self.server(range(2), "inside", 2)
        plain["slots"][0].update(serial="XIDUMMY003", state="warn", why="predicted failure")
        plain["slots"][1].update(serial="ZZDUMMY999")
        front, rest = self.together(ADiskThatVanished.bmc(range(4)), plain)
        self.assertEqual((picture(front)[:5], bay(front, 3)["why"], rest["id"], [one["serial"] for one in rest["slots"]]), ("ooow.", "predicted failure", "oss01/inside", ["ZZDUMMY999"]))

    def test_plain_disks_without_serial_numbers(self):
        """Then nobody can say which bay is which, and a broken one must not turn another one red."""
        plain = self.server(range(2), "inside", 2, serial="")
        plain["slots"][1].update(state="failed", why="faulted")
        self.assertEqual([picture(box)[:3] for box in self.together(ADiskThatVanished.bmc(range(2)), plain)], ["oo.", "oF"])

    def test_a_board_that_lists_the_disks_of_a_shelf_as_its_own(self):
        shelf = OneShelf().seen("oss01")
        board = ADiskThatVanished.bmc(range(8))
        for slot in range(4):
            board["slots"][slot + 4].update(serial=f"ZZDUMMY{slot:03}", state="warn" if slot == 1 else "ok", why="predicted failure" if slot == 1 else "")
        front, box = self.together(board, shelf)
        self.assertEqual((picture(front)[:4], len([one for one in front["slots"] if one["serial"]]), box["id"], picture(box)), ("oooo", 4, JBOD, "owoo"))
        self.memory = {}  # Without any other disk, nothing is left of a front.
        self.assertEqual([box["id"] for box in self.together(ADiskThatVanished.bmc(range(4), serial="ZZDUMMY{:03}"), shelf)], [JBOD])

    def test_a_server_that_counts_the_other_way_round(self):
        board, server = ADiskThatVanished.bmc(range(4)), self.server(range(4), bays=4)
        server["slots"] = [{**bay, "slot": 3 - bay["slot"]} for bay in reversed(server["slots"])]
        server["slots"][0].update(state="failed", why="12 media errors")
        box, = self.together(board, server)
        self.assertEqual((picture(box)[:5], bay(box, 3)["serial"]), ("oooF.", "XIDUMMY003"))

    def test_a_bay_that_only_the_board_misses(self):
        """Whoever sees a disk in it knows better. That it is empty is believed after a day, because until then the server would have told what it missed."""
        self.together(ADiskThatVanished.bmc(range(4)))
        board, server = ADiskThatVanished.bmc(range(3)), self.server(range(3))
        self.assertEqual([picture(box)[:5] for box in self.together(board, server, later=300)], ["oooF."])
        self.assertEqual([picture(box)[:5] for box in self.together(board, server, later=DAY)], ["oooF."])
        self.assertEqual([picture(box)[:5] for box in self.together(board, server, later=60)], ["ooo.."])
        server["slots"][3] = {**server["slots"][2], "slot": 3, "serial": "ZZDUMMY999", "state": "rebuild", "percent": 5.0}
        box, = self.together(board, server, later=60)
        self.assertEqual((picture(box)[:5], bay(box, 3)["serial"], bay(box, 3)["percent"]), ("ooor.", "ZZDUMMY999", 5))

    def test_the_server_is_off(self):
        board, server = disks.quiet(ADiskThatVanished.bmc(range(4)), "the server is off"), disks.quiet(self.server(range(4)), "no news since 00:00")
        box, = self.together(board, server)
        self.assertEqual(set(picture(box)), {"?"})

    def test_two_cages_that_the_server_counts_as_one_box(self):
        """Its numbers 5 and 6 are at the rear. They say nothing about the bays 5 and 6 at the front, neither that there is a disk nor that there is none."""
        front, rear = ADiskThatVanished.bmc([0, 1, 2, 3, 6, 7]), {**ADiskThatVanished.bmc(range(2), serial="ZZDUMMY{:03}"), "id": "oss01/bmc/Enclosure.Internal.0-2"}
        front["slots"][6].update(state="failed", why="health Critical")
        server = self.server([0, 1, 2, 3, 5, 6, 7], bays=8)
        for slot, serial in ((5, "ZZDUMMY000"), (6, "ZZDUMMY001")):
            server["slots"][slot]["serial"] = serial
        found = self.together(front, rear, server)
        self.assertEqual([picture(box)[:8] for box in found], ["oooo..Fo", "oo......"])
        found = self.together(*(disks.quiet(box, "no news since 00:00") for box in (front, rear)), server)
        self.assertEqual([picture(box)[:8] for box in found], ["oooo.??o", "oo??????"])
        self.assertEqual(said(bay(found[0], 6)), ("unknown", "no news since 00:00, before that: health Critical"))

    def test_another_server_is_another_front(self):
        self.assertEqual([box["host"] for box in self.together(ADiskThatVanished.bmc(range(4), "oss02"), self.server(range(4)))], ["oss01", "oss02"])

    def test_somebody_changed_the_disk_between_two_looks(self):
        board, server = ADiskThatVanished.bmc(range(4)), self.server(range(4))
        server["slots"][1].update(serial="ZZDUMMY777", state="rebuild")
        board["slots"][1].update(state="failed", why="health Critical")
        for bays, state, serial in (((300, 0), "r", "ZZDUMMY777"), ((0, 300), "F", "XIDUMMY001")):
            box, = disks.together([{**board, "looked": NOW - bays[0]}, {**server, "looked": NOW - bays[1]}], {}, UTC)
            self.assertEqual((picture(box)[:4], bay(box, 1)["serial"]), (f"o{state}oo", serial))


    def test_off_just_after_somebody_changed_a_disk(self):
        """That the server is off is new, but what its BMC says about the disks is as old as its last list."""
        board, server = ADiskThatVanished.bmc(range(4)), self.server(range(4))
        self.together(board, server)
        server["slots"][1].update(serial="ZZDUMMY777", state="rebuild")
        silent = {**disks.quiet(server, "no news since 00:04"), "looked": NOW + 240}
        box, = disks.together([{**disks.quiet(board, "the server is off"), "looked": NOW + 600}, silent], self.memory, UTC)
        self.assertEqual((said(bay(box, 1)), bay(box, 1)["serial"]), (("unknown", "no news since 00:04, before that: rebuild"), "ZZDUMMY777"))

    def test_a_new_disk_that_the_board_has_never_listed(self):
        """It misses the old one since 00:05, and the server saw the new one until 00:10. The later one is right, whoever is silent."""
        board, server = ADiskThatVanished.bmc(range(3)), self.server(range(4))
        self.together(ADiskThatVanished.bmc(range(4)), server)
        self.assertEqual(picture(self.together(board, self.server(range(3)), later=300)[0])[:4], "oooF")
        server["slots"][3].update(serial="ZZDUMMY777", state="rebuild")
        silent = {**disks.quiet(server, "no news since 00:10"), "looked": NOW + 600}
        for its in (board, disks.quiet(board, "the server is off")):
            box, = disks.together([{**its, "looked": NOW + 1200}, silent], copy.deepcopy(self.memory), UTC)
            self.assertEqual((said(bay(box, 3)), bay(box, 3)["serial"]), (("unknown", "no news since 00:10, before that: rebuild"), "ZZDUMMY777"))


class DisksAtNoEnclosure(Together):
    """NVMe disks at the processor. Linux knows no bay of them, so their numbers are made up. The BMC knows the bays 21, 22 and 23."""

    def setUp(self):
        super().setUp()
        box, = self.together(self.board(21, 22, 23), self.server(1, 2, 3))
        self.assertEqual((box["id"], picture(box)), ("oss01/bmc/Enclosure.Internal.0-1", self.front("ooo")))

    @staticmethod
    def front(last):
        return "." * 21 + last

    @staticmethod
    def board(*slots):
        return ADiskThatVanished.bmc(slots, serial="NVDUMMY{:03}")

    @staticmethod
    def server(*numbers, **last):
        """What the server says, and how it speaks about the last one of them."""
        plain = OneFront.server(numbers, "inside", len(numbers), serial="NVDUMMY02{}")
        plain["slots"][-1].update(last)
        return plain

    def dead(self):
        return self.server(1, 2, 3, state="failed", why="gone since 2026-12-24 00:04")

    def test_one_that_died(self):
        """Neither of the two lists it any more. The server knows that a pool misses it, and only the BMC knew its bay."""
        box, = self.together(self.board(21, 22), self.dead(), later=300)
        self.assertEqual((picture(box), said(bay(box, 23)), bay(box, 23)["serial"], bay(box, 23)["group"]), (self.front("ooF"), ("failed", "gone since 2026-12-24 00:04"), "NVDUMMY023", "VD 0"))

    def test_one_that_the_pool_misses_for_weeks(self):
        for later in (300, 8 * DAY, 8 * DAY):
            self.assertEqual([picture(box) for box in self.together(self.board(21, 22), self.dead(), later=later)], [self.front("ooF")])
        box, = self.together(self.board(21, 22), self.server(1, 2), later=60)  # Somebody took it out of the pool as well.
        self.assertEqual(picture(box), self.front("oo."))

    def test_the_server_falls_silent_after_one_died(self):
        self.together(self.board(21, 22), self.dead(), later=300)
        for views in ([], [disks.quiet(self.dead(), "no news since 00:05")], [self.dead()]):
            box, = self.together(self.board(21, 22), *views, later=300)
            self.assertEqual((picture(box), bay(box, 23)["why"][:10]), (self.front("ooF"), "gone since"))

    def test_one_that_somebody_took_out(self):
        """Its server says so for a day."""
        box, = self.together(self.board(21, 22), self.server(1, 2, 3, state="warn", why="taken out"), later=300)
        self.assertEqual((picture(box), said(bay(box, 23))), (self.front("oow"), ("warn", "taken out")))
        box, = self.together(self.board(21, 22), self.server(1, 2), later=DAY)
        self.assertEqual(picture(box), self.front("oo."))

    def test_one_that_only_the_board_misses(self):
        """Linux still reads it, so it is fine, and it is where it was. When Linux does not know how it is, it is still not gone."""
        for later in (300, 8 * DAY):
            self.assertEqual([picture(box) for box in self.together(self.board(21, 22), self.server(1, 2, 3), later=later)], [self.front("ooo")])
            box, = self.together(self.board(21, 22), self.server(1, 2, 3, state="unknown", why="no word about its health"), later=60)
            self.assertEqual((picture(box), bay(box, 23)["why"]), (self.front("oo?"), "no word about its health"))

    def test_one_that_only_the_server_misses(self):
        box, = self.together(self.board(21, 22, 23), self.dead(), later=300)
        self.assertEqual((picture(box), bay(box, 23)["why"]), (self.front("ooF"), "gone since 2026-12-24 00:04"))

    def test_one_that_went_to_another_server(self):
        other = {**self.server(3), "id": "oss02/inside", "host": "oss02"}
        found = self.together(self.board(21, 22), self.server(1, 2), other, later=300)
        self.assertEqual([(box["host"], picture(box)) for box in found], [("oss01", self.front("oo.")), ("oss02", "o")])


class AShelfOfWhichLinuxKnowsNothing(Together):
    """Its kernel has no driver for enclosures, so it lists the four disks of the shelf like the two in its front. Only the BMC knows where they are."""

    def setUp(self):
        super().setUp()
        self.front, self.shelf, self.without = ADiskThatVanished.bmc(range(2)), OneShelf.of_the_bmc(), OneShelf().of_the_bmc_without(3)

    @staticmethod
    def server(*numbers, name="inside", **last):
        """The two disks in the front and these of the shelf, and how it speaks about the last one of them."""
        many = 2 + len(numbers)
        box = OneFront.server(range(many), name, many)
        for number, one in zip(numbers, box["slots"][2:]):
            one["serial"] = f"ZZDUMMY{number:03}"
        box["slots"][-1].update(last)
        return box

    def shown(self, *boxes, later=0):
        return [(box["id"], picture(box)[:5]) for box in self.together(*boxes, later=later)]

    def test_every_disk_is_where_the_board_sees_it(self):
        for name in ("inside", "raid0-32"):
            front, shelf = self.together(self.front, self.shelf, self.server(0, 1, 2, 3, name=name, state="failed", why="faulted"))
            self.assertEqual([(box["id"], picture(box)[:5]) for box in (front, shelf)], [(self.front["id"], "oo..."), (self.shelf["id"], "oooF")])
            self.assertEqual((said(bay(shelf, 3)), bay(shelf, 0)["group"]), (("failed", "faulted"), "VD 0"))

    def test_one_that_died(self):
        self.together(self.front, self.shelf, self.server(0, 1, 2, 3))
        front, shelf = self.together(self.front, self.without, self.server(0, 1, 2, 3, state="failed", why="gone since 2026-12-24 00:04"), later=300)
        self.assertEqual((picture(front)[:3], picture(shelf), said(bay(shelf, 3))), ("oo.", "oooF", ("failed", "gone since 2026-12-24 00:04")))

    def test_one_that_only_the_board_misses(self):
        self.together(self.front, self.shelf, self.server(0, 1, 2, 3))
        for later in (300, 8 * DAY):
            self.assertEqual(self.shown(self.front, self.without, self.server(0, 1, 2, 3), later=later), [(self.front["id"], "oo..."), (self.shelf["id"], "oooo")])

    def test_a_server_that_does_know_the_shelf(self):
        """What it lists beside it is not in there any more, whatever the BMC remembers."""
        self.together(self.front, self.shelf, self.server(), OneShelf().seen("oss01"))
        for board in ([self.without], [disks.quiet(self.without, "no news since 00:05")], [disks.quiet(self.shelf, "no news since 00:00")], []):
            memory = copy.deepcopy(self.memory)
            self.assertEqual(self.shown(self.front, *board, self.server(3), OneShelf().seen("oss01", range(3)), later=300), [(self.front["id"], "oo..."), ("oss01/inside", "o"), (JBOD, "ooo.")])
            self.memory = memory

    def test_a_disk_in_another_server(self):
        """The BMC is silent, and somebody has put a disk of its shelf into the second server."""
        other = {**OneFront.server([3], "inside", 1, serial="ZZDUMMY{:03}"), "id": "oss02/inside", "host": "oss02"}
        self.assertEqual(self.shown(disks.quiet(self.shelf, "no news since 00:00"), other), [(self.shelf["id"], "????"), ("oss02/inside", "o")])

    def test_a_front_beside_a_shelf_that_the_server_knows(self):
        """A disk that Linux reads and the BMC does not list any more is still where it was."""
        shelf, board = OneShelf().seen("oss01"), ADiskThatVanished.bmc(range(6))
        for slot in range(4):
            board["slots"][slot + 2]["serial"] = f"ZZDUMMY{slot:03}"  # This BMC lists the disks of the shelf as its own.
        self.assertEqual(self.shown(board, self.server(), shelf), [(board["id"], "oo???"), (JBOD, "oooo")])
        board["slots"][1] = disks.make_bay(1, "empty")
        self.assertEqual(self.shown(board, self.server(), shelf, later=300), [(board["id"], "oo???"), (JBOD, "oooo")])


class HowLongItWaits(unittest.TestCase):
    def test_a_step_and_the_whole_question(self):
        """One step has its own limit, and the last one only what is left for the question."""
        for left, waits in ((100, 5), (5, 5), (2, 2)):
            line = mock.Mock()
            with mock.patch.object(disks.time, "monotonic", return_value=1000.0):
                disks.Line.hurry(line, 5, 1000.0 + left)
            line.settimeout.assert_called_once_with(waits)
        with mock.patch.object(disks.time, "monotonic", return_value=1000.0), self.assertRaises(TimeoutError):
            disks.Line.hurry(mock.Mock(), 5, 1000.0)

    def test_opening_a_connection_is_a_step_as_well(self):
        waits = []

        def connect(line):
            waits.append(line.timeout)
            raise ConnectionRefusedError

        with mock.patch.object(disks.time, "monotonic", return_value=1000.0), mock.patch.object(disks.http.client.HTTPSConnection, "connect", connect):
            for left in (100, 2):
                with self.assertRaises(ConnectionRefusedError):
                    disks.web(5)._ask("https://192.0.2.1/", {}, None, "GET", 1000.0 + left)
        self.assertEqual(waits, [5, 2])


class Problems(unittest.TestCase):
    def test_the_worst_first(self):
        one, two = an_array(range(3), disk1={"led-status-numeric": 8}, disk2={"usage-numeric": 3}), {**an_array(range(2), disk0=BROKEN), "id": "me5-2/0"}
        self.assertEqual(disks.problems([one, two]), [
            {"box": "me5-2/0", "slot": 0, "state": "failed", "text": "The disk has failed. (MZILG7T6HBLAAD3, serial S0DUMMY0X000000)"},
            {"box": "me5-1/0", "slot": 1, "state": "warn", "text": "predicted failure (MZILG7T6HBLAAD3, serial S0DUMMY0X000001)"},
        ])

    def test_a_disk_without_a_name(self):
        box = disks.make_box("x", "array", NOW, [disks.make_bay(0, "failed"), disks.make_bay(1, "unknown"), disks.make_bay(2, "empty")], disks.shape_of("", "", 3), vendor="", model="")
        self.assertEqual(disks.problems([box]), [{"box": "x", "slot": 0, "state": "failed", "text": "failed"}])
        self.assertEqual(disks.problems([]), [])


# ---------------------------------------------------------------------------
# What nobody may see, and the real network
# ---------------------------------------------------------------------------


class Secrets(Looking):
    """Neither the password nor anything that is as good as it gets into a text that people or files see."""

    def secrets(self):
        encoded = base64.b64encode(f"monitor:{PASSWORD}".encode()).decode()
        return [PASSWORD, encoded, HASH, HASH.rpartition("/")[2], "0123key", "token1"]

    def test_nothing_is_told(self):
        tells = []

        class Chatty(Network):
            """It repeats the whole question when something goes wrong."""

            def __call__(self, url, headers, body=None):
                kind = tells[-1]
                if kind and kind[1] in url:
                    raise kind[0](f"{url} {headers} {body}")
                return super().__call__(url, headers, body)

        bmc = idrac9()
        network = Chatty()
        network.there = {"10.0.0.21": Array([drive(0)], ways=("hash",)), "10.0.0.31": bmc}
        self.boards = {"me5-1": "10.0.0.21"}
        for error in (OSError, TimeoutError, ConnectionResetError, ssl.SSLError, ValueError, RuntimeError, KeyError):
            for kind, address, where in (
                (disks.Arrays, "10.0.0.21", "login"), (disks.Arrays, "10.0.0.21", "show"),
                (disks.Boards, "10.0.0.31", "Sessions"), (disks.Boards, "10.0.0.31", "Storage"), (disks.Boards, "10.0.0.31", "Chassis"),
            ):
                self.sources, self.boards = kind(network, UTC), {"oss01": address}
                with self.assertLogs("uvicorn.error") as logs:
                    disks.log.info("A line, so that there is one")
                    tells.append(None)
                    self.look(1000)
                    tells.append((error, where))
                    network.there["10.0.0.21"].keys, bmc.tokens = set(), set()
                    self.look(DAY + 1)  # Then the enclosures are asked again as well.
                seen = json.dumps([self.sources.boxes(), self.sources.trouble(), logs.output]) + repr(vars(self.sources)) + "".join(map(str, logs.records))
                for secret in self.secrets():
                    self.assertNotIn(secret, seen, (error, where))
                if not issubclass(error, OSError):
                    self.assertRegex(logs.output[-1], rf"oss01 .*{error.__name__} in line \d+")

    def test_a_board_that_repeats_what_it_was_told(self):
        """What a device writes into its answers is shown only where it speaks about a disk."""
        self.sources, self.boards = disks.Boards(self.network, UTC), {"oss01": "10.0.0.31"}
        self.network.there["10.0.0.31"] = board = mock.Mock()
        root = 200, {}, '{"RedfishVersion": "1.0.0"}'
        for status in (200, 400, 401, 403, 500):
            board.answer.side_effect = lambda path, headers, body: root if path == "/redfish/v1/" else (status, {}, json.dumps({"error": {"message": str(headers)}}))
            self.look(1000)
            for secret in self.secrets():
                self.assertNotIn(secret, json.dumps([self.sources.boxes(), self.sources.trouble()]))


@unittest.skipUnless(shutil.which("openssl"), "openssl is not installed")
class TheRealNetwork(unittest.TestCase):
    """A server of our own with a certificate that nobody has signed, like the ones of the boards."""

    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        key, certificate = Path(folder.name, "key.pem"), Path(folder.name, "certificate.pem")
        make = ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", key, "-out", certificate, "-days", "2", "-subj", "/CN=board.example.org"]
        subprocess.run(make, check=True, capture_output=True)

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def answer(self, status, text=b"", **headers):
                cls.asked.append((self.client_address, self.command, self.path, dict(self.headers.items())))
                self.send_response(status)
                for name, value in {"Content-Length": len(text), **headers}.items():
                    self.send_header(name.replace("_", "-"), str(value))
                self.end_headers()
                self.wfile.write(text)

            def do_GET(self):
                name = urlsplit(self.path).path
                if name == "/gzip":
                    self.answer(200, gzip.compress("온도".encode()), Content_Encoding="gzip")
                elif name == "/broken":
                    self.answer(200, b"no gzip", Content_Encoding="gzip")
                elif name == "/moved":
                    self.answer(301, b"", Location="/hello?a=1")
                elif name == "/away":
                    self.answer(302, b"away", Location=f"https://127.0.0.2:{self.server.server_port}/hello")
                elif name == "/round":
                    self.answer(302, b"round", Location=f"/round?{len(cls.asked)}")
                elif name == "/hangs-up":
                    self.answer(200, b"bye")
                    self.close_connection = True
                elif name == "/large":
                    self.answer(200, b"x" * 300000)
                elif name == "/nonsense":
                    self.wfile.write(b"This is no answer\r\n\r\n")
                    self.close_connection = True
                elif name == "/drips":
                    self.answer(200, b"", Transfer_Encoding="chunked", Content_Length="")
                    cls.dripping.wait(20)
                    self.close_connection = True
                elif name in {"/slow-header", "/slow-body", "/slow/redfish/v1/"}:
                    self.wfile.write(b"HTTP/1.1 200 OK\r\n" + (b"Content-Length: 1000\r\n\r\n" if name == "/slow-body" else b"X-Long: "))
                    self.close_connection = True
                    while not cls.dripping.wait(0.05):
                        self.wfile.write(b"x")
                else:
                    self.answer(404 if name == "/lost" else 200, b'{"hello": 1}')

            def do_POST(self):
                self.answer(201, self.rfile.read(int(self.headers["Content-Length"])), X_Auth_Token="abc")

            def log_message(self, *words):
                pass

        cls.asked, cls.dripping = [], threading.Event()
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        server.handle_error = lambda request, address: None
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(certificate, key)
        server.socket = context.wrap_socket(server.socket, server_side=True)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        cls.addClassCleanup(server.server_close)
        cls.addClassCleanup(server.shutdown)
        cls.addClassCleanup(cls.dripping.set)
        cls.place = f"https://127.0.0.1:{server.server_port}"

    def setUp(self):
        self.asked.clear()
        self.ask = disks.web(5)
        self.addCleanup(self.ask.close)

    def test_a_question(self):
        status, headers, text = self.ask(f"{self.place}/hello?$expand=*($levels=1)", {"sessionKey": "abc"})
        self.assertEqual((status, text, headers["content-length"]), (200, '{"hello": 1}', "12"))
        (_, command, path, sent), = self.asked
        self.assertEqual((command, path, sent["sessionKey"]), ("GET", "/hello?$expand=*($levels=1)", "abc"))
        self.assertEqual(self.ask(f"{self.place}/lost", {})[0], 404)
        status, headers, text = self.ask(f"{self.place}/x", {"Content-Type": "application/json"}, '{"a": "온도"}')
        self.assertEqual((status, headers["x-auth-token"], text), (201, "abc", '{"a": "온도"}'))

    def test_one_connection_is_enough(self):
        for _ in range(3):
            self.ask(f"{self.place}/hello", {})
        self.assertEqual(len({asked[0] for asked in self.asked}), 1)
        self.ask.close()
        self.ask(f"{self.place}/hello", {})
        self.assertEqual(len({asked[0] for asked in self.asked}), 2)

    def test_the_other_side_hangs_up_between_two_questions(self):
        self.ask(f"{self.place}/hangs-up", {})
        self.assertEqual(self.ask(f"{self.place}/hello", {})[2], '{"hello": 1}')
        self.ask(f"{self.place}/hangs-up", {})
        self.assertEqual(self.ask(f"{self.place}/x", {}, "one")[2], "one")

    def test_hanging_up_never_fails(self):
        self.ask(f"{self.place}/hello", {})
        line = self.ask.kept.line[1]
        hang_up = line.close

        def too_late():
            hang_up()
            raise ConnectionResetError

        with mock.patch.object(line, "close", side_effect=too_late) as closed:
            self.ask.close()
        closed.assert_called_once()
        self.assertEqual(self.ask(f"{self.place}/hello", {})[0], 200)

    def test_a_packed_answer(self):
        self.assertEqual(self.ask(f"{self.place}/gzip", {})[2], "온도")

    def test_an_account_does_not_get_to_another_host(self):
        status, _, text = self.ask(f"{self.place}/moved", {"sessionKey": "abc"})
        self.assertEqual((status, text, [asked[2] for asked in self.asked]), (200, '{"hello": 1}', ["/moved", "/hello?a=1"]))
        self.asked.clear()
        self.assertEqual((self.ask(f"{self.place}/away", {"sessionKey": "abc"})[::2], len(self.asked)), ((302, "away"), 1))
        self.assertEqual((self.ask(f"{self.place}/round", {})[0], len(self.asked)), (302, 5))

    def test_nobody_there(self):
        with socket.create_server(("127.0.0.1", 0)) as free:
            port = free.getsockname()[1]
        with self.assertRaises(ConnectionRefusedError):
            self.ask(f"https://127.0.0.1:{port}/", {})
        self.assertEqual(self.ask(f"{self.place}/hello", {})[0], 200)

    def test_an_answer_has_an_end(self):
        with mock.patch.object(disks, "LARGEST", 100000), self.assertRaises(OSError):
            self.ask(f"{self.place}/large", {})
        self.assertEqual(len(self.ask(f"{self.place}/large", {})[2]), 300000)
        with self.assertRaises(TimeoutError):
            disks.web(0.3)(f"{self.place}/drips", {})

    def test_an_answer_that_comes_a_letter_at_a_time(self):
        """No single letter keeps anybody waiting for long, so the whole question has an end as well. Whoever hangs here holds up everybody else."""
        for name in ("slow-header", "slow-body"):
            began = time.monotonic()
            with self.assertRaises(TimeoutError):
                disks.web(0.3)(f"{self.place}/{name}", {})
            self.assertLess(time.monotonic() - began, 5, name)
        boards = disks.Boards(disks.web(0.3), UTC)
        began = time.monotonic()
        boards.look([power.Board(name, f"{urlsplit(self.place).netloc}/slow", "monitor", PASSWORD, "") for name in ("oss01", "oss02")])
        self.assertLess(time.monotonic() - began, 10)
        self.assertEqual(boards.trouble()["silent"], ["oss01", "oss02"])

    def test_an_error_does_not_repeat_the_question(self):
        secret = "s3cret"
        for url, headers, reason in (
            (f"{self.place}/a b{secret}", {}, "InvalidURL"), (f"{self.place}/{secret}", {"sessionKey": f"{secret}\nx"}, "ValueError"), (f"{self.place}/nonsense?{secret}", {}, "BadStatusLine"),
            (f"{self.place}/broken?{secret}", {}, "error"), (f"http://127.0.0.1/{secret}", {}, "only https"), (f"https://[/{secret}", {}, "ValueError"),
        ):
            with self.assertRaises(OSError) as caught:
                self.ask(url, headers)
            error = caught.exception
            self.assertEqual((str(error), error.__cause__, error.__context__), (reason, None, None), reason)


if __name__ == "__main__":
    unittest.main()
