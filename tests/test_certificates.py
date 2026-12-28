"""Checks of the encrypted way in. The certificates are real ones and are made here with openssl, so they need Linux, but not root."""

from __future__ import annotations

import asyncio
import contextlib
import errno
import gc
import http.client
import os
import shutil
import socket
import ssl
import stat
import tempfile
import threading
import time
import unittest
import warnings
from pathlib import Path
from unittest import mock

import uvicorn
from websockets.sync.client import connect

from backend import certificates, language, serve
from backend.certificates import DAY, Door, blocks, make, names_of_server, wanted
from backend.request_origin import OnlyEncrypted


HERE = ["localhost", "127.0.0.1", "node01", "10.0.0.5"]
LONG = 6_000_000


def free_port() -> int:
    with socket.socket() as one:
        one.bind(("127.0.0.1", 0))
        return one.getsockname()[1]


@unittest.skipUnless(shutil.which("openssl") and os.name == "posix", "needs openssl")
class Certificates(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.place = Path(folder.name)
        self.names = list(HERE)
        for patch in (mock.patch.object(certificates, "names_of_server", side_effect=lambda more=(): [*self.names, *more]), mock.patch.object(certificates.accounts, "host_root", return_value="")):
            patch.start()
            self.addCleanup(patch.stop)

    def start(self, folder: str = "tls", **settings: str) -> Door:
        """D-aquila starts with these settings."""
        door = Door(folder=self.place / folder)
        port = settings.pop("port", None) or str(free_port())
        with mock.patch.object(certificates, "log") as self.log:
            door.prepare({"D_AQUILA_TLS_PORT": port, **{f"D_AQUILA_{name}": value for name, value in settings.items()}}, "127.0.0.1")
        if door.listener:
            self.addCleanup(door.listener.close)
        return door

    def theirs(self, days: float = 365, begins: float = -1, name: str = "theirs") -> dict[str, str]:
        """The two files that a customer got from somewhere."""
        now = time.time()
        text = make("authority", name, now + begins * DAY, now + days * DAY)
        paths = {"TLS_CERT": self.place / f"{name}.crt", "TLS_KEY": self.place / f"{name}.key"}
        paths["TLS_CERT"].write_text(blocks(text, "CERTIFICATE")[0])
        paths["TLS_KEY"].write_text(blocks(text, "PRIVATE KEY")[0])
        return {key: str(path) for key, path in paths.items()}


class OwnAuthority(Certificates):
    def test_a_first_start_makes_everything(self):
        door = self.start(TLS="self")
        self.assertEqual((door.on, door.kind, door.trouble), (True, "self", ""))
        self.assertEqual(door.current.names, frozenset(HERE))
        self.assertTrue(820 < door.current.days_left(time.time()) <= 825)
        self.assertLess(door.current.until - door.current.begins, 825.5 * DAY)
        self.assertLess(door.current.begins, time.time() - DAY / 2)  # A PC whose clock is behind takes it as well.
        self.assertTrue(3640 < door.authority.days_left(time.time()) <= 3650)
        self.assertEqual({path.name: stat.S_IMODE(path.stat().st_mode) for path in (self.place / "tls").iterdir()}, {"authority.pem": 0o600, "server.pem": 0o600})
        self.assertEqual(stat.S_IMODE((self.place / "tls").stat().st_mode), 0o700)

    def test_what_people_download_has_no_key(self):
        door = self.start(TLS="self")
        text = door.authority_file()
        self.assertEqual((text.count("BEGIN CERTIFICATE"), "PRIVATE" in text), (1, False))
        self.assertNotIn("PRIVATE", str(door.view()))
        context = ssl.create_default_context(cadata=text)
        self.assertEqual(len(context.get_ca_certs()), 1)

    def test_the_next_start_uses_what_is_there(self):
        first = self.start(TLS="self")
        with mock.patch.object(certificates, "make") as made:
            second = self.start(TLS="self")
        made.assert_not_called()
        self.assertEqual((first.current.text, first.authority.text), (second.current.text, second.authority.text))

    def test_a_new_address_gets_a_new_certificate_of_the_same_authority(self):
        first = self.start(TLS="self")
        self.names[-1] = "10.0.0.77"
        second = self.start(TLS="self")
        self.assertEqual((second.current.names, second.authority.text), (frozenset(self.names), first.authority.text))
        # An address that is gone for a moment is no reason for another one.
        self.names.pop()
        self.assertEqual(self.start(TLS="self").current.text, second.current.text)

    def test_one_that_ends_soon_is_replaced(self):
        first = self.start(TLS="self")
        now = time.time()
        for begins, until in ((-100, 59), (-100, -1), (30, 700)):
            text = make("server", "node01", now + begins * DAY, now + until * DAY, HERE, first.authority.text)
            (self.place / "tls" / "server.pem").write_text(text)
            second = self.start(TLS="self")
            self.assertNotEqual(second.current.text, text, until)
            self.assertGreater(second.current.days_left(now), 800)
            self.assertEqual(second.authority.text, first.authority.text)

    def test_a_program_that_cannot_be_started_for_a_moment(self):
        """A server that is short of memory. People made the authority known to their PCs, so it must not go."""
        first, run = self.start(TLS="self"), certificates.subprocess.run
        for wrong in (OSError(12, "Cannot allocate memory"), certificates.subprocess.TimeoutExpired("openssl", 30), mock.Mock(returncode=-9)):
            for time_ in range(3):  # Reading the authority, reading the certificate, comparing the two.
                todo = [None] * time_ + [wrong]

                def one_fails(*args, todo=todo, **more):
                    now = todo.pop(0) if todo else None
                    if isinstance(now, Exception):
                        raise now
                    return now or run(*args, **more)

                with mock.patch.object(certificates.subprocess, "run", one_fails), mock.patch.object(certificates.time, "sleep"):
                    door = self.start(TLS="self")
                self.assertEqual((todo, door.on, door.authority.text, door.current.text), ([], True, first.authority.text, first.current.text), (wrong, time_))
        with mock.patch.object(certificates.subprocess, "run", side_effect=OSError(12, "Cannot allocate memory")), mock.patch.object(certificates.time, "sleep"):
            door = self.start(TLS="self")
        self.assertEqual((door.on, door.trouble), (False, certificates.NOT_MADE))
        self.assertEqual(self.start(TLS="self").authority.text, first.authority.text)

    def test_files_that_somebody_damaged(self):
        for name, text in (("server.pem", "nothing"), ("server.pem", ""), ("authority.pem", "-----BEGIN CERTIFICATE-----\nAAAA\n-----END CERTIFICATE-----\n")):
            self.start(TLS="self")
            (self.place / "tls" / name).write_text(text)
            door = self.start(TLS="self")
            self.assertTrue(door.on, name)
            self.assertTrue(certificates.signed_by(door.current.text, door.authority.text), name)

    def test_a_clock_that_is_wrong_at_the_start_does_not_cost_the_authority(self):
        """People made it known to their PCs."""
        first = self.start(TLS="self")
        for days in (-20000, 20000):
            with mock.patch.object(certificates.time, "time", return_value=time.time() + days * DAY):
                door = self.start(TLS="self")
                self.assertEqual((door.on, door.authority.text), (True, first.authority.text), days)
            with mock.patch.object(certificates, "log"):
                door.renew()  # Now the clock is right.
            self.assertEqual(door.authority.text, first.authority.text)
            self.assertTrue(door.current.begins < time.time() < door.current.until - 800 * DAY)

    def test_where_nothing_can_be_written(self):
        (self.place / "file").write_text("no folder")
        door = self.start("file", TLS="self")
        self.assertTrue(door.on)
        self.assertIn("저장하지 못했습니다", door.trouble)
        door.renew()
        self.assertTrue(door.on)

    def test_without_the_program(self):
        with mock.patch.object(certificates.shutil, "which", return_value=None):
            door = self.start(TLS="self")
        self.assertEqual((door.on, door.trouble), (False, certificates.NO_PROGRAM))

    def test_a_port_that_somebody_else_has(self):
        with socket.socket() as other:
            other.bind(("127.0.0.1", 0))
            other.listen()
            door = self.start(TLS="self", port=str(other.getsockname()[1]))
        self.assertFalse(door.on)
        self.assertEqual(door.trouble, f"다른 프로그램이 {door.port} 포트를 쓰고 있습니다.")
        self.assertTrue(door.view()["taken"])
        # The installer looks for this line in the log.
        self.log.error.assert_called_once_with("HTTPS is off: %s", f"Another program uses port {door.port}.")

    def test_a_port_that_cannot_be_opened_for_another_reason(self):
        port = str(free_port())
        with mock.patch.object(certificates.socket.socket, "bind", side_effect=PermissionError(13, "Permission denied")):
            door = self.start(TLS="self", port=port)
        self.assertEqual((door.on, door.view()["taken"], door.trouble), (False, False, f"{door.port} 포트를 열 수 없습니다. (Permission denied)"))

    def test_an_address_that_is_not_there_yet(self):
        """The switch comes back later than the server. D-aquila must not go on without encryption then. Docker starts it again."""
        port = str(free_port())
        with mock.patch.object(certificates.socket.socket, "bind", side_effect=OSError(errno.EADDRNOTAVAIL, "Cannot assign requested address")):
            self.assertRaises(SystemExit, self.start, TLS="self", port=port)


class TheirOwn(Certificates):
    def why(self, **settings: str) -> str:
        door = self.start(**settings)
        self.assertFalse(door.on)
        self.assertNotRegex(language.say(door.trouble, "en"), "[가-힣]")
        return door.trouble

    def test_a_good_one_is_used_and_copied(self):
        files = self.theirs()
        door = self.start(**files)
        self.assertEqual((door.on, door.kind, door.trouble, door.authority_file()), (True, "own", "", ""))
        self.assertEqual(stat.S_IMODE((self.place / "tls" / "own.pem").stat().st_mode), 0o600)
        # Both in one file, as some programs write it.
        both = self.place / "both.pem"
        both.write_text(Path(files["TLS_CERT"]).read_text() + "\r\n" + Path(files["TLS_KEY"]).read_text())
        self.assertTrue(self.start("other", TLS_CERT=str(both)).on)

    def test_why_one_cannot_be_used(self):
        good, other = self.theirs(), self.theirs(name="other")
        self.assertIn("서로 맞지 않습니다", self.why(TLS_CERT=good["TLS_CERT"], TLS_KEY=other["TLS_KEY"]))
        self.assertIn("이미 끝난", self.why(**self.theirs(days=-0.5, name="old")))
        self.assertIn("아직 쓸 수 없는", self.why(**self.theirs(begins=3, name="soon")))
        self.assertIn("파일을 읽을 수 없습니다: /no/where", self.why(TLS_CERT="/no/where", TLS_KEY=good["TLS_KEY"]))
        self.assertIn("키 파일이 아닙니다", self.why(TLS_CERT=good["TLS_CERT"]))
        self.assertIn("인증서 파일이 아닙니다", self.why(TLS_CERT=good["TLS_KEY"], TLS_KEY=good["TLS_KEY"]))
        self.assertIn("전체 경로", self.why(TLS_CERT="theirs.crt", TLS_KEY=good["TLS_KEY"]))
        self.assertIn("적지 않았습니다", self.why(TLS_KEY=good["TLS_KEY"]))
        self.assertIn("적지 않았습니다", self.why(TLS="own"))
        self.assertIn("파일을 읽을 수 없습니다", self.why(TLS_CERT=str(self.place), TLS_KEY=good["TLS_KEY"]))
        locked = self.place / "locked.key"
        certificates.openssl("ec", "-in", good["TLS_KEY"], "-aes256", "-passout", "pass:x", "-out", str(locked))
        self.assertIn("비밀번호가 걸려", self.why(TLS_CERT=good["TLS_CERT"], TLS_KEY=str(locked)))
        broken = self.place / "broken.crt"
        broken.write_text("-----BEGIN CERTIFICATE-----\nAAAA\n-----END CERTIFICATE-----\n")
        self.assertIn("쓸 수 없습니다", self.why(TLS_CERT=str(broken), TLS_KEY=good["TLS_KEY"]))

    def test_the_copy_goes_on_when_the_files_are_wrong(self):
        files = self.theirs()
        first = self.start(**files)
        Path(files["TLS_KEY"]).write_text(Path(self.theirs(name="other")["TLS_KEY"]).read_text())
        door = self.start(**files)
        self.assertEqual((door.on, door.current.text), (True, first.current.text))
        self.assertIn("서로 맞지 않습니다", door.trouble)

    def test_a_new_one_is_taken_while_it_runs(self):
        files = self.theirs()
        door = self.start(**files)
        first, door.looked = door.current, time.monotonic() - 9999
        for name, path in self.theirs(name="later", days=700).items():
            Path(files[name]).write_text(Path(path).read_text())
        with mock.patch.object(certificates, "log"):
            door.look()
        self.assertNotEqual(door.current.text, first.text)
        self.assertGreater(door.current.days_left(time.time()), 690)

    def test_one_that_ended_goes_on_until_the_next_start(self):
        """A browser that warns is better than one that finds nobody."""
        files = self.theirs()
        door = self.start(**files)
        later = time.time() + 400 * DAY
        with mock.patch.object(certificates.time, "time", return_value=later), mock.patch.object(certificates, "log"):
            door.renew()
            self.assertTrue(door.on and door.current)
            self.assertEqual([problem.title for problem in door.judge(later).bad], ["D-aquila 인증서 기간이 끝남"])


class WhatIsWanted(unittest.TestCase):
    def test_the_settings(self):
        files = {"D_AQUILA_TLS_CERT": "/a", "D_AQUILA_TLS_KEY": "/b"}
        for settings, found in (
            ({}, ("", 0)), ({"D_AQUILA_TLS": " "}, ("", 0)), ({"D_AQUILA_TLS": "off", **files}, ("", 0)), ({"D_AQUILA_TLS": "Self"}, ("self", 8443)),
            (files, ("own", 8443)), ({"D_AQUILA_TLS": "self", **files}, ("own", 8443)), ({"D_AQUILA_TLS": "self", "D_AQUILA_TLS_PORT": "443"}, ("self", 443)),
            ({"D_AQUILA_TLS_PORT": "nonsense"}, ("", 0)),
        ):
            self.assertEqual(wanted(settings), found, settings)
        for settings in ({"D_AQUILA_TLS": "maybe"}, {"D_AQUILA_TLS": "self", "D_AQUILA_TLS_PORT": "8000"}, {"D_AQUILA_TLS": "self", "D_AQUILA_TLS_PORT": "70000"}):
            self.assertRaises(SystemExit, wanted, settings)

    def test_the_names_of_this_server(self):
        row = lambda address, family=socket.AF_INET: mock.Mock(address=address, family=family)  # noqa: E731
        cards = {"lo": [row("127.0.0.1")], "eno1": [row("10.0.0.5"), row("2001:DB8::5", socket.AF_INET6), row("fe80::1%eno1", socket.AF_INET6), row("aa:bb:cc", 17)], "docker0": [row("172.17.0.1")], "veth1": [row("10.9.9.9")]}
        with mock.patch.object(certificates.psutil, "net_if_addrs", return_value=cards), mock.patch.object(certificates.socket, "gethostname", return_value="Node01.example.org"), \
                mock.patch.object(certificates.socket, "getfqdn", return_value="node01.example.org"):
            found = names_of_server(["hpc.example.org", "", "no name\n[ca]", "a/CN=b", "192.0.2.9"])
        self.assertEqual(found, ["localhost", "127.0.0.1", "::1", "node01.example.org", "node01", "hpc.example.org", "192.0.2.9", "10.0.0.5", "2001:db8::5"])

    def test_an_address_that_changes_every_day_is_left_out(self):
        """Or there would be a new certificate every day, and every browser would warn again."""
        row = lambda address: mock.Mock(address=address, family=socket.AF_INET6)  # noqa: E731
        with tempfile.TemporaryDirectory() as folder:
            known = Path(folder) / "if_inet6"
            known.write_text(
                "00000000000000000000000000000001 01 80 10 80       lo\n20010db8000000000000000000000005 02 40 00 00     eno1\n"
                "20010db800000000dc317e2b11aa9c04 02 40 00 01     eno1\n20010db8000000000a00200fffee0001 02 40 00 20     eno1\n")
            cards = {"eno1": [row("2001:db8::5"), row("2001:db8::dc31:7e2b:11aa:9c04"), row("2001:db8::a00:200f:ffee:1")]}
            with mock.patch.object(certificates, "IPV6", known), mock.patch.object(certificates.psutil, "net_if_addrs", return_value=cards):
                found = names_of_server()
            self.assertEqual([name for name in found if name.startswith("2001")], ["2001:db8::5", "2001:db8::a00:200f:ffee:1"])
            with mock.patch.object(certificates, "IPV6", known / "none"):
                self.assertEqual(certificates.passing_addresses(), set())


class WhatPeopleHear(unittest.TestCase):
    def judge(self, **values):
        door = Door(**values)
        found = door.judge(1000 * DAY)
        for problem in found.bad:
            self.assertNotRegex(language.say(problem.title + problem.detail, "ko"), "None")
            self.assertNotRegex(language.say(problem.detail, "en"), "[가-힣]")
        self.details = [problem.detail for problem in found.bad]
        return [(problem.key, problem.title) for problem in found.bad], found.good, found.gone

    def test_when(self):
        key = "aquila.trouble:certificate"

        def until(days):
            return certificates.Certificate("", ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER), 0, (1000 + days) * DAY, frozenset(), "")

        listener = mock.Mock()
        self.assertEqual(self.judge(), ([], set(), {key}))
        self.assertEqual(self.judge(kind="self", trouble=certificates.NO_PROGRAM), ([(key, "D-aquila 접속이 암호화되지 않음")], set(), set()))
        self.assertEqual(self.judge(kind="own", listener=listener, current=until(15)), ([], {key}, set()))
        self.assertEqual(self.judge(kind="own", listener=listener, current=until(13.5))[0], [(key, "D-aquila 인증서 기간이 곧 끝남")])
        self.assertIn("13일 뒤에 끝납니다.", self.details[0])
        self.assertEqual(self.judge(kind="own", listener=listener, current=until(0.8))[0], [(key, "D-aquila 인증서 기간이 곧 끝남")])
        self.assertIn("하루 안에 끝납니다.", self.details[0])
        self.assertEqual(self.judge(kind="own", listener=listener, current=until(-1), trouble="파일을 읽을 수 없습니다: /a (No such file or directory)")[0], [(key, "D-aquila 인증서 기간이 끝남")])


