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
import itertools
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
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping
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


NEARLY_WORN = 90  # Percent of the life that the maker of an SSD promises. Then there is time to order another one.


def with_its_life(bay: Bay, used: float | None) -> Bay:
    """An SSD with how much of its life is used. It says nothing about how the disk is: whoever tells it may not know what another source has seen."""
    return bay | {"ssd": True, "worn": round(used)} if used is not None and 0 <= used < 256 else bay


def if_nearly_worn(bay: Bay) -> Bay:
    """Once everybody was heard. Many SSDs live far beyond 100 %, so it is only a sign, whatever the number is.

    "nearly_worn" says whether that is "alone" the reason for the state, or there is something else "too", or it is "said" already: by a storage array in its own words, or because the disk is broken."""
    state, why, used = bay["state"], bay["why"], bay.get("worn")
    if used is None or used < NEARLY_WORN or state in {"unknown", "empty"}:
        return bay
    about = {"nearly_worn": "alone" if state in {"ok", "spare"} else "said" if state == "failed" or "worn out" in why else "too"}
    if state in {"ok", "spare", "warn"}:
        about |= {"state": "warn", "why": ", ".join(filter(None, [why, f"{used}% of its life is used"]))}
    return bay | about


def life_used(left: Any) -> float | None:
    """The same from what is left. 0 is what boards and arrays also say of a disk that does not tell it, and one that is used up has other words for that."""
    left = number(left)
    return 100 - left if left is not None and 0 < left <= 100 else None


def of_both(first: Bay, second: Bay) -> dict[str, Any]:
    """What two sources know about the life of the same SSD."""
    known = [bay["worn"] for bay in (first, second) if bay.get("worn") is not None]
    return {**({"ssd": True} if first.get("ssd") or second.get("ssd") else {}), **({"worn": max(known)} if known else {})}


def make_box(
    key: str, source: str, looked: float, bays: list[Bay], shape: dict[str, Any],
    *, vendor: str, model: str, name: str = "", host: str = "", inside: bool = False, gaps: str = "unknown", small: bool | None = None,
) -> Box:
    """What begins with "_" is only for together(), which takes it away in the end, from the bays as well.

    "gaps" is what a bay counts as that the source does not mention: "empty" where it lists every disk, else "unknown". "" says that somebody
    made up the numbers, so there is nothing between them. "small" is for shape_of(), when a disk that vanished comes back into the picture.
    """
    about = {"id": key, "host": host, "inside": inside, "name": name, "vendor": vendor, "model": model, **shape}
    return {**about, "slots": bays, "source": source, "looked": looked, "_gaps": gaps, "_small": small}


def name_of(bay: Bay) -> str:
    """How people find a disk: by the number of its bay, or by its own name when that number was only made up."""
    return bay.get("called") or f"{bay['slot']}"


has_disk = hardware.has_disk


NOT_LISTED, NO_NEWS, SERVER_OFF = "not listed", "no news", "the server is off"
GONE, TAKEN_OUT = "gone since", "taken out"  # A server says so too when a disk is not there any more.


def gap(slot: int, otherwise: str) -> Bay:
    return make_bay(slot, otherwise, NOT_LISTED if otherwise == "unknown" else "")


def all_bays(bays: Iterable[Bay], count: int, first: int, otherwise: str) -> list[Bay]:
    """Every bay of a box. The page draws them by their place in this list, so no number is left out. What the source does not mention gets the state that is passed."""
    there = {bay["slot"]: bay for bay in bays}
    last = max([first + min(count, MOST_BAYS) - 1, *there])
    return [there.get(slot) or gap(slot, otherwise) for slot in range(min([first, *there]), last + 1)]


def first_bay(there: Collection[int], count: int, usual: int) -> int:
    """The number of the first bay. Most boxes begin with 0 or 1, but some go on where another one ends: 8 to 15, or 25 to 48."""
    if not there or not count:
        return usual
    low, high = min(there), max(there)
    start = high - (high - usual) % count
    return start if start <= low else low if high - low < count else usual


def is_gap(bay: Bay) -> bool:
    """A bay without a disk, as far as its source can say."""
    return bay["state"] == "empty" or bay["why"] == NOT_LISTED


def unknown_now(bay: Bay, why: str) -> Bay:
    """A disk of which nobody knows how it is now. Which one it is stays readable, and "_before" keeps what was wrong with it: nobody has said that it is well again."""
    trouble = (bay["why"] or bay["state"]) if bay["state"] in {"failed", "warn", "rebuild"} else ""
    return {**bay, "state": "unknown", "why": why, "heat": None, "percent": None, "_before": bay.get("_before", trouble)}


def quiet(box: Box, why: str) -> Box:
    return {**box, "slots": [unknown_now(bay, why) for bay in box["slots"]]}


def is_quiet(bay: Bay) -> bool:
    """Whether nobody says anything about this bay now. "_seen" is true when somebody else sees the disk, and only how it is remains open."""
    return bay["state"] == "unknown" and bay["why"].startswith((NO_NEWS, SERVER_OFF)) and not bay.get("_seen")


def is_there(bay: Bay) -> bool:
    """Whether somebody sees this disk now, and does not only remember it. How it is does not matter here."""
    return has_disk(bay) and not is_quiet(bay) and not bay["why"].startswith((GONE, TAKEN_OUT, NOT_LISTED))


def outdated(box: Box, now: float, zone: tzinfo | None) -> Box:
    looked = box["looked"]
    return quiet(box, f"{NO_NEWS} since {clock(looked, zone, day=now - looked >= DAY)}" if looked else NO_NEWS)


NO_SERIAL = re.compile(r"0*|X{3,}|[-.?*]+|N/?A|NONE|NULL|UNKNOWN|UNSPECIFIED|NOT[ _]?(AVAILABLE|SPECIFIED|PRESENT|APPLICABLE)|REDACTED|DEFAULT STRING|TO BE FILLED BY O\.?E\.?M\.?")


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
                # When the server says nothing itself, "why" only says that. Then this still tells what it knew.
                told = {"_remembered": True} if SILENT_TOOL in why or NO_TOOL in why else {}
                bays[box][slot] = make_bay(slot, state, why, size=whole(labels.get("bytes")) or None, **texts, **told)
        elif slot is not None:
            values[(kind, box, slot)] = value
    found = []
    for box in {**about, **bays}:
        server, name = box
        labels, there = about.get(box, {}), bays.get(box, {})
        for slot, bay in there.items():
            bay["heat"], bay["percent"] = values.get(("d_aquila_disk_celsius", box, slot)), values.get(("d_aquila_disk_rebuilt_percent", box, slot))
            if ("d_aquila_disk_worn_unknown", box, slot) in values:
                bay["ssd"] = True
            there[slot] = with_its_life(bay, values.get(("d_aquila_disk_worn_percent", box, slot)))
        vendor, model, count = words(labels.get("vendor")), words(labels.get("model")), whole(labels.get("bays")) or 0
        inside = labels.get("inside") == "1" if labels else name == "inside"
        # A RAID controller lists only disks. Then a gap is an empty bay as well. The numbers of the disks without any enclosure are made up.
        gaps = "" if name == "inside" else "empty" if labels.get("whole") == "1" or name.startswith("raid") else "unknown"
        # Only the numbers themselves tell whether the first bay is 0 or 1. HPE begins with 1.
        usual = 0 if 0 in there or (max(there, default=0) < max(count, len(there)) and not plain(vendor).startswith("hp")) else 1
        slots = all_bays(there.values(), count, first_bay(there, count, usual), gaps) if gaps else [there[slot] for slot in sorted(there)]
        if not slots:
            continue
        # Every server that sees a shelf reads the same number from it. The front of a server often has one that its twin has as well.
        key = name.lower() if WORLD_WIDE.fullmatch(name.lower()) and not inside else f"{server}/{name}"
        one = make_box(key, "server", read.get(server, 0.0), slots, shape_of(vendor, model, len(slots)), vendor=vendor, model=model, host=server, inside=inside, gaps=gaps)
        found.append(with_the_lost(one) if now - one["looked"] <= NEWS_FOR else outdated(one, now, zone))
    return found


TOGETHER = re.compile(r"the whole box is gone since |.*, at the same time as \d+ others?$")


def with_the_lost(box: Box) -> Box:
    """The disks that fell together are "unknown", because a cable or the power is broken and not each of them. "lost" keeps that apart from what nobody knows: "taken" where no pool misses them."""
    for bay in box["slots"]:
        if bay["state"] == "unknown" and TOGETHER.match(bay["why"]):
            bay["lost"] = "taken" if bay["why"].startswith(TAKEN_OUT) else "gone"
    return box


def pools_of(series: Iterable[Mapping[str, Any]], now: float) -> dict[str, list[dict[str, Any]] | None]:
    """The pools that miss a disk whose bay nobody knows, by server. "short" is False where nobody can say it, and then "pool" may be only the beginning of a name: "zfs" is every pool of ZFS.
    None is a server that says nothing now. One whose program is older says nothing of pools, so it has none here."""
    read: dict[str, float] = {}
    found: dict[str, list[dict[str, Any]]] = {}
    for row in series:
        labels, server = row["metric"], short(row["metric"].get("server", ""))
        if labels.get("__name__") == "d_aquila_disks_read_seconds":
            read[server] = max(number(row["value"]) or 0.0, read.get(server, 0.0))
        elif labels.get("__name__") == "d_aquila_disk_pool" and words(labels.get("pool")):
            found.setdefault(server, []).append({"pool": words(labels["pool"]), "name": words(labels.get("called")) or words(labels["pool"]), "short": labels.get("state") == "short"})
    return {server: found.get(server, []) if now - looked <= NEWS_FOR else None for server, looked in read.items()}


UNCHECKED = 60 * DAY  # Linux and ZFS come with a check once a month or once a week.
MENDED = 7 * DAY  # So long people hear of what a check has repaired.


