"""Asks the services that somebody put on a list whether they answer: a web page, or a port of a server.

That is done from this server, once a minute, in a thread of its own: a service that hangs must not hold up the look at the cluster.
Only http, https and plain connections are used, and nothing of an answer is kept but whether it was right and how long it took.
The end of a certificate is read along the way, also of one that somebody made himself.
"""

from __future__ import annotations

import http.client
import ipaddress
import logging
import math
import re
import socket
import ssl
import threading
import time
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timezone
from typing import Any, NamedTuple
from urllib.parse import quote, urljoin, urlsplit

from backend import reach
from backend.alerts import Findings, Problem


log = logging.getLogger("uvicorn.error")

Row = dict[str, Any]

DOWN, CERTIFICATE = "service.down", "service.certificate"
KINDS = (DOWN, CERTIFICATE)
MOST = 50
EVERY = 60
AT_ONCE = 16
# A service that did not answer is asked again after so many seconds. One lost packet is no trouble.
AGAIN = 5.0
# Seconds for one service, with every page that it sends us to. A name must be known sooner.
LIMIT, NAME_WAIT, HELLO = 10.0, 4.0, 4.0
MOST_BYTES = 256 * 1024
MOST_JUMPS = 5
# So long after a look its answer still counts. A look at all services takes about a minute at worst.
FRESH = 300.0
# When these fall silent within so many seconds, that was one thing. A look at all of them can take longer than a minute while nobody answers.
TOGETHER = 180.0
UNREACHED = {"silent", "name"}
# A port that shows no certificate is asked for one again after so many seconds, then four times as long and so on. Its program may have been about to start,
# and many programs write such a question into their log. More than once a day it is not worth that.
TLS_AGAIN = 300.0
# So many days before the end of a certificate somebody hears of it, and when it has ended. From HURRY on it is as urgent as the service itself.
STEPS = (30, 14, 7, 1, 0)
HURRY = 7
PORTS = {"http": 80, "https": 443}
SSH = 22  # It speaks first, never TLS, and writes down whoever says something strange.
# The page asks for a name and a password. So it is there.
ASKS_WHO = {401, 403}

WRONG = "주소를 읽지 못했습니다. 웹 주소는 https://로 시작하게, 다른 서비스는 서버와 포트로 적으세요. 예: https://portal.example.org 또는 ldap01:389"
OTHER_KIND = "http://나 https://로 시작하는 주소, 또는 서버와 포트만 적을 수 있습니다."
WITH_PASSWORD = "주소에 계정이나 비밀번호를 넣을 수 없습니다. 로그인 화면이 열리면 답하는 것으로 봅니다."


class Place(NamedTuple):
    kind: str  # "http", "https" or "tcp"
    host: str
    port: int
    path: str = ""


class Away(Exception):
    """Why it does not answer as it should: what explain() knows, and a number that belongs to it."""

    def __init__(self, why: str, value: int | None = None) -> None:
        super().__init__(why)
        self.why, self.value = why, value


def place_of(address: str) -> Place:
    """ValueError has the words for the form."""
    text = address.strip()
    if not text or re.search(r"[\s\x00-\x1f\x7f\\]", text):
        raise ValueError(WRONG)
    kind, mark, rest = text.partition("://")
    kind, rest = (kind.lower(), rest) if mark else ("tcp", text)
    if kind not in {*PORTS, "tcp"}:
        raise ValueError(OTHER_KIND)
    try:
        parts = urlsplit(f"{kind}://{rest}")
        port, host = parts.port, (parts.hostname or "").encode("idna").decode()
    except ValueError:  # Also a name that no name server could have.
        raise ValueError(WRONG) from None
    if "@" in parts.netloc:
        raise ValueError(WITH_PASSWORD)
    if not host or port == 0 or kind == "tcp" and (port is None or parts.path.strip("/") or parts.query):
        raise ValueError(WRONG)
    if kind == "tcp":
        return Place(kind, host, port or 0)
    asked = f"?{quote(parts.query, safe=SAFE)}" if parts.query else ""
    return Place(kind, host, port or PORTS[kind], (quote(parts.path, safe=SAFE) or "/") + asked)


SAFE = "/%:@!$&'()*+,;=~-._?"


