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
import hashlib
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
CHECKS_KEPT = 90 * 86400  # How long the last check of a pool is remembered that is not here now.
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
    return [int(part) if part.isdecimal() else part for part in re.split(r"(\d+)", text)]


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


def fingerprint() -> str:
    """What tells this program from every other version of it. D-aquila compares it with the one that it would install today."""
    try:
        with open(__file__, "rb") as file:
            return hashlib.sha256(file.read()).hexdigest()[:12]
    except OSError:
        return ""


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
            self.ways[place] = os.path.realpath(self.root + place)[len(self.root):]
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


# Volumes of storage systems and disks of virtual machines. No card in this server knows what is behind them.
LENT_NAMES = (
    r"qemu|vmware|vbox|msft|xensrc|nutanix|persistentdisk|ephemeraldisk|amazon|\bmsa\b|\bme[45]\b|\bmd3\d|dellemc|\bpure\b|\bdgc\b|nimble|3pardata"
    r"|netapp|open-v|lio-org|iscsi|\bsfa\d"
)
# These, volumes of RAID controllers, and what a board only pretends to have. Nobody can pull one of them out of a bay.
# The controllers called MR begin with another digit than 0: MR000480GWFLV is an SSD.
NO_DISK = re.compile(LENT_NAMES + r"|virtual|nvme_card|volume|\bvd\b|\blun\b|raid|\bperc\b|\bmr[1-9]|dell ?boss|\bns204|idrac|floppy", re.I)
LENT = re.compile(LENT_NAMES, re.I)
# How Linux reaches a disk that several controllers share: such a disk is part of a storage system.
SHARED = ("alua", "rdac", "emc", "hp_sw")
# Makers of RAID cards that put their own name on every volume. A disk that they hand on as it is keeps the name of its maker.
MADE_BY_A_CARD = re.compile(r"(areca|hpt|amcc|3ware)$", re.I)
# Drivers of plain cards, which only hand on what is connected to them.
PLAIN_CARDS = ("mptsas", "mpt2sas", "mpt3sas", "mpi3mr", "pm80xx", "mvsas", "isci")
# Those of the cards that a virtual machine only seems to have. The card that made a volume is in its host.
IN_A_GUEST = ("virtio_scsi", "vmw_pvscsi", "storvsc_host")
# Where the RAID controllers of HPE put the volumes of a storage system that is connected to them.
OF_A_SYSTEM = (("hpsa", "2"), ("smartpqi", "3"))
# What a small card with two disks to start from calls the volume that it makes of them. Its maker chooses the name, but nearly all of them use
# a chip of Marvell: this vendor, and the two for NVMe disks.
TO_START_FROM = re.compile(r"\bvd\b|dell ?boss|\bns204|\braid\d?\b", re.I)
MARVELL, MARVELL_NVME = "0x1b4b", ("0x2241", "0x2501")
# What Linux says about the way to a disk. Any other word is one that passes, such as "resetting" or "blocked".
WAYS = {"running": "ok", "live": "ok", "quiesce": "ok", "offline": "failed", "transport-offline": "failed", "dead": "failed"}


class Disk:
    """A disk. One with two cables has two names. One that only a RAID controller sees has none."""

    def __init__(self, names: list, serial: str, wwn: str, model: str, size: int, state: str = "", place: str = "", otherwise: str = ""):
        self.key = key_of(serial, wwn, names[0] if names else otherwise)
        self.names, self.devices, self.states = list(names), list(names), [state]
        self.serial, self.wwn, self.model, self.sizes = serial, wwn, model, {wwn: size}
        self.place = self.label = place  # Where it is connected, and how to say that to people.
        self.fixed = False  # Is this place a plug? Behind most cards it is only a number, given in the order in which Linux finds the disks.
        self.bay = None  # The enclosure and the number of the bay, where the card that it is connected to knows them.
        self.links = []  # Names that stay the same when Linux counts its disks anew.
        self.volumes = []  # What a RAID controller made of this disk alone, as `on_volumes` finds it again.

    @property
    def size(self) -> int:
        return sum(self.sizes.values())  # Some have two halves, each with its own set of arms and its own name.

    @property
    def wwns(self) -> list:
        """The numbers that stand in the names below /dev/disk/by-id."""
        return [wwn for wwn in self.sizes if wwn] + self.volumes

    def add(self, other) -> None:
        """The same disk at another cable."""
        if not self.serial:
            self.key, self.serial, self.wwn, self.model = other.key, other.serial, other.wwn, other.model
        self.names += other.names
        self.devices += other.devices
        self.states += other.states
        for wwn, size in other.sizes.items():
            self.sizes[wwn] = max(size, self.sizes.get(wwn, 0))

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
        disk = Disk(
            [name], *numbers_of(server, name), server.word(about + "model"), (server.number("/sys/block/" + name + "/size") or 0) * 512,
            server.word(about + "state"), place_of(server, way),
        )
        disk.bay, disk.fixed = bay_of(server, way), bool(re.search(r"/ata\d+/", way))
        found.append(disk)
    return found


def numbers_of(server: Server, name: str) -> tuple:
    """The serial number, and the number that is the only one in the world."""
    about = "/sys/block/" + name + "/"
    if name.startswith("nvme"):
        return server.word(about + "device/serial"), server.word(about + "wwid").partition(".")[2]
    return clean(server.raw(about + "device/vpd_pg80")[4:].decode("ascii", "replace")), server.word(about + "device/wwid").partition(".")[2]


def without_volumes(server: Server, memory: dict, disks: dict) -> dict:
    """An older version of this program took some volumes for disks. They are still there, so they are not gone, and nobody needs an alarm."""
    old = {old["key"] for olds in memory.get("bays", {}).values() for old in olds.values()} | set(memory.get("owners", {}).values())
    if not old - set(disks):
        return memory
    called = names_of(disks)
    volumes = {key_of(*numbers_of(server, name), name) for name in server.names("/sys/block") if re.fullmatch(r"sd[a-z]+|nvme\d+n\d+", name) and name not in called}
    volumes -= set(disks)
    bays = {name: {slot: old for slot, old in olds.items() if old["key"] not in volumes} for name, olds in memory.get("bays", {}).items()}
    return dict(memory, bays={name: olds for name, olds in bays.items() if olds}, owners={name: key for name, key in memory.get("owners", {}).items() if key not in volumes})


def is_a_disk(server: Server, name: str, about: str, way: str) -> bool:
    """Not a volume, a stick or something that another machine lends to this one."""
    place = re.search(r"/host(\d+)/.*/\d+:(\d+):\d+:\d+$", way)
    if not place:
        return False  # Somebody pulls it out at this very moment.
    host, channel = place.groups()
    driver = driver_of(server, host)
    return not (
        is_lent(server, host, channel, about, way) or NO_DISK.search(server.word(about + "vendor") + " " + server.word(about + "model"))
        # A SATA port that the BIOS has switched to hot plug makes every disk "removable", also one in a bay. So does the driver of Adaptec.
        or (server.word("/sys/block/" + name + "/removable") == "1" and not re.search(r"/ata\d+/", way) and driver != "aacraid")
        or is_a_volume(server, driver, int(channel), name, about)
    )


def is_lent(server: Server, host: str, channel: str, about: str, way: str) -> bool:
    """A stick, or something that a storage system or the host of a virtual machine lends to this server."""
    driver, vendor = driver_of(server, host), server.word(about + "vendor")
    return bool(
        LENT.search(vendor + " " + server.word(about + "model")) or "/usb" in way or server.word(about + "dh_state") in SHARED
        or any(server.there("/sys/class/" + kind + "/host" + host) for kind in ("fc_host", "iscsi_host"))
        # A box with a RAID controller of its own, at the cable of a card of somebody else.
        or (driver, channel) in OF_A_SYSTEM or (driver in PLAIN_CARDS + IN_A_GUEST + RAID_DRIVERS and MADE_BY_A_CARD.match(vendor)))


def is_a_volume(server: Server, driver: str, channel: int, name: str, about: str):
    """Did a RAID card make this of its disks? People may call a volume whatever they like, but the driver of the card knows it. None where it
    does not say so."""
    level = server.word(about + "raid_level")
    if level not in ("", "N/A") or driver == "3w-sas" or MADE_BY_A_CARD.match(server.word(about + "vendor")):
        return True
    if level:
        return False
    if driver == "megaraid_sas":
        return channel > 1  # The disks themselves are on the first two.
    if driver == "aacraid":
        return channel == 0
    if driver in ("mptsas", "mpt2sas", "mpt3sas"):
        return channel == 1
    if driver == "mpi3mr":
        # It tells the address of each SAS or SATA disk, and an NVMe disk takes nothing that begins in the middle of a page. Only a volume
        # has neither. Older drivers say nothing about these two.
        address, border = about + "sas_address", server.number("/sys/block/" + name + "/queue/virt_boundary_mask")
        return False if server.word(address) or border else True if server.there(address) and border == 0 else None
    # All volumes of this chip have the firmware MV.R00-0, whatever their name is. Linux shows four letters of it, and which ones depends on its age.
    chip = server.word(about + "rev") in ("00-0", "MV.R") and server.word("/sys/bus/pci/devices/" + card_of(server.real(about)) + "/vendor") == MARVELL
    return True if chip else None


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
        hosts = [name for name in server.names(host.group(1)) if name.startswith("host")]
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


def two_in_one(server: Server, about: str) -> bool:
    """Is this no disk, but a small card with two of them? It looks like an NVMe disk to Linux. `about`: its folder below /sys/class/nvme."""
    if server.word(about + "transport") not in ("pcie", ""):
        return False  # It is in another machine.
    return bool(TO_START_FROM.search(server.word(about + "model"))) or (
        server.word(about + "device/vendor") == MARVELL and server.word(about + "device/device") in MARVELL_NVME
        and not re.match("WD", server.word(about + "model")))  # A card for games has this chip too, and is sold as one disk.


def nvme_disks(server: Server) -> list:
    slots = {server.word("/sys/bus/pci/slots/" + slot + "/address"): slot for slot in server.names("/sys/bus/pci/slots")}
    found = []
    for name in server.names("/sys/class/nvme"):
        about = "/sys/class/nvme/" + name + "/"
        model, address = server.word(about + "model"), server.word(about + "address")
        if server.word(about + "transport") not in ("pcie", "") or NO_DISK.search(model) or two_in_one(server, about):
            continue
        # Below a controller, a disk that could have two of them is called nvme0c0n1. Everybody else calls it nvme0n1.
        spaces = [re.sub(r"c\d+n", "n", space) for space in server.names(about) if re.fullmatch(r"nvme\d+(c\d+)?n\d+", space)]
        disk = Disk(
            spaces or [name], server.word(about + "serial"), server.word("/sys/block/" + spaces[0] + "/wwid").partition(".")[2] if spaces else "", model,
            sum(server.number("/sys/block/" + space + "/size") or 0 for space in spaces) * 512, server.word(about + "state"), address,
        )
        disk.devices, disk.fixed = [name], True
        slot = slots.get(address.rpartition(".")[0])
        disk.label = "PCI slot " + slot if slot else address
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
    for folder in ("/dev/disk/by-vdev/", "/dev/mapper/", "/dev/disk/by-path/"):  # Names of vdev_id.conf, of multipath and of the cables.
        for name in server.names(folder):
            disk = disk_at(server, folder + name, called)
            # `leads_to` finds the partitions, and `is_named_after` the names with the number of the disk.
            if disk and not re.search(r"-part\d+$", name) and not is_named_after(name, disk.serial, disk.wwns):
                disk.links.append(folder + name)
    return found


def names_of(disks: dict) -> dict:
    """What Linux calls a disk -> the disk."""
    return {name: disk for disk in disks.values() for name in disk.names + disk.devices}


def below(server: Server, name: str) -> set:
    """The disks that a partition, a volume or a disk with two cables rests on."""
    about = server.real("/sys/class/block/" + name)
    if server.there(about + "/partition"):
        return below(server, os.path.basename(os.path.dirname(about)))
    under = server.names(about + "/slaves")
    return set().union(*[below(server, other) for other in under]) if under else {name}


