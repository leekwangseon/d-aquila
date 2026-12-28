"""How full the disks of all servers are, and which shared storage does not answer.

What D-aquila sees on its own server comes from the list of mounts there, and everything else from what the node_exporters tell Prometheus.
A folder that many servers share is one place, however many of them mount it. Lustre is not in here (see lustre.py). Nothing here asks
anybody; d_aquila.py does that.
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Iterable, Iterator, Mapping
from typing import Any, NamedTuple

from backend import alerts
from backend.hardware import natural


# File systems that hold no data of anybody, or that are always full, and folders that belong to the system or to its containers.
NO_DATA = "tmpfs|devtmpfs|ramfs|rootfs|overlay|squashfs|erofs|iso9660|udf|vfat|msdos|autofs|lustre|nsfs|efivarfs|fuse[.](?:lxcfs|snapfuse|portal|gvfsd-fuse)"
NO_PLACE = "/(?:boot|efi|run|snap|dev|proc|sys|cvmfs)(?:/.*)?|/usr/lib/(?:wsl|modules)/.*|/var/snap/.*|/var/lib/(?:docker|containerd|containers|kubelet|rancher|snapd|lxcfs)/.+"
# The node_exporter leaves these out by itself.
OF_THE_KERNEL = "proc|sysfs|cgroup2?|devpts|mqueue|hugetlbfs|debugfs|tracefs|securityfs|pstore|bpf|configfs|fusectl|binfmt_misc|nfsd|rpc_pipefs|selinuxfs|smackfs"
QUESTION = f'{{__name__=~"node_filesystem_(?:size_bytes|free_bytes|avail_bytes|files|files_free|readonly|device_error)",fstype!~"{NO_DATA}",mountpoint!~"{NO_PLACE}"}}'
# Shared over the network. The first ones are called by the server and its folder, the others by where they are mounted: "beegfs_nodev" is no name.
BY_DEVICE = {"nfs", "nfs4", "cifs", "smb3", "glusterfs", "fuse.glusterfs"}
SHARED = {*BY_DEVICE, "beegfs", "gpfs", "ceph", "fuse.ceph", "fuse.ceph-fuse", "wekafs", "panfs", "pvfs2", "fuse.juicefs", "fuse.mfs", "fuse.daos"}
SHARE = "share "
# So long something has to be missing while its server answers, before it was taken away. autofs lets go of a folder and mounts it again.
GONE_AFTER = 3600.0
MOST_ON_A_CARD = 12

Space = dict[str, Any]


def number(value: Any) -> float | None:
    try:
        found = float(value)
    except (TypeError, ValueError):
        return None
    return found if math.isfinite(found) else None


def holds_data(kind: str, folder: str) -> bool:
    """Whether somebody keeps files there. A program that shows something else as a folder (FUSE) does not count, unless it is known for storage."""
    return not (re.fullmatch(NO_DATA, kind) or re.fullmatch(NO_PLACE, folder) or (re.match(r"fuse(\.|$)", kind) and kind not in SHARED))


def share_of(kind: str, device: str, folder: str, name_of: Callable[[str], str] = str) -> tuple[str, str]:
    """What a share is called, and the server that it comes from, if the name tells. name_of: address -> name."""
    if kind not in BY_DEVICE:
        return folder, ""
    host, path = (device[2:].partition("/")[::2] if device.startswith("//") else device.rpartition(":")[::2] if ":" in device else ("", device))
    name = name_of(host.strip("[]"))
    return (f"//{name}/{path}" if device.startswith("//") else f"{name}:{path}" if host else device), name


def read(rows: Iterable[Mapping[str, Any]], server_of: Callable[[dict[str, Any]], str], name_of: Callable[[str], str] = str) -> list[Space]:
    """One row for every folder of every server. A share that does not answer has no numbers."""
    found: dict[tuple[str, str], Space] = {}
    for row in rows:
        labels, value = row.get("metric") or {}, number((row.get("value") or [None, None])[1])
        kind, folder, device = (str(labels.get(key) or "") for key in ("fstype", "mountpoint", "device"))
        if value is None or not folder or not holds_data(kind, folder):
            continue
        server = server_of(labels)
        one = found.setdefault((server, folder), {"server": server, "folder": folder, "device": device, "kind": kind, "shared": kind in SHARED})
        one[str(labels.get("__name__") or "").removeprefix("node_filesystem_")] = value
    spaces = []
    for one in found.values():
        size, free, files = one.pop("size_bytes", 0), one.pop("free_bytes", None), one.pop("files", 0)
        free_files, left, error = one.pop("files_free", None), one.pop("avail_bytes", free), one.pop("device_error", 0)
        if one.pop("readonly", 0) == 1 and not one["shared"]:
            one["read_only"] = True
        if one["shared"]:
            one["share"], one["from"] = share_of(one["kind"], one["device"], one["folder"], name_of)
        if size > 0 and free is not None and not error:
            used, left = min(max(size - free, 0.0), size), left if 0 <= left <= size else 0.0  # Below zero it comes as a giant.
            one.update(total=size, used=used, free=left, percent=round(100 * used / (used + left), 1) if used + left else 0.0)
            if files > 0 and free_files is not None and 0 <= free_files <= files:
                one["files_percent"] = round(100 * (1 - free_files / files), 1)
        elif not (one["shared"] and error):
            continue
        spaces.append(one)
    return spaces


def near(one: float, other: float, whole: float) -> bool:
    """The same number, read by two servers a few seconds apart."""
    return abs(one - other) <= whole / 500


def own_disks(spaces: Iterable[Space]) -> list[Space]:
    """The disks in the servers, each once: a disk that is mounted at several folders goes by the shortest, and so do the parts of one ZFS pool that share its room."""
    groups: dict[tuple[str, str], list[Space]] = {}
    for one in sorted(spaces, key=lambda one: (len(one["folder"]), one["folder"])):
        if one["shared"] or "percent" not in one:
            continue
        pool = one["kind"] == "zfs"
        several = groups.setdefault((one["server"], one["device"].split("/")[0] if pool else one["device"] or one["folder"]), [])
        same = next((other for other in several if near(other["free"], one["free"], max(other["total"], one["total"])) and (pool or near(other["total"], one["total"], one["total"]))), None)
        if same is None:
            several.append(dict(one))
            continue
        if not one.get("read_only"):
            same.pop("read_only", None)  # One folder of it is enough to write.
        if pool:
            used = same["used"] + one["used"]
            same.update(used=used, total=used + same["free"], percent=round(100 * used / (used + same["free"]), 1) if used + same["free"] else 0.0)
    return [one for several in groups.values() for one in several]


def shares(spaces: Iterable[Space], known: Iterable[str] = ()) -> list[Space]:
    """Every share once, with the servers that reach it and those that do not.

    Many folders can be one file system: autofs mounts every home on its own. They go by the folder that holds them all, or by the name in `known`, the
    shares that were told already: the one home that was there first.
    """
    by_name: dict[str, Space] = {}
    for one in spaces:
        if not one["shared"]:
            continue
        share = by_name.setdefault(one["share"], {"share": one["share"], "from": one["from"], "names": [one["share"]], "reach": set(), "lost": set()})
        if "percent" not in one:
            share["lost"].add((one["server"], one["share"]))
            continue
        share["reach"].add(one["server"])
        if one["percent"] >= share.get("percent", -1.0):
            share.update({key: one[key] for key in ("total", "free", "percent", "files_percent") if key in one})
    found: list[Space] = []
    for share in sorted(by_name.values(), key=lambda share: ("percent" not in share, share["share"])):
        same = next((other for other in found if share["from"] and other["from"] == share["from"] and alike(other, share)), None)
        if same is None:
            found.append(share)
            continue
        same["names"] += share["names"]
        same["reach"] |= share["reach"]
        same["lost"] |= share["lost"]
    known = sorted(known, key=len)
    for share in found:
        whole = common(share["names"])
        share["share"] = next((name for name in known if within(name, whole) or within(whole, name)), whole)
        share["lost"] = {(server, name) for server, name in share["lost"] if server not in share["reach"]}
    return found


def alike(one: Space, other: Space) -> bool:
    if "percent" in one and "percent" in other:
        whole = max(one["total"], other["total"])
        return near(one["total"], other["total"], whole) and near(one["free"], other["free"], whole) and near(one.get("files_percent", 0.0), other.get("files_percent", 0.0), 100)
    # Nobody knows its size right now. What hangs below the same folder is one.
    above = {name.rpartition("/")[0] for name in other["names"]}
    return any(name.rpartition("/")[0] in above and depth(name) > 1 for name in one["names"])


def depth(name: str) -> int:
    """How many folders deep a share is: nas01:/home 1, nas01:/home/alice 2, //nas01/data 1."""
    return name.count("/") - (2 if name.startswith("//") else 0)