def forbidden(address: str) -> bool:
    """Where a server in a cloud gives away its own passwords, and addresses that are nobody's."""
    known = ipaddress.ip_address(address.partition("%")[0])
    known = getattr(known, "ipv4_mapped", None) or known
    return known.is_link_local or known.is_multicast or known.is_unspecified


def is_own(address: str) -> bool:
    """Whether this server has the address itself. Nobody else can listen there."""
    try:
        with socket.socket(socket.AF_INET6 if ":" in address else socket.AF_INET, socket.SOCK_STREAM) as line:
            line.bind((address, 0))
        return True
    except OSError:
        return False


def trusting() -> ssl.SSLContext:
    """Inside a cluster most certificates were made there, and old programs know only what is forbidden elsewhere. It is asked whether they answer, not who they are."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname, context.verify_mode = False, ssl.CERT_NONE
    context.minimum_version = ssl.TLSVersion.MINIMUM_SUPPORTED
    context.set_ciphers("DEFAULT:@SECLEVEL=0")
    context.options |= getattr(ssl, "OP_LEGACY_SERVER_CONNECT", 0x4)
    return context


def end_of(certificate: bytes) -> float | None:
    """When a certificate ends. Python only reads those that it trusts, and this is the fifth thing in every one (RFC 5280)."""
    def piece(place: int) -> tuple[int, int, int]:
        """The kind of what stands there, where it begins and where it ends."""
        kind, size, place = certificate[place], certificate[place + 1], place + 2
        if size & 0x80:
            count = size & 0x7F
            size, place = int.from_bytes(certificate[place:place + count], "big"), place + count
        return kind, place, place + size

    try:
        place = piece(piece(0)[1])[1]
        kind, _, after = piece(place)
        for _ in range(4 if kind == 0xA0 else 3):  # The version, which old ones leave out, the number, the way of signing and who signed.
            place = after
            kind, _, after = piece(place)
        kind, begin, end = piece(piece(piece(place)[1])[2])
        text = certificate[begin:end].decode("ascii")
        if kind == 0x17:  # Two digits for the year.
            text = ("19" if text[:2] >= "50" else "20") + text
        return datetime.strptime(text, "%Y%m%d%H%M%SZ").replace(tzinfo=timezone.utc).timestamp()
    except (IndexError, ValueError):
        return None


CHARSET = re.compile(rb"""charset\s*=\s*["']?\s*([\w.:-]+)""", re.I)


def says(page: bytes, word: str, charset: str | None) -> bool:
    """Whether a page has this text. Many old ones name their letters only inside the page, or wrongly, or not at all."""
    inside = CHARSET.search(page[:1024])
    for name in dict.fromkeys((charset or "utf-8", inside[1].decode("ascii") if inside else "utf-8", "utf-8", "cp949")):
        try:
            if word.casefold() in page.decode(name, errors="replace").casefold():
                return True
        except (LookupError, ValueError):
            pass  # Nobody knows such letters.
    return False


