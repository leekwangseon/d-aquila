"""The reader of disks and bays that runs on storage servers and compute nodes (scripts/disk-states.py).

There is no hardware behind these tests. `Tree` makes up a server: its /sys, /proc and /dev below a folder, in the shape that
Linux gives them, and the answers of its programs. What comes out is compared as a whole.
"""

import contextlib
import hashlib
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import warnings
from pathlib import Path


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "disk-states.py"
_spec = importlib.util.spec_from_file_location("disk_states", str(SCRIPT))
states = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(states)

NOW = 1798070400  # 2026-12-24 00:00 in UTC
MINUTE, HOUR, DAY = 60, 3600, 86400
# Thousands of small files are made much faster in memory. A container often has only little of it.
SHORT = "/dev/shm" if os.path.isdir("/dev/shm") and shutil.disk_usage("/dev/shm").free > 256 << 20 else None
READY = {}  # Servers with many disks. They are built once and then copied.


def setUpModule():
    setUpModule.zone = os.environ.get("TZ")
    os.environ["TZ"] = "UTC"  # Times in the texts are those of the server.
    time.tzset()


def tearDownModule():
    os.environ.pop("TZ")
    if setUpModule.zone is not None:
        os.environ["TZ"] = setUpModule.zone
    time.tzset()
    for tree in READY.values():
        shutil.rmtree(str(tree.folder))
    READY.clear()


def letters(number):
    """sda, sdb ... sdz, sdaa, sdab ..."""
    name = ""
    number += 1
    while number:
        number, rest = divmod(number - 1, 26)
        name = chr(ord("a") + rest) + name
    return "sd" + name


def readable(text):
    """What node_exporter would refuse, it refuses as a whole: a line in another form, or the same series twice."""
    pair = r'[a-z_]+="(?:[^"\\\n]|\\[\\"n])*"'
    names = [re.fullmatch(r"([a-z_]+(?:\{" + pair + "(?:," + pair + r")*\})?) -?[\d.]+", row) for row in text.splitlines() if not row.startswith("#")]
    keys = [re.match(r'\w+\{box="[^"]*",slot="[^"]*"', name.group(1)) or name for name in names]
    if not text.endswith("\n") or None in names or len({key.group() for key in keys}) < len(keys):
        raise AssertionError("node_exporter cannot read this:\n" + text)
    return text


class Tree:
    """A made-up server. Places are written the way they are on the server."""

    def __init__(self, test=None, like=None):
        """`like`: another server that this one is a copy of."""
        self.folder = Path(os.path.realpath(tempfile.mkdtemp(prefix="disks-", dir=SHORT)))
        if test:
            test.addCleanup(shutil.rmtree, str(self.folder))
        self.root, self.answers = self.folder / "root", self.folder / "answers"
        self.memory, self.boxes, self.notes = {}, [], []
        if like:  # Both have the same files in common, until one of them writes a new one.
            subprocess.check_call(["cp", "-al", str(like.root), str(like.answers), str(self.folder)])
            return
        for folder in ("sys/block", "sys/class/block", "sys/class/scsi_host", "proc", "dev"):
            (self.root / folder).mkdir(parents=True)
        self.answers.mkdir()
        self.file("/proc/uptime", "864000.12 1728000.24")
        self.file("/proc/mounts", "proc /proc proc rw 0 0\ntmpfs /run tmpfs rw 0 0")

    # Files

    def at(self, place):
        return self.root / place.lstrip("/")

    def file(self, place, text):
        path = self.at(place)
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists() and path.stat().st_nlink > 1:
            path.unlink()
        path.write_bytes(text if isinstance(text, bytes) else (str(text) + "\n").encode())
        return place

    def files(self, place, **texts):
        for name, text in texts.items():
            self.file(place + "/" + name, text)
        return place

    def link(self, place, to):
        """Like in /sys, a link does not say where the tree begins."""
        path = self.at(place)
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.is_symlink():
            path.unlink()
        path.symlink_to(os.path.relpath(str(self.at(to)), os.path.realpath(str(path.parent))))

    def real(self, place):
        """Where a link leads."""
        return "/" + os.path.relpath(os.path.realpath(str(self.at(place))), str(self.root))

    def remove(self, place):
        path = self.at(place)
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(str(path))
        else:
            path.unlink()

    # Programs

    def answer(self, command, text):
        path = self.answers / command.replace("/", "_")
        if path.exists():
            path.unlink()
        path.write_text(text)

    def hang(self, command):
        """From now on this command never ends."""
        path = self.answers / command.replace("/", "_")
        if path.exists():
            path.unlink()
        os.mkfifo(str(path))

    def forget(self, command):
        (self.answers / command.replace("/", "_")).unlink()

    # Hardware

    def server(self, vendor, product):
        self.files("/sys/class/dmi/id", sys_vendor=vendor, product_name=product)

    def card(self, host, driver, pci):
        """A card for disks. `pci` is where it sits, such as 0000:3b:00.0."""
        place = "/sys/devices/pci{}:00/{}/host{}".format(pci[:4], pci, host)
        self.file("{0}/scsi_host/host{1}/proc_name".format(place, host), driver)
        self.link("/sys/class/scsi_host/host{}".format(host), "{}/scsi_host/host{}".format(place, host))
        return place

    def scsi(self, place, address, vendor, model, kind="0", serial="", wwn="", state="running"):
        """Anything that is connected to such a card. Comes back with its place."""
        place = "{}/target{}/{}".format(place, address.rpartition(":")[0], address)
        self.files(place, type=kind, vendor=vendor.ljust(8), model=model.ljust(16), rev="E004", state=state)
        if serial:
            text = serial.rjust(20).encode()
            self.file(place + "/vpd_pg80", b"\x00\x80" + len(text).to_bytes(2, "big") + text)
        if wwn:
            self.file(place + "/wwid", "naa." + wwn)
        return place

    def block(self, name, place, sectors, parts=()):
        """A disk or a volume as /sys/block shows it, and its partitions."""
        self.files(place, size=sectors, removable="0")
        for shown in ("/sys/block/", "/sys/class/block/"):
            self.link(shown + name, place)
        self.file("/dev/" + name, "")
        for part in parts:
            self.files("{}/{}".format(place, part), partition=re.search(r"\d+$", part).group(), size=sectors - 4096)
            self.link("/sys/class/block/" + part, "{}/{}".format(place, part))
            self.file("/dev/" + part, "")

    def disk(self, name, place, address, model, serial, wwn, sectors=31251759104, vendor="SEAGATE", parts=(), state="running"):
        """A disk called sda, sdb and so on."""
        place = self.scsi(place, address, vendor, model, serial=serial, wwn=wwn, state=state)
        self.block(name, place + "/block/" + name, sectors, parts)
        self.link(place + "/block/" + name + "/device", place)
        return place

    def pull(self, *names):
        """Linux lost these disks: everything about them is gone, as after pulling them out."""
        shown = os.listdir(str(self.at("/sys/class/block")))
        for name in names:
            self.remove(self.real("/sys/block/" + name + "/device"))
            self.remove("/sys/block/" + name)
            for one in shown:
                if re.fullmatch(name + r"(p?\d+)?", one):
                    self.remove("/sys/class/block/" + one)
                    self.remove("/dev/" + one)
        for links in ("sys/class/enclosure/*/*/device", "sys/devices/virtual/block/*/slaves/*", "sys/class/nvme/*", "sys/class/hwmon/*"):
            for link in self.root.glob(links):
                if link.is_symlink() and not link.exists():
                    link.unlink()

    def shelf(self, place, address, number, vendor, model, names):
        """An enclosure (SES) with the bays `names`: slot number -> the name that the maker gave it."""
        place = self.scsi(place, address, vendor, model, kind="13") + "/enclosure/" + address
        self.files(place, id=number, components=len(names))
        self.link(place + "/device", os.path.dirname(os.path.dirname(place)))
        for slot, name in names.items():
            self.files(place + "/" + name, slot=slot, type="array device", status="not installed", fault=0, active=0, locate=0, power_status="off")
        self.link("/sys/class/enclosure/" + address, place)
        return place

    def into(self, shelf, name, disk, status="OK"):
        """Put a disk into a bay of an enclosure."""
        self.link(shelf + "/" + name + "/device", disk)
        self.file(shelf + "/" + name + "/status", status)

    def mapped(self, name, number, uuid, slaves, sectors, links=()):
        """A device of the device mapper: a disk with two cables, or a partition of it."""
        place = "/sys/devices/virtual/block/" + name
        self.block(name, place, sectors)
        self.files(place + "/dm", uuid=uuid, name=number)
        for slave in slaves:
            self.link(place + "/slaves/" + slave, self.real("/sys/class/block/" + slave))
        for link in links:
            self.link(link, "/dev/" + name)

    def nvme(self, number, pci, model, serial, sectors=7501476528, state="live", parts=(), slot=None, heat=None):
        name = "nvme{}".format(number)
        place = "/sys/devices/pci{}:00/{}/nvme/{}".format(pci[:4], pci, name)
        self.files(place, model=model.ljust(40), serial=serial.ljust(20), state=state, transport="pcie", address=pci, cntrltype="io")
        self.link("/sys/class/nvme/" + name, place)
        self.file("/dev/" + name, "")
        self.block(name + "n1", place + "/" + name + "n1", sectors, parts)
        self.link(place + "/" + name + "n1/device", place)
        self.file(place + "/" + name + "n1/wwid", "eui.{:016x}".format(0x0025388100000000 + number))
        if slot:
            self.file("/sys/bus/pci/slots/{}/address".format(slot), pci[:-2])
        if heat:
            self.files(place + "/hwmon{}".format(number), name="nvme", temp1_input=heat)
            self.link(place + "/hwmon{}/device".format(number), place)
            self.link("/sys/class/hwmon/hwmon{}".format(number), place + "/hwmon{}".format(number))

    def array(self, name, level, members, degraded=0, **about):
        """Linux RAID. `members`: partition -> (state, slot)."""
        place = "/sys/devices/virtual/block/" + name
        self.block(name, place, 1000)
        about = dict({"array_state": "clean", "sync_action": "idle", "sync_completed": "none", "metadata_version": "1.2"}, **about)
        self.files(place + "/md", level=level, degraded=degraded, **about)
        for part, (state, slot) in members.items():
            self.files("{}/md/dev-{}".format(place, part), state=state, slot=slot, errors=0)

    # Looking

    def look(self, now=NOW):
        """One run, like the timer starts it. Comes back with the text for node_exporter."""
        server = states.Server(str(self.root), str(self.answers))
        self.boxes, memory, self.notes = states.look(server, self.memory, now)
        self.memory = json.loads(json.dumps(memory))  # It lies in a file until the next run.
        return readable(states.metrics(self.boxes, now))

    def start(self, *options, before=()):
        """The script itself, as a process."""
        command = [sys.executable] + list(before) + [str(SCRIPT), "--root", str(self.root), "--commands", str(self.answers)] + [str(option) for option in options]
        return subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)


class Pool:
    """A ZFS pool, and what zpool prints about it: text in all versions, JSON since 2.3.

    `vdevs` is what it is made of: "raidz2-0" -> paths. Each disk is a dictionary in `leaves`, so that a test can break one.
    `filled`: the percent of a resilver. `rebuilt`: the same for a single group, such as {"mirror-0": 12.5}."""

    AUX = {"ERR_EXCEEDED": "too many errors", "OPEN_FAILED": "cannot open", "CORRUPT_DATA": "corrupted data"}

    def __init__(self, name, vdevs, spares=(), special=None, logs=None, cache=()):
        self.name, self.leaves, self.filled, self.rebuilt = name, {}, None, {}
        self.vdevs, self.special, self.logs = (
            [(title, [self.leaf(path) for path in paths]) for title, paths in (some or {}).items()] for some in (vdevs, special, logs))
        self.cache = [self.leaf(path) for path in cache]
        self.spares = [dict(self.leaf(path), state="AVAIL") for path in spares]
        for path, spare in zip(spares, self.spares):
            self.leaves[path] = spare

    def leaf(self, path):
        self.leaves[path] = {"path": path, "state": "ONLINE", "errors": (0, 0, 0), "guid": str(4611686018427387904 + len(self.leaves) * 7919)}
        return self.leaves[path]

    def beside(self, path, kind, other):
        """Put a second disk beside this one, as "spare-3" and "replacing-3" do. Comes back with the second one."""
        guid = str(4611686018427380000 + len(self.leaves))
        other = {"path": other, "state": "ONLINE", "errors": (0, 0, 0), "filling": True, "guid": guid}
        for _, leaves in self.vdevs:
            for place, leaf in enumerate(leaves):
                if leaf is self.leaves[path]:
                    leaves[place] = ("{}-{}".format(kind, place), [leaf, other])
        return other

    def without(self, path):
        """The disk was taken out of the pool: a mirror is a single disk now, a second disk stands alone."""
        for _, leaves in self.vdevs:
            for place, leaf in enumerate(leaves):
                if isinstance(leaf, tuple) and self.leaves[path] in leaf[1]:
                    leaves[place], = [other for other in leaf[1] if other is not self.leaves[path]]

    # Text

    def text(self):
        rows = [(0, self.name, self.health(self.vdevs), (0, 0, 0), "")] + self.rows(self.vdevs, 2)
        more = [(title, self.rows(some, 2)) for title, some in (("special\t", self.special), ("logs\t", self.logs), ("cache", self.cache), ("spares", self.spares))]
        wide = max([10] + [depth + len(name) for _, group in [("", rows)] + more for depth, name, *_ in group])
        lines = ["\t{}  {:<8} {:>5} {:>5} {:>5}".format("NAME".ljust(wide), "STATE", "READ", "WRITE", "CKSUM")]
        for title, group in [("", rows)] + more:
            lines += ["\t" + title] * bool(title and group)
            for depth, name, state, errors, note in group:
                numbers = "" if title == "spares" else " {:>5} {:>5} {:>5}".format(*errors)
                lines.append("\t{}{}  {:<8}{}{}".format(" " * depth, name.ljust(wide - depth), state, numbers, note))
        scans = ["scrub repaired 0B in 10:12:13 with 0 errors on Sun Dec 13 10:36:14 2026"]
        if self.filled is not None or self.rebuilt:
            busy = ("resilver{} in progress since Wed Dec 23 21:12:01 2026\n\t61.2T / 612T scanned at 5.80G/s, 21.4T / 612T issued at 2.03G/s\n"
                    "\t1.05T resilvered, {:.2f}% done, 3 days 09:14:42 to go")
            scans = [busy.format("", self.filled)] if self.filled is not None else []
            scans += [busy.format(" ({})".format(top), percent) for top, percent in self.rebuilt.items()]
        return "  pool: {}\n state: {}\n  scan: {}\nconfig:\n\n{}\n\nerrors: No known data errors\n".format(
            self.name, self.health(self.vdevs), "\n  scan: ".join(scans), "\n".join(lines))

    def health(self, nodes):
        words = [self.health(node[1]) if isinstance(node, tuple) else node["state"] for node in nodes]
        return "ONLINE" if all(word == "ONLINE" for word in words) else "DEGRADED"

    def rows(self, nodes, depth):
        found = []
        for node in nodes:
            if isinstance(node, tuple):
                found += [(depth, node[0], self.health(node[1]), (0, 0, 0), "")] + self.rows(node[1], depth + 2)
                continue
            note = "  was " + node["path"] if node.get("was") else "  " + self.AUX[node["aux"]] if node.get("aux") else ""
            note += "  currently in use" if node["state"] == "INUSE" else "  (resilvering)" if node.get("filling") else ""
            state = {"CANT_OPEN": "UNAVAIL"}.get(node["state"], node["state"])
            found.append((depth, node["guid"] if node.get("was") else node["path"], state, node["errors"], note))
        return found

    # JSON

    def json(self):
        about = {"name": self.name, "state": self.health(self.vdevs), "pool_guid": 1234567890123456789, "error_count": 0}
        about["scan_stats"] = {"function": "SCRUB", "state": "FINISHED", "to_examine": 1000, "examined": 1000, "skipped": 0, "issued": 1000, "processed": 0}
        if self.filled is not None:
            about["scan_stats"].update(function="RESILVER", state="SCANNING", to_examine=1200000, skipped=200000, issued=int(self.filled * 10000))
        if self.rebuilt:
            about["rebuild_stats"] = {top: {"state": "ACTIVE", "scanned": int(percent * 10000), "to_scan": 1000000} for top, percent in self.rebuilt.items()}
        about["vdevs"] = {self.name: {
            "name": self.name, "vdev_type": "root", "guid": 1234567890123456789, "class": "normal", "state": about["state"], "vdevs": self.nested(self.vdevs, "normal")}}
        for title, some, kind in (("special", self.special, "special"), ("logs", self.logs, "log"), ("l2cache", self.cache, "l2cache"), ("spares", self.spares, "spare")):
            if some:
                about[title] = self.nested(some, kind)
        return about

    def nested(self, nodes, kind):
        found = {}
        for node in nodes:
            if isinstance(node, tuple):
                found[node[0]] = {
                    "name": node[0], "vdev_type": node[0].split("-")[0].rstrip("0123456789"), "guid": len(found), "class": kind, "state": self.health(node[1]),
                    "read_errors": 0, "write_errors": 0, "checksum_errors": 0, "slow_ios": 0, "vdevs": self.nested(node[1], kind)}
                continue
            one = {
                "name": re.sub(r"-part\d+$", "", node["path"].rpartition("/")[2]), "vdev_type": "dspare" if node["path"].startswith("draid") else "disk",
                "guid": int(node["guid"]), "class": kind, "state": node["state"]}
            if node.get("was"):
                one.update(name=node["guid"], not_present=1, was=node["path"])
            else:
                one["path"] = node["path"]
            if node.get("aux"):
                one["aux"] = node["aux"]
            if kind != "spare":
                one.update(zip(("read_errors", "write_errors", "checksum_errors"), node["errors"]), slow_ios=0)
            if node.get("filling"):
                one["scan_processed"] = 123456789
            found[one["name"]] = one
        return found


