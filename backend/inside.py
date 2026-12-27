"""Judges what the servers say about themselves: services that stopped, folders that are missing, programs that the kernel killed for want
of memory, how each server came to its last start, and a GPU driver that was changed without a restart. scripts/server-states.py writes that down there.

Nothing here asks anybody; d_aquila.py does that. Only what changed is news: a service that had failed already when D-aquila looked for
the first time is shown and not told, and a folder can only be missing where it was there once. Several servers with the same
trouble are one problem, so that nobody gets forty messages about one cause.
"""

from __future__ import annotations

import itertools
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from backend import spaces
from backend.alerts import Findings, Problem, listed


SERVICE, RESTARTED, MEMORY, FOLDER = "service.failed", "server.restarted", "memory.out", "storage.down"
KINDS = {SERVICE, RESTARTED, MEMORY}
# One of the troubles of GPUs, which devices.py finds. Its place tells it from them.
DRIVER, OF_DRIVER = "gpu.failed", " driver weak"
QUESTION = '{__name__=~"d_aquila_states_[a-z_]+"}'
READ = "d_aquila_states_read_seconds"
# The servers write once a minute. What is older says nothing about now.
OLD = 300
# So long a restart and a killed program stay in the list of what goes on.
SHOWN_FOR = 3600
# When D-aquila was away for longer than that, a restart meanwhile is no news.
NEWS_FOR = 86400
# From so many servers on, the same trouble is one problem. Its place begins with this sign. When the same comes over others much later, there is a second one, "*2".
MANY = 3
SEVERAL = "*"
# So long after its beginning others can still join it. People heard of it then, so whoever comes later is news.
JOINS = 1800
# So long a server has to be well again before it does not belong to it any more. As END_AFTER_UNSTEADY in alerts.py.
LEAVES = 1800
IN_FOLDER = " folder "
# It is just starting or stopping, or waits for its first try since the start of the server. Nobody can tell yet how it is.
UNSURE = "unsure"

# Without these the servers or the jobs stand still, so somebody has to know at night as well. What each of them is for, because their own names say little.
WELL_KNOWN = (
    (re.compile(r"slurmctld"), "Slurm에서 작업을 나눠 주는 프로그램"),
    (re.compile(r"slurmd"), "이 서버에서 Slurm 작업을 돌리는 프로그램"),
    (re.compile(r"slurmdbd"), "Slurm의 사용 기록을 모으는 프로그램"),
    (re.compile(r"munge"), "서버들이 서로를 알아보게 하는 프로그램"),
    (re.compile(r"sshd?"), "다른 컴퓨터에서 로그인하게 해 주는 프로그램"),
    (re.compile(r"sssd|nslcd|slapd|dirsrv@.+|winbind"), "계정을 확인하는 프로그램"),
    (re.compile(r"nfs-server|nfs-kernel-server|autofs|glusterd|gpfs|beegfs-.+|ceph-.+"), "여러 서버가 파일을 함께 쓰게 하는 프로그램"),
    (re.compile(r".+\.mount"), "디스크나 저장소를 폴더에 연결하는 일"),
)
# Slurm itself tells when one of these is away, but it needs some minutes for that: unit -> the problem that says so. {} is the server.
SLURM_NEEDS = 900
TOLD_BY_SLURM = {"slurmctld.service": "slurm.down:slurm", "slurmdbd.service": "slurm.down:slurmdbd weak", "slurmd.service": "node.down:{}"}


def called(unit: str) -> str:
    """The name that people type: sssd, but data.mount and backup.timer."""
    return unit.removesuffix(".service")


def purpose(unit: str) -> str:
    return next((words for pattern, words in WELL_KNOWN if pattern.fullmatch(called(unit))), "")


# ---------------------------------------------------------------------------
# What the servers say
# ---------------------------------------------------------------------------