class Look:
    """One look at one service."""

    def __init__(self, names: reach.Names = reach.NAMES, limit: float = LIMIT) -> None:
        self.names, self.begin = names, time.monotonic()
        self.until = self.begin + limit
        self.line: socket.socket | None = None
        self.ends: float | None = None  # When the certificate of the service ends.
        self.at = ""  # The address of the server behind the name of the service.
        self.own = False  # Whether this server has that address itself.

    def left(self) -> float:
        return max(0.05, self.until - time.monotonic())

    def connect(self, place: Place) -> socket.socket:
        try:
            found = [str(ipaddress.ip_address(place.host))]
        except ValueError:
            found = self.names.of({place.host}, min(NAME_WAIT, self.left())).get(place.host, [])
        if not found:
            raise Away("name")
        if any(map(forbidden, found)):
            raise Away("forbidden")
        if not self.at:  # Not where it sends us.
            self.at, self.own = found[0], is_own(found[0])
        why = Away("silent")
        for number, address in enumerate(found):
            try:
                line = socket.create_connection((address, place.port), timeout=self.left() / (len(found) - number))
            except ConnectionRefusedError:
                why = Away("refused", place.port)
            except OSError:
                pass
            else:
                line.settimeout(self.left())
                return line
        raise why

    def encrypt(self, line: socket.socket, host: str) -> ssl.SSLSocket:
        safe = trusting().wrap_socket(line, server_hostname=host)
        self.ends = self.ends or end_of(safe.getpeercert(True) or b"")  # The first one is the one of this service.
        return safe

    def ask(self, place: Place, word: str) -> str:
        """Asks for one page. Returns where it sends us, or "" when all is well."""
        self.line = self.connect(place)
        if place.kind == "https":
            try:
                self.line = self.encrypt(self.line, place.host)
            except (ssl.SSLError, OSError, ValueError) as exc:
                raise Away("slow" if isinstance(exc, TimeoutError) else "encryption") from None
        host = f"[{place.host}]" if ":" in place.host else place.host
        web = http.client.HTTPConnection(place.host, place.port, timeout=self.left())
        web.sock = self.line
        with closing(web):
            to = self.page_of(web, place, host, word)
        return to and urljoin(f"{place.kind}://{host}:{place.port}{place.path}", to)

    def page_of(self, web: http.client.HTTPConnection, place: Place, host: str, word: str) -> str:
        web.request("GET", place.path, headers={
            "Host": host if place.port == PORTS[place.kind] else f"{host}:{place.port}", "User-Agent": "D-aquila", "Accept": "*/*", "Accept-Encoding": "identity", "Connection": "close",
        })
        answer = web.getresponse()
        if answer.status in {301, 302, 303, 307, 308} and (to := answer.headers.get("Location")):
            # http.client takes every byte for a letter. Most programs mean UTF-8, and what is something else goes back as it came.
            try:
                return to.encode("latin-1").decode("utf-8")
            except UnicodeError:
                return quote(to, safe=f"{SAFE}#[]", encoding="latin-1", errors="replace")
        if answer.status >= 400 and answer.status not in ASKS_WHO:
            raise Away("status", answer.status)
        if word:
            try:
                page = answer.read(MOST_BYTES)
            except http.client.IncompleteRead as exc:
                page = exc.partial
            if time.monotonic() >= self.until - 0.1:
                raise Away("slow")
            if not says(page, word, answer.headers.get_content_charset()):
                raise Away("word")
        return ""

    def web(self, address: str, word: str) -> None:
        for _ in range(MOST_JUMPS + 1):
            try:
                place = place_of(address)
            except ValueError:
                raise Away("elsewhere") from None
            if place.kind == "tcp":
                raise Away("elsewhere")
            address = self.ask(place, word)
            self.close()
            if not address:
                return
        raise Away("jumps")

    def close(self) -> None:
        if self.line:
            self.line.close()
            self.line = None

    def hang_up(self) -> None:
        """Ends what waits for one letter after the other of an answer that never ends."""
        line = self.line
        if line:
            try:
                line.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass


def look(address: str, word: str = "", names: reach.Names = reach.NAMES, limit: float = LIMIT, try_tls: bool = True) -> Row:
    """why: "" when it answers, or else what explain() knows. ms: how long it took. ends: when its certificate ends, where it showed one. at: the address of its server. tried: a port was asked whether it speaks TLS."""
    one, why, value, ms, tried = Look(names, limit), "", None, None, False
    bell = threading.Timer(limit, one.hang_up)
    bell.daemon = True
    bell.start()
    try:
        place = place_of(address)
        if place.kind == "tcp":
            one.line = one.connect(place)
            ms = 1000 * (time.monotonic() - one.begin)
            if try_tls and place.port != SSH:
                tried = True
                try:
                    one.line.settimeout(HELLO)
                    one.line = one.encrypt(one.line, place.host)
                except (OSError, ValueError):
                    pass  # It speaks something else, or not yet. That is no trouble.
        else:
            one.web(address, word)
            ms = 1000 * (time.monotonic() - one.begin)
    except Away as exc:
        why, value = exc.why, exc.value
    except (OSError, http.client.HTTPException, LookupError, ValueError):
        why = "slow" if time.monotonic() >= one.until - 0.1 else "broken"
    finally:
        bell.cancel()
        one.close()
    return {"why": why, "value": value, "ms": None if ms is None else round(ms, 1), "ends": one.ends, "at": one.at, "own": one.own, "tried": tried}


