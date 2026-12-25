from __future__ import annotations

import unittest

from backend import alerts, spaces


GIB = 1 << 30


def told(server, device, kind, folder, percent=None, size=1000, files=None, error=None, avail=None, readonly=None, **more):
    """What one node_exporter says about one folder."""
    labels = {"instance": f"{server}:9100", "device": device, "fstype": kind, "mountpoint": folder, **more}
    values = {"device_error": error, "readonly": readonly}
    if percent is not None:
        free = size * GIB * (1 - percent / 100)
        values |= {"size_bytes": size * GIB, "free_bytes": free, "avail_bytes": free if avail is None else avail, "files": 1000 if files is not None else 0, "files_free": 1000 - 10 * files if files is not None else 0}
    return [{"metric": {"__name__": f"node_filesystem_{key}", **labels}, "value": [0, str(value)]} for key, value in values.items() if value is not None]


def read(*rows):
    return spaces.read([row for several in rows for row in several], lambda labels: labels["instance"].split(":")[0], lambda address: {"10.0.0.5": "nas01"}.get(address, address))


def judge(found, answered=(), pairs=(), known=(), servers=("nas01",), **flags):
    shared = spaces.shares(found, known)
    for share in shared:
        share.update(flags)
    return spaces.judge(spaces.own_disks(found), shared, alerts.Limits(), set(answered), set(pairs), set(servers))


class DiskTests(unittest.TestCase):
    def test_a_full_disk_of_another_server(self):
        found = judge(read(told("gpu02", "/dev/sda2", "xfs", "/var", 93, files=97), told("gpu02", "/dev/sda1", "xfs", "/", 20), told("gpu03", "/dev/sda1", "xfs", "/", 98.4)))
        self.assertEqual(sorted((item.key, item.title, item.server) for item in found.bad), [
            ("disk.full:gpu02:/var", "gpu02 /var 저장 공간 93% 사용", "gpu02"), ("disk.full:gpu02:/var files", "gpu02 /var 파일 수 97% 사용", "gpu02"),
            ("disk.full:gpu03:/", "gpu03 / 저장 공간 98% 사용", "gpu03"), ("disk.full:gpu03:/ severe", "gpu03 / 저장 공간이 거의 남지 않음 (98%)", "gpu03"),
        ])
        self.assertIn("disk.full:gpu02:/", found.good)
        self.assertTrue(alerts.is_urgent("disk.full:gpu03:/ severe"))

    def test_used_is_counted_like_df_does(self):
        # 5 percent are kept for root: 90 of 1000 GiB are free, 40 of them for everybody.
        one, = read(told("n1", "/dev/sda1", "ext4", "/", 91, avail=40 * GIB))
        self.assertEqual(one["percent"], round(100 * 910 / 950, 1))
        full, = read(told("n1", "/dev/sda1", "ext4", "/", 96, avail=2.0 ** 64 - 4096))  # Below zero.
        self.assertEqual((full["percent"], full["free"]), (100.0, 0.0))

    def test_what_is_no_place_for_data(self):
        rows = [told("n1", "x", kind, "/x", 99) for kind in ("tmpfs", "overlay", "squashfs", "vfat", "lustre", "iso9660", "fuse.sshfs", "fuse")]
        rows += [told("n1", "/dev/sdb1", "xfs", folder, 99) for folder in ("/boot", "/boot/efi", "/run/user/0", "/snap/core/1", "/var/lib/docker/volumes/x", "/var/lib/kubelet/pods/1")]
        self.assertEqual(read(*rows), [])
        self.assertEqual([one["folder"] for one in read(told("n1", "/dev/sdb1", "xfs", "/var/lib/docker", 99), told("n1", "/dev/sdb2", "xfs", "/bootcamp", 99))], ["/var/lib/docker", "/bootcamp"])
        self.assertEqual([one["folder"] for one in read(told("n1", "/dev/sdc1", "fuseblk", "/mnt/usb", 99), told("n1", "JuiceFS:x", "fuse.juicefs", "/jfs", 99))], ["/mnt/usb", "/jfs"])

    def test_strange_values(self):
        rows = [{"metric": {}, "value": [0, "1"]}, {"metric": None, "value": None}, {}, *told("n1", "/dev/sda1", "xfs", "/", 50)]
        rows += [{"metric": {"__name__": "node_filesystem_size_bytes", "instance": "n2:9100", "mountpoint": "/", "fstype": "xfs"}, "value": [0, value]} for value in ("NaN", "+Inf", "text")]
        self.assertEqual([one["server"] for one in read(rows, told("n3", "/dev/sda1", "xfs", "/", 0, size=0))], ["n1"])

    def test_one_disk_at_several_folders_is_told_once(self):
        found = read(told("n1", "/dev/sda1", "xfs", "/srv/data", 95), told("n1", "/dev/sda1", "xfs", "/data", 95), told("n1", "/dev/sdb1", "xfs", "/data2", 95))
        self.assertEqual([one["folder"] for one in spaces.own_disks(found)], ["/data", "/data2"])

    def test_the_parts_of_a_pool_share_its_room(self):
        def part(name, used, left):
            return told("n1", f"tank/{name}", "zfs", f"/tank/{name}", 100 * used / (used + left), size=used + left)

        found = read(part("alice", 500, 100), part("bob", 300, 100), part("quota", 95, 5))
        self.assertEqual([(one["folder"], one["percent"]) for one in spaces.own_disks(found)], [("/tank/bob", 88.9), ("/tank/quota", 95.0)])

    def test_for_the_page(self):
        found = read(told("n1", "/dev/sda1", "xfs", "/", 20), told("n1", "/dev/sdb1", "xfs", "/data", 70), told("n1", "nas01:/home", "nfs4", "/home", 95), told("n1", "nas02:/x", "nfs4", "/x", error=1))
        rows = spaces.for_the_page(spaces.own_disks(found), found)["n1"]
        self.assertEqual([(row["folder"], row["percent"], row["shared"]) for row in rows], [("/data", 70.0, False), ("/", 20.0, False), ("/home", 95.0, True)])


