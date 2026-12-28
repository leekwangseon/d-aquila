"""Start the web server on the address that the settings name. The container runs this."""

import asyncio
import contextlib
import errno
import functools
import logging
import os
import socket
import ssl
import sys
from collections.abc import Callable

import uvicorn
from uvicorn.protocols.http.httptools_impl import HttpToolsProtocol

from backend.certificates import TLS
from backend.mode import MODE

if __name__ == "__main__":
    TLS.prepare(os.environ, MODE.bind)  # First, because the program gives its cookie another name when the way is encrypted.

from backend.d_aquila import app  # noqa: E402
from backend.request_origin import BehindAProxy, OnlyEncrypted  # noqa: E402


# What an open page asks again and again: every second, every 15 seconds, or while a job, a report or a list is on the screen.
REPEATED = (
    "/api/live", "/api/summary", "/api/system", "/api/nodes", "/api/jobs", "/api/targets", "/api/ipmi", "/api/job-policy", "/api/approvals", "/api/parts", "/api/problems",
    "/api/history", "/api/hardware", "/api/gear", "/api/services", "/api/clusters", "/api/logs", "/api/audit", "/api/report?", "/api/jupyter/", "/api/health", "/api/auth/me",
    "/api/admin", "/api/alert-channels", "/api/access-model", "/api/discovery", "/api/prometheus/config", "/api/partitions", "/api/job-templates", "/api/backups?", "/metrics?",
)


class NotLive(logging.Filter):
    """An open page repeats its questions all day, and every connected cluster sends its news every minute. Written down one by one
    they would fill the log. What went wrong is always written down, and so are changes and files that somebody fetched."""

    def filter(self, record: logging.LogRecord) -> bool:
        _client, method, path, _version, status = record.args if isinstance(record.args, tuple) and len(record.args) == 5 else ("",) * 5
        if str(path).startswith("/api/beat/"):
            return False  # The address is the secret of a task (tasks.py), also when somebody made a mistake in it.
        if status not in (200, 304):
            return True
        return not (str(path).startswith("/api/clusters/news") or (method in ("GET", "HEAD") and f"{path}?".startswith(REPEATED)))


log = logging.getLogger("uvicorn.error")


