#!/usr/bin/env python3
"""Which disk sits in which bay of this server and of the shelves behind it, and how each of them is.

D-aquila copies this script to servers with disks. A timer starts it once a minute as root. It writes a small file that
node_exporter passes on, so nothing here listens on the network:

    disk-states.py --out /var/lib/d-aquila/metrics/disks.prom --memory /var/lib/d-aquila/disks.json
    disk-states.py --show     a table for people, nothing is written

Who knows what:

- An enclosure (SES) knows its bays, the disk in each of them, and what it feels itself.
- ZFS, Linux RAID (md) and the tool of a RAID controller are the first to know that a disk is broken.
- Linux knows every disk and whether it answers. smartctl and nvme know whether a disk worries about itself.

A disk that died is often gone from all of these lists. That is why the script remembers which disk was in which bay.

It only reads. It never writes to a disk, an enclosure or a light, and it leaves nothing behind but its two files.
It has to run with Python 3.6 and needs nothing else.
"""

import argparse
import collections
import fcntl
import json
import os
import re
import select
import shutil
import signal
import subprocess
import sys
import threading
import time
import traceback


# The worst comes first. Where several speak about one bay, the worst word counts.
# "doubt" is written as unknown too, but it counts more than an "ok" of somebody else: whoever should know about this
# disk says nothing, or something that nobody understands.
WORST_FIRST = ("failed", "rebuild", "warn", "spare", "doubt", "ok", "unknown", "empty")

# Seconds that a question may take, and the seconds until everything is written, whoever is still busy then.
ENCLOSURE, ZPOOL, RAID, HEALTH, HEAT = 20, 20, 45, 15, 5
WHOLE_RUN = 50
# RAID tools and the disks themselves are asked less often. In between, their last answer counts.
RAID_PAUSE, HEALTH_PAUSE = 300, 1800
# In one run, no further disk is asked about its health after so many seconds.
HEALTH_SPAN = 20
# Whoever does not answer is taken at his last word for so many seconds.
PATIENCE, RAID_PATIENCE = 300, 900
DAY, WEEK = 86400, 7 * 86400
# A server that has just started has not found all of its disks yet.
YOUNG = 180
# Where it remembers which disk was in which bay.
MEMORY = "/var/lib/d-aquila/disks.json"


# ---------------------------------------------------------------------------
# Small things
# ---------------------------------------------------------------------------


def clean(text: str) -> str:
    """One line without strange signs. Disks and enclosures fill up their names with spaces."""
    return " ".join("".join(sign if sign.isprintable() else " " for sign in text).split())


def natural(text: str) -> list:
    """Puts disk 2 before disk 10."""
    return [(0, int(part), "") if part.isdecimal() else (1, 0, part) for part in re.split(r"(\d+)", text)]


def integer(text: str):
    return int(text) if re.fullmatch(r"-?\d+", text) else None


def moment(seconds: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(seconds))


def worst(said: list) -> tuple:
    """One word for everything that was said about a bay, and the reasons for this word."""
    state = min((state for state, _ in said), key=WORST_FIRST.index)
    reasons = dict.fromkeys(why for other, why in said if other == state and why)
    return "unknown" if state == "doubt" else state, ", ".join(reasons)


def counted(number, what: str) -> str:
    return "{} {}{}".format(number, what, "" if str(number) == "1" else "s")


def key_of(serial: str, wwn: str, name: str = "") -> str:
    """What makes it this disk and no other: on every cable, after a restart, and for every tool."""
    return serial if len(serial.strip("0 ")) > 3 else wwn or name


def complain(text: str) -> None:
    print("disk-states: " + text, file=sys.stderr)


# ---------------------------------------------------------------------------
# The server: its files and its programs
# ---------------------------------------------------------------------------


# systemd looks in fewer places than somebody who logs in.
PATHS = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
# Where the packages of the makers put their tools.
PLACES = {
    "perccli64": "/opt/MegaRAID/perccli/perccli64", "storcli64": "/opt/MegaRAID/storcli/storcli64",
    "perccli2": "/opt/MegaRAID/perccli2/perccli2", "storcli2": "/opt/MegaRAID/storcli2/storcli2",
    "ssacli": "/opt/smartstorageadmin/ssacli/bin/ssacli",
}


def begun(process: int) -> str:
    """When a process began, as the kernel counts it, or "" when it is over. Numbers of processes are used again."""
    try:
        with open("/proc/{}/stat".format(process), encoding="utf-8", errors="replace") as file:
            about = file.read().rsplit(")", 1)[1].split()
    except (OSError, IndexError):
        return ""
    return "" if about[0] in "ZX" else about[19]


class Server:
    """The server whose disks are read.

    For a test, its files lie below the folder `root`, and the folder `answers` holds what its programs print: a file with
    the name "zpool status -P" is the answer to this command. In such a name "_" stands for every "/". A program is
    installed when it has at least one answer. A pipe that nobody writes to is a command that never ends.
    """

    def __init__(self, root: str = "", answers: str = "", hanging: dict = None):
        self.root = os.path.realpath(root).rstrip("/") if root else ""
        self.answers = os.path.abspath(answers) if answers else ""
        # Programs that could not even be killed, because the kernel waits for a sick disk: what they do -> their process.
        self.hanging = {what: one for what, one in (hanging or {}).items() if one[1] and begun(one[0]) == one[1]}
        self.running, self.over = {}, False
        self.words, self.ways = {}, {}  # What was read already. A hundred disks have the same card.

    # Files. A place is written the way it is on the server.

    def raw(self, place: str) -> bytes:
        try:
            with open(self.root + place, "rb") as file:
                return file.read(1 << 20)
        except OSError:  # It is not there, or the driver answers with an error.
            return b""

    def read(self, place: str) -> str:
        return self.raw(place).decode("utf-8", "replace")

    def word(self, place: str) -> str:
        if place not in self.words:
            self.words[place] = clean(self.read(place))
        return self.words[place]

    def number(self, place: str):
        return integer(self.word(place))

    def names(self, place: str) -> list:
        try:
            return sorted(os.listdir(self.root + place), key=natural)
        except OSError:
            return []

    def there(self, place: str) -> bool:
        return os.path.exists(self.root + place)

    def real(self, place: str) -> str:
        """Where a link leads."""
        if place not in self.ways:
            path = os.path.realpath(self.root + place)
            self.ways[place] = path[len(self.root):] if path.startswith(self.root + "/") else path
        return self.ways[place]

    # Programs

    def program(self, name: str) -> str:
        """How to start a program, or "" where nobody installed it."""
        if self.answers:
            return name if any(file.split(" ")[0] == name for file in os.listdir(self.answers)) else ""
        if self.root:
            return ""
        return shutil.which(name, path=PATHS) or (PLACES[name] if os.access(PLACES.get(name, ""), os.X_OK) else "")

    def ask(self, command: list, seconds: float):
        """What a program prints. None when it did not come to an end in time, or failed without a word."""
        what = " ".join([os.path.basename(command[0])] + command[1:])
        if self.answers:
            command = ["cat", os.path.join(self.answers, what.replace("/", "_"))]
        text, code = self.run(what, command, seconds)
        return text if code == 0 or (code is not None and text) else None

    def values(self, what: str, places: list, seconds: float) -> dict:
        """Place -> its text, for files where a sick enclosure or disk has to answer.

        Whoever reads them may wait forever, and nothing can stop a program that waits for the kernel. So another program
        reads them one by one, and what it found until then counts.
        """
        if not places:
            return {}
        text, _ = self.run(what, ["grep", "-HZ", "--line-buffered", ""] + [self.root + place for place in places], seconds)
        found = {}
        for line in text.split("\n"):
            path, middle, value = line.partition("\0")
            if middle:
                found.setdefault(path[len(self.root):], clean(value))
        return found

    def run(self, what: str, command: list, seconds: float) -> tuple:
        """What a command prints, and its code at the end: None when it had to be stopped."""
        if what in self.hanging or self.over:
            return "", None
        try:
            # Some tools write a log into the folder where they are started. In /proc nobody can.
            child = subprocess.Popen(
                command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, cwd="/proc",
                env={"PATH": PATHS, "LC_ALL": "C"}, start_new_session=True,
            )
        except OSError:
            return "", None
        self.running[what] = child
        until, parts, code = time.monotonic() + seconds, [], None
        while time.monotonic() < until:
            ended = child.poll()
            if select.select([child.stdout], [], [], 0.2 if ended is None else 0)[0]:
                part = os.read(child.stdout.fileno(), 1 << 16)
                if part:
                    parts.append(part)
                    continue
                time.sleep(0.005)  # It said everything and is about to end.
            if ended is not None:
                code = ended
                break
        self.end(what)
        child.stdout.close()
        return b"".join(parts).decode("utf-8", "replace"), code

    def end(self, what: str) -> None:
        """Stop a program that is still busy, with everything that it started. One that cannot be stopped is remembered, so
        that they do not pile up."""
        child = self.running.pop(what, None)
        if child is None or child.poll() is not None:
            return
        since = begun(child.pid)
        try:
            os.killpg(child.pid, signal.SIGKILL)
        except OSError:
            pass
        for _ in range(100):
            if child.poll() is not None:
                return
            time.sleep(0.01)
        self.hanging[what] = [child.pid, since]

    def end_all(self) -> None:
        self.over = True  # Somebody who is late must not begin anything new.
        for what in list(self.running):
            self.end(what)


def at_once(jobs: dict, seconds: float) -> dict:
    """Let all jobs work at the same time, and see after so many seconds what they found. One in trouble does not harm the others."""
    found = {}

    def work(name, job):
        try:
            found[name] = job()
        except Exception:  # Tools of many makers and ages answer here. An odd answer must not hide the other ones.
            complain("no answer from {}:\n{}".format(name, traceback.format_exc()))

    threads = [threading.Thread(target=work, args=item, daemon=True) for item in jobs.items()]
    for thread in threads:
        thread.start()
    until = time.monotonic() + seconds
    for thread in threads:
        thread.join(max(0, until - time.monotonic()))
    return dict(found)


# ---------------------------------------------------------------------------
# The disks that Linux knows
# ---------------------------------------------------------------------------


# Volumes of RAID controllers and storage systems, disks of virtual machines, and what a board only pretends to have.
# Nobody can pull one of these out of a bay.
NO_DISK = re.compile(
    r"virtual|qemu|vmware|vbox|msft|xensrc|nutanix|persistentdisk|ephemeraldisk|amazon|nvme_card|volume|\bvd\b|\blun\b|raid|\bperc\b"
    r"|\bmr\d|\bmsa\b|\bme[45]\b|\bmd3\d|dellemc|\bpure\b|\bdgc\b|nimble|3pardata|netapp|open-v|lio-org|iscsi|\bboss\b|\bns204|\bsfa\d"
    r"|idrac|floppy",
    re.I,
)
# How Linux reaches a disk that several controllers share: such a disk is part of a storage system.
SHARED = ("alua", "rdac", "emc", "hp_sw")
# What Linux says about the way to a disk. Any other word is one that passes, such as "resetting" or "blocked".
WAYS = {"running": "ok", "live": "ok", "quiesce": "ok", "offline": "failed", "transport-offline": "failed", "dead": "failed"}


