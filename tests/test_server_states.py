"""The program that says what goes on inside a server (scripts/server-states.py).

No server is behind these tests. A folder holds its files, and another one what its programs answer.
"""

import ast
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
import time
import unittest
from pathlib import Path


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "server-states.py"
_spec = importlib.util.spec_from_file_location("server_states", str(SCRIPT))
states = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(states)

NOW, HOUR, DAY = 1798070400, 3600, 86400
UPTIME = 2 * DAY
SECOND = 10 ** 6


def unit(name, state="active", ran=(5, 0), **more):
    """A unit as systemd describes it. ran: when it began and ended, in seconds since the start of the server. 0: never."""
    about = {
        "Type": "simple", "LoadState": "loaded", "ActiveState": state, "SubState": "dead", "Result": "success", "NRestarts": 0, "UnitFileState": "enabled", "TriggeredBy": "", "Id": name, "Description": f"About {name}",
        "ActiveEnterTimestampMonotonic": ran[0] * SECOND, "ActiveExitTimestampMonotonic": ran[1] * SECOND, "InactiveEnterTimestampMonotonic": ran[1] * SECOND, **more,
    }
    return "\n".join(f"{key}={value}" for key, value in about.items())


def killed(when, program, pid, group="/user.slice/user-1000.slice/session-3.scope", constraint="CONSTRAINT_NONE", words="Out of memory: "):
    return (f"[{when:>12.6f}] {program} invoked oom-killer: gfp_mask=0xcc0\n"
            f"[{when:>12.6f}] oom-kill:constraint={constraint},nodemask=(null),cpuset=/,mems_allowed=0,global_oom,task_memcg={group},task={program},pid={pid},uid=1000\n"
            f"[{when:>12.6f}] {words}Killed process {pid} ({program}) total-vm:98kB, anon-rss:76kB, UID:1000\n")


