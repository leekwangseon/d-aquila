"""Switches, UPS and the power units of racks: what each one is, how it is, and what is wrong with it.

They are asked over SNMP (snmp.py). A device says itself what it is, so nobody has to choose a kind or a maker. What the standards
have comes first, because every maker answers it:

- IF-MIB has the ports, LLDP-MIB and the tables of the MAC addresses say what is plugged in there
- ENTITY-MIB has the fans, power supplies and sensors
- UPS-MIB (RFC 1628) has everything about a UPS

What only one maker has stands in gear_makers.py, a line for each thing. The words for people are Korean like every other text of
the server.

The parts have the same levels as those of a server, see parts.py. A thing that nobody could read is never called fine.
"""

from __future__ import annotations

import ipaddress
import itertools
import logging
import math
import os
import re
import threading
import time
import traceback
from collections.abc import Callable, Iterable, Mapping
from typing import Any, NamedTuple

from backend import gear_makers, snmp
from backend.alerts import Findings, Problem
from backend.gear_makers import ATS, PDU, SWITCH, UPS, Alarms, Choice, Either, Get, Load, Maker, Measure, Named, Outlets, State


log = logging.getLogger("uvicorn.error")

OTHER = "other"
KINDS = {SWITCH: "스위치", UPS: "UPS", PDU: "랙 전원 장치", ATS: "전원 전환 장치", OTHER: "네트워크 장비"}

Row = dict[str, Any]

LEARN_AGAIN = 1800  # Names, neighbours and serial numbers change seldom. Everything else is read at every look.
LEARN_SOON = 120  # When its list of the ports changes it is asked for the names again, but not at every look.
MOST_PORTS = 2000
MOST_PARTS = 5000


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


def amount(value: Any) -> float | None:
    """A number. Some devices send it as text, and some of those with its unit."""
    if isinstance(value, bytes):
        match = re.fullmatch(rb"\s*([+-]?\d{1,18}(?:\.\d{1,9})?)\s*[A-Za-z%]{0,4}\s*\0*", value[:64])
        return float(match[1]) if match else None
    return float(value) if isinstance(value, (int, float)) and math.isfinite(value) else None


def whole(value: Any) -> int | None:
    if isinstance(value, int):
        return value  # A counter with 64 bits is more than a float can hold.
    number = amount(value)
    return None if number is None else int(number)


NO_NAME = re.compile(r"unknown|none|n/?a|not (?:set|available|specified|configured|applicable)|null|[-.\s]+|<private>|default|0+", re.I)


def words(value: Any, most: int = 80) -> str:
    """The text of a device on one line. Korean names come in two ways of writing."""
    if not isinstance(value, bytes):
        return "" if value is None else str(value)[:most]
    raw, text = value.split(b"\0")[0], ""
    for code in ("utf-8", "cp949", "latin-1"):
        try:
            text = raw.decode(code)
            break
        except UnicodeDecodeError:
            continue
    text = " ".join("".join(letter if letter.isprintable() else " " for letter in text).split())
    return "" if NO_NAME.fullmatch(text) else text[:most]


def mac(raw: Any) -> str:
    if isinstance(raw, bytes) and re.fullmatch(rb"[0-9A-Fa-f]{2}([:-][0-9A-Fa-f]{2}){5}", raw):  # Some write it out.
        return re.sub(rb"[:-]", b"", raw).decode().lower()
    return raw.hex() if isinstance(raw, bytes) and len(raw) == 6 and any(raw) else ""


def in_order(row: str) -> list[int]:
    return [int(digits) for digits in row.split(".") if digits.isdigit()]


def one_line(*several: str | None) -> str:
    return " · ".join(filter(None, several))


def part(kind: str, name: str, level: str, what: str = "", why: str = "", **values: Any) -> Row:
    """what: a few words for the title of an alarm. why: what else somebody should know."""
    wrong = level in {"bad", "warn"}
    return {"kind": kind, "name": name, "level": level, "what": what if wrong else "", "why": why if wrong else "", **{key: value for key, value in values.items() if value is not None}}


class Once:
    """The questions of one look. What was asked already is not asked again, and single values go together.

    mute: the questions to which the device does not even say no. Some are like that, and each would cost seconds at every look.
    before: those of the last look. When it does not answer another one now, that answer only got lost, and to ask everything again is better than a hole.
    """

    def __init__(self, ask: Any, mute: set[str] | None = None, before: set[str] | None = None) -> None:
        self.ask, self.mute, self.before = ask, set() if mute is None else mute, before
        self.asked: set[str] = set()
        self.values: Row = {}
        self.columns: dict[str, Row] = {}

    def get(self, *oids: str) -> Row:
        new = [oid for oid in dict.fromkeys(oids) if oid not in self.asked]
        loud = [oid for oid in new if oid not in self.mute]
        for at in range(0, len(loud), 20):  # As many as go into one packet. When one gets lost, it need not be looked for among all the others.
            self.values.update(self._get(loud[at:at + 20]))
        self.asked.update(new)
        return {oid: self.values[oid] for oid in oids if oid in self.values}

    def _get(self, oids: list[str]) -> Row:
        if not oids:
            return {}
        try:
            return self.ask.get(*oids)
        except snmp.Silent as exc:
            if not self._answers(exc, oids):
                raise
            if len(oids) == 1:
                self.mute.add(oids[0])
                return {}
            return {oid: value for one in oids for oid, value in self._get([one]).items()}  # Not half by half: one that gets lost costs six seconds, and one with an answer a moment.

    def _answers(self, exc: snmp.Silent, oids: list[str]) -> bool:
        """Whether it is only this question that it does not answer."""
        if self.before is not None and len(oids) == 1 and oids[0] not in self.before:
            return False
        try:
            return not isinstance(exc, snmp.Closed) and bool(self.ask.get(UPTIME))
        except snmp.Trouble:
            return False

    def column(self, oid: str, most: int = MOST_PARTS) -> Row:
        if oid not in self.columns:
            try:
                self.columns[oid] = {} if oid in self.mute else self.ask.column(oid, most)
            except snmp.Silent as exc:
                if not self._answers(exc, [oid]):
                    raise
                self.mute.add(oid)
                self.columns[oid] = {}
        return self.columns[oid]

    def rows(self, oid: str, ends: str = "") -> Row:
        """The values below an object: one, or a column. ends: only the rows whose number ends so."""
        if not oid:
            return {}
        if oid.endswith(".0"):
            return {"0": value for value in self.get(oid).values()}
        return {row: value for row, value in self.column(oid).items() if not ends or f".{row}".endswith(ends)}


# ---------------------------------------------------------------------------
# What it is
# ---------------------------------------------------------------------------

SYSTEM = "1.3.6.1.2.1.1."
DESCR, WHAT, UPTIME, NAME, PLACE = (f"{SYSTEM}{number}.0" for number in (1, 2, 3, 5, 6))
SECONDS = "1.3.6.1.6.3.10.2.1.3.0"  # The clock of version 3. The other one starts again after 497 days.
ONE_ROUND = 2**32
ENTERPRISE = re.compile(r"1\.3\.6\.1\.4\.1\.(\d+)(?:\.|$)")

ENTITY = "1.3.6.1.2.1.47.1.1.1.1."
CHASSIS, SUPPLY, FAN, SENSOR, STACK = 3, 6, 7, 8, 11


def enterprise(what: Any) -> str:
    match = ENTERPRISE.match(what) if isinstance(what, str) else None
    return match[1] if match else ""


# Many cards for a UPS only tell what the card is, and a small computer inside a device what its system is.
NOT_A_MODEL = re.compile(r"\b(?:linux|snmp|agent|(?:network|management|web|communication) (?:management )?card|internetwork)\b", re.I)


def first_words(descr: str) -> str:
    """The beginning of what a device says about itself, as far as it reads like a model."""
    text = re.split(r"\s*(?:,|\(|;| - |\b(?:copyright|software|version|running|firmware|revision|build|kernel)\b)", descr, maxsplit=1, flags=re.I)[0].strip(" \"'")[:48]
    return "" if NOT_A_MODEL.search(text) else text


def said_in(descr: str, patterns: Iterable[str]) -> str:
    return next((match[1].strip(" \"',.") for pattern in patterns if (match := re.search(pattern, descr, re.I))), "")


# By its own words, when it has no numbers that D-aquila knows.
SAYS_KIND = ((ATS, r"\bATS(?![a-z])|transfer switch"), (PDU, r"\b[a-z]{0,2}-?PDU(?![a-z])|power distribution|power strip"), (UPS, r"\bUPS(?![a-z])|uninterruptible"))


def kind_in(text: str) -> str:
    return next((kind for kind, pattern in SAYS_KIND if re.search(pattern, text, re.I)), "")


def like_a_model(text: str) -> bool:
    """ "Stack" and "4.4.2" are none."""
    return bool(re.search(r"\d", text) and re.search(r"[A-Za-z]", text))


def maker_in(model: str) -> str:
    """Open systems put the maker in front of the model: "DellEMC-S5248f", "Accton-AS7726"."""
    match = re.match(r"([A-Za-z]+\d{0,2})[-_]", model)
    return gear_makers.IN_FRONT.get(match[1].lower(), "") if match else ""


def chassis(ask: Once) -> Row:
    """Model, serial number and firmware, from the list of all parts (ENTITY-MIB). In a stack the first switch counts, and the numbers of the others are told as well."""
    classes = {row: whole(value) for row, value in ask.column(f"{ENTITY}5").items()}
    boxes = sorted((row for row, value in classes.items() if value == CHASSIS), key=in_order)[:12] or [row for row, value in classes.items() if value == STACK][:1]
    if not boxes:
        return {}
    said = ask.get(*(f"{ENTITY}{column}.{row}" for row in boxes for column in (2, 7, 9, 10, 11, 12, 13)))

    def every(column: int) -> list[str]:
        return [text for row in boxes if (text := words(said.get(f"{ENTITY}{column}.{row}")))]

    serials = list(dict.fromkeys(every(11)))
    models, makers = [text for text in (*every(13), *every(2)) if like_a_model(text)], [text for text in every(12) if not re.fullmatch(r"[A-Z]{2,3}\d{2}", text)]  # Some write the code of their factory.
    return {"model": (models or [""])[0], "serial": serials[0] if serials else "", "serials": serials[1:], "maker": (makers or [""])[0], "firmware": re.sub(r"^version\s+|\s*\(linux.*", "", (every(10) or every(9) or [""])[0], flags=re.I)}


def plain_model(model: str, maker: str) -> str:
    """ "Dell EMC S4128T-ON" of Dell is the S4128T-ON. """
    text = re.sub(rf"^(?:{re.escape(maker)}|dell ?emc|force10|hewlett.packard(?: enterprise)?|hpe?|cisco|juniper networks|chassis|system)[\s,:_-]+", "", model, flags=re.I).strip() if maker else model
    return (text or model)[:60]


# ---------------------------------------------------------------------------
# The ports
# ---------------------------------------------------------------------------

IF, IFX = "1.3.6.1.2.1.2.2.1.", "1.3.6.1.2.1.31.1.1.1."
ETHERNET, FIBRE, INFINIBAND = {6, 26, 62, 69, 117}, {56}, {199}
# Bridges, groups and the like. Many devices call them Ethernet as well.
NOT_A_PORT = re.compile(
    r"(?:lo|loopback|vlan|vl|bond|br|bridge|docker|veth|vnet|vmnet|virbr|cni|cali|flannel|fwbr|fwln|fwpr|wg|dummy|tun|tap|sit|gre|bluetooth|ch|po|port-?channel|channel|lag|trk|trunk|bundle|ae|irb|bvi|svi|null|cpu|stack|console|nve|vxlan|"
    r"inband|in-band|sc|vme|bme|pfe|pfh|jsrv|pip|vcp|mirror|span|ip6?tnl|ip6?gre|erspan|teql|ifb|nat|wlan|ath|wifi|cellular|uplink|peerlink|internal|pimreg|register-?tunnel|mgmtvrf|rif)(?:[\W_\d].*)?", re.I)
MANAGEMENT = re.compile(r"(?:out.of.band|oob|mgmt|management|m-gigabitethernet).*|(?:ma|me|meth)\d[\d/]*|(?:fxp|em|eth)\d{1,2}|(?:gigabitethernet|gi|fastethernet|fa)0", re.I)
FIRST_OF_ALL = re.compile(r"(?:gigabitethernet|gi|fastethernet|fa|te|tengigabitethernet)0/0", re.I)  # In front of a switch whose other ports have three numbers it is the one for the management.
UP, DOWN, DORMANT, ABSENT, LOWER_DOWN = 1, 2, 5, 6, 7

