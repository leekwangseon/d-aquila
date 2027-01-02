"""Checks what counts as trouble with GPUs, the air of the room, cables and clocks, and above all what does not. No server and no Prometheus needed."""

import math
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi import HTTPException  # noqa: E402

from backend import alerts, d_aquila, devices, language  # noqa: E402

NOW, DAY = 1_790_000_000.0, 86400
FAST, SLOW = 25e9, 1.25e10  # 200 and 100 Gb/s


def keys(found):
    return sorted(problem.key for problem in found.bad)


def gpu_rows(server="gpu01", count=8, xid=None, broken=(), instance=None, **labels):
    """What the DCGM exporter says. xid: number of the card -> its last error."""
    rows = []
    for number in range(count):
        about = {"instance": instance or f"{server}:9400", "Hostname": server, "gpu": str(number), "UUID": f"GPU-{server}-{number}", "modelName": "NVIDIA H200", **labels}
        rows += [{"metric": {"__name__": f"DCGM_FI_DEV_{name}", **about}, "value": value} for name, value in (("GPU_TEMP", 50.0), ("XID_ERRORS", float((xid or {}).get(number, 0))), ("ROW_REMAP_FAILURE", float(number in broken)))]
    return rows


class Case(unittest.TestCase):
    def setUp(self):
        self.memory = devices.remembered(())

    def gpus(self, rows, now=NOW, blind=(), started=None, known=()):
        return devices.judge_gpus(devices.gpus_of(rows, lambda labels: labels["Hostname"]), blind, started or {}, known, self.memory, now)


class MemoryTests(unittest.TestCase):
    def test_what_was_usual_survives_a_restart(self):
        seen = {"up:gpu01:9100", "slurm", "gpus:gpu01:8", "gpus-less:gpu01:7:1790000000", "xid:gpu01:GPU-1:79:1790000000", "link:gpu01:mlx5_0/1:25000000000", "link:fe80::1:eno1:125000000"}
        memory = devices.remembered(seen)
        self.assertEqual((memory["gpus"], memory["link"]["gpu01:mlx5_0/1"], memory["link"]["fe80::1:eno1"]), ({"gpu01": (8,)}, (FAST,), (125e6,)))
        self.assertEqual(devices.words(memory), {word for word in seen if devices.is_word(word)})

    def test_words_that_nobody_understands_are_left_out(self):
        self.assertFalse(any(devices.remembered({"gpus:", "gpus:gpu01", "gpus:gpu01:many", "xid:gpu01:79", "link::1", "", ":"}).values()))

    def test_servers_that_left_take_their_past_along(self):
        memory = devices.remembered({"gpus:gpu01:8", "gpus:gpu02:8", "xid:gpu01:GPU-1:79:5", "link:gpu02:eno1:5"})
        devices.forget_others(memory, {"gpu02"})
        self.assertEqual(devices.words(memory), {"gpus:gpu02:8", "link:gpu02:eno1:5"})


class OtherMakersTests(Case):
    """The same questions and the same alarms for the cards of all makers."""

    def ask(self, rows, known={}, now=NOW):
        return devices.judge_gpus(devices.gpus_of(rows, lambda labels: labels["instance"].split(":")[0], known), (), {}, (), self.memory, now)

    def amd(self, health, count=4):
        about = [{"instance": "amd01:5000", "hostname": "amd01", "gpu_id": str(number), "serial_number": f"SN00{number}A", "card_model": "Instinct MI300X"} for number in range(count)]
        return [{"metric": {"__name__": name, **one}, "value": value} for number, one in enumerate(about) for name, value in (("gpu_edge_temperature", 50.0), ("gpu_junction_temperature", 60.0), ("gpu_health", health.get(number, 1.0)))]

    def test_a_card_of_amd_that_is_not_healthy(self):
        self.assertEqual(self.ask(self.amd({})).bad, [])
        found = self.ask(self.amd({2: 0.0}))
        self.assertEqual([(problem.key, problem.title, problem.server) for problem in found.bad], [("gpu.failed:amd01:SN002A health", "amd01 2번 GPU 고장", "amd01")])
        self.assertIn("Instinct MI300X", found.bad[0].detail)
        self.assertIn("gpu.failed:amd01:SN002A health", self.ask(self.amd({})).good)

    def test_a_card_that_is_gone_whoever_made_it(self):
        self.ask(self.amd({}))
        self.assertEqual([problem.title for problem in self.ask(self.amd({}, 3)).bad], ["amd01 GPU 4장 중 3장만 보임"])
        for name, label in (("xpum_temperature_celsius", "dev_file"), ("node_drm_gpu_busy_percent", "card"), ("nvidia_smi_temperature_gpu", "uuid")):
            rows = [{"metric": {"__name__": name, "instance": f"{label}:9100", label: f"card{number}-{name[:4]}" if label == "uuid" else f"card{number}"}, "value": 40.0} for number in range(2)]
            self.ask(rows)
            self.assertEqual([problem.title for problem in self.ask(rows[:1]).bad if problem.server == label], [f"{label} GPU 2장 중 1장만 보임"])

    def test_a_card_that_is_gone_beside_those_of_another_maker(self):
        nvidia = [{"metric": {"__name__": "DCGM_FI_DEV_GPU_TEMP", "instance": "amd01:9400", "Hostname": "amd01", "gpu": str(number), "UUID": f"GPU-{number}ab"}, "value": 40.0} for number in range(4)]
        self.assertEqual(self.ask(self.amd({}) + nvidia).bad, [])
        self.assertEqual([problem.title for problem in self.ask(self.amd({}, 3) + nvidia).bad], ["amd01 GPU 8장 중 7장만 보임"])
        again = [{**row, "metric": {**{key: value for key, value in row["metric"].items() if key not in {"gpu", "UUID"}}, "__name__": "nvidia_smi_temperature_gpu", "instance": "amd01:9835", "uuid": row["metric"]["UUID"]}} for row in nvidia]
        self.assertEqual(self.ask(self.amd({}) + nvidia + again).bad, [])
        self.assertEqual(self.memory["gpus"], {"amd01": (8,)})  # Two programs of the same maker show the same cards.

    def test_one_question_asks_all_that_are_there(self):
        cards = d_aquila.gpu_makers.Cards()
        self.assertIn("DCGM_FI_DEV_GPU_TEMP|DCGM_FI_DEV_XID_ERRORS|DCGM_FI_DEV_ROW_REMAP_FAILURE", cards.states())
        cards.look([{"metric": {"__name__": name}} for name in ("gpu_gfx_activity", "xpum_engine_ratio")])
        self.assertNotIn("DCGM", cards.states())
        self.assertIn('__name__=~"gpu_edge_temperature|gpu_junction_temperature|gpu_health|xpum_temperature_celsius"', cards.states())


