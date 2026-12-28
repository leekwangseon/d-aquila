"""Checks of the paper about what was handed over: what stands in it, when it can be kept, and what is different since then."""

from __future__ import annotations

import base64
import json
import math
import threading
import time
import unittest
import zipfile
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from fastapi import HTTPException
from fastapi.testclient import TestClient

from backend import d_aquila, disks, handover, hardware, inspection, language, ledger, papers, power
from tests.test_inspection import SEOUL, facts


PICTURE = "data:image/png;base64," + base64.b64encode(b"\x89PNG\r\n\x1a\n small").decode()


def machine(name="n1", serial="SN-0001", **more):
    return {"server": name, "label": name, "kind": "slurm", "vendor": "Maker", "model": "M1", "virtual": False, "tag": "", "serial": serial, "until": "", "place": "", "cores": 64, "memory_gb": 512, "gpus": 0, "gpu_model": "", "os": "Linux 1", "kernel": "6", "bios": "1", "bmc": "2", **more}


def part(name, serial="", kind="memory", **more):
    return kind, {"name": name, "level": "ok", "model": "P1", "maker": "Maker", "serial": serial, **more}


def board(name, *its, reach="ok", old=False):
    found = {}
    for kind, one in its:
        found.setdefault(kind, []).append(one)
    return {"name": name, "label": name, "reach": reach, "old": old, "parts": found}


def bay(slot, serial="", state="ok", **more):
    return {"slot": slot, "state": state, "size": 4e12, "model": "D1" if serial else "", "serial": serial, "why": "", **more}


def box(name, *bays, host=None):
    return {"id": name, "name": name, "host": name if host is None else host, "slots": [*bays]}


def switch(name="sw1", serial="SW-0001", reach="ok"):
    return {"id": f"gear:{name}", "label": name, "kind": "switch", "maker": "Maker", "model": "S1", "serial": serial, "firmware": "9", "reach": reach}


SERVERS = [machine("n1", "SN-0001"), machine("n2", "SN-0002")]
PARTS = [board(name, part("DIMM 1", f"{name}-MEM-1"), part("DIMM 2", f"{name}-MEM-2"), part("PSU 1", f"{name}-PSU-1", "power")) for name in ("n1", "n2")]
BOXES = [box(name, bay(0, f"{name}-DISK-0"), bay(1, f"{name}-DISK-1"), bay(2, state="empty")) for name in ("n1", "n2")]


def paper(servers=SERVERS, parts=PARTS, boxes=BOXES, gear=(), on=None, given=None, **more):
    made = inspection.make(given or facts())
    return handover.draft(made, made.pop("book"), {"servers": servers, "others": []}, on or {row["server"]: True for row in servers}, [*gear], parts, boxes, **more)


def told(kept, now, **more):
    found = handover.compare(json.loads(json.dumps(kept)), now, **more)
    return [(row["what"], row["name"], row["where"], " ".join(filter(None, (row["before"], row.get("was")))), row["after"]) for row in found["rows"]], {row["why"]: row["names"] for row in found["unseen"]}, found


