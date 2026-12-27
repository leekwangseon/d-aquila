"""Checks of who gets into the lists of D-aquila's own Prometheus, and under which address."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path

from fastapi import HTTPException

from backend import d_aquila, watched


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


class Typed(unittest.TestCase):
    """Many servers in one word. The page and the script for the servers have the same rule."""

    def test_ranges_become_names(self):
        for text, names in (
            ("n1", ["n1"]), ("gpu[08-10,12], nas1\n10.0.0.5:9200", ["gpu08", "gpu09", "gpu10", "gpu12", "nas1", "10.0.0.5:9200"]), ("r[1-2]n[1-2].lab:9200", ["r1n1.lab:9200", "r1n2.lab:9200", "r2n1.lab:9200", "r2n2.lab:9200"]),
            ("[fe80::1]:9100, [::1]", ["[fe80::1]:9100", "[::1]"]), ("", []), ("[10]", ["10"]), ("[10.0.0.5]", ["[10.0.0.5]"]), ("n1, n[1-2]", ["n1", "n2"]),
        ):
            self.assertEqual(watched.typed(text), (names, "", False), text)

    def test_what_is_no_server_is_said(self):
        for text, wrong in (("n1, a;b", "a;b"), ("gpu[a-b]", "gpu[a-b]"), ("gpu 01", "gpu 01"), ("gpu[5-2]", "gpu[5-2]"), ("gpu[1-5000]", "gpu[1-5000]"), ("r[1-999]n[1-999]", "r[1-999]n[1-999]"), ("gpu[1-", "gpu[1-"), ("n[1-2]:x", "n[1-2]:x"), (f"n[{'9' * 6000}]", f"n[{'9' * 6000}]")):
            self.assertEqual(watched.typed(text), ([], wrong, False), text[:40])

    def test_too_many_at_once_is_said_as_that(self):
        self.assertEqual(watched.typed("gpu[1-1500], cpu[1-1000]"), ([], "", True))
        self.assertEqual(watched.typed("gpu[1-1500], cpu[1-1000], a;b"), ([], "a;b", False))
        self.assertEqual(len(watched.typed("gpu[1-1500], gpu[501-2000]")[0]), 2000)
        with self.assertRaises(HTTPException) as refused:
            d_aquila.typed_targets(["n1:9100", "gpu[1-1500], cpu[1-1000]"], 9100)
        self.assertEqual((refused.exception.status_code, refused.exception.detail), (400, "한 번에 2000대까지 더할 수 있습니다. 나누어 더하세요."))
        # What stands on the list already may be more. It could not be saved any more otherwise.
        self.assertEqual(len(d_aquila.typed_targets([*(f"n{number}:9100" for number in range(3000)), "gpu[1-20]"], 9100)), 3020)

    @unittest.skipUnless(shutil.which("node"), "needs node")
    def test_the_page_reads_and_writes_them_the_same_way(self):
        texts = ["n1", "gpu[08-10,12], nas1\n10.0.0.5:9200", "r[1-2]n[1-2].lab:9200", "[fe80::1]:9100, [::1]", "", "n1, a;b", "gpu 01", "gpu[a-b]", "gpu[5-2]", "gpu[1-5000]", "r[1-999]n[1-999]", "gpu[1-", "n[1-2]:x", "[10]", "[10]:9200", "[fe]", "[10.0.0.5]", "gpu[1-1500], cpu[1-1000]", "gpu[1-1500], cpu[1-1000], a;b", "gpu[1-1500], gpu[501-2000]"]
        program = (Path(__file__).resolve().parents[1] / "ranges.js").read_text(encoding="utf-8")
        said = subprocess.run(["node", "-"], input=f"""
          const t = (texts, ...values) => (typeof texts === "string" ? texts : texts.raw.reduce((all, text, index) => all + values[index - 1] + text));
          {program}
          const folded = [["gpu03", "gpu01", "gpu02", "gpu07", "nas1", "mds"], ["n9", "n10", "n11"], ["n09.lab", "n10.lab"], ["10.0.0.5", "10.0.0.6"], ["n1-ib0", "n2-ib0"], []].map(foldServers);
          console.log(JSON.stringify([{json.dumps(texts)}.map(unfoldServers), folded, aboutTyped("gpu[01-20], nas1"), aboutTyped("n1"), aboutTyped("n1, a;b"), aboutTyped("gpu[1-"), aboutTyped("gpu[1-1500], cpu[1-1000]")]));
        """, capture_output=True, encoding="utf-8", timeout=30)
        self.assertEqual(said.stderr, "")
        found, folded, *about = json.loads(said.stdout)
        for text, one in zip(texts, found):
            names, wrong, many = watched.typed(text)
            self.assertEqual((one["wrong"], one["many"]), (wrong, many), text)
            if not wrong and not many:
                self.assertEqual(one["names"], names, text)
        self.assertEqual(folded, ["'gpu[01-03,07]' mds nas1", "'n[9-11]'", "'n[09-10].lab'", "10.0.0.5 10.0.0.6", "n1-ib0 n2-ib0", ""])
        self.assertEqual(about, [["", "21대를 더합니다: gpu01, gpu02 … nas1"], ["", ""], ["bad", "서버 이름이나 IP 주소만 적으세요: a;b"], ["bad", "이렇게 적으세요: gpu[01-20]. 한 번에 2000대까지 됩니다."],
                                 ["bad", "모두 2500대입니다. 한 번에 2000대까지 더할 수 있습니다. 나누어 더하세요."]])

    def test_the_field_takes_as_long_a_list_as_the_server(self):
        """The browser cut a longer one without a word, and the last name could become another server."""
        settings = (Path(__file__).resolve().parents[1] / "settings.js").read_text(encoding="utf-8")
        self.assertNotIn("maxlength", re.search(r"<input id=\"add-\$\{key\}\".*?/>", settings)[0])


if __name__ == "__main__":
    unittest.main()
