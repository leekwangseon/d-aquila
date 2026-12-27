"""Tests for the cards of all makers. The questions were also asked once to a real Prometheus with made-up exporters of every kind."""

from __future__ import annotations

import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from backend import d_aquila, gpu_makers
from backend.slurm_jobs import cards_of_node, gres_gpus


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
        self.assertRegex(cards.ask("count({every usage} > 0)"), r"^count\(\(\(label_replace\([^()]*\([^()]*\) \(DCGM.*\)\) or \(label_replace\([^()]*\([^()]*\) \(gpu_gfx.*\)\)\) > 0\)$")
        self.assertNotIn("on (server_)", cards.ask("{every usage}"))  # A server can have cards of both.
        self.assertRegex(there("nvidia_smi", "dcgm").ask("{every usage}"), r"^\(\(label_replace\(.*\) or on \(server_\) label_replace\(.*\)\)\)$")  # The same cards twice.

    def test_every_row_says_whose_cards_it_is_about(self):
        usage, watts = "avg by ({server}) (avg_over_time({usage}[1h]))", "sum by ({server}) (max by ({card}) ({watts}))"
        self.assertEqual(there("dcgm").ask_apart(usage), there("dcgm").ask(usage))  # Nothing to put together.
        self.assertEqual(there("dcgm").ask_apart("up"), "up")
        self.assertEqual(there("dcgm", "drm").ask_apart(watts), there("dcgm").ask(watts))  # Only one of them knows it.
        self.assertEqual(there("nvidia_smi", "intel").ask_apart(usage), " or ".join((
            'label_replace(100 * avg by (instance) (avg_over_time(nvidia_smi_utilization_gpu_ratio[1h])), "asked_", "nvidia_smi avg", "instance", ".*")',
            'label_replace(count by (instance) (avg_over_time(nvidia_smi_utilization_gpu_ratio[1h])), "asked_", "nvidia_smi count", "instance", ".*")',
            'label_replace(100 * avg by (instance, node) (avg_over_time(xpum_engine_ratio[1h])), "asked_", "intel avg", "instance", ".*")',
            'label_replace(count by (instance, node) (avg_over_time(xpum_engine_ratio[1h])), "asked_", "intel count", "instance", ".*")',
        )))
        self.assertEqual(there("dcgm", "intel").ask_apart(watts).count('"asked_", "intel sum"'), 1)

    def test_a_card_with_several_tiles_is_one_card(self):
        """The exporter has one row for each tile of a card. The graph has to say what the number of right now says, see sums.of_cards()."""
        rows = [("nvidia_smi_utilization_gpu_ratio", {"instance": "gpu01:9835", "uuid": f"GPU-{number}"}, 1.0) for number in range(3)]
        rows += [("xpum_engine_ratio", {"instance": "gpu01:29999", "node": "gpu01", "uuid": "a", "dev_file": "card0", "sub_dev": tile}, 0.0) for tile in "01"]
        rows += [("xpum_engine_ratio", {"instance": "gpu02:29999", "node": "gpu02", "uuid": uuid, "dev_file": "card0", "sub_dev": tile}, value) for uuid, tile, value in (("b", "0", 0.0), ("b", "1", 0.0), ("c", "0", 0.6))]

        def answer(question):
            """What Prometheus says to "100 * how by (labels) (how by (labels) (metric))"."""
            found = [(labels, value) for name, labels, value in rows if name in question]
            for how, by in reversed(re.findall(r"\b(max|avg|count) by \(([^)]*)\) \(", question)):
                groups = {}
                for labels, value in found:
                    groups.setdefault(tuple((label, labels[label]) for label in by.split(", ") if label in labels), []).append(value)
                found = [(dict(group), {"max": max, "count": len, "avg": lambda values: sum(values) / len(values)}[how](values)) for group, values in groups.items()]
            return [{"metric": {**labels, "asked_": re.search(r'"asked_", "([^"]*)"', question)[1]}, "values": [[0, str(value * (100 if "100 * " in question else 1))]]} for labels, value in found]

        for question in (d_aquila.NODE_QUERIES["gpu"][1], d_aquila.PAST_QUERIES["gpu"], d_aquila.PAST_QUERIES["gpu_max"]):
            asked = there("nvidia_smi", "intel").ask_apart(question).split(" or ")
            self.assertEqual(len(asked), 4)
            found = dict(gpu_makers.of_each_server([row for one in asked for row in answer(one)], lambda labels: labels["instance"].partition(":")[0]))
            self.assertEqual(found, {"gpu01": [(0, 75)], "gpu02": [(0, 30)]}, question)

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

    def test_a_card_that_does_not_tell_everything(self):
        self.card(0, gpu_busy_percent=40, mem_info_vram_total=64 << 30, mem_info_vram_used=16 << 30)
        cards = gpu_makers.in_the_kernel(self.root)
        self.assertEqual([(card["temperature_celsius"], card["power_watts"]) for card in cards], [(None, None)])
        self.assertEqual({key: value for key, value in gpu_makers.summary(cards).items() if value is None}, {"max_temperature_celsius": None, "total_power_watts": None})

    def test_a_server_without_any(self):
        self.assertEqual(gpu_makers.in_the_kernel(self.root / "nothing"), [])
        self.assertEqual(gpu_makers.summary([])["count"], 0)


