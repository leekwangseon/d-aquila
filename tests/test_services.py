"""Checks of the look at web pages, ports and certificates. Small servers on this computer answer in every way that there is."""

from __future__ import annotations

import math
import socket
import ssl
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from backend import alerts, certificates, services


NOW = 1_800_000_000.0
DAY = 86400


class Pages(BaseHTTPRequestHandler):
    asked: list = []

    def log_message(self, *_args):
        pass

    def do_GET(self):
        Pages.asked.append((self.path, dict(self.headers)))
        status, headers, body = {
            "/": (200, {}, "<h1>포털에 오신 것을 환영합니다</h1>".encode()), "/busy": (503, {}, b"secret text of the page"), "/who": (401, {}, b""), "/not-you": (403, {}, b""), "/gone": (404, {}, b""),
            "/moved": (302, {"Location": "/"}, b""), "/loop": (302, {"Location": "/loop"}, b""), "/file": (302, {"Location": "file:///etc/passwd"}, b""), "/cloud": (302, {"Location": "http://169.254.169.254/latest"}, b""),
            "/to-letters": (302, {"Location": "/위키".encode().decode("latin-1")}, b""), "/%EC%9C%84%ED%82%A4": (200, {}, b"here"), "/to-old-letters": (302, {"Location": "/위키".encode("cp949").decode("latin-1")}, b""), "/%C0%A7%C5%B0": (200, {}, b"here"),
            "/old": (200, {"Content-Type": "text/html"}, "<head><meta charset=\"euc-kr\"></head>로그인".encode("cp949")), "/older": (200, {"Content-Type": "text/html"}, "로그인".encode("cp949")), "/wrong": (200, {"Content-Type": "text/html; charset=iso-8859-1"}, "로그인".encode()),
            "/with-password": (302, {"Location": "http://me:pw@127.0.0.1/"}, b""), "/long": (200, {}, b"x" * (services.MOST_BYTES + 10) + b"the end"), "/odd": (200, {"Content-Type": "text/html; charset=nothing"}, b"x"),
        }.get(self.path, (200, {}, b"?"))
        if self.path == "/drip":
            self.send_response(200)
            self.end_headers()
            try:
                while True:  # One letter after the other, for ever.
                    self.wfile.write(b"x")
                    time.sleep(0.02)
            except OSError:
                return
        self.send_response(status)
        for name, value in {"Content-Length": str(len(body)), **headers}.items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)


class Servers(unittest.TestCase):
    def serve(self, context=None):
        server = ThreadingHTTPServer(("127.0.0.1", 0), Pages)
        server.daemon_threads = True
        if context:
            server.socket = context.wrap_socket(server.socket, server_side=True)
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server.server_port

    def port(self, answer=None):
        """A port that somebody opened, and what he says to whoever comes. None: nothing at all."""
        door = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(door.close)
        lines = []

        def work():
            while True:
                try:
                    line, _ = door.accept()
                except OSError:
                    return
                lines.append(line)
                if answer is not None:
                    line.sendall(answer)
                    line.close()

        threading.Thread(target=work, daemon=True).start()
        self.addCleanup(lambda: [line.close() for line in lines])
        return door.getsockname()[1]

    def certificate(self, days):
        text = certificates.make("authority", "made here", time.time() - 100 * DAY, time.time() + days * DAY)
        with tempfile.NamedTemporaryFile("w", suffix=".pem") as file:
            file.write(text)
            file.flush()
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(file.name)
        return context


