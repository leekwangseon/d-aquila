"""What the servers look like and where they stand, for the rack view.

A server tells its maker and model, but not how high it is or in which rack it stands. The height comes
from the model name, and is guessed from the GPUs when the model is unknown. The place comes from what an
administrator arranged, then from names such as "r03u12", then from the leaf switches of Slurm. All other
servers are lined up in the order of their names. Every guess is marked as one.
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from collections import Counter
from pathlib import Path
from typing import Any, Iterable


RACK_UNITS = 42
MOST_UNITS = 60
MOST_RACKS = 500
LONGEST_LABEL = 40
DMI_FOLDER = Path("/sys/class/dmi/id")
# Makers of mainboards leave such texts where the name of the server should be.
EMPTY_NAMES = re.compile(r"^(to be filled.*|default string|system (product name|manufacturer|version|serial number)|0?123456789|not (specified|applicable|available)|none|n/?a|unknown|empty|o\.?e\.?m\.?|x+|0+|\.+|-+)?$", re.I)
VIRTUAL = re.compile(r"\b(kvm|qemu|vmware|virtualbox|virtual machine|virtual platform|hvm domu|openstack|google compute engine|bochs|xen|standard pc|amazon ec2|parallels)\b", re.I)

# (part of "maker model", height). The first match counts.
HEIGHTS: list[tuple[re.Pattern[str], int]] = [
    (re.compile(pattern, re.I), units)
    for pattern, units in (
        # Dell
        (r"poweredge xe9(680|685)l", 4),
        (r"poweredge xe9680", 6),
        (r"poweredge xe(8545|8640|7740|7745)", 4),
        (r"poweredge (xe9640|xe2420)", 2),
        (r"poweredge xe7100", 5),
        (r"poweredge (r940xa|r9[1236]0)", 4),
        (r"poweredge r940", 3),
        (r"poweredge c[46]\d{3}", 1),
        (r"poweredge r[578]\d{2,3}", 2),
        (r"poweredge r[2346]\d{2,3}", 1),
        # HPE
        (r"proliant dl(32[05]|36[05])", 1),
        (r"proliant dl(34[05]|38[05]a?|560)", 2),
        (r"proliant dl580", 4),
        (r"proliant xl(170|190|220|225|230)", 1),
        (r"proliant xl675d", 6),
        (r"cray xd670", 5),
        # Lenovo
        (r"thinksystem s(r63\d|r64\d|d530|d630|d650)", 1),
        (r"thinksystem sr(65\d|66\d|670(?! v2)|850)", 2),
        (r"thinksystem sr67[05]", 3),
        (r"thinksystem sr(860|950)", 4),
        (r"thinksystem sr68[05]a", 8),
        # NVIDIA
        (r"dgx[ -]?a100", 6),
        (r"dgx[ -]?h[12]00", 8),
        (r"dgx[ -]?(b200|2\b)", 10),
        (r"dgx[ -]?1\b", 3),
        # ASUS
        (r"\brs[357]00", 1),
        (r"\brs[57]20", 2),
        (r"\besc4000", 2),
        (r"\besc8000", 4),
        (r"\besc n8", 7),
        # Fujitsu, Cisco, Inspur
        (r"primergy rx25[23]0", 1),
        (r"primergy rx25[45]0", 2),
        (r"ucsc-c220", 1),
        (r"ucsc-c240", 2),
        (r"nf5180", 1),
        (r"nf5280", 2),
        (r"nf5488", 4),
        (r"nf5688", 6),
    )
]


def clean(text: Any) -> str:
    text = " ".join(str(text or "").split())
    return "" if EMPTY_NAMES.match(text) else text[:80]


def supermicro_units(model: str) -> int | None:
    """The first digits of the model say it: SYS-420GP is 4U, SYS-620P is 2U, SYS-6029P is 2U."""
    match = re.search(r"(?:SYS-|AS -?|SSG-|ASG-|ARS-)(\d{3,4})([A-Z]*)", model, re.I)
    if not match:
        return None
    digits, kind = match.groups()
    first = int(digits[0])
    if kind.upper().startswith("G") and first in {1, 2, 4, 5, 8}:
        return first
    if kind.upper().startswith("BT"):
        return 1  # Four of these share two units.
    if first in {1, 2, 4, 8}:
        return first
    if first in {5, 6}:
        height = int(digits[2] if len(digits) == 4 and digits[1] == "0" else digits[1])
        return height if height in {1, 2, 4} else None
    return None


def known_units(vendor: str, model: str) -> int | None:
    text = f"{vendor} {model}"
    for pattern, units in HEIGHTS:
        if pattern.search(text):
            return units
    if re.search(r"super ?micro", vendor, re.I):
        return supermicro_units(model)
    if "giga" in vendor.lower():
        match = re.match(r"(R1|R2|G[24589]|S4)\d{2}-", model, re.I)
        return int(match.group(1)[1]) if match else None
    return None


def guess_units(gpu_total: int, gpu_model: str) -> int:
    if gpu_total >= 8:
        # Eight of these come on one large board, except for the versions that are plain cards.
        if re.search(r"\b[hb][123]00\b", gpu_model, re.I) and not re.search(r"nvl|pcie", gpu_model, re.I):
            return 8
        return 4
    return 4 if gpu_total > 4 else 2


def height_of(vendor: str, model: str, gpu_total: int = 0, gpu_model: str = "") -> tuple[int, str]:
    """The height, and whether it comes from the "model" or is a "guess"."""
    if is_virtual(vendor, model):
        return 1, "guess"
    units = known_units(vendor, model)
    return (units, "model") if units else (guess_units(gpu_total, gpu_model), "guess")


def is_virtual(vendor: str, model: str) -> bool:
    return bool(VIRTUAL.search(f"{vendor} {model}"))


def own_model(folder: Path = DMI_FOLDER) -> dict[str, str]:
    """Maker and model of the server D-aquila runs on."""
    def read(name: str) -> str:
        try:
            return clean((folder / name).read_text(encoding="utf-8", errors="replace"))
        except OSError:
            return ""

    return {"vendor": read("sys_vendor") or read("board_vendor"), "model": read("product_name") or read("board_name")}


def own_serial(folder: Path = DMI_FOLDER) -> str:
    try:
        return clean((folder / "product_serial").read_text(encoding="utf-8", errors="replace"))
    except OSError:
        return ""


def own_bios(folder: Path = DMI_FOLDER) -> str:
    try:
        return clean((folder / "bios_version").read_text(encoding="utf-8", errors="replace"))
    except OSError:
        return ""


def own_disks(folder: Path = Path("/sys/block")) -> int | None:
    try:
        return count_disks(entry.name for entry in folder.iterdir()) or None
    except OSError:
        return None


def own_windows_model() -> dict[str, str]:
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\BIOS") as key:
            return {"vendor": clean(winreg.QueryValueEx(key, "SystemManufacturer")[0]), "model": clean(winreg.QueryValueEx(key, "SystemProductName")[0])}
    except (ImportError, OSError):
        return {"vendor": "", "model": ""}


def labels_model(labels: dict[str, Any]) -> dict[str, str]:
    """The same from node_dmi_info of node_exporter."""
    return {
        "vendor": clean(labels.get("system_vendor")) or clean(labels.get("board_vendor")),
        "model": clean(labels.get("product_name")) or clean(labels.get("board_name")),
    }


# Volumes, loops and optical drives are not disks that sit in the server.
REAL_DISK = re.compile(r"^(sd[a-z]+|nvme\d+n1|vd[a-z]+|hd[a-z]+|xvd[a-z]+)$")


def count_disks(devices: Iterable[str]) -> int:
    return len({device for device in devices if REAL_DISK.match(device)})


# --- names -------------------------------------------------------------------


def natural(text: str) -> list[Any]:
    return [(0, int(part), "") if part.isdigit() else (1, 0, part.lower()) for part in re.split(r"(\d+)", text) if part]


def expand_hosts(text: str, limit: int = 20000) -> list[str]:
    """gpu[01-03,07],login1 -> gpu01 gpu02 gpu03 gpu07 login1"""
    names: list[str] = []
    for part in re.findall(r"(?:[^,\[]|\[[^\]]*\])+", text or ""):
        spread = [""]
        for plain, inside in re.findall(r"([^\[]+)|\[([^\]]*)\]", part.strip()):
            if plain:
                spread = [name + plain for name in spread]
                continue
            choices: list[str] = []
            for piece in inside.split(","):
                first, _, final = piece.partition("-")
                if final and first.isdigit() and final.isdigit():
                    if int(final) - int(first) > limit:
                        return []
                    choices += [str(number).zfill(len(first)) for number in range(int(first), int(final) + 1)]
                else:
                    choices.append(piece)
            if len(spread) * len(choices) > limit:
                return []
            spread = [name + choice for name in spread for choice in choices]
        names += [name for name in spread if name]
    return names[:limit]


RACK_IN_NAME = [
    re.compile(r"(?:^|[-_.])(?:rack|rk)[-_]?([a-z]?\d{1,3})(?=$|[-_.a-z])", re.I),
    re.compile(r"^r(\d{1,2})[-_]?(?:i\d+)?(?:n|c|s|u|node|gpu|cpu|g)\d+", re.I),
    re.compile(r"(?<=[a-z0-9])[-_]r(\d{1,2})(?=$|[-_]|u\d)", re.I),
    re.compile(r"^([a-z]\d{1,2})[-_]?(?=u\d{1,2}(?:$|[-_n]))", re.I),
]
UNIT_IN_NAME = re.compile(r"(?:\d|[-_])u(\d{1,2})(?=$|[-_n])", re.I)


def rack_of_name(name: str) -> tuple[str, int | None] | None:
    """The rack, and the unit where it is part of the name too: "r03u12" stands in rack 03 at unit 12."""
    short = name.split(".")[0]
    for pattern in RACK_IN_NAME:
        match = pattern.search(short)
        if match:
            unit = UNIT_IN_NAME.search(short)
            return match.group(1).upper(), int(unit.group(1)) if unit and 0 < int(unit.group(1)) <= MOST_UNITS else None
    return None


def leaf_switches(topology: str) -> dict[str, str]:
    """Which node hangs on which switch, from "scontrol show topology"."""
    found: dict[str, str] = {}
    for line in topology.splitlines():
        values = dict(re.findall(r"(\w+)=(\S+)", line))
        name = values.get("SwitchName") or values.get("BlockName")
        if not name or values.get("Level", "0") != "0":
            continue
        for node in expand_hosts(values.get("Nodes", "")):
            found.setdefault(node, name)
    return found


# --- places --------------------------------------------------------------------


def clean_racks(rows: Iterable[Any]) -> list[dict[str, Any]]:
    racks: list[dict[str, Any]] = []
    for row in rows or []:
        if not isinstance(row, dict) or not str(row.get("id") or "").strip():
            continue
        name = str(row["id"]).strip()[:80]
        if any(rack["id"] == name for rack in racks) or len(racks) >= MOST_RACKS:
            continue
        rack = {
            "id": name,
            "name": " ".join(str(row.get("name") or name).split())[:60],
            "units": whole(row.get("units"), RACK_UNITS, 1, MOST_UNITS),
            "watts_max": whole(row.get("pdu_watts"), 0, 0, 1_000_000),
        }
        racks.append(rack)
    return racks


def whole(value: Any, otherwise: int, low: int, high: int) -> int:
    try:
        return min(max(int(float(value)), low), high)
    except (TypeError, ValueError, OverflowError):
        return otherwise


def clean_pins(rows: Iterable[Any], racks: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Places that somebody chose. Older versions kept the number of the rack instead of its id."""
    pins: dict[str, dict[str, Any]] = {}
    for row in rows or []:
        if not isinstance(row, dict) or not row.get("name"):
            continue
        start = row.get("start_u", row.get("startU"))
        if start is None:
            continue
        rack = row.get("rack")
        if rack is None:
            index = whole(row.get("rackIndex", row.get("rack_index")), 0, 0, MOST_RACKS)
            rack = racks[index]["id"] if index < len(racks) else f"auto-{index + 1}"
        pins[str(row["name"])] = {"rack": str(rack), "start_u": whole(start, 1, 1, MOST_UNITS), "units": whole(row.get("units"), 0, 0, MOST_UNITS)}
    return pins


