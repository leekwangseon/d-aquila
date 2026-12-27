"""The inspection report: every area of the cluster with what was looked at and how it is, on one page that somebody signs.

Nothing here asks anybody. d_aquila.py hands over what it knows already, and these functions put it into sentences that somebody
understands who is no computer person. The one rule above all others: what nobody could see is never called fine.
It gets a line of its own, "확인 못 함", with what it needs.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, tzinfo
from statistics import median
from typing import Any

from backend import alerts, gear, inside, language, services, signs, tasks, upkeep
from backend.hardware import natural


Row = dict[str, Any]
STATES = {"ok": "정상", "warn": "주의", "bad": "고장", "unknown": "확인 못 함"}
MOST_WRONG = 12  # So many are named in one line of the report. The others are counted.
MOST_IN_A_MAIL = 4
MOST_EVENTS = 15
OLD_LOOK = 300  # In seconds. The watching goes round every minute.
OLD_ANSWER = 7200  # Disks and boards are asked every few minutes. After this time somebody fell silent.
OLD_COPY = 2 * 86400

# In the order of the paper: part of the paper, name, and what is looked at.
AREAS = {
    "servers": ("cluster", "서버 상태", "서버마다 켜져 있고 응답하는지"),
    "inside": ("cluster", "서비스와 폴더", "멈춘 서비스, 빠진 폴더, 저절로 다시 켜진 서버가 없는지"),
    "slurm": ("cluster", "작업 관리 (Slurm)", "작업을 나누어 주는 프로그램과 그 노드가 일할 수 있는지"),
    "gpus": ("cluster", "GPU", "있던 GPU가 모두 보이고 고장이나 과열이 없는지"),
    "links": ("cluster", "네트워크 연결", "케이블이 이어져 있고 원래 속도가 나오는지"),
    "clocks": ("cluster", "서버 시계", "서버들의 시계가 서로 맞는지"),
    "services": ("cluster", "서비스와 정기 작업", "지켜보는 서비스가 답하고 정기 작업이 제때 끝났는지"),
    "space": ("storage", "남은 저장 공간", "가득 찬 곳이 없는지"),
    "storage": ("storage", "저장소 서버", "파일을 나누어 주는 서버가 답하는지"),
    "disks": ("storage", "디스크", "고장 났거나 이상 징후가 있는 디스크가 없는지"),
    "parts": ("room", "서버 부품", "팬, 전원 장치, 메모리 같은 부품에 고장이 없는지"),
    "gear": ("room", "스위치와 전원 장치", "스위치, UPS, 랙 전원 장치가 답하고 고장이나 정전이 없는지"),
    "room": ("room", "서버실 온도와 전력", "서버에 들어가는 공기가 너무 덥지 않은지"),
    "warranty": ("room", "보증 기간", "보증이 끝났거나 곧 끝나는 장비가 없는지"),
    "watching": ("aquila", "살펴보기", "D-aquila가 쉬지 않고 살펴보고 있는지"),
    "collecting": ("aquila", "값 모으기", "서버의 값을 모으는 프로그램이 모두 답하는지"),
    "alarms": ("aquila", "장애 알림", "장애가 났을 때 사람에게 알림이 가는지"),
    "copies": ("aquila", "기록과 사본", "기록이 남고 날마다 사본이 생기는지"),
}
GROUPS = {"cluster": "서버와 작업", "storage": "저장 장치", "room": "장비와 서버실", "aquila": "D-aquila"}

NO_ANSWER = "Prometheus가 답하지 않아 물어보지 못했습니다. Prometheus가 돌고 있는지 확인하세요."
NEEDS_EXPORTER = "그 서버에서 node_exporter가 돌고 있고 Prometheus가 그 값을 모아야 볼 수 있습니다."
NEEDS_PROGRAM = "그 서버에 디스크와 서비스를 읽는 프로그램이 있어야 볼 수 있습니다. 설치 명령은 관리/설정의 '연결'에 나옵니다."
BOARD_SILENT = "서버 관리 보드가 답하지 않습니다. 그 보드의 주소, 계정, 네트워크를 확인하세요."
IN_A_MOMENT = "2분 뒤에 이 보고서를 다시 만드세요."
DEVICE_REFUSES = "관리/설정의 '연결'에서 그 장비의 계정을 다시 적으세요."
NEEDS_BOARD = "서버 관리 보드(BMC: iDRAC, iLO 등)의 계정을 D-aquila 서버의 파일에 적으면 볼 수 있습니다. 적는 방법은 설명서(README)의 '전력'에 있습니다."


@dataclass
class Facts:
    """What d_aquila.py knows now. None: that question got no answer this time, which is something else than an empty one."""

    now: float
    zone: tzinfo | None = None
    looked: float | None = None  # How many seconds ago the last round of the watching was. None: there was none since the start.
    problems: list[Row] | None = None  # alerts.ProblemBook.now()
    servers: list[Row] | None = None  # name, label, on, asleep, planned, virtual, own, gpu_total, gpus (seen now), hottest
    noted: list[str] = field(default_factory=list)  # Servers that were there before, and that nobody names now.
    windows: bool = False
    prometheus: str = "none"  # "ok", "away" (it used to answer) or "none"
    inside: dict[str, dict[str, list[str]]] | None = None  # Server -> the services that had "stopped" and the folders that were "missing" before D-aquila looked for the first time. Only servers that could tell about both just now.
    slurm: str = "none"
    nodes: list[Row] | None = None  # name, condition, planned
    gpus: dict[str, int] = field(default_factory=dict)  # Server -> how many it used to have.
    links: int | None = None  # So many connections of servers that answer now.
    links_known: int = 0
    damage: bool = False  # Whether somebody could look for connections that come and go, or that damage what goes through them.
    counted: int | None = None  # So many servers count the errors of their memory.
    clocks: int | None = None
    spaces: list[Row] | None = None  # name, percent, silent
    spaces_of: set[str] = field(default_factory=set)  # The servers whose disks somebody measured just now.
    storage: list[Row] | None = None  # name, state
    disks: list[Row] | None = None  # place, box, name, state, why, server, looked
    hidden: list[Row] = field(default_factory=list)  # servers (labels), card, todo. Disks behind a RAID card that nobody can see through.
    tells: set[str] = field(default_factory=set)  # The servers that say themselves whether they see all their disks. One of them that is neither above nor has any disk has none.
    parts: list[Row] | None = None  # name, label, count, old, bad and warn (lists of names)
    gear: list[Row] | None = field(default_factory=list)  # server, label, kind, reach, load, wrong (titles and levels). Nothing where nobody asks such a device.
    services: list[Row] | None = field(default_factory=list)  # id, name, state: the services and the tasks on the lists, see services.py and tasks.py
    air: dict[str, float] | None = None
    watts: float | None = None
    limits: alerts.Limits = field(default_factory=alerts.Limits)
    programs: list[Row] | None = None  # name, up, answered, resting (silent because its node is in maintenance or asleep)
    ways: list[str] | None = None  # The ways in which somebody hears of a problem.
    ways_last: dict[str, Row] = field(default_factory=dict)
    copies: list[Row] | None = None  # The newest first.
    copy_trouble: str = ""
    copied_away: float = 0  # When the last one was brought to another place. 0: never, or nobody has set that up.
    warranty: list[Row] | None = None  # label, until, days
    undated: int = 0


# ---------------------------------------------------------------------------
# One line
# ---------------------------------------------------------------------------


def line(area: str, state: str, says: Iterable[str], wrong: Iterable[Row] = (), needs: str = "", lost: bool = False) -> Row:
    """lost: it could be seen before. Somebody has to look why, while what was never set up is only told."""
    wrong = sorted(wrong, key=lambda one: (one["state"] != "bad", one["since"] or 0))
    group, name, about = AREAS[area]
    return {
        "id": area, "group": group, "name": name, "about": about, "state": state, "says": [text for text in says if text],
        "wrong": wrong[:MOST_WRONG], "count": len(wrong), "bad": sum(one["state"] == "bad" for one in wrong), "needs": needs, "lost": lost,
    }


def unseen(area: str, says: str, needs: str, lost: bool = False) -> Row:
    return line(area, "unknown", [says], needs=needs, lost=lost)


def judged(area: str, fine: str, looked_at: str, wrong: list[Row], more: Iterable[str] = ()) -> Row:
    """fine: the sentence when nothing is wrong. looked_at: how many there were, for the one when something is."""
    if not wrong:
        return line(area, "ok", [fine, *more])
    return line(area, "bad" if any(one["state"] == "bad" for one in wrong) else "warn", [looked_at, *more], wrong)


def trouble(problem: Mapping[str, Any]) -> Row:
    """What has only just begun may be over in a minute. The line says so, but nobody signs that nothing is broken meanwhile."""
    return {"title": problem["title"], "detail": problem["detail"], "since": problem["since"], "state": "bad" if problem["urgent"] else "warn", "taken": bool(problem.get("taken")), "new": not problem["sure"]}


def found_here(title: str, detail: str = "", state: str = "warn", since: float | None = None) -> Row:
    """Something that is wrong in the numbers, but that no alarm speaks of (yet)."""
    return {"title": title, "detail": detail, "since": since, "state": state, "taken": False, "new": False}


def moment(seconds: float, zone: tzinfo | None) -> str:
    return datetime.fromtimestamp(seconds, zone).strftime("%Y-%m-%d %H:%M")


def in_order(names: Iterable[str]) -> str:
    return alerts.listed(sorted(set(names), key=natural))


# ---------------------------------------------------------------------------
# The areas
# ---------------------------------------------------------------------------


NOT_READ = ("지금 읽지 못했습니다.", "잠시 뒤 다시 확인하세요. 그래도 그대로면 D-aquila 서버의 로그를 확인하세요.")


class Sheet:
    def __init__(self, facts: Facts) -> None:
        self.facts = facts
        self.left = {problem["key"]: problem for problem in facts.problems or []}
        self.rows: list[Row] = []

    def make(self) -> list[Row]:
        for area in AREAS:
            before = len(self.rows)
            try:
                getattr(self, area)()
            except Exception:  # noqa: BLE001 - one strange value must not take the whole sheet away, and its area is not fine then.
                alerts.log.exception("Could not judge an area of the inspection: %s", area)
                del self.rows[before:]
                self.unseen(area, *NOT_READ, lost=True)
        if self.left:  # A new kind of alarm that nobody thought of here.
            self.judged("watching", "", "이 밖에도 장애가 있습니다.", [trouble(problem) for problem in self.left.values()])
        order = {area: place for place, area in enumerate(AREAS)}
        return sorted(self.rows, key=lambda row: order[row["id"]])

    def judged(self, *args: Any) -> None:
        self.rows.append(judged(*args))

    def unseen(self, area: str, says: str, needs: str, lost: bool = False) -> None:
        # Right after the start the first look is still under way. Nobody needs to go and check a program for that.
        if self.facts.looked is None and (needs == BOARD_SILENT or (needs == NEEDS_EXPORTER and self.facts.prometheus == "ok")):
            needs, lost = IN_A_MOMENT, True
        self.rows.append(unseen(area, says, needs, lost))

    def take(self, wanted: Callable[[Mapping[str, Any]], bool]) -> list[Row]:
        """The problems of this sort. Each one is told only once."""
        return [self.left.pop(key) for key in [key for key, problem in self.left.items() if wanted(problem)]]

    def of(self, *kinds: str) -> list[Row]:
        return self.take(lambda problem: problem["kind"] in kinds)

    @property
    def away(self) -> bool:
        return self.facts.prometheus == "away"

    @property
    def real(self) -> bool:
        """Whether there is any server that is no virtual one. Cables, fans and the air belong to somebody else then."""
        return not self.facts.servers or any(not server["virtual"] for server in self.facts.servers)

    # --- servers and jobs ---

    def servers(self) -> None:
        facts = self.facts
        if facts.servers is None:
            self.unseen("servers", *NOT_READ, lost=True)
            return
        on = {server["name"] for server in facts.servers if server["on"] is True}
        # When only the program of Slurm stopped, the server itself is on. That one stands beside Slurm.
        told = self.take(lambda problem: problem["kind"] == "server.down" or (problem["kind"] == "node.down" and problem["server"] not in on))
        named = {problem["server"] for problem in told}
        wrong = [trouble(problem) for problem in told]
        wrong += [found_here(f"{server['label']} 응답 없음", state="bad") for server in facts.servers if server["on"] is False and not server["asleep"] and not server["planned"] and server["name"] not in named]
        dark = [server["label"] for server in facts.servers if server["on"] is None and server["name"] not in named] + [name for name in facts.noted if name not in named]
        asleep = sum(server["on"] is False and server["asleep"] for server in facts.servers)
        planned = sum(server["on"] is False and server["planned"] and not server["asleep"] and server["name"] not in named for server in facts.servers)
        if on or asleep or planned or wrong:
            fine = "서버 1대가 켜져 있고 응답합니다." if len(on) == 1 else f"서버 {len(on)}대가 모두 켜져 있고 응답합니다."
            rest = f"전기를 아끼려고 쉬게 한 서버가 {asleep}대 있습니다. 고장이 아닙니다." if asleep else ""
            stopped = f"미리 정한 점검 때문에 꺼진 서버가 {planned}대 있습니다." if planned else ""
            self.judged("servers", fine if on else "", f"서버 {len(on) + asleep + planned + len(wrong)}대 중 {len(on)}대가 켜져 있습니다.", wrong, [rest, stopped])
        if dark or not facts.servers:
            says = f"서버 {len(dark)}대가 켜져 있는지 알 수 없습니다: {in_order(dark)}" if dark else "켜져 있는지 볼 수 있는 서버가 없습니다."
            self.unseen("servers", says, NO_ANSWER if self.away else NEEDS_EXPORTER, lost=self.away)

    def inside(self) -> None:
        facts = self.facts
        wrong = [trouble(problem) for problem in self.take(lambda problem: inside.thing_of(problem["key"]) is not None)]
        heard = facts.inside or {}
        stopped, missing = ([f"{server} {name}" for server, about in heard.items() for name in about[part]] for part in ("stopped", "missing"))
        if heard or wrong:
            notes = [
                f"D-aquila가 살펴보기 전부터 멈춰 있던 서비스가 {len(stopped)}개 있습니다: {in_order(stopped)}" if stopped else "",
                f"D-aquila가 살펴보기 전부터 빠져 있던 폴더가 {len(missing)}개 있습니다: {in_order(missing)}" if missing else "",
            ]
            self.judged("inside", f"서버 {len(heard)}대에 새로 멈춘 서비스나 빠진 폴더가 없습니다.", f"서버 {len(heard)}대의 서비스와 폴더를 확인했습니다.", wrong, notes)
        dark = [server["label"] for server in facts.servers or [] if server["on"] is True and server["label"] not in heard]
        if dark and not facts.windows:
            self.unseen("inside", f"서버 {len(dark)}대의 서비스와 폴더는 알 수 없습니다: {in_order(dark)}", NO_ANSWER if self.away else NEEDS_PROGRAM, lost=self.away)

    def slurm(self) -> None:
        facts = self.facts
        told = self.of("slurm.down", "node.drain", "node.down")
        if (facts.slurm == "none" or facts.slurm == "ok" and not facts.nodes) and not told:
            return
        wrong = [trouble(problem) for problem in told]
        if facts.slurm == "away" or not facts.nodes:
            says = "Slurm이 답하지 않아 노드의 상태를 알 수 없습니다."
            if any(problem["key"] == "slurm.down:slurm" for problem in told):
                self.judged("slurm", "", says, wrong)
            else:
                if wrong:
                    self.judged("slurm", "", "Slurm이 마지막으로 알린 것입니다.", wrong)
                self.unseen("slurm", says, "Slurm 관리 서비스(slurmctld)가 돌고 있는지 확인하세요.", lost=True)
            return
        usable = sum(node["condition"] in {"idle", "busy"} and not node["planned"] for node in facts.nodes)
        planned = sum(bool(node["planned"]) for node in facts.nodes)
        # Those that the line of the servers names, or that have only just stopped, cannot be used either.
        named = {problem["server"] for problem in told}
        others = [node["name"] for node in facts.nodes if node["condition"] in {"down", "warn"} and not node["planned"] and node["name"] not in named]
        if others:
            wrong.append(found_here(f"작업에 쓸 수 없는 노드 {len(others)}대", in_order(others)))
        self.judged("slurm", f"노드 {usable}대를 모두 작업에 쓸 수 있습니다.", f"노드 {len(facts.nodes)}대 중 {usable}대를 작업에 쓸 수 있습니다.", wrong, [f"미리 정한 점검 때문에 쉬는 노드가 {planned}대 있습니다." if planned else ""])

    def gpus(self) -> None:
        facts = self.facts
        told = self.of("gpu.failed", "gpu.hot")
        wrong, named = [trouble(problem) for problem in told], {problem["server"] for problem in told if problem["kind"] == "gpu.failed"}
        if facts.servers is None:
            if facts.gpus or wrong:
                self.unseen("gpus", *NOT_READ, lost=True)
            return
        seen = 0
        off, lost, never = {}, {}, {}  # Name of the server -> how many of its cards nobody sees.
        for server in facts.servers:
            usual = max(int(server["gpu_total"] or 0), int(facts.gpus.get(server["name"], 0)))
            seen += server["gpus"]
            missing = max(0, usual - server["gpus"])
            if missing and (server["on"] is False or server["name"] not in named):  # Otherwise an alarm speaks of it.
                of_these = off if server["on"] is False else lost if server["gpus"] or server["name"] in facts.gpus else never
                of_these[server["label"]] = missing
        lost.update({name: count for name, count in facts.gpus.items() if count and name not in {server["name"] for server in facts.servers}})
        warmest = max((server for server in facts.servers if server.get("hottest") is not None), key=lambda server: server["hottest"], default=None)
        heat = f"가장 뜨거운 GPU: {warmest['hottest']:.0f}°C ({warmest['label']})" if warmest else ""
        if seen or wrong:
            self.judged("gpus", f"GPU {seen}장이 보이고 고장이나 과열이 없습니다.", f"GPU {seen}장이 보입니다.", wrong, [heat])
        if off:
            self.unseen("gpus", f"꺼진 서버에 있는 GPU {sum(off.values())}장은 확인하지 못했습니다: {in_order(off)}", "서버가 켜지면 다시 확인합니다.", lost=True)
        if lost:
            self.unseen("gpus", f"GPU {sum(lost.values())}장이 지금 어떤지 알 수 없습니다: {in_order(lost)}", NO_ANSWER if self.away else "그 서버에서 GPU 측정 프로그램이 돌고 있는지 확인하세요.", lost=True)
        if never:
            self.unseen("gpus", f"GPU {sum(never.values())}장에 고장이 있는지 볼 수 없습니다: {in_order(never)}", NO_ANSWER if self.away else "그 서버에서 GPU 측정 프로그램(NVIDIA는 dcgm-exporter)이 돌고 있어야 볼 수 있습니다.", lost=self.away)

    def links(self) -> None:
        facts = self.facts
        wrong = [trouble(problem) for problem in self.take(lambda problem: problem["kind"] == "link.down" and not gear.is_gear(problem.get("server")))]
        if facts.links or wrong:
            self.judged("links", f"네트워크 연결 {facts.links}개가 모두 이어져 있고 속도도 그대로입니다.", f"네트워크 연결 {facts.links or len(wrong)}개를 확인했습니다.", wrong, ["자꾸 끊기거나 전송 오류가 늘고 있는 연결도 없습니다."] if facts.damage and not wrong else [])
        if not facts.links and self.real and not facts.windows:
            if self.away or facts.links_known:
                self.unseen("links", "네트워크 연결이 지금 어떤지 알 수 없습니다.", NO_ANSWER if self.away else NEEDS_EXPORTER, lost=True)
            else:
                self.unseen("links", "네트워크 연결이 어떤지 볼 수 없습니다.", NEEDS_EXPORTER)

    def clocks(self) -> None:
        facts = self.facts
        wrong = [trouble(problem) for problem in self.of("clock.wrong")]
        if facts.clocks or wrong:
            self.judged("clocks", "서버의 시계가 맞습니다." if facts.clocks == 1 else f"서버 {facts.clocks}대의 시계가 서로 맞습니다.", f"서버 {facts.clocks or len(wrong)}대의 시계를 확인했습니다.", wrong)
        if not facts.clocks and not facts.windows:
            self.unseen("clocks", "서버의 시계가 맞는지 알 수 없습니다.", NO_ANSWER if self.away else NEEDS_EXPORTER, lost=self.away)

    # --- storage ---

    def space(self) -> None:
        facts = self.facts
        told = self.of("disk.full")
        if not facts.storage:  # The shares of a file server belong here where there is no line for the servers of the storage.
            told += self.of("storage.down")
        wrong = [trouble(problem) for problem in told]
        if facts.spaces is None:
            self.unseen("space", *NOT_READ, lost=True)
            return
        measured = [place for place in facts.spaces if not place["silent"] and place["percent"] is not None]
        silent = [place["name"] for place in facts.spaces if place["silent"]]
        if not told:
            wrong += [found_here(f"{place['name']} {place['percent']:.0f}% 사용") for place in measured if place["percent"] >= facts.limits.storage]
        fullest = max(measured, key=lambda place: place["percent"], default=None)
        if measured or wrong:
            self.judged("space", f"저장 공간 {len(measured)}곳에 모두 여유가 있습니다.", f"저장 공간 {len(measured)}곳을 확인했습니다.", wrong, [f"가장 많이 찬 곳: {fullest['name']} {fullest['percent']:.0f}%" if fullest else ""])
        if silent:
            self.unseen("space", f"답하지 않는 저장 공간이 {len(silent)}곳 있습니다: {in_order(silent)}", "그 저장 공간을 나누어 주는 서버와 네트워크를 확인하세요.", lost=True)
        blind = [server["label"] for server in facts.servers or [] if server["on"] is not False and not server["own"] and server["name"] not in facts.spaces_of]
        blind += facts.noted
        if blind and not facts.windows:
            self.unseen("space", f"서버 {len(set(blind))}대의 디스크가 얼마나 찼는지 알 수 없습니다: {in_order(blind)}", NO_ANSWER if self.away else NEEDS_EXPORTER, lost=self.away)

    def storage(self) -> None:
        facts = self.facts
        if facts.storage is None:
            self.unseen("storage", *NOT_READ, lost=True)
            return
        if not facts.storage:
            return
        wrong = [trouble(problem) for problem in self.of("storage.down")]
        known = [server for server in facts.storage if server["state"] != "unknown"]
        dark = [server["name"] for server in facts.storage if server["state"] == "unknown"]
        broken = [server["name"] for server in known if server["state"] in {"away", "part"}]
        if broken and not wrong:
            wrong = [found_here(f"{name} 저장소 서버 응답 없음", state="bad") for name in broken]
        if known or wrong:
            self.judged("storage", f"저장소 서버 {len(known)}대가 모두 답합니다.", f"저장소 서버 {len(facts.storage)}대 중 {len(known) - len(broken)}대가 답합니다.", wrong)
        if dark:
            self.unseen("storage", f"저장소 서버 {len(dark)}대가 답하는지 알 수 없습니다: {in_order(dark)}", "저장소가 D-aquila 서버에 연결(마운트)되어 있는지 확인하세요.", lost=True)

    def disks(self) -> None:
        facts = self.facts
        told = self.of("disk.failed")
        wrong = [trouble(problem) for problem in told]
        if facts.disks is None:
            self.unseen("disks", *NOT_READ, lost=True)
            return
        there = [disk for disk in facts.disks if disk["state"] != "empty"]
        silent = [disk for disk in there if facts.now - disk["looked"] >= OLD_ANSWER]
        fresh = [disk for disk in there if facts.now - disk["looked"] < OLD_ANSWER]
        seen = [disk for disk in fresh if disk["state"] != "unknown"]
        mute = len(fresh) - len(seen)
        named = {problem["key"].partition(":")[2].removesuffix(" weak") for problem in told}
        for disk in seen:
            if disk["state"] in {"failed", "warn"} and disk["place"] not in named:
                wrong.append(found_here(f"{disk['name']} 디스크 고장", disk["why"], "bad") if disk["state"] == "failed" else found_here(f"{disk['name']} 디스크 이상 징후", disk["why"]))
        rebuilt = sum(disk["state"] == "rebuild" for disk in seen)
        if seen or wrong:
            self.judged("disks", f"디스크 {len(seen)}개가 모두 정상입니다.", f"디스크 {len(seen)}개를 확인했습니다.", wrong, [f"자료를 다시 채우고 있는 디스크가 {rebuilt}개 있습니다. 끝날 때까지 다른 디스크를 빼지 마세요." if rebuilt else ""])
        if silent:
            self.unseen("disks", f"디스크 {len(silent)}개가 지금 어떤지 알 수 없습니다: {in_order(disk['box'] for disk in silent)}", "두 시간 넘게 응답이 없습니다. 그 장비가 켜져 있고 네트워크가 이어져 있는지 확인하세요.", lost=True)
        if mute:
            self.unseen("disks", f"디스크 {mute}개는 상태를 알려 주지 않습니다.", "디스크 앞의 표시등을 직접 보고 확인하세요.")
        for row in facts.hidden:
            self.unseen("disks", f"서버 {len(row['servers'])}대는 디스크가 RAID 컨트롤러({row['card']}) 뒤에 있어서 고장이 있는지 볼 수 없습니다: {in_order(row['servers'])}", row["todo"])
        heard = {disk["server"] for disk in there if disk["server"]} | facts.tells
        blind = [server["label"] for server in facts.servers or [] if server["name"].split(".")[0] not in heard and not server["virtual"]]
        if blind and not facts.windows:
            self.unseen("disks", f"서버 {len(blind)}대의 디스크에 고장이 있는지 볼 수 없습니다: {in_order(blind)}", "그 서버에 D-aquila의 측정 프로그램을 설치하거나, 서버 관리 보드(BMC: iDRAC, iLO 등)의 계정을 적으면 볼 수 있습니다.")

    # --- hardware ---

    def parts(self) -> None:
        facts = self.facts
        told = self.of("part.failed")
        wrong = [trouble(problem) for problem in told]
        if facts.windows and not wrong:
            return
        known = f"서버 {len({problem['server'] for problem in told})}대의 부품에 문제가 있습니다."  # What stands there when nobody can say how many parts were looked at.
        if facts.parts is None:
            if wrong:
                self.judged("parts", "", known, wrong)
            self.unseen("parts", *NOT_READ, lost=True)
            return
        seen = [server for server in facts.parts if server["count"]]
        lost = [server["label"] for server in facts.parts if not server["count"] and server["old"]]
        never = [server["label"] for server in facts.parts if not server["count"] and not server["old"]]
        named = {problem["server"] for problem in told if not signs.is_mine(problem["key"])}
        for server in seen:
            if server["name"] not in named:
                wrong += [found_here(f"{server['label']} 부품 고장: {name}", state="bad") for name in server["bad"]]
                wrong += [found_here(f"{server['label']} 부품 이상 징후: {name}") for name in server["warn"]]
        if not seen and facts.counted:
            self.judged("parts", f"서버 {facts.counted}대의 메모리 오류 기록에 고장 징후가 없습니다.", f"서버 {facts.counted}대의 메모리 오류 기록을 확인했습니다.", wrong)
        elif seen:
            count = sum(server["count"] for server in seen)
            self.judged("parts", f"서버 {len(seen)}대의 부품 {count}개가 모두 정상입니다.", f"서버 {len(seen)}대의 부품 {count}개를 확인했습니다.", wrong, [f"서버 {facts.counted}대의 메모리 오류 기록도 확인했습니다."] if facts.counted else [])
        elif wrong:
            self.judged("parts", "", known, wrong)
        if lost:
            self.unseen("parts", f"서버 {len(lost)}대의 부품이 지금 어떤지 알 수 없습니다: {in_order(lost)}", BOARD_SILENT, lost=True)
        if never:
            self.unseen("parts", f"서버 {len(never)}대의 부품에 고장이 있는지 볼 수 없습니다: {in_order(never)}", NEEDS_BOARD)

    def gear(self) -> None:
        """The switches, UPS and power units, with the ports of the switches."""
        told = self.take(lambda problem: gear.is_gear(problem.get("server")))
        wrong, named = [trouble(problem) for problem in told], {problem["server"] for problem in told}
        if self.facts.gear is None:
            self.unseen("gear", *NOT_READ, lost=True)
            return
        of = lambda reach: [device for device in self.facts.gear or () if device["reach"] == reach]
        for device in self.facts.gear:
            if device["server"] not in named:  # The alarms wait a little before they speak of it.
                wrong += [found_here(f"{device['label']} {title}", state=level) for title, level in device["wrong"]]
        seen, loads = of("ok"), [device["load"] for device in of("ok") if device["kind"] == gear.UPS and device.get("load") is not None]
        if seen or wrong:
            count = len(seen) + len(of("silent"))
            self.judged("gear", f"장비 {count}대가 모두 답하고 고장이나 정전이 없습니다.", f"장비 {count or len(wrong)}대를 확인했습니다.", wrong, [f"부하가 가장 높은 UPS는 {max(loads):.0f}%입니다."] if loads else [])
        for reach, says, needs in (("refused", "계정을 거절하는 장비가 {}대 있습니다: {}", DEVICE_REFUSES), ("new", "아직 읽지 못한 장비가 {}대 있습니다: {}", IN_A_MOMENT)):
            if names := [device["label"] for device in of(reach)]:
                self.unseen("gear", says.format(len(names), in_order(names)), needs, lost=True)

    def services(self) -> None:
        told, rows = self.of(*services.KINDS, *tasks.KINDS), self.facts.services
        wrong, named = [trouble(problem) for problem in told], {problem["key"].partition(":")[2].removesuffix(" weak") for problem in told}
        if rows is None:
            self.unseen("services", *NOT_READ, lost=True)
            return
        if "every" not in named:  # The alarms wait a little before they speak of it.
            wrong += [found_here(f"{row['name']} 서비스 이상") for row in rows if row["state"] == "bad" and row["id"] not in named]
        fine = sum(row["state"] == "ok" for row in rows)
        if fine or wrong:
            self.judged("services", f"서비스와 정기 작업 {fine}개가 모두 정상입니다.", f"서비스와 정기 작업 {len(rows)}개를 확인했습니다.", wrong)
        if names := [row["name"] for row in rows if row["state"] == "new"]:
            self.unseen("services", f"아직 확인하지 못한 서비스와 정기 작업이 {len(names)}개 있습니다: {in_order(names)}", "정기 작업은 끝났다는 신호가 처음 온 뒤부터 확인합니다.", lost=False)

    def room(self) -> None:
        facts = self.facts
        wrong = [trouble(problem) for problem in self.of("room.hot")]
        watts = f"지금 쓰는 전력: {facts.watts / 1000:.1f}kW" if facts.watts else ""
        air = [celsius for celsius in (facts.air or {}).values() if 5 <= celsius <= 75]
        if air or wrong:
            warm = ""
            if air:
                middle = median(air)
                warm = f"서버에 들어가는 공기: {middle:.0f}°C (서버 {len(air)}대에서 측정)"
                if middle >= facts.limits.room and not wrong:
                    wrong = [found_here(f"서버실이 너무 더움 ({middle:.0f}°C)")]
            self.judged("room", f"{facts.limits.room}°C보다 낮아 정상입니다.", f"{facts.limits.room}°C부터 너무 더운 것으로 봅니다.", wrong, [warm, watts])
        elif self.real and not facts.windows:
            row = unseen("room", "서버실의 온도를 볼 수 없습니다.", NOT_READ[1] if facts.air is None else NEEDS_BOARD, lost=facts.air is None)
            row["says"] += [watts] if watts else []
            self.rows.append(row)

    def warranty(self) -> None:
        facts = self.facts
        if facts.warranty is None:
            self.unseen("warranty", *NOT_READ, lost=True)
            return
        ends: dict[tuple[int, str], list[str]] = {}  # What was bought together ends together, and is one line.
        for row in facts.warranty:
            if row["days"] <= upkeep.SOON:
                ends.setdefault((row["days"], row["until"]), []).append(row["label"])
        wrong = [found_here(f"보증이 끝남: {until}" if days < 0 else f"보증이 곧 끝남: {until}", in_order(names)) for (days, until), names in sorted(ends.items())]
        if facts.warranty:
            self.judged("warranty", f"보증 날짜를 적은 장비 {len(facts.warranty)}대 모두 {upkeep.SOON}일 넘게 남았습니다.", f"보증 날짜를 적은 장비 {len(facts.warranty)}대를 확인했습니다.", wrong)
        if facts.undated:
            self.unseen("warranty", f"장비 {facts.undated}대는 보증이 언제 끝나는지 모릅니다.", "관리/설정의 '장비 보증'에 끝나는 날짜를 적으면 볼 수 있습니다.")

    # --- D-aquila itself ---

    def watching(self) -> None:
        looked = self.facts.looked
        if self.facts.problems is None or looked is None:
            self.unseen("watching", "D-aquila가 켜진 뒤 아직 한 번도 다 살펴보지 못했습니다.", IN_A_MOMENT, lost=True)
        elif looked > OLD_LOOK:
            self.unseen("watching", f"D-aquila가 {round(looked / 60)}분 동안 살펴보지 못했습니다. 위의 결과는 그보다 오래된 것일 수 있습니다.", "D-aquila를 다시 켜고, 그래도 그대로면 로그를 확인하세요.", lost=True)
        else:
            self.judged("watching", "1분마다 살펴보고 있습니다.", "", [])

    def collecting(self) -> None:
        facts = self.facts
        wrong = [trouble(problem) for problem in self.of("target.down")]
        if facts.windows:
            return
        if self.away or facts.programs is None:
            says = "Prometheus가 답하지 않아 서버의 값을 모으지 못합니다."
            if wrong:
                self.judged("collecting", "", says, wrong)
            else:
                self.unseen("collecting", says, "Prometheus가 돌고 있는지 확인하세요.", lost=True)
            return
        if not facts.programs:
            self.unseen("collecting", "다른 서버의 값을 모으지 않고 있습니다.", "Prometheus와 node_exporter가 있어야 모을 수 있습니다. 이 서버의 값은 그것이 없어도 볼 수 있습니다.")
            return
        # One that stops with its node is still set up, but nobody waits for its answer.
        resting = sum(bool(row.get("resting")) for row in facts.programs)
        answered = [row for row in facts.programs if row["answered"] and not row.get("resting")]
        silent = [row["name"] for row in answered if not row["up"]]
        never = [row["name"] for row in facts.programs if not row["answered"]]
        if silent and not wrong:
            wrong = [found_here(f"측정 프로그램 {len(silent)}개 응답 없음", in_order(silent))]
        if answered or resting or wrong:
            rest = f"점검 중이거나 절전으로 꺼 둔 노드의 측정 프로그램 {resting}개는 지금 답하지 않습니다. 고장이 아닙니다." if resting else ""
            self.judged("collecting", f"측정 프로그램 {len(answered)}개가 모두 답합니다." if answered else "", f"측정 프로그램 {len(answered)}개 중 {len(answered) - len(silent)}개가 답합니다." if answered else "", wrong, [rest])
        if never:
            self.unseen("collecting", f"한 번도 답한 적이 없는 측정 프로그램이 있습니다: {in_order(never)}", "그 서버에 측정 프로그램을 설치했는지 확인하세요.")

    def alarms(self) -> None:
        facts = self.facts
        wrong = [trouble(problem) for problem in self.take(lambda problem: problem["key"].startswith("aquila.trouble:channel:") or problem["key"] == "aquila.trouble:report weak")]
        if facts.ways is None:
            self.unseen("alarms", *NOT_READ, lost=True)
            return
        if not facts.ways:
            nobody = found_here("지금은 장애가 나도 아무에게도 알림이 가지 않습니다.", "관리/설정의 '장애 알림'에서 받을 사람을 적으세요.")
            self.judged("alarms", "", "알림을 보내는 방법이 모두 꺼져 있습니다.", [nobody, *wrong])
            return
        tried = [facts.ways_last[name] for name in facts.ways if name in facts.ways_last]
        failed = min((row for row in tried if not row["ok"]), key=lambda row: bool(row.get("partly")), default=None)  # First the way on which nobody got anything.
        if failed and not wrong:
            wrong = [found_here("마지막 알림이 일부에게만 나감" if failed.get("partly") else "마지막 알림이 나가지 않음", str(failed.get("detail") or "")[:300], since=failed["time"])]
        got_out = max((row["time"] for row in tried if row["ok"] or row.get("partly")), default=None)
        if tried or wrong:
            self.judged("alarms", f"알림을 보내는 방법 {len(facts.ways)}가지가 켜져 있고, 마지막 알림도 잘 나갔습니다.", f"알림을 보내는 방법 {len(facts.ways)}가지가 켜져 있습니다.", wrong, [f"마지막으로 보낸 시각: {moment(got_out, facts.zone)}" if got_out else ""])
        else:
            self.unseen("alarms", "알림을 켰지만 정말 나가는지는 아직 모릅니다. D-aquila가 켜진 뒤로 보낸 알림이 없습니다.", "관리/설정의 '장애 알림'에서 시험 알림을 보내 보세요.")

    def copies(self) -> None:
        facts = self.facts
        wrong = [trouble(problem) for problem in self.of("aquila.trouble", "aquila.off")]
        if facts.copies is None:
            self.unseen("copies", *NOT_READ, lost=True)
            return
        newest = facts.copies[0] if facts.copies else None
        if facts.copy_trouble and not wrong:
            wrong = [found_here("D-aquila 자료의 사본을 만들지 못함", facts.copy_trouble)]
        if newest and facts.now - newest["time"] > OLD_COPY and not wrong:
            wrong = [found_here(f"마지막 사본을 만든 지 {int((facts.now - newest['time']) // 86400)}일 지남", since=newest["time"])]
        if newest or wrong:
            self.judged("copies", "기록이 남고 있고 사본도 있습니다.", "D-aquila에 확인할 것이 있습니다.", wrong, [f"마지막 사본: {moment(newest['time'], facts.zone)}" if newest else "", f"다른 곳에 둔 마지막 사본: {moment(facts.copied_away, facts.zone)}" if facts.copied_away else ""])
        else:
            self.unseen("copies", "아직 사본이 없습니다.", "사본은 날마다 새벽 3시가 지나면 만듭니다. 내일 다시 확인하세요.")


# ---------------------------------------------------------------------------
# The whole
# ---------------------------------------------------------------------------


def result_of(rows: list[Row]) -> Row:
    """The sentence at the top. "unknown": nothing is known to be wrong, but something that could be seen before cannot be seen now, so nobody can say that all is well."""
    bad, warn = sum(row["bad"] for row in rows), sum(row["count"] - row["bad"] for row in rows)
    dark, fine = sum(row["state"] == "unknown" for row in rows), sum(row["state"] == "ok" for row in rows)
    lost = any(row["lost"] for row in rows)
    if bad or warn:
        first = f"고장 {bad}건과 주의 {warn}건이 있습니다." if bad and warn else f"고장 {bad}건이 있습니다." if bad else f"고장은 없고 주의 {warn}건이 있습니다."
        says = [first, f"확인하지 못한 것도 {dark}가지 있습니다." if dark else ""]
    elif lost or not fine:
        says = [f"{dark}가지를 확인하지 못해, 모두 정상이라고 할 수 없습니다."]
    elif dark:
        says = [f"확인할 수 있는 {fine}가지는 모두 정상입니다.", f"{dark}가지는 볼 방법이 아직 없습니다."]
    else:
        says = [f"{fine}가지를 확인했고 모두 정상입니다."]
    return {"state": "bad" if bad else "warn" if warn else "unknown" if lost or not fine else "ok", "says": [text for text in says if text], "bad": bad, "warn": warn, "unknown": dark, "ok": fine}


DISK_NEWS = {"replaced": "디스크를 바꿈", "taken-out": "디스크를 뺌", "well": "디스크가 다시 정상"}


def past(troubles: list[Row], disks: list[Row], begin: float, now: float, unwatched: int, known_since: float | None) -> Row:
    """What broke and what was mended in this time. troubles: the rows of report.troubles(). unwatched: hours in which D-aquila itself was away."""
    began, ended = sum(row["since"] >= begin for row in troubles), sum(row["ended"] is not None for row in troubles)
    going_on = len(troubles) - ended
    rows = [{"title": row["title"], "reason": row.get("reason") or "", "since": row["since"], "ended": row["ended"]} for row in troubles]
    rows.sort(key=lambda row: (row["ended"] is not None, -row["since"]))
    changed = [{"title": f"{row['name']} {row['slot']}: {DISK_NEWS[row['what']]}", "time": row["time"]} for row in disks if row["what"] in DISK_NEWS]
    if began or ended:
        says = [f"새로 생긴 장애 {began}건, 해결된 장애 {ended}건, 아직 이어지는 장애 {going_on}건입니다."]
    else:
        says = [f"새로 생긴 장애는 없고, 전부터 이어지는 장애가 {going_on}건 있습니다." if going_on else "이 기간에 기록된 장애가 없습니다."]
    late = known_since is None or known_since > begin + 3600
    if late:
        says.append("이 기간의 처음에는 D-aquila가 아직 없어서 그때의 일은 모릅니다.")
    elif unwatched:
        says.append(f"이 가운데 {unwatched}시간은 D-aquila가 꺼져 있어서 그때의 일은 모릅니다.")
    return {"begin": begin, "end": now, "says": says, "rows": rows[:MOST_EVENTS], "more": max(0, len(rows) - MOST_EVENTS), "disks": changed[-MOST_EVENTS:], "whole": not (late or unwatched)}


def make(facts: Facts) -> Row:
    rows = Sheet(facts).make()
    groups = [{"id": group, "name": name, "rows": [row for row in rows if row["group"] == group]} for group, name in GROUPS.items()]
    return {"time": facts.now, "result": result_of(rows), "groups": [group for group in groups if group["rows"]]}


# ---------------------------------------------------------------------------
# The mail
# ---------------------------------------------------------------------------


def one_after_the_other(sentences: Iterable[str]) -> str:
    """One that ends with names has no full stop of its own."""
    said = list(sentences)
    return " ".join([*(text if text.endswith((".", "!", "?")) else f"{text}." for text in said[:-1]), *said[-1:]])


def short_form(report: Mapping[str, Any], place: str, reader: str, zone: tzinfo | None) -> tuple[str, str]:
    """The subject tells the result, so that nobody has to open the mail on a good day. The text is for a phone: what is wrong comes first, and what is fine gets one line each."""
    say = lambda text: language.say(text, reader)
    result = report["result"]
    subject = say(f"{place} 점검 보고서 {datetime.fromtimestamp(report['time'], zone):%Y-%m-%d}")
    if result["unknown"]:
        subject += f" ({say('확인 못 함')} {result['unknown']})"
    rows = [row for group in report["groups"] for row in group["rows"]]
    lines = [" ".join(map(say, result["says"])), f"{say('확인한 시각')}: {moment(report['time'], zone)}"]
    for state in ("bad", "warn", "unknown"):
        for row in (row for row in rows if row["state"] == state and (state != "unknown" or row["lost"])):
            lines += ["", f"[{say(STATES[state])}] {say(row['name'])}", one_after_the_other(map(say, row["says"]))]
            for one in row["wrong"][:MOST_IN_A_MAIL]:
                detail = say(one["detail"])
                lines.append(f"- {say(one['title'])}" + (f" ({say('시작')}: {moment(one['since'], zone)})" if one["since"] else ""))
                lines += [f"  {detail[:200]}"] if detail else []
            if row["count"] > MOST_IN_A_MAIL:
                lines.append(f"- {say('이 밖에')} +{row['count'] - MOST_IN_A_MAIL}")
            lines += [say(row["needs"])] if row["needs"] else []
    # What was never set up is the same every morning. One line each, and the screen says what it needs.
    for state in ("unknown", "ok"):
        short = [f"- {say(row['name'])}: {one_after_the_other(map(say, row['says']))}" for row in rows if row["state"] == state and not row["lost"]]
        lines += ["", f"[{say(STATES[state])}]", *short] if short else []
    before = report.get("past")
    if before:
        lines += ["", say(f"{moment(before['begin'], zone)}부터 지금까지 있었던 일"), " ".join(map(say, before["says"]))]
        shown = before["rows"][:2 * MOST_IN_A_MAIL]
        lines += [f"- {say(row['title'])} ({moment(row['since'], zone)} ~ {moment(row['ended'], zone) if row['ended'] else say('아직')})" for row in shown]
        if len(before["rows"]) + before["more"] > len(shown):
            lines.append(f"- {say('이 밖에')} +{len(before['rows']) + before['more'] - len(shown)}")
        lines += [f"- {say(row['title'])} ({moment(row['time'], zone)})" for row in before["disks"][-MOST_IN_A_MAIL:]]
    lines += ["", say("서명할 점검 보고서는 D-aquila의 리포트 화면에서 열어 인쇄합니다.")]
    return f"[{say('정상' if result['state'] == 'ok' else '확인 필요')}] {subject}", "\n".join(lines)