def zpool(tree, *pools, version="2.1.15-1"):
    """Let this server have these pools. Whatever a test makes of them, both languages of zpool have to mean the same."""
    text = "\n".join(pool.text() for pool in pools) or "no pools available\n"
    data = json.dumps({
        "output_version": {"command": "zpool status", "vers_major": 0, "vers_minor": 1}, "pools": {pool.name: pool.json() for pool in pools}})
    one, other = [found and (found["pools"], [dict(member, guid="") for member in found["members"]]) for found in (states.of_text(text), states.of_json(data))]
    if other != (None if any(pool.rebuilt for pool in pools) else one):
        raise AssertionError("not the same:\n{}\n{}".format(one, other))
    tree.file("/sys/module/zfs/version", version)
    tree.answer("zpool status -P", text)
    if version >= "2.3":
        tree.answer("zpool status -j --json-int", data)


def line(box, slot, bay, device="", model="", serial="", size="", group="", state="ok", why=""):
    """What has to be written about a bay."""
    return ('d_aquila_disk{{box="{}",slot="{}",bay="{}",device="{}",model="{}",serial="{}",bytes="{}",group="{}",state="{}",why="{}"}} 1\n').format(
        box, slot, bay, device, model, serial, size, group, state, why)


def document(bays, boxes, now=NOW, percents=(), heats=()):
    """The whole file. `boxes`: number, vendor, model, how many bays, inside, whole. `percents` and `heats`: box, slot, value."""
    text = ""
    if bays:
        text += "# HELP d_aquila_disk Every bay for a disk. state is ok, warn, failed, rebuild, spare, empty or unknown.\n# TYPE d_aquila_disk gauge\n" + "".join(bays)
    for name, values in (("d_aquila_disk_rebuilt_percent", percents), ("d_aquila_disk_celsius", heats)):
        if values:
            text += "# TYPE {} gauge\n".format(name) + "".join('{}{{box="{}",slot="{}"}} {}\n'.format(name, *value) for value in values)
    if boxes:
        text += "# TYPE d_aquila_disk_box gauge\n"
        text += "".join('d_aquila_disk_box{{box="{}",vendor="{}",model="{}",bays="{}",inside="{}",whole="{}"}} 1\n'.format(*box) for box in boxes)
    return text + "# TYPE d_aquila_disks_read_seconds gauge\nd_aquila_disks_read_seconds {}\n".format(now)


class Compared(unittest.TestCase):
    """Files with a hundred lines are easier to compare by what is different."""

    def assertSame(self, got, wanted, words=""):
        got, wanted = got.splitlines(), wanted.splitlines()
        if got != wanted:
            more = ["got    " + one for one in got if one not in wanted] + ["wanted " + one for one in wanted if one not in got]
            self.fail("\n".join([words or "not the same"] + (more or ["the same lines in another order"])))


