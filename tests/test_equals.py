"""Checks of the servers that have less than the others of their model, and of what the inspection says about them."""

from __future__ import annotations

import time
import unittest
from unittest import mock

from backend import d_aquila, devices, equals
from tests.test_inspection import facts, kept, problem, rows, since
from tests.test_inspection import server as row_of
from tests.test_upkeep import server as full_server


GB, GIGABIT = 1024, 125e6


def server(name, **more):
    return row_of(name, **{"model": "Dell R760", "memory_mb": 500 * GB, "cores": 64, "cards": 4, "speeds": {"eno1": 25 * GIGABIT, "mlx5_0/1": 200 * GIGABIT}, **more})


def group(count=16, **others):
    """So many of one model. others: what is different at some of them, n3={"cores": 32}."""
    return [server(f"n{number}", **others.get(f"n{number}", {})) for number in range(1, count + 1)]


titles = lambda servers, told=(): [one["title"] for one in equals.compare(servers, told).less]  # noqa: E731


class CompareTests(unittest.TestCase):
    def test_who_has_less_is_named_with_both_numbers(self):
        self.assertEqual(titles(group(16, n5={"memory_mb": 438 * GB})), ["n5: 메모리 438 GB, 같은 모델 15대는 500 GB"])
        self.assertEqual(titles(group(4, n2={"cores": 32}, n3={"cards": 3}, n4={"speeds": {"eno1": 25 * GIGABIT, "mlx5_0/1": 100 * GIGABIT}})), [
            "n2: CPU 코어 32개, 같은 모델 3대는 64개", "n3: GPU 3장, 같은 모델 3대는 4장", "n4: 네트워크 연결 mlx5_0 100 Gb/s, 같은 모델 3대는 200 Gb/s",
        ])

    def test_more_than_the_others_is_no_fault(self):
        self.assertEqual(titles(group(8, n1={"memory_mb": 1000 * GB}, n2={"cards": 8})), [])

    def test_a_little_less_memory_is_the_same(self):
        """The system keeps some for itself, and not every one the same."""
        self.assertEqual(titles(group(8, n1={"memory_mb": 490 * GB})), [])
        self.assertEqual(titles(group(8, n1={"memory_mb": 484 * GB})), ["n1: 메모리 484 GB, 같은 모델 7대는 500 GB"])

    def test_too_few_to_say_what_is_usual(self):
        self.assertEqual(titles(group(3, n1={"cores": 32})), [])
        self.assertEqual(titles([*group(3, n1={"cores": 32}), server("m1", model="Dell R660")]), [])

    def test_a_model_in_two_sizes(self):
        less = lambda count, few: titles(group(count, **{f"n{number}": {"cores": 32} for number in range(1, few + 1)}))  # noqa: E731
        self.assertEqual([len(less(count, few)) for count, few in ((8, 2), (8, 3), (16, 2), (16, 3), (40, 4), (40, 5))], [2, 0, 2, 0, 4, 0])

    def test_nobody_judges_what_is_not_known(self):
        self.assertEqual(titles(group(8, n1={"memory_mb": 0, "cores": None, "cards": 0, "speeds": {}}, n2={"on": False, "cores": 32}, n3={"on": None, "cores": 32})), [])
        self.assertEqual(titles([server(f"v{number}", virtual=True, cores=number) for number in range(8)]), [])
        self.assertEqual(titles([server(f"n{number}", model="", cores=32 if number else 16) for number in range(8)]), [])

    def test_what_an_alarm_says_is_not_said_twice(self):
        self.assertEqual(titles(group(8, n1={"memory_mb": 400 * GB}), {("n1", "memory")}), [])


