"""Tell requests of D-aquila's own pages from those of other pages, and honest ones from others.

A browser sends the login cookie to every port of a server, whoever listens there. On a login
node any user can put a page on another port, and that page must not act as its visitor.
"""

from __future__ import annotations

import os
import re
import socket
import sys
from collections.abc import Callable
from typing import Any, Mapping
from urllib.parse import urlsplit

from starlette.concurrency import run_in_threadpool
from starlette.responses import JSONResponse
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
