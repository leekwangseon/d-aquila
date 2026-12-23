"""Checks of the settings file, also of files that older versions wrote. They need neither root nor Slurm."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from backend import d_aquila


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

    def save_on_the_screen(self, **values) -> dict:
        request = d_aquila.PrometheusConfigRequest(**values)
        with mock.patch.object(d_aquila, "session_user", return_value="root"), mock.patch.object(d_aquila, "require_permission"), mock.patch.object(
            d_aquila, "prometheus_test", return_value={"ok": True}
        ), mock.patch.object(d_aquila, "audit"):
            return d_aquila.set_prometheus_config(request, "session")["prometheus"]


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
        saved = self.save_on_the_screen(url="http://monitor.example.org:9090/", node_targets=["n1:9100"])
        self.assertEqual((saved["url"], saved["node_targets"]), ("http://monitor.example.org:9090", ["n1:9100"]))
        self.assertEqual(self.start("http://localhost:9091"), "http://monitor.example.org:9090")

    def test_the_same_address_on_the_screen_follows_the_installation(self):
        self.start("http://localhost:9090")
        saved = self.save_on_the_screen(url="http://localhost:9090", node_targets=["n1:9100"])
        self.assertEqual(saved["url"], "http://localhost:9090")
        self.assertEqual(self.start("http://localhost:9091"), "http://localhost:9091")
        self.assertEqual(d_aquila.get_prometheus_config()["prometheus"], {"url": "http://localhost:9091", "node_targets": ["n1:9100"], "dcgm_targets": [], "ipmi_targets": []})


class WatchedNodes(SettingsFile):
    """The installer writes the nodes of Slurm into the lists of Prometheus. The settings screen must not lose them."""

    def install(self, *nodes: str) -> None:
        """What setup-exporters.sh writes with every installation and update, and the start of D-aquila after it."""
        for job, role, port in (("node-exporter", "node", 9100), ("dcgm-exporter", "gpu", 9400)):
            path = d_aquila.target_file(job)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps([{"labels": {"d_aquila_role": role}, "targets": [f"{node}:{port}" for node in nodes]}]), encoding="utf-8")
        d_aquila.target_file("ipmi-exporter").write_text("[]", encoding="utf-8")
        self.start("http://localhost:9090")
        d_aquila.keep_added_targets()

    def screen(self) -> dict:
        return d_aquila.get_prometheus_config()["prometheus"]

    def files(self) -> list[bytes]:
        return [d_aquila.target_file(job).read_bytes() for job in d_aquila.EXPORTERS.values()]

    def test_the_screen_shows_what_the_installer_found(self):
        self.install("n1", "n2")
        self.assertEqual((self.screen()["node_targets"], self.screen()["dcgm_targets"], self.screen()["ipmi_targets"]), (["n1:9100", "n2:9100"], ["n1:9400", "n2:9400"], []))

    def test_saving_another_address_keeps_the_nodes(self):
        self.install("n1", "n2")
        before = self.files()
        self.save_on_the_screen(**{**self.screen(), "url": "http://monitor.example.org:9090"})
        self.assertEqual(self.files(), before)

    def test_applying_keeps_the_nodes(self):
        self.install("n1", "n2")
        before = self.files()
        with mock.patch.object(d_aquila, "session_user", return_value="root"), mock.patch.object(d_aquila, "require_permission"), mock.patch.object(
            d_aquila, "reload_prometheus", return_value={"ok": True}
        ), mock.patch.object(d_aquila, "audit"):
            self.assertTrue(d_aquila.apply_prometheus_config("session")["reload"]["ok"])
        self.assertEqual(self.files(), before)

    def test_an_update_keeps_what_was_added_and_follows_slurm(self):
        self.install("n1", "n2")
        self.save_on_the_screen(**{**self.screen(), "node_targets": ["n1:9100", "n2:9100", "storage:9100"], "ipmi_targets": ["bmc:9290"]})
        self.assertEqual((self.screen()["node_targets"], self.screen()["ipmi_targets"]), (["n1:9100", "n2:9100", "storage:9100"], ["bmc:9290"]))
        self.install("n2", "n3")
        self.assertEqual((self.screen()["node_targets"], self.screen()["dcgm_targets"], self.screen()["ipmi_targets"]), (["n2:9100", "n3:9100", "storage:9100"], ["n2:9400", "n3:9400"], ["bmc:9290"]))

    def test_what_was_added_can_be_removed_again(self):
        self.install("n1")
        self.save_on_the_screen(**{**self.screen(), "node_targets": ["n1:9100", "storage:9100"]})
        self.save_on_the_screen(**{**self.screen(), "node_targets": ["n1:9100"]})
        self.install("n1")
        self.assertEqual(self.screen()["node_targets"], ["n1:9100"])

    def test_empty_lists_of_an_older_version_remove_nothing(self):
        self.path.write_text(json.dumps({"prometheus": {"url": "http://localhost:9090", "node_targets": [], "dcgm_targets": [], "ipmi_targets": []}}), encoding="utf-8")
        self.install("n1")
        self.assertEqual(self.screen()["node_targets"], ["n1:9100"])

    def test_a_broken_list_does_not_stop_the_start(self):
        self.install("n1")
        d_aquila.target_file("node-exporter").write_text("{", encoding="utf-8")
        d_aquila.keep_added_targets()
        self.assertEqual(self.screen()["node_targets"], [])


if __name__ == "__main__":
    unittest.main()
