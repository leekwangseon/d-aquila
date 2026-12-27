"""Who hears of a problem that nobody takes. alerts.py asks here, and does the telling.

Whoever was told is told once more after a while, and after a second time one more person hears of it. What is not urgent can wait until the morning.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any

from backend import messages


# Minutes that somebody can choose from. 0 is never.
WAITS = (15, 30, 60, 120)
# What comes due within the next minutes comes along: after a power failure it would be one message for every server.
TOGETHER = 300
# Whoever takes one problem often takes the next one as well, or pressed the wrong button. So many seconds later it is one message, and after an hour it is no news.
TAKES_ALL, TAKEN_IS_NEWS = 30, 3600
# The next person, among the names of the ways. A way of its own, so that an address of theirs that is refused says nothing about the mails of the others.
NEXT = "next"


def seconds(minutes: Any) -> int:
    """0 for whatever is no choice: somebody may have changed the settings by hand."""
    return minutes * 60 if minutes in WAITS else 0


def again_after(settings: Mapping[str, Any]) -> int:
    """After how many seconds a problem that nobody takes is told once more. 0: never."""
    return seconds(settings.get("again"))


def next_after(settings: Mapping[str, Any]) -> int:
    """The same for the next person, from the second message on. There is no second step without the first."""
    return seconds(settings.get("next_after")) if again_after(settings) else 0


def is_quiet(settings: Mapping[str, Any], local: datetime) -> bool:
    """Whether what is not urgent waits now. local: by the clock of the server. On a weekend that is quiet the morning is the one of Monday."""
    begin, end = settings.get("quiet_from", 22), settings.get("quiet_to", 8)
    if not settings.get("quiet") or not {begin, end} <= {*range(24)}:  # Somebody may have changed the settings by hand.
        return False
    if settings.get("quiet_weekend") and (local.weekday() >= 5 or local.weekday() == 0 and local.hour < end):
        return True
    return begin <= local.hour < end if begin < end else local.hour >= begin or local.hour < end


def ways_to_next(settings: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    """The ways to the next person, each with the settings to send with. Empty where nobody was named, or nothing would get there."""
    theirs = {**settings, "email_recipients": settings.get("next_mails"), "telegram_chats": settings.get("next_chats")}
    return {name: theirs for name in ("mail", "telegram") if settings.get("next_name") and messages.is_ready(name, theirs)}


def same_next(one: Mapping[str, Any], other: Mapping[str, Any]) -> bool:
    """Whether the next person is reached in the same way with both settings. As messages.same_way."""
    mine, theirs = ways_to_next(one), ways_to_next(other)
    return set(mine) == set(theirs) and all(messages.same_way(name, mine[name], theirs[name]) for name in mine)


def another_next(before: Mapping[str, Any], after: Mapping[str, Any]) -> bool:
    """Whether the next person is somebody else from now on. Under another name with an address that stays, or with new addresses under the same name, it is the same one."""
    def reached(settings: Mapping[str, Any]) -> set[str]:
        return {*(settings.get("next_mails") or ()), *(chat["id"] for chat in settings.get("next_chats") or ())}

    name = after.get("next_name")
    return bool(name) and name != before.get("next_name") and not reached(before) & reached(after)


def send_to_next(settings: Mapping[str, Any], subject: str, text: str, event: str, payload: dict[str, Any]) -> None:
    """Raises SendError. Whoever got it in one way does not get it again because of the other."""
    ways, failed = ways_to_next(settings), []
    for name, theirs in ways.items():
        try:
            messages.send(name, theirs, subject, text, event, payload)
        except messages.SendError as exc:
            failed.append(exc)
    if failed:
        some = len(failed) < len(ways) or any(isinstance(exc, messages.PartlySent) for exc in failed)
        raise messages.PartlySent(str(failed[0])) if some else failed[0]
