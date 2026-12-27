"""What D-aquila does when nothing new comes: a program that was removed, a clock that is wrong, an answer that got old, a disk that is not there any more."""

import math
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from fastapi import HTTPException

from backend import alerts, d_aquila, sight

DAY = 86400
AWAY = HTTPException(status_code=503, detail="gone")


class WithWatcher(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.replace(d_aquila, "IS_WINDOWS", False)
        self.replace(d_aquila, "session_user", lambda cookie: "admin")
        self.replace(d_aquila, "require_permission", mock.Mock())
        self.replace(d_aquila, "audit", mock.Mock())
        self.restart()

    def replace(self, where, name, value):
        patch = mock.patch.object(where, name, value)
        patch.start()
        self.addCleanup(patch.stop)

    def restart(self):
        """D-aquila starts again, with what it wrote down."""
        if hasattr(self, "book"):
            self.book.save()
        self.replace(d_aquila, "WATCHER", alerts.Watcher(self.folder, [], dict, lambda: alerts.Writer("Demo")))
        self.book, self.seen = d_aquila.WATCHER.problems, d_aquila.WATCHER.problems.seen


class SlurmThatIsAway(WithWatcher):
    def setUp(self):
        super().setUp()
        self.commands = ["host"]
        self.replace(d_aquila.slurm_jobs, "clients", lambda: self.commands)

    def look(self, nodes, now=1_000_000.0):
        found = alerts.Findings()
        with mock.patch.object(d_aquila, "slurm_node_rows", side_effect=[nodes]), mock.patch.object(d_aquila.time, "time", return_value=now):
            rows, quiet = d_aquila.look_at_slurm(found)
        self.book.update(found, now)
        return found, quiet

    @staticmethod
    def node(name, state="IDLE"):
        return {"name": name, "hostname": name, "addr": name, "state": state, "reason": ""}

    def test_who_slept_is_still_known_after_a_restart(self):
        self.look([self.node("n1"), self.node("n2", "IDLE+POWERED_DOWN"), self.node("n3", "MAINT")])
        self.assertEqual(self.look(AWAY)[1], {"n2", "n3"})
        self.restart()
        self.assertEqual(self.look(AWAY)[1], {"n2", "n3"})
        self.look([self.node("n1"), self.node("n2"), self.node("n3", "MAINT")])
        self.assertEqual(self.look(AWAY)[1], {"n3"})

    def test_it_was_removed(self):
        """Its commands are gone for a whole day. The alarm ends, and those of its nodes with it."""
        self.look([self.node("n1", "DOWN")])
        self.commands = []
        for hour in range(24):
            self.assertEqual([item.key for item in self.look(AWAY, 1_000_000.0 + hour * 3600)[0].bad], ["slurm.down:slurm"], hour)
        self.restart()  # That does not begin the day again.
        self.assertEqual(self.look(AWAY, 1_000_000.0 + DAY)[0].bad, [])
        self.assertEqual(([key for key, item in self.book.items.items() if not item.get("ended")], self.seen & {"slurm"}), ([], set()))
        self.look([self.node("n1")])
        self.assertIn("slurm", self.seen)

    def test_the_controller_is_off_for_a_week(self):
        self.look([self.node("n1")])
        for day in range(8):
            self.assertEqual([item.key for item in self.look(AWAY, 1_000_000.0 + day * DAY)[0].bad], ["slurm.down:slurm"], day)

    def test_the_commands_are_on_a_storage_that_is_away(self):
        self.look([self.node("n1")])
        self.commands = []
        lost = alerts.Problem("storage.down", "share nas01:/opt", "nas01:/opt 저장소 응답 없음")
        for day in range(3):
            self.book.update(alerts.Findings(bad=[lost]), 1_000_000.0 + day * DAY)
            found, _ = self.look(AWAY, 1_000_000.0 + day * DAY)
            self.assertEqual([item.key for item in found.bad], ["slurm.down:slurm"], day)

    def test_a_clock_that_went_back(self):
        self.look([self.node("n1")])
        self.commands = []
        self.look(AWAY, 9_000_000.0)
        self.assertTrue(self.look(AWAY, 1_000_000.0)[0].bad)
        self.assertTrue(self.look(AWAY, 1_000_000.0 + DAY / 2)[0].bad)
        self.assertFalse(self.look(AWAY, 1_000_000.0 + DAY + 1)[0].bad)

    def test_somebody_says_that_it_is_not_used_any_more(self):
        forget = lambda name: d_aquila.forget_program(d_aquila.ProgramRequest(name=name), "")  # noqa: E731
        for state in ("never there", "answers"):
            with self.assertRaises(HTTPException) as refused:
                forget("slurm")
            self.assertEqual(refused.exception.status_code, 409, state)
            self.look([self.node("n1", "DOWN")])
        self.look(AWAY)
        self.assertEqual(forget("slurm"), {"forgotten": "slurm"})
        with self.assertRaises(HTTPException):
            forget("slurm")  # Two people at once.
        self.assertEqual(self.look(AWAY)[0].bad, [])
        self.assertEqual([key for key, item in self.book.items.items() if not item.get("ended")], [])

    def test_a_prometheus_of_somebody_else(self):
        self.seen.add("prometheus")
        self.book.items["target.down:prometheus"] = {"since": 1.0}
        for collects, answer in ((True, 409), (False, None)):
            with mock.patch.object(d_aquila, "MODE", mock.Mock(collects=collects)):
                try:
                    d_aquila.forget_program(d_aquila.ProgramRequest(name="prometheus"), "")
                    status = None
                except HTTPException as exc:
                    status = exc.status_code
            self.assertEqual(status, answer)
        self.assertNotIn("prometheus", self.seen)


class ClocksOfServers(unittest.TestCase):
    """A server writes down when it looked at its disks, by its own clock."""

    def ask(self, wrong, silent_since=0.0):
        now = time.time()

        def answer(query):
            if query.startswith("node_time_seconds"):
                return [{"metric": {"instance": "oss01:9100"}, "value": wrong}]
            labels = {"instance": "oss01:9100"}
            return [
                {"metric": {**labels, "__name__": "d_aquila_disks_read_seconds"}, "value": now + wrong - silent_since},
                {"metric": {**labels, "__name__": "d_aquila_disk", "shelf": "s", "bay": "0", "slot": "0", "serial": "ZZDUMMY0", "state": "ok", "why": ""}, "value": 1.0},
            ]

        last = {}
        with mock.patch.object(d_aquila, "hardware_names", return_value={}), mock.patch.object(d_aquila, "own_numbers", return_value=[]), mock.patch.object(d_aquila, "prom_series_value", side_effect=answer):
            d_aquila.disks_of_servers(last)
        rows, = last.values()
        return round(now - next(row["value"] for row in rows if row["metric"]["__name__"].endswith("read_seconds")))

    def test_the_age_of_the_news(self):
        for wrong in (0.0, 5.0, -3600.0, 3600.0, 400 * DAY):
            for since in (0.0, 1800.0):
                self.assertAlmostEqual(self.ask(wrong, since), since, delta=6, msg=(wrong, since))


class WhatNobodySees(WithWatcher):
    def ages(self, **ages):
        self.book.update(sight.judge(ages, self.now, str), self.now)
        return sorted(key for key, item in self.book.items.items() if item["opened"] and not item.get("ended"))

    def test_after_a_while_it_is_told(self):
        self.now = 1000.0
        self.assertEqual(self.ages(lustre=0), [])
        for minute in range(1, 40):
            self.now = 1000.0 + 60 * minute
            told = self.ages(lustre=60 * minute, disks=10)
            self.assertEqual(told, ["aquila.trouble:sight lustre weak"] if minute >= 15 else [], minute)
        self.assertFalse(alerts.is_urgent("aquila.trouble:sight lustre weak"))
        for minute in range(1, 6):
            self.now += 60
            told = self.ages(lustre=5)
        self.assertEqual(told, [])

    def test_a_slow_answer_ends_nothing_and_begins_nothing(self):
        found = sight.judge({"disks": 500, "somebody else": 9999}, 1000.0, str)
        self.assertEqual((found.bad, found.good), ([], set()))

    def last_seen(self, **ages):
        """Which of them are older than the alarm wants, when D-aquila runs for an hour."""
        now = time.monotonic()
        self.replace(d_aquila, "STARTED", now - 3600)
        self.replace(d_aquila, "server_has", lambda name: True)
        for name, look in d_aquila.LOOKS.items():
            self.replace(look, "seen", now - ages.get(name, 0))
        for name in ("DISKS", "PARTS"):
            answer = d_aquila.InTime(list, [])
            answer._told = now - ages.get(name, 0)
            self.replace(d_aquila, name, answer)
        self.replace(d_aquila, "SPACES", {"at": now - ages.get("SPACES", 0)})
        self.replace(d_aquila, "STORAGE_SEEN", {"at": now - ages.get("STORAGE", 0)})
        return sorted(name for name, age in d_aquila.last_seen().items() if age >= sight.PATIENCE)

    def test_what_counts_as_seen(self):
        old = 3000
        self.replace(d_aquila, "STORAGE_KNOWN", {"filesystems": {"scratch": {}}})
        self.assertEqual(self.last_seen(), [])
        self.assertEqual(self.last_seen(servers=old), ["servers"])
        self.assertEqual(self.last_seen(DISKS=old, PARTS=old), ["disks", "parts"])
        self.assertEqual(self.last_seen(STORAGE=old), ["lustre"])
        self.assertEqual(self.last_seen(SPACES=old), [])  # Here is no Prometheus.
        self.seen.add("prometheus")
        self.assertEqual(self.last_seen(SPACES=old), ["spaces"])
        self.book.items["target.down:prometheus"] = {"since": 1.0}
        self.assertEqual(self.last_seen(SPACES=old), [])  # That it does not answer at all is told already.
        self.book.items[alerts.DISKS_SILENT.key] = {"since": 1.0}
        self.assertEqual(self.last_seen(space=old), [])

    def test_what_could_never_be_seen(self):
        """A server where lctl never says how the servers of the storage are. Nothing broke, so nobody is woken up."""
        self.replace(d_aquila, "STORAGE_KNOWN", {"filesystems": {"scratch": {}}})
        self.assertEqual(self.last_seen(STORAGE=math.inf), [])
        self.last_seen()
        self.restart()
        self.last_seen()
        self.assertEqual(self.last_seen(STORAGE=math.inf), ["lustre"])

    def test_a_look_that_fails_has_not_seen(self):
        look = alerts.Look(mock.Mock(side_effect=[alerts.Findings(), ValueError("x")]))
        look.seen = 0
        look._work()
        self.assertGreater(look.seen, 0)
        look.seen = 0
        with self.assertLogs(alerts.log, "ERROR"):
            look._work()
        self.assertEqual(look.seen, 0)


class OldAnswers(WithWatcher):
    def setUp(self):
        super().setUp()
        self.boxes = [{"id": "me5-1/0", "name": "me5-1", "called": "me5-1", "host": "", "inside": False, "slots": [
            {"slot": 0, "state": "ok", "serial": "ZZDUMMY0", "model": "", "group": "", "why": "", "heat": 30, "percent": None},
            {"slot": 1, "state": "failed", "serial": "ZZDUMMY1", "model": "", "group": "", "why": "쓰기 오류 12번", "heat": None, "percent": None, "gone": True},
            {"slot": 2, "state": "empty", "serial": "", "model": "", "group": "", "why": "", "heat": None, "percent": None},
        ]}]
        self.answer = d_aquila.InTime(mock.Mock(side_effect=AWAY), self.boxes)
        self.replace(d_aquila, "DISKS", self.answer)
        self.replace(d_aquila, "rack_layout", lambda: ([], [], [], {}))

    def test_disks_that_nobody_looked_at_for_long(self):
        self.answer._told = time.monotonic() - 200
        self.assertEqual([bay["state"] for bay in d_aquila.disks_view()[0]["slots"]], ["ok", "failed", "empty"])
        self.assertNotIn("unseen", d_aquila.disks_in_short())
        self.answer._told = time.monotonic() - 400
        bays = d_aquila.disks_view()[0]["slots"]
        self.assertEqual([bay["state"] for bay in bays], ["unknown", "unknown", "empty"])
        self.assertRegex(bays[1]["why"], r"부터 새 소식 없음 · 쓰기 오류 12번 \(그 전 상태\)$")
        self.assertEqual((bays[1]["gone"], self.boxes[0]["slots"][1]["state"]), (False, "failed"))
        self.assertTrue(d_aquila.disks_in_short()["unseen"])
        found = d_aquila.look_at_bays()
        self.assertEqual((found.bad, {key for key in found.good if ":2" not in key}), ([], set()))  # It neither begins nor ends anything.
        self.boxes[0]["slots"][0]["lost"] = self.boxes[0]["slots"][1]["lost"] = "gone"  # Neither does what concerns the whole box.
        self.assertEqual(d_aquila.look_at_bays().bad, [])

    def test_parts_that_nobody_looked_at_for_long(self):
        answer = d_aquila.InTime(mock.Mock(side_effect=AWAY), [{"name": "n1", "old": False, "kinds": {"fan": {"count": 4}}, "parts": {}, "troubles": []}])
        self.replace(d_aquila, "PARTS", answer)
        for age, old in ((200, False), (400, True)):
            answer._told = time.monotonic() - age
            self.assertEqual((d_aquila.parts_view(0)[0]["old"], d_aquila.parts_in_short().get("unseen", False)), (old, old))


class HiddenDisks(WithWatcher):
    """Servers with disks behind a RAID controller that nobody can see through, on every screen that speaks of disks."""

    def setUp(self):
        super().setUp()
        self.boards, self.states = [], {}
        rows = {"hpc": self.told("PERC H965i Front", "perccli2", "missing"), "n1": self.told("PERC H965i Front", "perccli2", "missing"), "n2": self.told(), "n3": self.told("Dell BOSS-N1", "", "no tool"), "n4": self.told()[:1]}
        self.replace(d_aquila, "DISKS_KNOWN", {"servers": {server: [{**one, "metric": {**one["metric"], "server": server}} for one in its] for server, its in rows.items()}})
        self.replace(d_aquila, "DISKS_HIDDEN", {"servers": {}})
        self.replace(d_aquila, "DISKS_PATH", self.folder / "disks.json")
        self.replace(d_aquila, "rack_layout", lambda: ([], [], [], {"n1.example.org": "Login"}))
        self.replace(d_aquila, "ARRAYS", mock.Mock(boxes=list, never_answered=set, trouble=lambda: {"silent": [], "refused": [], "without": []}))
        self.replace(d_aquila, "BOARD_DISKS", mock.Mock(boxes=lambda: self.boards, never_answered=set, asked=lambda: self.states, trouble=lambda: {"silent": [], "refused": [], "without": []}))
        self.replace(d_aquila, "ASKED_ARRAYS", mock.Mock(take=lambda wait: {"state": "none"}, last={"state": "none"}))
        self.replace(d_aquila, "ASKED_BOARDS", mock.Mock(take=lambda wait: {"state": "none"}, last={"state": "none"}))
        self.replace(d_aquila, "disks_of_servers", lambda last: [])
        self.replace(d_aquila, "DISKS", d_aquila.InTime(d_aquila.read_disks, None))
        self.replace(d_aquila, "storage_view", lambda: {"servers": [], "filesystems": []})

    @staticmethod
    def told(card="", tool="", why=""):
        line = lambda name, value, **labels: {"metric": {"__name__": f"d_aquila_disks_{name}", **labels}, "value": value}  # noqa: E731
        return [line("read_seconds", time.time()), line("hidden", 1.0 if card else 0.0), *([line("hidden_by", 1.0, card="0000:01:00.0", called=card, volumes="sda", tool=tool, why=why)] if card else [])]

    def look(self):
        d_aquila.DISKS.forget()
        for _ in range(2):
            d_aquila.DISKS.take(5)
        return [(row["servers"], row["card"]) for row in d_aquila.hidden_disks()]

    def test_who_and_what_to_do(self):
        self.assertEqual(self.look(), [(["n3"], "Dell BOSS-N1"), (["hpc", "Login"], "PERC H965i Front")])
        boot, big = d_aquila.hidden_disks()
        self.assertEqual(big["why"], "디스크가 RAID 컨트롤러(PERC H965i Front) 뒤에 있어서, 고장 나도 알려 드리지 못합니다.")
        self.assertEqual(big["todo"], "그 서버에 RAID 컨트롤러의 프로그램(perccli2)을 설치하거나, 서버 관리 보드(BMC: iDRAC, iLO 등)의 계정을 D-aquila 서버의 /etc/d-aquila/bmc.conf 파일에 적으세요. 몇 분 뒤에 저절로 나옵니다.")
        self.assertEqual(boot["todo"], "서버 관리 보드(BMC: iDRAC, iLO 등)의 계정을 D-aquila 서버의 /etc/d-aquila/bmc.conf 파일에 적으세요. 몇 분 뒤에 저절로 나옵니다.")
        self.assertEqual(d_aquila.with_hidden_disks(), ["hpc", "Login", "n3"])
        self.assertEqual((d_aquila.disks_in_short()["hidden"], d_aquila.disk_sources()["hidden"]), (3, d_aquila.hidden_disks()))
        for text in (big["why"], big["todo"], boot["todo"]):
            self.assertIsNone(d_aquila.language.KOREAN.search(d_aquila.language.say(text, "en")), text)

    def test_servers_with_an_older_program(self):
        """Only where it was seen. One that says nothing any more, or never did, is no such server."""
        newest, rows = d_aquila.NEWEST, d_aquila.DISKS_KNOWN["servers"]
        for server, program in (("hpc", newest["disk-states.py"]), ("n1", "0123456789ab"), ("n2", newest["disk-states.py"])):
            rows[server].append({"metric": {"__name__": "d_aquila_disks_program", "print": program, "server": server}, "value": 1.0})
        rows["n3"][0]["value"] -= 3600
        now = {"at": time.monotonic(), "programs": {"hpc": newest["server-states.py"], "n2": "", "n5": "0123456789ab"}}
        self.replace(d_aquila, "called_in_lists", lambda: {"n1": "gpu-one"})
        with mock.patch.dict(d_aquila.INSIDE, now):
            self.assertEqual(d_aquila.disk_sources()["old"], ["gpu-one", "n2", "n4", "n5"])
            with mock.patch.dict(d_aquila.NEWEST, {"disk-states.py": "", "server-states.py": ""}):
                self.assertEqual(d_aquila.disk_sources()["old"], [], "without its own programs D-aquila cannot compare")
        with mock.patch.dict(d_aquila.INSIDE, {**now, "at": time.monotonic() - 3600}):
            self.assertEqual(d_aquila.disk_sources()["old"], ["gpu-one", "n4"], "what the second program said an hour ago says nothing about now")

    def test_the_board_helps(self):
        """Somebody writes down its account. It is asked, and then it tells about the disks, or it does not."""
        self.states = {"hpc": "", "n3": "without"}
        self.look()
        self.assertEqual({row["todo"][:22] for row in d_aquila.hidden_disks() if "hpc" in row["servers"] or "n3" in row["servers"]}, {"서버 관리 보드(BMC: iDRAC, i"})
        self.assertIn("처음 읽고 있습니다", next(row["todo"] for row in d_aquila.hidden_disks() if "hpc" in row["servers"]))
        self.assertIn("알려 주지 않습니다", next(row["todo"] for row in d_aquila.hidden_disks() if "n3" in row["servers"]))
        self.states["n1"] = "without"
        self.assertEqual(next(row["todo"] for row in d_aquila.hidden_disks() if "Login" in row["servers"]), "그 서버에 RAID 컨트롤러의 프로그램(perccli2)을 설치하세요. 몇 분 뒤에 저절로 나옵니다.")
        self.states["hpc"] = "ok"
        disks = d_aquila.disks
        self.boards = [disks.make_box("hpc/bmc/0", "bmc", time.time(), [disks.make_bay(0, "ok", model="X", serial="ZZDUMMY0")], disks.shape_of("DELL", "", 1), vendor="DELL", model="", host="hpc", inside=True)]
        self.assertEqual(self.look(), [(["n3"], "Dell BOSS-N1"), (["Login"], "PERC H965i Front")])

    def test_a_card_that_does_not_like_to_be_read(self):
        """HPE warns of an old firmware of this one. Whoever is told to let D-aquila read it hears of that first."""
        name = "HPE NS204i-u Gen11 Boot Controller"
        told = d_aquila.disk_words.to_see_it(name, "", "no tool", None, "/etc/d-aquila/bmc.conf")
        self.assertTrue(told.startswith("먼저 그 서버의 NS204i 부팅 카드의 펌웨어가 1.0.14.1055 이상인지 확인하세요."))
        self.assertIn("1.0.14.1055", d_aquila.language.say(told, "en"))
        self.assertIsNone(d_aquila.language.KOREAN.search(d_aquila.language.say(told, "en")))
        self.assertEqual(d_aquila.disk_words.to_see_it(name, "", "no tool", "refused", "/etc/d-aquila/bmc.conf"), told, "as soon as the account is right, it is read")
        self.assertIn("알려 주지 않습니다", d_aquila.disk_words.to_see_it(name, "", "no tool", "ok", "x"))
        # There is one account for the whole server, so what is said about another card in it must not send anybody past this warning.
        several = [row for card in ((name, "", "no tool"), ("P408i-a SR Gen10", "ssacli", "missing"), ("Some RAID", "", "no tool")) for row in self.told(*card)]
        self.replace(d_aquila, "DISKS_KNOWN", {"servers": {"oss01": [{**one, "metric": {**one["metric"], "server": "oss01"}} for one in several]}})
        self.look()
        words = {row["card"]: row["todo"] for row in d_aquila.hidden_disks()}
        self.assertEqual(words, {name: told, "Some RAID": told, "P408i-a SR Gen10": "그 서버에 RAID 컨트롤러의 프로그램(ssacli)을 설치하세요. 몇 분 뒤에 저절로 나옵니다."})

    def test_a_board_that_does_not_let_us_in(self):
        """The account is wrong, or nobody answers at that address. That is what has to be mended: nobody knows yet what this board could tell."""
        for state, word in (("refused", "계정과 비밀번호"), ("silent", "주소와 관리 보드의 네트워크")):
            for tool, why in (("", "no tool"), ("perccli", "missing")):
                text = d_aquila.disk_words.to_see_it("PERC H755 Front", tool, why, state, "/etc/d-aquila/bmc.conf")
                self.assertTrue(word in text and "/etc/d-aquila/bmc.conf" in text and "표시등" not in text, text)
                self.assertEqual("perccli" in text, bool(tool))
                self.assertIsNone(d_aquila.language.KOREAN.search(d_aquila.language.say(text, "en")), text)
        self.assertIn("실행되는지", d_aquila.disk_words.to_see_it("PERC H755 Front", "perccli", "silent", "refused", "x"))

    def test_a_server_with_two_names(self):
        """Its own programs call it otherwise than Slurm does, and the file with the boards has the name of Slurm."""
        self.replace(d_aquila.NAMING, "_hosts", {"hpc": "gpu01"})
        self.replace(d_aquila, "rack_layout", lambda: ([], [], [], {"gpu01": "Big one"}))
        self.assertIn((["Big one", "n1"], "PERC H965i Front"), self.look())
        self.states = {"gpu01": "ok"}
        disks = d_aquila.disks
        box = disks.make_box("gpu01/bmc/0", "bmc", time.time(), [disks.make_bay(0, "ok", model="X", serial="ZZDUMMY0")], disks.shape_of("DELL", "", 1), vendor="DELL", model="", host="gpu01", inside=True)
        self.boards = [box]
        self.assertEqual(self.look(), [(["n3"], "Dell BOSS-N1"), (["n1"], "PERC H965i Front")])
        # What the board says is also seen by the server itself. So it is not the card that the board tells about.
        self.replace(d_aquila, "disks_of_servers", lambda last: [{**box, "id": "hpc/inside", "host": "hpc", "source": "server"}])
        self.assertIn((["Big one"], "PERC H965i Front"), self.look())
        self.assertEqual([row["servers"] for row in d_aquila.hidden_disks("gpu01")], [["Big one"]])
        self.assertEqual((d_aquila.hidden_disks("n2"), d_aquila.hidden_disks("nobody")), ([], []))

    def test_disks_that_say_nothing_any_more(self):
        """They were fine, and then their server fell silent. Nobody may read that all disks are fine."""
        disks = d_aquila.disks
        box = lambda host, *bays: disks.make_box(f"{host}/inside", "server", time.time(), [*bays], disks.shape_of("", "", len(bays)), vendor="", model="", host=host, inside=True)  # noqa: E731
        fine = lambda slot, state="ok", why="": disks.make_bay(slot, state, why, model="X", serial=f"ZZDUMMY{slot}")  # noqa: E731
        old = disks.outdated(box("n1", fine(0), fine(1)), time.time() + 9999, None)
        self.replace(d_aquila, "DISKS_KNOWN", {"servers": {"n1": self.told(), "n2": self.told()}})
        self.replace(d_aquila, "disks_of_servers", lambda last: [old, box("n2", fine(5), fine(6, "unknown", "no word about its health"))])
        self.look()
        self.replace(d_aquila, "targets", lambda: {"targets": []})
        self.replace(d_aquila, "parts_view", lambda wait=None: [])
        check = lambda servers=(): next(({key: row[key] for key in ("state", "count", "missing")} for row in d_aquila.upkeep_checks([*servers], [], {}) if row["id"] == "disks-fine"), None)  # noqa: E731
        short = d_aquila.disks_in_short()
        self.assertEqual((short["count"], short["silent"], "unseen" in short), (4, {"count": 2, "at": ["Login"]}, False), "one that never says how it is does not count")
        self.assertEqual(check(), {"state": "todo", "count": 2, "missing": ["Login"]})
        # That a server is off is told elsewhere, and then nobody has to look after its disks.
        off = [{"name": "n1.example.org", "label": "Login", "on": False, "kind": "watched", "condition": "down"}]
        self.assertEqual((d_aquila.disks_in_short(off)["silent"], check(off)), ({"count": 0, "at": []}, {"state": "ok", "count": 2, "missing": []}))
        # D-aquila itself does not get to look any more, so nobody knows anything of any disk.
        now = d_aquila.DISKS.age()
        self.replace(d_aquila.DISKS, "age", lambda: now + 99999)
        self.replace(d_aquila.DISKS, "is_new", lambda limit: False)
        self.assertEqual((d_aquila.disks_in_short()["unseen"], check()), (True, {"state": "todo", "count": 0, "missing": ["Login", "n2"]}))

    def test_a_tool_that_is_silent(self):
        self.assertEqual(d_aquila.disk_words.to_see_it("P408i-a SR Gen10", "ssacli", "silent", None, "x"), "RAID 컨트롤러의 프로그램(ssacli)이 답하지 않습니다. 그 서버에서 이 프로그램이 실행되는지 확인하세요.")

    def test_the_check_and_the_facts(self):
        self.look()
        check = lambda: next((row for row in d_aquila.upkeep_checks([], [], {}) if row["id"] == "disks-fine"), None)  # noqa: E731
        self.replace(d_aquila, "targets", lambda: {"targets": []})
        self.replace(d_aquila, "parts_view", lambda wait=None: [])
        self.assertEqual({key: check()[key] for key in ("state", "count", "wrong", "missing")}, {"state": "todo", "count": 0, "wrong": [], "missing": ["hpc", "Login", "n3"]})
        self.replace(d_aquila, "DISKS_KNOWN", {"servers": {"n1": self.told()}})  # Somebody installed the tools, and now every server sees its disks.
        self.look()
        self.assertIsNone(check())
        self.assertEqual((d_aquila.hidden_disks(), d_aquila.disks_in_short()["hidden"]), ([], 0))


class BaysThatStayEmpty(WithWatcher):
    """The whole way: an array lists two disks less, and somebody says that this is on purpose."""

    def setUp(self):
        super().setUp()
        self.listed = {0, 1, 2, 3}
        self.replace(d_aquila, "DISKS_KNOWN", {})
        self.replace(d_aquila, "DISKS_SAVED", {"states": ""}) if isinstance(d_aquila.DISKS_SAVED, dict) else None
        self.replace(d_aquila, "DISKS_PATH", self.folder / "disks.json")
        self.replace(d_aquila, "DISKS", d_aquila.InTime(d_aquila.read_disks, None))
        self.replace(d_aquila, "rack_layout", lambda: ([], [], [], {}))
        self.replace(d_aquila, "ARRAYS", mock.Mock(boxes=self.array))
        self.replace(d_aquila, "BOARD_DISKS", mock.Mock(boxes=list))
        self.replace(d_aquila, "ASKED_ARRAYS", mock.Mock())
        self.replace(d_aquila, "ASKED_BOARDS", mock.Mock())
        self.replace(d_aquila, "disks_of_servers", lambda last: [])
        self.now = time.time()

    def array(self):
        disks = d_aquila.disks
        bays = [disks.make_bay(slot, "ok", model="X", serial=f"ZZDUMMY{slot}") if slot in self.listed else disks.make_bay(slot, "empty") for slot in range(4)]
        return [disks.make_box("me5-1/0", "array", self.now, bays, disks.shape_of("DELL", "ME5084", 4), vendor="DELL", model="ME5084")]

    def bays(self, later=0.0):
        self.now += later
        for _ in range(2):  # One look may be under way already.
            d_aquila.DISKS.take(5)
        return [(bay["state"], bay.get("gone", False)) for bay in d_aquila.disks_view()[0]["slots"]]

    def empty(self, *slots, box="me5-1/0"):
        return d_aquila.keep_bays_empty(d_aquila.EmptyBays(box=box, slots=list(slots)), "")

    def test_somebody_took_them_out(self):
        self.assertEqual(self.bays(), [("ok", False)] * 4)
        self.listed = {0, 3}
        self.assertEqual(self.bays(600), [("ok", False), ("failed", True), ("failed", True), ("ok", False)])
        for slots, box in (([0], "me5-1/0"), ([99, -1], "me5-1/0"), ([1], "somewhere else")):
            with self.assertRaises(HTTPException) as refused:
                self.empty(*slots, box=box)
            self.assertEqual(refused.exception.status_code, 409)
        self.assertEqual(self.empty(1, 0), {"slots": [1]})  # The first one is there, so nothing is said about it.
        self.assertEqual(self.bays(), [("ok", False), ("empty", False), ("failed", True), ("ok", False)])
        with self.assertRaises(HTTPException):
            self.empty(1)
        self.listed = {0, 1, 3}
        self.assertEqual(self.bays(60)[1], ("ok", False))
        self.listed = {0, 3}
        self.assertEqual(self.bays(600)[1], ("failed", True))  # A new disk is missed again.


if __name__ == "__main__":
    unittest.main()
