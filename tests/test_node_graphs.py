"""Checks of the graph that shows every node, with answers that Prometheus gives."""

import sys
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

    def test_share_of_nothing_is_nothing(self):
        self.assertNotEqual(d_aquila.percent(float("nan")), d_aquila.percent(float("nan")))


if __name__ == "__main__":
    unittest.main()
