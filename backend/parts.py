"""The parts of every server: fans, power supplies, temperatures, processors, memory, cards, network ports, batteries, firmware.

Two sources know something about them:

- The board management (BMC) of a server tells everything over Redfish, and it keeps a log of its own about the hardware.
  Its account stands in the file that power.py reads. disks.py has the client, and both ask one after the other.
- ipmi_exporter brings the sensors through Prometheus. That is less, and the answer says so.

A part has a level: "bad" is broken, "warn" wants a look, "note" is odd but was never different (a second power supply that nobody
ever plugged in), "ok", "unknown", and "empty" for a place without a part. Only "bad" and "warn" are troubles.

Nothing here changes a server, and nothing runs a command. The reasons are Korean like every other text of the server. The sentences
of a log stay as the BMC wrote them.
"""

from __future__ import annotations

import json
import logging
import math
import re
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from datetime import datetime, timedelta, timezone, tzinfo
from pathlib import Path
from typing import Any

from backend import disks, hardware, power
from backend.disks import link, number, part, plain, rows, whole, words


log = logging.getLogger("uvicorn.error")

KINDS = ("fan", "power", "temperature", "processor", "memory", "card", "network", "battery", "voltage", "intrusion", "other")
# What a kind is called in the report, which has fewer of them.
IN_REPORT = {"voltage": "other", "intrusion": "other"}
MOST_NAMED = 8  # On the overview nobody reads more names of one server. How many there are stands beside them.
WORST_FIRST = ("bad", "warn", "note", "ok", "unknown", "empty")
TROUBLES = ("bad", "warn")
DAY = 86400.0
HALF_HOUR = 1800.0
STUMBLES = 2  # So often an answer with a hole in it is asked once more.

Part = dict[str, Any]
Report = dict[str, Any]

# Why a part is not well.
BROKEN, ODD = "관리 보드가 고장으로 표시함", "관리 보드가 이상으로 표시함"
NO_CURRENT, STOPPED, TOO_SLOW = "전원이 들어오지 않음", "멈춤", "기준보다 느리게 회전함"
NOT_SPARE, OPEN = "예비 없이 돌아가는 중", "서버 덮개가 열림"
SERVER_OFF, NO_NEWS = "서버가 꺼져 있음", "새 소식 없음"
WHOLE, COVER, BATTERIES = "서버 전체", "서버 덮개", "배터리"
SPARES = {"fan": "팬 예비", "power": "전원 예비"}
SOMEWHERE = "관리 보드가 이상을 알리지만 어느 부품인지는 알려 주지 않음"
STORAGE, NO_SUCH_DISK = "저장소", "관리 보드가 저장소에 문제가 있다고 알리지만 어느 디스크인지는 찾지 못함"
STORAGE_LATE = 900.0


# ---------------------------------------------------------------------------
# What the makers call things
# ---------------------------------------------------------------------------


HEALTH = {"ok": "ok", "warning": "warn", "critical": "bad"}
RUNS = {"enabled", "standbyspare", "standbyoffline", "quiesced", "present", "updating", "starting", "intest"}
# What only HPE says about a power supply and a memory module, beside the health.
HPE_SUPPLY = {
    "failed": "전원 장치 고장", "acpowerlost": NO_CURRENT, "overvoltage": "전압이 너무 높음", "overcurrent": "전류가 너무 큼", "overtemperature": "온도가 너무 높음",
    "fanfailure": "전원 장치의 팬 고장", "powersupplymismatch": "다른 종류의 전원 장치가 섞여 있음", "degraded": "온전하지 않음",
    "warninghighinputvoltage": "들어오는 전압이 높음", "warninglowinputvoltage": "들어오는 전압이 낮음",
}
HPE_MEMORY = {
    "degraded": "오류가 많아 곧 고장 날 수 있음", "expectedbutmissing": "있어야 할 메모리가 보이지 않음", "configurationerror": "꽂은 슬롯이나 조합이 맞지 않음",
    "doesnotmatch": "함께 꽂은 메모리와 종류가 다름", "notsupported": "이 서버가 지원하지 않는 메모리", "notauthenticated": "정품으로 확인되지 않은 메모리",
}
# What works all the same. Many buy their memory elsewhere, and nobody has to be woken up for that.
HARMLESS = {"powersupplymismatch", "doesnotmatch", "notsupported", "notauthenticated"}
ROLLUP = {"ok": "ok", "warning": "warn", "degraded": "warn", "noncritical": "warn", "critical": "bad", "error": "bad", "failed": "bad"}
GENERATIONS = {12: "iDRAC 7", 13: "iDRAC 8", 14: "iDRAC 9", 15: "iDRAC 9", 16: "iDRAC 9", 17: "iDRAC 10"}

BATTERY = re.compile(r"batt|vbat|cmos|\bbbu\b", re.I)
# Supermicro puts voltages into its list of temperatures.
NO_HEAT = re.compile(r"vcc|vdd|vbat|volt|pvnn|\bv\d|\d ?v\b|\d+v\d*", re.I)
INLET = re.compile(r"inlet|ambient|intake", re.I)
# A distance to a limit is no temperature.
MARGIN = re.compile(r"margin|\bdts\b|headroom", re.I)
# The insides of every board, and what stands in another list already.
NETWORK_CARD = re.compile(r"ethernet|network|infiniband|connectx|\bnic\b", re.I)
NO_CARD = re.compile(
    r"chipset|bridge|controller hub|root port|aspeed|matrox|graphics engine|virtual|ahci|sata|\busb|\bpch\b|lpc|smbus|ioapic|\bdma\b|\bnull\b|ethernet|network|infiniband|connectx|\bnic\b|\braid\b|\bperc\b|smart ?array|\bboss\b|nvme|\bssd\b|\bpm9|embedded",
    re.I,
)


def level_of(status: Any, default: str = "unknown") -> str:
    """How a part is, from the "Status" of Redfish. Some makers leave out the health of what works."""
    status = status if isinstance(status, dict) else {}
    state, health = plain(status.get("State")), plain(status.get("Health")) or plain(status.get("HealthRollup"))
    if state in {"absent", "notpresent"}:
        return "empty"
    return HEALTH.get(health) or ("ok" if state in RUNS and not health else default)


def make_part(name: str, level: str, why: str = "", **values: Any) -> Part:
    """What nobody knows is left out."""
    if level in TROUBLES and not why:
        why = BROKEN if level == "bad" else ODD
    known = {key: round(value, 3) if isinstance(value, float) else value for key, value in values.items() if value not in (None, "")}
    return {"name": name, "level": level, "why": why if level not in {"ok", "empty"} else "", **known}


def limit(row: Mapping[str, Any], *names: str) -> float | None:
    """The first limit that is one. Some write 0 where there is none."""
    return next((value for value in (number(row.get(name)) for name in names) if value), None)


def limits_of(row: dict[str, Any]) -> dict[str, float | None]:
    """The limits of a reading, in the older form of Redfish or in that of a sensor."""
    newer = part(row, "Thresholds")
    if newer:
        said = {name: part(newer, name).get("Reading") for name in ("LowerCritical", "LowerCaution", "UpperCaution", "UpperCritical", "LowerFatal", "UpperFatal")}
        return {"low_bad": limit(said, "LowerCritical", "LowerFatal"), "low": limit(said, "LowerCaution"), "high": limit(said, "UpperCaution"), "high_bad": limit(said, "UpperCritical", "UpperFatal")}
    return {
        "low_bad": limit(row, "LowerThresholdCritical", "LowerThresholdFatal"), "low": limit(row, "LowerThresholdNonCritical"),
        "high": limit(row, "UpperThresholdNonCritical"), "high_bad": limit(row, "UpperThresholdCritical", "UpperThresholdFatal"),
    }


def by_limits(status: Any, value: float | None, limits: Mapping[str, float | None], unit: str) -> tuple[str, str]:
    """The level of a reading and why. The word of the BMC counts, and where it says nothing, its limits do."""
    level, silent = level_of(status), not plain(part({"Status": status}, "Status").get("Health"))
    if level == "empty" or value is None:
        return level, ""
    low_bad, low, high, high_bad = (limits.get(name) for name in ("low_bad", "low", "high", "high_bad"))
    over = next((line for line in (high_bad, high) if line is not None and value >= line), None)
    under = next((line for line in (low_bad, low) if line is not None and value <= line), None)
    if silent and level not in TROUBLES:
        broken = (high_bad is not None and value >= high_bad) or (low_bad is not None and value <= low_bad)
        level = "bad" if broken else "warn" if over is not None or under is not None else "ok" if any(line is not None for line in (low_bad, low, high, high_bad)) else level
    if level not in TROUBLES:
        return level, ""
    line = f"{over if over is not None else under or 0:g}{unit}"
    return level, f"기준 {line} 이상" if over is not None else f"기준 {line} 이하" if under is not None else ""


def last_number(*texts: Any) -> int | None:
    for text in texts:
        found = re.findall(r"\d+", words(text))
        if found:
            return int(found[-1])
    return None


def label_of(row: Mapping[str, Any], *names: str) -> str:
    return next((text for text in (hardware.clean(words(row.get(name))) for name in names) if text), "")


def tidy(name: str) -> str:
    """The name that stands on the metal: "Fan 3A" of "System Board Fan3A", "Inlet Ambient" of "01-Inlet Ambient"."""
    name = re.sub(r"^(System Board|Sys ?Brd) |^\d\d-| Status$", "", name)
    return re.sub(r"^Fan(?=\d)", "Fan ", name)