def explain(why: str, value: int | None) -> str:
    """What was seen, and what that mostly means. Everybody may read it, so it has nothing of the address."""
    if why == "status":
        return f"접속은 되지만 화면 대신 오류 {value}번이 옵니다. 서비스 프로그램에 문제가 있거나 주소가 바뀌었을 수 있습니다."
    if why == "refused":
        return f"서버는 켜져 있지만 {value}번 포트를 받는 프로그램이 없습니다. 서비스가 멈췄거나 방화벽에서 막혔을 수 있습니다."
    return WHY.get(why, "")


WHY = {
    "name": "서버의 이름으로 IP 주소를 찾지 못했습니다. 이름을 잘못 적었거나, 이름을 알려 주는 DNS 서버가 답하지 않는 것입니다.",
    "silent": "답이 없습니다. 서버가 꺼졌거나, 네트워크가 끊겼거나, 방화벽에서 막혔을 수 있습니다.",
    "slow": f"접속은 되지만 {int(LIMIT)}초 안에 답이 오지 않습니다. 서비스 프로그램이 멈췄거나 너무 바쁠 수 있습니다.",
    "broken": "접속은 되지만 답이 도중에 끊기거나 알아볼 수 없습니다. 주소와 포트가 맞는지 확인하세요.",
    "encryption": "접속은 되지만 암호화된 연결을 맺지 못했습니다. https가 맞는지, 서버의 인증서가 제대로 설정되어 있는지 확인하세요.",
    "word": "화면은 열리지만 있어야 할 글이 없습니다. 오류 화면이나 다른 화면이 나오는지 직접 열어 보세요.",
    "elsewhere": "다른 종류의 주소로 보내서 따라가지 않았습니다. 화면을 직접 열어 어디로 가는지 확인하세요.",
    "jumps": "계속 다른 주소로 보내서 화면이 끝내 열리지 않습니다. 서비스의 주소 설정을 확인하세요.",
    "forbidden": "확인할 수 없는 주소입니다. 서버의 이름이나 IP 주소를 적으세요.",
}


# ---------------------------------------------------------------------------
# All of them, once a minute
# ---------------------------------------------------------------------------