def disks_at(server: Server, path: str, called: dict) -> set:
    """The disks that a path rests on, such as /dev/disk/by-vdev/A5-part1, and None for whatever is no disk."""
    return {called.get(name) for name in below(server, os.path.basename(server.real(path)))}


def disk_at(server: Server, path: str, called: dict):
    """The disk that a path leads to. None where it leads to several, or to no disk at all."""
    found = disks_at(server, path, called)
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
        self.many = False  # It fell together with many others.
        self.worn, self.flash = None, False  # How much of its life an SSD has used, in percent, and whether it is an SSD.

    def state(self) -> tuple:
        return worst(self.said) if self.said else ("empty", "")

    def filled(self):
        """How much of it is done, in percent, while the disk is being filled and somebody knows it."""
        return self.percent if self.state()[0] == "rebuild" else None


class Box:
    """A shelf, or bays of the server itself. A `whole` one lists every bay, so that a missing one is empty."""

    def __init__(self, name: str, vendor: str = "", model: str = "", inside: bool = False, whole: bool = False):
        self.names = {name}  # Each module of a shelf may call it by another number.
        self.vendor, self.model, self.inside, self.whole = vendor, model, inside, whole
        self.bays, self.first = {}, 0  # `first` is the number of the first bay.
        self.driver, self.card, self.number, self.address = "", "", None, ""  # How a RAID controller and Linux find the enclosure.
        self.room, self.lost = 0, False  # How many bays it had before it was gone, and whether it is gone.

    @property
    def id(self) -> str:
        return min(self.names, key=lambda name: (len(name), name))

    @property
    def titles(self) -> set:
        return titles(self.names)

    @property
    def count(self) -> int:
        return self.room or len(self.bays)

    def disks(self) -> list:
        return [bay.disk for bay in self.bays.values() if bay.disk]


def titles(names) -> set:
    """What the modules of a box call themselves, without the address that tells it from another one with the same number."""
    return {name.partition("@")[0] for name in names}


def enclosures(server: Server) -> list:
    """Every enclosure that Linux lists, with its bays. A shelf with two cables is here twice. None of them is asked anything yet."""
    found = []
    for address in server.names("/sys/class/enclosure"):
        about, bays = "/sys/class/enclosure/" + address + "/", []
        for name in server.names(about):
            kind = server.word(about + name + "/type")
            if kind in ("device", "array device"):
                digits, slot = re.search(r"\d+", name), server.number(about + name + "/slot")
                slot = int(digits.group()) if slot is None and digits else slot
                bays.append({"place": about + name, "name": clean(name), "kind": kind, "slot": slot, "disks": server.names(about + name + "/device/block")})
        bays.sort(key=lambda bay: natural(bay["name"]))  # Some fill up their numbers with spaces.
        number, (host, channel, target) = server.word(about + "id"), (re.findall(r"\d+", address) + ["0", "0", "0"])[:3]
        if bays:
            found.append({
                "address": address, "id": number if number.strip("0x") else server.word(about + "device/wwid") or address, "bays": bays,
                "vendor": server.word(about + "device/vendor"), "model": server.word(about + "device/model"),
                "driver": driver_of(server, host), "card": card_of(server.real(about + "device") + "/"),
                "number": int(channel) * 128 + int(target),
            })
    return found


def feel(server: Server, way: dict) -> list:
    """Ask an enclosure how its bays are: [status, fault] of each. It has to think about every single one of these files."""
    places = [bay["place"] + what for bay in way["bays"] for what in ("/status", "/fault")]
    found = server.values("enclosure " + way["address"], places, ENCLOSURE)
    return [[found.get(bay["place"] + "/status"), found.get(bay["place"] + "/fault")] for bay in way["bays"]]


def felt(status: str, fault: str) -> tuple:
    """Whether something is in a bay, and what the enclosure thinks of it."""
    if status == "not installed":
        return False, []
    said = [(FEELS[status], "" if status == "OK" else "the enclosure says " + status) if status in FEELS else ("unknown", "the enclosure says " + (status or "nothing"))]
    light = integer(fault or "") or 0
    if light & 4:
        said.append(("failed", "the enclosure found a fault"))
    elif light & 2:  # Somebody switched it on, or the program that looks after ZFS did.
        said.append(("warn", "its fault light is on"))
    return True if status in FEELS else None, said


def count_the_bays(way: dict, first: int) -> None:
    """Every bay gets the number that the enclosure itself gives it. Some tell none for a bay without a disk, and then Linux shows the
    place of the bay in the list, from 0. Where the enclosure counts from 1, that is the number of the bay before. `first`: the number of
    its first bay the last time."""
    bays = way["bays"]
    steps = [None if bay["slot"] is None else bay["slot"] - place for place, bay in enumerate(bays)]
    # A disk that Linux knows is a sure sign. One that is only felt may have come after the start, and then Linux still shows the place.
    told = {step for step, bay in zip(steps, bays) if bay["disks"]}
    told = told or {step for step, (status, _) in zip(steps, way["felt"]) if status in FEELS} - {0} or {first}
    step = told.pop() if len(told) == 1 else 0
    if not step or not set(steps) <= {0, step}:
        if len({(bay["kind"], bay["slot"]) for bay in bays if bay["slot"] is not None}) == len(bays):
            return
        step = 0  # It has no numbers, or uses one twice.
    for place, bay in enumerate(bays):
        bay["slot"] = place + step


def shelves(ways: list, called: dict, known: list) -> list:
    """The boxes behind the enclosures. The two modules of a shelf show the same bays, each with its own cable to every disk.
    `called`: what Linux calls a disk -> the disk. Two of them may turn out to be one. `known`: the numbers of every box that is
    remembered."""
    boxes = []
    for way in ways:
        disks = {bay["slot"]: called[name] for bay in way["bays"] for name in bay["disks"] if name in called}
        box = next((box for box in boxes if is_the_same(box, way["id"], disks, known)), None)
        if box is None:
            name = way["id"] + ("@" + way["address"] if any(way["id"] in box.names for box in boxes) else "")
            box = Box(name, way["vendor"], way["model"], is_inside(way["vendor"] + " " + way["model"], len(way["bays"])), True)
            box.driver, box.card, box.number, box.address = way["driver"], way["card"], way["number"], way["address"]
            box.first = min(bay["slot"] for bay in way["bays"])
            boxes.append(box)
        elif not BACKPLANE.search(box.vendor + " " + box.model):
            box.inside = False  # Two cables lead to a shelf, whatever it is called.
        if not any(way["id"] in other.names for other in boxes):
            box.names.add(way["id"])
        for one, (status, fault) in zip(way["bays"], way["felt"]):
            bay, disk = box.bays.setdefault(one["slot"], Bay(one["name"])), disks.get(one["slot"])
            there, said = felt(status, fault)
            # Two modules may know differently much. One that feels a disk is right, and then one that feels none.
            bay.there = True if True in (there, bay.there) else False if False in (there, bay.there) else None
            bay.said += said
            if disk and bay.disk and disk is not bay.disk:  # A disk that dies may forget its number, and then it is another one at each cable.
                bay.disk.add(disk)
                called.update(dict.fromkeys(disk.names + disk.devices, bay.disk))
            bay.disk = bay.disk or disk
    return boxes


def is_the_same(box: Box, name: str, disks: dict, known: list) -> bool:
    """Is this the box again, seen from its other module? Good makers give each module a number of its own, and cheap ones the same
    number to every box. So the disks have to tell it. A server that has just started may not have found them yet, but it remembers."""
    both = [box.bays[slot].disk is disk for slot, disk in disks.items() if slot in box.bays and box.bays[slot].disk]
    if both:
        return both.count(True) >= both.count(False)
    if name in box.names:
        return not (disks and box.disks())
    return any(name in names and box.names & names for names in known)


def tell_apart(boxes: list, before: dict, known: dict) -> None:
    """Cheap enclosures all have the same number, and after a restart Linux may find them in another order. So the disks tell which of
    them is which: everyone gets the name that it had the last time."""
    for title in sorted({title for box in boxes for title in box.titles}):
        here = [box for box in boxes if title in box.titles]
        olds = {name: {old["key"] for old in before.get(name, {}).values()} for name, about in known.items() if title in titles(about["names"])}
        if max(len(here), len(olds)) < 2:
            continue
        disks, named = [{disk.key for disk in box.disks()} for box in here], {}
        pairs = [(len(disks[place] & keys), place, name) for place in range(len(here)) for name, keys in olds.items()]
        for same, place, name in sorted(pairs, key=lambda pair: -pair[0]):
            # Where one of the two has no disks, nothing speaks against it.
            if place not in named and name not in named.values() and (same or not disks[place] or not olds[name]):
                named[place] = name
        for place, box in enumerate(here):
            name = named.get(place, title)
            while place not in named and (name in olds or name in named.values()):
                name = name + "+" if "@" in name else title + "@" + box.address
            named[place] = name
            box.names = {name} | {other for other in box.names if titles([other]) != {title}}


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
        here = [box for box in boxes if shelf in box.titles]
        if len(here) > 1:
            continue  # They have the same number, and nobody can tell which of them it is.
        box = here[0] if here else Box(shelf, vendor, model, is_inside(vendor + " " + model, room[shelf]))
        if not here:
            boxes.append(box)
        # Both have to count in the same way.
        if any(bay.disk.bay[1] != number for number, bay in box.bays.items() if bay.disk and bay.disk.bay):
            continue
        bay = box.bays.get(slot) if box.whole else box.bays.setdefault(slot, Bay("bay {}".format(slot)))
        if bay and not bay.disk:
            bay.disk, bay.there = disk, True


def the_rest(boxes: list, disks: dict, places: dict, olds: dict) -> None:
    """Disks that nobody gave a bay. They get numbers, and a disk that is gone must not move the others. So a plug keeps its number, and
    `places` remembers it. Where the place is no plug, the disk itself keeps the number that it has in `olds`, the bays of the last time."""
    placed = {disk.key for box in boxes for disk in box.disks()}
    left = sorted((disk for disk in disks.values() if disk.key not in placed), key=lambda disk: natural(disk.place))
    if not left:
        return
    box, used = Box("inside", inside=True), set()
    numbers = {old["key"]: int(slot) for slot, old in olds.items()}
    vacant = {old["bay"]: int(slot) for slot, old in olds.items() if old["key"] not in disks}  # Another disk may have come to this place.
    for disk in left:
        place = disk.place
        while place in used:  # Several disks can share a plug.
            place += "+"
        used.add(place)
        slot = places.get(place) if disk.fixed else numbers.get(disk.key, vacant.get(disk.label))
        if slot is None or slot in box.bays:  # One bay is never written twice: nobody could read the file then.
            taken = {int(slot) for slot in olds} | set(places.values()) | set(box.bays)
            slot = next(number for number in range(len(taken) + 1) if number not in taken)
        if disk.fixed:
            places[place] = slot
        box.bays[slot] = Bay(disk.label, True)
        box.bays[slot].disk = disk
    boxes.append(box)


def name_the_server(server: Server, boxes: list) -> None:
    """Bays of the server get its name: how they are arranged depends on the server, and people know it better than a backplane."""
    vendor, model = (server.word("/sys/class/dmi/id/" + what) for what in ("sys_vendor", "product_name"))
    for box in boxes:
        if box.inside and model:
            box.vendor, box.model = vendor, model


