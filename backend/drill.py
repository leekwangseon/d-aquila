"""A drill: a failure that somebody made up goes the way of a real one. It is noticed, told, taken and over, so that people know what comes and who does what.

It has a book of its own, and none of the lists, counts and reports knows of it. It uses what a real alarm uses: the ways with the kinds that each one hears
(ways.py), their waiting after an error, and the look at the cluster every half minute. Three things are different. Every message says that it is a drill. It is
told at once, where a server that starts again gets some minutes. And the next person is never called: they come when nobody else does, and that has to stay true.
"""

from __future__ import annotations

import hashlib
import threading
from collections.abc import Iterable
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any

from backend import hears, messages, ways
from backend.alerts import _load, _save, span_text

if TYPE_CHECKING:
    from backend.alerts import Watcher, Writer


# Whoever hears of a server that is off hears of a drill.
KINDS = ("node.down", "server.down")
NOTICED = 60  # Time to put the phone back on the table.
LONGEST = 900  # So long somebody can take it.
GOES_ON = 90  # After somebody took it. The others hear of that first.
TELLS_THE_END = 600  # A way that has just broken gets no longer to tell the end.


class Refused(Exception):
    """The text says why no drill can begin now."""


def receivers(settings: dict[str, Any]) -> list[dict[str, str]]:
    """Who would get a message, for the page. The same list goes back with the start, so that nobody gets one of whom the page said nothing."""
    return [receiver(way) for way in ways.of(settings) if set(KINDS) & set(way.kinds)]


def receiver(way: ways.Way) -> dict[str, str]:
    """mark: changes with the address. The address of a chat of Teams or Slack is a key to it, and is not shown."""
    mails, chats = messages.recipients(way.settings), way.settings.get("telegram_chats") or []
    where, address = {"mail": (mails, mails), "telegram": ([chat.get("name") or chat["id"] for chat in chats], [chat["id"] for chat in chats])}.get(way.channel) or ([], [str(way.settings.get(messages.URL_SETTINGS.get(way.channel, "")))])
    return {"id": way.id, "way": way.channel, "name": way.called, "where": ", ".join(where), "mark": hashlib.sha256("\n".join(address).encode()).hexdigest()[:16]}


def _is_row(row: Any) -> bool:
    """Whether it can be gone on with. Somebody may have changed the file."""
    if not isinstance(row, dict) or not all(isinstance(row.get(name), str) for name in ("server", "title", "by")) or not ways.is_time(row.get("begun")):
        return False
    taken = row.get("taken")
    return (
        (row.get("ended") is None or ways.is_time(row["ended"])) and (taken is None or isinstance(taken, dict) and isinstance(taken.get("by"), str) and ways.is_time(taken.get("since")))
        and isinstance(row.get("to"), list) and all(isinstance(one, dict) and all(isinstance(one.get(name), str) for name in ("id", "way", "name", "where", "mark")) for one in row["to"])
        and all(isinstance(row.get(name), list) for name in ("started", "knows", "over"))
    )


