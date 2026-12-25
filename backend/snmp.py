"""Asks switches, UPS and the power strips of racks over SNMP, versions 1, 2c and 3. It only reads: nothing here can set anything.

This is the protocol as far as reading needs it, so that D-aquila needs no other program and no library, also at a site without
Internet. Every answer comes from the network, and the programs that write them come from many makers. So nothing in it is taken
for granted: what does not fit raises Broken, and no answer can keep a question busy for ever.

RFC 3416 has the questions, RFC 3414 the accounts of version 3, RFC 7860 their longer checksums, RFC 3826 the encryption (AES).
Of version 3 nobody has to know which checksum and which encryption a device uses. find_account() tries them.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import selectors
import socket
import struct
import time
from collections.abc import Callable, Iterable, Iterator
from functools import lru_cache
from itertools import product
from typing import Any, NamedTuple


PORT = 161
MOST_BYTES = 65507  # What fits into one answer.
ROWS = (25, 8, 2, 0)  # So many rows are asked for at once, and fewer when the answer is too large for the device or for the way. Zero: one by one.
MOST_ROWS = 50_000  # No table that anybody needs here is longer.
TIMEOUT, TRIES = 2.0, 3
PATIENCE = 60.0  # So many seconds one look at a device may take, however slowly it answers.


class Trouble(Exception):
    """No answer that helps."""


class Silent(Trouble):
    """Nobody answered. With a wrong community most devices say nothing either."""


class Closed(Silent):
    """The device is on, but nobody listens at this port."""


class Refused(Trouble):
    """The device does not take the account. The text says what is wrong: "user", "password", "privacy" or "level"."""


class Broken(Trouble):
    """What came back is no SNMP."""


class Account(NamedTuple):
    """Versions 1 and 2c have one word, the community. Version 3 has a user, and a password each for the checksum and for the encryption."""

    version: str = "2c"
    community: str = ""
    user: str = ""
    password: str = ""
    secret: str = ""  # The password for the encryption.
    checksum: str = ""  # One of CHECKSUMS.
    cipher: str = ""  # One of CIPHERS.

    def __repr__(self) -> str:
        """Without the words that nobody may read. An account gets into errors and logs by accident."""
        return f"Account(version={self.version!r}, user={self.user!r}, checksum={self.checksum!r}, cipher={self.cipher!r})"


# ---------------------------------------------------------------------------
# How the values are written (BER)
# ---------------------------------------------------------------------------

INTEGER, TEXT, NULL, OID, SEQUENCE = 0x02, 0x04, 0x05, 0x06, 0x30
IP, COUNTER, GAUGE, TICKS, OPAQUE, COUNTER64, UNSIGNED = 0x40, 0x41, 0x42, 0x43, 0x44, 0x46, 0x47
GET, GET_NEXT, ANSWER, GET_BULK, REPORT = 0xA0, 0xA1, 0xA2, 0xA5, 0xA8
FLOAT = b"\x9f\x78\x04"  # How a number with a comma stands in OPAQUE.


def pack(tag: int, content: bytes) -> bytes:
    size = len(content)
    if size < 128:
        return bytes((tag, size)) + content
    raw = size.to_bytes((size.bit_length() + 7) // 8, "big")
    return bytes((tag, 0x80 | len(raw))) + raw + content


def number(value: int) -> bytes:
    return pack(INTEGER, value.to_bytes(value.bit_length() // 8 + 1, "big", signed=True))


@lru_cache(maxsize=4096)
def oid_bytes(oid: str) -> bytes:
    first, second, *rest = map(int, oid.split("."))
    found = bytearray()
    for part in (first * 40 + second, *rest):
        digits = [part & 0x7F]
        while part := part >> 7:
            digits.append(0x80 | part & 0x7F)
        found += bytes(reversed(digits))
    return bytes(found)


def oid_text(raw: bytes) -> str:
    if not raw or raw[-1] & 0x80 or len(raw) > 512:
        raise Broken("a number of an object that has no end")
    parts, part = [], 0
    for byte in raw:
        part = part << 7 | byte & 0x7F
        if not byte & 0x80:
            parts.append(part)
            part = 0
    first = min(parts[0] // 40, 2)
    return ".".join(map(str, (first, parts[0] - 40 * first, *parts[1:])))


class Reader:
    """Goes through an answer. It keeps the whole of it, because the checksum is made over everything."""

    def __init__(self, data: bytes, at: int = 0, end: int | None = None) -> None:
        self.data, self.at, self.end = data, at, len(data) if end is None else end

    def next(self) -> tuple[int, int, int]:
        """What comes next: its kind, and from where to where its content goes."""
        data, at, end = self.data, self.at, self.end
        if at + 2 > end:
            raise Broken("the answer ends too early")
        tag, size, at = data[at], data[at + 1], at + 2
        if size & 0x80:
            count = size & 0x7F
            if not 0 < count <= 4 or at + count > end:
                raise Broken("a length that nobody can read")
            size, at = int.from_bytes(data[at:at + count], "big"), at + count
        if at + size > end:
            raise Broken("the answer ends too early")
        self.at = at + size
        return tag, at, self.at

    def of(self, wanted: int) -> bytes:
        tag, start, end = self.next()
        if tag != wanted:
            raise Broken(f"kind {tag:#x} where {wanted:#x} belongs")
        return self.data[start:end]

    def inside(self, *wanted: int) -> Reader:
        tag, start, end = self.next()
        if tag not in wanted:
            raise Broken(f"kind {tag:#x} where {wanted[0]:#x} belongs")
        return Reader(self.data, start, end)

    def whole(self) -> int:
        raw = self.of(INTEGER)
        if not 0 < len(raw) <= 9:
            raise Broken("a number that is too long")
        return int.from_bytes(raw, "big", signed=True)

    def more(self) -> bool:
        return self.at < self.end


def value_of(tag: int, raw: bytes) -> Any:
    """None: the device has no such value."""
    if len(raw) > 9 and tag in {INTEGER, COUNTER, GAUGE, TICKS, COUNTER64, UNSIGNED}:
        return None  # No number of SNMP is that long, and nobody could calculate with it.
    if tag == INTEGER:
        return int.from_bytes(raw, "big", signed=True)
    if tag in {COUNTER, GAUGE, TICKS, COUNTER64, UNSIGNED}:
        return int.from_bytes(raw, "big")  # Never below zero, also where a device forgot the zero in front.
    if tag == TEXT:
        return raw[:1024]  # No name is that long. A device that fills all of its answers would fill the memory of this server.
    if tag == OID:
        return oid_text(raw) if raw else "0.0"
    if tag == IP:
        return ".".join(map(str, raw[:16]))
    if tag == OPAQUE:
        return struct.unpack(">f", raw[3:])[0] if raw[:3] == FLOAT and len(raw) == 7 else raw[:1024]
    return None


class Answer(NamedTuple):
    kind: int
    request: int
    status: int
    index: int
    values: list[tuple[str, Any]]


def read_answer(reader: Reader) -> Answer:
    tag, start, end = reader.next()
    inner = Reader(reader.data, start, end)
    request, status, index = inner.whole(), inner.whole(), inner.whole()
    rows, values = inner.inside(SEQUENCE), []
    while rows.more():
        row = rows.inside(SEQUENCE)
        name = oid_text(row.of(OID))
        kind, start, end = row.next()
        values.append((name, value_of(kind, row.data[start:end])))
    return Answer(tag, request, status, index, values)


def question(kind: int, request: int, oids: Iterable[str], rows: int = 0) -> bytes:
    names = b"".join(pack(SEQUENCE, pack(OID, oid_bytes(oid)) + b"\x05\x00") for oid in oids)
    return pack(kind, number(request) + number(0) + number(rows) + pack(SEQUENCE, names))


# ---------------------------------------------------------------------------
# Version 3: checksums and encryption
# ---------------------------------------------------------------------------

CHECKSUMS = {"SHA": ("sha1", 12), "SHA-256": ("sha256", 24), "SHA-512": ("sha512", 48), "MD5": ("md5", 12), "SHA-384": ("sha384", 32), "SHA-224": ("sha224", 16)}
# How long the key is. For the longer ones there is no standard, and two ways to stretch a checksum that is too short: "-C" is the one of Cisco.
CIPHERS = {"AES": 16, "AES-256": 32, "AES-256-C": 32, "AES-192": 24, "AES-192-C": 24}


@lru_cache(maxsize=4096)
def key_of(checksum: str, password: bytes, engine: bytes) -> bytes:
    """The password as this one device knows it. It takes a megabyte of work on purpose, so that nobody guesses passwords quickly."""
    if not password:
        raise Refused("password")
    name = CHECKSUMS[checksum][0]
    first = hashlib.new(name, (password * (1048576 // len(password) + 1))[:1048576]).digest()
    return hashlib.new(name, first + engine + first).digest()


def cipher_key(account: Account, engine: bytes) -> bytes:
    size, name = CIPHERS[account.cipher], CHECKSUMS[account.checksum][0]
    key = part = key_of(account.checksum, account.secret.encode(), engine)
    while len(key) < size:
        part = key_of(account.checksum, part, engine) if account.cipher.endswith("-C") else hashlib.new(name, key).digest()
        key += part
    return key[:size]


def _tables() -> tuple[bytes, tuple[list[int], ...]]:
    """The tables of AES, made as its standard (FIPS 197) defines them."""
    box, p, q = bytearray(256), 1, 1
    while True:
        p = (p ^ p << 1 ^ (0x11B if p & 0x80 else 0)) & 0xFF  # Times three, in a field with 256 numbers.
        q ^= q << 1
        q ^= q << 2
        q = (q ^ q << 4) & 0xFF
        q ^= 0x09 if q & 0x80 else 0  # Divided by three.
        box[p] = 0x63 ^ q ^ (q << 1 | q >> 7) & 0xFF ^ (q << 2 | q >> 6) & 0xFF ^ (q << 3 | q >> 5) & 0xFF ^ (q << 4 | q >> 4) & 0xFF
        if p == 1:
            break
    box[0] = 0x63
    first = []
    for value in box:
        twice = (value << 1 ^ (0x11B if value & 0x80 else 0)) & 0xFF
        first.append(twice << 24 | value << 16 | value << 8 | twice ^ value)
    return bytes(box), tuple([word >> turn | word << 32 - turn & 0xFFFFFFFF for word in first] if turn else first for turn in (0, 8, 16, 24))


BOX, (T0, T1, T2, T3) = _tables()


@lru_cache(maxsize=512)
def round_keys(key: bytes) -> tuple[int, ...]:
    size, words, turn = len(key) // 4, list(struct.unpack(f">{len(key) // 4}I", key)), 1

    def swapped(word: int) -> int:
        return BOX[word >> 24] << 24 | BOX[word >> 16 & 255] << 16 | BOX[word >> 8 & 255] << 8 | BOX[word & 255]

    for at in range(size, 4 * (size + 7)):
        word = words[-1]
        if at % size == 0:
            word = swapped(word << 8 & 0xFFFFFFFF | word >> 24) ^ turn << 24
            turn = turn << 1 ^ (0x11B if turn & 0x80 else 0)
        elif size == 8 and at % size == 4:
            word = swapped(word)
        words.append(words[at - size] ^ word)
    return tuple(words)


def aes(keys: tuple[int, ...], block: bytes) -> bytes:
    """One block of AES. The way back is not needed: both directions of CFB use this one."""
    a, b, c, d = (word ^ key for word, key in zip(struct.unpack(">4I", block), keys))
    for at in range(4, len(keys) - 4, 4):
        a, b, c, d = (
            T0[a >> 24] ^ T1[b >> 16 & 255] ^ T2[c >> 8 & 255] ^ T3[d & 255] ^ keys[at],
            T0[b >> 24] ^ T1[c >> 16 & 255] ^ T2[d >> 8 & 255] ^ T3[a & 255] ^ keys[at + 1],
            T0[c >> 24] ^ T1[d >> 16 & 255] ^ T2[a >> 8 & 255] ^ T3[b & 255] ^ keys[at + 2],
            T0[d >> 24] ^ T1[a >> 16 & 255] ^ T2[b >> 8 & 255] ^ T3[c & 255] ^ keys[at + 3],
        )
    last = ((a, b, c, d), (b, c, d, a), (c, d, a, b), (d, a, b, c))
    return struct.pack(">4I", *(
        (BOX[one >> 24] << 24 | BOX[two >> 16 & 255] << 16 | BOX[three >> 8 & 255] << 8 | BOX[four & 255]) ^ key
        for (one, two, three, four), key in zip(last, keys[-4:])
    ))


def cfb(key: bytes, start: bytes, text: bytes, opening: bool = False) -> bytes:
    keys, found, before = round_keys(key), bytearray(), start
    for at in range(0, len(text), 16):
        part = text[at:at + 16]
        mask = aes(keys, before)[:len(part)]
        done = (int.from_bytes(part, "big") ^ int.from_bytes(mask, "big")).to_bytes(len(part), "big")
        found += done
        before = part if opening else done
    return bytes(found)


class Engine:
    """What a device of version 3 says about itself: its number, how often it was started, and its own clock. A message with a wrong time counts as an old one that somebody sends again."""

    def __init__(self, name: bytes, boots: int, seconds: int) -> None:
        self.name, self.boots, self.seconds, self.heard = name, boots, seconds, time.monotonic()

    def now(self) -> int:
        return self.seconds + int(time.monotonic() - self.heard)


CHECKED, SECRET, TELL_ME = 1, 2, 4  # The flags of a message.
REPORTS = {
    "1.3.6.1.6.3.15.1.1.1": "level", "1.3.6.1.6.3.15.1.1.2": "time", "1.3.6.1.6.3.15.1.1.3": "user",
    "1.3.6.1.6.3.15.1.1.4": "engine", "1.3.6.1.6.3.15.1.1.5": "password", "1.3.6.1.6.3.15.1.1.6": "privacy",
}
ENGINES: dict[tuple[str, str], Engine] = {}  # By address and user. So a device is not asked for its number before every look.
SMALLER: dict[str, tuple[int, float]] = {}  # By address, which of ROWS it can do, and when that was found out.
ONCE_MORE = object()


def where(address: str) -> tuple[str, int]:
    """ "sw01", "192.0.2.5", "192.0.2.5:1161", "[2001:db8::5]:1161" """
    match = re.fullmatch(r"\[([^\]]+)\](?::(\d{1,5}))?|([^:]+):(\d{1,5})", address)
    if not match:
        return address, PORT
    return match[1] or match[3], int(match[2] or match[4] or PORT)


# ---------------------------------------------------------------------------
# One device
# ---------------------------------------------------------------------------

NO_SUCH_NAME, TOO_BIG = 2, 1
NOT_ALLOWED = {6, 16}  # noAccess, authorizationError


class Session:
    """Asks one device. Not for two threads at once."""

    def __init__(self, address: str, account: Account, timeout: float = TIMEOUT, tries: int = TRIES, patience: float = PATIENCE) -> None:
        self.address, self.account, self.timeout, self.tries = address, account, timeout, tries
        self.until = time.monotonic() + patience
        self.request = secrets.randbelow(2**30)
        self.packets = 0
        self.answers, self.slowest = 0, 0.0
        try:
            places = socket.getaddrinfo(*where(address), type=socket.SOCK_DGRAM)
        except (OSError, UnicodeError) as exc:
            raise Silent("the name is not known") from exc
        why: OSError | None = None
        for family, kind, protocol, _, place in places:
            try:
                self.socket = socket.socket(family, kind, protocol)
            except OSError as exc:  # The system was started without IPv6.
                why = exc
                continue
            try:
                self.socket.connect(place)
                return
            except OSError as exc:  # No way there with IPv6, for example.
                self.socket.close()
                why = exc
        raise Silent(str(why)) from why

    def __enter__(self) -> Session:
        return self

    def __exit__(self, *_: object) -> None:
        self.socket.close()

    def _ask(self, packet: bytes, understand: Callable[[bytes], Any], tries: int = 0) -> Any:
        """Send it until something comes back that understand() takes. It says None to what belongs to another question."""
        # Whoever answered five times in a moment says nothing now because it does not want to.
        timeout, began = self.timeout if self.answers < 5 else min(self.timeout, max(1.0, 4 * self.slowest)), time.monotonic()
        for turn in range(tries or self.tries):
            until = min(time.monotonic() + timeout * (turn + 1), self.until)
            try:
                self.socket.send(packet)
                self.packets += 1
                while (left := until - time.monotonic()) > 0:
                    self.socket.settimeout(left)
                    try:
                        found = understand(self.socket.recv(65535))
                    except Broken:
                        continue  # Anybody can send something here. The right answer may still come.
                    if found is not None:
                        self.answers, self.slowest = self.answers + 1, max(self.slowest, time.monotonic() - began)
                        return found
            except TimeoutError:
                pass
            except ConnectionError as exc:
                raise Closed("nobody listens there") from exc
            except OSError as exc:
                raise Silent(str(exc)) from exc
        raise Silent("no answer in time")

    # Versions 1 and 2c.

    def _plain(self, body: bytes, request: int, tries: int) -> Answer:
        version = 0 if self.account.version == "1" else 1

        def understand(data: bytes) -> Answer | None:
            reader = Reader(data).inside(SEQUENCE)
            if reader.whole() != version:
                return None
            reader.of(TEXT)
            answer = read_answer(reader)
            return answer if answer.kind == ANSWER and answer.request == request else None

        return self._ask(pack(SEQUENCE, number(version) + pack(TEXT, self.account.community.encode()) + body), understand, tries)

    # Version 3.

    def _wrapped(self, body: bytes, request: int, engine: Engine, flags: int) -> bytes:
        account, secret = self.account, b""
        user = account.user.encode() if engine.name else b""
        body = pack(SEQUENCE, pack(TEXT, engine.name) + pack(TEXT, b"") + body)
        boots, now = engine.boots, engine.now()
        if flags & SECRET:
            secret = secrets.token_bytes(8)
            body = pack(TEXT, cfb(cipher_key(account, engine.name), struct.pack(">II", boots & 0xFFFFFFFF, now & 0xFFFFFFFF) + secret, body))
        blank = bytes(CHECKSUMS[account.checksum][1]) if flags & CHECKED else b""
        about = pack(TEXT, engine.name) + number(boots) + number(now) + pack(TEXT, user) + pack(TEXT, blank) + pack(TEXT, secret)
        head = number(request) + number(MOST_BYTES) + pack(TEXT, bytes((flags | TELL_ME,))) + number(3)
        packet = pack(SEQUENCE, number(3) + pack(SEQUENCE, head) + pack(TEXT, pack(SEQUENCE, about)) + body)
        if blank:
            at = len(packet) - len(body) - len(pack(TEXT, secret)) - len(blank)
            packet = packet[:at] + self._checksum(engine, packet) + packet[at + len(blank):]
        return packet

    def _checksum(self, engine: Engine, packet: bytes) -> bytes:
        name, size = CHECKSUMS[self.account.checksum]
        return hmac.new(key_of(self.account.checksum, self.account.password.encode(), engine.name), packet, name).digest()[:size]

    def _unwrapped(self, data: bytes, request: int, engine: Engine) -> tuple[Answer, Engine, bool] | None:
        """The answer, what the device says about itself, and whether the checksum shows that it is the device."""
        reader = Reader(data).inside(SEQUENCE)
        if reader.whole() != 3:
            return None
        head = reader.inside(SEQUENCE)
        if head.whole() != request:
            return None
        head.whole()
        flags = (head.of(TEXT) or b"\0")[0]
        about = reader.inside(TEXT).inside(SEQUENCE)
        name, boots, seconds = about.of(TEXT), about.whole(), about.whole()
        about.of(TEXT)
        tag, start, end = about.next()
        secret = about.of(TEXT)
        theirs, checked = Engine(name, boots, seconds), False
        if flags & CHECKED:
            if not self.account.checksum or not engine.name or name != engine.name:
                return None
            blank = data[:start] + bytes(end - start) + data[end:]
            if not hmac.compare_digest(self._checksum(engine, blank), data[start:end]):
                return None
            checked = True
        if flags & SECRET:
            if not checked or not self.account.cipher or len(secret) != 8:
                return None
            opened = cfb(cipher_key(self.account, name), struct.pack(">II", boots & 0xFFFFFFFF, seconds & 0xFFFFFFFF) + secret, reader.of(TEXT), opening=True)
            reader = Reader(opened)
        inner = reader.inside(SEQUENCE)
        inner.of(TEXT)
        inner.of(TEXT)
        return read_answer(inner), theirs, checked

    def _engine(self, tries: int) -> Engine:
        """The number of the device. Everybody may ask for it, and the device tells its time as well."""
        request, nobody = self._next(), Engine(b"", 0, 0)

        def understand(data: bytes) -> Engine | None:
            found = self._unwrapped(data, request, nobody)
            return found[1] if found and found[1].name else None

        return self._ask(self._wrapped(question(GET, request, ()), request, nobody, 0), understand, tries)

    def _secured(self, body: bytes, request: int, tries: int) -> Answer:
        account, place = self.account, (self.address, self.account.user)
        flags = (CHECKED if account.checksum else 0) | (SECRET if account.checksum and account.cipher else 0)
        for turn in range(3):
            engine = ENGINES.get(place) or self._engine(tries)
            number_ = request if not turn else self._next()

            def understand(data: bytes) -> Any:
                found = self._unwrapped(data, number_, engine)
                if not found:
                    return None
                answer, theirs, checked = found
                if answer.kind == REPORT:
                    said = next((REPORTS[name.rsplit(".", 1)[0]] for name, _ in answer.values if name.rsplit(".", 1)[0] in REPORTS), "")
                    if said == "engine" or said == "time" and (checked or not flags):
                        ENGINES[place] = theirs  # It was started again, or it is another device now.
                        return ONCE_MORE
                    if said == "time":  # Without a checksum anybody can say so. A second look at its clock is fine, more is not.
                        ENGINES.pop(place, None)
                        return ONCE_MORE
                    raise Refused(said or "level")
                if answer.kind != ANSWER or answer.request != request or flags & CHECKED and not checked:
                    return None
                if checked and (theirs.boots, theirs.seconds) < (engine.boots, engine.now() - 150):
                    return None  # Somebody sends an old answer again.
                ENGINES[place] = theirs
                return answer

            try:
                found = self._ask(self._wrapped(body, number_, engine, flags), understand, tries)
            except Silent:  # Perhaps it is another device now, or its clock began anew, and it does not say so. The next question asks for both.
                ENGINES.pop(place, None)
                raise
            if found is not ONCE_MORE:
                return found
        raise Refused("level")

    # The questions.

    def _next(self) -> int:
        self.request = (self.request + 1) % 2**31
        return self.request

    def ask(self, kind: int, oids: Iterable[str], rows: int = 0, tries: int = 0) -> Answer:
        if time.monotonic() >= self.until:
            raise Silent("it takes too long")
        request = self._next()
        body = question(kind, request, oids, rows)
        return (self._secured if self.account.version == "3" else self._plain)(body, request, tries)

    def get(self, *oids: str) -> dict[str, Any]:
        """The values of these objects. Those that the device does not have are left out."""
        found: dict[str, Any] = {}
        waiting = [list(oids[at:at + 20]) for at in range(0, len(oids), 20)]
        while waiting:
            several = waiting.pop()
            if not several:
                continue
            answer = self.ask(GET, several)
            if answer.status in NOT_ALLOWED:
                raise Refused("level")
            if answer.status == TOO_BIG and len(several) > 1:
                waiting += [several[:len(several) // 2], several[len(several) // 2:]]
            elif answer.status and len(several) > 1:
                # Version 1 refuses the whole question because of one object. Its place in the list counts from one.
                at = answer.index - 1
                waiting += [several[:at] + several[at + 1:]] if 0 <= at < len(several) else [[one] for one in several]
            elif not answer.status:
                found.update((name, value) for name, value in answer.values if value is not None and name in several)
        return found

    def walk(self, base: str, most: int = MOST_ROWS) -> Iterator[tuple[str, Any]]:
        """Everything below an object: the rest of its number, and the value."""
        name, inside, seen = base, f"{base}.", set()
        while len(seen) < most:
            for row, value in self._some_more(name):
                if not row.startswith(inside) or row in seen:  # The end, or a device that goes round in a circle. Some do not keep the order.
                    return
                seen.add(row)
                name = row
                if value is not None:
                    yield row[len(inside):], value

    def _some_more(self, name: str) -> list[tuple[str, Any]]:
        """What comes after an object. Version 1 and some old cards only know how to tell one at a time."""
        last = len(ROWS) - 1
        known, since = SMALLER.get(self.address, (0, 0.0))
        first = last if self.account.version == "1" else known if time.monotonic() - since < 3600 else 0  # Perhaps it was only busy for a moment.
        for step in range(first, last + 1):
            try:
                answer = self.ask(GET_BULK, (name,), ROWS[step], 0 if self.packets < 3 else 2) if ROWS[step] else self.ask(GET_NEXT, (name,))
            except Silent as exc:
                # Large answers come in several pieces, and some networks lose those.
                if step == last or isinstance(exc, Closed) or time.monotonic() >= self.until:
                    raise
                continue
            if answer.status in NOT_ALLOWED:
                raise Refused("level")
            if answer.status and step < last:
                continue
            if step > first and not answer.status and not self._only_late(name, ROWS[first]):  # It is remembered only where it helped. A device that says nothing at all has another reason.
                SMALLER[self.address] = step, time.monotonic()
            return answer.values if not answer.status and answer.values else [("0.0", None)]
        return [("0.0", None)]

    def _only_late(self, name: str, rows: int) -> bool:
        """Whether the larger question gets an answer now. Then the network was interrupted for a moment, or the device had to collect this table first."""
        try:
            return not self.ask(GET_BULK, (name,), rows, 1).status
        except Silent:
            return False

    def column(self, base: str, most: int = MOST_ROWS) -> dict[str, Any]:
        """One column of a table, by the number of the row."""
        return dict(self.walk(base, most))


# ---------------------------------------------------------------------------
# Which account it is
# ---------------------------------------------------------------------------

UPTIME = "1.3.6.1.2.1.1.3.0"
WHAT = "1.3.6.1.2.1.1.2.0"


def who_answers(addresses: Iterable[str], community: str = "", wait: float = 2.0) -> list[str]:
    """Asks many IPv4 addresses at once and tells which of them answer. Without a community they are asked for what version 3 tells everybody."""
    wanted, request = list(dict.fromkeys(addresses)), secrets.randbelow(2**30)
    if community:
        packets = [pack(SEQUENCE, number(version) + pack(TEXT, community.encode()) + question(GET, request, (UPTIME,))) for version in (1, 0)]
    else:
        asker = object.__new__(Session)
        asker.account = Account("3")
        packets = [asker._wrapped(question(GET, request, ()), request, Engine(b"", 0, 0), 0)] * 2
    found: set[str] = set()
    # The system looks for an address that nobody has for three seconds, and keeps the packet for that long. A socket has room for about a hundred.
    sockets = [socket.socket(socket.AF_INET, socket.SOCK_DGRAM) for _ in range(0, len(wanted) or 1, 32)]

    def listen(until: float) -> None:
        while (left := until - time.monotonic()) > 0:
            for key, _ in ready.select(left):
                try:
                    data, place = key.fileobj.recvfrom(65535)
                    Reader(data).inside(SEQUENCE)
                    found.add(place[0])
                except (Broken, OSError):  # On Windows "nobody listens there" of one address ends the question to another one.
                    continue

    with selectors.DefaultSelector() as ready:
        for asking in sockets:
            asking.setblocking(False)
            ready.register(asking, selectors.EVENT_READ)
        for packet in packets:  # Version 1 comes second, for the old ones that say nothing to a newer question.
            for at, address in enumerate(wanted):
                if address not in found:
                    try:
                        sockets[at // 32].sendto(packet, (address, PORT))
                    except OSError:
                        continue
                    listen(time.monotonic() + 0.002)  # Not all at the same time. The network has to find each of them first.
            listen(time.monotonic() + wait)
    for asking in sockets:
        asking.close()
    return [address for address in wanted if address in found]


def works(address: str, account: Account, timeout: float, tries: int = 1) -> bool:
    """Whether the device tells something to this account. Refused and Silent say why not."""
    with Session(address, account, timeout, tries) as session:
        answer = session.ask(GET, (UPTIME, WHAT), tries=tries)
        if answer.status in NOT_ALLOWED:
            raise Refused("level")
        return not answer.status and any(value is not None for _, value in answer.values)


def find_account(address: str, community: str = "", user: str = "", password: str = "", secret: str = "", timeout: float = TIMEOUT) -> Account:
    """The account with everything that nobody should have to know: the version, the checksum and the encryption. Raises Trouble."""
    if not user:
        try:
            works(address, Account("2c", community), timeout, 2)
            return Account("2c", community)
        except Closed:
            raise
        except Silent:
            pass
        works(address, Account("1", community), timeout, 2)
        return Account("1", community)
    with Session(address, Account("3", user=user), timeout, 2) as session:
        session._engine(2)  # Silent, when nobody speaks version 3 there.
    if not password:
        works(address, Account("3", user=user), timeout, 2)
        return Account("3", user=user)
    why: Trouble | None = None
    rounds = (timeout, timeout / 2)  # Some devices say nothing to a wrong checksum or encryption. A lost packet looks the same, so all have a second chance.
    for wait, checksum in product(rounds, CHECKSUMS):
        plain = Account("3", "", user, password, "", checksum)
        try:
            works(address, plain, wait)
        except Refused as exc:
            if str(exc) == "user":
                raise
            if str(exc) == "password":
                why = why or exc
                continue
            # The device wants an encrypted question. Some look at that first, and only then at the checksum.
        except Silent:
            continue
        if not secret:
            works(address, plain, timeout, 2)
            return plain
        said = ""
        for limit, cipher in product(rounds, CIPHERS):
            whole = plain._replace(secret=secret, cipher=cipher)
            try:
                works(address, whole, limit)
                return whole  # Whatever it answered, it could read the question.
            except (Refused, Silent) as exc:
                said = str(exc)
                if said in {"password", "level"}:  # No other encryption would help.
                    break
        if said == "password":
            why = why or Refused(said)
            continue
        try:
            works(address, plain, timeout, 2)
        except Trouble as exc:
            raise Refused("level" if said == "level" else "privacy") from exc
        return plain  # The secret is wrong, or its encryption is one that D-aquila does not know (DES). The checksum alone keeps the passwords secret.
    raise why or Refused("password")
