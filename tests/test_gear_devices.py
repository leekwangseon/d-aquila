"""Checks of how D-aquila reads switches, UPS and the power units of racks (gear.py, gear_makers.py), and of the addresses that the page asks for them.

All devices in here are made up. Each has only the numbers that its test is about, so that a wrong line in the tables shows at once.
"""

import copy
import errno
import json
import math
import re
import sys
import tempfile
import threading
import time
import types
import unittest
from collections import Counter
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend import alerts, d_aquila, devices, gear, gear_makers, messages, sight, snmp  # noqa: E402


ROOT = Path(__file__).resolve().parents[1]
NOW, HOUR, DAY = 1798070400.0, 3600, 86400

# The numbers of the standards, typed from the standards and not taken from gear.py.
SYSTEM, IF, IFX = "1.3.6.1.2.1.1.", "1.3.6.1.2.1.2.2.1.", "1.3.6.1.2.1.31.1.1.1."
DESCR, WHAT, UPTIME, NAME, PLACE = (f"{SYSTEM}{number}.0" for number in (1, 2, 3, 5, 6))
SECONDS = "1.3.6.1.6.3.10.2.1.3.0"  # snmpEngineTime
LLDP_HERE, LLDP_THERE = "1.0.8802.1.1.2.1.3.7.1.", "1.0.8802.1.1.2.1.4.1.1."
BRIDGE_PORT, ADDRESSES, ADDRESSES_BY_VLAN, VLANS = "1.3.6.1.2.1.17.1.4.1.2.", "1.3.6.1.2.1.17.4.3.1.2.", "1.3.6.1.2.1.17.7.1.2.2.1.2.", "1.3.6.1.2.1.17.7.1.2.1.1.2."
ENTITY, SENSOR, PART_STATE = "1.3.6.1.2.1.47.1.1.1.1.", "1.3.6.1.2.1.99.1.1.1.", "1.3.6.1.2.1.131.1.1.1."
RFC1628 = "1.3.6.1.2.1.33.1."
CHASSIS, SUPPLY, FAN, SENSES, MODULE = 3, 6, 7, 8, 9
CELSIUS, RPM, WATTS, HUMIDITY = 8, 10, 6, 9
ETHERNET, LOOPBACK, VIRTUAL, FIBRE, VLAN, GROUP, INFINIBAND = 6, 24, 53, 56, 136, 161, 199
UP, DOWN, TESTING, UNSURE, DORMANT, ABSENT, LOWER_DOWN = range(1, 8)

NODE01, NODE02 = bytes.fromhex("0200000000a1"), bytes.fromhex("0200000000b2")
SERVERS = {NODE01.hex(): "node01", NODE02.hex(): "node02"}
MAKER = "1.3.6.1.4.1."
NOBODY = "99999"  # The number of a maker that does not exist.


class Number(str):
    """The number of an object as a value. Every other text in here is one for people, and those arrive as bytes."""


class Device:
    """Answers like snmp.Session, out of a table of objects, and counts what it was asked."""

    def __init__(self, rows, mute=(), trouble=None):
        self.rows = {oid: value.encode() if isinstance(value, str) and not isinstance(value, Number) else value for oid, value in rows.items() if value is not None}
        self.order, self.tables = sorted(self.rows, key=lambda oid: [int(part) for part in oid.split(".")]), {}
        self.mute, self.trouble = set(mute), trouble  # To these questions it does not even say no, and: it says nothing at all.
        self.asked, self.lost = [], 0
        self.closed = False

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.closed = True

    def heard(self, *oids):
        self.asked.append(oids)
        if self.trouble or self.mute & {*oids}:
            self.lost += 1
            raise self.trouble or snmp.Silent("no answer in time")

    def get(self, *oids):
        self.heard(*oids)
        return {oid: self.rows[oid] for oid in oids if oid in self.rows}

    def column(self, base, most=50_000):
        self.heard(base)
        if base not in self.tables:
            self.tables[base] = [oid for oid in self.order if oid.startswith(f"{base}.")]
        return {oid[len(base) + 1:]: self.rows[oid] for oid in self.tables[base][:most] if oid in self.rows}

    def walk(self, base, most=50_000):
        yield from self.column(base, most).items()

    def questions(self):
        """How many packets that were. Twenty single values fit into one."""
        return sum(math.ceil(len(oids) / 20) for oids in self.asked)


def system(number, descr="", name="", uptime=100 * DAY * 100, place=""):
    """What every device says about itself. number: the one of its maker, and behind it the one of the model."""
    return {DESCR: descr, WHAT: Number(f"{MAKER}{number}"), UPTIME: uptime, NAME: name, PLACE: place}


def column(oid, values):
    """A column of a table. A list has the rows from one on."""
    return {f"{oid}.{row}": value for row, value in (values.items() if isinstance(values, dict) else enumerate(values, 1))}


def socket(row, name, kind=ETHERNET, state=UP, wanted=1, speed=25_000, note="", long="", changed=0, **counted):
    return {
        f"{IFX}1.{row}": name, f"{IF}2.{row}": long or name, f"{IF}3.{row}": kind, f"{IF}7.{row}": wanted, f"{IF}8.{row}": state, f"{IF}9.{row}": changed, f"{IFX}15.{row}": speed, f"{IFX}18.{row}": note,
        f"{IFX}6.{row}": counted.get("into", 0), f"{IFX}10.{row}": counted.get("out", 0),
    }


def switch(*tables, number=f"{NOBODY}.1", **about):
    rows = system(number, **about)
    for one in tables:
        rows |= one
    return rows


def here(number, text, descr="", kind=5):
    """What LLDP calls a socket of this device. kind: five is a name, three the address of a network card, seven something else."""
    return {f"{LLDP_HERE}2.{number}": kind, f"{LLDP_HERE}3.{number}": text, f"{LLDP_HERE}4.{number}": descr}


def there(number, name="", box=None, port="", kind=5, count=1):
    """What the device at the other end of a cable says over LLDP. number: the one that LLDP has for the socket here."""
    row = f"0.{number}.{count}"
    return {f"{LLDP_THERE}4.{row}": 4, f"{LLDP_THERE}5.{row}": box, f"{LLDP_THERE}6.{row}": kind, f"{LLDP_THERE}7.{row}": port, f"{LLDP_THERE}9.{row}": name}


def thing(row, kind, name, descr="", **more):
    """One line of the list of all parts of a device."""
    places = {"firmware": 10, "serial": 11, "maker": 12, "model": 13}
    return {f"{ENTITY}2.{row}": descr or name, f"{ENTITY}5.{row}": kind, f"{ENTITY}7.{row}": name, **{f"{ENTITY}{places[key]}.{row}": value for key, value in more.items()}}


def sensor(row, name, kind, value, scale=9, digits=0, works=1):
    return {**thing(row, SENSES, name), f"{SENSOR}1.{row}": kind, f"{SENSOR}2.{row}": scale, f"{SENSOR}3.{row}": digits, f"{SENSOR}4.{row}": value, f"{SENSOR}5.{row}": works}


def in_decimal(card):
    return ".".join(str(byte) for byte in card)


def read(rows, servers=None):
    """What a device is and how it is, as for somebody who adds it now."""
    ask = gear.Once(rows if isinstance(rows, Device) else Device(rows))
    known = gear.learn(ask, servers or {}, NOW)
    return known, gear.look(ask, known, NOW)


def judged(rows, memory=None):
    return gear.judge(read(rows)[1], memory or gear.Memory(), NOW)


def parts_of(report, *kinds):
    return [(one["name"], one["level"]) for one in report["parts"] if one["kind"] in kinds]


def one_part(report, name):
    found, = (one for one in report["parts"] if one["name"] == name)
    return found


# ---------------------------------------------------------------------------
# Devices that somebody could have, for several tests
# ---------------------------------------------------------------------------


def leaf(count=8):
    """A switch that needs nothing but the standards."""
    return switch(
        *(socket(row, f"Ethernet{row}", state=UP if row < count else DOWN, changed=6000) for row in range(1, count + 1)), socket(900, "Management1", speed=1000), socket(910, "Vlan10", VIRTUAL), socket(920, "Port-Channel1", GROUP),
        *(here(row, f"Ethernet{row}") for row in range(1, count + 1)), there(1, "spine-1.example", bytes.fromhex("0200000000f1"), "Ethernet7"), there(2, "", NODE01, NODE01, kind=3),
        column(BRIDGE_PORT[:-1], {row: row for row in range(1, count + 1)}), {f"{VLANS}10": 2, f"{ADDRESSES_BY_VLAN}10.{in_decimal(NODE02)}": 3},
        thing(1, CHASSIS, "Chassis", "DCS-TEST-8Y", model="DCS-TEST-8Y", serial="TST00000001", maker="Arista Networks", firmware="4.30.1F"), thing(100, FAN, "Fan 1"), thing(110, SUPPLY, "PowerSupply1"),
        sensor(101, "Fan 1 speed", RPM, 8400), sensor(102, "Inlet", CELSIUS, 253, digits=1), sensor(103, "Ethernet1 transceiver temperature", CELSIUS, 500, digits=1),
        column(f"{PART_STATE}3", {100: 3, 110: 2}), column(f"{PART_STATE}5", {100: b"\0", 110: b"\x20"}), {f"{MAKER}30065.3.12.1.1.1.3.102": 600, f"{MAKER}30065.3.12.1.1.1.4.102": 700},
        number="30065.1.9999", descr="Arista Networks EOS version 4.30.1F running on an Arista Networks DCS-TEST-8Y", name="leaf-1.example", place="Rack 3",
    )


ENVMON = f"{MAKER}9.9.13.1."


def cisco():
    """A switch that has its parts in the older one of the two lists of Cisco."""
    return switch(
        *(socket(row, f"Gi1/0/{row}", speed=1000, long=f"GigabitEthernet1/0/{row}") for row in range(1, 5)), socket(9, "Gi0/0", speed=1000, long="GigabitEthernet0/0"), socket(10, "Vl1", VIRTUAL, long="Vlan1"),
        column(f"{ENVMON}4.1.2", {1006: "Switch 1 - Fan 1", 1007: "Switch 1 - Fan 2"}), column(f"{ENVMON}4.1.3", {1006: 1, 1007: 3}),
        column(f"{ENVMON}5.1.2", {1010: "Switch 1 - Power Supply A", 1011: "Switch 1 - Power Supply B"}), column(f"{ENVMON}5.1.3", {1010: 1, 1011: 5}),
        column(f"{ENVMON}3.1.2", {1008: "Switch 1 - Inlet", 1009: "Switch 1 - Hotspot"}), column(f"{ENVMON}3.1.3", {1008: 34, 1009: 71}), column(f"{ENVMON}3.1.6", {1008: 1, 1009: 2}),
        thing(1000, CHASSIS, "Switch 1", model="WS-T2960-4T", serial="TST0000000A"), thing(2000, CHASSIS, "Switch 2", model="WS-T2960-4T", serial="TST0000000B"), thing(1006, FAN, "Fan of the standard"),
        number="9.1.99999", descr="Cisco IOS Software, T2960 Software (T2960-TEST-M), Version 15.2(7)E3, RELEASE SOFTWARE (fc1)", name="access-1",
    )


def broadcom(new):
    """The software of Broadcom, before and after its lists got a second number for the switch in the stack. The numbers mean something else in the old ones."""
    base, row = f"{MAKER}4526.10.43.", "1." if new else ""
    heat = {f"{base}1.8.1.5.{row}0": 41, f"{base}1.8.1.4.{row}0": 1} if new else {f"{base}1.8.1.4.{row}0": 41, f"{base}1.8.1.3.{row}0": 1}
    return switch(
        *(socket(count, f"0/{count}", long=f"Slot: 0 Port: {count} 10G - Level") for count in range(1, 5)), socket(50, "0/5/1", 1, long="CPU Interface for Slot: 5 Port: 1"), socket(60, "lag 1", GROUP),
        column(f"{base}1.6.1.3", {f"{row}0": 2 if new else 1, f"{row}1": 6 if new else 2}), column(f"{base}1.7.1.3", {f"{row}0": 2 if new else 1, f"{row}1": 1 if new else 5}), heat,
        number="4526.100.99", descr="NETGEAR T4300-4X, 14.0.2.10, B1.0", name="storage-1",
    )


def os10():
    base = f"{MAKER}674.11000.5000.100.4.1."
    return switch(
        socket(3, "mgmt1/1/1", speed=1000), *(socket(12 + row, f"ethernet1/1/{row}") for row in range(1, 5)), socket(50, "vlan1", 135), socket(60, "port-channel1", GROUP),
        here(1, "mgmt1/1/1"), *(here(1 + row, f"ethernet1/1/{row}") for row in range(1, 5)), there(3, "leaf-2", b"\x02\0\0\0\0\xf2", "ethernet1/1/2"),
        column(f"{base}2.1.1.4", {1: 1, 2: 6}), column(f"{base}2.2.1.4", {1: 1}), column(f"{base}2.3.1.7", {"1.1.1": 1, "1.2.1": 2}), column(f"{base}1.3.1.11", {1: 31}),
        number="674.11000.5000.100.2.1.99", descr="Dell EMC Networking OS10 Enterprise.\r\nOS Version: 10.5.2.0\r\nSystem Type: T4128F-ON", name="leaf-1",
    )


def ups(number=f"{NOBODY}.2", descr="Example Online 3000", **changed):
    """A UPS that knows only the standard."""
    said = {
        "1.1.0": "Example", "1.2.0": "Online 3000", "1.3.0": "2.10", "2.1.0": 2, "2.2.0": 0, "2.3.0": 45, "2.4.0": 98, "2.7.0": 24, "3.3.1.3.1": 231, "4.1.0": 3, "4.4.1.2.1": 230, "4.4.1.4.1": 900, "4.4.1.5.1": 31, "6.1.0": 0, "7.3.0": 1,
    }
    said.update({key.removeprefix("_").replace("_", "."): value for key, value in changed.items()})
    return {**system(number, descr, "ups-1"), **{f"{RFC1628}{key}": value for key, value in said.items()}}


def alarm(number):
    return Number(f"{RFC1628}6.3.{number}")


APC = f"{MAKER}318.1.1."


def apc_ups(**changed):
    said = {
        "1.1.1.0": "Example-UPS 3000", "1.1.2.0": "upper", "1.2.1.0": "UPS 09.8", "1.2.3.0": "TST1", "2.1.1.0": 2, "2.1.2.0": 0, "2.2.1.0": 99, "2.2.2.0": 30, "2.2.3.0": 180_000, "2.2.4.0": 1, "2.3.1.0": 987, "2.3.2.0": 296, "4.1.1.0": 2,
        "4.2.3.0": 35, "4.2.8.0": 1010, "4.3.3.0": 354, "7.2.3.0": 1, "8.1.0": 1, "11.1.1.0": "0001010000000000001" + "0" * 45,
    }
    said.update({key.removeprefix("_").replace("_", "."): value for key, value in changed.items()})
    return {**system("318.1.3.99", "APC Web/SNMP Management Card (test)", "ups-a"), **{f"{APC}1.{key}": value for key, value in said.items()}}


def apc_pdu():
    """A power unit with three phases, the second one without any load, and two banks."""
    base = f"{APC}26."
    return {
        **system("318.1.3.98", "APC Web/SNMP Management Card (test)", "pdu-a"), **column(f"{base}2.1.3", ["upper left"]), **column(f"{base}2.1.6", ["v6.8.0"]), **column(f"{base}2.1.8", ["AP9999"]), **column(f"{base}2.1.9", ["TST2"]),
        **column(f"{base}4.3.1.5", [114]), **column(f"{base}6.3.1.5", [49, 0, 151]), **column(f"{base}6.3.1.4", [2, 1, 3]), **column(f"{base}6.1.1.7", [16, 16, 16]),
        **column(f"{base}8.3.1.5", [49, 151]), **column(f"{base}8.3.1.4", [2, 2]), **column(f"{base}8.1.1.7", [16, 16]), **column(f"{base}4.3.1.13", [1]), **column(f"{base}4.3.1.14", [2]), **column(f"{base}9.2.3.1.5", [2, 2, 1]),
    }


def old_apc_pdu():
    """The first ones of APC: phases and banks stand in one table, and the limits of both elsewhere."""
    base = f"{APC}12."
    return {
        **system("318.1.3.97", "APC Web/SNMP Management Card (test)", "pdu-b"), f"{base}1.3.0": "v3.7.3", f"{base}1.5.0": "AP7999", f"{base}1.6.0": "TST3", f"{base}1.16.0": 640,
        **column(f"{base}2.3.1.1.2", [140, 100, 40]), **column(f"{base}2.3.1.1.3", [1, 1, 1]), **column(f"{base}2.3.1.1.4", [1, 1, 1]), **column(f"{base}2.3.1.1.5", [0, 1, 2]), **column(f"{base}2.2.1.1.4", [32]), **column(f"{base}2.4.1.1.4", [16, 12]),
        f"{base}4.1.1.0": 1, f"{base}4.1.2.0": 1, **column(f"{base}3.5.1.1.4", [1, 1, 2]),
    }


