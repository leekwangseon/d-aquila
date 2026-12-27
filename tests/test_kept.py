"""What Prometheus says about its own limits and the room that it takes."""

from __future__ import annotations

import unittest
from unittest import mock

from fastapi import HTTPException

from backend import d_aquila, kept

NOW = 1_800_000_000.0
GB = 1024 ** 3


def row(name: str, value: float, instance: str = "localhost:9090") -> dict:
    return {"metric": {"__name__": name, "instance": instance, "job": "prometheus"}, "value": [NOW, str(value)]}


ROWS = [row(kept.SIZES[0], 11 * GB), row(kept.SIZES[1], GB), row(kept.SINCE, NOW - 9.5 * 86400)]


class Words(unittest.TestCase):
    def test_what_prometheus_writes(self):
        for text, wanted in {
            "15d": {"limit_days": 15}, "2w1d or 40GiB": {"limit_days": 15, "limit_bytes": 40 * GB}, "100GiB": {"limit_bytes": 100 * GB}, "1y or 1TiB512GiB": {"limit_days": 365, "limit_bytes": 1536 * GB},
            "15d or 512B": {"limit_days": 15, "limit_bytes": 512}, "": {}, "as long as it goes": {}, "15d or 80%": {"limit_days": 15}, "36h": {"limit_days": 1.5},
        }.items():
            with self.subTest(text):
                self.assertEqual(kept.limits(text), wanted)

    def test_the_room_and_the_days(self):
        self.assertEqual(kept.used(ROWS, NOW), {"bytes": 12 * GB, "days": 9})
        self.assertEqual(kept.used([*ROWS, row(kept.SINCE, NOW - 86400, "other:9090")], NOW), {})  # Which of the two is it?
        self.assertEqual(kept.used([row(kept.SINCE, 0)], NOW), {})  # It has nothing yet.
        self.assertEqual(kept.used([], NOW), {})


class Asked(unittest.TestCase):
    def test_it_is_asked_seldom_and_never_hurts(self):
        asked, now, away = [], [NOW], [False]

        def ask(path, params=None):
            asked.append(path)
            if away[0]:
                raise HTTPException(status_code=503, detail="no")
            return {"storageRetention": "15d or 40GiB"} if "runtimeinfo" in path else {"result": ROWS}

        one = kept.Kept(ask, lambda: now[0])
        wanted = {"limit_days": 15, "limit_bytes": 40 * GB, "bytes": 12 * GB, "days": 9}
        self.assertEqual((one.of("a"), one.of("a"), len(asked)), (wanted, wanted, 2))
        away[0] = True
        self.assertEqual((one.of("b"), len(asked)), ({}, 4))  # Another Prometheus was named.
        away[0] = False
        now[0] += kept.AGAIN
        self.assertEqual(one.of("b"), wanted)

    def test_the_page_of_the_connections_has_it(self):
        def ask(path, params=None):
            if silent:
                raise HTTPException(status_code=503, detail="no")
            return {"activeTargets": []} if "targets" in path else {"storageRetention": "15d"} if "runtime" in path else {"result": ROWS}

        for silent, wanted in ((False, {"limit_days": 15, "bytes": 12 * GB}), (True, {})):
            with mock.patch.multiple(d_aquila, prometheus=ask, KEPT=kept.Kept(lambda *args: ask(*args)), prometheus_test=lambda _: {"detail": "away"}, IS_WINDOWS=False):
                self.assertLessEqual(wanted.items(), d_aquila.discovery()["prometheus"]["kept"].items())
