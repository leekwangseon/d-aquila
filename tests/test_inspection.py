"""Checks of the inspection report: every area, and above all that nothing is called fine that nobody could see."""

from __future__ import annotations

import json
import time
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from fastapi.testclient import TestClient

from backend import alerts, d_aquila, devices, inspection, language, ledger, papers, parts, spaces
from backend.inspection import Facts


NOW = 1_800_000_000.0
SEOUL = timezone(timedelta(hours=9))

FINE = {"stopped": [], "missing": []}


def server(name="n1", **more):
    return {"name": name, "label": name, "on": True, "own": False, "virtual": False, "gpu_total": 0, "gpus": 0, "asleep": False, "planned": False, "hottest": None, **more}


def problem(key, title="something", **more):
    return {"key": key, "kind": key.split(":")[0], "urgent": alerts.is_urgent(key), "sure": True, "server": "", "title": title, "detail": "", "since": NOW - 7200, "taken": None, "paused": False, **more}


def disk(state="ok", place="b:1", **more):
    return {"place": place, "box": "b", "name": f"b {place[-1]}", "state": state, "why": "", "server": "n1", "looked": NOW - 60, **more}


def facts(**more):
    """A small cluster of which everything is known, and all is well."""
    return Facts(**{
        "now": NOW, "zone": SEOUL, "looked": 30.0, "problems": [], "servers": [server("n1", own=True), server("n2")], "prometheus": "ok", "slurm": "ok",
        "nodes": [{"name": name, "condition": "idle", "planned": False} for name in ("n1", "n2")], "links": 2, "links_known": 2, "clocks": 2, "inside": {"n1": FINE, "n2": FINE},
        "spaces": [{"name": "/", "percent": 40.0, "silent": False}, {"name": "n2 /", "percent": 71.0, "silent": False}], "spaces_of": {"n1", "n2"}, "storage": [],
        "disks": [disk(), disk(place="b:2", server="n2")], "parts": [{"name": name, "label": name, "count": 10, "old": False, "bad": [], "warn": []} for name in ("n1", "n2")],
        "air": {"n1": 22.0, "n2": 24.0}, "watts": 1234.0, "programs": [{"name": "n1", "up": True, "answered": True}, {"name": "n2", "up": True, "answered": True}],
        "ways": ["mail"], "ways_last": {"mail": {"time": NOW - 999, "ok": True, "detail": ""}}, "ways_sent": {"mail": NOW - 999}, "copies": [{"time": NOW - 3600}], "warranty": [{"label": "n1", "until": "2030-01-01", "days": 900}], **more,
    })


def rows(given):
    return [row for group in inspection.make(given)["groups"] for row in group["rows"]]


def states(given, area):
    return [row["state"] for row in rows(given) if row["id"] == area]


def said(given, area):
    return [text for row in rows(given) if row["id"] == area for text in row["says"]]


