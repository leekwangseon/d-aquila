"""Checks of the settings file, also of files that older versions wrote. They need neither root nor Slurm."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from backend import d_aquila


class PrometheusAddress(unittest.TestCase):
    """The installer finds Prometheus and may find it elsewhere next time. Only another address is a choice of the administrator."""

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


if __name__ == "__main__":
    unittest.main()