def enlogic(state=0):
    """Three phases, of which the second one is not there. Its breakers are a list for the largest model."""
    base = f"{MAKER}38446.1."
    return {
        **system("38446.1", "Example PDU", "pdu-c"), **column(f"{base}1.2.1.10", ["EN2999"]), **column(f"{base}2.4.1.4", [900, 200]), **column(f"{base}3.4.1.5", {"1.1": 277, "1.2": 0, "1.3": 318}),
        **column(f"{base}3.2.1.6", {"1.1": 2400, "1.2": 2400, "1.3": 2400}), **column(f"{base}3.4.1.3", {"1.1": 5, "1.2": state, "1.3": 5}), **column(f"{base}4.4.1.5", {"1.1": 277, "1.2": 318, "1.3": 0}),
        **column(f"{base}4.2.1.7", {"1.1": 1600, "1.2": 1600, "1.3": 0}), **column(f"{base}4.4.1.4", {"1.1": 5, "1.2": 6, "1.3": 0}), **column(f"{base}4.4.1.3", {"1.1": "B1", "1.2": "B2", "1.3": ""}),
    }


def apc_ats(**changed):
    said = {"1.2.0": "v3.0.9", "1.5.0": "AP4999", "1.6.0": "TST4", "5.1.2.0": 1, "5.1.3.0": 2, "5.1.4.0": 2, "5.1.5.0": 2, "5.1.6.0": 2, "5.1.10.0": 2, "5.1.12.0": 2, "5.1.13.0": 2, "5.4.5.1.3.1": 1, "5.4.5.1.4.1": 36, "5.4.5.1.5.1": 2}
    said.update({key.removeprefix("_").replace("_", "."): value for key, value in changed.items()})
    return {**system("318.1.3.96", "APC Web/SNMP Management Card (test)", "ats-1"), **{f"{APC}8.{key}": value for key, value in said.items()}}


MADE_UP = {
    "a switch with the standards": lambda: leaf(3), "a switch like one of Cisco": cisco, "Broadcom, new": lambda: broadcom(True), "Broadcom, old": lambda: broadcom(False), "OS10": os10, "a UPS with the standard": ups, "a UPS of APC": apc_ups,
    "phases and banks": apc_pdu, "phases and banks in one table": old_apc_pdu, "an empty phase": enlogic, "two sources": apc_ats,
}


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


class SmallThings(unittest.TestCase):
    def test_a_number_may_come_as_a_text_with_its_unit(self):
        for said, meant in ((230, 230.0), (b"230", 230.0), (b" 12.5 A", 12.5), (b"45%\0", 45.0), (b"-7.25", -7.25), (b"+3", 3.0), (21.5, 21.5), (b"0", 0.0)):
            self.assertEqual(gear.amount(said), meant, said)
        for said in (None, b"", b"n/a", b"12:30", b"1,5", b"3 phases", "1.3.6.1", math.nan, math.inf, -math.inf, b"1" * 19):
            self.assertIsNone(gear.amount(said), said)

    def test_a_large_counter_keeps_every_digit(self):
        self.assertEqual((gear.whole(2**64 - 1), gear.whole(b"12.9"), gear.whole(-1.5), gear.whole(b"x")), (2**64 - 1, 12, -1, None))

    def test_a_text_becomes_one_short_line(self):
        for said, meant in ((b"  leaf\r\n01 \x07", "leaf 01"), (b"Rack 3\0old", "Rack 3"), ("서버실 2층".encode(), "서버실 2층"), ("서버실 2층".encode("cp949"), "서버실 2층"), (b"caf\xe9", "café"), (17, "17"), (None, ""), (b"a" * 100, "a" * 80)):
            self.assertEqual(gear.words(said), meant)
        self.assertEqual(gear.words(b"spine-01", 5), "spine")

    def test_a_text_that_says_nothing_is_empty(self):
        for said in (b"", b"Unknown", b"N/A", b"none", b"not set", b"Not Specified", b"---", b"0000", b"default", b"<private>", b" . "):
            self.assertEqual(gear.words(said), "", said)

    def test_a_card_has_an_address_unless_it_is_all_zeros(self):
        self.assertEqual((gear.mac(NODE01), gear.mac(bytes(6)), gear.mac(b"leaf"), gear.mac(None), gear.mac(17)), ("0200000000a1", "", "", "", ""))

    def test_a_part_keeps_its_number_when_the_one_before_it_is_pulled_out(self):
        self.assertEqual([gear.numbered(row) for row in ("1", "2", "1.1.2", "2.1.1", "1.1", "0", "1.0")], ["1", "2", "2", "2-1-1", "1", "0", "0"])

    def test_rows_are_counted_by_their_numbers_and_not_by_their_letters(self):
        rows = {"10": 1, "9": 1, "1.2": 1}
        self.assertEqual(gear.names_of(gear.Once(Device({})), rows, "", "팬", "팬 "), {"1.2": "팬 1", "9": "팬 2", "10": "팬 3"})
        self.assertEqual(gear.names_of(gear.Once(Device({})), {"7": 1}, "", "팬", "팬 "), {"7": "팬"})

    def test_a_list_can_have_one_name_for_all(self):
        self.assertEqual(gear.names_of(gear.Once(Device({})), {"1": 1}, "=내부 전원", "x", "x "), {"1": "내부 전원"})
        self.assertEqual(gear.names_of(gear.Once(Device({})), {"1": 1, "2": 1}, "=내부 전원", "x", "x "), {"1": "내부 전원 1", "2": "내부 전원 2"})

    def test_a_name_may_stand_with_a_shorter_number(self):
        device = Device(column("1.3.9.1", {"1.1": "C1", "2": "Fan Tray 0 @ 0/0/*", "3": "unknown"}))
        self.assertEqual(gear.names_of(gear.Once(device), ["1.1.1", "2.4", "3"], "1.3.9.1", "팬", "팬 "), {"1.1.1": "C1", "2.4": "Fan Tray 0", "3": "팬 3"})

    def test_which_lines_of_a_list_are_meant(self):
        device = Device({**column("1.3.9.1", {"1.1": 1, "1.2": 2, "2": 3, "2.1": 4}), **column("1.3.9.2", {"1.1": 7, "1.2": Number("1.3.6.1.4.1.9999.6"), "2": 6})})
        ask, state = gear.Once(device), gear_makers.State("fan", "1.3.9.1", {})
        self.assertEqual(gear.the_rows(ask, state), {"1.1": 1, "1.2": 2, "2": 3, "2.1": 4})
        self.assertEqual(gear.the_rows(ask, state._replace(ends=".1")), {"1.1": 1, "2.1": 4})
        self.assertEqual(gear.the_rows(ask, state._replace(deep=1)), {"2": 3})
        self.assertEqual(gear.the_rows(ask, state._replace(only=("1.3.9.2", gear_makers.some(6)))), {"1.2": 2, "2": 3})  # Some say with an object what a part is.

    def test_the_lists_of_a_model_can_lie_below_its_own_number(self):
        maker = gear_makers.Maker(("259",), "switch", (gear_makers.Either((gear_makers.State("fan", f"{gear_makers.THIS}.1", {}, f"{gear_makers.THIS}.2"),)), gear_makers.Measure("temperature", f"{gear_makers.THIS}.3", state=f"{gear_makers.THIS}.4")))
        either, measure = gear.for_model(maker, "1.3.6.1.4.1.259.7").things
        self.assertEqual((either.several[0].oid, either.several[0].name, measure.oid, measure.state), tuple(f"1.3.6.1.4.1.259.7.{end}" for end in (1, 2, 3, 4)))


class Questions(unittest.TestCase):
    """Every question goes over the network, and a small card for a UPS needs its time for each."""

    def test_nothing_is_asked_twice(self):
        device = Device({"1.3.1.0": 1, "1.3.2.0": 2, "1.3.4.1": 3})
        ask = gear.Once(device)
        self.assertEqual((ask.get("1.3.1.0", "1.3.3.0"), ask.get("1.3.3.0", "1.3.1.0", "1.3.2.0")), ({"1.3.1.0": 1}, {"1.3.1.0": 1, "1.3.2.0": 2}))
        self.assertEqual((ask.column("1.3.4"), ask.column("1.3.4"), ask.column("1.3.5"), ask.column("1.3.5")), ({"1": 3}, {"1": 3}, {}, {}))
        self.assertEqual(device.asked, [("1.3.1.0", "1.3.3.0"), ("1.3.2.0",), ("1.3.4",), ("1.3.5",)])

    def test_one_value_and_a_column_are_read_alike(self):
        ask = gear.Once(Device({"1.3.1.0": 5, **column("1.3.2", [6, 7])}))
        self.assertEqual((ask.rows("1.3.1.0"), ask.rows("1.3.2"), ask.rows("1.3.2", ".2"), ask.rows("")), ({"0": 5}, {"1": 6, "2": 7}, {"2": 7}, {}))

    def test_the_single_values_of_a_maker_go_together(self):
        """Some cards for a UPS need half a second for every packet, and this maker has nineteen of these."""
        device = Device(apc_ups())
        gear.from_maker(gear.Once(device), next(maker for maker in gear_makers.MAKERS if maker.kind == "ups" and "318" in maker.numbers))
        self.assertEqual(device.questions(), 1)

    def test_one_question_without_an_answer_does_not_spoil_the_others(self):
        several = [f"1.3.{number}.0" for number in range(1, 21)]
        device = Device({**dict.fromkeys(several, 1), UPTIME: 5}, mute={"1.3.7.0"})
        ask = gear.Once(device)
        self.assertEqual(set(ask.get(*several)), {*several} - {"1.3.7.0"})
        self.assertEqual(ask.mute, {"1.3.7.0"})
        lost = device.lost
        self.assertLess(lost, 5)  # Each of them costs seconds.
        self.assertEqual((ask.get("1.3.7.0"), device.lost), ({}, lost))

    def test_a_device_that_says_nothing_to_one_of_the_questions_can_be_added(self):
        """The real session sends a question three times. A lost one costs six seconds, and the first one twelve. After forty seconds the one who adds the device reads that it gives no answer."""
        for made in (ups, apc_ups):
            for oid in [oid for oid, value in made().items() if oid.endswith(".0") and oid not in {UPTIME, WHAT}]:
                device, limits = Device(made(), mute={oid}), []
                with mock.patch.object(snmp, "Session", side_effect=lambda *_, patience: limits.append(patience) or device):
                    known, _ = gear.first_look("192.0.2.31", snmp.Account(community="tulip"), {})
                self.assertEqual(known["kind"], "ups", oid)
                self.assertLess(6 + 6 * device.lost, limits[0], oid)

    def test_a_table_without_an_answer_is_empty(self):
        ask = gear.Once(Device({**column("1.3.4", [1]), UPTIME: 5}, mute={"1.3.4"}))
        self.assertEqual((ask.column("1.3.4"), ask.column("1.3.4"), ask.mute), ({}, {}, {"1.3.4"}))

    def test_a_device_that_went_away_is_not_one_that_knows_nothing(self):
        for trouble in (snmp.Silent("no answer in time"), snmp.Closed("nobody listens there"), snmp.Refused("level")):
            ask = gear.Once(Device({UPTIME: 5}, trouble=trouble))
            with self.assertRaises(type(trouble)):
                ask.get("1.3.1.0", "1.3.2.0")
            with self.assertRaises(type(trouble)):
                ask.column("1.3.4")
            self.assertEqual(ask.mute, set())

    def test_what_a_device_never_answers_is_not_asked_at_every_look(self):
        """Each of these costs some seconds, and a UPS has to be asked again in half a minute. With three of them no look would ever come to its end."""
        device = Device(apc_ups(), mute={f"{APC}1.2.3.2.0", f"{APC}1.4.2.8.0"})
        clock = types.SimpleNamespace(now=1000.0)
        clock.time, clock.monotonic = (lambda: NOW + clock.now), (lambda: clock.now)
        lost = []
        with mock.patch.object(gear, "time", clock):
            devices = gear.Devices(session=lambda address, account, patience: device)
            for _ in range(3):
                before, clock.now = device.lost, clock.now + 100
                for thread in devices.look([gear.Asked("ups-a", "192.0.2.31", snmp.Account(community="tulip"))]):
                    thread.join(10)
                lost.append(device.lost - before)
            row, = devices.rows()
        self.assertEqual((row["reach"], row["source"], row["load"]), ("ok", "mains", 35.4))
        self.assertGreater(lost[0], 0)
        self.assertEqual(lost[1:], [0, 0])

    def test_somebody_who_adds_a_device_does_not_wait_for_ever(self):
        device, asked = Device(ups()), []

        def session(address, account, **values):
            asked.append((address, account.community, values))
            return device

        with mock.patch.object(snmp, "Session", session):
            known, report = gear.first_look("192.0.2.31", snmp.Account(community="tulip"), {})
        self.assertEqual((known["kind"], report["source"], report["kind"], device.closed), ("ups", "mains", "ups", True))
        (address, community, values), = asked
        self.assertEqual((address, community), ("192.0.2.31", "tulip"))
        self.assertLessEqual(values["patience"], 90)


# ---------------------------------------------------------------------------
# Switches: the ports
# ---------------------------------------------------------------------------