def fan_of(row: dict[str, Any]) -> Part:
    name = tidy(label_of(row, "FanName", "Name", "MemberId", "Id")) or "Fan"
    speed = part(row, "SpeedPercent")
    turns, share, limits = number(speed.get("SpeedRPM")) or number(row.get("SpeedRPM")), number(speed.get("Reading")), limits_of(row)
    reading = number(row.get("Reading")) if row.get("Reading") is not None else number(row.get("ReadingRPM", row.get("CurrentReading")))
    if reading is not None:
        percent = plain(row.get("ReadingUnits") or row.get("Units")) in {"percent", ""} and reading <= 100
        turns, share = (turns, reading) if percent else (reading, share)
    speeds = turns if turns is not None else share
    level, why = by_limits(row.get("Status"), speeds, limits, "" if turns is None else " RPM")
    if level in TROUBLES:
        why = STOPPED if speeds == 0 else TOO_SLOW if speeds and speeds <= max(limits["low"] or 0, limits["low_bad"] or 0) else why
    return make_part(name, level, why, rpm=turns, percent=share, low=limits["low"], low_bad=limits["low_bad"])


def temperature_of(row: dict[str, Any]) -> Part | None:
    name = tidy(label_of(row, "Name", "DeviceName", "MemberId", "Id"))
    celsius = number(row.get("ReadingCelsius", row.get("Reading")))
    if celsius is None or MARGIN.search(name) or level_of(row.get("Status")) == "empty":
        return None
    limits = limits_of(row)
    level, why = by_limits(row.get("Status"), celsius, limits, "°C")
    inlet = plain(row.get("PhysicalContext")) in {"intake", "room"} or bool(INLET.search(name))
    return make_part(name, level, why, celsius=celsius, inlet=inlet or None, **limits)


def voltage_of(row: dict[str, Any]) -> Part | None:
    name, volts = tidy(label_of(row, "Name", "MemberId", "Id")), number(row.get("ReadingVolts", row.get("Reading")))
    if level_of(row.get("Status")) == "empty" or (volts is None and level_of(row.get("Status")) not in {"ok", *TROUBLES}):
        return None
    limits = limits_of(row)
    if volts is not None and (volts >= 1000 or (not 0 < volts < 100 and any(line and line >= 1000 for line in limits.values()))):  # Some count in millivolts, and their limits do too.
        volts, limits = volts / 1000, {name: line and line / 1000 for name, line in limits.items()}
    level, why = by_limits(row.get("Status"), volts, limits, " V")
    return make_part(name, level, why, volts=volts, **limits)


def without_current(row: dict[str, Any], level: str) -> bool:
    """Whether a power supply is there, but no current comes in. A cable or the socket is to blame, and not the power supply."""
    volts, state = number(row.get("LineInputVoltage")), plain(part(row, "Status").get("State"))
    if plain(part(row, "Oem", "Hpe", "PowerSupplyStatus").get("State")) == "acpowerlost" or plain(row.get("LineInputStatus")) in {"lossofinput", "noinput"}:
        return True
    return level != "ok" and level != "empty" and (volts == 0 or (volts is None and state in {"unavailableoffline", "disabled"}))


def supply_of(row: dict[str, Any], place: int) -> Part:
    metrics, hpe = part(row, "metrics"), part(row, "Oem", "Hpe")
    count = whole(hpe.get("BayNumber")) or last_number(  # Some boards count from 0, and so does the metal.
        row.get("Name"), row.get("MemberId") if not str(row.get("MemberId")).isdigit() else "")
    said, level = plain(part(hpe, "PowerSupplyStatus").get("State")), level_of(row.get("Status"))
    if plain(part(row, "Status").get("State")) == "unavailableoffline" and level == "ok":
        level = "warn"
    if said in HPE_SUPPLY and level in {"ok", "unknown"}:
        level = "note" if said in HARMLESS else "warn"
    dark = without_current(row, level)
    volts = number(row.get("LineInputVoltage")) if row.get("LineInputVoltage") is not None else number(part(metrics, "InputVoltage").get("Reading"))
    given = next((value for value in map(number, (row.get("PowerOutputWatts"), row.get("LastPowerOutputWatts"), part(metrics, "OutputPowerWatts").get("Reading"))) if value is not None), None)
    taken = number(row.get("PowerInputWatts")) if row.get("PowerInputWatts") is not None else number(part(metrics, "InputPowerWatts").get("Reading"))
    most = number(row.get("PowerCapacityWatts")) or number(next(iter(rows(row.get("InputRanges"))), {}).get("OutputWattage"))
    return make_part(
        f"PSU {place if count is None else count}", "warn" if dark else level, NO_CURRENT if dark else HPE_SUPPLY.get(said, ""),
        watts=given, watts_in=taken, most=most or None, volts=volts, maker=label_of(row, "Manufacturer"), model=label_of(row, "Model", "PartNumber"), serial=label_of(row, "SerialNumber"),
        firmware=label_of(row, "FirmwareVersion"), doubt=dark or None,
    )


def spare_of(row: dict[str, Any], kind: str) -> Part | None:
    """Whether there is one more than needed. Where that was never so, somebody wanted it like this."""
    status = part(row, "Status")
    if disks.only_link(row) or row.get("RedundancyEnabled") is False or plain(status.get("State")) in {"disabled", "absent"} or plain(row.get("Mode")) == "notredundant":
        return None
    level = level_of(status)
    if level == "unknown":
        return None
    return make_part(SPARES[kind], "warn" if level in TROUBLES else level, NOT_SPARE if level in TROUBLES else "", spare=True, doubt=level in TROUBLES or None)


def processor_of(row: dict[str, Any]) -> Part:
    count = last_number(row.get("Socket"), row.get("Id"))
    return make_part(
        f"CPU {count}" if count is not None else "CPU", level_of(row.get("Status")), model=label_of(row, "Model", "Version"), maker=label_of(row, "Manufacturer"), cores=whole(row.get("TotalCores")),
        threads=whole(row.get("TotalThreads")), mhz=whole(row.get("MaxSpeedMHz")) or whole(row.get("OperatingSpeedMHz")), serial=label_of(row, "SerialNumber"),
    )


def memory_of(row: dict[str, Any]) -> Part:
    name, said = label_of(row, "DeviceLocator", "SocketLocator", "Name", "Id"), plain(part(row, "Oem", "Hpe").get("DIMMStatus") or row.get("DIMMStatus"))
    level = level_of(row.get("Status"))
    if said in {"notpresent", "emptyornotinstalled"} or (not whole(row.get("CapacityMiB")) and level == "unknown"):
        level = "empty"
    elif said in HPE_MEMORY and level in {"ok", "unknown"}:
        level = "note" if said in HARMLESS else "warn"
    elif said in {"goodinuse", "goodpartiallyinuse", "operable"} and level == "unknown":
        level = "ok"
    return make_part(
        name if re.search(r"dimm", name, re.I) or not name else f"DIMM {name}", level, HPE_MEMORY.get(said, ""),
        size=(whole(row.get("CapacityMiB")) or 0) * 1048576 or None, mhz=whole(row.get("OperatingSpeedMhz")) or None, type=label_of(row, "MemoryDeviceType"), maker=label_of(row, "Manufacturer"),
        model=label_of(row, "PartNumber"), serial=label_of(row, "SerialNumber"),
    )


def is_card(row: dict[str, Any]) -> bool:
    """Whether a PCIe device is one that nobody else tells about. A network card has its ports for that, but only it knows that it is broken itself."""
    said = " ".join(words(row.get(name)) for name in ("Name", "Model", "Description"))
    broken = level_of(row.get("Status")) == "bad" and label_of(row, "SerialNumber")
    return not NO_CARD.search(NETWORK_CARD.sub("", said) if broken else said)


def card_of(row: dict[str, Any]) -> Part:
    slot = label_of(part(row, "Slot", "Location", "PartLocation"), "ServiceLabel") or label_of(part(row, "Location", "PartLocation"), "ServiceLabel") or label_of(part(row, "Oem", "Hpe"), "LocationString")
    model, name = label_of(row, "Model"), label_of(row, "Name", "Id")
    return make_part(
        name if name and not re.fullmatch(r"(PCIe ?)?(Device|Processor|GPU)?", name, re.I) else model or name, level_of(row.get("Status")), model=model, maker=label_of(row, "Manufacturer"),
        serial=label_of(row, "SerialNumber"), firmware=label_of(row, "FirmwareVersion"), slot=slot, gpu=plain(row.get("ProcessorType")) in {"gpu", "accelerator"} or None,
    )


def port_of(row: dict[str, Any], adapter: dict[str, Any]) -> Part:
    said, place = plain(row.get("LinkStatus")), disks.last(link(row))
    speed = number(row.get("CurrentLinkSpeedMbps")) or number(row.get("SpeedMbps")) or (number(row.get("CurrentSpeedGbps")) or 0) * 1000
    up = said in {"up", "linkup"} if said else (True if speed else None)
    name = label_of(row, "Id") or place
    home = label_of(adapter, "Id")
    if not re.search(r"[a-z]", name, re.I) or name == home:  # "1" says nothing without its adapter, and an iDRAC may give a port the name of the adapter.
        name = place if name == home and place else f"{home}-{name}".strip("-")
    macs = next((value for value in (row.get("AssociatedNetworkAddresses"), part(row, "Ethernet").get("AssociatedMACAddresses")) if isinstance(value, list) and value), [row.get("MACAddress")])
    level = level_of(row.get("Status"), "ok" if up else "unknown")
    return make_part(
        name, level, link=up, mbps=int(speed) if speed and up else None, mac=words(macs[0]), model=label_of(adapter, "Model", "Name"), maker=label_of(adapter, "Manufacturer"),
        serial=label_of(adapter, "SerialNumber"), firmware=next((text for text in (label_of(one, "FirmwarePackageVersion") for one in rows(adapter.get("Controllers"))) if text), ""),
        doubt=True if level in TROUBLES and up is False else None,
    )


