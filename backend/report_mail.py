"""When the reports go out by mail: which kind, how often, at what hour and to whom.

Every kind keeps the same promises. It never goes out twice for the same day, week or month. When the server was off at
that hour, it goes out later, for as long as it is still news. When it does not get out, it is tried again with growing pauses.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date, datetime, timedelta, tzinfo
from typing import Any

from backend import alerts, gear_days, language, ledger, messages
from backend.hardware import BOX
from backend.report import MISSING_WORDS, last_month, listed


log = logging.getLogger("uvicorn.error")

# Every kind with how often it may go out. The shortest work comes first, so that a long report never holds up the inspection of the morning.
KINDS: dict[str, tuple[str, ...]] = {"check": ("day", "week", "month"), "devices": ("month",), "usage": ("week", "month"), "whole": ("week", "month")}
HOUR = 8
LATE_DAY = 12 * 3600  # So long after its hour a mail of each day still goes out. Later the next one is closer.
LATE_WEEK = 2 * 86400
LATEST_DAY = 4  # A mail of each month goes out until the end of this day.
MOST_LOST = 3  # Tries whose end nobody knows, because the program ended in the middle. The mail may have gone out each time.
Plan = dict[str, dict[str, Any]]


# ---------------------------------------------------------------------------
# The settings
# ---------------------------------------------------------------------------


def table(settings: Mapping[str, Any]) -> Plan:
    """What is chosen for every kind, out of settings that may be older than this table or written by hand."""
    saved = settings.get("mails")
    if not isinstance(saved, dict):  # Before there was a table there was one switch.
        saved = {"whole": {"when": "month" if settings.get("monthly") is True else "off"}}
    found = {}
    for kind, choices in KINDS.items():
        row = saved.get(kind) if isinstance(saved.get(kind), dict) else {}
        hour, to = row.get("hour"), row.get("to")
        found[kind] = {
            "when": row.get("when") if row.get("when") in choices else "off",
            "hour": hour if isinstance(hour, int) and not isinstance(hour, bool) and 0 <= hour <= 23 else HOUR,
            "to": [address for address in to if isinstance(address, str)] if isinstance(to, list) else [],
        }
    return found


def wanted(settings: Mapping[str, Any]) -> Plan:
    """The kinds that go out, each with the people who get it. One without a list of its own goes to all."""
    everybody = settings.get("recipients")
    everybody = [address for address in everybody if isinstance(address, str)] if isinstance(everybody, list) else []
    return {kind: {**row, "to": row["to"] or everybody} for kind, row in table(settings).items() if row["when"] != "off" and (row["to"] or everybody)}


# ---------------------------------------------------------------------------
# The calendar
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Turn:
    key: str  # Tells this day, week or month from all others.
    due: float
    until: float  # After this it is no news any more.
    begin: date  # The days that the report is about.
    end: date


def at(day: date, hour: int, zone: tzinfo | None) -> float:
    """By the clock on the wall. An hour that is left out in spring comes right after the gap, and one that comes twice in autumn counts the first time."""
    return datetime(day.year, day.month, day.day, hour, tzinfo=zone).timestamp()


def turn_of(when: str, hour: int, now: float, zone: tzinfo | None) -> Turn:
    """The last time that a mail of this sort should have gone out."""
    today = ledger.day_of(now, zone)
    if when == "month":
        first = today.replace(day=1)
        if now < at(first, hour, zone):
            first = last_month(first)[0]
        begin, end = last_month(first)
        return Turn(f"{begin:%Y-%m}", at(first, hour, zone), at(first.replace(day=LATEST_DAY + 1), 0, zone), begin, end)
    if when == "week":
        monday = today - timedelta(days=today.weekday())
        if now < at(monday, hour, zone):
            monday -= timedelta(days=7)
        due = at(monday, hour, zone)
        return Turn(monday.isoformat(), due, due + LATE_WEEK, monday - timedelta(days=7), monday - timedelta(days=1))
    if now < at(today, hour, zone):
        today -= timedelta(days=1)
    due = at(today, hour, zone)
    return Turn(today.isoformat(), due, due + LATE_DAY, today - timedelta(days=1), today - timedelta(days=1))


# ---------------------------------------------------------------------------
# Sending
# ---------------------------------------------------------------------------


class Mails:
    """send(kind, when, begin, end, to) raises an exception with a reason that people understand. ready(kind): False while the program has only just begun and knows too little."""

    def __init__(self, book: ledger.Ledger, plan: Callable[[], Plan], send: Callable[[str, str, date, date, list[str]], None], ready: Callable[[str], bool] = lambda _kind: True) -> None:
        self.book = book
        self.plan = plan
        self.send = send
        self.ready = ready
        self.retry = alerts.Retry()
        self.looked = 0.0
        self.sent: dict[str, str] = {}  # The turns that went out, also when that cannot be written down.
        self.last: dict[str, dict[str, Any] | None] = {}  # The same for what came of the last try.

    @staticmethod
    def fact(name: str, kind: str) -> str:
        """The full report was there first. An older version, after a way back, has to find what this one wrote down about it."""
        return name if kind == "whole" else f"{name}:{kind}"

    def due(self, kind: str, now: float) -> Turn | None:
        """What is waiting to be sent."""
        row = self.plan().get(kind)
        if not row:
            return None
        turn = turn_of(row["when"], row["hour"], now, self.book.zone)
        return None if now >= turn.until or turn.key in {self.sent.get(kind), self.book.fact(self.fact("report_sent", kind))} else turn

    def changed(self, before: Plan, now: float) -> None:
        """After somebody saved the form. Whoever switches a kind on wants the next one, not the one whose hour has passed. Another hour or another person is no new switch."""
        for kind, row in self.plan().items():
            if before.get(kind, {}).get("when") == row["when"]:
                continue
            turn = turn_of(row["when"], row["hour"], now, self.book.zone)
            self.sent[kind] = turn.key
            self.book.remember(self.fact("report_sent", kind), turn.key)
            self.last[kind] = None  # What went wrong before says nothing about the new choice.
            self.book.remember(self.fact("report_mail", kind), None)
            if kind not in before:  # Nobody wanted it for a while, so it does not go on from the one long ago.
                self.book.remember(self.fact("report_until", kind), None)
            self.retry.start_over([kind])

    def outcome(self, kind: str) -> dict[str, Any] | None:
        """What came of the last try, and since when it goes wrong. None: nothing was ever tried, or nobody wants the mail any more."""
        return (self.last.get(kind) or self.book.fact(self.fact("report_mail", kind))) if kind in self.plan() else None

    def outcomes(self) -> dict[str, dict[str, Any] | None]:
        return {kind: self.outcome(kind) for kind in KINDS}

    def worst(self) -> dict[str, Any] | None:
        """For the alarm: the one that fails for the longest time. Without one, any that went out."""
        found = [outcome for outcome in self.outcomes().values() if outcome]
        failing = [outcome for outcome in found if outcome.get("ok") is False]
        return min(failing, key=lambda outcome: outcome.get("since") or outcome.get("time") or 0) if failing else found[0] if found else None

    def works_again(self, now: float) -> None:
        """Somebody sent one by hand, and it went out. That is the same way for all of them, so what waits is tried at once."""
        for kind, outcome in self.outcomes().items():
            if outcome and outcome.get("ok") is False:
                self._came_of(kind, now, "")

    def _came_of(self, kind: str, now: float, why: str) -> None:
        before = self.outcome(kind) or {}
        self.retry.note(kind, now, why)
        result = {"time": now, "ok": not why, "why": why}
        if why:
            result["since"] = before.get("since", before.get("time", now)) if before.get("ok") is False else now
        self.last[kind] = result
        self.book.remember(self.fact("report_mail", kind), result)

    def step(self, now: float | None = None) -> None:
        now = time.time() if now is None else now
        if now < self.looked:  # The clock was ahead until now. What did not get out must not wait until that time has come once more.
            self.retry.set_back(now, self.looked - now)
        self.looked = now
        for kind in KINDS:
            try:
                self._look(kind, now)
            except Exception:  # noqa: BLE001 - one kind must not hold up the others.
                log.exception("Could not look whether a report is due: %s", kind)

    def _look(self, kind: str, now: float) -> None:
        turn = self.due(kind, now)
        if not turn or not self.retry.ready(kind, now) or not self.ready(kind):
            return
        row, name = self.plan()[kind], self.fact("report_try", kind)
        before = self.book.fact(name) or {}
        lost = int(before.get("lost") or 0) if before.get("month") == turn.key else 0
        if lost >= MOST_LOST:
            self._came_of(kind, now, "리포트를 만드는 도중에 D-aquila가 여러 번 멈췄습니다.")
            return
        # Written down before it goes out. On a disk that is full, the customer would otherwise get the same report every minute.
        if not self.book.remember(name, {"month": turn.key, "lost": lost + 1}):
            self._came_of(kind, now, "D-aquila가 기록을 남기지 못해 보내지 않았습니다. 서버의 저장 공간을 확인하세요.")
            return
        partly = ""
        try:
            self.send(kind, row["when"], turn.begin, turn.end, row["to"])
        except messages.PartlySent as exc:  # The others have it. Once more would be twice for them.
            partly = str(exc)
        except Exception as exc:  # noqa: BLE001 - it is tried again later, and the screen says what was wrong.
            self.book.remember(name, {"month": turn.key, "lost": 0})
            self._came_of(kind, now, ledger.said(exc) or type(exc).__name__)
            return
        self.sent[kind] = turn.key
        self.book.remember(self.fact("report_sent", kind), turn.key)
        self.book.remember(self.fact("report_until", kind), now)
        self._came_of(kind, now, "")
        if partly:
            self.last[kind] = {"time": now, "ok": True, "why": partly}
            self.book.remember(self.fact("report_mail", kind), self.last[kind])

    def start(self) -> None:
        def work() -> None:
            while True:
                time.sleep(60)
                self.step()

        threading.Thread(target=work, name="report-mails", daemon=True).start()


# ---------------------------------------------------------------------------
# What stands in the mails about equipment and usage
# ---------------------------------------------------------------------------


MOST_LINES = 8
FOOT = "자세한 표는 첨부한 Excel 파일에 있습니다. 인쇄할 리포트는 D-aquila의 리포트 화면에서 엽니다."


def cut(lines: list[str], say: Callable[[str], str], most: int = MOST_LINES) -> list[str]:
    return lines if len(lines) <= most else [*lines[:most], f"- {say('이 밖에')} +{len(lines) - most}"]


def short_devices(report: Mapping[str, Any], place: str, reader: str) -> tuple[str, str]:
    say = lambda text: language.say(text, reader)
    day, equipment = report["range"]["end"], report["equipment"]
    sums = equipment["sums"]
    lines = [say(f"{place}의 {day} 장비 현황입니다."), ""]
    for words, value in (("서버 수", sums["servers"]), ("CPU 코어", sums["cores"]), ("메모리 (GB)", sums["memory_gb"]), ("GPU", sums["gpus"]), ("디스크", sum(row["number"] for row in equipment["disks"])), ("스위치와 전원 장치", sum(row["watched"] for row in report["devices"]["rows"]))):
        if value:
            lines.append(f"- {say(words)}: {value:,}")
    unknown = sum(row["kind"] != BOX and not row["cores"] for row in equipment["servers"])
    if unknown:
        lines.append(say(f"서버 {unknown}대는 CPU와 메모리를 알 수 없어서 합계에 들어 있지 않습니다."))
    if report["storage"]["hidden"]:
        lines.append(say(MISSING_WORDS["hidden-disks"].format(count=len(report["storage"]["hidden"]), names=say(listed(report["storage"]["hidden"])))))
    if equipment["models"] or report["devices"]["rows"]:
        lines += ["", say("모델별"), *cut([f"- {row['number']} x {' '.join(filter(None, (row['vendor'], row['model']))) or say('모델을 모름')}" + (f" ({row['gpus']} x {row['gpu_model'] or 'GPU'})" if row["gpus"] else "") for row in (*equipment["models"], *({**row, "vendor": row["maker"], "gpus": 0} for row in gear_days.models_of(report["devices"]["rows"])))], say)]
    if equipment["ending"]:
        together: dict[str, list[str]] = {}  # What was bought together ends together.
        for row in equipment["ending"]:
            together.setdefault(row["until"], []).append(row["label"])
        lines += ["", say("보증이 끝났거나 90일 안에 끝나는 장비"), *cut([f"- {until}: {say(alerts.listed(labels))}" for until, labels in together.items()], say)]
    elif not any(row["until"] for row in (*equipment["servers"], *equipment["others"], *report["devices"]["rows"])):
        lines += ["", say("보증이 끝나는 날짜를 적은 장비가 없습니다.")]
    return say(f"{place} 장비 현황 {day}"), "\n".join([*lines, "", say(FOOT)])


def short_usage(report: Mapping[str, Any], place: str, reader: str) -> tuple[str, str]:
    say = lambda text: language.say(text, reader)
    begin, end, use, jobs = report["range"]["begin"], report["range"]["end"], report["use"], report["jobs"]
    lines = [say(f"{place}의 {begin}부터 {end}까지의 사용량입니다."), ""]
    known = [(words, use[name]) for words, name in (("평균 CPU 사용률 (%)", "cpu"), ("평균 메모리 사용률 (%)", "memory"), ("평균 GPU 사용률 (%)", "gpu")) if use[name] is not None]
    lines += [f"- {say(words)}: {value:g}" for words, value in known] or [say("서버의 사용률은 기록이 없어 알 수 없습니다.")]
    if jobs:
        lines += [f"- {say('끝난 작업')}: {jobs['number']:,}", f"- {say('CPU 시간')}: {jobs['cpu_hours']:,.0f}", *([f"- {say('GPU 시간')}: {jobs['gpu_hours']:,.0f}"] if jobs["gpu_hours"] else [])]
        lines += [say(f"{row['of']}일 가운데 {row['known']}일의 작업만 기록이 있습니다.") for row in report["missing"] if row["code"] == "some-days"]
        hours = "gpu_hours" if jobs["gpu_hours"] else "cpu_hours"
        most = [row for row in jobs["users"] if row[hours]]
        if most:
            lines += ["", say("가장 많이 쓴 사용자 (GPU 시간)" if hours == "gpu_hours" else "가장 많이 쓴 사용자 (CPU 시간)"), *(f"- {row['name']}: {row[hours]:,.0f}" for row in most[:5])]
        busy = sorted((row for row in jobs["days"] if row["number"]), key=lambda row: (-row[hours], -row["number"], row["day"]))
        if len(busy) > 1:
            lines += ["", say("가장 바빴던 날"), *(f"- {row['day']}: {say('끝난 작업')} {row['number']:,}" for row in busy[:3])]
    else:
        lines += ["", say("Slurm의 작업 기록이 없어 누가 얼마나 썼는지는 알 수 없습니다.")]
    places = report["storage"]["places"]
    if places:
        lines += ["", say("저장 공간"), *cut([f"- {row['place']}: {row['percent']:g}%" for row in places], say)]
    return say(f"{place} 사용량 {begin} ~ {end}"), "\n".join([*lines, "", say(FOOT)])
