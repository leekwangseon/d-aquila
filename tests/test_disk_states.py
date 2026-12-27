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
from unittest import mock


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "disk-states.py"
_spec = importlib.util.spec_from_file_location("disk_states", str(SCRIPT))
states = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(states)

PRINT = hashlib.sha256(SCRIPT.read_bytes()).hexdigest()[:12]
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
        self.memory, self.boxes, self.notes, self.short, self.hidden = {}, [], [], {}, []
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
        self.file(os.path.dirname(place) + "/class", "0x010700")
        self.link("/sys/bus/pci/devices/" + pci, os.path.dirname(place))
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
        if heat:  # Older Linux gives the sensor to the PCI card, and newer Linux to the disk.
            self.files(place + "/hwmon{}".format(number), name="nvme", temp1_input=heat)
            self.link(place + "/hwmon{}/device".format(number), place if number % 2 else os.path.dirname(os.path.dirname(place)))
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

    def look(self, now=NOW, trouble=""):
        """One run, like the timer starts it. Comes back with the text for node_exporter. `trouble`: what the log has to say."""
        server = states.Server(str(self.root), str(self.answers))
        with contextlib.redirect_stderr(io.StringIO()) as log:
            self.boxes, memory, self.notes = states.look(server, self.memory, now)
        if trouble not in log.getvalue() or bool(trouble) != bool(log.getvalue()):
            raise AssertionError("this is in the log: " + log.getvalue())
        self.memory = json.loads(json.dumps(memory, sort_keys=True))  # It lies in a file until the next run.
        self.short, self.hidden = memory["short"], memory["hidden"]  # Most tests are about the bays, and these have tests of their own.
        self.checks = "".join(line + "\n" for name, _, found in states.about_checks(memory["checks"]) for line in found)
        readable(self.checks or "nothing 0\n")
        lines = readable(states.metrics(self.boxes, now, {}, [], {})).splitlines(True)
        self.worn = "".join(line for line in lines if line.startswith("d_aquila_disk_worn_"))
        return "".join(line for line in lines if "d_aquila_disk_worn_" not in line)

    def run(self, now=NOW):
        """The bays of the only box after one run."""
        self.look(now)
        return self.boxes[0].bays

    def start(self, *options, before=()):
        """The script itself, as a process."""
        command = [sys.executable] + list(before) + [str(SCRIPT), "--root", str(self.root), "--commands", str(self.answers)] + [str(option) for option in options]
        return subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)


