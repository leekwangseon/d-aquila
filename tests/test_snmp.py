"""Checks of the small SNMP client: its bytes, a device with the faults that real ones have, and version 3.

The device writes and reads its packets by itself, after the standards and not after snmp.py, so that a mistake there cannot hide. Only
the encryption is the one of snmp.py. What that has to give stands in the standards, and so do the keys.
"""

import errno
import functools
import hashlib
import hmac
import queue
import random
import secrets
import socket
import struct
import sys
import threading
import time
import traceback
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend import gear, snmp  # noqa: E402
from backend.snmp import Account, Broken, Closed, Refused, Silent  # noqa: E402


# Words that stand nowhere else, so that they are found wherever they get to.
COMMUNITY, USER, PASSWORD, SECRET = "Quince-7", "anna", "Tulip-42 x", "Lilac-99 y"

SYSTEM, TABLE = "1.3.6.1.2.1.1", "1.3.6.1.4.1.32473.1.2"  # 32473 belongs to no maker. It is there for examples (RFC 5612).
DESCR, WHAT, UPTIME, NAME = (f"{SYSTEM}.{number}.0" for number in (1, 2, 3, 5))
NAMES, COUNTERS = f"{TABLE}.1", f"{TABLE}.2"  # The two columns of the table.
PORTS = {str(97 + 5 * row): b"port %d" % row for row in range(40)}  # Few devices count from one, and from 128 on a number takes two bytes.
COUNTED = {row: 2**63 + int(row) for row in PORTS}

LIMIT = 30


def guarded(test):
    """A test that hangs fails after a while, and does not hold up all the others."""

    @functools.wraps(test)
    def run(self):
        end = queue.SimpleQueue()

        def whole_test():
            try:
                test(self)
                end.put(None)
            except BaseException as exc:  # noqa: BLE001 - it belongs to the thread that waits.
                end.put(exc)

        threading.Thread(target=whole_test, daemon=True).start()
        try:
            wrong = end.get(timeout=LIMIT)
        except queue.Empty:
            self.fail(f"still busy after {LIMIT} seconds")
        if wrong is not None:
            raise wrong

    return run


class Guarded(unittest.TestCase):
    def __init_subclass__(cls, **more):
        super().__init_subclass__(**more)
        for name in [name for name in vars(cls) if name.startswith("test_")]:
            setattr(cls, name, guarded(getattr(cls, name)))


def outcome(call):
    """What it gives or raises, and how long it took."""
    began = time.monotonic()
    try:
        found = call()
    except Exception as exc:  # noqa: BLE001 - the test looks at it.
        found = exc
    return found, time.monotonic() - began


