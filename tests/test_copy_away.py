"""The nightly copy in another place as well: what goes there, what is never touched, and what happens while that place is away."""

from __future__ import annotations

import ast
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from backend import alerts, copy_away, d_aquila, inspection, keeping
from tests.test_installer import SCRIPTS, Parts

ROOT = SCRIPTS.parent
SCRIPT = SCRIPTS / "copy-away.py"
NOW = 1_800_000_000.0
DAY = 86400


@unittest.skipIf(os.name == "nt", "only on Linux")
class Copies(unittest.TestCase):
    """The program that the timer starts, with real folders."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.generated, self.there = self.root / "d-aquila" / "generated", self.root / "share" / "copies of 서울"
        (self.generated / "backups").mkdir(parents=True)
        self.there.mkdir(parents=True)
        about = importlib.util.spec_from_file_location("copy_away_program", SCRIPT)
        self.program = importlib.util.module_from_spec(about)
        about.loader.exec_module(self.program)

    def night(self, day: int, kind: str = "night", text: str = "") -> str:
        name = f"d-aquila-202612{day:02d}-030105-{kind}.tar.gz"
        (self.generated / "backups" / name).write_text(text or f"copy of {day}" * 1000, encoding="utf-8")
        return name

    def set_up(self, way: str = "set") -> str:
        return self.program.set_up(str(self.generated), str(self.there), {"look": "", "set": "set", "keep": "keep"}[way])

    def copy(self) -> str:
        return self.program.copy(str(self.generated))

    def note(self) -> dict:
        return json.loads((self.generated / "copy-away.json").read_text(encoding="utf-8"))

    def names(self) -> list[str]:
        return sorted(path.name for path in self.there.iterdir())

    def test_rocky_8_can_run_it(self):
        ast.parse(SCRIPT.read_text(encoding="utf-8"), feature_version=(3, 6))

    def test_a_copy_goes_there_once(self):
        self.assertEqual(self.set_up(), "same-disk")  # Both are in the folder of the tests.
        self.assertEqual((self.copy(), self.note()["trouble"], self.names()), ("fine", "", [".d-aquila-copies"]))  # There is none yet.
        self.night(27, "hand")
        name = self.night(26)
        self.assertEqual(self.copy(), "fine")
        note = self.note()
        self.assertEqual((self.names()[1:], note["last"]["copy"]), ([note["last"]["name"]], name))
        self.assertTrue(note["last"]["name"].endswith(f"-{note['id']}-{name}"))
        arrived = self.there / note["last"]["name"]
        self.assertEqual(arrived.read_bytes(), (self.generated / "backups" / name).read_bytes())
        self.assertEqual((arrived.stat().st_mode & 0o777, (self.generated / "copy-away.json").stat().st_mode & 0o777), (0o600, 0o600))
        arrived.unlink()  # Nobody asks the other place again until there is a new one.
        self.assertEqual((self.copy(), len(self.names())), ("fine", 1))

    def test_the_last_14_stay_and_nothing_else_is_touched(self):
        self.set_up()
        others = ["d-aquila-20260101-030105-night.tar.gz", "other-aaaaaa-d-aquila-20260101-030105-night.tar.gz", "notes.txt"]
        for name in others:
            (self.there / name).write_text("mine", encoding="utf-8")
        for day in range(1, 21):
            self.night(day)
            self.assertEqual(self.copy(), "fine")
        ours = [name for name in self.names() if name not in (*others, ".d-aquila-copies")]
        self.assertEqual([name.split("-202612")[1][:2] for name in ours], [f"{day:02d}" for day in range(7, 21)])
        self.assertEqual((len(self.note()["kept"]), set(others) <= set(self.names())), (14, True))

    def test_a_note_that_somebody_changed_deletes_nothing(self):
        self.set_up()
        (self.root / "share" / "precious").write_text("x", encoding="utf-8")
        (self.there / "zzz.tar.gz").write_text("x", encoding="utf-8")
        note = self.note()
        note["kept"] = ["../precious", "zzz.tar.gz", *(f"a{number}" for number in range(20))]
        (self.generated / "copy-away.json").write_text(json.dumps(note), encoding="utf-8")
        self.night(26)
        self.assertEqual(self.copy(), "fine")
        self.assertTrue((self.root / "share" / "precious").exists() and (self.there / "zzz.tar.gz").exists())

    def test_a_share_that_is_not_mounted_is_not_filled(self):
        self.set_up()
        self.night(26)
        (self.there / ".d-aquila-copies").unlink()
        self.assertEqual((self.copy(), self.names()), ("away", []))
        shutil.rmtree(self.there)
        self.assertEqual((self.copy(), self.note()["trouble"], self.there.exists()), ("away", "away", False))
        self.there.mkdir()
        self.set_up()
        self.assertEqual((self.copy(), self.note()["trouble"]), ("fine", ""))

    def test_an_update_does_not_ask_the_place(self):
        """It may be away right now, and the installer would wait for it, or make the mark in an empty folder."""
        self.set_up()
        before = self.note()
        shutil.rmtree(self.there)
        with mock.patch.object(self.program, "ask", side_effect=AssertionError):
            self.assertEqual(self.set_up("keep"), "kept")
        self.assertEqual(self.note(), before)

    def test_the_folder_of_a_share_that_is_away_is_not_taken_for_it(self):
        self.set_up()
        note = self.note()
        (self.generated / "copy-away.json").write_text(json.dumps({**note, "same_disk": False}), encoding="utf-8")
        self.assertEqual(self.set_up().split(), ["no", "away"])

    def test_places_that_cannot_be_used(self):
        self.assertEqual((self.set_up("look"), self.names(), (self.generated / "copy-away.json").exists()), ("same-disk", [], False))
        self.there = self.root / "nowhere"
        self.assertEqual(self.set_up("look").split(), ["no", "missing"])
        self.there = self.generated / "backups"
        self.assertEqual(self.set_up("look").split(), ["no", "inside"])
        self.there = self.root / "file"
        self.there.write_text("", encoding="utf-8")
        self.assertEqual(self.set_up("look").split(), ["no", "missing"])

    def test_reasons(self):
        for number, wanted in ((13, "refused"), (30, "refused"), (28, "full"), (116, "away"), (2, "away"), (5, "other")):
            self.assertEqual(self.program.reason(OSError(number, os.strerror(number)))["trouble"], wanted)

    def test_what_arrives_changed_does_not_count(self):
        self.set_up()
        self.night(26)
        job = {"folder": str(self.there), "name": "a", "id": self.note()["id"], "kept": [], "new": True, "source": str(next((self.generated / "backups").iterdir()))}
        with mock.patch.object(self.program, "sum_of", return_value="0"):
            self.assertEqual(self.program.put(job), {"trouble": "wrong"})
        self.assertEqual(self.names(), [".d-aquila-copies"])

    def test_a_link_that_somebody_put_there_is_not_followed(self):
        self.set_up()
        self.night(26)
        victim = self.root / "victim"
        victim.write_text("whole", encoding="utf-8")
        (self.there / f"{self.note()['id']}.part").symlink_to(victim)
        self.assertEqual((self.copy(), victim.read_text(encoding="utf-8")), ("fine", "whole"))

    def test_a_place_that_never_answers(self):
        """The program that waits is left behind, and as long as it is there no second one begins."""
        self.set_up()
        os.mkfifo(self.generated / "backups" / "d-aquila-20261226-030105-night.tar.gz")  # Whoever opens it waits.
        self.program.COPY_LIMIT = 1
        begin = time.monotonic()
        self.assertEqual((self.copy(), self.note()["trouble"]), ("silent", "silent"))
        self.assertLess(time.monotonic() - begin, 10)
        lock = self.program.one_at_a_time(str(self.generated))
        for _ in range(50):  # The one that was ended lets go of it.
            if lock is not None:
                break
            time.sleep(0.1)
            lock = self.program.one_at_a_time(str(self.generated))
        self.assertIsNotNone(lock)
        with mock.patch.object(self.program, "ask", side_effect=AssertionError), mock.patch.object(self.program.time, "time", return_value=NOW * 2):
            os.rename(*(self.generated / "backups" / f"d-aquila-202612{day}-030105-night.tar.gz" for day in (26, 27)))  # The next night.
            self.assertEqual(self.copy(), "the last one still runs")
        self.assertEqual((self.note()["trouble"], self.note()["looked"], len(self.note()["failed"])), ("silent", NOW * 2, 2))

    def test_a_night_when_the_clock_was_wrong(self):
        """That copy bears the last name for years. The nights after it go there all the same."""
        self.set_up()
        wrong = "d-aquila-20991227-030105-night.tar.gz"
        (self.generated / "backups" / wrong).write_text("x", encoding="utf-8")
        with mock.patch.object(self.program.time, "time", return_value=time.mktime((2099, 12, 27, 4, 0, 0, 0, 0, -1))):
            self.assertEqual((self.copy(), self.note()["last"]["copy"]), ("fine", wrong))
        for day in (26, 27):
            name = self.night(day)
            with mock.patch.object(self.program.time, "time", return_value=time.mktime((2026, 12, day, 4, 0, 0, 0, 0, -1))):
                self.assertEqual((self.copy(), self.note()["last"]["copy"]), ("fine", name))
        self.assertEqual(len(self.names()), 4)

    def test_what_failed_is_written_down(self):
        self.set_up()
        mark = self.there / ".d-aquila-copies"
        mark.unlink()
        first = self.night(25)
        self.copy()
        since = self.note()["failing"]
        self.assertAlmostEqual(since, time.time(), delta=60)
        self.copy()
        self.assertEqual((self.note()["failed"], self.note()["failing"]), ([first], since))
        second = self.night(26)
        self.copy()
        self.assertEqual((self.note()["failed"], self.note()["failing"]), ([first, second], since))
        mark.write_text("", encoding="utf-8")
        self.assertEqual((self.copy(), self.note()["failed"], self.note()["failing"], len(self.note()["kept"])), ("fine", [], 0, 1))

    def test_nights_that_failed_are_not_among_the_14(self):
        """Their names are noted before they go there. Without a look at what really arrived, whole copies would be deleted for them."""
        self.set_up()
        for day in range(1, 15):
            self.night(day)
            self.copy()
        with mock.patch.object(self.program, "ask", return_value={"trouble": "silent"}):
            for day in range(15, 20):
                self.night(day)
                self.assertEqual(self.copy(), "silent")
        self.night(20)
        self.assertEqual((self.copy(), len(self.names()) - 1, len(self.note()["kept"])), ("fine", 14, 14))

    def test_it_arrived_and_could_not_be_noted(self):
        """The power went, or the disk of this server was full. It is still known as an own one, and goes when its time has come."""
        self.set_up()
        self.night(1)
        real, calls = self.program.write_note, []

        def write(generated, note):
            calls.append(note)
            if len(calls) == 2:
                raise OSError(28, "no space")
            real(generated, note)

        with mock.patch.object(self.program, "write_note", write), self.assertRaises(OSError):
            self.copy()
        self.assertEqual((len(self.names()), self.note().get("last")), (2, None))
        first = self.note()["kept"][0]
        self.assertEqual((self.copy(), self.note()["trouble"]), ("fine", ""))
        for day in range(2, 17):
            self.night(day)
            self.copy()
        self.assertNotIn(first, self.names())

    def test_a_file_of_somebody_else_with_the_same_name_stays(self):
        """Such as that of a server that was made as a whole from this one."""
        self.set_up()
        name = self.night(26)
        self.copy()
        theirs = self.there / self.note()["last"]["name"].replace(name, self.night(27))
        theirs.write_text("theirs", encoding="utf-8")
        for _ in range(2):
            self.assertEqual((self.copy(), theirs.read_text(encoding="utf-8"), len(self.note()["kept"])), ("taken", "theirs", 1))
        self.assertIn("덮어쓰지 않았습니다", copy_away.read(self.generated)["trouble"])

    def test_another_place_is_named_while_it_waits_for_the_old_one(self):
        self.set_up()
        self.night(26)
        old, real = self.there, self.program.ask

        def ask(job, limit, lock=None):
            if job["do"] == "put":
                self.there = self.root / "share" / "new"
                self.there.mkdir()
                self.assertEqual(self.set_up(), "same-disk")
                return {"trouble": "silent"}
            return real(job, limit, lock)

        with mock.patch.object(self.program, "ask", ask):
            self.copy()
        self.assertEqual((self.note()["folder"], self.note()["trouble"], self.note()["kept"]), (str(self.there), "", []))
        self.assertNotEqual(self.there, old)
        self.assertEqual((self.copy(), len(self.names())), ("fine", 2))

    def test_one_that_hangs_at_the_old_place_does_not_hold_up_the_new_one(self):
        self.set_up()
        self.night(26)
        lock = self.program.one_at_a_time(str(self.generated))
        self.addCleanup(os.close, lock)
        self.assertEqual(self.copy(), "the last one still runs")
        self.set_up()
        self.assertEqual(self.copy(), "the last one still runs")  # The same place.
        self.there = self.root / "share" / "new"
        self.there.mkdir()
        self.set_up()
        self.assertEqual(self.copy(), "fine")

    def test_the_disks_below_a_folder(self):
        """/ and /home are often two volumes on one disk. That is no other place."""
        real, block = self.root / "sys", self.root / "block"
        for path in ("sda/sda1", "sda/sda3", "sdb/sdb1", "dm-0/slaves", "dm-1/slaves", "md0/slaves", "sdc/slaves", "loop0/loop"):
            (real / path).mkdir(parents=True)
        for part in ("sda/sda1", "sda/sda3", "sdb/sdb1"):
            (real / part / "partition").write_text("1", encoding="utf-8")
        for upper, lower in (("dm-0", "sda/sda3"), ("dm-1", "md0"), ("md0", "sda/sda1"), ("md0", "sdb/sdb1")):
            (real / upper / "slaves" / Path(lower).name).symlink_to(real / lower)
        block.mkdir()
        for number, path in {"1:3": "dm-0", "1:5": "sdc", "1:7": "loop0"}.items():
            (block / number).symlink_to(real / path)
        for name, disks in {"dm-0": {"sda"}, "dm-1": {"sda", "sdb"}, "sda/sda1": {"sda"}, "sdc": {"sdc"}, "loop0": set(), "nothing": set()}.items():
            self.assertEqual(self.program.disks_in(str(real / name)), disks, name)
        mounts, folder = self.root / "mounts", self.root / "a b" / "copies"
        folder.mkdir(parents=True)
        point = str(self.root / "a b").replace(" ", "\\040")
        for line, disks in (
            ("nfs4 10.0.0.9:/export rw", set()), ("cifs //store/backup rw", set()), ("fuse.sshfs admin@store:/x rw", set()), ("ceph admin@1-2.fs=/ rw", set()), ("lustre 10.0.0.1@tcp:/fs rw", set()),
            ("btrfs /dev/null rw", {"sda"}), ("btrfs /dev/zero rw", {"sdc"}), ("ext4 /dev/full rw", None), ("zfs tank/backup rw", None), ("tmpfs tmpfs rw", None), ("btrfs /dev/nowhere rw", None),
        ):
            mounts.write_text(f"20 1 8:1 / / rw - ext4 /dev/null rw\n30 20 0:5 / {point} rw,relatime shared:1 - {line}\n31 20 0:6 / {point[:-1]} rw - nfs x:/y rw\n", encoding="utf-8")
            with mock.patch.multiple(self.program, BLOCK=str(block), MOUNTS=str(mounts)):
                self.assertEqual(self.program.lies_on(str(folder)), disks, line)
        there, here = str(self.there), str(self.generated)
        for one, other, same in ((set(), None, False), (None, set(), False), ({"sda"}, None, None), (None, None, None), ({"sda"}, {"sda", "sdb"}, True), ({"sdc"}, {"sda", "sdb"}, False)):
            with mock.patch.object(self.program, "lies_on", side_effect=[one, other]), mock.patch.object(self.program.os, "stat", side_effect=lambda path: mock.Mock(st_dev=path)):
                self.assertIs(self.program.on_one_disk(there, here), same)

    def test_where_nobody_can_tell_it_says_so(self):
        for same, said in ((None, "unknown-disk"), (False, "fine"), (True, "same-disk")):
            with mock.patch.object(self.program, "ask", return_value={"trouble": "", "same_disk": same}):
                self.assertEqual(self.set_up(), said)
            self.assertIs(copy_away.read(self.generated)["same_disk"], same)

    def test_from_the_command_line(self):
        def run(*words: str) -> tuple[int, str]:
            done = subprocess.run([sys.executable, "-I", str(SCRIPT), *words], capture_output=True, encoding="utf-8", timeout=30)
            return done.returncode, done.stdout.strip()

        generated, there = str(self.generated), str(self.there)
        self.assertEqual(run("copy", generated), (0, "nothing is set up"))
        self.assertEqual(run("look", generated, there + "x"), (1, "no missing"))
        self.assertEqual((run("set", generated, there + "/"), run("where", generated)), ((0, "same-disk"), (0, there)))
        self.night(26)
        self.assertEqual((run("copy", generated), len(self.names())), ((0, "fine"), 2))
        self.assertEqual(run("nonsense")[0], 1)

    def test_d_aquila_reads_the_note(self):
        self.assertIsNone(copy_away.read(self.generated))
        self.set_up()
        self.night(26)
        self.copy()
        note = copy_away.read(self.generated)
        self.assertEqual((note["folder"], note["trouble"], note["count"], note["same_disk"]), (str(self.there), "", 1, True))
        self.assertAlmostEqual(note["last"], time.time(), delta=60)
        # It belongs to this one server, so it is in no copy.
        self.assertNotIn(Path("copy-away.json"), keeping.covered(self.generated))


class Told(unittest.TestCase):
    NOTE = {"folder": "/mnt/b", "since": NOW - 30 * DAY, "looked": NOW - 600, "last": NOW - 9 * 3600, "same_disk": False, "count": 3, "trouble": "", "failed": 0, "failing": 0.0}

    def judged(self, awake: float = 10 * DAY, **more) -> alerts.Findings:
        return copy_away.judge({**self.NOTE, **more}, NOW, lambda moment: f"at {moment - NOW:.0f}", awake)

    def test_two_bad_nights_and_not_one(self):
        why = copy_away.WHY["away"]
        self.assertEqual(self.judged().good, {copy_away.KEY})
        # 47 hours after the last good one, and the second night has not come yet.
        one = self.judged(trouble=why, last=NOW - 47 * 3600, failed=1, failing=NOW - 23 * 3600)
        self.assertEqual((one.bad, one.good, one.gone), ([], set(), set()))  # Nobody knows yet, so it stays as it was.
        [problem] = self.judged(trouble=why, last=NOW - 2 * DAY, failed=2, failing=NOW - DAY).bad
        self.assertEqual((problem.key, problem.title), (copy_away.KEY, "D-aquila 자료의 사본을 다른 곳에 두지 못함"))
        self.assertIn("at -86400부터 옮기지 못했습니다.", problem.detail)
        self.assertIn("아직 한 번도", self.judged(trouble=why, last=0, failed=2, failing=NOW - DAY).bad[0].detail)

    def test_after_days_without_a_copy_one_failure_is_still_one(self):
        """The servers were off from Friday to Monday, and the storage comes up a little later than this one."""
        self.assertEqual(self.judged(trouble=copy_away.WHY["away"], last=NOW - 3 * DAY, failed=1, failing=NOW - 600, awake=3600).bad, [])

    def test_the_same_copy_for_two_days(self):
        """No new one is made meanwhile, so no second one can fail."""
        self.assertEqual(self.judged(trouble=copy_away.WHY["full"], last=NOW - 9 * DAY, failed=1, failing=NOW - DAY).bad, [])
        self.assertEqual(len(self.judged(trouble=copy_away.WHY["full"], last=NOW - 9 * DAY, failed=1, failing=NOW - 2 * DAY).bad), 1)

    def test_a_timer_that_stopped(self):
        [problem] = self.judged(looked=NOW - 3 * DAY, last=NOW - 3 * DAY).bad
        self.assertIn("d-aquila-copy.timer", problem.detail)
        self.assertIn(f"at {-3 * DAY}부터", problem.detail)
        self.assertEqual(self.judged(looked=NOW - 3 * DAY, last=NOW - 3 * DAY, awake=600).bad, [])  # The whole server was off.

    def test_nobody_wants_it_any_more(self):
        self.assertEqual(copy_away.judge(None, NOW, str, 0).gone, {copy_away.KEY})

    def test_a_broken_note_stops_nothing(self):
        with tempfile.TemporaryDirectory() as folder:
            for text in ("", "[]", "{}", '{"folder": 3', '{"folder": "/a", "last": 5, "looked": "x", "kept": 7, "trouble": null}'):
                (Path(folder) / copy_away.NOTE).write_text(text, encoding="utf-8")
                note = copy_away.shown(Path(folder), NOW)
                self.assertTrue(note is None or note["last"] == 0, text)

    def test_the_page_and_the_inspection_get_it(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(d_aquila, "GENERATED_DIR", Path(folder)):
            self.assertIsNone(d_aquila.shown_backups()["away"])
            note = {"folder": "/mnt/b", "id": "abcdef", "since": 1, "looked": time.time(), "last": {"time": time.time() - 3 * DAY}, "trouble": "full", "failed": ["a", "b"], "failing": time.time() - DAY, "kept": []}
            (Path(folder) / copy_away.NOTE).write_text(json.dumps(note), encoding="utf-8")
            shown = d_aquila.shown_backups()["away"]
            self.assertEqual((shown["trouble"], shown["late"]), (copy_away.WHY["full"], True))
            self.assertIn(copy_away.KEY, {problem.key for problem in d_aquila.look_at_own_files().bad})
        facts = inspection.Facts(now=NOW, copies=[{"time": NOW}], copied_away=NOW)
        sheet = inspection.Sheet(facts)
        sheet.copies()
        self.assertIn("다른 곳에 둔 마지막 사본", json.dumps(sheet.rows, ensure_ascii=False, default=str))


@unittest.skipUnless(shutil.which("bash") and Path("/run/systemd/system").is_dir(), "needs systemd")
class Installed(Parts):
    """What the installer makes of D_AQUILA_COPY_DIR. The timers are only written down."""

    START = '''exec 3>&1; systemctl() { echo "systemctl $*" >&3; }; COPY_UNIT="$INSTALL_DIR/d-aquila-copy"; mkdir -p "$INSTALL_DIR/scripts" "$INSTALL_DIR/generated/backups" "$INSTALL_DIR/../share$$"
cp "$REPO/scripts/copy-away.py" "$INSTALL_DIR/scripts/"; REPO_ROOT="$REPO"; SHARE="$(cd "$INSTALL_DIR/../share$$" && pwd)"; trap 'rm -rf "$SHARE"; leaving' EXIT
[ "${D_AQUILA_COPY_DIR:-}" != there ] || D_AQUILA_COPY_DIR="$SHARE"
'''

    def installed(self, commands: str, fails: bool = False, **settings: str) -> str:
        return self.run_part(self.START + commands, fails=fails, REPO=str(ROOT), **settings)

    def test_it_is_set_up(self):
        said = self.installed('check_copy_place; copy_elsewhere; tell_notes; cat "$COPY_UNIT.service" "$COPY_UNIT.timer"; ls -A "$SHARE"; sed "s#^#NOTE #" "$INSTALL_DIR/generated/copy-away.json"', D_AQUILA_COPY_DIR="there")
        for wanted in ("systemctl enable --now d-aquila-copy.timer", "systemctl start --no-block d-aquila-copy.service", "copy-away.py copy ", "OnCalendar=*:40", "TimeoutStartSec=12h",
                       ".d-aquila-copies", "사본에는 비밀번호가 들어 있으니", "sudo D_AQUILA_COPY_DIR=off bash scripts/install.sh", "is on the same disk as D-aquila"):
            self.assertIn(wanted, said)

    def test_a_folder_that_cannot_be_used_stops_it_before_anything_is_changed(self):
        for folder, reason in (("/nowhere/at/all", "There is no folder /nowhere/at/all."), ("backup", "must be a folder such as")):
            said = self.installed("check_copy_place; echo went on", fails=True, D_AQUILA_COPY_DIR=folder)
            self.assertIn(reason, said)
            self.assertNotIn("went on", said)

    def test_an_update_goes_on_and_says_nothing(self):
        first = 'D_AQUILA_COPY_DIR="$SHARE"; copy_elsewhere >/dev/null; NOTES=(); D_AQUILA_COPY_DIR=""; '
        for line in ("OLD_ENV=\"D_AQUILA_COPY_DIR='$SHARE'\"", "OLD_ENV="):  # The second one was an older version for a while.
            said = self.installed(f'{first}{line}; rm -r "$SHARE"; echo ----; check_copy_place; copy_elsewhere; tell_notes; [ -e "$COPY_UNIT.timer" ] && echo there')
            self.assertEqual(said.split("----\n")[1].splitlines(), ["systemctl daemon-reload", "systemctl enable --now d-aquila-copy.timer", "there"])

    def test_nobody_wants_it(self):
        self.assertEqual(self.installed("check_copy_place; copy_elsewhere; tell_notes"), "")
        self.assertEqual(self.installed("copy_elsewhere; tell_notes", D_AQUILA_COPY_DIR="off"), "")

    def test_switched_off(self):
        said = self.installed('D_AQUILA_COPY_DIR="$SHARE"; copy_elsewhere >/dev/null; NOTES=(); D_AQUILA_COPY_DIR=off; echo ----; copy_elsewhere; tell_notes; ls -A "$INSTALL_DIR" "$INSTALL_DIR/generated" "$SHARE"')
        after = said.split("----\n")[1]
        self.assertIn("systemctl disable --now d-aquila-copy.timer", after)
        self.assertIn("stay on this server only", after)
        self.assertNotIn("copy-away.json", after)
        self.assertNotIn("d-aquila-copy.service\n", after.split("NOTE")[1])
        self.assertIn(".d-aquila-copies", after)  # What lies there stays.

    def test_another_place(self):
        """What still waits for the old place is stopped first. It must not write its note over the new one."""
        said = self.installed('mkdir "$SHARE/a" "$SHARE/b"; D_AQUILA_COPY_DIR="$SHARE/a"; copy_elsewhere >/dev/null; D_AQUILA_COPY_DIR="$SHARE/b"; echo ----; copy_elsewhere; cat "$INSTALL_DIR/generated/copy-away.json"').split("----\n")[1]
        self.assertTrue(said.startswith("systemctl stop d-aquila-copy.service\n"), said)
        self.assertRegex(said, r'"folder": "[^"]*/b"')

    def test_nobody_can_tell_on_which_disk_it_is(self):
        said = self.installed('copy_away() { echo unknown-disk; }; copy_elsewhere; tell_notes', D_AQUILA_COPY_DIR="there")
        self.assertIn("다른 디스크에 있는지 확인하지 못했습니다", said)
        self.assertNotIn("is on the same disk as", said)

    def test_a_server_without_python(self):
        said = self.installed('command() { [ "$2" != python3 ] && builtin command "$@"; }; ls() { return 2; }; check_copy_place', fails=True, D_AQUILA_COPY_DIR="there")
        self.assertIn("has no Python 3", said)


@unittest.skipUnless(shutil.which("node"), "needs node")
class ThePage(unittest.TestCase):
    def shown(self, commands: str) -> list:
        page = """
          const t = (texts, ...values) => (typeof texts === "string" ? texts : texts.raw.reduce((all, text, index) => all + values[index - 1] + text));
          const parts = {}, shown = {}, careData = { backups: { copies: [] } }, fromServer = String, copyBeside = () => {};
          const element = (id) => (parts[id] ||= { addEventListener: () => {} }), put = (id, text) => { shown[id] = text; }, onWindows = () => false;
          const formatBytes = (bytes) => `${Math.round(bytes / 1024 ** 3)} GB`, formatWhen = (at) => `at ${at}`, INSTALL_WITH = (text) => `<code>${text}</code>`;
          const careRow = ({ title, detail, tone }) => `[${tone}|${title}|${detail}]`, tell = (value) => console.log(JSON.stringify(value));
        """
        done = subprocess.run(["node", "-"], input="\n".join([page, (ROOT / "keep.js").read_text(encoding="utf-8"), commands]), capture_output=True, encoding="utf-8", timeout=30)
        self.assertEqual((done.returncode, done.stderr), (0, ""), done.stdout)
        return json.loads(done.stdout)

    def test_the_line_about_prometheus(self):
        whole, no_size, theirs, young, nothing = self.shown("""
          const kept = { days: 9, bytes: 12 * 1024 ** 3, limit_days: 15, limit_bytes: 40 * 1024 ** 3 };
          tell([keptRow(kept, true), keptRow({ ...kept, limit_bytes: undefined }, true), keptRow(kept, false), keptRow({ ...kept, days: 0 }, false), keptRow({ limit_days: 15 }, true) + keptRow(undefined, true)]);
        """)
        self.assertIn("9일치가 12 GB를 쓰고 있습니다. 15일이 지나거나 40 GB를 넘으면 오래된 것부터 지웁니다.", whole)
        self.assertIn("D_AQUILA_PROMETHEUS_DAYS=60", whole)
        self.assertIn("크기 한도는 없습니다", no_size)
        self.assertNotIn("<code>", theirs)
        self.assertIn("아직 하루치가 되지 않았고", young)
        self.assertEqual(nothing, "")

    def test_where_the_copies_are(self):
        rows = self.shown("""
          const away = { folder: "/mnt/b", last: 5, trouble: "", same_disk: false };
          tell([null, away, { ...away, trouble: "가득" }, { ...away, same_disk: true }, { ...away, last: 0 }, { ...away, same_disk: null }].map((one) => { careData.backups.away = one; drawAway(); return shown.backupAway; }));
        """)
        for row, wanted in zip(rows, ("[off|사본을 이 서버의 디스크에만 둡니다|", "[ok|다른 곳에도 있습니다: /mnt/b|", "[warn|사본을 다른 곳에 두지 못했습니다|가득 ", "[warn|같은 디스크에 한 부 더", "[off|다른 곳에도 둡니다: /mnt/b|", "[off|한 부 더 있습니다: /mnt/b|다른 디스크인지 확인하지 못했습니다.")):
            self.assertTrue(row.startswith(wanted), row)
        self.assertEqual([("<code>" in row) for row in rows], [True, False, True, True, False, True])
