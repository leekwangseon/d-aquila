"""Upload, download, edit, move and delete files as the signed-in Linux user.

Contents are passed on piece by piece, so a large file never has to fit in memory.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import subprocess
import urllib.parse
from collections.abc import AsyncIterator
from typing import Any

from fastapi.responses import StreamingResponse
from starlette.requests import ClientDisconnect

from backend.slurm_jobs import (
    Account,
    absolute_path,
    file_helper_command,
    file_operation,
    file_request,
    read_file_answer,
)


MAX_UPLOAD_BYTES = int(float(os.getenv("D_AQUILA_MAX_UPLOAD_GB", "10")) * 1024**3)
MAX_EDIT_BYTES = 1024 * 1024
CHUNK_BYTES = 256 * 1024
STALLED_SECONDS = 120
DELETE_TIMEOUT = 600


async def _start(account: Account, op: str, path: str, **options: Any) -> asyncio.subprocess.Process:
    process = await asyncio.create_subprocess_exec(
        *file_helper_command(),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env={"PATH": "/usr/bin:/bin"},
    )
    process.stdin.write(json.dumps(file_request(account, op, path, **options)).encode() + b"\n")
    return process


async def receive(
    account: Account,
    path: str,
    size: int,
    chunks: AsyncIterator[bytes],
    overwrite: bool = False,
    version: str = "",
    parents: bool = False,
) -> dict[str, Any]:
    """Store an upload. If it stops halfway, the helper removes what had arrived."""
    target = absolute_path(path, account)
    process = await _start(account, "write", target, size=size, overwrite=overwrite, version=version, parents=parents)
    try:
        iterator = aiter(chunks)
        while True:
            try:
                chunk = await asyncio.wait_for(anext(iterator), STALLED_SECONDS)
            except (StopAsyncIteration, TimeoutError, ClientDisconnect):
                break
            if process.stdin.is_closing():
                break  # The helper has already refused. Its answer says why.
            process.stdin.write(chunk)
            await process.stdin.drain()
    except (BrokenPipeError, ConnectionResetError):
        pass  # The same, noticed while writing.
    finally:
        process.stdin.close()
    output, errors = await asyncio.gather(process.stdout.read(), process.stderr.read())
    await process.wait()
    return {"path": target, **read_file_answer(output, errors, target)}


class Download(StreamingResponse):
    """Send one file. However the download ends, its helper process ends with it."""

    def __init__(self, process: asyncio.subprocess.Process, path: str, size: int):
        self.process = process
        name = urllib.parse.quote(os.path.basename(path), safe="")
        super().__init__(
            self.contents(),
            media_type="application/octet-stream",
            headers={
                "Content-Length": str(size),
                "Content-Disposition": f"attachment; filename*=UTF-8''{name}",
                "X-Content-Type-Options": "nosniff",
                "Cache-Control": "no-store",
            },
        )

    async def contents(self) -> AsyncIterator[bytes]:
        while chunk := await self.process.stdout.read(CHUNK_BYTES):
            yield chunk

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            # A cancelled download never reaches the end of contents(). This ends the helper and closes what it was writing to:
            # an output that nobody reads to its end stays open otherwise.
            with contextlib.suppress(ProcessLookupError):
                self.process._transport.close()


async def send(account: Account, path: str) -> Download:
    target = absolute_path(path, account)
    process = await _start(account, "send", target)
    process.stdin.close()
    first_line = await process.stdout.readline()
    errors = b"" if first_line else await process.stderr.read()
    result = read_file_answer(first_line, errors, target)
    return Download(process, target, result["size"])


def open_text(account: Account, path: str) -> dict[str, Any]:
    target = absolute_path(path, account)
    return {"path": target, **file_operation(account, "text", target, limit=MAX_EDIT_BYTES)}


def make_folder(account: Account, path: str) -> dict[str, Any]:
    target = absolute_path(path, account)
    file_operation(account, "mkdir", target)
    return {"path": target}


def move(account: Account, path: str, new_path: str) -> dict[str, Any]:
    """Rename or move. A new path without a folder stays in the same folder."""
    source = absolute_path(path, account)
    target = absolute_path(new_path, account, base=os.path.dirname(source))
    file_operation(account, "move", source, target=target, home=account.home)
    return {"path": target, "previous": source}


def delete(account: Account, path: str, recursive: bool) -> dict[str, Any]:
    target = absolute_path(path, account)
    file_operation(account, "delete", target, timeout=DELETE_TIMEOUT, recursive=recursive, home=account.home)
    return {"path": target}