def look_into(boxes: list, answered: list) -> None:
    """Add what Linux says about every disk, and what it means when an enclosure and Linux do not agree. `answered`: what the tools
    said about each RAID controller that they got an answer from."""
    for box in boxes:
        silent = box.driver in RAID_DRIVERS and not any(is_behind(box, answer) for answer in answered)
        why = NO_TOOL if silent else "this server does not see the disk"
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
    "ONLINE": "ok", "HEALTHY": "ok", "AVAIL": "spare", "DEGRADED": "warn", "OFFLINE": "warn", "CLOSED": "warn",
    "FAULTED": "failed", "UNAVAIL": "failed", "CANT_OPEN": "failed", "REMOVED": "failed",
}
# With these words, ZFS has the disk open. So the path that it names leads to this very disk.
OPEN = ("ONLINE", "HEALTHY", "AVAIL", "DEGRADED")
# With these, it did not find the disk. What the path leads to may be another one.
LOST = ("UNAVAIL", "CANT_OPEN", "REMOVED")
# A spare at work. It is listed a second time where it works, and only there ZFS says how it is.
AT_WORK = "INUSE"
# What JSON calls the reasons, in the words that people know from "zpool status".
REASONS = {
    "ERR_EXCEEDED": "too many errors", "OPEN_FAILED": "cannot open", "IO_FAILURE": "experienced I/O failures", "CORRUPT_DATA": "corrupted data",
    "BAD_LABEL": "invalid label", "BAD_GUID_SUM": "missing device", "NO_REPLICAS": "insufficient replicas", "EXTERNAL": "external device fault",
    "ACTIVE": "", "NONE": "",
}
# With these reasons, ZFS does not know the disk that is there now: it has the data of somebody else, or ZFS did not open it again after a
# restart, because an administrator gave up the one before with "zpool offline -f".
STRANGE = ("corrupted data", "external device fault")
ERRORS = ("read error", "write error", "checksum error")
# A broken disk and the one that takes its place, and the spares of dRAID, which are only space on all of its disks.
PAIR, SPREAD = re.compile(r"(replacing|spare)-\d"), re.compile(r"draid\d+-\d+-\d+")
PLAIN = {"OFFLINE": "taken offline", "CLOSED": "taken offline", "UNAVAIL": "unavailable", "CANT_OPEN": "unavailable"}
SCAN = re.compile(r"resilver(?: \(([^)]*)\))? in progress since [^%]*?([\d.]+)% done")
# What the last look over all data of a pool said, in the words of every version since 0.6.
SCRUB = re.compile(r"scan: scrub repaired (\S+) in .*? with \d+ errors on (\w{3} \w{3} +\d+ [\d:]{8} \d{4})")
DAMAGED = re.compile(r"^errors: (?:(No known data errors)|(\d+) data errors)", re.M)
ROW = re.compile(r"\t( *)(\S.*?) {2,}([A-Z][A-Z_]+)(?: +([\d.]+[KMGTPEZ]?|-) +([\d.]+[KMGTPEZ]?|-) +([\d.]+[KMGTPEZ]?|-))?(?: +(\S.*))?")


def member(pool: str, group: str, path: str, state: str, why: str = "", percent=None, works: bool = True, lost: bool = False, guid: str = "") -> dict:
    """A disk as its pool sees it. `works`: the pool has it open right now. `lost`: it did not even find it. `guid`: its number in the pool."""
    return {"pool": pool, "group": group, "path": path, "state": state, "why": why, "percent": percent, "works": works, "lost": lost, "guid": guid}


def amount(value) -> float:
    """12, "12" and "1.2K" as a number."""
    found = re.fullmatch(r"([\d.]+)([KMGTPEZ]?)", str(value))
    return float(found.group(1)) * 1024 ** " KMGTPEZ".index(found.group(2)) if found else 0.0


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
        try:
            found = of_json(json.loads(server.ask([program, "status", "-j", "--json-int"], ZPOOL)))
        except (ValueError, KeyError, TypeError, AttributeError):  # No answer, or the next version says it in another way.
            found = None
        if found:
            return found
    text = server.ask([program, "status", "-P"], ZPOOL)
    return False if text is None else of_text(text)


def is_filled(marked: bool, above: list, spread: set) -> bool:
    """Is this disk being filled with data? ZFS marks those that get some. Where the space of a spare is spread over all disks, each of
    them gets a little, and only one that takes the place of another disk is filled. `above`: the names from the top of the pool down
    to it. `spread`: the groups with such a spare at work."""
    return marked and (not above or above[0] not in spread or bool(PAIR.match(above[-1])))


def scrubbed(running: bool, ended, repaired, damaged) -> dict:
    """What a pool says of its check. `ended`: when, in seconds or as people write it, and None where the last thing was no finished check. `damaged`: how many errors in the data it could not repair."""
    try:
        when = float(ended) if re.fullmatch(r"[\d.]+", str(ended)) else time.mktime(time.strptime(str(ended), "%a %b %d %H:%M:%S %Y"))
    except (ValueError, OverflowError):
        when = None
    found = {"running": running, "ended": when, "mended": amount(str(repaired).rstrip("B")) if when else 0}
    return dict(found, damaged=int(damaged)) if str(damaged or 0).isdigit() and damaged is not None else found


def of_json(said: dict):
    """From "zpool status -j". None when it does not tell enough, and then the text has to do.

    It looks every name up once more, and where it does not find one again, only the name is left. So it is asked without -P and -L,
    which change the names. And while a mirror or a dRAID is being rebuilt on its own, it does not say which of its disks gets the data."""
    pools, members, checks = {}, [], {}
    for pool in said["pools"].values():
        pools["zfs " + pool["name"]] = None
        scan = pool.get("scan_stats", {})
        scrub, state = scan.get("function") == "SCRUB", scan.get("state")
        paused = amount(scan.get("scrub_pause", scan.get("pass_scrub_pause"))) > 0
        checks["zfs " + pool["name"]] = dict(scrubbed(
            scrub and state == "SCANNING" and not paused, scan.get("end_time") if scrub and state == "FINISHED" else None, scan.get("processed"), pool.get("error_count")), name=pool["name"])
        parts = [("", vdev["vdevs"]) for vdev in pool["vdevs"].values()]
        parts += [(kind, pool.get("l2cache" if kind == "cache" else kind, {})) for kind in ("special", "dedup", "logs", "cache", "spares")]
        found = [(kind, leaf) for kind, vdevs in parts for leaf in leaves(vdevs, [])]
        alone = pool.get("rebuild_stats") or pool.get("scan_stats", {}).get("rebuild_stats") or {}
        if any("state" not in vdev for _, (_, _, vdev) in found) or any(one["state"] == "ACTIVE" for one in alone.values()):
            return None
        spread = {above[0] for _, (above, title, _) in found if SPREAD.fullmatch(title) and above}
        members += [of_leaf(pool, kind, above, vdev, spread) for kind, (above, _, vdev) in found if path_of(vdev) and vdev["state"] != AT_WORK]
    return {"pools": pools, "members": members, "checks": checks}


def leaves(vdevs: dict, above: list):
    """Everything at the ends of this tree: the names above it, its own name, and what is said about it."""
    for title, vdev in vdevs.items():
        if vdev.get("vdevs"):
            yield from leaves(vdev["vdevs"], above + [title])
        else:
            yield above, title, vdev


def path_of(vdev: dict) -> str:
    """Where a disk is, or was. Files, gaps in the numbering and spares that are only space on other disks have no such place."""
    path = str(vdev.get("was") or vdev.get("path"))
    return re.sub("/old$", "", path) if path.startswith("/dev/") else ""


def of_leaf(pool: dict, kind: str, above: list, vdev: dict, spread: set) -> dict:
    """One disk out of the JSON."""
    scan, percent, filling = pool.get("scan_stats", {}), None, False
    if scan.get("function") == "RESILVER" and scan.get("state") == "SCANNING":
        percent = share(scan.get("issued"), amount(scan.get("to_examine")) - amount(scan.get("skipped")))
        filling = is_filled(amount(vdev.get("scan_processed")) > 0, above, spread)
    errors = [(vdev.get(what.replace(" ", "_") + "s", 0), what) for what in ERRORS]
    reason, word = str(vdev.get("aux") or ""), vdev["state"]
    reason = REASONS.get(reason, reason.lower().replace("_", " "))
    state, why = of_zfs(word, reason, errors, filling, amount(vdev.get("resilver_deferred")) > 0)
    return member(
        "zfs " + pool["name"], " / ".join([pool["name"]] + ([kind] if kind else above[:1])), path_of(vdev), state, why,
        percent if filling else None, word in OPEN, word in LOST or reason in STRANGE or bool(vdev.get("was")), str(vdev.get("guid", "")))


def of_text(text: str) -> dict:
    """From "zpool status -P"."""
    pools, members, checks = {}, [], {}
    for part in re.split(r"^ *pool: ", text, flags=re.M)[1:]:
        pool = part.split("\n", 1)[0].strip()
        pools["zfs " + pool] = None
        before, _, table = part.partition("config:")
        ended, broken = SCRUB.search(before), DAMAGED.search(table)
        checks["zfs " + pool] = dict(scrubbed(
            "scan: scrub in progress since" in before, ended and ended.group(2), ended and ended.group(1), broken and (broken.group(2) or 0)), name=pool)
        percents = {top: float(percent) for top, percent in SCAN.findall(before)}
        rows, kind = [], ""
        for line in table.split("\nerrors:")[0].split("\n"):
            title, row = re.fullmatch(r"\t(\w+)", line.rstrip()), ROW.fullmatch(line.rstrip())
            if title:
                kind = title.group(1)
            elif row:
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
            if word == AT_WORK or not path:  # The headings of the table have no path.
                continue
            errors = list(zip(row.group(4, 5, 6), ERRORS))
            reason = next((note for note in notes if not note.startswith(("(", "was ", "block size"))), "")
            word = "CANT_OPEN" if word == "FAULTED" and was else word  # So it is called where the path leads to somebody else's data.
            filling = is_filled("(resilvering)" in notes, above, spread)
            state, why = of_zfs(word, reason, errors, filling, "(awaiting resilver)" in notes)
            members.append(member(
                "zfs " + pool, " / ".join([pool] + ([kind] if kind else above[:1])), path, state, why,
                percents.get(above[0] if above else "", percents.get("")) if filling else None,
                word in OPEN, word in LOST or reason in STRANGE or bool(was), row.group(2) if was else ""))
    return {"pools": pools, "members": members, "checks": checks}


# An array that did not start, because it has too few disks. It cannot say which ones it misses, and not even which ones it has.
STUCK = "stuck"


def md(server: Server) -> dict:
    """Linux RAID. Every array says whether it misses a disk, but not which one."""
    pools, members, short, checks = {}, [], {}, {}
    for name in server.names("/sys/block"):
        about = "/sys/block/" + name + "/md/"
        level, state = server.word(about + "level"), server.word(about + "array_state")
        # The container around a RAID made by the board never runs, but it misses nothing. The array inside calls it external:/md127/0.
        if state == "inactive" and not re.match(r"external:\w", server.word(about + "metadata_version")):
            pools["md " + name] = STUCK
        if not level or state in ("clear", "inactive"):  # Such an array lists all of its disks as spares.
            continue
        pools["md " + name] = not server.number(about + "degraded") and state != "broken"
        if not pools["md " + name]:
            short["md " + name] = {"name": name + " / " + level, "missing": server.number(about + "degraded") or 1}
        if server.there(about + "sync_action"):  # What has no second copy of anything cannot be checked.
            last, differs = server.word(about + "last_sync_action"), server.number(about + "mismatch_cnt")
            checks["md " + name] = {
                "name": name + " / " + level, "running": server.word(about + "sync_action") in ("check", "repair"), "last": last,
                # Two copies that differ are nothing special: Linux may write the same memory twice while it changes. And after a crash some always do.
                "differs": differs or 0 if last in ("check", "repair") and level in ("raid4", "raid5", "raid6") else 0}
        done = re.fullmatch(r"(\d+) / (\d+)", server.word(about + "sync_completed"))
        percent = share(*done.groups()) if done else None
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
            members.append(member(
                "md " + name, name + " / " + level, "/dev/" + entry[4:], state, why, percent if state == "rebuild" else None, state != "failed"))
    return {"pools": pools, "members": members, "short": short, "checks": checks}


