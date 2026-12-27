"""Several clusters on one screen: the code, the way of a summary, and what happens when one goes silent."""

from __future__ import annotations

import errno
import http.client
import json
import os
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from fastapi.testclient import TestClient

from backend import alerts, clusters, d_aquila, language, own_files


ROOT = Path(__file__).resolve().parents[1]
ONE, TWO = "a" * 16, "b" * 16
KEY = "1" * 64
SUMMARY = {
    "form": 1, "installation": "first", "name": "Physics", "time": 1000.0, "zone": "Asia/Seoul", "build": "abc", "page": "http://192.0.2.7:8000/",
    "nodes": {"all": 4, "usable": 3, "busy": 2, "idle": 1, "drained": 0, "down": 1}, "servers": {"all": 6, "up": 5, "unknown": 0},
    "cpu": {"percent": 41.5, "all": 256, "used": 128}, "gpu": {"percent": 70, "all": 16, "used": 12}, "memory": {"percent": 33, "total_bytes": 2**40},
    "hottest": {"server": "gpu01", "celsius": 71}, "jobs": {"running": 9, "waiting": 2}, "watts": 4200,
    "storage": [{"name": "/home", "percent": 61.2, "total_bytes": 10**14, "limit": 95}, {"name": "/old", "percent": 99.0, "total_bytes": 10**14, "limit": 0}, {"name": "/from an older one", "percent": 3.0, "total_bytes": 1}],
    "problems": [{"kind": "node.down", "key": "node.down:gpu02", "title": "gpu02 꺼짐", "detail": "Slurm 상태 DOWN", "since": 400.0}], "problems_all": 1,
}


def as_bytes(**changes) -> bytes:
    return json.dumps({**SUMMARY, **changes}).encode()


class Codes(unittest.TestCase):
    def test_a_code_comes_back_as_it_was(self):
        for address in ("http://192.0.2.10:8000", "https://hpc.example.com/aquila", "http://[2001:db8::1]:8000", "https://" + "a" * 60 + ".example.com/" + "b" * 19):
            code = clusters.make_code(address, ONE, KEY)
            self.assertEqual(clusters.read_code(code), {"id": ONE, "key": KEY, "address": address})
            self.assertRegex(code, r"^AQUILA1[A-Z2-7]+$")
            self.assertLessEqual(len(code), 250)

    def test_what_a_messenger_does_to_it_does_no_harm(self):
        code = clusters.make_code("http://192.0.2.10:8000", ONE, KEY)
        for text in (f"  {code}\n", f"연결 코드: '{code}' 입니다", code.lower(), f"{code[:40]}\r\n{code[40:80]} {code[80:]}", f"{code} thanks"):
            self.assertEqual(clusters.read_code(text)["id"], ONE, text)

    def test_half_of_it_or_another_letter_is_noticed(self):
        code = clusters.make_code("http://192.0.2.10:8000", ONE, KEY)
        for text in [code[:cut] for cut in range(7, len(code))] + [code[:30] + ("B" if code[30] == "A" else "A") + code[31:], "AQUILA1", "AQUILA1" + "9" * 90]:
            with self.assertRaises(clusters.Trouble) as caught:
                clusters.read_code(text)
            self.assertIn("온전하지", str(caught.exception), text)
        for text in ("", "안녕하세요", code[9:]):
            with self.assertRaises(clusters.Trouble) as caught:
                clusters.read_code(text)
            self.assertIn("연결 코드가 아닙니다", str(caught.exception))

    def test_addresses_as_people_type_them(self):
        for typed, address in {
            " 192.0.2.10:8000 ": "http://192.0.2.10:8000", "http://192.0.2.10:8000/#settings": "http://192.0.2.10:8000", "HTTPS://HPC.Example.com/": "https://hpc.example.com",
            "https://hpc.example.com/aquila/index.html?x=1": "https://hpc.example.com/aquila", "[2001:db8::1]:8000": "http://[2001:db8::1]:8000",
        }.items():
            self.assertEqual(clusters.tidy_address(typed), address)
        for wrong in ("", "ftp://192.0.2.1", "http://", "http://user:secret@192.0.2.1", "http://192.0.2.1:99999", "two words", "javascript:alert(1)", "http://" + "a." * 60 + "com"):
            with self.assertRaises(clusters.Trouble, msg=wrong):
                clusters.tidy_address(wrong)

    def test_plain_text_through_the_internet_is_told(self):
        for address, wanted in {"http://8.8.8.8:8000": True, "https://8.8.8.8": False, "http://10.0.0.5:8000": False, "http://localhost:8000": False, "http://127.0.0.1": False}.items():
            self.assertEqual(clusters.open_to_readers(address), wanted, address)
        with mock.patch.object(socket, "getaddrinfo", return_value=[(2, 1, 6, "", ("8.8.4.4", 0))]):
            self.assertTrue(clusters.open_to_readers("http://hpc.example.com"))
        with mock.patch.object(socket, "getaddrinfo", side_effect=socket.gaierror()):
            self.assertFalse(clusters.open_to_readers("http://hpc.example.com"))