@dataclass
class Inside:
    """The newest word of one server. parts: what it could tell. Of all others nobody knows how they are."""

    read: float = 0.0
    parts: set[str] = field(default_factory=set)
    services: dict[str, dict[str, Any]] = field(default_factory=dict)  # Unit -> state ("failed", "off" or UNSURE), about, since. Not those that are well.
    folders: dict[str, dict[str, Any]] = field(default_factory=dict)  # Folder -> there, kind, source.
    kills: list[dict[str, Any]] = field(default_factory=list)  # program, of, unit, limit, last
    start: dict[str, Any] = field(default_factory=dict)  # boot, clean, why, at
    driver: dict[str, str] = field(default_factory=dict)  # loaded, installed. Empty where both are the same.
    kernel: str = ""  # A newer one that was installed since the last start.
    program: str = ""  # The fingerprint of the program that says all this. "" is one from before they had one.


def read(rows: Iterable[Mapping[str, Any]], server_of: Callable[[Mapping[str, Any]], str]) -> dict[str, Inside]:
    found: dict[str, Inside] = {}
    for row in rows:
        labels, value = row["metric"], row["value"]
        if value is None:
            continue
        one, text = found.setdefault(server_of(labels), Inside()), {key: str(word) for key, word in labels.items()}
        match text.get("__name__", "").removeprefix("d_aquila_states_"):
            case "read_seconds":
                one.read = max(one.read, value)
            case "program":
                one.program = text.get("print", "")
            case "driver":
                one.driver = {key: text.get(key, "") for key in ("loaded", "installed")}
            case "kernel":
                one.kernel = text.get("version", "")
            case "known":
                one.parts.add(text.get("part", ""))
            case "service":
                one.services[text.get("unit", "")] = {"state": text.get("state", ""), "about": text.get("about", ""), "since": value}
            case "folder":
                one.folders[text.get("folder", "")] = {"there": value > 0, "kind": text.get("kind", ""), "source": text.get("source", "")}
            case "killed":
                one.kills.append({**{key: text.get(key, "") for key in ("program", "of", "unit", "limit")}, "last": value})
            case "start":
                boot = text.get("boot", "")
                one.start = {"boot": int(boot, 16) if re.fullmatch("[0-9a-f]{1,8}", boot) else 0, "clean": text.get("clean", ""), "why": text.get("why", ""), "at": value}
    return found


def put_right(one: Inside, ahead: float) -> None:
    """The clock of this server is ahead by so many seconds, and everything that it wrote down is."""
    for row in one.services.values():
        row["since"] -= ahead
    for kill in one.kills:
        kill["last"] -= ahead
    if one.start:
        one.start["at"] -= ahead
    one.read -= ahead


# ---------------------------------------------------------------------------
# What was usual
# ---------------------------------------------------------------------------


# Kept as words beside the others that the alarms remember, with one number at the end. Every place begins with the server.
WORDS = {
    "looked-into",  # gpu01 -> when it said something for the first time
    "first-look",  # gpu01:services -> when it could tell about this part for the first time. One that has just started cannot yet.
    "stopped-before",  # gpu01:sssd.service -> since when. It did not work at the first look, and it was never seen well since.
    "folder-there",  # gpu01:/home -> 1. It was connected once.
    "boot",  # gpu01 -> the number of its last start
    "fell",  # gpu01 -> when D-aquila saw that it had started again by itself
    "together",  # gpu01:service.failed:*:munge.service weak -> since when it is one of the servers of this problem
    "well-again",  # The same -> since when this server does not have the trouble any more
}
TIMES = WORDS - {"boot", "folder-there"}
Memory = dict[str, dict[str, float]]


def remembered(seen: Iterable[str]) -> Memory:
    memory: Memory = {kind: {} for kind in WORDS}
    for word in seen:
        kind, _, rest = word.partition(":")
        place, _, value = rest.rpartition(":")
        if kind in WORDS and place and re.fullmatch(r"\d+", value):
            memory[kind][place] = float(value)
    return memory


def words(memory: Memory) -> set[str]:
    return {f"{kind}:{place}:{value:.0f}" for kind, table in memory.items() for place, value in table.items()}


def is_word(word: str) -> bool:
    return word.partition(":")[0] in WORDS