def within(name: str, folder: str) -> bool:
    return name == folder or name.startswith(f"{folder.rstrip('/')}/")


def common(names: list[str]) -> str:
    """The folder that holds all of these: nas01:/export/home for those of alice and bob."""
    parts = [name.split("/") for name in names]
    same = []
    for words in zip(*parts):
        if len(set(words)) > 1:
            break
        same.append(words[0])
    whole = "/".join(same)
    return whole if whole and depth(whole) > 0 and len(names) > 1 else min(names, key=lambda name: (len(name), name))


def told_before(share: Space, answered: Iterable[str]) -> bool:
    return any(within(name, old) or within(old, share["share"]) for old in answered for name in share["names"])


def judge_writing(one: Mapping[str, Any], place: str, called: str, wrote: set[str], server: str = "") -> alerts.Findings:
    """A disk that nobody can write to any more. wrote: where somebody could, gets new ones here. What never did is an image or a CD, or meant to be so."""
    found = alerts.Findings()
    detail = "디스크에 오류가 생기면 서버가 스스로 쓰기를 막습니다. 파일을 읽을 수는 있지만 새로 저장할 수 없습니다."
    problem = alerts.Problem("storage.down", f"{place} readonly", f"{called} 읽기 전용으로 바뀜", detail, server=server)
    if not one.get("read_only"):
        wrote.add(place)
        found.good.add(problem.key)
    elif place in wrote:
        found.bad.append(problem)
    else:
        found.gone |= {problem.key, *alerts.full_keys(place)}
    return found