class Disk:
    """A disk. One with two cables has two names. One that only a RAID controller sees has none."""

    def __init__(self, names: list, serial: str, wwn: str, model: str, size: int, state: str = "", place: str = "", otherwise: str = ""):
        self.key = key_of(serial, wwn, names[0] if names else otherwise)
        self.names, self.devices, self.states = list(names), list(names[:1]), [state]
        self.serial, self.wwn, self.model, self.sizes = serial, wwn, model, {wwn: size}
        self.place = self.label = place  # Where it is connected, and how to say that to people.
        self.bay = None  # The enclosure and the number of the bay, where the card that it is connected to knows them.
        self.links = []  # Names that stay the same when Linux counts its disks anew.

    @property
    def size(self) -> int:
        return sum(self.sizes.values())  # Some have two halves, each with its own set of arms and its own name.

    def add(self, other) -> None:
        """The same disk at another cable."""
        if other.serial and not self.serial:
            self.key, self.serial, self.wwn, self.model = other.key, other.serial, other.wwn, other.model
        self.names += [name for name in other.names if name not in self.names]
        self.devices += other.devices
        self.states += other.states
        for wwn, size in other.sizes.items():
            self.sizes[wwn] = max(size, self.sizes.get(wwn, 0))
        self.bay = self.bay or other.bay

    def says(self) -> tuple:
        """How Linux gets along with it. One way that works is enough."""
        ways = [(WAYS.get(state, "warn" if state else "doubt"), "Linux says " + (state or "nothing")) for state in self.states]
        state, why = max(ways, key=lambda way: WORST_FIRST.index(way[0]))
        if state != "ok":
            return state, why
        return ("ok", "") if self.size else ("warn", "Linux cannot read its size")

    def working(self) -> str:
        """A name at which it answers."""
        return next((name for name, state in zip(self.devices, self.states) if WAYS.get(state) == "ok"), "")


def scsi_disks(server: Server) -> list:
    """Everything called sda, sdb and so on: SATA and SAS."""
    found = []
    for name in sorted(server.names("/sys/block"), key=lambda name: (len(name), name)):  # After sdz comes sdaa.
        about = "/sys/block/" + name + "/device/"
        way = server.real(about)
        if not re.fullmatch(r"sd[a-z]+", name) or not is_a_disk(server, name, about, way):
            continue
        page, wwid = server.raw(about + "vpd_pg80"), server.word(about + "wwid")
        serial = clean(page[4:4 + int.from_bytes(page[2:4], "big")].decode("ascii", "replace")) if page[1:2] == b"\x80" else ""
        disk = Disk(
            [name], serial or (wwid.split()[-1] if wwid.startswith("t10.ATA") else ""), wwid[4:] if wwid.startswith("naa.") else "",
            server.word(about + "model"), (server.number("/sys/block/" + name + "/size") or 0) * 512, server.word(about + "state"), place_of(server, way),
        )
        disk.bay = bay_of(server, way)
        found.append(disk)
    return found


def is_a_disk(server: Server, name: str, about: str, way: str) -> bool:
    """Not a volume, a stick or something that another machine lends to this one."""
    host, channel = re.search(r"/host(\d+)/", way + "/"), re.search(r"/\d+:(\d+):\d+:\d+$", way)
    host = host.group(1) if host else ""
    return not (
        NO_DISK.search(server.word(about + "vendor") + " " + server.word(about + "model"))
        or "/usb" in way or server.word("/sys/block/" + name + "/removable") == "1"
        or server.word(about + "raid_level") not in ("", "N/A") or server.word(about + "dh_state") in SHARED
        or any(server.there("/sys/class/" + kind + "/host" + host) for kind in ("fc_host", "iscsi_host"))
        # This driver has the disks themselves on the first two channels, and its volumes behind them.
        or (driver_of(server, host) == "megaraid_sas" and channel and int(channel.group(1)) > 1)
    )


def driver_of(server: Server, host: str) -> str:
    return server.word("/sys/class/scsi_host/host" + host + "/proc_name")


def card_of(way: str) -> str:
    """The card in the server that something is connected to, such as 0000:3b:00.0."""
    return (re.findall(r"/([0-9a-f]{4,}:[0-9a-f]{2}:[0-9a-f]{2}\.[0-7])(?=/)", way) or [""])[-1]


def place_of(server: Server, way: str) -> str:
    """Where a disk is connected. The next disk at the same cable gets the same words."""
    port, host = re.search(r"^(.*/ata(\d+))/", way), re.search(r"^(.*)/(host\d+)/", way)
    if port:
        where = "port " + (server.word("{}/ata_port/ata{}/port_no".format(*port.groups())) or port.group(2))
    else:
        where = os.path.basename(way).partition(":")[2]
        hosts = [name for name in server.names(host.group(1)) if name.startswith("host")] if host else []
        if len(hosts) > 1:  # Such a card looks like several, and each of them counts its disks from 0.
            where = "{}:{}".format(hosts.index(host.group(2)), where)
    return (card_of(way) + " " + where).strip()


def bay_of(server: Server, way: str):
    """What the SAS card knows about the bay of a disk: enclosure, number, and how the box calls itself."""
    port, box = re.search(r"/(end_device-[\d:]+)/", way), re.findall(r"/(expander-[\d:]+)/", way)
    if not port:
        return None
    about = "/sys/class/sas_device/" + port.group(1) + "/"
    shelf, slot = server.word(about + "enclosure_identifier"), server.number(about + "bay_identifier")
    if not shelf.strip("0x") or slot is None:
        return None
    vendor, model = (server.word("/sys/class/sas_expander/" + box[-1] + "/" + what) if box else "" for what in ("vendor_id", "product_id"))
    return shelf, slot, vendor, model


def nvme_disks(server: Server) -> list:
    slots = {server.word("/sys/bus/pci/slots/" + slot + "/address"): slot for slot in server.names("/sys/bus/pci/slots")}
    found = []
    for name in server.names("/sys/class/nvme"):
        about = "/sys/class/nvme/" + name + "/"
        model, address = server.word(about + "model"), server.word(about + "address")
        if server.word(about + "transport") not in ("pcie", "") or NO_DISK.search(model):
            continue
        # Below a controller, a disk that could have two of them is called nvme0c0n1. Everybody else calls it nvme0n1.
        spaces = [re.sub(r"c\d+n", "n", space) for space in server.names(about) if re.fullmatch(r"nvme\d+(c\d+)?n\d+", space)]
        disk = Disk(
            spaces or [name], server.word(about + "serial"), server.word("/sys/block/" + spaces[0] + "/wwid").partition(".")[2] if spaces else "", model,
            sum(server.number("/sys/block/" + space + "/size") or 0 for space in spaces) * 512, server.word(about + "state"), address or name,
        )
        disk.devices = [name]
        slot = slots.get(address.rpartition(".")[0]) if address else None
        disk.label = "PCI slot " + slot if slot else disk.place
        found.append(disk)
    return found


def disks_of(server: Server) -> dict:
    """All disks by their key. One that Linux finds at two cables is still one disk."""
    found = {}
    for disk in scsi_disks(server) + nvme_disks(server):
        if disk.key in found:
            found[disk.key].add(disk)
        else:
            found[disk.key] = disk
    called = names_of(found)
    for folder in ("/dev/disk/by-vdev/", "/dev/mapper/"):  # The names of vdev_id.conf and those of multipath.
        for name in server.names(folder):
            about = "/sys/class/block/" + os.path.basename(server.real(folder + name))
            if not server.there(about + "/partition") and server.word(about + "/dm/uuid")[:6] in ("", "mpath-"):
                disk = disk_at(server, folder + name, called)
                if disk:
                    disk.links.append(folder + name)
    return found


def names_of(disks: dict) -> dict:
    """What Linux calls a disk -> the disk."""
    return {name: disk for disk in disks.values() for name in disk.names + disk.devices}


def below(server: Server, name: str, depth: int = 0) -> set:
    """The disks that a partition, a volume or a disk with two cables rests on."""
    about = server.real("/sys/class/block/" + name)
    if server.there(about + "/partition"):
        return below(server, os.path.basename(os.path.dirname(about)), depth + 1)
    under = server.names(about + "/slaves") if depth < 9 else []
    return set().union(*[below(server, other, depth + 1) for other in under]) if under else {name}


def disk_at(server: Server, path: str, called: dict):
    """The disk that a path leads to, such as /dev/disk/by-vdev/A5-part1. None where it leads to several, or to no disk at all."""
    if not path.startswith("/dev/") or not server.there(path):
        return None
    found = {called.get(name) for name in below(server, os.path.basename(server.real(path)))}
    return found.pop() if len(found) == 1 else None


def heats(server: Server) -> dict:
    """What Linux calls a disk -> its degrees, where Linux reads them itself."""
    sensors = {}
    for chip in server.names("/sys/class/hwmon"):
        about = "/sys/class/hwmon/" + chip
        if server.word(about + "/name") in ("nvme", "drivetemp"):
            device = about + "/device"
            names = server.names(device + "/block") or server.names(device + "/nvme") or [os.path.basename(server.real(device))]
            sensors[about + "/temp1_input"] = names[0]
    found = server.values("temperatures", list(sensors), HEAT)
    return {sensors[place]: int(value) / 1000 for place, value in found.items() if integer(value) is not None}


# ---------------------------------------------------------------------------
# Bays, and the enclosures that know them
# ---------------------------------------------------------------------------


# The words of an enclosure (SES) for a bay in which it feels a disk. "not installed" is an empty one, and the other words
# ("unsupported", "unknown", "unavailable") say nothing.
FEELS = {"OK": "ok", "non-critical": "warn", "critical": "failed", "unrecoverable": "failed"}
# Names of the bays in a server, and names of boxes of their own.
BACKPLANE = re.compile(r"^DP\b|\bBP\d|SGPIO|VirtualSES|Smart Adapter|back ?plane", re.I)
SHELF = re.compile(
    r"JBOD|\bMD1\d|\bME[45]\d|\bD[1-9]\d{3}|\bD[ES]\d{3}|\b[2-5]U\d\d|Exos|UData|\bH4\d{3}|[NV]DS-\d|\bX20\d\d|\bR0904|\b4024J", re.I)
# Linux drivers of RAID controllers. They show the enclosures, but not the disks that belong to a RAID.
RAID_DRIVERS = ("megaraid_sas", "mpi3mr", "hpsa", "smartpqi", "aacraid")
NO_TOOL = "only the tool of the RAID controller can see this disk, and it did not answer or is not installed"


