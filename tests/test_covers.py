"""What the container sees of the server below /run, /proc, /sys and /dev: little, and each thing by its name. No container is needed."""

from __future__ import annotations

import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from backend import d_aquila
from tests.test_installer import Parts


ROOT = Path(__file__).resolve().parents[1]
SHARED = "docker-compose.server.yml"
INSTALLATIONS = {"full": ["docker-compose.yml"], "monitor": ["docker-compose.monitor.yml", "docker-compose.faillock.yml"]}
WHOLE = ("/run", "/proc", "/sys", "/dev")


def listed(name: str, what: str) -> list[str]:
    """The entries of a list in a compose file, as they are where nobody has set anything."""
    service = (ROOT / name).read_text(encoding="utf-8").split("\n  d-aquila:\n")[1].split("\nvolumes:")[0]
    found = re.search(rf"^    {what}:\n((?:      .*(?:\n|$))+)", service, re.M)
    return [re.sub(r"\$\{\w+:-([^}]*)\}", r"\1", entry) for entry in re.findall(r"^      - (.+)$", found[1] if found else "", re.M)]


def mounts(installation: str) -> dict[str, tuple[str, str]]:
    """{place in the container: (what of the server is there, how)}. Nothing of the server where the place is an empty folder."""
    found = {place: ("", how) for place, how in (entry.split(":", 1) for entry in listed(SHARED, "tmpfs"))}
    for name in (SHARED, *INSTALLATIONS[installation]):
        for source, place, *how in (entry.split(":") for entry in listed(name, "volumes")):
            found[place] = source, "".join(how)
    return found


class Covers(unittest.TestCase):
    def test_both_installations_take_them_over(self):
        for name in ("docker-compose.yml", "docker-compose.monitor.yml"):
            self.assertIn(f"\n  d-aquila:\n    extends:\n      file: {SHARED}\n      service: d-aquila\n", (ROOT / name).read_text(encoding="utf-8"))

    def test_an_empty_folder_lies_over_each_of_the_four(self):
        for installation in INSTALLATIONS:
            seen = mounts(installation)
            self.assertEqual(seen["/host"], ("/", "ro"))
            for place in WHOLE:
                source, how = seen[f"/host{place}"]
                self.assertEqual(source, "", place)
                self.assertRegex(how, r"^size=\d+m,mode=755$")  # Small, and nobody but root puts anything there.
            self.assertFalse({source for source, _ in seen.values()} & {*WHOLE, "/var/run"}, installation)

    def test_only_this_is_in_there(self):
        shown = {
            "/sys/class": "ro", "/sys/devices": "ro", "/run/log": "ro", "/run/munge": "ro", "/run/systemd/journal/dev-log": "", "/run/faillock": "",
            **{f"/dev/{name}": "" for name in ("null", "zero", "full", "random", "urandom")},
        }
        for installation in INSTALLATIONS:
            seen = {source: (place, how) for place, (source, how) in mounts(installation).items() if source and re.match(r"/host/(run|proc|sys|dev)/", place)}
            self.assertEqual({source: how for source, (_, how) in seen.items()}, shown, installation)
            self.assertEqual({source: place for source, (place, _) in seen.items() if place != f"/host{source}"}, {"/run/systemd/journal/dev-log": "/host/dev/log"})
            elsewhere = {place: source for place, (source, _) in mounts(installation).items() if re.match(r"/(var/)?(run|proc|sys|dev)\b", source) and not place.startswith("/host")}
            # The Slurm commands in the container ask munge as well.
            self.assertEqual(elsewhere, {} if installation == "monitor" else {"/run/munge": "/run/munge", "/var/run/munge": "/var/run/munge"})

    @unittest.skipUnless(os.path.isdir("/run/systemd/system"), "needs a server with systemd")
    def test_every_server_has_what_is_named(self):
        """Docker makes what is missing, and below /proc and /sys it cannot. Then D-aquila would not start."""
        for source, *_ in (entry.split(":") for entry in listed(SHARED, "volumes")):
            if source != "/run/munge":
                self.assertTrue(os.path.exists(source), source)

    @unittest.skipUnless(shutil.which("unshare") and hasattr(os, "geteuid") and os.geteuid() == 0, "needs Linux, and to be root")
    def test_no_door_of_the_server_can_be_reached(self):
        """Everything is mounted here in the order in which Docker does it, in a view of its own that is gone with the test."""
        if subprocess.run(["unshare", "-m", "true"], capture_output=True).returncode:
            self.skipTest("this server lets nobody have a view of his own")
        look = f'''look() {{ {sys.executable} - "$1/run/$2/door" <<'X' || true
import socket, sys
try:
    socket.socket(socket.AF_UNIX).connect(sys.argv[1])
    print("came in")
except OSError as exc:
    print(type(exc).__name__)
X
}}'''
        for installation in INSTALLATIONS:
            steps = [look, "set -eu", "mount --make-rprivate /", 'mount --rbind / "$1"', 'mount -o remount,ro,bind "$1"', 'look "$1" "$2"']
            for place, (source, how) in sorted(mounts(installation).items(), key=lambda one: one[0].count("/")):
                there = f'"$1{place.removeprefix("/host")}"'
                if not re.match(r"/host/(run|proc|sys|dev)\b", place):
                    continue
                if not source:
                    steps.append(f"mkdir -p {there}; mount -t tmpfs -o {how} tmpfs {there}")
                elif os.path.exists(source):
                    steps.append(f"mkdir -p {there if os.path.isdir(source) else f'$(dirname {there}); : > {there}'}; mount --rbind {source} {there}")
                    steps += [f"mount -o remount,ro,bind {there}"] if how == "ro" else []
            steps += ['look "$1" "$2"', 'echo gone > "$1/dev/null"', 'ls "$1/proc" "$1/run" | grep -v :']
            with tempfile.TemporaryDirectory() as view, tempfile.TemporaryDirectory(dir="/run", prefix="d-aquila-test-") as folder, socket.socket(socket.AF_UNIX) as door:
                door.bind(f"{folder}/door")
                door.listen()
                done = subprocess.run(["unshare", "-m", "bash", "-s", "--", view, os.path.basename(folder)], input="\n".join(steps), capture_output=True, encoding="utf-8", timeout=60)
            before, after, *left = done.stdout.splitlines()
            self.assertEqual((before, after, done.stderr), ("came in", "FileNotFoundError", ""), installation)
            self.assertLessEqual(set(left), {"", "faillock", "log", "munge"})


