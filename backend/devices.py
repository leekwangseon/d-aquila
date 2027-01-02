"""Judges what the exporters say about GPUs, network ports and clocks, and how warm the air of the room is.

Nothing here asks anybody. d_aquila.py puts the questions, and hands over what was usual before: how many GPUs a server had, which
ports were connected and how fast. Only what was there once can be missing. What stays different for a week is the usual thing from
then on, so that a card that was taken out on purpose does not stand in the list for ever.
"""

from __future__ import annotations

import math
import re
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, field
from statistics import median
from typing import Any

from backend import gpu_makers, happened
from backend.alerts import Findings, Limits, Problem, listed, span_text


ACCEPT_AFTER = 7 * 86400
KINDS = {"gpu.failed", "link.down", "clock.wrong"}  # Those that belong to one server and leave with it.


# ---------------------------------------------------------------------------
# What was usual
# ---------------------------------------------------------------------------


# Kept as words beside the others that the alarms remember, such as "gpus:gpu01:8". The number: how many values stand at the end.
WORDS = {
    "gpus": 1,  # gpu01 -> how many
    "gpus-less": 2,  # gpu01 -> how many now, since when
    "xid": 2,  # gpu01:GPU-1234 -> the last error, since when D-aquila knows it
    "link": 1,  # gpu01:mlx5_0/1 -> bytes per second. Only a port of InfiniBand has a slash.
    "link-less": 1,  # gpu01:mlx5_0/1 -> since when it is cut or slower
}
Memory = dict[str, dict[str, tuple[float, ...]]]


def remembered(seen: Iterable[str], kinds: Mapping[str, int] = WORDS) -> Memory:
    """kinds: signs.py has others."""
    memory: Memory = {kind: {} for kind in kinds}
    for word in seen:
        kind, _, rest = word.partition(":")
        if kind in kinds:
            place, *values = rest.rsplit(":", kinds[kind])
            try:
                numbers = tuple(float(value) for value in values)
            except ValueError:
                continue
            if place and len(numbers) == kinds[kind]:
                memory[kind][place] = numbers
    return memory


def words(memory: Memory) -> set[str]:
    return {f"{kind}:{place}:{':'.join(f'{value:.0f}' for value in values)}" for kind, table in memory.items() for place, values in table.items()}


def is_word(word: str) -> bool:
    return word.partition(":")[0] in WORDS


def forget_others(memory: Memory, there: set[str]) -> None:
    """These are all servers there are. The others were taken away or have a new name."""
    for kind, table in memory.items():
        for place in [place for place in table if (place if kind.startswith("gpus") else place.rpartition(":")[0]) not in there]:
            del table[place]


# ---------------------------------------------------------------------------
# GPUs
# ---------------------------------------------------------------------------


@dataclass
class Card:
    number: str  # As its driver counts them, from 0.
    model: str = ""
    # What the exporters of the makers say. None: this one says nothing of the kind.
    xid: float | None = None  # NVIDIA: the last error. The exporter keeps it until it or the server starts again.
    unrepaired: float | None = None  # NVIDIA: parts of the memory that cannot be replaced any more.
    health: float | None = None  # AMD: 0 is a card that its maker calls broken.


@dataclass
class Gpus:
    count: int = 0
    cards: dict[str, Card] = field(default_factory=dict)  # By their serial number, because the others move up when one is gone.
    told: dict[tuple[str, str], int] = field(default_factory=dict)  # Maker and exporter -> how many cards it told of.
    unheard: int = 0  # The cards of another maker whose exporter does not answer now. They count as there.


XID_MEANS = {
    48: "GPU 메모리에서 고치지 못한 오류가 났습니다",
    63: "GPU가 메모리의 약한 부분을 예비 부분으로 바꾸기로 했습니다",
    64: "GPU 메모리의 약한 부분을 예비 부분으로 바꾸지 못했습니다",
    74: "GPU를 서로 이어 주는 연결(NVLink)에서 오류가 났습니다",
    79: "서버가 이 GPU를 찾지 못합니다",
    94: "GPU 메모리에서 오류가 났지만 그 부분을 쓰던 프로그램만 멈췄습니다",
    119: "GPU 안의 관리 프로그램이 답하지 않습니다",
}
XID_ALIKE = {95: 48, 140: 48, 120: 119}
BAD_XID = "GPU나 드라이버가 고장을 알렸습니다"
ODD_XID = "GPU나 드라이버가 이상을 알렸습니다"


