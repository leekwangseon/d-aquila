"""Checks of the graph that shows every node, with answers that Prometheus gives."""

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi import HTTPException  # noqa: E402

from backend import d_aquila  # noqa: E402


END = 1_800_000_000


def series(labels, *points):
    return {"metric": labels, "values": [[when, str(value)] for when, value in points]}


class NodeGraphTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        history = d_aquila.metrics_history.History(Path(folder.name) / "metrics.sqlite3")
        self.addCleanup(history.close)
        for name, value in (("HISTORY", history), ("socket", mock.Mock(gethostname=lambda: "head.example.org"))):
            patch = mock.patch.object(d_aquila, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def ask(self, metric, rows, names=()):
        def answer(path, params):
            return {"result": list(names) if params["query"] == "node_uname_info" else rows}

        with mock.patch.object(d_aquila, "prometheus", side_effect=answer), mock.patch.object(d_aquila.metrics_history.time, "time", return_value=END):
            return d_aquila.node_history(metric, "15m")

    def test_names_come_from_the_node_itself(self):
        names = [series({"instance": "10.0.0.5:9100", "nodename": "gpu01.example.org"}, (END, 1))]
        rows = [
            series({"instance": "10.0.0.5:9400", "Hostname": "3f2ac0ffee"}, (END, 40)),
            series({"instance": "10.0.0.6:9400", "Hostname": "gpu02"}, (END, 50)),
            series({"instance": "10.0.0.7:9400"}, (END, 60)),
        ]
        nodes = self.ask("gpu", rows, names)["nodes"]
        self.assertEqual({name: cells[-1] for name, cells in nodes.items()}, {"gpu01": 40, "gpu02": 50, "10.0.0.7": 60})

    def test_shares_stay_between_0_and_100(self):
        rows = [series({"instance": "n1:9100"}, (END - 30, -640), (END - 15, 130), (END, "NaN"))]
        self.assertEqual(self.ask("cpu", rows)["nodes"]["n1"][-3:], [0, 100, None])

    def test_other_units_are_left_alone(self):
        rows = [series({"instance": "n1:9100"}, (END, 125_000_000))]
        self.assertEqual(self.ask("network", rows)["nodes"]["n1"][-1], 125_000_000)

    def test_gaps_stay_empty(self):
        result = self.ask("memory", [series({"instance": "n1:9100"}, (END, 10))])
        self.assertEqual(len(result["nodes"]["n1"]), result["count"])
        self.assertEqual(result["nodes"]["n1"].count(None), result["count"] - 1)

    def test_no_prometheus(self):
        with mock.patch.object(d_aquila, "prometheus", side_effect=HTTPException(status_code=503, detail="gone")):
            self.assertEqual(d_aquila.node_history("cpu", "6h")["error"], "gone")

    def write_down(self, **values):
        for when in range(END - 900, END + 1, 15):
            d_aquila.HISTORY.add(values, now=when)

    def test_this_server_needs_no_program(self):
        self.write_down(server_cpu=0.034, server_memory=1.643, server_net_rx=1000, server_net_tx=500)
        self.assertEqual(self.ask("memory", [series({"instance": "n1:9100"}, (END, 10))])["nodes"]["head"][-1], 1.64)
        self.assertEqual(self.ask("cpu", [])["nodes"], {"head": [0.03] * 60})
        self.assertEqual(self.ask("network", [])["nodes"]["head"][-1], 1500)
        self.assertEqual(self.ask("gpu", [])["nodes"], {})
        with mock.patch.object(d_aquila, "prometheus", side_effect=HTTPException(status_code=503, detail="gone")), mock.patch.object(d_aquila.metrics_history.time, "time", return_value=END):
            self.assertEqual(list(d_aquila.node_history("cpu", "15m")["nodes"]), ["head"])

    def test_prometheus_comes_first(self):
        self.write_down(server_cpu=0.034)
        names = [series({"instance": "localhost:9100", "nodename": "head"}, (END, 1))]
        self.assertEqual(self.ask("cpu", [series({"instance": "localhost:9100"}, (END, 0.05))], names)["nodes"]["head"][-2:], [None, 0.05])

    def test_the_power_of_every_server(self):
        self.write_down(**{"watts:head": 324, "watts:mds1": 358, "power": 682})
        rows = [series({"instance": "gpu01-bmc:9290"}, (END, 4200.4))]
        names = [series({"instance": "gpu01:9100", "nodename": "gpu01"}, (END, 1))]
        nodes = self.ask("power", rows, names)["nodes"]
        self.assertEqual({name: cells[-1] for name, cells in nodes.items()}, {"gpu01": 4200.4, "head": 324, "mds1": 358})
        # The sum is a graph of its own, and the single servers are not in its way.
        with mock.patch.object(d_aquila.metrics_history.time, "time", return_value=END):
            self.assertEqual(list(d_aquila.metric_history("15m")["series"]), ["power"])

    def test_share_of_nothing_is_nothing(self):
        self.assertNotEqual(d_aquila.percent(float("nan")), d_aquila.percent(float("nan")))


if __name__ == "__main__":
    unittest.main()
