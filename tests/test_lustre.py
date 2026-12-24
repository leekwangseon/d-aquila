"""Checks of what D-aquila reads from the Lustre client. The answers have the form of a real Lustre 2.17 and 2.12."""

from __future__ import annotations

import subprocess
import tempfile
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


class OnTheServer(unittest.TestCase):
    """The same through what the screens ask for. The server has a client that answers like the one above."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        for path, text in (("usr/sbin/lctl", ""), ("etc/hosts", "10.1.0.21 mds01 mds mgs\n10.1.0.31 oss01.example.org oss01\n"), ("proc/1/mounts", MOUNTS)):
            (self.root / path).parent.mkdir(parents=True, exist_ok=True)
            (self.root / path).write_text(text, encoding="utf-8")
        self.said, self.sizes, self.slurm = who(), SIZES, HTTPException(status_code=503, detail="Slurm is away")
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
        (self.root / "proc/1/mounts").write_text("", encoding="utf-8")
        self.assertIsNone(d_aquila.storage_view()["filesystems"][0]["connected"])
        self.assertEqual(self.servers()["mds01"]["condition"], "unknown")

    def test_a_file_system_that_rests(self):
        d_aquila.storage_view()
        self.said = self.sizes = ""
        (self.root / "proc/1/mounts").write_text(MOUNTS.splitlines()[0], encoding="utf-8")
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
        (self.root / "proc/1/mounts").write_text("", encoding="utf-8")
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