class Looking(Servers):
    def setUp(self):
        Pages.asked = []
        self.web = f"http://127.0.0.1:{self.serve()}"

    def why(self, path, word="", **more):
        found = services.look(f"{self.web}{path}", word, **more)
        self.assertEqual(found["ms"] is None, bool(found["why"]))
        return (found["why"], found["value"]) if found["value"] else found["why"]

    def test_what_a_web_page_says(self):
        for path, why in (
            ("", ""), ("/who", ""), ("/not-you", ""), ("/moved", ""), ("/busy", ("status", 503)), ("/gone", ("status", 404)), ("/loop", "jumps"), ("/file", "elsewhere"), ("/cloud", "forbidden"), ("/with-password", "elsewhere"),
        ):
            with self.subTest(path):
                self.assertEqual(self.why(path), why)
        self.assertEqual({headers["User-Agent"] for _, headers in Pages.asked}, {"D-aquila"})
        self.assertEqual(Pages.asked[0][1]["Host"], self.web[7:])

    def test_the_text_that_must_be_there(self):
        self.assertEqual([self.why("/", word) for word in ("포털에 오신", "something else")], ["", "word"])
        self.assertEqual(self.why("/long", "the end"), "word")  # It never reads more than this much.
        self.assertEqual([self.why("/odd", word) for word in ("x", "y")], ["", "word"])  # Nobody knows the letters that it names.
        self.assertEqual([self.why(path, "로그인") for path in ("/old", "/older", "/wrong")], [""] * 3)
        self.assertEqual(self.why("/old", "로그아웃"), "word")
        self.assertNotIn("secret", str(services.look(f"{self.web}/busy", "secret text")))

    def test_a_way_with_letters_that_are_not_english(self):
        self.assertEqual([self.why(path, "here") for path in ("/to-letters", "/to-old-letters")], ["", ""])

    def test_nobody_waits_for_an_answer_that_never_ends(self):
        begin = time.monotonic()
        self.assertEqual(self.why("/drip", "word", limit=0.5), "slow")
        self.assertEqual(services.look(f"http://127.0.0.1:{self.port()}", limit=0.5)["why"], "slow")
        self.assertLess(time.monotonic() - begin, 8)

    def test_what_is_no_web_page(self):
        self.assertEqual(services.look(f"http://127.0.0.1:{self.port(b'220 mail.example.org ready')}")["why"], "broken")
        self.assertEqual(services.look(f"https://{self.web[7:]}")["why"], "encryption")

    def test_a_port(self):
        with mock.patch.object(services, "HELLO", 0.2):
            for answer in (None, b"+PONG"):
                found = services.look(f"127.0.0.1:{self.port(answer)}")
                self.assertEqual((found["why"], found["ends"], found["own"], found["tried"]), ("", None, True, True))
        with socket.create_server(("127.0.0.1", 0)) as door:
            closed = door.getsockname()[1]
        found = services.look(f"127.0.0.1:{closed}")
        self.assertEqual((found["why"], found["value"]), ("refused", closed))
        self.assertIn(f"{closed}번 포트", services.explain(found["why"], found["value"]))

    def test_a_name(self):
        class Names:
            known = {"portal": ["127.0.0.1"], "cloud": ["169.254.169.254"], "both": ["::1", "127.0.0.1"], "wrapped": ["::ffff:169.254.169.254"]}

            def of(self, names, _wait):
                return {name: self.known[name] for name in names if name in self.known}

        port = self.web.rpartition(":")[2]
        self.assertEqual([services.look(f"http://{name}:{port}", names=Names())["why"] for name in ("portal", "nobody", "cloud", "both", "wrapped")], ["", "name", "forbidden", "", "forbidden"])
        self.assertEqual(Pages.asked[-1][1]["Host"], f"both:{port}")
        self.assertIn("IP 주소를 찾지 못했습니다", services.explain("name", None))
        self.assertEqual([services.look(f"http://{name}:{port}", names=Names())["at"] for name in ("portal", "nobody")], ["127.0.0.1", ""])

    @unittest.skipUnless(certificates.shutil.which("openssl"), "there is no openssl here")
    def test_the_end_of_a_certificate_that_nobody_trusts(self):
        for days in (5, 9000, -3):  # After 2049 the date is written in another way.
            port = self.serve(self.certificate(days))
            for address in (f"https://127.0.0.1:{port}", f"127.0.0.1:{port}"):
                with self.subTest(address=address, days=days):
                    found = services.look(address)
                    self.assertEqual(found["why"], "")
                    self.assertAlmostEqual(found["ends"], time.time() + days * DAY, delta=30)
        self.assertEqual(services.end_of(b""), None)
        self.assertEqual(services.end_of(b"\x30\x82"), None)


