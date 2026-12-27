"""Checks of the numbers of right now: how they are read, second by second, and how they become the lines of a graph."""

import http.server
import json
import logging
import sys
import tempfile
import threading
import time
import types
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi import HTTPException  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from backend import d_aquila, live, metrics_history, serve  # noqa: E402


NOW = 1_800_000_000


def answer(idle=0.0, busy=0.0, cores=2, free=6e9, received=0, port=0):
    """What a node_exporter says. All cores do the same."""
    cpu = "".join(f'node_cpu_seconds_total{{cpu="{core}",mode="{mode}"}} {seconds}\n' for core in range(cores) for mode, seconds in (("idle", idle), ("iowait", 0), ("user", busy)))
    return f"""# HELP node_cpu_seconds_total Seconds the CPUs spent in each mode.
# TYPE node_cpu_seconds_total counter
{cpu}node_memory_MemAvailable_bytes {free}
node_memory_MemFree_bytes 1e+09
node_memory_MemTotal_bytes 8e+09
node_network_receive_bytes_total{{device="lo"}} 9.9e+15
node_network_receive_bytes_total{{device="eno1"}} {received}
node_network_receive_bytes_total{{device="docker0"}} 9.9e+15
node_network_receive_packets_total{{device="eno1"}} 77
node_network_transmit_bytes_total{{device="eno1"}} 0
node_infiniband_port_data_received_bytes_total{{device="mlx5_0",port="1"}} {port}
node_infiniband_port_data_transmitted_bytes_total{{device="mlx5_0",port="1"}} 0
"""


class Clock:
    """Time that only goes on when it is told to."""

    def __init__(self):
        self.at = float(NOW)

    def time(self):
        return self.at

    monotonic = time


class Reading(unittest.TestCase):
    def test_only_what_is_real_counts(self):
        found = live.understand(answer(idle=100, busy=20, cores=4, received=5000, port=64))
        self.assertEqual(found, {"cores": 4, "cpu_total": 480, "cpu_idle": 400, "memory_total": 8e9, "memory_free": 6e9, "rx": 5000, "tx": 0, "port_rx": 64, "port_tx": 0})

    def test_other_things_are_nothing(self):
        for text in ("", "<html>404</html>", "node_cpu_seconds_total\nnode_memory_MemTotal_bytes"):
            self.assertEqual(set(live.understand(text).values()), {0}, text)


class Asking(unittest.TestCase):
    """Against a real web server, because the connection stays open between the questions."""

    def setUp(self):
        self.clock, self.texts, self.asked, self.lines = Clock(), [], [], set()
        test = self

        class Page(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_GET(self):  # noqa: N802
                test.asked.append(self.path)
                test.lines.add(self.client_address)
                status, text = test.texts.pop(0)
                self.send_response(status)
                self.send_header("Content-Length", str(len(text)))
                self.end_headers()
                self.wfile.write(text.encode())

            def log_message(self, *_):
                pass

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Page)
        server.daemon_threads = True
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        patch = mock.patch.object(live, "time", self.clock)
        patch.start()
        self.addCleanup(patch.stop)
        self.exporter = live.Exporter(f"http://127.0.0.1:{server.server_port}/metrics")
        self.addCleanup(self.exporter.close)

    def look(self, text, seconds=1.0, status=200):
        self.clock.at += seconds
        self.texts.append((status, text))
        self.exporter.look()

    def test_two_looks_make_a_number(self):
        self.look(answer(idle=100, busy=50, received=1000))
        self.assertEqual((self.exporter.now, self.exporter.fresh), ({}, False))
        self.look(answer(idle=101.5, busy=50.5, received=5000), 2)
        self.assertEqual(live.of_one(self.exporter.now), live.Server(cpu=25, memory=25, network=2000))
        self.assertTrue(self.exporter.fresh)
        self.assertEqual(len(self.lines), 1, "every question had a connection of its own")

    def test_only_quick_parts_are_asked_and_infiniband_less_often(self):
        for second in range(7):
            self.look(answer(idle=100 + second, busy=second, port=second * 1000))
        with_ports = ["infiniband" in path for path in self.asked]
        self.assertEqual(with_ports, [True, False, False, False, False, True, False])
        self.assertTrue(all("collect[]=cpu&collect[]=meminfo&collect[]=netdev" in path for path in self.asked))
        self.assertAlmostEqual(self.exporter.now["net_rx"], 1000)

    def test_one_without_infiniband(self):
        self.texts.append((400, "Couldn't create filtered metrics handler: disabled collector: infiniband"))
        self.look(answer(idle=1))
        self.look(answer(idle=2))
        self.look(answer(idle=3), live.SLOW_PARTS)
        self.assertEqual(["infiniband" in path for path in self.asked], [True, False, False, False])
        self.assertEqual(self.exporter.now["cpu"], 0)

    def test_after_a_restart_there_is_no_nonsense(self):
        self.look(answer(idle=1000, busy=1000))
        self.look(answer(idle=1001, busy=1000))
        before = self.exporter.when
        self.look(answer(idle=5, busy=1))
        self.assertEqual(self.exporter.when, before)
        self.look(answer(idle=5, busy=2))
        self.assertEqual(self.exporter.now["cpu"], 100)

    def test_a_long_break_is_no_answer_for_now(self):
        self.look(answer(idle=1000, busy=1000))
        self.look(answer(idle=1300, busy=1300), 600)
        self.assertFalse(self.exporter.fresh)

    def test_one_that_refuses_is_asked_less_and_less(self):
        for wait in (2, 4, 8):
            self.look("no", status=503)
            self.assertEqual(self.exporter.rest - self.clock.at, wait)
        self.look(answer(idle=1))
        self.look(answer(idle=2))
        self.assertTrue(self.exporter.fresh)
        self.assertEqual(self.exporter._failed, 0)

    def test_nothing_is_said_to_other_kinds_of_addresses(self):
        for url in ("https://n1:9100/metrics", "file:///etc/passwd", "", "http:///metrics"):
            exporter = live.Exporter(url)
            exporter.look()
            self.assertGreater(exporter.rest, self.clock.at, url)


