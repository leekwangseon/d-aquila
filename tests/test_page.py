"""A page that stays open during an update has to notice that the server has another one now."""

from __future__ import annotations

import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

from backend import d_aquila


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


if __name__ == "__main__":
    unittest.main()
