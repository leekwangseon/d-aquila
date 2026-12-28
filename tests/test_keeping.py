"""The copies of everything that D-aquila knows, the way back, and which version it is."""

from __future__ import annotations

import contextlib
import gzip
import hashlib
import io
import json
import os
import sqlite3
import tarfile
import tempfile
import threading
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

try:
    from fastapi.testclient import TestClient
except (ImportError, RuntimeError) as exc:
    raise unittest.SkipTest(f"needs httpx: {exc}") from exc

from backend import d_aquila, keeping, language, version


OLD, NEW = version.read("2026-01-02 aaaaaaa1 1767300000"), version.read("2026-01-02 bbbbbbb2 1767310000")


class Versions(unittest.TestCase):
    def test_only_what_is_written_is_believed(self):
        self.assertEqual(version.read("2026-12-25 a304ab30 1766624000\n").shown, "2026-12-25 · a304ab30")
        self.assertEqual(version.read("2026-12-25 a304ab30 changed").shown, "2026-12-25 · a304ab30+")
        for text in ("$Format:%cs %h %ct$", "unknown", "", None, 7, "2026-12-25 <b>x</b>", "2026-12-25 a304ab30 1766624000\nmore"):
            self.assertIsNone(version.read(text), text)

    def test_which_one_is_older(self):
        self.assertEqual([version.compare(OLD, NEW), version.compare(NEW, OLD), version.compare(None, OLD), version.compare(OLD, None)], ["older", "newer", "", ""])
        self.assertEqual(version.compare(version.read("2026-01-02 aaaaaaa1234"), OLD), "same")  # Git may write more or fewer letters.
        self.assertEqual(version.compare(version.read("2026-01-02 aaaaaaa1 1767300000 changed"), OLD), "other")
        self.assertEqual(version.compare(version.read("2026-01-02 ccccccc3"), OLD), "other")  # The same day, and nobody knows the hour.

    def test_a_line_can_be_read_again(self):
        for text in ("2026-12-25 a304ab30 1766624000 changed", "2026-12-25 a304ab30"):
            self.assertEqual(version.read(version.read(text).line), version.read(text))

    def test_the_file_is_filled_in_by_github(self):
        self.assertEqual((d_aquila.ROOT / "VERSION").read_text(encoding="utf-8").strip(), "$Format:%cs %h %ct$")
        self.assertRegex((d_aquila.ROOT / ".gitattributes").read_text(encoding="utf-8"), r"(?m)^VERSION .*\bexport-subst$")