def judge(disks: Iterable[Space], shared: Iterable[Space], limits: alerts.Limits, answered: set[str], pairs: set[tuple[str, str]], servers: set[str], wrote: set[str] | None = None) -> alerts.Findings:
    """How full everything is, and which share does not answer.

    answered: the shares that answered once, and pairs: (server, share) that did. What never did is still to be set up. servers: the names of those that are watched.
    A share with "told" is measured where it comes from, the silence of one with "expected" is told by another problem, and that of one with "open" was told.
    wrote: see judge_writing(). How full a disk is that nobody can write to does not matter.
    """
    found, wrote = alerts.Findings(), set() if wrote is None else wrote
    for one in disks:
        place, called = f"{one['server']}:{one['folder']}", f"{one['server']} {one['folder']}"
        found.add(judge_writing(one, place, called, wrote, one["server"]))
        if one.get("read_only"):
            continue
        found.add(alerts.judge_space([{"mountpoint": place, "called": called, "server": one["server"], "usage_percent": one["percent"], "free_bytes": one["free"]}], limits))
        if "files_percent" in one:
            found.add(alerts.judge_files(place, one["files_percent"], limits, called, one["server"]))
    for share in shared:
        name, place, server = share["share"], SHARE + share["share"], share["from"] if share["from"] in servers else ""
        if share.get("told"):
            found.gone |= alerts.full_keys(place)
        elif "percent" in share:
            found.add(alerts.judge_space([{"mountpoint": place, "called": name, "server": server, "usage_percent": share["percent"], "free_bytes": share["free"]}], limits))
            if "files_percent" in share:
                found.add(alerts.judge_files(place, share["files_percent"], limits, name, server))
        whole = share.get("open") or not share["reach"] and told_before(share, answered)
        lost = sorted({server for server, one in share["lost"] if whole or (server, one) in pairs}, key=natural)
        if lost and share["reach"]:
            detail = f"{alerts.listed(lost)}에서만 응답하지 않습니다. 다른 서버에서는 보입니다. 그 서버의 네트워크와 연결(마운트)을 확인하세요."
        else:
            detail = f"{alerts.listed(lost)}에서 응답하지 않습니다. 이 저장소의 파일을 사용하는 작업은 멈춥니다."
        problem = alerts.Problem("storage.down", place, f"{name} 저장소 응답 없음", detail, server=server)
        if lost and not share.get("expected"):
            found.bad.append(problem)
        elif share["reach"] and not lost:
            found.good.add(problem.key)
    return found


