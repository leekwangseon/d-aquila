"""JupyterLab as a Slurm job, opened through D-aquila.

The job runs JupyterLab on a compute node with the user's own account. It leaves its port,
its password (token) and its certificate in the user's home folder, where only that user can
read them. D-aquila reads them as the user and passes the browser's requests on.

The certificate is made for each job. D-aquila accepts no other, so whoever gets hold of the
port after the job ended can neither read nor answer anything.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import re
import socket
import ssl
import time
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Callable, Iterator, Mapping

from fastapi import HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import StreamingResponse
from fastapi.websockets import WebSocketState

from backend import accounts, language, slurm_jobs
from backend.accounts import Account


ENABLED = os.getenv("D_AQUILA_ENABLE_JUPYTER", "true").lower() in {"1", "true", "yes", "on"}
# Commands of the site that every session starts with, such as "module load python".
SITE_SETUP = os.getenv("D_AQUILA_JUPYTER_SETUP", "")
# Below the ports that systems hand out on their own (32768 and up).
PORTS = os.getenv("D_AQUILA_JUPYTER_PORTS") or "20000-29999"

FOLDER = ".d-aquila/jupyter"
CONNECT_SECONDS = 5
SOCKET_SECONDS = 60  # JupyterLab answers only when the kernel is up, which takes long on a slow home folder.
CACHE_SECONDS = 15
SESSION_CHECK_SECONDS = 30
FORGET_SECONDS = 24 * 3600
# OpenSSL's X509_V_FLAG_NO_CHECK_TIME. A node whose clock is ahead makes certificates that are "not valid yet".
NO_CHECK_TIME = ssl.VerifyFlags(0x200000)

# Headers that belong to one connection, or that the other side has no business with.
DROPPED_REQUEST = {"host", "cookie", "authorization", "origin", "referer", "connection", "keep-alive", "upgrade", "te",
                   "trailer", "transfer-encoding", "proxy-authorization", "x-forwarded-for", "x-forwarded-proto",
                   "x-forwarded-host", "x-real-ip", "forwarded"}
DROPPED_RESPONSE = {"set-cookie", "connection", "keep-alive", "upgrade", "trailer", "transfer-encoding", "server", "date",
                    "access-control-allow-origin", "access-control-allow-credentials", "strict-transport-security"}


# ---------------------------------------------------------------------------
# The job
# ---------------------------------------------------------------------------


SCRIPT = r"""#!/bin/bash -l
# Made by D-aquila. Runs JupyterLab on this node until the time limit, or until the job is cancelled.
fail() { echo; echo "[D-aquila] $1" >&2; exit 1; }
own="$HOME/.d-aquila"
session="$own/jupyter/$SLURM_JOB_ID"

@SETUP@

find_lab() {
  local place
  for place in "$(command -v jupyter-lab 2>/dev/null)" "$own/jupyter-env/bin/jupyter-lab" \
      "$HOME"/{miniconda3,miniforge3,mambaforge,anaconda3,.local}/bin/jupyter-lab \
      /opt/{conda,miniconda3,miniforge3,anaconda3}/bin/jupyter-lab /usr/local/bin/jupyter-lab; do
    if [ -n "$place" ] && [ -x "$place" ]; then lab="$place"; return 0; fi
  done
  return 1
}

if ! find_lab; then
  [ "@INSTALL@" = yes ] || fail "JupyterLab을 찾지 못했습니다. Jupyter 열기에서 'JupyterLab이 없으면 내 홈 폴더에 설치'를 켜거나, 준비 명령에 module load나 conda activate를 적어 주세요."
  echo "[D-aquila] JupyterLab을 $own/jupyter-env 에 설치합니다. 처음 한 번만 몇 분 걸립니다."
  mkdir -p "$own"
  made=""
  for python in python3.{14,13,12,11,10,9} python3; do  # An old Python only gets an old JupyterLab.
    command -v "$python" >/dev/null && "$python" -m venv --clear "$own/jupyter-env" >/dev/null 2>&1 && made=1 && break
  done
  [ -n "$made" ] || fail "python3로 가상 환경을 만들지 못했습니다. 관리자에게 python3와 python3-venv 설치를 요청하세요."
  "$own/jupyter-env/bin/python" -m pip install --quiet --upgrade pip \
    && "$own/jupyter-env/bin/python" -m pip install --quiet jupyterlab \
    || { rm -rf "$own/jupyter-env"; fail "JupyterLab을 내려받지 못했습니다. 이 노드에서 인터넷(pypi.org)에 연결되는지 확인하세요."; }
  find_lab || fail "설치한 JupyterLab을 실행할 수 없습니다."
fi
export PATH="$(dirname "$lab"):$PATH"
echo "[D-aquila] $lab"

