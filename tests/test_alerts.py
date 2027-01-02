"""Checks of the messages about problems and failed jobs. They go to a small mail server and a small web server inside the test."""

import email
import http.server
import json
import math
import os
import socketserver
import sys
import tempfile
import threading
import time
import unittest
from datetime import date, datetime
from email import contentmanager, policy
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi import HTTPException  # noqa: E402

from backend import alerts, d_aquila, language, ledger, messages, upkeep  # noqa: E402
from backend.alerts import Findings, Problem  # noqa: E402


class OldProgram(contentmanager.ContentManager):
    """Reads a mail like a program that knows no drawn form: get_content() of a mail that has both is its text."""

    def get_content(self, msg, *args, **more):
        plain = msg.get_body(("plain",)) if msg.get_content_type() == "multipart/alternative" else None
        return contentmanager.raw_data_manager.get_content(plain or msg, *args, **more)


mail_policy = policy.default.clone(content_manager=OldProgram())


class MailServer(socketserver.ThreadingTCPServer):
    """Accepts mail like a real server. `refuse` holds addresses it does not want. `slow`: how many seconds it needs to look at a mail that it has. `goodbye`: its last word."""

    allow_reuse_address = True
    daemon_threads = True

    class Handler(socketserver.StreamRequestHandler):
        def handle(self):
            say = lambda text: self.wfile.write(f"{text}\r\n".encode())  # noqa: E731
            say("220 test")
            to = []
            while line := self.rfile.readline().decode().strip():
                word = line.split(" ")[0].upper()
                if word == "EHLO":
                    say("250-test")
                    say("250 AUTH PLAIN" if self.server.login else "250 HELP")
                elif word == "AUTH":
                    say("535 5.7.8 Username and Password not accepted")
                elif word == "MAIL":
                    to = []
                    say("250 ok")
                elif word == "RCPT":
                    address = line[line.index("<") + 1:line.index(">")]
                    if address in self.server.refuse:
                        say("550 no such user")
                    else:
                        to.append(address)
                        say("250 ok")
                elif word == "DATA":
                    say("354 go")
                    data = b""
                    while (part := self.rfile.readline()) != b".\r\n":
                        data += part
                    self.server.mails.append((to, email.message_from_bytes(data, policy=mail_policy)))
                    time.sleep(self.server.slow)
                    say("250 ok")
                elif word == "QUIT":
                    say(self.server.goodbye)
                    return
                else:
                    say("250 ok")

    def __init__(self):
        super().__init__(("127.0.0.1", 0), self.Handler)
        self.mails, self.refuse, self.login, self.slow, self.goodbye = [], set(), False, 0.0, "221 bye"
        threading.Thread(target=self.serve_forever, daemon=True).start()

    def settings(self, **more):
        return {"smtp_host": "127.0.0.1", "smtp_port": self.server_address[1], "smtp_tls": False, "smtp_from": "d-aquila@example.com",
                "email_recipients": ["ops@example.com"], "enabled_events": list(alerts.PROBLEMS), **more}


class WebServer(http.server.ThreadingHTTPServer):
    """Stands for Teams, Telegram, Slack and the service that waits for a sign of life. `answers` has what it says at an address, the rest is fine."""

    daemon_threads = True

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            data = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            asked = json.loads(data) if data else None
            self.server.heard.append((self.path, asked))
            answer = self.server.answers.get(self.path.rsplit("/", 1)[-1], (200, {}))
            code, body = answer(asked) if callable(answer) else answer
            self.send_response(code)
            self.end_headers()
            self.wfile.write(json.dumps(body).encode())

        do_GET = do_POST

        def log_message(self, *_):
            pass

    def __init__(self):
        super().__init__(("127.0.0.1", 0), self.Handler)
        self.heard, self.answers = [], {}
        self.url = f"http://127.0.0.1:{self.server_address[1]}"
        threading.Thread(target=self.serve_forever, daemon=True).start()

    def stop(self):
        self.shutdown()
        self.server_close()


class WithMailServer(unittest.TestCase):
    def setUp(self):
        self.server = MailServer()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        patient = mock.patch.object(alerts, "SLOW_WAY", 60)  # On a slow PC as well these tests see the outcome at once.
        patient.start()
        self.addCleanup(patient.stop)

    @property
    def subjects(self):
        return [mail["Subject"] for _, mail in self.server.mails]


class MailTests(WithMailServer):
    def test_a_mail_arrives_whole(self):
        messages.send_mail(self.server.settings(), ["a@example.com", "b@example.com"], "장애:\n gpu11 꺼짐", "본문입니다.\n둘째 줄")
        to, mail = self.server.mails[0]
        self.assertEqual(to, ["a@example.com", "b@example.com"])
        self.assertEqual(mail["Subject"], "장애: gpu11 꺼짐")
        self.assertEqual(mail.get_content().replace("\r\n", "\n"), "본문입니다.\n둘째 줄")
        self.assertEqual(mail["Auto-Submitted"], "auto-generated")

    def test_a_mail_that_the_server_has_is_sent(self):
        """Otherwise the same alarm would come again and again. Before it takes a mail the server may look into it for a while, and not every one says goodbye as it should."""
        self.server.slow = 0.6
        with mock.patch.object(messages, "TIMEOUT", 0.3):
            messages.send_mail(self.server.settings(), ["a@example.com"], "slow", "")
        self.server.slow = 0.0
        for self.server.goodbye in ("421 4.4.2 closing", "250 ok"):
            messages.send_mail(self.server.settings(), ["a@example.com"], self.server.goodbye, "")
        self.server.refuse = {"b@example.com"}
        with self.assertRaises(messages.PartlySent):
            messages.send_mail(self.server.settings(), ["a@example.com", "b@example.com"], "partly", "")
        with self.assertRaises(messages.SendError):
            messages.send_mail(self.server.settings(), ["b@example.com"], "to nobody", "")
        self.assertEqual(self.subjects, ["slow", "421 4.4.2 closing", "250 ok", "partly"])

    def test_a_file_goes_with_it(self):
        messages.send_mail(self.server.settings(), ["a@example.com"], "리포트", "본문", {"report-2026-11.xlsx": b"PK\x03\x04"})
        mail = self.server.mails[0][1]
        text, file = mail.iter_parts()
        self.assertEqual((text.get_content().strip(), file.get_filename(), file.get_content()), ("본문", "report-2026-11.xlsx", b"PK\x03\x04"))

    def test_the_drawn_form_goes_beside_the_text(self):
        """A program shows the last form that it knows, so the text has to stand first. A file belongs to both."""
        for files in (None, {"report-2026-11.xlsx": b"PK\x03\x04"}):
            messages.send_mail(self.server.settings(), ["a@example.com"], "장애", "본문", files, drawn="<p>본문</p>")
            mail = self.server.mails[-1][1]
            if files:
                self.assertEqual(mail.get_content_type(), "multipart/mixed")
                mail, file = mail.iter_parts()
                self.assertEqual((file.get_filename(), file.get_content()), ("report-2026-11.xlsx", b"PK\x03\x04"))
            self.assertEqual((mail.get_content_type(), [(part.get_content_type(), part.get_content().strip()) for part in mail.iter_parts()]), ("multipart/alternative", [("text/plain", "본문"), ("text/html", "<p>본문</p>")]))

    def test_a_long_subject_keeps_its_spaces(self):
        for length in range(1, 60):
            subject = " ".join(["[D-aquila]", "가" * length, "제한 시간 초과 외 2건 gpu11 꺼짐 저장 공간 91% 사용"])
            messages.send_mail(self.server.settings(smtp_from="관제 알림 <d-aquila@example.com>"), ["a@example.com"], subject, "t")
            self.assertEqual(self.subjects[-1], subject)
        self.assertEqual(str(self.server.mails[-1][1]["From"]), "관제 알림 <d-aquila@example.com>")

    def reason(self, to=("a@example.com",), **more):
        with self.assertRaises(messages.SendError) as caught:
            messages.send_mail(self.server.settings(**more), list(to), "s", "t")
        return str(caught.exception)

    def test_reasons_are_told(self):
        self.assertIn("암호화(TLS)를 지원하지 않습니다", self.reason(smtp_tls=True))
        self.assertIn("찾을 수 없습니다", self.reason(smtp_host="no-such-host.invalid"))
        self.assertIn("보내는 주소가 올바르지 않습니다", self.reason(smtp_from="nobody"))
        self.assertIn("메일 주소가 올바르지 않습니다", self.reason(to=["a@example.com\nBcc: b@example.com"]))
        self.assertIn("로그인이 필요 없는 서버라면", self.reason(smtp_username="me", smtp_password="x"))
        self.server.login = True
        self.assertIn("계정이나 비밀번호를 거절", self.reason(smtp_username="me", smtp_password="x"))
        self.server.refuse = {"a@example.com"}
        self.assertIn("받는 사람 주소를 거절", self.reason())
        self.server.shutdown()
        self.server.server_close()
        self.assertIn("연결을 거부합니다", self.reason())

    def test_a_refused_address_does_not_stop_the_others(self):
        self.server.refuse = {"gone@example.com"}
        with self.assertRaises(messages.PartlySent):
            messages.send_mail(self.server.settings(), ["a@example.com", "gone@example.com"], "s", "t")
        self.assertEqual(self.server.mails[0][0], ["a@example.com"])

    def test_only_web_addresses_are_posted_to(self):
        with self.assertRaises(messages.SendError):
            messages.post("file:///etc/passwd", {})


LINES = "Demo에서 장애 2건이 발생했습니다.\n\n- n1 <꺼짐>\n  Slurm 상태 DOWN & away\n  시작: 2026-12-24 10:00\n\n- n2 꺼짐\n  핑 응답 없음\n\n해결되면 알려 드립니다."
TOKEN = "123456789:AAE-abcdefghijklmnopqrstuvwxyz012345"


class MessengerTests(unittest.TestCase):
    def setUp(self):
        self.web = WebServer()
        self.addCleanup(self.web.stop)
        patch = mock.patch.object(messages, "TELEGRAM", self.web.url)
        patch.start()
        self.addCleanup(patch.stop)

    def send(self, channel, event="alert.started", text=LINES, solved=True, **settings):
        messages.send(channel, settings, "장애: n1 <꺼짐> 외 1건", text, event, {"problems": [{"solved": solved}]})
        return self.web.heard[-1][1]

    def reason(self, channel, **settings):
        with self.assertRaises(messages.SendError) as caught:
            self.send(channel, **settings)
        return str(caught.exception)

    def test_teams_gets_a_card(self):
        sent = self.send("teams", teams_webhook_url=f"{self.web.url}/teams?sig=1", page_url="http://aquila:8000")
        card = sent["attachments"][0]["content"]
        self.assertEqual((sent["type"], sent["attachments"][0]["contentType"], card["type"]), ("message", "application/vnd.microsoft.card.adaptive", "AdaptiveCard"))
        self.assertEqual((card["body"][0]["style"], card["body"][0]["items"][0]["text"]), ("attention", "장애: n1 <꺼짐> 외 1건"))
        words = [block["text"] for block in card["body"][1:]]
        self.assertEqual(words, ["Demo에서 장애 2건이 발생했습니다.", "n1 <꺼짐>", "Slurm 상태 DOWN & away", "시작: 2026-12-24 10:00", "n2 꺼짐", "핑 응답 없음", "해결되면 알려 드립니다."])
        self.assertEqual([block["text"] for block in card["body"][1:] if block.get("weight") == "bolder"], ["n1 <꺼짐>", "n2 꺼짐"])
        self.assertEqual(card["actions"], [{"type": "Action.OpenUrl", "title": "화면 열기", "url": "http://aquila:8000"}])
        self.assertNotIn("actions", self.send("teams", "alert.ended", teams_webhook_url=f"{self.web.url}/teams")["attachments"][0]["content"])

    def test_the_old_way_into_teams_is_gone(self):
        for address in ("https://outlook.office.com/webhook/1", "https://demo.webhook.office.com/webhookb2/1"):
            self.assertIn("워크플로에서 새 주소", self.reason("teams", teams_webhook_url=address))
        self.assertFalse(messages.is_old_teams("https://prod-1.westus.logic.azure.com/workflows/1?x=webhook.office.com"))

    def test_slack_gets_its_own_form(self):
        sent = self.send("slack", slack_webhook_url=f"{self.web.url}/slack", page_url="http://aquila:8000", language="en")
        self.assertEqual(sent["text"], "🔴 장애: n1 &lt;꺼짐&gt; 외 1건")
        parts = [block["text"]["text"] for block in sent["attachments"][0]["blocks"]]
        self.assertEqual((parts[1], parts[-1]), ("*n1 &lt;꺼짐&gt;*\nSlurm 상태 DOWN &amp; away\n시작: 2026-12-24 10:00", "<http://aquila:8000|Open D-aquila>"))

    def test_another_program_gets_the_values(self):
        self.assertEqual(self.send("webhook", webhook_url=f"{self.web.url}/hook"), {"event": "alert.started", "payload": {"problems": [{"solved": True}]}})

    def test_the_end_of_an_alarm_is_green_only_when_it_was_solved(self):
        """What nobody watches any more was not repaired."""
        for solved, mark, style, color in ((True, "🟢 ", "good", "#2e9e44"), (False, "", "emphasis", "#0a69b8")):
            slack = self.send("slack", "alert.ended", solved=solved, slack_webhook_url=f"{self.web.url}/slack")
            self.assertEqual((slack["text"].partition("장애")[0], slack["attachments"][0]["color"]), (mark, color))
            card = self.send("teams", "alert.ended", solved=solved, teams_webhook_url=f"{self.web.url}/teams")
            self.assertEqual(card["attachments"][0]["content"]["body"][0]["style"], style)
            self.assertTrue(self.send("telegram", "alert.ended", solved=solved, **self.telegram("1"))["text"].startswith(f"{mark}<b>장애"))
            with mock.patch.object(messages, "send_mail") as mail:
                messages.send("mail", {}, "해결: n1", LINES, "alert.ended", {"problems": [{"solved": solved}]})
            self.assertIn(f"border-left:5px solid {color}", mail.call_args.kwargs["drawn"])

    def telegram(self, *chats, **more):
        return {"telegram_token": TOKEN, "telegram_chats": [{"id": chat, "name": f"room {chat}"} for chat in chats], **more}

    def test_telegram_gets_a_short_text(self):
        sent = self.send("telegram", **self.telegram("-100"), page_url="http://aquila:8000")
        self.assertEqual((self.web.heard[-1][0], sent["chat_id"], sent["parse_mode"]), (f"/bot{TOKEN}/sendMessage", "-100", "HTML"))
        self.assertIn("🔴 <b>장애: n1 &lt;꺼짐&gt; 외 1건</b>\n\nDemo에서", sent["text"])
        self.assertIn("<b>n1 &lt;꺼짐&gt;</b>\nSlurm 상태 DOWN &amp; away", sent["text"])
        self.assertTrue(sent["text"].endswith("화면 열기: http://aquila:8000"))
        long = self.send("telegram", text="\n\n".join(f"- n{number} 꺼짐\n  {'가' * 900}" for number in range(40)), **self.telegram("1"))["text"]
        self.assertLess(len(long), 4096)
        self.assertEqual((long.count("<b>"), long[-1]), (long.count("</b>"), "…"))

    def test_a_group_that_got_another_number(self):
        self.web.answers["sendMessage"] = lambda asked: (400, {"description": "Bad Request: group chat was upgraded", "parameters": {"migrate_to_chat_id": -1007}}) if asked["chat_id"] == "-7" else (200, {})
        self.assertEqual(self.send("telegram", **self.telegram("-7"))["chat_id"], -1007)

    def test_one_chat_that_is_gone_does_not_stop_the_others(self):
        self.web.answers["sendMessage"] = lambda asked: (403, {"description": "Forbidden: bot was kicked"}) if asked["chat_id"] == "-7" else (200, {})
        with self.assertRaises(messages.PartlySent) as caught:
            self.send("telegram", **self.telegram("-7", "8"))
        self.assertIn("room -7: 봇이 대화방에 없거나", str(caught.exception))
        self.assertEqual([asked["chat_id"] for _, asked in self.web.heard], ["-7", "8"])
        self.assertNotIsInstance(self.fails("telegram", **self.telegram("-7")), messages.PartlySent)

    def fails(self, channel, **settings):
        with self.assertRaises(messages.SendError) as caught:
            self.send(channel, **settings)
        return caught.exception

    def test_a_chat_that_is_closed_for_a_moment_gets_a_second_chance(self):
        """The others have the message by then, so nobody sends it to this one again."""
        slept, busy = [], {}

        def answer(asked):
            code, more = busy.get(asked["chat_id"], [(200, {})]).pop(0) if busy.get(asked["chat_id"]) else (200, {})
            return code, {"description": "no", "parameters": more}
        self.web.answers["sendMessage"] = answer
        with mock.patch.object(messages.time, "sleep", slept.append):
            busy["-7"] = [(429, {"retry_after": 6})]
            self.send("telegram", **self.telegram("8", "-7"))
            self.assertEqual(([asked["chat_id"] for _, asked in self.web.heard], slept), (["8", "-7", "-7"], [6]))
            busy["-7"] = [(502, {}), (429, {"retry_after": 1})]
            with self.assertRaises(messages.PartlySent) as caught:
                self.send("telegram", **self.telegram("8", "-7"))
            self.assertIn("room -7: 알림을 너무 자주 보내서", str(caught.exception))
            self.assertEqual(slept, [6, messages.SOON])
            # Nobody waits for minutes, nor for a chat from which the bot was thrown out. And when nobody got it, it is sent again as a whole later.
            for code, more, chats, wrong in ((429, {"retry_after": 300}, ("8", "-7"), messages.PartlySent), (403, {}, ("8", "-7"), messages.PartlySent), (429, {"retry_after": 6}, ("-7",), messages.SendError)):
                busy["-7"] = [(code, more)]
                with self.assertRaises(wrong) as caught:
                    self.send("telegram", **self.telegram(*chats))
                self.assertEqual(isinstance(caught.exception, messages.PartlySent), wrong is messages.PartlySent)
            self.assertEqual(slept, [6, messages.SOON])

    def test_the_token_is_never_told(self):
        self.assertIn("봇 토큰이 아닙니다", self.reason("telegram", **self.telegram("1", telegram_token="secret/../token")))
        for code in (401, 404, 409, 429, 500):
            self.web.answers["sendMessage"] = (code, {"description": "no"})
            self.assertNotIn(TOKEN[:9], self.reason("telegram", **self.telegram("1")))
        for place in ("http://127.0.0.1:1", "http://no-such-host.invalid", "http://127.0.0.1:99999"):
            with mock.patch.object(messages, "TELEGRAM", place):
                self.assertNotIn(TOKEN[:9], self.reason("telegram", **self.telegram("1")))

    def test_the_chats_of_a_bot_are_found(self):
        def group(number, name, **more):
            return {"chat": {"id": number, "title": name, "type": "supergroup"}, **more}

        self.web.answers["getMe"] = (200, {"ok": True, "result": {"first_name": "Aquila", "username": "aquila_bot"}})
        self.web.answers["getUpdates"] = (200, {"ok": True, "result": [
            {"message": {"chat": {"id": 5, "first_name": "Kim", "type": "private"}, "text": "/start"}},
            {"my_chat_member": group(-1, "Ops", new_chat_member={"status": "member"})},
            {"my_chat_member": group(-2, "Left", new_chat_member={"status": "member"})}, {"my_chat_member": group(-2, "Left", new_chat_member={"status": "kicked"})},
            {"message": group(-3, "Small", migrate_to_chat_id=-1003)}, {"message": group(-1003, "Large")}, {"poll": {}},
        ]})
        found = messages.telegram_chats(TOKEN)
        self.assertEqual(found["bot"], {"name": "Aquila", "username": "aquila_bot"})
        self.assertEqual([(chat["id"], chat["name"], chat["kind"]) for chat in found["chats"]], [("5", "Kim", "person"), ("-1", "Ops", "group"), ("-1003", "Large", "group")])

    def test_what_went_wrong_is_told_in_words(self):
        address = f"{self.web.url}/hook?key=secret"
        for code, words in ((403, "다시 복사"), (404, "새 주소를 만드세요"), (410, "새 주소를 만드세요"), (429, "잠시 막았습니다"), (500, "거절했습니다. (HTTP 500)")):
            self.web.answers["hook?key=secret"] = (code, {})
            self.assertIn(words, self.reason("webhook", webhook_url=address))
        self.assertIn("연결을 거부합니다", self.reason("webhook", webhook_url="http://127.0.0.1:1/secret"))
        self.assertIn("'no-such-host.invalid' 이름을 찾을 수 없습니다", self.reason("webhook", webhook_url="http://no-such-host.invalid/secret"))
        for wrong in ("example.com/hook", "https://", "https://a b/c", "https://a:0/", "https://a:x/", "file:///etc/passwd", "https://[::1/x"):
            self.assertEqual(self.reason("webhook", webhook_url=wrong), messages.NO_ADDRESS, wrong)


