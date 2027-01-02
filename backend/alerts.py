"""Watches the cluster in the background and tells people when something breaks and when it works again.

One problem gives one message when it starts and one when it ends. Problems that start together
share a message, and one that is gone again after a moment is never sent.
While this server is off nobody is told anything, so that is told when it is back. See also Pulse.
"""

from __future__ import annotations

import json
import logging
import math
import os
import re
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

from backend import care, hears, language, mail_look, messages, ways

if TYPE_CHECKING:
    from backend.drill import Drill


log = logging.getLogger("uvicorn.error")

INTERVAL = 30
# A problem must last this long before it is told, and be gone this long before its end is told.
START_AFTER = 120
# Slurm needs up to five minutes to call a node down. Its exporters stop at once, and would get a message of their own.
START_AFTER_KIND = {
    # A server that is started again for a new kernel is away for as long.
    "target.down": 330, "server.down": 330, "cluster.problem": 0,  # The other D-aquila waited already.
    # A server that starts again needs some minutes until every card, cable and clock is ready, and a room does not get hot in two.
    "gpu.failed": 300, "link.down": 300, "room.hot": 300, "rack.power": 300, "clock.wrong": 600,
    # Somebody who puts a new version there starts a service again as well. And when many servers have the same, all of them should be in one message.
    "service.failed": 300, "server.restarted": 300,
    # A switch needs some minutes to start as well. When the power is gone, the battery of a UPS may last for only five.
    "gear.down": 330, "ups.power": 60,
    # A node that starts again is away as long as any server. A pod that starts again once is nothing, see LATELY in kube.py.
    "kube.down": 330, "kube.node": 330, "kube.pod": 720,
    # Whoever put these on the list said how long to wait, see services.py and tasks.py.
    "service.down": 0, "service.certificate": 0, "task.late": 0, "task.failed": 0,
}
END_AFTER = 120
# A problem that comes back within an hour is unsteady. Its end is told only after a longer quiet time.
UNSTEADY_WITHIN = 3600
END_AFTER_UNSTEADY = 1800
# How long the first problem waits for others that have just begun, to share one message.
SHARE_WAIT = 60
# A first sign that nobody sees again is let go after this time. Some looks come only once a minute.
SIGN_KEPT = 300
# So long nobody could say anything about a problem: no look knows its server or its disk any more. People hear that, and it ends.
GIVEN_UP_AFTER = 30 * 86400
# What could not be told for so long is no news any more.
FORGET_AFTER = 86400
# The page with the logs shows what is over for this long, and so many at most.
REMEMBER = 7 * 86400
MOST_REMEMBERED = 200
RETRY_AFTER = (60, 120, 300, 900, 1800)
# An update of D-aquila is over after a few minutes. When nobody watched for longer than this, people have to know.
AWAY = 600
# A server whose battery is empty starts with a clock that is years behind, until it has asked for the time. For so long after its start nobody believes it.
CLOCK_IS_RIGHT_AFTER = 3600
# On a phone nobody reads more than this of a list.
MOST_ON_A_PHONE = 10

# A warranty is told so many days before it ends. 0 is its last day.
WARRANTY_DAYS = (90, 30, 7, 0)
# From nine to six, when somebody is there who can ask for an offer. The first look is in the morning.
WARRANTY_HOURS = (9, 18)
# One that ended longer ago was over before D-aquila was told about it. The list on the page shows it.
WARRANTY_OVER = 30
# When no mail gets out for so long, the next one tells it. After the last day there is no next one.
WARRANTY_TRIES = 7 * 86400
# So many devices stand in one mail.
WARRANTY_ROWS = 100

HOT, COOL = 85, 80
FULL, ROOMY = 90, 88
ROOM_HOT, ROOM_COOL = 32, 30
# So much hotter than the limit a GPU slows down or switches itself off, and on so full a disk soon nothing can be written.
HOTTER, NO_ROOM = 7, 98
# What an administrator may choose. Below it everything would be a problem, above it nothing in time.
LIMITS = {"gpu": (60, 100), "storage": (50, 99), "room": (20, 45)}

CALM_AFTER = 600  # So long after a start nobody says that all is well. A problem that began while the server was off is known by then.
# Who was told of an urgent problem hears of it once more at this hour of the morning, when it was at least so long before.
REMIND_AT = 9
REMIND_AFTER = 4 * 3600
# So long a way has to fail before the others tell it, and so long after its last try it still counts as failing.
WAY_FAILS_AFTER = 1800
WAY_TRIED_WITHIN = 2 * 3600
# So long a round waits for one way to take a message. A slower one goes on in its own thread, and the looks at the cluster go on as well.
SLOW_WAY = 3
# And for no more than so many slow ones. The others get their messages all the same, but the round does not wait for them.
SLOW_WAYS = 3
# When the turn of a way to be tried again is over for so long, it has nothing left to send.
TURN_IS_OVER = 300
# What no look has shown for so long may be over. Nobody says then that it goes on and that nobody took it.
SEEN_LATELY = 900
# What was told so short a time before the morning is not told once more by its reminder.
JUST_TOLD = 3600
# So long the news of the night is kept: a long weekend, and a day on which nothing gets out.
HELD_FOR = 4 * 86400


@dataclass(frozen=True)
class Limits:
    """From where on something is a problem. An administrator can choose others on the settings screen. Each problem ends a little below, so that it does not come and go."""

    gpu: int = HOT  # °C
    storage: int = FULL  # Percent
    room: int = ROOM_HOT  # °C of the air that goes into the servers
    # What a storage has for itself, by the name that its problems have: "/scratch", "gpu01:/var", "share nas01:/home". 0: nobody wants to hear how full it is.
    places: Mapping[str, int] = field(default_factory=dict)

    def at(self, place: str) -> Limits:
        """The limits of one storage. Whoever says whether one is too full asks here first, so that the alarms, the screens, the inspection and the reports agree."""
        return replace(self, storage=self.places[place]) if place in self.places else self

    def numbers(self) -> dict[str, int]:
        """Those that count for everything."""
        return {name: getattr(self, name) for name in LIMITS}

    @property
    def gpu_end(self) -> int:
        return self.gpu - (HOT - COOL)

    @property
    def gpu_severe(self) -> int:
        return self.gpu + HOTTER

    @property
    def storage_end(self) -> int:
        return self.storage - (FULL - ROOMY)

    @property
    def storage_severe(self) -> int:
        return max(NO_ROOM, self.storage + 1)

    @property
    def room_end(self) -> int:
        return self.room - (ROOM_HOT - ROOM_COOL)


PROBLEMS = {
    "node.down": "노드 꺼짐",
    "node.drain": "노드 점검 상태",
    "slurm.down": "Slurm 응답 없음",
    "server.down": "서버 응답 없음",
    "service.failed": "서버의 서비스 멈춤",
    "server.restarted": "서버가 저절로 다시 켜짐",
    "memory.out": "서버의 메모리가 모자람",
    "gpu.failed": "GPU 고장 또는 사라짐",
    "gpu.hot": "GPU가 너무 뜨거움",
    "room.hot": "서버실이 너무 더움",
    "rack.power": "랙의 전력이 거의 참",
    "disk.full": "저장 공간이 거의 참",
    "disk.failed": "디스크 고장과 이상 징후",
    "part.failed": "서버 부품 고장과 이상 징후",
    "storage.down": "저장소 서버 응답 없음",
    "link.down": "네트워크 연결이 끊기거나 느려짐",
    "ups.power": "정전과 UPS 이상",
    "gear.failed": "스위치와 전원 장치의 고장",
    "gear.down": "스위치와 전원 장치 응답 없음",
    "clock.wrong": "서버 시계가 틀림",
    "service.down": "감시하는 서비스 이상",
    "service.certificate": "서비스 인증서 기간이 끝남",
    "task.late": "정기 작업 소식 없음",
    "task.failed": "정기 작업 실패",
    "kube.down": "쿠버네티스를 볼 수 없음",
    "kube.node": "쿠버네티스 노드의 이상",
    "kube.pod": "쿠버네티스 파드의 이상",
    "target.down": "측정 프로그램 중단",
    "aquila.trouble": "D-aquila 자체의 문제",
    # These two are only offered where other clusters send their news, see alert_events in d_aquila.py.
    "cluster.silent": "다른 클러스터의 소식 끊김",
    "cluster.problem": "다른 클러스터의 장애",
    "aquila.off": "D-aquila 서버가 꺼졌다 켜짐",
    # Nothing is broken here, so this never becomes a problem in the book. See Warranties.
    "warranty.ends": "장비 보증이 곧 끝남",
}
# Something does not work right now, and somebody has to know at night as well. A disk that may fail one day can wait, see is_urgent.
URGENT = {"node.down", "slurm.down", "server.down", "service.failed", "gpu.failed", "room.hot", "storage.down", "disk.failed", "part.failed", "link.down", "ups.power", "gear.failed", "gear.down", "service.down", "service.certificate", "task.late", "task.failed", "kube.down", "kube.node", "aquila.trouble", "aquila.off", "cluster.silent"}
# These happen and are over. Nobody mends them, so people hear of them once, and never that they were solved.
ONCE = {"server.restarted", "memory.out"}
EVENTS = {
    **PROBLEMS,
    "approval.request": "승인 요청",
    "approval.decision": "승인 결과",
    "approval.auto_submit": "승인 후 자동 제출",
    "job.submit": "작업 제출",
    "job.cancel": "작업 취소",
}


@dataclass
class Problem:
    kind: str
    place: str
    title: str
    detail: str = ""
    since: float | None = None  # When it began, where that is known better than from the first look that showed it.
    server: str = ""  # The one it is about, by its name in the lists of servers. "": more than one, or nobody knows.
    servers: tuple[str, ...] = ()  # Those that have the same trouble, when there are more.
    step: int | None = None  # What comes closer, such as the end of a certificate, is told again when it gets to the next step.
    cared: bool | None = True  # Whether somebody looks after it at the other cluster that told it. None: that one does not say it.

    @property
    def key(self) -> str:
        return f"{self.kind}:{self.place}"


@dataclass
class Findings:
    """What one look at the cluster showed. Whatever is in none of these is not known right now."""

    bad: list[Problem] = field(default_factory=list)
    good: set[str] = field(default_factory=set)
    gone: set[str] = field(default_factory=set)  # Over, because the server or the storage was taken out.
    used: dict[str, float] = field(default_factory=dict)  # How full a storage was, in percent, by the key of what is told about that.

    def add(self, other: Findings) -> None:
        self.bad += other.bad
        self.good |= other.good
        self.gone |= other.gone
        self.used |= other.used


# ---------------------------------------------------------------------------
# What counts as a problem
# ---------------------------------------------------------------------------


def node_condition(state: str) -> str:
    """Sort a Slurm node state the same way as the screens do."""
    # A node that Slurm switched off to save power is resting, not broken.
    state = re.sub(r"power(ed|ing)?_down", "", state.lower())
    # One that it wakes up does not answer until it has started. If it never does, Slurm itself calls it down.
    if "down" in state or not re.search("power(ing)?_up", state) and ("not_responding" in state or state.endswith("*")):
        return "down"
    if re.search("drain|fail|inval|error", state):  # INVAL: it came back with less than slurm.conf says, for example a GPU, and gets no jobs.
        return "warn"
    return "busy" if state.startswith(("alloc", "mix")) or "completing" in state else "idle"


def is_planned(state: str) -> bool:
    return re.search("MAINT|REBOOT_ISSUED", str(state).upper()) is not None


def judge_nodes(rows: Iterable[dict[str, Any]]) -> Findings:
    found = Findings()
    for row in rows:
        name, state = row["name"], str(row["state"])
        down, drain = f"node.down:{name}", f"node.drain:{name}"
        if is_planned(state):
            continue  # Planned work. What was wrong before stays as it was.
        condition = node_condition(state)
        reason = str(row.get("reason") or "").replace("_", " ")
        detail = f"Slurm 상태 {state}, 사유: {reason}" if reason and reason != "(null)" else f"Slurm 상태 {state}"
        if condition == "down" and not row.get("on") and row.get("power") == "off":
            detail = f"관리 보드에 따르면 전원이 꺼져 있습니다. {detail}"
        elif condition == "down" and not row.get("on") and row.get("power") == "on":
            detail = f"전원은 켜져 있는데 답하지 않습니다. 화면(콘솔)을 확인하세요. {detail}"
        if condition == "down" and row.get("on"):
            found.bad.append(Problem("node.down", name, f"{name} Slurm에서만 꺼짐", f"서버는 켜져 있습니다. {detail}", server=name))
        elif condition == "down":
            found.bad.append(Problem("node.down", name, f"{name} 꺼짐", detail, server=name))
        elif condition == "warn":
            found.bad.append(Problem("node.drain", name, f"{name} 점검 상태", detail, server=name))
            found.good.add(down)
        else:
            found.good |= {down, drain}
    return found


def host_of(instance: str) -> str:
    return re.sub(r":\d+$", "", str(instance)).strip("[]")