def short(text: Any, most: int = 60) -> str:
    return " ".join(str(text or "").split())[:most]


def gpus_of(rows: Iterable[Mapping[str, Any]], named: Any, known: gpu_makers.Known = {}) -> dict[str, Gpus]:
    """The cards of each server, from the answer to gpu_makers.Cards.states(). The slices of one card (MIG) share its number."""
    seen: dict[str, dict[str, dict[str, set[str]]]] = {}  # Server -> maker -> exporter -> cards.
    found: dict[str, Gpus] = {}
    for row in rows:
        labels, value = row["metric"], row["value"]
        number, key, server = re.sub(r"[^\w.-]", "", gpu_makers.card_in(labels, known))[:20], gpu_makers.unique_of(labels, known), named(labels)
        # Two exporters on one server show the same cards, unless they are for cards of another maker.
        seen.setdefault(server, {}).setdefault(gpu_makers.maker_in(labels), {}).setdefault(str(labels.get("instance") or ""), set()).add(number or key)
        card = found.setdefault(server, Gpus()).cards.setdefault(key, Card(number or "?", short(gpu_makers.model_of(labels, known))))
        what = gpu_makers.FAULTS.get(str(labels.get("__name__")))
        if value is not None and what:
            before = getattr(card, what)
            setattr(card, what, value if before is None else min(value, before) if what == "health" else max(value, before))
    for server, its in found.items():
        its.count = sum(max(len(numbers) for numbers in exporters.values()) for exporters in seen[server].values())
        its.told = {(maker, exporter): len(numbers) for maker, exporters in seen[server].items() for exporter, numbers in exporters.items()}
    return found


def judge_gpus(servers: Mapping[str, Gpus], blind: Iterable[str], started: Mapping[str, float], known: Iterable[str], memory: Memory, now: float) -> Findings:
    """`blind`: servers whose exporter answers without showing any GPU. `started`: when each server was switched on. `known`: the problems that are remembered."""
    found, known = Findings(), [key for key in known if key.startswith("gpu.failed:")]
    for server, its in servers.items():
        whole = judge_count(found, server, its.count + its.unheard, memory, now) and not its.unheard
        for key, card in its.cards.items():
            judge_card(found, server, key, card, started.get(server, 0), memory, now)
        if whole and its.cards:
            # All places are taken, so the card that had this problem was changed.
            here = {f"gpu.failed:{server}:{key}" for key in its.cards}
            found.gone |= {key for key in known if key.startswith(f"gpu.failed:{server}:") and key.split(" ")[0] not in here}
    for server in set(blind) - set(servers):
        judge_count(found, server, 0, memory, now)
    return found


def judge_count(found: Findings, server: str, count: int, memory: Memory, now: float) -> bool:
    """Whether as many GPUs are there as ever."""
    key, weak = f"gpu.failed:{server}", f"gpu.failed:{server} weak"
    before = int(memory["gpus"].get(server, (0,))[0])
    if count >= before:
        if count:
            memory["gpus"][server] = (count,)
        memory["gpus-less"].pop(server, None)
        found.good |= {key, weak}
        return True
    shown, since = memory["gpus-less"].get(server, (-1, now))
    if shown != count:
        since = now
    if now - since >= ACCEPT_AFTER:
        memory["gpus"].pop(server)
        memory["gpus-less"].pop(server, None)
        if count:
            memory["gpus"][server] = (count,)
        found.gone |= {key, weak}
        return True
    memory["gpus-less"][server] = (count, since)
    if count:
        found.good.add(weak)
        detail = "GPU가 고장 났거나 빠졌을 수 있습니다. 서버를 다시 켜 보고, 그래도 보이지 않으면 제조사에 점검을 문의하세요. 일부러 뺐다면 7일 뒤에 이 알림이 끝납니다."
        found.bad.append(Problem("gpu.failed", server, f"{server} GPU {before}장 중 {count}장만 보임", detail, server=server))
    else:  # More often than all cards at once, their driver breaks, or the exporter was there before it.
        detail = "GPU 측정 프로그램은 답하지만 GPU가 없다고 합니다. 그 서버에서 GPU 드라이버가 동작하는지(NVIDIA는 nvidia-smi 명령으로) 확인하세요. 동작하면 GPU 측정 프로그램만 다시 시작하면 됩니다."
        found.bad.append(Problem("gpu.failed", f"{server} weak", f"{server} GPU가 하나도 보이지 않음", detail, server=server))
    return False


