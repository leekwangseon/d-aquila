#!/usr/bin/env python3
"""What goes on inside this server: services that stopped, folders that are not connected, programs that the kernel killed
for want of memory, how the server came to its last start, and what was installed since then and waits for the next one.

D-aquila copies this script to its servers together with disk-states.py, and the same timer starts both once a minute as
root. It writes a small file that node_exporter passes on, so nothing here listens on the network:

    server-states.py --out /var/lib/d-aquila/metrics/states.prom --memory /run/d-aquila-states.json
    server-states.py --show     the same on the screen, nothing is written

It only says what it sees. D-aquila decides what is news: it knows what was like that before it looked for the first time.
What cannot be told is left out, and d_aquila_states_known has the parts that can.

It only reads. It never starts, stops or connects anything, and it never enters a folder of a storage server, because
whoever does that waits while the storage server is away. It has to run with Python 3.6 and needs nothing else.
"""

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import traceback


# Seconds that a program may take to answer.
ANSWER = 10
# A server that has just started is not ready yet: services still begin, and folders wait for the network.
YOUNG = 300
# A kill for want of memory is told for so long.
KEPT = 2 * 3600
# So many of each are told. Where more services failed, the first ones say enough.
MOST_SERVICES, MOST_FOLDERS, MOST_KILLS = 30, 60, 20
# One that ran for a shorter time may have done its work and ended by itself.
RAN = 600
# systemd looks in fewer places than somebody who logs in.
PATHS = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"

# Units of a moment: a login, a command, a crash that is written down. And the two of D-aquila itself.
PASSING = re.compile(r"(user@|user-runtime-dir@|session-|run-|systemd-coredump@|systemd-cryptsetup@|d-aquila-).*")
ABOUT_UNITS = (
    "Id", "Description", "Type", "LoadState", "ActiveState", "SubState", "Result", "NRestarts", "UnitFileState", "TriggeredBy", "Where",
    "ActiveEnterTimestampMonotonic", "ActiveExitTimestampMonotonic", "InactiveEnterTimestampMonotonic",
)

# Whose program it was, by its control group. A job that needs more than it asked for is stopped by the kernel as well.
OF_SLURM_ITSELF = re.compile(r"/slurm(ctld|dbd|restd)\.service(/|$)")  # No job runs in these.
OF_A_JOB = re.compile(r"slurm|/job_?\d|/(pbs|torque|sge|htcondor|condor)\b", re.I)
OF_A_CONTAINER = re.compile(r"docker|containerd|libpod|kubepods|crio|/lxc|/machine\.slice", re.I)
KILLED = re.compile(r"Killed process (\d+),? \((.*?)\)(?:[, ]|$)")

# What the log says right before a server stopped working. Words of the kernel, so they are the same everywhere.
CRASHED = re.compile(r"Kernel panic|Oops[:!]|BUG: |general protection fault|hard LOCKUP|Fatal exception|Machine check", re.I)
TOO_HOT = re.compile(r"critical temperature|thermal shutdown|temperature above threshold.*shutdown", re.I)
GOODBYE = re.compile(r"Journal stopped|Shutting down\.|Reached target .*(?:Reboot|Power.?Off|Halt|Shutdown)", re.I)


# Where the libraries of the NVIDIA driver lie on Rocky, on Ubuntu and Debian, and what its own installer writes. The link with the 1 decides, as older ones are often left behind.
LIBRARIES = ("/usr/lib64", "/usr/lib/x86_64-linux-gnu", "/usr/lib/aarch64-linux-gnu", "/usr/lib")
NVIDIA = "/libnvidia-ml.so.1"
# The system of such a server comes over the network or out of an image, so what lies in it says nothing about its next start.
NO_DISK = {"rootfs", "tmpfs", "ramfs", "overlay", "squashfs", "nfs", "nfs4"}


def clean(text: str) -> str:
    """One line without strange signs."""
    return " ".join("".join(sign if sign.isprintable() else " " for sign in text).split())


def complain(text: str) -> None:
    print("server-states: " + text, file=sys.stderr)


def fingerprint() -> str:
    """What tells this program from every other version of it. D-aquila compares it with the one that it would install today."""
    try:
        with open(__file__, "rb") as file:
            return hashlib.sha256(file.read()).hexdigest()[:12]
    except OSError:
        return ""