def place_of(key: str) -> str:
    """The place of a problem that was found here, "" for any other: gpu01:/var, or "share nas01:/home"."""
    kind, _, place = key.partition(":")
    place = re.sub(r"( files)?( severe)?$|( readonly)$", "", place)
    return place if kind in {"disk.full", "storage.down"} and (place.startswith(SHARE) or re.match(r"[^/ ]+:/", place)) else ""


class Missing:
    """Knows since when a place that had a problem is not there any more, although its servers answer."""

    def __init__(self) -> None:
        self.since: dict[str, float] = {}
        self.mounted: dict[str, set[str]] = {}  # Who had a share the last time.

    def gone(self, keys: Iterable[str], there: Mapping[str, set[str]], answering: set[str], watched: set[str], now: float) -> set[str]:
        """Which of the problems are over, because their disk or their share was taken away. there: place -> the servers that have it now."""
        self.mounted.update({place: set(servers) for place, servers in there.items()})
        found, missing = set(), {}
        for key in keys:
            place = place_of(key)
            if not place or place in there:
                continue
            servers = self.mounted.get(place, set()) if place.startswith(SHARE) else {place.partition(":")[0]}
            if servers and not servers & watched:
                found.add(key)
            elif servers & answering:
                missing[place] = self.since.get(place, now)
                if now - missing[place] >= GONE_AFTER:
                    found.add(key)
        self.since = missing
        return found


# ---------------------------------------------------------------------------
# This server itself: whatever is mounted here, wherever that is.
# ---------------------------------------------------------------------------


def plain(word: str) -> str:
    """The lists of mounts write a space as \\040."""
    return re.sub(r"\\([0-7]{3})", lambda match: chr(int(match[1], 8)), word)


class Mount(NamedTuple):
    number: str
    on: str  # The number of the one it lies on.
    disk: str
    folder: str  # The folder of that disk which is seen.
    place: str  # Where it is seen on the server. A space is written as in the list.
    kind: str
    device: str
    how: str


def in_the_list(mountinfo: str, root: str) -> Iterator[Mount]:
    """What is mounted on the server, out of /proc/self/mountinfo. root: the folder where a container sees it."""
    for line in mountinfo.splitlines():
        before, _, after = line.partition(" - ")
        words, (kind, device, how, *_) = before.split(" "), [*after.split(" "), "", ""]
        if kind and len(words) > 4 and (words[4] == (root or "/") or words[4].startswith(f"{root}/")):
            yield Mount(*words[:4], words[4][len(root):] or "/", kind, device, how)


def laid_over(mountinfo: str, root: str) -> set[str]:
    """The places where a mount shows nothing but what is there without it. Docker does that with the homes, so that files can be written there."""
    seen = {one.number: one for one in in_the_list(mountinfo, root)}
    pairs = [(one, seen[one.on]) for one in seen.values() if one.on in seen]
    return {one.place for one, under in pairs if one.disk == under.disk and one.folder == (under.folder.rstrip("/") + one.place[len(under.place.rstrip("/")):] or "/")}