def battery_of(row: dict[str, Any], name: str) -> Part:
    charge = next((value for value in map(number, (row.get("ChargeLevelPercent"), row.get("ChargePercent"), part(row, "StateOfHealthPercent").get("Reading"))) if value is not None), None)
    status = row.get("Status") or {"Health": {"ok": "OK", "warn": "Warning", "bad": "Critical"}.get(ROLLUP.get(plain(row.get("PrimaryStatus")), ""))}
    return make_part(name, level_of(status), percent=charge, model=label_of(row, "Model", "ProductName"), serial=label_of(row, "SerialNumber"))


def own_names(several: list[Part]) -> list[Part]:
    """No name twice, because alarms and what is remembered hang on it."""
    seen: dict[str, int] = {}
    for one in several:
        name = one["name"] or "?"
        seen[name] = seen.get(name, 0) + 1
        one["name"] = f"{name} ({seen[name]})" if seen[name] > 1 else name
    return several


# ---------------------------------------------------------------------------
# The times and the sentences of a log
# ---------------------------------------------------------------------------


STAMP = re.compile(r"(\d{4})-(\d\d)-(\d\d)[T ](\d\d):(\d\d)(?::(\d\d))?(?:[.,]\d+)?\s*(Z|[+-]\d\d:?\d\d)?", re.I)
# Before this no server that is still in use wrote anything. A BMC without a clock begins with 1970 or 2000.
FIRST_YEAR = 2010
WRONG_CLOCK = 300.0


def when(text: Any, zone: tzinfo | None, first: int = FIRST_YEAR) -> tuple[float | None, str]:
    """The time in a text, and what is doubtful about it: "zone" when it does not say which one it is in, "none" when it is no time at all."""
    found = STAMP.match(words(text))
    if not found:
        return None, "none"
    try:
        moment = datetime(*(int(value or 0) for value in found.groups()[:6]))
        offset = (found[7] or "").replace(":", "")
        if offset and offset not in "Zz":
            shift = timedelta(hours=int(offset[1:3]), minutes=int(offset[3:5]))
            own: tzinfo | None = timezone(-shift if offset[0] == "-" else shift)
        else:
            own = timezone.utc if offset else zone
        if moment.year < first:
            return None, "none"
        return moment.replace(tzinfo=own).timestamp(), "" if offset else "zone"
    except (ValueError, OverflowError, OSError):
        return None, "none"


# Which part a sentence is about. The code of the message comes first, then the kind of the sensor, then the words themselves.
BY_CODE = {
    "FAN": "fan", "PSU": "power", "PWR": "power", "MEM": "memory", "CPU": "processor", "TMP": "temperature", "BAT": "battery", "VLT": "other", "SEC": "other", "NIC": "network", "IOD": "network",
    "PDR": "disk", "VDR": "disk", "CTL": "disk", "ENC": "disk", "SSD": "disk", "BBU": "battery", "PCI": "card", "GPU": "card", "ACC": "card",
}
BY_WORDS = tuple((kind, re.compile(pattern, re.I)) for kind, pattern in (
    ("battery", r"batter|cmos"), ("fan", r"\bfans?\b|\bfan ?\d|cooling|pump"), ("power", r"power suppl|\bpsu?\b|\bpsu? ?\d|input power|power redundan|power unit"),
    ("disk", r"\bdisks?\b|\bdrives?\b|\braid\b|\bssd\b|\bhdd\b|backplane|storage|enclosure|volume"), ("temperature", r"temperature|thermal|overheat|\btemp\b|inlet|environment"),
    ("memory", r"memory|\bp?\w?-?dimm|\becc\b"), ("processor", r"processor|\bcpu ?\d?|\bqpi\b|\bupi\b"),
    ("network", r"network|ethernet|infiniband|\bnic\b|\blink\b|\bport\b"), ("card", r"\bpcie?\b|\bgpu|accelerator|\bslot\b"),
))
# What people do with a server and with the BMC itself. Dell keeps it in the same log.
NO_HARDWARE = {"audit", "configuration", "worknotes"}
NO_HARDWARE_CODE = re.compile(r"^((USR|LOG|RAC|JCP|RED|SWC|VME|IPA|WRK|DIS|SUP|PR|LIC)\d|SYS1\d{3})")
RAISED = re.compile(r"threshold ?(warning|critical)", re.I)


def about(code: str, sensor: str, text: str) -> str:
    kind = BY_CODE.get(re.split(r"[^A-Z]", code)[0])
    if kind:
        return kind
    for words_there in (sensor, text):
        for name, pattern in BY_WORDS:
            if words_there and pattern.search(words_there):
                return name
    return "other"


def entry_of(row: dict[str, Any], name: str, zone: tzinfo | None) -> dict[str, Any] | None:
    """One entry of a log. None: it is not about the hardware."""
    hpe, dell = part(row, "Oem", "Hpe"), part(row, "Oem", "Dell")
    text = " ".join(str(row.get("Message") or row.get("Description") or "").split())[:400]
    code = words(row.get("MessageId")).rpartition(".")[2]
    category = plain(dell.get("Category"))
    if not text or category in NO_HARDWARE or (not category and NO_HARDWARE_CODE.match(code)):
        return None
    severity = plain(hpe.get("Severity")) or plain(row.get("Severity"))
    level = {"caution": "warn", "repaired": "info"}.get(severity) or {"ok": "info"}.get(HEALTH.get(severity, "ok"), HEALTH.get(severity, "info"))
    raised = RAISED.search(re.sub(r"(?<=[a-z])(?=[A-Z])", " ", code)) if level == "info" else None  # OpenBMC writes "OK" beside a crossed limit.
    if raised:
        level = "bad" if raised[1].lower() == "critical" else "warn"
    moment, doubt = when(row.get("Created"), zone)
    sensor = " ".join(filter(None, (words(row.get("SensorType")), words(hpe.get("ClassDescription")))))
    return {
        "log": name, "id": words(row.get("Id")) or disks.last(link(row)), "time": moment, "doubt": doubt, "level": level, "part": about(code, sensor, text), "text": text, "code": code,
        "fixed": hpe.get("Repaired") is True or row.get("Resolved") is True, "todo": " ".join(str(hpe.get("RecommendedAction") or row.get("Resolution") or "").split())[:400],
    }


def mark_of(row: dict[str, Any]) -> tuple[int, ...]:
    """Where an entry stands in its log. The numbers grow until somebody clears the log."""
    return tuple(int(digits) for digits in re.findall(r"\d{1,18}", words(row.get("Id")) or disks.last(link(row)))[:3])


# The logs about the hardware, the best one first. A server often has more of them, about logins and the like.
LOGS = tuple(re.compile(pattern, re.I) for pattern in (r"^iml$", r"^sel$", r"^system ?event ?log$", r"^platform ?log$", r"^log1$", r"^event ?log$", r"health|system.?event|event.?log|hardware"))
OTHER_LOGS = re.compile(r"audit|security|journal|dump|post ?code|maintenance|ilo event|^iel$|^sl$|crash|debug|console|operate|run ?log", re.I)


# ---------------------------------------------------------------------------
# The BMC of one server
# ---------------------------------------------------------------------------