command -v openssl >/dev/null || fail "이 노드에 openssl이 없습니다. 관리자에게 설치를 요청하세요."
port=""
for _ in $(seq 50); do
  try=$((@LOW@ + (RANDOM * 32768 + RANDOM) % @COUNT@))
  if ! (exec 3<>"/dev/tcp/127.0.0.1/$try") 2>/dev/null; then port=$try; break; fi
done
[ -n "$port" ] || fail "빈 포트를 찾지 못했습니다."

before=$(umask)
umask 077
find "$own/jupyter" -mindepth 1 -maxdepth 1 -mtime +90 -exec rm -rf {} + 2>/dev/null
rm -rf "$session"
mkdir -p "$session" || fail "홈 폴더에 쓸 수 없습니다: $session"
trap 'rm -rf "$session"' EXIT
token=$(openssl rand -hex 24)
openssl req -x509 -newkey rsa:2048 -nodes -days 400 -subj "/CN=d-aquila-jupyter" \
  -keyout "$session/key.pem" -out "$session/cert.pem" 2>/dev/null || fail "인증서를 만들지 못했습니다."
cat > "$session/config.py" <<D_AQUILA_CONFIG
c.ServerApp.ip = "0.0.0.0"
c.ServerApp.port = $port
c.ServerApp.port_retries = 0
c.ServerApp.base_url = "/jupyter/$SLURM_JOB_ID/"
c.ServerApp.token = "$token"
c.ServerApp.password = ""
c.ServerApp.certfile = "$session/cert.pem"
c.ServerApp.keyfile = "$session/key.pem"
c.ServerApp.allow_remote_access = True
c.ServerApp.open_browser = False
D_AQUILA_CONFIG
{ echo "$port"; echo "$token"; cat "$session/cert.pem"; } > "$session/connection.tmp"
mv "$session/connection.tmp" "$session/connection"
umask "$before"