def as_the_server_has_it(mountinfo: str, root: str, over: Iterable[str] = ()) -> str:
    """The /proc/mounts of the server, out of what a container sees.

    over: from laid_over() when the container started. One mount at each of these places is not the server's: what it shows is still there when the server has lost it.
    """
    seen = list(in_the_list(mountinfo, root))
    for place in over:
        there = [one for one in seen if one.place == place]
        if there:
            # A folder of a disk is the one from Docker. Of two that are alike it does not matter.
            seen.remove(next((one for one in there if one.folder != "/"), there[-1]))
    return "\n".join(f"{one.device} {one.place} {one.kind} {one.how} 0 0" for one in seen)


def mounted(mountinfo: str, root: str = "") -> dict[str, list[dict[str, Any]]]:
    """What is mounted and holds data, by whom it comes from: "" for the disks in this server. Out of /proc/self/mountinfo.

    root: the folder where a container sees this server. below: the folder where autofs connects it with others of its kind, such as the homes.
    """
    # The last one of a place lies on top. How the file system itself is, and not this one way to it: a container may not write anywhere.
    there = {plain(one.place): (one.kind, plain(one.device), "ro" in one.how.split(",")) for one in in_the_list(mountinfo, root)}
    found: dict[str, list[dict[str, Any]]] = {}
    for folder, (kind, device, stuck) in there.items():
        if not holds_data(kind, folder) or re.fullmatch(OF_THE_KERNEL, kind):
            continue
        parts, server = folder.split("/"), share_of(kind, device, folder)[1] if kind in SHARED else ""
        above = ("/".join(parts[:size]) for size in range(len(parts) - 1, 1, -1))
        below = next((place for place in above if there.get(place, ("",))[0] == "autofs"), "")
        origin = (server or f"{kind} {device}") if kind in SHARED else ""
        found.setdefault(origin, []).append({"folder": folder, "kind": kind, "device": device, "origin": origin, "below": f"{below} ({server or kind})" if below else "", **({"read_only": True} if stuck and kind not in SHARED else {})})
    return found


def own_places(rows: Iterable[Space]) -> list[Space]:
    """Every disk and every share of this server once.

    place: the name that stays, names: all that people know it by, folders: where it is mounted. A row without numbers does not answer, and is "silent".
    """
    rows = sorted(rows, key=lambda one: ("percent" not in one, len(one["folder"]), one["folder"]))
    found = [{**one, "place": one["folder"], "names": [one["folder"]], "folders": [one["folder"]]} for one in own_disks({"server": "", **one} for one in rows)]
    for one in rows:
        if not one["shared"] and "percent" in one:
            continue
        # The homes that autofs connects come and go, so they do not go by the one that is there by chance.
        name = one["below"] or one["folder"]
        same = next((other for other in found if name in other["names"] or same_room(one, other)), None)
        if same is None:
            found.append({**one, "place": name, "names": [name], "folders": [one["folder"]], **({} if "percent" in one else {"silent": True})})
            continue
        same["folders"].append(one["folder"])
        same["names"] += [name] if name not in same["names"] else []
        if one.get("percent", -1.0) > same.get("percent", 101.0):
            same.update({key: one[key] for key in ("total", "used", "free", "percent", "files_percent") if key in one})
    return sorted(found, key=lambda one: (one["place"] != "/", one["shared"], natural(one["place"])))


def same_room(one: Space, other: Space) -> bool:
    """Two folders of one storage server that fill up together."""
    if not one["origin"] or one["origin"] != other["origin"] or "percent" not in one or "percent" not in other:
        return False
    return all(near(one[key], other[key], max(one["total"], other["total"])) for key in ("total", "free"))


def wanted(fstab: str) -> dict[str, str]:
    """What this server mounts whenever it starts, folder -> kind, out of /etc/fstab."""
    found = {}
    for line in fstab.splitlines():
        words = line.split("#")[0].split()
        if len(words) < 3 or not words[1].startswith("/"):
            continue
        folder, kind, options = plain(words[1]).rstrip("/") or "/", words[2], (words[3] if len(words) > 3 else "").split(",")
        if {"noauto", "bind", "rbind"} & set(options) or kind == "none" or not holds_data(kind, folder) or re.fullmatch(OF_THE_KERNEL, kind):
            continue
        found[folder] = kind
    return found