class Sockets(unittest.TestCase):
    def test_only_what_somebody_can_put_a_cable_into_is_a_port(self):
        rows = switch(
            *(socket(row, f"Ethernet1/{row}") for row in range(1, 49)), socket(100, "mgmt0", speed=1000), socket(200, "Vlan10", VIRTUAL), socket(201, "Vlan20", VLAN), socket(202, "port-channel1", GROUP), socket(203, "loopback0", LOOPBACK),
            # Many devices call these Ethernet as well.
            *(socket(300 + count, name) for count, name in enumerate(("Po1", "bond0", "vlan100", "br0", "docker0", "lag 3", "Trk1", "NULL0", "CPU Interface: 0/5/1"))),
        )
        known, report = read(rows)
        self.assertEqual([port["name"] for port in known["ports"].values()], [*(f"Ethernet1/{row}" for row in range(1, 49)), "mgmt0"])
        self.assertEqual([port["name"] for port in known["ports"].values() if port.get("management")], ["mgmt0"])
        self.assertEqual((known["kind"], len(report["ports"]), {port["state"] for port in report["ports"].values()}), ("switch", 49, {"up"}))

    def test_the_sockets_of_many_makers(self):
        for name in (
            "1", "25", "A1", "B24", "Gi1/0/1", "Te1/1/4", "Hu1/0/49", "Twe1/0/1", "Eth1/1", "Ethernet1", "ethernet1/1/1", "1/1/1", "0/1", "1/0/48", "swp1", "swp1s0", "xe-0/0/1", "ge-0/0/47", "et-0/0/48", "GigabitEthernet0/0/1", "XGigabitEthernet0/0/1",
            "40GE0/0/1", "Ten-GigabitEthernet1/0/49", "TenGigabitEthernet 1/1/1", "ether1", "sfp-sfpplus1", "Port1", "gi1", "mgmt0", "Management1", "em0", "eth0", "1:1", "port1.0.1", "Slot: 0 Port: 1 Gigabit - Level", "Unit: 1 Slot: 0 Port: 1 10G - Level",
        ):
            self.assertTrue(gear.is_port(ETHERNET, name), name)
        for name in (
            "Vlan1", "vl10", "Po1", "port-channel10", "Port-Channel1", "PortChannel0001", "Bridge-Aggregation1", "lag1", "lag 1", "Trk1", "trunk 2", "bond0", "br0", "bridge", "docker0", "veth12ab", "lo", "lo0", "Loopback0", "tun0", "gre0", "sit0", "ae0", "irb",
            "vlan.100", "NULL0", "cpu", "nve1", "vxlan", "stack-port", "console", "ch1", "vme", "bme0", "peerlink.4094", "dummy0", "wlan0",
        ):
            self.assertFalse(gear.is_port(ETHERNET, name), name)
        self.assertEqual([gear.is_port(kind, "1/1") for kind in (FIBRE, INFINIBAND, VIRTUAL, VLAN, GROUP, None)], [True, True, False, False, False, False])

    def test_the_sockets_for_the_management_stand_by_themselves(self):
        for name in ("mgmt0", "Management1", "ManagementEthernet 1/1", "mgmt1/1/1", "OOB", "Out of band", "M-GigabitEthernet0/0/0", "MEth0/0/1", "me0", "em0", "fxp0", "eth0", "Gi0", "GigabitEthernet0", "Fa0"):
            known, _ = read(switch(socket(1, "1/1"), socket(2, name)))
            self.assertTrue(known["ports"]["2"].get("management"), name)
            self.assertNotIn("management", known["ports"]["1"])

    def test_the_first_of_all_is_for_the_management_only_in_front_of_a_stack(self):
        self.assertEqual([port.get("management") for port in read(cisco())[0]["ports"].values()], [None] * 4 + [True])
        small = switch(*(socket(row, f"Gi0/{row}") for row in range(4)))
        self.assertEqual([port.get("management") for port in read(small)[0]["ports"].values()], [None] * 4)

    def test_a_port_has_the_short_name_and_the_note_of_somebody(self):
        rows = switch(
            socket(1, "Gi1/0/1", long="GigabitEthernet1/0/1", note="node01 left"), socket(2, "Gi1/0/2", long="GigabitEthernet1/0/2", note="GigabitEthernet1/0/2"), socket(3, "", long="Port 3"),
            {**socket(4, "", long=""), f"{IF}2.4": None}, socket(5, "Gi1/0/5", FIBRE, note="Gi1/0/5"), socket(6, "IB1/6", INFINIBAND),
        )
        self.assertEqual([(port["name"], port["note"], port["type"]) for port in read(rows)[0]["ports"].values()], [
            ("Gi1/0/1", "node01 left", "ethernet"), ("Gi1/0/2", "", "ethernet"), ("Port 3", "", "ethernet"), ("#4", "", "ethernet"), ("Gi1/0/5", "", "fibre"), ("IB1/6", "", "infiniband"),
        ])

    def test_how_a_port_can_be(self):
        cases = [(UP, 1, "up"), (DOWN, 1, "down"), (DOWN, 2, "off"), (UP, 2, "off"), (DORMANT, 1, "down"), (LOWER_DOWN, 1, "down"), (ABSENT, 1, "empty"), (TESTING, 1, "unknown"), (UNSURE, 1, "unknown")]
        _, report = read(switch(*(socket(row, f"1/{row}", state=state, wanted=wanted) for row, (state, wanted, _) in enumerate(cases, 1))))
        self.assertEqual([port["state"] for port in report["ports"].values()], [state for _, _, state in cases])
        # The speed of a port without a cable is only the one that it could have.
        self.assertEqual([port["speed"] for port in report["ports"].values()], [25_000_000_000] + [None] * 8)

    def test_the_speed_comes_from_the_newer_list_or_from_the_old_one(self):
        self.assertEqual([port["speed"] for port in read(switch(socket(1, "1", speed=400_000), socket(2, "2", speed=0)))[1]["ports"].values()], [400_000_000_000, None])
        old = switch(socket(1, "1", speed=0), socket(2, "2", speed=0), {f"{IF}5.1": 1_000_000_000, f"{IF}5.2": 4_294_967_295})  # The last one means: faster than this list can tell.
        self.assertEqual([port["speed"] for port in read(old)[1]["ports"].values()], [1_000_000_000, None])

    def test_since_when_a_port_is_as_it_is(self):
        ticks = 10 * DAY * 100
        rows = switch(socket(1, "1", changed=9 * DAY * 100), socket(2, "2", changed=0), socket(3, "3", changed=ticks + 5), uptime=ticks)
        self.assertEqual([port["since"] for port in read(rows)[1]["ports"].values()], [NOW - DAY, None, None])

    def an_old_switch(self, pulled):
        """It runs for 750 days. Its clock and the times of its ports started again after 497, and only the clock of SNMP version 3 did not."""
        ticks = 750 * DAY * 100
        return {
            **switch(*(socket(row, f"1/{row}") for row in range(1, 4)), socket(4, "1/4", state=DOWN if pulled else UP, changed=(ticks - HOUR * 100) % 2**32 if pulled else 6000), here(4, "1/4"), there(4, "node01")),
            UPTIME: ticks % 2**32, SECONDS: 750 * DAY,
        }

    def test_a_switch_that_runs_for_years_knows_when_a_port_changed(self):
        _, report = read(self.an_old_switch(True))
        self.assertEqual((report["uptime"], report["started"]), (750 * DAY * 100, NOW - 750 * DAY))
        self.assertAlmostEqual(report["ports"]["4"]["since"], NOW - HOUR, delta=1)

    def test_a_cable_that_is_pulled_out_of_a_switch_that_runs_for_years_is_told(self):
        memory = gear.Memory()
        before = gear.judge(read(self.an_old_switch(False))[1], memory, NOW - DAY)
        self.assertEqual({port["level"] for port in before["ports"].values()}, {"ok"})
        after = gear.judge(read(self.an_old_switch(True))[1], memory, NOW)
        self.assertEqual((after["ports"]["4"]["level"], after["ports"]["4"]["what"]), ("bad", "연결 끊김"))

    def test_a_port_that_was_left_out_this_time_is_unknown(self):
        known, _ = read(leaf())
        rows = leaf()
        del rows[f"{IF}8.2"]
        report = gear.look(gear.Once(Device(rows)), known, NOW)
        self.assertEqual([port["state"] for port in report["ports"].values()], ["up", "unknown", "up", "up", "up", "up", "up", "down", "up"])
        self.assertNotIn("2", report["counters"])

    def test_the_counters_say_whether_they_are_the_wide_ones(self):
        wide = switch(socket(1, "1", into=5_000_000_000, out=7), {f"{IF}14.1": 3, f"{IF}20.1": 4, f"{IFX}7.1": 5, f"{IFX}11.1": 6})
        self.assertEqual(read(wide)[1]["counters"], {"1": (1, 5_000_000_000, 7, 3, 4, 5, 6)})
        small = {oid: value for oid, value in switch(socket(1, "1"), {f"{IF}10.1": 50, f"{IF}16.1": 60}).items() if not oid.startswith((f"{IFX}6.", f"{IFX}10."))}
        self.assertEqual(read(small)[1]["counters"], {"1": (0, 50, 60, -1, -1, -1, -1)})

    def test_the_socket_of_a_card_is_not_shown_at_a_ups(self):
        known, report = read({**ups(), **socket(1, "eth0"), **socket(2, "eth1"), **socket(3, "p1"), **socket(4, "p2"), **socket(5, "p3")})
        self.assertEqual((known["kind"], known["ports"], report["ports"]), ("ups", {}, {}))


class Neighbours(unittest.TestCase):
    """Whoever pulls a cable wants to know what was on it. A name at the wrong port is worse than none."""

    def peers(self, *tables, count=6, name="1/{}", first=1, servers=SERVERS):
        sockets = (socket(first + row, name.format(row + 1)) for row in range(count))
        known, report = read(switch(*sockets, *tables), servers)
        self.assertEqual({row: port["peer"] for row, port in report["ports"].items() if "peer" in port}, known["peers"])
        return known["peers"]

    def test_a_neighbour_is_shown_with_its_short_name_and_its_port(self):
        self.assertEqual(self.peers(here(2, "1/2"), there(2, "spine-1.example", bytes.fromhex("0200000000f1"), "Ethernet1/49")), {"2": {"name": "spine-1", "port": "Ethernet1/49"}})

    def test_lldp_counts_the_ports_in_a_way_of_its_own(self):
        """Number three of LLDP is ethernet1/1/2 there. The interface with the number three is the socket for the management."""
        self.assertEqual(read(os10())[0]["peers"], {"14": {"name": "leaf-2", "port": "ethernet1/1/2"}})

    def test_the_long_name_of_a_port_is_understood_too(self):
        sockets = [socket(10 + row, f"Gi1/0/{row}", long=f"GigabitEthernet1/0/{row}") for row in range(1, 4)]
        for told in (here(1, "Gi1/0/3"), here(1, "GigabitEthernet1/0/3"), here(1, bytes(6), "GigabitEthernet1/0/3", kind=3)):
            self.assertEqual(read(switch(*sockets, told, there(1, "leaf-2")))[0]["peers"], {"13": {"name": "leaf-2"}})

    def test_a_note_that_reads_like_another_port_moves_no_neighbour(self):
        """Somebody wrote at port 20 which socket of the wall it goes to: "3"."""
        sockets = [socket(row, str(row), note="3" if row == 20 else "") for row in range(1, 25)]
        self.assertEqual(read(switch(*sockets, *(here(row, str(row)) for row in range(1, 25)), there(3, "node01"), there(20, "node02")))[0]["peers"], {"3": {"name": "node01"}, "20": {"name": "node02"}})

    def test_two_ports_with_the_same_note_are_two_ports(self):
        """LLDP tells the note of a port as its description, and many people write "uplink" at both cables to the switch above."""
        sockets = [socket(512 + row, f"xe-0/0/{row}", note="uplink" if row in {1, 2} else "") for row in range(1, 5)]
        told = [here(512 + row, str(512 + row), "uplink" if row in {1, 2} else f"xe-0/0/{row}", kind=7) for row in range(1, 5)]
        self.assertEqual(read(switch(*sockets, *told, there(513, "spine-1"), there(514, "spine-2")))[0]["peers"], {"513": {"name": "spine-1"}, "514": {"name": "spine-2"}})

    def test_ports_without_a_name_go_by_the_number_of_the_bridge(self):
        bridge = column(BRIDGE_PORT[:-1], {4: 2, 5: 3})
        self.assertEqual(self.peers(here(4, bytes.fromhex("0200000000e4"), kind=3), there(4, "leaf-2"), bridge), {"2": {"name": "leaf-2"}})
        self.assertEqual(self.peers(here(4, bytes.fromhex("0200000000e4"), kind=3), there(4, "leaf-2")), {"4": {"name": "leaf-2"}})

    def test_a_server_is_known_by_the_address_of_its_card(self):
        """Many cards speak LLDP by themselves and know no name of the server."""
        for box, port in ((NODE01, b""), (NODE01, NODE01), (bytes.fromhex("0200000000ff"), NODE01)):
            self.assertEqual(self.peers(here(2, "1/2"), there(2, "", box, port, kind=3)), {"2": {"name": "node01"}})
        self.assertEqual(self.peers(here(2, "1/2"), there(2, "localhost", NODE01, NODE01, kind=3)), {"2": {"name": "node01"}})

    def test_an_address_can_be_written_out(self):
        """SONiC, ArubaOS-CX and OS9 of Dell send it as a text."""
        for written in ("02:00:00:00:00:a1", "02:00:00:00:00:A1", "02-00-00-00-00-a1"):
            self.assertEqual(self.peers(here(2, "1/2"), there(2, "", written, written, kind=3)), {"2": {"name": "node01"}}, written)
        # Nor is it the name of a port at the other end.
        self.assertEqual(self.peers(here(2, "1/2"), there(2, "leaf-2", "02:00:00:00:00:f2", "02:00:00:00:00:f2", kind=3)), {"2": {"name": "leaf-2"}})

    def test_the_port_at_the_other_end_may_have_six_letters(self):
        """An address of a network card has six bytes, and "Eth1/1" has six letters."""
        for port in ("Eth1/1", "1/1/17", "Gi0/24", "Ethernet1/1", "7"):
            self.assertEqual(self.peers(here(2, "1/2"), there(2, "leaf-2", b"", port)), {"2": {"name": "leaf-2", "port": port}})

    def test_a_neighbour_without_a_name_is_none(self):
        self.assertEqual(self.peers(here(2, "1/2"), there(2, "", bytes.fromhex("0200000000ff"), "Eth0")), {})
        self.assertEqual(self.peers(there(77, "leaf-2")), {})  # At a port that nobody can see.

    def test_an_address_as_a_name_stays_whole(self):
        self.assertEqual(self.peers(here(2, "1/2"), there(2, "192.0.2.77", b"", "")), {"2": {"name": "192.0.2.77"}})

    def test_the_first_of_several_neighbours_at_one_port_counts(self):
        """A telephone with a PC behind it, for example."""
        self.assertEqual(self.peers(here(2, "1/2"), there(2, "phone-7", count=1), there(2, "pc-9", count=2)), {"2": {"name": "phone-7"}})

    def in_the_table(self, *cards, vlan="10", number=5):
        return {f"{ADDRESSES_BY_VLAN if vlan else ADDRESSES}{vlan}{'.' if vlan else ''}{in_decimal(card)}": number for card in cards}

    def test_a_server_that_says_nothing_is_found_in_the_list_of_the_addresses(self):
        bridge = column(BRIDGE_PORT[:-1], {5: 3})
        self.assertEqual(self.peers(self.in_the_table(NODE01), {f"{VLANS}1": 9, f"{VLANS}10": 1}, bridge), {"3": {"name": "node01"}})
        self.assertEqual(self.peers(self.in_the_table(NODE01, vlan=""), bridge), {"3": {"name": "node01"}})
        self.assertEqual(self.peers(self.in_the_table(NODE01), {f"{VLANS}10": 1}), {"5": {"name": "node01"}})  # Without a list of the bridge the number is that of the interface.

    def test_a_switch_may_have_no_list_of_its_vlans(self):
        """The software SONiC, for example, has the addresses by VLAN and nothing else of this part of the standard."""
        self.assertEqual(self.peers(self.in_the_table(NODE01), self.in_the_table(NODE02, vlan="220", number=6)), {"5": {"name": "node01"}, "6": {"name": "node02"}})

    def test_two_servers_behind_one_port_mean_another_switch(self):
        self.assertEqual(self.peers(self.in_the_table(NODE01, NODE02), {f"{VLANS}10": 2}), {"5": {"name": "", "count": 2}})

    def test_a_server_with_two_cables_that_are_one_for_the_switch(self):
        """The addresses are behind the group then, which is no socket. Whoever pulls one of the two cables wants to know whose it is."""
        found, group = {row: {"name": "node01"} for row in ("3", "4")}, {f"{gear.IF}3.100": 161, f"{gear.IFX}1.100": "Po1", f"{gear.IF}8.100": 1, f"{VLANS}10": 1}
        lacp = {**column(gear.IN_GROUP, {3: 100, 4: 100, 5: 0}), **group}
        self.assertEqual(self.peers(self.in_the_table(NODE01, number=100), lacp), found)
        self.assertEqual(self.peers(self.in_the_table(NODE01, number=57), lacp, column(BRIDGE_PORT[:-1], {5: 5, 57: 100})), found)
        self.assertEqual(self.peers(self.in_the_table(NODE01, number=100), {f"{gear.ON_TOP}.100.3": 1, f"{gear.ON_TOP}.100.4": 1, f"{gear.ON_TOP}.0.100": 1, f"{gear.ON_TOP}.3.0": 1}, group), found)
        self.assertEqual(self.peers(self.in_the_table(NODE01, number=100), group), {})  # Nobody says which sockets belong to it.
        self.assertEqual(self.peers(self.in_the_table(NODE01, NODE02, number=100), lacp), {row: {"name": "", "count": 2} for row in ("3", "4")})

    def test_what_a_neighbour_says_counts_more_than_the_list_of_the_addresses(self):
        self.assertEqual(self.peers(self.in_the_table(NODE01), {f"{VLANS}10": 1}, here(5, "1/5"), there(5, "leaf-2")), {"5": {"name": "leaf-2"}})

    def test_a_large_cluster_does_not_ask_for_ever(self):
        servers = {f"02{number:010x}": f"node{number}" for number in range(5000)}
        device = Device(switch(socket(1, "1/1"), column(VLANS[:-1], {number: 1 for number in range(1, 9)})))
        read(device, servers)
        self.assertEqual(sum(len(oids) for oids in device.asked if oids[0].startswith(ADDRESSES_BY_VLAN)), gear.MOST_QUESTIONS)
        self.assertLess(device.questions(), 2 * gear.MOST_QUESTIONS / 20 + 50)

    def test_thousands_of_networks_do_not_fill_the_memory(self):
        """Four thousand networks and five thousand servers are twenty million pairs, and only the first few are asked for."""
        servers = {f"02{number:010x}": f"node{number}" for number in range(5000)}
        device = Device(switch(socket(1, "1/1"), column(VLANS[:-1], {number: 1 for number in range(1, 4001)})))
        began = time.monotonic()
        read(device, servers)
        self.assertLess(time.monotonic() - began, 5)

    def test_a_lost_packet_does_not_make_the_whole_list_of_the_servers_start_again(self):
        """Two hundred packets go there and back for a thousand servers in four networks. One of them can get lost for good."""
        servers = {f"02{number:010x}": f"node{number}" for number in range(1000)}
        rows = switch(socket(1, "1/1"), column(VLANS[:-1], {number: 1 for number in range(1, 5)}), {f"{ADDRESSES_BY_VLAN}2.{in_decimal(bytes.fromhex('0200000001f4'))}": 1})
        device = Device(rows, mute={f"{ADDRESSES_BY_VLAN}3.{in_decimal(bytes.fromhex('020000000111'))}"})
        self.assertEqual(read(device, servers)[0]["peers"], {"1": {"name": "node500"}})
        self.assertLess(device.lost, 3)
        self.assertLess(device.questions(), 350)


# ---------------------------------------------------------------------------
# Switches: fans, power supplies and sensors
# ---------------------------------------------------------------------------