class Lines(unittest.TestCase):
    grid = live.Grid(NOW, 5, 5)  # The points are at 0, 5, 10, 15 and 20.

    def line(self, *points, smooth=True):
        return live.draw(self.grid, [(NOW + when, value) for when, value in points], smooth)

    def test_a_point_is_the_average_of_the_seconds_before(self):
        self.assertEqual(self.line(*((second, second) for second in range(-4, 21))), [-2, 3, 8, 13, 18])

    def test_straight_from_one_value_to_the_next(self):
        self.assertEqual(self.line((-10, 0), (20, 60)), [20, 30, 40, 50, 60])

    def test_jobs_do_not_come_in_parts(self):
        self.assertEqual(self.line((-10, 0), (15, 60), smooth=False), [0, 0, 0, 60, 60])

    def test_the_last_value_stands_for_a_while(self):
        self.assertEqual(self.line((-10, 7)), [7] * 5)
        self.assertEqual(self.line((-30, 7)), [7, 7, 7, 7, None])
        self.assertEqual(self.line((-60, 7), (18, 8)), [None, None, None, None, 8])
        self.assertEqual(self.line(), [None] * 5)

    def test_big_numbers_need_no_digits(self):
        self.assertEqual(self.line((0, 1234.5678))[0], 1235)
        self.assertEqual(self.line((0, 12.34567))[0], 12.346)

    def test_what_was_written_down_fills_the_breaks(self):
        kept = [(when, 1) for when in range(0, 120, 15)]
        fresh = [(when, 2) for when in range(40, 60)]
        self.assertEqual([when for when, value in live.together(kept, fresh) if value == 1], [0, 15, 75, 90, 105])
        self.assertEqual(live.together(kept, []), kept)
        self.assertEqual(live.together([], fresh), fresh)


class Together(unittest.TestCase):
    def test_every_core_counts_the_same(self):
        small = {"cores": 8, "cpu": 100, "memory_total": 10, "memory_free": 0, "net_rx": 1, "net_tx": 2}
        large = {"cores": 56, "cpu": 0, "memory_total": 90, "memory_free": 90, "net_rx": 10, "net_tx": 20}
        found = {name: round(value, 6) for name, value in live.of_the_cluster({"small": small, "large": large}).items()}
        self.assertEqual(found, {"cpu": 12.5, "memory": 10, "net_rx": 11, "net_tx": 22})
        self.assertEqual(live.of_the_cluster({"small": small, "large": large}, {"small"})["cpu"], 100)  # The large one is no node of Slurm.
        self.assertEqual(live.of_the_cluster({}), {})


