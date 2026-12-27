"""The files that D-aquila keeps for itself, written so that a power cut, a full disk or a slip of the hand costs as little as possible.

What goes wrong with them is remembered here, because whoever looks after the server has to hear of it.
"""

from __future__ import annotations

import errno
import json
import logging
import os
import sqlite3
import threading
from collections import deque
from pathlib import Path
from typing import Any, Callable

from backend.alerts import Findings, Problem


log = logging.getLogger("uvicorn.error")

NO_ROOM = {errno.ENOSPC, getattr(errno, "EDQUOT", errno.ENOSPC)}
# After so long nobody needs to be told any more that the settings came from the copy.
RESTORED_FOR = 3 * 86400
# A mail server that is away for an hour on the first day of the month is no trouble yet.
REPORT_LATE = 86400


def keep_private(path: Path) -> None:
    """Settings hold passwords of mail accounts, the records hold serial numbers and names, and other people have accounts on this server."""
    path.touch(mode=0o600, exist_ok=True)
    try:
        path.chmod(0o600)
    except OSError:
        pass


def private_database(path: Path) -> None:
    """To be called before SQLite opens the file. What it writes beside it gets the rights of the file itself."""
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.close(os.open(path, os.O_RDWR | os.O_CREAT, 0o600))
        for file in (path, path.with_name(path.name + "-wal"), path.with_name(path.name + "-shm")):
            if file.exists():
                file.chmod(0o600)
    except OSError:
        pass  # Read-only or full. SQLite says so itself.


WRITING = threading.Lock()


def write_whole(path: Path, text: str, private: bool = False) -> None:
    """Whoever reads the file finds the old text or the new one, never a part, also when the server goes off in between."""
    with WRITING:
        path.parent.mkdir(parents=True, exist_ok=True)
        fresh = path.with_name(f".{path.name}.new")
        if private:
            keep_private(fresh)
        with fresh.open("w", encoding="utf-8") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())  # Some file systems would exchange the two before the text is on the disk, and leave an empty file.
        os.replace(fresh, path)


# ---------------------------------------------------------------------------
# The settings
# ---------------------------------------------------------------------------


def copy_of(path: Path) -> Path:
    return path.with_name(f"{path.stem}.last{path.suffix}")


def broken_of(path: Path) -> Path:
    return path.with_name(f"{path.stem}.broken{path.suffix}")


def save_settings(path: Path, text: str) -> None:
    """The copy is written second, so one of the two is whole at any moment."""
    write_whole(path, text, private=True)
    write_whole(copy_of(path), text, private=True)


def keep_copy(path: Path) -> None:
    """The settings of an older version, or those that somebody wrote by hand, have no copy yet."""
    try:
        text = path.read_text(encoding="utf-8")
        if not copy_of(path).exists() or copy_of(path).read_text(encoding="utf-8") != text:
            write_whole(copy_of(path), text, private=True)
    except (OSError, ValueError) as exc:
        log.warning("Could not keep a copy of the settings: %s", exc)


def read_settings(path: Path, understand: Callable[[dict[str, Any]], dict[str, Any]]) -> tuple[dict[str, Any], str]:
    """What the file says, and "" - or "copy" when it is damaged and the copy was read instead, "nothing" when that is damaged too.

    A damaged file is kept beside it. Whoever knows how can still take out of it what is missing.
    """
    def read(file: Path) -> dict[str, Any]:
        data = json.loads(file.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("these are no settings")
        return understand(data)

    wrong = (OSError, ValueError, TypeError, AttributeError, KeyError)
    try:
        return read(path), ""
    except wrong as exc:
        log.error("The settings in %s cannot be read (%s). The file is kept as %s", path, exc, broken_of(path).name)
    try:
        os.replace(path, broken_of(path))
    except OSError:
        pass
    try:
        settings = read(copy_of(path))
    except wrong as exc:
        log.error("There is no copy of the settings either (%s). D-aquila starts like a new installation", exc)
        return understand({}), "nothing"
    log.warning("The settings were taken from the copy of the last time that they were saved")
    return settings, "copy"


# ---------------------------------------------------------------------------
# A list that only grows
# ---------------------------------------------------------------------------


class Lines:
    """What cannot be written now is written later. Nobody is turned away because of it: just when the disk is full, people have to get in."""

    def __init__(self, most: int = 500) -> None:
        self.waiting: deque[str] = deque(maxlen=most)
        self.trouble = ""
        self._lock = threading.Lock()

    def add(self, path: Path, line: str) -> None:
        with self._lock:
            self.waiting.append(line + "\n")
            self._write(path)

    def again(self, path: Path) -> None:
        """Try what waits once more. Nobody may add a line for days, and until then it would look as if there were still no room."""
        with self._lock:
            if self.waiting:
                self._write(path)

    def _write(self, path: Path) -> None:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            keep_private(path)
            with path.open("ab", buffering=0) as stream:
                before = stream.seek(0, os.SEEK_END)
                text = "".join(self.waiting).encode()
                if stream.write(text) != len(text):  # The room ended in the middle of a line.
                    stream.truncate(before)
                    raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))
        except OSError as exc:
            if not self.trouble:
                log.warning("Could not write %s: %s", path, exc)
            self.trouble = str(exc)[:200] or type(exc).__name__
            return
        self.waiting.clear()
        self.trouble = ""