"$lab" --config="$session/config.py" --no-browser &
server=$!
trap 'kill "$server" 2>/dev/null' TERM INT
wait "$server"
"""


# What the script tells the user, between its quotes.
MESSAGES = re.compile(r'(?<=")[^"\n]*[가-힣][^"\n]*(?=")')


def _port_range() -> tuple[int, int]:
    match = re.fullmatch(r"\s*(\d+)\s*-\s*(\d+)\s*", PORTS)
    low, high = (int(match.group(1)), int(match.group(2))) if match else (0, 0)
    if not 1024 <= low <= high <= 65535:
        raise HTTPException(status_code=500, detail="D_AQUILA_JUPYTER_PORTS 값이 올바르지 않습니다. 20000-29999처럼 적어 주세요.")
    return low, high


def job_script(setup: str, install: bool, reader: str = "ko") -> str:
    """The batch script of a session. `reader` is the language of whoever will read what it prints."""
    low, high = _port_range()
    script = MESSAGES.sub(lambda match: language.say(match[0], reader), SCRIPT)
    commands = "\n".join(part.strip() for part in (SITE_SETUP, setup.replace("\r\n", "\n").replace("\r", "\n")) if part.strip())
    values = {"SETUP": commands, "INSTALL": "yes" if install else "no", "LOW": str(low), "COUNT": str(high - low + 1)}
    return re.sub(r"@(SETUP|INSTALL|LOW|COUNT)@", lambda match: values[match.group(1)], script)


# ---------------------------------------------------------------------------
# Where a session listens
# ---------------------------------------------------------------------------


class NotReady(Exception):
    """The session cannot be opened now. `state` says why and `detail` tells the user."""

    def __init__(self, state: str, detail: str):
        super().__init__(detail)
        self.state, self.detail = state, detail


@dataclass
class Target:
    address: str
    port: int
    token: str
    tls: ssl.SSLContext
    secret: str
    checked_at: float = 0.0
    client: Any = None

    @property
    def netloc(self) -> str:
        return f"[{self.address}]:{self.port}" if ":" in self.address else f"{self.address}:{self.port}"


@dataclass
class _Slot:
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    target: Target | None = None
    used_at: float = 0.0


_slots: dict[tuple[str, str], _Slot] = {}


def _node_address(node: str) -> str:
    """Resolve a compute node the way the server itself does. The name comes from Slurm, never from the user."""
    output = slurm_jobs.run_slurm(["scontrol", "show", "node", "-o", node], None)
    name = slurm_jobs.parse_job_fields(output.splitlines()[0] if output else "").get("NodeAddr") or node
    # JupyterLab listens on IPv4. A server that only knows its own name answers with IPv6 first.
    found = accounts.on_server(["getent", "ahostsv4", "--", name]).stdout.decode("utf-8", errors="replace").split()
    if found:
        return found[0]
    try:
        return socket.getaddrinfo(name, None, socket.AF_INET, socket.SOCK_STREAM)[0][4][0]
    except OSError as exc:
        raise NotReady("unreachable", f"계산 노드 {node}의 주소를 찾을 수 없습니다.") from exc


def _look_up(account: Account, job_id: str, known: Target | None) -> Target:
    rows = slurm_jobs.controller_jobs(job_id, account)
    job = rows[0] if rows else None
    if not job or job["user"] != account.name:
        raise NotReady("ended", "본인의 Jupyter 작업이 아니거나 이미 끝난 작업입니다.")
    if job["status"] in {"pending", "configuring", "requeued", "suspended"}:
        raise NotReady("waiting", "작업이 시작되기를 기다립니다.")
    if job["status"] != "running":
        raise NotReady("ended", "끝난 작업입니다. 새로 열어 주세요.")

    path = f"{account.home.rstrip('/')}/{FOLDER}/{job_id}/connection"
    try:
        secret = slurm_jobs.file_operation(account, "read", path, offset=0, limit=20000)["content"]
    except HTTPException as exc:
        if exc.status_code == 404:
            raise NotReady("starting", "계산 노드에서 JupyterLab을 준비하고 있습니다.") from exc
        raise
    if known and known.secret == secret:
        return known
    lines = secret.split("\n", 2)
    low, high = _port_range()
    if len(lines) < 3 or not re.fullmatch(r"\d{4,5}", lines[0]) or not low <= int(lines[0]) <= high or not re.fullmatch(r"[0-9a-f]{48}", lines[1]):
        raise NotReady("unreachable", "Jupyter 연결 정보가 올바르지 않습니다. 작업을 취소하고 새로 열어 주세요.")
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    tls.check_hostname = False  # The certificate itself is the proof, not the name in it.
    tls.verify_flags |= NO_CHECK_TIME
    try:
        tls.load_verify_locations(cadata=lines[2])
    except (ssl.SSLError, ValueError) as exc:
        raise NotReady("unreachable", "Jupyter 인증서를 읽을 수 없습니다. 작업을 취소하고 새로 열어 주세요.") from exc
    return Target(_node_address(job["nodelist"]), int(lines[0]), lines[1], tls, secret)


async def find_target(account: Account, job_id: str) -> Target:
    """Return where this user's session listens. Raises NotReady when it does not, or belongs to someone else."""
    if not re.fullmatch(r"[1-9][0-9]{0,11}", job_id):
        raise NotReady("ended", "작업 번호가 올바르지 않습니다.")
    await _forget_old_sessions()
    slot = _slots.setdefault((account.name, job_id), _Slot())
    slot.used_at = time.monotonic()
    async with slot.lock:
        if slot.target and slot.target.checked_at > time.monotonic() - CACHE_SECONDS:
            return slot.target
        old = slot.target
        try:
            slot.target = await run_in_threadpool(_look_up, account, job_id, old)
        except NotReady:
            _slots.pop((account.name, job_id), None)
            await _close(old)
            raise
        if old and old is not slot.target:
            await _close(old)
        slot.target.checked_at = time.monotonic()
        return slot.target


async def _forget_old_sessions() -> None:
    limit = time.monotonic() - FORGET_SECONDS
    for key, slot in list(_slots.items()):
        if slot.used_at < limit:
            _slots.pop(key, None)
            await _close(slot.target)


async def _close(target: Target | None) -> None:
    if target and target.client:
        await target.client.aclose()


def _client(target: Target) -> Any:
    import httpx

    if target.client is None:
        target.client = httpx.AsyncClient(
            base_url=f"https://{target.netloc}",
            verify=target.tls,
            trust_env=False,  # A proxy meant for the internet must not see this.
            timeout=httpx.Timeout(None, connect=CONNECT_SECONDS),
            limits=httpx.Limits(max_connections=100, max_keepalive_connections=20),
        )
    return target.client


def _causes(exc: BaseException | None) -> Iterator[BaseException]:
    while exc:
        yield exc
        for inner in getattr(exc, "exceptions", ()):
            yield from _causes(inner)
        exc = exc.__cause__ or exc.__context__


def _explain(exc: Exception) -> NotReady:
    """Tell a server that is still starting from one that cannot be reached."""
    causes = list(_causes(exc))
    if any(isinstance(cause, ssl.SSLError) for cause in causes):
        return NotReady("unreachable", "계산 노드에서 다른 프로그램이 응답했습니다. 작업을 취소하고 새로 열어 주세요.")
    if any(isinstance(cause, ConnectionRefusedError) for cause in causes):
        return NotReady("starting", "계산 노드에서 JupyterLab이 시작되고 있습니다.")
    return NotReady("unreachable", f"계산 노드에 연결하지 못했습니다. 관리자가 계산 노드의 방화벽에서 로그인 노드가 {PORTS} 포트에 접속하도록 허용해야 합니다.")