class TheOldPort(unittest.TestCase):
    """Who comes without encryption is shown the way, and nothing else happens there."""

    def ask(self, path="/", method="GET", port=8443, asked=b"", scheme="http", kind="http", client="10.0.0.9", server=("10.0.0.5", 8000), **headers):
        told = []

        async def app(scope, receive, send):
            told.append("inside")

        async def send(message):
            told.append(message)

        lines = [(name.replace("_", "-").encode(), value.encode()) for name, value in {"host": "node01:8000", **headers}.items()]
        scope = {"type": kind, "scheme": scheme, "path": path, "raw_path": path.encode(), "method": method, "query_string": asked, "headers": lines, "client": (client, 50000), "server": server}
        asyncio.run(OnlyEncrypted(app, port)(scope, None, send))
        if told == ["inside"]:
            return "inside"
        if kind == "websocket":
            return told[0]["type"]
        return told[0]["status"], {name.decode(): value.decode() for name, value in told[0]["headers"]}

    def test_a_page_is_sent_to_the_same_page(self):
        def there(*args, **more):
            status, headers = self.ask(*args, **more)
            self.assertEqual(status, 307)
            return headers["location"]

        self.assertEqual(there(), "https://node01:8443/")
        self.assertEqual(there(port=443), "https://node01/")
        self.assertEqual(there("/api/nodes", asked=b"a=1&b=%20"), "https://node01:8443/api/nodes?a=1&b=%20")
        self.assertEqual(there("/api/nodes", method="HEAD"), "https://node01:8443/api/nodes")
        for host, name in (("[2001:db8::5]:8000", "[2001:db8::5]"), ("10.0.0.5", "10.0.0.5"), ("hpc.example.org:80", "hpc.example.org"), ("evil.example.org/x?", "10.0.0.5"), ("", "10.0.0.5"), ("a@b", "10.0.0.5")):
            self.assertEqual(there(host=host), f"https://{name}:8443/", host)
        self.assertEqual(there("//evil.example.org/%0d%0a"), "https://node01:8443//evil.example.org/%0d%0a")

    def test_a_password_is_not_taken(self):
        status, headers = self.ask("/api/auth/login", method="POST")
        self.assertEqual((status, headers["connection"]), (403, "close"))
        self.assertEqual(self.ask("/api/live", kind="websocket", scheme="ws"), "websocket.close")

    def test_what_goes_on_as_before(self):
        self.assertEqual([self.ask("/api/health"), self.ask("/api/health", method="HEAD"), self.ask("/api/clusters/news", method="POST")], ["inside"] * 3)
        self.assertEqual([self.ask(path, method=method)[0] for method, path in (("GET", "/api/clusters/news"), ("POST", "/api/health"), ("POST", "/api/clusters/news\n"), ("POST", "/api/clusters/add"))], [307, 403, 403, 403])
        self.assertEqual((self.ask(scheme="https"), self.ask(scheme="wss", kind="websocket")), ("inside", "inside"))

    def test_a_tunnel_goes_on_as_before(self):
        """ssh -L 8000:127.0.0.1:8000. SSH encrypts by itself, and nothing at the other end answers at https://localhost:8443."""
        here = ("127.0.0.1", 8000)
        for host in ("localhost:8000", "127.0.0.1:9000", "[::1]:8000", "LOCALHOST"):
            self.assertEqual(self.ask("/api/auth/login", method="POST", client="127.0.0.1", server=here, host=host), "inside", host)
        self.assertEqual(self.ask(client="10.0.0.5", host="localhost:8000"), "inside")  # ssh -L 8000:10.0.0.5:8000
        self.assertEqual(self.ask(client="::1", server=("::1", 8000), host="localhost:8000", kind="websocket", scheme="ws"), "inside")
        # Whoever comes from another computer is on a network, whatever the browser asked for: a tunnel may end one server earlier.
        self.assertEqual(self.ask(client="10.0.0.9", host="localhost:8000")[0], 307)
        # A program of this server passes on what others ask. They came to another name.
        for host in ("node01", "10.0.0.5:9000", "localhost.example.org", "127.0.0.1.example.org", "evil@localhost", ""):
            self.assertEqual(self.ask(client="127.0.0.1", server=here, host=host)[0], 307, host)
        self.assertEqual(self.ask(client="127.0.0.1", server=("127.0.0.1", 8443), host="localhost:8443")[1]["location"], "https://localhost:8443/")
        self.assertEqual(self.ask(client="", server=("", 8000), host="localhost:8000")[0], 307)

    def test_the_session_of_a_tunnel(self):
        """A browser keeps "__Host-" and "Secure" only for an encrypted address. Safari does not even make an exception for localhost."""
        told = []

        async def app(scope, receive, send):
            told.append([value for name, value in scope["headers"] if name == b"cookie"])
            session = b"__Host-d_aquila_session=new; HttpOnly; Max-Age=3600; Path=/; SameSite=lax; Secure"
            await send({"type": "http.response.start", "status": 200, "headers": [(b"set-cookie", session), (b"set-cookie", b"other=__Host-d_aquila_session=1; Secure"), (b"x-kept", b"Secure")]})
            await send({"type": "http.response.body", "body": b"; Secure"})

        async def send(message):
            told.append(message)

        cookies = [b"d_aquila_language=ko; d_aquila_session=mine;__Host-d_aquila_session=of-another-day", b"a=d_aquila_session=2"]
        scope = {"type": "http", "scheme": "http", "path": "/", "method": "GET", "headers": [(b"host", b"localhost:8000"), *((b"cookie", value) for value in cookies)], "client": ("127.0.0.1", 50000), "server": ("127.0.0.1", 8000)}
        asyncio.run(OnlyEncrypted(app, 8443)(scope, None, send))
        self.assertEqual(told[0], [b"d_aquila_language=ko; __Host-d_aquila_session=mine", b"a=d_aquila_session=2"])
        self.assertEqual(told[1]["headers"], [(b"set-cookie", b"d_aquila_session=new; HttpOnly; Max-Age=3600; Path=/; SameSite=lax"), (b"set-cookie", b"other=__Host-d_aquila_session=1; Secure"), (b"x-kept", b"Secure")])
        self.assertEqual(told[2]["body"], b"; Secure")

    def test_a_page_that_stayed_open_loads_itself_again(self):
        status, headers = self.ask("/api/nodes", cookie="d_aquila_language=ko; d_aquila_session=x")
        self.assertEqual((status, headers["x-aquila-page"]), (401, "encrypted"))
        self.assertEqual(self.ask("/", cookie="d_aquila_session=x")[0], 307)