def not_later(memory: Memory, now: float) -> None:
    """What lies in the future was written down while the clock of this server was wrong. It would count until the clock has caught up."""
    for kind in TIMES:
        memory[kind].update({place: now for place, when in memory[kind].items() if when > now})


def forget_others(memory: Memory, there: set[str]) -> None:
    """These are all servers there are. The others were taken away or have a new name."""
    for table in memory.values():
        for place in [place for place in table if place.partition(":")[0] not in there]:
            del table[place]


# ---------------------------------------------------------------------------
# What is wrong
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Thing:
    """What can be wrong with several servers at the same time. what: a unit or a folder, "" for the others."""

    kind: str
    what: str = ""

    def key(self, server: str) -> str:
        if self.kind == FOLDER:
            return f"{FOLDER}:{server}{IN_FOLDER}{self.what}"  # Not like gpu01:/home, which is a folder that a node_exporter measured. See spaces.place_of().
        if self.kind == SERVICE:
            return f"{SERVICE}:{server}:{self.what}{'' if purpose(self.what) else ' weak'}"
        return f"{self.kind}:{server}{OF_DRIVER if self.kind == DRIVER else ''}"


def thing_of(key: str) -> tuple[Thing, str] | None:
    """What a problem of this file is about, and its server. None: another file found it."""
    kind, _, place = key.partition(":")
    if kind == FOLDER and IN_FOLDER in place:
        server, _, folder = place.partition(IN_FOLDER)
        return Thing(FOLDER, folder), server
    if kind == SERVICE:
        server, _, unit = place.removesuffix(" weak").partition(":")
        return Thing(SERVICE, unit), server
    if kind == DRIVER and place.endswith(OF_DRIVER):
        return Thing(DRIVER), place.removesuffix(OF_DRIVER)
    return (Thing(kind), place) if kind in KINDS else None


def is_several(server: str) -> bool:
    return server.startswith(SEVERAL)


PART_OF = {SERVICE: "services", FOLDER: "folders", MEMORY: "memory", RESTARTED: "start", DRIVER: "driver"}


@dataclass
class Around:
    """What else is known about the servers. d_aquila.py says it."""

    own: str  # The server of D-aquila. Its missing folders and its restarts are told already.
    nodes: set[str] | None  # Those where Slurm starts jobs. None: there are some, but nobody can say which.
    open: Callable[[str], bool]  # Whether a problem with this key goes on, also one that has just begun.
    known: Mapping[str, bool]  # The problems of these kinds that are remembered, and whether they are open.
    expected: Callable[[str, float], bool]  # Whether somebody worked on this server around this time, or people heard already that it was away.
    away: Callable[[str, str], bool]  # Whether the server is away from which this share comes: kind, source.
    ignored: Callable[[str, str], bool]  # Whether somebody said that nobody wants to hear of this unit or folder: server, what.
    when: Callable[[float], str]


def matters(kill: Mapping[str, Any], node: bool) -> bool:
    """Whether the server ran out of memory. A job or a container that wants more than it may have is stopped by the kernel as well, and that is as it should be."""
    if kill["of"] == "service":
        return True
    # Slurm starts jobs in many ways. Who is in doubt there says nothing.
    return kill["limit"] == "server" and kill["of"] != "job" and not node


@dataclass
class Seen:
    """What one look at the servers showed."""

    wrong: dict[Thing, dict[str, dict[str, Any]]] = field(default_factory=dict)
    parts: dict[str, set[str]] = field(default_factory=dict)  # Server -> what it could tell just now.
    unsure: set[tuple[Thing, str]] = field(default_factory=set)  # And of which things there nobody can say how they are.

    def looked(self, thing: Thing, server: str) -> bool:
        return PART_OF[thing.kind] in self.parts.get(server, ()) and (thing, server) not in self.unsure


