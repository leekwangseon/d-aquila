"""Checks of the two ports with all kinds of guests: those who say nothing or never get to the end, and honest ones with a slow line."""

from __future__ import annotations

import asyncio
import contextlib
import select
import socket
import ssl
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest import mock

import uvicorn

from backend import serve
from tests.test_certificates import LONG, Certificates, free_port


LOOPS = ("asyncio", "auto")  # A server may have either.
QUESTION = b"GET /hello HTTP/1.1\r\nHost: localhost:8000\r\n\r\n"  # From this computer and for this name nobody is sent to the other port.


async def program(scope, receive, send):
    """What stands behind the doors here."""
    if scope["type"] == "lifespan":
        for _ in range(2):
            await send({"type": f"{(await receive())['type']}.complete"})
    elif scope["type"] == "websocket":
        await receive()
        await send({"type": "websocket.accept"})
        while (message := await receive())["type"] == "websocket.receive":
            await send({"type": "websocket.send", "text": message["text"]})
    else:
        what, _, seconds = scope["path"][1:].partition("/")
        size, more = 0, what == "upload"
        while more:
            message = await receive()
            size, more = size + len(message["body"]), message["more_body"]
        if what == "wait":
            await asyncio.sleep(float(seconds))
        elif what == "block":
            time.sleep(float(seconds))
        body = bytes(LONG) if what == "long" else f"{what} {size}".encode()
        await send({"type": "http.response.start", "status": 200, "headers": [(b"content-length", str(len(body)).encode())]})
        await send({"type": "http.response.body", "body": body})


class Guest:
    """Somebody who connects and says what we like, when we like."""

    def __init__(self, port: int, trusting: ssl.SSLContext | None = None, room: int = 0) -> None:
        line = socket.socket()
        if room:
            line.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, room)
        line.settimeout(20)
        line.connect(("127.0.0.1", port))
        self.ends = select.poll()
        self.ends.register(line, select.POLLRDHUP | select.POLLHUP | select.POLLERR)
        self.way, self.came = line, b""
        if trusting:
            self.encrypt(trusting)

    def encrypt(self, trusting: ssl.SSLContext) -> None:
        self.way = trusting.wrap_socket(self.way, server_hostname="localhost")

    def says(self, *pieces: bytes, pause: float = 0) -> None:
        for piece in pieces:
            self.way.sendall(piece)
            time.sleep(pause)

    def until(self, enough) -> bytes:
        while not (size := enough(self.came)):
            piece = self.way.recv(1 << 16)
            if not piece:
                raise ConnectionError("The connection ended before the answer did.")
            self.came += piece
        piece, self.came = self.came[:size], self.came[size:]
        return piece

    def head(self) -> str:
        return self.until(lambda text: text.find(b"\r\n\r\n") + 4 if b"\r\n\r\n" in text else 0).decode().lower()

    def hears(self) -> str:
        """One whole answer, or how it begins when there is nothing in it."""
        head = self.head()
        length = next(int(line.split(":")[1]) for line in head.splitlines() if line.startswith("content-length:"))
        return self.until(lambda text: length if len(text) >= length else 0).decode() if length else head[:12]

    def gone(self) -> bool:
        """Whether D-aquila has hung up."""
        return bool(self.ends.poll(0))