class Pool:
    """A ZFS pool, and what zpool prints about it: text in all versions, JSON since 2.3.

    `vdevs` is what it is made of: "raidz2-0" -> paths. Each disk is a dictionary in `leaves`, so that a test can break one.
    `filled`: the percent of a resilver. `rebuilt`: the same for a single group, such as {"mirror-0": 12.5}. A `new` one was never
    looked over."""

    AUX = {
        "ERR_EXCEEDED": "too many errors", "OPEN_FAILED": "cannot open", "CORRUPT_DATA": "corrupted data", "EXTERNAL": "external device fault"}

    def __init__(self, name, vdevs, spares=(), special=None, logs=None, cache=()):
        self.name, self.leaves, self.filled, self.rebuilt, self.new = name, {}, None, {}, False
        self.mended, self.damaged, self.scrubbed = 0, 0, NOW - 10 * DAY  # What the last check repaired, how many errors are left, and when it ended.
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
        scans = ["scrub repaired {} in 10:12:13 with {} errors on {}".format("{}K".format(self.mended // 1024) if self.mended else "0B", self.damaged, time.ctime(self.scrubbed))]
        if self.filled is not None or self.rebuilt:
            busy = ("resilver{} in progress since Wed Dec 23 21:12:01 2026\n\t61.2T / 612T scanned at 5.80G/s, 21.4T / 612T issued at 2.03G/s\n"
                    "\t1.05T resilvered, {:.2f}% done, 3 days 09:14:42 to go")
            scans = [busy.format("", self.filled)] if self.filled is not None else []
            scans += [busy.format(" ({})".format(top), percent) for top, percent in self.rebuilt.items()]
        left = "{} data errors, use '-v' for a list".format(self.damaged) if self.damaged else "No known data errors"
        return "  pool: {}\n state: {}\n{}config:\n\n{}\n\nerrors: {}\n".format(
            self.name, self.health(self.vdevs), "" if self.new else "  scan: {}\n".format("\n  scan: ".join(scans)), "\n".join(lines), left)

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
            # Where the path has somebody else's data by now, the text says the same as about a disk that ZFS threw out.
            other = "FAULTED" if node.get("aux") == "CORRUPT_DATA" else "UNAVAIL"
            state = other if node["state"] == "CANT_OPEN" else node["state"]
            found.append((depth, node["guid"] if node.get("was") else node["path"], state, node["errors"], note))
        return found

    # JSON

    def json(self):
        about = {"name": self.name, "state": self.health(self.vdevs), "pool_guid": 1234567890123456789, "error_count": self.damaged}
        about["scan_stats"] = {"function": "SCRUB", "state": "FINISHED", "to_examine": 1000, "examined": 1000, "skipped": 0, "issued": 1000, "processed": self.mended,
                               "end_time": int(self.scrubbed), "errors": self.damaged}
        if self.new:
            del about["scan_stats"]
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
            if node.get("was"):  # Then neither language tells the reason.
                one.update(name=node["guid"], not_present=1, was=node["path"])
            else:
                one["path"] = node["path"]
            if node.get("aux") and not node.get("was"):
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
    one, other = [
        found and (found["pools"], found["checks"], [dict(member, guid="") for member in found["members"]]) for found in (states.of_text(text), states.of_json(json.loads(data)))]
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
    text += "# HELP d_aquila_disks_hidden How many cards have disks that nobody can see from this server.\n# TYPE d_aquila_disks_hidden gauge\nd_aquila_disks_hidden 0\n"
    text += "# TYPE d_aquila_disks_program gauge\nd_aquila_disks_program{{print=\"{}\"}} 1\n".format(PRINT)
    return text + "# TYPE d_aquila_disks_read_seconds gauge\nd_aquila_disks_read_seconds {}\n".format(now)


class Compared(unittest.TestCase):
    """Files with a hundred lines are easier to compare by what is different."""

    def assertSame(self, got, wanted, words=""):
        got, wanted = got.splitlines(), wanted.splitlines()
        if got != wanted:
            more = ["got    " + one for one in got if one not in wanted] + ["wanted " + one for one in wanted if one not in got]
            self.fail("\n".join([words or "not the same"] + (more or ["the same lines in another order"])))


class SmallThings(unittest.TestCase):
    def test_the_order_of_names(self):
        names = ["raid10-2", "raid2-10", "raid2-9", "inside", "0x5", "raid2"]
        self.assertEqual(sorted(names, key=states.natural), ["0x5", "inside", "raid2", "raid2-9", "raid2-10", "raid10-2"])

    def test_the_worst_word_counts(self):
        """With its reasons, each of them once. What is said about the lesser troubles would only confuse."""
        said = [("ok", ""), ("warn", ""), ("warn", "one"), ("warn", "two"), ("warn", "one"), ("spare", "three")]
        self.assertEqual(states.worst(said), ("warn", "one, two"))

    def test_what_makes_it_this_disk(self):
        """Its serial number, unless that is just a few zeros."""
        for serial, wwn, key in (("ZL2T0001", "5000", "ZL2T0001"), ("1234", "5000", "1234"), ("0123 0", "5000", "5000"), ("0000", "", "sda"), ("", "", "sda")):
            self.assertEqual(states.key_of(serial, wwn, "sda"), key, serial)

    def test_short_numbers(self):
        self.assertEqual([states.amount(one) for one in (12, "12", "1.2K", "3M", "-", "", None)], [12, 12, 1228.8, 3 << 20, 0, 0, 0])
        self.assertEqual([states.share(*pair) for pair in ((1, 3), ("1K", "4K"), (9, 3), (5, 0), (None, None))], [33.3, 25, 100, None, None])

    def test_which_names_lead_to_a_disk(self):
        """The disk itself and its partitions, but not A11 where A1 is meant."""
        for link, yes, no in (("A1", "A1|A1-part1|A1p2", "A11|A12-part1|A1-part|A1p|B1"), ("mpatha", "mpatha|mpatha1|mpatha-part12|mpathap1", "mpathb|mpathab|mpathaa1")):
            names = (yes + "|" + no).split("|")
            self.assertEqual([name for name in names if states.leads_to("/dev/mapper/" + name, "/dev/mapper/" + link)], yes.split("|"))

    def test_paths_with_the_number_of_a_disk(self):
        """Another disk may have a number in which this one is hidden, and some have only zeros."""
        for path, serial, wanted in (
                ("/dev/disk/by-id/wwn-0x5002538f00000001-part1", "S5SATA 0001", True), ("/dev/disk/by-id/ata-Made_Up_S5SATA_0001-part1", "S5SATA 0001", True),
                ("/dev/disk/by-id/scsi-35002538f00000001", "", True), ("/dev/disk/by-id/nvme-Made_Up_S6_1__1", "S6(1)", True),
                ("/dev/disk/by-id/ata-Made_Up_WD01", "WD01", True), ("/dev/disk/by-id/ata-Made_Up_WD012-part1", "WD01", False),
                ("/dev/disk/by-id/ata-Made_Up_XWD01", "WD01", False), ("/dev/disk/by-vdev/A1-part1", "S5SATA 0001", False), ("/dev/sda1", "da1", False),
                ("/dev/disk/by-path/pci-0000:3b:00.0-ata-1", "0000", False)):
            self.assertIs(states.is_named_after(path, serial, ["5002538f00000001", "3b"]), wanted, path)

    def test_what_is_in_the_server(self):
        for name, room, wanted in (("DP BP16G+", 40, True), ("ACME FS-24", 26, True), ("ACME FS-24", 27, False), ("DELL MD1400", 12, False), ("", 4, True)):
            self.assertIs(states.is_inside(name, room), wanted, name)

    def test_how_an_enclosure_counts_its_bays(self):
        """Where it tells no number, Linux shows the place of the bay in the list, from 0. A bay that is `full` always tells one. Where no bay
        is, the ones in which it `feels` something show where it begins, or how it began the `last` time. Some have two kinds of bays, and
        then the same number is there twice."""
        for shown, full, feels, last, wanted in (
                ((1, 2, 2, 3), (0, 1), (), 0, (1, 2, 3, 4)), ((0, 1, 3, 4), (2, 3), (), 0, (1, 2, 3, 4)), ((1, 1, 3, 4), (), (0, 2, 3), 0, (1, 2, 3, 4)),
                ((0, 1, 2, 3), (), (), 1, (1, 2, 3, 4)), ((0, 1, 2, 3), (), (), 0, (0, 1, 2, 3)), ((0, 1, 2, 3), (), (1,), 1, (1, 2, 3, 4)),
                ((0, 1, 2, 3), (1,), (), 1, (0, 1, 2, 3)), ((0, 0, 0, 0), (1,), (), 0, (0, 1, 2, 3)), ((None, None, 3, None), (2,), (), 0, (0, 1, 2, 3)),
                ((4, 3, 2, 1), (0, 1), (), 0, (4, 3, 2, 1)), ((5, 7, 9, 11), (0, 3), (), 0, (5, 7, 9, 11)), ((0, 1, 3, 4), (0, 3), (), 0, (0, 1, 3, 4)),
                ((1, 2, "1", "2"), (0, 1), (), 0, (1, 2, 1, 2))):
            bays = [{"slot": slot and int(slot), "kind": type(slot), "disks": ["sda"] if place in full else []} for place, slot in enumerate(shown)]
            states.count_the_bays({"bays": bays, "felt": [["OK" if place in feels else "not installed", "0"] for place in range(4)]}, last)
            self.assertEqual(tuple(bay["slot"] for bay in bays), wanted, (shown, full, feels, last))

    def test_by_how_much_a_controller_counts_differently(self):
        """`there`: what an enclosure that begins with 1 feels in its bays: a disk, nothing, or it does not know. `slots`: where the controller has
        its drives. `last`: where the first of them was the last time. A drive in a bay that is not there is the worst, then comes one that was
        somewhere else, then one in an empty bay."""
        for there, slots, last, wanted in (
                ("????", (0, 1, 2), None, 1), ("????", (1, 2, 3), None, 0), ("????", (2, 3, 4), None, 0), ("????", (2, 3, 5), None, -1),
                ("????", (1, 2, 3), 2, 1), ("xxx-", (1, 2, 3), 2, 1), ("????", (0, 1, 2), 3, 1),
                ("-x??", (1, 2), None, 1), ("?x??", (1,), None, 1), ("x?-?", (1, 3), None, 1), ("xx-?", (1, 2), None, 0), ("x???", (1,), None, 0)):
            box = states.Box("shelf")
            box.bays = {number: states.Bay("", {"x": True, "-": False}.get(sign)) for number, sign in enumerate(there, 1)}
            drives = [{"slot": slot, "serial": "ZL2P{:04}".format(slot), "wwn": "", "bay": ""} for slot in slots]
            olds = {last: {"key": states.key_of(drives[0]["serial"], "")}} if last else {}
            self.assertEqual(states.shift_of(drives, box, olds), wanted, (there, slots, last))

    def test_the_same_disk_without_its_number(self):
        """It has to be in the same bay and of the same kind, as far as it still tells that."""
        for old, new, same in (
                (("ZL2T0001", "BIG"), ("", "BIG"), True), (("ZL2T0001", "BIG"), ("", ""), True), (("ZL2T0001", "BIG"), ("", "SMALL"), False),
                (("ZL2T0001", "BIG"), ("ZL2T0002", "BIG"), False), (("", "BIG"), ("", "BIG"), False)):
            box = states.Box("inside")
            box.bays[3] = states.Bay()
            box.bays[3].disk = states.Disk(["sdb"], new[0], "", new[1], 0)
            before = {"key": "the old one", "serial": old[0], "wwns": ["5000c500a1b20004"], "model": old[1], "size": 7, "bay": ""}
            states.same_again([box], {"inside": {"3": before}})
            disk = box.bays[3].disk
            self.assertEqual((disk.key == "the old one", disk.size, disk.wwns), (same, 7, before["wwns"]) if same else (False, 0, []), (old, new))

    def test_wherever_a_tool_puts_it(self):
        """Every version of perccli has its own tables. What counts is which drive a part of the answer speaks about."""
        one, two = ({"EID:Slt": "8:{}".format(slot), "State": "Onln"} for slot in (1, 2))
        about, other = {"SN": " ZL2P0001 "}, {"SN": "ZL2P0002"}
        for answer in (
                {"Drive /c0/e8/s1": [one], "Drive /c0/e8/s1 - Detailed Information": {"Drive /c0/e8/s1 Device attributes": about}, "Drive /c0/e8/s2": {"x": other}},
                {"Drives List": [{"Drive Information": one, "Detail": about}, {"nothing": 7}, {"Drive Information": two, "Detail": other}]},
                {"More": {"Drives": [{"Two of them": [{"Row": [one], "Detail": {"Attributes": about}}, {"Row": [two], "Detail": other}]}]}},
                [[{"Row": one, "Detail": about}], [{"Row": two, "Detail": other}], [one, two], [], "text", None]):
            found = states.facts(answer, "0", {})
            self.assertEqual({name: drive["SN"] for name, drive in found.items()}, {"/c0/e8/s1": "ZL2P0001", "/c0/e8/s2": "ZL2P0002"})


class EveryWord(unittest.TestCase):
    """What is red and what is not. Whoever changes one of these lists should know why: people pull out what is red."""

    def sorted_out(self, meaning, wanted):
        """`wanted`: state -> words with this meaning. "odd" is a word that nobody knows, and "" is none at all."""
        self.assertEqual({state: [word for word in words.split("|") if meaning(word) == state] for state, words in wanted.items()}, {
            state: words.split("|") for state, words in wanted.items()})

    def test_the_enclosure(self):
        self.sorted_out(lambda word: states.felt(word, "0")[1][0][0], {
            "ok": "OK", "warn": "non-critical", "failed": "critical|unrecoverable", "unknown": "unsupported|unknown|unavailable|odd|"})
        self.assertEqual(states.felt("not installed", "0"), (False, []))

    def test_linux(self):
        self.sorted_out(lambda word: states.Disk(["sda"], "", "", "", 1, word).says()[0], {
            "ok": "running|live|quiesce", "warn": "blocked|created|cancel|deleted|resetting|connecting|new|odd",
            "failed": "offline|transport-offline|dead", "doubt": ""})

    def test_zfs(self):
        self.sorted_out(lambda word: states.of_zfs(word, "", [], False, False)[0], {
            "ok": "ONLINE|HEALTHY", "spare": "AVAIL", "warn": "DEGRADED|OFFLINE|CLOSED", "failed": "FAULTED|UNAVAIL|CANT_OPEN|REMOVED", "doubt": "UNKNOWN|ODD"})
        for word, why in (("ONLINE", ""), ("DEGRADED", "degraded"), ("CLOSED", "taken offline"), ("UNAVAIL", "unavailable"), ("ODD", "ZFS says ODD")):
            self.assertEqual(states.of_zfs(word, "", [], False, False)[1], why)

    def test_raid_controllers(self):
        self.sorted_out(lambda word: states.raid_word(word, "")[0], {
            "ok": "Onln|JBOD|UGood|Conf|UConf", "spare": "GHS|DHS", "rebuild": "Rbld|Cpybck",
            "warn": "UGUnsp|UConfUnsp|UGShld|HSPShld|CFShld|CBShld|ConfDgrd|ConfShld|UConfSntz", "failed": "UBad|Offln|Failed|Msng|Unusbl", "doubt": "Odd|"})
        self.sorted_out(lambda word: states.raid_word("Conf", word)[0], {
            "ok": "Good|Online|Optimal|-|", "rebuild": "Rebuild|Rebuilding|Copyback", "failed": "Failed|Offline|Missing|Bad", "doubt": "Odd"})
        self.sorted_out(lambda word: states.hpe_word(word, "Data Drive")[0], {
            "ok": "OK", "rebuild": "Rebuilding|Rebuilding (12.5%)", "warn": "Predictive Failure", "failed": "Failed", "doubt": "Odd|"})
        self.assertEqual(states.hpe_word("", ""), ("doubt", "the controller says nothing"))

    def test_nvme(self):
        for bit, wanted in ((0, []), (1, ["warn"]), (2, ["warn"]), (4, ["warn"]), (8, ["failed"]), (16, ["warn"]), (32, ["warn"]), (9, ["failed", "warn"])):
            self.assertEqual([state for state, _ in states.nvme_trouble({"critical_warning": bit})], wanted, bit)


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

    def break_a_disk(self, number, spare, version):
        """The whole life of a broken disk, from its first errors to the empty bay."""
        tree, pool = self.watched(version)
        pool.leaves[self.path(number)].update(state="FAULTED", errors=(12, 340, 0), aux="ERR_EXCEEDED")
        zpool(tree, pool, version=version)
        one, other = "b{}".format(number), "b{}".format(spare)
        broken = dict(state="failed", why="too many errors, 12 read errors, 340 write errors")
        works = dict(state="ok", group="tank / raidz2-{}".format(number // 10))
        self.assertSame(tree.look(), self.expected(**{one: broken}), "the enclosure and Linux still like it, and its group is not to blame")
        filled = pool.beside(self.path(number), "spare", self.path(spare))
        pool.spares[0]["state"], pool.filled = "INUSE", 45.3
        zpool(tree, pool, version=version)
        self.assertSame(tree.look(), self.expected(percents=[(spare, 45.3)], **{one: broken, other: dict(works, state="rebuild")}))
        # It is full, but the broken one is still there.
        pool.filled, filled["filling"] = None, False
        zpool(tree, pool, version=version)
        self.assertSame(tree.look(NOW + DAY), self.expected(NOW + DAY, **{one: broken, other: works}))
        # An administrator makes the spare a member for good. That does not repair the other one, which still sits in its bay.
        pool.without(self.path(number))
        del pool.spares[0]
        zpool(tree, pool, version=version)
        thrown = dict(broken, why="was thrown out of tank: " + broken["why"], group="")
        for later in (DAY + MINUTE, 30 * DAY):
            self.assertSame(tree.look(NOW + later), self.expected(NOW + later, **{one: thrown, other: works}))
        # He pulls it out as well.
        self.lose(tree, [number])
        now = NOW + 31 * DAY
        self.assertSame(tree.look(now), self.expected(now, **{one: dict(state="warn", why="taken out", group=""), other: works}))
        self.assertSame(tree.look(now + DAY), self.expected(now + DAY, **{one: self.NOTHING, other: works}))


class TwoServersWithOneShelf(Shelf):
    """Two Lustre servers with 84 bays between them. Both see every disk, but only one of them has the pool."""

    SHELF, ROOM, FULL = "ME484", 84, 82

    def test_a_healthy_shelf(self):
        tree = self.server()
        zpool(tree, self.pool())
        self.assertSame(tree.look(), self.expected())
        self.assertSame(tree.look(NOW + MINUTE), self.expected(NOW + MINUTE), "the second look is like the first one")

    def test_a_disk_breaks_and_a_spare_takes_over(self):
        self.break_a_disk(21, 80, "2.1.15-1")

    def test_after_a_restart(self):
        """Linux gives its disks other names, and it takes a while until it has found them all."""
        tree, pool = self.watched()
        self.lose(tree, [5], pool=pool)
        tree.look()
        gone, before = dict(state="failed", why="gone since 2026-12-24 00:00"), self.names
        early, now = self.server(first=7), NOW + HOUR
        early.memory = tree.memory
        early.file("/proc/uptime", "71.5 100.2")
        self.lose(early, [5])
        self.lose(early, range(40, 82), "OK")  # The shelf feels these, but Linux does not know them yet.
        zpool(early)
        used = {name for number in range(40) if number != 5 for name in self.names[number]}
        late = {"b{}".format(number): dict(
            state="unknown", why="the server has just started and has not found this disk yet", device="" if used & set(before[number]) else " ".join(before[number]),
            group="tank / raidz2-{}".format(number // 10) if number < 80 else "tank / spares") for number in range(40, 82)}
        self.assertSame(early.look(now), self.expected(now, pool=False, b5=dict(gone, group="tank / raidz2-0", device="sdg sdck"), **late))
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

    def test_a_drawer_falls_while_the_script_looks(self):
        """The first look sees one half of it, the next one the rest."""
        tree, pool = self.watched()
        for later, some in ((0, range(28, 35)), (MINUTE, range(35, 42))):
            self.lose(tree, some, pool=pool)
            text = tree.look(NOW + later)
        why = "gone since 2026-12-24 00:0{}, at the same time as 13 others"
        self.assertSame(text, self.expected(NOW + MINUTE, **{
            "b{}".format(number): dict(state="unknown", why=why.format(0 if number < 35 else 1)) for number in range(28, 42)}))


class AShelf(Shelf):
    """What can happen to a disk, or to a shelf as a whole. A smaller one is enough for that."""

    def test_a_disk_breaks_and_a_spare_takes_over(self):
        """The same as with 84 bays, but with the zpool that speaks JSON."""
        self.break_a_disk(13, 20, "2.3.0-1")

    def test_a_disk_that_is_gone(self):
        """Nobody lists it any more but ZFS, and that only knows a path. The bay is red all the same."""
        tree, pool = self.watched()
        self.lose(tree, [13], pool=pool)
        for later in (0, MINUTE, 40 * DAY):
            self.assertSame(tree.look(NOW + later), self.expected(NOW + later, b13=dict(state="failed", why="gone since 2026-12-24 00:00")))

    def test_an_update_forgets_no_disk(self):
        """The first version of the script remembered less. If the new one started anew, the red bay would be empty after an update."""
        tree, pool = self.watched()
        self.lose(tree, [13], pool=pool)
        tree.look()
        tree.memory["version"] = 1
        for old in [old for olds in tree.memory["bays"].values() for old in olds.values()] + list(tree.memory["boxes"].values()):
            old.pop("wwns" if "key" in old else "first")
        self.assertSame(tree.look(NOW + MINUTE), self.expected(NOW + MINUTE, b13=dict(state="failed", why="gone since 2026-12-24 00:00")))
        self.assertEqual((tree.memory["version"], tree.memory["boxes"][self.BOX]["first"]), (2, 0))

    def test_the_other_server(self):
        """It sees the same shelf without the pool. When it gets the pool, it knows everything that it needs."""
        tree, pool = self.server(first=7), self.pool()
        zpool(tree)
        self.assertSame(tree.look(NOW - HOUR), self.expected(NOW - HOUR, pool=False))
        self.lose(tree, [13])
        for now in (NOW, NOW + DAY - 1):
            self.assertSame(tree.look(now), self.expected(now, pool=False, b13=dict(state="warn", why="taken out")))
        self.assertSame(tree.look(NOW + DAY), self.expected(NOW + DAY, pool=False, b13=self.NOTHING))
        # The first server is switched off, and the pool comes here. It misses the disk that both have lost.
        pool.leaves[self.path(13)].update(state="CANT_OPEN", aux="OPEN_FAILED")
        zpool(tree, pool)
        now, gone = NOW + 2 * DAY, dict(state="failed", why="gone since 2026-12-24 00:00")
        self.assertSame(tree.look(now), self.expected(now, b13=gone))
        # And back again. The pool still missed the disk when this server saw it for the last time.
        zpool(tree)
        gone["group"] = "tank / raidz2-1"
        for later in (HOUR, 20 * DAY):
            self.assertSame(tree.look(now + later), self.expected(now + later, pool=False, b13=gone))
        self.insert(tree, 13, "ZL2N0001", "5000c500b7770000")
        now += 21 * DAY
        self.assertSame(tree.look(now), self.expected(now, pool=False, b13=dict(serial="ZL2N0001", device="sdaaa sdaab")), "until somebody changes the disk")

    def test_a_pool_that_was_never_here_and_misses_a_disk(self):
        """It was made with names that have a number of the disk in them. This server never saw them at work, but it remembers the numbers of
        all disks for a week, and which bays they had."""
        gone = dict(state="failed", why="gone since 2026-12-24 00:00")
        for version in ("2.1.15-1", "2.3.0-1"):
            for name in ("disk/by-id/wwn-0x" + self.wwn(13), "disk/by-id/scsi-SSEAGATE_ST16000NM002G_" + self.serial(13), "mapper/3" + self.wwn(13)):
                for comes in (MINUTE, 6 * DAY):
                    tree, pool = self.server(first=7), self.pool()
                    zpool(tree, version=version)
                    tree.look(NOW - HOUR)
                    self.lose(tree, [13])
                    tree.look()
                    pool.leaves[self.path(13)].update(path="/dev/{}-part1".format(name), state="CANT_OPEN", was=True)
                    zpool(tree, pool, version=version)
                    for now in (NOW + comes, NOW + comes + 2 * DAY):
                        self.assertSame(tree.look(now), self.expected(now, b13=gone), "{} {}".format(version, name))
                        self.assertEqual(tree.notes, [])

    def test_the_shelf_has_no_power(self):
        """One disk was broken before. It still is."""
        tree, pool = self.watched()
        pool.leaves[self.path(3)].update(state="FAULTED", aux="ERR_EXCEEDED")
        zpool(tree, pool)
        tree.look(NOW - 30 * MINUTE)
        self.lose(tree, range(self.FULL), pool=pool)
        for host in (0, 1):
            tree.remove("/sys/class/enclosure/{}:0:84:0".format(host))
        unknown = {"b{}".format(number): dict(state="unknown", why="the whole box is gone since 2026-12-24 00:00") for number in range(self.FULL)}
        unknown["b3"] = dict(state="failed", why="gone since 2026-12-24 00:00")
        for later in (0, 3 * DAY):
            wanted = self.expected(NOW + later, **unknown).splitlines(True)
            # Nobody says anything about the empty bays now. The box still has 24 of them.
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
        # It comes back with its pool, which misses one of the disks.
        again, pool = self.server(), self.pool()
        self.lose(again, [13], pool=pool)
        again.memory = tree.memory
        self.assertSame(again.look(NOW + 2 * DAY), self.expected(NOW + 2 * DAY, b13=dict(state="failed", why="gone since 2026-12-24 00:00")))
        # Or it never does.
        self.assertSame(tree.look(NOW + 8 * DAY), document([], [], NOW + 8 * DAY))
        self.assertEqual((tree.memory["bays"], tree.memory["boxes"]), ({}, {}))

    def test_the_new_zpool_says_the_same_in_another_language(self):
        tree, pool = self.server(), self.pool()
        zpool(tree, pool, version="2.3.0-1")
        tree.forget("zpool status -P")
        self.assertSame(tree.look(), self.expected())
        # It cannot find one of them again, and so there is nothing but its name. The text knows how it is.
        pool.leaves[self.path(13)].update(state="FAULTED", errors=(9, 0, 0), aux="ERR_EXCEEDED")
        zpool(tree, pool, version="2.3.0-1")
        place = tree.answers / "zpool status -j --json-int"
        data = json.loads(place.read_text())
        data["pools"]["tank"]["vdevs"]["tank"]["vdevs"]["raidz2-1"]["vdevs"]["A13"] = {"name": "A13", "vdev_type": "disk"}
        # And the next version may say everything in another way.
        for answer in (json.dumps(data), "", "invalid option 'j'", "[]", "{}", '{"pools": 7}', '{"pools": {"tank": {"name": "tank"}}}', '{"pools": {"tank": []}}'):
            tree.answer(place.name, answer)
            self.assertSame(tree.look(NOW + MINUTE), self.expected(NOW + MINUTE, b13=dict(state="failed", why="too many errors, 9 read errors")), answer[:50])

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

    def test_a_spare_that_breaks_while_it_is_filled(self):
        """Then nobody cares how far it was. ZFS lists it a second time among its spares, and there it only says that it is in use."""
        for version, seen in (("2.1.15-1", True), ("2.1.15-1", False), ("2.3.0-1", False)):
            tree, pool = self.watched(version)
            pool.leaves[self.path(4)].update(state="FAULTED", errors=(9, 0, 0), aux="ERR_EXCEEDED")
            spare = pool.beside(self.path(4), "spare", self.path(21))
            pool.spares[1]["state"], pool.filled = "INUSE", 12.5
            broken, why = dict(state="failed", why="too many errors, 9 read errors"), "the enclosure says critical"
            if seen:
                self.status(tree, 21, "critical")
            else:
                spare.update(state="FAULTED", errors=(0, 7, 0), aux="ERR_EXCEEDED")
                why = "too many errors, 7 write errors"
            zpool(tree, pool, version=version)
            self.assertSame(tree.look(), self.expected(b4=broken, b21=dict(state="failed", why=why, group="tank / raidz2-0")), version)

    def test_a_spare_for_two_pools(self):
        """It works in one of them. The other one only says that it is in use, and that is no reason to forget where."""
        for version in ("2.1.15-1", "2.3.0-1"):
            tree = self.server()
            pools = [Pool(name, {"raidz2-0": [self.path(first + number) for number in range(10)]}, [self.path(20)]) for first, name in ((0, "archive"), (10, "tank"))]
            zpool(tree, *pools, version=version)
            about = {"b{}".format(number): dict(state="ok", group=pools[number // 10].name + " / raidz2-0") for number in range(20)}
            about.update(b20=dict(state="spare", group="archive / spares, tank / spares"), b21=dict(state="ok", group=""))
            self.assertSame(tree.look(NOW - HOUR), self.expected(NOW - HOUR, **about), version)
            pools[1].leaves[self.path(13)].update(state="FAULTED", errors=(9, 0, 0), aux="ERR_EXCEEDED")
            pools[1].beside(self.path(13), "spare", self.path(20))
            pools[1].filled = 12.5
            for pool in pools:
                pool.spares[0]["state"] = "INUSE"
            zpool(tree, *pools, version=version)
            about["b13"].update(state="failed", why="too many errors, 9 read errors")
            about["b20"] = dict(state="rebuild", group="tank / raidz2-0")
            self.assertSame(tree.look(), self.expected(percents=[(20, 12.5)], **about), version)

    def test_a_spare_for_two_pools_that_is_gone(self):
        """Both of them miss it. That is one disk, and everybody knows its bay."""
        tree = self.server()
        pools = [Pool(name, {"raidz2-0": [self.path(first + number) for number in range(10)]}, [self.path(20)]) for first, name in ((0, "archive"), (10, "tank"))]
        zpool(tree, *pools)
        tree.look(NOW - HOUR)
        self.lose(tree, [20])
        for pool in pools:
            pool.spares[0].update(state="CANT_OPEN", aux="OPEN_FAILED")
        zpool(tree, *pools)
        text = tree.look()
        self.assertIn('serial="{}",bytes="{}",group="archive / spares, tank / spares",state="failed",why="gone since'.format(self.serial(20), self.SIZE), text)
        self.assertEqual((text.count('state="failed"'), tree.notes), (1, []))

    def test_disks_that_stand_alone_in_their_pool(self):
        """Nothing is above them but the pool itself."""
        for version in ("2.1.15-1", "2.3.0-1"):
            tree, pool = self.server(), Pool("tank", {})
            pool.vdevs = [pool.leaf(self.path(number)) for number in range(22)]
            pool.leaves[self.path(3)]["filling"], pool.filled = True, 45.3
            zpool(tree, pool, version=version)
            about = {"b{}".format(number): dict(state="rebuild" if number == 3 else "ok", group="tank") for number in range(22)}
            self.assertSame(tree.look(), self.expected(percents=[(3, 45.3)], **about), version)

    def test_many_disks_that_break_in_the_same_minute(self):
        """They are still there, but ZFS or Linux gives up on them. That is a loose cable. Nobody can say so of three disks, or of one that
        breaks on another day, or when it was like this at the first look."""
        for source in ("zpool", "Linux"):
            for count in (3, 4):
                tree, pool = self.watched()
                fallen, why = ["b{}".format(number) for number in range(count)], "too many errors" if source == "zpool" else "Linux says offline"

                def breaks(*numbers):
                    for number in numbers:
                        if source == "zpool":
                            pool.leaves[self.path(number)].update(state="FAULTED", aux="ERR_EXCEEDED")
                        else:
                            for name in self.names[number]:
                                tree.file("/sys/block/{}/device/state".format(name), "offline")
                    zpool(tree, pool)

                breaks(*range(count))
                broken = dict(state="failed", why=why)
                about = dict.fromkeys(fallen, dict(state="unknown", why=why + ", at the same time as 3 others") if count > 3 else broken)
                for later in (0, DAY):
                    self.assertSame(tree.look(NOW + later), self.expected(NOW + later, **about), "{} says it of {}".format(source, count))
                breaks(13)
                now = NOW + 2 * DAY
                self.assertSame(tree.look(now), self.expected(now, b13=broken, **about), "{} says it of {}".format(source, count))
                tree.memory = {}
                self.assertSame(tree.look(now), self.expected(now, b13=broken, **dict.fromkeys(fallen, broken)), "{} says it of {}".format(source, count))

    def test_many_disks_that_somebody_takes_out(self):
        """Or a cable of the shelf is loose and they are all fine: without a pool, nobody can tell."""
        tree = self.server()
        tree.look(NOW - HOUR)
        self.lose(tree, range(5))
        for later, about in ((0, dict(state="unknown", why="taken out, at the same time as 4 others")), (DAY, self.NOTHING)):
            self.assertSame(tree.look(NOW + later), self.expected(NOW + later, pool=False, **{"b{}".format(number): about for number in range(5)}))

    def test_broken_disks_whose_pool_goes_away_and_comes_back(self):
        """This server cannot say how they are while the other one has the pool. Later it still knows that they did not break together."""
        tree, pool = self.watched()
        for number in range(4):
            pool.leaves[self.path(number)].update(state="FAULTED", aux="ERR_EXCEEDED")
            zpool(tree, pool)
            tree.look(NOW + number * HOUR)
        zpool(tree)
        now = NOW + 5 * HOUR
        doubt = dict(state="unknown", why="tank is not here any more, and it called this disk broken: too many errors")
        self.assertSame(tree.look(now), self.expected(now, pool=False, b0=doubt, b1=doubt, b2=doubt, b3=doubt))
        zpool(tree, pool)
        broken = dict(state="failed", why="too many errors")
        self.assertSame(tree.look(now + HOUR), self.expected(now + HOUR, b0=broken, b1=broken, b2=broken, b3=broken))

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
        data = pool.json()
        data["scan_stats"]["rebuild_stats"] = data.pop("rebuild_stats")
        self.assertIsNone(states.of_json({"pools": {"tank": data}}), "wherever this stands")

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
                logs={"mirror-2": [self.path(18), self.path(19)]}, cache=[self.path(20), "/root/a-file"], spares=[self.path(21)])
            pool.new = True
            pool.leaves[self.path(17)].update(errors=(0, 2, 0))
            pool.leaves[self.path(20)].update(state="FAULTED", aux="ERR_EXCEEDED")
            zpool(tree, pool, version=version)
            groups = {"b{}".format(number): dict(state="ok", group="tank / raidz2-0") for number in range(16)}
            special, logs, cache = (dict(state="ok", group="tank / " + kind) for kind in ("special", "logs", "cache"))
            self.assertSame(tree.look(), self.expected(
                b16=special, b17=dict(special, state="warn", why="2 write errors"), b18=logs, b19=logs,
                b20=dict(cache, state="failed", why="too many errors"), **groups), version)

    def test_a_dying_disk_that_forgot_its_number(self):
        """At one cable or at both, it is still the disk that was in this bay, and nothing is gone. Only at the first look nobody knows
        the number, unless the other cable tells it."""
        trouble = dict(state="warn", why="Linux cannot read its size")
        for ways, size, first, later in (
                (slice(0, 2), "0", dict(trouble, serial="", size=""), trouble), (slice(0, 1), "", {}, {}), (slice(1, 2), "0", {}, {})):
            for known in (False, True):
                tree, pool = self.server(), self.pool()
                zpool(tree, pool)
                if known:
                    tree.look(NOW - HOUR)
                for name in self.names[13][ways]:
                    for what, text in (("device/vpd_pg80", b""), ("device/wwid", ""), ("size", size)):
                        tree.file("/sys/block/{}/{}".format(name, what), text)
                for now in (NOW, NOW + HOUR):
                    self.assertSame(tree.look(now), self.expected(now, b13=later if known else first), "cables {}, known: {}".format(ways, known))

    def test_disks_that_zfs_worries_about(self):
        tree, pool = self.watched()
        pool.leaves[self.path(3)].update(errors=(0, 0, 3))
        pool.leaves[self.path(4)].update(errors=(1, 0, 0))
        pool.leaves[self.path(14)].update(state="DEGRADED", errors=(0, 0, 1229), aux="ERR_EXCEEDED")
        pool.leaves[self.path(15)].update(state="OFFLINE")
        pool.leaves[self.path(16)].update(state="REMOVED")  # Somebody pulled it out and put it back, but its pool still misses it.
        zpool(tree, pool)
        self.assertSame(tree.look(), self.expected(
            b3=dict(state="warn", why="3 checksum errors"), b4=dict(state="warn", why="1 read error"),
            b14=dict(state="warn", why="too many errors, 1229 checksum errors"), b15=dict(state="warn", why="taken offline"),
            b16=dict(state="failed", why="removed")))

    def test_a_scrub_fills_no_disk(self):
        """It repairs a little here and there. And of a resilver that is over, the JSON still tells how much each disk got."""
        tree, pool = self.watched("2.3.0-1")
        pool.leaves[self.path(5)]["filling"], pool.filled = True, 10.7
        for function, state in (("SCRUB", "SCANNING"), ("RESILVER", "FINISHED")):
            data = {"pools": {"tank": pool.json()}}
            data["pools"]["tank"]["scan_stats"].update(function=function, state=state)
            tree.answer("zpool status -j --json-int", json.dumps(data))
            self.assertSame(tree.look(), self.expected(), function)
        pool.leaves[self.path(5)]["filling"], pool.filled = False, None
        zpool(tree, pool)
        text = pool.text().replace("scrub repaired 0B in 10:12:13 with 0 errors on " + time.ctime(pool.scrubbed), (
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
        # Without a pool, the shelf is the only one who knows that nobody pulled it out.
        for feeling, state, why in (("OK", "failed", "gone since 2026-12-24 00:00"), ("not installed", "warn", "taken out"), ("unknown", "warn", "taken out")):
            tree = self.server()
            tree.look(NOW - HOUR)
            self.lose(tree, [13], feeling)
            self.assertSame(tree.look(), self.expected(pool=False, b13=dict(state=state, why=why)), feeling)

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
            new, misses = dict(serial="ZL2N0001", device="sdaaa sdaab"), ["A pool still misses a disk, but its bay has another one by now: " + self.path(13)]
            self.assertSame(tree.look(NOW + HOUR), self.expected(NOW + HOUR, b13=dict(new, group="")), "it is fine, and no pool uses it yet")
            self.assertEqual(tree.notes, misses)
            # It was in use somewhere else before: now the old path leads to it. ZFS still means the old one.
            self.with_a_partition(tree, 13, "5000c500b7770000")
            pool.leaves[self.path(13)].update(aux="CORRUPT_DATA")
            zpool(tree, pool, version=version)
            for later in (HOUR, 2 * HOUR, 3 * HOUR):
                self.assertSame(tree.look(NOW + later), self.expected(NOW + later, b13=dict(new, group="")), "somebody else is broken, not this one")
                self.assertEqual(tree.notes, misses)
            # The administrator tells ZFS to use it.
            old = pool.leaves[self.path(13)]
            pool.beside(self.path(13), "replacing", self.path(13))
            old.update(was=True, path=self.path(13) + "/old", aux="")
            pool.filled = 0.5
            zpool(tree, pool, version=version)
            now = NOW + 4 * HOUR
            self.assertSame(tree.look(now), self.expected(now, b13=dict(new, state="rebuild"), percents=[(13, 0.5)]), version)

    def test_a_disk_takes_its_own_place(self):
        """Somebody wiped a broken disk and gave it back to its pool. Now the pool lists two disks with the same name, but only the new
        one is there, and nothing is wrong with it. The same goes for the first look in the middle of a change."""
        for version, seen in (("2.1.15-1", True), ("2.1.15-1", False), ("2.3.0-1", True), ("2.3.0-1", False)):
            tree, pool = self.server(), self.pool()
            pool.leaves[self.path(13)].update(state="FAULTED", errors=(9, 0, 0), aux="ERR_EXCEEDED")
            zpool(tree, pool, version=version)
            if seen:
                self.assertSame(tree.look(NOW - HOUR), self.expected(NOW - HOUR, b13=dict(state="failed", why="too many errors, 9 read errors")))
            pool.beside(self.path(13), "replacing", self.path(13))
            pool.leaves[self.path(13)].update(path=self.path(13) + "/old")
            pool.filled = 0.5
            zpool(tree, pool, version=version)
            for later in (0, MINUTE):
                self.assertSame(tree.look(NOW + later), self.expected(NOW + later, b13=dict(state="rebuild"), percents=[(13, 0.5)]), version)
                self.assertEqual(tree.notes, [])
            # It breaks once more. Now both of them are broken, and both of them are this disk.
            new = pool.vdevs[1][1][3][1][1]
            new.update(state="FAULTED", errors=(0, 7, 0), aux="ERR_EXCEEDED")
            zpool(tree, pool, version=version)
            tree.memory = tree.memory if seen else {}
            why = "too many errors, 9 read errors, too many errors, 7 write errors"
            self.assertSame(tree.look(NOW + HOUR), self.expected(NOW + HOUR, b13=dict(state="failed", why=why)), version)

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

    def test_modules_that_see_only_some_of_the_disks(self):
        """It is one shelf all the same. Some makers give both modules the same number, and others not: then the first look needs a disk
        that both of them see. Later the script knows it, also when Linux has just started and still finds one disk after another."""
        every, most, none = range(self.FULL), range(3, self.FULL), ()
        for number, known, lost in (
                (self.BOX, False, (none, none)), (self.BOX, False, (every, none)), (self.BOX, False, (none, every)), (self.BOX, False, (most, none)),
                (self.OTHER, False, (most, none)), (self.OTHER, False, (none, most)), (self.OTHER, True, (every, none)), (self.OTHER, True, (none, every)),
                (self.OTHER, True, (range(10), range(10, self.FULL)))):
            tree = self.server()
            zpool(tree, self.pool())
            tree.file("/sys/class/enclosure/1:0:84:0/id", number)
            if known:
                tree.look(NOW - HOUR)
            tree.pull(*[self.names[slot][host] for host in (0, 1) for slot in lost[host]])
            names = {slot: [name for host, name in enumerate(names) if slot not in lost[host]] for slot, names in self.names.items()}
            self.assertSame(tree.look(), self.expected(names=names), "{}, known: {}, lost: {}".format(number, known, lost))

    def test_a_disk_that_goes_away_at_this_very_moment(self):
        """The shelf still names it, but there is nothing behind the name any more."""
        tree, _ = self.watched()
        for name in self.names[13]:
            tree.remove("/sys/block/" + name)
        self.assertSame(tree.look(), self.expected(b13=dict(state="failed", why="gone since 2026-12-24 00:00")))

    def test_a_shelf_with_a_name_that_nobody_knows(self):
        """With so few bays it could be the server itself. But two cables lead to a box of its own, unless it says that it is the front."""
        server = 'vendor="Dell Inc.",model="PowerEdge R750",bays="24",inside="1"'
        for vendor, model, cables, box in (
                ("ACME", "FS-24", 2, 'vendor="ACME",model="FS-24",bays="24",inside="0"'), ("ACME", "FS-24", 1, server), ("DP", "BP14G+EXP", 2, server)):
            tree = self.server()
            zpool(tree, self.pool())
            for host in (0, 1):
                tree.files("/sys/class/enclosure/{}:0:84:0/device".format(host), vendor=vendor, model=model)
            if cables == 1:
                tree.pull(*[names[1] for names in self.names.values()])
                tree.remove("/sys/class/enclosure/1:0:84:0")
            wanted = self.expected(names={number: names[:cables] for number, names in self.names.items()})
            wanted, changed = re.subn('vendor="DELL",model="ME424",bays="24",inside="0"', box, wanted)
            self.assertEqual(changed, 1)
            self.assertSame(tree.look(), wanted, "{} with {} cables".format(model, cables))

    def test_an_administrator_gives_up_the_disk(self):
        """He removes the lost spare from the pool. Then nothing is missing, and the bay is empty at once, also right after a restart."""
        for uptime in ("864000.12 1728000.24", "71.5 100.2"):
            tree, pool = self.watched()
            self.lose(tree, [20], pool=pool)
            self.assertSame(tree.look(), self.expected(b20=dict(state="failed", why="gone since 2026-12-24 00:00")))
            self.assertEqual(tree.notes, [], "everybody knows where it was")
            del pool.spares[0]
            zpool(tree, pool)
            tree.file("/proc/uptime", uptime)
            self.assertSame(tree.look(NOW + HOUR), self.expected(NOW + HOUR, b20=self.NOTHING))

    def test_a_disk_that_is_removed_from_its_pool_and_taken_out(self):
        """All of it between two looks. Nobody misses it, but it is worth a word for a day."""
        tree, pool = self.watched()
        del pool.spares[0]
        zpool(tree, pool)
        self.lose(tree, [20])
        self.assertSame(tree.look(), self.expected(b20=dict(state="warn", why="taken out")))
        self.assertSame(tree.look(NOW + DAY), self.expected(NOW + DAY, b20=self.NOTHING))

    def test_a_disk_that_was_gone_before_the_first_look(self):
        """Nobody can say where it was. The table for people says so, and no bay becomes red by a guess."""
        tree, pool = self.server(), self.pool()
        self.lose(tree, [13], pool=pool)
        self.assertSame(tree.look(), self.expected(b13=self.NOTHING))
        self.assertEqual(tree.notes, ["A pool misses a disk, and nobody knows in which bay it was: " + self.path(13)])

    def test_a_missing_disk_whose_name_is_still_there_at_the_first_look(self):
        """Did ZFS lose this very disk, or is it a new one in the same bay? The name of a bay does not tell, the number of a disk does. The same
        goes for one that an administrator gave up with "zpool offline -f": after a restart, ZFS does not open it again. But where ZFS counted
        the errors itself, it is this disk."""
        doubt, number = "tank misses the disk that had this name: ", "/dev/mapper/3" + self.wwn(13) + "-part1"
        for version in ("2.1.15-1", "2.3.0-1"):
            for path, state, aux, wanted in (
                    (self.path(13), "CANT_OPEN", "CORRUPT_DATA", dict(state="unknown", why=doubt + "corrupted data", group="")),
                    (self.path(13), "CANT_OPEN", "OPEN_FAILED", dict(state="unknown", why=doubt + "cannot open", group="")),
                    (self.path(13), "FAULTED", "EXTERNAL", dict(state="unknown", why=doubt + "external device fault", group="")),
                    (self.path(13), "FAULTED", "ERR_EXCEEDED", dict(state="failed", why="too many errors")),
                    (number, "CANT_OPEN", "CORRUPT_DATA", dict(state="failed", why="corrupted data")),
                    (number, "FAULTED", "EXTERNAL", dict(state="failed", why="external device fault"))):
                tree, pool = self.server(), self.pool()
                pool.leaves[self.path(13)].update(path=path, state=state, aux=aux)
                zpool(tree, pool, version=version)
                for later in (0, HOUR):
                    self.assertSame(tree.look(NOW + later), self.expected(NOW + later, b13=wanted), "{} {} {}".format(version, path, aux))
                pool.leaves[self.path(13)].update(state="ONLINE", aux="")
                zpool(tree, pool, version=version)
                self.assertSame(tree.look(NOW + DAY), self.expected(NOW + DAY))
                # Now everybody knows which disk it is.
                pool.leaves[self.path(13)].update(state="FAULTED", aux="EXTERNAL")
                zpool(tree, pool, version=version)
                now = NOW + DAY + HOUR
                self.assertSame(tree.look(now), self.expected(now, b13=dict(state="failed", why="external device fault")))

    def test_a_disk_that_waits_to_be_filled(self):
        """ZFS fills one after another. This one comes back after a while and has missed something."""
        for version in ("2.1.15-1", "2.3.0-1"):
            tree, pool = self.watched(version)
            pool.leaves[self.path(3)]["filling"], pool.filled = True, 45.3
            text, marked = re.subn(r"(A4-part1 .*)", r"\1  (awaiting resilver)", pool.text())
            data = pool.json()
            data["vdevs"]["tank"]["vdevs"]["raidz2-0"]["vdevs"]["A4"]["resilver_deferred"] = 1
            self.assertEqual(marked, 1)
            tree.answer("zpool status -P", text)
            tree.answer("zpool status -j --json-int", json.dumps({"pools": {"tank": data}}))
            self.assertSame(tree.look(), self.expected(
                b3=dict(state="rebuild"), b4=dict(state="rebuild", why="waits to be filled"), percents=[(3, 45.3)]), version)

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

    def test_two_modules_that_do_not_agree(self):
        """One that feels a disk is right, and then one that feels none. The other one may just know less."""
        tree, _ = self.watched()
        full = dict(state="unknown", why="this server does not see the disk")
        for one, other, wanted in (
                ("OK", "not installed", full), ("not installed", "OK", full), ("not installed", "unknown", self.NOTHING), ("unknown", "not installed", self.NOTHING),
                ("OK", "unknown", dict(full, why="the enclosure says unknown, " + full["why"])),
                ("unknown", "unsupported", dict(full, why="the enclosure says unknown, the enclosure says unsupported"))):
            for host, word in enumerate((one, other)):
                tree.file("/sys/class/enclosure/{}:0:84:0/{}/status".format(host, self.bay(22, 2)), word)
            self.assertSame(tree.look(), self.expected(b22=wanted), one + " and " + other)

    def test_the_way_to_a_disk(self):
        """One cable that works is enough, also to ask the disk itself. One that Linux gave up on both is broken."""
        tree, _ = self.watched()
        for number, words in ((1, ("offline", "running")), (2, ("offline", "transport-offline")), (3, ("blocked", "blocked")), (4, ("", ""))):
            for name, word in zip(self.names[number], words):
                tree.file("/sys/block/{}/device/state".format(name), word)
        tree.answer("smartctl -n standby -j -H -A /dev/" + self.names[1][1], json.dumps(dict(Health.SMART, smart_status={"passed": False}, temperature={})))
        self.assertSame(tree.look(), self.expected(
            b1=dict(state="warn", why="predicted failure"), b2=dict(state="failed", why="Linux says offline"),
            b3=dict(state="warn", why="Linux says blocked"), b4=dict(state="unknown", why="Linux says nothing")))


class Perc:
    """A RAID controller, and what perccli64 prints about it as JSON. `drives`: slot -> what is special about it. `volumes`: more rows
    for the table of volumes than the one of each group. `older`: it gives its volumes numbers from 0, and not from 239 downwards."""

    def __init__(self, room=12, eid=64, groups=(("RAID6", "Optl"),), product="BP15G+EXP", pci="00:3b:00:00", number=0, older=False):
        self.room, self.eid, self.groups, self.product, self.pci, self.number = room, eid, list(groups), product, pci, number
        self.drives, self.missing, self.volumes, self.older = {}, [], [], older

    def volume(self, group):
        return group if self.older else 239 - group

    def address(self, group):
        """Where Linux shows the volume of a group. It has 128 of them on a channel."""
        return "{}:{}:{}:0".format(self.number, *((2, group) if self.older else (3, 111 - group)))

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
                {"DG/VD": "{}/{}".format(group, self.volume(group)), "TYPE": kind, "State": state, "Access": "RW", "Consist": "Yes", "Size": "145.519 TB"}
                for group, (kind, state) in enumerate(self.groups)] + self.volumes,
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
        """Ten disks and a hot spare, and one empty bay. The backplane may be an enclosure for Linux, or one without any bay."""
        tree, perc = Tree(self), Perc()
        tree.server("Dell Inc.", "PowerEdge R750xs")
        tree.disk("sda", tree.card(2, "ahci", "0000:65:00.0"), "2:0:0:0", "DELLBOSS VD", "", "", 937571968, "ATA", ("sda1", "sda2"))
        host = tree.card(0, "megaraid_sas", "0000:3b:00.0")
        tree.disk("sdb", host, "0:3:111:0", "PERC H755 Front", "00f1a2b3c4d5e6f70011223344556677", "600508e0000000001122334455667788", 250014072832, "DELL", ("sdb1",))
        tree.file("/proc/mounts", "/dev/sda2 / xfs rw 0 0\n/dev/sdb1 /scratch xfs rw 0 0")
        for slot in range(11):
            perc.drive(slot)
        perc.drive(10, State="DHS")
        self.shelf = tree.shelf(host, "0:0:64:0", self.ENCLOSURE, "DP", "BP15G+EXP", {slot: "Slot {:02}".format(slot) for slot in range(12 if enclosure else 0)})
        for slot in range(11 if enclosure else 0):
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
        """Also where the tool does not print where the controller sits."""
        for pci in ("00:3b:00:00", "N/A"):
            for enclosure in (True, False):
                tree, perc = self.server(enclosure)
                perc.pci = pci
                perc.installed(tree)
                self.assertSame(tree.look(), self.expected(enclosure=enclosure), "at {}, with an enclosure: {}".format(pci, enclosure))
                self.assertSame(tree.look(NOW + MINUTE), self.expected(NOW + MINUTE, enclosure=enclosure), "from memory")

    def test_an_enclosure_with_another_number(self):
        """The controller calls its enclosure 32, and Linux calls it 64 and sees none of the disks. It is only one enclosure all the same."""
        tree, perc = self.server()
        perc.eid = 32
        perc.installed(tree)
        for now in (NOW, NOW + HOUR):
            self.assertSame(tree.look(now), self.expected(now, enclosure=False).replace("raid0-64", "raid0-32").replace("/e64/", "/e32/"))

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
            perc.groups[0], perc.missing, perc.volumes = ("RAID6", "Dgrd"), [0], [{"DG/VD": "0/238", "TYPE": "RAID6", "State": "Optl"}]
            perc.installed(tree)
            if enclosure:
                tree.file(self.shelf + "/Slot 03/status", "not installed")
            hot, gone = [slot for slot in range(11) if slot != 3], dict(state="failed", why="gone since 2026-12-24 00:00")
            self.assertSame(tree.look(), self.expected(enclosure=enclosure, hot=hot, b3=gone))
            # The hot spare took over, but nobody has put in a new disk yet. After a week that is how it is.
            perc.groups[0], perc.missing, perc.volumes = ("RAID6", "Optl"), [], []
            perc.drive(10, State="Onln")
            perc.installed(tree)
            for now in (NOW + HOUR, NOW + 6 * DAY):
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
        """For a while its last word counts. Then nobody knows how the disks are, but a broken one does not become better. Now and then these
        tools cannot reach a controller for a moment, and then they say so in a proper answer. That is not one without any disks."""
        failure = {"CLI Version": "007.2616.0000.0000 Dec 06, 2023", "Status": "Failure"}
        answers = [""] + [json.dumps({"Controllers": [{"Command Status": dict(failure, **more)}]}) for more in (
            {"Controller": 0, "Description": "Controller 0 not found"}, {"Description": "No Controller found"})]
        for command in ("/call show all", "/call/eall/sall show all"):
            for answer in answers:
                tree, perc = self.server()
                perc.drive(3, State="Failed")
                perc.installed(tree)
                broken = dict(state="failed", why="failed")
                self.assertSame(tree.look(), self.expected(b3=broken))
                tree.answer("perccli64 {} J nolog".format(command), answer)
                for later in (5 * MINUTE, 14 * MINUTE):
                    self.assertSame(tree.look(NOW + later), self.expected(NOW + later, b3=broken), "{}: {}".format(command, answer))
                silent = dict(state="unknown", why="the tool of the RAID controller has not answered since 2026-12-24 00:00")
                now = NOW + 16 * MINUTE
                self.assertSame(tree.look(now), self.expected(now, b3=broken, **{"b{}".format(slot): silent for slot in range(11) if slot != 3}), command)
                # And when it was like that from the beginning, there is no last word.
                tree.memory, blind = {}, dict(self.NOTHING, state="unknown", why=states.NO_TOOL)
                self.assertSame(tree.look(), self.expected(hot=(), **{"b{}".format(slot): blind for slot in range(11)}), "{}: {}".format(command, answer))

    def test_a_tool_that_complains_and_answers(self):
        """One drive does not speak with it, so it calls the whole thing a failure. But its tables still say how all of them are."""
        tree, perc = self.server()
        perc.drive(3, State="Failed")
        for command, tables in (("/call show all", perc.all()), ("/call/eall/sall show all", perc.details())):
            answer = json.loads(perc.answers(tables))
            answer["Controllers"][0]["Command Status"].update(Status="Failure", Description="Show Drive Information Failed.")
            tree.answer("perccli64 {} J nolog".format(command), json.dumps(answer))
        self.assertSame(tree.look(), self.expected(b3=dict(state="failed", why="failed")))

    def test_somebody_takes_the_controller_out(self):
        """The tool is still there, and Linux does not know such a controller either. So this is no silence, and what it said before is over."""
        tree, _ = self.server(enclosure=False)
        tree.look(NOW - HOUR)
        memory, tree = tree.memory, Tree(self)
        tree.server("Dell Inc.", "PowerEdge R750xs")
        tree.disk("sda", tree.card(2, "ahci", "0000:65:00.0"), "2:0:0:0", "DELLBOSS VD", "", "", 937571968, "ATA", ("sda1", "sda2"))
        nobody = {"Command Status": {"Status": "Failure", "Description": "No Controller found"}}
        tree.answer("perccli64 /call show all J nolog", json.dumps({"Controllers": [nobody]}))
        tree.memory, blind = memory, dict(state="unknown", why=states.NO_TOOL)
        wanted = self.expected(enclosure=False, hot=(), **{"b{}".format(slot): blind for slot in range(11)})
        self.assertSame(tree.look(), "".join(one for one in wanted.splitlines(True) if 'state="empty"' not in one))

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
            # After a week it is no use to remember them. The enclosure still feels something in its bays.
            self.assertSame(tree.look(NOW + 4 * DAY), wanted.replace(str(NOW), str(NOW + 4 * DAY)), "with an enclosure: {}".format(enclosure))
            now, blind = NOW + 8 * DAY, dict(self.NOTHING, **blind)
            wanted = self.expected(now, hot=(), **{"b{}".format(slot): blind for slot in range(11)}) if enclosure else document([], [], now)
            self.assertSame(tree.look(now), wanted, "with an enclosure: {}".format(enclosure))

    def test_an_enclosure_and_a_controller_that_count_differently(self):
        """One of them begins with 0 and the other one with 1. The bays that are full tell how they belong together."""
        for enclosure, controller in ((1, 0), (0, 1)):
            tree, perc = self.server()
            for slot in range(12):
                tree.file("{}/Slot {:02}/slot".format(self.shelf, slot), slot + enclosure)
            perc.drives = {slot + controller: one for slot, one in perc.drives.items()}
            perc.installed(tree)
            text = re.sub(r'slot="(\d+)"', lambda found: 'slot="{}"'.format(int(found.group(1)) + enclosure), self.expected())
            self.assertSame(tree.look(), text, "the enclosure begins with {}".format(enclosure))

    def test_the_disk_at_the_edge_dies_where_both_count_differently(self):
        """The other ones fit into the bays in two ways then, as far as the enclosure can tell. But the script remembers where they were."""
        for enclosure, controller, dead in ((1, 0, 0), (0, 1, 11), (1, 0, 11), (0, 1, 0), (0, 0, 0), (1, 1, 11)):
            for feels in ("OK", "not installed", "unsupported"):
                tree, perc = self.server()
                perc.drive(11)
                for slot in range(12):
                    tree.files("{}/Slot {:02}".format(self.shelf, slot), slot=slot + enclosure, status="unsupported" if feels == "unsupported" else "OK")
                perc.drives = {slot + controller: one for slot, one in perc.drives.items()}
                perc.installed(tree)

                def expected(now, hot, **changes):
                    text = self.expected(now, hot=hot, **dict({"b11": last}, **changes))
                    return re.sub(r'slot="(\d+)"', lambda found: 'slot="{}"'.format(int(found.group(1)) + enclosure), text)

                last = dict(model="ST16000NM002G", serial="ZL2P0011", size=self.SIZE, group="DG0 / RAID6", state="ok")
                words = "the enclosure begins with {}, the controller with {}, and it says {}".format(enclosure, controller, feels)
                self.assertSame(tree.look(NOW - HOUR), expected(NOW - HOUR, range(12)), words)
                del perc.drives[dead + controller]
                perc.groups[0], perc.missing = ("RAID6", "Dgrd"), [0]
                perc.installed(tree)
                tree.file("{}/Slot {:02}/status".format(self.shelf, dead), feels)
                gone = dict(last, serial="ZL2P{:04}".format(dead), state="failed", why="gone since 2026-12-24 00:00")
                for now in (NOW, NOW + DAY):
                    self.assertSame(tree.look(now), expected(now, [slot for slot in range(12) if slot != dead], **{"b{}".format(dead): gone}), words)

    def test_controllers_that_begin_with_another_number(self):
        """Where the last bay has the number 4, there is no bay 0. But when bay 0 is just empty, it still has to be shown."""
        for full, every in (((1, 2, 4), range(1, 5)), ((1, 2), range(4)), ((0, 4), range(5))):
            tree, perc = Tree(self), Perc(room=4)
            tree.card(0, "megaraid_sas", "0000:3b:00.0")
            for slot in full:
                perc.drive(slot)
            perc.installed(tree)
            self.assertSame(tree.look(), document([
                line("raid0-64", slot, "/c0/e64/s{}".format(slot), "", "ST16000NM002G", "ZL2P{:04}".format(slot), self.SIZE, "DG0 / RAID6")
                if slot in full else line("raid0-64", slot, "/c0/e64/s{}".format(slot), state="empty") for slot in every],
                [("raid0-64", "", "BP15G+EXP", len(every), 1, 1)], heats=[("raid0-64", slot, 30 + slot) for slot in full]), "{} are full".format(full))

    def test_the_last_disk_dies_where_the_first_bay_is_number_one(self):
        """Only this disk showed how the controller counts, so somebody has to remember it. In the end a new firmware counts in another way."""
        tree, perc = Tree(self), Perc(room=4)
        tree.card(0, "megaraid_sas", "0000:3b:00.0")

        def expected(now, slots, hot, **last):
            """`slots`: where the disks 1 to 4 are, `hot`: how many of them live, `last`: how the last one is."""
            box, bays = "raid0-64", []
            for disk, slot in enumerate(slots, 1):
                about = ("", "ST16000NM002G", "ZL2P{:04}".format(disk), self.SIZE, "DG0 / RAID6")
                bays.append(line(box, slot, "/c0/e64/s{}".format(slot), *about, **(last if disk == 4 else {})))
            return document(bays, [(box, "", "BP15G+EXP", 4, 1, 1)], now, heats=[(box, slots[disk], 31 + disk) for disk in range(hot)])

        for slot in range(1, 5):
            perc.drive(slot)
        perc.installed(tree)
        self.assertSame(tree.look(NOW - HOUR), expected(NOW - HOUR, range(1, 5), 4))
        drives = dict(perc.drives)
        del perc.drives[4]
        perc.groups[0], perc.missing = ("RAID6", "Dgrd"), [0]
        perc.installed(tree)
        for now in (NOW, NOW + DAY):
            self.assertSame(tree.look(now), expected(now, range(1, 5), 3, state="failed", why="gone since 2026-12-24 00:00"))
        perc.drives = {slot - 1: one for slot, one in drives.items()}
        perc.groups[0], perc.missing = ("RAID6", "Optl"), []
        perc.installed(tree)
        self.assertSame(tree.look(NOW + 2 * DAY), expected(NOW + 2 * DAY, range(4), 4))

    def test_a_disk_that_the_controller_does_not_list(self):
        """Something is in the last bay, but not even the controller can speak with it."""
        tree, _ = self.server()
        tree.file(self.shelf + "/Slot 11/status", "OK")
        self.assertSame(tree.look(), self.expected(b11=dict(state="unknown", why="this server does not see the disk")))

    def test_an_empty_shelf_beside_it(self):
        """The controller has nothing to do with it."""
        tree, _ = self.server()
        tree.shelf(tree.card(5, "mpt3sas", "0000:af:00.0"), "5:0:9:0", "0x500093d012345678", "DELL", "MD1400", {0: "Slot 0"})
        wanted = self.expected().splitlines(True)
        wanted.insert(14, line("0x500093d012345678", 0, "Slot 0", state="empty"))
        wanted.insert(-7, document([], [("0x500093d012345678", "DELL", "MD1400", 1, 0, 1)]).splitlines(True)[1])
        self.assertSame(tree.look(), "".join(wanted))

    def second_card(self, tree, driver, pci, **about):
        """Another card, on which one of three disks has failed. Its tool begins to count at 0 as well."""
        tree.disk("sdc", tree.card(5, driver, pci), "5:2:0:0", "MR9361-8i", "00aa", "", 1000, "AVAGO")
        other = Perc(room=4, eid=8, groups=[("RAID6", "Dgrd")], product="VirtualSES", pci="00:" + pci[5:].replace(".", ":0"), older=True)
        for slot in range(3):
            other.drive(slot, serial="OTHER{:04}".format(slot), wwn="5000C500FFFF{:04X}".format(slot * 4))
        other.drive(1, State="Offln")
        return other

    def found_at(self, tree, now):
        """Name of a box -> how its disks are."""
        tree.look(now)
        return {box.id: [bay.state()[0] for _, bay in sorted(box.bays.items())] for box in tree.boxes}

    def test_the_tools_of_two_makers(self):
        """A card of Dell and one of Broadcom. The driver is the same, and each tool knows only the cards of its own maker."""
        tree, _ = self.server()
        well = ["ok"] * 10 + ["spare", "empty"]
        other = self.second_card(tree, "megaraid_sas", "0000:af:00.0")
        self.assertEqual((self.found_at(tree, NOW), [one["volumes"] for one in tree.hidden]), ({self.ENCLOSURE: well}, [["sdc"]]))
        tree.answer("storcli64 /call show all J nolog", "")  # It is broken, and nobody has ever heard of that card. That is said once.
        self.assertEqual((self.found_at(tree, NOW + MINUTE * 10), [one["why"] for one in tree.hidden], len(tree.notes), tree.short), ({self.ENCLOSURE: well}, ["silent"], 1, {}))
        other.installed(tree, "storcli64")
        both = {self.ENCLOSURE: well, "raid0-8": ["ok", "failed", "ok", "empty"]}
        self.assertEqual((self.found_at(tree, NOW + HOUR), tree.hidden, tree.notes, tree.short), (both, [], [], {}))
        # The second one does not answer. What it said counts for a while, and the first one is heard all the same.
        tree.answer("storcli64 /call show all J nolog", "")
        self.assertEqual((self.found_at(tree, NOW + HOUR + 10 * MINUTE), tree.hidden), (both, []))
        found = self.found_at(tree, NOW + 3 * DAY)
        self.assertEqual((found[self.ENCLOSURE], found["raid0-8"][0]), (well, "unknown"))
        # One of the two only gets no answer from its card. That is no reason to forget the disks of the other one either.
        busy = json.dumps({"Controllers": [{"Command Status": {"Controller": 0, "Status": "Failure", "Description": "busy"}}]})
        for program, its, others in (("storcli64", "raid0-8", self.ENCLOSURE), ("perccli64", self.ENCLOSURE, "raid0-8")):
            with self.subTest(program=program):
                tree, perc = self.server()
                self.second_card(tree, "megaraid_sas", "0000:af:00.0").installed(tree, "storcli64")
                self.assertEqual(self.found_at(tree, NOW), both)
                tree.answer(program + " /call show all J nolog", busy)
                self.assertEqual((self.found_at(tree, NOW + 10 * MINUTE), tree.hidden, tree.notes), (both, [], []))
                found = self.found_at(tree, NOW + 9 * DAY)
                self.assertEqual((set(found), found[its][0]), (set(both), "unknown"))
                if program == "storcli64":
                    self.assertEqual(found[others], both[others])
                perc.installed(tree)
                self.second_card(tree, "megaraid_sas", "0000:af:00.0").installed(tree, "storcli64")
                self.assertEqual(self.found_at(tree, NOW + 9 * DAY + HOUR), both)

    def test_the_tools_of_two_generations(self):
        """Both call their controller 0 and its array DG0. The array of one that misses a disk is no trouble of the other one."""
        tree, _ = self.server()
        other = self.second_card(tree, "mpi3mr", "0000:af:00.0")
        tree.answer("perccli2 /call show J", other.answers(other.all()))
        tree.answer("perccli2 /call/eall/sall show all J", other.answers(other.details()))
        for now in (NOW, NOW + HOUR):
            self.assertEqual(self.found_at(tree, now), {self.ENCLOSURE: ["ok"] * 10 + ["spare", "empty"], "raid0-8": ["ok", "failed", "ok", "empty"]})
        pools = [{pool for bay in box.bays.values() for pool in bay.pools} for box in tree.boxes]
        self.assertEqual((len(pools), pools[0] & pools[1]), (2, set()))
        # A disk that was gone before anybody looked is missed at its own array.
        del other.drives[1]
        tree.memory = {}
        tree.answer("perccli2 /call show J", other.answers(other.all()))
        tree.answer("perccli2 /call/eall/sall show all J", other.answers(other.details()))
        tree.look(NOW + DAY)
        self.assertEqual([(one["name"], one["missing"]) for one in tree.short.values()], [("DG0 / RAID6", 1)])

    def test_two_tools_for_the_same_controller(self):
        """Somebody installed both. The second one is only asked when the first one does not know the controller."""
        tree, perc = self.server()
        nobody = json.dumps({"Controllers": [{"Command Status": {"Status": "Failure", "Description": "No Controller found"}}]})
        tree.answer("storcli64 /call show all J nolog", "")
        self.assertSame(tree.look(), self.expected())
        perc.installed(tree, "storcli64")
        tree.answer("perccli64 /call show all J nolog", nobody)
        self.assertSame(tree.look(NOW + HOUR), self.expected(NOW + HOUR))
        # When the first one gets no answer, the second one would not either.
        tree.answer("perccli64 /call show all J nolog", "")
        self.assertIs(states.raid(states.Server(str(tree.root), str(tree.answers)), *states.TOOLS["raid"]), False)

    def test_a_silent_zpool_does_not_matter_to_the_controller(self):
        """Its disks cannot be part of a ZFS pool, because Linux does not see them. That goes for those that belong to no array as well: a spare, and
        one that waits for work."""
        tree, perc = self.server()
        perc.drive(10, State="GHS", DG="-")
        perc.drive(11, State="UGood", DG="-")
        tree.file(self.shelf + "/Slot 11/status", "OK")
        perc.installed(tree)
        tree.file("/sys/module/zfs/version", "2.1.15-1")
        tree.answer("zpool list", "")
        new = dict(state="ok", model="ST16000NM002G", serial="ZL2P0011", size=self.SIZE)
        self.assertSame(tree.look(), self.expected(hot=range(12), b10=dict(group=""), b11=new))

    def test_volumes_of_a_single_disk(self):
        """Some controllers cannot pass on a disk as it is. So people let them make a volume of every disk, and put ZFS on top of them. What ZFS
        says about such a volume, it says about the disk. A volume on two disks tells nothing about one of them, and neither does one that
        lost its second disk."""
        number, groups = "/dev/disk/by-id/wwn-0x600508e0000000001122334455667782-part1", ["DG{} / RAID0, tank / raidz1-0".format(group) for group in range(3)]
        groups += ["DG3 / RAID0, /scratch", "DG4 / RAID1", "DG4 / RAID1", "DG5 / RAID0", "DG6 / RAID0", "DG6 / RAID0"]

        def expected(now, hot=range(9), **changes):
            bays = []
            for slot, group in enumerate(groups):
                about = dict(model="ST16000NM002G", serial="ZL2P{:04}".format(slot), size=self.SIZE, group=group)
                bays.append(line("raid0-64", slot, "/c0/e64/s{}".format(slot), **dict(about, **changes.get("b{}".format(slot), {}))))
            bays.append(line("raid0-64", 9, "/c0/e64/s9", state="empty"))
            return document(bays, [("raid0-64", "", "BP15G+EXP", 10, 1, 1)], now, heats=[("raid0-64", slot, 30 + slot) for slot in hot])

        for older in (False, True):
            tree, perc = Tree(self), Perc(room=10, groups=[("RAID0", "Optl")] * 4 + [("RAID1", "Optl"), ("RAID0", "OfLn"), ("RAID0", "Optl")], older=older)
            host = tree.card(0, "megaraid_sas", "0000:3b:00.0")
            for slot, group in enumerate((0, 1, 2, 3, 4, 4, 5, 6, 6)):
                perc.drive(slot, DG=group)
            perc.missing = [5]
            for group in range(7):
                name, wwn = letters(group), "600508e000000000112233445566778{}".format(group)
                tree.disk(name, host, perc.address(group), "PERC H755 Front", "00f1a2b3c4d5e6f{}".format(group), wwn, 31251759104, "DELL", (name + "1",))
            tree.link(number, "/dev/sdc1")
            tree.file("/proc/mounts", "/dev/sdd1 /scratch xfs rw 0 0\n/dev/sde1 / xfs rw 0 0\n/dev/sdf1 /lost xfs rw 0 0\n/dev/sdg1 /both xfs rw 0 0")
            perc.installed(tree)
            pool = Pool("tank", {"raidz1-0": ["/dev/sda1", "/dev/sdb1", number]})
            # Also at the first look, the number of a volume tells which disk ZFS has lost.
            pool.leaves[number].update(state="CANT_OPEN", aux="CORRUPT_DATA")
            zpool(tree, pool)
            self.assertSame(tree.look(NOW - DAY), expected(NOW - DAY, b2=dict(state="failed", why="corrupted data")))
            pool.leaves[number].update(state="ONLINE", aux="")
            zpool(tree, pool)
            self.assertSame(tree.look(NOW - HOUR), expected(NOW - HOUR))
            # The last one is a volume that the tool does not list. It is none of these disks, because each of them has its own volume.
            tree.disk("sdh", host, "0:3:0:0", "PERC H755 Front", "", "", vendor="DELL", parts=("sdh1",))
            pool = Pool("tank", {"raidz1-0": ["/dev/sda1", "/dev/sdb1", number]}, cache=["/dev/sde1", "/dev/sdh1"])
            for path in ("/dev/sdb1", "/dev/sde1", "/dev/sdh1"):
                pool.leaves[path].update(state="FAULTED", aux="ERR_EXCEEDED")
            zpool(tree, pool)
            broken = dict(state="failed", why="too many errors")
            self.assertSame(tree.look(), expected(NOW, b1=broken))
            notes = ["A pool misses a disk, and nobody knows in which bay it was: /dev/sd{}1".format(letter) for letter in "eh"]
            self.assertEqual(tree.notes, notes)
            # Nobody lists the next one any more, but ZFS misses its volume.
            del perc.drives[2]
            perc.groups[2], perc.missing = ("RAID0", "OfLn"), [2, 5]
            perc.installed(tree)
            tree.pull("sdc")
            tree.remove(number)
            pool.leaves[number].update(state="CANT_OPEN", was=True)
            zpool(tree, pool)
            now, hot, gone = NOW + HOUR, [slot for slot in range(9) if slot != 2], dict(state="failed", why="gone since 2026-12-24 01:00")
            self.assertSame(tree.look(now), expected(now, hot, b1=broken, b2=gone))
            self.assertEqual(tree.notes, notes)
            # Linux does not show the volume of one disk. But ZFS has trouble with another volume, and the tool lists that one as a mirror.
            tree.pull("sdd")
            tree.file("/proc/mounts", "")
            pool.leaves["/dev/sdh1"].update(state="ONLINE", aux="")
            zpool(tree, pool)
            self.assertSame(tree.look(now + HOUR), expected(now + HOUR, hot, b1=broken, b2=gone, b3=dict(group="DG3 / RAID0")))
            self.assertEqual(tree.notes, notes[:1])
            # When zpool says nothing, nobody knows whether it has trouble with those that have no other work.
            tree.forget("zpool status -P")
            tree.answer("zpool list", "")
            tree.memory, mute = {}, {"b{}".format(slot): dict(Silence.MUTE, group="DG{} / RAID0".format(slot)) for slot in (0, 1, 3)}
            self.assertSame(tree.look(), expected(NOW, hot, b2=self.NOTHING, **mute))

    def test_volumes_that_nobody_can_find_again(self):
        """The newest controllers do not tell which volume Linux means, although some numbers look alike. When ZFS has trouble with one of them, it
        may be each disk that is a volume of its own, so nobody can say that one of these is fine. All others have nothing to do with it: the
        mirror, the disk that Linux sees itself, and the disk of the other controller."""
        def expected(now, some="", **changes):
            """`some`: what is wrong with one of the volumes."""
            bays, groups = [], ["DG{} / RAID0".format(slot) for slot in range(3)] + ["DG3 / RAID1"] * 2 + ["tank / raidz1-0", "DG0 / RAID0"]
            for slot, group in enumerate(groups):
                number, place = (1, 0) if slot == 6 else (0, slot)
                about = dict(model="ST16000NM002G", serial="ZL2P{:04}".format(number * 100 + place), size=self.SIZE, group=group, device="sde" if slot == 5 else "")
                if some and slot < 3:
                    about.update(state="unknown", why="tank has trouble with a volume of the RAID controller, and nobody can tell which disk that is: " + some)
                bays.append(line("raid{}-306".format(number), place, "/c{}/e306/s{}".format(number, place), **dict(about, **changes.get("b{}".format(slot), {}))))
            boxes = [("raid{}-306".format(number), "Dell Inc.", "PowerEdge R760", room, 1, 1) for number, room in ((0, 6), (1, 1))]
            return document(bays, boxes, now, heats=[("raid0-306", slot, 30 + slot) for slot in range(6)] + [("raid1-306", 0, 30)])

        for pci in ("00:01:00:00", "N/A"):
            tree, perc = Tree(self), Perc(room=6, eid=306, groups=[("RAID0", "Optl")] * 3 + [("RAID1", "Optl")], pci=pci, older=True)
            tree.server("Dell Inc.", "PowerEdge R760")
            hosts = [tree.card(0, "mpi3mr", "0000:01:00.0"), tree.card(1, "mpi3mr", "0000:c1:00.0"), tree.card(2, "ahci", "0000:65:00.0")]
            for slot, group in enumerate((0, 1, 2, 3, 3, "-")):
                perc.drive(slot, DG=group, State="JBOD" if group == "-" else "Onln")
            other = Perc(room=1, eid=306, groups=[("RAID0", "Optl")], pci="00:c1:00:00", number=1)
            other.drive(0)
            for name, host, target in (("sda", 0, 1), ("sdb", 0, 2), ("sdc", 0, 3), ("sdd", 0, 4), ("sdf", 1, 1), ("sdg", 2, 0)):
                model = "DELLBOSS VD" if host == 2 else "PERC H965i Front"
                tree.disk(name, hosts[host], "{}:0:{}:0".format(host, target), model, "", "", vendor="DELL", parts=(name + "1",))
            tree.disk("sde", hosts[0], "0:0:245:0", "ST16000NM002G", "ZL2P0005", "5000c500b2c30014", parts=("sde1",))
            tree.mapped("dm-0", "both", "LVM-1", ["sda", "sdc"], 1000, ["/dev/mapper/both"])
            tree.answer("perccli2 /call show J", perc.answers(perc.all(), other.all()))
            tree.answer("perccli2 /call/eall/sall show all J", perc.answers(perc.details(), other.details()))
            pool = Pool("tank", {"raidz1-0": ["/dev/sda1", "/dev/sdb1", "/dev/sdc1", "/dev/sde1", "/dev/sdf1"]}, cache=["/dev/sdg1", "/dev/mapper/both"])
            zpool(tree, pool)
            self.assertSame(tree.look(NOW - HOUR), expected(NOW - HOUR), pci)
            # The one on the board is no volume of these controllers, and what rests on several volumes tells nothing about one of them.
            for path in ("/dev/sde1", "/dev/sdg1", "/dev/mapper/both"):
                pool.leaves[path].update(state="FAULTED", aux="ERR_EXCEEDED")
            zpool(tree, pool)
            broken = dict(state="failed", why="too many errors")
            self.assertSame(tree.look(NOW - MINUTE), expected(NOW - MINUTE, b5=broken), pci)
            notes = ["A pool misses a disk, and nobody knows in which bay it was: " + path for path in ("/dev/sdg1", "/dev/mapper/both")]
            self.assertEqual(tree.notes, notes)
            pool.leaves["/dev/sdb1"].update(errors=(3, 0, 0))
            zpool(tree, pool)
            self.assertSame(tree.look(), expected(NOW, some="3 read errors", b5=broken), pci)
            pool.leaves["/dev/sdb1"].update(state="FAULTED", errors=(0, 0, 0), aux="ERR_EXCEEDED")
            zpool(tree, pool)
            self.assertSame(tree.look(NOW + MINUTE), expected(NOW + MINUTE, some="too many errors", b5=broken), pci)
            self.assertEqual(tree.notes, [notes[0].replace("sdg1", "sdb1")] + notes)
            # What was good the last time may be bad by now.
            pool.leaves["/dev/sdb1"].update(state="ONLINE", aux="")
            zpool(tree, pool)
            self.assertSame(tree.look(NOW + 2 * MINUTE), expected(NOW + 2 * MINUTE, b5=broken), pci)
            tree.forget("zpool status -P")
            tree.answer("zpool list", "")
            self.assertSame(tree.look(NOW + 3 * MINUTE), expected(NOW + 3 * MINUTE, b5=broken), pci)
            silent = "zpool has not answered since 2026-12-24 00:02"
            blind = dict(state="unknown", why="tank has trouble with a volume of the RAID controller, and nobody can tell which disk that is: " + silent)
            self.assertSame(tree.look(NOW + HOUR), expected(NOW + HOUR, some=silent, b5=broken, b6=blind), pci)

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

      Logical Drive: 3
         Size: 100.0 GB
         Fault Tolerance: 1+0
         Status: OK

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


class RaidVolumesThatMissADisk(Compared):
    def test_the_words_of_each_tool(self):
        """Only what says that a disk is missing. A volume that grows or is checked misses nothing."""
        for state, short in (("Optl", False), ("Dgrd", True), ("Pdgd", True), ("OfLn", True), ("Rec", False), ("Cac", False)):
            tree, perc = Tree(self), Perc(room=4, groups=[("RAID6", state)])
            tree.card(0, "megaraid_sas", "0000:3b:00.0")
            for slot in range(3):
                perc.drive(slot)
            perc.installed(tree)
            tree.look()
            self.assertEqual(tree.short, {"raid raid0 DG0": {"name": "DG0 / RAID6", "missing": 1}} if short else {}, state)
            perc.drive(1, State="Rbld")
            perc.installed(tree)
            tree.look(NOW + HOUR)
            self.assertEqual(tree.short, {}, "the bay tells what goes on")
        for status, short in (("OK", False), ("Interim Recovery Mode", True), ("Failed", True), ("Ready for Rebuild", True), ("Transforming", False), ("Recovering, 12% complete", False)):
            tree = Tree(self)
            tree.card(0, "smartpqi", "0000:5c:00.0")
            tree.answer("ssacli ctrl all show config detail", SSACLI.format(
                first="", second=ssacli_drive("1I:1:2", "W0A00002"), spare="", third=ssacli_drive("3E:1:1", "W0B00001"), fourth=ssacli_drive("3E:1:2", "W0B00002"), free="", volume=status))
            tree.look()
            self.assertEqual(list(tree.short.values()), [{"name": "Array B / RAID 1+0", "missing": 1}] if short else [], status)

    def test_a_bad_disk_that_the_controller_does_not_support(self):
        tree, perc = Tree(self), Perc(room=4)
        tree.card(0, "megaraid_sas", "0000:3b:00.0")
        perc.drive(0)
        perc.drive(1, State="UBUnsp", DG="-")
        perc.installed(tree)
        tree.look()
        self.assertEqual([bay.state() for _, bay in sorted(tree.boxes[0].bays.items())][:2], [("ok", ""), ("failed", "unconfigured bad")])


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
        # Another shelf says nothing about itself, not even how many bays it has. Only the port tells that it is one.
        text = (tree.answers / "ssacli ctrl all show config detail").read_text().replace("      Drive Bays: 3\n", "")
        text, found = re.subn(r"   Enclosure SEP .*?\n\n", "", text, flags=re.S)
        self.assertEqual(found, 1)
        tree.answer("ssacli ctrl all show config detail", text)
        tree.memory = {}
        self.assertSame(tree.look(), document(front + behind[1:2], [boxes[0], ("raid0-3E-1", "", "", 1, 0, 0)], heats=heats + [("raid0-3E-1", 2, 30)]))

    def test_volumes_of_a_single_disk_of_hpe(self):
        """ssacli prints the number that Linux knows a volume by. The others rest on several disks, and one of these has lost its second disk, so
        they say nothing about any disk. Linux does not show the last one."""
        tree = Tree(self)
        tree.server("HPE", "ProLiant DL380 Gen10")
        host, wwn = tree.card(0, "smartpqi", "0000:5c:00.0"), "600508b1001c000000000000000000a{}".format
        text = SSACLI[:SSACLI.index("   Physical Drives")].replace("Drive Bays: 4", "Drive Bays: 8")
        volumes = (("A", 0, "OK", (1,)), ("B", 0, "OK", (2,)), ("C", 1, "OK", (3, 4)), ("D", 0, "OK", (5, 6)), ("E", 0, "Failed", (7,)), ("F", 0, "OK", (8,)))
        for number, (array, level, status, slots) in enumerate(volumes):
            if array != "F":
                name = letters(number)
                tree.disk(name, host, "0:1:0:{}".format(number), "LOGICAL VOLUME", "PABCD0ARH00001", wwn(number), 2344160432, "HPE", (name + "1",))
            text += "   Array: {}\n      Status: OK\n\n      Logical Drive: {}\n".format(array, number + 1)
            text += "         Fault Tolerance: {}\n         Status: {}\n         Unique Identifier: {}\n\n".format(level, status, wwn(number).upper())
            text += "".join(ssacli_drive("1I:1:{}".format(slot), "W0A0000{}".format(slot)) for slot in slots) + "\n"
        tree.answer("ssacli ctrl all show config detail", text)
        pool = Pool("tank", {"mirror-0": ["/dev/sda1", "/dev/sdb1"]}, cache=["/dev/sdc1", "/dev/sdd1", "/dev/sde1"])
        for letter in "bcde":
            pool.leaves["/dev/sd{}1".format(letter)].update(state="FAULTED", aux="ERR_EXCEEDED")
        zpool(tree, pool)
        groups = ["Array A / RAID 0, tank / mirror-0", "Array B / RAID 0, tank / mirror-0"]
        groups += ["Array C / RAID 1"] * 2 + ["Array D / RAID 0"] * 2 + ["Array E / RAID 0", "Array F / RAID 0"]
        self.assertSame(tree.look(), document([
            line("raid0-1", slot, "1I:1:{}".format(slot), "", "HPE EG001200JWJNK", "W0A0000{}".format(slot), 1200000000000, group,
                 *(("failed", "too many errors") if slot == 2 else ())) for slot, group in enumerate(groups, 1)],
            [("raid0-1", "HPE", "ProLiant DL380 Gen10", 8, 1, 1)], heats=[("raid0-1", slot, 30) for slot in range(1, 9)]))
        self.assertEqual(tree.notes, ["A pool misses a disk, and nobody knows in which bay it was: /dev/sd{}1".format(letter) for letter in "cde"])

    def test_the_newest_controllers(self):
        """perccli2 and storcli2 have two words for a drive, and other tables."""
        tree = Tree(self)
        tree.server("Dell Inc.", "PowerEdge R760")
        host = tree.card(0, "mpi3mr", "0000:01:00.0")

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
        # Linux knows the enclosure as well, but none of its disks.
        shelf = tree.shelf(host, "0:0:306:0", "0x500056b3aabbccff", "DP", "BP_PSV", {slot: "Slot {:02}".format(slot) for slot in range(8)})
        for slot in range(4):
            tree.file("{}/Slot {:02}/status".format(shelf, slot), "OK")
        answers((0, "Conf", "Good", 0), (1, "Conf", "Good", 0), (2, "Conf", "Good", 0), (3, "GHS", "Good", "-"))
        tree.memory = {}
        text = document([bay(0, "DG0 / RAID5"), bay(1, "DG0 / RAID5"), bay(2, "DG0 / RAID5"), bay(3, state="spare")] + empty, boxes, heats=heats)
        self.assertSame(tree.look(), re.sub(r"/c0/e306/s(\d)", r"Slot 0\1", text.replace("raid0-306", "0x500056b3aabbccff")))

    def test_drives_without_an_enclosure(self):
        """Some controllers are connected to their disks directly, and some to a few of them. Nobody says how many bays there are."""
        for also in (False, True):
            tree, perc = Tree(self), Perc(room=2)
            tree.card(0, "megaraid_sas", "0000:3b:00.0")
            perc.drive(0, State="JBOD", DG="-")
            if also:
                perc.drive(1)
                tree.answer("storcli64 /call/eall/sall show all J nolog", perc.answers(perc.details()))
            whole, detail = perc.all(), perc.details()
            whole["PD LIST"][0]["EID:Slt"] = " :0"
            whole["JBOD LIST"] = whole["PD LIST"][:1]  # Some versions list a disk in two tables.
            if not also:
                del whole["Enclosure LIST"], whole["VD LIST"]
            tree.answer("storcli64 /call show all J nolog", perc.answers(whole))
            tree.answer("storcli64 /call/sall show all J nolog", perc.answers(json.loads(json.dumps(detail).replace("/c0/e64/s0", "/c0/s0").replace("64:0", " :0"))))
            bays, boxes = [line("raid0", 0, "/c0/s0", "", "ST16000NM002G", "ZL2P0000", 16000900661248)], [("raid0", "", "", 1, 1, 0)]
            if also:
                bays.append(line("raid0-64", 0, "/c0/e64/s0", state="empty"))
                bays.append(line("raid0-64", 1, "/c0/e64/s1", "", "ST16000NM002G", "ZL2P0001", 16000900661248, "DG0 / RAID6"))
                boxes.append(("raid0-64", "", "BP15G+EXP", 2, 1, 1))
            self.assertSame(tree.look(), document(bays, boxes, heats=[("raid0", 0, 30), ("raid0-64", 1, 31)][:1 + also]), "some have one: {}".format(also))

    def test_what_a_tool_leaves_out(self):
        """One odd row must not hide all the others, and a "-" is no number."""
        tree, perc = Tree(self), Perc()
        tree.card(0, "megaraid_sas", "0000:3b:00.0")
        for slot, about in enumerate((dict(DG=7), dict(State="Rbld"), {}, {}, {})):
            perc.drive(slot, **about)
        whole, detail = perc.all(), json.dumps(perc.details())
        whole["Enclosure LIST"][0]["Slots"] = "-"
        whole["PD LIST"][3]["EID:Slt"] = "64:-"
        whole["PD LIST"][4]["EID:Slt"] = "70:4"  # Nobody mentions this enclosure.
        for old, new in ((" 32C (82.40 F)", " N/A"), ("Raw size", "Something else"), ("/c0/e64/s4", "/c0/e70/s4"), ("64:4", "70:4")):
            self.assertIn(old, detail)
            detail = detail.replace(old, new)
        perc.installed(tree)
        tree.answer("perccli64 /call show all J nolog", perc.answers(whole))
        tree.answer("perccli64 /call/eall/sall show all J nolog", perc.answers(json.loads(detail)))

        def bay(box, slot, group, state="ok"):
            return line("raid0-{}".format(box), slot, "/c0/e{}/s{}".format(box, slot), "", "ST16000NM002G", "ZL2P{:04}".format(slot), 16000093207396, group, state)

        self.assertSame(tree.look(), document(
            [bay(64, 0, "DG7"), bay(64, 1, "DG0 / RAID6", "rebuild"), bay(64, 2, "DG0 / RAID6"), bay(70, 4, "DG0 / RAID6")],
            [("raid0-64", "", "BP15G+EXP", 3, 1, 0), ("raid0-70", "", "", 1, 1, 0)], heats=[("raid0-64", 0, 30), ("raid0-64", 1, 31), ("raid0-70", 4, 34)]))

    def test_the_only_disk_of_a_controller(self):
        """Somebody takes it out. The bays are still there."""
        tree, perc = Tree(self), Perc(room=2)
        tree.card(0, "megaraid_sas", "0000:3b:00.0")
        perc.drive(0, State="UGood", DG="-")
        perc.installed(tree)
        disk = dict(model="ST16000NM002G", serial="ZL2P0000", size=16000900661248)
        bays, box = [line("raid0-64", 0, "/c0/e64/s0", **disk), line("raid0-64", 1, "/c0/e64/s1", state="empty")], [("raid0-64", "", "BP15G+EXP", 2, 1, 1)]
        self.assertSame(tree.look(), document(bays, box, heats=[("raid0-64", 0, 30)]))
        perc.drives.clear()
        perc.installed(tree)
        bays[0] = line("raid0-64", 0, "/c0/e64/s0", state="warn", why="taken out", **disk)
        self.assertSame(tree.look(NOW + HOUR), document(bays, box, NOW + HOUR))
        bays[0] = line("raid0-64", 0, "/c0/e64/s0", state="empty")
        for later in (2 * DAY, 9 * DAY):
            self.assertSame(tree.look(NOW + later), document(bays, box, NOW + later))

    def test_answers_without_a_controller(self):
        """The tool is there, the controller is not. That is no trouble."""
        nobody = '{"Controllers": [{"Command Status": {"Status": "Failure", "Description": "No Controller found"}}]}'
        for text in (nobody, "{}", "[]", "Segmentation fault", '{"Controllers": 7}'):
            tree = Tree(self)
            tree.answer("storcli64 /call show all J nolog", text)
            tree.answer("ssacli ctrl all show config detail", "\nError: No controllers detected. Possible causes:\n")
            self.assertSame(tree.look(), document([], []), text)

    def test_two_controllers(self):
        """Both call their enclosure 249 and their first group 0. A disk of the second one breaks. Linux may know the enclosures or not, and
        then only the place of the card tells which one belongs to which controller."""
        for enclosures in (False, True):
            tree, ones = Tree(self), [Perc(room=2, eid=249, pci="00:3b:00:00"), Perc(room=2, eid=249, pci="00:af:00:00", number=1)]
            tree.server("Dell Inc.", "PowerEdge R750")
            names = ["0x500056b31234ab{}0".format(number) if enclosures else "raid{}-249".format(number) for number in range(2)]
            for number, perc in enumerate(ones):
                host = tree.card(number, "megaraid_sas", "0000:{}:00.0".format(perc.pci[3:5]))
                if enclosures:  # Linux gives a device of such a controller two numbers: 1 * 128 + 121.
                    shelf = tree.shelf(host, "{}:1:121:0".format(number), names[number], "DP", "BP15G+EXP", {slot: "Slot 0{}".format(slot) for slot in range(2)})
                for slot in range(2):
                    perc.drive(slot)
                    if enclosures:
                        tree.file("{}/Slot 0{}/status".format(shelf, slot), "OK")
            ones[1].drive(1, State="Failed")
            for command, answers in (("/call show all", [perc.all() for perc in ones]), ("/call/eall/sall show all", [perc.details() for perc in ones])):
                tree.answer("perccli64 {} J nolog".format(command), ones[0].answers(*answers))
            both = [(number, slot) for number in range(2) for slot in range(2)]
            bays = [line(
                names[number], slot, "Slot 0{}".format(slot) if enclosures else "/c{}/e249/s{}".format(number, slot), "", "ST16000NM002G",
                "ZL2P{:04}".format(number * 100 + slot), 16000900661248, "DG0 / RAID6", *("failed", "failed") * (number == slot == 1)) for number, slot in both]
            self.assertSame(tree.look(), document(
                bays, [(name, "Dell Inc.", "PowerEdge R750", 2, 1, 1) for name in names], heats=[(names[number], slot, 30 + slot) for number, slot in both]))

    def test_one_of_two_controllers(self):
        """The tool cannot reach the second one. That does not matter to the first one, and a bay behind the second one does not disappear. Or
        the only disk of the second one dies, and then its enclosure has no disk any more."""
        names = ["0x500056b31234ab00", "0x500056b31234ab10"]

        def server(second, feels="OK"):
            """`second`: the drives of the second controller, or None when the tool does not reach it."""
            tree, ones = Tree(self), [Perc(room=2, eid=64), Perc(room=2, eid=64, pci="00:af:00:00", number=1, groups=[("RAID0", "Optl" if second else "OfLn")])]
            for number, perc in enumerate(ones):
                host = tree.card(number, "megaraid_sas", "0000:{}:00.0".format(perc.pci[3:5]))
                shelf = tree.shelf(host, "{}:0:64:0".format(number), names[number], "DP", "BP15G+EXP", {slot: "Slot 0{}".format(slot) for slot in range(2)})
                tree.file(shelf + "/Slot 00/status", feels if number else "OK")
            ones[0].drive(0)
            for slot in second or ():
                ones[1].drive(slot)
            for command, answers in (("/call show all", [perc.all() for perc in ones]), ("/call/eall/sall show all", [perc.details() for perc in ones])):
                said = json.loads(ones[0].answers(*answers))
                if second is None:
                    said["Controllers"][1] = {"Command Status": {"Controller": 1, "Status": "Failure", "Description": "Controller 1 not found"}}
                tree.answer("perccli64 {} J nolog".format(command), json.dumps(said))
            return tree

        def expected(now, heats=((names[0], 0, 30), (names[1], 0, 30)), **about):
            """`about`: what is written about the only disk of the second controller."""
            disk = dict(model="ST16000NM002G", size=16000900661248)
            disks = [dict(disk, serial="ZL2P0000", group="DG0 / RAID6"), dict(dict(disk, serial="ZL2P0100", group="DG0 / RAID0"), **about)]
            bays = [line(names[number], slot, "Slot 0{}".format(slot), **(dict(state="empty") if slot else disks[number])) for number in range(2) for slot in range(2)]
            return document(bays, [(name, "DP", "BP15G+EXP", 2, 1, 1) for name in names], now, heats=heats)

        # Out of reach, from one moment to the other.
        tree = server((0,))
        self.assertSame(tree.look(), expected(NOW))
        silent = dict(state="unknown", why="the tool of the RAID controller has not answered since 2026-12-24 00:00")
        for later, about in ((10 * MINUTE, {}), (16 * MINUTE, silent)):
            memory, tree = tree.memory, server(None)
            tree.memory = memory
            self.assertSame(tree.look(NOW + later), expected(NOW + later, **about))
            self.assertEqual(tree.notes, [])
        # And out of reach at the first look.
        tree = server(None)
        blind = dict(RaidControllers.NOTHING, state="unknown", why=states.NO_TOOL)
        self.assertSame(tree.look(), expected(NOW, heats=[(names[0], 0, 30)], **blind))
        self.assertEqual(tree.notes, ["The tool of the RAID controller gets no answer from controller 1, so nobody knows the disks behind it."])
        # Or its only disk was dead before the first look. Only the enclosure still feels something.
        nobody = dict(RaidControllers.NOTHING, state="unknown", why="this server does not see the disk")
        self.assertSame(server(()).look(), expected(NOW, heats=[(names[0], 0, 30)], **nobody))
        # Its only disk dies, whatever the enclosure feels.
        for feels in ("OK", "not installed"):
            tree = server((0,))
            tree.look(NOW - HOUR)
            for later in (0, 2 * DAY):
                memory, tree = tree.memory, server((), feels)
                tree.memory = memory
                text = expected(NOW + later, heats=[(names[0], 0, 30)], state="failed", why="gone since 2026-12-24 00:00")
                self.assertSame(tree.look(NOW + later), text, "the enclosure says {}".format(feels))

    def test_disks_that_linux_and_the_tool_see(self):
        """An HBA shows every disk to Linux as well. Both speak about the same bay then, whoever counts its bays differently."""
        for first in (0, 1):
            tree, perc = Tree(self), Perc(room=4, product="SAS3x28", pci="00:3b:00:00")
            host = tree.card(0, "mpt3sas", "0000:3b:00.0")
            shelf = tree.shelf(host, "0:0:9:0", "0x500304801234567f", "SMC", "SC826E1C", {first + slot: "Slot{:02}".format(first + slot) for slot in range(4)})
            serials = ["ZL2P0000" + "0000C123ABCD", "ZL2P0001", "ZL2P0002"]
            for slot, serial in enumerate(serials):
                perc.drive(slot, State="JBOD", DG="-")
                place = "{}/port-0:0/end_device-0:0:{}".format(host, slot)
                tree.into(shelf, "Slot{:02}".format(first + slot), tree.disk(
                    letters(slot), place, "0:0:{}:0".format(slot), "ST16000NM002G", serial, "5000c500b2c3{:04x}".format(slot * 4)))
            # The tool prints the beginning of a long number, and of the last disk only its WWN.
            perc.drive(0, wwn="NA")
            perc.drive(1, predicted=1)
            perc.drive(2, serial="")
            perc.installed(tree, "storcli64")
            bays = [line("0x500304801234567f", first + slot, "Slot{:02}".format(first + slot), letters(slot), "ST16000NM002G", serial, 16000900661248,
                         state="warn" if slot == 1 else "ok", why="predicted failure" if slot == 1 else "") for slot, serial in enumerate(serials)]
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

    def test_two_backplanes_that_are_one_for_the_tool(self):
        """Two bays are in front of the server and two at its back. The controller counts them as one enclosure. No disk is written twice."""
        tree, perc = Tree(self), Perc(room=4, product="SAS3x28", pci="00:3b:00:00")
        host, bays, heats = tree.card(0, "mpt3sas", "0000:3b:00.0"), [], []
        names = ["0x50030480123456{}0".format(plane) for plane in range(2)]
        for plane, name in enumerate(names):
            shelf = tree.shelf(host, "0:0:{}:0".format(20 + plane), name, "SMC", "SC826E1C", {slot: "Slot0{}".format(slot) for slot in range(2)})
            for slot in range(2):
                number = plane * 2 + slot
                perc.drive(number, State="JBOD", DG="-", predicted=number // 3)
                disk = (letters(number), "ST16000NM002G", "ZL2P{:04}".format(number), 16000900661248)
                tree.into(shelf, "Slot0{}".format(slot), tree.disk(disk[0], host, "0:0:{}:0".format(number), disk[1], disk[2], ""))
                bays.append(line(name, slot, "Slot0{}".format(slot), *disk, **dict(state="warn", why="predicted failure") if number == 3 else {}))
                heats.append((name, slot, 30 + number))
        perc.installed(tree)
        self.assertSame(tree.look(), document(bays, [(name, "SMC", "SC826E1C", 2, 1, 1) for name in names], heats=heats))

    def test_a_dead_disk_that_only_the_tool_sees(self):
        """The other ones tell in which box it is, and that this box begins with 1."""
        tree, perc, front = Tree(self), Perc(room=4, product="SAS3x28", pci="00:3b:00:00"), "0x5003048012345600"
        host, shelf = tree.card(0, "mpt3sas", "0000:3b:00.0"), "0x5003048012345700"
        places = [
            tree.shelf(host, "0:0:20:0", front, "SMC", "SC846-P", {slot: "Slot0{}".format(slot) for slot in range(8)}),
            tree.shelf(host, "0:0:21:0", shelf, "SMC", "JBOD", {slot: "Slot0{}".format(slot) for slot in range(1, 5)})]
        bays = {(front, slot): line(front, slot, "Slot0{}".format(slot), state="empty") for slot in range(8)}
        for slot in range(4):
            disk = (letters(slot), "ST16000NM002G", "ZL2P{:04}".format(slot), 16000900661248)
            perc.drive(slot, State="UBad" if slot == 2 else "JBOD", DG="-")
            if slot == 2:
                tree.file(places[1] + "/Slot03/status", "OK")
                bays[shelf, 3] = line(shelf, 3, "Slot03", "", *disk[1:], state="failed", why="unconfigured bad")
            else:
                tree.into(places[1], "Slot0{}".format(slot + 1), tree.disk(disk[0], host, "0:0:{}:0".format(slot), disk[1], disk[2], ""))
                bays[shelf, slot + 1] = line(shelf, slot + 1, "Slot0{}".format(slot + 1), *disk)
        perc.installed(tree)
        self.assertSame(tree.look(), document(
            list(bays.values()), [(front, "SMC", "SC846-P", 8, 1, 1), (shelf, "SMC", "JBOD", 4, 0, 1)], heats=[(shelf, slot + 1, 30 + slot) for slot in range(4)]))

    def test_a_raid_controller_that_passes_its_disks_on(self):
        """ZFS has them then. Only the tool knows their bays, and Linux counts them as they come. The tool does not know who uses them."""
        tree, perc, pool = Tree(self), Perc(room=4), Pool("tank", {"raidz1-0": ["/dev/sd{}1".format(name) for name in "abcd"]})
        host = tree.card(0, "megaraid_sas", "0000:3b:00.0")
        for number, slot in enumerate((2, 0, 3, 1)):
            perc.drive(slot, State="JBOD", DG="-", wwn="")
            tree.disk(letters(number), host, "0:0:{}:0".format(20 + slot), "ST16000NM002G", "ZL2P{:04}".format(slot), "", parts=(letters(number) + "1",))
        perc.installed(tree)

        def expected(now, **changes):
            about = dict(model="ST16000NM002G", size=16000900661248, group="tank / raidz1-0")
            return document([line("raid0-64", slot, "/c0/e64/s{}".format(slot), **dict(
                about, device=device, serial="ZL2P{:04}".format(slot), **changes if slot == 1 else {})) for slot, device in enumerate(("sdb", "sdd", "sda", "sdc"))],
                [("raid0-64", "", "BP15G+EXP", 4, 1, 1)], now, heats=[("raid0-64", slot, 30 + slot) for slot in range(4)])

        zpool(tree, pool)
        self.assertSame(tree.look(NOW - HOUR), expected(NOW - HOUR))
        pool.leaves["/dev/sdd1"].update(state="FAULTED", aux="ERR_EXCEEDED")
        zpool(tree, pool)
        self.assertSame(tree.look(), expected(NOW, state="failed", why="too many errors"))
        pool.vdevs[0][1].pop()
        zpool(tree, pool)
        for later in (HOUR, 2 * HOUR):
            wanted = expected(NOW + later, state="failed", why="was thrown out of tank: too many errors").splitlines(True)
            wanted[3] = wanted[3].replace("tank / raidz1-0", "")
            self.assertSame(tree.look(NOW + later), "".join(wanted))

    def test_sizes(self):
        """A text is rounded, a number of sectors is not. But nobody says how big its sectors are."""
        for text, step, size in (
                ("14.553 TB [0x746c00000 Sectors]", 1024, 0x746c00000 * 512), ("3.493 TB [0x37e3ee56 Sectors]", 1024, 0x37e3ee56 * 4096),
                ("3.493 TiB [0x1bf1f72b0 Sectors]", 1024, 0x1bf1f72b0 * 512), ("1.2 TB", 1000, 1200000000000), ("7.68 TB", 1000, 7680000000000),
                ("446.625 GB", 1024, 479559942144), ("", 1024, 0), ("Unknown", 1000, 0)):
            self.assertEqual(states.size_of(text, step), size, text)


class HiddenDisks(Compared):
    """A card makes a volume of its disks, and Linux only shows that one. Where nobody tells about the disks, D-aquila has to know it: else
    a server looks fine as long as its last disk runs."""

    def cards(self, tree):
        """What is hidden, without the numbers of the cards."""
        tree.look()
        return [(one["name"], " ".join(one["volumes"]), one["tool"], one["why"]) for one in tree.hidden]

    def server(self):
        tree = Tree(self)
        tree.server("Dell Inc.", "PowerEdge R760")
        host = tree.card(0, "mpi3mr", "0000:01:00.0")
        for name, target in (("sda", 1), ("sdb", 2)):
            tree.disk(name, host, "0:0:{}:0".format(target), "PERC H965i Front", "00f1a2b3", "", vendor="DELL", parts=(name + "1",))
        return tree

    def answer(self, tree, **about):
        perc = Perc(room=2, eid=306, groups=[("RAID0", "Optl")] * 2, older=True, **dict({"pci": "00:01:00:00"}, **about))
        for slot in range(2):
            perc.drive(slot, DG=slot)
        tree.answer("perccli2 /call show J", perc.answers(perc.all()))
        tree.answer("perccli2 /call/eall/sall show all J", perc.answers(perc.details()))

    def test_a_raid_card_without_its_tool(self):
        tree = self.server()
        self.assertSame(tree.look(), document([], []))
        self.assertEqual([{name: one[name] for name in ("card", "name", "volumes", "tool", "why")} for one in tree.hidden], [
            {"card": "0000:01:00.0", "name": "PERC H965i Front", "volumes": ["sda", "sdb"], "tool": "perccli2", "why": "missing"}])
        self.assertIn(
            "# TYPE d_aquila_disks_hidden gauge\nd_aquila_disks_hidden 1\n"
            "# HELP d_aquila_disks_hidden_by Such a card, and why. why is missing, silent or no tool.\n# TYPE d_aquila_disks_hidden_by gauge\n"
            'd_aquila_disks_hidden_by{card="0000:01:00.0",called="PERC H965i Front",volumes="sda sdb",tool="perccli2",why="missing"} 1\n',
            readable(states.metrics(tree.boxes, NOW, tree.short, tree.hidden, {})))
        self.assertEqual(states.table(tree.boxes, tree.notes), (
            "Linux only shows sda, sdb of PERC H965i Front, and this program cannot see the disks behind it. Install its tool perccli2. "
            "Unless D-aquila has the account of the board management (BMC) of this server, nobody will notice when one of them breaks.\n"))
        # Somebody installs the tool. It is asked at once, and then nothing is hidden any more.
        self.answer(tree)
        tree.look(NOW + MINUTE)
        self.assertEqual((tree.hidden, tree.notes, [bay.state()[0] for bay in tree.boxes[0].bays.values()]), ([], [], ["ok", "ok"]))
        tree.look(NOW + 2 * MINUTE)  # What it said counts until it is asked again.
        self.assertEqual(tree.hidden, [])
        # And somebody takes it away again.
        for command in ("perccli2 /call show J", "perccli2 /call/eall/sall show all J"):
            tree.forget(command)
        tree.look(NOW + 20 * MINUTE)
        self.assertEqual([(one["tool"], one["why"]) for one in tree.hidden], [("perccli2", "missing")])

    def test_a_tool_that_does_not_help(self):
        """It says nonsense, it finds no controller, it finds no disk, it speaks of another controller, or it is the one for older ones."""
        for text in (
                "Segmentation fault\n", Perc().answers(), json.dumps({"Controllers": [{"Command Status": {"Controller": 0, "Status": "Failure"}}]}),
                Perc().answers(Perc(pci="00:01:00:00").all())):
            tree = self.server()
            tree.answer("perccli2 /call show J", text)
            tree.answer("perccli2 /call/eall/sall show all J", Perc().answers({}))
            self.assertEqual(self.cards(tree), [("PERC H965i Front", "sda sdb", "perccli2", "silent")], text)
            self.assertIn("Its tool perccli2 is there, but does not tell about them.", tree.notes[-1])
        tree = self.server()
        self.answer(tree, pci="00:c1:00:00")
        self.assertEqual(self.cards(tree), [("PERC H965i Front", "sda sdb", "perccli2", "silent")])
        tree = self.server()
        Perc().installed(tree)
        self.assertEqual(self.cards(tree), [("PERC H965i Front", "sda sdb", "perccli2", "missing")])
        # One that does not know the address of its controller speaks for all that it could be.
        tree = self.server()
        self.answer(tree, pci="N/A")
        self.assertEqual(self.cards(tree), [])
        # That of Dell runs well, but it does not know the card of another maker. The one for this card is missing.
        def other(driver, address, model, **about):
            tree = Tree(self)
            tree.disk("sda", tree.card(0, driver, "0000:3b:00.0"), address, model, "", "", vendor="LSI")
            for command in ("show all", "/eall/sall show all", "/eall/sall show rebuild"):
                tree.answer("perccli64 /call{} J nolog".format(command if command[0] == "/" else " " + command), Perc().answers())
            return tree

        tree = other("megaraid_sas", "0:2:0:0", "MR9361-8i")
        self.assertEqual(self.cards(tree), [("MR9361-8i", "sda", "storcli", "missing")])
        # A tool that knows the place of this very card speaks for it, whatever its driver is.
        tree, perc = other("mpt3sas", "0:1:0:0", "Logical Volume"), Perc()
        self.assertEqual(self.cards(tree), [("LSI RAID", "sda", "", "no tool")])
        for slot in range(2):
            perc.drive(slot)
        perc.installed(tree, "storcli64")
        tree.memory = {}
        self.assertEqual(self.cards(tree), [])

    def test_a_tool_that_breaks_later(self):
        """Its last word counts for a while. After that nobody knows how the disks are."""
        tree = self.server()
        self.answer(tree)
        self.assertEqual(self.cards(tree), [])
        for command in ("perccli2 /call show J", "perccli2 /call/eall/sall show all J"):
            tree.answer(command, "perccli2: error while loading shared libraries: libudev.so.1\n")
        for later, why, state in ((6 * MINUTE, [], "ok"), (20 * MINUTE, ["silent"], "unknown"), (9 * DAY, ["silent"], "unknown")):
            tree.look(NOW + later)
            self.assertEqual([one["why"] for one in tree.hidden], why, later)
            self.assertEqual({bay.state()[0] for bay in tree.boxes[0].bays.values()}, {state})
        self.answer(tree)
        tree.look(NOW + 10 * DAY)
        self.assertEqual((tree.hidden, tree.notes), ([], []))

    def test_a_volume_that_is_gone(self):
        """Its disks broke, and the driver has taken it away. Nobody can see them any better now, until somebody uses the card in another way."""
        def lost():
            tree = Tree(self)
            tree.server("Dell Inc.", "PowerEdge R760")
            host = tree.card(0, "megaraid_sas", "0000:3b:00.0")
            tree.disk("sda", host, "0:3:111:0", "PERC H755 Front", "", "", vendor="DELL")
            tree.disk("sdb", host, "0:0:5:0", "ST16000NM002G", "ZL2T0005", "")
            tree.look()
            tree.pull("sda")
            tree.look(NOW + MINUTE)
            self.assertEqual([(one["name"], one["volumes"], one["tool"], one["why"]) for one in tree.hidden], [("PERC H755 Front", [], "perccli", "missing")])
            return tree, host

        tree, host = lost()
        self.assertTrue(tree.notes[-1].startswith("Linux does not show any volume of PERC H755 Front any more, and this program cannot see the disks behind it. "))
        self.assertIn(
            'd_aquila_disks_hidden_by{card="0000:3b:00.0",called="PERC H755 Front",volumes="",tool="perccli",why="missing"} 1\n',
            readable(states.metrics(tree.boxes, NOW, tree.short, tree.hidden, {})))
        for days, count in ((1, 1), (29, 1), (31, 0), (32, 0)):  # Whoever does not make a new one for a month does not need the card.
            tree.look(NOW + days * DAY)
            self.assertEqual(len(tree.hidden), count, days)
        # The battery of its clock is empty, so the first look after a start is years too early.
        tree, host = lost()
        for when in (NOW - 900 * DAY, NOW + HOUR):
            tree.look(when)
            self.assertEqual(len(tree.hidden), 1, when)
        # There is a new volume, the disks are handed on as they are, the tool is there by now, or somebody has taken out the card.
        tree, host = lost()
        tree.disk("sda", host, "0:3:110:0", "PERC H755 Front", "", "", vendor="DELL")
        tree.look(NOW + HOUR)
        self.assertEqual([(one["volumes"], one["seen"]) for one in tree.hidden], [(["sda"], NOW + HOUR)])
        tree, host = lost()
        tree.disk("sda", host, "0:0:6:0", "ST16000NM002G", "ZL2T0006", "")
        tree.look(NOW + HOUR)
        self.assertEqual(tree.hidden, [])
        tree, host = lost()
        perc = Perc()
        perc.drive(0, State="UBad")
        perc.installed(tree)
        tree.look(NOW + HOUR)
        self.assertEqual(tree.hidden, [])
        tree, host = lost()
        tree.remove("/sys/bus/pci/devices/0000:3b:00.0")
        tree.look(NOW + HOUR)
        self.assertEqual(tree.hidden, [])
        # Somebody has put in one more card. That shifts the address of this one, and a network card has the old one now.
        tree = Tree(self)
        tree.disk("sda", tree.card(0, "megaraid_sas", "0000:3b:00.0"), "0:3:111:0", "PERC H755 Front", "", "", vendor="DELL")
        tree.files("/sys/bus/pci/devices/0000:3b:00.0", vendor="0x1000", device="0x10e2")
        tree.look()
        tree.pull("sda")
        tree.remove("/sys/bus/pci/devices/0000:3b:00.0")
        tree.files("/sys/bus/pci/devices/0000:3b:00.0", vendor="0x15b3", device="0x1017")
        tree.disk("sda", tree.card(1, "megaraid_sas", "0000:5e:00.0"), "1:3:111:0", "PERC H755 Front", "", "", vendor="DELL")
        tree.look(NOW + HOUR)
        self.assertEqual([(one["card"], one["volumes"]) for one in tree.hidden], [("0000:5e:00.0", ["sda"])])
        # The memory of the version before this one knows nothing of it.
        tree, host = lost()
        del tree.memory["hidden"]
        tree.look(NOW + HOUR)
        self.assertEqual(tree.hidden, [])

    def test_every_kind_of_card(self):
        """Its name, and the tool that knows its disks. Where there is none that this program could ask, only the board management helps."""
        for driver, address, vendor, model, more, wanted in (
                ("megaraid_sas", "0:2:0:0", "DELL", "PERC H755 Front", {}, ("PERC H755 Front", "perccli", "missing")),
                ("megaraid_sas", "0:3:111:0", "AVAGO", "MR9361-8i", {}, ("MR9361-8i", "storcli", "missing")),
                ("mpi3mr", "0:0:1:0", "BROADCOM", "MR9660-16i", {}, ("MR9660-16i", "storcli2", "missing")),
                ("smartpqi", "0:1:0:0", "HPE", "LOGICAL VOLUME", {"model": "P408i-a SR Gen10"}, ("P408i-a SR Gen10", "ssacli", "missing")),
                ("hpsa", "0:1:0:0", "HP", "LOGICAL VOLUME", {"itself": "P440ar"}, ("P440ar", "ssacli", "missing")),
                ("hpsa", "0:1:0:0", "HP", "LOGICAL VOLUME", {}, ("HP RAID", "ssacli", "missing")),
                ("smartpqi", "0:1:0:0", "Adaptec", "data", {"model": "SmartRAID 3154-8i", "raid_level": "RAID-1(1+0)"}, ("SmartRAID 3154-8i", "", "no tool")),
                ("aacraid", "0:0:0:0", "ASR8805", "data", {"model": "ASR8805"}, ("ASR8805", "", "no tool")),
                ("mpt3sas", "0:1:0:0", "LSI", "Logical Volume", {"board_name": "SAS9300-8i"}, ("SAS9300-8i", "", "no tool")),
                ("mptsas", "0:1:0:0", "Dell", "VIRTUAL DISK", {}, ("Dell RAID", "", "no tool")),
                ("arcmsr", "0:0:0:0", "Areca", "ARC-1883-VOL#000", {}, ("ARC-1883", "", "no tool")),
                ("3w-9xxx", "0:0:0:0", "AMCC", "9650SE-4LP DISK", {}, ("9650SE-4LP", "", "no tool")),
                ("3w-sas", "0:0:0:0", "LSI", "9750-4i    DISK", {}, ("9750-4i", "", "no tool"))):
            tree = Tree(self)
            host = tree.card(0, driver, "0000:3b:00.0")
            place = tree.disk("sda", host, address, model, "", "", vendor=vendor)
            if "raid_level" in more:
                tree.file(place + "/raid_level", more["raid_level"])
            for name in ("model", "board_name"):
                if name in more:
                    tree.file("{}/scsi_host/host0/{}".format(host, name), more[name])
            tree.scsi(host, "0:0:7:0", "MAKER", "BACKPLANE", kind="13")
            if "itself" in more:
                tree.link("/sys/class/scsi_device/0:3:0:0/device", tree.scsi(host, "0:3:0:0", vendor, more["itself"], kind="12"))
            self.assertEqual(self.cards(tree), [(wanted[0], "sda") + wanted[1:]], driver)
            self.assertEqual(tree.boxes, [], "a volume is no disk")

    def test_the_newest_kind_of_card_under_any_name(self):
        """Its driver has volumes and disks side by side. It tells the address of a disk with a cable, and the size of the pages of one that is
        NVMe. A volume has neither. An older driver does not know these two, so there only the name helps."""
        for address, border, name, hidden in (
                ("", 0, "AOC-S4116L-H16iR", True), ("0x5000c500a1b2c3d5", 0, "ST16000NM002G", False), ("", 4095, "Made Up U.2 7.68T", False),
                (None, None, "MR9660-16i", True), (None, None, "ST16000NM002G", False), ("", None, "ST16000NM002G", False), (None, 0, "ST16000NM002G", False),
                ("", None, "MR9660-16i", True)):
            tree = Tree(self)
            place = tree.disk("sda", tree.card(0, "mpi3mr", "0000:3b:00.0"), "0:1:1:0", name, "ZL2T0001", "", vendor="SMC")
            if address is not None:
                tree.file(place + "/sas_address", address)
            if border is not None:
                tree.file("/sys/block/sda/queue/virt_boundary_mask", border)
            self.assertEqual(self.cards(tree), [(name, "sda", "storcli2", "missing")] if hidden else [], (address, border, name))
            self.assertEqual(sum(len(box.disks()) for box in tree.boxes), 0 if hidden else 1)

    def test_two_small_disks_to_start_from(self):
        """They sit on a card of their own. The tool of the big controller does not know them."""
        tree, perc = Tree(self), Perc()
        tree.server("Dell Inc.", "PowerEdge R750xs")
        host = "/sys/devices/pci0000:00/0000:65:00.0/ata9/host8"
        tree.file(host + "/scsi_host/host8/proc_name", "ahci")
        tree.link("/sys/class/scsi_host/host8", host + "/scsi_host/host8")
        tree.disk("sda", host, "8:0:0:0", "DELLBOSS VD", "", "", 937571968, "ATA", ("sda1",))
        tree.disk("sdb", tree.card(0, "megaraid_sas", "0000:3b:00.0"), "0:3:111:0", "PERC H755 Front", "", "", vendor="DELL")
        for slot in range(4):
            perc.drive(slot)
        perc.installed(tree)
        self.assertEqual(self.cards(tree), [("Dell BOSS", "sda", "", "no tool")])
        self.assertEqual(len(tree.boxes[0].disks()), 4)
        self.assertTrue(tree.notes[-1].startswith("Linux only shows sda of Dell BOSS, and this program cannot see the disks behind it. Unless D-aquila has "), tree.notes)
        tree = Tree(self)
        tree.nvme(0, "0000:01:00.0", "Dell BOSS-N1", "CN0ABC0001", 937571968)
        tree.nvme(1, "0000:41:00.0", "HPE NS204i-p Gen10+ Boot Controller", "PWXKV0001", 937571968)
        tree.nvme(2, "0000:81:00.0", "Made Up NVMe 3.84TB", "S7U0NX0W100001")
        self.assertEqual(self.cards(tree), [("Dell BOSS-N1", "nvme0", "", "no tool"), ("HPE NS204i-p Gen10+ Boot Controller", "nvme1", "", "no tool")])
        self.assertEqual([one["card"] for one in tree.hidden], ["0000:01:00.0", "0000:41:00.0"])
        # Under a name that nobody knows, the chip gives it away. Another device of the same maker is a disk.
        for vendor, device, name, hidden in (
                ("0x1b4b", "0x2241", "Something new", True), ("0x1b4b", "0x2501", "Something new", True), ("0x1b4b", "0x1092", "Something new", False),
                ("0x144d", "0x2241", "Something new", False), ("0x1b4b", "0x2241", "WD_BLACK AN1500", False)):
            tree = Tree(self)
            tree.nvme(0, "0000:01:00.0", name, "S6NVME0000")
            tree.files("/sys/devices/pci0000:00/0000:01:00.0", vendor=vendor, device=device)
            tree.link("/sys/class/nvme/nvme0/device", "/sys/devices/pci0000:00/0000:01:00.0")
            self.assertEqual(self.cards(tree), [("Something new", "nvme0", "", "no tool")] if hidden else [], (vendor, device))
            self.assertEqual(len(tree.boxes), 0 if hidden else 1)

    def test_volumes_of_the_same_chip(self):
        """Linux has room for 16 letters of a name, so "ThinkSystem M.2 VD" loses the last word. The firmware tells what it is. A card with
        this chip can also be a plain one, and then the same port has a real disk."""
        for model, revision, vendor, called in (
                ("ThinkSystem M.2", "00-0", "0x1b4b", "ThinkSystem M.2"), ("ThinkSystem M.2", "MV.R", "0x1b4b", "ThinkSystem M.2"),
                ("MARVELL Raid VD", "00-0", "0x1b4b", "MARVELL Raid"), ("CISCO VD", "", "", "CISCO"), ("Made Up SSD 480G", "DL6N", "0x1b4b", ""),
                ("Made Up SSD 480G", "00-0", "0x8086", ""), ("MEMO BOSS-256G", "0807", "0x1022", ""),
                ("H/W RAID1", "0958", "0x8086", "H/W RAID1")):
            tree = Tree(self)
            host = "/sys/devices/pci0000:00/0000:65:00.0/ata9/host8"
            tree.file(host + "/scsi_host/host8/proc_name", "ahci")
            tree.link("/sys/class/scsi_host/host8", host + "/scsi_host/host8")
            tree.file(tree.disk("sda", host, "8:0:0:0", model, "S5SATA0001", "", 937571968, "ATA", ("sda1",)) + "/rev", revision)
            tree.file("/sys/bus/pci/devices/0000:65:00.0/vendor", vendor)
            self.assertEqual(self.cards(tree), [(called, "sda", "", "no tool")] if called else [], (model, revision, vendor))
            self.assertEqual(len(tree.boxes), 0 if called else 1)

    def test_after_an_update(self):
        """The version before this one took some volumes for disks, and remembers them. They are still there, so nobody may hear that they are gone.
        A real disk that is gone since then is another matter."""
        def tree_with(driver, address, vendor, model, revision="", nvme=""):
            tree = Tree(self)
            tree.server("Lenovo", "ThinkSystem SR650")
            host = tree.card(0, driver, "0000:65:00.0")
            if nvme:
                tree.nvme(0, "0000:65:00.0", nvme, "S6BOOT0000", parts=("nvme0n1p1", "nvme0n1p2"))
                tree.files("/sys/devices/pci0000:00/0000:65:00.0", vendor="0x1b4b", device="0x2241")
                tree.link("/sys/class/nvme/nvme0/device", "/sys/devices/pci0000:00/0000:65:00.0")
            else:
                tree.file(tree.disk("sda", host, address, model, "0a1b2c3d", "", 937571968, vendor, ("sda1", "sda2")) + "/rev", revision)
                tree.file("/sys/bus/pci/devices/0000:65:00.0/vendor", "0x1b4b")
            for number in (1, 2):
                tree.nvme(number, "0000:0{}:00.0".format(number), "Made Up NVMe 3.84TB", "S7U0NX0W10000{}".format(number))
            first = "/dev/nvme0n1p" if nvme else "/dev/sda"
            tree.file("/proc/mounts", "{0}2 / xfs rw 0 0\n{0}1 /boot xfs rw 0 0".format(first))
            return tree

        for about in (
                ("ahci", "0:0:0:0", "ATA", "ThinkSystem M.2", "00-0"), ("aacraid", "0:0:0:0", "ASR8805", "LogicalDrv 0"), ("arcmsr", "0:0:0:0", "Areca", "ARC-1883-VOL#000"),
                ("ahci", "", "", "", "", "Marvell_NVMe_Controller")):
            tree = tree_with(*about)
            with mock.patch.object(states, "is_a_volume", lambda *about: False), mock.patch.object(states, "two_in_one", lambda *about: False):
                tree.look(NOW)
                tree.look(NOW + MINUTE)
            self.assertEqual([len(box.disks()) for box in tree.boxes], [3], about)
            self.assertIn("/", " ".join(tree.memory["owners"]))
            for later in (2, 3, 60 * 24 * 9):
                tree.look(NOW + later * MINUTE)
                self.assertEqual([(bay.disk.model, bay.state()[0]) for box in tree.boxes for bay in box.bays.values()], [("Made Up NVMe 3.84TB", "ok")] * 2, about)
                self.assertEqual((len(tree.hidden), len(tree.notes), tree.short), (1, 1, {}), (about, tree.notes))
            # The update comes in the same minute as a disk breaks.
            tree = tree_with(*about)
            with mock.patch.object(states, "is_a_volume", lambda *about: False), mock.patch.object(states, "two_in_one", lambda *about: False):
                tree.look(NOW)
            tree.pull("nvme2n1")
            tree.look(NOW + MINUTE)
            self.assertEqual(sorted(bay.state()[0] for box in tree.boxes for bay in box.bays.values()), ["ok", "warn"], about)
            self.assertEqual(len(tree.hidden), 1)

    def test_where_nothing_is_hidden(self):
        """Disks that such a card hands on as they are, a virtual machine, and volumes of something that is not in this server."""
        for driver, address, vendor, model, more in (
                ("megaraid_sas", "0:0:5:0", "SEAGATE", "ST16000NM002G", {}), ("aacraid", "0:1:5:0", "SEAGATE", "ST16000NM002G", {}),
                ("smartpqi", "0:0:5:0", "SEAGATE", "ST16000NM002G", {"raid_level": "N/A"}), ("mpi3mr", "0:0:5:0", "SEAGATE", "ST16000NM002G", {}),
                ("mpt3sas", "0:0:5:0", "SEAGATE", "ST16000NM002G", {}), ("megaraid_sas", "0:2:0:0", "QEMU", "QEMU HARDDISK", {}),
                ("arcmsr", "0:0:5:0", "SEAGATE", "ST16000NM002G", {}),
                ("vmw_pvscsi", "0:0:0:0", "VMware", "Virtual disk", {}), ("mpt3sas", "0:0:0:0", "DellEMC", "ME5", {"dh_state": "alua"}),
                ("mpt3sas", "0:0:0:0", "HPE", "MSA 2060 SAS", {}), ("lpfc", "0:0:0:0", "NETAPP", "LUN C-Mode", {}),
                ("mptsas", "0:0:0:0", "VMware", "Virtual disk", {}), ("hpsa", "0:2:1:0", "HP", "MSA 2040 SAS", {"raid_level": "RAID UNKNOWN"}),
                ("smartpqi", "0:3:1:0", "HPE", "MSA 2060 SAS", {"raid_level": "RAID UNKNOWN"}),
                # The same driver is that of plain cards, and there it tells the address of whatever is at the cable.
                ("mpi3mr", "0:0:0:0", "DellEMC", "ME5", {"dh_state": "alua"}), ("mpi3mr", "0:0:0:0", "NETAPP", "INF-01-00", {}),
                ("mpi3mr", "0:0:0:0", "MAKER", "RAID ARRAY", {"sas_address": "0x500c0ff012345678"}),
                ("mpt3sas", "0:0:0:0", "Areca", "ARC-8066-VOL#000", {}), ("megaraid_sas", "0:0:9:0", "Areca", "ARC-8066-VOL#000", {}),
                # The host of a virtual machine hands on a volume with the name that its own card gave it.
                ("virtio_scsi", "0:0:0:0", "Areca", "ARC-1883-VOL#000", {}), ("storvsc_host", "0:0:0:0", "AMCC", "9650SE-4LP DISK", {}), ("vmw_pvscsi", "0:0:0:0", "HPT", "DISK_0_0", {})):
            tree = Tree(self)
            place = tree.disk("sda", tree.card(0, driver, "0000:3b:00.0"), address, model, "ZL2T0001", "", vendor=vendor)
            tree.files(place, **more)
            self.assertEqual((self.cards(tree), tree.notes), ([], []), (driver, model))
        # A box with a RAID controller of its own, at a cable for USB or for Fibre Channel.
        for host, driver in (("/sys/devices/pci0000:00/0000:00:14.0/usb2/2-1/2-1:1.0/host0", "uas"), ("/sys/devices/pci0000:00/0000:3b:00.0/host0", "qla2xxx")):
            tree = Tree(self)
            tree.file(host + "/scsi_host/host0/proc_name", driver)
            tree.link("/sys/class/scsi_host/host0", host + "/scsi_host/host0")
            tree.disk("sda", host, "0:0:0:0", "ARC-8066-VOL#000", "ZL2T0001", "", vendor="Areca")
            if driver != "uas":
                tree.file("/sys/class/fc_host/host0/port_name", "0x21000024ff123456")
            self.assertEqual((self.cards(tree), tree.boxes), ([], []), driver)
        tree = Tree(self)
        tree.nvme(0, "0000:01:00.0", "Dell BOSS-N1", "X")
        tree.file("/sys/class/nvme/nvme0/transport", "tcp")
        self.assertEqual(self.cards(tree), [])

    def test_disks_that_look_like_something_else(self):
        """The driver of Adaptec calls every disk removable, and HPE sells SSDs whose names begin like those of RAID controllers."""
        for driver, address, vendor, model, removable, more in (
                ("aacraid", "0:1:5:0", "SEAGATE", "ST16000NM001G", 1, {}), ("ahci", "0:0:0:0", "ATA", "MR000480GWFLV", 0, {}),
                ("smartpqi", "0:0:5:0", "ATA", "MR000480GWFLV", 0, {"raid_level": "N/A"}), ("mpt3sas", "0:0:5:0", "ATA", "MR000960GWFLU", 0, {})):
            tree = Tree(self)
            tree.files(tree.disk("sda", tree.card(0, driver, "0000:3b:00.0"), address, model, "ZL2T0001", "", vendor=vendor), **more)
            tree.file("/sys/block/sda/removable", removable)
            self.assertEqual(self.cards(tree), [], (driver, model))
            self.assertEqual([bay.state()[0] for box in tree.boxes for bay in box.bays.values()], ["ok"], (driver, model))


class PlainServers(Compared):
    """Servers without a shelf and without a RAID controller: only their own disks, wherever they are connected."""

    def sata(self, tree, number, name, serial="", parts=()):
        """A disk at a port of the board. Linux counts the ports of all cards together, and those of each card."""
        port = "/sys/devices/pci0000:00/0000:00:17.0/ata{}".format(number + 9)
        place = "{}/host{}".format(port, number)
        tree.file("{}/scsi_host/host{}/proc_name".format(place, number), "ahci")
        tree.link("/sys/class/scsi_host/host{}".format(number), "{}/scsi_host/host{}".format(place, number))
        tree.file("{}/ata_port/ata{}/port_no".format(port, number + 9), number + 1)
        serial, wwn = serial or "S5SATA{:04}".format(number), "5002538f0000{:04x}".format(number)
        return tree.disk(name, place, "{}:0:0:0".format(number), "Made Up SSD 1.9T", serial, wwn, 3750748848, "ATA", parts)

    def test_a_port_for_hot_plug(self):
        """Linux calls every disk at such a port removable. It is in a bay all the same, and nobody may miss it when it breaks."""
        for removable in (0, 1):
            tree = Tree(self)
            for number, name in enumerate(("sda", "sdb")):
                self.sata(tree, number, name, parts=(name + "1",))
                tree.file("/sys/block/{}/removable".format(name), removable)
            tree.array("md0", "raid1", {"sda1": ("in_sync", 0), "sdb1": ("faulty", "none")}, 1)
            self.assertEqual([bay.state()[0] for bay in tree.run().values()], ["ok", "failed"], removable)

    def test_a_pool_that_misses_a_disk_nobody_has_seen(self):
        """The disk was gone before the first look. No bay can tell of it, so the pool itself has to."""
        tree = Tree(self)
        for number in range(3):
            self.sata(tree, number, letters(number), parts=(letters(number) + "1", letters(number) + "2"))
        tree.array("md0", "raid1", {"sda1": ("in_sync", 0)}, 1)
        pool = Pool("tank", {"raidz2-0": ["/dev/sda2", "/dev/sdb2", "/dev/sdc2", "/dev/sdd2"]}, cache=["/dev/sde1"], spares=["/dev/sdf1"])
        for gone in ("/dev/sdd2", "/dev/sde1", "/dev/sdf1"):  # What is lost with a cache or a spare is no data.
            pool.leaves[gone].update(state="CANT_OPEN", aux="OPEN_FAILED")
        for version in ("2.1.15-1", "2.3.0-1"):
            zpool(tree, pool, version=version)
            tree.look()
            self.assertEqual(tree.short, {"md md0": {"name": "md0 / raid1", "missing": 1}, "zfs tank": {"name": "tank", "missing": 1}}, version)
        text = states.metrics([], NOW, tree.short, [], {})
        self.assertIn('\nd_aquila_disk_pool{pool="md md0",called="md0 / raid1",missing="1",state="short"} 1\n', text)
        self.assertNotIn("slot=", text, "an older D-aquila passes over it")
        # A new disk is being filled: its bay says so. Then both are whole again.
        tree.array("md0", "raid1", {"sda1": ("in_sync", 0), "sdb1": ("spare", 1)}, 1)
        pool.leaves["/dev/sdd2"].update(state="ONLINE", aux="")
        zpool(tree, pool, version=version)
        for _ in range(2):
            tree.look()
            self.assertEqual(tree.short, {})
            tree.array("md0", "raid1", {"sda1": ("in_sync", 0), "sdb1": ("in_sync", 1)})

    def test_a_pool_whose_bays_tell_what_it_misses(self):
        tree = Tree(self)
        for number in range(3):
            self.sata(tree, number, letters(number), parts=(letters(number) + "1",))
        pool = Pool("tank", {"raidz2-0": ["/dev/sda1", "/dev/sdb1", "/dev/sdc1"]})
        zpool(tree, pool)
        tree.look(NOW - HOUR)
        tree.pull("sdb")
        pool.leaves["/dev/sdb1"].update(state="CANT_OPEN", aux="OPEN_FAILED")
        zpool(tree, pool)
        tree.look()
        self.assertEqual(tree.short, {}, "one alarm is enough")
        # The server forgets everything when it is switched off, as one does that starts over the network.
        tree.memory = {}
        tree.look(NOW + MINUTE)
        self.assertEqual(tree.short, {"zfs tank": {"name": "tank", "missing": 1}})
        # zpool hangs. After a while nobody knows any more, and that is not the same as fine. Also right after another restart.
        limit = mock.patch.object(states, "ZPOOL", 0.5)
        limit.start()
        self.addCleanup(limit.stop)
        tree.hang("zpool status -P")
        for later, wanted in ((2, {"zfs tank": {"name": "tank", "missing": 1}}), (9, {"zfs tank": {}})):
            tree.look(NOW + later * MINUTE)
            self.assertEqual(tree.short, wanted, later)
        tree.memory = {}
        tree.look(NOW + 10 * MINUTE)
        self.assertEqual(tree.short, {"zfs": {}})
        self.assertIn('d_aquila_disk_pool{pool="zfs",called="",missing="",state="unknown"} 1\n', states.metrics([], NOW, tree.short, [], {}))

    def said(self, tree, now=NOW):
        """What the pools say of their check: pool -> name of the number -> it, and how much was found."""
        tree.look(now)
        found = {}
        for name, labels, value in re.findall(r"d_aquila_disk_pool_(\w+)\{(.*)\} (\S+)", tree.checks):
            labels = dict(re.findall(r'(\w+)="([^"]*)"', labels))
            found.setdefault(labels["pool"], {})[name] = (labels["how"], labels["much"], float(value)) if name == "mended" else float(value)
        return found

    def test_what_the_check_of_a_zfs_pool_found(self):
        for version in ("2.1.15-1", "2.3.0-1"):
            tree, pool, nothing = Tree(self), Pool("tank", {"mirror-0": ["/dev/sda1", "/dev/sdb1"]}), ("", "0", 0)
            zpool(tree, pool, version=version)
            well = {"watched": NOW, "checked": pool.scrubbed, "damaged": 0, "mended": nothing}
            self.assertEqual(self.said(tree), {"zfs tank": well}, version)
            self.assertIn('d_aquila_disk_pool_watched{pool="zfs tank",called="tank"} ', tree.checks)
            pool.mended, pool.damaged, pool.scrubbed = 128 * 1024, 3, NOW + DAY
            zpool(tree, pool, version=version)
            found = {**well, "checked": NOW + DAY, "damaged": 3, "mended": ("repaired", "131072", NOW + DAY)}
            self.assertEqual(self.said(tree, NOW + 2 * DAY), {"zfs tank": found}, version)
            # Of the last work of ZFS only one line is left. What the check found is remembered.
            pool.filled = 10
            zpool(tree, pool, version=version)
            self.assertEqual(self.said(tree, NOW + 3 * DAY), {"zfs tank": found}, version)
            pool.filled, pool.mended, pool.damaged, pool.scrubbed = None, 0, 0, NOW + 4 * DAY
            zpool(tree, pool, version=version)
            self.assertEqual(self.said(tree, NOW + 5 * DAY), {"zfs tank": {**well, "checked": NOW + 4 * DAY}}, version)
            # It goes to another server, and comes back without a word about its check.
            zpool(tree, version=version)
            self.assertEqual(self.said(tree, NOW + 6 * DAY), {}, version)
            pool.new = True
            zpool(tree, pool, version=version)
            self.assertEqual(self.said(tree, NOW + 7 * DAY), {"zfs tank": {**well, "checked": NOW + 4 * DAY}}, version)

    def test_other_words_about_a_check(self):
        """From many versions of ZFS. A check that is at work counts as one, and one that somebody stopped does not."""
        when = time.mktime((2026, 12, 6, 0, 24, 1, 0, 0, -1))
        for words, wanted in (
                ("scrub repaired 0 in 0h0m with 0 errors on Sun Dec  6 00:24:01 2026", (False, when, 0)),
                ("scrub repaired 1.50M in 1 days 02:03:04 with 0 errors on Sun Dec  6 00:24:01 2026", (False, when, 1.5 * 1024 ** 2)),
                ("scrub repaired 512B in 00:00:09 with 2 errors on Sun Dec  6 00:24:01 2026", (False, when, 512)),
                ("scrub in progress since Sun Dec  6 00:24:01 2026\n\t1T scanned, 128K repaired, 9% done", (True, None, 0)),
                ("scrub paused since Sun Dec  6 00:24:01 2026\n\tscrub started on Sat Dec  5 00:24:01 2026", (False, None, 0)),
                ("scrub canceled on Sun Dec  6 00:24:01 2026", (False, None, 0)), ("none requested", (False, None, 0)),
                ("resilvered 9.55G in 00:01:20 with 0 errors on Sun Dec  6 00:24:01 2026", (False, None, 0)),
                ("scrub repaired 0B in 00:00:09 with 0 errors on So Dez  6 00:24:01 2026", (False, None, 0))):
            text = "  pool: tank\n state: ONLINE\n  scan: {}\nconfig:\n\n\tNAME  STATE\n\nerrors: List of errors unavailable: permission denied\n".format(words)
            one = states.of_text(text)["checks"]["zfs tank"]
            self.assertEqual((one["running"], one["ended"], one["mended"]), wanted, words)
            self.assertNotIn("damaged", one, "nobody may look")

    def test_what_the_check_of_linux_raid_found(self):
        tree, checks = self.with_md(), {}
        tree.array("md2", "raid0", {"sdh1": ("in_sync", 0)})
        os.unlink(str(tree.root / "sys/block/md2/md/sync_action"))

        def said(now, **changes):
            for name, value in changes.items():
                for array in ("md0", "md1"):
                    tree.file("/sys/block/{}/md/{}".format(array, name), str(value))
            return self.said(tree, now)

        nothing = ("", "0", 0)
        new = {"watched": NOW, "mended": nothing}
        self.assertEqual(said(NOW, last_sync_action="none", mismatch_cnt=0), {"md md0": new, "md md1": new})
        # After a crash Linux makes both sides the same again. That is no check, whatever it finds.
        self.assertEqual(said(NOW + MINUTE, last_sync_action="resync", mismatch_cnt=8), {"md md0": new, "md md1": new})
        at = NOW + DAY
        self.assertEqual(said(at, sync_action="check", last_sync_action="check", mismatch_cnt=16)["md md1"], {**new, "checked": at})
        checked = {"watched": NOW, "checked": at}
        found = {"md md0": {**checked, "mended": nothing}, "md md1": {**checked, "mended": ("differs", "16", at + MINUTE)}}
        self.assertEqual(said(at + MINUTE, sync_action="idle"), found, "a mirror may differ and is well")
        self.assertEqual(said(at + DAY), found)
        # The server starts again and has forgotten it all.
        self.assertEqual(said(at + 2 * DAY, last_sync_action="none", mismatch_cnt=0), found)
        # A short check that nobody saw at work. Linux counts anew each time that one starts or goes on, so a clean one takes nothing back: it may have been the other half.
        short = {"watched": NOW, "checked": at + 3 * DAY, "mended": found["md md1"]["mended"]}
        self.assertEqual(said(at + 3 * DAY, last_sync_action="check")["md md1"], short)
        self.assertEqual(said(at + 4 * DAY)["md md1"], short)
        self.assertEqual(said(at + 20 * DAY)["md md1"], {**short, "mended": nothing}, "nobody speaks of it any more by then")

    def test_a_check_of_linux_raid_that_comes_in_pieces(self):
        """Ubuntu checks a large array six hours each night. The first night finds something, and the second one nothing."""
        tree = self.with_md()
        md1 = lambda now, **values: (tree.files("/sys/block/md1/md", **values), self.said(tree, now)["md md1"]["mended"])[1]  # noqa: E731
        md1(NOW, sync_action="idle", last_sync_action="none", mismatch_cnt=0)
        first = NOW + DAY
        self.assertEqual(md1(first, sync_action="check", last_sync_action="check", mismatch_cnt=128), ("", "0", 0), "it is not over")
        self.assertEqual(md1(first + MINUTE, sync_action="idle"), ("differs", "128", first + MINUTE))
        for later, values in ((DAY, {"sync_action": "check", "mismatch_cnt": 0}), (DAY + MINUTE, {"sync_action": "idle"}), (6 * DAY, {})):
            self.assertEqual(md1(first + later, **values), ("differs", "128", first + MINUTE), later)
        again = first + 7 * DAY
        md1(again, sync_action="check")
        self.assertEqual(md1(again + MINUTE, sync_action="idle", mismatch_cnt=8), ("differs", "8", again + MINUTE))

    def test_a_check_that_is_over_between_two_looks(self):
        """Linux only keeps that the last thing it did was a check. Of an array that takes long somebody would have seen the next one, and of a small one nobody can tell."""
        tree = self.with_md()
        brief = lambda now, **values: (tree.files("/sys/block/md1/md", **values), self.said(tree, now), "brief=\"1\"" in "".join(row for row in tree.checks.splitlines() if "md md1" in row))[2]  # noqa: E731
        self.assertFalse(brief(NOW, sync_action="idle", last_sync_action="none", mismatch_cnt=0), "there was none")
        self.assertTrue(brief(NOW + DAY, last_sync_action="check"))
        self.assertTrue(brief(NOW + 8 * DAY, sync_action="check"), "seen once by chance")
        self.assertTrue(brief(NOW + 8 * DAY + MINUTE, sync_action="idle"))
        for minute in range(2):
            brief(NOW + 15 * DAY + minute * MINUTE, sync_action="check")
        self.assertFalse(brief(NOW + 90 * DAY, sync_action="idle"))
        self.assertFalse(brief(NOW + 91 * DAY, last_sync_action="none"), "the server started again")

    def test_a_check_while_zpool_is_silent(self):
        """What it said long ago is not how it is. When the last check was stays true."""
        self.addCleanup(setattr, states, "ZPOOL", states.ZPOOL)
        states.ZPOOL = 0.5
        tree, pool = Tree(self), Pool("tank", {"mirror-0": ["/dev/sda1", "/dev/sdb1"]})
        pool.damaged = 3
        zpool(tree, pool)
        self.said(tree)
        tree.hang("zpool status -P")
        self.assertEqual(self.said(tree, NOW + 2 * MINUTE)["zfs tank"]["damaged"], 3)
        self.assertEqual(self.said(tree, NOW + 9 * MINUTE), {"zfs tank": {"watched": NOW, "checked": pool.scrubbed}})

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
        tree.file("/sys/block/md1/md/sync_completed", "none")
        self.assertSame(tree.look(NOW + MINUTE), self.expected(NOW + MINUTE, b3=broken, b7=dict(state="rebuild")), "and nobody knows how far it is")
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

    def test_disks_that_change_their_plugs(self):
        """The numbers belong to the plugs, like those of bays, and not to the disks."""
        memory = {}
        for now, serials in ((NOW - HOUR, ("S5SATA0000", "S5SATA0001")), (NOW, ("S5SATA0001", "S5SATA0000"))):
            tree = Tree(self)
            tree.memory = memory
            for number, serial in enumerate(serials):
                self.sata(tree, number, letters(number), serial)
            self.assertSame(tree.look(now), document([
                line("inside", slot, "0000:00:17.0 port {}".format(slot + 1), letters(slot), "Made Up SSD 1.9T", serial, 1920383410176)
                for slot, serial in enumerate(serials)], [("inside", "", "", 2, 1, 0)], now))
            memory = tree.memory

    def test_two_arrays_on_the_same_disks(self):
        """The second disk is being filled for one of them. The other one is done, or it still has to wait, and maybe it misses the first disk."""
        for busy, other in (("md0", "md1"), ("md1", "md0")):
            for first, second, done in (("in_sync", "in_sync", "none"), ("in_sync", "spare", "delayed"), ("spare", "in_sync", "delayed")):
                tree = Tree(self)
                for number in range(2):
                    self.sata(tree, number, letters(number), parts=(letters(number) + "1", letters(number) + "2"))
                for name, one, two, percent in ((busy, "in_sync", "spare", "480051200 / 3750500352"), (other, first, second, done)):
                    part = str(int(name[-1]) + 1)
                    tree.array(name, "raid1", {"sda" + part: (one, 0), "sdb" + part: (two, 1)}, int("spare" in (one, two)), sync_completed=percent)
                self.assertSame(tree.look(), document([
                    line("inside", slot, "0000:00:17.0 port {}".format(slot + 1), letters(slot), "Made Up SSD 1.9T", "S5SATA{:04}".format(slot), 1920383410176,
                         "md0 / raid1, md1 / raid1", "rebuild" if slot or first == "spare" else "ok") for slot in range(2)],
                    [("inside", "", "", 2, 1, 0)], percents=[("inside", 1, 12.8)]), "{} {} {}".format(busy, first, second))

    def test_a_disk_of_two_arrays_dies(self):
        """Both miss it. Then a spare takes over in the first one, and somebody makes a third one of what is left. The dead disk is still in its bay."""
        def look(now, **arrays):
            """`arrays`: name -> the letters of its disks."""
            for name, there in arrays.items():
                part = "1234"[int(name[-1])]
                tree.array(name, "raid1", {"sd{}{}".format(letter, part): ("in_sync", slot) for slot, letter in enumerate(there)}, int(len(there) < 2))
            return tree.look(now)

        def expected(now, *groups, state="ok", why=""):
            bays = [line("inside", slot, "0000:00:17.0 port {}".format(slot + 1), letters(slot), "Made Up SSD 1.9T", "S5SATA{:04}".format(slot), 1920383410176, group,
                         *((state, why) if slot == 1 else ())) for slot, group in enumerate(groups) if group is not None]
            return document(bays, [("inside", "", "", len(bays), 1, 0)], now)

        tree, both = Tree(self), "md0 / raid1, md1 / raid1"
        for number in range(3):
            self.sata(tree, number, letters(number), parts=[letters(number) + part for part in "1234"])
        self.assertSame(look(NOW - HOUR, md0="ab", md1="ab"), expected(NOW - HOUR, both, both, ""))
        tree.pull("sdb")
        for name, part in (("md0", "1"), ("md1", "2")):
            tree.remove("/sys/devices/virtual/block/{}/md/dev-sdb{}".format(name, part))
        gone = dict(state="failed", why="gone since 2026-12-24 00:00")
        self.assertSame(look(NOW, md0="a", md1="a"), expected(NOW, both, both, "", **gone))
        self.assertSame(look(NOW + HOUR, md0="ac", md1="a"), expected(NOW + HOUR, both, both, "md0 / raid1", **gone))
        every = "md0 / raid1, md1 / raid1, md2 / raid1"
        for now in (NOW + 2 * HOUR, NOW + 6 * DAY):
            self.assertSame(look(now, md0="ac", md1="ac", md2="ac"), expected(now, every, both, every, **gone))
        self.assertSame(tree.look(NOW + 8 * DAY), expected(NOW + 8 * DAY, every, None, every), "after a week that is how it is")

    def test_md_and_a_disk_that_is_gone(self):
        """Later it does not say any more which one it misses. The disk was part of it the last time, so it is this one."""
        tree = self.with_md()
        tree.look(NOW - HOUR)
        tree.pull("sdb")
        tree.files("/sys/block/md0/md/dev-sdb1", state="faulty", slot="none")
        tree.files("/sys/block/md0/md", degraded="1")
        gone = dict(state="failed", why="gone since 2026-12-24 00:00")
        before = tree.memory
        self.assertSame(tree.look(), self.expected(b1=gone))
        tree.remove("/sys/devices/virtual/block/md0/md/dev-sdb1")
        after, tree.memory = tree.memory, before
        self.assertSame(tree.look(), self.expected(b1=gone), "also when that happened between two looks")
        tree.memory = after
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

    def test_an_array_that_cannot_live_without_the_disk(self):
        """RAID 0 has a word of its own for that."""
        tree = Tree(self)
        for number in range(3):
            self.sata(tree, number, letters(number), parts=(letters(number) + "1",))
        tree.array("md0", "raid0", {"sd{}1".format(name): ("in_sync", slot) for slot, name in enumerate("abc")})
        tree.remove("/sys/devices/virtual/block/md0/md/degraded")

        def expected(now, why=""):
            return document([line(
                "inside", slot, "0000:00:17.0 port {}".format(slot + 1), letters(slot), "Made Up SSD 1.9T", "S5SATA{:04}".format(slot), 1920383410176, "md0 / raid0",
                "failed" if why and slot == 1 else "ok", why if slot == 1 else "") for slot in range(3)], [("inside", "", "", 3, 1, 0)], now)

        self.assertSame(tree.look(NOW - HOUR), expected(NOW - HOUR))
        tree.pull("sdb")
        tree.remove("/sys/devices/virtual/block/md0/md/dev-sdb1")
        tree.file("/sys/block/md0/md/array_state", "broken")
        self.assertSame(tree.look(), expected(NOW, "gone since 2026-12-24 00:00"))

    def test_an_array_that_does_not_start_again(self):
        """It lost one disk more than it can live without. After the restart it only says that it does not run. Later somebody starts it by
        hand, and it gets another name. One that the board made has a container around it, which never runs, and which may change its name too."""
        def look(now, memory, name, level, members, **about):
            """`members`: letter of a disk that Linux has -> how the array calls it. Without a word, it is not a part of the array."""
            tree = Tree(self)
            for number, letter in enumerate("abcde"):
                if letter in members:
                    self.sata(tree, number, "sd" + letter, parts=("sd{}1".format(letter),))
            if name in around:
                about["metadata_version"] = "external:{}{}/0".format("-" if "array_state" in about else "/", around[name])
                spares = {"sd{}1".format(letter): ("spare", "none") for letter in members}
                tree.array(around[name], "", spares, metadata_version="external:imsm", array_state="inactive")
            tree.array(name, level, {"sd{}1".format(letter): (word, "abcde".index(letter)) for letter, word in members.items() if word}, **about)
            tree.memory = memory
            return tree.look(now), tree.memory

        def expected(now, **changes):
            """`changes`: how the disks are that are not fine, by their letters, and `group` for the others."""
            return document([line(
                "inside", slot, "0000:00:17.0 port {}".format(slot + 1), "sd" + letter, "Made Up SSD 1.9T", "S5SATA{:04}".format(slot), 1920383410176,
                **changes.get(letter, {"group": changes["group"]})) for slot, letter in enumerate("abcde")], [("inside", "", "", 5, 1, 0)], now)

        fine = "in_sync"
        for name, around in (("md0", {}), ("md126", {"md126": "md127", "md127": "md126"})):  # Linux made the first one, and the board the second one.
            group = name + " / raid6"
            text, memory = look(NOW - 2 * HOUR, {}, name, "raid6", dict.fromkeys("abcde", fine))
            self.assertSame(text, expected(NOW - 2 * HOUR, group=group))
            text, memory = look(NOW - HOUR, memory, name, "raid6", dict(a=fine, c="faulty", d=fine, e=fine), degraded=2)
            one = dict(group=group, state="failed", why="gone since 2026-12-23 23:00")
            self.assertSame(text, expected(NOW - HOUR, group=group, b=one, c=dict(group=group, state="failed", why="faulty")))
            other = dict(one, why="gone since 2026-12-24 00:00")
            for now in (NOW, NOW + MINUTE, NOW + 30 * DAY):
                text, memory = look(now, memory, name, "", dict(a="spare", c="", e="spare"), array_state="inactive")
                thrown = dict(group="", state="failed", why="was thrown out of {}: faulty".format(name))
                self.assertSame(text, expected(now, group="", b=one, c=thrown, d=other), name + " does not run")
            for later in (31, 60):
                now, group = NOW + later * DAY, "md127 / raid6"
                text, memory = look(now, memory, "md127", "raid6", dict.fromkeys("ace", fine), degraded=2)
                self.assertSame(text, expected(now, group=group, b=dict(one, group=group), d=dict(other, group=group)), name + " has another name")

    def test_a_file_system_that_is_not_mounted_again(self):
        """Its disk died, and then came a restart. Nobody misses the disk any more, so it is only red for a week."""
        tree = Tree(self)
        for number in range(2):
            self.sata(tree, number, letters(number), parts=(letters(number) + "1",))

        def expected(now, group="/srv", state="ok", why=""):
            disks = [(letters(slot), "Made Up SSD 1.9T", "S5SATA{:04}".format(slot), 1920383410176) for slot in range(2)]
            bays = [line("inside", 0, "0000:00:17.0 port 1", *disks[0], "/")] + [line("inside", 1, "0000:00:17.0 port 2", *disks[1], group, state, why)] * bool(group)
            return document(bays, [("inside", "", "", len(bays), 1, 0)], now)

        system, data = "/dev/sda1 / ext4 rw 0 0\n", "/dev/sdb1 /srv xfs rw 0 0"
        tree.file("/proc/mounts", system + data)
        self.assertSame(tree.look(NOW - HOUR), expected(NOW - HOUR))
        tree.pull("sdb")
        for later, mounted in ((0, data), (HOUR, ""), (6 * DAY, "")):
            tree.file("/proc/mounts", system + mounted)
            self.assertSame(tree.look(NOW + later), expected(NOW + later, "/srv", "failed", "gone since 2026-12-24 00:00"))
        self.assertSame(tree.look(NOW + 8 * DAY), expected(NOW + 8 * DAY, ""))

    def test_a_file_system_on_an_array_with_a_single_disk(self):
        """For a while it rests on this disk alone. That does not make the disk its owner for all times: later it can be changed like any other."""
        def look(now, memory, disks, members):
            tree = Tree(self)
            for letter in disks:
                self.sata(tree, "abc".index(letter), "sd" + letter, parts=("sd{}1".format(letter),))
            tree.array("md0", "raid1", {"sd{}1".format(letter): ("in_sync", slot) for slot, letter in enumerate(members)}, 2 - len(members))
            for letter in members:
                tree.link("/sys/devices/virtual/block/md0/slaves/sd{}1".format(letter), tree.real("/sys/class/block/sd{}1".format(letter)))
            tree.file("/proc/mounts", "/dev/md0 /data xfs rw 0 0")
            tree.memory = memory
            return tree.look(now), tree.memory

        def expected(now, a="md0 / raid1", b="md0 / raid1", c="md0 / raid1", **about):
            """Where a disk belongs, "" when it belongs nowhere, and None when there is none. `about`: what else is written about the first one."""
            bays = [line(
                "inside", slot, "0000:00:17.0 port {}".format(slot + 1), letters(slot), "Made Up SSD 1.9T", "S5SATA{:04}".format(slot), 1920383410176, group,
                **about if slot == 0 else {}) for slot, group in enumerate((a, b, c)) if group is not None]
            return document(bays, [("inside", "", "", len(bays), 1, 0)], now)

        text, memory = look(NOW - 9 * DAY, {}, "a", "a")
        self.assertSame(text, expected(NOW - 9 * DAY, "md0 / raid1, /data", None, None))
        text, memory = look(NOW - 8 * DAY, memory, "ab", "ab")
        self.assertSame(text, expected(NOW - 8 * DAY, c=None))
        text, memory = look(NOW - HOUR, memory, "abc", "bc")
        self.assertSame(text, expected(NOW - HOUR, ""))
        text, memory = look(NOW, memory, "bc", "bc")
        self.assertSame(text, expected(NOW, "", state="warn", why="taken out"))
        text, memory = look(NOW + 2 * DAY, memory, "bc", "bc")
        nothing = line("inside", 0, "0000:00:17.0 port 1", state="empty")
        self.assertSame(text, expected(NOW + 2 * DAY, "").replace(line(
            "inside", 0, "0000:00:17.0 port 1", "sda", "Made Up SSD 1.9T", "S5SATA0000", 1920383410176), nothing))
        self.assertSame(look(NOW + 9 * DAY, memory, "bc", "bc")[0], expected(NOW + 9 * DAY, None))

    def test_other_words_of_md(self):
        tree = self.with_md()
        tree.file("/sys/block/md0/md/dev-sdb1/state", "")
        for name, words in (
                ("sdc1", "in_sync,write_error"), ("sdd1", "in_sync,want_replacement"), ("sde1", "in_sync,write_mostly"), ("sdf1", "journal"),
                ("sdg1", "in_sync,blocked,write_error"), ("sdh1", "odd")):
            tree.file("/sys/block/md1/md/dev-{}/state".format(name), words)
        self.assertSame(tree.look(), self.expected(
            b1=dict(state="unknown", why="md says nothing"), b2=dict(state="warn", why="write errors"), b3=dict(state="warn", why="wants to be replaced"),
            b6=dict(state="warn", why="write errors, blocked"), b7=dict(state="unknown", why="md says odd")))

    def test_arrays_that_do_not_run(self):
        """The disks of a RAID made by the board stand twice in /sys: as members of the array, and as spares of the container around it.
        And an array that could not begin knows nothing about its disks."""
        for level in ("container", ""):
            tree = self.with_md()
            for name in ("md0", "md1"):
                for shown in ("/sys/block/", "/sys/class/block/", "/dev/", "/sys/devices/virtual/block/"):
                    tree.remove(shown + name)
            tree.array("md127", level, {"sda": ("spare", "none"), "sdb": ("spare", "none")}, metadata_version="external:imsm", array_state="inactive")
            tree.array("md126", "raid1", {"sda": ("in_sync", 0), "sdb": ("in_sync", 1)}, metadata_version="external:/md127/0", array_state="active")
            tree.array("md5", "raid5", {"sdc1": ("spare", 0), "sdd1": ("spare", 1)}, array_state="inactive")
            tree.file("/proc/mounts", "/dev/md126p2 / xfs rw 0 0")
            plain, both = dict(group="", state="ok"), dict(group="md126 / raid1")
            self.assertSame(tree.look(), self.expected(b0=both, b1=both, **{"b{}".format(slot): plain for slot in range(2, 8)}), "level " + level)

    def test_zfs_on_names_that_change(self):
        """The pool was made with /dev/sdX, which is a bad habit. After a restart these names belong to other disks."""
        for version, dead in (("2.1.15-1", True), ("2.1.15-1", False), ("2.3.0-1", True), ("2.3.0-1", False)):
            tree, pool = Tree(self), Pool("tank", {"raidz2-0": ["/dev/sd{}1".format(name) for name in "bcdef"]})
            tree.server("Supermicro", "SYS-620P-TRT")
            for number in range(8):
                self.sata(tree, number, letters(number), parts=(letters(number) + "1",))
            zpool(tree, pool, version=version)
            groups = {"b{}".format(slot): dict(group="tank / raidz2-0" if 1 <= slot <= 5 else "", state="ok") for slot in range(8)}
            self.assertSame(tree.look(NOW - HOUR), self.expected(NOW - HOUR, **groups))
            # sdc and sdd die, and the next restart moves the ones behind them up. ZFS finds its disks by what is written on them.
            for number in range(2, 8):
                tree.pull(letters(number))
            for number in range(4, 8):
                self.sata(tree, number, letters(number - 2), parts=(letters(number - 2) + "1",))
            for old, new in (("/dev/sde1", "/dev/sdc1"), ("/dev/sdf1", "/dev/sdd1")):
                pool.leaves[old]["path"] = new
            for lost in ("/dev/sdc1", "/dev/sdd1"):
                pool.leaves[lost].update(state="CANT_OPEN", was=True)
            zpool(tree, pool, version=version)
            changes = {"b{}".format(slot): dict(groups["b{}".format(slot)], device=letters(slot - 2)) for slot in range(4, 8)}
            gone = dict(groups["b2"], state="failed", why="gone since 2026-12-24 00:00", device="")
            changes.update(b0=groups["b0"], b1=groups["b1"], b2=gone, b3=gone)
            if not dead:  # Only for ZFS. Linux still finds one of them, but later than the other ones.
                self.sata(tree, 2, "sdg", parts=("sdg1",))
                changes["b2"] = dict(gone, why="unavailable", device="sdg")
            for later in (0, HOUR):
                self.assertSame(tree.look(NOW + later), self.expected(NOW + later, **changes), version)

    def test_a_name_that_belongs_to_a_healthy_disk(self):
        """Two disks changed their names in a restart, and one of them went away before the next look. Its last name belongs to the other
        one, as far as the script knows. Nobody must pull out that one."""
        for also in (False, True):
            tree, pool = Tree(self), Pool("tank", {"mirror-0": ["/dev/sda1", "/dev/sdb1"]})
            for number in range(2):
                self.sata(tree, number, letters(number), parts=(letters(number) + "1",))
            zpool(tree, pool)

            def expected(now, *disks):
                return document([
                    line("inside", slot, "0000:00:17.0 port {}".format(slot + 1), device, "Made Up SSD 1.9T", "S5SATA{:04}".format(slot), 1920383410176, *about)
                    for slot, (device, *about) in enumerate(disks)], [("inside", "", "", len(disks), 1, 0)], now)

            self.assertSame(tree.look(NOW - HOUR), expected(NOW - HOUR, ("sda", "tank / mirror-0"), ("sdb", "tank / mirror-0")))
            tree.pull("sda", "sdb")
            self.sata(tree, 0, "sdb", parts=("sdb1",))
            one, other = pool.leaves.values()
            one["path"] = "/dev/sdb1"
            other.update(path="/dev/sda1", state="CANT_OPEN", was=True)
            zpool(tree, pool)
            disks = [("sdb", "tank / mirror-0"), ("", "tank / mirror-0", "warn", "taken out")]
            if also:  # A new disk got the name. It is not the lost one either, but who knows.
                self.sata(tree, 2, "sda", parts=("sda1",))
                disks.append(("sda", "", "unknown", "tank misses the disk that had this name: unavailable"))
            self.assertSame(tree.look(), expected(NOW, *disks))
            self.assertEqual(tree.notes, [] if also else ["A pool misses a disk, and nobody knows in which bay it was: /dev/sda1"])

    def test_a_lost_disk_whose_name_leads_to_somebody_else(self):
        """Then the text of zpool says FAULTED, as it does about a disk that it threw out. But this one is fine and has work of its own."""
        for version in ("2.1.15-1", "2.3.0-1"):
            tree, pool = Tree(self), Pool("tank", {"mirror-0": ["/dev/sda1", "/dev/sdb1"]}, cache=["/dev/sdc1"])
            for number in range(3):
                self.sata(tree, number, letters(number), parts=(letters(number) + "1",))
            tree.file("/proc/mounts", "/dev/sdb1 /backup ext4 rw 0 0\n/dev/sdc1 /scratch xfs rw 0 0")
            pool.leaves["/dev/sdb1"].update(state="CANT_OPEN", aux="CORRUPT_DATA", was=True)
            pool.leaves["/dev/sdc1"].update(state="CANT_OPEN", aux="CORRUPT_DATA")
            zpool(tree, pool, version=version)
            self.assertRegex(pool.text(), r"\d{19} +FAULTED +0 +0 +0  was /dev/sdb1\n(.*\n)+\t  /dev/sdc1 +FAULTED +0 +0 +0  corrupted data\n")
            doubt = "tank misses the disk that had this name: "
            for now in (NOW, NOW + 30 * DAY):
                self.assertSame(tree.look(now), document([
                    line("inside", slot, "0000:00:17.0 port {}".format(slot + 1), letters(slot), "Made Up SSD 1.9T", "S5SATA{:04}".format(slot), 1920383410176, *about)
                    for slot, about in enumerate((
                        ("tank / mirror-0",), ("/backup", "unknown", doubt + "unavailable"), ("/scratch", "unknown", doubt + "corrupted data")))],
                    [("inside", "", "", 3, 1, 0)], now), version)

    def test_two_pools_on_the_same_disks(self):
        """Each has a partition of its own, and both miss the disk that is gone. One of them may not even have noticed."""
        for noticed in (True, False):
            tree, pools = Tree(self), [Pool(name, {"mirror-0": ["/dev/sda" + part, "/dev/sdb" + part]}) for name, part in (("fast", "1"), ("tank", "2"))]
            for number in range(2):
                self.sata(tree, number, letters(number), parts=(letters(number) + "1", letters(number) + "2"))
            zpool(tree, *pools)

            def expected(now, *trouble):
                return document([
                    line("inside", slot, "0000:00:17.0 port {}".format(slot + 1), letters(slot), "Made Up SSD 1.9T", "S5SATA{:04}".format(slot), 1920383410176,
                         "fast / mirror-0, tank / mirror-0", *trouble * slot) for slot in range(2)], [("inside", "", "", 2, 1, 0)], now)

            self.assertSame(tree.look(NOW - HOUR), expected(NOW - HOUR))
            tree.pull("sdb")
            for pool, path in list(zip(pools, ("/dev/sdb1", "/dev/sdb2")))[not noticed:]:
                pool.leaves[path].update(state="CANT_OPEN", aux="OPEN_FAILED")
            zpool(tree, *pools)
            self.assertSame(tree.look(), expected(NOW, "failed", "gone since 2026-12-24 00:00"))
            self.assertEqual(tree.notes, [])

    def test_file_systems_without_any_raid(self):
        """Nobody has a verdict of his own here. A file system that lost its disk is one."""
        tree = Tree(self)
        for number, name in enumerate(("sda", "sdb", "sdc")):
            self.sata(tree, number, name, parts=(name + "1", name + "2"))
        # The last one rests on two disks, so it says nothing about one of them.
        tree.mapped("dm-0", "vg-both", "LVM-Zx3", ["sda1", "sdc1"], 1000, ["/dev/mapper/vg-both"])
        tree.file("/proc/mounts", "\n".join(where + " xfs rw 0 0" for where in (
            "/dev/sda2 /boot", "/dev/sda1 /", "/dev/sdb1 /export/data", "/dev/sdb1 /srv", "/dev/sdc1 /old\\040data", "/dev/mapper/vg-both /both")))

        def bay(slot, group, state="ok", why="", device=None):
            about = (device or letters(slot), "Made Up SSD 1.9T", "S5SATA{:04}".format(slot), 1920383410176)
            return line("inside", slot, "0000:00:17.0 port {}".format(slot + 1), *about, group, state, why)

        self.assertSame(tree.look(NOW - HOUR), document([bay(0, "/, /boot"), bay(1, "/srv"), bay(2, "/old data")], [("inside", "", "", 3, 1, 0)], NOW - HOUR))
        tree.pull("sdb")
        tree.pull("sdc")
        tree.file("/proc/mounts", "/dev/sda1 / ext4 rw 0 0\n/dev/sdb1 /srv xfs rw 0 0")  # /old data was given up, /srv still needs its disk.
        gone, taken = bay(1, "/srv", "failed", "gone since 2026-12-24 00:00"), bay(2, "/old data", "warn", "taken out")
        self.assertSame(tree.look(), document([bay(0, "/"), gone, taken], [("inside", "", "", 3, 1, 0)]))
        now = NOW + DAY
        nothing = line("inside", 2, "0000:00:17.0 port 3", state="empty")
        self.assertSame(tree.look(now), document([bay(0, "/"), gone, nothing], [("inside", "", "", 3, 1, 0)], now))
        # It comes back under another name. The file system does not see that.
        self.sata(tree, 1, "sdd", serial="S5SATA0001", parts=("sdd1",))
        now += HOUR
        lost = bay(1, "/srv", "warn", "/srv lost it for a moment and has to be mounted again", "sdd")
        self.assertSame(tree.look(now), document([bay(0, "/"), lost, nothing], [("inside", "", "", 3, 1, 0)], now))

    def test_a_new_folder_for_every_job(self):
        """The batch system mounts the disk somewhere else each time, sometimes with a pause in between. What the script remembers must not grow
        with every job."""
        tree = Tree(self)
        self.sata(tree, 0, "sda", parts=("sda1",))
        for job in range(6):
            folder, now = "/scratch/job_{}".format(job), NOW + job * HOUR
            for later, group in ((0, folder), (MINUTE, "")) if job % 2 else ((0, folder),):
                tree.file("/proc/mounts", "/dev/sda1 {} xfs rw 0 0".format(group) if group else "")
                disk = line("inside", 0, "0000:00:17.0 port 1", "sda", "Made Up SSD 1.9T", "S5SATA0000", 1920383410176, group)
                self.assertSame(tree.look(now + later), document([disk], [("inside", "", "", 1, 1, 0)], now + later))
                self.assertEqual(tree.memory["owners"], {"mount {} /dev/sda1".format(folder): "S5SATA0000"})
                self.assertEqual(tree.memory["bays"]["inside"]["0"]["pools"], ["mount " + folder])

    def test_what_everybody_may_mount(self):
        """With FUSE no one has to be root, and what stands in place of the device is chosen freely. It must not say anything about a disk. The
        disk of somebody's Windows comes over FUSE as well, but only root can mount it, and it really is a disk."""
        tree = Tree(self)
        for number in range(3):
            self.sata(tree, number, letters(number), parts=(letters(number) + "1",))
        tree.file("/proc/mounts", "\n".join((
            "/dev/sda1 / ext4 rw 0 0", "/dev/sdb1 /scratch xfs rw 0 0", "/dev/sdc1 /windows fuseblk rw,user_id=0 0 0",
            "/dev/x/sdb /home/u/PULL_THIS_DISK fuse.sshfs rw,nosuid,nodev,user_id=1000 0 0", "/dev/sdb1 /u fuse rw,nosuid,nodev,user_id=1000 0 0",
            "/dev/fuse /run/user/1000/doc fuse.portal rw,nosuid,nodev,user_id=1000 0 0")))
        self.assertSame(tree.look(), document([
            line("inside", slot, "0000:00:17.0 port {}".format(slot + 1), letters(slot), "Made Up SSD 1.9T", "S5SATA{:04}".format(slot), 1920383410176, folder)
            for slot, folder in enumerate(("/", "/scratch", "/windows"))], [("inside", "", "", 3, 1, 0)]))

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

    def test_a_pool_that_calls_its_disks_by_their_numbers(self):
        """Such a path never leads to another disk. So this one is broken, also when nobody has seen it in better days."""
        tree, pool = Tree(self), Pool("tank", {"mirror-0": ["/dev/disk/by-id/nvme-eui.002538810000000{}-part1".format(number) for number in range(2)]})
        for number, path in enumerate(pool.leaves):
            tree.nvme(number, "0000:4{}:00.0".format(number + 1), "Made Up NVMe 3.84TB", "S6NVME{:04}".format(number), parts=("nvme{}n1p1".format(number),))
            tree.link(path, "/dev/nvme{}n1p1".format(number))
        pool.leaves[path].update(state="CANT_OPEN", aux="CORRUPT_DATA")
        zpool(tree, pool)
        self.assertSame(tree.look(), document([
            line("inside", number, "0000:4{}:00.0".format(number + 1), "nvme{}n1".format(number), "Made Up NVMe 3.84TB", "S6NVME{:04}".format(number), 3840755982336,
                 "tank / mirror-0", *(("failed", "corrupted data") if number else ())) for number in range(2)], [("inside", "", "", 2, 1, 0)]))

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

    def test_an_nvme_disk_without_any_space(self):
        """That is how some of them die: the controller still answers, and there is nothing behind it. Or it does not even know how much."""
        tree = Tree(self)
        for number in (0, 1):
            tree.nvme(number, "0000:4{}:00.0".format(number + 1), "Made Up NVMe 3.84TB", "S6NVME{:04}".format(number))
        for place in ("/sys/class/nvme/nvme0/nvme0n1", "/sys/block/nvme0n1", "/sys/class/block/nvme0n1", "/sys/class/nvme/nvme1/nvme1n1/size"):
            tree.remove(place)

        def expected(now, *why):
            return document([
                line("inside", number, "0000:4{}:00.0".format(number + 1), name, "Made Up NVMe 3.84TB", "S6NVME{:04}".format(number), state="warn", why=why[number])
                for number, name in enumerate(("nvme0", "nvme1n1"))], [("inside", "", "", 2, 1, 0)], now)

        self.assertSame(tree.look(), expected(NOW, "Linux cannot read its size", "Linux cannot read its size"))
        tree.pull("nvme1n1")
        self.assertSame(tree.look(NOW + HOUR), expected(NOW + HOUR, "Linux cannot read its size", "taken out"))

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
        # Nobody knows these names, but how each of them is connected tells enough.
        for number, (name, driver, address) in enumerate((
                ("sdt", "mpt3sas", "30:0:0:0"), ("sdu", "ahci", "31:0:0:0"), ("sdv", "mpt3sas", "32:0:0:0"), ("sdw", "iscsi_tcp", "33:0:0:0"),
                ("sdx", "megaraid_sas", "34:2:0:0"))):
            card = tree.card(30 + number, driver, "0000:{:02x}:00.0".format(112 + number))
            tree.disk(name, card, address, "Something new", "NEW{:05}".format(number), "", 1000, "MAKER")
        tree.file("/sys/block/sdt/device/dh_state", "alua")
        tree.file("/sys/block/sdu/removable", 1)
        tree.file("/sys/block/sdv/device/raid_level", "raid1")
        tree.link("/sys/class/iscsi_host/host33", "/sys/devices/pci0000:00/0000:73:00.0/host33")
        tree.nvme(1, "0000:7a:00.0", "Something new", "NEW00009")
        tree.file("/sys/class/nvme/nvme1/transport", "tcp")
        # And one that somebody pulls out while the script looks at it.
        tree.disk("sds", tree.card(39, "ahci", "0000:7b:00.0"), "39:0:0:0", "ST16000NM002G", "ZL2T0009", "")
        tree.remove(tree.real("/sys/block/sds/device"))
        # These are disks, whatever the last two cards do with their channels.
        disks = [("sdy", "mpt3sas", "0:0:0"), ("sdz", "megaraid_sas", "1:0:0"), ("sdaa", "aacraid", "3:0:0")]
        for number, (name, driver, address) in enumerate(disks):
            host = tree.card(40 + number, driver, "0000:8{}:00.0".format(number))
            tree.disk(name, host, "{}:{}".format(40 + number, address), "ST16000NM002G", "ZL2T{:04}".format(number), "5000c500a1b2{:04x}".format(number * 4))
        self.assertSame(tree.look(), document([
            line("inside", number, "0000:8{}:00.0 {}".format(number, address), name, "ST16000NM002G", "ZL2T{:04}".format(number), 16000900661248)
            for number, (name, _, address) in enumerate(disks)], [("inside", "", "", 3, 1, 0)]))


class OddThings(Compared):
    """What cheap or old hardware does."""

    def test_backplanes_with_the_same_number(self):
        """Some makers give the same one to all. Their disks tell them apart, and each bay is written once."""
        tree = Tree(self)
        host, disks = tree.card(0, "mpt3sas", "0000:3b:00.0"), []
        names = ("0x5003047000000000", "0x5003048000000000", "0x5003048000000000@0:0:10:0")
        for plane, name in enumerate(names):
            shelf = tree.shelf(host, "0:0:{}:0".format(8 + plane), name[:18], "ACME", "BP12", {slot: "Slot{}".format(slot) for slot in range(2)})
            for slot in range(2):
                number = plane * 2 + slot
                tree.into(shelf, "Slot{}".format(slot), tree.disk(
                    letters(number), host + "/port-0:{0}/end_device-0:{0}".format(number), "0:0:{}:0".format(number), "ST16000NM002G", "ZL2T{:04}".format(number), ""))
                disks.append((letters(number), "ST16000NM002G", "ZL2T{:04}".format(number), 16000900661248))
        for now in (NOW, NOW + MINUTE):
            self.assertSame(tree.look(now), document(
                [line(names[place // 2], place % 2, "Slot{}".format(place % 2), *disk) for place, disk in enumerate(disks)],
                [(name, "ACME", "BP12", 2, 1, 1) for name in names], now))

    TWIN, SECOND = "0x5003048000000000", "0x5003048000000000@0:0:41:0"

    def twins(self, now, memory, order, gone=()):
        """`order`: shelves with the same number, as Linux finds them. The one with the number 0 has the disks 0 to 3, the next one 4 to 7, and so
        on, and None has no disk at all. A pool rests on the first eight disks."""
        wwn = "5000c500a1b2{:04x}".format
        paths = ["/dev/disk/by-id/wwn-0x{}-part1".format(wwn(disk)) for disk in range(8)]
        tree, pool = Tree(self), Pool("tank", {"raidz2-0": paths})
        host = tree.card(0, "mpt3sas", "0000:3b:00.0")
        for place, twin in enumerate(order):
            shelf = tree.shelf(host, "0:0:{}:0".format(40 + place), self.TWIN, "ACME", "JBOD", {slot: "Slot{}".format(slot) for slot in range(4)})
            for disk in range(twin * 4, twin * 4 + 4) if twin is not None else ():
                if disk not in gone:
                    name = letters(disk)
                    tree.into(shelf, "Slot{}".format(disk % 4), tree.disk(
                        name, "{0}/port-0:{1}/end_device-0:{1}".format(host, disk), "0:0:{}:0".format(disk), "ST16000NM002G", "ZL2T{:04}".format(disk),
                        wwn(disk), parts=(name + "1",)))
                    tree.link("/dev/disk/by-id/wwn-0x{}-part1".format(wwn(disk)), "/dev/" + name + "1")
        for disk, path in enumerate(paths):
            if disk in gone or disk // 4 not in order:
                pool.leaves[path].update(state="CANT_OPEN", aux="OPEN_FAILED")
        zpool(tree, pool)
        tree.memory = memory
        return tree.look(now), tree.memory, tree.notes

    def expected(self, now, *shelves, **changes):
        """What has to be written about them. `shelves`: the name of each one, and which one it is. `changes`: d3 for the disk 3."""
        lines = [line(
            name, slot, "Slot{}".format(slot), letters(disk), "ST16000NM002G", "ZL2T{:04}".format(disk), 16000900661248,
            "tank / raidz2-0" if disk < 8 else "", **changes.get("d{}".format(disk), {}))
            for name, number in shelves for slot, disk in enumerate(range(number * 4, number * 4 + 4))]
        return document(lines, [(name, "ACME", "JBOD", 4, 0, 1) for name, _ in shelves], now)

    def test_twins_that_linux_finds_in_another_order(self):
        """After a restart the second of two shelves with the same number may be the first one. Each of them keeps its name and its disks, also
        the one that is gone, and also when the other shelf is not there at all."""
        both = (self.TWIN, 0), (self.SECOND, 1)
        text, memory, notes = self.twins(NOW - HOUR, {}, (0, 1))
        self.assertSame(text, self.expected(NOW - HOUR, *both))
        gone = dict(state="failed", why="gone since 2026-12-24 00:00")
        for later, order in ((0, (0, 1)), (HOUR, (1, 0)), (2 * HOUR, (1, 0)), (3 * HOUR, (0, 1))):
            text, memory, notes = self.twins(NOW + later, memory, order, gone=(3,))
            self.assertSame(text, self.expected(NOW + later, *both, d3=gone), "Linux finds them in the order {}".format(order))
            self.assertEqual(notes, [])
        text, memory, notes = self.twins(NOW + 4 * HOUR, memory, (1,), gone=(3,))
        away = dict(state="unknown", why="the whole box is gone since 2026-12-24 04:00")
        self.assertSame(text, self.expected(NOW + 4 * HOUR, *both, d0=away, d1=away, d2=away, d3=gone))
        self.assertEqual(notes, [])

    def test_another_shelf_with_the_same_number(self):
        """It has other disks, so it does not get the name of the one that is gone. And an enclosure without any disk is no new shelf."""
        both, all_three = ((self.TWIN, 0), (self.SECOND, 1)), ((self.TWIN, 0), (self.TWIN + "@0:0:40:0", 2), (self.SECOND, 1))
        text, memory, _ = self.twins(NOW - DAY, {}, (0, 1))
        self.assertSame(text, self.expected(NOW - DAY, *both))
        away = {"d{}".format(disk): dict(state="unknown", why="the whole box is gone since 2026-12-23 23:00") for disk in range(4)}
        text, memory, _ = self.twins(NOW - HOUR, memory, (2, 1))
        self.assertSame(text, self.expected(NOW - HOUR, *all_three, **away))
        text, memory, _ = self.twins(NOW - MINUTE, memory, (1, 2, 0))
        self.assertSame(text, self.expected(NOW - MINUTE, *all_three))
        away = {"d{}".format(disk): dict(state="unknown", why="the whole box is gone since 2026-12-24 00:00") for disk in range(4, 12)}
        away.update({"d{}".format(disk): dict(state="unknown", why="gone since 2026-12-24 00:00, at the same time as 3 others") for disk in range(4)})
        text, memory, _ = self.twins(NOW, memory, (None,))
        self.assertSame(text, self.expected(NOW, *all_three, **away))

    def test_modules_that_somebody_exchanges(self):
        """Two shelves have two modules each, and every module has a number of its own. Then one of the first shelf and one of the second shelf
        change places. The disks tell which of them belong together, and two shelves never get the same name."""
        ones, others, memory = ("0x500093d0000000a0", "0x500093d0000000a1"), ("0x500093d0000000b0", "0x500093d0000000b1"), {}
        for first, second in ((ones, others), ((ones[0], others[0]), (ones[1], others[1]))):
            tree, lines = Tree(self), []
            host = tree.card(0, "mpt3sas", "0000:3b:00.0")
            for place, number in enumerate(first + second):  # Each of them has its own cable to the two disks of its shelf.
                shelf = tree.shelf(host, "0:0:{}:0".format(40 + place), number, "ACME", "JBOD", {0: "Slot 0", 1: "Slot 1"})
                for slot in range(2):
                    target, serial = place * 2 + slot, "ZL2T{:04}".format(place // 2 * 2 + slot)
                    tree.into(shelf, "Slot {}".format(slot), tree.disk(
                        letters(target), "{0}/port-0:{1}/end_device-0:{1}".format(host, target), "0:0:{}:0".format(target), "ST16000NM002G", serial, ""))
                    if place % 2:
                        names = letters(target - 2) + " " + letters(target)
                        lines.append(line((first, second)[place // 2][0], slot, "Slot {}".format(slot), names, "ST16000NM002G", serial, 16000900661248))
            tree.memory = memory
            self.assertSame(tree.look(), document(lines, [(name, "ACME", "JBOD", 2, 0, 1) for name in (first[0], second[0])]))
            memory = tree.memory

    def test_disks_without_a_bay_that_linux_counts_anew(self):
        """Nobody knows their bays, and Linux gives them numbers in the order in which it finds them. So after a restart, those behind a dead
        disk move up. The dead one is still red, and no healthy one is taken for it."""
        wwn = "5000c500a1b2{:04x}".format
        paths = ["/dev/disk/by-id/wwn-0x{}-part1".format(wwn(disk)) for disk in range(5)]

        def look(now, memory, *disks):
            """`disks`: as Linux finds them. The one with the number 9 is a new one."""
            tree, pool = Tree(self), Pool("tank", {"raidz2-0": paths})
            host = tree.card(0, "mpt3sas", "0000:3b:00.0")
            for target, disk in disks:
                name = letters(target)
                tree.disk(name, host, "0:0:{}:0".format(target), "ST16000NM002G", "ZL2T{:04}".format(disk), wwn(disk), parts=(name + "1",))
                tree.link("/dev/disk/by-id/wwn-0x{}-part1".format(wwn(disk)), "/dev/" + name + "1")
            for disk, path in enumerate(paths):
                if disk not in dict(map(reversed, disks)):
                    pool.leaves[path].update(state="CANT_OPEN", aux="OPEN_FAILED")
            zpool(tree, pool)
            tree.memory = memory
            return tree.look(now), tree.memory, tree.notes

        def bay(slot, target, disk, group="tank / raidz2-0", **about):
            """Without a `target`, its place and its name belong to another disk."""
            place, name = ("0000:3b:00.0 0:{}:0".format(target), letters(target)) if target is not None else ("", "")
            return line("inside", slot, place, name, "ST16000NM002G", "ZL2T{:04}".format(disk), 16000900661248, group, **about)

        def expected(now, *bays):
            return document(bays, [("inside", "", "", len(bays), 1, 0)], now)

        text, memory, _ = look(NOW - HOUR, {}, *((number, number) for number in range(5)))
        self.assertSame(text, expected(NOW - HOUR, *(bay(number, number, number) for number in range(5))))
        gone = dict(state="failed", why="gone since 2026-12-24 00:00")
        text, memory, notes = look(NOW, memory, (0, 0), (2, 2), (3, 3), (4, 4))
        self.assertSame(text, expected(NOW, bay(0, 0, 0), bay(1, 1, 1, **gone), bay(2, 2, 2), bay(3, 3, 3), bay(4, 4, 4)))
        for later in (HOUR, 30 * DAY):
            text, memory, notes = look(NOW + later, memory, (0, 0), (1, 2), (2, 3), (3, 4))
            self.assertSame(text, expected(NOW + later, bay(0, 0, 0), bay(1, None, 1, **gone), bay(2, 1, 2), bay(3, 2, 3), bay(4, 3, 4)))
            self.assertEqual(notes, [])
        # Somebody puts in a new one while the server is switched off. It is found where the dead one was, so it gets this number. Its pool
        # does not know it yet.
        now = NOW + 31 * DAY
        text, memory, notes = look(now, memory, (0, 0), (1, 9), (2, 2), (3, 3), (4, 4))
        self.assertSame(text, expected(now, bay(0, 0, 0), bay(1, 1, 9, ""), bay(2, 2, 2), bay(3, 3, 3), bay(4, 4, 4)))
        self.assertEqual(notes, ["A pool still misses a disk, but its bay has another one by now: " + paths[1]])
        # He takes it out again and puts in one that Linux finds first. That one does not get the number of a disk that is still there.
        now += DAY
        text, memory, notes = look(now, memory, (0, 8), (1, 0), (2, 2), (3, 3), (4, 4))
        self.assertSame(text, expected(
            now, bay(0, 1, 0), bay(1, None, 9, "", state="warn", why="taken out"), bay(2, 2, 2), bay(3, 3, 3), bay(4, 4, 4), bay(5, 0, 8, "")))

    def test_shelves_side_by_side(self):
        """One is empty, and two are nearly empty, with disks in different bays. That does not make them the two modules of one shelf."""
        tree, bays, boxes = Tree(self), [], []
        host = tree.card(0, "mpt3sas", "0000:3b:00.0")
        for number, (room, full) in enumerate(((4, ()), (4, (0,)), (6, (1, 5)))):
            name = "0x500093d01234560{}".format(number)
            shelf = tree.shelf(host, "0:0:{}:0".format(90 + number), name, "ACME", "JBOD", {slot: "Slot{}".format(slot) for slot in range(room)})
            for slot in range(room):
                disk = ("sd" + "abc"[number] + "abcdef"[slot], "ST16000NM002G", "ZL2T{:04}".format(number * 10 + slot), 16000900661248)
                if slot in full:
                    tree.into(shelf, "Slot{}".format(slot), tree.disk(disk[0], host, "0:0:{}:0".format(number * 10 + slot), disk[1], disk[2], ""))
                bays.append(line(name, slot, "Slot{}".format(slot), *disk) if slot in full else line(name, slot, "Slot{}".format(slot), state="empty"))
            boxes.append((name, "ACME", "JBOD", room, 0, 1))
        self.assertSame(tree.look(), document(bays, boxes))
        # Right after a restart there is no disk yet that tells them apart.
        tree.pull("sdba", "sdcb", "sdcf")
        tree.file("/proc/uptime", "20.1 30.5")
        late = 'state="unknown",why="the server has just started and has not found this disk yet"'
        self.assertSame(tree.look(NOW + HOUR), document(bays, boxes, NOW + HOUR).replace('state="ok",why=""', late))

    def test_disks_that_move_before_their_shelf_is_switched_off(self):
        """Two of five are in another shelf now. The other ones are still where they were."""
        tree, boxes = Tree(self), [("0x500093d01234560{}".format(number), "DELL", "MD1400", 5, 0, 1) for number in range(2)]
        host = tree.card(0, "mpt3sas", "0000:3b:00.0")
        old, new = (tree.shelf(host, "0:0:{}:0".format(20 + number), box[0], "DELL", "MD1400", {slot: "Slot {}".format(slot) for slot in range(5)})
                    for number, box in enumerate(boxes))
        disks = [(letters(slot), "ST16000NM002G", "ZL2T{:04}".format(slot), 16000900661248) for slot in range(5)]
        for slot, (name, model, serial, _) in enumerate(disks):
            tree.into(old, "Slot {}".format(slot), tree.disk(name, host, "0:0:{}:0".format(slot), model, serial, ""))
        there = [line(boxes[0][0], slot, "Slot {}".format(slot), *disk) for slot, disk in enumerate(disks)]
        others = [line(boxes[1][0], slot, "Slot {}".format(slot), state="empty") for slot in range(5)]
        self.assertSame(tree.look(NOW - HOUR), document(there + others, boxes, NOW - HOUR))
        tree.pull(*[disk[0] for disk in disks])
        tree.remove("/sys/class/enclosure/0:0:20:0")
        for slot in (1, 3):
            tree.into(new, "Slot {}".format(slot), tree.disk(disks[slot][0], host, "0:0:{}:0".format(40 + slot), disks[slot][1], disks[slot][2], ""))
            others[slot] = line(boxes[1][0], slot, "Slot {}".format(slot), *disks[slot])
        gone = [line(boxes[0][0], slot, "Slot {}".format(slot), *disks[slot], state="unknown", why="the whole box is gone since 2026-12-24 00:00") for slot in (0, 2, 4)]
        self.assertSame(tree.look(), document(gone + others, boxes))

    def test_an_enclosure_that_knows_nothing(self):
        """Some controllers only pretend to have one. Bays that nobody can say anything about would only make people wonder."""
        tree, names = Tree(self), {slot: "Slot{}".format(slot) for slot in range(8)}
        shelf = tree.shelf(tree.card(0, "mpt3sas", "0000:3b:00.0"), "0:0:8:0", "0x3001438000000000", "ACME", "VirtualSES", names)
        for name in names.values():
            tree.file("{}/{}/status".format(shelf, name), "unsupported")
        self.assertSame(tree.look(), document([], []))

    def test_an_enclosure_without_numbers(self):
        """Older Linux does not tell the number of a bay, and some makers give all of them the same one. Then their names may tell it."""
        names = ["ArrayDevice{:02}".format(slot) for slot in (1, 2, 3, 4)]
        for names, numbered, slots in (
                (names, False, (1, 2, 3, 4)), (names, True, (0, 1, 2, 3)), (("Left", "Middle", "Right"), False, (0, 1, 2)),
                (("Bay 1", "Bay 2", "Last"), False, (0, 1, 2))):
            tree = Tree(self)
            shelf = tree.shelf(tree.card(0, "mpt3sas", "0000:3b:00.0"), "0:0:8:0", "0x500093d012345678", "ACME", "JBOD 4", dict(enumerate(names)))
            for name in names:
                place = "{}/{}/slot".format(shelf, name)
                tree.file(place, 0) if numbered else tree.remove(place)
            empty = [line("0x500093d012345678", slot, name, state="empty") for slot, name in zip(slots, names)]
            self.assertSame(tree.look(), document(empty, [("0x500093d012345678", "ACME", "JBOD 4", len(names), 0, 1)]))

    def test_a_shelf_that_hides_the_numbers_of_its_empty_bays(self):
        """Linux shows the place of such a bay in the list then, from 0. This shelf counts from 1, so that is the number of the bay before. A
        bay must have the same number at every look, because people pull out what is red."""
        box, every, wwn = "0x500093d012345678", range(1, 13), "5000c500a1b2{:04x}".format

        def look(now, full, hidden, memory, feels=(), first=1, **trouble):
            """`full`: the bays with a disk that Linux knows. `hidden`: those without a number. `feels`: only the shelf knows of a disk there.
            `first`: how it calls its first bay. `trouble`: what the pool says about a disk, b5=dict(state="FAULTED")."""
            tree, members = Tree(self), sorted(set(full) | {int(name[1:]) for name in trouble})
            pool = Pool("tank", {"raidz2-0": ["/dev/disk/by-id/wwn-0x{}-part1".format(wwn(bay)) for bay in members]})
            host = tree.card(0, "mpt3sas", "0000:3b:00.0")
            shelf = tree.shelf(host, "0:0:30:0", box, "ACME", "JBOD 12", {bay - 1 + first: "Bay {:2}".format(bay) for bay in every})
            for bay in hidden:
                tree.file("{}/Bay {:2}/slot".format(shelf, bay), bay - 1)
            for bay in feels:
                tree.file("{}/Bay {:2}/status".format(shelf, bay), "OK")
            for bay, (path, leaf) in zip(members, pool.leaves.items()):
                name = letters(bay)
                if bay in full:
                    tree.into(shelf, "Bay {:2}".format(bay), tree.disk(
                        name, host, "0:0:{}:0".format(bay), "ST16000NM002G", "ZL2T{:04}".format(bay), wwn(bay), parts=(name + "1",)))
                    tree.link(path, "/dev/" + name + "1")
                leaf.update(trouble.get("b{}".format(bay), {}))
            zpool(tree, *[pool] * bool(members))
            tree.memory = memory
            return tree.look(now), tree.memory

        def disk(bay, **about):
            return dict(dict(device=letters(bay), model="ST16000NM002G", serial="ZL2T{:04}".format(bay), size=16000900661248, group="tank / raidz2-0"), **about)

        def expected(now, bays, first=1):
            """`bays`: what is written about those that are not empty."""
            return document(
                [line(box, bay - 1 + first, "Bay {}".format(bay), **bays.get(bay, dict(state="empty"))) for bay in every], [(box, "ACME", "JBOD 12", 12, 0, 1)], now)

        # The last two are empty. The first number that Linux shows for them is that of the bay before, so one number is there twice.
        bays = {bay: disk(bay) for bay in range(1, 11)}
        text, memory = look(NOW - HOUR, bays, (11, 12), {}, b4=dict(state="FAULTED", aux="ERR_EXCEEDED"))
        self.assertSame(text, expected(NOW - HOUR, {**bays, 4: disk(4, state="failed", why="too many errors")}))
        # One dies. Linux still knows the number of its bay, until the next restart.
        full = [bay for bay in bays if bay != 5]
        bays[5].update(state="failed", why="gone since 2026-12-24 00:00")
        for now, hidden in ((NOW, (11, 12)), (NOW + HOUR, (5, 11, 12))):
            text, memory = look(now, full, hidden, memory, b5=dict(state="CANT_OPEN", aux="OPEN_FAILED"))
            self.assertSame(text, expected(now, bays), "without a number: {}".format(hidden))
        # Then the shelf gets a new firmware, and that one counts from 0. The names of the bays are the same as before.
        now += HOUR
        self.assertSame(look(now, full, (), memory, first=0, b5=dict(state="CANT_OPEN", aux="OPEN_FAILED"))[0], expected(now, bays, first=0))
        # Here no number is there twice, but one is missing.
        bays = {bay: disk(bay) for bay in range(4, 13)}
        self.assertSame(look(NOW, bays, (1, 2, 3), {})[0], expected(NOW, bays))
        # The only disk is taken out. After a restart no bay tells its number any more, but the script remembers how this shelf counts.
        text, memory = look(NOW - HOUR, (2,), [bay for bay in every if bay != 2], {})
        self.assertSame(text, expected(NOW - HOUR, {2: disk(2)}))
        self.assertSame(look(NOW, (), every, memory)[0], expected(NOW, {2: disk(2, state="warn", why="taken out")}))
        # When nobody has ever seen a disk in it, one number is as good as another. One that only the shelf can see tells it as well.
        self.assertSame(look(NOW, (), every, {})[0], expected(NOW, {}, first=0))
        unseen = dict(state="unknown", why="this server does not see the disk")
        self.assertSame(look(NOW, (), [bay for bay in every if bay != 7], {}, feels=(7,))[0], expected(NOW, {7: unseen}))

    def test_an_enclosure_without_a_number_of_its_own(self):
        for wwid, name in (("naa.500093d012345678", "naa.500093d012345678"), ("", "0:0:8:0")):
            tree = Tree(self)
            tree.shelf(tree.card(0, "mpt3sas", "0000:3b:00.0"), "0:0:8:0", "0x0", "ACME", "JBOD 4", {0: "Slot0"})
            tree.file("/sys/class/enclosure/0:0:8:0/device/wwid", wwid)
            self.assertSame(tree.look(), document([line(name, 0, "Slot0", state="empty")], [(name, "ACME", "JBOD 4", 1, 0, 1)]))

    def test_disks_without_a_number(self):
        """Some say nothing, and some say only zeros. They are different disks all the same."""
        for numbers, keys in (
                ((("", ""), ("", "")), {"sda", "sdb"}), ((("00000000", ""), ("00000000", "")), {"sda", "sdb"}),
                ((("0000", "5000c500a1b20000"), ("0000", "5000c500a1b20004")), {"5000c500a1b20000", "5000c500a1b20004"})):
            tree = Tree(self)
            host = tree.card(0, "ahci", "0000:00:17.0")
            for number, (serial, wwn) in enumerate(numbers):
                tree.disk(letters(number), host, "0:0:{}:0".format(number), "Made Up SSD 1.9T", serial, wwn, 3750748848, "ATA")
            self.assertSame(tree.look(), document([
                line("inside", number, "0000:00:17.0 0:{}:0".format(number), letters(number), "Made Up SSD 1.9T", serial, 1920383410176)
                for number, (serial, _) in enumerate(numbers)], [("inside", "", "", 2, 1, 0)]))
            self.assertEqual({old["key"] for old in tree.memory["bays"]["inside"].values()}, keys)

    def test_a_board_without_pci(self):
        """Small servers have their ports in the processor itself, and older Linux does not tell the number that a port has there."""
        tree = Tree(self)
        place = "/sys/devices/platform/soc/3500000.sata/ata7/host6"
        tree.file(place + "/scsi_host/host6/proc_name", "ahci_platform")
        tree.disk("sda", place, "6:0:0:0", "Made Up SSD 1.9T", "S5SATA0000", "", 3750748848, "ATA")
        self.assertSame(tree.look(), document(
            [line("inside", 0, "port 7", "sda", "Made Up SSD 1.9T", "S5SATA0000", 1920383410176)], [("inside", "", "", 1, 1, 0)]))

    def test_a_card_that_looks_like_several(self):
        """Each half of it counts its disks from 0. They still get bays of their own, in the order of the cables: Linux found the last one first."""
        tree = Tree(self)
        for host in (0, 1):
            place = tree.card(host, "isci", "0000:05:00.0")
            for number in range(2):
                name, serial = letters(3 - host * 2 - number), "S5SATA{:04}".format(host * 2 + number)
                tree.disk(name, place, "{}:0:{}:0".format(host, number), "Made Up SSD 1.9T", serial, "", 3750748848, "ATA")
        names = ("0:0:0:0", "0:0:1:0", "1:0:0:0", "1:0:1:0")
        self.assertSame(tree.look(), document([
            line("inside", number, "0000:05:00.0 " + name, letters(3 - number), "Made Up SSD 1.9T", "S5SATA{:04}".format(number), 1920383410176)
            for number, name in enumerate(names)], [("inside", "", "", 4, 1, 0)]))

    def test_a_small_shelf_with_a_dying_disk(self):
        """There are only two disks, and one of them forgot its number at both cables. The other one still tells that this is one shelf."""
        tree, names = Tree(self), ("0x500093d012345600", "0x500093d012345680")
        for module, name in enumerate(names):
            host = tree.card(module, "mpt3sas", "0000:{}:00.0".format(("3b", "af")[module]))
            shelf = tree.shelf(host, "{}:0:9:0".format(module), name, "ACME", "JBOD 2", {0: "Slot 0", 1: "Slot 1"})
            for slot, serial in enumerate(("ZL2T0000", "")):
                tree.into(shelf, "Slot {}".format(slot), tree.disk(letters(module * 2 + slot), host, "{}:0:{}:0".format(module, slot), "ST16000NM002G", serial, ""))
        self.assertSame(tree.look(), document([
            line(names[0], 0, "Slot 0", "sda sdc", "ST16000NM002G", "ZL2T0000", 16000900661248),
            line(names[0], 1, "Slot 1", "sdb sdd", "ST16000NM002G", "", 16000900661248)], [(names[0], "ACME", "JBOD 2", 2, 0, 1)]))

    def test_two_disks_at_the_same_place(self):
        """That cannot be. But if it ever is, both of them are written, and no bay twice."""
        disks = {serial: states.Disk(["sda"], serial, "", "", 1, "running", "somewhere") for serial in ("S5SATA0000", "S5SATA0001")}
        for plugs, kept in ((True, {"somewhere": 0, "somewhere+": 1}), (False, {})):
            boxes, places = [], {}
            for disk in disks.values():
                disk.fixed = plugs
            states.the_rest(boxes, disks, places, {})
            self.assertEqual({slot: bay.disk.key for slot, bay in boxes[0].bays.items()}, {0: "S5SATA0000", 1: "S5SATA0001"})
            self.assertEqual(places, kept)

    def test_a_disk_that_only_the_card_can_place(self):
        """The enclosure does not say which disk is in its last bay, the card does. That only helps where both count alike."""
        for first in (0, 1):
            tree, box = Tree(self), "0x500093d012345678"
            host = tree.card(0, "mpt3sas", "0000:3b:00.0")
            shelf = tree.shelf(host, "0:0:9:0", box, "DELL", "MD1400", {first + slot: "Slot {}".format(slot) for slot in range(4)})
            for slot in (0, 1, 3):
                place = "{}/port-0:0/end_device-0:0:{}".format(host, slot)
                disk = tree.disk(letters(slot), place, "0:0:{}:0".format(slot), "ST16000NM002G", "ZL2T{:04}".format(slot), "")
                tree.files("/sys/class/sas_device/end_device-0:0:{}".format(slot), enclosure_identifier=box, bay_identifier=slot)
                tree.file("{}/Slot {}/status".format(shelf, slot), "OK")
                if slot < 3:
                    tree.into(shelf, "Slot {}".format(slot), disk)
            disks = [(letters(slot), "ST16000NM002G", "ZL2T{:04}".format(slot), 16000900661248) for slot in range(4)]
            bays, boxes = [line(box, first + slot, "Slot {}".format(slot), *disks[slot]) for slot in range(4)], [(box, "DELL", "MD1400", 4, 0, 1)]
            bays[2] = line(box, first + 2, "Slot 2", state="empty")
            if first:
                bays[3] = line(box, 4, "Slot 3", state="unknown", why="this server does not see the disk")
                bays.append(line("inside", 0, "0000:3b:00.0 0:3:0", *disks[3]))
                boxes.append(("inside", "", "", 1, 1, 0))
            self.assertSame(tree.look(), document(bays, boxes), "the first bay is number {}".format(first))

    def test_a_card_and_an_enclosure_that_do_not_agree(self):
        """The enclosure is closer to its bays, so it is right. No disk is written twice, and no bay either."""
        tree, box = Tree(self), "0x500093d012345678"
        host = tree.card(0, "mpt3sas", "0000:3b:00.0")
        tree.shelf(host, "0:0:20:0", "0x500093d0aaaaaaaa", "DELL", "MD1400", {0: "Slot 0"})
        shelf = tree.shelf(host, "0:0:21:0", box, "DELL", "MD1400", {slot: "Slot {}".format(slot) for slot in range(2)})
        # For the card, the first disk is in a box that nobody else knows. Of the second one it knows nothing. The third one is in the bay
        # of the second one, and the last one in a bay that is not there.
        for slot, known in enumerate((("0x500093d0bbbbbbbb", 0), None, (box, 1), (box, 7))):
            disk = tree.disk(letters(slot), "{}/port-0:0/end_device-0:0:{}".format(host, slot), "0:0:{}:0".format(slot), "ST16000NM002G", "ZL2T{:04}".format(slot), "")
            if slot < 2:
                tree.into(shelf, "Slot {}".format(slot), disk)
            if known:
                tree.files("/sys/class/sas_device/end_device-0:0:{}".format(slot), enclosure_identifier=known[0], bay_identifier=known[1])
        disks = [(letters(slot), "ST16000NM002G", "ZL2T{:04}".format(slot), 16000900661248) for slot in range(4)]
        self.assertSame(tree.look(), document(
            [line("0x500093d0aaaaaaaa", 0, "Slot 0", state="empty"), line(box, 0, "Slot 0", *disks[0]), line(box, 1, "Slot 1", *disks[1]),
             line("inside", 0, "0000:3b:00.0 0:2:0", *disks[2]), line("inside", 1, "0000:3b:00.0 0:3:0", *disks[3])],
            [("0x500093d0aaaaaaaa", "DELL", "MD1400", 1, 0, 1), (box, "DELL", "MD1400", 2, 0, 1), ("inside", "", "", 2, 1, 0)]))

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
        for number, (name, heat) in enumerate((("drivetemp", 31000), ("coretemp", 77000), ("drivetemp", ""))):
            chip = "{}/hwmon/hwmon{}".format(place, number)
            tree.files(chip, name=name, temp1_input=heat)
            tree.link(chip + "/device", place)
            tree.link("/sys/class/hwmon/hwmon{}".format(number), chip)
        self.assertSame(tree.look(), document(
            [line("inside", 0, "0000:00:17.0 0:0:0", "sda", "ST16000NM002G", "ZL2T0000", 16000900661248)], [("inside", "", "", 1, 1, 0)], heats=[("inside", 0, 31)]))


class TheCardKnows(Compared):
    """Nobody loaded the kernel module "ses", or the backplane has none. The SAS card knows the numbers of the bays as well."""

    def test_bays_from_the_card(self):
        """The first ones are in the server. The next ones are in a shelf, as its name says. And a box with a bay 47 is one as well."""
        number = "0x500304801234567f"
        for vendor, model, last, box in (
                ("SMC", "SC846-P", 11, (number, "Supermicro", "SSG-540P-E1CTR36L", 1)), ("DELL", "MD1400", 11, (number, "DELL", "MD1400", 0)),
                ("ACME", "BIG", 47, (number, "ACME", "BIG", 0))):
            tree = Tree(self)
            tree.server("Supermicro", "SSG-540P-E1CTR36L")
            host = tree.card(0, "mpt3sas", "0000:3b:00.0")
            for target, slot in enumerate((0, 1, 5, last)):
                place = "{}/port-0:0/expander-0:0/port-0:0:{}/end_device-0:0:{}".format(host, target, target)
                tree.disk(letters(target), place, "0:0:{}:0".format(target), "ST16000NM002G", "ZL2T{:04}".format(slot), "5000c500a1b2{:04x}".format(slot * 4))
                tree.files("/sys/class/sas_device/end_device-0:0:{}".format(target), enclosure_identifier=number, bay_identifier=slot)
            tree.files("/sys/class/sas_expander/expander-0:0", vendor_id=vendor, product_id=model)
            bays = {
                slot: line(number, slot, "bay {}".format(slot), letters(target), "ST16000NM002G", "ZL2T{:04}".format(slot), 16000900661248)
                for target, slot in enumerate((0, 1, 5, last))}
            self.assertSame(tree.look(NOW - HOUR), document(list(bays.values()), [box[:3] + (4, box[3], 0)], NOW - HOUR))
            # One is pulled out. The card only knows bays with a disk, so after a while nobody knows this one any more.
            tree.pull("sdc")
            gone = line(number, 5, "bay 5", "sdc", "ST16000NM002G", "ZL2T0005", 16000900661248, state="warn", why="taken out")
            for later, five, room in ((0, gone, 4), (DAY, line(number, 5, "bay 5", state="empty"), 4), (8 * DAY, "", 3)):
                wanted = [bays[0], bays[1], five, bays[last]]
                self.assertSame(tree.look(NOW + later), document([one for one in wanted if one], [box[:3] + (room, box[3], 0)], NOW + later))

    def test_two_boxes_from_the_card(self):
        """Their bays have the same numbers."""
        tree, bays, boxes = Tree(self), [], []
        host = tree.card(0, "mpt3sas", "0000:3b:00.0")
        for target in range(4):
            box, slot, number = "0x50030480123456{}f".format(target // 2), target % 2, "0:{}".format(target)
            disk = (letters(target), "ST16000NM002G", "ZL2T{:04}".format(target), 16000900661248)
            place = "{0}/port-0:0/expander-0:{1}/port-0:{1}:{2}/end_device-0:{1}:{2}".format(host, target // 2, slot)
            tree.disk(disk[0], place, "0:{}:0".format(number), disk[1], disk[2], "")
            tree.files("/sys/class/sas_device/end_device-0:{}:{}".format(target // 2, slot), enclosure_identifier=box, bay_identifier=slot)
            tree.files("/sys/class/sas_expander/expander-0:{}".format(target // 2), vendor_id="DELL", product_id="MD1400")
            bays.append(line(box, slot, "bay {}".format(slot), *disk))
            boxes += [(box, "DELL", "MD1400", 2, 0, 0)] * slot
        self.assertSame(tree.look(), document(bays, boxes))

    def test_a_card_that_knows_only_half_of_it(self):
        """A bay without a box or a box without a bay is of no use to anybody."""
        for box, slot in (("0x0000000000000000", 3), ("0x500304801234567f", "")):
            tree = Tree(self)
            place = tree.card(0, "mpt3sas", "0000:3b:00.0") + "/port-0:0/end_device-0:0"
            tree.disk("sda", place, "0:0:0:0", "ST16000NM002G", "ZL2T0000", "")
            tree.files("/sys/class/sas_device/end_device-0:0", enclosure_identifier=box, bay_identifier=slot)
            self.assertSame(tree.look(), document(
                [line("inside", 0, "0000:3b:00.0 0:0:0", "sda", "ST16000NM002G", "ZL2T0000", 16000900661248)], [("inside", "", "", 1, 1, 0)]))

    def test_two_names_for_the_same_box(self):
        """The first time the module is missing, the second time it is there: the shelf stays the same, and nothing is gone. And when one
        disk really is gone in the meantime, its bay is found again, whoever counts the bays now."""
        for first, lost in ((0, False), (0, True), (1, True)):
            tree = Tree(self)
            host = tree.card(0, "mpt3sas", "0000:3b:00.0")
            places = []
            for slot in range(3):
                place = "{}/port-0:0/expander-0:0/port-0:0:{}/end_device-0:0:{}".format(host, slot, slot)
                places.append(tree.disk(letters(slot), place, "0:0:{}:0".format(slot), "ST16000NM002G", "ZL2T{:04}".format(slot), ""))
            shelf = "/sys/class/enclosure/0:0:9:0"
            disks = [("ST16000NM002G", "ZL2T{:04}".format(slot), 16000900661248) for slot in range(3)]
            before = [line("inside", slot, "0000:3b:00.0 0:{}:0".format(slot), letters(slot), *disks[slot]) for slot in range(3)]
            self.assertSame(tree.look(NOW - HOUR), document(before, [("inside", "", "", 3, 1, 0)], NOW - HOUR))
            tree.shelf(host, "0:0:8:0", "0x500093d0ffffffff", "DELL", "MD1400", {0: "00"})
            tree.shelf(host, "0:0:9:0", "0x500093d012345678", "DELL", "MD1400", {first + slot: "{:02}".format(slot) for slot in range(12)})
            for slot in range(3):
                tree.into(shelf, "{:02}".format(slot), places[slot])
            bays = [line("0x500093d012345678", first + slot, "{:02}".format(slot), letters(slot), *disks[slot]) for slot in range(3)]
            bays += [line("0x500093d012345678", first + slot, "{:02}".format(slot), state="empty") for slot in range(3, 12)]
            if lost:
                tree.pull("sdb")
                tree.file(shelf + "/01/status", "not installed")
                bays[1] = line("0x500093d012345678", first + 1, "01", "sdb", *disks[1], state="warn", why="taken out")
            bays.insert(0, line("0x500093d0ffffffff", 0, "00", state="empty"))
            self.assertSame(tree.look(), document(bays, [("0x500093d0ffffffff", "DELL", "MD1400", 1, 0, 1), ("0x500093d012345678", "DELL", "MD1400", 12, 0, 1)]))

    def test_one_box_turns_into_two(self):
        """Without the module, all disks stand in one row. With it there are two shelves. Nobody can say in which of them the last disk was."""
        tree = Tree(self)
        host = tree.card(0, "mpt3sas", "0000:3b:00.0")
        disks = [(letters(slot), "ST16000NM002G", "ZL2T{:04}".format(slot), 16000900661248) for slot in range(5)]
        places = [tree.disk(name, host, "0:0:{}:0".format(slot), model, serial, "") for slot, (name, model, serial, _) in enumerate(disks)]
        self.assertSame(tree.look(NOW - HOUR), document(
            [line("inside", slot, "0000:3b:00.0 0:{}:0".format(slot), *disk) for slot, disk in enumerate(disks)], [("inside", "", "", 5, 1, 0)], NOW - HOUR))
        bays = []
        for number in range(2):
            name = "0x500093d01234560{}".format(number)
            shelf = tree.shelf(host, "0:0:{}:0".format(20 + number), name, "DELL", "MD1400", {slot: "0{}".format(slot) for slot in range(2)})
            for slot in range(2):
                tree.into(shelf, "0{}".format(slot), places[number * 2 + slot])
                bays.append(line(name, slot, "0{}".format(slot), *disks[number * 2 + slot]))
        tree.pull("sde")
        self.assertSame(tree.look(), document(bays, [("0x500093d01234560{}".format(number), "DELL", "MD1400", 2, 0, 1) for number in range(2)]))


class ASmallServer(Compared):
    """Three disks in a shelf of four bays, in a pool, and one NVMe disk in the server itself."""

    def server(self):
        tree, pool = Tree(self), Pool("tank", {"raidz1-0": ["/dev/sd{}1".format(name) for name in "abc"]})
        host = tree.card(0, "mpt3sas", "0000:3b:00.0")
        self.shelf = tree.shelf(host, "0:0:9:0", "0x500093d012345678", "DELL", "MD1400", {slot: "Slot {}".format(slot) for slot in range(4)})
        for slot in range(3):
            name, place = letters(slot), "{}/port-0:0/end_device-0:0:{}".format(host, slot)
            tree.into(self.shelf, "Slot {}".format(slot), tree.disk(
                name, place, "0:0:{}:0".format(slot), "ST16000NM002G", "ZL2T{:04}".format(slot), "5000c500a1b2{:04x}".format(slot * 4),
                parts=(name + "1", name + "2")))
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


class AFewDisks(ASmallServer):
    def test_a_disk_that_does_not_come_back_after_a_restart(self):
        """For three minutes nobody can say that a disk is gone: Linux still looks for them. But a pool that is here already knows it."""
        for pool_is_here in (False, True):
            tree, pool = self.server()
            tree.look(NOW - HOUR)
            tree.file("/proc/uptime", "71.5 100.2")
            tree.pull("sdb")
            tree.file(self.shelf + "/Slot 1/status", "not installed")
            pool.leaves["/dev/sdb1"].update(state="CANT_OPEN", aux="OPEN_FAILED")
            zpool(tree, *[pool] * pool_is_here)
            gone = dict(state="failed", why="gone since 2026-12-24 00:00")
            alone, late = dict(group=""), dict(state="unknown", why="the server has just started and has not found this disk yet")
            self.assertSame(tree.look(), self.expected(b1=gone) if pool_is_here else self.expected(b0=alone, b1=late, b2=alone))
            # The same a little later, when the pool is there in any case.
            tree.file("/proc/uptime", "371.5 1000.2")
            zpool(tree, pool)
            since = "gone since 2026-12-24 00:0{}".format(0 if pool_is_here else 5)
            self.assertSame(tree.look(NOW + 5 * MINUTE), self.expected(NOW + 5 * MINUTE, b1=dict(gone, why=since)))

    def test_a_disk_that_was_taken_out_before_the_restart(self):
        """The pool of the others is not here yet. That does not make it a broken one."""
        tree, _ = self.server()
        zpool(tree)
        tree.look(NOW - HOUR)
        tree.pull("sdb")
        tree.file(self.shelf + "/Slot 1/status", "not installed")
        alone, taken = dict(group=""), dict(group="", state="warn", why="taken out")
        for later, uptime in ((0, "864000.12 1728000.24"), (MINUTE, "71.5 100.2")):
            tree.file("/proc/uptime", uptime)
            self.assertSame(tree.look(NOW + later), self.expected(NOW + later, b0=alone, b1=taken, b2=alone))

    def test_a_shelf_that_is_switched_on_after_the_server(self):
        """It keeps its place in the picture, but nobody knows yet how its disks are."""
        tree, pool = self.server()
        tree.look(NOW - HOUR)
        later, _ = self.server()
        tree.file("/proc/uptime", "71.5 100.2")
        tree.pull("sda", "sdb", "sdc")
        tree.remove("/sys/class/enclosure/0:0:9:0")
        zpool(tree)
        late = dict(state="unknown", why="the server has just started and has not found this disk yet")
        text = self.expected(b0=late, b1=late, b2=late).splitlines(True)
        self.assertSame(tree.look(), "".join(one for one in text if 'state="empty"' not in one))
        later.memory = tree.memory
        self.assertSame(later.look(NOW + MINUTE), self.expected(NOW + MINUTE))

    def test_a_pool_that_does_not_start_again(self):
        """Too many of its disks are dead, so nobody lists it after the restart. The bays are red until somebody changes the disks, or until
        the disk that is left gets other work."""
        for version in ("2.1.15-1", "2.3.0-1"):
            tree, pool = self.server()
            zpool(tree, pool, version=version)
            tree.look(NOW - 2 * HOUR)
            for later, slot in ((-HOUR, 1), (0, 2)):
                tree.pull(letters(slot))
                tree.file("{}/Slot {}/status".format(self.shelf, slot), "not installed")
                pool.leaves["/dev/{}1".format(letters(slot))].update(state="CANT_OPEN", aux="OPEN_FAILED")
                zpool(tree, pool, version=version)
                text = tree.look(NOW + later)
            one, other = (dict(state="failed", why="gone since " + since) for since in ("2026-12-23 23:00", "2026-12-24 00:00"))
            self.assertSame(text, self.expected(b1=one, b2=other))
            zpool(tree, version=version)
            alone = dict(group="")
            for later, uptime in ((MINUTE, "71.5"), (6 * MINUTE, "371.5"), (2 * DAY, "172000.5"), (30 * DAY, "2592000.5")):
                tree.file("/proc/uptime", uptime + " 100.2")
                self.assertSame(tree.look(NOW + later), self.expected(NOW + later, b0=alone, b1=one, b2=other), "{} after {}".format(version, uptime))
                self.assertEqual(tree.notes, [])
            place = "/sys/devices/pci0000:00/0000:3b:00.0/host0/port-0:0/end_device-0:0:9"
            tree.into(self.shelf, "Slot 1", tree.disk("sdx", place, "0:0:9:0", "ST16000NM002G", "ZL2N0001", "", parts=("sdx1",)))
            now, new = NOW + 31 * DAY, dict(device="sdx", serial="ZL2N0001", group="")
            self.assertSame(tree.look(now), self.expected(now, b0=alone, b1=new, b2=other))
            zpool(tree, Pool("new", {"mirror-0": ["/dev/sda1", "/dev/sdx1"]}), version=version)
            now, used = now + HOUR, dict(group="new / mirror-0")
            nothing = dict(device="", model="", serial="", size="", group="", state="empty")
            self.assertSame(tree.look(now), self.expected(now, b0=used, b1=dict(new, **used), b2=nothing))

    def test_a_shelf_that_is_gone_when_the_server_starts_again(self):
        """So its pool is not there either, and only the script knows that it still missed its disks. It waits for them for a week."""
        tree, pool = self.server()
        tree.look(NOW - HOUR)
        tree.pull("sda", "sdb", "sdc")
        tree.remove("/sys/class/enclosure/0:0:9:0")
        for leaf in pool.leaves.values():
            leaf.update(state="CANT_OPEN", aux="OPEN_FAILED")
        zpool(tree, pool)
        gone = dict(state="unknown", why="the whole box is gone since 2026-12-24 00:00")
        for later, pools in ((0, [pool]), (HOUR, []), (6 * DAY, [])):
            zpool(tree, *pools)
            text = self.expected(NOW + later, b0=gone, b1=gone, b2=gone).splitlines(True)
            self.assertSame(tree.look(NOW + later), "".join(one for one in text if 'state="empty"' not in one))
        now = NOW + 8 * DAY
        self.assertSame(tree.look(now), document(
            [line("inside", 0, "0000:41:00.0", "nvme0n1", "Made Up NVMe 3.84TB", "S6NVME0000", 3840755982336)], [("inside", "", "", 1, 1, 0)], now,
            heats=[("inside", 0, 34.9)]))

    def test_a_pool_that_was_never_here_and_calls_its_disks_by_their_cables(self):
        """Nobody finds such a name again when the disk is gone. But the script saw where it led before."""
        tree, pool = self.server()
        zpool(tree)
        cable = "/dev/disk/by-path/pci-0000:3b:00.0-sas-phy{}-lun-0"
        for slot in range(3):
            tree.link(cable.format(slot), "/dev/" + letters(slot))
            tree.link(cable.format(slot) + "-part1", "/dev/{}1".format(letters(slot)))
            pool.leaves["/dev/{}1".format(letters(slot))]["path"] = cable.format(slot) + "-part1"
        tree.look(NOW - HOUR)
        tree.pull("sdb")
        for name in (cable.format(1), cable.format(1) + "-part1"):
            tree.remove(name)
        tree.file(self.shelf + "/Slot 1/status", "not installed")
        alone = dict(group="")
        self.assertSame(tree.look(), self.expected(b0=alone, b1=dict(group="", state="warn", why="taken out"), b2=alone))
        pool.leaves["/dev/sdb1"].update(state="CANT_OPEN", was=True)
        zpool(tree, pool)
        self.assertSame(tree.look(NOW + HOUR), self.expected(NOW + HOUR, b1=dict(state="failed", why="gone since 2026-12-24 00:00")))
        self.assertEqual(tree.notes, [])

    def test_a_disk_dies_while_its_pool_is_away(self):
        """The pool was here, and it was made with names that change. When it comes back, everybody still knows whom it means, also when the bay
        is called empty by then, and when the disk had a second partition for something else."""
        for work in ("", "/scratch"):
            for comes in (MINUTE, 2 * DAY):
                tree, pool = self.server()
                tree.file("/proc/mounts", "/dev/sdb2 {} xfs rw 0 0".format(work) if work else "")
                about, alone = ", ".join(["tank / raidz1-0"] + [work] * bool(work)), dict(group="")
                self.assertSame(tree.look(NOW - DAY), self.expected(NOW - DAY, b1=dict(group=about)))
                zpool(tree)
                tree.look(NOW - HOUR)
                tree.pull("sdb")
                tree.file("/proc/mounts", "")
                tree.file(self.shelf + "/Slot 1/status", "not installed")
                self.assertSame(tree.look(), self.expected(b0=alone, b1=dict(state="warn", why="taken out", group=work), b2=alone))
                if comes > DAY:
                    now, nothing = NOW + comes - MINUTE, dict(state="empty", device="", model="", serial="", size="", group="")
                    self.assertSame(tree.look(now), self.expected(now, b0=alone, b1=nothing, b2=alone))
                pool.leaves["/dev/sdb1"].update(state="CANT_OPEN", aux="OPEN_FAILED")
                zpool(tree, pool)
                now = NOW + comes
                self.assertSame(tree.look(now), self.expected(now, b1=dict(state="failed", why="gone since 2026-12-24 00:00")), "{} {}".format(work, comes))

    def test_the_other_disks_get_other_work(self):
        """The pool went away after a disk had died. As long as most of the others do nothing else, it may come back. Then somebody makes something
        new of them, and nobody misses the dead one any more."""
        tree, pool = self.server()
        tree.look(NOW - HOUR)
        tree.pull("sdb")
        tree.file(self.shelf + "/Slot 1/status", "not installed")
        pool.leaves["/dev/sdb1"].update(state="CANT_OPEN", aux="OPEN_FAILED")
        zpool(tree, pool)
        gone = dict(state="failed", why="gone since 2026-12-24 00:00")
        self.assertSame(tree.look(), self.expected(b1=gone))
        zpool(tree)
        tree.file("/proc/mounts", "/dev/sda1 /scratch xfs rw 0 0")
        now = NOW + HOUR
        self.assertSame(tree.look(now), self.expected(now, b0=dict(group="/scratch"), b1=gone, b2=dict(group="")))
        tree.file("/proc/mounts", "")
        tree.array("md5", "raid1", {"sda1": ("in_sync", 0), "sdc1": ("in_sync", 1)})
        now, new = now + HOUR, dict(group="md5 / raid1")
        self.assertSame(tree.look(now), self.expected(now, b0=new, b1=dict(state="warn", why="taken out"), b2=new))

    def test_a_new_disk_gets_the_old_name_in_another_bay(self):
        """The new one is being filled in the last bay. The old one is broken where it was, until its pool gives it up."""
        for version in ("2.1.15-1", "2.3.0-1"):
            tree, pool = self.server()
            zpool(tree, pool, version=version)
            tree.look(NOW - HOUR)
            tree.pull("sdb")
            tree.file(self.shelf + "/Slot 1/status", "not installed")
            place = "/sys/devices/pci0000:00/0000:3b:00.0/host0/port-0:0/end_device-0:0:9"
            tree.into(self.shelf, "Slot 3", tree.disk("sdb", place, "0:0:9:0", "ST16000NM002G", "ZL2N0001", "", parts=("sdb1",)))
            pool.beside("/dev/sdb1", "replacing", "/dev/sdb1")
            pool.leaves["/dev/sdb1"].update(state="CANT_OPEN", was=True, path="/dev/sdb1/old")
            pool.filled = 12.5
            zpool(tree, pool, version=version)
            new = dict(device="sdb", model="ST16000NM002G", serial="ZL2N0001", size=16000900661248, group="tank / raidz1-0")
            old = dict(state="failed", why="gone since 2026-12-24 00:00", device="")
            text = self.expected(b1=old, b3=dict(new, state="rebuild"))
            percent = '# TYPE d_aquila_disk_rebuilt_percent gauge\nd_aquila_disk_rebuilt_percent{box="0x500093d012345678",slot="3"} 12.5\n'
            self.assertSame(tree.look(), text.replace("# TYPE d_aquila_disk_celsius", percent + "# TYPE d_aquila_disk_celsius"), version)
            # The new one breaks as well, and is repaired.
            other = pool.vdevs[0][1][1][1][1]
            other.update(state="FAULTED", errors=(9, 0, 0), aux="ERR_EXCEEDED")
            zpool(tree, pool, version=version)
            broken = dict(new, state="failed", why="too many errors, 9 read errors")
            self.assertSame(tree.look(NOW + HOUR), self.expected(NOW + HOUR, b1=old, b3=broken), version)
            other.update(state="ONLINE", errors=(0, 0, 0), aux="")
            pool.without("/dev/sdb1")
            pool.filled = None
            for leaf in pool.leaves.values():
                leaf.pop("filling", None)
            pool.vdevs[0][1][1].pop("filling")
            zpool(tree, pool, version=version)
            nothing = dict(device="", model="", serial="", size="", group="", state="empty")
            self.assertSame(tree.look(NOW + DAY), self.expected(NOW + DAY, b1=nothing, b3=dict(new, state="ok")), version)

    def test_a_clock_that_was_wrong(self):
        """It was a year ahead when a disk went away. Nothing is gone since next year."""
        tree, _ = self.server()
        tree.look(NOW + 365 * DAY)
        tree.pull("sdb")
        tree.file(self.shelf + "/Slot 1/status", "not installed")
        for later, since in ((365 * DAY + MINUTE, "2027-12-24 00:01"), (0, "2026-12-24 00:00"), (DAY, "2026-12-24 00:00")):
            self.assertSame(tree.look(NOW + later), self.expected(NOW + later, b1=dict(state="failed", why="gone since " + since)))

    def test_all_of_them_are_gone(self):
        """The shelf still answers, and it is empty. Three disks do not die in the same minute. Without a pool, somebody may have needed them
        somewhere else, but nobody knows that either."""
        for used, why in ((True, "gone since 2026-12-24 00:00"), (False, "taken out")):
            tree, pool = self.server()
            zpool(tree, *[pool] * used)
            tree.look(NOW - HOUR)
            tree.pull("sda", "sdb", "sdc", "nvme0n1")
            for slot in range(3):
                tree.file("{}/Slot {}/status".format(self.shelf, slot), "not installed")
                pool.leaves["/dev/sd{}1".format("abc"[slot])].update(state="CANT_OPEN", aux="OPEN_FAILED")
            zpool(tree, *[pool] * used)
            gone = dict({} if used else {"group": ""}, state="unknown", why=why + ", at the same time as 2 others")
            # The last one was alone in the server.
            self.assertSame(tree.look(), self.expected(b0=gone, b1=gone, b2=gone, heats=(), nvme=dict(state="warn", why="taken out")))

    def test_the_table_for_people(self):
        tree, pool = self.server()
        tree.look(NOW - HOUR)
        tree.shelf("/sys/devices/pci0000:00/0000:3b:00.0/host0", "0:0:20:0", "0x500093d0aaaaaaaa", "", "", {0: "Slot 0", 1: "Slot 1"})
        pool.leaves["/dev/sdb1"].update(state="FAULTED", aux="ERR_EXCEEDED")
        pool.leaves["/dev/sdc1"]["filling"], pool.filled = True, 45.3
        lost = Pool("other", {"mirror-0": ["/dev/sdx1"]})
        lost.leaves["/dev/sdx1"].update(state="CANT_OPEN", aux="OPEN_FAILED")
        zpool(tree, pool, lost)
        tree.look()
        self.assertEqual(states.table(tree.boxes, tree.notes), """\
0x500093d0aaaaaaaa  no name (inside this server), 2 bays
  empty: 0 1

0x500093d012345678  DELL MD1400, 4 bays
  SLOT  STATE    WHY              BELONGS TO       DEVICE  SIZE     MODEL          SERIAL    HEAT  NAME OF THE BAY
  0     ok                        tank / raidz1-0  sda     16.0 TB  ST16000NM002G  ZL2T0000        Slot 0
  1     failed   too many errors  tank / raidz1-0  sdb     16.0 TB  ST16000NM002G  ZL2T0001        Slot 1
  2     rebuild  45.3 % done      tank / raidz1-0  sdc     16.0 TB  ST16000NM002G  ZL2T0002        Slot 2
  empty: 3

inside  no name (inside this server), 1 bay
  SLOT  STATE  WHY  BELONGS TO  DEVICE   SIZE    MODEL                SERIAL      HEAT  NAME OF THE BAY
  0     ok                      nvme0n1  3.8 TB  Made Up NVMe 3.84TB  S6NVME0000  35 C  0000:41:00.0

A pool misses a disk, and nobody knows in which bay it was: /dev/sdx1
""")

    def test_the_table_when_little_is_known(self):
        box = states.Box("inside", inside=True)
        for slot, size, state, why, percent in ((3, 1920383410176, "failed", "too many errors", 12.5), (1, 0, "rebuild", "", None)):
            bay = box.bays[slot] = states.Bay("port {}".format(slot))
            bay.disk, bay.said, bay.percent = states.Disk([letters(slot)], "", "", "", size), [(state, why)], percent
        self.assertEqual(states.table([box], []), """\
inside  no name (inside this server), 2 bays
  SLOT  STATE    WHY              BELONGS TO  DEVICE  SIZE    MODEL  SERIAL  HEAT  NAME OF THE BAY
  1     rebuild                               sdb                                  port 1
  3     failed   too many errors              sdd     1.9 TB                       port 3
""")

    def test_a_disk_that_was_dead_from_the_beginning(self):
        """Nobody knows since when. So it did not fall together with others, not even with itself."""
        tree, _ = self.server()
        tree.file("/sys/class/nvme/nvme0/state", "dead")
        self.assertSame(tree.look(NOW - HOUR), self.expected(NOW - HOUR, nvme=dict(state="failed", why="Linux says dead")))
        tree.pull("nvme0n1")
        self.assertSame(tree.look(), self.expected(heats=(), nvme=dict(state="warn", why="taken out")))

    def test_what_is_gone_for_good_is_forgotten(self):
        """After a week, the script remembers just as much as if it had never seen any of it."""
        tree, pool = self.server()
        for command in ("smartctl -n standby -j -H -A /dev/sdb", "nvme smart-log -o json /dev/nvme0"):
            tree.answer(command, "{}")
        tree.look()
        self.assertEqual((set(tree.memory["health"]), tree.memory["places"]), ({"ZL2T0000", "ZL2T0001", "ZL2T0002", "S6NVME0000"}, {"0000:41:00.0": 0}))
        pool.vdevs[0][1].pop(1)
        zpool(tree, pool)
        tree.look()
        self.assertEqual({name: key for name, key in tree.memory["owners"].items() if "/" in name}, {"zfs tank /dev/sda1": "ZL2T0000", "zfs tank /dev/sdc1": "ZL2T0002"})
        tree.pull("sdb", "nvme0n1")
        tree.file(self.shelf + "/Slot 1/status", "not installed")
        for later in (MINUTE, 6 * DAY, 8 * DAY):
            tree.look(NOW + later)
        _, fresh, _ = states.look(states.Server(str(tree.root), str(tree.answers)), {}, NOW + 8 * DAY)
        self.assertEqual((tree.memory.pop("checks")["zfs tank"]["since"], fresh.pop("checks")["zfs tank"]["since"]), (NOW, NOW + 8 * DAY), "the pool is still here")
        self.assertEqual(tree.memory, json.loads(json.dumps(fresh)))
        self.assertEqual((set(fresh["health"]), fresh["places"], set(fresh["boxes"])), ({"ZL2T0000", "ZL2T0002"}, {}, {"0x500093d012345678"}))
        # The pool moves to another server, and this one gets other disks.
        zpool(tree)
        tree.look(NOW + 9 * DAY)
        self.assertEqual(len(tree.memory["owners"]), 2, "it may come back")
        tree.pull("sda", "sdc")
        for slot in (0, 2):
            tree.file("{}/Slot {}/status".format(self.shelf, slot), "not installed")
        for later in (10, 18):
            tree.look(NOW + later * DAY)
        self.assertEqual(tree.memory["owners"], {})


class Silence(ASmallServer):
    """Somebody does not answer. Everybody else is written all the same."""

    MUTE = dict(state="unknown", why="zpool does not answer, so nobody knows whether a pool has trouble with this disk")

    def setUp(self):
        limits = {"ENCLOSURE": 0.5, "ZPOOL": 0.5, "RAID": 0.5, "HEALTH": 0.5, "HEAT": 0.5, "HEALTH_SPAN": 1}
        for name, seconds in limits.items():
            self.addCleanup(setattr, states, name, getattr(states, name))
            setattr(states, name, seconds)

    def quick(self, tree, now=NOW, trouble=""):
        """One look, which must not take longer than the longest limit and a little."""
        began = time.monotonic()
        text = tree.look(now, trouble)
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
        """Linux likes these disks. But one of them may be broken for a pool, and the one who knows it says nothing. It is of no use that
        nobody had to ask an hour ago, because ZFS was not even loaded."""
        tree, _ = self.server()
        tree.remove("/sys/module/zfs")
        alone = dict(group="")
        self.assertSame(tree.look(NOW - HOUR), self.expected(NOW - HOUR, b0=alone, b1=alone, b2=alone))
        tree.file("/sys/module/zfs/version", "2.1.15-1")
        tree.hang("zpool status -P")
        mute = dict(group="", **self.MUTE)
        self.assertSame(self.quick(tree), self.expected(b0=mute, b1=mute, b2=mute, nvme=self.MUTE))
        # One belongs to somebody else, so ZFS has nothing to do with it.
        tree.file("/proc/mounts", "/dev/nvme0n1 /scratch xfs rw 0 0")
        scratch = dict(group="/scratch")
        self.assertSame(self.quick(tree, NOW + MINUTE), self.expected(NOW + MINUTE, b0=mute, b1=mute, b2=mute, nvme=scratch))
        tree.remove("/sys/module/zfs")  # Nobody uses ZFS here after all. Then nobody has to ask, and that would even load the module.
        self.assertSame(self.quick(tree, NOW + HOUR), self.expected(NOW + HOUR, b0=alone, b1=alone, b2=alone, nvme=scratch))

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
        tree.file(self.shelf + "/Slot 0/status", "non-critical")
        first = dict(state="warn", why="the enclosure says non-critical")
        self.assertSame(self.quick(tree), self.expected(b0=first), "for a while its last word counts, where there is no new one")
        # The disks work, and ZFS uses them. Whether the last bay is still empty, nobody knows.
        now, nothing = NOW + 10 * MINUTE, dict(state="unknown", why="the enclosure says nothing")
        self.assertSame(self.quick(tree, now), self.expected(now, b0=first, b3=nothing))
        # The same number belongs to a shelf with one more bay now. What the old one said is of no use then.
        tree.files(self.shelf + "/Slot 4", slot=4, type="array device", status="OK", fault=0)
        tree.memory["words"]["enclosure 0:0:9:0"]["when"] = NOW + 9 * MINUTE
        text = self.expected(now, b0=first, b3=nothing).replace('model="MD1400",bays="4"', 'model="MD1400",bays="5"')
        wanted = text.splitlines(True)
        wanted.insert(6, line("0x500093d012345678", 4, "Slot 4", **nothing))
        self.assertSame(self.quick(tree, now), "".join(wanted))

    def test_an_enclosure_that_never_came_to_an_end(self):
        """The whole run was over before it said anything."""
        self.assertEqual(states.last_felt(states.Words({}), "enclosure 0:0:9:0", {}, 2, NOW), [[None, None], [None, None]])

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
        mute = dict(group="", **self.MUTE)
        text = self.quick(tree, trouble="disk-states: no answer from zfs:\nTraceback")
        self.assertSame(text, self.expected(b0=mute, b1=mute, b2=mute, nvme=self.MUTE))

    def test_how_programs_end(self):
        """Many of them say something useful although they end with an error. But half an answer is none, and a long one is not cut off."""
        server = states.Server()
        for command, text in (("true", ""), ("false", None), ("echo hello", "hello\n"), ("echo hello; exit 4", "hello\n"), ("echo hello; sleep 60", None)):
            self.assertEqual(server.ask(["sh", "-c", command], 1), text, command)
        self.assertEqual(len(server.ask(["head", "-c", "300000", "/dev/zero"], 10)), 300000)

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
        # A number of a process is used again. Another program is not the one that got stuck, nor is one that ended just in time.
        for process, since in ((os.getpid(), "1"), (stuck.pid, "")):
            self.assertEqual(states.Server(str(tree.root), str(tree.answers), {"zpool status -P": [process, since]}).hanging, {})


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

    def test_how_much_of_its_life_an_ssd_has_used(self):
        """A hard disk has no such number, and nobody asks it. An SSD that does not tell it says so."""
        tree = self.server()
        for name, turns in (("sda", 0), ("sdb", 0), ("sdc", 1)):
            tree.file("/sys/block/{}/queue/rotational".format(name), str(turns))
        old = {"ata_device_statistics": {"pages": [{"number": 1, "table": [{"name": "Lifetime Power-On Resets", "value": 9}]}, {"number": 7, "table": [
            {"offset": 8, "name": "Percentage Used Endurance Indicator", "size": 1, "value": 93}]}]}}
        for said, wanted in ((old, 93), ({"endurance_used": {"current_percent": 12}}, 12), ({"scsi_percentage_used_endurance_indicator": 0}, 0), ({"endurance_used": []}, None), ({"ata_device_statistics": {"pages": [{"table": [None]}]}}, None)):
            tree.memory = {}
            tree.answer("smartctl -n standby -j -H -A -l ssd /dev/sda", json.dumps(dict(self.SMART, **said)))
            tree.answer("smartctl -n standby -j -H -A -l ssd /dev/sdb", json.dumps(self.SMART))
            self.nvme(tree, percent_used="104")
            tree.look()
            lines = ['d_aquila_disk_worn_percent{box="inside",slot="0"} ' + str(wanted)] * (wanted is not None) + ['d_aquila_disk_worn_percent{box="inside",slot="3"} 104']
            lines += ['d_aquila_disk_worn_unknown{box="inside",slot="0"} 1'] * (wanted is None) + ['d_aquila_disk_worn_unknown{box="inside",slot="1"} 1']
            self.assertEqual(tree.worn.splitlines(), lines, said)
            self.assertEqual([bay.state() for bay in tree.boxes[0].bays.values()], [("ok", "")] * 4, "D-aquila says from when on that is too much")
        # smartctl knows NVMe disks as well. What it said counts until it says something else.
        tree.forget("nvme smart-log -o json /dev/nvme0")
        tree.answer("smartctl -n standby -j -H -A /dev/nvme0", json.dumps(dict(self.SMART, nvme_smart_health_information_log={"percentage_used": 255, "critical_warning": 0})))
        tree.look(NOW + HOUR)
        self.assertIn('{box="inside",slot="3"} 255', tree.worn)
        tree.answer("smartctl -n standby -j -H -A /dev/nvme0", "{}")
        tree.look(NOW + 2 * HOUR)
        self.assertIn('{box="inside",slot="3"} 255', tree.worn)
        for odd in ({"percent_used": "a lot"}, {"percent_used": 256}, {"percent_used": None}, {"percent_used": -1}):
            self.assertEqual(states.used_up(*odd.values()), {}, odd)

    def test_nobody_asks_a_dead_disk(self):
        tree = self.server()
        tree.file("/sys/block/sda/device/state", "offline")
        self.assertEqual(self.said(tree), ({0: ("failed", "Linux says offline")}, {1: 31, 2: 31, 3: 35}))
        self.assertEqual(set(tree.memory["health"]), {"S5SATA0001", "S5SATA0002", "S6NVME0000"})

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
        """There is only so much time in one run. The others are asked in the next one, and before the slow one gets a second chance."""
        for name, seconds in (("HEALTH", 1.2), ("HEALTH_SPAN", 1), ("HEALTH_PAUSE", 0)):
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
        """It writes a file all the same: that is how everybody knows that somebody looked. In the first try not even /sys and /proc are there.
        On a strict server new files are only for their owner, but node_exporter has to read this one."""
        self.addCleanup(os.umask, os.umask(0o077))
        for missing in (("sys", "proc"), ()):
            tree = Tree(self)
            for name in missing:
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
        self.assertEqual(json.loads(memory.read_text())["version"], 2)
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
        # A number is a file that is open already. The first one is only opened, to hold on to it.
        self.assertEqual([(what, name) for what, name in seen if what != "start" and name != os.devnull and not name.isdigit()], [
            ("write", str(memory)), ("write", str(metrics) + ".new"), ("os.rename", str(metrics) + ".new"),
            ("write", str(memory) + ".new"), ("os.rename", str(memory) + ".new")])

    def test_every_command_only_reads(self):
        """This list is complete. Whoever adds a command has to look at it twice: none of them may change a disk, a pool or a light."""
        tree, asked = self.storage(), []
        tree.file("/sys/block/sdc/queue/rotational", "0")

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
            "smartctl -n standby -j -H -A /dev/sda", "smartctl -n standby -j -H -A /dev/sdb", "smartctl -n standby -j -H -A -l ssd /dev/sdc",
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

    def test_the_table_while_a_run_is_busy(self):
        """People do not have to wait for the timer. And for them nothing is written, not even an empty memory. That file is only for root from the
        beginning, because whoever can open it can hold on to it."""
        tree = self.storage()
        out, metrics, memory = self.places(tree)
        code, table, trouble = self.run_it(tree, "--show", "--memory", memory)
        self.assertEqual((code, trouble, memory.exists()), (0, "", False))
        self.assertIn("ZL2T0001", table)
        place = states.alone(str(memory))
        self.addCleanup(os.close, place)
        self.assertEqual(oct(memory.stat().st_mode), "0o100600")
        self.assertEqual(self.run_it(tree, "--show", "--memory", memory), (0, table, ""))

    def test_a_run_that_ends_while_the_next_one_begins(self):
        """The next one has just opened the memory, and then the first one puts a new file in its place. Whoever holds on to the old file does
        not keep anybody out."""
        folder, real = Tree(self).folder, states.fcntl.flock
        memory, other = folder / "disks.json", folder / "disks.json.new"
        memory.write_text("old")

        def late(place, how):
            if memory.read_text() == "old":
                other.write_text("new")
                os.replace(str(other), str(memory))
            real(place, how)

        self.addCleanup(setattr, states.fcntl, "flock", real)
        states.fcntl.flock = late
        place = states.alone(str(memory))
        self.addCleanup(os.close, place)
        self.assertTrue(os.path.samestat(os.fstat(place), memory.stat()))
        self.assertIsNone(states.alone(str(memory)), "the one after that has to wait")

    def test_a_folder_that_belongs_to_somebody_else(self):
        """The folder of these files often belongs to the user of node_exporter. Whatever he puts there under the name that the script uses for a
        moment, root must not write into it, and must not wait for him either."""
        for planted in ("a link", "the same file", "a pipe", "half a file"):
            tree = self.storage()
            out, metrics, memory = self.places(tree)
            secret, new = tree.folder / "secret", out / "disks.prom.new"
            secret.write_text("only for root")
            secret.chmod(0o600)
            {"a link": lambda: new.symlink_to(secret), "the same file": lambda: os.link(str(secret), str(new)), "a pipe": lambda: os.mkfifo(str(new)),
             "half a file": lambda: new.write_text("# HELP d_aquila_di")}[planted]()
            self.assertEqual(self.run_it(tree, "--out", metrics, "--memory", memory), (0, "", ""), planted)
            self.assertEqual((secret.read_text(), oct(secret.stat().st_mode)), ("only for root", "0o100600"), planted)
            self.assertEqual((os.listdir(str(out)), oct(metrics.lstat().st_mode)), (["disks.prom"], "0o100644"), planted)
            self.assertIn('serial="ZL2T0001"', readable(metrics.read_text()))

    def test_somebody_holds_on_to_the_folder(self):
        """Whoever can read a folder can lock it. That is nobody else's business."""
        tree = self.storage()
        out, metrics, memory = self.places(tree)
        place = os.open(str(out), os.O_RDONLY)
        self.addCleanup(os.close, place)
        states.fcntl.flock(place, states.fcntl.LOCK_EX)
        self.assertEqual(self.run_it(tree, "--out", metrics, "--memory", memory), (0, "", ""))
        self.assertIn('serial="ZL2T0001"', readable(metrics.read_text()))

    def test_a_memory_that_is_of_no_use(self):
        """Half a file after a power cut, one of somebody else, or one with something else inside. It starts anew and does not get stuck."""
        for damaged in ("", "{", "[]", '{"version": 3}', '{"version": 1}', '{"version": 2, "bays": {"x": {"0": {}}}, "words": 7}', '{"version": 1, "bays": {"x": {"0": {}}}, "words": 7}', '{"version": 1, "bays": 7, "health": []}'):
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