class Bay:
    """A place for a disk. `there` tells whether something is in it: True, False, or None when nobody knows."""

    def __init__(self, name: str = "", there=None):
        self.name, self.there, self.disk = name, there, None
        self.said = []  # (state, why) of everybody who knows something.
        self.pools, self.groups = [], []  # What the disk belongs to, such as "zfs tank", and how to say that: "tank / raidz2-0".
        self.broke = None  # The pool that calls the disk broken, and why.
        self.percent = self.heat = None
        self.was = None  # What is remembered of a disk that is gone.

    def state(self) -> tuple:
        return worst(self.said) if self.said else ("empty", "")


class Box:
    """A shelf, or bays of the server itself. A `whole` one lists every bay, so that a missing one is empty."""

    def __init__(self, name: str, vendor: str = "", model: str = "", inside: bool = False, whole: bool = False):
        self.names = {name}  # Each module of a shelf may call it by another number.
        self.vendor, self.model, self.inside, self.whole = vendor, model, inside, whole
        self.bays = {}
        self.driver, self.card, self.number = "", "", None  # How a RAID controller finds its enclosure again.
        self.room, self.lost = 0, False  # How many bays it had before it was gone, and whether it is gone.

    @property
    def id(self) -> str:
        return min(self.names, key=lambda name: (len(name), name))

    def disks(self) -> list:
        return [bay.disk for bay in self.bays.values() if bay.disk]


def enclosures(server: Server) -> list:
    """Every enclosure that Linux lists, with its bays. A shelf with two cables is here twice. None of them is asked anything yet."""
    found = []
    for address in server.names("/sys/class/enclosure"):
        about, bays = "/sys/class/enclosure/" + address + "/", []
        for name in server.names(about):
            kind = server.word(about + name + "/type") if server.there(about + name + "/status") else ""
            if kind in ("device", "array device"):
                digits, slot = re.search(r"\d+", name), server.number(about + name + "/slot")
                slot = int(digits.group()) if slot is None and digits else slot
                bays.append({"place": about + name, "name": clean(name), "kind": kind, "slot": slot, "disks": server.names(about + name + "/device/block")})
        if len({(bay["kind"], bay["slot"]) for bay in bays if bay["slot"] is not None}) < len(bays):
            for place, bay in enumerate(bays):  # It has no numbers, or uses one twice.
                bay["slot"] = place
        number, (host, channel, target) = server.word(about + "id"), (address.split(":") + ["", "", ""])[:3]
        if bays:
            found.append({
                "address": address, "id": number if number.strip("0x") else server.word(about + "device/wwid") or address, "bays": bays,
                "vendor": server.word(about + "device/vendor"), "model": server.word(about + "device/model"),
                "driver": driver_of(server, host), "card": card_of(server.real(about + "device") + "/"),
                "number": (integer(channel) or 0) * 128 + (integer(target) or 0),
            })
    return found


def feel(server: Server, way: dict) -> list:
    """Ask an enclosure how its bays are: [status, fault] of each. It has to think about every single one of these files."""
    places = [bay["place"] + what for bay in way["bays"] for what in ("/status", "/fault")]
    found = server.values("enclosure " + way["address"], places, ENCLOSURE)
    return [[found.get(bay["place"] + "/status"), found.get(bay["place"] + "/fault")] for bay in way["bays"]]


def felt(status: str, fault: str, seen: bool) -> tuple:
    """Whether something is in a bay, and what the enclosure thinks of it. `seen`: Linux knows the disk in it."""
    if status == "not installed":
        return seen, []
    said = [(FEELS[status], "" if status == "OK" else "the enclosure says " + status) if status in FEELS else ("unknown", "the enclosure says " + (status or "nothing"))]
    light = integer(fault or "") or 0
    if light & 4:
        said.append(("failed", "the enclosure found a fault"))
    elif light & 2:  # Somebody switched it on, or the program that looks after ZFS did.
        said.append(("warn", "its fault light is on"))
    return True if seen or status in FEELS else None, said


def shelves(ways: list, called: dict) -> list:
    """The boxes behind the enclosures. The two modules of a shelf show the same bays, each with its own cable to every disk.
    `called`: what Linux calls a disk -> the disk. Two of them may turn out to be one."""
    boxes = []
    for way in sorted(ways, key=lambda way: (way["id"], natural(way["address"]))):
        disks = {bay["slot"]: called[name] for bay in way["bays"] for name in bay["disks"] if name in called}
        box = next((box for box in boxes if is_the_same(box, way["id"], disks)), None)
        if box is None:
            name = way["id"] + ("@" + way["address"] if any(way["id"] in box.names for box in boxes) else "")
            box = Box(name, way["vendor"], way["model"], is_inside(way["vendor"] + " " + way["model"], len(way["bays"])), True)
            box.driver, box.card, box.number = way["driver"], way["card"], way["number"]
            boxes.append(box)
        elif not BACKPLANE.search(box.vendor + " " + box.model):
            box.inside = False  # Two cables lead to a shelf, whatever it is called.
        if not any(way["id"] in other.names for other in boxes):
            box.names.add(way["id"])
        for one, (status, fault) in zip(way["bays"], way["felt"]):
            bay, disk = box.bays.setdefault(one["slot"], Bay(one["name"])), disks.get(one["slot"])
            there, said = felt(status, fault, bool(disk))
            # Two modules may know differently much. One that feels a disk is right, and then one that feels none.
            bay.there = True if True in (there, bay.there) else False if False in (there, bay.there) else None
            bay.said += said
            if disk and bay.disk and disk is not bay.disk:  # A disk that dies may forget its number, and then it is another one at each cable.
                bay.disk.add(disk)
                called.update(dict.fromkeys(disk.names + disk.devices, bay.disk))
            bay.disk = bay.disk or disk
    return boxes


def is_the_same(box: Box, name: str, disks: dict) -> bool:
    """Is this the box again, seen from its other module? Cheap ones give the same number to all, and good ones another one to each module."""
    both = [box.bays[slot].disk is disk for slot, disk in disks.items() if slot in box.bays and box.bays[slot].disk]
    if name in box.names and not (disks and box.disks()):
        return True
    return both.count(True) > both.count(False)


def is_inside(name: str, room: int) -> bool:
    """Are these the bays of the server itself? Nobody says so, but their names do, and a big box is a box of its own."""
    return bool(BACKPLANE.search(name)) or (room <= 26 and not SHELF.search(name))


def by_the_card(boxes: list, disks: dict) -> None:
    """Where no enclosure tells which disk sits where, the card that the disks are connected to often knows it."""
    placed = {disk.key for box in boxes for disk in box.disks()}
    room = collections.Counter()
    for disk in disks.values():
        if disk.bay:
            room[disk.bay[0]] = max(room[disk.bay[0]], disk.bay[1])
    for disk in disks.values():
        if disk.bay is None or disk.key in placed:
            continue
        shelf, slot, vendor, model = disk.bay
        box = next((box for box in boxes if shelf in box.names), None)
        if box is None:
            box = Box(shelf, vendor, model, is_inside(vendor + " " + model, room[shelf]))
            boxes.append(box)
        # Both have to count in the same way.
        if box.whole and any(bay.disk.bay[1] != number for number, bay in box.bays.items() if bay.disk and bay.disk.bay):
            continue
        bay = box.bays.get(slot) if box.whole else box.bays.setdefault(slot, Bay("bay {}".format(slot)))
        if bay and not bay.disk:
            bay.disk, bay.there = disk, True


def the_rest(boxes: list, disks: dict, places: dict) -> None:
    """Disks that nobody gave a bay. They get numbers, and `places` remembers these: a disk that is gone must not move the others."""
    placed = {disk.key for box in boxes for disk in box.disks()}
    left = sorted((disk for disk in disks.values() if disk.key not in placed), key=lambda disk: natural(disk.place))
    if not left:
        return
    box = Box("inside", inside=True)
    for disk in left:
        if disk.place not in places:
            places[disk.place] = next(number for number in range(len(places) + 1) if number not in places.values())
        slot = places[disk.place]
        while slot in box.bays:  # One bay is never written twice: nobody could read the file then.
            slot += 1
        box.bays[slot] = Bay(disk.label, True)
        box.bays[slot].disk = disk
    boxes.append(box)


def name_the_server(server: Server, boxes: list) -> None:
    """Bays of the server get its name: how they are arranged depends on the server, and people know it better than a backplane."""
    vendor, model = (server.word("/sys/class/dmi/id/" + what) for what in ("sys_vendor", "product_name"))
    for box in boxes:
        if box.inside and model:
            box.vendor, box.model = vendor, model


def look_into(boxes: list, tools: list) -> None:
    """Add what Linux says about every disk, and what it means when an enclosure and Linux do not agree. `tools`: drivers of the
    RAID controllers whose tool gave an answer."""
    for box in boxes:
        why = NO_TOOL if box.driver in RAID_DRIVERS and box.driver not in tools else "this server does not see the disk"
        for bay in box.bays.values():
            if bay.disk:
                if bay.disk.names:
                    bay.said.append(bay.disk.says())
            elif bay.there:
                # Its other cable may lead to another server only, or it is dead. Nobody can tell from here.
                bay.said = [(state, words) for state, words in bay.said if state != "ok"] + [("unknown", why)]
            elif bay.there is False:
                bay.said = []


# ---------------------------------------------------------------------------
# Who uses the disks: ZFS, Linux RAID and file systems
# ---------------------------------------------------------------------------


# The words of "zpool status", and the other ones that its JSON uses for the same.
ZFS = {
    "ONLINE": "ok", "HEALTHY": "ok", "INUSE": "ok", "AVAIL": "spare", "DEGRADED": "warn", "OFFLINE": "warn", "CLOSED": "warn",
    "FAULTED": "failed", "UNAVAIL": "failed", "CANT_OPEN": "failed", "REMOVED": "failed",
}
# With these words, ZFS has the disk open. So the path that it names leads to this very disk.
OPEN = ("ONLINE", "HEALTHY", "INUSE", "AVAIL", "DEGRADED")
# With these, it did not find the disk. What the path leads to may be another one.
LOST = ("UNAVAIL", "CANT_OPEN", "REMOVED")
# What JSON calls the reasons, in the words that people know from "zpool status".
REASONS = {
    "ERR_EXCEEDED": "too many errors", "OPEN_FAILED": "cannot open", "IO_FAILURE": "experienced I/O failures", "CORRUPT_DATA": "corrupted data",
    "BAD_LABEL": "invalid label", "BAD_GUID_SUM": "missing device", "NO_REPLICAS": "insufficient replicas", "EXTERNAL": "external device fault",
    "SPARED": "", "ACTIVE": "", "NONE": "",
}
# A broken disk and the one that takes its place, and the spares of dRAID, which are only space on all of its disks.
PAIR, SPREAD = re.compile(r"(replacing|spare)-\d"), re.compile(r"draid\d+-\d+-\d+")
PLAIN = {"OFFLINE": "taken offline", "CLOSED": "taken offline", "UNAVAIL": "unavailable", "CANT_OPEN": "unavailable"}
SCAN = re.compile(r"resilver(?: \(([^)]*)\))? in progress since [^%]*?([\d.]+)% done")
ROW = re.compile(r"\t( *)(\S.*?) {2,}([A-Z][A-Z_]+)(?: +([\d.]+[KMGTPEZ]?|-) +([\d.]+[KMGTPEZ]?|-) +([\d.]+[KMGTPEZ]?|-))?(?: +(\S.*))?")