class Installer(Parts):
    """What this server has besides, the installer adds by its name."""

    # What there is on this made-up server.
    THERE = 'is_there() { case " ${THERE:-} " in *" $1 "*) ;; *) return 1 ;; esac; }\n'

    def shown(self, there: str = "", before: str = "", **settings: str) -> tuple[str, list[str]]:
        """(what the settings remember, what is added to the file)"""
        said = self.run_part(self.THERE + '''D_AQUILA_RUN_DIRS="$(run_dirs)"; echo "$D_AQUILA_RUN_DIRS"; cp "$REAL" "$INSTALL_DIR/docker-compose.server.yml"; see_server
tail -n "+$(($(wc -l < "$REAL") + 1))" "$INSTALL_DIR/docker-compose.server.yml"''', before=before, THERE=there, REAL=str(ROOT / SHARED), **settings)
        remembered, *lines = said.splitlines()
        self.assertTrue(all(re.fullmatch(r"      - /\S+:/host/\S+:ro  # on this server", line) for line in lines), lines)
        return remembered, [line.split()[1] for line in lines]

    def test_most_servers_need_nothing_else(self):
        self.assertEqual(self.shown(), ("", []))
        # With munge and files of its own, Slurm uses these for itself. They would be made anew at every restart of the controller.
        self.assertEqual(self.shown("/run/slurm /run/slurmctld /run/slurmdbd /run/munge /run/samba /etc/slurm/slurm.conf"), ("", []))

    def test_the_names_of_services_for_the_log(self):
        [folder] = [folder for folder in d_aquila.SERVICE_FOLDERS if folder.startswith("/run/")]
        self.assertEqual(self.shown(folder), ("", [f"{folder}:/host{folder}:ro"]))

    def test_slurm_without_munge_or_without_files(self):
        self.assertEqual(self.shown("/run/slurm/conf"), ("/run/slurm", ["/run/slurm:/host/run/slurm:ro"]))
        self.assertEqual(self.shown("/run/slurmctld/sack.socket /run/slurm/sack.socket")[1], ["/run/slurm:/host/run/slurm:ro", "/run/slurmctld:/host/run/slurmctld:ro"])

    def test_logins_through_nslcd_and_winbind(self):
        names, lines = self.shown("/run/nslcd /run/samba/winbindd")
        self.assertEqual((names, lines), ("/run/nslcd,/run/samba/winbindd", ["/run/nslcd:/host/run/nslcd:ro", "/run/samba/winbindd:/host/run/samba/winbindd:ro"]))
        # The service is switched off while D-aquila is updated. It still works afterwards.
        self.assertEqual(self.shown(before=f"D_AQUILA_RUN_DIRS='{names}'\n"), (names, lines))

    def test_somebody_names_others(self):
        self.assertEqual(self.shown("/run/nslcd", before="D_AQUILA_RUN_DIRS='/run/wrong'\n", D_AQUILA_RUN_DIRS="/run/theirs"), ("/run/nslcd,/run/theirs", ["/run/nslcd:/host/run/nslcd:ro", "/run/theirs:/host/run/theirs:ro"]))
        self.assertEqual(self.shown(D_AQUILA_RUN_DIRS="/run/munge,/run/log")[1], [])  # Docker Compose refuses a file that names something twice.
        for wrong in ("/run", "/run/", "/etc/shadow", "/run/../etc", "/run/a/../../etc", "/run/.", "/run/a b", "/run/a:/b", "/run/a,", "run/a"):
            self.assertIn("must name folders below /run", self.run_part("check_settings", fails=True, D_AQUILA_RUN_DIRS=wrong), wrong)
        self.assertIn("There is no folder /run/d-aquila-has-none", self.run_part("check_settings", fails=True, D_AQUILA_RUN_DIRS="/run/lock,/run/d-aquila-has-none"))
        self.run_part(f'REPO_ROOT="{ROOT}"; check_settings', D_AQUILA_RUN_DIRS="/run/lock")

    def test_the_numbers_of_lustre(self):
        whole = ["/proc/fs:/host/proc/fs:ro", "/sys/fs:/host/sys/fs:ro", "/sys/kernel/debug:/host/sys/kernel/debug:ro"]
        self.assertEqual(self.shown("/usr/sbin/lctl /proc/fs /sys/fs /sys/kernel/debug"), ("", whole))
        self.assertEqual(self.shown("/usr/bin/lctl /proc/fs /sys/fs"), ("", whole[:2]))  # Docker could not make the third one, and D-aquila would not start.
        self.assertEqual(self.shown("/proc/fs /sys/fs /sys/kernel/debug"), ("", []))

    def test_nothing_piles_up_where_the_installation_is_what_git_brought(self):
        """The file is not new then. What is gone in the meantime must not stay in it, or D-aquila would not start."""
        said = self.run_part(self.THERE + '''file="$INSTALL_DIR/docker-compose.server.yml"; cp "$REAL" "$file"; D_AQUILA_RUN_DIRS=/run/nslcd; see_server; cp "$file" "$INSTALL_DIR/first"; see_server
cmp "$file" "$INSTALL_DIR/first" && ! cmp -s "$file" "$REAL" && echo once; THERE=/proc/fs D_AQUILA_RUN_DIRS=; see_server; cmp "$file" "$REAL" && echo as it came''',
                             THERE="/usr/sbin/lctl /proc/fs /sys/kernel/debug", REAL=str(ROOT / SHARED))
        self.assertEqual(said, "once\nas it came\n")

    def test_an_update_writes_it_down(self):
        said = self.run_part(self.THERE + 'MODE=monitor; COLLECT=false; write_env; grep RUN_DIRS "$INSTALL_DIR/.env"; run_dirs() { :; }; D_AQUILA_RUN_DIRS=; write_env; grep RUN_DIRS "$INSTALL_DIR/.env" || echo none',
                             before="D_AQUILA_MODE=monitor\n", THERE="/run/nslcd")
        self.assertEqual(said.splitlines(), ["D_AQUILA_RUN_DIRS='/run/nslcd'", "none"])
        steps = re.search(r"^main\(\) \{\n(.+?)^\}", (ROOT / "scripts/install.sh").read_text(encoding="utf-8"), re.M | re.S)[1].split()
        self.assertLess(steps.index("install_files"), steps.index("write_env"))
        self.assertEqual(steps[steps.index("write_env") + 1], "see_server")


if __name__ == "__main__":
    unittest.main()