def judge(servers: Mapping[str, Inside], memory: Memory, around: Around, now: float) -> Findings:
    seen = Seen()
    not_later(memory, now)
    for server, one in servers.items():
        if now - one.read > OLD:
            continue
        seen.parts[server] = set(one.parts)
        memory["looked-into"].setdefault(server, now)
        first = {part for part in one.parts if f"{server}:{part}" not in memory["first-look"]}
        memory["first-look"].update({f"{server}:{part}": now for part in first})
        if "services" in one.parts:
            stopped_there(server, one, memory, around, seen, "services" in first, now)
        if "folders" in one.parts:
            missing_there(server, one, memory, around, seen)
        if "memory" in one.parts:
            killed_there(server, one, memory, around, seen, now)
        if "start" in one.parts:
            started_there(server, one, memory, around, seen, now)
        if "driver" in one.parts and one.driver:  # Also when it was so at the first look: nobody finds it out before a job fails.
            seen.wrong.setdefault(Thing(DRIVER), {})[server] = one.driver
    found, bad, groups = Findings(), set(), groups_in(memory)
    for thing, rows in seen.wrong.items():
        for problem, members in problems_of(thing, rows, around, groups, now):
            found.bad.append(problem)
            bad.add(problem.key)
            if problem.servers:
                for server in members:
                    memory["together"].setdefault(f"{server}:{problem.key}", now)
    for key in around.known:
        about = thing_of(key)
        if about and key not in bad:
            settle(found, key, *about, seen, groups, around)
    for key, members in groups_in(memory).items():
        thing = thing_of(key)[0]
        for server in members:
            leave_group(f"{server}:{key}", key in bad or bool(around.known.get(key)), server in seen.wrong.get(thing, ()), seen.looked(thing, server), memory, now)
    return found


def groups_in(memory: Memory) -> dict[str, dict[str, float]]:
    """The problems of several servers: key -> server -> since when it is one of them."""
    groups: dict[str, dict[str, float]] = {}
    for place, since in memory["together"].items():
        server, _, key = place.partition(":")
        if thing_of(key):
            groups.setdefault(key, {})[server] = since
    return groups


def leave_group(place: str, goes_on: bool, wrong: bool, looked: bool, memory: Memory, now: float) -> None:
    """Whoever was well for a while is news when it has the trouble again, also while the others still have it."""
    if wrong:
        memory["well-again"].pop(place, None)
    elif looked:
        memory["well-again"].setdefault(place, now)
    if not goes_on or now - memory["well-again"].get(place, now) >= LEAVES:
        memory["together"].pop(place, None)
        memory["well-again"].pop(place, None)


def settle(found: Findings, key: str, thing: Thing, server: str, seen: Seen, groups: Mapping[str, Mapping[str, float]], around: Around) -> None:
    """A problem that is not there any more is over only when somebody could look."""
    if is_several(server):
        if all(seen.looked(thing, name) for name in groups.get(key, ())):
            found.good.add(key)
    elif server in seen.wrong.get(thing, ()) or thing.what and around.ignored(server, thing.what):
        found.gone.add(key)  # It is one of several now, or nobody wants to hear of it.
    elif seen.looked(thing, server):
        found.good.add(key)


def stopped_there(server: str, one: Inside, memory: Memory, around: Around, seen: Seen, first: bool, now: float) -> None:
    before = memory["stopped-before"]
    for place in [place for place in before if place.partition(":")[0] == server and place.partition(":")[2] not in one.services]:
        del before[place]  # It works. When it stops again, that is news.
    for unit, about in one.services.items():
        if first:
            before[f"{server}:{unit}"] = max(0.0, about["since"])
        thing, by_slurm = Thing(SERVICE, unit), TOLD_BY_SLURM.get(unit)
        if about["state"] == UNSURE:
            seen.unsure.add((thing, server))
            continue
        if f"{server}:{unit}" in before or around.ignored(server, unit):
            continue
        # What people heard here already goes on here.
        heard = any(is_open and (key == thing.key(server) or thing_of(key)[0] == thing and f"{server}:{key}" in memory["together"]) for key, is_open in around.known.items())
        if by_slurm and not heard and (now - about["since"] < SLURM_NEEDS or around.open(by_slurm.format(server))):
            continue
        seen.wrong.setdefault(thing, {})[server] = about