class DraftTests(unittest.TestCase):
    def test_what_stands_in_it(self):
        made = paper(gear=[switch()])
        self.assertEqual(made["sums"], {"servers": 2, "boxes": 0, "gear": 1, "parts": 6, "disks": 4})
        self.assertEqual([(row["label"], row["serial"], row["parts"], row["disks"]) for row in made["servers"]], [("n1", "SN-0001", 3, 2), ("n2", "SN-0002", 3, 2)])
        self.assertEqual((made["waits"], made["todo"], made["unseen"], made["result"]["state"]), ([], [], [], "ok"))
        self.assertEqual({"parts", "disks"} & set(handover.shown(made)), set())

    def test_the_disks_of_a_shelf_are_counted_once(self):
        """A shelf with a line of its own has them there. Where it has none they belong to its server."""
        shelf = {**box("shelf:1", bay(0, "S-0"), bay(1, "S-1"), bay(2, "S-2")), "name": "n1 X84", "host": "n1"}
        listed = {**machine("shelf:1", "", kind=hardware.BOX), "label": "n1 X84"}
        for servers, wanted in (([*SERVERS, listed], [2, 2, 3]), (SERVERS, [5, 2])):
            made = paper(servers=servers, boxes=[*BOXES, shelf])
            self.assertEqual(([row["disks"] for row in made["servers"]], made["sums"]["disks"]), (wanted, 7))

    def test_it_waits_for_the_parts_and_the_disks(self):
        early = paper(parts=None, boxes=None, looked=False)
        self.assertEqual((len(early["waits"]), early["sums"]["parts"], early["sums"]["disks"]), (3, None, None))  # Not known is not none.
        self.assertEqual(paper(parts=[PARTS[0], board("n2", reach="first")])["waits"], ["서버 1대의 부품을 처음 읽는 중입니다: n2"])
        self.assertEqual(paper(parts=[], boxes=[])["waits"], [])  # Nobody can see any. That does not get better by waiting.

    def test_it_waits_for_storage_units_and_boards_but_not_for_ever(self):
        """One that is asked for the first time answers in a moment. One that is away or refuses the account may do so for weeks, and stands in the paper by its name."""
        whole = lambda **more: paper(given=facts(**more), **more)  # noqa: E731
        self.assertEqual(whole(arrays={"me5-1": ""}, boards={"n2": "", "n1": "silent"}, asking=True)["waits"], ["저장소 장비 1대의 디스크를 처음 읽는 중입니다: me5-1", "서버 1대의 관리 보드에서 디스크를 처음 읽는 중입니다: n2"])
        self.assertEqual(whole(asking=True)["waits"], [inspection.ASKING])
        made = whole(arrays={"me5-1": "silent", "me5-2": "refused", "me5-3": "without"}, boards={"n1": "without", "n2": "refused"})
        self.assertEqual(made["waits"], [])
        self.assertEqual([row["says"].rpartition(": ")[2] for row in made["unseen"]], ["me5-1", "me5-2", "me5-3"])

    def test_what_nobody_can_read_now_is_not_in_it(self):
        """What an old answer said is not what somebody saw on that day."""
        made = paper(servers=[machine("n1", "To Be Filled By O.E.M."), SERVERS[1]], parts=[PARTS[0], {**PARTS[1], "reach": "silent", "old": True}], boxes=[BOXES[0], box("n2", bay(0, "n2-DISK-0", "unknown", silent=True), bay(1, state="unknown"))])
        self.assertEqual((made["sums"]["parts"], made["sums"]["disks"], made["servers"][0]["serial"]), (3, 2, ""))
        self.assertEqual([row["says"] for row in made["unseen"]], ["서버와 장비 1대는 일련번호를 알 수 없습니다: n1", "서버 1대는 부품의 일련번호를 알 수 없습니다: n2", "디스크 1개는 일련번호나 상태를 지금 알 수 없습니다: n2"])

    def test_a_virtual_server_has_no_numbers_to_miss(self):
        made = paper(servers=[machine("n1", ""), machine("vm1", "", virtual=True)], parts=[PARTS[0], board("vm1", reach="virtual")], boxes=[BOXES[0]])
        self.assertEqual([row["says"] for row in made["unseen"]], ["서버와 장비 1대는 일련번호를 알 수 없습니다: n1"])

    def test_what_is_left_to_do(self):
        from tests.test_inspection import disk, problem
        given = facts(disks=[disk("failed", why="bad sectors")], problems=[problem("part.failed:n1:fan:1 weak", "n1 부품 이상 징후: 1", server="n1"), problem("server.restarted:n2", server="n2")], parts=None)
        made = paper(given=given, different=["n2"], open_login=True)
        self.assertEqual([(row["title"], row["state"]) for row in made["todo"]], [("b 1 디스크 고장", "bad"), ("n1 부품 이상 징후: 1", "warn"), ("서버들의 버전을 맞추세요.", "warn"), ("D-aquila의 로그인이 암호화되지 않습니다.", "warn")])
        self.assertEqual(made["todo"][0]["detail"], "bad sectors")
        self.assertIn("서버 부품", [row["area"] for row in made["unseen"]])

    def test_a_cord_that_nobody_plugged_in_is_left_to_do(self):
        """It is no trouble and no alarm speaks of it. But whoever takes the machines over has to know."""
        from backend import parts as hardware_parts
        given = facts()
        given.parts[0]["noted"] = [{"kind": "power", "name": "PSU 1", "why": hardware_parts.NO_CURRENT}, {"kind": "power", "name": hardware_parts.SPARES["power"], "why": hardware_parts.NOT_SPARE}]
        made = paper(given=given)
        self.assertEqual(made["todo"], [{"title": "전원 코드가 모두 꽂혀 있는지 확인하세요.", "detail": "D-aquila가 살펴보기 전부터 전원이 들어오지 않던 전원 장치가 1개 있습니다: n1 PSU 1", "state": "warn", "area": "서버 부품"}])
        self.assertEqual((made["result"]["state"], made["result"]["says"][1]), ("ok", "고장은 아니지만 알아 둘 것이 있습니다: 서버 부품"))
        for text in made["todo"][0].values():
            self.assertNotRegex(language.say(text, "en"), language.KOREAN)

    def test_a_picture_for_the_head(self):
        self.assertTrue(handover.is_a_picture(PICTURE))
        for wrong in ("https://example.com/logo.png", "data:image/svg+xml;base64,PHN2Zz4=", "data:image/png;base64,PHN2Zz4=", "data:image/png;base64,!", PICTURE + '" onerror="x'):
            self.assertFalse(handover.is_a_picture(wrong), wrong)


