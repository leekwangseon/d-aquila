"""Why a disk is not well, in Korean and in English, and the file in which this server writes down how its own disks are."""

from __future__ import annotations

import socket
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from backend import d_aquila, disk_words, language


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

    def test_values_stay(self):
        for reason, korean, english in (
            ("gone since 12-24 14:31", "12-24 14:31부터 보이지 않음", "gone since 12-24 14:31"),
            ("the whole box is gone since 14:31", "상자 전체가 14:31부터 보이지 않음", "the whole box is gone since 14:31"),
            ("3 read errors", "읽기 오류 3번", "3 read errors"),
            ("1 media error", "미디어 오류 1번", "1 media error"),
            ("storcli64 has not answered since 09:10", "09:10부터 storcli64 응답 없음", "storcli64 has not answered since 09:10"),
            ('says "Leftover"', '알려 준 상태: "Leftover"'.replace('"', ""), "it says: Leftover"),
            ("was thrown out of md0: faulty", "md0에서 빠짐: 고장으로 표시됨", "was thrown out of md0: marked as broken"),
            ("tank misses the disk that had this name: cannot open", "tank에서 이 이름의 디스크를 찾지 못함: 열 수 없음", "tank misses the disk that had this name: cannot be opened"),
            ("the BMC cannot read it (HTTP 404)", "원격 관리 보드가 읽지 못함 (HTTP 404)", "the BMC cannot read it (HTTP 404)"),
        ):
            with self.subTest(reason):
                self.assertEqual(self.both(reason), (korean, english))

    def test_several_reasons_stay_several(self):
        self.assertEqual(self.both("fault light, 12 write errors, at the same time as 1 other"),
                         ("고장 표시등이 켜짐 · 쓰기 오류 12번 · 다른 디스크 1개와 같은 때", "its fault light is on · 12 write errors · at the same time as 1 other disk"))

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
        self.assertEqual(d_aquila.own_disks(), [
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
        self.assertEqual(d_aquila.own_disks(), [])


if __name__ == "__main__":
    unittest.main()
