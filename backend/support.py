"""The file for a question to somebody who helps with D-aquila: what they would ask for first, as a text that people read before they pass it on.

What goes in is named here, one by one. Passwords, names of people, mail addresses and logs of servers are not among it, and what people typed
into the settings is taken out of every line once more. The names and addresses of the servers stay: without them no answer would be possible.
"""

from __future__ import annotations

import logging
import re
import threading
import time
import traceback
from collections.abc import Callable, Iterable, Iterator, Mapping
from typing import Any

from backend.inspection import STATES
from backend.language import capital


LIMIT = 20  # In seconds. What takes longer is named as such.
HIDDEN = "(…)"
MAIL = re.compile(r"[\w.+%-]+@[\w-]+(\.[\w-]+)+")
# A password in an address, which may hold an "@" itself, what follows the name of the server in one (the addresses of messengers are secrets), and a home folder.
IN_ADDRESS = re.compile(r"(?<=://)[^/\s]+@")
BEHIND_ADDRESS = re.compile(r"(\bhttps?://(?:[^/\s]+@)?[^/\s'\")]+/)[^\s'\")]+")
HOME = re.compile(r"(/(?:home[\w-]*|users?|people)/)[^/\s'\":]+", re.I)
# An account in front of a server: "root@gpu01". What Lustre writes so ("10.0.0.1@o2ib") is the address of one.
AT_SERVER = re.compile(r"(?<![\w.+%-])(?!\d+(?:\.\d+){3}@)[\w.+%-]+@(?=[\w\[])")
# What opens a door by itself.
KEY = re.compile(r"\b(authorization:\s*(?:\w+\s+)?|bearer\s+(?!token\b|auth)|(?:password|passwd|pwd|secret|token|api[_-]?key|community)\s*=\s*)[^\s'\",;&(][^\s'\",;&]*", re.I)
# A word that can be an account, and the name of a unit of systemd, which can hold one: "jupyter-kim.service", "home-kim.mount".
WORD = re.compile(r"[A-Za-z0-9_](?:[\w.-]*[A-Za-z0-9_-])?", re.A)
UNIT = re.compile(r"[\w.@:\\-]+\.(?:service|scope|slice|socket|timer|path|target|mount|automount)\b", re.A)
PIECE = re.compile(r"[A-Za-z0-9_]+")
# Why a node gets no jobs. Slurm writes behind it who said so: "[alice@2026-12-24T10:00:00]". A name out of a directory can have blanks.
REASON = re.compile(r"(사유: )(.+)", re.S)
SET_BY = re.compile(r"\s*\[[^\[\]]+@[^\[\]\s]*\]")
# What Slurm itself says there. Everything else was written by somebody, and may well be a name and a phone number.
WORDS_OF_SLURM = re.compile(
    r"(?:(?:, | : )?(?:not responding|node unexpectedly rebooted|low (?:cpus|sockets?|tmpdisk|realmemory|socket\*core(?:\*thread)? count)(?: \(reported:\d+ < [\d.]+(?:% of configured:\d+)?\))?"
    r"|gres/[\w:.-]+ count (?:reported lower than configured|too low) \(\d+ < \d+\)|(?:prolog|epilog) error|kill task failed|batch job complete failure|(?:resume|suspend)timeout reached"
    r"|reboot (?:asap|issued|requested|complete|timed out)))+", re.I,
)

Line = tuple[str, "str | list[str]"]  # A name, and one sentence or several. Each is put into the language of the reader by itself.
Part = tuple[str, list[Line]]


# ---------------------------------------------------------------------------
# What may be told of the settings
# ---------------------------------------------------------------------------


def used(value: Any) -> str:
    return "사용함" if value else "사용 안 함"


def count(value: Any) -> str:
    return str(len(value)) if isinstance(value, (list, dict)) else "0"


