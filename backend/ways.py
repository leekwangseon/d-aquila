"""The ways to the people: which there are, what each one tells, when something arrived there for the last time, and how it looked today.

Every kind of messenger is a way, and so is the mail. Besides these there are places that somebody added: with a name, an address of their own and only some
of the kinds of problems, such as the storage for the people of the storage. The names of the usual ways never change, because the book of the problems
(alerts.py) writes down with them who was told.

A way that nobody used for months may be broken since then, and nobody would notice before the next failure. So once a day somebody looks, without a message:
whether the mail server lets us in, and whether Telegram still knows the bot and the chats. alerts.py does that and tells what comes of it.

A row: {"sent": the last time, "look": {"time", "ok", "detail", "partly", "refused", "away", "wrong", "since"}, "raised": whether the alarm about this way is over
when a look finds it working, "days": how many messages went out on each of the last days, "counted": the day from which on they are counted, "calm": the last day
for which it was told that all is well}. wrong: how many looks in a row found the way broken, since: the first of them, refused: the sign-in was, away: it is the
server or the account, and so the same for every way that takes them.
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass
from datetime import date, datetime, timedelta, tzinfo
from typing import Any

from backend import hears, messages


LOOK_HOURS = (9, 18)  # When somebody is there who can do something about it. At night mail servers are often in maintenance.
LOOK_AGAIN = 3600  # A server that did not answer gets a second look on the same day. A sign-in that was refused does not: too many of them lock the account.
WRONG_TWICE = 2
# Every Monday, or on the first of each month, from the first of these hours on. Whoever was off then says it later, but not at night, and not when the next message is not far away.
CALM = ("week", "month")
CALM_HOURS, CALM_DAYS = (9, 18), 4
WEEK = 7

PLACE = re.compile(r"way:[a-z0-9]{8}")  # The name of a place that somebody added. It stays when they call it something else.
PLACES = ("mail", "teams", "slack", "telegram")
MOST_PLACES = 20
# What a place can be for. Every kind of problem stands in one of them.
GROUPS = {
    "servers": ("서버와 서비스", ("node.down", "node.drain", "slurm.down", "server.down", "service.failed", "server.restarted", "memory.out", "clock.wrong", "target.down", "service.down", "service.certificate", "task.late", "task.failed", "kube.down", "kube.node", "kube.pod")),
    "storage": ("저장소와 디스크", ("storage.down", "disk.full", "disk.failed")),
    "parts": ("GPU와 서버 부품", ("gpu.failed", "gpu.hot", "part.failed")),
    "room": ("정전, 온도, 네트워크", ("ups.power", "room.hot", "rack.power", "link.down", "gear.failed", "gear.down")),
    "aquila": ("D-aquila와 연결된 클러스터", ("aquila.trouble", "aquila.off", "cluster.silent", "cluster.problem")),
    "warranty": ("장비 보증", ("warranty.ends",)),
}


@dataclass(frozen=True)
class Way:
    id: str
    channel: str  # One of messages.CHANNELS: how a message goes there.
    settings: Mapping[str, Any]  # To send with.
    kinds: tuple[str, ...]  # What is told there.
    urgent: bool  # Only what cannot wait.
    called: str = ""  # The name of a place that somebody added.

    @property
    def short(self) -> bool:
        """People look at it on a phone."""
        return self.channel in messages.MESSENGERS


def usual(settings: Mapping[str, Any]) -> list[Way]:
    kinds, urgent = tuple(settings.get("enabled_events") or ()), settings.get("urgent_only") or ()
    return [Way(name, name, settings, kinds, name in urgent) for name in messages.channels_in_use(settings)]


def of(settings: Mapping[str, Any]) -> list[Way]:
    """Every way on which something would get out. The usual ones first."""
    enabled, places = settings.get("enabled_events") or (), settings.get("places")
    found = usual(settings)
    for name, row in places.items() if isinstance(places, dict) else ():
        if not isinstance(row, dict) or row.get("way") not in PLACES:
            continue
        theirs, chosen = to_place(settings, row), {kind for group in row.get("groups") or () if group in GROUPS for kind in GROUPS[group][1]}
        if messages.is_ready(row["way"], theirs):
            found.append(Way(name, row["way"], theirs, tuple(kind for kind in enabled if kind in chosen), bool(row.get("urgent")), str(row.get("name") or "")))
    return found


def to_place(settings: Mapping[str, Any], row: Mapping[str, Any]) -> dict[str, Any]:
    """The settings to send there with. The mail account and the bot are the usual ones."""
    address = {messages.URL_SETTINGS[row["way"]]: row.get("url")} if row["way"] in messages.URL_SETTINGS else {}
    return {**settings, "email_recipients": row.get("mails") or [], "telegram_chats": row.get("chats") or [], **address}


def unheard(settings: Mapping[str, Any], kinds: Iterable[str], can_be_urgent: Collection[str]) -> list[str]:
    """Which of these kinds reaches nobody, because it is switched off or because every place wants something else."""
    there = of(settings)
    return [kind for kind in kinds if not any(kind in way.kinds and (not way.urgent or kind in can_be_urgent) for way in there)]


def another_way(before: Mapping[str, Any], after: Mapping[str, Any]) -> list[str]:
    """The ways that lead somewhere else from now on, or nowhere. What is known about them says nothing any more."""
    was, now = ({way.id: way for way in of(settings)} for settings in (before, after))
    usual_ones = [name for name in messages.CHANNELS if not messages.same_way(name, before, after)]
    return usual_ones + [name for name, way in {**was, **now}.items() if way.called and not (name in was and name in now and was[name].channel == way.channel and messages.same_way(way.channel, was[name].settings, now[name].settings))]


def alike(way: Way, there: Iterable[Way]) -> list[Way]:
    """Those that take the same server and the same account: all mails, and all chats of the bot. What is wrong there is one problem."""
    return [one for one in there if one.channel == way.channel] if way.channel in messages.CAN_BE_ASKED else [way]


def looked_at(way: Way, there: Iterable[Way]) -> str:
    """Under which name the look is kept that tells about this way. One is enough for all mails, and every place in Telegram has chats of its own."""
    return next(one.id for one in there if one.channel == "mail") if way.channel == "mail" else way.id


def is_way(name: str) -> bool:
    """Not one of the people who get a mail about their own job. Who they are is nobody's business."""
    return name in messages.CHANNELS or name == hears.NEXT or bool(PLACE.fullmatch(name))