def meant_to_stay(fstab: str) -> set[str]:
    """The folders that this server mounts read-only by its own will."""
    rows = [line.split("#")[0].split() for line in fstab.splitlines()]
    return {plain(words[1]).rstrip("/") or "/" for words in rows if len(words) > 3 and "ro" in words[3].split(",")}


def everywhere(mounts: str) -> set[str]:
    """All folders where anything is mounted, out of /proc/mounts."""
    return {plain(words[1]) for words in (line.split(" ") for line in mounts.splitlines()) if len(words) > 2}


# What it means when a folder that a server connects at every start is missing there.
LEFT_OUT = "이 서버가 켜질 때마다 연결하던 디스크나 저장소가 빠져 있습니다. 폴더가 비어 보이고, 지금 저장하는 파일은 시스템 디스크에 쌓입니다."


def judge_here(disks: Iterable[Mapping[str, Any]], missing: Iterable[str], limits: alerts.Limits, wrote: set[str] | None = None) -> alerts.Findings:
    """The same as judge() for this server itself, from the rows that the screens get. missing: what it mounts at every start, and what is not there now."""
    found, wrote = alerts.Findings(), set() if wrote is None else wrote
    for one in disks:
        place = one["mountpoint"]
        called = alerts.listed(one.get("names") or [place], 3)
        if one.get("silent"):
            detail = "이 서버에서 응답하지 않습니다. 이 저장소의 파일을 사용하는 작업은 멈춥니다."
            found.bad.append(alerts.Problem("storage.down", place, f"{called} 저장소 응답 없음", detail))
            continue
        found.good.add(f"storage.down:{place}")
        found.add(judge_writing(one, place, called, wrote))
        if one.get("read_only"):
            continue
        found.add(alerts.judge_space([{**one, "called": called}], limits))
        if "files_percent" in one:
            found.add(alerts.judge_files(place, one["files_percent"], limits, called))
    for folder in missing:
        found.bad.append(alerts.Problem("storage.down", folder, f"{folder} 연결 안 됨", LEFT_OUT))
    return found


def own_place_of(key: str) -> str:
    """The place of a problem that judge_here() found, "" for any other: "disk.full:/home files severe" -> /home."""
    kind, _, place = key.partition(":")
    return re.sub(r"( files)?( severe)?$|( readonly)$", "", place) if kind in {"disk.full", "storage.down"} and place.startswith("/") and not place.endswith(" OST") else ""


def lies_on(share: Space, disks: Iterable[Space]) -> str:
    """The disk of the file server that a share is a part of, as its problems call it. "" when nobody can tell."""
    its, path = [disk for disk in disks if disk["server"] == share["from"]], share["share"].partition(":")[2]
    same = [disk["folder"] for disk in its if "percent" in share and all(near(disk[key], share[key], max(disk["total"], share["total"])) for key in ("total", "free"))]
    above = [disk["folder"] for disk in its if disk["folder"] != "/" and within(path, disk["folder"])]
    folder = same[0] if len(same) == 1 else max(above, key=len, default="")
    return f"{share['from']}:{folder}" if folder else ""


def for_the_page(disks: Iterable[Space], spaces: Iterable[Space], place: Callable[[Space], str] = lambda _one: "") -> dict[str, list[dict[str, Any]]]:
    """Server -> its disks, the fullest first, and behind them the shares that it uses. place: what the problems call one, and by that its limit is known."""
    found: dict[str, list[dict[str, Any]]] = {}
    rows = [*disks, *(one for one in spaces if one["shared"] and "percent" in one)]
    for one in sorted(rows, key=lambda one: (one["shared"], -one["percent"], one["folder"])):
        found.setdefault(one["server"], []).append({"folder": one["folder"], "place": place(one), "percent": one["percent"], "free_bytes": round(one["free"]), "total_bytes": round(one["total"]), "shared": one["shared"]})
    return {server: several[:MOST_ON_A_CARD] for server, several in found.items()}
