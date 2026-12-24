"""A page that stays open during an update has to notice that the server has another one now."""

from __future__ import annotations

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


if __name__ == "__main__":
    unittest.main()