class Server:
    """The server that is looked at.

    For a test, its files lie below the folder `root`, and the folder `answers` holds what its programs print: a file with
    the name "dmesg" is the answer of this program. A pipe that nobody writes to is a program that never ends.
    """

    def __init__(self, root: str = "", answers: str = "", patience: float = ANSWER):
        self.root, self.answers, self.patience = root.rstrip("/"), answers, patience

    def read(self, place: str) -> str:
        try:
            with open(self.root + place, "rb") as file:
                return file.read(1 << 20).decode("utf-8", "replace")
        except OSError:
            return ""

    def names(self, place: str) -> list:
        try:
            return sorted(os.listdir(self.root + place))
        except OSError:
            return []

    def changed(self, place: str) -> float:
        try:
            return os.stat(self.root + place).st_mtime
        except OSError:
            return 0.0

    def target(self, place: str) -> str:
        """The name of the file that a link ends at. "" when nothing is there."""
        path = os.path.realpath(self.root + place)
        return os.path.basename(path) if os.path.exists(path) else ""

    def ask(self, *command):
        """What a program prints. None when it is not here, failed without a word, or did not come to an end in time."""
        if self.answers:
            command = ("cat", os.path.join(self.answers, command[0]))
        elif self.root or not shutil.which(command[0], path=PATHS):
            return None
        try:
            done = subprocess.run(
                command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=self.patience,
                env={"PATH": PATHS, "LC_ALL": "C"},
            )
        except (OSError, subprocess.TimeoutExpired):
            return None
        text = done.stdout.decode("utf-8", "replace")
        return text if done.returncode == 0 or text else None


# ---------------------------------------------------------------------------
# What there is to tell
# ---------------------------------------------------------------------------


def units(text: str) -> list:
    """The answer of "systemctl show" for many units: a block of lines for each, with an empty line between them."""
    return [dict(line.split("=", 1) for line in block.splitlines() if "=" in line) for block in text.split("\n\n") if block.strip()]


def number(unit: dict, name: str) -> float:
    """0 where systemd does not tell it. A time is in microseconds since the start of the server, and 0 when it never happened."""
    value = unit.get(name, "")
    return float(value) if value.isdigit() else 0.0


def state_of(unit: dict, restarts: float) -> str:
    """"failed", "off" when it ran for a while and does not any more although it is switched on, "unsure" when nobody can tell just now,
    or "" when all is well. restarts: how often systemd had started it again when somebody looked last."""
    state, again = unit.get("ActiveState"), number(unit, "NRestarts")
    if unit.get("LoadState") != "loaded":
        return ""
    if state == "failed":
        return "failed"
    # Many services are started again and again for as long as they fail, and never come to an end. One that ends well and is started again is meant to do so.
    if state == "activating":
        waits = unit.get("SubState", "").startswith("auto-restart")
        return "failed" if (unit.get("Result") != "success" if waits else again) else "unsure"
    if state == "deactivating" or state == "active" and again > restarts:
        return "unsure"
    if state != "inactive":
        return ""
    # What a timer starts has not been tried yet since the start of the server.
    if ".timer" in unit.get("TriggeredBy", "") and not number(unit, "InactiveEnterTimestampMonotonic"):
        return "unsure"
    if unit.get("UnitFileState") != "enabled" or not unit.get("Id", "").endswith(".service"):
        return ""
    # What does its work once and ends is well, and what a socket or a timer starts comes back when somebody needs it.
    if unit.get("Type") == "oneshot" or unit.get("TriggeredBy"):
        return ""
    began, ended = number(unit, "ActiveEnterTimestampMonotonic"), number(unit, "ActiveExitTimestampMonotonic")
    return "off" if began and ended - began >= RAN * 1e6 else ""