class WithAFolder(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        room = mock.patch.object(keeping, "FREE", 0)
        room.start()
        self.addCleanup(room.stop)
        self.fill("first")

    def fill(self, word: str) -> None:
        (self.folder / "d-aquila-config.json").write_text(json.dumps({"word": word}), encoding="utf-8")
        (self.folder / "audit.log").write_text(f"{word}\n", encoding="utf-8")
        (self.folder / "submissions").mkdir(exist_ok=True)
        (self.folder / "submissions" / f"{word}.sh").write_text(word, encoding="utf-8")
        with sqlite3.connect(self.folder / "ledger.sqlite3") as book:
            book.execute("PRAGMA journal_mode=WAL")
            book.execute("CREATE TABLE IF NOT EXISTS words (word)")
            book.execute("INSERT INTO words VALUES (?)", (word,))
        book.close()

    def state(self) -> tuple:
        with sqlite3.connect(self.folder / "ledger.sqlite3") as book:
            words = [row[0] for row in book.execute("SELECT word FROM words")]
        book.close()
        return json.loads((self.folder / "d-aquila-config.json").read_text(encoding="utf-8"))["word"], sorted(path.name for path in (self.folder / "submissions").iterdir()), words

    def inside(self, copy: Path) -> dict[str, bytes]:
        with tarfile.open(copy) as archive:
            return {member.name: archive.extractfile(member).read() for member in archive}

    def take(self, data: bytes, own=OLD):
        return keeping.take(io.BytesIO(data), self.folder, own)


class Making(WithAFolder):
    def test_everything_is_in_it_but_what_must_not(self):
        for name in ("backups/before-update/secret", "tls/ca.key", "exporters/scripts/x.sh", "last-seen", "new-address", "alerts.json.tmp", ".hidden", "clusters.broken", "care.json"):
            (self.folder / name).parent.mkdir(parents=True, exist_ok=True)
            (self.folder / name).write_text("x", encoding="utf-8")
        copy = keeping.make(self.folder, "night", OLD)
        inside = self.inside(copy)
        self.assertEqual(set(inside), {"about.json", "audit.log", "care.json", "d-aquila-config.json", "ledger.sqlite3", "submissions/first.sh"})
        about = json.loads(inside["about.json"])
        self.assertEqual((about["program"], about["form"], about["version"], about["left_out"], len(about["files"])), ("D-aquila", 1, OLD.line, [], 5))
        if os.name == "posix":
            self.assertEqual((copy.stat().st_mode & 0o777, copy.parent.stat().st_mode & 0o777), (0o600, 0o700))

    def test_a_database_is_whole_while_somebody_writes(self):
        writer = sqlite3.connect(self.folder / "ledger.sqlite3")
        self.addCleanup(writer.close)
        writer.execute("INSERT INTO words VALUES ('only in the wal')")
        writer.commit()
        writer.execute("INSERT INTO words VALUES ('not finished')")
        inside = self.inside(keeping.make(self.folder, "night", OLD))
        writer.rollback()
        (self.folder / "copy.db").write_bytes(inside["ledger.sqlite3"])
        copy = sqlite3.connect(self.folder / "copy.db")
        self.addCleanup(copy.close)
        self.assertEqual([row[0] for row in copy.execute("SELECT word FROM words")], ["first", "only in the wal"])
        writer.execute("INSERT INTO words VALUES ('still works')")
        writer.commit()

    def test_a_broken_database_does_not_cost_the_rest(self):
        (self.folder / "metrics.sqlite3").write_bytes(b"no database at all" * 100)
        with self.assertLogs(keeping.log, "WARNING"):
            inside = self.inside(keeping.make(self.folder, "night", OLD))
        self.assertEqual(json.loads(inside["about.json"])["left_out"], ["metrics.sqlite3"])
        self.assertIn("audit.log", inside)
        self.assertNotIn("metrics.sqlite3", inside)

    def test_the_last_whole_copy_stays_while_a_database_is_damaged(self):
        """One bad page is enough. After seven nights no copy had the ledger any more, and nobody had been told."""
        folder, nightly = self.folder / "backups", keeping.Nightly(lambda: self.folder, OLD, None)
        name = lambda day: folder / f"d-aquila-202601{day:02}-030000-night.tar.gz"
        self.assertIsNone(nightly.damaged)
        nightly.make("night").rename(name(1))
        self.assertEqual(nightly.damaged, [])
        (self.folder / "ledger.sqlite3").write_bytes(b"no database at all" * 100)
        with self.assertLogs(keeping.log, "WARNING"):
            nightly.make("night").rename(name(2))
            for day in range(3, 11):
                (name(day)).write_bytes(name(2).read_bytes())
            newest = nightly.make("night")
        self.assertEqual((nightly.damaged, nightly.trouble), (["ledger.sqlite3"], ""))
        self.assertEqual({copy["name"] for copy in keeping.copies(self.folder)}, {newest.name, name(1).name, *(name(day).name for day in range(5, 11))})
        (self.folder / "ledger.sqlite3").unlink()
        self.fill("mended")
        nightly.make("night")
        self.assertEqual((nightly.damaged, name(1).exists()), ([], False))

    def test_the_list_says_what_a_copy_lacks(self):
        """The settings page called the newest one good, also when the ledger was not in it any more."""
        listed = lambda: [(copy["name"], copy["without"]) for copy in keeping.copies(self.folder)]  # noqa: E731
        folder = self.folder / "backups"
        old = keeping.make(self.folder, "night", OLD)
        old = old.rename(folder / "d-aquila-20260101-030000-night.tar.gz")  # As a version left it that did not write this down.
        self.assertEqual(listed(), [(old.name, None)])
        for name in ("ledger.sqlite3", "metrics.sqlite3"):
            (self.folder / name).write_bytes(b"no database at all" * 100)
        with self.assertLogs(keeping.log, "WARNING"):
            bad = keeping.make(self.folder, "night", OLD)
        self.assertEqual(listed(), [(bad.name, ["ledger.sqlite3", "metrics.sqlite3"]), (old.name, [])])
        with self.assertLogs(keeping.log, "WARNING"), mock.patch.object(keeping, "missing_in", side_effect=AssertionError("read again")):
            keeping.make(self.folder, "hand", OLD)
        (folder / "left-out.json").write_text("{", encoding="utf-8")
        self.assertEqual({without for _, without in listed()}, {None})
        for path in folder.glob("d-aquila-*"):
            path.unlink()
        (self.folder / "ledger.sqlite3").unlink(), (self.folder / "metrics.sqlite3").unlink()
        good = keeping.make(self.folder, "night", OLD)
        self.assertEqual((listed(), json.loads((folder / "left-out.json").read_text(encoding="utf-8"))), ([(good.name, [])], {good.name: []}))

    def test_without_room_nothing_is_left_behind(self):
        with mock.patch.object(keeping.shutil, "disk_usage", return_value=mock.Mock(free=5)), self.assertRaises(keeping.Trouble) as refused:
            keeping.make(self.folder, "night", OLD)
        self.assertEqual(str(refused.exception), keeping.NO_ROOM)
        with mock.patch.object(keeping, "put_in", side_effect=OSError(28, "No space left on device")), self.assertLogs(keeping.log, "WARNING"), self.assertRaises(keeping.Trouble):
            keeping.make(self.folder, "night", OLD)
        self.assertEqual(list((self.folder / "backups").iterdir()), [])

    def test_seven_nights_stay_and_only_our_files_go(self):
        folder = self.folder / "backups"
        folder.mkdir()
        for day in range(1, 11):
            (folder / f"d-aquila-202601{day:02}-030000-night.tar.gz").write_bytes(b"x")
        for name in ("d-aquila-20250101-030000-before.tar.gz", "mine.tar.gz", "d-aquila-notes.txt"):
            (folder / name).write_bytes(b"x")
        keeping.make(self.folder, "night", OLD)
        names = {path.name for path in folder.iterdir()}
        self.assertEqual(sum(name.endswith("night.tar.gz") for name in names), 7)
        self.assertIn("d-aquila-20260110-030000-night.tar.gz", names)
        self.assertLessEqual({"d-aquila-20250101-030000-before.tar.gz", "mine.tar.gz", "d-aquila-notes.txt"}, names)

    def test_once_a_night(self):
        nightly = keeping.Nightly(lambda: self.folder, OLD, None)
        today = datetime.now()
        with mock.patch.object(nightly, "make", side_effect=keeping.Trouble(keeping.NO_ROOM)) as make, self.assertLogs(keeping.log, "WARNING"):
            nightly.look(today.replace(hour=2))
            make.assert_not_called()
            nightly.look(today.replace(hour=5))
            nightly.look(today.replace(hour=5))  # Not again within the hour.
            self.assertEqual((make.call_count, nightly.trouble), (1, keeping.NO_ROOM))
        nightly._again = 0
        nightly.look(today.replace(hour=6))
        self.assertEqual((nightly.trouble, len(keeping.copies(self.folder))), ("", 1))
        nightly._again = 0
        with mock.patch.object(nightly, "make") as make:
            nightly.look(today.replace(hour=23))
            make.assert_not_called()

    def test_two_at_once(self):
        nightly = keeping.Nightly(lambda: self.folder, OLD, None)
        inside, go = threading.Event(), threading.Event()

        def slowly(*_):
            inside.set()
            go.wait(5)

        with mock.patch.object(keeping, "make", side_effect=slowly):
            first = threading.Thread(target=nightly.make, args=("hand",))
            first.start()
            inside.wait(5)
            with self.assertRaises(keeping.Trouble):
                nightly.make("hand")
            go.set()
            first.join()
            nightly.make("hand")


class Returning(WithAFolder):
    def setUp(self):
        super().setUp()
        self.copy = keeping.make(self.folder, "night", OLD).read_bytes()
        self.fill("second")
        self.later = self.state()
        self.assertEqual(self.later, ("second", ["first.sh", "second.sh"], ["first", "second"]))

    def test_there_and_back(self):
        writer = sqlite3.connect(self.folder / "ledger.sqlite3")  # Left as after a power failure, with a -wal that belongs to the old file.
        writer.execute("INSERT INTO words VALUES ('third')")
        writer.commit()
        (self.folder / "last-seen").write_text("5", encoding="utf-8")
        about, before = self.take(self.copy)
        self.assertEqual((about["version"], keeping.NAME.fullmatch(before.name)[3]), (OLD.line, "before"))
        self.assertEqual(json.loads((self.folder / "d-aquila-config.json").read_text())["word"], "second")  # Nothing changed yet.
        with self.assertRaises(keeping.Trouble):
            self.take(self.copy)  # A second one before the first is done.
        with self.assertLogs(keeping.log, "WARNING"):
            self.assertEqual(keeping.finish(self.folder)["before"], before.name)
        writer.close()
        self.assertEqual(self.state(), ("first", ["first.sh"], ["first"]))
        self.assertTrue((self.folder / "last-seen").exists())
        self.assertFalse((self.folder / keeping.RESTORE).exists())
        self.assertIsNone(keeping.finish(self.folder))
        self.take(before.read_bytes())
        with self.assertLogs(keeping.log, "WARNING"):
            keeping.finish(self.folder)
        self.assertEqual(self.state()[2], ["first", "second", "third"])

    @unittest.skipUnless(os.name == "posix", "needs rights")
    def test_who_may_read_a_file_stays(self):
        """The own Prometheus runs as another user."""
        targets = self.folder / "prometheus" / "file_sd" / "node-exporter.json"
        targets.parent.mkdir(parents=True)
        targets.write_text("[]", encoding="utf-8")
        targets.chmod(0o644)
        (self.folder / "audit.log").chmod(0o600)
        copy = keeping.make(self.folder, "hand", OLD).read_bytes()
        keeping.shutil.rmtree(self.folder / "prometheus")
        self.take(copy)
        with self.assertLogs(keeping.log, "WARNING"):
            keeping.finish(self.folder)
        self.assertEqual([path.stat().st_mode & 0o777 for path in (targets, targets.parent, self.folder / "audit.log")], [0o644, 0o755, 0o600])

    def test_a_power_failure_at_any_moment(self):
        """However far the exchange came, the next start ends it."""
        self.take(self.copy)
        rename, steps = os.replace, 0
        while steps < 60:
            left = iter([True] * steps + [False])

            def until(source, target):
                if not next(left, False):
                    raise SystemError("the power is gone")
                rename(source, target)

            steps += 1
            with mock.patch.object(keeping.os, "replace", side_effect=until):
                try:
                    with self.assertLogs(keeping.log, "WARNING"):
                        keeping.finish(self.folder)
                    break
                except (SystemError, AssertionError):
                    continue
        self.assertEqual(self.state(), ("first", ["first.sh"], ["first"]))
        self.assertGreater(steps, 3)

    def refused(self, data: bytes, own=OLD) -> str:
        with self.assertRaises(keeping.Trouble) as refused:
            self.take(data, own)
        self.assertFalse((self.folder / keeping.RESTORE).exists())
        self.assertIsNone(keeping.finish(self.folder))
        self.assertEqual(self.state(), self.later)
        return str(refused.exception)

    def test_a_copy_that_is_cut_off_or_changed(self):
        for length in (30, len(self.copy) // 2, len(self.copy) - 1):
            self.assertEqual(self.refused(self.copy[:length]), keeping.BROKEN, length)
        plain = bytearray(gzip.decompress(self.copy))
        at = plain.index(b"first\n")
        plain[at:at + 5] = b"FIRST"
        self.assertEqual(self.refused(gzip.compress(bytes(plain))), keeping.BROKEN)

    def archive(self, *members: tuple[str, bytes], kind: bytes = tarfile.REGTYPE) -> bytes:
        data = io.BytesIO()
        with tarfile.open(fileobj=data, mode="w:gz") as archive:
            for name, content in members:
                member = tarfile.TarInfo(name)
                member.size, member.type = len(content), kind
                member.linkname = "/etc/passwd" if kind == tarfile.SYMTYPE else ""
                archive.addfile(member, io.BytesIO(content))
        return data.getvalue()

    def test_files_of_others(self):
        about = json.dumps({"program": "D-aquila", "form": 1, "files": []}).encode()
        for data in (b"", b"hello", gzip.compress(b"hello"), self.archive(), self.archive(("../../etc/evil", b"x")), self.archive(("/etc/evil", b"x")), self.archive(("a/.restore/go", b"x")),
                     self.archive(("link", b""), kind=tarfile.SYMTYPE), self.archive(("about.json", about), ("more", b"x")), self.archive(("about.json", b"[]")), self.archive(("about.json", b'{"program": "X"}'))):
            self.assertIn(self.refused(data), (keeping.NOT_OURS, keeping.BROKEN), data[:40])
        self.assertEqual(self.refused(self.archive(("notes.txt", b"x"))), keeping.NOT_OURS)
        for odd in (None, 7, [7], [{"name": 1}]):
            self.assertEqual(self.refused(self.archive(("about.json", json.dumps({"program": "D-aquila", "form": 1, "files": odd}).encode()))), keeping.BROKEN)

    def packed(self, files: dict[str, bytes], **more) -> bytes:
        rows = [{"name": name, "size": len(content), "sha256": hashlib.sha256(content).hexdigest()} for name, content in files.items()]
        return self.archive(*files.items(), ("about.json", json.dumps({"program": "D-aquila", "form": 1, "made": "2026-12-27T03:01:05+09:00", "files": rows, **more}).encode()))

    THEIRS = ("backups/before-update/files/docker-compose.yml", "backups/d-aquila-20260101-030000-night.tar.gz", "exporters/scripts/x.sh", "Exporters/downloads/y.tar.gz", "tls/key.pem", "tls",
              "copy-away.json", "new-address", "last-seen", "care.json.tmp")

    def test_it_brings_back_only_what_a_copy_of_ours_holds(self):
        """Somebody can pack one by hand, with right checksums. The rest of it is as good as any."""
        own = {"audit.log": b"first\n", "care.json": b"{}", "prometheus/file_sd/more.json": b"[]"}
        (self.folder / "exporters").mkdir()
        (self.folder / "exporters" / "all-nodes.txt").write_text("n01\n", encoding="utf-8")
        about, _ = self.take(self.packed({**{name: b"not ours" for name in self.THEIRS}, **own}))
        self.assertEqual(about["refused"], list(self.THEIRS))
        with self.assertLogs(keeping.log, "WARNING"):
            keeping.finish(self.folder)
        there = {path.relative_to(self.folder).as_posix(): path.read_bytes() for path in self.folder.rglob("*") if path.is_file()}
        self.assertEqual({name: content for name, content in there.items() if not name.startswith("backups/")}, {**own, "exporters/all-nodes.txt": b"n01\n"})
        self.assertNotIn(b"not ours", there.values())

    def test_what_is_left_out_has_to_be_whole_as_well(self):
        whole = self.packed({"care.json": b"{}", "tls/key.pem": b"not ours"})
        self.assertEqual(self.refused(gzip.compress(gzip.decompress(whole).replace(b"not ours", b"NOT OURS"))), keeping.BROKEN)

    def test_what_the_installer_is_told(self):
        def told(data: bytes) -> list[str]:
            with (mock.patch.object(keeping, "data_folder", return_value=self.folder), mock.patch.object(keeping.version, "of_folder", return_value=OLD),
                  mock.patch.object(keeping.sys, "stdin", mock.Mock(buffer=io.BytesIO(data))), contextlib.redirect_stdout(io.StringIO()) as said):
                self.assertEqual(keeping.main(["take"]), 0)
            keeping.shutil.rmtree(self.folder / keeping.RESTORE)
            return said.getvalue().splitlines()

        made, _, before, left_out, refused = told(self.packed({"care.json": b"{}", "tls/key.pem": b"x"}, left_out=["ledger.sqlite3"]))
        self.assertEqual((made, left_out, refused), ("made=2026-12-27T03:01:05+09:00", "left_out=ledger.sqlite3", "refused=tls/key.pem"))
        self.assertRegex(before, r"^before=d-aquila-.*-before\.tar\.gz$")
        # No name makes a line of its own, and none reaches the terminal as it is.
        odd = told(self.packed({"tls/\x1b[2J\nbefore=x": b"x", **{f"tls/{number}": b"x" for number in range(20)}}, made="2026\nbefore=y", left_out=7))
        self.assertEqual((len(odd), odd[0], odd[3], odd[4].split(" ")[0], odd[4][-5:]), (5, "made=2026?before?y", "left_out=", "refused=tls/??2J?before?x", "(+11)"))

    def test_one_of_a_newer_version(self):
        self.fill("second")
        self.later = self.state()
        newer = keeping.make(self.folder, "night", NEW).read_bytes()
        self.assertIn("newer D-aquila (2026-01-02, bbbbbbb2)", language.say(self.refused(newer), "en"))
        self.assertIn("먼저 업데이트", self.refused(self.archive(("about.json", b'{"program": "D-aquila", "form": 2, "files": []}'))))
        self.take(newer, None)  # Nobody knows the own version, so nobody can say that it is newer.

    def test_without_room(self):
        with mock.patch.object(keeping.shutil, "disk_usage", return_value=mock.Mock(free=5)):
            self.assertEqual(self.refused(self.copy), keeping.NO_ROOM)


class Places(unittest.TestCase):
    def test_the_one_file_for_windows_keeps_its_data_elsewhere(self):
        root = Path("/app")
        self.assertEqual(keeping.data_folder(root), root / "generated")
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(keeping.sys, "frozen", True, create=True), mock.patch.object(keeping.sys, "executable", f"{folder}/D-aquila.exe"):
            with mock.patch.dict(os.environ, {"ProgramData": f"{folder}/data"}):
                self.assertEqual(keeping.data_folder(root), Path(folder) / "data" / "D-aquila")
            (Path(folder) / "file").write_text("", encoding="utf-8")
            with mock.patch.dict(os.environ, {"ProgramData": f"{folder}/file"}):
                self.assertEqual(keeping.data_folder(root), Path(folder).resolve() / "D-aquila-data")


class Asked(WithAFolder):
    def setUp(self):
        super().setUp()
        self.audit = mock.Mock()
        for patch in (
            mock.patch.object(d_aquila, "RUNTIME_CONFIG", {"access_model": d_aquila.default_access_model()}), mock.patch.object(d_aquila, "session_user", side_effect=lambda cookie: cookie),
            mock.patch.object(d_aquila, "user_role", side_effect=lambda user: user), mock.patch.object(d_aquila, "audit", self.audit), mock.patch.object(d_aquila, "GENERATED_DIR", self.folder),
            mock.patch.object(d_aquila, "BACKUPS", keeping.Nightly(lambda: d_aquila.GENERATED_DIR, OLD, None)), mock.patch.object(d_aquila, "OWN_VERSION", OLD),
        ):
            patch.start()
            self.addCleanup(patch.stop)

    def ask(self, role, path, method="GET"):
        cookies = {d_aquila.SESSION_COOKIE: role} if role else {}
        return TestClient(d_aquila.app, cookies=cookies).request(method, path, headers={"Origin": "http://testserver"})

    def test_only_administrators(self):
        name = keeping.make(self.folder, "night", OLD).name
        for role in ("viewer", "operator", "user"):
            self.assertEqual([self.ask(role, "/api/backups").status_code, self.ask(role, "/api/backups/make", "POST").status_code, self.ask(role, f"/api/backups/{name}").status_code], [403, 403, 403], role)

    def test_a_copy_is_made_and_fetched(self):
        self.assertEqual(self.ask("admin", "/api/backups").json()["copies"], [])
        answer = self.ask("admin", "/api/backups/make", "POST").json()
        self.assertEqual([copy["name"] for copy in answer["copies"]], [answer["made"]])
        file = self.ask("admin", f"/api/backups/{answer['made']}")
        self.assertEqual((file.status_code, file.content), (200, (self.folder / "backups" / answer["made"]).read_bytes()))
        self.assertEqual([call.args[0] for call in self.audit.call_args_list], ["backup.make", "backup.download"])

    def test_no_other_file_is_given_away(self):
        (self.folder / "backups").mkdir()
        (self.folder / "backups" / "secret").write_text("x", encoding="utf-8")
        for name in ("secret", "..%2Fd-aquila-config.json", "d-aquila-20260101-030000-night.tar.gz", "x" * 500):
            self.assertEqual(self.ask("admin", f"/api/backups/{name}").status_code, 404, name)

    def test_a_full_disk_is_said(self):
        with mock.patch.object(keeping.shutil, "disk_usage", return_value=mock.Mock(free=5)):
            answer = self.ask("admin", "/api/backups/make", "POST")
        self.assertEqual((answer.status_code, answer.json()["detail"]), (503, keeping.NO_ROOM))

    def test_the_version_is_not_for_strangers(self):
        self.assertNotIn("version", self.ask("", "/api/health").json())
        self.assertEqual(self.ask("user", "/api/health").json()["version"], "2026-01-02 · aaaaaaa1")
        with mock.patch.object(d_aquila, "OWN_VERSION", None):
            self.assertEqual(self.ask("user", "/api/health").json()["version"], "")

    def test_the_versions_of_the_clusters(self):
        def said(told: str, build: str = "") -> tuple:
            answer = d_aquila.about_version({"version": told, "build": build})
            return answer["version"], answer["age"], answer["same_build"]

        self.assertEqual(said(OLD.line), ("2026-01-02 · aaaaaaa1", "same", True))
        self.assertEqual(said(NEW.line), ("2026-01-02 · bbbbbbb2", "newer", False))
        self.assertEqual(said("<script>", "other"), ("", "", False))
        self.assertEqual(said("", d_aquila.PAGE_MARK), ("", "", True))


if __name__ == "__main__":
    unittest.main()