class PartsOfTheStandards(unittest.TestCase):
    def read(self, *tables):
        return read(switch(*(socket(row, f"1/{row}") for row in range(1, 5)), *tables))[1]

    def test_a_value_has_a_scale_and_digits_behind_the_point(self):
        report = self.read(
            sensor(1, "A", CELSIUS, 41), sensor(2, "B", CELSIUS, 415, digits=1), sensor(3, "C", CELSIUS, 41_500, scale=8), sensor(4, "D", WATTS, 12, scale=10), sensor(5, "E", RPM, 8400), sensor(6, "F", HUMIDITY, 45), sensor(7, "G", WATTS, 150, digits=-1),
        )
        self.assertEqual([(one["name"], one["kind"], one["value"], one["unit"], one["level"]) for one in report["parts"]], [
            ("A", "temperature", 41.0, "celsius", "ok"), ("B", "temperature", 41.5, "celsius", "ok"), ("C", "temperature", 41.5, "celsius", "ok"), ("D", "power", 12000.0, "watts", "ok"), ("E", "fan", 8400.0, "rpm", "ok"), ("F", "humidity", 45.0, "percent", "ok"),
            ("G", "power", 1500.0, "watts", "ok"),
        ])

    def test_a_scale_that_makes_no_sense_spoils_nothing(self):
        for scale in (0, -1, 18, 255, 2**31 - 1, 2**32 - 1, -(2**31)):
            report = self.read(sensor(1, "Inlet", CELSIUS, 30, scale=scale), sensor(2, "Outlet", CELSIUS, 40))
            self.assertIn(("Outlet", "ok"), parts_of(report, "temperature"), scale)

    def test_what_belongs_to_a_cable_is_no_part_of_the_switch(self):
        names = ("Ethernet1/1 Transceiver Temperature", "Xcvr12 temp", "SFP-3 temperature", "Port 7 temperature", "Ethernet 3 temperature", "module 2 optics", "DOM temperature 4")
        report = self.read(*(sensor(row, name, CELSIUS, 40) for row, name in enumerate(names, 1)), sensor(90, "Hotspot", CELSIUS, 40))
        self.assertEqual(parts_of(report, "temperature"), [("Hotspot", "ok")])

    def test_a_sensor_that_does_not_work_says_nothing(self):
        report = self.read(sensor(1, "Inlet", CELSIUS, 40, works=2), sensor(2, "Outlet", CELSIUS, 0, works=3), sensor(3, "Fan 1", RPM, 0, works=3), sensor(4, "Fan 2", RPM, 8000))
        self.assertEqual(report["parts"], [gear.part("fan", "Fan 1", "bad"), gear.part("fan", "Fan 2", "ok", value=8000.0, unit="rpm")])

    def test_a_temperature_that_cannot_be_is_none(self):
        self.assertEqual(parts_of(self.read(*(sensor(row, f"T{row}", CELSIUS, value) for row, value in enumerate((0, -40, 150, 65535, 149), 1))), "temperature"), [("T5", "ok")])

    def test_a_sensor_without_a_name_gets_one(self):
        rows = {oid: value for oid, value in sensor(17, "x", CELSIUS, 30).items() if not oid.startswith(ENTITY)}
        self.assertEqual(parts_of(self.read(rows), "temperature"), [("온도 17", "ok")])

    def test_the_limits_of_arista(self):
        limit = f"{MAKER}30065.3.12.1.1.1."
        for value, level in ((599, "ok"), (600, "warn"), (700, "bad")):
            report = self.read(sensor(1, "Inlet", CELSIUS, value, digits=1), {f"{limit}3.1": 600, f"{limit}4.1": 700})
            self.assertEqual(parts_of(report, "temperature"), [("Inlet", level)])
        self.assertEqual((one_part(report, "Inlet")["what"], one_part(report, "Inlet")["why"]), ("온도가 높음", "70°C (한계 70°C)"))
        # A billion means that there is no limit.
        self.assertEqual(parts_of(self.read(sensor(1, "Inlet", CELSIUS, 500, digits=1), {f"{limit}3.1": 10**9, f"{limit}4.1": 10**9}), "temperature"), [("Inlet", "ok")])

    def test_the_limits_of_cisco(self):
        """The sensors are in a list of Cisco itself, and every limit says whether it is passed now."""
        own, limits = f"{MAKER}9.9.91.1.1.1.1.", f"{MAKER}9.9.91.1.2.1.1."
        for passed, level in (((2, 2), "ok"), ((1, 2), "warn"), ((1, 1), "bad"), ((2, 1), "bad")):
            report = self.read(
                thing(21, SENSES, "Sup temperature"), {f"{own}1.21": CELSIUS, f"{own}2.21": 9, f"{own}3.21": 0, f"{own}4.21": 95, f"{own}5.21": 1},
                {f"{limits}2.21.1": 10, f"{limits}2.21.2": 20, f"{limits}4.21.1": 80, f"{limits}4.21.2": 90, f"{limits}5.21.1": passed[0], f"{limits}5.21.2": passed[1]},
            )
            self.assertEqual(parts_of(report, "temperature"), [("Sup temperature", level)], passed)
        # A lower limit that is "passed" by a warm switch is no trouble.
        report = self.read(thing(21, SENSES, "Sup"), {f"{own}1.21": CELSIUS, f"{own}4.21": 30, f"{limits}2.21.1": 20, f"{limits}4.21.1": 90, f"{limits}5.21.1": 1})
        self.assertEqual(parts_of(report, "temperature"), [("Sup", "ok")])

    def test_whether_a_part_works_at_all(self):
        """The alarms are bits: 32 is critical, 16 major, eight minor and four a warning."""
        cases = {1: (3, b"\0", 4, "ok"), 2: (2, b"\0", 4, "bad"), 3: (3, b"\x20", 4, "bad"), 4: (3, b"\x10", 4, "bad"), 5: (3, b"\x08", 4, "warn"), 6: (3, b"\x04", 4, "warn"), 7: (1, b"", 4, "unknown"), 8: (4, None, 4, "unknown"), 9: (2, b"\x20", 2, None)}
        report = self.read(
            *(thing(row, SUPPLY, f"PSU {row}") for row in cases), thing(20, FAN, "Fan"), column(f"{PART_STATE}3", {row: case[0] for row, case in cases.items()} | {20: 3}), column(f"{PART_STATE}5", {row: case[1] for row, case in cases.items()}),
            column(f"{PART_STATE}2", {row: case[2] for row, case in cases.items()}),
        )
        self.assertEqual(parts_of(report, "supply"), [(f"PSU {row}", case[3]) for row, case in cases.items() if case[3]])  # Number nine was switched off by somebody.
        self.assertEqual(parts_of(report, "fan"), [("Fan", "ok")])

    def test_two_parts_with_one_name_are_two(self):
        self.assertEqual(parts_of(self.read(*(sensor(row, "Fan", RPM, 8000) for row in (1, 2, 3))), "fan"), [("Fan", "ok"), ("Fan (2)", "ok"), ("Fan (3)", "ok")])


class SwitchesOfMakers(unittest.TestCase):
    def test_one_that_needs_only_the_standards(self):
        known, report = read(leaf(), SERVERS)
        self.assertEqual((known["kind"], known["about"]["maker"], known["about"]["model"], known["about"]["serial"], known["about"]["firmware"]), ("switch", "Arista", "DCS-TEST-8Y", "TST00000001", "4.30.1F"))
        self.assertEqual((report["called"], report["place"], report["started"]), ("leaf-1.example", "Rack 3", NOW - 100 * DAY))
        self.assertEqual({port["name"]: port["peer"] for port in report["ports"].values() if "peer" in port}, {"Ethernet1": {"name": "spine-1", "port": "Ethernet7"}, "Ethernet2": {"name": "node01"}, "Ethernet3": {"name": "node02"}})
        self.assertEqual([(one["kind"], one["name"], one["level"], one.get("value")) for one in report["parts"]], [("fan", "Fan 1 speed", "ok", 8400.0), ("temperature", "Inlet", "ok", 25.3), ("fan", "Fan 1", "ok", None), ("supply", "PowerSupply1", "bad", None)])

    def test_one_like_those_of_cisco(self):
        known, report = read(cisco())
        self.assertEqual((known["kind"], known["about"]["maker"], known["about"]["model"], known["about"]["firmware"]), ("switch", "Cisco", "WS-T2960-4T", "15.2(7)E3"))
        self.assertEqual((known["about"]["serial"], known["about"]["serials"]), ("TST0000000A", ["TST0000000B"]))  # Two in a stack.
        self.assertEqual(parts_of(report, "fan"), [("Switch 1 - Fan 1", "ok"), ("Switch 1 - Fan 2", "bad")])  # And not a third one from the standard.
        self.assertEqual(parts_of(report, "supply"), [("Switch 1 - Power Supply A", "ok"), ("Switch 1 - Power Supply B", "empty")])
        self.assertEqual(parts_of(report, "temperature"), [("Switch 1 - Inlet", "ok"), ("Switch 1 - Hotspot", "warn")])

    def test_the_larger_ones_of_cisco_have_another_list(self):
        """It has a line for every module as well, so what a line is stands in the list of all parts."""
        rows = switch(
            *(socket(row, f"Ethernet1/{row}") for row in range(1, 5)), thing(22, MODULE, "Module-1"), thing(470, SUPPLY, "PowerSupply-1"), thing(471, SUPPLY, "PowerSupply-2"), thing(534, FAN, "Fan Module-1"),
            column(f"{MAKER}9.9.117.1.1.2.1.2", {22: 2, 470: 2, 471: 8}), column(f"{MAKER}9.9.117.1.4.1.1.1", {534: 4}), number="9.12.3.1.3.9999", descr="Cisco NX-OS(tm) nxos.test, Software (nxos), Version 10.3(4), RELEASE SOFTWARE",
        )
        _, report = read(rows)
        self.assertEqual((parts_of(report, "supply"), parts_of(report, "fan")), ([("PowerSupply-1", "ok"), ("PowerSupply-2", "bad")], [("Fan Module-1", "warn")]))

    def test_the_same_parts_in_two_lists_are_told_once(self):
        both = {**cisco(), **column(f"{MAKER}9.9.117.1.4.1.1.1", {1006: 2, 1007: 3})}
        self.assertEqual(len(parts_of(read(both)[1], "fan")), 2)
        # The list that says nothing about any of them gives way to the other.
        silent = {**both, **column(f"{ENVMON}4.1.3", {1006: 5, 1007: 77})}
        self.assertEqual([level for _, level in parts_of(read(silent)[1], "fan")], ["ok", "bad"])

    def test_the_old_and_the_new_numbers_of_broadcom(self):
        """Two meant "broken" in the old lists, and means "works" in the new ones."""
        for new in (True, False):
            known, report = read(broadcom(new))
            self.assertEqual((known["kind"], known["about"]["maker"], known["about"]["model"], known["about"]["firmware"]), ("switch", "NETGEAR", "T4300-4X", "14.0.2.10"))
            self.assertEqual((parts_of(report, "fan"), parts_of(report, "supply")), ([("팬 0", "ok"), ("팬 1", "bad")], [("전원 장치 0", "ok"), ("전원 장치 1", "empty")]), new)
            self.assertEqual([(one["name"], one["value"], one["level"]) for one in report["parts"] if one["kind"] == "temperature"], [("온도", 41.0, "ok")])
            self.assertEqual([port["name"] for port in report["ports"].values()], ["0/1", "0/2", "0/3", "0/4"])

    def test_one_with_the_system_of_dell(self):
        known, report = read(os10())
        self.assertEqual((known["kind"], known["about"]["maker"], known["about"]["model"], known["about"]["firmware"]), ("switch", "Dell", "T4128F-ON", "10.5.2.0"))
        self.assertEqual((parts_of(report, "supply"), parts_of(report, "fan"), parts_of(report, "temperature")), ([("전원 장치 1", "ok"), ("전원 장치 2", "empty")], [("팬 1", "ok"), ("팬 2-1", "bad")], [("온도", "ok")]))
        self.assertEqual([(port["name"], port.get("management")) for port in report["ports"].values()], [("mgmt1/1/1", True), *((f"ethernet1/1/{row}", None) for row in range(1, 5))])

    def test_an_older_one_of_dell_says_first_what_kind_of_unit_it_is(self):
        base = f"{MAKER}6027.3.26.1.4."
        _, report = read(switch(*(socket(row, f"TenGigabitEthernet 1/{row}") for row in range(1, 5)), column(f"{base}6.1.4", {"2.1.1": 1, "2.1.2": 2, "2.2.1": 3}), column(f"{base}7.1.4", {"2.1.1": 1}), number="6027.1.3.99"))
        self.assertEqual((parts_of(report, "supply"), parts_of(report, "fan")), ([("전원 장치 1", "ok"), ("전원 장치 2", "bad"), ("전원 장치 2-1", "empty")], [("팬 1", "ok")]))

    def test_the_lists_of_edgecore_lie_below_the_number_of_the_model(self):
        for number in ("259.10.1.99", "259.10.1.99.101"):
            base = f"{MAKER}259.10.1.99.1.1."
            rows = switch(
                *(socket(row, f"Port{row}") for row in range(1, 5)), column(f"{base}9.1.3", {"1.1": 1, "1.2": 2}), column(f"{base}6.1.3", {"1.1": 2, "1.2": 1}), column(f"{base}11.1.3", {"1.1": 40}), {f"{base}4.0": 4}, number=number, descr="ECS9999-4T",
            )
            known, report = read(rows)
            self.assertEqual((known["about"]["maker"], known["about"]["model"], len(known["makers"])), ("Edgecore", "ECS9999-4T", 1))
            self.assertEqual([(one["name"], one["level"]) for one in report["parts"]], [("팬 1", "ok"), ("팬 2", "bad"), ("전원 장치 1", "ok"), ("전원 장치 2", "empty"), ("온도", "ok"), ("본체", "warn")])

    def test_juniper_says_with_the_first_number_what_a_part_is(self):
        base = f"{MAKER}2636.3.1.13.1."
        names = {"2.1.0.0": "Power Supply 0 @ 0/0/*", "2.2.0.0": "Power Supply 1 @ 0/1/*", "4.1.1.0": "Fan Tray 0 @ 0/0/*", "9.1.0.0": "Routing Engine 0", "7.1.0.0": "FPC: TEST @ 0/*/*"}
        rows = switch(
            *(socket(row, f"xe-0/0/{row}") for row in range(4)), column(f"{base}5", names), column(f"{base}6", {"2.1.0.0": 2, "2.2.0.0": 6, "4.1.1.0": 2, "9.1.0.0": 2, "7.1.0.0": 2}), column(f"{base}7", {"2.1.0.0": 0, "4.1.1.0": 0, "9.1.0.0": 44, "7.1.0.0": 31}),
            number="2636.1.1.1.4.9999", descr="Juniper Networks, Inc. tst5100-4x Ethernet Switch, kernel JUNOS 21.4R3.15, Build date: today",
        )
        known, report = read(rows)
        self.assertEqual((known["about"]["maker"], known["about"]["model"], known["about"]["firmware"]), ("Juniper", "tst5100-4x", "21.4R3.15"))
        self.assertEqual((parts_of(report, "supply"), parts_of(report, "fan")), ([("Power Supply 0", "ok"), ("Power Supply 1", "bad")], [("Fan Tray 0", "ok")]))
        self.assertEqual([(one["name"], one["value"]) for one in report["parts"] if one["kind"] == "temperature"], [("FPC: TEST", 31.0), ("Routing Engine 0", 44.0)])

    def test_hpe_takes_the_names_from_the_list_of_all_parts(self):
        base = f"{MAKER}25506.2.6.1.1.1.1."
        rows = switch(
            *(socket(row, f"Ten-GigabitEthernet1/0/{row}") for row in range(1, 5)), thing(20, FAN, "Fan 1"), thing(21, SUPPLY, "PSU 1"), thing(22, SUPPLY, "PSU 2"), thing(30, MODULE, "Board"), column(f"{base}19", {20: 41, 21: 2, 22: 51, 30: 2}),
            column(f"{base}12", {20: 65535, 21: 0, 30: 46}), column(f"{base}13", {30: 45}), column(f"{base}17", {30: 60}), number="25506.11.1.9999",
        )
        _, report = read(rows)
        self.assertEqual((parts_of(report, "fan"), parts_of(report, "supply"), parts_of(report, "temperature")), ([("Fan 1", "bad")], [("PSU 1", "ok"), ("PSU 2", "bad")], [("Board", "warn")]))
        self.assertEqual(one_part(report, "Board")["why"], "46°C (한계 45°C)")

    def test_open_systems_put_the_maker_in_front_of_the_model(self):
        rows = switch(
            *(socket(row, f"Ethernet{row}") for row in range(4)), column(f"{MAKER}9.9.117.1.1.2.1.2", {1: 2, 2: 8, 3: 7}), number="8072.3.2.10",
            descr="SONiC Software Version: SONiC.202305.1 - HwSku: DellEMC-T5248f-P-25G - Distribution: Debian 11.8 - Kernel: 5.10.0",
        )
        known, report = read(rows)
        self.assertEqual((known["about"]["maker"], known["about"]["model"], known["about"]["firmware"]), ("Dell", "T5248f-P-25G", "SONiC.202305.1"))
        self.assertEqual(parts_of(report, "supply"), [("전원 장치 1", "ok"), ("전원 장치 2", "empty"), ("전원 장치 3", "bad")])

    def test_what_a_device_writes_about_itself(self):
        for number, descr, expected in (
            ("2636.1.1.1.4.1", "Juniper Networks, Inc. tst3400-24t internet router, kernel JUNOS 12.3R12.4 #0", ("Juniper", "tst3400-24t", "12.3R12.4")),
            ("2011.2.23.999", "T5720-28X-LI-AC\r\nHuawei Versatile Routing Platform Software\r\nVRP (R) software, Version 5.170 (T5720 V200R010C00SPC600)", ("Huawei", "T5720-28X-LI-AC", "5.170")),
            ("6027.1.3.99", "Dell Networking OS\r\nOperating System Version: 2.0\r\nApplication Software Version: 9.14(2.4)\r\nSeries: T9100-ON\r\n", ("Dell", "T9100-ON", "9.14(2.4)")),
            ("11.2.3.7.11.999", "Aruba JL999A 2930T-24G Switch, revision WC.16.11.0003, ROM WC.16.01.0006", ("HP", "Aruba JL999A 2930T-24G Switch", "WC.16.11.0003")),
            (f"{NOBODY}.1", "Linux box 5.15.0 #1 SMP x86_64", (None, None, None)), (f"{NOBODY}.1", "", (None, None, None)),
        ):
            about = read(switch(*(socket(row, f"1/{row}") for row in range(1, 5)), number=number, descr=descr))[0]["about"]
            self.assertEqual((about.get("maker"), about.get("model"), about.get("firmware")), expected, descr)

    def test_what_is_no_switch_is_some_device(self):
        """A device with one or two sockets, such as a storage or the management of a server."""
        known, report = read(switch(socket(1, "e0a"), socket(2, "e0b", state=DOWN), number=f"{NOBODY}.5", descr="Example filer"))
        self.assertEqual((known["kind"], [port["state"] for port in report["ports"].values()]), ("other", ["up", "down"]))
        self.assertEqual(read({})[1]["kind"], "other")  # It answers, and says nothing about itself.


