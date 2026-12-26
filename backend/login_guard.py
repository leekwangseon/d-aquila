"""Slow down password guessing.

Wrong passwords are counted for ten minutes: per person and address, per person from
anywhere, and per address for any person. Whoever reaches a limit has to wait until the
oldest mistake is ten minutes old. The counts live in memory, so a restart clears them.

Through an SSH tunnel everybody comes from the server itself. That address says nothing
about who it is, so no limit of its own goes with it: one person could shut out all others.
"""

from __future__ import annotations

import math
import os
import re
import threading
import time
from collections import Counter
from contextlib import contextmanager
from typing import Iterator

from fastapi import HTTPException


def _setting(name: str, default: int) -> int:
    try:
        return max(1, int(os.getenv(name) or default))
    except ValueError:
        return default


MAX_FAILURES = _setting("D_AQUILA_LOGIN_MAX_FAILURES", 5)
BLOCK_SECONDS = _setting("D_AQUILA_LOGIN_BLOCK_MINUTES", 10) * 60
# Several people may share an address, and one person may use several.
MAX_PER_NAME = MAX_FAILURES * 4
MAX_PER_PEER = MAX_FAILURES * 10
MAX_RECORDS = 20000
THE_SERVER_ITSELF = re.compile(r"127\..+|::1|::ffff:127\..+")
# How long a login waits for others of the same person that are being checked right now.
QUEUE_SECONDS = 30


class LoginGuard:
    def __init__(self) -> None:
        self._lock = threading.Condition()
        self._failures: list[tuple[float, str, str]] = []  # When, who, from where. Oldest first.
        self._checking: Counter[tuple[str, str]] = Counter()

    def _wait(self, name: str, peer: str) -> tuple[float, bool]:
        """Return how many seconds this person has to wait, and whether to wait for running checks first."""
        now = time.monotonic()
        self._failures = [row for row in self._failures[-MAX_RECORDS:] if row[0] > now - BLOCK_SECONDS]
        wait, queue = 0.0, False
        for limit, matches in (
            (MAX_FAILURES, lambda who, where: (who, where) == (name, peer)),
            (MAX_PER_NAME, lambda who, where: who == name),
            *([] if THE_SERVER_ITSELF.fullmatch(peer) else [(MAX_PER_PEER, lambda who, where: where == peer)]),
        ):
            times = [when for when, who, where in self._failures if matches(who, where)]
            if len(times) >= limit:
                wait = max(wait, times[-limit] + BLOCK_SECONDS - now)
            # Passwords being checked right now may turn out wrong. Otherwise many at once would slip through.
            # Without any mistake so far nobody queues, because a class may share an account and log in together.
            elif times and len(times) + sum(count for key, count in self._checking.items() if matches(*key)) >= limit:
                queue = True
        return wait, queue

    @contextmanager
    def attempt(self, name: str, peer: str) -> Iterator[None]:
        """Wrap one password check. Raises 429 when it may not take place."""
        with self._lock:
            give_up = time.monotonic() + QUEUE_SECONDS
            wait, queue = self._wait(name, peer)
            while queue and not wait and time.monotonic() < give_up:
                self._lock.wait(1)
                wait, queue = self._wait(name, peer)
            if wait > 0:
                minutes = math.ceil(wait / 60)
                raise HTTPException(
                    status_code=429,
                    detail=f"로그인에 여러 번 실패해 잠시 막았습니다. {minutes}분 뒤에 다시 시도하세요.",
                    headers={"Retry-After": str(math.ceil(wait))},
                )
            if queue:
                raise HTTPException(status_code=503, detail="로그인 요청이 몰려 있습니다. 잠시 뒤에 다시 시도하세요.")
            self._checking[(name, peer)] += 1
        wrong = False
        try:
            yield
            with self._lock:
                self._failures = [row for row in self._failures if row[1:] != (name, peer)]
        except HTTPException as exc:
            wrong = exc.status_code == 401
            raise
        finally:
            with self._lock:
                self._checking[(name, peer)] -= 1
                if self._checking[(name, peer)] <= 0:
                    del self._checking[(name, peer)]
                if wrong:
                    self._failures.append((time.monotonic(), name, peer))
                self._lock.notify_all()
