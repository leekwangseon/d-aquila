"""Why a disk is not well, in Korean and in English, and the file in which this server writes down how its own disks are."""

from __future__ import annotations

import ast
import re
import socket
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from backend import d_aquila, disk_words, disks, language


class Words(unittest.TestCase):
    def both(self, reasons: str) -> tuple[str, str]:
        korean = disk_words.korean(reasons)
        return korean, language.say(korean, "en")

    def test_every_reason_is_said_in_both_languages(self):
        for reason in disk_words.WORDS:
            with self.subTest(reason):
                korean, english = self.both(reason)
                self.assertRegex(korean, language.KOREAN)
                self.assertNotRegex(english, language.KOREAN)

    def test_no_reason_of_the_program_was_forgotten(self):
        source = (Path(__file__).parent.parent / "scripts" / "disk-states.py").read_text(encoding="utf-8")
        lines = {line.targets[0].id: line.value for line in ast.parse(source).body if isinstance(line, ast.Assign) and isinstance(line.targets[0], ast.Name)}
        tables = [ast.literal_eval(lines[name]) for name in ("REASONS", "PLAIN")]
        reasons = {reason for table in tables for reason in table.values() if reason} | {ast.literal_eval(lines["NO_TOOL"])}
        states = set(ast.literal_eval(lines["WORST_FIRST"]))
        reasons |= set(re.findall(r'"(?:failed|warn|doubt)", "([^"]*[a-z][^"]*)"(?!:)', source)) - states
        reasons |= {"tank " + said for said in re.findall(r'"(?:\{\})? ((?:does not answer|has trouble with)[^"]+)"', source)}
        self.assertGreater(len(reasons), 40)
        for reason in sorted(reasons):
            reason = reason.replace("as {}", "as 1 other").replace("{}", "tank") + "tank" * reason.endswith(" ")
            for part in disk_words.korean(reason).split(" · "):
                with self.subTest(reason):
                    self.assertTrue(language.KOREAN.search(part) or part == "tank", part)

    def test_values_stay(self):
        for reason, korean, english in (
            ("gone since 12-24 14:31", "12-24 14:31부터 보이지 않음", "gone since 12-24 14:31"),
            ("the whole box is gone since 14:31", "상자 전체가 14:31부터 보이지 않음", "the whole box is gone since 14:31"),
            ("3 read errors", "읽기 오류 3번", "3 read errors"),
            ("3 media errors, 93% of its life is used", "미디어 오류 3번 · 정해진 수명의 93%를 씀", "3 media errors · 93% of its expected life is used"),
            ("1 media error", "미디어 오류 1번", "1 media error"),
            ("storcli64 has not answered since 09:10", "09:10부터 storcli64 응답 없음", "storcli64 has not answered since 09:10"),
            ("the tool of the RAID controller has not answered since 09:10", "09:10부터 RAID 컨트롤러의 프로그램 응답 없음", "the tool of the RAID controller has not answered since 09:10"),
            ("zpool does not answer, so nobody knows whether a pool has trouble with this disk", "zpool 응답 없음 · 이 디스크를 쓰는 곳에 문제가 있는지 알 수 없음",
             "zpool does not answer · nobody knows whether a pool has trouble with this disk"),
            ("tank is not here any more, and it called this disk broken: too many errors, 3 read errors",
             "tank: 지금 이 서버에 없음 · 그때 이 디스크를 고장으로 봄: 오류가 너무 많음 · 읽기 오류 3번",
             "tank: no longer on this server · it called this disk broken at that time: too many errors · 3 read errors"),
            ("the server has just started and has not found this disk yet", "서버를 막 켜서 아직 찾지 못함", "the server has just started and has not found it yet"),
            ('says "Leftover"', '알려 준 상태: "Leftover"'.replace('"', ""), "it says: Leftover"),
            ("was thrown out of md0: faulty", "md0에서 빠짐: 고장으로 표시됨", "was thrown out of md0: marked as broken"),
            ("tank misses the disk that had this name: cannot open", "tank에서 이 이름의 디스크를 찾지 못함: 열 수 없음", "tank misses the disk that had this name: cannot be opened"),
            ("the BMC cannot read it (HTTP 404)", "관리 보드가 읽지 못함 (HTTP 404)", "the BMC cannot read it (HTTP 404)"),
            ("the BMC cannot read it (no answer)", "관리 보드가 읽지 못함 (답이 없음)", "the BMC cannot read it (no answer)"),
            ("no news since 14:31, before that: 12 write errors", "14:31부터 새 소식 없음 · 쓰기 오류 12번 (그 전 상태)", "no news since 14:31 · 12 write errors (before that)"),
            ("the server is off, before that: gone since 14:31", "서버가 꺼져 있음 · 14:31부터 보이지 않음 (그 전 상태)", "the server is off · gone since 14:31 (before that)"),
            ("no news since 14:31, before that: fault light, warn", "14:31부터 새 소식 없음 · 고장 표시등이 켜짐 (그 전 상태) · 이상 징후가 있음 (그 전 상태)",
             "no news since 14:31 · its fault light is on (before that) · a warning (before that)"),
        ):
            with self.subTest(reason):
                self.assertEqual(self.both(reason), (korean, english))

    def test_no_word_of_hpe_is_left_in_english(self):
        for word, state in disks.HPE_REASON.items():
            if state:
                reason, = (reason for name in self.HPE if disks.plain(name) == word for _, reason in disks.hpe_reasons({"DiskDriveStatusReasons": [name]}))
                with self.subTest(reason):
                    self.assertRegex(disk_words.korean(reason), language.KOREAN)

    # As they are written in the manual.
    HPE = (
        "Failed", "Unrecoverable", "CommunicationFailure", "FailedDueToPredictiveSpareActivation", "Rebuilding", "PredictiveFail", "NotSupported", "SizeNotValid",
        "NonAuthenticDrive", "CarrierCommunicationFailure", "EraseFailed", "EraseAborted",
    )

    def test_several_reasons_stay_several(self):
        self.assertEqual(self.both("fault light, 12 write errors, at the same time as 1 other"),
                         ("고장 표시등이 켜짐 · 쓰기 오류 12번 · 다른 디스크 1개와 동시에", "its fault light is on · 12 write errors · at the same time as 1 other disk"))

    def test_what_nobody_foresaw_is_said_as_it_came(self):
        self.assertEqual(self.both("medium not formatted"), ("medium not formatted", "medium not formatted"))
        self.assertEqual(disk_words.korean(""), "")


