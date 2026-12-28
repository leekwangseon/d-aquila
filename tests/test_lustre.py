"""Checks of what D-aquila reads from the Lustre client. The answers have the form of a real Lustre 2.17 and 2.12."""

from __future__ import annotations

import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from fastapi import HTTPException

from backend import d_aquila, lustre


ID = "ff4a1c5d2e400800"


def about(device: str, target: str, state: str, now: str, all_of_them: list[str], quoted: bool = True) -> str:
    """The parameter "import" of one connection. Lustre before 2.16 writes the addresses without quotes."""
    write = (lambda text: f'"{text}"') if quoted else str
    return f"""{device}.import=
import:
    name: {device.split('.', 1)[1]}
    target: {target}
    state: {state}
    connect_flags: [ write_grant, server_lock, version, request_portal, max_byte_per_rpc ]
    connect_data:
       flags: 0xa0425af2e3440038
       instance: 8
       target_version: 2.17.0.0
       initial_grant: 8437760
    import_flags: [ replayable, pingable, connect_tried ]
    connection:
       failover_nids: [ {', '.join(write(nid) for nid in all_of_them)} ]
       nids_stats:
          "{all_of_them[0]}": {{ connects: 3, replied: 3, uptodate: uptodate, sec_ago: 66 }}
       current_connection: {write(now)}
       connection_attempts: 3
       generation: 3
       in-progress_invalidations: 0
       idle: 43 sec
    rpcs:
       inflight: 0
       timeouts: 0
       avg_waittime: 253 usecs
"""


MDS, OSS1, OSS2 = "10.1.0.21@tcp", "10.1.0.31@tcp", "10.1.0.32@tcp"


def who(first: str = "FULL", second: str = "IDLE", active: str = "1") -> str:
    return (
        about(f"mgc.MGC{MDS}", "MGS", "FULL", MDS, [MDS])
        + about(f"mdc.scratch-MDT0000-mdc-{ID}", "scratch-MDT0000_UUID", "FULL", MDS, [MDS])
        + about(f"osc.scratch-OST0000-osc-{ID}", "scratch-OST0000_UUID", first, OSS1, [OSS1])
        + about(f"osc.scratch-OST000a-osc-{ID}", "scratch-OST000a_UUID", second, OSS2, [OSS2])
        + f"mdc.scratch-MDT0000-mdc-{ID}.active=1\nosc.scratch-OST0000-osc-{ID}.active=1\nosc.scratch-OST000a-osc-{ID}.active={active}\n"
        + f"mdc.scratch-MDT0000-mdc-{ID}.mds_conn_uuid={MDS}\nosc.scratch-OST0000-osc-{ID}.ost_conn_uuid={OSS1}\nosc.scratch-OST000a-osc-{ID}.ost_conn_uuid={OSS2}\n"
    )


SIZES = f"""llite.scratch-{ID}.kbytestotal=180000000000
llite.scratch-{ID}.kbytesfree=179994000000
llite.scratch-{ID}.kbytesavail=170000000000
mdc.scratch-MDT0000-mdc-{ID}.kbytestotal=900000000
mdc.scratch-MDT0000-mdc-{ID}.kbytesfree=899995000
mdc.scratch-MDT0000-mdc-{ID}.kbytesavail=800000000
osc.scratch-OST0000-osc-{ID}.kbytestotal=90000000000
osc.scratch-OST000a-osc-{ID}.kbytestotal=90000000000
osc.scratch-OST0000-osc-{ID}.kbytesfree=89997000000
osc.scratch-OST000a-osc-{ID}.kbytesfree=9000000000
osc.scratch-OST0000-osc-{ID}.kbytesavail=85000000000
osc.scratch-OST000a-osc-{ID}.kbytesavail=4500000000
mdc.scratch-MDT0000-mdc-{ID}.filestotal=500000000
mdc.scratch-MDT0000-mdc-{ID}.filesfree=499999700
"""
MOUNTS = f"""systemd-1 /scratch autofs rw,relatime,fd=68,pgrp=1,timeout=0,minproto=5,maxproto=5,direct,pipe_ino=26748 0 0
{MDS}:/scratch /scratch lustre rw,checksum,flock,lazystatfs 0 0
/dev/sda2 / xfs rw 0 0
"""
NAMES = {"10.1.0.21": "mds01", "10.1.0.31": "oss01", "10.1.0.32": "oss02"}


def look(text: str, sizes: str = SIZES, mounts: str = MOUNTS, before: dict | None = None) -> dict:
    return lustre.picture(lustre.connections(text), lustre.sizes(sizes), mounts, lambda nid: NAMES.get(lustre.address_of(nid), lustre.address_of(nid)), before or {})