def checks_of(series: Iterable[Mapping[str, Any]], now: float) -> dict[str, dict[str, Any]]:
    """What is known of the check of every pool, by server: {"fresh": does the server say something now, "pools": [rows], "unsure": beginnings of the names of pools that nobody can speak for now}.

    A row: pool, name, last (when all its data was read and compared, None: nobody knows), damaged (errors in the data that are still there, None: nobody can tell), mended (when a check found
    something, 0: it did not, None: nobody can tell), how, much, and its state."""
    read: dict[str, float] = {}
    pools: dict[str, dict[str, dict[str, Any]]] = {}
    unsure: dict[str, list[str]] = {}
    for row in series:
        labels, server, value = row["metric"], short(row["metric"].get("server", "")), number(row["value"])
        kind, pool = labels.get("__name__", "").removeprefix("d_aquila_disk"), words(labels.get("pool"))
        if kind == "s_read_seconds":
            read[server] = max(value or 0.0, read.get(server, 0.0))
        elif kind == "_pool" and labels.get("state") != "short":
            unsure.setdefault(server, []).append(pool)
        elif kind in {"_pool_watched", "_pool_checked", "_pool_damaged", "_pool_mended"} and pool and value is not None:
            one = pools.setdefault(server, {}).setdefault(pool, {})
            one[kind.removeprefix("_pool_")] = value
            one |= {key: words(labels[key]) for key in ("called", "how", "much", "brief") if key in labels}
    found = {}
    for server, looked in read.items():
        fresh, rows = now - looked <= NEWS_FOR, []
        for pool, one in sorted(pools.get(server, {}).items(), key=lambda item: hardware.natural(item[0])):
            if "watched" not in one:
                continue
            last, damaged, mended = one.get("checked"), one.get("damaged") if fresh else None, one.get("mended") if fresh else None
            old = now - (last or one["watched"]) >= UNCHECKED
            if old and one.get("brief"):  # Its checks are over between two looks. There were some, and nobody knows when.
                last = None
            state = (
                "damaged" if damaged else one.get("how") or "repaired" if mended and now - mended < MENDED else "unchecked" if old and not one.get("brief")
                else "ok" if last and mended is not None and (damaged is not None or pool.startswith("md ")) else "unknown")
            rows.append({"pool": pool, "name": one.get("called") or pool, "last": last, "damaged": None if damaged is None else int(damaged), "mended": mended, "how": one.get("how", ""), "much": whole(one.get("much")) or 0, "state": state})
        found[server] = {"fresh": fresh, "pools": rows, "unsure": unsure.get(server, [])}
    return found


def programs_of(series: Iterable[Mapping[str, Any]], now: float) -> dict[str, str]:
    """Which scripts/disk-states.py runs on each server, by its fingerprint. "" is one from before they had one. Only servers that say something now: of the others nobody knows why they are silent."""
    read: dict[str, float] = {}
    found: dict[str, str] = {}
    for row in series:
        labels, server = row["metric"], short(row["metric"].get("server", ""))
        if labels.get("__name__") == "d_aquila_disks_read_seconds":
            read[server] = max(number(row["value"]) or 0.0, read.get(server, 0.0))
        elif labels.get("__name__") == "d_aquila_disks_program":
            found[server] = words(labels.get("print"))
    return {server: found.get(server, "") for server, looked in read.items() if now - looked <= NEWS_FOR}


# The words of scripts/disk-states.py for a disk that only the tool of a RAID controller has told about, long ago: the tool does not answer, or somebody has removed it.
SILENT_TOOL, NO_TOOL = "the tool of the RAID controller has not answered since", "only the tool of the RAID controller can see this disk"


def hidden_of(series: Iterable[Mapping[str, Any]]) -> dict[str, list[dict[str, str]]]:
    """The cards whose disks a server cannot see itself, by server: Linux shows it only the volumes that such a card made of them. An empty list is a server that sees every disk it has.
    One whose program is older says nothing of that, so it is not in here. A card does not change while its server is silent, so its last word counts."""
    found: dict[str, dict[tuple[str, str], dict[str, str]]] = {}
    for row in series:
        labels = row["metric"]
        if labels.get("__name__") not in {"d_aquila_disks_hidden", "d_aquila_disks_hidden_by"}:
            continue
        cards = found.setdefault(short(labels.get("server", "")), {})
        if labels["__name__"] == "d_aquila_disks_hidden_by":
            # Where Prometheus asks a server at two addresses, every card comes twice. It is still one, also for still_hidden().
            name = words(labels.get("called")) or "RAID"
            cards[words(labels.get("card")), name] = {"card": name, "tool": words(labels.get("tool")), "why": words(labels.get("why"))}
    return {server: list(cards.values()) for server, cards in found.items()}


def known_to_boards(boards: Iterable[Box], memory: Mapping[str, Any], states: Mapping[str, str]) -> Iterator[tuple[str, str, str]]:
    """Every disk that the board management of a server tells about: the server, the serial number, and the controller. "states" is how the last look at each of them ended.

    One that says nothing any more tells about no disk. But one that nobody has asked since this program was started will say the same as before, which "memory" of
    together() knows. So will one whose server is switched off, or has only just started.
    """
    for box in boards:
        for bay in box["slots"]:
            if has_disk(bay) and not bay["why"].startswith(NO_NEWS):
                yield box["host"], serial_of(bay), bay.get("_by", "")
    for shelf in (memory.get("disks") or {}).values():
        box = shelf.get("box") or {}
        for disk in shelf["disks"].values() if box.get("source") == "bmc" and states.get(box["host"]) in {"", "ok"} else ():
            yield box["host"], serial_of(disk), disk.get("by", "")


def told_by_boards(known: Iterable[tuple[str, str, str]], servers: Iterable[Box], one_name: Callable[[str], str] = short) -> dict[str, set[str]]:
    """The controllers of which the board management of a server knows a disk that the server does not see itself. "one_name" is for a server that has two names."""
    own: dict[str, BySerial] = {}
    for box in servers:
        for bay in box["slots"]:
            # What a server only knows from the tool of its RAID controller, and that tool has fallen silent or is gone, it does not see any more.
            if serial_of(bay) and not bay.get("_remembered"):
                own.setdefault(one_name(box["host"]), BySerial()).add(serial_of(bay), True)
    found: dict[str, set[str]] = {}
    for host, serial, controller in known:
        its = own.get(one_name(host))
        # Without a number nobody can tell whether this is one that the server sees.
        if not its or (serial and not its.find(serial)):
            found.setdefault(one_name(host), set()).add(controller)
    return found


# What tells one card from another in all of its names: "755" of "PERC H755 Front", and "BOSS" of "BOSS.SL.14-1".
CARD_MARK = re.compile(r"\d{3,}|BOSS|M\.2")


def still_hidden(cards: Iterable[dict[str, str]], controllers: Iterable[str]) -> list[dict[str, str]]:
    """The cards of a server that are left when its board management tells about the disks of these controllers, see told_by_boards()."""
    left, others = list(cards), 0
    # What was remembered before the names were has none. Where others have one, it says nothing new.
    for controller in sorted(filter(None, controllers)) or list(controllers):
        marks = set(CARD_MARK.findall(controller.upper()))
        its = next((card for card in left if marks & set(CARD_MARK.findall(card["card"].upper()))), None)
        if its:
            left.remove(its)
        else:
            others += 1
    # Nobody can say which cards these others are. As long as there are fewer of them than cards, the disks of one card are still hidden.
    return left if others < len(left) else []


# ---------------------------------------------------------------------------
# Whoever is asked over the network
# ---------------------------------------------------------------------------


class Refused(Exception):
    """The account is not the right one."""


class NotAllowed(Refused):
    """The account is the right one, but it may not see this."""


class Without(Exception):
    """Somebody answers, but he knows nothing of disks."""


class TooLong(TimeoutError):
    """The time of one look is over. That says nothing against the question that comes next."""


class Busy(OSError):
    """Somebody answers, but he has no time for this question right now."""

    def __init__(self, status: int) -> None:
        super().__init__(f"HTTP {status}")
        self.status = status


def basic(board: power.Board) -> str:
    return "Basic " + base64.b64encode(f"{board.user}:{board.password}".encode()).decode()