class OwnDisks(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.file = Path(folder.name + d_aquila.OWN_DISKS)
        self.file.parent.mkdir(parents=True)
        for name, value in (("host_root", folder.name),):
            patch = mock.patch.object(d_aquila.accounts, name, return_value=value)
            patch.start()
            self.addCleanup(patch.stop)

    def test_the_file_is_read_like_an_answer_of_prometheus(self):
        self.file.write_text('# HELP x y\nd_aquila_disk{bay="1",why="says \\"a\\\\b\\"",model="X 1"} 1\nd_aquila_disks_read_seconds 1.5e9\nnonsense\n', encoding="utf-8")
        self.assertEqual(d_aquila.own_numbers(d_aquila.OWN_DISKS), [
            {"metric": {"__name__": "d_aquila_disk", "bay": "1", "why": 'says "a\\b"', "model": "X 1"}, "value": 1.0},
            {"metric": {"__name__": "d_aquila_disks_read_seconds"}, "value": 1.5e9},
        ])

    def test_this_server_needs_no_prometheus(self):
        self.file.write_text(f"d_aquila_disks_read_seconds {time.time()}\n", encoding="utf-8")
        last = {}
        with mock.patch.object(d_aquila, "hardware_names", return_value=None), mock.patch.object(d_aquila, "prom_series_value", return_value=[]):
            d_aquila.disks_of_servers(last)
        self.assertEqual(list(last), [socket.gethostname().split(".")[0]])

    def test_without_the_timer_nothing_is_said(self):
        self.assertIsNone(d_aquila.own_numbers(d_aquila.OWN_DISKS))

    def test_a_server_that_nobody_shall_look_at_any_more_is_forgotten_at_once(self):
        """Its disks would be silent for a week, although nothing is wrong. A file that cannot be read is something else, and so is what Prometheus still tells."""
        own, before = socket.gethostname().split(".")[0], time.time() - 600
        row = {"metric": {"__name__": "d_aquila_disks_read_seconds", "server": own}, "value": before}
        told = {"metric": {"__name__": "d_aquila_disks_read_seconds", "instance": "here", "job": "node-exporter"}, "value": before}
        for written, prometheus, left in ((None, [], []), (b"\xff\xfe", [], [own]), (b"", [], [own]), (None, [told], [own])):
            self.file.unlink(missing_ok=True)
            if written is not None:
                self.file.write_bytes(written)
            last = {own: [row], "n1": [{**row, "metric": {**row["metric"], "server": "n1"}}]}
            with mock.patch.object(d_aquila, "hardware_names", return_value={}), mock.patch.object(d_aquila, "server_of", return_value=own), \
                    mock.patch.object(d_aquila, "prom_series_value", side_effect=lambda query, rows=prometheus: rows if "disks" in query else []):
                d_aquila.disks_of_servers(last)
            self.assertEqual(sorted(set(last) - {"n1"}), left, (written, prometheus))
            self.assertIn("n1", last)


if __name__ == "__main__":
    unittest.main()
