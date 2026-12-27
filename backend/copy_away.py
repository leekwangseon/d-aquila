"""Whether the nightly copy lies in another place as well. scripts/copy-away.py brings it there and leaves a note, and this reads it.

The container never touches the other place: one that is away would hold it, and it may write nowhere but into its own folder."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

from backend.alerts import Findings, Problem


NOTE = "copy-away.json"  # keeping.py leaves it out of the copies. It belongs to this one server.
KEY = "aquila.trouble:away weak"
# The timer looks every hour. So long without a sign of it, or in trouble with the same copy, is worth telling.
TWO_NIGHTS = 47 * 3600
WHY = {
    "away": "사본을 둘 저장소가 이 서버에 연결(마운트)되어 있지 않습니다. 다시 연결하세요.",
    "silent": "사본을 둘 저장소가 답하지 않습니다. 저장소 서버와 네트워크를 확인하세요.",
    "refused": "사본을 둘 폴더에 쓸 수 없습니다. 이 서버의 root가 쓸 수 있게 저장소의 권한을 확인하세요.",
    "full": "사본을 둘 저장소에 자리가 없습니다. 공간을 비우세요.",
    "wrong": "옮긴 파일이 원본과 달라서 쓰지 않았습니다. 그 저장소의 디스크와 네트워크를 확인하세요.",
    "taken": "같은 이름의 다른 파일이 그 폴더에 있어서 덮어쓰지 않았습니다. 그 파일을 다른 곳으로 옮기세요.",
    "ended": "사본을 옮기는 프로그램이 도중에 끝났습니다. 이 서버의 메모리가 부족하지 않은지 확인하세요.",
    "stopped": "사본을 옮기는 타이머가 돌지 않습니다. 이 서버에서 d-aquila-copy.timer를 다시 켜세요.",
}


def number(value: Any) -> float:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else 0.0


def read(folder: Path) -> dict[str, Any] | None:
    """What the page shows. None where nobody has set it up."""
    try:
        note = json.loads((folder / NOTE).read_text(encoding="utf-8"))
        place = str(note["folder"])
    except (OSError, ValueError, KeyError, TypeError):
        return None
    last = note.get("last") if isinstance(note.get("last"), dict) else {}
    trouble = str(note.get("trouble") or "")
    return {
        "folder": place, "since": number(note.get("since")), "looked": number(note.get("looked")), "last": number(last.get("time")), "same_disk": note.get("same_disk") if isinstance(note.get("same_disk"), bool) else None,  # None: nobody could tell.
        "count": len(note["kept"]) if isinstance(note.get("kept"), list) else 0, "trouble": trouble and (WHY.get(trouble) or f"이유: {str(note.get('why') or trouble)[:200]}"),
        "failed": len(note["failed"]) if isinstance(note.get("failed"), list) else 0, "failing": number(note.get("failing")),
    }


def too_long(note: dict[str, Any], now: float) -> bool:
    """Two nightly copies could not be brought there, or one for two days because no other was made. One bad night is no news, however long the server was off before."""
    return bool(note["trouble"]) and (note["failed"] >= 2 or 0 < note["failing"] <= now - TWO_NIGHTS)


def judge(note: dict[str, Any] | None, now: float, when: Callable[[float], str], awake: float) -> Findings:
    """awake: how long D-aquila has been running, in seconds. After the server was off, the timer needs a while as well."""
    found = Findings()
    if note is None:
        found.gone.add(KEY)
        return found
    stopped = now - note["looked"] >= TWO_NIGHTS
    why = WHY["stopped"] if stopped else note["trouble"]
    if not why:
        found.good.add(KEY)
    elif awake >= 7200 if stopped else too_long(note, now):
        begin = note["looked"] if stopped else note["failing"]
        said = f"{when(begin)}부터 옮기지 못했습니다. 이 서버에 있는 사본은 그대로입니다. {why}" if note["last"] else f"아직 한 번도 옮기지 못했습니다. 이 서버에 있는 사본은 그대로입니다. {why}"
        found.bad.append(Problem("aquila.trouble", KEY.partition(":")[2], "D-aquila 자료의 사본을 다른 곳에 두지 못함", said, begin))
    return found


def shown(folder: Path, now: float) -> dict[str, Any] | None:
    """The same for the page. late: as long as the alarm waits, so that the menu and the alarm say the same."""
    note = read(folder)
    if note is None:
        return None
    late = too_long(note, now)
    if now - note["looked"] >= TWO_NIGHTS:
        note["trouble"], late = WHY["stopped"], True
    return {**note, "late": late}