class Known:
    """A board, and what is remembered of it between two looks. It holds the password, so it never becomes a text."""

    def __init__(self, board: power.Board) -> None:
        self.board = board
        self.state = ""
        self.due = -math.inf
        self.answer: tuple[float, list[Box]] | None = None  # When it was asked, and what it said. Only the last complete answer.
        self.notes: dict[str, Any] = {}  # Its key, how it wants to be asked, and what it said about every single drive.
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
            raise TooLong("this takes too long")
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
            wrong = self._look_now(known)
            self.turns.keep(known.board, (known.notes.get("token", ""), known.notes.get("session", "")))
            if wrong:
                self.turns.shut(known.board, known.due)

    def _look_now(self, known: Known) -> bool:
        """Whether the account is wrong. Then nobody else has to try it."""
        began, strange, slow, wrong = time.monotonic(), "", False, False
        try:
            known.answer = began, self._read(known, began + self.LONGEST)
            state = "ok"
        except Refused as exc:
            state, wrong = "refused", not isinstance(exc, NotAllowed)
        except Without:
            state = "silent" if known.answer and known.answer[1] else "without"  # One that knew some before is only starting anew.
        except OSError as exc:
            state, slow = "silent", isinstance(exc, TooLong)
        except Exception as exc:  # noqa: BLE001 - one strange answer must not stop the others. The text of the exception may hold a secret, so it is not told.
            own = {__file__, getattr(sys.modules.get(type(self).__module__), "__file__", __file__)}
            place = next((f"line {frame.lineno} of {os.path.basename(frame.filename)}" for frame in reversed(traceback.extract_tb(exc.__traceback__)) if frame.filename in own), "?")
            state, strange = "silent", f"{type(exc).__name__} in {place}"
        getattr(self.ask, "close", lambda: None)()
        if strange and strange != known.strange:
            log.error("Could not understand what %s says about its %s (%s)", known.board.server, self.ABOUT, strange)
        known.strange = strange
        if state != "ok" and not slow:
            known.slow = {name: (-math.inf, *rest) for name, (_, *rest) in known.slow.items()}  # Somebody may have changed something, so all of it is asked anew.
        known.state, now = state, time.monotonic()
        # Whoever calls every minute is not exact to the second. After a wrong password every second counts: many lock an account after a few of them.
        # One that needed long for its answers gets a rest that is as long.
        known.due = max(began + self.PAUSES[state] - 0.5, 2 * now - began) if state in {"ok", "silent"} else now + self.PAUSES[state]
        return wrong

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

    def asked(self) -> dict[str, str]:
        """How the last look at each of them ended. "" is one that nobody has looked at yet."""
        return {short(name): known.state for name, known in self._known.items()}

    def unheard(self) -> dict[str, str]:
        """How the last look ended at those that never said anything since this program was started, by their full names."""
        return {name: known.state for name, known in self._known.items() if known.answer is None}

    def never_answered(self) -> set[str]:
        """Those that were not heard since this program was started."""
        return {name for name, known in self._known.items() if known.answer is None}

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
    is_ssd = words(about.get("architecture")).upper() == "SSD"
    return with_its_life(make_bay(
        slot, state, why, **({"ssd": True} if is_ssd else {}),
        size=(whole(about.get("size-numeric")) or 0) * (whole(about.get("blocksize")) or 512) or None,  # It counts blocks.
        model=words(about.get("model")), serial=words(about.get("serial-number")), device=words(about.get("location")), group=" / ".join(dict.fromkeys(filter(None, pool))),
        heat=heat if heat and heat > 0 else None, percent=number(drive.get("current-job-completion")) if state == "rebuild" else None,
    ), life_used(drive.get("ssd-life-left-numeric")) if is_ssd else None)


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
        found.append(make_box(f"{name}/{enclosure}", "array", looked, slots, shape_of_an_enclosure(vendor, model, about, len(slots)), vendor=vendor, model=model, name=title, gaps="empty"))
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
        when, system = known.slow.get("system", (-math.inf, {}))
        if time.monotonic() - when > DAY and (answer := self._maybe(talk, known, SYSTEM)):
            system = answer[0]
            known.slow["system"] = time.monotonic(), system
        return boxes_of_an_array(known.board.server, system, enclosures, places, drives, looked)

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
# What a RAID controller calls its disks, at Dell and at Lenovo.
RAID = {
    "online": "ok", "nonraid": "ok", "jbod": "ok", "ready": "ok", "readytoconfigure": "ok", "available": "ok", "normal": "ok", "unconfigured": "ok", "unconfiguredgood": "ok", "ugood": "ok",
    "spare": "spare", "hotspare": "spare", "globalhotspare": "spare", "dedicatedhotspare": "spare", "rebuild": "rebuild", "rebuilding": "rebuild", "copyback": "rebuild", "replacing": "rebuild",
    "failed": "failed", "missing": "failed", "removed": "failed", "bad": "failed", "unconfiguredbad": "failed", "unconfiguredbadforeign": "failed",
    "offline": "warn", "blocked": "warn", "degraded": "warn", "foreign": "warn", "unconfiguredgoodforeign": "warn", "predictivefailure": "warn", "predictedfailure": "warn",
}
# "InAFailedArray" is about the other disks of its group.
LIGHT = {"ok": "ok", "fail": "failed", "rebuild": "rebuild", "predictivefailureanalysis": "warn", "hotspare": "spare", "inacriticalarray": "", "inafailedarray": ""}
HPE_REASON = {
    "failed": "failed", "unrecoverable": "failed", "communicationfailure": "failed", "failedduetopredictivespareactivation": "failed", "rebuilding": "rebuild",
    "predictivefail": "warn", "notsupported": "warn", "sizenotvalid": "warn", "nonauthenticdrive": "warn", "carriercommunicationfailure": "warn", "erasefailed": "warn", "eraseaborted": "warn",
    "zoned": "", "eraseinprogress": "", "queuedforerase": "", "erasecompleted": "", "transientdatadrive": "",
}
SILENT = {"", "unknown", "none", "na", "notapplicable"}  # With these a maker says that he has nothing to say.
FILLING = re.compile(r"rebuild|copy ?back|replace", re.I)
OFF = {"Off", "PoweringOff", "PoweringOn"}

# Disk.Bay.5:Enclosure.Internal.0-1:RAID.Integrated.1-1, Disk.Bay.21:Enclosure.Internal.0-1 (at the processor), Disk.Direct.0-0:BOSS.Slot.6-1
DELL_PLACE = re.compile(r"Disk\.(?:Bay\.(\d+)|Direct\.(\d+)-\d+):(.+)")
# "SATA Drive Box 3 Bay 4", "Slot=0:Port=1I:Box=1:Bay=4" and "1I:1:4". A port with an E leads out of the server.
HPE_PLACE = re.compile(r"(?:port\W*(\w+)\W+)?box\W*(\d+)\W+bay\W*(\d+)|^(\d+[IE]):(\d+):(\d+)$", re.I)
HPE_CAGE = re.compile(r"(\d+[IE]):(\d+)", re.I)
# "Slot=7:Bay=1" is the first disk on the card in slot 7, so the bay counts before everything else.
NUMBERED = re.compile(r"^(?:.*bay|.*?(?:slot|disk|drive|nvme))[ ._:#=-]*(?:\d+:)*(\d+)", re.I)
# A Supermicro names the enclosure only in the address of the drive: /redfish/v1/Chassis/HA-RAID.0.StorageEnclosure.1/Drives/Disk.Bay.5
OWN_CHASSIS = re.compile(r"/Chassis/([^/]+)/Drives/")
# At Dell, Lenovo and Supermicro the name of a drive tells its bay, so nobody else ever gets it. Others only count their drives, and may count them anew when one is gone.
OWN_BAY = re.compile(r"Disk\.(Bay\.|Direct\.)?\d")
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


def describes(drive: dict[str, Any]) -> bool:
    """Whether an answer says anything about a disk. Some come with a good status and hold only an excuse, or no more than a name."""
    status = part(drive, "Status")
    says = status.get("Health"), status.get("State"), drive.get("SerialNumber"), drive.get("Model"), drive.get("CapacityBytes"), drive.get("CapacityMiB")
    return any(plain(value) not in {"", "0"} for value in says)


LISTS = ("Members", "Drives")
MOST_PAGES = 50  # No list is longer, except one of a BMC that went astray.


def is_complete(answer: dict[str, Any]) -> bool:
    """Whether a list is as long as it says itself. A disk that was only left out must not look like one that is gone."""
    return all(len(rows(answer.get(name))) >= (whole(answer.get(f"{name}@odata.count")) or 0) for name in LISTS)


def meaning(table: dict[str, str], word: Any, what: str) -> tuple[str, str]:
    return (table.get(plain(word), "unknown") if plain(word) else ""), f"{what} {words(word)}"


def spoken(word: Any) -> Any:
    return None if plain(word) in SILENT else word


def hpe_reasons(drive: dict[str, Any]) -> list[tuple[str, str]]:
    """["PredictiveFail"] -> [("warn", "predictive fail")]"""
    said = drive.get("DiskDriveStatusReasons")
    reasons = filter(spoken, said if isinstance(said, list) else [])
    return [(HPE_REASON.get(plain(reason), "unknown"), re.sub(r"(?<=[a-z])(?=[A-Z])", " ", words(reason)).lower()) for reason in reasons]


def state_in_a_bmc(drive: dict[str, Any]) -> tuple[str, str, float | None]:
    """How a disk is, why, and how far it is filled. Every maker has words of his own, and the worst of them counts."""
    dell, hpe, overall = part(drive, "Oem", "Dell"), part(drive, "Oem", "Hpe"), part(drive, "Status")
    physical, own = part(dell, "DellPhysicalDisk"), part(hpe, "DriveStatus")
    hot = plain(part(hpe, "TemperatureStatus").get("Health")) in {"warning", "critical"}
    raid = next(filter(None, map(spoken, (physical.get("RaidStatus"), dell.get("RaidStatus"), part(dell, "DellPCIeSSD").get("RaidStatus")))), None)
    jobs = [(physical.get("OperationName"), physical.get("OperationPercentCompletePercent")), *((job.get("OperationName"), job.get("PercentageComplete")) for job in rows(drive.get("Operations")))]
    filled = [number(percent) for name, percent in jobs if FILLING.search(words(name))]
    spare = plain(drive.get("HotspareType")) in {"global", "dedicated", "chassis"} or plain(drive.get("DiskDriveUse")) == "spare"
    found = [
        # At HPE there is one health for the disk alone and one for everything about it. The latter is bad as well when the disk is only hot.
        meaning(HEALTH, None if hot and own.get("Health") else overall.get("Health"), "health"),
        meaning(HEALTH, own.get("Health"), "health"),
        meaning(STATE, overall.get("State"), "state"),
        meaning(STATE, own.get("State"), "state"),
        meaning(RAID, raid, "RAID status"),
        meaning(RAID, spoken(part(drive, "Oem", "Lenovo").get("DriveStatus")), "status"),
        meaning(LIGHT, spoken(drive.get("StatusIndicator")), "light"),
        *hpe_reasons(drive),
        ("warn" if drive.get("FailurePredicted") is True or "present" in plain(physical.get("PredictiveFailureState")) else "", "predicted failure"),
        ("warn" if hot else "", "too hot"),
        ("warn" if plain(hpe.get("FaultLED")) in {"lit", "blinking"} else "", "fault light"),
        ("rebuild" if filled else "", ""),
        ("spare" if spare else "", ""),
    ]
    said = {state for state, _ in found}
    # A disk that the controller misses is "Absent" too, but its bay is no empty one.
    if "empty" in said and not ("failed" in said and (words(drive.get("SerialNumber")) or words(drive.get("Model")))):
        return "empty", "", None
    # A word that nobody knows is not outdone by an "OK" beside it.
    state = next((state for state in ("failed", "rebuild", "warn", "unknown", "spare", "ok") if state in said), "unknown")
    if state in {"spare", "ok"}:
        # HPE reads the health of some disks only once. What it says then may be months old.
        return ("unknown", "its health is only read when the server starts", None) if plain(hpe.get("HealthUpdated")) == "boot" else (state, "", None)
    why = [reason for one, reason in found if one in ({"unknown"} if state == "unknown" else {"failed", "warn", "empty"})]
    if state != "unknown":
        why.append(words(physical.get("ErrorDescription")))
    percent = next((percent for percent in filled if percent is not None), None) if state == "rebuild" else None
    return state, ", ".join(dict.fromkeys(filter(None, why))) or ("" if state == "rebuild" else "no word about its health"), percent


