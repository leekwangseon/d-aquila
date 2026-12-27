"""Several clusters on one screen: every D-aquila (a site) sends a short summary to another one (the center) once a minute.

The site opens the connection, the center never does. So a cluster behind a firewall only needs a way out to one address.
A summary is signed with a key that both know from the connection code. Nobody on the way learns the key, can change
a summary, or send an old one again.

What is in a summary comes from d_aquila.py. The alarm about a cluster that went silent is in alerts.py.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import http.client
import ipaddress
import json
import logging
import os
import re
import secrets
import socket
import sqlite3
import ssl
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Iterable
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit

from backend import alerts, metrics_history


log = logging.getLogger("uvicorn.error")

EVERY = 60
# A summary that is older than this says nothing about now.
OLD = 180
# When another installation comes with the same code: is it a second one, or the server that was set up again?
REPLACED_AFTER = 600
MOST_BYTES = 64 * 1024
MOST_CLUSTERS, MOST_CENTERS = 100, 5
MOST_PROBLEMS, MOST_STORAGE = 50, 40
MOST_KEYS = 1000
FORM = 1
PATH = "/api/clusters/news"
TIMEOUT = 15


class Trouble(Exception):
    """Something did not work. The text is the reason, for the person who reads the screen.

    `final`: the center itself said no, so trying again changes nothing."""

    def __init__(self, text: str, final: bool = False) -> None:
        super().__init__(text)
        self.final = final


# ---------------------------------------------------------------------------
# Addresses
# ---------------------------------------------------------------------------


MOST_ADDRESS = 100


def tidy_address(text: str) -> str:
    """The address of a D-aquila, from whatever somebody typed or copied out of a browser."""
    text = text.strip()
    try:
        parts = urlsplit(text if "://" in text else f"http://{text}")
        host, port = (parts.hostname or "").encode("idna").decode("ascii"), parts.port
        if parts.scheme not in {"http", "https"} or not re.fullmatch(r"[\w.:-]+", host, re.A) or parts.username is not None:
            raise ValueError
        path = quote(re.sub(r"/(index\.html)?$", "", parts.path), safe="/%")
    except ValueError:
        raise Trouble("주소를 알아볼 수 없습니다. 예: http://192.0.2.10:8000") from None
    address = f"{parts.scheme}://{f'[{host}]' if ':' in host else host}{f':{port}' if port else ''}{path}"
    if len(address) > MOST_ADDRESS:
        raise Trouble("주소가 너무 깁니다.")
    return address


def host_of(address: str) -> str:
    return urlsplit(address).hostname or ""


def is_loopback(address: str) -> bool:
    host = host_of(address)
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return host == "localhost" or host.endswith(".localhost")


def open_to_readers(address: str) -> bool:
    """Whether the summaries go through the internet as plain text. Asks for the address of a name, which can take a while."""
    host = host_of(address)
    if address.startswith("https:") or is_loopback(address):
        return False
    try:
        return ipaddress.ip_address(host).is_global
    except ValueError:
        pass
    try:
        return any(ipaddress.ip_address(row[4][0].split("%")[0]).is_global for row in socket.getaddrinfo(host, None))
    except (OSError, ValueError):
        return False


# ---------------------------------------------------------------------------
# The connection code
# ---------------------------------------------------------------------------


MARK = "AQUILA1"


def new_id() -> str:
    return secrets.token_hex(8)


def new_key() -> str:
    return secrets.token_hex(32)


def make_code(address: str, cluster: str, key: str) -> str:
    """One word of capital letters and digits, because messengers change much else. At most 239 of them."""
    body = bytes.fromhex(cluster) + bytes.fromhex(key) + address.encode("ascii")
    whole = bytes([len(body)]) + body
    return MARK + base64.b32encode(whole + hashlib.sha256(whole).digest()[:4]).decode("ascii").rstrip("=")


def read_code(text: str) -> dict[str, str]:
    """The address, the id and the key out of a code. Line breaks in it and words around it do no harm."""
    _, mark, code = re.sub(r"[^A-Z0-9]", "", text.upper()).partition(MARK)
    if not mark:
        raise Trouble("연결 코드가 아닙니다. 중앙의 D-aquila에서 만든, AQUILA1로 시작하는 한 줄을 붙여 넣으세요.")
    broken = Trouble("코드가 온전하지 않습니다. 중앙에서 코드를 처음부터 끝까지 다시 복사하세요.")
    try:
        size = 1 + base64.b32decode(code[:8])[0] + 4
        code = code[:-(-size * 8 // 5)]
        whole = base64.b32decode(code + "=" * (-len(code) % 8))
        if len(whole) != size or not hmac.compare_digest(hashlib.sha256(whole[:-4]).digest()[:4], whole[-4:]):
            raise broken
        return {"id": whole[1:9].hex(), "key": whole[9:41].hex(), "address": tidy_address(whole[41:-4].decode("ascii"))}
    except (ValueError, IndexError):
        raise broken from None


# ---------------------------------------------------------------------------
# Signing
# ---------------------------------------------------------------------------


ID_HEADER, NUMBER_HEADER, SIGNATURE_HEADER = "X-Aquila-Cluster", "X-Aquila-Number", "X-Aquila-Signature"
# JavaScript, JSON and SQLite all hold a number up to here.
MOST_NUMBER = 2**53 - 1


def signature(key: str, what: str, number: int, body: bytes) -> str:
    """`what` is "news" or "answer", so that nobody can send one back as the other."""
    return hmac.new(bytes.fromhex(key), f"{what} {number}\n".encode("ascii") + body, hashlib.sha256).hexdigest()


def well_formed(cluster: str, number: str, signed: str) -> bool:
    return bool(re.fullmatch(r"[0-9a-f]{16}", cluster) and re.fullmatch(r"[0-9]{1,16}", number, re.A) and 0 < int(number) <= MOST_NUMBER and re.fullmatch(r"[0-9a-f]{64}", signed))


NOBODY = new_key()


def is_signed(key: str | None, number: int, body: bytes, signed: str) -> bool:
    """An unknown id costs as much time as a wrong signature, so that nobody can find out which ids there are."""
    right = hmac.compare_digest(signature(key or NOBODY, "news", number, body), signed)
    return right and key is not None


# ---------------------------------------------------------------------------
# The summary
# ---------------------------------------------------------------------------


COUNT, SHARE, BYTES = (0, 100_000_000, True), (0, 100, False), (0, 2**63, True)
GROUPS: dict[str, dict[str, tuple[float, float, bool]]] = {
    "nodes": {"all": COUNT, "usable": COUNT, "busy": COUNT, "idle": COUNT, "drained": COUNT, "down": COUNT},
    "servers": {"all": COUNT, "up": COUNT, "unknown": COUNT},
    "cpu": {"percent": SHARE, "all": COUNT, "used": COUNT},
    "gpu": {"percent": SHARE, "all": COUNT, "used": COUNT},
    "memory": {"percent": SHARE, "total_bytes": BYTES},
    "jobs": {"running": COUNT, "waiting": COUNT},
    "disks": {"all": COUNT, "failed": COUNT, "warn": COUNT},
    "parts": {"all": COUNT, "failed": COUNT, "warn": COUNT},
}
HEAT = (-50, 300, False)
WATTS = (0, 1e9, False)
TIME = (0, 1e11, False)


def number_in(value: Any, limits: tuple[float, float, bool]) -> float | int | None:
    low, high, whole = limits
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not low <= value <= high:
        return None
    return int(value) if whole else round(float(value), 3)


def text_in(value: Any, most: int) -> str:
    """One line without characters that nobody can see, which could turn the text around them."""
    if not isinstance(value, str):
        return ""
    return "".join(letter for letter in " ".join(value[:most * 4].split()) if letter.isprintable())[:most]


def rows_in(value: Any, most: int) -> list[dict[str, Any]]:
    return [row for row in value[:most] if isinstance(row, dict)] if isinstance(value, list) else []


def web_address_in(value: Any) -> str:
    try:
        return tidy_address(value) if isinstance(value, str) and re.match(r"https?://", value) else ""
    except Trouble:
        return ""


def checked(data: Any) -> dict[str, Any]:
    """What is right in a summary. The site can send anything: whatever is unknown, too long or impossible is left out."""
    data = data if isinstance(data, dict) else {}
    found: dict[str, Any] = {
        "form": number_in(data.get("form"), (1, 1000, True)) or 0,
        "installation": text_in(data.get("installation"), 64),
        "name": text_in(data.get("name"), 80),
        "time": number_in(data.get("time"), TIME),
        "zone": text_in(data.get("zone"), 40),
        "build": text_in(data.get("build"), 40),
        "version": text_in(data.get("version"), 80),
        "page": web_address_in(data.get("page")),
    }
    for name, fields in GROUPS.items():
        group = data.get(name) if isinstance(data.get(name), dict) else {}
        values = {field: number_in(group.get(field), limits) for field, limits in fields.items()}
        found[name] = {field: value for field, value in values.items() if value is not None}
    hottest = data.get("hottest") if isinstance(data.get("hottest"), dict) else {}
    celsius = number_in(hottest.get("celsius"), HEAT)
    found["hottest"] = {} if celsius is None else {"celsius": celsius, "server": text_in(hottest.get("server"), 80)}
    found["watts"] = number_in(data.get("watts"), WATTS)
    storage = [{"name": text_in(row.get("name"), 80), "percent": number_in(row.get("percent"), SHARE), "total_bytes": number_in(row.get("total_bytes"), BYTES), **{"limit": limit for limit in [number_in(row.get("limit"), (0, 100, True))] if limit is not None}} for row in rows_in(data.get("storage"), MOST_STORAGE)]  # limit: from where on it is too full there. Older ones do not say it.
    found["storage"] = [row for row in storage if row["name"] and row["percent"] is not None]
    problems = [
        {"kind": text_in(row.get("kind"), 40), "key": text_in(row.get("key"), 200), "title": text_in(row.get("title"), 200), "detail": text_in(row.get("detail"), 500), "since": number_in(row.get("since"), TIME), **({"cared": row["cared"]} if isinstance(row.get("cared"), bool) else {})}
        for row in rows_in(data.get("problems"), MOST_PROBLEMS)
    ]
    found["problems"] = [row for row in problems if re.fullmatch(r"[a-z]+(\.[a-z_]+)+", row["kind"]) and row["key"] and row["title"]]
    # The keys of those that found no room. Only when everything is named, one that is missing is over.
    more, sent = data.get("more"), data.get("problems")
    if isinstance(more, list) and len(more) <= MOST_KEYS and all(isinstance(key, str) and 0 < len(key) <= 200 for key in more) and isinstance(sent, list) and len(found["problems"]) == len(sent):
        found["more"] = more
    found["problems_all"] = max(number_in(data.get("problems_all"), COUNT) or 0, len(once(found["problems"])))
    return {name: value for name, value in found.items() if value not in (None, "", {})}


def once(problems: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """A disk that showed signs and then failed is one problem for people."""
    return [problem for _key, problem in alerts.without_milder((problem["key"], problem) for problem in problems)]


def in_bytes(summary: dict[str, Any]) -> bytes:
    """The summary as it is sent. Names and reasons can be long, so the last problems stay behind when there is no room."""
    problems, summary = list(summary.get("problems") or []), dict(summary)
    more, room = summary.pop("more", None), min(len(problems), MOST_PROBLEMS)
    while True:
        rest = {} if more is None else {"more": [*(problem["key"] for problem in problems[room:]), *more]}
        body = json.dumps({**summary, **rest, "problems": problems[:room]}, ensure_ascii=False, separators=(",", ":")).encode("utf-8", "replace")
        if len(body) <= MOST_BYTES or not room and more is None:
            return body
        if room <= 5 and more is not None:  # Even the keys are too many.
            more, room = None, min(len(problems), MOST_PROBLEMS) + 5
        room = max(room - 5, 0)


def level_of(problem: dict[str, Any]) -> str:
    """What is urgent here is urgent there."""
    return "bad" if alerts.is_urgent(problem["key"]) else "warn"


def curve_of(summary: dict[str, Any]) -> dict[str, float]:
    """The numbers of a summary that get a curve."""
    values = {
        **{name: (summary.get(name) or {}).get("percent") for name in ("cpu", "gpu", "memory")},
        **{name: (summary.get("jobs") or {}).get(name) for name in ("running", "waiting")},
        "watts": summary.get("watts"),
    }
    return {name: value for name, value in values.items() if value is not None}


CURVES = ("cpu", "gpu", "memory", "running", "waiting", "watts")
SPANS = {24: 900, 168: 7200}  # Hours of a curve -> seconds between its points.


def grid(hours: int, now: float) -> tuple[int, int, int]:
    """Where a curve begins, the seconds between two points, and how many there are. The last point is not over yet."""
    step = SPANS[hours]
    count = hours * 3600 // step
    return int(now) // step * step - (count - 1) * step, step, count


# ---------------------------------------------------------------------------
# What the settings file holds
# ---------------------------------------------------------------------------


def kept_rows(rows: Any) -> list[dict[str, Any]]:
    """The rows of the settings file that can be used. Somebody may have written into it."""
    return [
        {**row, "name": text_in(row.get("name"), 80) or row["id"]} for row in rows if isinstance(row, dict) and re.fullmatch(r"[0-9a-f]{16}", str(row.get("id"))) and re.fullmatch(r"[0-9a-f]{64}", str(row.get("key"))) and isinstance(row.get("address"), str)
    ] if isinstance(rows, list) else []


# ---------------------------------------------------------------------------
# The center
# ---------------------------------------------------------------------------


class Book:
    """The last summary of every cluster, and a week of a few numbers. The keys are not in here but in the settings file.

    What counts is in memory. A disk that is full must not make a cluster look silent.
    """

    WEEK = 7 * 86400

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.Lock()
        self._db: sqlite3.Connection | None = None
        self._last: dict[str, dict[str, Any]] | None = None
        self._taken: dict[str, float] = {}  # When the last news of each came, on a clock that nobody can set.
        self._pieces: dict[str, tuple[int, dict[str, list[float]]]] = {}
        self._cleaned = 0.0
        self._reported = False

    def _open(self) -> sqlite3.Connection:
        if self._db is None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            os.close(os.open(self.path, os.O_WRONLY | os.O_CREAT, 0o600))  # Other people have accounts on this server.
            db = sqlite3.connect(self.path, check_same_thread=False, timeout=10)
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA synchronous=NORMAL")
            db.execute("CREATE TABLE IF NOT EXISTS last (id TEXT PRIMARY KEY, data TEXT NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS curve (id TEXT, t INTEGER, data TEXT NOT NULL, PRIMARY KEY (id, t))")
            db.commit()
            self._db = db
        return self._db

    def _trouble(self) -> None:
        if not self._reported:
            log.exception("Could not write down what the other clusters say")
        self._reported = True

    def _known(self) -> dict[str, dict[str, Any]]:
        if self._last is None:
            self._last = {}
            try:
                self._last.update({cluster: json.loads(text) for cluster, text in self._open().execute("SELECT id, data FROM last")})
            except (OSError, ValueError, sqlite3.Error):
                self._trouble()
        return self._last

    def last(self, cluster: str) -> dict[str, Any] | None:
        """{"number", "heard", "installation", "summary"} of a cluster. None: never heard."""
        with self._lock:
            return self._known().get(cluster)

    def waited(self, cluster: str, since: float) -> float:
        """For how long nothing came from a cluster while this center was listening, which it does since then."""
        return time.monotonic() - self._taken.get(cluster, since)

    def receive(self, cluster: str, number: int, body: bytes, now: float) -> str:
        """Take a summary whose signature is right. Returns why not: "number" for an old one, "form", or "other" for a second installation."""
        with self._lock:
            before = self._known().get(cluster)
            if before and number <= before["number"]:
                return "number"
            try:
                summary = checked(json.loads(body))
            except (ValueError, RecursionError):
                return "form"
            installation = summary.pop("installation", "")
            if not summary["form"] or not installation:
                return "form"
            if before and before["installation"] not in ("", installation) and now - before["heard"] < REPLACED_AFTER:
                return "other"
            self._known()[cluster] = {"number": number, "heard": now, "installation": installation, "summary": summary}
            self._taken[cluster] = time.monotonic()
            self._write(cluster, now)
        return ""

    def _write(self, cluster: str, now: float) -> None:
        kept = self._known()[cluster]
        start = int(now) // metrics_history.COARSE_STEP * metrics_history.COARSE_STEP
        if self._pieces.get(cluster, (0,))[0] != start:
            self._pieces[cluster] = (start, {})
        sums = self._pieces[cluster][1]
        for name, value in curve_of(kept["summary"]).items():
            total = sums.setdefault(name, [0.0, 0])
            total[0], total[1] = total[0] + value, total[1] + 1
        try:
            db = self._open()
            db.execute("INSERT OR REPLACE INTO last VALUES (?, ?)", (cluster, json.dumps(kept, ensure_ascii=False)))
            db.execute("INSERT OR REPLACE INTO curve VALUES (?, ?, ?)", (cluster, start, json.dumps({name: round(total / count, 3) for name, (total, count) in sums.items()})))
            if now - self._cleaned > 3600:
                db.execute("DELETE FROM curve WHERE t < ?", (int(now) - self.WEEK - metrics_history.COARSE_STEP,))
                self._cleaned = now
            db.commit()
            self._reported = False
        except (OSError, sqlite3.Error):
            self._trouble()

    def curves(self, hours: int, now: float) -> dict[str, dict[str, list[float | None]]]:
        """Cluster -> number -> its curve, at the points of grid(). None where nothing was heard."""
        begin, step, count = grid(hours, now)
        rows: dict[str, list[tuple[int, str]]] = {}
        with self._lock:
            try:
                for cluster, when, text in self._open().execute("SELECT id, t, data FROM curve WHERE t >= ? ORDER BY t", (begin,)):
                    rows.setdefault(cluster, []).append((when, text))
            except (OSError, sqlite3.Error):
                self._trouble()
        return {cluster: metrics_history._buckets(cells, begin, step, count) for cluster, cells in rows.items()}

    def welcome_another(self, cluster: str) -> None:
        """There is a new code, and whoever comes with it first is right."""
        with self._lock:
            kept = self._known().get(cluster)
            if kept:
                kept["installation"] = ""

    def forget(self, cluster: str) -> None:
        with self._lock:
            self._known().pop(cluster, None)
            self._pieces.pop(cluster, None)
            self._taken.pop(cluster, None)
            try:
                db = self._open()
                for table in ("last", "curve"):
                    db.execute(f"DELETE FROM {table} WHERE id = ?", (cluster,))
                db.commit()
            except (OSError, sqlite3.Error):
                self._trouble()

    def close(self) -> None:
        with self._lock:
            if self._db is not None:
                self._db.close()
                self._db = None


# ---------------------------------------------------------------------------
# The site
# ---------------------------------------------------------------------------


class StayHere(urllib.request.HTTPRedirectHandler):
    """A summary that is sent on to another address would arrive there without its content."""

    def redirect_request(self, *_: Any) -> None:
        return None


WEB = urllib.request.build_opener(StayHere)


def explain(exc: Exception, address: str) -> str:
    place = urlsplit(address).netloc
    exc = exc.reason if isinstance(exc, urllib.error.URLError) and isinstance(exc.reason, Exception) else exc
    if isinstance(exc, ssl.SSLCertVerificationError):
        return "중앙 서버의 인증서를 확인할 수 없습니다. 중앙의 D-aquila가 스스로 만든 인증서라면, 중앙에서 http://로 시작하고 :8000으로 끝나는 주소로 코드를 새로 만드세요. 아니라면 브라우저에서 경고 없이 열리는 https 주소가 필요합니다."
    if isinstance(exc, ssl.SSLError):
        return "중앙 서버와 암호화 연결을 맺지 못했습니다. 주소가 http인지 https인지 확인하세요."
    if isinstance(exc, socket.gaierror):
        return f"중앙 서버의 이름을 찾을 수 없습니다: {host_of(address)}. 주소와 DNS를 확인하세요."
    if isinstance(exc, TimeoutError) or "timed out" in str(exc):
        return f"중앙 서버({place})가 답하지 않습니다. 주소가 맞는지, 방화벽이 막고 있지 않은지 확인하세요."
    if isinstance(exc, ConnectionRefusedError):
        return f"중앙 서버({place})가 연결을 거부합니다. 그 서버의 D-aquila가 켜져 있는지, 포트가 맞는지 확인하세요."
    if isinstance(exc, http.client.HTTPException):
        return f"중앙 서버({place})가 D-aquila처럼 답하지 않습니다. 주소와 포트를 확인하세요."
    return f"중앙 서버({place})에 연결하지 못했습니다. ({' '.join(str(exc).split())[:160]})"


def explain_answer(status: int) -> str:
    if status in {301, 302, 303, 307, 308}:
        return "중앙 서버가 접속을 다른 주소로 넘깁니다. 브라우저에서 실제로 열리는 주소를 적어 중앙에서 코드를 새로 만드세요."
    if status in {401, 404, 405}:
        return "그 주소에 있는 것은 여러 클러스터 기능이 없는 예전 버전의 D-aquila이거나, 다른 프로그램입니다. 중앙을 업데이트하고 주소를 확인하세요."
    return f"중앙 서버가 오류로 답했습니다. (HTTP {status})"


REFUSALS = {
    "code": "중앙이 이 코드를 받지 않습니다. 중앙에서 이 클러스터를 지웠거나 코드를 새로 만들었습니다. 새 코드를 받아 다시 연결하세요.",
    "other": "다른 D-aquila가 이미 이 코드를 쓰고 있습니다. 코드는 클러스터마다 따로 만드세요. 서버를 새로 설치한 것이라면 중앙에서 새 코드를 만드세요.",
    "form": "이쪽에서 보낸 내용을 중앙이 알아듣지 못했습니다. 두 곳의 D-aquila를 모두 새 버전으로 업데이트하세요.",
}


def read_in_time(reply: Any, until: float) -> bytes:
    """The answer. TIMEOUT only counts from one byte to the next, so whoever sends one now and then would hold us up for days."""
    text = b""
    while len(text) < MOST_BYTES and (part := reply.read1(MOST_BYTES)):
        text += part
        if time.monotonic() > until:
            raise TimeoutError
    return text


def post(center: dict[str, Any], number: int, body: bytes) -> dict[str, Any]:
    """Send one summary and return what the center said. Raises Trouble when nobody there understood it."""
    headers = {"Content-Type": "application/json", ID_HEADER: center["id"], NUMBER_HEADER: str(number), SIGNATURE_HEADER: signature(center["key"], "news", number, body)}
    until = time.monotonic() + 2 * TIMEOUT
    try:
        request = urllib.request.Request(f"{center['address']}{PATH}", data=body, headers=headers, method="POST")
        try:
            with WEB.open(request, timeout=TIMEOUT) as reply:
                status, text, signed = reply.status, read_in_time(reply, until), reply.headers.get(SIGNATURE_HEADER)
        except urllib.error.HTTPError as exc:
            with exc:
                status, text, signed = exc.code, read_in_time(exc, until), exc.headers.get(SIGNATURE_HEADER)
    except (OSError, ValueError, http.client.HTTPException) as exc:
        raise Trouble(explain(exc, center["address"])) from exc
    try:
        answer = json.loads(text)
    except (ValueError, RecursionError):
        answer = None
    if not isinstance(answer, dict) or status not in {200, 400, 403, 409}:
        raise Trouble(explain_answer(status) if status != 200 else explain(http.client.HTTPException(), center["address"]))
    if status == 403 and answer.get("reason") == "code":  # There is no key that both know, so this one cannot be signed.
        raise Trouble(REFUSALS["code"], final=True)
    if not re.fullmatch(r"[0-9a-f]{64}", signed or "") or not hmac.compare_digest(signature(center["key"], "answer", number, text), signed):
        raise Trouble("답한 곳이 이 코드를 만든 D-aquila가 아닙니다. 주소를 확인하거나 중앙에서 코드를 새로 만드세요.")
    return answer


class Sender:
    """Sends the summary to the centers, and remembers for the settings screen how it went."""

    def __init__(self) -> None:
        self.last: dict[str, dict[str, Any]] = {}
        self._numbers: dict[str, int] = {}
        self._locks: dict[str, threading.Lock] = {}
        self._lock = threading.Lock()

    def _lock_of(self, center: str) -> threading.Lock:
        with self._lock:
            return self._locks.setdefault(center, threading.Lock())

    def busy(self, center: str) -> bool:
        return self._lock_of(center).locked()

    def send(self, center: dict[str, Any], summary: dict[str, Any]) -> dict[str, Any]:
        """Returns {"time", "ok", "final", "detail", "name", "good"}. The number of a message comes from the clock, so that nothing has to
        be remembered over a restart. Whenever the clock went back, the center tells which number it saw last."""
        body, before = in_bytes(summary), self.last.get(center["id"], {})
        result = {"ok": True, "final": False, "detail": "", "name": before.get("name", ""), "good": before.get("good")}
        with self._lock_of(center["id"]):
            try:
                for _ in range(3):
                    number = self._numbers[center["id"]] = max(self._numbers.get(center["id"], 0) + 1, int(time.time() * 1000))
                    answer = post(center, number, body)
                    seen = number_in(answer.get("number"), (0, MOST_NUMBER - 1, True))
                    if answer.get("reason") != "number" or seen is None:
                        break
                    self._numbers[center["id"]] = max(seen, number)
                if answer.get("reason") in REFUSALS:
                    raise Trouble(REFUSALS[answer["reason"]], final=True)
                if not answer.get("ok"):
                    raise Trouble(explain_answer(409))
                result["name"] = text_in(answer.get("name"), 80)
            except Trouble as exc:
                result.update(ok=False, final=exc.final, detail=str(exc))
            result["time"] = time.time()
            if result["ok"]:
                result["good"] = result["time"]
            self.last[center["id"]] = result
        return result

    def forget(self, center: str) -> None:
        with self._lock:
            for kept in (self.last, self._numbers, self._locks):
                kept.pop(center, None)


# ---------------------------------------------------------------------------
# The screen
# ---------------------------------------------------------------------------


OF_THE_SCREEN = (*GROUPS, "hottest", "watts", "storage")
# In this order they need somebody.
STATES = ("silent", "trouble", "watch", "waiting", "fine")


def card(summary: dict[str, Any], heard: float) -> dict[str, Any]:
    """What the page shows of a summary. The clock of a site can be wrong, so only how long something lasts is taken from it."""
    sent = summary.get("time") or heard
    problems = [{**problem, "level": level_of(problem), "since": round(heard - max(sent - (problem.get("since") or sent), 0), 1)} for problem in summary.get("problems") or []]
    return {
        "own_name": summary.get("name", ""), "page": summary.get("page", ""), "build": summary.get("build", ""), "version": summary.get("version", ""), "zone": summary.get("zone", ""),
        "values": {name: summary[name] for name in OF_THE_SCREEN if summary.get(name) not in (None, {}, [])},
        "problems": sorted(problems, key=lambda problem: (problem["level"] != "bad", problem["since"])),
        "problems_all": max(summary.get("problems_all") or 0, len(once(problems))),
    }


def each_once(shown: dict[str, Any]) -> dict[str, Any]:
    """The same for the page. What somebody works on is not for everybody who may look at it."""
    return {**shown, "problems": [{name: value for name, value in problem.items() if name != "cared"} for problem in once(shown["problems"])]}


def state_of(shown: dict[str, Any], heard: float | None, quiet: float | None) -> str:
    """`shown` is what card() made. Some problems may be there only as a number, because they found no room in the message. `quiet` is how long this center has waited for news. Right after its own start it knows nothing about anybody."""
    if heard is None or quiet is None:
        return "waiting"
    if quiet > OLD:
        return "silent"
    if any(problem["level"] == "bad" for problem in shown["problems"]):
        return "trouble"
    # What has just broken is no problem yet: D-aquila waits some minutes before it calls it one. But then all is not well either.
    values = shown.get("values") or {}
    broken = [(values.get(group) or {}).get(name) for group, name in (("nodes", "down"), ("disks", "failed"), ("parts", "failed"))]
    return "watch" if shown["problems_all"] or any(broken) else "fine"


def sums(rows: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """Of all clusters together. Those that are silent are left out, because their numbers are from another time."""
    found: dict[str, Any] = {}
    for row in rows:
        if row["old"]:
            continue
        for group in ("nodes", "servers", "gpu", "jobs"):
            for name, value in (row["values"].get(group) or {}).items():
                if name != "percent":
                    total = found.setdefault(group, {})
                    total[name] = total.get(name, 0) + value
        if row["values"].get("watts") is not None:
            found["watts"] = round(found.get("watts", 0) + row["values"]["watts"], 1)
    return found
