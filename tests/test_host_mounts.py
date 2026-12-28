"""Checks of the autofs watcher and the login helper that need no autofs. They need Linux, but not root."""

import errno
import os
import signal
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend import accounts, host_mounts  # noqa: E402

# Lines of /proc/self/mountinfo, as a container shows them.
ROOT = "920 900 8:32 / /host ro,relatime master:1 - ext4 /dev/sdc rw"
NFS = "990 986 0:140 / /host/home/hana rw,relatime master:460 - nfs4 files:/home/hana rw,vers=4.2"
OTHER = "930 920 0:50 / /host/net rw,relatime master:30 - autofs -hosts rw,fd=9,indirect"


def autofs(number, parent, device, folder="/host/home"):
    return f"{number} {parent} {device} / {folder} rw,relatime master:443 - autofs /etc/auto.home rw,fd=8,indirect"


def outdated(*lines):
    return host_mounts.outdated_autofs("\n".join(lines), "/host")


class Watching(unittest.TestCase):
    def watch(self, *answers):
        """Run the watcher over these answers. Returns whether it asked for a restart."""
        answers = list(answers)

        def read():
            if not answers:
                raise StopIteration
            return answers.pop(0)

        with mock.patch.object(host_mounts, "_read", read), \
                mock.patch.object(host_mounts.time, "sleep", lambda _: None), \
                mock.patch.object(host_mounts.log, "warning"), \
                mock.patch.object(host_mounts.os, "kill") as kill:
            try:
                host_mounts._watch("/host")
            except StopIteration:
                pass
        if kill.called:
            kill.assert_called_once_with(os.getpid(), signal.SIGTERM)
        return kill.called


class OutdatedAutofs(Watching):
    def test_normal_containers(self):
        self.assertEqual(outdated(ROOT, OTHER), set())
        self.assertEqual(outdated(ROOT, autofs(971, 920, "0:128"), autofs(986, 971, "0:128"), NFS, OTHER), set())
        self.assertEqual(outdated(), set())

    def test_autofs_was_restarted(self):
        self.assertEqual(outdated(ROOT, autofs(986, 753, "0:128"), autofs(753, 920, "0:127"), OTHER), {("/host/home", "0:127")})
        self.assertEqual(outdated(autofs(753, 920, "0:127"), autofs(986, 753, "0:128")), {("/host/home", "0:127")})

    def test_autofs_is_stopped(self):
        self.assertEqual(outdated(ROOT, autofs(986, 920, "0:128")), set())

    def test_places_outside_the_server_do_not_count(self):
        self.assertEqual(outdated(autofs(753, 1, "0:127", "/home"), autofs(986, 753, "0:128", "/home")), set())

    def test_restarts(self):
        fresh = "\n".join([autofs(971, 920, "0:128"), autofs(986, 971, "0:128")])
        gone = "\n".join([autofs(753, 920, "0:127"), autofs(986, 753, "0:128")])
        back = "\n".join([autofs(971, 920, "0:127"), autofs(986, 971, "0:127")])
        again = "\n".join([autofs(753, 920, "0:128"), autofs(986, 753, "0:127")])
        with tempfile.TemporaryDirectory() as folder, \
                mock.patch.object(host_mounts, "RECORD", Path(folder, "record")):
            self.assertFalse(self.watch(fresh, fresh, fresh))
            self.assertTrue(self.watch(fresh, fresh, gone))
            self.assertFalse(self.watch(gone, gone, gone), "a restart that did not help must not be repeated")
            self.assertFalse(self.watch(back, back))
            self.assertTrue(self.watch(back, back, again), "numbers of devices are used again")
            self.assertFalse(self.watch(fresh, fresh))
            self.assertTrue(self.watch(fresh, gone))
        with tempfile.TemporaryDirectory() as folder, \
                mock.patch.object(host_mounts, "RECORD", Path(folder, "record")):
            self.assertTrue(self.watch(gone, gone), "autofs restarted while D-aquila was starting")

    def test_a_disk_without_room_only_delays_the_restart(self):
        """The watcher ended for good then, and every home folder stayed away until somebody restarted D-aquila."""
        fresh = "\n".join([autofs(971, 920, "0:128"), autofs(986, 971, "0:128")])
        gone = "\n".join([autofs(753, 920, "0:127"), autofs(986, 753, "0:128")])
        written = mock.Mock(side_effect=[OSError(errno.ENOSPC, "No space left on device"), OSError(errno.ENOSPC, "No space left on device"), None])
        with mock.patch.object(host_mounts, "RECORD", mock.Mock(read_text=mock.Mock(side_effect=FileNotFoundError), write_text=written)):
            self.assertTrue(self.watch(fresh, gone, gone, gone))
        self.assertEqual(written.call_count, 3)


