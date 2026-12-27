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


class Doorkeeper:
    """Lets people in at the encrypted port, also those who typed its address without "https://". For an address in numbers browsers then
    ask without encryption, and nobody would answer them. Such a question begins with a letter, which nothing encrypted does. So the first
    byte tells the two apart, and OnlyEncrypted shows the way."""

    PATIENCE = 60  # Seconds. asyncio waits as long for an encrypted connection to get ready.
    SLOWEST = 300  # And 30 for what is still on its way when a connection ends. The end of a file would be missing where the line is slow.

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
            async with asyncio.timeout(self.PATIENCE):
                await there.wait()
        finally:
            self.loop.remove_reader(connection)
        return connection.recv(1, socket.MSG_PEEK)

    async def welcome(self, connection: socket.socket) -> None:
        first = b""
        try:
            with contextlib.suppress(OSError):  # Somebody who came and went, or who says nothing.
                first = await self.first_byte(connection)
        finally:
            if not first:
                connection.close()
        if first:
            encrypted = {} if first.isalpha() else {"ssl": self.context(), "ssl_shutdown_timeout": self.SLOWEST}
            visitor = self.protocol()
            try:
                with contextlib.suppress(OSError):  # A handshake that came to nothing, for example because the browser does not know the certificate.
                    await self.loop.connect_accepted_socket(lambda: visitor, connection, **encrypted)
            except asyncio.CancelledError:  # uvloop does not tell such a one that its connection is gone, and uvicorn would wait for it.
                visitor.connections.discard(visitor)
                raise

    # What uvicorn expects of a server. The listener itself is closed by uvicorn, and the connections by their protocols.
    def close(self) -> None:
        for task in (self.work, *self.guests):
            task.cancel()

    async def wait_closed(self) -> None:
        await asyncio.gather(self.work, *self.guests, return_exceptions=True)


class TwoDoors(uvicorn.Server):
    """The encrypted door, and the usual port beside it, which only shows the way there (see OnlyEncrypted). One program, so both see the same."""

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
    more = {"host": MODE.bind, "proxy_headers": False, "timeout_graceful_shutdown": LAST_ANSWERS, **more}
    if not TLS.on:
        uvicorn.run(BehindAProxy(program), port=port, **more)
        return
    TLS.plain = port
    TwoDoors(uvicorn.Config(BehindAProxy(OnlyEncrypted(program, TLS.port)), port=TLS.port, **more)).run(sockets=[TLS.listener])


if __name__ == "__main__":
    run()
