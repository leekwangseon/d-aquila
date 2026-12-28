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

from backend import alerts, care, drill, equals, gear, inside, language, parts, services, signs, spaces, tasks, upkeep
from backend.hardware import natural


Row = dict[str, Any]
STATES = {"ok": "정상", "warn": "주의", "bad": "고장", "unknown": "확인 못 함"}
MOST_WRONG = 12  # So many are named in one line of the report. The others are counted.
MOST_IN_A_MAIL = 4
MOST_EVENTS = 15
MOST_CHANGES = 20  # So many of what is new, solved and so on since the last paper stand on the next one.
OF_ITSELF = {"damage", "room", "every", "anybody", "report", "prometheus"}  # What is there in every cluster, see Sheet.known.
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
    "equals": ("room", "서버 구성", "같은 모델의 다른 서버보다 메모리, CPU, GPU가 적거나 네트워크가 느린 서버가 없는지"),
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

# What was not well when D-aquila looked for the first time, and is not to this day: the sentence with the number and the names, what to do, and why. No alarm speaks of it, because somebody
# may want it like this. But whoever signs that all is fine has to read it.
CORDS = "전원 코드가 모두 꽂혀 있는지 확인하세요."
BAD_SUPPLY = ("D-aquila가 살펴보기 전부터 정상이 아니던 전원 장치가 {}개 있습니다: {}", CORDS, "코드가 꽂혀 있는데도 그러면 전원 장치가 고장 났을 수 있습니다.")
NEVER_FINE = {
    ("power", parts.NO_CURRENT): ("D-aquila가 살펴보기 전부터 전원이 들어오지 않던 전원 장치가 {}개 있습니다: {}", CORDS, "지금은 전원 장치가 하나만 고장 나도 서버가 꺼질 수 있습니다."),
    ("power", parts.BROKEN): BAD_SUPPLY, ("power", parts.ODD): BAD_SUPPLY,
    ("power", parts.NOT_SPARE): ("예비 전원 장치 없이 돌아가는 서버가 {}대 있습니다: {}", "", ""),
    ("fan", parts.NOT_SPARE): ("예비 팬 없이 돌아가는 서버가 {}대 있습니다: {}", "", ""),
    ("intrusion", parts.OPEN): ("D-aquila가 살펴보기 전부터 덮개가 열린 것으로 나오던 서버가 {}대 있습니다: {}", "서버 덮개가 닫혀 있는지 확인하세요.", ""),
}
OF_A_SERVER = {parts.NOT_SPARE, parts.OPEN}  # These are told by the name of the server alone.
ALL_NAMES = 30  # Somebody may have to go to every one of them. A sentence with more names than this nobody reads.
NEVER_FINE_GEAR = {
    "supply": BAD_SUPPLY,
    "fan": ("D-aquila가 살펴보기 전부터 정상이 아니던 팬이 {}개 있습니다: {}", "팬이 돌고 있는지 확인하세요.", ""),
}

ASKING = "저장소 장비와 서버 관리 보드에 처음 묻는 중입니다."
# By how the last look at a storage unit ended, see disks.Sources.
ARRAY_SAYS = {
    "": ("저장소 장비 {}대의 디스크를 처음 읽는 중입니다: {}", IN_A_MOMENT),
    "silent": ("저장소 장비 {}대의 디스크를 읽지 못했습니다: {}", "그 장비가 답하지 않습니다. 장비가 켜져 있는지, 관리 주소와 네트워크가 맞는지 확인하세요."),
    "refused": ("저장소 장비 {}대가 로그인을 거절해 디스크를 읽지 못했습니다: {}", "그 장비의 계정과 비밀번호를 확인하세요."),
    "without": ("저장소 장비 {}대는 디스크 상태를 알려 주지 않습니다: {}", "그 장비의 관리 화면에서 직접 확인하세요."),
}


@dataclass
class Facts:
    """What d_aquila.py knows now. None: that question got no answer this time, which is something else than an empty one."""

    now: float
    zone: tzinfo | None = None
    looked: float | None = None  # How many seconds ago the last round of the watching was. None: there was none since the start.
    problems: list[Row] | None = None  # alerts.ProblemBook.now()
    servers: list[Row] | None = None  # name, label, on, asleep, planned, virtual, own, gpu_total, gpus (seen now), hottest, and for equals.py: model, memory_mb, cores, cards, speeds
    noted: list[str] = field(default_factory=list)  # Servers that were there before, and that nobody names now.
    windows: bool = False
    prometheus: str = "none"  # "ok", "away" (it used to answer) or "none"
    inside: dict[str, dict[str, list[str]]] | None = None  # Server -> the services that had "stopped" and the folders that were "missing" before D-aquila looked for the first time. Only servers that could tell about both just now.
    slurm: str = "none"
    nodes: list[Row] | None = None  # name, condition, planned
    gpus: dict[str, int] = field(default_factory=dict)  # Server -> how many it used to have.
    drivers: set[str] = field(default_factory=set)  # The servers that told just now whether their GPU driver was changed without a restart.
    links: int | None = None  # So many connections of servers that answer now.
    links_known: int = 0
    measured: set[str] | None = None  # The servers whose cables and clock somebody looked at just now.
    damage: bool = False  # Whether somebody could look for connections that come and go, or that damage what goes through them.
    counted: int | None = None  # So many servers count the errors of their memory.
    clocks: int | None = None
    spaces: list[Row] | None = None  # name, percent, silent, place (what the alarms call it, where that is another name)
    spaces_of: set[str] = field(default_factory=set)  # The servers whose disks somebody measured just now.
    storage: list[Row] | None = None  # name, state
    disks: list[Row] | None = None  # place, box, name, state, why, nearly_worn (see disks.if_nearly_worn()), server, looked
    hidden: list[Row] = field(default_factory=list)  # servers (labels), card, todo. Disks behind a RAID card that nobody can see through.
    tells: set[str] = field(default_factory=set)  # The servers that say themselves whether they see all their disks. One of them that is neither above nor has any disk has none.
    unchecked: list[str] = field(default_factory=list)  # The RAID and ZFS pools whose data nobody has checked for long.
    asking: bool = False  # The first round to the storage units and the boards is not over, so nobody knows yet what is missing.
    arrays: dict[str, str] = field(default_factory=dict)  # Storage units that never told of their disks since the start -> how the last look ended, "" while the first one is under way.
    arrays_locked: bool = False  # Whether the file with their accounts could not be read.
    boards: dict[str, str] = field(default_factory=dict)  # The same for the disks that the boards of the servers know.
    parts: list[Row] | None = None  # name, label, count, old, bad and warn (lists of kind and name), noted (see parts.noted()), unused (the names of ports)
    gear: list[Row] | None = field(default_factory=list)  # server, label, kind, reach, load, wrong (titles, levels and the keys that the alarms have), noted (see gear.never_fine()). Nothing where nobody asks such a device.
    services: list[Row] | None = field(default_factory=list)  # id, name, state: the services and the tasks on the lists, see services.py and tasks.py
    air: dict[str, float] | None = None
    watts: float | None = None
    limits: alerts.Limits = field(default_factory=alerts.Limits)
    programs: list[Row] | None = None  # name, server, up, answered, resting (silent because its node is in maintenance or asleep)
    ways: list[str] | None = None  # The ways in which somebody hears of a problem.
    ways_named: dict[str, str] = field(default_factory=dict)  # What people call them.
    drill: Row | None = None  # The last drill (drill.py). Nothing here counts it.
    unheard: list[str] = field(default_factory=list)  # The kinds of problems of which nobody hears, whatever the reason.
    lost: list[str] = field(default_factory=list)  # What is urgent among those and is not switched off.
    ways_last: dict[str, Row] = field(default_factory=dict)
    ways_sent: dict[str, float] = field(default_factory=dict)  # When something arrived there for the last time, also before D-aquila was started again.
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