async def status(account: Account, job_id: str) -> dict[str, Any]:
    import httpx

    try:
        target = await find_target(account, job_id)
        try:
            answer = await _client(target).get(f"/jupyter/{job_id}/api", timeout=CONNECT_SECONDS)
        except (httpx.HTTPError, OSError) as exc:
            target.checked_at = 0.0
            raise _explain(exc) from exc
    except NotReady as exc:
        return {"state": exc.state, "detail": exc.detail, "url": ""}
    if answer.status_code != 200:
        return {"state": "starting", "detail": "계산 노드에서 JupyterLab이 시작되고 있습니다.", "url": ""}
    return {"state": "ready", "detail": "", "url": f"/jupyter/{job_id}/lab"}


# ---------------------------------------------------------------------------
# Passing requests on
# ---------------------------------------------------------------------------


def _raw_path(scope: Mapping[str, Any]) -> str:
    path = (scope.get("raw_path") or scope["path"].encode()).split(b"?")[0].decode("latin-1")
    query = scope.get("query_string", b"").decode("latin-1")
    return f"{path}?{query}" if query else path


async def pass_request(request: Request, target: Target) -> StreamingResponse:
    import httpx

    headers = [(name, value) for name, value in request.headers.items() if name.lower() not in DROPPED_REQUEST]
    headers.append(("authorization", f"token {target.token}"))
    has_body = "content-length" in request.headers or "transfer-encoding" in request.headers
    client = _client(target)
    outgoing = client.build_request(
        request.method, httpx.URL(f"https://{target.netloc}").copy_with(raw_path=_raw_path(request.scope).encode("latin-1")),
        headers=headers, content=request.stream() if has_body else None,
    )
    try:
        answer = await client.send(outgoing, stream=True)
    except (httpx.HTTPError, OSError) as exc:
        target.checked_at = 0.0
        raise _explain(exc) from exc

    async def body() -> AsyncIterator[bytes]:
        try:
            async for chunk in answer.aiter_raw():
                yield chunk
        finally:
            await answer.aclose()

    response = StreamingResponse(body(), status_code=answer.status_code)
    response.raw_headers = [
        (name.lower(), value) for name, value in answer.headers.raw if name.decode("latin-1").lower() not in DROPPED_RESPONSE
    ]
    return response


def wait_for_slow_kernels() -> None:
    """uvicorn drops a browser that is not let in within 10 seconds, and has no setting for it. A kernel may need longer."""
    try:
        from websockets.legacy.server import WebSocketServerProtocol
    except ImportError:  # Without it the web server has no live connections at all.
        return
    WebSocketServerProtocol.__init__.__kwdefaults__["open_timeout"] = 2 * SOCKET_SECONDS


wait_for_slow_kernels()


async def pass_websocket(browser: WebSocket, target: Target, still_allowed: Callable[[], bool]) -> None:
    from websockets.asyncio.client import connect
    from websockets.exceptions import ConnectionClosed, WebSocketException

    try:
        server = await connect(
            f"wss://{target.netloc}{_raw_path(browser.scope)}",
            ssl=target.tls,
            server_hostname="d-aquila-jupyter",
            additional_headers={"Authorization": f"token {target.token}"},
            subprotocols=browser.scope.get("subprotocols") or None,
            open_timeout=SOCKET_SECONDS,
            max_size=None,
            compression=None,
            proxy=None,
        )
    except (OSError, WebSocketException, asyncio.TimeoutError):
        target.checked_at = 0.0
        await browser.close(code=1011)
        return

    async def to_server() -> None:
        while True:
            message = await browser.receive()
            if message["type"] == "websocket.disconnect":
                return
            data = message.get("text")
            await server.send(data if data is not None else message.get("bytes") or b"")

    async def to_browser() -> None:
        async for data in server:
            await (browser.send_text(data) if isinstance(data, str) else browser.send_bytes(data))

    async def watch_session() -> None:
        while still_allowed():
            await asyncio.sleep(SESSION_CHECK_SECONDS)

    await browser.accept(subprotocol=server.subprotocol)
    tasks = [asyncio.create_task(work()) for work in (to_server, to_browser, watch_session)]
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            # A page or a kernel that went away is how these connections usually end.
            if task.exception() and not isinstance(task.exception(), (ConnectionClosed, WebSocketDisconnect, RuntimeError)):
                raise task.exception()
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await server.close()
        if browser.client_state is WebSocketState.CONNECTED:
            with contextlib.suppress(RuntimeError):  # The browser was first.
                await browser.close()