def states(seen: dict) -> dict[str, str]:
    return {item["name"]: item["state"] for item in seen["servers"]}


class Pictures(unittest.TestCase):
    def test_a_healthy_file_system(self):
        seen = look(who())
        self.assertEqual([(item["name"], item["address"], item["roles"], item["disks"], item["state"], item["version"]) for item in seen["servers"]], [
            ("mds01", "10.1.0.21", ["MGS", "MDS"], ["scratch-MDT0000"], "ok", "2.17.0.0"),
            ("oss01", "10.1.0.31", ["OSS"], ["scratch-OST0000"], "ok", "2.17.0.0"),
            ("oss02", "10.1.0.32", ["OSS"], ["scratch-OST000a"], "ok", "2.17.0.0"),  # It rests, and that is no fault.
        ])
        filesystem, = seen["filesystems"]
        self.assertEqual((filesystem["folder"], filesystem["connected"], filesystem["total_bytes"]), ("/scratch", True, 180000000000 * 1024))
        self.assertEqual([(disk["name"], disk["server"], disk["state"], disk["usage_percent"]) for disk in filesystem["disks"]], [("MDT0000", "mds01", "ok", 0.0), ("OST0000", "oss01", "ok", 0.0), ("OST000a", "oss02", "ok", 94.74)])
        self.assertEqual(filesystem["disks"][0]["files_total"], 500000000)

    def test_counted_like_df(self):
        # "lfs df" says 1% for 3000000 of 90000000000 blocks, of which 85000000000 are left for users.
        disk = lustre.sizes(SIZES)["scratch-OST0000"]
        self.assertEqual((disk["used_bytes"], disk["free_bytes"]), (3000000 * 1024, 85000000000 * 1024))

    def test_a_server_that_does_not_answer(self):
        for state in ("DISCONN", "CONNECTING", "EVICTED"):
            self.assertEqual(states(look(who(second=state))), {"mds01": "ok", "oss01": "ok", "oss02": "away"})
        self.assertEqual(states(look(who(second="REPLAY_WAIT")))["oss02"], "back")
        self.assertEqual(states(look(who(second="DISCONN", active="0")))["oss02"], "off")  # Somebody switched it off on purpose.

    def test_a_disk_that_two_servers_can_hold(self):
        """While nobody answers, the client tries both in turn. The disk stays the one of the server that had it, also after a restart, and the other one is not blamed."""
        both = {OSS1: [OSS1, OSS2], OSS2: [OSS2, OSS1]}
        pair = lambda state, *now: "".join(about(f"osc.scratch-OST000{number}-osc-{ID}", f"scratch-OST000{number}_UUID", at_state, at, both[home]) for number, (home, at, at_state) in enumerate(((OSS1, now[0], state), (OSS2, OSS2, "FULL"))))  # noqa: E731
        before = lustre.to_remember(look(pair("FULL", OSS1), sizes=""))
        for tried in (OSS2, OSS1, OSS2):
            seen = look(pair("CONNECTING", tried), sizes="", before=before)
            self.assertEqual(states(seen), {"oss01": "away", "oss02": "ok"}, tried)
            before = lustre.to_remember(seen)
        self.assertEqual(states(look(pair("CONNECTING", OSS2), sizes="")), {"oss01": "away", "oss02": "ok"})  # Nobody knows who had it. The first one is its home.
        moved = look(pair("FULL", OSS2), sizes="", before=before)
        self.assertEqual(states(moved), {"oss01": "spare", "oss02": "ok"})
        self.assertEqual(states(look(pair("CONNECTING", OSS1), sizes="", before=lustre.to_remember(moved)))["oss01"], "spare")

    def test_only_a_part_of_a_server(self):
        text = who() + about(f"osc.scratch-OST000b-osc-{ID}", "scratch-OST000b_UUID", "DISCONN", OSS2, [OSS2])
        self.assertEqual(states(look(text))["oss02"], "part")

    def test_two_servers_that_look_after_each_other(self):
        """An older Lustre, in which the second server serves the disks of the first one too."""
        text = "".join(about(f"osc.scratch-OST000{number}-osc-ffff8803f32b3000", f"scratch-OST000{number}_UUID", "FULL", OSS2, both, quoted=False) for number, both in ((0, [OSS1, OSS2]), (1, [OSS2, OSS1])))
        seen = look(text, sizes="")
        self.assertEqual(states(seen), {"oss01": "spare", "oss02": "ok"})
        self.assertEqual(seen["servers"][1]["disks"], ["scratch-OST0000", "scratch-OST0001"])

    def test_without_the_right_to_see_the_state(self):
        text = f"mdc.scratch-MDT0000-mdc-{ID}.mds_conn_uuid={MDS}\nosc.scratch-OST0000-osc-{ID}.ost_conn_uuid={OSS1}\nosc.scratch-OST000a-osc-{ID}.ost_conn_uuid={OSS2}\n"
        without = "\n".join(line for line in SIZES.splitlines() if "OST000a" not in line)
        self.assertEqual(states(look(text, sizes=without)), {"mds01": "ok", "oss01": "ok", "oss02": "away"})
        self.assertEqual(set(states(look(text, sizes="")).values()), {"unknown"})

    def test_connected_in_two_places(self):
        text = who() + about("osc.scratch-OST0000-osc-ff48dc86ac75b801", "scratch-OST0000_UUID", "DISCONN", OSS1, [OSS1])
        seen = look(text)
        self.assertEqual((states(seen)["oss01"], len(seen["filesystems"][0]["disks"])), ("away", 3))

    def test_a_file_system_that_is_gone_is_missed(self):
        before = lustre.to_remember(look(who()))
        self.assertEqual(lustre.to_remember(look(who("DISCONN"), sizes="", before=before)), before)
        gone = look("", sizes="", mounts="", before=before)
        self.assertEqual((gone["filesystems"][0]["connected"], gone["filesystems"][0]["waiting"], set(states(gone).values())), (False, False, {"unknown"}))
        self.assertEqual(lustre.to_remember(gone), before)
        self.assertTrue(look("", sizes="", mounts=MOUNTS.splitlines()[0], before=before)["filesystems"][0]["waiting"])  # autofs connects it when it is needed.
        below = {**before, "filesystems": [{**before["filesystems"][0], "folder": "/lustre/scratch"}]}
        for mounts, waiting in (("/etc/auto.lustre /lustre autofs rw,indirect 0 0\n", True), ("/etc/auto.home /home autofs rw,indirect 0 0\n", False)):
            self.assertEqual(look("", sizes="", mounts=mounts, before=below)["filesystems"][0]["waiting"], waiting)
        self.assertEqual(lustre.to_remember(look(who(), before=gone)), before)

    def test_one_of_two_file_systems_is_gone(self):
        other = look(who().replace("scratch", "home"), mounts=MOUNTS.replace("scratch", "home"))
        self.assertEqual([(item["name"], item["folder"]) for item in other["filesystems"]], [("home", "/home")])
        seen = look(who(), before=lustre.to_remember(other))
        self.assertEqual([(item["name"], item["connected"]) for item in seen["filesystems"]], [("home", False), ("scratch", True)])
        self.assertEqual(states(seen), {"mds01": "ok", "oss01": "ok", "oss02": "ok"})
        self.assertEqual(seen["servers"][1]["disks"], ["home-OST0000", "scratch-OST0000"])

    def test_nothing_to_see(self):
        self.assertEqual(look("", sizes="", mounts="/dev/sda2 / xfs rw 0 0"), {"filesystems": [], "servers": []})
        self.assertEqual(look("error: get_param: param_path 'mdc/*/import': No such file or directory\n", sizes=""), {"filesystems": [], "servers": []})

    def test_folders(self):
        text = "10.1.0.21@tcp:10.1.0.31@tcp:/scratch/sub /home\\040two lustre rw 0 0\n/dev/mapper/ost0 /srv/ost0 lustre ro 0 0\n/etc/auto.home /home autofs rw 0 0\n"
        self.assertEqual(lustre.folders(text), ({"scratch": "/home two"}, {"/home"}))