class Bmc(disks.Redfish):
    """The questions about the parts of one server. A BMC is slow, so most of them are asked only now and then, or when its summed health changes."""

    def __init__(self, ask: disks.Ask, known: disks.Known, until: float) -> None:
        super().__init__(ask, known, until)
        self.stumbled = False  # Something that should be there was not answered as a whole.

    def get(self, place: str, way: str = "") -> tuple[int, dict[str, Any]]:
        try:
            status, answer = super().get(place, way)
        except (TimeoutError, ConnectionError, disks.Refused, disks.Without):
            raise
        except OSError:
            self.stumbled = True
            raise
        # When it only cannot put everything into one answer, the plain question comes next.
        self.stumbled = self.stumbled or (not way and (status >= 500 or (status == 200 and not answer)))
        return status, answer

    def peek(self, place: str) -> dict[str, Any]:
        """What is only good to know. Nothing when the BMC does not have it, or does not show it to this account."""
        if not place:
            return {}
        try:
            return self.page(place)
        except (TimeoutError, ConnectionError):
            raise
        except (disks.Refused, disks.Without, OSError):
            return {}

    def names(self, place: str, most: int = 128) -> list[dict[str, Any]]:
        """What stands in a collection, whole or only as a link."""
        if not place:
            return []
        try:
            return self.listed(place)[:most]
        except (TimeoutError, ConnectionError):
            raise
        except (disks.Refused, disks.Without):
            return []
        except OSError:
            self.stumbled = True
            return []

    def each(self, place: str, most: int = 128) -> list[dict[str, Any]]:
        """The same, each with everything about it."""
        return [one for one in (self.peek(link(one)) if disks.only_link(one) else one for one in self.names(place, most)) if one]

    def sometimes(self, name: str, lasts: float, ask: Callable[[], Any], sign: str = "") -> Any:
        """A group that is asked again when it is older than this, or when the sign is another one than before.

        When that does not work out, the last answer stays and the rest is still asked. After a question that took too long, everything else
        waits for the next look. An answer with a hole in it does not count at once: a BMC has bad moments, and nobody has pulled a fan then.
        """
        slow, notes = self.known.slow, self.known.notes
        asked, value, before = slow.get(name, (-math.inf, None, sign))
        # Where nothing was found, it is worth another try before long.
        if (time.monotonic() - asked < (lasts if value else min(lasts, HALF_HOUR)) and before == sign) or self.tired or not self.can(name):
            return value
        self.stumbled = False
        try:
            fresh = ask()
        except (TimeoutError, ConnectionError):
            if not lasts:
                raise
            self.tired = True
            if notes.pop(f"slow {name}", None):
                self.cannot(name)  # Twice is enough for a day.
            else:
                notes[f"slow {name}"] = True
            return value
        except (disks.Refused, disks.Without, OSError):
            fresh, self.stumbled = value, True
        notes.pop(f"slow {name}", None)
        if self.stumbled and self.patient(name):
            if name not in slow:
                slow[name] = -math.inf, fresh, sign
            return slow[name][1]
        notes.pop(f"stumbled {name}", None)
        slow[name] = time.monotonic(), fresh, sign
        return fresh

    def patient(self, name: str) -> bool:
        """Whether an answer with a hole in it is worth another try. After a few of them, this is how it is."""
        count = self.known.notes.get(f"stumbled {name}", 0) + 1
        self.known.notes[f"stumbled {name}"] = count % (STUMBLES + 1)
        return count <= STUMBLES

    # --- what stands around the system ---

    def chassis(self, system: dict[str, Any]) -> list[str]:
        """The boxes whose fans and temperatures belong to this server. OpenBMC may link one that has none."""
        def useful(place: str) -> bool:
            return any(link(self.peek(place).get(name)) for name in ("Thermal", "Power", "ThermalSubsystem", "PowerSubsystem", "Sensors"))

        linked = [link(one) for one in rows(part(system, "Links").get("Chassis")) if link(one)][:4]
        if linked and any(map(useful, linked)):
            return linked
        everything = link(self.slowly(disks.ROOT, self.root).get("Chassis")) or "/redfish/v1/Chassis"
        return [place for place in map(link, self.names(everything, 12)) if place and useful(place)][:4] or linked

    def manager(self, system: dict[str, Any]) -> str:
        linked = [link(one) for one in rows(part(system, "Links").get("ManagedBy")) if link(one)]
        everything = link(self.slowly(disks.ROOT, self.root).get("Managers")) or "/redfish/v1/Managers"
        return next(iter(linked), "") or next((link(one) for one in self.names(everything) if link(one)), "")

    # --- the parts ---

    def climate(self, chassis: dict[str, Any], sensors: list[dict[str, Any]]) -> dict[str, list[Part]]:
        """Fans, temperatures and whether there are more fans than needed."""
        thermal = self.peek(link(chassis.get("Thermal")))
        fans, heat, spare = rows(thermal.get("Fans")), rows(thermal.get("Temperatures")), thermal.get("Redundancy") or thermal.get("FanRedundancy")
        if not (fans or heat):
            newer = self.peek(link(chassis.get("ThermalSubsystem")))
            fans, spare = self.each(link(newer.get("Fans"))), newer.get("FanRedundancy")
            heat = [one for one in sensors if plain(one.get("ReadingType")) == "temperature"]
            if not heat:
                there = rows(self.peek(link(newer.get("ThermalMetrics"))).get("TemperatureReadingsCelsius"))
                heat = [one for one in there if not NO_HEAT.search(words(one.get("DeviceName")))]
        spares = [spare_of(one, "fan") for one in rows(spare)[:1]]
        return {"fan": [*(fan_of(one) for one in fans if not words(one.get("FanName") or one.get("Name")).startswith("%")), *filter(None, spares)], "temperature": list(filter(None, map(temperature_of, heat)))}

    def supply(self, chassis: dict[str, Any], sensors: list[dict[str, Any]]) -> tuple[dict[str, list[Part]], float | None]:
        """Power supplies, voltages and batteries, and what the whole server draws."""
        electric = self.peek(link(chassis.get("Power")))
        supplies, spare, volts = rows(electric.get("PowerSupplies")), electric.get("Redundancy") or electric.get("PowerRedundancy"), rows(electric.get("Voltages"))
        control = electric.get("PowerControl")
        control = rows([control] if isinstance(control, dict) else control)
        batteries = [part(one, "Oem", "Supermicro", "Battery") for one in control]
        if not supplies and link(chassis.get("PowerSubsystem")):
            newer = self.peek(link(chassis.get("PowerSubsystem")))
            supplies = [{**one, "metrics": self.peek(link(one.get("Metrics")))} for one in self.each(link(newer.get("PowerSupplies")), 16)]
            spare = spare or newer.get("PowerSupplyRedundancy")
            batteries += self.each(link(newer.get("Batteries")), 8)
        if not volts:
            volts = [one for one in sensors if plain(one.get("ReadingType")) == "voltage"]
        batteries += rows(part(chassis, "Oem", "Hpe").get("SmartStorageBattery"))
        found: dict[str, list[Part]] = {"power": [supply_of(one, place) for place, one in enumerate(supplies, 1)], "battery": [], "voltage": []}
        found["power"] += filter(None, [spare_of(one, "power") for one in rows(spare)[:1]])
        found["battery"] += [battery_of(one, label_of(one, "Name", "ProductName", "Model") or BATTERIES) for one in batteries if one]
        for one in filter(None, map(voltage_of, volts)):
            found["battery" if BATTERY.search(one["name"]) else "voltage"].append(one)
        watts = next((value for value in (number(one.get("PowerConsumedWatts")) for one in control) if value), None)
        if watts is None and link(chassis.get("EnvironmentMetrics")):
            watts = number(part(self.peek(link(chassis.get("EnvironmentMetrics"))), "PowerWatts").get("Reading"))
        return found, watts or sum(one.get("watts_in", 0) for one in found["power"]) or None

    def processors(self, systems: list[dict[str, Any]]) -> dict[str, list[Part]]:
        found: dict[str, list[Part]] = {"processor": [], "card": []}
        for system in systems:
            for one in self.each(link(system.get("Processors"))):
                kind = plain(one.get("ProcessorType"))
                if kind in {"cpu", ""}:
                    found["processor"].append(processor_of(one))
                elif kind in {"gpu", "accelerator", "fpga"}:
                    found["card"].append(card_of(one))
        return found

    def memory(self, systems: list[dict[str, Any]]) -> dict[str, list[Part]]:
        found = []
        for system in systems:
            for one in self.each(link(system.get("Memory"))):
                module = memory_of(one)
                if module["level"] in TROUBLES and link(one.get("Metrics")):
                    metrics = self.peek(link(one.get("Metrics")))
                    counts = part(metrics, "LifeTime") or part(metrics, "CurrentPeriod")
                    module.update({name: count for name, count in (("corrected", whole(counts.get("CorrectableECCErrorCount"))), ("uncorrected", whole(counts.get("UncorrectableECCErrorCount")))) if count is not None})
                found.append(module)
        return {"memory": found}

    def network(self, system: dict[str, Any], boxes: list[dict[str, Any]]) -> dict[str, list[Part]]:
        found = []
        for box in boxes:
            for adapter in self.each(link(box.get("NetworkAdapters")), 16):
                ports = [port_of(one, adapter) for one in self.each(link(adapter.get("Ports")) or link(adapter.get("NetworkPorts")), 16)]
                level = level_of({**part(adapter, "Status"), "HealthRollup": None})
                if not ports or (level in TROUBLES and not any(one["level"] in TROUBLES for one in ports)):
                    ports.insert(0, make_part(label_of(adapter, "Id", "Name"), level, model=label_of(adapter, "Model", "Name"), maker=label_of(adapter, "Manufacturer"), serial=label_of(adapter, "SerialNumber")))
                found += ports
        return {"network": found or [port_of(one, {}) for one in self.each(link(system.get("EthernetInterfaces")), 32)]}

    def cards(self, system: dict[str, Any], boxes: list[dict[str, Any]]) -> dict[str, list[Part]]:
        """The cards in the slots. An iDRAC lists the links in the system, the others have a collection."""
        listed = system.get("PCIeDevices")
        places = [link(one) for one in rows(listed) if link(one)]
        devices = [self.peek(place) for place in places[:40]] if places else self.each(link(listed) or next((link(box.get("PCIeDevices")) for box in boxes if link(box.get("PCIeDevices"))), ""), 40)
        found = [card_of(one) for one in devices if one and is_card(one)]
        return {"card": [one for one in found if one["name"]]}

    def controllers(self, storage: str) -> dict[str, list[Part]]:
        """The RAID controllers and their batteries. The disks behind them are the business of disks.py."""
        found: dict[str, list[Part]] = {"card": [], "battery": []}
        for one in self.each(storage, 16):
            inside = next(iter(rows(one.get("StorageControllers"))), {})
            status = {key: value for key, value in (part(one, "Status") or part(inside, "Status")).items() if key != "HealthRollup"}
            name, model = label_of(one, "Name", "Id"), label_of(inside, "Model", "Name")
            if model and not NO_CONTROLLER.search(f"{name} {model} {words(one.get('Id'))}"):
                found["card"].append(make_part(model, level_of(status), model=name if name != model else "", maker=label_of(inside, "Manufacturer"), serial=label_of(inside, "SerialNumber"), firmware=label_of(inside, "FirmwareVersion"), raid=True))
            battery = part(one, "Oem", "Dell", "DellControllerBattery")
            if battery:
                found["battery"].append(battery_of(battery, f"RAID battery {words(one.get('Id'))}".strip()))
        return found

    def firmware(self) -> list[dict[str, str]]:
        """What runs now, without the versions from before and the ones that wait. A disk that is there ten times is told once."""
        service = self.peek(link(self.slowly(disks.ROOT, self.root).get("UpdateService")) or "/redfish/v1/UpdateService")
        listed = self.each(link(service.get("FirmwareInventory")))
        dell = any(words(one.get("Id")).startswith("Installed-") for one in listed)
        found = {}
        for one in listed:
            name, version, key = label_of(one, "Name", "Description", "Id"), label_of(one, "Version"), words(one.get("Id"))
            if name and version and (key.startswith("Installed-") if dell else not re.search(r"previous|backup|golden|staging|available|pending|recovery|redundant", f"{key} {name}", re.I)):
                found[name, version] = {"name": re.sub(r"^Firmware:", "", name), "version": version}
        return list(found.values())[:200]

    # --- the log ---

    def logs(self, homes: list[dict[str, Any]]) -> list[tuple[str, str]]:
        """The logs about the hardware, with their names and where their entries live."""
        best: list[tuple[int, str, str]] = []
        for home in homes:
            there = []
            for one in self.each(link(home.get("LogServices")), 16):
                key, entries = words(one.get("Id")) or disks.last(link(one)), link(one.get("Entries"))
                texts = [text for text in (key, words(one.get("Name"))) if text]
                if not entries or any(map(OTHER_LOGS.search, texts)):
                    continue
                if key.lower() in {"sel", "lclog"} and "idrac" in entries.lower():
                    best.append((-1, key, entries))  # An iDRAC has two, and neither of them has everything.
                    continue
                place = next((place for place, pattern in enumerate(LOGS) if any(map(pattern.search, texts))), None)
                if place is not None:
                    there.append((place, key, entries))
            if there and not best:
                best.append(min(there))
        return [(name, entries) for _, name, entries in best]

    PAGES = {"lclog": 10}

    def news(self, name: str, entries: str, mark: tuple[int, ...]) -> tuple[list[dict[str, Any]], tuple[int, ...]]:
        """The entries after this mark, in whatever order the BMC tells them, and the new mark."""
        found: list[dict[str, Any]] = []
        place, skipped = entries, False
        for _ in range(self.PAGES.get(name.lower(), 40)):
            page = self.page(place)
            these = rows(page.get("Members"))
            found += these
            place = link({"@odata.id": page.get("Members@odata.nextLink")})
            marks = list(map(mark_of, found))
            if not place or not these:
                break
            if marks[0] > marks[-1]:  # The newest first.
                if marks[0] < mark:
                    mark = ()
                if marks[-1] <= mark:
                    break
            elif mark and not skipped:
                # The oldest first, and most of it is known. What is at the end is enough.
                skipped, count = True, whole(page.get("Members@odata.count")) or 0
                end = rows(self.peek(f"{entries}?$skip={count - len(these)}").get("Members")) if count > 2 * len(these) else []
                if end and mark_of(end[-1]) > marks[-1]:
                    found = end
                    break
        newest = max(map(mark_of, found), default=())
        if newest < mark:
            mark = ()  # Somebody cleared the log, and the numbers began anew.
        fresh = [one for one in found if mark_of(one) > mark or not mark_of(one)]
        links = [one for one in fresh if disks.only_link(one)]
        if len(links) > 8 and self.way and self.can("entries"):
            try:
                status, answer = self.get(entries, self.way)
            except (TimeoutError, ConnectionError):
                self.cannot("entries")  # The next look asks for them one by one.
                raise
            except OSError:
                status, answer = 0, {}
            whole_ones = {link(one): one for one in rows(answer.get("Members")) if not disks.only_link(one)} if status == 200 else {}
            if not whole_ones:
                self.cannot("entries")
            fresh = [whole_ones.get(link(one), one) for one in fresh]
        fresh = sorted(fresh, key=mark_of)[-MOST_OF_ONE:]
        fresh = fresh[-200:] if any(map(disks.only_link, fresh)) else fresh
        asked = []
        for one in fresh:
            try:
                asked.append(self.peek(link(one)) if disks.only_link(one) else one)
            except (TimeoutError, ConnectionError):
                if not asked:
                    raise
                return [one for one in asked if one], max(map(mark_of, fresh[:len(asked)]))  # The next look goes on from here.
        return [one for one in asked if one], newest or mark