class Summaries(unittest.TestCase):
    def test_a_good_one_stays_as_it_is(self):
        checked = clusters.checked(SUMMARY)
        self.assertEqual({**checked, "page": SUMMARY["page"]}, {**SUMMARY, "cpu": {"percent": 41.5, "all": 256, "used": 128}})
        self.assertEqual(checked["page"], "http://192.0.2.7:8000")

    def test_whatever_is_wrong_is_left_out(self):
        checked = clusters.checked({
            "form": "1", "name": ["x"], "time": float("nan"), "page": "javascript:alert(1)", "secret": 1,
            "nodes": {"all": -1, "busy": "4", "down": True, "other": 3, "idle": 2.0}, "servers": [1], "cpu": {"percent": 101}, "gpu": None, "memory": {"percent": float("inf"), "total_bytes": 10**400},
            "hottest": {"server": "a", "celsius": "hot"}, "watts": -5, "storage": [{"name": "/a"}, {"percent": 3}, 7, {"name": "/b", "percent": 3, "extra": "x", "limit": "95"}], "problems": {"a": 1}, "problems_all": 10**30,
        })
        self.assertEqual(checked, {"form": 0, "nodes": {"idle": 2}, "storage": [{"name": "/b", "percent": 3.0, "total_bytes": None}], "problems": [], "problems_all": 0})
        for strange in (None, [], "text", 5):
            self.assertEqual(clusters.checked(strange)["problems"], [])

    def test_letters_that_do_not_exist_cost_only_their_field(self):
        found = clusters.checked(json.loads(as_bytes(page="http://192.0.2.7/\ud800", name="\ud800Physics\u202e")))
        self.assertEqual((found.get("page"), found["name"], found["watts"]), (None, "Physics", 4200))

    def test_texts_are_short_and_on_one_line(self):
        problem = {"kind": "node.down", "key": "k" * 900, "title": "a\u202eb\n<b>" + "x" * 900, "detail": "\x00" + "y" * 9000}
        found = clusters.checked({"problems": [problem] * 80 + [{**problem, "kind": "Bad Kind"}], "problems_all": 81, "name": "\ud800Lab"})
        self.assertEqual((len(found["problems"]), found["problems_all"], found["name"]), (50, 81, "Lab"))
        first = found["problems"][0]
        self.assertEqual((len(first["key"]), len(first["title"]), len(first["detail"])), (200, 200, 500))
        self.assertTrue(first["title"].startswith("ab <b>"))

    def test_it_always_fits_into_a_message(self):
        many = [{"kind": "node.down", "key": f"node.down:{number}", "title": "가" * 200, "detail": "나" * 500, "since": 1} for number in range(200)]
        body = clusters.in_bytes({**SUMMARY, "problems": many, "problems_all": 200, "name": "bad \udcff name"})
        self.assertLessEqual(len(body), clusters.MOST_BYTES)
        found = clusters.checked(json.loads(body))
        self.assertGreater(len(found["problems"]), 10)
        self.assertEqual(found["problems_all"], 200)

    def test_what_is_urgent_stands_first(self):
        rows = [{"kind": kind, "key": f"{kind}:{place}", "title": "t", "since": since} for kind, place, since in (("disk.full", "/a", 100), ("disk.failed", "x weak", 200), ("disk.failed", "x", 900))]
        shown = clusters.card({"time": 1000, "problems": rows}, 50000)
        self.assertEqual([(row["level"], row["since"]) for row in shown["problems"]], [("bad", 49900), ("warn", 49100), ("warn", 49200)])  # In the time of the center.
        self.assertEqual([clusters.state_of({"problems": problems, "problems_all": len(problems)}, 1, quiet) for problems, quiet in ((shown["problems"], 5), (shown["problems"][1:], 5), ([], 5), ([], 181), ([], None))], ["trouble", "watch", "fine", "silent", "waiting"])

    def test_the_name_does_not_get_into_the_english_of_a_problem(self) -> None:
        row = {"id": ONE, "name": "첫째 클러스터", "heard": 1.0, "quiet": 0.0, "tell": True, "problems_all": 2, "problems": [{"key": "a.b:1", "title": "/data 저장 공간 94% 사용"}, {"key": "a.b:2", "title": "shelf1 12번 디스크 이상 징후"}]}
        found = alerts.judge_clusters([row], {}, str, clusters.OLD).bad
        self.assertEqual([language.say(problem.title, "en") for problem in found], ["첫째 클러스터 · Storage /data is 94% full", "첫째 클러스터 · shelf1: disk 12 may fail soon"])

    def test_problems_without_room_still_count(self):
        shown = clusters.card(clusters.checked(json.loads(as_bytes(problems=[], problems_all=7))), 1000)
        self.assertEqual((clusters.state_of(shown, 1000, 0), clusters.state_of(shown, 1000, 999)), ("watch", "silent"))

    def test_what_has_just_broken_is_not_called_fine(self):
        states = [clusters.state_of({"problems": [], "problems_all": 0, "values": values}, 1, 0) for values in ({}, {"nodes": {"all": 3, "down": 0}}, {"nodes": {"all": 3, "down": 1}}, {"parts": {"all": 9, "failed": 1}})]
        self.assertEqual(states, ["fine", "fine", "watch", "watch"])

    def test_here_the_same_is_urgent_as_there(self):
        for key, urgent in {"node.down:n1": True, "node.drain:n1": False, "disk.failed:b:3": True, "disk.failed:b:3 weak": False, "gpu.hot:n1": False, alerts.DISKS_SILENT.key: True, "robot.sad:x": False, "no colon": False}.items():
            self.assertEqual((clusters.level_of({"kind": "a.b", "key": key}), alerts.is_urgent(f"cluster.problem:{ONE}:{key}")), ("bad" if urgent else "warn", urgent), key)
        self.assertTrue(alerts.is_urgent(f"cluster.silent:{ONE}"))
        self.assertFalse(alerts.is_urgent("cluster.problem:"))

    def test_the_sums_leave_out_what_is_old(self):
        shown = clusters.card(SUMMARY, 1000)
        total = clusters.sums([{**shown, "old": False}, {**shown, "old": False}, {**shown, "old": True}, {"old": False, "values": {"servers": {"all": 1, "up": 1}}}])
        self.assertEqual((total["nodes"]["all"], total["servers"]["all"], total["gpu"], total["jobs"]["running"], total["watts"]), (8, 13, {"all": 32, "used": 24}, 18, 8400))