class Addresses(unittest.TestCase):
    def test_what_can_be_typed(self):
        for typed, place in {
            "https://portal.example.org": ("https", "portal.example.org", 443, "/"), " http://192.0.2.1:8080/a b ".replace("a b", "a?b=1"): ("http", "192.0.2.1", 8080, "/a?b=1"), "ldap01:389": ("tcp", "ldap01", 389, ""),
            "HTTPS://Portal/": ("https", "portal", 443, "/"), "[2001:db8::1]:22": ("tcp", "2001:db8::1", 22, ""), "http://포털.example/가": ("http", "xn--wk0bz2z.example", 80, "/%EA%B0%80"), "tcp://nfs01:2049": ("tcp", "nfs01", 2049, ""),
        }.items():
            with self.subTest(typed):
                if "포털" in typed:
                    place = (place[0], "포털.example".encode("idna").decode(), *place[2:])
                self.assertEqual(tuple(services.place_of(typed)), place)

    def test_what_cannot(self):
        for typed, says in {
            "": services.WRONG, "portal.example.org": services.WRONG, "ldap01:0": services.WRONG, "ldap01:70000": services.WRONG, "ldap01:abc": services.WRONG, "a b:1": services.WRONG, "http://": services.WRONG, "http://a\nb/": services.WRONG,
            "ftp://files": services.OTHER_KIND, "file:///etc/passwd": services.OTHER_KIND, "ldap://ldap01": services.OTHER_KIND, "http://me:secret@portal": services.WITH_PASSWORD, "me@ldap01:389": services.WITH_PASSWORD, "ldap01:389/x": services.WRONG,
        }.items():
            with self.subTest(typed), self.assertRaises(ValueError) as caught:
                services.place_of(typed)
            self.assertEqual(str(caught.exception), says)

    def test_addresses_that_nobody_may_ask(self):
        self.assertEqual([services.forbidden(one) for one in ("169.254.169.254", "fe80::1", "fe80::1%2", "0.0.0.0", "224.0.0.1", "::ffff:169.254.0.1", "127.0.0.1", "10.0.0.1", "2001:db8::1")], [True] * 6 + [False] * 3)


def service(name="portal", **more):
    return {"id": name, "name": name, "address": f"http://{name}/", "word": "", "minutes": 3, "urgent": True, "certificate": True, **more}


class Night:
    """The list, what each service answers, and somebody who hears the alarms."""

    def __init__(self, test, *rows):
        folder = tempfile.TemporaryDirectory()
        test.addCleanup(folder.cleanup)
        self.rows, self.answers, self.now, self.heard = list(rows), {}, NOW, []
        self.book = alerts.ProblemBook(Path(folder.name) / "alerts.json")
        self.ticks = 0.0
        self.start()

    def start(self):
        self.services = services.Services(lambda: self.rows, wait=0, alone=lambda: {key.partition(":")[2].removesuffix(" weak") for key, item in self.book.items.items() if not item.get("ended")})
        self.services.clock = lambda: self.ticks

    def look(self, minutes=1, **answers):
        self.answers.update(answers)
        for _ in range(minutes * 2):
            self.now += 30
            self.ticks += 30
            for row in self.rows:
                answer = self.answers.get(row["id"], "")
                if answer is not None:
                    self.services.take(row, {"value": None, "ms": 5.0, "ends": None, "own": False, "tried": True, **(answer if isinstance(answer, dict) else {"why": answer})}, self.now)
            found = services.judge(self.services.rows(self.now), list(self.book.items), self.now, lambda when: f"{(when - NOW) / DAY:.0f}일째")
            self.book.update(found, self.now)
            started, over = self.book.news("mail", services.KINDS, self.now)
            keys = {id(item): key for key, item in self.book.items.items()}
            self.heard += [("urgent" if alerts.is_urgent(keys[id(item)]) else "later", item["title"]) for item in started] + [("dropped" if row.get("how") else "solved", row["title"]) for row in over]
            if started or over:
                self.book.told(started, "mail", self.now)
                self.book.told_the_end(over, "mail", self.now)
            self.book.clean(["mail"], self.now)
        heard, self.heard = self.heard, []
        return heard