NO_CONTROLLER = re.compile(r"ahci|\bsata\b|chipset|^cpu\b|cpu\.\d|pcie extender|direct attached|nvme (ssd|drive)", re.I)


def main_system(systems: list[dict[str, Any]]) -> dict[str, Any]:
    """A server with an NVIDIA board has a second system for the graphics cards alone."""
    return max(systems, key=lambda system: bool(label_of(system, "BiosVersion")) * 2 + bool(label_of(system, "Model")), default={})


def heading(system: dict[str, Any], manager: dict[str, Any], zone: tzinfo | None) -> Report:
    """Who the server is."""
    vendor, dell = disks.maker(system.get("Manufacturer")), part(system, "Oem", "Dell", "DellSystem")
    serial, sku = label_of(system, "SerialNumber"), label_of(system, "SKU")
    if vendor == "Dell":
        sku = sku or label_of(dell, "NodeID", "ChassisServiceTag")
    generation = re.match(r"(\d+)G", words(dell.get("SystemGeneration")) or words(manager.get("Model")))
    firmware = label_of(manager, "FirmwareVersion")
    named = re.match(r"(iLO \d+)\s*v?(\S+)", firmware)
    board = named[1] if named else GENERATIONS.get(int(generation[1]), "iDRAC") if vendor == "Dell" and generation else "XClarity" if vendor == "Lenovo" else "OpenBMC" if "openbmc" in plain(manager.get("Model")) else ""
    state = words(system.get("PowerState"))
    started, _ = when(system.get("LastResetTime"), zone)
    return {
        "vendor": vendor, "model": hardware.clean(words(system.get("Model"))), "tag": sku if vendor == "Dell" else serial, "serial": serial, "name": label_of(system, "HostName"), "bios": label_of(system, "BiosVersion"),
        "bmc": named[2] if named else firmware, "board": board, "power": "off" if state in disks.OFF else "on" if state == "On" else "", "started": started,
    }


class Servers(disks.Sources):
    """What the BMCs of the servers say about their parts: iDRAC, iLO, XClarity, Supermicro and OpenBMC."""

    ABOUT = "parts"
    PAUSES = {"ok": 300.0, "silent": 120.0, "refused": 900.0, "without": 3600.0}
    GOOD_FOR = 1200.0
    LONGEST = 240.0

    def __init__(self, ask: disks.Ask, zone: tzinfo | None = None, turns: disks.Turns | None = None, book: Book | None = None) -> None:
        super().__init__(ask, zone, turns)
        self.book = book or Book()

    def address(self, server: str) -> str:
        """Where the page of a BMC is."""
        known = next((one for name, one in self._known.items() if disks.short(name) == server), None)
        return disks.Talk(self.ask, known.board.address, 0).place if known else ""

    def servers(self) -> set[str]:
        return {disks.short(name) for name in self._known}

    def reports(self) -> list[Report]:
        return [report for known in self._known.values() if known.answer for report in known.answer[1]]

    def _read(self, known: disks.Known, until: float) -> list[Any]:
        bmc, looked, server = Bmc(self.ask, known, until), time.time(), disks.short(known.board.server)
        systems = [bmc.needed(place) for place in bmc.slowly(disks.SYSTEMS, bmc.systems)]
        system = main_system(systems)
        if not system:
            raise disks.Without
        home = bmc.sometimes("manager", DAY, lambda: bmc.manager(system)) or ""
        manager = bmc.sometimes("its own page", 0, lambda: bmc.peek(home)) or {}
        report = {"server": server, "source": "bmc", "looked": looked, **heading(system, manager, self.zone)}
        clock, doubt = when(manager.get("DateTime"), timezone.utc, 1)
        # Without a time zone nobody can tell a few hours, but 1970 is wrong everywhere.
        report["clock"] = round(clock - looked) if clock is not None and abs(clock - looked) > (DAY if doubt else WRONG_CLOCK) else None
        health = self._summed(system)
        places = bmc.sometimes("chassis", DAY, lambda: bmc.chassis(system)) or []
        boxes = bmc.sometimes("boxes", 0, lambda: [box for box in map(bmc.peek, places) if box]) or []

        groups: list[dict[str, list[Part]]] = []
        for number, box in enumerate(boxes):
            climate, electric, watts = bmc.sometimes(f"air and current {number}", 0, lambda box=box: self._air_and_current(bmc, box)) or ({}, {}, None)
            groups += [climate, electric]
            report["watts"] = report.get("watts") or watts
        # These change seldom. When the summed health does, everything is asked at once.
        storage = link(system.get("Storage"))
        for name, lasts, ask in (
            ("memory", HALF_HOUR, lambda: bmc.memory(systems)), ("processors", HALF_HOUR, lambda: bmc.processors(systems)), ("network", HALF_HOUR, lambda: bmc.network(system, boxes)),
            ("controllers", HALF_HOUR, lambda: bmc.controllers(storage) if storage else {}), ("cards", DAY, lambda: bmc.cards(system, boxes)),
        ):
            groups.append(bmc.sometimes(name, lasts, ask, health) or {})
        report["firmware"] = bmc.sometimes("firmware", DAY, bmc.firmware) or []
        groups.append(self._others(system, boxes))
        parts = gathered(groups)
        if report["power"] == "off":
            parts = resting(parts)
        report["parts"] = self.book.calm(server, parts, looked)
        # Whatever the BMC means that has no part here. Disks have a place of their own.
        if health in TROUBLES and not any(one["level"] in {*TROUBLES, "note"} for several in parts.values() for one in several):
            storage = self._storage(system)
            if storage in TROUBLES:
                report["storage"] = storage  # Whether a disk that disks.py knows is the reason, only with_storage() can say.
            else:
                parts["other"] = [make_part(WHOLE, "warn", SOMEWHERE, quiet=True)]
        self._read_logs(bmc, server, [system, manager, *boxes[:1]], looked, report["clock"] or 0)
        return [report]

    def _air_and_current(self, bmc: Bmc, box: dict[str, Any]) -> tuple[dict[str, list[Part]], dict[str, list[Part]], float | None]:
        newer = not link(box.get("Thermal")) or not link(box.get("Power"))
        sensors = self._sensors(bmc, box) if newer else []
        return bmc.climate(box, sensors), *bmc.supply(box, sensors)

    @staticmethod
    def _sensors(bmc: Bmc, box: dict[str, Any]) -> list[dict[str, Any]]:
        """The newer list with a page for each sensor. It is only used where one answer brings all of them, or where there are few."""
        place = link(box.get("Sensors"))
        listed = bmc.names(place, 400)
        if sum(map(disks.only_link, listed)) > 24:
            return []
        return [one for one in (bmc.peek(link(one)) if disks.only_link(one) else one for one in listed) if one]

    @staticmethod
    def _summed(system: dict[str, Any]) -> str:
        status, hpe = part(system, "Status"), part(system, "Oem", "Hpe", "AggregateHealthStatus")
        return HEALTH.get(plain(hpe.get("AggregateServerHealth"))) or HEALTH.get(plain(status.get("HealthRollup"))) or HEALTH.get(plain(status.get("Health")), "unknown")

    @staticmethod
    def _storage(system: dict[str, Any]) -> str:
        """How the storage of the server is, where the BMC sums it up."""
        dell = ROLLUP.get(plain(part(system, "Oem", "Dell", "DellSystem").get("StorageRollupStatus")))
        hpe = HEALTH.get(plain(part(system, "Oem", "Hpe", "AggregateHealthStatus", "Storage", "Status").get("Health")))
        return next((level for level in TROUBLES if level in {dell, hpe}), "")

    @staticmethod
    def _others(system: dict[str, Any], boxes: list[dict[str, Any]]) -> dict[str, list[Part]]:
        """The cover, and the batteries that an iDRAC only sums up."""
        dell, found = part(system, "Oem", "Dell", "DellSystem"), {}
        said = next((text for text in (plain(part(box, "PhysicalSecurity").get("IntrusionSensor")) for box in boxes) if text), "")
        level = {"normal": "ok", "hardwareintrusion": "warn", "tamperingdetected": "warn"}.get(said) or {"ok": "ok", "warn": "warn", "bad": "warn"}.get(ROLLUP.get(plain(dell.get("IntrusionRollupStatus")), ""))
        if level:
            found["intrusion"] = [make_part(COVER, level, OPEN if level == "warn" else "", doubt=level == "warn" or None)]
        level = ROLLUP.get(plain(dell.get("BatteryRollupStatus")))
        if level:
            found["summed battery"] = [make_part(BATTERIES, level)]
        return found

    def _read_logs(self, bmc: Bmc, server: str, homes: list[dict[str, Any]], looked: float, wrong_by: float) -> None:
        if bmc.tired:
            return
        for name, entries in bmc.sometimes("logs", DAY, lambda: bmc.logs(homes)) or []:
            mark, bmc.stumbled = self.book.mark(server, name), False
            try:
                found, newest = bmc.news(name, entries, mark or ())
            except (TimeoutError, ConnectionError):
                return  # The next look goes on from the same mark.
            except (disks.Refused, disks.Without, OSError):
                continue
            if bmc.stumbled and bmc.patient(f"log {name}"):
                continue  # What could not be read now would be left out for ever.
            self.book.note(server, name, [entry for entry in (entry_of(one, name, self.zone) for one in found) if entry], newest, looked, wrong_by)