def dell_cage(name: str) -> str:
    """Several controllers can share the bays of one Dell, so there the enclosure counts without its controller."""
    return re.sub(r"^(Enclosure\.Internal\.[\d-]+):.*", r"\1", name)


def hpe_cage(port: str, box: str, controller: str) -> tuple[str, bool]:
    """A cage in the server, or a shelf outside. The first bays of a cage often hang on one port and the rest on another."""
    return (f"{controller}:{port}:{box}", False) if port.endswith("E") else (f"box {box}", True)


def other_cage(drive: dict[str, Any], controller: str) -> str:
    """The enclosure at all other makers. A Lenovo names one and the same chassis for every drive, also for the M.2 ones that begin with bay 0 as well, so the controller belongs to it."""
    own = OWN_CHASSIS.search(link(drive))
    chassis = unquote(own[1]) if own else last(link(part(drive, "Links", "Chassis")))
    names_it = controller and re.match(rf"{re.escape(controller)}(\W|$)", chassis)  # HA-RAID.0.StorageEnclosure.1
    return chassis if names_it or not chassis else f"{chassis} {controller}".strip()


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
        cage, inside = other_cage(drive, controller), True
        numbers += [found[1] for found in map(NUMBERED.search, labels) if found]
    return cage, inside, next((slot for slot in map(bay_number, numbers) if slot is not None), None)


class Disk(NamedTuple):
    """A disk that a BMC lists, and where it sits."""

    cage: str  # The enclosure in the words of the BMC. "" when it does not say in which one the disk is.
    inside: bool
    slot: int | None  # None when nobody can say which bay it is.
    controller: str
    called: str  # The name that the BMC has for it.
    chassis: str  # Where the BMC tells more about the enclosure.
    small: bool | None  # A 2.5 inch disk, if somebody says so.
    bay: Bay


def disk_of(drive: dict[str, Any], controller: str) -> Disk:
    cage, inside, slot = place_of(drive, controller)
    state, why, percent = state_in_a_bmc(drive)
    bay = make_bay(slot or 0, state, why)
    if state != "empty":
        volume = last(link(next(iter(rows(part(drive, "Links").get("Volumes"))), {}))).partition(":")[0]
        bay.update(
            size=whole(drive.get("CapacityBytes")) or (whole(drive.get("CapacityMiB")) or 0) * 1048576 or None, model=words(drive.get("Model")), serial=words(drive.get("SerialNumber")),
            heat=number(part(drive, "Oem", "Hpe").get("CurrentTemperatureCelsius")) or number(drive.get("CurrentTemperatureCelsius")) or None,
            percent=percent, group=f"volume {volume}" if volume.isdigit() else volume,
        )
        if plain(drive.get("MediaType")) == "ssd":
            bay["ssd"] = True
            bay = with_its_life(bay, life_used(drive.get("PredictedMediaLifeLeftPercent")))
    form = words(part(drive, "Oem", "Dell", "DellPhysicalDisk").get("DriveFormFactor")) or words(drive.get("FormFactor"))
    small = bool(re.search(r"2[._]5|edsff", form, re.I)) if form else None
    return Disk(cage, inside, slot, controller, words(drive.get("Id")) or words(drive.get("Name")), link(part(drive, "Links", "Chassis")), small, bay)


def beside_the_others(disks: list[Disk]) -> list[Disk]:
    """A drive of which the BMC does not say where it is belongs to the others of its controller, when all of those are in one enclosure."""
    cages: dict[str, set[tuple[str, bool]]] = {}
    for disk in disks:
        if disk.cage:
            cages.setdefault(disk.controller, set()).add((disk.cage, disk.inside))
    found = []
    for disk in disks:
        its = cages.get(disk.controller, set())
        cage, inside = (disk.cage, disk.inside) if disk.cage else next(iter(its)) if len(its) == 1 else (disk.controller, disk.inside)
        found.append(disk._replace(cage=cage, inside=inside))
    return found


def one_disk(one: Disk, other: Disk) -> Disk:
    """Two entries about the same disk as one. Whoever knows the bay says where it is, and the worse word about it counts."""
    place, twin = sorted((one, other), key=lambda disk: (disk.slot is None, disk.controller))
    worse, better = sorted((place.bay, twin.bay), key=lambda bay: WORST_FIRST.index(bay["state"]))
    about = {name: worse[name] or better[name] for name in (*DESCRIBES, "heat")} | of_both(worse, better)
    return place._replace(small=twin.small if place.small is None else place.small, bay={**worse, **about})


def each_once(disks: Iterable[Disk]) -> list[Disk]:
    """Two controllers can list the same disk, and so can two lists of one controller. A serial number that one controller has in two bays is no real one."""
    bays: dict[tuple[str, str], set[tuple[str, int]]] = {}
    for disk in disks:
        if disk.slot is not None:
            bays.setdefault((serial_of(disk.bay), disk.controller), set()).add((disk.cage, disk.slot))
    worthless = {"", *(serial for (serial, _), its in bays.items() if len(its) > 1)}
    found: list[Disk] = []
    known: dict[str, int] = {}
    for disk in disks:
        serial = serial_of(disk.bay)
        if serial in worthless or serial not in known:
            known[serial] = len(found)
            found.append(disk)
        else:
            found[known[serial]] = one_disk(found[known[serial]], disk)
    return found


def claims(disks: Iterable[Disk], name_of: Callable[[Disk], str]) -> dict[tuple[str, bool, int | None], list[Disk]]:
    """Who says that he is in which bay. Two entries are two disks only when their serial numbers say so."""
    found: dict[tuple[str, bool, int | None], list[Disk]] = {}
    for disk in disks:
        bay, serial = found.setdefault((name_of(disk), disk.inside, disk.slot), []), serial_of(disk.bay)
        twin = next((place for place, other in enumerate(bay) if not serial or serial_of(other.bay) in {"", serial}), None) if disk.slot is not None else None
        if twin is None:
            bay.append(disk)
        else:
            bay[twin] = one_disk(bay[twin], disk)
    return found


CROWDED = "the BMC names two disks for this bay"


def in_cages(disks: list[Disk], notes: dict[str, Any]) -> dict[tuple[str, bool], list[Disk]]:
    """The disks by enclosure, every one of them once, and one in a bay.

    Nobody gets a bay only because it is free there: then a good disk would cover a dead one. When the disks of two controllers claim the same bay,
    each controller has a box of its own. When those of one controller do, or when the BMC names no bay, nobody knows where they are: they are in
    a box of their own as well, without a number. "notes" keeps both in mind for a week, so that nothing moves only because one of the two is dead.
    """
    there, now = each_once([disk for disk in disks if disk.bay["state"] != "empty"]), time.monotonic()
    apart, crowded = notes.setdefault("apart", {}), notes.setdefault("crowded", {})
    for (cage, _, slot), several in claims(there, lambda disk: disk.cage).items():
        if slot is not None and len({disk.controller for disk in several}) > 1:
            apart[cage] = now

    def name_of(disk: Disk) -> str:
        return f"{disk.cage} {disk.controller}" if now - apart.get(disk.cage, -math.inf) < WEEK else disk.cage

    found: dict[tuple[str, bool], list[Disk]] = {}
    marks = []
    for (name, inside, slot), several in claims(there, name_of).items():
        if slot is not None and len(several) > 1:
            crowded[name, slot] = now
        if slot is not None and now - crowded.get((name, slot), -math.inf) >= WEEK:
            found.setdefault((name, inside), []).append(several[0])
            continue
        found.setdefault((f"{name} loose".strip(), inside), []).extend(disk._replace(slot=None) for disk in several)
        if slot is not None:
            marks.append(((name, inside), several[0]._replace(bay=make_bay(slot, "unknown", CROWDED))))
    for disk in disks:
        if disk.bay["state"] == "empty" and disk.slot is not None:
            its = found.setdefault((name_of(disk), disk.inside), [])
            if disk.slot not in {other.slot for other in its}:  # Another controller may know the disk in it.
                its.append(disk)
    for cage, mark in marks:
        if cage in found:  # A box with nothing but such bays tells nobody anything.
            found[cage] = [disk for disk in found[cage] if disk.slot != mark.slot] + [mark]
    return found


def new_enough(system: dict[str, Any]) -> bool:
    """Whether a Dell may be asked about its enclosures. An iDRAC 8 can fall over that question and start anew. Newer ones came with the 14th generation."""
    age = re.match(r"(\d+)G", words(part(system, "Oem", "Dell", "DellSystem").get("SystemGeneration")))
    model = re.search(r"PowerEdge [A-Z]+\d(\d)", words(system.get("Model")))
    return int(age[1]) >= 14 if age else bool(model) and int(model[1]) >= 4


# ---------------------------------------------------------------------------
# The BMC of a server
# ---------------------------------------------------------------------------


ROOT, SYSTEMS = "/redfish/v1/", "/redfish/v1/Systems"
# How a BMC says that the account is wrong when its status does not say so: an iLO sends 400 and "UnauthorizedLoginAttempt".
NO_ACCOUNT = re.compile(r"unauthori[sz]ed|credential|authenticat|log ?in failed|(invalid|wrong|incorrect)[^.{}]{0,20}(user|password)", re.I)
REST = 40.0  # Seconds that one look keeps for the questions after the ones about the drives.
ROUND = 3600.0  # So old the answer about one drive may be, because a slow BMC does not get through with all of them in one look.


def smart_corner(system: dict[str, Any]) -> str:
    """An iLO 5 keeps the disks of its Smart Array in a corner of their own."""
    return link(part(system, "Oem", "Hpe", "Links", "SmartStorage"))