class Alarms(unittest.TestCase):
    def test_it_is_told_after_the_time_that_somebody_chose(self):
        night = Night(self, service(), service("wiki", minutes=10, urgent=False))
        self.assertEqual(night.look(3), [])
        self.assertEqual(night.look(2, portal="silent"), [])
        self.assertEqual(night.look(3), [("urgent", "portal 서비스 이상")])
        self.assertEqual(night.look(5, portal=""), [("solved", "portal 서비스 이상")])
        self.assertEqual(night.look(9, wiki="refused"), [])
        self.assertEqual(night.look(3), [("later", "wiki 서비스 이상")])

    def test_when_nobody_can_look_everything_stays_as_it_was(self):
        night = Night(self, service())
        night.look(5, portal="silent")
        self.assertEqual(night.look(20, portal=None), [])
        self.assertEqual(night.services.rows(night.now)[0]["state"], "new")
        self.assertEqual([row["title"] for row in night.book.open_problems()], ["portal 서비스 이상"])
        self.assertEqual(night.look(5, portal=""), [("solved", "portal 서비스 이상")])

    def test_one_message_when_nothing_can_be_reached(self):
        night = Night(self, service(), service("wiki", urgent=False), service("here", address="http://here/"))
        night.look(2, here={"why": "", "own": True})
        self.assertEqual(night.look(6, portal="silent", wiki="name"), [("urgent", "지켜보는 서비스가 모두 응답하지 않음")])
        # One comes back. Now it was not the network, and people have to know what is still away.
        self.assertEqual(sorted(night.look(6, portal="")), [("later", "wiki 서비스 이상"), ("solved", "지켜보는 서비스가 모두 응답하지 않음")])

    def test_two_services_of_one_server_are_not_everything(self):
        night = Night(self, service(address="http://one/"), service("wiki", address="http://one/wiki"))
        self.assertEqual(len(night.look(6, portal="silent", wiki="silent")), 2)
        # A server that refuses is there, so the network is as well.
        night = Night(self, service(), service("wiki"))
        self.assertEqual(sorted(night.look(6, portal="silent", wiki="refused")), [("urgent", "portal 서비스 이상"), ("urgent", "wiki 서비스 이상")])

    def test_two_names_of_one_server_are_not_everything(self):
        night = Night(self, service(), service("wiki"), service("mail"))
        there = {"why": "", "at": "192.0.2.7"}
        night.look(2, portal=there, wiki=there, mail=None)
        self.assertEqual(sorted(night.look(6, portal={"why": "silent", "at": "192.0.2.7"}, wiki="name")), [("urgent", "portal 서비스 이상"), ("urgent", "wiki 서비스 이상")])

    def test_one_that_was_away_for_long_does_not_hide_another_one(self):
        night = Night(self, service("old", urgent=False), service("wiki", minutes=60))
        self.assertEqual(night.look(300, old="silent"), [("later", "old 서비스 이상")])
        self.assertEqual(night.look(59, wiki="silent"), [])
        self.assertEqual([row["lost"] for row in night.services.rows(night.now)], [False, False])
        self.assertEqual(night.look(3), [("urgent", "wiki 서비스 이상")])
        # After a restart nobody knows any more when they went, but people were told of each.
        night.start()
        self.assertEqual(night.look(100), [])
        self.assertEqual([row["lost"] for row in night.services.rows(night.now)], [False, False])

    def test_everything_is_told_after_the_time_of_those_that_went(self):
        night = Night(self, service("old", minutes=1), service("wiki", minutes=5, urgent=False), service("mail", minutes=10))
        night.look(300, old="silent")
        self.assertEqual(night.look(4, wiki="silent", mail="silent"), [])
        self.assertEqual([(row["lost"], row["fell"]) for row in night.services.rows(night.now)], [(True, None), (True, 210), (True, 210)])
        begin = night.now - 210
        self.assertEqual(night.look(3), [("urgent", "지켜보는 서비스가 모두 응답하지 않음")])
        self.assertEqual([row["since"] for row in night.book.open_problems() if row["title"].startswith("지켜보는")], [begin])
        night.start()  # It is the same trouble after a restart, and also with one more on the list.
        night.rows = [*night.rows, service("more")]
        self.assertEqual(night.look(20, more="silent"), [])
        # One of them refuses. So the network is there again, and people hear what is still away.
        self.assertEqual(sorted(night.look(12, mail="refused")), [("later", "wiki 서비스 이상"), ("solved", "지켜보는 서비스가 모두 응답하지 않음"), ("urgent", "mail 서비스 이상"), ("urgent", "more 서비스 이상")])

    def test_one_that_is_left_of_everything(self):
        night = Night(self, service(), service("wiki"))
        night.look(2)
        self.assertEqual(night.look(6, portal="silent", wiki="silent"), [("urgent", "지켜보는 서비스가 모두 응답하지 않음")])
        night.rows = night.rows[:1]
        self.assertEqual(sorted(night.look(6)), [("dropped", "지켜보는 서비스가 모두 응답하지 않음"), ("urgent", "portal 서비스 이상")])

    def test_a_clock_that_is_put_right(self):
        night = Night(self, service())
        night.look(1, portal="silent")
        night.now += 2 * 3600
        self.assertEqual(night.look(1), [])
        self.assertEqual(night.services.rows(night.now)[0]["since"], night.now - 90)
        self.assertEqual(night.look(2), [("urgent", "portal 서비스 이상")])
        night.look(10, portal="")
        night.look(1, portal="silent")
        night.now -= 2 * 3600
        row, = night.services.rows(night.now)
        self.assertEqual((row["state"], row["since"]), ("bad", night.now - 30))
        night.ticks += 180
        self.assertEqual([one.since for one in services.judge(night.services.rows(night.now), [], night.now, str).bad], [night.now - 210])

    def test_what_is_taken_off_the_list_or_changed(self):
        night = Night(self, service(), service("wiki"))
        night.look(5, portal="refused", wiki="refused")
        night.rows = [service(name="portal", urgent=False)]
        self.assertEqual(sorted(night.look(5)), [("dropped", "portal 서비스 이상"), ("dropped", "wiki 서비스 이상"), ("later", "portal 서비스 이상")])
        night.rows = [service(name="portal", urgent=False, address="http://other/")]  # Another address is another service: it begins anew.
        self.assertEqual(night.look(2), [])
        night.rows = []
        self.assertEqual(night.look(5), [("dropped", "portal 서비스 이상")])

    def test_a_certificate_is_told_four_times_before_its_end_and_when_it_ended(self):
        night = Night(self, service())
        ends = NOW + 35 * DAY
        title, over, heard = "portal 서비스 인증서 기간이 곧 끝남", "portal 서비스 인증서 기간이 끝남", []
        for _half in range(37 * 2):
            night.now += DAY / 2 - 60
            heard += [(math.ceil((ends - night.now) / DAY), *one) for one in night.look(1, portal={"why": "", "ends": ends})]
        self.assertEqual(heard, [(30, "later", title), (14, "later", title), (7, "urgent", title), (1, "urgent", title), (0, "urgent", over)])
        self.assertEqual(night.look(5, portal={"why": "", "ends": ends + 90 * DAY}), [("solved", over)])

    def test_a_certificate_that_nobody_wants_to_hear_of(self):
        night = Night(self, service(certificate=False), service("wiki", address="https://wiki:8443/"))
        ends = {"why": "", "ends": NOW + 3 * DAY, "own": True}
        night.look(2, portal=ends, wiki=ends)
        self.assertEqual([row["title"] for row in night.book.open_problems()], ["wiki 서비스 인증서 기간이 곧 끝남"])
        # D-aquila looks after its own itself.
        found = services.judge(night.services.rows(night.now), [], night.now, str, own_port=8443)
        self.assertEqual(found.bad, [])


