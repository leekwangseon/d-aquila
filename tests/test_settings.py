"""Checks of the settings file, also of files that older versions wrote. They need neither root nor Slurm."""

from __future__ import annotations

import json
import os
import re
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from fastapi import HTTPException

from backend import accounts, d_aquila, mode


class SettingsFile(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "d-aquila-config.json"
        for name, value in {"GENERATED_DIR": Path(folder.name), "CONFIG_PATH": self.path, "RUNTIME_CONFIG": {}}.items():
            patch = mock.patch.object(d_aquila, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def start(self, address: str) -> str:
        """Start D-aquila as the installer set it up, and say which Prometheus it asks."""
        patch = mock.patch.object(d_aquila, "PROMETHEUS_URL", address)
        patch.start()
        self.addCleanup(patch.stop)
        d_aquila.RUNTIME_CONFIG.clear()
        d_aquila.RUNTIME_CONFIG.update(d_aquila.load_runtime_config())
        return d_aquila.prometheus_base_url()

    def save_on_the_screen(self, function, request) -> dict:
        with mock.patch.object(d_aquila, "session_user", return_value="root"), mock.patch.object(d_aquila, "has_permission", return_value=True), mock.patch.object(
            d_aquila, "prometheus_test", return_value={"ok": True, "detail": ""}
        ), mock.patch.object(d_aquila, "audit"):
            return function(request, "session")

    def save_address(self, address: str) -> str:
        return self.save_on_the_screen(d_aquila.set_prometheus_address, d_aquila.AddressRequest(url=address))["url"]

    def save_servers(self, **lists) -> dict:
        return self.save_on_the_screen(d_aquila.set_prometheus_config, d_aquila.WatchedServersRequest(**{**self.screen(), **lists}))["prometheus"]

    def screen(self) -> dict:
        return d_aquila.get_prometheus_config()["prometheus"]


class AfterARestart(SettingsFile):
    def test_everything_that_a_screen_saves_is_there_again(self):
        saved = set(re.findall(r'RUNTIME_CONFIG\["(\w+)"\] = ', Path(d_aquila.__file__).read_text(encoding="utf-8")))
        self.assertIn("storage_arrays", saved)
        self.start("http://localhost:9090")
        self.assertEqual(saved - set(d_aquila.RUNTIME_CONFIG), set())
        array = {"name": "me5-1", "address": "192.0.2.7", "username": "monitor", "password": "secret"}
        d_aquila.RUNTIME_CONFIG["storage_arrays"] = [array]
        d_aquila.save_runtime_config()
        self.start("http://localhost:9090")
        self.assertEqual(saved - set(d_aquila.RUNTIME_CONFIG), set())
        self.assertEqual(d_aquila.typed_arrays(), [array])


class PrometheusAddress(SettingsFile):
    """The installer finds Prometheus and may find it elsewhere next time. Only another address is a choice of the administrator."""

    def test_saving_other_settings_does_not_fix_the_address(self):
        self.assertEqual(self.start("http://localhost:9090"), "http://localhost:9090")
        d_aquila.save_runtime_config()
        self.assertEqual(self.start("http://localhost:9091"), "http://localhost:9091")

    def test_a_file_of_an_older_version_does_not_fix_it_either(self):
        self.path.write_text(json.dumps({"prometheus": {"url": "http://localhost:9090"}, "job_policy": {"enabled": True}}), encoding="utf-8")
        self.assertEqual(self.start("http://localhost:9091"), "http://localhost:9091")

    def test_another_address_on_the_screen_stays(self):
        self.start("http://localhost:9090")
        self.assertEqual(self.save_address("http://monitor.example.org:9090/"), "http://monitor.example.org:9090")
        self.save_servers(node_targets=["n1:9100"])
        self.assertEqual(self.start("http://localhost:9091"), "http://monitor.example.org:9090")
        self.assertEqual(self.save_address(""), "http://localhost:9091")
        self.assertEqual(self.start("http://localhost:9092"), "http://localhost:9092")

    def test_the_same_address_on_the_screen_follows_the_installation(self):
        self.start("http://localhost:9090")
        self.assertEqual(self.save_address("http://localhost:9090"), "http://localhost:9090")
        self.save_servers(node_targets=["n1:9100"])
        self.assertEqual(self.start("http://localhost:9091"), "http://localhost:9091")
        self.assertEqual(self.screen(), {"node_targets": ["n1:9100"], "dcgm_targets": [], "ipmi_targets": []})

    def test_an_address_that_does_not_answer_is_refused(self):
        self.start("http://localhost:9090")
        for address in ("monitor:9090", "ftp://monitor"):
            with self.assertRaises(HTTPException):
                self.save_address(address)
        with mock.patch.object(d_aquila, "session_user", return_value="root"), mock.patch.object(d_aquila, "has_permission", return_value=True):
            with self.assertRaises(HTTPException) as caught:
                d_aquila.set_prometheus_address(d_aquila.AddressRequest(url="http://127.0.0.1:1"), "session")
        self.assertIn("포트", caught.exception.detail)
        self.assertEqual(d_aquila.prometheus_base_url(), "http://localhost:9090")

    def test_somebody_elses_prometheus_has_an_address_of_its_own(self):
        # Full first, then only watching: the address of D-aquila's own Prometheus must not come along.
        self.start("http://localhost:9090")
        self.save_address("http://own.example.org:9090")
        with mock.patch.object(d_aquila, "MODE", mode.Mode(name="monitor", collects=False)):
            self.assertEqual(self.start("http://localhost:9095"), "http://localhost:9095")
            self.save_address("http://theirs.example.org:9090")
            self.assertEqual(self.start("http://localhost:9095"), "http://theirs.example.org:9090")
        self.assertEqual(self.start("http://localhost:9090"), "http://own.example.org:9090")


class WatchedNodes(SettingsFile):
    """The nodes of Slurm get into the lists of Prometheus by themselves. The settings screen must not lose them."""

    def setUp(self):
        super().setUp()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.hosts = Path(folder.name) / "etc" / "hosts"
        self.hosts.parent.mkdir()
        self.hosts.write_text("127.0.0.1 localhost\n", encoding="utf-8")
        patch = mock.patch.object(d_aquila.accounts, "host_root", return_value=folder.name)
        patch.start()
        self.addCleanup(patch.stop)

    def install(self, *nodes: str) -> None:
        """What setup-exporters.sh writes with every installation and update, and the start of D-aquila after it."""
        for job, role, port in (("node-exporter", "node", 9100), ("dcgm-exporter", "gpu", 9400)):
            path = d_aquila.target_file(job)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps([{"labels": {"d_aquila_role": role}, "targets": [f"{node}:{port}" for node in nodes]}]), encoding="utf-8")
        d_aquila.target_file("ipmi-exporter").write_text("[]", encoding="utf-8")
        self.start("http://localhost:9090")
        d_aquila.keep_added_targets()

    def slurm_has(self, *nodes: str, gpus: tuple[str, ...] = (), errors: tuple[str, ...] = (), addresses: dict[str, str] | None = None, storage: dict[str, str] | None = None) -> list[dict]:
        """D-aquila looks at Slurm and the storage, which it does every 30 seconds. Returns what it wrote into the change log."""
        rows = [{"name": node, "addr": (addresses or {}).get(node, node), "gpu_total": 4 if node in gpus else 0} for node in nodes]
        with mock.patch.object(d_aquila, "audit") as audit:
            d_aquila.follow_servers(rows, [{"name": name, "address": address} for name, address in (storage or {}).items()], errors)
        return [call.args for call in audit.call_args_list]

    def files(self) -> list[bytes]:
        return [d_aquila.target_file(job).read_bytes() for job in d_aquila.EXPORTERS.values()]

    def test_the_screen_shows_what_the_installer_found(self):
        self.install("n1", "n2")
        self.assertEqual((self.screen()["node_targets"], self.screen()["dcgm_targets"], self.screen()["ipmi_targets"]), (["n1:9100", "n2:9100"], ["n1:9400", "n2:9400"], []))

    def test_saving_another_address_keeps_the_nodes(self):
        self.install("n1", "n2")
        before = self.files()
        self.save_address("http://monitor.example.org:9090")
        self.save_servers()
        self.assertEqual(self.files(), before)

    def test_another_prometheus_does_not_know_the_lists(self):
        def read(folder):
            answer = {"activeTargets": [{"discoveredLabels": {"job": "x"}}, {"discoveredLabels": {"__meta_filepath": f"{folder}/node-exporter.json"}}]}
            with mock.patch.object(d_aquila, "prometheus", return_value=answer):
                return d_aquila.get_prometheus_config()["read"]

        self.install("n1")
        # Prometheus looks at the lists every 30 seconds, so nothing is said about a list that was just written.
        self.assertTrue(read("/etc/other"))
        long_ago = time.time() - 600
        for job in d_aquila.EXPORTERS.values():
            os.utime(d_aquila.target_file(job), (long_ago, long_ago))
        self.assertFalse(read("/etc/other"))
        self.assertTrue(read("/etc/prometheus/file_sd"))
        self.assertTrue(read("/opt/d-aquila/generated/prometheus/file_sd"))
        with mock.patch.object(d_aquila, "prometheus", side_effect=HTTPException(503, "away")):
            self.assertTrue(d_aquila.get_prometheus_config()["read"])

    def test_a_name_is_enough(self):
        self.install("n1")
        saved = self.save_servers(node_targets=["n1", "storage", "10.0.0.7", "[fe80::1]", "other:9200"], ipmi_targets=["n1-bmc"])
        self.assertEqual(saved["node_targets"], ["10.0.0.7:9100", "[fe80::1]:9100", "n1:9100", "other:9200", "storage:9100"])
        self.assertEqual((saved["dcgm_targets"], saved["ipmi_targets"]), (["n1:9400"], ["n1-bmc:9290"]))

    def test_a_new_server_gets_the_port_of_the_others(self):
        self.install("n1", "n2")
        self.save_servers(node_targets=["n1:9200", "n2:9200"])
        self.assertEqual(d_aquila.get_prometheus_config()["ports"]["node_targets"], 9200)
        self.assertEqual(self.save_servers(node_targets=["n1:9200", "n2:9200", "n3"])["node_targets"], ["n1:9200", "n2:9200", "n3:9200"])

    def test_what_is_no_server_is_refused(self):
        self.install("n1")
        for wrong in ("http://n2:9100", "gpu 01", "n2:port"):
            with self.assertRaises(HTTPException) as caught:
                self.save_servers(node_targets=["n1", wrong])
            self.assertIn(wrong, caught.exception.detail)
        self.assertEqual(self.screen()["node_targets"], ["n1:9100"])

    def test_an_update_keeps_what_was_added_and_follows_slurm(self):
        self.install("n1", "n2")
        self.save_servers(node_targets=["n1:9100", "n2:9100", "storage:9100"], ipmi_targets=["bmc:9290"])
        self.assertEqual((self.screen()["node_targets"], self.screen()["ipmi_targets"]), (["n1:9100", "n2:9100", "storage:9100"], ["bmc:9290"]))
        self.install("n2", "n3")
        self.assertEqual((self.screen()["node_targets"], self.screen()["dcgm_targets"], self.screen()["ipmi_targets"]), (["n2:9100", "n3:9100", "storage:9100"], ["n2:9400", "n3:9400"], ["bmc:9290"]))

    def test_what_was_added_can_be_removed_again(self):
        self.install("n1")
        self.save_servers(node_targets=["n1:9100", "storage:9100"])
        self.save_servers(node_targets=["n1:9100"])
        self.install("n1")
        self.assertEqual(self.screen()["node_targets"], ["n1:9100"])

    def test_a_new_node_comes_in_by_itself(self):
        self.install("n1")
        self.assertEqual(self.slurm_has("n1", "n2", "g1", gpus=("n1", "g1")), [("prometheus.follow", None, {"added": ["g1:9100", "g1:9400", "n2:9100"], "removed": []})])
        self.assertEqual((self.screen()["node_targets"], self.screen()["dcgm_targets"]), (["g1:9100", "n1:9100", "n2:9100"], ["g1:9400", "n1:9400"]))
        before = self.files()
        self.assertEqual((self.slurm_has("n1", "n2", "g1", gpus=("n1", "g1")), self.files()), ([], before))
        self.assertEqual(self.slurm_has("n1", "n2"), [("prometheus.follow", None, {"added": [], "removed": ["g1:9100", "g1:9400", "n1:9400"]})])

    def test_nothing_is_written_down_that_nobody_chose(self):
        self.install("n1")
        self.slurm_has("n1", "n2")
        self.assertFalse(self.path.exists())

    def test_what_was_taken_out_stays_out_also_after_an_update(self):
        self.install("n1", "n2")
        self.save_servers(node_targets=["n1:9100"])
        for _ in range(2):
            self.slurm_has("n1", "n2", "n3", gpus=("n2",))
            self.assertEqual((self.screen()["node_targets"], self.screen()["dcgm_targets"]), (["n1:9100", "n3:9100"], ["n2:9400"]))
            self.install("n1", "n2", "n3")
            self.assertEqual(self.screen()["node_targets"], ["n1:9100", "n3:9100"])
        self.save_address("http://monitor.example.org:9090")
        self.slurm_has("n1", "n2", "n3")
        self.assertEqual(self.screen()["node_targets"], ["n1:9100", "n3:9100"])
        self.save_servers(node_targets=["n1", "n2", "n3"])
        self.slurm_has("n2", "n3")
        self.assertEqual(self.screen()["node_targets"], ["n2:9100", "n3:9100"])

    def test_a_list_that_somebody_is_still_changing(self):
        self.install("n1", "n2")
        shown = self.screen()
        self.slurm_has("n1", "n2", "n3")
        self.save_servers(**{**shown, "node_targets": ["n1", "storage"]}, before=shown)
        self.assertEqual(self.screen()["node_targets"], ["n1:9100", "n3:9100", "storage:9100"])

    def test_all_servers_in_the_file_of_an_older_version(self):
        # It wrote down whole lists, so nobody can say what was added by hand. A node of Slurm was not.
        lists = {"node_targets": ["n1:9100", "n2:9100", "storage:9100"], "dcgm_targets": [], "ipmi_targets": ["bmc:9290"]}
        self.path.write_text(json.dumps({"prometheus": {"url": "http://localhost:9090", **lists}}), encoding="utf-8")
        self.install("n1", "n2")
        self.slurm_has("n1", "n2")
        self.slurm_has("n1")
        self.assertEqual((self.screen()["node_targets"], self.screen()["ipmi_targets"]), (["n1:9100", "storage:9100"], ["bmc:9290"]))

    def test_a_node_is_found_without_a_new_start(self):
        """Prometheus keeps the /etc/hosts of its start, so D-aquila writes the address into the list. The graphs keep the name."""
        self.install("n1")
        self.hosts.write_text("10.1.0.11 n1\n10.1.0.12 n2\n", encoding="utf-8")
        self.slurm_has("n1", "n2", "n3", addresses={"n3": "10.1.0.13"})
        file = d_aquila.target_file("node-exporter")
        asked = lambda: {target: group["labels"].get("instance") for group in json.loads(file.read_text(encoding="utf-8")) for target in group["targets"]}  # noqa: E731
        self.assertEqual(asked(), {"n3:9100": None, "10.1.0.11:9100": "n1:9100", "10.1.0.12:9100": "n2:9100"})
        self.assertEqual(self.screen()["node_targets"], ["n1:9100", "n2:9100", "n3:9100"])
        self.hosts.write_text("10.1.0.11 n1\n10.1.0.99 n2\n", encoding="utf-8")
        self.assertEqual(self.slurm_has("n1", "n2", "n3", addresses={"n3": "10.1.0.13"}, errors=("dial tcp: lookup n3: no such host",)), [])
        after = {"10.1.0.11:9100": "n1:9100", "10.1.0.99:9100": "n2:9100", "10.1.0.13:9100": "n3:9100"}
        self.assertEqual(asked(), after)
        self.save_servers()
        self.assertEqual(asked(), after)

    def test_the_servers_of_the_storage_come_in_too(self):
        self.install("n1")
        storage = {"mds01": "10.1.0.21", "oss01": "10.1.0.31", "N1": "10.1.0.1"}  # The last one is a node of Slurm as well.
        self.assertEqual(self.slurm_has("n1", storage=storage, gpus=("n1",)), [("prometheus.follow", None, {"added": ["mds01:9100", "oss01:9100"], "removed": []})])
        self.assertEqual(self.screen()["dcgm_targets"], ["n1:9400"])
        self.save_servers(node_targets=["n1:9100", "mds01:9100"])
        self.assertEqual(self.slurm_has("n1", storage=storage, gpus=("n1",)), [])
        self.install("n1")
        self.slurm_has("n1", storage=storage, gpus=("n1",))
        self.assertEqual(self.screen()["node_targets"], ["mds01:9100", "n1:9100"])

    def test_a_server_without_slurm(self):
        self.install("localhost", "gpu7")
        self.assertEqual(self.slurm_has(), [])
        self.assertEqual(self.slurm_has(storage={"mds01": "10.1.0.21", "oss01": "10.1.0.31"}), [("prometheus.follow", None, {"added": ["mds01:9100", "oss01:9100"], "removed": []})])
        self.save_servers(node_targets=["localhost:9100", "gpu7:9100", "mds01:9100"])
        for _ in range(2):
            self.assertEqual(self.slurm_has(storage={"mds01": "10.1.0.21", "oss01": "10.1.0.31"}), [])
        self.assertEqual(self.screen()["node_targets"], ["gpu7:9100", "localhost:9100", "mds01:9100"])

    def test_empty_lists_of_an_older_version_remove_nothing(self):
        self.path.write_text(json.dumps({"prometheus": {"url": "http://localhost:9090", "node_targets": [], "dcgm_targets": [], "ipmi_targets": []}}), encoding="utf-8")
        self.install("n1")
        self.assertEqual(self.screen()["node_targets"], ["n1:9100"])

    def test_a_broken_list_does_not_stop_the_start(self):
        self.install("n1")
        d_aquila.target_file("node-exporter").write_text("{", encoding="utf-8")
        d_aquila.keep_added_targets()
        self.assertEqual(self.screen()["node_targets"], [])
        self.slurm_has("n1")
        self.assertEqual(self.screen()["node_targets"], ["n1:9100"])


class Place(SettingsFile):
    """The name of the cluster stands on the overview and in every mail."""

    def test_the_screen_has_the_last_word(self):
        self.start("http://localhost:9090")
        with mock.patch.object(d_aquila, "SITE_NAME", "Installed"), mock.patch.object(d_aquila, "SITE_FACILITY", "Room 1"):
            self.assertEqual(d_aquila.message_writer().place, "Installed")
            saved = self.save_on_the_screen(d_aquila.set_site, d_aquila.SiteRequest(name="  My \n cluster ", facility=""))["site"]
            self.assertEqual(saved, {"name": "My cluster", "facility": "Room 1"})
            self.assertEqual(d_aquila.message_writer().place, "My cluster")
            self.start("http://localhost:9090")
            self.assertEqual((d_aquila.site_location()["name"], d_aquila.site_location()["source"]), ("My cluster", "configured"))

    def test_the_name_of_the_installation_is_not_written_down_again(self):
        self.start("http://localhost:9090")
        with mock.patch.object(d_aquila, "SITE_NAME", "Installed"):
            self.save_on_the_screen(d_aquila.set_site, d_aquila.SiteRequest(name="Installed", facility="Room 2"))
        with mock.patch.object(d_aquila, "SITE_NAME", "Renamed"):
            self.assertEqual(d_aquila.written_site(), {"name": "Renamed", "facility": "Room 2"})


class Templates(SettingsFile):
    def save(self, **values) -> dict:
        request = d_aquila.JobTemplateRequest(**{"name": "x", "partition": "gpu", "cpu": 1, "gpu": 0, "memory": "4G", "time": "01:00:00", "script": "date", **values})
        return self.save_on_the_screen(d_aquila.save_job_template, request)["template"]

    def names(self) -> list[str]:
        return [item["name"] for item in d_aquila.get_job_templates()["templates"]]

    def test_two_korean_names_do_not_overwrite_each_other(self):
        self.start("http://localhost:9090")
        before = self.names()
        first, second = self.save(name="GPU 학습"), self.save(name="GPU 추론")
        self.assertNotEqual(first["id"], second["id"])
        self.assertEqual(sorted(self.names()), sorted([*before, "GPU 학습", "GPU 추론"]))
        # The same name again changes the one that is there, and so does its id under another name.
        self.assertEqual(self.save(name="GPU 학습", cpu=8)["id"], first["id"])
        self.save(id=first["id"], name="GPU 학습 (긴 것)")
        self.assertEqual(sorted(self.names()), sorted([*before, "GPU 학습 (긴 것)", "GPU 추론"]))

    def test_a_template_without_an_end_is_refused(self):
        self.start("http://localhost:9090")
        for values in ({"time": "00:00:00"}, {"memory": "0"}, {"time": "soon"}):
            with self.assertRaises(HTTPException, msg=str(values)):
                self.save(**values)

    def test_a_deleted_template_does_not_come_back(self):
        self.start("http://localhost:9090")
        names = [item["id"] for item in d_aquila.get_job_templates()["templates"]]
        self.assertTrue(names)
        for name in names:
            left = self.save_on_the_screen(lambda _request, session: d_aquila.delete_job_template(name, session), None)["templates"]
            self.assertNotIn(name, [item["id"] for item in left])
        with self.assertRaises(HTTPException):
            self.save_on_the_screen(lambda _request, session: d_aquila.delete_job_template(names[0], session), None)
        self.start("http://localhost:9090")
        self.assertEqual(d_aquila.get_job_templates()["templates"], [])


class Roles(SettingsFile):
    def setUp(self):
        super().setUp()
        self.start("http://localhost:9090")
        # What the server itself says about its accounts and groups.
        answers = {
            "getent passwd": "root:x:0:0:root:/root:/bin/bash\nsshd:x:110:65534::/run/sshd:/usr/sbin/nologin\nbackup:x:2000:2000::/:/usr/sbin/nologin\n"
            "hana:x:1001:1001:Hana Kim,,,:/home/hana:/bin/bash\nnobody:x:65534:65534:nobody:/:/bin/sh",
            "getent group": "root:x:0:\nadm:x:4:\nsudo:x:27:hana\nhana:x:1001:\nhpc-ops:x:1500:hana\nnogroup:x:65534:",
            "getent group -- sudo": "sudo:x:27:hana",
            "getent group -- hpc-ops": "hpc-ops:x:1500:hana",
            "getent group -- 1500": "hpc-ops:x:1500:hana",
        }
        patch = mock.patch.object(accounts, "_answer", side_effect=lambda command: answers.get(" ".join(command), ""))
        patch.start()
        self.addCleanup(patch.stop)

    def test_people_and_groups_to_choose_from(self):
        found = accounts.choices()
        self.assertEqual(found["users"], [{"name": "root", "full_name": "root"}, {"name": "hana", "full_name": "Hana Kim"}])
        self.assertEqual([group["name"] for group in found["groups"]], ["hpc-ops", "sudo"])

    def test_a_group_is_known_by_its_name_only(self):
        self.assertEqual([accounts.find_group(name) for name in ("hpc-ops", "1500", "nobody-knows", "-x", "")], ["hpc-ops", "", "", "", ""])

    def test_nobody_locks_themselves_out(self):
        model = d_aquila.default_access_model()
        with mock.patch.object(d_aquila, "session_user", return_value="hana"), mock.patch.object(d_aquila, "audit"), mock.patch.object(accounts, "find", return_value=None):
            d_aquila.RUNTIME_CONFIG["access_model"] = {**model, "admin_users": ["hana"]}
            with self.assertRaises(HTTPException) as caught:
                d_aquila.set_access_model(d_aquila.AccessModelRequest(**{**model, "admin_users": ["root"]}), "session")
            self.assertEqual(caught.exception.status_code, 400)
            self.assertEqual(d_aquila.RUNTIME_CONFIG["access_model"]["admin_users"], ["hana"])
            saved = d_aquila.set_access_model(d_aquila.AccessModelRequest(**{**model, "admin_users": ["root", "hana"]}), "session")
        self.assertEqual(saved["access_model"]["admin_users"], ["hana", "root"])

    def test_only_who_can_switch_jobs_on_hears_where(self):
        d_aquila.RUNTIME_CONFIG["job_policy"] = {**d_aquila.default_policy(), "enabled": False}
        said = {}
        for role in ("admin", "user"):
            with mock.patch.object(d_aquila, "session_user", return_value="hana"), mock.patch.object(d_aquila, "user_role", return_value=role), mock.patch.object(
                d_aquila, "slurm_account"
            ), mock.patch.object(d_aquila, "slurm_viewer"), mock.patch.object(d_aquila, "slurm_jobs"):
                said[role] = d_aquila.submit_options("session")["blocked"]
        self.assertIn("관리/설정", said["admin"])
        self.assertIn("관리자에게 요청", said["user"])

    def test_root_is_not_offered_the_files_that_nobody_opens_as_root(self):
        def account(name):
            if name == "gone":
                raise HTTPException(status_code=503, detail="The directory server does not answer.")
            return accounts.Account(name, 0 if name == "root" else 1000, 1000, (1000,), "/home/" + name, "/bin/bash", (name,))

        with mock.patch.object(accounts, "lookup_account", account), mock.patch.object(d_aquila, "AUTH_MODE", "pam"), mock.patch.object(d_aquila, "require_permission"):
            for mode_now, offered in ((mode.Mode(), [False, True, True]), (mode.read({"D_AQUILA_MODE": "monitor"}), [True, True, True])):
                with mock.patch.object(d_aquila, "MODE", mode_now):
                    self.assertEqual([not d_aquila.works_as_root(name) for name in ("root", "hana", "gone")], offered)
            self.assertEqual(d_aquila.file_account("hana").uid, 1000)
            with self.assertRaises(HTTPException) as refused:
                d_aquila.file_account("root")
        self.assertEqual(refused.exception.status_code, 403)


if __name__ == "__main__":
    unittest.main()