class BothDoors(Certificates):
    """The server itself, with a small program behind it."""

    async def program(self, scope, receive, send):
        if scope["type"] == "lifespan":
            for _ in range(2):
                await send({"type": f"{(await receive())['type']}.complete"})
        elif scope["type"] == "http":
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": bytes(LONG) if scope["path"] == "/long" else f"{scope['scheme']} {scope['path']}".encode()})
        elif scope["type"] == "websocket":
            await receive()
            for message in ({"type": "websocket.accept"}, {"type": "websocket.send", "text": f"{scope['scheme']} {scope['path']}"}, {"type": "websocket.close"}):
                await send(message)

    def ask(self, connection, path="/", method="GET", host="node01"):
        with contextlib.closing(connection):
            connection.request(method, path, headers={"Host": host})
            answer = connection.getresponse()
            return answer.status, answer.read().decode() or answer.headers["Location"]

    @contextlib.contextmanager
    def running(self, **more):
        """Both doors and the port of the usual one. At the end everything has to come to an end by itself."""
        door, plain, servers = self.start(TLS="self"), free_port(), []
        run = uvicorn.Server.run
        with mock.patch.object(serve, "TLS", door), mock.patch.object(uvicorn.Server, "run", lambda server, **more: (servers.append(server), run(server, **more))):
            thread = threading.Thread(target=serve.run, args=(self.program, plain), kwargs={"log_level": "critical", **more}, daemon=True)
            thread.start()
            until = time.monotonic() + 10
            while not (servers and servers[0].started) and time.monotonic() < until:
                time.sleep(0.05)
            time.sleep(0.2)
            try:
                yield door, plain
            finally:
                servers[0].should_exit = True
                thread.join(10)
            self.assertFalse(thread.is_alive())
            for port in (plain, door.port):
                self.assertRaises(OSError, socket.create_connection, ("127.0.0.1", port), 5)

    def test_whoever_forgets_the_s_is_shown_the_way(self):
        """Somebody types "10.0.0.5:8443", and the browser asks without encryption. With both kinds of event loop, because a server may have either."""
        for loop in ("asyncio", "auto"):
            with self.subTest(loop=loop), self.running(loop=loop) as (door, _plain):
                trusting = ssl.create_default_context(cadata=door.authority_file())
                secure = lambda: http.client.HTTPSConnection("127.0.0.1", door.port, context=trusting, timeout=5)  # noqa: E731, B023
                forgot = lambda: http.client.HTTPConnection("127.0.0.1", door.port, timeout=5)  # noqa: E731, B023
                self.assertEqual(self.ask(forgot(), "/a?b=1"), (307, f"https://node01:{door.port}/a?b=1"))
                self.assertEqual(self.ask(forgot(), host=f"localhost:{door.port}"), (307, f"https://localhost:{door.port}/"))
                self.assertEqual(self.ask(forgot(), "/api/health"), (200, "http /api/health"))
                self.assertEqual(self.ask(forgot(), "/api/auth/login", "POST")[0], 403)
                self.assertEqual(self.ask(secure(), "/a"), (200, "https /a"))
                with connect(f"wss://127.0.0.1:{door.port}/live", ssl=trusting) as way:  # As the terminals of Jupyter.
                    self.assertEqual(way.recv(), "wss /live")

    def test_whoever_says_nothing_keeps_nobody_out(self):
        for loop in ("asyncio", "auto"):
            with self.subTest(loop=loop), mock.patch.object(serve.Porch, "PATIENCE", 1.5), self.running(loop=loop) as (door, _plain):
                trusting = ssl.create_default_context(cadata=door.authority_file())
                arrive = lambda: socket.create_connection(("127.0.0.1", door.port), 5)  # noqa: E731, B023
                silent = [arrive() for _ in range(40)]
                for said in (b"", b"\x16", b"\x00\x01\x02", b"nonsense\r\n\r\n"):  # They hang up, or never get to the end.
                    with contextlib.closing(arrive()) as way:
                        way.sendall(said)
                for _ in range(20):
                    self.assertEqual(self.ask(http.client.HTTPSConnection("127.0.0.1", door.port, context=trusting, timeout=5), "/a"), (200, "https /a"))
                for way in silent:  # After a while they are sent away.
                    with contextlib.closing(way):
                        self.assertEqual(way.recv(1), b"")
                last = arrive()  # And one that is still there when D-aquila stops.
            with contextlib.closing(last), contextlib.suppress(OSError):
                self.assertEqual(last.recv(1), b"")

    def test_a_sleeping_laptop_does_not_hold_up_the_end(self):
        """Its connection is still open, and nobody there answers any more. Docker waits ten seconds for D-aquila and then kills it."""
        self.enterContext(warnings.catch_warnings(action="ignore", category=ResourceWarning))  # The connection is left behind on purpose.
        for loop in ("asyncio", "auto"):
            with self.subTest(loop=loop):
                with self.running(loop=loop) as (door, _plain):
                    trusting = ssl.create_default_context(cadata=door.authority_file())
                    way = trusting.wrap_socket(socket.create_connection(("127.0.0.1", door.port), 5), server_hostname="localhost")
                    way.sendall(b"GET /a HTTP/1.1\r\nHost: node01\r\n\r\n")
                    self.assertIn(b"200", way.recv(100))
                    end = time.monotonic()
                self.assertLess(time.monotonic() - end, 8)
                way.close()
        gc.collect()

    def test_a_slow_line_gets_the_end_as_well(self):
        """The server is done with the answer long before the other side has it."""
        for loop in ("asyncio", "auto"):
            with self.subTest(loop=loop), self.running(loop=loop) as (door, _plain):
                trusting = ssl.create_default_context(cadata=door.authority_file())
                with socket.socket() as line:
                    line.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
                    line.settimeout(20)
                    line.connect(("127.0.0.1", door.port))
                    with trusting.wrap_socket(line, server_hostname="localhost") as way:
                        way.sendall(b"GET /long HTTP/1.1\r\nHost: node01\r\nConnection: close\r\n\r\n")
                        time.sleep(4)
                        size = 0
                        while piece := way.recv(1 << 16):
                            size += len(piece)
                self.assertGreater(size, LONG)

    def test_there_is_room_for_many_pages(self):
        import resource

        none = resource.RLIM_INFINITY
        for limits, set_to in (((1024, 1048576), (4096, 1048576)), ((1024, none), (4096, none)), ((1024, 2048), (2048, 2048)), ((1048576, 1048576), None), ((none, none), None)):
            with mock.patch.object(resource, "getrlimit", return_value=limits), mock.patch.object(resource, "setrlimit") as changed:
                serve.make_room()
            self.assertEqual([call.args for call in changed.call_args_list], [(resource.RLIMIT_NOFILE, set_to)] if set_to else [], limits)

    def test_somebody_who_is_let_in_while_it_closes(self):
        """uvicorn waits until everybody inside has left. uvloop does not tell such a one that the connection is gone."""
        inside = set()

        class Visitor(asyncio.Protocol):
            connections = inside
            porch, speaks = serve.Porch(), lambda _self: None

            def connection_made(self, _way):
                inside.add(self)

        async def let_in(visitor, connection, **_more):
            visitor().connection_made(None)
            connection.close()
            await asyncio.Event().wait()

        async def closing():
            loop = asyncio.get_running_loop()
            with socket.create_server(("127.0.0.1", 0)) as listener, mock.patch.object(loop, "connect_accepted_socket", let_in):
                listener.setblocking(False)
                door = serve.Doorkeeper(listener, Visitor, lambda: None)
                with socket.create_connection(listener.getsockname()) as way:
                    way.sendall(b"GET")
                    async with asyncio.timeout(5):
                        while not inside:
                            await asyncio.sleep(0.02)
                    door.close()
                    await door.wait_closed()

        asyncio.run(closing())
        self.assertEqual(inside, set())

    def test_from_the_first_question_to_the_last(self):
        with self.running() as (door, plain):
            trusting = ssl.create_default_context(cadata=door.authority_file())
            secure = lambda context=trusting, name="localhost": http.client.HTTPSConnection(name, door.port, context=context, timeout=5)  # noqa: E731
            self.assertEqual(self.ask(secure(), "/a"), (200, "https /a"))
            self.assertEqual(self.ask(secure(name="127.0.0.1")), (200, "https /"))
            self.assertRaises(ssl.SSLCertVerificationError, self.ask, secure(ssl.create_default_context()))
            old = ssl.create_default_context(cadata=door.authority_file())
            with self.assertWarns(DeprecationWarning):
                old.minimum_version, old.maximum_version = ssl.TLSVersion.TLSv1, ssl.TLSVersion.TLSv1_1
            self.assertRaises((ssl.SSLError, OSError), self.ask, secure(old))
            usual = lambda: http.client.HTTPConnection("127.0.0.1", plain, timeout=5)  # noqa: E731
            self.assertEqual(self.ask(usual(), "/a?b=1"), (307, f"https://node01:{door.port}/a?b=1"))
            self.assertEqual(self.ask(usual(), "/api/health"), (200, "http /api/health"))
            self.assertEqual(self.ask(usual(), "/api/auth/login", "POST")[0], 403)
            self.assertEqual(self.ask(usual(), "/api/auth/login", "POST", host=f"localhost:{plain}"), (200, "http /api/auth/login"))  # Through a tunnel.
            # The server gets another address. The next connection has the new certificate already.
            def opened_as(name):
                with socket.create_connection(("127.0.0.1", door.port), 5) as way, trusting.wrap_socket(way, server_hostname=name):
                    return True

            self.names.append("10.0.0.77")
            self.assertRaises(ssl.SSLCertVerificationError, opened_as, "10.0.0.77")
            stayed = secure()
            stayed.request("GET", "/a")
            self.assertEqual(stayed.getresponse().read(), b"https /a")
            trusting.maximum_version = ssl.TLSVersion.TLSv1_2  # The newer one goes on in the same way, but one cannot look at it from here.

            def goes_on(session):
                with socket.create_connection(("127.0.0.1", door.port), 5) as way, trusting.wrap_socket(way, server_hostname="localhost", session=session) as secret:
                    return secret.session_reused, secret.session

            session = goes_on(None)[1]
            self.assertTrue(goes_on(session)[0])
            began, door.looked = time.monotonic(), -9999
            with mock.patch.object(certificates, "log"):
                door.look()
            self.assertTrue(opened_as("10.0.0.77"))
            # Whoever does not know the new certificate would see half a page, as long as a part of it still comes with the one before.
            self.assertEqual(stayed.sock.recv(1), b"")
            self.assertLess(time.monotonic() - began, 4)  # It would be closed after 5 seconds in any case.
            stayed.close()
            self.assertFalse(goes_on(session)[0])


if __name__ == "__main__":
    unittest.main()