def member(pool: str, group: str, path: str, state: str, why: str = "", percent=None, works: bool = True, lost: bool = False, guid: str = "") -> dict:
    """A disk as its pool sees it. `works`: the pool has it open right now. `lost`: it did not even find it. `guid`: its number in the pool."""
    return {"pool": pool, "group": group, "path": path, "state": state, "why": why, "percent": percent, "works": works, "lost": lost, "guid": guid}


def amount(value) -> float:
    """12, "12" and "1.2K" as a number."""
    found = re.fullmatch(r"([\d.]+)([KMGTPEZ]?)", str(value))
    return float(found.group(1)) * 1024 ** " KMGTPEZ".index(found.group(2) or " ") if found else 0.0


def share(part, whole):
    """How much of it is done, in percent."""
    return min(100.0, round(100 * amount(part) / amount(whole), 1)) if amount(whole) > 0 else None


def of_zfs(word: str, reason: str, errors: list, filling: bool, waits: bool) -> tuple:
    """What a word of ZFS means. `errors`: how many it counted, and of which kind."""
    counts = [counted(count, kind) for count, kind in errors if amount(count)]
    state = ZFS.get(word, "doubt")
    if state in ("ok", "spare"):
        if filling or waits:
            return "rebuild", "" if filling else "waits to be filled"
        return ("warn", ", ".join(counts)) if counts else (state, "")
    return state, ", ".join([reason or PLAIN.get(word) or ("ZFS says " + word if state == "doubt" else word.lower())] + counts)


def zfs(server: Server):
    """The pools of this server. None where nobody uses ZFS, and False when it does not answer."""
    # Without its module there are no pools, and asking for them would load it.
    program = server.program("zpool") if server.there("/sys/module/zfs") else ""
    if not program:
        return None
    version = [int(part) for part in re.findall(r"\d+", server.word("/sys/module/zfs/version"))[:2]]
    if version >= [2, 3]:
        found = of_json(server.ask([program, "status", "-j", "--json-int"], ZPOOL))
        if found is not None:
            return found
    text = server.ask([program, "status", "-P"], ZPOOL)
    return False if text is None else of_text(text)


def is_filled(marked: bool, above: list, spread: set) -> bool:
    """Is this disk being filled with data? ZFS marks those that get some. Where the space of a spare is spread over all disks, each of
    them gets a little, and only one that takes the place of another disk is filled. `above`: the names from the top of the pool down
    to it. `spread`: the groups with such a spare at work."""
    return marked and (not above or above[0] not in spread or bool(PAIR.match(above[-1])))


def of_json(text: str):
    """From "zpool status -j". None when it does not tell enough, and then the text has to do.

    It looks every name up once more, and where it does not find one again, only the name is left. So it is asked without -P and -L,
    which change the names. And while a mirror or a dRAID is being rebuilt on its own, it does not say which of its disks gets the data."""
    try:
        pools = list(json.loads(text or "")["pools"].values())
    except (ValueError, KeyError, TypeError, AttributeError):
        return None
    members = []
    for pool in pools:
        parts = [("", vdev.get("vdevs") or {}) for vdev in (pool.get("vdevs") or {}).values()]
        parts += [(kind, pool.get("l2cache" if kind == "cache" else kind) or {}) for kind in ("special", "dedup", "logs", "cache", "spares")]
        found = [(kind, leaf) for kind, vdevs in parts for leaf in leaves(vdevs, [])]
        alone = pool.get("rebuild_stats") or (pool.get("scan_stats") or {}).get("rebuild_stats") or {}
        if any("state" not in vdev for _, (_, _, vdev) in found) or any(one.get("state") == "ACTIVE" for one in alone.values()):
            return None
        spread = {above[0] for _, (above, title, _) in found if above and SPREAD.fullmatch(title)}
        members += [of_leaf(pool, kind, above, vdev, spread) for kind, (above, _, vdev) in found if path_of(vdev)]
    return {"pools": {"zfs " + pool["name"]: None for pool in pools}, "members": members}


def leaves(vdevs: dict, above: list):
    """Everything at the ends of this tree: the names above it, its own name, and what is said about it."""
    for title, vdev in vdevs.items():
        if vdev.get("vdevs"):
            yield from leaves(vdev["vdevs"], above + [title])
        else:
            yield above, title, vdev


def path_of(vdev: dict) -> str:
    """Where a disk is, or was. Files, gaps in the numbering and spares that are only space on other disks have no such place."""
    path = str(vdev.get("was") or vdev.get("path") or "")
    return re.sub("/old$", "", path) if path.startswith("/dev/") else ""


def of_leaf(pool: dict, kind: str, above: list, vdev: dict, spread: set) -> dict:
    """One disk out of the JSON."""
    scan, percent, filling = pool.get("scan_stats") or {}, None, False
    if scan.get("function") == "RESILVER" and scan.get("state") == "SCANNING":
        percent = share(scan.get("issued"), amount(scan.get("to_examine")) - amount(scan.get("skipped")))
        filling = is_filled(amount(vdev.get("scan_processed")) > 0, above, spread)
    errors = [(vdev.get(key, 0), what) for key, what in (
        ("read_errors", "read error"), ("write_errors", "write error"), ("checksum_errors", "checksum error"), ("slow_ios", "slow I/O"))]
    reason, word = str(vdev.get("aux") or ""), vdev["state"]
    state, why = of_zfs(word, REASONS.get(reason, reason.lower().replace("_", " ")), errors, filling, amount(vdev.get("resilver_deferred")) > 0)
    return member(
        "zfs " + pool["name"], " / ".join([pool["name"]] + ([kind] if kind else above[:1])), path_of(vdev), state, why,
        percent if state == "rebuild" and filling else None, word in OPEN and not vdev.get("was"), word in LOST, str(vdev.get("guid") or ""))


def of_text(text: str) -> dict:
    """From "zpool status -P"."""
    pools, members = {}, []
    for part in re.split(r"^ *pool: ", text, flags=re.M)[1:]:
        pool = part.split("\n", 1)[0].strip()
        pools["zfs " + pool] = None
        before, _, table = part.partition("config:")
        percents = {top: float(percent) for top, percent in SCAN.findall(before)}
        rows, kind = [], ""
        for line in table.split("\nerrors:")[0].split("\n"):
            title, row = re.fullmatch(r"\t(\w+)", line.rstrip()), ROW.fullmatch(line.rstrip())
            if title:
                kind = title.group(1)
            elif row and row.group(2) != "NAME":
                rows.append((len(row.group(1)), kind, row))
        found, names = [], {}
        for (depth, kind, row), (after, *_) in zip(rows, rows[1:] + [(0,)]):
            names = {deep: title for deep, title in names.items() if deep < depth}
            if after > depth:
                names[depth] = row.group(2)
            else:
                found.append((kind, [title for deep, title in names.items() if deep], row))
        spread = {above[0] for _, above, row in found if above and SPREAD.fullmatch(row.group(2))}
        for kind, above, row in found:
            word, notes = row.group(3), re.split(r" {2,}", row.group(7) or "")
            was = next((note[4:] for note in notes if note.startswith("was ")), "")
            path = path_of({"path": was or row.group(2)})
            if not path:
                continue
            errors = list(zip(row.group(4, 5, 6), ("read error", "write error", "checksum error")))
            reason = next((note for note in notes if note and not note.startswith(("(", "was ", "block size", "in use by", "currently in use"))), "")
            filling = is_filled("(resilvering)" in notes, above, spread)
            state, why = of_zfs(word, reason, errors, filling, "(awaiting resilver)" in notes)
            members.append(member(
                "zfs " + pool, " / ".join([pool] + ([kind] if kind else above[:1])), path, state, why,
                percents.get(above[0] if above else "", percents.get("")) if state == "rebuild" and filling else None,
                word in OPEN and not was, word in LOST, row.group(2) if was else ""))
    return {"pools": pools, "members": members}


def md(server: Server) -> dict:
    """Linux RAID. Every array says whether it misses a disk, but not which one."""
    pools, members = {}, []
    for name in server.names("/sys/block"):
        about = "/sys/block/" + name + "/md/"
        level, outside, state = (server.word(about + what) for what in ("level", "metadata_version", "array_state"))
        # The disks of a RAID made by the board stand twice: in the array, and as "spares" in the container around it.
        if not level or level == "container" or re.match("external:[^/]", outside) or state in ("clear", "inactive"):
            continue
        pools["md " + name] = not server.number(about + "degraded") and state != "broken"
        done = re.fullmatch(r"(\d+) / (\d+)", server.word(about + "sync_completed"))
        percent = share(*done.groups()) if done and server.word(about + "sync_action") == "recover" else None
        for entry in server.names(about):
            if not entry.startswith("dev-"):
                continue
            words, why = server.word(about + entry + "/state").split(","), ""
            if "faulty" in words:
                state, why = "failed", "faulty"
            elif "in_sync" in words or "journal" in words:
                signs = (("write_error", "write errors"), ("want_replacement", "wants to be replaced"), ("blocked", "blocked"))
                why = ", ".join(text for word, text in signs if word in words)
                state = "warn" if why else "ok"
            elif "spare" in words:
                state = "spare" if server.word(about + entry + "/slot") == "none" else "rebuild"
            else:
                state, why = "doubt", "md says " + (",".join(words) or "nothing")
            members.append(member("md " + name, name + " / " + level, "/dev/" + entry[4:], state, why, percent if state == "rebuild" else None, state != "failed"))
    return {"pools": pools, "members": members}


def mounts(server: Server) -> dict:
    """File systems. Linux keeps such a line also when the disk under it is gone."""
    found = {}
    for line in server.read("/proc/mounts").splitlines():
        device, folder = (line.split(" ") + [""])[:2]
        if device.startswith("/dev/"):
            device, folder = (re.sub(r"\\([0-7]{3})", lambda code: chr(int(code.group(1), 8)), text) for text in (device, folder))
            # Containers show the same file system at many places. The shortest name is the one that people know.
            found[device] = min(found.get(device, folder), folder, key=lambda folder: (len(folder), folder))
    members = []
    for device, folder in sorted(found.items(), key=lambda item: (len(item[1]), item[1])):
        there = server.there(device)
        state, why = ("ok", "") if there else ("warn", folder + " lost it for a moment and has to be mounted again")
        members.append(member("mount " + folder, folder, device, state, why, works=there))
    return {"pools": {"mount " + folder: None for folder in found.values()}, "members": members}


# ---------------------------------------------------------------------------
# RAID controllers: they hide their disks from Linux, but their tools know everything
# ---------------------------------------------------------------------------


