"""Checks of the answers that are sent in a short form."""

from __future__ import annotations

import asyncio
import gzip
import threading
import unittest
from pathlib import Path
from unittest import mock

import anyio
from fastapi.testclient import TestClient

from backend import d_aquila, shorter


ROOT = Path(__file__).resolve().parents[1]
LONG = b'{"nodes": [' + b", ".join(b'{"name": "node%03d", "state": "IDLE"}' % number for number in range(300)) + b"]}"
JSON = [(b"content-type", b"application/json"), (b"content-length", str(len(LONG)).encode())]


def ask(program, method: str = "GET", path: str = "/api/nodes", accept: bytes = b"gzip, deflate, br", kind: str = "http", packer: shorter.Shorter | None = None) -> list[dict]:
    """What arrives at the browser, message by message."""
    sent: list[dict] = []

    async def send(message):
        sent.append(message)

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    packer = packer or shorter.Shorter(program)
    asyncio.run(packer({"type": kind, "method": method, "path": path, "headers": [(b"accept-encoding", accept)] if accept else []}, receive, send))
    return sent


def answers(body: bytes = LONG, headers=None, status: int = 200, parts: int = 1):
    async def program(scope, receive, send):
        await send({"type": "http.response.start", "status": status, "headers": JSON if headers is None else headers})
        size = len(body) // parts + 1
        for number in range(parts):
            await send({"type": "http.response.body", "body": body[number * size:(number + 1) * size], "more_body": number < parts - 1})
    return program


