"""Work that has to be done again and again: a backup, a copy, a clean-up. Each says so when it is done, by opening an address that only it knows.

When nothing comes in time, it did not run, or it hangs. That is a trouble that nobody would notice until the backup is needed.
D-aquila keeps no address: only its fingerprint is in the settings, so nobody can read one there.
"""

from __future__ import annotations

import hashlib
import json
import logging
import secrets
import threading
from collections.abc import Callable, Iterable
from datetime import datetime, timedelta, tzinfo
from pathlib import Path
from typing import Any

from backend.alerts import Findings, Problem


log = logging.getLogger("uvicorn.error")

Row = dict[str, Any]

LATE, FAILED = "task.late", "task.failed"
KINDS = (LATE, FAILED)
PATH = "/api/beat/"
MOST = 50
HOUR = 3600
# A program that calls again and again within so many seconds says nothing new.
SAME = 5.0
MOST_COUNTED = 1000


def fingerprint(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8", "replace")).hexdigest()


def new_key() -> str:
    return secrets.token_urlsafe(24)


class Tasks:
    """When each task was heard for the last time. A task on the list: {"id", "name", "every" (hours), "late" (minutes), "urgent", "key" (a fingerprint)}."""

    def __init__(self, asked: Callable[[], list[Row]], path: Path, save: Callable[[Path, str], bool], zone: Callable[[], tzinfo | None] = lambda: None) -> None:
        self.asked, self.path, self.save, self.zone = asked, path, save, zone
        self._lock = threading.Lock()
        self.news: dict[str, list[int]] = {}  # What came since the ledger looked: how often, and how often it had failed.
        self.known: dict[str, Row] = {}
        self.begun = False
        self._wrote: dict[str, float] = {}  # When a signal of each task went to the disk.
        self._left = False  # Something came after that, and still has to go there.
        try:
            saved = json.loads(path.read_text(encoding="utf-8"))
            self.known = {name: row for name, row in saved.items() if isinstance(row, dict) and isinstance(row.get("last"), (int, float)) and row["last"] >= 0}
        except (OSError, ValueError, AttributeError):
            pass

    def _keep(self) -> None:
        here = {row["id"] for row in self.asked()}
        self.known = {name: row for name, row in self.known.items() if name in here}
        self.save(self.path, json.dumps(self.known))
        self._left = False

    def settle(self) -> None:
        """D-aquila goes off now."""
        with self._lock:
            if self._left:
                self._keep()

    def _after(self, moment: float, hours: int) -> float:
        """So many hours later, also by the clock on the wall. In the night when summer time ends, what runs at a fixed hour needs one hour more."""
        later = moment + hours * HOUR
        if hours == 1:
            return later
        wall = datetime.fromtimestamp(moment, self.zone()) + timedelta(hours=hours)
        return max(later, wall.replace(fold=1).timestamp())

    def _due(self, row: Row, known: Row, now: float) -> float:
        """Until when the next signal has to be here."""
        return self._after(max(min(known["last"], now), min(known.get("from") or 0, now)), row["every"]) + row["late"] * 60  # Somebody may have put the clock right.

    def came(self, key: str, code: str, now: float) -> bool:
        """A task says that it is done. code: the number with which it ended, 0 when all went well. False: nobody here has such a key."""
        mark = fingerprint(key)
        row = next((row for row in self.asked() if row["key"] == mark), None)
        if not row:
            return False
        number = int(code) if code.isascii() and code.isdigit() and len(code) < 6 else None
        with self._lock:
            before = self.known.get(row["id"]) or {}
            if before.get("code") == number and 0 <= now - before.get("last", -SAME) < SAME:
                return True
            since = None if number == 0 else before.get("failed") or now
            self.known[row["id"]] = {"last": now, "code": number, "failed": since}
            count = self.news.setdefault(row["id"], [0, 0])
            if count[0] < MOST_COUNTED:
                count[0] += 1
                count[1] += number != 0
            # Whoever got hold of a key can call without end, each time with another number. The disk is spared then: it gets the last one a little later.
            if 0 <= now - self._wrote.get(row["id"], -SAME) < SAME:
                self._left = True
            else:
                self._wrote[row["id"]] = now
                self._keep()
        return True

    def forget(self) -> None:
        """Somebody took a task off the list."""
        with self._lock:
            self._keep()

    def changed(self, old: Row, new: Row, now: float) -> None:
        """Somebody wants to hear from it more or less often. Nobody knew of that rule until now, so its time begins now. What is late by both stays late: only a signal ends that."""
        with self._lock:
            known = self.known.get(old["id"])
            if known and (old["every"], old["late"]) != (new["every"], new["late"]) and now <= max(self._due(old, known, now), self._due(new, known, now)):
                known["from"] = now
                self._keep()

    def counted(self) -> dict[str, list[int]]:
        with self._lock:
            news, self.news = self.news, {}
        return news

    def was_away(self, begin: float, end: float) -> None:
        """D-aquila was off from `begin` to `end`. A task that was to come in that time may have come, and nobody was there. Then only the next one counts.
        One that was too late already stays so: nobody has seen that it is well again."""
        with self._lock:
            if self.begun:
                return
            self.begun, changed = True, False
            for row in self.asked():
                known = self.known.get(row["id"])
                if not known or begin > self._due(row, known, end):
                    continue
                every, late, last = row["every"] * HOUR, row["late"] * 60, max(known["last"], known.get("from") or 0)
                soon = end + min(late, every / 2)
                times = int((soon - last) // every)
                turns = [turn for count in (times - 1, times) if count > 0 and (turn := self._after(last, count * row["every"])) <= soon]
                if turns and begin <= turns[-1] + late:  # The last one that was to come by now.
                    known["from"], changed = turns[-1], True
            if changed:
                self._keep()

    def rows(self, now: float) -> list[Row]:
        """state: "ok", "late", "failed", or "new" for one that was never heard. That one is still to be set up, and no trouble."""
        if self._left:  # The watcher asks for the rows twice a minute.
            with self._lock:
                if not 0 <= now - max(self._wrote.values()) < SAME:
                    self._keep()
        found = []
        for row in self.asked():
            known = self.known.get(row["id"]) or {}
            last, until = (min(known["last"], now), self._due(row, known, now)) if known else (None, None)
            state = "new" if until is None else "late" if now > until else "failed" if known.get("failed") else "ok"
            found.append({**{key: value for key, value in row.items() if key != "key"}, "state": state, "last": last, "until": until, "code": known.get("code"), "failed": known.get("failed")})
        return found


def judge(rows: Iterable[Row], known: Iterable[str], when: Callable[[float], str]) -> Findings:
    found, here = Findings(), set()
    for row in rows:
        here.add(row["id"])
        mine, other = (row["id"], f"{row['id']} weak") if row["urgent"] else (f"{row['id']} weak", row["id"])
        found.gone |= {f"{kind}:{other}" for kind in KINDS}
        if row["state"] == "new":
            continue
        if row["state"] == "late":
            found.bad.append(Problem(LATE, mine, f"{row['name']} 정기 작업 소식 없음", f"{when(row['until'])}까지 와야 할 신호가 오지 않았습니다. 마지막 신호는 {when(row['last'])}에 왔습니다.", row["until"]))
        else:
            found.good.add(f"{LATE}:{mine}")
        if row["failed"]:
            last = when(row["last"])
            detail = f"{last}에 실패했다는 신호가 왔습니다." if row["code"] is None else f"{last}에 실패했다는 신호가 왔습니다. 종료 코드는 {row['code']}입니다."
            found.bad.append(Problem(FAILED, mine, f"{row['name']} 정기 작업 실패", detail, row["failed"]))
        else:
            found.good.add(f"{FAILED}:{mine}")
    found.gone |= {key for key in known if key.partition(":")[2].removesuffix(" weak") not in here}
    return found