# ---------------------------------------------------------------------------
# UPS
# ---------------------------------------------------------------------------


class Ups(unittest.TestCase):
    def test_one_that_knows_only_the_standard(self):
        known, report = read(ups())
        self.assertEqual((known["kind"], known["standard"], known["makers"], known["plain"], known["about"]["maker"], known["about"]["model"], known["about"]["firmware"]), ("ups", True, [], False, "Example", "Online 3000", "2.10"))
        self.assertEqual({key: report[key] for key in ("source", "battery", "charge", "minutes", "load", "watts", "heat", "volts_in", "volts_out", "tested")}, {
            "source": "mains", "battery": "ok", "charge": 98, "minutes": 45, "load": 31, "watts": 900, "heat": 24, "volts_in": [231], "volts_out": [230], "tested": "ok",
        })
        self.assertEqual((judged(ups())["level"], report["called"]), ("ok", "ups-1"))

    def test_when_the_power_is_gone(self):
        report = judged(ups(_4_1_0=5, _2_2_0=95, _2_3_0=22, _2_4_0=70, _6_1_0=1, _6_2_1_2_1=alarm(2)))
        self.assertEqual((report["source"], report["seconds"], report["alarms"], report["level"]), ("battery", 95, [2], "bad"))
        self.assertEqual((one_part(report, "전원 공급")["what"], one_part(report, "전원 공급")["why"]), ("정전, 배터리로 동작 중", "남은 시간 약 22분 · 배터리 70%"))

    def test_every_source_of_the_standard(self):
        self.assertEqual([read(ups(_4_1_0=number))[1].get("source") for number in range(1, 8)], [None, "none", "mains", "bypass", "battery", "mains", "mains"])

    def test_one_that_only_lists_its_alarms(self):
        """It has no value for where the power comes from. That it runs on its battery stands only in the list."""
        only = {oid: value for oid, value in ups(_6_1_0=2, _6_2_1_2_4=alarm(2), _6_2_1_2_9=alarm(16)).items() if oid not in {f"{RFC1628}{end}" for end in ("4.1.0", "2.2.0", "2.3.0", "2.4.0")}}
        report = judged(only)
        self.assertEqual((report["alarms"], report["source"]), ([2, 16], "battery"))
        self.assertEqual((one_part(report, "전원 공급")["what"], one_part(report, "팬")["what"]), ("정전, 배터리로 동작 중", "팬 고장"))

    def test_the_list_of_the_alarms_counts_also_without_their_number(self):
        self.assertEqual(read(ups(_6_1_0=None, _6_2_1_2_4=alarm(13)))[1]["alarms"], [13])
        self.assertNotIn("alarms", read(ups(_6_1_0=0, _6_2_1_2_4=alarm(13)))[1])  # It has none now, and forgot to empty the list.
        self.assertNotIn("alarms", read(ups(_6_1_0=1, _6_2_1_2_4=Number(f"{MAKER}{NOBODY}.13")))[1])

    def test_some_with_one_phase_have_empty_lines_for_two_more(self):
        rows = ups(_4_4_1_5_1=42, _4_4_1_5_2=0, _4_4_1_5_3=0, _4_4_1_4_1=1200, _4_4_1_4_2=0, _4_4_1_4_3=0, _4_4_1_2_2=0, _4_4_1_2_3=0, _3_3_1_3_2=0, _3_3_1_3_3=0)
        report = read(rows)[1]
        self.assertEqual((report["load"], report["watts"], report["volts_out"], report["volts_in"]), (42, 1200, [230], [231]))

    def test_the_fullest_of_three_phases_counts(self):
        report = read(ups(_4_4_1_5_1=42, _4_4_1_5_2=0, _4_4_1_5_3=93, _4_4_1_4_1=1200, _4_4_1_4_2=0, _4_4_1_4_3=2600))[1]
        self.assertEqual((report["load"], report["watts"]), (93, 3800))

    def test_values_that_cannot_be_are_left_out(self):
        """Many cards send the largest number that they have for what they do not know."""
        report = read(ups(_2_3_0=65535, _2_4_0=255, _2_7_0=0, _4_4_1_5_1=65535, _4_4_1_4_1=-1, _3_3_1_3_1=2**31 - 1, _2_1_0=9, _2_2_0=0))[1]
        self.assertEqual({key: report.get(key) for key in ("minutes", "charge", "heat", "load", "watts", "volts_in", "battery", "seconds")}, dict.fromkeys(("minutes", "charge", "heat", "load", "watts", "volts_in", "battery", "seconds")))
        self.assertEqual(report["source"], "mains")

    def test_one_that_means_kilowatts_has_no_watts(self):
        self.assertIsNone(read(ups(_4_4_1_4_1=3, _4_4_1_5_1=40))[1].get("watts"))
        self.assertEqual(read(ups(_4_4_1_4_1=3, _4_4_1_5_1=0))[1].get("watts"), 3)  # Nothing is plugged in there.

    def test_one_of_apc(self):
        known, report = read(apc_ups())
        self.assertEqual((known["kind"], known["about"]["maker"], known["about"]["model"], known["about"]["serial"], known["about"]["firmware"], known["about"]["called"]), ("ups", "APC", "Example-UPS 3000", "TST1", "UPS 09.8", "ups-a"))
        # The finer ones of the values that it has twice.
        self.assertEqual({key: report[key] for key in ("source", "battery", "charge", "minutes", "load", "watts", "heat", "replace")}, {"source": "mains", "battery": "ok", "charge": 98.7, "minutes": 30.0, "load": 35.4, "watts": 1010.0, "heat": 29.6, "replace": False})
        self.assertEqual((parts_of(report, "test"), report.get("alarms"), judged(apc_ups())["level"]), ([("자가 진단", "ok")], None, "ok"))

    def test_the_plain_values_of_apc_count_where_there_are_no_finer_ones(self):
        report = read(apc_ups(_2_3_1_0=None, _2_3_2_0=-1, _4_3_3_0=-1))[1]
        self.assertEqual((report["charge"], report["heat"], report["load"]), (99.0, 30.0, 35.0))

    def test_what_a_ups_of_apc_complains_about(self):
        flags = ["0"] * 64
        for number in (5, 9, 33):  # Replace the battery, too much load, no battery there.
            flags[number - 1] = "1"
        self.assertEqual(read(apc_ups(_11_1_1_0="".join(flags)))[1]["alarms"], [1, 8])
        report = judged(apc_ups(_4_1_1_0=3, _2_1_2_0=9500, _2_2_4_0=2, _7_2_3_0=2))
        self.assertEqual((report["source"], report["seconds"], report["replace"], one_part(report, "자가 진단")["what"], one_part(report, "배터리")["what"]), ("battery", 95.0, True, "마지막 자가 진단에 실패", "배터리를 교체할 때가 됨"))

    def test_a_card_that_lost_its_ups_says_so(self):
        """It goes on telling the last values that it got, and they look fine."""
        report = judged(apc_ups(_8_1_0=2))
        self.assertEqual((report["level"], one_part(report, "관리 카드")["what"]), ("bad", "UPS 본체와 관리 카드의 통신이 끊김"))
        self.assertNotIn("source", report)

    def test_one_of_eaton_lists_objects(self):
        base = f"{MAKER}534.1."
        rows = {
            **system("534.1", "Example 9T 3000"), f"{base}1.2.0": "Example 9T 3000", f"{base}2.1.0": 1320, f"{base}2.4.0": 88, f"{base}2.7.0": 2, f"{base}4.1.0": 40, f"{base}4.5.0": 3, **column(f"{base}4.4.1.4", [300, 200, 100]),
            **column(f"{base}7.2.1.2", {4: Number(f"{base}7.23"), 9: Number(f"{base}7.33"), 11: Number(f"{base}7.99")}),
        }
        report = read(rows)[1]
        self.assertEqual({key: report[key] for key in ("source", "battery", "charge", "minutes", "load", "watts", "alarms")}, {"source": "mains", "battery": "ok", "charge": 88.0, "minutes": 22.0, "load": 40.0, "watts": 600.0, "alarms": [1, 16]})

    def test_one_of_dell_has_its_alarms_in_one_text(self):
        """Nowhere else does it say that it runs on its battery."""
        base = f"{MAKER}674.10902.2."
        rows = {**system("674.10902.2", "Example UPS 1000W"), f"{base}100.1.0": "Example UPS 1000W", f"{base}110.1.0": 3, f"{base}120.5.3.0": 600}
        for text, alarms, source in ((b"", None, "mains"), (b"57", [2], "battery"), (b"43, 57", [2, 3], "battery"), (b"0", None, "mains")):
            report = judged({**rows, f"{base}120.4.2.0": text})
            self.assertEqual((report.get("alarms"), report["source"], report["minutes"]), (alarms, source, 10.0), text)

    def test_one_with_flags(self):
        base = f"{MAKER}4555.1.1.7.1."
        rows = {**system("4555.1.1.1", "Example card"), f"{base}2.1.0": 2, f"{base}2.4.0": 100, f"{base}4.1.0": 4, **column(f"{base}4.4.1.4", [20, 65535]), **column(f"{base}6.3", {"1.0": 0, "15.0": 1, "32.0": 2, "58.1.1": 1})}
        report = judged(rows)
        self.assertEqual((report["alarms"], report["source"], report["load"], report["level"]), ([2], "battery", 20.0, "bad"))

    def test_one_that_nobody_knows_is_only_asked_whether_it_answers(self):
        known, report = read(system(f"{NOBODY}.7", "Example UPS 10kVA"))
        self.assertEqual((known["kind"], known["plain"], known["about"]["model"], report["parts"]), ("ups", True, "Example UPS 10kVA", []))
        self.assertEqual([read(system(f"{NOBODY}.7", descr, name))[0]["kind"] for descr, name in (("Metered PDU", ""), ("card", "pdu-3"), ("Rack transfer switch", ""), ("", "ats1"), ("groups", "backups"))], ["pdu", "pdu", "ats", "ats", "other"])

    def test_one_that_says_nothing_any_more_is_not_fine(self):
        """The card still answers, but all that it knew about the UPS is gone."""
        known, _ = read(ups())
        with self.assertRaises(snmp.Silent):
            gear.look(gear.Once(Device(system(f"{NOBODY}.2", "Example Online 3000"))), known, NOW)

    def test_the_same_maker_makes_other_things(self):
        """All of these have the number of APC, and the first table that says anything decides."""
        self.assertEqual([read(rows)[0]["kind"] for rows in (apc_ups(), apc_pdu(), old_apc_pdu(), apc_ats())], ["ups", "pdu", "pdu", "ats"])


# ---------------------------------------------------------------------------
# Power units, and what switches between two sources
# ---------------------------------------------------------------------------