class SheetTests(unittest.TestCase):
    def test_memory_errors_and_damaged_connections(self):
        fine = "자꾸 끊기거나 전송 오류가 늘고 있는 연결도 없습니다."
        self.assertNotIn(fine, said(facts(), "links"))
        self.assertIn(fine, said(facts(damage=True), "links"))
        broken = problem("link.down:n1:eno1 errors weak", server="n1")
        self.assertEqual((states(facts(damage=True, problems=[broken]), "links"), fine in said(facts(damage=True, problems=[broken]), "links")), (["warn"], False))
        self.assertIn("서버 2대의 메모리 오류 기록도 확인했습니다.", said(facts(counted=2), "parts"))
        self.assertIn("서버 2대의 메모리 오류 기록에 고장 징후가 없습니다.", said(facts(counted=2, parts=[]), "parts"))
        bad = problem("part.failed:n1:memory errors", server="n1")
        self.assertEqual((states(facts(counted=2, parts=[], problems=[bad]), "parts"), said(facts(counted=2, parts=[], problems=[bad]), "parts")), (["bad"], ["서버 2대의 메모리 오류 기록을 확인했습니다."]))

    def test_a_problem_with_a_part_where_nobody_can_count_the_parts(self):
        """Less memory is seen without any board. And right after a start nobody knows the parts yet."""
        less = problem("part.failed:n1:memory size weak", server="n1", urgent=False)
        silent = [{"name": "n1", "label": "n1", "count": 0, "old": False, "bad": [], "warn": []}]
        for parts in (silent, [], None):
            with self.subTest(parts):
                first, *others = [row for row in rows(facts(parts=parts, problems=[less])) if row["id"] == "parts"]
                self.assertEqual((first["state"], first["says"], [one["title"] for one in first["wrong"]]), ("warn", ["서버 1대의 부품에 문제가 있습니다."], [less["title"]]))
                self.assertEqual([row["state"] for row in others], ["unknown"] if parts != [] else [])

    def test_a_good_day(self):
        made = inspection.make(facts())
        self.assertEqual((made["result"]["state"], made["result"]["unknown"]), ("ok", 0))
        self.assertEqual({row["state"] for row in rows(facts())}, {"ok"})
        self.assertIn("서버 2대가 모두 켜져 있고 응답합니다.", [text for row in rows(facts()) for text in row["says"]])
        self.assertEqual([group["id"] for group in made["groups"]], ["cluster", "storage", "room", "aquila"])

    def test_what_goes_on_inside_the_servers(self):
        found = [problem("service.failed:n1:munge.service", "n1 munge 서비스 멈춤"), problem("storage.down:n2 folder /data", "n2 /data 연결 안 됨"), problem("server.restarted:n2", "n2 저절로 다시 켜짐")]
        given = facts(problems=found, storage=[{"name": "oss01", "state": "ok"}])
        self.assertEqual((states(given, "inside"), states(given, "storage"), states(given, "servers")), (["bad"], ["ok"], ["ok"]))
        self.assertEqual(states(facts(problems=found[2:]), "inside"), ["warn"])
        before = next(row for row in rows(facts(inside={"n1": {"stopped": ["lldpd"], "missing": ["/data"]}, "n2": FINE})) if row["id"] == "inside")
        self.assertEqual((before["state"], before["says"][1:]), ("ok", ["D-aquila가 살펴보기 전부터 멈춰 있던 서비스가 1개 있습니다: n1 lldpd", "D-aquila가 살펴보기 전부터 빠져 있던 폴더가 1개 있습니다: n1 /data"]))
        # A server without the program is not called fine, and neither is one that is off.
        self.assertEqual((states(facts(inside={"n1": FINE}), "inside"), states(facts(inside=None), "inside")), (["ok", "unknown"], ["unknown"]))

    def test_what_was_never_fine_is_told_by_its_name(self):
        """A second power supply that nobody plugged in wakes nobody up. But nobody may sign that it is fine."""
        given = facts()
        given.parts[0]["noted"] = [{"kind": "power", "name": "PSU 1", "why": parts.NO_CURRENT}]
        made = inspection.make(given)
        row = next(row for row in rows(given) if row["id"] == "parts")
        self.assertEqual((row["state"], row["says"]), ("ok", [
            "서버 2대의 부품 20개 가운데 19개가 정상입니다.", "D-aquila가 살펴보기 전부터 전원이 들어오지 않던 전원 장치가 1개 있습니다: n1 PSU 1",
            "전원 코드가 모두 꽂혀 있는지 확인하세요.", "지금은 전원 장치가 하나만 고장 나도 서버가 꺼질 수 있습니다."]))
        self.assertEqual((made["result"]["state"], made["result"]["says"][1:]), ("ok", ["고장은 아니지만 알아 둘 것이 있습니다: 서버 부품"]))
        self.assertEqual(made["book"]["things"], [])  # The next paper must not call it solved, nor new.
        # Beside something that is broken it is told as well.
        given.problems = [problem("part.failed:n2:fan:1", "n2 부품 고장: 1", server="n2")]
        self.assertEqual((states(given, "parts"), said(given, "parts")[:2]), (["bad"], ["서버 2대의 부품 20개를 확인했습니다.", "D-aquila가 살펴보기 전부터 전원이 들어오지 않던 전원 장치가 1개 있습니다: n1 PSU 1"]))
        self.assertEqual(inspection.make(given)["result"]["says"], ["고장 1건이 있습니다.", "고장은 아니지만 알아 둘 것이 있습니다: 서버 부품"])

    def test_every_reason_has_one_sentence(self):
        given = facts()
        note = lambda kind, name, why: {"kind": kind, "name": name, "why": why}  # noqa: E731
        given.parts[0]["noted"] = [note("power", "PSU 1", parts.NO_CURRENT), note("power", "PSU 2", parts.BROKEN), note("intrusion", parts.COVER, parts.OPEN), note("fan", parts.SPARES["fan"], parts.NOT_SPARE)]
        given.parts[0]["unused"] = ["NIC 2", "NIC 3"]
        given.parts[1]["noted"] = [note("power", "PSU 1", parts.NO_CURRENT), note("power", parts.SPARES["power"], parts.NOT_SPARE), note("memory", "DIMM 1", parts.HPE_MEMORY["notauthenticated"]), note("memory", "DIMM 2", parts.HPE_MEMORY["notauthenticated"])]
        found = said(given, "parts")
        self.assertEqual(found[0], "서버 2대의 부품 20개 가운데 14개가 정상입니다.")  # That there is no spare one is no part.
        self.assertEqual([text for text in found if ": " in text], [
            "D-aquila가 살펴보기 전부터 전원이 들어오지 않던 전원 장치가 2개 있습니다: n1 PSU 1, n2 PSU 1", "D-aquila가 살펴보기 전부터 정상이 아니던 전원 장치가 1개 있습니다: n1 PSU 2",
            "예비 전원 장치 없이 돌아가는 서버가 1대 있습니다: n2", "예비 팬 없이 돌아가는 서버가 1대 있습니다: n1", "D-aquila가 살펴보기 전부터 덮개가 열린 것으로 나오던 서버가 1대 있습니다: n1",
            "고장은 아니지만 알아 둘 부품이 2개 있습니다(정품으로 확인되지 않은 메모리): n2 DIMM 1, n2 DIMM 2", "D-aquila가 살펴본 뒤로 연결된 적이 없는 네트워크 포트 2개는 세지 않았습니다: n1 NIC 2, n1 NIC 3"])
        for text in (*found, *inspection.make(given)["result"]["says"]):
            self.assertNotRegex(language.say(text, "en"), language.KOREAN)
        spare = facts()
        spare.parts[0]["noted"] = given.parts[0]["noted"][3:4]
        self.assertEqual(said(spare, "parts")[0], "서버 2대의 부품 20개가 모두 정상입니다.")
        # Whoever goes there with the cords needs all the names.
        many = facts()
        many.parts = [{"name": f"n{number}", "label": f"n{number}", "count": 9, "old": False, "bad": [], "warn": [], "noted": [note("power", "PSU 2", parts.NO_CURRENT)]} for number in range(1, 33)]
        self.assertTrue(said(many, "parts")[1].endswith(" n29 PSU 2, n30 PSU 2 외 2개"), said(many, "parts")[1])
        # A port without a cable is nothing that the top of the paper has to speak of.
        ports = facts()
        ports.parts[0]["unused"] = ["NIC 2"]
        self.assertEqual((said(ports, "parts")[0], len(inspection.make(ports)["result"]["says"])), ("서버 2대의 부품 20개가 모두 정상입니다.", 1))

    def test_a_switch_with_a_power_supply_that_never_worked(self):
        device = {"server": "gear:sw1", "label": "sw1", "kind": "switch", "reach": "ok", "load": None, "wrong": []}
        self.assertEqual(said(facts(gear=[device]), "gear"), ["장비 1대가 모두 답하고 고장이나 정전이 없습니다."])
        given = facts(gear=[{**device, "noted": [{"kind": "supply", "name": "전원 장치 2"}, {"kind": "fan", "name": "팬 3"}]}])
        self.assertEqual((states(given, "gear"), said(given, "gear")), (["ok"], [
            "장비 1대가 모두 답하고 새로 생긴 고장이나 정전이 없습니다.", "D-aquila가 살펴보기 전부터 정상이 아니던 전원 장치가 1개 있습니다: sw1 전원 장치 2", "전원 코드가 모두 꽂혀 있는지 확인하세요.",
            "코드가 꽂혀 있는데도 그러면 전원 장치가 고장 났을 수 있습니다.", "D-aquila가 살펴보기 전부터 정상이 아니던 팬이 1개 있습니다: sw1 팬 3", "팬이 돌고 있는지 확인하세요."]))
        self.assertEqual(inspection.make(given)["result"]["says"][1:], ["고장은 아니지만 알아 둘 것이 있습니다: 스위치와 전원 장치"])
        for text in (*said(given, "gear"), *inspection.make(given)["result"]["says"]):
            self.assertNotRegex(language.say(text, "en"), language.KOREAN)

    def test_what_is_not_there_has_no_line(self):
        there = {row["id"] for row in rows(facts(slurm="none", nodes=[]))}
        self.assertFalse(there & {"slurm", "gpus", "storage"})
        self.assertNotIn("slurm", {row["id"] for row in rows(facts(nodes=[]))})  # It has nothing but login servers.

    def test_nothing_known_is_never_fine(self):
        """Every question went wrong. No area may say that it is fine."""
        empty = Facts(now=NOW, prometheus="away", slurm="away")
        self.assertNotIn("ok", {row["state"] for row in rows(empty)})
        self.assertEqual(inspection.make(empty)["result"]["state"], "unknown")

    def test_two_servers_with_nothing_but_node_exporter(self):
        given = facts(slurm="none", nodes=[], disks=[], parts=[{"name": name, "label": name, "count": 0, "old": False, "bad": [], "warn": []} for name in ("n1", "n2")], air={}, watts=None, warranty=[], undated=2)
        made = inspection.make(given)
        unknown = {row["id"] for row in rows(given) if row["state"] == "unknown"}
        self.assertEqual(unknown, {"disks", "parts", "room", "warranty"})
        self.assertTrue(all(row["needs"] for row in rows(given) if row["state"] == "unknown"))
        # What was never set up is told, but it does not raise the alarm every morning.
        self.assertEqual((made["result"]["state"], made["result"]["unknown"]), ("ok", 4))

    def test_prometheus_away(self):
        """What it told before is not known now. That must not look like a good day."""
        given = facts(
            prometheus="away", programs=None, slurm="none", nodes=[], servers=[server("n1", own=True)], noted=["n2"], spaces=[{"name": "/", "percent": 40.0, "silent": False}], spaces_of=set(),
            links=None, clocks=None, gpus={"n2": 4}, disks=[disk(looked=NOW - 60), disk(place="b:2", server="n2", looked=NOW - 86400)],
        )
        made = inspection.make(given)
        for area in ("links", "clocks", "collecting"):
            self.assertEqual(states(given, area), ["unknown"], area)
        for area in ("servers", "space", "disks"):
            self.assertEqual(states(given, area), ["ok", "unknown"], area)
        self.assertEqual(states(given, "gpus"), ["unknown"])
        self.assertEqual(made["result"]["state"], "unknown")
        self.assertTrue(inspection.short_form(made, "Demo", "ko", SEOUL)[0].startswith("[확인 필요] "))

    def test_a_problem_stands_in_one_line_only(self):
        given = facts(
            servers=[server("n1"), server("n2", on=False), server("n3")], nodes=[{"name": "n1", "condition": "idle", "planned": False}, {"name": "n2", "condition": "down", "planned": False}, {"name": "n3", "condition": "down", "planned": False}],
            problems=[problem("node.down:n2", "n2 꺼짐", server="n2"), problem("node.down:n3", "n3 Slurm", server="n3"), problem("aquila.trouble:channel:mail", "메일"), problem("brand.new:x", "모르는 것")], spaces_of={"n1", "n2", "n3"},
        )
        told = [(row["id"], one["title"]) for row in rows(given) for one in row["wrong"]]
        self.assertEqual(told, [("servers", "n2 꺼짐"), ("slurm", "n3 Slurm"), ("slurm", "작업에 쓸 수 없는 노드 1대"), ("watching", "모르는 것"), ("alarms", "메일")])
        self.assertEqual(inspection.make(given)["result"]["state"], "bad")

    def test_disks_behind_a_raid_controller(self):
        """Nobody would hear of it when one of them breaks. The servers that do not see all their disks say so themselves, and one without any disk has none."""
        row = {"servers": ["n2"], "card": "PERC H965i Front", "why": "…", "todo": "do this"}
        lines = lambda **more: [(one["state"], one["says"], one["needs"]) for one in rows(facts(**more)) if one["id"] == "disks"]  # noqa: E731
        told = ("unknown", ["서버 1대는 디스크가 RAID 컨트롤러(PERC H965i Front) 뒤에 있어서 고장이 있는지 볼 수 없습니다: n2"], "do this")
        self.assertEqual(lines(disks=[disk()], hidden=[row], tells={"n1", "n2"}), [("ok", ["디스크 1개가 모두 정상입니다."], ""), told])
        self.assertEqual(lines(disks=[disk(), disk(place="b:2", server="n2")], hidden=[row], tells={"n2"})[1:], [told])
        self.assertEqual(lines(disks=[disk()], tells={"n2"}), [("ok", ["디스크 1개가 모두 정상입니다."], "")])
        self.assertEqual([says for state, says, _ in lines(disks=[disk()]) if state == "unknown"], [["서버 1대의 디스크에 고장이 있는지 볼 수 없습니다: n2"]])
        self.assertIn("RAID controller (PERC H965i Front)", language.say(told[1][0], "en"))

    def test_a_server_that_is_off_before_any_alarm(self):
        self.assertEqual(states(facts(servers=[server("n1"), server("n2", on=False)]), "servers"), ["bad"])
        self.assertEqual(states(facts(servers=[server("n1"), server("n2", on=False, asleep=True)]), "servers"), ["ok"])
        self.assertEqual(states(facts(servers=[server("n1"), server("n2", on=False, planned=True)]), "servers"), ["ok"])
        self.assertEqual(states(facts(servers=[server("n1"), server("n2", on=None)]), "servers"), ["ok", "unknown"])

    def test_what_has_just_begun_says_so(self):
        """Otherwise a server is broken before the first alarm, only to be watched right after it, and broken again."""
        told = [(row["state"], row["wrong"][0]["new"]) for row in rows(facts(problems=[problem("server.down:n2", server="n2", sure=False)])) if row["wrong"]]
        self.assertEqual(told, [("bad", True)])

    def test_gpus(self):
        eight = server("n1", gpu_total=8, gpus=8, hottest=61.0)
        self.assertEqual(states(facts(servers=[eight]), "gpus"), ["ok"])
        self.assertEqual(states(facts(servers=[eight, server("n2", gpu_total=8)]), "gpus"), ["ok", "unknown"])
        self.assertEqual(states(facts(servers=[eight, server("n2", gpu_total=8, on=False)]), "gpus"), ["ok", "unknown"])
        lost = facts(servers=[server("n1", gpu_total=8, gpus=7)], gpus={"n1": 8}, problems=[problem("gpu.failed:n1", server="n1")])
        self.assertEqual(states(lost, "gpus"), ["bad"])
        # A driver that waits for a restart belongs to the GPUs, and says nothing about a card that nobody sees.
        driver = facts(servers=[server("n1", gpu_total=8, gpus=7)], gpus={"n1": 8}, problems=[problem("gpu.failed:n1 driver weak", server="n1")])
        self.assertEqual((states(driver, "gpus"), "inside" in {row["id"] for row in rows(driver) if row["wrong"]}), (["warn", "unknown"], False))
        thing, group = ({"key": key, "area": "gpus", "of": ["n1"], "group": key.startswith("gpu.failed:*")} for key in ("gpu.failed:n1", "gpu.failed:* driver weak"))
        self.assertFalse(inspection.same_on_several(thing, group))
        self.assertTrue(inspection.same_on_several({**thing, "key": "gpu.failed:n1 driver weak"}, group))

    def test_disks(self):
        self.assertEqual(states(facts(disks=[disk("failed"), disk(place="b:2", server="n2")]), "disks"), ["bad"])
        told = facts(disks=[disk("warn"), disk(place="b:2", server="n2")], problems=[problem("disk.failed:b:1 weak")])
        self.assertEqual([row["count"] for row in rows(told) if row["id"] == "disks"], [1])
        self.assertEqual(states(facts(disks=[disk("unknown"), disk(place="b:2", server="n2")]), "disks"), ["ok", "unknown"])
        self.assertEqual(states(facts(disks=[disk("unknown", looked=NOW - 9000), disk(place="b:2", server="n2")]), "disks"), ["ok", "unknown"])

    def test_pools_that_nobody_checks(self):
        """That is no fault, only a line. The end of an alarm about a pool is told by the alarm, and not by its disks, which are all well."""
        line, = [row for row in rows(facts(disks=[disk(), disk(place="b:2", server="n2")], unchecked=["n10 md0 / raid1", "n2 tank"])) if row["id"] == "disks"]
        self.assertEqual((line["state"], line["says"][1:]), ("ok", ["60일 넘게 데이터를 검사하지 않은 디스크 그룹이 2개 있습니다: n2 tank, n10 md0 / raid1. 검사하지 않으면 데이터가 나빠져도 알 수 없습니다."]))
        told = facts(disks=[disk(), disk(place="b:2", server="n2")], problems=[problem("disk.failed:n1:zfs tank damaged", server="n1"), problem("disk.failed:n1:md md0 mended weak", server="n1")])
        self.assertEqual([(row["state"], row["count"]) for row in rows(told) if row["id"] == "disks"], [("bad", 2)])
        # Volumes of a RAID card or of a storage system are no disks. The pool on them is there all the same.
        lines = [row for row in rows(facts(disks=[], tells={"n1", "n2"}, unchecked=["n2 tank"])) if row["id"] == "disks"]
        self.assertEqual([(row["state"], row["lost"], row["needs"]) for row in lines], [("unknown", False, "RAID와 ZFS의 정기 검사를 켜 두세요.")])
        self.assertIn("디스크 그룹이 1개 있습니다: n2 tank.", lines[0]["says"][0])

    def test_an_ssd_that_is_nearly_worn_out(self):
        """It has an alarm of its own, so that the next sign of the same disk is news."""
        worn = lambda alone: disk("warn", why="93%", nearly_worn="alone" if alone else "too")  # noqa: E731
        its, other = problem("disk.failed:b:1 worn weak"), problem("disk.failed:b:1 weak")
        for disks, problems, count in (([worn(True)], [], 1), ([worn(True)], [its], 1), ([worn(False)], [its], 2), ([worn(False)], [its, other], 2)):
            line, = [row for row in rows(facts(disks=[*disks, disk(place="b:2", server="n2")], problems=problems)) if row["id"] == "disks"]
            self.assertEqual((line["state"], line["count"]), ("warn", count), problems)
        self.assertEqual(since(kept(disks=[worn(True)]), disks=[worn(True)], problems=[its]), {"still": ["something"]})
        self.assertEqual(since(kept(disks=[worn(True)], problems=[its]), disks=[disk()]), {"solved": ["something"]})
        self.assertEqual(since(kept(disks=[worn(True)], problems=[its]), disks=[disk("unknown")]), {"unsure": ["something"]})

    def test_a_driver_where_nobody_sees_the_gpus(self):
        """The server itself tells of its driver, and needs no exporter for GPUs to say that it is right again."""
        for key, about in (("gpu.failed:n2 driver weak", {"server": "n2"}), ("gpu.failed:* driver weak", {"servers": ["n1", "n2"]})):
            last = kept(problems=[problem(key, **about)], drivers={"n1", "n2"})
            self.assertEqual(since(last, drivers={"n1", "n2"}), {"solved": ["something"]}, key)
            self.assertEqual(since(last, drivers={"n1"}), {"unsure": ["something"]}, key)
            told, again = inspection.since_last(last, book(drivers={"n1"}))
            self.assertEqual([thing["key"] for thing in again["things"]], [inspection.thing_key(key)])
        # That says nothing about the cards.
        last = kept(problems=[problem("gpu.failed:n2", server="n2")], drivers={"n1", "n2"})
        self.assertEqual(since(last, drivers={"n1", "n2"}), {"unsure": ["something"]})

    def test_space(self):
        full = [{"name": "/scratch", "percent": 97.0, "silent": False}, {"name": "/home", "percent": None, "silent": True}]
        self.assertEqual(states(facts(spaces=full), "space"), ["warn", "unknown"])

    def test_a_storage_with_a_limit_of_its_own(self):
        full = [{"name": "/scratch", "percent": 94.0, "silent": False}, {"name": "n2 /var", "place": "n2:/var", "percent": 99.0, "silent": False}]
        about = lambda spaces, **places: next(row for row in rows(facts(spaces=spaces, limits=alerts.Limits(places=places))) if row["id"] == "space")  # noqa: E731
        self.assertEqual([row["title"] for row in about(full)["wrong"]], ["/scratch 94% 사용", "n2 /var 99% 사용"])
        told = about(full, **{"/scratch": 95, "n2:/var": 0})
        self.assertEqual((told["state"], told["says"]), ("ok", ["저장 공간 1곳에 모두 여유가 있습니다.", "가장 많이 찬 곳: /scratch 94%", "얼마나 찼는지 알리지 않기로 한 저장 공간이 1곳 있습니다: n2 /var"]))
        told = about(full[1:], **{"n2:/var": 0})  # Nobody looked at any other one.
        self.assertEqual((told["state"], told["says"]), ("unknown", ["얼마나 찼는지 알리지 않기로 한 저장 공간이 1곳 있습니다: n2 /var"]))

    def test_nobody_hears_of_an_alarm(self):
        self.assertEqual(states(facts(ways=[]), "alarms"), ["warn"])
        self.assertEqual(states(facts(ways_last={}, ways_sent={}), "alarms"), ["unknown"])
        self.assertEqual(states(facts(ways_last={"mail": {"time": NOW, "ok": False, "detail": "no"}}), "alarms"), ["warn"])

    def test_an_alarm_that_only_some_got(self):
        """Nobody writes that it did not go out when one of several addresses was refused, and a way that is really broken comes first."""
        some, none = {"time": NOW - 60, "ok": False, "partly": True, "detail": "gone@example.com"}, {"time": NOW - 90, "ok": False, "detail": "no"}
        for ways, title, last in (({"mail": some}, "마지막 알림이 일부에게만 나감", True), ({"mail": some, "slack": none}, "마지막 알림이 나가지 않음", True), ({"slack": none}, "마지막 알림이 나가지 않음", False)):
            row = next(row for row in rows(facts(ways=list(ways), ways_last=ways, ways_sent={name: NOW - 60 for name in ways if name == "mail"})) if row["id"] == "alarms")
            self.assertEqual([one["title"] for one in row["wrong"]], [title])
            self.assertEqual("마지막으로 보낸 시각" in json.dumps(row, ensure_ascii=False), last)

    def test_when_each_way_worked_for_the_last_time(self):
        """Also when D-aquila was started again since then. A way that nobody has used for long comes first."""
        said = lambda **more: next(row for row in rows(facts(ways_last={}, **more)) if row["id"] == "alarms")  # noqa: E731
        one = said()
        self.assertEqual((one["state"], one["says"]), ("ok", ["알림을 보내는 방법 1가지가 켜져 있습니다.", "마지막으로 보낸 시각: 2027-01-15 16:43"]))
        several = said(ways=["mail", "teams", "slack"], ways_sent={"mail": NOW - 999, "slack": NOW - 12 * 86400, "telegram": NOW})
        self.assertEqual([text.partition(":")[0] for text in several["says"][1:]], ["Slack 알림을 마지막으로 보낸 시각", "메일 알림을 마지막으로 보낸 시각", "아직 알림을 보낸 기록이 없는 방법"])
        self.assertTrue(several["says"][-1].endswith(": Teams"))

    def test_a_kind_of_which_nobody_hears(self):
        said = lambda **more: next(row for row in rows(facts(**more)) if row["id"] == "alarms")  # noqa: E731
        choice = said(unheard=["노드 점검 상태", "장비 보증이 곧 끝남"])
        self.assertEqual((choice["state"], choice["says"][-1]), ("ok", "아무에게도 알리지 않는 장애 종류: 노드 점검 상태 · 장비 보증이 곧 끝남"))
        bad = said(unheard=["노드 꺼짐", "노드 점검 상태"], lost=["노드 꺼짐"], ways=["way:storage1"], ways_named={"way:storage1": "'Kim'"}, ways_sent={"way:storage1": NOW})
        self.assertEqual((bad["state"], [(row["title"], row["detail"]) for row in bad["wrong"]]), ("warn", [("급한 장애인데 아무에게도 알리지 않는 종류가 있음", "노드 꺼짐")]))
        self.assertEqual(language.say(choice["says"][-1], "en"), "Kinds of problems of which nobody hears: Node drained · A warranty ends soon")

    def test_a_copy_that_is_old(self):
        self.assertEqual(states(facts(copies=[{"time": NOW - 5 * 86400}]), "copies"), ["warn"])
        self.assertEqual(states(facts(copies=[]), "copies"), ["unknown"])

    def test_what_was_bought_together_is_one_line(self):
        ended = [{"label": f"n{number}", "until": "2026-01-01", "days": -5} for number in range(1, 5)]
        self.assertEqual([(one["title"], one["detail"]) for row in rows(facts(warranty=ended)) for one in row["wrong"]], [("보증이 끝남: 2026-01-01", "n1, n2, n3, n4")])

    def test_right_after_the_start_nobody_is_sent_to_check_a_program(self):
        early = facts(looked=None, links=None, clocks=None)
        self.assertEqual({row["needs"] for row in rows(early) if row["state"] == "unknown"}, {inspection.IN_A_MOMENT})

    def test_the_watching_that_stands_still(self):
        for looked in (None, 4000.0):
            self.assertEqual(inspection.make(facts(looked=looked))["result"]["state"], "unknown")

    def test_a_strange_value_costs_one_area_only(self):
        with self.assertLogs("uvicorn.error", "ERROR"):
            made = rows(facts(warranty=[{"label": "n1", "until": "x", "days": None}]))
        self.assertEqual([row["state"] for row in made if row["id"] == "warranty"], ["unknown"])
        self.assertEqual({row["state"] for row in made if row["id"] != "warranty"}, {"ok"})

    def test_a_long_list_is_cut_but_counted(self):
        many = facts(warranty=[{"label": f"n{number}", "until": f"{number}", "days": -5} for number in range(300)])
        row = next(row for row in rows(many) if row["id"] == "warranty")
        self.assertEqual((len(row["wrong"]), row["count"], inspection.make(many)["result"]["warn"]), (inspection.MOST_WRONG, 300, 300))


