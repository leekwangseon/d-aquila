"""Start the web server on the address that the settings name. The container runs this."""

import asyncio
import logging
import os
import sys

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
    "/api/history", "/api/hardware", "/api/gear", "/api/clusters", "/api/logs", "/api/audit", "/api/report?", "/api/jupyter/", "/api/health", "/api/auth/me",
    "/api/admin", "/api/alert-channels", "/api/access-model", "/api/discovery", "/api/prometheus/config", "/api/partitions", "/api/job-templates", "/api/backups?",
)


class NotLive(logging.Filter):
    """An open page repeats its questions all day, and every connected cluster sends its news every minute. Written down one by one
    they would fill the log. What went wrong is always written down, and so are changes and files that somebody fetched."""

    def filter(self, record: logging.LogRecord) -> bool:
        _client, method, path, _version, status = record.args if isinstance(record.args, tuple) and len(record.args) == 5 else ("",) * 5
        if status not in (200, 304):
            return True
        return not (str(path).startswith("/api/clusters/news") or (method in ("GET", "HEAD") and f"{path}?".startswith(REPEATED)))


class TwoDoors(uvicorn.Server):
    """The encrypted door, and the usual port beside it, which only shows the way there (see OnlyEncrypted). One program, so both see the same."""

    async def startup(self, sockets=None) -> None:
        await super().startup(sockets=sockets)
        if self.should_exit:
            return

        def protocol() -> asyncio.Protocol:
            return self.config.http_protocol_class(config=self.config, server_state=self.server_state, app_state=self.lifespan.state)

        log = logging.getLogger("uvicorn.error")
        try:
            self.servers.append(await asyncio.get_running_loop().create_server(protocol, self.config.host, TLS.plain, backlog=self.config.backlog))
        except OSError as exc:
            log.error(exc)
            await self.lifespan.shutdown()
            sys.exit(1)
        log.info("D-aquila answers with HTTPS on port %s, and sends there who comes to port %s", TLS.port, TLS.plain)


def run(program=app, port: int = 8000, **more) -> None:
    logging.getLogger("uvicorn.access").addFilter(NotLive())
    if not TLS.on:
        uvicorn.run(BehindAProxy(program), host=MODE.bind, port=port, proxy_headers=False, **more)
        return
    TLS.plain = port
    config = uvicorn.Config(BehindAProxy(OnlyEncrypted(program, TLS.port)), host=MODE.bind, port=TLS.port, proxy_headers=False, **more)
    config.load()
    config.ssl = TLS.context
    TwoDoors(config).run(sockets=[TLS.listener])


if __name__ == "__main__":
    run()