class Services:
    """What is known of every service on the list: {"id", "name", "address", "word", "minutes", "urgent", "certificate"}.

    alone: the ids of those that people were told of already. How long something lasts is counted with seconds that nobody puts right (clock):
    after a start the clock of a server can be hours off.
    """

    def __init__(self, asked: Callable[[], list[Row]], names: reach.Names = reach.NAMES, wait: float = AGAIN, alone: Callable[[], Iterable[str]] = tuple) -> None:
        self.asked, self.names, self.wait, self.alone = asked, names, wait, alone
        self.clock: Callable[[], float] = time.monotonic
        self.known: dict[str, Row] = {}
        self.ended = time.monotonic()  # When the last look at all of them came to its end.

    def age(self) -> float:
        return time.monotonic() - self.ended

    def ask(self, row: Row) -> Row:
        try:
            before = self._of(row)
            return look(row["address"], row.get("word") or "", self.names, try_tls=before.get("ends") is not None or self.clock() >= before.get("again", -math.inf))
        except Exception:  # noqa: BLE001 - one strange service must not end the look at all the others.
            log.exception("Could not look at a service")
            return {}

    def _of(self, row: Row) -> Row:
        """What is known of it. With another address it is another service."""
        known = self.known.get(row["id"]) or {}
        return known if known.get("about") == (row["address"], row.get("word") or "") else {}

    def take(self, row: Row, answer: Row, now: float) -> None:
        if not answer:
            return
        before, tick, why = self._of(row), self.clock(), answer["why"]
        known = {**before, **answer, "about": (row["address"], row.get("word") or ""), "looked": now, "seen": tick, "ends": answer["ends"] or before.get("ends")}
        known["began"] = before["began"] if before.get("why") else tick  # Of the trouble, when there is one.
        if why in UNREACHED:
            known["fell"] = tick if before.get("fell") is None else before["fell"]
        else:
            known.update(fell=None, heard=tick)
        if not answer.get("at"):  # Its name is not known at the moment. It is still the same server.
            known.update(at=before.get("at") or "", own=bool(answer["own"] or before.get("own")))
        if answer["tried"] and not answer["ends"]:
            tries = before.get("tries", 0)
            known.update(tries=tries + 1, again=tick + min(86400.0, TLS_AGAIN * 4 ** min(tries, 9)))
        self.known[row["id"]] = known

    def round(self) -> None:
        rows = self.asked()
        self.known = {row["id"]: self.known[row["id"]] for row in rows if row["id"] in self.known}
        if not rows:
            return
        with ThreadPoolExecutor(max_workers=AT_ONCE, thread_name_prefix="service") as pool:
            answers = list(pool.map(self.ask, rows))
            again = [place for place, answer in enumerate(answers) if answer.get("why")]
            if again:
                time.sleep(self.wait)
                for place, answer in zip(again, list(pool.map(self.ask, [rows[place] for place in again]))):
                    answers[place] = answer
        now = time.time()
        for row, answer in zip(rows, answers):
            self.take(row, answer, now)

    def work(self) -> None:
        while True:
            begin = time.monotonic()
            try:
                self.round()
            except Exception:  # noqa: BLE001 - the next look may work.
                log.exception("Could not look at the services")
            else:
                self.ended = time.monotonic()
            time.sleep(max(5.0, EVERY - (time.monotonic() - begin)))

    def start(self) -> None:
        threading.Thread(target=self.work, name="services", daemon=True).start()

    def rows(self, now: float) -> list[Row]:
        """state: "ok", "bad", or "new" when nobody has looked, or not for long. away: for how many seconds it is bad. lost, fell: see _cut_off()."""
        found, tick = [], self.clock()
        for row in self.asked():
            known = self._of(row)
            fresh = "why" in known and tick - known["seen"] < FRESH
            why = known["why"] if fresh else ""
            away = tick - known["began"] if why else None
            found.append(({
                **row, "state": "new" if not fresh else "bad" if why else "ok", "why": why, "said": explain(why, known.get("value")) if why else "", "since": now - away if why else None, "away": away,
                "ms": known.get("ms") if fresh else None, "looked": known.get("looked"), "until": known.get("ends"), "own": bool(known.get("own")), "lost": False, "fell": None,
            }, known))
        self._cut_off([(row, known) for row, known in found if row["state"] != "new" and not row["own"]], tick)
        return [row for row, _known in found]

    def _cut_off(self, others: list[tuple[Row, Row]], tick: float) -> None:
        """Marks the services on other servers as lost when not one of them can be reached and they went together. Then this server is mostly the one that has no network.
        fell: for how many seconds that is so, for those that went then. One server that is off is none of that, whatever names it has, and neither is
        the last service that stops while another one has been away for weeks."""
        if any(row["why"] not in UNREACHED for row, _known in others):
            return
        heard, told = max((known["heard"] for _row, known in others if "heard" in known), default=-math.inf), set(self.alone())
        # What was silent from the start on may have been so for long. When people know of it already, it was.
        fell = [(row, known) for row, known in others if known["fell"] >= heard - TOGETHER and ("heard" in known or row["id"] not in told)]
        if len({known["at"] or place_of(row["address"]).host for row, known in fell}) > 1:
            for row, _known in others:
                row["lost"] = True
            for row, known in fell:
                row["fell"] = tick - known["fell"]


def key_of(row: Row, urgent: bool | None = None) -> str:
    return row["id"] if (row["urgent"] if urgent is None else urgent) else f"{row['id']} weak"