class ShorterTests(unittest.TestCase):
    def test_a_long_list_is_sent_short(self):
        for parts in (1, 7):
            start, body = ask(answers(parts=parts))
            headers = dict(start["headers"])
            self.assertEqual((headers[b"content-encoding"], headers[b"vary"], headers[b"content-length"]), (b"gzip", b"Accept-Encoding", str(len(body["body"])).encode()))
            self.assertEqual(gzip.decompress(body["body"]), LONG)
            self.assertLess(len(body["body"]) * 8, len(LONG))

    def test_what_stays_as_it_is(self):
        def with_header(name: bytes, value: bytes):
            return answers(headers=[*JSON, (name, value)])

        as_it_is = {
            "no gzip": (answers(), {"accept": b""}), "gzip refused": (answers(), {"accept": b"br, gzip;q=0"}), "HEAD": (answers(b""), {"method": "HEAD"}), "POST": (answers(), {"method": "POST"}),
            "sign-in": (answers(), {"path": "/api/auth/me"}), "notebook": (answers(), {"path": "/jupyter/user/lab"}), "cookie": (with_header(b"set-cookie", b"a=b"), {}), "a part": (answers(status=206), {}),
            "file of somebody": (with_header(b"content-disposition", b"attachment"), {}), "short already": (with_header(b"content-encoding", b"br"), {}), "error": (answers(status=500), {}),
            "picture": (answers(headers=[(b"content-type", b"image/png"), JSON[1]]), {}), "stream": (answers(headers=JSON[:1], parts=3), {}), "tiny": (answers(b"{}", headers=[JSON[0], (b"content-length", b"2")]), {}),
            "strange length": (answers(headers=[JSON[0], (b"content-length", b"-5")]), {}),
        }
        for name, (program, how) in as_it_is.items():
            with self.subTest(name):
                plain: list[dict] = []

                async def keep(message, plain=plain):
                    plain.append(message)

                asyncio.run(program({}, None, keep))
                self.assertEqual(ask(program, **how), plain)

    def test_a_websocket_is_left_alone(self):
        async def program(scope, receive, send):
            await send({"type": "websocket.accept"})
        self.assertEqual(ask(program, kind="websocket"), [{"type": "websocket.accept"}])

    def test_the_server_goes_on_while_a_long_answer_gets_short(self):
        where = []
        real = gzip.compress
        with mock.patch.object(shorter.gzip, "compress", lambda *args, **more: where.append(threading.current_thread()) or real(*args, **more)):
            ask(answers(LONG * 4, headers=[JSON[0], (b"content-length", str(len(LONG) * 4).encode())]))
        self.assertEqual([thread is threading.main_thread() for thread in where], [False])

    def test_a_file_of_the_page_gets_short_once(self):
        program = answers(headers=[*JSON, (b"etag", b'"one"')])
        packer, calls, real = shorter.Shorter(program), [], gzip.compress
        with mock.patch.object(shorter.gzip, "compress", lambda *args, **more: calls.append(1) or real(*args, **more)):
            first, second = (ask(program, path="/app.js", packer=packer) for _ in range(2))
        self.assertEqual((first, len(calls)), (second, 1))
        self.assertEqual(dict(first[0]["headers"])[b"etag"], b'W/"one"')

    def test_less_than_was_announced_is_kept_for_nobody(self):
        headers = [*JSON, (b"etag", b'"one"')]
        packer = shorter.Shorter(answers(LONG[:700], headers=headers, parts=2))
        self.assertEqual(ask(None, path="/app.js", packer=packer), [{"type": "http.response.start", "status": 200, "headers": headers}, {"type": "http.response.body", "body": LONG[:700]}])
        packer.app = answers(headers=headers)
        self.assertEqual(gzip.decompress(ask(None, path="/app.js", packer=packer)[1]["body"]), LONG)

    def test_an_answer_that_breaks_off_is_no_whole_one(self):
        async def program(scope, receive, send):
            await send({"type": "http.response.start", "status": 200, "headers": JSON})
            raise RuntimeError("the list broke")
        with self.assertRaises(RuntimeError):
            ask(program)

    def test_a_browser_that_goes_away_spoils_the_page_for_nobody(self):
        """Somebody presses F5 while the page loads, or a phone loses its connection. What was read until then is no whole file."""
        client = TestClient(d_aquila.app)
        layer = client.get("/api/health") and d_aquila.app.middleware_stack
        while not isinstance(layer, shorter.Shorter):
            layer = layer.app
        for path in ("/english.js", "/dashboards.js", "/names.js", "/styles.css", "/"):
            for reads in range(3):  # how much of it was on its way when nobody was there any more
                with self.subTest(path, reads=reads):
                    layer._files.clear()
                    asyncio.run(self.go_away(path, reads))
                    self.assertEqual(client.get(path).content, client.get(path, headers={"Accept-Encoding": "identity"}).content)

    @staticmethod
    async def go_away(path: str, reads: int) -> None:
        gone, left, read = asyncio.Event(), [reads], anyio.AsyncFile.read

        async def slow_read(file, size=-1):
            left[0] -= 1
            if left[0] < 0:
                gone.set()
                await asyncio.sleep(0.05)
            return await read(file, size)

        async def receive():
            await gone.wait()
            return {"type": "http.disconnect"}

        async def send(_message):
            return None

        scope = {
            "type": "http", "asgi": {"version": "3.0", "spec_version": "2.3"}, "http_version": "1.1", "method": "GET", "scheme": "http", "path": path, "raw_path": path.encode(), "query_string": b"",
            "root_path": "", "headers": [(b"host", b"testserver"), (b"accept-encoding", b"gzip")], "client": ("127.0.0.1", 50000), "server": ("testserver", 80),
        }
        with mock.patch.object(anyio.AsyncFile, "read", slow_read):
            await asyncio.wait_for(d_aquila.app(scope, receive, send), 10)

    def test_the_page_itself(self):
        client = TestClient(d_aquila.app)
        for path in ("/", "/app.js", "/styles.css", "/english.js", "/vendor/three/three.core.min.js"):
            answer = client.get(path)
            self.assertEqual((answer.status_code, answer.headers.get("content-encoding")), (200, "gzip"), path)
        self.assertEqual(client.get("/app.js").text, (ROOT / "app.js").read_text(encoding="utf-8"))
        self.assertEqual(client.get("/app.js", headers={"Accept-Encoding": "identity"}).content, (ROOT / "app.js").read_bytes())
        self.assertNotIn("content-encoding", client.get("/api/auth/me").headers)
        self.assertNotIn("content-encoding", client.head("/app.js").headers)
        # A browser that has the file already is told so.
        mark = client.get("/vendor/three/three.core.min.js").headers["etag"]
        self.assertEqual(client.get("/vendor/three/three.core.min.js", headers={"If-None-Match": mark}).status_code, 304)


if __name__ == "__main__":
    unittest.main()