class JudgeTests(unittest.TestCase):
    def test_nodes(self):
        states = {"n1": "ALLOCATED", "n2": "DOWN+NOT_RESPONDING", "n3": "IDLE+DRAIN", "n4": "IDLE+POWERED_DOWN", "n5": "DOWN+DRAIN+MAINT", "n6": "DOWN+POWERED_DOWN"}
        found = alerts.judge_nodes({"name": name, "state": state, "reason": ""} for name, state in states.items())
        self.assertEqual([item.key for item in found.bad], ["node.down:n2", "node.drain:n3", "node.down:n6"])
        self.assertEqual(found.good, {"node.down:n1", "node.drain:n1", "node.down:n3", "node.down:n4", "node.drain:n4"})

    @staticmethod
    def box(*states, name="ME484", place="oss01/box", host="oss01", **about):
        """`states`: one of each bay, or what is special about it."""
        plain = {"why": "", "model": "", "serial": "", "group": "tank / raidz2-0"}
        return {"id": place, "host": host, "name": name, "slots": [{"slot": slot, **plain, **(one if isinstance(one, dict) else {"state": one}), **about} for slot, one in enumerate(states)]}

    def test_a_shelf_that_vanishes(self):
        """One message for all of its disks. It is over when somebody hears of the shelf again, and not when its server is silent."""
        gone, taken = {"state": "unknown", "lost": "gone"}, {"state": "unknown", "lost": "taken"}
        key = "disk.failed:oss01/box:together"
        for bays, bad, good in (
            ([gone] * 4, [key], set()), (["ok", gone, gone, taken], [key], set()), ([taken] * 4, [f"{key} weak"], {key}), (["unknown"] * 4, [], set()), (["unknown", "ok"], [], {key, f"{key} weak"}),
        ):
            found = alerts.judge_bays([self.box(*bays)])
            self.assertEqual(([one.key for one in found.bad], {one for one in found.good if "together" in one}), (bad, good))
        found = alerts.judge_bays([self.box(*[gone] * 24)])
        self.assertEqual((found.bad[0].title, found.bad[0].server, alerts.is_urgent(found.bad[0].key)), ("ME484 디스크 24개에 한꺼번에 문제가 생김", "oss01", True))

    def test_a_pool_that_misses_a_disk(self):
        short = {"pool": "zfs tank", "name": "tank", "short": True}
        key = "disk.failed:oss01:zfs tank pool"

        def judged(pools, *states, known=None, **about):
            found = alerts.judge_bays([self.box(*states, **about)], {"oss01": pools}, known)
            return [one.key for one in found.bad], found.good

        self.assertEqual(judged([short], "ok", "empty")[0], [key], "no bay tells of it")
        self.assertEqual(alerts.judge_bays([], {"oss01": [short]}).bad[0].title, "oss01 디스크 그룹에서 디스크가 빠져 있음: tank")
        # A bay tells of it already, and a disk of another pool does not.
        self.assertEqual(judged([short], "ok", "rebuild"), ([], {f"disk.failed:oss01/box:{slot}{more}" for slot in (0, 1) for more in ("", " weak")} | {"disk.failed:oss01/box:together", "disk.failed:oss01/box:together weak"}))
        self.assertEqual(judged([short], "failed", group="")[0], ["disk.failed:oss01/box:0"], "only the management controller knows this disk")
        self.assertEqual(judged([short], "failed", group="tank2 / mirror-0")[0], ["disk.failed:oss01/box:0", key])
        # It ends when the pool is whole, and stays when nobody can say that.
        for pools, over in (([], True), ([{"pool": "zfs other", "name": "other", "short": True}], True), ([{"pool": "zfs", "name": "zfs", "short": False}], False), ([{**short, "short": False}], False), (None, False)):
            self.assertEqual(key in judged(pools, "ok", known={key: True})[1], over, pools)
        self.assertNotIn(key, alerts.judge_bays([], {}, {key: True}).good, "an older program on the server says nothing of pools")

    def test_a_worn_ssd_hides_no_other_sign(self):
        """It stays worn for months. What else is wrong with it is news all the same, and people hear of each only once."""
        key, now = "disk.failed:oss01/box:0", 1e9
        worn = lambda percent, why="", state="warn", more="alone": {"state": state, "why": why, "ssd": True, "worn": percent, "nearly_worn": more, "serial": "A1"}  # noqa: E731
        fine = {"state": "ok", "ssd": True, "worn": 0}
        with tempfile.TemporaryDirectory() as folder:
            book = alerts.ProblemBook(Path(folder) / "book.json")
            for bay, wanted in (
                    (worn(91), [f"{key} worn weak"]), (worn(92, "predicted failure", more="too"), [f"{key} worn weak", f"{key} weak"]), (worn(92), [f"{key} worn weak"]),
                    # Nobody says how worn it is, or an array has its own word for it: that is no end.
                    ({"state": "ok", "ssd": True, "worn": None}, [f"{key} worn weak"]), (worn(95, "the SSD is nearly worn out", more="said"), [f"{key} worn weak", f"{key} weak"]),
                    (worn(95, state="rebuild", more="too"), [f"{key} worn weak"]), ({"state": "unknown", "ssd": True, "worn": 95}, [f"{key} worn weak"]), (fine, [])):
                for _ in range(40):
                    now += 60
                    book.update(alerts.judge_bays([self.box(bay)], {}, book.known({"disk.failed"})), now)
                self.assertEqual(sorted(name for name, item in book.items.items() if not item.get("closed")), sorted(wanted), bay)
        one, = alerts.judge_bays([self.box(worn(104, "정해진 수명의 104%를 씀"))]).bad
        self.assertEqual((one.title, one.detail, one.server, alerts.is_urgent(one.key)), ("ME484 0번 SSD 수명이 거의 다함", "정해진 수명의 104%를 씀 · 일련번호 A1 · tank / raidz2-0", "oss01", False))
        self.assertEqual(alerts.judge_bays([self.box({**worn(93), "called": "nvme0n1"})]).bad[0].title, "ME484의 nvme0n1 SSD 수명이 거의 다함")
        # A hard disk came in its place.
        self.assertIn(f"{key} worn weak", alerts.judge_bays([self.box("ok")], {}, {f"{key} worn weak": True}).good)

    def test_a_problem_of_a_newer_version_ends(self):
        """Somebody went back to this version, and the file holds a kind that it has never heard of."""
        with tempfile.TemporaryDirectory() as folder:
            book = alerts.ProblemBook(Path(folder) / "book.json")
            new, old = (alerts.Problem(kind, "x", "trouble") for kind in ("quantum.flat", "link.down"))
            with mock.patch.dict(alerts.PROBLEMS, {"quantum.flat": "new"}):
                for now in range(1000, 1700, 60):
                    book.update(alerts.Findings([new, old]), now)
            self.assertEqual((len(book.open_problems()), book.ending(0)), (2, []))
            book.update(alerts.Findings(), 1700)
            self.assertEqual(book.ending(1700), [alerts.care.trouble_id("quantum.flat", "x", 1000)])  # It is over, and not sure yet.
            for now in (1760, 1900):
                book.update(alerts.Findings(), now)
            self.assertEqual(([row["key"] for row in book.open_problems()], book.ending(1900)), ([old.key], []))
            self.assertEqual(book.ending(1750), [alerts.care.trouble_id("quantum.flat", "x", 1000)])  # The list of that time did not have it yet.

    def test_what_the_check_of_a_pool_found(self):
        damaged, mended = "disk.failed:oss01:zfs tank damaged", "disk.failed:oss01:zfs tank mended weak"
        said = lambda **more: {"oss01": {"fresh": True, "unsure": [], "pools": [{"pool": "zfs tank", "name": "tank", "last": 1e9, "damaged": 0, "mended": 0, "how": "", "much": 0, "state": "ok", **more}]}}  # noqa: E731
        for about, bad, good, gone in (
                ({}, [], {damaged, mended}, set()), ({"damaged": 3, "state": "damaged"}, [damaged], set(), set()), ({"mended": 1e9, "how": "repaired", "much": 131072, "state": "repaired"}, [mended], {damaged}, set()),
                # What was repaired and what is left were found by the same check, and that is one message.
                ({"damaged": 3, "mended": 1e9, "how": "repaired", "much": 9, "state": "damaged"}, [damaged], set(), set()),
                ({"mended": 1e9, "how": "differs", "state": "differs", "damaged": None}, [mended], set(), set()), ({"mended": 9e8, "how": "repaired"}, [], {damaged}, {mended}), ({"damaged": None, "mended": None, "state": "unknown"}, [], set(), set())):
            found = alerts.judge_checks(said(**about), {mended})
            self.assertEqual(([one.key for one in found.bad], found.good, found.gone), (bad, good, gone), about)
        one, = alerts.judge_checks(said(damaged=3, state="damaged"), ()).bad
        self.assertEqual((one.title, one.server, alerts.is_urgent(one.key)), ("oss01 디스크 그룹에 손상된 데이터가 있음: tank", "oss01", True))
        one, = alerts.judge_checks(said(mended=1e9, how="repaired", much=131072, state="repaired"), ()).bad
        self.assertIn("데이터 128 KB가", one.detail)
        self.assertFalse(alerts.is_urgent(one.key))

    def test_a_server_that_forgets_its_dead_disk(self):
        """It starts over the network and remembers nothing. The bay looks empty, but the pool still misses the disk: the alarm goes on, and there is no second one."""
        short, bay = [{"pool": "zfs tank", "name": "tank", "short": True}], "disk.failed:oss01/box:1"
        with tempfile.TemporaryDirectory() as folder:
            book = alerts.ProblemBook(Path(folder) / "book.json")
            looks = [(["ok", "failed"], []), *[(["ok", "empty"], short)] * 5, (["ok", "empty"], [{"pool": "zfs", "name": "zfs", "short": False}]), (["ok", "rebuild"], [])]
            for minute, (states, pools) in enumerate([looks[0]] * 4 + looks[1:]):
                book.update(alerts.judge_bays([self.box(*states)], {"oss01": pools}, book.known({"disk.failed"})), 1e9 + 60 * minute)
                self.assertEqual([one["key"] for one in book.now()], [bay] if states[1] != "rebuild" else [], minute)
            for minute in range(20, 40):
                book.update(alerts.judge_bays([self.box("ok", "ok")], {"oss01": []}, book.known({"disk.failed"})), 1e9 + 60 * minute)
            self.assertEqual(book.open_problems(), [])
            # The bays of some servers have no numbers of their own. Then not even the bay is left.
            book.update(alerts.Findings([Problem("disk.failed", "oss01/inside:7", "t", "")]), 1e9 + 5000)
            book.update(alerts.Findings([Problem("disk.failed", "oss01/inside:7", "t", "")]), 1e9 + 5300)
            self.assertEqual(alerts.judge_bays([self.box("ok")], {"oss01": short}, book.known({"disk.failed"})).bad, [])

    def test_a_node_that_is_down_in_slurm_only(self):
        rows = [{"name": "n1", "state": "DOWN", "on": True}, {"name": "n2", "state": "DOWN", "on": False}, {"name": "n3", "state": "DOWN", "on": None}]
        self.assertEqual([(item.key, item.title, item.detail) for item in alerts.judge_nodes(rows).bad], [
            ("node.down:n1", "n1 Slurm에서만 꺼짐", "서버는 켜져 있습니다. Slurm 상태 DOWN"),
            ("node.down:n2", "n2 꺼짐", "Slurm 상태 DOWN"), ("node.down:n3", "n3 꺼짐", "Slurm 상태 DOWN"),
        ])

    def test_targets(self):
        up, down = {"health": "up"}, {"health": "down", "lastError": "Get \"http://n2:9100\": dial tcp 10.0.0.2:9100: connect: connection refused"}
        targets = [
            {"job": "node-exporter", "instance": "10.0.0.1:9100", **up}, {"job": "dcgm-exporter", "instance": "10.0.0.1:9400", **up},
            {"job": "node-exporter", "instance": "10.0.0.2:9100", **down}, {"job": "dcgm-exporter", "instance": "10.0.0.2:9400", **down},
            {"job": "node-exporter", "instance": "n3:9100", **down}, {"job": "node-exporter", "instance": "10.0.0.4:9100", "health": "unknown"},
        ]
        found = alerts.judge_targets(targets, {"10.0.0.2": "gpu02"}, {"n3"})
        self.assertEqual([(item.title, item.detail) for item in found.bad],
                         [("gpu02 측정 중단", "dcgm-exporter, node-exporter 응답 없음 (10.0.0.2:9100: connect: connection refused)")])
        self.assertEqual(found.good, {"target.down:10.0.0.1"})

    def test_a_server_that_is_off_is_not_a_program_that_stopped(self):
        targets = [{"job": job, "instance": f"{host}:{port}", "health": health, "answered": answered} for host, job, port, health, answered in (
            ("nas01", "node-exporter", 9100, "down", True), ("nas01", "dcgm-exporter", 9400, "down", True), ("web01", "node-exporter", 9100, "down", True), ("web01", "dcgm-exporter", 9400, "unknown", True),
            ("web02", "node-exporter", 9100, "down", True), ("web02", "dcgm-exporter", 9400, "up", True), ("new1", "node-exporter", 9100, "down", False),
        )]
        self.assertEqual(sorted(alerts.all_silent(targets)), ["nas01"])  # The other one is asked at this moment, and one never answered.
        names = {"10.0.0.5": "nas01", "10.0.0.6": "web01"}
        found = alerts.judge_servers({"10.0.0.5": False, "10.0.0.6": True}, names, {"10.0.0.7"})
        self.assertEqual([(item.key, item.title, item.detail, item.server) for item in found.bad],
                         [("server.down:10.0.0.5", "nas01 서버 응답 없음", "서버가 꺼졌거나 네트워크가 끊겼습니다. 전원과 네트워크를 확인하세요.", "nas01")])
        self.assertEqual(found.good, {"server.down:10.0.0.6", "server.down:10.0.0.7"})
        self.assertTrue(alerts.is_urgent("server.down:10.0.0.5"))

        def said(*several, **more):
            return [item.detail for item in alerts.judge_servers(dict.fromkeys(several, False), names, set(), **more).bad]

        self.assertIn("한꺼번에", said("10.0.0.5", "10.0.0.6", alone=True)[0])
        self.assertNotIn("한꺼번에", said("10.0.0.5", alone=True)[0])  # The only one: it is as likely the server itself.
        self.assertEqual(said("10.0.0.5", "10.0.0.6", alone=True, power=lambda host: "off" if host == "10.0.0.5" else "on")[0], "관리 보드에 따르면 전원이 꺼져 있습니다.")
        self.assertEqual(said("10.0.0.5", power=lambda host: "on"), ["전원은 켜져 있는데 답하지 않습니다. 화면(콘솔)을 확인하세요."])

    def test_what_the_board_says_about_a_node_that_is_down(self):
        rows = [{"name": name, "state": "DOWN", "on": on, "power": power} for name, on, power in (("n1", None, "off"), ("n2", False, "on"), ("n3", True, "off"), ("n4", None, ""))]
        self.assertEqual([item.detail for item in alerts.judge_nodes(rows).bad], [
            "관리 보드에 따르면 전원이 꺼져 있습니다. Slurm 상태 DOWN", "전원은 켜져 있는데 답하지 않습니다. 화면(콘솔)을 확인하세요. Slurm 상태 DOWN",
            "서버는 켜져 있습니다. Slurm 상태 DOWN", "Slurm 상태 DOWN",
        ])

    def test_values_between_two_limits_change_nothing(self):
        heat = alerts.judge_heat({"a": 85, "b": 82, "c": 60})
        self.assertEqual(([item.place for item in heat.bad], heat.good), (["a"], {"gpu.hot:c", "gpu.hot:a severe", "gpu.hot:b severe", "gpu.hot:c severe"}))
        disks = alerts.judge_disks({"mountpoint": place, "usage_percent": used, "free_bytes": 5 << 30} for place, used in (("/", 90), ("/home", 89), ("/data", 20)))
        severe = {f"disk.full:{place} severe" for place in ("/", "/home", "/data")}
        self.assertEqual(([item.detail for item in disks.bad], disks.good), (["5 GB 남았습니다."], {"disk.full:?", "disk.full:/data"} | severe))

    def test_what_gets_much_worse_is_urgent(self):
        room = lambda used, **more: alerts.judge_space([{"mountpoint": "/a", "usage_percent": used, "free_bytes": 1 << 30, **more}])  # noqa: E731
        self.assertEqual([(item.key, alerts.is_urgent(item.key)) for item in room(98).bad], [("disk.full:/a", False), ("disk.full:/a severe", True)])
        self.assertEqual(([item.key for item in room(97.5).bad], room(97.5).good), (["disk.full:/a"], set()))  # Between the two nothing changes.
        self.assertEqual(room(96).good, {"disk.full:/a severe"})
        self.assertEqual([(item.key, alerts.is_urgent(item.key)) for item in alerts.judge_heat({"n1": 92}).bad], [("gpu.hot:n1", False), ("gpu.hot:n1 severe", True)])
        self.assertEqual(alerts.judge_heat({"n1": 90}).good, set())
        self.assertEqual(alerts.judge_heat({"n1": 88}).good, {"gpu.hot:n1 severe"})
        self.assertTrue(alerts.is_urgent("cluster.problem:abc:disk.full:/a severe"))

    def test_the_limits_can_be_others(self):
        limits = alerts.Limits(gpu=75, storage=80)
        self.assertEqual([item.key for item in alerts.judge_heat({"a": 74, "b": 75, "c": 82}, limits).bad], ["gpu.hot:b", "gpu.hot:c", "gpu.hot:c severe"])
        self.assertEqual(alerts.judge_heat({"a": 69}, limits).good, {"gpu.hot:a", "gpu.hot:a severe"})
        self.assertEqual([item.key for item in alerts.judge_space([{"mountpoint": "/a", "usage_percent": 81, "free_bytes": 1}], limits).bad], ["disk.full:/a"])
        self.assertEqual(alerts.Limits(storage=99).storage_severe, 100)