LLDP = "1.0.8802.1.1.2.1."
BRIDGE_PORT = "1.3.6.1.2.1.17.1.4.1.2"
ADDRESSES, ADDRESSES_BY_VLAN, VLANS = "1.3.6.1.2.1.17.4.3.1.2", "1.3.6.1.2.1.17.7.1.2.2.1.2", "1.3.6.1.2.1.17.7.1.2.1.1.2"
IN_GROUP, ON_TOP = "1.2.840.10006.300.43.1.2.1.1.13", "1.3.6.1.2.1.31.1.2.1.3"  # Which group (LACP) a port is in, and which interface stands on top of which.
MOST_QUESTIONS = 4000  # So many addresses are looked up in one device at most.


def is_port(kind: int | None, *names: str) -> bool:
    """A socket that somebody can put a cable into."""
    return kind in ETHERNET | FIBRE | INFINIBAND and not any(NOT_A_PORT.fullmatch(name) for name in names if name)


def learn_ports(ask: Once) -> dict[str, Row]:
    kinds = {row: whole(value) for row, value in ask.column(f"{IF}3", MOST_PORTS).items()}
    if not kinds:
        return {}
    names, descriptions, notes = ask.column(f"{IFX}1", MOST_PORTS), ask.column(f"{IF}2", MOST_PORTS), ask.column(f"{IFX}18", MOST_PORTS)
    found: dict[str, Row] = {}
    for row in sorted(kinds, key=in_order):
        kind, long = kinds[row], words(descriptions.get(row))
        name = words(names.get(row)) or long or f"#{row}"
        if not is_port(kind, name, long):
            continue
        note = words(notes.get(row))
        found[row] = {"name": name, "note": "" if note in {name, long} else note, "type": "infiniband" if kind in INFINIBAND else "fibre" if kind in FIBRE else "ethernet",
                      **({"management": True} if MANAGEMENT.fullmatch(name) else {})}
    if any(one["name"].count("/") == 2 for one in found.values()):
        for one in found.values():
            if FIRST_OF_ALL.fullmatch(one["name"]):
                one["management"] = True
    return found


def by_local_port(ask: Once, ports: Mapping[str, Row]) -> dict[str, str]:
    """LLDP counts the ports in a way of its own. Most often it is the number of the interface, but the name is what tells it for sure."""
    descriptions = ask.column(f"{IF}2", MOST_PORTS)
    rows: dict[str, str] = {}
    for texts in ([one["note"] for one in ports.values()], [words(descriptions.get(row)) for row in ports], [one["name"] for one in ports.values()]):  # The name counts more than what somebody wrote there.
        small = [text.lower() for text in texts]
        rows |= {text: row for row, text in zip(ports, small) if text and small.count(text) == 1}  # "uplink" at two ports tells nothing.
    said, described = ask.column(f"{LLDP}3.7.1.3", MOST_PORTS), ask.column(f"{LLDP}3.7.1.4", MOST_PORTS)
    found = {}
    for number in {*said, *described}:
        by_name = next((rows[text.lower()] for value in (said.get(number), described.get(number)) if (text := words(value)) and text.lower() in rows), None)
        if by_name:
            found[number] = by_name
    if not found:
        bridge = {number: str(whole(value)) for number, value in ask.column(BRIDGE_PORT, MOST_PORTS).items()}
        found = {number: bridge.get(number, number) for number in said}
    return found


def neighbours(ask: Once, ports: Mapping[str, Row], servers: Mapping[str, str]) -> dict[str, Row]:
    """What is plugged into each port. servers: the MAC addresses of all servers that somebody measures, and whose they are."""
    found: dict[str, Row] = {}
    names = ask.column(f"{LLDP}4.1.1.9", MOST_PORTS)
    boxes = ask.column(f"{LLDP}4.1.1.5", MOST_PORTS)
    if boxes or names:
        there, kinds, local = ask.column(f"{LLDP}4.1.1.7", MOST_PORTS), ask.column(f"{LLDP}4.1.1.6", MOST_PORTS), by_local_port(ask, ports)
        for row in {**names, **boxes}:
            digits = row.split(".")
            port = local.get(digits[1], digits[1]) if len(digits) >= 3 else ""
            name = servers.get(mac(boxes.get(row)), "") or servers.get(mac(there.get(row)), "") or (said if re.fullmatch(r"[\d.]+", said := words(names.get(row))) else said.split(".")[0])
            if port in ports and name and port not in found:
                card = whole(kinds.get(row)) in {3, None} and mac(there.get(row))  # The name "Eth1/1" has six letters, and an address six bytes.
                found[port] = {"name": name, **({} if card or not (far := words(there.get(row), 40)) else {"port": far})}
    several_of = servers_behind(ask, servers) if servers else {}
    if several_of.keys() - ports.keys():  # Some stand behind a group of two or more sockets, as the switch sees it. Each of these leads to the server.
        groups = {lower: upper for upper, _, lower in (row.partition(".") for row in ask.column(ON_TOP, MOST_PARTS))} | {port: str(whole(group)) for port, group in ask.column(IN_GROUP, MOST_PORTS).items()}
        several_of = {port: several_of[group] for port, group in groups.items() if group in several_of} | several_of
    behind = {port: several for port, several in several_of.items() if port in ports and port not in found}
    # Two servers behind one port: there is another switch in between.
    return {**found, **{port: {"name": min(several)} if len(several) == 1 else {"name": "", "count": len(several)} for port, several in behind.items()}}


def servers_behind(ask: Once, servers: Mapping[str, str]) -> dict[str, set[str]]:
    """Behind which port each server is. The list of a switch may have many thousand addresses, so only these are looked up."""
    decimal = {".".join(str(byte) for byte in bytes.fromhex(address)): name for address, name in servers.items()}
    vlans = sorted(ask.column(VLANS, MOST_PORTS) or {row.split(".")[0] for row in ask.column(ADDRESSES_BY_VLAN, MOST_QUESTIONS)}, key=in_order)  # SONiC has no list of them.
    answers: dict[str, set[str]] = {}
    for table, places in ((ADDRESSES_BY_VLAN, vlans), (ADDRESSES, [""])):
        pairs = itertools.islice(itertools.product(places, decimal.items()), MOST_QUESTIONS)  # Thousands of networks times thousands of servers would fill the memory.
        questions = {f"{table}.{place}{'.' if place else ''}{address}": name for place, (address, name) in pairs}
        for oid, value in ask.get(*questions).items():
            answers.setdefault(str(whole(value)), set()).add(questions[oid])
        if answers:
            break
    if not answers:
        return {}
    bridge = {number: str(whole(value)) for number, value in ask.column(BRIDGE_PORT, MOST_PORTS).items()}
    return {bridge.get(number, "" if bridge else number): several for number, several in answers.items()}


def look_at_ports(ask: Once, ports: Mapping[str, Row], uptime: int | None, now: float) -> tuple[dict[str, Row], dict[str, tuple[int, ...]]]:
    """How every port is now, and its counters."""
    runs = ask.column(f"{IF}8", MOST_PORTS) if ports else {}
    if not runs:
        return {}, {}
    wanted, changed = ask.column(f"{IF}7", MOST_PORTS), ask.column(f"{IF}9", MOST_PORTS)
    speeds = {row: number * 1_000_000 for row, value in ask.column(f"{IFX}15", MOST_PORTS).items() if (number := whole(value))}
    if not speeds:
        speeds = {row: number for row, value in ask.column(f"{IF}5", MOST_PORTS).items() if (number := whole(value)) and number < 4_294_000_000}
    into, out = ask.column(f"{IFX}6", MOST_PORTS), ask.column(f"{IFX}10", MOST_PORTS)
    wide = bool(into)
    if not wide:
        into, out = ask.column(f"{IF}10", MOST_PORTS), ask.column(f"{IF}16", MOST_PORTS)
    tables = (into, out, ask.column(f"{IF}14", MOST_PORTS), ask.column(f"{IF}20", MOST_PORTS), ask.column(f"{IFX}7", MOST_PORTS), ask.column(f"{IFX}11", MOST_PORTS))
    found, counters = {}, {}
    for row, port in ports.items():
        run = whole(runs.get(row))
        if run is None:  # It is there, and only this time the device left it out.
            found[row] = {**port, "state": "unknown", "speed": None, "since": None}
            continue
        state = "off" if whole(wanted.get(row)) == 2 else "up" if run == UP else "down" if run in {DOWN, DORMANT, LOWER_DOWN} else "empty" if run == ABSENT else "unknown"
        ticks = whole(changed.get(row))
        since = now - (uptime - ticks) % ONE_ROUND / 100 if ticks is not None and uptime is not None and 0 < ticks <= uptime else None  # These times begin anew after 497 days, also where the clock of the device does not.
        found[row] = {**port, "state": state, "speed": speeds.get(row) if state == "up" else None, "since": since}
        counters[row] = (int(wide), *(-1 if (number := whole(table.get(row))) is None else number for table in tables))
    return found, counters


def grown(before: int, after: int, wide: bool) -> int | None:
    """By how much a counter went up. A small one starts again after four billion, and every one does after a restart."""
    if before < 0 or after < 0:
        return None
    if after >= before:
        return after - before
    return after + 2**32 - before if not wide and before > 2**31 else None


# ---------------------------------------------------------------------------
# Fans, power supplies and sensors, as the standards have them
# ---------------------------------------------------------------------------

# Cisco has a table of its own with the same columns, and did not move all of its switches to the one of the standard.
SENSORS, SENSORS_OF_CISCO = "1.3.6.1.2.1.99.1.1.1.", "1.3.6.1.4.1.9.9.91.1.1.1.1."
LIMITS_OF_CISCO, LIMITS_OF_ARISTA = "1.3.6.1.4.1.9.9.91.1.2.1.1.", "1.3.6.1.4.1.30065.3.12.1.1.1."  # The standard has none.
MAJOR = 20  # How serious it is to go over a limit of Cisco: ten is minor, twenty major and thirty critical.
STATES = "1.3.6.1.2.1.131.1.1.1."
# What a sensor measures, by its number in the standard.
MEASURES = {8: ("temperature", "celsius"), 10: ("fan", "rpm"), 6: ("power", "watts"), 9: ("humidity", "percent")}
HOTTEST = 150
BROKEN = 3  # What the list of the sensors says of one that does not work.
OF_A_CABLE = re.compile(r"transceiver|xcvr|sfp|\boptic|\bdom\b|\blane\b|ethernet ?\d|\bport ?\d|interface|\b(?:rx|tx) ?power", re.I)


def learn_parts(ask: Once) -> Row:
    """The names of the parts, which stay the same: by the number of the part in the list of the device."""
    classes = {row: value for row, raw in ask.column(f"{ENTITY}5").items() if (value := whole(raw)) in {FAN, SUPPLY}}
    base, kinds = "", {}
    for base in (SENSORS, SENSORS_OF_CISCO):
        kinds = {row: kind for row, value in ask.column(f"{base}1").items() if (kind := whole(value)) in MEASURES}
        if kinds:
            break
    if not classes and not kinds:
        return {}
    descriptions, names = ask.column(f"{ENTITY}2"), ask.column(f"{ENTITY}7")
    called = {row: words(names.get(row)) or words(descriptions.get(row)) for row in {**classes, **kinds}}
    about = {row: f"{called[row]} {words(descriptions.get(row))}" for row in called}
    kinds = {row: kind for row, kind in kinds.items() if not OF_A_CABLE.search(about[row])}
    scales, digits = (ask.column(f"{base}2"), ask.column(f"{base}3")) if kinds else ({}, {})
    return {
        "called": called, "classes": classes, "kinds": kinds, "base": base, "limits": bool(kinds) and bool(ask.column(f"{LIMITS_OF_ARISTA}4")),
        # The scale is a power of a thousand, and nine stands for one. Then comes how many digits are behind the point.
        "scales": {row: 1000.0 ** (max(1, min(17, whole(scales.get(row)) or 9)) - 9) / 10 ** max(-8, min(9, whole(digits.get(row)) or 0)) for row in kinds},
    }