class WithABook(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.book = self.open_book()

    def open_book(self) -> clusters.Book:
        book = clusters.Book(self.folder / "clusters.sqlite3")
        self.addCleanup(book.close)
        return book


class Books(WithABook):
    def test_numbers_only_grow(self):
        self.assertEqual([self.book.receive(ONE, number, as_bytes(), 5000) for number in (10, 10, 9, 11)], ["", "number", "number", ""])
        self.book.close()
        again = self.open_book()
        self.assertEqual((again.last(ONE)["number"], again.receive(ONE, 11, as_bytes(), 5000), again.last(ONE)["summary"]["name"]), (11, "number", "Physics"))
        if os.name == "posix":
            self.assertEqual(stat.S_IMODE((self.folder / "clusters.sqlite3").stat().st_mode), 0o600)

    def test_a_second_installation_with_the_same_code_is_noticed(self):
        self.assertEqual(self.book.receive(ONE, 1, as_bytes(), 5000), "")
        self.assertEqual(self.book.receive(ONE, 2, as_bytes(installation="second"), 5060), "other")
        self.assertEqual((self.book.last(ONE)["number"], self.book.receive(ONE, 2, as_bytes(), 5070)), (1, ""))
        # The server was set up again: nobody else uses the code any more.
        self.assertEqual(self.book.receive(ONE, 3, as_bytes(installation="second"), 5070 + clusters.REPLACED_AFTER), "")
        self.book.welcome_another(ONE)
        self.assertEqual(self.book.receive(ONE, 4, as_bytes(), 5071 + clusters.REPLACED_AFTER), "")

    def test_what_makes_no_sense_is_not_kept(self):
        for body in (b"", b"\xff", b"[1]", b"{}", b"[" * 60000, as_bytes(form=None), as_bytes(installation="")):
            self.assertEqual(self.book.receive(ONE, 1, body, 5000), "form")
        self.assertIsNone(self.book.last(ONE))

    def test_curves(self):
        now = 1_800_000_000.0
        for minute in range(0, 60):
            self.book.receive(ONE, minute + 1, as_bytes(cpu={"percent": 20 if minute < 30 else 60}), now - 3600 + minute * 60)
        begin, step, count = clusters.grid(24, now)
        lines = self.book.curves(24, now)[ONE]
        self.assertEqual((step, count, begin + (count - 1) * step), (900, 96, now // 900 * 900))
        self.assertEqual(lines["cpu"][-5:-1], [20, 20, 60, 60])
        self.assertTrue(all(cell is None for cell in lines["cpu"][:-5]))
        self.assertEqual(set(lines), set(clusters.CURVES))
        self.book.forget(ONE)
        self.assertEqual((self.book.curves(24, now), self.book.last(ONE)), ({}, None))

    def test_the_settings_file_may_hold_anything(self):
        row = {"id": ONE, "key": KEY, "address": "http://192.0.2.10:8000"}
        kept = clusters.kept_rows([{**row, "name": 5}, {**row, "name": " Physics "}, {**row, "key": "x"}, {**row, "address": None}, "x"])
        self.assertEqual([item["name"] for item in kept], [ONE, "Physics"])

    def test_a_full_disk_makes_nobody_silent(self):
        with mock.patch.object(self.book, "_open", side_effect=OSError("full")), self.assertLogs("uvicorn.error"):
            self.assertEqual(self.book.receive(ONE, 1, as_bytes(), 5000), "")
            self.assertEqual((self.book.last(ONE)["heard"], self.book.curves(24, 5000)), (5000, {}))


class Alarms(WithABook):
    """From the look at the clusters to the book of problems, as the watcher does it."""

    def setUp(self):
        super().setUp()
        self.problems = alerts.ProblemBook(self.folder / "alerts.json")
        self.rows = [self.row(ONE, "Physics"), self.row(TWO, "Chemistry")]

    @staticmethod
    def row(cluster, name, **more):
        return {"id": cluster, "name": name, "tell": False, "heard": 0.0, "quiet": 10.0, "problems": [], "problems_all": 0, **more}

    def step(self, now):
        found = alerts.judge_clusters(self.rows, self.problems.known({"cluster.silent", "cluster.problem"}), lambda seconds: f"at {seconds:.0f}", clusters.OLD)
        self.problems.update(found, 1_000_000 + now)
        return sorted(row["title"] for row in self.problems.open_problems())

    def test_silence_is_told_after_five_minutes(self):
        told = {}
        for now in range(0, 420, 30):
            self.rows[0]["quiet"] = now
            told[now] = self.step(now)
        self.assertEqual((told[300], told[330]), ([], ["Physics 소식 끊김"]))
        self.assertIn("at 0부터", self.problems.open_problems()[0]["detail"])
        self.assertIn("D-aquila가 꺼졌거나", self.problems.open_problems()[0]["detail"])
        self.rows[0]["quiet"] = 1
        self.assertEqual([self.step(now) for now in (420, 540)], [["Physics 소식 끊김"], []])

    def test_what_only_happens_there_is_never_solved_here(self):
        problem = {"key": "server.restarted:n7", "title": "n7 저절로 다시 켜짐", "detail": ""}
        self.rows[0].update(tell=True, problems=[problem], problems_all=1)
        self.step(0)
        started, _ = self.problems.news("email", {"cluster.problem"}, 1_000_100)
        self.assertEqual([item["title"] for item in started], ["Physics · n7 저절로 다시 켜짐"])
        self.assertNotIn("해결되면", alerts.Writer("Demo").started(started, 0)[1])
        self.problems.told(started, "email", 1_000_100)
        self.rows[0].update(problems=[], problems_all=0)
        for now in (3600, 3900, 7200):
            self.step(now)
        self.assertEqual(self.problems.news("email", {"cluster.problem"}, 1_007_300), ([], []))
        self.assertEqual([alerts.happens_once(f"cluster.problem:{ONE}:{key}") for key in ("memory.out:n1", "node.down:n1")], [True, False])

    def test_all_at_once_is_more_likely_the_network_here(self):
        for row in self.rows:
            row["quiet"] = 400
        self.step(0)
        self.assertEqual(len(self.step(150)), 2)
        self.assertIn("이 서버의 네트워크", self.problems.open_problems()[0]["detail"])
        self.rows = self.rows[:1]
        self.step(180)
        self.assertIn("D-aquila가 꺼졌거나", next(row for row in self.problems.open_problems() if "Physics" in row["title"])["detail"])

    def test_one_that_was_never_heard_or_was_removed_is_no_problem(self):
        self.rows[0].update(heard=None, quiet=None)
        self.rows[1]["quiet"] = 400
        self.step(0)
        self.assertEqual(self.step(150), ["Chemistry 소식 끊김"])
        self.rows.pop()
        self.step(180)
        self.assertEqual(self.step(310), [])

    def test_its_problems_are_told_here_when_somebody_wants_that(self):
        problem = SUMMARY["problems"][0]
        self.rows[0].update(problems=[problem], problems_all=1)
        self.assertEqual(self.step(0), [])
        self.rows[0]["tell"] = True
        self.assertEqual(self.step(30), ["Physics · gpu02 꺼짐"])  # It waited there already.
        self.assertEqual(self.problems.open_problems()[0]["since"], 400)
        # Silence says nothing about it, not even after days.
        self.rows[0]["quiet"] = 400
        for day in range(4):
            told = self.step(60 + day * 86000)
        self.assertEqual(told, ["Physics · gpu02 꺼짐", "Physics 소식 끊김"])
        now = 60 + 3 * 86000
        self.rows[0].update(quiet=5, problems=[], problems_all=0)
        self.step(now + 30)
        self.assertEqual(self.step(now + 160), [])

    def test_one_that_found_no_room_is_not_over(self):
        first, second = ({**SUMMARY["problems"][0], "key": f"node.down:{name}", "title": name} for name in ("n1", "n2"))
        self.rows[0].update(tell=True, problems=[first, second], problems_all=2)
        self.step(0)
        self.rows[0].update(problems=[first], problems_all=60)
        self.step(30)
        self.assertEqual(self.step(200), ["Physics · n1", "Physics · n2"])
        self.rows[0]["tell"] = False
        self.step(230)
        self.assertEqual(self.step(400), [])


class Requests(WithABook):
    """The addresses, asked inside one program. The two that talk to each other are below."""

    def setUp(self):
        super().setUp()
        config = {**d_aquila.load_runtime_config(), "clusters": [{"id": ONE, "key": KEY, "name": "Physics", "address": "http://192.0.2.10:8000", "added": 1.0, "tell": False}], "centers": []}
        for name, value in {"CLUSTER_BOOK": self.book, "GENERATED_DIR": self.folder, "CONFIG_PATH": self.folder / "config.json", "AUDIT_LOG_PATH": self.folder / "audit.log", "RUNTIME_CONFIG": config, "STARTED": time.monotonic() - 9000,
                            "WATCHER": alerts.Watcher(self.folder, [], dict, lambda: alerts.Writer("Demo")), "MEASURED": mock.Mock(take=lambda wait: {}, last={})}.items():
            patch = mock.patch.object(d_aquila, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.client = TestClient(d_aquila.app, base_url="http://192.0.2.10:8000")  # Without a session.

    def send(self, body, number=1, key=KEY, cluster=ONE, **headers):
        signed = {clusters.ID_HEADER: cluster, clusters.NUMBER_HEADER: str(number), clusters.SIGNATURE_HEADER: clusters.signature(key, "news", number, body)}
        return self.client.post(clusters.PATH, content=body, headers={**signed, **headers})

    def as_admin(self):
        for name, value in {"session_user": lambda token: "root", "has_permission": lambda user, permission: True}.items():
            patch = mock.patch.object(d_aquila, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        return self.client

    def test_a_signed_summary_needs_no_session(self):
        reply = self.send(as_bytes())
        self.assertEqual((reply.status_code, reply.json()), (200, {"ok": True, "name": "Physics"}))
        self.assertEqual(reply.headers[clusters.SIGNATURE_HEADER], clusters.signature(KEY, "answer", 1, reply.content))
        self.assertEqual(self.client.get("/api/clusters").status_code, 401)
        again = self.send(as_bytes())
        self.assertEqual((again.status_code, again.json()), (409, {"reason": "number", "number": 1}))
        self.assertEqual(self.send(b"{", number=2).status_code, 400)

    def test_a_server_without_a_process_left_tells_the_centers_later(self):
        """After one such moment the thread that tells them was gone, and every center called this cluster silent until D-aquila was restarted."""
        rounds = []

        def sleep(seconds):
            rounds.append(seconds)
            if len(rounds) == 3:
                raise SystemExit

        with mock.patch.object(d_aquila, "centers", return_value=[{"id": TWO}]), mock.patch.object(d_aquila, "CLUSTER_SENDER", clusters.Sender()), mock.patch.object(d_aquila, "time", SimpleNamespace(sleep=sleep)), \
                mock.patch.object(threading.Thread, "start", side_effect=[RuntimeError("can't start new thread"), None]) as start, self.assertLogs(d_aquila.log), self.assertRaises(SystemExit):
            d_aquila.tell_centers()
        self.assertEqual(start.call_count, 2)

    def test_what_cannot_be_saved_does_not_count(self):
        """On a full disk the answer was "not saved". But the old code of the cluster had stopped working, and nobody had seen the new one."""
        there = {"id": TWO, "key": KEY, "address": "http://192.0.2.99:8000", "added": 1.0}
        d_aquila.RUNTIME_CONFIG["centers"] = [there]
        before, page = json.dumps(d_aquila.RUNTIME_CONFIG, sort_keys=True), self.as_admin()
        forms = {
            "add": {"name": "Chemistry", "address": "http://192.0.2.10:8000"}, "code": {"id": ONE}, "change": {"id": ONE, "name": "Other"}, "remove": {"id": ONE},
            "connect": {"code": clusters.make_code("http://192.0.2.50:8000", "c" * 16, KEY)}, "page": {"id": TWO, "page": "http://192.0.2.10:8000/"}, "disconnect": {"id": TWO},
        }
        with mock.patch.object(own_files, "save_settings", side_effect=OSError(errno.ENOSPC, "No space left on device")), mock.patch.object(d_aquila, "tell_center", return_value={"ok": True, "final": False, "detail": "", "name": ""}):
            for path, form in forms.items():
                with self.subTest(path):
                    self.assertEqual(page.post(f"/api/clusters/{path}", json=form).status_code, 507)
                    self.assertEqual(json.dumps(d_aquila.RUNTIME_CONFIG, sort_keys=True), before)
        self.assertEqual(self.send(as_bytes()).status_code, 200)

    def test_nobody_learns_which_clusters_there_are(self):
        replies = [self.send(as_bytes(), key="2" * 64), self.send(as_bytes(), cluster=TWO), self.client.post(clusters.PATH, content=b"{}"), self.send(as_bytes(), **{clusters.NUMBER_HEADER: "2"})]
        self.assertEqual({(reply.status_code, reply.content) for reply in replies}, {(403, b'{"reason":"code"}')})
        self.assertIsNone(self.book.last(ONE))

    def test_what_is_too_long_is_not_even_read(self):
        with mock.patch.object(clusters, "signature", wraps=clusters.signature) as signature:
            long = b"x" * (clusters.MOST_BYTES + 1)
            headers = {clusters.ID_HEADER: ONE, clusters.NUMBER_HEADER: "1", clusters.SIGNATURE_HEADER: "0" * 64}
            replies = [self.client.post(clusters.PATH, content=body, headers=headers) for body in (long, iter([long[:40000], long[:40000]]))]
            self.assertEqual([reply.status_code for reply in replies], [413, 413])
            signature.assert_not_called()

    def test_a_page_of_somebody_else_cannot_send_it(self):
        self.assertEqual(self.send(as_bytes(), origin="http://evil.example.org").status_code, 403)
        self.assertEqual(self.send(as_bytes(), origin="http://192.0.2.10:8000").status_code, 200)

    def test_only_an_administrator_sets_it_up(self):
        for path in ("add", "change", "code", "connect", "disconnect", "page", "remove"):
            self.assertEqual(self.client.post(f"/api/clusters/{path}", json={}).status_code, 401, path)
        with mock.patch.object(d_aquila, "session_user", return_value="alice"), mock.patch.object(d_aquila, "user_role", return_value="viewer"):
            self.assertEqual(self.client.get("/api/clusters").status_code, 200)
            for path, body in {"add": {"name": "a", "address": "http://192.0.2.1"}, "change": {"id": ONE}, "code": {"id": ONE}, "connect": {"code": "x"}, "disconnect": {"id": ONE}, "page": {"id": ONE}, "remove": {"id": ONE}}.items():
                self.assertEqual(self.client.post(f"/api/clusters/{path}", json=body).status_code, 403, path)

    def test_the_key_never_leaves_the_server_again(self):
        client = self.as_admin()
        made = client.post("/api/clusters/add", json={"name": " New  lab ", "address": "192.0.2.10:8000/"}).json()
        code = clusters.read_code(made["code"])
        self.assertEqual((code["id"], code["address"]), (made["id"], "http://192.0.2.10:8000"))
        self.send(as_bytes())
        for path in ("clusters", "clusters/settings", "clusters/curves", "clusters/summary", "audit", "alert-channels", "auth/me"):
            text = client.get(f"/api/{path}").text
            self.assertFalse(KEY in text or code["key"] in text or made["code"] in text, path)
        saved = json.loads((self.folder / "config.json").read_text(encoding="utf-8"))["clusters"]
        self.assertEqual([(row["name"], row["key"]) for row in saved], [("Physics", KEY), ("New lab", code["key"])])
        with mock.patch.object(d_aquila, "CONFIG_PATH", self.folder / "config.json"):
            self.assertEqual(d_aquila.load_runtime_config()["clusters"], saved)

    def test_the_screen(self):
        client = self.as_admin()
        self.assertEqual(client.get("/api/clusters").json()["clusters"][0]["state"], "waiting")
        self.send(as_bytes())
        client.post("/api/clusters/change", json={"id": ONE, "name": "Physics 2", "tell": True})
        answer = client.get("/api/clusters").json()
        row = answer["clusters"][0]
        self.assertEqual((row["name"], row["own_name"], row["state"], row["old"], row["tell"], row["page"]), ("Physics 2", "Physics", "trouble", False, True, "http://192.0.2.7:8000"))
        self.assertEqual((answer["counts"], answer["sums"]["gpu"]), ({"all": 1, "silent": 0, "trouble": 1, "watch": 0, "waiting": 0, "fine": 0}, {"all": 16, "used": 12}))
        self.book._taken[ONE] -= 200
        with mock.patch.object(d_aquila.time, "time", return_value=time.time() + 200):
            answer = client.get("/api/clusters").json()
        self.assertEqual((answer["clusters"][0]["state"], answer["clusters"][0]["old"], answer["sums"], answer["clusters"][0]["values"]["watts"]), ("silent", True, {}, 4200))
        del self.book._taken[ONE]
        with mock.patch.object(d_aquila, "STARTED", time.monotonic()), mock.patch.object(d_aquila.time, "time", return_value=time.time() + 200):
            self.assertEqual(client.get("/api/clusters").json()["clusters"][0]["state"], "waiting")  # This server was off itself.
            self.assertIsNone(d_aquila.cluster_rows()[0]["heard"])
        self.assertEqual(client.post("/api/clusters/remove", json={"id": ONE}).json()["clusters"], [])
        self.assertEqual((client.get("/api/clusters").json()["clusters"], self.send(as_bytes(), number=9).status_code), ([], 403))

    def test_the_clock_of_the_center_jumps(self):
        """Silence is measured without it: a cluster that says nothing any more must not look fine because the clock went back."""
        self.send(as_bytes())
        row = d_aquila.connected_clusters()[0]
        at, since = d_aquila.heard_of(row, time.time())["heard"], time.monotonic()

        def quiet(clock, waited):
            now, self.book._taken[ONE] = at + clock, since - waited
            with mock.patch.object(time, "monotonic", return_value=since):  # A busy computer needs a second for this now and then.
                about = d_aquila.heard_of(row, now)
            return about["quiet"] and round(about["quiet"]), round(now - about["heard"])

        self.assertEqual(quiet(30, 30), (30, 30))
        self.assertEqual(quiet(-86400 * 365, 400), (400, 400))
        self.assertEqual(quiet(-86400 * 365, 20), (20, 20))
        self.assertEqual(quiet(3600, 20), (None, 3600))  # Set forward, or this server slept for an hour: the next news will tell.
        self.assertEqual(quiet(3600, 200), (200, 3600))

    def test_a_new_code_ends_the_old_one(self):
        client = self.as_admin()
        self.send(as_bytes())
        made = client.post("/api/clusters/code", json={"id": ONE, "address": "https://hpc.example.com"}).json()
        code = clusters.read_code(made["code"])
        self.assertEqual((code["id"], code["address"], made["settings"]["clusters"][0]["waiting"]), (ONE, "https://hpc.example.com", True))
        self.assertEqual(self.send(as_bytes(), number=2).status_code, 403)
        self.assertEqual(self.send(as_bytes(installation="another"), number=2, key=code["key"]).status_code, 200)
        self.assertFalse(client.get("/api/clusters/settings").json()["clusters"][0]["waiting"])

    def test_no_code_for_an_address_that_no_cluster_trusts(self):
        """The browser of the administrator may know the certificate that this D-aquila made itself. The other cluster does not, and its old code would be lost."""
        client = self.as_admin()
        door = SimpleNamespace(on=True, kind="self", port=8443, plain=8000, current=SimpleNamespace(names=frozenset({"192.0.2.10", "2001:db8::5", "hpc.example.org"})))
        for host in ("192.0.2.10", "[2001:db8::5]", "HPC.example.org"):
            with mock.patch.object(d_aquila.certificates, "TLS", door):
                for path, body in {"add": {"name": "New lab"}, "code": {"id": ONE}}.items():
                    answer = client.post(f"/api/clusters/{path}", json={**body, "address": f"https://{host}:8443/"})
                    self.assertEqual((answer.status_code, answer.json()["detail"].rpartition(": ")[2]), (400, f"http://{host.lower()}:8000"), (path, host))
        self.assertEqual([(row["name"], row["key"]) for row in d_aquila.connected_clusters()], [("Physics", KEY)])
        for address, more in (("http://192.0.2.10:8000", {}), ("https://hpc.example.org", {}), ("https://192.0.2.77:8443", {}), ("https://hpc.example.org:8443", {"kind": "own"}), ("https://hpc.example.org:8443", {"on": False, "kind": "", "current": None})):
            with mock.patch.object(d_aquila.certificates, "TLS", SimpleNamespace(**{**vars(door), **more})):
                self.assertEqual(client.post("/api/clusters/code", json={"id": ONE, "address": address}).status_code, 200, (address, more))

    def test_wrong_entries_are_told(self):
        client = self.as_admin()
        for path, body, status in (
            ("add", {"name": "physics", "address": "http://192.0.2.1"}, 400), ("add", {"name": " ", "address": "http://192.0.2.1"}, 400), ("add", {"name": "a", "address": "not an address"}, 400),
            ("change", {"id": TWO, "name": "a"}, 404), ("change", {"id": ONE, "name": ""}, 400), ("remove", {"id": "../x"}, 404), ("connect", {"code": "hello"}, 400), ("page", {"id": ONE, "page": "x"}, 404),
            ("connect", {"code": clusters.make_code("http://192.0.2.10:8000", ONE, KEY)}, 400),
        ):
            self.assertEqual(client.post(f"/api/clusters/{path}", json=body).status_code, status, (path, body))

    def test_the_alarms_are_offered_when_there_is_something_to_tell(self):
        rows = d_aquila.RUNTIME_CONFIG["clusters"]
        offered = lambda: [kind for kind in d_aquila.alert_problems() if kind.startswith("cluster.")]  # noqa: E731
        self.assertEqual(offered(), ["cluster.silent"])
        rows[0]["tell"] = True
        self.assertEqual(offered(), ["cluster.silent", "cluster.problem"])
        rows.clear()
        self.assertEqual(offered(), [])

    def test_the_own_cluster_is_still_there_after_a_quiet_time(self):
        """Nobody asked for some minutes, so what is remembered is too old to be shown."""
        def measured(ago):
            return {"at": time.monotonic() - ago, "alone": False, "nodes": SUMMARY["nodes"]}
        with mock.patch.object(d_aquila, "MEASURED", mock.Mock(take=lambda wait: measured(0 if wait else 999), last=measured(999))):
            self.assertEqual([row["id"] for row in self.as_admin().get("/api/clusters").json()["clusters"]], ["here", ONE])

    def test_a_cluster_does_not_pass_on_what_it_heard(self):
        items = d_aquila.WATCHER.problems.items
        for kind in ("node.down", "cluster.silent", "cluster.problem"):
            items[f"{kind}:x"] = {"kind": kind, "since": 5.0, "opened": 6.0, "told": [], "title": kind, "detail": "사유: disk check [alice@2026-12-24T10:00:00]", "seen": 7.0}
        items["gpu.hot:y"] = {"kind": "gpu.hot", "since": 5.0, "opened": None, "told": [], "title": "", "detail": "", "seen": 7.0}
        summary = d_aquila.cluster_summary()
        self.assertEqual(([row["key"] for row in summary["problems"]], summary["problems_all"]), (["node.down:x"], 1))
        self.assertEqual(summary["problems"][0]["detail"], "사유: disk check")


class Measuring(unittest.TestCase):
    def measure(self, sample, rows, others, looked=0.0):
        at = time.monotonic() - looked
        patches = {
            "HISTORY": mock.Mock(rows=lambda since: [(1, sample)] if sample else []), "LOOKED": {"at": at, "nodes": rows, "heat": {"gpu01": 71.0, "gpu02": 64.0} if rows else {}},
            "hardware_names": lambda: {}, "answers_of": lambda names: {}, "storage_view": lambda: {"filesystems": [], "servers": []}, "beside_slurm": lambda *_: [dict(row) for row in others], "add_uptime": lambda *_: None,
            "disks_in_short": lambda: {"count": 9, "troubles": [{"state": "failed", "slots": [3]}, {"state": "warn", "slots": [4, 5]}]},
            "parts_view": lambda: [{"parts": {"fan": [{"level": "bad"}, {"level": "ok"}], "power": [{"level": "warn", "quiet": True}, {"level": "warn"}, {"level": "unknown"}], "memory": [{"level": "empty"}]}}],
            "every_disk": lambda: [{"mountpoint": "/home", "usage_percent": 50.0, "total_bytes": 7}],
        }
        with mock.patch.multiple(d_aquila, **patches), mock.patch.object(d_aquila, "run_command", side_effect=AssertionError("Slurm was asked")):
            measured = d_aquila.measured_summary()
        return clusters.checked({"form": 1, **measured}), measured["alone"]

    def test_a_cluster(self):
        node = {"cpu_alloc": 32, "cpu_total": 64, "gpu_alloc": 0, "gpu_total": 0, "mem_total_mb": 1024, "on": True}
        rows = [{**node, "name": "n1", "state": "MIXED"}, {**node, "name": "n2", "state": "IDLE+DRAIN"}, {**node, "name": "gpu01", "state": "DOWN*", "on": None, "gpu_total": 8}]
        sample = {"cpu": 40.0, "server_cpu": 3.0, "server_memory": 9.0, "jobs_running": 4, "jobs_pending": 0, "power": 900.0}
        found, alone = self.measure(sample, rows, [{"name": "oss1", "on": False, "gpu_total": 0}])
        self.assertFalse(alone)
        self.assertEqual(found["nodes"], {"all": 3, "usable": 1, "busy": 1, "idle": 0, "drained": 1, "down": 1})
        self.assertEqual((found["servers"], found["cpu"], found["gpu"]), ({"all": 4, "up": 2, "unknown": 1}, {"percent": 40.0, "all": 192, "used": 96}, {"all": 8, "used": 0}))
        self.assertEqual((found["memory"], found["hottest"], found["jobs"], found["disks"]), ({"total_bytes": 3 * 2**30}, {"server": "gpu01", "celsius": 71.0}, {"running": 4, "waiting": 0}, {"all": 9, "failed": 1, "warn": 2}))
        self.assertEqual(found["parts"], {"all": 5, "failed": 1, "warn": 1})
        self.assertEqual(found["storage"], [{"name": "/home", "percent": 50.0, "total_bytes": 7, "limit": d_aquila.alert_limits().storage}])

    def test_one_server_alone_speaks_for_itself(self):
        own = {"name": socket.gethostname(), "on": True, "cpu_total": 16, "gpu_total": 2, "mem_total_mb": 1024}
        found, alone = self.measure({"server_cpu": 3.0, "server_memory": 9.0}, [], [own])
        self.assertTrue(alone)
        self.assertEqual((found["cpu"], found["memory"], found["gpu"], found["servers"]), ({"percent": 3.0, "all": 16}, {"percent": 9.0, "total_bytes": 2**30}, {"all": 2}, {"all": 1, "up": 1, "unknown": 0}))
        self.assertFalse({"nodes", "jobs", "watts", "hottest"} & set(found))

    def test_an_old_look_at_slurm_counts_for_nothing(self):
        self.assertNotIn("nodes", self.measure({}, [{"name": "n1", "state": "IDLE"}], [{"name": "a", "on": True}], looked=999)[0])


class TwoOfThem(unittest.TestCase):
    """Two real programs with folders of their own: a center, and a site that sends its news there."""

    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        cls.folder = Path(folder.name)
        cls.running, cls.ports = {}, {}
        for name in ("center", "site"):
            with socket.socket() as free:
                free.bind(("127.0.0.1", 0))
                cls.ports[name] = free.getsockname()[1]
            shutil.copytree(ROOT / "backend", cls.folder / name / "backend", ignore=shutil.ignore_patterns("__pycache__"))
            for page in d_aquila.PAGE_FILES:
                shutil.copy(ROOT / page, cls.folder / name)
            cls.start(name)
        cls.addClassCleanup(lambda: [cls.stop(name) for name in list(cls.running)])
        for name in cls.ports:
            cls.wait(name)

    @classmethod
    def start(cls, name):
        environment = {key: value for key, value in os.environ.items() if not key.startswith("D_AQUILA_")}
        environment.update(D_AQUILA_MODE="monitor", D_AQUILA_AUTH_MODE="disabled", D_AQUILA_PROMETHEUS_URL="http://127.0.0.1:1", D_AQUILA_SITE_NAME=f"The {name}", USER="root")
        cls.running[name] = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "backend.d_aquila:app", "--host", "127.0.0.1", "--port", str(cls.ports[name]), "--log-level", "warning"], cwd=cls.folder / name, env=environment)

    @classmethod
    def wait(cls, name):
        for _ in range(300):
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{cls.ports[name]}/api/health", timeout=5).close()
                return
            except OSError:
                time.sleep(0.1)
        raise AssertionError(f"{name} did not start")

    @classmethod
    def stop(cls, name):
        process = cls.running.pop(name)
        process.terminate()
        process.wait(20)

    def ask(self, name, path, body=None):
        request = urllib.request.Request(f"http://127.0.0.1:{self.ports[name]}/api/{path}", data=None if body is None else json.dumps(body).encode(), headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=60) as reply:
                return reply.status, json.loads(reply.read())
        except urllib.error.HTTPError as exc:
            with exc:
                return exc.code, json.loads(exc.read())

    def test_the_whole_way(self):
        address = f"http://127.0.0.1:{self.ports['center']}"
        self.assertFalse(self.ask("center", "auth/me")[1]["clusters"])
        made = self.ask("center", "clusters/add", {"name": "Physics", "address": address})[1]
        self.assertTrue(made["settings"]["clusters"][0]["waiting"])
        self.assertTrue(self.ask("center", "auth/me")[1]["clusters"])

        status, half = self.ask("site", "clusters/connect", {"code": made["code"][:-9]})
        self.assertEqual((status, "온전하지" in half["detail"]), (400, True))
        status, done = self.ask("site", "clusters/connect", {"code": made["code"], "page": f"http://127.0.0.1:{self.ports['site']}/"})
        self.assertEqual((status, done["ok"], done["name"], done["detail"]), (200, True, "Physics", ""))
        site = done["settings"]["centers"][0]
        row = next(row for row in self.ask("center", "clusters")[1]["clusters"] if row["id"] == made["id"])
        self.assertEqual((row["own_name"], row["old"], row["page"]), ("The site", False, f"http://127.0.0.1:{self.ports['site']}"))
        self.assertGreaterEqual(row["values"]["servers"]["up"], 1)
        self.assertIn(made["id"], self.ask("center", "clusters/curves")[1]["clusters"])

        # The center gets a backup in which it had already heard a much higher number. The site goes on from there by itself.
        self.stop("center")
        book = clusters.Book(self.folder / "center" / "generated" / "clusters.sqlite3")
        kept = {**book.last(made["id"]), "number": clusters.MOST_NUMBER - 1000}
        book._open().execute("UPDATE last SET data = ? WHERE id = ?", (json.dumps(kept), made["id"]))
        book._open().commit()
        book.close()
        status, away = self.ask("site", "clusters/page", {"id": site["id"], "page": ""})
        self.assertEqual((status, away["ok"], "연결을 거부합니다" in away["detail"]), (200, False, True))
        self.start("center")
        self.wait("center")
        for _ in range(2):
            self.assertTrue(self.ask("site", "clusters/page", {"id": site["id"], "page": ""})[1]["ok"])

        # The settings were copied to a second installation.
        shutil.copytree(self.folder / "site", self.folder / "copy")
        config = self.folder / "copy" / "generated" / "d-aquila-config.json"
        config.write_text(json.dumps({**json.loads(config.read_text(encoding="utf-8")), "installation": "another"}), encoding="utf-8")
        with socket.socket() as free:
            free.bind(("127.0.0.1", 0))
            self.ports["copy"] = free.getsockname()[1]
        self.start("copy")
        self.wait("copy")
        copy = self.ask("copy", "clusters/page", {"id": site["id"], "page": ""})[1]
        self.assertEqual((copy["ok"], "이미 이 코드를 쓰고" in copy["detail"]), (False, True))
        self.stop("copy")

        # A new code, and then none at all.
        fresh = self.ask("center", "clusters/code", {"id": made["id"]})[1]["code"]
        old = self.ask("site", "clusters/page", {"id": site["id"], "page": ""})[1]
        self.assertEqual((old["ok"], "새 코드를 받아" in old["detail"]), (False, True))
        status, done = self.ask("site", "clusters/connect", {"code": fresh})
        self.assertEqual((status, done["ok"], len(done["settings"]["centers"])), (200, True, 1))
        self.ask("center", "clusters/remove", {"id": made["id"]})
        self.assertEqual(self.ask("site", "clusters/connect", {"code": fresh})[0], 400)
        self.assertEqual(self.ask("site", "clusters/disconnect", {"id": site["id"]})[1]["centers"], [])

    def test_somebody_else_at_the_address(self):
        """Another program, an older D-aquila, one that sends visitors on, and one that says yes without knowing the key."""
        import http.server

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802
                self.rfile.read(int(self.headers["content-length"]))
                status, body = self.server.says
                self.send_response(status)
                self.send_header("Location", "https://hpc.example.com/")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_):
                pass

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        center = {"id": ONE, "key": KEY, "address": f"http://127.0.0.1:{server.server_port}"}
        for says, word in (((401, b'{"detail": "x"}'), "예전 버전"), ((308, b""), "다른 주소로"), ((200, b"<html>"), "D-aquila처럼"), ((200, b'{"ok": true}'), "이 코드를 만든"), ((502, b"<html>"), "502"), ((403, b"no"), "403")):
            server.says = says
            result = clusters.Sender().send(center, SUMMARY)
            self.assertEqual((result["ok"], result["final"], word in result["detail"]), (False, False, True), result)
        with socket.create_server(("127.0.0.1", 0)) as deaf, mock.patch.object(clusters, "TIMEOUT", 0.3):
            self.assertIn("답하지 않습니다", clusters.Sender().send({**center, "address": f"http://127.0.0.1:{deaf.getsockname()[1]}"}, SUMMARY)["detail"])

    def test_an_answer_that_never_ends(self):
        def drip(server):
            with server.accept()[0] as visitor:
                try:
                    visitor.sendall(b"HTTP/1.1 200 OK\r\n\r\n")
                    for _ in range(100):
                        visitor.sendall(b" ")
                        time.sleep(0.05)
                except OSError:
                    pass
        with socket.create_server(("127.0.0.1", 0)) as server, mock.patch.object(clusters, "TIMEOUT", 0.3):
            threading.Thread(target=drip, args=(server,), daemon=True).start()
            before = time.monotonic()
            result = clusters.Sender().send({"id": ONE, "key": KEY, "address": f"http://127.0.0.1:{server.getsockname()[1]}"}, SUMMARY)
            self.assertIn("답하지 않습니다", result["detail"])
            self.assertLess(time.monotonic() - before, 3)

    def test_a_body_without_a_length_is_cut_off(self):
        """A chunked body does not say how long it is."""
        connection = http.client.HTTPConnection("127.0.0.1", self.ports["center"], timeout=20)
        self.addCleanup(connection.close)
        connection.putrequest("POST", clusters.PATH)
        for name, value in {clusters.ID_HEADER: ONE, clusters.NUMBER_HEADER: "1", clusters.SIGNATURE_HEADER: "0" * 64, "Transfer-Encoding": "chunked"}.items():
            connection.putheader(name, value)
        connection.endheaders()
        try:
            for _ in range(20):
                connection.send(b"4000\r\n" + b"x" * 0x4000 + b"\r\n")
        except OSError:
            pass  # It is already refused.
        reply = connection.getresponse()
        self.assertEqual((reply.status, reply.headers["connection"]), (413, "close"))  # Or the rest would still be taken in.


class ReportOfThisCluster(unittest.TestCase):
    def test_what_other_clusters_told_is_not_in_it(self):
        rows = [{"kind": kind, "ended": None} for kind in ("node.down", "cluster.silent", "cluster.problem")]
        with mock.patch.object(d_aquila.WATCHER.problems, "history", return_value=rows):
            self.assertEqual([row["kind"] for row in d_aquila.own_troubles()], ["node.down"])


if __name__ == "__main__":
    unittest.main()