def judge_card(found: Findings, server: str, key: str, card: Card, started: float, memory: Memory, now: float) -> None:
    place, model = f"{server}:{key}", f" · {card.model}" if card.model else ""
    if card.unrepaired:
        detail = "GPU 메모리의 고장 난 부분을 더는 고칠 수 없습니다. 제조사에 GPU 교체를 문의하세요. 교체하면 이 알림이 끝납니다."
        found.bad.append(Problem("gpu.failed", f"{place} memory", f"{server} {card.number}번 GPU 메모리 고장", detail + model, server=server))
    elif card.unrepaired is not None:
        found.good.add(f"gpu.failed:{place} memory")
    if card.health == 0:
        detail = "GPU 측정 프로그램이 이 GPU가 정상이 아니라고 합니다. 작업이 끝나면 서버를 다시 켜 보고, 그대로면 제조사에 점검을 문의하세요."
        found.bad.append(Problem("gpu.failed", f"{place} health", f"{server} {card.number}번 GPU 고장", detail + model, server=server))
    elif card.health is not None:
        found.good.add(f"gpu.failed:{place} health")
    broken, weak = f"gpu.failed:{place}", f"gpu.failed:{place} weak"
    xid, (before, since) = card.xid, memory["xid"].get(place, (0, now))
    # An error from before the server was switched on again is an old one. Two minutes, because both times are measured from outside.
    restarted = bool(before) and started > since + 120
    if xid is None:  # Some exporters leave the value out until there is an error.
        if restarted:
            memory["xid"].pop(place)
            found.good |= {broken, weak}
        return
    if not xid:
        memory["xid"].pop(place, None)
        found.good |= {broken, weak}
        return
    if xid != before:
        since, restarted = now, False
        memory["xid"][place] = (xid, since)
    number = int(xid)
    if restarted:
        found.good |= {broken, weak}
    elif number in happened.XID_OF_PROGRAMS:
        return  # It hides the error before it, which may still count.
    elif number in happened.XID_BAD:
        what = XID_MEANS.get(XID_ALIKE.get(number, number), BAD_XID)
        detail = f"{what} (Xid {number}). 작업이 끝나면 서버를 다시 켜 보세요. 다시 켜면 이 알림은 끝납니다. 또 나타나면 제조사에 이 번호를 알려 주고 점검을 문의하세요."
        found.bad.append(Problem("gpu.failed", place, f"{server} {card.number}번 GPU 고장", detail + model, server=server))
    elif now - since >= ACCEPT_AFTER:
        found.gone.add(weak)
    else:
        what = XID_MEANS.get(number, ODD_XID)
        detail = f"{what} (Xid {number}). 급하지 않습니다. 작업이 없을 때 서버를 다시 켜고, 되풀이되면 제조사에 문의하세요. 다시 켜거나 7일이 지나면 이 알림은 끝납니다."
        found.bad.append(Problem("gpu.failed", f"{place} weak", f"{server} {card.number}번 GPU 이상 징후", detail + model, server=server))


# ---------------------------------------------------------------------------
# The air of the room
# ---------------------------------------------------------------------------


def judge_room(air: Mapping[str, float], limits: Limits = Limits()) -> Findings:
    """`air`: how warm the air is that goes into each server. One hot corner, or one broken sensor, is not the room."""
    air = {name: celsius for name, celsius in air.items() if 5 <= celsius <= 75}  # Others are no temperatures of a room.
    if not air:
        return Findings()
    room = median(air.values()) if len(air) > 2 else min(air.values())
    if room < limits.room:
        return Findings(good={"room.hot:room"} if room < limits.room_end else set())
    hottest = max(air, key=lambda name: air[name])
    over = sum(celsius >= limits.room for celsius in air.values())
    detail = f"온도를 재는 서버 {len(air)}대 중 {over}대에 {limits.room}°C 이상의 공기가 들어갑니다. 가장 뜨거운 곳은 {hottest} ({air[hottest]:.0f}°C)입니다. 에어컨부터 확인하세요."
    return Findings([Problem("room.hot", "room", f"서버실이 너무 더움 ({room:.0f}°C)", detail)])


# ---------------------------------------------------------------------------
# The power of the racks
# ---------------------------------------------------------------------------

RACK_NEAR, RACK_OVER = 90, 100  # Percent of what somebody gave to the rack.
RACK_ENDS_BELOW = 5  # So much lower it is over, so that it does not come and go.
RACK_BEGIN = 600  # After a start the boards of the servers need a while until all of them told what they take.
RACK_GONE, RACK_NEWS = 3600, 86400  # So long a server may be missing from the lists, or say less than before, until the others are enough.
SAYS = ("", "away", "gpu", "server", "off")  # How much a server says: nothing, not even that it is on, what its GPUs take, what all of it takes. One that is off takes nothing.