class GpuTests(Case):
    def test_nothing_is_wrong(self):
        found = self.gpus(gpu_rows())
        self.assertEqual(found.bad, [])
        self.assertLessEqual({"gpu.failed:gpu01", "gpu.failed:gpu01:GPU-gpu01-3", "gpu.failed:gpu01:GPU-gpu01-3 weak", "gpu.failed:gpu01:GPU-gpu01-3 memory"}, found.good)

    def test_the_number_of_the_error_decides(self):
        found = self.gpus(gpu_rows(xid={0: 79, 1: 63, 2: 31, 3: 999}))
        self.assertEqual(keys(found), ["gpu.failed:gpu01:GPU-gpu01-0", "gpu.failed:gpu01:GPU-gpu01-1 weak", "gpu.failed:gpu01:GPU-gpu01-3 weak"])
        self.assertEqual([alerts.is_urgent(problem.key) for problem in found.bad], [True, False, False])
        worst = found.bad[0]
        self.assertEqual((worst.title, worst.server), ("gpu01 0번 GPU 고장", "gpu01"))
        self.assertIn("서버가 이 GPU를 찾지 못합니다 (Xid 79). ", worst.detail)
        self.assertIn("다시 켜면 이 알림은 끝납니다", worst.detail)
        # The error of a program hides what was there before.
        self.assertFalse({key for key in found.good | found.gone if "GPU-gpu01-2" in key and not key.endswith("memory")})

    def test_an_error_ends_with_the_restart(self):
        self.gpus(gpu_rows(xid={0: 79}))
        self.assertEqual(len(self.gpus(gpu_rows(xid={0: 79}), NOW + DAY, started={"gpu01": NOW - 5 * DAY}).bad), 1)
        # The exporter kept the old number through the restart, or left it out.
        later = {"gpu01": NOW + DAY}
        found = self.gpus(gpu_rows(xid={0: 79}), NOW + DAY + 300, started=later)
        self.assertEqual((found.bad, "gpu.failed:gpu01:GPU-gpu01-0" in found.good), ([], True))
        silent = [row for row in gpu_rows() if "XID" not in row["metric"]["__name__"]]
        self.assertIn("gpu.failed:gpu01:GPU-gpu01-0", self.gpus(silent, NOW + DAY + 300, started=later).good)
        # The same number after a good time is a new error.
        self.gpus(gpu_rows(), NOW + DAY + 400, started=later)
        self.assertEqual(len(self.gpus(gpu_rows(xid={0: 79}), NOW + DAY + 500, started=later).bad), 1)

    def test_without_a_value_nobody_says_that_it_is_well(self):
        self.gpus(gpu_rows(xid={0: 79}))
        silent = [row for row in gpu_rows() if "TEMP" in row["metric"]["__name__"]]
        self.assertNotIn("gpu.failed:gpu01:GPU-gpu01-0", self.gpus(silent, NOW + 60).good)
        self.assertNotIn("gpu.failed:gpu01:GPU-gpu01-0 memory", self.gpus(silent, NOW + 60).good)

    def test_a_sign_does_not_stay_for_ever(self):
        self.gpus(gpu_rows(xid={1: 63}))
        self.assertEqual(len(self.gpus(gpu_rows(xid={1: 63}), NOW + 6 * DAY).bad), 1)
        found = self.gpus(gpu_rows(xid={1: 63}), NOW + 7 * DAY)
        self.assertEqual((found.bad, found.gone), ([], {"gpu.failed:gpu01:GPU-gpu01-1 weak"}))
        self.assertEqual(len(self.gpus(gpu_rows(xid={1: 94}), NOW + 8 * DAY).bad), 1)

    def test_memory_that_cannot_be_repaired_ends_with_a_new_card(self):
        key = "gpu.failed:gpu01:GPU-gpu01-2 memory"
        self.assertEqual(keys(self.gpus(gpu_rows(broken=[2]))), [key])
        self.assertTrue(alerts.is_urgent(key))
        missing = [row for row in gpu_rows(broken=[2]) if row["metric"]["gpu"] != "2"]
        self.assertNotIn(key, self.gpus(missing, known=[key]).gone)
        self.assertIn(key, self.gpus(missing + [{"metric": {**row["metric"], "gpu": "2", "UUID": "GPU-new"}, "value": row["value"]} for row in gpu_rows(count=1)], known=[key]).gone)

    def test_a_card_that_vanished(self):
        self.assertEqual(self.gpus(gpu_rows(count=8)).bad, [])
        found = self.gpus(gpu_rows(count=7), NOW + 60)
        self.assertEqual([(problem.key, problem.title, problem.server) for problem in found.bad], [("gpu.failed:gpu01", "gpu01 GPU 8장 중 7장만 보임", "gpu01")])
        self.assertEqual(self.gpus(gpu_rows(count=8), NOW + 120).bad, [])
        self.gpus(gpu_rows(count=7), NOW + 180)
        self.assertEqual(len(self.gpus(gpu_rows(count=7), NOW + 6 * DAY).bad), 1)
        found = self.gpus(gpu_rows(count=7), NOW + 8 * DAY)
        self.assertEqual((found.bad, "gpu.failed:gpu01" in found.gone, self.memory["gpus"]["gpu01"]), ([], True, (7,)))
        self.gpus(gpu_rows(count=8), NOW + 9 * DAY)
        self.assertEqual(self.memory["gpus"]["gpu01"], (8,))

    def test_a_silent_exporter_says_nothing_and_a_blind_one_is_no_reason_to_wake_up(self):
        self.gpus(gpu_rows())
        found = self.gpus([])
        self.assertEqual((found.bad, found.good, found.gone), ([], set(), set()))
        found = self.gpus([], blind=["gpu01", "gpu02"])
        self.assertEqual(keys(found), ["gpu.failed:gpu01 weak"])
        self.assertIn("GPU 측정 프로그램만 다시 시작", found.bad[0].detail)
        self.assertNotIn("gpu.failed:gpu01", found.good)
        self.assertEqual(self.gpus(gpu_rows(), blind=["gpu01"]).bad, [])

    def test_slices_of_a_card_are_no_cards(self):
        self.gpus(gpu_rows(count=2))
        slices = [{"metric": {**row["metric"], "GPU_I_ID": str(piece), "GPU_I_PROFILE": "1g.10gb"}, "value": row["value"]} for row in gpu_rows(count=2) for piece in range(7)]
        self.assertEqual((self.gpus(slices).bad, self.memory["gpus"]["gpu01"]), ([], (2,)))
        odd = [{**row, "metric": {**row["metric"], "UUID": f"MIG-{row['metric']['gpu']}-{piece}"}} for row in slices for piece in range(3)]
        self.assertEqual((self.gpus(odd).bad, self.memory["gpus"]["gpu01"]), ([], (2,)))

    def test_two_exporters_on_one_server_count_once(self):
        self.gpus(gpu_rows() + gpu_rows(instance="10.0.0.1:9401"))
        self.assertEqual((self.memory["gpus"]["gpu01"], self.gpus(gpu_rows()).bad), ((8,), []))

    def test_strange_values(self):
        rows = [{"metric": {"__name__": "DCGM_FI_DEV_XID_ERRORS", "Hostname": "gpu01", "gpu": gpu, "UUID": unique}, "value": value} for gpu, unique, value in (("0", "a:b c", None), (None, None, 48.0), ("<b>", "x" * 500, 1e12), ("1", 5, -3.0))]
        for problem in self.gpus(rows).bad:
            self.assertRegex(problem.key, r"^gpu\.failed:gpu01:gpu\w*( weak)?$")
            self.assertLess(len(problem.title + problem.detail), 400)

    def test_every_error_has_words_in_both_languages(self):
        for number in [*devices.happened.XID_BAD, 63, 94, 999]:
            for problem in self.gpus(gpu_rows(count=1, xid={0: number})).bad:
                self.assertIn(f"(Xid {number})", problem.detail)
                for text in (problem.title, problem.detail):
                    self.assertIsNone(language.KOREAN.search(language.say(text, "en")), text)