# /run of the server, the empty folder over it, and the folder of munge in there. See docker-compose.server.yml.
RUN = "1123 920 0:110 / /host/run ro,nosuid,nodev master:200 - tmpfs tmpfs rw,mode=755"
COVER = "1161 1123 0:158 / /host/run rw,nosuid,nodev,noexec,relatime - tmpfs tmpfs rw,size=1024k,mode=755"


def shown(folder="/munge", parent=1161, place="/host/run/munge"):
    return f"1170 {parent} 0:110 {folder} {place} ro,nosuid,nodev - tmpfs tmpfs rw,mode=755"


class FoldersOfServices(Watching):
    """A service that starts again makes its folder below /run anew, and the container still sees the old one."""

    GONE = "\n".join([ROOT, RUN, COVER, shown("/munge//deleted")])
    THERE = "\n".join([ROOT, RUN, COVER, shown()])

    def test_what_was_thrown_away_is_noticed(self):
        self.assertEqual(host_mounts.made_anew(self.GONE, "/host"), {"/run/munge"})
        self.assertEqual(host_mounts.made_anew(self.THERE, "/host"), set())
        self.assertEqual(host_mounts.made_anew("\n".join([RUN, COVER, shown("/slurm//deleted", place="/host/run/slurm"), shown("/samba/winbindd")]), "/host"), {"/run/slurm"})
        self.assertEqual(host_mounts.made_anew("", "/host"), set())

    def test_what_the_server_itself_has_mounted_like_that_stays_its_own_affair(self):
        """D-aquila would start again and again for nothing."""
        self.assertEqual(host_mounts.made_anew("\n".join([ROOT, RUN, COVER, shown("/x//deleted", parent=1123, place="/host/run/x"), shown()]), "/host"), set())
        self.assertEqual(host_mounts.made_anew("\n".join([ROOT, RUN, shown("/munge//deleted", parent=1123)]), "/host"), set())
        self.assertEqual(host_mounts.made_anew("\n".join([ROOT, COVER, shown("/munge//deleted", place="/run/munge", parent=1)]), "/host"), set())

    def test_restarts(self):
        gone, there = self.GONE, self.THERE
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(host_mounts, "RECORD", Path(folder, "record")), \
                mock.patch.object(host_mounts, "RESTARTS", Path(folder, "restarts")), mock.patch.object(host_mounts.time, "time") as clock:
            clock.return_value = 1_800_000_000.0
            self.assertFalse(self.watch(there, gone, gone, there, gone, gone), "a service that starts again needs a moment")
            self.assertTrue(self.watch(there, gone, gone, gone))
            clock.return_value += 30
            self.assertTrue(self.watch(there, there, gone, gone, gone), "somebody starts munge a second time")
            for minutes in (2, 6, 12, 20):  # The pauses grow, so that a service that comes and goes does not take D-aquila with it.
                clock.return_value += minutes * 60 - 1
                self.assertFalse(self.watch(*[gone] * 9), minutes)
                clock.return_value += 1
                self.assertTrue(self.watch(*[gone] * 9), minutes)
            clock.return_value += 3600
            self.assertTrue(self.watch(*[gone] * 9))
            Path(folder, "restarts").write_text("not a time", encoding="utf-8")
            self.assertTrue(self.watch(*[gone] * 9))

    def test_a_disk_without_room_only_delays_the_restart(self):
        written = mock.Mock(side_effect=[OSError(errno.ENOSPC, "No space left on device"), OSError(errno.ENOSPC, "No space left on device"), None])
        with mock.patch.object(host_mounts, "RESTARTS", mock.Mock(read_text=mock.Mock(side_effect=FileNotFoundError), write_text=written)), \
                mock.patch.object(host_mounts, "RECORD", Path("/nowhere")):
            self.assertTrue(self.watch(*[self.GONE] * 9))
        self.assertEqual(written.call_count, 3)