def gathered(groups: Iterable[Mapping[str, list[Part]] | None]) -> dict[str, list[Part]]:
    """The parts of all groups by kind. Every part is a new one, because the groups are used again."""
    found: dict[str, list[Part]] = {kind: [] for kind in KINDS}
    summed: list[Part] = []
    for group in groups:
        for kind, several in (group or {}).items():
            (summed if kind == "summed battery" else found[kind]).extend(dict(one) for one in several)
    known: dict[str, Part] = {}
    cards = []
    ports: dict[str, list[str]] = {}
    for one in found["network"]:
        ports.setdefault(one.get("serial") or "", []).append(one["level"])
    for card in found["card"]:  # A graphics card is a processor and a PCIe card at once.
        serial = card.get("serial") or ""
        if serial in known:
            first = known[serial]
            if card["level"] in TROUBLES and WORST_FIRST.index(card["level"]) < WORST_FIRST.index(first["level"]):
                first.update(level=card["level"], why=card["why"])  # The board finds it bad in one of its two lists only.
        # The ports of a network card stand for it, as long as they are not better than the card.
        elif not serial or serial not in ports or (card["level"] in TROUBLES and card["level"] not in ports[serial] and "bad" not in ports[serial]):
            cards.append(card)
            known.update({serial: card} if serial else {})
    if any(card.get("gpu") for card in cards):
        models = {card.get("model") for card in cards if card.get("gpu")}
        cards = [card for card in cards if card.get("gpu") or card.get("serial") or card.get("model") not in models]
    found["card"] = cards
    # The sum of all batteries says something only where no battery is there itself, or where none of them is to blame.
    worst = min((WORST_FIRST.index(one["level"]) for one in found["battery"]), default=len(WORST_FIRST))
    found["battery"] += [one for one in summed if WORST_FIRST.index(one["level"]) < worst]
    return {kind: own_names(several) for kind, several in found.items() if several}


def resting(parts: dict[str, list[Part]]) -> dict[str, list[Part]]:
    """A server that is off has no fans that turn and no links. What it needs to start is still looked at."""
    for kind in ("fan", "temperature", "voltage", "network", "card"):
        for one in parts.get(kind, []):
            if one["level"] != "empty":
                one.update(level="unknown", why=SERVER_OFF)
                one.pop("doubt", None)
    return parts


# ---------------------------------------------------------------------------
# What the sensors say through ipmi_exporter
# ---------------------------------------------------------------------------


SENSOR_KINDS = {
    "fan": "fan", "temperature": "temperature", "voltage": "voltage", "powersupply": "power", "powerunit": "power", "memory": "memory", "processor": "processor", "battery": "battery",
    "physicalsecurity": "intrusion", "chassisintrusion": "intrusion", "slotconnector": "card", "addincard": "card", "lan": "network",
}
SENSOR_STATES = {0: "ok", 1: "warn", 2: "bad"}
SENSOR_VALUES = {
    "ipmi_fan_speed_rpm": ("fan", "rpm", 1), "ipmi_fan_speed_ratio": ("fan", "percent", 100), "ipmi_temperature_celsius": ("temperature", "celsius", 1), "ipmi_voltage_volts": ("voltage", "volts", 1),
}
SENSOR_LEVELS = {"ipmi_fan_speed_state": "fan", "ipmi_temperature_state": "temperature", "ipmi_voltage_state": "voltage"}
SENSOR_QUERY = '{__name__=~"ipmi_(fan_speed|temperature|voltage)_.*|ipmi_sensor_state|ipmi_bmc_info|ipmi_chassis_power_state|ipmi_dcmi_power_consumption_watts|ipmi_sel_logs_count"}'


def same_name(sensor: str, kind: str | None) -> str:
    """The name that this part has over Redfish. The sensors stand in when a BMC falls silent there, and then the same trouble must not look like another one."""
    if kind == "power" and (found := re.fullmatch(r"(?:PSU?|Power Supply(?: Bay)?) ?#?(\d+)", sensor, re.I)):
        return f"PSU {found[1]}"
    return SPARES[kind] if kind in SPARES and re.search(r"redundan", sensor, re.I) else sensor


def of_sensors(series: Iterable[Mapping[str, Any]], looked: float) -> dict[str, Report]:
    """The parts of servers as far as their sensors tell. The label "server" says from whom they are, and a value of None that it is none."""
    reports: dict[str, Report] = {}
    parts: dict[tuple[str, str, str], Part] = {}
    for row in series:
        labels, value = row["metric"], number(row["value"])
        name, server = labels.get("__name__", ""), disks.short(labels.get("server", ""))
        report = reports.setdefault(server, {"server": server, "source": "sensors", "looked": looked, "parts": {}})
        if name == "ipmi_bmc_info":
            report.update(bmc=hardware.clean(labels.get("firmware_revision")), bios=hardware.clean(labels.get("system_firmware_version")), vendor=disks.maker(re.sub(r"\s*\(\d+\)$", "", labels.get("manufacturer_id", ""))))
        elif name == "ipmi_chassis_power_state" and value is not None:
            report["power"] = "on" if value else "off"
        elif name == "ipmi_dcmi_power_consumption_watts" and value:
            report["watts"] = value
        elif name == "ipmi_sel_logs_count" and value is not None:
            report["entries"] = int(value)
        kind, key, times = SENSOR_VALUES.get(name, (SENSOR_LEVELS.get(name) or (SENSOR_KINDS.get(plain(labels.get("type"))) if name == "ipmi_sensor_state" else None), "", 1))
        sensor = same_name(tidy(words(labels.get("name"))), kind)
        if not kind or not sensor or (kind == "temperature" and MARGIN.search(sensor)):
            continue
        one = parts.setdefault((server, kind, f"{labels.get('id', '')} {sensor}"), make_part(sensor, "unknown", spare=sensor in SPARES.values() or None))
        if key and value is not None:
            one[key] = round(value * times, 3)
        elif not key and value is not None:
            one["level"] = SENSOR_STATES.get(int(value), "unknown")
    for (server, kind, _), one in parts.items():
        if kind == "temperature" and "celsius" not in one:
            continue
        if one["level"] in TROUBLES:
            one["why"] = STOPPED if one.get("rpm") == 0 else OPEN if kind == "intrusion" else BROKEN if one["level"] == "bad" else ODD
            if one.get("spare"):
                one.update(level="warn", why=NOT_SPARE)
            if kind in {"power", "intrusion"} or one.get("spare"):
                one["doubt"] = True  # A sensor does not say whether somebody left it like this on purpose.
        if kind == "temperature" and INLET.search(one["name"]):
            one["inlet"] = True
        where = "battery" if kind == "voltage" and BATTERY.search(one["name"]) else kind
        reports[server]["parts"].setdefault(where, []).append(one)
    for report in reports.values():
        report["parts"] = {kind: own_names(sorted(report["parts"][kind], key=lambda one: hardware.natural(one["name"]))) for kind in KINDS if kind in report["parts"]}
        if report.get("power") == "off":
            resting(report["parts"])
    return reports