def kilowatts(watts: float) -> str:
    return f"{watts / 1000:.1f} kW"


def judge_racks(racks: Iterable[Mapping[str, Any]], known: Iterable[str], memory: dict[str, dict[str, Any]], says: Mapping[str, Mapping[str, str]], everywhere: Collection[str], now: float) -> Findings:
    """`racks`: what each takes ("watts") and what it was given ("watts_max"). `says`: for each rack its servers, and how much each of them says (SAYS).

    `known`: the problems of this kind that are written down. `memory`: who spoke since a rack was too full, how much, and when last. While one of them says
    less, a smaller sum proves nothing. `everywhere`: all servers, also those in other racks. now: of a clock that nobody sets.
    """
    found, there, known = Findings(), set(), set(known)
    for rack in racks:
        near, over = f"rack.power:{rack['id']}", f"rack.power:{rack['id']} severe"
        if not rack["watts_max"]:
            continue
        there |= {near, over}
        inside, before = says.get(rack["id"], {}), memory.get(rack["id"])
        share = 100 * (rack["watts"] or 0) / rack["watts_max"]
        if share < RACK_NEAR and not {near, over} & known:
            memory.pop(rack["id"], None)
            before = None
        elif before is None:  # With a known problem, D-aquila was started again and has forgotten who spoke.
            before = memory[rack["id"]] = {"at": now if {near, over} & known else -math.inf, "who": {}}
        if before:
            begins = share >= RACK_NEAR or now - before["at"] < RACK_BEGIN
            for name, how in inside.items():
                how_before = before["who"].get(name, ("", 0))[0]
                if how in {"gpu", "server"} and (SAYS.index(how) >= SAYS.index(how_before) if how_before else begins):
                    before["who"][name] = how, now
        if rack["watts"] and share >= RACK_NEAR:
            detail = f"지금 {kilowatts(rack['watts'])}를 쓰고, 배정한 전력은 {kilowatts(rack['watts_max'])}입니다."
            if rack["watts_from"] != "server":
                detail = f"지금 {kilowatts(rack['watts'])}를 쓰고, 배정한 전력은 {kilowatts(rack['watts_max'])}입니다. 전력을 읽지 못하는 서버가 있어 실제로는 더 많이 씁니다."
            if share >= RACK_OVER:
                found.bad.append(Problem("rack.power", f"{rack['id']} severe", f"{rack['name']} 배정한 전력을 넘음 ({share:.0f}%)", detail))
            else:
                found.bad.append(Problem("rack.power", rack["id"], f"{rack['name']} 전력 {share:.0f}% 사용", detail))
        if (rack["watts"] or set(inside.values()) <= {"off"}) and (before is None or all_accounted_for(before, inside, everywhere, now)):
            found.good |= {key for key, limit in ((near, RACK_NEAR), (over, RACK_OVER)) if share < limit - RACK_ENDS_BELOW}
    found.gone = known - there  # The rack is gone, or nobody says any more what it was given.
    return found


def all_accounted_for(before: Mapping[str, Any], inside: Mapping[str, str], everywhere: Collection[str], now: float) -> bool:
    """Whether a smaller sum means that the rack takes less."""
    if now - before["at"] < (RACK_BEGIN if inside else RACK_GONE):
        return False
    away = 0
    for name, (how_before, at) in before["who"].items():
        how = inside.get(name)
        if how is None:
            if name not in everywhere and now - at < RACK_GONE:  # In no rack at all: the lists can have gaps.
                return False
        elif SAYS.index(how) < SAYS.index(how_before) and now - at < RACK_NEWS:
            if how != "away":
                return False
            away += 1
    # A server that does not answer is off, most likely. When many do not, it is more likely that nobody can reach them.
    return 2 * away < len(before["who"]) or not away


# ---------------------------------------------------------------------------
# Cables
# ---------------------------------------------------------------------------


@dataclass
class Port:
    active: bool = False
    speed: float = 0  # Bytes per second. 0: it does not say.
    waits: bool = False  # InfiniBand: the cable is fine, but nobody has given the port its address.