def services(server: Server, booted: float, wanted: set, remembered: dict):
    """None: there is no systemd here, or it does not answer."""
    before = remembered.get("restarts")
    remembered.setdefault("restarts", {})
    # Without --all it leaves out everything that is switched off.
    text = server.ask("systemctl", "show", "--all", "*.service", "*.mount", "*.timer", "--property=" + ",".join(ABOUT_UNITS))
    if not text or "Id=" not in text:
        return None
    found, restarts = [], {}
    for unit in units(text):
        name, again = unit.get("Id", ""), number(unit, "NRestarts")
        if again:
            restarts[name] = again
        state = state_of(unit, again if before is None else before.get(name, 0))
        # A folder out of /etc/fstab is told as a folder.
        if state and not PASSING.fullmatch(name) and unit.get("Where") not in wanted:
            since = max(number(unit, "InactiveEnterTimestampMonotonic"), number(unit, "ActiveExitTimestampMonotonic"))
            found.append((state == "unsure", name, state, unit.get("Description", ""), booted + since / 1e6))
    remembered["restarts"] = restarts
    return [
        series("d_aquila_states_service", "{:.0f}".format(since), unit=name, state=state, about="" if about == name else about[:120])
        for _, name, state, about, since in sorted(found)[:MOST_SERVICES]
    ]


def plain(word: str) -> str:
    """The lists of mounts write a space as \\040."""
    return re.sub(r"\\([0-7]{3})", lambda match: chr(int(match.group(1), 8)), word)


def folders_wanted(server: Server) -> dict:
    """What this server connects whenever it starts: folder -> (kind, where it comes from)."""
    found = {}
    for line in server.read("/etc/fstab").splitlines():
        words = line.split("#")[0].split()
        if len(words) < 3 or not words[1].startswith("/"):
            continue
        folder, kind, options = plain(words[1]).rstrip("/") or "/", words[2], set((words[3] if len(words) > 3 else "").split(","))
        # What is connected only when somebody goes there may be away for as long as nobody does.
        if kind == "none" or options & {"noauto", "bind", "rbind", "x-systemd.automount"}:
            continue
        found[folder] = (kind, plain(words[0]))
    return found


def folders(server: Server, wanted: dict):
    """1 for a folder that is there, 0 for one that is missing. The list of the kernel says it, so nobody has to go into them."""
    there = {plain(words[1]) for words in (line.split(" ") for line in server.read("/proc/1/mounts").splitlines()) if len(words) > 2}
    if not there:
        return None
    return [
        series("d_aquila_states_folder", int(folder in there), folder=folder, kind=kind, source=source)
        for folder, (kind, source) in sorted(wanted.items())[:MOST_FOLDERS]
    ]


def whose(group: str) -> tuple:
    """Whose program it was, and the service that it belongs to."""
    service = re.search(r"/([^/]+\.service)(?:/|$)", group)
    if OF_A_JOB.search(group) and not OF_SLURM_ITSELF.search(group):
        return "job", ""
    if OF_A_CONTAINER.search(group):
        return "container", ""
    if "/user.slice" in group:
        return "person", ""
    return ("service", service.group(1)) if service else ("", "")


def kills(text: str, booted: float, now: float) -> list:
    """Every program that the kernel killed for want of memory, out of its log: (when, program, whose, service, whose limit)."""
    found, groups = [], {}
    for line in text.splitlines():
        match = re.match(r"\[\s*(\d+\.\d+)\] (.*)", line)
        if not match:
            continue
        when, words = booted + float(match.group(1)), match.group(2)
        if words.startswith("oom-kill:"):  # Older kernels do not have this line, and then nobody knows whose it was.
            said = dict(part.split("=", 1) for part in words[9:].split(",") if "=" in part)
            groups[said.get("pid", "")] = (said.get("task_memcg", ""), said.get("constraint", ""))
        killed = KILLED.search(words)
        if killed:
            group, constraint = groups.pop(killed.group(1), ("", ""))
            own = constraint == "CONSTRAINT_MEMCG" or words.startswith("Memory cgroup out of memory")
            if now - when <= KEPT:
                found.append((when, clean(killed.group(2)), *whose(group), "own" if own else "server"))
    return found