class DifferenceTests(unittest.TestCase):
    def test_nothing_is_different(self):
        rows, unseen, found = told(paper(gear=[switch()]), paper(gear=[switch()]))
        self.assertEqual((rows, unseen, found["compared"]), ([], {}, {"servers": 2, "gear": 1, "parts": 6, "disks": 4}))
        self.assertEqual(found["says"], ["서버와 장비 3대, 부품 6개, 디스크 4개를 비교했습니다.", "비교한 것 가운데 달라진 것은 없습니다."])

    def test_parts_that_were_exchanged(self):
        now = paper(
            parts=[board("n1", part("DIMM 1", "NEW-MEM-1"), part("DIMM 2", "n1-MEM-2"), part("DIMM 3", "NEW-MEM-3"), part("PSU 1", "n1-PSU-1", "power")), board("n2", part("DIMM 1", "n2-MEM-1"), part("PSU 1", "n2-PSU-1", "power"))],
            boxes=[box("n1", bay(0, "n1-DISK-0"), bay(1, "NEW-DISK-1")), box("n2", bay(0, "n2-DISK-0"), bay(1, state="empty"), bay(2, "n1-DISK-1"))])
        rows, unseen, found = told(paper(), now, events=[{"serial": "NEW-DISK-1", "time": 5.0, "what": "replaced"}, {"serial": "new-disk-1", "time": 9.0, "what": "replaced"}, {"serial": "NEW-DISK-1", "time": 11.0, "what": "failed"}, {"serial": "n1-DISK-1", "time": 12.0, "what": "replaced"}])
        self.assertEqual((sorted(rows), unseen), ([
            ("added", "1", "n1", "", "NEW-DISK-1"), ("added", "DIMM 3", "n1", "", "NEW-MEM-3"), ("changed", "DIMM 1", "n1", "N1-MEM-1", "NEW-MEM-1"),
            ("gone", "1", "n2", "N2-DISK-1", ""), ("gone", "DIMM 2", "n2", "N2-MEM-2", ""), ("moved", "2", "n2", "n1 1", "N1-DISK-1"),
        ], {}))
        self.assertEqual([row["time"] for row in found["rows"] if row["after"] == "NEW-DISK-1"], [9.0])
        self.assertEqual({row["time"] for row in found["rows"] if row["after"] != "NEW-DISK-1"}, {None})  # Nobody wrote down when the others came, or moved.

    def test_what_cannot_be_seen_now_is_not_called_the_same(self):
        now = paper(
            on={"n1": True, "n2": False}, parts=[PARTS[0], {**PARTS[1], "reach": "silent", "old": True}],
            boxes=[box("n1", bay(0, "n1-DISK-0"), bay(1, "n1-DISK-1", "unknown", silent=True))], gear=[switch(reach="silent")])
        rows, unseen, found = told(paper(gear=[switch()]), now)
        self.assertEqual(rows, [])
        self.assertEqual(unseen, {
            "지금 꺼져 있거나 답하지 않습니다.": "n2, sw1", "지금은 부품이나 디스크를 읽을 수 없습니다.": "n2", "지금은 일련번호를 알려 주지 않는 부품이나 디스크가 있습니다.": "n1"})
        self.assertEqual(found["says"][-1], "확인하지 못한 것이 있어서, 나머지가 모두 그대로라고 할 수는 없습니다.")
        self.assertEqual(found["compared"], {"servers": 1, "gear": 0, "parts": 3, "disks": 1})

    def test_what_nobody_saw_on_that_day(self):
        then = paper(servers=[machine("n1", ""), SERVERS[1]], parts=[PARTS[0], board("n2", reach="none")], boxes=[box("n1", bay(0, state="unknown", model="D1"), bay(1, "n1-DISK-1"))])
        rows, unseen, found = told(then, paper())
        self.assertEqual((rows, list(unseen.values())), ([], ["n1", "n1, n2"]))
        self.assertEqual(found["compared"], {"servers": 1, "gear": 0, "parts": 3, "disks": 1})

    def test_a_kind_of_parts_that_has_no_numbers_any_more(self):
        """Another program or a new firmware of the board may read them in another way. That is no theft of all memory."""
        fewer = board("n1", part("DIMM 1"), part("DIMM 2"), part("PSU 1", "n1-PSU-1", "power"))
        without = board("n1", part("PSU 1", "n1-PSU-1", "power"))
        for one in (fewer, without):
            rows, unseen, _ = told(paper(), paper(parts=[one, PARTS[1]]))
            self.assertEqual((rows, list(unseen.values())), ([], ["n1"]))
            rows, unseen, _ = told(paper(parts=[one, PARTS[1]]), paper())
            self.assertEqual((rows, list(unseen.values())), ([], ["n1"]))

    def test_all_numbers_at_once(self):
        many = lambda word: [box("n1", *(bay(slot, f"{word}-DISK-{slot}") for slot in range(6)))]  # noqa: E731
        rows, unseen, _ = told(paper(boxes=many("OLD")), paper(boxes=many("NEW")))
        self.assertEqual((rows, len(unseen)), ([], 1))
        self.assertIn("한꺼번에", next(iter(unseen)))

    def test_servers(self):
        now = paper(servers=[machine("login", "SN-0001"), machine("n3", "SN-0003", model="M2")], parts=[{**PARTS[0], "name": "login", "label": "login"}, board("n3", part("DIMM 1", "n3-MEM-1"))], boxes=[{**BOXES[0], "id": "login", "name": "login", "host": "login"}, box("n3", bay(0, "n3-DISK-0"))])
        rows, unseen, found = told(paper(), now)
        self.assertEqual((rows, unseen), ([("renamed", "n1", "", "n1", "login"), ("left", "n2", "", "SN-0002", ""), ("new", "n3", "", "", "SN-0003")], {}))
        self.assertEqual(found["compared"], {"servers": 1, "gear": 0, "parts": 3, "disks": 2})
        # Until just now it was there, or nobody can say who is there.
        for more in ({"away": ["n2"]}, {"blind": True}):
            rows, unseen, _ = told(paper(), now, **more)
            self.assertEqual(([row[0] for row in rows], unseen), (["renamed", "new"], {"지금은 보이지 않는 서버입니다.": "n2"}))
        rows, _, _ = told(paper(), paper(servers=[machine("n1", "OTHER-01"), SERVERS[1]]))
        self.assertEqual(rows, [("serial", "n1", "", "SN-0001", "OTHER-01")])

    def test_a_part_of_a_server_that_is_away_turns_up_elsewhere(self):
        now = paper(servers=[SERVERS[0]], parts=[board("n1", *[part("DIMM 1", "n1-MEM-1"), part("DIMM 2", "n1-MEM-2"), part("DIMM 3", "n2-MEM-1"), part("PSU 1", "n1-PSU-1", "power")])], boxes=[BOXES[0]])
        self.assertEqual(told(paper(), now)[0], [("left", "n2", "", "SN-0002", ""), ("moved", "DIMM 3", "n1", "n2 DIMM 1", "N2-MEM-1")])

    def test_a_large_cluster_does_not_take_long(self):
        names = [f"n{number:03}" for number in range(500)]
        whole = lambda word: paper(servers=[machine(name, f"SN-{name}") for name in names], parts=[board(name, *(part(f"DIMM {slot}", f"{word if slot == 3 else 'OLD'}-{name}-{slot}") for slot in range(24))) for name in names], boxes=[box(name, *(bay(slot, f"DISK-{name}-{slot}") for slot in range(12))) for name in names])  # noqa: E731
        kept, now = whole("OLD"), whole("NEW")
        began = time.process_time()
        found = handover.compare(kept, now)
        self.assertLess(time.process_time() - began, 5)
        self.assertEqual((len(found["rows"]), {row["what"] for row in found["rows"]}), (500, {"changed"}))


