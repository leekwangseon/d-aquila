"""Checks that the disks of a server are found wherever they are mounted, each once, and that a dead one holds up none of the others."""

import errno
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend import alerts, d_aquila, spaces  # noqa: E402

GB, LIMITS = 1 << 30, alerts.Limits()
# How a container with the server at /host sees it: a system disk, one for data with a space in its name, homes, a scratch that all share, and much that is no disk.
SEEN = r"""
700 600 0:99 / / rw - overlay overlay rw
701 700 0:100 / /proc rw - proc proc rw
702 700 253:0 /srv/d-aquila/generated /app/generated rw - xfs /dev/mapper/rl-root rw
920 700 253:0 / /host ro,relatime master:208 - xfs /dev/mapper/rl-root rw,attr2
921 920 8:2 / /host/boot ro - xfs /dev/sda2 rw
922 920 8:1 / /host/boot/efi ro - vfat /dev/sda1 rw
923 920 0:24 / /host/sys ro - sysfs sysfs rw
924 920 0:30 / /host/run ro - tmpfs tmpfs rw,size=1000k
925 924 0:31 / /host/run/user/1000 ro - tmpfs tmpfs rw
926 920 8:17 / /host/raid/my\040data ro - ext4 /dev/sdb1 rw
927 920 0:50 / /host/home ro master:300 - autofs /etc/auto.home rw,fd=6,indirect
928 927 0:51 /alice /host/home/alice rw - nfs4 nas01:/export/home/alice rw,hard
929 927 0:52 /bob /host/home/bob rw - nfs4 nas01:/export/home/bob rw,hard
930 920 0:53 / /host/scratch ro - beegfs beegfs_nodev rw
931 920 0:54 / /host/lustre ro - lustre 10.0.0.1@o2ib:/lustre rw
932 920 0:55 / /host/var/lib/docker/overlay2/x/merged ro - overlay overlay rw
933 920 253:0 /var/lib/containers /host/var/lib/containers/storage ro - xfs /dev/mapper/rl-root rw
934 920 0:60 / /host/snap/core/1 ro - squashfs /dev/loop0 ro
935 920 0:61 / /host/apps ro - autofs systemd-1 rw,direct
936 935 0:62 / /host/apps ro - nfs4 nas02:/apps rw
937 920 0:63 / /host/home/alice/remote rw - fuse.sshfs alice@far:/ rw
""".strip()