# Every setting of D-aquila stands here, and a new one has to be decided (tests/test_support.py). None: nothing of it is told.
SETTINGS: dict[str, tuple[str, Callable[[Any], str]] | None] = {
    "prometheus": None,  # Its address stands under the connections.
    "prometheus_read_url": None,
    "job_policy": ("작업 제출 기능", lambda value: used(value.get("enabled"))),
    "access_model": None,  # People.
    "job_templates": ("작업 템플릿", count),
    "approvals": None,  # People, and their jobs.
    "facility_layout": ("그려 둔 랙", lambda value: count(value.get("racks"))),
    "alert_channels": None,  # Passwords, people and secret addresses. Which ways are in use is told by the caller.
    "admin_lifecycle": None,
    "ondemand_url": ("Open OnDemand", used),
    "site": None,
    "storage_arrays": ("더한 저장소 장비", count),
    "unwatched": ("지켜보지 않는 서버", count),
    "troubles_cleared": None,  # Who did it.
    "storage_limits": ("알림 기준이 따로 있는 저장 공간", count),
    "gear": ("더한 스위치와 전원 장치", count),
    "services": ("지켜보는 서비스", count),
    "kubernetes": ("지켜보는 쿠버네티스", count),
    "tasks": ("지켜보는 정기 작업", count),
    "planned_work": ("점검 일정", count),
    "server_notes": None,  # People, and how to reach them.
    "readers": ("숫자를 읽는 다른 프로그램", count),
    "screens": ("벽에 거는 TV", count),
    "report": None,  # The customer and the people who get it.
    "clusters": ("소식을 받는 클러스터", count),
    "centers": ("소식을 보내는 곳", count),
    "installation": None,
    "restored": ("사본으로 되살린 설정", lambda value: "있음" if value else "없음"),
}
CHATS = {"telegram_chats", "next_chats", "chats"}  # Everywhere else an id was made by D-aquila. Here it is the way to a person.
# Here people type nothing but names and places of servers, or choose from a list.
NO_SECRET = {"admin_lifecycle", "facility_layout", "job_policy", "prometheus", "restored", "storage_limits", "unwatched"}
CHOSEN = {"enabled_events", "known_problems", "urgent_only", "language", "permissions", "when", "id", "kind", "maker", "model", "partition", "memory", "time", "begin", "end", "last", "repeat", "calm", "way", "groups"}


def settings(config: Mapping[str, Any]) -> list[Line]:
    return [(kind[0], kind[1](config[key])) for key, kind in SETTINGS.items() if kind and key in config]


def typed(config: Mapping[str, Any], usual: Mapping[str, Any]) -> set[str]:
    """What people wrote into the settings and nobody else has to read. usual: the settings of a new installation. Nobody typed those,
    and words such as "gpu" are among them."""

    def leaves(value: Any, chosen: set[str] = CHOSEN) -> Iterator[str]:
        if isinstance(value, str):
            yield value
        elif isinstance(value, Mapping):
            for name, one in value.items():
                if name not in chosen:
                    yield from leaves(one, CHOSEN - {"id"} if name in CHATS else CHOSEN)
        elif isinstance(value, (list, tuple, set, frozenset)):
            for one in value:
                yield from leaves(one, chosen)

    def words(settings: Mapping[str, Any]) -> set[str]:
        return {word for key, value in settings.items() if key not in NO_SECRET for word in leaves(value)}

    return words(config) - words(usual)


def reason_to_tell(said: str) -> str:
    said = SET_BY.sub("", said).strip()
    return said if WORDS_OF_SLURM.fullmatch(said) else "(적어 둔 이유는 뺐습니다)"


def cleaner(secrets: Iterable[str], keep: Iterable[str] = (), people: Iterable[str] = (), units: Iterable[str] = ()) -> Callable[[str], str]:
    """secrets: what must not be in the text wherever it comes from. keep: names and addresses of servers, which are no secret here even where somebody typed them.
    people: accounts. There can be thousands of them. units: services of the servers. What stands in front of the @ in "postgresql@15-main" is a program."""
    kept, programs = {name.lower() for name in keep}, {unit.partition("@")[0] for unit in units if "@" in unit}
    # A short or a plain word such as "true" stands in other places as well, and there is nothing to learn from it.
    words = sorted({word for word in map(str.strip, secrets) if len(word) >= 3 and word.lower() not in kept and word.lower() not in {"true", "false", "none", "root"}}, key=len, reverse=True)
    pattern = re.compile("|".join(rf"(?<![A-Za-z0-9_-]){re.escape(word)}(?![A-Za-z0-9_-])" for word in words)) if words else None
    # Out of a directory they may come as "CAMPUS\kim" or "kim@campus.example".
    names = {name for one in people for name in (one, one.rpartition("\\")[2].partition("@")[0]) if len(name) > 1 and name.lower() not in kept | {"root"}}
    nameless = lambda found: HIDDEN if found[0] in names else found[0]  # noqa: E731
    account = lambda found: found[0] if found[0].partition("@")[0] in programs else f"{HIDDEN}@"  # noqa: E731
    mail = lambda found: found[0] if found[0].partition("@")[0] in programs and UNIT.fullmatch(found[0]) else HIDDEN  # noqa: E731

    def clean(text: str) -> str:
        text = REASON.sub(lambda found: found[1] + reason_to_tell(found[2]), text)
        text = pattern.sub(HIDDEN, text) if pattern else text
        text = KEY.sub(rf"\1{HIDDEN}", IN_ADDRESS.sub(f"{HIDDEN}@", BEHIND_ADDRESS.sub(rf"\1{HIDDEN}", text)))
        text = HOME.sub(rf"\1{HIDDEN}", AT_SERVER.sub(account, MAIL.sub(mail, text)))
        return WORD.sub(nameless, UNIT.sub(lambda unit: PIECE.sub(nameless, unit[0]), text)) if names else text

    return clean