class PowerUnits(unittest.TestCase):
    def loads(self, report):
        return [(load["kind"], load["name"], load["amps"], load["limit"], load["level"]) for load in report["loads"]]

    def test_phases_and_banks(self):
        known, report = read(apc_pdu())
        self.assertEqual((known["kind"], known["about"]["maker"], known["about"]["model"], known["about"]["serial"], known["about"]["firmware"], known["about"]["called"]), ("pdu", "APC", "AP9999", "TST2", "v6.8.0", "pdu-a"))
        self.assertEqual(self.loads(report), [("phase", "L1", 4.9, 16.0, "ok"), ("phase", "L2", 0.0, 16.0, "ok"), ("phase", "L3", 15.1, 16.0, "warn"), ("bank", "뱅크 1", 4.9, 16.0, "ok"), ("bank", "뱅크 2", 15.1, 16.0, "ok")])
        self.assertEqual((report["watts"], report["outlets"], [level for _, level in parts_of(report, "supply")]), (1140.0, {"on": 2, "off": 1}, ["ok", "bad"]))

    def test_phases_and_banks_in_one_table(self):
        """A line with the bank zero is a phase. The limits stand under the number of the phase or of the bank, and not under that of the line."""
        report = read(old_apc_pdu())[1]
        self.assertEqual(self.loads(report), [("phase", "전체 전류", 14.0, 32.0, "ok"), ("bank", "뱅크 1", 10.0, 16.0, "ok"), ("bank", "뱅크 2", 4.0, 12.0, "ok")])
        self.assertEqual((report["watts"], report["outlets"], parts_of(report, "supply")), (640.0, {"on": 2, "off": 1}, [("내부 전원 1", "ok"), ("내부 전원 2", "ok")]))

    def test_a_phase_that_is_not_there_does_not_move_the_others(self):
        self.assertEqual(self.loads(read(enlogic())[1]), [("phase", "L1", 2.77, 24.0, "ok"), ("phase", "L3", 3.18, 24.0, "ok"), ("bank", "B1", 2.77, 16.0, "ok"), ("bank", "B2", 3.18, 16.0, "bad")])
        self.assertEqual(self.loads(read(enlogic(5))[1])[1], ("phase", "L2", 0.0, 24.0, "ok"))  # And one without any load is there.

    def test_a_breaker_that_went_down(self):
        report = read(enlogic())[1]
        self.assertEqual([(one["name"], one["level"], one["what"]) for one in report["parts"]], [("B1", "ok", ""), ("B2", "bad", "차단기가 내려감"), ("차단기 3", "empty", "")])
        self.assertEqual(report["watts"], 1100.0)

    def test_the_digits_of_every_reading_stand_in_another_table(self):
        base = f"{MAKER}13742.6."
        rows = {
            **system("13742.6", "Example PX"), **column(f"{base}3.2.1.1.3", ["PX9-1000"]), **column(f"{base}5.2.3.1.4", {"1.1.1": 7467, "1.1.4": 230, "1.1.5": 1665}), **column(f"{base}5.2.3.1.3", {"1.1.1": 5, "1.1.4": 4, "1.1.5": 4}),
            **column(f"{base}3.3.4.1.7", {"1.1.1": 3, "1.1.4": 0, "1.1.5": 0}), **column(f"{base}3.3.4.1.23", {"1.1.1": 25600}), **column(f"{base}5.3.3.1.4", {"1.1.1": 485, "1.2.1": 333}), **column(f"{base}5.3.3.1.3", {"1.1.1": 4, "1.2.1": 4, "1.1.15": 1, "1.2.15": 0}),
            **column(f"{base}3.4.3.1.2", {"1.1": "C1", "1.2": "C2"}), **column(f"{base}3.4.4.1.7", {"1.1.1": 3, "1.2.1": 3}), **column(f"{base}3.4.4.1.23", {"1.1.1": 12800, "1.2.1": 12800}), **column(f"{base}4.1.2.1.3", {"1.1": 7, "1.2": 8, "1.3": 7}),
        }
        report = read(rows)[1]
        self.assertEqual(self.loads(report), [("phase", "전체 전류", 7.47, 25.6, "warn"), ("bank", "C1", 0.48, 12.8, "ok"), ("bank", "C2", 0.33, 12.8, "ok")])
        self.assertEqual((report["watts"], report["outlets"], parts_of(report, "breaker")), (1665.0, {"on": 2, "off": 1}, [("C1", "ok"), ("C2", "bad")]))

    def test_readings_in_a_long_list_with_names(self):
        """Minus ten means that the value is divided by ten."""
        base = f"{MAKER}2606.7.4.2.2.1."
        lines = {
            "2.1": ("Unit.Status", 4, 0), "2.7": ("Total.Power.Active.Value", 2742, 1), "2.11": ("Phase L1.Current.Value", 473, -100), "2.12": ("Phase L1.Current.SetPtHighAlarm", 160, -10), "2.21": ("Phase L2.Current.Value", 0, -100),
            "2.31": ("Phase L3.Current.Value", 236, -100), "2.32": ("Phase L3.Current.SetPtHighAlarm", 160, -10),
        }
        rows = {**system("2606.7", "Example PDU SN 1"), **{f"{base}{place}.{row}": line[at] for row, line in lines.items() for at, place in enumerate((3, 11, 7))}}
        report = read(rows)[1]
        self.assertEqual((report["watts"], self.loads(report)), (2742.0, [("phase", "L1", 4.73, 16.0, ""), ("phase", "L2", 0.0, None, ""), ("phase", "L3", 2.36, 16.0, "")]))

    def test_the_watts_of_an_older_cyberpower(self):
        """The first line of the table with the loads is the whole unit. The others are its banks."""
        base = f"{MAKER}3808.1.1.3."
        rows = {
            **system("3808.1.1.3", "Example PDU"), f"{base}1.5.0": "PDU99999", **column(f"{base}2.3.1.1.2", [24, 11, 13]), **column(f"{base}2.3.1.1.3", [2, 2, 2]), **column(f"{base}2.3.1.1.4", [1, 1, 1]), **column(f"{base}2.3.1.1.5", [0, 1, 2]),
            **column(f"{base}2.3.1.1.7", [530, 240, 290]), **column(f"{base}2.2.1.1.4", [20]), **column(f"{base}2.4.1.1.4", [12, 12]), **column(f"{base}3.5.1.1.4", [1, 2]),
        }
        report = read(rows)[1]
        self.assertEqual(self.loads(report), [("phase", "전체 전류", 2.4, 20.0, "ok"), ("bank", "뱅크 1", 1.1, 12.0, "ok"), ("bank", "뱅크 2", 1.3, 12.0, "ok")])
        self.assertEqual((report.get("watts"), report["outlets"]), (530.0, {"on": 1, "off": 1}))

    def test_several_states_in_one_number(self):
        base = f"{MAKER}476.1.42.3.8."
        for number, level in ((1, "ok"), (3, "ok"), (9, "warn"), (24, "bad"), (0, "unknown"), (4, "unknown")):
            rows = {**system("476.1.42", "Example MPH"), **column(f"{base}30.20.1.65", {"1.1": 514}), **column(f"{base}30.40.1.22", {"1.1.1": 242}), **column(f"{base}20.1.25", {"1": number})}
            report = read(rows)[1]
            self.assertEqual((parts_of(report, "other"), report["watts"], self.loads(report)), ([("본체", level)], 514.0, [("phase", "전체 전류", 2.42, None, "")]), number)


class TwoSources(unittest.TestCase):
    def test_all_is_well(self):
        known, report = read(apc_ats())
        self.assertEqual((known["kind"], known["about"]["model"], report["using"], [(load["name"], load["amps"]) for load in report["loads"]]), ("ats", "AP4999", "A", [("전체 전류", 3.6)]))
        self.assertEqual({one["level"] for one in report["parts"]}, {"ok"})
        self.assertEqual(judged(apc_ats())["level"], "ok")

    def test_one_of_the_two_is_gone(self):
        report = judged(apc_ats(_5_1_2_0=1, _5_1_3_0=1, _5_1_13_0=1))
        self.assertEqual([(one["name"], one["what"]) for one in report["parts"] if one["level"] in gear.TROUBLES], [("전원 B", "들어오는 전원이 끊김")])  # That only one is left says nothing new.

    def test_the_sources_have_the_names_that_the_page_looks_for(self):
        """gear.js draws both, and finds out by "전원 A" or "전원 1" which of them is gone."""
        base = f"{MAKER}534.10.2."
        rows = {**system("534.10", "Example ATS"), f"{base}2.4.0": 5, **column(f"{base}3.2.1.3", [1, 2]), f"{base}2.3.2.0": 16, f"{base}3.3.2.0": 2}
        report = read(rows)[1]
        self.assertEqual((report["using"], parts_of(report, "input"), report["loads"][0]["amps"]), ("2", [("전원 1", "bad"), ("전원 2", "ok")], 1.6))

    def test_one_of_cyberpower(self):
        base = f"{MAKER}3808.1.1.5."
        rows = {**system("3808.1.1.5", "Example ATS"), f"{base}1.2.0": "PDU99ATS", f"{base}2.1.2.0": 1, f"{base}2.1.3.0": 1, f"{base}2.1.1.0": 2, **column(f"{base}2.2.2.1.7", [1, 3])}
        known, report = read(rows)
        self.assertEqual((known["kind"], report["using"], parts_of(report, "input")), ("ats", "A", [("전원 A", "ok"), ("전원 B", "bad"), ("전원 이중화", "warn")]))
        self.assertEqual(one_part(report, "전원 B")["what"], "들어오는 전원이 끊김")

    def test_two_troubles_in_one_number_are_named(self):
        """Too much load makes it warm. That its switch is broken would send somebody to buy a new one."""
        base = f"{MAKER}534.10.1."
        for number, level, what in ((0, "ok", ""), (1, "bad", "전환 장치 고장"), (4, "bad", "과부하"), (8, "bad", "온도가 높음")):
            part, = read({**system("534.10", "Example ATS 30"), f"{base}3.7.0": 4, f"{base}4.5.0": number})[1]["parts"]
            self.assertEqual((part["name"], part["level"], part["what"]), ("전환 스위치", level, what), number)
        part, = read({**system("534.10", "Example ATS 30"), f"{base}3.7.0": 4, f"{base}4.5.0": 12})[1]["parts"]
        self.assertIn(part["what"], {"과부하", "온도가 높음"})


# ---------------------------------------------------------------------------
# The tables of the makers
# ---------------------------------------------------------------------------


def page_words(name):
    """The words that an object of gear.js knows."""
    text = (ROOT / "gear.js").read_text(encoding="utf-8")
    inside = re.search(rf"const {name} = \{{(.*?)\n?\}};", text, re.S)[1]
    return set(re.findall(r"(?:^|[\n,{])\s*(\w+): (?:\[|t\(|\")", inside))


class Tables(unittest.TestCase):
    """A wrong letter in there is no error for anybody. The line only never says anything, and a broken fan stays unknown."""

    LEVELS = {"ok", "warn", "bad", "empty", "unknown"}
    PLACES = ("oid", "name", "warn", "bad", "state", "amps", "limit", "digits", "limit_digits", "limit_at", "names", "values", "scales")

    def things(self):
        for place, maker in enumerate(gear_makers.MAKERS):
            for thing_ in maker.things:
                for one in thing_.several if isinstance(thing_, gear_makers.Either) else (thing_,):
                    yield f"{place} {maker.kind} of {', '.join(maker.numbers) or maker.says}", maker, one

    def numbers(self, one):
        """Every number of an object that a line asks for."""
        fields = one._asdict()
        named = isinstance(one, gear_makers.Named)
        found = [(field, fields[field]) for field in self.PLACES if isinstance(fields.get(field), str) and fields[field] and not (field == "name" and fields[field].startswith("=")) and not (named and field == "limit")]
        return found + ([("only", fields["only"][0])] if fields.get("only") else [])

    def test_the_page_can_be_read(self):
        self.assertIn("ups", page_words("GEAR_KINDS"))
        self.assertIn("mains", page_words("UPS_SOURCES"))
        self.assertIn("supply", page_words("GEAR_PARTS"))

    def test_every_number_is_written_right(self):
        for where, _, one in self.things():
            for field, oid in self.numbers(one):
                self.assertRegex(oid.replace(gear_makers.THIS, "1.3.6.1.4.1.9999"), r"^1\.3\.6\.1\.(4\.1|2\.1)(\.(0|[1-9]\d*)){3,}$", f"{where}: {field}")
                self.assertTrue(oid.startswith((MAKER, gear_makers.THIS, ENTITY)), f"{where}: {field}")

    def test_every_maker_asks_for_its_own_numbers(self):
        """With the number of another one in front, a line would never be answered. Some makers sell what others build, and those are named here."""
        others = {"9": {"SONiC"}, "6132": set(), "89": {"674"}, "25506": {"2011"}, "2011": {"56813"}, "2272": {"1916"}, "4413": {"41112", "10002"}, "52642": {"27975", "4881"}, "534": {"705"}, "705": {"534"}}
        for where, maker, one in self.things():
            for field, oid in self.numbers(one):
                if oid.startswith(MAKER):
                    number = oid.removeprefix(MAKER).split(".")[0]
                    self.assertTrue(number in maker.numbers or others.get(number, set()) & {*maker.numbers} or number == "9" and "SONiC" in maker.says, f"{where}: {field} {oid}")

    def test_every_level_is_one_that_the_page_knows(self):
        self.assertLessEqual(self.LEVELS, set(re.findall(r"^  (\w+): \[t\(", re.search(r"const PART_LEVELS = \{(.*?)\n\};", (ROOT / "parts.js").read_text(encoding="utf-8"), re.S)[1], re.M)))
        for where, _, one in self.things():
            levels = getattr(one, "levels", {})
            self.assertLessEqual(set(levels.values()), self.LEVELS, where)
            self.assertTrue(all(isinstance(number, int) for number in levels), where)
            self.assertEqual(bool(levels), bool(getattr(one, "state", "")) or isinstance(one, gear_makers.State), f"{where}: levels without a state, or a state without levels")

    def test_what_is_told_belongs_to_a_trouble(self):
        for where, _, one in self.things():
            for number in getattr(one, "why", {}):
                self.assertIn(one.levels.get(number), {"bad", "warn"}, f"{where}: {one.oid} {number}")

    def test_every_kind_of_a_part_has_a_name(self):
        parts, loads = page_words("GEAR_PARTS"), set(gear.LOADS)
        self.assertEqual((set(gear.PARTS), set(gear.KINDS)), (parts, page_words("GEAR_KINDS")))
        for where, maker, one in self.things():
            if isinstance(one, (gear_makers.State, gear_makers.Measure)):
                self.assertIn(one.kind, gear.PARTS, where)
            if isinstance(one, gear_makers.Measure):
                self.assertIn(gear.UNITS[one.kind], page_words("GEAR_UNITS"), where)
            if isinstance(one, gear_makers.Load):
                self.assertIn(one.kind, loads, where)
            if isinstance(one, gear_makers.Named):
                self.assertIn(one.what, {"watts", *loads}, where)
                self.assertEqual(re.compile(one.pattern).groups, 1 if one.limit else 0, where)
            self.assertIn(maker.kind, gear.KINDS)

    def test_every_word_is_one_that_the_program_knows(self):
        sources = page_words("UPS_SOURCES")
        self.assertEqual({*gear.SOURCES.values(), "test"}, sources)
        known = {"source": sources, "battery": {"unknown", "ok", "low", "fault"}, "using": {"A", "B", "1", "2"}, "replace": {True, False}, "testing": {True, False}, "lost": {True, False}}
        values = {*gear_makers.WORDS, "seconds", "charge", "heat", "minutes", "load", "watts", "complaints"}
        for where, _, one in self.things():
            if isinstance(one, gear_makers.Choice):
                self.assertLessEqual(set(one.words.values()), known[one.what], where)
            if isinstance(one, gear_makers.Get):
                self.assertIn(one.what, values, where)
                self.assertIn(one.take, {"first", "sum", "max", "min"}, where)
                self.assertTrue(one.what not in gear_makers.WORDS or one.scale == 1 and not one.none, where)
            if isinstance(one, gear_makers.Alarms):
                self.assertLessEqual(set(one.means.values()), {*gear.ALARMS, *gear.BATTERY_IS_LOW, gear.BATTERY_IS_OLD, gear.ON_BATTERY, gear.OVERLOAD, gear.ON_BYPASS, gear.TEST_FAILED, gear.NOT_CONNECTED, gear.TESTING}, where)
        self.assertLessEqual({"source", "battery", "using", "watts", "load", "charge", "minutes"}, gear.SAYS_ANYTHING)

    def test_no_maker_says_the_same_thing_twice(self):
        for place, maker in enumerate(gear_makers.MAKERS):
            lines = Counter((type(one).__name__, getattr(one, "what", None) or getattr(one, "kind", None), getattr(one, "oid", None) or getattr(one, "amps", None) or getattr(one, "values", None), *(str(getattr(one, field, None)) for field in ("ends", "only", "deep", "pattern")))
                            for _, other, one in self.things() if other is maker)
            self.assertEqual([line for line, count in lines.items() if count > 1], [], f"{place} {maker.numbers}")

    def test_no_line_asks_for_one_row_as_if_it_were_a_column(self):
        """What stands exactly at the number is no row below it, so such a line would never say anything. A row is told by its end."""
        first_number_is_the_kind = ("2636.3.1.13.1.", "45.1.6.3.3.1.1.")  # Of Juniper and Nortel: "all power supplies" is the beginning of a row.
        for place, maker in enumerate(gear_makers.MAKERS):
            columns = {oid for _, other, one in self.things() if other is maker for _, oid in self.numbers(one) if not oid.endswith(".0")}
            for oid in columns:
                above = oid.rsplit(".", 1)[0]
                beside = {other for other in columns if other != oid and other.rsplit(".", 1)[0] == above.rsplit(".", 1)[0]}
                if beside and not oid.startswith(tuple(f"{MAKER}{start}" for start in first_number_is_the_kind)):
                    self.fail(f"{place} {maker.kind} of {maker.numbers}: {oid} looks like a row of the table with {sorted(beside)[0]}")

    def test_what_can_be_pulled_out_has_a_number_of_its_own(self):
        """A fan or a power supply is remembered by its name, so the only one of its kind needs a name as well."""
        for where, _, one in self.things():
            if isinstance(one, gear_makers.State) and one.kind in gear.REMEMBERED and one.oid.endswith(".0"):
                self.assertTrue(one.name.startswith("=") and one.name[1:], f"{where}: {one.oid}")

    def test_the_worst_of_several_states_can_be_found(self):
        for where, _, one in self.things():
            if getattr(one, "bits", False):
                self.assertLessEqual(set(one.levels.values()), {"bad", "warn", "unknown", "ok"}, where)
                self.assertTrue(all(not number & number - 1 for number in one.levels), where)

    def test_only_switches_have_their_parts_in_several_lists(self):
        for maker in gear_makers.MAKERS:
            for thing_ in maker.things:
                if isinstance(thing_, gear_makers.Either):
                    self.assertEqual(maker.kind, "switch")
                    self.assertGreater(len(thing_.several), 1)
                    self.assertEqual(len({one.kind for one in thing_.several}), 1)
                if maker.kind == "switch":
                    self.assertIsInstance(thing_, (gear_makers.Either, gear_makers.State, gear_makers.Measure))

    def test_every_maker_can_say_that_it_is_one(self):
        """Without any of these a device of the maker would never be recognised."""
        for place, maker in enumerate(gear_makers.MAKERS):
            said = {getattr(one, "what", None) for _, other, one in self.things() if other is maker} | {"parts" if isinstance(one, (gear_makers.State, gear_makers.Measure)) else "outlets" if isinstance(one, gear_makers.Outlets) else "loads" if isinstance(one, gear_makers.Load) else "" for _, other, one in self.things() if other is maker}
            self.assertTrue(said & set(gear.TALKS[maker.kind]), f"{place} {maker.numbers}")
            self.assertTrue(maker.numbers or maker.says, place)

    def test_a_device_that_knows_nothing_is_not_asked_for_ever(self):
        """Whoever searches a whole network with D-aquila meets many of these, and slow cards need half a second for each question."""
        for number in (NOBODY, *sorted({number for maker in gear_makers.MAKERS for number in maker.numbers}, key=int)):
            device = Device(system(f"{number}.1", "Example SONiC box"))
            ask = gear.Once(device)
            known = gear.learn(ask, SERVERS, NOW)
            learned = device.questions()
            self.assertEqual((known["kind"], known["makers"], known["ports"]), ("other", [], {}), number)
            self.assertLess(learned, 60, number)
            gear.look(ask, known, NOW)
            self.assertLess(device.questions() - learned, 5, number)

    def test_a_later_look_asks_less(self):
        for name, rows in MADE_UP.items():
            device = Device(rows())
            known = gear.learn(gear.Once(device), SERVERS, NOW)
            learned = device.questions()
            gear.look(gear.Once(device), known, NOW)
            self.assertLess(device.questions() - learned, min(learned, 40), name)