# The words of perccli and storcli, and of their successors for the newest controllers, perccli2 and storcli2.
RAID_WORDS = {
    "Onln": ("ok", ""), "JBOD": ("ok", ""), "UGood": ("ok", ""), "Conf": ("ok", ""), "UConf": ("ok", ""),
    "GHS": ("spare", ""), "DHS": ("spare", ""), "Rbld": ("rebuild", ""), "Cpybck": ("rebuild", ""),
    "UBad": ("failed", "unconfigured bad"), "Offln": ("failed", "offline"), "Failed": ("failed", "failed"),
    "Msng": ("failed", "missing"), "Unusbl": ("failed", "unusable"),
    "UGUnsp": ("warn", "unsupported"), "UConfUnsp": ("warn", "unsupported"),
}
RAID_ENDINGS = {"Shld": "shielded: the controller examines it", "Dgrd": "degraded", "Sntz": "is being erased"}
# The successors have a second word for the state of a disk.
RAID_STATUS = {
    "": ("ok", ""), "-": ("ok", ""), "good": ("ok", ""), "online": ("ok", ""), "optimal": ("ok", ""), "rebuild": ("rebuild", ""),
    "rebuilding": ("rebuild", ""), "copyback": ("rebuild", ""), "failed": ("failed", "failed"), "offline": ("failed", "offline"),
    "missing": ("failed", "missing"), "bad": ("failed", "bad"),
}
# The lines with which ssacli begins to speak about something new.
HPE = {
    "controller": re.compile(r"\S.* in Slot (\w+)"), "cage": re.compile(r"\s+\S.*Drive Cage at Port (\w+), Box (\w+)"),
    "array": re.compile(r"\s+Array:? (\w+)$"), "volume": re.compile(r"\s+Logical Drive:? (\w+)$"),
    "drive": re.compile(r"\s+physicaldrive (\w+):(\w+):(\d+)$"), "other": re.compile(r"\s+(Unassigned|HBA Drives|SEP|Expander|Enclosure)\b"),
}


def raid_box(name: str, drivers: list, bay: str = "", room: int = 0, model: str = "", number: int = None, card: str = "", first: int = 0, inside: bool = None) -> dict:
    """Bays that a RAID controller knows. `bay`: how it calls them, with {} for the number. `number` is what it calls the enclosure
    itself, and `first` the number of the first bay."""
    return {
        "name": name, "drivers": drivers, "bay": bay, "room": room, "vendor": "", "model": model, "number": number, "card": card, "first": first,
        "inside": inside, "drives": []}


def rows(node, *headings: str):
    """Every row of a table with these headings, however deep it is. Each version of the tools puts them somewhere else."""
    if isinstance(node, dict):
        if all(heading in node for heading in headings):
            yield node
            return
        node = list(node.values())
    if isinstance(node, list):
        for one in node:
            yield from rows(one, *headings)


def facts(node, number: str, found: dict) -> dict:
    """What "show all" says about single disks: "/c0/e252/s3" -> everything that is said about it. Its name stands in the title, or
    in a table beside the rest."""
    if isinstance(node, dict):
        for title, about in node.items():
            drive = re.match(r"Drive (/c\d+(?:/e\d+)?/s\d+)", title)
            if drive and isinstance(about, dict):
                flat(about, found.setdefault(drive.group(1), {}))
            else:
                facts(about, number, found)
    elif isinstance(node, list):
        for one in node:
            mine = list(rows(one, "EID:Slt"))
            if len(mine) == 1 and mine[0] is not one:
                flat(one, found.setdefault(drive_name(number, mine[0]), {}))
            else:
                facts(one, number, found)
    return found


def drive_name(number: str, row: dict) -> str:
    """The way in which these tools want a disk to be named."""
    eid, _, slot = (part.strip() for part in str(row["EID:Slt"]).partition(":"))
    return "/c{}{}/s{}".format(number, "/e" + eid if eid else "", slot)


def flat(node: dict, into: dict) -> None:
    for name, value in node.items():
        if isinstance(value, dict):
            flat(value, into)
        else:
            into.setdefault(name.strip(), clean(str(value)))


def told(about: dict, pattern: str) -> str:
    """The first value whose name looks like this. The names change a little from version to version."""
    return next((value for name, value in about.items() if re.fullmatch(pattern, name, re.I)), "")


def size_of(text: str, step: int = 1024) -> int:
    """Bytes of "14.552 TB [0x746c00000 Sectors]". Sectors are small or big ones, whichever comes closer to the text."""
    said, exact = re.match(r"([\d.]+) ?([KMGTP])i?B", text), re.search(r"\[0x([0-9a-f]+) Sectors\]", text, re.I)
    size = float(said.group(1)) * step ** " KMGTP".index(said.group(2)) if said else 0
    return min((int(exact.group(1), 16) * sector for sector in (512, 4096)), key=lambda exact: abs(exact - size)) if exact else int(size)


def raid_word(word: str, status: str) -> tuple:
    """What the two words of a RAID tool mean. One that nobody knows is passed on."""
    ending = next((why for ending, why in RAID_ENDINGS.items() if word.endswith(ending)), "")
    one = RAID_WORDS.get(word) or (("warn", ending) if ending else ("doubt", "the controller says " + word))
    other = RAID_STATUS.get(status.lower()) or ("doubt", "the controller says " + status)
    return min(one, other, key=lambda said: WORST_FIRST.index(said[0]))


def answers_of(text: str):
    """What perccli or storcli say about every controller. None when it cannot be read."""
    try:
        parts = json.loads(text or "")["Controllers"]
        found = {str(part["Command Status"].get("Controller")): part.get("Response Data") for part in parts}
    except (ValueError, KeyError, TypeError, AttributeError):
        return None
    return {number: answer if isinstance(answer, (dict, list)) else {} for number, answer in found.items() if number.isdecimal()}


def lsi(server: Server, program: str, until: float):
    """From perccli, storcli and their successors. The older ones leave a log behind unless they are told not to."""
    newer = program.endswith("2")

    def ask(where: str, *what: str):
        command = [program, where, "show"] + list(what) + ["J"] + ([] if newer else ["nolog"])
        return answers_of(server.ask(command, max(1, until - time.monotonic())))

    said = ask("/call", *([] if newer else ["all"]))
    if said is None:
        return False
    drives = [(drive_name(number, row), row) for number, answer in said.items() for row in rows(answer, "EID:Slt", "State")]
    about, percents = {}, {}
    for where, wanted in (("/call/eall/sall", True), ("/call/sall", False)):  # Some are connected without any enclosure.
        if any(("/e" in name) is wanted for name, _ in drives):
            answer = ask(where, "all")
            if answer is None:
                return False
            for number, part in answer.items():
                facts(part, number, about)
    words = " ".join("{} {}".format(row["State"], row.get("Status")) for _, row in drives).lower()
    for word, what in (("rbld|rebuild", "rebuild"), ("cpybck|copyback", "copyback")):
        if re.search(word, words):
            for row in rows(ask("/call/eall/sall", what), "Drive-ID", "Progress%"):
                if isinstance(row["Progress%"], (int, float)):
                    percents[row["Drive-ID"]] = row["Progress%"]
    found = {"boxes": [], "pools": {}}
    for number, answer in said.items():
        lsi_controller(number, answer, about, percents, ["mpi3mr"] if newer else ["megaraid_sas"], found)
    return found


def lsi_controller(number: str, answer: dict, about: dict, percents: dict, drivers: list, found: dict) -> None:
    name, kinds = "raid" + number, {}
    for row in rows(answer, "DG/VD", "TYPE", "State"):
        group = str(row["DG/VD"]).partition("/")[0]
        pool = "raid {} DG{}".format(name, group)
        kinds[group] = str(row["TYPE"])
        found["pools"][pool] = found["pools"].get(pool, True) and row["State"] == "Optl"
    for row in rows(answer, "DG", "Type", "State"):
        if row["State"] == "Msng":
            found["pools"]["raid {} DG{}".format(name, row["DG"])] = False
    card = re.fullmatch(r"(\w\w):(\w\w):(\w\w):0?([0-7])", next((str(row["PCI Address"]) for row in rows(answer, "PCI Address")), ""))
    card = "00{}:{}:{}.{}".format(*card.groups()).lower() if card else ""
    boxes = {str(row["EID"]): raid_box(
        "{}-{}".format(name, row["EID"]), drivers, "/c{}/e{}/s{{}}".format(number, row["EID"]), integer(str(row["Slots"])) or 0,
        clean(str(row.get("ProdID", ""))), integer(str(row["EID"])), card,
    ) for row in rows(answer, "EID", "Slots")}
    for row in rows(answer, "EID:Slt", "State"):
        eid, _, slot = (part.strip() for part in str(row["EID:Slt"]).partition(":"))
        box = boxes.setdefault(eid, raid_box(name + ("-" + eid if eid else ""), drivers, number=integer(eid), card=card))
        if not slot.isdecimal() or any(drive["slot"] == int(slot) for drive in box["drives"]):
            continue
        place, group = drive_name(number, row), str(row.get("DG", "-"))
        more = about.get(place, {})
        said = [raid_word(str(row["State"]), str(row.get("Status", "")))]
        if group == "F":
            said.append(("warn", "foreign: it belongs to another RAID"))
        if told(more, r"s\.?m\.?a\.?r\.?t\.? alert.*") == "Yes" or amount(told(more, "predictive failure count")):
            said.append(("warn", "predicted failure"))
        if amount(told(more, "media error count")):
            said.append(("warn", counted(told(more, "media error count"), "media error")))
        heat = re.match(r"\d+", told(more, r"(drive )?temperature ?(\(c\))?"))
        box["drives"].append({
            "slot": int(slot), "bay": place, "said": said, "percent": percents.get(place), "heat": int(heat.group()) if heat else None,
            "serial": told(more, "sn|serial number"), "wwn": told(more, "wwn"),
            "model": clean(str(row.get("Model") or "")) or told(more, "model( number)?"),
            "size": size_of(told(more, "raw size") or str(row.get("Size", ""))),
            "pool": "raid {} DG{}".format(name, group) if group.isdecimal() else "",
            "group": " / ".join(["DG" + group] + ([kinds[group]] if group in kinds else [])) if group.isdecimal() else "",
        })
    found["boxes"] += boxes.values()