def by_host(targets: Iterable[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    hosts: dict[str, list[dict[str, Any]]] = {}
    for target in targets:
        hosts.setdefault(host_of(target.get("instance") or ""), []).append(target)
    return hosts


def all_silent(targets: Iterable[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """The hosts of which nothing answers any more that ever did, with their exporters."""
    found = {}
    for host, items in by_host(targets).items():
        once = [item.get("health") for item in items if item.get("answered", True)]
        if once and set(once) == {"down"}:
            found[host] = items
    return found


def judge_servers(reached: dict[str, bool], names: dict[str, str], answering: set[str], alone: bool = False, power: Callable[[str], str] = lambda _host: "") -> Findings:
    """Look at the servers that no exporter speaks for any more. `reached` says whether each of them answered when it was asked itself (see reach.py).

    `answering` are the hosts with an exporter that answers. alone: there is no other server that does. power: what the management board says about it.
    """
    found = Findings(good={f"server.down:{host}" for host in answering | {host for host, on in reached.items() if on}})
    off = sorted(host for host, on in reached.items() if not on)
    cut = alone and len(off) > 1 and len(off) == len(reached)
    for host in off:
        name, says = names.get(host) or host, power(host)
        if says == "off":
            detail = "관리 보드에 따르면 전원이 꺼져 있습니다."
        elif cut:
            detail = "지켜보던 서버가 모두 한꺼번에 응답하지 않습니다. D-aquila가 설치된 서버의 네트워크부터 확인하세요."
        elif says == "on":
            detail = "전원은 켜져 있는데 답하지 않습니다. 화면(콘솔)을 확인하세요."
        else:
            detail = "서버가 꺼졌거나 네트워크가 끊겼습니다. 전원과 네트워크를 확인하세요."
        found.bad.append(Problem("server.down", host, f"{name} 서버 응답 없음", detail, server=name))
    return found


def judge_targets(targets: Iterable[dict[str, Any]], names: dict[str, str], silent: set[str], running: Iterable[str] = ()) -> Findings:
    """Look at the exporters. `silent` holds nodes that are down or in maintenance: theirs are expected to stop. `running` holds servers that answered themselves.

    One that never answered was not started yet. People find that on the screens, and are not woken up for it.
    """
    found = Findings()
    for host, items in by_host(targets).items():
        stopped = [item for item in items if item.get("health") == "down" and item.get("answered", True)]
        behind = {names.get(str(item.get("instance")), "") for item in stopped}  # Several servers may stand behind one address, each with a port of its own.
        name = (behind.pop() if len(behind) == 1 else "") or names.get(host) or host
        if not stopped:
            if all(item.get("health") in {"up", "down"} for item in items):
                found.good.add(f"target.down:{host}")
            continue
        if {name.split(".")[0], host} & silent:
            continue
        jobs = ", ".join(sorted({str(item.get("job") or "exporter") for item in stopped}))
        why = re.sub(r"^.*(?:dial tcp|lookup) ", "", str(stopped[0].get("lastError") or ""))[:160]
        detail = f"{jobs} 응답 없음 ({why})" if why else f"{jobs} 응답 없음"
        if host in running:
            detail = f"서버는 켜져 있습니다. {detail}"
        found.bad.append(Problem("target.down", host, f"{name} 측정 중단", detail, server=name))
    return found


def judge_heat(readings: dict[str, float], limits: Limits = Limits()) -> Findings:
    found = Findings()
    for name, celsius in readings.items():
        if celsius >= limits.gpu:
            found.bad.append(Problem("gpu.hot", name, f"{name} GPU {celsius:.0f}°C", f"{limits.gpu}°C를 넘었습니다. 냉각과 팬을 확인하세요.", server=name))
        elif celsius < limits.gpu_end:
            found.good.add(f"gpu.hot:{name}")
        if celsius >= limits.gpu_severe:
            found.bad.append(Problem("gpu.hot", f"{name} severe", f"{name} GPU {celsius:.0f}°C, 매우 뜨거움", "곧 스스로 느려지거나 꺼질 수 있습니다. 냉각과 팬을 바로 확인하세요.", server=name))
        elif celsius < limits.gpu_severe - 3:
            found.good.add(f"gpu.hot:{name} severe")
    return found


def size_text(size: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024:
            return f"{size:.0f} {unit}"
        size /= 1024
    return f"{size:.1f} TB"


def judge_disks(disks: Iterable[dict[str, Any]], limits: Limits = Limits()) -> Findings:
    """Look at how full the disks are. Whoever could read them has no silent one among them."""
    found = judge_space(disks, limits)
    found.good.add(DISKS_SILENT.key)
    return found


def full_keys(place: str) -> set[str]:
    """All that is told about how full a storage is."""
    return {f"disk.full:{place}{more}" for more in ("", " severe", " files", " files severe", " OST")}


def over_by_limit(place: str, used: Mapping[str, float], was: Limits, now: Limits) -> set[str]:
    """What ends because the limit of a storage was raised above what was measured there. Between a limit and the end of its problem nothing changes, and there it would stay for ever.

    What nobody measured, and what another limit does not change, goes on in the ordinary way."""
    limit_of = lambda key, limits: limits.storage_severe if key.endswith(" severe") else limits.storage  # noqa: E731
    return {key for key in full_keys(place) & used.keys() if used[key] < limit_of(key, now) > limit_of(key, was)}


def judge_space(disks: Iterable[dict[str, Any]], of_all: Limits = Limits()) -> Findings:
    """A disk of another server has a name for people beside its place, and the server that it belongs to."""
    found = Findings()
    for disk in disks:
        place, used, server = disk["mountpoint"], float(disk["usage_percent"]), disk.get("server") or ""
        name, limits = disk.get("called") or place, of_all.at(place)
        if not limits.storage:
            found.gone |= full_keys(place)  # Not "solved": it is as full as before.
            continue
        found.used[f"disk.full:{place}"] = used
        if used >= limits.storage:
            found.bad.append(Problem("disk.full", place, f"{name} 저장 공간 {used:.0f}% 사용", f"{size_text(disk['free_bytes'])} 남았습니다.", server=server))
        elif used < limits.storage_end:
            found.good.add(f"disk.full:{place}")
        left = f"{size_text(disk['free_bytes'])} 남았습니다. 곧 파일을 저장할 수 없게 됩니다."
        found.add(judge_last_room(used, limits, Problem("disk.full", f"{place} severe", f"{name} 저장 공간이 거의 남지 않음 ({used:.0f}%)", left, server=server)))
    return found


def judge_files(place: str, files: float, limits: Limits, name: str = "", server: str = "") -> Findings:
    """The number of files that a file system can hold has an end as well."""
    found, name, limits = Findings(), name or place, limits.at(place)
    if not limits.storage:
        return Findings(gone=full_keys(place))
    found.used[f"disk.full:{place} files"] = files
    if files >= limits.storage:
        found.bad.append(Problem("disk.full", f"{place} files", f"{name} 파일 수 {files:.0f}% 사용", "만들 수 있는 파일 수가 얼마 남지 않았습니다.", server=server))
    elif files < limits.storage_end:
        found.good.add(f"disk.full:{place} files")
    found.add(judge_last_room(files, limits, Problem("disk.full", f"{place} files severe", f"{name}에 만들 수 있는 파일 수가 거의 남지 않음 ({files:.0f}%)", "곧 새 파일을 만들 수 없게 됩니다.", server=server)))
    return found


def judge_last_room(used: float, limits: Limits, problem: Problem) -> Findings:
    """What was told when it began to fill up is told once more, as something urgent, before nothing can be written any more."""
    if used >= limits.storage_severe:
        return Findings([problem], used={problem.key: used})
    return Findings(good={problem.key} if used < limits.storage_severe - 1 else set(), used={problem.key: used})


def listed(names: list[str], most: int = 6) -> str:
    return f"{', '.join(names[:most])} 외 {len(names) - most}개" if len(names) > most else ", ".join(names)


def judge_storage(seen: dict[str, Any]) -> Findings:
    """Look at the Lustre file systems of this server and at the servers behind them."""
    found = Findings()
    for item in seen["filesystems"]:
        place = item["folder"] or item["name"]
        if item["connected"] or item.get("waiting"):
            found.good.add(f"storage.down:{place}")
        elif item["connected"] is not None:
            found.bad.append(Problem("storage.down", place, f"{place} 연결 끊김", "저장소가 이 서버에 연결(마운트)되어 있지 않습니다."))
    states = {f"{item['name']}-{disk['name']}": disk["state"] for item in seen["filesystems"] for disk in item["disks"]}
    for server in seen["servers"]:
        name, state = server["name"], server["state"]
        if state in {"away", "part"}:
            lost = [disk for disk in server["disks"] if states.get(disk) == "away"]
            detail = f"{listed(lost)}에 연결되지 않습니다. 이 저장소의 파일을 사용하는 작업은 멈춥니다." if lost else "Lustre 관리 서버(MGS)에 연결되지 않습니다."
            found.bad.append(Problem("storage.down", name, f"{name} 저장소 서버 응답 없음", detail, server=name))
        elif state in {"ok", "off", "spare", "rest"}:
            found.good.add(f"storage.down:{name}")
    return found


def judge_file_systems(filesystems: Iterable[dict[str, Any]], of_all: Limits = Limits()) -> Findings:
    """Look at how full Lustre is: as a whole, each of its data disks, and the number of files it can hold."""
    found = Findings()
    for item in filesystems:
        place = item["folder"] or item["name"]
        limits = of_all.at(place)
        if not item["connected"] or not item.get("total_bytes"):
            continue
        found.add(judge_space([{"mountpoint": place, **item}], limits))
        if not limits.storage:
            continue
        disks = {disk["name"]: disk["usage_percent"] for disk in item["disks"] if disk["name"].startswith("OST") and "usage_percent" in disk}
        found.used |= {f"disk.full:{place} OST": max(disks.values())} if disks else {}
        full = sorted((name for name in disks if disks[name] >= limits.storage), key=lambda name: -disks[name])
        if full and item["usage_percent"] < limits.storage:
            most_full = listed([f"{name} {disks[name]:.0f}%" for name in full])
            found.bad.append(Problem("disk.full", f"{place} OST", f"{place} 일부 디스크(OST) {disks[full[0]]:.0f}% 사용", f"{most_full}. 다른 디스크는 비어 있어도 여기에 있는 파일은 더 커질 수 없습니다."))
        elif max(disks.values(), default=0) < limits.storage_end:  # While the whole is full as well nothing is said: that is told already.
            found.good.add(f"disk.full:{place} OST")
        found.add(judge_files(place, item.get("files_percent", 0), limits))
    return found


# What stands behind the bay of an SSD that is nearly worn out.
WORN = " worn"


def judge_bays(boxes: Iterable[dict[str, Any]], pools: dict[str, list[dict[str, Any]] | None] | None = None, known: dict[str, bool] | None = None) -> Findings:
    """Look at every disk. One that gets worse is told once more: a sign of trouble is not yet the end.

    pools: what disks.pools_of() found. known: the problems with disks that are remembered, and whether they are open."""
    found, boxes, pools, known = Findings(), list(boxes), pools or {}, known or {}
    # A server that starts over the network has forgotten its dead disk, and its bay looks empty. While a pool misses a disk, that is not the end of the alarm.
    missing = {server for server, its in pools.items() if any(pool["short"] or pool["pool"] in {"zfs", "md"} for pool in its or ())}
    for box in boxes:
        judge_together(box, found)
        for bay in box["slots"]:
            place, state = f"{box['id']}:{bay['slot']}", bay["state"]
            weak, worn, nearly = f"{place} weak", f"{place}{WORN} weak", bay.get("nearly_worn", "")
            about = [bay["model"], f"일련번호 {bay['serial']}" if bay["serial"] else "", bay["group"]]
            # That an SSD is nearly worn out stays so for months. It has a problem of its own, or nobody would hear of the next sign of the same disk.
            if nearly in {"alone", "too"}:
                title = f"{box['name']}의 {bay['called']} SSD 수명이 거의 다함" if bay.get("called") else f"{box['name']} {bay['slot']}번 SSD 수명이 거의 다함"
                found.bad.append(Problem("disk.failed", worn, title, " · ".join(filter(None, [f"정해진 수명의 {bay['worn']}%를 씀", *about])), server=box.get("host") or ""))
            if state == "failed" or state == "warn" and nearly != "alone":
                what = [bay["why"], *about]
                if bay.get("called"):  # Nobody knows the number of its bay.
                    title = f"{box['name']}의 {bay['called']} 디스크 고장" if state == "failed" else f"{box['name']}의 {bay['called']} 디스크 이상 징후"
                else:
                    title = f"{box['name']} {bay['slot']}번 디스크 고장" if state == "failed" else f"{box['name']} {bay['slot']}번 디스크 이상 징후"
                found.bad.append(Problem("disk.failed", place if state == "failed" else weak, title, " · ".join(filter(None, what)) or "디스크를 확인하세요.", server=box.get("host") or ""))
            if state == "empty" and box.get("host") in missing and known.get(f"disk.failed:{place}"):
                continue
            if state not in {"failed", "unknown"}:
                found.good.add(f"disk.failed:{place}")
                if state != "warn" or nearly == "alone":
                    found.good.add(f"disk.failed:{weak}")
                # An SSD that does not say it (any more) may be as worn as before.
                if f"disk.failed:{worn}" in known and not nearly and (state == "empty" or not bay.get("ssd") or bay.get("worn") is not None):
                    found.good.add(f"disk.failed:{worn}")
    for server, its in pools.items():
        if its is not None:
            judge_pools(server, its, [box for box in boxes if box.get("host") == server], known, found)
    return found


def judge_together(box: dict[str, Any], found: Findings) -> None:
    """Many disks of one box that fell at the same time are one problem, and seldom one of the disks."""
    place, lost, many = f"{box['id']}:together", [bay for bay in box["slots"] if bay.get("lost")], sum(1 for bay in box["slots"] if bay.get("lost"))
    if box.get("old"):  # What was seen last neither begins nor ends anything.
        return
    if not lost:
        if {bay["state"] for bay in box["slots"]} - {"empty"} != {"unknown"}:
            found.good |= {f"disk.failed:{place}", f"disk.failed:{place} weak"}
    elif all(bay["lost"] == "taken" for bay in lost):
        found.bad.append(Problem("disk.failed", f"{place} weak", f"{box['name']} 디스크 {many}개가 한꺼번에 빠짐", "일부러 뺀 것이 아니면 케이블, 모듈, 전원을 확인하세요.", server=box.get("host") or ""))
        found.good.add(f"disk.failed:{place}")
    else:
        found.bad.append(Problem("disk.failed", place, f"{box['name']} 디스크 {many}개에 한꺼번에 문제가 생김", "디스크보다 케이블, 모듈, 전원의 문제일 때가 많습니다. 이 세 가지부터 확인하세요.", server=box.get("host") or ""))


def judge_pools(server: str, pools: list[dict[str, Any]], boxes: list[dict[str, Any]], known: dict[str, bool], found: Findings) -> None:
    """The pools of a server that miss a disk, when no bay tells which one. A disk that people heard of already is not told once more."""
    bays = {f"{box['id']}:{bay['slot']}": bay for box in boxes for bay in box["slots"]}
    for pool in pools:
        if pool["short"]:
            told = any(bay["state"] in {"failed", "rebuild"} and (not bay["group"] or f", {pool['name']} / " in f", {bay['group']} / ") for bay in bays.values()) or any(
                key.startswith(f"disk.failed:{server}/") and not key.endswith((" weak", ":together")) and bays.get(key.partition(":")[2], {"state": "empty"})["state"] == "empty"
                for key, is_open in known.items() if is_open)
            if not told:
                found.bad.append(Problem(
                    "disk.failed", f"{server}:{pool['pool']} pool", f"{server} 디스크 그룹에서 디스크가 빠져 있음: {pool['name']}",
                    "있어야 할 디스크가 없는데, 어느 슬롯의 디스크인지는 알 수 없습니다. 하나가 더 고장 나면 파일을 잃을 수 있으니 그 서버에서 확인하고 새 디스크를 넣으세요.", server=server))
    for key in known:
        name = key.removeprefix(f"disk.failed:{server}:").removesuffix(" pool")
        if key == f"disk.failed:{server}:{name} pool" and not any(f"{name} ".startswith(f"{pool['pool']} ") for pool in pools):
            found.good.add(key)


# What stands behind the name of a pool in the place of a problem that belongs to no single bay.
DAMAGED, MENDED = " damaged", " mended"
OF_NO_BAY = (":together", " pool", DAMAGED, MENDED)


def judge_checks(checks: dict[str, dict[str, Any]], known: Iterable[str]) -> Findings:
    """What the check of a pool found, see disks.checks_of(). Damaged data is the reason why files are lost, and nobody sees it before somebody reads them. What was repaired is only a sign, and nobody hears of it for longer than a week."""
    found, known = Findings(), set(known)
    for server, about in checks.items():
        for pool in about["pools"]:
            name, zfs = pool["name"], pool["pool"].startswith("zfs ")
            damaged, mended = f"{server}:{pool['pool']}{DAMAGED}", f"{server}:{pool['pool']}{MENDED} weak"
            if pool["damaged"]:
                found.bad.append(Problem(
                    "disk.failed", damaged, f"{server} 디스크 그룹에 손상된 데이터가 있음: {name}",
                    f"ZFS가 고치지 못한 데이터 오류가 {pool['damaged']}개 있습니다. 그 서버에서 zpool status -v {name} 명령을 실행하면 어느 파일인지 나옵니다. 그 파일을 백업에서 다시 가져오세요. 그 뒤 검사(zpool scrub)가 한두 번 끝나면 이 알림도 끝납니다.", server=server))
            elif pool["damaged"] == 0:
                found.good.add(f"disk.failed:{damaged}")
            if pool["damaged"]:  # That is news enough of one check.
                continue
            if pool["state"] == "repaired":
                found.bad.append(Problem(
                    "disk.failed", mended, f"{server} 디스크 그룹에서 잘못된 데이터를 고침: {name}",
                    f"마지막 검사에서 데이터 {size_text(pool['much'])}가 잘못되어 있어서 ZFS가 고쳤습니다. 되풀이되면 디스크, 케이블, 메모리 가운데 하나가 나빠지고 있을 수 있습니다.", server=server))
            elif pool["state"] == "differs":
                found.bad.append(Problem(
                    "disk.failed", mended, f"{server} 디스크 그룹에 서로 맞지 않는 데이터가 있음: {name}",
                    "마지막 검사에서 데이터와 패리티가 맞지 않는 곳이 나왔습니다. 어느 쪽이 맞는지는 알 수 없습니다. 백업이 있는지 확인하고, 되풀이되면 디스크, 케이블, 메모리를 점검하세요.", server=server))
            elif pool["mended"] == 0:
                found.good.add(f"disk.failed:{mended}")
            elif pool["mended"] and f"disk.failed:{mended}" in known:
                found.gone.add(f"disk.failed:{mended}")  # A week later it is no news any more.
    return found


def judge_clusters(rows: Iterable[dict[str, Any]], known: dict[str, bool], when: Callable[[float], str], patience: float) -> Findings:
    """Look at the other clusters. `known` holds the problems about them that are remembered, and whether they are open.

    A cluster that was never heard is still to be connected. What it told before it went silent stays as it was.
    """
    found, rows = Findings(), list(rows)
    heard = [row for row in rows if row["heard"] is not None]
    silent = [row for row in heard if row["quiet"] > patience]
    here = {f"cluster.silent:{row['id']}" for row in rows} | {f"cluster.problem:{row['id']}" for row in rows if row["tell"]}
    found.gone |= {key for key in known if ":".join(key.split(":", 2)[:2]) not in here}
    for row in heard:
        place = row["id"]
        told = {f"{place}:{problem['key']}": problem for problem in row["problems"]} if row["tell"] else {}
        if row in silent:
            why = "연결된 클러스터의 소식이 한꺼번에 끊겼습니다. 이 서버의 네트워크부터 확인하세요." if len(silent) == len(heard) > 1 else "그 서버의 D-aquila가 꺼졌거나, 두 서버 사이의 네트워크가 끊겼을 수 있습니다."
            found.bad.append(Problem("cluster.silent", place, f"{row['name']} 소식 끊김", f"{when(row['heard'])}부터 소식이 없습니다. {why}"))
            told = {key: problem for key, problem in told.items() if known.get(f"cluster.problem:{key}")}
        else:
            found.good.add(f"cluster.silent:{place}")
            # One that found no room in the message is not over. An older version does not name those.
            # When nobody wants to hear of its problems here any more, nothing is known to be over.
            if row["tell"] and (row.get("more") is not None or row["problems_all"] <= len(row["problems"])):
                going_on = {*told, *(f"{place}:{key}" for key in row.get("more") or ())}
                found.good |= {key for key in known if key.startswith(f"cluster.problem:{place}:")} - {f"cluster.problem:{key}" for key in going_on}
        found.bad += [Problem("cluster.problem", key, f"{row['name']} · {problem['title']}", problem.get("detail") or "", problem.get("since"), cared=None if row in silent else problem.get("cared")) for key, problem in told.items()]
    return found


def judge_parts(servers: Iterable[dict[str, Any]]) -> Findings:
    """The same for every other part of the servers. What was never different, such as a power supply without a cable, is no trouble (see parts.py)."""
    found = Findings()
    for server in servers:
        for kind, several in server["parts"].items():
            for part in several:
                place, level = f"{server['name']}:{kind}:{part['name']}", part["level"]
                weak = f"{place} weak"
                if level in {"bad", "warn"} and not part.get("quiet"):
                    what = [part["why"], part.get("said"), part.get("model"), f"일련번호 {part['serial']}" if part.get("serial") else ""]
                    title = f"{server['label']} 부품 고장: {part['name']}" if level == "bad" else f"{server['label']} 부품 이상 징후: {part['name']}"
                    found.bad.append(Problem("part.failed", place if level == "bad" else weak, title, " · ".join(filter(None, what)), server=server["name"]))
                if level not in {"bad", "unknown"}:
                    found.good.add(f"part.failed:{place}")
                    if level != "warn" or part.get("quiet"):
                        found.good.add(f"part.failed:{weak}")
    return found


DISKS_SILENT = Problem("disk.full", "?", "저장소 응답 없음", "연결된 저장소(NFS 등)가 응답하지 않아 남은 공간을 확인하지 못하고 있습니다.")


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


def is_urgent(key: str) -> bool:
    kind, _, place = key.partition(":")
    if kind == "cluster.problem":  # As urgent as it is there: behind the id of the cluster stands its own key.
        return is_urgent(place.partition(":")[2])
    return key == DISKS_SILENT.key or place.endswith(" severe") or (kind in URGENT and not place.endswith(" weak"))


# Of these only the worst is urgent.
CAN_BE_URGENT = URGENT | {"gpu.hot", "disk.full", "rack.power", "cluster.problem"}


def happens_once(key: str) -> bool:
    """Whether it is over as soon as it happened, so that nobody ever solves it."""
    kind, _, place = key.partition(":")
    return happens_once(place.partition(":")[2]) if kind == "cluster.problem" else kind in ONCE


def _load(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


_UNSAVED: set[Path] = set()


def _save(path: Path, data: dict[str, Any]) -> bool:
    """False on a disk that is full or read-only. People have to hear of just that, so everything goes on with what is in memory."""
    temporary = path.with_suffix(".tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        handle = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            stream.write(json.dumps(data, ensure_ascii=False))  # json.dump() takes ten times as long.
            stream.flush()
            os.fsync(stream.fileno())  # See own_files.py. This one changes all the time, so a power failure would mostly find it empty.
        os.replace(temporary, path)
    except OSError as exc:
        if path not in _UNSAVED:
            log.warning("Could not write %s: %s. After a restart some messages may come again.", path, exc)
        _UNSAVED.add(path)
        return False
    _UNSAVED.discard(path)
    return True


def server_zone(root: str = "") -> ZoneInfo | None:
    """Return the time zone of the server. A container has its own, usually UTC."""
    try:
        name = os.readlink(f"{root}/etc/localtime").split("zoneinfo/", 1)[1]
        with open(f"{root}/usr/share/zoneinfo/{name}", "rb") as stream:
            return ZoneInfo.from_file(stream, key=name)
    except (OSError, IndexError, ValueError):
        pass
    try:
        with open(f"{root}/etc/localtime", "rb") as stream:
            return ZoneInfo.from_file(stream)
    except (OSError, ValueError):
        return None


def span_text(seconds: float) -> str:
    minutes = max(int(seconds // 60), 1)
    days, minutes = divmod(minutes, 1440)
    hours, minutes = divmod(minutes, 60)
    if days:
        return f"{days}일 {hours}시간" if hours else f"{days}일"
    if hours:
        return f"{hours}시간 {minutes}분" if minutes else f"{hours}시간"
    return f"{minutes}분"


class Retry:
    """Decides when to try again after a failure, and keeps the outcome for the settings screen."""

    def __init__(self, path: Path | None = None) -> None:
        """path: where it keeps what is known about each way, so that a restart forgets nothing of that."""
        self.path = path
        self.known: dict[str, dict[str, Any]] = ways.checked(_load(path)) if path else {}
        self._knowing = threading.RLock()
        self._waits: dict[str, tuple[int, float]] = {}
        self.last: dict[str, dict[str, Any]] = {}
        self.failing: dict[str, float] = {}  # Since when nothing got out this way. Only for messages that are tried again until they do.
        self.no_way: dict[str, type[messages.NoWay]] = {}  # Those whose last failure would have been the same for everybody, and what it was.
        self.on_the_way: dict[str, threading.Thread] = {}  # What a way has not answered yet. Until then nothing else goes there, so that everything arrives once and in its order.
        self.changed: dict[str, int] = {}  # How often somebody changed the settings of a way.
        self._lock = threading.Condition()

    def keep(self, name: str, **about: Any) -> None:
        """What is known about a way from now on."""
        with self._knowing:
            if ways.is_way(name):
                row = {**self.known.get(name, {}), **about}
                self._know({**self.known, name: {key: value for key, value in row.items() if value is not None}})

    def _know(self, known: dict[str, dict[str, Any]]) -> None:
        with self._knowing:
            if known != self.known:
                self.known = known
                if self.path:
                    _save(self.path, {"ways": known})

    def leaves(self, name: str, thread: threading.Thread) -> bool:
        with self._lock:
            return self.on_the_way.setdefault(name, thread) is thread

    def arrived(self, name: str, thread: threading.Thread) -> None:
        with self._lock:
            if self.on_the_way.get(name) is thread:
                del self.on_the_way[name]
                self._lock.notify_all()

    def wait_for(self, name: str) -> None:
        """Until the message is out that is on this way now. Not with join(): its thread may not have started yet, or never will, see Watcher._beside."""
        with self._lock:
            before = self.on_the_way.get(name)
            self._lock.wait_for(lambda: before is None or self.on_the_way.get(name) is not before)

    def record(self, name: str, now: float, error: str = "") -> None:
        self.last[name] = {"time": now, "ok": not error, "detail": error}
        if not error:
            self.failing.pop(name, None)
            self._waits.pop(name, None)
            self.keep(name, sent=now, look=None, raised=None)

    def ready(self, name: str, now: float) -> bool:
        return name not in self.on_the_way and now >= self._waits.get(name, (0, 0.0))[1]

    def note(self, name: str, now: float, error: str = "") -> None:
        self.record(name, now, error)
        self.no_way.pop(name, None)
        if not error:
            self._waits.pop(name, None)
            return
        self.failing.setdefault(name, now)
        count = self._waits.get(name, (0, 0.0))[0]
        self._waits[name] = (count + 1, now + RETRY_AFTER[min(count, len(RETRY_AFTER) - 1)])
        if not count:
            log.warning("Could not send a message (%s): %s", name, error)

    def has_no_more(self, name: str, now: float) -> bool:
        """Whether nothing is tried again on this way: what it had to tell is over, or was a drill."""
        last = self.last.get(name)
        # Without a turn of its own it is tried at once, see works().
        turn = self._waits.get(name, (0, 0.0))[1] or (last["time"] + RETRY_AFTER[-1] if last else 0.0)
        return name not in self.on_the_way and now >= turn + TURN_IS_OVER

    def shows(self, name: str) -> bool:
        """Whether a look without a message shows when it works again. What went wrong with an address of somebody it does not."""
        return self.no_way.get(name, messages.NoSender) is not messages.NoSender

    def is_back(self, names: Iterable[str]) -> None:
        """Their server lets us in. What went wrong with that before is over."""
        for name in [name for name in names if self.shows(name)]:
            for about in (self.no_way, self.failing, self.last, self._waits):
                about.pop(name, None)

    def partly(self, name: str, now: float, error: str) -> None:
        """Some of the addresses were refused. The others have it, so the way itself works."""
        self.works(name)
        self.record(name, now, error)
        self.last[name]["partly"] = True
        self.keep(name, sent=now, look=None, raised=None)

    def start_over(self, changed: list[str]) -> None:
        """New settings are tried at once, and what went wrong with the old ones says nothing about them."""
        self._waits.clear()
        for name in changed:
            for about in (self.last, self.failing, self.no_way):
                about.pop(name, None)
            self.changed[name] = self.changed.get(name, 0) + 1
            with self._lock:
                self.on_the_way.pop(name, None)
                self._lock.notify_all()
        with self._knowing:
            self._know({name: {"raised": True} if name in changed else row for name, row in self.known.items() if name not in changed or row.get("raised")})

    def set_back(self, now: float, by: float) -> None:
        """See ProblemBook.set_back."""
        self._waits = {name: (count, until - by) for name, (count, until) in list(self._waits.items())}
        self.failing = {name: since - by if since > now else since for name, since in list(self.failing.items())}
        self.last = {name: {**last, "time": min(last["time"], now)} for name, last in list(self.last.items())}
        self._move(lambda value: value - by if value > now else value)

    def _move(self, right: Callable[[float], float]) -> None:
        with self._knowing:
            self._know({name: ways.moved(row, right) for name, row in self.known.items()})

    def go_on(self, after: float, by: float) -> None:
        """See ProblemBook.go_on. All but what the file knew is from after the start."""
        self._move(lambda value: value + by if value >= after else value)
        self.failing = {name: since + by for name, since in list(self.failing.items())}
        self.last = {name: {**last, "time": last["time"] + by} for name, last in list(self.last.items())}

    def works(self, name: str) -> None:
        """Something got out again after a while. What held it up may have held up the others, so they are tried at once."""
        if self.failing.pop(name, None) is not None:
            self._waits.clear()


# ---------------------------------------------------------------------------
# Problems of the cluster
# ---------------------------------------------------------------------------


def _base(key: str) -> str:
    """A disk that shows signs, failed or is almost full has a key for each. For whoever looks after it they are one thing."""
    return key.removesuffix(" weak").removesuffix(" severe")


def _worse(key: str) -> str:
    """What the same thing is called once it gets worse."""
    return _base(key) if key.endswith(" weak") else f"{key} severe"


Row = tuple[str, dict[str, Any]]


def things(rows: Iterable[Row]) -> list[list[Row]]:
    """Put together what is one thing for people: a disk that showed signs and then failed, at the same time. The worst stands first in each. rows: (key, something with since and ended)."""
    known: dict[str, list[list[Row]]] = {}
    for key, row in sorted(rows, key=lambda row: row[1]["since"]):
        same = known.setdefault(_base(key), [])
        # They come in the order of their beginning, so what has ended before this one began is another time.
        if same and any(row["since"] <= (other.get("ended") or row["since"]) for _key, other in same[-1]):
            same[-1].append((key, row))
        else:
            same.append([(key, row)])
    found = [sorted(group, key=lambda row: (row[0].endswith(" weak"), not row[0].endswith(" severe"))) for same in known.values() for group in same]
    return sorted(found, key=lambda group: min(row["since"] for _key, row in group))


def as_one(rows: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """The rows of ProblemBook.history() with every thing only once: as bad as it was, from its first sign to its last. For whoever counts problems or adds up their time."""
    found = []
    for group in things((f"{row['kind']}:{row['place']}", row) for row in rows):
        ends = [row["ended"] for _key, row in group]
        found.append({**group[0][1], "since": min(row["since"] for _key, row in group), "ended": None if None in ends else max(ends)})
    return found


class ProblemBook:
    """Remembers every problem from its first sign until people were told that it is over.

    It is opened once it lasted for long enough, and from then on only two things end it: a look that says that all is well ("good"), or that
    there is nothing to look at any more ("gone"). While nobody can tell, it goes on. "told" holds the ways on which people heard of its
    start and not yet of its end, "missed" those that could not be reached when it started, "earlier" those that heard of a step before the one
    that it is at now, and "held" those that hear in the morning that it happened.

    Whoever does not take it is told once more, and then somebody else. "freed" is since when it waits for somebody, where that is later than
    the message about it: after a pause, after somebody let go of it, or after a time in which nobody watched. "waited" is when the first time was over.
    """

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.RLock()  # Somebody can take a problem on the settings screen while the watcher looks.
        self._saving = threading.Lock()  # One at a time. A disk that hangs must not hold up those who only read.
        self.hushed: Callable[[float], Callable[[str], bool]] = lambda _now: lambda _server: False  # For which servers nobody wants messages, see care.py.
        data = _load(path)
        self.items: dict[str, dict[str, Any]] = dict(data.get("problems") or {})
        self.seen: set[str] = set(data.get("seen") or [])
        self.past: list[dict[str, Any]] = data.get("past") or []  # What is over, the newest at the end. Nobody is told about these any more.
        reminded = data.get("reminded")
        self.reminded: dict[str, str] = reminded if isinstance(reminded, dict) else {}  # Way -> the last day on which nothing was left to say in the morning.
        for item in self.items.values():  # Older versions know neither, and somebody may have changed the file by hand.
            if not isinstance(item.get("taken"), dict) or not isinstance(item["taken"].get("by"), str) or not isinstance(item["taken"].get("since"), (int, float)):
                item.pop("taken", None)
            for name in ("heard", "again", "knows"):
                if not isinstance(item.get(name), dict):
                    item.pop(name, None)
            for name in ("freed", "waited"):
                if not isinstance(item.get(name), (int, float)):
                    item.pop(name, None)
            for name, inside in (("missed", str), ("earlier", str), ("held", str), ("before", dict), ("servers", str)):
                if not isinstance(item.get(name), list) or not all(isinstance(one, inside) for one in item[name]):
                    item.pop(name, None)
        for row in (*(one for item in self.items.values() for one in (item, *item.get("before", ()))), *(row for row in self.past if isinstance(row, dict))):
            row["story"] = care.checked_story(row.get("story"))
        # Signs from before a restart are too old to count on. Real problems show again.
        for key in [key for key, item in self.items.items() if not item.get("opened")]:
            self._let_go(key)
        self._ended: dict[str, float] = {}
        self._first = 0.0  # When it looked for the first time since the start,
        self._looked = 0.0  # and for the last time.
        self._saved = ""
        self.clock: Callable[[], float] = time.time
        self.called: Callable[[str], str] = lambda who: who  # What a person calls a place that somebody added, see ways.py. The story of a problem stays when the place is gone.

    def save(self) -> None:
        with self._saving:
            with self._lock:
                text = json.dumps({"problems": self.items, "seen": sorted(self.seen), "past": self.past, "reminded": self.reminded})
            if text != self._saved and _save(self.path, json.loads(text)):
                self._saved = text

    def update(self, found: Findings, now: float) -> None:
        with self._lock:
            self._update(found, now)

    def _update(self, found: Findings, now: float) -> None:
        # Only the time in which it looked counts. After a look that hung for long, or a sleep, a sign is as good as before.
        looked, self._looked, self._first = self._looked, now, self._first or now
        for key in [key for key, item in self.items.items() if not item["opened"] and looked - item["seen"] > SIGN_KEPT]:
            self._let_go(key)
        for problem in found.bad:
            item = self.items.get(problem.key)
            if item and item.get("closed") and now - item["closed"] <= UNSTEADY_WITHIN:  # Its end was not told yet, and now it goes on.
                item["back"] = now  # Not every way: whoever heard of its end hears of it again only when it lasts, like the first time.
                self._wait_anew(item, now)
                self.past = [row for row in self.past if (row["kind"], row["place"], row["since"]) != (problem.kind, problem.place, item["since"])]
            about = {"title": problem.title, "detail": problem.detail, "server": problem.server, "servers": [*problem.servers], "once": happens_once(problem.key), "seen": now, "ended": None, "closed": None}
            if not item or item.get("closed") and now - item["closed"] > UNSTEADY_WITHIN:
                item = self.items[problem.key] = self._begun(problem, now, item) | about
                if item.get("taken"):
                    self._step(problem.key, item, "taken", now, item["taken"]["by"])
            if problem.step is not None and problem.step != item.setdefault("step", problem.step):
                item.update(step=problem.step, earlier=sorted({*item["told"], *item.get("earlier", ())}), told=[])
                for name in ("again", "waited"):
                    item.pop(name, None)
            if problem.kind == "cluster.problem" and problem.cared is not False:
                self._wait_anew(item, now)
            item.update(about)
            item.pop("how", None)
            if not item["opened"] and now - item["since"] >= START_AFTER_KIND.get(problem.kind, START_AFTER):
                item["opened"] = now
                self._step(problem.key, item, "noticed", now)
                item["unsteady"] = now - self._ended.get(problem.key, 0) < UNSTEADY_WITHIN
        bad = {problem.key for problem in found.bad}
        for key, item in list(self.items.items()):
            if key not in bad:
                self._not_bad(key, item, "good" if key in found.good else "gone" if key in found.gone or item["kind"] not in PROBLEMS else "", now)  # A newer version knew more kinds. Here no look ever ends them.
        # When the power comes back, a thousand can end at once. The ledger comes once a minute, and has to see how each of them ended.
        late = len(self.past) - MOST_REMEMBERED
        self.past = [row for place, row in enumerate(self.past) if now - row["ended"] < (REMEMBER if place >= late else UNSTEADY_WITHIN)]

    def _begun(self, problem: Problem, now: float, before: dict[str, Any] | None) -> dict[str, Any]:
        """A new problem. before: it was there some time ago, and a way that does not work has still to hear that it was over."""
        taken = next((item["taken"] for key, item in self.items.items() if item.get("taken") and _base(key) == _base(problem.key)), None)
        waiting = [*before.pop("before", ()), before] if before else []
        return {"kind": problem.kind, "since": problem.since or now, "opened": None, "told": [], **({"taken": taken} if taken else {}), **({"before": waiting} if waiting else {})}

    def _let_go(self, key: str) -> None:
        """Forget a first sign, or what everybody was told of. The time before it may still wait to be told."""
        waiting = self.items.pop(key).get("before") or []
        if waiting:
            self.items[key] = {**waiting[-1], **({"before": waiting[:-1]} if waiting[1:] else {})}

    def _not_bad(self, key: str, item: dict[str, Any], says: str, now: float) -> None:
        """says: "good" or "gone", "" when nobody can tell."""
        if item.get("closed"):
            return
        if not item["opened"]:
            if says:
                self._let_go(key)
            return
        if says:
            item["seen"] = now
            item["ended"] = item.get("ended") or now
            if says == "good":
                item.pop("how", None)
            elif item["ended"] == now:
                item["how"] = "gone"
        elif not item.get("ended"):
            # No look knows its server or its disk any more. After a start the slow ones need a while.
            if now - item["seen"] <= GIVEN_UP_AFTER or now - self._first <= FORGET_AFTER:
                return
            item.update(ended=now - END_AFTER, how="unknown")
        elif now - item["ended"] < END_AFTER_UNSTEADY:
            return  # All was well the last time that anybody could tell. If that stays the last word, it counts.
        # What was taken out does not come and go any more.
        if now - item["ended"] >= (END_AFTER_UNSTEADY if item.get("unsteady") and says != "gone" else END_AFTER):
            item["closed"] = now
            for name in ("taken", "knows"):
                item.pop(name, None)
            if happens_once(key):
                item["told"] = []  # Whoever could not be reached still hears of it.
            self._ended[key] = now
            self.past = [*self.past, {**self._row(key, item, item["ended"]), "story": item.get("story") or []}]

    def rename(self, old: str, new: str) -> None:
        """A switch or a UPS is called differently from now on. What people know of its problems stays, and so does whoever takes care of them. old, new: like "gear:sw1"; the place of a problem begins with the name."""
        was, called = old.partition(":")[2], new.partition(":")[2]
        with self._lock:
            for key in [key for key, item in self.items.items() if item.get("server") == old]:
                item, (kind, _, place) = self.items.pop(key), key.partition(":")
                for one in (item, *item.get("before", ())):
                    one["server"] = new
                self.items[f"{kind}:{called}{place.removeprefix(was)}"] = item
            for row in self.past:
                if row.get("server") == old:
                    row.update(server=new, place=f"{called}{row['place'].removeprefix(was)}")

    def newest(self) -> float:
        """The latest time that is written down here."""
        with self._lock:
            return max((item["seen"] for item in self.items.values()), default=0.0)

    def set_back(self, now: float, by: float) -> None:
        """The clock was wrong until now, and showed a later time. Whatever lies in the future was written down with it."""
        self._move(lambda value: value - by if isinstance(value, (int, float)) and value > now else value)

    def _move(self, right: Callable[[Any], Any]) -> None:
        """right: what a time should have been."""
        with self._lock:
            rows = [one for item in self.items.values() for one in (item, *item.get("before", ()))]
            for row in (*rows, *self.past):
                row["since"] = right(row["since"])
                row.update({name: max(right(row[name]), row["since"]) for name in ("opened", "seen", "ended", "closed", "back", "freed", "waited") if row.get(name)})
                if row.get("story"):
                    row["story"] = [self._moved(step, right) for step in row["story"]]
            for row in rows:
                row.update({name: {**row[name], "since": right(row[name].get("since"))} for name in ("taken",) if row.get(name)})
                row.update({name: {way: right(when) for way, when in row[name].items()} for name in ("heard", "again") if row.get(name)})
            self._ended = {key: right(when) for key, when in self._ended.items()}
            self._first, self._looked = right(self._first), right(self._looked)

    @staticmethod
    def _moved(step: dict[str, Any], right: Callable[[Any], Any]) -> dict[str, Any]:
        """The end of a pause was reckoned by the clock of the moment in which somebody wrote it down. That may have been long before the problem, and then it is right."""
        moved = {**step, "time": right(step["time"])}
        if "until" in step:
            written = step.get("written", step["time"])  # Older versions did not note it.
            moved.update(until=step["until"] + right(written) - written, written=right(written))
        return moved

    def go_on(self, after: float, by: float) -> None:
        """The clock was behind until now, and has just been put right. Nobody watched in the time that it left out, so what has begun or ended since the start (after) did so later than it says here, and is no older for that."""
        with self._lock:
            begun = [(row, row["since"]) for row in (*self.items.values(), *self.past) if row["since"] >= after and row.get("opened", True)]
            self._move(lambda value: value + by if isinstance(value, (int, float)) and value >= after else value)
            for row, since in begun:
                row["was"] = since  # The ledger has it under this time already.

    def nobody_watched(self, until: float, by: float) -> None:
        """So long nobody watched, from then on. In that time nobody could take anything here either, so it does not count."""
        with self._lock:
            for item in self.items.values():
                if self._goes_on(item):
                    since = max(self._first_told(item), *(item.get("again") or {}).values(), item.get("freed", 0), item.get("waited", 0))
                    if since <= until:
                        item["freed"] = since + by

    @staticmethod
    def _wait_anew(item: dict[str, Any], now: float) -> None:
        item["freed"] = now
        item.pop("waited", None)

    @staticmethod
    def _row(key: str, item: dict[str, Any], ended: float | None = None) -> dict[str, Any]:
        return {"kind": item["kind"], "place": key.split(":", 1)[1], "server": item.get("server") or "", "title": item["title"], "detail": item["detail"], "since": item["since"], "ended": ended, **({"was": item["was"]} if "was" in item else {}), **({"servers": [*item["servers"]]} if item.get("servers") else {}), **({"how": item["how"]} if ended is not None and item.get("how") else {})}

    def history(self, at_once: bool = False) -> list[dict[str, Any]]:
        """Every problem of the last days, those that go on as well. What goes on has not ended.

        It goes on until nobody expects it to come back any more. at_once: only until the last look, as on the screens.
        """
        with self._lock:
            past = ({name: value for name, value in row.items() if name != "story"} for row in self.past)
            return [*past, *(self._row(key, item, item.get("ended") if at_once else None) for key, item in self.items.items() if item["opened"] and not item.get("closed"))]

    def _step(self, key: str, item: dict[str, Any], what: str, now: float, who: str = "", **more: Any) -> None:
        """What people did about a problem, and what they were told. It stays with the problem, for the report about it (incident.py)."""
        story = item.setdefault("story", [])
        story.append({"time": now, "what": what, "who": self.called(who), **more})
        del story[1:-care.LONGEST_STORY]
        if item.get("closed"):  # Told after the end. Read from the file, the two are not the same list.
            place = key.split(":", 1)[1]
            for row in self.past:
                if row["place"] == place and row["since"] == item["since"] and row["kind"] == item["kind"]:
                    row["story"] = story

    def stories(self) -> list[dict[str, Any]]:
        """What people did about every problem of the last days."""
        with self._lock:
            rows = [(row["kind"], row["place"], row["since"], row.get("story")) for row in self.past]
            rows += [(item["kind"], key.split(":", 1)[1], item["since"], item.get("story")) for key, item in self.items.items() if item["opened"] and not item.get("closed")]
            return [{"kind": kind, "place": place, "since": since, "story": [dict(step) for step in story]} for kind, place, since, story in rows if story]

    def note_pauses(self, pauses: list[dict[str, Any]], now: float) -> None:
        """Which pause covered which problem. One that somebody ended early did not last as long as it was meant to."""
        known, covers = {pause["id"]: pause for pause in pauses}, [(pause, care.covers(pause)) for pause in pauses]
        with self._lock:
            quiet = self._quiet(now)
            for key, item in self.items.items():
                if not item["opened"] or item.get("ended"):
                    continue
                if quiet(item):
                    self._wait_anew(item, now)
                noted = [step for step in item.get("story") or [] if step["what"] == "paused"]
                for step in noted:
                    if step["pause"] in known:  # The clock may have been put right.
                        step.update(until=known[step["pause"]]["until"], written=known[step["pause"]]["since"])
                    elif step["until"] > now:
                        step.update(until=now, written=now)
                for pause, mine in covers:
                    if all(map(mine, item.get("servers") or [item.get("server") or ""])) and all(step["pause"] != pause["id"] for step in noted):
                        planned = {"plan": pause["plan"]} if "plan" in pause else {}
                        self._step(key, item, "paused", max(pause["since"], item["since"]), pause["by"], until=pause["until"], written=pause["since"], pause=pause["id"], **planned)

    def _quiet(self, now: float) -> Callable[[dict[str, Any]], bool]:
        """Tells for a problem whether nobody wants to hear of it now. One of several servers is told as long as one of them is not left out."""
        hushed = self.hushed(now)
        return lambda item: all(map(hushed, item.get("servers") or [item.get("server") or ""]))

    def calling(self, now: float) -> set[str]:
        """The keys of what goes on and calls somebody. As on the overview: what is paused, or was the first sign of what is worse by now, calls nobody. While something only begins to get worse, the milder one counts."""
        with self._lock:
            quiet = self._quiet(now)
            return {key for key, _item in without_milder((key, item) for key, item in self.items.items() if self._goes_on(item) and not quiet(item))}

    def of_others(self, kinds: set[str], there: set[str]) -> set[str]:
        """The problems of these kinds whose server is not among those that are there. It left, so nobody has to look after it."""
        return {key for key in list(self.items) if key.split(":", 1)[0] in kinds and key.split(":", 1)[1] not in there}

    def news(self, channel: str, kinds: Iterable[str], now: float, urgent: bool = False, leave: Iterable[str] = (), night: bool = False) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """Return the problems whose start, and those whose end, should be told through this channel now. urgent: nothing else is wanted there. leave: the keys of those whose start is not for this channel now. night: neither the start nor the end of what is not urgent is told now. What is over in the morning was not worth a message, unless it is of the kind that only happens: that is kept for the morning.

        A thing that got worse is told once, as bad as it is. An end stands for everything in its "items". "late": this channel never heard of
        its start. "now": how it goes on, when only the worst of it is over.
        """
        with self._lock:
            if night and not urgent:
                self._hold(channel, kinds, now, leave)
            return self._started(channel, kinds, now, urgent or night, leave), self._over(channel, now, night)

    def _hold(self, channel: str, kinds: Iterable[str], now: float, leave: Iterable[str]) -> None:
        quiet = self._quiet(now)
        for key, item in self.items.items():
            if self._goes_on(item) and happens_once(key) and not is_urgent(key) and item["kind"] in kinds and key not in leave and not {channel} & {*item["told"], *item.get("held", ())} and not quiet(item):
                item["held"] = [*item.get("held", ()), channel]

    def _started(self, channel: str, kinds: Iterable[str], now: float, urgent: bool, leave: Iterable[str]) -> list[dict[str, Any]]:
        quiet = self._quiet(now)
        going_on = {key: item for key, item in self.items.items() if item["opened"] and not item.get("ended")}
        lasts = lambda item: now - item.get("back", 0) >= START_AFTER_KIND.get(item["kind"], START_AFTER)  # noqa: E731
        wanted = {key for key, item in going_on.items() if item["kind"] in kinds and key not in leave and (not urgent or is_urgent(key)) and lasts(item) and not quiet(item)}
        found = []
        # What was told before planned work and is still there after it is told once more. Else no message would seem to say that it was mended.
        left = lambda item: not item.get("once") and self._plan_over(item, channel, now)  # noqa: E731
        for key in (key for key in going_on if key in wanted and (channel not in going_on[key]["told"] or left(going_on[key]))):
            item, worse = going_on[key], going_on.get(_worse(key))
            if worse and channel in worse["told"]:  # Whoever heard the worst knows this as well.
                if channel in item["told"]:
                    item.setdefault("heard", {})[channel] = now
                else:
                    item["told"].append(channel)
            elif not worse or _worse(key) not in wanted:
                found.append(item)
        if not urgent:
            found += [one for item in self.items.values() for one in (*item.get("before", ()), item) if one.get("ended") and channel in one.get("held", ()) and one["kind"] in kinds and not quiet(one)]
        fresh = any(not item["opened"] and now - item["seen"] <= 2 * INTERVAL for item in self.items.values())
        return [] if found and fresh and now - min(item["opened"] for item in found) < SHARE_WAIT else found

    @staticmethod
    def _plan_over(item: dict[str, Any], channel: str, now: float) -> dict[str, Any] | None:
        """The planned work that covered this problem and is over, while this way has not heard since then that it is still there."""
        heard = (item.get("heard") or {}).get(channel)
        heard = heard if isinstance(heard, (int, float)) else 0.0
        return next((step for step in reversed(item.get("story") or []) if isinstance(step.get("plan"), str) and heard < step["until"] <= now), None)

    def after_a_plan(self, items: list[dict[str, Any]], channel: str, now: float) -> tuple[list[dict[str, Any]], str]:
        """Those that planned work has left behind, and what that was called. They get a message of their own."""
        found: dict[str, tuple[list[dict[str, Any]], str]] = {}
        for item in items:
            if not item.get("once") and (step := self._plan_over(item, channel, now)):
                found.setdefault(step["pause"], ([], step["plan"]))[0].append(item)
        return next(iter(found.values()), ([], ""))

    def _over(self, channel: str, now: float, night: bool) -> list[dict[str, Any]]:
        quiet, rows = self._quiet(now), []
        mine = {key: item for key, item in self.items.items() if self._was_told(item, channel) or channel in item.get("missed", ())}
        still_ending = {_base(key) for key, item in mine.items() if item.get("ended") and not item.get("closed")}
        for key, item in mine.items():
            rows += [(key, one) for one in item.get("before", ())]
            # When a thing gets well, each of its problems ends in its own time. They wait for the last one.
            if item.get("closed") and _base(key) not in still_ending and not self._goes_on(mine.get(_worse(key))):
                rows.append((key, item))
        rows = [(key, one) for key, one in rows if self._was_told(one, channel) or channel in one.get("missed", ()) and not quiet(one)]
        found, going_on = [], {}
        for key, item in self.items.items():
            if self._goes_on(item):
                going_on.setdefault(_base(key), []).append(item)
        for group in things(rows):
            (key, worst), *_milder = group
            if night and not is_urgent(key):
                continue
            left = [item for item in going_on.get(_base(key), ()) if item["since"] <= worst["ended"]]
            found.append({**worst, "items": [one for _key, one in group], "late": not self._was_told(worst, channel), "now": left[0]["title"] if left else ""})
        ending = any(item.get("ended") and not item.get("closed") for item in self.items.values())
        return [] if found and ending and now - min(row["closed"] for row in found) < SHARE_WAIT else found

    @staticmethod
    def _goes_on(item: dict[str, Any] | None) -> bool:
        return bool(item and item["opened"] and not item.get("ended"))

    @staticmethod
    def _was_told(item: dict[str, Any], channel: str) -> bool:
        """Whoever heard of an earlier step hears the end as well."""
        return channel in item["told"] or channel in item.get("earlier", ())

    def told(self, items: list[dict[str, Any]], channel: str, now: float) -> None:
        with self._lock:
            for item in items:
                # What planned work left behind is told twice. And nobody waits for the end of what only happened.
                if channel not in item["told"] and not (item.get("closed") and item.get("once")):
                    item["told"].append(channel)
                item.setdefault("heard", {})[channel] = now
                for name in ("again", "knows"):
                    item.get(name, {}).pop(channel, None)
                self._heard(item, channel)
            self._note_told(items, "told", channel, now)
        self.save()  # The next way may hang for half a minute. If D-aquila is restarted meanwhile, nobody has to hear the same again.

    def unheeded(self, channel: str, kinds: Iterable[str], after: float, now: float) -> list[dict[str, Any]]:
        """What is urgent and still goes on, was told through this channel so many seconds ago and not once more since then, and nobody took."""
        return self._due(kinds, now, lambda item: self._told_at(item, channel) + after if channel in item["told"] and channel not in item.get("again", ()) else None, after)

    def note_waited(self, kinds: Iterable[str], after: float, now: float) -> None:
        """Write down for which problems the first time is over, whether or not any way got that out."""
        for item in self._due(kinds, now, lambda item: None if item.get("again") or item.get("waited") else self._first_told(item) + after, after):
            item["waited"] = now

    def for_next(self, kinds: Iterable[str], after: float, now: float, leave: Iterable[str] = ()) -> list[dict[str, Any]]:
        """The same for the next person: so many seconds after the others were told once more, or should have been if no way worked. leave: the keys of those that are not for them now."""
        def when(item: dict[str, Any]) -> float | None:
            since = min((item.get("again") or {}).values(), default=item.get("waited"))
            return None if hears.NEXT in item["told"] or since is None else since + after

        return self._due(kinds, now, when, after, leave)

    def _first_told(self, item: dict[str, Any]) -> float:
        """When the first of the usual ways heard of it, or could have if any worked."""
        return min((self._told_at(item, name) for name in item["told"] if name != hears.NEXT), default=max(item["opened"], item.get("back", 0)))

    def _due(self, kinds: Iterable[str], now: float, when: Callable[[dict[str, Any]], float | None], after: float, leave: Iterable[str] = ()) -> list[dict[str, Any]]:
        with self._lock:
            quiet, due = self._quiet(now), []
            for key, item in without_milder((key, item) for key, item in self.items.items() if self._goes_on(item)):
                # Right after a start nothing was looked at yet. It may have ended while this server was off.
                if now - item["seen"] > SEEN_LATELY or item["seen"] < self._first:
                    continue
                if item["kind"] in kinds and key not in leave and is_urgent(key) and not item.get("taken") and not quiet(item) and (at := when(item)) is not None:
                    # Whoever let go of it may have done so for somebody else, who gets the same time.
                    due.append((max(at, item.get("freed", 0) + after), item))
        if not any(at <= now for at, _item in due):
            return []
        return sorted((item for at, item in due if at <= now + hears.TOGETHER), key=lambda item: item["since"])

    def told_again(self, items: list[dict[str, Any]], channel: str, now: float) -> None:
        with self._lock:
            for item in self._with_milder(items):
                if channel in item["told"]:
                    item.setdefault("again", {})[channel] = now
                    item.get("knows", {}).pop(channel, None)  # It says that nobody has it.
            self._note_told(items, "again", channel, now)
        self.save()

    def told_to_next(self, items: list[dict[str, Any]], who: str, now: float) -> None:
        with self._lock:
            for item in self._with_milder(items):
                if hears.NEXT not in item["told"]:
                    item["told"].append(hears.NEXT)
                    item.setdefault("heard", {})[hears.NEXT] = now
                    self._heard(item, hears.NEXT)
            self._note_told(items, "next", who, now)
        self.save()

    def another_next(self) -> None:
        """Somebody else is the next person from now on, and heard of nothing yet. Whoever it was before is not in the settings any more."""
        with self._lock:
            for item in (one for item in self.items.values() for one in (item, *item.get("before", ()))):
                item["told"] = [name for name in item["told"] if name != hears.NEXT]
                self._heard(item, hears.NEXT)
                for name in ("heard", "knows"):
                    item.get(name, {}).pop(hears.NEXT, None)
        self.save()

    def newly_taken(self, channel: str, now: float, night: bool) -> dict[str, list[dict[str, Any]]]:
        """Who took what this channel told of, and what. Only while that is news, and only once for the same person. night: as in news()."""
        found: dict[str, list[dict[str, Any]]] = {}
        with self._lock:
            quiet = self._quiet(now)
            for key, item in without_milder((key, item) for key, item in self.items.items() if self._goes_on(item)):
                taken = item.get("taken")
                if not taken or channel not in item["told"] or item.get("knows", {}).get(channel) == taken["by"] or quiet(item) or night and not is_urgent(key):
                    continue
                if hears.TAKES_ALL <= now - taken["since"] < hears.TAKEN_IS_NEWS:
                    found.setdefault(taken["by"], []).append(item)
        return found

    def newly_freed(self, channel: str, now: float, night: bool) -> dict[str, list[dict[str, Any]]]:
        """Of whom this channel told that they look after something, and they do not any more. Otherwise everybody goes on believing it."""
        found: dict[str, list[dict[str, Any]]] = {}
        with self._lock:
            quiet = self._quiet(now)
            for key, item in without_milder((key, item) for key, item in self.items.items() if self._goes_on(item)):
                by = item.get("knows", {}).get(channel)
                if by and not item.get("taken") and channel in item["told"] and not quiet(item) and (not night or is_urgent(key)) and hears.TAKES_ALL <= now - item.get("freed", 0) < hears.TAKEN_IS_NEWS:
                    found.setdefault(by, []).append(item)
        return found

    def told_who(self, items: list[dict[str, Any]], channel: str, by: str) -> None:
        """by: "" when nobody has it any more."""
        with self._lock:
            for item in self._with_milder(items):
                if by:
                    item.setdefault("knows", {})[channel] = by
                else:
                    item.get("knows", {}).pop(channel, None)
        self.save()

    def report_of(self, item: dict[str, Any]) -> str:
        """The report about this problem, one of the "items" of news(). "" when it has none here."""
        with self._lock:
            return next((care.report_id(item["kind"], key.split(":", 1)[1], item["since"]) for key, one in self.items.items() if any(item is each for each in (one, *one.get("before", ())))), "")

    def _with_milder(self, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """With the worst of a thing people heard of the rest."""
        told = {id(item) for item in items}
        same = {_base(key) for key, item in self.items.items() if id(item) in told}
        return [item for key, item in self.items.items() if id(item) in told or _base(key) in same and self._goes_on(item)]

    @staticmethod
    def _told_at(item: dict[str, Any], channel: str) -> float:
        heard = (item.get("heard") or {}).get(channel)
        return heard if isinstance(heard, (int, float)) else item["opened"]  # An older version did not write it down.

    def told_the_end(self, rows: list[dict[str, Any]], channel: str, now: float, who: str = "") -> None:
        with self._lock:
            items = [item for row in rows for item in row["items"]]
            for item in items:
                item["told"] = [name for name in item["told"] if name != channel]
                self._heard(item, channel)
            self._note_told(items, "told-over", who or channel, now)
        self.save()

    def _note_told(self, items: list[dict[str, Any]], what: str, who: str, now: float) -> None:
        told = {id(item) for item in items}
        for key, item in self.items.items():
            for one in (item, *item.get("before", ())):
                if id(one) in told:
                    self._step(key, one, what, now, who)

    @staticmethod
    def _heard(item: dict[str, Any], channel: str) -> None:
        for where in ("missed", "earlier", "held"):
            left = [name for name in item.pop(where, ()) if name != channel]
            if left:
                item[where] = left

    def not_told(self, items: list[dict[str, Any]], channel: str) -> None:
        """This channel does not work right now. If they are over before it does, they are told late, start and end together."""
        with self._lock:
            for item in items:
                # What is held is kept anyway, and has no end. And a message for which nobody waited may have arrived in this moment.
                if channel not in item["told"] and channel not in item.get("held", ()):
                    item["missed"] = sorted({*item.get("missed", ()), channel})

    def paused(self, now: float) -> int:
        """How many go on of which nobody hears because of a pause."""
        with self._lock:
            quiet = self._quiet(now)
            return len(things((key, item) for key, item in self.items.items() if self._goes_on(item) and quiet(item)))

    def going_on(self, channel: str, now: float, new: Iterable[dict[str, Any]] = ()) -> tuple[int, int, bool]:
        """How many things this channel was told of that go on, how many more there are, and whether one of those is urgent. new: what is told right now counts for neither."""
        with self._lock:
            quiet, own = self._quiet(now), f"aquila.trouble:channel:{channel}"
            here = {key: item for key, item in self.items.items() if item["opened"] and not item.get("closed") and key != own}
            told_now = {id(item) for item in new}
            leave = {_base(key) for key, item in here.items() if id(item) in told_now}
            told = {_base(key) for key, item in here.items() if self._was_told(item, channel)} - leave
            others = {key for key, item in here.items() if _base(key) not in told | leave and not quiet(item)}
            return len(told), len({_base(key) for key in others}), any(map(is_urgent, others))

    def left(self, channel: str, kinds: Iterable[str], morning: float, now: float) -> list[dict[str, Any]]:
        """What this channel told long before this morning, cannot wait, and nobody looks after."""
        quiet = self._quiet(now)
        with self._lock:
            rows = without_milder(
                (key, item) for key, item in self.items.items()
                if item["kind"] in kinds and item["opened"] and not item.get("ended") and is_urgent(key) and channel in item["told"]
                and self._told_at(item, channel) <= morning - REMIND_AFTER and not item.get("taken") and not quiet(item) and now - item.get("again", {}).get(channel, 0) >= JUST_TOLD
            )
        return sorted((item for _key, item in rows), key=lambda item: item["since"])

    def said_in_the_morning(self, channel: str, day: str) -> None:
        with self._lock:  # Two ways can come to an end at the same moment.
            self.reminded = {**self.reminded, channel: day}
        self.save()

    def take(self, key: str, by: str | None, now: float) -> bool:
        """Somebody looks after this problem from now on. None: nobody any more. Whoever was first keeps it. False when it is over."""
        with self._lock:
            if key not in self.items or self.items[key].get("ended"):
                return False
            same = {name: item for name, item in self.items.items() if _base(name) == _base(key) and not item.get("closed")}
            taken = next((item["taken"] for item in same.values() if item.get("taken")), None) or {"by": by, "since": now}
            for name, item in same.items():
                before = (item.pop("taken", None) or {}).get("by")
                if by is not None:
                    item["taken"] = taken
                if by is None and before:
                    self._wait_anew(item, now)
                    item.pop("again", None)  # Who heard of it twice believes by now that somebody looks after it.
                    self._step(name, item, "released", now, before)
                elif by is not None and not before:
                    self._step(name, item, "taken", now, taken["by"])
        self.save()
        return True

    def cared(self, now: float) -> set[str]:
        """The keys of what somebody looks after, or works on: nobody hears of it because of a pause."""
        with self._lock:
            quiet = self._quiet(now)
            return {key for key, item in self.items.items() if self._goes_on(item) and (item.get("taken") or quiet(item))}

    def clean(self, channels: Iterable[str], now: float) -> None:
        """Drop problems that are over once nobody is left to be told. Whoever could not be told of the start hears of both for a day."""
        in_use = set(channels)

        def waits(item: dict[str, Any]) -> bool:
            late = now - item["closed"]
            return bool(in_use & {*item["told"], *item.get("earlier", ())} or in_use & set(item.get("missed", ())) and late < FORGET_AFTER or in_use & set(item.get("held", ())) and late < HELD_FOR)

        with self._lock:
            for key, item in list(self.items.items()):
                if item.get("before"):
                    item["before"] = [one for one in item["before"] if waits(one)]
                if item.get("closed") and not waits(item):
                    self._let_go(key)

    def known(self, kinds: set[str]) -> dict[str, bool]:
        """The remembered problems of these kinds, and whether they are open."""
        with self._lock:
            return {key: bool(item["opened"] and not item.get("closed")) for key, item in self.items.items() if item["kind"] in kinds}

    def ending(self, since: float) -> list[str]:
        """The names of those that look over, while nobody is sure yet, and of those that were not sure at that time. No list showed them then."""
        with self._lock:
            rows = [(item["kind"], key.split(":", 1)[1], item["since"]) for key, item in self.items.items() if item["opened"] and item.get("ended") and not item.get("closed")]
            rows += [(row["kind"], row["place"], row["since"]) for row in self.past if self._ended.get(f"{row['kind']}:{row['place']}", 0) > since]
            return [care.report_id(*row) for row in rows]

    def open_problems(self) -> list[dict[str, Any]]:
        with self._lock:
            return self._shown((key, item) for key, item in self.items.items() if item["opened"] and not item.get("closed"))

    def now(self, now: float | None = None) -> list[dict[str, Any]]:
        """What is wrong at this moment, also what has only just begun. It is sure once it went on for so long that people are told."""
        with self._lock:
            return self._shown(((key, item) for key, item in self.items.items() if not item.get("ended")), now)

    def _shown(self, rows: Iterable[tuple[str, dict[str, Any]]], now: float | None = None) -> list[dict[str, Any]]:
        quiet = self._quiet(self.clock() if now is None else now)
        return [
            {
                "key": key, "report": care.report_id(item["kind"], key.split(":", 1)[1], item["since"]), "kind": item["kind"], "urgent": is_urgent(key), "sure": bool(item["opened"]), "server": item.get("server") or "",
                "title": item["title"], "detail": item["detail"], "since": item["since"], "taken": item.get("taken"), "paused": quiet(item),
                **({"servers": [*item["servers"]]} if item.get("servers") else {}),  # The same trouble on several servers.
            }
            for key, item in sorted(without_milder(rows), key=lambda row: row[1]["since"])
        ]


def without_milder(rows: Iterable[tuple[str, dict[str, Any]]]) -> list[tuple[str, dict[str, Any]]]:
    """A disk that failed also showed signs before, and what is almost full was filling up. People need to see each only once, as bad as it is now."""
    known = dict(rows)
    return [(key, item) for key, item in known.items() if f"{key} severe" not in known and not (key.endswith(" weak") and key.removesuffix(" weak") in known)]


def _several(items: list[dict[str, Any]]) -> str:
    title = items[0]["title"]
    return f"{title} 외 {len(items) - 1}건" if len(items) > 1 else title


class Writer:
    """Puts the messages into words, in the language of whoever gets them."""

    def __init__(self, place: str, zone: ZoneInfo | None = None, note_of: Callable[[str], str] = lambda _server: "") -> None:
        """note_of: the first line of what the people wrote about a server. "" when nobody wrote anything."""
        self.place = place
        self.zone = zone
        self.note_of = note_of
        self.language = "ko"

    def say(self, text: str) -> str:
        return language.say(text, self.language)

    def when(self, seconds: float) -> str:
        return datetime.fromtimestamp(seconds, self.zone).strftime("%Y-%m-%d %H:%M")

    # short: for a phone, where the list is cut and nobody needs to be told how this works.
    def started(self, items: list[dict[str, Any]], others: int, short: bool = False, plan: str = "") -> tuple[str, str]:
        """plan: the planned work that is over and has left these behind."""
        say = self.say
        lines = [say(f"'{plan}' 작업이 끝났지만 장애 {len(items)}건이 남아 있습니다." if plan else f"{self.place}에서 장애 {len(items)}건이 발생했습니다."), ""]
        shown = items[:MOST_ON_A_PHONE] if short else items
        for item in shown:
            lines += [f"- {say(item['title'])}", f"  {say(item['detail'])}", *self._notes(item), f"  {say('시작')}: {self.when(item['since'])}", ""]
        lines += self._more(len(items) - len(shown))
        if others:
            lines += [say(f"전에 알려 드린 장애 {others}건도 아직 이어지고 있습니다."), ""]
        if not short:
            lines += [*([] if all(item.get("once") for item in items) else [say("해결되면 한 번 더 알려 드립니다.")]), self.footer()]
        return f"{say('작업 뒤에 남은 장애' if plan else '장애')}: {say(_several(items))}", "\n".join(lines)

    def ended(self, items: list[dict[str, Any]], others: int, short: bool = False, paused: int = 0, more: int = 0, only_urgent: bool = False) -> tuple[str, str]:
        """others: how many go on that were told in the same way. more: and how many that were not, which are not urgent when only_urgent."""
        say = self.say
        solved, dropped = [item for item in items if not item.get("how")], [item for item in items if item.get("how")]
        shown = [*solved, *dropped][:MOST_ON_A_PHONE if short else None]
        lines = []
        if solved:
            lines += [say(f"{self.place}에서 장애 {len(solved)}건이 해결됐습니다."), ""]
        for item in (item for item in shown if not item.get("how")):
            lines += [*self._over(item), *([f"  {say('지금 상태')}: {say(item['now'])}"] if item.get("now") else []), ""]
        if dropped:
            lines += [say(f"{self.place}에서 장애 {len(dropped)}건의 알림을 끝냅니다. 고쳐졌다는 뜻은 아닙니다."), ""]
        for item in (item for item in shown if item.get("how")):
            why = "대상이 없어졌거나, 다른 알림으로 바뀌었거나, 이제 지켜보지 않는 항목입니다." if item["how"] == "gone" else f"{GIVEN_UP_AFTER // 86400}일 동안 어떤 상태인지 확인하지 못했습니다."
            lines += [*self._over(item), "  " + say(why), ""]
        lines += self._more(len(items) - len(shown))
        if others:
            lines += [say(f"아직 남은 장애가 {others + more}건 있습니다.")]
        elif more:
            lines += [say(f"급한 장애는 모두 끝났습니다. 다른 장애가 {more}건 있습니다." if only_urgent else f"알려 드린 장애는 모두 끝났습니다. 다른 장애가 {more}건 있습니다.")]
        elif not paused:
            lines += [say("지금 남은 장애는 없습니다.")]
        if paused:
            lines += [say(f"알림을 잠시 멈춘 장애가 {paused}건 있습니다.")]
        return f"{say('해결' if solved else '알림 끝')}: {say(_several(solved or dropped))}", "\n".join(lines + ([] if short else [self.footer()]))

    def _over(self, item: dict[str, Any]) -> list[str]:
        say, lasted = self.say, span_text(item["ended"] - item["since"])
        lines = [f"- {say(item['title'])}", "  " + say(f"{self.when(item['since'])}부터 {self.when(item['ended'])}까지, {lasted}")]
        return [*lines, *([f"  {say(item['detail'])}"] if item["detail"] else []), "  " + say("그때 알림을 보내지 못해 이제 알려 드립니다.")] if item.get("late") else lines

    def still(self, items: list[dict[str, Any]], now: float, short: bool = False) -> tuple[str, str]:
        return self._going_on("아직 남은 장애", f"{self.place}에 급한 장애 {len(items)}건이 아직 남아 있습니다.", "'장애' 화면에서 '제가 볼게요'를 누르면 그 장애는 다시 알리지 않습니다.", items, now, short)

    def unheeded(self, items: list[dict[str, Any]], now: float, short: bool = False) -> tuple[str, str]:
        return self._going_on("아직 아무도 맡지 않은 장애", f"{self.place}에서 급한 장애 {len(items)}건이 이어지는데 맡은 사람이 없습니다.", "맡을 수 있으면 '장애' 화면에서 '제가 볼게요'를 누르세요.", items, now, short)

    def for_next(self, items: list[dict[str, Any]], now: float, name: str, short: bool = False) -> tuple[str, str]:
        last = "맡을 수 있으면 '장애' 화면에서 '제가 볼게요'를 누르세요. 해결되면 한 번 더 알려 드립니다."
        return self._going_on("아직 아무도 맡지 않은 장애", f"{self.place}에서 급한 장애 {len(items)}건이 이어지는데 맡은 사람이 없어 {name} 님께 알려 드립니다.", last, items, now, short)

    def taken(self, items: list[dict[str, Any]], by: str) -> tuple[str, str]:
        """Only for phones. The mails have enough to say already."""
        say, shown = self.say, items[:MOST_ON_A_PHONE]
        lines = [say(f"{by} 님이 {self.place}의 장애 {len(items)}건을 보고 있습니다."), ""]
        for item in shown:
            lines += [f"- {say(item['title'])}", f"  {say('시작')}: {self.when(item['since'])}", ""]
        return f"{say(f'{by} 님이 맡음')}: {say(_several(items))}", "\n".join(lines + self._more(len(items) - len(shown)))

    def freed(self, items: list[dict[str, Any]], by: str) -> tuple[str, str]:
        say, shown = self.say, items[:MOST_ON_A_PHONE]
        lines = [say(f"{self.place}의 장애 {len(items)}건을 이제 맡은 사람이 없습니다."), ""]
        for item in shown:
            lines += [f"- {say(item['title'])}", f"  {say('시작')}: {self.when(item['since'])}", ""]
        return f"{say(f'{by} 님이 맡기를 취소함')}: {say(_several(items))}", "\n".join(lines + self._more(len(items) - len(shown)))

    def _going_on(self, title: str, first: str, last: str, items: list[dict[str, Any]], now: float, short: bool) -> tuple[str, str]:
        say = self.say
        lines = [say(first), ""]
        shown = items[:MOST_ON_A_PHONE] if short else items
        for item in shown:
            lines += [f"- {say(item['title'])}", f"  {say(item['detail'])}", *self._notes(item), "  " + say(f"{self.when(item['since'])}부터 {span_text(now - item['since'])}째"), ""]
        lines += self._more(len(items) - len(shown))
        lines += [say(last), *([] if short else [self.footer()])]
        return f"{say(title)}: {say(_several(items))}", "\n".join(lines)

    def _notes(self, item: dict[str, Any]) -> list[str]:
        """What the people know about this server, such as who looks after it. Of a trouble that several servers have, each with its name."""
        one, notes = item.get("server") or "", [(server, self.note_of(server)) for server in ([item["server"]] if item.get("server") else item.get("servers") or [])]
        return [f"  {self.say('메모')}{'' if one else f' ({server})'}: {note[:200]}" for server, note in notes if note][:3]

    def _more(self, number: int) -> list[str]:
        return [self.say(f"그 밖에 {number}건이 더 있습니다."), ""] if number else []

    def was_away(self, item: dict[str, Any], short: bool = False) -> tuple[str, str]:
        say = self.say
        lines = [
            say(f"{self.place}의 D-aquila가 {self.when(item['since'])}부터 {self.when(item['ended'])}까지 멈춰 있었습니다({span_text(item['ended'] - item['since'])})."),
            say(item["detail"]), "",
            say("그동안에 생긴 장애는 알려 드리지 못했습니다. 지금도 이어지는 장애가 있으면 몇 분 안에 따로 알려 드립니다."),
        ]
        return say(item["title"]), "\n".join(lines + ([] if short else [self.footer()]))

    def calm(self, items: list[dict[str, Any]], servers: int | None, sent: int | None, every: str, short: bool = False, paused: int = 0) -> tuple[str, str]:
        """What comes even when nothing is wrong. items: what goes on. servers, sent: None when nobody knows how many there are, or how many messages went this way."""
        say = self.say
        lines = [say(f"{self.place}의 D-aquila가 서버 {servers}대를 지켜보고 있습니다." if servers else f"{self.place}의 D-aquila가 지켜보고 있습니다."), say(f"지금 이어지는 장애가 {len(items)}건 있습니다." if items else "지금 이어지는 장애는 없습니다."), ""]
        for item in items[:MOST_ON_A_PHONE]:
            lines += [f"- {say(item['title'])}", f"  {say('시작')}: {self.when(item['since'])}", ""]
        lines += self._more(len(items) - MOST_ON_A_PHONE if len(items) > MOST_ON_A_PHONE else 0)
        if paused:
            lines += [say(f"알림을 잠시 멈춘 장애가 {paused}건 있습니다.")]
        if sent is not None:
            lines += [say(f"지난 7일 동안 이 방법으로 보낸 알림은 {sent}건입니다." if sent else "지난 7일 동안 이 방법으로 보낸 알림은 없습니다.")]
        lines += [say(f"이 알림은 {'매주 월요일' if every == 'week' else '매달 1일'} 아침에 옵니다. 오지 않으면 D-aquila가 멈췄거나 알림을 보내지 못하는 것이니 확인하세요.")]
        return f"{say('정기 알림')}: {say(f'이어지는 장애 {len(items)}건' if items else '이상 없음')}", "\n".join(lines + ([] if short else [self.footer()]))

    def warranties(self, rows: list[dict[str, Any]], today: date, short: bool = False) -> tuple[str, str]:
        """rows: name, label, model, tag and until, the first one to end first."""
        say = self.say

        def left(until: str) -> str:
            days = (date.fromisoformat(until) - today).days
            return say(f"{days}일 남음" if days > 0 else f"{-days}일 지남" if days else "오늘까지")

        about = left(rows[0]["until"]) if len({row["until"] for row in rows}) == 1 else say("만료 안내")
        title = say(f"{rows[0]['label']} 외 {len(rows) - 1}대") if len(rows) > 1 else rows[0]["label"]
        lines = [say(f"{self.place}에서 보증이 곧 끝나거나 이미 끝난 장비가 {len(rows)}대 있습니다."), ""]
        shown = rows[:MOST_ON_A_PHONE if short else WARRANTY_ROWS]
        for until in dict.fromkeys(row["until"] for row in shown):
            lines.append(f"- {until} ({left(until)})")
            for row in shown:
                if row["until"] == until:
                    lines.append("  " + " · ".join(filter(None, (row["label"], row["model"], row["tag"] and f"{say('서비스 태그')} {row['tag']}"))))
            lines.append("")
        if len(rows) > len(shown):
            lines += [say(f"그 밖에 장비 {len(rows) - len(shown)}대가 더 있습니다."), ""]
        if not short:
            lines += [
                say("연장하려면 장비를 산 곳에 서비스 태그를 알려 주고 견적을 받으세요."),
                say("연장했으면 관리/설정의 '장비 보증'에 새 날짜를 적으세요. 보증이 끝나기 90일, 30일, 7일 전과 끝나는 날에 한 번씩 알려 드립니다."), self.footer(),
            ]
        return f"{say('장비 보증')} {about}: {title}", "\n".join(lines)

    def footer(self) -> str:
        return "\n" + self.say(f"{self.place}의 D-aquila가 보냈습니다. 받을 알림은 관리/설정의 '장애 알림'에서 바꿀 수 있습니다.")

    def jobs(self, items: list[dict[str, Any]]) -> tuple[str, str]:
        say = self.say
        lines: list[str] = []
        for item in items:
            lines += [say(f"{item['name']} (작업 {item['id']})")]
            if item.get("lost"):
                lines += ["  " + say("끝났지만 Slurm에 기록이 없어 성공했는지 확인하지 못했습니다. 출력 파일을 확인하세요.")]
            news = item["news"]
            for task in news[:20]:
                name = f"{task['id']} " if task["id"] != item["id"] else ""
                more = [
                    FAILURES[task["status"]],
                    f"실행 시간 {task['elapsed']}" if task.get("elapsed") else "",
                    f"노드 {task['nodelist']}" if task.get("nodelist") else "",
                    exit_text(task.get("exit_code") or ""),
                ]
                lines += [f"  {name}{', '.join(say(part) for part in more if part)}"]
            if len(news) > 20:
                lines += ["  " + say(f"그 밖에 {len(news) - 20}개")]
            if len(news) == 1 and news[0]["status"] in ADVICE:
                lines += ["  " + say(ADVICE[news[0]["status"]])]
            if item.get("running"):
                lines += ["  " + say("작업 배열의 나머지는 아직 실행 중입니다. 더 실패하면 모두 끝난 뒤에 한 번 더 알려 드립니다.")]
            lines += [""]
        lines += [say(f"{self.place}의 D-aquila에서 작업을 제출할 때 실패 알림을 켜 두셔서 보내 드립니다.")]
        first = items[0]
        status = first["news"][0]["status"] if first["news"] else ""
        what = "작업 결과 확인 필요" if first.get("lost") else "작업 실패" if status == "failed" else FAILURES[status]
        if len(items) == 1:
            return f"{say(what)}: {first['name']} ({first['id']})", "\n".join(lines)
        if any(item.get("lost") for item in items):  # Those of which nobody has a record may have ended well.
            return say(f"작업 {len(items)}개 확인 필요: {first['name']} 외 {len(items) - 1}개"), "\n".join(lines)
        return say(f"작업 {len(items)}개 실패: {first['name']} 외 {len(items) - 1}개"), "\n".join(lines)


# ---------------------------------------------------------------------------
# Failed jobs, for the people who asked when they submitted
# ---------------------------------------------------------------------------


FAILURES = {
    "failed": "실패",
    "timeout": "제한 시간 초과",
    "out_of_memory": "메모리 부족",
    "node_fail": "노드 장애",
    "boot_fail": "노드 시작 실패",
    "deadline": "마감 시각 초과",
    "preempted": "다른 작업에 밀려 중단",
}
ADVICE = {
    "failed": "출력 파일의 마지막 부분에서 이유를 확인하세요.",
    "timeout": "제한 시간을 늘리거나 중간 저장을 넣어 다시 제출하세요.",
    "out_of_memory": "메모리를 늘려 다시 제출하세요.",
    "node_fail": "스크립트가 아니라 계산 노드의 문제입니다. 다시 제출하세요.",
}
OVER = {*FAILURES, "cancelled", "completed", "revoked"}


def exit_text(code: str) -> str:
    match = re.fullmatch(r"(\d+):(\d+)", code)
    if not match or code == "0:0":
        return ""
    return f"종료 신호 {match[2]}" if match[2] != "0" else f"종료 코드 {match[1]}"


class JobBook:
    """The jobs whose owners want a mail when they fail."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.items: dict[str, dict[str, Any]] = _load(path).get("jobs") or {}
        self._lock = threading.Lock()

    def add(self, job_id: str, name: str, user: str, email: str, language: str = "ko") -> None:
        with self._lock:
            self.items[job_id] = {
                "id": job_id, "name": name, "user": user, "email": email, "language": language,
                "quiet": 0, "failed": {}, "told": [], "ended": None,
            }
            _save(self.path, {"jobs": self.items})

    def save(self) -> None:
        with self._lock:
            _save(self.path, {"jobs": self.items})

    def update(self, queue: Callable[[], list[dict[str, Any]]], finished: Callable[[str], list[dict[str, Any]] | None], now: float) -> None:
        """Look at the watched jobs. `finished` asks accounting, which not every cluster has; then it gives None."""
        items = [item for item in list(self.items.values()) if not item["ended"]]
        if not items:
            return
        rows: dict[str, list[dict[str, Any]]] = {}
        for row in queue():
            rows.setdefault(row["base_id"], []).append(row)
        for item in items:
            mine = rows.get(item["id"], [])
            for row in mine:
                if row["status"] in FAILURES:
                    self._failed(item, row)
                else:
                    item["failed"].pop(row["id"], None)  # Slurm runs it again.
            item["running"] = any(row["status"] not in OVER for row in mine)
            item["quiet"] = 0 if item["running"] else item["quiet"] + 1
            # Two looks, since a job that Slurm starts again shows as failed for a moment. More if nothing was seen of its end.
            if item["quiet"] < (2 if mine or item["failed"] else 4):
                continue
            if not mine or any("_" in row["id"] for row in mine):
                known = finished(item["id"])
                for row in known or []:
                    if row["status"] in FAILURES:
                        self._failed(item, row)
                item["lost"] = not known and not mine and not item["failed"]
            item["ended"] = now

    @staticmethod
    def _failed(item: dict[str, Any], row: dict[str, Any]) -> None:
        kept = item["failed"].setdefault(row["id"], {"looks": 0})
        kept.update({key: row.get(key) or "" for key in ("id", "status", "elapsed", "nodelist", "exit_code")}, looks=kept["looks"] + 1)

    def news(self) -> dict[str, list[dict[str, Any]]]:
        """Return what to tell, by address. A job array gives a message at its first failure and one at its end."""
        found: dict[str, list[dict[str, Any]]] = {}
        for item in list(self.items.values()):
            tasks = [task for key, task in item["failed"].items() if key not in item["told"] and (item["ended"] or task["looks"] >= 2)]
            if (tasks and (item["ended"] or not item["told"])) or item.get("lost"):
                tasks.sort(key=lambda task: [int(part) for part in re.findall(r"\d+", task["id"])])
                found.setdefault(item["email"], []).append({**item, "news": tasks})
        return found

    def told(self, items: list[dict[str, Any]]) -> None:
        for told in items:
            item = self.items.get(told["id"])
            if item:
                item["told"] += [task["id"] for task in told["news"]]
                item["lost"] = False
        self.save()

    def go_on(self, after: float, by: float) -> None:
        """See ProblemBook.go_on. What ended since the start has not waited for longer than that."""
        with self._lock:
            for item in self.items.values():
                if item["ended"] and item["ended"] >= after:
                    item["ended"] += by

    def clean(self, now: float) -> None:
        with self._lock:
            for key, item in list(self.items.items()):
                waiting = item.get("lost") or set(item["failed"]) - set(item["told"])
                if item["ended"] and item["ended"] > now:  # The clock was put right.
                    item["ended"] = now
                if item["ended"] and (not waiting or now - item["ended"] > FORGET_AFTER):
                    del self.items[key]


# ---------------------------------------------------------------------------
# The background work
# ---------------------------------------------------------------------------


class Look:
    """Runs one check in a thread of its own, because a dead network disk can hold a program forever."""

    def __init__(self, check: Callable[[], Findings], stuck: Problem | None = None) -> None:
        self.check = check
        self.stuck = stuck
        self.seen = time.monotonic()  # When it came to an end for the last time.
        self._thread: threading.Thread | None = None
        self._result: Findings | None = None

    def _work(self) -> None:
        try:
            self._result = self.check()
            self.seen = time.monotonic()
        except Exception:  # noqa: BLE001 - one failed look must not stop the watching.
            log.exception("Could not check the cluster for problems")
            self._result = Findings()

    def take(self, wait: float) -> Findings:
        if self._thread is None:
            self._result = None
            thread = threading.Thread(target=self._work, name="alert-check", daemon=True)
            try:
                thread.start()
            except RuntimeError:  # The server has no process left for the moment. A thread that never ran must not stay here: nobody can wait for it, and that would end the watching for good.
                log.exception("Could not check the cluster for problems")
                return Findings()
            self._thread = thread
        self._thread.join(wait)
        if self._thread.is_alive():
            return Findings(bad=[self.stuck] if self.stuck else [])
        self._thread = None
        return self._result or Findings()


class Vanished:
    """Knows since when something that had a problem is not on any list any more. Lists can have gaps, so it has to be missing for a while."""

    AFTER = 3600.0

    def __init__(self) -> None:
        self.since: dict[str, float] = {}

    def gone(self, missing: Iterable[str], now: float) -> set[str]:
        self.since = {key: self.since.get(key, now) for key in missing}
        return {key for key, since in self.since.items() if now - since >= self.AFTER}


def started_at() -> float:
    """When this server was switched on. 0 when nobody can tell."""
    if os.name == "nt":
        import ctypes  # noqa: PLC0415 - not everywhere, and only here.

        running = ctypes.windll.kernel32.GetTickCount64
        running.restype = ctypes.c_uint64
        return time.time() - running() / 1000
    try:
        with open("/proc/stat", encoding="ascii") as stream:
            return next((float(line.split()[1]) for line in stream if line.startswith("btime ")), 0.0)
    except (OSError, ValueError, IndexError):
        return 0.0


class Absence:
    """Notices after a start that nobody watched before it: this server was off, or D-aquila was stopped for a while. A file tells when somebody was here last."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.last = 0.0  # The first start.
        try:
            self.last = path.stat().st_mtime
            # An older version leaves no sign, but it writes down its numbers. Somebody may have gone back to one for a while.
            self.last = max([self.last, *(file.stat().st_mtime for file in path.parent.glob("metrics.sqlite3*"))])
        except OSError:
            pass
        self.item: dict[str, Any] | None = None

    def sign(self, now: float) -> None:
        try:
            self.path.touch()
            os.utime(self.path, (now, now))
        except OSError:
            pass

    def here(self, now: float, began: float) -> dict[str, Any] | None:
        """Leave a sign. The first time after a start it returns what has to be told, if anything. began: when it looked for the first time. The clock may have been wrong for a while since then, but somebody watched."""
        last, self.last = self.last, 0.0
        self.sign(now)
        server = started_at() > last
        if not last or began - last < (0 if server else AWAY):
            return None
        self.item = {
            "kind": "aquila.off", "since": last, "ended": began, "told": [],
            "title": "D-aquila 서버가 꺼졌다 켜졌습니다" if server else "D-aquila가 멈췄다가 다시 시작했습니다",
            "detail": "서버가 꺼졌거나 다시 시작했습니다." if server else "서버는 켜져 있었고 D-aquila 프로그램만 멈춰 있었습니다.",
        }
        return self.item


class Warranties:
    """Knows which warranties people have to hear about. It looks once a day, and a device is told once for each of WARRANTY_DAYS."""

    ABOUT = ("name", "label", "model", "tag", "until")

    def __init__(self, path: Path, rows: Callable[[date], list[dict[str, Any]]]) -> None:
        self.path = path
        self.rows = rows  # Every device with a date, the first one to end first.
        self._saving = threading.Lock()  # Two ways can come to an end at the same moment.
        data = _load(path)
        self.day = str(data.get("day") or "")
        # told: who heard of which step. Somebody may have changed the file by hand, and then it only forgets.
        saved = data["devices"].items() if isinstance(data.get("devices"), dict) else ()
        self.devices: dict[str, dict[str, Any]] = {
            name: item for name, item in saved
            if isinstance(item, dict) and item.keys() >= {*self.ABOUT, "step", "since", "told"} and isinstance(item["told"], dict) and isinstance(item["since"], (int, float))
        }

    @staticmethod
    def reached(days: int) -> int | None:
        """The last of WARRANTY_DAYS that has come. None: it is too early, or over for too long."""
        return min((step for step in WARRANTY_DAYS if days <= step), default=None) if days >= -WARRANTY_OVER else None

    def look(self, now: float, today: date) -> None:
        rows, devices = self.rows(today), {}
        names = {row["name"] for row in rows}
        gone = [item for name, item in self.devices.items() if name not in names]
        for row in rows:
            about = {key: str(row.get(key) or "") for key in self.ABOUT}
            about["tag"] = about["tag"] or str(row.get("serial") or "")  # What the server says of itself, when nobody typed it.
            before = self.devices.get(row["name"])
            if not before:  # Perhaps it only has another name now.
                before = next((item for item in gone if (item["until"], item["tag"]) == (about["until"], about["tag"])), None)
                gone = [item for item in gone if item is not before]
            if before and before["until"] != about["until"]:
                before = None  # A new date starts over.
            step = self.reached(row["days"])
            # Whoever heard of it stays written down, also while the clock of the server is wrong.
            if step is not None or before:
                devices[row["name"]] = {**about, "step": step, "since": before["since"] if before and before["step"] == step else now, "told": before["told"] if before else {}}
        self.day, self.devices = str(today), devices
        self.save()

    def news(self, channel: str, now: float) -> list[dict[str, Any]]:
        def late(row: dict[str, Any]) -> bool:
            return row["step"] != WARRANTY_DAYS[-1] and now - row["since"] >= WARRANTY_TRIES

        return [row for row in self.devices.values() if row["step"] is not None and channel not in row["told"].get(str(row["step"]), ()) and not late(row)]

    def told(self, channel: str, rows: list[dict[str, Any]]) -> None:
        for row in rows:
            row["told"].setdefault(str(row["step"]), []).append(channel)
        self.save()

    def save(self) -> None:
        with self._saving:
            _save(self.path, {"day": self.day, "devices": self.devices})


class Pulse:
    """Tells a service elsewhere every minute that this server is alive. The service raises the alarm when it hears nothing any more: a server that is off cannot."""

    EVERY = 55  # The rounds of the watcher take a little longer than half a minute.

    def __init__(self) -> None:
        self.last: dict[str, Any] | None = None
        self.url = ""

    def step(self, url: str, now: float) -> None:
        if url != self.url:
            self.url, self.last = url, None
        if not url or (self.last and now - self.last["time"] < self.EVERY):
            return
        error = ""
        try:
            messages.beat(url)
        except messages.SendError as exc:
            error = str(exc)
        if error and (not self.last or self.last["ok"]):
            log.warning("Could not send the sign of life: %s", error)
        self.last = {"time": now, "ok": not error, "detail": error}

    def set_back(self, now: float, _by: float) -> None:
        self.last = self.last and {**self.last, "time": min(self.last["time"], now)}


class LateNews:
    """What people did and others have to hear of, such as a request for approval, for the ways on which it did not get out. A file keeps it, and it is tried again for a day."""

    MOST = 200

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.Lock()  # What people do is told in another thread.
        saved = _load(path).get("news")
        fields = {"event": str, "subject": str, "text": str, "payload": dict, "time": (int, float), "channels": list}
        self.items: list[dict[str, Any]] = [item for item in saved if isinstance(item, dict) and all(isinstance(item.get(name), kind) for name, kind in fields.items())] if isinstance(saved, list) else []

    def _keep(self, items: list[dict[str, Any]]) -> None:
        if items != self.items:
            self.items = items
            _save(self.path, {"news": items})

    def add(self, item: dict[str, Any]) -> None:
        with self._lock:
            self._keep([*self.items, item][-self.MOST:])

    def of(self, channel: str) -> list[dict[str, Any]]:
        return [item for item in self.items if channel in item["channels"]]

    def told(self, item: dict[str, Any], channel: str) -> None:
        same = lambda one: all(one[name] == item[name] for name in ("event", "subject", "text", "payload"))  # noqa: E731 - its time may have been put right while it was on its way.
        with self._lock:
            self._keep([{**one, "channels": [name for name in one["channels"] if name != channel]} if same(one) else one for one in self.items])

    def clean(self, channels: Iterable[str], now: float) -> None:
        in_use = set(channels)
        with self._lock:
            old = [item for item in self.items if now - item["time"] >= FORGET_AFTER and in_use & set(item["channels"])]
            for item in old:
                log.warning("Could not tell for a whole day, and gave up: %s", item["subject"])
            self._keep([item for item in self.items if in_use & set(item["channels"]) and item not in old])

    def set_back(self, now: float, by: float) -> None:
        with self._lock:
            self._keep([{**item, "time": item["time"] - by} if item["time"] > now else item for item in self.items])

    def go_on(self, after: float, by: float) -> None:
        with self._lock:
            self._keep([{**item, "time": item["time"] + by} if item["time"] >= after else item for item in self.items])


WAYS = {**messages.CHANNELS, "webhook": "다른 프로그램(Webhook)"}  # In a title it takes both words to find it on the settings page.


def name_of(way: ways.Way) -> str:
    return f"'{way.called}'" if way.called else WAYS[way.channel]


JOB_MAILS = "mails about jobs"  # They share one wait while the mail server is away.


def _at_any_time(told: Callable[..., None], *about: Any) -> Callable[[float], None]:
    """For Watcher._send, where it does not matter when somebody was told."""
    return lambda _when: told(*about)


class Watcher:
    def __init__(self, folder: Path, looks: list[Look], settings: Callable[[], dict[str, Any]], writer: Callable[[], Writer]) -> None:
        self.problems = ProblemBook(folder / "alerts.json")
        self.pauses = care.Pauses(folder / "alert-pauses.json")
        self.plans: Callable[[float], list[dict[str, Any]]] = lambda _now: []  # The pauses that planned work makes at this moment, see planned.py.
        self.resting: set[str] = set()  # In maintenance, as Slurm says. Whoever works on them knows what is wrong.
        self.problems.hushed = lambda now: self.pauses.hushed(now, self.resting)
        self.absence = Absence(folder / "last-seen")
        self.pulse = Pulse()
        self.jobs = JobBook(folder / "job-alerts.json")
        self.late = LateNews(folder / "late-news.json")
        self.looks = looks
        self.settings = settings
        self.writer = writer
        self.retry = Retry(folder / "alert-ways.json")
        self.job_queue: Callable[[], list[dict[str, Any]]] | None = None
        self.job_history: Callable[[str], list[dict[str, Any]] | None] = lambda _job: None
        self.job_exit: Callable[[str], str] = lambda _job: ""
        self.warranties: Warranties | None = None
        self.drill: Drill | None = None
        self.count_servers: Callable[[], int | None] = lambda: None  # How many servers there are, for the message that all is well.
        self.looked: float | None = None  # When it looked at the cluster for the last time.
        self.began = (0.0, 0.0)  # What the clock said at the first look, and when somebody had looked for the last time before that.
        self.behind = 0.0  # By how much the clock of the server is behind at least.
        self.wrong = (0.0, 0.0, 0.0)  # From when to when the clock was behind, by its own time, and by how much.
        self._last = (0.0, 0.0, 0.0, False)  # The last look: what the clock said, how far it was behind, the seconds that nobody puts right, and whether this server had only just been started.
        self._ran = 0.0  # So many of them went by since the first look.
        self._entered = 0.0  # When the first look was, by the clock as it is now.
        self._patience = math.inf  # So many seconds this round can still wait for its messages.
        self._moved = 0.0  # By how much the clock of the alarms was put right in all.
        self._moving = threading.RLock()  # Nobody writes down a time while that is done.
        self.problems.clock = self.time
        self.problems.called = lambda who: next((way.called for way in ways.of(self.settings()) if way.id == who and way.called), who) if ways.PLACE.fullmatch(who) else who

    def step(self, now: float | None = None, wait: float = 20, passed: float | None = None) -> None:
        """passed: the seconds since the last look, however the clock was put right in between."""
        ticks, (clock, _behind, ticks_then, was_soon) = time.monotonic(), self._last
        if now is None:
            now, passed = time.time(), ticks - ticks_then
        if self.looked is None:
            self.began, self._entered = (now, max(self.absence.last, self.problems.newest())), now
        self._patience = SLOW_WAYS * SLOW_WAY
        first, before = self.began
        soon = now < started_at() + CLOCK_IS_RIGHT_AFTER
        self._ran += passed if passed is not None and self.looked is not None else 0.0
        # It does not become right by going on until it comes past the last look. Only a jump puts it right.
        same = now < before or passed is not None and now - first - self._ran <= INTERVAL
        behind = before - first if soon and first < before and first <= now and same else 0.0
        late = now - clock - passed if was_soon and passed is not None and self.looked is not None else 0.0
        if late > INTERVAL:  # It has just been put right.
            self.wrong = (first - SIGN_KEPT if first < before else max(first - SIGN_KEPT, before), now - late, late)
            self._entered += late
        now += behind  # The time goes on from the last look. Else all that is wrong now would have begun years ago, and stand in the reports of every month since then.
        ahead = max(self.looked or 0.0, self.problems.newest()) - now
        with self._moving:
            if ahead > 0:  # The clock of the server was wrong, and somebody has put it right. Or nothing would be told until it has caught up.
                for book in (self.problems, self.pauses, self.retry, self.pulse, self.late, *([self.drill] if self.drill else [])):
                    book.set_back(now, ahead)
                self._moved -= ahead
            elif late > INTERVAL and (left_out := now - self.looked - passed) > 0:  # After a power failure many servers are still starting. They have not been away for as long as the clock seems to say now.
                for book in (self.problems, self.pauses, self.late, self.jobs, *([self.drill] if self.drill else [])):
                    book.go_on(max(first, before), left_out)
                self.retry.go_on(max(first, before), left_out)
                self.problems.nobody_watched(max(first, before), left_out)
                self._moved += left_out
            elif now - (last := self.looked or before or now) > AWAY:
                self.problems.nobody_watched(last, now - last)
            self.behind, self._last = behind, (now - behind, behind, ticks, soon)
            self.pauses.follow(self.plans(now))
        found = Findings()
        for look in self.looks:
            found.add(look.take(wait))
        if behind:  # Some looks reckon by the same clock since when it is so.
            found.bad = [replace(problem, since=problem.since + behind) if problem.since and problem.since + behind <= now else problem for problem in found.bad]
        elif self.wrong[2]:
            found.bad = [replace(problem, since=self.right(problem.since)) if problem.since else problem for problem in found.bad]
        found.add(self.look_at_ways(now))
        self.problems.update(found, now)
        self.problems.note_pauses(self.pauses.now(now), now)
        self.looked = now
        away = None
        if behind:  # How long nobody watched can only be told with the right time.
            self.absence.sign(now)
        else:
            away = self.absence.here(now, now if passed is None else self._entered)
        if away:
            self.problems.past = [*self.problems.past, {"place": "", **{key: away[key] for key in ("kind", "title", "detail", "since", "ended")}}]
        self.tell_absence(now)
        self.tell_problems(now)
        self.tell_late(now)
        self.tell_again(now)
        self.tell_next(now)
        self.tell_taken(now)
        self.remind(now)
        self.problems.save()
        if self.drill:
            self.drill.step(self, now)
        self.tell_warranties(now)
        self.tell_calm(now)
        self.pulse.step(str(self.settings().get("alive_url") or "").strip(), now)
        if self.jobs.items and self.job_queue:
            try:
                self.jobs.update(self.job_queue, self.job_history, now)
            except Exception as exc:  # noqa: BLE001 - Slurm may be away for a while.
                log.debug("Could not look at the watched jobs: %s", exc)
            self.tell_jobs(now)
            self.jobs.clean(now)
            self.jobs.save()
        self.look_quietly(now)

    def time(self) -> float:
        """What time it is for the alarms. After a start with a clock that is years behind, theirs goes on from the last look."""
        clock, behind, ticks, soon = self._last
        goes_on = clock + time.monotonic() - ticks
        # When somebody has just put the clock right, the next look moves what was written down until then.
        return (goes_on if soon and abs(time.time() - goes_on) > INTERVAL else time.time()) + behind

    def right(self, when: float) -> float:
        """When that really was. A look goes on with what it noted before the clock was put right."""
        begin, end, by = self.wrong
        return when + by if begin <= when <= end else when

    def tell_absence(self, now: float) -> None:
        item, settings = self.absence.item, self.settings()
        if not item:
            return
        writer = self.writer()
        writer.language = settings.get("language") or "ko"
        there = [way for way in ways.of(settings) if item["kind"] in way.kinds]
        for way in there:
            if way.id in item["told"] or not self.retry.ready(way.id, now):
                continue
            subject, text = writer.was_away(item, way.short)
            self._send(way.id, now, partial(messages.send, way.channel, way.settings, subject, text, "alert.away", {"problems": self._payload([item], writer)}), _at_any_time(item["told"].append, way.id))
        # The way out may come back later than this server. After a day it is no news any more.
        if {way.id for way in there} <= set(item["told"]) or now - item["ended"] > FORGET_AFTER:
            self.absence.item = None

    def look_at_ways(self, now: float) -> Findings:
        """A way that is broken cannot say so itself. While nothing is tried, nobody knows whether it works again."""
        found, there = Findings(), ways.of(self.settings())
        found.gone |= {f"aquila.trouble:channel:{name}" for name in messages.CHANNELS} | {key for key in list(self.problems.items) if key.startswith("aquila.trouble:channel:way:")}
        found.gone -= {f"aquila.trouble:channel:{way.id}" for way in there}
        broken: list[tuple[ways.Way, Problem, bool]] = []  # The last one: whether it is the server or the account.
        for way in there:
            name, asked = way.id, ways.looked_at(way, there)
            last, since, known, row = self.retry.last.get(name), self.retry.failing.get(name), self.retry.known.get(name, {}), self.retry.known.get(asked, {})
            look, key = row.get("look"), f"aquila.trouble:channel:{name}"
            works = bool(last) and since is None and (last["ok"] or bool(last.get("partly")))  # One address that is refused is no way that is broken.
            if since is None and ways.is_wrong(row) and not (works and last["time"] > look["time"]):
                if last and not works:
                    why = f"{look['detail']} 고친 뒤에 관리/설정의 '장애 알림'에서 시험 알림을 보내 보세요."
                else:
                    why = f"{look['detail']} 알림을 보내기 전에 미리 연결해 보고 알았습니다. 고친 뒤에 관리/설정의 '장애 알림'에서 시험 알림을 보내 보세요."
                broken.append((way, Problem("aquila.trouble", f"channel:{name}", f"{name_of(way)} 알림이 나가지 않음", why, look["since"]), look["away"]))
            elif works:
                found.good.add(key)
            # Once can be anything, and in a drill that somebody stops nothing is tried twice.
            elif last and since is not None and now - since >= WAY_FAILS_AFTER and since < last["time"] and now - last["time"] < WAY_TRIED_WITHIN:
                why = f"{last['detail']} 고친 뒤에 관리/설정의 '장애 알림'에서 시험 알림을 보내 보세요."
                broken.append((way, Problem("aquila.trouble", f"channel:{name}", f"{name_of(way)} 알림이 나가지 않음", why, since), name in self.retry.no_way))
                # A look only tells whether the server lets us in. Where it did not, the next look may end this, but not the last one from before.
                if self.retry.shows(name) and look and not look["wrong"]:
                    self.retry.keep(asked, look=None)
                self.retry.keep(name, raised=self.retry.shows(name) or None)
            elif since is None and known.get("raised") and look and not look["wrong"]:  # What only a message has shown is over when the next one gets out.
                found.good.add(key)
        # When a server is away, that is one problem and not one for every place. It stays with the place that has it already.
        for way, problem, away in broken:
            same = [(one.id, other) for one, other, theirs in broken if theirs and one.channel == way.channel] if away else [(way.id, problem)]
            has_it = [other for name, other in same if other.key in self.problems.items and (name in self.retry.no_way or self.retry.known.get(name, {}).get("raised"))]
            if problem is (has_it[0] if has_it else same[0][1]):
                found.bad.append(problem)
        return found

    def look_quietly(self, now: float) -> None:
        """Once a day, and without a message: would one get out?"""
        there, zone = ways.of(self.settings()), self.writer().zone
        for way in there:
            self._nothing_left(way, there, now)
        for way in there:
            if way.channel not in messages.CAN_BE_ASKED or way.id != ways.looked_at(way, there):
                continue
            # Where messages fail already, every one of them that is tried again says more than this.
            if way.id in self.retry.failing or any(one.id in self.retry.failing and one.id in self.retry.no_way for one in ways.alike(way, there)):
                continue
            if ways.is_due(self.retry.known.get(way.id, {}), now, zone):
                self._beside(f"look at {way.id}", partial(self._look_at, way, now, self._moved), SLOW_WAY)

    def _nothing_left(self, way: ways.Way, there: list[ways.Way], now: float) -> None:
        """A message failed, and is not tried again: its problem is over, or it was a drill. Then nothing would ever show that the way works again. So the failure counts as a look that went wrong, and the next look finds out."""
        name, asked = way.id, ways.looked_at(way, there)
        last, since, row = self.retry.last.get(name), self.retry.failing.get(name), self.retry.known.get(asked, {})
        if not last or since is None or not self.retry.has_no_more(name, now):
            return
        if self.retry.shows(name) and way.channel in messages.CAN_BE_ASKED:
            before = row.get("look")
            # What another place on this server or a look has found shortly before is the same failure, and not the second one.
            if not before or before["time"] < since and (not before["wrong"] or last["time"] - before["time"] >= ways.LOOK_AGAIN):
                look = ways.looked(row, last["time"], last["detail"], refused=self.retry.no_way[name] is messages.NoSignIn, away=True)
                self._keep_look(asked, {**look, "since": min(look["since"], since)})
        elif now - last["time"] < WAY_TRIED_WITHIN:  # No look can tell.
            return
        self.retry.failing.pop(name, None)

    def _look_at(self, way: ways.Way, now: float, moved: float) -> bool:
        name = way.id
        changed, says, partly, refused, away = self.retry.changed.get(name), "", False, False, False
        try:
            messages.look(way.channel, way.settings)
        except messages.SendError as exc:
            says, partly, refused, away = str(exc), isinstance(exc, messages.PartlySent), isinstance(exc, messages.NoSignIn), isinstance(exc, messages.NoWay)
        with self._moving:
            when, known = now + self._moved - moved, self.retry.known.get(name, {})
            if self.retry.changed.get(name) == changed and known.get("sent", 0.0) < when:  # A message that arrived meanwhile knows better.
                self._keep_look(name, ways.looked(known, when, says, partly, refused, away))
                if not away:
                    self.retry.is_back(one.id for one in ways.alike(way, ways.of(self.settings())))
        return True

    def _keep_look(self, name: str, look: dict[str, Any]) -> None:
        raises = look["wrong"] >= ways.WRONG_TWICE and f"aquila.trouble:channel:{name}" not in self.problems.items
        self.retry.keep(name, look=look, raised=self.retry.known.get(name, {}).get("raised") or raises or None)

    def _is_cut(self, way: ways.Way, there: list[ways.Way]) -> bool:
        """Whether what is wrong with this way is its server or its account. After a restart only the file knows that."""
        look = self.retry.known.get(ways.looked_at(way, there), {}).get("look")
        return look["away"] if look and look["wrong"] else way.id in self.retry.no_way or bool(self.retry.known.get(way.id, {}).get("raised"))

    def not_through(self, way: ways.Way, there: list[ways.Way]) -> set[str]:
        """Which broken ways this one does not tell: itself, those on the same server when that is what is broken, and none at all when it did not work either until now. Then it was the network, and the others are tried right after it."""
        about = {key for key in list(self.problems.items) if key.startswith("aquila.trouble:channel:")}
        own = {f"aquila.trouble:channel:{one.id}" for one in ways.alike(way, there) if one.id == way.id or self._is_cut(one, there)}
        return about if way.id in self.retry.failing else about & own

    def tell_problems(self, now: float) -> None:
        settings, writer = self.settings(), self.writer()
        writer.language = settings.get("language") or "ko"
        there = ways.of(settings)
        night = hears.is_quiet(settings, datetime.fromtimestamp(now, writer.zone))
        for way in there:
            channel, short = way.id, way.short
            started, ended = self.problems.news(channel, way.kinds, now, way.urgent, self.not_through(way, there), night)
            if not (started or ended):
                continue
            if not self.retry.ready(channel, now):
                self.problems.not_told(started, channel)
                continue
            left, plan = self.problems.after_a_plan(started, channel, now)
            started = left or started  # The others come in the next round.
            if started:
                subject, text = writer.started(started, self.problems.going_on(channel, now, started)[0], short, plan)
                message = partial(messages.send, way.channel, self._leads_to(started, way.settings), subject, text, "alert.started", {"problems": self._payload(started, writer)})
                if not self._send(channel, now, message, partial(self.problems.told, started, channel)):
                    self.problems.not_told(started, channel)
            if ended and self.retry.ready(channel, now):
                self._tell_the_end(ended, channel, now, way.settings, writer, partial(messages.send, way.channel), short, way.urgent)
        self.problems.clean([*(way.id for way in there), *([hears.NEXT] if hears.ways_to_next(settings) else [])], now)

    def _leads_to(self, items: list[dict[str, Any]], settings: dict[str, Any]) -> dict[str, Any]:
        """The settings for a message about these. About one problem it leads to its report, where people can take it, and otherwise to the first screen."""
        page = str(settings.get("page_url") or "").strip().partition("#")[0]
        report = self.problems.report_of(items[0]) if page and len(items) == 1 else ""
        return {**settings, "page_url": f"{page}#report/incident/{report}"} if report else settings

    def _tell_the_end(self, ended: list[dict[str, Any]], channel: str, now: float, settings: dict[str, Any], writer: Writer, send: Callable[..., None], short: bool, only_urgent: bool, who: str = "") -> None:
        others, more, urgent = self.problems.going_on(channel, now)
        subject, text = writer.ended(ended, others, short, self.problems.paused(now), more, only_urgent and not urgent)
        over = [item for row in ended for item in row["items"]]
        message = partial(send, self._leads_to(ended[0]["items"][:1] if len(ended) == 1 else [], settings), subject, text, "alert.ended", {"problems": self._payload(over, writer)})
        self._send(channel, now, message, lambda when: self.problems.told_the_end(ended, channel, when, who))

    def tell_event(self, event: str, subject: str, text: str, payload: dict[str, Any], settings: dict[str, Any], now: float) -> None:
        """Tell the operators about something that a person did. Whoever wants only what is urgent does not hear of it."""
        away, moved = [], self._moved
        for channel in messages.channels_in_use(settings):
            if channel in (settings.get("urgent_only") or []):
                continue
            self.retry.wait_for(channel)  # Here nobody waits for the outcome. It takes its turn.
            by_now = now + self._moved - moved
            # Behind those that wait already.
            if self.late.of(channel) or not self.retry.ready(channel, by_now) or not self._send(channel, by_now, partial(messages.send, channel, settings, subject, text, event, payload), wait=True):
                away.append(channel)
        if away:
            with self._moving:
                self.late.add({"event": event, "subject": subject, "text": text, "payload": payload, "time": now + self._moved - moved, "channels": away})

    def tell_late(self, now: float) -> None:
        if not self.late.items:
            return
        settings, writer = self.settings(), self.writer()
        writer.language = settings.get("language") or "ko"
        channels = [name for name in messages.channels_in_use(settings) if name not in (settings.get("urgent_only") or [])]
        self.late.clean(channels, now)
        for channel in channels:
            for item in self.late.of(channel):
                text = f"{item['text']}\n\n{writer.say('그때 알림을 보내지 못해 이제 알려 드립니다.')} ({writer.when(item['time'])})"
                message = partial(messages.send, channel, settings, item["subject"], text, item["event"], item["payload"])
                if not self.retry.ready(channel, now) or not self._send(channel, now, message, _at_any_time(self.late.told, item, channel)):
                    break
        self.late.clean(channels, now)

    def tell_again(self, now: float) -> None:
        """What is urgent and nobody took is told once more after a while."""
        settings, writer = self.settings(), self.writer()
        after = hears.again_after(settings)
        if not after:
            return
        writer.language = settings.get("language") or "ko"
        self.problems.note_waited(settings.get("enabled_events") or [], after, now)
        for way in ways.of(settings):
            items = self.problems.unheeded(way.id, way.kinds, after, now)
            if items and self.retry.ready(way.id, now):
                subject, text = writer.unheeded(items, now, way.short)
                message = partial(messages.send, way.channel, self._leads_to(items, way.settings), subject, text, "alert.again", {"problems": self._payload(items, writer)})
                self._send(way.id, now, message, partial(self.problems.told_again, items, way.id))

    def tell_next(self, now: float) -> None:
        """What nobody took after the second time either is told to one more person, and to them its end as well."""
        settings, writer = self.settings(), self.writer()
        theirs = hears.ways_to_next(settings)
        if not theirs:
            return
        writer.language = settings.get("language") or "ko"
        name, short, after = settings["next_name"], "mail" not in theirs, hears.next_after(settings)
        there = ways.of(settings)
        # That a server is broken cannot be told through it, and every try would be one more sign-in.
        leave = {f"aquila.trouble:channel:{way.id}" for way in there if {way.channel} == {*theirs} and self._is_cut(way, there)}
        items = self.problems.for_next(settings.get("enabled_events") or [], after, now, leave) if after and there else []
        if items and self.retry.ready(hears.NEXT, now):
            subject, text = writer.for_next(items, now, name, short)
            message = partial(hears.send_to_next, self._leads_to(items, settings), subject, text, "alert.next", {"problems": self._payload(items, writer)})
            self._send(hears.NEXT, now, message, partial(self.problems.told_to_next, items, name))
        _started, ended = self.problems.news(hears.NEXT, (), now)
        if ended and self.retry.ready(hears.NEXT, now):
            self._tell_the_end(ended, hears.NEXT, now, settings, writer, hears.send_to_next, short, True, name)

    def tell_taken(self, now: float) -> None:
        """Whoever got a message on the phone hears who looks after it, and need not get up. And that nobody does any more."""
        settings, writer = self.settings(), self.writer()
        writer.language = settings.get("language") or "ko"
        night = hears.is_quiet(settings, datetime.fromtimestamp(now, writer.zone))
        phones = [(way.id, way.channel, way.settings) for way in ways.of(settings) if way.short]
        phones += [(hears.NEXT, name, theirs) for name, theirs in hears.ways_to_next(settings).items() if name in messages.MESSENGERS]
        for channel, name, theirs in phones:
            news = [("alert.taken", by, items, writer.taken(items, by)) for by, items in self.problems.newly_taken(channel, now, night).items()]
            news += [("alert.freed", "", items, writer.freed(items, by)) for by, items in self.problems.newly_freed(channel, now, night).items()]
            for event, by, items, (subject, text) in news:
                if not self.retry.ready(channel, now):
                    break
                message = partial(messages.send, name, self._leads_to(items, theirs), subject, text, event, {"problems": self._payload(items, writer)})
                self._send(channel, now, message, _at_any_time(self.problems.told_who, items, channel, by))

    def remind(self, now: float) -> None:
        """What is urgent and still there is told once more in the morning, unless somebody looks after it."""
        settings, writer = self.settings(), self.writer()
        local = datetime.fromtimestamp(now, writer.zone)
        if local.hour != REMIND_AT:
            return
        today, morning = str(local.date()), local.replace(minute=0, second=0, microsecond=0).timestamp()
        writer.language = settings.get("language") or "ko"
        for way in ways.of(settings):
            channel = way.id
            if self.problems.reminded.get(channel) == today:
                continue
            items = self.problems.left(channel, way.kinds, morning, now) if settings.get("remind", True) else []
            if items and not self.retry.ready(channel, now):
                continue
            if not items:
                self.problems.said_in_the_morning(channel, today)
                continue
            # Where it is told once more after a while, this was it.
            first = [item for item in items if channel not in item.get("again", {})] if hears.again_after(settings) else []
            subject, text = writer.still(items, now, way.short)
            self._send(channel, now, partial(messages.send, way.channel, self._leads_to(items, way.settings), subject, text, "alert.reminder", {"problems": self._payload(items, writer)}), partial(self._reminded, channel, today, first))

    def _reminded(self, channel: str, today: str, first: list[dict[str, Any]], when: float) -> None:
        if first:
            self.problems.told_again(first, channel, when)
        self.problems.said_in_the_morning(channel, today)

    def tell_warranties(self, now: float) -> None:
        """Nobody has to get up for this, so whoever wants only what is urgent does not hear of it."""
        settings, writer = self.settings(), self.writer()
        if not self.warranties or "warranty.ends" not in (settings.get("enabled_events") or []):
            return
        there = [way for way in ways.of(settings) if "warranty.ends" in way.kinds and not way.urgent]
        local = datetime.fromtimestamp(now, writer.zone)
        # Nothing is ticked off while nobody can be told. Before a message that is late it looks again: somebody may have typed a new date since the morning.
        waiting = [way for way in there if self.retry.ready(way.id, now) and (self.warranties.day != str(local.date()) or self.warranties.news(way.id, now))]
        if not waiting or not WARRANTY_HOURS[0] <= local.hour < WARRANTY_HOURS[1] or hears.is_quiet(settings, local):
            return
        writer.language = settings.get("language") or "ko"
        try:
            self.warranties.look(now, local.date())
        except Exception as exc:  # noqa: BLE001 - The list of the servers comes from other programs. The next round tries again.
            log.debug("Could not look at the warranties: %s", exc)
            return
        for way in waiting:
            rows = self.warranties.news(way.id, now)
            if not rows:
                continue
            subject, text = writer.warranties(rows, local.date(), way.short)
            payload = [{**{key: row[key] for key in ("name", "label", "model", "tag", "until")}, "days": (date.fromisoformat(row["until"]) - local.date()).days} for row in rows]
            self._send(way.id, now, partial(messages.send, way.channel, way.settings, subject, text, "alert.warranty", {"warranties": payload}), _at_any_time(self.warranties.told, way.id, rows))

    def tell_calm(self, now: float) -> None:
        """Every week or every month: D-aquila is there, and so it goes. When this message does not come, something is broken."""
        settings, writer = self.settings(), self.writer()
        local = datetime.fromtimestamp(now, writer.zone)
        there = [way for way in ways.of(settings) if way.channel != "webhook"]  # A program would not notice that it is missing.
        day = ways.calm_day(settings, now, writer.zone)
        for way in there:
            if "counted" not in self.retry.known.get(way.id, {}):  # A new address gets its first one on the next Monday, and not in the middle of the week.
                self.retry.keep(way.id, counted=str(local.date()), calm=day)
        waiting = [way for way in there if day and self.retry.known.get(way.id, {}).get("calm") != day and self.retry.ready(way.id, now)]
        # Right after a start nobody has seen for long enough what is wrong.
        if not waiting or now - self._entered < CALM_AFTER or not ways.is_calm_hour(settings, local):
            return
        writer.language = settings.get("language") or "ko"
        calling, servers = self.problems.calling(now), self.count_servers()
        items = [row for row in self.problems.now(now) if row["key"] in calling]
        cut = [one for one in there if self._is_cut(one, there)]
        for way in waiting:
            # When it arrives through a server that was away, that is over for the others there as well.
            over = {way.id, *(one.id for one in ways.alike(way, cut))}
            here = [row for row in items if row["key"] not in {f"aquila.trouble:channel:{name}" for name in over}]
            subject, text = writer.calm(here, servers, ways.last_week(self.retry.known.get(way.id, {}), local.date()), settings["calm"], way.short, self.problems.paused(now))
            message = partial(messages.send, way.channel, way.settings, subject, text, "alert.calm", {"problems": self._payload(here, writer)})
            self._send(way.id, now, message, lambda _when, name=way.id: self.retry.keep(name, calm=day), counts=False)

    def _send(self, name: str, now: float, action: Callable[[], None], told: Callable[[float], None] = lambda _when: None, wait: bool = False, counts: bool = True) -> bool:
        """Give a message to its way. told: writes down who has it since when, as soon as it is out. wait: however long that takes. counts: whether it is one of those about which the message that all is well tells. False: it is not out, or nobody can say that yet."""
        moved = self._moved

        def out(when: float) -> None:
            told(when)
            if counts:
                self.retry.keep(name, **ways.counted(self.retry.known.get(name, {}), datetime.fromtimestamp(when, self.writer().zone).date()))

        return self._beside(name, lambda: self._deliver(name, now, moved, action, out), None if wait else SLOW_WAY)

    def _beside(self, way: str, work: Callable[[], bool], wait: float | None) -> bool:
        """Do this in a thread of its own, one at a time for each way. Twenty places can take one mail server, so a round waits for a few slow ones only. A mail server that takes the sign-in and then says nothing holds it for minutes, and the looks at the cluster have to go on. wait: None until it is done."""
        done: list[Any] = []
        left = threading.Event()  # Nobody waits for the outcome any more.

        def run() -> None:
            try:
                done.append(work())
            except BaseException as exc:  # noqa: BLE001 - whoever waits for it gets it.
                done.append(exc)
                if left.is_set():
                    log.exception("Could not send a message (%s)", way)
            finally:
                self.retry.arrived(way, thread)

        thread = threading.Thread(target=run, name="message", daemon=True)
        if not self.retry.leaves(way, thread):
            return False
        try:
            thread.start()
        except RuntimeError:  # No process is left for the moment. Better late looks than no message.
            run()
        else:
            begun = time.monotonic()
            thread.join(None if wait is None else min(wait, max(self._patience, 0)))
            if wait is not None:
                self._patience -= time.monotonic() - begun
        if not done:
            left.set()
            return False
        if isinstance(done[0], BaseException):
            raise done[0]
        return done[0]

    def _deliver(self, name: str, now: float, moved: float, action: Callable[[], None], told: Callable[[float], None]) -> bool:
        """now, moved: when that began by the clock of the alarms, and by how much it had been put right until then."""
        begun, changed, says, away = time.monotonic(), self.retry.changed.get(name), "", None
        partly = out = False
        try:
            action()
            out = True
        except messages.PartlySent as exc:
            says, partly, out = str(exc), True, True
        except messages.SendError as exc:
            says, away = str(exc), type(exc) if isinstance(exc, messages.NoWay) else None
        took = time.monotonic() - begun
        with self._moving:
            when = now + (took if took > SLOW_WAY else 0) + self._moved - moved  # The clock may have been put right meanwhile.
            if self.retry.changed.get(name) == changed:  # Otherwise it went to the old address, and says nothing about the new one.
                if partly:
                    self.retry.partly(name, when, says)
                else:
                    if out:
                        self.retry.works(name)
                    self.retry.note(name, when, says)
                    if away:
                        self.retry.no_way[name] = away
            if out:
                told(when)
        return out

    @staticmethod
    def _payload(items: list[dict[str, Any]], writer: Writer) -> list[dict[str, Any]]:
        return [
            {"kind": item["kind"], "title": writer.say(item["title"]), "detail": writer.say(item["detail"]), "since": item["since"], "ended": item.get("ended"), "solved": bool(item.get("ended")) and not item.get("how") and not item.get("once")}
            for item in items
        ]

    def tell_jobs(self, now: float) -> None:
        settings, news = self.settings(), self.jobs.news()
        if news and messages.mail_ready(settings) and self.retry.ready(JOB_MAILS, now):
            moved = self._moved
            self._beside(JOB_MAILS, lambda: self._mail_about_jobs(news, settings, now, moved), SLOW_WAY)

    def _mail_about_jobs(self, news: dict[str, list[dict[str, Any]]], settings: dict[str, Any], now: float, moved: float) -> bool:
        for address, items in news.items():
            if not self.retry.ready(address, now):
                continue
            for item in items:
                for task in item["news"][:20]:
                    if task["status"] == "failed" and not task["exit_code"]:
                        task["exit_code"] = self.job_exit(task["id"])
            writer = self.writer()
            writer.language = items[-1].get("language") or "ko"
            subject, text = writer.jobs(items)
            drawn = mail_look.drawn(subject, text, "bad", writer.language)
            if self._deliver(address, now, moved, partial(messages.send_mail, settings, [address], f"[D-aquila] {subject}", text, drawn=drawn), _at_any_time(self.jobs.told, items)):
                self.retry.record(JOB_MAILS, now)
            elif address in self.retry.no_way:  # It is the mail server and not this address. One try is enough: each can take half a minute, and nobody else gets a mail meanwhile.
                self.retry.note(JOB_MAILS, self.retry.last[address]["time"], self.retry.last[address]["detail"])
                break
        # Nobody needs to see who gets mail about jobs.
        for address in [name for name in list(self.retry.last) if not ways.is_way(name)]:
            self.retry.last.pop(address, None)
            self.retry.failing.pop(address, None)
            self.retry.no_way.pop(address, None)
        return True

    def status(self) -> dict[str, Any]:
        return {
            "problems": self.problems.open_problems(), "last": {name: last for name, last in list(self.retry.last.items()) if ways.is_way(name) and name != hears.NEXT}, "next": self.retry.last.get(hears.NEXT),
            "sent": {name: row["sent"] for name, row in self.retry.known.items() if "sent" in row},
            "looks": {name: {key: row["look"][key] for key in ("time", "ok", "partly", "detail", "wrong")} for name, row in self.retry.known.items() if "look" in row}, "alive": self.pulse.last, "watched_jobs": len(self.jobs.items),
        }

    def start(self) -> None:
        def work() -> None:
            reported = False
            while True:
                time.sleep(INTERVAL)
                try:
                    self.step()
                    reported = False
                except Exception:  # noqa: BLE001 - the watching must go on.
                    if not reported:
                        log.exception("Could not finish a round of watching")
                    reported = True

        threading.Thread(target=work, name="alerts", daemon=True).start()