# ---------------------------------------------------------------------------
# Devices that say something strange
# ---------------------------------------------------------------------------


class Nonsense(unittest.TestCase):
    """Whatever a device says, the others have to be watched all the same, and a strange value is no device that says nothing."""

    STRANGE = (0, -1, 2**31, 2**64 - 1, b"", b"\0", b"\xff\xfe\xfd", b"no idea", Number("0.0"), Number("1.3.6.1.4.1"), math.nan, -1e30)

    @staticmethod
    def usual(device):
        """What D-aquila knows of a device that is well."""
        ask, memory = gear.Once(device), gear.Memory()
        known = gear.learn(ask, SERVERS, NOW - 60)
        gear.judge(gear.look(ask, known, NOW - 60), memory, NOW - 60)
        return known, memory

    @staticmethod
    def go_through(device, known, memory):
        """The whole way from the device to the page and to the alarms: at the next look, and when it is learned anew after that."""
        memory = copy.deepcopy(memory)
        for later, learned in ((0, known), (60, None)):
            ask = gear.Once(device)
            try:
                report = gear.judge(gear.look(ask, learned or gear.learn(ask, SERVERS, NOW + later), NOW + later), memory, NOW + later)
            except snmp.Trouble:
                continue  # Such as a UPS that has nothing left of what makes it one.
            row = {"name": "x", "address": "192.0.2.21", "reach": "ok", "since": None, "restarts": [], **report}
            json.dumps([gear.in_short(row), gear.for_the_page(row), gear.for_the_graphs([row]), gear.unknown_now(row), memory.as_data()], allow_nan=False)  # A browser cannot read a number that is none.
            gear.findings([row])

    def test_a_device_with_one_strange_value_is_still_read(self):
        wrong, count = [], 0
        for name, made in MADE_UP.items():
            device, columns = Device(made()), set()
            known, memory = self.usual(device)
            for oid, value in list(device.rows.items()):
                count += 1
                first, place = oid.rsplit(".", 1)[0] not in columns, count % len(self.STRANGE)
                columns.add(oid.rsplit(".", 1)[0])
                for strange in (None, *(self.STRANGE if first else self.STRANGE[place:place + 1])):  # The first line of a list gets all of them, and each of the others another one.
                    if strange is None:
                        del device.rows[oid]
                    else:
                        device.rows[oid] = strange
                    try:
                        self.go_through(device, known, memory)
                    except Exception as exc:  # noqa: BLE001 - all of them are to be seen at once.
                        wrong.append(f"{name}: {oid} with {strange!r}: {type(exc).__name__}: {exc}"[:200])
                device.rows[oid] = value
        self.assertEqual(wrong[:12], [])
        self.assertGreater(count, 500)

    def test_nothing_but_nonsense(self):
        for name, made in MADE_UP.items():
            known, memory = self.usual(Device(made()))
            for strange in self.STRANGE:
                with self.subTest(f"{name}: {strange!r}"):
                    self.go_through(Device({oid: value if oid == WHAT else strange for oid, value in made().items()}), known, memory)

    def test_a_number_that_no_device_can_mean(self):
        """An answer may hold a number with a thousand digits. It has to be one that nobody can read, and not the end of the look."""
        for size in (10, 200, 4000):
            self.assertIsNone(snmp.value_of(snmp.INTEGER, b"\x7f" * size))
            self.assertIsNone(snmp.value_of(snmp.COUNTER64, b"\x7f" * size))
        self.assertEqual((snmp.value_of(snmp.COUNTER64, b"\0" + b"\xff" * 8), snmp.value_of(snmp.INTEGER, b"\xff"), snmp.value_of(snmp.INTEGER, b"\x80" + bytes(3))), (2**64 - 1, -1, -(2**31)))


# ---------------------------------------------------------------------------
# The addresses of the page
# ---------------------------------------------------------------------------

COMMUNITY, PASSWORD, SECRET = "tulip-1748", "lily of the valley", "rose, red 7"