def room(total=100, used=50, files=1000, files_free=900):
    return os.statvfs_result((4096, 4096, total * GB // 4096, (total - used) * GB // 4096, (total - used) * GB // 4096, files, files_free, files_free, 0, 255))


class FindTests(unittest.TestCase):
    def test_what_is_mounted_and_by_whom_it_comes(self):
        found = spaces.mounted(SEEN, "/host")
        self.assertEqual({origin: [one["folder"] for one in several] for origin, several in found.items()},
                         {"": ["/", "/raid/my data"], "nas01": ["/home/alice", "/home/bob"], "beegfs beegfs_nodev": ["/scratch"], "nas02": ["/apps"]})
        self.assertEqual({one["below"] for one in found["nas01"]}, {"/home (nas01)"})
        self.assertEqual((found["nas02"][0]["below"], found[""][0]["below"]), ("", ""))  # systemd puts an autofs below the folder itself.

    def test_without_a_container(self):
        lines = "\n".join(line.replace("/host/", "/").replace(" /host ", " / ") for line in SEEN.splitlines()[3:])
        self.assertEqual(spaces.mounted(lines), spaces.mounted(SEEN, "/host"))
        self.assertEqual((spaces.mounted(""), spaces.mounted("odd\n1 2 3 4 5\n - x\n")), ({}, {}))

    def test_the_list_that_the_server_has_itself(self):
        lines = spaces.as_the_server_has_it(SEEN, "/host").splitlines()
        self.assertEqual((len(lines), lines[0]), (18, "/dev/mapper/rl-root / xfs rw,attr2 0 0"))
        self.assertIn("/dev/sdb1 /raid/my\\040data ext4 rw 0 0", lines)
        self.assertEqual([line.split()[2] for line in lines if line.split()[1] == "/apps"], ["autofs", "nfs4"])  # The one that people see comes last.
        self.assertEqual([spaces.as_the_server_has_it(odd, "/host") for odd in ("", "odd\n1 2 3 4 5\n - x\n", SEEN.replace("/host", "/other"))], ["", "", ""])

    def test_what_docker_lays_over_a_folder_is_not_the_servers(self):
        """The homes, or what an administrator adds so that files can be written there as well."""
        system, plain = "920 700 253:0 / /host ro master:1 - xfs /dev/sda1 rw", "950 920 253:0 /my\\040people /host/my\\040people rw master:1 - xfs /dev/sda1 rw"
        share, over_it = "940 920 0:50 / /host/my\\040people ro master:3 - nfs4 nas01:/people rw", "951 940 0:50 / /host/my\\040people rw master:3 - nfs4 nas01:/people rw"
        other, below = "941 920 8:17 /@data /host/data ro master:4 - btrfs /dev/sdb1 rw", "952 941 8:17 /@data/homes /host/data/homes rw master:4 - btrfs /dev/sdb1 rw"
        self.assertEqual(spaces.laid_over(SEEN, "/host"), set())
        self.assertEqual(spaces.laid_over("\n".join((system, other, below, share, over_it)), "/host"), {"/data/homes", "/my\\040people"})
        for at_first, later, kinds in (
            ((system, plain), (system, plain), []),
            ((system, plain), (system, plain, share, over_it), ["nfs4", "nfs4"]),
            ((system, share, over_it), (system, share, over_it), ["nfs4"]),
            ((system, share, over_it), (system, over_it.replace("951 940", "951 920")), []),  # The server lost the share. Here it can still be read.
            ((system, share), (system, share), ["nfs4"]),
        ):
            there = [line.split() for line in spaces.as_the_server_has_it("\n".join(later), "/host", spaces.laid_over("\n".join(at_first), "/host")).splitlines()]
            self.assertEqual([kind for _, folder, kind, *_ in there if folder == "/my\\040people"], kinds, later)
            self.assertEqual(there[0], ["/dev/sda1", "/", "xfs", "rw", "0", "0"])

    def test_who_reads_the_list(self):
        """Docker cannot show /proc/1/mounts to a container where SELinux is on."""
        lines = SEEN.splitlines()
        with tempfile.TemporaryDirectory() as root, mock.patch.dict(d_aquila.LAID_OVER, clear=True), mock.patch.object(d_aquila, "own_mounts", lambda: "\n".join(lines).replace("/host", root)):
            (Path(root) / "hello").write_text("there", encoding="utf-8")
            with mock.patch.object(d_aquila.accounts, "host_root", lambda: root):
                kept, lines = lines, []  # Not a word at the first try.
                self.assertEqual(d_aquila.server_file("/proc/1/mounts"), "")
                lines = [*kept, "950 930 0:53 / /host/scratch rw - beegfs beegfs_nodev rw"]
                folders = lambda: [line.split()[1] for line in d_aquila.server_file("/proc/1/mounts").splitlines()]  # noqa: E731
                self.assertEqual((folders()[:4], folders().count("/scratch")), (["/", "/boot", "/boot/efi", "/sys"], 1))
                lines = [line.replace("950 930", "950 920") for line in lines if not line.startswith("930 ")]
                self.assertNotIn("/scratch", folders())
                self.assertEqual((d_aquila.server_file("/hello"), d_aquila.server_file("/gone")), ("there", ""))
            if os.path.exists("/proc/1/mounts"):
                with mock.patch.object(d_aquila.accounts, "host_root", lambda: ""):
                    self.assertNotIn("rl-root", d_aquila.server_file("/proc/1/mounts"))

    def test_a_disk_that_the_server_made_read_only(self):
        broken = SEEN.replace("/dev/sdb1 rw", "/dev/sdb1 ro,errors=remount-ro").replace("nas02:/apps rw", "nas02:/apps ro")
        there = {one["folder"]: one.get("read_only") for several in spaces.mounted(broken, "/host").values() for one in several}
        self.assertEqual(there, {"/": None, "/raid/my data": True, "/home/alice": None, "/home/bob": None, "/scratch": None, "/apps": None})  # A container may not write anywhere, which is another thing.
        self.assertEqual(spaces.meant_to_stay("UUID=1 / xfs defaults 0 0\n/dev/sdb1 /raid/my\\040data ext4 ro,nofail 0 0\n# /dev/sdc1 /x ext4 ro 0 0\nhalf"), {"/raid/my data"})
        self.assertEqual(spaces.own_place_of("storage.down:/raid/my data readonly"), "/raid/my data")

    def test_what_every_start_mounts(self):
        fstab = """
# comment
UUID=1 / xfs defaults 0 0
UUID=2 /boot xfs defaults 0 0
UUID=3 none swap defaults 0 0
LABEL=data /raid/my\\040data ext4 defaults,nofail 0 2   # the big one
nas01:/export/apps /apps/ nfs4 _netdev,hard 0 0
nas01:/old /old nfs noauto,user 0 0
/data/home /home none bind 0 0
10.0.0.1@o2ib:/lustre /lustre lustre defaults,_netdev 0 0
tmpfs /tmp tmpfs size=1g 0 0
half
"""
        self.assertEqual(spaces.wanted(fstab), {"/": "xfs", "/raid/my data": "ext4", "/apps": "nfs4"})

    def test_all_folders_with_something(self):
        self.assertEqual(spaces.everywhere("/dev/sda1 / xfs rw 0 0\nnas01:/a /my\\040apps nfs4 rw 0 0\nodd\n"), {"/", "/my apps"})


class Case(unittest.TestCase):
    def setUp(self):
        self.answers = {"/": room(), "/raid/my data": room(400, 380), "/home/alice": room(1000, 100), "/home/bob": room(1000, 100), "/scratch": room(5000, 4000), "/apps": room(20, 5)}
        self.asked, self.hold = [], threading.Event()
        self.addCleanup(self.hold.set)
        self.files = {"/proc/1/mounts": "/dev/sda1 / xfs rw 0 0\n", "/etc/fstab": ""}
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.book = alerts.ProblemBook(Path(folder.name) / "alerts.json")
        for place, name, value in (
            (d_aquila, "SPACE_OF", {}), (d_aquila, "LEFT_AT", {}), (d_aquila, "own_mounts", lambda: SEEN), (d_aquila, "storage_view", lambda: {"filesystems": [], "servers": []}), (d_aquila, "IS_WINDOWS", False),
            (d_aquila.accounts, "host_root", lambda: "/host"), (d_aquila.os, "statvfs", self.statvfs), (d_aquila, "LOOKED", {**d_aquila.LOOKED, "own_places": {}}), (d_aquila, "server_file", lambda path: self.files.get(path, "")),
            (d_aquila.WATCHER, "problems", self.book),
        ):
            patch = mock.patch.object(place, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def statvfs(self, path):
        folder = str(path).removeprefix("/host") or "/"
        self.asked.append(folder)
        answer = self.answers[folder]
        if answer == "dead":
            self.hold.wait(20)
            raise OSError(errno.EIO, "gone")
        if isinstance(answer, int):
            raise OSError(answer, "no")
        return answer

    def forget(self):
        for question in d_aquila.SPACE_OF.values():
            question.forget()

    def rows(self):
        self.forget()
        return {row["mountpoint"]: row for row in d_aquila.read_filesystems()}

    def look(self):
        self.forget()
        return d_aquila.look_at_disks()


class ReadTests(Case):
    def test_each_once_whatever_it_is_called(self):
        rows = self.rows()
        self.assertEqual({place: (row["usage_percent"], row["fstype"], row["names"]) for place, row in rows.items()}, {
            "/": (50.0, "xfs", ["/"]), "/raid/my data": (95.0, "ext4", ["/raid/my data"]), "/apps": (25.0, "nfs4", ["/apps"]),
            "/home (nas01)": (10.0, "nfs4", ["/home (nas01)"]), "/scratch": (80.0, "beegfs", ["/scratch"]),
        })
        self.assertEqual(list(rows)[0], "/")
        self.assertEqual((rows["/home (nas01)"]["folders"], rows["/"]["files_percent"]), (["/home/bob", "/home/alice"], 10.0))
        self.assertFalse(any("silent" in row or row["label"] for row in rows.values()))

    def test_folders_that_fill_up_together(self):
        mounts = "\n".join(f"{number} 1 0:{number} / {folder} rw - nfs4 nas01:/export{folder} rw" for number, folder in enumerate(("/home", "/apps", "/data"), 40))
        with mock.patch.object(d_aquila, "own_mounts", lambda: mounts), mock.patch.object(d_aquila.accounts, "host_root", lambda: ""):
            self.answers.update({"/home": room(900, 850), "/data": room(900, 850), "/apps": room(900, 850)})
            self.assertEqual({place: row["names"] for place, row in self.rows().items()}, {"/apps": ["/apps", "/data", "/home"]})
            found = self.look()
            self.assertEqual([problem.title for problem in found.bad], ["/apps, /data, /home 저장 공간 94% 사용"])
            self.answers["/home"] = room(500, 10)
            self.assertEqual({place: row["names"] for place, row in self.rows().items()}, {"/apps": ["/apps", "/data"], "/home": ["/home"]})

    def test_a_dead_one_holds_up_nobody(self):
        self.answers["/apps"] = "dead"
        with mock.patch.object(d_aquila.InTime, "answer", autospec=True, side_effect=lambda question, wait, real=d_aquila.InTime.answer: real(question, min(wait, 0.2))):
            begin = time.monotonic()
            rows = self.rows()
            self.assertLess(time.monotonic() - begin, 5)
            self.assertEqual({place for place, row in rows.items() if row.get("silent")}, {"/apps"})
            self.assertEqual((rows["/"]["usage_percent"], rows["/apps"]["total_bytes"]), (50.0, 0))
            self.rows()
            self.assertEqual(self.asked.count("/apps"), 1)  # Not asked again before it is back.
            found = self.look()
            self.assertEqual([(problem.key, problem.title) for problem in found.bad], [("disk.full:/raid/my data", "/raid/my data 저장 공간 95% 사용"), ("storage.down:/apps", "/apps 저장소 응답 없음")])
            self.assertIn("storage.down:/scratch", found.good)
            with mock.patch.object(d_aquila, "FILESYSTEMS", d_aquila.InTime(d_aquila.read_filesystems, [])):
                self.assertNotIn("/apps", [disk["mountpoint"] for disk in d_aquila.every_disk()])
                self.assertEqual([row["mountpoint"] for row in d_aquila.disks_for_screens() if row.get("silent")], ["/apps"])
                self.assertFalse(any("folders" in row for row in d_aquila.disks_for_screens()))
                self.assertNotIn("/apps", [disk["mountpoint"] for disk in d_aquila.shared_disks()])

    def test_what_an_error_means(self):
        self.answers.update({"/apps": errno.ESTALE, "/scratch": errno.ENOENT, "/home/bob": errno.EACCES})
        rows = self.rows()
        self.assertEqual(({place for place, row in rows.items() if row.get("silent")}, "/scratch" in rows, rows["/home (nas01)"]["folders"]), ({"/apps"}, False, ["/home/alice"]))

    def test_a_home_that_is_stale_does_not_hide_the_others(self):
        self.answers["/home/bob"] = errno.ESTALE
        self.assertNotIn("silent", self.rows()["/home (nas01)"])


class AlarmTests(Case):
    def keys(self, found):
        return sorted(problem.key for problem in found.bad)

    def test_what_every_start_mounts_has_to_be_there(self):
        self.answers["/raid/my data"] = room()
        self.files["/etc/fstab"] = "LABEL=data /raid/my\\040data ext4 nofail 0 2\nnas09:/x /never nfs4 defaults 0 0\n"
        self.assertEqual(self.keys(self.look()), [])  # It was never there, so somebody left the line behind.
        self.files["/proc/1/mounts"] += "/dev/sdb1 /raid/my\\040data ext4 rw 0 0\n"
        self.assertEqual(self.keys(self.look()), [])
        self.assertIn("mount:/raid/my data", self.book.seen)
        self.files["/proc/1/mounts"] = "/dev/sda1 / xfs rw 0 0\n"
        gone = "\n".join(line for line in SEEN.splitlines() if "raid" not in line)
        with mock.patch.object(d_aquila, "own_mounts", lambda: gone):
            found = self.look()
            self.assertEqual([(problem.key, problem.title) for problem in found.bad], [("storage.down:/raid/my data", "/raid/my data 연결 안 됨")])
            self.book.update(found, 1000.0)
            self.assertEqual(self.look().gone, set())
            self.files["/etc/fstab"] = ""  # Taken away for good.
            found = self.look()
            self.assertEqual((self.keys(found), found.gone), ([], {"storage.down:/raid/my data"}))
            self.assertNotIn("mount:/raid/my data", self.book.seen)
        self.files["/proc/1/mounts"] = ""  # Nobody can tell.
        self.files["/etc/fstab"] = "LABEL=data /raid/my\\040data ext4 nofail 0 2\n"
        self.book.seen.add("mount:/raid/my data")
        self.assertEqual(self.keys(self.look()), [])

    def test_a_disk_that_nobody_can_write_to_any_more(self):
        self.answers["/raid/my data"] = room()
        stuck = SEEN.replace("/dev/sdb1 rw", "/dev/sdb1 ro,errors=remount-ro")
        with mock.patch.object(d_aquila, "own_mounts", lambda: stuck):
            self.assertEqual(self.keys(self.look()), [])  # It was so from the beginning: an image, or meant to be so.
            with mock.patch.object(d_aquila, "FILESYSTEMS", d_aquila.InTime(d_aquila.read_filesystems, [])):
                self.assertNotIn("/raid/my data", [disk["mountpoint"] for disk in d_aquila.every_disk(and_silent=True)])
        self.look()
        self.assertIn("wrote:/raid/my data", self.book.seen)
        with mock.patch.object(d_aquila, "own_mounts", lambda: stuck):
            found = self.look()
            self.assertEqual([(problem.key, problem.title) for problem in found.bad], [("storage.down:/raid/my data readonly", "/raid/my data 읽기 전용으로 바뀜")])
            self.book.update(found, 1000.0)
            self.assertEqual(self.look().gone, set())
            with mock.patch.object(d_aquila, "FILESYSTEMS", d_aquila.InTime(d_aquila.read_filesystems, [])):
                self.assertIn("/raid/my data", [disk["mountpoint"] for disk in d_aquila.every_disk()])
            self.files["/etc/fstab"] = "LABEL=data /raid/my\\040data ext4 ro 0 2\n"  # Somebody wants it so from now on.
            found = self.look()
            self.assertEqual((self.keys(found), found.gone), ([], {"storage.down:/raid/my data readonly", *alerts.full_keys("/raid/my data")}))
        self.assertNotIn("wrote:/raid/my data", self.book.seen)

    def test_a_full_disk_that_is_gone_is_forgotten_after_a_while(self):
        self.book.update(self.look(), 1000.0)
        self.assertIn("disk.full:/raid/my data", self.book.items)
        gone = "\n".join(line for line in SEEN.splitlines() if "raid" not in line)
        with mock.patch.object(d_aquila, "own_mounts", lambda: gone):
            self.assertEqual(self.look().gone, set())
            d_aquila.LEFT_AT["disk.full:/raid/my data"] -= spaces.GONE_AFTER
            self.assertEqual(self.look().gone, {"disk.full:/raid/my data"})
        self.assertEqual(self.look().gone, set())
        self.assertEqual(d_aquila.LEFT_AT, {})

    def test_a_drive_that_somebody_takes_out_on_windows(self):
        drives = [{"mountpoint": "C:\\", "usage_percent": 50.0, "free_bytes": 1 << 40}, {"mountpoint": "E:\\", "usage_percent": 99.0, "free_bytes": 1 << 30}]
        with mock.patch.multiple(d_aquila, IS_WINDOWS=True, DRIVES_LEFT=alerts.Vanished(), read_filesystems=lambda: drives):
            found = d_aquila.look_at_disks()
            self.assertEqual({problem.key for problem in found.bad}, {"disk.full:E:\\", "disk.full:E:\\ severe"})
            for later in (0, 200):
                self.book.update(found, 1_000_000 + later)
            del drives[1]
            clock = d_aquila.time.monotonic()
            for later, gone in ((0, set()), (600, set()), (3700, {"disk.full:E:\\", "disk.full:E:\\ severe"})):  # Lists can have gaps.
                with mock.patch.object(d_aquila.time, "monotonic", return_value=clock + later):
                    self.assertEqual(d_aquila.look_at_disks().gone, gone, later)

    def test_too_many_files(self):
        self.answers["/raid/my data"] = room(files=1000, files_free=20)
        self.assertEqual(self.keys(self.look()), ["disk.full:/raid/my data files", "disk.full:/raid/my data files severe"])

    def test_whose_problem_it_is(self):
        self.assertEqual([spaces.own_place_of(key) for key in ("disk.full:/home", "disk.full:/a b files severe", "storage.down:/x", "disk.full:/lustre OST", "disk.full:gpu01:/", "storage.down:share nas01:/home", "disk.full:?", "gpu.hot:/x")],
                         ["/home", "/a b", "/x", "", "", "", "", ""])


if __name__ == "__main__":
    unittest.main()
