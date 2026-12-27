"""Tell requests of D-aquila's own pages from those of other pages, and honest ones from others.

A browser sends the login cookie to every port of a server, whoever listens there. On a login
node any user can put a page on another port, and that page must not act as its visitor.
"""

from __future__ import annotations

import ipaddress
import os
import re
import socket
import sys
from collections.abc import Callable, Iterable
from typing import Any, Mapping
from urllib.parse import quote, urlsplit

from starlette.concurrency import run_in_threadpool
from starlette.responses import JSONResponse, RedirectResponse
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware


REFUSAL = "다른 사이트에서 보낸 요청이라 막았습니다. D-aquila 화면에서 다시 시도하세요. 프록시를 쓴다면 관리자가 Host 헤더 전달 설정을 확인해야 합니다."


def same_origin(headers: Mapping[str, str]) -> bool:
    # Newer browsers say it themselves over HTTPS. No page can change this header.
    site = headers.get("sec-fetch-site")
    if site:
        return site in {"same-origin", "none"}
    origin = headers.get("origin")
    if not origin:
        return True  # Not a browser, or a plain visit.
    host = urlsplit(origin).netloc.lower()
    return bool(host) and host in {headers.get(name, "").lower() for name in ("host", "x-forwarded-host")}


NOT_OURS = "이 주소로는 열 수 없습니다. 서버의 IP나 이름으로 여세요. 다른 이름을 쓰려면 D_AQUILA_ALLOWED_HOSTS에 그 이름을 적으세요."


class KnownHosts:
    """Where nobody has to sign in, a page on the internet could give its own name the address of this server, and would be let in by the browser of whoever reads it.

    Such a request carries that name. An address in numbers and the names of this server are honest. What arrives at an address that begins like one of `signed` proves by itself who sent it.
    """

    def __init__(self, app: Any, names: Iterable[str], signed: tuple[str, ...] = ()) -> None:
        self.app, self.signed = app, signed
        given = {name.strip().lower().rstrip(".") for name in names} - {""}
        self.names = {"localhost", *given, *(name.split(".")[0] for name in given)}

    def known(self, said: str) -> bool:
        name = re.sub(r":\d*$", "", said.strip().lower()).strip("[]").rstrip(".")
        try:
            return bool(ipaddress.ip_address(name))
        except ValueError:
            return name in self.names or name.endswith(".localhost")

    async def __call__(self, scope: dict[str, Any], receive: Callable, send: Callable) -> None:
        said = [value.decode("latin-1") for name, value in scope.get("headers", ()) if name.lower() == b"host" and not scope["path"].startswith(self.signed)]
        if scope["type"] == "http" and not all(map(self.known, said)):
            await JSONResponse({"detail": NOT_OURS, "message": NOT_OURS}, status_code=400)(scope, receive, send)
        elif scope["type"] == "websocket" and not all(map(self.known, said)):
            await send({"type": "websocket.close", "code": 1008})
        else:
            await self.app(scope, receive, send)


NOT_THERE = "없는 주소입니다."
UNSEEN = re.compile(r"[\x00-\x1f\x7f]")


class PlainRequests:
    """Refuses an address with letters that nobody can see, and lets nobody ask for a part of a file. No page of D-aquila does either.

    For the router a line end behind an address changes nothing, but whoever compares addresses sees another one. And a long list
    of parts costs a lot of time, before anybody has signed in. The files here are small and are sent whole.
    """

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: dict[str, Any], receive: Callable, send: Callable) -> None:
        if scope["type"] == "http":
            if UNSEEN.search(scope["path"]):
                await JSONResponse({"detail": NOT_THERE, "message": NOT_THERE}, status_code=404)(scope, receive, send)
                return
            if not scope["path"].startswith("/jupyter/"):  # That is another program, which gets everything as it came.
                scope = {**scope, "headers": [(name, value) for name, value in scope["headers"] if name.lower() not in {b"range", b"if-range"}]}
        elif scope["type"] == "websocket" and UNSEEN.search(scope["path"]):
            await send({"type": "websocket.close", "code": 1008})
            return
        await self.app(scope, receive, send)


TOO_LONG = "보낸 내용이 너무 깁니다."