class Drill:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.RLock()  # A message that took long says from a thread of its own that it has arrived.
        saved = _load(path)
        self.now: dict[str, Any] | None = saved["now"] if _is_row(saved.get("now")) else None
        self.last: dict[str, Any] | None = saved["last"] if _is_row(saved.get("last")) else None

    def _keep(self, now: dict[str, Any] | None, last: dict[str, Any] | None) -> None:
        if (now, last) != (self.now, self.last):
            self.now, self.last = now, last
            _save(self.path, {"now": now, "last": last})

    def start(self, server: str, title: str, by: str, to: list[dict[str, str]], now: float) -> None:
        with self._lock:
            if self.now:
                raise Refused("훈련이 이미 진행 중입니다.")
            # started, knows, over: on which ways people heard of the start, of who has it and of the end.
            self._keep({"server": server, "title": title, "by": by, "begun": now, "to": to, "started": [], "taken": None, "knows": [], "stopped": False, "ended": None, "over": []}, self.last)

    def take(self, by: str, now: float) -> bool:
        with self._lock:
            row = self.now
            if not row or row["ended"] or not row["started"]:
                return False
            if not row["taken"]:
                self._keep({**row, "taken": {"by": by, "since": now}}, self.last)
            return True

    def stop(self) -> bool:
        with self._lock:
            if not self.now or self.now["ended"]:
                return False
            self._keep({**self.now, "stopped": True}, self.last)
            return True

    def shown(self) -> dict[str, Any] | None:
        """For the screens, without the addresses."""
        row = self.now
        return {**{name: row[name] for name in ("server", "title", "by", "begun", "taken", "ended")}, "told": bool(row["started"]), "stopped": bool(row.get("stopped"))} if row else None

    def before(self) -> dict[str, Any] | None:
        """How the last one went, for the settings."""
        row = self.last
        return {"server": row["server"], "begun": row["begun"], "taken": bool(row["taken"]), "how": how_it_went(row), "missed": [one for one in row["to"] if one["id"] not in row["started"]]} if row else None

    def step(self, watcher: Watcher, now: float) -> None:
        with self._lock:
            row = self.now
            if not row:
                return
            if not row["ended"] and (row.get("stopped") or now - row["begun"] >= LONGEST or row["taken"] and now - row["taken"]["since"] >= GOES_ON):
                row = {**row, "ended": now}
                self._keep(row, self.last)
            if not row["ended"] and now - row["begun"] >= NOTICED and not row.get("due"):  # From now on it says something when a way gets nothing.
                row = {**row, "due": True}
                self._keep(row, self.last)
        settings, writer = watcher.settings(), watcher.writer()
        writer.language = settings.get("language") or "ko"
        # A way that leads somewhere else since the start would reach people of whom the page said nothing. Another name is the same place.
        shown = {(one["id"], one["mark"]) for one in row["to"]}
        there = [way for way in ways.of(settings) if (way.id, receiver(way)["mark"]) in shown]
        for way in there:
            step = self._next(way, row, now)
            if step and watcher.retry.ready(way.id, now):
                subject, text = words(step, row, writer, way.short)
                payload = {"drill": {"step": step, "server": row["server"], "title": writer.say(row["title"]), "since": row["begun"], "ended": row["ended"], "taken": (row["taken"] or {}).get("by", "")}}
                watcher._send(way.id, now, partial(messages.send, way.channel, leads_to(way.settings), subject, text, f"drill.{step}", payload), partial(self._told, step, way.id, row["begun"]), counts=False)
        with self._lock:
            row = self.now
            if row and row["ended"] and (now - row["ended"] >= TELLS_THE_END or not any(self._next(way, row, now) for way in there)):
                self._keep(None, row if row.get("due") else self.last)  # One that was over before anybody could hear of it never was.

    @staticmethod
    def _next(way: ways.Way, row: dict[str, Any], now: float) -> str:
        """What this way has to tell now."""
        if row["ended"]:
            return "ended" if way.id in row["started"] and way.id not in row["over"] else ""
        if way.id not in row["started"]:
            return "started" if now - row["begun"] >= NOTICED else ""
        # As with a real problem: only phones, and not at once.
        return "taken" if row["taken"] and way.short and way.id not in row["knows"] and now - row["taken"]["since"] >= hears.TAKES_ALL else ""

    def _told(self, step: str, way: str, begun: float, _when: float) -> None:
        field = {"started": "started", "taken": "knows", "ended": "over"}[step]
        with self._lock:
            if self.now and self.now["begun"] == begun:
                self._keep({**self.now, field: [*self.now[field], way]}, self.last)
            elif step == "started" and self.last and self.last["begun"] == begun:  # It took longer than the whole drill.
                self._keep(self.now, {**self.last, field: [*self.last[field], way]})

    def set_back(self, now: float, by: float) -> None:
        self._move(lambda value: value - by if value > now else value)

    def go_on(self, after: float, by: float) -> None:
        self._move(lambda value: value + by if value >= after else value)

    def _move(self, right: Any) -> None:
        """right: what a time should have been, after the clock was put right."""
        def moved(row: dict[str, Any] | None) -> dict[str, Any] | None:
            return row and {**row, "begun": right(row["begun"]), "ended": row["ended"] and right(row["ended"]), "taken": row["taken"] and {**row["taken"], "since": right(row["taken"]["since"])}}

        with self._lock:
            self._keep(moved(self.now), moved(self.last))


def leads_to(settings: Any) -> dict[str, Any]:
    """The settings for a message whose button opens the page of the problems, where the drill can be taken."""
    page = str(settings.get("page_url") or "").strip().partition("#")[0]
    return {**settings, "page_url": f"{page}#troubles" if page else ""}


def words(step: str, row: dict[str, Any], writer: Writer, short: bool) -> tuple[str, str]:
    say, title, by = writer.say, row["title"], (row["taken"] or {}).get("by", "")
    if step == "started":
        first = "알림 훈련입니다. 실제 장애가 아닙니다."
        lines = [f"  {say('시작')}: {writer.when(row['begun'])}", "", say(f"'장애' 화면을 열고 '제가 볼게요'를 눌러 보세요. 아무도 누르지 않으면 {LONGEST // 60}분 뒤에 저절로 끝납니다.")]
        subject = "장애"
    elif step == "taken":
        first, lines, subject = f"{by} 님이 훈련을 맡았습니다. 곧 끝납니다.", [], f"{by} 님이 맡음"
    else:
        first, subject = "알림 훈련이 끝났습니다. 더 할 일은 없습니다.", "해결"
        lines = ["  " + say(how_it_went(row))]
    return f"{say('[훈련]')} {say(subject)}: {say(title)}", "\n".join([say(first), "", f"- {say('[훈련]')} {say(title)}", *lines, *([] if short else [writer.footer()])])


def how_it_went(row: dict[str, Any], named: bool = True) -> str:
    """named: with the account of whoever took it. What the inspection says goes into the file for a helper as well, and that one names no account."""
    if row["taken"]:
        after = span_text(row["taken"]["since"] - row["begun"])
        return f"{row['taken']['by']} 님이 {after} 만에 맡았습니다." if named else f"누군가 {after} 만에 맡았습니다."
    return "누군가 훈련을 멈췄습니다." if row.get("stopped") else "아무도 맡지 않았습니다."



def can_begin(server: str, paused: bool, wrong: Iterable[str], to: list[dict[str, str]], shown: list[dict[str, str]]) -> None:
    """Raises Refused. wrong: the servers at which something is really wrong now. shown: who gets a message, as the page said."""
    if not to:
        raise Refused("서버가 꺼졌을 때 알림을 받을 곳이 없습니다. 먼저 받을 곳을 정하고 저장하세요.")
    if to != shown:
        raise Refused("그사이 알림 받을 곳이 바뀌었습니다. 누가 받는지 다시 확인하고 시작하세요.")
    if paused:
        raise Refused("이 서버의 알림을 멈춰 두었습니다. 다른 서버를 고르거나 알림을 다시 켜세요.")
    if server in wrong:
        raise Refused("이 서버에는 지금 실제 장애가 있습니다. 다른 서버를 고르세요.")