class Seconds(unittest.TestCase):
    """What is done every second. The exporters are made up, and answer at once."""

    def setUp(self):
        self.clock, self.found, self.asked = Clock(), {f"n{number}": f"http://n{number}:9100/metrics" for number in range(1, 5)}, []
        self.dead = set()
        self.cards = mock.Mock(return_value={})
        counters = {"cpu_total": 0, "cpu_idle": 0, "net_rx": 0, "net_tx": 0, "disk_read": 0, "disk_write": 0}

        def look():
            passed = self.clock.at - NOW
            return self.clock.at, {**counters, "cpu_total": 4 * passed, "cpu_idle": 3 * passed, "net_rx": 100 * passed}

        def ask(exporter):
            self.asked.append(exporter.url)
            exporter.busy = False
            if exporter.url not in self.dead:
                exporter.now = {"cores": 4, "cpu": 50, "memory_total": 100, "memory_free": 40, "net_rx": 5, "net_tx": 5}
                exporter.when, exporter.fresh = self.clock.at, True

        for target, name, value in ((live, "time", self.clock), (metrics_history, "memory_percent", lambda: 30.0)):
            patch = mock.patch.object(target, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.live = live.Live("head", types.SimpleNamespace(look=look), lambda: self.found, self.cards)
        self.live._pool = types.SimpleNamespace(submit=lambda work, *what: work(*what))
        self.live._ask = ask

    def pass_time(self, seconds, every=None):
        for _ in range(seconds):
            self.clock.at += 1
            if every:
                self.live.grid(every)
            self.live.tick(int(self.clock.at))

    def test_this_server_is_always_read_and_the_others_only_for_somebody(self):
        self.pass_time(30)
        self.assertEqual((self.asked, self.cards.call_count), ([], 0))
        series = self.live.lines(self.live.grid(5))
        self.assertEqual((series["server_cpu"][-1], series["server_net_rx"][-1], series["server_memory"][-1]), (25, 100, 30))
        self.assertNotIn("cpu", series)
        self.assertEqual(self.live.newest(5), {"head": {"cpu": 25, "memory": 30, "network": 100}})

    def test_somebody_looks_and_leaves(self):
        self.pass_time(10, every=1)
        self.assertEqual(len(self.asked), 10 * 4)
        series = self.live.lines(self.live.grid(1))
        self.assertEqual((series["cpu"][-1], series["memory"][-1], series["net_rx"][-1]), (50, 60, 20))
        self.assertEqual(self.live.newest(1)["n3"], {"cpu": 50, "memory": 60, "network": 10})
        self.pass_time(live.LOOKS + 2)
        self.asked.clear()
        self.pass_time(60)
        self.assertEqual(self.asked, [])

    def test_the_one_who_wants_most_decides(self):
        self.pass_time(3, every=10)
        self.assertEqual(self.live.pace(), 10)
        self.pass_time(1, every=1)
        self.assertEqual(self.live.pace(), 1)
        self.pass_time(live.LOOKS + 1, every=10)
        self.assertEqual(self.live.pace(), 10)

    def test_many_servers_take_longer(self):
        self.found = {f"n{number}": f"http://n{number}:9100" for number in range(350)}
        self.pass_time(9, every=1)
        self.assertEqual(self.live.pace(), 4)
        self.assertEqual(len(self.asked), 3 * 350)
        self.found = {f"n{number}": f"http://n{number}:9100" for number in range(2000)}
        self.pass_time(40, every=1)
        self.asked.clear()
        self.pass_time(40, every=1)
        self.assertEqual(self.asked, [])  # Prometheus is as fast as that.

    def test_without_many_of_them_it_would_be_another_cluster(self):
        self.dead = {"http://n1:9100/metrics"}
        self.pass_time(6, every=1)
        self.assertNotIn("cpu", self.live.lines(self.live.grid(1)))
        self.assertEqual(set(self.live.newest(1)), {"head", "n2", "n3", "n4"})

    def test_the_cards_of_this_server(self):
        self.cards.return_value = {"gpu": 70, "gpu_temp": 60}
        self.pass_time(20, every=1)
        self.assertEqual(self.cards.call_count, 4)
        self.assertEqual(self.live.lines(self.live.grid(1))["gpu"][-1], 70)
        self.cards.return_value = {}
        self.pass_time(60, every=1)
        self.assertEqual(self.cards.call_count, 5)  # One that has none is not asked all the time.

    def test_lines_of_single_servers(self):
        self.pass_time(10, every=1)
        grid = self.live.grid(1)
        kept = {"n1": [(grid.start, 10)], "gone": [(grid.end - 100, 3)]}
        lines = self.live.servers("cpu", grid, kept)
        self.assertEqual((lines["n1"][0], lines["n1"][-1], lines["gone"][-1]), (10, 50, None))
        self.assertEqual(self.live.servers("gpu_temp", grid, kept)["n1"][0], 10)
        self.assertEqual(set(self.live.servers("gpu_temp", grid, kept)), {"n1", "gone"})

    def test_when_to_ask_again(self):
        self.pass_time(3)  # The clock says 3, so the last points are at 3 and at 0.
        self.assertEqual([self.live.wait(self.live.grid(every)) for every in (1, 5, 10)], [1, 2.1, 7.1])
        self.clock.at += 1.5  # The point of this second is late.
        self.assertEqual(self.live.wait(self.live.grid(1)), 0.2)

    def test_prometheus_is_away(self):
        self.live.find = mock.Mock(side_effect=HTTPException(status_code=503))
        self.pass_time(5, every=1)
        self.assertEqual((self.asked, self.live.lines(self.live.grid(1))["server_cpu"][-1]), ([], 25))


class Pages(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        history = metrics_history.History(Path(folder.name) / "metrics.sqlite3")
        self.addCleanup(history.close)
        for when in range(NOW - 1500, NOW + 1, 15):
            history.add({"cpu": 20, "jobs_running": 3, "server_memory": 40, "watts:n1": 300}, now=when)
        own = live.Live("head", metrics_history.Recent(), dict, dict)
        for name, value in (("HISTORY", history), ("LIVE", own), ("LIVE_LINES", {}), ("LIVE_DRAWN", {}), ("session_user", lambda token: "hana"), ("has_permission", lambda user, what: self.may)):
            patch = mock.patch.object(d_aquila, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        patch = mock.patch.object(live, "time", Clock())
        patch.start()
        self.addCleanup(patch.stop)
        self.client, self.may = TestClient(d_aquila.app), True

    def test_the_minutes_before_somebody_looked(self):
        for every, count in ((1, 120), (5, 120), (10, 120)):
            data = self.client.get(f"/api/live?every={every}").json()
            self.assertEqual((data["step"], data["count"], data["start"]), (every, count, NOW - (count - 1) * every))
            self.assertEqual(data["series"], {"cpu": [20] * count, "jobs_running": [3] * count, "server_memory": [40] * count})
        self.assertEqual(self.client.get("/api/live?every=2").status_code, 400)

    def test_lines_of_single_servers(self):
        rows = [{"metric": {"instance": "n1:9100"}, "values": [[when, "10"] for when in range(NOW - 600, NOW + 1, 15)]}]
        asked = []

        def prometheus(path, params):
            asked.append(params)
            return {"result": rows if params["query"] != "node_uname_info" else []}

        with mock.patch.object(d_aquila, "prometheus", prometheus):
            for _ in range(3):
                data = self.client.get("/api/live/nodes?metric=cpu&every=5").json()
        self.assertEqual((data["unit"], data["nodes"], len(asked)), ("%", {"n1": [10] * 120}, 2))  # Prometheus has nothing new for 15 seconds.
        with mock.patch.object(d_aquila, "prometheus", side_effect=HTTPException(status_code=503, detail="gone")):
            data = self.client.get("/api/live/nodes?metric=power&every=1").json()
        self.assertEqual((data["error"], data["nodes"]), ("gone", {"n1": [300] * 120}))
        self.assertEqual(self.client.get("/api/live/nodes?metric=secrets").status_code, 400)
        self.may = False
        self.assertEqual((self.client.get("/api/live/nodes").status_code, self.client.get("/api/live").status_code), (403, 200))

    def test_the_same_lines_are_drawn_once_for_everybody(self):
        """All who look are told the same moment for the next question. With 500 servers ten people kept the server busy for two seconds of every five."""
        own, drawn = d_aquila.LIVE, []
        draw, one = own.servers, live.Exporter("http://n1:9100/metrics")

        def slowly(*what):
            drawn.append(what[0])
            time.sleep(0.05)
            return draw(*what)

        def ask(people=5):
            with ThreadPoolExecutor(people) as pool:
                answers = {answer.text for answer in pool.map(lambda _: self.client.get("/api/live/nodes?metric=cpu&every=1"), range(people))}
            self.assertEqual(len(answers), 1)
            return {name: cells[-1] for name, cells in json.loads(answers.pop())["nodes"].items()}, len(drawn)

        with mock.patch.object(own, "servers", slowly), mock.patch.object(own, "_others"), mock.patch.object(d_aquila, "prometheus", return_value={"result": []}):
            self.assertEqual((ask(), ask()), (({}, 1), ({}, 1)))
            for number, busy in enumerate((70, 30), 1):  # Every new second counts at once,
                one.now, one.when, one.fresh = {"cores": 4, "cpu": busy, "memory_total": 100, "memory_free": 40, "net_rx": 5, "net_tx": 5}, live.time.monotonic(), True
                own._exporters = {"n1": one}
                own.tick(NOW + number)
                self.assertEqual((ask()[0]["n1"], len(drawn)), (busy, 1 + number))
            d_aquila.LIVE_LINES["cpu", 1].last = {"n2": [(NOW + 2, 11)]}, "gone"  # and so does what Prometheus says.
            self.assertEqual((ask()[0]["n2"], len(drawn)), (11, 4))
            self.assertEqual(self.client.get("/api/live/nodes?metric=cpu&every=1").json()["error"], "gone")
            self.assertEqual(self.client.get("/api/live/nodes?metric=memory&every=1").json()["metric"], "memory")

    def test_whom_to_ask(self):
        def target(instance, url, health="up"):
            return {"labels": {"job": "node", "instance": instance}, "scrapeUrl": url, "health": health}

        targets = [
            target("gpu01:9100", "http://10.0.0.1:9100/metrics"), target("oss01:9100", "http://OSS01:9100/metrics"), target("gpu02:9100", "http://gpu02:9100/metrics", "down"),
            target("gpu03:9400", "http://gpu03:9400/metrics"), target("far:9100", "http://far.example.org:9100/metrics?collect[]=cpu"),
        ]
        names = [{"metric": {"job": "node", "instance": f"{name}:9100", "nodename": f"{name}.example.org"}, "value": [NOW, "1"]} for name in ("gpu01", "oss01", "gpu02", "far")]
        with mock.patch.object(d_aquila, "prometheus", return_value={"activeTargets": targets}), mock.patch.object(d_aquila, "prom_vector", return_value=names), \
                mock.patch.object(d_aquila, "hosts_of_today", return_value={"oss01": "10.0.0.7"}):
            self.assertEqual(d_aquila.node_exporters(), {
                "gpu01": "http://10.0.0.1:9100/metrics", "oss01": "http://10.0.0.7:9100/metrics", "far": "http://far.example.org:9100/metrics?collect[]=cpu",
            })

    def test_the_log_does_not_fill_up(self):
        def told(path, status=200, method="GET"):
            return serve.NotLive().filter(logging.LogRecord("uvicorn.access", logging.INFO, "", 0, '%s - "%s %s HTTP/%s" %d', ("10.0.0.9:5", method, path, "1.1", status), None))

        for path in ("/api/live?every=1", "/api/live/nodes?metric=cpu", "/api/nodes", "/api/summary?range=1h", "/api/health", "/api/jobs/7", "/api/backups", "/api/report?begin=2026-01-01", "/api/services"):
            self.assertEqual((told(path), told(path, 500), told(path, 401)), (False, True, True), path)
        self.assertFalse(told("/api/clusters/news", method="POST"))
        # What somebody did or took away stays readable.
        for path, method in (("/api/jobs", "POST"), ("/api/backups/d-aquila-20260101-030000-night.tar.gz", "GET"), ("/api/report.xlsx?begin=2026-01-01", "GET"), ("/api/auth/login", "POST"), ("/", "GET")):
            self.assertTrue(told(path, method=method), path)
        self.assertTrue(serve.NotLive().filter(logging.LogRecord("uvicorn.access", logging.INFO, "", 0, "something else", None, None)))


if __name__ == "__main__":
    unittest.main()
