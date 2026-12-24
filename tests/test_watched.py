"""Checks of who gets into the lists of D-aquila's own Prometheus, and under which address."""

from __future__ import annotations

import unittest

from backend import watched


class Lists(unittest.TestCase):
    """Nodes come and go with Slurm. What somebody chose on the screen stays."""

    def look(self, now, nodes, by_hand=(), left_out=(), port=9100):
        return tuple(watched.after_a_look(now, nodes, by_hand, left_out, port))

    def save(self, now, typed, by_hand=(), left_out=(), shown=None, port=9100):
        return tuple(watched.after_a_choice(now, now if shown is None else shown, typed, by_hand, left_out, port))

    def test_a_new_node_comes_in_and_an_old_one_leaves(self):
        self.assertEqual(self.look(["n1:9100", "n2:9100"], ["n2", "n3"]), (["n2:9100", "n3:9100"], [], []))
        self.assertEqual(self.look(["localhost:9100"], ["n1"]), (["n1:9100"], [], []))  # Slurm did not answer during the installation.

    def test_everybody_keeps_the_port_they_have(self):
        self.assertEqual(self.look(["n1:9200", "n2:9100"], ["n1", "n2", "N3"], port=9200)[0], ["N3:9200", "n1:9200", "n2:9100"])

    def test_what_was_added_by_hand_stays_until_it_is_a_node_of_slurm(self):
        self.assertEqual(self.look(["n1:9100", "storage:9100"], ["n1"], ["storage:9100"]), (["n1:9100", "storage:9100"], ["storage:9100"], []))
        joined = self.look(["n1:9100", "n9:9100", "n8:9200"], ["n1", "n8", "n9"], ["n8:9200", "n9:9100"])
        self.assertEqual(joined, (["n1:9100", "n8:9200", "n9:9100"], [], []))
        self.assertEqual(self.look(joined[0], ["n1"], joined[1]), (["n1:9100"], [], []))

    def test_a_second_exporter_on_a_node_stays(self):
        self.assertEqual(self.look(["n1:9100", "n1:9835"], ["n1"], ["n1:9835"]), (["n1:9100", "n1:9835"], ["n1:9835"], []))

    def test_a_node_that_was_taken_out_stays_out(self):
        saved = self.save(["n1:9100", "n2:9100"], ["n1:9100"])
        self.assertEqual(saved, (["n1:9100"], [], ["n2"]))
        self.assertEqual(self.look(saved[0], ["n1", "N2", "n3"], *saved[1:]), (["n1:9100", "n3:9100"], [], ["n2"]))
        self.assertEqual(watched.after_an_update(["n1:9100", "n2:9100", "n3:9100"], *saved[1:]), ["n1:9100", "n3:9100"])
        # Slurm forgot it. When a node gets this name again, it is another one.
        self.assertEqual(self.look(saved[0], ["n1"], *saved[1:]), (["n1:9100"], [], []))

    def test_and_comes_back_as_a_node_of_slurm(self):
        self.assertEqual(self.save(["n1:9100"], ["n1:9100", "n2:9100"], left_out=["n2"]), (["n1:9100", "n2:9100"], [], []))

    def test_adding_and_removing_a_server_leaves_nothing_behind(self):
        added = self.save(["n1:9100"], ["n1:9100", "storage:9100"])
        self.assertEqual(added, (["n1:9100", "storage:9100"], ["storage:9100"], []))
        removed = self.save(added[0], ["n1:9100"], *added[1:])
        self.assertEqual(removed, (["n1:9100"], [], []))
        self.assertEqual(self.save(removed[0], ["n1:9100", "storage:9100"], *removed[1:]), added)

    def test_another_port_for_one_node(self):
        saved = self.save(["n1:9100", "n2:9100"], ["n1:9200", "n2:9100"])
        self.assertEqual(saved, (["n1:9200", "n2:9100"], ["n1:9200"], ["n1"]))
        self.assertEqual(self.look(saved[0], ["n1", "n2"], *saved[1:]), saved)
        self.assertEqual(watched.after_an_update(["n1:9100", "n2:9100"], *saved[1:]), saved[0])
        self.assertEqual(self.save(saved[0], ["n1:9100", "n2:9100"], *saved[1:]), (["n1:9100", "n2:9100"], [], []))

    def test_a_node_that_came_while_the_form_was_open_is_not_taken_out(self):
        saved = self.save(["n1:9100", "n2:9100", "n3:9100"], ["n1:9100", "storage:9100"], shown=["n1:9100", "n2:9100"])
        self.assertEqual(saved, (["n1:9100", "n3:9100", "storage:9100"], ["storage:9100"], ["n2"]))