class Doors(Certificates):
    @contextlib.contextmanager
    def running(self, loop: str = "auto", encrypted: bool = True, ticks: int = 5, more: dict | None = None, **rules):
        """Both ports and whom to trust, with other rules at the door."""
        door, plain, servers, self.guests = self.start(TLS="self" if encrypted else "off"), free_port(), [], []
        run = uvicorn.Server.run
        with mock.patch.object(serve, "TLS", door), mock.patch.multiple(serve.Porch, **{"PATIENCE": 10, **rules}), mock.patch.object(serve.TwoDoors, "GOODBYE", ticks), \
                mock.patch.object(uvicorn.Server, "run", lambda server, **given: (servers.append(server), run(server, **given))):
            thread = threading.Thread(target=serve.run, args=(program, plain), kwargs={"log_level": "critical", "loop": loop, **(more or {})}, daemon=True)
            thread.start()
            until = time.monotonic() + 10
            while not (servers and servers[0].started) and time.monotonic() < until:
                time.sleep(0.05)
            time.sleep(0.2)
            self.server = servers[0]
            try:
                yield plain, door.port, ssl.create_default_context(cadata=door.authority_file()) if encrypted else None
            finally:
                for guest in self.guests:
                    guest.way.close()
                servers[0].should_exit = True
                thread.join(10)
            self.assertFalse(thread.is_alive())

    def come(self, *how, **more) -> Guest:
        guest = Guest(*how, **more)
        self.guests.append(guest)
        return guest

    def waiting(self) -> int:
        return len(self.server.server_state.porch.guests)

    def until_gone(self, guests: dict[str, Guest], seconds: float) -> dict[str, float]:
        """After how many seconds each of them was sent away. Until then some go on talking."""
        began, left, said = time.monotonic(), {}, 0.0
        while len(left) < len(guests) and (now := time.monotonic() - began) < seconds:
            left.update({name: round(now, 1) for name, guest in guests.items() if name not in left and guest.gone()})
            if now > said + 0.4:
                said = now
                for name in guests.keys() - left.keys():
                    with contextlib.suppress(OSError):
                        guests[name].says(b"X-More: 1\r\n" if name.endswith("one line after the other") else b"\r\n" if name.endswith("only empty lines after an answer") else b"")
            time.sleep(0.05)
        return left

    def test_nobody_stays_without_a_question(self):
        """uvicorn waits for a question as long as somebody lets it wait, and each of them keeps a file open."""
        def answered(guest: Guest) -> Guest:
            guest.says(QUESTION)
            self.assertIn(guest.hears(), ("hello 0", "http/1.1 307"))
            return guest

        for loop in LOOPS:
            with self.subTest(loop=loop), self.running(loop, PATIENCE=2) as (plain, port, trusting):
                coming, going = ssl.MemoryBIO(), ssl.MemoryBIO()
                with self.assertRaises(ssl.SSLWantReadError):
                    trusting.wrap_bio(coming, going, server_hostname="localhost").do_handshake()
                hello, guests = going.read(), {}
                for way, how in (("http", (plain,)), ("https", (port, trusting)), ("forgot the s", (port,))):
                    guests |= {f"{way}: {name}": self.come(*how) for name in ("nothing", "a letter", "half a head", "one line after the other")}
                    guests[f"{way}: a letter"].says(b"G")
                    guests[f"{way}: half a head"].says(QUESTION[:-2])
                    guests[f"{way}: one line after the other"].says(QUESTION[:-2])
                    guests |= {f"{way}: {name}": answered(self.come(*how)) for name in ("half a head after an answer", "only empty lines after an answer")}
                    guests[f"{way}: half a head after an answer"].says(QUESTION[:-2])
                for name, said in (("one byte", hello[:1]), ("half of the first word", hello[:100]), ("the first word", hello), ("nonsense", b"\x16\x03\x01\x02\x00\x01\x00\x01\xfc" + bytes(40))):
                    guests[f"half encrypted: {name}"] = self.come(port)
                    guests[f"half encrypted: {name}"].says(said)
                left = self.until_gone(guests, 10)
                self.assertEqual(set(guests) - set(left), set())
                self.assertGreater(min(left.values()), 1.2, left)
                self.assertLess(max(left.values()), 6, left)
                answered(self.come(port, trusting))
                self.assertEqual((self.waiting(), len(self.server.server_state.connections)), (0, 1))

    def test_the_only_door_of_a_server_without_encryption(self):
        with self.running(encrypted=False, PATIENCE=1.5) as (plain, _port, _none):
            guests = {name: self.come(plain) for name in ("nothing", "half a head", "one line after the other")}
            guests["half a head"].says(QUESTION[:-2])
            guests["one line after the other"].says(QUESTION[:-2])
            honest = self.come(plain)
            honest.says(b"GET /wait/3 HTTP/1.1\r\nHost: localhost\r\n\r\n")
            self.assertEqual(set(self.until_gone(guests, 8)), set(guests))
            self.assertEqual(honest.hears(), "wait 0")

    def test_a_question_that_is_there_is_never_cut(self):
        """However slow the line is, and whatever is on its way: a file, an answer that comes late, a terminal."""
        rest = 4.5  # Seconds. Nobody may wait as long without a question here.
        upload = b"POST /upload HTTP/1.1\r\nHost: localhost\r\nContent-Length: 1000\r\n\r\n"

        def slow_phone(port, trusting):
            guest = self.come(port)
            time.sleep(1.5)
            if trusting:
                guest.encrypt(trusting)
            guest.says(QUESTION[:20], QUESTION[20:30], QUESTION[30:-2], QUESTION[-2:], pause=0.4)  # Three seconds in all.
            return guest.hears(), "hello 0"

        def slow_upload(*how):
            guest = self.come(*how)
            guest.says(upload, *[bytes(100)] * 9, pause=rest / 10)
            guest.says(bytes(100))
            return guest.hears(), "upload 1000"

        def upload_with_a_pause(*how):
            guest = self.come(*how)
            guest.says(upload, pause=rest)
            guest.says(bytes(1000))
            return guest.hears(), "upload 1000"

        def answered_before_the_end(*how):  # As a file that is refused.
            guest = self.come(*how)
            guest.says(upload.replace(b"/upload", b"/hello"), *[bytes(100)] * 9, pause=rest / 10)
            guest.says(bytes(100) + QUESTION)
            return guest.hears() + guest.hears(), "hello 0hello 0"

        def late_answer(*how):
            guest = self.come(*how)
            guest.says(f"GET /wait/{rest} HTTP/1.1\r\nHost: localhost\r\n\r\n".encode())
            return guest.hears(), "wait 0"

        def slow_download(*how):
            guest = self.come(*how, room=4096)
            guest.says(b"GET /long HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n", pause=rest)
            return len(guest.hears()), LONG

        def slow_download_and_half_a_question(*how):
            guest = self.come(*how, room=4096)
            guest.says(b"GET /long HTTP/1.1\r\nHost: localhost\r\n\r\n", pause=0.5)
            guest.says(QUESTION[:-2], pause=rest)
            return len(guest.hears()), LONG

        def one_after_the_other(*how):
            guest, heard = self.come(*how), ""
            for _ in range(3):
                guest.says(QUESTION, pause=1.5)
                heard += guest.hears()
            guest.says(QUESTION * 3)  # And several at once.
            return heard + "".join(guest.hears() for _ in range(3)), "hello 0" * 6

        def terminal(*how):
            guest = self.come(*how)
            guest.says(QUESTION)
            heard = guest.hears()
            guest.says(b"GET /live HTTP/1.1\r\nHost: localhost\r\nConnection: Upgrade\r\nUpgrade: websocket\r\nSec-WebSocket-Version: 13\r\nSec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\n\r\n")
            heard += guest.head()[:12]
            time.sleep(rest)
            guest.says(b"\x81\x82" + bytes(4) + b"ok")
            return heard + guest.until(lambda text: 4 if len(text) >= 4 else 0).decode("latin-1"), "hello 0http/1.1 101\x81\x02ok"

        kinds = (slow_phone, slow_upload, upload_with_a_pause, answered_before_the_end, late_answer, slow_download, slow_download_and_half_a_question, one_after_the_other, terminal)
        for loop in LOOPS:
            with self.subTest(loop=loop), self.running(loop, PATIENCE=2.5) as (plain, port, trusting), ThreadPoolExecutor(2 * len(kinds)) as people:
                for way, done in [(f"{name}: {kind.__name__}", people.submit(kind, *how)) for name, how in (("http", (plain, None)), ("https", (port, trusting))) for kind in kinds]:
                    with self.subTest(way):
                        self.assertEqual(*done.result())

    def test_a_moment_in_which_nothing_moves(self):
        """D-aquila itself was held up for a while. What came in the meantime has not been read yet, and is answered."""
        for loop in LOOPS:
            with self.subTest(loop=loop), self.running(loop, PATIENCE=1) as (plain, port, trusting):
                guests, silent = [self.come(plain), self.come(port, trusting), self.come(port)], {"http": self.come(plain), "https": self.come(port, trusting)}
                time.sleep(0.2)
                self.come(plain).says(b"GET /block/3 HTTP/1.1\r\nHost: localhost\r\n\r\n")
                time.sleep(0.3)
                guests[0].says(QUESTION)
                guests[1].says(QUESTION)
                guests[2].encrypt(trusting)  # This one only begins with the encryption, and gets no answer for a while.
                guests[2].says(QUESTION)
                self.assertEqual([guest.hears() for guest in guests], ["hello 0"] * 3)
                self.assertEqual(set(self.until_gone(silent, 5)), set(silent))  # They get no more than their time.

    def test_in_a_crowd_those_who_came_first_have_to_go(self):
        gone = []

        class Somebody:
            def __init__(self, name):
                self.name = name

            def send_away(self):
                gone.append(self.name)

        async def crowd():
            porch, (a, b, c, d, e, f, g, h) = serve.Porch(), [Somebody(name) for name in "abcdefgh"]
            for one in (a, b, c, d, e):
                porch.comes(one)
            self.assertEqual(gone, [])  # Everybody gets a chance.
            porch.begins(a)  # The first one begins to speak, and gets the time for that.
            porch.comes(f)
            porch.comes(g)
            self.assertEqual(gone, ["b"])  # But there are never more than six.
            porch.comes(g)
            await asyncio.sleep(0.4)
            porch.goes(c)  # This one has asked.
            porch.comes(h)
            self.assertEqual((gone, [one.name for one in porch.guests]), (["b", "d", "e", "a"], ["f", "g", "h"]))
            await asyncio.sleep(1.2)
            self.assertEqual((gone[4:], len(porch.guests)), (["f", "g", "h"], 0))

        with mock.patch.multiple(serve.Porch, PATIENCE=1, MOST=3, CHANCE=0.3, CROWD=6), self.assertLogs("uvicorn.error", "WARNING") as told:
            asyncio.run(crowd())
        self.assertEqual(len(told.output), 1)  # Not a line for each of them.
        with mock.patch.object(serve, "files_allowed", return_value=400):
            self.assertEqual(serve.Porch().crowd, 100)  # D-aquila needs files for itself.
        self.assertEqual((serve.Porch.PATIENCE, serve.Porch.MOST, serve.Porch().crowd > serve.Porch.MOST), (10, 200, True))

    def test_a_crowd_keeps_nobody_out(self):
        for loop in LOOPS:
            with self.subTest(loop=loop), self.running(loop, PATIENCE=60, MOST=20, CHANCE=1, CROWD=60) as (plain, port, trusting):
                crowd = [self.come(way) for _ in range(50) for way in (plain, port)]
                for guest in crowd:
                    with contextlib.suppress(OSError):
                        guest.says(b"\x16")
                for how in ((plain,), (port, trusting)):
                    honest = self.come(*how)
                    honest.says(QUESTION)
                    self.assertEqual(honest.hears(), "hello 0")
                self.assertLessEqual(self.waiting(), 60)
                time.sleep(1.2)
                self.come(plain)
                self.come(port)
                time.sleep(0.3)
                self.assertLessEqual(self.waiting(), 20)
                self.assertGreaterEqual(sum(guest.gone() for guest in crowd), 80)

    def test_everybody_comes_back_at_the_same_moment(self):
        """After a restart of D-aquila. They are many for a moment, and all of them are honest."""
        for loop in LOOPS:
            with self.subTest(loop=loop), self.running(loop, MOST=5) as (plain, port, trusting), ThreadPoolExecutor(60) as people:
                together = threading.Barrier(60)

                def page(how):
                    together.wait()
                    guest = self.come(*how)
                    guest.says(QUESTION)
                    return guest.hears()

                self.assertEqual(set(people.map(page, [(plain,), (port, trusting)] * 30)), {"hello 0"})

    def test_whoever_has_everything_is_not_waited_for(self):
        """An encrypted connection ends when both sides say so. Somebody who does not would keep it for as long as a slow line may take."""
        for loop in LOOPS:
            with self.subTest(loop=loop), self.running(loop, more={"timeout_keep_alive": 1}) as (_plain, port, trusting):
                guests = {name: self.come(port, trusting) for name in ("silent", "nonsense")}
                guests["silent"].says(QUESTION)
                self.assertEqual(guests["silent"].hears(), "hello 0")
                guests["nonsense"].says(b"what?\r\n\r\n")
                self.assertEqual(set(self.until_gone(guests, 8)), set(guests))


if __name__ == "__main__":
    unittest.main()