class Room:
    """The racks, and which of their units are taken."""

    def __init__(self, racks: Iterable[dict[str, Any]]) -> None:
        self.racks: dict[str, dict[str, Any]] = {}
        self.taken: dict[str, dict[int, str]] = {}
        for rack in racks:
            self.add(rack["id"], rack["name"], rack["units"], rack.get("from", "saved"), rack.get("watts_max", 0))

    def add(self, key: str, name: str, units: int, source: str, watts_max: int = 0) -> None:
        if key not in self.racks:
            self.racks[key] = {"id": key, "name": name, "units": units, "from": source, "watts_max": watts_max}
            self.taken[key] = {}

    def one_more(self, units: int) -> str:
        names, number = {rack["name"] for rack in self.racks.values()}, 1
        while f"auto-{number}" in self.racks or f"랙 {number}" in names:
            number += 1
        self.add(f"auto-{number}", f"랙 {number}", units, "auto")
        return f"auto-{number}"

    def fits(self, rack: str, start: int, units: int) -> bool:
        if rack not in self.racks or start < 1 or start + units - 1 > self.racks[rack]["units"]:
            return False
        return not any(unit in self.taken[rack] for unit in range(start, start + units))

    def put(self, name: str, rack: str, start: int, units: int) -> None:
        for unit in range(start, start + units):
            self.taken[rack][unit] = name

    def free(self, rack: str, units: int, near: int = 1) -> int | None:
        spots = [start for start in range(1, self.racks[rack]["units"] - units + 2) if self.fits(rack, start, units)]
        return min(spots, key=lambda start: (abs(start - near), start)) if spots else None

    def copy_empty(self) -> "Room":
        return Room(self.racks.values())


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-") or "x"


