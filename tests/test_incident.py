"""Checks of the report about one trouble: what belongs together, what people write at the same time, and what is still there when everybody else has forgotten."""

import json
import re
import tempfile
import time
import unittest
from datetime import date
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

from fastapi import HTTPException

from backend import alerts, care, d_aquila, happened, incident, ledger, messages
from tests.test_care import CareCase, at, disk, node


SEOUL = ZoneInfo("Asia/Seoul")
MINUTE, HOUR, DAY = 60, 3600, 86400
T0 = ledger.start_of(date(2026, 3, 2), SEOUL) + 14 * HOUR
JOBS = "\n".join((
    "101|alice|gpu|NODE_FAIL|2026-03-02T09:00:00|2026-03-02T09:00:05|2026-03-02T14:00:30|n[1-2]",
    "102|bob|gpu|COMPLETED|2026-03-02T09:00:00|2026-03-02T09:00:05|2026-03-02T14:10:00|n3",
    "103|bob|gpu|FAILED|2026-03-02T09:00:00|2026-03-02T09:00:05|2026-03-02T14:10:00|n3",
    "104|bob|gpu|PENDING|2026-03-02T14:05:00|Unknown|Unknown|None assigned",
    "105|carol|gpu|CANCELLED by 1000|2026-03-02T09:00:00|2026-03-02T09:00:05|2026-03-02T14:01:00|n1",
    "a line that is broken",
))


def trouble(place="n1", since=T0, ended=T0 + HOUR, kind="node.down", **more):
    return {"kind": kind, "place": place, "server": place, "title": f"{place} 꺼짐", "detail": "Slurm 상태 DOWN", "since": since, "ended": ended, **more}


def nothing(*_):
    raise OSError("nobody answers")


name_of = incident.id_of


