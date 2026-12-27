"""How much Prometheus keeps: how many days, how much room, and where it stops. It says so itself, so this is true for every Prometheus."""

from __future__ import annotations

import re
import time
from collections.abc import Callable, Mapping
from typing import Any


SIZES = ("prometheus_tsdb_storage_blocks_bytes", "prometheus_tsdb_wal_storage_size_bytes", "prometheus_tsdb_head_chunks_storage_size_bytes")
SINCE = "prometheus_tsdb_lowest_timestamp_seconds"
QUESTION = '{__name__=~"' + "|".join((*SIZES, SINCE)) + '"}'
AGAIN = 600  # In seconds. The page asks every quarter of a minute, and this hardly changes.
DAYS = {"y": 365.0, "w": 7.0, "d": 1.0, "h": 1 / 24, "m": 1 / 1440, "s": 1 / 86400, "ms": 1 / 86400000}
POWERS = "KMGTPE"


def limits(text: str) -> dict[str, float]:
    """"2w1d or 40GiB" -> {"limit_days": 15.0, "limit_bytes": 42949672960}. What is written in another way is left out, so nobody reads something wrong."""
    found: dict[str, float] = {}
    for part in str(text).split(" or "):
        times, sizes = re.findall(r"(\d+)(ms|[ywdhms])", part), re.findall(r"(\d+)([KMGTPE]?)i?B", part)
        if times and "".join(map("".join, times)) == part:
            found["limit_days"] = sum(int(number) * DAYS[unit] for number, unit in times)
        elif sizes and re.fullmatch(r"(\d+[KMGTPE]?i?B)+", part):
            found["limit_bytes"] = sum(int(number) * 1024 ** (POWERS.find(unit) + 1 if unit else 0) for number, unit in sizes)
    return found


def used(rows: list[Mapping[str, Any]], now: float) -> dict[str, float]:
    """What its own measurements say. Where it asks several of its kind, nobody knows which of them is this one."""
    if len({(row["metric"].get("instance"), row["metric"].get("job")) for row in rows}) != 1:
        return {}
    values = {row["metric"].get("__name__"): float(row["value"][1]) for row in rows}
    found = {}
    if SIZES[0] in values:
        found["bytes"] = sum(values.get(name, 0) for name in SIZES)
    if 0 < values.get(SINCE, 0) < now:
        found["days"] = int((now - values[SINCE]) / 86400)
    return found


class Kept:
    def __init__(self, ask: Callable[..., Any], clock: Callable[[], float] = time.time) -> None:
        self.ask, self.clock = ask, clock
        self.known: tuple[str, float, dict[str, float]] = ("", 0, {})

    def of(self, address: str) -> dict[str, float]:
        """Nothing is in there that it did not say."""
        now = self.clock()
        if self.known[0] != address or not 0 <= now - self.known[1] < AGAIN:
            found: dict[str, float] = {}
            for question in (
                lambda: limits(self.ask("/api/v1/status/runtimeinfo").get("storageRetention") or ""),
                lambda: used(self.ask("/api/v1/query", {"query": QUESTION}).get("result", []), now),
            ):
                try:
                    found.update(question())
                except Exception:  # An older one does not know the question, and a proxy in front of it may refuse it.
                    continue
            self.known = (address, now, found)
        return self.known[2]