class ServerStates(unittest.TestCase):
    def setUp(self):
        folder = tempfile.mkdtemp(prefix="states-")
        self.addCleanup(shutil.rmtree, folder)
        self.root, self.answers = Path(folder) / "root", Path(folder) / "answers"
        self.answers.mkdir()
        self.file("/proc/uptime", f"{UPTIME}.50 1.0")
        self.file("/proc/sys/kernel/random/boot_id", "0123abcd-0000-0000-0000-000000000000")
        self.file("/proc/1/mounts", "/dev/sda1 / xfs rw 0 0\nnas:/home /home nfs4 rw 0 0")
        self.file("/proc/vmstat", "nr_free 1\noom_kill 0")
        self.answer("systemctl", unit("sshd.service"))
        self.answer("last", "reboot   system boot  5.14.0\nshutdown system down  5.14.0\n")

    def file(self, place, text):
        path = self.root / place.lstrip("/")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text + "\n", encoding="utf-8")
        return path

    def answer(self, program, text):
        (self.answers / program).write_text(text, encoding="utf-8")

    def look(self, remembered=None, patience=5.0):
        return states.look(states.Server(str(self.root), str(self.answers), patience), {} if remembered is None else remembered, NOW)[0]

    def told(self, name, **options):
        """The rows of one name, as (labels, value)."""
        rows = [re.fullmatch(name + r"\{(.*)\} (\S+)", line) for line in self.look(**options)]
        return [(dict(re.findall(r'(\w+)="((?:[^"\\]|\\.)*)"', row.group(1))), float(row.group(2))) for row in rows if row]

    def known(self, **options):
        return {labels["part"] for labels, _ in self.told("d_aquila_states_known", **options)}

    def services(self, **options):
        return {labels["unit"]: labels["state"] for labels, _ in self.told("d_aquila_states_service", **options)}

    def start(self):
        (labels, _), = self.told("d_aquila_states_start")
        return labels["clean"], labels["why"]

    def test_a_server_that_is_well(self):
        self.assertEqual((self.known(), self.services(), self.told("d_aquila_states_killed")), ({"services", "folders", "memory", "start", "driver"}, {}, []))
        self.assertEqual(self.told("d_aquila_states_start"), [({"boot": "0123abcd", "clean": "yes", "why": ""}, round(NOW - UPTIME - 0.5))])

    def test_it_says_which_program_it_is(self):
        """Also while the server has just started and it has nothing else to say."""
        for uptime in (UPTIME, 60):
            self.file("/proc/uptime", f"{uptime}.50 1.0")
            self.assertEqual(self.told("d_aquila_states_program"), [({"print": hashlib.sha256(SCRIPT.read_bytes()).hexdigest()[:12]}, 1.0)])

    def test_services_that_failed_or_were_switched_off(self):
        self.answer("systemctl", "\n\n".join([
            unit("sssd.service", "failed", (5, 9000)), unit("data.mount", "failed", Where="/data"), unit("backup.timer", "failed"),
            unit("munge.service", "inactive", (5, 9000)),
            # Started and ended again soon, does its work once, begins when somebody needs it, was never switched on, was never there.
            unit("dmesg.service", "inactive", (5, 6)), unit("setup.service", "inactive", (5, 9000), Type="oneshot"), unit("cups.service", "inactive", (5, 9000), TriggeredBy="cups.socket"),
            unit("tftp.service", "inactive", (5, 9000), UnitFileState="disabled"), unit("gone.service", "failed", LoadState="not-found"), unit("new.service", "inactive", (0, 0)),
            unit("user@1000.service", "failed"), unit("run-u12.service", "failed"), unit("session-4.scope", "failed"), unit("systemd-coredump@3-1.service", "failed"),
            unit("d-aquila-states.service", "failed"),
            unit("logrotate.service", "inactive", (0, 7), Type="oneshot", UnitFileState="static", TriggeredBy="logrotate.timer"),
        ]))
        self.assertEqual(self.services(), {"sssd.service": "failed", "data.mount": "failed", "backup.timer": "failed", "munge.service": "off"})
        (labels, since), = [row for row in self.told("d_aquila_states_service") if row[0]["unit"] == "sssd.service"]
        self.assertEqual((labels["about"], since), ("About sssd.service", round(NOW - UPTIME + 9000)))

    def test_it_asks_for_what_is_switched_off_as_well(self):
        """systemctl leaves out what is not running, unless somebody asks for all."""
        asked, server = [], states.Server(str(self.root), str(self.answers))
        ask = server.ask
        server.ask = lambda *command: (asked.append(command), ask(*command))[1]
        states.look(server, {}, NOW)
        command, = (words for words in asked if words[0] == "systemctl")
        self.assertIn("--all", command)

    def test_a_service_that_fails_again_and_again(self):
        def said(state, remembered=None, **about):
            self.answer("systemctl", unit("sshd.service", state, **about))
            return self.services(remembered=remembered).get("sshd.service", "")

        self.assertEqual(said("activating", SubState="auto-restart", Result="exit-code"), "failed")  # systemd waits for the next try, as it does for ever.
        self.assertEqual(said("activating", SubState="start", NRestarts=3), "failed")
        self.assertEqual(said("activating", SubState="auto-restart", NRestarts=3), "unsure")  # It ended well each time.
        self.assertEqual([said(state, SubState="start") for state in ("activating", "deactivating", "reloading")], ["unsure", "unsure", ""])
        # It runs right now. Whether it fell since the last look, only the number says.
        remembered = {}
        self.assertEqual([said("active", remembered, SubState="running", NRestarts=times) for times in (2, 2, 3, 3, 0, 1)], ["", "", "unsure", "", "", "unsure"])

    def test_what_a_timer_has_not_started_yet(self):
        """Nobody can say whether it would work, so what it did before the server started still counts."""
        self.answer("systemctl", "\n\n".join([unit(f"{name}.service", "inactive", ran, Type="oneshot", UnitFileState="static", TriggeredBy=by)
                                              for name, ran, by in (("backup", (0, 0), "backup.timer"), ("done", (0, 9), "done.timer"), ("cups", (0, 0), "cups.socket"))]))
        self.assertEqual(self.services(), {"backup.service": "unsure"})

    def test_what_failed_goes_before_what_nobody_can_tell(self):
        self.answer("systemctl", "\n\n".join([*(unit(f"a{number}.service", "activating") for number in range(states.MOST_SERVICES)), unit("sssd.service", "failed")]))
        self.assertEqual((len(self.services()), self.services()["sssd.service"]), (states.MOST_SERVICES, "failed"))

    def test_a_folder_of_the_list_is_told_once(self):
        self.file("/etc/fstab", "# a list\nUUID=1 / xfs defaults 0 0\nnas:/home /home nfs defaults,_netdev 0 0\nnas:/data /data nfs defaults 0 0 # big\nnas:/my\\040lab /my\\040lab nfs rw 0 0\n"
                  "UUID=2 none swap sw 0 0\nnas:/old /old nfs noauto 0 0\n/data/x /x none bind 0 0\nnas:/a /auto nfs x-systemd.automount 0 0\nnonsense")
        self.answer("systemctl", unit("data.mount", "failed", Where="/data"))
        self.assertEqual(self.services(), {})
        self.assertEqual({labels["folder"]: there for labels, there in self.told("d_aquila_states_folder")}, {"/": 1, "/home": 1, "/data": 0, "/my lab": 0})

    def test_programs_that_the_kernel_killed(self):
        self.file("/proc/vmstat", "oom_kill 7")
        since = UPTIME - 600
        self.answer("dmesg", "[    0.000000] Linux version\n" + killed(UPTIME - 3 * HOUR, "old", 1) + killed(since - 60, "python3", 2) + killed(since, "python3", 3)
                    + killed(since, "solver", 4, "/system.slice/slurmstepd.scope/job_12/step_0", "CONSTRAINT_MEMCG", "Memory cgroup out of memory: ")
                    + killed(since, "mysqld", 5, "/system.slice/mariadb.service") + killed(since, "web", 6, "/system.slice/docker-0a.scope", "CONSTRAINT_MEMCG", "Memory cgroup out of memory: ")
                    + f"[{since:.6f}] Out of memory: Killed process 7 (Web Content) total-vm:1kB")
        found = {(labels["program"], labels["of"], labels["unit"], labels["limit"]) for labels, _ in self.told("d_aquila_states_killed")}
        self.assertEqual(found, {("python3", "person", "", "server"), ("solver", "job", "", "own"), ("mysqld", "service", "mariadb.service", "server"), ("web", "container", "", "own"), ("Web Content", "", "", "server")})
        self.assertEqual([times for labels, times in self.told("d_aquila_states_kills") if labels["program"] == "python3"], [2])
        self.assertEqual({when for labels, when in self.told("d_aquila_states_killed") if labels["program"] == "python3"}, {round(NOW - 600 - 0.5)})

    def test_slurm_itself_is_no_job(self):
        for group, whose in (("/system.slice/slurmctld.service", ("service", "slurmctld.service")), ("/system.slice/slurmdbd.service", ("service", "slurmdbd.service")),
                             ("/system.slice/slurmd.service", ("job", "")), ("/system.slice/slurmstepd.scope/job_12/step_0/user/task_0", ("job", ""))):
            self.assertEqual(states.whose(group), whose, group)

    def test_how_the_last_start_came(self):
        self.assertEqual(self.start(), ("yes", ""))
        self.answer("last", "reboot   system boot  5.14.0\nreboot   system boot  5.14.0\nshutdown system down\n")
        self.assertEqual(self.start(), ("no", ""))
        self.answer("journalctl", "one line\nKernel panic - not syncing: Fatal exception\n")
        self.assertEqual(self.start(), ("no", "crash"))
        self.answer("journalctl", "thermal thermal_zone0: critical temperature reached, shutting down\n")
        self.assertEqual(self.start(), ("no", "heat"))
        # The list was not kept over the start, but the log was.
        self.answer("last", "")
        for text, clean in (("a line\n", "no"), ("systemd[1]: Reached target System Reboot.\n", "yes"), ("systemd-journald[9]: Journal stopped\n", "yes"), ("", "unknown")):
            self.answer("journalctl", text)
            self.assertEqual(self.start(), (clean, ""), text)

    def test_what_kdump_kept(self):
        self.answer("last", "reboot system boot\nreboot system boot\n")
        dump = self.root / "var/crash/127.0.0.1-2026-12-22-03:04:05"
        dump.mkdir(parents=True)
        os.utime(str(dump), (NOW - 40 * DAY,) * 2)
        self.assertEqual(self.start(), ("no", ""))  # That was long before.
        os.utime(str(dump), (NOW - UPTIME - 100,) * 2)
        self.assertEqual(self.start(), ("no", "crash"))

    def test_the_start_is_looked_up_once(self):
        remembered = {}
        self.look(remembered)
        self.answer("last", "reboot system boot\nreboot system boot\n")
        self.assertIn('clean="yes"', "".join(self.look(remembered)))
        self.file("/proc/sys/kernel/random/boot_id", "4567abcd-0")
        self.assertIn('clean="no"', "".join(self.look(remembered)))

    def test_what_nobody_can_tell_is_left_out(self):
        for program in ("systemctl", "last"):
            (self.answers / program).unlink()
        self.file("/proc/vmstat", "oom_kill 1")
        (self.root / "proc/1/mounts").unlink()
        self.assertEqual((self.known(), self.start()), ({"start", "driver"}, ("unknown", "")))
        remembered = {}
        self.look(remembered)
        (self.root / "memory").write_text(json.dumps(remembered), encoding="utf-8")
        self.assertEqual(states.recall(str(self.root / "memory")), remembered)  # Without systemd it does not ask again either.
        self.file("/proc/uptime", "100.0 1.0")
        self.assertEqual([line for line in self.look() if "_program{" not in line], [f"d_aquila_states_read_seconds {NOW}"])  # It has just started.

    def library(self, version, folder="/usr/lib/x86_64-linux-gnu", link=True):
        self.file(f"{folder}/libnvidia-ml.so.{version}", "")
        place = self.root / folder.lstrip("/") / "libnvidia-ml.so.1"
        if link:
            place.unlink(missing_ok=True)
            place.symlink_to(f"libnvidia-ml.so.{version}")

    def test_a_driver_that_was_changed_without_a_restart(self):
        driver = lambda: ("driver" in self.known(), [labels for labels, _ in self.told("d_aquila_states_driver")])  # noqa: E731
        self.assertEqual(driver(), (True, []))
        self.library("570.86.15")
        self.assertEqual(driver(), (False, []), "it is not loaded, so nobody can compare")
        self.file("/sys/module/nvidia/version", "570.86.15\n")
        self.assertEqual(driver(), (True, []))
        self.library("570.133.07")
        self.assertEqual(driver(), (True, [{"loaded": "570.86.15", "installed": "570.133.07"}]))
        # What was left behind beside the link counts for nothing, and one that fits anywhere is enough.
        self.library("580.65.06", link=False)
        self.assertEqual(driver()[1][0]["installed"], "570.133.07")
        self.library("570.86.15", "/usr/lib64")
        self.assertEqual(driver(), (True, []))
        (self.root / "sys/module/nvidia/version").unlink()
        for words in ("NVRM version: NVIDIA UNIX x86_64 Kernel Module  535.104.05  Sat Aug 19 01:15:15 UTC 2023\nGCC version:  gcc version 11.4.1\n",
                      "NVRM version: NVIDIA UNIX Open Kernel Module for x86_64  535.104.05  Release Build  (dvs-builder@U22)\n"):
            self.file("/proc/driver/nvidia/version", words)
            self.assertEqual(driver()[1][0]["loaded"], "535.104.05")

    def test_a_newer_kernel(self):
        def kernels(runs, *installed, root="xfs", image="/boot/vmlinuz-{}"):
            for name in ("boot", "lib"):
                shutil.rmtree(self.root / name, ignore_errors=True)
            self.file("/proc/1/mounts", f"rootfs / rootfs rw 0 0\n/dev/sda1 / {root} rw 0 0")
            self.file("/proc/sys/kernel/osrelease", runs + "\n")
            for version, days in installed:
                self.file(image.format(version), "")
                self.file(f"/lib/modules/{version}/modules.dep", "")
                os.utime(self.root / "lib/modules" / version / "modules.dep", (NOW - days * DAY,) * 2)
            return [labels["version"] for labels, _ in self.told("d_aquila_states_kernel")] if "kernel" in self.known() else None

        old, new = "5.14.0-503.el9_5.x86_64", "5.14.0-570.12.1.el9_6.x86_64"
        self.assertEqual(kernels(old, (old, 90), ("5.14.0-570.el9_6.x86_64", 1), (new, 1)), [new])
        self.assertEqual(kernels("6.8.0-45-generic", ("6.8.0-45-generic", 90), ("6.8.0-101-generic", 1), ("6.8.0-200-lowlatency", 1)), ["6.8.0-101-generic"])
        self.assertEqual(kernels(old, (old, 90), (new, 1), image="/lib/modules/{}/vmlinuz"), [new])
        # It was there before the last start, so somebody chose the older one. And one without its image cannot start.
        self.assertEqual(kernels(old, (old, 90), (new, 3)), [])
        self.assertEqual(kernels(new, (new, 90), (old, 1), (new + "+debug", 1), ("0-rescue-0123456789abcdef", 1)), [])
        self.assertEqual(kernels(old, (new, 1), image="/srv/{}"), [])
        self.assertIsNone(kernels(old, (new, 1), root="tmpfs"))
        self.file("/warewulf/config", "")
        self.assertIsNone(kernels(old, (new, 1)))

    def test_a_program_that_hangs_holds_up_nobody(self):
        (self.answers / "systemctl").unlink()
        os.mkfifo(str(self.answers / "systemctl"))
        began = time.monotonic()
        self.assertEqual(self.known(patience=0.3), {"folders", "memory", "start", "driver"})
        self.assertLess(time.monotonic() - began, 10)

    def test_an_odd_answer_hides_only_its_own_part(self):
        odd = states.folders
        states.folders = lambda *_: 1 / 0
        self.addCleanup(setattr, states, "folders", odd)
        said = io.StringIO()
        with contextlib.redirect_stderr(said):
            self.assertEqual(self.known(), {"services", "memory", "start", "driver"})
        self.assertIn("no answer about folders", said.getvalue())

    def test_the_files(self):
        out, memory = self.answers.parent / "out.prom", self.answers.parent / "memory.json"
        for name in (out, memory):  # Somebody else can write into the folder of node_exporter.
            Path(f"{name}.new").symlink_to(self.root / "proc/vmstat")
        self.answer("systemctl", unit('odd"\\.service', "failed", Description="Sign \x07 of \\ and \""))
        done = subprocess.run([sys.executable, "-I", str(SCRIPT), "--out", str(out), "--memory", str(memory), "--root", str(self.root), "--commands", str(self.answers)],
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
        self.assertEqual((done.returncode, done.stdout, done.stderr), (0, b"", b""))
        text = out.read_text(encoding="utf-8")
        for line in text.splitlines():
            self.assertRegex(line, r'^[a-z_]+(\{([a-z]+="([^"\\\n]|\\[\\"n])*",?)+\})? -?[\d.]+$')
        names = [re.match(r"\w+", line).group() for line in text.splitlines()]
        self.assertEqual(names, sorted(names))
        self.assertEqual((out.stat().st_mode & 0o777, memory.stat().st_mode & 0o777), (0o644, 0o600))
        self.assertEqual(json.loads(memory.read_text(encoding="utf-8"))["start"], {"clean": "yes", "why": ""})
        self.assertIn("oom_kill 0", (self.root / "proc/vmstat").read_text(encoding="utf-8"))

    def test_an_old_python_understands_it(self):
        ast.parse(SCRIPT.read_text(encoding="utf-8"), feature_version=(3, 6))


if __name__ == "__main__":
    unittest.main()
