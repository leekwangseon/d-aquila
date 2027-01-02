"""How the servers and the switches are connected: for the picture, and for what stops when one of the switches fails.

Three sources know something about it:

- A switch that gear.py asks over SNMP knows who is plugged into each of its ports.
- InfiniBand has no such talk between neighbours. There scripts/fabric-links.py asks the whole network for its cables.
- Slurm may have the switches in its settings. That says nothing about how they are, so it counts only where nobody else knows anything.

Nothing here asks anybody; d_aquila.py does that. A port of which nobody knows the other end is not drawn: the picture shows what is known, and says so.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Collection, Iterable, Mapping
from typing import Any

from backend import hardware
from backend.alerts import Findings, Problem, listed


Row = dict[str, Any]
QUESTION = '{__name__=~"d_aquila_fabric_[a-z_]+"}'
ETHERNET, INFINIBAND, FROM_SLURM = "ethernet", "infiniband", "slurm"
KIND = "link.down"
OLD = 1800  # The cables are read every ten minutes. What is older does not say how it is now.
ACCEPT_AFTER = 7 * 86400  # People live with it like this, or the cable was taken out on purpose.
SURE = 2  # So many readings in a row have to miss the cable of a server: one that starts again is away for a moment.
STILL_SEEN = 900  # Of two servers that read the same network, each sees only its part when it breaks in two. A little more than the time between two readings.
NO_NAME = re.compile(r"MT\d+\b|.*\b(Mellanox|ConnectX|Connect-?IB|Technologies)\b", re.I)
OF_A_SWITCH = re.compile(r"(?:MF\d+;)?([^:;]+?)(?::[^/]*)?(?:/(.+))?")


# ---------------------------------------------------------------------------
# The cables of InfiniBand
# ---------------------------------------------------------------------------


def name_in_fabric(node: str, said: str) -> str:
    """ "MF0;ib-sw01:MQM8700/U1" is the switch ib-sw01, "gpu01 mlx5_0" the server gpu01. "": nobody gave it a name."""
    said = said.strip()
    if not said or NO_NAME.match(said):
        return ""
    if not node.startswith("S-"):
        return said.split()[0].split(".")[0]
    match = OF_A_SWITCH.fullmatch(said)
    name, inside = match.groups() if match else (said, None)
    return f"{name}/{inside.removesuffix('/U1')}" if inside and inside != "U1" else name  # A large one is many switches in one box.


def readings(rows: Iterable[Row]) -> list[tuple[float, list[Row]]]:
    """What each server read, the newest at the end. Several may have asked the same network, or each a network of its own."""
    by_server: dict[str, tuple[float, list[Row]]] = {}
    for row in rows:
        labels = row["metric"]
        server = str(labels.get("instance") or "")
        read, several = by_server.get(server, (0.0, []))
        if labels.get("__name__") == "d_aquila_fabric_read_seconds":
            read = row["value"] or 0.0
        elif labels.get("__name__") == "d_aquila_fabric_link" and all(labels.get(key) for key in ("a", "a_port", "b", "b_port")):
            several.append(labels)
        by_server[server] = read, several
    return sorted(((read, several) for read, several in by_server.values() if several), key=lambda one: one[0])


def joints(one: Mapping[str, str]) -> list[str]:
    """Where this cable meets others. A server passes nothing on: its two ports can be in two networks."""
    return [one[end] if one[end].startswith("S-") else f"{one[end]} {one[f'{end}_port']}" for end in ("a", "b")]


def hang_together(cables: Mapping[str, Row]) -> list[list[str]]:
    """The cables of each network, over any number of switches."""
    at: dict[str, list[str]] = {}
    for key, one in cables.items():
        for place in joints(one):
            at.setdefault(place, []).append(key)
    found, left = [], set(cables)
    for first in cables:
        if first not in left:
            continue
        left.discard(first)
        together = [first]
        for key in together:  # It grows meanwhile.
            for place in joints(cables[key]):
                beside = [one for one in at.pop(place, ()) if one in left]
                left.difference_update(beside)
                together += beside
        found.append(together)
    return found


class Fabric:
    """Remembers the cables, because one that is broken is simply missing from the next reading of its network."""

    def __init__(self) -> None:
        self.read = 0.0
        self.cables: dict[str, Row] = {}
        self._asked: tuple[tuple[float, int], ...] = ()

    def load(self, data: Any) -> None:
        cables = data.get("cables") if isinstance(data, Mapping) else None
        self.cables = {str(key): dict(one) for key, one in cables.items() if isinstance(one, Mapping) and {"a", "a_name", "a_port", "b", "b_name", "b_port", "speed"} <= one.keys()} if isinstance(cables, Mapping) else {}
        self.read = float(data["read"]) if self.cables and isinstance(data.get("read"), (int, float)) else 0.0
        for one in self.cables.values():  # Older versions knew only one network.
            if not isinstance(one.get("read"), (int, float)):
                one["read"] = self.read

    def as_data(self) -> Row:
        return {"read": self.read, "cables": self.cables}

    def take(self, read: Iterable[tuple[float, Iterable[Mapping[str, str]]]]) -> bool:
        """What every server read last (readings). Returns whether this was news.

        A reading says nothing about the cables of another network, and a cable is there as long as somebody still sees it.
        """
        read = sorted(((at, [*several]) for at, several in read), key=lambda one: -one[0])
        asked = tuple((at, len(several)) for at, several in read)
        if asked == self._asked:
            return False
        self._asked = asked
        seen: dict[str, Row] = {}
        plugged: dict[tuple[str, str], str] = {}  # What is in a port now. The newest word counts.
        for at, several in read:
            for link in several:
                if "Aggregation Node" in f"{link.get('a_name')} {link.get('b_name')}":
                    continue  # A part inside the switch, and no server.
                one: Row = {key: str(link.get(key) or "") for key in ("a", "a_name", "a_port", "b", "b_name", "b_port", "speed")} | {"read": at}
                key, ends = f"{one['a']}:{one['a_port']}-{one['b']}:{one['b_port']}", ((one["a"], one["a_port"]), (one["b"], one["b_port"]))
                before = self.cables.get(key)
                known = bool(before and before["read"] >= at)
                if key in seen or known and "gone" in before or any(plugged.get(end, key) != key for end in ends):
                    continue
                seen[key] = before if known else one
                plugged.update(dict.fromkeys(ends, key))
        # One whose end is plugged in elsewhere by now was moved, and is not broken. What hung on it between two switches belonged to the same network all the same.
        moved = {key for key, one in self.cables.items() if key not in seen and any((one[end], one[f"{end}_port"]) in plugged for end in ("a", "b"))}
        every = seen | {key: one for key, one in self.cables.items() if key not in seen and (key not in moved or one["a"].startswith("S-") and one["b"].startswith("S-"))}
        networks = [(keys, max((seen[key]["read"] for key in keys if key in seen), default=0.0)) for keys in hang_together(every)]
        # What was cut off from its network altogether is still a part of it: both were read at the same time before.
        followed = {self.cables[key]["read"]: at for keys, at in networks if at for key in keys if key in self.cables}
        newest, now_there = max([self.read, *(at for at, _several in read)]), {}
        for keys, at in networks:
            for key in keys:
                if key in moved:
                    before = self.cables[key]
                    if "gone" not in before and at - before["read"] < STILL_SEEN:  # An older reading may still show what hung on it.
                        now_there[key] = before
                    continue
                one, old = seen.get(key), self.cables.get(key)
                if one and at - one["read"] < STILL_SEEN:
                    now_there[key] = one
                    continue
                old = old or one
                last = at or ("gone" in old and followed.get(old["read"])) or 0.0
                if last > old["read"]:
                    old = {**old, "read": last, "gone": old.get("gone", last), "missed": old.get("missed", 0) + 1}
                if newest - old["read"] < ACCEPT_AFTER and newest - old.get("gone", newest) < ACCEPT_AFTER:
                    now_there[key] = old
        news, self.read, self.cables = now_there != self.cables, newest, now_there
        return news


def called(one: Row, end: str) -> str:
    """Without a name the last digits of its number are all there is. They also stand on the device."""
    return name_in_fabric(one[end], one[f"{end}_name"]) or one[end][-8:]


def judge(fabric: Fabric, now: float, server_of: Callable[[str], str], off: Collection[str], told: Collection[str], watched: Collection[str], known: Iterable[str]) -> Findings:
    """What is broken in the InfiniBand network.

    off: servers that are off, so their cables are dark for a good reason. They begin anew when the server is back. told: servers that tell of their own cables.
    watched: switches that are asked over SNMP and tell of their ports themselves. known: the problems from here that are written down.
    """
    found, there = Findings(), set()
    if now - fabric.read > OLD:
        return found  # Everything stays as it was.
    at: dict[str, list[Row]] = {}
    names: dict[str, str] = {}
    for one in fabric.cables.values():
        for end in ("a", "b"):
            at.setdefault(one[end], []).append(one)
            names[one[end]] = called(one, end)
    old = {node for node, several in at.items() if any(now - one["read"] > OLD for one in several)}  # Of these networks nobody can tell.
    dead = {node for node, several in at.items() if node.startswith("S-") and len(several) > 1 and all("gone" in one for one in several)}
    for node in (node for node in at if node.startswith("S-")):
        key, name = f"{KIND}:fabric {node}", names[node]
        there.add(key)
        if node in old:
            continue
        if node not in dead:
            found.good.add(key)
        elif name.lower() not in watched:
            servers = sorted({server_of(names[end]) for one in at[node] for end in (one["a"], one["b"]) if not end.startswith("S-")} - {""}, key=hardware.natural)
            detail = f"스위치의 전원과 케이블을 확인하세요. 연결돼 있던 서버: {listed(servers)}" if servers else "스위치의 전원과 케이블을 확인하세요."
            found.bad.append(Problem(KIND, f"fabric {node}", f"InfiniBand 스위치 {name}의 모든 연결이 끊김", detail, min(one["gone"] for one in at[node])))
    pairs: dict[tuple[str, str], list[Row]] = {}
    for one in fabric.cables.values():
        if one["a"].startswith("S-") and one["b"].startswith("S-"):
            pairs.setdefault((min(one["a"], one["b"]), max(one["a"], one["b"])), []).append(one)
            continue
        end, far = ("a", "b") if one["b"].startswith("S-") else ("b", "a")
        place = f"fabric {one[end]} {one[f'{end}_port']}"
        server = server_of(names[one[end]])
        there.add(f"{KIND}:{place}")
        if now - one["read"] > OLD:
            continue
        if "gone" not in one:
            found.good.add(f"{KIND}:{place}")
        elif server in off:
            one.update(missed=0, since=now)  # Right after its start nobody has read the network again yet.
        elif server and server not in told and one[far] not in dead and one["missed"] >= SURE:
            detail = f"스위치 {names[one[far]]}의 포트 {one[f'{far}_port']}에 연결돼 있었습니다. 케이블과 서버의 InfiniBand 카드를 확인하세요. 일부러 뺐다면 7일 뒤에 이 알림이 끝납니다."
            found.bad.append(Problem(KIND, place, f"{server} InfiniBand 연결 끊김", detail, one.get("since", one["gone"]), server=server))
    for (near, far), several in pairs.items():
        place, cut = f"fabric {near} {far}", [one for one in several if "gone" in one]
        there.add(f"{KIND}:{place}")
        if near in old:
            continue
        if not cut:
            found.good.add(f"{KIND}:{place}")
        elif not {near, far} & dead and not {names[near].lower(), names[far].lower()} & set(watched):
            ports = ", ".join(one["a_port"] if one["a"] == near else one["b_port"] for one in cut[:8])
            detail = f"{names[near]}의 포트 {ports}에 꽂힌 케이블을 확인하세요. 두 스위치를 잇는 케이블 {len(several)}개 중 {len(several) - len(cut)}개가 남아 있습니다. 일부러 뺐다면 7일 뒤에 이 알림이 끝납니다."
            found.bad.append(Problem(KIND, place, f"InfiniBand 스위치 {names[near]}, {names[far]} 사이의 케이블 {len(cut)}개가 끊김", detail, min(one["gone"] for one in cut)))
    found.gone = set(known) - there
    return found


# ---------------------------------------------------------------------------
# The picture
# ---------------------------------------------------------------------------


class Net:
    """One kind of network. Switches and servers are known by their names, so that what two sources tell of one comes together."""

    def __init__(self) -> None:
        self.switches: dict[str, Row] = {}
        self.ends: dict[str, str] = {}  # What hangs on them -> "server" or "other"
        self.cables: dict[tuple[str, str], dict[str, list[Row]]] = {}  # Two ends -> by whom it was told -> the cables

    def add(self, one: str, other: str, teller: str, **cable: Any) -> None:
        self.cables.setdefault((min(one, other), max(one, other)), {}).setdefault(teller, []).append(cable)


def of_switches(gears: Iterable[Row], server_of: Callable[[str], str]) -> Net:
    net, rows = Net(), [row for row in gears if row["kind"] in {"switch", "other"} and row["ports"]]
    names = {word.lower().split(".")[0]: row["name"] for row in rows for word in (row.get("called"), row.get("label"), row["name"]) if word}
    for row in rows:
        ports = [port for port in row["ports"].values() if port["type"] != "infiniband" and not port.get("management") and (port.get("peer") or {}).get("name")]
        if not ports:
            continue
        net.switches[row["name"]] = {"label": row.get("label") or row["name"], "gear": row["name"], "state": {"silent": "down", "ok": "ok"}.get(row["reach"], "unknown")}
        for port in ports:
            peer = port["peer"]["name"]
            far = names.get(peer.lower().split(".")[0])
            state = "cut" if port["state"] in {"down", "empty"} else "ok" if port["state"] == "up" else "unknown"
            if far == row["name"] or state == "cut" and port["level"] not in {"bad", "warn"}:
                continue  # A cable back to the same switch, or one that was there once and that nobody misses.
            server = "" if far else server_of(peer)
            if not far:
                net.ends[server or peer] = "server" if server else "other"
            net.add(row["name"], far or server or peer, row["name"], state=state, port=port["name"], speed=port.get("speed"))
    for name in net.switches.keys() & net.ends.keys():
        del net.ends[name]
    # A neighbour that tells nothing itself is a switch as well, as far as its own ports are concerned. Its name comes only from the others.
    for one, other in net.cables:
        for name in (one, other):
            if name not in net.switches and name not in net.ends:
                net.ends[name] = "other"
    return net


SPEEDS = {"SDR": 2.5, "DDR": 5, "QDR": 10, "FDR10": 10, "FDR": 14, "EDR": 25, "HDR": 50, "NDR": 100, "XDR": 200}


def bits(speed: str) -> float | None:
    lanes, _, rate = speed.partition("x")
    return int(lanes) * SPEEDS[rate] * 1e9 if lanes.isdigit() and rate in SPEEDS else None


def of_fabric(fabric: Fabric, now: float, server_of: Callable[[str], str], gears: Iterable[Row]) -> Net:
    net = Net()
    asked = {word.lower(): row for row in gears for word in (row.get("called"), row["name"]) if word}
    used: dict[str, str] = {}  # A name that two switches share belongs to the first. The other gets its number behind it.
    names: dict[str, str] = {}
    for one in fabric.cables.values():
        for end in ("a", "b"):
            node = one[end]
            if node in names:
                continue
            name, switch = called(one, end), node.startswith("S-")
            server = "" if switch else server_of(name)
            names[node] = shown = server or (name if used.setdefault(name, node) == node else f"{name} ({node[-4:]})")
            if switch:
                row = asked.get(name.lower())
                net.switches[shown] = {"label": (row or {}).get("label") or shown, **({"gear": row["name"]} if row else {})}
            else:
                net.ends[shown] = "server" if server else "other"
    for one in fabric.cables.values():
        net.add(names[one["a"]], names[one["b"]], "fabric", state="unknown" if now - one["read"] > OLD else "cut" if "gone" in one else "ok", port=one["a_port"], speed=bits(one["speed"]))
    states: dict[str, list[str]] = {}
    for pair, told in net.cables.items():
        for name in pair:
            states.setdefault(name, []).extend(cable["state"] for cable in told["fabric"])
    for name, switch in net.switches.items():
        switch["state"] = "ok" if "ok" in states[name] else "down" if len(states[name]) > 1 and "unknown" not in states[name] else "unknown"
    return net


def of_slurm(leaves: Mapping[str, str], server_of: Callable[[str], str]) -> Net:
    net = Net()
    for node, switch in leaves.items():
        end = server_of(node) or node
        net.switches[switch], net.ends[end] = {"label": switch, "state": "unknown"}, "server"
        net.add(switch, end, "slurm", state="unknown", port="", speed=None)
    return net


def parts_without(net: Net, gone: str | None, whole: str | None = None) -> dict[str, int]:
    """Every switch and server -> the number of the part of the network that it is in, when this switch is gone.

    whole: a switch whose cables are taken as if none of them was cut."""
    beside: dict[str, list[str]] = {}
    for (one, other), told in net.cables.items():
        if gone not in (one, other) and (whole in (one, other) or any(cable["state"] != "cut" for cables in told.values() for cable in cables)):
            beside.setdefault(one, []).append(other)
            beside.setdefault(other, []).append(one)
    part: dict[str, int] = {}
    for number, first in enumerate(beside):
        waiting = [] if first in part else [first]
        while waiting:
            name = waiting.pop()
            if name not in part:
                part[name] = number
                waiting += beside[name]
    return part


def hit_by(net: Net, switch: str, before: Mapping[str, int] | None = None) -> tuple[list[str], list[str]]:
    """Which servers lose the network when this switch fails, and which have another way left and only get slower."""
    if before is None or net.switches[switch]["state"] == "down":
        before = parts_without(net, None, switch)  # With one that is down already, its cables look cut. It is asked who had it until then.
    after = parts_without(net, switch)
    if switch not in before:
        return [], []
    servers = [name for name, kind in net.ends.items() if kind == "server" and before.get(name) == before[switch]]
    sizes: dict[int, int] = {}
    for name in servers:
        if name in after:
            sizes[after[name]] = sizes.get(after[name], 0) + 1
    largest = max(sizes, key=lambda number: sizes[number], default=None)
    lost = {name for name in servers if name not in after or after[name] != largest}
    beside = {name for pair in net.cables if switch in pair for name in pair}
    return sorted(lost, key=hardware.natural), sorted((beside & set(servers)) - lost, key=hardware.natural)


def tiers(net: Net) -> dict[str, int]:
    """1 for a switch with servers, 2 for one above it, and so on."""
    beside: dict[str, set[str]] = {name: set() for name in net.switches}
    with_servers = set()
    for pair in net.cables:
        for near, far in (pair, pair[::-1]):
            if near in beside and far in beside:
                beside[near].add(far)
            elif near in beside and net.ends.get(far) == "server":
                with_servers.add(near)
    found: dict[str, int] = {}
    level, here = 1, with_servers or set(beside)
    while here:
        found |= dict.fromkeys(here, level)
        level, here = level + 1, {far for name in here for far in beside[name]} - found.keys()
    return {name: found.get(name, 1) for name in beside}


def cable_between(told: Mapping[str, list[Row]]) -> Row:
    """Both switches tell of the cables between them. The one that knows more of them counts, and a broken one is broken for both."""
    most, all_of_them = max(told.values(), key=len), [cable for cables in told.values() for cable in cables]
    return {
        "count": len(most), "cut": max(sum(cable["state"] == "cut" for cable in cables) for cables in told.values()), "known": any(cable["state"] != "unknown" for cable in all_of_them),
        "speed": max((cable["speed"] for cable in all_of_them if cable["speed"]), default=None),
    }


def picture(kind: str, net: Net, off: Collection[str], labels: Mapping[str, str]) -> Row:
    """Servers that hang on the same switches stand together, so that five hundred of them are still one picture."""
    level, of_end, lines = tiers(net), {}, []
    for (one, other), told in net.cables.items():
        cable = cable_between(told)
        if one in net.switches and other in net.switches:
            lines.append({"a": one, "b": other, **cable})
        for near, far in ((one, other), (other, one)):
            if near in net.ends and far in net.switches:
                of_end.setdefault(near, {})[far] = cable
    groups: dict[tuple[str, tuple[str, ...]], Row] = {}
    for name in sorted(of_end, key=hardware.natural):
        switches = tuple(sorted(of_end[name], key=hardware.natural))
        group = groups.setdefault((net.ends[name], switches), {"kind": net.ends[name], "switches": list(switches), "members": []})
        cables = of_end[name]
        gone = [switch for switch in switches if cables[switch]["cut"] >= cables[switch]["count"] or net.switches[switch]["state"] == "down"]
        known = gone or any(cable["known"] for cable in cables.values())
        state = "off" if name in off else "unknown" if not known else "cut" if len(gone) == len(switches) else "part" if gone or any(cable["cut"] for cable in cables.values()) else "ok"
        group["members"].append({"name": name, "label": labels.get(name) or name, "state": state, "gone": gone})
    shown, before = [], parts_without(net, None)
    for name in sorted(net.switches, key=lambda one: (-level[one], hardware.natural(one))):
        lost, slower = hit_by(net, name, before)
        shown.append({"name": name, **net.switches[name], "tier": level[name], "lost": lost, "slower": slower})
    return {"kind": kind, "switches": shown, "groups": list(groups.values()), "links": lines}


def pictures(gears: list[Row], fabric: Fabric, leaves: Mapping[str, str], server_of: Callable[[str], str], off: Collection[str], labels: Mapping[str, str], now: float) -> list[Row]:
    nets = [(ETHERNET, of_switches(gears, server_of)), (INFINIBAND, of_fabric(fabric, now, server_of, gears))]
    nets = [(kind, net) for kind, net in nets if net.cables] or [(FROM_SLURM, of_slurm(leaves, server_of))]
    return [picture(kind, net, off, labels) for kind, net in nets if net.cables]


def only_way(gears: list[Row], name: str, server_of: Callable[[str], str]) -> list[str]:
    """Which servers have no other way than this switch, for the message that it does not answer."""
    net = of_switches(gears, server_of)
    return hit_by(net, name)[0] if name in net.switches else []