class ExcelTests(unittest.TestCase):
    def test_everything_is_in_the_file(self):
        made = {**paper(gear=[switch()]), "number": 3, "place": "Demo", "cover": {"customer": "", "company": ""}, "typed": {"day": "2027-01-15", "giver": "Kim", "taker": "Lee", "remark": "", "logo": ""}}
        for reader in ("ko", "en"):
            with zipfile.ZipFile(BytesIO(handover.excel(made, reader, SEOUL))) as archive:
                text = "".join(archive.read(name).decode() for name in archive.namelist())
            self.assertEqual([word for word in ("SN-0002", "N1-MEM-2", "N2-DISK-1", "SW-0001", "Kim") if word not in text], [])
            if reader == "en":
                self.assertIsNone(language.KOREAN.search(text), language.KOREAN.findall(text)[:20])


class AddressTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.book = ledger.Ledger(Path(folder.name) / "ledger.sqlite3", SEOUL)
        self.addCleanup(self.book.close)
        self.looks = {"paper": paper(), "away": set(), "blind": False}
        roles = {"root": "admin", "op": "operator", "alice": "user"}
        here = {"LEDGER": self.book, "DRAFTS": papers.Drafts(), "HANDED": {}, "audit": lambda *_: None, "session_user": lambda cookie: cookie, "user_role": lambda user: roles.get(user, "user"), "look_for_a_handover": lambda: self.looks}
        patch = mock.patch.multiple(d_aquila, **here)
        patch.start()
        self.addCleanup(patch.stop)
        self.client = TestClient(d_aquila.app)

    def ask(self, path, user="op", **body):
        cookie = {"Cookie": f"{d_aquila.SESSION_COOKIE}={user}"}
        return self.client.post(path, json=body, headers=cookie) if body else self.client.get(path, headers=cookie)

    def keep(self, made, user="root", **typed):
        return self.ask("/api/papers/handover", user, id=made["id"], typed={"day": "2027-01-15", **typed})

    def test_from_the_draft_to_the_comparison(self):
        self.assertEqual([self.ask("/api/handover", user).json()["id"] for user in ("op", "op")], ["", ""])  # Whoever may not keep it needs no draft.
        made = self.ask("/api/handover", "root").json()
        self.assertEqual((made["waits"], len(made["servers"]), "parts" in made), ([], 2, False))
        self.assertEqual([self.keep(made, user).status_code for user in ("alice", "op")], [403, 403])
        self.assertEqual([self.keep(made, **typed).status_code for typed in ({"logo": "https://example.com/x.png"}, {"day": "soon"})], [400, 422])
        self.assertEqual([self.keep(made, giver="Kim", logo=PICTURE).json() for _ in range(2)], [{"number": 1}] * 2)
        self.assertEqual(self.keep(made, giver="Lee").status_code, 409)
        kept = self.ask("/api/papers/handover/1").json()
        self.assertEqual((kept["typed"]["giver"], kept["typed"]["logo"], kept["number"], kept["servers"], "disks" in kept), ("Kim", PICTURE, 1, made["servers"], False))
        self.assertEqual([(row["number"], row["day"], row["servers"]) for row in self.ask("/api/papers/handover").json()["rows"]], [(1, "2027-01-15", 2)])
        file = self.ask("/api/papers/handover/1/excel")
        self.assertEqual((file.status_code, file.content[:2], "D-aquila-handover-1.xlsx" in file.headers["content-disposition"]), (200, b"PK", True))
        # A disk was exchanged since, and the ledger knows when.
        self.looks = {**self.looks, "paper": paper(boxes=[box("n1", bay(0, "NEW-DISK-0"), bay(1, "n1-DISK-1")), BOXES[1]])}
        d_aquila.HANDED.clear()
        when = kept["time"] + 60
        with mock.patch.object(self.book, "disks", return_value=[{"serial": "NEW-DISK-0", "time": when, "what": "replaced"}]):
            found = self.ask("/api/papers/handover/1/changes").json()
        self.assertEqual([(row["what"], row["before"], row["after"], row["time"]) for row in found["rows"]], [("changed", "N1-DISK-0", "NEW-DISK-0", when)])
        self.assertEqual([self.ask(f"/api/papers/handover/{path}", user).status_code for path, user in (("2/changes", "op"), ("2/excel", "op"), ("1/changes", "alice"), ("1/excel", "alice"), ("1", "alice"))], [404, 404, 403, 403, 403])
        self.assertEqual(self.ask("/api/handover", "alice").status_code, 403)

    def test_it_is_refused_while_the_parts_are_not_known(self):
        self.looks = {**self.looks, "paper": paper(parts=None)}
        answer = self.keep(self.ask("/api/handover", "root").json())
        self.assertEqual(answer.status_code, 409)
        self.assertIn("아직 다 읽지 못해서", answer.json()["detail"])
        self.assertEqual(self.ask("/api/papers/handover").json()["rows"], [])

    def test_the_real_gathering(self):
        """On a machine without any cluster around it."""
        def broken(*_args, **_more):
            raise HTTPException(status_code=503, detail="no")

        with mock.patch.multiple(d_aquila, look_for_a_handover=REAL_LOOK, prometheus=broken, run_command=broken):
            made = self.ask("/api/handover")
        self.assertEqual(made.status_code, 200, made.text)
        self.assertGreater(len(made.json()["waits"]), 0)
        # A shelf or an array stands on the same list as the servers, and is neither on nor off.
        shelf, own = {**hardware.NO_SERVER, "name": "box:1", "called": "n1 X84", "label": "n1 X84", "vendor": "", "model": "X84", "units": 5, "units_from": ""}, d_aquila.upkeep_servers
        d_aquila.HANDED.clear()
        with mock.patch.multiple(d_aquila, look_for_a_handover=REAL_LOOK, prometheus=broken, run_command=broken, upkeep_servers=lambda: [*own(), shelf]):
            made = self.ask("/api/handover")
        self.assertEqual((made.status_code, made.json()["sums"]["boxes"]), (200, 1))