def at_once(*calls):
    """The outcomes of several calls that spend most of their time on waiting."""
    found = [None] * len(calls)

    def run(at, call):
        found[at] = outcome(call)

    threads = [threading.Thread(target=run, args=(at, call), daemon=True) for at, call in enumerate(calls)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    return found


# ---------------------------------------------------------------------------
# Packets, written and read without snmp.py
# ---------------------------------------------------------------------------


def tlv(kind, *content):
    """One value as BER has it. A longer one says its length in two bytes, also where one would do. Many devices write it like that."""
    raw = b"".join(content)
    return bytes((kind,)) + (bytes((len(raw),)) if len(raw) < 128 else b"\x82" + len(raw).to_bytes(2, "big")) + raw


def whole(value):
    return tlv(0x02, value.to_bytes(value.bit_length() // 8 + 1, "big", signed=True))


def from_whole(raw):
    return int.from_bytes(raw, "big", signed=True)


def oid(name):
    """The number of an object. The first two parts are one, and each byte has seven bits of a part."""
    first, second, *rest = map(int, name.split(".")) if isinstance(name, str) else name
    found = b""
    for part in (first * 40 + second, *rest):
        several = [part % 128]
        while part >= 128:
            part //= 128
            several.insert(0, part % 128 + 128)
        found += bytes(several)
    return tlv(0x06, found)


def parts_of(raw):
    parts = [0]
    for byte in raw:
        parts[-1] = parts[-1] * 128 + byte % 128
        if byte < 128:
            parts.append(0)
    first = min(parts[0] // 40, 2)
    return (first, parts[0] - 40 * first, *parts[1:-1])


def parts(name):
    return tuple(map(int, name.split(".")))


def below(name, base):
    return bool(base) and name[:base.count(".") + 1] == parts(base)


def opened(raw):
    """Everything in some bytes, as pairs of kind and content. What holds others is a list again."""
    found, at = [], 0
    while at < len(raw):
        kind, size, at = raw[at], raw[at + 1], at + 2
        if size > 127:
            size, at = int.from_bytes(raw[at:at + size - 128], "big"), at + size - 128
        if at + size > len(raw):
            raise ValueError("cut off")
        found.append((kind, opened(raw[at:at + size]) if kind & 0x20 else raw[at:at + size]))
        at += size
    return found


def body(kind, request, status, index, rows):
    return tlv(kind, whole(request), whole(status), whole(index), tlv(0x30, *(tlv(0x30, oid(name), raw) for name, raw in rows)))


ROWS = {
    DESCR: tlv(0x04, b"Example switch"), WHAT: oid("1.3.6.1.4.1.32473.7"), UPTIME: tlv(0x43, b"\x01\x02\x03"), NAME: tlv(0x04, b"sw01"),
    **{f"{NAMES}.{row}": tlv(0x04, text) for row, text in PORTS.items()}, **{f"{COUNTERS}.{row}": tlv(0x46, count.to_bytes(9, "big")) for row, count in COUNTED.items()},
}


class Device:
    """A small device on this computer that knows GET, GETNEXT and GETBULK. Its switches make it as odd as real ones are."""

    community = COMMUNITY.encode()
    versions = (0, 1)  # As they stand in the packets: version 1 is 0, and version 2c is 1.
    bulk = True  # Without it, it says nothing at all to GETBULK.
    most = 10**6  # To a question for more rows it says "too big".
    arrives = 10**6  # An answer with more rows gets lost on the way.
    loses = staticmethod(lambda count: False)  # Which of the packets to it get lost, by their number.
    replies = (0,)  # By how much the request number of an answer is off. (0, 0) are two right answers, and (-1, 0) an old one before the right one.
    ahead = staticmethod(lambda answer: [])  # What else comes before an answer.
    babbles = False  # It sends nonsense without end.
    slow = 0.0
    refuses = 0  # The status of all its answers.
    places = True  # In version 1 it has to say which object of a question is the wrong one. Some do not.
    mute = ""  # Below this object it says nothing, not even no.
    order = ()  # Its list does not follow the numbers.
    jumps = {}  # After this one comes that one, wherever it stands.
    endless = ""  # Below this object there is always one more.

    def __init__(self, rows=ROWS, host="127.0.0.1", port=0, **switches):
        self.rows = {parts(name): raw for name, raw in rows.items()}
        for name, value in switches.items():
            getattr(self, name)  # Raises, when there is no such switch.
            setattr(self, name, value)
        self.list = [parts(name) for name in self.order] or sorted(self.rows)
        self.heard, self.asked, self.wrong, self.over = [], [], [], False
        self.socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            self.socket.bind((host, port))
        except OSError:
            self.socket.close()
            raise
        self.host, self.port = self.socket.getsockname()
        self.address = f"{self.host}:{self.port}"
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()

    def stop(self):
        if not self.over:
            self.over = True
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as last:
                last.sendto(b"", (self.host, self.port))
            self.thread.join(5)
            self.socket.close()

    def run(self):
        while not self.over:
            try:
                packet, asker = self.socket.recvfrom(65535)
            except ConnectionError:  # On Windows, when nobody waits for an answer any more.
                continue
            if self.over:
                return
            self.heard.append(packet)
            if self.loses(len(self.heard)):
                continue
            while self.babbles and not self.over:
                self.socket.sendto(b"\x30\x05hello", asker)
            try:
                answers = self.answers(packet)
            except Exception as exc:  # noqa: BLE001 - the test that asked tells it in the end.
                self.wrong.append("".join(traceback.format_exception(exc)))
                continue
            for answer in answers:
                time.sleep(self.slow)
                for one in (*self.ahead(answer), answer):
                    self.socket.sendto(one, asker)

    def answers(self, packet):
        """Its answers to a packet. To a version or a community that it does not know a device says nothing."""
        ((_, message),) = opened(packet)
        if len(message) != 3:
            return []
        (_, version), (_, community), question = message
        if version[0] not in self.versions or community != self.community:
            return []
        return [tlv(0x30, tlv(0x02, version), tlv(0x04, community), said) for said in self.said(question, version[0], self.refuses)]

    def said(self, question, version, status=0):
        """Its answers to a question, without what is around them. RFC 3416 has the rules, and RFC 1157 those of version 1."""
        kind, ((_, request), (_, first), (_, second), (_, asked)) = question
        names, first, second, several = [parts_of(name) for _, ((_, name), _) in asked], from_whole(first), from_whole(second), kind == 0xA5
        self.asked.append(f"BULK {second}" if several else {0xA0: "GET", 0xA1: "NEXT"}[kind])
        if several and (not version or not self.bulk) or any(below(name, self.mute) for name in names):
            return []
        rows, missing = [], []
        for place, name in enumerate(names, 1):
            for _ in range(second if several and place > first else 1):  # The first ones of a GETBULK are asked for only once.
                there = name if kind == 0xA0 else self.after(name)
                raw = whole(1) if there and below(there, self.endless) else self.rows.get(there)
                if raw is None:
                    missing.append(place)
                    rows.append((name, tlv(0x81 if kind == 0xA0 else 0x82)))
                    break
                name = there
                rows.append((name, raw))
        if len(rows) > self.arrives:
            return []
        status, index = status or (1 if len(rows) > self.most else 0), 0
        if missing and not version and not status:
            status, index = 2, missing[0] if self.places else 0
        if status:
            rows = [] if version else [(name, tlv(0x05)) for name in names]
        return [body(0xA2, from_whole(request) + off, status, index, rows if not off else [(name, tlv(0x04, b"old")) for name, _ in rows]) for off in self.replies]

    def after(self, name):
        if name in self.jumps:
            return self.jumps[name]
        if below(name, self.endless):
            return (*name[:-1], name[-1] + 1) if len(name) > self.endless.count(".") + 1 else (*name, 1)
        at = self.list.index(name) + 1 if name in self.list else next((at for at, row in enumerate(self.list) if row > name), len(self.list))
        return self.list[at] if at < len(self.list) else None


def closed_port(test):
    """An address where nobody listens. The port stays taken, so that nobody else begins there: a socket that talks to one other place hears nothing from here."""
    one = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    test.addCleanup(one.close)
    one.bind(("127.0.0.1", 0))
    one.connect(("127.0.0.1", 9))
    return "127.0.0.1:%d" % one.getsockname()[1]


V1, V2 = Account("1", COMMUNITY), Account("2c", COMMUNITY)


class Asking(Guarded):
    """A test that asks devices.

    Where an answer has to come, the wait is long, because this computer may be busy with something else. It is short only where nothing comes.
    """

    def setUp(self):
        for kept in (snmp.ENGINES, snmp.SMALLER):  # What was learned about a port is wrong for the next one that gets it.
            patch = mock.patch.dict(kept, clear=True)
            patch.start()
            self.addCleanup(patch.stop)

    def device(self, kind=Device, **switches):
        device = kind(**switches)
        self.addCleanup(self.leave, device)
        return device

    def leave(self, device):
        device.stop()
        self.assertEqual("\n".join(device.wrong), "", "the device could not read a question")

    def session(self, device, account=V2, timeout=3.0, tries=3, **more):
        session = snmp.Session(getattr(device, "address", device), account, timeout, tries, **more)
        self.addCleanup(session.socket.close)
        return session

    def everything(self, session):
        """All that the usual device has. It takes five questions in version 2c and 3."""
        self.assertEqual(session.get(DESCR, WHAT, f"{SYSTEM}.99.0", UPTIME, NAME), {DESCR: b"Example switch", WHAT: "1.3.6.1.4.1.32473.7", UPTIME: 66051, NAME: b"sw01"})
        self.assertEqual((session.column(NAMES), session.column(COUNTERS)), (PORTS, COUNTED))


# ---------------------------------------------------------------------------
# The bytes
# ---------------------------------------------------------------------------


class Bytes(Guarded):
    def test_whole_numbers(self):
        for value, raw in (
            (0, "020100"), (1, "020101"), (127, "02017f"), (128, "02020080"), (255, "020200ff"), (256, "02020100"), (32767, "02027fff"), (32768, "0203008000"),
            (2**31 - 1, "02047fffffff"), (2**31, "02050080000000"), (2**32 - 1, "020500ffffffff"), (2**63 - 1, "02087fffffffffffffff"), (2**63, "0209008000000000000000"),
            (-1, "0201ff"), (-129, "0202ff7f"), (-(2**31) - 1, "0205ff7fffffff"),
        ):
            self.assertEqual(snmp.number(value).hex(), raw, value)
            self.assertEqual(snmp.Reader(bytes.fromhex(raw)).whole(), value)
            self.assertEqual(snmp.value_of(snmp.INTEGER, bytes.fromhex(raw)[2:]), value)
        for value in (-2, -127, -128, -300, -(2**31), -(2**63)):
            self.assertEqual(snmp.Reader(snmp.number(value)).whole(), value)

    def test_numbers_that_are_written_longer_than_they_have_to_be(self):
        for raw, value in (("020400000005", 5), ("0204fffffffe", -2), ("02810105", 5), ("0282000105", 5), ("028400000001ff", -1)):
            self.assertEqual(snmp.Reader(bytes.fromhex(raw)).whole(), value, raw)
        for raw in ("0200", "020a01020304050607080900", "0401ff"):  # Nothing, too much, and something else.
            with self.assertRaises(Broken, msg=raw):
                snmp.Reader(bytes.fromhex(raw)).whole()

    def test_counters_are_never_below_zero(self):
        """Some devices forget the zero that has to stand in front."""
        for kind in (snmp.COUNTER, snmp.GAUGE, snmp.TICKS, snmp.UNSIGNED, snmp.COUNTER64):
            for raw, value in (("00", 0), ("7f", 127), ("0080", 128), ("80", 128), ("00ffffffff", 2**32 - 1), ("ffffffff", 2**32 - 1)):
                self.assertEqual(snmp.value_of(kind, bytes.fromhex(raw)), value, raw)
        for raw in ("00ffffffffffffffff", "ffffffffffffffff"):
            self.assertEqual(snmp.value_of(snmp.COUNTER64, bytes.fromhex(raw)), 2**64 - 1)

    def test_numbers_of_objects(self):
        for name, raw in (
            ("1.3.6.1.2.1.1.3.0", "2b06010201010300"), ("1.0.8802.1.1.2", "28c462010102"), ("0.0", "00"), ("0.39", "27"), ("1.39.1", "4f01"), ("2.0.1", "5001"), ("2.47", "7f"), ("2.48", "8100"),
            ("2.100.3", "813403"), ("2.999.3", "883703"), ("1.3.6.1.4.1.32473.127.128.16383.16384", "2b0601040181fd597f8100ff7f818000"), ("1.3.4294967295.1", "2b8fffffff7f01"),
        ):
            self.assertEqual(snmp.oid_bytes(name).hex(), raw, name)
            self.assertEqual(snmp.oid_text(bytes.fromhex(raw)), name)
        chance = random.Random(5)
        for _ in range(300):
            first = chance.randrange(3)
            name = ".".join(map(str, (first, chance.randrange(40 if first < 2 else 2**32 - 80), *(chance.randrange(2 ** chance.randrange(1, 33)) for _ in range(chance.randrange(30))))))
            self.assertEqual(tlv(snmp.OID, snmp.oid_bytes(name)), oid(name))
            self.assertEqual(snmp.oid_text(snmp.oid_bytes(name)), name)

    def test_numbers_of_objects_that_make_no_sense(self):
        for raw in (b"", b"\x80", b"\x2b\x86", b"\xff" * 20, b"\x2b" + b"\x01" * 600):
            with self.assertRaises(Broken):
                snmp.oid_text(raw)

    def test_a_number_without_an_end_costs_no_time(self):
        """A packet has room for one with 65000 bytes. To add them all up keeps the processor busy for half a second, with every such packet."""
        found, took = outcome(lambda: snmp.oid_text(b"\xff" * 65000))
        self.assertIsInstance(found, Broken)
        self.assertLess(took, 0.1)

    def test_every_other_kind_of_value(self):
        for kind, raw, value in (
            (0x04, "", b""), (0x04, "5377697463680ab7a7", b"Switch\n\xb7\xa7"), (0x06, "2b0601040181fd5907", "1.3.6.1.4.1.32473.7"), (0x06, "", "0.0"), (0x06, "00", "0.0"), (0x40, "c0000205", "192.0.2.5"),
            (0x44, "9f780442c80000", 100.0), (0x44, "9f7804c1200000", -10.0), (0x44, "9f7904", b"\x9f\x79\x04"), (0x44, "", b""), (0x44, "9f780442", b"\x9f\x78\x04\x42"),
            (0x05, "", None), (0x80, "", None), (0x81, "", None), (0x82, "", None), (0x99, "0102", None),
        ):
            self.assertEqual(snmp.value_of(kind, bytes.fromhex(raw)), value, (hex(kind), raw))

    def test_a_number_that_no_device_can_mean(self):
        """Two thousand bytes in a row are a number as well, but no float can hold it, and Python refuses to write it down."""
        for kind in (snmp.INTEGER, snmp.COUNTER, snmp.GAUGE, snmp.TICKS, snmp.COUNTER64, snmp.UNSIGNED):
            for raw in (b"\x7f" * 2000, b"\xff" * 2000, b"\x80" + bytes(200)):
                try:
                    value = snmp.value_of(kind, raw)
                except Broken:
                    continue
                for use in (gear.amount, gear.words, str):  # What a device says goes on to these.
                    use(value)

    def test_how_long_something_is(self):
        for size, raw in ((0, "0400"), (127, "047f"), (128, "048180"), (255, "0481ff"), (256, "04820100"), (65535, "0482ffff"), (65536, "0483010000")):
            packed = snmp.pack(snmp.TEXT, b"x" * size)
            self.assertEqual(packed[:len(packed) - size].hex(), raw)
            self.assertEqual(snmp.Reader(packed).of(snmp.TEXT), b"x" * size)
        for raw in ("", "04", "0401", "0480", "04850000000001ff", "0482", "048200", "04820005ffff", "0484ffffffffff"):
            with self.assertRaises(Broken, msg=raw):
                snmp.Reader(bytes.fromhex(raw)).next()

    def test_the_questions(self):
        """These bytes were written down by hand."""
        name = "300c06082b060102010103000500"
        for asked, raw in (
            (snmp.question(snmp.GET, 5, (UPTIME,)), f"a019 020105 020100 020100 300e {name}"), (snmp.question(snmp.GET_NEXT, 300, (UPTIME, UPTIME)), f"a128 0202012c 020100 020100 301c {name} {name}"),
            (snmp.question(snmp.GET_BULK, 5, (UPTIME,), 25), f"a519 020105 020100 020119 300e {name}"), (snmp.question(snmp.GET, 5, ()), "a00b 020105 020100 020100 3000"),
        ):
            self.assertEqual(asked.hex(), raw.replace(" ", ""))


def understood(packet):
    """An answer of version 2c, read by snmp.py."""
    reader = snmp.Reader(packet).inside(snmp.SEQUENCE)
    reader.whole()
    reader.of(snmp.TEXT)
    return snmp.read_answer(reader)


class Nonsense(Guarded):
    """Whatever comes from the network, it is an answer or Broken, and nothing else ever happens."""

    PACKET = tlv(0x30, whole(1), tlv(0x04, b"x"), body(0xA2, 70_000, 0, 0, [*ROWS.items()][:9]))

    def test_the_whole_answer(self):
        answer = understood(self.PACKET)
        self.assertEqual(answer[:4], (snmp.ANSWER, 70_000, 0, 0))
        self.assertEqual(answer.values[:5], [(DESCR, b"Example switch"), (WHAT, "1.3.6.1.4.1.32473.7"), (UPTIME, 66051), (NAME, b"sw01"), (f"{NAMES}.97", b"port 0")])

    def test_an_answer_that_was_cut_off(self):
        for size in range(len(self.PACKET)):
            with self.assertRaises(Broken, msg=size):
                understood(self.PACKET[:size])

    def look(self, data):
        try:
            answer = understood(data)
        except Broken:
            return
        for name, value in answer.values:
            self.assertRegex(name, r"^\d+(\.\d+)+$")
            for use in (gear.amount, gear.whole, gear.words):
                use(value)

    def test_one_wrong_byte(self):
        for place, byte in enumerate(self.PACKET):
            for wrong in {0x00, 0x01, 0x30, 0x7F, 0x80, 0x82, 0x84, 0xFF, byte ^ 0x20, (byte + 1) % 256}:
                self.look(self.PACKET[:place] + bytes((wrong,)) + self.PACKET[place + 1:])

    def test_many_wrong_bytes(self):
        chance = random.Random(11)
        for _ in range(4000):
            data = bytearray(self.PACKET[:chance.randrange(1, len(self.PACKET))] if chance.random() < 0.3 else self.PACKET)
            for _ in range(chance.randrange(1, 6)):
                at = chance.randrange(len(data))
                if chance.random() < 0.6:
                    data[at] = chance.randrange(256)
                else:
                    data[at:at + chance.randrange(4)] = chance.randbytes(chance.randrange(1, 4))
            self.look(bytes(data))
        for size in (0, 1, 2, 3, 5, 40, 3000):
            for _ in range(100):
                self.look(chance.randbytes(size))
                self.look(b"\x30\x82" + size.to_bytes(2, "big") + chance.randbytes(size))


# ---------------------------------------------------------------------------
# Versions 1 and 2c
# ---------------------------------------------------------------------------


class Values(Asking):
    def test_single_values(self):
        device = self.device()
        for account in (V1, V2):
            with self.session(device, account) as session:
                self.everything(session)
                self.assertEqual(session.get(f"{SYSTEM}.99.0"), {})
                self.assertEqual(session.get(f"{SYSTEM}.98.0", f"{SYSTEM}.99.0"), {})
                self.assertEqual(session.get(), {})

    def test_version_1_does_not_always_say_which_object_is_missing(self):
        with self.session(self.device(places=False), V1) as session:
            self.assertEqual(session.get(DESCR, f"{SYSTEM}.99.0", NAME), {DESCR: b"Example switch", NAME: b"sw01"})

    def test_many_values_take_several_questions(self):
        device, wanted = self.device(), {f"{NAMES}.{row}": text for row, text in PORTS.items()}
        with self.session(device) as session:
            self.assertEqual(session.get(*wanted), wanted)
        self.assertEqual(device.asked, ["GET", "GET"])

    def test_too_many_values_for_one_answer(self):
        wanted = {f"{NAMES}.{row}": text for row, text in PORTS.items()}
        for most, questions in ((1, 78), (7, 14)):  # Half of them each time, and not one by one at once.
            for account in (V1, V2):
                device = self.device(most=most)
                with self.session(device, account) as session:
                    self.assertEqual(session.get(*wanted), wanted)
                self.assertEqual(len(device.heard), questions)
        with self.session(self.device(most=0)) as session:  # Not even one.
            self.assertEqual(session.get(DESCR, NAME), {})

    def test_an_account_that_may_not_see_anything(self):
        for status in (6, 16):  # noAccess and authorizationError
            device = self.device(refuses=status)
            with self.session(device) as session:
                for ask in (lambda: session.get(DESCR, NAME), lambda: session.column(TABLE), lambda: snmp.find_account(device.address, COMMUNITY)):
                    with self.assertRaisesRegex(Refused, "^level$"):
                        ask()

    def test_a_device_that_knows_only_errors(self):
        for account in (V1, V2):
            with self.session(self.device(refuses=5), account) as session:  # genErr
                self.assertEqual((session.get(DESCR, NAME), session.column(TABLE)), ({}, {}))
        self.assertEqual(snmp.SMALLER, {})


class Tables(Asking):
    def test_a_table_in_both_versions(self):
        device = self.device()
        for account in (V1, V2):
            with self.session(device, account) as session:
                self.assertEqual(list(session.walk(NAMES)), list(PORTS.items()))
                self.assertEqual(session.column(COUNTERS), COUNTED)  # Behind it there is nothing at all.
                self.assertEqual(session.column(TABLE), {**{f"1.{row}": text for row, text in PORTS.items()}, **{f"2.{row}": count for row, count in COUNTED.items()}})
                for nothing in (f"{SYSTEM}.4", f"{TABLE}.3", f"{TABLE}.10", "2.999", NAME):
                    self.assertEqual(session.column(nothing), {}, nothing)
        self.assertEqual(snmp.SMALLER, {})

    def test_several_rows_come_at_once(self):
        device = self.device()
        with self.session(device) as session:
            session.column(NAMES)
        self.assertEqual(device.asked, ["BULK 25", "BULK 25"])

    def test_a_row_without_a_value_is_not_the_end(self):
        device = self.device(rows={f"{NAMES}.1": tlv(0x04, b"one"), f"{NAMES}.2": tlv(0x05), f"{NAMES}.3": tlv(0x04, b"three")})
        for account in (V1, V2):
            with self.session(device, account) as session:
                self.assertEqual(session.column(NAMES), {"1": b"one", "3": b"three"})

    def test_a_device_that_does_not_know_getbulk(self):
        device = self.device(bulk=False)
        with self.session(device, timeout=0.05) as session:
            self.assertEqual(session.column(NAMES), PORTS)
        self.assertEqual({address: step for address, (step, _when) in snmp.SMALLER.items()}, {device.address: 3})
        device.asked.clear()
        with self.session(device) as session:  # The next look begins with what works.
            self.assertEqual(session.column(NAMES), PORTS)
        self.assertEqual(set(device.asked), {"NEXT"})

    def names(self, device, timeout=3.0):
        with self.session(device, timeout=timeout) as session:
            return session.column(NAMES)

    def test_answers_that_are_too_large_for_the_device_or_for_the_way(self):
        cases = [(switch, *case) for switch in ("most", "arrives") for case in ((24, "BULK 8", 1), (7, "BULK 2", 2), (1, "NEXT", 3))]
        devices = [self.device(**{switch: rows}) for switch, rows, _, _ in cases]
        looks = at_once(*(functools.partial(self.names, device, 0.1 if switch == "arrives" else 3.0) for (switch, *_), device in zip(cases, devices)))
        for (switch, rows, asked, step), device, (found, _) in zip(cases, devices, looks):
            with self.subTest(switch=switch, rows=rows):
                self.assertEqual((found, snmp.SMALLER.get(device.address, (None,))[0]), (PORTS, step))
                device.asked.clear()
                self.assertEqual(self.names(device), PORTS)
                self.assertEqual(set(device.asked), {asked})

    def test_a_short_interruption_does_not_make_the_questions_smaller(self):
        """Behind it a smaller question gets an answer, but not because it is smaller. Kept for ever, this would make every look at a large switch many times longer."""
        devices = [self.device(loses=lambda count, last=last: 1 < count <= last) for last in (4, 6, 8)]  # Until eight rows are asked for, two rows, and a single one.
        for found, _ in at_once(*(functools.partial(self.names, device, 0.1) for device in devices)):
            self.assertEqual(found, PORTS)
        self.assertEqual([[one for one in ("BULK 8", "BULK 2", "NEXT") if one in device.asked] for device in devices], [["BULK 8"], ["BULK 2"], ["NEXT"]])
        self.assertEqual(snmp.SMALLER, {})

    def test_smaller_questions_are_remembered_only_where_they_helped(self):
        device = self.device(mute=COUNTERS)
        with self.session(device, timeout=0.01) as session, self.assertRaises(Silent):
            session.column(COUNTERS)
        self.assertEqual(set(device.asked), {"BULK 25", "BULK 8", "BULK 2", "NEXT"})
        self.assertEqual(snmp.SMALLER, {})
        device.asked.clear()
        with self.session(device) as session:
            self.assertEqual(session.column(NAMES), PORTS)
        self.assertEqual(device.asked, ["BULK 25"] * 2)
        device.community = b"another"
        with self.session(device, timeout=0.01) as session, self.assertRaises(Silent):
            session.column(NAMES)
        self.assertEqual(snmp.SMALLER, {})

    def test_a_device_that_goes_round_in_a_circle(self):
        rows = [parts(f"{COUNTERS}.{row}") for row in COUNTED]
        for place, back in ((39, 0), (39, 39), (39, 20), (24, 24), (30, 3)):
            device = self.device(jumps={rows[place]: rows[back]})
            for account in (V1, V2):
                with self.session(device, account) as session:
                    self.assertEqual(session.column(COUNTERS), dict([*COUNTED.items()][:place + 1]), (place, back, account.version))

    def test_a_device_that_does_not_keep_the_order(self):
        names = list(PORTS)
        random.Random(3).shuffle(names)
        device = self.device(order=[DESCR, NAME, *(f"{NAMES}.{row}" for row in names), *(f"{COUNTERS}.{row}" for row in sorted(names))])
        for account in (V1, V2):
            with self.session(device, account) as session:
                self.assertEqual((session.column(NAMES), session.column(COUNTERS)), (PORTS, COUNTED), account.version)

    def test_a_table_that_never_ends(self):
        for account, rows in ((V1, 1), (V2, 25)):
            device = self.device(endless=f"{TABLE}.7")
            with self.session(device, account) as session:
                found = session.column(f"{TABLE}.7", 100)
            self.assertTrue(100 <= len(found) < 100 + rows, len(found))
            self.assertEqual(len(device.heard), 100 // rows)


class Patience(Asking):
    """Lost, late and doubled answers, and devices that would keep somebody busy for ever."""

    def test_every_second_packet_gets_lost(self):
        device = self.device(loses=lambda count: count % 2)
        with self.session(device, timeout=0.04, tries=5) as session:
            self.everything(session)
        with self.session(device, V1, timeout=0.04, tries=5) as session:
            self.assertEqual(session.column(SYSTEM), {"1.0": b"Example switch", "2.0": "1.3.6.1.4.1.32473.7", "3.0": 66051, "5.0": b"sw01"})

    def test_an_answer_that_comes_twice(self):
        """The second one comes when the next question is already on its way."""
        device = self.device(replies=(0, 0))
        with self.session(device) as session:
            self.everything(session)
        self.assertEqual(len(device.heard), 5)

    def test_an_answer_to_an_older_question(self):
        for account in (V1, V2):
            with self.session(self.device(replies=(-1, 0)), account) as session:
                self.everything(session)
        with self.session(self.device(replies=(-1,)), timeout=0.02) as session, self.assertRaises(Silent):
            session.get(DESCR)

    def test_nonsense_before_the_right_answer(self):
        def ahead(answer):
            """Nothing, something else, a part of the answer, a question, an answer of another version, and too little."""
            wrong = answer.replace(b"Example", b"Another").replace(b"port", b"gate")
            return [b"", b"\0", b"hello", answer[:-1], answer[:9], wrong.replace(b"\xa2", b"\xa0", 1), wrong.replace(b"\x02\x01\x01", b"\x02\x01\x00", 1), tlv(0x30), tlv(0x30, whole(1))]

        with self.session(self.device(ahead=ahead)) as session:
            self.everything(session)

    def test_an_answer_that_comes_late_is_still_the_answer(self):
        """It takes longer than the first wait. The device then answers the second packet as well, and that belongs to nothing any more."""
        with self.session(self.device(slow=0.15), timeout=0.1, tries=5) as session:
            self.assertEqual(session.get(NAME), {NAME: b"sw01"})
            self.assertEqual(session.get(DESCR), {DESCR: b"Example switch"})

    def test_a_device_that_says_nothing(self):
        device = self.device(community=b"another")
        with self.session(device, timeout=0.05, tries=3) as session:
            found, took = outcome(lambda: session.get(DESCR))
        self.assertIsInstance(found, Silent)
        self.assertNotIsInstance(found, Closed)
        self.assertEqual(len(device.heard), 3)
        self.assertTrue(0.29 < took < 3, took)  # Each time it waits a little longer.

    def test_a_port_where_nobody_listens(self):
        for ask in (lambda session: session.get(DESCR), lambda session: session.column(TABLE)):
            with self.session(closed_port(self), timeout=20) as session:
                found, took = outcome(lambda: ask(session))
            self.assertIsInstance(found, Closed)
            self.assertLess(took, 5)

    def test_a_device_that_is_switched_off_in_the_middle(self):
        device = self.device()
        with self.session(device) as session:
            self.assertEqual(session.get(NAME), {NAME: b"sw01"})
            device.stop()
            with self.assertRaises(Silent):
                session.get(NAME)

    def test_a_slow_device_does_not_hold_a_look_for_ever(self):
        device = self.device(slow=0.03, endless=f"{TABLE}.7")
        with self.session(device, patience=0.3) as session:
            found, took = outcome(lambda: session.column(f"{TABLE}.7"))
        self.assertIsInstance(found, Silent)
        self.assertTrue(0.25 < took < 3, took)
        self.assertGreater(len(device.heard), 2)

    def test_the_patience_counts_for_a_single_question_as_well(self):
        with self.session(self.device(community=b"another"), timeout=20, patience=0.2) as session:
            for ask in (lambda: session.get(DESCR), lambda: session.column(TABLE)):
                found, took = outcome(ask)
                self.assertIsInstance(found, Silent)
                self.assertLess(took, 3)
            self.assertEqual(session.packets, 3)  # When the time is over, the next question is not even sent.

    def test_a_device_that_talks_without_end(self):
        with self.session(self.device(babbles=True), timeout=0.1, tries=2) as session:
            found, took = outcome(lambda: session.get(DESCR))
        self.assertIsInstance(found, Silent)
        self.assertLess(took, 3)

    def test_whoever_answered_quickly_is_not_waited_for_so_long(self):
        device = self.device()
        with self.session(device, timeout=20, tries=1) as session:
            for _ in range(5):
                session.get(NAME)
            device.mute = TABLE
            found, took = outcome(lambda: session.get(f"{NAMES}.97"))
        self.assertIsInstance(found, Silent)
        self.assertTrue(0.9 < took < 10, took)


class Places(Asking):
    """The way to a device."""

    def test_addresses_and_ports(self):
        for address, place in (
            ("sw01", ("sw01", 161)), ("sw01.example.org", ("sw01.example.org", 161)), ("192.0.2.5", ("192.0.2.5", 161)), ("192.0.2.5:1161", ("192.0.2.5", 1161)), ("sw01:16100", ("sw01", 16100)),
            ("2001:db8::5", ("2001:db8::5", 161)), ("[2001:db8::5]", ("2001:db8::5", 161)), ("[2001:db8::5]:1161", ("2001:db8::5", 1161)), ("::1", ("::1", 161)), ("fe80::1%eth0", ("fe80::1%eth0", 161)),
        ):
            self.assertEqual(snmp.where(address), place)

    def test_a_name_that_nobody_knows(self):
        for name in ("sw..01", "x" * 300):  # Neither can be a name, so nobody is asked for it.
            with self.assertRaises(Silent):
                snmp.Session(name, V2)
        with mock.patch.object(snmp.socket, "getaddrinfo", side_effect=socket.gaierror(-2, "Name or service not known")), self.assertRaises(Silent):
            snmp.Session("sw01", V2)

    def test_a_name_with_an_address_that_this_system_has_no_way_to(self):
        """IPv6 is off in many clusters. A name may have such an address nevertheless, and often it comes first."""
        device, real = self.device(), socket.socket

        class Unknown(real):
            """The system was started without IPv6."""

            def __init__(self, family=-1, *rest, **more):
                if family == socket.AF_INET6:
                    raise OSError(errno.EAFNOSUPPORT, "Address family not supported by protocol")
                super().__init__(family, *rest, **more)

        class NoWay(real):
            """It knows IPv6, but no way out."""

            def __init__(self, family=-1, *rest, **more):
                self.far = family == socket.AF_INET6
                super().__init__(socket.AF_INET if self.far else family, *rest, **more)

            def connect(self, place):
                if self.far:
                    raise OSError(errno.ENETUNREACH, "Network is unreachable")
                super().connect(place)

        new, old = (socket.AF_INET6, socket.SOCK_DGRAM, 17, "", ("2001:db8::5", 161, 0, 0)), (socket.AF_INET, socket.SOCK_DGRAM, 17, "", (device.host, device.port))
        for kind in (Unknown, NoWay):
            with self.subTest(kind.__name__), mock.patch.object(snmp.socket, "socket", kind):
                with mock.patch.object(snmp.socket, "getaddrinfo", return_value=[new]), self.assertRaises(Silent):
                    snmp.Session("sw01", V2)
                with mock.patch.object(snmp.socket, "getaddrinfo", return_value=[new, old]), snmp.Session("sw01", V2) as session:
                    self.assertEqual(session.get(NAME), {NAME: b"sw01"})

    def test_a_firewall_that_lets_no_question_out(self):
        with self.session(self.device()) as session, mock.patch.object(session, "socket") as shut:
            shut.send.side_effect = PermissionError(errno.EPERM, "Operation not permitted")
            with self.assertRaises(Silent):
                session.get(NAME)

    def test_the_version_is_found(self):
        self.assertEqual(snmp.find_account(self.device().address, COMMUNITY), V2)
        self.assertEqual(snmp.find_account(self.device(versions=(0,)).address, COMMUNITY, timeout=0.1), V1)
        self.assertEqual(snmp.find_account(self.device(rows={NAME: ROWS[NAME]}).address, COMMUNITY), V2)  # It answers, but knows neither its time nor its kind.
        device = self.device()
        found, _ = outcome(lambda: snmp.find_account(device.address, "wrong", timeout=0.02))
        self.assertIsInstance(found, Silent)
        self.assertNotIsInstance(found, Closed)
        self.assertEqual({packet[4] for packet in device.heard}, {0, 1})
        found, took = outcome(lambda: snmp.find_account(closed_port(self), COMMUNITY, timeout=20))
        self.assertIsInstance(found, Closed)
        self.assertLess(took, 5)


class Searching(Asking):
    """Which of many addresses answer. The port is always the one of SNMP, so the devices here share one as well."""

    def devices(self, *several):
        """At 127.0.0.1, 127.0.0.2 and so on, each with its switches. None: nobody is there."""
        for _ in range(20):
            there = []
            try:
                for last, switches in enumerate(several, 1):
                    if switches is not None:
                        there.append(self.device(**{"host": f"127.0.0.{last}", "port": there[0].port if there else 0, **switches}))
            except OSError as exc:
                if exc.errno != errno.EADDRINUSE:
                    self.skipTest("this system has only one address for itself")
                continue
            patch = mock.patch.object(snmp, "PORT", there[0].port)
            patch.start()
            self.addCleanup(patch.stop)
            return there
        self.skipTest("no port is free at all of these addresses")

    def test_who_answers(self):
        self.devices({}, {"versions": (0,)}, None, {"community": b"another"}, {"loses": lambda count: count == 1}, {"ahead": lambda answer: [b"hello", b""]}, {"kind": Secured})
        addresses = [f"127.0.0.{last}" for last in (7, 6, 5, 4, 3, 2, 1, 1, 2)]
        self.assertEqual(snmp.who_answers(addresses, COMMUNITY, 0.2), [f"127.0.0.{last}" for last in (6, 5, 2, 1)])
        self.assertEqual(snmp.who_answers(addresses, "wrong", 0.05), [])
        self.assertEqual(snmp.who_answers([], COMMUNITY, 0.05), [])

    def test_who_speaks_version_3(self):
        """Everybody may ask such a device who it is, also without an account."""
        self.devices({}, {"kind": Secured}, None, {"kind": Secured, "loses": lambda count: count == 1})
        self.assertEqual(snmp.who_answers([f"127.0.0.{last}" for last in (1, 2, 3, 4)], wait=0.2), ["127.0.0.2", "127.0.0.4"])

    def test_whoever_says_only_nonsense_is_not_counted(self):
        device = self.devices({})[0]
        for nonsense in (b"", b"hello", b"\x30", b"\x30\x05hell", b"\x04\x02ab"):
            device.answers = lambda packet, nonsense=nonsense: [nonsense]
            self.assertEqual(snmp.who_answers(["127.0.0.1"], COMMUNITY, 0.05), [], nonsense)

    def test_an_address_that_cannot_be_asked(self):
        """This one belongs to everybody in the network, and the system does not let us send there."""
        self.devices({})
        self.assertEqual(snmp.who_answers(["255.255.255.255", "127.0.0.1"], COMMUNITY, 0.2), ["127.0.0.1"])

    def test_a_closed_port_at_one_address_does_not_end_the_question_to_the_others(self):
        """Windows says so when the next answer is read, whoever that comes from."""
        self.devices({})

        class Windows(socket.socket):
            told = False

            def recvfrom(self, size):
                if not self.told:
                    self.told = True
                    raise ConnectionResetError(errno.ECONNRESET, "An existing connection was forcibly closed by the remote host")
                return super().recvfrom(size)

        with mock.patch.object(snmp.socket, "socket", Windows):
            self.assertEqual(snmp.who_answers(["127.0.0.9", "127.0.0.1"], COMMUNITY, 0.1), ["127.0.0.1"])

    def test_a_device_that_talks_without_end_does_not_hold_up_the_search(self):
        """The same happens when the cables of a network form a ring: then an answer comes thousands of times."""
        self.devices({})
        enough = threading.Event()

        class Full(socket.socket):
            def recvfrom(self, _size):
                """What was read is still there, so one more is always waiting."""
                if enough.is_set():
                    raise OSError("enough")
                return b"\x30\x05hello", ("127.0.0.1", snmp.PORT)

        with mock.patch.object(snmp.socket, "socket", Full):
            timer = threading.Timer(3, enough.set)
            timer.start()
            found, took = outcome(lambda: snmp.who_answers(["127.0.0.1"], COMMUNITY, 0.1))
            timer.cancel()
        self.assertEqual(found, ["127.0.0.1"])
        self.assertLess(took, 2, "it listens for as long as the device talks")

    def test_a_range_with_many_addresses_that_nobody_has(self):
        """The system looks for such an address in the network for three seconds, and keeps the packet for that long. After a hundred of them a socket has no room for another one."""
        port = self.devices({})[0].port

        class Narrow(socket.socket):
            kept = ()

            def sendto(self, data, place):
                now = time.monotonic()
                self.kept = [until for until in self.kept if until > now]
                if len(self.kept) >= 100:
                    raise TimeoutError("timed out")
                if place == ("127.0.0.1", port):
                    return super().sendto(data, place)
                self.kept.append(now + 3)
                return len(data)

        with mock.patch.object(snmp.socket, "socket", Narrow):
            self.assertEqual(snmp.who_answers([*(f"198.51.100.{last}" for last in range(1, 121)), "127.0.0.1"], COMMUNITY, 0.2), ["127.0.0.1"])


# ---------------------------------------------------------------------------
# Version 3
# ---------------------------------------------------------------------------

CHECKSUMS = {"MD5": ("md5", 12), "SHA": ("sha1", 12), "SHA-224": ("sha224", 16), "SHA-256": ("sha256", 24), "SHA-384": ("sha384", 32), "SHA-512": ("sha512", 48)}  # RFC 3414 and RFC 7860
CIPHERS = {"AES": 16, "AES-192": 24, "AES-192-C": 24, "AES-256": 32, "AES-256-C": 32}


@functools.lru_cache(maxsize=None)
def localized(name, password, engine):
    """The key of one device (RFC 3414, A.2)."""
    first = hashlib.new(name, (password * (2**20 // len(password) + 1))[:2**20]).digest()
    return hashlib.new(name, first + engine + first).digest()


def stretched(name, secret, engine, cipher):
    """The key for the encryption. Where a checksum is too short for it, there are two ways to go on: one hashes all that is there, and Cisco takes the last piece for a password."""
    key = piece = localized(name, secret, engine)
    while len(key) < CIPHERS[cipher]:
        piece = localized(name, piece, engine) if cipher.endswith("-C") else hashlib.new(name, key).digest()
        key += piece
    return key[:CIPHERS[cipher]]


class Secured(Device):
    """A device of version 3. It checks a message step by step, in the order of RFC 3414 (3.2)."""

    engine = bytes.fromhex("80007ed904") + b"rack-7"
    user, password, secret = USER.encode(), PASSWORD.encode(), SECRET.encode()
    checksum, cipher = "SHA", "AES"
    boots, clock = 7, 100_000
    levels = (0, 1, 3)  # What its user can do: 1 is a checksum, and 3 a checksum and encryption.
    needs = 0  # With less it shows nothing.
    hides = ()  # The troubles that it keeps to itself.
    looks = True  # Whether it looks at the time of a question.
    off = 0  # So far the time in its answers is away from its clock.
    signs = True  # Whether its answers have a checksum.
    sends = 99  # So many bytes of the checksum, when it does not send all of them.
    salt = 8  # So many bytes tell where the encryption begins.

    def __init__(self, **switches):
        self.began, self.salts, self.troubles = time.monotonic(), [], []
        super().__init__(**switches)

    def now(self):
        return self.clock + int(time.monotonic() - self.began)

    def restart(self, counted=True):
        self.boots, self.clock, self.began = self.boots + counted, 0, time.monotonic()

    def digest(self, packet):
        name, size = CHECKSUMS[self.checksum]
        return hmac.new(localized(name, self.password, self.engine), packet, name).digest()[:size]

    def key(self):
        return stretched(CHECKSUMS[self.checksum][0], self.secret, self.engine, self.cipher)

    @staticmethod
    def start(boots, clock, salt):
        """Where the encryption begins (RFC 3826, 3.1.2.1)."""
        return struct.pack(">II", boots & 0xFFFFFFFF, clock & 0xFFFFFFFF) + salt

    def answers(self, packet):
        ((_, message),) = opened(packet)
        if len(message) != 4:
            return []
        (_, version), (_, head), (_, about), (_, rest) = message
        number, size, (flags,), model = (content for _, content in head)
        ((_, told),) = opened(about)
        engine, boots, clock, user, digest, salt = (content for _, content in told)
        if from_whole(version) != 3 or from_whole(model) != 3 or from_whole(size) < 484 or not flags & 4:  # Without the last one it would not say what is wrong.
            raise ValueError("not a message of version 3")
        number, boots, clock, level = from_whole(number), from_whole(boots), from_whole(clock), flags & 3
        if not engine and (user or level):  # Whoever asks who it is says nothing about himself yet.
            raise ValueError("this is not how to ask for the number of a device")
        if engine != self.engine:
            return self.trouble(4, number)
        if user != self.user:
            return self.trouble(3, number)
        if level not in self.levels:
            return self.trouble(1, number)
        if level & 1:
            if digest != self.digest(packet.replace(digest, bytes(len(digest)), 1)):
                return self.trouble(5, number)
            if self.looks and (boots != self.boots or abs(clock - self.now()) > 150):
                return self.trouble(2, number, 1)
        if level & 2:
            self.salts.append(salt)
            try:
                ((_, rest),) = opened(snmp.cfb(self.key(), self.start(boots, clock, salt), rest, opening=True))
                if rest[0] != (0x04, self.engine):
                    raise ValueError("nonsense")
            except (ValueError, IndexError):
                return self.trouble(6, number)
        theirs, context, question = rest
        if (theirs, context) != ((0x04, self.engine), (0x04, b"")):
            raise ValueError("not a question for this device")
        return [self.message(number + off, said, level) for off, said in zip(self.replies, self.said(question, 1, 16 if level < self.needs else self.refuses))]

    def trouble(self, which, number, level=0):
        """It says what is wrong. The number tells what: 1 the level, 2 the time, 3 the user, 4 the number of the device, 5 the checksum and 6 the encryption."""
        self.troubles.append(which)
        return [] if which in self.hides else [self.message(number, body(0xA8, 0, 0, 0, [(f"1.3.6.1.6.3.15.1.1.{which}.0", tlv(0x41, b"\x07"))]), level)]

    def message(self, number, said, level):
        clock, said, level = self.now() + self.off, tlv(0x30, tlv(0x04, self.engine), tlv(0x04), said), level if self.signs else 0
        salt = secrets.token_bytes(8) if level & 2 else b""
        if level & 2:
            said = tlv(0x04, snmp.cfb(self.key(), self.start(self.boots, clock, salt), said))
        user, blank = tlv(0x04, self.user), bytes(min(self.sends, CHECKSUMS[self.checksum][1])) if level else b""
        about = tlv(0x30, tlv(0x04, self.engine), whole(self.boots), whole(clock), user, tlv(0x04, blank), tlv(0x04, salt[:self.salt]))
        packet = tlv(0x30, whole(3), tlv(0x30, whole(number), whole(1400), tlv(0x04, bytes((level,))), whole(3)), tlv(0x04, about), said)
        at = packet.index(user + tlv(0x04, blank)) + len(user) + 2
        return packet[:at] + self.digest(packet)[:len(blank)] + packet[at + len(blank):]  # It is made over the whole packet, with zeros in its own place.


class Standards(Guarded):
    """What has to come out, as the standards print it."""

    ENGINE = bytes.fromhex("000000000000000000000002")

    def test_the_keys_for_the_checksums(self):
        """RFC 3414, A.3."""
        self.assertEqual(snmp.key_of("MD5", b"maplesyrup", self.ENGINE).hex(), "526f5eed9fcce26f8964c2930787d82b")
        self.assertEqual(snmp.key_of("SHA", b"maplesyrup", self.ENGINE).hex(), "6695febc9288e36282235fc7151f128497b38f3f")
        with self.assertRaisesRegex(Refused, "^password$"):  # Nobody can make a megabyte out of nothing.
            snmp.key_of("SHA", b"", self.ENGINE)

    def test_the_keys_for_longer_encryption(self):
        """The way of Cisco has examples in the draft that it comes from (draft-reeder-snmpv3-usm-3desede, B)."""
        for checksum, key in (("MD5", "526f5eed9fcce26f8964c2930787d82b79eff44a90650ee0a3a40abfac5acc12"), ("SHA", "6695febc9288e36282235fc7151f128497b38f3f9b8b6d78936ba6e7d19dfd9c")):
            for cipher in ("AES", "AES-192-C", "AES-256-C"):
                account = Account("3", "", USER, "another", "maplesyrup", checksum, cipher)
                self.assertEqual(snmp.cipher_key(account, self.ENGINE).hex(), key[:2 * CIPHERS[cipher]], (checksum, cipher))

    def test_one_block(self):
        """FIPS 197, C.1 to C.3."""
        block = bytes.fromhex("00112233445566778899aabbccddeeff")
        for size, sealed in ((16, "69c4e0d86a7b0430d8cdb78070b4c55a"), (24, "dda97ca4864cdfe06eaf70a0ec0d7191"), (32, "8ea2b7ca516745bfeafc49904b496089")):
            self.assertEqual(snmp.aes(snmp.round_keys(bytes(range(size))), block).hex(), sealed)

    def test_several_blocks_and_a_part_of_one(self):
        """NIST SP 800-38A, F.3.13 to F.3.18."""
        start = bytes(range(16))
        text = bytes.fromhex("6bc1bee22e409f96e93d7e117393172aae2d8a571e03ac9c9eb76fac45af8e5130c81c46a35ce411e5fbc1191a0a52eff69f2445df4f9b17ad2b417be66c3710")
        for key, sealed in (
            ("2b7e151628aed2a6abf7158809cf4f3c", "3b3fd92eb72dad20333449f8e83cfb4ac8a64537a0b3a93fcde3cdad9f1ce58b26751f67a3cbb140b1808cf187a4f4dfc04b05357c5d1c0eeac4c66f9ff7f2e6"),
            ("8e73b0f7da0e6452c810f32b809079e562f8ead2522c6b7b", "cdc80d6fddf18cab34c25909c99a417467ce7f7f81173621961a2b70171d3d7a2e1e8a1dd59b88b1c8e60fed1efac4c9c05f9f9ca9834fa042ae8fba584b09ff"),
            ("603deb1015ca71be2b73aef0857d77811f352c073b6108d72d9810a30914dff4", "dc7e84bfda79164b7ecd8486985d386039ffed143b28b1c832113c6331e5407bdf10132415e54b92a13ed0a8267ae2f975a385741ab9cef82031623d55b1e471"),
        ):
            key, sealed = bytes.fromhex(key), bytes.fromhex(sealed)
            for size in range(len(text) + 1):
                self.assertEqual(snmp.cfb(key, start, text[:size]), sealed[:size], size)
                self.assertEqual(snmp.cfb(key, start, sealed[:size], opening=True), text[:size], size)


SEALED = Account("3", "", USER, PASSWORD, SECRET, "SHA", "AES")
SIGNED = SEALED._replace(secret="", cipher="")
OPEN = Account("3", user=USER)


class Accounts(Asking):
    """Somebody types a user and two passwords, and D-aquila finds out the rest."""

    def find(self, device, user=USER, password=PASSWORD, secret=SECRET, timeout=3.0):
        return snmp.find_account(device.address, "", user, password, secret, timeout)

    def refused(self, why, device, **typed):
        with self.assertRaisesRegex(Refused, f"^{why}$"):
            self.find(device, **typed)

    def test_every_checksum_with_every_encryption(self):
        for checksum, (name, _) in CHECKSUMS.items():
            for cipher, size in CIPHERS.items():
                device = self.device(Secured, checksum=checksum, cipher=cipher, needs=3)
                with self.subTest(checksum=checksum, cipher=cipher):
                    account = self.find(device)
                    # Where the checksum is long enough for the key, both ways to go on are the same.
                    self.assertEqual(account, SEALED._replace(checksum=checksum, cipher=cipher if hashlib.new(name).digest_size < size else cipher.removesuffix("-C")))
                    with self.session(device, account) as session:
                        self.assertEqual(session.get(NAME), {NAME: b"sw01"})
                device.stop()

    def test_only_a_password_or_nothing_but_a_user(self):
        for checksum in CHECKSUMS:
            self.assertEqual(self.find(self.device(Secured, checksum=checksum, needs=1, levels=(0, 1)), secret=""), SIGNED._replace(checksum=checksum))
        self.assertEqual(self.find(self.device(Secured, levels=(0,)), password="", secret=""), OPEN)

    def test_what_is_wrong(self):
        for needs in (0, 1, 3):
            device = self.device(Secured, needs=needs)
            with self.subTest(needs=needs):
                self.refused("user", device, user="bert")
                self.refused("user", device, user="bert", password="", secret="")
                self.refused("password", device, password="wrong")
        self.refused("privacy", device, secret="wrong")
        self.refused("level", device, secret="")
        self.refused("level", device, password="", secret="")

    def test_a_device_without_version_3(self):
        found, _ = outcome(lambda: snmp.find_account(closed_port(self), "", USER, PASSWORD))
        self.assertIsInstance(found, Closed)
        device = self.device()
        found, _ = outcome(lambda: self.find(device, timeout=0.05))
        self.assertIsInstance(found, Silent)
        self.assertEqual(len(device.heard), 2)

    def test_an_encryption_that_nobody_here_knows(self):
        """DES is too old. The checksum alone still keeps the passwords secret."""
        device = self.device(Secured, needs=1)
        device.key = lambda: bytes(16)
        self.assertEqual(self.find(device), SIGNED)

    def test_a_device_that_does_not_say_what_is_wrong(self):
        device = self.device(Secured, checksum="SHA-256", needs=3, hides=(3, 5, 6))
        found = at_once(lambda: self.find(device, timeout=0.4), lambda: self.find(device, secret="wrong", timeout=0.15), lambda: self.find(device, password="wrong", timeout=0.05))
        self.assertEqual([str(one) for one, _ in found], [str(SEALED._replace(checksum="SHA-256")), "privacy", "password"])

    def test_a_device_that_looks_at_the_level_before_the_checksum(self):
        """That is the order of RFC 3414. So "not without encryption" does not say yet that it is the right checksum."""
        for checksum in CHECKSUMS:
            device = self.device(Secured, checksum=checksum, levels=(3,))
            with self.subTest(checksum=checksum):
                self.assertEqual(self.find(device), SEALED._replace(checksum=checksum))
                self.refused("password", device, password="wrong")
                self.refused("privacy", device, secret="wrong")
                self.refused("level", device, secret="")

    def test_one_lost_packet_is_no_wrong_password(self):
        cases = [(needs, lost) for needs in (1, 3) for lost in range(1, 6)]
        devices = [self.device(Secured, needs=needs, loses=lambda count, lost=lost: count == lost) for needs, lost in cases]
        for (needs, lost), (found, _) in zip(cases, at_once(*(functools.partial(self.find, device, timeout=0.5) for device in devices))):
            with self.subTest(needs=needs, lost=lost):
                self.assertEqual(found, SEALED)

    def test_a_user_that_may_not_see_anything(self):
        """Both passwords are right, but nobody gave this user the right to read. Whoever hears of a wrong password then looks for it for hours."""
        device = self.device(Secured, refuses=16, hides=(6,))
        for secret in (SECRET, ""):
            self.refused("level", device, secret=secret, timeout=0.3)

    def test_a_user_that_sees_only_a_part(self):
        """Only the ports for example, and neither the time of the device nor what it is. "No such object" is an answer as well, and only the right account gets one."""
        for needs in (0, 3):
            device = self.device(Secured, rows={name: raw for name, raw in ROWS.items() if name.startswith(TABLE)}, needs=needs, hides=(6,))
            with self.subTest(needs=needs):
                self.assertEqual(self.find(device, timeout=0.3), SEALED)


class Version3(Asking):
    """Asking, when the account is known."""

    def test_all_three_levels(self):
        for account, level in ((OPEN, 0), (SIGNED, 1), (SEALED, 3)):
            device = self.device(Secured, needs=level)
            with self.session(device, account) as session:
                self.everything(session)
            self.assertEqual((device.troubles, len(device.heard)), ([4], 6), level)  # The first question is who it is.
            with self.session(device, account) as session:  # The next look knows that already.
                self.everything(session)
            self.assertEqual((device.troubles, len(device.heard)), ([4], 11), level)

    def test_the_time_goes_on_between_two_looks(self):
        """A question with the time of the last look would be refused as an old one."""
        device = self.device(Secured, needs=3)
        with self.session(device, SEALED) as session:
            self.everything(session)
        for clock, since in ((device, "began"), (snmp.ENGINES[device.address, USER], "heard")):  # As if an hour had gone by.
            setattr(clock, since, getattr(clock, since) - 3600)
        with self.session(device, SEALED) as session:
            self.everything(session)
        self.assertEqual(device.troubles, [4])

    def test_nobody_on_the_way_reads_anything(self):
        device = self.device(Secured, needs=3)
        with self.session(device, SEALED) as session:
            self.everything(session)
        for packet in device.heard:
            for word in (PASSWORD.encode(), SECRET.encode(), oid(SYSTEM)[2:], oid(TABLE)[2:]):
                self.assertNotIn(word, packet)
        self.assertEqual((len(device.salts), len(set(device.salts)), {len(salt) for salt in device.salts}), (5, 5, {8}))  # Two with the same beginning would tell something about each other.

    def test_lost_and_doubled_packets(self):
        with self.session(self.device(Secured, loses=lambda count: count % 2), SEALED, timeout=0.04, tries=5) as session:
            self.everything(session)
        with self.session(self.device(Secured, ahead=lambda answer: [b"hello", answer[:-1], answer]), SEALED) as session:
            self.everything(session)
        with self.session(self.device(Secured, replies=(-1, 0)), SEALED) as session:
            self.everything(session)
        device = self.device(Secured)
        right = device.trouble
        device.trouble = lambda *what: right(*what) * 2  # What it says about a question comes twice. The next one has nothing to do with that.
        with self.session(device, SEALED) as session:
            self.everything(session)
        self.assertEqual(len(device.heard), 6)

    def test_a_device_that_was_started_again(self):
        """It says "not in my time window", and tells its new time."""
        device = self.device(Secured, needs=3)
        with self.session(device, SEALED) as session:
            self.everything(session)
            device.restart()
            self.everything(session)
            device.clock += 5_000_000  # Somebody set it.
            self.everything(session)
            device.restart(counted=False)  # It forgets how often it was started.
            self.everything(session)
        self.assertEqual(device.troubles, [4, 2, 2, 2])

    def test_another_device_at_the_same_address(self):
        device = self.device(Secured, needs=3)
        with self.session(device, SEALED) as session:
            self.everything(session)
            device.boots, device.clock, device.engine = 2, 40, bytes.fromhex("80007ed904") + b"rack-8"
            self.everything(session)
        self.assertEqual(device.troubles, [4, 4])

    def test_another_device_that_does_not_say_so(self):
        """It says nothing to questions for the old one. That must not last for ever."""
        device = self.device(Secured, needs=3)
        with self.session(device, SEALED) as session:
            self.assertEqual(session.get(NAME), {NAME: b"sw01"})
        answers, device.engine = device.answers, bytes.fromhex("80007ed904") + b"rack-8"
        device.answers = lambda packet: [] if b"rack-7" in packet else answers(packet)
        with self.session(device, SEALED, timeout=0.05) as session:
            outcome(lambda: session.get(NAME))
        with self.session(device, SEALED, timeout=0.5) as session:  # The next look at the latest hears it.
            self.assertEqual(session.get(NAME), {NAME: b"sw01"})

    def test_a_clock_that_begins_anew_in_a_device_that_does_not_look_at_the_time(self):
        """Its answers look like old ones that somebody sends again. That must not last for ever either."""
        device = self.device(Secured, needs=3, looks=False)
        with self.session(device, SEALED) as session:
            self.assertEqual(session.get(NAME), {NAME: b"sw01"})
        device.restart(counted=False)
        with self.session(device, SEALED, timeout=0.05) as session:
            outcome(lambda: session.get(NAME))
        with self.session(device, SEALED, timeout=0.5) as session:
            self.assertEqual(session.get(NAME), {NAME: b"sw01"})

    def test_an_old_answer_that_somebody_sends_again(self):
        device = self.device(Secured, needs=3)
        for off, taken in ((-1000, False), (-200, False), (-100, True), (0, True), (1000, True)):  # Clocks are not that exact.
            device.off = off
            snmp.ENGINES[device.address, USER] = snmp.Engine(device.engine, device.boots, device.now())
            with self.subTest(off=off), self.session(device, SEALED, timeout=3 if taken else 0.1, tries=1) as session:
                found, _ = outcome(lambda: session.get(NAME))
                self.assertEqual(found if taken else type(found), {NAME: b"sw01"} if taken else Silent)

    def test_an_answer_without_a_right_checksum_is_none(self):
        """Anybody could have sent it."""

        def changed(packet):
            return packet[:-1] + bytes((packet[-1] ^ 1,))

        for account in (SIGNED, SEALED):
            device = self.device(Secured)
            right = device.message
            with self.session(device, account) as session:
                self.assertEqual(session.get(NAME), {NAME: b"sw01"})
            for wrong in (lambda number, said, level: right(number, said, 0), lambda *what: changed(right(*what))):
                device.message = wrong
                with self.session(device, account, timeout=0.1, tries=1) as session, self.assertRaises(Silent):
                    session.get(NAME)

    def test_a_short_checksum_is_none(self):
        """One byte of it is guessed after a few hundred tries, and nothing at all is always right."""
        for size in (0, 1, 11):
            with self.subTest(size=size), self.session(self.device(Secured, sends=size), SEALED, timeout=0.05, tries=1) as session, self.assertRaises(Silent):
                session.get(NAME)

    def test_an_answer_that_nobody_can_open(self):
        """The device made a mistake. That is no answer, and no error either."""
        for size in (0, 7):
            with self.subTest(size=size), self.session(self.device(Secured, salt=size), SEALED, timeout=0.05, tries=1) as session, self.assertRaises(Silent):
                session.get(NAME)

    def test_a_changed_byte_never_gets_through(self):
        """Whatever somebody changes in an answer, only the right one behind it counts."""
        chance = random.Random(17)

        def ahead(answer):
            places = [chance.randrange(len(answer)) for _ in range(12)]
            return [answer[:place] + bytes((answer[place] ^ 1 << chance.randrange(8),)) + answer[place + 1:] for place in places] + [answer[:place] for place in places]

        for account in (SIGNED, SEALED):
            device = self.device(Secured)
            with self.session(device, account) as session:
                self.everything(session)
                device.ahead = ahead  # Only now, because it says without a checksum who it is. After that every answer has one.
                for _ in range(10):
                    self.everything(session)

    def test_a_clock_that_is_never_right(self):
        """It says "not in my time window" again and again. After three times that is enough."""
        device = self.device(Secured, needs=3)
        device.now = lambda: secrets.randbelow(2**20) * 1000
        with self.session(device, SEALED) as session, self.assertRaisesRegex(Refused, "^level$"):
            session.get(NAME)
        self.assertEqual(device.troubles, [4, 2, 2, 2])

    def test_anybody_can_say_that_the_time_is_wrong(self):
        """Without a checksum that is no reason to believe the new time, only one to ask the device for it."""
        device = self.device(Secured, needs=3)
        right = device.trouble
        device.trouble = lambda which, number, level=0: right(which, number)
        with self.session(device, SEALED) as session:
            self.everything(session)
            device.restart()
            self.everything(session)
            self.assertEqual(device.troubles, [4, 2, 4])
            device.troubles.clear()
            now, device.now = device.now, lambda: secrets.randbelow(2**20) * 1000
            with self.assertRaisesRegex(Refused, "^level$"):
                session.get(NAME)
            self.assertEqual(device.troubles, [2, 4, 2, 4, 2])
            device.now = now
        with self.session(device, SEALED) as session:  # What it said is not believed later either.
            self.everything(session)

    def test_a_device_with_a_strange_clock(self):
        """How often it was started and its time lie between zero and 2^31. A device that forgets the zero in front of a large number says one below zero."""
        for boots, clock in ((0, 0), (2**31 - 1, 2**31 - 1), (-1, 5), (-(2**31), 5), (5, -1000), (2**32 + 5, 5), (5, 2**32 - 1), (2**40, 2**40)):
            device = self.device(Secured, boots=boots, clock=clock, needs=3)
            with self.subTest(boots=boots, clock=clock):
                self.assertEqual(snmp.find_account(device.address, "", USER, PASSWORD, SECRET), SEALED)
                with self.session(device, SEALED) as session:
                    self.assertEqual(session.get(NAME), {NAME: b"sw01"})


# ---------------------------------------------------------------------------
# What nobody may read
# ---------------------------------------------------------------------------


class NothingLeaks(Asking):
    def clean(self, *several):
        for one in several:
            for text in (str(one), repr(one), f"{one}", *(["".join(traceback.format_exception(one))] if isinstance(one, BaseException) else [])):
                for word in (COMMUNITY, PASSWORD, SECRET):
                    self.assertNotIn(word, text)

    def test_no_error_tells_the_account(self):
        plain, refusing, closed = self.device(community=b"another"), self.device(refuses=16), closed_port(self)
        wrong, strict = self.device(Secured, needs=3, password=b"another"), self.device(Secured, needs=3, secret=b"another")
        for ask in (
            lambda: snmp.find_account(plain.address, COMMUNITY, timeout=0.02), lambda: snmp.find_account(closed, COMMUNITY), lambda: snmp.find_account("sw..01", COMMUNITY), lambda: snmp.find_account(refusing.address, COMMUNITY),
            lambda: snmp.find_account(closed, "", USER, PASSWORD, SECRET), lambda: snmp.find_account("sw..01", "", USER, PASSWORD, SECRET), lambda: snmp.find_account(wrong.address, "", USER, PASSWORD, SECRET),
            lambda: snmp.find_account(strict.address, "", USER, PASSWORD, SECRET), lambda: snmp.find_account(strict.address, "", "bert", PASSWORD, SECRET), lambda: self.session(plain, timeout=0.01).column(TABLE),
            lambda: self.session(refusing).get(NAME), lambda: self.session(strict, SEALED).get(NAME), lambda: self.session(plain, patience=0).get(NAME),
        ):
            found, _ = outcome(ask)
            self.assertIsInstance(found, snmp.Trouble)
            self.clean(found)

    def test_an_account_does_not_show_its_words(self):
        """Whoever writes one into a log by accident writes no password there."""
        for account in (V2, SEALED):
            self.clean(account, [account], {"account": account}, gear.Asked("sw01", "192.0.2.5", account))
            self.assertIn(account.version, repr(account))
        with self.session(self.device()) as session:
            self.clean(session, vars(session))

    def test_the_log_tells_only_the_place(self):
        """What nobody expected ends in an error whose text may hold anything."""

        class Strange:
            def __init__(self, _address, account, patience):
                self.account = account

            def __enter__(self):
                return self

            def __exit__(self, *_):
                pass

            def get(self, *_):
                raise ValueError(" ".join(self.account))

        for account in (V2, SEALED):
            devices = gear.Devices(session=Strange)
            with self.assertLogs("uvicorn.error") as said:
                for thread in devices.look([gear.Asked("sw01", "192.0.2.5", account)]):
                    thread.join(10)
            self.assertEqual(len(said.output), 1)
            self.assertIn("ValueError", said.output[0])
            self.clean(*said.output, devices.rows(), devices.as_data())


if __name__ == "__main__":
    unittest.main()
