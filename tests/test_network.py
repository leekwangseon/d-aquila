"""Checks of what counts as traffic of this server, on made-up network cards."""

import re
import sys
import tempfile
import unittest
from collections import namedtuple
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend import d_aquila, network  # noqa: E402


Bytes = namedtuple("Bytes", "bytes_recv bytes_sent")
Card = namedtuple("Card", "isup speed")


class NetworkTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.cards, self.ports = Path(folder.name) / "net", Path(folder.name) / "infiniband"
        self.traffic, self.links = {}, {}
        for target, name, value in (
            (network, "CARDS", self.cards), (network, "PORTS", self.ports),
            (network.psutil, "net_io_counters", lambda pernic: self.traffic), (network.psutil, "net_if_stats", lambda: self.links),
        ):
            patch = mock.patch.object(target, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def card(self, name, received, sent, speed=0, real=True, kind="1", up=True):
        self.traffic[name], self.links[name] = Bytes(received, sent), Card(up, speed)
        (self.cards / name / ("device" if real else "queues")).mkdir(parents=True)
        (self.cards / name / "type").write_text(f"{kind}\n")

    def port(self, name, received, sent, rate="400 Gb/sec (4X NDR)", layer="InfiniBand", state="4: ACTIVE"):
        folder = self.ports / name / "ports" / "1"
        (folder / "counters").mkdir(parents=True)
        for file, text in (("counters/port_rcv_data", received // 4), ("counters/port_xmit_data", sent // 4), ("rate", rate), ("link_layer", layer), ("state", state)):
            (folder / file).write_text(f"{text}\n")

    def test_only_real_cards_count(self):
        self.card("eno1", 1000, 500, 1000)
        self.card("eno2", 100, 50, 10000)
        self.card("bond0", 1100, 550, 11000, real=False)
        self.card("br-ab12", 700, 300, real=False)
        self.card("lo", 9999, 9999, real=False)
        self.assertEqual(network.counters(), (1100, 550))
        self.assertEqual(network.link_bytes_per_sec(), 11000 * 125_000)

    def test_a_card_without_a_cable_carries_nothing(self):
        self.card("eno1", 1, 1, 1000)
        self.card("eno2", 0, 0, 25000, up=False)
        self.assertEqual(network.link_bytes_per_sec(), 1000 * 125_000)

    def test_infiniband_is_read_from_its_ports_and_not_twice(self):
        self.card("eno1", 1000, 500, 1000)
        self.card("ib0", 40, 40, 400000, kind="32")
        self.port("mlx5_0", 4_000_000, 8_000_000)
        self.port("mlx5_1", 0, 0, state="1: DOWN")
        self.assertEqual(network.counters(), (4_001_000, 8_000_500))
        self.assertEqual(network.link_bytes_per_sec(), (1000 + 400_000) * 125_000)

    def test_roce_shares_the_link_of_its_card(self):
        self.card("ens1", 1000, 500, 100_000)
        self.port("mlx5_0", 4000, 8000, rate="100 Gb/sec (4X EDR)", layer="Ethernet")
        self.assertEqual(network.counters(), (5000, 8500))
        self.assertEqual(network.link_bytes_per_sec(), 100_000 * 125_000)

    def test_systems_that_do_not_tell_which_cards_are_real(self):
        for name in ("lo", "Loopback Pseudo-Interface 1", "docker0", "br-ab12", "veth12ab", "vEthernet (WSL)", "Local Area Connection* 2", "로컬 영역 연결* 10"):
            self.card(name, 9999, 9999, 10, real=False)
        self.card("이더넷", 30, 20, 1000, real=False)
        self.card("tap0", 3, 2, 10, real=False)
        self.assertEqual(network.counters(), (33, 22))
        self.assertEqual(network.link_bytes_per_sec(), 1010 * 125_000)

    def test_nobody_knows_the_speed(self):
        self.card("eth0", 1, 1, 0)
        self.assertEqual(network.link_bytes_per_sec(), 0)

    def test_names_that_prometheus_leaves_out(self):
        for name in ("lo", "docker0", "br-ab12", "br0", "virbr0", "veth1a", "bond0", "team1", "eth0.100", "vlan20", "cali12", "ib0", "ibs3", "vnet4", "tap1"):
            self.assertTrue(re.fullmatch(network.NOT_REAL, name), name)
        for name in ("eth0", "eno1", "ens1f0np0", "enp65s0f1", "bnxt0", "wlan0"):
            self.assertIsNone(re.fullmatch(network.NOT_REAL, name), name)

    def test_the_cluster(self):
        answers = iter((2_000_000, 1_000_000, 125_000_000))
        with mock.patch.object(d_aquila, "prom_value", side_effect=lambda query, default=0.0: next(answers)):
            self.assertEqual(d_aquila.cluster_network(), {"rx_bytes_per_sec": 2_000_000, "tx_bytes_per_sec": 1_000_000, "link_bytes_per_sec": 125_000_000})
        with mock.patch.object(d_aquila, "prom_value", side_effect=lambda query, default=0.0: default):
            self.assertIsNone(d_aquila.cluster_network())


if __name__ == "__main__":
    unittest.main()