class NamesOfAnotherNetwork(unittest.TestCase):
    """Lustre has a network of its own here, 10.2.0.0. The names in /etc/hosts belong to the other one."""

    HOSTS = """
127.0.0.1 localhost
10.1.0.1 node01 node01-default
10.1.0.100 mds01.cluster mds01
10.1.0.101 oss01
10.9.0.101 oss01-bmc
10.1.0.102 oss02 # the new one
10.1.0.105 host05
10.1.0.106 lost-and-found
10.1.0.107 storage7
10.1.0.108 mds08
10.1.0.109 oss09
10.3.0.109 backup-oss
"""

    DISKS = {"MGS": "MGS", "MDS": "MDT0000", "OSS": "OST0000"}

    def names(self, *disks, hosts=HOSTS, **known):
        """The names of servers. Every disk is what its servers do, and their addresses."""
        rows = [{"disk": self.DISKS[role], "address": f"{addresses[0]}@tcp", "partners": [f"{address}@tcp" for address in addresses]} for role, *addresses in disks]
        plain = {nid: known.get("n" + nid.split("@")[0].replace(".", "_"), nid.split("@")[0]) for row in rows for nid in row["partners"]}
        return {nid.split("@")[0]: name for nid, name in lustre.names_by_number(rows, plain, d_aquila.watched.lines_of(hosts)).items()}

    def name(self, address, *roles, hosts=HOSTS):
        found = self.names(*((role, address) for role in roles), hosts=hosts)[address]
        return None if found == address else found

    def test_the_same_number_and_the_same_work(self):
        self.assertEqual(self.name("10.2.0.100", "MGS", "MDS"), "mds01")
        self.assertEqual(self.name("10.2.0.101", "OSS"), "oss01")  # Not its board management.
        self.assertEqual(self.name("10.2.0.102", "OSS"), "oss02")

    def test_no_guess_without_both(self):
        for address, role in (("10.2.0.1", "OSS"), ("10.2.0.105", "OSS"), ("10.2.0.106", "OSS"), ("10.2.0.107", "OSS"), ("10.2.0.108", "OSS"), ("10.2.0.110", "OSS"), ("10.2.0.10", "MDS")):
            self.assertIsNone(self.name(address, role), address)
        self.assertIsNone(self.name("10.2.0.100", "MDS", "OSS"))  # It does both, and mds01 says only one of them.

    def test_no_guess_between_two(self):
        self.assertIsNone(self.name("10.2.0.109", "OSS"))
        self.assertIsNone(self.name("10.2.0.11", "OSS", hosts="10.1.0.11 oss1\n10.3.0.11 oss10\n"))
        self.assertEqual(self.name("10.2.0.11", "OSS", hosts="10.1.0.11 oss1\n10.3.0.11 oss1-ib\n10.4.0.11 oss1\n"), "oss1")

    def test_several_names_in_a_line(self):
        for line in ("10.1.0.100 mds01 mgs01", "10.1.0.100 mds01 mds mgs", "10.1.0.100 mds01.example.org mds01 mds"):
            self.assertEqual(self.name("10.2.0.100", "MGS", "MDS", hosts=line), "mds01", line)
        self.assertEqual(self.name("10.2.0.100", "MDS", "OSS", hosts="10.1.0.100 storage1 mds01 oss01"), "storage1")

    def test_the_same_server_in_the_fast_network(self):
        """Prometheus calls it oss01. As oss01-ib it would stand in the list a second time, and give a second alarm when it is off."""
        for other, name in (("oss01-ib", "oss01"), ("oss01-ib0", "oss01"), ("oss01ib", "oss01"), ("oss01-100g", "oss01"), ("oss01-b", "oss01-b"), ("oss02-ib", "oss02-ib"), ("ib", "ib")):
            with self.subTest(other=other):
                self.assertEqual(self.names(("OSS", "10.2.0.21"), hosts=f"10.1.0.21 oss01\n10.2.0.21 {other}\n", n10_2_0_21=other), {"10.2.0.21": name})

    def test_no_board_management(self):
        for line in ("10.1.0.111 oss01-bmc", "10.1.0.111 oss01.ipmi.example.org", "10.1.0.111 ilo-oss01 oss01b"):
            self.assertIsNone(self.name("10.2.0.111", "OSS", hosts="10.1.0.11 oss01\n" + line), line)

    def test_two_servers_do_not_become_one(self):
        two = {"10.2.0.100": "10.2.0.100", "10.4.0.100": "10.4.0.100"}
        self.assertEqual(self.names(("MDS", "10.2.0.100"), ("MDS", "10.4.0.100")), two)  # Two file systems, and each has a network of its own.
        self.assertEqual(self.names(("MDS", "10.1.0.100"), ("MDS", "10.2.0.100"), n10_1_0_100="mds01"), {"10.1.0.100": "mds01", "10.2.0.100": "10.2.0.100"})
        self.assertEqual(self.names(("MDS", "10.2.0.100", "10.4.0.100")), {address: "mds01" for address in two})  # One server in two networks.
        self.assertEqual(self.names(("OSS", "10.2.0.101", "10.2.0.102")), {"10.2.0.101": "oss01", "10.2.0.102": "oss02"})  # They stand in for each other.

    def test_other_addresses(self):
        self.assertEqual(self.name("fd00::100", "MDS"), None)
        self.assertEqual(self.name("?", "MDS"), None)
        self.assertEqual(self.name("10.2.0.100", "MDS", hosts=""), None)