class Said(NamedTuple):
    """What a BMC has said about one drive on its lists."""

    system: str
    controller: str
    asked: float = -math.inf
    told: float = -math.inf  # When the last good answer came.
    disk: Disk | None = None  # What it said.
    trouble: str = ""  # Why there was no good one the last time.
    look: float = 0.0  # When the look began in which it said this.
    since: float = math.inf  # When the look began in which the trouble began.


def run_anew(before: dict[str, Said], said: dict[str, Said]) -> bool:
    """Whether another disk answers at an address than before. Then the addresses of all others may have changed as well, because some BMCs count their drives anew when one is gone."""
    was, now = ({place: serial_of(one.disk.bay) for place, one in lists.items() if one.disk} for lists in (before, said))
    return any(was.get(place, serial) != serial for place, serial in now.items())


class Lists(NamedTuple):
    """What a disk that is missing has to be compared with."""

    began: float  # When this look began.
    drives: list[tuple[float, float]]  # For every drive that is listed: when it said last who it is, and since when it cannot be read.

    def prove(self, missed: float) -> bool:
        """Whether a disk that is missed since then is really gone. Every drive that has not said since then who it is may be this one, only not if it could not be read before that already."""
        return not any(told < missed <= trouble for told, trouble in self.drives)


class Redfish(Talk):
    """The questions to one BMC. They only read. A session that was opened for them is the only thing that is ever made there, and Turns closes it."""

    def __init__(self, ask: Ask, known: Known, until: float) -> None:
        super().__init__(ask, known.board.address, until)
        self.known, self.began = known, time.time()
        self.answered = self.tired = False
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
        """The same for what is only good to know. A BMC that breaks down over it is spared this question for a day, and what it said about its disks still counts."""
        if self.can(name) and not self.tired:
            try:
                return self.slowly(name, ask)
            except (NotAllowed, Without):
                self.cannot(name)
            except Refused:
                self.cannot(name)
                raise
            except (TimeoutError, ConnectionError) as exc:
                self.tired = True
                if not isinstance(exc, TooLong):
                    self.cannot(name)
            except OSError:
                pass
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
            account = self.account()
            status, _, text = self.say(quote(place, safe="/:@!$&'()*+,;=~%?") + way, {"Accept": "application/json", **account})
            if status in {429, 503}:
                raise Busy(status)
            if status not in {401, 403}:
                self.answered = True
                return status, answer_in(text)
            if LICENSE.search(text):
                raise Without
            if "Authorization" in account and status == 401:
                raise Refused
            # A key that is new, or was good for another question, is no wrong one. A "401" says that it is, so there it has to be both.
            if "Authorization" in account or self.signed_in + self.answered > (status == 401):
                raise NotAllowed
            if self.signed_in:
                self.cannot("session")  # It gives out keys and does not take them.
            self.known.notes["token"] = ""

    def account(self) -> dict[str, str]:
        """Who is asking. A session is one login for all questions. With the password in every question, each of them is a login, and a BMC that asks a directory needs seconds for it."""
        if not self.known.notes.get("token") and self.can("session"):
            self.sign_in()
        token = self.known.notes.get("token")
        return {"X-Auth-Token": token} if token else {"Authorization": basic(self.known.board)}

    def sign_in(self) -> None:
        """A BMC that has no sessions, or no room for one more, gets the password with every question for a day."""
        self.signed_in, place = True, link(part(self.slowly(ROOT, self.root), "Links", "Sessions"))
        if not place:
            return self.cannot("session")
        account = json.dumps({"UserName": self.known.board.user, "Password": self.known.board.password})
        try:
            status, headers, text = self.say(place, {"Accept": "application/json", "Content-Type": "application/json"}, account)
        except OSError as exc:
            if not isinstance(exc, TooLong):
                self.cannot("session")
            raise
        token = next((value for name, value in headers.items() if name.lower() == "x-auth-token"), "")
        if status in {200, 201} and token:
            # Some tell a whole address, and only the place in it counts.
            place = urlsplit(next((value for name, value in headers.items() if name.lower() == "location"), "")).path
            self.known.notes.update(token=token, session=place if link({"@odata.id": place}) else "")
        elif LICENSE.search(text):
            raise Without
        elif status in {401, 403} or NO_ACCOUNT.search(text):
            raise Refused
        else:
            self.cannot("session")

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
            except (TimeoutError, ConnectionError) as exc:
                if not isinstance(exc, TooLong):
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

    def drives(self, system: dict[str, Any]) -> Iterator[tuple[str, dict[str, Any]]]:
        """Every drive on the lists of a system, with the name of the controller. Some BMCs say no more there than where it lives."""
        called = self.known.notes.setdefault("controllers", {})  # What people know them by.
        for controller in self.members(link(system.get("Storage"))) if link(system.get("Storage")) else ():
            place = link(controller)
            called[last(place)] = " ".join(dict.fromkeys(filter(None, (words(one.get(name)) for one in (controller, *rows(controller.get("StorageControllers"))) for name in ("Name", "Model")))))
            if place and self.way and self.can("one") and any(map(only_link, rows(controller.get("Drives")))):
                controller = self.full(place, "one")
                if any(map(only_link, rows(controller.get("Drives")))):
                    self.cannot("one")
            for drive in rows(controller.get("Drives")):
                yield last(place), drive
        if smart_corner(system):
            yield from self.smart_drives(smart_corner(system))

    def read(self, listed: Iterable[tuple[str, str, dict[str, Any]]]) -> tuple[dict[str, list[Disk]], float, Lists]:
        """The disks behind the drives on the lists, by system, from when the oldest answer about them is, and what tells whether a missing disk is gone.

        A drive that hangs or says nonsense does not touch the others. Its last good answer counts for a while. Then it is an unknown disk, in the bay where it was.
        """
        before, said, links = self.known.notes.get("drives", {}), {}, []
        for system, controller, one in listed:
            place, now = link(one), time.monotonic()
            if place in said:
                continue  # Two controllers can name the same place.
            if describes(one):
                said[place or f"{controller} {len(said)}"] = Said(system, controller, now, now, disk_of(one, controller), look=self.began)
            elif place:
                said[place] = before.get(place, Said(system, controller))._replace(system=system, controller=controller)
                links.append(place)
        self.known.notes["drives"] = said
        self.ask_about(links, said)
        if run_anew(before, said):  # Then one that cannot be read may be another one than before.
            said.update({place: one._replace(since=self.began) for place, one in said.items() if one.trouble})
        found: dict[str, list[Disk]] = {}
        now = oldest = time.monotonic()
        for place, one in said.items():
            disk = one.disk or disk_of({"@odata.id": place, "Id": last(place)}, one.controller)
            if now - one.told < (Boards.GOOD_FOR if one.trouble else ROUND):
                oldest = min(oldest, one.told)
            elif one.trouble:
                disk = disk._replace(bay=unknown_now(disk.bay, one.trouble))
            else:
                raise TooLong("there are more drives than time")
            found.setdefault(one.system, []).append(disk)
        return found, time.time() - (now - oldest), Lists(self.began, [(one.look, one.since) for place, one in said.items() if not OWN_BAY.match(last(place))])

    def ask_about(self, links: list[str], said: dict[str, Said]) -> None:
        """Where the BMC gives only links, every drive is a question of its own. The one that has waited longest comes first, so a slow BMC gets through with all of them after a few looks."""
        hanging, answered, failure = 0, len(links) < len(said), None
        for place in sorted(links, key=lambda place: said[place].asked):
            if hanging == 3 or time.monotonic() > self.until - REST:
                break  # The others have their turn the next time.
            one = said[place]
            try:
                status, answer = self.get(place)
            except TooLong:
                break
            except (Refused, OSError) as exc:
                hanging, failure = hanging + 1, exc
                reason = f"HTTP {exc.status}" if isinstance(exc, Busy) else "not allowed" if isinstance(exc, Refused) else "no answer"
                said[place] = one._replace(asked=time.monotonic(), trouble=f"the BMC cannot read it ({reason})", since=one.since if one.trouble else self.began)
                if isinstance(exc, Refused) and not isinstance(exc, NotAllowed) and said[place].trouble != one.trouble:
                    raise  # Each further question may count as one more wrong password. When only this drive says no the next time as well, it is not the password.
                continue
            hanging, answered, now = 0, True, time.monotonic()
            if status == 200 and describes(answer):
                said[place] = Said(one.system, one.controller, now, now, disk_of({"@odata.id": place, **answer}, one.controller), look=self.began)
            else:
                reason = "says nothing about it" if status == 200 else f"cannot read it (HTTP {status})"
                said[place] = one._replace(asked=now, told=-math.inf, trouble=f"the BMC {reason}", since=one.since if one.trouble else self.began)
        if failure and not answered:
            raise failure  # Not one of them says anything, so it is the BMC and not a drive.

    def smart_controllers(self, corner: str) -> Iterator[tuple[str, dict[str, Any]]]:
        links = self.slowly(corner, lambda: part(self.get(corner)[1], "Links"))
        for kind in ("ArrayControllers", "HostBusAdapters"):
            for controller in self.members(link(links.get(kind)) or f"{corner.rstrip('/')}/{kind}/"):
                if link(controller):
                    yield link(controller).rstrip("/"), part(controller, "Links")

    def smart_drives(self, corner: str) -> Iterator[tuple[str, dict[str, Any]]]:
        for place, links in self.smart_controllers(corner):
            for name, folder in (("PhysicalDrives", "DiskDrives"), ("UnconfiguredDrives", "UnconfiguredDrives")):
                for drive in self.listed(link(links.get(name)) or f"{place}/{folder}/"):
                    yield last(place), drive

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
    """What the BMCs of the servers say about their disks: iDRAC, iLO, XCC, Supermicro and OpenBMC. They are slow, so they are asked every five minutes.

    Some are so slow that one look is not enough for all drives. Then the next one goes on, and "looked" is the time of the oldest answer.
    """

    PAUSES = {"ok": 300.0, "silent": 120.0, "refused": 900.0, "without": 900.0}
    GOOD_FOR = 900.0
    LONGEST = 240.0

    def _read(self, known: Known, until: float) -> list[Box]:
        bmc, before = Redfish(self.ask, known, until), known.notes.setdefault("boxes", {})
        systems = {place: bmc.needed(place) for place in bmc.slowly(SYSTEMS, bmc.systems)}
        # A board with GPUs can be a system as well. It has no disks, and it can be on while the server is off, so each of them counts for itself.
        systems = {place: system for place, system in systems.items() if system.get("PowerState") in OFF or link(system.get("Storage")) or smart_corner(system)}
        if not systems:
            raise Without
        running = {place: system for place, system in systems.items() if system.get("PowerState") not in OFF}
        disks, looked, lists = bmc.read([(place, *drive) for place, system in running.items() for drive in bmc.drives(system)])
        found: list[Box] = []
        for place in systems:
            boxes = before.get(place, [])
            if place not in running:
                # What it says about the disks now is from yesterday, or it lists none.
                boxes = [quiet({**box, "looked": looked}, SERVER_OFF) for box in boxes]
            else:
                # Where nothing is listed any more, the bays are empty. together() knows what was in them.
                boxes = self._boxes(known, bmc, running[place], disks.get(place, []), looked) or [
                    {**box, "looked": looked, "slots": [make_bay(bay["slot"], "empty") for bay in box["slots"]]} for box in boxes
                ]
                taken = {box["id"] for other, its in before.items() if other != place for box in its}
                before[place] = boxes = [{**box, "id": f"{box['id']} {last(place)}"} if box["id"] in taken else box for box in boxes]
            found += boxes
        return [{**box, "_lists": lists} for box in found]

    def _boxes(self, known: Known, bmc: Redfish, system: dict[str, Any], disks: list[Disk], looked: float) -> list[Box]:
        """The boxes of one system. How many bays they have comes last, because it is only good to know."""
        corner = smart_corner(system)
        cages = dict(bmc.maybe(f"{corner} cages", lambda: bmc.smart_cages(corner))) if corner else {}
        if new_enough(system):
            for place in sorted({disk.chassis for disk in disks if "Enclosure." in disk.chassis}):
                about, cage = bmc.maybe(place, lambda place=place: bmc.enclosure(place)), dell_cage(last(place))
                cages[cage] = {**cages.get(cage, {}), **about, "bays": max(about.get("bays", 0), cages.get(cage, {}).get("bays", 0))}
        found, called = in_cages(beside_the_others(disks), known.notes), known.notes.get("controllers", {})
        found = {key: [disk._replace(bay={**disk.bay, "_by": f"{disk.controller} {called.get(disk.controller, '')}".strip()}) for disk in its] for key, its in found.items()}
        return [self._box(known.board.server, system, cage, inside, its, cages.get(its[0].cage, {}), looked) for (cage, inside), its in found.items()]

    @staticmethod
    def _box(server: str, system: dict[str, Any], cage: str, inside: bool, disks: list[Disk], about: dict[str, Any], looked: float) -> Box:
        host, told = short(server), about.get("bays", 0)
        vendor, model = maker(system.get("Manufacturer")), hardware.clean(words(system.get("Model")))
        units = hardware.known_units(vendor, model) if inside else None
        if not inside:
            model = re.sub(r"\s+\d+:\d+$", "", about.get("model") or about.get("name") or "")
        name, shared = about.get("name") or re.sub(r"^\d+ ", "", disks[0].cage), re.sub(r"(^| )loose$", "", cage.removeprefix(disks[0].cage)).strip()
        name = " ".join(filter(None, (name if re.search(r"[a-z]", name, re.I) else "", shared)))  # Where two controllers share an enclosure, theirs belongs to it.
        if disks[0].slot is None:
            # The numbers are made up here, so the name that the BMC has for the disk has to help.
            gaps, slots = "", [{**disk.bay, "slot": number, "device": disk.called} for number, disk in enumerate(disks, 1)]
        else:
            # Dell lists only disks, and so does a RAID controller that has said how many bays there are. The others do not say what a gap means.
            gaps, numbers = "empty" if vendor == "Dell" or told else "unknown", {disk.slot for disk in disks}
            first = first_bay(numbers, told, 0 if vendor == "Dell" or 0 in numbers else 1)
            slots = all_bays(({**disk.bay, "slot": disk.slot} for disk in disks), told, first, gaps)
        small = next((disk.small for disk in disks if disk.small is not None), None)
        key, shape = f"{host}/bmc/{cage.replace('/', '-') or 'disks'}", shape_of(vendor, model, len(slots), units, small)
        return make_box(key, "bmc", looked, slots, shape, vendor=vendor, model=model, name=name, host=host, inside=inside, gaps=gaps, small=small)