def hpe(server: Server, program: str, until: float):
    """From ssacli, the tool for the Smart Array controllers of HPE."""
    text = server.ask([program, "ctrl", "all", "show", "config", "detail"], max(1, until - time.monotonic()))
    if text is None:
        return False
    boxes, pools, levels, blocks = {}, {}, {}, hpe_blocks(text)
    for block in blocks:
        pool = "raid raid{controller} {array}".format(**block)
        if block["kind"] == "cage":
            hpe_box(boxes, block, *block["name"])["room"] += integer(block.get("Drive Bays", "")) or 0
        elif block["kind"] == "other" and "Port" in block and "Box" in block:
            hpe_box(boxes, block, block["Port"], block["Box"]).update(vendor=block.get("Vendor ID", ""), model=clean(block.get("Model", "")))
        elif block["kind"] == "volume":
            pools[pool] = pools.get(pool, True) and block.get("Status") == "OK"
            levels[pool] = " / RAID " + block.get("Fault Tolerance", "?")
    for block in blocks:
        if block["kind"] != "drive":
            continue
        port, cage, slot = block["name"]
        box, pool = hpe_box(boxes, block, port, cage), "raid raid{controller} {array}".format(**block)
        if any(drive["slot"] == int(slot) for drive in box["drives"]):
            continue  # A spare for two arrays is listed twice.
        status = block.get("Status", "")
        percent = re.search(r"([\d.]+)%", status)
        box["drives"].append({
            "slot": int(slot), "bay": ":".join(block["name"]), "said": [hpe_word(status, block.get("Drive Type", ""))],
            "percent": float(percent.group(1)) if percent else None, "heat": integer(block.get("Current Temperature (C)", "")),
            "serial": block.get("Serial Number", ""), "wwn": block.get("WWID", ""),
            "model": clean(block.get("Model", "")), "size": size_of(block.get("Size", ""), 1000),
            "pool": pool if block["array"] else "", "group": "Array " + block["array"] + levels.get(pool, "") if block["array"] else "",
        })
    return {"boxes": list(boxes.values()), "pools": pools}


def hpe_word(status: str, kind: str) -> tuple:
    if status == "OK":
        return ("spare" if "Spare" in kind else "ok"), ""
    for word, state, why in (("Failed", "failed", "failed"), ("Predictive Failure", "warn", "predicted failure"), ("Rebuilding", "rebuild", "")):
        if status.startswith(word):
            return state, why
    return "doubt", "the controller says " + (status or "nothing")


def hpe_blocks(text: str) -> list:
    """What ssacli prints, cut into parts. Each has its lines, and the controller and the array to which it belongs."""
    found, controller, array = [], "", ""
    for line in text.splitlines():
        kind, begin = next(((kind, begin.match(line)) for kind, begin in HPE.items() if begin.match(line)), ("", None))
        if kind:
            controller = begin.group(1) if kind == "controller" else controller
            array = begin.group(1) if kind == "array" else "" if kind in ("controller", "cage", "other") else array
            found.append({"kind": kind, "name": begin.groups(), "controller": controller, "array": array})
        elif found and ": " in line:
            name, _, value = line.strip().partition(": ")
            found[-1].setdefault(name, value.strip())
    return found


def hpe_box(boxes: dict, block: dict, port: str, cage: str) -> dict:
    """The cage of a disk. Inside the server two ports share one: 1I has the bays 1 to 4 of box 1, and 2I the bays 5 to 8."""
    inside = port.endswith("I")
    name = "raid{}-{}".format(block["controller"], cage if inside else port + "-" + cage)
    return boxes.setdefault(name, raid_box(name, ["hpsa", "smartpqi"], first=1, inside=inside))


# Tools of RAID controllers, in the order in which they are tried. Those in one line show the same controllers.
TOOLS = {"raid": (("perccli64", "storcli64"), lsi), "raid of the newest kind": (("perccli2", "storcli2"), lsi), "raid of HPE": (("ssacli",), hpe)}


def raid(server: Server, names: tuple, reader):
    """What the tool of a RAID controller says. None where there is none, and False when it does not answer."""
    until, answer = time.monotonic() + RAID, None
    for name in names:
        program = server.program(name)
        if program:
            answer = reader(server, program, until)
            if answer is False or answer["boxes"]:
                break
    return answer


def join_raid(boxes: list, answer: dict, silent: str, disks: dict, known: dict) -> None:
    """Add what the tool of a RAID controller says to the bays. Many of its disks appear here for the first time."""
    places = {bay.disk.key: bay for box in boxes for bay in box.bays.values() if bay.disk}
    for one in answer["boxes"]:
        mine = {drive["slot"]: linux_disk(drive, disks) for drive in one["drives"]}
        box, shift = box_of_raid(one, mine, boxes)
        if box is None:
            if not mine and one["name"] not in known:
                continue  # Many controllers list places for enclosures that nobody has.
            box = new_box(one, boxes)
        for drive in one["drives"]:
            disk = mine[drive["slot"]]
            bay = places.get(disk.key) if disk else None
            bay = bay or box.bays.setdefault(drive["slot"] + shift, Bay(drive["bay"]))
            if bay.disk and bay.disk is not disk:
                continue
            bay.disk = disk or Disk([], drive["serial"], drive["wwn"], drive["model"], drive["size"], otherwise=drive["bay"])
            bay.there, bay.name = True, bay.name or drive["bay"]
            bay.said += [doubtful(state, why, "the tool of the RAID controller", silent) for state, why in drive["said"]]
            bay.pools += [drive["pool"]] if drive["pool"] else []
            bay.groups += [drive["group"]] if drive["group"] else []
            bay.percent, bay.heat = drive["percent"], drive["heat"]
    # An enclosure of this controller in which nobody saw a disk is one of these boxes once more.
    drivers = {driver for one in answer["boxes"] for driver in one["drivers"]}
    boxes[:] = [box for box in boxes if box.disks() or box.driver not in drivers]


def linux_disk(drive: dict, disks: dict):
    """The same disk as Linux sees it, if it does. A tool may print only the beginning of a long serial number."""
    for disk in disks.values():
        short, long = sorted((drive["serial"], disk.serial), key=len)
        if (len(short) >= 8 and long.startswith(short)) or (short and short == long) or (drive["wwn"] and drive["wwn"].lower() == disk.wwn.lower()):
            return disk
    return None


def box_of_raid(one: dict, mine: dict, boxes: list) -> tuple:
    """The box that an enclosure showed already, and by how much its numbers differ from those of the controller."""
    seen = collections.Counter(
        (place, number - slot) for place, box in enumerate(boxes) for number, bay in box.bays.items()
        for slot, disk in mine.items() if disk and bay.disk is disk)
    if seen:
        (place, shift), _ = seen.most_common(1)[0]
        return boxes[place], shift
    for box in boxes:
        if box.driver in one["drivers"] and box.number == one["number"] and one["card"] in ("", box.card):
            full = {number for number, bay in box.bays.items() if bay.there}
            return box, max((0, 1, -1), key=lambda shift: len(full & {slot + shift for slot in mine}))
    return None, 0


def new_box(one: dict, boxes: list) -> Box:
    name, numbers = one["name"], {drive["slot"] for drive in one["drives"]}
    while any(name in box.names for box in boxes):
        name += "+"
    first = 1 if one["room"] in numbers and 0 not in numbers else one["first"]
    numbers.update(range(first, first + one["room"]))
    inside = is_inside(one["model"], len(numbers)) if one["inside"] is None else one["inside"]
    box = Box(name, one["vendor"], one["model"], inside, bool(one["room"]))
    box.bays = {number: Bay(one["bay"].format(number), False) for number in sorted(numbers)}
    boxes.append(box)
    return box


def doubtful(state: str, why: str, who: str, silent: str) -> tuple:
    """What was good the last time may be bad by now, when somebody is silent for too long. What was bad still counts."""
    return (state, why) if not silent or state in ("failed", "warn") else ("doubt", "{} has not answered since {}".format(who, silent))


# ---------------------------------------------------------------------------
# What the disks think of themselves
# ---------------------------------------------------------------------------


# What an NVMe disk warns of, one bit each.
NVME_BITS = (
    (8, "failed", "read-only"), (4, "warn", "its reliability is degraded"), (1, "warn", "its spare blocks run out"),
    (2, "warn", "too hot or too cold"), (16, "warn", "its backup for a power cut failed"), (32, "warn", "its persistent memory is read-only"),
)


def health(server: Server, disks: dict, known: dict, now: float) -> None:
    """Ask the disks how they are, one after another and not often. `known` keeps what each of them said."""
    smartctl, nvme, until = server.program("smartctl"), server.program("nvme"), time.monotonic() + HEALTH_SPAN
    for disk in sorted(disks.values(), key=lambda disk: known.get(disk.key, {}).get("asked", 0)):
        name, last = disk.working(), known.get(disk.key, {})
        if not name or 0 <= now - last.get("asked", 0) < HEALTH_PAUSE:
            continue
        if time.monotonic() > until:
            return
        if name.startswith("nvme") and nvme:
            answer = of_nvme(server.ask([nvme, "smart-log", "-o", "json", "/dev/" + name], HEALTH))
        elif smartctl:  # It does not wake up a disk that sleeps.
            answer = of_smartctl(server.ask([smartctl, "-n", "standby", "-j", "-H", "-A", "/dev/" + name], HEALTH))
        else:
            continue
        known[disk.key] = dict(last, asked=now, **answer)


def of_smartctl(text: str) -> dict:
    """From "smartctl -j": what is wrong and the degrees, as far as it says so."""
    try:
        said = json.loads(text or "")
        passed, code, heat = said.get("smart_status", {}).get("passed"), said["smartctl"]["exit_status"], said.get("temperature", {}).get("current")
    except (ValueError, KeyError, TypeError, AttributeError):
        return {}
    found = {} if heat is None else {"heat": heat}
    if passed is not None:
        found["said"] = [("warn", "predicted failure")] if passed is False else [("warn", "one of its SMART values is below its limit")] if code & 16 else []
    if "nvme_smart_health_information_log" in said:
        found["said"] = found.get("said", []) + nvme_trouble(said["nvme_smart_health_information_log"])
    return found


def of_nvme(text: str) -> dict:
    """From "nvme smart-log -o json"."""
    try:
        said = json.loads(text or "")
        return {"said": nvme_trouble(said), "heat": said["temperature"] - 273}
    except (ValueError, KeyError, TypeError, AttributeError):
        return {}


def nvme_trouble(said: dict) -> list:
    bits, errors = said.get("critical_warning", 0), said.get("media_errors", 0)
    bits = bits.get("value", 0) if isinstance(bits, dict) else bits
    return [(state, why) for bit, state, why in NVME_BITS if bits & bit] + ([("warn", counted(errors, "media error"))] if errors else [])


# ---------------------------------------------------------------------------
# What is different from the last time
# ---------------------------------------------------------------------------


class Words:
    """The last word of everybody who was asked. It counts for a while when there is no answer."""

    def __init__(self, before: dict):
        self.before, self.after = before, {}

    def of(self, name: str, answer, now: float, patience: float) -> tuple:
        """What somebody says, and since when he is silent if that is too long ago. False is no answer, None is nobody there."""
        if answer is None or (answer is False and name not in self.before):
            return answer, ""
        if answer is not False:
            self.after[name] = {"when": now, "answer": answer}
            return answer, ""
        last = self.after[name] = self.before[name]
        return last["answer"], "" if 0 <= now - last["when"] < patience else moment(last["when"])


def leads_to(path: str, link: str) -> bool:
    """Is this the disk itself or one of its partitions? After a name that ends in a digit, something stands before the number."""
    return path == link or bool(re.fullmatch(re.escape(link) + (r"(-part|p)\d+" if link[-1:].isdigit() else r"(-part|p)?\d+"), path))


def is_named_after(path: str, disk: Disk) -> bool:
    """Does the path contain the number of this disk, as those in /dev/disk/by-id do? Then it never leads to another one."""
    return any(len(number) > 3 and number in path for number in (disk.wwn, disk.serial.replace(" ", "_")))


