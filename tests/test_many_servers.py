"""Clusters of many hundred servers. What is done for every server must not go through all the others once more: with 1500 of them the look of every
30 seconds took 15 that way. Counted is how often somebody went through a list, because how long it takes depends on the computer."""

from __future__ import annotations

import time
import unittest
from unittest import mock

from backend import d_aquila
from tests.test_sums import Cluster, HEAD, Machine

FEW, MANY = 3, 12


class Walked(list):
    """A list that counts how often somebody goes through it."""

    walks = 0

    def __iter__(self):
        self.walks += 1
        return super().__iter__()


class WalkedNames(dict):
    walks = 0

    def items(self):
        self.walks += 1
        return super().items()


class Row(dict):
    """Counts how often it was compared with another one, and how often somebody asked for its name."""

    compared = named = 0

    def __eq__(self, other):
        Row.compared += 1
        return super().__eq__(other)

    def __getitem__(self, key):
        Row.named += key == "name"
        return super().__getitem__(key)


def machines(count: int, **more) -> list[Machine]:
    return [Machine(f"node{number:02}", 32, 50.0, 256, 50.0, node=f"node{number:02}", address=f"10.0.0.{number + 1}", **more) for number in range(count)]


class TheLook(Cluster):
    def silent(self, count: int) -> tuple[int, int]:
        """So many nodes are off. How often one look goes through all names, and through all boards."""
        self.setUp()
        self.show(HEAD, *machines(count, on=False, state="DOWN*"), looks=1)
        boards = Walked({"name": f"node{number:02}", "board_power": {"power": "off", "looked": time.time()}} for number in range(count))
        with mock.patch.object(d_aquila.PARTS, "last", boards), mock.patch.object(d_aquila, "shared_addresses", wraps=d_aquila.shared_addresses) as shared:
            found = d_aquila.look_at_cluster()
        self.assertEqual({item.key for item in found.bad if item.key.startswith("node.down:")}, {f"node.down:node{number:02}" for number in range(count)})
        return shared.call_count, boards.walks

    def test_the_names_and_the_boards_are_not_looked_through_for_every_server(self):
        self.assertEqual(self.silent(FEW), self.silent(MANY))


class TheLists(unittest.TestCase):
    def rows(self, count: int) -> Walked:
        return Walked({"name": f"n{number}", "hostname": f"n{number}", "addr": f"10.0.0.{number}", "state": "DOWN"} for number in range(count))

    def test_whether_a_server_is_on(self):
        for count in (FEW, MANY):
            rows, names = self.rows(count), WalkedNames({f"10.0.0.{number}": f"n{number}" for number in range(count)})
            d_aquila.add_uptime(rows, names, {}, {host: name != "n1" for host, name in names.items()})
            self.assertEqual([row["name"] for row in rows if not row["on"]], ["n1"])
            self.assertEqual(names.walks, 2, "once here, and once there")

    def test_storage_servers_that_are_nodes_as_well(self):
        for count in (FEW, MANY):
            rows, about = self.rows(count), {"state": "ok", "version": "", "disks": 0}
            servers = [{"name": f"n{number}" if number % 2 else "", "address": f"10.0.0.{number}", "roles": [number], **about} for number in range(count)]
            with mock.patch.object(d_aquila, "storage_servers", lambda _storage: servers):
                others = d_aquila.beside_slurm(rows, {}, {}, {}, {})
            self.assertEqual((rows.walks, [row["kind"] for row in others]), (1, ["self"]))
            self.assertEqual([row["storage"]["roles"] for row in rows], [[number] for number in range(count)])


class TheChecks(Cluster):
    def test_the_exporters_are_not_compared_with_each_other(self):
        self.show(HEAD, *machines(FEW))
        asked = [Row(job=job, instance=f"n{number}", health="up", answered=True) for number in range(MANY) for job in ("node", "ipmi")]
        with mock.patch.object(d_aquila, "targets", lambda: {"targets": asked}):
            Row.compared = 0
            found = {row["id"]: row for row in d_aquila.upkeep_checks([], [], {})}
        self.assertEqual(Row.compared, 0)
        self.assertEqual([row["count"] for row in found.values() if row["count"] == MANY], [MANY, MANY])

    def names_asked(self, count: int) -> int:
        """How often the inspection asks for the name of a server."""
        self.setUp()
        self.show(HEAD, *machines(count))
        everything, spaces = [Row(row) for row in d_aquila.upkeep_servers()], {machine.name: [] for machine in self.machines[1:]}
        with mock.patch.object(d_aquila, "upkeep_servers", lambda: everything), mock.patch.dict(d_aquila.SPACES, servers=spaces, at=time.monotonic()):
            Row.named = 0
            self.assertEqual(d_aquila.inspection_facts().spaces_of, set(spaces))
        return Row.named

    def test_the_inspection_does_not_look_for_every_server_among_all_that_are_measured(self):
        few, more, many = map(self.names_asked, (3, 6, 9))
        self.assertEqual(more - few, many - more, "each server more costs as much as the one before")


if __name__ == "__main__":
    unittest.main()