NODE = lambda name: Problem("node.down", name, f"{name} 꺼짐", "Slurm 상태 DOWN")  # noqa: E731


class WatchTests(WithMailServer):
    def setUp(self):
        super().setUp()
        self.found = Findings()
        self.options = self.server.settings()
        patch = mock.patch.object(alerts, "started_at", lambda: self.started)
        patch.start()
        self.addCleanup(patch.stop)
        self.started = 0.0
        self.watcher = self.make()

    def make(self):
        return alerts.Watcher(self.folder, [alerts.Look(lambda: self.found)], lambda: self.options, lambda: alerts.Writer("Demo"))

    def run_for(self, start, end, bad=(), good=(), gone=()):
        self.found = Findings(list(bad), set(good), set(gone))
        for now in range(start, end, 30):
            self.watcher.step(1_000_000 + now)

    def test_one_mail_at_the_start_and_one_at_the_end(self):
        self.run_for(0, 3000, [NODE("n1")])
        self.assertEqual(self.subjects, ["[D-aquila] 장애: n1 꺼짐"])
        self.run_for(3000, 6000, good={"node.down:n1"})
        self.assertEqual(self.subjects[1:], ["[D-aquila] 해결: n1 꺼짐"])
        self.assertIn("50분", self.server.mails[1][1].get_content())
        self.assertEqual(self.watcher.problems.items, {})

    def test_what_is_wrong_now(self):
        """The screens show it at once, and whether it lasted long enough to be told."""
        self.assertIsNone(self.watcher.looked)
        full, last = Problem("disk.full", "/a", "/a 저장 공간 98% 사용"), Problem("disk.full", "/a severe", "/a 저장 공간이 거의 남지 않음 (98%)")
        shown = lambda: [(row["key"], row["sure"], row["urgent"], row["server"]) for row in self.watcher.problems.now()]  # noqa: E731
        node = Problem("node.down", "n1", "n1 꺼짐", server="n1")
        self.run_for(0, 30, [node, full])
        self.assertEqual((shown(), self.watcher.looked), ([("node.down:n1", False, True, "n1"), ("disk.full:/a", False, False, "")], 1_000_000))
        # The worse one stands for both, on the screens and in the settings.
        self.run_for(30, 300, [node, full, last])
        self.assertEqual(shown(), [("node.down:n1", True, True, "n1"), ("disk.full:/a severe", True, True, "")])
        self.assertEqual([row["key"] for row in self.watcher.status()["problems"]], ["node.down:n1", "disk.full:/a severe"])
        # What is over leaves the screens at once. People hear of it a little later.
        self.run_for(300, 330, [full, last], good={"node.down:n1"})
        self.assertEqual(shown(), [("disk.full:/a severe", True, True, "")])

    def test_a_short_break_is_not_told(self):
        self.run_for(0, 90, [NODE("n1")])
        self.run_for(90, 600, good={"node.down:n1"})
        self.assertEqual(self.subjects, [])

    def test_a_short_break_is_not_told_while_another_way_is_broken(self):
        """That one has still to hear of the end, so the problem is not forgotten yet. Everybody else has heard of it."""
        web, good = self.messenger(), {"node.down:n1"}
        web.answers["slack"] = (500, {})
        self.run_for(0, 300, [NODE("n1")])
        self.run_for(300, 600, good=good)
        self.run_for(600, 630, [NODE("n1")])
        self.run_for(630, 900, good=good)
        self.assertEqual(self.subjects, ["[D-aquila] 장애: n1 꺼짐", "[D-aquila] 해결: n1 꺼짐"])
        self.run_for(900, 1020, [NODE("n1")])
        self.assertEqual(len(self.subjects), 2)
        self.run_for(1020, 1080, [NODE("n1")])
        self.assertEqual(self.subjects[2:], ["[D-aquila] 장애: n1 꺼짐"])

    def test_nodes_that_fail_together_share_a_mail(self):
        self.run_for(0, 60, [NODE("n1")])
        self.run_for(60, 900, [NODE("n1"), NODE("n2"), NODE("n3")])
        self.assertEqual(self.subjects, ["[D-aquila] 장애: n1 꺼짐 외 2건"])
        self.run_for(900, 1200, [NODE("n3")], {"node.down:n1", "node.down:n2"})
        self.assertEqual(self.subjects[1:], ["[D-aquila] 해결: n1 꺼짐 외 1건"])
        self.assertIn("아직 남은 장애가 1건", self.server.mails[1][1].get_content())

    def test_silence_is_not_a_repair(self):
        self.run_for(0, 300, [NODE("n1")])
        slurm = Problem("slurm.down", "slurm", "Slurm 응답 없음", "")
        self.run_for(300, 900, [slurm])
        self.assertEqual(self.subjects, ["[D-aquila] 장애: n1 꺼짐", "[D-aquila] 장애: Slurm 응답 없음"])
        self.assertIn("1건도 아직 이어지고", self.server.mails[1][1].get_content())

    def test_a_restart_does_not_tell_twice(self):
        self.run_for(0, 300, [NODE("n1")])
        self.watcher = self.make()
        self.run_for(300, 900, [NODE("n1")])
        self.assertEqual(len(self.subjects), 1)
        self.watcher = self.make()
        self.run_for(900, 1200, good={"node.down:n1"})
        self.assertEqual(self.subjects[1:], ["[D-aquila] 해결: n1 꺼짐"])

    def test_the_new_memory_is_on_the_disk_before_the_old_one_goes(self):
        """Some file systems would keep an empty file when the power goes in between. Then nobody misses what does not come back with it."""
        done = []
        with mock.patch.object(alerts.os, "fsync", side_effect=lambda _: done.append("written")), mock.patch.object(alerts.os, "replace", side_effect=lambda *_: done.append("exchanged")):
            self.run_for(0, 30, [NODE("n1")])
            self.assertTrue(alerts._save(self.folder / "one.json", {}))
        self.assertEqual(done, ["written", "exchanged"] * 3)  # The problems, the ways and the one here.

    def test_a_restart_while_the_next_way_hangs_does_not_tell_twice(self):
        """Somebody restarts D-aquila because of the mail that has just come, while it still tries to reach Slack."""
        web, send = self.messenger(), messages.send

        def cut(channel, *rest):
            if channel == "slack":
                raise KeyboardInterrupt  # Nothing after this is done any more.
            send(channel, *rest)

        for start, what in ((0, {"bad": [NODE("n1")]}), (3000, {"good": {"node.down:n1"}})):
            with mock.patch.object(messages, "send", cut), self.assertRaises(KeyboardInterrupt):
                self.run_for(start, start + 600, **what)
            self.watcher = self.make()
            self.run_for(start + 600, start + 1200, **what)
        self.assertEqual(self.subjects, ["[D-aquila] 장애: n1 꺼짐", "[D-aquila] 해결: n1 꺼짐"])
        self.assertEqual(len(web.heard), 2)

    def hanging(self):
        """The mail server takes the sign-in and then says nothing until this gate is opened. Returns it, and what it was given."""
        gate, asked, send = threading.Event(), [], messages.send
        self.addCleanup(gate.set)

        def hang(channel, settings, subject, *rest):
            if channel == "mail":
                asked.append(subject)
                gate.wait(20)
            send(channel, settings, subject, *rest)

        for where, name, value in ((messages, "send", hang), (alerts, "SLOW_WAY", 1)):
            patch = mock.patch.object(where, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        return gate, asked

    def arrive(self):
        """Wait until everything that was on its way has an answer."""
        for thread in list(self.watcher.retry.on_the_way.values()):
            thread.join(20)

    def test_a_way_that_hangs_holds_up_nothing_else(self):
        """It held the round for two minutes, again and again, and nobody looked at the cluster in that time."""
        web, (gate, asked), began = self.messenger(), self.hanging(), time.monotonic()
        self.run_for(0, 300, [NODE("n1")])
        self.assertLess(time.monotonic() - began, 15)
        self.assertEqual(([asked["text"] for _, asked in web.heard], asked), (["🔴 장애: n1 꺼짐"], ["장애: n1 꺼짐"]))  # Once, however many rounds went by.
        self.run_for(300, 600, [NODE("n2")], {"node.down:n1"})
        self.assertEqual(([asked["text"] for _, asked in web.heard][1:], asked[1:], self.subjects), (["🔴 장애: n2 꺼짐", "🟢 해결: n1 꺼짐"], [], []))
        gate.set()
        self.arrive()
        self.run_for(600, 900, [NODE("n2")])
        self.arrive()
        self.assertEqual(self.subjects, ["[D-aquila] 장애: n1 꺼짐", "[D-aquila] 장애: n2 꺼짐", "[D-aquila] 해결: n1 꺼짐"])
        self.watcher = self.make()
        self.run_for(900, 1200, [NODE("n2")])
        self.assertEqual(len(self.subjects), 3)

    def test_what_a_hanging_way_did_not_take_comes_later(self):
        """What began and ended while it hung is told as well, and what it was given counts as told only when it is out."""
        (gate, asked), refuse = self.hanging(), self.server.refuse
        refuse.add("ops@example.com")
        self.run_for(0, 300, [NODE("n1")])
        self.run_for(300, 600, [NODE("n2")], {"node.down:n1"})
        gate.set()
        self.arrive()
        self.assertFalse(self.watcher.retry.last["mail"]["ok"])
        refuse.clear()
        self.run_for(600, 1200, good={"node.down:n1", "node.down:n2"})
        self.arrive()
        self.assertEqual(self.subjects, ["[D-aquila] 해결: n1 꺼짐", "[D-aquila] 해결: n2 꺼짐"])

    def test_a_restart_while_a_way_hangs(self):
        """What is on its way was never answered for, so it is told again. What was answered in the meantime is not, even when no round came after it."""
        gate, asked = self.hanging()
        self.run_for(0, 300, [NODE("n1")])
        gate.set()
        self.arrive()
        self.watcher = self.make()
        self.run_for(300, 600, [NODE("n1")])
        self.arrive()
        self.assertEqual(self.subjects, ["[D-aquila] 장애: n1 꺼짐"])
        gate.clear()
        self.run_for(600, 900, good={"node.down:n1"})
        self.watcher = self.make()
        self.run_for(900, 1200, good={"node.down:n1"})
        self.assertEqual(asked[1:], ["해결: n1 꺼짐"] * 2)

    def test_new_settings_do_not_wait_for_a_way_that_hangs(self):
        gate, asked = self.hanging()
        self.server.refuse = {"ops@example.com"}
        self.run_for(0, 300, [NODE("n1")])
        old = list(self.watcher.retry.on_the_way.values())
        self.watcher.retry.start_over(["mail"])
        gate.set()
        [thread.join(20) for thread in old]
        self.assertEqual((self.watcher.retry.last, self.watcher.retry.failing), ({}, {}))  # The answer of the old server says nothing about the new one.
        self.server.refuse = set()
        self.run_for(300, 400, [NODE("n1")])
        self.arrive()
        self.assertEqual(self.subjects, ["[D-aquila] 장애: n1 꺼짐"])

    def test_what_somebody_did_waits_its_turn_behind_a_way_that_hangs(self):
        """It is told from another thread, and nothing of it gets lost or comes twice."""
        web, (gate, asked) = self.messenger(), self.hanging()
        self.run_for(0, 300, [NODE("n1")])
        told = threading.Thread(target=self.watcher.tell_event, args=("approval.request", "승인 요청: x", "", {}, self.options, 1_000_300))
        told.start()
        self.run_for(300, 420, [NODE("n1")])
        self.assertEqual(asked, ["장애: n1 꺼짐"])
        gate.set()
        told.join(20)
        self.run_for(420, 600, [NODE("n1")])
        self.arrive()
        self.assertEqual((self.subjects, [asked["text"] for _, asked in web.heard]), (["[D-aquila] 장애: n1 꺼짐", "[D-aquila] 승인 요청: x"], ["🔴 장애: n1 꺼짐", "승인 요청: x"]))

    def test_a_server_without_a_thread_left_still_tells(self):
        said = []
        with mock.patch.object(alerts.threading.Thread, "start", side_effect=RuntimeError("can't start new thread")):
            self.assertTrue(self.watcher._send("mail", 1_000_000, lambda: said.append("a")))
        self.assertEqual((said, self.watcher.retry.on_the_way), (["a"], {}))

    def test_an_unsteady_node_does_not_flood_the_mailbox(self):
        for turn in range(12):
            self.run_for(turn * 600, turn * 600 + 300, [NODE("n1")])
            self.run_for(turn * 600 + 300, turn * 600 + 600, good={"node.down:n1"})
        self.assertEqual(len(self.subjects), 3)
        # Then somebody takes it out of Slurm. Nobody has to wait half an hour to see whether it stays on.
        self.run_for(7200, 7500, [NODE("n1")])
        self.run_for(7500, 7600, gone={"node.down:n1"})
        self.assertEqual(len(self.watcher.status()["problems"]), 1)
        self.run_for(7600, 7700, gone={"node.down:n1"})
        self.assertEqual((self.watcher.status()["problems"], len(self.subjects)), ([], 4))

    def test_what_is_over_is_remembered_for_a_week(self):
        self.run_for(0, 600, [NODE("n1")])
        going_on = {"kind": "node.down", "place": "n1", "server": "", "title": "n1 꺼짐", "detail": "Slurm 상태 DOWN", "since": 1_000_000, "ended": None}
        self.assertEqual(self.watcher.problems.history(), [going_on])
        self.run_for(600, 1200, good={"node.down:n1"})
        self.watcher = self.make()
        self.assertEqual((self.watcher.problems.items, self.watcher.problems.history()), ({}, [{**going_on, "ended": 1_000_600}]))
        self.run_for(1200, 1230)
        self.assertEqual(len(self.subjects), 2)
        self.watcher.step(1_000_600 + 7 * 86400)
        self.assertEqual(self.watcher.problems.history(), [])

    def test_a_problem_that_goes_on_before_its_end_was_told_is_one(self):
        self.run_for(0, 300, [NODE("n1")])
        self.server.refuse = {"ops@example.com"}
        self.run_for(300, 600, good={"node.down:n1"})
        self.assertEqual([row["ended"] for row in self.watcher.problems.history()], [1_000_300])
        self.run_for(600, 900, [NODE("n1")])
        self.assertEqual([(row["since"], row["ended"]) for row in self.watcher.problems.history()], [(1_000_000, None)])

    def test_what_is_well_again_since_a_moment_is_over_on_every_screen(self):
        """People hear of the end a little later, when it stays well. The log page must not call it open until then, while the overview says that all is well."""
        self.run_for(0, 300, [NODE("n1")])
        self.run_for(300, 390, good={"node.down:n1"})
        book = self.watcher.problems
        self.assertEqual((book.now(1_000_390), [row["ended"] for row in book.history()], [row["ended"] for row in book.history(at_once=True)]), ([], [None], [1_000_300]))
        self.run_for(390, 450, [NODE("n1")])
        self.assertEqual([row["ended"] for row in book.history(at_once=True)], [None])

    def test_a_short_break_is_not_remembered(self):
        self.run_for(0, 90, [NODE("n1")])
        self.assertEqual(self.watcher.problems.history(), [])
        self.run_for(90, 600, good={"node.down:n1"})
        self.assertEqual(self.watcher.problems.history(), [])

    def test_only_so_many_are_remembered(self):
        """But everything that ended just now, until the ledger has seen it. When the power comes back, more than that can end at once."""
        nodes, book = [f"n{number}" for number in range(alerts.MOST_REMEMBERED + 10)], ledger.Ledger(self.folder / "ledger.sqlite3", None)
        self.addCleanup(book.close)
        shown = lambda: [row["place"] for row in self.watcher.problems.history()]  # noqa: E731
        self.run_for(0, 150, map(NODE, nodes))
        book.keep_troubles(self.watcher.problems.history(), 1_000_120)
        self.run_for(150, 330, good={f"node.down:{name}" for name in nodes})
        book.keep_troubles(self.watcher.problems.history(), 1_000_330)
        self.assertEqual(([row["ended"] for row in book.troubles(0, 2_000_000)], shown()), ([1_000_150] * len(nodes), nodes))
        self.run_for(330, alerts.UNSTEADY_WITHIN + 180)
        self.assertEqual(shown(), nodes[10:])

    def test_a_large_cluster_does_not_hold_up_the_pages(self):
        """They wait while it looks for news. With a thousand nodes down it must not compare each of them with all others."""
        nodes = [f"n{number}" for number in range(300)]
        self.run_for(0, 300, map(NODE, nodes))
        with mock.patch.object(alerts, "_base", wraps=alerts._base) as asked:
            self.assertEqual(self.watcher.problems.news("mail", list(alerts.PROBLEMS), 1_000_300), ([], []))
            self.assertLess(asked.call_count, 10 * len(nodes))

    def test_a_file_from_before_they_were_remembered(self):
        self.run_for(0, 300, [NODE("n1")])
        path = self.folder / "alerts.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        del data["past"]
        path.write_text(json.dumps(data), encoding="utf-8")
        self.watcher = self.make()
        self.run_for(300, 600, good={"node.down:n1"})
        self.assertEqual((len(self.subjects), [row["ended"] for row in self.watcher.problems.history()]), (2, [1_000_300]))

    def test_a_failed_mail_is_sent_later(self):
        self.server.refuse = {"ops@example.com"}
        self.run_for(0, 300, [NODE("n1")])
        self.assertFalse(self.watcher.status()["last"]["mail"]["ok"])
        self.server.refuse = set()
        self.run_for(300, 900, [NODE("n1")])
        self.assertEqual(self.subjects, ["[D-aquila] 장애: n1 꺼짐"])
        self.assertTrue(self.watcher.status()["last"]["mail"]["ok"])

    def test_a_partly_sent_mail_is_not_repeated(self):
        self.options["email_recipients"] = ["ops@example.com", "gone@example.com"]
        self.server.refuse = {"gone@example.com"}
        self.run_for(0, 3000, [NODE("n1")])
        self.assertEqual(len(self.subjects), 1)
        self.assertIn("gone@example.com", self.watcher.status()["last"]["mail"]["detail"])

    def test_kinds_that_are_off_are_not_told(self):
        self.options["enabled_events"] = ["disk.full"]
        self.run_for(0, 600, [NODE("n1")])
        self.assertEqual(self.subjects, [])
        self.options["enabled_events"] = ["node.down"]
        self.run_for(600, 900, [NODE("n1")])
        self.assertEqual(len(self.subjects), 1)

    def messenger(self, **more):
        web = WebServer()
        self.addCleanup(web.stop)
        self.options.update({"slack_webhook_url": f"{web.url}/slack", **more})
        return web

    def test_a_messenger_can_get_only_what_is_urgent(self):
        web = self.messenger(urgent_only=["slack"])
        hot, weak = Problem("gpu.hot", "n2", "n2 GPU 91°C", ""), Problem("disk.failed", "n3/inside:1 weak", "n3 1번 디스크 이상 징후", "")
        self.run_for(0, 1200, [NODE("n1"), hot, weak])
        self.run_for(1200, 2400, good={NODE("n1").key, hot.key, weak.key})
        self.assertEqual(self.subjects, ["[D-aquila] 장애: n1 꺼짐 외 2건", "[D-aquila] 해결: n1 꺼짐 외 2건"])
        self.assertEqual([asked["text"] for _, asked in web.heard], ["🔴 장애: n1 꺼짐", "🟢 해결: n1 꺼짐"])

    def test_what_is_urgent(self):
        self.assertEqual([alerts.is_urgent(key) for key in ("node.down:n1", "disk.failed:n1/inside:3", "disk.failed:n1/inside:3 weak", "disk.full:/home", alerts.DISKS_SILENT.key)], [True, True, False, False, True])
        self.assertLessEqual(alerts.URGENT, set(alerts.PROBLEMS))

    def test_a_long_list_is_cut_where_it_is_read_on_a_phone(self):
        web = self.messenger(urgent_only=[])
        self.run_for(0, 600, [NODE(f"n{number}") for number in range(alerts.MOST_ON_A_PHONE + 5)])
        parts = [block["text"]["text"] for block in web.heard[0][1]["attachments"][0]["blocks"]]
        self.assertEqual((len(parts), parts[-1]), (alerts.MOST_ON_A_PHONE + 2, "그 밖에 5건이 더 있습니다."))
        self.assertIn("n14 꺼짐", self.server.mails[0][1].get_content())

    def test_a_server_that_was_off_says_so_when_it_is_back(self):
        self.run_for(0, 300)
        self.watcher, self.started = self.make(), 1_000_330
        self.run_for(360, 600)
        self.assertEqual(self.subjects, ["[D-aquila] D-aquila 서버가 꺼졌다 켜졌습니다"])
        self.assertIn("(1분)", self.server.mails[0][1].get_content())
        self.assertEqual([(row["kind"], row["since"], row["ended"]) for row in self.watcher.problems.history()], [("aquila.off", 1_000_270, 1_000_360)])

    def test_an_update_is_not_told_but_a_long_stop_is(self):
        self.run_for(0, 300)
        self.watcher = self.make()
        self.run_for(300 + alerts.AWAY - 60, 1200)
        self.assertEqual(self.subjects, [])
        self.watcher = self.make()
        self.run_for(1200 + 3600, 1200 + 3900)
        self.assertEqual(self.subjects, ["[D-aquila] D-aquila가 멈췄다가 다시 시작했습니다"])

    def test_an_older_version_leaves_no_sign_but_it_was_there(self):
        self.run_for(0, 300)
        (self.folder / "metrics.sqlite3").touch()
        os.utime(self.folder / "metrics.sqlite3", (1_000_000 + 86400, 1_000_000 + 86400))
        self.watcher = self.make()
        self.run_for(86400 + 120, 86400 + 600)
        self.assertEqual(self.subjects, [])

    def test_the_first_start_is_no_return(self):
        self.started = 1_000_000 - 60
        self.run_for(0, 600)
        self.assertEqual(self.subjects, [])

    def test_a_server_whose_battery_is_empty(self):
        """After a power failure its clock begins long ago, until it has asked for the time. Nothing began back then."""
        since = lambda: {row["place"]: row["since"] for row in self.watcher.problems.history() if row["ended"] is None}  # noqa: E731
        self.run_for(0, 600, [NODE("n1")])
        self.watcher, self.started = self.make(), 99_000
        self.run_for(-900_000, -899_400, [NODE("n1"), NODE("n2"), Problem("link.down", "sw1:3", "sw1 3번 포트 끊김", since=99_990.0)])
        self.assertEqual(since(), {"n1": 1_000_000, "n2": 1_000_570, "sw1:3": 1_000_560})
        self.started = 1_000_900
        self.run_for(1200, 1500, [NODE("n1"), NODE("n2"), Problem("link.down", "sw1:3", "sw1 3번 포트 끊김", since=1_000_900.0)])
        self.assertEqual(since(), {"n1": 1_000_000, "n2": 1_000_570, "sw1:3": 1_000_560})
        self.assertEqual([(row["since"], row["ended"]) for row in self.watcher.problems.history() if row["kind"] == "aquila.off"], [(1_000_570, 1_001_200)])

    def test_what_has_just_begun_when_the_clock_is_put_right(self):
        """The time server answers a minute after the start. A server that is still starting has been away for that minute, and not since the power failure two months ago."""
        web, there, switch = self.messenger(), Problem("cluster.problem", "c2:node.down:n7", "seoul · n7 꺼짐"), Problem("gear.down", "sw1", "sw1 스위치 응답 없음", since=100_050.0)
        self.run_for(0, 600, [NODE("n0"), NODE("n1")])
        right, self.watcher, self.started, self.server.refuse = 6_000_000, self.make(), 99_000, {"ops@example.com"}
        heard = []
        for now, bad, good in (
            (100_000, [there], [NODE("n1").key]), (100_030, [there, NODE("n2")], [NODE("n1").key]),
            (right, [there, NODE("n2"), switch], [NODE("n1").key]),  # It was found silent after the last look, by the old clock.
            *((right + later, [switch], [there.key, NODE("n1").key, NODE("n2").key]) for later in range(30, 330, 30)),
        ):
            web.heard[:] = []
            self.started = now - 1000 if now < right else right - 90
            self.found = Findings(bad, set(good))
            self.watcher.step(now, passed=60 if now == right else 30)
            heard += [(now - right if now >= right else now, asked["text"]) for _, asked in web.heard]
        self.assertEqual(heard, [
            (100_000, "🔴 장애: seoul · n7 꺼짐"), (0, "D-aquila 서버가 꺼졌다 켜졌습니다"), (90, "🟢 해결: n1 꺼짐"), (150, "🟢 해결: seoul · n7 꺼짐"), (300, "🔴 장애: sw1 스위치 응답 없음"),
        ])
        self.assertEqual({key: item["since"] for key, item in self.watcher.problems.items.items() if not item["ended"]}, {"node.down:n0": 1_000_000, "gear.down:sw1": right - 40})
        self.assertEqual(self.watcher.right(right - 40), right - 40)

    def start_with_a_clock_behind(self, behind, off, right_after, begins_after, until=1800, again=None):
        """The server was off for so long, and its clock is behind for so long after the start. n1 breaks then, and what a look has to say about n2 has a time of the clock. again: when D-aquila itself starts once more. Returns when the server was switched on, in the right time."""
        boot = 1_001_000 + off
        self.run_for(0, 1020)
        self.watcher = self.make()
        for later in range(60, until, 30):
            clock = boot + later - (behind if later < right_after else 0)
            if later == again:
                self.watcher = self.make()
            self.started = clock - later
            self.found = Findings([NODE("n1"), Problem("link.down", "n2", "n2 1번 포트 끊김", since=boot + begins_after - behind)] if begins_after <= later < right_after else [NODE("n1")] if begins_after <= later else [], {"node.down:n1", "link.down:n2"})
            self.found.good -= {problem.key for problem in self.found.bad}
            self.watcher.step(clock, passed=30)
            self.ledger and self.ledger.keep_troubles(self.watcher.problems.history(), clock)
        return boot

    ledger = None

    def test_what_begins_while_the_clock_is_behind_gets_its_right_time(self):
        """Also when people have heard of it by then, and when the clock came past the last look by itself before it was put right."""
        for behind, off in ((600, 0), (600, 1200), (1200, 1200), (1560, 1200), (2400, 120), (2400, 7200), (86400, 1200), (900_000, 7200)):
            with self.subTest(behind=behind, off=off), tempfile.TemporaryDirectory() as folder:
                self.folder = Path(folder)
                self.watcher = self.make()
                boot = self.start_with_a_clock_behind(behind, off, 900, 120)
                since = {(row["place"], row["since"] - boot, row["ended"] and row["ended"] - boot) for row in self.watcher.problems.history() if row["kind"] != "aquila.off"}
                self.assertEqual(since, {("n1", 120, None), ("n2", 120, 900)})

    def test_the_long_memory_has_it_only_once(self):
        """The report would count the same trouble twice, once with a time at which nothing was wrong."""
        self.ledger = ledger.Ledger(self.folder / "ledger.sqlite3", ZoneInfo("Asia/Seoul"))
        self.addCleanup(self.ledger.close)
        boot = self.start_with_a_clock_behind(2400, 7200, 900, 120)
        self.assertEqual([(row["place"], row["since"] - boot) for row in self.ledger.troubles(0, 2_000_000) if row["kind"] == "node.down"], [("n1", 120)])

    def test_a_message_on_its_way_while_the_clock_is_put_right(self):
        """Its outcome belongs to the time at which it came. By the old clock the way would have failed since before the power failure."""
        for refuse in ({"ops@example.com"}, set()):
            with self.subTest(refuse=refuse), tempfile.TemporaryDirectory() as folder:
                self.folder, self.server.refuse, right = Path(folder), refuse, 2_000_000
                self.watcher = self.make()
                self.run_for(0, 300)
                self.watcher, (gate, asked) = self.make(), self.hanging()
                self.found = Findings([NODE("n1")])
                for now in (*range(100_000, 100_300, 30), *range(right, right + 90, 30)):
                    self.started = now - 100
                    self.watcher.step(now, passed=30)
                self.assertEqual(asked, ["장애: n1 꺼짐"])
                gate.set()
                self.arrive()
                retry, (item,) = self.watcher.retry, self.watcher.problems.items.values()
                self.assertGreater(retry.last["mail"]["time"], right - 300)
                self.assertEqual([since > right - 300 for since in retry.failing.values()], [True] if refuse else [])
                self.assertEqual([when >= item["opened"] for when in item.get("heard", {}).values()], [] if refuse else [True])
                self.assertEqual([step["what"] for step in sorted(item["story"], key=lambda step: step["time"])], ["noticed"] if refuse else ["noticed", "told"])

    def test_what_somebody_did_while_no_thread_can_start(self):
        """The round sends by itself then, and its message has a thread that never ran. Nobody can wait for that one."""
        (gate, asked), start = self.hanging(), threading.Thread.start

        def none_left(thread):
            if thread.name == "message":
                raise RuntimeError("can't start new thread")
            start(thread)

        with mock.patch.object(threading.Thread, "start", none_left):
            rounds = threading.Thread(target=self.run_for, args=(0, 300, [NODE("n1")]))
            rounds.start()
            while not asked:
                time.sleep(0.01)
            told = threading.Thread(target=self.watcher.tell_event, args=("approval.request", "승인 요청: x", "", {}, self.options, 1_000_300))
            told.start()
            told.join(0.3)
            gate.set()
            told.join(20), rounds.join(20)
        self.assertEqual((self.subjects, self.watcher.late.items), (["[D-aquila] 장애: n1 꺼짐", "[D-aquila] 승인 요청: x"], []))

    def test_what_waits_does_not_grow_old_when_the_clock_is_put_right(self):
        """The server was off for a week. What was asked for right after it is no news of last week, and people hear of it when the mail server is back."""
        self.run_for(0, 300)
        self.watcher, self.server.refuse, right = self.make(), {"ops@example.com"}, 1_000_000 + 7 * 86400
        for now in (100_000, 100_030, right, right + 30):
            self.started = now - 100
            self.watcher.step(now, passed=30)
            if now == 100_030:
                self.watcher.jobs.add("7", "train", "alice", "a@example.com")
                self.watcher.jobs.items["7"].update(ended=self.watcher.looked, failed={"7": {"id": "7", "status": "failed"}})
                self.watcher.tell_event("approval.request", "승인 요청: x", "", {}, self.options, self.watcher.looked)
        [item] = self.watcher.late.items
        self.assertEqual((item["time"], self.watcher.jobs.items["7"]["ended"]), (right - 30, right - 30))
        self.server.refuse = set()
        self.watcher.step(right + 300, passed=270)
        self.assertIn("[D-aquila] 승인 요청: x", self.subjects)

    def test_a_clock_that_is_a_little_behind_is_no_absence(self):
        """While nobody knows the right time D-aquila watches all the same. What it tells later must not count that."""
        for off, right_after, again in ((60, math.inf, None), (120, math.inf, None), (120, 2400, None), (120, 900, None), (7200, 2400, None), (120, math.inf, 1800)):
            with self.subTest(off=off, right_after=right_after, again=again), tempfile.TemporaryDirectory() as folder:
                self.folder = Path(folder)
                self.watcher = self.make()
                boot = self.start_with_a_clock_behind(300 if off < 300 else 86400, off, right_after, math.inf, until=5400, again=again)
                away = [(row["since"], row["ended"] - boot) for row in self.watcher.problems.history() if row["kind"] == "aquila.off"]
                self.assertEqual(away, [(1_000_990, 60)] if right_after < math.inf else [])

    def test_a_clock_that_was_ahead_before_the_start_is_put_right_in_the_end(self):
        self.run_for(86400, 87000, [NODE("n1")])
        self.watcher, self.started = self.make(), 1_000_600
        self.run_for(630, 630 + alerts.CLOCK_IS_RIGHT_AFTER + 60, [NODE("n1")])
        self.assertAlmostEqual(self.watcher.problems.items["node.down:n1"]["since"], 1_000_000, delta=120)
        self.assertEqual(self.watcher.looked, 1_000_660 + alerts.CLOCK_IS_RIGHT_AFTER)

    def test_the_way_out_may_come_back_later(self):
        self.run_for(0, 300)
        self.watcher, self.started = self.make(), 1_005_000
        self.server.refuse = {"ops@example.com"}
        self.run_for(6000, 6300)
        self.server.refuse = set()
        self.run_for(6300, 9000)
        self.assertEqual(self.subjects, ["[D-aquila] D-aquila 서버가 꺼졌다 켜졌습니다"])
        self.options["enabled_events"] = ["node.down"]
        self.watcher, self.started = self.make(), 1_010_000
        self.run_for(20000, 20300)
        self.assertEqual(len(self.subjects), 1)

    def test_the_sign_of_life(self):
        web = self.messenger(slack_webhook_url="", alive_url="")
        self.run_for(0, 300)
        self.assertIsNone(self.watcher.status()["alive"])
        self.options["alive_url"] = f"{web.url}/ping"
        self.run_for(300, 900)
        self.assertEqual([path for path, _ in web.heard], ["/ping"] * 10)
        self.assertEqual(self.watcher.status()["alive"], {"time": 1_000_840, "ok": True, "detail": ""})
        web.answers["gone"] = (404, {})
        self.options["alive_url"] = f"{web.url}/gone"
        with self.assertLogs(alerts.log) as told:
            self.run_for(900, 1200)
        self.assertEqual(len(told.output), 1)
        self.assertIn("이 주소가 없습니다", self.watcher.status()["alive"]["detail"])
        self.assertEqual(self.subjects, [])

    def test_what_is_known_survives_a_power_failure(self):
        """An empty file forgets what is open, and what there was: a server that does not come back after the power cut would be missed by nobody."""
        order = []
        with mock.patch.object(alerts.os, "fsync", side_effect=lambda _: order.append("on the disk")), mock.patch.object(alerts.os, "replace", side_effect=lambda *_: order.append("exchanged")):
            self.assertTrue(alerts._save(self.folder / "alerts.json", {"seen": ["slurm"]}))
        self.assertEqual(order, ["on the disk", "exchanged"])

    def test_a_check_that_hangs_is_a_problem_of_its_own(self):
        gate = threading.Event()
        look = alerts.Look(lambda: gate.wait() and Findings(good={"disk.full:?"}), alerts.DISKS_SILENT)
        self.assertEqual([item.title for item in look.take(0.01).bad], ["저장소 응답 없음"])
        self.assertEqual([item.title for item in look.take(0.01).bad], ["저장소 응답 없음"])
        gate.set()
        self.assertEqual(look.take(5).good, {"disk.full:?"})

    def test_a_broken_check_tells_nothing(self):
        with self.assertLogs(alerts.log):
            self.assertEqual(alerts.Look(lambda: 1 / 0).take(5), Findings())

    def test_a_server_without_a_process_left_does_not_end_the_watching(self):
        """The one moment in which no thread could start was the end of every alarm, until somebody restarted D-aquila."""
        look = alerts.Look(lambda: Findings(good={"node.down:n1"}))
        with mock.patch.object(threading.Thread, "start", side_effect=RuntimeError("can't start new thread")), self.assertLogs(alerts.log):
            self.assertEqual(look.take(5), Findings())
        self.assertEqual(look.take(5).good, {"node.down:n1"})


def row(job, status, base=None, **more):
    return {"id": job, "base_id": base or job, "status": status, "elapsed": "00:10:00", "nodelist": "n1", **more}


class JobTests(WithMailServer):
    def setUp(self):
        super().setUp()
        self.rows, self.past = [], None
        self.options = self.server.settings()
        self.watcher = alerts.Watcher(self.folder, [], lambda: self.options, lambda: alerts.Writer("Demo"))
        self.watcher.job_queue = lambda: self.rows
        self.watcher.job_history = lambda _job: self.past
        self.watcher.job_exit = lambda _job: "1:0"
        self.now = 1_000_000

    def look(self, rows, times=6):
        self.rows = rows
        for _ in range(times):
            self.now += 30
            self.watcher.step(self.now)

    def add(self, job="7", address="a@example.com"):
        self.watcher.jobs.add(job, "train", "alice", address)

    def test_a_failed_job(self):
        self.add()
        self.look([row("7", "running")])
        self.assertEqual(self.subjects, [])
        self.look([row("7", "failed"), row("8", "failed")])
        self.assertEqual(self.subjects, ["[D-aquila] 작업 실패: train (7)"])
        self.assertEqual(self.server.mails[0][0], ["a@example.com"])
        self.assertIn("종료 코드 1", self.server.mails[0][1].get_content())
        self.assertEqual(self.watcher.jobs.items, {})

    def test_a_restart_between_two_mails_does_not_send_the_first_one_again(self):
        self.add(), self.add("8", "b@example.com")
        send = messages.send_mail

        def cut(settings, to, *rest, **more):
            if to == ["b@example.com"]:
                raise KeyboardInterrupt
            send(settings, to, *rest, **more)

        with mock.patch.object(messages, "send_mail", cut), self.assertRaises(KeyboardInterrupt):
            self.look([row("7", "failed"), row("8", "failed")])
        again = alerts.Watcher(self.folder, [], dict, lambda: alerts.Writer("Demo"))
        self.assertEqual((len(self.subjects), list(again.jobs.news())), (1, ["b@example.com"]))

    def test_a_mail_server_that_hangs_does_not_hold_up_the_watching(self):
        gate, asked = threading.Event(), []
        self.addCleanup(gate.set)
        self.add(), self.add("8", "b@example.com")

        def hang(settings, to, *rest, **more):
            asked.append(to)
            gate.wait(20)

        with mock.patch.object(messages, "send_mail", hang), mock.patch.object(alerts, "SLOW_WAY", 0.05):
            began = time.monotonic()
            self.look([row("7", "failed"), row("8", "failed")])
            self.assertLess(time.monotonic() - began, 15)
            self.assertEqual(asked, [["a@example.com"]])
            gate.set()
            for thread in list(self.watcher.retry.on_the_way.values()):
                thread.join(20)
            self.look([])
        self.assertEqual((asked, self.watcher.jobs.items, self.watcher.retry.last), ([["a@example.com"], ["b@example.com"]], {}, {}))

    def test_success_and_cancel_are_not_told(self):
        for status in ("completed", "cancelled"):
            self.add()
            self.look([row("7", status)])
        self.assertEqual((self.subjects, self.watcher.jobs.items), ([], {}))

    def test_a_job_that_slurm_starts_again(self):
        self.add()
        self.look([row("7", "node_fail")], 1)
        self.look([row("7", "pending")])
        self.look([row("7", "completed")])
        self.assertEqual(self.subjects, [])

    def test_a_job_array_gives_at_most_two_mails(self):
        self.add()
        for count in range(1, 6):
            self.look([row(f"7_{task}", "timeout", "7") for task in range(count)] + [row("7_[8-9]", "pending", "7")])
        self.assertEqual(len(self.subjects), 1)
        self.look([row(f"7_{task}", "timeout", "7") for task in range(5)])
        self.assertEqual(len(self.subjects), 2)
        self.assertIn("7_4 제한 시간 초과", self.server.mails[1][1].get_content())
        self.assertNotIn("7_0 ", self.server.mails[1][1].get_content())

    def test_jobs_that_fail_together_share_a_mail(self):
        for job in ("7", "9", "10"):
            self.add(job)
        self.look([row(job, "out_of_memory") for job in ("7", "9", "10")])
        self.assertEqual(self.subjects, ["[D-aquila] 작업 3개 실패: train 외 2개"])

    def test_nobody_says_failed_when_nobody_knows(self):
        for job in ("7", "9"):
            self.add(job)
        self.look([])
        self.assertEqual(self.subjects, ["[D-aquila] 작업 2개 확인 필요: train 외 1개"])

    def test_slurm_forgot_the_job(self):
        self.add()
        self.past = [row("7", "timeout", exit_code="0:15")]
        self.look([])
        self.assertEqual(self.subjects, ["[D-aquila] 제한 시간 초과: train (7)"])
        self.add()
        self.past = None
        self.look([])
        self.assertEqual(self.subjects[1:], ["[D-aquila] 작업 결과 확인 필요: train (7)"])

    def test_a_failed_job_that_slurm_forgets_at_once(self):
        self.add()
        self.look([row("7", "failed")], 1)
        self.look([], 1)
        self.assertEqual(self.subjects, ["[D-aquila] 작업 실패: train (7)"])

    def test_slurm_is_away(self):
        self.add()
        self.watcher.job_queue = mock.Mock(side_effect=HTTPException(status_code=502, detail="gone"))
        self.look([], 20)
        self.assertEqual(self.subjects, [])
        self.assertIn("7", self.watcher.jobs.items)

    def test_watched_jobs_survive_a_restart(self):
        self.add()
        self.assertIn("7", alerts.JobBook(self.folder / "job-alerts.json").items)


class SettingsCase(WithMailServer):
    def setUp(self):
        super().setUp()
        patches = [
            mock.patch.object(d_aquila, "RUNTIME_CONFIG", {**d_aquila.RUNTIME_CONFIG, "alert_channels": self.server.settings(smtp_username="me", smtp_password="kept")}),
            mock.patch.object(d_aquila, "session_user", return_value="root"),
            mock.patch.object(d_aquila, "require_permission"),
            mock.patch.object(d_aquila, "has_permission", return_value=True),
            mock.patch.object(d_aquila, "save_runtime_config"),
            mock.patch.object(d_aquila, "audit"),
        ]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)

    def form(self, **more):
        fields = {key: value for key, value in self.server.settings(**more).items()}
        return d_aquila.AlertChannelsRequest(**fields)