class Page(unittest.TestCase):
    """D-aquila with settings in a folder of its own, and made-up devices behind the addresses."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder, self.there, self.looks = Path(folder.name), {}, []
        settings = self.folder / "d-aquila-config.json"
        for name, value in {
            "GENERATED_DIR": self.folder, "CONFIG_PATH": settings, "AUDIT_LOG_PATH": self.folder / "audit.log", "GEAR_PATH": self.folder / "gear.json", "RUNTIME_CONFIG": {}, "ADDRESSES_OF_SERVERS": {},
            "GEAR": gear.Devices(lambda: d_aquila.ADDRESSES_OF_SERVERS, self.session), "GEAR_SAVED": {"at": -math.inf, "read": False},
            "WATCHER": alerts.Watcher(self.folder, [alerts.Look(d_aquila.look_at_gear)], dict, d_aquila.message_writer),
        }.items():
            self.patch(d_aquila, name, value)
        self.patch(d_aquila, "session_user", lambda cookie: cookie)
        self.patch(d_aquila, "user_role", lambda user: user)
        self.patch(snmp, "Session", self.session)
        self.patch(snmp, "find_account", self.find_account)
        self.patch(snmp, "who_answers", lambda addresses, community="", wait=2.0: [address for address in addresses if address in self.there])
        d_aquila.RUNTIME_CONFIG.update(d_aquila.load_runtime_config())
        self.addCleanup(self.wait)

    def patch(self, *place):
        patch = mock.patch.object(*place)
        patch.start()
        self.addCleanup(patch.stop)

    def wait(self):
        """Until no device is asked any more."""
        for thread in threading.enumerate():
            if thread.name == "gear":
                thread.join(10)

    def session(self, address, account, patience=0):
        self.looks.append((address, account))
        found = self.there.get(address, snmp.Silent("no answer in time"))
        if isinstance(found, snmp.Trouble):
            raise found
        return Device(found)

    def find_account(self, address, community="", user="", password="", secret="", timeout=2.0):
        found = self.there.get(address, snmp.Silent("no answer in time"))
        if isinstance(found, snmp.Trouble):
            raise found
        return snmp.Account("3", "", user, password, secret, "SHA", "AES") if user else snmp.Account("2c", community)

    def ask(self, path="/api/gear", role="admin", **values):
        cookies = {d_aquila.SESSION_COOKIE: role} if role else {}
        answer = TestClient(d_aquila.app, cookies=cookies).request("POST" if values else "GET", path, **({"json": values} if values else {}))
        # Whatever is asked and whoever asks: nobody gets to see an account.
        for hidden in (COMMUNITY, PASSWORD, SECRET):
            self.assertNotIn(hidden, answer.text)
        return answer

    def add(self, address, rows=None, **values):
        if rows is not None:
            self.there[address] = rows
        answer = self.ask(address=address, **{"community": COMMUNITY, **values})
        self.assertEqual(answer.status_code, 200, answer.text)
        return answer.json()

    def names(self):
        return {row["name"]: row["address"] for row in d_aquila.typed_gear()}

    def on_disk(self):
        return json.loads(d_aquila.CONFIG_PATH.read_text(encoding="utf-8"))["gear"]

    def refused(self, status, path="/api/gear", role="admin", **values):
        before = [dict(row) for row in d_aquila.typed_gear()]
        answer = self.ask(path, role, **values)
        self.assertEqual(answer.status_code, status, answer.text)
        self.assertEqual(d_aquila.typed_gear(), before)
        return answer.json()["detail"]


class Adding(Page):
    def test_a_new_device_is_shown_at_once(self):
        answer = self.add("192.0.2.21", leaf())
        self.assertEqual((answer["added"]["name"], answer["added"]["kind"], answer["added"]["reach"], len(answer["added"]["ports"]), answer["plain"]), ("leaf-1.example", "switch", "ok", 9, False))
        self.assertEqual(answer["gear"], [{"name": "leaf-1.example", "address": "192.0.2.21", "username": "", "secret": False, "reach": "ok", "kind": "switch", "maker": "Arista", "model": "DCS-TEST-8Y", "since": None}])
        device, = self.ask().json()["devices"]
        self.assertEqual((device["id"], device["label"], [one["name"] for one in device["troubles"]]), ("gear:leaf-1.example", "leaf-1.example", []))  # A power supply that never worked is no trouble.
        whole = self.ask("/api/gear/leaf-1.example").json()
        self.assertEqual((whole["model"], whole["place"], len(whole["ports"]), whole["ports"][0]["peer"], whole["history"]["series"]), ("DCS-TEST-8Y", "Rack 3", 9, {"name": "spine-1", "port": "Ethernet7"}, {}))

    def test_the_first_switch_shows_at_once_which_server_is_where(self):
        """The network cards of the servers are known before somebody adds a switch, and not half an hour later when it is learned again."""
        cards = [{"metric": {"address": "02:00:00:00:00:A1", "instance": "node01:9100", "device": "eth0"}, "value": 1.0}, {"metric": {"address": "02:00:00:00:00:b2", "instance": "node02:9100", "device": "eth0"}, "value": 1.0}]
        for name, value in (
            ("prom_vector", lambda query: cards if "node_network_info{address" in query else []), ("asked_strictly", lambda query: []), ("prom_series_value", lambda query: []), ("hardware_names", dict), ("own_gpu_count", lambda: 0),
            ("storage_view", lambda: {"servers": [], "filesystems": []}), ("LOOKED", {**d_aquila.LOOKED, "nodes": []}), ("DEVICES", {**d_aquila.DEVICES}),
        ):
            self.patch(d_aquila, name, value)
        d_aquila.judge_exporters([], devices.remembered(set()), NOW)
        self.assertEqual({port["name"]: port["peer"] for port in self.add("192.0.2.21", leaf())["added"]["ports"] if "peer" in port}, {"Ethernet1": "spine-1", "Ethernet2": "node01", "Ethernet3": "node02"})

    def test_the_account_stays_in_the_settings_and_nowhere_else(self):
        self.add("192.0.2.21", leaf())
        self.add("192.0.2.31", ups(), community="", username="monitor", password=PASSWORD, secret=SECRET)
        self.wait()
        self.assertEqual(self.on_disk(), [
            {"name": "leaf-1.example", "address": "192.0.2.21", "version": "2c", "community": COMMUNITY}, {"name": "ups-1", "address": "192.0.2.31", "version": "3", "user": "monitor", "password": PASSWORD, "secret": SECRET, "checksum": "SHA", "cipher": "AES"},
        ])
        rows = {row["name"]: row for row in self.ask("/api/discovery").json()["gear"]}
        self.assertEqual({name: (row["username"], row["secret"]) for name, row in rows.items()}, {"leaf-1.example": ("", False), "ups-1": ("monitor", True)})
        self.assertLessEqual(set(rows["ups-1"]), {"name", "address", "username", "secret", "reach", "kind", "maker", "model", "since"})
        for path in ("/api/gear", "/api/gear/ups-1", "/api/problems", "/api/audit"):
            self.assertEqual(self.ask(path).status_code, 200, path)
        for path in ("audit.log", "gear.json"):
            text = (self.folder / path).read_text(encoding="utf-8")
            self.assertIn("ups-1", text)
            self.assertFalse(any(hidden in text for hidden in (COMMUNITY, PASSWORD, SECRET)), path)

    def test_after_a_restart_everything_is_there_again(self):
        self.add("192.0.2.21", leaf())
        self.patch(d_aquila, "RUNTIME_CONFIG", {})
        self.patch(d_aquila, "GEAR", gear.Devices(dict, self.session))
        self.patch(d_aquila, "GEAR_SAVED", {"at": -math.inf, "read": False})
        d_aquila.RUNTIME_CONFIG.update(d_aquila.load_runtime_config())
        self.looks.clear()
        d_aquila.ask_gear()
        self.wait()
        self.assertEqual(self.looks, [("192.0.2.21", snmp.Account("2c", COMMUNITY))])
        self.assertEqual([(row["name"], row["reach"]) for row in d_aquila.gear_view()], [("leaf-1.example", "ok")])

    def test_adding_it_again_changes_its_account_and_makes_no_second_one(self):
        self.add("192.0.2.21", leaf(), name="Rack 3, top")
        answer = self.add("192.0.2.21", community="another-word")
        self.assertEqual(([row["name"] for row in answer["gear"]], self.on_disk()), (["Rack 3, top"], [{"name": "Rack 3, top", "address": "192.0.2.21", "version": "2c", "community": "another-word"}]))

    def test_two_that_call_themselves_alike_get_two_names(self):
        """Many switches come out of the box with the same name."""
        for count in range(1, 4):
            self.add(f"192.0.2.2{count}", leaf())
        self.assertEqual(self.names(), {"leaf-1.example": "192.0.2.21", "leaf-1.example (2)": "192.0.2.22", "leaf-1.example (3)": "192.0.2.23"})

    def test_a_name_that_somebody_types_twice_is_refused(self):
        self.add("192.0.2.21", leaf(), name="Rack 3")
        self.there["192.0.2.22"] = leaf()
        self.assertIn("Rack 3 (192.0.2.21)", self.refused(409, address="192.0.2.22", name=" Rack  3 ", community=COMMUNITY))
        self.add("192.0.2.22", name="Rack 4")
        self.refused(409, was="Rack 4", name="Rack 3", address="192.0.2.22")

    def test_a_device_without_a_name_is_called_by_its_model_or_address(self):
        self.add("192.0.2.31", {**ups(), NAME: ""})
        self.add("192.0.2.32", {UPTIME: 5})
        self.assertEqual(self.names(), {"Online 3000": "192.0.2.31", "192.0.2.32": "192.0.2.32"})

    def test_what_is_wrong_is_said_before_anything_is_saved(self):
        for trouble, said in ((snmp.Silent("x"), "답이 없습니다"), (snmp.Closed("x"), "SNMP가 꺼져 있습니다"), (snmp.Refused("user"), "사용자가 없습니다"), (snmp.Refused("password"), "비밀번호가 맞지 않습니다"), (snmp.Refused("privacy"), "암호화 비밀번호"), (snmp.Refused("level"), "보여 주지 않습니다")):
            self.there["192.0.2.21"] = trouble
            self.assertIn(said, self.refused(400, address="192.0.2.21", community=COMMUNITY))
        self.assertIn("커뮤니티", self.refused(422, address="192.0.2.21", community=" "))
        for address in ("http://192.0.2.21", "192.0.2.21/24", "a b", "leaf;1"):
            self.assertIn("관리 주소", self.refused(422, address=address, community=COMMUNITY), address)
        self.assertFalse(d_aquila.CONFIG_PATH.exists())

    def test_a_device_whose_encryption_is_too_old_is_told(self):
        self.there["192.0.2.31"] = ups()
        self.patch(snmp, "find_account", lambda *_: snmp.Account("3", "", "monitor", PASSWORD, "", "MD5"))
        answer = self.add("192.0.2.31", community="", username="monitor", password=PASSWORD, secret=SECRET)
        self.assertEqual((answer["plain"], answer["gear"][0]["secret"], "secret" in self.on_disk()[0]), (True, False, False))

    def test_a_setting_that_cannot_be_saved_does_not_count(self):
        self.add("192.0.2.21", leaf())
        self.there["192.0.2.31"] = ups()
        with mock.patch.object(d_aquila.own_files, "save_settings", side_effect=OSError(errno.ENOSPC, "no space")):
            self.refused(507, address="192.0.2.31", community=COMMUNITY)
            self.refused(507, "/api/gear/remove", name="leaf-1.example")

    def test_a_name_may_have_any_sign(self):
        for count, name in enumerate(("1층/UPS A", "랙 3 (위)", "a#b?c=d&e", "50% + 50%", "UPS: B"), 1):
            self.add(f"192.0.2.{count}", ups(), name=name)
            answer = self.ask(f"/api/gear/{self.quoted(name)}")
            self.assertEqual((answer.status_code, answer.json().get("name")), (200, name))

    @staticmethod
    def quoted(name):
        """As encodeURIComponent of the page does it."""
        return "".join(letter if letter.isascii() and letter.isalnum() or letter in "-_.!~*'()" else "".join(f"%{byte:02X}" for byte in letter.encode()) for letter in name)


class Changing(Page):
    def setUp(self):
        super().setUp()
        self.add("192.0.2.31", ups(), name="ups-a")
        self.add("192.0.2.32", apc_ups(), name="ups-b")
        self.wait()
        self.looks.clear()

    def test_another_name_needs_no_answer_of_the_device(self):
        """The one who gives it a name may do that while it is off, and what is usual for it stays."""
        self.there.clear()
        d_aquila.RUNTIME_CONFIG["facility_layout"] = {**d_aquila.default_facility_layout(), "devices": [{"name": "gear:ups-a", "rack": "r1", "start_u": 1, "units": 2}], "labels": {"gear:ups-a": "UPS left"}}
        usual = d_aquila.GEAR.memories["ups-a"]
        answer = self.add("192.0.2.31", was="ups-a", name="ups-left", community="")
        self.assertEqual((answer["added"]["name"], answer["added"]["label"], answer["added"]["source"], self.looks), ("ups-left", "UPS left", "mains", []))
        self.assertEqual((self.names(), self.on_disk()[-1]["community"]), ({"ups-b": "192.0.2.32", "ups-left": "192.0.2.31"}, COMMUNITY))
        self.assertIs(d_aquila.GEAR.memories["ups-left"], usual)
        self.assertEqual((d_aquila.RUNTIME_CONFIG["facility_layout"]["devices"][0]["name"], self.ask("/api/gear/ups-a").status_code), ("gear:ups-left", 404))
        change = json.loads((self.folder / "audit.log").read_text(encoding="utf-8").splitlines()[-1])
        self.assertEqual((change["action"], change["user"], change["detail"]), ("gear.change", "admin", {"name": "ups-left", "address": "192.0.2.31", "before": "ups-a"}))

    def test_a_stored_account_is_not_for_another_address(self):
        """Whoever sits there would read the community."""
        self.there["192.0.2.41"] = ups()
        self.assertIn("다시 적으세요", self.refused(422, was="ups-a", name="ups-a", address="192.0.2.41", community=""))
        self.assertEqual((self.looks, self.names()["ups-a"]), ([], "192.0.2.31"))

    def test_another_address_with_its_account(self):
        self.there["192.0.2.41"] = ups()
        answer = self.add("192.0.2.41", was="ups-a", name="ups-a")
        self.assertEqual((self.looks[0], answer["added"]["address"], self.names()), (("192.0.2.41", snmp.Account("2c", COMMUNITY)), "192.0.2.41", {"ups-b": "192.0.2.32", "ups-a": "192.0.2.41"}))
        self.assertIn("답이 없습니다", self.refused(400, was="ups-a", name="ups-a", address="192.0.2.99", community=COMMUNITY))

    def test_the_address_of_another_device_is_refused(self):
        """Somebody mistakes the last number. The other UPS must not leave the list for that, because nobody would hear of its trouble any more."""
        self.refused(409, was="ups-a", name="ups-a", address="192.0.2.32", community="")
        self.assertEqual(self.names(), {"ups-a": "192.0.2.31", "ups-b": "192.0.2.32"})

    def test_without_a_name_it_keeps_the_one_that_it_has(self):
        self.assertEqual(self.add("192.0.2.31", was="ups-a", community="new-word")["added"]["name"], "ups-a")

    def test_what_is_not_there_cannot_be_changed(self):
        self.refused(404, was="ups-z", name="ups-a", address="192.0.2.31", community="")
        self.refused(404, "/api/gear/remove", name="ups-z")
        self.assertEqual(self.ask("/api/gear/ups-z").status_code, 404)

    def test_one_that_is_taken_out_leaves_nothing_behind(self):
        self.assertEqual([row["name"] for row in self.ask("/api/gear/remove", name="ups-a").json()["gear"]], ["ups-b"])
        self.assertEqual(([row["name"] for row in self.ask().json()["devices"]], [row["name"] for row in self.on_disk()]), (["ups-b"], ["ups-b"]))
        self.assertNotIn("ups-a", json.loads((self.folder / "gear.json").read_text(encoding="utf-8"))["devices"])
        self.ask("/api/gear/remove", name="ups-b")
        self.assertEqual((self.ask().json(), self.ask("/api/discovery").json()["gear"]), ({"devices": []}, []))

    def test_the_graphs_of_two_devices_do_not_mix(self):
        """One is called like the other, with something behind it."""
        when = int(d_aquila.time.time()) - 600
        self.add("192.0.2.33", ups(), name="ups-a:2")
        values = {"gear:ups-a:load": 31.0, "gear:ups-a:2:load": 77.0, "gear:ups-a:2:charge": 50.0}
        with mock.patch.object(d_aquila.HISTORY, "of_servers", return_value=[(when, values)]):
            series = [self.ask(f"/api/gear/{name}").json()["history"]["series"] for name in ("ups-a", "ups-a%3A2")]
        self.assertEqual([{name: [value for value in line if value is not None] for name, line in one.items()} for one in series], [{"load": [31.0]}, {"load": [77.0], "charge": [50.0]}])


class Searching(Page):
    def test_what_answers_is_told_and_nothing_is_added(self):
        self.add("192.0.2.31", ups(), name="ups-a")
        self.there.update({"192.0.2.33": leaf(), "192.0.2.34": snmp.Refused("level"), "192.0.2.99": ups()})
        answer = self.ask("/api/gear/search", addresses="192.0.2.30-40", community=COMMUNITY).json()
        self.assertEqual((answer["asked"], [(row["address"], row["known"], row.get("kind"), row.get("maker"), row.get("model"), row.get("called")) for row in answer["found"]]), (11, [
            ("192.0.2.31", "ups-a", "ups", "Example", "Online 3000", "ups-1"), ("192.0.2.33", "", "switch", "Arista", "DCS-TEST-8Y", "leaf-1.example"), ("192.0.2.34", "", None, None, None, None),
        ]))
        self.assertIn("보여 주지 않습니다", answer["found"][2]["why"])
        self.assertEqual(self.names(), {"ups-a": "192.0.2.31"})

    def test_too_many_addresses_at_once_are_refused(self):
        self.assertIn("1024개", self.refused(422, "/api/gear/search", addresses="192.0.0.0/16", community=COMMUNITY))
        self.assertIn("1024개", self.refused(422, "/api/gear/search", addresses="192.0.2.0-198.51.100.7", community=COMMUNITY))
        self.assertIn("1024개", self.refused(422, "/api/gear/search", addresses=", ".join(f"198.51.{block}.0/24" for block in range(96, 101)), community=COMMUNITY))
        for wrong in ("192.0.2.300", "192.0.2.9-3", "leaf-1", "192.0.2.1-2-3"):
            self.assertIn("읽지 못했습니다", self.refused(422, "/api/gear/search", addresses=wrong, community=COMMUNITY), wrong)
        self.assertIn("커뮤니티", self.refused(422, "/api/gear/search", addresses="192.0.2.1"))

    def test_the_name_of_a_host_is_no_range_of_addresses(self):
        """The page decides by what somebody typed whether it adds one device or searches for several, and rack power units are often called like this."""
        looks_like_a_range = re.search(r"const isGearRange = \(\) => /(.+)/\.test", (ROOT / "gear.js").read_text(encoding="utf-8"))[1]
        for typed in ("192.0.2.10-40", "192.0.2.10-192.0.2.40", "192.0.2.10 - 40", "192.0.2.10~40", "192.0.2.0/24", "192.0.2.1, 192.0.2.2", "192.0.2.1 192.0.2.2"):
            self.assertTrue(re.search(looks_like_a_range, typed), typed)
            self.assertEqual(self.ask("/api/gear/search", addresses=typed, community=COMMUNITY).status_code, 200, typed)
        self.refused(422, "/api/gear/search", addresses="pdu-12-1", community=COMMUNITY)
        for typed in ("192.0.2.10", "leaf-1", "pdu-12-1", "rack3-1.example", "2001:db8::10"):
            self.assertFalse(re.search(looks_like_a_range, typed), typed)
            self.add(typed, ups(), name=typed)

    def test_an_account_with_a_name_asks_for_no_community(self):
        """A community that stands in the form as well must not go through the whole network for nothing."""
        asked = []
        self.patch(snmp, "who_answers", lambda addresses, community="", wait=2.0: asked.append((addresses, community)) or [])
        self.ask("/api/gear/search", addresses="192.0.2.1, 192.0.2.2", username="monitor", password=PASSWORD, community=COMMUNITY)
        self.ask("/api/gear/search", addresses="192.0.2.1", community=COMMUNITY)
        self.assertEqual(asked, [(["192.0.2.1", "192.0.2.2"], ""), (["192.0.2.1"], COMMUNITY)])


class Allowed(Page):
    def test_who_may_see_and_who_may_change(self):
        self.add("192.0.2.31", ups(), name="ups-a")
        for role, seen, changed in (("admin", 200, None), ("operator", 200, 403), ("viewer", 200, 403), ("user", 403, 403), ("", 401, 401)):
            self.assertEqual([self.ask(path, role).status_code for path in ("/api/gear", "/api/gear/ups-a")], [seen, seen], role)
            for path, values in (
                ("/api/gear", {"address": "192.0.2.31", "community": COMMUNITY}), ("/api/gear/remove", {"name": "ups-a"}), ("/api/gear/accept", {"name": "ups-a", "kind": "port", "part": "1"}), ("/api/gear/search", {"addresses": "192.0.2.31", "community": COMMUNITY}),
            ):
                if changed:
                    self.refused(changed, path, role, **values)
        self.assertEqual(self.names(), {"ups-a": "192.0.2.31"})


# ---------------------------------------------------------------------------
# The alarms, on a server that has no Slurm
# ---------------------------------------------------------------------------


class Told(Page):
    """What people hear, up to the mail. None of it needs Slurm, Prometheus or a server besides this one."""

    def setUp(self):
        super().setUp()
        self.patch(d_aquila, "slurm_here", lambda: False)
        self.patch(d_aquila, "LOOKED", {**d_aquila.LOOKED, "nodes": []})
        self.patch(d_aquila, "DEVICES", {**d_aquila.DEVICES, "measured": set(), "nodes": []})
        self.clock, self.mails = types.SimpleNamespace(now=5000.0), []
        self.clock.time, self.clock.monotonic = (lambda: NOW + self.clock.now), (lambda: self.clock.now)
        self.patch(gear, "time", self.clock)
        self.patch(alerts, "started_at", lambda: 0.0)
        self.patch(messages, "send", lambda channel, settings, subject, *_: self.mails.append(subject))
        self.patch(messages, "look", lambda *_: None)
        d_aquila.WATCHER.settings = lambda: {"smtp_host": "mail", "email_recipients": ["ops@example.com"], "enabled_events": [*alerts.PROBLEMS], "remind": False}

    def look(self, later=0):
        """One round of the watching, after every device that was due has answered."""
        self.clock.now += later
        d_aquila.look_at_gear()
        self.wait()
        found = d_aquila.look_at_gear()
        self.wait()
        d_aquila.WATCHER.step(self.clock.time())
        self.wait()
        return {problem.key: problem.title for problem in found.bad}

    def heard(self):
        """The mails since the last time that somebody asked."""
        several, self.mails[:] = [*self.mails], []
        return several

    def test_it_is_looked_at_like_everything_else(self):
        self.assertIs(d_aquila.LOOKS["gear"].check, d_aquila.look_at_gear)
        self.assertIn("gear", sight.PLACES)
        self.assertEqual((self.look(), self.heard(), d_aquila.GEAR.rows()), ({}, [], []))  # Without a single device.

    def test_a_power_failure(self):
        self.add("192.0.2.31", ups(), name="ups-a")
        self.assertEqual(self.look(), {})
        self.there["192.0.2.31"] = ups(_4_1_0=5, _2_2_0=20, _2_3_0=22)
        self.assertEqual(self.look(100), {"ups.power:ups-a:output:전원 공급": "ups-a 정전, 배터리로 동작 중"})
        self.look(100)
        self.assertEqual(self.heard(), ["장애: ups-a 정전, 배터리로 동작 중"])
        self.there["192.0.2.31"] = ups()
        self.assertEqual(self.look(100), {})
        self.look(400)
        self.assertEqual(self.heard(), ["해결: ups-a 정전, 배터리로 동작 중"])

    def test_a_device_that_says_nothing_any_more(self):
        self.add("192.0.2.21", leaf(), name="leaf-1")
        self.look()
        del self.there["192.0.2.21"]
        self.assertEqual(self.look(200), {"gear.down:leaf-1": "leaf-1 스위치 응답 없음"})
        self.look(400)
        self.assertEqual(self.heard(), ["장애: leaf-1 스위치 응답 없음"])
        # Somebody takes it out of the settings, and nobody has to look after it any more.
        self.ask("/api/gear/remove", name="leaf-1")
        self.look(100)
        self.look(400)
        self.assertEqual((d_aquila.WATCHER.problems.open_problems(), [subject for subject in self.heard() if "해결" in subject]), ([], []))

    def test_a_cable_that_was_pulled_out(self):
        self.add("192.0.2.21", leaf(), name="leaf-1")
        self.look()
        rows = leaf()
        rows.update({f"{IF}8.{row}": DOWN for row in (1, 4)} | {f"{IF}9.{row}": rows[UPTIME] - 3000 for row in (1, 4)})
        self.there["192.0.2.21"] = rows
        self.assertEqual(self.look(100), {"link.down:leaf-1:port Ethernet1": "leaf-1 포트 Ethernet1 연결 끊김", "link.down:leaf-1:port Ethernet4 weak": "leaf-1 포트 Ethernet4 연결 끊김"})
        # Somebody says that it is meant like this, and the alarm ends at once.
        for wrong in ({"name": "leaf-1", "kind": "port", "part": "Ethernet7"}, {"name": "leaf-1", "kind": "supply", "part": "Ethernet1"}, {"name": "leaf-9", "kind": "port", "part": "Ethernet1"}):
            self.refused(404, "/api/gear/accept", **wrong)
        shown = self.ask("/api/gear/accept", name="leaf-1", kind="port", part="Ethernet1").json()
        self.assertEqual([one["name"] for one in shown["troubles"]], ["Ethernet4"])
        self.assertEqual(self.look(100), {"link.down:leaf-1:port Ethernet4 weak": "leaf-1 포트 Ethernet4 연결 끊김"})
        self.refused(404, "/api/gear/accept", name="leaf-1", kind="port", part="Ethernet1")

    def test_a_power_supply_that_was_pulled_out(self):
        base = f"{MAKER}674.11000.5000.100.4.1.2.1.1.4."
        both = {**os10(), f"{base}2": 1, f"{MAKER}674.11000.5000.100.4.1.2.3.1.7.1.2.1": 1}
        self.add("192.0.2.22", both, name="leaf-1")
        self.assertEqual(self.look(), {})
        self.there["192.0.2.22"] = {**both, f"{base}2": 6}
        key, title = "gear.failed:leaf-1:supply:전원 장치 2", "leaf-1 전원 장치 2 빠짐"
        self.assertEqual(self.look(100), {key: title})
        self.look(300)
        self.assertEqual(self.heard(), [f"장애: {title}"])
        self.assertEqual(self.ask("/api/gear/accept", name="leaf-1", kind="supply", part="전원 장치 2").json()["troubles"], [])
        self.assertEqual([self.look(100), self.look(400)], [{}, {}])
        self.assertEqual(d_aquila.WATCHER.problems.open_problems(), [])
        # It is put in again and breaks one day. From then on it belongs there as before.
        self.there["192.0.2.22"] = both
        self.look(100)
        self.there["192.0.2.22"] = {**both, f"{base}2": 2}
        self.assertEqual(self.look(100), {key: "leaf-1 전원 장치 2 고장"})

    def test_a_server_that_says_it_itself_is_not_told_twice(self):
        self.add("192.0.2.21", leaf(), name="leaf-1")
        self.look()
        rows = leaf()
        self.there["192.0.2.21"] = {**rows, f"{IF}8.1": DOWN, f"{IF}9.1": rows[UPTIME] - 3000}
        d_aquila.DEVICES["measured"] = {"spine-1"}
        self.assertEqual(self.look(100), {})
        d_aquila.DEVICES["measured"] = set()
        self.assertEqual(list(self.look(100)), ["link.down:leaf-1:port Ethernet1"])

    def test_a_broken_fan_of_a_switch(self):
        fine = {**cisco(), **column(f"{ENVMON}4.1.3", {1006: 1, 1007: 1}), f"{ENVMON}3.1.6.1009": 1}
        self.add("192.0.2.22", fine, name="access-1")
        self.assertEqual(self.look(), {})
        self.there["192.0.2.22"] = {**fine, f"{ENVMON}4.1.3.1007": 3}
        self.assertEqual(self.look(100), {"gear.failed:access-1:fan:Switch 1 - Fan 2": "access-1 Switch 1 - Fan 2 고장"})
        self.look(400)
        self.assertEqual(self.heard(), ["장애: access-1 Switch 1 - Fan 2 고장"])


if __name__ == "__main__":
    unittest.main()