def use(server: Server, members: list, who: str, silent: str, called: dict, bays: dict, owners: dict, missed: dict) -> dict:
    """Add to the bays what the pools say about their disks.

    `owners` remembers which disk was meant by a path or a number of a pool. A path alone is not enough: after a change of disks,
    /dev/sdc is another one, and the pool still misses the old one. What is missed goes into `missed`: a disk, or a path when nobody
    knows whose it was -> what the pool says about it. Comes back with the owners for the next time."""
    owned, taken = {}, set()
    for one in sorted(members, key=lambda one: not one["works"]):  # Those that work come first: their paths belong to nobody else.
        names, place = [one["pool"] + " " + name for name in (one["guid"], one["path"]) if name], server.real(one["path"])
        disk, free = disk_at(server, one["path"], called), one["works"] or not {place, names[-1]} & taken
        if one["works"]:
            taken.update((place, names[-1]))
        # A path that belongs to another disk today still tells something when the one that had it the last time is gone.
        key = next((owners[name] for name in names if name in owners and (free or name != names[-1] or owners[name] not in bays)), "")
        if disk and free and (one["works"] or not key):
            if one["lost"] and not is_named_after(one["path"], disk):  # Nobody knows whether this disk is the lost one.
                if disk.key in bays:
                    bays[disk.key].said.append(("doubt", "{} misses the disk that had this name: {}".format(one["pool"].partition(" ")[2], one["why"])))
                continue
            key = disk.key
        for name in names if key else ():
            owned.setdefault(name, key)
        if key in bays:
            bay = bays[key]
            state, why = doubtful(one["state"], one["why"], who, silent)
            bay.said.append((state, why))
            bay.pools.append(one["pool"])
            bay.groups.append(one["group"])
            if state == "rebuild":
                bay.percent = one["percent"]
            if state == "failed":
                bay.broke = [one["pool"], why]
        elif key or (free and one["state"] == "failed"):
            missed[key or one["path"]] = one
    return owned


def same_again(boxes: list, before: dict) -> None:
    """A disk that dies may forget its own number. In the same bay and of the same kind, it is still the same disk."""
    for box in boxes:
        olds = before.get(box.id, {})
        for slot, bay in box.bays.items():
            disk, old = bay.disk, olds.get(str(slot))
            if disk and old and not disk.serial and old["serial"] and disk.model in ("", old["model"]):
                disk.key, disk.serial, disk.model, disk.sizes = old["key"], old["serial"], old["model"], {"": disk.size or old["size"]}


def note(bay: Bay, old, pools: dict, now: float) -> dict:
    """What to remember of a disk that is there: which one it is, where it belongs, and when its trouble began."""
    broke = bay.broke or (old["broke"] if old and not bay.pools else None)
    if broke and not bay.broke and broke[0] in pools:  # The pool goes on without it. That does not repair the disk.
        bay.said.append(("failed", "was thrown out of {}: {}".format(broke[0].partition(" ")[2], broke[1])))
    since = None
    if broke or bay.state()[0] == "failed":  # 0: nobody knows, because it was like this when it was seen for the first time.
        since = 0 if old is None else now if old["since"] is None else min(old["since"], now)
    return {
        "key": bay.disk.key, "serial": bay.disk.serial, "model": bay.disk.model, "size": bay.disk.size, "device": " ".join(bay.disk.names),
        "bay": bay.name, "links": bay.disk.links, "pools": sorted(set(bay.pools)), "group": group_of(bay),
        "since": since, "gone": None, "missed": False, "broke": broke,
    }


def group_of(bay: Bay) -> str:
    """The pools of a disk in one line. A spare that works belongs to the place where it works."""
    groups = list(dict.fromkeys(bay.groups))
    return ", ".join([group for group in groups if not group.endswith(" / spares")] or groups)


def farewell(old: dict, feels: bool, missed: dict, pools: dict, now: float, whole: bool, young: bool):
    """What became of a disk that is not there any more: (state, why, what to remember). None when it can be forgotten."""
    record = dict(old, gone=min(old["gone"] or now, now), since=now if old["since"] is None else min(old["since"], now))
    age, why = now - record["gone"], "gone since " + moment(record["gone"])
    listed = [pool for pool in old["pools"] if pool in pools]
    wanted = next((one for what, one in missed.items() if what == old["key"] or any(leads_to(what, link) for link in old["links"])), None)
    if wanted and not listed:  # The pool came here from another server, when this disk was gone already.
        record.update(pools=[wanted["pool"]], group=wanted["group"])
    # Some pools miss a disk and cannot say which one. This one was part of such a pool.
    record["missed"] = bool(wanted) or any(pools[pool] is False for pool in listed)
    if old["missed"] and young and not listed:  # The pool is not there yet.
        record["missed"] = True
    if record["missed"] or feels:  # An enclosure may still feel a dead disk.
        return "failed", why, record
    if old["missed"] and listed:
        # An administrator removed it from a ZFS pool as well: done. An array is also whole again when a hot spare took over, and then
        # nobody has changed the broken disk yet.
        if any(pool.startswith("zfs ") for pool in listed) or age > WEEK:
            return None
        return "failed", why, dict(record, missed=True)
    if age < DAY:
        return "warn", "taken out", record
    return None if age > WEEK and not whole else ("empty", "", dict(record, pools=[]))


def old_box(name: str, olds: dict, about: dict, boxes: list, here: dict) -> tuple:
    """Where the bays of a remembered box are today, and by how much their numbers moved."""
    box = next((box for box in boxes if name in box.names), None)
    if box:
        return box, 0
    homes = collections.Counter(
        (here[old["key"]][0].id, here[old["key"]][1] - int(slot)) for slot, old in olds.items() if old["key"] in here)
    if 2 * sum(homes.values()) > len(olds):  # Most of its disks are in another box: the same one, now that somebody else can tell more.
        (name, shift), _ = homes.most_common(1)[0]
        return (next(box for box in boxes if box.id == name), shift) if len(homes) == 1 else (None, 0)
    box = Box(name, about["vendor"], about["model"], about["inside"], about["whole"])
    box.names, box.room, box.lost = set(about["names"]), about["room"], True
    boxes.append(box)
    return box, 0


def compare(boxes: list, memory: dict, missed: dict, pools: dict, now: float, young: bool, blind: bool) -> dict:
    """Find the disks that are gone, and say what that means for their bays. Comes back with all there is to remember of the bays.
    `blind`: no tool of a RAID controller gave an answer."""
    before = memory.get("bays", {})
    past = {old["key"]: old for olds in before.values() for old in olds.values()}
    here = {bay.disk.key: (box, slot) for box in boxes for slot, bay in box.bays.items() if bay.disk}
    records = {box.id: {slot: note(bay, past.get(bay.disk.key), pools, now) for slot, bay in box.bays.items() if bay.disk} for box in boxes}
    for name, olds in before.items():
        box, shift = old_box(name, olds, memory.get("boxes", {}).get(name), boxes, here)
        for slot, old in olds.items() if box else ():
            slot = int(slot) + shift
            bay = box.bays.get(slot)
            if old["key"] in here or (bay and bay.disk):
                continue  # It is somewhere else, or another one has its bay.
            if young and not old["gone"] and old["key"] not in missed:
                records.setdefault(box.id, {})[slot] = old
                continue
            if blind and not old["device"]:  # Linux never saw this disk. Only such a tool could say that it is gone.
                last = ("doubt", NO_TOOL, dict(old, gone=old["gone"] or now)) if now - (old["gone"] or now) < WEEK else None
            else:
                last = farewell(old, bool(bay and bay.there), missed, pools, now, box.whole, young)
            if last:
                state, why, record = last
                bay = bay or box.bays.setdefault(slot, Bay())
                bay.name = bay.name or old["bay"]
                bay.said += [(state, why)] if state != "empty" else []
                bay.was = record if state != "empty" else None
                records.setdefault(box.id, {})[slot] = record
    for box in list(boxes):
        not_alone(box, records.get(box.id, {}))
        if box.lost and not any(bay.said for bay in box.bays.values()) and (box.whole or not box.bays):
            boxes.remove(box)
            if not young:
                records.pop(box.id, None)
    return {name: {str(slot): record for slot, record in sorted(olds.items())} for name, olds in records.items() if olds}