def mounts(server: Server) -> dict:
    """File systems. Linux keeps such a line also when the disk under it is gone."""
    found = {}
    for line in server.read("/proc/mounts").splitlines():
        device, folder, kind = (line.split(" ") + ["", ""])[:3]
        # Everybody may mount something with FUSE, and writes there whatever he likes in place of the device.
        if device.startswith("/dev/") and kind.partition(".")[0] != "fuse":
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
    "UBad": ("failed", "unconfigured bad"), "UBUnsp": ("failed", "unconfigured bad"), "Offln": ("failed", "offline"), "Failed": ("failed", "failed"),
    "Msng": ("failed", "missing"), "Unusbl": ("failed", "unusable"),
    "UGUnsp": ("warn", "unsupported"), "UConfUnsp": ("warn", "unsupported"),
}
# How a volume is that runs without a disk, or that has lost too many.
RAID_SHORT = {"Dgrd", "Pdgd", "OfLn"}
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
# Its volumes that miss a disk. While one grows or is checked it says something else.
HPE_SHORT = re.compile("Interim Recovery|Failed|Ready for (Recovery|Rebuild)")


def raid_box(name: str, bay: str = "", room: int = 0, model: str = "", number: int = None, first: int = 0, inside: bool = None) -> dict:
    """Bays that a RAID controller knows. `bay`: how it calls them, with {} for the number. `number` is what it calls the enclosure
    itself, and `first` the number of the first bay."""
    return {
        "name": name, "bay": bay, "room": room, "vendor": "", "model": model, "number": number, "first": first, "inside": inside, "drives": []}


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
            if len(mine) == 1 and isinstance(one, dict):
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
    """What perccli or storcli say about every controller, and False where they got no answer from it. None when it cannot be read."""
    found = {}
    try:
        for part in json.loads(text)["Controllers"]:
            about, answer = part["Command Status"], part.get("Response Data")
            if "Controller" in about:  # Without it, they say that there is none at all.
                failed = about.get("Status") == "Failure" and not any(rows(answer, "EID:Slt"))
                found[str(about["Controller"])] = False if failed else answer
    except (ValueError, KeyError, TypeError, AttributeError):
        return None
    return found


def lsi(server: Server, program: str, until: float):
    """From perccli, storcli and their successors: number of a controller -> what it says, or False when they got no answer from it.
    The older ones leave a log behind unless they are told not to."""
    newer = program.endswith("2")

    def ask(where: str, *what: str):
        command = [program, where, "show"] + list(what) + ["J"] + ([] if newer else ["nolog"])
        return answers_of(server.ask(command, max(1, until - time.monotonic())))

    said = ask("/call", *([] if newer else ["all"]))
    if said is None:
        return False
    drives = [(number, drive_name(number, row), row) for number, answer in said.items() for row in rows(answer, "EID:Slt", "State")]
    about, percents = {}, {}
    for where, wanted in (("/call/eall/sall", True), ("/call/sall", False)):  # Some are connected without any enclosure.
        mine = {number for number, name, _ in drives if ("/e" in name) is wanted}
        if mine:
            answer = ask(where, "all")
            if answer is None:
                return False
            for number, part in answer.items():
                facts(part, number, about)
            # Without their serial numbers, these would look like other disks.
            said.update({number: False for number in mine if not answer.get(number)})
    words = " ".join("{} {}".format(row["State"], row.get("Status")) for _, _, row in drives).lower()
    for word, what in (("rbld|rebuild", "rebuild"), ("cpybck|copyback", "copyback")):
        if re.search(word, words):
            for row in rows(ask("/call/eall/sall", what), "Drive-ID", "Progress%"):
                if isinstance(row["Progress%"], (int, float)):
                    percents[row["Drive-ID"]] = row["Progress%"]
    return {number: False if answer is False else lsi_controller(number, answer, about, percents) for number, answer in said.items()}


def lsi_controller(number: str, answer: dict, about: dict, percents: dict) -> dict:
    name, kinds, volumes, pools, short = "raid" + number, {}, {}, {}, {}
    for row in rows(answer, "DG/VD", "TYPE", "State"):
        group, _, volume = str(row["DG/VD"]).partition("/")
        pool = "raid {} DG{}".format(name, group)
        kinds[group] = str(row["TYPE"])
        volumes.setdefault(group, []).append(volume)
        pools[pool] = pools.get(pool, True) and row["State"] == "Optl"
        if row["State"] in RAID_SHORT:
            short[pool] = {"name": "DG{} / {}".format(group, kinds[group]), "missing": 1}
    card = re.fullmatch(r"(\w\w):(\w\w):(\w\w):0?([0-7])", next((str(row["PCI Address"]) for row in rows(answer, "PCI Address")), ""))
    card = "00{}:{}:{}.{}".format(*card.groups()).lower() if card else ""
    boxes = {str(row["EID"]): raid_box(
        "{}-{}".format(name, row["EID"]), "/c{}/e{}/s{{}}".format(number, row["EID"]), integer(str(row["Slots"])) or 0,
        clean(str(row.get("ProdID", ""))), integer(str(row["EID"])),
    ) for row in rows(answer, "EID", "Slots")}
    drives = list(rows(answer, "EID:Slt", "State"))
    members = collections.Counter(str(row.get("DG", "-")) for row in drives)
    for row in drives:
        eid, _, slot = (part.strip() for part in str(row["EID:Slt"]).partition(":"))
        box = boxes.setdefault(eid, raid_box(name + ("-" + eid if eid else ""), number=integer(eid)))
        if not slot.isdecimal():
            continue
        place, group = drive_name(number, row), str(row.get("DG", "-"))
        pool = "raid {} DG{}".format(name, group) if group.isdecimal() else ""
        alone = members[group] == 1 and kinds.get(group) == "RAID0" and pools[pool]  # A volume that misses a disk rests on more than this one.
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
            "model": clean(str(row.get("Model", ""))),
            "size": size_of(told(more, "raw size") or str(row.get("Size", ""))),
            "pool": pool, "group": " / ".join(["DG" + group] + ([kinds[group]] if group in kinds else [])) if pool else "",
            "volumes": ["{} {}".format(card, volume) for volume in volumes[group]] if alone else [],
        })
    return {
        "card": card, "boxes": list(boxes.values()), "pools": pools, "short": short,
        "volumes": ["{} {}".format(card, volume) for some in volumes.values() for volume in some]}


def hpe(server: Server, program: str, until: float):
    """From ssacli, the tool for the Smart Array controllers of HPE: number of a controller -> what it says."""
    text = server.ask([program, "ctrl", "all", "show", "config", "detail"], max(1, until - time.monotonic()))
    if text is None:
        return False
    found, levels, volumes, blocks = {}, {}, {}, hpe_blocks(text)
    for block in blocks:
        pool, kind = "raid raid{controller} {array}".format(**block), block["kind"]
        if kind == "controller":
            card = block.get("PCI Address (Domain:Bus:Device.Function)", "").lower()
            found[block["controller"]] = {"card": card, "boxes": {}, "pools": {}, "volumes": [], "short": {}}
        elif kind == "cage":
            hpe_box(found, block, *block["name"])["room"] += integer(block.get("Drive Bays", "")) or 0
        elif kind == "other" and "Port" in block and "Box" in block:
            hpe_box(found, block, block["Port"], block["Box"]).update(vendor=block.get("Vendor ID", ""), model=clean(block.get("Model", "")))
        elif kind == "volume":
            pools, wwn = found[block["controller"]]["pools"], re.findall(r"^\w{16,}$", block.get("Unique Identifier", "").lower())
            pools[pool] = pools.get(pool, True) and block.get("Status") == "OK"
            levels[pool] = block.get("Fault Tolerance", "?")
            if HPE_SHORT.match(block.get("Status", "")):
                found[block["controller"]]["short"][pool] = {"name": "Array {} / RAID {}".format(block["array"], levels[pool]), "missing": 1}
            volumes.setdefault(pool, []).extend(wwn)
            found[block["controller"]]["volumes"] += wwn
    drives = [block for block in blocks if block["kind"] == "drive"]
    members = collections.Counter((block["controller"], block["array"]) for block in drives)
    for block in drives:
        port, cage, slot = block["name"]
        box, pool = hpe_box(found, block, port, cage), "raid raid{controller} {array}".format(**block)
        alone = members[block["controller"], block["array"]] == 1 and levels.get(pool) == "0" and found[block["controller"]]["pools"][pool]
        status = block.get("Status", "")
        percent = re.search(r"([\d.]+)%", status)
        box["drives"].append({
            "slot": int(slot), "bay": ":".join(block["name"]), "said": [hpe_word(status, block.get("Drive Type", ""))],
            "percent": float(percent.group(1)) if percent else None, "heat": integer(block.get("Current Temperature (C)", "")),
            "serial": block.get("Serial Number", ""), "wwn": block.get("WWID", ""),
            "model": clean(block.get("Model", "")), "size": size_of(block.get("Size", ""), 1000), "pool": pool if block["array"] else "",
            "group": " / RAID ".join(["Array " + block["array"]] + ([levels[pool]] if pool in levels else [])) if block["array"] else "",
            "volumes": volumes[pool] if alone else [],
        })
    return {number: dict(one, boxes=list(one["boxes"].values())) for number, one in found.items()}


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
        elif found:
            name, _, value = line.strip().partition(": ")
            found[-1].setdefault(name, value.strip())
    return found


def hpe_box(found: dict, block: dict, port: str, cage: str) -> dict:
    """The cage of a disk. Inside the server two ports share one: 1I has the bays 1 to 4 of box 1, and 2I the bays 5 to 8."""
    inside = port.endswith("I")
    name = "raid{}-{}".format(block["controller"], cage if inside else port + "-" + cage)
    return found[block["controller"]]["boxes"].setdefault(name, raid_box(name, first=1, inside=inside))


# Tools of RAID controllers in the order in which they are tried, and the Linux drivers of their controllers. Those in one line show the
# same controllers.
TOOLS = {
    "raid": (("perccli64", "storcli64"), lsi, ("megaraid_sas",)), "raid of the newest kind": (("perccli2", "storcli2"), lsi, ("mpi3mr",)),
    "raid of HPE": (("ssacli",), hpe, ("hpsa", "smartpqi")),
}


def raid(server: Server, names: tuple, reader, drivers: tuple):
    """What the tool of a RAID controller says about every controller. None where there is none, and False when it does not answer, or when
    it finds no controller although Linux does."""
    until, answer, told = time.monotonic() + RAID, None, set()
    hosts = [host for host in server.names("/sys/class/scsi_host") if driver_of(server, host[4:]) in drivers]
    cards = {card_of(server.real("/sys/class/scsi_host/" + host)) for host in hosts} - {""}
    for name in names:
        program = server.program(name)
        if not program:
            continue
        said = reader(server, program, until)
        if not told:
            answer = said
        else:  # The tool of one maker may not know the cards of another one, and both begin to count at 0.
            others = {one["card"]: one for one in (said or {}).values() if one and one["card"] in more}
            answer = dict(answer, **dict({card: False for card in sorted(more)}, **others))
        if answer is False:
            break
        told = {one["card"] for one in answer.values() if one and one["boxes"]}
        more = cards - told
        if any(one is False for one in answer.values()):  # It may be a card that the next tool knows as well, so that one is not asked. What it said about its own cards the last time goes on.
            answer = dict(answer, **{card: False for card in sorted(more) if card not in answer})
            break
        if told and (not more or "" in told):
            break
    if answer == {} and hosts:
        return False
    return answer and {number: one and dict(one, drivers=drivers) for number, one in answer.items()}


def set_apart(answer: dict, pools: dict) -> dict:
    """Two tools can call their arrays the same. Then those of the second one get another name."""
    names = {pool: pool for pool in list(answer["pools"]) + [drive["pool"] for box in answer["boxes"] for drive in box["drives"] if drive["pool"]]}
    for pool in names:
        while names[pool] in pools:
            names[pool] += "+"
    boxes = [dict(box, drives=[dict(drive, pool=names.get(drive["pool"], "")) for drive in box["drives"]]) for box in answer["boxes"]]
    return dict(answer, boxes=boxes, **{key: {names.get(pool, pool): value for pool, value in answer.get(key, {}).items()} for key in ("pools", "short")})


def is_behind(box: Box, answer: dict) -> bool:
    """Does this enclosure belong to the RAID controller that gave this answer?"""
    return speaks_for(answer, box.driver, box.card)


def speaks_for(answer: dict, driver: str, card: str) -> bool:
    return driver in answer["drivers"] and answer["card"] in ("", card)