# ---------------------------------------------------------------------------
# What people have to hear of
# ---------------------------------------------------------------------------


def is_full(exc: OSError) -> bool:
    return exc.errno in NO_ROOM


def is_read_only(exc: OSError) -> bool:
    return exc.errno == errno.EROFS


def in_words(trouble: str) -> str:
    """Why something could not be written, for people. SQLite and the system say the same in several ways."""
    text = trouble.lower()
    if "full" in text or "no space" in text or "quota" in text:
        return "D-aquila가 있는 저장 공간이 가득 찼습니다."
    if "read-only" in text or "readonly" in text:
        return "D-aquila가 있는 디스크가 읽기 전용으로 바뀌었습니다. 디스크가 고장 났을 수 있습니다."
    return f"이유: {trouble}"


def broken_database(exc: sqlite3.Error) -> bool:
    """The file itself is damaged. When it is only full, read-only or busy, it is an OperationalError."""
    return isinstance(exc, sqlite3.DatabaseError) and not isinstance(exc, sqlite3.OperationalError)


def judge_own(writing: str, restored: dict[str, Any], report: dict[str, Any] | None, now: float, when: Callable[[float], str], copy: str = "", damaged: list[str] | None = None) -> Findings:
    """writing: why nothing can be kept right now. restored: when the settings came from somewhere else. report: what came of the last monthly mail.
    copy: why the copy of this night could not be made. damaged: the files that are not in the last one, because nobody can read them. None: not known yet."""
    found = Findings()
    if writing:
        found.bad.append(Problem("aquila.trouble", "writing", "D-aquila가 기록을 남기지 못함", f"{in_words(writing)} 그래프와 리포트, 변경 기록이 저장되지 않습니다. 알림은 계속 나갑니다."))
    else:
        found.good.add("aquila.trouble:writing")
        if copy:
            found.bad.append(Problem("aquila.trouble", "copy weak", "D-aquila 자료의 사본을 만들지 못함", f"{copy} 한 시간마다 자동으로 다시 만들어 봅니다. 마지막으로 만든 사본은 그대로 있습니다."))
        else:
            found.good.add("aquila.trouble:copy weak")
    if damaged:
        found.bad.append(Problem("aquila.trouble", "damaged weak", "D-aquila의 기록 파일이 손상됨", f"{', '.join(damaged)} 파일이 손상되어 사본에 넣지 못했습니다. 이 파일이 들어 있는 마지막 사본은 지우지 않고 남겨 둡니다. 그 사본으로 되살리는 방법은 관리/설정의 백업에 있습니다."))
    elif damaged is not None:
        found.good.add("aquila.trouble:damaged weak")
    since = float(restored.get("time") or 0)
    lost = Problem("aquila.trouble", "settings", "D-aquila 설정이 사라짐", "설정 파일이 깨졌고 사본도 없어 처음 상태로 켰습니다. 관리/설정에서 알림 받을 곳부터 다시 적으세요. 깨진 파일은 지우지 않고 남겨 두었습니다.", since)
    copied = Problem("aquila.trouble", "settings weak", "D-aquila 설정을 사본으로 되살림", "설정 파일이 깨져 있어 마지막으로 저장된 사본으로 켰습니다. 관리/설정에서 알림 받을 곳과 보증 날짜가 맞는지 확인하세요.", since)
    for problem, source in ((lost, "nothing"), (copied, "copy")):
        if restored.get("from") == source and now - since < RESTORED_FOR:
            found.bad.append(problem)
        else:
            found.gone.add(problem.key)
    late = report is not None and report.get("ok") is False
    since = float((report or {}).get("since") or (report or {}).get("time") or now)
    if late and now - since >= REPORT_LATE:
        found.bad.append(Problem("aquila.trouble", "report weak", "리포트 메일이 나가지 않음", f"{when(since)}부터 보내지 못하고 있습니다. ({str(report.get('why') or '')[:200]}) 메일 설정을 고친 뒤 리포트 화면에서 한 통 보내 보세요.", since))
    elif not late:
        found.good.add("aquila.trouble:report weak")
    return found