class Rounds(Servers):
    def test_a_service_is_asked_again_before_it_counts_as_away(self):
        answers = {"portal": ["silent", ""], "wiki": ["refused", "refused"], "well": [""]}
        asked = []

        def look(address, *_args, **_more):
            name = services.place_of(address).host
            asked.append(name)
            why = answers[name].pop(0)
            return {"why": why, "value": 80, "ms": None if why else 3.0, "ends": None, "own": False, "tried": False}

        whole = services.Services(lambda: [service(), service("wiki"), service("well")], wait=0)
        with mock.patch.object(services, "look", look):
            whole.round()
        self.assertEqual(sorted(asked), ["portal", "portal", "well", "wiki", "wiki"])
        self.assertEqual([(row["name"], row["state"]) for row in whole.rows(time.time())], [("portal", "ok"), ("wiki", "bad"), ("well", "ok")])

    def test_a_port_is_asked_for_its_certificate_now_and_then(self):
        """Its program may have been about to start the first time. But it writes every such question into its log."""
        port, tried, ticks = self.port(b"hello"), [], 0
        whole = services.Services(lambda: [service(address=f"127.0.0.1:{port}")], wait=0)
        whole.clock, real = lambda: ticks, services.look
        with mock.patch.object(services, "look", lambda *args, **more: (more["try_tls"] and tried.append(ticks // 60)) or real(*args, **more)):
            whole.round()
            for ticks in (60, 240, 300, 360, 1440, 1500, 1560):
                whole.round()
        self.assertEqual(tried, [0, 5, 25])
        row, known = service(address=f"127.0.0.1:{port}"), {"why": "", "value": None, "ms": 1.0, "ends": None, "at": "127.0.0.1", "own": True, "tried": True}
        for _ in range(20):
            whole.take(row, known, NOW)
        self.assertEqual(whole.known["portal"]["again"] - ticks, DAY)
        whole.take(row, {**known, "ends": NOW}, NOW)
        ticks = 1561
        with mock.patch.object(services, "look", lambda *_args, **more: tried.append(more["try_tls"]) or known):
            whole.round()
        self.assertEqual(tried[-1], True)

    def test_an_empty_list_asks_nobody(self):
        whole = services.Services(lambda: [], wait=0)
        whole.round()
        self.assertEqual(whole.rows(NOW), [])


if __name__ == "__main__":
    unittest.main()