class ShortBodies:
    """Refuses what is longer than anything that D-aquila's own pages send. It would be held in memory, and everybody can reach the login."""

    def __init__(self, app: Any, most: Callable[[str], int | None]) -> None:
        self.app, self.most = app, most

    async def __call__(self, scope: dict[str, Any], receive: Callable, send: Callable) -> None:
        most = self.most(scope["path"]) if scope["type"] == "http" else None
        if most is None:
            await self.app(scope, receive, send)
            return
        size, refused, answered = 0, False, False

        async def refuse() -> None:
            nonlocal refused
            refused = True
            if not answered:  # It hangs up, or the rest of the body would still be taken in, however long it is.
                await JSONResponse({"detail": TOO_LONG, "message": TOO_LONG}, status_code=413, headers={"Connection": "close"})(scope, receive, send)

        async def take() -> dict[str, Any]:
            nonlocal size
            message = {} if refused else await receive()
            size += len(message.get("body") or b"")
            if size > most and not refused:
                await refuse()
            return {"type": "http.disconnect"} if refused else message

        async def tell(message: dict[str, Any]) -> None:
            nonlocal answered
            if not refused:
                answered = True
                await send(message)

        said = next((value for name, value in scope["headers"] if name == b"content-length"), b"")
        if said.isdigit() and (len(said) > 15 or int(said) > most):
            await refuse()
        else:
            await self.app(scope, take, tell)


SYSTEM_USERS = 1000  # Accounts of people begin here.


def is_a_service(port: int, server: tuple[str, int], folder: str = "/proc/net") -> bool:
    """Whether a program of the system holds the other end of a connection from this server, and not somebody who may log in here."""
    here, there = (f"{int.from_bytes(socket.inet_aton(host), sys.byteorder):08X}:{number:04X}" for host, number in (("127.0.0.1", port), server))
    for name in ("tcp", "tcp6"):  # Some programs open an IPv6 socket for everything.
        try:
            with open(f"{folder}/{name}", encoding="ascii") as stream:
                for row in map(str.split, stream):
                    # Only an open connection (01) still knows its owner.
                    if len(row) > 7 and row[1].endswith(here) and row[2].endswith(there) and row[3] == "01":
                        return int(row[7]) < SYSTEM_USERS
        except (OSError, ValueError):
            continue
    return False


class BehindAProxy:
    """Believes "X-Forwarded-For" only when a service of this server brings it, such as nginx. On a login node everybody can ask 127.0.0.1 and write any address into it."""

    def __init__(self, app: Any) -> None:
        self.app, self.behind = app, ProxyHeadersMiddleware(app, trusted_hosts="127.0.0.1")

    async def __call__(self, scope: dict[str, Any], receive: Callable, send: Callable) -> None:
        client, server = scope.get("client"), scope.get("server")
        forwarded = client and client[0] == "127.0.0.1" and any(name.startswith(b"x-forwarded-") for name, _ in scope.get("headers", ()))
        # On a Windows PC everything belongs to the one who sits there.
        honest = forwarded and (os.name == "nt" or bool(server and server[1]) and await run_in_threadpool(is_a_service, client[1], server))
        await (self.behind if honest else self.app)(scope, receive, send)


# These answer without encryption as well: whoever asks whether D-aquila is alive, and the clusters that send their news here. Both were set up with
# that address, no password is in them, and the news is signed. A script that tells of its work (tasks.py) could not check the certificate that
# D-aquila made itself, and the worst that somebody can do with such an address is to say once more that the work was done.
AS_BEFORE = {("GET", "/api/health"), ("HEAD", "/api/health"), ("POST", "/api/clusters/news")}
AS_BEFORE_BELOW = "/api/beat/"
HOST = re.compile(r"(\[[0-9a-f:.]+\]|[\w.-]+)(:[0-9]*)?", re.A | re.I)
OWN_COMPUTER = re.compile(r"(localhost|127(\.[0-9]{1,3}){3}|\[::1\])(:[0-9]*)?", re.A | re.I)
# A browser keeps a cookie with the first name only from an encrypted address. The program knows no other name for it.
ENCRYPTED, USUAL = b"__Host-d_aquila_session=", b"d_aquila_session="


def host_said(scope: dict[str, Any]) -> str:
    return next((value.decode("latin-1") for name, value in scope["headers"] if name.lower() == b"host"), "")