# ---------------------------------------------------------------------------
# What went wrong since the start
# ---------------------------------------------------------------------------


class Heard(logging.Handler):
    """The warnings and errors of D-aquila itself, each one once. Only the sentence of the program and the place in it are kept: what it was
    about (a person, an answer of a server) stands in the log, and stays there."""

    MOST = 60

    def __init__(self) -> None:
        super().__init__(logging.WARNING)
        self.rows: dict[str, list[Any]] = {}  # sentence -> how often, when last

    def listen(self) -> None:
        log = logging.getLogger("uvicorn.error")  # Its settings are read when the server starts, and that throws out whoever listened before.
        if self not in log.handlers:
            log.addHandler(self)

    def emit(self, record: logging.LogRecord) -> None:
        said = " ".join(re.sub(r"%[sdr]", "…", record.msg).split()) if isinstance(record.msg, str) else type(record.msg).__name__
        if record.exc_info and record.exc_info[1]:
            steps = [f"{step.filename.replace(chr(92), '/').rsplit('/', 1)[-1]}:{step.lineno} {step.name}" for step in traceback.extract_tb(record.exc_info[2])[-4:]]
            said = f"{said} [{type(record.exc_info[1]).__name__}: {' > '.join(steps)}]"
        times = self.rows.pop(said, [0, 0.0])[0]
        self.rows[said] = [times + 1, record.created]
        while len(self.rows) > self.MOST:
            del self.rows[next(iter(self.rows))]

    def lines(self, when: Callable[[float], str]) -> list[Line]:
        return [(when(last), f"{said} ({times}x)" if times > 1 else said) for said, (times, last) in reversed([*self.rows.items()])]


HEARD = Heard()


# ---------------------------------------------------------------------------
# Asking, and the whole text
# ---------------------------------------------------------------------------


class Asked:
    """Several questions at once, and only so long. One that hangs is not asked again before it has ended."""

    def __init__(self) -> None:
        self.under_way: dict[str, threading.Thread] = {}

    def __call__(self, questions: Mapping[str, Callable[[], Any]], limit: float = LIMIT) -> dict[str, Any]:
        """Name -> the answer. What is missing did not come in time, and an exception is the answer where the question failed."""
        answers: dict[str, Any] = {}

        def ask(name: str, question: Callable[[], Any]) -> None:
            try:
                answers[name] = question()
            except Exception as exc:  # noqa: BLE001 - the others are worth having all the same.
                answers[name] = exc

        end = time.monotonic() + limit
        for name, question in questions.items():
            if name in self.under_way and self.under_way[name].is_alive():
                continue
            self.under_way[name] = threading.Thread(target=ask, args=(name, question), name=f"support {name}", daemon=True)
            self.under_way[name].start()
        for thread in self.under_way.values():
            thread.join(max(0.0, end - time.monotonic()))
        return dict(answers)


def inspected(report: Mapping[str, Any]) -> list[Line]:
    """What the inspection found, as the page of it says it."""
    found: list[Line] = []
    for row in (row for group in report["groups"] for row in group["rows"]):
        found.append((row["name"], [STATES[row["state"]], *(["|", *row["says"]] if row["says"] else [])]))
        found += [("", ["-", one["title"], *(["|", one["detail"]] if one["detail"] else [])]) for one in row["wrong"]]
        if row["state"] == "unknown" and row["needs"]:
            found.append(("", ["-", row["needs"]]))
    return found


ABOUT = (
    "이 파일에는 서버의 이름과 주소가 들어 있습니다. 비밀번호, 계정 이름, 메일 주소, 서버의 로그는 넣지 않았습니다.",
    "읽어 보고, 넘기고 싶지 않은 것이 있으면 지운 뒤 보내세요. D-aquila는 이 파일을 아무 데도 보내지 않습니다.",
)


def text(parts: Iterable[Part], late: Iterable[str], clean: Callable[[str], str], say: Callable[[str], str]) -> str:
    """say puts one text into the language of the reader."""
    def told(name: str, value: str | list[str]) -> str:
        said = " ".join(say(clean(one)) for one in ([value] if isinstance(value, str) else value))
        known = say(name)  # The name of a file or a program stays as it is.
        return f"{known if known == name else capital(known)}: {said}" if name else f"  {said}"

    lines = [say("D-aquila 문의용 파일"), "", *map(say, ABOUT)]
    for title, rows in parts:
        lines += ["", f"== {say(title)}", *(told(name, value) for name, value in rows)]
    if missing := list(late):
        lines += ["", say("시간 안에 답이 오지 않아 빠진 것") + ": " + ", ".join(map(say, missing))]
    return "\n".join(lines) + "\n"