# ---------------------------------------------------------------------------
# All sources together
# ---------------------------------------------------------------------------


WEEK, SEASON = 7 * DAY, 90 * DAY
DOUBT = 1800.0  # So long it may take a server that starts until its BMC lists all disks again.


def is_news(box: Box) -> bool:
    """Whether somebody says this now, and did not only say it before he fell silent."""
    return not all(map(is_quiet, box["slots"]))


def is_plain(box: Box) -> bool:
    """Disks of which nobody knows the bays. Somebody made up their numbers, so only a serial number can tell where one of them sits."""
    return not box["_gaps"]


def origin(key: str) -> str:
    """The array or the BMC that a box came from: "me5-1" of "me5-1/0"."""
    return key.rpartition("/")[0]


def filled(box: Box, first: int = MOST_BAYS) -> Box:
    """The same box without holes between its numbers, because the page draws the bays by their place in the list. Made up numbers have no bays between them."""
    if is_plain(box) or not box["slots"]:
        return box
    return {**box, "slots": all_bays(box["slots"], 0, min(first, *(bay["slot"] for bay in box["slots"])), box["_gaps"])}


def same_disk(one: Mapping[str, Any], other: Mapping[str, Any]) -> bool:
    """By the serial number, and where one of the two has none, by the name."""
    mine, its = serial_of(one), serial_of(other)
    return mine == its if mine and its else bool(one["device"]) and one["device"] == other["device"]


def keep_numbers(bays: list[Bay], disks: Mapping[str, Mapping[str, Any]]) -> list[Bay]:
    """Made up numbers that stay: every disk keeps the one that it had, also when another one is gone. A new disk gets the number of a missing one, best of the one with its name."""
    left, kept, new = dict(disks), {}, []
    for bay in bays:
        slot = next((slot for slot, disk in left.items() if same_disk(bay, disk)), None)
        if slot is None:
            new.append(bay)
        else:
            del left[slot]
            kept[int(slot)] = bay
    for bay in new:
        if left:
            slot = min(left, key=lambda slot: (left[slot]["device"] != bay["device"], int(slot)))
            del left[slot]
        else:
            slot = next(free for free in range(1, len(kept) + 2) if free not in kept)
        kept[int(slot)] = bay
    return [{**kept[slot], "slot": slot} for slot in sorted(kept)]


def put_back(box: Box, shelf: dict[str, Any], seen: BySerial, named: BySerial | None, home: str, zone: tzinfo | None) -> None:
    """Shows the disks that were in this box and are not listed any more in their old bays, and remembers the ones that are.

    "shelf" is what is remembered of the box. "seen" are all disks that somebody sees, with the server when it is only known that they are somewhere in it.
    "named" are those that the server of this box speaks of, also the ones that it misses. None is a server that says nothing.
    "home" is the server when a disk that is somewhere in it may be in this box, and "" when the server would know.
    """
    disks, looked, news = shelf["disks"], box["looked"], is_news(box)
    if is_plain(box):
        box["slots"] = keep_numbers([bay for bay in box["slots"] if bay["state"] != "empty"], disks)
    # After a silence nobody can say whether the server was off, and is only starting now.
    if not news:
        shelf["quiet"] = True
    elif shelf.pop("quiet", False) or looked - shelf.get("seen", looked) > DOUBT:
        shelf["back"] = looked
    starting = box["source"] != "array" and 0 <= looked - shelf.get("back", -math.inf) < DOUBT
    lists = box.get("_lists") or Lists(looked, [])  # An array says everything at once.
    bays, missing = {bay["slot"]: bay for bay in box["slots"]}, {}
    for slot, disk in list(disks.items()):
        bay, serial = bays.get(int(slot)), serial_of(disk)
        if bay and (has_disk(bay) or (news and not is_gap(bay))):
            continue
        elsewhere = any(host != home for host in seen.find(serial))
        if not news and not elsewhere:  # Nobody knows how it is now, but which disk it was stays readable.
            bays[int(slot)] = make_bay(int(slot), "unknown", box["slots"][0]["why"], **{name: disk[name] for name in DESCRIBES})
            if disk.get("sure"):
                bays[int(slot)].update(_gone=disk["gone"], _before=f"{GONE} {clock(disk['gone'], zone)}")
            continue
        told = named is not None and bool(named.find(serial))
        # Either the server has spoken of it and does not any more, or somebody said that the bay is to stay empty. Time alone mends nothing.
        settled = disk.get("left_empty", False) or (not told and named is not None and disk.get("told"))
        if settled or elsewhere:
            del disks[slot]
        else:
            disk["told"] = told or disk.get("told", False)
            missing[int(slot)] = disk
    # A server that starts lists its disks one after the other, so then it is no proof when some of them are gone, and neither is it at any time when most of them
    # are gone at once. An array names every empty bay.
    waiting = [disk for disk in missing.values() if not disk.get("sure")]
    sure = len(waiting) <= len(disks) - len(missing) or (len(waiting) == 1 and box["source"] == "array")
    for slot, disk in missing.items():
        disk["gone"] = min(disk.get("gone", lists.began), lists.began)
        disk["sure"] = disk.get("sure", False) or (not starting and lists.prove(disk["gone"]) and (sure or looked - disk["gone"] >= DOUBT))
        why = f"{GONE if disk['sure'] else f'{NOT_LISTED} since'} {clock(disk['gone'], zone)}"
        bays[slot] = {**make_bay(slot, "failed" if disk["sure"] else "unknown", why, **{name: disk[name] for name in DESCRIBES}), "_gone": disk["gone"]}
    for bay in box["slots"]:
        if has_disk(bay):
            disks[str(bay["slot"])] = {**{name: bay[name] for name in DESCRIBES}, **({"by": bay["_by"]} if bay.get("_by") else {})}
    box["slots"] = [bays[slot] for slot in sorted(bays)]
    # Where it begins stays as well, also when the first bay is empty by now.
    box["slots"] = filled(box, *shelf.get("slots", ())[:1])["slots"]
    if not news:  # A BMC that says that its server is off speaks now, but what it knows about the disks is older.
        box["slots"] = [{**(bay if is_quiet(bay) else unknown_now(bay, bays[min(bays)]["why"])), "_looked": shelf.get("seen", looked)} for bay in box["slots"]]