def not_alone(box: Box, records: dict) -> None:
    """Many disks that fall at the same time are not all broken: a cable, a module or the power is. Nobody knows then which of them are fine."""
    times = [record["since"] for record in records.values() if record["since"]]
    limit, left = max(3, len(records) // 10), box.disks()
    for slot, record in records.items():
        bay, since = box.bays.get(slot), record["since"]
        state, why = bay.state() if bay else ("", "")
        if not since or not (state == "failed" or (state == "warn" and record["gone"])):
            continue
        others = sum(abs(other - since) < 150 for other in times) - 1  # Two runs may each have seen a part of it.
        if box.lost and box.whole and max(times) - since < 150:
            bay.said = [("doubt", "the whole box is gone since " + moment(since))]
        elif others >= limit or (others and not left):
            bay.said = [("doubt", "{}, at the same time as {}".format(why, counted(others, "other")))]


# ---------------------------------------------------------------------------
# One run
# ---------------------------------------------------------------------------


def look(server: Server, memory: dict, now: float) -> tuple:
    """Everything once. Comes back with the boxes, what to remember for the next time, and what a person may want to know."""
    try:
        return judge(server, ask_all(server, memory, now), memory, now)
    except Exception:  # Whatever is wrong with the memory must not stop every run from now on.
        if not memory:
            raise
        complain("starting anew, because what was remembered is of no use:\n" + traceback.format_exc())
        return judge(server, ask_all(server, {}, now), {}, now)


def ask_all(server: Server, memory: dict, now: float) -> dict:
    """Ask everybody who may know something, all at the same time."""
    disks, ways, known = disks_of(server), enclosures(server), dict(memory.get("health", {}))
    asked = memory.get("asked", 0)
    due = not 0 <= now - asked < RAID_PAUSE
    jobs = {"zfs": lambda: zfs(server), "md": lambda: md(server), "mounts": lambda: mounts(server), "heats": lambda: heats(server)}
    jobs["health"] = lambda: health(server, disks, known, now)
    for way in ways:
        jobs["enclosure " + way["address"]] = lambda way=way: feel(server, way)
    for name, (tools, reader) in TOOLS.items() if due else ():
        jobs[name] = lambda tools=tools, reader=reader: raid(server, tools, reader)
    found = at_once(jobs, WHOLE_RUN)
    return {"disks": disks, "ways": ways, "found": found, "health": dict(known), "asked": now if due else asked}


def judge(server: Server, asked: dict, memory: dict, now: float) -> tuple:
    """Put together what everybody said, and compare it with the last time."""
    ways, found, words = asked["ways"], asked["found"], Words(memory.get("words", {}))
    called, known, places = names_of(asked["disks"]), memory.get("boxes", {}), dict(memory.get("places", {}))
    for way in ways:
        way["felt"] = last_felt(words, "enclosure " + way["address"], found, len(way["bays"]), now)
    boxes, pools, drivers = shelves(ways, called), {}, []
    disks = {disk.key: disk for disk in called.values()}
    for name in TOOLS:
        answer, silent = words.of(name, found.get(name, False), now, RAID_PATIENCE)
        if answer:
            join_raid(boxes, answer, silent, disks, known)
            pools.update(answer["pools"])
            drivers += [driver for one in answer["boxes"] for driver in one["drivers"]]
    by_the_card(boxes, disks)
    the_rest(boxes, disks, places)
    for old in known.values():  # A shelf keeps its name when the module with this number is gone.
        same = [box for box in boxes if box.names & set(old["names"])]
        if len(same) == 1:
            same[0].names.update(old["names"])
    look_into(boxes, drivers)
    same_again(boxes, memory.get("bays", {}))

    bays, owners, missed, mute = {bay.disk.key: bay for box in boxes for bay in box.bays.values() if bay.disk}, {}, {}, []
    for name, who in (("zfs", "zpool"), ("md", "md"), ("mounts", "Linux")):
        answer, silent = words.of(name, found.get(name, False), now, PATIENCE)
        if answer:
            pools.update(answer["pools"])
            owners.update(use(server, answer["members"], who, silent, called, bays, memory.get("owners", {}), missed))
        elif answer is False:
            mute.append(who + " does not answer, so nobody knows whether a pool has trouble with this disk")
    for key, bay in bays.items():
        about = asked["health"].get(key, {})
        bay.said += about.get("said", []) + [("doubt", why) for why in mute if bay.disk.names and not bay.pools]
        heats = [found.get("heats", {}).get(name) for name in bay.disk.names + bay.disk.devices] + [bay.heat, about.get("heat")]
        bay.heat = next((heat for heat in heats if heat is not None), None)

    age = server.word("/proc/uptime").split(".")[0]
    records = compare(boxes, memory, missed, pools, now, integer(age) is not None and int(age) < YOUNG, not drivers)
    # Some controllers only pretend to have an enclosure. Where nobody can say of a single bay whether something is in it, there is nothing to show.
    boxes = [box for box in boxes if any(bay.disk or bay.was or bay.there is not None for bay in box.bays.values())]
    name_the_server(server, boxes)
    keys = {record["key"] for olds in records.values() for record in olds.values()}
    for name, key in memory.get("owners", {}).items():  # A pool that is somewhere else may come back.
        if key in keys and not any(name.startswith(pool + " ") for pool in pools):
            owners.setdefault(name, key)
    about = {box.id: {
        "names": sorted(box.names), "vendor": box.vendor, "model": box.model, "inside": box.inside, "whole": box.whole, "room": box.room or len(box.bays),
    } for box in boxes}
    notes = ["A pool misses a disk that was gone before the first look, so nobody knows its bay: " + path for path in missed if path.startswith("/dev/")]
    return boxes, {
        "version": 1, "asked": asked["asked"], "words": words.after, "owners": owners, "bays": records,
        "boxes": dict({name: known[name] for name in records if name in known}, **about),
        "places": {place: number for place, number in places.items() if str(number) in records.get("inside", {})},
        "health": {key: one for key, one in asked["health"].items() if now - one["asked"] < WEEK},
    }, notes


def last_felt(words: Words, name: str, found: dict, room: int, now: float) -> list:
    """What an enclosure says about its bays. Where it got stuck halfway, its last word counts for the rest."""
    said = found.get(name) or [[None, None]] * room
    if all(word is not None for one in said for word in one):
        return words.of(name, said, now, PATIENCE)[0]
    last, silent = words.of(name, False, now, PATIENCE)
    if not last or silent or len(last) != room:
        return said
    return [[new if new is not None else old for new, old in zip(*pair)] for pair in zip(said, last)]


# ---------------------------------------------------------------------------
# What comes out
# ---------------------------------------------------------------------------


def about_disk(bay: Bay, names: set) -> dict:
    """Which disk it is. One that is gone is described as it was, but its name may belong to another one by now."""
    if bay.disk:
        return {"device": " ".join(bay.disk.names), "model": bay.disk.model, "serial": bay.disk.serial, "bytes": bay.disk.size or "", "group": group_of(bay)}
    if bay.was:
        device = "" if names & set(bay.was["device"].split()) else bay.was["device"]
        return {"device": device, "model": bay.was["model"], "serial": bay.was["serial"], "bytes": bay.was["size"] or "", "group": bay.was["group"]}
    return {"device": "", "model": "", "serial": "", "bytes": "", "group": ""}


def series(name: str, value, **labels) -> str:
    pairs = ((label, clean(str(text)).replace("\\", "\\\\").replace('"', '\\"')) for label, text in labels.items())
    return "{}{{{}}} {}".format(name, ",".join('{}="{}"'.format(*pair) for pair in pairs), value)


def metrics(boxes: list, now: float) -> str:
    """The file for node_exporter."""
    names = {name for box in boxes for disk in box.disks() for name in disk.names}
    disks, percents, heats, about = [], [], [], []
    for box in sorted(boxes, key=lambda box: natural(box.id)):
        for slot, bay in sorted(box.bays.items()):
            state, why = bay.state()
            disk = about_disk(bay, names)
            disks.append(series("d_aquila_disk", 1, box=box.id, slot=slot, bay=bay.name, **disk, state=state, why=why))
            if bay.percent is not None and state == "rebuild":
                percents.append(series("d_aquila_disk_rebuilt_percent", "{:g}".format(bay.percent), box=box.id, slot=slot))
            if bay.heat is not None:
                heats.append(series("d_aquila_disk_celsius", "{:g}".format(round(bay.heat, 1)), box=box.id, slot=slot))
        about.append(series(
            "d_aquila_disk_box", 1, box=box.id, vendor=box.vendor, model=box.model, bays=box.room or len(box.bays), inside=int(box.inside), whole=int(box.whole)))
    parts = [
        ("d_aquila_disk", "Every bay for a disk. state is ok, warn, failed, rebuild, spare, empty or unknown.", disks),
        ("d_aquila_disk_rebuilt_percent", "", percents), ("d_aquila_disk_celsius", "", heats), ("d_aquila_disk_box", "", about),
        ("d_aquila_disks_read_seconds", "", ["d_aquila_disks_read_seconds {:.0f}".format(now)]),
    ]
    lines = []
    for name, words, found in parts:
        if found:
            lines += ["# HELP {} {}".format(name, words)] * bool(words) + ["# TYPE {} gauge".format(name)] + found
    return "\n".join(lines) + "\n"


def table(boxes: list, notes: list) -> str:
    """The same for people."""
    names, lines = {name for box in boxes for disk in box.disks() for name in disk.names}, []
    for box in sorted(boxes, key=lambda box: natural(box.id)):
        title = " ".join(word for word in (box.vendor, box.model) if word)
        lines += ["", "{}  {}{}, {}".format(box.id, title or "no name", " (inside this server)" if box.inside else "", counted(box.room or len(box.bays), "bay"))]
        found, empty = [("SLOT", "STATE", "WHY", "BELONGS TO", "DEVICE", "SIZE", "MODEL", "SERIAL", "HEAT", "NAME OF THE BAY")], []
        for slot, bay in sorted(box.bays.items()):
            state, why = bay.state()
            if state == "empty":
                empty.append(str(slot))
                continue
            disk = about_disk(bay, names)
            found.append((
                str(slot), state, why + ("{}{:g} % done".format(", " if why else "", bay.percent) if state == "rebuild" and bay.percent is not None else ""),
                disk["group"], disk["device"], "{:.1f} TB".format(disk["bytes"] / 1e12) if disk["bytes"] else "", disk["model"], disk["serial"],
                "{:.0f} C".format(bay.heat) if bay.heat is not None else "", bay.name,
            ))
        wide = [max(len(row[place]) for row in found) for place in range(len(found[0]))]
        if len(found) > 1:
            lines += ["  " + "  ".join(text.ljust(width) for text, width in zip(row, wide)).rstrip() for row in found]
        if empty:
            lines.append("  empty: " + " ".join(empty))
    return "\n".join(lines[1:] or ["This server has no disk that somebody could pull out of a bay, or Linux does not know it."]) + "\n" + "".join(
        "\n" + note + "\n" for note in notes)


def recall(path: str) -> dict:
    """What the last run remembered. Nothing, if the file is not there or damaged."""
    try:
        with open(path, encoding="utf-8") as file:
            memory = json.load(file)
    except (OSError, ValueError):
        return {}
    return memory if isinstance(memory, dict) and memory.get("version") == 1 else {}


def write(path: str, text: str, mode: int, keep: bool = False) -> bool:
    """In one step, so that nobody reads half a file. In between it has a name that node_exporter does not read. What has to be kept
    must also be there after a power cut."""
    try:
        with open(os.open(path + ".new", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode), "wb") as file:
            os.fchmod(file.fileno(), mode)
            file.write(text.encode("utf-8"))
            file.flush()
            if keep:
                os.fsync(file.fileno())
        os.replace(path + ".new", path)
    except OSError as error:
        complain("cannot write {}: {}".format(path, error.strerror))
        return False
    return True


def alone(folder: str):
    """Something to hold on to while this run works, or None when another run is still busy."""
    try:
        place = os.open(folder, os.O_RDONLY)
    except OSError:
        return -1
    try:
        fcntl.flock(place, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(place)
        return None
    except OSError:  # Some file systems cannot do that. The timer does not start two of them either.
        pass
    return place


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    what = parser.add_mutually_exclusive_group(required=True)
    what.add_argument("--out", metavar="FILE", help="write the text file for node_exporter; its folder has to be there")
    what.add_argument("--show", action="store_true", help="print a table for people and write nothing")
    parser.add_argument("--memory", metavar="FILE", help="which disk was in which bay (usually {}); --show only reads it".format(MEMORY))
    parser.add_argument("--root", metavar="DIR", default="", help="for tests: the folder with /sys, /proc and /dev")
    parser.add_argument("--commands", metavar="DIR", default="", help="for tests: the folder with the answers of all commands")
    options = parser.parse_args()
    path = options.memory or ("" if options.root or options.commands else MEMORY)
    hold = alone(os.path.dirname(os.path.abspath(options.out))) if options.out else -1
    if hold is None:
        complain("another run is still busy")
        return 0

    memory, now = recall(path), time.time()
    server = Server(options.root, options.commands, memory.get("hanging"))
    boxes, memory, notes = look(server, memory, now)
    server.end_all()
    if options.show:
        if os.geteuid() != 0:
            complain("only root can see everything")
        sys.stdout.buffer.write(table(boxes, notes).encode("utf-8"))
        return 0
    memory["hanging"] = server.hanging
    written = [write(options.out, metrics(boxes, now), 0o644)]
    if path:
        written.append(write(path, json.dumps(memory, sort_keys=True), 0o600, keep=True))
    return 0 if all(written) else 1


if __name__ == "__main__":
    sys.exit(main())