def book(**more):
    return inspection.make(facts(**more))["book"]


def kept(last=None, **more):
    """The part of a paper that the next inspection needs."""
    return {"number": last["number"] + 1 if last else 1, "time": NOW, **inspection.since_last(last, book(**more))[1]}


def since(last, ends=(), **more):
    """The titles of what became of the things of that paper."""
    told = inspection.since_last(last, book(**more), ends)[0]
    return {name: [row["title"] for row in told[name]["rows"]] for name in ("new", "solved", "still", "unsure") if told[name]["count"]}


class SinceTheLastPaperTests(unittest.TestCase):
    def test_what_is_still_wrong_is_as_before(self):
        """The words of a row tell how full a disk is, how many days are left and how many others have the same. Its name must not."""
        full = lambda percent: [{"name": "/data", "percent": percent, "silent": False}]  # noqa: E731
        parts = lambda *bad: [{"name": "n1", "label": "n1", "count": 10, "old": False, "bad": [("fan", name) for name in bad], "warn": []}]  # noqa: E731
        ends = lambda days: [{"label": name, "until": "2027-02-01", "days": days} for name in ("n1", "n2")]  # noqa: E731
        cases = {
            "a full disk": ({"spaces": full(91.0)}, {"spaces": full(97.0)}),
            "a full disk, and then the alarm of it": ({"spaces": full(91.0)}, {"spaces": full(97.0), "problems": [problem("disk.full:/data severe")]}),
            "a part": ({"parts": parts("Fan 1")}, {"parts": parts("Fan 1"), "problems": [problem("part.failed:n1:fan:Fan 1", server="n1")]}),
            "a disk that gets worse": ({"disks": [disk("warn")]}, {"disks": [disk("failed")], "problems": [problem("disk.failed:b:1")]}),
            "a warranty": ({"warranty": ends(20)}, {"warranty": ends(-3)}),
            "a server that is off": ({"servers": [server("n1"), server("n2", on=False)]}, {"servers": [server("n1"), server("n2", on=False)], "problems": [problem("node.down:n2", server="n2")]}),
            "a server that is off, by another name": ({"problems": [problem("server.down:192.0.2.2", server="n2.cluster")]}, {"problems": [problem("node.down:n2", server="n2")]}),
            "a node": ({"nodes": [{"name": "n2", "condition": "down", "planned": False}]}, {"problems": [problem("node.drain:n2", server="n2")]}),
            "a service": ({"services": [{"id": "ab12", "name": "Wiki", "state": "bad"}]}, {"services": [{"id": "ab12", "name": "Wiki", "state": "bad"}], "problems": [problem("service.down:ab12 weak")]}),
            "a switch": ({"gear": [{"server": "gear:sw1", "label": "sw1", "kind": "switch", "reach": "ok", "wrong": [("팬 2 고장", "bad", "gear.failed:sw1:fan:2")]}]}, {"gear": [], "problems": [problem("gear.failed:sw1:fan:2", server="gear:sw1")]}),
            "nobody hears of it": ({"ways": []}, {"ways": []}),
            "an old copy": ({"copies": [{"time": NOW - 5 * 86400}]}, {"copies": [{"time": NOW - 9 * 86400}], "problems": [problem("aquila.trouble:copy")]}),
        }
        for name, (then, now) in cases.items():
            for first, second in ((then, now), (now, then)):
                with self.subTest(name):
                    told = since(kept(**first), **second)
                    self.assertEqual({key: len(titles) for key, titles in told.items()}, {"still": 1}, told)

    def test_what_is_new_and_what_is_solved(self):
        last = kept(disks=[disk("failed"), disk(place="b:2")])
        self.assertEqual(since(last, disks=[disk(), disk("failed", place="b:2")]), {"new": ["b 2 디스크 고장"], "solved": ["b 1 디스크 고장"]})
        self.assertEqual(since(last, disks=[disk("empty"), disk(place="b:2")]), {"solved": ["b 1 디스크 고장"]})
        self.assertEqual(since(kept()), {})

    def test_what_cannot_be_seen_is_never_solved(self):
        broken = problem("part.failed:n2:fan:Fan 1", "n2 부품 고장: Fan 1", server="n2")
        full = [{"name": "n2 /", "place": "n2:/", "percent": 95.0, "silent": False}]
        mute = [{"name": name, "label": name, "count": count, "old": not count, "bad": [], "warn": []} for name, count in (("n1", 10), ("n2", 0))]
        cases = {
            "its board is silent": ({"problems": [broken]}, {"parts": mute}),
            "nobody read the parts": ({"problems": [broken]}, {"parts": None}),
            "the disk is not measured": ({"spaces": full}, {"spaces": [{"name": "/", "percent": 4.0, "silent": False}], "spaces_of": {"n1"}}),
            "the disk is silent": ({"disks": [disk("failed")]}, {"disks": [disk(looked=NOW - 86400)]}),
            "the disk has no state": ({"disks": [disk("failed")]}, {"disks": [disk("unknown")]}),
            "the node is in maintenance": ({"nodes": [{"name": "n2", "condition": "down", "planned": False}]}, {"nodes": [{"name": "n2", "condition": "down", "planned": True}]}),
            "Slurm is away": ({"problems": [problem("node.drain:n2", server="n2")]}, {"slurm": "away", "nodes": []}),
            "a cable": ({"problems": [problem("link.down:n2:ib0", server="n2")]}, {"measured": {"n1"}}),
            "a cable that damages things": ({"problems": [problem("link.down:n2:eno1 errors weak", server="n2")]}, {"measured": {"n1", "n2"}}),
            "a stopped service": ({"problems": [problem("service.failed:n2:cron.service", server="n2")]}, {"inside": {"n1": FINE}}),
            "the watching stands still": ({"disks": [disk("failed")]}, {"looked": 9999.0}),
            "a switch": ({"problems": [problem("gear.failed:sw1:fan:2", server="gear:sw1")]}, {"gear": [{"server": "gear:sw1", "label": "sw1", "kind": "switch", "reach": "silent", "wrong": []}]}),
        }
        for name, (then, now) in cases.items():
            with self.subTest(name):
                last = kept(**then)
                self.assertEqual(list(since(last, **now)), ["unsure"])
                # The next paper still knows of it, and the one after that.
                self.assertEqual(list(since(kept(last, **now), **then)), ["still"])

    def test_an_alarm_that_ended_without_anything_being_mended(self):
        """A cable that is missing for a week and a memory that stays smaller are accepted, and somebody takes a service off the list. The alarm is over then, and the thing is as it was."""
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        alarms, record = alerts.ProblemBook(Path(folder.name) / "book.json"), ledger.Ledger(Path(folder.name) / "ledger.sqlite3", SEOUL)
        self.addCleanup(record.close)
        links, up, down = devices.remembered(()), devices.Port(True, 25e9, False), devices.Port(False, 0, False)
        look = lambda now, port: alarms.update(devices.judge_links({"n1": {"mlx5_0/1": port, "mlx5_1/1": port}}, ["n1"], {True: True, False: True}, links, now), now)  # noqa: E731
        look(NOW, up)
        for minute in range(1, 10):
            look(NOW + 60 * minute, down)
        last = {**kept(problems=alarms.now(NOW + 600)), "time": NOW + 600}
        self.assertEqual(len(last["things"]), 2)
        over = NOW + 60 + devices.ACCEPT_AFTER
        links["link"]["n1:mlx5_1/1"], links["link-less"]["n1:mlx5_1/1"] = (0.0,), (over,)  # The other one was plugged in again.
        alarms.update(devices.judge_links({"n1": {"mlx5_0/1": down, "mlx5_1/1": up}}, ["n1"], {True: True, False: True}, links, over), over)
        self.assertEqual((alarms.now(over), sorted(row["how"] for row in alarms.history(at_once=True) if "how" in row)), ([], ["gone"]))
        alarms.update(alerts.Findings(), over + alerts.END_AFTER_UNSTEADY)
        record.keep_troubles(alarms.history(), over + alerts.END_AFTER_UNSTEADY)
        ends = record.ends(last["time"])
        self.assertEqual(sorted((place, how) for _, place, _, _, how in ends), [("n1:mlx5_0/1", "gone"), ("n1:mlx5_1/1", "")])
        told, more = inspection.since_last(last, book(measured={"n1", "n2"}), ends)
        self.assertEqual([[row["title"] for row in told[name]["rows"]] for name in ("solved", "unsure")], [["n1 InfiniBand 연결 끊김 (mlx5_1)"], ["n1 InfiniBand 연결 끊김 (mlx5_0)"]])
        self.assertTrue(told["unsure"]["rows"][0]["dropped"])
        self.assertEqual(more["things"], [])  # It is told once. Nobody will ever see it again.

    def test_what_only_the_alarm_knew(self):
        full = [{"name": "/home", "place": f"{spaces.SHARE}nas01:/home", "percent": 95.0, "silent": False}]
        cases = {
            "a smaller memory": problem("part.failed:n1:memory size weak", server="n1"), "a service that nobody watches any more": problem("service.failed:n1:cron.service", server="n1"),
            "disks that fell together": problem("disk.failed:b:together"), "a pool": problem("disk.failed:n1:tank pool", server="n1"), "a share": problem(f"storage.down:{spaces.SHARE}nas01:/home"),
            "a full share": problem(f"disk.full:{spaces.SHARE}nas01:/home"), "a folder that is read-only": problem("storage.down:n2:/data readonly", server="n2"),
            "a folder with too many files": problem("disk.full:n2:/data files weak", server="n2"), "one disk of many": problem("disk.full:/scratch OST"), "an exporter": problem("target.down:n1:9100", server="n1"),
        }
        # A server with disks that nobody can look at is there on most clusters, and a storage with servers of its own on many.
        dark, lustre = {"servers": [server("n1", own=True), server("n2"), server("n3")], "counted": 2}, {"storage": [{"name": "oss1", "state": "ok"}]}
        for name, given in cases.items():
            for around in (dark, {**dark, **lustre}):
                with self.subTest(name, lustre="storage" in around):
                    last, end = kept(problems=[given], **around), (given["kind"], given["key"].partition(":")[2], given["server"], NOW + 60)
                    self.assertEqual(list(since(last, **around, problems=[given])), ["still"])
                    self.assertEqual(list(since(last, [(*end, "")], **around)), ["solved"])
                    for how in ("gone", "unknown"):
                        told, more = inspection.since_last(last, book(**around), [(*end, how)])
                        self.assertEqual((told["solved"]["count"], told["unsure"]["count"], more["things"]), (0, 1, []))
                    # It came back after that, and then it was mended.
                    self.assertEqual(list(since(last, [(*end[:3], NOW + 90, ""), (*end, "gone")], **around)), ["solved"])
        shared = {"spaces": full}
        self.assertEqual(list(since(kept(**shared, problems=[cases["a full share"]]), **shared)), ["still"])
        self.assertEqual(len(kept(**shared, problems=[cases["a full share"]])["things"]), 1)

    def test_what_has_no_name_does_not_go_on_for_ever(self):
        """Without a word about its end, for example after the ledger was lost. While the watching stands still nobody can say that the alarm is over."""
        last, dark = kept(problems=[problem("disk.failed:n1:tank pool", server="n1")]), {"servers": [server("n1", own=True), server("n3")]}
        self.assertEqual(list(since(last, **dark)), ["unsure"])
        self.assertEqual(kept(last, **dark)["things"], [])
        still = kept(last, **dark, looked=9999.0)
        self.assertEqual(len(still["things"]), 1)
        # Its end is known only to the paper that was made while the watching stood still.
        ends = [("disk.failed", "n1:tank pool", "n1", NOW, "")]
        later = {**still, **inspection.since_last(last, book(**dark, looked=9999.0), ends)[1]}
        self.assertEqual(list(since(later, **dark)), ["solved"])

    def test_two_parts_with_the_same_name(self):
        """The alarm of a hot processor and that of a broken one are two, although both are called CPU 1."""
        bad = [{"name": "n1", "label": "n1", "count": 10, "old": False, "bad": [("cpu", "CPU 1")], "warn": [("heat", "CPU 1")]}]
        alarms = [problem("part.failed:n1:cpu:CPU 1", server="n1"), problem("part.failed:n1:heat:CPU 1 weak", server="n1")]
        self.assertEqual({key: len(rows) for key, rows in since(kept(parts=bad), parts=bad, problems=alarms).items()}, {"still": 2})

    def test_storage_units_that_nobody_has_heard(self):
        says = lambda **more: [" ".join(row["says"]) for row in rows(facts(**more)) if row["id"] == "disks" and row["state"] == "unknown"]  # noqa: E731
        self.assertEqual(says(arrays={"me5-1": "refused", "me5-2": "silent", "me5-3": "silent", "me5-4": ""}), [
            "저장소 장비 1대의 디스크를 처음 읽는 중입니다: me5-4", "저장소 장비 2대의 디스크를 읽지 못했습니다: me5-2, me5-3", "저장소 장비 1대가 로그인을 거절해 디스크를 읽지 못했습니다: me5-1"])
        self.assertEqual((says(asking=True), len(says(arrays_locked=True))), ([inspection.ASKING], 1))
        # D-aquila was started again, and the unit has not answered since. Its disks are on no list, and not forgotten either.
        last = kept(disks=[disk("failed", place="me5-1/0:3")])
        for now in ({"arrays": {"me5-1": "silent"}}, {"boards": {"me5-1": ""}}, {"asking": True}):
            self.assertEqual((list(since(last, **now)), len(kept(last, **now)["things"])), (["unsure"], 1), now)
        self.assertEqual(kept(last)["things"], [])

    def test_how_often_it_was_there(self):
        wrong = {"disks": [disk("failed")]}
        third = kept(kept(kept(**wrong), **wrong), **wrong)
        told = inspection.since_last(third, book(**wrong))[0]
        self.assertEqual((told["number"], told["still"]["rows"][0]["times"], told["still"]["rows"][0]["worse"]), (3, 4, False))
        self.assertTrue(inspection.since_last(kept(disks=[disk("warn")]), book(**wrong))[0]["still"]["rows"][0]["worse"])

    def test_one_alarm_for_many_servers(self):
        """While many have the same at once, one alarm speaks of all of them."""
        alone = problem("service.failed:n1:cron.service", server="n1")
        many = problem("service.failed:*1:cron.service", servers=["n1", "n2", "n3"])
        self.assertIn("still", since(kept(problems=[alone]), problems=[many]))
        self.assertNotIn("solved", since(kept(problems=[alone]), problems=[many]))
        # The others were mended, and this one was not. It is no new trouble.
        self.assertNotIn("new", since(kept(problems=[many]), problems=[alone]))

    def test_what_nobody_watches_any_more_is_forgotten(self):
        last = kept(disks=[disk("failed"), disk(place="b:2")])
        gone = {"disks": [disk(place="b:2")]}
        self.assertEqual(list(since(last, **gone)), ["unsure"])
        self.assertEqual(since(kept(last, **gone), **gone), {})
        # But only while the list of the disks can be read.
        self.assertEqual(list(since(kept(last, disks=None), **gone)), ["unsure"])

    def test_a_storage_that_nobody_wants_to_hear_of_is_not_solved(self):
        full, quiet = [{"name": "/data", "percent": 97.0, "silent": False}], {"limits": alerts.Limits(places={"/data": 0})}
        last = kept(spaces=full)
        self.assertEqual(since(last, spaces=full, **quiet), {"unsure": ["/data 97% 사용"]})
        self.assertEqual(since(kept(last, spaces=full, **quiet), spaces=full, **quiet), {})  # Told once.
        self.assertEqual(since(last, spaces=full, limits=alerts.Limits(places={"/data": 98})), {"solved": ["/data 97% 사용"]})

    def test_a_server_that_started_again_is_not_solved(self):
        self.assertEqual(since(kept(problems=[problem("server.restarted:n1", server="n1")])), {})

    def test_more_than_a_line_can_hold(self):
        many = [disk("failed", place=f"b:{number}") for number in range(40)]
        told = inspection.since_last(kept(disks=many), book(disks=many[1:]))[0]
        self.assertEqual((told["still"]["count"], len(told["still"]["rows"]), told["unsure"]["count"]), (39, inspection.MOST_CHANGES, 1))

    def test_what_was_not_seen_the_last_time_may_be_old(self):
        told = inspection.since_last(kept(disks=None), book(disks=[disk("failed")]))[0]
        self.assertTrue(told["new"]["rows"][0]["unseen"])
        self.assertFalse(inspection.since_last(kept(), book(disks=[disk("failed")]))[0]["new"]["rows"][0]["unseen"])

    def test_it_can_be_written_down(self):
        last = kept(problems=[problem("part.failed:n2:fan:Fan 1", server="n2")])
        self.assertEqual(json.loads(json.dumps(last)), last)