class DriverTests(unittest.TestCase):
    """What nvidia-smi says about the cards of this server."""

    def asked(self, *lines):
        with mock.patch.object(d_aquila, "run_command_optional", return_value=("\n".join(lines), "")):
            return d_aquila.read_nvidia_smi(), d_aquila.own_cards(), d_aquila.gpu_heat({})

    def setUp(self):
        for name, value in (("prom_series_value", []),):
            patch = mock.patch.object(d_aquila, name, return_value=value)
            patch.start()
            self.addCleanup(patch.stop)

    def test_how_busy_the_cards_of_each_server_are(self):
        cards = {"gpu01": {"0": {"usage": 80.0}, "1": {"usage": 0.0}, "2": {"usage": None}}, "10.0.0.7": {"0": {"usage": 5.0}}, "gpu03": {"0": {"usage": None}}}
        rows = [{"name": "gpu01"}, {"name": "node7", "addr": "10.0.0.7"}, {"name": "gpu03"}, {"name": "cpu01"}]
        with mock.patch.object(d_aquila, "cards_now", return_value=cards):
            d_aquila.add_card_use(rows, {})
        self.assertEqual([(row.get("gpu_usage_percent"), row.get("gpu_busy")) for row in rows], [(40.0, 1), (5.0, 1), (None, None), (None, None)])

    def test_cards_of_two_makers_in_one_server(self):
        """Every maker counts its cards from 0."""
        def answer(question):
            values = (90.0, 5.0) if "GPU_UTIL" in question else (80.0, 40.0) if "GPU_TEMP" in question else (300.0, 50.0)
            nvidia = [{"metric": {"instance": "n1:9400", "Hostname": "n1", "gpu": str(card), "modelName": "NVIDIA L40S"}, "value": values[0]} for card in range(2)]
            return nvidia + [{"metric": {"instance": "n1:5000", "hostname": "n1", "gpu_id": str(card), "card_model": "Instinct MI210"}, "value": values[1]} for card in range(2)]

        with mock.patch.object(d_aquila, "CARDS", there("dcgm", "amd")), mock.patch.object(d_aquila, "prom_series_value", side_effect=answer):
            cards = d_aquila.hardware_gpus({})
            self.assertEqual({number: (card["model"], card["usage"], card["temp"], card["watts"]) for number, card in cards["n1"].items()}, {
                "0": ("NVIDIA L40S", 90.0, 80.0, 300.0), "1": ("NVIDIA L40S", 90.0, 80.0, 300.0), "2": ("Instinct MI210", 5.0, 40.0, 50.0), "3": ("Instinct MI210", 5.0, 40.0, 50.0),
            })
        self.assertEqual(gpu_makers.numbered_on({("AMD", "1"): "b", ("AMD", "0"): "a"}), {"1": "b", "0": "a"})
        self.assertEqual(gpu_makers.numbered_on({("Intel", "x-1"): "c", ("Intel", "0"): "b", ("NVIDIA", "3"): "a"}), {"3": "a", "x-1": "c", "4": "b"})

    def test_a_card_stays_when_it_does_not_tell_everything(self):
        """A small card knows no watts, a divided one (MIG) not how busy it is, and one that shares the memory of the server has none of its own."""
        found, sums, heat = self.asked("0, Quadro P400, 30, 49, [N/A], 2048, 1024", "1, NVIDIA H100 80GB HBM3, [N/A], 35, 71.5, 81559, 0", "2, NVIDIA GH200 480GB, 10, 40, 100, [N/A], [Not Supported]")
        self.assertEqual([(card["name"], card["utilization_percent"], card["power_watts"], card["memory_total_mib"]) for card in found["gpus"]],
                         [("Quadro P400", 30, None, 2048), ("NVIDIA H100 80GB HBM3", None, 71.5, 81559), ("NVIDIA GH200 480GB", 10, 100, None)])
        self.assertEqual((found["summary"]["count"], sums["gpu"], sums["gpu_temp"], sums["gpu_power"]), (3, 20, 49, 171.5))
        self.assertEqual(list(heat.values()), [49])

    def test_cards_that_tell_nothing_but_their_name(self):
        """What is not known is not written down as 0."""
        found, sums, heat = self.asked("0, NVIDIA A100, [N/A], [N/A], [N/A], [N/A], [N/A]")
        self.assertEqual(found["summary"]["count"], 1)
        self.assertEqual(sums, {})
        self.assertEqual(heat, {})


