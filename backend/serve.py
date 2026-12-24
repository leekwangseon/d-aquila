"""Start the web server on the address that the settings name. The container runs this."""

import logging

import uvicorn

from backend.d_aquila import app
from backend.mode import MODE
from backend.request_origin import BehindAProxy


class NotLive(logging.Filter):
    """An open page asks for the numbers of right now every second, and every connected cluster sends its news every minute.
    Written down one by one they would fill the log."""

    def filter(self, record: logging.LogRecord) -> bool:
        _client, _method, path, _version, status = record.args if isinstance(record.args, tuple) and len(record.args) == 5 else ("",) * 5
        return not (status == 200 and str(path).startswith(("/api/live", "/api/clusters/news")))


if __name__ == "__main__":
    logging.getLogger("uvicorn.access").addFilter(NotLive())
    uvicorn.run(BehindAProxy(app), host=MODE.bind, port=8000, proxy_headers=False)