# Cards that are no real ones or that come and go, beside those that network.py leaves out: of containers, of virtual machines, on USB, without wires.
COME_AND_GO = "usb.*|enx.*|en.*u[0-9].*|idrac.*|wl.*|ww.*|.+v[0-9]+|dummy.*|kube.*|nodelocaldns|cilium.*|lxc.*|podman.*|wg.*|tailscale.*|ovs.*|macv.*|ipvl.*|vxlan.*|vmnet.*|gre.*|erspan.*|sit.*|ip6.*|zt.*"


def ports_of(wires: Iterable[Mapping[str, Any]] | None, infiniband: Iterable[Mapping[str, Any]] | None, named: Any) -> dict[str, dict[str, Port]]:
    """The ports of each server. Where two servers have the same name, one that is connected counts."""
    found: dict[str, dict[str, Port]] = {}
    for row in [*(wires or ()), *(infiniband or ())]:
        labels, value = row["metric"], row["value"]
        kind, device = labels.get("__name__"), short(labels.get("device"), 40)
        if not device or ":" in device or value is None:
            continue
        name = f"{device}/{short(labels.get('port'), 5) or 1}" if str(kind).startswith("node_infiniband") else device
        port = found.setdefault(named(labels), {}).setdefault(name, Port())
        if kind == "node_network_up":
            port.active |= value == 1
        elif kind == "node_infiniband_state_id":
            port.active |= value == 4
            port.waits = value in {2, 3}
        else:
            port.speed = max(port.speed, value)  # -1 stands for a speed that nobody knows.
    return found


def told(rows: Iterable[Any] | None, infiniband: bool, memory: Memory) -> bool:
    """Whether what is missing in the answer is missing on the servers. When nobody says anything about any port, it is the question that went wrong."""
    return rows is not None and (bool(rows) or len({place.rpartition(":")[0] for place in memory["link"] if is_infiniband(place) == infiniband}) == 1)


def leave_out_ethernet(servers: Mapping[str, dict[str, Port]], with_infiniband: set[str], memory: Memory) -> None:
    """Fast cards for Ethernet call themselves ports of InfiniBand as well (RoCE). Their cable is known as a wire already. With InfiniBand the server also has a card named ib0 or so."""
    for server, ports in servers.items():
        for port in [port for port in ports if is_infiniband(port) and server not in with_infiniband and f"{server}:{port}" not in memory["link"]]:
            del ports[port]


def speed_text(speed: float) -> str:
    megabits = speed * 8 / 1e6
    return f"{megabits / 1000:.4g} Gb/s" if megabits >= 1000 else f"{megabits:.4g} Mb/s"


def is_infiniband(port: str) -> bool:
    return "/" in port


def port_name(port: str) -> str:
    return port.removesuffix("/1")


def judge_links(servers: Mapping[str, Mapping[str, Port]], answering: Iterable[str], measured: Mapping[bool, bool], memory: Memory, now: float) -> Findings:
    """`answering`: servers whose exporter answers now, so a port that it does not name is not there. `measured`: whether anybody told of InfiniBand (True) and of wires (False)."""
    found, usual = Findings(), {}
    for place, (speed,) in memory["link"].items():
        server, _, port = place.rpartition(":")
        usual.setdefault(server, {})[port] = speed
    lost: list[tuple[str, str, float, Port | None]] = []
    for server in sorted(set(answering) | set(servers)):
        ports, before = servers.get(server, {}), usual.get(server, {})
        new = [port for port, now_ in ports.items() if now_.active and now_.speed > 0 and port not in before]
        for port, speed in before.items():
            if not measured[is_infiniband(port)]:
                continue
            place, now_ = f"{server}:{port}", ports.get(port)
            keys = {f"link.down:{place}", f"link.down:{place} weak"}
            if now_ and now_.active and (now_.speed <= 0 or now_.speed >= 0.95 * speed):
                memory["link"][place] = (max(speed, now_.speed),)
                memory["link-less"].pop(place, None)
                found.good |= keys
                continue
            renamed = next((other for other in new if not now_ and is_infiniband(other) == is_infiniband(port) and ports[other].speed >= 0.95 * speed), None)
            since = memory["link-less"].setdefault(place, (now,))[0]
            if renamed or now - since >= ACCEPT_AFTER:  # The same card has another name, or people live with it like this.
                del memory["link"][place], memory["link-less"][place]
                found.gone |= keys
                if renamed:
                    new.remove(renamed)
                    memory["link"][f"{server}:{renamed}"] = (ports[renamed].speed,)
                elif now_ and now_.active:
                    memory["link"][place] = (now_.speed,)
            elif now_ and now_.active:
                kind = "InfiniBand" if is_infiniband(port) else "네트워크"
                detail = f"전에는 {speed_text(speed)} 속도였는데 지금은 {speed_text(now_.speed)} 속도로 연결되어 있습니다. 케이블을 다시 꽂아 보고, 그대로면 케이블을 바꾸세요. 일부러 바꿨다면 7일 뒤에 이 알림이 끝납니다."
                found.bad.append(Problem("link.down", f"{place} weak", f"{server} {kind} 연결이 느려짐 ({port_name(port)})", detail, server=server))
                found.good.add(f"link.down:{place}")
            else:
                lost.append((server, port, speed, now_))
        for port in new:
            memory["link"].setdefault(f"{server}:{port}", (ports[port].speed,))
    for infiniband in (True, False):
        several = [row for row in lost if is_infiniband(row[1]) == infiniband]
        found.bad += [cut_off(server, port, speed, now_, len({row[0] for row in several}) - 1) for server, port, speed, now_ in several]
    return found