def volumes_of_cards(server: Server):
    """Every volume that a card in this server made of its disks: card, driver, vendor, model, what Linux calls it, and the number of the
    host. Linux does not show the disks themselves."""
    for name in sorted(server.names("/sys/block"), key=lambda name: (len(name), name)):
        about = "/sys/block/" + name + "/device/"
        way = server.real(about)
        place = re.search(r"/host(\d+)/.*/\d+:(\d+):\d+:\d+$", way)
        if not place or not re.fullmatch(r"sd[a-z]+", name) or is_lent(server, *place.groups(), about, way) or is_a_disk(server, name, about, way):
            continue
        host, channel = place.groups()
        driver, vendor, model = driver_of(server, host), server.word(about + "vendor"), server.word(about + "model")
        made = is_a_volume(server, driver, int(channel), name, about)
        # An older driver of a RAID card does not say it, but then the name did. At any other card nobody knows what such a name means.
        if made or (made is None and driver in RAID_DRIVERS) or (re.search(r"/ata\d+/", way) and TO_START_FROM.search(model)):
            yield card_of(way), driver, vendor, model, name, host
    for name in server.names("/sys/class/nvme"):
        about = "/sys/class/nvme/" + name + "/"
        if two_in_one(server, about):
            yield server.word(about + "address"), "nvme", "", server.word(about + "model"), name, ""


def hidden_by(server: Server, answers: list, before: list, disks: dict, now: float) -> list:
    """The cards whose disks nobody can see from this server: Linux only shows the volumes, and no tool tells about the disks. When one of
    them breaks, nobody would hear of it. `answers`: what the tools say about each controller by now. `before`: what came out the last time."""
    def is_told(card, driver):
        """Does a tool tell about the disks of this card? A volume has some, so an answer without any of them does not count."""
        return any(
            answer["card"] == card if answer["card"] and card else driver in answer["drivers"]
            for answer in answers if any(box["drives"] for box in answer["boxes"]))

    def kind_of(card):
        """What is at this address. Whoever puts a card in or takes one out can shift the addresses of all others, and then it is another device."""
        return [server.word("/sys/bus/pci/devices/" + card + "/" + what) for what in ("vendor", "device", "subsystem_vendor", "subsystem_device")]

    found, shown = {}, collections.Counter(disk.place.partition(" ")[0] for disk in disks.values())
    for card, driver, vendor, model, name, host in volumes_of_cards(server):
        if not is_told(card, driver):
            found.setdefault(card, {
                "card": card, "name": name_of_card(server, host, vendor, model), "volumes": [], "driver": driver, "vendor": vendor, "seen": now,
                "kind": kind_of(card), "disks": shown[card]})["volumes"].append(name)
    for old in before:
        # When the last volume of a card breaks, some drivers take it away. The card is still there, and nobody knows more about its disks than
        # before. It is another matter when Linux shows more disks at it now: somebody has given up the volume. And whoever does not make a new
        # one for a month does not need the card. Right after a start the clock can be years behind, and that is no month.
        card = old["card"]
        if (card not in found and now - old.get("seen", 0) < 30 * DAY and shown[card] <= old["disks"] and server.there("/sys/bus/pci/devices/" + card)
                and old.get("kind") == kind_of(card) and not is_told(card, old["driver"])):
            found[card] = dict(old, volumes=[])
    for one in found.values():
        one["tool"], one["why"] = tool_for(server, one["driver"], one["vendor"])
    return list(found.values())


def tool_for(server: Server, driver: str, vendor: str) -> tuple:
    """The tool that knows the disks of such a card, and why nobody has heard from it. The one of Dell may not know the cards of other makers."""
    names = next((names for names, _, drivers in TOOLS.values() if driver in drivers), ())
    if not names or (driver == "smartpqi" and not re.match("HP", vendor, re.I)):
        return "", "no tool"  # Others sell the controller of HPE too, and its tool does not know theirs.
    tool = names[0 if re.match("DELL", vendor, re.I) else -1]
    return re.sub("64$", "", tool), "silent" if server.program(tool) else "missing"


def name_of_card(server: Server, host: str, vendor: str, model: str) -> str:
    """What the card calls itself. Where it says nothing, its volumes are called like it, or they only say that they are volumes."""
    about = "/sys/class/scsi_host/host" + host + "/"
    itself = server.word(about + "model") or server.word(about + "board_name") if host else ""
    if itself:
        return itself
    for address in server.names("/sys/class/scsi_device") if host else ():
        about = "/sys/class/scsi_device/" + address + "/device/"
        if address.partition(":")[0] == host and server.word(about + "type") == "12":  # The controller itself.
            return server.word(about + "model")
    if re.search("volume|virtual disk", model, re.I):
        return (vendor + " RAID").strip()
    return re.sub(r"\s+(VD|DISK)$|-VOL#\d+$", "", model).replace("DELLBOSS", "Dell BOSS")


def about_hidden(one: dict) -> str:
    """For a person at this server. Whether its board management tells about these disks is something that only D-aquila knows."""
    shows = "only shows {} of {}".format(", ".join(one["volumes"]), one["name"]) if one["volumes"] else "does not show any volume of {} any more".format(one["name"])
    words = "Linux {}, and this program cannot see the disks behind it. ".format(shows)
    if one["why"] == "silent":
        words += "Its tool {} is there, but does not tell about them. ".format(one["tool"])
    elif one["tool"]:
        words += "Install its tool {}. ".format(one["tool"])
    return words + "Unless D-aquila has the account of the board management (BMC) of this server, nobody will notice when one of them breaks."


def join_raid(boxes: list, answer: dict, silent: str, disks: dict, before: dict, known: dict) -> None:
    """Add what a RAID controller says to the bays. Many of its disks appear here for the first time. `before` and `known`: the bays and
    the boxes that are remembered."""
    places, found, made = {bay.disk.key: bay for box in boxes for bay in box.bays.values() if bay.disk}, [], False
    for one in answer["boxes"]:
        mine = {drive["slot"]: linux_disk(drive, disks) for drive in one["drives"]}
        box, shift = box_of_raid(one, answer, mine, boxes, before)
        if box is None:
            if not mine and one["name"] not in known:
                continue  # Many controllers list places for enclosures that nobody has.
            box, made = new_box(one, boxes, known), True
        found.append(box)
        for drive in one["drives"]:
            disk = mine[drive["slot"]]
            bay = places.get(disk.key) if disk else None
            bay = bay or box.bays.setdefault(drive["slot"] + shift, Bay(drive["bay"]))
            if bay.disk and bay.disk is not disk:
                continue  # Another disk is there by now, or the tool has listed this one before: a spare for two arrays stands in both.
            bay.disk = disk or Disk([], drive["serial"], drive["wwn"], drive["model"], drive["size"], otherwise=drive["bay"])
            bay.disk.volumes = list(drive["volumes"])
            bay.there, bay.name = True, bay.name or drive["bay"]
            bay.said += [doubtful(state, why, "the tool of the RAID controller", silent) for state, why in drive["said"]]
            bay.pools += [drive["pool"]] if drive["pool"] else []
            bay.groups += [drive["group"]] if drive["group"] else []
            bay.percent, bay.heat = drive["percent"], drive["heat"]
    for box in [box for box in boxes if answer["boxes"] and is_behind(box, answer) and not box.disks()]:
        # Its last disk may be dead. But some controllers only pretend to have an enclosure, and some show it here under another number
        # than their tool: then it is one of the new boxes once more.
        once_more = made and box not in found
        if once_more or not (box.id in known or any(bay.there for bay in box.bays.values())):
            boxes.remove(box)


def linux_disk(drive: dict, disks: dict):
    """The same disk as Linux sees it, if it does. A tool may print only the beginning of a long serial number."""
    for disk in disks.values():
        if (len(drive["serial"]) >= 8 and disk.serial.startswith(drive["serial"])) or (drive["wwn"] and drive["wwn"].lower() == disk.wwn.lower()):
            return disk
    return None


def on_volumes(server: Server, boxes: list, answered: list, called: dict) -> tuple:
    """What Linux calls a volume -> the disk, where a RAID controller made it of this disk alone. Then everything that ZFS, md or a file
    system says about the volume is said about the disk. Also what Linux calls a volume that is not in the list of the controller, or
    has another number there -> the disks that it may be."""
    found, maybe, made_of = {}, {}, {volume: disk for box in boxes for disk in box.disks() for volume in disk.volumes}
    for name in sorted(set(server.names("/sys/block")) - set(called)) if made_of else ():
        about = "/sys/block/" + name + "/device/"
        way, wwn = server.real(about), server.word(about + "wwid").partition(".")[2].lower()
        place = re.search(r"/host(\d+)/.*/\d+:(\d+):(\d+):\d+$", way)
        driver, card = driver_of(server, place.group(1)) if place else "", card_of(way)
        listed = [volume for answer in answered if driver in answer["drivers"] and answer["card"] in ("", card) for volume in answer["volumes"]]
        if not listed:
            continue
        # The tools of HPE print the number of the volume that Linux knows. Those of the others count the volumes, and their driver shows 128
        # of them on each of the channels behind the disks. The newest driver has them on another channel, and nobody told in which order.
        channel, target = int(place.group(2)), int(place.group(3))
        number = "{} {}".format(card, channel % 2 * 128 + target) if channel > 1 else ""
        disk = made_of.get(wwn) or made_of.get(number)
        if disk:
            found[name] = disk
            disk.volumes += [wwn] if wwn else []
        elif wwn not in listed and number not in listed:
            maybe[name] = [made_of[volume] for volume in listed if volume in made_of]
    return found, {name: [disk for disk in some if disk not in found.values()] for name, some in maybe.items()}


def box_of_raid(one: dict, answer: dict, mine: dict, boxes: list, before: dict) -> tuple:
    """The box that an enclosure showed already, and by how much its numbers differ from those of the controller."""
    seen = collections.Counter(
        (place, number - slot) for place, box in enumerate(boxes) for number, bay in box.bays.items()
        for slot, disk in mine.items() if disk and bay.disk is disk)
    if seen:
        (place, shift), _ = seen.most_common(1)[0]
        return boxes[place], shift
    for box in boxes:
        if is_behind(box, answer) and box.number == one["number"]:
            return box, shift_of(one["drives"], box, again(box, before.get(box.id, {})))
    return None, 0


def shift_of(drives: list, box: Box, olds: dict) -> int:
    """By how much an enclosure and its controller count differently, where Linux sees none of the disks. When the disk in the first bay or
    in the last one is not listed any more, the others fit in two ways. Then it counts where they were the last time."""
    there = {number: bay.there for number, bay in box.bays.items()}
    last = {old["key"]: number for number, old in olds.items()}

    def wrong(shift: int) -> tuple:
        places = {drive["slot"] + shift: last.get(key_of(drive["serial"], drive["wwn"], drive["bay"])) for drive in drives}
        return (
            sum(place not in there for place in places), -sum(place == old for place, old in places.items()),
            sum(there.get(place) is False for place in places), -sum(there.get(place) is True for place in places))

    return min((0, 1, -1), key=wrong)


def new_box(one: dict, boxes: list, known: dict) -> Box:
    name, numbers = one["name"], {drive["slot"] for drive in one["drives"]}
    while any(name in box.names for box in boxes):
        name += "+"
    # The disk with the highest number shows that somebody counts from 1. It may be gone by now.
    since_one = one["room"] in numbers - {0} or (0 not in numbers and known.get(name, {}).get("first") == 1)
    first = 1 if since_one else one["first"]
    numbers.update(range(first, first + one["room"]))
    inside = is_inside(one["model"], len(numbers)) if one["inside"] is None else one["inside"]
    box = Box(name, one["vendor"], one["model"], inside, bool(one["room"]))
    box.first, box.bays = first, {number: Bay(one["bay"].format(number), False) for number in numbers}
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