def memory(server: Server, booted: float, now: float):
    counted = re.search(r"^oom_kill (\d+)$", server.read("/proc/vmstat"), re.M)
    if counted and counted.group(1) == "0":
        return []  # Nothing since the start, so nobody has to read the log.
    text = server.ask("dmesg")
    if text is None:
        return None
    last, times = {}, {}
    for when, *about in kills(text, booted, now):
        last[tuple(about)], times[tuple(about)] = when, times.get(tuple(about), 0) + 1
    newest = sorted(last, key=lambda about: -last[about])[:MOST_KILLS]
    labels = [(about, dict(zip(("program", "of", "unit", "limit"), about))) for about in newest]
    return [series("d_aquila_states_killed", "{:.0f}".format(last[about]), **said) for about, said in labels] + [
        series("d_aquila_states_kills", times[about], **said) for about, said in labels]


def last_start(server: Server, booted: float) -> dict:
    """Whether the server was shut down in good order before it started: "yes", "no" or "unknown". why: "crash" or "heat", when the
    log says so. A power cut leaves no word behind, so nobody guesses one."""
    found = {"clean": "unknown", "why": ""}
    rows = [line.split() for line in (server.ask("last", "-x", "-n", "20", "reboot", "shutdown") or "").splitlines()]
    rows = [row for row in rows if row[:1] in (["reboot"], ["shutdown"])]
    # The newest one is this start, unless the list was not kept.
    if len(rows) > 1 and rows[0][0] == "reboot":
        found["clean"] = "yes" if rows[1][0] == "shutdown" else "no"
    log = server.ask("journalctl", "-b", "-1", "-n", "200", "-o", "cat", "--no-pager") if found["clean"] != "yes" else None
    if log and found["clean"] == "unknown":
        found["clean"] = "yes" if GOODBYE.search(log) else "no"
    if found["clean"] == "yes":
        return found
    # The kernel keeps its last words for the next start, and kdump writes a folder with them.
    left = [path for place in ("/sys/fs/pstore", "/var/lib/systemd/pstore", "/var/crash") for path in (place + "/" + name for name in server.names(place))]
    new = [path for path in left if -86400 < server.changed(path) - booted < 3600]
    if any(re.search(r"/dmesg-|/\d+$|/[^/]*\d{4}-\d\d-\d\d", path) for path in new) or CRASHED.search(log or ""):
        found.update(clean="no", why="crash")
    elif TOO_HOT.search(log or ""):
        found.update(clean="no", why="heat")
    return found


def driver(server: Server):
    """The NVIDIA driver that runs and the one that is installed, where they differ: until the next start no new program can use a GPU."""
    said = re.search(r"Kernel Module.*?\s(\d+(?:\.\d+)+)", server.read("/proc/driver/nvidia/version"))
    loaded = server.read("/sys/module/nvidia/version").strip() or (said.group(1) if said else "")
    found = [re.search(r"\.so\.(\d+(?:\.\d+)+)$", server.target(folder + NVIDIA)) for folder in LIBRARIES]
    installed = [match.group(1) for match in found if match]
    if not loaded and not installed:
        return []
    if not loaded or not installed:  # The driver can come out of a container, and after a start it may not have been loaded yet.
        return None
    return [] if loaded in installed else [series("d_aquila_states_driver", 1, loaded=loaded, installed=installed[0])]


def by_number(kernel: str) -> list:
    """5.14.0-570.12.1.el9_6.x86_64 comes after 5.14.0-570.el9_6.x86_64, and 6.8.0-101-generic after 6.8.0-45-generic."""
    return [int(number) for number in re.findall(r"\d+", re.split(r"[A-Za-z]", kernel)[0])]


def kernel(server: Server, booted: float):
    """The newest kernel that was installed since the last start. Somebody may stay on an older one on purpose, so this is no fault."""
    runs, words = server.read("/proc/sys/kernel/osrelease").strip(), [line.split(" ") for line in server.read("/proc/1/mounts").splitlines()]
    root = [row[2] for row in words if len(row) > 2 and row[1] == "/"][-1:]
    if not runs or not root or root[0] in NO_DISK or server.names("/warewulf"):
        return None
    kind = lambda version: set(re.findall(r"[a-z]{2,}", version))  # A kernel for finding errors, or for real time, is another one.
    newer = [version for version in server.names("/lib/modules") if by_number(version) > by_number(runs) and kind(version) == kind(runs) and server.changed("/lib/modules/" + version + "/modules.dep") > booted]
    ready = [version for version in newer if server.changed("/boot/vmlinuz-" + version) or server.changed("/lib/modules/" + version + "/vmlinuz")]
    return [series("d_aquila_states_kernel", 1, version=max(ready, key=by_number))] if ready else []