class RoomTests(unittest.TestCase):
    def test_one_hot_corner_is_not_the_room(self):
        air = {f"n{number}": 24.0 for number in range(9)}
        self.assertEqual(devices.judge_room({**air, "n10": 41.0}).good, {"room.hot:room"})
        found, = devices.judge_room({**{name: 33.6 for name in air}, "gpu03": 41.0}).bad
        self.assertEqual((found.title, found.server, alerts.is_urgent(found.key)), ("서버실이 너무 더움 (34°C)", "", True))
        self.assertIn("서버 10대 중 10대에 32°C 이상의", found.detail)
        self.assertIn("gpu03 (41°C)", found.detail)
        self.assertIsNone(language.KOREAN.search(language.say(found.detail, "en")))

    def test_the_power_of_a_rack(self):
        def look(watts, *, given=10_000, whole=True, known=(), memory=None, says=("server",) * 4, now=1000, elsewhere=("n3",)):
            rack = {"id": "r1", "name": "랙 1", "watts": watts, "watts_max": given, "watts_from": "server" if whole else "part"}
            return devices.judge_racks([rack], known, {} if memory is None else memory, {"r1": {f"n{at}": how for at, how in enumerate(says) if how is not None}}, {*elsewhere, *(f"n{at}" for at, how in enumerate(says) if how is not None)}, now)

        near, over = "rack.power:r1", "rack.power:r1 severe"
        self.assertEqual((look(8400).bad, look(8400).good), ([], {near, over}))
        self.assertEqual((look(8700).bad, look(8700).good), ([], {over}))  # It does not come and go.
        self.assertEqual([(one.key, one.title, alerts.is_urgent(one.key)) for watts in (9100, 11_200) for one in look(watts).bad], [(near, "랙 1 전력 91% 사용", False), (over, "랙 1 배정한 전력을 넘음 (112%)", True)])
        self.assertEqual(look(9700).good, set())
        self.assertEqual((look(None).bad, look(None).good, look(None).gone), ([], set(), set()))
        self.assertEqual(look(9100, given=0, known=[near]).gone, {near})
        self.assertEqual(devices.judge_racks([], [near], {}, {}, set(), 0).gone, {near})
        for whole in (True, False):
            for text in (look(9100, whole=whole).bad[0].detail, look(9100).bad[0].title, look(11_200).bad[0].title):
                self.assertIsNone(language.KOREAN.search(language.say(text.replace("랙 1", "r1"), "en")), text)
        # When a server stops saying what it takes, the rack does not take less.
        def after(*says, watts=6000, later=60, full=("server",) * 4, **more):
            memory = {}
            look(9100, memory=memory, says=full)
            return look(watts, memory=memory, known=[near], says=says, now=1000 + later, **more).good

        four, both = ("server",) * 4, {near, over}
        self.assertEqual((after(*four), after(*four[1:], "")), (both, set()))
        self.assertEqual(after(*four[1:], "gpu"), set())  # Its board is silent, and its GPUs are not all of it.
        self.assertEqual(after(*four[1:], "server", full=(*four[1:], "gpu")), both)
        self.assertEqual((after(*four[1:], None), after(*four[1:], "off")), (both, both))  # Moved to another rack, or switched off: what people do about it.
        self.assertEqual((after(*four[1:], None, elsewhere=()), after(*four[1:], None, elsewhere=(), later=devices.RACK_GONE)), (set(), both))  # Not on any list: Slurm may be silent.
        self.assertEqual((after(*["off"] * 4, watts=None), after(*[""] * 4, watts=None)), (both, set()))
        self.assertEqual((after(*four[1:], "away"), after("server", "server", "away", "away"), after(*["away"] * 4, watts=None)), (both, set(), set()))  # Many at once: the network.
        self.assertEqual((after(watts=None), after(watts=None, later=devices.RACK_GONE)), (set(), both))  # An empty rack.
        self.assertEqual(after(*four[1:], "", later=devices.RACK_NEWS), both)  # Its meter is gone for good.
        # While it is too full, one that falls silent is not forgotten, but not for ever either.
        memory = {}
        look(10_500, memory=memory)
        for at, good in ((1050, set()), (1000 + devices.RACK_NEWS // 2, set()), (1000 + devices.RACK_NEWS, {over})):
            self.assertEqual(look(9100, memory=memory, known=[near, over], says=(*four[1:], "gpu"), now=at).good, good)
        # After a start nobody knows who spoke before, and not every board has told something yet.
        for watts, good in ((6000, both), (9200, {over})):
            memory = {}
            self.assertEqual([look(watts, memory=memory, known=[near, over], now=1000 + later).good for later in (0, 60, devices.RACK_BEGIN)], [set(), set(), good])
        memory = {}
        self.assertEqual([look(None, memory=memory, known=[near], says=(), now=1000 + later).good for later in (0, devices.RACK_BEGIN, devices.RACK_GONE)], [set(), set(), both])
        look(6000, memory=memory)
        self.assertEqual(memory, {})

    def test_what_the_program_tells_of_the_racks(self):
        from backend import d_aquila

        server = lambda name, rack, watts, how, on=True: {"name": name, "rack": rack, "kind": "server", "watts": watts, "watts_from": how, "on": on}  # noqa: E731
        view = {"racks": [{"id": "r1", "name": "랙 1", "watts": 950, "watts_max": 1000, "watts_from": "server"}, {"id": "r2", "name": "랙 2", "watts": 5, "watts_max": 0, "watts_from": "server"}]}
        view["servers"] = [server("a", "r1", 500, "server"), server("b", "r1", 450, "server"), {**server("sw", "r1", None, ""), "kind": d_aquila.hardware.GEAR}, {**server("shelf", "r1", None, ""), "kind": d_aquila.hardware.BOX}, server("c", "r2", 5, "server")]
        known = {}
        with mock.patch.multiple(d_aquila, RACK_MEMORY={}, hardware_view=lambda: view, servers_off=lambda: set(), powers_of_boards=lambda: boards, LOOKED={"nodes": [], "servers": {}, "reached": {}, "quiet": set()}, rack_layout=lambda: ({}, [], [], {})), \
                mock.patch.object(d_aquila.hardware, "clean_racks", lambda _: view["racks"]), mock.patch.object(d_aquila.WATCHER.problems, "known", lambda _: known):
            boards = {}
            self.assertEqual([one.key for one in d_aquila.look_at_racks().bad], ["rack.power:r1"])
            self.assertEqual(list(d_aquila.RACK_MEMORY["r1"]["who"]), ["a", "b"])
            known = {"rack.power:r1": True}
            view["racks"][0]["watts"], view["servers"][1] = 500, server("b", "r1", None, "", False)
            self.assertEqual(d_aquila.look_at_racks().good, set())
            boards = {"b": {"power": "off", "looked": 1}}
            self.assertIn("rack.power:r1", d_aquila.look_at_racks().good)

    def test_one_or_two_servers_have_to_agree(self):
        self.assertEqual(devices.judge_room({"a": 35, "b": 24}).bad, [])
        self.assertEqual(len(devices.judge_room({"a": 35, "b": 33}).bad), 1)
        self.assertEqual(len(devices.judge_room({"a": 35}).bad), 1)

    def test_it_does_not_come_and_go(self):
        found = devices.judge_room({"a": 31})
        self.assertEqual((found.bad, found.good), ([], set()))
        self.assertEqual(len(devices.judge_room({"a": 28}, alerts.Limits(room=27)).bad), 1)

    def test_nonsense_and_nothing_say_nothing(self):
        for air in ({}, {"a": 0.0, "b": 127.0, "c": -40.0}):
            found = devices.judge_room(air)
            self.assertEqual((found.bad, found.good), ([], set()))


def port(speed=FAST, active=True, waits=False):
    return devices.Port(active, speed, waits)


class LinkTests(Case):
    def links(self, servers, now=NOW, answering=None, measured=None):
        return devices.judge_links(servers, answering if answering is not None else servers, measured or {True: True, False: True}, self.memory, now)

    def test_only_what_was_connected_is_missed(self):
        first = self.links({"n1": {"mlx5_0/1": port(), "mlx5_1/1": port(0, False), "eno1": port(1.25e8), "eno2": port(-125000.0, False), "eno3": port(-125000.0)}})
        self.assertEqual((first.bad, set(self.memory["link"])), ([], {"n1:mlx5_0/1", "n1:eno1"}))
        found = self.links({"n1": {"mlx5_0/1": port(2.5e8, False), "eno1": port(-125000.0, False)}}, NOW + 60)
        self.assertEqual([(problem.key, problem.title) for problem in found.bad], [("link.down:n1:mlx5_0/1", "n1 InfiniBand 연결 끊김 (mlx5_0)"), ("link.down:n1:eno1 weak", "n1 네트워크 연결 끊김 (eno1)")])
        self.assertIn("200 Gb/s", found.bad[0].detail)
        self.assertEqual([alerts.is_urgent(problem.key) for problem in found.bad], [True, False])
        self.assertLessEqual({"link.down:n1:mlx5_0/1", "link.down:n1:eno1 weak"}, self.links({"n1": {"mlx5_0/1": port(), "eno1": port(1.25e8)}}, NOW + 120).good)

    def test_a_silent_server_is_another_problem(self):
        self.links({"n1": {"mlx5_0/1": port()}, "n2": {"mlx5_0/1": port()}})
        found = self.links({"n2": {"mlx5_0/1": port()}}, answering=["n2"])
        self.assertEqual((found.bad, {key for key in found.good if ":n1:" in key}), ([], set()))
        self.assertEqual(keys(self.links({"n2": {"mlx5_0/1": port()}}, answering=["n1", "n2"])), ["link.down:n1:mlx5_0/1"])

    def test_a_slower_port(self):
        self.links({"n1": {"mlx5_0/1": port()}})
        found = self.links({"n1": {"mlx5_0/1": port(SLOW)}}, NOW + 60)
        self.assertEqual((keys(found), "link.down:n1:mlx5_0/1" in found.good), (["link.down:n1:mlx5_0/1 weak"], True))
        self.assertIn("전에는 200 Gb/s 속도였는데 지금은 100 Gb/s 속도로", found.bad[0].detail)
        found = self.links({"n1": {"mlx5_0/1": port(SLOW)}}, NOW + 8 * DAY)
        self.assertEqual((found.bad, self.memory["link"]["n1:mlx5_0/1"], self.memory["link-less"]), ([], (SLOW,), {}))
        self.links({"n1": {"mlx5_0/1": port()}}, NOW + 9 * DAY)
        self.assertEqual(self.memory["link"]["n1:mlx5_0/1"], (FAST,))

    def test_a_cable_that_was_taken_out_on_purpose(self):
        self.links({"n1": {"eno1": port(1.25e8)}})
        self.links({"n1": {"eno1": port(0, False)}}, NOW + DAY)
        found = self.links({"n1": {"eno1": port(0, False)}}, NOW + 8 * DAY)
        self.assertEqual((found.bad, "link.down:n1:eno1 weak" in found.gone, self.memory["link"]), ([], True, {}))

    def test_a_card_with_a_new_name_is_no_lost_cable(self):
        self.links({"n1": {"enp1s0": port(1.25e8), "mlx5_0/1": port()}})
        found = self.links({"n1": {"ens1": port(1.25e8), "ibp1s0/1": port()}}, NOW + 60)
        self.assertEqual((found.bad, set(self.memory["link"])), ([], {"n1:ens1", "n1:ibp1s0/1"}))
        self.assertIn("link.down:n1:enp1s0 weak", found.gone)

    def test_a_switch_that_died(self):
        names = [f"n{number}" for number in range(5)]
        self.links({name: {"mlx5_0/1": port()} for name in names})
        found = self.links({name: {"mlx5_0/1": port(2.5e8, False)} for name in names}, NOW + 60)
        self.assertEqual((len(found.bad), all("다른 서버 4대에서도" in problem.detail and "스위치부터" in problem.detail for problem in found.bad)), (5, True))
        waiting = self.links({name: {"mlx5_0/1": port(FAST, False, True)} for name in names}, NOW + 120)
        self.assertIn("서브넷 매니저", waiting.bad[0].detail)
        for problem in found.bad + waiting.bad:
            self.assertIsNone(language.KOREAN.search(language.say(problem.title, "en") + language.say(problem.detail, "en")), problem)

    def test_a_question_that_nobody_answered_is_no_lost_cable(self):
        self.links({"n1": {"mlx5_0/1": port()}, "n2": {"mlx5_0/1": port(), "eno1": port(1.25e8)}})
        self.assertEqual([devices.told(rows, True, self.memory) for rows in (None, [], [1])], [False, False, True])
        self.assertTrue(devices.told([], False, self.memory))  # Only one server has one, so it may well be gone.
        found = self.links({"n1": {}, "n2": {}}, NOW + 60, measured={True: False, False: False})
        self.assertEqual((found.bad, found.good), ([], set()))

    def test_what_node_exporter_says(self):
        row = lambda name, value, **labels: {"metric": {"__name__": name, "instance": "n1:9100", **labels}, "value": value}  # noqa: E731
        wires = [row("node_network_up", 1.0, device="eno1"), row("node_network_speed_bytes", 1.25e9, device="eno1"), row("node_network_up", 0.0, device="eno2"), row("node_network_speed_bytes", -125000.0, device="eno2"), row("node_network_up", 1.0), row("node_network_up", None, device="eno3")]
        ports = devices.ports_of(wires, [row("node_infiniband_state_id", 4.0, device="mlx5_0", port="1"), row("node_infiniband_rate_bytes_per_second", FAST, device="mlx5_0", port="1"), row("node_infiniband_state_id", 2.0, device="mlx5_1", port="2")], lambda labels: "n1")
        self.assertEqual(ports, {"n1": {"eno1": port(1.25e9), "eno2": port(0, False), "mlx5_0/1": port(), "mlx5_1/2": port(0, False, True)}})
        devices.leave_out_ethernet(ports, set(), self.memory)
        self.assertEqual(set(ports["n1"]), {"eno1", "eno2"})
        self.assertEqual(devices.ports_of(None, None, str), {})

    def test_speeds_as_people_say_them(self):
        self.assertEqual([devices.speed_text(speed) for speed in (FAST, 3.125e9, 1.25e8, 1.25e7, 3.125e8)], ["200 Gb/s", "25 Gb/s", "1 Gb/s", "100 Mb/s", "2.5 Gb/s"])


class ClockTests(unittest.TestCase):
    def test_a_clock_that_is_wrong(self):
        found = devices.judge_clocks({"mgmt": 0.0, "n1": 0.4, "n2": 312.0, "n3": -45.0, "n4": 25.0}, "mgmt")
        self.assertEqual([(problem.key, problem.title) for problem in found.bad], [("clock.wrong:n2", "n2 시계가 5분 빠름"), ("clock.wrong:n3", "n3 시계가 45초 느림")])
        self.assertEqual(found.good, {"clock.wrong:mgmt", "clock.wrong:n1", f"clock.wrong:{devices.OWN_CLOCK}"})
        self.assertFalse(alerts.is_urgent("clock.wrong:n2"))

    def test_the_own_clock_is_one_problem_and_not_one_for_every_server(self):
        ahead = {"mgmt": 0.0, **{f"n{number}": 240.0 + number / 10 for number in range(9)}, "n9": 900.0}
        found = devices.judge_clocks(ahead, "mgmt")
        self.assertEqual([(problem.title, problem.server) for problem in found.bad], [("D-aquila 서버의 시계가 4분 느림", "mgmt"), ("n9 시계가 11분 빠름", "n9")])
        self.assertIn("clock.wrong:n3", found.good)
        for problem in found.bad:
            self.assertIsNone(language.KOREAN.search(language.say(problem.title, "en") + language.say(problem.detail, "en")))

    def test_two_servers_do_not_outvote_this_one(self):
        self.assertEqual(keys(devices.judge_clocks({"n1": 300.0, "n2": 300.0}, "mgmt")), ["clock.wrong:n1", "clock.wrong:n2"])
        self.assertEqual(devices.judge_clocks({}, "mgmt"), alerts.Findings())


class Prometheus:
    """A small cluster as Prometheus tells of it. `gone`: servers that do not answer. `waiting`: those that it has not asked yet since its start. `addresses`: where it asks them, if not by their names."""

    def __init__(self, names=("gpu01", "gpu02", "mgmt")):
        self.waiting, self.addresses = set(), {}
        self.names, self.gone, self.cards, self.away, self.ahead, self.asked, self.fails = list(names), set(), {"gpu01": 8, "gpu02": 8}, set(), {}, [], ()

    def __call__(self, path, params=None):
        query = params["query"]
        self.asked.append(query)
        if any(part in query for part in self.fails):
            raise HTTPException(status_code=503, detail="gone")
        here = [name for name in self.names if name not in self.gone | self.waiting]
        row = lambda value, **labels: {"metric": labels, "value": [0, str(value)]}  # noqa: E731
        node = lambda name: f"{self.addresses.get(name, name)}:9100"  # noqa: E731
        if query == "max by (instance, job) (up)":
            rows = [row(int(name in here), instance=node(name), job="node-exporter") for name in self.names if name not in self.waiting]
            rows += [row(int(name in here), instance=f"{self.addresses.get(name, name)}:9400", job="dcgm-exporter") for name in self.cards if name not in self.waiting]
        elif "node_uname_info" in query:
            rows = [row(1, instance=node(name), nodename=name) for name in self.names]
        elif "timestamp(" in query:
            rows = [row(self.ahead.get(name, 0.1), instance=node(name)) for name in here]
        elif "node_boot_time" in query:
            rows = [row(9 * DAY, instance=node(name)) for name in here]
        elif "DCGM_FI_DEV_" in query:
            rows = [{"metric": one["metric"], "value": [0, str(one["value"])]} for name, count in self.cards.items() if name in here for one in gpu_rows(name, count)]
        elif "node_infiniband" in query:
            rows = [row(value, __name__=f"node_infiniband_{key}", instance=node(name), device="mlx5_0", port="1") for name in here for key, value in (("state_id", 1 if name in self.away else 4), ("rate_bytes_per_second", FAST))]
        elif "node_network_info" in query:
            rows = [row(1, instance=node(name)) for name in here]
        elif "node_network_" in query:
            rows = [row(value, __name__=f"node_network_{key}", instance=node(name), device="eno1") for name in here for key, value in (("up", 1), ("speed_bytes", 1.25e8))]
        else:
            rows = []
        return {"result": rows}


class LookTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder, self.cluster, self.air, self.slurm = Path(folder.name), Prometheus(), [], [HTTPException(status_code=503, detail="gone")]
        self.nodes = [{"name": "gpu01", "hostname": "gpu01", "addr": "gpu01"}]

        def sacctmgr(args, account=None, input_text=None, timeout=None):
            self.assertEqual(args[:5], ["sacctmgr", "-n", "-P", "show", "event"])
            if self.slurm[0]:
                raise self.slurm[0]
            return ""

        for place, name, value in (
            (d_aquila, "IS_WINDOWS", False), (d_aquila, "prometheus", self.cluster), (d_aquila, "own_gpu_count", lambda: None), (d_aquila, "parts_view", lambda: self.air),
            (d_aquila, "storage_view", lambda: {"filesystems": [], "servers": []}), (d_aquila, "LOOKED", {"nodes": self.nodes}), (d_aquila, "DEVICES", {"at": -math.inf, "found": alerts.Findings(), "nodes": []}),
            (d_aquila, "SLURMDBD", {"at": -math.inf, "found": alerts.Findings(), "silent": None}), (d_aquila.socket, "gethostname", lambda: "mgmt.example.org"),
            (d_aquila.slurm_jobs, "active_client", lambda: "host"), (d_aquila.slurm_jobs, "run_slurm", sacctmgr),
        ):
            patch = mock.patch.object(place, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.start()

    def start(self):
        patch = mock.patch.object(d_aquila, "WATCHER", alerts.Watcher(self.folder, [], dict, lambda: alerts.Writer("Demo")))
        patch.start()
        self.addCleanup(patch.stop)

    def look(self, now=NOW):
        found = d_aquila.judge_devices(now)
        d_aquila.WATCHER.problems.update(found, now)
        d_aquila.WATCHER.problems.save()
        return found

    def test_a_healthy_cluster(self):
        self.assertEqual(self.look().bad, [])
        self.assertLessEqual({"gpus:gpu01:8", "link:mgmt:mlx5_0/1:25000000000", "link:gpu02:eno1:125000000"}, d_aquila.WATCHER.problems.seen)
        self.assertLess(len(self.cluster.asked), 12)

    def test_the_program_for_the_cards_of_another_maker_stops(self):
        """Then only those of the first maker are seen. None is broken, and that the program is away is told anyway."""
        others, answers = [{"metric": {"__name__": "gpu_edge_temperature", "instance": "gpu01:5000", "hostname": "gpu01", "gpu_id": str(number), "serial_number": f"SN00{number}A"}, "value": [0, "40"]} for number in range(4)], ["1"]

        def ask(path, params=None):
            found = self.cluster(path, params)["result"]
            if params["query"] == "max by (instance, job) (up)":
                found.append({"metric": {"instance": others[0]["metric"]["instance"], "job": "amd-exporter"}, "value": [0, answers[0]]})
            return {"result": found + (others if "DCGM_FI_DEV_" in params["query"] and answers[0] == "1" else [])}

        with mock.patch.object(d_aquila, "prometheus", ask), mock.patch.object(d_aquila, "CARDS_OF", {}):
            self.assertEqual(self.look().bad, [])
            self.assertIn("gpus:gpu01:12", d_aquila.WATCHER.problems.seen)
            answers[0] = "0"
            self.assertEqual(self.look(NOW + 60).bad, [])
            self.cluster.cards["gpu01"] = 7
            self.assertEqual([problem.title for problem in self.look(NOW + 120).bad], ["gpu01 GPU 12장 중 11장만 보임"])
            answers[0], self.cluster.cards["gpu01"] = "1", 8
            self.assertEqual(self.look(NOW + 180).bad, [])
            others.pop()
            self.assertEqual([problem.title for problem in self.look(NOW + 240).bad], ["gpu01 GPU 12장 중 11장만 보임"])
            # With two programs for the same cards, the one that answers is enough to miss one.
            others[:] = [{"metric": {"__name__": "nvidia_smi_temperature_gpu", "instance": "gpu02:9835", "uuid": f"GPU-gpu02-{number}"}, "value": [0, "40"]} for number in range(8)]
            self.look(NOW + 300)
            answers[0], self.cluster.cards["gpu02"] = "0", 7
            self.assertIn("gpu02 GPU 8장 중 7장만 보임", [problem.title for problem in self.look(NOW + 360).bad])

    def test_a_restart_of_d_aquila_forgets_nothing(self):
        self.look()
        self.start()
        self.cluster.cards["gpu01"], self.cluster.away = 7, {"gpu02"}
        self.assertEqual(keys(self.look()), ["gpu.failed:gpu01", "link.down:gpu02:mlx5_0/1"])

    def test_a_node_that_is_restarted_is_told_by_nobody_here(self):
        self.look()
        self.cluster.gone = {"gpu01"}
        self.assertEqual(self.look(NOW + 60).bad, [])
        # Its exporter is back before the cards and the cable are.
        self.cluster.gone, self.cluster.away, self.cluster.cards["gpu01"] = set(), {"gpu01"}, 0
        self.assertEqual(len(self.look(NOW + 120).bad), 2)
        self.look(NOW + 360)
        self.assertEqual(d_aquila.WATCHER.problems.open_problems(), [])
        self.cluster.away, self.cluster.cards["gpu01"] = set(), 8
        self.look(NOW + 420)
        self.assertEqual(d_aquila.WATCHER.problems.now(), [])

    def test_prometheus_that_fails_halfway(self):
        self.look()
        for part in ("(up)", "node_network_(", "node_infiniband", "DCGM", "timestamp(", "node_uname"):
            with self.subTest(part):
                self.cluster.fails = (part,)
                self.assertEqual(self.look(NOW + 60).bad, [])
        self.assertIn("gpus:gpu01:8", d_aquila.WATCHER.problems.seen)

    def test_prometheus_that_starts_again_has_lost_nobody(self):
        """After some minutes without it, its answer has one server after the other. Here is no Slurm that would know them all."""
        d_aquila.LOOKED["nodes"], self.cluster.addresses = [], {"gpu01": "192.0.2.1", "gpu02": "192.0.2.2"}
        d_aquila.remember_answers([{"job": "node-exporter", "instance": f"{self.cluster.addresses.get(name, name)}:9100", "health": "up"} for name in self.cluster.names])
        self.look()
        self.cluster.cards["gpu01"], self.cluster.away, broken = 7, {"gpu02"}, ["gpu.failed:gpu01", "link.down:gpu02:mlx5_0/1"]
        self.assertEqual(keys(self.look(NOW + 60)), broken)
        d_aquila.remember_answers([])  # For some seconds it has not even read its lists.
        self.cluster.waiting = {"gpu01", "gpu02"}
        found = self.look(NOW + 900)
        self.assertEqual((found.bad, found.gone.intersection(broken)), ([], set()))
        self.cluster.waiting = set()
        self.assertEqual(keys(self.look(NOW + 960)), broken)
        self.cluster.fails = ("node_uname",)  # It is still too busy to tell the names.
        self.look(NOW + 1020)
        self.cluster.fails = ()
        self.assertEqual(keys(self.look(NOW + 1080)), broken)
        # This one was really taken out.
        d_aquila.remember_answers([{"job": "node-exporter", "instance": "192.0.2.2:9100", "health": "up"}])
        self.cluster.names, self.cluster.cards = ["gpu02", "mgmt"], {"gpu02": 8}
        self.assertIn("gpu.failed:gpu01", self.look(NOW + 1140).gone)

    def test_a_server_with_a_new_name_and_one_that_left(self):
        self.look()
        self.cluster.away, self.cluster.cards = {"gpu01"}, {"gpu01": 7, "gpu02": 8}
        self.look(NOW + 60)
        d_aquila.LOOKED["nodes"] = [{"name": "gpu02", "hostname": "gpu02", "addr": "gpu02"}]
        self.cluster.names, self.cluster.cards = ["big01", "gpu02", "mgmt"], {"big01": 7, "gpu02": 8}
        found = self.look(NOW + 120)
        self.assertEqual(found.bad, [])
        self.assertLessEqual({"gpu.failed:gpu01", "link.down:gpu01:mlx5_0/1"}, found.gone)
        self.assertFalse([word for word in d_aquila.WATCHER.problems.seen if ":gpu01:" in word])

    def test_a_silent_address_may_be_the_missing_server(self):
        self.look()
        self.cluster.names, self.cluster.gone = ["10.0.0.9", "gpu02", "mgmt"], {"10.0.0.9"}
        named = d_aquila.hardware_names
        with mock.patch.object(d_aquila, "hardware_names", lambda: {host: name for host, name in named().items() if host != "10.0.0.9"}), mock.patch.object(d_aquila, "prom_vector", lambda query: []):
            self.look(NOW + 60)
        self.assertIn("gpus:gpu01:8", d_aquila.WATCHER.problems.seen)

    def test_the_name_of_slurm_counts(self):
        d_aquila.LOOKED["nodes"] = [{"name": "n-one", "hostname": "gpu01", "addr": "10.0.0.1"}]
        self.look()
        self.cluster.cards["gpu01"] = 7
        self.assertEqual([(problem.server, problem.title) for problem in self.look(NOW + 60).bad], [("n-one", "n-one GPU 8장 중 7장만 보임")])
        # Slurm is away, and its names are remembered.
        d_aquila.WATCHER.problems.seen.add("slurm")
        d_aquila.LOOKED["nodes"] = []
        self.assertEqual([problem.server for problem in self.look(NOW + 120).bad], ["n-one"])

    def test_the_cards_of_this_server_without_an_exporter(self):
        with mock.patch.object(d_aquila, "own_gpu_count", lambda: 2):
            self.look()
        with mock.patch.object(d_aquila, "own_gpu_count", lambda: 1):
            self.assertEqual(keys(self.look(NOW + 60)), ["gpu.failed:mgmt"])
        self.assertEqual(self.look(NOW + 120).bad, [])  # nvidia-smi does not answer.

    def test_windows_has_only_its_own_cards(self):
        with mock.patch.object(d_aquila, "IS_WINDOWS", True), mock.patch.object(d_aquila, "own_gpu_count", lambda: 1):
            self.assertEqual((self.look().bad, self.cluster.asked, "gpus:mgmt:1" in d_aquila.WATCHER.problems.seen), ([], [], True))

    def test_only_fresh_air_counts(self):
        server = lambda name, inlet, looked: {"name": name, "label": name, "inlet": inlet, "looked": looked}  # noqa: E731
        self.air[:] = [server("a", 36.0, NOW - 5 * 3600), server("b", None, NOW), server("c", 36.0, None)]
        found = self.look()
        self.assertEqual((found.bad, "room.hot:room" in found.good), ([], False))
        self.air.append(server("d", 36.0, NOW - 60))
        self.assertEqual(keys(self.look()), ["room.hot:room"])

    def test_one_look_serves_two_rounds(self):
        d_aquila.look_at_devices()
        asked = len(self.cluster.asked)
        d_aquila.look_at_devices()
        self.assertEqual(len(self.cluster.asked), asked)

    def dbd(self, now, wrong=None):
        self.slurm[0] = wrong
        d_aquila.SLURMDBD["at"] = -math.inf
        return d_aquila.look_at_slurmdbd(now)

    def test_the_accounting_service_of_slurm(self):
        silent = HTTPException(status_code=502, detail="Slurm: slurm_persist_conn_open_without_init: failed to open persistent connection to host:localhost:6819: Connection refused")
        key = "slurm.down:slurmdbd weak"
        self.assertEqual(self.dbd(NOW, silent).bad, [])  # It never answered.
        self.assertIn(key, self.dbd(NOW).good)
        self.assertEqual((self.dbd(NOW + 60, silent), self.dbd(NOW + 120, silent)), (alerts.Findings(), alerts.Findings()))
        problem, = self.dbd(NOW + 400, HTTPException(status_code=504, detail="sacctmgr 응답이 늦어 중단했습니다.")).bad
        self.assertEqual((problem.key, problem.since, alerts.is_urgent(problem.key)), (key, NOW + 60, False))
        unsure = self.dbd(NOW + 460, HTTPException(status_code=400, detail="Slurm: Access denied"))
        self.assertEqual((unsure.bad, unsure.good), ([], set()))
        self.assertIn(key, self.dbd(NOW + 500).good)
        unused = self.dbd(NOW + 560, HTTPException(status_code=502, detail="Slurm: You are not running a supported accounting_storage plugin"))
        self.assertEqual((unused.gone, "slurmdbd" in d_aquila.WATCHER.problems.seen), ({key}, False))

    def test_the_accounting_service_is_not_blamed_for_slurm(self):
        self.dbd(NOW)
        with mock.patch.object(d_aquila.slurm_jobs, "active_client", side_effect=HTTPException(status_code=502, detail="Connection refused")):
            for later in (60, 1000):
                self.assertEqual(self.dbd(NOW + later).bad, [])
        d_aquila.LOOKED["nodes"] = []
        self.assertEqual(self.dbd(NOW + 2000, HTTPException(status_code=504, detail="late")).bad, [])

    def test_the_question_to_slurm_only_reads(self):
        self.assertTrue(d_aquila.slurm_jobs.only_asks(["sacctmgr", "-n", "-P", "show", "event", "format=Cluster"]))


if __name__ == "__main__":
    unittest.main()