class PastTests(unittest.TestCase):
    def test_what_broke_and_what_was_mended(self):
        begin = NOW - 86400
        troubles = [
            {"title": "a", "reason": "", "since": begin - 500, "ended": begin + 500}, {"title": "b", "reason": "", "since": begin + 100, "ended": None}, {"title": "c", "reason": "", "since": begin + 200, "ended": begin + 900},
        ]
        disks = [{"name": "box", "slot": 3, "what": "replaced", "time": begin + 5}, {"name": "box", "slot": 4, "what": "failed", "time": begin + 5}]
        past = inspection.past(troubles, disks, begin, NOW, 0, begin)
        self.assertEqual(past["says"], ["새로 생긴 장애 2건, 끝난 장애 2건, 아직 이어지는 장애 1건입니다."])
        self.assertEqual(([row["title"] for row in past["rows"]], [row["title"] for row in past["disks"]], past["whole"]), (["b", "c", "a"], ["box 3: 디스크를 바꿈"], True))

    def test_the_hour_that_is_just_over_is_written_down_a_little_later(self):
        """The mail of eight o'clock is made in the first seconds after eight."""
        full = int(NOW // 3600) * 3600
        history = mock.Mock(hours=lambda begin, end: [(when, {}) for when in range(int(begin), full - 3600, 3600)])
        with mock.patch.multiple(d_aquila, HISTORY=history, LEDGER=mock.Mock(disks=lambda begin, end: [])), mock.patch.object(d_aquila.report, "troubles", return_value={"rows": []}):
            for later, off in ((1, False), (100, False), (200, True)):
                says = " ".join(d_aquila.inspection_past(1, full + later)["says"])
                self.assertEqual("꺼져 있어서" in says, off, later)

    def test_each_mail_goes_on_where_the_last_one_ended(self):
        """A month has 31 days, a mail can be late or never go out, and a day on which the clocks go back has 25 hours. What happened then has to be in one of the mails."""
        berlin, eight = ZoneInfo("Europe/Berlin"), lambda zone, *day: datetime(*day, 8, tzinfo=zone).timestamp()
        for when, begin, now, zone, since, *went in (
            ("month", date(2026, 12, 1), eight(SEOUL, 2027, 1, 1), SEOUL, eight(SEOUL, 2026, 12, 1)),
            ("month", date(2027, 2, 1), eight(SEOUL, 2027, 3, 1), SEOUL, eight(SEOUL, 2027, 1, 30)),
            ("day", date(2026, 12, 31), eight(SEOUL, 2027, 1, 1) + 7 * 3600, SEOUL, eight(SEOUL, 2026, 12, 31)),
            ("day", date(2026, 12, 31), eight(SEOUL, 2027, 1, 1), SEOUL, eight(SEOUL, 2026, 12, 31)),
            ("week", date(2027, 10, 25), eight(berlin, 2027, 11, 1), berlin, eight(berlin, 2027, 10, 25)),
            ("day", date(2026, 12, 31), eight(SEOUL, 2027, 1, 1), SEOUL, eight(SEOUL, 2026, 12, 29), eight(SEOUL, 2026, 12, 29)),
            ("day", date(2026, 12, 31), eight(SEOUL, 2027, 1, 1), SEOUL, eight(SEOUL, 2026, 12, 31), eight(SEOUL, 2026, 12, 31) + 60),
        ):
            here = {"SERVER_ZONE": zone, "INSPECTED": {}, "HISTORY": mock.Mock(hours=lambda begin, end: []), "LEDGER": mock.Mock(disks=lambda begin, end: [], read=lambda *_: [], fact=dict(zip(["report_until:check"], went)).get), "inspection_facts": lambda: facts(now=now)}  # noqa: B023
            with (
                mock.patch.multiple(d_aquila, **here), mock.patch.object(d_aquila.time, "time", lambda: now), mock.patch.object(d_aquila.report, "troubles", return_value={"rows": []}) as troubles,  # noqa: B023
                mock.patch.object(d_aquila.messages, "mail_ready", return_value=True), mock.patch.object(d_aquila.messages, "send_mail"),
            ):
                d_aquila.send_report("check", when, begin, begin, ["a@example.com"], "ko")
            self.assertEqual(troubles.call_args.args[1:], (since, now, now), (when, begin))

    def test_a_time_in_which_nobody_watched(self):
        begin = NOW - 86400
        self.assertIn("5시간", inspection.past([], [], begin, NOW, 5, begin)["says"][1])
        for known in (None, NOW - 3600):
            past = inspection.past([], [], begin, NOW, 0, known)
            self.assertEqual((past["whole"], len(past["says"])), (False, 2))


class MailTests(unittest.TestCase):
    def test_the_subject_tells_the_result(self):
        subject, text = inspection.short_form(inspection.make(facts()), "Demo", "ko", SEOUL)
        self.assertEqual(subject, "[정상] Demo 점검 보고서 2027-01-15")
        self.assertIn("서버 2대가 모두", text)
        subject, text = inspection.short_form(inspection.make(facts(copies=[])), "Demo", "ko", SEOUL)
        self.assertEqual(subject, "[정상] Demo 점검 보고서 2027-01-15 (확인 못 함 1)")

    def test_what_changed_since_the_last_paper(self):
        given = {"disks": [disk("failed", place=f"b:{number}") for number in range(6)]}
        made = inspection.make(facts(**given))
        since = inspection.since_last(kept(problems=[problem("room.hot:room", "서버실이 너무 더움 (31°C)")]), made.pop("book"))[0]
        for reader, words in (("ko", ["새로 생긴 문제 6건, 해결된 문제 1건, 그대로인 문제 0건, 지금 확인하지 못한 문제 0건입니다.", "- [해결] 서버실이 너무 더움 (31°C)", "- [새로 생김] 이 밖에 +2"]), ("en", [])):
            lines = inspection.short_form({**made, "since": since}, "Demo", reader, SEOUL)[1].splitlines()
            self.assertEqual([word for word in words if word not in lines], [])
            if reader == "en":
                self.assertEqual([line for line in lines if language.KOREAN.search(line)], [])

    def test_what_was_never_set_up_is_short(self):
        """The same nine things every morning. What was lost says what to do."""
        _, text = inspection.short_form(inspection.make(facts(air={}, looked=9000.0)), "Demo", "ko", SEOUL)
        self.assertNotIn("BMC", text)
        self.assertIn("- 서버실 온도와 전력: 서버실의 온도를 볼 수 없습니다.", text)
        self.assertIn("D-aquila를 다시 켜고", text)

    def test_names_at_the_end_do_not_run_into_the_next_sentence(self):
        _, text = inspection.short_form(inspection.make(facts(inside={"n1": {"stopped": ["lldpd"], "missing": ["/data"]}, "n2": FINE})), "Demo", "ko", SEOUL)
        self.assertRegex(text, r"1개 있습니다: n1 lldpd\. D-aquila가 .* 1개 있습니다: n1 /data\n")

    def test_english(self):
        begin = NOW - 86400
        given = facts(problems=[problem("server.down:n2", "n2 서버 응답 없음", server="n2")], copies=[], undated=3, disks=[], ways=[], air={}, spaces=[{"name": "/x", "percent": 99.0, "silent": False}, {"name": "/y", "percent": None, "silent": True}])
        made = inspection.make(given) | {"past": inspection.past([{"title": "n2 서버 응답 없음", "reason": "", "since": begin + 5, "ended": None}], [], begin, NOW, 3, begin)}
        subject, text = inspection.short_form(made, "Demo", "en", SEOUL)
        self.assertTrue(subject.startswith("[Needs a look] Demo inspection"), subject)
        self.assertEqual([line for line in text.splitlines() if language.KOREAN.search(line)], [])


class AddressTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        book = ledger.Ledger(Path(folder.name) / "ledger.sqlite3", SEOUL)
        self.addCleanup(book.close)
        self.past = []
        roles = {"root": "admin", "op": "operator", "alice": "user"}
        for name, value in {"LEDGER": book, "INSPECTED": {}, "DRAFTS": papers.Drafts(), "audit": lambda *_: None, "session_user": lambda cookie: cookie, "user_role": lambda user: roles.get(user, "user")}.items():
            patch = mock.patch.object(d_aquila, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        patch = mock.patch.object(d_aquila.WATCHER.problems, "history", lambda at_once=False: self.past)
        patch.start()
        self.addCleanup(patch.stop)
        self.client = TestClient(d_aquila.app)

    def ask(self, user="op", query="days=1"):
        return self.client.get(f"/api/inspection?{query}", headers={"Cookie": f"{d_aquila.SESSION_COOKIE}={user}"})

    def test_who_may_see_it(self):
        with mock.patch.object(d_aquila, "inspection_facts", lambda: facts(now=time.time())):
            self.assertEqual([self.ask(user).status_code for user in ("root", "op", "alice")], [200, 200, 403])
            self.assertEqual(self.ask(query="days=5").status_code, 422)
            self.assertEqual(self.ask().json()["result"]["state"], "ok")

    def keep(self, made, user="op", **typed):
        return self.client.post("/api/papers/check", json={"id": made["id"], "typed": typed}, headers={"Cookie": f"{d_aquila.SESSION_COOKIE}={user}"})

    def paper(self, path, user="op"):
        return self.client.get(f"/api/papers/{path}", headers={"Cookie": f"{d_aquila.SESSION_COOKIE}={user}"})

    def test_papers_are_kept(self):
        wrong = {"disks": [disk("failed")]}
        with mock.patch.object(d_aquila, "inspection_facts", lambda: facts(now=time.time(), **wrong)):
            first = self.ask(query="days=last").json()
            self.assertEqual((first["days"], first["since"], "book" in first, "things" in first), (1, None, False, False))  # There is no last one yet.
            self.assertEqual([self.keep(first, user).status_code for user in ("alice", "nobody")], [403, 403])
            self.assertEqual(self.keep(first, by="Kim", remark=" All seen. ").json(), {"number": 1})
            self.assertEqual(self.keep(first, by="Kim", remark="All seen.").json(), {"number": 1})  # Pressed twice.
            self.assertEqual(self.keep(first, by="Lee").status_code, 409)
            wrong["disks"] = [disk()]
            second = self.ask(query="days=last").json()
            self.assertEqual((second["days"], second["since"]["number"], second["since"]["solved"]["count"]), ("last", 1, 1))
            self.assertAlmostEqual(second["past"]["begin"], first["time"], delta=0.01)
            self.assertEqual(self.keep(second).json(), {"number": 2})
        rows = self.paper("check").json()["rows"]
        self.assertEqual([(row["number"], row["by"], row["person"], row["state"]) for row in rows], [(2, "op", "", "ok"), (1, "op", "Kim", "bad")])
        paper = self.paper("check/1").json()
        self.assertEqual((paper["typed"]["remark"], paper["groups"], paper["result"], "things" in paper), ("All seen.", first["groups"], first["result"], False))
        self.assertEqual([self.paper(path, user).status_code for path, user in (("check/3", "op"), ("check/0", "op"), ("other", "op"), ("check/1", "alice"), ("check", "alice"))], [404, 422, 422, 403, 403])

    def test_an_alarm_that_ended_a_minute_ago(self):
        """It is over on the screens, and not in the ledger yet."""
        now, wrong = time.time(), {"problems": [problem("link.down:n1:ib0", "n1 ib0", server="n1")], "measured": {"n1"}}
        with mock.patch.object(d_aquila, "inspection_facts", lambda: facts(now=time.time(), **wrong)):
            self.assertEqual(self.keep(self.ask().json()).json(), {"number": 1})
            wrong["problems"] = []
            self.past = [{"kind": "link.down", "place": "n1:ib0", "server": "n1", "since": now - 9999, "ended": now + 1, "how": "gone"}, {"kind": "link.down", "place": "n1:ib1", "server": "n1", "since": now, "ended": None}]
            told = self.ask().json()["since"]
        self.assertEqual((told["solved"]["count"], [(row["title"], row["dropped"]) for row in told["unsure"]["rows"]]), (0, [("n1 ib0", True)]))

    def test_only_who_may_keep_it_gets_a_draft(self):
        """Everybody who looks at it would push out the draft that somebody is filling in."""
        roles = {"root": "admin", "op": "operator", "guest": "viewer"}
        with mock.patch.object(d_aquila, "inspection_facts", lambda: facts(now=time.time())), mock.patch.object(d_aquila, "has_permission", lambda user, what: roles.get(user) in {"admin", "operator"} or what == "ops.view" and user == "guest"), \
                mock.patch.object(d_aquila, "require_permission", lambda *_: None):
            made = self.ask().json()
            for _ in range(3 * max(papers.Drafts.MOST.values())):
                d_aquila.INSPECTED.clear()
                self.assertEqual(d_aquila.inspect(1)["id"], "")  # Such as for a mail.
            self.assertEqual(self.keep(made).json(), {"number": 1})

    def test_what_cannot_be_kept(self):
        with mock.patch.object(d_aquila, "inspection_facts", lambda: facts(now=time.time())):
            made = self.ask().json()
            self.assertEqual(self.keep({"id": "made up"}).status_code, 400)
            with mock.patch.object(d_aquila.LEDGER, "write", return_value=None):
                self.assertEqual(self.keep(made).status_code, 503)
            self.assertEqual(self.keep(made).status_code, 200)

    def test_on_a_server_where_nothing_answers(self):
        """The real gathering, with every question going wrong."""
        def broken(*_args, **_more):
            raise HTTPException(status_code=503, detail="no")

        def strange(*_args, **_more):
            raise ValueError("strange")

        with mock.patch.multiple(d_aquila, prometheus=broken, run_command=broken, upkeep_servers=strange, every_disk=strange, disks_view=strange, parts_view=strange, storage_view=strange, alarms_in_use=strange):
            answer = self.ask(query="days=7&fresh=true")
        self.assertEqual(answer.status_code, 200, answer.text)
        made = answer.json()
        self.assertEqual(made["result"]["state"] in {"unknown", "warn", "bad"}, True)
        told = {row["id"]: row["state"] for group in made["groups"] for row in group["rows"]}
        for area in ("servers", "space", "storage", "disks", "parts", "alarms"):
            self.assertEqual(told.get(area), "unknown", area)


if __name__ == "__main__":
    unittest.main()
