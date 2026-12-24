"""Watches the cluster in the background and tells people when something breaks and when it works again.

One problem gives one message when it starts and one when it ends. Problems that start together
share a message, and one that is gone again after a moment is never sent.
While this server is off nobody is told anything, so that is told when it is back. See also Pulse.
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from backend import language, messages


log = logging.getLogger("uvicorn.error")

INTERVAL = 30
# A problem must last this long before it is told, and be gone this long before its end is told.
START_AFTER = 120
# Slurm needs up to five minutes to call a node down. Its exporters stop at once, and would get a message of their own.
START_AFTER_KIND = {"target.down": 330, "cluster.problem": 0}  # The other D-aquila waited already.
END_AFTER = 120
# A problem that comes back within an hour is unsteady. Its end is told only after a longer quiet time.
UNSTEADY_WITHIN = 3600
END_AFTER_UNSTEADY = 1800
# How long the first problem waits for others that have just begun, to share one message.
SHARE_WAIT = 60
# After this time without any answer about it, a problem is dropped. The node was probably removed.
FORGET_AFTER = 86400
# The page with the logs shows what is over for this long, and so many at most.
REMEMBER = 7 * 86400
MOST_REMEMBERED = 200
RETRY_AFTER = (60, 120, 300, 900, 1800)
# An update of D-aquila is over after a few minutes. When nobody watched for longer than this, people have to know.
AWAY = 600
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

PROBLEMS = {
    "node.down": "노드 꺼짐",
    "node.drain": "노드 점검 상태",
    "slurm.down": "Slurm 응답 없음",
    "gpu.hot": f"GPU {HOT}°C 이상",
    "disk.full": f"저장 공간 {FULL}% 이상",
    "disk.failed": "디스크 고장과 이상 징후",
    "part.failed": "서버 부품 고장과 이상 징후",
    "storage.down": "저장소 서버 응답 없음",
    "target.down": "수집 프로그램 중단",
    # These two are only offered where other clusters send their news, see alert_events in d_aquila.py.
    "cluster.silent": "다른 클러스터의 소식 끊김",
    "cluster.problem": "다른 클러스터의 장애",
    "aquila.off": "D-aquila 서버가 꺼졌다 켜짐",
    # Nothing is broken here, so this never becomes a problem in the book. See Warranties.
    "warranty.ends": "장비 보증이 곧 끝남",
}
# Something does not work right now, and somebody has to know at night as well. A disk that may fail one day can wait, see is_urgent.
URGENT = {"node.down", "slurm.down", "storage.down", "disk.failed", "part.failed", "aquila.off", "cluster.silent"}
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

    @property
    def key(self) -> str:
        return f"{self.kind}:{self.place}"


@dataclass
class Findings:
    """What one look at the cluster showed. Whatever is in none of these is not known right now."""

    bad: list[Problem] = field(default_factory=list)
    good: set[str] = field(default_factory=set)
    gone: set[str] = field(default_factory=set)  # Over, because the server or the storage was taken out.

    def add(self, other: Findings) -> None:
        self.bad += other.bad
        self.good |= other.good
        self.gone |= other.gone


# ---------------------------------------------------------------------------
# What counts as a problem
# ---------------------------------------------------------------------------


def node_condition(state: str) -> str:
    """Sort a Slurm node state the same way as the screens do."""
    # A node that Slurm switched off to save power is resting, not broken.
    state = re.sub(r"power(ed|ing)?_down", "", state.lower())
    if "down" in state or "not_responding" in state or state.endswith("*"):
        return "down"
    if "drain" in state or "fail" in state:
        return "warn"
    return "busy" if state.startswith(("alloc", "mix", "comp")) else "idle"


def judge_nodes(rows: Iterable[dict[str, Any]]) -> Findings:
    found = Findings()
    for row in rows:
        name, state = row["name"], str(row["state"])
        down, drain = f"node.down:{name}", f"node.drain:{name}"
        if "MAINT" in state.upper() or "REBOOT_ISSUED" in state.upper():
            continue  # Planned work. What was wrong before stays as it was.
        condition = node_condition(state)
        reason = str(row.get("reason") or "").replace("_", " ")
        detail = f"Slurm 상태 {state}, 사유: {reason}" if reason and reason != "(null)" else f"Slurm 상태 {state}"
        if condition == "down" and row.get("on"):
            found.bad.append(Problem("node.down", name, f"{name} Slurm에서만 꺼짐", f"서버는 켜져 있습니다. {detail}"))
        elif condition == "down":
            found.bad.append(Problem("node.down", name, f"{name} 꺼짐", detail))
        elif condition == "warn":
            found.bad.append(Problem("node.drain", name, f"{name} 점검 상태", detail))
            found.good.add(down)
        else:
            found.good |= {down, drain}
    return found


def host_of(instance: str) -> str:
    return re.sub(r":\d+$", "", str(instance)).strip("[]")


def judge_targets(targets: Iterable[dict[str, Any]], names: dict[str, str], silent: set[str]) -> Findings:
    """Look at the exporters. `silent` holds nodes that are down or in maintenance: theirs are expected to stop.

    One that never answered was not started yet. People find that on the screens, and are not woken up for it.
    """
    found = Findings()
    hosts: dict[str, list[dict[str, Any]]] = {}
    for target in targets:
        hosts.setdefault(host_of(target.get("instance") or ""), []).append(target)
    for host, items in hosts.items():
        name = names.get(host) or host
        stopped = [item for item in items if item.get("health") == "down" and item.get("answered", True)]
        if not stopped:
            if all(item.get("health") in {"up", "down"} for item in items):
                found.good.add(f"target.down:{host}")
            continue
        if {name.split(".")[0], host} & silent:
            continue
        jobs = ", ".join(sorted({str(item.get("job") or "exporter") for item in stopped}))
        why = re.sub(r"^.*(?:dial tcp|lookup) ", "", str(stopped[0].get("lastError") or ""))[:160]
        detail = f"{jobs} 응답 없음 ({why})" if why else f"{jobs} 응답 없음"
        found.bad.append(Problem("target.down", host, f"{name} 수집 중단", detail))
    return found


def judge_heat(readings: dict[str, float]) -> Findings:
    found = Findings()
    for name, celsius in readings.items():
        if celsius >= HOT:
            found.bad.append(Problem("gpu.hot", name, f"{name} GPU {celsius:.0f}°C", f"{HOT}°C를 넘었습니다. 냉각과 팬을 확인하세요."))
        elif celsius < COOL:
            found.good.add(f"gpu.hot:{name}")
    return found


def size_text(size: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024:
            return f"{size:.0f} {unit}"
        size /= 1024
    return f"{size:.1f} TB"


def judge_disks(disks: Iterable[dict[str, Any]]) -> Findings:
    """Look at how full the disks are. Whoever could read them has no silent one among them."""
    found = judge_space(disks)
    found.good.add(DISKS_SILENT.key)
    return found


def judge_space(disks: Iterable[dict[str, Any]]) -> Findings:
    found = Findings()
    for disk in disks:
        place, used = disk["mountpoint"], float(disk["usage_percent"])
        if used >= FULL:
            found.bad.append(Problem("disk.full", place, f"{place} 저장 공간 {used:.0f}% 사용", f"{size_text(disk['free_bytes'])} 남았습니다."))
        elif used < ROOMY:
            found.good.add(f"disk.full:{place}")
    return found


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
            detail = f"{listed(lost)}에 연결되지 않습니다. 여기에 있는 파일을 쓰는 작업은 멈춥니다." if lost else "Lustre 관리 서버(MGS)에 연결되지 않습니다."
            found.bad.append(Problem("storage.down", name, f"{name} 저장소 서버 응답 없음", detail))
        elif state in {"ok", "off", "spare", "rest"}:
            found.good.add(f"storage.down:{name}")
    return found


def judge_file_systems(filesystems: Iterable[dict[str, Any]]) -> Findings:
    """Look at how full Lustre is: as a whole, each of its data disks, and the number of files it can hold."""
    found = Findings()
    for item in filesystems:
        place = item["folder"] or item["name"]
        if not item["connected"] or not item.get("total_bytes"):
            continue
        found.add(judge_space([{"mountpoint": place, **item}]))
        disks = {disk["name"]: disk["usage_percent"] for disk in item["disks"] if disk["name"].startswith("OST") and "usage_percent" in disk}
        full = sorted((name for name in disks if disks[name] >= FULL), key=lambda name: -disks[name])
        if full and item["usage_percent"] < FULL:
            most_full = listed([f"{name} {disks[name]:.0f}%" for name in full])
            found.bad.append(Problem("disk.full", f"{place} OST", f"{place} 일부 디스크(OST) {disks[full[0]]:.0f}% 사용", f"{most_full}. 다른 디스크는 비어 있어도 여기에 있는 파일은 늘어나지 못합니다."))
        elif max(disks.values(), default=0) < ROOMY or item["usage_percent"] >= FULL:
            found.good.add(f"disk.full:{place} OST")
        files = item.get("files_percent", 0)
        if files >= FULL:
            found.bad.append(Problem("disk.full", f"{place} files", f"{place} 파일 수 {files:.0f}% 사용", "만들 수 있는 파일 수가 얼마 남지 않았습니다."))
        elif files < ROOMY:
            found.good.add(f"disk.full:{place} files")
    return found


def judge_bays(boxes: Iterable[dict[str, Any]]) -> Findings:
    """Look at every disk. One that gets worse is told once more: a sign of trouble is not yet the end."""
    found = Findings()
    for box in boxes:
        for bay in box["slots"]:
            place, state = f"{box['id']}:{bay['slot']}", bay["state"]
            weak = f"{place} weak"
            if state in {"failed", "warn"}:
                what = [bay["why"], bay["model"], f"일련번호 {bay['serial']}" if bay["serial"] else "", bay["group"]]
                if bay.get("called"):  # Nobody knows the number of its bay.
                    title = f"{box['name']}의 {bay['called']} 디스크 고장" if state == "failed" else f"{box['name']}의 {bay['called']} 디스크 이상 징후"
                else:
                    title = f"{box['name']} {bay['slot']}번 디스크 고장" if state == "failed" else f"{box['name']} {bay['slot']}번 디스크 이상 징후"
                found.bad.append(Problem("disk.failed", place if state == "failed" else weak, title, " · ".join(filter(None, what)) or "디스크를 확인하세요."))
            if state not in {"failed", "unknown"}:
                found.good.add(f"disk.failed:{place}")
                if state != "warn":
                    found.good.add(f"disk.failed:{weak}")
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
            why = "연결된 클러스터가 한꺼번에 조용해졌습니다. 이 서버의 네트워크부터 확인하세요." if len(silent) == len(heard) > 1 else "그 서버의 D-aquila가 꺼졌거나, 두 서버 사이의 네트워크가 끊겼을 수 있습니다."
            found.bad.append(Problem("cluster.silent", place, f"{row['name']} 소식 끊김", f"{when(row['heard'])}부터 소식이 없습니다. {why}"))
            told = {key: problem for key, problem in told.items() if known.get(f"cluster.problem:{key}")}
        else:
            found.good.add(f"cluster.silent:{place}")
            if row["problems_all"] <= len(row["problems"]):  # Otherwise one that is missing may only have found no room.
                found.good |= {key for key in known if key.startswith(f"cluster.problem:{place}:")} - {f"cluster.problem:{key}" for key in told}
        found.bad += [Problem("cluster.problem", key, f"{row['name']} · {problem['title']}", problem.get("detail") or "", problem.get("since")) for key, problem in told.items()]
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
                    found.bad.append(Problem("part.failed", place if level == "bad" else weak, title, " · ".join(filter(None, what))))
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
    return key == DISKS_SILENT.key or (kind in URGENT and not place.endswith(" weak"))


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
            json.dump(data, stream, ensure_ascii=False)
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

    def __init__(self) -> None:
        self._waits: dict[str, tuple[int, float]] = {}
        self.last: dict[str, dict[str, Any]] = {}

    def record(self, name: str, now: float, error: str = "") -> None:
        self.last[name] = {"time": now, "ok": not error, "detail": error}

    def ready(self, name: str, now: float) -> bool:
        return now >= self._waits.get(name, (0, 0.0))[1]

    def note(self, name: str, now: float, error: str = "") -> None:
        self.record(name, now, error)
        if not error:
            self._waits.pop(name, None)
            return
        count = self._waits.get(name, (0, 0.0))[0]
        self._waits[name] = (count + 1, now + RETRY_AFTER[min(count, len(RETRY_AFTER) - 1)])
        if not count:
            log.warning("Could not send a message (%s): %s", name, error)

    def start_over(self, changed: list[str]) -> None:
        """New settings are tried at once, and what went wrong with the old ones says nothing about them."""
        self._waits.clear()
        for name in changed:
            self.last.pop(name, None)


# ---------------------------------------------------------------------------
# Problems of the cluster
# ---------------------------------------------------------------------------


class ProblemBook:
    """Remembers every problem from its first sign until people were told that it is over."""

    def __init__(self, path: Path) -> None:
        self.path = path
        data = _load(path)
        # Signs from before a restart are too old to count on. Real problems show again.
        self.items: dict[str, dict[str, Any]] = {key: item for key, item in (data.get("problems") or {}).items() if item.get("opened")}
        self.seen: set[str] = set(data.get("seen") or [])
        self.past: list[dict[str, Any]] = data.get("past") or []  # What is over, the newest at the end. Nobody is told about these any more.
        self._ended: dict[str, float] = {}
        self._saved = ""

    def save(self) -> None:
        data = {"problems": self.items, "seen": sorted(self.seen), "past": self.past}
        text = json.dumps(data)
        if text != self._saved and _save(self.path, data):
            self._saved = text

    def update(self, found: Findings, now: float) -> None:
        for problem in found.bad:
            item = self.items.setdefault(problem.key, {"kind": problem.kind, "since": problem.since or now, "opened": None, "told": []})
            if item.get("closed"):  # Its end was not told yet, and now it goes on.
                self.past = [row for row in self.past if (row["kind"], row["place"], row["since"]) != (problem.kind, problem.place, item["since"])]
            item.update(title=problem.title, detail=problem.detail, seen=now, ended=None, closed=None)
            if not item["opened"] and now - item["since"] >= START_AFTER_KIND.get(problem.kind, START_AFTER):
                item["opened"] = now
                item["unsteady"] = now - self._ended.get(problem.key, 0) < UNSTEADY_WITHIN
        bad = {problem.key for problem in found.bad}
        for key, item in list(self.items.items()):
            if key in bad:
                continue
            if key not in found.good | found.gone:
                if now - item["seen"] > FORGET_AFTER:
                    del self.items[key]
            elif not item["opened"]:
                del self.items[key]
            else:
                item["seen"] = now
                item["ended"] = item.get("ended") or now
                # What was taken out does not come and go any more.
                if not item.get("closed") and now - item["ended"] >= (END_AFTER_UNSTEADY if item.get("unsteady") and key not in found.gone else END_AFTER):
                    item["closed"] = now
                    self._ended[key] = now
                    self.past = [*self.past, self._row(key, item, item["ended"])]
        self.past = [row for row in self.past if now - row["ended"] < REMEMBER][-MOST_REMEMBERED:]

    @staticmethod
    def _row(key: str, item: dict[str, Any], ended: float | None = None) -> dict[str, Any]:
        return {"kind": item["kind"], "place": key.split(":", 1)[1], "title": item["title"], "detail": item["detail"], "since": item["since"], "ended": ended}

    def history(self) -> list[dict[str, Any]]:
        """Every problem of the last days, those that go on as well. What goes on has not ended."""
        return [*self.past, *(self._row(key, item) for key, item in list(self.items.items()) if item["opened"] and not item.get("closed"))]

    def of_others(self, kinds: set[str], there: set[str]) -> set[str]:
        """The problems of these kinds whose server is not among those that are there. It left, so nobody has to look after it."""
        return {key for key in list(self.items) if key.split(":", 1)[0] in kinds and key.split(":", 1)[1] not in there}

    def news(self, channel: str, kinds: Iterable[str], now: float, urgent: bool = False) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """Return the problems whose start, and those whose end, should be told through this channel now. urgent: nothing else is wanted there."""
        items = self.items.values()
        wanted = [item for key, item in self.items.items() if item["kind"] in kinds and (not urgent or is_urgent(key))]
        started = [item for item in wanted if item["opened"] and not item.get("closed") and channel not in item["told"]]
        if started and any(not item["opened"] for item in items) and now - min(item["opened"] for item in started) < SHARE_WAIT:
            started = []
        ended = [item for item in items if item.get("closed") and channel in item["told"]]
        if ended and any(item.get("ended") and not item.get("closed") for item in items) and now - min(item["closed"] for item in ended) < SHARE_WAIT:
            ended = []
        return started, ended

    def clean(self, channels: Iterable[str]) -> None:
        """Drop problems that are over once nobody is left to be told."""
        in_use = set(channels)
        for key, item in list(self.items.items()):
            if item.get("closed") and not in_use & set(item["told"]):
                del self.items[key]

    def known(self, kinds: set[str]) -> dict[str, bool]:
        """The remembered problems of these kinds, and whether they are open."""
        return {key: bool(item["opened"] and not item.get("closed")) for key, item in list(self.items.items()) if item["kind"] in kinds}

    def open_problems(self) -> list[dict[str, Any]]:
        rows = [item for item in self.items.values() if item["opened"] and not item.get("closed")]
        return [{"kind": item["kind"], "title": item["title"], "detail": item["detail"], "since": item["since"]} for item in sorted(rows, key=lambda item: item["since"])]


def _several(items: list[dict[str, Any]]) -> str:
    title = items[0]["title"]
    return f"{title} 외 {len(items) - 1}건" if len(items) > 1 else title


class Writer:
    """Puts the messages into words, in the language of whoever gets them."""

    def __init__(self, place: str, zone: ZoneInfo | None = None) -> None:
        self.place = place
        self.zone = zone
        self.language = "ko"

    def say(self, text: str) -> str:
        return language.say(text, self.language)

    def when(self, seconds: float) -> str:
        return datetime.fromtimestamp(seconds, self.zone).strftime("%Y-%m-%d %H:%M")

    # short: for a phone, where the list is cut and nobody needs to be told how this works.
    def started(self, items: list[dict[str, Any]], others: int, short: bool = False) -> tuple[str, str]:
        say = self.say
        lines = [say(f"{self.place}에서 장애 {len(items)}건이 시작됐습니다."), ""]
        shown = items[:MOST_ON_A_PHONE] if short else items
        for item in shown:
            lines += [f"- {say(item['title'])}", f"  {say(item['detail'])}", f"  {say('시작')}: {self.when(item['since'])}", ""]
        lines += self._more(len(items) - len(shown))
        if others:
            lines += [say(f"전에 알려 드린 장애 {others}건도 아직 이어지고 있습니다."), ""]
        if not short:
            lines += [say("해결되면 한 번 더 알려 드립니다."), self.footer()]
        return f"{say('장애')}: {say(_several(items))}", "\n".join(lines)

    def ended(self, items: list[dict[str, Any]], others: int, short: bool = False) -> tuple[str, str]:
        say = self.say
        lines = [say(f"{self.place}에서 장애 {len(items)}건이 해결됐습니다."), ""]
        shown = items[:MOST_ON_A_PHONE] if short else items
        for item in shown:
            lasted = span_text(item["ended"] - item["since"])
            lines += [f"- {say(item['title'])}", "  " + say(f"{self.when(item['since'])}부터 {self.when(item['ended'])}까지, {lasted}"), ""]
        lines += self._more(len(items) - len(shown))
        lines += [say(f"아직 남은 장애가 {others}건 있습니다." if others else "지금 남은 장애는 없습니다."), *([] if short else [self.footer()])]
        return f"{say('해결')}: {say(_several(items))}", "\n".join(lines)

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
                say("연장했으면 관리/설정의 장비 보증에 새 날짜를 적으세요. 보증이 끝나기 90일, 30일, 7일 전과 끝나는 날에 한 번씩 알려 드립니다."), self.footer(),
            ]
        return f"{say('장비 보증')} {about}: {title}", "\n".join(lines)

    def footer(self) -> str:
        return "\n" + self.say(f"{self.place}의 D-aquila가 보냈습니다. 받을 내용은 관리/설정의 장애 알림에서 바꿉니다.")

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
        lines += [say(f"{self.place}의 D-aquila에서 작업을 제출할 때 실패 알림을 켜서 보내 드렸습니다.")]
        first = items[0]
        status = first["news"][0]["status"] if first["news"] else ""
        what = "작업 결과 확인 필요" if first.get("lost") else "작업 실패" if status == "failed" else FAILURES[status]
        subject = say(f"작업 {len(items)}개 실패: {first['name']} 외") if len(items) > 1 else f"{say(what)}: {first['name']} ({first['id']})"
        return subject, "\n".join(lines)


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

    def clean(self, now: float) -> None:
        with self._lock:
            for key, item in list(self.items.items()):
                waiting = item.get("lost") or set(item["failed"]) - set(item["told"])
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
        self._thread: threading.Thread | None = None
        self._result: Findings | None = None

    def _work(self) -> None:
        try:
            self._result = self.check()
        except Exception:  # noqa: BLE001 - one failed look must not stop the watching.
            log.exception("Could not check the cluster for problems")
            self._result = Findings()

    def take(self, wait: float) -> Findings:
        if self._thread is None:
            self._result = None
            self._thread = threading.Thread(target=self._work, name="alert-check", daemon=True)
            self._thread.start()
        self._thread.join(wait)
        if self._thread.is_alive():
            return Findings(bad=[self.stuck] if self.stuck else [])
        self._thread = None
        return self._result or Findings()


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

    def here(self, now: float) -> dict[str, Any] | None:
        """Leave a sign. The first time after a start it returns what has to be told, if anything."""
        last, self.last = self.last, 0.0
        try:
            self.path.touch()
            os.utime(self.path, (now, now))
        except OSError:
            pass
        server = started_at() > last
        if not last or now - last < (0 if server else AWAY):
            return None
        self.item = {
            "kind": "aquila.off", "since": last, "ended": now, "told": [],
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


class Watcher:
    def __init__(self, folder: Path, looks: list[Look], settings: Callable[[], dict[str, Any]], writer: Callable[[], Writer]) -> None:
        self.problems = ProblemBook(folder / "alerts.json")
        self.absence = Absence(folder / "last-seen")
        self.pulse = Pulse()
        self.jobs = JobBook(folder / "job-alerts.json")
        self.looks = looks
        self.settings = settings
        self.writer = writer
        self.retry = Retry()
        self.job_queue: Callable[[], list[dict[str, Any]]] | None = None
        self.job_history: Callable[[str], list[dict[str, Any]] | None] = lambda _job: None
        self.job_exit: Callable[[str], str] = lambda _job: ""
        self.warranties: Warranties | None = None

    def step(self, now: float | None = None, wait: float = 20) -> None:
        now = time.time() if now is None else now
        found = Findings()
        for look in self.looks:
            found.add(look.take(wait))
        self.problems.update(found, now)
        away = self.absence.here(now)
        if away:
            self.problems.past = [*self.problems.past, {"place": "", **{key: away[key] for key in ("kind", "title", "detail", "since", "ended")}}]
        self.tell_absence(now)
        self.tell_problems(now)
        self.problems.save()
        self.tell_warranties(now)
        self.pulse.step(str(self.settings().get("alive_url") or "").strip(), now)
        if self.jobs.items and self.job_queue:
            try:
                self.jobs.update(self.job_queue, self.job_history, now)
            except Exception as exc:  # noqa: BLE001 - Slurm may be away for a while.
                log.debug("Could not look at the watched jobs: %s", exc)
            self.tell_jobs(now)
            self.jobs.clean(now)
            self.jobs.save()

    def tell_absence(self, now: float) -> None:
        item, settings = self.absence.item, self.settings()
        if not item:
            return
        writer = self.writer()
        writer.language = settings.get("language") or "ko"
        channels = messages.channels_in_use(settings) if item["kind"] in (settings.get("enabled_events") or []) else []
        for channel in channels:
            if channel in item["told"] or not self.retry.ready(channel, now):
                continue
            subject, text = writer.was_away(item, channel in messages.MESSENGERS)
            if self._send(channel, now, lambda: messages.send(channel, settings, subject, text, "alert.away", {"problems": self._payload([item], writer)})):
                item["told"].append(channel)
        # The way out may come back later than this server. After a day it is no news any more.
        if set(channels) <= set(item["told"]) or now - item["ended"] > FORGET_AFTER:
            self.absence.item = None

    def tell_problems(self, now: float) -> None:
        settings, writer = self.settings(), self.writer()
        writer.language = settings.get("language") or "ko"
        channels = messages.channels_in_use(settings)
        for channel in channels:
            short = channel in messages.MESSENGERS
            started, ended = self.problems.news(channel, settings.get("enabled_events") or [], now, channel in (settings.get("urgent_only") or []))
            if not (started or ended) or not self.retry.ready(channel, now):
                continue
            going_on = sum(1 for item in self.problems.items.values() if item["opened"] and not item.get("closed") and channel in item["told"])
            if started:
                subject, text = writer.started(started, going_on, short)
                if self._send(channel, now, lambda: messages.send(channel, settings, subject, text, "alert.started", {"problems": self._payload(started, writer)})):
                    for item in started:
                        item["told"].append(channel)
            if ended and self.retry.ready(channel, now):
                subject, text = writer.ended(ended, going_on + len(started), short)
                if self._send(channel, now, lambda: messages.send(channel, settings, subject, text, "alert.ended", {"problems": self._payload(ended, writer)})):
                    for item in ended:
                        item["told"].remove(channel)
        self.problems.clean(channels)

    def tell_warranties(self, now: float) -> None:
        """Nobody has to get up for this, so whoever wants only what is urgent does not hear of it."""
        settings, writer = self.settings(), self.writer()
        if not self.warranties or "warranty.ends" not in (settings.get("enabled_events") or []):
            return
        channels = [name for name in messages.channels_in_use(settings) if name not in (settings.get("urgent_only") or [])]
        local = datetime.fromtimestamp(now, writer.zone)
        # Nothing is ticked off while nobody can be told. Before a message that is late it looks again: somebody may have typed a new date since the morning.
        waiting = [name for name in channels if self.retry.ready(name, now) and (self.warranties.day != str(local.date()) or self.warranties.news(name, now))]
        if not waiting or not WARRANTY_HOURS[0] <= local.hour < WARRANTY_HOURS[1]:
            return
        writer.language = settings.get("language") or "ko"
        try:
            self.warranties.look(now, local.date())
        except Exception as exc:  # noqa: BLE001 - The list of the servers comes from other programs. The next round tries again.
            log.debug("Could not look at the warranties: %s", exc)
            return
        for channel in waiting:
            rows = self.warranties.news(channel, now)
            if not rows:
                continue
            subject, text = writer.warranties(rows, local.date(), channel in messages.MESSENGERS)
            payload = [{**{key: row[key] for key in ("name", "label", "model", "tag", "until")}, "days": (date.fromisoformat(row["until"]) - local.date()).days} for row in rows]
            if self._send(channel, now, lambda: messages.send(channel, settings, subject, text, "alert.warranty", {"warranties": payload})):
                self.warranties.told(channel, rows)

    def _send(self, name: str, now: float, action: Callable[[], None]) -> bool:
        try:
            action()
        except messages.PartlySent as exc:
            self.retry.record(name, now, str(exc))
        except messages.SendError as exc:
            self.retry.note(name, now, str(exc))
            return False
        else:
            self.retry.note(name, now)
        return True

    @staticmethod
    def _payload(items: list[dict[str, Any]], writer: Writer) -> list[dict[str, Any]]:
        return [
            {"kind": item["kind"], "title": writer.say(item["title"]), "detail": writer.say(item["detail"]), "since": item["since"], "ended": item.get("ended")}
            for item in items
        ]

    def tell_jobs(self, now: float) -> None:
        settings = self.settings()
        if not messages.mail_ready(settings):
            return
        for address, items in self.jobs.news().items():
            if not self.retry.ready(address, now):
                continue
            for item in items:
                for task in item["news"][:20]:
                    if task["status"] == "failed" and not task["exit_code"]:
                        task["exit_code"] = self.job_exit(task["id"])
            writer = self.writer()
            writer.language = items[-1].get("language") or "ko"
            subject, text = writer.jobs(items)
            if self._send(address, now, lambda: messages.send_mail(settings, [address], f"[D-aquila] {subject}", text)):
                self.jobs.told(items)
        # Nobody needs to see who gets mail about jobs.
        for address in [name for name in list(self.retry.last) if name not in messages.CHANNELS]:
            self.retry.last.pop(address, None)

    def status(self) -> dict[str, Any]:
        return {"problems": self.problems.open_problems(), "last": dict(self.retry.last), "alive": self.pulse.last, "watched_jobs": len(self.jobs.items)}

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