def is_flash(server: Server, disk: Disk) -> bool:
    """An SSD, as far as Linux knows it. What it knows of a volume of a RAID card says nothing about the disks behind it."""
    return any(name.startswith("nvme") or server.word("/sys/block/" + name + "/queue/rotational") == "0" for name in disk.names)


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
            # NVMe disks say with the rest how worn they are. The others have a page of its own for it.
            page = ["-l", "ssd"] if is_flash(server, disk) and not name.startswith("nvme") else []
            answer = of_smartctl(server.ask([smartctl, "-n", "standby", "-j", "-H", "-A"] + page + ["/dev/" + name], HEALTH))
        else:
            continue
        known[disk.key] = dict(last, asked=now, **answer)


def used_up(*said) -> dict:
    """How much of its life an SSD has used, in percent of what its maker promises. It may go on beyond 100, and 255 stands for everything above 254."""
    known = [int(str(one)) for one in said if re.fullmatch(r"\d{1,3}", str(one)) and int(str(one)) < 256]
    return {"worn": known[0]} if known else {}


def in_the_statistics(said: dict):
    """The same from the statistics of a SATA disk, as smartctl wrote it before it had a word for all kinds of disks."""
    pages = said.get("ata_device_statistics", {}).get("pages", [])
    return next((one.get("value") for page in pages for one in page.get("table", []) if one.get("name") == "Percentage Used Endurance Indicator"), None)


def of_smartctl(text: str) -> dict:
    """From "smartctl -j": what is wrong and the degrees, as far as it says so."""
    try:
        said = json.loads(text)
        passed, code, heat = said.get("smart_status", {}).get("passed"), said["smartctl"]["exit_status"], said.get("temperature", {}).get("current")
    except (ValueError, KeyError, TypeError, AttributeError):
        return {}
    found = {} if heat is None else {"heat": heat}
    if passed is not None:
        found["said"] = [("warn", "predicted failure")] if passed is False else [("warn", "one of its SMART values is below its limit")] if code & 16 else []
    if "nvme_smart_health_information_log" in said:
        found["said"] = found.get("said", []) + nvme_trouble(said["nvme_smart_health_information_log"])
    try:
        found.update(used_up(
            said.get("nvme_smart_health_information_log", {}).get("percentage_used"), said.get("endurance_used", {}).get("current_percent"),
            said.get("scsi_percentage_used_endurance_indicator"), in_the_statistics(said)))
    except (TypeError, AttributeError):  # The next version says it in another way. The rest is worth more.
        pass
    return found


def of_nvme(text: str) -> dict:
    """From "nvme smart-log -o json"."""
    try:
        said = json.loads(text)
        return {"said": nvme_trouble(said), "heat": said["temperature"] - 273, **used_up(said.get("percent_used"), said.get("percentage_used"))}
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
        if answer is False and name in self.before:
            last = self.after[name] = self.before[name]
            return last["answer"], "" if 0 <= now - last["when"] < patience else moment(last["when"])
        if answer is not None:
            self.after[name] = {"when": now, "answer": answer}
        return answer, ""

    def of_each(self, name: str, answer, now: float, patience: float) -> dict:
        """The same for a tool that speaks for several controllers: number of a controller -> what `of` says about it."""
        name += " #"
        numbers = [known[len(name):] for known in self.before if known.startswith(name)] if answer is False else list(answer or [])
        return {number: self.of(name + number, answer and answer[number], now, patience) for number in numbers}


def leads_to(path: str, link: str) -> bool:
    """Is this the disk itself or one of its partitions? After a name that ends in a digit, something stands before the number."""
    return path == link or bool(re.fullmatch(re.escape(link) + (r"(-part|p)\d+" if link[-1:].isdigit() else r"(-part|p)?\d+"), path))


def is_named_after(path: str, serial: str, wwns: list) -> bool:
    """Does the path contain a number of this disk, as those in /dev/disk/by-id do? Then it never leads to another one."""
    # udev replaces odd signs. A short serial number may be a part of a longer one.
    word = r"(?<![0-9A-Za-z])" + re.escape(re.sub(r"[^\w#+.:=@-]", "_", serial)) + r"(?![0-9A-Za-z])"
    return any(len(wwn) >= 16 and wwn in path for wwn in wwns) or (len(serial.strip("0 ")) > 3 and bool(re.search(word, path)))


def whose(path: str, gone: list) -> str:
    """The key of the disk that had this path, out of those that are gone. "" when nobody remembers it."""
    return next((old["key"] for old in gone if is_named_after(path, old["serial"], old["wwns"]) or any(leads_to(path, link) for link in old["links"])), "")


def use(server: Server, members: list, who: str, silent: str, called: dict, bays: dict, memory: dict, missed: dict) -> dict:
    """Add to the bays what the pools say about their disks.

    The memory knows which disk was meant by a path or a number of a pool, its owner. A path alone is not enough: after a change of disks,
    /dev/sdc is another one, and the pool still misses the old one. What is missed goes into `missed`: a disk, or a path when nobody
    knows whose it was -> what the pool says about it. Comes back with the owners for the next time."""
    owners, gone = memory.get("owners", {}), [old for olds in memory.get("bays", {}).values() for old in olds.values() if old["key"] not in bays]
    owned, taken = {}, set()  # What belongs to those that work: their paths, and the disks themselves.
    for one in sorted(members, key=lambda one: not one["works"]):  # So they have to come first.
        names, place = [one["pool"] + " " + name for name in (one["guid"], one["path"]) if name], server.real(one["path"])
        disk, free = disk_at(server, one["path"], called), not {place, names[-1]} & taken
        # A path that belongs to another disk today still tells something, unless the one that had it the last time is at work.
        key = next((owners[name] for name in names if name in owners and owners[name] not in taken), "")
        if len(disks_at(server, one["path"], called) - {None}) > 1:
            key = ""  # An array had a single disk for a while. It is not the owner of what rests on several.
        elif not key:  # This pool was never here before. Another server had it when the disk died.
            key = whose(one["path"], gone)
        if disk and (one["works"] or (free and not key)):
            if one["lost"] and not is_named_after(one["path"], disk.serial, disk.wwns):  # Nobody knows whether this disk is the lost one.
                bays[disk.key].said.append(("doubt", "{} misses the disk that had this name: {}".format(one["pool"].partition(" ")[2], one["why"])))
                continue
            key = disk.key
        if one["works"] and disk:  # A pool may still believe in a disk that is gone.
            taken.update((place, names[-1], key))
        for name in names:
            owned.setdefault(name, key)
        if key in bays:
            bay = bays[key]
            state, why = doubtful(one["state"], one["why"], who, silent)
            bay.said.append((state, why))
            bay.pools.append(one["pool"])
            bay.groups.append(one["group"])
            if one["percent"] is not None:
                bay.percent = one["percent"]
            if state == "failed":
                bay.broke = [one["pool"], why]
        elif key or (free and one["state"] == "failed"):
            missed[key or one["path"]] = one
    return owned


def suspect(server: Server, members: list, who: str, silent: str, maybe: dict, bays: dict) -> None:
    """Where a pool has trouble with a volume, and nobody can tell which disk that is, none of those that it may be is surely fine."""
    text = "{} has trouble with a volume of the RAID controller, and nobody can tell which disk that is: {}"
    for one in members:
        under, (state, why) = below(server, os.path.basename(server.real(one["path"]))), doubtful(one["state"], one["why"], who, silent)
        if len(under) == 1 and state in ("failed", "warn", "doubt"):
            for disk in maybe.get(under.pop(), ()):
                bays[disk.key].said.append(("doubt", text.format(one["pool"].partition(" ")[2], why)))


def again(box: Box, olds: dict) -> dict:
    """What is remembered of the bays of a box, under the numbers that they have today. An enclosure may count in another way by now, but it
    calls its bays the same."""
    numbers = {bay.name: number for number, bay in box.bays.items() if box.whole and bay.name}
    return {numbers.get(old["bay"], int(slot)): old for slot, old in olds.items()}


def same_again(boxes: list, before: dict) -> None:
    """A disk that dies may forget its own number. In the same bay and of the same kind, it is still the same disk."""
    for box in boxes:
        olds = again(box, before.get(box.id, {}))
        for slot, bay in box.bays.items():
            disk, old = bay.disk, olds.get(slot)
            if disk and old and not disk.serial and old["serial"] and disk.model in ("", old["model"]):
                disk.key, disk.serial, disk.model = old["key"], old["serial"], old["model"]
                disk.sizes = {**dict.fromkeys(old["wwns"], 0), "": old["size"]}


def note(bay: Bay, old, pools: dict, now: float) -> dict:
    """What to remember of a disk that is there: which one it is, where it belongs, and when its trouble began."""
    # As long as nothing else uses the disk, it still belongs to a pool that is somewhere else, or that did not start.
    waits = bool(old) and set(bay.pools) <= set(old["pools"])
    away = [pool for pool in old["pools"] if pools.get(pool, STUCK) == STUCK] if waits else []
    broke = bay.broke or (old["broke"] if waits and old["broke"] and old["broke"][0] not in bay.pools else None)
    if broke and not bay.broke:
        pool, why = broke[0].partition(" ")[2], broke[1]
        if broke[0] in pools:  # It goes on without the disk. That does not repair the disk.
            bay.said.append(("failed", "was thrown out of {}: {}".format(pool, why)))
        else:  # ZFS gives such a disk another chance when the pool comes back.
            bay.said.append(("doubt", "{} is not here any more, and it called this disk broken: {}".format(pool, why)))
    since = None
    if broke or bay.state()[0] == "failed":  # 0: nobody knows, because it was like this when it was seen for the first time.
        since = 0 if old is None else now if old["since"] is None else min(old["since"], now)
    return {
        "key": bay.disk.key, "serial": bay.disk.serial, "wwns": bay.disk.wwns, "model": bay.disk.model, "size": bay.disk.size,
        "device": " ".join(bay.disk.names), "bay": bay.name, "links": bay.disk.links, "pools": sorted(set(bay.pools + away)),
        "group": group_of(bay), "since": since, "gone": None, "missed": False, "broke": broke,
    }


def group_of(bay: Bay) -> str:
    """Where a disk belongs, in one line."""
    return ", ".join(dict.fromkeys(bay.groups))


def farewell(old: dict, feels: bool, wanted: dict, pools: dict, now: float):
    """What became of a disk that is not there any more: (state, why, what to remember). None when it can be forgotten.
    `wanted`: what a pool says that misses it."""
    record = dict(old, gone=min(old["gone"] or now, now), since=now if old["since"] is None else min(old["since"], now))
    age, why = now - record["gone"], "gone since " + moment(record["gone"])
    if wanted and wanted["group"] not in old["group"]:  # The pool was somewhere else when this disk died.
        record.update(pools=[wanted["pool"]], group=wanted["group"])
    listed = [pool for pool in record["pools"] if pool in pools]
    # Some pools miss a disk and cannot say which one. This one was part of such a pool. And what a pool said still counts when it did not
    # start again, or is somewhere else.
    record["missed"] = bool(wanted) or any(pools[pool] in (False, STUCK) for pool in listed) or (old["missed"] and not listed)
    if record["missed"] or feels:  # An enclosure may still feel a dead disk.
        return "failed", why, record
    if old["missed"]:
        # An administrator removed it from a ZFS pool as well: done. An array is also whole again when a hot spare took over, and then
        # nobody has changed the broken disk yet.
        if any(pool.startswith("zfs ") for pool in listed) or age > WEEK:
            return None
        return "failed", why, dict(record, missed=True)
    if age < DAY:
        return "warn", "taken out", record
    return ("empty", "", dict(record, pools=[])) if age < WEEK else None


def follow(old: dict, past: dict, here: dict, pools: dict, late: bool) -> dict:
    """Where nobody lists the pool any more that missed a disk, its other disks tell what became of it. As long as they do nothing else, it
    may come back. When most of them have new work, it is over, or it has another name since a restart. `late`: nobody waits any longer."""
    if any(pool in pools for pool in old["pools"]):
        return old
    mates = [(mate, here[key][0].bays[here[key][1]]) for key, mate in past.items() if key in here and set(mate["pools"]) & set(old["pools"])]
    work = [[one for one in zip(bay.pools, bay.groups) if one[0] not in mate["pools"]] for mate, bay in mates]
    if 2 * sum(map(bool, work)) <= len(work):
        return dict(old, missed=not late)
    names = collections.Counter(one for new in work for one in new if pools.get(one[0]) is False)
    if not names:
        return dict(old, missed=False)
    (pool, group), _ = names.most_common(1)[0]
    return dict(old, pools=[pool], group=group)


