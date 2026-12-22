"""Checks of the file helper in a temporary folder. They need Linux, but neither root nor Slurm."""

import io
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend import user_files as files  # noqa: E402


@unittest.skipIf(os.name == "nt", "the helper runs on Linux")
class FileHelper(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(os.path.realpath(folder.name)) / "home" / "user"
        self.home.mkdir(parents=True)

    def write(self, path, data, size=None, **options):
        request = {"path": str(path), "size": len(data) if size is None else size, **options}
        with mock.patch.object(files.sys, "stdin", mock.Mock(buffer=io.BytesIO(data))):
            return files.write_file(request)

    def refused(self, kind, function, *args, **options):
        with self.assertRaises(files.Refused) as caught:
            function(*args, **options)
        self.assertEqual(caught.exception.answer["error"], kind)

    def test_existing_file_is_replaced_only_on_request(self):
        path = self.home / "a.txt"
        self.write(path, b"one")
        self.refused("exists", self.write, path, b"two")
        self.assertEqual(path.read_bytes(), b"one")
        self.write(path, b"two", overwrite=True)
        self.assertEqual(path.read_bytes(), b"two")

    def test_broken_upload_keeps_the_old_file(self):
        path = self.home / "a.txt"
        self.write(path, b"old")
        self.refused("incomplete", self.write, path, b"ne", size=100, overwrite=True)
        self.assertEqual(path.read_bytes(), b"old")
        self.assertEqual(os.listdir(self.home), ["a.txt"])

    def test_change_by_someone_else_is_noticed(self):
        path = self.home / "a.txt"
        version = self.write(path, b"mine")["version"]
        path.write_bytes(b"theirs")
        self.refused("changed", self.write, path, b"mine again", overwrite=True, version=version)
        self.assertEqual(path.read_bytes(), b"theirs")

    def test_saving_keeps_mode_and_link(self):
        path = self.home / "run.sh"
        path.write_text("old")
        path.chmod(0o750)
        link = self.home / "link.sh"
        link.symlink_to(path)
        self.write(link, b"new", overwrite=True)
        self.assertTrue(link.is_symlink())
        self.assertEqual((path.read_bytes(), path.stat().st_mode & 0o777), (b"new", 0o750))

    def test_only_whole_utf8_text_is_edited(self):
        path = self.home / "a.txt"
        path.write_bytes("한글".encode("cp949"))
        self.refused("not_text", files.read_text, {"path": str(path), "limit": 100})
        path.write_bytes(b"a\0b")
        self.refused("not_text", files.read_text, {"path": str(path), "limit": 100})
        path.write_bytes(b"x" * 101)
        self.refused("too_big", files.read_text, {"path": str(path), "limit": 100})

    def test_home_is_never_deleted_or_moved(self):
        (self.home / "keep").touch()
        door = self.home.parent.parent / "door"
        door.symlink_to(self.home.parent)
        for path in (self.home, self.home.parent, door / "user", Path("/")):
            request = {"path": str(path), "home": str(self.home), "recursive": True, "target": "/tmp/x"}
            self.refused("protected", files.delete, request)
            self.refused("protected", files.move, request)
        self.assertTrue((self.home / "keep").exists())

    def test_deleting_does_not_follow_links(self):
        outside = self.home / "outside"
        outside.mkdir()
        (outside / "keep").touch()
        inside = self.home / "inside"
        inside.mkdir()
        (inside / "link").symlink_to(outside)
        files.delete({"path": str(inside), "home": str(self.home), "recursive": True})
        self.assertFalse(inside.exists())
        self.assertTrue((outside / "keep").exists())

    def test_moving_never_replaces(self):
        for name in ("a", "b"):
            (self.home / name).write_text(name)
        request = {"path": str(self.home / "a"), "target": str(self.home / "b"), "home": str(self.home)}
        self.refused("exists", files.move, request)
        self.assertEqual((self.home / "b").read_text(), "b")


if __name__ == "__main__":
    unittest.main()
