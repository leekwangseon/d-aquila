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
# What a server is called often says what it does: mds01, scratch-oss-2.
CALLED = {role: re.compile(rf"(?<![a-z])({words})(?![a-z])", re.I) for role, words in (("MGS", "mgs|mgt|mds|mdt"), ("MDS", "mds|mdt|mgs|mgt"), ("OSS", "oss|ost"))}
# The board management of a server has an address of its own, and often a name like oss01-bmc. That is not the server.
BOARD = re.compile(r"(?<![a-z])(bmc|ipmi|ilo|i?drac|xcc|imm|cimc)(?![a-z])", re.I)
# Names of fast networks, as they stand behind the name of a server.
NETWORK = re.compile(r"(.+?)(?:[-_]?(?:ib|ipoib|opa|roce|hsn)\d*|[-_](?:lnet|eth\d*|\d+g(?:be)?))", re.I)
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


def without_network(names: Mapping[str, str], lines: Iterable[tuple[str, list[str]]]) -> dict[str, str]:
    """"oss01-ib" is the way to oss01 over one more network, and no second server. Only where /etc/hosts knows the server by its plain name, too."""
    known = {word.split(".")[0].lower() for _, words in lines for word in words}
    plain = {nid: NETWORK.fullmatch(name) for nid, name in names.items()}
    return {nid: plain[nid][1] if plain[nid] and plain[nid][1].lower() in known else name for nid, name in names.items()}


def names_by_number(rows: list[dict[str, Any]], names: Mapping[str, str], lines: Iterable[tuple[str, list[str]]]) -> dict[str, str]:
    """The names of all servers by their NID, also of those that have only an address in `names`. `lines` are those of /etc/hosts.

    Lustre often has a network of its own, and only the addresses of the other one have names. By custom a server has the
    same last number in both: mds01 is 10.1.0.100 for ssh and 10.2.0.100 for Lustre. That alone could be chance. So the
    name also has to say what the server does, and there must be only one like that. Otherwise the address stays.
    """
    lines = list(lines)
    names = without_network(names, lines)
    does: dict[str, set[str]] = {}
    together: dict[str, set[str]] = {}
    for row in rows:
        nids = {row["address"], *row["partners"]}
        for nid in nids:
            does.setdefault(nid, set()).add(ROLES[row["disk"][:3]])
            together.setdefault(nid, set()).update(nids)
    lines = [(address, words) for address, words in lines if not BOARD.search(" ".join(words))]
    found = {}
    for nid, roles in does.items():
        address = address_of(nid)
        if "." not in address or names[nid] != address:
            continue
        number = address[address.rindex("."):]
        fitting = {words[0].split(".")[0] for other, words in lines if other.endswith(number) and all(any(CALLED[role].search(word) for word in words) for role in roles)}
        shortest = min(fitting, key=len, default="")
        # "mds01-ib" is mds01 in one more network, but "oss10" is not oss1.
        if fitting and all(re.match(rf"{re.escape(shortest)}(?![a-z0-9])", name, re.I) for name in fitting):
            found[nid] = shortest
    # Two servers must not become one. The addresses of one server stand together at its disks.
    called = {**names, **found}
    sure = {
        nid: name for nid, name in found.items()
        if all(called[other].lower() != name.lower() or address_of(other) == address_of(nid) for other in called.keys() - together[nid])
    }
    return {**names, **sure}


def still_called(names: Mapping[str, str], before: Mapping[str, Any]) -> dict[str, str]:
    """An address that had a name keeps it until it gets another one. Name servers that are away say the same as those that know no name."""
    was = {server["address"]: server["name"] for server in before.get("servers", ()) if server["address"] and server["name"] != server["address"]}
    given = {name.lower() for nid, name in names.items() if name != address_of(nid)}  # The name may belong to another server by now.
    return {nid: was[name] if name == address_of(nid) and was.get(name, "").lower() not in {"", *given} else name for nid, name in names.items()}


def held_by(row: dict[str, Any], was: str, name_of: Callable[[str], str]) -> dict[str, Any]:
    """While nobody answers for a disk, the client tries all servers that may hold it in turn, and "address" is only the one that it tries right now. So it is still the disk of whoever had it (`was`)."""
    nids = [*row["partners"], row["address"]]
    return {**row, "address": next((nid for nid in nids if was and name_of(nid) == was), nids[0])}