class Units(disks.Sources):
    """Storage units: one answers, once it is let go, and the other one does not take the account."""

    PAUSES, GOOD_FOR, LONGEST = {"ok": 60.0, "silent": 60.0, "refused": 60.0, "without": 60.0}, 60.0, 5.0

    def __init__(self) -> None:
        super().__init__(mock.Mock())
        self.go = threading.Event()

    def _read(self, known, until):
        self.go.wait(20)
        if known.board.server == "me5-2":
            raise disks.Refused
        return [disks.make_box(f"{known.board.server}/0", "array", time.time(), [disks.make_bay(0, "ok", serial="S1")], disks.shape_of("", "", 1), vendor="", model="")]


class WhomNobodyHasHeard(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.units, none = Units(), Units()
        self.addCleanup(self.units.go.set)
        rows = lambda: [power.Board(name, "192.0.2.1", "monitor", "x", "") for name in ("me5-1", "me5-2")]  # noqa: E731
        patch = mock.patch.multiple(
            d_aquila, ARRAYS=self.units, BOARD_DISKS=none, ASKED_ARRAYS=d_aquila.asker(self.units, "/nowhere", disks.arrays_in, rows), ASKED_BOARDS=d_aquila.asker(none, "/nowhere", disks.arrays_in),
            READ_WITHOUT={}, DISKS_KNOWN={}, DISKS_HIDDEN={"servers": {}}, DISKS_PATH=Path(folder.name) / "disks.json", disks_of_servers=lambda last: [])
        patch.start()
        self.addCleanup(patch.stop)

    def missing(self):
        without = d_aquila.READ_WITHOUT["disks"]
        return without["asking"], d_aquila.unheard_in(self.units, without["arrays"])

    def test_from_the_start_on(self):
        d_aquila.ASKED_ARRAYS.take(0)
        until = time.monotonic() + 5
        while not self.units.unheard() and time.monotonic() < until:
            time.sleep(0.01)
        self.assertEqual((d_aquila.read_disks(), self.missing()), ([], (True, {"me5-1": "", "me5-2": ""})))
        self.units.go.set()
        d_aquila.ASKED_ARRAYS.take(5)
        self.assertEqual(self.missing(), (True, {"me5-1": "", "me5-2": "refused"}))  # The first one answered after the list was made, so its disks stand only on the next one.
        self.assertEqual((len(d_aquila.read_disks()), self.missing()), (1, (False, {"me5-2": "refused"})))

    def test_where_there_are_none(self):
        """Nothing is waited for, not even in the first moment."""
        asked = d_aquila.asker(self.units, "/nowhere", disks.arrays_in)
        with mock.patch.multiple(d_aquila, ASKED_ARRAYS=asked, disks_of_servers=lambda last: asked.take(5) and []), mock.patch.object(d_aquila.ASKED_BOARDS, "_told", 0.0):
            self.assertEqual(asked.age(), math.inf)
            d_aquila.read_disks()
            self.assertEqual(self.missing(), (False, {}))

    def test_two_parts_with_the_same_name(self):
        one = lambda level: {"name": "CPU 1", "level": level}  # noqa: E731
        server = {"name": "n1", "label": "n1", "reach": "ok", "old": False, "parts": {"cpu": [one("ok")], "heat": [one("bad"), {**one("warn"), "quiet": True}]}}
        with mock.patch.object(d_aquila, "parts_view", lambda: [server]):
            row, = d_aquila.parts_to_inspect()
        self.assertEqual((row["count"], row["bad"], row["warn"]), (3, [("heat", "CPU 1")], []))


REAL_LOOK = d_aquila.look_for_a_handover


if __name__ == "__main__":
    unittest.main()
