"""The disks of the storage, bay by bay: which one is broken, and where it sits.

Three sources know something about them:

- An array with controllers of its own (Dell ME4 and ME5, HPE MSA) answers over the network. Its account stands in a file
  that only root can read (STORAGE_FILE).
- The board management (BMC) of a server knows the disks behind a RAID controller, also those in a shelf beside the server.
  Its account stands in the file that power.py reads.
- A server knows its own shelves and pools. scripts/disk-states.py writes them down there, and Prometheus brings them.

Whatever they say becomes a list of boxes. A box is a shelf, an array or the front of a server, and it holds one bay after the
other, the empty ones too. Somebody will pull a disk because of what stands here, so nothing is guessed: a word that nobody
knows and an answer that is too old are "unknown".

Nothing here runs a command. The questions go through a function that is passed in, and web() is the real one. Passwords, keys
and addresses that hold them never get into a text that leaves this file, not even into that of an exception.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import http.client
import json
import logging
import math
import os
import re
import ssl
import sys
import threading
import time
import traceback
import zlib
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Mapping
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, tzinfo
from typing import Any, NamedTuple
from urllib.parse import quote, unquote, urljoin, urlsplit

from backend import hardware, power, watched


log = logging.getLogger("uvicorn.error")

STORAGE_FILE = "/etc/d-aquila/storage.conf"
WORST_FIRST = ("failed", "rebuild", "warn", "spare", "ok", "unknown", "empty")
MOST_BAYS = 400  # No box is larger. A number beyond this is a mistake.
DAY = 86400.0

Bay = dict[str, Any]
Box = dict[str, Any]
# (url, headers, body=None) -> (status, headers, text). It raises OSError when nobody answers.
Ask = Callable[..., tuple[int, Mapping[str, str], str]]


# ---------------------------------------------------------------------------
# Reading what devices say
# ---------------------------------------------------------------------------


def number(value: Any) -> float | None:
    """A number, also from a text such as "70%". None for everything else, so that nothing strange gets to the page."""
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        found = float(value.strip().rstrip("%") if isinstance(value, str) else value)
    except (ValueError, OverflowError):
        return None
    return found if math.isfinite(found) else None


def whole(value: Any) -> int | None:
    found = number(value)
    return None if found is None else int(found)


def bay_number(value: Any) -> int | None:
    """No box has a bay below 0 or beyond MOST_BAYS, so such a number says nothing."""
    found = whole(value)
    return found if found is not None and 0 <= found <= MOST_BAYS else None


def words(value: Any) -> str:
    """A text in one line, short enough for a page. "" for everything that is no text."""
    return " ".join(str(value).split())[:200] if isinstance(value, (str, int)) and not isinstance(value, bool) else ""


def plain(word: Any) -> str:
    """The makers write one word in many ways: NonRAID, Non-RAID, non raid."""
    return re.sub(r"[\W_]+", "", words(word)).lower()


def part(answer: Any, *names: str) -> dict[str, Any]:
    """What stands deeper in an answer. An empty one when it is not there."""
    for name in names:
        answer = answer.get(name) if isinstance(answer, dict) else None
    return answer if isinstance(answer, dict) else {}


def rows(value: Any) -> list[dict[str, Any]]:
    return [row for row in value if isinstance(row, dict)] if isinstance(value, list) else []


def answer_in(text: str) -> dict[str, Any]:
    """The JSON of an answer, {} when it is something else. An old iDRAC writes an error before its answer, both in one text."""
    found, place, reader = [], text.find("{"), json.JSONDecoder()
    while place >= 0:
        try:
            value, place = reader.raw_decode(text, place)
        except (ValueError, RecursionError):
            break
        found.append(value)
        place = text.find("{", place)
    return next((value for value in reversed(found) if "error" not in value), found[-1] if found else {})


def maker(name: Any) -> str:
    """Dell writes itself as "Dell Inc.", "DellEMC" and "DELL EMC"."""
    name = hardware.clean(words(name))
    return "Dell" if name.lower().startswith("dell") else name


def short(server: str) -> str:
    """The way the whole page calls a server: "oss01" of "oss01.cluster". An address stays as it is."""
    return server if watched.is_address(server) else server.split(".")[0]


def clock(when: float, zone: tzinfo | None, day: bool = True) -> str:
    return datetime.fromtimestamp(when, zone).strftime("%Y-%m-%d %H:%M" if day else "%H:%M")


# ---------------------------------------------------------------------------
# What a box looks like
# ---------------------------------------------------------------------------


# What "maker model" looks like, from how many bays on this line counts, the height, the rows of every drawer or of the whole front, which
# way the numbers run, whether the disks stand, and whether somebody read the numbers in a manual or a drawing. Where nobody did, it is how
# such boxes usually are. The first line with room for all bays counts.
SHAPES = [(re.compile(pattern, re.I), *rest) for pattern, *rest in (
    # Drawers. The numbers run on from one to the next.
    (r"5u84|\bme(484|[45]084)|\bmd1280|\bd3284", 0, 5, [[14, 14, 14]] * 2, "row", False, True),
    (r"\bd6020", 0, 5, [[7] * 5] * 2, "row", False, False),
    (r"\bd[es]460", 0, 4, [[4, 4, 4]] * 5, "column", False, True),
    # Disks from above, the first row at the front.
    (r"h4060-j|udata60|r0904-f[01]001-01", 0, 4, [[12] * 5], "row", False, True),
    (r"h4102-j", 0, 4, [[14] * 3 + [12] * 5], "row", False, True),
    (r"[nv]ds-41022-bb", 0, 4, [[15, 15, 13, 13, 13, 11, 11, 11]], "row", False, True),
    (r"4u106", 0, 4, [[14] * 2 + [13] * 6], "row", False, False),
    (r"\bsc947", 0, 4, [[12] * 5], "row", False, False),
    # Disks from the front.
    (r"\bmsa\b", 0, 2, [[4, 4, 4]], "row", False, True),
    (r"\bmsa\b", 0, 2, [[24]], "row", True, True),
    (r"\bme(424|[45]024)|\bmd1[24]20|\bde224|\bd1224|2u24", 0, 2, [[24]], "row", True, True),
    (r"\bd3710", 0, 2, [[25]], "row", True, True),
    (r"\bmd1[24]00", 0, 2, [[4, 4, 4]], "column", False, False),
    (r"\bme(412|[45]012)|\bd3610|\bd1212|\bde212|2u12|\bx2012|\bsc826", 0, 2, [[4, 4, 4]], "row", False, False),
    (r"\b4024j|\bsc846", 0, 4, [[4] * 6], "row", False, False),
    (r"\bsc847", 0, 4, [[3] * 7], "row", False, False),  # The rear of it. The front is an enclosure of its own.
    (r"\bsc847", 0, 4, [[4] * 6], "row", False, False),
    # Servers for 3.5 inch disks.
    (r"poweredge r7[46]0xd2", 13, 2, [[4, 4, 4]] * 2, "column", False, False),
    (r"poweredge r[57]\d\d", 9, 2, [[4, 4, 4]], "column", False, False),
    (r"poweredge xe7100", 25, 5, [[10] * 10], "row", False, False),
)]


def in_rows(bays: int, width: int) -> list[int]:
    """Full rows, and what is left over in a last one."""
    return [width] * (bays // width) + ([bays % width] if bays % width else [])


def usual_rows(bays: int, units: int, small: bool | None) -> tuple[list[list[int]], bool]:
    """The rows of a box that nobody has described, and whether its disks stand."""
    if units == 1:
        return [in_rows(bays, bays if bays <= 4 else (bays + 1) // 2)], False
    if units == 2 and bays <= 25 and (small or bays > 12):
        return [[bays]], True
    if bays <= 24:
        return [in_rows(bays, 4)], False
    if bays == 84:
        return [[14, 14, 14], [14, 14, 14]], False
    if bays in {102, 106}:
        return [[14, 14, 14, 12, 12, 12, 12, 12] if bays == 102 else [14, 14, 13, 13, 13, 13, 13, 13]], False
    return [in_rows(bays, 15 if bays == 90 else 14 if units == 5 else 12)], False


def shape_of(vendor: str, model: str, bays: int, units: int | None = None, small: bool | None = None) -> dict[str, Any]:
    """How high a box is, and how its bays lie: from its model where somebody knows it, else the way most boxes of this size look.

    "small" says that its disks are known to be 2.5 inch ones. In a server of two units those stand in one row, however few they are.
    """
    for pattern, least, height, groups, order, upright, sure in SHAPES:
        if pattern.search(f"{vendor} {model}") and least <= bays <= sum(map(sum, groups)) and not (small and least):
            shape = {"groups": [list(group) for group in groups], "order": order, "upright": upright, "sure": sure}
            return {"units": units or height, "units_from": "model", "shape": shape}
    height = units or (5 if bays in {70, 84} else 2 if bays <= 25 else 4)
    groups, upright = usual_rows(max(bays, 1), height, small)
    return {"units": height, "units_from": "model" if units else "guess", "shape": {"groups": groups, "order": "row", "upright": upright, "sure": False}}


# ---------------------------------------------------------------------------
# Boxes and bays
# ---------------------------------------------------------------------------


# What says which disk it is, and not how it is.
DESCRIBES = ("size", "model", "serial", "device", "group")


def make_bay(slot: int, state: str, why: str = "", **more: Any) -> Bay:
    return {"slot": slot, "state": state, "size": None, "model": "", "serial": "", "heat": None, "why": why, "percent": None, "device": "", "group": "", **more}


def make_box(key: str, source: str, looked: float, bays: list[Bay], shape: dict[str, Any], *, vendor: str, model: str, name: str = "", host: str = "", inside: bool = False) -> Box:
    return {"id": key, "host": host, "inside": inside, "name": name, "vendor": vendor, "model": model, **shape, "slots": bays, "source": source, "looked": looked}


def has_disk(bay: Bay) -> bool:
    return bool(bay["model"] or bay["serial"]) if bay["state"] == "unknown" else bay["state"] != "empty"


NOT_LISTED, NO_NEWS, SERVER_OFF = "not listed", "no news", "the server is off"
GONE, TAKEN_OUT = "gone since", "taken out"  # A server says so too when a disk is not there any more.


def all_bays(bays: Iterable[Bay], count: int, first: int, otherwise: str) -> list[Bay]:
    """Every bay of a box, in the order of the numbers. The ones that the source left out get the state that is passed."""
    there = {bay["slot"]: bay for bay in bays}
    slot = first
    while len(there) < min(count, MOST_BAYS):
        there.setdefault(slot, make_bay(slot, otherwise, NOT_LISTED if otherwise == "unknown" else ""))
        slot += 1
    return [there[slot] for slot in sorted(there)]


def is_gap(bay: Bay) -> bool:
    """A bay without a disk, as far as its source can say."""
    return bay["state"] == "empty" or bay["why"] == NOT_LISTED


def quiet(box: Box, why: str) -> Box:
    """A box of which nobody knows how it is now. Which disks are in it stays readable."""
    return {**box, "slots": [{**bay, "state": "unknown", "why": why, "heat": None, "percent": None} for bay in box["slots"]]}


def is_there(bay: Bay) -> bool:
    """Whether somebody sees this disk now, and does not only remember it."""
    return bay["state"] not in {"empty", "unknown"} and not bay["why"].startswith((GONE, TAKEN_OUT))


def is_quiet(bay: Bay) -> bool:
    return bay["state"] == "unknown" and bay["why"].startswith((NO_NEWS, SERVER_OFF))


def outdated(box: Box, now: float, zone: tzinfo | None) -> Box:
    looked = box["looked"]
    return quiet(box, f"{NO_NEWS} since {clock(looked, zone, day=now - looked >= DAY)}" if looked else NO_NEWS)


NO_SERIAL = re.compile(r"0*|X{3,}|N/?A|NONE|NULL|UNKNOWN|NOT (AVAILABLE|SPECIFIED)|REDACTED")


def serial_of(bay: Mapping[str, Any]) -> str:
    """The serial number the way it is compared. "" when it says nothing."""
    serial = bay["serial"].strip().upper()
    return "" if NO_SERIAL.fullmatch(serial) else serial


def one_serial(one: str, other: str) -> bool:
    """Linux and a BMC may write one serial number in different lengths."""
    if len(one) > len(other):
        one, other = other, one
    return other.startswith(one) if len(one) >= 8 else bool(one) and one == other


class BySerial:
    """Finds what belongs to a serial number. They are kept by how they begin, because comparing each with each takes long."""

    def __init__(self) -> None:
        self.alike: dict[str, list[tuple[str, Any]]] = {}

    def add(self, serial: str, what: Any) -> None:
        self.alike.setdefault(serial[:8], []).append((serial, what))

    def find(self, serial: str) -> list[Any]:
        return [what for other, what in self.alike.get(serial[:8], ()) if one_serial(serial, other)]


# ---------------------------------------------------------------------------
# What the servers write down themselves
# ---------------------------------------------------------------------------


NEWS_FOR = 300.0  # So old the word of a server may be, in seconds. It writes a new one every minute.
WORLD_WIDE = re.compile(r"0x0*[1-9a-f][0-9a-f]*")


def of_servers(series: Iterable[Mapping[str, Any]], now: float, zone: tzinfo | None = None) -> list[Box]:
    """The boxes in the metrics of scripts/disk-states.py: {"metric": {labels}, "value": 1.0}. The label "server" says from whom they are."""
    read: dict[str, float] = {}
    about: dict[tuple[str, str], Mapping[str, str]] = {}
    bays: dict[tuple[str, str], dict[int, Bay]] = {}
    values: dict[tuple[Any, ...], float | None] = {}
    for row in series:
        labels, value = row["metric"], number(row["value"])
        kind, server, slot = labels.get("__name__", ""), short(labels.get("server", "")), bay_number(labels.get("slot"))
        box = (server, labels.get("box", ""))
        if kind == "d_aquila_disks_read_seconds":
            read[server] = max(value or 0.0, read.get(server, 0.0))
        elif kind == "d_aquila_disk_box":
            about[box] = labels
        elif kind == "d_aquila_disk" and slot is not None:
            state, why = labels.get("state", ""), words(labels.get("why"))
            if state not in WORST_FIRST:
                state, why = "unknown", f'says "{words(state)}"'
            there = bays.setdefault(box, {}).get(slot)
            if not there or WORST_FIRST.index(state) < WORST_FIRST.index(there["state"]):
                texts = {name: words(labels.get(name)) for name in DESCRIBES[1:]}
                bays[box][slot] = make_bay(slot, state, why, size=whole(labels.get("bytes")) or None, **texts)
        elif slot is not None:
            values[(kind, box, slot)] = value
    found = []
    for box in {**about, **bays}:
        server, name = box
        labels, there = about.get(box, {}), bays.get(box, {})
        for slot, bay in there.items():
            bay["heat"], bay["percent"] = values.get(("d_aquila_disk_celsius", box, slot)), values.get(("d_aquila_disk_rebuilt_percent", box, slot))
        vendor, model = words(labels.get("vendor")), words(labels.get("model"))
        inside = labels.get("inside") == "1" if labels else name == "inside"
        # A RAID controller lists only disks. Then a gap is an empty bay as well.
        otherwise = "empty" if labels.get("whole") == "1" or name.startswith("raid") else "unknown"
        count = max(whole(labels.get("bays")) or 0, len(there))
        # Only the numbers themselves tell whether the first bay is 0 or 1. HPE begins with 1.
        first = 0 if 0 in there or (max(there, default=0) < count and not plain(vendor).startswith("hp")) else 1
        slots = all_bays(there.values(), count, first, otherwise)
        if not slots:
            continue
        # Every server that sees a shelf reads the same number from it. The front of a server often has one that its twin has as well.
        key = name.lower() if WORLD_WIDE.fullmatch(name.lower()) and not inside else f"{server}/{name}"
        one = make_box(key, "server", read.get(server, 0.0), slots, shape_of(vendor, model, len(slots)), vendor=vendor, model=model, host=server, inside=inside)
        found.append(one if now - one["looked"] <= NEWS_FOR else outdated(one, now, zone))
    return found


# ---------------------------------------------------------------------------
# Whoever is asked over the network
# ---------------------------------------------------------------------------


class Refused(Exception):
    """The account is not the right one."""


class Without(Exception):
    """Somebody answers, but he knows nothing of disks."""


def basic(board: power.Board) -> str:
    return "Basic " + base64.b64encode(f"{board.user}:{board.password}".encode()).decode()


class Known:
    """A board, and what is remembered of it between two looks. It holds the password, so it never becomes a text."""

    def __init__(self, board: power.Board) -> None:
        self.board = board
        self.state = ""
        self.due = -math.inf
        self.answer: tuple[float, list[Box]] | None = None  # When it was asked, and what it said. Only the last complete answer.
        self.notes: dict[str, Any] = {}  # Its key, and how it wants to be asked.
        self.slow: dict[str, tuple[float, Any]] = {}  # What hardly ever changes, and when it was asked.
        self.strange = ""  # What the log knows already.


class Talk:
    """The questions of one look at one address. They end after a while, however slowly somebody answers."""

    def __init__(self, ask: Ask, address: str, until: float) -> None:
        self.ask = ask
        self.address = address
        self.place = f"https://[{address}]" if ":" in address and watched.is_address(address) else f"https://{address}"
        self.until = until
        self.signed_in = False

    def say(self, path: str, headers: dict[str, str], *body: str | None) -> tuple[int, Mapping[str, str], str]:
        if time.monotonic() > self.until:
            raise TimeoutError("this takes too long")
        return self.ask(self.place + path, headers, *body)


class Turns:
    """Several sources ask the same boards. They do it one after the other, and nobody tries a password again that was wrong for another one."""

    def __init__(self) -> None:
        self._locks: dict[str, threading.Lock] = {}
        self._shut: dict[power.Board, float] = {}
        self._keys: dict[power.Board, tuple[str, str]] = {}

    def at(self, board: power.Board) -> threading.Lock:
        return self._locks.setdefault(board.address, threading.Lock())

    def shut(self, board: power.Board, until: float) -> None:
        self._shut[board] = until

    def opens(self, board: power.Board) -> float:
        return self._shut.get(board, -math.inf)

    def key(self, board: power.Board) -> tuple[str, str]:
        """The session that is open at this board, and where it lives. A board has room for a few of them, so all sources share one."""
        return self._keys.get(board, ("", ""))

    def keep(self, board: power.Board, key: tuple[str, str]) -> None:
        if key[0]:
            self._keys[board] = key
        else:
            self._keys.pop(board, None)

    def leave(self, ask: Ask, wait: float, stay: Iterable[power.Board] = ()) -> None:
        """Close the sessions, except those at the boards that stay. One that is left behind takes the place of a person for half an hour."""
        def close(board: power.Board, key: tuple[str, str]) -> None:
            with contextlib.suppress(Exception):  # It ends by itself as well.
                Talk(ask, board.address, math.inf).say(key[1], {"Accept": "application/json", "X-Auth-Token": key[0]}, None, "DELETE")
            getattr(ask, "close", lambda: None)()

        there = set(stay)
        closing = [threading.Thread(target=close, args=(board, self._keys.pop(board)), daemon=True) for board in list(self._keys) if board not in there]
        for thread in closing:
            thread.start()
        until = time.monotonic() + wait
        for thread in closing:
            thread.join(max(0.0, until - time.monotonic()))


class Sources:
    """Who is due, what everybody said last, and who says nothing."""

    ABOUT = "disks"

    PAUSES: dict[str, float] = {}  # Seconds until somebody is asked again.
    GOOD_FOR = 0.0  # So long the last answer counts when no new one comes.
    LONGEST = 0.0  # So long one look at one board may take.

    def __init__(self, ask: Ask, zone: tzinfo | None = None, turns: Turns | None = None) -> None:
        self.ask = ask
        self.turns = turns or Turns()
        self.zone = zone  # For the times that people read. None is the zone of this program, which in a container is seldom theirs.
        self._known: dict[str, Known] = {}

    def _read(self, known: Known, until: float) -> list[Box]:
        """All boxes of one board. Raises Refused, Without, or OSError when there is no complete answer."""
        raise NotImplementedError

    def _look(self, known: Known) -> None:
        with self.turns.at(known.board):
            opens = self.turns.opens(known.board)
            if time.monotonic() < opens:
                known.state, known.due = "refused", opens
                return
            known.notes["token"], known.notes["session"] = self.turns.key(known.board)
            self._look_now(known)
            self.turns.keep(known.board, (known.notes.get("token", ""), known.notes.get("session", "")))
            if known.state == "refused" and not known.notes.get("let in"):
                self.turns.shut(known.board, known.due)

    def _look_now(self, known: Known) -> None:
        began, strange = time.monotonic(), ""
        try:
            known.answer = began, self._read(known, began + self.LONGEST)
            state = "ok"
        except Refused:
            state = "refused"
        except Without:
            state = "silent" if known.answer else "without"  # One that knew it before is only starting anew.
        except OSError:
            state = "silent"
        except Exception as exc:  # noqa: BLE001 - one strange answer must not stop the others. The text of the exception may hold a secret, so it is not told.
            own = {__file__, getattr(sys.modules.get(type(self).__module__), "__file__", __file__)}
            place = next((f"line {frame.lineno} of {os.path.basename(frame.filename)}" for frame in reversed(traceback.extract_tb(exc.__traceback__)) if frame.filename in own), "?")
            state, strange = "silent", f"{type(exc).__name__} in {place}"
        getattr(self.ask, "close", lambda: None)()
        if strange and strange != known.strange:
            log.error("Could not understand what %s says about its %s (%s)", known.board.server, self.ABOUT, strange)
        known.strange = strange
        if state != "ok":
            self._start_over(known)
        known.state = state
        # Whoever calls every minute is not exact to the second. After a wrong password every second counts: many lock an account after a few of them.
        known.due = began + self.PAUSES[state] - 0.5 if state in {"ok", "silent"} else time.monotonic() + self.PAUSES[state]

    @staticmethod
    def _start_over(known: Known) -> None:
        """Whoever was away may be another one now."""
        known.slow.clear()

    def look(self, boards: Iterable[power.Board]) -> None:
        """Ask all that are due. This is called again and again; how often somebody is really asked depends on what he said last."""
        now, known = time.monotonic(), {}
        for board in boards:
            before = self._known.get(board.server)
            known[board.server] = before if before and before.board == board else Known(board)  # One with another password begins anew.
        self._known = known
        with ThreadPoolExecutor(max_workers=32) as pool:
            list(pool.map(self._look, [one for one in known.values() if now >= one.due]))

    def _fresh(self, known: Known) -> bool:
        return known.answer is not None and time.monotonic() - known.answer[0] < self.GOOD_FOR

    def boxes(self) -> list[Box]:
        """The last good answers. An old one still tells which disks there are, but no longer how they are."""
        now, found = time.time(), []
        for known in self._known.values():
            for box in known.answer[1] if known.answer else []:
                found.append(box if self._fresh(known) else outdated(box, now, self.zone))
        return found

    def trouble(self) -> dict[str, list[str]]:
        """Who says nothing: because nobody answers, because the account is not the right one, or because they do not know it.

        One that misses a question now and then is no trouble.
        """
        now = [(name, known.state) for name, known in self._known.items() if not (known.state == "silent" and self._fresh(known))]
        return {state: sorted(name for name, its in now if its == state) for state in ("silent", "refused", "without")}


# ---------------------------------------------------------------------------
# Arrays with controllers of their own
# ---------------------------------------------------------------------------


SETTINGS = {"user", "password", "cipher", "accounts"}
TWO_ADDRESSES = re.compile(r"(\s*\S+\s+[^\s,]+)\s*,\s*([^\s,]+)")
# power.boards() takes one address. It lets these signs pass, and no real address holds them.
BOTH = "]:]"


def arrays_in(text: str, read_accounts: Callable[[str], str] = lambda path: "") -> tuple[list[power.Board], list[int]]:
    """The arrays in STORAGE_FILE, and the numbers of the lines that say nothing. It is written like the file with the boards of the servers.

        user      monitor
        password  the password of this account
        me5-1     10.0.0.21,10.0.0.22

    An array has two controllers, and each of them knows all disks. The second address is asked when the first one does not answer.
    """
    lines = []
    for line in text.splitlines():
        two = TWO_ADDRESSES.match(line)
        if two and line.split()[0].lower().rstrip(":=") not in SETTINGS:  # A password may hold a comma as well.
            second = two[2].strip("[]")
            line = f"{two[1]}{BOTH}{second}{line[two.end():]}" if power.ADDRESS.fullmatch(second) else line.split()[0]
        lines.append(line)
    boards, wrong = power.boards("\n".join(lines), read_accounts)
    return [board._replace(address=board.address.replace(BOTH, ",")) for board in boards], wrong


# Everything that an array is ever asked. The same door takes orders as well, so these words are fixed and nothing from outside gets into them.
ENCLOSURES, PLACES, DRIVES, SYSTEM = "/api/show/enclosures", "/api/show/disks/encl", "/api/show/disks", "/api/show/system"
# What an array says when it does not know a key any more.
FORGOTTEN = re.compile(r"session|log ?in|logged|authenticat|authori[sz]", re.I)
STATUS = {0: "Unsupported", 1: "Up", 2: "Error", 3: "Warning", 4: "Unrecoverable", 5: "Not Present", 6: "Unknown", 7: "Unavailable", 20: "Spun Down"}
BROKEN, DOUBTFUL = {"Error", "Unrecoverable", "Unavailable"}, {"Unsupported", "Warning"}
SPARE, LEFT_OVER, GIVEN_UP, UNUSABLE = 3, 5, 7, 8  # "usage-numeric". Every other number is a way to use the disk.
USELESS = {LEFT_OVER: "left over from a disk group", GIVEN_UP: "the array has given it up", UNUSABLE: "the array cannot use it"}
REBUILD_LIGHT, FAULT_LIGHT, WARNING_LIGHT = 2, 4, 8  # Bits of "led-status-numeric".
REBUILDS = {3, 15}  # "job-running-numeric" of a group that is rebuilt after a disk failed, or before that. A scrub (6) is nothing special.
TARGET = 2  # "recon-state-numeric" of the disk that is filled. 1 is the one that its data come from.
# Bits of "extended-status": why an array does not use a disk any more.
REASONS = (
    (0x400, "hardware failure"), (0x100, "medium errors"), (0x200, "predicted failure"), (0x40000000, "timed out"), (0x2, "the SSD is worn out"), (0x20, "the rebuild failed"),
    (0x10, "switched off by somebody"), (0x80, "was missing before"), (0x40, "left over from a disk group"), (0x40000, "recovered errors"), (0x200000, "the SSD is nearly worn out"),
)


def verdicts(answer: dict[str, Any]) -> list[tuple[bool, str]]:
    """Whether an array did what it was asked, and its words. When there are several, the last one is about the whole question."""
    found = []
    for said in rows(answer.get("status")):
        kind = whole(said.get("response-type-numeric"))
        found.append((said.get("response-type") == "Success" if kind is None else kind == 0, str(said.get("response") or "").strip()))
    return found or [(bool(answer), "")]  # Without any verdict, an answer with something in it is a good one.


def being_filled(drives: list[dict[str, Any]]) -> set[int]:
    """The places in the list of the disks that are filled right now. The job stands on every disk of a group, so where the array names a target, only that one counts."""
    def is_target(drive: dict[str, Any]) -> bool:
        return TARGET in {whole(drive.get("recon-state-numeric")), whole(drive.get("copyback-state-numeric"))} or bool((whole(drive.get("led-status-numeric")) or 0) & REBUILD_LIGHT)

    targets = {place for place, drive in enumerate(drives) if is_target(drive)}
    named = {drives[place].get("disk-group") for place in targets}
    return targets | {place for place, drive in enumerate(drives) if whole(drive.get("job-running-numeric")) in REBUILDS and drive.get("disk-group") not in named}


def state_in_an_array(drive: dict[str, Any], status: set[str], filling: bool) -> tuple[str, str]:
    """How a disk is, and why, from the numbers of the array and its words for the disk and its bay."""
    health, usage = whole(drive.get("health-numeric")), whole(drive.get("usage-numeric"))
    light, extended = whole(drive.get("led-status-numeric")) or 0, whole(drive.get("extended-status")) or 0
    if usage == GIVEN_UP or health == 2 or light & FAULT_LIGHT or status & BROKEN:
        state = "failed"
    elif filling:
        state = "rebuild"
    elif usage in USELESS or health == 1 or light & WARNING_LIGHT or status & DOUBTFUL:
        state = "warn"
    elif health == 0 and not status & {"Not Present", "Unknown"}:
        return ("spare" if usage == SPARE or re.search(r"\bSP\b|spare", words(drive.get("usage")), re.I) else "ok"), ""
    else:
        state = "unknown"
    reasons = (
        words(drive.get("health-reason")) if health else "",  # A healthy disk has one too: "The component is healthy."
        ", ".join(reason for bit, reason in REASONS if extended & bit),
        USELESS.get(usage, ""),
        "fault light" if light & FAULT_LIGHT else "predicted failure" if light & WARNING_LIGHT else "",
        "" if drive or state != "unknown" else "not in the list of disks",
        ", ".join(sorted(status - {"Up"})),
        "" if state == "rebuild" else "no word about its health",
    )
    return state, next(filter(None, reasons), "")


def bay_of_an_array(slot: int, drive: dict[str, Any], place: dict[str, Any], filling: bool) -> Bay:
    """One bay, from what the array says about the disk in it and about the bay itself. One of the two may be missing."""
    status = {words(drive.get("status")), STATUS.get(whole(place.get("status-numeric")), words(place.get("status")))} - {""}
    if not drive and status <= {"Not Present"}:
        return make_bay(slot, "empty")
    state, why = state_in_an_array(drive, status, filling)
    about = {**place, **{name: value for name, value in drive.items() if value not in ("", None)}}
    heat, pool = number(drive.get("temperature-numeric")), (words(drive.get("storage-pool-name")), words(drive.get("disk-group")))
    return make_bay(
        slot, state, why,
        size=(whole(about.get("size-numeric")) or 0) * (whole(about.get("blocksize")) or 512) or None,  # It counts blocks.
        model=words(about.get("model")), serial=words(about.get("serial-number")), device=words(about.get("location")), group=" / ".join(dict.fromkeys(filter(None, pool))),
        heat=heat if heat and heat > 0 else None, percent=number(drive.get("current-job-completion")) if state == "rebuild" else None,
    )


def shape_of_an_enclosure(vendor: str, model: str, about: dict[str, Any], bays: int) -> dict[str, Any]:
    """An array knows its height ("5U84-12G") and its own rows. What stands in a manual is still better: this 5U84 says "by column" and counts by row."""
    midplane = words(about.get("midplane-type"))
    units = re.match(r"(\d+)U\d+", midplane)
    known = shape_of(vendor, f"{model} {midplane}", bays, int(units[1]) if units else None)
    grid = [(whole(drawer.get("rows")) or 0, whole(drawer.get("columns")) or 0) for drawer in rows(about.get("drawers")) or [about]]
    if known["shape"]["sure"] or not bays <= sum(high * wide for high, wide in grid) <= MOST_BAYS:
        return known
    order = "column" if whole(about.get("enclosure-arrangement-numeric")) == 0 else "row"
    upright, one_row = whole(about.get("drive-orientation-numeric")) == 0, all(high == 1 for high, _ in grid)
    return {**known, "shape": {"groups": [[wide] * high for high, wide in grid], "order": order, "upright": upright, "sure": one_row}}


def by_bay(answer: Iterable[tuple[Any, dict[str, Any]]]) -> dict[int, dict[int, tuple[Any, dict[str, Any]]]]:
    """The rows of an answer by enclosure and bay."""
    found: dict[int, dict[int, tuple[Any, dict[str, Any]]]] = {}
    for mark, row in answer:
        enclosure, slot = whole(row.get("enclosure-id")), bay_number(row.get("slot"))
        if enclosure is not None and slot is not None:
            found.setdefault(enclosure, {})[slot] = mark, row
    return found


def boxes_of_an_array(name: str, system: dict[str, Any], enclosures: list[dict[str, Any]], places: list[dict[str, Any]], drives: list[dict[str, Any]], looked: float) -> list[Box]:
    """One box for every enclosure. The one with the controllers is called like the array in the file, because that is the name somebody chose."""
    filling = being_filled(drives)
    described = {whole(row.get("enclosure-id")): row for row in enclosures}
    described.pop(None, None)
    disks, bays = by_bay(enumerate(drives)), by_bay((None, row) for row in places)
    numbers = sorted(described.keys() | disks.keys() | bays.keys())
    brand, product = words(system.get("product-brand")), words(system.get("product-id"))
    if brand and plain(brand.split()[0]) not in plain(product):
        product = f"{brand} {product}".strip()
    found = []
    for enclosure in numbers:
        about, its_disks, its_bays, main = described.get(enclosure, {}), disks.get(enclosure, {}), bays.get(enclosure, {}), enclosure == numbers[0]
        # Dell counts enclosures and bays from 0, HPE both from 1.
        first = min(its_bays) if its_bays else 0 if 0 in its_disks or numbers[0] == 0 else 1
        slots = []
        for slot in its_disks.keys() | its_bays.keys():
            (mark, drive), (_, place) = its_disks.get(slot, (None, {})), its_bays.get(slot, (None, {}))
            slots.append(bay_of_an_array(slot, drive, place, mark in filling))
        slots = all_bays(slots, whole(about.get("slots")) or 0, first, "empty")
        if not slots:
            continue
        vendor, model = maker(about.get("vendor") or system.get("vendor-name")), (product if main else "") or words(about.get("model"))
        title = name if main else words(about.get("name")) or f"{name} enclosure {enclosure}"
        found.append(make_box(f"{name}/{enclosure}", "array", looked, slots, shape_of_an_enclosure(vendor, model, about, len(slots)), vendor=vendor, model=model, name=title))
    return found


class Arrays(Sources):
    """What the arrays say: Dell ME4 and ME5, HPE MSA and their relatives. Three short questions a minute, one after the other, with one login for all of them."""

    PAUSES = {"ok": 60.0, "silent": 120.0, "refused": 900.0, "without": 900.0}
    GOOD_FOR = 300.0
    LONGEST = 100.0

    def _read(self, known: Known, until: float) -> list[Box]:
        failure: Exception = OSError("no address")
        # The controller that answered last comes first. A wrong password is wrong for both, so the other one does not get to hear it.
        for address in sorted(filter(None, known.board.address.split(",")), key=lambda address: address != known.notes.get("address")):
            try:
                boxes = self._array(Talk(self.ask, address, until), known)
            except (Without, OSError) as exc:
                failure = exc
            else:
                known.notes["address"] = address
                return boxes
        raise failure

    def _array(self, talk: Talk, known: Known) -> list[Box]:
        looked = time.time()
        enclosures, drives = self._show(talk, known, ENCLOSURES), self._show(talk, known, DRIVES)
        if not enclosures:
            raise OSError("no enclosure")  # It is only starting. Every array has one.
        talk.signed_in = True  # The key is good, so from here on a "no" is about the question.
        places = self._maybe(talk, known, PLACES)  # Without it, a bay with no disk in the other list is an empty one.
        if "system" not in known.slow:
            system = self._maybe(talk, known, SYSTEM)
            if system:
                known.slow["system"] = time.monotonic(), system[0]
        return boxes_of_an_array(known.board.server, known.slow.get("system", (0, {}))[1], enclosures, places, drives, looked)

    def _maybe(self, talk: Talk, known: Known, path: str) -> list[dict[str, Any]]:
        """What an older array may not know, or not tell this account."""
        try:
            return self._show(talk, known, path)
        except (Refused, Without, OSError):
            return []

    def _show(self, talk: Talk, known: Known, path: str) -> list[dict[str, Any]]:
        """The rows of one answer. When the array has forgotten the key, there is one new login, and not more in one look."""
        keys = known.notes.setdefault("keys", {})
        while True:
            if talk.address not in keys:
                keys[talk.address] = self._login(talk, known)
                talk.signed_in = True
            status, _, text = talk.say(path, {"datatype": "json", "sessionKey": keys[talk.address]})
            answer = answer_in(text)
            fine, said = verdicts(answer)[-1]
            if status == 200 and fine:
                return next((rows(value) for name, value in answer.items() if name != "status" and isinstance(value, list)), [])
            if status in {401, 403} or FORGOTTEN.search(said):
                if talk.signed_in:
                    raise Refused
                del keys[talk.address]
            elif status == 200 and not answer:
                raise Without
            else:
                raise OSError("the array did not do it")

    @staticmethod
    def _login(talk: Talk, known: Known) -> str:
        """A key for the next questions. Older arrays want the hash of the account in the address. That is as good as the password, so this address is as secret."""
        board = known.board
        ways = {
            "basic": ("/api/login", {"Authorization": basic(board)}),
            "hash": (f"/api/login/{hashlib.sha256(f'{board.user}_{board.password}'.encode()).hexdigest()}", {}),
        }
        refused = False
        for way in sorted(ways, key=lambda way: way != known.notes.get("way", "basic")):
            path, headers = ways[way]
            status, _, text = talk.say(path, {"datatype": "json", **headers})
            if status >= 500:
                raise OSError(f"HTTP {status}")
            answer = answer_in(text)
            key = next((said for fine, said in verdicts(answer) if fine and said and " " not in said), "")
            if status == 200 and key:
                known.notes["way"] = way
                return key
            refused = refused or status in {401, 403} or "status" in answer
        raise Refused if refused else Without


# ---------------------------------------------------------------------------
# What the makers of servers call things
# ---------------------------------------------------------------------------


# One with "" says nothing about the disk itself. One that is not here is told as it is, and the disk is "unknown".
HEALTH = {"ok": "ok", "warning": "warn", "critical": "failed"}
STATE = {
    "enabled": "", "standbyoffline": "", "updating": "", "starting": "", "intest": "", "absent": "empty", "standbyspare": "spare",
    "disabled": "warn", "unavailableoffline": "warn", "degraded": "warn",
}
RAID = {
    "online": "ok", "nonraid": "ok", "ready": "ok", "failed": "failed", "missing": "failed", "unconfiguredbad": "failed", "rebuilding": "rebuild",
    "offline": "warn", "blocked": "warn", "degraded": "warn", "foreign": "warn",
}
# These only add something to the ones above. "InAFailedArray" is about the other disks of its group.
LIGHT = {"ok": "ok", "fail": "failed", "rebuild": "rebuild", "predictivefailureanalysis": "warn", "hotspare": "spare"}
HPE_REASON = {
    "failed": "failed", "unrecoverable": "failed", "communicationfailure": "failed", "failedduetopredictivespareactivation": "failed", "rebuilding": "rebuild",
    "predictivefail": "warn", "notsupported": "warn", "sizenotvalid": "warn", "nonauthenticdrive": "warn", "carriercommunicationfailure": "warn", "erasefailed": "warn",
}
FILLING = re.compile(r"rebuild|copy ?back|replace", re.I)
OFF = {"Off", "PoweringOff", "PoweringOn"}

# Disk.Bay.5:Enclosure.Internal.0-1:RAID.Integrated.1-1, Disk.Bay.21:Enclosure.Internal.0-1 (at the processor), Disk.Direct.0-0:BOSS.Slot.6-1
DELL_PLACE = re.compile(r"Disk\.(?:Bay\.(\d+)|Direct\.(\d+)-\d+):(.+)")
# "SATA Drive Box 3 Bay 4", "Slot=0:Port=1I:Box=1:Bay=4" and "1I:1:4". A port with an E leads out of the server.
HPE_PLACE = re.compile(r"(?:port\W*(\w+)\W+)?box\W*(\d+)\W+bay\W*(\d+)|^(\d+[IE]):(\d+):(\d+)$", re.I)
HPE_CAGE = re.compile(r"(\d+[IE]):(\d+)", re.I)
NUMBERED = re.compile(r"(?:bay|slot|disk|drive|nvme)[ ._:#=-]*(?:\d+:)*(\d+)", re.I)
# Some makers sell the right to ask. That is no wrong password.
LICENSE = re.compile(r"licen[cs]e", re.I)


def link(value: Any) -> str:
    """Where a part of an answer lives. Only places inside the BMC count, because the account goes along with every question."""
    place = value.get("@odata.id") if isinstance(value, dict) else None
    return place if isinstance(place, str) and place.startswith("/redfish/") else ""


def last(place: str) -> str:
    return unquote(place.rstrip("/").rpartition("/")[2])


def only_link(value: dict[str, Any]) -> bool:
    return len(value) == 1 and bool(link(value))


LISTS = ("Members", "Drives")
MOST_PAGES = 50  # No list is longer, except one of a BMC that went astray.


def is_complete(answer: dict[str, Any]) -> bool:
    """Whether a list is as long as it says itself. A disk that was only left out must not look like one that is gone."""
    return all(len(rows(answer.get(name))) >= (whole(answer.get(f"{name}@odata.count")) or 0) for name in LISTS)


def meaning(table: dict[str, str], word: Any, what: str) -> tuple[str, str]:
    return (table.get(plain(word), "unknown") if plain(word) else ""), f"{what} {words(word)}"


def state_in_a_bmc(drive: dict[str, Any]) -> tuple[str, str, float | None]:
    """How a disk is, why, and how far it is filled. Every maker has words of his own, and the worst of them counts."""
    dell, hpe, reasons = part(drive, "Oem", "Dell"), part(drive, "Oem", "Hpe"), drive.get("DiskDriveStatusReasons")
    physical, lenovo, light = part(dell, "DellPhysicalDisk"), part(drive, "Oem", "Lenovo").get("DriveStatus"), drive.get("StatusIndicator")
    status = part(hpe, "DriveStatus") or part(drive, "Status")
    raid = next((said for said in (physical.get("RaidStatus"), dell.get("RaidStatus"), part(dell, "DellPCIeSSD").get("RaidStatus")) if plain(said) not in {"", "unknown"}), None)
    jobs = [(physical.get("OperationName"), physical.get("OperationPercentCompletePercent")), *((job.get("OperationName"), job.get("PercentageComplete")) for job in rows(drive.get("Operations")))]
    filled = [number(percent) for name, percent in jobs if FILLING.search(words(name))]
    spare = plain(drive.get("HotspareType")) in {"global", "dedicated", "chassis"} or plain(drive.get("DiskDriveUse")) == "spare"
    found = [
        meaning(HEALTH, status.get("Health"), "health"),
        meaning(STATE, status.get("State"), "state"),
        meaning(RAID, raid, "RAID status"),
        (RAID.get(plain(lenovo), ""), f"status {words(lenovo)}"),
        (LIGHT.get(plain(light), ""), f"light {words(light)}"),
        *((HPE_REASON.get(plain(reason), ""), re.sub(r"(?<=[a-z])(?=[A-Z])", " ", words(reason)).lower()) for reason in (reasons if isinstance(reasons, list) else [])),
        ("warn" if drive.get("FailurePredicted") is True or "present" in plain(physical.get("PredictiveFailureState")) else "", "predicted failure"),
        ("rebuild" if filled else "", ""),
        ("spare" if spare else "", ""),
    ]
    said = {state for state, _ in found}
    # A word that nobody knows is not outdone by an "OK" beside it.
    state = next((state for state in ("empty", "failed", "rebuild", "warn", "unknown", "spare", "ok") if state in said), "unknown")
    if state in {"empty", "spare", "ok"}:
        return state, "", None
    why = [reason for one, reason in found if one in ({"unknown"} if state == "unknown" else {"failed", "warn"})]
    if state != "unknown":
        why.append(words(physical.get("ErrorDescription")))
    percent = next((percent for percent in filled if percent is not None), None) if state == "rebuild" else None
    return state, ", ".join(dict.fromkeys(filter(None, why))) or ("" if state == "rebuild" else "no word about its health"), percent


def dell_cage(name: str) -> str:
    """Several controllers can share the bays of one server, so there the enclosure counts without its controller."""
    return re.sub(r"^(Enclosure\.Internal\.[\d-]+):.*", r"\1", name)


def hpe_cage(port: str, box: str, controller: str) -> tuple[str, bool]:
    """A cage in the server, or a shelf outside. The first bays of a cage often hang on one port and the rest on another."""
    return (f"{controller}:{port}:{box}", False) if port.endswith("E") else (f"box {box}", True)


def place_of(drive: dict[str, Any], controller: str) -> tuple[str, bool, int | None]:
    """The enclosure of a disk, whether that is the server itself, and the number of its bay. 0 is a number as well."""
    dell, where, spot = part(drive, "Oem", "Dell"), drive.get("Location"), part(drive, "PhysicalLocation", "PartLocation")
    labels = [words(label) for label in (spot.get("ServiceLabel"), *(row.get("Info") for row in rows(where)), where, part(drive, "PhysicalLocation").get("Info"), drive.get("Name"), drive.get("Id"))]
    numbers = [part(dell, "DellPhysicalDisk").get("Slot"), part(dell, "DellPCIeSSD").get("Slot"), spot.get("LocationOrdinalValue") if spot.get("LocationType") in {"Slot", "Bay"} else None]
    named, boxed = DELL_PLACE.match(words(drive.get("Id"))), next(filter(None, map(HPE_PLACE.search, labels)), None)
    if named:
        cage, inside = dell_cage(named[3]), "Enclosure.External" not in named[3]
        numbers.append(named[1] or named[2])
    elif boxed:
        cage, inside = hpe_cage((boxed[1] or boxed[4] or "").upper(), boxed[2] or boxed[5], controller)
        numbers.append(boxed[3] or boxed[6])
    else:
        cage, inside = last(link(part(drive, "Links", "Chassis"))), True
        numbers += [found[1] for found in map(NUMBERED.search, labels) if found]
    return cage, inside, next((slot for slot in map(bay_number, numbers) if slot is not None), None)


class Disk(NamedTuple):
    """A disk that a BMC lists, and where it sits."""

    cage: str  # The enclosure in the words of the BMC. "" when it only says that the disk is in the server.
    inside: bool
    slot: int | None
    controller: str
    chassis: str  # Where the BMC tells more about the enclosure.
    small: bool | None  # A 2.5 inch disk, if somebody says so.
    bay: Bay


def disk_of(drive: dict[str, Any], controller: str) -> Disk:
    cage, inside, slot = place_of(drive, controller)
    state, why, percent = ("unknown", drive["unreadable"], None) if "unreadable" in drive else state_in_a_bmc(drive)
    bay = make_bay(slot or 0, state, why)
    if state != "empty":
        volume = last(link(next(iter(rows(part(drive, "Links").get("Volumes"))), {}))).partition(":")[0]
        bay.update(
            size=whole(drive.get("CapacityBytes")) or (whole(drive.get("CapacityMiB")) or 0) * 1048576 or None, model=words(drive.get("Model")), serial=words(drive.get("SerialNumber")),
            heat=number(part(drive, "Oem", "Hpe").get("CurrentTemperatureCelsius")) or number(drive.get("CurrentTemperatureCelsius")) or None,
            percent=percent, group=f"volume {volume}" if volume.isdigit() else volume,
        )
    form = words(part(drive, "Oem", "Dell", "DellPhysicalDisk").get("DriveFormFactor")) or words(drive.get("FormFactor"))
    return Disk(cage, inside, slot, controller, link(part(drive, "Links", "Chassis")), bool(re.search(r"2[._]5|edsff", form, re.I)) if form else None, bay)


def in_cages(disks: Iterable[Disk]) -> dict[tuple[str, bool], list[Disk]]:
    """The disks by enclosure, one for every bay. A disk may be listed twice, and two disks may claim the same bay."""
    cages: dict[tuple[str, bool], dict[int, Disk]] = {}
    seen: dict[str, tuple[dict[int, Disk], int]] = {}
    for disk in sorted(disks, key=lambda disk: disk.bay["state"] == "empty"):
        if disk.bay["state"] == "empty":
            cages.setdefault((disk.cage, disk.inside), {}).setdefault(disk.slot, disk)  # Another controller may know the disk in it.
            continue
        serial = serial_of(disk.bay)
        bays, slot = seen.get(serial, ({}, 0)) if serial else ({}, 0)
        twin = bays.get(slot)
        if not twin or (twin.controller == disk.controller and slot != disk.slot):
            # A second disk with the same number sits behind another controller, where the numbers start anew.
            for cage in (disk.cage, f"{disk.cage} {disk.controller}".strip()):
                bays = cages.setdefault((cage, disk.inside), {})
                if disk.slot is not None and disk.slot not in bays:
                    slot = disk.slot
                    break
            else:
                slot = next(free for free in range(len(bays) + 1) if free not in bays)
            seen[serial], twin = (bays, slot), None
        if not twin or WORST_FIRST.index(disk.bay["state"]) < WORST_FIRST.index(twin.bay["state"]):
            bays[slot] = disk._replace(slot=slot, bay={**disk.bay, "slot": slot})
    return {cage: list(bays.values()) for cage, bays in cages.items() if bays}


def new_enough(system: dict[str, Any]) -> bool:
    """Whether a Dell may be asked about its enclosures. An iDRAC 8 can fall over that question and start anew. Newer ones came with the 14th generation."""
    age = re.match(r"(\d+)G", words(part(system, "Oem", "Dell", "DellSystem").get("SystemGeneration")))
    model = re.search(r"PowerEdge [A-Z]+\d(\d)", words(system.get("Model")))
    return int(age[1]) >= 14 if age else bool(model) and int(model[1]) >= 4


# ---------------------------------------------------------------------------
# The BMC of a server
# ---------------------------------------------------------------------------


ROOT, SYSTEMS = "/redfish/v1/", "/redfish/v1/Systems"


class Redfish(Talk):
    """The questions to one BMC. They only read. A session that was opened for them is the only thing that is ever made there, and Turns closes it."""

    def __init__(self, ask: Ask, known: Known, until: float) -> None:
        super().__init__(ask, known.board.address, until)
        self.known = known
        root = self.slowly(ROOT, self.root)
        can, hpe = part(root, "ProtocolFeaturesSupported", "ExpandQuery"), plain(root.get("Vendor")).startswith("hp") or "Hpe" in part(root, "Oem")
        # How it puts whole drives into one answer instead of links to them. HPE refuses every way but the first.
        self.way = "" if not any(can.values()) else "?$expand=." if hpe or not can.get("ExpandAll") else "?$expand=*($levels=1)" if can.get("Levels") else "?$expand=*"

    def slowly(self, name: str, ask: Callable[[], Any]) -> Any:
        """What hardly ever changes is asked once a day."""
        when, value = self.known.slow.get(name, (-math.inf, None))
        if time.monotonic() - when > DAY:
            value = ask()
            self.known.slow[name] = time.monotonic(), value
        return value

    def maybe(self, name: str, ask: Callable[[], dict[str, Any]]) -> dict[str, Any]:
        """The same for what is only good to know. A BMC that breaks down over it is spared this question for a day."""
        if not self.can(name):
            return {}
        try:
            return self.slowly(name, ask)
        except (TimeoutError, ConnectionError):
            self.cannot(name)
            raise
        except (Refused, Without, OSError):
            return self.known.slow.get(name, (0, {}))[1]

    def root(self) -> dict[str, Any]:
        """Who is there. This question needs no account, so nobody gets one who does not know Redfish."""
        try:
            status, _, text = self.say(ROOT, {"Accept": "application/json"})
        except (ConnectionRefusedError, ssl.SSLError):
            raise Without from None  # A BMC that only knows IPMI, or whose web page is older than every cipher that is left.
        answer = answer_in(text)
        if status >= 500:
            raise OSError(f"HTTP {status}")
        if status in {401, 403}:
            return {}  # It wants an account even for this. The next question brings one.
        if status == 200 and not answer and text.lstrip().startswith("{"):
            raise OSError("half an answer")
        if status != 200 or not answer.keys() & {"RedfishVersion", "Systems"}:
            raise Without
        return answer

    def get(self, place: str, way: str = "") -> tuple[int, dict[str, Any]]:
        while True:
            token = self.known.notes.get("token")
            account = {"X-Auth-Token": token} if token else {"Authorization": basic(self.known.board)}
            status, headers, text = self.say(quote(place, safe="/:@!$&'()*+,;=~%?") + way, {"Accept": "application/json", **account})
            if status in {429, 503}:
                raise OSError(f"HTTP {status}")
            if status not in {401, 403}:
                self.known.notes["let in"] = True  # So the account is a good one. If something is refused later, it is only that.
                return status, answer_in(text)
            if LICENSE.search(text):
                raise Without
            self.sign_in(status, headers)

    def sign_in(self, status: int, headers: Mapping[str, str]) -> None:
        """A BMC may have been told to take no account with a question, only a session. Then it does not offer "Basic" when it says no.

        There is one try in one look, because each of them may count as a wrong password.
        """
        if status == 403:
            raise Refused  # It knows the account, but does not let it see this.
        offers = next((value for name, value in headers.items() if name.lower() == "www-authenticate"), "")
        self.known.notes.pop("let in", None)
        had_one, place = self.known.notes.pop("token", None), link(part(self.slowly(ROOT, self.root), "Links", "Sessions"))
        if self.signed_in or not place or (not had_one and "basic" in offers.lower()):
            raise Refused
        self.signed_in = True
        account = json.dumps({"UserName": self.known.board.user, "Password": self.known.board.password})
        status, headers, _ = self.say(place, {"Accept": "application/json", "Content-Type": "application/json"}, account)
        token = next((value for name, value in headers.items() if name.lower() == "x-auth-token"), "")
        if status not in {200, 201} or not token:
            raise Refused
        # Some tell a whole address, and only the place in it counts.
        place = urlsplit(next((value for name, value in headers.items() if name.lower() == "location"), "")).path
        self.known.notes.update(token=token, session=place if link({"@odata.id": place}) else "")

    def page(self, place: str) -> dict[str, Any]:
        status, answer = self.get(place)
        if status == 404:
            raise FileNotFoundError("HTTP 404")
        if status != 200 or not answer or "error" in answer:
            raise OSError(f"HTTP {status}")
        return answer

    def needed(self, place: str) -> dict[str, Any]:
        """What stands at a place. A long list may come in several pages."""
        answer = page = self.page(place)
        asked = {place}  # Some lead back to a page that was there already, or count without end.
        while not is_complete(answer) and (following := link({"@odata.id": page.get("Members@odata.nextLink")})) and following not in asked and len(asked) < MOST_PAGES:
            asked.add(following)
            page = self.page(following)
            answer["Members"] = rows(answer.get("Members")) + rows(page.get("Members"))
        # One that is too short may only be a bad moment. When the BMC says the same again, this is how it counts.
        counted, notes = None if is_complete(answer) else [len(rows(answer.get(name))) for name in LISTS], self.known.notes
        before, notes[f"counted {place}"] = notes.get(f"counted {place}"), counted
        if counted and counted != before:
            raise OSError("a part of the list is missing")
        return answer

    def can(self, what: str) -> bool:
        return time.monotonic() - self.known.notes.get(f"cannot {what}", -math.inf) > DAY

    def cannot(self, what: str) -> None:
        self.known.notes[f"cannot {what}"] = time.monotonic()

    def full(self, place: str, kind: str) -> dict[str, Any]:
        """An answer with the parts in it that a plain one only names, where the BMC can do that.

        Some say that they can and refuse it for "one" thing or for "many", so the plain question is the way out.
        """
        tried = bool(self.way) and self.can(kind)
        if tried:
            try:
                status, answer = self.get(place, self.way)
            except (TimeoutError, ConnectionError):
                self.cannot(kind)  # So much at once may take too long. The next time in small pieces.
                raise
            if status == 200 and answer and "error" not in answer and is_complete(answer):
                return answer
        answer = self.needed(place)
        if tried:
            self.cannot(kind)
        return answer

    def listed(self, place: str) -> list[dict[str, Any]]:
        """What stands in a collection, whole or only as a link. Nothing when there is no such collection."""
        try:
            return rows(self.full(place, "many").get("Members"))
        except FileNotFoundError:
            return []

    def members(self, place: str) -> list[dict[str, Any]]:
        return [self.full(link(one), "one") if only_link(one) else one for one in self.listed(place)]

    def systems(self) -> list[str]:
        try:
            return [link(one) for one in rows(self.needed(SYSTEMS).get("Members")) if link(one)]
        except FileNotFoundError:
            raise Without from None

    def drive(self, one: dict[str, Any]) -> dict[str, Any]:
        """A drive with everything about it. One that cannot be read has only its name."""
        if not only_link(one):
            return one
        status, answer = self.get(link(one))
        return answer if status == 200 and answer and "error" not in answer else {**one, "Id": last(link(one)), "unreadable": f"the BMC cannot read it (HTTP {status})"}

    def drives(self, storage: str) -> Iterator[tuple[str, dict[str, Any]]]:
        """Every drive of a system, with the name of the controller that lists it."""
        for controller in self.members(storage):
            place = link(controller)
            if place and self.way and self.can("one") and any(map(only_link, rows(controller.get("Drives")))):
                controller = self.full(place, "one")
                if any(map(only_link, rows(controller.get("Drives")))):
                    self.cannot("one")
            for drive in rows(controller.get("Drives")):
                yield last(place), self.drive(drive)

    def smart_controllers(self, corner: str) -> Iterator[tuple[str, dict[str, Any]]]:
        """An iLO 5 keeps the disks of its Smart Array in a corner of their own."""
        links = self.slowly(corner, lambda: part(self.get(corner)[1], "Links"))
        for kind in ("ArrayControllers", "HostBusAdapters"):
            for controller in self.members(link(links.get(kind)) or f"{corner.rstrip('/')}/{kind}/"):
                if link(controller):
                    yield link(controller).rstrip("/"), part(controller, "Links")

    def smart_drives(self, corner: str) -> Iterator[tuple[str, dict[str, Any]]]:
        for place, links in self.smart_controllers(corner):
            for name, folder in (("PhysicalDrives", "DiskDrives"), ("UnconfiguredDrives", "UnconfiguredDrives")):
                for drive in self.listed(link(links.get(name)) or f"{place}/{folder}/"):
                    yield last(place), self.drive(drive)

    def smart_cages(self, corner: str) -> dict[str, dict[str, Any]]:
        """How many bays the cages have. One with two ports is there twice, with a part of the bays each."""
        cages: dict[str, dict[str, Any]] = {}
        for place, links in self.smart_controllers(corner):
            for one in self.members(link(links.get("StorageEnclosures")) or f"{place}/StorageEnclosures/"):
                found = HPE_CAGE.match(words(one.get("Location")))
                if found:
                    cage, _ = hpe_cage(found[1].upper(), found[2], last(place))
                    cages[cage] = {"bays": cages.get(cage, {}).get("bays", 0) + (whole(one.get("DriveBayCount")) or 0), "model": words(one.get("Model"))}
        return cages

    def enclosure(self, place: str) -> dict[str, Any]:
        """How many bays an enclosure of Dell has, and what it is called."""
        answer = self.needed(place)
        bays = [whole(about.get("SlotCount")) or 0 for about in part(answer, "Oem", "Dell").values() if isinstance(about, dict)]
        return {"bays": max(bays, default=0), "model": words(answer.get("Model")), "name": words(answer.get("Name"))}


class Boards(Sources):
    """What the BMCs of the servers say about their disks: iDRAC, iLO, XCC, Supermicro and OpenBMC. They are slow, so they are asked every five minutes."""

    PAUSES = {"ok": 300.0, "silent": 120.0, "refused": 900.0, "without": 900.0}
    GOOD_FOR = 900.0
    LONGEST = 240.0

    def _read(self, known: Known, until: float) -> list[Box]:
        bmc, looked, before = Redfish(self.ask, known, until), time.time(), known.answer[1] if known.answer else []
        systems = [bmc.needed(place) for place in bmc.slowly(SYSTEMS, bmc.systems)]
        if systems and all(system.get("PowerState") in OFF for system in systems):
            # What it says about the disks now is from yesterday, or it lists none.
            return [quiet({**box, "looked": looked}, SERVER_OFF) for box in before]
        listed, cages, server = [], {}, None
        for system in systems:
            storage, corner = link(system.get("Storage")), link(part(system, "Oem", "Hpe", "Links", "SmartStorage"))
            if storage or corner:
                server = server or system
                listed += [*(bmc.drives(storage) if storage else ()), *(bmc.smart_drives(corner) if corner else ())]
            if corner:
                cages.update(bmc.maybe(f"{corner} cages", lambda corner=corner: bmc.smart_cages(corner)))
        if not server:
            raise Without
        disks = self._placed(known, listed)
        if new_enough(server):
            for place in sorted({disk.chassis for disk in disks if "Enclosure." in disk.chassis}):
                about, cage = bmc.maybe(place, lambda place=place: bmc.enclosure(place)), dell_cage(last(place))
                cages[cage] = {**cages.get(cage, {}), **about, "bays": max(about.get("bays", 0), cages.get(cage, {}).get("bays", 0))}
        boxes = [self._box(known.board.server, server, cage, inside, found, cages.get(cage, {}), looked) for (cage, inside), found in in_cages(disks).items()]
        # Where nothing is listed any more, the bays are empty. together() knows what was in them, and that a server which starts lists nothing for a while.
        return boxes or [{**box, "looked": looked, "slots": [make_bay(bay["slot"], "empty") for bay in box["slots"]]} for box in before]

    @staticmethod
    def _placed(known: Known, listed: list[tuple[str, dict[str, Any]]]) -> list[Disk]:
        """The disks with their bays. One that the BMC lists but cannot describe is where it was the last time, or else beside the others of its controller."""
        before, found = known.notes.get("disks", {}), []
        for controller, drive in sorted(listed, key=lambda one: "unreadable" in one[1]):
            disk, place = disk_of(drive, controller), link(drive)
            if "unreadable" in drive and place in before:
                disk = before[place]._replace(bay={**before[place].bay, "state": "unknown", "why": drive["unreadable"], "heat": None, "percent": None})
            elif "unreadable" in drive and not disk.cage:
                disk = disk._replace(cage=next((other.cage for _, other in found if other.controller == controller), ""))
            if disk.slot is not None or has_disk(disk.bay):
                found.append((place, disk))
        known.notes["disks"] = dict(found)
        return [disk for _, disk in found]

    @staticmethod
    def _box(server: str, system: dict[str, Any], cage: str, inside: bool, disks: list[Disk], about: dict[str, Any], looked: float) -> Box:
        host, told, numbers = short(server), about.get("bays", 0), {disk.slot for disk in disks}
        vendor, model = maker(system.get("Manufacturer")), hardware.clean(words(system.get("Model")))
        units = hardware.known_units(vendor, model) if inside else None
        if not inside:
            model = re.sub(r"\s+\d+:\d+$", "", about.get("model") or about.get("name") or "")
        first = 0 if vendor == "Dell" or 0 in numbers else 1
        # Dell lists only disks, and so does a RAID controller that has said how many bays there are. The others do not say what a gap means.
        slots = all_bays((disk.bay for disk in disks), max(told, max(numbers) + 1 - first), first, "empty" if vendor == "Dell" or told else "unknown")
        small = next((disk.small for disk in disks if disk.small is not None), None)
        name = about.get("name") or (cage if re.search(r"[a-z]", cage, re.I) else "")
        key = f"{host}/bmc/{cage.replace('/', '-') or 'disks'}"
        return make_box(key, "bmc", looked, slots, shape_of(vendor, model, len(slots), units, small), vendor=vendor, model=model, name=name, host=host, inside=inside)


# ---------------------------------------------------------------------------
# All sources together
# ---------------------------------------------------------------------------


WEEK, SEASON = 7 * DAY, 90 * DAY
DOUBT = 1800.0  # So long it may take a server that starts until its BMC lists all disks again.


def is_news(box: Box) -> bool:
    """Whether somebody says this now, and did not only say it before he fell silent."""
    return not all(map(is_quiet, box["slots"]))


def is_plain(box: Box) -> bool:
    """The disks of a server that are in no enclosure. Somebody made up their numbers, so only a serial number can tell where one of them sits."""
    return box["source"] == "server" and box["id"].endswith("/inside")


def origin(key: str) -> str:
    """The array or the BMC that a box came from: "me5-1" of "me5-1/0"."""
    return key.rpartition("/")[0]


def put_back(box: Box, disks: dict[str, dict[str, Any]], seen: BySerial, named: BySerial | None, zone: tzinfo | None) -> None:
    """Shows the disks that were in this box and are not listed any more in their old bays, and remembers the ones that are.

    "seen" are all disks that somebody sees, with the server when it is only known that they are somewhere in it.
    "named" are those that the server of this box speaks of, also the ones that it misses. None is a server that says nothing.
    """
    bays, looked, news = {bay["slot"]: bay for bay in box["slots"]}, box["looked"], is_news(box)
    missing = {}
    for slot, disk in list(disks.items()):
        bay, serial = bays.get(int(slot)), serial_of(disk)
        if bay and (has_disk(bay) or (news and not is_gap(bay))):
            continue
        if not news:  # Nobody knows how it is now, but which disk it was stays readable.
            bays[int(slot)] = make_bay(int(slot), "unknown", box["slots"][0]["why"], **{name: disk[name] for name in DESCRIBES})
            continue
        told = named is not None and bool(named.find(serial))
        # Either the server has spoken of it and does not any more, or everybody knows by now that the bay is empty.
        settled = not told and ((named is not None and disk.get("told")) or looked - disk.get("gone", looked) > WEEK)
        if settled or any(host != box["host"] for host in seen.find(serial)):
            del disks[slot]
        else:
            disk["told"] = told or disk.get("told", False)
            missing[int(slot)] = disk
    # When most of them are gone at once, that is no proof: a server that starts lists its disks only after a while. An array names every empty bay.
    waiting = [disk for disk in missing.values() if not disk.get("sure")]
    sure = len(waiting) <= len(disks) - len(missing) or (len(waiting) == 1 and box["source"] == "array")
    for slot, disk in missing.items():
        disk.setdefault("gone", looked)
        disk["sure"] = disk.get("sure") or sure or looked - disk["gone"] >= DOUBT
        why = f"{GONE if disk['sure'] else f'{NOT_LISTED} since'} {clock(disk['gone'], zone)}"
        bays[slot] = {**make_bay(slot, "failed" if disk["sure"] else "unknown", why, **{name: disk[name] for name in DESCRIBES}), "_gone": disk["gone"]}
    for bay in box["slots"]:
        if has_disk(bay):
            disks[str(bay["slot"])] = {name: bay[name] for name in DESCRIBES}
    box["slots"] = [bays[slot] for slot in sorted(bays)]


def remembered(boxes: list[Box], memory: dict[str, Any], zone: tzinfo | None) -> list[Box]:
    """Arrays and BMCs list what is there and forget the rest, so this remembers it: a disk that vanished is a broken one until its bay gets another."""
    shelves = memory.setdefault("disks", {})
    listed = {box["id"]: box for box in boxes if box["source"] != "server"}
    seen, named, lost = BySerial(), {}, {}
    for box in boxes:
        for bay in box["slots"]:
            if is_there(bay):
                # A disk at no enclosure is somewhere in its server, so the bay in which the BMC of this one saw it is still the best that anybody knows.
                seen.add(serial_of(bay), box["host"] if is_plain(box) else None)
            if box["source"] == "server":
                named.setdefault(box["host"], BySerial()).add(serial_of(bay), bay)
    for key, shelf in shelves.items():
        # A whole shelf is not listed any more, but another one at the same controllers is.
        beside = next((box for box in listed.values() if origin(box["id"]) == origin(key) and is_news(box)), None) if key not in listed else None
        if beside:
            lost[key] = {**shelf["box"], "looked": beside["looked"], "slots": [make_bay(slot, "empty") for slot in shelf["slots"]]}
    for key, box in {**listed, **lost}.items():
        shelf = shelves.setdefault(key, {"disks": {}})
        if key in listed and (is_news(box) or "box" not in shelf):
            shelf.update(box={name: value for name, value in box.items() if name not in {"slots", "looked"}}, slots=[bay["slot"] for bay in box["slots"]], seen=box["looked"])
        put_back(box, shelf["disks"], seen, named.get(box["host"]), zone)
    newest = max((box["looked"] for box in boxes), default=0.0)
    for key in [key for key, shelf in shelves.items() if newest - shelf["seen"] > SEASON or not (shelf["disks"] or key in listed)]:
        del shelves[key]
    return boxes + [box for key, box in lost.items() if key in shelves]


def rank(bay: Bay) -> int:
    """The worst first. Whoever does not know it says nothing against the others, but a disk with an unknown state is still no empty bay."""
    says_nothing = is_quiet(bay) or (bay["state"] == "unknown" and not has_disk(bay))
    return len(WORST_FIRST) if says_nothing else WORST_FIRST.index(bay["state"])


def one_bay(mine: Bay, its: Bay) -> Bay:
    """What two sources say about one bay. The number of the first one counts."""
    # A server knows best to which pool a disk belongs, and how Linux calls it.
    first, second = (its, mine) if its["_from"] == "server" and mine["_from"] != "server" else (mine, its)
    for gone, other in ((first, second), (second, first)):
        # That a BMC does not list a disk any more says less than what the server knows about it. "Empty" is a better word only after a day, when a server has told what it missed.
        if "_gone" in gone and "_gone" not in other and (other["state"] not in {"empty", "unknown"} or (other["state"] == "empty" and other["_looked"] - gone["_gone"] > DAY)):
            return {**other, "slot": mine["slot"]}
    if has_disk(first) and has_disk(second) and serial_of(first) and serial_of(second) and not one_serial(serial_of(first), serial_of(second)):
        return {**max(first, second, key=lambda bay: bay["_looked"]), "slot": mine["slot"]}  # Somebody changed the disk between the two looks.
    worst, other = sorted((first, second), key=rank)
    if worst["state"] == "empty":
        return {**worst, "slot": mine["slot"]}
    same, about = worst["state"] == other["state"], {name: first[name] or second[name] for name in (*DESCRIBES, "heat")}
    why, percent = worst["why"] or (other["why"] if same else ""), other["percent"] if same and worst["percent"] is None else worst["percent"]
    return {**worst, **about, "slot": mine["slot"], "why": why, "percent": percent}


def joined(base: Box, other: Box, shift: int = 0) -> Box:
    """Two views of one box as one. The numbers of the first count, and the look of whoever knows the model."""
    bays = {bay["slot"]: bay for bay in base["slots"]}
    for bay in other["slots"]:
        slot = bay["slot"] + shift
        if slot in bays:
            bays[slot] = one_bay(bays[slot], bay)
        elif has_disk(bay) or not shift:  # Where the numbers differ, an empty bay at the end may only be a wrong guess of the first number.
            bays[slot] = {**bay, "slot": slot}
    knows = other if other["units_from"] == "model" and base["units_from"] != "model" else base
    look = {name: knows[name] for name in ("vendor", "model", "units", "units_from", "shape")}
    return {**base, **look, "name": base["name"] or other["name"], "slots": [bays[slot] for slot in sorted(bays)], "looked": max(base["looked"], other["looked"])}


def common_disks(one: Box, other: Box) -> list[tuple[Bay, Bay]]:
    """The bays of two boxes that hold the same disk. A serial number that fits twice proves nothing."""
    known = BySerial()
    for its in other["slots"]:
        known.add(serial_of(its), its)
    pairs = [(mine, its) for mine in one["slots"] for its in known.find(serial_of(mine))]
    ours, theirs = Counter(id(mine) for mine, _ in pairs), Counter(id(its) for _, its in pairs)
    return [(mine, its) for mine, its in pairs if ours[id(mine)] == theirs[id(its)] == 1]


def shift_of(pairs: list[tuple[Bay, Bay]]) -> int | None:
    """By how much the numbers of two boxes differ. None when they do not run the same way. Most disks decide, because somebody may have moved one between the two looks."""
    shifts = Counter(mine["slot"] - its["slot"] for mine, its in pairs).most_common(1)
    return shifts[0][0] if shifts and shifts[0][1] * 2 > len(pairs) else None


def moved(to: Box, source: Box) -> tuple[Box, Box]:
    """Both boxes, after the first one took over what the second one says about the disks in it."""
    taken = {id(its): one_bay(mine, its) for mine, its in common_disks(to, source)}
    if not taken:
        return to, source
    news = {bay["slot"]: bay for bay in taken.values()}
    to = {**to, "slots": [news.get(bay["slot"], bay) for bay in to["slots"]], "looked": max(to["looked"], source["looked"])}
    return to, {**source, "slots": [bay for bay in source["slots"] if id(bay) not in taken]}


def serials(box: Box) -> set[str]:
    return {serial_of(bay) for bay in box["slots"]} - {""}


def first_number(box: Box) -> int | None:
    return box["slots"][0]["slot"] if box["slots"] else None


def one_shelf(boxes: list[Box], memory: dict[str, Any]) -> list[Box]:
    """A shelf that two servers see, or a server and its BMC, is one box.

    Its two sides may have different names. Its place in the rack hangs on the name, so the one that was chosen stays, also while only the
    other side is there. That is memory["same"]: another name -> the chosen one.
    """
    same = memory.setdefault("same", {})
    shelves = [box for box in boxes if not box["inside"] and box["source"] != "array"]
    disks, named = {id(box): serials(box) for box in shelves}, {}
    for box in shelves:
        if disks[id(box)]:
            named.setdefault(box["id"], []).append(box)
    for other, name in list(same.items()):
        pairs = [(one, two) for one in named.get(name, ()) for two in named.get(other, ())]
        if pairs and not any(common_disks(one, two) for one, two in pairs):
            del same[other]  # These are two shelves by now.
    for place, one in enumerate(shelves):
        for two in shelves[place + 1:]:
            names = {same.get(box["id"], box["id"]) for box in (one, two)}
            if len(names) == 1 or not disks[id(one)] or not disks[id(two)]:
                continue
            neighbours = one["host"] == two["host"]
            if one["source"] == two["source"]:
                alike = len(disks[id(one)] & disks[id(two)])
            else:
                alike = len(common_disks(one, two)) if neighbours else 0
            if alike * 2 >= min(len(disks[id(one)]), len(disks[id(two)])) and alike > (0 if neighbours else 1) and shift_of(common_disks(one, two)) is not None:
                # The number that a server reads from the shelf comes first, then a name that is in use already.
                name, other = sorted(names, key=lambda key: ("/bmc/" in key, key not in same.values(), key))
                for key in [other, *(key for key, value in same.items() if value == other)]:
                    same[key] = name
    # The server that has a pool on it is the owner. The BMC comes last, it knows nothing of pools.
    shelves.sort(key=lambda box: (box["source"] != "server", not any(bay["group"] for bay in box["slots"]), not is_news(box), hardware.natural(box["host"])))
    groups: dict[str, list[Box]] = {}
    for box in shelves:
        group = groups.setdefault(same.get(box["id"], box["id"]), [])
        for place, base in enumerate(group):
            pairs = common_disks(base, box)
            if pairs or not serials(base) or not disks[id(box)]:
                shift = shift_of(pairs) if pairs else 0
                group[place] = moved(base, box)[0] if shift is None else joined(base, box, shift)
                break
        else:
            group.append(box)  # Nobody has shown this shelf yet. It may have the same number as another one, because not every maker gives each of them one of its own.
    found = [{**box, "id": f"{box['host']}/{name}" if place else name} for name, group in groups.items() for place, box in enumerate(group)]
    return [box for box in boxes if box["inside"] or box["source"] == "array"] + found


def one_front(boxes: list[Box]) -> list[Box]:
    """A server and its BMC speak about the same disks. The BMC knows the numbers that stand on the metal of the front, the server knows its pools and its shelves."""
    boards = [box for box in boxes if box["source"] == "bmc" and box["inside"]]
    found = [box for box in boxes if box["source"] != "server" and not (box["source"] == "bmc" and box["inside"])]
    fronts: dict[str, list[int]] = {}
    for place, box in enumerate(boards):
        fronts.setdefault(box["host"], []).append(place)
    for mine in (box for box in boxes if box["source"] == "server"):
        sides = fronts.get(mine["host"], [])
        pairs = {place: common_disks(boards[place], mine) for place in sides}
        front = max(sides, key=lambda place: (len(pairs[place]), len(boards[place]["slots"])), default=None)
        if mine["inside"] and front is not None:
            shift = shift_of(pairs[front])
            if not (serials(mine) and serials(boards[front])) and first_number(mine) == first_number(boards[front]):
                shift = 0  # Without serial numbers, the numbers of the bays have to do.
            if shift is not None and not is_plain(mine):
                boards[front] = joined(boards[front], mine, shift)
                continue
        for place in sides:
            if mine["inside"]:
                boards[place], mine = moved(boards[place], mine)
            else:
                mine, boards[place] = moved(mine, boards[place])  # A BMC may list the disks of a shelf as if they were in the server.
        if not mine["inside"] or any(map(has_disk, mine["slots"])):
            found.append(mine)
    return found + [box for box in boards if box["slots"]]


def together(boxes: Iterable[Box], memory: dict[str, Any], zone: tzinfo | None = None) -> list[Box]:
    """All boxes, each of them once. "memory" goes into a JSON file as it is and comes back with the next call, also after the program was started anew."""
    found = remembered([{**box, "slots": [dict(bay) for bay in box["slots"]]} for box in boxes], memory, zone)
    for box in found:
        for bay in box["slots"]:
            bay.update(_from=box["source"], _looked=box["looked"])
    found = one_front(one_shelf(found, memory))
    for box in found:
        box["slots"] = [{name: value for name, value in bay.items() if not name.startswith("_")} for bay in box["slots"]]
        if sum(map(sum, box["shape"]["groups"])) < len(box["slots"]):
            box.update(shape_of(box["vendor"], box["model"], len(box["slots"]), box["units"] if box["units_from"] == "model" else None))
    return sorted(found, key=lambda box: (hardware.natural(box["host"] or box["name"]), not box["inside"], -len(box["slots"]), hardware.natural(box["id"])))


def problems(boxes: Iterable[Box]) -> list[dict[str, Any]]:
    """The disks that somebody has to do something about, the worst first."""
    found = []
    for box in boxes:
        for bay in box["slots"]:
            if bay["state"] in {"failed", "warn"}:
                disk = ", ".join(filter(None, (bay["model"], bay["serial"] and f"serial {bay['serial']}")))
                found.append({"box": box["id"], "slot": bay["slot"], "state": bay["state"], "text": f"{bay['why'] or bay['state']}{f' ({disk})' if disk else ''}"})
    return sorted(found, key=lambda problem: WORST_FIRST.index(problem["state"]))


# ---------------------------------------------------------------------------
# The network
# ---------------------------------------------------------------------------


LARGEST = 32 * 1024 * 1024  # More than this is no list of disks.


class Web:
    """Asks over HTTPS. A thread keeps its connection as long as it talks to the same address, because a BMC needs long to open one."""

    def __init__(self, timeout: float) -> None:
        self.timeout = timeout
        self.context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        # Almost every board has made its certificate itself, and an old one knows only what is forbidden elsewhere.
        self.context.check_hostname, self.context.verify_mode = False, ssl.CERT_NONE
        self.context.minimum_version = ssl.TLSVersion.MINIMUM_SUPPORTED
        self.context.set_ciphers("DEFAULT:@SECLEVEL=0")
        self.context.options |= getattr(ssl, "OP_LEGACY_SERVER_CONNECT", 0x4)
        self.kept = threading.local()

    def close(self) -> None:
        """Hang up. Sources calls this when it has asked everything that it wants to know from one address."""
        line, self.kept.line = getattr(self.kept, "line", None), None
        if line:
            with contextlib.suppress(OSError):  # The other side may have been faster.
                line[1].close()

    def __call__(self, url: str, headers: Mapping[str, str], body: str | None = None, way: str = "") -> tuple[int, dict[str, str], str]:
        """The question holds secrets, and some exceptions repeat it. So those that are not about the network leave only their name behind."""
        try:
            for _ in range(4):
                status, answered, text = self._ask(url, dict(headers), body, way or ("GET" if body is None else "POST"))
                target = urljoin(url, answered.get("location", url)) if status in {301, 302, 303, 307, 308} and body is None and not way else url
                if target == url or self._host(target) != self._host(url):
                    break  # Another host would get to know the account.
                url = target
            return status, answered, text
        except OSError:
            self.close()
            raise
        except (http.client.HTTPException, ValueError, zlib.error) as exc:
            self.close()
            reason = type(exc).__name__
        raise OSError(reason)

    @staticmethod
    def _host(url: str) -> tuple[str, int]:
        place = urlsplit(url)
        if place.scheme != "https" or not place.hostname:
            raise OSError("only https")
        return place.hostname, place.port or 443

    def _ask(self, url: str, headers: dict[str, str], body: str | None, way: str) -> tuple[int, dict[str, str], str]:
        host, path, until = self._host(url), urlsplit(url)._replace(scheme="", netloc="", fragment="").geturl() or "/", time.monotonic() + 2 * self.timeout
        while True:
            old = getattr(self.kept, "line", None)
            if old and old[0] != host:
                self.close()
                old = None
            if not old:
                self.kept.line = host, http.client.HTTPSConnection(*host, timeout=self.timeout, context=self.context)
            line = self.kept.line[1]
            try:
                line.request(way, path, None if body is None else body.encode(), headers)
                answer = line.getresponse()
                break
            except (ConnectionError, ssl.SSLError):
                self.close()
                if not old:
                    raise
                # The other side had hung up in the meantime. Once more with a new connection.
        answered = {name.lower(): value for name, value in answer.getheaders()}
        data = b"".join(self._pieces(answer, until))
        if answered.get("content-encoding") == "gzip":  # Nobody asked for that, but some do it.
            data = zlib.decompressobj(31).decompress(data, LARGEST)
        return answer.status, answered, data.decode("utf-8", errors="replace")

    @staticmethod
    def _pieces(answer: http.client.HTTPResponse, until: float) -> Iterator[bytes]:
        size = 0
        while piece := answer.read1(65536):
            size += len(piece)
            if size > LARGEST:
                raise OSError("too much")
            if time.monotonic() > until:
                raise TimeoutError("too slow")
            yield piece


def web(timeout: float) -> Web:
    """The real way to ask. "timeout" is in seconds and counts for every step of a question. The whole question may take three times as long."""
    return Web(timeout)