def too_hot(ask: Once, known: Row, values: Row) -> dict[str, tuple[str, float]]:
    """The sensors that are over a limit that the device has for them: how bad that is, and the limit in the unit of the sensor."""
    found: dict[str, tuple[str, float]] = {}
    hot = {row for row, kind in known["kinds"].items() if MEASURES[kind][0] == "temperature"}
    if known["base"] == SENSORS_OF_CISCO:
        serious, limits = ask.column(f"{LIMITS_OF_CISCO}2"), ask.column(f"{LIMITS_OF_CISCO}4")
        for place, raw in ask.column(f"{LIMITS_OF_CISCO}5").items():
            row, limit = place.rsplit(".", 1)[0], whole(limits.get(place))
            if whole(raw) == 1 and row in hot and limit and limit < (whole(values.get(row)) or 0):
                level = "bad" if (whole(serious.get(place)) or 0) >= MAJOR else "warn"
                found[row] = (level, limit) if found.get(row, ("warn", 0))[0] == "warn" else found[row]
    elif known["limits"]:
        for level, column in (("warn", "3"), ("bad", "4")):
            for row, raw in ask.column(f"{LIMITS_OF_ARISTA}{column}").items():
                if row in hot and (limit := whole(raw)) and 0 < limit < 10**9 and (whole(values.get(row)) or 0) >= limit:
                    found[row] = level, limit
    return {row: (level, limit * known["scales"].get(row, 1.0)) for row, (level, limit) in found.items()}


def look_at_parts(ask: Once, known: Row) -> list[Row]:
    """What the standards have: the sensors with their values, and for some makers whether a part works at all."""
    if not known:
        return []
    found, called, kinds = [], known["called"], known["kinds"]
    values, runs = (ask.column(f"{known['base']}4"), ask.column(f"{known['base']}5")) if kinds else ({}, {})
    hot = too_hot(ask, known, values) if kinds else {}
    for row in sorted(kinds, key=in_order):
        value, (sort, unit) = whole(values.get(row)), MEASURES[kinds[row]]
        name = called.get(row) or f"{PARTS[sort]} {row}"
        if whole(runs.get(row)) == BROKEN and sort == "fan":  # Its sensor finds no fan that turns.
            found.append(part(sort, name, "bad"))
        if value is None or whole(runs.get(row)) not in {1, None}:
            continue
        number = value * known["scales"].get(row, 1.0)
        if (0 < number < HOTTEST) if sort == "temperature" else number >= 0:
            level, limit = hot.get(row, ("ok", 0))
            found.append(part(sort, name, level, "온도가 높음", f"{number:.0f}°C (한계 {limit:.0f}°C)", value=round(number, 1), unit=unit))
    works = {row: whole(value) for row, value in ask.column(f"{STATES}3").items()} if known["classes"] else {}
    if works:
        alarms, locks = ask.column(f"{STATES}5"), ask.column(f"{STATES}2")
        for row in sorted(known["classes"], key=in_order):
            if row not in works or whole(locks.get(row)) in {2, 3}:  # Somebody switched it off in the device.
                continue
            worst = worst_alarm(alarms.get(row))
            level = "bad" if works[row] == 2 or worst == "bad" else "warn" if worst else "ok" if works[row] == 3 else "unknown"
            found.append(part("fan" if known["classes"][row] == FAN else "supply", called.get(row) or row, level))
    return found


def worst_alarm(raw: Any) -> str:
    """The alarms of a part are bits, from the left: unknown, under repair, critical, major, minor, warning."""
    bits = raw[0] if isinstance(raw, bytes) and raw else 0
    return "bad" if bits & 0x30 else "warn" if bits & 0x0C else ""


# ---------------------------------------------------------------------------
# A UPS as the standard has it (RFC 1628)
# ---------------------------------------------------------------------------

UPS_MIB = "1.3.6.1.2.1.33.1."
BATTERY = {1: "unknown", 2: "ok", 3: "low", 4: "low"}
SOURCES = {2: "none", 3: "mains", 4: "bypass", 5: "battery", 6: "mains", 7: "mains"}  # Six and seven lift or lower the voltage of the mains.
OF_A_UPS = {
    "battery": "2.1.0", "seconds": "2.2.0", "minutes": "2.3.0", "charge": "2.4.0", "heat": "2.7.0", "source": "4.1.0", "maker": "1.1.0", "model": "1.2.0", "firmware": "1.3.0", "called": "1.5.0", "alarms": "6.1.0", "test": "7.3.0",
}
# What a UPS complains about by the number of the alarm: how bad it is, what it is about, and the words. Those that other values tell already are not in here.
ALARMS = {
    5: ("warn", "temperature", "온도가 허용 범위를 벗어남"), 6: ("warn", "input", "들어오는 전원이 허용 범위를 벗어남"), 7: ("bad", "output", "나가는 전원이 허용 범위를 벗어남"), 10: ("warn", "bypass", "바이패스 전원 이상"),
    13: ("bad", "charger", "배터리 충전기 고장"), 14: ("bad", "output", "출력이 꺼져 있음"), 15: ("bad", "output", "UPS가 꺼져 있음"), 16: ("bad", "fan", "팬 고장"), 17: ("bad", "fuse", "퓨즈 끊어짐"), 18: ("bad", "other", "UPS 본체 고장"),
    22: ("bad", "output", "UPS가 곧 꺼질 예정"), 23: ("bad", "output", "UPS가 지금 꺼지는 중"),
}
BATTERY_IS_OLD, ON_BATTERY, BATTERY_IS_LOW, OVERLOAD, ON_BYPASS, TEST_FAILED, NOT_CONNECTED, TESTING = 1, 2, {3, 4}, 8, 9, 19, 20, 24


def between(value: float | None, least: float, most: float) -> float | None:
    return value if value is not None and least <= value <= most else None


def read_ups(ask: Once) -> Row:
    """Everything that the standard has about a UPS. An empty answer: it does not know the standard."""
    said = ask.get(*(f"{UPS_MIB}{number}" for number in OF_A_UPS.values()))
    of = {name: said.get(f"{UPS_MIB}{number}") for name, number in OF_A_UPS.items()}
    if all(of[name] is None for name in ("battery", "charge", "source")):
        return {}
    found: Row = {
        **{key: words(of[key]) for key in ("maker", "model", "firmware", "called")}, "battery": BATTERY.get(whole(of["battery"]) or 0), "source": SOURCES.get(whole(of["source"]) or 0),
        "charge": between(whole(of["charge"]), 0, 100), "minutes": between(whole(of["minutes"]), 0, 10_000), "seconds": between(whole(of["seconds"]), 1, 10**8), "heat": between(whole(of["heat"]), 1, 100),
    }
    found["tested"] = {1: "ok", 3: "failed"}.get(whole(of["test"]) or 0)
    found["testing"] = whole(of["test"]) == 5 or None  # Not every UPS sets the alarm for it as well.

    def lines(column: str, most: float) -> list[int]:
        several = [value for raw in ask.column(f"{UPS_MIB}{column}").values() if (value := whole(raw)) is not None and 0 <= value <= most]
        return several[:1] if several[1:] and not any(several[1:]) else several  # Some with one phase have empty lines for the other two.

    loads, watts = lines("4.4.1.5", 300), lines("4.4.1.4", 10_000_000)
    if loads and max(loads) >= 5 and sum(watts) < 10:  # It means kilowatts, and one or two of them say nothing.
        watts = []
    found.update(load=max(loads) if loads else None, watts=sum(watts) or None, volts_in=lines("3.3.1.3", 2000), volts_out=lines("4.4.1.2", 2000))
    names = ask.column(f"{UPS_MIB}6.2.1.2").values() if whole(of["alarms"]) != 0 else ()
    found["alarms"] = sorted({int(name.rsplit(".", 1)[1]) for name in names if isinstance(name, str) and name.startswith(f"{UPS_MIB}6.3.")})
    return {key: value for key, value in found.items() if value not in (None, "", [])}


# ---------------------------------------------------------------------------
# What only one maker has. See gear_makers.py
# ---------------------------------------------------------------------------

PARTS = {
    "fan": "팬", "supply": "전원 장치", "temperature": "온도", "humidity": "습도", "power": "전력", "battery": "배터리", "input": "입력 전원", "output": "출력", "charger": "배터리 충전기", "bypass": "바이패스",
    "fuse": "퓨즈", "load": "부하", "test": "자가 진단", "breaker": "차단기", "sensor": "센서", "other": "장비",
}
PORT = "포트"
GONE = "장비의 포트 목록에서 사라졌습니다. 광모듈이나 스택의 스위치가 빠졌을 수 있습니다."
MEANT = {"연결 끊김": "cut", "속도가 느려짐": "speed"}  # What can be wrong with a port because somebody wants it so. The page asks for it.
REMEMBERED = {"supply", "fan"}  # When one of these is not there any more, somebody pulled it out.
LOADS = {"phase": "L", "bank": "뱅크", "inlet": "입력", "circuit": "회로"}  # What stands on the unit itself, in front of the number.
# By this somebody can tell that it is such a device, and that it says something about itself.
TALKS = {UPS: ("source", "charge", "minutes", "battery", "load"), PDU: ("watts", "loads", "outlets"), ATS: ("using", "parts"), SWITCH: ("parts",)}
SAYS_ANYTHING = {key for keys in TALKS.values() for key in keys}
UNITS = {"temperature": "celsius", "fan": "rpm", "power": "watts", "humidity": "percent"}


def name_for(names: Row, row: str) -> str:
    """The name of a row. At times it stands with a shorter number, and some makers put its place in the tree behind it: "Fan Tray 0 @ 0/0/*"."""
    while row not in names or not words(names[row]):
        if "." not in row:
            return ""
        row = row.rsplit(".", 1)[0]
    return re.sub(r" @ [\d*/]+$", "", words(names[row]))


def names_of(ask: Once, rows: Iterable[str], column: str, alone: str, counted: str) -> dict[str, str]:
    """What the rows of a table are called: by the column with their names, or by "=" and the one name, or by counting. alone: when there is only one."""
    rows, names = sorted(rows, key=in_order), {} if column.startswith("=") else ask.rows(column)
    if column.startswith("=") and column[1:]:
        alone, counted = column[1:], f"{column[1:]} "
    return {row: name_for(names, row) or (alone if len(rows) == 1 else f"{counted}{count}") for count, row in enumerate(rows, 1)}


def numbered(row: str) -> str:
    """The number of a part that keeps it for ever, also when the one before it is pulled out: "1.1.2" is 2, and "2.1.1" is 2-1-1."""
    numbers = row.split(".")
    while len(numbers) > 1 and numbers[0] == "1":
        numbers.pop(0)
    return "-".join(numbers)


def the_rows(ask: Once, thing: State | Measure) -> Row:
    """The lines of a list that a thing means."""
    rows = ask.rows(thing.oid, getattr(thing, "ends", ""))
    if thing.deep:
        rows = {row: raw for row, raw in rows.items() if row.count(".") + 1 == thing.deep}
    if rows and (only := getattr(thing, "only", None)):
        column = ask.rows(only[0])
        rows = {row: raw for row, raw in rows.items() if last_number(column.get(row)) in only[1]}
    return rows


def last_number(raw: Any) -> int | None:
    """A number, or the last one of an object. Some makers say with an object what a part is."""
    return int(raw.rsplit(".", 1)[1]) if isinstance(raw, str) and re.fullmatch(r"\d+(\.\d+)+", raw) else whole(raw)


def scaled(value: float, row: str, scale: float, digits: Row) -> float:
    return value * scale / 10 ** max(-9, min(9, whole(digits.get(row)) or 0))


def get_from(ask: Once, thing: Get) -> float | str | None:
    rows = ask.rows(thing.oid, thing.ends)
    if thing.what in gear_makers.WORDS:
        return next((text for raw in rows.values() if (text := words(raw))), None)
    digits = ask.rows(thing.digits, thing.ends)
    values = [scaled(number, row, thing.scale, digits) for row, raw in rows.items() if (number := amount(raw)) is not None and number not in thing.none]
    if not values:
        return None
    return {"first": values[0], "sum": sum(values), "max": max(values), "min": min(values)}[thing.take]


