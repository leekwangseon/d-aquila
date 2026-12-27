"""Checks of the drawn form of the mails: it says all that the text says, in a form that every mail program can show, and it never stops an alarm."""

from __future__ import annotations

import html
import re
import unittest
from datetime import date
from html.parser import HTMLParser
from unittest import mock

from backend import alerts, language, mail_look, messages


NOW = 1798380000.0
PROBLEMS = [
    {"kind": "node.down", "title": "gpu11 꺼짐", "detail": "Slurm 상태 DOWN*, 사유: Not responding", "since": NOW - 300},
    {"kind": "disk.failed", "title": "oss01 ME484 37번 디스크 고장", "detail": "ST20000NM002H · 일련번호 ZX5751652", "since": NOW - 600},
]
WARRANTIES = [{"name": "gpu01", "label": "gpu01", "model": "PowerEdge R760", "tag": "ABC1234", "until": "2027-01-15"}, {"name": "oss01", "label": "oss01", "model": "", "tag": "", "until": "2027-02-01"}]
JOBS = [
    {"id": "4711", "name": "train.py", "news": [{"id": "4711", "status": "out_of_memory", "elapsed": "01:12:09", "nodelist": "gpu03", "exit_code": "0:125"}]},
    {"id": "4712", "name": "[고장] <b>x</b>", "news": [{"id": "4712", "status": "failed", "elapsed": "00:00:09", "nodelist": "gpu04", "exit_code": "1:0"}]},
]


def words(text: str) -> set[str]:
    """What a text says, without the signs that only give it its form."""
    return set(re.findall(r"[^\s():\[\]]+", text)) - {"-"}


def shown(page: str) -> set[str]:
    """What the reader of a drawn mail sees."""
    body = re.sub(r"</?span[^>]*>", "", page.partition("<body")[2].partition(">")[2])
    return words(html.unescape(re.sub(r"<[^>]+>", " ", body)))


class Whole(HTMLParser):
    """Finds an element that is never closed, or closed at the wrong place."""

    def __init__(self) -> None:
        super().__init__()
        self.inside: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag not in ("meta", "br"):
            self.inside.append(tag)

    def handle_endtag(self, tag):
        if self.inside.pop() != tag:
            raise AssertionError(tag)


class LookTests(unittest.TestCase):
    def check(self, subject, text, reader="ko", tone="bad"):
        page = mail_look.drawn(subject, text, tone, reader, ("Open", "https://aquila:8443"))
        self.assertLessEqual(words(subject) | words(text), shown(page))
        form = Whole()
        form.feed(page)
        self.assertEqual(form.inside, [])
        return page

    def test_it_says_what_the_text_says(self):
        for reader in ("ko", "en"):
            writer = alerts.Writer("Demo")
            writer.language = reader
            for made in (
                writer.started(PROBLEMS, 2), writer.started(PROBLEMS[:1], 0), writer.ended([{**row, "ended": NOW} for row in PROBLEMS], 1),
                writer.ended([{**PROBLEMS[0], "ended": NOW}, {**PROBLEMS[1], "ended": NOW, "how": "gone"}], 0), writer.still(PROBLEMS, NOW + 90000), writer.warranties(WARRANTIES, date(2026, 12, 27)),
                writer.was_away({"title": "D-aquila가 멈춰 있었음", "detail": "서버가 다시 켜졌습니다.", "since": NOW - 600, "ended": NOW}), writer.jobs(JOBS), writer.jobs(JOBS[:1]),
            ):
                self.check(*made, reader)

    def test_the_form_of_a_text(self):
        text = "\n".join(["Demo의 리포트입니다.", "살펴볼 것이 있습니다.", "", "- 가동률 (%): 99.2 (앞 기간 98.15)", "- 장애 건수: 7 (앞 기간 12)", "", "할 일", "- [바로] 디스크 고장", "  바꾸세요.", "", "- [곧] 저장 공간", "", "끝입니다."])
        self.assertEqual(mail_look.parts(text), [
            ("say", "Demo의 리포트입니다."), ("say", "살펴볼 것이 있습니다."), ("rows", [("가동률 (%): 99.2 (앞 기간 98.15)", []), ("장애 건수: 7 (앞 기간 12)", [])]),
            ("head", "할 일"), ("rows", [("[바로] 디스크 고장", ["바꾸세요."]), ("[곧] 저장 공간", [])]), ("say", "끝입니다."),
        ])
        page = self.check("리포트", text)
        self.assertIn("앞 기간 98.15 (▲ 1.05)", page)
        self.assertIn("앞 기간 12 (▼ 5)", page)
        self.assertIn("99.2&nbsp;%", page)
        # A heading may end with a bracket, and a sentence below another one is none.
        self.assertEqual([kind for kind, _ in mail_look.parts("많이 쓴 사용자 (GPU 시간)\n- kim: 7\n\n이렇게 됐습니다.\n그렇습니다.")], ["head", "rows", "say", "say"])

    def test_only_words_of_ours_become_a_badge(self):
        for reader in ("ko", "en"):
            for name in mail_look.BADGES:
                word = language.say(name, reader)
                self.assertIn(f">{word}</span>", mail_look.drawn("s", f"[{word}] 디스크\n- a", "bad", reader), word)
        self.assertIn(">[old] train", mail_look.drawn("s", "[old] train (작업 7)\n  실패", "bad", "ko"))
        self.assertEqual({name for name in mail_look.BADGES if language.say(name, "en") == name}, set())

    def test_names_from_outside_stay_text(self):
        page = self.check('<img src=x onerror="a"> & co', '- <script>a</script>\n  "b" </td>')
        self.assertNotIn("<script>", page)
        self.assertNotIn("<img", page)
        self.assertIn('href="https://a/?b=1&amp;c=&quot;d"', mail_look.drawn("s", "t", "bad", "ko", ("Open", 'https://a/?b=1&c="d')))

    def test_a_program_that_knows_no_style_sheet_shows_it(self):
        """Gmail throws a style sheet and what has a position away, and cuts a mail of more than 102 KB."""
        page = self.check(*alerts.Writer("Demo").started([{**PROBLEMS[0], "title": f"gpu{number} 꺼짐"} for number in range(150)], 0))
        self.assertLess(len(page.encode()), 100_000)
        for wrong in ("<style", "class=", "<script", "position:", "flex", "grid", "<img", "http://"):
            self.assertNotIn(wrong, page)

    def test_an_alarm_goes_out_without_its_looks_too(self):
        for strange in ("- 버전: 1.2.3 (앞 버전 1.2.2)\n- a: 2", "- a: , (b .)\n- c: 1", "", "\n\n", "- ", "  b", "[고장]"):
            self.assertTrue(mail_look.drawn("s", strange, "bad", "ko"), strange)
        with mock.patch.object(mail_look, "_page", side_effect=ValueError), mock.patch.object(messages, "send_mail") as send, self.assertLogs(mail_look.logger, "ERROR"):
            messages.send("mail", {"mail_to": ["a@example.com"]}, "장애", "본문", "alert.started", {"problems": []})
        self.assertEqual((send.call_args.args[3], send.call_args.kwargs["drawn"]), ("본문", ""))


if __name__ == "__main__":
    unittest.main()
