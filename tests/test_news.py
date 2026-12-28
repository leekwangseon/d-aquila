"""Checks of "이번 업데이트로 바뀐 점": the entries themselves, who sees them, and that nobody sees them twice."""

from __future__ import annotations

import errno
import json
import re
import shutil
import subprocess
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

from backend import d_aquila, news, version
from tests.test_watched_services import BROWSER, ROLES, part


ROOT = Path(__file__).resolve().parents[1]
ENTRIES = [{"id": name, "day": "2027-01-02", "go": "care:links", "ko": {"title": f"{name} 새 일", "text": "켜세요."}, "en": {"title": f"New: {name}", "text": "Switch it on."}} for name in ("c", "b", "a")]


class TheEntries(unittest.TestCase):
    def test_each_can_be_read_and_leads_somewhere(self):
        page, rows = (ROOT / "index.html").read_text(encoding="utf-8"), news.written()
        self.assertTrue(rows)
        self.assertLessEqual(len(rows), 20)  # Old ones go when new ones come.
        self.assertEqual(len({row["id"] for row in rows}), len(rows))
        self.assertEqual([row["day"] for row in rows], sorted((row["day"] for row in rows), reverse=True))
        for row in rows:
            with self.subTest(row["id"]):
                self.assertEqual(set(row), {"id", "day", "go", "ko", "en"})
                date.fromisoformat(row["day"])
                kind, _, place = row["go"].partition(":")
                self.assertIn(f'{ {"care": "data-care", "view": "data-view"}[kind] }="{place}"', page)
                for language in ("ko", "en"):
                    self.assertEqual(set(row[language]), {"title", "text"})
                    self.assertLessEqual(len(row[language]["title"]), 110)
                    self.assertNotRegex("".join(row[language].values()), "[\u2013\u2014]")
                self.assertRegex(row["ko"]["title"], "[가-힣]")
                self.assertNotRegex("".join(row["en"].values()), "[가-힣]")

    def test_a_file_that_cannot_be_read_stops_nothing(self):
        with self.assertLogs("uvicorn.error", "WARNING"):
            self.assertEqual(news.written(ROOT / "not-there.json"), [])

    def test_how_old_a_version_is(self):
        self.assertEqual([news.days_old(day, date(2027, 7, 1)) for day in ("2027-01-02", "2027-01-03", "2028-01-01", "?")], [180, None, None, None])


