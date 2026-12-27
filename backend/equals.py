"""Servers that have less than their equals: a memory module that the system never saw, a network card that runs at a tenth of its speed.

D-aquila tells when something becomes less. What was so from the first day on, only the others of the same model can tell. Only the inspection speaks
of it, and only when hardly any server is like that: a cluster may well have the same model in two sizes.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from statistics import median_low
from typing import Any

from backend import devices, signs


FEW, AGREE = 4, 0.75  # So many servers of a model tell what is usual, when so great a part of them has the same.
KINDS = {"memory": "메모리", "cores": "CPU 코어", "gpus": "GPU", "speed": "네트워크 속도"}
WHY = {
    "memory": "메모리 모듈이 빠졌거나 고장으로 꺼졌을 수 있습니다. 서버의 관리 보드나 BIOS 화면에서 확인하세요.",
    "cores": "프로세서가 빠졌거나 BIOS에서 일부 코어를 껐을 수 있습니다. BIOS 설정을 확인하세요.",
    "gpus": "GPU가 빠졌거나 서버가 GPU를 모두 알아보지 못할 수 있습니다. 서버에서 보이는 GPU의 수를 확인하세요.",
    "speed": "케이블이나 스위치 포트 때문에 느리게 연결되었을 수 있습니다. 케이블과 스위치의 설정을 확인하세요.",
}


@dataclass
class Compared:
    """(server, what) each. what: a kind, or "speed eth0" for every port. less: with the usual title and detail as well. unknown: nobody knows it now, or an alarm speaks of it."""

    less: list[dict[str, Any]] = field(default_factory=list)
    fine: set[tuple[str, str]] = field(default_factory=set)
    unknown: set[tuple[str, str]] = field(default_factory=set)


def values_of(server: Mapping[str, Any]) -> dict[str, float]:
    """Only what somebody knows: 0 is not known."""
    known = {"memory": server.get("memory_mb"), "cores": server.get("cores"), "gpus": server.get("cards"), **{f"speed {port}": speed for port, speed in (server.get("speeds") or {}).items()}}
    return {what: value for what, value in known.items() if value and value > 0}


def slack(kind: str, usual: float) -> float:
    """How much two of the same can differ. No system counts all of its memory, and not always the same."""
    return max(usual * signs.SMALLER, signs.LEAST) if kind == "memory" else 0


def title(server: str, what: str, has: float, usual: float, others: int) -> str:
    kind, _, port = what.partition(" ")
    if kind == "memory":
        return f"{server}: 메모리 {has / 1024:.0f} GB, 같은 모델 {others}대는 {usual / 1024:.0f} GB"
    if kind == "cores":
        return f"{server}: CPU 코어 {has:.0f}개, 같은 모델 {others}대는 {usual:.0f}개"
    if kind == "gpus":
        return f"{server}: GPU {has:.0f}장, 같은 모델 {others}대는 {usual:.0f}장"
    return f"{server}: 네트워크 연결 {devices.port_name(port)} {devices.speed_text(has)}, 같은 모델 {others}대는 {devices.speed_text(usual)}"


def compare(servers: Iterable[Mapping[str, Any]], told: Iterable[tuple[str, str]] = ()) -> Compared:
    """servers: name, label, model, on, virtual, memory_mb, cores, cards, speeds (port -> bytes per second). told: (server, kind) of which an alarm speaks already."""
    found, told = Compared(), set(told)
    models: dict[str, dict[str, Mapping[str, Any]]] = {}
    for server in servers:
        if server.get("model") and not server.get("virtual"):
            models.setdefault(server["model"], {})[server["name"]] = server
    for group in models.values():
        values = {name: {what: value for what, value in values_of(server).items() if (name, what.partition(" ")[0]) not in told} if server["on"] is True else {} for name, server in group.items()}
        for what in sorted({"memory", "cores", "gpus"}.union(*values.values())):
            known, kind = {name: its[what] for name, its in values.items() if what in its}, what.partition(" ")[0]
            found.unknown |= {(name, what) for name in group if name not in known}
            if len(known) < FEW:
                continue
            usual = median_low(known.values())
            alike = [name for name, value in known.items() if abs(value - usual) <= slack(kind, usual)]
            less = [name for name, value in known.items() if usual - value > slack(kind, usual)]
            if len(alike) < AGREE * len(known) or len(less) > max(2, len(known) // 10):
                continue  # The model comes in two sizes here.
            found.fine |= {(name, what) for name in known if name not in less}
            found.less += [{"server": name, "what": what, "title": title(group[name]["label"], what, known[name], usual, len(alike)), "detail": WHY[kind]} for name in less]
    return found
