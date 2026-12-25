"""Checks of which pages may act for the person who is logged in."""

import asyncio
import os
import socket
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend import request_origin  # noqa: E402
from backend.request_origin import same_origin  # noqa: E402


class OriginTests(unittest.TestCase):
    def test_own_pages(self):
        for headers in (
            {"host": "hpc.example.com"},
            {"host": "hpc.example.com:8000", "origin": "http://hpc.example.com:8000"},
            {"host": "HPC.example.com", "origin": "https://hpc.example.com"},
            {"host": "[2001:db8::1]:8000", "origin": "http://[2001:db8::1]:8000"},
            {"host": "127.0.0.1:8000", "x-forwarded-host": "hpc.example.com", "origin": "https://hpc.example.com"},
            {"host": "127.0.0.1:8000", "sec-fetch-site": "same-origin", "origin": "https://hpc.example.com"},
            {"host": "hpc.example.com", "sec-fetch-site": "none"},
        ):
            self.assertTrue(same_origin(headers), headers)

    def test_other_pages(self):
        for origin in ("http://hpc.example.com:9999", "http://hpc.example.com", "https://evil.example.com", "null", "http://hpc.example.com:8000.evil.com"):
            self.assertFalse(same_origin({"host": "hpc.example.com:8000", "origin": origin}), origin)

    def test_the_browser_has_the_last_word(self):
        for site in ("same-site", "cross-site"):
            self.assertFalse(same_origin({"host": "hpc.example.com", "origin": "https://hpc.example.com", "sec-fetch-site": site}))


class BodyTests(unittest.TestCase):
    """Nobody may fill the memory of the server with one long question."""

    def ask(self, pieces, path="/login", headers=()):
        """What the program got, and what was answered. "taken" is how many pieces left the network."""
        got, told, self.taken = [], [], 0

        async def app(scope, receive, send):
            while True:
                message = await receive()
                if message["type"] == "http.disconnect":
                    got.append("gone")
                    break
                got.append(message["body"])
                if not message["more_body"]:
                    break
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": b"fine"})

        async def receive():
            self.taken += 1
            return {"type": "http.request", "body": pieces[self.taken - 1], "more_body": self.taken < len(pieces)}

        async def send(message):
            told.append(message)

        door = request_origin.ShortBodies(app, lambda place: None if place == "/files" else 10)
        asyncio.run(door({"type": "http", "path": path, "headers": list(headers)}, receive, send))
        return got, [message["status"] for message in told if "status" in message]

    def test_a_short_one_passes(self):
        self.assertEqual(self.ask([b"12345", b"67890"]), ([b"12345", b"67890"], [200]))

    def test_a_long_one_is_refused_before_it_is_read(self):
        self.assertEqual(self.ask([b"x"] * 99, headers=[(b"content-length", b"11")]), ([], [413]))
        self.assertEqual(self.taken, 0)
        self.assertEqual(self.ask([b"x"], headers=[(b"content-length", b"9" * 5000)]), ([], [413]))

    def test_one_that_does_not_say_how_long_it_is(self):
        self.assertEqual(self.ask([b"123456"] * 99), ([b"123456", "gone"], [413]))
        self.assertEqual(self.taken, 2)

    def test_where_somebody_else_counts(self):
        self.assertEqual(self.ask([b"123456"] * 9, path="/files")[1], [200])


class KnownNames(unittest.TestCase):
    """Where nobody signs in, a page on the internet must not reach the server under a name of its own."""

    def test_whose_name_it_is(self):
        hosts = request_origin.KnownHosts(None, ["GPU-PC", "aquila.example.org", " ", ""])
        for said in ("localhost", "localhost:8000", "127.0.0.1:8000", "192.0.2.5", "192.0.2.5:8000", "[::1]:8000", "[2001:db8::1]", "gpu-pc:8000", "GPU-PC", "aquila.example.org:443", "aquila.example.org.", "demo.localhost:8010"):
            self.assertTrue(hosts.known(said), said)
        for said in ("evil.example.com", "evil.example.com:8000", "127.0.0.1.evil.example.com", "localhost.evil.example.com", "", "192.0.2.5.example.com:8000", "gpu-pc.evil.example.com", "xlocalhost"):
            self.assertFalse(hosts.known(said), said)

    def test_what_is_answered(self):
        async def app(scope, receive, send):
            await send({"type": "http.response.start", "status": 200, "headers": []})

        def ask(kind, *headers, path="/"):
            told = []

            async def send(message):
                told.append(message.get("status") or message["type"])

            asyncio.run(request_origin.KnownHosts(app, [], "/news")({"type": kind, "path": path, "headers": list(headers)}, None, send))
            return told[0]

        self.assertEqual([ask("http"), ask("http", (b"host", b"127.0.0.1:8000")), ask("http", (b"host", b"evil.example.com"))], [200, 200, 400])
        self.assertEqual(ask("http", (b"host", b"127.0.0.1"), (b"Host", b"evil.example.com")), 400)
        self.assertEqual(ask("websocket", (b"host", b"evil.example.com")), "websocket.close")
        self.assertEqual(ask("http", (b"host", b"center.example.org"), path="/news"), 200)


