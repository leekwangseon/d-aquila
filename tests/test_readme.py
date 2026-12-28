"""What the README points at has to be there: its own chapters, the pictures, and the files of the repository."""

import re
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
README = (ROOT / "README.md").read_text(encoding="utf-8")
TEXT = re.sub(r"^```.*?^```", "", README, flags=re.DOTALL | re.MULTILINE)  # A "#" there begins a comment, not a chapter.


def anchor(title: str) -> str:
    """How GitHub names a chapter in a link."""
    title = re.sub(r"\[([^\]]*)\]\([^)]*\)|`", r"\1", title)
    return re.sub(r"[^\w\- ]", "", title.strip().lower()).replace(" ", "-")


class ReadmeTests(unittest.TestCase):
    def test_every_link_leads_somewhere(self):
        chapters = [anchor(title) for title in re.findall(r"^#+ (.+)$", TEXT, flags=re.MULTILINE)]
        links = re.findall(r"\]\(#([^)]+)\)", TEXT)
        self.assertGreater(len(links), 40)
        self.assertEqual(sorted(set(links) - set(chapters)), [])
        self.assertEqual(sorted({name for name in links if chapters.count(name) > 1}), [])  # Then GitHub would open the first of them.

    def test_the_files_are_there(self):
        files = [name for name in re.findall(r'(?:\]\(|src=")([^)"#]+)', TEXT) if "://" not in name]
        self.assertGreater(len(files), 4)
        self.assertEqual([name for name in files if not (ROOT / name).is_file()], [])

    def test_the_pictures_are_only_for_readers_of_this_page(self):
        """Nobody waits for them during an installation, and every copy of the repository holds them for good."""
        self.assertIn("docs", (ROOT / ".dockerignore").read_text(encoding="utf-8").split())
        self.assertLess(sum(file.stat().st_size for file in (ROOT / "docs").iterdir()), 1_000_000)


if __name__ == "__main__":
    unittest.main()