def states_from(ask: Once, thing: State) -> list[Row]:
    rows = {row: whole(raw) for row, raw in the_rows(ask, thing).items()}
    names = names_of(ask, rows, thing.name, PARTS[thing.kind], f"{PARTS[thing.kind]} ") if rows else {}
    if thing.kind in REMEMBERED and not thing.name[1:]:
        names = {row: f"{PARTS[thing.kind]} {numbered('.'.join(row.split('.')[thing.skip:]))}" for row in names}

    def level(number: int | None) -> str:
        if thing.bits and number:
            several = {thing.levels.get(1 << place, "unknown") for place in range(number.bit_length()) if number >> place & 1}
            return next(level for level in ("bad", "warn", "unknown", "ok") if level in several)
        return "unknown" if number is None else thing.levels.get(number, "unknown")

    return [part(thing.kind, names[row], level(rows[row]), thing.why.get(rows[row]) or next((what for bit, what in thing.why.items() if thing.bits and (rows[row] or 0) & bit), "")) for row in names]


def measured_from(ask: Once, thing: Measure) -> list[Row]:
    rows = {row: number for row, raw in the_rows(ask, thing).items() if (number := amount(raw)) is not None and number not in thing.none}
    names, found = names_of(ask, rows, thing.name, PARTS[thing.kind], f"{PARTS[thing.kind]} ") if rows else {}, []
    warn, bad, states = (ask.rows(thing.warn), ask.rows(thing.bad), ask.rows(thing.state)) if rows else ({}, {}, {})
    hot = thing.kind == "temperature"
    for row, name in names.items():
        value = rows[row] * thing.scale
        if hot and not 0 < value < HOTTEST:
            continue
        limits = [(level, limit * thing.scale) for level, table in (("bad", bad), ("warn", warn)) if (limit := amount(table.get(row))) and limit > 0]
        level, limit = next(((level, limit) for level, limit in limits if value >= limit), ("ok", 0))
        said = thing.levels.get(whole(states.get(row)) or 0, "unknown") if row in states else ""
        if said == "empty":
            continue
        level = min(level, said, key=WORST.index) if said in {"bad", "warn"} else level
        found.append(part(thing.kind, name, level, "온도가 높음" if hot else "", "" if not hot else f"{value:.0f}°C (한계 {limit:.0f}°C)" if limit else f"{value:.0f}°C", value=round(value, 1), unit=UNITS.get(thing.kind)))
    return found


def either_from(ask: Once, thing: Either) -> list[Row]:
    for one in thing.several:
        found = states_from(ask, one) if isinstance(one, State) else measured_from(ask, one)
        if any(row["level"] not in {"empty", "unknown"} for row in found):
            return found
    return []


def loads_from(ask: Once, thing: Load) -> list[Row]:
    """How much current every phase, bank or inlet has, and how much it may have."""
    only = ask.rows(thing.only[0]) if thing.only else {}
    amps = {row: number for row, raw in ask.rows(thing.amps, thing.ends).items() if (number := amount(raw)) is not None and number >= 0 and (not thing.only or whole(only.get(row)) in thing.only[1])}
    if not amps:
        return []
    digits, limits, states = ask.rows(thing.digits, thing.ends), ask.rows(thing.limit, thing.ends), ask.rows(thing.state, thing.ends)
    if thing.limit_at:
        limits = {row: limits[at] for row, number in ask.rows(thing.limit_at).items() if (at := str(whole(number))) in limits}
    limit_digits = ask.rows(thing.limit_digits, thing.ends) if thing.limit_digits else digits
    found = []
    for row, name in names_of(ask, amps, thing.name, "전체 전류", LOADS[thing.kind] + ("" if thing.kind == "phase" else " ")).items():
        most = scaled(amount(limits.get(row)) or 0, row, thing.limit_scale, limit_digits)
        level = thing.levels.get(state, "unknown") if (state := whole(states.get(row))) is not None else ""
        if level != "empty":  # Some have a line for every breaker that the largest model has.
            found.append({"kind": thing.kind, "name": name, "amps": round(scaled(amps[row], row, thing.scale, digits), 2), "limit": round(most, 1) if 0 < most < 10_000 else None, "level": level})
    return found


def alarms_from(ask: Once, thing: Alarms) -> set[int]:
    """The alarms that are up, by the numbers of the standard."""
    numbers: set[int] = set()
    for row, raw in ask.rows(thing.oid).items():
        text = words(raw)
        if thing.on is not None:
            numbers |= {int(row.split(".")[0])} if whole(raw) == thing.on and re.fullmatch(r"\d+(\.0)?", row) else set()
        elif re.fullmatch(r"[01]{16,}", text):  # A long line of flags, and the first one is number one.
            numbers |= {place for place, sign in enumerate(text, 1) if sign == "1"}
        elif re.fullmatch(r"\d+(\.\d+)+", text):
            numbers.add(int(text.rsplit(".", 1)[1]))
        elif re.fullmatch(r"\d+(\s*,\s*\d+)*", text):
            numbers |= set(map(int, text.split(",")))
    return {thing.means[number] for number in numbers if number in thing.means}


def named_from(ask: Once, thing: Named) -> list[tuple[str, float, float | None]]:
    """The readings of a list whose lines have names: what each one is called, the value, and its limit."""
    names = {text: row for row, raw in ask.column(thing.names).items() if (text := words(raw))}

    def reading(name: str) -> float | None:
        value, scale = (amount(ask.column(column).get(names.get(name, "-"))) for column in (thing.values, thing.scales))
        return None if value is None else value * scale if scale and scale > 0 else value / -scale if scale else value

    found = [(match, reading(name)) for name in names if (match := re.fullmatch(thing.pattern, name))]
    return [(called, value, reading(thing.limit.format(called)) if thing.limit else None) for match, value in found if value is not None and (called := (match.groups() or ("",))[0]) is not None]


def for_model(maker: Maker, what: str) -> Maker:
    """The lines of a maker whose lists lie below the number of each model."""
    def placed(thing: Any) -> Any:
        if isinstance(thing, Either):
            return Either(tuple(map(placed, thing.several)))
        return thing._replace(**{key: value.replace(gear_makers.THIS, what) for key, value in thing._asdict().items() if isinstance(value, str)})

    return maker._replace(things=tuple(map(placed, maker.things)))


def from_maker(ask: Once, maker: Maker) -> Row:
    """Everything that this maker has. An empty answer: it is another device of the same maker."""
    ask.get(*(value for thing in maker.things for value in thing if isinstance(value, str) and value.startswith("1.") and value.endswith(".0")))
    found: Row = {}
    for thing in maker.things:
        if isinstance(thing, Get):
            if thing.what not in found and (value := get_from(ask, thing)) is not None:
                found[thing.what] = round(value, 2) if isinstance(value, float) else value
        elif isinstance(thing, Choice):
            value = next((whole(raw) for raw in ask.rows(thing.oid).values()), None)
            if thing.what not in found and value in thing.words:
                found[thing.what] = thing.words[value]
        elif isinstance(thing, (State, Measure, Either)):
            found.setdefault("parts", []).extend(either_from(ask, thing if isinstance(thing, Either) else Either((thing,))) if maker.kind == SWITCH else states_from(ask, thing) if isinstance(thing, State) else measured_from(ask, thing))
        elif isinstance(thing, Load):
            if not any(row["kind"] == thing.kind for row in found.get("loads", ())):
                found.setdefault("loads", []).extend(loads_from(ask, thing))
        elif isinstance(thing, Alarms):
            found["alarms"] = sorted({*found.get("alarms", ()), *alarms_from(ask, thing)})
        elif isinstance(thing, Named):
            several = named_from(ask, thing)
            if thing.what not in LOADS:
                found.update({thing.what: round(sum(value for _, value, _ in several), 2)} if several else {})
            elif several:
                found.setdefault("loads", []).extend({"kind": thing.what, "name": called, "amps": round(value, 2), "limit": round(limit, 1) if limit and limit > 0 else None, "level": ""} for called, value, limit in several)
        elif isinstance(thing, Outlets) and "outlets" not in found:
            states = [whole(raw) for raw in ask.rows(thing.oid).values()]
            if any(state in thing.on | thing.off for state in states):
                found["outlets"] = {"on": sum(state in thing.on for state in states), "off": sum(state in thing.off for state in states)}
    return {key: value for key, value in found.items() if value not in ([], {}, "")}


# ---------------------------------------------------------------------------
# One look at one device
# ---------------------------------------------------------------------------


def learn(ask: Once, servers: Mapping[str, str], now: float) -> Row:
    """What stays the same for a while: what it is, its ports and what is plugged in there, and the names of its parts. Raises snmp.Trouble."""
    said = ask.get(DESCR, WHAT, UPTIME, NAME, PLACE)
    descr, number = words(said.get(DESCR), 300), enterprise(said.get(WHAT))
    ups, chosen, first = read_ups(ask), [], {}
    for maker in gear_makers.MAKERS:
        if maker.numbers and number not in maker.numbers or maker.says and not re.search(maker.says, descr) or ups and maker.instead or first and maker.kind != first["kind"] or maker.has and not ask.column(maker.has):
            continue
        what = words(said.get(WHAT))
        answer, maker = next(((answer, exact) for root in (what, what.rpartition(".")[0]) if (answer := from_maker(ask, exact := for_model(maker, root))) or exact == maker), ({}, maker))
        if maker.kind == SWITCH:
            chosen += [maker] if answer else []
        elif first:
            first = {**answer, **first}  # Newer units answer the old numbers as well. The first one in the list is the one that knows most.
        elif any(key in answer for key in TALKS[maker.kind]):
            first = {**answer, "kind": maker.kind}
            chosen.append(maker)
    ports = learn_ports(ask)
    kind = first.get("kind") or (UPS if ups else SWITCH if chosen or sum(not port.get("management") for port in ports.values()) >= 3 else kind_in(f"{descr} {words(said.get(NAME))}") or OTHER)
    network = kind in {SWITCH, OTHER}
    if not network:
        ports = {}  # The socket of a management card is not what anybody wants to see of a UPS.
    box = chassis(ask) if network else {}
    if (series := first.get("series", "")) and series not in first.get("model", ""):  # Some makers tell half of it in each place, like "3000" for a "5PX 3000".
        first["model"] = " ".join(filter(None, [series, first.get("model")]))
    exact = ups.get("model") if first.get("model") and first["model"] in ups.get("model", "") else ""
    model = exact or first.get("model") or ups.get("model") or said_in(descr, gear_makers.SAYS_MODEL) or box.get("model") or said_in(descr, gear_makers.SAYS_SERIES) or first_words(descr)
    maker_name = maker_in(model) or gear_makers.NAMES.get(number, "") or ups.get("maker") or box.get("maker") or ""
    about = {
        "maker": maker_name, "model": plain_model(model, maker_name),
        "serial": first.get("serial") or box.get("serial") or "", "serials": box.get("serials") or [], "firmware": first.get("firmware") or ups.get("firmware") or box.get("firmware") or said_in(descr, gear_makers.SAYS_FIRMWARE),
        "called": words(said.get(NAME), 60) or first.get("called") or ups.get("called") or "", "place": words(said.get(PLACE)), "says": descr,
    }
    return {
        "at": now, "uptime": whole(said.get(UPTIME)), "kind": kind, "about": {key: value for key, value in about.items() if value}, "standard": bool(ups) and kind in {UPS, OTHER}, "mute": ask.mute,
        "plain": not first and not ups and kind in {UPS, PDU, ATS},  # Nobody knows its numbers. Then it counts whether it answers.
        "makers": [maker for maker in chosen if maker.kind == kind or network and maker.kind == SWITCH], "ports": ports, "parts": learn_parts(ask) if network else {}, "peers": neighbours(ask, ports, servers) if ports else {},
    }