def old_box(name: str, olds: dict, about: dict, boxes: list, here: dict) -> tuple:
    """Where a remembered box is today, and what is remembered of its bays under the numbers that they have there."""
    box = next((box for box in boxes if name in box.names), None)
    if box:
        return box, again(box, olds)
    homes, shift = collections.Counter(
        (here[old["key"]][0].id, here[old["key"]][1] - int(slot)) for slot, old in olds.items() if old["key"] in here), 0
    if 2 * sum(homes.values()) > len(olds):  # Most of its disks are in another box: the same one, now that somebody else can tell more.
        (name, shift), _ = homes.most_common(1)[0]
        box = next(box for box in boxes if box.id == name) if len(homes) == 1 else None
    else:
        box = Box(name, about["vendor"], about["model"], about["inside"], about["whole"])
        box.names, box.first, box.room, box.lost = set(about["names"]), about["first"], about["room"], True
        boxes.append(box)
    return box, {int(slot) + shift: old for slot, old in olds.items()}


def compare(boxes: list, memory: dict, missed: dict, pools: dict, now: float, young: bool, blind: bool) -> dict:
    """Find the disks that are gone, and say what that means for their bays. Comes back with all there is to remember of the bays.
    `blind`: no tool of a RAID controller gave an answer."""
    before = memory.get("bays", {})
    past = {old["key"]: old for olds in before.values() for old in olds.values()}
    here = {bay.disk.key: (box, slot) for box in boxes for slot, bay in box.bays.items() if bay.disk}
    records = {box.id: {slot: note(bay, past.get(bay.disk.key), pools, now) for slot, bay in box.bays.items() if bay.disk} for box in boxes}
    for name, olds in before.items():
        box, olds = old_box(name, olds, memory.get("boxes", {}).get(name), boxes, here)
        names, newest = {bay.name for bay in box.bays.values()} if box else set(), max(old["gone"] or now for old in olds.values())
        for slot, old in olds.items() if box else ():
            bay, wanted, gone = box.bays.get(slot), missed.get(old["key"]), old["gone"] or now
            if old["key"] in here or (bay and bay.disk):
                continue  # It is somewhere else, or another one has its bay.
            if young and not old["gone"] and not wanted:
                last = "doubt", "the server has just started and has not found this disk yet", old
            elif blind and not old["device"]:  # Linux never saw this disk. Only such a tool could say that it is gone.
                last = ("doubt", NO_TOOL, dict(old, gone=gone)) if now - gone < WEEK else None
            else:
                if old["missed"] and not wanted:
                    # Somebody may have taken the whole box away, and not every file system is mounted again.
                    since = newest if box.lost else gone if all(pool.startswith("mount ") for pool in old["pools"]) else now
                    old = follow(old, past, here, pools, now - since >= WEEK)
                last = farewell(old, bool(bay and bay.there), wanted, pools, now)
            if last:
                state, why, record = last
                bay = box.bays.setdefault(slot, Bay())
                bay.name = bay.name or (old["bay"] if old["bay"] not in names else "")  # Another disk may be at its place.
                if state != "empty":
                    bay.said, bay.was = bay.said + [(state, why)], record
                records.setdefault(box.id, {})[slot] = record
    for box in boxes:
        not_alone(box, records.get(box.id, {}))
    return {name: {str(slot): record for slot, record in olds.items()} for name, olds in records.items() if olds}