# ---------------------------------------------------------------------------
# What is written
# ---------------------------------------------------------------------------


def series(name: str, value, **labels) -> str:
    pairs = ((label, clean(str(text)).replace("\\", "\\\\").replace('"', '\\"')) for label, text in labels.items())
    return "{}{{{}}} {}".format(name, ",".join('{}="{}"'.format(*pair) for pair in pairs), value)


def look(server: Server, remembered: dict, now: float) -> tuple:
    """The lines for node_exporter, and what the next run may know. One part in trouble does not harm the others."""
    lines = ["d_aquila_states_read_seconds {:.0f}".format(now), series("d_aquila_states_program", 1, print=fingerprint())]
    uptime = server.read("/proc/uptime").split()
    boot = server.read("/proc/sys/kernel/random/boot_id").strip()
    if not uptime or not boot or float(uptime[0]) < YOUNG:
        return lines, remembered
    booted, wanted = now - float(uptime[0]), folders_wanted(server)

    def start():
        # The answer does not change until the next start.
        if remembered.get("boot") != boot:
            remembered.update(boot=boot, start=last_start(server, booted))
        return [series("d_aquila_states_start", "{:.0f}".format(booted), boot=boot[:8], **remembered["start"])]

    parts = {
        "services": lambda: services(server, booted, set(wanted), remembered), "folders": lambda: folders(server, wanted),
        "memory": lambda: memory(server, booted, now), "start": start, "driver": lambda: driver(server), "kernel": lambda: kernel(server, booted),
    }
    for name, part in parts.items():
        try:
            found = part()
        except Exception:  # Many systems of many ages answer here. An odd answer must not hide the other parts.
            complain("no answer about {}:\n{}".format(name, traceback.format_exc()))
            continue
        if found is not None:
            lines += [series("d_aquila_states_known", 1, part=name), *found]
    return lines, remembered


def recall(path: str) -> dict:
    try:
        with open(path, encoding="utf-8") as file:
            found = json.load(file)
    except (OSError, ValueError):
        return {}
    return found if isinstance(found, dict) and isinstance(found.get("start"), dict) and isinstance(found.get("restarts"), dict) else {}


def write(path: str, text: str, mode: int) -> bool:
    """In one step, so that nobody reads half a file. In between it has a name that node_exporter does not read."""
    new, how = path + ".new", os.O_WRONLY | os.O_CREAT | os.O_EXCL
    try:
        # The folder often belongs to the user of node_exporter. A file that is there already may be a link to any file of root.
        if os.path.lexists(new):
            os.unlink(new)
        with open(os.open(new, how, mode), "w", encoding="utf-8") as file:
            os.fchmod(file.fileno(), mode)
            file.write(text)
        os.replace(new, path)
    except OSError as error:
        complain("cannot write {}: {}".format(path, error.strerror))
        return False
    return True


def main() -> int:
    parser = argparse.ArgumentParser(description=" ".join(__doc__.split("\n\n")[0].split()))
    what = parser.add_mutually_exclusive_group(required=True)
    what.add_argument("--out", metavar="FILE", help="write the text file for node_exporter; its folder has to be there")
    what.add_argument("--show", action="store_true", help="print it and write nothing")
    parser.add_argument("--memory", metavar="FILE", default="", help="what holds until the next start of the server; best in /run")
    parser.add_argument("--root", metavar="DIR", default="", help="for tests: the folder with /etc, /proc and /var")
    parser.add_argument("--commands", metavar="DIR", default="", help="for tests: the folder with the answers of all commands")
    options = parser.parse_args()
    lines, remembered = look(Server(options.root, options.commands), recall(options.memory), time.time())
    if options.show:
        print("\n".join(lines))
        return 0
    # node_exporter wants all lines of one name together.
    text = "\n".join(sorted(lines, key=lambda line: re.match(r"\w+", line).group())) + "\n"
    written = [write(options.out, text, 0o644)]
    if options.memory:
        written.append(write(options.memory, json.dumps(remembered), 0o600))
    return 0 if all(written) else 1


if __name__ == "__main__":
    sys.exit(main())