class InspectionTests(unittest.TestCase):
    def area(self, servers, **more):
        return next((row for row in rows(facts(servers=servers, **more)) if row["id"] == "equals"), None)

    def test_the_line_of_the_paper(self):
        less = self.area(group(16, n5={"memory_mb": 438 * GB}))
        self.assertEqual((less["state"], less["count"], less["says"]), ("warn", 1, ["서버 16대를 같은 모델끼리 비교했습니다.", "비교한 것: 메모리 · CPU 코어 · GPU · 네트워크 속도"]))
        self.assertEqual((less["wrong"][0]["title"], less["wrong"][0]["detail"]), ("n5: 메모리 438 GB, 같은 모델 15대는 500 GB", equals.WHY["memory"]))
        fine = self.area(group(4, **{f"n{number}": {"cards": 0, "speeds": {}} for number in range(1, 5)}))
        self.assertEqual((fine["state"], fine["says"]), ("ok", ["서버 4대를 같은 모델끼리 비교했고, 더 적거나 느린 서버가 없습니다.", "비교한 것: 메모리 · CPU 코어"]))
        self.assertIsNone(self.area(group(3)))
        self.assertIsNone(self.area(None))

    def test_with_the_alarm_of_the_same_thing(self):
        shrunk = problem("part.failed:n5:memory size weak", server="n5")
        slow, damaged = problem("link.down:n6:eno1 slow", server="n6"), problem("link.down:*1:Ethernet errors weak", servers=["n7", "n8"])
        servers = group(16, n5={"memory_mb": 438 * GB}, n6={"speeds": {"eno1": GIGABIT}}, n7={"speeds": {"eno1": GIGABIT}})
        self.assertEqual(self.area(servers, problems=[shrunk, slow, damaged])["state"], "ok")

    def test_the_next_paper(self):
        less = {"servers": group(8, n5={"memory_mb": 400 * GB})}
        title, last = "n5: 메모리 400 GB, 같은 모델 7대는 500 GB", kept(**less)
        self.assertEqual(since(last, **less), {"still": [title]})
        self.assertEqual(since(last, servers=group(8)), {"solved": [title]})
        # Nobody knows whether it is on, or how much memory it has: nobody can say that it is mended, and the paper after the next one still speaks of it.
        for change in ({"on": None}, {"memory_mb": 0}):
            now = {"servers": group(8, n5=change)}
            self.assertEqual(since(last, **now), {"unsure": [title]})
            self.assertEqual(since(kept(last, **now), **now), {"unsure": [title]})
        # Half of them have less now, so this is no fault any more. That is told once.
        now = {"servers": group(8, **{f"n{number}": {"memory_mb": 400 * GB} for number in range(4, 8)})}
        self.assertEqual((since(last, **now), since(kept(last, **now), **now)), ({"unsure": [title]}, {}))


class FactsTests(unittest.TestCase):
    def test_what_d_aquila_knows_already(self):
        """Cards that were seen count before what Slurm was told, and pieces of cards are no cards."""
        servers = [{**full_server(name), "label": name, "measured_size": {"cores": 64, "memory_mb": 1}, "gpu_total": told, "gpu_slices": cut, "gpus": [], "on": True} for name, told, cut in (("n1", 2, None), ("n2", 8, None), ("n3", 28, {"1g": 28}))]
        ports = {"n1": {"eno1": devices.Port(True, 125e6), "eno2": devices.Port(False, 1.0)}}
        for age, speeds in ((0, {"eno1": 125e6}), (9999, {})):
            with mock.patch.object(d_aquila, "upkeep_servers", lambda: servers), mock.patch.object(d_aquila, "targets", lambda: {"targets": []}), mock.patch.dict(d_aquila.DEVICES, at=time.monotonic() - age, ports=ports), \
                    mock.patch.object(d_aquila.devices, "remembered", lambda _seen: {"gpus": {"n2": (4,)}, "link": {}}):
                found = d_aquila.inspection_facts().servers
            self.assertEqual([(row["cores"], row["memory_mb"], row["cards"], row["speeds"]) for row in found], [(64, 1, 2, speeds), (64, 1, 4, {}), (64, 1, 0, {})])
            self.assertTrue(found[0]["model"].endswith("R760"))


if __name__ == "__main__":
    unittest.main()
