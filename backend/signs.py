"""Judges two signs of trouble that Prometheus has already: memory that goes bad or is missing, and network connections that damage what goes through them.

Nothing here asks anybody by itself, and nothing new is needed on the servers: every node_exporter tells these numbers. Such a trouble comes
and goes with the work of a server. So it is told once, and it is over only after a time without a new error in which somebody could look.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import timedelta, tzinfo
from typing import Any

from backend import devices, gear, ledger, network, sums
from backend.alerts import Findings, Problem, listed
from backend.spaces import natural


# So often it is asked, in seconds. The numbers are those of minutes and hours, and a large cluster has thousands of them.
EVERY = 300
HOUR = 3600  # The errors of so long are asked for. A server that broke down with one is silent, but its error is still among these.
LATE = 300  # What happened between two answers of a server shows only in a time that begins before the first of them.
LOOKS_OF_A_DAY = 86400 // EVERY
WEEK = 7
# Corrected errors on so many days of a week are a sign. One burst is none: a single cell can give thousands and never do harm.
DAYS = 3
# A new kernel keeps a little more or less for itself. Only what is more than both of these is a module.
SMALLER, LEAST = 0.03, 3 * 1024
FEWER = 0.75  # With a processor gone, at least a quarter of the cores is gone as well.
# From so many servers on, the same trouble is one problem, whose place begins with this sign and the time of its beginning. For so long others can join it.
MANY, SEVERAL, JOINS = 3, "*", 1800
KINDS = {"part.failed", "link.down"}
BROKEN, MOVING = 1.0, 2.0  # What is wrong with a connection. The worse one counts.
OF_A_SWITCH = {"자꾸 끊겼다가 붙음", "전송 오류가 늘고 있음"}  # The same as a switch says it, see gear.judge_port().


# ---------------------------------------------------------------------------
# The questions. Only what is wrong comes back.
# ---------------------------------------------------------------------------


SIZES = "max by (instance) (node_memory_MemTotal_bytes)"
CORES = sums.questions()["cores"]
COUNTED = "group by (instance) (node_edac_correctable_errors_total)"
WIRES = f'{{device!~"{network.NOT_REAL}|{devices.COME_AND_GO}"}}'
# Fast cards for Ethernet call themselves ports of InfiniBand as well. With InfiniBand the server also has a card named ib0 or so.
WITH_INFINIBAND = 'and on (instance) node_network_info{device=~"ib.*"}'


def memory_errors(which: str, seconds: int, back: int = 0) -> str:
    """Those of so many seconds, which ended so many seconds ago."""
    return f"sum by (instance) (increase(node_edac_{which}_errors_total[{seconds}s]{f' offset {back}s' if back else ''})) > 0"


def days_since(begin: float, now: float, zone: tzinfo | None) -> dict[int, tuple[int, int]]:
    """The number of each day -> how many seconds of it to ask for, and how long ago they ended. So an error counts for the day on which it came, and not for the one on which somebody looked."""
    found, day, today = {}, ledger.day_of(begin, zone), ledger.day_of(now, zone)
    while day <= today:
        start, end = max(begin, ledger.start_of(day, zone) - LATE), min(now, ledger.start_of(day + timedelta(days=1), zone))
        found[day.toordinal()] = max(1, int(end - start)), int(now - end)
        day += timedelta(days=1)
    return found


def lately_on(seconds: int) -> str:
    """While a server starts, its connections come and go."""
    return f"unless on (instance) (node_time_seconds - node_boot_time_seconds < {seconds})"


def moving() -> str:
    """How often a connection was lost in an hour. A card counts its loss and its return, a port of InfiniBand only the loss."""
    of = lambda counter, by, more="": f"(increase({counter}[{gear.MOVES_WITHIN}s]) / {by} >= {gear.MOVES} {more} {lately_on(gear.MOVES_WITHIN)})"  # noqa: E731
    return " or ".join([
        of(f"node_network_carrier_changes_total{WIRES}", 2), *(of(f"node_infiniband_{name}_total", 1, WITH_INFINIBAND) for name in ("link_downed", "link_error_recovery")),
    ])


def broken() -> list[str]:
    """How much was damaged on its way, one question for each counter. It has to go on, so there are errors in each third of the time, and to be a share that somebody notices."""
    third = gear.WRONG_WITHIN // 3

    def of(counter: str, packets: str = "", more: str = "") -> str:
        whole = f"increase({counter}[{gear.WRONG_WITHIN}s])"
        share = f"and {whole} >= {gear.WRONG_SHARE} * increase({packets}[{gear.WRONG_WITHIN}s])" if packets else ""
        goes_on = " ".join(f"and increase({counter}[{third}s]{f' offset {third * back}s' if back else ''}) > 0" for back in range(3))
        return " ".join(f"{whole} >= {gear.WRONG} {share} {goes_on} {more} {lately_on(gear.WRONG_WITHIN)}".split())

    return [
        *(of(f"node_network_{way}_errs_total{WIRES}", f"node_network_{way}_packets_total{WIRES}") for way in ("receive", "transmit")),
        *(of(f"node_infiniband_{name}_total", more=WITH_INFINIBAND) for name in ("symbol_error", "port_errors_received")),
    ]


@dataclass
class Seen:
    """What one look showed. None: nobody could tell just now."""

    sizes: dict[str, float] = field(default_factory=dict)  # Server -> how much memory it has, in MiB. Who is not in here did not answer.
    cores: dict[str, int] = field(default_factory=dict)  # Asked in the same moment. Older numbers would blame a module for the memory of a processor that is gone.
    counted: set[str] | None = None  # The servers whose memory counts its errors, and that answer now. An error can also be known of another one.
    corrected: dict[str, set[int]] = field(default_factory=dict)  # Server -> the days on which it corrected errors.
    uncorrected: set[str] = field(default_factory=set)
    lines: dict[tuple[str, str], tuple[float, float]] | None = None  # Server and port -> what is wrong with it, and how often.


def look(ask: Callable[[str], list[dict[str, Any]] | None], named: Callable[[dict[str, Any]], str], begin: float, now: float, zone: tzinfo | None) -> Seen | None:
    """None: there was no answer, or nobody measures any server. begin: from when on it asks for errors of the memory, see reach_back()."""
    if not (sizes := ask(SIZES)):
        return None
    seen = Seen()
    for row in sizes:
        if row["value"]:
            seen.sizes[named(row["metric"])] = max(seen.sizes.get(named(row["metric"]), 0), row["value"] / 1024**2)
    for row in ask(CORES) or ():
        seen.cores[named(row["metric"])] = max(seen.cores.get(named(row["metric"]), 0), int(row["value"] or 0))
    if (counted := ask(COUNTED)) is not None:
        uncorrected = ask(memory_errors("uncorrectable", int(now - begin)))
        corrected = {day: ask(memory_errors("correctable", *span)) for day, span in days_since(begin, now, zone).items()}
        if uncorrected is not None and None not in corrected.values():
            for day, rows in corrected.items():
                for row in rows or ():
                    seen.corrected.setdefault(named(row["metric"]), set()).add(day)
            seen.uncorrected, seen.counted = ({named(row["metric"]) for row in rows} for rows in (uncorrected, counted))
    answers = [(what, ask(question)) for what, question in [(MOVING, moving()), *((BROKEN, question) for question in broken())]]
    if all(rows is not None for _, rows in answers):
        seen.lines = {}
        for what, rows in answers:
            for row in rows or ():
                labels, device = row["metric"], devices.short(row["metric"].get("device"), 40)
                if device and ":" not in device and row["value"] is not None:
                    place = named(labels), f"{device}/{devices.short(labels['port'], 5) or 1}" if "port" in labels else device
                    seen.lines[place] = max(seen.lines.get(place, (0.0, 0.0)), (what, float(round(row["value"]))))
    return seen


# ---------------------------------------------------------------------------
# What is remembered
# ---------------------------------------------------------------------------


# As devices.WORDS: kept beside the others that the alarms remember, with so many numbers at the end. A quiet look is one in which all was well.
WORDS = {
    "memory-usual": 2,  # gpu01 -> how much memory it had at most, in MiB, and how many cores
    "memory-less": 2,  # gpu01 -> how much it has now, since when. 0: people live with it like this
    "memory-day": 1,  # gpu01:739613 -> 1. On this day it corrected errors.
    "memory-errors": 2,  # gpu01:corrected or gpu01:uncorrected -> how many quiet looks since the last error, and in how many looks an error is still one that the board of the server told of
    "memory-asked": 3,  # * -> when somebody could look for the last time, from when on that look asked, and when looking began again after a time without
    "line-errors": 4,  # gpu01:mlx5_0/1 -> what is wrong, how often at its worst, the beginning of the problem that it shares with others or 0, how many quiet looks. Below 0: how many without a cable or without the port
}
Memory = devices.Memory


def remembered(seen: Iterable[str]) -> Memory:
    return devices.remembered(seen, WORDS)


def is_word(word: str) -> bool:
    return word.partition(":")[0] in WORDS


def forget_others(memory: Memory, there: set[str]) -> None:
    """These are all servers there are. The others were taken away or have a new name."""
    for kind, table in memory.items():
        if kind == "memory-asked":
            continue
        for place in [place for place in table if (place if kind in {"memory-usual", "memory-less"} else place.rpartition(":")[0]) not in there]:
            del table[place]


def reach_back(memory: Memory, now: float) -> tuple[float, float, float]:
    """The word "memory-asked" of a look at this time. When nobody could look for a while, it asks for the errors of that time as well, and does so for an hour: not every server is asked again at once."""
    last, begin, again = memory["memory-asked"].get(SEVERAL, (0.0, 0.0, 0.0))
    if not 0 < last <= now:
        return now, now - HOUR, 0.0
    if now - last > HOUR - LATE:
        return now, max(last - LATE, now - WEEK * 86400), now
    return now, begin if now - again < HOUR else now - HOUR, again


OF_MEMORY = re.compile(r"part\.failed:(.+):memory (errors|size)( weak)?")
OF_A_LINE = re.compile(r"link\.down:(.+) errors weak")


def is_mine(key: str) -> bool:
    """Whether this file found the problem. No look at the boards or at the cables can say that it is over."""
    return bool(OF_MEMORY.fullmatch(key) or OF_A_LINE.fullmatch(key))


# ---------------------------------------------------------------------------
# What is wrong
# ---------------------------------------------------------------------------


@dataclass
class Around:
    """What else is known. d_aquila.py says it."""

    today: int  # The number of the day.
    known: Mapping[str, tuple[bool, tuple[str, ...]]]  # The problems of these KINDS that are remembered: whether they are open, and the servers they are about.
    there: set[str] | None = None  # All servers there are. None: that is not certain now.
    ports: Mapping[str, Mapping[str, devices.Port]] = field(default_factory=dict)  # Server -> its ports, as they were at the last look at the cables.
    real: Callable[[str], bool] = lambda _server: True  # The memory of a virtual server is what somebody gave it.
    by_switch: set[str] = field(default_factory=set)  # The servers of which a switch says already that their connection is bad.

    def is_open(self, key: str) -> bool:
        return self.known.get(key, (False, ()))[0]


def told_by_switches(rows: Iterable[Mapping[str, Any]]) -> set[str]:
    """rows: the devices as gear.py knows them. Both ends of a cable see the same trouble."""
    ports = (port for row in rows for port in row["ports"].values() if port.get("level") in gear.TROUBLES and port.get("what") in OF_A_SWITCH)
    return {name for port in ports if (name := (port.get("peer") or {}).get("name"))}


def judge(seen: Seen, memory: Memory, around: Around, now: float) -> Findings:
    found = Findings()
    if around.there:
        forget_others(memory, around.there)
        found.gone |= {key for key, (_, servers) in around.known.items() if is_mine(key) and servers and not around.there.intersection(servers)}
    # While the board of the server says that its memory is broken, people know enough, and even which module it is. When it only sees a sign of trouble, worse news is news.
    boards = [key.removeprefix("part.failed:") for key, (is_open, _) in around.known.items() if is_open and key.startswith("part.failed:") and ":memory:" in key]
    broken, named = ({key.partition(":memory:")[0] for key in keys} for keys in ([key for key in boards if not key.endswith(" weak")], boards))
    for server, size in seen.sizes.items():
        if around.real(server):
            judge_size(found, server, size, seen.cores.get(server, 0), server in broken, memory, around, now)
    if seen.counted is not None:
        judge_errors(found, seen, broken, named, memory, around)
        memory["memory-asked"][SEVERAL] = reach_back(memory, now)
    if seen.lines is not None:
        judge_lines(found, seen, memory, around, now)
    return found


def judge_size(found: Findings, server: str, size: float, cores: int, told: bool, memory: Memory, around: Around, now: float) -> None:
    key = f"part.failed:{server}:memory size weak"
    usual, had = memory["memory-usual"].get(server, (0.0, 0))
    if usual - size < max(usual * SMALLER, LEAST):
        memory["memory-usual"][server] = (max(usual, size), cores or had)
        if memory["memory-less"].get(server, (0, 1))[1] == 0 and key in around.known:
            found.gone.add(key)  # Accepted just now. That is no memory that came back.
        else:
            memory["memory-less"].pop(server, None)
            found.good.add(key)
        return
    shown, since = memory["memory-less"].get(server, (0.0, now))
    if abs(shown - size) > size * SMALLER or since > now:
        since = now
    if now - since >= devices.ACCEPT_AFTER:  # People live with it like this.
        memory["memory-usual"][server] = (size, cores or had)
        memory["memory-less"][server] = (size, 0.0)
        found.gone.add(key)
        return
    memory["memory-less"][server] = (size, since)
    if told:
        found.gone.add(key)
        return
    if 0 < cores <= had * FEWER:
        why = f"CPU 코어도 {had:.0f}개에서 {cores}개로 줄었습니다. 프로세서 하나가 빠졌거나 고장으로 꺼졌을 수 있습니다."
    else:
        why = "메모리 모듈이 빠졌거나 고장으로 꺼졌을 수 있습니다."
    detail = f"{why} 일부러 뺐다면 7일 뒤에 이 알림이 끝납니다. 아니라면 서버의 관리 보드나 BIOS 화면에서 확인하고, 제조사에 점검을 문의하세요."
    title = f"{server} 메모리가 {usual / 1024:.0f} GB에서 {size / 1024:.0f} GB로 줄어듦"
    found.bad.append(Problem("part.failed", f"{server}:memory size weak", title, detail, server=server))


def judge_errors(found: Findings, seen: Seen, broken: set[str], named: set[str], memory: Memory, around: Around) -> None:
    """broken, named: the servers whose board says that a module is broken, or says anything about one."""
    days, held = memory["memory-day"], memory["memory-errors"]
    days.update({f"{server}:{day}": (1.0,) for server, its in seen.corrected.items() for day in its})
    this_week = {str(around.today - back) for back in range(WEEK)}
    for place in [place for place in days if place.rpartition(":")[2] not in this_week]:
        del days[place]
    number = Counter(place.rpartition(":")[0] for place in days)
    silent = (seen.uncorrected | seen.corrected.keys()) - seen.counted
    servers = seen.counted | (silent & around.there if around.there else silent)  # One that was taken away stands among the errors of the last hour as well.
    for server in sorted(servers, key=natural):
        for which, wrong, enough, told in (("uncorrected", server in seen.uncorrected, True, server in broken), ("corrected", server in seen.corrected, number[server] >= DAYS, server in named)):
            place, weak = f"{server}:{which}", " weak" if which == "corrected" else ""
            key = f"part.failed:{server}:memory errors{weak}"
            if weak and f"{server}:uncorrected" in held:  # The worse one is told, and it is the same memory.
                held.pop(place, None)
                found.gone.add(key)
                continue
            if not wrong and server not in seen.counted:
                continue  # It is silent. That is no quiet look.
            if place in held or wrong and enough:
                quiet, board = held.get(place, (0.0, 0.0))
                # The board can be content again while its error is still among those of the last hour. Only a later one is new.
                board = HOUR // EVERY + 1.0 if told else max(board - 1, 0.0) if wrong else min(board, 1.0)
                held[place] = (0.0 if wrong else quiet + 1, board)
                if held[place][0] >= WEEK * LOOKS_OF_A_DAY:
                    del held[place]
            if place not in held:
                found.good.add(key)
            elif held[place][1]:
                found.gone.add(key)
            else:
                found.bad.append(Problem("part.failed", f"{server}:memory errors{weak}", f"{server} 메모리 이상 징후" if weak else f"{server} 메모리 고장", CORRECTED if weak else UNCORRECTED, server=server))
    for place in [place for place, (_, board) in held.items() if not board and place.rpartition(":")[0] not in servers]:
        server, _, which = place.rpartition(":")
        if f"part.failed:{server}:memory errors{' weak' if which == 'corrected' else ''}" not in around.known:
            del held[place]  # Nobody heard of it, or it was given up.


UNCORRECTED = (
    "고치지 못한 메모리 오류가 있었습니다. 프로그램이나 서버가 갑자기 멈출 수 있습니다. 교체한 뒤 7일 동안 새 오류가 없으면 이 알림이 끝납니다. "
    "서버의 관리 보드나 BIOS 화면에서 어느 메모리 모듈인지 확인하고, 제조사에 교체를 문의하세요."
)
CORRECTED = (
    "저절로 고친 메모리 오류가 여러 날 되풀이되었습니다. 아직 문제는 없지만 이런 메모리 모듈은 고장 나는 일이 많습니다. 7일 동안 새 오류가 없으면 이 알림이 끝납니다. "
    "서버의 관리 보드나 BIOS 화면에서 어느 모듈인지 확인하고, 제조사에 교체를 문의하세요."
)


# --- connections ---


def key_of(place: str, began: float) -> str:
    if not began:
        return f"link.down:{place} errors weak"
    return f"link.down:{SEVERAL}{began:.0f}:{'InfiniBand' if devices.is_infiniband(place) else 'Ethernet'} errors weak"


def server_in(place: str) -> str:
    return place.rpartition(":")[0]


def judge_lines(found: Findings, seen: Seen, memory: Memory, around: Around, now: float) -> None:
    held, wrong = memory["line-errors"], {f"{server}:{port}": worst for (server, port), worst in seen.lines.items()}

    def active(place: str) -> bool | None:
        """None: nobody could look at the ports of this server. One without a cable says nothing about the errors, and neither does one that is not there any more. What stands above the ports (a bond) only repeats them."""
        server, _, port = place.rpartition(":")
        ports = around.ports.get(server)
        return bool((known := ports.get(port)) and known.active) if ports and server in seen.sizes else None

    for place, worst in wrong.items():
        if place in held:
            what, count, began, _ = held[place]
            held[place] = (*max((what, count), worst), began, 0.0)
        elif active(place) and (devices.is_infiniband(place) or server_in(place) not in around.by_switch):
            held[place] = (*worst, 0.0, 0.0)
    left = set()
    for place, (what, count, began, quiet) in list(held.items()):
        if place in wrong:
            continue
        if not (used := active(place)) and key_of(place, began) not in around.known:
            del held[place]  # Nobody heard of it, or it was given up.
        elif used is not None:
            # Another card, another port, or the cable was taken out: after a day there is nothing left to look at. When it is plugged in again before that, its quiet day begins anew.
            held[place] = (what, count, began, max(quiet, 0) + 1 if used else min(quiet, 0) - 1)
            if abs(held[place][3]) >= LOOKS_OF_A_DAY:
                del held[place]
                left |= set() if used else {key_of(place, began)}
    put_together(held, around, now)

    problems: dict[str, list[str]] = {}
    for place, (_, _, began, _) in held.items():
        problems.setdefault(key_of(place, began), []).append(place)
    for key, places in problems.items():
        if any(place in wrong or active(place) for place in places):
            found.bad.append(described(key, sorted(places, key=natural), held))
    for key, (_, servers) in around.known.items():
        if not (mine := OF_A_LINE.fullmatch(key)) or key in problems or key in found.gone or gear.is_gear(next(iter(servers), "")):
            continue
        if mine[1] in held:
            found.gone.add(key)  # It is one of several now.
        elif key in left or active(mine[1]) is False:
            found.gone.add(key)
        elif active(mine[1]) or mine[1].startswith(SEVERAL) and servers and seen.sizes.keys() >= set(servers) & (around.there or set(servers)):
            found.good.add(key)


def put_together(held: dict[str, tuple[float, ...]], around: Around, now: float) -> None:
    """What began on several servers at about the same time is one problem. What people heard of one server stays with that server."""
    for infiniband in (True, False):
        mine = {place: row for place, row in held.items() if devices.is_infiniband(place) == infiniband}
        rest = [place for place, row in mine.items() if not row[2] and not around.is_open(key_of(place, 0))]
        began = max((row[2] for row in mine.values() if row[2] and 0 <= now - row[2] < JOINS), default=0.0)
        if rest and (began or len({server_in(place) for place in rest}) >= MANY):
            for place in rest:
                what, count, _, quiet = held[place]
                held[place] = (what, count, began or float(int(now)), quiet)


def described(key: str, places: list[str], held: Mapping[str, tuple[float, ...]]) -> Problem:
    """The words of a problem. A detail has its parts between dots, and each of them is put into English by itself."""
    kind = "InfiniBand" if devices.is_infiniband(places[0]) else "네트워크"
    worst = Counter(held[place][0] for place in places).most_common(1)[0][0]
    count = max(held[place][1] for place in places if held[place][0] == worst)
    many = f"많을 때는 한 시간에 {count:.0f}번 끊겼다가 붙었습니다." if worst == MOVING else f"많을 때는 15분에 {count:,.0f}개가 오가는 중에 깨졌습니다. 다시 보내므로 멈추지는 않지만 느려집니다."
    place = key.partition(":")[2]
    if place.startswith(SEVERAL):
        servers = list(dict.fromkeys(map(server_in, places)))
        title = f"서버 {len(servers)}대의 {kind} 연결이 자꾸 끊겼다가 붙음" if worst == MOVING else f"서버 {len(servers)}대의 {kind} 연결에 전송 오류가 늘고 있음"
        detail = f"{many} 하루 동안 조용하면 이 알림이 끝납니다. 여러 서버에서 함께 생겼으니 케이블보다 스위치부터 확인하세요."
        return Problem("link.down", place, title, f"{listed(servers)} · {detail}", servers=tuple(servers))
    server, _, port = places[0].rpartition(":")
    name = devices.port_name(port)
    title = f"{server} {kind} 연결이 자꾸 끊겼다가 붙음 ({name})" if worst == MOVING else f"{server} {kind} 연결에 전송 오류가 늘고 있음 ({name})"
    detail = f"{many} 하루 동안 조용하면 이 알림이 끝납니다. 케이블을 양쪽에서 다시 꽂아 보고, 그대로면 케이블이나 꽂는 부품(광모듈)을 바꾸세요."
    return Problem("link.down", place, title, detail, server=server)