def _state(states: list[str]) -> str:
    """One word for a server whose disks have these states. "part" means that only some of them can be reached."""
    if not states:
        return "spare"
    found = set(states) - {"off"} or {"off"}
    return "part" if "away" in found and len(found) > 1 else next(state for state in WORST_FIRST if state in found)


def picture(rows: list[dict[str, Any]], size: Mapping[str, dict[str, Any]], mounts: str, name_of: Callable[[str], str], before: Mapping[str, Any]) -> dict[str, Any]:
    """The file systems and their servers. What was there `before` and is not connected now is kept, so that it can be missed."""
    where, waiting = folders(mounts)
    # A server that had only an address before may have a name now.
    today = {address_of(nid): name_of(nid) for row in rows for nid in (*row["partners"], row["address"])}
    renamed = {old["name"]: today.get(old["address"], old["name"]) for old in before.get("servers", ())}
    known = {item["name"]: item for item in before.get("filesystems", ())}
    holder = {(item["name"], disk["name"]): renamed.get(disk["server"], disk["server"]) for item in known.values() for disk in item["disks"]}
    managers = [renamed.get(name, name) for name in before.get("mgs", ())]
    seen_rows, rows = rows, []
    for row in seen_rows:
        full = size.get(f"{row['filesystem']}-{row['disk']}")
        # Where the state cannot be read, a size tells that somebody answered.
        if row["filesystem"] and row["state"] == "unknown":
            row = {**row, "state": "ok" if full else "away" if size else "unknown"}
        was = holder.get((row["filesystem"], row["disk"]), "") if row["filesystem"] else next((name for name in managers for nid in row["partners"] if name_of(nid) == name), "")
        rows.append(held_by(row, was, name_of) if row["state"] == "away" and row["partners"] else row)
    filesystems = []
    for name in dict.fromkeys(row["filesystem"] for row in rows if row["filesystem"]):
        disks = []
        for row in rows:
            if row["filesystem"] == name:
                full = size.get(f"{name}-{row['disk']}")
                disks.append({"name": row["disk"], "server": name_of(row["address"]), "state": row["state"], **(full or {})})
        filesystems.append({"name": name, "folder": where.get(name) or known.get(name, {}).get("folder", ""), "connected": True, "disks": disks, **size.get(name, {})})
    there = {item["name"] for item in filesystems}
    for name in known.keys() - there:
        folder = where.get(name) or known[name]["folder"]
        # autofs has either the folder itself, or the one above it.
        rests = name not in where and any(str(place) in waiting for place in (PurePosixPath(folder), *PurePosixPath(folder).parents))
        disks = [{**disk, "server": renamed.get(disk["server"], disk["server"]), "state": "rest" if rests else "unknown"} for disk in known[name]["disks"]]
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
            name = renamed[old["name"]]
            item = servers.setdefault(name, {"name": name, "address": old["address"], "version": "", "roles": set(), "disks": [], "states": []})
            item["roles"] |= set(old["roles"])
            item["disks"] += lost
            item["states"] = item["states"] or ["rest" if resting and {disk.rsplit("-", 1)[0] for disk in lost} <= resting else "unknown"]
    managers = sorted({name_of(row["address"]) for row in rows if not row["filesystem"]} or managers)
    return {
        "filesystems": sorted(filesystems, key=lambda item: item["name"]),
        "servers": [
            {"name": item["name"], "address": item["address"], "version": item["version"], "roles": [role for role in ("MGS", "MDS", "OSS") if role in item["roles"]], "disks": sorted(item["disks"]), "state": _state(item["states"])}
            for item in sorted(servers.values(), key=lambda item: item["name"])
        ],
        **({"mgs": managers} if managers else {}),
    }


def to_remember(seen: Mapping[str, Any]) -> dict[str, Any]:
    """What a picture says about who there is, without the numbers that change all the time."""
    return {
        "filesystems": [{"name": item["name"], "folder": item["folder"], "disks": [{"name": disk["name"], "server": disk["server"]} for disk in item["disks"]]} for item in seen["filesystems"]],
        "servers": [{key: item[key] for key in ("name", "address", "roles", "disks")} for item in seen["servers"]],
        **({"mgs": seen["mgs"]} if seen.get("mgs") else {}),
    }
