"""Papers that people sign: kept with a number, and never changed or thrown away again.

They stand in the ledger, so the nightly copy has them as well. The kinds are "check", an inspection (inspection.py), and "handover", the paper about what
was handed over (handover.py). ledger.clean() does not know this table, and there is no way here to change a paper or to take one out.
"""

from __future__ import annotations

import json
import secrets
import sqlite3
import threading
import time
import zlib
from collections.abc import Mapping
from typing import Any, Literal

from pydantic import BaseModel, Field

from backend.ledger import Ledger


Row = dict[str, Any]
Kind = Literal["check", "handover"]

CHECK, HANDOVER = "check", "handover"
NOT_WRITTEN = "보관하지 못했습니다. 서버의 디스크가 가득 찼거나 읽기 전용인지 확인하세요."
NOT_THERE = "보관한 문서를 찾지 못했습니다."


class Typed(BaseModel):
    """What people wrote on an inspection. Whoever wants to sign by hand leaves it empty."""

    remark: str = Field(default="", max_length=2000)
    by: str = Field(default="", max_length=60)
    seen: str = Field(default="", max_length=60)


class CheckRequest(BaseModel):
    id: str = Field(min_length=1, max_length=64)
    typed: Typed = Typed()


class Papers:
    def __init__(self, book: Ledger) -> None:
        self.book = book

    def keep(self, kind: str, when: float, by: str, brief: Mapping[str, Any], paper: Mapping[str, Any]) -> int | None:
        """Returns its number. brief: what the list of the papers shows of it. None: it could not be written."""
        words = lambda value: json.dumps(value, ensure_ascii=False)

        def work(db: sqlite3.Connection) -> int:
            number = db.execute("SELECT COALESCE(MAX(number), 0) + 1 FROM papers WHERE kind = ?", (kind,)).fetchone()[0]
            db.execute("INSERT INTO papers VALUES (?, ?, ?, ?, ?, ?)", (kind, number, when, by, words(brief), zlib.compress(words({**paper, "number": number, "kept": when, "kept_by": by}).encode(), 9)))
            return number

        return self.book.write(work)

    def rows(self, kind: str) -> list[Row]:
        """The newest first."""
        return [{"number": number, "time": when, "by": by, **json.loads(brief)} for number, when, by, brief in self.book.read("SELECT number, time, user, brief FROM papers WHERE kind = ? ORDER BY number DESC", (kind,))]

    def get(self, kind: str, number: int) -> Row | None:
        rows = self.book.read("SELECT data FROM papers WHERE kind = ? AND number = ?", (kind, number))
        return json.loads(zlib.decompress(rows[0][0])) if rows else None

    def last(self, kind: str) -> Row | None:
        rows = self.book.read("SELECT data FROM papers WHERE kind = ? ORDER BY number DESC LIMIT 1", (kind,))
        return json.loads(zlib.decompress(rows[0][0])) if rows else None


class Drafts:
    """What was shown to people, and may be kept. The page sends only the name of it, so nobody can put a paper there that D-aquila did not write.

    Whoever keeps one writes its number into it, so that pressing twice does not make two papers. Each kind has room of its own, so that many looks at
    one of them do not take away the draft of the other that somebody is filling in.
    """

    MOST: Mapping[str, int] = {CHECK: 60, HANDOVER: 20}  # The one about a handover has every disk and part in it.
    GOOD_FOR = 3600.0

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._known: dict[str, dict[str, tuple[float, Row]]] = {kind: {} for kind in self.MOST}

    def add(self, kind: str, paper: Row) -> str:
        name = secrets.token_hex(8)
        with self._lock:
            known = self._known[kind]
            known[name] = (time.monotonic(), paper)
            for old in list(known)[:-self.MOST[kind]]:
                del known[old]
        return name

    def get(self, kind: str, name: str) -> Row | None:
        with self._lock:
            made, paper = self._known[kind].get(name, (0.0, None))
            return paper if paper is not None and time.monotonic() - made < self.GOOD_FOR else None