# ---------------------------------------------------------------------------
# What is remembered
# ---------------------------------------------------------------------------


LONGEST_LOG, MOST_ENTRIES, MOST_OF_ONE = 400 * DAY, 5000, 1000
FORGOTTEN = 30 * DAY
SAME_EVENT = 120.0  # An iDRAC writes one event into both of its logs.


class Book:
    """What stays when D-aquila is started anew: the last word of every server, which parts were well once, and the hardware logs."""

    def __init__(self, folder: Path | None = None) -> None:
        self.folder = folder
        self.lock = threading.RLock()
        self.reports: dict[str, Report] = {}
        self.good: dict[str, dict[str, float]] = {}  # Server -> the parts that were well once.
        self.marks: dict[str, dict[str, Any]] = {}  # Server -> how far each of its logs is read, and since when.
        self.log: list[dict[str, Any]] = []
        self.servers: list[dict[str, Any]] = []  # Everything about every server, as the page shows it.
        self._loaded = folder is None
        self._new = False
        self._log_changed = False
        self._saved = -math.inf

    def keep_in(self, folder: Path) -> None:
        self.folder, self._loaded = folder, False

    def load(self) -> None:
        with self.lock:
            if self._loaded or not self.folder:
                return
            self._loaded = True
            for name in ("parts.json", "parts-log.json"):
                try:
                    data = json.loads((self.folder / name).read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    continue
                if name == "parts-log.json" and isinstance(data, list):
                    self.log = [entry for entry in data if isinstance(entry, dict) and "server" in entry and "text" in entry] + self.log
                elif isinstance(data, dict):
                    for key, there in (("reports", self.reports), ("good", self.good), ("marks", self.marks)):
                        there.update({server: value for server, value in part(data, key).items() if server not in there and isinstance(value, dict)})

    def save(self, write: Callable[[Path, str], None]) -> None:
        """Values change all the time, and nobody needs them after a restart. So most of the time nothing is written."""
        self.load()
        with self.lock:
            if not self.folder or not (self._new or self._log_changed or (self.reports and time.monotonic() - self._saved > 600)):
                return
            texts = {"parts.json": json.dumps({"reports": self.reports, "good": self.good, "marks": self.marks}, ensure_ascii=False)}
            if self._log_changed:
                texts["parts-log.json"] = json.dumps(self.log, ensure_ascii=False)
            self._new, self._log_changed, self._saved = False, False, time.monotonic()
        # The log first. When the marks are older than it, some entries are only read twice.
        for name in sorted(texts):
            write(self.folder / name, texts[name])

    # --- the parts ---

    def calm(self, server: str, parts: dict[str, list[Part]], now: float) -> dict[str, list[Part]]:
        """What may be so on purpose is a trouble only when it was different once."""
        self.load()
        with self.lock:
            good = self.good.setdefault(server, {})
            for kind, several in parts.items():
                never = False  # Whether one of them was never well.
                for one in several:
                    key, doubt = f"{kind}:{one['name']}", one.pop("doubt", None)
                    if one["level"] == "ok" and kind in {"power", "fan", "intrusion", "network"} and one.get("link") is not False:
                        if key not in good:
                            good[key], self._new = now, True
                    elif doubt and one["level"] in TROUBLES and key not in good:
                        one["level"] = "note"
                        never = never or not one.get("spare")
                # Whoever repairs the broken one has the spare one again. And one that nobody ever plugged in says already why there is no spare one.
                broken = any(one["level"] in TROUBLES and not one.get("spare") for one in several)
                for one in several:
                    if one.get("spare") and (broken or (never and one["level"] == "note")):
                        one["quiet"] = True
        return parts

    def take(self, reports: Iterable[Report], there: set[str]) -> None:
        """The newest word of each server. One that left the file is forgotten after a while."""
        self.load()
        with self.lock:
            for report in reports:
                before = self.reports.get(report["server"])
                if before and levels(before) != levels(report):
                    self._new = True
                self._new = self._new or not before
                self.reports[report["server"]] = report
            now = time.time()
            for server in [server for server, report in self.reports.items() if server not in there and now - report["looked"] > FORGOTTEN]:
                for table in (self.reports, self.good, self.marks):
                    table.pop(server, None)

    # --- the log ---

    def mark(self, server: str, name: str) -> tuple[int, ...] | None:
        self.load()
        with self.lock:
            there = self.marks.get(server, {}).get(name)
            return tuple(there["mark"]) if there else None

    def note(self, server: str, name: str, entries: list[dict[str, Any]], mark: tuple[int, ...], looked: float, wrong_by: float) -> None:
        """What one of its logs says. wrong_by: the seconds that its clock is ahead, or behind when they are negative."""
        with self.lock:
            marks = self.marks.setdefault(server, {})
            first = name not in marks
            there = marks.setdefault(name, {"mark": [], "since": looked})
            grew = False
            known = [entry for entry in self.log if entry["server"] == server]
            # One whose time nobody knows got that of the look that found it.
            what = lambda entry: (entry["log"], entry.get("id", ""), entry["text"], None if entry.get("doubt") in {"none", "seen"} else entry.get("told", entry["time"]))
            seen = set(map(what, known))
            for entry in entries:
                if entry["time"] is not None and entry["time"] > looked + DAY:
                    entry.update(time=None, doubt="none")
                elif entry["time"] is not None and wrong_by < -DAY and there["since"] <= entry["time"] - wrong_by <= looked + 60:
                    # Written since the first look, by a clock that is months or years behind. As told it would be in no report, or go at once with what is too old.
                    entry.update(told=entry["time"], time=entry["time"] - wrong_by)
                if what(entry) in seen or self._twin(entry, known):
                    continue
                seen.add(what(entry))
                if entry["time"] is None and not first:
                    entry["time"] = looked  # Nobody knows when it was, but it came after the last look.
                    entry["doubt"] = "seen"
                elif wrong_by and not entry["doubt"]:
                    entry["doubt"] = "clock"
                row = {"server": server, **{key: value for key, value in entry.items() if value not in ("", False)}, "time": entry["time"], "seen": looked}
                self.log.append(row)
                known.append(row)
                grew = True
            if list(mark) != there["mark"]:
                there["mark"], self._new = list(mark), True
            if grew:
                self._log_changed = True
                self._shorten(looked)

    @staticmethod
    def _twin(entry: dict[str, Any], known: list[dict[str, Any]]) -> bool:
        return entry["time"] is not None and any(other["log"] != entry["log"] and other["text"] == entry["text"] and other["time"] is not None and abs(other["time"] - entry["time"]) <= SAME_EVENT for other in known)

    def _shorten(self, now: float) -> None:
        """What is old goes, then what was no trouble. One server that writes all day does not push the others out."""
        place = lambda entry: entry["time"] or entry["seen"]
        self.log = sorted((entry for entry in self.log if now - place(entry) < LONGEST_LOG), key=place)
        counts: dict[str, int] = {}
        kept = []
        for entry in reversed(self.log):
            counts[entry["server"]] = counts.get(entry["server"], 0) + 1
            if counts[entry["server"]] <= MOST_OF_ONE:
                kept.append(entry)
        if len(kept) > MOST_ENTRIES:
            kept = sorted(kept, key=lambda entry: (entry["level"] == "info", -place(entry)))[:MOST_ENTRIES]
        self.log = sorted(kept, key=place)

    def entries(self, begin: float = 0.0, end: float = math.inf, server: str = "") -> list[dict[str, Any]]:
        """The entries of this time, the newest first. One without a time stands where it was found."""
        self.load()
        with self.lock:
            found = [entry for entry in self.log if begin <= (entry["time"] or entry["seen"]) <= end and server in {"", entry["server"]}]
        return sorted(found, key=lambda entry: entry["time"] or entry["seen"], reverse=True)

    def since(self) -> dict[str, float]:
        """From when on the log of each server is known."""
        self.load()
        with self.lock:
            return {server: min(there["since"] for there in marks.values()) for server, marks in self.marks.items() if marks}


def with_storage(report: Report, explained: bool, since: dict[str, float], now: float) -> Report:
    """The report with the trouble that a BMC has with its storage, when nobody knows a disk that is the reason: a RAID that already missed one before anybody looked.

    since: when this was first so. The disks are read at another moment than the parts, so for a while it may only be that one of the two is late.
    """
    server, level = report["server"], report.get("storage")
    if not level or explained:
        since.pop(server, None)
        return report
    late = now - since.setdefault(server, now) < STORAGE_LATE
    return {**report, "parts": {**report["parts"], "other": [make_part(STORAGE, level, NO_SUCH_DISK, quiet=late or level != "bad" or None)]}}


def levels(report: Report) -> list[Any]:
    return [report.get("power"), report.get("bios"), [(kind, one["name"], one["level"]) for kind, several in report["parts"].items() for one in several]]


# ---------------------------------------------------------------------------
# All sources together
# ---------------------------------------------------------------------------


WHO = ("vendor", "model", "tag", "serial", "bios", "bmc", "board", "power", "started", "watts")
# Why nothing is known about the parts of a server.
WHY = {
    "first": "관리 보드(BMC)를 처음 읽는 중입니다.",
    "refused": "관리 보드(BMC)가 계정을 받지 않습니다. bmc.conf 파일의 계정과 비밀번호가 맞는지, 그 계정에 웹 로그인 권한이 있는지 확인하세요.",
    "silent": "관리 보드(BMC)가 답하지 않습니다. 주소와 네트워크를 확인하세요.",
    "without": "이 서버의 관리 보드(BMC)는 부품 정보(Redfish)를 알려 주지 않습니다.",
    "none": "관리 보드(BMC) 계정이 없습니다. bmc.conf 파일에 적으면 부품 상태가 보입니다.",
    "virtual": "가상 서버라서 살펴볼 부품이 없습니다.",
}


def quiet(report: Report, zone: tzinfo | None) -> Report:
    """An old word. Which parts there are stays readable, but nobody knows how they are now."""
    why = f"{disks.clock(report['looked'], zone)}부터 새 소식 없음"
    parts = {kind: [{**one, "level": one["level"] if one["level"] == "empty" else "unknown", "why": "" if one["level"] == "empty" else why} for one in several] for kind, several in report["parts"].items()}
    return {**{key: value for key, value in report.items() if key not in {"watts", "power", "started"}}, "parts": parts, "old": True}


def counted(several: Iterable[Part]) -> dict[str, Any]:
    """One cell of the table: how many parts of a kind there are, and how many of them are not well, with the names of the worst first."""
    several = sorted(several, key=lambda one: WORST_FIRST.index(one["level"]))
    # That there is no spare one any more is no second trouble beside the broken one.
    found = {level: sum(1 for one in several if one["level"] == level and not (one.get("spare") and one.get("quiet"))) for level in WORST_FIRST}
    count = sum(1 for one in several if one["level"] != "empty" and not one.get("spare"))
    level = next((level for level in WORST_FIRST if found[level]), "unknown")
    return {"level": level, "count": count, **{level: found[level] for level in ("bad", "warn", "note", "unknown", "empty")}, "names": [one["name"] for one in several if one["level"] in {*TROUBLES, "note"}][:6]}


def troubled(parts: Mapping[str, list[Part]]) -> list[dict[str, Any]]:
    """The parts that somebody has to look at, by their names and with the reason, the broken ones first."""
    return [{"kind": kind, **{key: one.get(key, "") for key in ("name", "level", "why", "said")}, "quiet": bool(one.get("quiet"))} for level in TROUBLES for kind, several in parts.items() for one in several if one["level"] == level and not (one.get("spare") and one.get("quiet"))]


def noted(parts: Mapping[str, list[Part]]) -> list[dict[str, str]]:
    """What is no trouble but not fine either, such as a power supply that nobody ever plugged in. No alarm speaks of it, so whatever counts the fine parts has to name it."""
    return [{"kind": kind, "name": one["name"], "why": one.get("why", "")} for kind, several in parts.items() if kind != "network" for one in several if one["level"] == "note" and not one.get("quiet")]


def unused(parts: Mapping[str, list[Part]]) -> list[str]:
    """The network ports that the board finds odd only because nothing was ever connected to them. Such a port is as good as an empty slot, and a large cluster has hundreds of them."""
    return [one["name"] for one in parts.get("network", ()) if one["level"] == "note"]


def said_about(one: Part, kind: str, entries: list[dict[str, Any]]) -> str:
    """The last bad word of the hardware log that names this part."""
    figure = lambda text: re.sub(r"[\W_]+", "", text).lower()
    names = {figure(one["name"])}
    if kind == "power" and (place := last_number(one["name"])) is not None:
        names |= {f"powersupply{place}", f"psu{place}", f"ps{place}", f"powersupplybay{place}"}
    for entry in entries:
        text = figure(entry["text"])
        if entry["level"] in TROUBLES and any(re.search(rf"{re.escape(name)}(?!\d)", text) for name in names if len(name) > 2):
            return entry["text"]
    return ""


def one_server(others: Mapping[str, Any], report: Report | None, sensors: Report | None, state: str | None, entries: list[dict[str, Any]], disk: Mapping[str, Any] | None, now: float, zone: tzinfo | None) -> dict[str, Any]:
    """Everything about one server. `others` is what the rest of D-aquila knows about it, `state` how the last look at its BMC ended, None without one."""
    fresh = report is not None and now - report["looked"] < Servers.GOOD_FOR
    chosen = report if fresh else sensors if sensors and sensors["parts"] else quiet(report, zone) if report else sensors
    reach = "ok" if fresh else "virtual" if others.get("virtual") else "none" if state is None else "first" if state == "" else state if state in WHY else "silent"
    # How it is now, an old report does not know. Who it is stays the same.
    sources = {key: ((report or {}) if fresh or key not in {"power", "watts", "started"} else {}, others, sensors or {}) for key in WHO}
    who = {key: next((source[key] for source in sources[key] if source.get(key) not in (None, "")), None) for key in WHO}
    if who["vendor"]:
        who["vendor"] = disks.maker(who["vendor"])
    who["tag"] = who["tag"] or who["serial"]  # Linux reads the service tag of a Dell as its serial number.
    parts = {kind: [dict(one) for one in several] for kind, several in ((chosen or {}).get("parts") or {}).items()}
    for kind, several in parts.items():
        for one in several:
            if one["level"] in TROUBLES and entries:
                one.update({"said": text} if (text := said_about(one, kind, entries)) else {})
        several.sort(key=lambda one: WORST_FIRST.index(one["level"]) if one["level"] in {*TROUBLES, "note"} else len(WORST_FIRST))
    kinds = {kind: counted(several) for kind, several in parts.items()}
    if disk:
        kinds["disk"] = dict(disk)
    heat = [one for one in parts.get("temperature", []) if one["level"] != "unknown" or not (chosen or {}).get("old")]
    hottest = max((one for one in heat if "celsius" in one), key=lambda one: one["celsius"], default=None)
    inlet = next((one for one in heat if one.get("inlet") and "celsius" in one), None)
    # "power" can also come from what the rest of D-aquila thinks. This is only what the board says, and when.
    board = max((one for one in (report if fresh else None, sensors) if one and one.get("power")), key=lambda one: one["looked"], default=None)
    return {
        "name": others["name"], "label": others.get("label") or others["name"], "source": (chosen or {}).get("source", ""), "looked": (chosen or {}).get("looked"), "old": bool((chosen or {}).get("old")), "reach": reach, "why": WHY.get(reach, ""),
        **{key: "" if value is None and key not in {"started", "watts"} else value for key, value in who.items()},
        "level": next((level for level in WORST_FIRST if any(cell["level"] == level for cell in kinds.values())), "unknown"), **{level: sum(cell[level] for cell in kinds.values()) for level in ("bad", "warn", "note")},
        "hottest": {"name": hottest["name"], "celsius": hottest["celsius"]} if hottest else None, "inlet": inlet["celsius"] if inlet else None, "board_power": {key: board[key] for key in ("power", "looked")} if board else None,
        "kinds": kinds, "troubles": troubled(parts), "parts": parts, "firmware": (report or {}).get("firmware") or [], "clock": (report or {}).get("clock") if fresh else None, "entries": (chosen or {}).get("entries"),
    }


def in_short(server: Mapping[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in server.items() if key not in {"parts", "firmware", "clock", "entries"}}


def in_store(server: Mapping[str, Any]) -> dict[str, Any]:
    """For the search and the comparison: the versions, and every part with a number of its own."""
    numbered = [
        {"kind": kind, **{key: one.get(key, "") for key in ("name", "model", "maker", "serial", "firmware")}} for kind, several in server["parts"].items() for one in several if one.get("serial")
    ]
    return {"firmware": server["firmware"], "numbered": numbered}


# The part of D-aquila that makes the report asks these four.
BOOK = Book()


def events(begin: float, end: float) -> list[dict[str, Any]]:
    """What the hardware logs say about this time. An entry whose time nobody knows is not told."""
    return [{"time": entry["time"], **{key: entry[key] for key in ("server", "level", "part", "text")}} for entry in reversed(BOOK.entries(begin, end)) if entry["time"] is not None]


def health() -> list[dict[str, Any]]:
    """The parts that are not well now. Disks are not among them, disks.py tells those, and neither is what only follows from a broken one."""
    return [
        {"server": server["name"], "part": IN_REPORT.get(kind, kind), "name": one["name"], "level": one["level"], "why": " · ".join(filter(None, (one["why"], one.get("said"))))}
        for level in TROUBLES for server in BOOK.servers for kind, several in server["parts"].items() for one in several if one["level"] == level and not one.get("quiet")
    ]


def never_fine() -> list[dict[str, Any]]:
    """The same for what is no trouble but has to be known, see noted()."""
    return [{"server": server["name"], "part": IN_REPORT.get(one["kind"], one["kind"]), "name": one["name"], "level": "note", "why": one["why"]} for server in BOOK.servers for one in noted(server["parts"])]


def inventory() -> list[dict[str, Any]]:
    return [{"server": server["name"], **{key: server[key] for key in ("vendor", "model", "tag", "bios", "bmc")}, "firmware": server["firmware"]} for server in BOOK.servers]