def remembered(boxes: list[Box], memory: dict[str, Any], zone: tzinfo | None) -> list[Box]:
    """Arrays and BMCs list what is there and forget the rest, so this remembers it: a disk that vanished is a broken one until its bay gets another."""
    shelves = memory.setdefault("disks", {})
    listed = {box["id"]: box for box in boxes if box["source"] != "server"}
    seen, named, theirs, lost = BySerial(), {}, {}, {}
    for box in boxes:
        if box["source"] == "server" and not box["inside"]:
            theirs.setdefault(box["host"], []).append(box)
        # A disk at no enclosure is somewhere in its server, so the bay in which the BMC of this one saw it is still the best that anybody knows.
        somewhere = box["host"] if box["source"] == "server" and is_plain(box) else None
        for bay in box["slots"]:
            if is_there(bay):
                seen.add(serial_of(bay), somewhere)
            if box["source"] == "server":
                named.setdefault(box["host"], BySerial()).add(serial_of(bay), bay)
    for key, shelf in shelves.items():
        # A whole shelf is not listed any more, but another one at the same controllers is.
        beside = next((box for box in listed.values() if origin(box["id"]) == origin(key) and is_news(box)), None) if key not in listed else None
        if beside:
            # An older version of this program did not write down what begins with "_".
            box = {"_gaps": "unknown", "_small": None, **shelf["box"]}
            lost[key] = {**box, "looked": beside["looked"], "_lists": beside.get("_lists"), "slots": [make_bay(slot, "empty") for slot in shelf["slots"]]}
    for key, box in {**listed, **lost}.items():
        shelf, news = shelves.setdefault(key, {"disks": {}}), is_news(box)
        itself = not box["inside"] and any(common_disks(one, {"slots": [*shelf["disks"].values()]}) for one in theirs.get(box["host"], ()))  # Its server sees this shelf as well.
        put_back(box, shelf, seen, named.get(box["host"]), "" if itself else box["host"], zone)
        if news or "seen" not in shelf:
            shelf["seen"] = box["looked"]  # When its source last said something. A list without this box counts as well.
        if key in listed and (news or "box" not in shelf):
            shelf.update(box={name: value for name, value in box.items() if name not in {"slots", "looked", "_lists"}}, slots=[bay["slot"] for bay in box["slots"]])
    # Only what this program has asked itself. The clock of a server may be wrong by years.
    newest = max((box["looked"] for box in listed.values()), default=0.0)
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
    first, second = (its, mine) if its.get("_from") == "server" and mine.get("_from") != "server" else (mine, its)
    for gone, other in ((first, second), (second, first)):
        if "_gone" not in gone or "_gone" in other:
            continue
        # That a BMC does not list a disk any more says less than what somebody else knows about it. "Empty" is a better word only from a server, and after a day: until then it tells what it misses.
        knows = has_disk(other) and not is_quiet(other)
        if knows or (other["state"] == "empty" and other.get("_from") == "server" and other["_looked"] - gone["_gone"] > DAY):
            return {**other, "slot": mine["slot"]}
    if has_disk(first) and has_disk(second) and serial_of(first) and serial_of(second) and not one_serial(serial_of(first), serial_of(second)):
        # Somebody changed the disk. What one of the two says now counts more than what is only remembered of the other, and otherwise the later disk is the right one.
        return {**max(first, second, key=lambda bay: (not is_quiet(bay) and "_gone" not in bay, bay.get("_gone", bay["_looked"]))), "slot": mine["slot"]}
    worst, other = sorted((first, second), key=rank)
    # Who said that the disk is broken or gone is silent now, and that the other one sees no fault, or no disk, is no proof: only the server with the pool knows what the
    # pool says, and only the BMC what its controller expects. Another server that has taken over the pool does know, when it says that the disk is well.
    took_over = worst["state"] in {"ok", "spare"} and worst["group"] and worst.get("_from") == other.get("_from") == "server"
    if other.get("_before") and not worst.get("_before") and worst["state"] in {"ok", "spare", "unknown", "empty"} and not took_over:
        seen = is_there(worst)
        worst, other = {**other, "_seen": seen, "_looked": max(worst["_looked"], other["_looked"]) if seen else other["_looked"]}, worst
    if worst["state"] == "empty":
        return {**worst, "slot": mine["slot"]}
    same, about = worst["state"] == other["state"], {name: first[name] or second[name] for name in (*DESCRIBES, "heat")} | of_both(first, second)
    why, percent = worst["why"] or (other["why"] if same else ""), other["percent"] if same and worst["percent"] is None else worst["percent"]
    return {**worst, **about, "slot": mine["slot"], "why": why, "percent": percent}


def joined(base: Box, other: Box, shift: int = 0) -> Box:
    """Two views of one box as one. The numbers of the first count, and the look of whoever knows the model."""
    bays = {bay["slot"]: bay for bay in base["slots"]}
    # Where the numbers differ, an empty bay at the end may only be a wrong guess of the first number.
    real = [bay["slot"] for bay in other["slots"] if has_disk(bay) or not shift]
    for bay in other["slots"]:
        slot = bay["slot"] + shift
        if slot in bays:
            bays[slot] = one_bay(bays[slot], bay)
        elif real and real[0] <= bay["slot"] <= real[-1]:
            bays[slot] = {**bay, "slot": slot}
    knows = other if other["units_from"] == "model" and base["units_from"] != "model" else base
    look = {name: knows[name] for name in ("vendor", "model", "units", "units_from", "shape")}
    small = other["_small"] if base["_small"] is None else base["_small"]
    return {**base, **look, "name": base["name"] or other["name"], "slots": [bays[slot] for slot in sorted(bays)], "looked": max(base["looked"], other["looked"]), "_small": small}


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
    """Both boxes, after the first one took over what the second one says about the disks in it. When there is no disk left in the second one, it has no bays any more."""
    # Where one source only remembers a disk and another one sees by now that it is not there, somebody has moved it.
    taken = {id(its): one_bay(mine, its) for mine, its in common_disks(to, source) if mine.get("_seen", True)}
    if not taken:
        return to, source
    news, left = {bay["slot"]: bay for bay in taken.values()}, [bay for bay in source["slots"] if id(bay) not in taken]
    to = {**to, "slots": [news.get(bay["slot"], bay) for bay in to["slots"]], "looked": max(to["looked"], source["looked"])}
    return to, {**source, "slots": left if any(map(has_disk, left)) else []}


def serials(box: Box) -> set[str]:
    return {serial_of(bay) for bay in box["slots"]} - {""}


def same_numbers(one: Box, other: Box) -> bool:
    """Whether two boxes have their disks in the same bays. It is all that there is without serial numbers, so they have to begin with the same number, and most disks have to fit."""
    if not one["slots"] or not other["slots"]:
        return False
    mine, its = ({bay["slot"] for bay in box["slots"] if has_disk(bay)} for box in (one, other))
    return one["slots"][0]["slot"] == other["slots"][0]["slot"] and len(mine & its) * 2 > max(len(mine), len(its))


def view(box: Box) -> str:
    """Who says something about which shelf. The number of the shelf alone is not enough, because two of them may have the same."""
    return f"{box['host']} {box['id']}" if box["source"] == "server" else box["id"]


def by_shelf(views: list[Box], same: Mapping[str, str]) -> list[list[Box]]:
    """All views of one shelf together. The disks in it decide, because not every maker gives each shelf a number of its own."""
    disks = {id(box): serials(box) for box in views}

    def alike(one: Box, two: Box) -> bool:
        ours, theirs, neighbours = disks[id(one)], disks[id(two)], one["host"] == two["host"]
        if one["id"] == two["id"] or same.get(view(one), one["id"]) == same.get(view(two), two["id"]):
            return not ours or not theirs or not ours.isdisjoint(theirs) or bool(common_disks(one, two))
        if one["source"] == two["source"]:
            both = len(ours & theirs)
        else:
            both = len(common_disks(one, two)) if neighbours else 0
        return both * 2 >= min(len(ours), len(theirs)) and both > (0 if neighbours else 1) and shift_of(common_disks(one, two)) is not None

    groups: list[list[Box]] = []
    for box in sorted(views, key=lambda box: not disks[id(box)]):
        its = [group for group in groups if any(alike(box, other) for other in group)]
        if not disks[id(box)] and len(its) > 1:
            its = []  # Two shelves have this number, and without serial numbers nobody can say which of them this is.
        groups = [group for group in groups if not any(group is other for other in its)] + [[*itertools.chain(*its), box]]
    return groups


