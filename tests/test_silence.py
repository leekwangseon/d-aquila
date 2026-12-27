"""What D-aquila says about the others while Prometheus, Slurm or a server does not answer: that it does not know, and nothing that looks like a number."""

from __future__ import annotations

import socket
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.error
from collections import Counter
from datetime import date
from pathlib import Path
from unittest import mock

from fastapi import HTTPException

from backend import alerts, d_aquila, ledger, live, parts, patience, report, slurm_jobs

GONE = HTTPException(status_code=503, detail="Prometheus에 연결하지 못했습니다. 답이 없습니다. 주소와 방화벽을 확인하세요.")


class Silence(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        watcher = alerts.Watcher(self.folder, [], dict, lambda: alerts.Writer("Demo"))
        self.values = {}
        self.away = False
        self.asked = []
        self.replace(
            WATCHER=watcher, IS_WINDOWS=False, prometheus=self.prometheus, METER_LAST={}, ASKED_PROMETHEUS=set(), ASKED_AT={"last": -float("inf")}, STARTED=time.monotonic() - 1000,
            LOOKED={**d_aquila.LOOKED, "nodes": [], "reached": {}, "servers": {}, "quiet": set(), "afar": set(), "at": time.monotonic()},
        )
        self.replace(socket, gethostname=lambda: "head01")
        self.seen = watcher.problems.seen

    def replace(self, where=d_aquila, **values):
        for name, value in values.items():
            patch = mock.patch.object(where, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def prometheus(self, path, params=None):
        query = (params or {}).get("query", path)
        self.asked.append(query)
        if self.away:
            raise GONE
        return {"result": next((rows for words, rows in self.values.items() if words in query), []), "activeTargets": self.values.get("targets", [])}

    def was_there(self, **servers):
        self.seen.add("prometheus")
        self.seen.update(f"{d_aquila.SERVER_NOTE}{host} {name}" for name, host in servers.items())


def answers(value, **labels):
    return {"metric": labels, "value": [0, str(value)]}


class Waking(unittest.TestCase):
    def test_a_node_that_slurm_wakes_up_is_not_down(self):
        for state in ("MIXED+NOT_RESPONDING+POWERING_UP", "IDLE+POWER_UP*"):
            self.assertNotEqual(alerts.node_condition(state), "down", state)
        for state in ("DOWN+NOT_RESPONDING+POWERING_UP", "DOWN+POWERED_DOWN", "IDLE+NOT_RESPONDING", "IDLE*"):
            self.assertEqual(alerts.node_condition(state), "down", state)


class FromAfar(Silence):
    """A probe asks from another server. It answers on when the server is off."""

    def row(self, job, health, url):
        return {"job": job, "instance": "10.0.0.5:9100" if job == "node" else "10.0.0.5", "health": health, "scrapeUrl": url, "answered": True}

    def test_a_ping_does_not_speak_for_the_server(self):
        near, far = self.row("node", "down", "http://10.0.0.5:9100/metrics"), self.row("ping", "up", "http://192.0.2.1:9115/probe?module=icmp&target=10.0.0.5")
        self.assertEqual((d_aquila.from_afar(near), d_aquila.from_afar(far)), (False, True))
        self.assertFalse(d_aquila.from_afar(self.row("node", "up", "http://[not an address/metrics")))
        reached = mock.Mock(return_value={"10.0.0.5": False})
        self.replace(ask_servers=reached, board_power=lambda *_: None)
        d_aquila.look_at_servers([near, far], {"10.0.0.5": "node05"}, [], set())
        self.assertEqual([row["job"] for row in reached.call_args.args[0]], ["node"])
        self.assertEqual(d_aquila.LOOKED["afar"], {("ping", "10.0.0.5")})

    def test_the_list_of_servers_does_not_believe_it_either(self):
        self.values["(up)"] = [answers(0, instance="10.0.0.5:9100", job="node"), answers(1, instance="10.0.0.5", job="ping")]
        d_aquila.LOOKED["afar"] = {("ping", "10.0.0.5")}
        self.assertFalse(d_aquila.answers_of({"10.0.0.5": "node05"})["10.0.0.5"])


class WhoAnswered(Silence):
    def rows(self, *healths):
        return [{"job": job, "instance": "cpu01", "health": health} for job, health in zip(("node", "dcgm"), healths)]

    def told(self, *healths):
        return [row["answered"] for row in d_aquila.remember_answers(self.rows(*healths))]

    def test_two_exporters_with_the_same_instance_are_two(self):
        self.assertEqual(self.told("up", "down"), [True, False])

    def test_what_an_older_one_noted_is_told_apart(self):
        self.seen.add("up:cpu01")
        self.away = True
        self.assertEqual(self.told("up", "down"), [True, True])  # Nobody can say yet which of them it was.
        self.away = False
        d_aquila.ASKED_AT["last"] = -float("inf")
        self.values["max_over_time"] = [answers(1, instance="cpu01", job="node")]
        self.assertEqual(self.told("up", "down"), [True, False])
        self.assertNotIn("up:cpu01", self.seen)

    def test_an_old_note_of_a_single_exporter_goes_on(self):
        self.seen.add("up:cpu01")
        self.away = True
        self.assertEqual([row["answered"] for row in d_aquila.remember_answers(self.rows("down"))], [True])

    def test_a_long_question_without_an_answer_is_asked_later_again(self):
        self.away = True
        self.told("up", "down"), self.told("up", "down")
        self.assertEqual(sum("max_over_time" in query for query in self.asked), 1)
        d_aquila.ASKED_AT["last"] = -float("inf")
        self.away, self.values["max_over_time"] = False, [answers(1, instance="cpu01", job="dcgm")]
        self.assertEqual(self.told("up", "down"), [True, True])


class Power(Silence):
    def test_the_sum_is_missing_and_not_small(self):
        nodes = {f"n{number:02}": 500.0 for number in range(1, 11)}
        self.replace(METERED={"count": 0, "own": set(), "servers": 11, "answers": True}, server_watts=lambda names: {"head01": 300.0} if self.away else {"head01": 300.0, **nodes}, hardware_names=lambda: None if self.away else {})
        self.assertEqual(d_aquila.power_numbers()["power"], 5300)
        self.away = True
        told = d_aquila.power_numbers()
        self.assertEqual((told.get("power"), told["watts:head01"]), (None, 300))
        self.away = False
        self.assertEqual(d_aquila.power_numbers()["power"], 5300)

    def test_one_meter_less_does_not_hide_the_sum(self):
        watts = {f"n{number:02}": 500.0 for number in range(1, 11)}
        self.assertEqual(d_aquila.sum_of_watts(watts), 5000)
        del watts["n01"]
        self.assertEqual(d_aquila.sum_of_watts(watts), 4500)

    def test_servers_that_are_off_draw_nothing(self):
        watts = {f"n{number:02}": 500.0 for number in range(1, 11)}
        d_aquila.sum_of_watts(watts)
        d_aquila.LOOKED["nodes"] = [{"name": name, "state": "IDLE+POWERED_DOWN"} for name in watts if name != "n01"]
        self.assertEqual(d_aquila.sum_of_watts({"n01": 500.0}), 500)

    def test_the_report_knows_which_hours_are_missing(self):
        book = ledger.Ledger(self.folder / "ledger.sqlite3", None)
        day = date(2026, 1, 20)
        begin = ledger.start_of(day, None)

        def rows(away):
            others = [{"name": f"n{number}", "kind": "slurm", "on": None if away else True, "slurm": "usable", **({} if away else {"watts": 500.0})} for number in range(4)]
            return [{"name": "head01", "kind": "self", "on": True, "watts": 300.0}, *others]

        for minute in range(24 * 60 + 1):
            book.add(rows(10 * 60 < minute <= 20 * 60), begin + minute * 60)
        measured = report.Measured(book, day, day, lambda first, last: [(int(begin + 12 * 3600), {"power": 300.0})])
        told = report.power(measured, 100.0, None)
        self.assertEqual((told["hours"], told["hours_all"], told["mean"], told["kwh"]), (14, 24, 2300, 32.2))


class Others(Silence):
    def test_servers_do_not_vanish_with_prometheus(self):
        self.was_there(oss01="10.0.0.7", head01="10.0.0.1")
        found = d_aquila.beside_slurm([], None, {}, {"filesystems": [], "servers": []}, {})
        self.assertEqual([(row["name"], row["state"]) for row in found if row["kind"] == "watched"], [("oss01", "UNKNOWN")])
        with mock.patch.object(d_aquila.LIVE, "_exporters", {"oss01": mock.Mock(when=time.monotonic() - 3)}):
            self.assertEqual(d_aquila.beside_slurm([], None, {}, {"filesystems": [], "servers": []}, {})[0]["state"], "MONITORED")
        self.seen.clear()
        self.assertEqual([row["kind"] for row in d_aquila.beside_slurm([], None, {}, {"filesystems": [], "servers": []}, {})], ["self"])

    def test_the_sums_say_why_there_are_none(self):
        self.was_there(oss01="10.0.0.7")
        self.replace(summary=lambda: {"cpu": 0}, site_location=lambda: "Demo")
        self.assertEqual(d_aquila.summary_or_reason(), {"cpu": 0})
        self.away = True
        told = d_aquila.summary_or_reason()
        self.assertEqual((told["unavailable"], told["error"]), (True, GONE.detail))
        self.seen.clear()  # Nobody ever collected anything here: this server speaks for itself.
        self.assertEqual(d_aquila.summary_or_reason(), {"cpu": 0})

    def test_the_cards_of_this_server_are_not_those_of_all(self):
        self.replace(own_cards=lambda: {"gpu": 3.0})
        self.away = True
        self.assertEqual(d_aquila.cards_right_now(), {"gpu": 3.0})
        self.was_there(gpu01="10.0.0.7")
        self.assertEqual(d_aquila.cards_right_now(), {})

    def test_the_same_server_has_one_name(self):
        self.replace(read_nvidia_smi=lambda: {"summary": {"count": 0}}, CARDS=mock.Mock(ask=lambda text: "heat"))
        self.values["heat"] = [answers(93, instance="gpu01.hpc.example.org:9400"), answers(50, instance="10.0.0.9:9400")]
        self.assertEqual(d_aquila.gpu_heat({}), {"gpu01": 93.0, "10.0.0.9": 50.0})

    def test_a_missing_spare_fan_is_no_part(self):
        fan = {"name": "Fan 1", "level": "ok"}
        spare = {"name": "Spare", "level": "warn", "spare": True, "quiet": False}
        self.replace(parts_view=lambda: [{"parts": {"fan": [fan, spare]}}])
        self.assertEqual(d_aquila.count_parts()["all"], parts.counted([fan, spare])["count"])


class Live(Silence):
    def exporters(self, base, **urls):
        self.values["targets"] = [{"labels": {"job": "node", "instance": f"{name}:9100"}, "scrapeUrl": url, "health": "up"} for name, url in urls.items()]
        self.replace(prometheus_base_url=lambda: base, hosts_of_today=dict, prom_vector=lambda query: [answers(1, job="node", instance=f"{name}:9100", nodename=name) for name in urls])
        return d_aquila.node_exporters()

    def test_localhost_is_the_server_of_prometheus(self):
        self.assertEqual(self.exporters("http://prom01:9090", prom01="http://localhost:9100/metrics"), {"prom01": "http://prom01:9100/metrics"})
        self.assertEqual(self.exporters("http://127.0.0.1:9090", prom01="http://localhost:9100/metrics", head01="http://127.0.0.1:9100/metrics"), {"head01": "http://127.0.0.1:9100/metrics"})

    def test_the_servers_go_on_without_prometheus(self):
        found = mock.Mock(return_value={"n1": "http://10.0.0.1:9100/metrics"})
        one = live.Live.__new__(live.Live)
        one.find, one.counts, one._exporters, one._finding = found, dict, {}, True
        one._learn()
        found.side_effect = GONE
        one._finding = True
        one._learn()
        self.assertEqual((list(one._exporters), one._finding), (["n1"], False))


class Shared(Silence):
    def test_pages_share_one_answer(self):
        calls = Counter()

        def ask():
            calls["ask"] += 1
            time.sleep(0.2)
            return {"x": 1}

        question = d_aquila.InTime(lambda: d_aquila.answer_or_error(ask), None, good_for=1)
        self.assertEqual([d_aquila.shared(question, 3) for _ in range(5)], [{"x": 1}] * 5)
        self.assertEqual(calls["ask"], 1)

    def test_a_slow_prometheus_is_asked_some_at_a_time(self):
        def slow(path, params=None):
            time.sleep(0.05)
            return {"result": [answers(7, instance="oss01:9100", job="node")]}

        self.replace(prometheus=slow, site_location=lambda: {}, CARDS=mock.Mock(ask=lambda text: text, there=()), hardware_names=lambda: {"oss01:9100": "oss01"},
                     whole_cluster=lambda: {"cores": 0, "gpus": 0, "memory": 0}, that_count=lambda: None)
        began = time.monotonic()
        told = d_aquila.summary()
        self.assertEqual((told["cpu_alloc"], told["jobs_pending"], told["network"]["rx_bytes_per_sec"]), (7, 7, 7))
        self.assertLess(time.monotonic() - began, 0.5)  # Sixteen questions.

    def test_what_answered_is_looked_through_while_others_write_it_down(self):
        """The graphs note a meter in the same moment. A set that grows while somebody walks through it breaks the whole look."""
        seen = d_aquila.WATCHER.problems.seen
        seen.update(f"up:n{number}:9100 node" for number in range(3000))
        stop = threading.Event()

        def write():
            number = 0
            while not stop.is_set():
                number += 1
                seen.add(f"meter:x{number}")
                seen.discard(f"meter:x{number - 500}")

        writer = threading.Thread(target=write, daemon=True)
        writer.start()
        try:
            for _ in range(60):
                d_aquila.remember_answers([{"instance": f"n{number}:9100", "job": "node", "health": "up"} for number in range(3000)])
        finally:
            stop.set()
            writer.join()

    def test_a_late_answer(self):
        stop = mock.Mock(side_effect=lambda: time.sleep(1.0) or {"x": 1})
        question = d_aquila.InTime(lambda: d_aquila.answer_or_error(stop), {"answer": {"x": 0}, "at": time.monotonic() - 100})
        self.replace(SHARED_WAIT=0.05)
        with self.assertRaises(HTTPException) as caught:
            d_aquila.shared(question, 0.05)
        self.assertEqual(caught.exception.status_code, 503)
        question.last = {"answer": {"x": 0}, "at": time.monotonic() - 30}
        self.assertEqual(d_aquila.shared(question, 0.05), {"x": 0, "age": 30})

    def test_the_first_page_after_a_quiet_time_waits_for_a_slow_answer(self):
        """Nobody looked for a while, so the last answer is too old to stand in for the new one. That is no reason to say at once that there is none."""
        question = d_aquila.InTime(lambda: d_aquila.answer_or_error(lambda: time.sleep(0.4) or {"x": 1}), {"answer": {"x": 0}, "at": time.monotonic() - 100})
        self.assertEqual(d_aquila.shared(question, 0.05), {"x": 1})

    def test_why_there_is_no_answer(self):
        question = d_aquila.InTime(lambda: d_aquila.answer_or_error(mock.Mock(side_effect=GONE)), {"answer": {"x": 0}, "at": time.monotonic()})
        with self.assertRaises(HTTPException) as caught:
            d_aquila.shared(question, 3)
        self.assertEqual(caught.exception.detail, GONE.detail)


class WhyNothingComes(unittest.TestCase):
    """A person reads it in the alarm, on the pages and in the settings: no names of errors, and what to look at."""

    def said(self, error):
        with mock.patch.object(d_aquila, "ASKERS", {}), mock.patch.object(patience.Asker, "ask", side_effect=error), self.assertRaises(HTTPException) as caught:
            d_aquila.prometheus("/api/v1/targets")
        return caught.exception.detail

    def test_in_words(self):
        refused, no_name = "서버는 있지만 이 포트에서 답하는 것이 없습니다.", "이런 이름의 서버를 찾을 수 없습니다."
        for error, words in (
            (urllib.error.URLError(ConnectionRefusedError(111, "Connection refused")), refused), (patience.NoAnswer("[Errno 111] Connection refused"), refused),
            (patience.NoAnswer("[WinError 10061] 대상 컴퓨터에서 연결을 거부했으므로 연결하지 못했습니다"), refused),
            (urllib.error.URLError(socket.gaierror(-2, "Name or service not known")), no_name), (patience.NoAnswer("[Errno -3] Temporary failure in name resolution"), no_name),
        ):
            with self.subTest(error=error):
                said = self.said(error)
                self.assertTrue(said.startswith(f"Prometheus에 연결하지 못했습니다. {words}"), said)
                self.assertNotRegex(said, "Errno|WinError|urlopen")
        for error in (patience.NoAnswer("timed out"), urllib.error.URLError(TimeoutError("timed out"))):
            self.assertEqual(self.said(error), "Prometheus에 연결하지 못했습니다. 답이 없습니다. 주소와 방화벽을 확인하세요.")
        self.assertIn("(No route to host)", self.said(patience.NoAnswer("No route to host")))  # What nobody has words for stands there as it came.

    def test_something_else_answers(self):
        self.assertEqual(self.said(urllib.error.HTTPError("http://x", 503, "Service Unavailable", {}, None)), "Prometheus가 오류로 답했습니다. (HTTP 503)")
        with mock.patch.object(d_aquila, "ASKERS", {}), mock.patch.object(patience.Asker, "ask", return_value=b"<html>"), self.assertRaises(HTTPException) as caught:
            d_aquila.prometheus("/api/v1/targets")
        self.assertEqual((caught.exception.status_code, caught.exception.detail), (503, "이 주소에 있는 것은 Prometheus가 아닙니다."))


class Slurm(Silence):
    """A controller that hangs, one that is slow with a single question, and one that is back."""

    def setUp(self):
        super().setUp()
        self.commands, self.hangs = [], {"sinfo", "scontrol"}
        self.replace(slurm_jobs, _execute=self.execute, _host_binary=lambda name: name, _client_cache={"name": None, "expires_at": 0.0}, _silent={"until": -float("inf"), "why": ""})

    def execute(self, client, args, *_):
        self.commands.append(args[0])
        if args[0] in self.hangs:
            raise subprocess.TimeoutExpired(args, 10)
        return subprocess.CompletedProcess(args, 0, "fine", "")

    def ask(self, *args):
        try:
            return slurm_jobs.run_slurm(list(args))
        except HTTPException as exc:
            return exc.status_code

    def test_one_that_hangs_is_waited_for_once(self):
        self.replace(slurm_jobs.shutil, which=lambda name: None)
        self.assertEqual([self.ask("scontrol", "show", "node") for _ in range(4)], [504] * 4)
        self.assertEqual(self.commands, ["sinfo"])

    def test_it_is_back(self):
        self.ask("scontrol", "show", "node")
        self.hangs = set()
        slurm_jobs._silent["until"] = -float("inf")
        self.assertEqual(self.ask("scontrol", "show", "node"), "fine")
        self.assertEqual(self.ask("squeue"), "fine")

    def test_only_one_command_is_slow(self):
        self.hangs = {"scontrol"}
        self.assertEqual((self.ask("scontrol", "show", "node"), self.ask("squeue"), self.ask("squeue")), (504, "fine", "fine"))

    def test_the_reason_is_no_command_line(self):
        with self.assertRaises(HTTPException) as caught:
            slurm_jobs.run_slurm(["squeue"])
        self.assertEqual(caught.exception.detail, "sinfo 응답이 늦어 중단했습니다.")


if __name__ == "__main__":
    unittest.main()