HOSTS = """
127.0.0.1   localhost localhost.localdomain
::1         localhost ip6-localhost
10.1.0.1    head head.cluster   # this server
10.1.0.11   N1 n1.cluster
#10.1.0.12  n2
10.2.0.11   n1
fe80::1%eth0 n3
fd00::4     n4
nonsense    n5
"""


class Addresses(unittest.TestCase):
    def test_the_hosts_file(self):
        self.assertEqual(watched.names_in(HOSTS), {
            "localhost": "127.0.0.1", "localhost.localdomain": "127.0.0.1", "ip6-localhost": "::1", "head": "10.1.0.1", "head.cluster": "10.1.0.1",
            "n1": "10.1.0.11", "n1.cluster": "10.1.0.11", "n4": "fd00::4",
        })

    def test_long_names_have_a_short_form(self):
        hosts = "10.1.0.31 oss01.example.org\n10.1.0.99 oss02.elsewhere.org\n10.1.0.32 oss02 oss02.example.org\nfd00::33 oss03\n10.1.0.33 oss03.example.org\n"
        self.assertEqual(watched.names_in(hosts).get("oss01"), None)
        known = watched.short_names_in(hosts)
        self.assertEqual((known["oss01"], known["oss01.example.org"]), ("10.1.0.31", "10.1.0.31"))
        self.assertEqual((known["oss02"], known["oss02.elsewhere.org"]), ("10.1.0.32", "10.1.0.99"))  # Whoever is called just like that comes first.
        self.assertEqual(known["oss03"], "fd00::33")

    def test_the_file_of_today_comes_first(self):
        known = watched.names_in(HOSTS)
        targets = ["n1:9100", "n2:9100", "10.0.0.7:9100", "[fd00::9]:9100"]
        self.assertEqual(watched.places({}, targets, known, {"n1": "10.9.9.9"}, []), {"n1:9100": "10.1.0.11", "n2:9100": "", "10.0.0.7:9100": "", "[fd00::9]:9100": ""})

    def test_slurm_helps_with_names_that_nobody_knows(self):
        errors = ['Get "http://n2:9100/metrics": dial tcp: lookup n2 on 10.0.0.53:53: no such host', "dial tcp: lookup N3: Temporary failure in name resolution", "context deadline exceeded"]
        unknown = watched.not_found(errors)
        self.assertEqual(unknown, {"n2", "n3"})
        slurm = {"n1": "10.1.0.11", "n2": "10.1.0.12", "n3": "n3"}
        now = watched.places({}, ["n1:9100", "n2:9100", "n3:9100"], {}, slurm, unknown)
        self.assertEqual(now, {"n1:9100": "", "n2:9100": "10.1.0.12", "n3:9100": ""})
        # It answers now, so nothing is unknown any more. The address stays, and follows Slurm.
        self.assertEqual(watched.places(now, now, {}, slurm, []), now)
        self.assertEqual(watched.places(now, now, {}, {**slurm, "n2": "10.1.0.99"}, [])["n2:9100"], "10.1.0.99")
        self.assertEqual(watched.places(now, now, {}, None, []), now)  # Somebody saves the settings, and nobody asks Slurm.
        self.assertEqual(watched.places(now, now, {}, {**slurm, "n2": "n2"}, [])["n2:9100"], "")

    def test_the_graphs_go_by_the_name(self):
        place = {"n1:9100": "10.1.0.11", "n2:9100": "", "n4:9100": "fd00::4"}
        groups = watched.groups("node-exporter", place)
        self.assertEqual(groups, [
            {"labels": {"job": "node-exporter"}, "targets": ["n2:9100"]},
            {"labels": {"job": "node-exporter", "instance": "n1:9100"}, "targets": ["10.1.0.11:9100"]},
            {"labels": {"job": "node-exporter", "instance": "n4:9100"}, "targets": ["[fd00::4]:9100"]},
        ])
        self.assertEqual(watched.entries(groups), place)
        self.assertEqual(watched.groups("node-exporter", {}), [])
        self.assertEqual(watched.entries([{"labels": {"d_aquila_role": "node"}, "targets": ["n1:9100"]}]), {"n1:9100": ""})


if __name__ == "__main__":
    unittest.main()