def line_up(servers: list[dict[str, Any]], racks: list[dict[str, Any]]) -> tuple[Room, dict[str, tuple[str, int]]]:
    """Where every server stands as long as nobody moves it."""
    room = Room(racks)
    places: dict[str, tuple[str, int]] = {}
    rest = []
    for server in servers:
        group = server.get("group")
        if not group:
            rest.append(server)
            continue
        units = server["units"]
        base = f"{group['from']}-{slug(group['name'])}"
        for turn in range(1, MOST_RACKS):
            key = base if turn == 1 else f"{base}-{turn}"
            label = f"랙 {group['name']}" if group["from"] == "name" else group["name"]
            room.add(key, label if turn == 1 else f"{label} ({turn})", max(RACK_UNITS, units), group["from"])
            seat = server.get("seat")
            start = seat if turn == 1 and seat and room.fits(key, seat, units) else room.free(key, units)
            if start:
                room.put(server["name"], key, start, units)
                places[server["name"]] = (key, start)
                break

    # The others fill the remaining racks from the bottom, without going back to a gap, so the names stay in order.
    line = [key for key in room.racks if not room.taken[key]]
    at, next_unit = 0, 1
    for server in rest:
        units = server["units"]
        while True:
            if at >= len(line):
                line.append(room.one_more(max(RACK_UNITS, units)))
            if next_unit + units - 1 <= room.racks[line[at]]["units"]:
                break
            at, next_unit = at + 1, 1
        room.put(server["name"], line[at], next_unit, units)
        places[server["name"]] = (line[at], next_unit)
        next_unit += units
    return room, places


