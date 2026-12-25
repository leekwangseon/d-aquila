"""Tests for the cards of all makers. The questions were also asked once to a real Prometheus with made-up exporters of every kind."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from backend import gpu_makers
from backend.d_aquila import parse_gres_total


def there(*names):
    cards = gpu_makers.Cards()
    cards.look({"metric": {"__name__": gpu_makers.EXPORTERS[name].usage[0][0]}, "value": [0, "8"]} for name in names)
    return cards


class QuestionTests(unittest.TestCase):
    def test_one_maker(self):
        """Before the first look, and where nothing is known, the questions are those for the most common exporter."""
        for cards in (gpu_makers.Cards(), there("dcgm")):
            self.assertEqual(cards.ask("avg by ({server}) (avg_over_time({usage}[{window}]))"), "avg by (instance, Hostname) (avg_over_time(DCGM_FI_DEV_GPU_UTIL[{window}]))")
            self.assertEqual(cards.ask("max by ({card}) ({heat})"), "max by (instance, Hostname, gpu, modelName) (DCGM_FI_DEV_GPU_TEMP)")
            self.assertEqual(cards.ask("max({every heat})"), "max(max by (instance, Hostname, gpu, modelName) (DCGM_FI_DEV_GPU_TEMP))")
        self.assertEqual(there("dcgm").ask('up{job="node"}'), 'up{job="node"}')

    def test_names_and_units_of_the_others(self):
        self.assertEqual(there("nvidia_smi").ask("avg by ({server}) ({usage})"), "100 * avg by (instance) (nvidia_smi_utilization_gpu_ratio)")
        self.assertEqual(there("amd").ask("max by ({server}) (max_over_time({heat}[1h]))"),
                         "max by (instance, hostname) (max_over_time(gpu_edge_temperature[1h])) or max by (instance, hostname) (max_over_time(gpu_junction_temperature[1h]))")
        self.assertEqual(there("intel").ask("max by ({server}) ({heat})"), 'max by (instance, node) (xpum_temperature_celsius{location="gpu"})')

    def test_what_nobody_measures_has_no_answer(self):
        self.assertEqual(there("drm").ask("max({every heat})"), "max((vector(0) > 1))")
        self.assertEqual(there("drm").ask("max by ({server}) ({heat})"), gpu_makers.NOTHING)
        self.assertEqual(there("intel").drivers(), [])

    def test_two_makers_in_one_cluster(self):
        cards = there("amd", "dcgm")
        self.assertEqual(cards.ask("avg by ({server}) ({usage})"), "avg by (instance, Hostname) (DCGM_FI_DEV_GPU_UTIL) or avg by (instance, hostname) (gpu_gfx_activity)")
        self.assertRegex(cards.ask("count({every usage} > 0)"), r"^count\(\(label_replace\(.*\) or on \(server_\) label_replace\(.*\)\) > 0\)$")

    def test_a_maker_that_was_there_once_stays_in_the_graphs(self):
        cards = there("dcgm")
        cards.look([])
        self.assertEqual(cards.there, ["dcgm"])
        cards.look([{"metric": {"__name__": "gpu_gfx_activity"}}])
        self.assertEqual(cards.there, ["dcgm", "amd"])

    def test_whose_card_it_is(self):
        known = gpu_makers.names_of_cards([{"metric": {"uuid": "GPU-AB-1", "index": "3", "name": "NVIDIA RTX 6000"}}])
        for labels, card in (
            ({"Hostname": "gpu01", "gpu": "7", "modelName": "NVIDIA H200"}, ("gpu01", "7", "NVIDIA H200")),
            ({"hostname": "gpu02", "gpu_id": "0", "card_model": "MI300X"}, ("gpu02", "0", "MI300X")),
            ({"node": "gpu03", "uuid": "x", "dev_file": "card1", "dev_name": "Max 1550"}, ("gpu03", "1", "Max 1550")),
            ({"uuid": "ab-1"}, ("", "3", "NVIDIA RTX 6000")),
            ({"card": "card2"}, ("", "2", "")),
            ({}, ("", "0", "")),
        ):
            self.assertEqual((gpu_makers.server_in(labels), gpu_makers.card_in(labels, known), gpu_makers.model_of(labels, known)), card)


class KernelTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def card(self, number, **files):
        for name, text in files.items():
            place = self.root / f"card{number}" / "device" / name.replace("__", "/")
            place.parent.mkdir(parents=True, exist_ok=True)
            place.write_text(f"{text}\n", encoding="utf-8")

    def test_the_cards_of_this_server(self):
        self.card(0, vendor="0x1a03")  # The chip of the board management draws the picture of the screen.
        self.card(1, gpu_busy_percent=40, mem_info_vram_total=64 << 30, mem_info_vram_used=16 << 30, hwmon__hwmon3__temp1_input=61000, hwmon__hwmon3__power1_average=250000000, product_name="Instinct MI210")
        self.card(10, gpu_busy_percent=0, mem_info_vram_total=64 << 30, mem_info_vram_used=0, hwmon__hwmon4__temp1_input=30000, hwmon__hwmon4__power1_input=40000000)
        self.card(2, gpu_busy_percent=3, mem_info_vram_total=512 << 20, mem_info_vram_used=0)
        (self.root / "card1-DP-1").mkdir()
        cards = gpu_makers.in_the_kernel(self.root)
        self.assertEqual([(card["index"], card["name"], card["utilization_percent"], card["temperature_celsius"], card["power_watts"], card["memory_used_mib"]) for card in cards],
                         [(0, "Instinct MI210", 40, 61.0, 250.0, 16384), (1, "AMD GPU", 0, 30.0, 40.0, 0)])
        self.assertEqual(gpu_makers.summary(cards), {"count": 2, "avg_utilization_percent": 20.0, "max_temperature_celsius": 61.0, "total_power_watts": 290.0, "memory_total_mib": 131072, "memory_used_mib": 16384})

    def test_a_server_without_any(self):
        self.assertEqual(gpu_makers.in_the_kernel(self.root / "nothing"), [])
        self.assertEqual(gpu_makers.summary([])["count"], 0)


class SlurmTests(unittest.TestCase):
    def test_all_kinds_of_cards_of_a_node_count(self):
        for text, count in (("gpu:4", 4), ("gpu:a100:8(S:0-1)", 8), ("gpu:a100:4(S:0),gpu:a30:2(S:1)", 6), ("gpu:mi300x:8(S:0-1),shard:32", 8), ("(null)", 0), ("", 0), ("shard:gpu:3", 0)):
            self.assertEqual(parse_gres_total(text), count, text)


if __name__ == "__main__":
    unittest.main()
