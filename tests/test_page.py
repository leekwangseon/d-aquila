"""A page that stays open during an update has to notice that the server has another one now."""

from __future__ import annotations

import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

from backend import alerts, d_aquila, report


ROOT = Path(__file__).resolve().parents[1]


class MarkOfThePage(unittest.TestCase):
    def test_the_page_and_every_answer_have_the_same(self):
        client = TestClient(d_aquila.app)
        page = client.get("/")
        self.assertIn(f'data-page="{d_aquila.PAGE_MARK}"', page.text)
        self.assertEqual(client.get("/index.html").text, page.text)
        self.assertEqual(page.text.replace(d_aquila.PAGE_MARK, "", 1), (ROOT / "index.html").read_text(encoding="utf-8"))
        self.assertIn("no-store", page.headers["cache-control"])
        with mock.patch.object(d_aquila, "session_user", lambda token: None):
            for path, status in (("/api/health", 200), ("/api/auth/me", 200), ("/api/summary", 401)):  # Whoever has to sign in again needs it most.
                answer = client.get(path)
                self.assertEqual((answer.status_code, answer.headers.get("x-aquila-page")), (status, d_aquila.PAGE_MARK), path)

    def test_another_one_after_every_change(self):
        with tempfile.TemporaryDirectory() as name:
            folder = Path(name)
            for file in d_aquila.PAGE_FILES:
                (folder / file).write_bytes((ROOT / file).read_bytes())
            self.assertEqual(d_aquila.mark_of_page(folder), d_aquila.PAGE_MARK)
            marks = {d_aquila.PAGE_MARK}
            for file in ("index.html", "racks.js", "styles.css"):
                with (folder / file).open("ab") as end:
                    end.write(b"\n")
                marks.add(d_aquila.mark_of_page(folder))
            (folder / "files.js").unlink()
            marks.add(d_aquila.mark_of_page(folder))
        self.assertEqual(len(marks), 5)


class Scripts(unittest.TestCase):
    """The scripts of the page share their names and its parts. The later one would quietly replace what the earlier one calls."""

    def setUp(self):
        self.page = (ROOT / "index.html").read_text(encoding="utf-8")

    def test_no_name_is_declared_twice(self):
        owners: dict[str, list[str]] = {}
        for file in re.findall(r'<script src="\./(\w+\.js)', self.page):
            for name in set(re.findall(r"^(?:async )?(?:function\*?|const|let|var|class) (\w+)", (ROOT / file).read_text(encoding="utf-8"), re.M)):
                owners.setdefault(name, []).append(file)
        self.assertGreater(len(owners), 300)
        self.assertEqual({name: files for name, files in owners.items() if len(files) > 1}, {})

    def test_no_part_of_the_page_has_the_id_of_another(self):
        ids = re.findall(r'\sid="([^"]+)"', self.page)
        self.assertEqual({name for name in ids if ids.count(name) > 1}, set())

    def test_every_file_of_the_page_can_be_fetched(self):
        files = set(re.findall(r'(?:src|href)="\./([\w-]+\.(?:js|css))', self.page))
        self.assertEqual(files - d_aquila.PAGE_FILES, set())
        windows = [(ROOT / "scripts" / name).read_text(encoding="utf-8") for name in ("package-windows.ps1", "package-windows-setup.ps1")]
        self.assertEqual({file for file in d_aquila.PAGE_FILES for script in windows if f'"{file};.' not in script}, set())


class TheField(unittest.TestCase):
    """The field at the top finds screens by the names that are in the menu."""

    def test_every_word_for_a_screen_belongs_to_one_of_the_menu(self):
        views = set(re.findall(r'class="nav-item[^"]*" type="button" data-view="(\w+)"', (ROOT / "index.html").read_text(encoding="utf-8")))
        table = re.search(r"^const FIND_WORDS = \{\n(.*?)^\};", (ROOT / "find.js").read_text(encoding="utf-8"), re.M | re.S).group(1)
        self.assertGreater(len(views), 8)
        self.assertEqual(set(re.findall(r"(\w+): t\(", table)) - views, set())

    def test_long_lists_get_more_time_than_the_rest(self):
        """Slurm may take ten seconds (COMMAND_TIMEOUT), and the page asks again after fifteen."""
        page = (ROOT / "app.js").read_text(encoding="utf-8")
        for path in ("/api/nodes", "/api/jobs"):
            limit = int(re.search(rf'loadOptional\("{path}", .*?, (\d+)\)', page).group(1))
            self.assertTrue(10000 < limit < 15000, path)


class CodesOfTheReport(unittest.TestCase):
    """The server sends codes and report.js has the words. A code without words would leave a gap on paper."""

    def words(self, name: str) -> set[str]:
        page = (ROOT / "report.js").read_text(encoding="utf-8")
        table = re.search(rf"^const {name} = \{{\n(.*?)^\}};", page, re.M | re.S).group(1)
        return set(re.findall(r'(?:^|[,{] ?|^  )"?([\w.-]+)"?: (?:t[(`]|\(\{|\(\) =>)', table, re.M))

    def test_every_code_has_its_words(self):
        source = (ROOT / "backend/report.py").read_text(encoding="utf-8")
        gaps = re.search(r"^def missing\(.*?^    return rows$", source, re.M | re.S).group(0)
        codes = {code for call in re.findall(r'tell\("\w+", (.*)\)', gaps) for code in re.findall(r'"((?:[a-z]+-)+[a-z]+)"', call)}
        self.assertGreater(len(codes), 15)
        self.assertEqual(codes - self.words("REPORT_MISSING"), set())
        self.assertEqual({rule.code for rule in report.RULES if rule.urgent != "plan"} - self.words("REPORT_REASONS"), set())
        self.assertEqual({kind for kind in alerts.PROBLEMS if not kind.startswith(("cluster.", "warranty."))} - self.words("REPORT_TROUBLES"), set())

    def test_every_change_has_a_name(self):
        """The change log and the report show them. A new one needs its words in AUDIT_NAMES of logs.js."""
        source = (ROOT / "backend/d_aquila.py").read_text(encoding="utf-8")
        actions = set(re.findall(r'\baudit\(\s*"([\w.]+)"', source)) | set(re.findall(r'save_upkeep\(user, "([\w.]+)"', source))
        self.assertGreater(len(actions), 20)
        self.assertEqual(actions - set(report.names_of_actions()), set())

class Troubles(unittest.TestCase):
    """troubles.js knows what to do about each kind of problem, and puts the words of Slurm into plain ones."""

    script = (ROOT / "troubles.js").read_text(encoding="utf-8")

    def test_only_kinds_that_there_are(self):
        named = set(re.findall(r'"((?:node|slurm|server|gpu|room|disk|part|storage|link|clock|target|aquila|cluster)\.[a-z]+)"', self.script))
        self.assertGreater(len(named), 10)
        self.assertEqual(named - set(alerts.PROBLEMS), set())

    def test_the_sentence_that_the_page_takes_apart(self):
        pattern = re.search(r"const found = /(\^.*\$)/s\.exec\(detail\)", self.script)[1]
        for state, reason in (("IDLE+DRAIN", "disk check"), ("DOWN*", "(null)"), ("DOWN+NOT_RESPONDING", "Not responding")):
            found = alerts.judge_nodes([{"name": "node01", "state": state, "reason": reason}])
            for problem in found.bad:
                parts = re.match(pattern, problem.detail, re.S)
                self.assertEqual((parts[2], parts[3]), (state, None if reason == "(null)" else reason), problem.detail)


if __name__ == "__main__":
    unittest.main()