# A box with disks that is no part of a server: a shelf at one or two servers, or an array with controllers of its own. See disks.py.
BOX = "box"
NO_SERVER = {
    "kind": BOX, "state": "", "storage": None, "reason": "", "partitions": "", "virtual": False, "cpu_total": 0, "cpu_alloc": 0, "cpu_usage_percent": None,
    "memory_usage_percent": None, "mem_total_mb": 0, "gpu_total": 0, "gpu_alloc": 0, "gpu_model": "", "gpus": [], "watts": None, "watts_from": "", "boot_time": "",
    "serial": "", "versions": {}, "seat": None, "disks_hidden": [], "inside": None,
}


def name_boxes(boxes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The boxes with what each is called as long as nobody gave it a name: "gpu01" for the bays of that server, "oss01 ME484" for a shelf at it."""
    called = []
    for box in boxes:
        host, model = box["host"], re.sub(r"^PowerVault\s+", "", box["model"], flags=re.I)
        fronts = [other for other in boxes if other["inside"] and other["host"] == host]
        if box["inside"] and box is max(fronts, key=lambda other: len(other["slots"])):
            called.append(host)
        else:
            called.append(box["name"] if not host else f"{host} {model if not box['inside'] and model else box['name'] or model or 'JBOD'}")
    rows = []
    for place, box in enumerate(boxes):
        name = called[place] or box["id"]
        same = [other for other, its in enumerate(called) if its == called[place]]
        rows.append({**box, "called": f"{name} ({same.index(place) + 1})" if len(same) > 1 else name})
    return rows


# A switch, a UPS or another device that is asked over the network, in the form of a server as well. See gear.py.
GEAR = "gear"
UNITS_IN_MODEL = re.compile(r"(?<!\d)(\d{1,2}) ?U(?![a-z0-9])", re.I)  # "SRT 10000 RM 6U", "SMT1500RMI2U", "5PX 3000i RT2U"
SOCKETS_OF_ONE_UNIT = 72


def device_units(model: str, usual: int, sockets: int = 0, stacked: int = 1) -> tuple[int, str]:
    """How high a device is. usual: what most of its kind have. stacked: how many switches work as one."""
    said = UNITS_IN_MODEL.search(model)
    if said and 0 < int(said.group(1)) <= 20:
        return int(said.group(1)), "model"
    if stacked > 1:
        return min(stacked, 20), "model"
    units = max(usual, min(-(-sockets // SOCKETS_OF_ONE_UNIT), 20))
    return units, "model" if units == 1 else "guess"


RACK_WORD = re.compile(r"^(?:랙|rack)[\s_-]*", re.I)


def rack_number(name: str) -> str:
    """"랙 01", "Rack 1" and "01" are the same rack."""
    return RACK_WORD.sub("", name.strip()).lstrip("0").lower()


def hang(devices: Iterable[dict[str, Any]], room: Room, where: dict[str, str]) -> dict[str, tuple[str, int]]:
    """Devices take what the servers leave free, so that a new one moves no server. A switch goes as high as it can, in the rack where most of its servers
    stand, and what gives power as low as it can. where: the rack of every server, by all names that it has."""
    places = {}
    for device in devices:
        units, group, top = device["units"], device.get("group"), device.get("high", True)
        said = next((key for key, rack in room.racks.items() if group and rack_number(rack["name"]) == rack_number(group["name"])), None)
        near = Counter(where[name] for name in device.get("near", ()) if name in where)
        for key in dict.fromkeys([*filter(None, [said]), *(key for key, _count in near.most_common()), *room.racks]):
            seat = device.get("seat") if key == said else None
            start = seat if seat and room.fits(key, seat, units) else room.free(key, units, room.racks[key]["units"] if top else 1)
            if start:
                break
        else:
            key = room.one_more(max(RACK_UNITS, units))
            start = room.racks[key]["units"] - units + 1 if top else 1
        room.put(device["name"], key, start, units)
        places[device["name"]] = key, start
    return places


def has_disk(bay: dict[str, Any]) -> bool:
    """Of a server that is silent nobody knows which bays are empty. Only one with a model or a number surely has a disk."""
    return bool(bay.get("model") or bay.get("serial")) if bay["state"] == "unknown" else bay["state"] != "empty"


def shelf(box: dict[str, Any], group: dict[str, Any] | None) -> dict[str, Any]:
    """A box in the form of a server, so that it gets a place in the racks like one: at first next to the server whose disks it holds."""
    heard = any(bay["state"] not in {"unknown", "empty"} for bay in box["slots"])
    return {
        **NO_SERVER, **{key: box[key] for key in ("host", "called", "vendor", "model", "units", "units_from")},
        "name": box["id"], "group": group, "condition": "linked" if heard else "unknown", "disks": sum(map(has_disk, box["slots"])), "boxes": [box],
    }


def beside(server: dict[str, Any]) -> tuple[list[Any], list[Any]]:
    """The order in which the racks are filled: by name, and every shelf right after its server."""
    return (natural(server["host"]), natural(server["name"])) if server.get("host") else (natural(server["name"]), [])


def arrange(servers: list[dict[str, Any]], saved_racks: Iterable[Any] = (), saved_devices: Iterable[Any] = ()) -> list[dict[str, Any]]:
    """Give every server its place and return the racks.

    A server that somebody moved leaves a gap behind. The others stay where they were, so that moving one
    of them does not shift the rest. Switches and other devices come last.
    """
    servers.sort(key=beside)
    devices = [dict(server) for server in servers if server.get("kind") == GEAR]
    racks = clean_racks(saved_racks)
    pins = clean_pins(saved_devices, racks)
    room, places = line_up([server for server in servers if server.get("kind") != GEAR], racks)
    final = room.copy_empty()
    waiting = []
    for server in servers:
        if server["name"] in places:
            rack, start = places[server["name"]]
            server["auto"] = {"rack": rack, "start_u": start, "units": server["units"], "units_from": server["units_from"]}
        pin = pins.get(server["name"])
        units = (pin or {}).get("units") or server["units"]
        if pin and re.fullmatch(r"auto-\d{1,3}", pin["rack"]):
            final.add(pin["rack"], f"랙 {pin['rack'][5:]}", RACK_UNITS, "auto")
            # Most racks have 42 units. A place above that shows that this one has more.
            rack = final.racks[pin["rack"]]
            top = pin["start_u"] + units - 1
            if rack["from"] == "auto" and top <= MOST_UNITS:
                rack["units"] = max(rack["units"], top)
        if pin and final.fits(pin["rack"], pin["start_u"], units):
            final.put(server["name"], pin["rack"], pin["start_u"], units)
            if units != server["units"]:
                server.update(units=units, units_from="saved")
            server.update(rack=pin["rack"], start_u=pin["start_u"], pinned=True)
        else:
            waiting.append(server)
    moved = []
    for server in waiting:
        if server["name"] not in places:
            continue
        rack, start = places[server["name"]]
        if final.fits(rack, start, server["units"]):
            final.put(server["name"], rack, start, server["units"])
            server.update(rack=rack, start_u=start, pinned=False)
        else:
            moved.append(server)
    for server in moved:
        rack, start = places[server["name"]]
        units = server["units"]
        for key in [rack, *[key for key in final.racks if key != rack]]:
            spot = final.free(key, units, start if key == rack else 1)
            if spot:
                break
        else:
            key, spot = final.one_more(max(RACK_UNITS, units)), 1
        final.put(server["name"], key, spot, units)
        server.update(rack=key, start_u=spot, pinned=False)
    if devices:
        hang_all(devices, servers, final)
    order = {"saved": 0, "name": 1, "switch": 1, "auto": 2}
    rows = [rack for key, rack in final.racks.items() if final.taken[key] or rack["from"] == "saved"]
    saved = {rack["id"]: index for index, rack in enumerate(racks)}
    return sorted(rows, key=lambda rack: (order[rack["from"]], saved.get(rack["id"], 0), natural(rack["name"])))


def hang_all(devices: list[dict[str, Any]], servers: list[dict[str, Any]], final: Room) -> None:
    """The places of the devices, now that every server has its own. devices: how they were before somebody moved them."""
    alone, where = final.copy_empty(), {}
    for server in servers:
        if server.get("kind") != GEAR:
            alone.put(server["name"], server["rack"], server["start_u"], server["units"])
            where.update(dict.fromkeys((server["name"], *server.get("known_as", ())), server["rack"]))
    free, own = hang(devices, alone, where), {device["name"]: device for device in devices}
    for server in servers:
        if server["name"] not in own:
            continue
        (rack, start), device = free[server["name"]], own[server["name"]]
        server["auto"] = {"rack": rack, "start_u": start, "units": device["units"], "units_from": device["units_from"]}
        if "rack" not in server:  # Nobody moved this one.
            if final.fits(rack, start, server["units"]):
                final.put(server["name"], rack, start, server["units"])
            else:
                rack, start = hang([device], final, where)[server["name"]]
            server.update(rack=rack, start_u=start, pinned=False)


def clean_labels(labels: Any) -> dict[str, str]:
    """Names that somebody gave to servers for this picture. In Slurm they keep their own."""
    rows = {}
    for name, label in labels.items() if isinstance(labels, dict) else ():
        # Without marks that nobody sees, such as those that turn the direction of the text.
        text = " ".join("".join(" " if unicodedata.category(letter) in {"Cc", "Cf", "Zl", "Zp"} else letter for letter in str(label or "")).split())
        text = text[:LONGEST_LABEL].strip()
        if text and text != name:
            rows[str(name)] = text
    return rows


def spoken(name: str) -> str:
    """A switch or a UPS is "gear:leaf01" in the lists, and leaf01 for everybody who reads about it."""
    return name.removeprefix(f"{GEAR}:")


def check_labels(labels: dict[str, str], names: Iterable[str]) -> dict[str, str]:
    """Two servers with the same name would be mixed up sooner or later."""
    rows = clean_labels(labels)
    owners = {spoken(name).lower(): name for name in names}
    for name, label in rows.items():
        other = owners.setdefault(label.lower(), name)
        if other != name:
            raise ValueError(f"{label}: 이미 다른 장비({spoken(other)})가 쓰는 이름입니다.")
    return rows


def version_of(*saved: Any) -> str:
    text = json.dumps([part or None for part in saved], sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def exact(value: Any) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and 0 < value <= MOST_UNITS else 0


def check_layout(racks: list[dict[str, Any]], devices: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """What the edit mode sends, ready to be saved. Raises ValueError with the reason for the person."""
    kept = clean_racks(racks)
    if len(kept) != len(racks):
        raise ValueError("랙 목록이 올바르지 않습니다. 화면을 새로 고친 뒤 다시 시도하세요.")
    sizes = {rack["id"]: rack for rack in kept}
    taken: dict[tuple[str, int], str] = {}
    rows = []
    for device in devices:
        name, rack = str(device.get("name") or "").strip(), str(device.get("rack") or "")
        start, units = exact(device.get("start_u")), exact(device.get("units"))
        if not name or not rack or not start or not units:
            raise ValueError("서버 위치가 올바르지 않습니다. 화면을 새로 고친 뒤 다시 시도하세요.")
        if start + units - 1 > (sizes[rack]["units"] if rack in sizes else MOST_UNITS):
            raise ValueError(f"{spoken(name)}: 랙 높이를 벗어납니다.")
        for unit in range(start, start + units):
            other = taken.setdefault((rack, unit), name)
            if other != name:
                raise ValueError(f"자리가 겹칩니다: {spoken(name)}, {spoken(other)}.")
        rows.append({"name": name, "rack": rack, "start_u": start, "units": units})
    return kept, rows