class Shelf(Compared):
    """A storage server with a shelf of its own. It reaches it over two cables, and ZFS uses both of them."""

    BOX, OTHER = "0x500a098012345600", "0x500a098012345680"  # Each module of the shelf has a number of its own.
    CARDS = ("0000:3b:00.0", "0000:af:00.0")
    SHELF, ROOM, FULL = "ME424", 24, 22  # The last two bays are empty.
    MODEL, SIZE = "ST16000NM002G", 16000900661248
    NOTHING = dict(device="", model="", serial="", size="", group="", state="empty")

    def server(self, first=1):
        """`first`: Linux counts its disks as they come, so every server has other names for them."""
        self.names = {number: [letters(first + host * self.FULL + number) for host in range(2)] for number in range(self.FULL)}
        if (self.ROOM, first) not in READY:
            READY[self.ROOM, first] = self.build()
        return Tree(self, READY[self.ROOM, first])

    def build(self):
        tree = Tree()
        tree.server("Dell Inc.", "PowerEdge R750")
        # The system lies on two small disks that a card shows as one volume.
        tree.disk("sda", tree.card(9, "ahci", "0000:65:00.0"), "9:0:0:0", "DELLBOSS VD", "", "", 937571968, "ATA", ("sda1", "sda2"))
        for host, module in enumerate((self.BOX, self.OTHER)):
            cable = "{0}/port-{1}:0/expander-{1}:0".format(tree.card(host, "mpt3sas", self.CARDS[host]), host)
            names = {number: self.bay(number, 2) for number in range(self.ROOM)}
            shelf = tree.shelf("{}/port-{}:0:84".format(cable, host), "{}:0:84:0".format(host), module, "DELL", self.SHELF, names)
            for number in range(self.FULL):
                tree.into(shelf, names[number], self.connect(tree, self.names[number][host], host, number, self.serial(number), self.wwn(number)))
        for number in range(self.FULL):
            self.with_two_cables(tree, number, self.names[number], self.wwn(number))
            self.with_a_partition(tree, number, self.wwn(number))
        return tree

    def connect(self, tree, name, host, target, serial, wwn):
        place = "/sys/devices/pci{0}:00/{1}/host{2}/port-{2}:0/expander-{2}:0/port-{2}:0:{3}/end_device-{2}:0:{3}".format(
            self.CARDS[host][:4], self.CARDS[host], host, target)
        return tree.disk(name, place, "{}:0:{}:0".format(host, target), self.MODEL, serial, wwn)

    def with_two_cables(self, tree, number, names, wwn):
        tree.mapped("dm-{}".format(number), "3" + wwn, "mpath-3" + wwn, names, 31251759104, ["/dev/mapper/3" + wwn, "/dev/disk/by-vdev/A{}".format(number)])

    def with_a_partition(self, tree, number, wwn):
        links = ["/dev/mapper/3" + wwn + "-part1", self.path(number)]
        tree.mapped("dm-{}".format(100 + number), "3" + wwn + "-part1", "part1-mpath-3" + wwn, ["dm-{}".format(number)], 31251755008, links)

    @staticmethod
    def bay(number, wide=1):
        """The shelf fills up its names with spaces, and the file must not have them."""
        return "SLOT {:>{}} {}".format(number, wide, number + 6)

    @staticmethod
    def serial(number):
        return "ZL2T{:04}".format(number)

    @staticmethod
    def wwn(number):
        return "5000c500a1b2{:04x}".format(number * 4)

    @staticmethod
    def path(number):
        return "/dev/disk/by-vdev/A{}-part1".format(number)

    def pool(self):
        """Groups of ten disks, and two spares."""
        groups = {"raidz2-{}".format(group): [self.path(group * 10 + number) for number in range(10)] for group in range(self.FULL // 10)}
        return Pool("tank", groups, [self.path(self.FULL - 2), self.path(self.FULL - 1)])

    def expected(self, now=NOW, names=None, pool=True, percents=(), **changes):
        """The whole file when all is well, but for the bays in `changes`: b13=dict(state="failed")."""
        lines = []
        for number in range(self.ROOM):
            about = {"state": "empty"}
            if number < self.FULL:
                group = "" if not pool else "tank / raidz2-{}".format(number // 10) if number < self.FULL - 2 else "tank / spares"
                about = dict(device=" ".join((names or self.names)[number]), model=self.MODEL, serial=self.serial(number), size=self.SIZE, group=group,
                             state="spare" if group.endswith("spares") else "ok")
            lines.append(line(self.BOX, number, self.bay(number), **dict(about, **changes.get("b{}".format(number), {}))))
        return document(lines, [(self.BOX, "DELL", self.SHELF, self.ROOM, 0, 1)], now, [(self.BOX,) + percent for percent in percents])

    def watched(self, version="2.1.15-1"):
        """A server with this pool that was looked at an hour ago, when all was well."""
        tree, pool = self.server(), self.pool()
        zpool(tree, pool, version=version)
        tree.look(NOW - HOUR)
        return tree, pool

    def status(self, tree, number, word):
        for host in (0, 1):
            tree.file("/sys/class/enclosure/{}:0:84:0/{}/status".format(host, self.bay(number, 2)), word)

    def lose(self, tree, numbers, status="not installed", pool=None):
        """These disks are gone on both cables, and the pool misses them."""
        tree.pull(*[name for number in numbers for name in self.names[number]])
        for number in numbers:
            self.status(tree, number, status)
            if pool:
                pool.leaves[self.path(number)].update(state="CANT_OPEN", aux="OPEN_FAILED")
        if pool:
            zpool(tree, pool)

    def insert(self, tree, number, serial, wwn):
        """A new disk for this bay. Linux gives it new names."""
        names = ("sdaaa", "sdaab")
        for host, name in enumerate(names):
            tree.into("/sys/class/enclosure/{}:0:84:0".format(host), self.bay(number, 2), self.connect(tree, name, host, 99, serial, wwn))
        tree.remove("/dev/mapper/3" + self.wwn(number))
        tree.remove(self.path(number))
        self.with_two_cables(tree, number, names, wwn)


class TwoServersWithOneShelf(Shelf):
    """Two Lustre servers with 84 bays between them. Both see every disk, but only one of them has the pool."""

    SHELF, ROOM, FULL = "ME484", 84, 82

    def test_a_healthy_shelf(self):
        tree = self.server()
        zpool(tree, self.pool())
        self.assertSame(tree.look(), self.expected())
        self.assertSame(tree.look(NOW + MINUTE), self.expected(NOW + MINUTE), "the second look is like the first one")

    def test_a_disk_breaks_and_a_spare_takes_over(self):
        for version in ("2.1.15-1", "2.3.0-1"):
            tree, pool = self.watched(version)
            pool.leaves[self.path(21)].update(state="FAULTED", errors=(12, 340, 0), aux="ERR_EXCEEDED")
            zpool(tree, pool, version=version)
            broken, works = dict(state="failed", why="too many errors, 12 read errors, 340 write errors"), dict(state="ok", group="tank / raidz2-2")
            self.assertSame(tree.look(), self.expected(b21=broken), "the enclosure and Linux still like it, and its group is not to blame")
            spare = pool.beside(self.path(21), "spare", self.path(80))
            pool.spares[0]["state"], pool.filled = "INUSE", 45.3
            zpool(tree, pool, version=version)
            self.assertSame(tree.look(), self.expected(b21=broken, b80=dict(works, state="rebuild"), percents=[(80, 45.3)]), version)
            # It is full, but the broken one is still there.
            pool.filled, spare["filling"] = None, False
            zpool(tree, pool, version=version)
            self.assertSame(tree.look(NOW + DAY), self.expected(NOW + DAY, b21=broken, b80=works), version)
            # An administrator makes the spare a member for good. That does not repair the other one, which still sits in its bay.
            pool.without(self.path(21))
            del pool.spares[0]
            zpool(tree, pool, version=version)
            thrown = dict(broken, why="was thrown out of tank: " + broken["why"], group="")
            for later in (DAY + MINUTE, 30 * DAY):
                self.assertSame(tree.look(NOW + later), self.expected(NOW + later, b21=thrown, b80=works), version)
            # He pulls it out as well.
            self.lose(tree, [21])
            now = NOW + 31 * DAY
            self.assertSame(tree.look(now), self.expected(now, b21=dict(state="warn", why="taken out", group=""), b80=works), version)
            self.assertSame(tree.look(now + DAY), self.expected(now + DAY, b21=self.NOTHING, b80=works), version)

    def test_a_disk_that_is_gone(self):
        """Nobody lists it any more but ZFS, and that only knows a path. The bay is red all the same."""
        tree, pool = self.watched()
        self.lose(tree, [21], pool=pool)
        for later in (0, MINUTE, 40 * DAY):
            self.assertSame(tree.look(NOW + later), self.expected(NOW + later, b21=dict(state="failed", why="gone since 2026-12-24 00:00")))

    def test_the_other_server(self):
        """It sees the same shelf without the pool. When it gets the pool, it knows everything that it needs."""
        tree, pool = self.server(first=7), self.pool()
        zpool(tree)
        self.assertSame(tree.look(NOW - HOUR), self.expected(NOW - HOUR, pool=False))
        self.lose(tree, [21])
        for now in (NOW, NOW + DAY - 1):
            self.assertSame(tree.look(now), self.expected(now, pool=False, b21=dict(state="warn", why="taken out")))
        self.assertSame(tree.look(NOW + DAY), self.expected(NOW + DAY, pool=False, b21=self.NOTHING))
        # The first server is switched off, and the pool comes here. It misses the disk that both have lost.
        pool.leaves[self.path(21)].update(state="CANT_OPEN", aux="OPEN_FAILED")
        zpool(tree, pool)
        now = NOW + 2 * DAY
        self.assertSame(tree.look(now), self.expected(now, b21=dict(state="failed", why="gone since 2026-12-24 00:00")))
        # And back again.
        zpool(tree)
        self.assertSame(tree.look(now + HOUR), self.expected(now + HOUR, pool=False, b21=self.NOTHING))

    def test_after_a_restart(self):
        """Linux gives its disks other names, and it takes a while until it has found them all."""
        tree, pool = self.watched()
        self.lose(tree, [5], pool=pool)
        tree.look()
        gone = dict(state="failed", why="gone since 2026-12-24 00:00")
        early, now = self.server(first=7), NOW + HOUR
        early.memory = tree.memory
        early.file("/proc/uptime", "71.5 100.2")
        self.lose(early, [5])
        self.lose(early, range(40, 82), "OK")  # The shelf feels these, but Linux does not know them yet.
        zpool(early)
        late = dict(self.NOTHING, state="unknown", why="this server does not see the disk")
        known = dict(gone, group="tank / raidz2-0", device="sdg sdck")
        self.assertSame(early.look(now), self.expected(now, pool=False, b5=known, **{"b{}".format(number): late for number in range(40, 82)}))
        # Five minutes later they are there, and the pool as well.
        again, now = self.server(first=7), now + 5 * MINUTE
        again.memory = early.memory
        again.file("/proc/uptime", "371.5 1000.2")
        self.lose(again, [5], pool=pool)
        self.assertSame(again.look(now), self.expected(now, b5=dict(gone, device="")), "sdck is another disk now")

    def test_a_whole_drawer(self):
        """Fourteen disks do not die in the same minute. Whoever pulls out one of them now loses data."""
        tree, pool = self.watched()
        pool.leaves[self.path(60)].update(state="FAULTED", errors=(9, 0, 0), aux="ERR_EXCEEDED")
        zpool(tree, pool)
        tree.look(NOW - MINUTE * 30)
        self.lose(tree, range(28, 42), pool=pool)
        unknown = {"b{}".format(number): dict(state="unknown", why="gone since 2026-12-24 00:00, at the same time as 13 others") for number in range(28, 42)}
        broken = dict(state="failed", why="too many errors, 9 read errors")
        for later in (0, 2 * DAY):
            self.assertSame(tree.look(NOW + later), self.expected(NOW + later, b60=broken, **unknown))

    def test_the_shelf_has_no_power(self):
        tree, pool = self.watched()
        self.lose(tree, range(self.FULL), pool=pool)
        for host in (0, 1):
            tree.remove("/sys/class/enclosure/{}:0:84:0".format(host))
        unknown = {"b{}".format(number): dict(state="unknown", why="the whole box is gone since 2026-12-24 00:00") for number in range(self.FULL)}
        for later in (0, 3 * DAY):
            wanted = self.expected(NOW + later, **unknown).splitlines(True)
            # Nobody says anything about the empty bays now. The box still has 84 of them.
            self.assertSame(tree.look(NOW + later), "".join(one for one in wanted if 'state="empty"' not in one))
        again = self.server()
        zpool(again, self.pool())
        again.memory = tree.memory
        self.assertSame(again.look(NOW + 4 * DAY), self.expected(NOW + 4 * DAY), "and all is well again")

    def test_somebody_took_the_shelf_away(self):
        """No pool misses anything. After a day it is forgotten."""
        tree = self.server()
        tree.look(NOW - HOUR)
        self.lose(tree, range(self.FULL))
        for host in (0, 1):
            tree.remove("/sys/class/enclosure/{}:0:84:0".format(host))
        for later in (0, DAY - 1):
            text = tree.look(NOW + later)
            self.assertEqual(text.count('state="unknown",why="the whole box is gone since 2026-12-24 00:00"'), self.FULL)
            self.assertEqual(text.count("\nd_aquila_disk{"), self.FULL)
        self.assertSame(tree.look(NOW + DAY), document([], [], NOW + DAY))
        self.assertEqual((tree.memory["bays"], tree.memory["boxes"]), ({}, {}))


class AShelf(Shelf):
    """What can happen to a single disk, in a smaller shelf."""

    def test_the_new_zpool_says_the_same_in_another_language(self):
        tree = self.server()
        zpool(tree, self.pool(), version="2.3.0-1")
        self.assertSame(tree.look(), self.expected())

    def test_only_the_disk_that_gets_the_data_blinks(self):
        """One spare took over long ago and is full. Now the second one takes over for another disk."""
        for version in ("2.1.15-1", "2.3.0-1"):
            tree, pool = self.watched(version)
            for number, spare in ((13, 20), (4, 21)):
                pool.leaves[self.path(number)].update(state="FAULTED", errors=(9, 0, 0), aux="ERR_EXCEEDED")
                pool.beside(self.path(number), "spare", self.path(spare))["filling"] = spare == 21
            for spare in pool.spares:
                spare["state"] = "INUSE"
            pool.filled = 12.5
            zpool(tree, pool, version=version)
            broken, full = dict(state="failed", why="too many errors, 9 read errors"), dict(state="ok", group="tank / raidz2-1")
            filled = dict(state="rebuild", group="tank / raidz2-0")
            self.assertSame(tree.look(), self.expected(b4=broken, b13=broken, b20=full, b21=filled, percents=[(21, 12.5)]), version)

    def test_a_mirror_that_is_rebuilt_on_its_own(self):
        """Somebody made a disk the third one of a mirror, with "zpool attach -s". The JSON does not say which one gets the data, the text does."""
        for version in ("2.1.15-1", "2.3.0-1"):
            tree = self.server()
            pool = Pool("tank", {"mirror-{}".format(pair): [self.path(number) for number in range(pair * 2, pair * 2 + 2)] for pair in range(10)}, [self.path(20)])
            groups = {"b{}".format(number): dict(state="ok", group="tank / mirror-{}".format(number // 2)) for number in range(20)}
            groups.update(b20=dict(group="tank / spares"), b21=dict(state="rebuild", group="tank / mirror-3"))
            pool.vdevs[3][1].append(dict(pool.leaf(self.path(21)), filling=True))
            pool.rebuilt = {"mirror-3": 61.5}
            zpool(tree, pool, version=version)
            self.assertSame(tree.look(), self.expected(percents=[(21, 61.5)], **groups), version)

    def test_a_pool_with_shared_spares(self):
        """dRAID has no disk that waits: the space of its spares is spread over all disks. While one of them takes over, every disk gets
        a little data. That is no reason to let the whole shelf blink."""
        for version in ("2.1.15-1", "2.3.0-1"):
            tree, top = self.server(), "draid2:8d:22c:2s-0"
            pool = Pool("tank", {top: [self.path(number) for number in range(22)]}, ["draid2-0-0", "draid2-0-1"])
            groups = {"b{}".format(number): dict(state="ok", group="tank / " + top) for number in range(22)}
            zpool(tree, pool, version=version)
            self.assertSame(tree.look(NOW - HOUR), self.expected(NOW - HOUR, **groups), version)
            for leaf in pool.leaves.values():
                leaf["filling"] = leaf["state"] == "ONLINE"
            self.lose(tree, [13])
            pool.leaves[self.path(13)].update(state="CANT_OPEN", aux="OPEN_FAILED")
            shared = pool.beside(self.path(13), "spare", "draid2-0-0")
            pool.spares[0]["state"], pool.filled = "INUSE", 45.3
            zpool(tree, pool, version=version)
            gone = dict(state="failed", why="gone since 2026-12-24 00:00", group="tank / " + top)
            self.assertSame(tree.look(), self.expected(**dict(groups, b13=gone)), version)
            # And then a new disk is filled, from all the others.
            self.insert(tree, 13, "ZL2N0001", "5000c500b7770000")
            self.with_a_partition(tree, 13, "5000c500b7770000")
            old, new = pool.leaves[self.path(13)], pool.leaf(self.path(13))
            old.update(was=True, path=self.path(13) + "/old", aux="")
            new["filling"] = True
            pool.vdevs[0][1][13] = ("spare-13", [("replacing-0", [old, new]), shared])
            zpool(tree, pool, version=version)
            filled = dict(state="rebuild", group="tank / " + top, serial="ZL2N0001", device="sdaaa sdaab")
            self.assertSame(tree.look(NOW + HOUR), self.expected(NOW + HOUR, percents=[(13, 45.3)], **dict(groups, b13=filled)), version)

    def test_disks_with_other_work_in_a_pool(self):
        for version in ("2.1.15-1", "2.3.0-1"):
            tree = self.server()
            pool = Pool(
                "tank", {"raidz2-0": [self.path(number) for number in range(16)]}, special={"mirror-1": [self.path(16), self.path(17)]},
                logs={"mirror-2": [self.path(18), self.path(19)]}, cache=[self.path(20)], spares=[self.path(21)])
            pool.leaves[self.path(17)].update(errors=(0, 2, 0))
            pool.leaves[self.path(20)].update(state="FAULTED", aux="CORRUPT_DATA")
            zpool(tree, pool, version=version)
            groups = {"b{}".format(number): dict(state="ok", group="tank / raidz2-0") for number in range(16)}
            special, logs, cache = (dict(state="ok", group="tank / " + kind) for kind in ("special", "logs", "cache"))
            self.assertSame(tree.look(), self.expected(
                b16=special, b17=dict(special, state="warn", why="2 write errors"), b18=logs, b19=logs,
                b20=dict(cache, state="failed", why="corrupted data"), **groups), version)

    def test_a_dying_disk_that_forgot_its_number(self):
        """At one cable or at both, it is still the disk that was in this bay, and nothing is gone."""
        for ways, trouble in ((slice(0, 2), dict(state="warn", why="Linux cannot read its size")), (slice(0, 1), {}), (slice(1, 2), {})):
            tree, _ = self.watched()
            for name in self.names[13][ways]:
                for what, text in (("device/vpd_pg80", b""), ("device/wwid", ""), ("size", "0")):
                    tree.file("/sys/block/{}/{}".format(name, what), text)
            for later in (0, HOUR):
                self.assertSame(tree.look(NOW + later), self.expected(NOW + later, b13=trouble), "cables {}".format(ways))

    def test_disks_that_zfs_worries_about(self):
        tree, pool = self.watched()
        pool.leaves[self.path(3)].update(errors=(0, 0, 3))
        pool.leaves[self.path(4)].update(errors=(1, 0, 0))
        pool.leaves[self.path(14)].update(state="DEGRADED", errors=(0, 0, 1229), aux="ERR_EXCEEDED")
        pool.leaves[self.path(15)].update(state="OFFLINE")
        zpool(tree, pool)
        self.assertSame(tree.look(), self.expected(
            b3=dict(state="warn", why="3 checksum errors"), b4=dict(state="warn", why="1 read error"),
            b14=dict(state="warn", why="too many errors, 1229 checksum errors"), b15=dict(state="warn", why="taken offline")))

    def test_a_scrub_fills_no_disk(self):
        tree, pool = self.watched()
        text = pool.text().replace("scrub repaired 0B in 10:12:13 with 0 errors on Sun Dec 13 10:36:14 2026", (
            "scrub in progress since Sun Dec 20 00:24:01 2026\n\t612T scanned at 5.80G/s, 65.5T issued at 2.03G/s, 612T total\n"
            "\t1.50M repaired, 10.71% done, 3 days 01:12:01 to go"))
        text, marked = re.subn(r"(A5-part1 .*)", r"\1  (repairing)", text)
        self.assertEqual(marked, 1)
        tree.answer("zpool status -P", text)
        self.assertSame(tree.look(), self.expected())

    def test_a_dead_disk_that_the_shelf_still_feels(self):
        for feeling, also in (("OK", ""), ("critical", "the enclosure says critical, "), ("unknown", "")):
            tree, pool = self.watched()
            self.lose(tree, [13], feeling, pool)
            self.assertSame(tree.look(), self.expected(b13=dict(state="failed", why=also + "gone since 2026-12-24 00:00")), feeling)

    def test_zfs_did_not_even_notice(self):
        """It writes seldom, or it waits for the disk. Its pool needs the disk all the same."""
        tree, _ = self.watched()
        self.lose(tree, [13])
        self.assertSame(tree.look(), self.expected(b13=dict(state="failed", why="gone since 2026-12-24 00:00")))

    def test_a_new_disk_in_the_bay(self):
        for version in ("2.1.15-1", "2.3.0-1"):
            tree, pool = self.watched(version)
            self.lose(tree, [13])
            pool.leaves[self.path(13)].update(state="CANT_OPEN", aux="OPEN_FAILED")
            zpool(tree, pool, version=version)
            tree.look()
            self.insert(tree, 13, "ZL2N0001", "5000c500b7770000")
            new = dict(serial="ZL2N0001", device="sdaaa sdaab")
            self.assertSame(tree.look(NOW + HOUR), self.expected(NOW + HOUR, b13=dict(new, group="")), "it is fine, and no pool uses it yet")
            # It was in use somewhere else before: now the old path leads to it. ZFS still means the old one.
            self.with_a_partition(tree, 13, "5000c500b7770000")
            pool.leaves[self.path(13)].update(aux="CORRUPT_DATA")
            zpool(tree, pool, version=version)
            for later in (HOUR, 2 * HOUR, 3 * HOUR):
                self.assertSame(tree.look(NOW + later), self.expected(NOW + later, b13=dict(new, group="")), "somebody else is broken, not this one")
            # The administrator tells ZFS to use it.
            old = pool.leaves[self.path(13)]
            pool.beside(self.path(13), "replacing", self.path(13))
            old.update(was=True, path=self.path(13) + "/old", aux="")
            pool.filled = 0.5
            zpool(tree, pool, version=version)
            now = NOW + 4 * HOUR
            self.assertSame(tree.look(now), self.expected(now, b13=dict(new, state="rebuild"), percents=[(13, 0.5)]), version)

    def test_a_disk_moves_to_another_bay(self):
        """Somebody pulled it out and put it back into the wrong bay. ZFS finds it there, so nothing is missing."""
        tree, _ = self.watched()
        self.lose(tree, [13])
        for host, name in enumerate(("sdaaa", "sdaab")):
            tree.into("/sys/class/enclosure/{}:0:84:0".format(host), self.bay(23, 2), self.connect(tree, name, host, 99, self.serial(13), self.wwn(13)))
        self.with_two_cables(tree, 13, ("sdaaa", "sdaab"), self.wwn(13))
        moved = dict(state="ok", device="sdaaa sdaab", model=self.MODEL, serial=self.serial(13), size=self.SIZE, group="tank / raidz2-1")
        self.assertSame(tree.look(), self.expected(b13=self.NOTHING, b23=moved))

    def test_one_of_two_cables(self):
        """All disks are still there, and the shelf keeps its name, also when the module that gave it the name is gone."""
        for lost in (0, 1):
            tree, _ = self.watched()
            tree.pull(*[names[lost] for names in self.names.values()])
            tree.remove("/sys/class/enclosure/{}:0:84:0".format(lost))
            self.assertSame(tree.look(), self.expected(names={number: [names[1 - lost]] for number, names in self.names.items()}), "without cable {}".format(lost))

    def test_two_modules_with_the_same_number(self):
        """Not every maker gives each of them its own. It is one shelf, also when one module does not show a single disk."""
        for lonely in (False, True):
            tree = self.server()
            zpool(tree, self.pool())
            tree.file("/sys/class/enclosure/1:0:84:0/id", self.BOX)
            if lonely:
                tree.pull(*[names[1] for names in self.names.values()])
            self.assertSame(tree.look(), self.expected(names={number: names[:1 if lonely else 2] for number, names in self.names.items()}))

    def test_an_administrator_gives_up_the_disk(self):
        """He removes the lost spare from the pool. Then nothing is missing, and the bay is empty at once."""
        tree, pool = self.watched()
        self.lose(tree, [20], pool=pool)
        self.assertSame(tree.look(), self.expected(b20=dict(state="failed", why="gone since 2026-12-24 00:00")))
        del pool.spares[0]
        zpool(tree, pool)
        self.assertSame(tree.look(NOW + HOUR), self.expected(NOW + HOUR, b20=self.NOTHING))

    def test_a_disk_that_was_gone_before_the_first_look(self):
        """Nobody can say where it was. The table for people says so, and no bay becomes red by a guess."""
        tree, pool = self.server(), self.pool()
        self.lose(tree, [13], pool=pool)
        self.assertSame(tree.look(), self.expected(b13=self.NOTHING))
        self.assertEqual(tree.notes, ["A pool misses a disk that was gone before the first look, so nobody knows its bay: " + self.path(13)])
        self.assertIn("nobody knows its bay: " + self.path(13), states.table(tree.boxes, tree.notes))

    def test_a_missing_disk_whose_name_is_still_there_at_the_first_look(self):
        """Did ZFS lose this very disk, or is it a new one in the same bay? The name of a bay does not tell, the number of a disk does."""
        why = "misses the disk that had this name: corrupted data"
        for path, wanted in ((self.path(13), dict(state="unknown", why="tank " + why, group="")), (
                "/dev/mapper/3" + self.wwn(13) + "-part1", dict(state="failed", why="corrupted data"))):
            tree, pool = self.server(), self.pool()
            pool.leaves[self.path(13)].update(path=path, state="CANT_OPEN", aux="CORRUPT_DATA")
            zpool(tree, pool)
            for later in (0, HOUR):
                self.assertSame(tree.look(NOW + later), self.expected(NOW + later, b13=wanted), path)
            pool.leaves[self.path(13)].update(state="ONLINE", aux="")
            zpool(tree, pool)
            self.assertSame(tree.look(NOW + DAY), self.expected(NOW + DAY))

    def test_what_the_enclosure_feels(self):
        tree, _ = self.watched()
        for number, word in ((7, "critical"), (8, "non-critical"), (9, "unavailable"), (22, "OK")):  # Nobody but the shelf can see the last one.
            self.status(tree, number, word)
        for number, light in ((10, 2), (11, 4), (12, 6)):
            tree.file("/sys/class/enclosure/1:0:84:0/{}/fault".format(self.bay(number, 2)), light)
        self.assertSame(tree.look(), self.expected(
            b7=dict(state="failed", why="the enclosure says critical"), b8=dict(state="warn", why="the enclosure says non-critical"),
            b10=dict(state="warn", why="its fault light is on"), b11=dict(state="failed", why="the enclosure found a fault"),
            b12=dict(state="failed", why="the enclosure found a fault"), b22=dict(state="unknown", why="this server does not see the disk")))

    def test_the_way_to_a_disk(self):
        """One cable that works is enough, and a disk that Linux gave up on both is broken."""
        tree, _ = self.watched()
        for number, words in ((1, ("offline", "running")), (2, ("offline", "transport-offline")), (3, ("blocked", "blocked")), (4, ("", ""))):
            for name, word in zip(self.names[number], words):
                tree.file("/sys/block/{}/device/state".format(name), word)
        self.assertSame(tree.look(), self.expected(
            b2=dict(state="failed", why="Linux says offline"), b3=dict(state="warn", why="Linux says blocked"),
            b4=dict(state="unknown", why="Linux says nothing")))


class Perc:
    """A RAID controller, and what perccli64 prints about it as JSON. `drives`: slot -> what is special about it."""

    def __init__(self, room=12, eid=64, groups=(("RAID6", "Optl"),), product="BP15G+EXP", pci="00:3b:00:00", number=0):
        self.room, self.eid, self.groups, self.product, self.pci, self.number = room, eid, list(groups), product, pci, number
        self.drives, self.missing = {}, []

    def drive(self, slot, **about):
        """One more drive, or something new about one that is there."""
        self.drives.setdefault(slot, {
            "State": "Onln", "DG": 0, "Model": "ST16000NM002G", "serial": "ZL2P{:04}".format(self.number * 100 + slot),
            "wwn": "5000C500B2C3{:04X}".format((self.number * 100 + slot) * 4), "heat": 30 + slot, "media": 0, "predicted": 0, "alert": "No"}).update(about)

    def row(self, slot):
        one = self.drives[slot]
        return {
            "EID:Slt": "{}:{}".format(self.eid, slot), "DID": slot + 20, "State": one["State"], "DG": one["DG"], "Size": "14.552 TB",
            "Intf": "SAS", "Med": "HDD", "SED": "N", "PI": "N", "SeSz": "512B", "Model": one["Model"].ljust(16), "Sp": "U", "Type": "-"}

    def answers(self, *data):
        return json.dumps({"Controllers": [{
            "Command Status": {
                "CLI Version": "007.2616.0000.0000 Dec 06, 2023", "Operating system": "Linux", "Controller": number, "Status": "Success", "Description": "None"},
            "Response Data": one} for number, one in enumerate(data)]}, indent=1)

    def all(self):
        """/c0 show all"""
        def row(group, kind, state, slot="-"):
            place = "-" if slot == "-" else "{}:{}".format(self.eid, slot)
            return {"DG": group, "Arr": "-" if kind != "DRIVE" else 0, "Row": slot, "EID:Slot": place, "DID": "-", "Type": kind, "State": state}

        topology = [row(number, kind, state) for number, (kind, state) in enumerate(self.groups)]
        topology += [row(one["DG"], "DRIVE", one["State"], slot) for slot, one in self.drives.items() if one["DG"] != "-"]
        topology += [row(group, "DRIVE", "Msng") for group in self.missing]
        return {
            "Basics": {"Controller": self.number, "Model": "PERC H755 Front", "Serial Number": "2AB0001", "PCI Address": self.pci},
            "Status": {"Controller Status": "Optimal"}, "Drive Groups": len(self.groups), "TOPOLOGY": topology, "Virtual Drives": len(self.groups),
            "VD LIST": [
                {"DG/VD": "{}/{}".format(number, 239 - number), "TYPE": kind, "State": state, "Access": "RW", "Consist": "Yes", "Size": "145.519 TB", "Name": "data"}
                for number, (kind, state) in enumerate(self.groups)],
            "Physical Drives": len(self.drives), "PD LIST": [self.row(slot) for slot in self.drives], "Enclosures": 2,
            "Enclosure LIST": [  # The second one has no bays that anybody could find.
                {"EID": self.eid, "State": "OK", "Slots": self.room, "PD": len(self.drives), "PS": 0, "Fans": 0, "SIM": 1, "ProdID": self.product.ljust(16)},
                {"EID": 252, "State": "OK", "Slots": 8, "PD": 0, "PS": 0, "Fans": 0, "SIM": 0, "ProdID": "SGPIO"}]}

    def details(self):
        """/c0/eall/sall show all"""
        found = {}
        for slot, one in self.drives.items():
            name = "Drive /c{}/e{}/s{}".format(self.number, self.eid, slot)
            found[name] = [self.row(slot)]
            found[name + " - Detailed Information"] = {
                name + " State": {
                    "Shield Counter": 0, "Media Error Count": one["media"], "Other Error Count": 0, "Drive Temperature": " {}C (82.40 F)".format(one["heat"]),
                    "Predictive Failure Count": one["predicted"], "S.M.A.R.T alert flagged by drive": one["alert"]},
                name + " Device attributes": {
                    "SN": one["serial"].rjust(20), "Manufacturer Id": "SEAGATE ", "Model Number": one["Model"].ljust(16), "NAND Vendor": "NA", "WWN": one["wwn"],
                    "Firmware Revision": "ESL9", "Raw size": "14.553 TB [0x746c00000 Sectors]", "Coerced size": "14.552 TB [0x746b80000 Sectors]",
                    "Non Coerced size": "14.552 TB [0x746b00000 Sectors]", "Device Speed": "12.0Gb/s", "Link Speed": "12.0Gb/s"},
                name + " Policies/Settings": {"Drive position": "DriveGroup:0, Span:0, Row:0", "Connected Port Number": "0(path0)", "Sequence Number": 2}}
        return found

    def progress(self, percents):
        """/c0/eall/sall show rebuild"""
        words = {True: ("In progress", "1 Days 3 Hours"), False: ("Not in progress", "-")}
        return [{
            "Drive-ID": "/c{}/e{}/s{}".format(self.number, self.eid, slot), "Progress%": percents.get(slot, "-"),
            "Status": words[slot in percents][0], "Estimated Time Left": words[slot in percents][1]} for slot in self.drives]

    def installed(self, tree, program="perccli64", **percents):
        """Let this server have the tool for it. `percents`: s7=45 for the drive that is being filled."""
        tree.answer(program + " /call show all J nolog", self.answers(self.all()))
        tree.answer(program + " /call/eall/sall show all J nolog", self.answers(self.details()))
        tree.answer(program + " /call/eall/sall show rebuild J nolog", self.answers(self.progress({int(name[1:]): percent for name, percent in percents.items()})))


class RaidControllers(Compared):
    """A server with twelve bays in front of a RAID controller. Linux sees one volume and none of the disks."""

    ENCLOSURE, SIZE = "0x500056b31234abff", 16000900661248
    NOTHING = dict(state="empty", model="", serial="", size="", group="")

    def server(self, enclosure=True):
        """Ten disks and a hot spare, and one empty bay. The backplane may be an enclosure for Linux or not."""
        tree, perc = Tree(self), Perc()
        tree.server("Dell Inc.", "PowerEdge R750xs")
        tree.disk("sda", tree.card(2, "ahci", "0000:65:00.0"), "2:0:0:0", "DELLBOSS VD", "", "", 937571968, "ATA", ("sda1", "sda2"))
        host = tree.card(0, "megaraid_sas", "0000:3b:00.0")
        tree.disk("sdb", host, "0:3:111:0", "PERC H755 Front", "00f1a2b3c4d5e6f70011223344556677", "600508e0000000001122334455667788", 250014072832, "DELL", ("sdb1",))
        tree.file("/proc/mounts", "/dev/sda2 / xfs rw 0 0\n/dev/sdb1 /scratch xfs rw 0 0")
        for slot in range(11):
            perc.drive(slot)
        perc.drive(10, State="DHS")
        if enclosure:
            self.shelf = tree.shelf(host, "0:0:64:0", self.ENCLOSURE, "DP", "BP15G+EXP", {slot: "Slot {:02}".format(slot) for slot in range(12)})
            for slot in range(11):
                tree.file("{}/Slot {:02}/status".format(self.shelf, slot), "OK")
        perc.installed(tree)
        return tree, perc

    def expected(self, now=NOW, enclosure=True, hot=range(11), percents=(), **changes):
        box = self.ENCLOSURE if enclosure else "raid0-64"
        lines = []
        for slot in range(12):
            about = dict(state="empty", bay="Slot {:02}".format(slot) if enclosure else "/c0/e64/s{}".format(slot))
            if slot < 11:
                about.update(model="ST16000NM002G", serial="ZL2P{:04}".format(slot), size=self.SIZE, group="DG0 / RAID6", state="spare" if slot == 10 else "ok")
            lines.append(line(box, slot, **dict(about, **changes.get("b{}".format(slot), {}))))
        heats = [(box, slot, 30 + slot) for slot in hot]
        return document(lines, [(box, "Dell Inc.", "PowerEdge R750xs", 12, 1, 1)], now, [(box,) + percent for percent in percents], heats)

    def test_healthy(self):
        for enclosure in (True, False):
            tree, _ = self.server(enclosure)
            self.assertSame(tree.look(), self.expected(enclosure=enclosure), "with an enclosure: {}".format(enclosure))
            self.assertSame(tree.look(NOW + MINUTE), self.expected(NOW + MINUTE, enclosure=enclosure), "from memory")

    def test_a_disk_breaks_and_the_hot_spare_takes_over(self):
        for enclosure in (True, False):
            tree, perc = self.server(enclosure)
            tree.look(NOW - HOUR)
            perc.groups[0] = ("RAID6", "Dgrd")
            perc.drive(3, State="Offln")
            perc.drive(10, State="Rbld")
            perc.installed(tree, s10=37)
            broken, works = dict(state="failed", why="offline"), dict(state="ok")
            self.assertSame(tree.look(), self.expected(enclosure=enclosure, percents=[(10, 37)], b3=broken, b10=dict(state="rebuild")))
            # It is full, and the array is whole again. The broken one is of no use to anybody, and it is still in its bay.
            perc.groups[0] = ("RAID6", "Optl")
            perc.drive(3, State="UBad", DG="-")
            perc.drive(10, State="Onln")
            perc.installed(tree)
            now, broken = NOW + DAY, dict(state="failed", why="unconfigured bad", group="")
            self.assertSame(tree.look(now), self.expected(now, enclosure=enclosure, b3=broken, b10=works))
            # Somebody pulls it out, and puts in a new one a week later.
            del perc.drives[3]
            perc.installed(tree)
            if enclosure:
                tree.file(self.shelf + "/Slot 03/status", "not installed")
            hot = [slot for slot in range(11) if slot != 3]
            now += HOUR
            self.assertSame(tree.look(now), self.expected(now, enclosure=enclosure, hot=hot, b3=dict(state="warn", why="taken out", group=""), b10=works))
            now += 2 * DAY
            self.assertSame(tree.look(now), self.expected(now, enclosure=enclosure, hot=hot, b3=self.NOTHING, b10=works))
            now += 7 * DAY
            perc.drive(3, State="GHS", DG="-", serial="ZL2N0001")
            perc.installed(tree)
            new = dict(state="spare", serial="ZL2N0001", group="")
            self.assertSame(tree.look(now), self.expected(now, enclosure=enclosure, b3=new, b10=works))

    def test_a_disk_that_is_gone(self):
        """Not even the controller knows it any more. It only says that one is missing, and not which one."""
        for enclosure in (True, False):
            tree, perc = self.server(enclosure)
            tree.look(NOW - HOUR)
            del perc.drives[3]
            perc.groups[0], perc.missing = ("RAID6", "Dgrd"), [0]
            perc.installed(tree)
            if enclosure:
                tree.file(self.shelf + "/Slot 03/status", "not installed")
            hot, gone = [slot for slot in range(11) if slot != 3], dict(state="failed", why="gone since 2026-12-24 00:00")
            self.assertSame(tree.look(), self.expected(enclosure=enclosure, hot=hot, b3=gone))
            # The hot spare took over, but nobody has put in a new disk yet. After a week that is how it is.
            perc.groups[0], perc.missing = ("RAID6", "Optl"), []
            perc.drive(10, State="Onln")
            perc.installed(tree)
            now = NOW + 6 * DAY
            self.assertSame(tree.look(now), self.expected(now, enclosure=enclosure, hot=hot, b3=gone, b10=dict(state="ok")))
            now += 2 * DAY
            self.assertSame(tree.look(now), self.expected(now, enclosure=enclosure, hot=hot, b3=self.NOTHING, b10=dict(state="ok")))

    def test_disks_that_the_controller_worries_about(self):
        tree, perc = self.server()
        perc.drive(1, predicted=3)
        perc.drive(2, alert="Yes")
        perc.drive(3, media=14)
        perc.drive(4, media=1, predicted=1)
        perc.drive(5, State="UGood", DG="F")
        perc.drive(6, State="JBOD", DG="-")
        perc.drive(7, State="HSPShld", DG="-")
        perc.drive(8, State="UGUnsp", DG="-")
        perc.drive(9, State="Xyz")
        perc.installed(tree)
        self.assertSame(tree.look(), self.expected(
            b1=dict(state="warn", why="predicted failure"), b2=dict(state="warn", why="predicted failure"), b3=dict(state="warn", why="14 media errors"),
            b4=dict(state="warn", why="predicted failure, 1 media error"), b5=dict(state="warn", why="foreign: it belongs to another RAID", group=""),
            b6=dict(state="ok", group=""), b7=dict(state="warn", why="shielded: the controller examines it", group=""),
            b8=dict(state="warn", why="unsupported", group=""), b9=dict(state="unknown", why="the controller says Xyz")))

    def test_it_is_asked_every_five_minutes(self):
        tree, perc = self.server()
        tree.look()
        perc.drive(3, State="Failed")
        perc.installed(tree)
        for later in (MINUTE, 4 * MINUTE):
            self.assertSame(tree.look(NOW + later), self.expected(NOW + later))
        self.assertSame(tree.look(NOW + 5 * MINUTE), self.expected(NOW + 5 * MINUTE, b3=dict(state="failed", why="failed")))

    def test_the_tool_does_not_answer(self):
        """For a while its last word counts. Then nobody knows how the disks are, but a broken one does not become better."""
        for command in ("/call show all", "/call/eall/sall show all"):
            tree, perc = self.server()
            perc.drive(3, State="Failed")
            perc.installed(tree)
            broken = dict(state="failed", why="failed")
            self.assertSame(tree.look(), self.expected(b3=broken))
            tree.answer("perccli64 {} J nolog".format(command), "")
            for later in (5 * MINUTE, 14 * MINUTE):
                self.assertSame(tree.look(NOW + later), self.expected(NOW + later, b3=broken))
            silent = dict(state="unknown", why="the tool of the RAID controller has not answered since 2026-12-24 00:00")
            now = NOW + 16 * MINUTE
            self.assertSame(tree.look(now), self.expected(now, b3=broken, **{"b{}".format(slot): silent for slot in range(11) if slot != 3}), command)

    def test_the_tool_is_not_there_any_more(self):
        """That says nothing about the disks."""
        for enclosure in (True, False):
            tree, _ = self.server(enclosure)
            tree.look(NOW - HOUR)
            for command in os.listdir(str(tree.answers)):
                tree.forget(command)
            blind = dict(state="unknown", why=states.NO_TOOL)
            wanted = self.expected(enclosure=enclosure, hot=(), **{"b{}".format(slot): blind for slot in range(11)})
            if not enclosure:  # Then nobody says anything about the last bay.
                wanted = "".join(one for one in wanted.splitlines(True) if 'state="empty"' not in one)
            self.assertSame(tree.look(), wanted, "with an enclosure: {}".format(enclosure))

    def test_nobody_ever_installed_the_tool(self):
        tree, _ = self.server()
        for command in os.listdir(str(tree.answers)):
            tree.forget(command)
        blind = dict(self.NOTHING, state="unknown", why=states.NO_TOOL)
        self.assertSame(tree.look(), self.expected(hot=(), **{"b{}".format(slot): blind for slot in range(11)}))


SSACLI = """
HPE Smart Array P408i-a SR Gen10 in Slot 0 (Embedded)
   Bus Interface: PCI
   Slot: 0
   Serial Number: PABCD0ARH00001
   Controller Status: OK
   Firmware Version: 6.52-0
   Controller Temperature (C): 51
   Number of Ports: 3 Internal only / 1 External
   Driver Name: smartpqi
   PCI Address (Domain:Bus:Device.Function): 0000:5C:00.0

   Internal Drive Cage at Port 1I, Box 1, OK
      Power Supply Status: Not Redundant
      Drive Bays: 4
      Port: 1I
      Box: 1
      Location: Internal

   Physical Drives
      physicaldrive 1I:1:1 (port 1I:box 1:bay 1, SAS HDD, 1.2 TB, OK)
      physicaldrive 1I:1:2 (port 1I:box 1:bay 2, SAS HDD, 1.2 TB, OK)

   Internal Drive Cage at Port 2I, Box 1, OK
      Power Supply Status: Not Redundant
      Drive Bays: 4
      Port: 2I
      Box: 1
      Location: Internal

   Physical Drives
      None attached

   External Drive Cage at Port 3E, Box 1, OK
      Power Supply Status: Redundant
      Drive Bays: 3
      Port: 3E
      Box: 1
      Location: External

   Port Name: 1I
         Port ID: 0
         Port Location: Internal

   Array: A
      Interface Type: SAS
      Unused Space: 0 MB (0.0%)
      Status: OK
      Array Type: Data

      Logical Drive: 1
         Size: 1.1 TB
         Fault Tolerance: 1
         Status: OK
         Disk Name: /dev/sda
         Mount Points: / 1.1 TB Partition Number 2

{first}
{second}
{spare}
   Array: B
      Interface Type: SAS
      Status: OK
      Array Type: Data

      Logical Drive: 2
         Size: 7.2 TB
         Fault Tolerance: 1+0
         Status: {volume}

{third}
{fourth}
{spare}
   Unassigned

{free}
   Enclosure SEP (Vendor ID HPE, Model D3610) 378
      Device Number: 378
      Firmware Version: 5.04
      WWID: 51402EC001234567
      Port: 3E
      Box: 1
      Vendor ID: HPE
      Model: D3610

   SEP (Vendor ID HPE, Model Smart Adapter) 379
      Device Number: 379
      Firmware Version: 6.52
      WWID: 51402EC001234560
      Vendor ID: HPE
      Model: Smart Adapter
"""
SSACLI_DRIVE = """      physicaldrive {0}
         Port: {1}
         Box: {2}
         Bay: {3}
         Status: {status}
         Drive Type: {kind}
         Interface Type: SAS
         Size: {size}
         Drive exposed to OS: False
         Logical/Physical Block Size: 512/512
         Rotational Speed: 10000
         Firmware Revision: HPD2
         Serial Number: {serial}
         WWID: 5000C500D4E5{3:0>4}
         Model: HPE     EG001200JWJNK
         Current Temperature (C): {heat}
         Maximum Temperature (C): 45
         PHY Count: 2
"""


def ssacli_drive(place, serial, status="OK", kind="Data Drive", size="1.2 TB", heat=30):
    return SSACLI_DRIVE.format(place, *place.split(":"), serial=serial, status=status, kind=kind, size=size, heat=heat)


class OtherRaidTools(Compared):
    def test_hpe(self):
        """Two ports share the cage in front, and a shelf hangs on another port. All of them count their bays from 1."""
        tree = Tree(self)
        tree.server("HPE", "ProLiant DL380 Gen10")
        host = tree.card(0, "smartpqi", "0000:5c:00.0")
        tree.disk("sda", host, "0:1:0:0", "LOGICAL VOLUME", "PABCD0ARH00001", "600508b1001c0000000000000000aaaa", 2344160432, "HPE", ("sda1", "sda2"))
        # Linux lists the controller as an enclosure, but that one never knows its disks.
        tree.shelf(host, "0:3:0:0", "0x51402ec001234560", "HPE", "Smart Adapter", {slot: "Slot {:02}".format(slot) for slot in range(1, 9)})

        def answers(**changes):
            drives = {
                "first": ssacli_drive("1I:1:1", "W0A00001"), "second": ssacli_drive("1I:1:2", "W0A00002"), "spare": ssacli_drive("2I:1:8", "W0A00008", kind="Spare Drive"),
                "third": ssacli_drive("3E:1:1", "W0B00001", size="4 TB"), "fourth": ssacli_drive("3E:1:2", "W0B00002", size="4 TB"),
                "free": ssacli_drive("2I:1:5", "W0A00005", kind="Unassigned Drive"), "volume": "OK"}
            tree.answer("ssacli ctrl all show config detail", SSACLI.format(**dict(drives, **changes)))

        def bay(box, slot, name="", serial="", group="", state="ok", why="", size=1200000000000, model="HPE EG001200JWJNK"):
            return line(box, slot, name, "", model if serial else "", serial, size if serial else "", group, state if serial else "empty", why)

        boxes = [("raid0-1", "HPE", "ProLiant DL380 Gen10", 8, 1, 1), ("raid0-3E-1", "HPE", "D3610", 3, 0, 1)]
        front = [
            bay("raid0-1", 1, "1I:1:1", "W0A00001", "Array A / RAID 1"), bay("raid0-1", 2, "1I:1:2", "W0A00002", "Array A / RAID 1"), bay("raid0-1", 3), bay("raid0-1", 4),
            bay("raid0-1", 5, "2I:1:5", "W0A00005"), bay("raid0-1", 6), bay("raid0-1", 7), bay("raid0-1", 8, "2I:1:8", "W0A00008", "Array A / RAID 1", "spare")]
        behind = [
            bay("raid0-3E-1", 1, "3E:1:1", "W0B00001", "Array B / RAID 1+0", size=4000000000000),
            bay("raid0-3E-1", 2, "3E:1:2", "W0B00002", "Array B / RAID 1+0", size=4000000000000), bay("raid0-3E-1", 3)]
        heats = [("raid0-1", slot, 30) for slot in (1, 2, 5, 8)]
        outside = [("raid0-3E-1", slot, 30) for slot in (1, 2)]
        answers()
        self.assertSame(tree.look(), document(front + behind, boxes, heats=heats + outside))
        # One breaks, one is about to, and one is being filled.
        answers(first=ssacli_drive("1I:1:1", "W0A00001", "Failed"), second=ssacli_drive("1I:1:2", "W0A00002", "Predictive Failure"),
                spare=ssacli_drive("2I:1:8", "W0A00008", "Rebuilding (23.51%)", "Spare Drive"), free=ssacli_drive("2I:1:5", "W0A00005", "Whatever", "Unassigned Drive"),
                volume="Interim Recovery Mode")
        changed = list(front)
        changed[0] = bay("raid0-1", 1, "1I:1:1", "W0A00001", "Array A / RAID 1", "failed", "failed")
        changed[1] = bay("raid0-1", 2, "1I:1:2", "W0A00002", "Array A / RAID 1", "warn", "predicted failure")
        changed[4] = bay("raid0-1", 5, "2I:1:5", "W0A00005", "", "unknown", "the controller says Whatever")
        changed[7] = bay("raid0-1", 8, "2I:1:8", "W0A00008", "Array A / RAID 1", "rebuild")
        now = NOW + HOUR
        self.assertSame(tree.look(now), document(changed + behind, boxes, now, [("raid0-1", 8, 23.51)], heats + outside))
        # And one is gone. Its array says that something is missing, but not what.
        answers(third="", volume="Interim Recovery Mode")
        behind[0] = bay("raid0-3E-1", 1, "3E:1:1", "W0B00001", "Array B / RAID 1+0", "failed", "gone since 2026-12-24 02:00", size=4000000000000)
        now = NOW + 2 * HOUR
        self.assertSame(tree.look(now), document(front + behind, boxes, now, heats=heats + [("raid0-3E-1", 2, 30)]))

    def test_the_newest_controllers(self):
        """perccli2 and storcli2 have two words for a drive, and other tables."""
        tree = Tree(self)
        tree.server("Dell Inc.", "PowerEdge R760")
        tree.card(0, "mpi3mr", "0000:01:00.0")

        def answers(*drives):
            table = [{
                "EID:Slt": "306:{}".format(slot), "PID": slot + 200, "State": state, "Status": status, "DG": group, "Size": "3.492 TiB", "Intf": "NVMe", "Med": "SSD",
                "SED_Type": "-", "SeSz": "512B", "Model": "Made Up NVMe 3.84TB", "Sp": "U", "LU/NS Count": 1, "Alt-EID": "-"} for slot, state, status, group in drives]
            ahead = {"CLI Version": "008.0004.0000.0022", "Controller": "0", "Status": "Success", "Description": "None"}
            volume = "Dgrd" if any(status != "Good" for _, _, status, _ in drives) else "Optl"
            tree.answer("perccli2 /call show J", json.dumps({"Controllers": [{"Command Status": ahead, "Response Data": {
                "Product Name": "PERC H965i Front", "PCI Address": "00:01:00:0", "Virtual Drives": 1,
                "VD LIST": [{"DG/VD": "0/1", "TYPE": "RAID5", "State": volume, "Access": "RW", "Size": "10.476 TiB"}],
                "Physical Drives": len(drives), "PD LIST": table, "Enclosures": 1,
                "Enclosure List": [{
                    "EID": 306, "State": "OK", "DeviceType": "Logical Enclosure", "Slots": 8, "PD": len(drives), "Partner-EID": "-", "Multipath": "No",
                    "ProdID": "VirtualSES"}]}}]}))
            tree.answer("perccli2 /call/eall/sall show all J", json.dumps({"Controllers": [{"Command Status": ahead, "Response Data": {"Drives List": [{
                "Drive Information": row,
                "Drive Detailed Information": {
                    "Serial Number": "S7U0NX0W1{:05}".format(int(row["EID:Slt"].partition(":")[2])), "WWN": "36554E3057100001", "Temperature(C)": 35,
                    "Media Error Count": 0, "Predictive Failure Count": 0, "Raw Size": "3.493 TiB [0x1bf1f72b0 Sectors]"}} for row in table]}}]}))
            tree.answer("perccli2 /call/eall/sall show rebuild J", json.dumps({"Controllers": [{"Command Status": ahead, "Response Data": [
                {"Drive-ID": "/c0/e306/s3", "Progress%": 61, "Status": "In progress", "Estimated Time Left": "2 Hours"}]}]}))

        def bay(slot, group="", state="ok", why=""):
            return line("raid0-306", slot, "/c0/e306/s{}".format(slot), "", "Made Up NVMe 3.84TB", "S7U0NX0W1{:05}".format(slot), 3840755982336, group, state, why)

        empty = [line("raid0-306", slot, "/c0/e306/s{}".format(slot), state="empty") for slot in range(4, 8)]
        boxes, heats = [("raid0-306", "Dell Inc.", "PowerEdge R760", 8, 1, 1)], [("raid0-306", slot, 35) for slot in range(4)]
        answers((0, "Conf", "Good", 0), (1, "Conf", "Good", 0), (2, "Conf", "Good", 0), (3, "GHS", "Good", "-"))
        self.assertSame(tree.look(), document([bay(0, "DG0 / RAID5"), bay(1, "DG0 / RAID5"), bay(2, "DG0 / RAID5"), bay(3, state="spare")] + empty, boxes, heats=heats))
        answers((0, "Conf", "Good", 0), (1, "Conf", "Offline", 0), (2, "UConf", "Odd", "-"), (3, "Conf", "Rebuild", 0))
        now = NOW + HOUR
        self.assertSame(tree.look(now), document([
            bay(0, "DG0 / RAID5"), bay(1, "DG0 / RAID5", "failed", "offline"), bay(2, "", "unknown", "the controller says Odd"), bay(3, "DG0 / RAID5", "rebuild")] + empty,
            boxes, now, [("raid0-306", 3, 61)], heats))

    def test_a_drive_without_an_enclosure(self):
        """Such a controller is connected to its disks directly. Nobody says how many bays there are."""
        tree, perc = Tree(self), Perc()
        tree.card(0, "megaraid_sas", "0000:3b:00.0")
        perc.drive(0, State="JBOD", DG="-")
        whole, detail = perc.all(), perc.details()
        whole["PD LIST"][0]["EID:Slt"] = " :0"
        whole["JBOD LIST"] = whole["PD LIST"]  # Some versions list a disk in two tables.
        del whole["Enclosure LIST"], whole["VD LIST"]
        whole["TOPOLOGY"] = []
        tree.answer("storcli64 /call show all J nolog", perc.answers(whole))
        tree.answer("storcli64 /call/sall show all J nolog", perc.answers(json.loads(json.dumps(detail).replace("/c0/e64/s0", "/c0/s0").replace("64:0", " :0"))))
        self.assertSame(tree.look(), document(
            [line("raid0", 0, "/c0/s0", model="ST16000NM002G", serial="ZL2P0000", size=16000900661248)], [("raid0", "", "", 1, 1, 0)], heats=[("raid0", 0, 30)]))

    def test_answers_without_a_controller(self):
        """The tool is there, the controller is not. That is no trouble."""
        nobody = '{"Controllers": [{"Command Status": {"Status": "Failure", "Description": "No Controller found"}}]}'
        for text in (nobody, "{}", "[]", "Segmentation fault", '{"Controllers": 7}'):
            tree = Tree(self)
            tree.answer("storcli64 /call show all J nolog", text)
            tree.answer("ssacli ctrl all show config detail", "\nError: No controllers detected. Possible causes:\n")
            self.assertSame(tree.look(), document([], []), text)

    def test_two_controllers(self):
        """Both call their enclosure 64 and their first group 0. A disk of the second one breaks."""
        tree, ones = Tree(self), [Perc(room=2, pci="00:3b:00:00"), Perc(room=2, pci="00:af:00:00", number=1)]
        tree.server("Dell Inc.", "PowerEdge R750")
        for number, perc in enumerate(ones):
            tree.card(number, "megaraid_sas", "0000:{}:00.0".format(perc.pci[3:5]))
            perc.drive(0)
            perc.drive(1)
        ones[1].drive(1, State="Failed")
        for command, answers in (("/call show all", [perc.all() for perc in ones]), ("/call/eall/sall show all", [perc.details() for perc in ones])):
            tree.answer("perccli64 {} J nolog".format(command), ones[0].answers(*answers))
        bays = [line("raid{}-64".format(number), slot, "/c{}/e64/s{}".format(number, slot), "", "ST16000NM002G", "ZL2P{:04}".format(number * 100 + slot), 16000900661248,
                     "DG0 / RAID6", *(("failed", "failed") if (number, slot) == (1, 1) else ())) for number in range(2) for slot in range(2)]
        self.assertSame(tree.look(), document(
            bays, [("raid{}-64".format(number), "Dell Inc.", "PowerEdge R750", 2, 1, 1) for number in range(2)],
            heats=[("raid{}-64".format(number), slot, 30 + slot) for number in range(2) for slot in range(2)]))

    def test_disks_that_linux_and_the_tool_see(self):
        """An HBA shows every disk to Linux as well. Both speak about the same bay then, whoever counts its bays differently."""
        for first in (0, 1):
            tree, perc = Tree(self), Perc(room=4, product="SAS3x28", pci="00:3b:00:00")
            host = tree.card(0, "mpt3sas", "0000:3b:00.0")
            shelf = tree.shelf(host, "0:0:9:0", "0x500304801234567f", "SMC", "SC826E1C", {first + slot: "Slot{:02}".format(first + slot) for slot in range(4)})
            for slot in range(3):
                perc.drive(slot, State="JBOD", DG="-")
                place = "{}/port-0:0/end_device-0:0:{}".format(host, slot)
                tree.into(shelf, "Slot{:02}".format(first + slot), tree.disk(
                    letters(slot), place, "0:0:{}:0".format(slot), "ST16000NM002G", "ZL2P{:04}".format(slot), "5000c500b2c3{:04x}".format(slot * 4)))
            perc.drive(1, predicted=1)
            perc.installed(tree, "storcli64")
            bays = [line("0x500304801234567f", first + slot, "Slot{:02}".format(first + slot), letters(slot), "ST16000NM002G", "ZL2P{:04}".format(slot), 16000900661248,
                         state="warn" if slot == 1 else "ok", why="predicted failure" if slot == 1 else "") for slot in range(3)]
            bays.append(line("0x500304801234567f", first + 3, "Slot{:02}".format(first + 3), state="empty"))
            heats = [("0x500304801234567f", first + slot, 30 + slot) for slot in range(3)]
            box = [("0x500304801234567f", "SMC", "SC826E1C", 4, 1, 1)]
            self.assertSame(tree.look(), document(bays, box, heats=heats), "the first bay is number {}".format(first))
            # Somebody changes the one that is about to fail. What the tool said a minute ago is about the old one.
            tree.pull("sdb")
            tree.into(shelf, "Slot{:02}".format(first + 1), tree.disk("sdx", host + "/port-0:0/end_device-0:0:9", "0:0:9:0", "ST16000NM002G", "ZL2N0001", ""))
            bays[1] = line("0x500304801234567f", first + 1, "Slot{:02}".format(first + 1), "sdx", "ST16000NM002G", "ZL2N0001", 16000900661248)
            now = NOW + MINUTE
            self.assertSame(tree.look(now), document(bays, box, now, heats=heats[::2]), "the first bay is number {}".format(first))


class PlainServers(Compared):
    """Servers without a shelf and without a RAID controller: only their own disks, wherever they are connected."""

    def sata(self, tree, number, name, serial="", parts=()):
        """A disk at a port of the board."""
        place = "/sys/devices/pci0000:00/0000:00:17.0/ata{}/host{}".format(number + 1, number)
        tree.file("{}/scsi_host/host{}/proc_name".format(place, number), "ahci")
        tree.link("/sys/class/scsi_host/host{}".format(number), "{}/scsi_host/host{}".format(place, number))
        tree.file("/sys/devices/pci0000:00/0000:00:17.0/ata{0}/ata_port/ata{0}/port_no".format(number + 1), number + 1)
        serial, wwn = serial or "S5SATA{:04}".format(number), "5002538f0000{:04x}".format(number)
        return tree.disk(name, place, "{}:0:0:0".format(number), "Made Up SSD 1.9T", serial, wwn, 3750748848, "ATA", parts)

    def with_md(self):
        """Two disks for the system, and five for data with one that waits."""
        tree = Tree(self)
        tree.server("Supermicro", "SYS-620P-TRT")
        for number in range(8):
            self.sata(tree, number, letters(number), parts=(letters(number) + "1",))
        tree.array("md0", "raid1", {"sda1": ("in_sync", 0), "sdb1": ("in_sync", 1)})
        tree.array("md1", "raid6", dict({"sd{}1".format(name): ("in_sync", slot) for slot, name in enumerate("cdefg")}, sdh1=("spare", "none")))
        tree.file("/proc/mounts", "/dev/md0 / ext4 rw 0 0\n/dev/md1 /export xfs rw 0 0")
        return tree

    def expected(self, now=NOW, percents=(), **changes):
        lines = []
        for slot in range(8):
            about = dict(
                device=letters(slot), model="Made Up SSD 1.9T", serial="S5SATA{:04}".format(slot), size=1920383410176,
                group="md0 / raid1" if slot < 2 else "md1 / raid6", state="spare" if slot == 7 else "ok")
            lines.append(line("inside", slot, "0000:00:17.0 port {}".format(slot + 1), **dict(about, **changes.get("b{}".format(slot), {}))))
        return document(lines, [("inside", "Supermicro", "SYS-620P-TRT", 8, 1, 0)], now, [("inside",) + percent for percent in percents])

    def test_md(self):
        tree = self.with_md()
        self.assertSame(tree.look(NOW - HOUR), self.expected(NOW - HOUR))
        # One fails, and the spare is being filled.
        tree.files("/sys/block/md1/md/dev-sdd1", state="faulty", slot="none")
        tree.files("/sys/block/md1/md/dev-sdh1", state="spare", slot="1")
        tree.files("/sys/block/md1/md", degraded="1", sync_action="recover", sync_completed="480051200 / 3750500352")
        broken = dict(state="failed", why="faulty")
        self.assertSame(tree.look(), self.expected(percents=[(7, 12.8)], b3=broken, b7=dict(state="rebuild")))
        # The spare took over for good. The other one is still marked as broken.
        tree.files("/sys/block/md1/md/dev-sdh1", state="in_sync", slot="1")
        tree.files("/sys/block/md1/md", degraded="0", sync_action="idle", sync_completed="none")
        self.assertSame(tree.look(NOW + DAY), self.expected(NOW + DAY, b3=broken, b7=dict(state="ok")))
        # An administrator takes it out of the array, and it is still broken.
        tree.remove("/sys/devices/virtual/block/md1/md/dev-sdd1")
        thrown = dict(state="failed", why="was thrown out of md1: faulty", group="")
        self.assertSame(tree.look(NOW + 2 * DAY), self.expected(NOW + 2 * DAY, b3=thrown, b7=dict(state="ok")))
        # He puts in a new one, and it becomes the next spare.
        tree.pull("sdd")
        self.sata(tree, 3, "sdd", serial="S5NEW0001", parts=("sdd1",))
        now = NOW + 3 * DAY
        self.assertSame(tree.look(now), self.expected(now, b3=dict(serial="S5NEW0001", group=""), b7=dict(state="ok")))
        tree.files("/sys/devices/virtual/block/md1/md/dev-sdd1", state="spare", slot="none")
        self.assertSame(tree.look(now + HOUR), self.expected(now + HOUR, b3=dict(serial="S5NEW0001", state="spare"), b7=dict(state="ok")))

    def test_md_and_a_disk_that_is_gone(self):
        """Later it does not say any more which one it misses. The disk was part of it the last time, so it is this one."""
        tree = self.with_md()
        tree.look(NOW - HOUR)
        tree.pull("sdb")
        tree.files("/sys/block/md0/md/dev-sdb1", state="faulty", slot="none")
        tree.files("/sys/block/md0/md", degraded="1")
        gone = dict(state="failed", why="gone since 2026-12-24 00:00")
        self.assertSame(tree.look(), self.expected(b1=gone))
        tree.remove("/sys/devices/virtual/block/md0/md/dev-sdb1")
        self.assertSame(tree.look(NOW + MINUTE), self.expected(NOW + MINUTE, b1=gone))
        # After a restart the disks behind it moved up: now somebody else is called sdb.
        for number in range(2, 8):
            tree.pull(letters(number))
        for name in ("md0", "md1"):
            for shown in ("/sys/block/", "/sys/class/block/", "/dev/", "/sys/devices/virtual/block/"):
                tree.remove(shown + name)
        for number in range(2, 8):
            self.sata(tree, number, letters(number - 1), parts=(letters(number - 1) + "1",))
        tree.array("md0", "raid1", {"sda1": ("in_sync", 0)}, 1)
        tree.array("md1", "raid6", dict({"sd{}1".format(name): ("in_sync", slot) for slot, name in enumerate("bcdef")}, sdg1=("spare", "none")))
        moved = {"b{}".format(slot): dict(device=letters(slot - 1)) for slot in range(2, 8)}
        self.assertSame(tree.look(NOW + HOUR), self.expected(NOW + HOUR, b1=dict(gone, device=""), **moved))

    def test_other_words_of_md(self):
        tree = self.with_md()
        for name, words in (
                ("sdc1", "in_sync,write_error"), ("sdd1", "in_sync,want_replacement"), ("sde1", "in_sync,write_mostly"), ("sdf1", "journal"),
                ("sdg1", "in_sync,blocked,write_error"), ("sdh1", "odd")):
            tree.file("/sys/block/md1/md/dev-{}/state".format(name), words)
        self.assertSame(tree.look(), self.expected(
            b2=dict(state="warn", why="write errors"), b3=dict(state="warn", why="wants to be replaced"), b6=dict(state="warn", why="write errors, blocked"),
            b7=dict(state="unknown", why="md says odd")))

    def test_a_raid_made_by_the_board(self):
        """Its disks stand twice in /sys: as members of the array, and as spares of the container around it."""
        tree = self.with_md()
        for name in ("md0", "md1"):
            for shown in ("/sys/block/", "/sys/class/block/", "/dev/", "/sys/devices/virtual/block/"):
                tree.remove(shown + name)
        tree.array("md127", "container", {"sda": ("spare", "none"), "sdb": ("spare", "none")}, metadata_version="external:imsm", array_state="inactive")
        tree.array("md126", "raid1", {"sda": ("in_sync", 0), "sdb": ("in_sync", 1)}, metadata_version="external:/md127/0", array_state="active")
        tree.file("/proc/mounts", "/dev/md126p2 / xfs rw 0 0")
        plain, both = dict(group="", state="ok"), dict(group="md126 / raid1")
        self.assertSame(tree.look(), self.expected(b0=both, b1=both, **{"b{}".format(slot): plain for slot in range(2, 8)}))

    def test_zfs_on_names_that_change(self):
        """The pool was made with /dev/sdX, which is a bad habit. After a restart these names belong to other disks."""
        for version in ("2.1.15-1", "2.3.0-1"):
            tree, pool = Tree(self), Pool("tank", {"raidz1-0": ["/dev/sd{}1".format(name) for name in "bcdef"]})
            tree.server("Supermicro", "SYS-620P-TRT")
            for number in range(8):
                self.sata(tree, number, letters(number), parts=(letters(number) + "1",))
            zpool(tree, pool, version=version)
            groups = {"b{}".format(slot): dict(group="tank / raidz1-0" if 1 <= slot <= 5 else "", state="ok") for slot in range(8)}
            self.assertSame(tree.look(NOW - HOUR), self.expected(NOW - HOUR, **groups))
            # sdc dies, and the next restart moves the ones behind it up. ZFS finds its disks by what is written on them.
            for number in range(2, 8):
                tree.pull(letters(number))
            for number in range(3, 8):
                self.sata(tree, number, letters(number - 1), parts=(letters(number - 1) + "1",))
            for old, new in (("/dev/sdd1", "/dev/sdc1"), ("/dev/sde1", "/dev/sdd1"), ("/dev/sdf1", "/dev/sde1")):
                pool.leaves[old]["path"] = new
            pool.leaves["/dev/sdc1"].update(state="CANT_OPEN", was=True)
            zpool(tree, pool, version=version)
            moved = {"b{}".format(slot): dict(groups["b{}".format(slot)], device=letters(slot - 1)) for slot in range(3, 8)}
            gone = dict(groups["b2"], state="failed", why="gone since 2026-12-24 00:00", device="")
            for later in (0, HOUR):
                self.assertSame(tree.look(NOW + later), self.expected(NOW + later, **dict(moved, b0=groups["b0"], b1=groups["b1"], b2=gone)), version)

    def test_file_systems_without_any_raid(self):
        """Nobody has a verdict of his own here. A file system that lost its disk is one."""
        tree = Tree(self)
        for number, name in enumerate(("sda", "sdb", "sdc")):
            self.sata(tree, number, name, parts=(name + "1",))
        tree.file("/proc/mounts", "/dev/sda1 / ext4 rw 0 0\n/dev/sdb1 /export/old\\040data xfs rw 0 0\n/dev/sdb1 /srv xfs rw 0 0\n/dev/sdc1 /tmp xfs rw 0 0")

        def bay(slot, group, state="ok", why="", device=None):
            about = (device or letters(slot), "Made Up SSD 1.9T", "S5SATA{:04}".format(slot), 1920383410176)
            return line("inside", slot, "0000:00:17.0 port {}".format(slot + 1), *about, group, state, why)

        self.assertSame(tree.look(NOW - HOUR), document([bay(0, "/"), bay(1, "/srv"), bay(2, "/tmp")], [("inside", "", "", 3, 1, 0)], NOW - HOUR))
        tree.pull("sdb")
        tree.pull("sdc")
        tree.file("/proc/mounts", "/dev/sda1 / ext4 rw 0 0\n/dev/sdb1 /srv xfs rw 0 0")  # /tmp was given up, /srv still needs its disk.
        gone, taken = bay(1, "/srv", "failed", "gone since 2026-12-24 00:00"), bay(2, "/tmp", "warn", "taken out")
        self.assertSame(tree.look(), document([bay(0, "/"), gone, taken], [("inside", "", "", 3, 1, 0)]))
        now = NOW + DAY
        nothing = line("inside", 2, "0000:00:17.0 port 3", state="empty")
        self.assertSame(tree.look(now), document([bay(0, "/"), gone, nothing], [("inside", "", "", 3, 1, 0)], now))
        # It comes back under another name. The file system does not see that.
        self.sata(tree, 1, "sdd", serial="S5SATA0001", parts=("sdd1",))
        now += HOUR
        lost = bay(1, "/srv", "warn", "/srv lost it for a moment and has to be mounted again", "sdd")
        self.assertSame(tree.look(now), document([bay(0, "/"), lost, nothing], [("inside", "", "", 3, 1, 0)], now))

    def test_a_compute_node(self):
        """Two NVMe disks: a mirror for the system, and the rest of each for /scratch."""
        tree = Tree(self)
        tree.server("Dell Inc.", "PowerEdge R6625")
        for number, pci in enumerate(("0000:41:00.0", "0000:42:00.0")):
            parts = ["nvme{}n1p{}".format(number, part) for part in (1, 2, 3)]
            tree.nvme(number, pci, "Made Up NVMe 3.84TB", "S6NVME{:04}".format(number), slot=number + 1, heat=34850 + number * 1000, parts=parts)
        tree.array("md0", "raid1", {"nvme0n1p2": ("in_sync", 0), "nvme1n1p2": ("in_sync", 1)})
        tree.file("/proc/mounts", "/dev/md0 / xfs rw 0 0\n/dev/nvme1n1p3 /scratch xfs rw 0 0")

        def bay(slot, group, state="ok", why=""):
            about = ("nvme{}n1".format(slot), "Made Up NVMe 3.84TB", "S6NVME{:04}".format(slot), 3840755982336)
            return line("inside", slot, "PCI slot {}".format(slot + 1), *about, group, state, why)

        box, heats = [("inside", "Dell Inc.", "PowerEdge R6625", 2, 1, 0)], [("inside", 0, 34.9), ("inside", 1, 35.9)]
        self.assertSame(tree.look(NOW - HOUR), document([bay(0, "md0 / raid1"), bay(1, "md0 / raid1, /scratch")], box, NOW - HOUR, heats=heats))
        # The controller of one died, but it is still on the bus.
        tree.file("/sys/class/nvme/nvme0/state", "dead")
        self.assertSame(tree.look(), document([bay(0, "md0 / raid1", "failed", "Linux says dead"), bay(1, "md0 / raid1, /scratch")], box, heats=heats))
        # And then it is not even there.
        tree.pull("nvme0n1")
        tree.files("/sys/block/md0/md/dev-nvme0n1p2", state="faulty", slot="none")
        tree.file("/sys/block/md0/md/degraded", 1)
        gone = bay(0, "md0 / raid1", "failed", "gone since 2026-12-24 01:00")
        self.assertSame(tree.look(NOW + HOUR), document([gone, bay(1, "md0 / raid1, /scratch")], box, NOW + HOUR, heats=heats[1:]))
        # A new one in the same slot is being filled.
        tree.nvme(0, "0000:41:00.0", "Made Up NVMe 3.84TB", "S6NVME0009", slot=1, heat=34850, parts=["nvme0n1p{}".format(part) for part in (1, 2, 3)])
        tree.files("/sys/block/md0/md/dev-nvme0n1p2", state="spare", slot="0")
        tree.files("/sys/block/md0/md", sync_action="recover", sync_completed="480051200 / 3750500352")
        new = line("inside", 0, "PCI slot 1", "nvme0n1", "Made Up NVMe 3.84TB", "S6NVME0009", 3840755982336, "md0 / raid1", "rebuild")
        now = NOW + DAY
        self.assertSame(tree.look(now), document([new, bay(1, "md0 / raid1, /scratch")], box, now, [("inside", 0, 12.8)], heats))

    def test_an_nvme_disk_with_two_names(self):
        """Newer Linux keeps the ways to a disk apart from the disk itself: nvme0c0n1 and nvme0n1."""
        tree = Tree(self)
        tree.nvme(0, "0000:41:00.0", "Made Up NVMe 3.84TB", "S6NVME0000")
        os.rename(str(tree.at("/sys/class/nvme/nvme0/nvme0n1")), str(tree.at("/sys/class/nvme/nvme0/nvme0c0n1")))
        tree.files("/sys/devices/virtual/nvme-subsystem/nvme-subsys0/nvme0n1", size=7501476528, wwid="eui.0025388100000000")
        for shown in ("/sys/block/nvme0n1", "/sys/class/block/nvme0n1"):
            tree.link(shown, "/sys/devices/virtual/nvme-subsystem/nvme-subsys0/nvme0n1")
        self.assertSame(tree.look(), document(
            [line("inside", 0, "0000:41:00.0", "nvme0n1", "Made Up NVMe 3.84TB", "S6NVME0000", 3840755982336)], [("inside", "", "", 1, 1, 0)]))

    def test_a_virtual_machine(self):
        """Nobody can pull one of its disks out of a bay, so there is nothing to tell."""
        tree = Tree(self)
        tree.server("QEMU", "Standard PC (Q35 + ICH9, 2009)")
        for name in ("vda", "vdb"):
            tree.block(name, "/sys/devices/pci0000:00/0000:00:05.0/virtio2/block/" + name, 209715200, (name + "1",))
        host = tree.card(0, "virtio_scsi", "0000:00:06.0")
        tree.disk("sda", host, "0:0:0:0", "QEMU HARDDISK", "", "", 209715200, "QEMU")
        tree.disk("sdb", host, "0:0:0:1", "Virtual disk", "", "", 209715200, "VMware")
        tree.scsi(host, "0:0:1:0", "QEMU", "QEMU DVD-ROM", kind="5")
        tree.nvme(0, "0000:00:07.0", "Amazon Elastic Block Store", "vol0123456789abcdef0")
        tree.block("sr0", host + "/target0:0:1/0:0:1:0/block/sr0", 2097151)
        tree.block("loop0", "/sys/devices/virtual/block/loop0", 8)
        tree.file("/proc/mounts", "/dev/vda1 / xfs rw 0 0\n/dev/sda /data xfs rw 0 0")
        self.assertSame(tree.look(), document([], []))
        self.assertEqual(states.table(tree.boxes, tree.notes), "This server has no disk that somebody could pull out of a bay, or Linux does not know it.\n")

    def test_what_is_no_disk_of_this_server(self):
        """A stick, a volume of a storage system, a disk that another machine lends, a card with two system disks."""
        tree = Tree(self)
        usb = "/sys/devices/pci0000:00/0000:00:14.0/usb2/2-3/2-3:1.0/host8"
        tree.file(usb + "/scsi_host/host8/proc_name", "usb-storage")
        tree.disk("sda", usb, "8:0:0:0", "Ultra Fit", "4C530001", "", 60125184, "SanDisk")
        tree.disk("sdb", tree.card(1, "lpfc", "0000:5e:00.0"), "1:0:0:0", "Some Array", "600a0b800012", "600a0b8000123456000011114a5b6c7d", 1000, "MAKER")
        tree.link("/sys/class/fc_host/host1", "/sys/devices/pci0000:00/0000:5e:00.0/host1")
        for number, (vendor, model) in enumerate((
                ("DellEMC", "ME5"), ("DELL", "PERC H755 Front"), ("LSI", "MR9361-8i"), ("ATA", "DELLBOSS VD"), ("LIO-ORG", "scratch"),
                ("HPE", "LOGICAL VOLUME"), ("HPE", "NS204i-p"))):
            card = tree.card(10 + number, "mpt3sas", "0000:{:02x}:00.0".format(96 + number))
            tree.disk(letters(2 + number), card, "{}:0:0:0".format(10 + number), model, "X{:04}".format(number), "", 1000, vendor)
        lent = tree.disk("sdz", tree.card(30, "mpt3sas", "0000:7e:00.0"), "30:0:0:0", "Something new", "SHARED01", "", 1000, "MAKER")
        tree.file(lent + "/dh_state", "alua")
        tree.disk("sdy", tree.card(31, "mpt3sas", "0000:7f:00.0"), "31:0:0:0", "ST16000NM002G", "ZL2T0001", "5000c500a1b20004")
        self.assertSame(tree.look(), document(
            [line("inside", 0, "0000:7f:00.0 0:0:0", "sdy", "ST16000NM002G", "ZL2T0001", 16000900661248)], [("inside", "", "", 1, 1, 0)]))


class OddThings(Compared):
    """What cheap or old hardware does."""

    def test_two_backplanes_with_the_same_number(self):
        """Some makers give the same one to all. Their disks tell them apart, and each bay is written once."""
        tree = Tree(self)
        host, disks = tree.card(0, "mpt3sas", "0000:3b:00.0"), []
        for plane in range(2):
            address = "0:0:{}:0".format(8 + plane)
            shelf = tree.shelf(host, address, "0x5003048000000000", "ACME", "BP12", {slot: "Slot{}".format(slot) for slot in range(2)})
            for slot in range(2):
                number = plane * 2 + slot
                tree.into(shelf, "Slot{}".format(slot), tree.disk(
                    letters(number), host + "/port-0:{0}/end_device-0:{0}".format(number), "0:0:{}:0".format(number), "ST16000NM002G", "ZL2T{:04}".format(number), ""))
                disks.append((letters(number), "ST16000NM002G", "ZL2T{:04}".format(number), 16000900661248))
        names = ("0x5003048000000000", "0x5003048000000000@0:0:9:0")
        for now in (NOW, NOW + MINUTE):
            self.assertSame(tree.look(now), document(
                [line(names[place // 2], place % 2, "Slot{}".format(place % 2), *disk) for place, disk in enumerate(disks)],
                [(name, "ACME", "BP12", 2, 1, 1) for name in names], now))

    def test_an_enclosure_that_knows_nothing(self):
        """Some controllers only pretend to have one. Bays that nobody can say anything about would only make people wonder."""
        tree, names = Tree(self), {slot: "Slot{}".format(slot) for slot in range(8)}
        shelf = tree.shelf(tree.card(0, "mpt3sas", "0000:3b:00.0"), "0:0:8:0", "0x3001438000000000", "ACME", "VirtualSES", names)
        for name in names.values():
            tree.file("{}/{}/status".format(shelf, name), "unsupported")
        self.assertSame(tree.look(), document([], []))

    def test_an_enclosure_without_numbers(self):
        """Older Linux does not tell the number of a bay, and some makers give all of them the same one."""
        for numbered in (False, True):
            tree, names = Tree(self), {slot: "ArrayDevice{:02}".format(slot) for slot in range(4)}
            shelf = tree.shelf(tree.card(0, "mpt3sas", "0000:3b:00.0"), "0:0:8:0", "0x500093d012345678", "ACME", "JBOD 4", names)
            for name in names.values():
                place = "{}/{}/slot".format(shelf, name)
                tree.file(place, 0) if numbered else tree.remove(place)
            empty = [line("0x500093d012345678", slot, name, state="empty") for slot, name in names.items()]
            self.assertSame(tree.look(), document(empty, [("0x500093d012345678", "ACME", "JBOD 4", 4, 0, 1)]))

    def test_a_card_that_looks_like_several(self):
        """Each half of it counts its disks from 0. They still get bays of their own."""
        tree = Tree(self)
        for host in (0, 1):
            place = tree.card(host, "isci", "0000:05:00.0")
            for number in range(2):
                name, serial = letters(host * 2 + number), "S5SATA{:04}".format(host * 2 + number)
                tree.disk(name, place, "{}:0:{}:0".format(host, number), "Made Up SSD 1.9T", serial, "", 3750748848, "ATA")
        names = ("0:0:0:0", "0:0:1:0", "1:0:0:0", "1:0:1:0")
        self.assertSame(tree.look(), document([
            line("inside", number, "0000:05:00.0 " + name, letters(number), "Made Up SSD 1.9T", "S5SATA{:04}".format(number), 1920383410176)
            for number, name in enumerate(names)], [("inside", "", "", 4, 1, 0)]))

    def test_two_disks_at_the_same_place(self):
        """That cannot be. But if it ever is, both of them are written, and no bay twice."""
        disks = {serial: states.Disk(["sda"], serial, "", "", 1, "running", "somewhere") for serial in ("S5SATA0000", "S5SATA0001")}
        boxes, places = [], {}
        states.the_rest(boxes, disks, places)
        self.assertEqual({slot: bay.disk.key for slot, bay in boxes[0].bays.items()}, {0: "S5SATA0000", 1: "S5SATA0001"})
        self.assertEqual(places, {"somewhere": 0})

    def test_a_disk_that_only_the_card_can_place(self):
        """The enclosure does not say which disk is in its last bay, the card does. That only helps where both count alike."""
        for first in (0, 1):
            tree, box = Tree(self), "0x500093d012345678"
            host = tree.card(0, "mpt3sas", "0000:3b:00.0")
            shelf = tree.shelf(host, "0:0:9:0", box, "DELL", "MD1400", {first + slot: "Slot {}".format(slot) for slot in range(3)})
            for slot in range(3):
                place = "{}/port-0:0/end_device-0:0:{}".format(host, slot)
                disk = tree.disk(letters(slot), place, "0:0:{}:0".format(slot), "ST16000NM002G", "ZL2T{:04}".format(slot), "")
                tree.files("/sys/class/sas_device/end_device-0:0:{}".format(slot), enclosure_identifier=box, bay_identifier=slot)
                tree.file("{}/Slot {}/status".format(shelf, slot), "OK")
                if slot < 2:
                    tree.into(shelf, "Slot {}".format(slot), disk)
            disks = [(letters(slot), "ST16000NM002G", "ZL2T{:04}".format(slot), 16000900661248) for slot in range(3)]
            bays, boxes = [line(box, first + slot, "Slot {}".format(slot), *disks[slot]) for slot in range(3)], [(box, "DELL", "MD1400", 3, 0, 1)]
            if first:
                bays[2] = line(box, 3, "Slot 2", state="unknown", why="this server does not see the disk")
                bays.append(line("inside", 0, "0000:3b:00.0 0:2:0", *disks[2]))
                boxes.append(("inside", "", "", 1, 1, 0))
            self.assertSame(tree.look(), document(bays, boxes), "the first bay is number {}".format(first))

    def test_strange_signs_in_a_name(self):
        """Nobody must be able to break the file with the name of a disk."""
        tree = Tree(self)
        model = 'Odd "disk" \\ {a="b"}\x07\x00 \u00e9'.encode() + b"\xff\n1"
        tree.disk("sda", tree.card(0, "ahci", "0000:00:17.0"), "0:0:0:0", "", 'X"\\', "", 3750748848, "ATA")
        tree.file("/sys/block/sda/device/model", model)
        self.assertSame(tree.look(), document(
            [line("inside", 0, "0000:00:17.0 0:0:0", "sda", 'Odd \\"disk\\" \\\\ {a=\\"b\\"} \u00e9\ufffd 1', 'X\\"\\\\', 1920383410176)], [("inside", "", "", 1, 1, 0)]))

    def test_the_degrees_of_plain_disks(self):
        """Linux reads them itself where the module "drivetemp" is loaded. Other sensors are none of our business."""
        tree = Tree(self)
        place = tree.disk("sda", tree.card(0, "ahci", "0000:00:17.0"), "0:0:0:0", "ST16000NM002G", "ZL2T0000", "")
        for number, (name, heat) in enumerate((("drivetemp", 31000), ("coretemp", 77000))):
            chip = "{}/hwmon/hwmon{}".format(place, number)
            tree.files(chip, name=name, temp1_input=heat)
            tree.link(chip + "/device", place)
            tree.link("/sys/class/hwmon/hwmon{}".format(number), chip)
        self.assertSame(tree.look(), document(
            [line("inside", 0, "0000:00:17.0 0:0:0", "sda", "ST16000NM002G", "ZL2T0000", 16000900661248)], [("inside", "", "", 1, 1, 0)], heats=[("inside", 0, 31)]))


class TheCardKnows(Compared):
    """Nobody loaded the kernel module "ses", or the backplane has none. The SAS card knows the numbers of the bays as well."""

    def test_bays_from_the_card(self):
        tree = Tree(self)
        tree.server("Supermicro", "SSG-540P-E1CTR36L")
        host = tree.card(0, "mpt3sas", "0000:3b:00.0")
        for number, slot in enumerate((0, 1, 5, 11)):
            place = "{}/port-0:0/expander-0:0/port-0:0:{}/end_device-0:0:{}".format(host, number, number)
            tree.disk(letters(number), place, "0:0:{}:0".format(number), "ST16000NM002G", "ZL2T{:04}".format(slot), "5000c500a1b2{:04x}".format(slot * 4))
            tree.files("/sys/class/sas_device/end_device-0:0:{}".format(number), enclosure_identifier="0x500304801234567f", bay_identifier=slot)
        tree.files("/sys/class/sas_expander/expander-0:0", vendor_id="SMC", product_id="SC846-P")
        bays = {
            slot: line("0x500304801234567f", slot, "bay {}".format(slot), letters(number), "ST16000NM002G", "ZL2T{:04}".format(slot), 16000900661248)
            for number, slot in enumerate((0, 1, 5, 11))}
        self.assertSame(tree.look(NOW - HOUR), document(list(bays.values()), [("0x500304801234567f", "Supermicro", "SSG-540P-E1CTR36L", 4, 1, 0)], NOW - HOUR))
        # One is pulled out. The card only knows bays with a disk, so after a while nobody knows this one any more.
        tree.pull("sdc")
        gone = line("0x500304801234567f", 5, "bay 5", "sdc", "ST16000NM002G", "ZL2T0005", 16000900661248, state="warn", why="taken out")
        nothing, box = line("0x500304801234567f", 5, "bay 5", state="empty"), ("0x500304801234567f", "Supermicro", "SSG-540P-E1CTR36L", 4, 1, 0)
        for later, five, room in ((0, gone, 4), (DAY, nothing, 4), (8 * DAY, "", 3)):
            wanted = [bays[0], bays[1], five, bays[11]]
            self.assertSame(tree.look(NOW + later), document([one for one in wanted if one], [box[:3] + (room,) + box[4:]], NOW + later))

    def test_two_names_for_the_same_box(self):
        """The first time the module is missing, the second time it is there: the shelf stays the same, and nothing is gone."""
        tree = Tree(self)
        host = tree.card(0, "mpt3sas", "0000:3b:00.0")
        places = []
        for slot in range(3):
            place = "{}/port-0:0/expander-0:0/port-0:0:{}/end_device-0:0:{}".format(host, slot, slot)
            places.append(tree.disk(letters(slot), place, "0:0:{}:0".format(slot), "ST16000NM002G", "ZL2T{:04}".format(slot), "5000c500a1b2{:04x}".format(slot * 4)))
        shelf = "/sys/class/enclosure/0:0:9:0"
        disks = [("ST16000NM002G", "ZL2T{:04}".format(slot), 16000900661248) for slot in range(3)]
        self.assertSame(tree.look(NOW - HOUR), document(
            [line("inside", slot, "0000:3b:00.0 0:{}:0".format(slot), letters(slot), *disks[slot]) for slot in range(3)], [("inside", "", "", 3, 1, 0)], NOW - HOUR))
        tree.shelf(host, "0:0:9:0", "0x500093d012345678", "DELL", "MD1400", {slot: "{:02}".format(slot) for slot in range(12)})
        for slot in range(3):
            tree.into(shelf, "{:02}".format(slot), places[slot])
        bays = [line("0x500093d012345678", slot, "{:02}".format(slot), letters(slot), *disks[slot]) for slot in range(3)]
        bays += [line("0x500093d012345678", slot, "{:02}".format(slot), state="empty") for slot in range(3, 12)]
        self.assertSame(tree.look(), document(bays, [("0x500093d012345678", "DELL", "MD1400", 12, 0, 1)]))


class ASmallServer(Compared):
    """Three disks in a shelf of four bays, in a pool, and one NVMe disk in the server itself."""

    def server(self):
        tree, pool = Tree(self), Pool("tank", {"raidz1-0": ["/dev/sd{}1".format(name) for name in "abc"]})
        host = tree.card(0, "mpt3sas", "0000:3b:00.0")
        self.shelf = tree.shelf(host, "0:0:9:0", "0x500093d012345678", "DELL", "MD1400", {slot: "Slot {}".format(slot) for slot in range(4)})
        for slot in range(3):
            name, place = letters(slot), "{}/port-0:0/end_device-0:0:{}".format(host, slot)
            tree.into(self.shelf, "Slot {}".format(slot), tree.disk(
                name, place, "0:0:{}:0".format(slot), "ST16000NM002G", "ZL2T{:04}".format(slot), "5000c500a1b2{:04x}".format(slot * 4), parts=(name + "1",)))
        tree.nvme(0, "0000:41:00.0", "Made Up NVMe 3.84TB", "S6NVME0000", heat=34850)
        zpool(tree, pool)
        return tree, pool

    def expected(self, now=NOW, heats=(("inside", 0, 34.9),), nvme=None, **changes):
        """The whole file when all is well, but for the bays in `changes`, and `nvme` for what is different about that disk."""
        lines = []
        for slot in range(4):
            about = dict(device=letters(slot), model="ST16000NM002G", serial="ZL2T{:04}".format(slot), size=16000900661248, group="tank / raidz1-0")
            about = dict(about if slot < 3 else {"state": "empty"}, **changes.get("b{}".format(slot), {}))
            lines.append(line("0x500093d012345678", slot, "Slot {}".format(slot), **about))
        lines.append(line("inside", 0, "0000:41:00.0", "nvme0n1", "Made Up NVMe 3.84TB", "S6NVME0000", 3840755982336, **nvme or {}))
        return document(lines, [("0x500093d012345678", "DELL", "MD1400", 4, 0, 1), ("inside", "", "", 1, 1, 0)], now, heats=heats)


class Silence(ASmallServer):
    """Somebody does not answer. Everybody else is written all the same."""

    MUTE = dict(state="unknown", why="zpool does not answer, so nobody knows whether a pool has trouble with this disk")

    def setUp(self):
        limits = {"ENCLOSURE": 0.5, "ZPOOL": 0.5, "RAID": 0.5, "HEALTH": 0.5, "HEAT": 0.5, "HEALTH_SPAN": 1}
        for name, seconds in limits.items():
            self.addCleanup(setattr, states, name, getattr(states, name))
            setattr(states, name, seconds)

    def quick(self, tree, now=NOW):
        """One look, which must not take longer than the longest limit and a little."""
        began = time.monotonic()
        text = tree.look(now)
        self.assertLess(time.monotonic() - began, 5)
        return text

    def test_zpool_hangs(self):
        """It does that when a pool is stuck. For five minutes its last word counts. After that nobody knows, but what was broken stays broken."""
        tree, pool = self.server()
        pool.leaves["/dev/sdb1"].update(state="FAULTED", aux="ERR_EXCEEDED")
        zpool(tree, pool)
        broken = dict(state="failed", why="too many errors")
        self.assertSame(self.quick(tree), self.expected(b1=broken))
        tree.hang("zpool status -P")
        self.assertSame(self.quick(tree, NOW + 4 * MINUTE), self.expected(NOW + 4 * MINUTE, b1=broken))
        silent = dict(state="unknown", why="zpool has not answered since 2026-12-24 00:00")
        for later in (6 * MINUTE, DAY):
            self.assertSame(self.quick(tree, NOW + later), self.expected(NOW + later, b0=silent, b1=broken, b2=silent))
        zpool(tree, pool)
        self.assertSame(self.quick(tree, NOW + DAY + MINUTE), self.expected(NOW + DAY + MINUTE, b1=broken))

    def test_zpool_hangs_from_the_beginning(self):
        """Linux likes these disks. But one of them may be broken for a pool, and the one who knows it says nothing."""
        tree, _ = self.server()
        tree.hang("zpool status -P")
        self.assertSame(self.quick(tree), self.expected(b0=dict(group="", **self.MUTE), b1=dict(group="", **self.MUTE), b2=dict(group="", **self.MUTE), nvme=self.MUTE))
        tree.forget("zpool status -P")  # Nobody uses ZFS here after all.
        alone = dict(group="")
        self.assertSame(self.quick(tree, NOW + MINUTE), self.expected(NOW + MINUTE, b0=alone, b1=alone, b2=alone))

    def test_the_new_zpool_hangs(self):
        """It is asked for its old language as well, and that one answers."""
        tree, pool = self.server()
        zpool(tree, pool, version="2.3.0-1")
        tree.hang("zpool status -j --json-int")
        self.assertSame(self.quick(tree), self.expected())

    def test_an_enclosure_gets_stuck(self):
        """It answers for the first bays and then not any more. The kernel lets nobody go who waits for it."""
        tree, _ = self.server()
        tree.look(NOW - MINUTE)
        place = self.shelf + "/Slot 1/status"
        tree.remove(place)
        os.mkfifo(str(tree.at(place)))
        self.assertSame(self.quick(tree), self.expected(), "for a while its last word counts")
        # The disks work, and ZFS uses them. Whether the last bay is still empty, nobody knows.
        now = NOW + 10 * MINUTE
        self.assertSame(self.quick(tree, now), self.expected(now, b3=dict(state="unknown", why="the enclosure says nothing")))

    def test_everything_hangs(self):
        tree, _ = self.server()
        for command in (
                "zpool status -P", "perccli64 /call show all J nolog", "ssacli ctrl all show config detail", "nvme smart-log -o json /dev/nvme0",
                "smartctl -n standby -j -H -A /dev/sda"):
            tree.hang(command)
        for place in (self.shelf + "/Slot 0/status", "/sys/class/hwmon/hwmon0/temp1_input"):
            tree.remove(place)
            os.mkfifo(str(tree.at(place)))
        mute = dict(group="", **self.MUTE)
        nothing = dict(state="unknown", why="the enclosure says nothing")
        self.assertSame(self.quick(tree), self.expected(heats=(), b0=mute, b1=mute, b2=mute, b3=nothing, nvme=self.MUTE))
        self.assertEqual(self.programs(tree), [], "all of them were stopped")

    @staticmethod
    def programs(tree):
        """Programs that are still busy with this tree."""
        found = []
        for process in os.listdir("/proc"):
            with contextlib.suppress(OSError):
                command = (Path("/proc") / process / "cmdline").read_bytes().replace(b"\0", b" ").decode() if process.isdigit() else ""
                if str(tree.folder) in command and int(process) != os.getpid():
                    found.append(command)
        return found

    def test_one_in_trouble_does_not_harm_the_others(self):
        """An answer of a kind that nobody has seen yet makes a part of the script fail. The rest is written, and the log says what happened."""
        def fails(_):
            raise KeyError("never seen before")

        tree, _ = self.server()
        self.addCleanup(setattr, states, "of_text", states.of_text)
        states.of_text = fails
        with contextlib.redirect_stderr(io.StringIO()) as log:
            text = self.quick(tree)
        mute = dict(group="", **self.MUTE)
        self.assertSame(text, self.expected(b0=mute, b1=mute, b2=mute, nvme=self.MUTE))
        self.assertIn("disk-states: no answer from zfs:\nTraceback", log.getvalue())
        self.assertIn("never seen before", log.getvalue())

    def test_a_program_that_does_not_die(self):
        """It waits for the kernel, which waits for a disk. It is remembered, and not started once more."""
        real = os.killpg
        self.addCleanup(setattr, os, "killpg", real)
        os.killpg = lambda process, what: None
        server = states.Server()
        began = time.monotonic()
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", ResourceWarning)  # Python does not like it either that a program is left behind.
            self.assertEqual(server.run("sleep", ["sleep", "60"], 0.1), ("", None))
        self.assertLess(time.monotonic() - began, 5)
        process, since = server.hanging["sleep"]
        try:
            self.assertEqual(states.begun(process), since)
            self.assertEqual(states.Server(hanging=server.hanging).run("sleep", ["echo", "again"], 5), ("", None))
        finally:
            real(process, states.signal.SIGKILL)
            os.waitpid(process, 0)

    def test_nobody_begins_anything_after_the_end(self):
        """When the time is over, a part that is still busy loses its program and gets no other one."""
        server, said = states.Server(), []
        busy = threading.Thread(target=lambda: said.extend(server.run("sleep {}".format(number), ["sleep", "60"], 60) for number in range(2)))
        busy.start()
        until = time.monotonic() + 10
        while not server.running and time.monotonic() < until:
            time.sleep(0.01)
        server.end_all()
        busy.join(10)
        self.assertFalse(busy.is_alive())
        self.assertEqual([text for text, _ in said], ["", ""])
        self.assertEqual((server.running, server.hanging), ({}, {}))

    def test_where_programs_are(self):
        """The makers of RAID controllers put their tools where nobody looks."""
        tree = Tree(self)
        tool = tree.folder / "perccli64"
        tool.write_text("#!/bin/sh\necho hello\n")
        self.addCleanup(states.PLACES.update, dict(states.PLACES))
        states.PLACES.update(perccli64=str(tool), storcli64=str(tool) + "x")
        server = states.Server()
        self.assertEqual(server.program("perccli64"), "", "nobody can start it")
        tool.chmod(0o755)
        self.assertEqual([server.program(name) for name in ("perccli64", "storcli64", "no-such-program")], [str(tool), "", ""])
        self.assertEqual(server.ask([server.program("perccli64")], 10), "hello\n")
        self.assertIsNone(server.ask([str(tool) + "x"], 10))
        self.assertTrue(server.program("sh").endswith("/sh"))
        self.assertEqual(states.Server(str(tree.root)).program("sh"), "", "a made-up server has only made-up programs")

    def test_a_program_that_nobody_can_stop(self):
        """The kernel may keep one that waits for a sick disk. It is not started again and again then, but it is once it is gone."""
        tree, pool = self.server()
        tree.look()
        stuck = subprocess.Popen(["sleep", "60"])
        self.addCleanup(stuck.wait)
        self.addCleanup(stuck.kill)
        kept = {"zpool status -P": [stuck.pid, states.begun(stuck.pid)]}
        tree.answer("zpool status -P", "never read")
        server = states.Server(str(tree.root), str(tree.answers), kept)
        self.assertIs(states.zfs(server), False)
        self.assertEqual(server.hanging, kept)
        stuck.kill()
        stuck.wait()
        zpool(tree, pool)
        server = states.Server(str(tree.root), str(tree.answers), kept)
        self.assertEqual(server.hanging, {})
        self.assertEqual(len(states.zfs(server)["members"]), 3)
        # A number of a process is used again. Another program is not the one that got stuck.
        self.assertEqual(states.Server(str(tree.root), str(tree.answers), {"zpool status -P": [os.getpid(), "1"]}).hanging, {})


class Health(Compared):
    """smartctl and nvme, where somebody installed them."""

    SMART = {
        "smartctl": {"version": [7, 3], "exit_status": 0}, "device": {"name": "/dev/sda", "protocol": "SCSI"}, "smart_status": {"passed": True},
        "temperature": {"current": 31}}
    NVME = {"critical_warning": 0, "temperature": 308, "avail_spare": 100, "spare_thresh": 10, "percent_used": 3, "media_errors": 0, "num_err_log_entries": 12}

    def server(self):
        tree = Tree(self)
        host = tree.card(0, "ahci", "0000:00:17.0")
        for number in range(3):
            tree.disk(letters(number), host, "0:0:{}:0".format(number), "Made Up SSD 1.9T", "S5SATA{:04}".format(number), "", 3750748848, "ATA")
        tree.nvme(0, "0000:41:00.0", "Made Up NVMe 3.84TB", "S6NVME0000")
        for number in range(3):
            self.smart(tree, number)
        self.nvme(tree)
        return tree

    def smart(self, tree, number, **changes):
        tree.answer("smartctl -n standby -j -H -A /dev/" + letters(number), json.dumps(dict(self.SMART, **changes)))

    def nvme(self, tree, **changes):
        tree.answer("nvme smart-log -o json /dev/nvme0", json.dumps(dict(self.NVME, **changes)))

    def said(self, tree, now=NOW):
        """Why -> only of those bays where something is wrong, and the degrees of all."""
        tree.look(now)
        bays = tree.boxes[0].bays
        return {slot: bay.state() for slot, bay in bays.items() if bay.state() != ("ok", "")}, {slot: bay.heat for slot, bay in bays.items() if bay.heat is not None}

    def test_healthy(self):
        self.assertEqual(self.said(self.server()), ({}, {0: 31, 1: 31, 2: 31, 3: 35}))

    def test_disks_that_worry_about_themselves(self):
        tree = self.server()
        self.smart(tree, 0, smart_status={"passed": False}, smartctl={"exit_status": 8})
        self.smart(tree, 1, smartctl={"exit_status": 16})
        self.smart(tree, 2, smartctl={"exit_status": 64 + 128 + 32})  # Something in the log of long ago.
        self.nvme(tree, critical_warning=1 + 4, media_errors=7)
        self.assertEqual(self.said(tree)[0], {
            0: ("warn", "predicted failure"), 1: ("warn", "one of its SMART values is below its limit"),
            3: ("warn", "its reliability is degraded, its spare blocks run out, 7 media errors")})
        self.nvme(tree, critical_warning={"value": 8, "available_spare": 0, "ro": 1})  # As newer versions write it.
        self.assertEqual(self.said(tree, NOW + HOUR)[0][3], ("failed", "read-only"))

    def test_smartctl_alone(self):
        """It knows NVMe disks as well."""
        tree = self.server()
        tree.forget("nvme smart-log -o json /dev/nvme0")
        tree.answer("smartctl -n standby -j -H -A /dev/nvme0", json.dumps(dict(
            self.SMART, temperature={"current": 41}, smart_status={"passed": False}, nvme_smart_health_information_log={"critical_warning": 1, "media_errors": 1})))
        self.assertEqual(self.said(tree), ({3: ("warn", "predicted failure, its spare blocks run out, 1 media error")}, {0: 31, 1: 31, 2: 31, 3: 41}))

    def test_disks_are_asked_every_half_an_hour(self):
        tree = self.server()
        self.said(tree)
        self.smart(tree, 0, smart_status={"passed": False}, temperature={"current": 55})
        self.assertEqual(self.said(tree, NOW + 29 * MINUTE), ({}, {0: 31, 1: 31, 2: 31, 3: 35}))
        self.assertEqual(self.said(tree, NOW + 30 * MINUTE), ({0: ("warn", "predicted failure")}, {0: 55, 1: 31, 2: 31, 3: 35}))

    def test_a_disk_that_sleeps_or_says_nothing(self):
        """What it said before still counts: nobody wakes it up to ask."""
        tree = self.server()
        self.smart(tree, 0, smart_status={"passed": False})
        self.said(tree)
        tree.answer("smartctl -n standby -j -H -A /dev/sda", json.dumps({"smartctl": {"exit_status": 2, "messages": [{"string": "Device is in STANDBY mode, exit(2)"}]}}))
        tree.answer("smartctl -n standby -j -H -A /dev/sdb", "")
        tree.answer("smartctl -n standby -j -H -A /dev/sdc", "smartctl: invalid option -- 'j'")
        tree.answer("nvme smart-log -o json /dev/nvme0", "[]")
        self.assertEqual(self.said(tree, NOW + HOUR), ({0: ("warn", "predicted failure")}, {0: 31, 1: 31, 2: 31, 3: 35}))

    def test_one_slow_disk_does_not_use_up_the_whole_run(self):
        """There is only so much time in one run. The others are asked in the next one, and the slow one waits until its half hour is over."""
        for name, seconds in (("HEALTH", 0.3), ("HEALTH_SPAN", 0.1)):
            self.addCleanup(setattr, states, name, getattr(states, name))
            setattr(states, name, seconds)
        tree = self.server()
        tree.hang("smartctl -n standby -j -H -A /dev/sda")
        self.assertEqual(self.said(tree), ({}, {}))
        self.assertEqual(self.said(tree, NOW + MINUTE), ({}, {1: 31, 2: 31, 3: 35}))


class TheScript(ASmallServer):
    """The script itself, started like the timer starts it."""

    def run_it(self, tree, *options, **more):
        """Comes back with its code at the end, and with what it printed."""
        process = tree.start(*options, **more)
        text, trouble = process.communicate(timeout=60)
        return process.returncode, text, trouble

    def files(self, folder):
        """Everything below a folder: what it is, how old, whose, and what is in it."""
        found = {}
        for path in sorted(folder.rglob("*")):
            about = path.lstat()
            inside = os.readlink(str(path)) if path.is_symlink() else hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else ""
            found[str(path)] = (about.st_mode, about.st_uid, about.st_size, about.st_mtime_ns, about.st_ctime_ns, inside)
        return found

    def places(self, tree):
        out = tree.folder / "metrics"
        out.mkdir()
        return out, out / "disks.prom", tree.folder / "disks.json"

    def storage(self):
        """The same server with an answer of every tool."""
        tree, _ = self.server()
        perc = Perc()
        perc.drive(0)
        perc.installed(tree)
        tree.answer("ssacli ctrl all show config detail", "\nError: No controllers detected.\n")
        for name in "abc":
            tree.answer("smartctl -n standby -j -H -A /dev/sd" + name, json.dumps(Health.SMART))
        tree.answer("nvme smart-log -o json /dev/nvme0", json.dumps(Health.NVME))
        tree.array("md0", "raid1", {"nvme0n1": ("in_sync", 0)}, 1)
        return tree

    def test_a_machine_without_any_of_this(self):
        """It writes a file all the same: that is how everybody knows that somebody looked. In the first try not even /sys is there."""
        for name in ("sys", ""):
            tree = Tree(self)
            if name:
                shutil.rmtree(str(tree.root / name))
            out, metrics, memory = self.places(tree)
            began = int(time.time())
            self.assertEqual(self.run_it(tree, "--out", metrics, "--memory", memory), (0, "", ""))
            text = metrics.read_text()
            looked = int(text.split()[-1])
            self.assertTrue(began <= looked <= time.time() + 1)
            self.assertEqual(text, document([], [], looked))
            self.assertEqual(sorted(os.listdir(str(out))), ["disks.prom"])
            self.assertEqual((metrics.stat().st_mode & 0o777, memory.stat().st_mode & 0o777), (0o644, 0o600))
            self.assertEqual(self.run_it(tree, "--show"), (0, "This server has no disk that somebody could pull out of a bay, or Linux does not know it.\n", ""))

    def test_two_runs_like_the_timer_starts_them(self):
        tree = self.storage()
        out, metrics, memory = self.places(tree)
        self.assertEqual(self.run_it(tree, "--out", metrics, "--memory", memory), (0, "", ""))
        first = metrics.read_text()
        self.assertEqual(json.loads(memory.read_text())["version"], 1)
        tree.pull("sdb")
        tree.file("/sys/class/enclosure/0:0:9:0/Slot 1/status", "not installed")
        self.assertEqual(self.run_it(tree, "--out", metrics, "--memory", memory), (0, "", ""))
        second = metrics.read_text()
        about = 'slot="1",bay="Slot 1",device="sdb",model="ST16000NM002G",serial="ZL2T0001",bytes="16000900661248",group="tank / raidz1-0",'
        self.assertIn(about + 'state="ok",why=""', first)
        self.assertRegex(second, about + r'state="failed",why="gone since [\d-]+ [\d:]+"')
        self.assertEqual(sorted(os.listdir(str(out))), ["disks.prom"])
        self.assertEqual([one for one in os.listdir(str(tree.folder)) if one.endswith(".new")], [])

    SPY = """
import json, os, runpy, sys
seen = []

def hook(event, about):
    if event == "open" and about[2] & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND):
        seen.append(["write", str(about[0])])
    elif event == "subprocess.Popen":
        seen.append(["start", str(about[1][0])])
    elif event in ("os." + what for what in "chmod chown link mkdir remove rename rmdir symlink system truncate utime".split()) or event.startswith("socket."):
        seen.append([event, str(about[0])])

sys.argv, sys.dont_write_bytecode = sys.argv[1:], True
sys.addaudithook(hook)
try:
    runpy.run_path(sys.argv[0], run_name="__main__")
finally:
    print(json.dumps(seen))
"""

    def test_nothing_but_its_two_files_is_written(self):
        """Not below --root, nor anywhere else. The second part watches everything that Python itself opens, moves or starts."""
        tree = self.storage()
        out, metrics, memory = self.places(tree)
        before = self.files(tree.root), self.files(tree.answers)
        self.assertEqual(self.run_it(tree, "--out", metrics, "--memory", memory), (0, "", ""))
        self.assertEqual(self.run_it(tree, "--show", "--memory", memory)[0], 0)
        self.assertEqual((self.files(tree.root), self.files(tree.answers)), before)
        self.assertEqual(sorted(os.listdir(str(tree.folder))), ["answers", "disks.json", "metrics", "root"])
        if sys.version_info < (3, 8):
            return
        code, text, trouble = self.run_it(tree, "--out", metrics, "--memory", memory, before=["-c", self.SPY])
        self.assertEqual((code, trouble), (0, ""))
        seen = [tuple(one) for one in json.loads(text)]
        self.assertEqual({name for what, name in seen if what == "start"}, {"cat", "grep"})
        # A number is a file that is open already.
        self.assertEqual([(what, name) for what, name in seen if what != "start" and name != os.devnull and not name.isdigit()], [
            ("write", str(metrics) + ".new"), ("os.rename", str(metrics) + ".new"), ("write", str(memory) + ".new"), ("os.rename", str(memory) + ".new")])

    def test_every_command_only_reads(self):
        """This list is complete. Whoever adds a command has to look at it twice: none of them may change a disk, a pool or a light."""
        tree, asked = self.storage(), []

        class Listening(states.Server):
            def run(self, what, command, seconds):
                asked.append(what)
                return super().run(what, command, seconds)

        perc = Perc()
        perc.drive(0, State="Rbld")
        perc.drive(1, State="Cpybck")
        for program in ("storcli64", "perccli2"):
            for command in os.listdir(str(tree.answers)):
                if command.startswith("perccli"):
                    tree.forget(command)
            perc.installed(tree, program)
            tree.answer(program + " /call show J", perc.answers(perc.all()))
            tree.answer(program + " /call/eall/sall show all J", perc.answers(perc.details()))
            for version in ("2.1.15-1", "2.3.0-1"):
                tree.file("/sys/module/zfs/version", version)
                states.look(Listening(str(tree.root), str(tree.answers)), {}, NOW)
        self.assertEqual(sorted(set(asked)), sorted([
            "enclosure 0:0:9:0", "temperatures", "zpool status -P", "zpool status -j --json-int", "ssacli ctrl all show config detail",
            "storcli64 /call show all J nolog", "storcli64 /call/eall/sall show all J nolog",
            "storcli64 /call/eall/sall show rebuild J nolog", "storcli64 /call/eall/sall show copyback J nolog",
            "perccli2 /call show J", "perccli2 /call/eall/sall show all J", "perccli2 /call/eall/sall show rebuild J", "perccli2 /call/eall/sall show copyback J",
            "smartctl -n standby -j -H -A /dev/sda", "smartctl -n standby -j -H -A /dev/sdb", "smartctl -n standby -j -H -A /dev/sdc",
            "nvme smart-log -o json /dev/nvme0"]))

    def test_two_runs_at_the_same_time(self):
        """The first one waits for a command. The second one sees that and leaves without touching anything."""
        tree = self.storage()
        out, metrics, memory = self.places(tree)
        answer = (tree.answers / "zpool status -P").read_text()
        tree.hang("zpool status -P")
        first = tree.start("--out", metrics, "--memory", memory)
        self.addCleanup(lambda: first.poll() is None and (first.kill(), first.communicate()))
        until = time.monotonic() + 15
        while True:  # Until the first one reads from the pipe, nobody can open its other end.
            try:
                pipe = os.open(str(tree.answers / "zpool status -P"), os.O_WRONLY | os.O_NONBLOCK)
                break
            except OSError:
                self.assertLess(time.monotonic(), until, "the first one never began")
                time.sleep(0.05)
        self.assertEqual(self.run_it(tree, "--out", metrics, "--memory", memory), (0, "", "disk-states: another run is still busy\n"))
        self.assertEqual(os.listdir(str(out)), [])
        os.write(pipe, answer.encode())
        os.close(pipe)
        self.assertEqual(first.communicate(timeout=30) + (first.returncode,), ("", "", 0))
        self.assertIn('serial="ZL2T0000",bytes="16000900661248",group="tank / raidz1-0",state="ok"', readable(metrics.read_text()))

    def test_a_memory_that_is_of_no_use(self):
        """Half a file after a power cut, one of somebody else, or one with something else inside. It starts anew and does not get stuck."""
        for damaged in ("", "{", "[]", '{"version": 2}', '{"version": 1, "bays": {"x": {"0": {}}}, "words": 7}', '{"version": 1, "bays": 7, "health": []}'):
            tree = self.storage()
            out, metrics, memory = self.places(tree)
            memory.write_text(damaged)
            code, text, _ = self.run_it(tree, "--out", metrics, "--memory", memory)
            self.assertEqual((code, text), (0, ""), damaged)
            self.assertIn('serial="ZL2T0001",bytes="16000900661248",group="tank / raidz1-0",state="ok"', readable(metrics.read_text()), damaged)
            self.assertEqual(self.run_it(tree, "--out", metrics, "--memory", memory), (0, "", ""), damaged)

    def test_a_folder_that_is_not_there(self):
        tree = Tree(self)
        out, metrics, memory = self.places(tree)
        code, text, trouble = self.run_it(tree, "--out", out / "missing" / "disks.prom", "--memory", memory)
        self.assertEqual((code, text), (1, ""))
        self.assertEqual(trouble, "disk-states: cannot write {}: No such file or directory\n".format(out / "missing" / "disks.prom"))

    def test_what_it_does_not_understand(self):
        for options in ((), ("--out", "x", "--show"), ("--write",)):
            code, text, trouble = self.run_it(Tree(self), *options)
            self.assertEqual((code, text), (2, ""))
            self.assertIn("usage: disk-states.py", trouble)