class SlurmTests(unittest.TestCase):
    def test_the_whole_name_of_a_card(self):
        there = {"NVIDIA A100-SXM4-80GB", "NVIDIA H200", "NVIDIA RTX 6000 Ada Generation", "Tesla V100-PCIE-16GB", "Tesla V100-PCIE-32GB", "Instinct MI300X"}
        for short, name in (
            ("a100", "NVIDIA A100-SXM4-80GB"), ("h200", "NVIDIA H200"), ("nvidia_a100-sxm4-80gb", "NVIDIA A100-SXM4-80GB"), ("rtx_6000", "NVIDIA RTX 6000 Ada Generation"), ("mi300x", "Instinct MI300X"),
            ("v100", "v100"), ("h100", "h100"), ("a10", "a10"), ("mi300", "mi300"), ("", ""), ("a(", "a("),
        ):
            self.assertEqual(gpu_makers.whole_name(short, there), name, short)

    def test_all_kinds_of_cards_of_a_node_count(self):
        for text, count in (("gpu:4", 4), ("gpu:a100:8(S:0-1)", 8), ("gpu:a100:4(S:0),gpu:a30:2(S:1)", 6), ("gpu:mi300x:8(S:0-1),shard:32", 8), ("(null)", 0), ("", 0), ("shard:gpu:3", 0), ("gpu:4090:8", 8), ("gpu:(null):2(IDX:0-1)", 2)):
            self.assertEqual(gres_gpus(text), count, text)

    def test_cards_that_are_cut_into_slices(self):
        """Slurm counts every slice (MIG) as a GPU. The screens and the reports count cards."""
        def node(gres, used):
            return cards_of_node({"Gres": gres, "GresUsed": used})

        self.assertEqual(node("gpu:h100:8(S:0-1)", "gpu:h100:3(IDX:0-2)"), {"gpu_total": 8, "gpu_alloc": 3})
        for gres, used, cards, given in (
            ("gpu:h100_1g.10gb:14(S:0-1)", "gpu:h100_1g.10gb:7(IDX:0-6)", 2, 1), ("gpu:1g.10gb:14", "gpu:1g.10gb:5(IDX:0-4)", 2, 0.71), ("gpu:a100_3g.20gb:16", "gpu:a100_3g.20gb:4", 8, 2),
            ("gpu:4g.20gb:1,gpu:3g.20gb:1", "gpu:4g.20gb:1,gpu:3g.20gb:0", 1, 0.5), ("gpu:a100:2(S:0),gpu:a100_1g.5gb:14(S:1)", "gpu:a100:1(IDX:0),gpu:a100_1g.5gb:7(IDX:2-8)", 4, 2),
        ):
            row = node(gres, used)
            self.assertEqual((row["gpu_total"], row["gpu_alloc"]), (cards, given), gres)
        # Four slices with double the memory fill a card, which their name does not say. The exporter sees both cards.
        row = {"name": "gpu01", **node("gpu:1g.20gb:8", "gpu:1g.20gb:2")}
        with mock.patch.object(d_aquila, "CARDS_SEEN", {"gpu01": 2}):
            for _ in range(2):  # The same rows go through here more than once.
                d_aquila.add_sizes([row], [])
                self.assertEqual((row["gpu_total"], row["gpu_alloc"]), (2, 0.5))


if __name__ == "__main__":
    unittest.main()