class Porch:
    """Where everybody stands who has come and has not asked for anything yet. A browser asks within a moment, also over a slow line, and each
    of these guests keeps a file of D-aquila open. So nobody stands here for long, and in a crowd those who came first have to go."""

    PATIENCE = 10  # Seconds until the first byte, and from there as many until the head of a question is complete. The encryption is a part of that.
    MOST = 200
    CHANCE = 3  # Seconds that everybody gets, also in a crowd: after a restart of D-aquila all the open pages come back at the same moment.
    CROWD = 1000  # But never so many that D-aquila cannot open its own files any more.

    def __init__(self) -> None:
        self.guests: dict[Visitor, tuple[float, asyncio.TimerHandle]] = {}  # Since when they wait, and what ends it. The first one waits longest.
        self.crowd = min(self.CROWD, files_allowed() // 4)
        self.told = float("-inf")

    def comes(self, guest) -> None:
        if guest in self.guests:
            return
        loop = asyncio.get_running_loop()
        self.guests[guest] = loop.time(), loop.call_later(self.PATIENCE, self.time_is_up, guest)
        while (many := len(self.guests)) > min(self.MOST, self.crowd):
            first, (since, _end) = next(iter(self.guests.items()))
            if many <= self.crowd and loop.time() - since < self.CHANCE:
                break
            self.send_away(first)
            if loop.time() - self.told > 600:
                self.told = loop.time()
                log.warning("%s connections are open without a question. The oldest of them are closed.", many)

    def begins(self, guest) -> None:
        """The first byte is there, so the time starts again."""
        if guest in self.guests:
            self.goes(guest)
            self.comes(guest)

    def goes(self, guest) -> None:
        if guest in self.guests:
            self.guests.pop(guest)[1].cancel()

    def time_is_up(self, guest) -> None:
        since, _end = self.guests.pop(guest)
        if asyncio.get_running_loop().time() - since > self.PATIENCE + 1:  # D-aquila itself was held up, and has not read what came meanwhile.
            self.comes(guest)
        else:
            guest.send_away()

    def send_away(self, guest) -> None:
        self.goes(guest)
        guest.send_away()


class Visitor(HttpToolsProtocol):
    """One connection. uvicorn alone waits for a question as long as somebody lets it wait. A question whose head is complete is never cut,
    however long its file, its answer or its terminal takes."""

    def __init__(self, config, server_state, app_state, _loop=None) -> None:
        super().__init__(config, server_state, app_state, _loop)
        if not hasattr(server_state, "porch"):
            server_state.porch = Porch()
        self.porch: Porch = server_state.porch  # The same one for both doors.
        self.arrival: asyncio.Task | None = None  # What the Doorkeeper does until the encryption stands.
        self.spoke = False
        self.sends = False  # The head of a question is there, and the rest is still on its way.

    def speaks(self) -> None:
        if not self.spoke:
            self.spoke = True
            self.porch.begins(self)

    def connection_made(self, transport) -> None:
        super().connection_made(transport)
        self.porch.comes(self)

    def data_received(self, data: bytes) -> None:
        self.speaks()
        super().data_received(data)
        asks = self.sends or (self.cycle is not None and not self.cycle.response_complete)
        if not asks and self in self.connections:  # The next question has only begun, or never will be one. (Whoever has a terminal now is not in there.)
            self.porch.comes(self)

    def on_headers_complete(self) -> None:
        super().on_headers_complete()
        self.sends = True
        self.porch.goes(self)

    def on_message_complete(self) -> None:
        super().on_message_complete()
        self.sends = False

    def connection_lost(self, exc: Exception | None) -> None:
        super().connection_lost(exc)
        self.porch.goes(self)

    def send_away(self) -> None:
        if self.transport is None:
            self.arrival.cancel()
        elif self.cycle is None:
            self.transport.abort()
        else:
            self.transport.close()  # The end of an earlier answer may still be on its way.

    def has_everything(self) -> bool:
        """The connection is at its end, and all that was sent has arrived."""
        import fcntl
        import termios

        try:
            return self.transport.is_closing() and not any(fcntl.ioctl(self.transport.get_extra_info("socket").fileno(), termios.TIOCOUTQ, bytes(4)))
        except (OSError, ValueError):
            return False


class Doorkeeper:
    """Lets people in at the encrypted port, also those who typed its address without "https://". For an address in numbers browsers then
    ask without encryption, and nobody would answer them. Such a question begins with a letter, which nothing encrypted does. So the first
    byte tells the two apart, and OnlyEncrypted shows the way."""

    SLOWEST = 300  # Seconds. asyncio gives 30 to what is still on its way when a connection ends. The end of a file would be missing where the line is slow.

    def __init__(self, listener: socket.socket, protocol: Callable[[], asyncio.Protocol], context: Callable[[], ssl.SSLContext]) -> None:
        self.listener, self.protocol, self.context = listener, protocol, context
        self.loop = asyncio.get_running_loop()
        self.guests: set[asyncio.Task] = set()
        self.work = self.loop.create_task(self.open())

    async def open(self) -> None:
        while True:
            try:
                connection, _ = await self.loop.sock_accept(self.listener)
            except OSError as exc:
                full = exc.errno in (errno.EMFILE, errno.ENFILE, errno.ENOBUFS, errno.ENOMEM)
                if full:  # Some of them leave, and then it goes on.
                    log.error("Too many connections are open: %s", exc)
                await asyncio.sleep(1 if full else 0.01)  # Somebody who hung up at the door holds nobody up.
                continue
            guest = self.loop.create_task(self.welcome(connection))
            self.guests.add(guest)
            guest.add_done_callback(self.guests.discard)
            await asyncio.sleep(0)  # However many come at once, those who are inside get their answers.

    async def first_byte(self, connection: socket.socket) -> bytes:
        """It stays there for whoever reads the connection after this."""
        there = asyncio.Event()
        self.loop.add_reader(connection, there.set)
        try:
            await there.wait()
        finally:
            self.loop.remove_reader(connection)
        return connection.recv(1, socket.MSG_PEEK)

    async def welcome(self, connection: socket.socket) -> None:
        visitor, first, inside = self.protocol(), b"", False
        visitor.arrival = asyncio.current_task()
        try:
            visitor.porch.comes(visitor)
            with contextlib.suppress(OSError):  # Somebody who came and went.
                first = await self.first_byte(connection)
            if first:
                visitor.speaks()
                encrypted = {} if first.isalpha() else {"ssl": self.context(), "ssl_shutdown_timeout": self.SLOWEST}
                with contextlib.suppress(OSError):  # A handshake that came to nothing, for example because the browser does not know the certificate.
                    await self.loop.connect_accepted_socket(lambda: visitor, connection, **encrypted)
                    inside = True
        finally:
            if not first:
                connection.close()
            if not inside:  # uvloop does not tell somebody whom nobody waits for any more that the connection is gone, and uvicorn would wait for it.
                visitor.connections.discard(visitor)
                visitor.porch.goes(visitor)

    # What uvicorn expects of a server. The listener itself is closed by uvicorn, and the connections by their protocols.
    def close(self) -> None:
        for task in (self.work, *self.guests):
            task.cancel()

    async def wait_closed(self) -> None:
        await asyncio.gather(self.work, *self.guests, return_exceptions=True)


class TwoDoors(uvicorn.Server):
    """The encrypted door, and the usual port beside it, which only shows the way there (see OnlyEncrypted). One program, so both see the same."""

    GOODBYE = 50  # Tenths of a second.
    through: set[Visitor] = set()

    async def startup(self, sockets=None) -> None:
        await super().startup(sockets=[])  # Both doors are opened here.
        if self.should_exit:
            return

        def protocol() -> asyncio.Protocol:
            return self.config.http_protocol_class(config=self.config, server_state=self.server_state, app_state=self.lifespan.state)

        for listener in sockets or ():
            listener.listen(self.config.backlog)
            # A new certificate brings a context of its own, so nobody has to start D-aquila again. And no browser goes on with the one before.
            self.servers.append(Doorkeeper(listener, protocol, lambda: TLS.current.context))
        try:
            self.servers.append(await asyncio.get_running_loop().create_server(protocol, self.config.host, TLS.plain, backlog=self.config.backlog))
        except OSError as exc:
            log.error(exc)
            await self.lifespan.shutdown()
            sys.exit(1)
        TLS.changed = functools.partial(asyncio.get_running_loop().call_soon_threadsafe, self.see_out)
        log.info("D-aquila answers with HTTPS on port %s, and sends there who comes to port %s", TLS.port, TLS.plain)

    async def on_tick(self, counter: int) -> bool:
        if counter % self.GOODBYE == 0:
            self.see_off()
        return await super().on_tick(counter)

    def see_off(self) -> None:
        """An encrypted connection ends when both sides say so, and a slow line gets a lot of time for the end of its file (SLOWEST).
        Nobody waits as long for somebody who has it all and still does not hang up."""
        through = {visitor for visitor in self.server_state.connections if isinstance(visitor, Visitor) and visitor.has_everything()}
        for visitor in through & self.through:  # That was so the last time as well.
            visitor.transport.abort()
        self.through = through

    def see_out(self) -> None:
        """There is a new certificate. A browser that does not know it refuses every new connection, and would show half a page as long as it
        has one from before. Without any it asks whether to go on. What is on its way still arrives, and the terminals of Jupyter stay open."""
        for visitor in list(self.server_state.connections):
            if isinstance(visitor, self.config.http_protocol_class) and visitor.scheme == "https":
                visitor.shutdown()


# Seconds for the answers that are on their way when D-aquila stops. A laptop that went to sleep never takes them. Docker waits 10 in all, and
# after this D-aquila still signs out at the management boards, which may take 4.
LAST_ANSWERS = 3
MOST_FILES = 4096


def files_allowed() -> int:
    if os.name != "posix":
        return MOST_FILES
    import resource

    now = resource.getrlimit(resource.RLIMIT_NOFILE)[0]
    return MOST_FILES if now == resource.RLIM_INFINITY else now


def make_room() -> None:
    """Each open page has several connections, and each of them counts as an open file. A container often begins with 1024 of them, but may have more."""
    if os.name == "posix":
        import resource

        now, most = resource.getrlimit(resource.RLIMIT_NOFILE)
        if now != resource.RLIM_INFINITY and now < MOST_FILES:
            with contextlib.suppress(OSError, ValueError):
                resource.setrlimit(resource.RLIMIT_NOFILE, (MOST_FILES if most == resource.RLIM_INFINITY else min(MOST_FILES, most), most))


def run(program=app, port: int = 8000, **more) -> None:
    logging.getLogger("uvicorn.access").addFilter(NotLive())
    make_room()
    more = {"host": MODE.bind, "http": Visitor, "proxy_headers": False, "timeout_graceful_shutdown": LAST_ANSWERS, **more}
    if not TLS.on:
        uvicorn.run(BehindAProxy(program), port=port, **more)
        return
    TLS.plain = port
    TwoDoors(uvicorn.Config(BehindAProxy(OnlyEncrypted(program, TLS.port)), port=TLS.port, **more)).run(sockets=[TLS.listener])


if __name__ == "__main__":
    run()