def look(ask: Once, known: Row, now: float) -> Row:
    """How the device is now. known: what learn() found out about it."""
    clock = ask.get(UPTIME, SECONDS)
    uptime, seconds = whole(clock.get(UPTIME)), whole(clock.get(SECONDS))
    if uptime is not None and seconds and seconds * 100 > ONE_ROUND and abs((seconds * 100 - uptime + 60_000) % ONE_ROUND - 60_000) < 60_000:
        uptime = seconds * 100
    said: Row = read_ups(ask) if known["standard"] else {}
    for maker in known["makers"]:
        answer = from_maker(ask, maker)
        several = {key: [*said.get(key, []), *answer.pop(key)] for key in ("parts", "loads", "alarms") if key in answer}
        said.update(answer | several)  # What the maker says is finer than the standard.
    parts = said.pop("parts", [])
    told = {one["kind"] for one in parts} if known["kind"] in {SWITCH, OTHER} else set()  # What the maker says is finer, and one fan is not two.
    parts += [one for one in look_at_parts(ask, known["parts"]) if one["kind"] not in told]
    times: dict[tuple[str, str], int] = {}
    for one in parts:  # Two with one name would be one for the alarms.
        key = one["kind"], one["name"]
        times[key] = times.get(key, 0) + 1
        if times[key] > 1:
            one["name"] = f"{one['name']} ({times[key]})"
    ports, counters = look_at_ports(ask, known["ports"], uptime, now)
    for row, peer in known["peers"].items():
        if row in ports:
            ports[row]["peer"] = peer
    if known["kind"] != OTHER and not known["plain"] and not ports and not parts and not SAYS_ANYTHING & said.keys():
        raise snmp.Silent("nothing about it came back")
    return {
        **{key: value for key, value in said.items() if key not in gear_makers.WORDS | {"maker"}}, "kind": known["kind"], **known["about"], "looked": now, "started": None if uptime is None else now - uptime / 100, "uptime": uptime,
        "parts": parts, "ports": ports, "counters": counters,
    }


# ---------------------------------------------------------------------------
# What is usual here, and what is wrong
# ---------------------------------------------------------------------------

DAY = 86400.0
TROUBLES = ("bad", "warn")
WORST = ("bad", "warn", "unknown", "note", "ok")
HABIT = 7 * DAY  # How quickly D-aquila gets used to a port that is in use, or not any more.
# How much of the time a port was in use before its cable counts as missing: one with a server or a switch behind it, and any other.
# A server is known after a day. The computer on somebody's desk is off every night, and nobody has to hear of that.
IN_USE_KNOWN, IN_USE = 0.12, 0.6
ACCEPT_AFTER = 7 * DAY  # What stays different for so long is the usual thing from then on.
FAST = 10_000_000_000  # Slower ones change their speed to save power.
MOVES, MOVES_WITHIN = 5, 3600
WRONG, WRONG_SHARE, WRONG_WITHIN = 100, 0.0001, 900
LOW_MINUTES, LOW_CHARGE = 10, 20  # With so little left in the battery it is urgent.
LONGEST_TEST = 600  # A UPS that tests itself says that it runs on its battery. If that goes on, the power is gone.
BUSY, FULL, BUSY_FOR = 80, 100, 300  # Percent of what a UPS or a phase can give, and how many seconds it has to be busy.
WARM, HOT = 40, 50  # °C at the battery.


class Memory:
    """What was usual for one device. It is written to the disk, so that a restart of D-aquila forgets nothing."""

    def __init__(self, data: Any = None) -> None:
        data = data if isinstance(data, Mapping) else {}
        self.about: Row = dict(data.get("about") or {})  # What it is, for the time while it says nothing.
        self.parts: dict[str, float | None] = dict(data.get("parts") or {})  # The ones that worked once, and since when they are missing.
        self.ports: dict[str, Row] = {str(name): dict(row) for name, row in (data.get("ports") or {}).items() if isinstance(row, Mapping) and isinstance(row.get("habit"), (int, float))}
        self.high: set[str] = set(data.get("high") or ())  # What was over its limit at the last look.
        self.began: dict[str, float] = {str(key): at for key, at in (data.get("began") or {}).items() if isinstance(at, (int, float))}  # What has to go on for a while before it counts.
        self.restarts: list[float] = [at for at in data.get("restarts") or () if isinstance(at, (int, float))]
        self.cuts: list[list[float | None]] = [list(cut) for cut in data.get("cuts") or () if isinstance(cut, (list, tuple)) and len(cut) == 2]  # When a UPS ran on its battery: from when to when.
        self.uptime: int | None = data.get("uptime") if isinstance(data.get("uptime"), int) else None
        self.at = 0.0
        self.earlier: float = at if isinstance(at := data.get("at"), (int, float)) else 0.0  # The last look before D-aquila was started again.
        self.counters: dict[str, tuple[int, ...]] = {}
        self.wrong: dict[str, list[tuple[float, int, int]]] = {str(name): [tuple(entry) for entry in kept] for name, kept in (data.get("wrong") or {}).items()}

    def as_data(self) -> Row:
        wrong = {name: kept for name, kept in list(self.wrong.items()) if too_many(kept)}  # Else a restart would say that it is over. A list, because another thread may add a port just now.
        return {
            "about": self.about, "parts": self.parts, "ports": self.ports, "high": sorted(self.high), "began": self.began, "restarts": self.restarts, "cuts": self.cuts,
            "uptime": self.uptime, "at": self.at or self.earlier, "wrong": wrong,
        }

    def above(self, key: str, value: float, limit: float, less: float) -> bool:
        """Whether it is over its limit. That ends a little below, so that it does not come and go."""
        if value >= limit or key in self.high and value >= limit - less:
            self.high.add(key)
            return True
        self.high.discard(key)
        return False

    def goes_on(self, key: str, true: bool, now: float, wait: float) -> bool:
        """Whether it has been like that for so long. Everything is a little too much for a moment."""
        if not true:
            self.began.pop(key, None)
            return False
        if self.began.setdefault(key, now) > now:  # The clock of this server was ahead, and somebody put it right.
            self.began[key] = now - wait
        return now - self.began[key] >= wait


def judge(report: Row, memory: Memory, now: float) -> Row:
    """Gives every part and port its final level, and adds what only two looks together can tell: how much goes through a port, and what is different from before."""
    before, after = ({number for number in (about.get("serial"), *(about.get("serials") or ())) if number} for about in (memory.about, report))
    if before and after and not before & after:  # Another device stands there now. Nobody pulled the parts of the old one out of it.
        memory.parts = {}
    judge_parts(report, memory, now)
    report["parts"] += [*judge_ups(report, memory, now), *judge_loads(report, memory, now)]
    if (count := report.pop("complaints", None)) is not None:
        report["parts"].append(part("other", "장비의 경고", "bad" if count > 0 else "ok", "장비가 이상을 알림", f"장비의 화면에 경고가 {count:.0f}건 있습니다."))
    for one in report["parts"]:  # The state of the whole device says it once more, and one trouble is one alarm. What is worse than all of its parts is another trouble.
        if one["level"] in TROUBLES and in_general(one) and any(other["level"] in {"bad", one["level"]} and not in_general(other) for other in report["parts"]):
            one["level"] = "note"
    # The clock of a device starts again after 497 days, so not every smaller number is a restart.
    if memory.uptime is not None and report["uptime"] is not None and report["uptime"] < memory.uptime and not ONE_ROUND - 8_640_000 < memory.uptime < ONE_ROUND:
        memory.restarts = [*(at for at in memory.restarts if now - at < 400 * DAY), report["started"]][-200:]
        memory.counters = {}
    judge_ports(report, memory, now)
    note_cuts(report, memory, now)
    memory.at, memory.uptime, memory.counters = now, report["uptime"], report.pop("counters")
    report["level"] = worst_of(report)
    memory.about = {key: report[key] for key in ("kind", "maker", "model", "serial", "serials", "firmware", "called", "place") if report.get(key)}
    return report


def worst_of(report: Row) -> str:
    return next((level for level in WORST if any(one["level"] == level for one in (*report["parts"], *report["ports"].values()))), "ok")


def in_general(one: Row) -> bool:
    """Whether a part is the state of the whole device, which says nothing about the reason."""
    return one["kind"] == "other" and one["name"] in {"본체", "UPS 본체", "장비의 경고"} and one["what"] in {"", "장비가 이상을 알림"}


def judge_parts(report: Row, memory: Memory, now: float) -> None:
    turning = any(one["kind"] == "fan" and one.get("value") for one in report["parts"])
    for kind in REMEMBERED:
        before, after = {key for key in memory.parts if key.startswith(f"{kind}:")}, {f"{kind}:{one['name']}" for one in report["parts"] if one["kind"] == kind and one["level"] != "empty"}
        if after and not before & after:  # Not one has the name of before. So another device stands there, or it calls its parts otherwise now.
            memory.parts = {key: since for key, since in memory.parts.items() if key not in before}
    there: dict[str, bool] = {}
    if any(one["kind"] == "input" and one["level"] == "bad" for one in report["parts"]):  # That only one is left says nothing new then.
        report["parts"] = [one for one in report["parts"] if one["what"] != gear_makers.ONE_LEFT]
    for one in report["parts"]:
        key = f"{one['kind']}:{one['name']}"
        if one["kind"] == "fan" and one.get("value") == 0 and one["level"] == "ok" and turning:  # When all of them rest, the device means it so.
            one.update(level="bad", what="멈춤")
        there[key] = one["level"] != "empty"
        if one["level"] == "ok":
            memory.parts[key] = None
        elif one["level"] in TROUBLES and one["kind"] in REMEMBERED and key not in memory.parts:
            one["level"] = "note"  # A second power supply that nobody ever plugged in.
    for key, since in list(memory.parts.items()):
        kind, name = key.split(":", 1)
        if there.get(key) or kind not in REMEMBERED:
            memory.parts[key] = None
        elif any(one["kind"] == kind and one["level"] in {"ok", *TROUBLES} for one in report["parts"]):  # Without any of its kind the device only tells less than before.
            memory.parts[key] = since = since or now
            if now - since > ACCEPT_AFTER:
                del memory.parts[key]
                continue
            missing = {**part(kind, name, "bad", "빠짐", "전에 있던 부품입니다."), "gone": True}
            report["parts"] = [missing if (one["kind"], one["name"]) == (kind, name) else one for one in report["parts"]] + ([] if key in there else [missing])


ON_ITS_BATTERY = "정전, 배터리로 동작 중"
OUTPUT = {"none": ("bad", "출력이 꺼져 있음", ""), "bypass": ("warn", "바이패스로 동작 중", "지금 정전이 나면 서버가 바로 꺼집니다.")}


def judge_ups(report: Row, memory: Memory, now: float) -> list[Row]:
    """What is wrong with a UPS, in the words that somebody needs who hears of it at night."""
    if report["kind"] != UPS:
        return []
    found, alarms = [], set(report.get("alarms") or ())
    if report.pop("lost", None) or NOT_CONNECTED in alarms:  # The card still tells the last values that it got.
        for key in NOW_ONLY:
            report.pop(key, None)
        report["lost"] = True  # Whatever was wrong before may go on, see findings().
        return [part("other", "관리 카드", "bad", "UPS 본체와 관리 카드의 통신이 끊김", "정전이나 고장이 나도 알 수 없습니다.")]
    source, battery, minutes, charge, heat = (report.get(key) for key in ("source", "battery", "minutes", "charge", "heat"))
    if ON_BATTERY in alarms and source != "test":  # It runs on its battery during a test as well.
        source = "battery"
    elif ON_BYPASS in alarms and not source:
        source = "bypass"
    tests = source == "test" or source == "battery" and (TESTING in alarms or report.get("testing"))
    if tests:
        source = "battery" if memory.goes_on("test", True, now, LONGEST_TEST) else "test"
    else:
        memory.goes_on("test", False, now, 0)
    report["source"] = source
    left = one_line(f"남은 시간 약 {minutes:.0f}분" if minutes is not None else "", f"배터리 {charge:.0f}%" if charge is not None else "")
    if source:
        # An output that is off is worse than a power failure. Whoever knows of that one has to hear of this as well.
        found.append(part("output", "전원 공급", *OUTPUT.get(source, ("ok", "", "")) if source != "battery" else ("bad", ON_ITS_BATTERY, left), severe=True if source == "none" else None))
    low = battery == "low" or bool(BATTERY_IS_LOW & alarms) or source in {"battery", "none"} and (minutes is not None and minutes <= LOW_MINUTES or charge is not None and charge <= LOW_CHARGE)
    if low and source == "battery":
        found.append(part("battery", "배터리", "bad", "배터리가 곧 바닥남", one_line(left, "서버를 지금 안전하게 끄세요."), severe=True))
    elif low and source == "none":  # It switched itself off because of that. Whoever heard that the battery is nearly empty must not hear now that this is over.
        found.append(part("battery", "배터리", "unknown"))
    elif battery == "fault":
        found.append(part("battery", "배터리", "bad", "배터리 고장", "정전이 나면 버티지 못할 수 있습니다."))
    elif report.get("replace") or BATTERY_IS_OLD in alarms:
        found.append(part("battery", "배터리", "warn", "배터리를 교체할 때가 됨"))
    elif low:
        found.append(part("battery", "배터리", "warn", "배터리가 거의 비어 있음", one_line(left, "다시 충전될 때까지는 정전에 버티지 못합니다.")))
    elif battery or charge is not None:
        found.append(part("battery", "배터리", "ok" if battery == "ok" or charge is not None else "unknown"))
    if (load := report.get("load")) is not None:
        over, near = memory.above("load", load, FULL, 2) or OVERLOAD in alarms, memory.goes_on("load", memory.above("load weak", load, BUSY, 5), now, BUSY_FOR)
        level = "bad" if over else "warn" if near else "ok"  # Whoever was over the limit was near it all the time.
        found.append(part("load", "부하", level, "과부하" if over else "부하가 높음", f"용량의 {load:.0f}%를 쓰고 있습니다.", value=round(load, 1), unit="percent"))
    elif OVERLOAD in alarms:  # Not every UPS says how much its load is.
        found.append(part("load", "출력", "bad", "과부하"))
    if heat is not None:
        level = "bad" if memory.above("heat", heat, HOT, 3) else "warn" if memory.above("heat weak", heat, WARM, 2) else "ok"
        found.append(part("temperature", "배터리 온도", level, "배터리 온도가 높음", f"{heat:.0f}°C. 뜨거우면 배터리 수명이 빨리 줄어듭니다.", value=round(heat, 1), unit="celsius"))
    if (tested := "failed" if TEST_FAILED in alarms else report.get("tested")) and not any(one["kind"] == "test" for one in report["parts"]):
        found.append(part("test", "자가 진단", "warn" if tested == "failed" else "ok", "자가 진단에 실패"))
    for number in sorted(alarms & ALARMS.keys()):
        level, kind, what = ALARMS[number]
        if not any(one["kind"] == kind and one["level"] in TROUBLES for one in found) and not (kind == "input" and source == "battery"):
            found = [one for one in found if one["kind"] != kind or kind == "temperature"] + [part(kind, PARTS[kind], level, what)]
    return found