def one_shelf(boxes: list[Box], memory: dict[str, Any]) -> list[Box]:
    """A shelf that two servers see, or a server and its BMC, is one box.

    Its two sides may have different names, and two shelves may have the same one. Its place in the rack hangs on the name, so whatever name it got
    it keeps, whoever is silent and whoever else comes to see it. That is memory["same"]: view -> name of the shelf, the oldest first.
    """
    same = memory.setdefault("same", {})
    shelves = [box for box in boxes if not box["inside"] and box["source"] != "array"]
    # The server that has a pool on it is the owner. The BMC comes last, it knows nothing of pools.
    shelves.sort(key=lambda box: (box["source"] != "server", not any(bay["group"] for bay in box["slots"]), hardware.natural(box["host"])))
    order, age, wishes = {id(box): place for place, box in enumerate(shelves)}, {key: place for place, key in enumerate(same)}, []
    for group in by_shelf([box for box in shelves if not is_plain(box)], same):
        group.sort(key=lambda box: order[id(box)])
        oldest = min(age.keys() & set(map(view, group)), key=lambda key: age[key], default="")
        first = min(group, key=lambda box: (box["source"] == "bmc", box["id"]))  # A number that a server reads from the shelf itself is a better name than the one of a BMC.
        name = same.get(oldest, first["id"])
        wishes.append((name not in {box["id"] for box in group}, age.get(oldest, len(age)), order[id(group[0])], name, first, group))
    names: dict[str, list[Box]] = {}
    late = []
    for *_, name, first, group in sorted(wishes, key=lambda wish: wish[:3]):
        if name in names:
            late.append((first, group))
        else:
            names[name] = group
    for first, group in late:
        own = f"{first['host']}/{first['id']}"
        names[next(name for name in itertools.chain((first["id"], own), (f"{own} {number}" for number in itertools.count(2))) if name not in names)] = group
    found = []
    for name, (base, *others) in names.items():
        same.update(dict.fromkeys(map(view, (base, *others)), name))
        for box in sorted(others, key=lambda box: not common_disks(base, box)) if len(others) > 1 else others:
            pairs = common_disks(base, box)
            shift = shift_of(pairs) if pairs else 0
            base = moved(base, box)[0] if shift is None else joined(base, box, shift)
        found.append({**base, "id": name})
    for box in filter(is_plain, shelves):
        for place, shelf in enumerate(found):
            found[place], box = moved(shelf, box)
        found.append(box)
    return [box for box in boxes if box["inside"] or box["source"] == "array"] + found


def not_yet_heard(boxes: list[Box], memory: Mapping[str, Any], zone: tzinfo | None) -> list[Box]:
    """The boxes of the BMCs that have not answered since the start of this program, as they were the last time.

    The word of the server is there long before. Without this its front would have another name until then, and people would hear of the same broken disk once more.
    """
    heard = {box["host"] for box in boxes if box["source"] == "bmc"}
    servers = {box["host"]: box["looked"] for box in boxes if box["source"] == "server"}
    seen, found = BySerial(), []
    for box in boxes:
        for bay in filter(is_there, box["slots"]):
            seen.add(serial_of(bay), box["host"])
    for key, shelf in memory.get("disks", {}).items():
        about = {"_gaps": "unknown", "_small": None, **shelf.get("box", {})}
        host = about.get("host")
        if about.get("source") != "bmc" or host in heard or not shelf.get("slots") or not 0 <= servers.get(host, 0.0) - shelf.get("seen", 0.0) < WEEK:
            continue
        why, bays = f"{NO_NEWS} since {clock(shelf['seen'], zone)}", []
        for slot in shelf["slots"]:
            disk = shelf["disks"].get(str(slot))
            if not disk or any(other != host for other in seen.find(serial_of(disk))):
                bays.append(make_bay(slot, "unknown", why))
                continue
            bays.append(make_bay(slot, "unknown", why, **{name: disk[name] for name in DESCRIBES}))
            if disk.get("sure"):
                bays[-1].update(_gone=disk["gone"], _before=f"{GONE} {clock(disk['gone'], zone)}")
        found.append({**about, "looked": shelf["seen"], "slots": bays})
    return found


def in_their_shelves(boxes: list[Box]) -> list[Box]:
    """A server whose kernel knows nothing of enclosures lists the disks of a shelf like those in its own front. When only its BMC knows the shelf, they belong there."""
    found, views = list(boxes), {}
    for place, box in enumerate(boxes):
        if box["source"] == "server":
            views.setdefault(box["host"], []).append(place)
    for place, shelf in enumerate(boxes):
        its = views.get(shelf["host"], []) if shelf["source"] == "bmc" and not shelf["inside"] else []
        if any(common_disks(boxes[view], shelf) for view in its if not boxes[view]["inside"]):
            continue  # The server knows this shelf itself.
        for front in its:
            found[place], found[front] = moved(found[place], found[front])
    return found


def one_front(boxes: list[Box]) -> list[Box]:
    """A server and its BMC speak about the same disks. The BMC knows the numbers that stand on the metal of the front, the server knows its pools and its shelves."""
    boards: dict[str, list[Box]] = {}
    servers, found = [], []
    for box in boxes:
        if box["source"] == "server":
            servers.append(box)
        elif box["source"] == "bmc" and box["inside"]:
            boards.setdefault(box["host"], []).append(box)
        else:
            found.append(box)
    fronts = Counter(box["host"] for box in servers if box["inside"] and not is_plain(box))
    # What sits in a shelf for sure comes first, and the disks of which nobody knows the bay come last.
    for mine in sorted(servers, key=lambda box: (box["inside"], is_plain(box))):
        sides = boards.get(mine["host"], [])
        for place, side in enumerate(sides):
            if not mine["inside"] or (is_plain(side) and not is_plain(mine)):
                mine, sides[place] = moved(mine, side)  # A BMC may list the disks of a shelf as if they were in the server.
        cages = {place: common_disks(side, mine) for place, side in enumerate(sides) if side["slots"] and not is_plain(side)}
        if mine["inside"] and not is_plain(mine) and cages:
            front = max(cages, key=lambda place: (len(cages[place]), len(sides[place]["slots"])))
            shift = shift_of(cages[front])
            if not (serials(mine) and serials(sides[front])) and len(cages) == fronts[mine["host"]] == 1 and same_numbers(mine, sides[front]):
                shift = 0  # Without serial numbers, the numbers of the bays have to do. With several boxes on one side that would be a guess.
            if shift is not None:
                for place in cages.keys() - {front}:
                    sides[place], mine = moved(sides[place], mine)
                sides[front] = joined(sides[front], mine, shift)
                continue
        if mine["inside"]:
            for place, side in enumerate(sides):
                sides[place], mine = moved(side, mine)
        if not mine["inside"] or any(map(has_disk, mine["slots"])):
            found.append(mine)
    return found + [side for sides in boards.values() for side in sides]


def finished(box: Box) -> Box:
    """A box the way the page gets it, without what only this file has to know."""
    bays = []
    for bay in filled(box)["slots"]:
        why = f"{bay['why']}, before that: {bay['_before']}" if bay.get("_before") else bay["why"]
        bays.append(if_nearly_worn({**{name: value for name, value in bay.items() if not name.startswith("_")}, "why": why}))
        if is_plain(box):  # Nobody may look for "bay 3" when that is no number of a bay.
            bays[-1]["called"] = bay["device"] or bay["serial"] or f"{bay['slot']}"
    about = {name: value for name, value in box.items() if not name.startswith("_")}
    if sum(map(sum, box["shape"]["groups"])) < len(bays):
        about.update(shape_of(box["vendor"], box["model"], len(bays), box["units"] if box["units_from"] == "model" else None, box["_small"]))
    return {**about, "slots": bays}


def together(boxes: Iterable[Box], memory: dict[str, Any], zone: tzinfo | None = None) -> list[Box]:
    """All boxes, each of them once. "memory" goes into a JSON file as it is and comes back with the next call, also after the program was started anew."""
    found = remembered([{**box, "slots": [dict(bay) for bay in box["slots"]]} for box in boxes], memory, zone)
    found += not_yet_heard(found, memory, zone)
    for box in found:
        for bay in box["slots"]:
            bay.update(_from=box["source"], _looked=bay.get("_looked", box["looked"]))
    found = [finished(box) for box in one_front(one_shelf(in_their_shelves(found), memory)) if box["slots"]]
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


def time_left(until: float) -> float:
    left = until - time.monotonic()
    if left <= 0:
        raise TimeoutError("too slow")
    return left


class Line(ssl.SSLSocket):
    """A connection that also counts the time of the whole question. The usual timeout begins anew with every piece, so whoever sends one letter after the other would never come to an end."""

    step, until = 0.0, 0.0

    def hurry(self, step: float, until: float) -> None:
        self.step, self.until = step, until
        self.settimeout(min(step, time_left(until)))

    def recv_into(self, *into: Any, **more: Any) -> int:
        self.hurry(self.step, self.until)
        return super().recv_into(*into, **more)


class Web:
    """Asks over HTTPS. A thread keeps its connection as long as it talks to the same address, because a BMC needs long to open one."""

    def __init__(self, timeout: float) -> None:
        self.timeout = timeout
        self.context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        self.context.sslsocket_class = Line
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
        until = time.monotonic() + 3 * self.timeout
        try:
            for _ in range(4):
                status, answered, text = self._ask(url, dict(headers), body, way or ("GET" if body is None else "POST"), until)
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

    def _ask(self, url: str, headers: dict[str, str], body: str | None, way: str, until: float) -> tuple[int, dict[str, str], str]:
        host, path = self._host(url), urlsplit(url)._replace(scheme="", netloc="", fragment="").geturl() or "/"
        while True:
            old = getattr(self.kept, "line", None)
            if old and old[0] != host:
                self.close()
                old = None
            if not old:
                self.kept.line = host, http.client.HTTPSConnection(*host, timeout=self.timeout, context=self.context)
            line = self.kept.line[1]
            try:
                if not line.sock:
                    line.timeout = min(self.timeout, time_left(until))
                    line.connect()
                line.sock.hurry(self.timeout, until)
                line.request(way, path, None if body is None else body.encode(), headers)
                answer = line.getresponse()
                break
            except (ConnectionError, ssl.SSLError):
                self.close()
                if not old:
                    raise
                # The other side had hung up in the meantime. Once more with a new connection.
        answered = {name.lower(): value for name, value in answer.getheaders()}
        data = b"".join(self._pieces(answer))
        if answered.get("content-encoding") == "gzip":  # Nobody asked for that, but some do it.
            data = zlib.decompressobj(31).decompress(data, LARGEST)
        return answer.status, answered, data.decode("utf-8", errors="replace")

    @staticmethod
    def _pieces(answer: http.client.HTTPResponse) -> Iterator[bytes]:
        size = 0
        while piece := answer.read1(65536):
            size += len(piece)
            if size > LARGEST:
                raise OSError("too much")
            yield piece


def web(timeout: float) -> Web:
    """The real way to ask. "timeout" is in seconds and counts for every step of a question. The whole question may take three times as long."""
    return Web(timeout)
