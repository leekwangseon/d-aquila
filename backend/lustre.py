"""The servers behind a Lustre file system.

Slurm does not know them, and yet every job waits when one of them does not answer. The Lustre client of this server knows
who they are, whether they answer and how full their disks are, so nothing has to be installed on them for this.
Nothing here runs a command or reads a file; d_aquila.py does that and passes on what came back.

A file system has disks for names (MDT) and for data (OST). The servers that hold them are called MDS and OSS, and the one
that tells every client where they are is the MGS. An address looks like "10.1.0.11@tcp".
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping
from pathlib import PurePosixPath
from typing import Any


# Who holds what, and does it answer? The client has this in its memory.
WHO = ["lctl", "get_param", "mgc.*.import", "mdc.*.import", "osc.*.import", "mdc.*.active", "osc.*.active", "mdc.*.mds_conn_uuid", "osc.*.ost_conn_uuid"]
# How full is it? For this the client asks the servers. That also wakes a connection that rests, which shows whether they are still there.
SIZES = ["lctl", "get_param", *(f"{kind}.*.{name}" for kind in ("llite", "mdc", "osc") for name in ("kbytestotal", "kbytesfree", "kbytesavail")),
         *(f"{kind}.*.{name}" for kind in ("llite", "mdc") for name in ("filestotal", "filesfree"))]

PARAMETER = re.compile(r"(mgc|mdc|osc|llite)\.(.+)\.(\w+)=(.*)")
DEVICE = re.compile(r"(.+)-((?:MDT|OST)[0-9a-fA-F]{4})-(?:mdc|osc)-[0-9a-fA-F]+")
# A connection that nobody uses rests after a while (IDLE). That is no fault.
ANSWERS = {"FULL", "IDLE"}
COMES_BACK = {"REPLAY", "REPLAY_LOCKS", "REPLAY_WAIT", "RECOVER"}
ROLES = {"MGS": "MGS", "MDT": "MDS", "OST": "OSS"}
WORST_FIRST = ("away", "back", "unknown", "rest", "ok", "off")


def parameters(text: str) -> dict[tuple[str, str, str], str]:
    """(kind, device, name) -> value, from what "lctl get_param" prints. A value can have many lines."""
    found: dict[tuple[str, str, str], str] = {}
    key = None
    for line in text.splitlines():
        start = PARAMETER.fullmatch(line)
        if start:
            key = (start[1], start[2], start[3])
            found[key] = start[4]
        elif key:
            found[key] += "\n" + line
    return found


def connections(text: str) -> list[dict[str, Any]]:
    """What the client is connected to: one row for every disk, and one for every MGS."""
    values = parameters(text)
    rows: dict[tuple[str, str], dict[str, Any]] = {}
    for kind, device in dict.fromkeys(key[:2] for key in values):
        disk = DEVICE.fullmatch(device)
        if kind == "llite" or (kind != "mgc" and not disk):
            continue
        about = values.get((kind, device, "import"), "")  # Only root can read it, and not with every kernel.
        said = {name: re.search(pattern, about) for name, pattern in (
            ("state", r"\bstate: (\w+)"), ("now", r'current_connection: "?([^"\s<]+)'), ("all", r"failover_nids: \[([^\]]*)\]"), ("version", r"target_version: ([\d.]+)"),
        )}
        partners = re.findall(r'[^",\s]+', said["all"][1]) if said["all"] else []
        now = said["now"][1] if said["now"] else values.get((kind, device, f"{'mds' if kind == 'mdc' else 'ost'}_conn_uuid"), "").strip()
        now = now or (device.removeprefix("MGC") if kind == "mgc" else partners[0] if partners else "?")
        if values.get((kind, device, "active"), "1").strip() == "0":
            state = "off"
        elif said["state"]:
            state = "ok" if said["state"][1] in ANSWERS else "back" if said["state"][1] in COMES_BACK else "away"
        else:
            state = "unknown"
        key = (disk[1], disk[2]) if disk else (now, "MGS")
        row = {
            "filesystem": disk[1] if disk else "", "disk": key[1], "state": state, "address": now,
            "partners": partners, "version": said["version"][1] if said["version"] else "",
        }
        # A file system that is connected in two places has every disk twice.
        if key not in rows or WORST_FIRST.index(state) < WORST_FIRST.index(rows[key]["state"]):
            rows[key] = row
    return sorted(rows.values(), key=lambda row: (row["filesystem"], row["disk"]))


def sizes(text: str) -> dict[str, dict[str, Any]]:
    """How full the file systems ("scratch") and their disks ("scratch-OST0000") are, the way df counts it."""
    numbers: dict[str, dict[str, int]] = {}
    for (kind, device, name), value in parameters(text).items():
        disk = DEVICE.fullmatch(device)
        place = re.sub(r"-[0-9a-fA-F]+$", "", device) if kind == "llite" else f"{disk[1]}-{disk[2]}" if disk else ""
        if place and value.strip().isdigit():
            numbers.setdefault(place, {})[name] = int(value)
    found = {}
    for place, number in numbers.items():
        total, free, usable = (number.get(f"kbytes{name}", 0) * 1024 for name in ("total", "free", "avail"))
        used = max(total - free, 0)
        if total:
            found[place] = {"total_bytes": total, "used_bytes": used, "free_bytes": usable, "usage_percent": round(100 * used / (used + usable), 2) if used + usable else 100.0}
            files = number.get("filestotal", 0)
            if files:
                found[place] |= {"files_total": files, "files_percent": round(100 * (files - number.get("filesfree", 0)) / files, 2)}
    return found


def folders(mounts: str) -> tuple[dict[str, str], set[str]]:
    """File system -> the folder where it is connected, and the folders that autofs connects when somebody needs them. From /proc/mounts."""
    found: dict[str, str] = {}
    waiting = set()
    for line in mounts.splitlines():
        device, folder, kind = (line.split(" ") + ["", "", ""])[:3]
        folder = re.sub(r"\\([0-7]{3})", lambda code: chr(int(code[1], 8)), folder)
        if kind == "autofs":
            waiting.add(folder)
        elif kind == "lustre" and ":/" in device:
            found.setdefault(device.rsplit(":/", 1)[1].split("/")[0], folder)
    return found, waiting


def address_of(nid: str) -> str:
    """The address in "10.1.0.11@tcp". A server that holds a disk itself calls itself "0@lo"."""
    return "" if nid.endswith("@lo") else nid.split("@", 1)[0]


def _state(states: list[str]) -> str:
    """One word for a server whose disks have these states. "part" means that only some of them can be reached."""
    if not states:
        return "spare"
    found = set(states) - {"off"} or {"off"}
    return "part" if "away" in found and len(found) > 1 else next(state for state in WORST_FIRST if state in found)


def picture(rows: list[dict[str, Any]], size: Mapping[str, dict[str, Any]], mounts: str, name_of: Callable[[str], str], before: Mapping[str, Any]) -> dict[str, Any]:
    """The file systems and their servers. What was there `before` and is not connected now is kept, so that it can be missed."""
    where, waiting = folders(mounts)
    known = {item["name"]: item for item in before.get("filesystems", ())}
    filesystems = []
    for name in dict.fromkeys(row["filesystem"] for row in rows if row["filesystem"]):
        disks = []
        for row in rows:
            if row["filesystem"] == name:
                full = size.get(f"{name}-{row['disk']}")
                # Where the state cannot be read, a size tells that somebody answered.
                state = ("ok" if full else "away" if size else "unknown") if row["state"] == "unknown" else row["state"]
                disks.append({"name": row["disk"], "server": name_of(row["address"]), "state": state, **(full or {})})
        filesystems.append({"name": name, "folder": where.get(name) or known.get(name, {}).get("folder", ""), "connected": True, "disks": disks, **size.get(name, {})})
    there = {item["name"] for item in filesystems}
    for name in known.keys() - there:
        folder = where.get(name) or known[name]["folder"]
        # autofs has either the folder itself, or the one above it.
        rests = name not in where and any(str(place) in waiting for place in (PurePosixPath(folder), *PurePosixPath(folder).parents))
        disks = [{**disk, "state": "rest" if rests else "unknown"} for disk in known[name]["disks"]]
        filesystems.append({"name": name, "folder": folder, "connected": name in where, "waiting": rests, "disks": disks})
    resting = {item["name"] for item in filesystems if item.get("waiting")}

    servers: dict[str, dict[str, Any]] = {}

    def server(nid: str, role: str, version: str = "") -> dict[str, Any]:
        name = name_of(nid)
        item = servers.setdefault(name, {"name": name, "address": address_of(nid), "version": "", "roles": set(), "disks": [], "states": []})
        item["roles"].add(role)
        item["version"] = item["version"] or version
        return item

    for row in rows:
        role = ROLES[row["disk"][:3]]
        item = server(row["address"], role, row["version"])
        if row["filesystem"]:
            item["disks"].append(f"{row['filesystem']}-{row['disk']}")
            item["states"] += [disk["state"] for one in filesystems if one["name"] == row["filesystem"] for disk in one["disks"] if disk["name"] == row["disk"]]
        else:
            item["states"].append(row["state"])
        # Two servers can look after the same disks. The other one takes over when this one stops.
        for partner in row["partners"]:
            server(partner, role)
    for old in before.get("servers", ()):
        lost = [disk for disk in old["disks"] if disk.rsplit("-", 1)[0] not in there]
        if lost or not there:
            item = servers.setdefault(old["name"], {"name": old["name"], "address": old["address"], "version": "", "roles": set(), "disks": [], "states": []})
            item["roles"] |= set(old["roles"])
            item["disks"] += lost
            item["states"] = item["states"] or ["rest" if resting and {disk.rsplit("-", 1)[0] for disk in lost} <= resting else "unknown"]
    return {
        "filesystems": sorted(filesystems, key=lambda item: item["name"]),
        "servers": [
            {"name": item["name"], "address": item["address"], "version": item["version"], "roles": [role for role in ("MGS", "MDS", "OSS") if role in item["roles"]], "disks": sorted(item["disks"]), "state": _state(item["states"])}
            for item in sorted(servers.values(), key=lambda item: item["name"])
        ],
    }


def to_remember(seen: Mapping[str, Any]) -> dict[str, Any]:
    """What a picture says about who there is, without the numbers that change all the time."""
    return {
        "filesystems": [{"name": item["name"], "folder": item["folder"], "disks": [{"name": disk["name"], "server": disk["server"]} for disk in item["disks"]]} for item in seen["filesystems"]],
        "servers": [{key: item[key] for key in ("name", "address", "roles", "disks")} for item in seen["servers"]],
    }