class Case(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.book = ledger.Ledger(Path(folder.name) / "ledger.sqlite3", SEOUL)
        self.addCleanup(self.book.close)
        self.now, self.rows, self.stories = T0 + 2 * HOUR, [], []
        self.sources = incident.Sources(lambda: self.rows, lambda: self.stories, nothing, nothing, nothing, nothing, nothing)
        self.reports = incident.Incidents(self.book, self.sources)

    def restart(self):
        self.reports = incident.Incidents(self.book, self.sources)

    def happen(self, *rows):
        self.rows = [*self.rows, *rows]
        self.book.keep_troubles(self.rows, self.now)
        return [name_of(row) for row in rows]

    def save(self, name, user="alice", texts=None, add=(), remove=(), together=None, now=None):
        texts = {field: {"text": text, "rev": rev} for field, (text, rev) in (texts or {}).items()}
        return self.reports.save(name, {"texts": texts, "add": list(add), "remove": list(remove), "with": together or {}}, user, self.now if now is None else now)


class Together(Case):
    def test_what_began_with_it_is_in_the_report_and_what_began_a_little_later_is_proposed(self):
        first, *_ = self.happen(trouble("n1"), trouble("n2", T0 + 60), trouble("n3", T0 + 20 * MINUTE), trouble("n4", T0 + 5 * HOUR, None), trouble("n5", T0 - 9 * HOUR))
        shown = self.reports.view(first, self.now)
        self.assertEqual([row["place"] for row in shown["rows"]], ["n1", "n2"])
        self.assertEqual([(row["place"], row["on"]) for row in shown["near"]], [("n2", True), ("n3", False)])

    def test_who_was_connected_to_the_port_that_went_dark(self):
        """The name of a port says little to whoever reads the report."""
        for detail, behind in (("광모듈이나 케이블이 빠졌습니다. · 연결된 장비: gpu01 · 스위치 · Acme X1", "gpu01"), ("연결된 장비: core 1", "core 1"), ("메모: 연결된 장비: x · 스위치", ""), ("스위치 · Acme X1", "")):
            [name] = self.happen(trouble("sw1:port Eth1/1", T0 - len(detail) * HOUR, None, "link.down", server="gear:sw1", detail=detail))
            self.assertEqual(self.reports.view(name, self.now)["rows"][0]["behind"], behind, detail)

    def test_people_decide_and_nothing_comes_in_by_itself_any_more(self):
        first, second, third = self.happen(trouble("n1"), trouble("n2", T0 + 60), trouble("n3", T0 + 20 * MINUTE))
        self.save(first, together={second: False, third: True, "somebody else": True})
        self.happen(trouble("n6", T0 + 90))
        self.assertEqual([row["place"] for row in self.reports.view(first, self.now)["rows"]], ["n1", "n3"])
        self.assertEqual({row["place"]: row["on"] for row in self.reports.view(first, self.now)["near"]}, {"n2": False, "n3": True, "n6": False})

    def test_a_trouble_leads_to_the_report_that_it_stands_in(self):
        first, second = self.happen(trouble("n1"), trouble("n2", T0 + 60))
        self.save(first, texts={"cause": ("정전", 0)})
        self.assertEqual(self.reports.view(second, self.now)["id"], first)
        self.assertEqual([row["report"]["id"] for row in self.reports.overview(30, self.now)["rows"]], [first, first])

    def test_what_went_out_with_d_aquila_itself_began_when_it_came_back(self):
        off, _ = self.happen(trouble("", T0, T0 + 3 * HOUR, "aquila.off", server=""), trouble("n2", T0 + 3 * HOUR + 120, None))
        self.assertEqual(len(self.reports.view(off, self.now)["rows"]), 2)

    def test_what_ended_while_d_aquila_was_off_ends_as_in_the_report_of_the_month(self):
        """The alarm knows when it was noticed, the ledger how long it was seen. The report must not say something else some days later."""
        seen, back = T0 + 14 * HOUR, T0 + 61 * HOUR
        self.now = seen
        [name] = self.happen(row := trouble("n1", ended=None))
        self.now, self.rows = back, [{**row, "ended": back}]
        self.book.keep_troubles(self.rows, self.now)
        for rows in (self.rows, []):  # Later the alarm book has forgotten it.
            self.rows = rows
            shown = self.reports.view(name, self.now)
            self.assertEqual([(one["ended"], one["latest"]) for one in shown["rows"]], [(seen, back)])
            self.assertEqual([step["time"] for step in shown["steps"] if step["what"] == "over"], [back])
            self.assertEqual([(one["ended"], one["latest"]) for one in self.reports.overview(30, self.now)["rows"]], [(seen, back)])

    def test_a_weak_disk_of_the_same_minute_is_another_matter(self):
        """On its first day D-aquila finds everything within a minute. The list and the report say the same about it."""
        _, down, away, disk = self.happen(trouble("n0", T0 - HOUR), trouble("n1", T0, None), trouble("oss01", T0 + 30, None, "storage.down"), trouble("oss02:3", T0 + 40, None, "disk.failed"))
        self.assertEqual([(row["place"], row["on"]) for row in self.reports.view(down, self.now)["near"]], [("oss01", True), ("oss02:3", False)])
        rows = {row["id"]: row["event"] for row in self.reports.overview(30, self.now)["rows"]}
        self.assertEqual((rows[down], rows[away], rows[disk]), (down, down, disk))

    def test_two_broken_parts_belong_together_only_in_one_server(self):
        fan, same, other = self.happen(*(trouble(place, T0, None, "part.failed", server=place.split(":")[0]) for place in ("n1:FAN5", "n1:PSU1", "n2:FAN1")))
        self.assertEqual({row["place"]: row["on"] for row in self.reports.view(fan, self.now)["near"]}, {"n1:PSU1": True, "n2:FAN1": False})

    def test_a_disk_that_was_weak_and_then_failed_is_one_thing(self):
        weak, _ = self.happen(trouble("oss01:3 weak", T0 - 5 * DAY, None, "disk.failed"), trouble("oss01:3", T0, None, "disk.failed"))
        self.assertEqual(len(self.reports.view(weak, self.now)["rows"]), 2)


class Written(Case):
    def setUp(self):
        super().setUp()
        self.name, = self.happen(trouble())

    def test_two_people_at_once_lose_nothing(self):
        self.save(self.name, "alice", {"cause": ("정전", 0)})
        answer = self.save(self.name, "bob", {"cause": ("전원 장치 고장", 0), "done": ("교체", 0)})
        self.assertEqual((answer["clash"]["cause"]["text"], answer["clash"]["cause"]["by"]), ("정전", "alice"))
        texts = answer["report"]["written"]["texts"]
        self.assertEqual({field: (text["text"], text["by"]) for field, text in texts.items()}, {"cause": ("정전", "alice"), "done": ("교체", "bob")})
        self.assertEqual(self.save(self.name, "bob", {"cause": ("정전, 전원 장치 고장", 1)})["clash"], {})

    def test_the_same_words_twice_are_no_clash_and_no_change(self):
        self.assertTrue(self.save(self.name, "alice", {"cause": ("정전", 0)})["changed"])
        again = self.save(self.name, "bob", {"cause": ("정전 ", 0)})
        self.assertEqual((again["clash"], again["changed"], again["report"]["written"]["last"]["by"]), ({}, False, "alice"))

    def test_a_line_that_is_sent_twice_stands_there_once_and_by_the_clock_of_the_server(self):
        line = {"id": "abcdefgh", "when": "2026-03-02T14:20", "text": "전원 장치\n교체"}
        for _ in range(2):
            answer = self.save(self.name, add=[line, {"id": "hgfedcba", "when": "2026-13-45T99:99", "text": "never"}])
        self.assertEqual([(row["time"], row["text"]) for row in answer["report"]["written"]["lines"]], [(T0 + 20 * MINUTE, "전원 장치 교체")])
        self.assertEqual(self.save(self.name, remove=["abcdefgh"])["report"]["written"]["lines"], [])

    def test_long_and_strange_texts_are_cut(self):
        texts = self.save(self.name, texts={"cause": ("\x00가\u202e" + "x" * 9000, 0), "title": (" a\nb ", 0)})["report"]["written"]["texts"]
        self.assertEqual((len(texts["cause"]["text"]), texts["cause"]["text"][:3], texts["title"]["text"]), (4000, "가xx", "a b"))

    def test_a_trouble_that_nobody_knows(self):
        self.assertEqual((self.save("000000000000"), self.reports.view("%", self.now), self.reports.facts("", self.now)), (None, None, None))

    def test_a_disk_that_takes_nothing_says_so(self):
        with mock.patch.object(self.book, "write", return_value=None):
            self.assertFalse(self.save(self.name, texts={"cause": ("정전", 0)})["saved"])

    def test_the_report_opens_after_the_ledger_has_forgotten_the_trouble(self):
        self.stories = [{"kind": "node.down", "place": "n1", "since": T0, "story": [{"time": T0 + 60, "what": "taken", "who": "alice"}]}]
        self.save(self.name, texts={"cause": ("정전", 0)})
        self.rows, self.stories = [], []
        self.book.write(lambda db: db.execute("DELETE FROM troubles"))
        self.restart()
        shown = self.reports.view(self.name, self.now)
        self.assertEqual((shown["written"]["texts"]["cause"]["text"], [step["what"] for step in shown["steps"]]), ("정전", ["began", "taken", "over"]))
        self.assertEqual([row["report"]["id"] for row in self.reports.overview(5000, self.now)["rows"]], [self.name])


class Course(CareCase):
    """What the alarms know has to come through to the report, also after a restart."""

    def setUp(self):
        super().setUp()
        self.book = ledger.Ledger(self.folder / "ledger.sqlite3", SEOUL)
        self.addCleanup(self.book.close)
        self.web()

    def steps(self):
        problems = self.watcher.problems
        self.book.keep_troubles(problems.history(), self.now)
        self.book.keep_stories(problems.stories())
        reports = incident.Incidents(self.book, incident.Sources(list, list, nothing, nothing, nothing, nothing, nothing))
        row, = self.book.troubles(0, self.now)
        return [(step["what"], step["who"]) for step in reports.view(name_of(row), self.now)["steps"]]

    def test_the_course_of_a_trouble(self):
        self.until(at(2, 2), [node("n1")])
        self.watcher.problems.take("node.down:n1", "alice", self.now)
        self.watcher.pauses.add("n1.cluster", self.now + 6 * HOUR, "bob", "", self.now)
        self.until(at(2, 3), [node("n1")])
        self.watcher = self.make()
        self.watcher.problems.take("node.down:n1", None, self.now)
        self.until(at(2, 4))
        self.assertEqual(self.steps(), [
            ("began", ""), ("noticed", ""), ("told", "mail"), ("told", "slack"), ("taken", "alice"), ("paused", "bob"), ("released", "alice"), ("over", ""), ("told-over", "mail"), ("told-over", "slack"),
        ])

    def test_a_pause_that_was_ended_early_ends_then(self):
        self.until(at(2, 2), [node("n1")])
        pause = self.watcher.pauses.add("", self.now + 6 * HOUR, "bob", "", self.now)
        self.until(at(2, 3), [node("n1")])
        ended = self.now
        self.watcher.pauses.end(pause["id"], self.now)
        self.until(at(2, 4), [node("n1")])
        step, = [step for row in self.watcher.problems.stories() for step in row["story"] if step["what"] == "paused"]
        self.assertEqual(step["until"], ended)

    def test_who_looks_after_a_weak_disk_looks_after_it_when_it_fails(self):
        self.until(at(2, 2), [disk("oss01", " weak")])
        self.watcher.problems.take("disk.failed:oss01/bay:1 weak", "alice", self.now)
        self.until(at(2, 3), [disk("oss01", " weak"), disk("oss01")])
        self.assertEqual([[step["who"] for step in row["story"] if step["what"] == "taken"] for row in self.watcher.problems.stories()], [["alice"], ["alice"]])

    def test_a_file_of_an_older_version_or_one_that_somebody_wrote_into(self):
        self.until(at(2, 2), [node("n1")])
        self.watcher.problems.save()
        path = self.folder / "alerts.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        data["problems"]["node.down:n1"]["story"] = [{"what": "taken"}, 7, {"what": "paused", "time": 1, "who": "x"}, {"what": "told", "time": 5, "who": "mail"}]
        path.write_text(json.dumps(data), encoding="utf-8")
        self.watcher = self.make()
        self.assertEqual([step["who"] for row in self.watcher.problems.stories() for step in row["story"]], ["mail"])
        self.until(at(2, 3), [node("n1")])


class Facts(Case):
    def test_when_nobody_knows_anything_there_is_still_a_report(self):
        name, = self.happen(trouble())
        found = self.reports.facts(name, self.now)
        self.assertEqual((found["logs"], found["graphs"], found["jobs"], found["before"]), (None, [], None, []))
        self.assertEqual([(server["name"], server["gone"]) for server in found["servers"]], [("n1", False)])

    def test_a_server_that_has_gone_keeps_its_name_plate(self):
        self.sources.servers = lambda: [{"name": "n1.cluster", "model": "R1", "serial": "S1", "until": "2027-01-01", "versions": {"bios": "1"}}]
        name, = self.happen(trouble())
        self.reports.look(self.now)
        self.sources.servers = lambda: [{"name": "n9", "model": "", "serial": "", "until": "", "versions": {}}]
        self.restart()
        with mock.patch.object(incident, "SETTLED", 10 * DAY):
            server, = self.reports.facts(name, self.now)["servers"]
        self.assertEqual((server["serial"], server["until"], server["gone"]), ("S1", "2027-01-01", True))

    def test_a_server_that_nobody_can_ask_about_has_not_gone(self):
        """Slurm is down, so its list of servers is empty. The one that manages the storage still answers."""
        self.sources.servers = lambda: [{"name": "oss01", "model": "", "serial": "", "until": "", "versions": {}}]
        still, seen, never = self.happen(trouble("n1", ended=None), trouble("n2", T0 + HOUR), trouble("n3", T0 + HOUR + 600))
        with mock.patch.object(self.book, "servers", lambda: {"n2": {"last": self.now - 60, "about": {}}, "n3": {"last": self.now - 9 * DAY, "about": {}}}):
            self.assertEqual([self.reports.facts(name, self.now)["servers"][0]["gone"] for name in (still, seen, never)], [False, False, True])

    def test_a_graph_ends_now_and_counts_only_who_has_such_numbers(self):
        cells = ledger.no_cells()
        cells["cpu"] = [float(hour) for hour in range(24)]
        self.book.fill(date(2026, 3, 2), {f"n{number}": cells for number in range(1, 7)})
        name, *_ = self.happen(*(trouble(f"n{number}", ended=None) for number in range(1, 9)))
        graph, = self.reports.facts(name, self.now)["graphs"]
        self.assertEqual((len(graph["lines"]), graph["left_out"]), (4, 2))
        self.assertLessEqual(graph["first"] + (len(graph["lines"][0]["values"]) - 1) * graph["step"], self.now)

    def test_what_was_known_stays_when_the_logs_and_the_graphs_have_forgotten(self):
        event = {"id": "e1", "kind": "out_of_memory", "level": "warn", "topic": "system", "host": "n1", "facts": {}, "count": 1, "first": T0, "last": T0, "over": False, "ended": None, "lines": ["raw"]}
        self.sources.logs = lambda begin, end, servers: {"whole": True, "silent": [], "events": [event, {**event, "id": "e2", "level": "info"}]}
        self.sources.lines = lambda metric, first, step, count: {"n1": [1.0] * count} if metric == "cpu" else {}
        name, = self.happen(trouble())
        self.reports.look(self.now)
        self.sources.logs = self.sources.lines = nothing
        self.restart()
        found = self.reports.facts(name, self.now + 300 * DAY)
        self.assertEqual(([row["id"] for row in found["logs"]["events"]], [graph["metric"] for graph in found["graphs"]]), (["e1"], ["cpu"]))
        self.assertNotIn("lines", found["logs"]["events"][0])

    def test_what_goes_on_since_yesterday_says_nothing_about_this_hour(self):
        event = {"id": "e1", "kind": "service_failed", "level": "bad", "topic": "service", "host": "n1", "facts": {}, "count": 1, "first": T0 - DAY, "over": False, "ended": None}
        self.sources.logs = lambda *_: {"whole": True, "silent": [], "events": [{**event, "last": T0 - DAY}, {**event, "id": "e2", "last": T0}]}
        name, = self.happen(trouble())
        self.assertEqual([row["id"] for row in self.reports.facts(name, self.now)["logs"]["events"]], ["e2"])

    def test_slurm_saw_this_very_one_a_little_earlier(self):
        name, = self.happen(trouble(ended=None))
        self.book.keep_slurm([("n1", T0 - 3 * DAY, T0 - 2 * DAY, "DOWN", "x"), ("n1", T0 - 2 * MINUTE, None, "DOWN", "Not responding")])
        self.assertEqual([row["since"] for row in self.reports.facts(name, self.now)["before"]], [T0 - 3 * DAY])

    def test_it_is_kept_once_and_only_after_it_is_over(self):
        asked = []
        self.sources.logs = lambda *_: asked.append(1)
        self.happen(trouble("n1", ended=None), trouble("n2", ended=self.now - 60))
        self.reports.look(self.now)
        self.assertEqual(asked, [])
        for later in (HOUR, 2 * HOUR):
            self.reports.look(self.now + later)
        self.assertEqual(asked, [1])

    def test_a_report_that_was_written_early_learns_how_it_ended(self):
        name, = self.happen(trouble(ended=None))
        self.save(name, texts={"cause": ("정전", 0)})
        self.rows = []
        self.happen(trouble(ended=T0 + HOUR))
        self.reports.look(self.now)
        self.assertEqual(self.reports._written(name)["rows"][0]["ended"], T0 + HOUR)

    def test_the_hours_of_the_ledger_are_drawn_when_the_graphs_are_gone(self):
        cells = ledger.no_cells()
        cells["cpu"] = [float(hour) for hour in range(24)]
        self.book.fill(date(2026, 3, 2), {"n1": cells})
        name, = self.happen(trouble())
        graph, = self.reports.facts(name, self.now)["graphs"]
        self.assertEqual((graph["metric"], graph["step"], [value for value in graph["lines"][0]["values"] if value is not None][:2]), ("cpu", 3600, [2.0, 3.0]))

    def test_the_jobs_that_ran_there(self):
        asked = []
        self.sources.slurm = lambda command, timeout: asked.append(command) or JOBS
        name, = self.happen(trouble())
        jobs = self.reports.facts(name, self.now)["jobs"]
        self.assertEqual((jobs["ran"], [row["id"] for row in jobs["bad"]], jobs["waited"], jobs["waited_longest"]), (2, ["101"], 1, 55 * MINUTE))
        whole, = self.happen(trouble("Slurm", T0 + 5, T0 + HOUR, "slurm.down", server=""))
        self.save(name, together={whole: False})
        self.save(whole, texts={"cause": ("x", 0)})
        self.assertEqual([row["id"] for row in self.reports.facts(whole, self.now)["jobs"]["bad"]], ["101", "103"])
        self.assertEqual(len(asked), 1)

    def test_a_power_failure_concerns_the_jobs_of_every_server(self):
        """Nobody wrote down which servers hang on which UPS. One cable of a switch says nothing about any job."""
        self.sources.slurm = lambda command, timeout: JOBS
        power, cable, switch = self.happen(
            trouble("ups1:output:전원 공급", kind="ups.power", server="gear:ups1"), trouble("sw1:port Eth1/1", T0 - 9 * HOUR, T0 - 8 * HOUR, "link.down", server="gear:sw1"),
            trouble("sw1", T0 - 20 * MINUTE, T0 + HOUR, "gear.down", server="gear:sw1"),
        )
        self.save(power, together={switch: False})
        self.assertEqual([row["id"] for row in self.reports.facts(power, self.now)["jobs"]["bad"]], ["101", "103"])
        self.assertEqual([row["id"] for row in self.reports.facts(switch, self.now)["jobs"]["bad"]], ["101", "103"])
        self.assertIsNone(self.reports.facts(cable, self.now)["jobs"])

    def test_the_same_thing_before(self):
        name, *_ = self.happen(trouble(), trouble("n1", T0 - 100 * DAY, T0 - 100 * DAY + HOUR), trouble("n1", T0 - 50 * DAY, T0 - 49 * DAY, "gpu.hot"), trouble("n2", T0 - 90 * DAY, T0 - 89 * DAY), trouble("n1", T0 - 500 * DAY, T0 - 499 * DAY))
        self.book.keep_slurm([("n1", T0 - 200 * DAY, T0 - 199 * DAY, "DOWN", "power")])
        found = self.reports.facts(name, self.now)
        self.assertEqual([(row["since"], bool(row["id"])) for row in found["before"]], [(T0 - 100 * DAY, True), (T0 - 200 * DAY, False)])

    def test_five_hundred_at_once(self):
        name, *_ = self.happen(*(trouble(f"n{number}", T0 + number / 10) for number in range(500)))
        self.sources.slurm = lambda command, timeout: JOBS
        began = time.monotonic()
        self.assertEqual(len(self.reports.view(name, self.now)["rows"]), 500)
        self.assertEqual(len(self.reports.facts(name, self.now)["servers"]), incident.SERVERS_SHOWN)
        self.reports.look(self.now)
        self.assertLess(time.monotonic() - began, 20)


class Logs(unittest.TestCase):
    def test_only_what_was_said_in_that_time_about_these_servers(self):
        book = happened.Book("center")
        book.add([
            happened.Line(T0 + minute * 60, host, "kernel", "Out of memory: Kill process 4242 (python) score 912 or sacrifice child", priority=3)
            for minute, host in ((-300, "n1"), (5, "n1"), (6, "n2"), (300, "n1"))
        ], T0 + DAY)
        found = book.around(T0, T0 + HOUR, {"n1"})
        self.assertEqual([(event["host"], event["count"], event["first"]) for event in found], [("n1", 1, T0 + 300)])


class Addresses(unittest.TestCase):
    def test_who_may_look_and_who_may_write(self):
        table = d_aquila.default_permission_matrix()
        self.assertTrue({"/api/incidents", "/api/incidents/{name}", "/api/incidents/{name}/facts"} <= d_aquila.OPS_PATHS)
        self.assertNotIn("user", table["alerts.care"])
        with mock.patch.object(d_aquila, "session_user", lambda _: "bob"), mock.patch.object(d_aquila, "has_permission", lambda _user, what: what == "ops.view"), self.assertRaises(HTTPException) as refused:
            d_aquila.save_incident("000000000000", d_aquila.IncidentRequest())
        self.assertEqual(refused.exception.status_code, 403)

    def test_an_administrator_clears_the_list_and_nothing_is_lost(self):
        config, told = {}, []
        ask = lambda until: d_aquila.clear_ended(d_aquila.ClearRequest(until=until))["cleared"]
        with mock.patch.object(d_aquila, "session_user", lambda _: "kim"), mock.patch.object(d_aquila, "RUNTIME_CONFIG", config), mock.patch.object(d_aquila, "save_runtime_config"), mock.patch.object(d_aquila, "audit", lambda action, *_: told.append(action)):
            with mock.patch.object(d_aquila, "has_permission", lambda _user, what: what != "admin.manage"), self.assertRaises(HTTPException) as refused:
                ask(5)
            self.assertEqual((refused.exception.status_code, config), (403, {}))
            with mock.patch.object(d_aquila, "has_permission", lambda *_: True):
                with mock.patch.object(d_aquila.WATCHER.problems, "ending", lambda since: [f"since {since:g}"]):
                    one = ask(5)
                self.assertEqual((one["until"], one["by"], one["kept"]), (5, "kim", ["since 5"]))
                self.assertEqual(d_aquila.list_incidents()["cleared"], one)
                self.assertLess(ask(9e12)["until"], 9e11)  # Nobody clears what has not happened yet.
                self.assertIsNone(ask(0))
                self.assertIsNone(d_aquila.list_incidents()["cleared"])
        self.assertEqual(told, ["alerts.clear", "alerts.clear", "alerts.unclear"])
        kept = {"until": 5.0, "by": "kim", "at": 6.0}
        self.assertEqual([d_aquila.complete_settings({"troubles_cleared": one})["troubles_cleared"] for one in (kept, {}, {"until": "x"}, [1], None)], [kept, {}, {}, {}, {}])
        for wrong in (-1, float("nan"), float("inf")):
            with self.assertRaises(ValueError):
                d_aquila.ClearRequest(until=wrong)

    def test_the_open_troubles_and_the_logs_name_the_report(self):
        row = trouble(place="n1 weak")
        name = care.trouble_id("node.down", "n1 weak", T0 + 0.7)
        self.assertEqual(name, name_of(row))
        self.assertRegex(name, r"^[0-9a-f]{12}$")
        event, = happened.Book("center").tell(T0 + HOUR, 24, [row])["events"]
        self.assertEqual(event["report"], name)
        self.assertEqual(care.report_id("cluster.problem", "physics:node.down:n1", T0), "")  # That one is written at the other cluster.


class Words(unittest.TestCase):
    """The server sends codes and incident.js has the words. A code without words would leave a gap on paper."""

    page = (Path(incident.__file__).parents[1] / "incident.js").read_text(encoding="utf-8")

    def words(self, begin: str, end: str) -> set[str]:
        return set(re.findall(r'(?:[{,(]|^)\s*"?([a-z][\w-]*)"?: ', self.page.split(begin, 1)[1].split(end, 1)[0], re.M))

    def test_every_code_has_its_words(self):
        self.assertEqual(set(incident.UNITS) - self.words("INCIDENT_METRICS = ", "};"), set())
        self.assertEqual(set(messages.CHANNELS) - self.words("INCIDENT_WAYS = ", "};"), set())
        steps = self.words("function incidentStepWords", "}[what]") | self.words("INCIDENT_DISKS = ", "};")
        self.assertEqual(({*incident.STEPS, *care.STEPS, "disk-replaced", "disk-taken-out", "disk-well"}) - steps, set())
        self.assertEqual({field for field in incident.TEXTS if f'data-field="{field}"' not in self.page} - self.words("INCIDENT_FIELDS = ", "};"), set())


if __name__ == "__main__":
    unittest.main()