def judge(rows: list[Row], known: Iterable[str], now: float, day: Callable[[float], str], own_port: int = 0) -> Findings:
    """known: the keys of the problems that are remembered. day: how to write a date. own_port: where D-aquila shows its own certificate, which is looked after already."""
    found, every = Findings(), {f"{DOWN}:every", f"{DOWN}:every weak"}
    others, fell = [row for row in rows if not row["own"]], [row for row in rows if row["fell"] is not None]
    if fell:
        place = "every" if any(row["urgent"] for row in fell) else "every weak"
        found.gone |= every - {f"{DOWN}:{place}"}
        if any(row["fell"] >= 60 * row["minutes"] for row in fell):
            found.bad.append(Problem(
                DOWN, place, "지켜보는 서비스가 모두 응답하지 않음", "D-aquila 서버에서 아무 서비스에도 닿지 않습니다. 이 서버의 네트워크와 DNS 설정부터 확인하세요.", now - max(row["fell"] for row in fell),
            ))
    elif any(row["state"] != "new" and row["why"] not in UNREACHED for row in others):
        found.good |= every
    elif all(row["state"] != "new" for row in others):
        found.gone |= every  # Somebody changed the list, and what is left on it is not everything.
    for row in rows:
        mine = f"{DOWN}:{key_of(row)}"
        found.gone.add(f"{DOWN}:{key_of(row, not row['urgent'])}")
        if row["state"] == "ok":
            found.good.add(mine)
        elif row["state"] == "bad" and row["away"] >= 60 * row["minutes"] and not row["lost"]:
            found.bad.append(Problem(DOWN, key_of(row), f"{row['name']} 서비스 이상", row["said"], row["since"]))
        judge_certificate(row, now, day, own_port, found)
    here = {row["id"] for row in rows} | {"every"}
    found.gone |= {key for key in known if key.partition(":")[2].removesuffix(" weak") not in here}
    return found


def judge_certificate(row: Row, now: float, day: Callable[[float], str], own_port: int, found: Findings) -> None:
    both = {f"{CERTIFICATE}:{key_of(row, urgent)}" for urgent in (True, False)}
    if not row["certificate"] or row["own"] and own_port and place_of(row["address"]).port == own_port:
        found.gone |= both
        return
    if not row["until"]:
        return  # Nobody has seen it since the start.
    left = (row["until"] - now) / 86400
    step = min((days for days in STEPS if left <= days), default=None)
    if step is None:
        found.good |= both
        return
    if step <= HURRY and not row["urgent"] or step > HURRY:
        found.gone.add(f"{CERTIFICATE}:{key_of(row, True)}")
    title = f"{row['name']} 서비스 인증서 기간이 곧 끝남" if left > 0 else f"{row['name']} 서비스 인증서 기간이 끝남"
    ends = f"{day(row['until'])}에 끝났습니다." if left <= 0 else f"{day(row['until'])}에 끝납니다. {int(left)}일 남았습니다." if left >= 1 else f"{day(row['until'])}에 끝납니다. 하루가 남지 않았습니다."
    found.bad.append(Problem(CERTIFICATE, key_of(row, row["urgent"] and step <= HURRY), title, f"{ends} 기간이 끝난 인증서는 브라우저가 경고하고, 다른 프로그램은 접속을 거부할 수 있습니다.", step=step))


# ---------------------------------------------------------------------------
# What this server uses itself, to choose from
# ---------------------------------------------------------------------------

LDAP_FILES = ("/etc/sssd/sssd.conf", "/etc/openldap/ldap.conf", "/etc/ldap/ldap.conf", "/etc/nslcd.conf", "/etc/ldap.conf")
LDAP_LINE = re.compile(r"^[ \t]*(?:ldap_(?:backup_)?uri|uri)[ \t]*[= \t][ \t]*(.+)$", re.I | re.M)
LDAP_PORTS = {"ldap": 389, "ldaps": 636}


def used_here(read: Callable[[str], str]) -> list[tuple[str, str]]:
    """(name, address) of the account servers and the file servers that this server asks. read: gives the text of a file, "" where there is none.

    Clocks are not among them: a time server answers no connection, only single questions (UDP).
    """
    found = []
    for path in LDAP_FILES:
        for line in LDAP_LINE.findall(read(path)):
            for kind, host, port in re.findall(r"(ldaps?)://([\w.-]+|\[[0-9a-f:]+\])(?::(\d+))?", line, re.I):
                found.append((f"LDAP {host}", f"{host}:{port or LDAP_PORTS[kind.lower()]}"))
    for line in read("/proc/1/mounts").splitlines():
        source, _folder, kind, *_ = [*line.split(" "), "", ""]
        if kind in {"nfs", "nfs4"} and ":/" in source:
            found.append((f"NFS {source.partition(':/')[0]}", f"{source.partition(':/')[0]}:2049"))
    return list(dict.fromkeys(found))