class ProxyTests(unittest.TestCase):
    """Everybody who may log in to the server can ask 127.0.0.1, and write into X-Forwarded-For what he likes."""

    TABLE = """  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode
   0: 00000000:1F40 00000000:0000 0A 00000000:00000000 00:00000000 00000000     0        0 11 1
   1: 0100007F:1F40 0100007F:9C40 01 00000000:00000000 00:00000000 00000000     0        0 12 1
   2: 0100007F:9C40 0100007F:1F90 01 00000000:00000000 00:00000000 00000000     0        0 13 1
   3: 0100007F:9C40 0100007F:1F40 {state} 00000000:00000000 00:00000000 00000000  {owner}        0 14 1
"""

    @unittest.skipUnless(sys.byteorder == "little", "the table of the test is written like that")
    def test_whose_connection_it_is(self):
        with tempfile.TemporaryDirectory() as folder:
            for owner, state, service in ((0, "01", True), (33, "01", True), (998, "01", True), (1000, "01", False), (150123, "01", False), (0, "06", False), (0, "04", False)):
                Path(folder, "tcp").write_text(self.TABLE.format(owner=owner, state=state))
                self.assertEqual(request_origin.is_a_service(0x9C40, ("127.0.0.1", 8000), folder), service, (owner, state))
            self.assertFalse(request_origin.is_a_service(0x9C41, ("127.0.0.1", 8000), folder))
            Path(folder, "tcp").unlink()
            self.assertFalse(request_origin.is_a_service(0x9C40, ("127.0.0.1", 8000), folder))
            row = "   0: 0000000000000000FFFF00000100007F:9C40 0000000000000000FFFF00000100007F:1F40 01 0:0 00:0 0 33 0 14 1\n"
            Path(folder, "tcp6").write_text(row)
            self.assertTrue(request_origin.is_a_service(0x9C40, ("127.0.0.1", 8000), folder))

    @unittest.skipUnless(os.path.exists("/proc/net/tcp"), "needs Linux")
    def test_a_real_connection(self):
        with socket.create_server(("127.0.0.1", 0)) as server, socket.create_connection(server.getsockname()) as client:
            there = server.accept()[0]
            self.addCleanup(there.close)
            self.assertEqual(request_origin.is_a_service(client.getsockname()[1], server.getsockname()), os.getuid() < 1000)

    def test_who_is_believed(self):
        seen = []

        async def app(scope, receive, send):
            seen.append(scope["client"][0])

        def ask(client, service, *names):
            scope = {"type": "http", "path": "/", "scheme": "http", "client": (client, 5), "server": ("127.0.0.1", 8000), "headers": [(name, b"203.0.113.9") for name in names]}
            with mock.patch.object(request_origin, "is_a_service", return_value=service) as asked:
                asyncio.run(request_origin.BehindAProxy(app)(scope, None, None))
            return seen.pop(), asked.call_count

        self.assertEqual(ask("127.0.0.1", True, b"x-forwarded-for"), ("203.0.113.9", 1))
        self.assertEqual(ask("127.0.0.1", False, b"x-forwarded-for"), ("127.0.0.1", 1))
        self.assertEqual(ask("127.0.0.1", True), ("127.0.0.1", 0))
        self.assertEqual(ask("10.0.0.7", True, b"x-forwarded-for"), ("10.0.0.7", 0))


if __name__ == "__main__":
    unittest.main()
