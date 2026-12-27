"""Checks of the page about one server: its past, what was exchanged in it, and the note of the people. All names and numbers are made up."""

from __future__ import annotations

import json
import sys
import tempfile
import time
import unittest
from datetime import timedelta, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402

from backend import alerts, d_aquila, exchanged, incident, ledger, one_server, parts, report  # noqa: E402
from tests.test_upkeep import server as in_the_list  # noqa: E402


SEOUL = timezone(timedelta(hours=9))
NOW = 1_800_000_000


class Exchanged(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "ledger.sqlite3"
        self.book = ledger.Ledger(self.path, SEOUL)
        self.addCleanup(self.book.close)
        self.parts, self.now = exchanged.Parts(self.book), NOW

    def look(self, *servers, times=1):
        """One answer of the boards for each time, an hour apart."""
        for _ in range(times):
            self.now += 3600
            self.parts.look([{"reach": "ok", "old": False, "looked": self.now - 60, "firmware": [], **server} for server in servers], self.now)

    def server(self, *several, name="gpu07", **more):
        parts = {}
        for kind, slot, serial in several:
            parts.setdefault(kind, []).append({"name": slot, "serial": serial, "model": f"M-{serial[:2]}"})
        return {"name": name, "parts": parts, **more}

    def found(self):
        return [(row["server"], row["kind"], row["name"], row["before"], row["serial"]) for row in exchanged.between(self.book, 0, 9e12)]

    A = ("memory", "A1", "MEM-000001"), ("memory", "A2", "MEM-000002"), ("power", "PSU 1", "PSU-000001"), ("power", "PSU 2", "PSU-000002")

    def test_a_power_supply_and_a_module_are_exchanged(self):
        self.look(self.server(*self.A), times=3)
        self.assertEqual(self.found(), [], "the first look only fills the table")
        new = self.server(("memory", "A1", "MEM-000009"), *self.A[1:3], ("power", "PSU 2", "PSU-000009"))
        self.look(new)
        self.assertEqual(self.found(), [], "one answer is not enough")
        self.look(new, times=3)
        self.assertEqual(self.found(), [("gpu07", "memory", "A1", "MEM-000001", "MEM-000009"), ("gpu07", "power", "PSU 2", "PSU-000002", "PSU-000009")])
        self.assertEqual(exchanged.between(self.book, 0, 9e12)[0] | {"time": 0}, {"time": 0, "server": "gpu07", "kind": "memory", "name": "A1", "model": "M-ME", "serial": "MEM-000009", "before": "MEM-000001", "before_model": "M-ME"})

    def test_the_same_answer_counts_once(self):
        """D-aquila looks more often than the boards are asked."""
        self.look(self.server(*self.A))
        for more in range(0, 7200, 60):
            self.parts.look([{"reach": "ok", "old": False, "looked": self.now + 1, "firmware": [], **self.server(("memory", "A1", "MEM-000009"))}], self.now + more)
        self.assertEqual(self.found(), [])

    def test_a_new_number_has_to_stay_for_an_hour(self):
        """The boards are asked every five minutes, but parts.py keeps the list of the modules for half an hour."""
        self.look(self.server(*self.A), times=2)
        new = {"reach": "ok", "old": False, "firmware": [], **self.server(("memory", "A1", "MEM-000009"), *self.A[1:])}
        seen = []
        for more in range(300, 4200, 300):
            self.parts.look([{**new, "looked": self.now + more - 5}], self.now + more)
            seen.append(len(self.found()))
        self.assertEqual(seen, [0] * 12 + [1])

    def test_two_modules_changed_their_places(self):
        """Somebody looked for the broken one. Nothing was exchanged."""
        self.look(self.server(*self.A), times=2)
        self.look(self.server(("memory", "A1", "MEM-000002"), ("memory", "A2", "MEM-000001"), *self.A[2:]), times=3)
        self.assertEqual(self.found(), [])
        self.look(self.server(("memory", "A1", "MEM-000009"), ("memory", "A2", "MEM-000001"), *self.A[2:]), times=2)
        self.assertEqual(self.found(), [("gpu07", "memory", "A1", "MEM-000002", "MEM-000009")])

    def test_a_board_that_answers_by_halves(self):
        self.look(self.server(*self.A), times=2)
        self.look(self.server(self.A[0]), self.server(name="gpu08"), times=2)
        self.look(self.server(("memory", "A1", ""), ("memory", "A2", "N/A"), ("memory", "Unknown", "MEM-0")), times=2)
        self.look(self.server(name="gpu07", reach="silent"), times=40)
        self.look(self.server(("memory", "A1", "MEM-000009"), old=True), times=3)
        self.look(self.server(*self.A), times=2)
        self.assertEqual(self.found(), [])

    def test_a_wrong_number_that_was_heard_once(self):
        self.look(self.server(*self.A), times=2)
        for serial in ("MEM-00000X", "MEM-000001", "MEM-00000X", "MEM-000001"):
            self.look(self.server(("memory", "A1", serial), *self.A[1:]))
        self.assertEqual(self.found(), [])

    def test_a_number_in_two_lengths_is_one_number(self):
        self.look(self.server(("card", "GPU 1", "1650000001ABCDEF")), times=2)
        self.look(self.server(("card", "GPU 1", "1650000001")), times=2)
        self.look(self.server(("card", "GPU 1", "1650000001ABCDEF")), times=2)
        self.assertEqual(self.found(), [])

    def test_a_slot_that_was_empty_for_some_days(self):
        """The old part was sent in, and the new one came later."""
        self.look(self.server(*self.A), times=2)
        self.look(self.server(*self.A[:3]), times=100)
        self.look(self.server(*self.A[:3], ("power", "PSU 2", "PSU-000009")), times=2)
        self.assertEqual(self.found(), [("gpu07", "power", "PSU 2", "PSU-000002", "PSU-000009")])

    def test_the_new_one_in_the_place_of_one_that_moved(self):
        self.look(self.server(*self.A[:2]), times=2)
        self.look(self.server(("memory", "A1", "MEM-000009"), ("memory", "A2", "MEM-000001")), times=2)
        self.assertEqual(self.found(), [("gpu07", "memory", "A1", "MEM-000002", "MEM-000009")], "what was in A1 is still there, and what was in A2 is gone")

    def test_one_more_is_no_exchange(self):
        self.look(self.server(*self.A[:2]), times=2)
        self.look(self.server(*self.A[:2], ("memory", "A3", "MEM-000009")), times=2)
        self.look(self.server(self.A[0], ("memory", "A3", "MEM-000009")), times=60)
        self.assertEqual(self.found(), [], "a slot that says nothing is not the one that was filled")

    def test_a_part_that_comes_back_from_the_maker(self):
        self.look(self.server(*self.A), times=2)
        self.look(self.server(("memory", "A1", "MEM-000009"), *self.A[1:]), times=3)
        self.look(self.server(*self.A), times=3)
        self.assertEqual(self.found(), [("gpu07", "memory", "A1", "MEM-000001", "MEM-000009"), ("gpu07", "memory", "A1", "MEM-000009", "MEM-000001")])

    def cards(self, *serials):
        """As a board tells of cards that it only calls "Processor": their names are the model and a number that counts them."""
        rows = [parts.card_of({"Name": "Processor", "Model": "NVIDIA H100", "SerialNumber": serial, "ProcessorType": "GPU"}) for serial in serials]
        return {"name": "gpu07", "parts": parts.gathered([{"card": rows}])}

    FOUR = "1650000001", "1650000002", "1650000003", "1650000004"

    def test_cards_without_a_slot_move_up_when_one_is_missing(self):
        one, two, three, four = self.FOUR
        self.look(self.cards(*self.FOUR), times=2)
        self.look(self.cards(one, three, four))
        self.look(self.cards(*self.FOUR), times=4)
        self.assertEqual(self.found(), [], "missing in one answer")
        self.look(self.cards(one, three, four), times=30)
        self.look(self.cards(*self.FOUR), times=30)
        self.assertEqual(self.found(), [], "it fell off the bus, and a restart brought it back")
        self.look(self.cards(three, one, four, two), times=30)
        self.assertEqual(self.found(), [], "another order")

    def test_a_card_that_was_sent_in_and_the_new_one_that_came_later(self):
        one, two, three, four = self.FOUR
        self.look(self.cards(*self.FOUR), times=2)
        self.look(self.cards(one, three, four), times=100)
        self.look(self.cards(one, "1650000009", three, four), times=30)
        self.assertEqual([row[3:] for row in self.found()], [(two, "1650000009")])
        self.look(self.cards(one, "1650000009", "1650000008", "1650000007"), times=30)
        self.assertEqual({row[3:] for row in self.found()[1:]}, {(three, "1650000008"), (four, "1650000007")}, "two at once")

    def test_a_list_of_the_board_that_is_a_day_late(self):
        """The cards stand in two lists of the board, and one of them is asked once a day. So long the old one is still there."""
        one, two, three, four = self.FOUR
        self.look(self.cards(*self.FOUR), times=2)
        self.look(self.cards(one, "1650000009", three, four, two), times=20)
        self.assertEqual(self.found(), [])
        self.look(self.cards(one, "1650000009", three, four), times=2)
        self.assertEqual([row[3:] for row in self.found()], [(two, "1650000009")])

    def test_one_part_in_two_lengths_in_one_answer(self):
        both = self.server(("card", "GPU 1", "1650000001"), ("card", "GPU 1 (2)", "1650000001ABCDEF"))
        self.look(both, times=60)
        self.look(self.server(("card", "GPU 1", "1650000009")), times=2)
        self.assertEqual([row[3:] for row in self.found()], [("1650000001ABCDEF", "1650000009")])

    def test_one_card_with_several_ports_is_one_part(self):
        ports = lambda serial: self.server(("card", "NIC 1", serial), ("network", "NIC 1 Port 1", serial), ("network", "NIC 1 Port 2", serial))
        self.look(ports("NET-000001"), times=2)
        self.look(ports("NET-000002"), times=2)
        self.assertEqual(len(self.found()), 1)

    def test_after_a_restart_it_goes_on(self):
        self.look(self.server(*self.A), times=2)
        self.look(self.server(("memory", "A1", "MEM-000009"), *self.A[1:]))
        self.parts = exchanged.Parts(self.book)
        self.look(self.server(("memory", "A1", "MEM-000009"), *self.A[1:]))
        self.assertEqual(len(self.found()), 1)


ROLES = {"admin": {"ops.view", "alerts.care"}, "viewer": {"ops.view"}, "user": set()}
DAY = 86400


class Page(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.now = time.time()
        self.book = ledger.Ledger(Path(folder.name) / "ledger.sqlite3", SEOUL)
        self.addCleanup(self.book.close)
        self.config, self.audit = {**d_aquila.RUNTIME_CONFIG, "server_notes": {}, "facility_layout": {}}, []
        self.servers = [self.one("gpu07", known_as=["gpu07", "gpu07.cluster", "10.0.0.7"]), self.one("gpu08")]
        for name, value in {
            "RUNTIME_CONFIG": self.config, "CONFIG_PATH": Path(folder.name) / "config.json", "session_user": lambda name: name, "has_permission": lambda user, wanted: wanted in ROLES.get(user, set()), "LEDGER": self.book,
            "audit": lambda action, user=None, detail=None, status="ok": self.audit.append((action, user, detail)), "upkeep_servers": lambda: [dict(server) for server in self.servers], "disks_view": lambda: [{"id": "box-a", "host": "gpu07.cluster"}, {"id": "box-b", "host": "gpu08"}],
            "add_places": lambda servers: None, "WHOLE_SERVERS": d_aquila.InTime(lambda: d_aquila.whole_servers(), {}),
        }.items():
            patch = mock.patch.object(d_aquila, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    @staticmethod
    def one(name, **values):
        return in_the_list(name, **{
            "known_as": [name], "cpu_total": 0, "mem_total_mb": 0, "measured_size": {"cores": 0, "memory_mb": 0}, "gpu_total": 0, "gpu_model": "", "gpus": [], "disks": None, "disks_hidden": [], "watts": None, "watts_from": "", "partitions": "", "boot_time": "",
            "on": True, "uptime_seconds": None, "inside": None, **values,
        })

    def ask(self, path, role="admin", status=200, **values):
        answer = TestClient(d_aquila.app, cookies={d_aquila.SESSION_COOKIE: role} if role else {}).request("POST" if values else "GET", path, **({"json": values} if values else {}))
        self.assertEqual(answer.status_code, status, answer.text)
        return answer.json()

    def past(self, more=""):
        return self.ask(f"/api/servers/gpu07/past{more}")

    def trouble(self, server, ago, ended=3600, kind="node.down", place="", **more):
        row = {"kind": kind, "place": place or server, "since": self.now - ago, "ended": None if ended is None else self.now - ago + ended, "server": server, "title": f"{server} 응답 없음", "detail": "왜", **more}
        self.book.keep_troubles([row], self.now)
        return row


class Facts(Page):
    def test_what_nobody_measured_is_missing_and_not_zero(self):
        found = self.ask("/api/servers/gpu07")
        self.assertEqual({key: found[key] for key in ("name", "cores", "memory_mb", "watts", "inside", "warranty", "note", "may", "place")}, {
            "name": "gpu07", "cores": None, "memory_mb": None, "watts": None, "inside": None, "warranty": None, "note": None, "may": True, "place": "",
        })
        self.servers[0].update(measured_size={"cores": 64, "memory_mb": 512000}, serial="SN7")
        found = self.ask("/api/servers/gpu07")
        self.assertEqual((found["cores"], found["memory_mb"], found["serial"]), (64, 512000, "SN7"))

    def test_who_may_see_it(self):
        for path in ("/api/servers/gpu07", "/api/servers/gpu07/past"):
            self.ask(path, role="user", status=403)
            self.ask(path, role="viewer")
        self.assertFalse(self.ask("/api/servers/gpu07", role="viewer")["may"])
        self.ask("/api/servers/note", role="viewer", status=403, name="gpu07", text="x")
        self.ask("/api/servers/note", role="user", status=403, name="gpu07", text="x")

    def test_a_server_that_nobody_knows(self):
        for path in ("/api/servers/gpu99", "/api/servers/gpu99/past", "/api/history/nodes?server=gpu99"):
            self.ask(path, status=404)
        self.ask("/api/servers/note", status=404, name="gpu99", text="x")
        self.servers = []
        self.ask("/api/servers/gpu07", status=503)


class Past(Page):
    def test_everything_in_one_list_and_the_newest_first(self):
        down = self.trouble("gpu07.cluster", 9 * DAY)
        self.trouble("gpu08", 8 * DAY)
        self.trouble("", 7 * DAY, place="leaf01")
        self.book.write(lambda db: db.executemany("INSERT INTO changes VALUES (?, ?, ?, ?, ?)", [
            (self.now - 5 * DAY, "gpu07", "kernel", "5.1", "5.2"), (self.now - 5 * DAY, "gpu07", "bios", "2.1", "2.2"), (self.now - 5 * DAY, "gpu08", "kernel", "5.1", "5.2"),
        ]))
        self.book.write(lambda db: db.executemany("INSERT INTO swaps VALUES (?, ?, 'power', 'PSU 2', 'M', ?, 'OLD', 'M')", [(self.now - 4 * DAY, "gpu07", "NEW7"), (self.now - 4 * DAY, "gpu08", "NEW8")]))
        self.book.write(lambda db: db.executemany("INSERT INTO disks VALUES (?, ?, 'data', 3, ?, 'MZ', ?, 'S0', '')", [
            (self.now - 3 * DAY, "box-a", "replaced", "S1"), (self.now - 3 * DAY, "box-a", "failed", "S0"), (self.now - 3 * DAY, "box-b", "replaced", "S2"),
        ]))
        self.book.write(lambda db: db.execute("INSERT INTO starts VALUES ('gpu07', ?)", (self.now - 2 * DAY,)))
        found = self.past()
        self.assertEqual([row["what"] for row in found["events"]], ["started", "disk", "part", "changed", "trouble"])
        self.assertEqual([found["events"][1]["serial"], found["events"][2]["serial"], [one["what"] for one in found["events"][3]["changes"]]], ["S1", "NEW7", ["kernel", "bios"]])
        self.assertEqual((found["events"][4]["report"], found["events"][4]["urgent"], found["more"]), (incident.id_of(down), True, 0))
        found = self.past("?most=2")
        self.assertEqual(([row["what"] for row in found["events"]], found["more"]), (["started", "disk"], 3))

    def test_planned_work_and_what_people_wrote(self):
        """A server that was off on purpose has no trouble in its past, but the work that explains it."""
        self.trouble("gpu07", 9 * DAY)
        broken = self.trouble("gpu07", 5 * DAY)
        work = lambda key, ago, until, servers, **more: (key, self.now - ago, self.now + until, json.dumps({"name": "", "why": "", "by": "kim", "servers": servers, **more}))
        self.book.write(lambda db: db.executemany("INSERT INTO works VALUES (?, ?, ?, ?)", [
            work("a", 9 * DAY + 600, 7200 - 9 * DAY, ["gpu07"], name="Firmware"), work("b", 3 * DAY, 3600 - 3 * DAY, [], name="All of them"), work("c", 2 * DAY, 3600 - 2 * DAY, ["gpu08"], name="Another one"), work("d", 3600, 3600, ["gpu07.cluster"], why="waits for a part"),
        ]))
        self.book.write(lambda db: db.execute("INSERT INTO incidents VALUES ('x', 1, ?)", (json.dumps({"texts": {"cause": {"text": "a fan"}, "done": {"text": "a new fan"}}, "rows": [broken], "last": {"time": 1}}),)))
        events = self.past()["events"]
        self.assertEqual([(row["what"], row.get("name"), row.get("why"), row["ended"] is None) for row in events], [("work", "", "waits for a part", True), ("work", "All of them", "", False), ("trouble", None, None, False), ("work", "Firmware", "", False)])
        self.assertEqual([events[2][key] for key in ("cause", "done", "planned")], ["a fan", "a new fan", False])

    def test_the_last_start_by_its_own_clock(self):
        self.servers[0].update(uptime_seconds=3 * DAY, inside={"start": {"at": self.now - 3 * DAY + 20, "clean": "yes", "why": ""}})
        row, = self.past()["events"]
        self.assertEqual((row["what"], round((self.now - row["time"]) / DAY), row["clean"]), ("started", 3, "yes"))
        self.book.write(lambda db: db.executemany("INSERT INTO starts VALUES ('gpu07', ?)", [(self.now - 3 * DAY + 30,), (self.now - 30 * DAY,)]))
        self.assertEqual([row["clean"] for row in self.past()["events"]], ["yes", None])
        # It came back without a clean stop, and that was told as a problem.
        self.trouble("gpu07", 3 * DAY - 60, kind="server.restarted")
        self.assertEqual([row["what"] for row in self.past()["events"]], ["trouble", "started"])
        self.servers[0].update(on=False)
        self.assertEqual(len(self.past()["events"]), 2)

    def test_a_server_with_the_same_beginning_is_another_one(self):
        self.servers += [self.one("gpu07.other")]
        self.trouble("gpu07.other", DAY)
        self.assertEqual(self.past()["events"], [])

    def test_a_trouble_that_several_servers_had_together(self):
        """The alarm is one for all of them and names no single server."""
        book = alerts.ProblemBook(Path(tempfile.mkdtemp()) / "alerts.json")
        several = lambda *names: alerts.Findings([alerts.Problem("service.failed", "*slurmd.service", "서버 3대에서 slurmd 서비스 멈춤", "왜", servers=names)], set(), set())
        for ago in range(3600, 1800, -30):
            book.update(several("gpu01", "gpu07", *(["gpu08"] if ago > 2700 else [])), self.now - ago)
        self.book.keep_troubles(book.history(), self.now - 1800)
        row, = self.past()["events"]
        self.assertEqual((row["title"], row["ended"], bool(row["report"])), ("서버 3대에서 slurmd 서비스 멈춤", None, True))
        for ago in range(1770, 0, -30):
            book.update(alerts.Findings([], {"service.failed:*slurmd.service"}, set()), self.now - ago)
        self.book.keep_troubles(book.history(), self.now)
        row, = self.past()["events"]
        self.assertEqual(round((self.now - row["ended"]) / 60), 30)
        self.servers[0]["name"], self.servers[0]["known_as"] = "gpu09", ["gpu09"]
        d_aquila.WHOLE_SERVERS.forget()
        self.assertEqual(self.ask("/api/servers/gpu09/past")["events"], [])

    def test_only_what_belongs_to_this_server_is_read(self):
        """The ledger of 500 servers has tens of thousands of lines, and every open page asks again every minute."""
        self.trouble("gpu07.cluster", 9 * DAY)
        self.book.write(lambda db: [db.executemany(f"INSERT INTO {table} VALUES ({', '.join('?' * (len(more) + 2))})", [(*((f"gpu{number:03}", self.now - number) if table in {"slurm", "starts"} else (self.now - number, f"gpu{number:03}")), *more) for number in range(100, 400)]) for table, more in {
            "slurm": (self.now, "DOWN", ""), "starts": (), "changes": ("kernel", "1", "2"), "swaps": ("power", "PSU 1", "M", "S1", "S0", "M")}.items()])
        for number in range(100, 130):
            self.trouble(f"gpu{number}", 8 * DAY)
        read, seen = self.book.read, []

        def counted(question, values=()):
            rows = read(question, values)
            seen.append((question, len(rows)))
            return rows

        with mock.patch.object(self.book, "read", counted):
            found = one_server.events(self.book, lambda name: name.startswith("gpu07"), ["box-a"], self.now)
        self.assertEqual([row["what"] for row in found], ["trouble"])
        self.assertEqual([number for question, number in seen if "UNION" not in question and number > 1], [])
        self.assertEqual(sum("FROM troubles NATURAL" in question for question, _ in seen), 1)

    def test_a_ledger_that_cannot_be_read(self):
        self.book.trouble = "disk I/O error"
        with mock.patch.object(self.book, "read", return_value=[]):
            self.assertTrue(self.past()["unread"])


class Notes(Page):
    def write(self, text, name="gpu07", role="admin", status=200, **more):
        return self.ask("/api/servers/note", role=role, status=status, name=name, text=text, **more)

    def test_a_note_and_its_first_line_in_the_alarms(self):
        note = self.write("  담당: 김OO\r\n내선 1234  ")["note"]
        self.assertEqual((note["text"], note["by"]), ("담당: 김OO\n내선 1234", "admin"))
        self.assertEqual(self.ask("/api/servers/gpu07")["note"], note)
        self.assertEqual([d_aquila.note_in_alarms(name) for name in ("gpu07", "GPU07.cluster", "gpu08", "")], ["담당: 김OO", "담당: 김OO", "", ""])
        self.assertEqual(self.audit[0][0], "servers.note")
        self.assertIsNone(self.write(" ")["note"])
        self.assertEqual((self.config["server_notes"], d_aquila.note_in_alarms("gpu07")), ({}, ""))

    def test_the_note_of_another_server_with_the_same_beginning(self):
        """Whoever is called at night has to be the right one."""
        self.config["server_notes"] = {"n1.a": {"text": "Call Kim", "by": "", "time": 1}}
        self.book.write(lambda db: [self.book._number_of(db, name, "slurm", self.now) for name in ("n1.a", "n1.b", "n2")])
        self.assertEqual([d_aquila.note_in_alarms(name) for name in ("n1.a", "n1.b", "n1", "n2")], ["Call Kim", "", "", ""])

    def test_two_people_write_at_once(self):
        self.write("one", before={"text": ""})
        answer = self.write("two", before={"text": ""}, status=409)
        self.assertEqual(self.config["server_notes"]["gpu07"]["text"], "one")
        self.assertIn("one", str(answer))
        self.write("two", before={"text": "one"})
        self.assertEqual(self.config["server_notes"]["gpu07"]["text"], "two")

    def test_the_note_goes_with_a_new_name(self):
        self.write("note of 7")
        d_aquila.rename_servers({"gpu07": "node07"})
        self.assertEqual([*self.config["server_notes"]], ["node07"])

    def test_nonsense_in_the_file(self):
        for wrong in ([], "x", {"gpu07": None}, {"gpu07": {"text": 3}}, {"gpu07": {"text": " \n "}}):
            self.config["server_notes"] = wrong
            self.assertIsNone(self.ask("/api/servers/gpu07")["note"])
            self.assertEqual(one_server.first_line(one_server.note_in(wrong, "gpu07")), "")

    def test_the_message(self):
        writer = alerts.Writer("Demo", SEOUL, lambda server: {"gpu07": "Call Kim", "gpu08": "Call Lee"}.get(server, ""))
        row = {"title": "gpu07 응답 없음", "detail": "왜", "since": NOW, "server": "gpu07"}
        self.assertIn("  메모: Call Kim\n", writer.started([row], 0)[1])
        self.assertIn("  메모: Call Kim\n", writer.still([row], NOW)[1])
        together = {**row, "server": "", "servers": ["gpu07", "gpu08", "gpu09"]}
        self.assertIn("  메모 (gpu07): Call Kim\n  메모 (gpu08): Call Lee\n", writer.started([together], 0)[1])
        self.assertNotIn("메모", writer.started([{**row, "server": "gpu09"}], 0)[1])
        writer.language = "en"
        self.assertIn("  Note: Call Kim\n", writer.started([row], 0)[1])


class Starts(unittest.TestCase):
    """One look a minute. The two clocks go apart when somebody puts the clock of D-aquila right."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path, self.wall, self.steady = Path(folder.name) / "ledger.sqlite3", NOW, 0
        self.up = {"gpu07": 5000, "gpu08": 90000}  # For how long they run, by their own clocks.
        self.open()
        self.addCleanup(lambda: self.book.close())

    def open(self):
        self.book = ledger.Ledger(self.path, SEOUL)
        self.book.steady = lambda: self.steady

    def again(self, minutes=0):
        """D-aquila is started again."""
        self.book.close()
        self.go(minutes, look=False)
        self.open()

    def go(self, minutes, look=True):
        for _ in range(minutes):
            self.wall, self.steady = self.wall + 60, self.steady + 60
            self.up = {name: up + 60 for name, up in self.up.items()}
            if look:
                self.book.add([{"name": name, "kind": "watched", "on": True, "uptime": up} for name, up in self.up.items()], self.wall)

    def found(self):
        return [(name, round((when - NOW) / 60)) for name, when in self.book.starts(0, 9e12)]

    BEGAN = [("gpu08", -1500), ("gpu07", -83)]

    def test_every_start_once(self):
        self.go(5)
        self.assertEqual(self.found(), [], "a first word that nobody confirmed yet")
        self.go(30)
        self.again(5)
        self.go(30)
        self.assertEqual(self.found(), self.BEGAN)
        self.up["gpu07"] = 30
        self.go(2)
        self.assertEqual(self.found(), self.BEGAN)
        self.go(100)
        self.assertEqual(self.found(), [*self.BEGAN, ("gpu07", 70)])

    def test_a_start_while_d_aquila_was_off(self):
        self.go(30)
        self.again(200)
        self.up["gpu07"] = 600
        self.go(30)
        self.assertEqual(self.found(), [*self.BEGAN, ("gpu07", 220)])

    def test_a_server_that_nobody_saw_for_some_hours(self):
        """It was started right at the beginning, and runs for longer than it did when somebody saw it last."""
        self.up["gpu07"] = 600
        self.go(30)
        book, self.book.add = self.book.add, lambda rows, now: book([row for row in rows if row["name"] != "gpu07"], now)
        self.go(100)
        self.book.add, self.up["gpu07"] = book, 5400
        self.go(20)
        self.assertEqual(self.found(), [("gpu08", -1500), ("gpu07", -10), ("gpu07", 40)])

    def test_a_clock_of_d_aquila_that_is_wrong_for_a_while(self):
        for wrong in (7200, -366 * 86400, 20 * 366 * 86400):
            for minutes in (5, 300):
                with self.subTest(wrong=wrong, minutes=minutes):
                    self.setUp()
                    self.go(90)
                    self.wall += wrong
                    self.go(minutes)
                    self.assertEqual(self.found(), self.BEGAN, "nothing was started")
                    self.wall -= wrong
                    self.go(60)
                    self.assertEqual(self.found(), self.BEGAN)

    def test_a_start_that_was_written_down_with_a_wrong_clock_gets_its_time(self):
        self.go(90)
        self.wall += 7200
        self.go(30)
        self.up["gpu07"] = 0
        self.go(30)
        self.assertEqual(self.found(), [*self.BEGAN, ("gpu07", 240)])
        self.wall -= 7200
        self.go(30)
        self.assertEqual(self.found(), [*self.BEGAN, ("gpu07", 120)])

    def test_a_new_installation_whose_clock_is_put_right_soon(self):
        self.wall -= 366 * 86400
        self.go(20)
        self.wall += 366 * 86400
        self.go(120)
        self.assertEqual(self.found(), self.BEGAN)

    def test_d_aquila_starts_with_a_wrong_clock(self):
        for wrong in (7200, -366 * 86400):
            for minutes in (5, 300):
                with self.subTest(wrong=wrong, minutes=minutes):
                    self.setUp()
                    self.go(30)
                    self.wall += wrong
                    self.again()
                    self.go(minutes)
                    self.wall -= wrong
                    self.go(30)
                    self.assertEqual(self.found(), self.BEGAN)

    def test_a_server_that_says_something_else_for_a_moment(self):
        self.go(30)
        for wrong in (30, 900000):
            before, self.up["gpu07"] = self.up["gpu07"], wrong
            self.go(1)
            self.up["gpu07"] = before + 60
            self.go(30)
        self.assertEqual(self.found(), self.BEGAN)


if __name__ == "__main__":
    unittest.main()