def in_order(names: Iterable[str], most: int = 6) -> str:
    return alerts.listed(sorted(set(names), key=natural), most)


# ---------------------------------------------------------------------------
# The areas
# ---------------------------------------------------------------------------


NOT_READ = ("지금 읽지 못했습니다.", "잠시 뒤 다시 확인하세요. 그래도 그대로면 D-aquila 서버의 로그를 확인하세요.")


def thing_key(key: str) -> str:
    """A name for one thing that is wrong, the same at the next inspection. The key of an alarm says how bad it is as well, and there is one for each program that finds out that a server is off."""
    kind, _, place = key.removesuffix(" weak").removesuffix(" severe").partition(":")
    if kind == services.DOWN or kind in tasks.KINDS:
        kind = "service"
    return f"{kind}:{place}"


def exporter_of(server: str) -> str:
    return f"exporter:{care.one_name(server)}"


class Sheet:
    """rows: the lines of the paper. things: each thing that is wrong with a name of its own, also those that a line only counts, for the comparison with the next paper.

    known: for an area the names of what somebody looked at just now: servers, bays, folders and so on. See is_well().
    """

    def __init__(self, facts: Facts) -> None:
        self.facts = facts
        self.left = {problem["key"]: problem for problem in facts.problems or []}
        self.rows: list[Row] = []
        self.things: dict[str, Row] = {}
        self.known: dict[str, set[str]] = {}
        self.noted: list[Row] = []  # See remark().
        self.waits: set[str] = set()  # See equals().
        self.on = {care.one_name(server["name"]) for server in facts.servers or [] if server["on"] is True}

    def hold(self, area: str, key: str, title: str, state: str = "warn", of: Iterable[str] = (), **more: Any) -> None:
        self.things.setdefault(key, {"key": key, "area": area, "title": title, "state": state, "of": sorted(set(filter(None, of))), **more})

    def told(self, area: str, problems: Iterable[Mapping[str, Any]], of: Callable[[Mapping[str, Any]], Iterable[str]] | None = None, name: Callable[[Mapping[str, Any]], str] | None = None) -> list[Row]:
        """The lines of these alarms. of: what each is about, its server without this. name: what the thing is called where the key of the alarm is not enough."""
        rows = []
        for problem in problems:
            about = {"once": True} if alerts.happens_once(problem["key"]) else {"group": True} if problem.get("servers") else {}
            servers = [care.one_name(server) for server in problem.get("servers") or [problem["server"]] if server]
            self.hold(area, name(problem) if name else thing_key(problem["key"]), problem["title"], "bad" if problem["urgent"] else "warn", servers if of is None else of(problem), **about)
            rows.append(trouble(problem))
        return rows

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
            self.judged("watching", "", "이 밖에도 장애가 있습니다.", self.told("watching", self.left.values()))
        order = {area: place for place, area in enumerate(AREAS)}
        self.rows.sort(key=lambda row: order[row["id"]])
        return self.rows

    def there(self) -> set[str] | None:
        """The names of everything that D-aquila has on its lists now, whether it answers or not. None: nobody can say, because one of the lists is missing.

        A storage that nobody wants to hear about is not among them: nobody will ever say that it is well again."""
        facts = self.facts
        if facts.asking or "away" in {facts.prometheus, facts.slurm} or None in (facts.servers, facts.spaces, facts.storage, facts.disks, facts.gear, facts.services, facts.warranty, facts.ways):
            return None
        servers = {care.one_name(name) for name in (*(server["name"] for server in facts.servers), *facts.noted, *(server["name"] for server in (*facts.storage, *(facts.parts or []))), *(device["server"] for device in facts.gear))}
        return {
            *servers, *(f"{name}{part}" for name in servers for part in (" memory", " driver")), *self.waits, *(disk["place"] for disk in facts.disks), *(place.get("place") or place["name"] for place in facts.spaces if self.limit_of(place)), *(row["id"] for row in facts.services),
            *(server["label"] for server in facts.servers), *(row["label"] for row in facts.warranty), *facts.ways, *OF_ITSELF,
        }

    def book(self) -> Row:
        """What the comparison with another paper needs. It never goes to the page."""
        dark = {row["id"] for row in self.rows if row["state"] == "unknown"}
        return {
            "things": list(self.things.values()), "known": self.known, "dark": dark, "seen": {row["id"] for row in self.rows} - dark, "sure": "watching" not in dark, "there": self.there(),
            # The folders or the disks of these are not on the list, and may be there all the same.
            "unmeasured": {care.one_name(server["name"]) for server in self.facts.servers or [] if server["name"] not in self.facts.spaces_of} | set(map(care.one_name, self.facts.noted)) | self.facts.arrays.keys() | self.facts.boards.keys(),
            "noted": self.noted,  # Not compared, but the paper about a handover needs it.
        }

    def remark(self, area: str, says: str, todo: str = "", why: str = "") -> list[str]:
        """Something that is no trouble, but that whoever signs the paper has to know. Its sentences stand beside those of the area, the top of the paper names the area, and what is to do stands on the paper about a handover too."""
        self.noted.append({"area": area, "says": says, "todo": todo})
        return [says, todo, why]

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
        self.known["servers"] = self.on
        wrong = self.told("servers", told, name=lambda problem: f"server:{care.one_name(problem['server'] or problem['key'].partition(':')[2])}")
        for server in facts.servers:
            if server["on"] is False and not server["asleep"] and not server["planned"] and server["name"] not in named:
                title, name = f"{server['label']} 응답 없음", care.one_name(server["name"])
                self.hold("servers", f"server:{name}", title, "bad", [name])
                wrong.append(found_here(title, state="bad"))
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
        wrong = self.told("inside", self.take(lambda problem: problem["kind"] != inside.DRIVER and inside.thing_of(problem["key"]) is not None))
        heard = facts.inside or {}
        self.known["inside"] = self.on & {care.one_name(server["name"]) for server in facts.servers or [] if server["label"] in heard}
        stopped, missing = ([f"{server} {name}" for server, about in heard.items() for name in about[part]] for part in ("stopped", "missing"))
        if heard or wrong:
            notes = [
                *(self.remark("inside", f"D-aquila가 살펴보기 전부터 멈춰 있던 서비스가 {len(stopped)}개 있습니다: {in_order(stopped)}") if stopped else ()),
                *(self.remark("inside", f"D-aquila가 살펴보기 전부터 빠져 있던 폴더가 {len(missing)}개 있습니다: {in_order(missing)}") if missing else ()),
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
        # A server that is off, a node that stopped and one that was only taken out are the same thing for the next paper: nobody can use it.
        wrong = self.told("slurm", told, name=lambda problem: f"server:{care.one_name(problem['server'])}" if problem["server"] else thing_key(problem["key"]))
        self.known["slurm"] = {care.one_name(node["name"]) for node in facts.nodes or [] if facts.slurm == "ok" and node["condition"] in {"idle", "busy"} and not node["planned"]}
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
        for name in others:
            self.hold("slurm", f"server:{care.one_name(name)}", f"{name} 노드를 작업에 쓸 수 없음", of=[care.one_name(name)])
        self.judged("slurm", f"노드 {usable}대를 모두 작업에 쓸 수 있습니다.", f"노드 {len(facts.nodes)}대 중 {usable}대를 작업에 쓸 수 있습니다.", wrong, [f"미리 정한 점검 때문에 쉬는 노드가 {planned}대 있습니다." if planned else ""])

    def gpus(self) -> None:
        facts = self.facts
        told = self.of("gpu.failed", "gpu.hot")
        # Of its driver the server tells itself, whether or not anybody sees its GPUs.
        of = lambda problem: [f"{care.one_name(server)}{' driver' if inside.thing_of(problem['key']) else ''}" for server in problem.get("servers") or [problem["server"]] if server]
        wrong, named = self.told("gpus", told, of), {problem["server"] for problem in told if problem["kind"] == "gpu.failed" and not inside.thing_of(problem["key"])}
        if facts.servers is None:
            if facts.gpus or wrong:
                self.unseen("gpus", *NOT_READ, lost=True)
            return
        seen, whole = 0, self.known.setdefault("gpus", {f"{name} driver" for name in self.on & set(map(care.one_name, facts.drivers))})
        off, lost, never = {}, {}, {}  # Name of the server -> how many of its cards nobody sees.
        for server in facts.servers:
            usual = max(int(server["gpu_total"] or 0), int(facts.gpus.get(server["name"], 0)))
            seen += server["gpus"]
            missing = max(0, usual - server["gpus"])
            if server["gpus"] and not missing:
                whole.add(care.one_name(server["name"]))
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
        damaged = lambda problem: ["damage"] if signs.is_mine(problem["key"]) else []
        servers = lambda problem: [care.one_name(server) for server in problem.get("servers") or [problem["server"]] if server]
        wrong = self.told("links", self.take(lambda problem: problem["kind"] == "link.down" and not gear.is_gear(problem.get("server"))), lambda problem: [*servers(problem), *damaged(problem)])
        self.known["links"] = {*map(care.one_name, facts.measured or ()), *(["damage"] if facts.damage else [])}
        if facts.links or wrong:
            self.judged("links", f"네트워크 연결 {facts.links}개가 모두 이어져 있고 속도도 그대로입니다.", f"네트워크 연결 {facts.links or len(wrong)}개를 확인했습니다.", wrong, ["자꾸 끊기거나 전송 오류가 늘고 있는 연결도 없습니다."] if facts.damage and not wrong else [])
        if not facts.links and self.real and not facts.windows:
            if self.away or facts.links_known:
                self.unseen("links", "네트워크 연결이 지금 어떤지 알 수 없습니다.", NO_ANSWER if self.away else NEEDS_EXPORTER, lost=True)
            else:
                self.unseen("links", "네트워크 연결이 어떤지 볼 수 없습니다.", NEEDS_EXPORTER)

    def clocks(self) -> None:
        facts = self.facts
        wrong = self.told("clocks", self.of("clock.wrong"))
        self.known["clocks"] = set(map(care.one_name, facts.measured or ()))
        if facts.clocks or wrong:
            self.judged("clocks", "서버의 시계가 맞습니다." if facts.clocks == 1 else f"서버 {facts.clocks}대의 시계가 서로 맞습니다.", f"서버 {facts.clocks or len(wrong)}대의 시계를 확인했습니다.", wrong)
        if not facts.clocks and not facts.windows:
            self.unseen("clocks", "서버의 시계가 맞는지 알 수 없습니다.", NO_ANSWER if self.away else NEEDS_EXPORTER, lost=self.away)

    # --- storage ---

    def limit_of(self, place: Mapping[str, Any]) -> int:
        """From where on this storage is too full. 0: nobody wants to hear of it."""
        return self.facts.limits.at(place.get("place") or place["name"]).storage

    def space(self) -> None:
        facts = self.facts
        told = self.of("disk.full")
        if not facts.storage:  # The shares of a file server belong here where there is no line for the servers of the storage.
            told += self.of("storage.down")
        wrong = self.told("space", told, self.of_a_folder)
        if facts.spaces is None:
            self.unseen("space", *NOT_READ, lost=True)
            return
        measured = [place for place in facts.spaces if not place["silent"] and place["percent"] is not None]
        silent = [place["name"] for place in facts.spaces if place["silent"]]
        quiet, measured = [place["name"] for place in measured if not self.limit_of(place)], [place for place in measured if self.limit_of(place)]
        told_so = f"얼마나 찼는지 알리지 않기로 한 저장 공간이 {len(quiet)}곳 있습니다: {in_order(quiet)}" if quiet else ""
        known = self.known["space"] = set()
        for place in measured:
            name = place.get("place") or place["name"]
            if place["percent"] < self.limit_of(place):
                known.add(name)
                continue
            title = f"{place['name']} {place['percent']:.0f}% 사용"
            self.hold("space", f"disk.full:{name}", title, of=[name])
            if not told:
                wrong.append(found_here(title))
        fullest = max(measured, key=lambda place: place["percent"], default=None)
        if measured or wrong:
            self.judged("space", f"저장 공간 {len(measured)}곳에 모두 여유가 있습니다.", f"저장 공간 {len(measured)}곳을 확인했습니다.", wrong, [f"가장 많이 찬 곳: {fullest['name']} {fullest['percent']:.0f}%" if fullest else "", told_so])
        elif quiet:
            self.unseen("space", told_so, "다시 알리려면 관리/설정의 '장애 알림'에서 바꾸세요.")
        if silent:
            self.unseen("space", f"답하지 않는 저장 공간이 {len(silent)}곳 있습니다: {in_order(silent)}", "그 저장 공간을 나누어 주는 서버와 네트워크를 확인하세요.", lost=True)
        blind = [server["label"] for server in facts.servers or [] if server["on"] is not False and not server["own"] and server["name"] not in facts.spaces_of]
        blind += facts.noted
        if blind and not facts.windows:
            self.unseen("space", f"서버 {len(set(blind))}대의 디스크가 얼마나 찼는지 알 수 없습니다: {in_order(blind)}", NO_ANSWER if self.away else NEEDS_EXPORTER, lost=self.away)

    @staticmethod
    def of_a_folder(problem: Mapping[str, Any]) -> list[str]:
        """The folder that is full. The list of the folders does not tell whether a share answers, whether something can be written there or how many files still fit: only the end of the alarm does."""
        place = thing_key(problem["key"]).partition(":")[2]
        return [] if problem["kind"] != "disk.full" or place.startswith((spaces.SHARE, "?")) or place.endswith((" files", " readonly", " OST")) else [place]

    def storage(self) -> None:
        facts = self.facts
        if facts.storage is None:
            self.unseen("storage", *NOT_READ, lost=True)
            return
        if not facts.storage:
            return
        # Shares and folders that do not answer stand here as well. They are none of these servers.
        servers = {care.one_name(server["name"]) for server in facts.storage}
        wrong = self.told("storage", self.of("storage.down"), lambda problem: servers & {care.one_name(thing_key(problem["key"]).partition(":")[2])})
        self.known["storage"] = {care.one_name(server["name"]) for server in facts.storage if server["state"] not in {"away", "part", "unknown"}}
        known = [server for server in facts.storage if server["state"] != "unknown"]
        dark = [server["name"] for server in facts.storage if server["state"] == "unknown"]
        broken = [server["name"] for server in known if server["state"] in {"away", "part"}]
        for name in broken:
            self.hold("storage", f"storage.down:{name}", f"{name} 저장소 서버 응답 없음", "bad", [care.one_name(name)])
        if broken and not wrong:
            wrong = [found_here(f"{name} 저장소 서버 응답 없음", state="bad") for name in broken]
        if known or wrong:
            self.judged("storage", f"저장소 서버 {len(known)}대가 모두 답합니다.", f"저장소 서버 {len(facts.storage)}대 중 {len(known) - len(broken)}대가 답합니다.", wrong)
        if dark:
            self.unseen("storage", f"저장소 서버 {len(dark)}대가 답하는지 알 수 없습니다: {in_order(dark)}", "저장소가 D-aquila 서버에 연결(마운트)되어 있는지 확인하세요.", lost=True)

    def disks(self) -> None:
        facts = self.facts
        told = self.of("disk.failed")
        # One that fell with others, or that a pool misses, is no bay of its own: only the end of the alarm tells that it is well.
        wrong = self.told("disks", told, lambda problem: [] if problem["key"].removesuffix(" weak").endswith(alerts.OF_NO_BAY) else [thing_key(problem["key"]).partition(":")[2].removesuffix(alerts.WORN)])
        if facts.disks is None:
            self.unseen("disks", *NOT_READ, lost=True)
            return
        self.arrays()
        there = [disk for disk in facts.disks if disk["state"] != "empty"]
        silent = [disk for disk in there if facts.now - disk["looked"] >= OLD_ANSWER]
        fresh = [disk for disk in there if facts.now - disk["looked"] < OLD_ANSWER]
        seen = [disk for disk in fresh if disk["state"] != "unknown"]
        mute = len(fresh) - len(seen)
        named = {problem["key"].partition(":")[2].removesuffix(" weak") for problem in told}
        self.known["disks"] = {disk["place"] for disk in seen if disk["state"] not in {"failed", "warn"}}
        if not any(place.endswith((":together", " pool")) for place in named):  # Otherwise an empty bay may be one of those that are missing.
            self.known["disks"] |= {disk["place"] for disk in facts.disks if disk["state"] == "empty" and facts.now - disk["looked"] < OLD_ANSWER}
        for disk in seen:
            if disk["state"] in {"failed", "warn"}:
                bad = disk["state"] == "failed"
                worn = alerts.WORN if disk.get("nearly_worn") == "alone" else ""
                title = f"{disk['name']} SSD 수명이 거의 다함" if worn else f"{disk['name']} 디스크 고장" if bad else f"{disk['name']} 디스크 이상 징후"
                self.hold("disks", f"disk.failed:{disk['place']}{worn}", title, "bad" if bad else "warn", [disk["place"]])
                if f"{disk['place']}{worn}" not in named:
                    wrong.append(found_here(title, disk["why"], "bad" if bad else "warn"))
        rebuilt = sum(disk["state"] == "rebuild" for disk in seen)
        unchecked = f"60일 넘게 데이터를 검사하지 않은 디스크 그룹이 {len(facts.unchecked)}개 있습니다: {in_order(facts.unchecked)}. 검사하지 않으면 데이터가 나빠져도 알 수 없습니다." if facts.unchecked else ""
        if seen or wrong:
            self.judged("disks", f"디스크 {len(seen)}개가 모두 정상입니다.", f"디스크 {len(seen)}개를 확인했습니다.", wrong, [f"자료를 다시 채우고 있는 디스크가 {rebuilt}개 있습니다. 끝날 때까지 다른 디스크를 빼지 마세요." if rebuilt else "", unchecked])
        elif unchecked:  # Volumes of a RAID card or of a storage system are no disks, but there is data on them.
            self.unseen("disks", unchecked, "RAID와 ZFS의 정기 검사를 켜 두세요.")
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

    def arrays(self) -> None:
        """The storage units of which nobody has seen a single disk. Without a line of their own it would look as if there were none."""
        facts = self.facts
        for state, (says, needs) in ARRAY_SAYS.items():
            if names := [name for name, its in facts.arrays.items() if its == state]:
                self.unseen("disks", says.format(len(names), in_order(names)), needs, lost=state != "without")
        if facts.arrays_locked:
            self.unseen("disks", "저장소 장비의 계정을 적은 파일을 읽지 못했습니다.", "그 파일의 권한이 600인지, 다른 파일을 가리키면 그 파일이 있는지 확인하세요.", lost=True)
        if facts.asking and "" not in facts.arrays.values():
            self.unseen("disks", ASKING, IN_A_MOMENT, lost=True)

    # --- hardware ---

    def parts(self) -> None:
        facts = self.facts
        told = self.of("part.failed")
        wrong = self.told("parts", told, lambda problem: [f"{care.one_name(problem['server'])}{' memory' if signs.is_mine(problem['key']) else ''}"])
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
        # The errors of its memory a server counts itself. Everything else its board knows.
        self.known["parts"] = {care.one_name(server["name"]) for server in seen} | {f"{name} memory" for name in self.on if facts.counted}
        for server in seen:
            for bad, kind, name in [*((True, *one) for one in server["bad"]), *((False, *one) for one in server["warn"])]:
                title = f"{server['label']} 부품 고장: {name}" if bad else f"{server['label']} 부품 이상 징후: {name}"
                self.hold("parts", f"part.failed:{server['name']}:{kind}:{name}", title, "bad" if bad else "warn", [care.one_name(server["name"])])
                if server["name"] not in named:
                    wrong.append(found_here(title, state="bad" if bad else "warn"))
        if not seen and facts.counted:
            self.judged("parts", f"서버 {facts.counted}대의 메모리 오류 기록에 고장 징후가 없습니다.", f"서버 {facts.counted}대의 메모리 오류 기록을 확인했습니다.", wrong)
        elif seen:
            count, noted = sum(server["count"] for server in seen), sum(one["why"] != parts.NOT_SPARE for server in seen for one in server.get("noted", ()))  # That there is no spare one is no part.
            fine = f"서버 {len(seen)}대의 부품 {count}개 가운데 {count - noted}개가 정상입니다." if noted else f"서버 {len(seen)}대의 부품 {count}개가 모두 정상입니다."
            counted = f"서버 {facts.counted}대의 메모리 오류 기록도 확인했습니다." if facts.counted else ""
            self.judged("parts", fine, f"서버 {len(seen)}대의 부품 {count}개를 확인했습니다.", wrong, [*self.never_fine(seen), counted])
        elif wrong:
            self.judged("parts", "", known, wrong)
        if lost:
            self.unseen("parts", f"서버 {len(lost)}대의 부품이 지금 어떤지 알 수 없습니다: {in_order(lost)}", BOARD_SILENT, lost=True)
        if never:
            self.unseen("parts", f"서버 {len(never)}대의 부품에 고장이 있는지 볼 수 없습니다: {in_order(never)}", NEEDS_BOARD)

    def never_fine(self, servers: list[Row]) -> list[str]:
        """The sentences about the parts that no alarm speaks of, each with the names of all servers that have it."""
        names: dict[tuple[str, str, str], list[str]] = {about: [] for about in NEVER_FINE.values()}
        others: dict[str, list[str]] = {}  # By the reason.
        for server in servers:
            for one in server.get("noted", ()):
                about = NEVER_FINE.get((one["kind"], one["why"]))
                (names[about] if about else others.setdefault(one["why"], [])).append(server["label"] if one["why"] in OF_A_SERVER else f"{server['label']} {one['name']}")
        said = []
        for (says, todo, why), found in names.items():
            if found:
                said += self.remark("parts", says.format(len(found), in_order(found, ALL_NAMES)), todo, why)
        for reason, found in others.items():
            said += self.remark("parts", f"고장은 아니지만 알아 둘 부품이 {len(found)}개 있습니다({reason}): {in_order(found, ALL_NAMES)}")
        # A port without a cable is nothing to know, but whoever compares the numbers may ask where it is.
        ports = [f"{server['label']} {name}" for server in servers for name in server.get("unused", ())]
        return [*said, f"D-aquila가 살펴본 뒤로 연결된 적이 없는 네트워크 포트 {len(ports)}개는 세지 않았습니다: {in_order(ports)}" if ports else ""]

    def equals(self) -> None:
        """Not a word of it where no four servers are of the same model. What an alarm says of a server is not said twice."""
        slower = {(server, "speed") for problem in self.facts.problems or [] if problem["kind"] == "link.down" for server in problem.get("servers") or [problem["server"]]}
        shrunk = {(problem["server"], "memory") for problem in self.facts.problems or [] if problem["key"].endswith(":memory size weak")}
        made, wrong = equals.compare(self.facts.servers or [], slower | shrunk), []
        called = lambda server, what: f"{care.one_name(server)} {what} of its model"  # noqa: E731 - "n1 memory" are its errors, see parts().
        self.known["equals"] = {called(*one) for one in made.fine}
        # Of what nobody can see now, the next paper still speaks. When only the others are not equal any more, there is nothing to wait for.
        self.waits = {called(*one) for one in made.unknown}
        for one in made.less:
            self.hold("equals", f"equals:{care.one_name(one['server'])}:{one['what']}", one["title"], of=[called(one["server"], one["what"])])
            wrong.append(found_here(one["title"], one["detail"]))
        judged = {*made.fine, *((one["server"], one["what"]) for one in made.less)}
        if judged:
            count, kinds = len({name for name, _ in judged}), {what.partition(" ")[0] for _, what in judged}
            looked = f"비교한 것: {' · '.join(word for kind, word in equals.KINDS.items() if kind in kinds)}"
            self.judged("equals", f"서버 {count}대를 같은 모델끼리 비교했고, 더 적거나 느린 서버가 없습니다.", f"서버 {count}대를 같은 모델끼리 비교했습니다.", wrong, [looked])

    def gear(self) -> None:
        """The switches, UPS and power units, with the ports of the switches."""
        told = self.take(lambda problem: gear.is_gear(problem.get("server")))
        wrong, named = self.told("gear", told), {problem["server"] for problem in told}
        if self.facts.gear is None:
            self.unseen("gear", *NOT_READ, lost=True)
            return
        of = lambda reach: [device for device in self.facts.gear or () if device["reach"] == reach]
        self.known["gear"] = {care.one_name(device["server"]) for device in of("ok")}
        for device in self.facts.gear:
            for title, level, *key in device["wrong"]:
                self.hold("gear", key[0] if key else f"{device['server']}:{title}", f"{device['label']} {title}", level, [care.one_name(device["server"])])
                if device["server"] not in named:  # The alarms wait a little before they speak of it.
                    wrong.append(found_here(f"{device['label']} {title}", state=level))
        seen, loads = of("ok"), [device["load"] for device in of("ok") if device["kind"] == gear.UPS and device.get("load") is not None]
        if seen or wrong:
            count, notes = len(seen) + len(of("silent")), []
            for kind, (says, todo, why) in NEVER_FINE_GEAR.items():
                if found := [f"{device['label']} {one['name']}" for device in seen for one in device.get("noted", ()) if one["kind"] == kind]:
                    notes += self.remark("gear", says.format(len(found), in_order(found, ALL_NAMES)), todo, why)
            fine = f"장비 {count}대가 모두 답하고 새로 생긴 고장이나 정전이 없습니다." if notes else f"장비 {count}대가 모두 답하고 고장이나 정전이 없습니다."
            self.judged("gear", fine, f"장비 {count or len(wrong)}대를 확인했습니다.", wrong, [*notes, f"부하가 가장 높은 UPS는 {max(loads):.0f}%입니다." if loads else ""])
        for reach, says, needs in (("refused", "계정을 거절하는 장비가 {}대 있습니다: {}", DEVICE_REFUSES), ("new", "아직 읽지 못한 장비가 {}대 있습니다: {}", IN_A_MOMENT)):
            if names := [device["label"] for device in of(reach)]:
                self.unseen("gear", says.format(len(names), in_order(names)), needs, lost=True)

    def services(self) -> None:
        told, rows = self.of(*services.KINDS, *tasks.KINDS), self.facts.services
        wrong, named = self.told("services", told, lambda problem: [thing_key(problem["key"]).partition(":")[2]]), {problem["key"].partition(":")[2].removesuffix(" weak") for problem in told}
        if rows is None:
            self.unseen("services", *NOT_READ, lost=True)
            return
        self.known["services"] = {row["id"] for row in rows if row["state"] == "ok"} | ({"every"} if all(row["state"] != "new" for row in rows) else set())
        for row in rows:
            if row["state"] not in {"ok", "new"}:
                self.hold("services", f"service:{row['id']}", f"{row['name']} 서비스 이상" if row["state"] == "bad" else f"{row['name']} 정기 작업 이상", of=[row["id"]])
        if "every" not in named:  # The alarms wait a little before they speak of it.
            wrong += [found_here(f"{row['name']} 서비스 이상") for row in rows if row["state"] == "bad" and row["id"] not in named]
        fine = sum(row["state"] == "ok" for row in rows)
        if fine or wrong:
            self.judged("services", f"서비스와 정기 작업 {fine}개가 모두 정상입니다.", f"서비스와 정기 작업 {len(rows)}개를 확인했습니다.", wrong)
        if names := [row["name"] for row in rows if row["state"] == "new"]:
            self.unseen("services", f"아직 확인하지 못한 서비스와 정기 작업이 {len(names)}개 있습니다: {in_order(names)}", "정기 작업은 끝났다는 신호가 처음 온 뒤부터 확인합니다.", lost=False)

    def room(self) -> None:
        facts = self.facts
        wrong = self.told("room", self.of("room.hot"))
        watts = f"지금 쓰는 전력: {facts.watts / 1000:.1f}kW" if facts.watts else ""
        air = [celsius for celsius in (facts.air or {}).values() if 5 <= celsius <= 75]
        if air or wrong:
            warm = ""
            if air:
                middle = median(air)
                warm = f"서버에 들어가는 공기: {middle:.0f}°C (서버 {len(air)}대에서 측정)"
                self.known["room"] = {"room"} if middle < facts.limits.room else set()
                if middle >= facts.limits.room and not wrong:
                    wrong = [found_here(f"서버실이 너무 더움 ({middle:.0f}°C)")]
                    self.hold("room", "room.hot:room", wrong[0]["title"], of=["room"])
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
        for ((_, until), names), row in zip(sorted(ends.items()), wrong):
            self.hold("warranty", f"warranty:{until}", row["title"], of=names)
        self.known["warranty"] = {row["label"] for row in facts.warranty}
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
        wrong = self.told("collecting", self.of("target.down"), lambda problem: [care.one_name(problem["server"] or "prometheus")], lambda problem: exporter_of(problem["server"]) if problem["server"] else thing_key(problem["key"]))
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
        for row in answered:
            if not row["up"]:
                self.hold("collecting", exporter_of(row.get("server") or row["name"]), f"{row['name']} 측정 중단", of=[care.one_name(row.get("server") or row["name"])])
        self.known["collecting"] = {"prometheus", *(care.one_name(row.get("server") or row["name"]) for row in answered if row["up"])}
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
        way = lambda problem: [thing_key(problem["key"]).removeprefix("aquila.trouble:").removeprefix("channel:")]
        wrong = self.told("alarms", self.take(lambda problem: problem["key"].startswith("aquila.trouble:channel:") or problem["key"] == "aquila.trouble:report weak"), way)
        if facts.ways is None:
            self.unseen("alarms", *NOT_READ, lost=True)
            return
        if not facts.ways:
            nobody = found_here("지금은 장애가 나도 아무에게도 알림이 가지 않습니다.", "관리/설정의 '장애 알림'에서 받을 사람을 적으세요.")
            self.hold("alarms", "alarms:nobody", nobody["title"], of=["anybody"])
            self.judged("alarms", "", "알림을 보내는 방법이 모두 꺼져 있습니다.", [nobody, *wrong])
            return
        tried = [facts.ways_last[name] for name in facts.ways if name in facts.ways_last]
        self.known["alarms"] = {"anybody", "report", *(name for name in facts.ways if (facts.ways_last.get(name) or {}).get("ok"))}
        for name in facts.ways:
            if name in facts.ways_last and not facts.ways_last[name]["ok"]:
                self.hold("alarms", f"aquila.trouble:channel:{name}", "마지막 알림이 일부에게만 나감" if facts.ways_last[name].get("partly") else "마지막 알림이 나가지 않음", of=[name])
        failed = min((row for row in tried if not row["ok"]), key=lambda row: bool(row.get("partly")), default=None)  # First the way on which nobody got anything.
        if failed and not wrong:
            wrong = [found_here("마지막 알림이 일부에게만 나감" if failed.get("partly") else "마지막 알림이 나가지 않음", str(failed.get("detail") or "")[:300], since=failed["time"])]
        if facts.lost:
            nobody = found_here("급한 장애인데 아무에게도 알리지 않는 종류가 있음", " · ".join(facts.lost))
            self.hold("alarms", "alarms:unheard", nobody["title"], of=["anybody"])
            wrong = [nobody, *wrong]
        quiet = " · ".join(kind for kind in facts.unheard if kind not in facts.lost)
        named = lambda name: facts.ways_named.get(name) or alerts.WAYS.get(name, name)  # noqa: E731
        sent = sorted((facts.ways_sent[name], named(name)) for name in facts.ways if name in facts.ways_sent)  # First the one of which nobody knows for the longest time whether it still works.
        never = [named(name) for name in facts.ways if name not in facts.ways_sent]
        if sent or wrong:
            on = f"알림을 보내는 방법 {len(facts.ways)}가지가 켜져 있습니다."
            when = [f"마지막으로 보낸 시각: {moment(sent[0][0], facts.zone)}"] if len(facts.ways) == 1 and sent else [f"{name} 알림을 마지막으로 보낸 시각: {moment(time, facts.zone)}" for time, name in sent]
            tested = " · ".join([f"마지막 알림 훈련: {moment(facts.drill['begun'], facts.zone)}", drill.how_it_went(facts.drill, named=False)]) if facts.drill else ""
            none = f"아직 알림을 보낸 기록이 없는 방법: {' · '.join(never)}" if never else ""
            self.judged("alarms", f"알림을 보내는 방법 {len(facts.ways)}가지가 켜져 있고, 마지막 알림도 잘 나갔습니다." if tried else on, on, wrong, [*when, none, tested, f"아무에게도 알리지 않는 장애 종류: {quiet}" if quiet else ""])
        else:
            self.unseen("alarms", "알림을 켰지만 정말 나가는지는 아직 모릅니다. 알림을 보낸 기록이 없습니다.", "관리/설정의 '장애 알림'에서 시험 알림을 보내 보세요.")

    def copies(self) -> None:
        facts = self.facts
        wrong = self.told("copies", self.of("aquila.trouble", "aquila.off"))
        if facts.copies is None:
            self.unseen("copies", *NOT_READ, lost=True)
            return
        newest = facts.copies[0] if facts.copies else None
        if facts.copy_trouble and not wrong:
            wrong = [found_here("D-aquila 자료의 사본을 만들지 못함", facts.copy_trouble)]
        if newest and facts.now - newest["time"] > OLD_COPY and not wrong:
            wrong = [found_here(f"마지막 사본을 만든 지 {int((facts.now - newest['time']) // 86400)}일 지남", since=newest["time"])]
        if facts.copy_trouble or newest and facts.now - newest["time"] > OLD_COPY:
            self.hold("copies", "aquila.trouble:copy", "D-aquila 자료의 사본을 만들지 못함")
        if newest or wrong:
            self.judged("copies", "기록이 남고 있고 사본도 있습니다.", "D-aquila에 확인할 것이 있습니다.", wrong, [f"마지막 사본: {moment(newest['time'], facts.zone)}" if newest else "", f"다른 곳에 둔 마지막 사본: {moment(facts.copied_away, facts.zone)}" if facts.copied_away else ""])
        else:
            self.unseen("copies", "아직 사본이 없습니다.", "사본은 날마다 새벽 3시가 지나면 만듭니다. 내일 다시 확인하세요.")


# ---------------------------------------------------------------------------
# The whole
# ---------------------------------------------------------------------------


def result_of(rows: list[Row], noted: Iterable[str] = ()) -> Row:
    """The sentence at the top. "unknown": nothing is known to be wrong, but something that could be seen before cannot be seen now, so nobody can say that all is well.

    noted: the areas in which something is no trouble but has to be known, see Sheet.remark(). Many read only these few words.
    """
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
    if names := " · ".join(AREAS[area][1] for area in AREAS if area in {*noted}):
        says.append(f"고장은 아니지만 알아 둘 것이 있습니다: {names}")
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
        says = [f"새로 생긴 장애 {began}건, 끝난 장애 {ended}건, 아직 이어지는 장애 {going_on}건입니다."]
    else:
        says = [f"새로 생긴 장애는 없고, 전부터 이어지는 장애가 {going_on}건 있습니다." if going_on else "이 기간에 기록된 장애가 없습니다."]
    late = known_since is None or known_since > begin + 3600
    if late:
        says.append("이 기간의 처음에는 D-aquila가 아직 없어서 그때의 일은 모릅니다.")
    elif unwatched:
        says.append(f"이 가운데 {unwatched}시간은 D-aquila가 꺼져 있어서 그때의 일은 모릅니다.")
    return {"begin": begin, "end": now, "says": says, "rows": rows[:MOST_EVENTS], "more": max(0, len(rows) - MOST_EVENTS), "disks": changed[-MOST_EVENTS:], "whole": not (late or unwatched)}


def make(facts: Facts) -> Row:
    sheet = Sheet(facts)
    rows = sheet.make()
    groups = [{"id": group, "name": name, "rows": [row for row in rows if row["group"] == group]} for group, name in GROUPS.items()]
    return {"time": facts.now, "result": result_of(rows, [one["area"] for one in sheet.noted]), "groups": [group for group in groups if group["rows"]], "book": sheet.book()}


# ---------------------------------------------------------------------------
# What became of the things of the last paper
# ---------------------------------------------------------------------------


End = tuple[str, str, str, float, str]  # See ledger.Ledger.ends().


def how_it_ended(ends: Iterable[End]) -> dict[str, str]:
    """The last end of each thing: "" when it was well again. When two alarms of one thing ended at once, the doubt counts."""
    return {exporter_of(server) if kind == "target.down" and server else thing_key(f"{kind}:{place}"): how for kind, place, server, _, how in sorted(ends, key=lambda one: one[3:])}


def is_well(thing: Row, book: Row, ended: str | None = None) -> bool:
    """Whether somebody looked just now and found nothing wrong any more. It is not enough that nobody speaks of it: its server may be off, or its board silent.

    ended: how its alarm ended, None where nobody knows of an end. What has no names that somebody could look at is well when its alarm says so.
    """
    if not book["sure"] or ended:
        return False
    return book["known"].get(thing["area"], set()).issuperset(thing["of"]) if thing["of"] else ended == "" or thing["area"] in book["seen"]


def is_gone(thing: Row, book: Row) -> bool:
    """Whether it is on no list any more, as nobody can ever see it again then."""
    if book["there"] is None:
        return False
    whose = lambda name: {name.partition(":")[0], name.partition(":")[0].partition("/")[0]}  # A folder is "n1:/data", a bay "me5-1/0:12".
    return any(name not in book["there"] and not whose(name) & book["unmeasured"] for name in thing["of"])


def same_on_several(thing: Row, group: Row) -> bool:
    """When a service stops on many servers, one alarm speaks of all of them. The one that had it before still has it."""
    if not group.get("group") or not set(thing["of"]) & set(group["of"]) or thing["area"] != group["area"]:
        return False
    one, all_of_them = inside.thing_of(thing["key"]), inside.thing_of(group["key"])
    if one or all_of_them:  # A broken GPU has nothing to do with the driver that several servers changed.
        return bool(one and all_of_them) and one[0] == all_of_them[0]
    return thing["key"].partition(":")[0] == group["key"].partition(":")[0]


def compare(last: Row, book: Row, ends: Mapping[str, str]) -> tuple[Row, list[Row]]:
    """last: a paper that was kept. ends: how the alarms ended since then, see how_it_ended(). Returns what is told about it, and the things that stand in the next paper to be kept.

    What nobody can see now is not solved. It goes on into the next paper, until somebody sees it again or it is on no list any more.
    An alarm can also end without anything being mended: a cable that is missing for a week is accepted, and somebody takes a service off the list. That is told once, and never as solved.
    """
    old, now = {thing["key"]: thing for thing in last["things"]}, {thing["key"]: thing for thing in book["things"]}
    found: dict[str, list[Row]] = {"new": [], "still": [], "solved": [], "unsure": []}
    keep = []
    for key, thing in now.items():
        before = old.get(key) or next((group for group in old.values() if same_on_several(thing, group)), None)  # One of several, and the others are well again.
        times = before["times"] + 1 if before else 1
        keep.append({**thing, "times": times})
        if before:
            found["still"].append({"title": thing["title"], "state": thing["state"], "times": times, "worse": (before["state"], thing["state"]) == ("warn", "bad")})
        else:  # Where something could not be looked at the last time, it may have been there already.
            found["new"].append({"title": thing["title"], "state": thing["state"], "unseen": thing["area"] in last["dark"]})
    for key, thing in old.items():
        if key in now:
            continue
        row = {"title": thing["title"], "state": thing["state"]}
        if any(same_on_several(thing, other) for other in now.values()):
            found["still"].append({**row, "times": thing["times"] + 1, "worse": False})
            continue
        if thing.get("once"):
            continue  # A server that started again by itself did so once. Nobody solves that.
        ended = ends.get(key, thing.get("ended"))
        if is_well(thing, book, ended):
            found["solved"].append(row)
            continue
        found["unsure"].append({**row, "dropped": True} if ended else row)
        # Nobody can look at what has no name. When its alarm is not there any more, it is told once.
        if not ended and not is_gone(thing, book) and (thing["of"] or not book["sure"]):
            keep.append(thing if ended is None else {**thing, "ended": ended})
    order = lambda row: (row["state"] != "bad", natural(row["title"]))
    parts = {name: {"count": len(rows), "rows": sorted(rows, key=order)[:MOST_CHANGES]} for name, rows in found.items()}
    says = f"새로 생긴 문제 {len(found['new'])}건, 해결된 문제 {len(found['solved'])}건, 그대로인 문제 {len(found['still'])}건, 지금 확인하지 못한 문제 {len(found['unsure'])}건입니다." if any(found.values()) else "그때도 지금도 확인된 문제가 없습니다."
    return {"number": last["number"], "time": last["time"], "says": [says], **parts}, keep


def since_last(last: Row | None, book: Row, ends: Iterable[End] = ()) -> tuple[Row | None, Row]:
    """The comparison, and what the next one needs of this inspection when it is kept. last: None where no paper was kept yet. ends: how the alarms ended since then."""
    told, things = compare(last, book, how_it_ended(ends)) if last else (None, [{**thing, "times": 1} for thing in book["things"]])
    return told, {"things": things, "dark": sorted(book["dark"])}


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
            lines += ["", f"[{say(STATES[state])}] {language.capital(say(row['name']))}", one_after_the_other(map(say, row["says"]))]
            for one in row["wrong"][:MOST_IN_A_MAIL]:
                detail = say(one["detail"])
                lines.append(f"- {say(one['title'])}" + (f" ({say('시작')}: {moment(one['since'], zone)})" if one["since"] else ""))
                lines += [f"  {detail[:200]}"] if detail else []
            if row["count"] > MOST_IN_A_MAIL:
                lines.append(f"- {say('이 밖에')} +{row['count'] - MOST_IN_A_MAIL}")
            lines += [say(row["needs"])] if row["needs"] else []
    # What was never set up is the same every morning. One line each, and the screen says what it needs.
    for state in ("unknown", "ok"):
        short = [f"- {language.capital(say(row['name']))}: {one_after_the_other(map(say, row['says']))}" for row in rows if row["state"] == state and not row["lost"]]
        lines += ["", f"[{say(STATES[state])}]", *short] if short else []
    since = report.get("since")
    if since:
        lines += ["", say(f"지난 점검(제{since['number']}호, {moment(since['time'], zone)}) 뒤에 달라진 것"), " ".join(map(say, since["says"]))]
        for name, word in (("new", "새로 생김"), ("solved", "해결")):
            lines += [f"- [{say(word)}] {say(row['title'])}" for row in since[name]["rows"][:MOST_IN_A_MAIL]]
            if since[name]["count"] > MOST_IN_A_MAIL:
                lines.append(f"- [{say(word)}] {say('이 밖에')} +{since[name]['count'] - MOST_IN_A_MAIL}")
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