def note_cuts(report: Row, memory: Memory, now: float) -> None:
    """Every time that the power was gone, for the reports. Nobody is told of what is over after a moment, but it is worth knowing how often that happens."""
    source, before = report.get("source"), memory.at or memory.earlier
    goes_on = bool(memory.cuts) and memory.cuts[-1][1] is None
    if source == "battery" and not goes_on:
        since = now - report["seconds"] if report.get("seconds") else now
        memory.cuts = [*(cut for cut in memory.cuts if now - (cut[0] or 0) < 400 * DAY), [max(since, before), None]][-500:]
    elif source and source != "battery" and goes_on:  # Nobody saw the end where it said nothing for a while. Then it lasted at least until the look before.
        began = memory.cuts[-1][0] or now
        memory.cuts[-1][1] = now if 0 <= now - before < 300 else max(began, before)


def judge_loads(report: Row, memory: Memory, now: float) -> list[Row]:
    """The phases and banks of a power unit. What the unit says about itself counts, and else how near it is to its limit."""
    found = []
    for load in report.get("loads") or ():
        share, name = 100 * load["amps"] / load["limit"] if load.get("limit") else None, load["name"]
        load["percent"] = None if share is None else round(share, 1)
        full, near = (share is not None and memory.above(f"load:{name}{end}", share, limit, less) for end, limit, less in (("", FULL, 2), (" weak", BUSY, 5)))
        near = memory.goes_on(f"load:{name}", near or load["level"] == "warn", now, BUSY_FOR)
        load["level"] = "bad" if full or load["level"] == "bad" else "warn" if near else "unknown" if load["level"] == "unknown" and share is None else "ok"
        amps = f"{load['amps']:g}A" + (f" / {load['limit']:g}A" if load.get("limit") else "")
        found.append(part("load", name, load["level"], "과부하" if load["level"] == "bad" else "한계에 가까움", one_line(amps, "차단기가 내려가면 연결된 서버가 꺼집니다."), value=load["amps"], unit="amps"))
    return found


def judge_ports(report: Row, memory: Memory, now: float) -> None:
    ports, span = report["ports"], now - memory.at if memory.at else 0.0
    there = {port["name"] for port in ports.values()}
    if there and not there & memory.ports.keys():  # Not one has the name of before. So another device stands there, or it calls its ports otherwise now.
        memory.ports = {}
    for name, usual in list(memory.ports.items()) if ports else ():  # After a restart a module, or the second switch of a stack, comes later than the others. What was usual for its ports still is.
        if name in there:
            usual.pop("left", None)
        elif now - usual.setdefault("left", now) > ACCEPT_AFTER:
            del memory.ports[name]
        elif report["kind"] == SWITCH and (usual.get("cut") or in_use(usual)):
            # A switch of a stack that dies takes its ports along, and some show a port only while an optic is in it.
            ports[f"gone {name}"] = {"name": name, "note": "", "type": next(iter(ports.values()))["type"], "state": "empty", "speed": None, "since": None, "gone": True}
    if len(ports) > len(there):
        report["ports"] = ports = dict(sorted(ports.items(), key=lambda item: natural(item[1]["name"])))
    elsewhere = {(port.get("peer") or {}).get("name") for port in ports.values() if port["state"] == "up"} - {None, ""}
    for row, port in ports.items():
        usual = memory.ports.setdefault(port["name"], {"habit": -1.0})
        up = port["state"] == "up"
        if up and port.get("peer"):
            usual["peer"] = port["peer"]
        elif up and (usual.get("peer") or {}).get("name") in elsewhere:
            usual.pop("peer")  # It was moved to another port, and something else is plugged in here.
        elif not up and usual.get("peer"):
            port["peer"] = usual["peer"]  # Whoever looks for the cable wants to know where it went.
        if usual["habit"] < 0:  # Seen for the first time. How long it has been like this, it says itself.
            usual["habit"] = 1 - math.exp(-(now - port["since"]) / HABIT) if up and port["since"] else 0.0
        elif 0 < span < HABIT and not usual.get("cut"):
            fade = math.exp(-span / HABIT)
            usual["habit"] = round(1 - (1 - usual["habit"]) * fade if up else usual["habit"] * fade, 5)
        flow(port, row, report, memory, span, now)
        port["level"], port["what"], port["why"] = judge_port(port, usual, now, memory.at or memory.earlier)
        port["meant"] = MEANT.get(port["what"], "")


def natural(name: str) -> list[str | int]:
    """So that port 9 comes before port 10."""
    return [int(piece) if at % 2 else piece for at, piece in enumerate(re.split(r"(\d+)", name.lower()))]


def in_use(usual: Row) -> bool:
    return usual["habit"] >= (IN_USE_KNOWN if usual.get("peer") else IN_USE)


def judge_port(port: Row, usual: Row, now: float, before: float = 0.0) -> tuple[str, str, str]:
    """before: when it was looked at the last time."""
    state, since, speed = port["state"], port["since"], port["speed"]
    if state == "unknown":
        return "unknown", "", ""
    watched = in_use(usual)
    if state == "off" or state != "up" and not watched and not usual.get("cut"):  # Somebody switched it off in the switch, or it is hardly ever in use.
        for key in ("cut", "slow", "speed", "up", "moves"):
            usual.pop(key, None)
        usual["habit"] = 0.0 if state == "off" else usual["habit"]
        return ("off" if state == "off" else "free"), "", ""
    if state != "up":
        # It was still connected when it was looked at before. Some switches do not know when a port changed, and say zero or when they were started.
        cut = usual["cut"] = usual.get("cut") or (since if since and before <= since <= now else now)
        if now - cut > ACCEPT_AFTER:
            usual.update(habit=0.0, cut=None, peer=None)
            port.pop("peer", None)
            return "free", "", ""
        port["cut"] = port["since"] = cut
        # Where a server or another switch is behind it, something does not work now. What else may have been there, nobody knows.
        return ("bad" if usual.get("peer") else "warn"), "연결 끊김", GONE if port.get("gone") else "광모듈이나 케이블이 빠졌습니다." if state == "empty" else ""
    # Looks are a minute apart, so one that comes and goes all the time only moves this time by a minute.
    if usual.pop("cut", None) or since and usual.get("up") and since > usual["up"] + (30 if now - since < 90 else 90):
        usual["moves"] = [*usual.get("moves", ()), since or now][-20:]
    usual["up"] = since or usual.get("up") or now
    moves = usual["moves"] = [at for at in usual.get("moves", ()) if now - at < MOVES_WITHIN]
    usually = usual.get("speed")
    if speed and usually and speed < usually and usually >= FAST:
        usual["slow"] = usual.get("slow") or now
        if now - usual["slow"] < ACCEPT_AFTER:
            return ("warn" if watched else "ok"), "속도가 느려짐", f"{speed_text(usually)} → {speed_text(speed)}"
        if now - usual["slow"] < ACCEPT_AFTER + 3600:
            return "note", "", ""  # It is as slow as before, so the alarm has to end without a word that this was solved.
    if speed:
        usual.update(speed=speed, slow=None)
    if len(moves) >= MOVES:
        return "warn", "자꾸 끊겼다가 붙음", f"한 시간에 {len(moves)}번"
    if port.get("wrong"):
        return "warn", "전송 오류가 늘고 있음", f"15분에 {port['wrong']:,}개. 케이블과 광모듈을 확인하세요."
    return "ok", "", ""


def speed_text(speed: float) -> str:
    return f"{speed / 1e9:g}Gb/s" if speed >= 1e9 else f"{speed / 1e6:g}Mb/s"


def too_many(kept: list[tuple[float, int, int]]) -> int:
    """How many broken ones there were, and zero when that is normal. A few are, also when a cable is plugged in. It has to go on, and to be a share that somebody notices."""
    total = sum(entry[1] for entry in kept)
    return total if total >= WRONG and total >= WRONG_SHARE * sum(entry[2] for entry in kept) and sum(entry[1] > 0 for entry in kept) >= 3 else 0


def flow(port: Row, row: str, report: Row, memory: Memory, span: float, now: float) -> None:
    """How much goes through, and how much of it was broken on its way."""
    after, before = report["counters"].get(row), memory.counters.get(row)
    kept = memory.wrong[port["name"]] = [entry for entry in memory.wrong.get(port["name"], ()) if now - entry[0] < WRONG_WITHIN]
    if after and before and after[0] == before[0] and 1 <= span <= 3600:
        most = port["speed"] / 8 * 1.5 if port["speed"] else 1e13  # A counter that jumped is no traffic.
        for at, key in ((1, "in"), (2, "out")):
            more = grown(before[at], after[at], bool(after[0]))
            if more is not None and more / span <= most:
                port[key] = round(more / span)
        wrong, packets = (sum(grown(before[at], after[at], wide) or 0 for at in places) for places, wide in (((3, 4), False), ((5, 6), True)))
        kept.append((now, wrong, packets))
        port["errors"] = sum(entry[1] for entry in kept)
    if total := too_many(kept):  # Also at the first look after a restart, when there is nothing to compare with yet.
        port["wrong"] = total


# ---------------------------------------------------------------------------
# All devices
# ---------------------------------------------------------------------------


class Asked(NamedTuple):
    """One device and its account. It holds a password, so it never becomes a text."""

    name: str
    address: str
    account: snmp.Account


class Known:
    """What is remembered of a device between two looks."""

    def __init__(self, asked: Asked) -> None:
        self.asked = asked
        self.state = ""  # "ok", "silent" or "refused", and "" before the first look.
        self.due = 0.0
        self.begun = 0.0  # When it was asked for the first time since D-aquila was started.
        self.busy = False
        self.learned: Row = {}
        self.answer: tuple[float, Row] | None = None
        self.took = 0.0  # So long the last look took.
        self.mute: set[str] = set()  # What it did not answer at the last look.
        self.lines: set[str] | None = None  # The lines of its list of the ports when it was asked what it is.
        self.strange = ""  # What the log knows already.


def first_look(address: str, account: snmp.Account, servers: Mapping[str, str]) -> tuple[Row, Row]:
    """What a device is and how it is, for somebody who adds it now and waits for the answer. Raises snmp.Trouble."""
    now = time.time()
    with snmp.Session(address, account, patience=Devices.LONGEST) as session:
        ask = Once(session)
        learned = learn(ask, servers, now)
        return learned, look(ask, learned, now)


MOST_ADDRESSES = 1024


