"""Checks of the papers that people sign: they are kept with a number, stay as they are, and do not disturb an older version."""

from __future__ import annotations

import sqlite3
import tempfile
import time
import unittest
from datetime import timedelta, timezone
from pathlib import Path
from unittest import mock

from backend import ledger, papers


SEOUL = timezone(timedelta(hours=9))


class Kept(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "ledger.sqlite3"
        self.book = ledger.Ledger(self.path, SEOUL)
        self.addCleanup(self.book.close)
        self.papers = papers.Papers(self.book)

    def test_each_kind_has_numbers_of_its_own(self):
        numbers = [self.papers.keep(kind, 100.0 + place, "root", {"state": "ok"}, {"says": place}) for place, kind in enumerate(["check", "check", "handover", "check"])]
        self.assertEqual(numbers, [1, 2, 1, 3])
        self.assertEqual([(row["number"], row["time"], row["by"], row["state"]) for row in self.papers.rows("check")], [(3, 103.0, "root", "ok"), (2, 101.0, "root", "ok"), (1, 100.0, "root", "ok")])
        self.assertEqual((self.papers.get("check", 2), self.papers.get("check", 9)), ({"says": 1, "number": 2, "kept": 101.0, "kept_by": "root"}, None))
        self.assertEqual((self.papers.last("handover")["says"], self.papers.last("other")), (2, None))

    def test_they_are_there_after_a_restart_and_are_never_cleaned_away(self):
        now = time.time()
        for ago in (3, 2, 1, 0):
            self.book.fill(ledger.day_of(now, SEOUL) - timedelta(days=ago), {"n1": {"up": [60.0] * 24}})
        self.papers.keep("check", now - 20 * 366 * 86400, "root", {}, {"says": "long ago"})
        self.book.clean(now)
        self.book.close()
        again = ledger.Ledger(self.path, SEOUL)
        self.addCleanup(again.close)
        self.assertEqual(papers.Papers(again).last("check")["says"], "long ago")

    def test_an_older_version_opens_the_file(self):
        """After an update is taken back. It does not know the table, and leaves it alone."""
        self.papers.keep("check", 1.0, "root", {}, {"says": "here"})
        self.book.remember("something", 5)
        self.book.close()
        older = "\n".join(line for line in ledger.TABLES.splitlines() if " papers " not in line and " dropped " not in line)
        self.assertEqual(len(ledger.TABLES.splitlines()) - len(older.splitlines()), 2)
        with mock.patch.object(ledger, "TABLES", older):
            old = ledger.Ledger(self.path, SEOUL)
            self.assertEqual(old.fact("something"), 5)
            old.remember("something", 6)
            old.clean(time.time())
            old.close()
        again = ledger.Ledger(self.path, SEOUL)
        self.addCleanup(again.close)
        self.assertEqual((papers.Papers(again).last("check")["says"], again.fact("something")), ("here", 6))

    def test_a_disk_that_is_full(self):
        self.papers.keep("check", 1.0, "root", {}, {})
        with mock.patch.object(self.book, "_open", side_effect=sqlite3.OperationalError("database or disk is full")), self.assertLogs("uvicorn.error", "WARNING"):
            self.assertIsNone(self.papers.keep("check", 2.0, "root", {}, {}))
        self.assertEqual(self.papers.keep("check", 3.0, "root", {}, {}), 2)


class Drafts(unittest.TestCase):
    def test_what_was_shown_can_be_kept_for_an_hour(self):
        drafts = papers.Drafts()
        first = drafts.add("check", {"n": 0})
        self.assertEqual((drafts.get("check", first), drafts.get("check", "made up"), drafts.get("handover", first)), ({"n": 0}, None, None))
        with mock.patch.object(papers.time, "monotonic", return_value=time.monotonic() + 3601):
            self.assertIsNone(drafts.get("check", first))
        others = [drafts.add("handover", {"n": number}) for number in range(papers.Drafts.MOST["handover"] + 1)]
        self.assertEqual([drafts.get("handover", name) for name in others[:2]], [None, {"n": 1}])
        self.assertEqual(drafts.get("check", first), {"n": 0})  # The other kind has room of its own.


if __name__ == "__main__":
    unittest.main()