class OnlyEncrypted:
    """What came in without encryption is shown the way to the encrypted address. A password is never taken here: it was already readable on the way.

    Except through an SSH tunnel, which encrypts by itself and carries one port only: "ssh -L 8000:127.0.0.1:8000" and http://localhost:8000 always work.
    """

    def __init__(self, app: Any, port: int) -> None:
        self.app, self.port = app, port

    def through_a_tunnel(self, scope: dict[str, Any]) -> bool:
        """The question begins on this server, and the browser asks its own computer. So nothing of it is seen on a network. A program in front of
        D-aquila also asks from here, and may name this server in place of the name in the address bar. Only the page knows that one: see checkAuth in app.js."""
        (client, _), (server, port) = scope.get("client") or ("", 0), scope.get("server") or ("", 0)
        near = client in {"127.0.0.1", "::1"} or client != "" and client == server
        return near and port != self.port and OWN_COMPUTER.fullmatch(host_said(scope)) is not None

    async def as_usual(self, scope: dict[str, Any], receive: Callable, send: Callable) -> None:
        def arrives(value: bytes) -> bytes:
            crumbs = [crumb for crumb in re.split(rb"; *", value) if not crumb.startswith(ENCRYPTED)]
            return b"; ".join(ENCRYPTED + crumb[len(USUAL):] if crumb.startswith(USUAL) else crumb for crumb in crumbs)

        def leaves(value: bytes) -> bytes:
            return USUAL + re.sub(rb"; *secure(?=;|$)", b"", value[len(ENCRYPTED):], flags=re.I) if value.startswith(ENCRYPTED) else value

        async def tell(message: dict[str, Any]) -> None:
            if message["type"] == "http.response.start":
                message = {**message, "headers": [(name, leaves(value) if name.lower() == b"set-cookie" else value) for name, value in message.get("headers", ())]}
            await send(message)

        await self.app({**scope, "headers": [(name, arrives(value) if name.lower() == b"cookie" else value) for name, value in scope["headers"]]}, receive, tell)

    def address(self, scope: dict[str, Any]) -> str:
        """The encrypted address, by the name that the browser used."""
        known, server = HOST.fullmatch(host_said(scope)), (scope.get("server") or ("localhost",))[0]
        host = known[1] if known else f"[{server}]" if ":" in server else server
        return f"https://{host}{'' if self.port == 443 else f':{self.port}'}"

    def page(self, scope: dict[str, Any]) -> str:
        path = quote(scope.get("raw_path") or scope["path"], safe="/%:@!$&'()*+,;=~[]")
        asked = quote(scope.get("query_string", b""), safe="/%:@!$&'()*+,;=~[]?")
        return f"{path}{'?' if asked else ''}{asked}"

    async def __call__(self, scope: dict[str, Any], receive: Callable, send: Callable) -> None:
        # A proxy of this server that encrypts by itself says so, and BehindAProxy looked whether it is one.
        if scope["type"] == "lifespan" or scope.get("scheme") in {"https", "wss"} or scope["type"] == "http" and ((scope["method"], scope["path"]) in AS_BEFORE or scope["path"].startswith(AS_BEFORE_BELOW)):
            await self.app(scope, receive, send)
            return
        if self.through_a_tunnel(scope):
            await self.as_usual(scope, receive, send)
            return
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
            return
        # A page that was open before still asks here, with its cookie. The mark of another page makes it load itself again (checkPage in app.js), and that leads there.
        stayed = scope["path"].startswith("/api/") and any(name == b"cookie" and b"d_aquila_session=" in value for name, value in scope["headers"])
        # A program that is led on (see readers.py) would send its key here every minute, readable for everybody on the way, and all would seem well.
        program = scope["path"].rstrip("/") == "/metrics" or any(name == b"authorization" and value.lower().startswith(b"bearer ") for name, value in scope["headers"])
        if scope["method"] in {"GET", "HEAD"} and not stayed and not program:
            answer: Any = RedirectResponse(self.address(scope) + self.page(scope), status_code=307, headers={"Cache-Control": "no-store"})
        else:
            text = f"접속이 암호화되는 주소로 여세요: {self.address(scope)}"
            answer = JSONResponse({"detail": text, "message": text}, status_code=401 if stayed else 403, headers={"Connection": "close", "X-Aquila-Page": "encrypted"})
        await answer(scope, receive, send)