class SettingsTests(SettingsCase):
    def test_the_password_is_kept_but_never_shown(self):
        shown = d_aquila.set_alert_channels(self.form(smtp_username="me"), "t")
        self.assertNotIn("kept", json.dumps(shown))
        self.assertTrue(shown["alert_channels"]["smtp_password_set"])
        self.assertEqual(d_aquila.RUNTIME_CONFIG["alert_channels"]["smtp_password"], "kept")
        d_aquila.set_alert_channels(self.form(smtp_username=""), "t")
        self.assertEqual(d_aquila.RUNTIME_CONFIG["alert_channels"]["smtp_password"], "")

    def test_the_password_does_not_go_to_another_server(self):
        d_aquila.set_alert_channels(self.form(smtp_username="me", smtp_host="mail.example.com"), "t")
        self.assertEqual(d_aquila.RUNTIME_CONFIG["alert_channels"]["smtp_password"], "")

    def test_what_went_wrong_with_the_old_settings_is_forgotten(self):
        d_aquila.set_alert_channels(self.form(smtp_tls=True), "t")
        with mock.patch.object(d_aquila.WATCHER, "retry", alerts.Retry()):
            def went():
                return {name: last["ok"] for name, last in d_aquila.WATCHER.status()["last"].items()}

            # A test of something that is not saved says nothing about what is in use.
            d_aquila.test_alert_channels(self.form(), "t")
            self.assertEqual(went(), {})
            d_aquila.test_alert_channels(self.form(smtp_tls=True), "t")
            self.assertEqual(went(), {"mail": False})
            # Another choice of kinds does not repair a mail server.
            d_aquila.set_alert_channels(self.form(smtp_tls=True, enabled_events=["node.down"]), "t")
            self.assertEqual(went(), {"mail": False})
            d_aquila.set_alert_channels(self.form(), "t")
            self.assertEqual(went(), {})
            d_aquila.test_alert_channels(self.form(), "t")
            self.assertEqual(went(), {"mail": True})

    def test_a_test_that_only_some_got_repairs_the_way(self):
        """One address is refused for good. The others get the test, so the alarm about the mails ends with it, as its own words promise."""
        self.server.refuse = {"gone@example.com"}
        d_aquila.set_alert_channels(self.form(email_recipients=["gone@example.com", "ops@example.com"]), "t")
        with mock.patch.object(d_aquila.WATCHER, "retry", alerts.Retry()) as retry:
            now = time.time()
            for before in (4000, 100):
                retry.note("mail", now - before, "away")
            self.assertEqual([problem.key for problem in d_aquila.WATCHER.look_at_ways(now).bad], ["aquila.trouble:channel:mail"])
            answer = d_aquila.test_alert_channels(self.form(email_recipients=["gone@example.com", "ops@example.com"]), "t")
            found = d_aquila.WATCHER.look_at_ways(time.time())
            self.assertEqual((found.bad, "aquila.trouble:channel:mail" in found.good, retry.ready("mail", time.time())), ([], True, True))
        self.assertEqual([(row["ok"], row["partly"]) for row in answer["results"]], [(False, True)])
        self.assertIn("gone@example.com", answer["results"][0]["detail"])

    def test_the_token_of_a_bot_is_kept_but_never_shown(self):
        chats = [{"id": "-100", "name": "Ops"}, {"id": "-100", "name": "Ops"}, {"id": "7", "name": "Kim"}]
        shown = d_aquila.set_alert_channels(self.form(telegram_token=f" {TOKEN} ", telegram_chats=chats), "t")
        self.assertNotIn(TOKEN[:9], json.dumps(shown))
        self.assertTrue(shown["alert_channels"]["telegram_token_set"])
        self.assertEqual(shown["alert_channels"]["telegram_chats"], [chats[0], chats[2]])
        self.assertIn("telegram", shown["in_use"])
        d_aquila.set_alert_channels(self.form(), "t")
        self.assertEqual(d_aquila.RUNTIME_CONFIG["alert_channels"]["telegram_token"], TOKEN)
        with mock.patch.object(messages, "telegram_chats", return_value={"bot": {}, "chats": []}) as asked:
            d_aquila.find_telegram_chats(d_aquila.TelegramRequest(), "t")
            d_aquila.find_telegram_chats(d_aquila.TelegramRequest(token="1:new"), "t")
        self.assertEqual([call.args for call in asked.call_args_list], [(TOKEN,), ("1:new",)])
        d_aquila.set_alert_channels(self.form(telegram_token=None), "t")
        self.assertEqual(d_aquila.RUNTIME_CONFIG["alert_channels"]["telegram_token"], "")
        with self.assertRaises(HTTPException):
            d_aquila.find_telegram_chats(d_aquila.TelegramRequest(), "t")
        with self.assertRaises(ValueError):
            self.form(telegram_chats=[{"id": "1/../x", "name": ""}])

    def test_from_where_on_something_is_a_problem(self):
        kept = lambda: (d_aquila.RUNTIME_CONFIG["alert_channels"]["limits"], d_aquila.RUNTIME_CONFIG["alert_channels"]["remind"])  # noqa: E731
        chosen = {"gpu": 70, "storage": 95, "room": 28}
        shown = d_aquila.set_alert_channels(self.form(limits=chosen, remind=False), "t")
        self.assertEqual((kept(), shown["limits"]["gpu"]), ((chosen, False), {"value": 70, "usual": 85, "least": 60, "most": 100}))
        self.assertEqual(d_aquila.alert_limits(), alerts.Limits(70, 95, 28))
        # A page from before an update does not know them, and changes nothing.
        d_aquila.set_alert_channels(self.form(), "t")
        self.assertEqual(kept(), (chosen, False))
        for wrong, words in (({"gpu": 59}, "GPU 온도: 60°C부터 100°C까지 적을 수 있습니다."), ({"storage": 100}, "저장 공간: 50%부터 99%까지 적을 수 있습니다."), ({"room": 10**9}, "서버실 온도: 20°C부터 45°C까지 적을 수 있습니다.")):
            with self.assertRaises(HTTPException) as caught:
                d_aquila.set_alert_channels(self.form(limits={**chosen, **wrong}), "t")
            self.assertEqual(caught.exception.detail, words)
        self.assertEqual(kept(), (chosen, False))

    def test_who_may_not_change_the_alarms_sees_no_address(self):
        d_aquila.set_alert_channels(self.form(slack_webhook_url="https://h/secret", alive_url="https://h/secret", telegram_token=TOKEN, telegram_chats=[{"id": "9", "name": "secret"}]), "t")
        with mock.patch.object(d_aquila, "has_permission", return_value=False):
            self.assertNotIn("secret", json.dumps(d_aquila.alert_settings("viewer")))

    def test_a_wrong_address_is_named(self):
        for field, name in (("teams_webhook_url", "Teams"), ("webhook_url", "다른 프로그램"), ("alive_url", "살아 있다는 신호")):
            with self.assertRaises(HTTPException) as caught:
                d_aquila.set_alert_channels(self.form(**{field: "htps://example.com"}), "t")
            self.assertEqual(caught.exception.detail, f"{name}: {messages.NO_ADDRESS}")
        d_aquila.set_alert_channels(self.form(page_url=" aquila.example.com:8000 "), "t")
        self.assertEqual(d_aquila.RUNTIME_CONFIG["alert_channels"]["page_url"], "http://aquila.example.com:8000")

    def test_a_messenger_that_was_there_before_still_gets_everything(self):
        old = {"enabled_events": ["node.down"], "slack_webhook_url": "https://h/1", "known_problems": ["node.down"]}
        self.assertEqual(d_aquila.complete_alert_channels(old)["urgent_only"], ["teams", "telegram"])
        self.assertEqual(d_aquila.complete_alert_channels({**old, "urgent_only": ["slack"]})["urgent_only"], ["slack"])
        self.assertEqual(d_aquila.default_alert_channels()["urgent_only"], ["teams", "telegram", "slack"])

    def test_jobs_are_not_urgent(self):
        with mock.patch.object(messages, "send") as sent:
            d_aquila.send_event("job.submit", {"job_id": "7"}, self.server.settings(enabled_events=["job.submit"], slack_webhook_url="https://h/1", teams_webhook_url="https://h/2", urgent_only=["teams"]))
        self.assertEqual([call.args[0] for call in sent.call_args_list], ["mail", "slack"])

    def test_the_sign_of_life_can_be_tested_alone(self):
        web = WebServer()
        self.addCleanup(web.stop)
        answer = d_aquila.test_alert_channels(self.form(email_recipients=[], alive_url=f"{web.url}/ping"), "t")
        self.assertEqual([(row["channel"], row["ok"]) for row in answer["results"]], [("alive", True)])
        web.answers["ping"] = (404, {})
        self.assertFalse(d_aquila.test_alert_channels(self.form(alive_url=f"{web.url}/ping"), "t")["sent"])

    def test_a_test_tells_the_truth(self):
        self.assertEqual(d_aquila.test_alert_channels(self.form(), "t")["results"][0]["ok"], True)
        self.assertEqual(self.subjects, ["[D-aquila] 시험 알림"])
        answer = d_aquila.test_alert_channels(self.form(smtp_tls=True), "t")
        self.assertFalse(answer["sent"])
        self.assertIn("TLS", answer["results"][0]["detail"])
        with self.assertRaises(HTTPException):
            d_aquila.test_alert_channels(self.form(email_recipients=[]), "t")

    def test_old_settings_learn_the_new_kinds(self):
        old = {"enabled_events": ["job.submit", "node.down", "target.down"], "smtp_host": "h"}
        self.assertEqual(set(d_aquila.complete_alert_channels(old)["enabled_events"]), {"job.submit", *alerts.PROBLEMS})
        chosen = d_aquila.complete_alert_channels({**old, "known_problems": list(alerts.PROBLEMS)})
        self.assertEqual(chosen["enabled_events"], old["enabled_events"])
        self.assertEqual(d_aquila.complete_alert_channels({**old, "enabled_events": ["job.submit"]})["enabled_events"], ["job.submit"])
        unused = d_aquila.complete_alert_channels({**old, "smtp_host": ""})
        self.assertEqual(set(unused["enabled_events"]), {"approval.request", *alerts.PROBLEMS})

    def test_kinds_that_the_screen_does_not_show_ask_for_nothing(self):
        """Somebody switched everything off, but what is hidden here stayed on the list."""
        known = [kind for kind in alerts.PROBLEMS if kind != "warranty.ends"]

        def on(*events):
            return "warranty.ends" in d_aquila.complete_alert_channels({"enabled_events": events, "smtp_host": "h", "known_problems": known})["enabled_events"]

        self.assertEqual((on("node.down"), on("cluster.silent", "approval.request"), on()), (True, False, False))
        with mock.patch.object(d_aquila, "IS_WINDOWS", True):
            self.assertEqual((on("node.down", "aquila.off"), on("node.down", "disk.full")), (False, True))

    def test_that_it_was_off_is_no_news_on_windows(self):
        """There somebody starts it by hand, and the screen has no switch for this."""
        with mock.patch.object(d_aquila, "RUNTIME_CONFIG", {"alert_channels": {"smtp_host": "h", "enabled_events": ["aquila.off", "disk.full", "node.down"]}}):
            self.assertEqual(d_aquila.WATCHER.settings()["enabled_events"], ["aquila.off", "disk.full", "node.down"])
            with mock.patch.object(d_aquila, "IS_WINDOWS", True):
                self.assertEqual(d_aquila.WATCHER.settings(), {"smtp_host": "h", "enabled_events": ["disk.full"]})

    def test_events_are_put_into_words(self):
        d_aquila.send_event("approval.request", {"template_name": "GPU", "requester": "alice", "status": "pending", "parameters": {"script": "secret"}}, self.server.settings())
        text = self.server.mails[0][1].get_content()
        self.assertEqual(self.subjects, ["[D-aquila] 승인 요청: GPU"])
        self.assertIn("요청한 사람: alice", text)
        self.assertNotIn("secret", text)

    def test_a_failure_mail_needs_an_address_and_a_server(self):
        d_aquila.check_notify_email("")
        d_aquila.check_notify_email("a@example.com")
        with self.assertRaises(HTTPException):
            d_aquila.check_notify_email("not an address")
        d_aquila.RUNTIME_CONFIG["alert_channels"]["smtp_host"] = ""
        with self.assertRaises(HTTPException):
            d_aquila.check_notify_email("a@example.com")