def cut_off(server: str, port: str, speed: float, now_: Port | None, others: int) -> Problem:
    if now_ and now_.waits:
        why = "케이블은 꽂혀 있지만 InfiniBand를 관리하는 프로그램(서브넷 매니저)이 답하지 않습니다. 그 프로그램이 돌고 있는지 확인하세요."
    elif others > 1:
        why = f"다른 서버 {others}대에서도 함께 끊겼습니다. 스위치부터 확인하세요."
    elif now_:
        why = "케이블과 스위치를 확인하세요."
    else:
        why = "서버에서 이 포트가 보이지 않습니다. 네트워크 카드와 드라이버를 확인하세요."
    detail = f"전에는 {speed_text(speed)} 속도로 연결되어 있었습니다. {why} 일부러 뺐다면 7일 뒤에 이 알림이 끝납니다."
    if is_infiniband(port):
        return Problem("link.down", f"{server}:{port}", f"{server} InfiniBand 연결 끊김 ({port_name(port)})", detail, server=server)
    return Problem("link.down", f"{server}:{port} weak", f"{server} 네트워크 연결 끊김 ({port})", detail, server=server)


# ---------------------------------------------------------------------------
# Clocks
# ---------------------------------------------------------------------------


WRONG, RIGHT = 30, 20  # Seconds. A clock that is wrong has to come closer than that to be right again.
TOGETHER = 10
OWN_CLOCK = "own clock"  # No server is called like this.


def away_text(seconds: float) -> str:
    return f"{abs(seconds):.0f}초" if abs(seconds) < 120 else span_text(round(abs(seconds)))


def judge_clocks(ahead: Mapping[str, float], own: str) -> Findings:
    """`ahead`: how many seconds the clock of each server is before that of this one, which writes down when it asked."""
    found, base = Findings(), 0.0
    if len(ahead) > 2:
        middle = median(ahead.values())
        same = sum(abs(seconds - middle) <= TOGETHER for seconds in ahead.values())
        if abs(middle) > WRONG and same > len(ahead) / 2:
            base = middle  # All others can hardly be wrong by the same time.
            detail = "다른 서버 대부분과 시각이 같은 만큼 어긋나 있습니다. 그래프와 알림의 시각도 틀리게 적힙니다. 시각을 맞추는 서비스(chrony 등)가 돌고 있는지 확인하세요."
            title = f"D-aquila 서버의 시계가 {away_text(middle)} 느림" if middle > 0 else f"D-aquila 서버의 시계가 {away_text(middle)} 빠름"
            found.bad.append(Problem("clock.wrong", OWN_CLOCK, title, detail, server=own))
        elif abs(middle) < RIGHT:
            found.good.add(f"clock.wrong:{OWN_CLOCK}")
    for server, seconds in ahead.items():
        if base and server == own:
            continue
        seconds -= base
        if abs(seconds) > WRONG:
            detail = "서버끼리 시각이 다르면 작업이 시작되지 않거나 로그인이 안 될 수 있습니다. 그 서버에서 시각을 맞추는 서비스(chrony 등)가 돌고 있는지 확인하세요."
            title = f"{server} 시계가 {away_text(seconds)} 빠름" if seconds > 0 else f"{server} 시계가 {away_text(seconds)} 느림"
            found.bad.append(Problem("clock.wrong", server, title, detail, server=server))
        elif abs(seconds) < RIGHT:
            found.good.add(f"clock.wrong:{server}")
    return found
