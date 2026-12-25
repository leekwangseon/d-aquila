"""What only one maker of switches, UPS and power units has, a line for each thing. gear.py reads it.

What the standards have (ports, sensors, a UPS of RFC 1628) is not in here, because it works for every maker. To add a maker:

1. find its number: the device tells it in sysObjectID, 1.3.6.1.4.1.NUMBER
2. add its name to NAMES
3. add a Maker with the lines for what the standards do not have. The numbers and what they mean stand in the MIB of the maker

An OID that ends with .0 is one value, and any other is the column of a table. A device that does not know a line is no problem: the line
is left out. So a line for a rare model does no harm to the others.

The words for people are Korean, like every other text of the server.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import NamedTuple


OK, WARN, BAD, EMPTY, UNKNOWN = "ok", "warn", "bad", "empty", "unknown"
SWITCH, UPS, PDU, ATS = "switch", "ups", "pdu", "ats"

# The enterprise numbers of IANA. A maker that is not in here is shown with what the device says about itself.
NAMES = {
    "9": "Cisco", "11": "HP", "43": "3Com", "171": "D-Link", "207": "Allied Telesis", "232": "HPE", "259": "Edgecore", "318": "APC", "476": "Vertiv", "534": "Eaton", "674": "Dell", "705": "Eaton",
    "850": "Tripp Lite", "890": "Zyxel", "935": "", "1588": "Brocade", "1718": "Server Technology", "1916": "Extreme", "1991": "Ruckus", "2011": "Huawei", "2254": "Delta", "2606": "Rittal", "2636": "Juniper",
    "3808": "CyberPower", "4413": "", "4526": "NETGEAR", "4555": "Socomec", "4881": "Ruijie", "5491": "Riello", "6027": "Dell", "6486": "Alcatel-Lucent", "8072": "", "10876": "Supermicro",
    "11863": "TP-Link", "13742": "Raritan", "14988": "MikroTik", "19536": "Panduit", "21239": "Vertiv", "21317": "ATEN", "25506": "HPE", "30065": "Arista", "30966": "FS", "33049": "NVIDIA", "38446": "Enlogic",
    "40310": "NVIDIA", "41112": "Ubiquiti", "47196": "HPE Aruba", "52642": "FS",
}

# Where a device writes its model in the text about itself. The first ones are finer than what stands in its list of parts, and the others are not.
SAYS_MODEL = (r"HwSku:\s*([^\s\"]+)", r"running on an? Arista Networks (\S+)", r"Juniper Networks, Inc\. (\S+)", r"\bSeries:\s*(\S+)", r"System Type:\s*(\S+)", r"^(\S+)\s+Huawei Versatile Routing", r"^NETGEAR (\S+)")
SAYS_SERIES = (r"(?:\bIOS|\(tm\)|Software[^,]*,) ([^\s(]\S*) Software \(", r"\bModel:\s*(\S+)")
SAYS_FIRMWARE = (
    r"SONiC Software Version:\s*(\S+)", r"\bEOS version (\S+)", r"\bJUNOS ([^\s,]+)", r"Application Software Version:\s*(\S+)", r"\bOS Version:\s*(\S+)", r"\bVersion ([^\s,]+)", r"\brevision:? ([^\s,]+)",
    r"^NETGEAR [^,]+, ([\d.]+)", r"^Cumulus.Linux (\S+)",
)
# Open systems (SONiC) put the maker in front of the model.
IN_FRONT = {
    "accton": "Edgecore", "edgecore": "Edgecore", "acs": "NVIDIA", "mellanox": "NVIDIA", "nvidia": "NVIDIA", "arista": "Arista", "celestica": "Celestica", "cel": "Celestica", "cisco": "Cisco", "dell": "Dell", "dellemc": "Dell",
    "force10": "Dell", "juniper": "Juniper", "nokia": "Nokia", "quanta": "Quanta", "ufispace": "UfiSpace", "supermicro": "Supermicro", "ingrasys": "Ingrasys", "delta": "Delta", "ragile": "Ragile", "micas": "Micas",
}

WORDS = {"series", "model", "serial", "firmware", "called"}  # These are text. Everything else is a number or a word of ours.


class Get(NamedTuple):
    """A text, or a number: what it is, where, and by how much to multiply it to have watts, percent, minutes and °C."""

    what: str
    oid: str
    scale: float = 1.0
    take: str = "first"  # Or sum, max and min of all rows.
    none: frozenset[int] = frozenset()  # What it says when it does not know.
    ends: str = ""  # Only the rows whose number ends so.
    digits: str = ""  # The column that says how many digits stand behind the point.


class Choice(NamedTuple):
    """A number that stands for a word."""

    what: str
    oid: str
    words: Mapping[int, str | bool]


class State(NamedTuple):
    """How parts are: a fan, a power supply. name: the column with their names, or "=" and one name for it. why: a few words for the title of an alarm."""

    kind: str
    oid: str
    levels: Mapping[int, str]
    name: str = ""
    why: Mapping[int, str] = {}
    ends: str = ""
    bits: bool = False  # Several of the numbers can be added up. The worst one counts.
    only: tuple[str, frozenset[int]] | None = None  # Only the rows that have one of these numbers in another column.
    deep: int = 0  # Only the rows whose number has so many numbers. By that some makers tell their old lists from the new ones.
    skip: int = 0  # So many numbers at the beginning of a row mean nothing to somebody who looks for the part.


class Measure(NamedTuple):
    """What sensors measure: temperature in °C, a fan in turns a minute. limits: the columns from which on it is a warning, and bad."""

    kind: str
    oid: str
    scale: float = 1.0
    name: str = ""
    none: frozenset[int] = frozenset()
    warn: str = ""
    bad: str = ""
    state: str = ""  # What the device itself thinks of the value, and what the numbers there mean.
    levels: Mapping[int, str] = {}
    deep: int = 0


class Either(NamedTuple):
    """The same parts in several lists. The first list that says something about them counts, so that one fan is not two."""

    several: tuple[State | Measure, ...]


class Load(NamedTuple):
    """The current of every phase, bank or inlet in amperes, how much it may be, and what the unit itself says about that."""

    kind: str
    amps: str
    scale: float = 1.0
    limit: str = ""
    limit_scale: float = 1.0
    state: str = ""
    levels: Mapping[int, str] = {}
    name: str = ""
    ends: str = ""
    digits: str = ""
    limit_digits: str = ""
    only: tuple[str, frozenset[int]] | None = None  # Only the rows that have one of these numbers in another column.
    limit_at: str = ""  # The column with the number under which the limit stands, where that is not the number of the row.


class Named(NamedTuple):
    """A reading in a long list where every line has a name: "watts", or what kind of load it is. The part of the name in brackets is what it is called here."""

    what: str
    pattern: str
    names: str
    values: str
    scales: str  # By how much to multiply it. Minus ten means: divide it by ten.
    limit: str = ""  # The name of its limit, with {} for the part in brackets.


class Alarms(NamedTuple):
    """What a UPS complains about: which alarm of the standard each number of the maker is. ALARMS in gear.py has the words for those.

    on: for a list of flags, what a flag says that is up. Without it the values themselves tell the numbers.
    """

    oid: str
    means: Mapping[int, int]
    on: int | None = None


class Outlets(NamedTuple):
    """The sockets of a power unit: how many are switched on."""

    oid: str
    on: frozenset[int]
    off: frozenset[int]


class Maker(NamedTuple):
    numbers: tuple[str, ...]
    kind: str
    things: tuple[Get | Choice | State | Measure | Either | Load | Outlets | Named | Alarms, ...]
    instead: bool = False  # Only for a UPS that does not know the standard.
    says: str = ""  # Only for devices that have this in the text about themselves. Without numbers it is for all of those.
    has: str = ""  # Only for devices that have this column.


def some(*numbers: int) -> frozenset[int]:
    return frozenset(numbers)


TICKS_TO_MINUTES = 1 / 6000
TICKS_TO_SECONDS = 1 / 100
LOW_HIGH = {1: OK, 2: OK, 3: WARN, 4: BAD}  # Little load is no trouble. Some makers call that one, and some two.

ENTITY_NAME, ENTITY_CLASS = "1.3.6.1.2.1.47.1.1.1.1.7", "1.3.6.1.2.1.47.1.1.1.1.5"
SUPPLIES, FANS = (ENTITY_CLASS, some(6)), (ENTITY_CLASS, some(7))  # Lists that have a line for everything in a switch.
CISCO, CISCO_SMALL, DELL_OS10, DELL_OS9, DELL_N = "1.3.6.1.4.1.9.9.", "1.3.6.1.4.1.9.6.1.101.", "1.3.6.1.4.1.674.11000.5000.100.4.1.", "1.3.6.1.4.1.6027.3.", "1.3.6.1.4.1.674.10895."
ARUBA_CX, ARUBA_S, COMWARE, JUNIPER = "1.3.6.1.4.1.47196.4.1.1.3.11.", "1.3.6.1.4.1.11.2.14.11.", "1.3.6.1.4.1.25506.", "1.3.6.1.4.1.2636.3.1.13.1."
HUAWEI, EXTREME, VOSS, BAYSTACK = "1.3.6.1.4.1.2011.5.25.31.1.1.", "1.3.6.1.4.1.1916.1.1.1.", "1.3.6.1.4.1.2272.1.", "1.3.6.1.4.1.45.1.6.3.3.1.1."
NETGEAR, SUPERMICRO, FS = "1.3.6.1.4.1.4526.", "1.3.6.1.4.1.10876.101.1.81.", "1.3.6.1.4.1.52642."

ENVMON = {1: OK, 2: WARN, 3: BAD, 4: BAD, 5: EMPTY, 6: BAD}  # Cisco, and those who took it over from there.
# One is any other reason to be off, and at times an empty place. So it counts only for a part that worked before, like everything that is bad.
FRU = {1: BAD, 2: OK, 3: EMPTY, 4: BAD, 5: BAD, 6: BAD, 7: BAD, 8: BAD, 9: WARN, 10: BAD, 11: BAD, 12: WARN}
UP_DOWN = {1: OK, 2: BAD, 3: WARN, 4: UNKNOWN, 5: WARN, 6: EMPTY, 7: BAD, 8: BAD}
ACTIVE = {1: OK, 2: BAD, 3: EMPTY, 4: UNKNOWN}
FASTPATH, FASTPATH_OLD = {1: EMPTY, 2: OK, 3: BAD, 4: OK, 5: BAD, 6: BAD, 7: WARN}, {1: OK, 2: BAD, 3: OK, 4: BAD, 5: EMPTY}
FASTPATH_HEAT = {0: OK, 1: OK, 2: WARN, 3: BAD, 4: BAD, 5: EMPTY}
HH3C = {
    1: UNKNOWN, 2: OK, 3: BAD, 4: EMPTY, 5: WARN, 11: BAD, 21: BAD, 22: WARN, 23: BAD, 31: BAD, 32: BAD, 33: BAD, 34: WARN, 35: WARN, 36: WARN, 37: WARN, 41: BAD, 51: BAD, 61: BAD, 71: BAD, 81: BAD, 91: BAD,
}
ARUBA_SUPPLY = {1: OK, 2: EMPTY, 3: BAD, 4: BAD, 5: BAD, 6: BAD, 7: WARN, 8: UNKNOWN, 9: WARN, 10: WARN, 11: OK, 12: EMPTY, 13: BAD, 14: BAD, 15: BAD, 16: BAD, 17: BAD}
ARUBA_S_STATE = {1: UNKNOWN, 2: BAD, 3: WARN, 4: OK, 5: EMPTY}
JUNOS = {1: UNKNOWN, 2: OK, 3: OK, 4: WARN, 5: WARN, 6: BAD, 7: OK}
RUIJIE = {1: EMPTY, 2: BAD, 3: WARN, 4: OK, 5: BAD, 6: UNKNOWN}
BAY = {1: UNKNOWN, 2: UNKNOWN, 3: EMPTY, 4: EMPTY, 5: OK, 6: WARN, 7: WARN, 8: WARN, 9: WARN, 10: BAD}


def fastpath(base: str, before: Mapping[int, str] = FASTPATH) -> tuple[Either, ...]:
    """Broadcom writes this software, and many sell it. before: what the numbers meant when the rows still had one number."""
    return (
        Either((State("fan", f"{base}1.6.1.3", FASTPATH, deep=2), State("fan", f"{base}1.6.1.3", before, deep=1))), Either((State("supply", f"{base}1.7.1.3", FASTPATH, deep=2), State("supply", f"{base}1.7.1.3", before, deep=1))),
        Either((Measure("temperature", f"{base}1.8.1.5", state=f"{base}1.8.1.4", levels=FASTPATH_HEAT, deep=2), Measure("temperature", f"{base}1.8.1.4", state=f"{base}1.8.1.3", levels=FASTPATH_HEAT, deep=1))),
    )


def accton(base: str) -> tuple[State | Measure, ...]:
    """Edgecore, and one of the four kinds of switches that FS sells."""
    return (
        State("fan", f"{base}1.1.9.1.3", {1: OK, 2: BAD}), State("supply", f"{base}1.1.6.1.3", {1: EMPTY, 2: OK, 3: BAD}), Measure("temperature", f"{base}1.1.11.1.3"),
        State("other", f"{base}1.1.4.0", {3: OK, 4: WARN, 5: BAD, 6: BAD}, called("본체")),
    )


def called(name: str, number: str = "") -> str:
    """In the place of a column with names: this is what it is called. Of several, each gets a number behind that."""
    return f"={name} {number}".rstrip()


THIS = "{what}"  # The number of the model itself, where the lists of a maker lie below it.

APC_UPS, APC_PDU, APC_PDU2, APC_ATS = "1.3.6.1.4.1.318.1.1.1.", "1.3.6.1.4.1.318.1.1.12.", "1.3.6.1.4.1.318.1.1.26.", "1.3.6.1.4.1.318.1.1.8."
XUPS, EPDU = "1.3.6.1.4.1.534.1.", "1.3.6.1.4.1.534.6.6.7."
CYBER_UPS, CYBER_PDU, CYBER_PDU2, CYBER_ATS = "1.3.6.1.4.1.3808.1.1.1.", "1.3.6.1.4.1.3808.1.1.3.", "1.3.6.1.4.1.3808.1.1.6.", "1.3.6.1.4.1.3808.1.1.5."
MGE, HPE_UPS, HPE_PDU, HPE_PDU3 = "1.3.6.1.4.1.705.1.", "1.3.6.1.4.1.232.165.3.", "1.3.6.1.4.1.232.165.7.", "1.3.6.1.4.1.232.165.11."
NETAGENT, PHOENIXTEC, SOCOMEC = "1.3.6.1.4.1.935.1.1.1.", "1.3.6.1.4.1.935.10.1.1.", "1.3.6.1.4.1.4555.1.1.7.1."
DELTA_UPS, LIEBERT_UPS, DELL_UPS = "1.3.6.1.4.1.2254.2.4.", "1.3.6.1.4.1.476.1.42.3.", "1.3.6.1.4.1.674.10902.2."
APC_ATS5, EATON_ATS, EATON_ATS30, RIELLO_ATS, OTHER_ATS = "1.3.6.1.4.1.318.1.1.33.", "1.3.6.1.4.1.534.10.2.", "1.3.6.1.4.1.534.10.1.", "1.3.6.1.4.1.5491.12.2.", "1.3.6.1.4.1.37662.1.2.2.1.1."
RARITAN, SENTRY3, SENTRY4, GEIST = "1.3.6.1.4.1.13742.6.", "1.3.6.1.4.1.1718.3.", "1.3.6.1.4.1.1718.4.1.", "1.3.6.1.4.1.21239.5.2."
DELL_PDU, LIEBERT_PDU, RITTAL = "1.3.6.1.4.1.674.10903.200.2.200.", "1.3.6.1.4.1.476.1.42.3.8.", "1.3.6.1.4.1.2606.7.4."
PANDUIT, ATEN, APC_EASY = "1.3.6.1.4.1.19536.10.1.", "1.3.6.1.4.1.21317.1.3.2.2.2.", "1.3.6.1.4.1.318.1.1.30."

TRIPPED = "차단기가 내려감"
NO_POWER, ONE_LEFT, REDUNDANT, OVERLOADED = "들어오는 전원이 끊김", "한쪽 전원만 쓸 수 있음", called("전원 이중화"), "과부하"
# Server Technology has one list for everything. What is low there is not in it: little load is no trouble.
SENTRY = {0: OK, 6: OK, 8: WARN, 10: WARN, 11: BAD, 12: BAD, 13: BAD, 14: OK, 15: OK, 16: WARN, 17: BAD, 18: BAD, 19: OK, 20: BAD}
RARITAN_LOAD = {2: OK, 3: OK, 4: OK, 5: WARN, 6: BAD}


def enlogic(base: str, serial: int = 12, firmware: int = 14) -> tuple[Get | State | Load | Outlets, ...]:
    """Enlogic builds these, and APC sells them as NetShelter Advanced. All is well at five there. The older ones have two columns less in the list of what they are."""
    levels = {0: EMPTY, 1: BAD, 2: WARN, 3: OK, 4: OK, 5: OK, 6: BAD}  # Zero: this model has no such breaker.
    return (
        Get("model", f"{base}1.2.1.10"), Get("serial", f"{base}1.2.1.{serial}"), Get("firmware", f"{base}1.2.1.{firmware}"), Get("watts", f"{base}2.4.1.4", take="sum"),
        Load("phase", f"{base}3.4.1.5", 0.01, f"{base}3.2.1.6", 0.01, f"{base}3.4.1.3", levels),
        Load("bank", f"{base}4.4.1.5", 0.01, f"{base}4.2.1.7", 0.01, f"{base}4.4.1.4", levels, f"{base}4.4.1.3"),
        State("breaker", f"{base}4.4.1.4", {0: EMPTY, 1: OK, 2: OK, 3: OK, 4: OK, 5: OK, 6: BAD}, f"{base}4.4.1.3", {6: TRIPPED}),
        Outlets(f"{base}5.4.1.4", some(1), some(0)),
    )


MAKERS: tuple[Maker, ...] = (
    # ---- Switches ---------------------------------------------------------------------------------------------------------------------
    # What the standards have about fans, power supplies and temperatures is enough for Arista and NVIDIA.
    Maker(("9",), SWITCH, (
        Either((State("fan", f"{CISCO}13.1.4.1.3", ENVMON, f"{CISCO}13.1.4.1.2"), State("fan", f"{CISCO}117.1.4.1.1.1", {1: UNKNOWN, 2: OK, 3: BAD, 4: WARN}, ENTITY_NAME))),
        Either((State("supply", f"{CISCO}13.1.5.1.3", ENVMON, f"{CISCO}13.1.5.1.2"), State("supply", f"{CISCO}117.1.1.2.1.2", FRU, ENTITY_NAME, only=SUPPLIES))),
        Measure("temperature", f"{CISCO}13.1.3.1.3", name=f"{CISCO}13.1.3.1.2", none=some(0), state=f"{CISCO}13.1.3.1.6", levels=ENVMON),
    )),
    Maker(("9",), SWITCH, (
        State("fan", f"{CISCO_SMALL}83.1.1.1.3", ENVMON, f"{CISCO_SMALL}83.1.1.1.2"), State("supply", f"{CISCO_SMALL}83.1.2.1.3", ENVMON, f"{CISCO_SMALL}83.1.2.1.2"), Measure("temperature", f"{CISCO_SMALL}53.15.1.10", none=some(0)),
    )),
    Maker((), SWITCH, (State("supply", f"{CISCO}117.1.1.2.1.2", {2: OK, 7: BAD, 8: EMPTY}, "="),), says=r"\bSONiC\b"),  # In the list of Cisco, but eight means here that the place is empty.
    Maker(("674",), SWITCH, (
        State("supply", f"{DELL_OS10}2.1.1.4", UP_DOWN), Either((State("fan", f"{DELL_OS10}2.3.1.7", UP_DOWN), State("fan", f"{DELL_OS10}2.2.1.4", UP_DOWN))), Measure("temperature", f"{DELL_OS10}1.3.1.11", none=some(0)),
    )),
    Maker(("674",), SWITCH, (
        State("fan", f"{DELL_N}3000.1.2.110.7.1.1.3", ENVMON, f"{DELL_N}3000.1.2.110.7.1.1.2"), State("supply", f"{DELL_N}3000.1.2.110.7.2.1.3", ENVMON, f"{DELL_N}3000.1.2.110.7.2.1.2"),
    )),
    Maker(("674",), SWITCH, fastpath(f"{DELL_N}5000.2.6132.1.1.43.")),
    Maker(("674",), SWITCH, (
        State("fan", "1.3.6.1.4.1.89.83.1.1.1.3", ENVMON, "1.3.6.1.4.1.89.83.1.1.1.2"), State("supply", "1.3.6.1.4.1.89.83.1.2.1.3", ENVMON, "1.3.6.1.4.1.89.83.1.2.1.2"), Measure("temperature", "1.3.6.1.4.1.89.53.15.1.9", none=some(0)),
    )),
    Maker(("6027",), SWITCH, (
        Either((State("supply", f"{DELL_OS9}26.1.4.6.1.4", ACTIVE, skip=1), State("supply", f"{DELL_OS9}10.1.2.3.1.2", ACTIVE))), Either((State("fan", f"{DELL_OS9}26.1.4.7.1.4", ACTIVE, skip=1), State("fan", f"{DELL_OS9}10.1.2.4.1.2", ACTIVE))),
        Either((Measure("temperature", f"{DELL_OS9}26.1.3.4.1.13", none=some(0)), Measure("temperature", f"{DELL_OS9}10.1.2.2.1.14", none=some(0)))),
    )),
    Maker(("47196",), SWITCH, (
        State("fan", f"{ARUBA_CX}5.1.1.10", {1: UNKNOWN, 2: EMPTY, 3: UNKNOWN, 4: OK, 5: BAD}, f"{ARUBA_CX}5.1.1.4"), State("supply", f"{ARUBA_CX}2.1.1.11", ARUBA_SUPPLY, f"{ARUBA_CX}2.1.1.3"),
        Measure("temperature", f"{ARUBA_CX}3.1.1.7", 0.001, f"{ARUBA_CX}3.1.1.5"),
    )),
    Maker(("11",), SWITCH, (
        Either((State("fan", f"{ARUBA_S}1.2.6.1.4", ARUBA_S_STATE, f"{ARUBA_S}1.2.6.1.7", only=(f"{ARUBA_S}1.2.6.1.2", some(2))), State("fan", f"{ARUBA_S}5.1.54.2.1.1.4", {0: BAD, 1: EMPTY, 2: OK, 3: WARN, 4: WARN, 5: OK}))),
        Either((
            State("supply", f"{ARUBA_S}1.2.6.1.4", ARUBA_S_STATE, f"{ARUBA_S}1.2.6.1.7", only=(f"{ARUBA_S}1.2.6.1.2", some(1))),
            State("supply", f"{ARUBA_S}5.1.55.1.1.1.2", {1: EMPTY, 2: BAD, 3: OK, 4: BAD, 5: BAD, 7: BAD, 8: BAD, 9: WARN}),
        )),
        State("temperature", f"{ARUBA_S}1.2.6.1.4", ARUBA_S_STATE, f"{ARUBA_S}1.2.6.1.7", dict.fromkeys((2, 3), "온도가 높음"), only=(f"{ARUBA_S}1.2.6.1.2", some(3))),
    )),
    Maker(("25506", "2011"), SWITCH, (
        Either((State("fan", f"{COMWARE}2.6.1.1.1.1.19", HH3C, ENTITY_NAME, only=FANS), State("fan", f"{COMWARE}8.35.9.1.1.1.2", ACTIVE))),
        Either((State("supply", f"{COMWARE}2.6.1.1.1.1.19", HH3C, ENTITY_NAME, only=SUPPLIES), State("supply", f"{COMWARE}8.35.9.1.2.1.2", ACTIVE))),
        Measure("temperature", f"{COMWARE}2.6.1.1.1.1.12", 1, ENTITY_NAME, some(0, 65535), f"{COMWARE}2.6.1.1.1.1.13", f"{COMWARE}2.6.1.1.1.1.17"),
    )),
    Maker(("2636",), SWITCH, (  # The first number of a row says what it is: two a power supply, four a fan.
        State("supply", f"{JUNIPER}6.2", JUNOS, f"{JUNIPER}5.2"), State("fan", f"{JUNIPER}6.4", JUNOS, f"{JUNIPER}5.4"), Measure("temperature", f"{JUNIPER}7", 1, f"{JUNIPER}5", some(0)),
    )),
    Maker(("2011", "56813"), SWITCH, (
        State("fan", f"{HUAWEI}10.1.7", {1: OK, 2: BAD}, f"{HUAWEI}10.1.8", only=(f"{HUAWEI}10.1.6", some(1))), State("supply", f"{HUAWEI}18.1.6", {1: OK, 2: BAD, 3: OK, 4: UNKNOWN}, f"{HUAWEI}18.1.9", only=(f"{HUAWEI}18.1.5", some(1))),
        Measure("temperature", f"{HUAWEI}1.1.11", 1, ENTITY_NAME, some(0), "", f"{HUAWEI}1.1.12"),
    )),
    Maker(("1916",), SWITCH, (
        State("fan", f"{EXTREME}9.1.2", {1: OK, 2: BAD}), State("supply", f"{EXTREME}27.1.2", {1: EMPTY, 2: OK, 3: BAD, 4: BAD}), Measure("temperature", f"{EXTREME}8.0", name=called("온도"), state=f"{EXTREME}7.0", levels={1: BAD, 2: OK}),
    )),
    Maker(("2272", "1916"), SWITCH, (
        State("fan", f"{VOSS}101.1.1.4.1.4", {1: UNKNOWN, 2: OK, 3: BAD, 4: EMPTY}, f"{VOSS}101.1.1.4.1.3"), State("supply", f"{VOSS}4.8.1.1.2", {1: UNKNOWN, 2: EMPTY, 3: OK, 4: BAD}),
        Measure("temperature", f"{VOSS}101.1.1.2.1.3", 1, f"{VOSS}101.1.1.2.1.2", state=f"{VOSS}101.1.1.2.1.6", levels={1: OK, 2: WARN, 3: BAD}),
    )),
    Maker(("45",), SWITCH, (State("supply", f"{BAYSTACK}10.4", BAY, f"{BAYSTACK}5.4"), State("fan", f"{BAYSTACK}10.6", BAY, f"{BAYSTACK}5.6"))),
    Maker(("4526",), SWITCH, fastpath(f"{NETGEAR}10.43.", FASTPATH_OLD)),
    Maker(("4526",), SWITCH, fastpath(f"{NETGEAR}11.43.")),
    Maker(("4413", "41112", "10002"), SWITCH, fastpath("1.3.6.1.4.1.4413.1.1.43.")),
    Maker(("10876",), SWITCH, (State("fan", f"{SUPERMICRO}13.1.1.2", {1: OK, 2: BAD}), Measure("temperature", f"{SUPERMICRO}1.66.0", name=called("온도"), none=some(0), bad=f"{SUPERMICRO}1.65.0"))),
    Maker(("52642", "27975"), SWITCH, accton(f"{FS}2.1.45.")),
    Maker(("52642", "27975", "4881"), SWITCH, (
        State("fan", f"{FS}1.1.10.2.1.1.43.1.4", RUIJIE), State("supply", f"{FS}1.1.10.2.1.1.41.1.3", RUIJIE),
        Measure("temperature", f"{FS}1.1.10.2.1.1.44.1.5", 1, f"{FS}1.1.10.2.1.1.44.1.4", some(-255, 0), f"{FS}1.1.10.2.1.1.44.1.6", f"{FS}1.1.10.2.1.1.44.1.7"),
    )),
    Maker(("52642", "27975"), SWITCH, (State("fan", f"{FS}1.37.1.1.1.1.4", ACTIVE), State("supply", f"{FS}1.37.1.2.1.3", ACTIVE), Measure("temperature", f"{FS}1.37.1.3.1.4", none=some(0)))),
    Maker(("52642", "27975"), SWITCH, (State("fan", f"{FS}9.187.4.1.2", {1: OK, 2: BAD, 3: EMPTY}), State("supply", f"{FS}9.189.1.0", {1: BAD, 2: BAD, 3: OK, 4: UNKNOWN}, called("전원 이중화")))),
    Maker(("259",), SWITCH, accton(f"{THIS}.")),
    # ---- UPS --------------------------------------------------------------------------------------------------------------------------
    Maker(("318",), UPS, (
        Get("model", f"{APC_UPS}1.1.1.0"), Get("called", f"{APC_UPS}1.1.2.0"), Get("firmware", f"{APC_UPS}1.2.1.0"), Get("serial", f"{APC_UPS}1.2.3.0"),
        Choice("battery", f"{APC_UPS}2.1.1.0", {1: "unknown", 2: "ok", 3: "low", 4: "fault", 5: "fault"}),
        Get("seconds", f"{APC_UPS}2.1.2.0", TICKS_TO_SECONDS), Get("charge", f"{APC_UPS}2.3.1.0", 0.1), Get("charge", f"{APC_UPS}2.2.1.0"),
        Get("heat", f"{APC_UPS}2.3.2.0", 0.1, none=some(0, -1)), Get("heat", f"{APC_UPS}2.2.2.0", none=some(0, -1)), Get("minutes", f"{APC_UPS}2.2.3.0", TICKS_TO_MINUTES),
        Choice("replace", f"{APC_UPS}2.2.4.0", {1: False, 2: True}),
        Choice("source", f"{APC_UPS}4.1.1.0", {
            2: "mains", 3: "battery", 4: "mains", 5: "none", 6: "bypass", 7: "none", 8: "none", 9: "bypass", 10: "bypass", 11: "none", 12: "mains", 13: "mains", 14: "mains", 15: "test", 16: "bypass", 17: "bypass",
            18: "mains", 19: "mains", 20: "mains", 21: "mains", 22: "mains", 23: "mains", 24: "test", 25: "mains", 26: "mains", 27: "mains", 28: "test",
        }),
        Get("load", f"{APC_UPS}4.3.3.0", 0.1, none=some(-1)), Get("load", f"{APC_UPS}4.2.3.0", none=some(-1)), Get("watts", f"{APC_UPS}4.2.8.0", none=some(-1)),
        State("test", f"{APC_UPS}7.2.3.0", {1: OK, 2: WARN, 3: EMPTY, 4: EMPTY}, called("자가 진단"), {2: "마지막 자가 진단에 실패"}), Choice("testing", f"{APC_UPS}7.2.3.0", {1: False, 2: False, 3: False, 4: True}),
        Choice("lost", f"{APC_UPS}8.1.0", {1: False, 2: True}), Alarms(f"{APC_UPS}11.1.1.0", {3: 3, 5: 1, 9: 8, 14: 10, 24: 7, 25: 13, 26: 5, 29: 24, 33: 1, 41: 16, 45: 5, 50: 18, 53: 14}),
    )),
    Maker(("534", "705"), UPS, (
        Get("model", f"{XUPS}1.2.0"), Get("firmware", f"{XUPS}1.3.0"), Get("serial", f"{XUPS}1.6.0"),
        Get("minutes", f"{XUPS}2.1.0", 1 / 60), Get("charge", f"{XUPS}2.4.0"), Get("load", f"{XUPS}4.1.0"), Get("watts", f"{XUPS}4.4.1.4", take="sum"),
        Choice("source", f"{XUPS}4.5.0", {2: "none", 3: "mains", 4: "bypass", 5: "battery", 6: "mains", 7: "mains", 8: "mains", 9: "mains", 10: "mains", 11: "bypass", 12: "mains"}),
        Choice("battery", f"{XUPS}2.7.0", {1: "fault", 2: "ok"}), Choice("replace", f"{XUPS}2.9.0", {1: True, 2: False}),
        State("test", f"{XUPS}8.2.0", {2: OK, 3: WARN}, called("자가 진단"), {3: "마지막 자가 진단에 실패"}), Choice("testing", f"{XUPS}8.2.0", {2: False, 3: False, 4: True}),
        Alarms(f"{XUPS}7.2.1.2", {3: 2, 4: 3, 7: 8, 8: 18, 9: 3, 10: 18, 13: 14, 14: 6, 16: 23, 23: 1, 25: 19, 26: 20, 32: 13, 33: 16}),
    )),
    Maker(("705", "534"), UPS, (
        Get("series", f"{MGE}1.1.0"), Get("model", f"{MGE}1.2.0"), Get("serial", f"{MGE}1.7.0"), Get("minutes", f"{MGE}5.1.0", 1 / 60), Get("charge", f"{MGE}5.2.0"), Get("load", f"{MGE}7.2.1.4", take="max"),
        Choice("source", f"{MGE}7.3.0", {1: "battery"}), Choice("source", f"{MGE}7.4.0", {1: "bypass", 2: "mains"}), Choice("replace", f"{MGE}5.11.0", {1: True, 2: False}),
        Choice("battery", f"{MGE}5.9.0", {1: "fault"}), Choice("battery", f"{MGE}5.14.0", {1: "low", 2: "ok"}), Alarms(f"{MGE}5", {15: 13}, on=1), Alarms(f"{MGE}7", {10: 8, 11: 5}, on=1),
    )),
    Maker(("232",), UPS, (
        Get("model", f"{HPE_UPS}1.2.0"), Get("firmware", f"{HPE_UPS}1.3.0"), Get("serial", "1.3.6.1.4.1.232.165.1.2.7.0"),
        Get("minutes", f"{HPE_UPS}2.1.0", 1 / 60), Get("charge", f"{HPE_UPS}2.4.0"), Get("load", f"{HPE_UPS}4.1.0"), Get("watts", f"{HPE_UPS}4.4.1.4", take="sum"),
        Choice("source", f"{HPE_UPS}4.5.0", {2: "none", 3: "mains", 4: "bypass", 5: "battery", 6: "mains", 7: "mains", 8: "mains", 9: "mains", 10: "mains"}),
        State("test", f"{HPE_UPS}7.2.0", {2: OK, 3: WARN, 5: EMPTY}, called("자가 진단"), {3: "마지막 자가 진단에 실패"}), Choice("testing", f"{HPE_UPS}7.2.0", {2: False, 3: False, 4: True}),
    )),
    Maker(("3808",), UPS, (
        Get("model", f"{CYBER_UPS}1.1.1.0"), Get("called", f"{CYBER_UPS}1.1.2.0"), Get("firmware", f"{CYBER_UPS}1.2.1.0"), Get("serial", f"{CYBER_UPS}1.2.3.0"),
        Choice("battery", f"{CYBER_UPS}2.1.1.0", {1: "unknown", 2: "ok", 3: "low", 4: "fault"}), Get("seconds", f"{CYBER_UPS}2.1.2.0", TICKS_TO_SECONDS), Get("charge", f"{CYBER_UPS}2.2.1.0"),
        Get("heat", f"{CYBER_UPS}2.2.3.0", none=some(0)), Get("minutes", f"{CYBER_UPS}2.2.4.0", TICKS_TO_MINUTES), Choice("replace", f"{CYBER_UPS}2.2.5.0", {1: False, 2: True}),
        Choice("source", f"{CYBER_UPS}4.1.1.0", {2: "mains", 3: "battery", 4: "mains", 5: "none", 6: "none", 7: "none", 8: "mains", 9: "bypass", 10: "mains", 11: "mains"}),
        Get("load", f"{CYBER_UPS}4.2.3.0"), Get("watts", f"{CYBER_UPS}4.2.5.0"),
        State("test", f"{CYBER_UPS}7.2.3.0", {1: OK, 2: WARN, 3: EMPTY, 4: EMPTY}, called("자가 진단"), {2: "마지막 자가 진단에 실패"}), Choice("testing", f"{CYBER_UPS}7.2.3.0", {1: False, 2: False, 3: False, 4: True}),
        State("other", f"{CYBER_UPS}10.1.0", {1: OK, 2: BAD, 3: BAD}, called("UPS 본체"), {2: "온도가 높음", 3: "UPS 본체 고장"}),
    )),
    Maker(("935",), UPS, (  # A card that many makers put into their UPS. Those with three phases have flags of their own, and the general state is wrong there.
        Get("model", f"{NETAGENT}1.1.1.0"), Get("serial", f"{NETAGENT}1.2.3.0"), Get("firmware", f"{NETAGENT}1.2.1.0"), Choice("battery", f"{NETAGENT}2.1.1.0", {1: "unknown", 2: "ok", 3: "low"}),
        Get("seconds", f"{NETAGENT}2.1.2.0"), Get("charge", f"{NETAGENT}2.2.1.0"), Get("heat", f"{NETAGENT}2.2.3.0", 0.1, none=some(0)), Get("minutes", f"{NETAGENT}2.2.4.0", 1 / 60, none=some(9999)),
        Choice("replace", f"{NETAGENT}2.2.5.0", {1: False, 2: True}), Get("load", f"{NETAGENT}4.2.3.0"),
        Choice("source", f"{NETAGENT}8.5.5.0", {4: "battery"}), Choice("source", f"{NETAGENT}8.6.4.0", {13: "bypass"}),
        Choice("source", f"{NETAGENT}4.1.1.0", {2: "mains", 3: "battery", 4: "mains", 5: "none", 6: "bypass", 7: "none", 8: "mains", 9: "mains"}),
        State("test", f"{NETAGENT}7.2.3.0", {1: OK, 2: WARN, 3: EMPTY, 4: EMPTY}, called("자가 진단"), {2: "마지막 자가 진단에 실패"}), Choice("testing", f"{NETAGENT}7.2.3.0", {1: False, 2: False, 3: False, 4: True}),
        Alarms(f"{NETAGENT}8.7", {1: 14, 2: 18, 4: 8, 5: 18, 6: 5, 7: 18}, on=14),
    )),
    Maker(("935",), UPS, (
        Get("model", f"{PHOENIXTEC}1.2.0"), Get("serial", f"{PHOENIXTEC}1.4.0"), Get("minutes", f"{PHOENIXTEC}3.3.0", none=some(65535)), Get("charge", f"{PHOENIXTEC}3.4.0"),
        Get("load", f"{PHOENIXTEC}2.18.1.7", take="max"), Get("watts", f"{PHOENIXTEC}2.18.1.5", take="sum"), Choice("battery", f"{PHOENIXTEC}3.1.0", {1: "unknown", 2: "ok", 3: "low", 4: "low", 5: "ok", 6: "fault"}),
        Choice("source", f"{PHOENIXTEC}2.1.0", {1: "mains", 2: "none", 3: "bypass", 4: "mains", 5: "battery", 6: "test", 8: "mains", 9: "mains", 10: "none", 11: "mains", 12: "mains"}),
        State("other", f"{PHOENIXTEC}2.1.0", {**dict.fromkeys(range(1, 14), OK), 7: BAD}, called("UPS 본체"), {7: "UPS 본체 고장"}),
    )),
    Maker(("4555",), UPS, (  # It does not say in one place that it runs on its battery. That is one of the flags.
        Get("model", f"{SOCOMEC}1.1.0"), Get("serial", f"{SOCOMEC}1.2.0"), Get("minutes", f"{SOCOMEC}2.3.0", none=some(65535)), Get("charge", f"{SOCOMEC}2.4.0", none=some(65535)), Get("load", f"{SOCOMEC}4.4.1.4", take="max", none=some(65535)),
        Choice("battery", f"{SOCOMEC}2.1.0", {1: "unknown", 2: "ok", 3: "ok", 4: "ok", 5: "ok", 6: "low", 7: "low", 8: "fault", 9: "fault"}),
        Choice("source", f"{SOCOMEC}4.1.0", {2: "bypass", 3: "mains", 4: "mains", 5: "mains", 6: "bypass", 7: "none", 8: "none", 9: "mains", 10: "mains"}),
        Alarms(f"{SOCOMEC}6.3", {1: 23, 2: 8, 3: 5, 11: 18, 12: 1, 14: 3, 15: 2, 19: 1, 20: 18, 22: 6, 24: 13, 26: 18, 32: 16, 58: 20}, on=1),
    )),
    Maker(("2254",), UPS, (
        Get("model", f"{DELTA_UPS}1.2.0"), Get("minutes", f"{DELTA_UPS}7.5.0"), Get("charge", f"{DELTA_UPS}7.8.0"), Get("heat", f"{DELTA_UPS}7.9.0", none=some(0)), Get("load", f"{DELTA_UPS}5.7.0"), Get("watts", f"{DELTA_UPS}5.6.0"),
        Choice("source", f"{DELTA_UPS}5.1.0", {0: "mains", 1: "battery", 2: "bypass", 3: "mains", 4: "mains", 5: "bypass", 7: "none"}), Choice("battery", f"{DELTA_UPS}7.2.0", {0: "ok", 1: "low", 2: "low"}),
        Choice("replace", f"{DELTA_UPS}7.1.0", {0: False, 1: True, 2: True}), Alarms(f"{DELTA_UPS}9", {1: 20, 3: 3, 7: 18, 9: 24, 12: 8, 14: 18, 15: 18, 18: 5, 21: 15, 22: 13, 23: 16, 25: 14, 27: 14}, on=1),
    ), instead=True),
    Maker(("674",), UPS, (  # What is wrong stands in one text as "43,57", and nowhere else that it runs on its battery.
        Get("model", f"{DELL_UPS}100.1.0"), Get("serial", f"{DELL_UPS}120.1.2.0"), Get("firmware", f"{DELL_UPS}100.4.0"), Get("minutes", f"{DELL_UPS}120.5.3.0", 1 / 60), Get("watts", f"{DELL_UPS}120.2.6.0", none=some(0)),
        Choice("source", f"{DELL_UPS}110.1.0", {3: "mains"}), State("other", f"{DELL_UPS}110.1.0", {3: OK, 4: WARN, 5: BAD, 6: BAD}, called("UPS 본체")),
        State("test", f"{DELL_UPS}120.5.2.0", {1: OK, 2: WARN, 3: WARN, 4: EMPTY, 5: EMPTY, 6: EMPTY, 7: EMPTY}, called("자가 진단"), {2: "마지막 자가 진단에 실패", 3: "마지막 자가 진단에 실패"}),
        Alarms(f"{DELL_UPS}120.4.2.0", {23: 8, 33: 18, 43: 3, 47: 6, 57: 2, 59: 9}),
    )),
    Maker(("476",), UPS, (
        Get("model", f"{LIEBERT_UPS[:-2]}2.4.2.1.4"), Get("serial", f"{LIEBERT_UPS[:-2]}2.4.2.1.7"), Get("minutes", f"{LIEBERT_UPS}5.1.18.0", none=some(65535)), Get("charge", f"{LIEBERT_UPS}5.1.19.0"),
        Choice("battery", f"{LIEBERT_UPS}5.1.26.0", {1: "unknown", 2: "ok", 3: "low", 4: "low"}), Choice("source", f"{LIEBERT_UPS}5.3.55.0", {2: "none", 3: "mains", 4: "bypass", 5: "battery", 6: "mains", 7: "mains"}),
        Alarms(f"{LIEBERT_UPS}2.3.1.2", {33: 9, 40: 8, 43: 16, 59: 5, 70: 6, 72: 2, 74: 1, 76: 13, 102: 14, 107: 18, 117: 3, 119: 19}),
    ), instead=True),
    # ---- Power units of racks ---------------------------------------------------------------------------------------------------------
    Maker(("318",), PDU, (
        Get("called", f"{APC_PDU2}2.1.3"), Get("model", f"{APC_PDU2}2.1.8"), Get("serial", f"{APC_PDU2}2.1.9"), Get("firmware", f"{APC_PDU2}2.1.6"),
        Get("watts", f"{APC_PDU2}4.3.1.5", 10, "sum", some(-1)),
        Load("phase", f"{APC_PDU2}6.3.1.5", 0.1, f"{APC_PDU2}6.1.1.7", 1, f"{APC_PDU2}6.3.1.4", LOW_HIGH),
        Load("bank", f"{APC_PDU2}8.3.1.5", 0.1, f"{APC_PDU2}8.1.1.7", 1, f"{APC_PDU2}8.3.1.4", LOW_HIGH),
        State("supply", f"{APC_PDU2}4.3.1.13", {1: OK, 2: BAD, 3: EMPTY}), State("supply", f"{APC_PDU2}4.3.1.14", {1: OK, 2: BAD, 3: EMPTY}),
        Outlets(f"{APC_PDU2}9.2.3.1.5", some(2), some(1)),
    )),
    Maker(("318",), PDU, enlogic("1.3.6.1.4.1.318.1.1.32.")),
    Maker(("318",), PDU, (
        Get("model", f"{APC_EASY}2.1.1.4"), Get("serial", f"{APC_EASY}2.1.1.5"), Get("firmware", f"{APC_EASY}2.1.1.3"), Get("watts", f"{APC_EASY}2.1.1.7", take="sum", none=some(-1)),
        Load("phase", f"{APC_EASY}4.2.1.5", 0.01, f"{APC_EASY}4.1.1.6", 0.01), Outlets(f"{APC_EASY}6.1.1.4", some(2), some(1)),
    )),
    Maker(("318",), PDU, (  # The first ones. In one table they have the phases, where the number of the bank is zero, and then the banks.
        Get("model", f"{APC_PDU}1.5.0"), Get("serial", f"{APC_PDU}1.6.0"), Get("firmware", f"{APC_PDU}1.3.0"), Get("watts", f"{APC_PDU}1.16.0", none=some(-1, 0)),
        Load("phase", f"{APC_PDU}2.3.1.1.2", 0.1, f"{APC_PDU}2.2.1.1.4", 1, f"{APC_PDU}2.3.1.1.3", LOW_HIGH, only=(f"{APC_PDU}2.3.1.1.5", some(0)), limit_at=f"{APC_PDU}2.3.1.1.4"),
        Load("bank", f"{APC_PDU}2.3.1.1.2", 0.1, f"{APC_PDU}2.4.1.1.4", 1, f"{APC_PDU}2.3.1.1.3", LOW_HIGH, only=(f"{APC_PDU}2.3.1.1.5", some(*range(1, 100))), limit_at=f"{APC_PDU}2.3.1.1.5"),
        State("supply", f"{APC_PDU}4.1.1.0", {1: OK, 2: BAD}, called("내부 전원", "1")), State("supply", f"{APC_PDU}4.1.2.0", {1: OK, 2: BAD, 3: EMPTY}, called("내부 전원", "2")),
        Outlets(f"{APC_PDU}3.5.1.1.4", some(1), some(2)),
    )),
    Maker(("534",), PDU, (
        Get("model", f"{EPDU}1.2.1.3"), Get("model", f"{EPDU}1.2.1.2"), Get("serial", f"{EPDU}1.2.1.4"), Get("firmware", f"{EPDU}1.2.1.5"), Get("watts", f"{EPDU}3.5.1.4", take="sum"),
        Load("phase", f"{EPDU}3.3.1.4", 0.001, f"{EPDU}3.3.1.3", 0.001, f"{EPDU}3.3.1.5", {0: OK, 1: OK, 2: OK, 3: WARN, 4: BAD}),
        Load("bank", f"{EPDU}5.4.1.3", 0.001, f"{EPDU}5.4.1.2", 0.001, f"{EPDU}5.4.1.4", {0: OK, 1: OK, 2: OK, 3: WARN, 4: BAD}, f"{EPDU}5.1.1.3"),
        State("breaker", f"{EPDU}5.1.1.5", {0: EMPTY, 1: OK, 2: BAD}, f"{EPDU}5.1.1.3", {2: TRIPPED}),
        State("other", f"{EPDU}1.2.1.31", {0: OK, 1: BAD}, called("본체")), State("other", f"{EPDU}1.2.1.30", {0: OK, 1: WARN}, called("측정 장치"), {1: "통신이 끊김"}),
        Outlets(f"{EPDU}6.6.1.2", some(1), some(0)),
    )),
    Maker(("3808",), PDU, (
        Get("called", f"{CYBER_PDU2}2.2.1.3"), Get("model", f"{CYBER_PDU2}2.2.1.9"), Get("serial", f"{CYBER_PDU2}2.2.1.10"), Get("firmware", f"{CYBER_PDU2}2.2.1.6"), Get("watts", f"{CYBER_PDU2}3.4.1.18", take="sum", none=some(-1)),
        Load("phase", f"{CYBER_PDU2}4.4.1.5", 0.1, f"{CYBER_PDU2}4.2.1.7", 1, f"{CYBER_PDU2}4.4.1.4", LOW_HIGH), Load("bank", f"{CYBER_PDU2}5.4.1.5", 0.1, f"{CYBER_PDU2}5.2.1.7", 1, f"{CYBER_PDU2}5.4.1.4", LOW_HIGH),
        State("supply", f"{CYBER_PDU2}3.4.1.12", {1: OK, 2: BAD}, called("내부 전원")), Outlets(f"{CYBER_PDU2}6.1.4.1.5", some(1), some(2)),
    )),
    Maker(("3808",), PDU, (
        Get("called", f"{CYBER_PDU}1.1.0"), Get("model", f"{CYBER_PDU}1.5.0"), Get("serial", f"{CYBER_PDU}1.6.0"), Get("firmware", f"{CYBER_PDU}1.3.0"),
        Load("phase", f"{CYBER_PDU}2.3.1.1.2", 0.1, f"{CYBER_PDU}2.2.1.1.4", 1, f"{CYBER_PDU}2.3.1.1.3", LOW_HIGH, only=(f"{CYBER_PDU}2.3.1.1.5", some(0)), limit_at=f"{CYBER_PDU}2.3.1.1.4"),
        Load("bank", f"{CYBER_PDU}2.3.1.1.2", 0.1, f"{CYBER_PDU}2.4.1.1.4", 1, f"{CYBER_PDU}2.3.1.1.3", LOW_HIGH, only=(f"{CYBER_PDU}2.3.1.1.5", some(*range(1, 100))), limit_at=f"{CYBER_PDU}2.3.1.1.5"),
        Get("watts", f"{CYBER_PDU}2.3.1.1.7", none=some(-1), ends=".1"), State("supply", f"{CYBER_PDU}4.1.3.0", {1: OK, 2: BAD, 3: BAD, 4: BAD}, called("내부 전원")), Outlets(f"{CYBER_PDU}3.5.1.1.4", some(1), some(2)),
    )),
    Maker(("13742",), PDU, (  # Raritan, and the newer ones of Server Technology and Legrand. The last number of a row says what was measured: 1 current, 5 power, 15 a breaker.
        Get("model", f"{RARITAN}3.2.1.1.3"), Get("serial", f"{RARITAN}3.2.1.1.4"), Get("firmware", f"{RARITAN}3.2.3.1.6"), Get("called", f"{RARITAN}3.2.2.1.13"),
        Get("watts", f"{RARITAN}5.2.3.1.4", take="sum", ends=".5", digits=f"{RARITAN}3.3.4.1.7"),
        Load("phase", f"{RARITAN}5.2.4.1.4", 1, f"{RARITAN}3.3.6.1.23", 1, f"{RARITAN}5.2.4.1.3", RARITAN_LOAD, ends=".1", digits=f"{RARITAN}3.3.6.1.7", limit_digits=f"{RARITAN}3.3.6.1.7"),
        Load("phase", f"{RARITAN}5.2.3.1.4", 1, f"{RARITAN}3.3.4.1.23", 1, f"{RARITAN}5.2.3.1.3", RARITAN_LOAD, ends=".1", digits=f"{RARITAN}3.3.4.1.7", limit_digits=f"{RARITAN}3.3.4.1.7"),
        Load("bank", f"{RARITAN}5.3.3.1.4", 1, f"{RARITAN}3.4.4.1.23", 1, f"{RARITAN}5.3.3.1.3", RARITAN_LOAD, f"{RARITAN}3.4.3.1.2", ".1", f"{RARITAN}3.4.4.1.7", f"{RARITAN}3.4.4.1.7"),
        State("breaker", f"{RARITAN}5.3.3.1.3", {0: BAD, 1: OK}, f"{RARITAN}3.4.3.1.2", {0: TRIPPED}, ends=".15"),
        State("supply", f"{RARITAN}5.1.3.1.3", {-1: EMPTY, 12: OK, 26: BAD}, called("내부 전원", "1"), ends=".46"), State("supply", f"{RARITAN}5.1.3.1.3", {-1: EMPTY, 12: OK, 26: BAD}, called("내부 전원", "2"), ends=".47"),
        State("sensor", f"{RARITAN}5.5.3.1.3", {-1: EMPTY, 0: OK, 1: OK, 2: BAD, 3: WARN, 4: OK, 5: WARN, 6: BAD, 7: OK, 8: OK, 11: BAD, 12: OK, 14: BAD, 26: BAD}, f"{RARITAN}3.6.3.1.4"),
        Outlets(f"{RARITAN}4.1.2.1.3", some(7), some(8)),
    )),
    Maker(("1718",), PDU, (
        Get("model", f"{SENTRY4}2.2.1.5"), Get("serial", f"{SENTRY4}2.2.1.4"), Get("firmware", f"{SENTRY4}1.1.3.0"), Get("watts", f"{SENTRY4}3.3.1.3", take="sum", none=some(-1)),
        Load("phase", f"{SENTRY4}4.3.1.3", 0.01, f"{SENTRY4}4.2.1.6", 1, f"{SENTRY4}4.3.1.4", SENTRY, f"{SENTRY4}4.2.1.4"),
        Load("bank", f"{SENTRY4}7.3.1.3", 0.01, f"{SENTRY4}7.2.1.6", 1, f"{SENTRY4}7.3.1.4", SENTRY, f"{SENTRY4}7.2.1.4"),
        State("breaker", f"{SENTRY4}6.3.1.1", {0: OK, 12: BAD, 13: BAD}, f"{SENTRY4}6.2.1.4", {12: TRIPPED, 13: "퓨즈가 끊어짐"}), Outlets(f"{SENTRY4}8.3.1.1", some(1), some(2)),
    )),
    Maker(("1718",), PDU, (
        Get("model", f"{SENTRY3}2.1.1.7"), Get("serial", f"{SENTRY3}2.1.1.6"), Get("firmware", f"{SENTRY3}1.1.0"), Get("watts", f"{SENTRY3}1.6.0", none=some(-1, 0)), Get("watts", f"{SENTRY3}2.2.1.12", take="sum", none=some(-1)),
        Load("phase", f"{SENTRY3}2.2.1.7", 0.01, f"{SENTRY3}2.2.1.10", 1, f"{SENTRY3}2.2.1.6", {0: OK, 1: OK, 3: OK, 4: WARN, 5: BAD}, f"{SENTRY3}2.2.1.3"),
        Load("bank", f"{SENTRY3}2.7.1.7", 0.01, f"{SENTRY3}2.7.1.9", 1, f"{SENTRY3}2.7.1.6", {0: OK, 1: OK, 3: OK, 4: WARN, 5: BAD}, f"{SENTRY3}2.7.1.3"),
        State("input", f"{SENTRY3}2.2.1.5", {0: OK, 1: OK, 2: OK, 3: OK, 4: BAD, 5: BAD, 8: BAD, 9: BAD}, f"{SENTRY3}2.2.1.3", {8: "퓨즈가 끊어짐", 9: "퓨즈가 끊어짐"}),
        State("breaker", f"{SENTRY3}2.7.1.5", {0: OK, 1: OK, 2: OK, 3: OK, 4: BAD, 5: BAD, 8: BAD, 9: BAD}, f"{SENTRY3}2.7.1.3", {8: "퓨즈가 끊어짐", 9: "퓨즈가 끊어짐"}),
        State("other", f"{SENTRY3}2.1.1.4", {0: OK, 1: BAD, 2: BAD, 3: BAD, 4: BAD, 5: WARN}, called("본체"), {1: "통신이 끊김", 2: "팬 고장", 3: "온도가 높음", 5: "부하가 한쪽으로 치우침"}), Outlets(f"{SENTRY3}2.3.1.5", some(1), some(0)),
    )),
    Maker(("674",), PDU, (
        Get("called", f"{DELL_PDU}100.2.1.2"), Get("model", f"{DELL_PDU}100.2.1.7"), Get("serial", f"{DELL_PDU}100.2.1.8"), Get("firmware", f"{DELL_PDU}100.2.1.5"), Get("watts", f"{DELL_PDU}110.2.1.3", 10, "sum", some(-1)),
        Load("phase", f"{DELL_PDU}120.2.1.4", 0.1, f"{DELL_PDU}120.3.1.6", 1, f"{DELL_PDU}120.2.1.3", LOW_HIGH), State("supply", f"{DELL_PDU}140.1.0", {1: OK, 2: BAD}, called("내부 전원")),
        State("other", "1.3.6.1.4.1.674.10903.200.2.110.1.0", {3: OK, 4: WARN, 5: BAD, 6: BAD}, called("본체")), Outlets(f"{DELL_PDU}130.1.2.1.4", some(1), some(2)),
    )),
    Maker(("21239",), PDU, (
        Get("model", f"{GEIST}1.8.0"), Get("serial", f"{GEIST}1.10.0"), Get("firmware", f"{GEIST}1.2.0"), Get("called", f"{GEIST}1.1.0"), Get("watts", f"{GEIST}3.1.1.9", take="sum"),
        Load("phase", f"{GEIST}3.2.1.8", 0.01, name=f"{GEIST}3.2.1.3"), Load("bank", f"{GEIST}3.3.1.4", 0.01, name=f"{GEIST}3.3.1.3"),
        State("breaker", f"{GEIST}3.3.1.21", {1: BAD, 2: OK}, f"{GEIST}3.3.1.3", {1: "차단기 뒤의 전기가 끊김"}), State("other", f"{GEIST}3.1.1.5", {0: BAD, 1: OK, 2: WARN}, called("본체")),
        Get("complaints", f"{GEIST}1.13.0"), Outlets(f"{GEIST}3.5.1.4", some(1), some(2)),
    )),
    Maker(("476",), PDU, (
        Get("model", f"{LIEBERT_PDU}30.20.1.20"), Get("serial", f"{LIEBERT_PDU}30.20.1.55"), Get("firmware", f"{LIEBERT_PDU}30.20.1.60"), Get("watts", f"{LIEBERT_PDU}30.20.1.65", take="sum"),
        Load("phase", f"{LIEBERT_PDU}30.40.1.22", 0.01), Load("bank", f"{LIEBERT_PDU}40.20.1.130", 0.01, name=f"{LIEBERT_PDU}40.20.1.20"),
        State("other", f"{LIEBERT_PDU}20.1.25", {1: OK, 2: OK, 4: UNKNOWN, 8: WARN, 16: BAD, 32: BAD, 64: UNKNOWN}, called("본체"), bits=True), Outlets(f"{LIEBERT_PDU}50.20.1.95", some(2), some(1)),
    )),
    Maker(("2606",), PDU, (
        Named("watts", r"Total\.Power\.Active\.Value", f"{RITTAL}2.2.1.3", f"{RITTAL}2.2.1.11", f"{RITTAL}2.2.1.7"),
        Named("phase", r"Phase (L\d)\.Current\.Value", f"{RITTAL}2.2.1.3", f"{RITTAL}2.2.1.11", f"{RITTAL}2.2.1.7", "Phase {}.Current.SetPtHighAlarm"),
        State("other", f"{RITTAL}3.1.1.0", {1: OK, 2: WARN, 3: BAD}, called("본체")),
    )),
    Maker(("38446",), PDU, enlogic("1.3.6.1.4.1.38446.1."), has="1.3.6.1.4.1.38446.1.1.2.1.16"),
    Maker(("38446",), PDU, enlogic("1.3.6.1.4.1.38446.1.", 11, 13)),
    Maker(("232",), PDU, (
        Get("model", f"{HPE_PDU}1.2.1.3"), Get("model", "1.3.6.1.4.1.232.165.1.2.2.0"), Get("serial", f"{HPE_PDU}1.2.1.7"), Get("serial", "1.3.6.1.4.1.232.165.1.2.7.0"), Get("firmware", f"{HPE_PDU}1.2.1.5"),
        Get("firmware", "1.3.6.1.4.1.232.165.1.2.3.0"), Get("watts", f"{HPE_PDU}2.1.1.5", take="sum"), Load("phase", f"{HPE_PDU}2.2.1.11", 0.001, "", 1, f"{HPE_PDU}2.2.1.12", {1: OK, 2: OK, 3: OK, 4: WARN, 5: BAD}),
        Load("bank", f"{HPE_PDU}3.1.1.12", 0.001, name=f"{HPE_PDU}3.1.1.2"), State("breaker", f"{HPE_PDU}3.1.1.27", {1: EMPTY, 2: OK, 3: BAD}, f"{HPE_PDU}3.1.1.2", {3: TRIPPED}), Outlets(f"{HPE_PDU}5.2.1.1", some(2), some(1)),
    )),
    Maker(("232",), PDU, (
        Get("model", f"{HPE_PDU3}1.2.1.3"), Get("serial", f"{HPE_PDU3}1.2.1.8"), Get("firmware", f"{HPE_PDU3}1.2.1.5"),
        Load("phase", f"{HPE_PDU3}2.2.1.11", 0.01), Load("bank", f"{HPE_PDU3}3.1.1.12", 0.01, name=f"{HPE_PDU3}3.1.1.2"), Outlets(f"{HPE_PDU3}5.2.1.1", some(2), some(1)),
    )),
    Maker(("19536",), PDU, (
        Get("model", f"{PANDUIT}1.2.1.3"), Get("serial", f"{PANDUIT}1.2.1.8"), Get("firmware", f"{PANDUIT}1.2.1.5"), Get("watts", f"{PANDUIT}2.1.1.5", take="sum", none=some(-1)),
        Load("phase", f"{PANDUIT}2.2.1.11", 0.01, f"{PANDUIT}2.2.1.16", 0.01, f"{PANDUIT}2.2.1.12", {1: OK, 2: OK, 3: OK, 4: WARN, 5: BAD}),
        Load("bank", f"{PANDUIT}3.1.1.12", 0.01, "", 1, f"{PANDUIT}3.1.1.13", {0: EMPTY, 1: OK, 2: OK, 3: OK, 4: WARN, 5: BAD, 6: OK}, f"{PANDUIT}3.1.1.2"),
        State("breaker", f"{PANDUIT}3.1.1.26", {0: EMPTY, 1: EMPTY, 2: OK, 3: BAD}, f"{PANDUIT}3.1.1.2", {3: TRIPPED}), State("other", f"{PANDUIT}1.2.1.9", {2: OK, 3: WARN, 4: BAD}, called("본체")),
        Outlets(f"{PANDUIT}5.2.1.1", some(2), some(1)),
    )),
    Maker(("21317",), PDU, (
        Get("model", f"{ATEN}1.1.0"), Get("watts", f"{ATEN}1.99.1.4", 0.001, "sum", some(-1_000_000, -2_000_000)), Load("inlet", f"{ATEN}1.99.1.2", 0.001),
        State("breaker", f"{ATEN}3.1.1.2", {1: BAD, 2: OK, 3: EMPTY}, "", {1: TRIPPED}), Outlets(f"{ATEN}1.5.1.2", some(2), some(1)),
    )),
    # ---- Devices that take the power from one of two sources ----------------------------------------------------------------------------
    Maker(("318",), ATS, (
        Get("model", f"{APC_ATS}1.5.0"), Get("serial", f"{APC_ATS}1.6.0"), Get("firmware", f"{APC_ATS}1.2.0"),
        Choice("using", f"{APC_ATS}5.1.2.0", {1: "A", 2: "B"}),
        State("input", f"{APC_ATS}5.1.12.0", {1: BAD, 2: OK}, called("전원", "A"), {1: NO_POWER}), State("input", f"{APC_ATS}5.1.13.0", {1: BAD, 2: OK}, called("전원", "B"), {1: NO_POWER}),
        State("input", f"{APC_ATS}5.1.3.0", {1: WARN, 2: OK}, REDUNDANT, {1: ONE_LEFT}),
        State("other", f"{APC_ATS}5.1.10.0", {1: BAD, 2: OK}, called("전환 스위치"), {1: "전환 장치 고장"}), State("load", f"{APC_ATS}5.1.4.0", {1: BAD, 2: OK}, called("부하"), {1: OVERLOADED}),
        State("supply", f"{APC_ATS}5.1.5.0", {1: BAD, 2: OK}, called("내부 전원", "5V")), State("supply", f"{APC_ATS}5.1.6.0", {1: BAD, 2: OK}, called("내부 전원", "24V")),
        Load("bank", f"{APC_ATS}5.4.5.1.4", 0.1, "", 1, f"{APC_ATS}5.4.5.1.5", LOW_HIGH, called("전체 전류"), only=(f"{APC_ATS}5.4.5.1.3", some(1))),
    )),
    Maker(("318",), ATS, (
        Get("model", f"{APC_ATS5}2.1.6"), Get("serial", f"{APC_ATS5}2.1.5"), Choice("using", f"{APC_ATS5}3.1.8", {1: "A", 2: "B"}),
        State("input", f"{APC_ATS5}3.1.10", {1: BAD, 2: OK}, called("전원", "A"), {1: NO_POWER}), State("input", f"{APC_ATS5}3.1.11", {1: BAD, 2: OK}, called("전원", "B"), {1: NO_POWER}),
        State("input", f"{APC_ATS5}3.1.9", {1: WARN, 2: OK}, REDUNDANT, {1: ONE_LEFT}), State("load", f"{APC_ATS5}3.1.35", {1: BAD, 2: OK}, called("부하"), {1: OVERLOADED}),
        Load("bank", f"{APC_ATS5}6.1.5", 0.1, "", 1, f"{APC_ATS5}6.1.10", LOW_HIGH),
    )),
    Maker(("3808",), ATS, (
        Get("model", f"{CYBER_ATS}1.2.0"), Get("serial", f"{CYBER_ATS}1.5.0"), Choice("using", f"{CYBER_ATS}2.1.2.0", {1: "A", 2: "B"}),
        State("input", f"{CYBER_ATS}2.2.2.1.7", {1: OK, 2: WARN, 3: BAD}, called("전원", "A"), {3: NO_POWER}, ".1"), State("input", f"{CYBER_ATS}2.2.2.1.7", {1: OK, 2: WARN, 3: BAD}, called("전원", "B"), {3: NO_POWER}, ".2"),
        State("input", f"{CYBER_ATS}2.1.3.0", {1: WARN, 2: OK}, REDUNDANT, {1: ONE_LEFT}), State("other", f"{CYBER_ATS}2.1.1.0", {1: UNKNOWN, 2: OK, 3: BAD}, called("전환 스위치"), {3: "통신이 끊김"}),
        Load("bank", f"{CYBER_ATS}5.2.4.1.3", 0.1, "", 1, f"{CYBER_ATS}5.2.4.1.4", LOW_HIGH, called("전체 전류"), ends=".1"),
    )),
    Maker(("534", "705"), ATS, (
        Get("model", f"{EATON_ATS}1.2.0"), Get("serial", f"{EATON_ATS}1.5.0"), Choice("using", f"{EATON_ATS}2.4.0", {4: "1", 5: "2"}), Load("inlet", f"{EATON_ATS}2.3.2.0", 0.1),
        State("input", f"{EATON_ATS}3.2.1.3", {1: BAD, 2: OK, 3: WARN, 4: WARN}, called("전원"), {1: NO_POWER}), State("output", f"{EATON_ATS}3.3.2.0", {1: BAD, 2: OK}, called("출력"), {1: "출력이 꺼져 있음"}),
        State("load", f"{EATON_ATS}3.3.3.0", {1: OK, 2: WARN, 3: BAD}, called("부하"), {2: "부하가 높음", 3: OVERLOADED}), State("temperature", f"{EATON_ATS}3.3.4.0", {1: OK, 2: BAD}, called("온도"), {2: "온도가 높음"}),
        State("other", f"{EATON_ATS}3.3.1.0", {1: OK, 2: BAD}, called("전환 스위치"), {2: "전환 장치 고장"}),
    )),
    Maker(("534",), ATS, (
        Choice("using", f"{EATON_ATS30}3.7.0", {4: "1", 5: "2"}),
        State("other", f"{EATON_ATS30}4.5.0", {0: OK, 1: BAD, 2: BAD, 4: BAD, 8: BAD}, called("전환 스위치"), {1: "전환 장치 고장", 2: "출력이 꺼져 있음", 4: OVERLOADED, 8: "온도가 높음"}, bits=True),
    )),
    Maker(("5491",), ATS, (
        Choice("using", f"{RIELLO_ATS}28.0", {1: "1"}), Choice("using", f"{RIELLO_ATS}27.0", {1: "2"}),
        State("input", f"{RIELLO_ATS}26.0", {0: OK, 1: BAD}, called("전원", "1"), {1: NO_POWER}), State("input", f"{RIELLO_ATS}25.0", {0: OK, 1: BAD}, called("전원", "2"), {1: NO_POWER}),
        State("load", f"{RIELLO_ATS}43.0", {0: OK, 1: BAD}, called("부하"), {1: OVERLOADED}), State("output", f"{RIELLO_ATS}30.0", {0: OK, 1: BAD}, called("출력"), {1: "출력이 꺼져 있음"}),
        State("other", f"{RIELLO_ATS}44.0", {0: OK, 1: BAD}, called("전환 스위치"), {1: "전환 장치 고장"}),
    )),
    Maker(("37662",), ATS, (
        State("input", f"{OTHER_ATS}2.2.0", {1: BAD, 2: OK}, called("전원", "A"), {1: NO_POWER}), State("input", f"{OTHER_ATS}2.5.0", {1: BAD, 2: OK}, called("전원", "B"), {1: NO_POWER}),
    )),
)
