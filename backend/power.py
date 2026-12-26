"""How much power the servers draw.

There are several ways to know it, and none of them needs a program on the servers:

- This server may have a power meter that Linux reads (ACPI). Without one its processors still count what they use
  themselves (RAPL). That is only a part of the server, and the screens say so.
- The board management (BMC) of any server answers over the network. Its account stands in a file that only root can
  read (BMC_FILE). Nobody sees the password on a screen, and it is not written down anywhere else.

Nothing here runs a command; d_aquila.py does that and passes on what came back.
"""

from __future__ import annotations

import math
import re
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import NamedTuple


BMC_FILE = "/etc/d-aquila/bmc.conf"
# Linux calls the power meter of a server like this. Graphics cards and power supplies have other names.
METER = "power_meter"
# The same for Prometheus, where node_exporter names a chip after its place: "lnxsybus_00_acpi000d_00".
METERS = 'node_hwmon_power_average_watt{chip=~".*acpi000d.*"}'
# No server draws so much. A meter that knows nothing may say 0xFFFFFFFF, and that would be four million watts.
TOO_MUCH = 100_000
ADDRESS = re.compile(r"[A-Za-z0-9\[][A-Za-z0-9.:_\-\]]*")

# Names of sensors that stand for the whole server, and of what one power supply takes in.
WHOLE = re.compile(r"(pwr|pw|power)[ _]?consumption|power[ _](meter|total)|(total|sys|system|avg|input|(hsc|psu)[ _]input)[ _]?(power|pwr)", re.I)
INPUT = re.compile(r"(psu?|power supply)[ _]?\d+.*(\b|_)(p?in|input|ac)(\b|_).*", re.I)


def read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return ""


def number(path: Path) -> int:
    text = read(path)
    return int(text) if text.isdigit() else 0


# ---------------------------------------------------------------------------
# This server
# ---------------------------------------------------------------------------


def meter(chips: Path) -> float | None:
    """What the power meter of this server shows, from /sys/class/hwmon. None where Linux knows of no meter."""
    try:
        for chip in sorted(chips.iterdir()):
            if METER in {read(chip / "name"), read(chip / "device" / "name")}:
                for place in (chip, chip / "device"):
                    for file in sorted(place.glob("power*_average")):
                        if 0 < number(file) / 1e6 < TOO_MUCH:
                            return number(file) / 1e6
    except OSError:
        pass
    return None


class Processors:
    """What the processors of this server use, from /sys/class/powercap. They count energy, so it takes two looks."""

    def __init__(self) -> None:
        self._last: tuple[float, dict[str, int]] | None = None

    def watts(self, zones: Path, now: float) -> float | None:
        counts, ends = {}, {}
        try:
            for zone in zones.iterdir():
                if re.fullmatch(r"intel-rapl:\d+", zone.name) and read(zone / "name").startswith("package") and number(zone / "energy_uj"):
                    counts[zone.name], ends[zone.name] = number(zone / "energy_uj"), number(zone / "max_energy_range_uj")
        except OSError:
            pass
        last, self._last = self._last, (now, counts)
        if not counts or not last or last[1].keys() != counts.keys() or now <= last[0]:
            return None
        # A counter starts over when it is full.
        used = [count - last[1][name] + (ends[name] if count < last[1][name] else 0) for name, count in counts.items()]
        return sum(used) / 1e6 / (now - last[0])


# ---------------------------------------------------------------------------
# The board management of any server
# ---------------------------------------------------------------------------


class Board(NamedTuple):
    server: str
    address: str
    user: str
    password: str
    cipher: str


def boards(text: str, read_accounts: Callable[[str], str] = lambda path: "") -> tuple[list[Board], list[int]]:
    """The servers in the file, and the numbers of the lines that say nothing.

        user      monitor
        password  the password of this account
        node01    10.0.0.11
        node02    10.0.0.12   another  its password

    A site that has the accounts in a file already ("node01 monitor password") writes "accounts" and its place instead.
    """
    common = {"user": "", "password": "", "cipher": "", "accounts": ""}
    rows: list[tuple[int, list[str]]] = []
    wrong = []
    for place, line in enumerate(text.splitlines(), 1):
        words = line.split(None, 3)  # A password is the rest of its line. It may contain spaces and a "#".
        if not words or words[0].startswith("#"):
            continue
        key = words[0].lower().rstrip(":=")
        if key in common and len(words) > 1:
            common[key] = line.split(None, 1)[1].strip()
        elif len(words) in {2, 4} and ADDRESS.fullmatch(words[1]):
            rows.append((place, words))
        else:
            wrong.append(place)
    lines = [line.split(None, 2) for line in read_accounts(common["accounts"]).splitlines()] if common["accounts"] else []
    others = {words[0]: words[1:] for words in lines if len(words) == 3 and not words[0].startswith("#")}
    found = {}
    for place, (server, address, *account) in rows:
        user, password = account or others.get(server) or (common["user"], common["password"])
        if user and password:
            found[server] = Board(server, address, user, password.strip(), common["cipher"])
        else:
            wrong.append(place)
    return list(found.values()), sorted(wrong)


