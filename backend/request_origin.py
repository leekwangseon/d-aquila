"""Tell requests of D-aquila's own pages from those of other pages.

A browser sends the login cookie to every port of a server, whoever listens there. On a login
node any user can put a page on another port, and that page must not act as its visitor.
"""

from __future__ import annotations

from typing import Mapping
from urllib.parse import urlsplit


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