class ReadOnlyTests(unittest.TestCase):
    """A server stops writing to a disk with errors, and every job there fails while the server still answers."""

    def look(self, wrote, *rows):
        return spaces.judge(spaces.own_disks(read(*rows)), [], alerts.Limits(), set(), set(), set(), wrote)

    def test_a_disk_that_could_be_written_to_and_can_not_any_more(self):
        wrote = set()
        fine = self.look(wrote, told("n1", "/dev/sda1", "xfs", "/", 20, readonly=0), told("n1", "/dev/sdb1", "xfs", "/data", 20, readonly=0))
        self.assertEqual((fine.bad, wrote), ([], {"n1:/", "n1:/data"}))
        found = self.look(wrote, told("n1", "/dev/sda1", "xfs", "/", 20, readonly=0), told("n1", "/dev/sdb1", "xfs", "/data", 99, readonly=1))
        self.assertEqual([(item.key, item.title, item.server) for item in found.bad], [("storage.down:n1:/data readonly", "n1 /data 읽기 전용으로 바뀜", "n1")])  # Not also that it is full.
        self.assertTrue(alerts.is_urgent(found.bad[0].key))
        self.assertEqual(spaces.place_of(found.bad[0].key), "n1:/data")
        self.assertIn(found.bad[0].key, self.look(wrote, told("n1", "/dev/sdb1", "xfs", "/data", 20, readonly=0)).good)

    def test_an_image_is_no_trouble(self):
        found = self.look(set(), told("n1", "/dev/loop0", "ext4", "/opt/image", 100, files=100, readonly=1))
        self.assertEqual((found.bad, found.gone), ([], {"storage.down:n1:/opt/image readonly", *spaces.full_keys("n1:/opt/image")}))

    def test_one_folder_that_can_be_written_to_is_enough(self):
        rows = [told("n1", "/dev/sda1", "xfs", "/usr", 20, readonly=1), told("n1", "/dev/sda1", "xfs", "/var", 20, readonly=0)]
        for several in (rows, rows[::-1]):
            self.assertEqual(self.look({"n1:/usr"}, *several).bad, [])

    def test_a_share_that_this_server_only_reads(self):
        one, = read(told("n1", "nas01:/apps", "nfs4", "/apps", 50, readonly=1))
        self.assertNotIn("read_only", one)