def addresses_in(text: str) -> list[str]:
    """ "192.0.2.0/24", "192.0.2.10-192.0.2.40", "192.0.2.10-40", or several of them with commas. Raises ValueError."""
    found: list[str] = []
    for word in filter(None, re.split(r"[\s,;]+", re.sub(r"\s*[-~–]\s*", "-", text.strip()))):
        if "/" in word:
            network = ipaddress.IPv4Network(word, strict=False)
            if network.num_addresses > MOST_ADDRESSES:
                raise ValueError("too many")
            found += map(str, network.hosts())
            continue
        first, _, last = word.partition("-")
        begin = ipaddress.IPv4Address(first)
        end = ipaddress.IPv4Address(f"{first.rsplit('.', 1)[0]}.{last}" if last.isdigit() else last or first)
        if not 0 <= int(end) - int(begin) < MOST_ADDRESSES:
            raise ValueError("too many" if end > begin else "the wrong way round")
        found += [str(ipaddress.IPv4Address(number)) for number in range(int(begin), int(end) + 1)]
    if len(found) > MOST_ADDRESSES:
        raise ValueError("too many")
    return list(dict.fromkeys(found))


class Devices:
    """Asks every device about once a minute, each in a thread of its own, so that a slow one does not hold up the others."""

    PAUSES = {"ok": 60.0, "silent": 30.0, "refused": 300.0}
    QUICK = 30.0  # A UPS is asked more often. When the power is gone every minute counts.
    GOOD_FOR = 150.0
    LONGEST = 90.0
    SAVE_AGAIN = 900.0  # What is usual moves a little with every look. That need not be written down each time.

    def __init__(self, servers: Callable[[], Mapping[str, str]] = dict, session: Callable[..., Any] = snmp.Session) -> None:
        self.servers = servers  # The MAC addresses of the servers, for the question what is plugged into a port.
        self.session = session
        self.memories: dict[str, Memory] = {}
        self.silent: dict[str, float] = {}  # Since when a device says nothing, or does not take its account any more.
        self.changed = 0.0  # When something changed that has to be written down.
        self._known: dict[str, Known] = {}
        self._lock = threading.Lock()

    def look(self, all_asked: Iterable[Asked]) -> list[threading.Thread]:
        """Ask all that are due, and do not wait for them. This is called again and again."""
        now, begun = time.monotonic(), []
        with self._lock:
            wanted = {asked.name: asked for asked in all_asked}
            for name in [name for name in {*self._known, *self.memories, *self.silent} if name not in wanted]:
                for kept in (self._known, self.memories, self.silent):
                    kept.pop(name, None)
                self.changed = self.changed or now
            for name, asked in wanted.items():
                known = self._known.get(name)
                if known is None or known.asked != asked:
                    known = self._known[name] = Known(asked)  # One with another account begins anew.
                if not known.busy and now >= known.due:
                    known.busy, known.begun = True, known.begun or time.time()
                    begun.append((known, threading.Thread(target=self._look, args=(known,), name="gear", daemon=True)))
        for place, (known, thread) in enumerate(begun):
            try:
                thread.start()
            except RuntimeError:  # The server has no process left for the moment. These are asked at the next look.
                for later, _ in begun[place:]:
                    later.busy = False
                del begun[place:]
                break
        return [thread for _, thread in begun]

    def _look(self, known: Known) -> None:
        name, began, strange, report = known.asked.name, time.monotonic(), "", None
        try:
            report, state = self._read(known), "ok"
        except snmp.Refused:
            state = "refused"
        except snmp.Trouble:
            state = "silent"
        except Exception as exc:  # noqa: BLE001 - one strange answer must not stop the others. The text may hold a secret, so only the place is told.
            line = next((frame.lineno for frame in reversed(traceback.extract_tb(exc.__traceback__)) if os.path.basename(frame.filename) in {"gear.py", "snmp.py"}), "?")
            state, strange = "silent", f"{type(exc).__name__} in line {line}"
            if strange != known.strange:
                log.error("Could not understand what the device %s says (%s)", name, strange)
        with self._lock:
            now = time.monotonic()
            known.strange, known.busy = strange, False
            if self._known.get(name) is not known:
                return  # It was taken out in the meantime, or has another account now.
            if report is not None:
                known.answer, known.took = (began, report), now - began
                self.silent.pop(name, None)
            elif name not in self.silent or (known.state, state) == ("refused", "silent"):  # That it says nothing at all is worse, and that has just begun.
                self.silent[name], self.changed = time.time(), self.changed or now
            pause = self.QUICK if report and report["kind"] in {UPS, ATS} else self.PAUSES[state]
            known.state, known.due = state, max(began + pause - 0.5, 2 * now - began)  # One that needed long for its answers gets a rest that is as long.

    def _read(self, known: Known) -> Row:
        asked, now, learned = known.asked, time.time(), known.learned
        again = not learned or not 0 <= now - learned["at"] < LEARN_AGAIN
        with self.session(asked.address, asked.account, patience=self.LONGEST) as session:
            # An answer that the device gave at the last look and not now only got lost. To ask everything again is better than a hole: without the names of its
            # parts each of them would seem to be pulled out. So it counts only the second time in a row.
            ask = Once(session, None if again else set(learned["mute"]), known.mute if known.state == "ok" else None)
            if again:
                learned, now = self._learn(known, ask, now), time.time()  # That may take long, and the counters are read only after it.
                ask.asked.discard(UPTIME)  # The clock of the device went on as well.
            report = look(ask, learned, now)
            if None not in (learned["uptime"], report["uptime"]) and report["uptime"] < learned["uptime"]:
                learned["at"] = -math.inf  # It was started again. Its ports may have other numbers now.
                learned = self._learn(known, ask, -math.inf)  # Who is plugged in there it only finds out in the next minutes, so it is asked once more then.
                report = look(ask, learned, now)
            elif known.lines is None:
                known.lines = set(ask.columns.get(f"{IF}8", ()))
            elif now - learned["at"] > LEARN_SOON and self._other_ports(known, ask):
                learned["at"] = -math.inf
        learned["uptime"], known.mute = report["uptime"], ask.mute
        with self._lock:
            memory = self.memories.setdefault(asked.name, Memory())
        before = self._importance(memory)
        report = judge(report, memory, now)
        if not self.changed and before != self._importance(memory):
            self.changed = time.monotonic()
        return report

    def _learn(self, known: Known, ask: Once, now: float) -> Row:
        """What it is. The same device that suddenly tells only its name is not a simple one now, of which all is well. A card without its UPS still has a socket."""
        new, old = learn(ask, self.servers(), now), known.learned
        if old and old["kind"] != OTHER and not old["plain"] and new["about"].get("says") == old["about"].get("says"):
            if new["plain"] or new["kind"] == OTHER and (old["kind"] != SWITCH or not new["ports"] and not new["parts"]):
                raise snmp.Silent("nothing about it came back")
        known.learned, known.lines = new, None
        return new

    @staticmethod
    def _other_ports(known: Known, ask: Once) -> bool:
        """Whether a port is new in its list or gone from it: somebody plugged in an optic or pulled one out, or a switch of a stack has started or died."""
        before, after = known.lines, ask.columns.get(f"{IF}8", {}).keys()
        if before == after:
            return False
        new = sorted(after - before)[:200]
        said = ask.get(*(f"{IF}{column}.{row}" for row in new for column in (2, 3)))
        return bool((before - after) & known.learned["ports"].keys()) or any(is_port(whole(said.get(f"{IF}3.{row}")), words(said.get(f"{IF}2.{row}"))) for row in new)

    @staticmethod
    def _importance(memory: Memory) -> Row:
        """What must not get lost, without what moves all the time."""
        data = memory.as_data()
        wrong = {name: kept[-1][0] // 300 for name, kept in data["wrong"].items()}  # Errors that go on are other ones at every look.
        ports = {name: {key: value for key, value in row.items() if key not in {"habit", "moves", "up"}} for name, row in memory.ports.items()}
        return {**data, "uptime": None, "at": None, "wrong": wrong, "parts": dict(memory.parts), "began": dict(memory.began), "ports": ports}

    def rename(self, old: str, new: str) -> None:
        """It is called differently from now on. What is usual for it stays."""
        with self._lock:
            for kept in (self._known, self.memories, self.silent):
                if old in kept:
                    kept[new] = kept.pop(old)
            if new in self._known:
                self._known[new].asked = self._known[new].asked._replace(name=new)
            self.changed = time.monotonic()

    def accept(self, name: str, kind: str, called: str) -> bool:
        """Somebody pulled out a cable or a part, or changed it, and means it like that. From now on this is how it has to be."""
        with self._lock:
            memory, known = self.memories.get(name), self._known.get(name)
            report = known.answer[1] if known and known.answer else None
            if memory is None or report is None:
                return False
            several = [one for one in (report["ports"].values() if kind == "port" else report["parts"]) if one["name"] == called and one["level"] in TROUBLES and (kind == "port" or one["kind"] == kind)]
            if kind == "port":
                usual, several = memory.ports.get(called, {}), [one for one in several if one["what"] in MEANT]
                if several and usual.get("cut"):
                    memory.ports[called] = {"habit": 0.0}
                elif several:
                    usual.update(speed=None, slow=None)
            elif kind in REMEMBERED and several:
                memory.parts.pop(f"{kind}:{called}", None)
            else:
                several = []
            for one in several:
                level = "note" if kind != "port" else "ok" if one["state"] == "up" else "free"
                one.update(level=level, what="", why="", **({"peer": None, "cut": None} if level == "free" else {}))
            if kind != "port":  # One that is not there is not in the list either.
                report["parts"] = [one for one in report["parts"] if one not in several or not one.get("gone")]
            report["level"] = worst_of(report)
            self.changed, known.due = time.monotonic(), 0.0
            return bool(several)

    def take(self, asked: Asked, learned: Row, report: Row) -> None:
        """The first answer of a new one, so that it need not be asked again at once."""
        known, now = Known(asked), time.monotonic()
        with self._lock:
            memory = self.memories.setdefault(asked.name, Memory())
        known.learned, known.state, known.due = learned, "ok", now + self.QUICK
        known.answer = now, judge(report, memory, report["looked"])
        with self._lock:
            self._known[asked.name] = known
            self.silent.pop(asked.name, None)
            self.changed = now

    def rows(self, all_asked: Iterable[Asked] | None = None) -> list[Row]:
        """Every device as it is now. Of one that says nothing the last words stay, but they no longer say how it is. all_asked: these, and nobody may have asked them yet."""
        found, now = [], time.monotonic()
        with self._lock:
            for name, known in (self._known if all_asked is None else {asked.name: self._known.get(asked.name) or Known(asked) for asked in all_asked}).items():
                memory, report = self.memories.get(name) or Memory(), known.answer[1] if known.answer else {}
                fresh = known.answer is not None and now - known.answer[0] < max(self.GOOD_FOR, 3 * known.took + 60)  # A slow one is asked less often, see _look().
                reach = "ok" if fresh else known.state if known.state in {"refused", "silent"} else "new"  # Silent is one that was asked and gave no answer. Where nobody asked, nobody knows.
                row = {
                    "name": name, "address": known.asked.address, "reach": reach, "since": None if fresh else self.silent.get(name), "asked": known.begun, "restarts": list(memory.restarts), "cuts": [list(cut) for cut in memory.cuts], "kind": OTHER, "parts": [], "ports": {}, "level": "unknown",
                    "sockets": len(memory.ports), "near": sorted({peer["name"] for port in memory.ports.values() if (peer := port.get("peer")) and peer.get("name")}), **memory.about, **report,
                }
                found.append(row if fresh else unknown_now(row))
        return found

    def load(self, data: Any) -> None:
        devices = data.get("devices") if isinstance(data, Mapping) else None
        for name, one in devices.items() if isinstance(devices, Mapping) else ():
            self.memories[str(name)] = Memory(one)
            if isinstance(one, Mapping) and isinstance(one.get("silent"), (int, float)):
                self.silent[str(name)] = one["silent"]

    def as_data(self) -> Row:
        with self._lock:
            self.changed = 0.0
            return {"devices": {name: {**memory.as_data(), **({"silent": self.silent[name]} if name in self.silent else {})} for name, memory in self.memories.items()}}


NOW_ONLY = {"load", "watts", "charge", "minutes", "source", "battery", "heat", "loads", "alarms", "volts_in", "volts_out", "outlets", "seconds", "replace", "tested", "testing", "using"}


def unknown_now(row: Row) -> Row:
    """How it was is not how it is."""
    return {
        **{key: value for key, value in row.items() if key not in NOW_ONLY}, "level": "unknown", "last": (row.get("source"), row.get("minutes")), "parts": [{**one, "level": "unknown", "what": "", "why": "", "value": None} for one in row["parts"]],
        "ports": {number: {**port, "state": "unknown", "level": "unknown", "what": "", "why": "", "in": None, "out": None} for number, port in row["ports"].items()},
    }


# ---------------------------------------------------------------------------
# For the page
# ---------------------------------------------------------------------------

INSIDE = {"uptime", "counters", "seconds", "says", "looked", "high", "testing", "last", "sockets", "near", "cuts", "lost", "asked"}  # What only this program needs.


def short_port(port: Row) -> Row:
    """A port for a drawing of the front of a switch."""
    peer = (port.get("peer") or {}).get("name")
    return {key: value for key, value in {**{key: port.get(key) for key in ("name", "type", "state", "level", "speed", "management", "what")}, "peer": peer}.items() if value not in (None, "")}


def in_short(row: Row) -> Row:
    """A device for the list of all of them: what it is, how it is, and only those parts that somebody has to look at."""
    ports = list(row["ports"].values())
    return {
        **{key: value for key, value in row.items() if key not in INSIDE | {"parts", "ports"}}, "ports": [short_port(port) for port in ports],
        "parts": sum(one["level"] != "empty" for one in row["parts"]), "troubles": [one for one in (*row["parts"], *ports) if one["level"] in TROUBLES], "noted": never_fine(row),
    }


def for_the_page(row: Row) -> Row:
    """Everything about one device."""
    return {**{key: value for key, value in row.items() if key not in INSIDE - {"looked", "says", "cuts"}}, "ports": list(row["ports"].values()), "troubles": [one for one in (*row["parts"], *row["ports"].values()) if one["level"] in TROUBLES], "noted": never_fine(row)}


LETTERS = {"up": "u", "off": "o", "unknown": "?"}
OF_THE_FACE = ("kind", "reach", "level", "source", "battery", "charge", "minutes", "load", "loads", "watts", "using", "replace", "heat", "outlets")


def for_the_racks(row: Row) -> Row:
    """What its front shows, for everybody who may see the racks: no address, no number, and one letter for every socket."""
    return {
        **{key: row[key] for key in OF_THE_FACE if row.get(key) not in (None, "", [])},
        "ports": "".join(letter_of(port) for port in row["ports"].values() if not port.get("management")),
        "wide": any(port["type"] != "ethernet" for port in row["ports"].values() if not port.get("management")),
        "inputs": {one["name"]: one["level"] for one in row["parts"] if one["kind"] == "input"},
        "watched": bool(row["parts"]),
        "troubles": [{key: one[key] for key in ("name", "state", "what", "level") if one.get(key)} for one in (*row["parts"], *row["ports"].values()) if one["level"] in TROUBLES][:4],
    }


def letter_of(port: Row) -> str:
    if port["level"] == "bad":
        return "b"
    if port["level"] == "warn":
        return "w" if port["state"] == "up" else "c"
    return LETTERS.get(port["state"], "f")


def condition(row: Row) -> str:
    """How the racks show it, in the words that they have for servers."""
    if row["reach"] != "ok":
        return "down" if row["reach"] == "silent" else "unknown"
    return "warn" if row["level"] in TROUBLES else "watched"


def counted(rows: Iterable[Row]) -> Row:
    """For the overview: how many there are, and how many of them somebody has to look at."""
    rows = list(rows)
    levels = [{"silent": "bad", "refused": "warn", "new": "unknown"}.get(row["reach"], row["level"]) for row in rows]
    return {
        "count": len(rows), **{level: levels.count(level) for level in ("bad", "warn")}, "noted": sum(row["reach"] == "ok" and bool(never_fine(row)) for row in rows), "unknown": bool(rows) and levels.count("unknown") == len(rows),
        "devices": [{key: row[key] for key in ("name", "label", "kind", "model", "maker", "address", "serial", "serials") if row.get(key)} for row in rows],  # So that the search finds them.
    }


HISTORY_OF = {"watts": "watts", "load": "load", "charge": "charge"}


def for_the_graphs(rows: Iterable[Row]) -> dict[str, float]:
    """The numbers of now, by "gear:NAME:WHAT"."""
    found: dict[str, float] = {}
    for row in rows:
        if row["reach"] != "ok":
            continue
        values = {what: row.get(key) for what, key in HISTORY_OF.items()}
        ports = [port for port in row["ports"].values() if not port.get("management")]
        if row.get("loads") and values["watts"] is None:
            values["amps"] = sum(load["amps"] for load in row["loads"] if load["kind"] == row["loads"][0]["kind"])
        for way in ("in", "out"):
            several = [port[way] for port in ports if port.get(way) is not None]
            values[way] = sum(several) if several else None
        found.update({f"{id_of(row['name'])}:{what}": float(value) for what, value in values.items() if value is not None})
    return found


# ---------------------------------------------------------------------------
# What the alarms say
# ---------------------------------------------------------------------------

DOWN_KIND, FAILED_KIND, POWER_KIND, LINK_KIND = "gear.down", "gear.failed", "ups.power", "link.down"
ALL_KINDS = {DOWN_KIND, FAILED_KIND, POWER_KIND, LINK_KIND}
OF_THE_POWER = {"output", "battery", "load", "input", "charger", "bypass", "fuse", "test"}


def kind_of(row: Row, one: Row) -> str:
    return POWER_KIND if row["kind"] in {UPS, ATS} and one["kind"] in OF_THE_POWER or one["kind"] == "load" else FAILED_KIND


SILENT_TITLES = {SWITCH: "{} 스위치 응답 없음", UPS: "{} UPS 응답 없음", PDU: "{} 랙 전원 장치 응답 없음", ATS: "{} 전원 전환 장치 응답 없음", OTHER: "{} 네트워크 장비 응답 없음"}
PREFIX = "gear:"


def id_of(name: str) -> str:
    """What a device is called in the lists of all servers, where one of them may have the same name."""
    return f"{PREFIX}{name}"


def is_gear(server: Any) -> bool:
    return isinstance(server, str) and server.startswith(PREFIX)


def findings(rows: Iterable[Row], quiet: Callable[[str], bool] = lambda _name: False, open_now: Mapping[str, str] | None = None) -> Findings:
    """What is wrong with the devices now.

    quiet: whether this server says itself when its cable is cut, so that nobody is told twice.
    open_now: the problems that people know of, and whose they are. Whatever of them a device does not have any more is over.
    """
    found, there = Findings(), set()
    for row in rows:
        name, label, about = row["name"], row.get("label") or row["name"], one_line(KINDS[row["kind"]], " ".join(filter(None, [row.get("maker"), row.get("model")])))
        server = id_of(name)
        there.add(server)
        if row["reach"] == "silent" and row["since"]:
            since = max(row["since"], row.get("asked") or 0)  # After a weekend without power the switches need longer to start than D-aquila. The time before does not count.
            found.bad.append(Problem(DOWN_KIND, name, SILENT_TITLES[row["kind"]].format(label), one_line(last_words(row), about), since, server=server))
        elif row["reach"] == "refused":
            found.good.add(f"{DOWN_KIND}:{name}")
            found.bad.append(Problem(DOWN_KIND, f"{name} weak", f"{label} 상태를 볼 수 없음", one_line("장비가 계정을 거절합니다. 관리/설정의 '연결'에서 계정을 다시 적으세요.", about), row["since"], server=server))
        if row["reach"] != "ok":
            continue
        found.good |= {f"{DOWN_KIND}:{name}", f"{DOWN_KIND}:{name} weak"}
        keys = {f"{DOWN_KIND}:{name}", *(f"{kind_of(row, one)}:{name}:{one['kind']}:{one['name']}" for one in row["parts"]), *(f"{LINK_KIND}:{name}:port {port['name']}" for port in row["ports"].values())}
        # These parts of a UPS are only there while something is wrong with them, see judge_ups(). No other part has one of these names.
        passing = {f"{kind_of(row, {'kind': kind})}:{name}:{kind}:{called}" for kind, called in (("other", "관리 카드"), ("load", "출력"), *((kind, PARTS[kind]) for _, kind, _ in ALARMS.values()))} if row["kind"] == UPS else set()
        for key, whose in (open_now or {}).items():
            plain = key.removesuffix(" weak").removesuffix(" severe")
            if whose == server and plain not in keys and not row.get("lost"):  # A card that lost its UPS cannot say that anything is over.
                (found.good if plain in passing else found.gone).add(key)
        for one in row["parts"]:
            began = row["looked"] - row["seconds"] if one["kind"] == "output" and row.get("source") == "battery" and row.get("seconds") else None
            tell(found, f"{kind_of(row, one)}:{name}:{one['kind']}:{one['name']}", one, f"{label} {in_a_title(row['kind'], one)}", one_line(one["why"], about), server, began)
        for port in row["ports"].values():
            peer = (port.get("peer") or {}).get("name") or ""
            if port["level"] in TROUBLES and port.get("meant") and peer and quiet(peer):
                continue  # A server says itself that its cable is cut or slow. That it comes and goes, or that things break on the way, only the switch sees.
            behind = f"연결된 장비: {peer}" if peer else f"메모: {port['note']}" if port.get("note") else ""
            tell(found, f"{LINK_KIND}:{name}:port {port['name']}", port, f"{label} {of_a_port(port)}", one_line(port["why"], behind, about), server, port.get("cut"))
    found.gone |= {key for key, whose in (open_now or {}).items() if is_gear(whose) and whose not in there}
    return found


# Behind a name that has the word already: "차단기 3 내려감".
SHORTER = {"차단기가 내려감": "내려감", "차단기 뒤쪽 전기가 끊김": "뒤쪽 전기가 끊김", "퓨즈가 끊어짐": "끊어짐", "온도가 높음": "높음"}


def in_a_title(device: str, one: Row) -> str:
    """What is wrong with a part, with its name where that says more: "팬 2 고장", "B3 차단기가 내려감", "차단기 3 내려감", "온도가 높음"."""
    name, what, word = one["name"], one["what"], PARTS.get(one["kind"], "")
    if not what:
        what = "고장" if one["level"] == "bad" else "이상 징후"
        return what if device == UPS and one["kind"] == "other" else f"{name} {what}"
    if one["kind"] in {"output", "battery", "test", "other"} or device == UPS and one["kind"] != "fan" or name == word:
        return what
    return f"{name} {SHORTER.get(what, what) if name.startswith(word) and what.startswith(word) else what}"


def never_fine(row: Row) -> list[Row]:
    """The power supplies and fans that were not well when somebody looked for the first time, and are not to this day, see judge_parts(). No alarm speaks of them. Any other note says only what a part says already."""
    return [{"kind": one["kind"], "name": one["name"]} for one in row.get("parts") or () if one["level"] == "note" and one["kind"] in REMEMBERED]


def of_a_port(port: Row) -> str:
    return f"{PORT} {port['name']} {port['what']}"


def last_words(row: Row) -> str:
    source, minutes = row.get("last") or ("", None)
    if source == "battery":  # The switch in front of its card may have lost the power, or it is empty by now.
        return one_line("마지막으로 봤을 때 정전으로 배터리를 쓰고 있었습니다.", f"그때 남은 시간은 약 {minutes:.0f}분이었습니다." if minutes is not None else "", "이 UPS에 연결된 서버가 켜져 있는지 바로 확인하세요.")
    return "관리 주소에서 답이 없습니다. 전원과 네트워크 연결을 확인하세요."


def tell(found: Findings, key: str, one: Row, title: str, detail: str, server: str, since: float | None) -> None:
    level, (kind, place) = one["level"], key.split(":", 1)
    if level == "unknown":
        return
    end = " severe" if one.get("severe") else "" if level == "bad" else " weak" if level == "warn" else None
    if end is not None:
        found.bad.append(Problem(kind, f"{place}{end}", title, detail, since, server=server))
    # What is worse than now is over. Something milder may still be true, so nothing is said of it.
    milder = {" severe": (), "": (" severe",), " weak": (" severe", "")}.get(end, (" severe", "", " weak")) if end is not None else (" severe", "", " weak")
    # A cable that people live without, a port that is switched off, or a word that another alarm says now: nobody looks after that any more, but it was not solved.
    (found.good if end is not None or level == "ok" else found.gone).update(f"{key}{other}" for other in milder)
