"""Checks of the graph that shows every node, with answers that Prometheus gives."""

import sqlite3
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi import HTTPException  # noqa: E402

from backend import d_aquila, gpu_makers  # noqa: E402


END = 1_800_000_000
SEOUL = timezone(timedelta(hours=9))


def series(labels, *points):
    return {"metric": labels, "values": [[when, str(value)] for when, value in points]}


class NodeGraphTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        history = d_aquila.metrics_history.History(Path(folder.name) / "metrics.sqlite3")
        self.addCleanup(history.close)
        book = d_aquila.ledger.Ledger(Path(folder.name) / "ledger.sqlite3", SEOUL)
        self.addCleanup(book.close)
        for name, value in (("HISTORY", history), ("LEDGER", book), ("socket", mock.Mock(gethostname=lambda: "head.example.org"))):
            patch = mock.patch.object(d_aquila, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def test_a_server_with_cards_of_two_makers(self):
        """Each maker has an exporter with a port of its own. The line of the server is about all of its cards, as the number of right now is."""
        cards = gpu_makers.Cards()
        cards.look({"metric": {"__name__": gpu_makers.EXPORTERS[key].usage[0][0]}} for key in ("dcgm", "nvidia_smi", "amd"))
        names = [series({"instance": f"{name}:9100", "nodename": name}, (END, 1)) for name in ("gpu01", "gpu02")]

        def of(key, instance, how, *points):
            return series({"instance": instance, "asked_": f"{key} {how}"}, *points)

        apart = {
            "gpu": [of("amd", "gpu01:5000", "avg", (END - 15, 80), (END, 10)), of("dcgm", "gpu01:9400", "avg", (END, 90)), of("nvidia_smi", "gpu01:9835", "avg", (END - 15, 40), (END, 88)), of("dcgm", "gpu02:9400", "avg", (END, 7)),
                    of("amd", "gpu01:5000", "count", (END - 15, 1), (END, 1)), of("dcgm", "gpu01:9400", "count", (END, 3)), of("nvidia_smi", "gpu01:9835", "count", (END - 15, 3), (END, 3))],
            "gpu_temp": [of("dcgm", "gpu01:9400", "max", (END, 81)), of("amd", "gpu01:5000", "max", (END, 60))],
            "gpu_power": [of("nvidia_smi", "gpu01:9835", "sum", (END, 880)), of("amd", "gpu01:5000", "sum", (END, 200)), of("dcgm", "gpu01:9400", "sum", (END, 900))],
        }
        with mock.patch.object(d_aquila, "CARDS", cards):
            nodes = self.ask("gpu", apart["gpu"], names)["nodes"]
            self.assertEqual((nodes["gpu01"][-2:], nodes["gpu02"][-1]), ([50, 70], 7))
            self.assertEqual([self.ask(metric, apart[metric], names)["nodes"]["gpu01"][-1] for metric in ("gpu_temp", "gpu_power")], [81, 1100])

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

    def ask_past(self, metric, begin, end, rows=(), names=(), fails=False):
        """As ask(), for a time that somebody chose. The rows are those of today, and Prometheus has forgotten everything before."""
        self.asked = []

        def answer(path, params):
            self.asked.append(params)
            if fails:
                raise HTTPException(status_code=503, detail="gone")
            return {"result": list(names) if params["query"] == "node_uname_info" else list(rows)}

        with mock.patch.object(d_aquila, "prometheus", side_effect=answer), mock.patch.object(d_aquila.metrics_history.time, "time", return_value=END), mock.patch.object(d_aquila, "every_server", return_value={"nodes": []}):
            return d_aquila.node_history(metric, "1h", begin, end)

    def remember(self, name, begin, hours, **values):
        """Whole hours in the ledger: every number is the same in all of them."""
        found = {}
        for hour in range(hours):
            when = begin + 3600 * hour + 1800
            clock = datetime.fromtimestamp(when, d_aquila.LEDGER.zone)
            cells = found.setdefault(clock.date(), {key: [None] * 24 for key in ("seen", "up", *values)})
            for key, value in {"seen": 60.0, "up": 60.0, **values}.items():
                cells[key][clock.hour] = value
        for day, cells in found.items():
            d_aquila.LEDGER.fill(day, {name: cells})

    def test_a_month_is_made_of_whole_hours(self):
        """Prometheus keeps 15 days, and the ledger three years. The whole picture comes from one of them, so that it has no seam."""
        self.remember("gpu01", END - 30 * 86400, 15 * 24, cpu=20.0, gpu_heat=70.0, network=2.0)
        self.remember("gpu01", END - 10 * 86400, 10 * 24, cpu=60.0, gpu_heat=88.0, network=4.0)
        found = self.ask_past("cpu", END - 30 * 86400, END)
        line = found["nodes"]["gpu01"]
        self.assertEqual((self.asked, found["step"], line[1], line[-3], len(line)), ([], 4 * 3600, 20.0, 60.0, found["count"]))
        self.assertLess(found["count"], 200)
        # Five days that nobody saw are a gap and no zero.
        self.assertEqual({value for value in line if value is not None}, {20.0, 60.0})
        self.assertAlmostEqual(line.count(None), 30, delta=2)
        self.assertEqual((self.ask_past("network", END - 30 * 86400, END)["nodes"]["gpu01"][1], self.ask_past("gpu_temp", END - 30 * 86400, END)["nodes"]["gpu01"][-3]), (2048.0, 88.0))

    def test_the_steps_of_a_long_time_end_at_midnight(self):
        for days, step in ((3, 1), (7, 1), (30, 4), (90, 12), (92, 12)):
            found = self.ask_past("cpu", END - days * 86400, END)
            self.assertEqual((found["step"], (found["start"] + 9 * 3600) % found["step"]), (step * 3600, 0), days)
            self.assertLessEqual(found["count"], 201)
            self.assertTrue(found["start"] <= END - days * 86400 and END <= found["start"] + found["count"] * found["step"] < END + found["step"])

    def test_the_power_of_the_cards_is_only_in_prometheus(self):
        begin = END - 30 * 86400
        found = self.ask_past("gpu_power", begin, END, [series({"instance": "gpu01:9400"}, (END, 900))])
        self.assertEqual(float(self.asked[0]["start"]), found["start"] + found["step"])  # Prometheus speaks of the time before.
        self.assertEqual([place for place, value in enumerate(found["nodes"]["gpu01"]) if value is not None], [round((END - found["start"]) / found["step"]) - 1])

    def test_a_day_that_prometheus_has_forgotten_in_part(self):
        begin = END // 3600 * 3600 - 86400
        self.remember("gpu01", begin, 20, cpu=30.0)
        self.remember("old01", begin, 6, cpu=5.0)
        rows = [series({"instance": "gpu01:9100"}, *((when, 50) for when in range(begin + 36000, END, 540) if not begin + 50000 < when < begin + 60000))]
        found = self.ask_past("cpu", begin, begin + 86400, rows)
        line = found["nodes"]["gpu01"]
        seam = line.index(50)
        known = line.index(None)
        # The ledger ends with a whole hour. What of the next one is not in Prometheus stays empty.
        self.assertEqual((set(line[:known]), set(line[known:seam])), ({30.0}, {None}))
        self.assertLessEqual((seam - known) * found["step"], 3600)
        self.assertIn(None, line[seam:])
        self.assertNotIn(30.0, line[seam:])  # The ledger knows a mean of these hours. The gap stays one.
        self.assertEqual(found["hourly"], found["start"] + (known - 1) * found["step"])
        self.assertEqual({value for value in found["nodes"]["old01"]}, {5.0, None})  # It is gone by now, and was there then.

    def test_the_hour_in_which_a_number_was_measured_for_the_first_time(self):
        """The server was on all the time, but its cards are known only from minute 46 on. The mean of those minutes says nothing of the ones before."""
        for zone in (SEOUL, timezone(timedelta(hours=5, minutes=30))):
            with mock.patch.object(d_aquila.LEDGER, "zone", zone):
                begin = d_aquila.start_of_step(END - 20 * 3600, 3600)
                self.remember("gpu01", begin, 2, gpu=95.0)
                rows = [series({"instance": "gpu01:9400"}, *((when, 95) for when in range(begin + 3600 + 46 * 60, begin + 3 * 3600, 60)))]
                found = self.ask_past("gpu", begin, begin + 3 * 3600, rows)
                line = found["nodes"]["gpu01"]
                hour = [cell for place, cell in enumerate(line) if begin + 3600 < found["start"] + place * found["step"] <= begin + 3600 + 45 * 60]
                self.assertEqual((line[0], set(hour), line[-1]), (95.0, {None}, None))
                self.assertIn(95, line[len(line) // 2:])

    def test_the_network_of_this_server_today_without_prometheus(self):
        """The ledger gets it from Prometheus, or from the graphs when the day is over. Until then the graphs have it."""
        self.remember("head", END - 7 * 86400, 6 * 24, network=2.0)
        for when in range(END - 5 * 3600, END, 300):
            d_aquila.HISTORY.add({"server_net_rx": 1000.0, "server_net_tx": 24.0, "server_cpu": 5.0}, now=when)
        found = self.ask_past("network", END - 7 * 86400, END, fails=True)
        line = found["nodes"]["head"]
        self.assertEqual((line[1], line[-2], line[-12], self.asked), (2048.0, 1024.0, None, []))
        self.assertNotIn("error", found)
        # What the ledger knows stays, and other servers have nothing to do with it.
        self.remember("head", END - 3 * 86400, 3 * 24, cpu=30.0)
        self.remember("gpu01", END - 3 * 86400, 24, cpu=40.0)
        found = self.ask_past("cpu", END - 3 * 86400, END)["nodes"]
        self.assertEqual((found["head"][-2], found["gpu01"][-2]), (30.0, None))

    def test_a_ledger_that_cannot_be_read_is_no_time_without_troubles(self):
        with mock.patch.object(d_aquila.LEDGER, "_open", side_effect=sqlite3.OperationalError("database or disk is full")), mock.patch.object(d_aquila.metrics_history.time, "time", return_value=END):
            self.assertEqual(d_aquila.troubles_then(start=END - 6000, end=END)["unread"], "D-aquila 서버의 디스크가 가득 찼습니다.")
            long, short = self.ask_past("cpu", END - 30 * 86400, END), self.ask_past("cpu", END - 40 * 86400, END - 40 * 86400 + 7200)
            self.assertEqual({(found["unread"], *found["nodes"]) for found in (long, short)}, {("D-aquila 서버의 디스크가 가득 찼습니다.",)})
        d_aquila.LEDGER.remember("x", 1)
        self.assertNotIn("unread", self.ask_past("cpu", END - 30 * 86400, END))
        with mock.patch.object(d_aquila.metrics_history.time, "time", return_value=END):
            self.assertNotIn("unread", d_aquila.troubles_then(start=END - 6000, end=END))

    def test_whether_asking_again_can_help(self):
        """Where nobody ever had a Prometheus, nothing is missing without it."""
        for seen, away in (({"prometheus"}, True), (set(), None)):
            with mock.patch.object(d_aquila.WATCHER.problems, "seen", seen):
                self.assertEqual(self.ask_past("cpu", END - 7200, END, fails=True).get("away"), away)
                self.assertEqual(self.ask_past("gpu_power", END - 30 * 86400, END, fails=True).get("away"), away)

    def test_the_past_without_prometheus(self):
        begin = END // 3600 * 3600 - 40 * 86400
        self.remember("gpu01", begin, 24, memory=12.5)
        found = self.ask_past("memory", begin + 3600, begin + 7200, fails=True)
        self.assertEqual((found["error"], set(found["nodes"]["gpu01"]), found["count"]), ("gone", {12.5}, 120))
        self.assertNotIn("hourly", self.ask_past("memory", END - 7200, END, [series({"instance": "gpu01:9100"}, (END, 10))]))

    def test_a_server_that_was_not_on_all_the_hour(self):
        begin = END // 3600 * 3600 - 40 * 86400
        self.remember("gpu01", begin, 1, cpu=40.0)
        day = datetime.fromtimestamp(begin, SEOUL)
        cells = {key: [value if hour == day.hour + 1 else None for hour in range(24)] for key, value in (("seen", 60.0), ("up", 20.0), ("off", 40.0), ("cpu", 90.0))}
        d_aquila.LEDGER.fill(day.date(), {"gpu01": cells})
        self.assertEqual(set(self.ask_past("cpu", begin, begin + 7200)["nodes"]["gpu01"]), {40.0, None})

    def test_what_was_wrong_in_the_time_of_the_graphs(self):
        trouble = {"kind": "gpu.hot", "place": "gpu01", "server": "gpu01", "title": "gpu01 GPU 91°C", "detail": "", "opened": True}
        rows = [{**trouble, "since": END - 5000.0, "ended": END - 4000.0}, {**trouble, "kind": "server.down", "title": "gpu01 응답 없음", "since": END - 3000.0, "ended": None}, {**trouble, "since": END - 90000.0, "ended": END - 80000.0}]
        d_aquila.LEDGER.keep_troubles(rows, END)
        with mock.patch.object(d_aquila.metrics_history.time, "time", return_value=END):
            found = d_aquila.troubles_then(start=END - 6000, end=END)
            self.assertEqual([(row["title"], row["since"], row["ended"], row["urgent"]) for row in found["troubles"]], [("gpu01 GPU 91°C", END - 5000, END - 4000, False), ("gpu01 응답 없음", END - 3000, None, True)])
            self.assertEqual((found["start"], found["end"], found["number"]), (END - 6000, END, 2))
            with mock.patch.object(d_aquila, "MOST_TROUBLES_THEN", 1):
                self.assertEqual((len(d_aquila.troubles_then(start=END - 6000, end=END)["troubles"]), d_aquila.troubles_then(start=END - 6000, end=END)["number"]), (1, 2))
        self.assertIn("/api/history/troubles", d_aquila.OPS_PATHS)
        self.assertIn("/api/history/troubles", d_aquila.WATCHING["GET"])

    def test_only_one_server(self):
        """The page of one server asks only its own exporter, and finds its cards under the name of their exporter."""
        names = [series({"instance": "10.0.0.5:9100", "nodename": "gpu01.example.org"}, (END, 1)), series({"instance": "10.0.0.5:9101", "nodename": "gpu02"}, (END, 1))]
        for name in ("gpu01", "gpu02"):
            self.remember(name, END - 5 * 86400, 5 * 24, cpu=60.0 if name == "gpu01" else 5.0)
        one = {"name": "gpu01", "known_as": ["gpu01", "gpu01.example.org"]}

        def ask(metric, how, rows=()):
            asked = []

            def answer(path, params):
                asked.append(params["query"])
                return {"result": names if params["query"] == "node_uname_info" else list(rows)}

            with mock.patch.object(d_aquila, "prometheus", side_effect=answer), mock.patch.object(d_aquila.metrics_history.time, "time", return_value=END), mock.patch.object(d_aquila, "server_asked_for", return_value=one), mock.patch.object(d_aquila, "every_server", return_value={"nodes": []}):
                return d_aquila.node_history(metric, how, server="gpu01")["nodes"], asked

        nodes, asked = ask("cpu", "1h", [series({"instance": "10.0.0.5:9100"}, (END, 40)), series({"instance": "10.0.0.5:9101"}, (END, 7))])
        self.assertEqual({name: cells[-1] for name, cells in nodes.items()}, {"gpu01": 40})
        self.assertIn('node_cpu_seconds_total{instance=~"10\\\\.0\\\\.0\\\\.5:9100",', asked[1])
        self.assertNotIn("9101", asked[1])
        nodes, asked = ask("gpu", "1h", [series({"instance": "10.0.0.6:9400", "Hostname": "gpu01"}, (END, 50)), series({"instance": "10.0.0.7:9400", "Hostname": "gpu02"}, (END, 60))])
        self.assertEqual(({name: cells[-1] for name, cells in nodes.items()}, "instance=~" in asked[1]), ({"gpu01": 50}, False))
        self.assertEqual(ask("cpu", "1h")[0], {})
        nodes, asked = ask("cpu", "7d")
        self.assertEqual(([*nodes], {cell for cell in nodes["gpu01"] if cell is not None}, None in nodes["gpu01"], asked), (["gpu01"], {60.0}, True, []))

    def test_every_question_can_be_about_one_server(self):
        self.assertEqual(d_aquila.only_from("1 - node_a / node_b{x=\"1\"} + node_c[5m]", ["a.b:9100"]), '1 - node_a{instance=~"a\\\\.b:9100"} / node_b{instance=~"a\\\\.b:9100",x="1"} + node_c{instance=~"a\\\\.b:9100"}[5m]')
        for metric in ("cpu", "memory", "network"):
            query = d_aquila.NODE_QUERIES[metric][1]
            self.assertEqual(d_aquila.only_from(query, ["n:1"]).count("instance=~"), len(d_aquila.re.findall(r"\bnode_\w+", query)), metric)

    def test_share_of_nothing_is_nothing(self):
        self.assertNotEqual(d_aquila.percent(float("nan")), d_aquila.percent(float("nan")))


if __name__ == "__main__":
    unittest.main()