def is_time(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def checked(data: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    """What the file says about each way. Somebody may have changed it by hand, and then it only forgets."""
    rows = data.get("ways")
    return {name: _known(row) for name, row in rows.items() if is_way(name) and isinstance(row, dict)} if isinstance(rows, dict) else {}


def _known(row: Mapping[str, Any]) -> dict[str, Any]:
    kept: dict[str, Any] = {"sent": row["sent"]} if is_time(row.get("sent")) else {}
    look = row.get("look")
    if isinstance(look, dict) and is_time(look.get("time")) and is_time(look.get("since")):
        wrong = look.get("wrong")
        kept["look"] = {"ok": look.get("ok") is True, "partly": look.get("partly") is True, "refused": look.get("refused") is True, "away": look.get("away") is True, "detail": str(look.get("detail") or ""), "wrong": wrong if type(wrong) is int else 0, "time": look["time"], "since": look["since"]}
    days = row.get("days")
    kept["days"] = {day: count for day, count in days.items() if is_day(day) and type(count) is int} if isinstance(days, dict) else {}
    return {**{key: value for key, value in kept.items() if value != {}}, **({"raised": True} if row.get("raised") is True else {}), **{key: row[key] for key in ("counted", "calm") if is_day(row.get(key))}}


def is_day(text: Any) -> bool:
    try:
        return isinstance(text, str) and str(date.fromisoformat(text)) == text
    except ValueError:
        return False


def moved(row: Mapping[str, Any], right: Callable[[float], float]) -> dict[str, Any]:
    """right: what a time should have been, when the clock was wrong until now."""
    kept = {**row, **({"sent": right(row["sent"])} if "sent" in row else {})}
    return {**kept, "look": {**row["look"], "time": right(row["look"]["time"]), "since": right(row["look"]["since"])}} if "look" in row else kept


# --- the look of the day ----------------------------------------------------------------------


def is_due(row: Mapping[str, Any], now: float, zone: tzinfo | None) -> bool:
    """Whether to look at a way now. On a day on which something arrived nobody needs to, unless it went wrong after that."""
    local, look = datetime.fromtimestamp(now, zone), row.get("look")
    if not LOOK_HOURS[0] <= local.hour < LOOK_HOURS[1]:
        return False
    if look and look["wrong"] == 1 and not look["refused"]:
        return now - look["time"] >= LOOK_AGAIN
    return not (_same_day(row.get("sent"), local) or look and _same_day(look["time"], local))


def _same_day(when: float | None, local: datetime) -> bool:
    return when is not None and datetime.fromtimestamp(when, local.tzinfo).date() == local.date()


def looked(row: Mapping[str, Any], now: float, detail: str = "", partly: bool = False, refused: bool = False, away: bool = False) -> dict[str, Any]:
    """What to keep of a look. partly: only some of the chats are gone, so the way itself works."""
    before = row.get("look") or {}
    wrong = before.get("wrong", 0) + 1 if detail and not partly else 0
    return {"time": now, "ok": not detail, "partly": partly, "refused": refused, "away": away, "detail": detail, "wrong": wrong, "since": before["since"] if wrong > 1 else now}


# --- that all is well -------------------------------------------------------------------------


def calm_day(settings: Mapping[str, Any], now: float, zone: tzinfo | None) -> str | None:
    """The day for which it is to be told now that D-aquila is there and how it goes, or None. One that began before somebody asked for these messages does not count."""
    local, every = datetime.fromtimestamp(now, zone), settings.get("calm")
    if every not in CALM:
        return None
    day = local.date() - timedelta(days=local.weekday()) if every == "week" else local.date().replace(day=1)
    begin, asked = datetime(day.year, day.month, day.day, CALM_HOURS[0], tzinfo=zone).timestamp(), settings.get("calm_from")
    if is_time(asked) and begin < asked <= now:
        return None
    return str(day) if begin <= now < begin + CALM_DAYS * 86400 else None


def is_calm_hour(settings: Mapping[str, Any], local: datetime) -> bool:
    """Nobody has to wake up for it. Where the whole day is quiet, because people work at night, it comes when that is over."""
    hours = range(*CALM_HOURS)
    return not hears.is_quiet(settings, local) and (local.hour in hours or all(hears.is_quiet(settings, local.replace(hour=hour)) for hour in hours))


def counted(row: Mapping[str, Any], today: date) -> dict[str, Any]:
    """What to keep when one more message is out."""
    days, first = row.get("days", {}), str(today - timedelta(days=WEEK))
    return {"days": {**{day: count for day, count in days.items() if day >= first}, str(today): days.get(str(today), 0) + 1}, "counted": row.get("counted") or str(today)}


def last_week(row: Mapping[str, Any], today: date) -> int | None:
    """How many messages went out on the seven days before today. None: nobody has counted for so long."""
    first = str(today - timedelta(days=WEEK))
    return sum(count for day, count in row.get("days", {}).items() if first <= day < str(today)) if row.get("counted", "9") <= first else None


def is_wrong(row: Mapping[str, Any]) -> bool:
    """Once can be anything. Twice is broken."""
    return bool(row.get("look")) and row["look"]["wrong"] >= WRONG_TWICE