def missing_there(server: str, one: Inside, memory: Memory, around: Around, seen: Seen) -> None:
    once = memory["folder-there"]
    for place in [place for place in once if place.partition(":")[0] == server and place.partition(":")[2] not in one.folders]:
        del once[place]  # Somebody took it out of the list of the server.
    for folder, about in one.folders.items():
        if not spaces.holds_data(about["kind"], folder):
            continue
        if about["there"]:
            once[f"{server}:{folder}"] = 1.0
        elif server != around.own and f"{server}:{folder}" in once and not around.ignored(server, folder):
            if around.away(about["kind"], about["source"]):
                seen.unsure.add((Thing(FOLDER, folder), server))  # The server behind it is told. Until it is back, nobody can say more about this one.
            else:
                seen.wrong.setdefault(Thing(FOLDER, folder), {})[server] = about


def killed_there(server: str, one: Inside, memory: Memory, around: Around, seen: Seen, now: float) -> None:
    new = [kill for kill in one.kills if kill["last"] > memory["first-look"][f"{server}:memory"] and now - kill["last"] < SHOWN_FOR]
    killed = [kill for kill in new if matters(kill, around.nodes is None or server in around.nodes)]
    if killed:
        seen.wrong.setdefault(Thing(MEMORY), {})[server] = {"programs": sorted({kill["program"] for kill in killed})}
    elif around.nodes is None and any(matters(kill, False) for kill in new):
        seen.unsure.add((Thing(MEMORY), server))


def started_there(server: str, one: Inside, memory: Memory, around: Around, seen: Seen, now: float) -> None:
    """The kernel gives every start a number, so a clock that is put right looks like none."""
    boot, before = float(one.start["boot"]), memory["boot"].get(server)
    memory["boot"][server] = boot
    if before not in {None, boot} and one.start["clean"] == "no" and server != around.own and now - one.start["at"] < NEWS_FOR and not around.expected(server, one.start["at"]):
        memory["fell"][server] = now
    if now - memory["fell"].get(server, now) >= SHOWN_FOR:
        del memory["fell"][server]
    if server in memory["fell"]:
        seen.wrong.setdefault(Thing(RESTARTED), {})[server] = one.start


def problems_of(thing: Thing, rows: Mapping[str, dict[str, Any]], around: Around, groups: Mapping[str, Mapping[str, float]], now: float) -> list[tuple[Problem, list[str]]]:
    """One problem for each server, or one for all that have it since about the same time. What people heard of one server stays with that server."""
    mine = {key: members for key, members in groups.items() if thing_of(key)[0] == thing and around.known.get(key)}
    young = next((key for key, members in mine.items() if now - min(members.values()) < JOINS), "")
    alone, rest, several = [], [], {}
    for server in sorted(rows, key=spaces.natural):
        key = next((key for key, members in mine.items() if server in members), "")
        if key:
            several.setdefault(key, []).append(server)
        else:
            (alone if around.known.get(thing.key(server)) else rest).append(server)
    if rest and young:
        several[young] = sorted([*several.get(young, ()), *rest], key=spaces.natural)
    elif len(rest) >= MANY:
        names = (f"{SEVERAL}{number}" if number > 1 else SEVERAL for number in itertools.count(1))
        several[next(key for key in map(thing.key, names) if not around.known.get(key))] = rest
    else:
        alone += rest
    found = [(described(thing, {server: rows[server] for server in members}, thing_of(key)[1], around), members) for key, members in several.items()]
    return [*found, *((described(thing, {server: rows[server]}, server, around), [server]) for server in alone)]