class ShareTests(unittest.TestCase):
    def test_one_problem_however_many_mount_it(self):
        found = judge(read(*(told(f"n{number}", "nas01.example.org:/home" if number % 2 else "nas01.example.org:/home", "nfs4", "/home", 95) for number in range(300))), servers=())
        self.assertEqual([(item.key, item.title, item.server) for item in found.bad], [("disk.full:share nas01.example.org:/home", "nas01.example.org:/home 저장 공간 95% 사용", "")])

    def test_the_same_server_by_name_and_by_address(self):
        found = judge(read(told("n1", "nas01:/home", "nfs", "/home", 95), told("n2", "10.0.0.5:/home", "nfs4", "/home", 95)))
        self.assertEqual([(item.key, item.server) for item in found.bad], [("disk.full:share nas01:/home", "nas01")])

    def test_homes_that_are_mounted_one_by_one(self):
        homes = [told(f"n{number}", f"nas01:/export/home/user{number}", "nfs4", f"/home/user{number}", 95) for number in range(5)]
        self.assertEqual([item.place for item in judge(read(*homes)).bad], ["share nas01:/export/home"])
        self.assertEqual([item.place for item in judge(read(*homes[:1])).bad], ["share nas01:/export/home/user0"])
        # It keeps the name under which it was told, whoever signs in later.
        self.assertEqual([item.place for item in judge(read(*homes), known=["nas01:/export/home/user0"]).bad], ["share nas01:/export/home/user0"])
        self.assertEqual([item.place for item in judge(read(*homes[2:3]), known=["nas01:/export/home"]).bad], ["share nas01:/export/home"])
        # All of them hang together, and that is one problem as well.
        lost = [told("n1", f"nas01:/export/home/user{number}", "nfs4", f"/home/user{number}", error=1) for number in range(5)]
        self.assertEqual([item.title for item in judge(read(*lost), answered=["nas01:/export/home"], known=["nas01:/export/home"]).bad], ["nas01:/export/home 저장소 응답 없음"])

    def test_two_shares_of_one_server_stay_two(self):
        found = judge(read(told("n1", "nas01:/home", "nfs4", "/home", 95, size=1000), told("n1", "nas01:/data", "nfs4", "/data", 95, size=2000)))
        self.assertEqual([item.place for item in found.bad], ["share nas01:/data", "share nas01:/home"])

    def test_other_kinds(self):
        self.assertEqual([spaces.share_of(*one) for one in (
            ("cifs", "//nas01/data", "/data"), ("beegfs", "beegfs_nodev", "/mnt/beegfs"), ("ceph", "10.0.0.1:6789,10.0.0.2:6789:/", "/ceph"), ("nfs", "[fd00::1]:/x", "/x"), ("nfs", "odd", "/x"),
        )], [("//nas01/data", "nas01"), ("/mnt/beegfs", ""), ("/ceph", ""), ("fd00::1:/x", "fd00::1"), ("odd", "")])

    def test_a_share_that_does_not_answer(self):
        rows = read(told("n2", "nas02:/data", "nfs4", "/data", error=1), told("n10", "nas02:/data", "nfs4", "/data", error=1))
        self.assertEqual(judge(rows).bad, [])  # It never answered: perhaps the exporter may not look at it.
        problem, = judge(rows, answered=["nas02:/data"]).bad
        self.assertEqual((problem.key, problem.title, alerts.is_urgent(problem.key)), ("storage.down:share nas02:/data", "nas02:/data 저장소 응답 없음", True))
        self.assertTrue(problem.detail.startswith("n2, n10에서 응답하지 않습니다."))
        self.assertEqual((judge(rows, answered=["nas02:/data"], expected=True).bad, judge(rows, answered=["nas02:/data"], expected=True).good), ([], set()))

    def test_one_server_that_lost_it(self):
        rows = read(told("n1", "nas02:/data", "nfs4", "/data", 50), told("n2", "nas02:/data", "nfs4", "/data", error=1))
        self.assertEqual((judge(rows, answered=["nas02:/data"]).bad, "storage.down:share nas02:/data" in judge(rows).good), ([], True))
        problem, = judge(rows, pairs=[("n2", "nas02:/data")]).bad
        self.assertTrue(problem.detail.startswith("n2에서만 응답하지 않습니다."))
        self.assertEqual(len(judge(rows, open=True).bad), 1)  # After a restart nobody knows who had it, but it was told.

    def test_what_is_told_where_it_comes_from(self):
        rows = read(told("n1", "nas01:/home", "nfs4", "/home", 95))
        found = judge(rows, told=True)
        self.assertEqual((found.bad, "disk.full:share nas01:/home severe" in found.gone), ([], True))


class MissingTests(unittest.TestCase):
    def test_what_was_taken_away(self):
        missing, disk, share = spaces.Missing(), "disk.full:n1:/data severe", "storage.down:share nas01:/home"
        keys = [disk, share, "disk.full:/home", "disk.full:?", "storage.down:oss01"]
        there = {"n1:/data": {"n1"}, "share nas01:/home": {"n1", "n2"}}
        self.assertEqual(missing.gone(keys, there, {"n1", "n2"}, {"n1", "n2"}, 0), set())
        self.assertEqual(missing.gone(keys, {}, set(), {"n1", "n2"}, 100), set())  # All are silent: nobody knows.
        self.assertEqual(missing.gone(keys, {}, set(), {"n1", "n2"}, 9000), set())
        self.assertEqual(missing.gone(keys, {}, {"n1"}, {"n1", "n2"}, 9100), set())  # autofs may only have let go of it.
        self.assertEqual(missing.gone(keys, {}, {"n1"}, {"n1", "n2"}, 9100 + spaces.GONE_AFTER), {disk, share})
        self.assertEqual(missing.gone(keys, there, {"n1"}, {"n1", "n2"}, 20000), set())
        self.assertEqual(missing.gone(keys, {}, {"n2"}, {"n2"}, 20100), {disk})  # The server itself left.