class OnTheServer(unittest.TestCase):
    """The same through what the screens ask for. The server has a client that answers like the one above."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        for path, text in (("usr/sbin/lctl", ""), ("etc/hosts", "10.1.0.21 mds01 mds mgs\n10.1.0.31 oss01.example.org oss01\n")):
            (self.root / path).parent.mkdir(parents=True, exist_ok=True)
            (self.root / path).write_text(text, encoding="utf-8")
        self.said, self.sizes, self.mounts, self.slurm = who(), SIZES, MOUNTS, HTTPException(status_code=503, detail="Slurm is away")
        for name, value in (
            ("IS_WINDOWS", False), ("STORAGE_KNOWN", {}), ("STORAGE_PATH", self.root / "storage.json"), ("ADDRESS_NAMES", {}),
            ("LUSTRE", d_aquila.InTime(lambda: d_aquila.read_lustre(), None)), ("LUSTRE_SIZES", d_aquila.InTime(lambda: lustre.sizes(d_aquila.ask_lustre(lustre.SIZES)), {})),
            ("prometheus", mock.Mock(side_effect=HTTPException(status_code=503, detail="Prometheus is away"))), ("slurm_node_rows", self.nodes), ("socket", mock.Mock(gethostname=lambda: "head")),
            ("HARDWARE_FACTS", {"at": 0.0, "servers": {}, "names": set(), "switches": {}}), ("run_command", mock.Mock(return_value="")), ("session_user", lambda cookie: "admin"), ("audit", mock.Mock()),
            ("GENERATED_DIR", self.root), ("RUNTIME_CONFIG", {"prometheus": {"node_targets": ["oss02:9100"]}}), ("require_permission", mock.Mock()), ("BOARDS", d_aquila.InTime(lambda: d_aquila.NO_BOARDS, d_aquila.NO_BOARDS)), ("FILESYSTEMS", d_aquila.InTime(lambda: [{"mountpoint": "/", "usage_percent": 5}], [])),
        ):
            self.replace(d_aquila, name, value)
        self.replace(d_aquila.accounts, "host_root", lambda: str(self.root))
        self.replace(d_aquila.accounts, "on_server", self.answer)
        self.replace(d_aquila, "own_mounts", self.as_seen)

    def as_seen(self):
        """What the server has mounted, the way a container sees it."""
        return "\n".join(f"1 0 0:1 / {self.root}{folder.rstrip('/')} ro - {kind} {device} {how}" for device, folder, kind, how, *_ in map(str.split, self.mounts.splitlines()))

    def replace(self, where, name, value):
        patch = mock.patch.object(where, name, value)
        patch.start()
        self.addCleanup(patch.stop)

    def nodes(self, usage=None):
        if isinstance(self.slurm, Exception):
            raise self.slurm
        return [{"name": name, "hostname": name, "addr": address, "state": "IDLE", "gpu_total": 0, "cpu_total": 8} for name, address in self.slurm]

    def answer(self, command, request=b"", timeout=5, secrets=None):
        said = self.said if command == lustre.WHO else self.sizes if command == lustre.SIZES else "10.1.0.32      oss02.example.org oss02\n" if command == ["getent", "hosts", "10.1.0.32"] else None
        if said is None:
            raise AssertionError(command)
        if isinstance(said, Exception):
            raise said
        return subprocess.CompletedProcess(command, 0, said.encode(), b"")

    def test_name_servers_that_are_away(self):
        """A server keeps its name while they are silent or slow, and after a restart too. Otherwise its alarm would end, and one for its address would begin."""
        named = {"mds01": "ok", "oss01": "ok", "oss02": "ok"}
        self.assertEqual(states(d_aquila.storage_view()), named)
        normal, back = self.answer, threading.Event()
        self.addCleanup(back.set)

        def away(command, request=b"", timeout=5, secrets=None):
            if command[0] != "getent":
                return normal(command)
            back.wait(20)
            raise HTTPException(status_code=504, detail="slow")

        d_aquila.accounts.on_server = away
        d_aquila.ADDRESS_NAMES["10.1.0.32"] = (0, "oss02")  # The hour is over.
        self.said = who(second="DISCONN")
        began = time.monotonic()
        for _ in range(3):
            d_aquila.LUSTRE.take(5)
            self.assertEqual(states(d_aquila.storage_view()), {**named, "oss02": "away"})
        self.assertLess(time.monotonic() - began, 5)
        d_aquila.STORAGE_KNOWN.clear()  # A restart.
        d_aquila.ADDRESS_NAMES.clear()
        for _ in range(2):
            d_aquila.LUSTRE.take(5)
            self.assertEqual(states(d_aquila.storage_view()), {**named, "oss02": "away"})

    def test_no_name_servers_at_all(self):
        """The one that cannot be named is called by its address, and the alarm comes all the same."""
        normal = self.answer
        d_aquila.accounts.on_server = lambda command, *more, **others: subprocess.CompletedProcess(command, 2, b"", b"") if command[0] == "getent" else normal(command)
        self.said = who(second="DISCONN")
        for _ in range(2):
            d_aquila.LUSTRE.take(5)
            seen = states(d_aquila.storage_view())
        self.assertEqual(seen, {"mds01": "ok", "oss01": "ok", "10.1.0.32": "away"})

    def test_an_answer_that_is_old_is_not_one_of_now(self):
        self.assertEqual(set(states(d_aquila.storage_view()).values()), {"ok"})
        d_aquila.LUSTRE.take(5)
        self.said = HTTPException(status_code=504, detail="lctl hangs")
        d_aquila.LUSTRE._told = d_aquila.LUSTRE_SIZES._told = time.monotonic() - 200
        self.assertEqual(set(states(d_aquila.storage_view()).values()), {"ok"})  # A server that is busy for a minute.
        d_aquila.LUSTRE._told = d_aquila.LUSTRE_SIZES._told = time.monotonic() - 400
        before = self.root.joinpath("storage.json").read_text(encoding="utf-8")
        seen = d_aquila.storage_view()
        self.assertEqual(set(states(seen).values()), {"unknown"})
        self.assertAlmostEqual(seen["last_answer"], time.time() - 400, delta=5)
        self.assertEqual((seen["filesystems"][0]["connected"], seen["filesystems"][0].get("usage_percent")), (True, None))
        self.assertEqual(self.root.joinpath("storage.json").read_text(encoding="utf-8"), before)

    def test_a_disk_that_is_full(self):
        """D-aquila cannot write anything down, and goes on watching."""
        with mock.patch.object(d_aquila, "WRITING_FAILED", set(), create=True), mock.patch.object(d_aquila, "write_whole", side_effect=OSError(28, "No space left on device")), self.assertLogs(d_aquila.log, "WARNING") as said:
            for state, seen in (("FULL", "ok"), ("DISCONN", "away"), ("DISCONN", "away")):
                self.said = who(second=state)
                d_aquila.LUSTRE.take(5)
                self.assertEqual(states(d_aquila.storage_view())["oss02"], seen)
            self.assertLessEqual(len(said.records), 1)
            d_aquila.log.warning("something, so that there is one")
        d_aquila.storage_view()
        self.assertTrue(d_aquila.STORAGE_PATH.exists())

    def servers(self):
        return {row["name"]: row for row in d_aquila.hardware_servers()}

    def test_the_servers_are_among_the_others(self):
        view = d_aquila.nodes()
        self.assertEqual((view["nodes"], view["error"]), ([], "Slurm is away"))
        self.assertEqual([(row["name"], row["kind"], row["state"]) for row in view["others"]], [("mds01", "storage", "ok"), ("oss01", "storage", "ok"), ("oss02", "storage", "ok"), ("head", "self", "MONITORED")])
        self.assertEqual(view["others"][2]["storage"]["disks"][0]["usage_percent"], 94.74)
        self.assertEqual({name: row["condition"] for name, row in self.servers().items()}, {"mds01": "linked", "oss01": "linked", "oss02": "linked", "head": "watched"})
        self.said = who(second="DISCONN")
        self.assertEqual({name: row["condition"] for name, row in self.servers().items()}["oss02"], "down")

    def test_a_node_of_slurm_that_holds_a_disk(self):
        self.slurm = [("n1", "n1"), ("oss01", "oss01"), ("s2", "10.1.0.32")]
        view = d_aquila.nodes()
        self.assertEqual([row["name"] for row in view["others"]], ["mds01", "head"])
        self.assertEqual([(row["name"], (row.get("storage") or {}).get("roles")) for row in view["nodes"]], [("n1", None), ("oss01", ["OSS"]), ("s2", ["OSS"])])
        self.assertEqual(self.servers()["oss01"]["kind"], "slurm")

    def test_a_network_without_names(self):
        """The names belong to the network for ssh. That one is also used to measure, because only there a firewall lets this server in."""
        self.replace(d_aquila, "names_of_addresses", lambda addresses: {address: address for address in addresses})
        saved = {"racks": [], "devices": [{"name": "10.1.0.31", "rack": "auto-1", "start_u": 20, "units": 2}, {"name": "n1", "rack": "auto-1", "start_u": 1, "units": 1}], "labels": {"10.1.0.21": "Metadata", "n1": "First"}}
        d_aquila.RUNTIME_CONFIG["facility_layout"] = saved
        self.replace(d_aquila, "save_runtime_config", mock.Mock())
        hosts = self.root / "etc/hosts"
        hosts.write_text("10.8.0.1 n1\n", encoding="utf-8")
        self.assertEqual(states(d_aquila.storage_view()), {"10.1.0.21": "ok", "10.1.0.31": "ok", "10.1.0.32": "ok"})
        self.assertEqual({server["name"]: (server["start_u"], server["label"]) for server in d_aquila.hardware_view()["servers"] if server["name"] != "head"}["10.1.0.31"], (20, "10.1.0.31"))
        d_aquila.save_runtime_config.assert_not_called()

        hosts.write_text("10.8.0.1 n1\n10.8.0.21 mds01\n10.8.0.31 oss01.example.org\n10.8.0.32 oss02\n", encoding="utf-8")
        racks = d_aquila.hardware_view()
        self.assertEqual(states(d_aquila.storage_view()), {"mds01": "ok", "oss01": "ok", "oss02": "ok"})
        shown = {server["name"]: server for server in racks["servers"]}
        self.assertEqual((shown["oss01"]["start_u"], shown["mds01"]["label"]), (20, "Metadata"))
        d_aquila.save_runtime_config.assert_called_once()
        self.assertEqual(d_aquila.RUNTIME_CONFIG["facility_layout"]["labels"], {"mds01": "Metadata", "n1": "First"})

        d_aquila.write_targets({"node_targets": ["10.1.0.21:9100", "10.1.0.31:9100"]})
        look = lambda *errors: d_aquila.follow_servers([{"name": "n1", "addr": "n1", "gpu_total": 0}], d_aquila.storage_view()["servers"], errors)
        look()
        self.assertEqual(d_aquila.listed("node-exporter"), {"n1:9100": "10.8.0.1", "mds01:9100": "10.8.0.21", "oss01:9100": "", "oss02:9100": "10.8.0.32"})
        look("dial tcp: lookup oss01 on 10.8.0.1:53: no such host")  # Only its long name is in the file.
        self.assertEqual(d_aquila.listed("node-exporter")["oss01:9100"], "10.8.0.31")

        # Somebody had taken one out of the list, when it was still there by its address. And without Slurm nothing old may stay behind.
        d_aquila.RUNTIME_CONFIG["prometheus"] = {"left_out": {"node_targets": ["10.1.0.31"]}}
        d_aquila.write_targets({"node_targets": ["n1:9100", "10.1.0.21:9100", "extra:9100"]})
        d_aquila.follow_servers([], d_aquila.storage_view()["servers"], [])
        self.assertEqual(set(d_aquila.listed("node-exporter")), {"n1:9100", "extra:9100", "mds01:9100", "oss02:9100"})
        self.assertEqual(d_aquila.RUNTIME_CONFIG["prometheus"]["left_out"], {"node_targets": ["oss01"]})

    def test_an_address_that_worked_stays(self):
        """The addresses of Lustre have names here, but only long ones, and the board management has the same short one."""
        (self.root / "etc/hosts").write_text("10.9.0.31 oss01.bmc\n10.1.0.31 oss01.example.org\n10.1.0.21 mds01\n10.1.0.32 oss02\n", encoding="utf-8")
        d_aquila.follow_servers([{"name": "n1", "addr": "n1", "gpu_total": 0}], d_aquila.storage_view()["servers"], ["dial tcp: lookup oss01 on 10.8.0.1:53: no such host"])
        self.assertEqual(d_aquila.listed("node-exporter")["oss01:9100"], "10.1.0.31")

    def test_a_place_that_the_new_name_has_already(self):
        self.replace(d_aquila, "save_runtime_config", mock.Mock())
        d_aquila.RUNTIME_CONFIG["facility_layout"] = {"devices": [{"name": "10.1.0.31", "start_u": 20}, {"name": "oss01", "start_u": 5}, {"rack": "a"}], "labels": {"10.1.0.31": "old", "oss01": "new"}}
        d_aquila.rename_servers({"10.1.0.31": "oss01"})
        layout = d_aquila.RUNTIME_CONFIG["facility_layout"]
        self.assertEqual((layout["devices"], layout["labels"]), ([{"name": "oss01", "start_u": 5}, {"rack": "a"}], {"oss01": "new"}))

    def test_two_names_that_were_mixed_up(self):
        self.replace(d_aquila, "save_runtime_config", mock.Mock())
        d_aquila.RUNTIME_CONFIG["facility_layout"] = {"devices": [{"name": "oss01", "start_u": 20}, {"name": "oss02", "start_u": 5}]}
        d_aquila.RUNTIME_CONFIG["admin_lifecycle"] = {"warranty_inventory": [{"node": "oss01", "expires": "2030-01-01"}, {"asset": "switch"}]}
        d_aquila.rename_servers({"oss01": "oss02", "oss02": "oss01"})
        self.assertEqual(d_aquila.RUNTIME_CONFIG["facility_layout"]["devices"], [{"name": "oss02", "start_u": 20}, {"name": "oss01", "start_u": 5}])
        self.assertEqual(d_aquila.RUNTIME_CONFIG["admin_lifecycle"]["warranty_inventory"], [{"node": "oss02", "expires": "2030-01-01"}, {"asset": "switch"}])

    def test_a_name_while_one_file_system_rests(self):
        """Before the update both file systems were seen, and their servers had only addresses. Now one of the two is connected."""
        self.replace(d_aquila, "names_of_addresses", lambda addresses: {address: address for address in addresses})
        hosts = self.root / "etc/hosts"
        hosts.write_text("", encoding="utf-8")
        self.said = who() + who().replace("scratch", "home")
        self.assertEqual(set(states(d_aquila.storage_view())), {"10.1.0.21", "10.1.0.31", "10.1.0.32"})
        hosts.write_text("10.8.0.21 mds01\n10.8.0.31 oss01\n10.8.0.32 oss02\n", encoding="utf-8")
        self.said = who()
        seen = d_aquila.storage_view()
        self.assertEqual({server["name"]: len(server["disks"]) for server in seen["servers"]}, {"mds01": 2, "oss01": 2, "oss02": 2})
        self.assertEqual({disk["server"] for item in seen["filesystems"] for disk in item["disks"]}, {"mds01", "oss01", "oss02"})

    def test_this_server_holds_a_disk_itself(self):
        self.said = who().replace(OSS1, "0@lo")
        head, = [row for row in d_aquila.nodes()["others"] if row["name"] == "head"]
        self.assertEqual((head["kind"], head["storage"]["disks"][0]["name"]), ("storage", "scratch-OST0000"))
        self.assertIn("cpu_usage_percent", head)
        self.assertEqual(self.servers()["head"]["condition"], "linked")

    def test_the_disk_list_has_the_file_system(self):
        disks = d_aquila.every_disk()
        self.assertEqual([(disk["mountpoint"], disk["usage_percent"]) for disk in disks], [("/", 5), ("/scratch", 0.0)])
        self.assertEqual(disks[1]["fstype"], "lustre")

    def test_no_answer_is_no_news(self):
        d_aquila.storage_view()
        self.said = self.sizes = HTTPException(status_code=503, detail="too long")
        self.assertEqual(states(d_aquila.storage_view()), {"mds01": "ok", "oss01": "ok", "oss02": "ok"})

    def test_no_answer_since_the_start(self):
        d_aquila.storage_view()
        self.said = self.sizes = HTTPException(status_code=503, detail="too long")
        d_aquila.STORAGE_KNOWN.clear()  # D-aquila starts again.
        d_aquila.LUSTRE.last, d_aquila.LUSTRE_SIZES.last = None, {}
        seen = d_aquila.storage_view()
        self.assertEqual((set(states(seen).values()), seen["filesystems"][0]["connected"]), ({"unknown"}, True))
        self.mounts = ""
        self.assertIsNone(d_aquila.storage_view()["filesystems"][0]["connected"])
        self.assertEqual(self.servers()["mds01"]["condition"], "unknown")

    def test_a_file_system_that_rests(self):
        d_aquila.storage_view()
        self.said = self.sizes = ""
        self.mounts = MOUNTS.splitlines()[0]
        self.assertEqual({row["name"]: row["state"] for row in d_aquila.nodes()["others"]}, {"mds01": "rest", "oss01": "rest", "oss02": "rest", "head": "MONITORED"})
        self.assertEqual(self.servers()["mds01"]["condition"], "unknown")

    def test_a_server_without_lustre(self):
        (self.root / "usr/sbin/lctl").unlink()
        self.assertEqual(d_aquila.storage_view(), {"filesystems": [], "servers": []})
        self.assertFalse((self.root / "storage.json").exists())

    def test_forgetting_a_file_system(self):
        def forget(name="scratch"):
            return d_aquila.forget_storage(d_aquila.StorageRequest(name=name), "admin")

        d_aquila.storage_view()
        with self.assertRaises(HTTPException):
            forget()
        self.said = self.sizes = ""
        self.mounts = ""
        self.assertFalse(d_aquila.storage_view()["filesystems"][0]["connected"])
        d_aquila.write_targets({"node_targets": ["n1:9100", "mds01:9100", "oss01:9100", "oss02:9100"]})
        self.assertEqual(forget(), {"filesystems": [], "servers": []})
        self.assertEqual(d_aquila.watched_targets()["node_targets"], ["n1:9100", "oss02:9100"])  # Somebody added oss02 by hand.
        self.assertEqual(d_aquila.json.loads((self.root / "storage.json").read_text(encoding="utf-8")), {"filesystems": [], "servers": []})

    def test_forgetting_one_of_two(self):
        self.said = who() + who().replace("scratch", "home")
        d_aquila.storage_view()
        self.said = who()
        seen = d_aquila.forget_storage(d_aquila.StorageRequest(name="home"), "admin")
        self.assertEqual(([item["name"] for item in seen["filesystems"]], [item["disks"] for item in seen["servers"]]), (["scratch"], [["scratch-MDT0000"], ["scratch-OST0000"], ["scratch-OST000a"]]))


if __name__ == "__main__":
    unittest.main()