def described(thing: Thing, rows: Mapping[str, dict[str, Any]], place: str, around: Around) -> Problem:
    """The words of a problem. A detail has its parts between dots, and each of them is put into English by itself."""
    server, names, count, one = next(iter(rows)), list(rows), len(rows), next(iter(rows.values()))
    several, key = is_several(place), thing.key(place)
    if thing.kind == SERVICE:
        unit = called(thing.what)
        title = f"서버 {count}대에서 {unit} 서비스 멈춤" if several else f"{server} {unit} 서비스 멈춤"
        if all(row["state"] == "off" for row in rows.values()):
            detail = f"서버를 켜면 함께 켜지는 서비스인데 실행 중에 꺼졌습니다. 일부러 끄지 않았다면 그 서버에서 systemctl status {unit} 명령을 실행해 확인하세요."
        else:
            detail = f"오류로 멈췄습니다. 그 서버에서 systemctl status {unit} 명령을 실행하면 이유가 나옵니다."
        parts = [purpose(thing.what) or one["about"].replace(" · ", " "), detail]
    elif thing.kind == FOLDER:
        title = f"서버 {count}대에서 {thing.what} 연결 안 됨" if several else f"{server} {thing.what} 연결 안 됨"
        parts = [spaces.LEFT_OUT]
    elif thing.kind == MEMORY:
        title = f"서버 {count}대에서 메모리가 모자라 프로그램이 종료됨" if several else f"{server} 메모리가 모자라 프로그램이 종료됨"
        programs = sorted({program for row in rows.values() for program in row["programs"]})
        parts = [f"Linux가 강제로 끝낸 프로그램: {listed(programs)}"]
    elif thing.kind == DRIVER:
        title = f"서버 {count}대에서 GPU 드라이버가 바뀌었는데 다시 켜지 않음" if several else f"{server} GPU 드라이버가 바뀌었는데 다시 켜지 않음"
        same = all(row == one for row in rows.values())
        parts = ["새로 시작하는 GPU 작업이 실패할 수 있습니다. 돌고 있는 작업이 끝나면 서버를 다시 켜세요.", f"돌고 있는 버전 {one['loaded']}, 설치된 버전 {one['installed']}" if same else ""]
    elif several:
        title, parts = f"서버 {count}대가 저절로 다시 켜짐", ["정상으로 끈 기록이 없습니다. 여러 대가 함께 꺼졌다면 정전이나 전원 장치를 의심하세요."]
    else:
        title, parts = f"{server} 저절로 다시 켜짐", [f"{around.when(one['at'])}에 다시 켜졌습니다.", WHY.get(one["why"], WHY[""])]
    if several:
        parts = [listed(names), *parts]
    return Problem(thing.kind, key.partition(":")[2], title, " · ".join(filter(None, parts)), server="" if several else server, servers=tuple(names) if several else ())


WHY = {
    "crash": "그 전에 운영체제가 오류로 멈춘 기록이 있습니다.",
    "heat": "그 전에 서버가 너무 뜨거워진 기록이 있습니다.",
    "": "정상으로 끈 기록이 없고, 이유는 로그에 없습니다. 전원이 끊겼거나 서버가 멈췄을 수 있습니다.",
}


# ---------------------------------------------------------------------------
# For the screens
# ---------------------------------------------------------------------------


def for_the_page(servers: Mapping[str, Inside], memory: Memory, ignored: Callable[[str, str], bool], now: float) -> dict[str, dict[str, Any]]:
    """Server -> what its card says. None stands for a part that nobody could look at. before: it was like that at the first look. driver: whether it told of its GPU driver."""
    found = {}
    for server, one in servers.items():
        if now - one.read > OLD or not one.parts:
            continue
        found[server] = {
            "stopped": [
                {"unit": called(unit), "state": about["state"], "since": about["since"], "before": f"{server}:{unit}" in memory["stopped-before"], "ignored": ignored(server, unit)}
                for unit, about in sorted(one.services.items()) if about["state"] != UNSURE
            ] if "services" in one.parts else None,
            "missing": [
                {"folder": folder, "before": f"{server}:{folder}" not in memory["folder-there"], "ignored": ignored(server, folder)}
                for folder, about in sorted(one.folders.items()) if not about["there"] and spaces.holds_data(about["kind"], folder)
            ] if "folders" in one.parts else None,
            "kernel": one.kernel if "kernel" in one.parts else None,
            "driver": "driver" in one.parts,
            "start": {key: one.start[key] for key in ("at", "clean", "why")} if one.start else None,
        }
    return found