def not_alone(box: Box, records: dict) -> None:
    """Many disks that fall at the same time are not all broken: a cable, a module or the power is. Nobody knows then which of them are fine."""
    times = [record["since"] for record in records.values() if record["since"]]
    limit, left = max(3, len(records) // 10), box.disks()
    for slot, record in records.items():
        bay, since = box.bays[slot], record["since"]
        state, why = bay.state()
        if not since or state not in ("failed", "warn"):
            continue
        others = sum(abs(other - since) < 150 for other in times) - 1  # Two runs may each have seen a part of it.
        if box.lost and box.whole and max(times) - since < 150:
            bay.said, bay.many = [("doubt", "the whole box is gone since " + moment(since))], True
        elif others >= limit or (others and not left):
            bay.said, bay.many = [("doubt", "{}, at the same time as {}".format(why, counted(others, "other")))], True


# ---------------------------------------------------------------------------
# One run
# ---------------------------------------------------------------------------


def look(server: Server, memory: dict, now: float) -> tuple:
    """Everything once. Comes back with the boxes, what to remember for the next time, and what a person may want to know."""
    try:
        memory = as_today(memory)
        asked = ask_all(server, memory, now)
        return judge(server, asked, without_volumes(server, memory, asked["disks"]), now)
    except Exception:  # Whatever is wrong with the memory must not stop every run from now on.
        if not memory:
            raise
        complain("starting anew, because what was remembered is of no use:\n" + traceback.format_exc())
        return judge(server, ask_all(server, {}, now), {}, now)


def as_today(memory: dict) -> dict:
    """What the first version remembered, with what it did not know yet. A disk that is gone must not be forgotten by an update: its alarm
    would end as if somebody had changed it."""
    if memory.get("version") != 1:
        return memory
    bays = {name: {slot: dict(old, wwns=[]) for slot, old in olds.items()} for name, olds in memory["bays"].items()}
    # A bay with the highest number is only there where somebody counts from 1.
    boxes = {name: dict(about, first=int(str(about["room"]) in bays.get(name, {}))) for name, about in memory["boxes"].items()}
    return dict(memory, version=2, bays=bays, boxes=boxes, asked=0)  # 0: it kept the words of the RAID controllers in another way.


def ask_all(server: Server, memory: dict, now: float) -> dict:
    """Ask everybody who may know something, all at the same time."""
    disks, ways, known = disks_of(server), enclosures(server), dict(memory.get("health", {}))
    asked, tools = memory.get("asked", 0), [name for names, _, _ in TOOLS.values() for name in names if server.program(name)]
    # Whoever installs a tool, because it was missing here, wants to see at once that this was all.
    due = not 0 <= now - asked < RAID_PAUSE or not set(tools) <= set(memory.get("tools", ()))
    jobs = {"zfs": lambda: zfs(server), "md": lambda: md(server), "mounts": lambda: mounts(server), "heats": lambda: heats(server)}
    jobs["health"] = lambda: health(server, disks, known, now)
    for way in ways:
        jobs["enclosure " + way["address"]] = lambda way=way: feel(server, way)
    for name, about in TOOLS.items() if due else ():
        jobs[name] = lambda about=about: raid(server, *about)
    found = at_once(jobs, WHOLE_RUN)
    return {"disks": disks, "ways": ways, "found": found, "health": dict(known), "asked": now if due else asked, "tools": tools}


def judge(server: Server, asked: dict, memory: dict, now: float) -> tuple:
    """Put together what everybody said, and compare it with the last time."""
    ways, found, words, notes = asked["ways"], asked["found"], Words(memory.get("words", {})), []
    called, known, before, places = names_of(asked["disks"]), memory.get("boxes", {}), memory.get("bays", {}), dict(memory.get("places", {}))
    for way in ways:
        way["felt"] = last_felt(words, "enclosure " + way["address"], found, len(way["bays"]), now)
        count_the_bays(way, next((old["first"] for old in known.values() if old["whole"] and way["id"] in titles(old["names"])), 0))
    boxes, pools, answered, heard, short = shelves(ways, called, [set(old["names"]) for old in known.values()]), {}, [], [], {}
    tell_apart(boxes, before, known)
    disks = {disk.key: disk for disk in called.values()}
    for name in TOOLS:
        for number, (answer, silent) in words.of_each(name, found.get(name, False), now, RAID_PATIENCE).items():
            if answer:
                answer = set_apart(answer, pools)
                join_raid(boxes, answer, silent, disks, before, known)
                pools.update(answer["pools"])
                answered.append(answer)
                heard += [] if silent else [answer]
                short.update(as_said(answer.get("short", {}), silent))
            elif ":" not in number:  # Of a card that only the second tool may know, hidden_by() tells.
                short["raid raid" + number] = {}
                notes.append("The tool of the RAID controller gets no answer from controller {}, so nobody knows the disks behind it.".format(number))
    hidden = hidden_by(server, heard, memory.get("hidden", []), asked["disks"], now)
    notes += [about_hidden(one) for one in hidden]
    volumes, maybe = on_volumes(server, boxes, answered, called)
    called.update(volumes)
    by_the_card(boxes, disks)
    the_rest(boxes, disks, places, before.get("inside", {}))
    for old in known.values():  # A shelf keeps its name when the module with this number is gone.
        same = [box for box in boxes if box.names & set(old["names"])]
        if len(same) == 1:
            same[0].names.update(old["names"])
    look_into(boxes, answered)
    same_again(boxes, before)

    bays, owners, missed, mute = {bay.disk.key: bay for box in boxes for bay in box.bays.values() if bay.disk}, {}, {}, []
    checks, quiet = {}, set()
    for name, who in (("zfs", "zpool"), ("md", "md"), ("mounts", "Linux")):
        answer, silent = words.of(name, found.get(name, False), now, PATIENCE)
        if answer:
            pools.update(answer["pools"])
            checks.update(answer.get("checks", {}))
            quiet.update([name] * bool(silent))
            short.update(as_said(answer.get("short") or not_at_work(answer["members"]), silent))
            owners.update(use(server, answer["members"], who, silent, called, bays, memory, missed))
            suspect(server, answer["members"], who, silent, maybe, bays)
        elif answer is False:
            mute.append(who + " does not answer, so nobody knows whether a pool has trouble with this disk")
            short[name] = {}
    for key, bay in bays.items():
        about, disk = asked["health"].get(key, {}), bay.disk
        # A disk that is a volume of its own may have other work, like one that Linux sees itself.
        idle = all(pool.startswith("raid ") for pool in bay.pools)
        bay.said += about.get("said", []) + [("doubt", why) for why in mute if idle and (disk.names or disk.volumes)]
        heats = [found.get("heats", {}).get(name) for name in disk.names + disk.devices] + [bay.heat, about.get("heat")]
        bay.heat = next((heat for heat in heats if heat is not None), None)
        bay.worn, bay.flash = about.get("worn"), is_flash(server, disk)

    age = server.word("/proc/uptime").partition(".")[0]
    records = compare(boxes, memory, missed, pools, now, int(age or YOUNG) < YOUNG, not answered)
    short = unexplained(short, boxes)
    # Some controllers only pretend to have an enclosure, and some boxes were taken away. Where nobody can say of a single bay whether
    # something is in it, there is nothing to show.
    boxes = [box for box in boxes if any(bay.disk or bay.was or bay.there is not None for bay in box.bays.values())]
    name_the_server(server, boxes)
    kept = {record["key"]: record for olds in records.values() for record in olds.values()}
    for name, key in memory.get("owners", {}).items():
        # A pool that is somewhere else may come back, as long as nothing else uses its disks.
        if key in kept and not any(name.startswith(pool + " ") for pool in pools):
            if kept[key]["gone"] or any(name.startswith(pool + " ") for pool in kept[key]["pools"]):
                owners.setdefault(name, key)
    for what, one in missed.items():
        if what.startswith("/dev/"):
            notes.append("A pool misses a disk, and nobody knows in which bay it was: " + what)
        elif what not in kept:
            notes.append("A pool still misses a disk, but its bay has another one by now: " + one["path"])
    about = {box.id: {
        "names": sorted(box.names), "vendor": box.vendor, "model": box.model, "inside": box.inside, "whole": box.whole, "first": box.first,
        "room": box.count} for box in boxes}
    return boxes, {
        "version": 2, "asked": asked["asked"], "tools": asked["tools"], "words": words.after, "owners": owners, "bays": records,
        "boxes": dict({name: known[name] for name in records if name in known}, **about),
        "places": {place: number for place, number in places.items() if str(number) in records.get("inside", {})},
        "health": {key: one for key, one in asked["health"].items() if now - one["asked"] < WEEK}, "short": short, "hidden": hidden,
        "checks": checked(memory.get("checks", {}), checks, quiet, now),
    }, notes


def checked(before: dict, said: dict, silent: set, now: float) -> dict:
    """What is known of the check of every pool, over the restarts of the server and over whatever ZFS did since then: of its last work only one line is left.

    `since`: when somebody first looked at this pool. `last`: when a check of it ended, or was at work. `mended`: when one found something, and how much.
    `slow`: one took so long that it was seen at work twice in a row, so nobody misses the next one. `silent`: the tools that say nothing now."""
    found = {}
    for pool, old in before.items():
        # A pool that went to another server may come back.
        if now - old["seen"] < CHECKS_KEPT:
            found[pool] = dict(old, here=False)
    for pool, one in said.items():
        old = before.get(pool, {})
        new = {"name": one["name"], "since": old.get("since", now), "seen": now, "here": True, "last": old.get("last"), "mended": old.get("mended"), "word": one.get("last", ""), "running": one["running"], "slow": old.get("slow", False)}
        if pool.split(" ")[0] in silent:
            found[pool] = dict(old or new, here=True, silent=True)
            continue
        new["damaged"] = one.get("damaged")
        if one["running"]:
            new.update(last=now, slow=new["slow"] or old.get("running", False))
        elif pool.startswith("md "):
            # Linux does not say when it was. A short one can begin and end between two looks.
            if "word" in old and new["word"] in ("check", "repair") and new["word"] != old["word"]:
                new["last"] = now
            if one["differs"]:
                if not new["mended"] or new["mended"]["when"] < (new["last"] or 0):
                    new["mended"] = {"when": now, "how": "differs", "much": one["differs"]}
            # Linux counts anew whenever a check begins or goes on, and a large array is checked in pieces, night by night. So a piece without a fault says nothing about the others.
            # D-aquila speaks of it for a week. By then this is only forgotten.
            elif new["mended"] and now - new["mended"]["when"] > 2 * WEEK:
                new["mended"] = None
        elif one["ended"]:
            new["last"] = one["ended"]
            new["mended"] = {"when": one["ended"], "how": "repaired", "much": one["mended"]} if one["mended"] else None
        found[pool] = new
    return found


def not_at_work(members: list) -> dict:
    """The ZFS pools that go on without some of their disks. A missing spare or cache takes nothing away from the data."""
    found = {}
    for one in members:
        if one["pool"].startswith("zfs ") and not one["works"] and one["state"] in ("failed", "warn") and not one["group"].endswith((" / spares", " / cache")):
            found.setdefault(one["pool"], set()).add(one["path"])  # A disk that takes its own place is listed twice.
    return {pool: {"name": pool[4:], "missing": len(paths)} for pool, paths in found.items()}


def as_said(short: dict, silent: str) -> dict:
    """When whoever said it is silent for too long, nobody knows whether these pools still miss a disk."""
    return {pool: {} if silent else about for pool, about in short.items()}


def unexplained(short: dict, boxes: list) -> dict:
    """The pools that miss more disks than bays tell of: pool -> its name and how many, or {} where nobody knows. The disk was gone before
    anybody looked, or this server forgets everything when it is switched off. Without this, all bays look fine and nobody would hear of it."""
    told = collections.Counter(
        pool for box in boxes for bay in box.bays.values() if bay.was or bay.many or bay.state()[0] in ("failed", "rebuild", "warn")
        for pool in set(bay.pools + (bay.was["pools"] if bay.was else [])))
    return {pool: about and dict(about, missing=about["missing"] - told[pool]) for pool, about in short.items() if not about or about["missing"] > told[pool]}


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


def in_order(boxes: list) -> list:
    """Every box with its bays, the way people count them."""
    return [(box, sorted(box.bays.items())) for box in sorted(boxes, key=lambda box: natural(box.id))]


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


def is_brief(one: dict) -> bool:
    """Whether Linux only says that there was a check, and nobody has ever seen one of this array at work for longer. A small one takes seconds."""
    return one.get("word") in ("check", "repair") and not one.get("slow")


def about_checks(checks: dict) -> list:
    """What the pools of this server say of the check of their data. A pool without `mended` is one that says nothing now."""
    here = [(pool, one) for pool, one in sorted(checks.items()) if one["here"]]
    known = [(pool, one) for pool, one in here if not one.get("silent")]
    return [
        ("d_aquila_disk_pool_watched", "Since when somebody has looked at this pool. brief: nobody can say when its last check was, as they may be over between two looks.", [series("d_aquila_disk_pool_watched", "{:.0f}".format(one["since"]), pool=pool, called=one["name"], **({"brief": 1} if is_brief(one) else {})) for pool, one in here]),
        ("d_aquila_disk_pool_checked", "When all data of this pool was read and compared for the last time.", [
            series("d_aquila_disk_pool_checked", "{:.0f}".format(one["last"]), pool=pool) for pool, one in here if one["last"]]),
        ("d_aquila_disk_pool_damaged", "How many errors in its data nobody could repair.", [
            series("d_aquila_disk_pool_damaged", one["damaged"], pool=pool) for pool, one in known if one.get("damaged") is not None]),
        ("d_aquila_disk_pool_mended", "When a check found something, or 0. how is repaired or differs, and much is how many bytes or sectors.", [
            series("d_aquila_disk_pool_mended", "{:.0f}".format(one["when"]), pool=pool, how=one["how"], much="{:.0f}".format(one["much"]))
            for pool, one in ((pool, one["mended"] or {"when": 0, "how": "", "much": 0}) for pool, one in known)])]


def metrics(boxes: list, now: float, short: dict, hidden: list, checks: dict) -> str:
    """The file for node_exporter. `short`: the pools that miss a disk, and no bay says so. `hidden`: the cards whose disks nobody can see. `checks`: see checked()."""
    names = {name for box in boxes for disk in box.disks() for name in disk.names}
    disks, percents, heats, worn, unknown, about = [], [], [], [], [], []
    for box, bays in in_order(boxes):
        for slot, bay in bays:
            state, why = bay.state()
            disk = about_disk(bay, names)
            disks.append(series("d_aquila_disk", 1, box=box.id, slot=slot, bay=bay.name, **disk, state=state, why=why))
            if bay.filled() is not None:
                percents.append(series("d_aquila_disk_rebuilt_percent", "{:g}".format(bay.percent), box=box.id, slot=slot))
            if bay.heat is not None:
                heats.append(series("d_aquila_disk_celsius", "{:g}".format(round(bay.heat, 1)), box=box.id, slot=slot))
            if bay.disk and bay.worn is not None:
                worn.append(series("d_aquila_disk_worn_percent", bay.worn, box=box.id, slot=slot))
            elif bay.disk and bay.flash:
                unknown.append(series("d_aquila_disk_worn_unknown", 1, box=box.id, slot=slot))
        about.append(series(
            "d_aquila_disk_box", 1, box=box.id, vendor=box.vendor, model=box.model, bays=box.count, inside=int(box.inside), whole=int(box.whole)))
    parts = [
        ("d_aquila_disk", "Every bay for a disk. state is ok, warn, failed, rebuild, spare, empty or unknown.", disks),
        ("d_aquila_disk_rebuilt_percent", "", percents), ("d_aquila_disk_celsius", "", heats),
        ("d_aquila_disk_worn_percent", "How much of its life an SSD has used.", worn), ("d_aquila_disk_worn_unknown", "An SSD that does not say it.", unknown),
        ("d_aquila_disk_box", "", about),
        ("d_aquila_disk_pool", "A pool that misses a disk, and nobody knows its bay. state is short or unknown.", [
            series("d_aquila_disk_pool", 1, pool=pool, called=one.get("name", ""), missing=one.get("missing", ""), state="short" if one else "unknown")
            for pool, one in sorted(short.items())]),
        *about_checks(checks),
        # The number is always there. 0 says that every disk of this server can be seen.
        ("d_aquila_disks_hidden", "How many cards have disks that nobody can see from this server.", ["d_aquila_disks_hidden {}".format(len(hidden))]),
        ("d_aquila_disks_hidden_by", "Such a card, and why. why is missing, silent or no tool.", [
            series("d_aquila_disks_hidden_by", 1, card=one["card"], called=one["name"], volumes=" ".join(one["volumes"]), tool=one["tool"], why=one["why"])
            for one in hidden]),
        ("d_aquila_disks_program", "", [series("d_aquila_disks_program", 1, print=fingerprint())]),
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
    for box, bays in in_order(boxes):
        title = " ".join(word for word in (box.vendor, box.model) if word)
        lines += ["", "{}  {}{}, {}".format(box.id, title or "no name", " (inside this server)" if box.inside else "", counted(box.count, "bay"))]
        found, empty = [("SLOT", "STATE", "WHY", "BELONGS TO", "DEVICE", "SIZE", "MODEL", "SERIAL", "HEAT", "NAME OF THE BAY")], []
        for slot, bay in bays:
            state, why = bay.state()
            if state == "empty":
                empty.append(str(slot))
                continue
            if bay.filled() is not None:
                why = "{:g} % done".format(bay.percent)
            disk = about_disk(bay, names)
            found.append((
                str(slot), state, why, disk["group"], disk["device"], "{:.1f} TB".format(disk["bytes"] / 1e12) if disk["bytes"] else "",
                disk["model"], disk["serial"], "{:.0f} C".format(bay.heat) if bay.heat is not None else "", bay.name,
            ))
        wide = [max(len(row[place]) for row in found) for place in range(len(found[0]))]
        if len(found) > 1:
            lines += ["  " + "  ".join(text.ljust(width) for text, width in zip(row, wide)).rstrip() for row in found]
        if empty:
            lines.append("  empty: " + " ".join(empty))
    if not lines and not notes:
        notes = ["This server has no disk that somebody could pull out of a bay, or Linux does not know it."]
    return "\n".join(["\n".join(lines[1:]) + "\n"] * bool(lines) + [note + "\n" for note in notes])


def recall(path: str) -> dict:
    """What the last run remembered. Nothing, if the file is not there or damaged."""
    try:
        with open(path, encoding="utf-8") as file:
            memory = json.load(file)
    except (OSError, ValueError):
        return {}
    return memory if isinstance(memory, dict) and memory.get("version") in (1, 2) else {}


def write(path: str, text: str, mode: int, keep: bool = False) -> bool:
    """In one step, so that nobody reads half a file. In between it has a name that node_exporter does not read. What has to be kept
    must also be there after a power cut."""
    new, how = path + ".new", os.O_WRONLY | os.O_CREAT | os.O_EXCL
    try:
        try:
            place = os.open(new, how, mode)
        except FileExistsError:
            # The last run was cut short, or somebody else made it: the folder often belongs to the user of node_exporter. It may be a link
            # to any file of root, so nothing is ever written into it.
            os.unlink(new)
            place = os.open(new, how, mode)
        with open(place, "wb") as file:
            os.fchmod(file.fileno(), mode)
            file.write(text.encode("utf-8"))
            file.flush()
            if keep:
                os.fsync(file.fileno())
        os.replace(new, path)
    except OSError as error:
        complain("cannot write {}: {}".format(path, error.strerror))
        return False
    return True


def alone(path: str):
    """Something to hold on to while this run works, or None when another run is still busy. It is the memory, because only root can open
    it: a folder that everybody can read is also one that everybody can hold on to."""
    for _ in range(9):
        try:
            place = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        except OSError:
            return -1
        try:
            fcntl.flock(place, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if os.path.samestat(os.fstat(place), os.stat(path)):
                return place
        except BlockingIOError:
            os.close(place)
            return None
        except OSError:  # Some file systems cannot do that. The timer does not start two of them either.
            return place
        os.close(place)  # Another run has just put a new file there.
    return -1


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
    hold = alone(path) if options.out else -1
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
    written = [write(options.out, metrics(boxes, now, memory["short"], memory["hidden"], memory["checks"]), 0o644)]
    if path:
        written.append(write(path, json.dumps(memory, sort_keys=True), 0o600, keep=True))
    return 0 if all(written) else 1


if __name__ == "__main__":
    sys.exit(main())