def question(board: Board, cipher: str, words: list[str]) -> list[str]:
    """It reads the password from IPMI_PASSWORD, so that no list of programs shows it. The rights of a user are enough to read."""
    return ["ipmitool", "-I", "lanplus", "-H", board.address, "-U", board.user, "-E", "-L", "USER", *(["-C", cipher] if cipher else []), *words]


def of_the_whole(text: str) -> float | None:
    """Watts, from "ipmitool dcmi power reading"."""
    found = re.search(r"Instantaneous power reading:\s*(\d+) Watts", text)
    return float(found[1]) or None if found else None


def of_named(values: dict[str, float]) -> float | None:
    """The watts of a server from its sensors by name: what stands for all of it, or what its power supplies take in. The others are parts of the same watts."""
    whole = [value for name, value in values.items() if WHOLE.fullmatch(name)]
    return max(whole) if whole else sum(value for name, value in values.items() if INPUT.fullmatch(name)) or None


def of_the_sensors(text: str) -> float | None:
    """Watts, from "ipmitool sdr elist full". For boards that do not know the question above."""
    values = {}
    for line in text.splitlines():
        name, *cells = [cell.strip() for cell in line.split("|")]
        found = re.fullmatch(r"([\d.]+) Watts", cells[-1]) if cells else None  # Without any "|" it is a warning of ipmitool itself.
        if found and float(found[1]):
            values[name] = float(found[1])
    return of_named(values)


WHOLE_SERVER, SENSORS = ["-v", "dcmi", "power", "reading"], ["sdr", "elist", "full"]
# What ipmitool says when the board is there and does not take the account, when nobody is there, and when it did not get in.
REFUSED = re.compile(r"HMAC is invalid|unauthorized|invalid role|invalid integrity check|password is longer", re.I)
NOBODY = re.compile(r"Error issuing Get Channel|Address lookup for .* failed", re.I)
OUTSIDE = re.compile(r"Unable to establish|open session", re.I)
# Seconds until a board is asked again. Many lock an account after a few wrong passwords.
PAUSES = {"ok": 0, "silent": 60, "refused": 900, "without": 900}
CIPHERS = ("", "17", "3")


class Readings:
    """What the boards say. `ask` runs a command with a password and returns everything that it printed."""

    def __init__(self, ask: Callable[[list[str], str], str]) -> None:
        self.ask = ask
        self._ways: dict[Board, tuple[str, bool]] = {}  # How a board answered: the cipher, and whether only its sensors know the power.
        self._next: dict[Board, float] = {}
        self._state: dict[Board, str] = {}
        self._watts: dict[str, tuple[float, float]] = {}

    def _answer(self, board: Board) -> tuple[str, float | None]:
        cipher, only_sensors = self._ways.pop(board, (board.cipher, False))
        for way in [board.cipher] if board.cipher else dict.fromkeys((cipher, *CIPHERS)):
            said = "" if only_sensors else self.ask(question(board, way, WHOLE_SERVER), board.password)
            watts = of_the_whole(said)
            if not watts:
                if REFUSED.search(said):
                    return "refused", None
                if NOBODY.search(said) or not (said or only_sensors):
                    return "silent", None
                if OUTSIDE.search(said):
                    continue  # Perhaps with another cipher.
                only_sensors = True
                said = self.ask(question(board, way, SENSORS), board.password)
                watts = of_the_sensors(said)
                if not watts:
                    return "silent" if not said or OUTSIDE.search(said) else "without", None
            self._ways[board] = (way, only_sensors)
            return "ok", watts
        return "silent", None

    def _look(self, board: Board) -> None:
        state, watts = self._answer(board)
        now = time.monotonic()
        self._state[board], self._next[board] = state, now + PAUSES[state]
        if watts:
            self._watts[board.server] = (now, watts)

    def look(self, boards: list[Board]) -> None:
        now = time.monotonic()
        for gone in self._state.keys() - set(boards):  # Also one with another password from now on.
            del self._state[gone], self._next[gone]
            self._ways.pop(gone, None)
        with ThreadPoolExecutor(max_workers=16) as pool:
            list(pool.map(self._look, [board for board in boards if now >= self._next.get(board, -math.inf)]))

    def watts(self) -> dict[str, float]:
        """One that misses a question now and then does not make the sum jump."""
        now, there = time.monotonic(), {board.server for board in list(self._state)}
        return {name: watts for name, (when, watts) in list(self._watts.items()) if name in there and now - when < 180}

    def trouble(self) -> dict[str, list[str]]:
        """The servers that say nothing: because nobody answers, because the account is not the right one, or because they do not know it."""
        fine = self.watts()
        return {state: sorted(board.server for board, now in list(self._state.items()) if now == state and board.server not in fine) for state in PAUSES if state != "ok"}