class WhoSeesThem(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "news.json"
        self.news = self.start()

    def start(self, entries=ENTRIES, fresh=False):
        found = news.News(entries, self.path, d_aquila.NEWS.save)
        found.begin(fresh)
        return found

    def new(self, found=None):
        return [row["id"] for row in (found or self.news).rows() if row["new"]]

    def test_once_and_never_again(self):
        self.assertEqual(self.new(), ["c", "b", "a"])  # An installation that is older than this page.
        self.news.read(["b", "a", "unknown"])
        self.assertEqual((self.new(), self.new(self.start()), self.new(self.start(fresh=True))), (["c"], ["c"], ["c"]))
        older = self.start(ENTRIES[2:])
        older.read(["a"])
        self.assertEqual(self.new(self.start()), ["c"])  # Back to an older version, and on to this one again.

    def test_a_new_installation_begins_without_any(self):
        self.assertEqual(self.new(self.start(fresh=True)), [])
        later = [{**ENTRIES[0], "id": "d"}, *ENTRIES]
        self.assertEqual(self.new(self.start(later)), ["d"])

    def test_a_broken_file_shows_them_once_more(self):
        for text in ("{", "[]", '{"read": 5}'):
            self.path.write_text(text, encoding="utf-8")
            self.assertEqual(self.new(), ["c", "b", "a"])
        self.news.read(["a"])
        self.assertEqual(self.new(), ["c", "b"])

    def test_a_disk_that_is_full(self):
        """The answer was that all is well, and the card came back at once, as often as somebody pressed."""
        full = mock.Mock(side_effect=OSError(errno.ENOSPC, "No space left on device"))
        self.news.save = full
        with mock.patch.object(d_aquila, "NEWS", self.news), mock.patch.object(d_aquila, "session_user", lambda name: name), mock.patch.object(d_aquila, "refuse_reader", lambda *_: None), \
             mock.patch.object(d_aquila, "has_permission", lambda user, wanted: True):
            answer = TestClient(d_aquila.app, cookies={d_aquila.SESSION_COOKIE: "admin"}).post("/api/news", json={"read": ["a"]})
        self.assertEqual(answer.status_code, 507)
        self.assertIn("가득 찼습니다", answer.json()["detail"])
        with self.assertLogs("uvicorn.error", "WARNING"):
            news.News(ENTRIES, self.path, full).begin(fresh=True)  # D-aquila starts all the same.

    def test_only_administrators(self):
        with mock.patch.object(d_aquila, "NEWS", self.news), mock.patch.object(d_aquila, "session_user", lambda name: name), mock.patch.object(d_aquila, "refuse_reader", lambda *_: None), \
             mock.patch.object(d_aquila, "has_permission", lambda user, wanted: wanted in ROLES.get(user, set())), mock.patch.object(d_aquila, "OWN_VERSION", version.Version("2020-01-01", "abcdef12")):
            def ask(role, **more):
                return TestClient(d_aquila.app, cookies={d_aquila.SESSION_COOKIE: role}).request("POST" if more else "GET", "/api/news", **({"json": more} if more else {}))

            for role in ("viewer", "user"):
                self.assertEqual((ask(role).status_code, ask(role, read=["a"]).status_code), (403, 403))
            self.assertEqual([row["new"] for row in ask("admin", read=["c"]).json()["entries"]], [False, True, True])
            self.assertGreater(ask("admin").json()["old"], 1000)
            with mock.patch.object(d_aquila, "OWN_VERSION", None):
                self.assertIsNone(ask("admin").json()["old"])


@unittest.skipUnless(shutil.which("node"), "needs node")
class OnTheScreen(unittest.TestCase):
    def run_page(self, commands: str):
        program = "\n".join([
            re.sub(r"const drawCare = .*\n", "", BROWSER), part("settings.js", "CARE_MARKS", "careMark", "careRow"), 'const LANGUAGE = "ko", currentUser = { username: "alice" }, views = []; const openView = (view) => views.push(view);',
            (ROOT / "news.js").read_text(encoding="utf-8"), f"const rows = (...read) => ({{ old: read.length ? 200 : null, entries: {json.dumps(ENTRIES)}.map((row) => ({{ ...row, new: !read.includes(row.id) }})) }});",
            f"(async () => {{ {commands} }})().then((found) => console.log(JSON.stringify(found)));",
        ])
        done = subprocess.run(["node", "-"], input=program, capture_output=True, encoding="utf-8", timeout=30)
        self.assertEqual((done.returncode, done.stderr), (0, ""), done.stdout)
        return json.loads(done.stdout)

    def test_the_card(self):
        seen, sent, views = self.run_page("""
              const seen = [], look = () => seen.push([pieces.newsPanel.hidden, (pieces.newsRows.html.match(/[abc] 새 일/g) || []).join(), pieces.newsAgain.hidden, pieces.newsOld.hidden]);
              answer = rows("a"); resetNews(); look(); await 0; await 0; await 0; look();
              answer = rows("a", "b", "c"); await heard["newsDone click"](); look();
              heard["newsAgain click"](); look(); await heard["newsDone click"](); look();
              mine = false; resetNews(); await 0; await 0; look();
              return [seen, sent, views];""")
        self.assertEqual(seen, [
            [True, "", True, True], [False, "c 새 일,b 새 일", False, False], [True, "", False, False], [False, "c 새 일,b 새 일,a 새 일", False, False], [True, "", False, False], [True, "", True, True],
        ])
        self.assertEqual((sent, views), ([["/api/news"], ["/api/news", {"read": ["c", "b"]}]], ["overview"]))

    def test_one_press_is_for_all_of_them(self):
        first, folded, sent, everything = self.run_page("""
          answer = { entries: Array.from({ length: 7 }, (_, index) => ({ ...rows().entries[0], id: `n${index}` })) }; resetNews(); await 0; await 0; await 0;
          const count = (html) => (html.match(/[abc] 새 일/g) || []).length, [open, fold] = pieces.newsRows.html.split("<details"), said = fold.includes("2개 더 보기") && count(fold);
          await heard["newsDone click"](); const names = sent.at(-1)[1].read; heard["newsAgain click"](); return [count(open), said, names, [count(pieces.newsRows.html), pieces.newsRows.html.includes("<details")]];""")
        self.assertEqual((first, folded, sent, everything), (5, 2, [f"n{number}" for number in range(7)], [7, False]))

    def test_why_it_could_not_be_written_down(self):
        failed, again = self.run_page("""
          answer = rows("a"); resetNews(); await 0; await 0; await 0;
          const seen = [], look = () => seen.push([pieces.newsPanel.hidden, pieces.newsRows.html.includes('role="alert">저장 공간이 가득'), (pieces.newsRows.html.match(/[abc] 새 일/g) || []).length, pieces.newsDone.disabled]);
          answer = { then: (_, fail) => fail(new Error("저장 공간이 가득 찼습니다.")) }; await heard["newsDone click"](); look();
          answer = rows("a", "b", "c"); await heard["newsDone click"](); look(); return seen;""")
        self.assertEqual((failed, again), ([False, True, 2, False], [True, False, 0, False]))


if __name__ == "__main__":
    unittest.main()
