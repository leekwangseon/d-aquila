"""Send answers in a short form (gzip). The lists of some hundred servers and some thousand jobs get about fifteen times shorter,
which is what somebody waits for who looks at them through a VPN or on a phone.
"""

from __future__ import annotations

import asyncio
import gzip
from collections import OrderedDict
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from typing import Any


WORDS = ("application/json", "application/javascript", "text/javascript", "text/css", "text/html", "image/svg+xml")
LEAST = 1000  # Less than this fits into one packet anyway.
MOST = 32 * 1024 * 1024  # It is held in memory until all of it is there.
AT_ONCE = 24 * 1024  # Shorter than it takes to hand it to another thread.
# A notebook is another program, and says itself how it sends things. Nothing about a sign-in may be guessed from its length.
LEFT_ALONE = ("/jupyter/", "/api/auth/")
# None of these is a whole page or list that this program made: a cookie, a file of somebody, a part of something.
NOT_WITH = {b"content-encoding", b"content-disposition", b"content-range", b"set-cookie"}


def takes_gzip(headers: Iterable[tuple[bytes, bytes]]) -> bool:
    for part in b",".join(value for name, value in headers if name == b"accept-encoding").decode("latin-1").lower().split(","):
        name, _, weight = part.replace(" ", "").partition(";q=")
        if name == "gzip":
            return weight.strip("0.") != "" if weight else True
    return False


def is_worth_it(status: int, headers: dict[bytes, bytes]) -> bool:
    length = headers.get(b"content-length", b"")  # A stream has none, and nobody knows when it ends.
    return (
        status == 200 and length.isdigit() and LEAST <= int(length) <= MOST and not NOT_WITH & headers.keys()
        and headers.get(b"content-type", b"").decode("latin-1").lower().startswith(WORDS)
    )


class Shorter:
    def __init__(self, app: Any) -> None:
        self.app = app
        self._workers = ThreadPoolExecutor(max_workers=2, thread_name_prefix="shorter")
        self._files: OrderedDict[tuple[str, bytes], bytes] = OrderedDict()

    async def __call__(self, scope: dict[str, Any], receive: Callable, send: Callable) -> None:
        if scope["type"] != "http" or scope["method"] != "GET" or scope["path"].startswith(LEFT_ALONE) or not takes_gzip(scope["headers"]):
            await self.app(scope, receive, send)
            return
        held: dict[str, Any] | None = None
        parts: list[bytes] = []

        async def tell(message: dict[str, Any]) -> None:
            nonlocal held
            if message["type"] == "http.response.start":
                headers = {name.lower(): value for name, value in message["headers"]}
                if is_worth_it(message["status"], headers):
                    held = {**message, "mark": headers.get(b"etag"), "length": int(headers[b"content-length"])}
                    return
            elif held and message["type"] == "http.response.body":
                parts.append(message.get("body", b""))
                if message.get("more_body"):
                    return
                start, held = held, None
                mark, length, whole = start.pop("mark"), start.pop("length"), b"".join(parts)
                if len(whole) != length:
                    # The browser went away in the middle, and the rest was never read. Kept for the others, it would be a broken page for everybody.
                    await send(start)
                    await send({"type": "http.response.body", "body": whole})
                    return
                body = await self._short(scope["path"], mark, whole)
                headers = [(name, value) for name, value in start["headers"] if name.lower() not in {b"content-length", b"etag"}]
                headers += [(b"content-encoding", b"gzip"), (b"content-length", str(len(body)).encode()), (b"vary", b"Accept-Encoding")]
                if mark:  # It is the same file, but not the same bytes.
                    headers.append((b"etag", b"W/" + mark.removeprefix(b"W/")))
                await send({**start, "headers": headers})
                message = {"type": "http.response.body", "body": body}
            await send(message)

        await self.app(scope, receive, tell)

    async def _short(self, path: str, mark: bytes | None, body: bytes) -> bytes:
        """The files of the page stay the same until the next update, so each is made short only once."""
        known = self._files.get((path, mark)) if mark else None
        if known:
            return known
        if len(body) <= AT_ONCE:
            short = gzip.compress(body, 5, mtime=0)
        else:  # Everybody else would have to wait for a long one.
            short = await asyncio.get_running_loop().run_in_executor(self._workers, lambda: gzip.compress(body, 5, mtime=0))
        if mark:
            self._files[path, mark] = short
            while len(self._files) > 200:
                self._files.popitem(last=False)
        return short