class NameServers(unittest.TestCase):
    """The programs of the server read its /etc/resolv.conf, and that is often a link into the folder that is covered."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root, self.own = Path(folder.name, "host"), Path(folder.name, "resolv.conf")
        (self.root / "etc").mkdir(parents=True)
        (self.root / "run").mkdir()
        self.own.write_text("nameserver 192.0.2.53\n", encoding="utf-8")

    def brought(self, link, covered=True):
        """What the programs of the server find there afterwards."""
        path = self.root / "etc/resolv.conf"
        path.unlink(missing_ok=True)
        path.symlink_to(link)
        seen = "\n".join([ROOT, RUN, *[COVER] * covered]).replace("/host", str(self.root))
        with mock.patch.object(host_mounts, "NAME_SERVERS", self.own), mock.patch.object(host_mounts, "_read", lambda: seen):
            host_mounts.bring_name_servers(str(self.root))
        place = Path(str(self.root) + host_mounts.leads_to(str(self.root), "/etc/resolv.conf"))
        return place.relative_to(self.root).as_posix(), place.read_text(encoding="utf-8") if place.is_file() else None

    def test_it_is_brought_to_where_the_link_leads(self):
        words = self.own.read_text(encoding="utf-8")
        self.assertEqual(self.brought("../run/systemd/resolve/stub-resolv.conf"), ("run/systemd/resolve/stub-resolv.conf", words))
        self.assertEqual(self.brought("/run/NetworkManager/resolv.conf"), ("run/NetworkManager/resolv.conf", words))
        (self.root / "etc/resolvconf").mkdir()
        (self.root / "etc/resolvconf/run").symlink_to("/run/resolvconf")
        self.assertEqual(self.brought("resolvconf/run/resolv.conf"), ("run/resolvconf/resolv.conf", words))
        (self.root / "var").mkdir()
        (self.root / "var/run").symlink_to("../run")
        self.assertEqual(self.brought("/var/run/other/resolv.conf"), ("run/other/resolv.conf", words))

    def test_nothing_is_written_on_the_server_itself(self):
        self.assertEqual(self.brought("../run/systemd/resolve/stub-resolv.conf", covered=False), ("run/systemd/resolve/stub-resolv.conf", None))
        self.assertEqual(self.brought("/mnt/resolv.conf"), ("mnt/resolv.conf", None))
        self.assertEqual(list((self.root / "run").iterdir()), [])
        (self.root / "run/theirs").write_text("nameserver 192.0.2.1\n", encoding="utf-8")
        self.assertEqual(self.brought("/run/theirs"), ("run/theirs", "nameserver 192.0.2.1\n"))

    def test_links_in_a_circle_and_no_file_at_all(self):
        self.assertEqual(self.brought("resolv.conf")[1], None)
        self.assertEqual(host_mounts.leads_to(str(self.root), "/etc/../../../etc//./hosts"), "/etc/hosts")
        self.own.unlink()
        with self.assertLogs(host_mounts.log, "WARNING"):
            self.assertEqual(self.brought("/run/a/b"), ("run/a/b", None))


class SlowHomeFolder(unittest.TestCase):
    def run_helper(self, script):
        with tempfile.NamedTemporaryFile("w", suffix=".py") as helper:
            helper.write("import os, signal, sys\n" + script)
            helper.flush()
            with mock.patch.object(accounts, "LOGIN_HELPER", Path(helper.name)), \
                    mock.patch.object(accounts, "host_root", lambda: ""):
                return accounts._run_login_helper(sys.executable, {"op": "login"}, 10)["result"]

    def test_the_answer_counts_when_the_home_folder_takes_too_long(self):
        answer = 'print(\'{"result": "ok"}\'); sys.stdout.flush()\n'
        self.assertEqual(self.run_helper(answer + "os.kill(os.getpid(), signal.SIGALRM)"), "ok")
        self.assertEqual(self.run_helper(answer + "os.kill(os.getpid(), signal.SIGKILL)"), "error")
        self.assertEqual(self.run_helper("os.kill(os.getpid(), signal.SIGALRM)"), "error")


if __name__ == "__main__":
    unittest.main()
