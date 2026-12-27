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


class OutdatedAutofs(unittest.TestCase):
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