class LookTests(unittest.TestCase):
    """What the server asks Slurm and Prometheus."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        watcher = alerts.Watcher(Path(folder.name), [], dict, lambda: alerts.Writer("Demo"))
        self.storage = {"filesystems": [], "servers": []}
        self.followed = []
        for name, value in (
            ("WATCHER", watcher), ("IS_WINDOWS", False), ("ASKED_PROMETHEUS", set()), ("storage_view", lambda: self.storage),
            ("follow_servers", lambda nodes, storage, errors: self.followed.append(([node["name"] for node in nodes], [server["name"] for server in storage], errors))),
        ):
            patch = mock.patch.object(d_aquila, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.gone = HTTPException(status_code=503, detail="gone")

    def look(self, nodes, prometheus):
        with mock.patch.object(d_aquila, "slurm_node_rows", side_effect=nodes), mock.patch.object(d_aquila, "prometheus", side_effect=prometheus), \
                mock.patch.object(d_aquila, "read_nvidia_smi", return_value={"summary": {"count": 0}}):
            return d_aquila.look_at_cluster()

    def test_a_server_without_slurm_and_prometheus_has_no_problem(self):
        self.assertEqual(self.look(self.gone, self.gone).bad, [])

    def test_what_worked_before_and_stopped_is_a_problem(self):
        node = {"name": "n1", "hostname": "n1", "addr": "10.0.0.1", "state": "DOWN*", "reason": ""}

        def answer(path, params=None):
            if path.endswith("targets"):
                return {"activeTargets": [{"labels": {"job": "node", "instance": "10.0.0.1:9100"}, "health": "down"}]}
            return {"result": [{"metric": {"instance": "10.0.0.2:9400", "Hostname": "n2"}, "value": [0, "91"]}] if "TEMP" in params["query"] else []}

        found = self.look([[node]], answer)
        self.assertEqual([item.title for item in found.bad], ["n1 꺼짐", "n2 GPU 91°C"])
        self.assertEqual([item.title for item in self.look(self.gone, self.gone).bad], ["Slurm 응답 없음", "Prometheus 응답 없음"])

    def test_no_server_is_compared_with_all_the_others(self):
        """With 1500 of them that took the processor for seconds, at every look."""
        walks = []

        class Names(dict):
            def items(self):
                walks.append(1)
                return super().items()

        nodes = [{"name": f"n{number}", "hostname": f"n{number}", "addr": f"10.0.0.{number}", "state": "IDLE", "reason": ""} for number in range(1, 101)]
        names = Names({node["addr"]: node["name"] for node in nodes})
        d_aquila.add_uptime(rows := [dict(node) for node in nodes], names, {}, {node["addr"]: True for node in nodes})
        self.assertEqual((len(walks), {row["on"] for row in rows}), (1, {True}))
        with mock.patch.object(d_aquila, "hardware_names", return_value=dict(names)), mock.patch.object(d_aquila, "shared_addresses", return_value=set()) as shared:
            self.assertEqual(self.look([nodes], lambda path, params=None: {"activeTargets": [], "result": []}).bad, [])
        self.assertLess(shared.call_count, 10)

    def asked(self, up, before=()):
        """Prometheus asks these servers. `before` are those of which it still knows that they answered once."""
        def answer(path, params=None):
            if path.endswith("targets"):
                return {"activeTargets": [{"labels": {"job": "node", "instance": f"{name}:9100"}, "health": "up" if fine else "down", "lastError": "" if fine else "refused"} for name, fine in up.items()]}
            return {"result": [{"metric": {"instance": f"{name}:9100"}, "value": [0, "1"]} for name in before] if "max_over_time(up" in params["query"] else []}

        return answer

    def test_a_program_that_was_never_started_wakes_nobody_up(self):
        nodes = [[{"name": "n1", "hostname": "n1", "addr": "n1", "state": "IDLE", "reason": ""}]]
        self.assertEqual(self.look(nodes, self.asked({"n1": False})).bad, [])
        self.assertEqual([row["answered"] for row in self.targets(self.asked({"n1": False}))], [False])
        self.assertEqual(self.look(nodes, self.asked({"n1": True})).bad, [])
        self.assertEqual([item.key for item in self.look(nodes, self.asked({"n1": False})).bad], ["target.down:n1"])
        self.assertEqual([row["answered"] for row in self.targets(self.asked({"n1": False}))], [True])
        # Somebody took it out of the list and put it in again. Then it starts from the beginning.
        self.look(nodes, self.asked({"n2": True}))
        self.assertEqual(self.look(nodes, self.asked({"n1": False})).bad, [])

    def targets(self, answer):
        with mock.patch.object(d_aquila, "prometheus", side_effect=answer):
            return d_aquila.targets()["targets"]

    def test_what_answered_before_this_version_is_missed(self):
        nodes = [[{"name": "n1", "hostname": "n1", "addr": "n1", "state": "IDLE", "reason": ""}]]
        self.assertEqual([item.key for item in self.look(nodes, self.asked({"n1": False, "n2": False}, before=["n1"])).bad], ["target.down:n1"])

    def test_a_server_that_left_takes_its_problems_along(self):
        book, seen = d_aquila.WATCHER.problems, d_aquila.WATCHER.problems.seen
        nodes = [{"name": name, "hostname": name, "addr": name, "state": "DOWN*", "reason": ""} for name in ("n1", "n2")]
        for turn in range(3):
            book.update(self.look([nodes], self.asked({"n3": True})), 1000.0 + 60 * turn)
        self.assertEqual(sorted(book.items), ["node.down:n1", "node.down:n2"])
        self.assertIn("slurm", seen)
        self.assertIn("node.down:n2", self.look([nodes[:1]], self.asked({"n3": True})).gone)

    def watched(self, up, **more):
        """Prometheus asks these servers, and knows their names."""
        answer = self.asked(up, **more)

        def named(path, params=None):
            if "node_uname_info" in (params or {}).get("query", ""):
                return {"result": [{"metric": {"instance": f"{name}:9100", "nodename": f"{name}.example.org"}, "value": [0, "1"]} for name in up if name != "gone1"]}
            return answer(path, params)

        return named

    def look_at(self, nodes, up, reached, slurm=True):
        """One look, in which the servers themselves answer like this. What was asked is in self.knocked."""
        self.knocked = {}

        def ask(places):
            self.knocked = places
            return {host: reached[host] for host in places if host in reached}

        with mock.patch.object(d_aquila.reach, "ask", ask), mock.patch.object(d_aquila, "server_file", return_value="192.0.2.51 nas01\n"):
            return self.look([nodes] if slurm else self.gone, self.watched(up))

    def test_a_server_that_slurm_does_not_know(self):
        book, node = d_aquila.WATCHER.problems, {"name": "n1", "hostname": "n1", "addr": "n1", "state": "IDLE", "reason": ""}
        self.assertEqual(self.look_at([node], {"nas01": True, "web01": True, "n1": True}, {}).bad, [])
        self.assertEqual(self.knocked, {})  # Nothing is asked of a server that answers Prometheus.
        found = self.look_at([node], {"nas01": False, "web01": False, "n1": False}, {"nas01": False, "web01": True})
        self.assertEqual(self.knocked, {"nas01": ("192.0.2.51", [9100]), "web01": ("web01", [9100])})  # Slurm tells about its own nodes.
        self.assertEqual(sorted((item.key, item.detail[:7]) for item in found.bad), [("server.down:nas01", "서버가 꺼졌거"), ("target.down:n1", "node 응답"), ("target.down:web01", "서버는 켜져 ")])
        self.assertIn("server.down:web01", found.good)
        self.assertTrue(d_aquila.server_answered("web01:9100"))
        self.assertFalse(d_aquila.server_answered("nas01"))
        # Nobody could ask: then it is what it was before, a program that does not answer.
        self.assertIn("target.down:nas01", [item.key for item in self.look_at([node], {"nas01": False, "n1": True}, {}).bad])
        # The server went off a little later than its program was missed. That one had not been told.
        book.update(self.look_at([node], {"nas01": False, "n1": True}, {"nas01": True}), 1000.0)
        self.assertEqual(list(book.items), ["target.down:nas01"])
        book.update(self.look_at([node], {"nas01": False, "n1": True}, {"nas01": False}), 1030.0)
        self.assertEqual(list(book.items), ["server.down:nas01"])
        book.update(self.look_at([node], {"nas01": False, "n1": True}, {"nas01": False}), 1400.0)
        self.assertTrue(book.known({"server.down"})["server.down:nas01"])
        self.assertIn("server.down:nas01", self.look_at([node], {"n1": True}, {}).gone)  # Somebody took it out of the list.

    def test_only_servers_are_asked(self):
        def answer(path, params=None):
            if path.endswith("targets"):
                return {"activeTargets": [{"labels": {"job": job, "instance": instance}, "health": "down"} for job, instance in (("ipmi-exporter", "10.0.0.9"), ("shop", "10.0.0.8:80"))]}
            return {"result": []}

        d_aquila.WATCHER.problems.seen.update({"up:10.0.0.9", "up:10.0.0.8:80"})
        with mock.patch.object(d_aquila.reach, "ask", side_effect=lambda places: self.assertEqual(places, {}) or {}):
            self.assertEqual([item.key for item in self.look(self.gone, answer).bad], ["target.down:10.0.0.9", "target.down:10.0.0.8"])

    def test_the_nodes_while_slurm_is_silent(self):
        def node(name, state="IDLE"):
            return {"name": name, "hostname": name, "addr": name, "state": state, "reason": ""}

        book, nodes = d_aquila.WATCHER.problems, [node("n1"), node("n2", "DOWN"), node("n3", "IDLE+POWERED_DOWN")]
        self.look_at(nodes, {"n1": True, "n2": True, "n3": True}, {})
        self.look_at(nodes, {"n1": True, "n2": False, "n3": False}, {})
        away = {"n1": False, "n2": False, "n3": False}
        found = self.look_at(nodes, away, dict(away), slurm=False)
        self.assertEqual([item.key for item in found.bad], ["slurm.down:slurm", "server.down:n1"])  # n2 was told, and n3 sleeps.
        for now in (1000.0, 1500.0):
            book.update(self.look_at(nodes, away, dict(away), slurm=False), now)
        # Slurm is back, but has not noticed yet: it goes on. As soon as Slurm says it, there is one problem and not two.
        self.assertIn("server.down:n1", [item.key for item in self.look_at(nodes, away, dict(away)).bad])
        found = self.look_at([node("n1", "DOWN*"), *nodes[1:]], away, dict(away))
        self.assertIn("server.down:n1", found.gone)
        self.assertEqual([item.key for item in found.bad], ["node.down:n1", "node.down:n2"])

    def test_a_restart_in_a_maintenance_while_slurm_is_silent(self):
        """Whoever works on a node has often stopped Slurm as well. What is wrong with the node is no news then, but a node must not stay silent for good."""
        node = {"name": "n1", "hostname": "n1", "addr": "10.0.0.1", "state": "IDLE+MAINT", "reason": ""}
        folder, now = d_aquila.WATCHER.problems.path.parent, 1_800_000_000.0

        def start_again():
            d_aquila.WATCHER.problems.save()
            d_aquila.WATCHER = alerts.Watcher(folder, [], dict, lambda: alerts.Writer("Demo"))
            d_aquila.recall_resting()

        hushed = lambda: d_aquila.WATCHER.problems.hushed(now)("n1.cluster")  # noqa: E731
        with mock.patch.object(d_aquila.time, "time", lambda: now):
            self.look([[node]], self.gone)
            start_again()
            self.assertTrue(hushed())  # Before the first look: what was open already would be told right after it.
            now += d_aquila.RESTING_KEPT - 3600
            self.look(self.gone, self.gone)
            self.assertTrue(hushed())
            now += 2 * 3600 + 1
            self.look(self.gone, self.gone)
            self.assertFalse(hushed())
            self.look([[node]], self.gone)
            start_again()
            self.look([[{**node, "state": "IDLE"}]], self.gone)
            self.assertFalse(hushed())
            start_again()
            self.assertFalse(hushed())
            self.look([[node]], self.gone)
            d_aquila.give_up("slurm")
            self.assertFalse(hushed())

    def test_a_server_that_is_off_for_long_keeps_its_name(self):
        self.look_at([], {"gone1": True}, {})
        d_aquila.WATCHER.problems.seen.add("server:gone1 nas09")
        found = self.look_at([], {"gone1": False}, {"gone1": False})
        self.assertEqual([(item.title, item.server) for item in found.bad], [("nas09 서버 응답 없음", "nas09")])
        with mock.patch.object(d_aquila, "prometheus", return_value={"result": []}):
            self.assertEqual(d_aquila.hardware_names(), {"gone1": "nas09"})

    def test_what_the_boards_say_about_the_power(self):
        def board(name, power, looked):
            return {"name": name, "board_power": {"power": power, "looked": looked}}

        d_aquila.WATCHER.problems.items["server.down:nas01"] = {"since": 1000.0}
        with mock.patch.object(d_aquila.PARTS, "last", [board("nas01.example.org", "on", 900.0), board("n2", "off", 900.0), {"name": "n3", "board_power": None}, {"name": "n4"}]):
            self.assertEqual([d_aquila.board_power(f"server.down:{name}", name) for name in ("nas01", "n2", "n3", "n4", "n5")], ["", "off", "", "", ""])
            d_aquila.PARTS.last[0]["board_power"]["looked"] = 1100.0  # Asked after the server had fallen silent.
            self.assertEqual(d_aquila.board_power("server.down:nas01", "nas01"), "on")
        with mock.patch.object(d_aquila.PARTS, "last", None):
            self.assertEqual(d_aquila.board_power("server.down:nas01", "nas01"), "")

    def spaces(self, rows, own=(), names=None, reached=None, mounts=""):
        looked = {**d_aquila.LOOKED, "servers": names or {"n1": "n1", "n2": "n2", "nas01": "nas01"}, "own_places": {folder: folder for folder in own}, "reached": reached or {}, "quiet": set()}
        with mock.patch.object(d_aquila, "LOOKED", looked), mock.patch.object(d_aquila, "prometheus", return_value={"result": rows}), mock.patch.object(d_aquila.socket, "gethostname", return_value="n1"), \
                mock.patch.object(d_aquila, "server_file", side_effect=lambda path: mounts if path == "/proc/1/mounts" else ""), mock.patch.dict(d_aquila.SPACES, at=-1e9):
            found = d_aquila.look_at_spaces()
            self.assertIs(d_aquila.look_at_spaces().bad == [], True)  # Not asked again within a minute.
            self.cards = d_aquila.SPACES["servers"]
            with mock.patch.object(d_aquila, "every_disk", lambda **_: []):
                self.places = {(row["name"], row["place"], row["percent"]) for row in d_aquila.places_with_disks("n1")}  # What the inspection sees. One thing must have one name in both.
            return found

    def test_the_disks_of_all_servers(self):
        def told(server, device, kind, folder, percent=None):
            labels = {"instance": f"{server}:9100", "device": device, "fstype": kind, "mountpoint": folder}
            values = {"size_bytes": 100, "free_bytes": 100 - percent, "avail_bytes": 100 - percent, "device_error": 0} if percent else {"device_error": 1}
            return [{"metric": {"__name__": f"node_filesystem_{key}", **labels}, "value": [0, str(value)]} for key, value in values.items()]

        d_aquila.SPACES["shares"] = set()
        missing = mock.patch.object(d_aquila, "MISSING", d_aquila.spaces.Missing())
        missing.start()
        self.addCleanup(missing.stop)
        home = [told(name, "nas01:/home", "nfs4", "/home", 95) for name in ("n1", "n2")]
        rows = sum([told("n1", "/dev/sda1", "xfs", "/", 95), told("n2", "/dev/sda1", "xfs", "/", 95), *home], [])
        self.assertEqual([item.key for item in self.spaces(rows, own=["/"]).bad], ["disk.full:n2:/", "disk.full:share nas01:/home"])
        self.assertEqual([one["folder"] for one in self.cards["n1"]], ["/", "/home"])
        self.assertEqual(self.places, {("n2 /", "n2:/", 95.0), ("/home", "share nas01:/home", 95.0)})
        # look_at_disks tells of the homes, or the file server does it itself.
        self.assertEqual([item.key for item in self.spaces(rows, own=["/", "/home"], mounts="nas01:/home /home nfs4 rw 0 0\n").bad], ["disk.full:n2:/"])
        self.assertEqual(self.places, {("n2 /", "n2:/", 95.0)})
        self.assertEqual([item.key for item in self.spaces(rows + told("nas01", "/dev/sdb1", "xfs", "/home", 94), own=["/"]).bad], ["disk.full:n2:/", "disk.full:nas01:/home"])
        self.assertEqual(self.places, {("n2 /", "n2:/", 95.0), ("nas01 /home", "nas01:/home", 94.0)})
        self.spaces(told("n1", "nas01:/home", "nfs4", "/home", 60) + told("n2", "nas02:/export", "nfs4", "/home", 97))  # Two file servers at the same folder.
        self.assertEqual({(place, percent) for _, place, percent in self.places}, {("share nas01:/home", 60.0), ("share nas02:/export", 97.0)})
        self.assertEqual(len({name for name, _, _ in self.places}), 2, "nobody could tell them apart")
        lost = told("n1", "nas01:/home", "nfs4", "/home") + told("n2", "nas01:/home", "nfs4", "/home")
        self.assertEqual([item.title for item in self.spaces(lost).bad], ["nas01:/home 저장소 응답 없음"])
        self.assertEqual(self.spaces(lost, reached={"nas01": False}).bad, [])  # The server that is off is the problem.
        with mock.patch.object(d_aquila, "prometheus", side_effect=self.gone), mock.patch.dict(d_aquila.SPACES, at=-1e9):
            found = d_aquila.look_at_spaces()
        self.assertEqual((found.bad, found.good, found.gone), ([], set(), set()))

    def test_the_storage_that_all_share_is_not_forgotten_by_the_look_at_lustre(self):
        book = d_aquila.WATCHER.problems
        for now in (1000.0, 1200.0):
            book.update(alerts.Findings(bad=[alerts.Problem("storage.down", "share nas01:/home", "nas01:/home 저장소 응답 없음"), alerts.Problem("storage.down", "/old", "x")]), now)
            book.update(alerts.Findings(bad=[alerts.Problem("storage.down", "oss09", "x")]), now)
        self.assertEqual({key for key in self.look(self.gone, self.asked({})).gone if key.startswith("storage")}, {"storage.down:oss09"})
        with mock.patch.object(d_aquila, "LEFT_AT", {}):
            self.assertEqual({key for key in d_aquila.gone_from_here({"/home"}) if key.startswith("storage")}, {"storage.down:/old"})

    def test_the_lists_follow_what_is_there(self):
        node = {"name": "n1", "hostname": "n1", "addr": "n1", "state": "IDLE", "reason": ""}
        self.storage = {"filesystems": [], "servers": [{"name": "oss1", "address": "10.1.0.31", "state": "ok", "roles": ["OSS"], "disks": []}]}
        self.look([[node]], self.asked({"n1": False}))
        self.assertEqual(self.followed, [(["n1"], ["oss1"], ["refused"])])
        # Slurm is away. That does not mean that its nodes left.
        self.look(self.gone, self.asked({"n1": True}))
        self.assertEqual(len(self.followed), 1)

    def test_without_slurm_the_storage_is_followed(self):
        self.look(self.gone, self.gone)
        self.assertEqual(self.followed, [([], [], [])])

    def test_a_server_of_the_storage_that_is_away(self):
        def storage(state):
            disks = [{"name": "OST0000", "server": "oss1", "state": state}, {"name": "MDT0000", "server": "mds1", "state": "ok"}]
            return {"filesystems": [{"name": "scratch", "folder": "/scratch", "connected": True, "disks": disks}], "servers": [
                {"name": "mds1", "address": "10.1.0.21", "state": "ok", "roles": ["MGS", "MDS"], "disks": ["scratch-MDT0000"]},
                {"name": "oss1", "address": "10.1.0.31", "state": state, "roles": ["OSS"], "disks": ["scratch-OST0000"]},
            ]}

        self.storage = storage("ok")
        found = self.look(self.gone, self.asked({"oss1": True}))
        self.assertEqual((found.bad, {"storage.down:/scratch", "storage.down:mds1", "storage.down:oss1"} - found.good), ([], set()))
        self.storage = storage("away")
        bad, = self.look(self.gone, self.asked({"oss1": False})).bad  # One message, not a second one about its program.
        self.assertEqual((bad.key, bad.title), ("storage.down:oss1", "oss1 저장소 서버 응답 없음"))
        self.assertIn("scratch-OST0000", bad.detail)

    def test_a_dead_disk_holds_up_one_thread_and_no_page(self):
        back, asked = threading.Event(), []

        def ask():
            asked.append(1)
            if len(asked) == 2:
                back.wait(10)
            return len(asked)

        disks = d_aquila.InTime(ask, 0)
        self.assertEqual(disks.take(5), 1)
        self.assertEqual(([disks.take(0.05) for _ in range(3)], len(asked)), ([1, 1, 1], 2))
        back.set()
        disks._thread.join(5)
        self.assertEqual((disks.last, disks.take(5)), (2, 3))

    def test_a_node_that_never_started_does_not_hide_the_others(self):
        # What Slurm says about a node that was added and is still switched off.
        new = "NodeName=n2 CPUAlloc=0 CPUTot=8 CPULoad=N/A Gres=gpu:4 NodeAddr=n2 NodeHostName=n2 Version=(null) RealMemory=6000 FreeMem=N/A State=DOWN* Partitions=gpu BootTime=None"
        old = "NodeName=n1 CPUAlloc=8 CPUTot=8 CPULoad=7.95 Gres=(null) NodeAddr=n1 NodeHostName=n1 RealMemory=6000 FreeMem=512 State=DOWN* Partitions=cpu Reason=broken fan"
        with mock.patch.object(d_aquila, "run_command", return_value=f"{old}\n{new}\n"):
            rows = d_aquila.slurm_node_rows()
            self.assertEqual([(row["name"], row["cpu_load"], row["cpu_total"], row["gpu_total"]) for row in rows], [("n1", 7.95, 8, 0), ("n2", None, 8, 4)])
            self.assertEqual([(row["version"], row["gres"], row["partitions"]) for row in rows], [("", "", "cpu"), ("", "gpu:4", "gpu")])  # "(null)" is the version of nobody.
            with mock.patch.object(d_aquila, "prometheus", side_effect=self.gone), mock.patch.object(d_aquila, "read_nvidia_smi", return_value={"summary": {"count": 0}}):
                self.assertEqual([item.title for item in d_aquila.look_at_cluster().bad], ["n1 꺼짐", "n2 꺼짐"])


class StorageProblems(unittest.TestCase):
    def filesystem(self, used=40.0, files=1.0, connected=True, **disks):
        names = {"OST0000": used, "OST0001": used, "MDT0000": 95.0, **disks}  # The names have a disk of their own. It fills up with files, not with bytes.
        return {
            "name": "scratch", "folder": "/scratch", "connected": connected, "total_bytes": 10 << 40, "used_bytes": 0, "free_bytes": 5 << 40, "usage_percent": used, "files_percent": files,
            "disks": [{"name": name, "server": "oss1", "state": "ok", "usage_percent": percent} for name, percent in names.items()],
        }

    def keys(self, found):
        return sorted(item.key for item in found.bad), sorted(found.good)

    def test_how_full_it_is(self):
        every = ["disk.full:/scratch", "disk.full:/scratch OST", "disk.full:/scratch files"]
        severe = lambda **more: tuple([key for key in keys if key.endswith(" severe")] for keys in self.keys(alerts.judge_file_systems([self.filesystem(**more)])))  # noqa: E731
        mild = lambda **more: tuple([key for key in keys if not key.endswith(" severe")] for keys in self.keys(alerts.judge_file_systems([self.filesystem(**more)])))  # noqa: E731
        self.assertEqual(mild(), ([], every))
        self.assertEqual(mild(used=93.0), (every[:1], every[2:]))  # Its disks are full as well, so nobody may say that they are fine.
        self.assertEqual(mild(OST0001=97.0), ([every[1]], [every[0], every[2]]))
        self.assertEqual(mild(files=99.0), ([every[2]], every[:2]))
        self.assertEqual(self.keys(alerts.judge_file_systems([self.filesystem(connected=False)])), ([], []))
        whole, files = "disk.full:/scratch severe", "disk.full:/scratch files severe"
        self.assertEqual((severe(), severe(used=99.0), severe(files=99.0)), (([], [files, whole]), ([whole], [files]), ([files], [whole])))

    def test_the_fullest_disk_comes_first(self):
        bad, = alerts.judge_file_systems([self.filesystem(OST0000=92.4, OST0001=97.0)]).bad
        self.assertEqual(bad.title, "/scratch 일부 디스크(OST) 97% 사용")
        self.assertTrue(bad.detail.startswith("OST0001 97%, OST0000 92%."))

    def test_a_file_system_that_is_not_connected(self):
        for connected, waiting, keys in ((False, False, (["storage.down:/scratch"], [])), (False, True, ([], ["storage.down:/scratch"])), (None, False, ([], [])), (True, False, ([], ["storage.down:/scratch"]))):
            seen = {"filesystems": [{**self.filesystem(connected=connected), "waiting": waiting}], "servers": []}
            self.assertEqual(self.keys(alerts.judge_storage(seen)), keys, (connected, waiting))


class WarrantyTests(WithMailServer):
    """A warranty that ends soon is told in time, once, and only where somebody wants to hear of it."""

    def setUp(self):
        super().setUp()
        self.zone = ZoneInfo("Asia/Seoul")
        self.ends = {"gpu01": "2027-03-10"}
        self.tags = {}
        self.asked = 0
        # A restart in the middle of a test would be told as well.
        self.options = self.server.settings(enabled_events=["warranty.ends"])
        self.start()

    def start(self):
        self.watcher = alerts.Watcher(self.folder, [], lambda: self.options, lambda: alerts.Writer("Demo", self.zone))
        self.watcher.warranties = alerts.Warranties(self.folder / "warranties-told.json", self.rows)

    def rows(self, today):
        self.asked += 1
        rows = [{"name": name, "label": name, "model": "Dell R760", "tag": self.tags.get(name, f"TAG{name[-2:]}"), "until": until, "days": upkeep.days_left(until, today)} for name, until in self.ends.items()]
        return upkeep.ending({"servers": rows})

    def at(self, day, hour=9, minute=0):
        self.watcher.step(datetime.fromisoformat(f"{day}T{hour:02}:{minute:02}").replace(tzinfo=self.zone).timestamp())

    def days(self, first, last):
        for number in range(date.fromisoformat(first).toordinal(), date.fromisoformat(last).toordinal() + 1):
            for hour in (0, 8, 9, 15, 23):
                self.at(str(date.fromordinal(number)), hour)

    @property
    def said(self):
        return [subject.removeprefix("[D-aquila] 장비 보증 ") for subject in self.subjects]

    def test_not_on_a_weekend_that_is_quiet(self):
        self.ends = {"gpu01": "2027-03-12"}
        self.options.update(quiet=True, quiet_from=22, quiet_to=8, quiet_weekend=True)
        self.at("2026-12-12", 9)
        self.at("2026-12-13", 9)
        self.assertEqual(self.subjects, [])
        self.at("2026-12-14", 9)
        self.assertEqual(self.said, ["88일 남음: gpu01"])

    def test_four_times_until_the_last_day(self):
        self.at("2026-12-10", 8, 59)
        self.assertEqual(self.subjects, [])
        self.at("2026-12-10", 9)
        self.assertEqual(self.subjects, ["[D-aquila] 장비 보증 90일 남음: gpu01"])
        self.days("2026-12-10", "2027-06-01")
        self.assertEqual(self.said, ["90일 남음: gpu01", "30일 남음: gpu01", "7일 남음: gpu01", "오늘까지: gpu01"])

    def test_it_looks_once_a_day_and_not_again_after_a_restart(self):
        self.days("2026-12-10", "2026-12-12")
        self.assertEqual(self.asked, 3)
        self.start()
        self.at("2026-12-12", 23, 30)
        self.assertEqual((self.asked, len(self.subjects)), (3, 1))
        self.at("2026-12-13")
        self.assertEqual((self.asked, len(self.subjects)), (4, 1))

    def test_one_mail_for_everything_of_a_day(self):
        self.ends = {"gpu02": "2027-03-10", "sw1": "2026-12-24", "gpu01": "2027-03-10"}
        self.at("2026-12-26")
        self.assertEqual(self.said, ["만료 안내: sw1 외 2대"])
        text = self.server.mails[0][1].get_content()
        self.assertIn("Demo에서 보증이 곧 끝나거나 이미 끝난 장비가 3대 있습니다.\n\n- 2026-12-24 (2일 지남)\n  sw1 · Dell R760 · 서비스 태그 TAGw1\n\n"
                      "- 2027-03-10 (74일 남음)\n  gpu01 · Dell R760 · 서비스 태그 TAG01\n  gpu02 · Dell R760 · 서비스 태그 TAG02\n\n연장하려면", text)

    def test_a_server_that_was_off_tells_it_later_and_only_once(self):
        self.at("2027-02-20", 14)
        self.assertEqual(self.said, ["18일 남음: gpu01"])
        self.at("2027-03-20", 14)
        self.assertEqual(self.said[1:], ["10일 지남: gpu01"])

    def test_what_ended_long_ago_is_no_news(self):
        self.ends = {"old": "2026-11-23", "older": "2020-01-01", "far": "2029-01-01"}
        self.days("2026-12-24", "2026-12-31")
        self.assertEqual(self.subjects, [])
        self.ends = {"old": "2026-12-02"}
        self.at("2027-01-01")
        self.assertEqual(self.said, ["30일 지남: old"])

    def test_a_new_date_starts_over(self):
        self.at("2026-12-10")
        self.ends = {"gpu01": "2028-03-10"}
        self.days("2026-12-11", "2027-12-10")
        self.assertEqual(len(self.subjects), 1)
        self.at("2027-12-11")
        self.assertEqual(self.said[1:], ["90일 남음: gpu01"])

    def test_a_mail_that_does_not_get_out_is_tried_again(self):
        port, self.options["smtp_port"] = self.options["smtp_port"], 1
        self.at("2026-12-10")
        self.start()
        self.options["smtp_port"] = port
        self.ends["gpu02"] = "2027-03-11"
        self.at("2026-12-11", 3)
        self.assertEqual(self.subjects, [])  # Not in the middle of the night.
        self.at("2026-12-11")
        self.at("2026-12-11", 10)
        self.assertEqual(self.said, ["만료 안내: gpu01 외 1대"])
        self.assertIn("2027-03-10 (89일 남음)", self.server.mails[0][1].get_content())

    def test_a_date_that_changed_while_no_mail_got_out(self):
        port, self.options["smtp_port"] = self.options["smtp_port"], 1
        self.ends["gpu02"] = "2027-03-10"
        self.at("2026-12-10")
        self.start()
        self.options["smtp_port"] = port
        self.ends["gpu01"] = "2030-03-10"
        self.at("2026-12-10", 10)
        self.assertEqual(self.said, ["90일 남음: gpu02"])

    def test_after_a_week_without_mail_the_next_step_tells_it(self):
        port, self.options["smtp_port"] = self.options["smtp_port"], 1
        self.at("2026-12-10")
        self.start()
        self.options["smtp_port"] = port
        self.days("2026-12-17", "2027-02-08")
        self.assertEqual(self.said, ["30일 남음: gpu01"])

    def test_the_end_is_told_however_late(self):
        """After the last day there is no next step that would tell it."""
        self.at("2027-03-03")
        port, self.options["smtp_port"] = self.options["smtp_port"], 1
        self.days("2027-03-10", "2027-03-20")
        self.options["smtp_port"] = port
        self.days("2027-03-21", "2027-05-30")
        self.assertEqual(self.said, ["7일 남음: gpu01", "11일 지남: gpu01"])

    def test_nobody_gets_mail_in_the_evening(self):
        self.at("2026-12-10", 18)
        self.at("2026-12-10", 23, 50)
        self.assertEqual((self.asked, self.subjects), (0, []))
        self.at("2026-12-11")
        self.assertEqual(self.said, ["89일 남음: gpu01"])

    def test_a_full_disk_does_not_keep_it_back(self):
        web = WebServer()
        self.addCleanup(web.stop)
        self.options = self.server.settings(enabled_events=["warranty.ends"], slack_webhook_url=f"{web.url}/slack", urgent_only=[], alive_url=f"{web.url}/ping")
        with mock.patch.object(alerts.os, "replace", side_effect=OSError(28, "No space left on device")), self.assertLogs("uvicorn.error", "WARNING") as log:
            self.days("2026-12-10", "2026-12-12")
        self.assertEqual(self.said, ["90일 남음: gpu01"])
        self.assertEqual([path for path, _ in web.heard if path == "/slack"], ["/slack"])
        self.assertIn("/ping", [path for path, _ in web.heard])
        self.assertEqual(sum("warranties-told.json" in line for line in log.output), 1)
        self.at("2026-12-13")
        self.start()
        self.days("2026-12-13", "2026-12-14")
        self.assertEqual(len(self.subjects), 1)

    def test_a_clock_that_was_wrong_for_a_while(self):
        self.at("2026-12-10")
        for wrong in ("2020-01-01", "2035-01-01"):
            self.start()
            self.at(wrong, 10)
        self.start()
        self.days("2026-12-12", "2027-02-08")
        self.assertEqual(self.said, ["90일 남음: gpu01", "30일 남음: gpu01"])

    def test_another_name_is_no_other_device(self):
        self.ends, self.tags = {"192.0.2.5": "2027-03-10", "switch 1": "2027-03-10"}, {"192.0.2.5": "", "switch 1": "S1", "oss1": "", "core switch": "S1", "switch 2": "S2"}
        self.at("2026-12-10")
        self.start()
        self.ends = {"oss1": "2027-03-10", "core switch": "2027-03-10"}
        self.at("2026-12-11")
        self.assertEqual(self.said, ["90일 남음: 192.0.2.5 외 1대"])
        self.ends["switch 2"] = "2027-03-10"
        self.at("2026-12-12")
        self.assertEqual(self.said[1:], ["88일 남음: switch 2"])

    def test_a_file_that_somebody_changed(self):
        good = {"name": "gpu01", "label": "gpu01", "model": "", "tag": "TAG01", "until": "2027-03-10", "step": 90, "since": 1.0, "told": {"90": ["mail"]}}
        for devices, mails in (([], 1), ({"gpu01": 5}, 1), ({"gpu01": {"until": "2027-03-10"}}, 1), ({"gpu01": {**good, "told": ["mail"]}}, 1), ({"gpu01": {**good, "since": None}}, 1), ({"gpu01": good}, 0)):
            (self.folder / "warranties-told.json").write_text(json.dumps({"day": "2026-12-09", "devices": devices}), encoding="utf-8")
            self.start()
            before = len(self.subjects)
            self.at("2026-12-10")
            self.assertEqual(len(self.subjects) - before, mails, devices)

    def test_nothing_is_ticked_off_while_nobody_can_be_told(self):
        for options in (self.server.settings(enabled_events=["node.down"]), self.server.settings(enabled_events=["warranty.ends"], email_recipients=[])):
            self.options = options
            self.at("2026-12-10")
        self.assertEqual((self.asked, self.subjects), (0, []))
        self.options = self.server.settings(enabled_events=["warranty.ends"])
        self.at("2026-12-10", 15)
        self.assertEqual(self.said, ["90일 남음: gpu01"])

    def test_a_list_that_is_not_there_right_now(self):
        there, self.ends = self.ends, None
        self.at("2026-12-10")
        self.assertEqual((self.asked, self.subjects), (1, []))
        self.ends = there
        self.at("2026-12-10", 9, 1)
        self.assertEqual(self.said, ["90일 남음: gpu01"])

    def test_who_wants_only_urgent_things_hears_nothing(self):
        web = WebServer()
        self.addCleanup(web.stop)
        self.options = self.server.settings(enabled_events=["warranty.ends"], slack_webhook_url=f"{web.url}/slack", webhook_url=f"{web.url}/hook", urgent_only=["slack"])
        self.at("2026-12-10")
        (path, asked), = web.heard
        self.assertEqual((path, asked["event"]), ("/hook", "alert.warranty"))
        self.assertEqual(asked["payload"], {"warranties": [{"name": "gpu01", "label": "gpu01", "model": "Dell R760", "tag": "TAG01", "until": "2027-03-10", "days": 90}]})
        self.options["urgent_only"] = []
        self.at("2026-12-11")
        self.assertEqual([path for path, _ in web.heard], ["/hook", "/slack"])
        self.assertTrue(web.heard[1][1]["text"].startswith("🟡 장비 보증 89일 남음: gpu01"))
        self.assertEqual(len(self.subjects), 1)

    def test_a_phone_gets_ten_and_a_mail_a_hundred(self):
        rows = [{"name": f"n{number}", "label": f"n{number}", "model": "", "tag": "", "until": "2027-03-10"} for number in range(1, 131)]
        writer = alerts.Writer("Demo", self.zone)
        for short, shown in ((True, 10), (False, 100)):
            subject, text = writer.warranties(rows, date(2027, 2, 8), short)
            self.assertEqual(subject, "장비 보증 30일 남음: n1 외 129대")
            self.assertEqual(sum(line.startswith("  n") for line in text.split("\n")), shown)
            self.assertIn(f"그 밖에 장비 {130 - shown}대가 더 있습니다.", text)
            self.assertEqual("서비스 태그를 알려 주고" in text, not short)

    def test_in_english(self):
        writer = alerts.Writer("Demo", self.zone)
        writer.language = "en"
        rows = [{"name": name, "label": name, "model": "Dell R760", "tag": "ABC1234", "until": until} for name, until in (("sw1", "2026-12-23"), ("n1", "2026-12-24"), ("n2", "2027-03-24"))]
        subject, text = writer.warranties(rows, date(2026, 12, 24))
        self.assertEqual(subject, "Warranty ending: sw1 and 2 more")
        self.assertEqual(writer.warranties(rows[1:2], date(2026, 12, 24))[0], "Warranty ends today: n1")
        for words in ("Demo: the warranty of 3 devices ends soon", "- 2026-12-23 (ended 1 day ago)\n  sw1 · Dell R760 · Service tag ABC1234", "(ends today)", "(90 days left)"):
            self.assertIn(words, text)
        self.assertIsNone(language.KOREAN.search(subject + text))

    def test_the_dates_come_from_the_settings(self):
        config = {"admin_lifecycle": {"firmware_baseline": {}, "compliance_rules": [], "warranty_inventory": [{"asset": "sw1", "service_tag": "S1", "expires": "2026-12-30"}, {"node": "n1", "service_tag": "T1", "expires": "2026-12-25"}, {"node": "n2", "expires": ""}]}}
        found = [{"name": name, "label": f"{name} (랙 1)", "vendor": "Dell", "model": "R760", "serial": f"FOUND-{name}", "virtual": False} for name in ("n1", "n2")]
        with mock.patch.object(d_aquila, "RUNTIME_CONFIG", config), mock.patch.object(d_aquila, "upkeep_servers", return_value=found) as servers:
            rows = d_aquila.dated_devices(date(2026, 12, 24))
            self.assertEqual([(row["name"], row["label"], row["tag"], row["days"]) for row in rows], [("n1", "n1 (랙 1)", "T1", 1), ("sw1", "sw1", "S1", 6)])
            config["admin_lifecycle"]["warranty_inventory"] = [{"node": "n2", "expires": "2026-12-31"}]
            book = alerts.Warranties(self.folder / "told.json", d_aquila.dated_devices)
            book.look(0, date(2026, 12, 24))
            self.assertEqual({key: book.devices["n2"][key] for key in ("label", "model", "tag")}, {"label": "n2 (랙 1)", "model": "Dell R760", "tag": "FOUND-n2"})
            config["admin_lifecycle"]["warranty_inventory"] = [{"node": "n2", "expires": ""}]
            self.assertEqual(d_aquila.dated_devices(date(2026, 12, 24)), [])
            self.assertEqual(servers.call_count, 2)
        self.assertIs(d_aquila.WATCHER.warranties.rows, d_aquila.dated_devices)


if __name__ == "__main__":
    unittest.main()
