from __future__ import annotations

import asyncio
import errno
import hashlib
import heapq
import hmac
import html
import http.client
import json
import logging
import math
import os
import platform
import queue
import re
import secrets
import subprocess
import time
import urllib.parse
import urllib.request
import shutil
import socket
import threading
import urllib.error
from collections import Counter, OrderedDict, deque
from collections.abc import Callable, Collection, Iterable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager, contextmanager, suppress
from dataclasses import replace
from datetime import date, datetime, timedelta, tzinfo
from functools import partial
from pathlib import Path
from typing import Annotated, Any, Literal

import anyio.to_thread
import psutil
from fastapi import Cookie, FastAPI, HTTPException, Path as PathNumber, Query, Request, Response, WebSocket
from fastapi.concurrency import run_in_threadpool
from fastapi.encoders import jsonable_encoder
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.requests import ClientDisconnect
from starlette.routing import Match

from backend import accounts, alerts, care, certificates, clusters, copy_away, devices, disk_words, disks, drill, exchanged, file_transfer, filling, forms, gear, gear_days, gpu_makers, handover, happened, hardware, hears, host_mounts, incident, inside, inspection, jupyter, keeping, kept, kube, language, ledger, links, live, login_guard, lustre, mail_look, messages, metrics_history, naming, network, news, one_server, own_files, papers, parts, patience, planned, power, reach, readers, report, report_mail, request_origin, screens, service_days, services, shorter, sight, signs, slurm_jobs, snmp, spaces, sums, support, tasks, upkeep, version, watched, ways
from backend.language import Language
from backend.mode import MODE, web_address
from backend.own_files import keep_private, write_whole


ROOT = Path(__file__).resolve().parents[1]
GENERATED_DIR = keeping.data_folder(ROOT)
BROUGHT_BACK = keeping.finish(GENERATED_DIR)  # Before anything reads a file in there.
OWN_VERSION = version.of_folder(ROOT)
CONFIG_PATH = GENERATED_DIR / "d-aquila-config.json"
AUDIT_LOG_PATH = GENERATED_DIR / "audit.log"
HISTORY = metrics_history.History(GENERATED_DIR / "metrics.sqlite3")
SERVER_SAMPLER = metrics_history.ServerSampler()
RECENT = metrics_history.Recent()
CLUSTER_BOOK = clusters.Book(GENERATED_DIR / "clusters.sqlite3")
CLUSTER_SENDER = clusters.Sender()
PROMETHEUS_URL = os.getenv("D_AQUILA_PROMETHEUS_URL", "http://localhost:9090").rstrip("/")
ENABLE_SUBMIT = os.getenv("D_AQUILA_ENABLE_SUBMIT", "false").lower() in {"1", "true", "yes", "on"}
COMMAND_TIMEOUT = int(os.getenv("D_AQUILA_COMMAND_TIMEOUT", "10"))
AUTH_MODE = os.getenv("D_AQUILA_AUTH_MODE", "pam").lower()
IS_WINDOWS = platform.system().lower() == "windows"
if IS_WINDOWS and AUTH_MODE == "pam":
    AUTH_MODE = "disabled"
if MODE.monitor and AUTH_MODE == "disabled" and not MODE.local_only:
    raise SystemExit("Without a login, D-aquila may only listen on 127.0.0.1. Set D_AQUILA_BIND=127.0.0.1 or D_AQUILA_AUTH_MODE=pam.")
AUTH_SESSION_SECONDS = int(os.getenv("D_AQUILA_AUTH_SESSION_SECONDS", "28800"))
# Somebody put a program in front of D-aquila that encrypts the way.
BEHIND_HTTPS = os.getenv("D_AQUILA_COOKIE_SECURE", "false").lower() in {"1", "true", "yes", "on"}
SITE_NAME = os.getenv("D_AQUILA_SITE_NAME", "")
SITE_FACILITY = os.getenv("D_AQUILA_SITE_FACILITY", "")
SITE_LATITUDE = os.getenv("D_AQUILA_SITE_LATITUDE", "")
SITE_LONGITUDE = os.getenv("D_AQUILA_SITE_LONGITUDE", "")
# Asks a service on the internet. Where D-aquila only watches, it does so only when somebody wants that.
SITE_AUTO = os.getenv("D_AQUILA_SITE_AUTO", "false" if MODE.monitor else "true").lower() in {"1", "true", "yes", "on"}
# Where the way is encrypted it has another name. A browser keeps a cookie of an encrypted page from every other page, so with one name nobody could
# sign in any more after the encryption was switched off. And a page on another port of this server cannot put in one that begins like this.
SESSION_COOKIE = "__Host-d_aquila_session" if certificates.TLS.on else "d_aquila_session"
SESSIONS: dict[str, dict[str, Any]] = {}
LOGIN_GUARD = login_guard.LoginGuard()
RUNTIME_CONFIG: dict[str, Any] = {}
SITE_CACHE: dict[str, Any] = {"expires_at": 0.0, "value": None}
APPROVAL_LOCK = threading.Lock()
# For whoever changes the settings. Nothing that asks other servers may be done while somebody holds it.
SETTINGS_LOCK = threading.RLock()
# Pages about the servers themselves. People who only run jobs do not need them.
OPS_PATHS = {
    "/api/access-model",
    "/api/accounts",
    "/api/accounts/check",
    "/api/admin",
    "/api/alert-channels",
    "/api/audit",
    "/api/backups",
    "/api/backups/{name}",
    "/api/clusters",
    "/api/clusters/curves",
    "/api/clusters/settings",
    "/api/clusters/summary",
    "/api/discovery",
    "/api/gear",
    "/api/handover",
    "/api/history/nodes",
    "/api/history/troubles",
    "/api/incidents",
    "/api/incidents/{name}",
    "/api/incidents/{name}/facts",
    "/api/inspection",
    "/api/ipmi",
    "/api/live/nodes",
    "/api/logs",
    "/api/news",
    "/api/papers/{kind}",
    "/api/papers/{kind}/{number}",
    "/api/papers/handover/{number}/changes",
    "/api/papers/handover/{number}/excel",
    "/api/parts",
    "/api/parts-log",
    "/api/prometheus/config",
    "/api/readers",
    "/api/report",
    "/api/report.xlsx",
    "/api/report/settings",
    "/api/screens",
    "/api/servers/{name}",
    "/api/servers/{name}/past",
    "/api/services",
    "/api/services/history",
    "/api/kubernetes",
    "/api/kubernetes/settings",
    "/api/support",
    "/api/targets",
    "/api/tls",
}


@asynccontextmanager
async def lifespan(_app: FastAPI):
    # Every address waits in a thread of its own. When something hangs, the others need one all the same.
    anyio.to_thread.current_default_thread_limiter().total_tokens = 100
    if MODE.collects:
        keep_added_targets()
    if not IS_WINDOWS:
        host_mounts.start_watching(accounts.host_root())
        server_file("/proc/1/mounts")  # What Docker laid over the folders of the server is only known now. Later the server may have lost what is still seen there.
    NEWS.begin(fresh=not any(path.exists() for path in (CONFIG_PATH, own_files.copy_of(CONFIG_PATH), AUDIT_LOG_PATH)))
    metrics_history.start(HISTORY, collect_metrics)
    live.start(LIVE)
    WATCHER.start()
    KEEPER.start()
    MONTHLY.start()
    INCIDENTS.start()
    BACKUPS.start()
    support.HEARD.listen()
    SERVICES.start()
    KUBE.start()
    if BROUGHT_BACK is not None:
        audit("backup.restore", None, {"made": BROUGHT_BACK.get("made"), "before": BROUGHT_BACK.get("before")})
    threading.Thread(target=send_events, name="event-messages", daemon=True).start()
    threading.Thread(target=tell_centers, name="cluster-news", daemon=True).start()
    yield
    TASKS.settle()
    if not IS_WINDOWS:
        TURNS.leave(disks.web(3), 4)


# Without the pages that list every address to whoever asks. Nobody here needs them.
app = FastAPI(title="D-aquila API", version="0.1.0", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
if MODE.monitor and AUTH_MODE == "disabled":
    # Nobody has to log in, so the way here is all that keeps others out. A page on the internet can give its own
    # name the address 127.0.0.1 and would then be let in by the browser of whoever reads it.
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1"])
elif AUTH_MODE == "disabled":
    # The same for whoever opens it to other PCs on purpose, which is only done with an address in numbers or the name of this server.
    app.add_middleware(request_origin.KnownHosts, names=[socket.gethostname(), *os.getenv("D_AQUILA_ALLOWED_HOSTS", "").split(",")], signed=(clusters.PATH, tasks.PATH))


def page_asked_for(scope: dict[str, Any]) -> str:
    """The page that will be opened, by the name that it has on our lists. Several addresses can lead to the same page, so a check never looks at the address itself."""
    return next((route.path for route in app.router.routes if route.matches(scope)[0] == Match.FULL), "")


def refuse_reader(page: str, token: str | None, method: str = "GET") -> JSONResponse | None:
    user = looker(token)
    if not user:
        return JSONResponse({"detail": "로그인이 필요합니다."}, status_code=401)
    if screens.is_screen(user) and not (method in {"GET", "HEAD"} and page in screens.PAGES):
        return JSONResponse({"detail": "벽에 거는 TV에서는 볼 수 없습니다."}, status_code=403)
    if page in OPS_PATHS and not has_permission(user, "ops.view"):
        return JSONResponse({"detail": "운영 담당자만 볼 수 있습니다."}, status_code=403)
    return None


@app.exception_handler(OSError)
async def could_not_write(_request: Request, exc: OSError) -> JSONResponse:
    """A setting that cannot be saved on a full disk is no riddle: say what is wrong. Everything else goes on being an error of the program."""
    if own_files.is_full(exc):
        return JSONResponse({"detail": "저장하지 못했습니다. D-aquila가 있는 저장 공간이 가득 찼습니다. 공간을 비운 뒤 다시 시도하세요."}, status_code=507)
    if own_files.is_read_only(exc):
        return JSONResponse({"detail": "저장하지 못했습니다. D-aquila가 있는 디스크가 읽기 전용입니다."}, status_code=507)
    raise exc


@app.exception_handler(forms.Clash)
def both_changed_it(_request: Request, clash: forms.Clash) -> JSONResponse:
    return JSONResponse(jsonable_encoder(clash.answer()), status_code=409)


@app.middleware("http")
async def auth_middleware(request: Request, call_next):
    # Not request.url: that is put together with the Host header, in which everybody can write what he likes.
    path = request.scope["path"]
    changes = request.method not in {"GET", "HEAD", "OPTIONS"}
    if changes and not request_origin.same_origin(request.headers):
        return JSONResponse({"detail": request_origin.REFUSAL, "message": request_origin.REFUSAL}, status_code=403)
    # The news of another cluster is signed, and the address of a task has a key in it. Both are checked where they arrive.
    public_paths = {"/api/health", "/api/auth/login", "/api/auth/logout", "/api/auth/me", "/api/auth/screen", clusters.PATH}
    if path.startswith("/api/"):
        # Asks the server for the groups of this person. An LDAP server that is slow must not hold up everybody else.
        refusal = None if path in public_paths or path.startswith(tasks.PATH) else await run_in_threadpool(refuse_reader, page_asked_for(request.scope), request.cookies.get(SESSION_COOKIE), request.method)
        response = refusal or await call_next(request)
        response.headers["X-Aquila-Page"] = PAGE_MARK
        return response
    response = await call_next(request)
    if is_kept(path):
        # The browser keeps it, and asks every time whether it is still the same. So nobody sees an old one, and nobody waits for one that he has.
        response.headers["Cache-Control"] = "private, no-cache"
    elif not path.startswith("/jupyter/"):
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
        response.headers["Pragma"] = "no-cache"
    if not path.startswith("/jupyter/"):
        # On a login node another user can have a page on another port. It must not show this one without a frame around it and let somebody click there.
        response.headers["X-Frame-Options"] = "SAMEORIGIN"
        response.headers["Content-Security-Policy"] = "frame-ancestors 'self'"
    return response


def longest_body(path: str) -> int | None:
    """So many bytes may arrive there. None: whoever reads it has a limit of his own."""
    if path in {"/api/files/content", clusters.PATH} or path.startswith("/jupyter/"):
        return None
    # The places of some thousand servers in the racks are the longest that the page ever sends.
    return 64 * 1024 if path in {"/api/auth/login", "/api/auth/screen"} else 4 * 1024 * 1024


app.add_middleware(shorter.Shorter)
app.add_middleware(request_origin.ShortBodies, most=longest_body)
app.add_middleware(request_origin.PlainRequests)


class SubmitRequest(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    partition: str = Field(min_length=1, max_length=80)
    cpu: int = Field(ge=1, le=1024)
    gpu: int = Field(ge=0, le=16)
    memory: str = Field(min_length=1, max_length=32)
    memory_per: Literal["node", "cpu", "gpu"] = "node"
    time: str = Field(min_length=1, max_length=32)
    script: str = Field(min_length=1, max_length=slurm_jobs.MAX_SCRIPT_BYTES)
    gpu_type: str = Field(default="", max_length=60)
    nodes: int | None = Field(default=None, ge=1, le=10000)
    ntasks: int | None = Field(default=None, ge=1, le=1000000)
    array: str = Field(default="", max_length=200)
    account: str = Field(default="", max_length=120)
    qos: str = Field(default="", max_length=120)
    dependency: str = Field(default="", max_length=400)
    workdir: str = Field(default="", max_length=1000)
    output: str = Field(default="", max_length=1000)
    template_id: str = Field(default="", max_length=80)
    # Where to write when the job fails. Empty: nobody is told.
    notify_email: str = Field(default="", max_length=254)
    # The language of the screen that this came from, for that mail.
    language: Language = "en"


class JupyterRequest(BaseModel):
    partition: str = Field(min_length=1, max_length=80)
    cpu: int = Field(ge=1, le=1024)
    gpu: int = Field(ge=0, le=16)
    memory: str = Field(min_length=1, max_length=32)
    time: str = Field(min_length=1, max_length=32)
    gpu_type: str = Field(default="", max_length=60)
    account: str = Field(default="", max_length=120)
    qos: str = Field(default="", max_length=120)
    workdir: str = Field(default="", max_length=1000)
    setup: str = Field(default="", max_length=4000)
    install: bool = False
    language: Language = "en"


class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=120)
    password: str = Field(min_length=1, max_length=4096)


class JobCancelRequest(BaseModel):
    reason: str = Field(default="", max_length=240)


class FolderRequest(BaseModel):
    path: str = Field(min_length=1, max_length=4096)


class FileMoveRequest(BaseModel):
    path: str = Field(min_length=1, max_length=4096)
    new_path: str = Field(min_length=1, max_length=4096)


class FileDeleteRequest(BaseModel):
    path: str = Field(min_length=1, max_length=4096)
    recursive: bool = False


class JobActionRequest(BaseModel):
    action: str = Field(min_length=1, max_length=20)
    reason: str = Field(default="", max_length=240)


class JobPolicyRequest(BaseModel):
    enabled: bool = False
    allowed_partitions: list[str] = Field(default_factory=list)
    max_cpu: int = Field(default=64, ge=1, le=4096)
    max_gpu: int = Field(default=8, ge=0, le=128)
    max_memory_gb: int = Field(default=256, ge=1, le=4096)
    max_time_hours: int = Field(default=24, ge=1, le=24 * 30)
    allow_custom_script: bool = True
    auto_submit_approved: bool = False
    before: dict[str, Any] | None = None  # What the form was filled with. See forms.py.


class WatchedServersRequest(BaseModel):
    node_targets: list[str] = Field(default_factory=list)
    dcgm_targets: list[str] = Field(default_factory=list)
    ipmi_targets: list[str] = Field(default_factory=list)
    # The lists as the screen showed them before they were changed.
    before: dict[str, list[str]] | None = None


class AddressRequest(BaseModel):
    url: str = Field(default="", max_length=300)
    before: dict[str, Any] | None = None


class SiteRequest(BaseModel):
    name: str = Field(default="", max_length=80)
    facility: str = Field(default="", max_length=80)
    before: dict[str, Any] | None = None


class AccessModelRequest(BaseModel):
    admin_users: list[str] = Field(default_factory=list)
    operator_users: list[str] = Field(default_factory=list)
    viewer_users: list[str] = Field(default_factory=list)
    admin_groups: list[str] = Field(default_factory=list)
    operator_groups: list[str] = Field(default_factory=list)
    viewer_groups: list[str] = Field(default_factory=list)
    permissions: dict[str, list[str]] = Field(default_factory=dict)
    before: dict[str, Any] | None = None


class JobTemplateRequest(BaseModel):
    # Which one to change. Empty: a new one, or the one of the same name.
    id: str = Field(default="", max_length=80)
    name: str = Field(min_length=1, max_length=120)
    partition: str = Field(min_length=1, max_length=80)
    cpu: int = Field(ge=1, le=4096)
    gpu: int = Field(ge=0, le=128)
    memory: str = Field(min_length=1, max_length=32)
    time: str = Field(min_length=1, max_length=32)
    script: str = Field(min_length=1, max_length=20000)
    requires_approval: bool = True
    before: dict[str, Any] | None = None


class ApprovalRequest(BaseModel):
    template_id: str = Field(min_length=1, max_length=80)
    parameters: dict[str, Any] = Field(default_factory=dict)


class ApprovalDecisionRequest(BaseModel):
    action: str = Field(min_length=1, max_length=20)
    comment: str = Field(default="", max_length=500)


class TelegramChat(BaseModel):
    id: str = Field(min_length=1, max_length=64, pattern=r"^(-?\d+|@\w+)$")
    name: str = Field(default="", max_length=200)


class TelegramRequest(BaseModel):
    # Empty: the one that is saved.
    token: str = Field(default="", max_length=200)


class AlertLimits(BaseModel):
    gpu: int
    storage: int
    room: int


class PlaceRequest(BaseModel):
    """One more place that hears of problems, or only of some kinds of them. See ways.py."""

    name: str = Field(default="", max_length=40)
    way: Literal[ways.PLACES]
    mails: list[str] = Field(default_factory=list, max_length=20)
    url: str = Field(default="", max_length=2000)
    chats: list[TelegramChat] = Field(default_factory=list, max_length=20)
    groups: list[Literal[tuple(ways.GROUPS)]] = Field(default_factory=list)
    urgent: bool = False


class AlertChannelsRequest(BaseModel):
    webhook_url: str = Field(default="", max_length=2000)
    slack_webhook_url: str = Field(default="", max_length=2000)
    teams_webhook_url: str = Field(default="", max_length=2000)
    # Empty: as before. None: forget it.
    telegram_token: str | None = Field(default="", max_length=200)
    telegram_chats: list[TelegramChat] = Field(default_factory=list, max_length=20)
    smtp_host: str = Field(default="", max_length=200)
    smtp_port: int = Field(default=587, ge=1, le=65535)
    smtp_username: str = Field(default="", max_length=200)
    smtp_password: str = Field(default="", max_length=500)
    smtp_from: str = Field(default="", max_length=200)
    smtp_tls: bool = True
    smtp_verify: bool = True
    email_recipients: list[str] = Field(default_factory=list)
    enabled_events: list[str] = Field(default_factory=list)
    # The ways that only tell what cannot wait until tomorrow.
    urgent_only: list[Literal[tuple(messages.CHANNELS)]] = Field(default_factory=list)
    # Where a message leads to, and where this server tells every minute that it is alive.
    page_url: str = Field(default="", max_length=500)
    alive_url: str = Field(default="", max_length=2000)
    language: Language = "ko"
    # None: as before, for a page from before an update.
    limits: AlertLimits | None = None
    remind: bool | None = None
    # Minutes until what nobody took is told once more. 0: never.
    again: Literal[(0, *hears.WAITS)] | None = None
    # Who hears of it when nobody takes it after the second time either.
    next_name: str | None = Field(default=None, max_length=60)
    next_mails: list[str] | None = Field(default=None, max_length=20)
    next_chats: list[TelegramChat] | None = Field(default=None, max_length=20)
    next_after: Literal[hears.WAITS] | None = None
    # What is not urgent waits for the end of these hours.
    quiet: bool | None = None
    quiet_from: int | None = Field(default=None, ge=0, le=23)
    quiet_to: int | None = Field(default=None, ge=0, le=23)
    quiet_weekend: bool | None = None
    # How often it says that all is well. "": never.
    calm: Literal[("", *ways.CALM)] | None = None
    places: dict[Annotated[str, Field(pattern=f"^{ways.PLACE.pattern}$")], PlaceRequest] | None = Field(default=None, max_length=ways.MOST_PLACES)
    before: dict[str, Any] | None = None


class TakeRequest(BaseModel):
    key: str = Field(min_length=1, max_length=1000)
    on: bool


class DrillRequest(BaseModel):
    server: str = Field(max_length=255)
    to: list[dict[str, str]] = Field(max_length=100)  # Who gets a message, as the page said.


class PauseRequest(BaseModel):
    server: str = Field(max_length=255)  # "" is everything, so nobody may leave it out by mistake.
    until: float
    why: str = Field(default="", max_length=care.LONGEST_WHY)


class IgnoreRequest(BaseModel):
    key: str = Field(max_length=600)
    everywhere: bool


class WatchRequest(BaseModel):
    server: str = Field(max_length=255)  # "" is every server.
    what: str = Field(max_length=300)


class ClearRequest(BaseModel):
    until: float = Field(ge=0, allow_inf_nan=False)  # When the list came that somebody saw. 0 puts everything back.


class StorageLimitRequest(BaseModel):
    place: str = Field(min_length=1, max_length=1100)
    limit: int | None  # None: the same as for all. 0: nobody wants to hear how full it is.
    before: dict[str, Any] | None = None


class ResumeRequest(BaseModel):
    id: str = Field(min_length=1, max_length=64)


class PlanRequest(BaseModel):
    id: str = Field(default="", max_length=40)
    name: str = Field(max_length=200)
    everything: bool  # So that nobody chooses all servers by choosing none.
    servers: list[Annotated[str, Field(max_length=255)]] = Field(default_factory=list, max_length=planned.MOST_SERVERS)
    more: str = Field(default="", max_length=2000)  # Typed names, also as gpu[01-16].
    repeat: Literal[planned.REPEATS] = ""
    days: list[Annotated[int, Field(ge=0, le=6)]] = Field(default_factory=list, max_length=7)  # From Monday on.
    nth: int = Field(default=0, ge=0, le=planned.LAST)
    begin: str = Field(max_length=16)
    end: str = Field(max_length=16)


class PlanTimeRequest(BaseModel):
    id: str = Field(min_length=1, max_length=40)
    key: str = Field(max_length=16)
    skip: bool = True


class CheckRequest(BaseModel):
    id: Literal[upkeep.CHECKS]
    on: bool


class VersionRequest(BaseModel):
    kind: Literal[upkeep.VERSIONS]
    model: str = Field(default="", max_length=120)
    # Empty: the version that most servers have.
    version: str = Field(default="", max_length=120)
    before: dict[str, Any] | None = None


class WarrantyRow(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    tag: str = Field(default="", max_length=80)
    until: date | Literal[""] = ""


class WarrantyRequest(BaseModel):
    servers: list[WarrantyRow] = Field(default_factory=list, max_length=20000)
    others: list[WarrantyRow] = Field(default_factory=list, max_length=2000)
    before: dict[str, Any] | None = None


class ReportNoteRequest(BaseModel):
    begin: date
    end: date
    text: str = Field(default="", max_length=8000)
    before: dict[str, Any] | None = None


class IncidentText(BaseModel):
    text: str = Field(max_length=8000)
    rev: int = Field(ge=0, le=10**9)  # Which one it was made out of.


class IncidentLine(BaseModel):
    id: str = Field(pattern=r"^[0-9a-z]{8,32}$")
    when: str = Field(pattern=r"^\d{4}-\d\d-\d\dT\d\d:\d\d$")
    text: str = Field(min_length=1, max_length=1000)


class IncidentRequest(BaseModel):
    """Only what somebody changed in the report about a trouble."""

    texts: dict[str, IncidentText] = Field(default_factory=dict, max_length=10)
    add: list[IncidentLine] = Field(default_factory=list, max_length=20)
    remove: list[str] = Field(default_factory=list, max_length=100)
    together: dict[str, bool] = Field(default_factory=dict, max_length=incident.MOST_TOGETHER)


class ReportMail(BaseModel):
    """When one kind of report goes out, and to whom. Without anybody of its own it goes to all."""

    when: Literal["off", "day", "week", "month"] = "off"
    hour: int = Field(default=report_mail.HOUR, ge=0, le=23)
    to: list[str] = Field(default_factory=list, max_length=50)


class ReportSettingsRequest(BaseModel):
    """What stands on the cover, what a kWh costs, and who gets which report. Whoever knows only the one switch from before sends no "mails"."""

    customer: str = Field(default="", max_length=120)
    company: str = Field(default="", max_length=120)
    person: str = Field(default="", max_length=120)
    phone: str = Field(default="", max_length=60)
    price: float | None = Field(default=None, ge=0, le=100000, allow_inf_nan=False)
    monthly: bool = False
    recipients: list[str] = Field(default_factory=list, max_length=50)
    language: Language = "ko"
    mails: dict[Literal["whole", "check", "devices", "usage"], ReportMail] | None = None
    before: dict[str, Any] | None = None


class ReportTestRequest(ReportSettingsRequest):
    kind: Literal["whole", "check", "devices", "usage"] = "whole"


def default_policy() -> dict[str, Any]:
    return {
        "enabled": ENABLE_SUBMIT,
        "allowed_partitions": [],
        "max_cpu": 64,
        "max_gpu": 8,
        "max_memory_gb": 256,
        "max_time_hours": 24,
        "allow_custom_script": True,
        "auto_submit_approved": False,
    }


def default_permission_matrix() -> dict[str, list[str]]:
    return {
        "dashboard.view": ["admin", "operator", "viewer", "user"],
        "ops.view": ["admin", "operator", "viewer"],
        "jobs.view": ["admin", "operator", "viewer", "user"],
        "jobs.submit": ["admin", "operator", "user"],
        "jobs.cancel": ["admin", "operator"],
        "files.manage": ["admin", "operator", "user"],
        "jobs.policy.manage": ["admin"],
        "templates.manage": ["admin", "operator"],
        "approvals.request": ["admin", "operator", "viewer", "user"],
        "approvals.decide": ["admin", "operator"],
        "prometheus.manage": ["admin", "operator"],
        "facility.manage": ["admin", "operator"],
        "racks.view": ["admin", "operator", "viewer", "user"],
        "racks.arrange": ["admin"],
        "alerts.manage": ["admin"],
        "alerts.care": ["admin", "operator"],
        "access.manage": ["admin"],
        "admin.manage": ["admin"],
    }


def complete_permissions(stored: dict[str, list[str]]) -> dict[str, list[str]]:
    """Bring a saved permission table up to date, so the settings screen shows what really applies."""
    if stored and "files.manage" not in stored and not any("user" in roles for roles in stored.values()):
        # Saved before the "user" role existed. Such accounts were viewers, so they keep
        # what viewers may do, and submitting stays as the administrator left it.
        stored = {
            key: [*roles, "user"]
            if key in {"dashboard.view", "jobs.view", "approvals.request"} and "viewer" in roles
            else roles
            for key, roles in stored.items()
        }
    return {**default_permission_matrix(), **stored}


def default_access_model() -> dict[str, Any]:
    return {
        "admin_users": ["root"],
        "operator_users": [],
        "viewer_users": [],
        "admin_groups": ["root", "wheel"],
        "operator_groups": [],
        "viewer_groups": [],
        "permissions": default_permission_matrix(),
    }


def default_templates() -> list[dict[str, Any]]:
    return [
        {
            "id": "cpu-basic",
            "name": "CPU 기본 작업",
            "partition": "cpu",
            "cpu": 4,
            "gpu": 0,
            "memory": "16G",
            "time": "02:00:00",
            "script": "#!/bin/bash\nhostname\ndate\n",
            "requires_approval": True,
        },
        {
            "id": "gpu-basic",
            "name": "GPU 기본 작업",
            "partition": "gpu",
            "cpu": 8,
            "gpu": 1,
            "memory": "64G",
            "time": "04:00:00",
            "script": "#!/bin/bash\nnvidia-smi\nhostname\ndate\n",
            "requires_approval": True,
        },
    ]


def default_facility_layout() -> dict[str, Any]:
    return {
        "rooms": [{"id": "room-a", "name": "Data Hall A", "floor": "2F"}],
        "racks": [{"id": "rack-a01", "name": "Rack A01", "room_id": "room-a", "units": 42, "pdu_watts": 6000}],
        "devices": [],
        "pdu": {"capacityWatts": 6000, "allocatedWatts": 0},
    }


def default_alert_channels() -> dict[str, Any]:
    return {
        "webhook_url": "",
        "slack_webhook_url": "",
        "teams_webhook_url": "",
        "telegram_token": "",
        "telegram_chats": [],
        "smtp_host": "",
        "smtp_port": 587,
        "smtp_username": "",
        "smtp_password": "",
        "smtp_from": "",
        "smtp_tls": True,
        "smtp_verify": True,
        "email_recipients": [],
        "enabled_events": [*alerts.PROBLEMS, "approval.request"],
        "known_problems": sorted(alerts.PROBLEMS),
        "urgent_only": list(messages.MESSENGERS),
        "limits": alerts.Limits().numbers(),
        "remind": True,
        "again": 30,
        "next_name": "",
        "next_mails": [],
        "next_chats": [],
        "next_after": 30,
        "quiet": False,
        "quiet_from": 22,
        "quiet_to": 8,
        "quiet_weekend": False,
        "calm": "",
        "places": {},
        "page_url": "",
        "alive_url": "",
        "language": "ko",
    }


def default_upkeep() -> dict[str, Any]:
    return {"firmware_baseline": {}, "warranty_inventory": [], "compliance_rules": []}


def default_report() -> dict[str, Any]:
    return {"customer": "", "company": "", "person": "", "phone": "", "price": None, "monthly": False, "recipients": [], "language": "ko"}


# What can be told on Windows, which has neither Slurm nor Prometheus.
ON_WINDOWS = ("gpu.failed", "gpu.hot", "disk.full", "ups.power", "gear.failed", "gear.down", "link.down", *services.KINDS, *tasks.KINDS, "aquila.trouble", "cluster.silent", "cluster.problem", "warranty.ends")


def complete_alert_channels(stored: dict[str, Any]) -> dict[str, Any]:
    """Bring saved alert settings up to date. Kinds of problems that did not exist yet when they were saved are switched on."""
    if "urgent_only" not in stored:
        # Where somebody reads the messages already, everything goes on as before.
        stored = {**stored, "urgent_only": [name for name in messages.MESSENGERS if not messages.is_ready(name, stored)]}
    usual = {**default_alert_channels(), "again": 0}  # Who worked with D-aquila before this was there has to switch it on.
    known = stored.get("known_problems")
    if not known:
        if not messages.mail_ready(stored) and not messages.channels_in_use(stored):
            # Nobody chose anything yet. The old defaults would send a mail for every job.
            return {**usual, **stored, "enabled_events": usual["enabled_events"]}
        # Before the watching existed, only these two could be chosen, and nothing ever sent them.
        known = ["node.down", "target.down"]
    events = list(stored.get("enabled_events") or [])
    # Kinds that the screen does not show stay in the list. They do not mean that somebody wants to hear anything.
    if any(kind in alerts.PROBLEMS and not kind.startswith("cluster.") and (not IS_WINDOWS or kind in ON_WINDOWS) for kind in events):
        events += [kind for kind in alerts.PROBLEMS if kind not in known]
    return {**usual, **stored, "enabled_events": events, "known_problems": sorted(alerts.PROBLEMS)}


def cleared_before(saved: Any) -> dict[str, Any]:
    """When somebody cleared the list of what is over. Without a time in it, it would hide everything."""
    return saved if isinstance(saved, dict) and isinstance(saved.get("until"), (int, float)) else {}


def chosen_prometheus(saved: dict[str, Any]) -> dict[str, Any]:
    """What an administrator set on the settings screen.

    The address of the installation is not part of it, because the installer may find another one with the next update.
    Older versions wrote that address down along with any other setting.
    """
    if set(saved) <= {"url"} or saved.get("url") == PROMETHEUS_URL:
        return {key: value for key, value in saved.items() if key != "url"}
    return saved


def load_runtime_config() -> dict[str, Any]:
    GENERATED_DIR.mkdir(parents=True, exist_ok=True)
    if not CONFIG_PATH.exists() and not own_files.copy_of(CONFIG_PATH).exists():
        return {
            "prometheus": {},
            "job_policy": default_policy(),
            "access_model": default_access_model(),
            "job_templates": default_templates(),
            "approvals": [],
            "facility_layout": default_facility_layout(),
            "alert_channels": default_alert_channels(),
            "admin_lifecycle": default_upkeep(),
            "ondemand_url": None,
            "prometheus_read_url": "",
            "site": {},
            "storage_arrays": [],
            "unwatched": [],
            "troubles_cleared": {},
            "storage_limits": {},
            "server_notes": {},
            "gear": [],
            "services": [],
            "kubernetes": [],
            "tasks": [],
            "readers": [],
            "screens": [],
            "planned_work": [],
            "report": default_report(),
            "clusters": [],
            "centers": [],
            "installation": "",
        }
    settings, source = own_files.read_settings(CONFIG_PATH, complete_settings)
    if source:
        settings["restored"] = {"from": source, "time": time.time()}
    else:
        own_files.keep_copy(CONFIG_PATH)
    return settings


def complete_settings(data: dict[str, Any]) -> dict[str, Any]:
    """What the settings file says, and for all that it does not say what is usual."""
    access_model = {**default_access_model(), **(data.get("access_model") or {})}
    access_model["permissions"] = complete_permissions(access_model.get("permissions") or {})
    return {
        "prometheus": chosen_prometheus(data.get("prometheus") or {}),
        "job_policy": {**default_policy(), **(data.get("job_policy") or {})},
        "access_model": access_model,
        "job_templates": default_templates() if data.get("job_templates") is None else data["job_templates"],
        "approvals": data.get("approvals") or [],
        "facility_layout": {**default_facility_layout(), **(data.get("facility_layout") or {})},
        "alert_channels": complete_alert_channels(data.get("alert_channels") or {}),
        "admin_lifecycle": {**default_upkeep(), **(data.get("admin_lifecycle") or {})},
        "ondemand_url": data.get("ondemand_url"),
        "prometheus_read_url": data.get("prometheus_read_url") or "",
        "site": data.get("site") or {},
        "storage_arrays": data.get("storage_arrays") or [],
        "unwatched": data.get("unwatched") or [],
        "troubles_cleared": cleared_before(data.get("troubles_cleared")),
        "storage_limits": dict(data.get("storage_limits") or {}),
        "server_notes": dict(data.get("server_notes") or {}),
        "gear": data.get("gear") or [],
        "services": data.get("services") or [],
        "kubernetes": data.get("kubernetes") or [],
        "tasks": data.get("tasks") or [],
        "readers": data.get("readers") or [],
        "screens": data.get("screens") or [],
        "planned_work": data.get("planned_work") or [],
        "report": {**default_report(), **(data.get("report") or {})},
        "clusters": clusters.kept_rows(data.get("clusters")),
        "centers": clusters.kept_rows(data.get("centers")),
        "installation": str(data.get("installation") or ""),
        "restored": dict(data.get("restored") or {}),  # When the file was damaged and the settings came from its copy.
    }


def save_runtime_config() -> None:
    # A policy that nobody changed is not written down. D_AQUILA_ENABLE_SUBMIT would otherwise only count until the first setting is saved.
    with SETTINGS_LOCK:  # Of two at once, the older text would otherwise be the last one in the file.
        kept = {key: value for key, value in RUNTIME_CONFIG.items() if key != "job_policy" or value != default_policy()}
        own_files.save_settings(CONFIG_PATH, json.dumps(kept, ensure_ascii=False, indent=2))


@contextmanager
def changing_settings(*names: str) -> Iterator[None]:
    """One form at a time, so that what is read in here is still true when it is written.

    What cannot be written down does not count either. It would work until the next start, and then be gone without a word.
    """
    with SETTINGS_LOCK:
        before = {name: RUNTIME_CONFIG[name] for name in names if name in RUNTIME_CONFIG}
        try:
            yield
        except OSError:
            for name in names:
                RUNTIME_CONFIG.pop(name, None)
            RUNTIME_CONFIG.update(before)
            with suppress(OSError):
                save_runtime_config()  # They stand in the file already when it was something after them that could not be written.
            raise


def after_others(request: Any, now: dict[str, Any], shown: Callable[[], Any], together: Iterable[tuple[str, ...]] = ()) -> Any:
    """The form with what somebody else saved in it meanwhile. Where both changed the same, it is not saved and the page asks (forms.Clash)."""
    if request.before is None:
        return request
    join = forms.Join()
    values = join.fields(request.model_dump(exclude_unset=True, exclude={"before"}), request.before, now, together=together)
    if join.clashes:
        raise forms.Clash(join.clashes, values, shown)
    return with_values(request, values)


def with_values(request: Any, values: dict[str, Any]) -> Any:
    try:
        return type(request)(**values)
    except ValueError:  # Something older or longer stands in the settings than the form would take.
        return request.model_copy(update=values)


def prometheus_base_url() -> str:
    # Each has its own address. The one of D-aquila's own Prometheus says nothing about the one that somebody else runs.
    chosen = (RUNTIME_CONFIG.get("prometheus") or {}).get("url") if MODE.collects else RUNTIME_CONFIG.get("prometheus_read_url")
    return str(chosen or PROMETHEUS_URL).rstrip("/")


def ondemand_url() -> str:
    """Where jobs are submitted instead. The settings screen has the last word, also when somebody emptied the field there."""
    chosen = RUNTIME_CONFIG.get("ondemand_url")
    return MODE.ondemand_url if chosen is None else str(chosen)


AUDIT = own_files.Lines()


def audit(action: str, user: str | None = None, detail: dict[str, Any] | None = None, status: str = "ok") -> None:
    entry = {
        "time": datetime.now().astimezone().isoformat(timespec="seconds"),
        "user": user or "system",
        "action": action,
        "status": status,
        "detail": detail or {},
    }
    AUDIT.add(AUDIT_LOG_PATH, json.dumps(entry, ensure_ascii=False))


RUNTIME_CONFIG = load_runtime_config()
if RUNTIME_CONFIG.get("restored", {}).get("time") and not CONFIG_PATH.exists():
    try:
        save_runtime_config()
    except OSError as exc:
        alerts.log.warning("Could not write the settings: %s", exc)


def user_groups(username: str | None) -> set[str]:
    if not username or IS_WINDOWS:
        return set()
    try:
        account = accounts.find(username)
    except Exception:
        return set()
    return set(account.group_names) if account else set()


def user_role(username: str | None) -> str:
    if screens.is_screen(username):
        return screens.ROLE
    model = RUNTIME_CONFIG.get("access_model") or default_access_model()
    groups = user_groups(username)
    if username in {*model.get("admin_users", []), *MODE.admin_users} or groups.intersection([*model.get("admin_groups", []), *MODE.admin_groups]):
        return "admin"
    if username in model.get("operator_users", []) or groups.intersection(model.get("operator_groups", [])):
        return "operator"
    if username in model.get("viewer_users", []) or groups.intersection(model.get("viewer_groups", [])):
        return "viewer"
    if AUTH_MODE == "disabled":
        return "admin"
    return "user"


def permission_matrix() -> dict[str, list[str]]:
    model = RUNTIME_CONFIG.get("access_model") or default_access_model()
    matrix = {**default_permission_matrix(), **(model.get("permissions") or {})}
    return {
        key: sorted(set(str(role).strip() for role in roles if str(role).strip()))
        for key, roles in matrix.items()
    }


def role_allows(username: str | None, permission: str) -> bool:
    role = user_role(username)
    if role == "admin":
        return True
    if role == screens.ROLE:  # Nobody can give it more in the settings.
        return permission in screens.RIGHTS
    return role in permission_matrix().get(permission, [])


def has_permission(username: str | None, permission: str) -> bool:
    return bool(username) and permission not in MODE.off and role_allows(username, permission)


def may_enter(username: str) -> bool:
    return not MODE.admins_only or user_role(username) != "user"


def require_permission(username: str | None, permission: str) -> None:
    if not has_permission(username, permission):
        raise HTTPException(status_code=403, detail=f"이 계정에는 이 작업을 할 권한이 없습니다. ({permission})")


def slug(value: str) -> str:
    clean = re.sub(r"[^a-zA-Z0-9_.-]+", "-", value.strip().lower()).strip("-")
    return clean or secrets.token_hex(4)


# What Prometheus asks on every server, and the port where that usually answers.
EXPORTERS = {"node_targets": "node-exporter", "dcgm_targets": "dcgm-exporter", "ipmi_targets": "ipmi-exporter"}
PORTS = {"node_targets": 9100, "dcgm_targets": 9400, "ipmi_targets": 9290}
# The servers that belong in a list without being asked for. What reads the power supply of a server has a name of its own, which nobody knows.
BY_THEMSELVES = {"node_targets": lambda server: True, "dcgm_targets": lambda server: server["gpu_total"] > 0}
# The settings screen changes the lists, and so does the watching.
LISTS_LOCK = threading.RLock()
log = logging.getLogger("uvicorn.error")


def target_file(job: str) -> Path:
    return GENERATED_DIR / "prometheus" / "file_sd" / f"{job}.json"


def listed(job: str) -> dict[str, str]:
    """What Prometheus reads: every target, and its address where the list holds one."""
    try:
        return watched.entries(json.loads(target_file(job).read_text(encoding="utf-8")))
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {}


def watched_targets() -> dict[str, list[str]]:
    """The targets in the lists, by name."""
    return {key: parse_target_lines(list(listed(job))) for key, job in EXPORTERS.items()}


def lists_are_read(now: dict[str, list[str]]) -> bool:
    """Whether the Prometheus that answers goes by the lists of D-aquila. One that was here before goes by its own."""
    lists = [target_file(job) for key, job in EXPORTERS.items() if now[key]]
    try:
        if not lists or time.time() - max(path.stat().st_mtime for path in lists) < 120:
            return True  # It may not have looked yet.
        asked = prometheus("/api/v1/targets", {"state": "active"}).get("activeTargets") or []
    except (OSError, HTTPException):
        return True
    names = tuple("/".join(path.parts[-3:]) for path in lists)
    return any(str((target.get("discoveredLabels") or {}).get("__meta_filepath") or "").endswith(names) for target in asked)


def write_targets(lists: dict[str, list[str]], slurm: dict[str, str] | None = None, unknown: Iterable[str] = ()) -> None:
    """Write these lists, with the addresses of today. A list that says the same already is left alone, and so are the others."""
    known = hosts_of_today()
    for key, targets in lists.items():
        job, now = EXPORTERS[key], listed(EXPORTERS[key])
        place = watched.places(now, parse_target_lines(targets), known, slurm, unknown)
        if place != now:
            write_whole(target_file(job), json.dumps(watched.groups(job, place), indent=2))


def usual_port(key: str, targets: Iterable[str]) -> int:
    """The installer may have been told another one than usual. Then the servers in the list have it."""
    ports = Counter(int(target.rsplit(":", 1)[1]) for target in targets if re.search(r":\d+$", target))
    return ports.most_common(1)[0][0] if ports else PORTS[key]


def list_choices(key: str) -> tuple[list[str], list[str]]:
    """What administrators changed about a list: the targets they added, and the servers they took out."""
    saved = RUNTIME_CONFIG.get("prometheus") or {}
    return saved.get(key) or [], (saved.get("left_out") or {}).get(key) or []


def remember_choices(lists: dict[str, watched.Watched]) -> None:
    saved = RUNTIME_CONFIG.get("prometheus") or {}
    left_out = {key: item.left_out for key, item in lists.items() if key in BY_THEMSELVES and item.left_out}
    RUNTIME_CONFIG["prometheus"] = chosen_prometheus({**saved, **{key: item.by_hand for key, item in lists.items()}, "left_out": left_out})
    save_runtime_config()


def keep_added_targets() -> None:
    """An update writes the nodes of Slurm into the lists again. What administrators changed comes back here."""
    with LISTS_LOCK:
        write_targets({key: watched.after_an_update(targets, *list_choices(key)) for key, targets in watched_targets().items()})


def follow_servers(nodes: list[dict[str, Any]], storage: list[dict[str, Any]], errors: Iterable[str]) -> None:
    """Let D-aquila's own Prometheus ask the nodes that Slurm has now, and the servers of the storage.

    `errors` is what it says about those it asks already. Without any node there is no Slurm here. Then the list stays as it is.
    """
    known = {str(node[key]).lower() for node in nodes for key in ("name", "addr")} - {""}
    hosts = server_file("/etc/hosts") if storage else ""
    in_file, called = watched.servers_in(hosts), watched.short_names_in(hosts)

    def way(server: dict[str, Any]) -> str:
        """Where the storage has a network without names, the address that belongs to the name is the better one: this server logs in there."""
        address = server["address"]
        nameless = address and address not in in_file and not ADDRESS_NAMES.get(address, (0, ""))[1]
        return called.get(server["name"].lower(), address) if nameless else address

    servers = nodes + [{"name": server["name"], "addr": way(server), "gpu_total": 0} for server in storage if not {server["name"].lower(), server["address"]} & known]
    # The lists may still hold a server by its address, from before it had a name.
    now_called = {server["address"]: server["name"].lower() for server in storage if server["address"]}
    with LISTS_LOCK:
        now, lists, news = watched_targets(), {}, False
        for key, belongs in BY_THEMSELVES.items():
            by_hand, saved = list_choices(key)
            left_out = [now_called.get(name, name) for name in saved]
            given = set(now[key]) - set(by_hand)
            others = [] if nodes else [*left_out, *(watched.server_of(target) for target in given if watched.server_of(target) not in now_called)]
            names = [server["name"] for server in servers if belongs(server)] + others
            lists[key] = watched.after_a_look(now[key], names, by_hand, left_out, usual_port(key, given or now[key]))
            news |= (lists[key].by_hand, lists[key].left_out) != (sorted(by_hand), sorted(saved))
        wanted = {**now, **{key: item.targets for key, item in lists.items()}}
        write_targets(wanted, {server["name"].lower(): server["addr"] for server in servers}, watched.not_found(errors))
        if news:
            remember_choices(lists)
    before, after = ({target for targets in group.values() for target in targets} for group in (now, wanted))
    if before != after:
        audit("prometheus.follow", None, {"added": sorted(after - before), "removed": sorted(before - after)})


def let_go(servers: set[str]) -> None:
    """These belong to a storage that is gone for good. One that is a node of Slurm as well comes back with the next look."""
    with LISTS_LOCK:
        write_targets({key: [target for target in targets if watched.server_of(target) not in servers or target in list_choices(key)[0]] for key, targets in watched_targets().items()})


EVENT_QUEUE: queue.Queue[tuple[str, dict[str, Any], dict[str, Any]]] = queue.Queue(maxsize=500)
EVENT_FIELDS = {
    "name": "작업 이름",
    "template_name": "템플릿",
    "job_id": "작업 번호",
    "partition": "파티션",
    "owner": "작업 주인",
    "requester": "요청한 사람",
    "user": "사용자",
    "reviewer": "처리한 사람",
    "status": "상태",
    "comment": "의견",
    "reason": "사유",
}
APPROVAL_STATES = {"pending": "대기", "approved": "승인", "rejected": "반려", "submitted": "제출됨"}


def notify_event(event: str, payload: dict[str, Any]) -> None:
    """Tell the operators about something a person did. It is sent in the background, so nobody waits for a mail server."""
    channels = dict(RUNTIME_CONFIG.get("alert_channels") or {})
    if event not in channels.get("enabled_events", []) or not messages.channels_in_use(channels):
        return
    try:
        EVENT_QUEUE.put_nowait((event, json.loads(json.dumps(payload, default=str)), channels))
    except queue.Full:
        pass


def event_text(event: str, payload: dict[str, Any], reader: str = "ko") -> tuple[str, str]:
    def say(text: str) -> str:
        return language.say(text, reader)

    subject = say(alerts.EVENTS.get(event, event))
    template = language.own_name(payload.get("template_name") or "", reader)
    about = payload.get("name") or template or payload.get("job_id")
    lines = []
    for key, label in EVENT_FIELDS.items():
        value = str(payload.get(key) or "")
        if value:
            shown = {"status": say(APPROVAL_STATES.get(value, value)), "template_name": template}
            lines.append(f"{say(label)}: {shown.get(key, value)}")
    return f"{subject}: {about}" if about else subject, "\n".join(lines)


def send_event(event: str, payload: dict[str, Any], channels: dict[str, Any]) -> None:
    subject, text = event_text(event, payload, channels.get("language") or "ko")
    parameters = payload.get("parameters")
    if isinstance(parameters, dict):
        payload = {**payload, "parameters": {key: value for key, value in parameters.items() if key != "notify_email"}}
    WATCHER.tell_event(event, subject, text, payload, channels, WATCHER.time())


def send_events() -> None:
    while True:
        try:
            send_event(*EVENT_QUEUE.get())
        except Exception:  # noqa: BLE001 - one bad message must not stop the others.
            alerts.log.exception("Could not send a message")


def still_there(username: str) -> bool:
    """Whether the server still knows the account. When nobody can be asked, it does: just then somebody has to look."""
    try:
        return not accounts.is_gone(username)
    except Exception:  # noqa: BLE001 - see above.
        return True


def session_user(token: str | None) -> str | None:
    if AUTH_MODE == "disabled":
        return os.getenv("USER") or os.getenv("USERNAME") or "local"
    if not token:
        return None
    session = SESSIONS.get(token)
    if not session:
        return None
    if float(session["expires_at"]) < time.time():
        SESSIONS.pop(token, None)
        return None
    username = str(session["username"])
    # A role may be given by name, and would outlive the account. Another person may get the same name later.
    if AUTH_MODE == "pam" and not still_there(username):
        SESSIONS.pop(token, None)
        return None
    return username if may_enter(username) else None


def typed_screens() -> list[dict[str, Any]]:
    return [row for row in RUNTIME_CONFIG.get("screens") or [] if isinstance(row, dict)]


SCREENS = screens.Screens(typed_screens)


def looker(token: str | None) -> str | None:
    """Who asks for something that the wall shows: a person, or a television. To everything else a television is nobody, because that asks session_user()."""
    return session_user(token) or SCREENS.who(token)


def give_cookie(response: Response, token: str, seconds: int) -> None:
    response.set_cookie(SESSION_COOKIE, token, httponly=True, samesite="lax", secure=certificates.TLS.on or BEHIND_HTTPS, max_age=seconds)


def require_user(d_aquila_session: str | None = Cookie(default=None, alias=SESSION_COOKIE)) -> str:
    username = session_user(d_aquila_session)
    if not username:
        raise HTTPException(status_code=401, detail="로그인이 필요합니다.")
    return username


def authenticate_os_user(username: str, password: str, peer: str = "") -> str:
    """Return the account name the server knows this person by. It may differ from what was typed."""
    if AUTH_MODE == "disabled":
        return username
    if AUTH_MODE != "pam":
        raise HTTPException(status_code=503, detail=f"지원하지 않는 인증 방식입니다: {AUTH_MODE}")
    # Where D-aquila only watches, it does not make home folders either.
    return accounts.sign_in(username, password, peer, make_home=not MODE.monitor)


@app.post("/api/auth/login")
def login(request: LoginRequest, response: Response, connection: Request) -> dict[str, Any]:
    peer = connection.client.host if connection.client else ""
    # Count by the real account, because Hana, hana and hana@example.com may all be the same person.
    account = accounts.find(request.username) if AUTH_MODE == "pam" else None
    try:
        with LOGIN_GUARD.attempt(account.name if account else request.username.lower(), peer):
            username = authenticate_os_user(request.username, request.password, peer)
            if not may_enter(username):
                raise HTTPException(status_code=403, detail="이 D-aquila는 관리자만 볼 수 있습니다. 필요하면 관리자에게 권한을 요청하세요.")
    except HTTPException as exc:
        # People sometimes type their password into the name field, so unknown names are not written down.
        # Neither are blocked attempts, because someone who keeps trying would fill the log.
        if exc.status_code != 429:
            audit("auth.login", account.name if account else "(unknown)", {"from": peer, "error": exc.detail}, "denied")
        raise
    token = secrets.token_urlsafe(32)
    SESSIONS[token] = {
        "username": username,
        "expires_at": time.time() + AUTH_SESSION_SECONDS,
    }
    give_cookie(response, token, AUTH_SESSION_SECONDS)
    audit("auth.login", username, {"auth_mode": AUTH_MODE, "from": peer})
    return {"authenticated": True, "username": username, "auth_mode": AUTH_MODE}


@app.post("/api/auth/logout")
def logout(response: Response, d_aquila_session: str | None = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    username = session_user(d_aquila_session)
    if d_aquila_session:
        SESSIONS.pop(d_aquila_session, None)
    if not username and (screen := SCREENS.who(d_aquila_session)):
        drop_screen(screen.removeprefix(screens.MARK), None)  # Its key leaves the browser, so nobody could ever use that place on the list again.
    response.delete_cookie(SESSION_COOKIE, secure=certificates.TLS.on, httponly=True, samesite="lax")
    if username:  # Everybody can ask for this, and must not be able to fill the log.
        audit("auth.logout", username, {})
    return {"authenticated": False}


@app.get("/api/auth/me")
def me(response: Response, d_aquila_session: str | None = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    username = session_user(d_aquila_session)
    screen = None if username else SCREENS.who(d_aquila_session)
    if screen:
        give_cookie(response, str(d_aquila_session), screens.KEPT)
    return {
        "authenticated": bool(username or screen),
        "username": SCREENS.name(screen) if screen else username,
        "auth_mode": AUTH_MODE,
        "mode": MODE.name,
        "collects": MODE.collects,
        "admins_only": MODE.admins_only and AUTH_MODE != "disabled",
        "ondemand_url": ondemand_url(),
        "role": user_role(username or screen),
        "clusters": has_permission(username, "ops.view") and bool(connected_clusters()),
        "kubernetes": has_permission(username, "ops.view") and bool(typed_kubernetes()),
        "slurm": bool(username or screen) and slurm_here(),
        "https_port": certificates.TLS.port if certificates.TLS.on else 0,
        "as_root": works_as_root(username),
        "permissions": [key for key in permission_matrix() if has_permission(username or screen, key)],
    }


def hidden_subprocess_kwargs() -> dict[str, Any]:
    if not IS_WINDOWS:
        return {}
    startupinfo = subprocess.STARTUPINFO()
    startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    return {
        "creationflags": subprocess.CREATE_NO_WINDOW,
        "startupinfo": startupinfo,
    }


def run_command(args: list[str]) -> str:
    """Ask Slurm for the monitoring pages, the same way as for jobs: with the client that is known to reach the controller."""
    if IS_WINDOWS:
        raise HTTPException(status_code=503, detail=f"이 서버에서 {args[0]} 명령을 찾을 수 없습니다.")
    return slurm_jobs.run_slurm(args)


def run_command_optional(args: list[str], timeout: int | None = None) -> tuple[str, str | None]:
    try:
        proc = subprocess.run(
            args,
            check=False,
            text=True,
            capture_output=True,
            timeout=timeout or COMMAND_TIMEOUT,
            **hidden_subprocess_kwargs(),
        )
    except FileNotFoundError:
        return "", f"이 서버에서 {args[0]} 명령을 찾을 수 없습니다."
    except subprocess.TimeoutExpired:
        return "", f"{args[0]} 응답이 늦어 중단했습니다."

    if proc.returncode != 0:
        detail = proc.stderr.strip() or proc.stdout.strip() or f"exit code {proc.returncode}"
        return proc.stdout or "", detail
    return proc.stdout, None


def why_silent(exc: object) -> str:
    """Why nothing comes from the address of Prometheus, and where to look. Of a question that was given up only the words are left, see patience.py."""
    reason = getattr(exc, "reason", None) or exc
    said = " ".join(str(reason).split())[:200]
    if isinstance(reason, socket.gaierror) or re.search(r"name resolution|name or service|nodename|getaddrinfo|No address associated", said, re.I):
        return "이런 이름의 서버를 찾을 수 없습니다. 주소를 확인하세요."
    if isinstance(reason, ConnectionRefusedError) or re.search(r"Errno 111\b|WinError 10061\b|connection refused", said, re.I):
        return "서버는 있지만 이 포트에서 답하는 것이 없습니다. 포트 번호가 맞는지, Prometheus가 켜져 있는지 확인하세요."
    if isinstance(reason, TimeoutError) or "timed out" in said:
        return "답이 없습니다. 주소와 방화벽을 확인하세요."
    return f"답이 없습니다. 주소와 방화벽을 확인하세요. ({said})"


# By address: each Prometheus is waited for in its own way. See patience.py.
ASKERS: dict[str, patience.Asker] = {}


def prometheus(path: str, params: dict[str, str] | None = None) -> Any:
    query, base = urllib.parse.urlencode(params or {}), prometheus_base_url()
    asker = ASKERS.get(base) or ASKERS.setdefault(base, patience.Asker(base, COMMAND_TIMEOUT))
    try:
        payload = json.loads(asker.ask(f"{path}?{query}" if query else path).decode("utf-8"))
    except urllib.error.HTTPError as exc:
        number = f"HTTP {exc.code}"
        raise HTTPException(status_code=503, detail=f"Prometheus가 오류로 답했습니다. ({number})") from exc
    except ValueError as exc:
        raise HTTPException(status_code=503, detail="이 주소에 있는 것은 Prometheus가 아닙니다.") from exc
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Prometheus에 연결하지 못했습니다. {why_silent(exc)}") from exc

    if payload.get("status") != "success":
        raise HTTPException(status_code=502, detail=f"Prometheus가 오류로 답했습니다. ({payload})")
    return payload["data"]


KEPT = kept.Kept(lambda *asked: prometheus(*asked))


def prom_value(query: str, default: float = 0.0) -> float:
    try:
        data = prometheus("/api/v1/query", {"query": query})
        result = data.get("result", [])
        if not result:
            return default
        value = float(result[0]["value"][1])
        return value if math.isfinite(value) else default
    except HTTPException:
        return default
    except (KeyError, ValueError, TypeError):
        return default


def at_once(*questions: Callable[[], Any]) -> list[Any]:
    """The answers of several questions to Prometheus. One after the other they would take minutes where it needs seconds for each."""
    with ThreadPoolExecutor(max_workers=6, thread_name_prefix="asks") as pool:
        return list(pool.map(lambda question: question(), questions))


def bytes_per_second(value: float) -> float:
    return round(value, 2)


def human_duration(seconds: float) -> str:
    total = int(max(seconds, 0))
    days, remainder = divmod(total, 86400)
    hours, remainder = divmod(remainder, 3600)
    minutes, _ = divmod(remainder, 60)
    if days:
        return f"{days}d {hours}h {minutes}m"
    if hours:
        return f"{hours}h {minutes}m"
    return f"{minutes}m"


def read_filesystems() -> list[dict[str, Any]]:
    """Every disk and every share of this server once, wherever it is mounted. One that does not answer is "silent" and has no numbers."""
    filesystems: list[dict[str, Any]] = []
    if IS_WINDOWS:
        for partition in psutil.disk_partitions(all=False):
            if "cdrom" in partition.opts.lower():
                continue
            try:
                usage = psutil.disk_usage(partition.mountpoint)
            except (PermissionError, OSError):
                continue
            filesystems.append(
                {
                    "device": partition.device,
                    "mountpoint": partition.mountpoint,
                    "label": partition.device.rstrip("\\/"),
                    "fstype": partition.fstype,
                    "total_bytes": usage.total,
                    "used_bytes": usage.used,
                    "free_bytes": usage.free,
                    "usage_percent": round(usage.percent, 1),
                }
            )
        return filesystems
    root, mounts = accounts.host_root(), spaces.mounted(own_mounts(), accounts.host_root())
    for origin in set(SPACE_OF) - set(mounts):
        SPACE_OF.pop(origin, None)
    asking = {origin: SPACE_OF.setdefault(origin, InTime(list, [], good_for=3)) for origin in mounts}
    for origin, question in asking.items():
        question.ask = lambda several=mounts[origin]: space_of(root, several)
        question.take(0)  # All at once, and only then wait for them.
    rows = []
    for origin, question in asking.items():
        seen, is_answered = question.answer(2.5)
        rows += seen if is_answered else [{**one, "shared": one["kind"] in spaces.SHARED} for one in mounts[origin]]
    return [
        {
            "device": one["device"], "mountpoint": one["place"], "label": "", "fstype": one["kind"], "names": one["names"], "folders": one["folders"],
            **({"read_only": True} if one.get("read_only") else {}),
            **({"silent": True, "total_bytes": 0, "used_bytes": 0, "free_bytes": 0, "usage_percent": 0.0} if one.get("silent") else
               {"total_bytes": one["total"], "used_bytes": one["used"], "free_bytes": one["free"], "usage_percent": one["percent"], **({"files_percent": one["files_percent"]} if "files_percent" in one else {})}),
        }
        for one in spaces.own_places(rows)
    ]


def own_mounts() -> str:
    try:
        return Path("/proc/self/mountinfo").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


# Somebody took the folder away, or keeps it for himself (FUSE). Whatever else goes wrong is the fault of the storage.
NOT_THERE = {errno.ENOENT, errno.EACCES, errno.EPERM, errno.ENOTDIR}


def space_of(root: str, mounts: list[dict[str, str]]) -> list[dict[str, Any]]:
    """How full these are. One without numbers does not answer."""
    found = []
    for one in mounts:
        row: dict[str, Any] = {**one, "shared": one["kind"] in spaces.SHARED}
        try:
            seen = os.statvfs(f"{root}{one['folder']}")
        except OSError as exc:
            if exc.errno not in NOT_THERE:
                found.append(row)
            continue
        if not seen.f_blocks:
            continue  # Not a disk but a folder where others are connected.
        used, left = (seen.f_blocks - seen.f_bfree) * seen.f_frsize, seen.f_bavail * seen.f_frsize
        row.update(total=seen.f_blocks * seen.f_frsize, used=used, free=left, percent=round(100 * used / (used + left), 1) if used + left else 0.0)
        if seen.f_files and 0 <= seen.f_ffree <= seen.f_files:
            row["files_percent"] = round(100 * (1 - seen.f_ffree / seen.f_files), 1)
        found.append(row)
    return found


class InTime:
    """The last answer to a question that may never be answered, such as how full a network disk is whose server is gone.

    It is asked in a thread of its own, and not again before that one is back. So a dead disk holds up one thread, not every page.
    """

    def __init__(self, ask: Callable[[], Any], first: Any, good_for: float = 0) -> None:
        self.ask = ask
        self.last = first
        self.good_for = good_for  # So long an answer serves everybody who asks, in seconds.
        self._answered = -math.inf  # When it was asked for the last time, whatever came of it.
        self._told = -math.inf  # When there was an answer for the last time.
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._since = 0.0

    def _work(self) -> None:
        try:
            self.last = self.ask()
            self._told = time.monotonic()
        except HTTPException:
            pass  # No answer either. The last one is still the best there is.
        except Exception:  # noqa: BLE001 - the page has the last answer, and the reason belongs into the log.
            log.exception("Could not read something of this server")
        self._answered = time.monotonic()

    def forget(self) -> None:
        """The last answer is too old, whenever it came."""
        self._answered = -math.inf

    def is_new(self, seconds: float) -> bool:
        """Whether an answer came in the last seconds. One that is older may be about a disk whose server is gone."""
        return self.age() < seconds

    def age(self) -> float:
        """How many seconds ago the last answer came."""
        return time.monotonic() - self._told

    def take(self, wait: float) -> Any:
        return self.answer(wait)[0]

    def answer(self, wait: float) -> tuple[Any, bool]:
        """The last answer, and whether there was one to this question."""
        with self._lock:
            if self._thread is None or not self._thread.is_alive():
                if time.monotonic() - self._answered < self.good_for:
                    return self.last, True
                self._thread, self._since = threading.Thread(target=self._work, name="in-time", daemon=True), time.monotonic()
                self._thread.start()
            thread, since = self._thread, self._since
        thread.join(max(0.0, since + wait - time.monotonic()))
        return self.last, not thread.is_alive()


FILESYSTEMS = InTime(lambda: read_filesystems(), [], good_for=5)
# How full the disks are, by whom they come from. A dead file server holds up the question to itself, and none of the others.
SPACE_OF: dict[str, InTime] = {}


# --- the servers of a Lustre file system ----------------------------------------------------

STORAGE_PATH = GENERATED_DIR / "storage.json"
STORAGE_KNOWN: dict[str, Any] = {}
STORAGE_SEEN = {"at": -math.inf}  # When it was clear for every connected disk whether it answers.
# Address -> when to ask for its name again, and what the name service called it last. "": it never had a name.
ADDRESS_NAMES: dict[str, tuple[float, str]] = {}
NAME_AGAIN, NO_NAME_AGAIN, SLOW_NAMES = 3600, 300, 5
# So old an answer about the storage or the disks may be. Whoever says "all is well" after that would only repeat what was so before.
ANSWER_OLD = 300


def server_has(program: str) -> bool:
    # Not whether the file is there: a link of the server points to another place when it is seen from the container.
    return not IS_WINDOWS and any(os.path.lexists(f"{accounts.host_root()}{folder}/{program}") for folder in ("/usr/sbin", "/usr/bin", "/sbin", "/bin"))


def ask_lustre(question: list[str]) -> str:
    return accounts.on_server(question, timeout=60).stdout.decode("utf-8", errors="replace")


# The folder of the server -> the places in there where Docker laid a mount of its own.
LAID_OVER: dict[str, set[str]] = {}


def server_file(path: str) -> str:
    root = accounts.host_root()
    if root and path == "/proc/1/mounts":
        # Docker cannot show this file to a container where SELinux is on. The folder of the server has the same disks and shares in it, at every moment.
        seen = own_mounts()
        if seen and root not in LAID_OVER:
            LAID_OVER[root] = spaces.laid_over(seen, root)
        return spaces.as_the_server_has_it(seen, root, LAID_OVER.get(root, ()))
    try:
        return Path(f"{root}{path}").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def ask_for_names(addresses: set[str]) -> None:
    """Asks the name service of this server for the names that are due. An address that had a name keeps it until there is another one: no answer looks the same as no name."""
    for address in sorted(addresses, key=lambda one: ADDRESS_NAMES.get(one, (-math.inf, ""))[0]):
        now, (due, name) = time.monotonic(), ADDRESS_NAMES.get(address, (-math.inf, ""))
        if now < due:
            continue
        try:
            words = accounts.on_server(["getent", "hosts", address]).stdout.decode("utf-8", errors="replace").split()
        except HTTPException:
            words = []
        new = words[1].split(".")[0] if len(words) > 1 else ""
        after = time.monotonic()
        ADDRESS_NAMES[address] = (after + (NAME_AGAIN if new else NO_NAME_AGAIN), new or name)
        if after - now > SLOW_NAMES:  # The name servers are away. The others would take as long, one after the other.
            for other in addresses - {address}:
                due, name = ADDRESS_NAMES.get(other, (-math.inf, ""))
                ADDRESS_NAMES[other] = (max(due, after + 60), name)
            return


ASKED_NAMES = InTime(lambda: None, None)


def names_of_addresses(addresses: set[str]) -> dict[str, str]:
    """What the name service calls these. An address without a name stays what it is. Does not wait for name servers that are away: only the names are missing then."""
    if any(time.monotonic() >= ADDRESS_NAMES.get(address, (-math.inf, ""))[0] for address in addresses):
        ASKED_NAMES.ask = lambda: ask_for_names(addresses)
        ASKED_NAMES.take(0 if addresses <= ADDRESS_NAMES.keys() else 3)
    return {address: ADDRESS_NAMES.get(address, (0, ""))[1] or address for address in addresses}


def read_lustre() -> dict[str, Any]:
    """Who holds the disks of the file systems, and what this server calls them."""
    rows = lustre.connections(ask_lustre(lustre.WHO))
    hosts = server_file("/etc/hosts")
    in_file = watched.servers_in(hosts)
    own = {"0@lo": socket.gethostname().split(".")[0]}  # This server holds a disk itself.
    where = {nid: lustre.address_of(nid) for nid in ({row["address"] for row in rows} | {nid for row in rows for nid in row["partners"]}) - own.keys()}
    asked = names_of_addresses(set(where.values()) - in_file.keys())
    names = {**own, **{nid: in_file[address].split(".")[0] if address in in_file else asked[address] for nid, address in where.items()}}
    return {"rows": rows, "names": lustre.still_called(lustre.names_by_number(rows, names, watched.lines_of(hosts)), STORAGE_KNOWN)}


LUSTRE = InTime(read_lustre, None, good_for=10)
LUSTRE_SIZES = InTime(lambda: lustre.sizes(ask_lustre(lustre.SIZES)), {}, good_for=10)


def storage_view() -> dict[str, Any]:
    """The Lustre file systems of this server and the servers behind them. Does not wait for one that is gone."""
    if not STORAGE_KNOWN:
        try:
            STORAGE_KNOWN.update(json.loads(STORAGE_PATH.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            STORAGE_KNOWN.update(filesystems=[], servers=[])
    if not server_has("lctl"):
        return {"filesystems": [], "servers": []}
    now, sizes = LUSTRE.take(3), LUSTRE_SIZES.take(2)
    old = LUSTRE.age() > ANSWER_OLD
    who = now if now and not old else {"rows": [], "names": {}}
    seen = lustre.picture(who["rows"], sizes if LUSTRE_SIZES.is_new(ANSWER_OLD) else {}, server_file("/proc/1/mounts"), lambda nid: who["names"].get(nid, lustre.address_of(nid)), STORAGE_KNOWN)
    if now is None:
        # Nobody answered yet since D-aquila started. That says nothing about the file systems.
        return {**seen, "filesystems": [{**item, "connected": item["connected"] or None} for item in seen["filesystems"]]}
    if old:
        return {**seen, "last_answer": round(time.time() - LUSTRE.age())}
    remember_storage(lustre.to_remember(seen))
    if not any(disk["state"] == "unknown" for item in seen["filesystems"] if item["connected"] for disk in item["disks"]):
        STORAGE_SEEN["at"] = time.monotonic()
    return seen


# What is only in memory because the disk of D-aquila is full or read-only.
NOT_WRITTEN: set[Path] = set()
WRITING_FAILED: set[Path] = set()


def keep_on_disk(path: Path, text: str) -> bool:
    """Writes down what the watching wants to know after a restart. Whether that works or not, the watching goes on: just then disks break."""
    try:
        write_whole(path, text, private=True)
    except OSError as exc:
        if path not in WRITING_FAILED:
            log.warning("Could not write %s: %s. The watching goes on without it", path, exc)
        WRITING_FAILED.add(path)
        return False
    WRITING_FAILED.discard(path)
    return True


def remember_storage(known: dict[str, Any]) -> None:
    if known != STORAGE_KNOWN:
        was = {server["address"]: server["name"] for server in STORAGE_KNOWN["servers"] if server["address"]}
        try:
            rename_servers({was[server["address"]]: server["name"] for server in known["servers"] if was.get(server["address"], server["name"]) != server["name"]})
        except OSError as exc:
            log.warning("Could not save the new names of the servers: %s", exc)
        for key in STORAGE_KNOWN.keys() - known.keys():
            STORAGE_KNOWN.pop(key, None)
        STORAGE_KNOWN.update(known)
        NOT_WRITTEN.add(STORAGE_PATH)
    if STORAGE_PATH in NOT_WRITTEN and keep_on_disk(STORAGE_PATH, json.dumps(STORAGE_KNOWN, ensure_ascii=False, indent=2)):
        NOT_WRITTEN.discard(STORAGE_PATH)


def storage_servers(seen: dict[str, Any]) -> list[dict[str, Any]]:
    """The servers with what is known of every disk they hold."""
    disks = {f"{item['name']}-{disk['name']}": disk for item in seen["filesystems"] for disk in item["disks"]}
    return [{**server, "disks": [{**disks.get(name, {}), "name": name} for name in server["disks"]]} for server in seen["servers"]]


class StorageRequest(BaseModel):
    name: str = Field(max_length=80)


@app.post("/api/storage/forget")
def forget_storage(request: StorageRequest, username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    """Somebody disconnected a file system for good. Without this it would be missed forever."""
    user = session_user(username)
    require_permission(user, "admin.manage")
    seen = storage_view()
    gone = next((item for item in seen["filesystems"] if item["name"] == request.name and not item["connected"]), None)
    if not gone:
        raise HTTPException(status_code=409, detail="지금 연결되어 있는 저장소입니다. 서버에서 연결(마운트)을 해제한 뒤에 지울 수 있습니다.")
    others = [item for item in STORAGE_KNOWN["filesystems"] if item["name"] != request.name]
    kept = [{**server, "disks": [disk for disk in server["disks"] if disk.rsplit("-", 1)[0] != request.name]} for server in STORAGE_KNOWN["servers"]]
    remember_storage({"filesystems": others, "servers": [server for server in kept if others and (server["disks"] or "MGS" in server["roles"])]})
    if MODE.collects:
        let_go({server["name"].lower() for server in seen["servers"]} - {server["name"].lower() for server in STORAGE_KNOWN["servers"]})
    audit("storage.forget", user, {"name": request.name})
    return storage_view()


def storage_disks(seen: dict[str, Any]) -> list[dict[str, Any]]:
    """The connected file systems as rows for the list of disks."""
    keys = ("total_bytes", "used_bytes", "free_bytes", "usage_percent")
    return [{"device": "lustre", "mountpoint": item["folder"] or item["name"], "label": "Lustre", "fstype": "lustre", **{key: item[key] for key in keys}} for item in seen["filesystems"] if item["connected"] and item.get("total_bytes")]


def every_disk(and_silent: bool = False) -> list[dict[str, Any]]:
    """The disks of this server, with Lustre among them. and_silent: also those that do not answer, and have no numbers."""
    disks = [disk for disk in FILESYSTEMS.take(3) if (and_silent or not disk.get("silent")) and not is_image(disk, disk["mountpoint"])]
    there = {disk["mountpoint"] for disk in disks}
    return disks + [disk for disk in storage_disks(storage_view()) if disk["mountpoint"] not in there]


def shared_disks() -> list[dict[str, Any]]:
    """The storage besides Lustre that many servers share. Empty while it does not answer: a line that goes on by itself would hide that."""
    disks, kinds = FILESYSTEMS.take(3), filling.kinds_of_mounts(server_file("/proc/1/mounts"))
    return [disk for disk in disks if filling.kind_of(disk, kinds) in spaces.SHARED and not disk.get("silent")] if FILESYSTEMS.is_new(60) else []


def read_days_left() -> dict[str, int]:
    today = server_day()
    return filling.days_left(report.storage(LEDGER, today - timedelta(days=report.GROWTH_DAYS), today), today)


# The ledger gets a new day of the storage only now and then, and every open page asks for this every 15 seconds.
DAYS_LEFT = InTime(read_days_left, {}, good_for=3600)


def disks_for_screens() -> list[dict[str, Any]]:
    """How full every disk is, whether many servers share it, and in how many days it is full. None: it does not fill, or nobody knows yet."""
    kinds, left = filling.kinds_of_mounts(server_file("/proc/1/mounts")), DAYS_LEFT.take(1)
    # The folders tell whose homes are in use now, which is nobody's business.
    rows = [{key: value for key, value in disk.items() if key != "folders"} for disk in every_disk(and_silent=True)]
    return [{**disk, "shared": filling.kind_of(disk, kinds) in filling.SHARED, "days_left": left.get(disk["mountpoint"])} for disk in rows]


def local_ip() -> str | None:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("8.8.8.8", 80))
            return sock.getsockname()[0]
    except OSError:
        return None


def configured_site_location() -> dict[str, str]:
    """The settings screen has the last word, where somebody wrote something there."""
    chosen = RUNTIME_CONFIG.get("site") or {}
    name, facility = chosen.get("name") or SITE_NAME, chosen.get("facility") or SITE_FACILITY
    return {
        "name": name,
        "facility": facility,
        "latitude": SITE_LATITUDE,
        "longitude": SITE_LONGITUDE,
        "source": "configured" if any([name, facility, SITE_LATITUDE, SITE_LONGITUDE]) else "",
    }


def site_location() -> dict[str, str]:
    configured = configured_site_location()
    if configured["source"] or not SITE_AUTO:
        return configured
    now = time.time()
    if SITE_CACHE.get("value") and float(SITE_CACHE.get("expires_at", 0)) > now:
        return SITE_CACHE["value"]

    detected = detect_public_ip_location()
    SITE_CACHE["value"] = detected
    SITE_CACHE["expires_at"] = now + 6 * 60 * 60
    return detected


def detect_public_ip_location() -> dict[str, str]:
    providers = [
        ("https://ipapi.co/json/", parse_ipapi_location),
        ("http://ip-api.com/json/?fields=status,message,country,regionName,city,lat,lon,query,org", parse_ip_api_location),
    ]
    for url, parser in providers:
        try:
            with urllib.request.urlopen(url, timeout=min(COMMAND_TIMEOUT, 3)) as response:
                payload = json.loads(response.read().decode("utf-8"))
            parsed = parser(payload)
            if parsed.get("name"):
                return parsed
        except Exception:
            continue
    return {"name": "", "facility": "", "latitude": "", "longitude": "", "source": "unavailable"}


def normalized_auto_site_name(city: str, region: str, country: str) -> str:
    city_clean = city.strip()
    region_clean = region.strip()
    country_clean = country.strip()
    city_lower = city_clean.lower()
    if region_clean and (city_lower.endswith("-dong") or city_lower.endswith(" dong") or city_lower.endswith("dong")):
        city_clean = ""
    parts = []
    for part in [city_clean, region_clean, country_clean]:
        if part and part not in parts:
            parts.append(part)
    return ", ".join(parts)


def parse_ipapi_location(payload: dict[str, Any]) -> dict[str, str]:
    city = str(payload.get("city") or "")
    region = str(payload.get("region") or payload.get("region_code") or "")
    country = str(payload.get("country_name") or payload.get("country") or "")
    name = normalized_auto_site_name(city, region, country)
    return {
        "name": name,
        "facility": "",
        "latitude": str(payload.get("latitude") or ""),
        "longitude": str(payload.get("longitude") or ""),
        "public_ip": str(payload.get("ip") or ""),
        "network_org": str(payload.get("org") or payload.get("asn") or ""),
        "source": "auto-ipapi",
    }


def parse_ip_api_location(payload: dict[str, Any]) -> dict[str, str]:
    if payload.get("status") == "fail":
        return {"name": "", "facility": "", "latitude": "", "longitude": "", "source": "unavailable"}
    city = str(payload.get("city") or "")
    region = str(payload.get("regionName") or "")
    country = str(payload.get("country") or "")
    name = normalized_auto_site_name(city, region, country)
    return {
        "name": name,
        "facility": "",
        "latitude": str(payload.get("lat") or ""),
        "longitude": str(payload.get("lon") or ""),
        "public_ip": str(payload.get("query") or ""),
        "network_org": str(payload.get("org") or ""),
        "source": "auto-ip-api",
    }


def read_os_release() -> dict[str, str]:
    for path in [Path("/host/etc/os-release"), Path("/etc/os-release")]:
        if not path.exists():
            continue
        values: dict[str, str] = {}
        try:
            for line in path.read_text(encoding="utf-8").splitlines():
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, value = line.split("=", 1)
                values[key] = value.strip().strip('"')
        except OSError:
            continue
        if values:
            return {
                "name": values.get("NAME", ""),
                "pretty_name": values.get("PRETTY_NAME", ""),
                "version": values.get("VERSION", ""),
                "version_id": values.get("VERSION_ID", ""),
                "version_codename": values.get("VERSION_CODENAME", "") or values.get("UBUNTU_CODENAME", ""),
                "id": values.get("ID", ""),
                "id_like": values.get("ID_LIKE", ""),
            }
    return {}


def read_temperature() -> dict[str, Any]:
    try:
        sensors = psutil.sensors_temperatures(fahrenheit=False)
    except (AttributeError, OSError):
        sensors = {}

    readings = []
    for chip, entries in sensors.items():
        for entry in entries:
            if entry.current is None:
                continue
            readings.append(
                {
                    "chip": chip,
                    "label": entry.label or chip,
                    "current_celsius": round(float(entry.current), 1),
                    "high_celsius": round(float(entry.high), 1) if entry.high is not None else None,
                    "critical_celsius": round(float(entry.critical), 1) if entry.critical is not None else None,
                }
            )

    hottest = max((item["current_celsius"] for item in readings), default=None)
    return {"max_celsius": hottest, "readings": readings[:20]}


def read_nvidia_smi() -> dict[str, Any]:
    query = "index,name,utilization.gpu,temperature.gpu,power.draw,memory.total,memory.used"
    output, error = run_command_optional(
        [
            "nvidia-smi",
            f"--query-gpu={query}",
            "--format=csv,noheader,nounits",
        ],
        timeout=4,
    )
    if error:
        return {"gpus": [], "summary": {"count": 0}, "error": error}
    gpus: list[dict[str, Any]] = []
    for line in output.splitlines():
        parts = [part.strip() for part in line.split(",")]
        if len(parts) < 7:
            continue
        try:
            gpus.append(
                {
                    "index": int(parts[0]),
                    "name": parts[1],
                    # Many cards do not tell everything: no watts on a small one, no use on one that is divided (MIG), no memory of its own on one that shares it.
                    "utilization_percent": measured(parts[2]),
                    "temperature_celsius": measured(parts[3]),
                    "power_watts": measured(parts[4]),
                    "memory_total_mib": measured(parts[5]),
                    "memory_used_mib": measured(parts[6]),
                }
            )
        except ValueError:
            continue
    return {"gpus": gpus, "summary": gpu_makers.summary(gpus)}


def read_own_gpus() -> dict[str, Any]:
    """The cards of this server, from nvidia-smi or else from the kernel."""
    found = read_nvidia_smi()
    cards = [] if found["summary"]["count"] or IS_WINDOWS else gpu_makers.in_the_kernel()
    return {"gpus": cards, "summary": gpu_makers.summary(cards)} if cards else found


def measured(value: str | None) -> float | None:
    """A number that a node told Slurm. One that has not started since Slurm did says N/A, and must not hide the others."""
    try:
        return float(value or "")
    except ValueError:
        return None


# --- what the logs of the servers say -------------------------------------------------------

# The journal knows more about every line, which would make its answers up to twice as long.
JOURNAL_FIELDS = "MESSAGE,PRIORITY,SYSLOG_IDENTIFIER,SYSLOG_PID,UNIT,CONTAINER_NAME,_BOOT_ID,_COMM,_EXE,_HOSTNAME,_PID,_SOURCE_MONOTONIC_TIMESTAMP,_SYSTEMD_UNIT,_TRANSPORT,_UID"
# systemd gives its sentences numbers: a service is started again, a service had no memory left, a service was started.
AGAIN, NO_MEMORY, RUNS = "5eb03494b6584870a536b337290809b3", "fe6faa94e7774663a0da52717891d8ef", "39f53479d3a045ac8e11786248231fbf"
# And these: the server is about to stop, the journal begins, the journal ends. Everybody can send a number with a line, but only root as root.
STOPS, BEGINS, ENDS = "98268866d1d54a499c4e98921d93bc40", "f77379a8490b408bbe5f6940505a777b", "d93fb3c9c24d451a97cea615ce59c00b"
GOODBYES = [f"MESSAGE_ID={STOPS}", f"MESSAGE_ID={BEGINS}", f"MESSAGE_ID={ENDS}", "_UID=0", "+", "_PID=1",
            *(f"UNIT={name}.target" for name in ("reboot", "poweroff", "halt", "kexec", "shutdown", "multi-user", "graphical", "getty"))]
ABOUT_PEOPLE = ("SYSLOG_FACILITY=4", "SYSLOG_FACILITY=10")
# Where the files of the services lie. What stands later in this row counts more.
SERVICE_FOLDERS = ("/usr/lib/systemd/system", "/run/systemd/system", "/etc/systemd/system")
# So much is read for one question at most. A week of a big cluster can be gigabytes.
NEWEST_LINES, IMPORTANT_LINES, JOURNAL_SECONDS, JOURNAL_BYTES = 2000, 20_000, 20, 32 << 20
LOG_FOLDER, LOG_FILES, FILE_BYTES = "/var/log", ("messages", "syslog", "secure", "auth.log", "kern.log"), 8 << 20
# What was written in the last seconds is asked for a second time, because a line can need a moment until it is in the journal.
OVERLAP = 5
WINDOWS_LOGS, WINDOWS_EVENTS = ("System", "Security", "Application"), 1000
# Warnings and worse, then by their numbers: Windows was started, a login was refused, an account was made or removed. Last the newest of everything.
WINDOWS_QUESTIONS = """
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$rows = @{}; $said = @{}; $cut = @{}; $oldest = 0
function Get-Milliseconds($time) { ([DateTimeOffset]$time).ToUnixTimeMilliseconds() }
foreach ($question in @(
  @{LogName='System'; Level=1,2,3}, @{LogName='System'; ProviderName='Microsoft-Windows-Kernel-General'; Id=12}, @{LogName='Security'; Id=4625,4720,4726},
  @{LogName='Application'; Level=1,2,3}, @{LogName='System'}, @{LogName='Application'}
)) {
  $log = $question.LogName
  $most = if ($question.Count -gt 1) { MOST } else { 200 }
  $question.StartTime = [DateTimeOffset]::FromUnixTimeMilliseconds(BEGIN).LocalDateTime
  try {
    $found = @(Get-WinEvent -FilterHashtable $question -MaxEvents $most -ErrorAction Stop)
    if ($found.Count -eq MOST) { $cut[$log] = Get-Milliseconds $found[-1].TimeCreated }
    foreach ($item in $found) {
      $rows[$log + $item.RecordId] = @{ Time = Get-Milliseconds $item.TimeCreated; Id = $item.Id; Level = $item.Level; ProviderName = $item.ProviderName; Message = $item.Message
        Values = @($item.Properties | ForEach-Object { [string]$_.Value }) }
    }
  } catch { if ($_.FullyQualifiedErrorId -notlike 'NoMatchingEventsFound*') { $said[$log] = $_.Exception.Message } }
}
try { $oldest = Get-Milliseconds (Get-WinEvent -LogName System -Oldest -MaxEvents 1 -ErrorAction Stop).TimeCreated } catch { }
ConvertTo-Json -Compress -Depth 4 @{ rows = $rows; said = $said; cut = $cut; oldest = $oldest }
"""


def ask_journal(question: list[str], most: int) -> tuple[list[dict[str, Any]], str, bool]:
    """(the lines, what journalctl said besides them, whether these are all lines). It is stopped when it finds too many or takes too long.

    It could go on after a line that was read before. But when that line was thrown away meanwhile, it begins again with the very first one.
    """
    command = accounts.server_command(["journalctl", "--no-pager", "-a", "-o", "json", f"--output-fields={JOURNAL_FIELDS}", *question])
    environment = {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "LANG": "C.UTF-8"}
    try:
        process = subprocess.Popen(command, cwd="/", env=environment, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except OSError as exc:
        return [], str(exc), False
    rows: list[dict[str, Any]] = []
    words: deque[bytes] = deque(maxlen=50)
    line, size, torn, code = b"\n", 0, False, None
    stop = threading.Timer(JOURNAL_SECONDS, process.kill)
    stop.start()
    # Its complaints come at any moment, also in the middle of a line. So they have a way of their own.
    complaints = threading.Thread(target=lambda: words.extend(process.stderr), daemon=True)
    complaints.start()
    with process:
        try:
            while line and len(rows) < most and size < JOURNAL_BYTES:
                line = process.stdout.readline(1 << 20)
                size += len(line)
                if torn or not line.endswith(b"\n"):
                    torn = not line.endswith(b"\n")  # Nobody reads a line of more than a megabyte, and one that broke off is no answer.
                elif not line.startswith(b"{"):
                    words.append(line)
                else:
                    with suppress(ValueError):
                        rows.append(json.loads(line))
            if not line:
                code = process.wait()
        finally:
            stop.cancel()
            process.kill()
            complaints.join()
    if code is None or code < 0:
        return rows, f"stopped after {len(rows)} lines" if code is None else f"stopped after {JOURNAL_SECONDS} seconds", False
    said = b" ".join(words).decode("utf-8", errors="replace").strip()
    return rows, said, code == 0 or not said  # Some versions call it an error when they find nothing, but say no word about it.


def journal_time(row: dict[str, Any]) -> float:
    return int(row["__REALTIME_TIMESTAMP"]) / 1e6


def service_names() -> dict[str, str]:
    """{"Slurm node daemon": "slurmd.service"}, because some versions of systemd write only the first of the two. A link is another name of a service, which systemd does not use."""
    names = {}
    for folder in SERVICE_FOLDERS:
        with suppress(OSError):
            for file in os.scandir(f"{accounts.host_root()}{folder}"):
                if file.name.endswith(".service") and "@" not in file.name and not file.is_symlink():
                    found = re.search(r"^Description=\s*([^%\n]+?)\s*$", server_file(f"{folder}/{file.name}"), re.M)
                    names |= {found[1]: file.name} if found else {}
    return names


class LogSource:
    """A place where lines come from, and what of it could not be read."""

    def __init__(self, name: str, nothing: str = "limited") -> None:
        self.name = name
        self.nothing = nothing  # What it is called when not a single line can be read.
        self.asked = False
        self.first = math.inf  # When its lines begin.
        self.trouble = ""
        self.limits: dict[str, tuple[float, str]] = {}  # What was too much to read it all, since when it is complete, and the reason.

    def limit(self, what: str, since: float, why: str) -> None:
        self.limits[what] = max((since, why), self.limits.get(what, (0.0, "")))

    def tell(self, begin: float, zone: tzinfo | None) -> dict[str, str]:
        """What is missing matters only to somebody who looks at the time in which it is missing."""
        def clock(moment: float) -> str:
            return datetime.fromtimestamp(moment, zone).strftime("%Y-%m-%d %H:%M")

        if self.trouble:
            return {"name": self.name, "status": self.nothing if math.isinf(self.first) else "limited", "detail": self.trouble}
        missing = [f"{what} only since {clock(since)} ({why})" for what, (since, why) in list(self.limits.items()) if since > begin]
        return {"name": self.name, "status": "limited" if missing else "ok", "detail": "; ".join(missing) or ("" if math.isinf(self.first) else f"since {clock(self.first)}")}


class LogFile(LogSource):
    """A file in /var/log. It is read on from the place where it was left the last time."""

    def __init__(self, name: str) -> None:
        super().__init__(name)
        self._inode, self._place, self._torn = 0, 0, False

    def _parts(self) -> list[tuple[str, int, int, int]]:
        """(file, inode, from, to), the oldest first. logrotate puts a full file aside, with a date or a number behind its name, and a new one is begun."""
        path = f"{accounts.host_root()}{LOG_FOLDER}/{self.name}"
        aside = [entry.path for entry in os.scandir(os.path.dirname(path)) if re.fullmatch(rf"{re.escape(self.name)}[-.][\d-]+", entry.name)]
        files = sorted(((name, os.stat(name)) for name in aside), key=lambda file: file[1].st_mtime) + [(path, os.stat(path))]
        known = next((number for number, (_, state) in enumerate(files) if state.st_ino == self._inode and state.st_size >= self._place), None)
        if known is not None:
            files = files[known:]
        elif self._inode:
            files = files[-1:]  # It was cut short, or what was put aside is gone. The new one begins with new lines.
        parts: list[tuple[str, int, int, int]] = []
        left, self._torn = FILE_BYTES, False
        for number, (name, state) in reversed(list(enumerate(files))):
            begin = self._place if known is not None and number == 0 else 0
            if self._torn or state.st_mtime < time.time() - happened.KEPT:
                break
            start = max(begin, state.st_size - left)
            parts.insert(0, (name, state.st_ino, start, state.st_size))
            left -= state.st_size - start
            self._torn = start > begin
        return parts

    def _news(self) -> Iterator[bytes]:
        parts = self._parts()
        torn = self._torn
        for name, inode, place, end in parts:
            with open(name, "rb") as stream:
                stream.seek(place)
                rest = b""
                while place < end and (piece := stream.read(min(1 << 20, end - place))):
                    place += len(piece)
                    *lines, rest = (rest + piece).split(b"\n")
                    if torn and lines:
                        lines, torn = lines[1:], False
                    self._inode, self._place = inode, place - len(rest)
                    yield from lines

    def lines(self, zone: tzinfo | None, now: float) -> Iterator[tuple[float, str, str, int, str]]:
        """(time, server, the rest, a number that the same line has in another file as well, the name of this file)"""
        held: tuple[float, str, str, int, str] | None = None
        self.trouble = ""
        limited = False
        try:
            for raw in self._news():
                text = raw.replace(b"\0", b"").decode("utf-8", errors="replace")
                found = happened.file_time(text, zone, now)
                if found:
                    if held:
                        yield held
                    held = (*found, hash(raw), self.name)
                    self.first = min(self.first, found[0])
                    if self._torn and not limited:
                        self.limit("lines", found[0], f"the newest {FILE_BYTES >> 20} MB")
                        limited = True
                elif held and len(held[2]) < happened.LONGEST_LINE:
                    held = (*held[:2], f"{held[2]}\n{text}", *held[3:])  # A line without a time goes on with the one before.
            self.asked = True
        except FileNotFoundError:
            self.asked = False
        except OSError as exc:
            self.asked, self.trouble = True, str(exc)
        if held:
            yield held


class ServerLogs:
    """What the logs of this server say, see happened.Book. The first time a week is read, the newest lines before the others. After that only what is new.

    The journal knows this server. The files in /var/log are read for the lines that other servers send to this one, and for what this server said
    before its journal begins: many keep the journal in memory only, and then it is empty after a crash.
    """

    def __init__(self) -> None:
        self._start_again()

    def _start_again(self) -> None:
        self.book = happened.Book(socket.gethostname().split(".")[0])
        self.journal = LogSource("journal", "missing")
        self.files = [LogFile(name) for name in LOG_FILES]
        self.sources = [LogSource(name) for name in WINDOWS_LOGS] if IS_WINDOWS else [self.journal, *self.files]
        self.ready = False
        self.oldest = math.inf  # When the lines of this server begin, wherever they stand.
        self.unread = 0.0  # Somebody wrote so much that nothing at all is known of the time before this.
        self._until = 0.0  # Up to here the journal was read.
        self._rest = 0.0  # The end of the days that are still to be read, because the last one came first.
        self._seen: set[str] = set()
        self._in_files: OrderedDict[int, dict[str, int]] = OrderedDict()
        self._names = {self.book.host.lower(), "localhost"}
        self._clock = time.time() - time.monotonic()

    def read(self) -> None:
        now = time.time()
        if abs(now - time.monotonic() - self._clock) > 2:
            self._start_again()  # Somebody set the clock, and the times that were read do not fit to it any more.
        if IS_WINDOWS:
            self._read_windows(now)
            return
        if not self.ready:
            self.book.usual_names |= service_names()
        if self._find_journal(now):
            self._read_new(now)
        self._read_files(now)
        if self._until and self._rest:
            self._read_between(math.floor(now) - happened.KEPT, self._rest, now)
            self._rest = 0.0
        self.ready = True

    def tell(self, hours: int, problems: Iterable[dict[str, Any]] = ()) -> dict[str, Any]:
        now, book = time.time(), self.book
        begin, zone = now - hours * happened.HOUR, None if IS_WINDOWS else alerts.server_zone(accounts.host_root())
        return {
            "host": book.host,
            "now": round(now, 3),
            "since": round(min(now, max(begin, self.unread, self.oldest)), 3),
            "hours": hours,
            "ready": self.ready,
            "servers": book.senders(now),
            **book.tell(now, hours, problems),
            "sources": [source.tell(begin, zone) for source in self.sources if source.asked],
        }

    def around(self, begin: float, end: float, servers: set[str]) -> dict[str, Any] | None:
        """What the logs say between two times about these servers, "" is this one. None: they do not reach so far, or nobody sent any."""
        reach, heard = max(self.unread, self.oldest), {happened.short_name(host).lower() for host in (self.book.host, *list(self.book.heard))}
        asked = {name or happened.short_name(self.book.host).lower() for name in servers}
        if end <= reach or not asked & heard:
            return None
        return {"whole": reach <= begin, "silent": sorted(asked - heard), "events": self.book.around(begin, end, asked)}

    def _add(self, lines: Iterable[happened.Line], now: float) -> None:
        """In pieces, because whoever wants an answer has to wait while the book is written."""
        ordered = sorted(lines, key=lambda line: line.time)
        for place in range(0, len(ordered), 2000):
            self.book.add(ordered[place:place + 2000], now)

    def _keep(self, lines: dict[str, happened.Line], now: float) -> None:
        self._add([line for place, line in lines.items() if place not in self._seen], now)
        self._until = max(self._until, now)
        self._seen = {place for place, line in lines.items() if line.time >= self._until - OVERLAP}

    # --- the journal ---------------------------------------------------------

    def _find_journal(self, now: float) -> bool:
        if not math.isinf(self.journal.first):
            return True
        rows, said, _ = ask_journal(["--system"], 1)
        if not rows:
            self.journal.asked, self.journal.trouble = True, happened.clean(said, 200) or "no lines"
            return False
        if self.ready:
            self._start_again()  # Until now the files had to do without it, and told the same things.
        self.journal.asked = True
        self.journal.first = self.oldest = math.floor(journal_time(rows[0]))
        return True

    def _ask(self, what: str, begin: float, end: float, *question: str, most: int = 0) -> tuple[dict[str, happened.Line], float]:
        """The newest lines between two times, each with its place in the journal, and since when these are all."""
        rows, said, whole = ask_journal(["-r", f"--since=@{begin:.6f}", f"--until=@{end:.6f}", *question], most or IMPORTANT_LINES)
        said = happened.clean(said, 200)
        since = begin if whole else journal_time(rows[-1]) if rows else end
        if whole:
            self.journal.trouble = said
        if since > begin:
            self.journal.limit(what, since, said)
        self._names |= {happened.short_name(str(row["_HOSTNAME"])).lower() for row in rows if row.get("_HOSTNAME")}
        found = ((row["__CURSOR"], happened.from_journal(row, self.book.host)) for row in reversed(rows))
        return {place: line for place, line in found if line}, since

    def _read_new(self, now: float) -> None:
        first, before = not self._until, self._seen
        begin = math.floor(now) - happened.DAY if first else max(self._until - OVERLAP, math.floor(now) - happened.KEPT)
        lines, since = self._ask("new lines", begin, now, most=NEWEST_LINES)
        if since > begin and not lines:
            return  # No answer in time. The next time it is asked the same again.
        self.journal.limits.pop("new lines", None)
        sure = first and self._read_goodbyes(now)
        self._keep(lines, now)
        if first:
            self._rest = begin - 1e-6
        if sure:
            self._read_ends(now)
        if since > begin:
            self.ready = False  # There were too many to read them all.
            self._read_between(begin, since, now, before | lines.keys())

    def _read_goodbyes(self, now: float) -> bool:
        """When the server said that it is going to stop, and when its journal began. A journal on a disk of its own is closed long before the end, so its last lines are not enough."""
        rows, _, whole = ask_journal(["-r", f"--since=@{math.floor(now) - happened.KEPT:.6f}", f"--until=@{now:.6f}", *GOODBYES], IMPORTANT_LINES)
        self.book.ended([line for row in reversed(rows) if (line := happened.from_journal(row, self.book.host))], whole=False)
        return whole

    def _read_ends(self, now: float) -> None:
        """How the server ended before each of its starts."""
        _, boots, _ = ask_journal(["--list-boots"], 1)
        for boot in re.findall(r"\b[0-9a-f]{32}\b", boots)[-2::-1][:30]:
            rows, _, _ = ask_journal(["-r", f"_BOOT_ID={boot}"], 40)
            lines = [line for row in reversed(rows) if (line := happened.from_journal(row, self.book.host))]
            if not lines or lines[-1].time < now - happened.KEPT:
                break
            self.book.ended(lines)

    def _read_between(self, begin: float, end: float, now: float, known: Iterable[str] = ()) -> None:
        """Of a time with too many lines only those that can tell of something. `known` are the places of those that were read already."""
        seen = set(known)

        def add(lines: dict[str, happened.Line]) -> None:
            self._add([line for place, line in lines.items() if place not in seen], now)
            seen.update(lines)

        def read(what: str, until: float, *question: str) -> float:
            lines, since = self._ask(what, begin, until, *question)
            add(lines)
            return since

        since = read("warnings", end, "-p", "warning")
        if since > begin:
            # Something fills the journal with warnings. Before that only those are read that happened.py can explain.
            read("warnings about people", since, "-p", "warning", *ABOUT_PEOPLE)
            programs = [f"SYSLOG_IDENTIFIER={name}" for name in sorted(happened.KNOWN - happened.PEOPLE)]
            since = read("known warnings", since, "-p", "warning", "_TRANSPORT=kernel", "+", *programs)
            self.unread = max(self.unread, since if since > begin else 0.0)
        quiet, talkers = ("-p", "notice..debug", "-g"), [f"SYSLOG_IDENTIFIER={name}" for name in happened.TALKERS]
        read("restarts", end, f"MESSAGE_ID={AGAIN}", f"MESSAGE_ID={NO_MEMORY}")
        add(self._ask_about_people(begin, end))
        read("messages of the kernel", end, *quiet, happened.WORTH, "_TRANSPORT=kernel", "+", *talkers)
        read("messages of Slurm", end, *quiet, happened.WORTH_OF_SLURM, "SYSLOG_IDENTIFIER=slurmctld")
        # A service that failed may work again. Of all the others nobody has to know when they were started.
        units = [f"UNIT={unit}" for unit in self.book.failing()[:200]]
        if units:
            starts, _ = self._ask("starts", begin, now, f"MESSAGE_ID={RUNS}", *units)
            self._add(starts.values(), now)

    def _ask_about_people(self, begin: float, end: float) -> dict[str, happened.Line]:
        """Everybody who reaches this server can fill its journal with wrong passwords. They must not push out the right one that came among them, so each is asked for by itself.

        But they are read together. With LDAP, a line that looks like a refusal stands before many a login, and only their order shows that it was none.
        """
        def ask(what: str, since: float, until: float, pattern: str) -> tuple[dict[str, happened.Line], float]:
            return self._ask(what, since, until, "-p", "notice..debug", "-g", pattern, *ABOUT_PEOPLE)

        let_in, _ = ask("logins", begin, end, happened.LET_IN)
        changes, _ = ask("commands and accounts", begin, end, happened.ACCOUNTS)
        refused, since = ask("refused logins", begin, end, happened.TURNED_DOWN)
        found = {**let_in, **changes, **refused}
        # Before that time, a wrong password matters only when the right one followed within an hour, from the same address.
        logins = [(moment, address) for moment, address in happened.let_in_by_password(let_in.values()) if moment - happened.HOUR < since]
        if since > begin and logins:
            guesses, since = ask("refused logins of those who were let in", begin, since, happened.wrong_passwords_from(address for _, address in logins))
            found |= guesses
            # Whoever was let in can have gone on guessing, until not even these could all be read. So those who tried most are asked for login by login.
            tried = Counter(line.text.rpartition(" from ")[2].split(" ")[0] for line in guesses.values())
            for moment, address in sorted(logins, key=lambda login: -tried[login[1]])[:20]:
                if moment - happened.HOUR < since > begin:
                    found |= ask("refused logins before a login", max(begin, moment - happened.HOUR), moment, happened.wrong_passwords_from([address]))[0]
        return found

    # --- files, and Windows --------------------------------------------------

    def _read_files(self, now: float) -> None:
        zone, lines = alerts.server_zone(accounts.host_root()), []
        for moment, host, rest, mark, name in heapq.merge(*(file.lines(zone, now) for file in self.files), key=lambda line: line[0]):
            own = happened.short_name(host).lower() in self._names
            if moment < now - happened.KEPT or (own and moment >= self.journal.first) or self._in_another_file(mark, name):
                continue
            if own or math.isinf(self.journal.first):
                self.oldest = min(self.oldest, moment)
            lines.append(happened.from_file(moment, self.book.host if own else host, rest))
            if len(lines) == 2000:
                self.book.add(lines, now)
                lines = []
        self.book.add(lines, now)

    def _in_another_file(self, mark: int, name: str) -> bool:
        """Many a line is written into two files. A line that stands twice in one of them was said twice."""
        counts = self._in_files.setdefault(mark, {})
        counts[name] = counts.get(name, 0) + 1
        if len(self._in_files) > 20_000:
            self._in_files.popitem(last=False)
        return counts[name] <= max((count for other, count in counts.items() if other != name), default=0)

    def _read_windows(self, now: float) -> None:
        begin = self._until - OVERLAP if self._until else now - happened.KEPT
        script = WINDOWS_QUESTIONS.replace("BEGIN", str(int(begin * 1000))).replace("MOST", str(WINDOWS_EVENTS))
        command = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", script]
        try:
            answer = json.loads(subprocess.run(command, check=False, capture_output=True, timeout=60, **hidden_subprocess_kwargs()).stdout.decode("utf-8", errors="replace"))
        except (OSError, subprocess.TimeoutExpired, ValueError) as exc:
            answer = {"said": dict.fromkeys(WINDOWS_LOGS, str(exc))}
        for source in self.sources:
            source.asked, source.trouble = True, happened.clean(answer["said"].get(source.name, ""), 200)
        if "rows" in answer:
            for source in self.sources:
                if source.name in answer["cut"]:
                    source.limit("events", answer["cut"][source.name] / 1000, f"the newest {WINDOWS_EVENTS}")
            self.sources[0].first = self.oldest = answer["oldest"] / 1000 or self.oldest
            self._keep({record: line for record, row in answer["rows"].items() if (line := happened.from_windows(row, self.book.host))}, now)
        self.ready = True


SERVER_LOGS = ServerLogs()
LOGS = InTime(lambda: SERVER_LOGS.read(), None, good_for=10)


def enforce_submit_policy(request: SubmitRequest, total: dict[str, float]) -> None:
    """Compare what the whole job asks for, over all nodes and tasks, with the policy."""
    policy = RUNTIME_CONFIG.get("job_policy") or default_policy()
    if not policy.get("enabled", ENABLE_SUBMIT):
        raise HTTPException(status_code=403, detail="관리자가 작업 제출을 꺼 두었습니다.")
    allowed = [item.strip() for item in policy.get("allowed_partitions", []) if item.strip()]
    blocked = [name for name in request.partition.split(",") if allowed and name not in allowed]
    if blocked:
        raise HTTPException(status_code=403, detail=f"'{blocked[0]}' 파티션에는 작업을 제출할 수 없습니다. 제출할 수 있는 파티션: {', '.join(allowed)}")
    limits = [
        ("cpu", "max_cpu", 64, "CPU 한도를 넘었습니다. 작업 하나에 최대 {:g}개, 지금 요청은 {:g}개입니다."),
        ("gpu", "max_gpu", 8, "GPU 한도를 넘었습니다. 작업 하나에 최대 {:g}개, 지금 요청은 {:g}개입니다."),
        ("memory_gb", "max_memory_gb", 256, "메모리 한도를 넘었습니다. 작업 하나에 최대 {:g}GB, 지금 요청은 {:g}GB입니다."),
        ("hours", "max_time_hours", 24, "시간 한도를 넘었습니다. 작업 하나에 최대 {:g}시간, 지금 요청은 {:g}시간입니다."),
    ]
    for key, setting, default, refusal in limits:
        limit = float(policy.get(setting, default))
        if total[key] > limit:
            raise HTTPException(status_code=403, detail=refusal.format(limit, total[key]))


def apply_template_rules(request: SubmitRequest, user: str | None) -> SubmitRequest:
    """Apply the rules that hold when a job is submitted without an approval."""
    if has_permission(user, "templates.manage"):
        return request
    policy = RUNTIME_CONFIG.get("job_policy") or default_policy()
    template = next((item for item in RUNTIME_CONFIG.get("job_templates", []) if item.get("id") == request.template_id), None)
    if template and template.get("requires_approval"):
        raise HTTPException(status_code=403, detail="승인이 필요한 템플릿입니다. 승인 요청을 보내 주세요.")
    if policy.get("allow_custom_script", True):
        return request
    if not template:
        raise HTTPException(status_code=403, detail="직접 작성한 스크립트는 제출할 수 없습니다. 템플릿을 골라 주세요.")
    return request.model_copy(update={"script": template.get("script") or ""})


def slurm_account(user: str | None) -> accounts.Account:
    """Return the Linux account that this person's Slurm commands run as."""
    if IS_WINDOWS:
        raise HTTPException(status_code=404, detail="D-aquila Windows Edition에서는 Slurm을 쓰지 않습니다.")
    if AUTH_MODE != "disabled":
        return accounts.lookup_account(str(user))
    account = accounts.process_account()
    if account.uid == 0:
        raise HTTPException(status_code=403, detail="로그인 인증이 꺼져 있어 누구의 작업인지 알 수 없습니다. 인증을 켜야 사용할 수 있습니다.")
    return account


def check_notify_email(address: str) -> None:
    if address and not messages.valid_address(address):
        raise HTTPException(status_code=400, detail=f"실패 알림을 받을 메일 주소가 올바르지 않습니다: {address}")
    if address and not messages.mail_ready(RUNTIME_CONFIG.get("alert_channels") or {}):
        raise HTTPException(status_code=400, detail="메일 서버가 설정되지 않아 실패 알림을 보낼 수 없습니다. 알림을 끄고 제출하거나 관리자에게 요청하세요.")


def slurm_viewer(user: str | None) -> accounts.Account | None:
    """Return the account to read the queue with. Operators, and servers that cannot switch, use the server account."""
    if AUTH_MODE == "disabled" or role_allows(user, "jobs.cancel"):
        return None
    account = accounts.lookup_account(str(user))
    return account if slurm_jobs.can_run_as(account) else None


def run_sbatch_request(
    request: SubmitRequest,
    user: str | None,
    audit_action: str = "job.submit",
    approved_by: str | None = None,
    remember: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Submit as `user`. The job belongs to that Linux account, just like one submitted in a terminal."""
    account = slurm_account(user)
    request.notify_email = request.notify_email.strip()
    check_notify_email(request.notify_email)
    fields = {**request.model_dump(), **(remember or {})}
    plan = slurm_jobs.plan_submission(fields)
    enforce_submit_policy(request, plan["total"])
    detail = {"name": request.name, "partition": request.partition, **plan["total"]}
    if approved_by:
        detail["approved_by"] = approved_by
    try:
        result = slurm_jobs.submit(account, plan, fields)
    except HTTPException as exc:
        audit(audit_action, account.name, {**detail, "error": exc.detail}, "error")
        raise
    audit(audit_action, account.name, {**detail, "job_id": result["job_id"]}, "ok")
    if request.notify_email:
        try:
            WATCHER.jobs.add(result["job_id"], request.name, account.name, request.notify_email, request.language)
        except OSError:
            # The job is in. Saying that it failed would make people submit it again.
            alerts.log.exception("Could not remember to watch job %s", result["job_id"])
    notify_event("job.submit", {"user": account.name, "name": request.name, "partition": request.partition, "job_id": result["job_id"]})
    return result


def submit_approved(approval: dict[str, Any]) -> None:
    """Submit an approved request for the person who asked, not for the person who approved it."""
    template = next((item for item in RUNTIME_CONFIG.get("job_templates", []) if item.get("id") == approval.get("template_id")), None)
    if not template:
        raise HTTPException(status_code=404, detail="승인된 템플릿이 삭제되어 제출할 수 없습니다.")
    request = submit_request_from_template(template, approval.get("parameters") or {})
    result = run_sbatch_request(request, approval.get("requester"), "approval.submit", approved_by=approval.get("reviewer"))
    approval["status"] = "submitted"
    approval["job_id"] = result["job_id"]
    approval["submitted_at"] = datetime.now().astimezone().isoformat(timespec="seconds")
    approval.pop("auto_submit_error", None)


MAY_BE_ASKED = ("memory_per", "gpu_type", "nodes", "ntasks", "array", "account", "qos", "dependency", "workdir", "output", "notify_email", "language")
MOST_WAITING = 50  # Requests of one person.


def submit_request_from_template(template: dict[str, Any], parameters: dict[str, Any] | None = None) -> SubmitRequest:
    params = parameters or {}
    try:
        return SubmitRequest(
            name=params.get("name") or template.get("name") or template.get("id") or "d-aquila-job",
            partition=params.get("partition") or template.get("partition") or "batch",
            cpu=int(params.get("cpu") or template.get("cpu") or 1),
            gpu=int(params["gpu"] if params.get("gpu") is not None else template.get("gpu") or 0),
            memory=str(params.get("memory") or template.get("memory") or "1G"),
            time=str(params.get("time") or template.get("time") or "01:00:00"),
            script=str(params.get("script") or template.get("script") or "#!/bin/bash\nhostname\n"),
            **{key: params[key] for key in MAY_BE_ASKED if params.get(key)},
        )
    except (ValueError, TypeError, OverflowError, RecursionError) as exc:
        raise HTTPException(status_code=400, detail="작업 요청에 올바르지 않은 값이 있습니다.") from exc


def parse_target_lines(items: list[str]) -> list[str]:
    targets: list[str] = []
    for item in items:
        for part in str(item).replace(",", "\n").splitlines():
            target = part.strip()
            if target:
                targets.append(target)
    return sorted(set(targets))


def typed_targets(items: list[str], port: int) -> list[str]:
    """What somebody wrote on the screen, the way Prometheus wants it: a server, and the port where it answers. Also many at once, as gpu[01-20]."""
    targets: list[str] = []
    for item in items:  # Each by itself: a list that has grown over the years may be longer than what is added at once.
        names, wrong, many = watched.typed(str(item))
        if wrong:
            raise HTTPException(status_code=400, detail=f"서버 이름이나 IP 주소만 적으세요: {wrong[:200]}")
        if many:
            raise HTTPException(status_code=400, detail=f"한 번에 {watched.MOST_TYPED}대까지 더할 수 있습니다. 나누어 더하세요.")
        targets += names
    return sorted({target if re.search(r":\d+$", target) else f"{target}:{port}" for target in targets})


def prometheus_test(url: str) -> dict[str, Any]:
    """Whether a Prometheus answers there, and if not, why, for the person who typed the address."""
    clean = url.rstrip("/")
    try:
        with urllib.request.urlopen(f"{clean}/api/v1/status/runtimeinfo", timeout=COMMAND_TIMEOUT) as response:
            found = json.loads(response.read().decode("utf-8")).get("status") == "success"
    except urllib.error.HTTPError as exc:
        return {"ok": False, "detail": f"이 주소에 있는 것은 Prometheus가 아니거나, 로그인을 요구합니다. (HTTP {exc.code})"}
    except (urllib.error.URLError, OSError) as exc:
        return {"ok": False, "detail": why_silent(exc)}
    except (ValueError, AttributeError, http.client.HTTPException):
        found = False
    return {"ok": found, "detail": "" if found else "이 주소에 있는 것은 Prometheus가 아닙니다."}


def prom_vector(query: str) -> list[dict[str, Any]]:
    try:
        data = prometheus("/api/v1/query", {"query": query})
        return data.get("result", [])
    except HTTPException:
        return []


def prom_series_value(query: str) -> list[dict[str, Any]]:
    rows = []
    for item in prom_vector(query):
        metric = item.get("metric", {})
        value = item.get("value", [None, None])[1]
        try:
            numeric = float(value)
        except (TypeError, ValueError):
            numeric = None
        if numeric is not None and not math.isfinite(numeric):
            numeric = None
        rows.append({"metric": metric, "value": numeric})
    return rows


def measured_servers(*keys: str) -> dict[str, sums.Numbers]:
    """Name of the server -> what its node_exporter measures now. keys: some of sums.questions(). "cpu" needs "cores" beside it."""
    names = hardware_names()
    if not names:
        return {}
    called: dict[sums.Target, str] = {}

    def ask(query: str) -> dict[sums.Target, float]:
        found = {}
        for row in prom_series_value(query):
            target = (str(row["metric"].get("instance") or ""), str(row["metric"].get("job") or ""))
            called[target] = name_in(names, row["metric"])
            if row["value"] is not None:
                found[target] = row["value"]
        return found

    asked = sums.questions()
    answers = dict(zip(keys, at_once(*(partial(ask, asked[key]) for key in keys))))
    if "cpu" in answers and answers["cores"].keys() - answers["cpu"].keys():
        answers["cpu"] = {**ask(sums.questions(sums.WIDER)["cpu"]), **answers["cpu"]}  # Some are asked seldom, and two minutes are too short to see what they do.
    if "cpu" in answers:
        answers["cpu"] = {target: percent(value) for target, value in answers["cpu"].items()}
    return sums.of_servers(answers, called)


def node_exporter_usage_by_name() -> dict[str, dict[str, float]]:
    return in_words(measured_servers("cpu", "cores", "memory_total", "memory_free", "uptime"))


def in_words(servers: dict[str, sums.Numbers]) -> dict[str, dict[str, float]]:
    """The same in the words of the lists. What is not known yet is left out."""
    usage: dict[str, dict[str, float]] = {}
    for name, numbers in servers.items():
        row = usage.setdefault(name, {})
        if "cpu" in numbers:
            row["cpu_usage_percent"] = round(numbers["cpu"], 2)
        if numbers.get("cores"):
            row["cpu_total"] = int(numbers["cores"])
        if numbers.get("memory_total"):
            row["mem_total_mb"] = int(numbers["memory_total"] / 1024 / 1024)
            if "memory_free" in numbers:
                row["memory_usage_percent"] = round(percent(100 * (1 - numbers["memory_free"] / numbers["memory_total"])), 2)
        if "uptime" in numbers:
            row["uptime_seconds"] = max(int(numbers["uptime"]), 0)
    return usage


def read_audit(limit: int) -> list[dict[str, Any]]:
    if not AUDIT_LOG_PATH.exists():
        return []
    try:
        lines = AUDIT_LOG_PATH.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    rows = []
    for line in lines[-limit:]:
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return list(reversed(rows))


@app.get("/api/health")
def health(username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    return {
        "ok": True,
        "mode": MODE.name,
        "prometheus_url": prometheus_base_url(),
        "submit_enabled": ENABLE_SUBMIT and not MODE.monitor,
        # Whoever is not signed in need not know what is old here.
        **({"version": version.shown(OWN_VERSION)} if session_user(username) else {}),
    }


@app.get("/api/discovery")
def discovery() -> dict[str, Any]:
    if IS_WINDOWS:
        gpu = read_nvidia_smi()
        return {
            "edition": "windows",
            "gear": gear_sources(),
            "commands": {
                "powershell": shutil.which("powershell"),
                "nvidia-smi": shutil.which("nvidia-smi"),
            },
            "slurm_config_paths": [],
            "munge_sockets": [],
            "prometheus": {
                "url": "",
                "ready": False,
                "targets_by_job": {"windows-local": 1},
            },
            "submit_enabled": False,
            "job_policy": {**default_policy(), "enabled": False},
            "auth": {
                "mode": AUTH_MODE,
                "pam_available": False,
                "shadow_fallback_enabled": False,
                "shadow_fallback_available": False,
                "session_seconds": AUTH_SESSION_SECONDS,
            },
            "runtime": {
                "disk_path": os.getenv("D_AQUILA_DISK_PATH") or (Path.home().anchor or "C:\\"),
                "command_timeout": COMMAND_TIMEOUT,
                "host_slurm_fallback": False,
                "gpu_count": gpu.get("summary", {}).get("count", 0),
            },
        }
    commands = {name: slurm_jobs.command_path(name) for name in ("sinfo", "squeue", "scontrol", *(() if MODE.monitor else ("sbatch", "scancel")))}
    # Looked for on the server itself. A link there may point to a place that has another name in here, so links count as they are.
    slurm_config_paths, munge_sockets = (
        [path for path in paths if os.path.lexists(accounts.host_root() + path)]
        for paths in (["/etc/slurm", "/etc/slurm-llnl"], ["/run/munge/munge.socket.2", "/var/run/munge/munge.socket.2"])
    )

    prometheus_ready, prometheus_problem = False, ""
    prometheus_targets: dict[str, int] = {}
    try:
        data = prometheus("/api/v1/targets")
        prometheus_ready = True
        for target in data.get("activeTargets", []):
            job = target.get("labels", {}).get("job", "unknown")
            prometheus_targets[job] = prometheus_targets.get(job, 0) + 1
    except HTTPException as exc:
        asker = ASKERS.get(prometheus_base_url())
        # It was waited for long enough. A second question would only take the same time again.
        prometheus_problem = why_silent(asker.silent) if asker and asker.silent else prometheus_test(prometheus_base_url())["detail"] or str(exc.detail)

    try:
        pam_service = accounts.pam_service() if AUTH_MODE == "pam" else ""
    except HTTPException:
        pam_service = ""

    return {
        "disks": disk_sources(),
        "gear": gear_sources(),
        "commands": commands,
        "slurm_config_paths": slurm_config_paths,
        "munge_sockets": munge_sockets,
        "prometheus": {
            "url": prometheus_base_url(),
            "ready": prometheus_ready,
            "problem": prometheus_problem,
            "kept": KEPT.of(prometheus_base_url()) if prometheus_ready else {},
            "targets_by_job": prometheus_targets,
        },
        "submit_enabled": not MODE.monitor and bool((RUNTIME_CONFIG.get("job_policy") or {}).get("enabled", ENABLE_SUBMIT)),
        "job_policy": RUNTIME_CONFIG.get("job_policy") or default_policy(),
        "auth": {
            "mode": AUTH_MODE,
            "pam_available": bool(pam_service),
            "pam_service": pam_service,
            "shadow_fallback_enabled": accounts.SHADOW_FALLBACK,
            "shadow_fallback_available": accounts.shadow_available(),
            "session_seconds": AUTH_SESSION_SECONDS,
        },
        "runtime": {
            "disk_path": os.getenv("D_AQUILA_DISK_PATH", "/"),
            "command_timeout": COMMAND_TIMEOUT,
            "host_slurm_fallback": slurm_jobs.HOST_FALLBACK,
        },
    }


# Every open page asks for these all the time, and on a large cluster an answer can take long. So all of them share one: many pages are no more work than a single one.
SUMMARY: InTime = InTime(lambda: answer_or_error(lambda: summary_or_reason()), None, good_for=1)
NODES: InTime = InTime(lambda: answer_or_error(lambda: nodes()), None, good_for=1)
SHARED_OLD = 90
SHARED_WAIT = 10.5  # Where there is nothing to show meanwhile. Pages wait a little longer than this.


def answer_or_error(ask: Callable[[], dict[str, Any]]) -> dict[str, Any]:
    """That there is no answer, and why, is news as well. An older answer must not stand in its place."""
    try:
        return {"answer": ask(), "at": time.monotonic()}
    except HTTPException as exc:
        return {"error": (exc.status_code, exc.detail), "at": time.monotonic()}


def shared(question: InTime, wait: float) -> dict[str, Any]:
    """While a new answer takes long the last one stands for a while, with its age in seconds. After that nobody knows how it is now."""
    last = question.last
    # When nobody asked for a while the last answer is too old to stand in. Then it is worth waiting for the new one.
    kept = question.take(wait if last and time.monotonic() + wait - last["at"] <= SHARED_OLD else SHARED_WAIT) or {"at": -math.inf}
    age = time.monotonic() - kept["at"]
    if age > SHARED_OLD:
        raise HTTPException(status_code=503, detail="서버의 응답이 늦습니다.")
    if "error" in kept:
        raise HTTPException(status_code=kept["error"][0], detail=kept["error"][1])
    return {**kept["answer"], **({"age": round(age)} if age > wait else {})}


def summary_or_reason() -> dict[str, Any]:
    """While the others are hidden, the sums of all servers would be zeros. Then it says why there are none, in the form that the page makes itself when no answer comes."""
    for ask in (dict, summary):
        numbers = ask()
        if reason := why_hidden():
            return {"unavailable": True, "error": reason, "site": site_location(), "edition": "cluster"}
    return numbers


@app.get("/api/summary")
def shared_summary() -> dict[str, Any]:
    return shared(SUMMARY, 4.5)


def summary() -> dict[str, Any]:
    if IS_WINDOWS:
        cpu_percent = RECENT.rates().get("cpu", 0.0)
        memory = psutil.virtual_memory()
        gpu = read_nvidia_smi()
        gpu_summary = gpu.get("summary", {})
        return {
            "cpu_alloc": 0,
            "cpu_total": psutil.cpu_count(logical=True) or 0,
            "slurm_cpu_total": 0,
            "cluster_core_total": psutil.cpu_count(logical=True) or 0,
            "cluster_memory_total_bytes": memory.total,
            "cluster_memory_measured_bytes": memory.total,
            "cluster_memory_used_bytes": memory.used,
            "cluster_memory_usage_percent": round(metrics_history.memory_percent(), 3),
            "cpu_usage_percent": round(cpu_percent, 3),
            "cluster_cpu_usage_percent": round(cpu_percent, 3),
            "gpu_usage_percent": gpu_summary.get("avg_utilization_percent"),
            "gpu_used": sum(1 for item in gpu.get("gpus", []) if float(item.get("utilization_percent") or 0) > 0),
            "gpu_total": int(gpu_summary.get("count") or 0),
            "jobs_running": 0,
            "jobs_pending": 0,
            "max_gpu_temp_celsius": float(gpu_summary.get("max_temperature_celsius") or 0),
            "gpu_power_watts": float(gpu_summary.get("total_power_watts") or 0),
            "ipmi_up": 0,
            "site": site_location(),
            "edition": "windows",
        }
    counts, whole = that_count(), whole_cluster()
    cpu_alloc, cpu_total, running, pending, down, boards, servers, cards = at_once(
        *(partial(prom_value, f"sum({name})") for name in ("slurm_cpus_alloc", "slurm_cpus_total", "slurm_queue_running", "slurm_queue_pending", "slurm_nodes_down", 'up{job="ipmi"}')),
        partial(measured_servers, "cpu", "cores", "memory_total", "memory_free", "rx", "tx", "link"), lambda: cards_now(hardware_names()),
    )
    now, cards = sums.together(servers, counts), sums.of_cards(cards, counts)
    return {
        "cpu_alloc": cpu_alloc,
        "cpu_total": whole["cores"] or cpu_total,
        "slurm_cpu_total": cpu_total,
        # What there is, servers that are off included. What is used of it is known only of those that answer, so "measured" says how much of the memory these have.
        "cluster_core_total": whole["cores"] or cpu_total,
        "cluster_gpu_total": whole["gpus"],
        # Slurm is often told a little less than there is.
        "cluster_memory_total_bytes": max(whole["memory"], now["memory_measured"] or 0),
        "cluster_memory_measured_bytes": now["memory_measured"] or 0,
        "cluster_memory_used_bytes": now["memory_used"] or 0,
        # None: nobody measured it. That is something else than 0.
        "cluster_memory_usage_percent": now["memory"],
        "cpu_usage_percent": now["cpu"],
        "cluster_cpu_usage_percent": now["cpu"],
        "gpu_used": cards["used"],
        "gpu_total": cards["count"],  # The cards that are measured now.
        "gpu_usage_percent": cards["usage"],
        "cluster_gpu_usage_percent": cards["usage"],
        "jobs_running": running,
        "jobs_pending": pending,
        "nodes_down": down,
        "max_gpu_temp_celsius": cards["heat"],
        "gpu_power_watts": cards["watts"],
        "ipmi_up": boards,
        "network": cluster_network(now),
        "site": site_location(),
    }


def cluster_network(now: dict[str, float | None]) -> dict[str, float] | None:
    """The traffic of all servers together. None when no node_exporter reports it."""
    if now["rx"] is None or now["tx"] is None:
        return None
    return {"rx_bytes_per_sec": bytes_per_second(now["rx"]), "tx_bytes_per_sec": bytes_per_second(now["tx"]), "link_bytes_per_sec": now["link"] or 0.0}


def that_count() -> set[str] | None:
    """The servers of which the use of the cluster is the mean: the nodes of Slurm, by all their names, as in the report. None: there is no Slurm, and all count."""
    nodes = nodes_of_last_look()
    if nodes:
        return set().union(*(names_of(row) for row in nodes if not is_login(row["name"])))
    # Slurm does not answer, or nobody asked it yet. The mean must not become one of all servers for that time.
    known = {name for name, server in LEDGER.servers().items() if server["kind"] == "slurm"}
    return known | {host for host in map(str, NAMING.hosts()) if NAMING.in_lists(host) in known} or None


def is_login(name: str) -> bool:
    """Slurm can have the server to sign in in its list. No job runs there."""
    return name.lower().startswith("login")


def nodes_of_last_look() -> list[dict[str, Any]]:
    """Until the first look, a minute after the start, what Slurm told somebody else here."""
    return LOOKED["nodes"] if LOOKED["at"] > -math.inf else NAMING.nodes


def servers_of_last_look() -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, bool]]:
    """The nodes of Slurm, the other servers, and which exporters answer. Slurm is not asked for it."""
    old = LOOKED["at"] > -math.inf and time.monotonic() - LOOKED["at"] >= clusters.OLD
    rows, names = [] if old else [dict(row) for row in nodes_of_last_look()], hardware_names()
    answers = answers_of(names)
    others = beside_slurm(rows, names, in_words(measured_servers("cores", "memory_total")), storage_view(), answers)
    add_uptime(others, names, {}, answers)
    add_sizes(rows, others)
    return rows, others, answers


def whole_cluster() -> dict[str, int]:
    """What there is. cores and gpus: of all servers. memory: in bytes, of the servers whose use is shown."""
    rows, others, _ = servers_of_last_look()
    return {
        "cores": sum(row.get("cpu_total") or 0 for row in [*rows, *others]), "gpus": sum(row.get("gpu_total") or 0 for row in [*rows, *others]),
        "memory": sum(row.get("mem_total_mb") or 0 for row in ([row for row in rows if not is_login(row["name"])] or others)) * 1024**2,
    }


def add_sizes(rows: list[dict[str, Any]], others: list[dict[str, Any]]) -> None:
    """How large each server is, so that every sum has the same servers in it, also those that are off.

    Slurm says it of its nodes, and every other server says it itself. What nobody says right now was written down before.
    """
    cards, kept, facts = devices.remembered(list(WATCHER.problems.seen))["gpus"], LEDGER.servers(), HARDWARE_FACTS["servers"]

    def gpus(row: dict[str, Any]) -> int:
        """The cards that are seen in a server count also where Slurm was not told about them."""
        return max(int(row.get("gpu_total") or 0), *(max(int(cards.get(name, (0,))[0]), CARDS_SEEN.get(name, 0)) for name in keys_of(row)))

    for row in rows:
        row["gpu_total"] = gpus(row)
        if "gpu_slices" in row:
            row["gpu_alloc"] = slurm_jobs.cards_given(row)
    for row in others:
        before = kept.get(row["name"]) or {"kind": "", "about": {}}
        about, fact = before["about"], next((facts[name] for name in keys_of(row) if name in facts), {})
        for key, name in (("cpu_total", "cores"), ("mem_total_mb", "memory_mb")):
            # A node of Slurm that is here because Slurm does not answer keeps the size that Slurm told.
            row[key] = before["kind"] == "slurm" and about.get(name) or row.get(key) or fact.get(name) or about.get(name) or 0
        row["gpu_total"] = max(gpus(row), int(about.get("gpus") or 0) if before["kind"] == "slurm" or not row.get("on") else 0)


@app.get("/api/system")
def system_metrics() -> dict[str, Any]:
    busy = RECENT.rates()
    received, sent = network.counters()
    disk_io = metrics_history.disk_counters()
    memory = psutil.virtual_memory()
    disk_path = os.getenv("D_AQUILA_DISK_PATH") or ((Path.home().anchor or "C:\\") if IS_WINDOWS else "/")
    disk = psutil.disk_usage(disk_path)
    load_avg = os.getloadavg() if hasattr(os, "getloadavg") else (None, None, None)  # Windows does not count it.
    boot_timestamp = psutil.boot_time()
    uptime_seconds = datetime.now().timestamp() - boot_timestamp
    boot_time = datetime.fromtimestamp(boot_timestamp).astimezone().isoformat(timespec="seconds")  # With its offset: the container has another clock than the reader.
    now = datetime.now().astimezone()
    os_release = read_os_release()
    gpu = read_own_gpus()

    return {
        "hostname": socket.gethostname(),
        "ip_address": local_ip(),
        "os": {
            "system": platform.system(),
            "kernel_release": platform.release(),
            "machine": platform.machine(),
            **os_release,
        },
        "time": now.isoformat(timespec="seconds"),
        "timezone": str(now.tzinfo),
        "boot_time": boot_time,
        "uptime_seconds": round(uptime_seconds),
        "uptime_human": human_duration(uptime_seconds),
        "cpu": {
            "usage_percent": round(busy.get("cpu", 0.0), 3),
            "logical_count": psutil.cpu_count(logical=True),
            "physical_count": psutil.cpu_count(logical=False),
            **{name: None if value is None else round(value, 2) for name, value in zip(("load1", "load5", "load15"), load_avg)},
        },
        "memory": {
            "total_bytes": memory.total,
            "available_bytes": memory.available,
            "used_bytes": memory.used,
            "usage_percent": round(metrics_history.memory_percent(), 3),
        },
        "disk": {
            "path": disk_path,
            "total_bytes": disk.total,
            "used_bytes": disk.used,
            "free_bytes": disk.free,
            "usage_percent": round(disk.percent, 1),
        },
        "filesystems": disks_for_screens(),
        "disk_io": {
            "read_bytes_per_sec": bytes_per_second(busy["disk_read"]),
            "write_bytes_per_sec": bytes_per_second(busy["disk_write"]),
            **disk_io,
        },
        "network": {
            "rx_bytes_per_sec": bytes_per_second(busy["net_rx"]),
            "tx_bytes_per_sec": bytes_per_second(busy["net_tx"]),
            "link_bytes_per_sec": network.link_bytes_per_sec(),
            "bytes_recv": received,
            "bytes_sent": sent,
        },
        "temperature": read_temperature(),
        "gpu": gpu,
        "edition": "windows" if IS_WINDOWS else "cluster",
    }


NO_VALUE = float("nan")
# Which exporters for graphics cards are there. It fills the gaps for cards in all questions below.
CARDS = gpu_makers.Cards()
GPU_MEMORY = "100 * sum({every used}) / sum({every whole})"
# {window} becomes the time that one point of the graph covers.
NODE_QUERIES = {
    "cpu": ("%", sums.busy("{rate}")),
    "memory": ("%", "100 * (1 - avg_over_time(node_memory_MemAvailable_bytes[{window}]) / node_memory_MemTotal_bytes)"),
    "network": ("B/s", " + ".join(sums.traffic(way, "{rate}") for way in ("receive", "transmit"))),
    "gpu": ("%", "avg by ({server}) (max by ({card}) (avg_over_time({usage}[{window}])))"),
    "gpu_temp": ("°C", "max by ({server}) (max_over_time({heat}[{window}]))"),
    "gpu_power": ("W", "sum by ({server}) (max by ({card}) (avg_over_time({watts}[{window}])))"),
    "power": ("W", " or ".join(f"max by (instance) (avg_over_time({meter}))" for meter in ("ipmi_dcmi_power_consumption_watts[{window}]", f"({power.METERS} < {power.TOO_MUCH})[{{window}}:]"))),
}
# What this server writes down by itself. Together they are its line in the graph above, where Prometheus does not have it.
OWN_NUMBERS = {"cpu": ("server_cpu",), "memory": ("server_memory",), "network": ("server_net_rx", "server_net_tx")}


def why_hidden() -> str:
    """Why nobody knows of the other servers: Prometheus was there and does not answer now. "" when it does, or where there are no others. The numbers of this server must not stand for all of them then."""
    own = socket.gethostname().split(".")[0]
    if IS_WINDOWS or all(name == own for name in asked_before().values()):
        return ""
    try:
        prometheus("/api/v1/query", {"query": "count(up)"})
    except HTTPException as exc:
        return str(exc.detail)
    return ""


def asked_before() -> dict[str, str]:
    """Address -> name of the servers that Prometheus asked when it was seen last."""
    return {**noted_instances(), **noted_servers()} if "prometheus" in WATCHER.problems.seen else {}


def percent(value: float) -> float:
    """Keep a share between 0 and 100. A counter that starts over can give a value far outside."""
    return value if math.isnan(value) else min(max(value, 0.0), 100.0)


def own_cards() -> dict[str, float]:
    """The graphics cards of this server. They stand for all there are where no exporter reports any. What these cards do not tell is left out."""
    local = read_own_gpus()["summary"]
    if not local["count"]:
        return {}
    told = {
        "gpu": local["avg_utilization_percent"], "gpu_temp": local["max_temperature_celsius"], "gpu_power": local["total_power_watts"],
        "gpu_memory": 100 * local["memory_used_mib"] / local["memory_total_mib"] if local["memory_total_mib"] else None,
    }
    return {name: value for name, value in told.items() if value is not None}


def collect_metrics() -> dict[str, float]:
    """Read the numbers that the graphs show. Whatever is not available is left out."""
    RECENT.look()
    values = {f"server_{key}": value for key, value in SERVER_SAMPLER.read().items()}
    values["server_disk"] = psutil.disk_usage(os.getenv("D_AQUILA_DISK_PATH") or ((Path.home().anchor or "C:\\") if IS_WINDOWS else "/")).percent
    values["server_temp"] = read_temperature().get("max_celsius") or NO_VALUE
    values.update(dict(list(gear.for_the_graphs(gear_view()).items())[:4 * MOST_LINES]))
    if IS_WINDOWS:
        values.update(own_cards())
        return values
    counts, usage = that_count(), measured_servers("cpu", "cores", "memory_total", "memory_free")
    now, cards = sums.together(usage, counts), sums.of_cards(cards_now(hardware_names(), not why_hidden()), counts)
    found = {"cpu": now["cpu"], "memory": now["memory"], "gpu": cards["usage"], "gpu_temp": cards["heat"], "gpu_power": cards["watts"]}
    values.update({key: value for key, value in found.items() if value is not None})
    values["gpu_memory"] = percent(prom_value(CARDS.ask(GPU_MEMORY), own_cards().get("gpu_memory", NO_VALUE) if cards["count"] else NO_VALUE))
    values.update(power_numbers())
    values.update({f"storage:{item['name']}": item["usage_percent"] for item in storage_view()["filesystems"] if "usage_percent" in item})
    # Lustre goes by its name, every other shared storage by its folder.
    values.update({f"storage:{disk['mountpoint']}": disk["usage_percent"] for disk in shared_disks()})
    try:
        rows = slurm_node_rows(usage)  # A login node is only watched where its exporter answers.
        states = run_command(["squeue", "-h", "-r", "-o", "%T"]).split()
    except HTTPException:
        return values
    add_sizes(rows, [])
    conditions = [alerts.node_condition(row["state"]) for row in rows]
    values.update({f"nodes_{name}": conditions.count(name) for name in ("idle", "busy", "warn", "down")})
    for name in ("cpu", "gpu"):
        total = sum(row[f"{name}_total"] for row in rows)
        if total:
            values[f"{name}_alloc"] = 100 * sum(row[f"{name}_alloc"] for row in rows) / total
    values["jobs_running"] = sum(state in {"RUNNING", "COMPLETING"} for state in states)
    values["jobs_pending"] = states.count("PENDING")
    return values


Moment = Annotated[float | None, Query(allow_inf_nan=False)]


@app.get("/api/history")
def metric_history(range: str = "6h", start: Moment = None, end: Moment = None) -> dict[str, Any]:
    """Return the numbers of the cluster and of this server over time."""
    begin, until = metrics_history.period(range, start, end)
    kept = HISTORY.read(begin, until)
    # The power of every single server is asked for with /api/history/nodes.
    return {**kept, "series": {name: cells for name, cells in kept["series"].items() if not name.startswith("watts:")}, "since": HISTORY.since()}


# A month on a large cluster can have thousands. The newest are what somebody asks for.
MOST_TROUBLES_THEN = 400


@app.get("/api/history/troubles")
def troubles_then(range: str = "24h", start: Moment = None, end: Moment = None) -> dict[str, Any]:
    """What was wrong in the time that the graphs show, as the report counts it."""
    begin, until = metrics_history.period(range, start, end)
    rows = report.troubles(LEDGER, begin, until, time.time())["rows"]
    return {
        "start": begin, "end": until, "number": len(rows),
        "troubles": [{**{key: row[key] for key in ("kind", "title", "since", "ended")}, "urgent": alerts.is_urgent(f"{row['kind']}:{row['place']}")} for row in rows[-MOST_TROUBLES_THEN:]],
        **unread_ledger(),
    }


def unread_ledger() -> dict[str, str]:
    """To be asked after reading. The ledger gives no error but nothing at all, and that must not look like a time in which nothing was wrong."""
    return {"unread": report.why_not_written(LEDGER.trouble)} if LEDGER.trouble else {}


def error_of_prometheus(error: str) -> dict[str, Any]:
    """away: it answered before, so something is missing now and comes when it is back. Where nobody ever had one, nothing is missing."""
    return {"error": error, **({"away": True} if "prometheus" in WATCHER.problems.seen else {})} if error else {}


def host_of_instance(labels: dict[str, Any]) -> str:
    return str(labels.get("instance") or "").rsplit(":", 1)[0]


def name_in(names: dict[str, str], labels: dict[str, Any]) -> str:
    """The name of the server behind an exporter, "" if nobody knows it. See by_address()."""
    return names.get(str(labels.get("instance") or "")) or names.get(host_of_instance(labels)) or ""


def by_address(instances: dict[str, str]) -> dict[str, str]:
    """Address -> name of the server. Where several servers stand behind one address, each with a port of its own, only address and port together have a name."""
    behind: dict[str, set[str]] = {}
    for instance, name in instances.items():
        behind.setdefault(host_of_instance({"instance": instance}), set()).add(name)
    return {instance if len(behind[host]) > 1 else host: name for instance, name in instances.items() for host in [host_of_instance({"instance": instance})]}


def names_of_instances(span: str, **moment: str) -> dict[str, str]:
    """Exporter -> name of its server during this time, such as "1d", or "30d:1h" to look once an hour. Raises when Prometheus does not answer."""
    def ask(query: str) -> list[tuple[str, str, float]]:
        rows = prometheus("/api/v1/query", {"query": query, **moment}).get("result", [])
        return [(str(row["metric"].get("instance") or ""), str(row["metric"]["nodename"]), float((row.get("value") or (0, 0))[1])) for row in rows if row.get("metric", {}).get("nodename")]

    rows = ask(f"last_over_time(node_uname_info[{span}])")
    names = {instance: name for instance, name, _ in rows}
    if any(names[instance] != name for instance, name, _ in rows):
        # The server got another name, or another server its address. What was heard last counts, and what has only just begun is not in this answer yet.
        last = {(instance, name): when for instance, name, when in ask(f"max_over_time(timestamp(node_uname_info)[{span if ':' in span else span + ':5m'}])")}
        names = {instance: name for instance, name, _ in sorted(rows, key=lambda row: last.get(row[:2], math.inf))}
    return NAMING.decide(names, when_started, now=not moment)


def when_started() -> dict[str, float]:
    return {str(row["metric"].get("instance") or ""): row["value"] for row in prom_series_value("node_boot_time_seconds") if row["value"] is not None}


def own_names() -> set[str]:
    """This server as it calls itself, and with the domain that /etc/hosts gives it. The name servers are not asked: they may be away."""
    own = socket.gethostname()
    return {own, *(name for _, names in watched.lines_of(server_file("/etc/hosts")) for name in names if name.split(".")[0] == own.split(".")[0] and not name.lower().endswith(".localdomain"))}


NAMING = naming.Naming(own_names)


# ---------------------------------------------------------------------------
# Watching for problems. What to do with them is in alerts.py.
# ---------------------------------------------------------------------------


def look_at_slurm(found: alerts.Findings) -> tuple[list[dict[str, Any]], set[str]]:
    """Add what Slurm says about its nodes. Returns them, and the names of those that are down, asleep or in maintenance."""
    usage = node_exporter_usage_by_name()
    try:
        rows = slurm_node_rows(usage)
    except HTTPException as exc:
        # A server that never had Slurm has no problem with it.
        if "slurm" in WATCHER.problems.seen and slurm_was_removed(time.time()):
            give_up("slurm")
        if "slurm" in WATCHER.problems.seen:
            found.bad.append(alerts.Problem("slurm.down", "slurm", "Slurm 응답 없음", " ".join(str(exc.detail).split())[:300]))
        else:
            found.gone |= WATCHER.problems.of_others({"slurm.down", "node.down", "node.drain"}, set())
        recall_resting()
        return [], quiet_nodes()
    if rows:
        WATCHER.problems.seen.difference_update([word for word in list(WATCHER.problems.seen) if word.startswith(naming.NOTE)])
        WATCHER.problems.seen.update({"slurm"} | NAMING.words())
        found.gone |= WATCHER.problems.of_others({"node.down", "node.drain"}, {row["name"] for row in rows})
    found.good.add("slurm.down:slurm")
    names = hardware_names()
    add_uptime(rows, names, usage, answers_of(names))
    boards = powers_of_boards()
    found.add(alerts.judge_nodes({**row, "power": board_power(f"node.down:{row['name']}", row["name"], boards)} for row in rows))
    WATCHER.resting = set().union(*(names_of(row) for row in rows if "MAINT" in row["state"].upper()))
    until = (int(time.time() // 3600) + 1) * 3600 + RESTING_KEPT  # In whole hours: a new word means a new file.
    note(RESTING_NOTE, {f"{until} {name}" for name in WATCHER.resting})
    quiet = [row for row in rows if alerts.node_condition(row["state"]) == "down" or alerts.is_planned(row["state"]) or "POWER" in row["state"].upper()]
    names = {str(row[key]).split(".")[0] if key != "addr" else row[key] for row in quiet for key in ("name", "hostname", "addr")}
    note(QUIET_NOTE, names if rows else set())
    note(NO_COMMAND, set())
    return rows, names


# Nodes of which Slurm said last that they are off, asleep or in maintenance. While it does not answer itself this is still the best that is known, also after a restart.
QUIET_NOTE = "quiet:"
# Those of them in maintenance, whose other problems nobody wants to hear of, and until when that counts without a word from Slurm. A weekend on which Slurm was stopped as well is not over sooner.
RESTING_NOTE, RESTING_KEPT = "resting:", 3 * 86400
# Since when the commands of Slurm are not there any more.
NO_COMMAND = "no-slurm-since:"
REMOVED_AFTER = 86400


def note(kind: str, words: set[str]) -> None:
    """These words of a kind are remembered, and no others."""
    seen = WATCHER.problems.seen
    seen.difference_update([word for word in list(seen) if word.startswith(kind) and word.removeprefix(kind) not in words])
    seen.update(kind + word for word in words)


def noted(kind: str) -> set[str]:
    return {word.removeprefix(kind) for word in list(WATCHER.problems.seen) if word.startswith(kind)}


def quiet_nodes() -> set[str]:
    return noted(QUIET_NOTE) | {key.split(":", 1)[1] for key, is_open in WATCHER.problems.known({"node.down"}).items() if is_open}


def recall_resting() -> None:
    """Which nodes were in maintenance when Slurm spoke last. After so long without it nobody knows whether they still are, and then people hear of them again."""
    now = time.time()
    WATCHER.resting = {name for until, _, name in (word.partition(" ") for word in noted(RESTING_NOTE)) if until.isdigit() and int(until) > now}


def slurm_here() -> bool:
    """Whether this cluster has Slurm, or had it until lately. Many have another way to share the servers, or none. There no page speaks of jobs and nodes that are given away."""
    return not IS_WINDOWS and (not MODE.monitor or "slurm" in WATCHER.problems.seen or bool(slurm_jobs.clients()) or prom_value("count(slurm_nodes_total) or count(slurm_cpus_total)", 0) > 0)


def slurm_was_removed(now: float) -> bool:
    """Its commands were not there for a whole day. A controller that is off, or a disk with the commands on it that is away for a while, is another matter."""
    if IS_WINDOWS or slurm_jobs.clients():
        note(NO_COMMAND, set())
        return False
    if any(key.startswith("storage.down:") or key == alerts.DISKS_SILENT.key for key in WATCHER.problems.items):
        note(NO_COMMAND, {str(int(now))})  # They may be on that storage, so this day does not count.
        return False
    since = min((float(word) for word in noted(NO_COMMAND) if word.isdigit()), default=now)
    since = since if since <= now else now  # Somebody corrected the clock.
    note(NO_COMMAND, {str(int(since))})
    return now - since >= REMOVED_AFTER


def give_up(name: str) -> None:
    """This program is not used here any more, so nobody misses it. When it answers again, it is one of ours again."""
    WATCHER.problems.seen.difference_update({name, *({"slurmdbd"} if name == "slurm" else ())})
    if name == "slurm":
        note(QUIET_NOTE, set())
        note(RESTING_NOTE, set())
        recall_resting()
        note(NO_COMMAND, set())
    log.warning("%s is not used here any more, so nobody misses it", name)


def powers_of_boards() -> dict[str, dict[str, Any]]:
    """Name of a server -> what its management board said about its power."""
    found: dict[str, dict[str, Any]] = {}
    for server in PARTS.last or []:
        if server.get("board_power"):
            found.setdefault(disks.short(server["name"]), server["board_power"])
    return found


def board_power(key: str, name: str, boards: dict[str, dict[str, Any]] | None = None) -> str:
    """Whether a server that does not answer has power, as its management board said. "": nobody knows.

    The boards are asked only every few minutes. That there was power before the server fell silent (since then there is this problem) says nothing.
    boards: powers_of_boards(), from whoever asks for many servers.
    """
    says = (powers_of_boards() if boards is None else boards).get(disks.short(name))
    since = (WATCHER.problems.items.get(key) or {}).get("since")
    return "" if not says or says["power"] == "on" and (since is None or says["looked"] <= since) else says["power"]


# Hosts with a node_exporter are servers. An ipmi_exporter speaks for a board, and in the Prometheus of somebody else there is anything.
SERVER_NOTE = "server:"
# The same for one of several servers behind one address, by address and port.
INSTANCE_NOTE = "server-at:"


def noted_servers() -> dict[str, str]:
    """Host -> name of every server that was ever seen in the lists of Prometheus, which forgets the name of one that is off for a day."""
    return names_noted(SERVER_NOTE)


def noted_instances() -> dict[str, str]:
    return names_noted(INSTANCE_NOTE)


def names_noted(kind: str) -> dict[str, str]:
    return dict(word.removeprefix(kind).split(" ", 1) for word in list(WATCHER.problems.seen) if word.startswith(kind) and " " in word)


def shared_addresses(names: dict[str, str]) -> set[str]:
    """Those behind which several servers stand."""
    return {alerts.host_of(key) for key in names if re.search(r"[^:]:\d+$|\]:\d+$", key)}


def note_servers(rows: list[dict[str, Any]], names: dict[str, str]) -> dict[str, str]:
    """The same for the servers that are in the lists now, and remember them."""
    asked = {alerts.host_of(row["instance"]) for row in rows}
    ours = {alerts.host_of(row["instance"]) for row in rows if row["job"] == "node-exporter" and row["answered"]}
    shared, instances = shared_addresses(names), {row["instance"] for row in rows}
    before = {host: name for host, name in noted_servers().items() if host not in shared}
    servers = {host: name for host, name in {**{host: host for host in ours}, **before, **names}.items() if host in asked and name}
    seen, words = WATCHER.problems.seen, {f"{SERVER_NOTE}{host} {name}" for host, name in servers.items()}
    words |= {f"{INSTANCE_NOTE}{key} {name}" for key, name in names.items() if key in instances and alerts.host_of(key) in shared}
    seen.difference_update([word for word in list(seen) if word.startswith((SERVER_NOTE, INSTANCE_NOTE)) and word not in words])
    seen.update(words)
    return servers


def ask_servers(rows: list[dict[str, Any]], servers: dict[str, str], leave_out: set[str]) -> dict[str, bool]:
    """Host -> whether the server itself is there, for those of which no exporter answers any more."""
    hosts, places = watched.short_names_in(server_file("/etc/hosts")), {}
    for host, items in alerts.all_silent(rows).items():
        if host not in servers or {host, servers[host]} & leave_out:
            continue
        ways = [urllib.parse.urlsplit(str(item.get("scrapeUrl") or "")) for item in items] + [urllib.parse.urlsplit(f"//{item['instance']}") for item in items]
        ports = set()
        for way in ways:
            try:
                ports.add(way.port or 0)
            except ValueError:
                pass  # That was no port.
        address = next((way.hostname for way in ways if way.hostname and watched.is_address(way.hostname)), None)
        places[host] = (address or hosts.get(host.lower()) or hosts.get(servers[host].lower()) or host, sorted(ports - {0}))
    return reach.ask(places)


def from_afar(row: dict[str, Any]) -> bool:
    """An exporter that stands elsewhere and asks this server or its board: ping, SNMP, IPMI. It goes on answering when the server is off, so it does not speak for it."""
    return "target=" in urllib.parse.urlsplit(str(row.get("scrapeUrl") or "").replace("[", "").replace("]", "")).query


def look_at_servers(rows: list[dict[str, Any]], names: dict[str, str], nodes: list[dict[str, Any]], quiet: set[str]) -> tuple[alerts.Findings, dict[str, bool]]:
    """The servers and their exporters. A server that is off is one problem, and its exporters are none of their own."""
    book = WATCHER.problems
    servers, before = note_servers(rows, names), book.known({"server.down", "target.down"})
    near = [row for row in rows if not from_afar(row)]
    LOOKED["afar"] = {(row["job"], row["instance"]) for row in rows if from_afar(row)}
    # Slurm tells about its own nodes. What was told while it did not answer itself goes on until the server answers.
    told = {key.split(":", 1)[1] for key, is_open in before.items() if is_open and key.startswith("server.down:")}
    told |= {servers.get(host, host) for host in told}
    reached = ask_servers(near, servers, quiet | (set().union(*map(names_of, nodes)) - told))
    own = socket.gethostname().split(".")[0]
    answering = {alerts.host_of(row["instance"]) for row in near if row["health"] == "up"} & servers.keys()
    alone = not any(servers[host] != own for host in answering) and not any(on and servers[host] != own for host, on in reached.items())
    boards = powers_of_boards()
    found = alerts.judge_servers(reached, servers, answering, alone, lambda host: board_power(f"server.down:{host}", servers[host], boards))
    off = {host for host, on in reached.items() if not on}
    found.add(alerts.judge_targets(rows, {**names, **servers}, quiet | off, {host for host, on in reached.items() if on}))
    # What had only begun and is not wrong any more in this way: the server went off after its exporter, or Slurm tells it now.
    found.gone |= {key for key, is_open in before.items() if not is_open} - {problem.key for problem in found.bad}
    # Slurm or the storage tells it by now.
    found.gone |= {f"server.down:{host}" for host in servers if {host, servers[host]} & quiet} & before.keys()
    found.gone |= book.of_others({"target.down", "server.down"}, {alerts.host_of(row["instance"]) for row in rows} | {"prometheus"})
    return found, reached


def server_answered(host: str) -> bool:
    """Whether the server itself answered in the last look, although its exporters do not."""
    return time.monotonic() - LOOKED["at"] < clusters.OLD and LOOKED["reached"].get(alerts.host_of(host), False)


def gpu_heat(names: dict[str, str]) -> dict[str, float]:
    heat: dict[str, float] = {}
    for row in prom_series_value(CARDS.ask("max by ({server}) ({heat})")):
        name = name_in(names, row["metric"]) or gpu_makers.server_in(row["metric"]) or host_of_instance(row["metric"])
        name = name if watched.is_address(name.strip("[]")) else name.split(".")[0]
        if row["value"] is not None:
            heat[name] = max(row["value"], heat.get(name, 0.0))
    if not heat:
        local = read_own_gpus()["summary"]
        if local["count"] and local["max_temperature_celsius"] is not None:
            heat[socket.gethostname().split(".")[0]] = local["max_temperature_celsius"]
    return heat


def remember_answers(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Note which exporters answer. One that never did was never started: something to do, but nothing that broke."""
    if not rows:
        return []  # Prometheus has just started and needs some seconds to read its lists. Nobody was taken out of them.
    seen, asked = WATCHER.problems.seen, {answer_key(row) for row in rows}
    jobs: dict[str, set[str]] = {}
    for row in rows:
        jobs.setdefault(f"up:{row['instance']}", set()).add(answer_key(row))
    # An older D-aquila noted only the instance. Where several jobs have the same one, Prometheus has to say which of them it was.
    old = {key for key in list(seen) if key.startswith("up:") and " " not in key}  # The other threads add to it meanwhile.
    open_keys = {key for key in old if len(jobs.get(key, ())) > 1 and not jobs[key] <= seen}
    seen.update(key for before in old - open_keys for key in jobs.get(before, ()))
    kept = asked | open_keys
    seen.difference_update([key for key in list(seen) if key.startswith("up:") and key not in kept])
    seen.update(answer_key(row) for row in rows if row["health"] == "up")
    silent = {answer_key(row) for row in rows if row["health"] == "down"} - seen
    if silent - ASKED_PROMETHEUS and time.monotonic() - ASKED_AT["last"] > ASK_AGAIN:
        # Before D-aquila began to note this, only Prometheus was there to see it.
        heard = asked_strictly("max by (instance, job) (max_over_time(up[15d:10m]))")
        if heard is None:
            ASKED_AT["last"] = time.monotonic()  # This is a long question. The next look must not wait for it again.
        else:
            answered = {(str(row["metric"].get("instance") or ""), row["metric"].get("job")) for row in heard if row["value"]}
            seen.update(answer_key(row) for row in rows if answer_key(row) in silent and {(row["instance"], row["job"]), (row["instance"], None)} & answered)
            seen.update(key for before in open_keys if not jobs[before] & seen for key in jobs[before])
            seen.difference_update(open_keys)
            ASKED_PROMETHEUS.update(silent)
    return [{**row, "answered": has_answered(row)} for row in rows]


def answer_key(row: dict[str, Any]) -> str:
    """Somebody else's Prometheus can call all exporters of a server by the same instance, so the job belongs to it."""
    return f"up:{row['instance']} {row.get('job') or ''}"


def has_answered(row: dict[str, Any]) -> bool:
    return row["health"] == "up" or bool({answer_key(row), f"up:{row['instance']}"} & WATCHER.problems.seen)


ASKED_PROMETHEUS: set[str] = set()
ASKED_AT = {"last": -math.inf}
ASK_AGAIN = 600


# What the last look at the cluster showed, for whoever wants to know it without asking Slurm and Prometheus again.
# quiet: servers of which Slurm or the storage says that they are down, asleep or in maintenance.
# afar: job and instance of the exporters that do not speak for the server they are named after.
# own_places: folder -> the disk or the share of this server that has it, by the name that look_at_disks() tells about.
LOOKED: dict[str, Any] = {"at": -math.inf, "nodes": [], "heat": {}, "reached": {}, "servers": {}, "quiet": set(), "own_places": {}, "afar": set()}


def look_at_cluster() -> alerts.Findings:
    found = alerts.Findings()
    names: dict[str, str] = {}
    nodes: list[dict[str, Any]] = []
    reached: dict[str, bool] = {}
    if not IS_WINDOWS:
        CARDS.look(prom_vector(gpu_makers.FIND))
        nodes, quiet = look_at_slurm(found)
        asleep = set(quiet)
        storage = storage_view()
        found.add(alerts.judge_storage(storage))
        lustre_here = {item["folder"] or item["name"] for item in storage["filesystems"]} | {server["name"] for server in storage["servers"]}
        found.gone |= {key for key in WATCHER.problems.of_others({"storage.down"}, lustre_here) if not spaces.place_of(key) and not spaces.own_place_of(key) and not inside.thing_of(key)}
        quiet |= {server[key] for server in storage["servers"] if server["state"] == "away" for key in ("name", "address")}
        rows: list[dict[str, Any]] = []
        try:
            rows = remember_answers(targets()["targets"])
            WATCHER.problems.seen.add("prometheus")
            # Asked for the last day, so that a node that is off now still has its name.
            names = hardware_names() or {}
            shared = shared_addresses(names)  # Once for all: with thousands of servers this question is a long one.
            names = {**{alerts.host_of(address): name for address, name in names.items() if alerts.host_of(address) not in shared}, **names}
            found.good.add("target.down:prometheus")
            servers, reached = look_at_servers(rows, names, nodes, quiet)
            found.add(servers)
            LOOKED["servers"] = {**noted_instances(), **noted_servers()}
        except HTTPException as exc:
            if "prometheus" in WATCHER.problems.seen:
                found.bad.append(alerts.Problem("target.down", "prometheus", "Prometheus 응답 없음", str(exc.detail)[:300]))
            else:
                found.gone |= WATCHER.problems.of_others({"target.down", "server.down"}, set())
        if MODE.collects and (nodes or "slurm" not in WATCHER.problems.seen):
            try:
                follow_servers(nodes, storage["servers"], [row["lastError"] for row in rows])
            except Exception:  # noqa: BLE001 - a list that cannot be written must not end the watching.
                log.exception("Could not bring the lists of Prometheus in line with the servers")
    heat = gpu_heat(names)
    LOOKED.update(at=time.monotonic(), nodes=nodes, heat=heat, reached=reached, quiet=set() if IS_WINDOWS else asleep)
    found.add(alerts.judge_heat(heat, alert_limits()))
    return found


def look_at_disks() -> alerts.Findings:
    limits = alert_limits()
    lustre_here = storage_view()["filesystems"]
    found = alerts.judge_file_systems(lustre_here, limits)
    disks = read_filesystems()
    here = {disk["mountpoint"] for disk in disks}
    if not disks:
        path = os.getenv("D_AQUILA_DISK_PATH") or "/"
        usage = psutil.disk_usage(path)
        disks = [{"mountpoint": path, "usage_percent": usage.percent, "free_bytes": usage.free}]
    if IS_WINDOWS:
        found.add(alerts.judge_disks(disks, limits))
        if here:
            HOW_FULL["here"] = {"at": time.monotonic(), "used": dict(found.used), "places": here}
        here = {disk["mountpoint"] for disk in disks}
        found.gone |= DRIVES_LEFT.gone([key for key in WATCHER.problems.known({"disk.full"}) if key.removeprefix("disk.full:").removesuffix(" severe") not in here], time.monotonic())
        return found
    missing, on_purpose = away_from_here(), spaces.meant_to_stay(server_file("/etc/fstab"))
    LOOKED["own_places"] = {folder: disk["mountpoint"] for disk in disks for folder in disk.get("folders", [disk["mountpoint"]])}
    found.good.add(alerts.DISKS_SILENT.key)
    wrote = {place for place in written_once() if place.startswith("/")} - on_purpose
    found.add(spaces.judge_here(disks, sorted(missing), limits, wrote))
    if here:
        HOW_FULL["here"] = {"at": time.monotonic(), "used": dict(found.used), "places": here | {item["folder"] or item["name"] for item in lustre_here}}
    WATCHER.problems.seen.difference_update(WROTE + place for place in on_purpose)
    WATCHER.problems.seen.update(WROTE + place for place in wrote)
    found.gone |= gone_from_here({*missing, *(disk["mountpoint"] for disk in disks), *(item["folder"] or item["name"] for item in lustre_here)})
    return found


DRIVES_LEFT = alerts.Vanished()  # On Windows, where people plug them in and take them out.
MOUNTED = "mount:"
WROTE = "wrote:"
LEFT_AT: dict[str, float] = {}


def written_once() -> set[str]:
    """The disks that were no read-only ones when D-aquila saw them: /home on this server, gpu01:/scratch on another."""
    return {word.removeprefix(WROTE) for word in list(WATCHER.problems.seen) if word.startswith(WROTE)}


def is_image(disk: dict[str, Any], place: str) -> bool:
    """Nobody ever wrote there, so it may be as full as it likes."""
    return bool(disk.get("read_only")) and not place.endswith(("/", ":/")) and WROTE + place not in WATCHER.problems.seen


def away_from_here() -> set[str]:
    """The disks and shares that this server mounts at every start, that were there once, and that are not there now."""
    seen, there = WATCHER.problems.seen, spaces.everywhere(server_file("/proc/1/mounts"))
    if not there:
        return set()
    wanted = set(spaces.wanted(server_file("/etc/fstab")))
    seen.difference_update([word for word in list(seen) if word.startswith(MOUNTED) and word.removeprefix(MOUNTED) not in wanted])
    seen.update(MOUNTED + folder for folder in wanted & there)
    return {folder for folder in wanted - there if MOUNTED + folder in seen}


def gone_from_here(places: set[str]) -> set[str]:
    """The problems of what this server has no longer. autofs lets go of the homes and mounts them again, so it takes a while until a disk that was full is forgotten."""
    now, found, left = time.monotonic(), set(), {}
    for key in WATCHER.problems.known({"disk.full", "storage.down"}):
        place = spaces.own_place_of(key)
        if not place or place in places:
            continue
        left[key] = LEFT_AT.get(key, now)
        if key.startswith("storage.down:") or now - left[key] >= spaces.GONE_AFTER:
            found.add(key)
    LEFT_AT.clear()
    LEFT_AT.update(left)
    return found


# How full the disks of all servers are, for the screens and until the next look. shares: who reached which shared storage since D-aquila was started.
# called: what the alarms call a share, by server and folder. "" where it is measured under another name already.
SPACES: dict[str, Any] = {"at": -math.inf, "servers": {}, "shares": set(), "called": {}}
SPACES_SECONDS = 55  # Disks do not fill up in seconds, and on a large cluster this is the longest answer of Prometheus.
MISSING = spaces.Missing()
SHARE_NOTE = "share:"
JUST_MEASURED = 2 * SPACES_SECONDS + 10  # So long the last numbers count: one look at the disks may be left out.
# For the limits of single storages: what the last look at the disks of this server showed, and the one at everything else. used: how full each was, without those that
# could not be read. places: all that the alarms can speak of. moved: a share that goes by the disk of its file server since that is measured -> that disk.
HOW_FULL: dict[str, dict[str, Any]] = {"here": {"at": -math.inf, "used": {}, "places": set()}, "afar": {"at": -math.inf, "used": {}, "places": set(), "moved": {}}}


def name_of_host(names: dict[str, str]) -> Callable[[str], str]:
    """What the lists call the server with this address or name, out of the source of a share."""
    hosts = {address: name.split(".")[0] for address, name in watched.servers_in(server_file("/etc/hosts")).items()}
    return lambda address: names.get(address) or hosts.get(address) or (address if watched.is_address(address) else address.split(".")[0].lower())


def servers_off() -> set[str]:
    return {LOOKED["servers"].get(host, host) for host, on in LOOKED["reached"].items() if not on} | LOOKED["quiet"]


def look_at_spaces() -> alerts.Findings:
    """The disks of all servers, and the storage that they share over the network."""
    if IS_WINDOWS or time.monotonic() - SPACES["at"] < SPACES_SECONDS:
        return alerts.Findings()  # Nothing new. Everything stays as it was.
    try:
        rows = prometheus("/api/v1/query", {"query": spaces.QUESTION}).get("result", [])
    except HTTPException:
        return alerts.Findings()
    names, book, own = LOOKED["servers"], WATCHER.problems, socket.gethostname().split(".")[0]
    name_of = name_of_host(names)
    found = spaces.read(rows, lambda labels: names.get(str(labels.get("instance"))) or names.get(alerts.host_of(host_of_instance(labels))) or server_of(labels, names), name_of)
    disks_here = [disk for disk in spaces.own_disks(found) if disk["server"] != own or disk["folder"] not in LOOKED["own_places"]]
    answered = {word.removeprefix(SHARE_NOTE) for word in list(book.seen) if word.startswith(SHARE_NOTE)}
    problems = book.known({"disk.full", "storage.down"})
    named = {spaces.place_of(key) for key in problems} | set(alert_limits().places)
    shared = spaces.shares(found, answered | {place.removeprefix(spaces.SHARE) for place in named if place.startswith(spaces.SHARE)})
    # What this server itself mounts at a place that look_at_disks measures, and how that calls it.
    mounts = [line.split() for line in server_file("/proc/1/mounts").splitlines()]
    told_here = {spaces.share_of(kind, device, folder, name_of)[0]: LOOKED["own_places"][folder] for device, folder, kind, *_ in (line for line in mounts if len(line) > 2) if kind in spaces.SHARED and folder in LOOKED["own_places"]}
    measured, off = {disk["server"] for disk in disks_here}, servers_off()
    for share in shared:
        mine = [told_here[name] for name in share["names"] if name in told_here]
        silent_here = any(key in book.items for key in (alerts.DISKS_SILENT.key, *(f"storage.down:{place}" for place in mine)))
        share.update(told=bool(mine) or share["from"] in measured, on=mine[0] if mine else "", expected=share["from"] in off or bool(mine) and silent_here, open=problems.get(f"storage.down:{spaces.SHARE}{share['share']}"))
    wrote = {place for place in written_once() if not place.startswith("/")}
    result = spaces.judge(disks_here, shared, alert_limits(), answered, SPACES["shares"], set(names.values()), wrote)
    book.seen.update(WROTE + place for place in wrote)
    there = {f"{disk['server']}:{disk['folder']}": {disk["server"]} for disk in disks_here}
    there |= {spaces.SHARE + share["share"]: share["reach"] | {server for server, _ in share["lost"]} for share in shared}
    noted = {f"storage.down:{spaces.SHARE}{share}" for share in answered}
    if names:
        over = MISSING.gone({*problems, *noted}, there, {one["server"] for one in found}, set(names.values()), time.time())
        result.gone |= over
        book.seen.difference_update([SHARE_NOTE + spaces.place_of(key).removeprefix(spaces.SHARE) for key in over])
        book.seen.difference_update([WROTE + place for place in wrote if place.partition(":")[0] not in set(names.values())])
    result.gone |= {key for key, is_open in problems.items() if not is_open and key.startswith("storage.down:") and spaces.place_of(key) in there} - result.good - {problem.key for problem in result.bad}
    book.seen.update(SHARE_NOTE + share["share"] for share in shared if share["reach"])
    SPACES["shares"] |= {(one["server"], one["share"]) for one in found if one["shared"] and "percent" in one}
    shown = [disk for disk in spaces.own_disks(found) if not is_image(disk, f"{disk['server']}:{disk['folder']}")]
    whole = {name: "" if share["told"] else spaces.SHARE + share["share"] for share in shared for name in share["names"]}
    # A share that is measured where it comes from has the limit of the disk there.
    lies = {name: whole[name] or share["on"] or spaces.lies_on(share, disks_here) for share in shared for name in share["names"]}
    place_of = lambda one: lies.get(one["share"], "") if one["shared"] else LOOKED["own_places"][one["folder"]] if one["server"] == own and one["folder"] in LOOKED["own_places"] else f"{one['server']}:{one['folder']}"  # noqa: E731
    moved = {spaces.SHARE + share["share"]: lies[share["names"][0]] or share["from"] for share in shared if share["told"]}
    HOW_FULL["afar"] = {"at": time.monotonic(), "used": dict(result.used), "places": set(there) - moved.keys(), "moved": moved}
    SPACES.update(at=time.monotonic(), servers=spaces.for_the_page(shown, found, place_of), called={(one["server"], one["folder"]): whole[one["share"]] for one in found if one["shared"] and one["share"] in whole})
    return result


BAYS_LEFT, PARTS_LEFT = alerts.Vanished(), alerts.Vanished()


def look_at_bays() -> alerts.Findings:
    labels, pools = rack_layout()[3], disk_pools()
    boxes = [{**box, "name": name_of_box(box, labels)} for box in disks_view() or []]
    found = alerts.judge_bays(boxes, pools, WATCHER.problems.known({"disk.failed"}))
    checks = pool_checks()
    found.add(alerts.judge_checks(checks, WATCHER.problems.known({"disk.failed"})))
    found.gone |= BAYS_LEFT.gone(disks_that_left(boxes, set(pools), checks), time.monotonic())
    return found


def files_were_read(*asked: InTime) -> bool:
    """Whether the files with the accounts say who is asked. While one cannot be read, nobody was taken out of it."""
    return all(one.last["state"] in {"ok", "none"} for one in asked)


def disks_that_left(boxes: list[disks.Box], with_pools: Iterable[str] = (), checks: dict[str, dict[str, Any]] | None = None) -> set[str]:
    """The problems of disks that nobody lists any more: somebody took the storage array or the account of the board out of the settings, or the bay is gone. The same for a whole box, and for the pools of a server that left."""
    if not DISKS.last or not files_were_read(ASKED_ARRAYS, ASKED_BOARDS):
        return set()
    book, found = WATCHER.problems, set()
    there = {f"{box['id']}:{bay}" for box in boxes for bay in ("together", *(bay["slot"] for bay in box["slots"]))}
    # Since the start of D-aquila these have said nothing, so nobody knows what they have.
    silent = tuple(f"{one}/" for source in (ARRAYS, BOARD_DISKS) for name in source.never_answered() for one in (name, disks.short(name)))
    without_prometheus = "target.down:prometheus" in book.known({"target.down"})
    for key in book.known({"disk.failed"}):
        place = key.split(":", 1)[1].removesuffix(" weak").removesuffix(alerts.WORN)
        if place.endswith(" pool"):
            left = not without_prometheus and place.partition(":")[0] not in with_pools
        elif place.endswith((alerts.DAMAGED, alerts.MENDED)):
            server, _, pool = place.rpartition(" ")[0].partition(":")
            about = (checks or {}).get(server)
            left = not without_prometheus and (about is None or about["fresh"] and not any(f"{pool} ".startswith(f"{one} ") for one in (*(row["pool"] for row in about["pools"]), *about["unsure"])))
        else:
            left = bool(re.search(r":(\d+|together)$", place)) and place not in there and not place.startswith(silent)
        if left:
            found.add(key)
    return found


# GPUs, cables and clocks change seldom, and a large cluster has thousands of values about them. One look serves two rounds of the watching.
DEVICES_SECONDS = 50
DEVICES: dict[str, Any] = {"at": -math.inf, "found": alerts.Findings(), "nodes": [], "measured": set(), "there": None, "ports": {}}
WIRES = f'{{__name__=~"node_network_(up|speed_bytes)",device!~"{network.NOT_REAL}|{devices.COME_AND_GO}"}}'
INFINIBAND = '{__name__=~"node_infiniband_(state_id|rate_bytes_per_second)"}'
GPU_PROGRAMS = re.compile(r"dcgm|gpu|nvidia|amd|xpu", re.I)  # The names of the jobs that ask for GPUs and nothing else.
CARDS_OF: dict[str, dict[str, int]] = {}  # Exporter -> who made the cards that it told of last, and how many there were.


def asked_strictly(query: str) -> list[dict[str, Any]] | None:
    """None when there is no answer. An empty one can mean that something is not there any more."""
    try:
        prometheus_rows = prometheus("/api/v1/query", {"query": query}).get("result", [])
    except HTTPException:
        return None
    rows = []
    for row in prometheus_rows:
        try:
            value = float(row["value"][1])
        except (KeyError, IndexError, TypeError, ValueError):
            continue
        rows.append({"metric": row.get("metric") or {}, "value": value if math.isfinite(value) else None})
    return rows


RACK_MEMORY: dict[str, dict[str, Any]] = {}


def look_at_racks() -> alerts.Findings:
    known = WATCHER.problems.known({"rack.power"})
    given = {rack["id"] for rack in hardware.clean_racks(rack_layout()[1]) if rack["watts_max"]}
    if not given:
        return alerts.Findings(gone=set(known))
    view, away, boards = hardware_view(), servers_off(), powers_of_boards()
    asleep = {name for row in LOOKED["nodes"] or [] if ASLEEP.search(str(row.get("state") or "")) for name in names_of(row)}
    says: dict[str, dict[str, str]] = {}
    for server in view["servers"]:
        if server["rack"] in given and server["kind"] not in {hardware.GEAR, hardware.BOX}:
            name, on = server["name"], server.get("on")
            off = on is not True and (name in asleep or (boards.get(disks.short(name)) or {}).get("power") == "off")
            says.setdefault(server["rack"], {})[name] = server["watts_from"] or ("off" if off else "away" if on is False or on is None and name in away else "")
    return devices.judge_racks([rack for rack in view["racks"] if rack["id"] in given], known, RACK_MEMORY, says, {server["name"] for server in view["servers"]}, time.monotonic())


def own_gpu_count() -> int | None:
    """What nvidia-smi or the kernel says about this server. A card that is divided into slices (MIG) counts once. None: nobody can tell."""
    output, error = run_command_optional(["nvidia-smi", "--query-gpu=index", "--format=csv,noheader"], timeout=4)
    return (0 if error else sum(line.strip().isdigit() for line in output.splitlines())) or len(gpu_makers.in_the_kernel()) or None


def look_at_devices() -> alerts.Findings:
    if time.monotonic() - DEVICES["at"] >= DEVICES_SECONDS:
        DEVICES.update(found=judge_devices(time.time()), at=time.monotonic())
    return DEVICES["found"]


def judge_devices(now: float) -> alerts.Findings:
    """GPUs, the air of the room, cables, clocks, and the service of Slurm that writes down past jobs."""
    found, seen = alerts.Findings(), WATCHER.problems.seen
    memory = devices.remembered(list(seen))
    if IS_WINDOWS:
        count = own_gpu_count()
        found.add(devices.judge_gpus({socket.gethostname().split(".")[0]: devices.Gpus(count)} if count else {}, (), {}, (), memory, now))
    else:
        air = {server["label"]: server["inlet"] for server in parts_view() or [] if server.get("inlet") is not None and now - (server.get("looked") or 0) < parts.Servers.GOOD_FOR}
        found.add(devices.judge_room(air, alert_limits()))
        found.add(look_at_slurmdbd(now))
        up = asked_strictly("max by (instance, job) (up)")
        if up:
            found.add(judge_exporters(up, memory, now))
    kept = devices.words(memory)
    seen.difference_update({word for word in list(seen) if devices.is_word(word)} - kept)
    seen.update(kept)
    return found


# The network cards of all servers. The address of one that is only made up, such as that of a container, stands in no switch.
CARDS_OF_SERVERS = f'node_network_info{{address!~"|00:00:00:00:00:00",device!~"{network.NOT_REAL}|{devices.COME_AND_GO}"}}'


def called_in_lists() -> dict[str, str]:
    """Any name or address of a server -> its name in the lists. Slurm may call it otherwise than it calls itself."""
    return {server["address"]: server["name"] for server in storage_view()["servers"]} | {name: node["name"] for node in LOOKED["nodes"] or DEVICES["nodes"] for name in names_of(node)}


def names_in_lists(names: dict[str, str]) -> Callable[[dict[str, Any]], str]:
    """Says of which server a row of Prometheus speaks, by its name in the lists."""
    called = called_in_lists()

    def named(labels: dict[str, Any]) -> str:
        name = server_of(labels, names)
        return called.get(name) or called.get(host_of_instance(labels)) or name

    return named


def judge_exporters(up: list[dict[str, Any]], memory: devices.Memory, now: float) -> alerts.Findings:
    """What Prometheus knows of the devices in the servers. `up`: which exporters it asks, and whether they answer."""
    found, own = alerts.Findings(), socket.gethostname().split(".")[0]
    known = hardware_names()
    names = known or {}
    nodes = DEVICES["nodes"] = LOOKED["nodes"] or DEVICES["nodes"]
    DEVICES["measured"], DEVICES["there"] = set(), None  # For the inspection: the servers whose clock and cables were looked at just now.
    storage, called = storage_view()["servers"], called_in_lists()
    named = names_in_lists(names)

    # Once also without a switch, or the first one would show for half an hour no server at its ports.
    if (typed_gear() or not ADDRESSES_OF_SERVERS) and (cards := prom_vector(CARDS_OF_SERVERS)):
        addresses = {re.sub(r"[^0-9a-f]", "", str(row["metric"].get("address")).lower()): named(row["metric"]) for row in cards}
        ADDRESSES_OF_SERVERS.update({address: name for address, name in addresses.items() if len(address) == 12})
    clocks = asked_strictly("node_time_seconds - timestamp(node_time_seconds)")
    started = {named(row["metric"]): now - row["value"] for row in prom_series_value("node_time_seconds - node_boot_time_seconds") if row["value"] is not None}
    states = asked_strictly(CARDS.states())
    gpus = devices.gpus_of(states or [], named, gpu_makers.names_of_cards(prom_vector(gpu_makers.NAMES)) if "nvidia_smi" in CARDS.there else {})
    if own not in gpus and (count := own_gpu_count()):
        gpus[own] = devices.Gpus(count)
    blind = {named(row["metric"]) for row in up if row["value"] and GPU_PROGRAMS.search(str(row["metric"].get("job"))) and states is not None}
    # A server with cards of two makers has an exporter for each. While one of them is away, only the cards of the other are seen, and none is broken.
    for its in gpus.values():
        for (maker, exporter), number in its.told.items():
            CARDS_OF.setdefault(exporter, {})[maker] = number
    for row in up:
        its, exporter = None if row["value"] else gpus.get(named(row["metric"])), str(row["metric"].get("instance") or "")
        for maker, number in CARDS_OF.get(exporter, {}).items() if its and its.told else ():
            if maker not in {whose for whose, _ in its.told}:
                its.told[maker, exporter], its.unheard = number, its.unheard + number
    found.add(devices.judge_gpus(gpus, blind, started, WATCHER.problems.known({"gpu.failed"}), memory, now))

    if clocks:
        ahead: dict[str, float] = {}
        for row in clocks:
            name = named(row["metric"])
            if row["value"] is not None and abs(row["value"]) < abs(ahead.get(name, math.inf)):
                ahead[name] = row["value"]
        DEVICES["measured"] = set(ahead)
        found.add(devices.judge_clocks(ahead, own))
        wires, infiniband = asked_strictly(WIRES), asked_strictly(INFINIBAND)
        ports = devices.ports_of(wires, infiniband, named)
        devices.leave_out_ethernet(ports, {named(row["metric"]) for row in prom_vector('group by (instance) (node_network_info{device=~"ib.*"})')} if infiniband else set(), memory)
        if wires is not None and infiniband is not None:  # Or a port that nobody could ask about would look like one that is gone.
            DEVICES["ports"] = ports
        found.add(devices.judge_links(ports, ahead, {False: devices.told(wires, False, memory), True: devices.told(infiniband, True, memory)}, memory, now))

    # A silent server that is known only by its address may be any of those that are missed.
    unknown = any(not row["value"] and watched.is_address(host_of_instance(row["metric"]).strip("[]")) and host_of_instance(row["metric"]) not in {*names, *called} for row in up)
    if known is not None and not unknown and (nodes or "slurm" not in WATCHER.problems.seen):
        # After some minutes without Prometheus its answer has only the servers that it has asked again so far. The others in its lists have not left.
        listed = {word.removeprefix("up:").split(" ")[0] for word in list(WATCHER.problems.seen) if word.startswith("up:")}
        there = {own} | {named({"instance": instance}) for instance in listed} | {named(row["metric"]) for row in up} | {row["name"] for row in [*nodes, *storage]}
        DEVICES["there"] = there
        devices.forget_others(memory, there)
        found.gone |= {key for key, item in list(WATCHER.problems.items.items()) if item["kind"] in devices.KINDS and item.get("server") and item["server"] not in there and not gear.is_gear(item["server"])}
        # The exporters of GPUs may call a server otherwise. One that still says how hot it is has not left.
        found.gone |= {key for key, item in list(WATCHER.problems.items.items()) if item["kind"] == "gpu.hot" and item.get("server") and item["server"] not in there | LOOKED["heat"].keys()}
    return found


# Memory that goes bad and connections that damage what goes through them (signs.py). For the inspection: how many servers count the errors of their memory, None when nobody could tell, and whether the connections could be looked at.
SIGNS: dict[str, Any] = {"at": -math.inf, "found": alerts.Findings(), "counted": None, "lines": False}


def look_at_signs() -> alerts.Findings:
    if not IS_WINDOWS and time.monotonic() - SIGNS["at"] >= signs.EVERY:
        names, now = hardware_names(), time.time()
        begin = signs.reach_back(signs.remembered(list(WATCHER.problems.seen)), now)[1]
        seen = None if names is None else signs.look(asked_strictly, names_in_lists(names), begin, now, LEDGER.zone)
        if seen is None:
            return alerts.Findings()  # Everything stays as it was.
        SIGNS.update(found=judge_signs(seen, now), at=time.monotonic(), counted=None if seen.counted is None else len(seen.counted), lines=seen.lines is not None)
    return SIGNS["found"]


def judge_signs(seen: signs.Seen, now: float) -> alerts.Findings:
    book, called, facts, there = WATCHER.problems, called_in_lists(), HARDWARE_FACTS, DEVICES.get("there")
    memory = signs.remembered(list(book.seen))
    about = {called.get(name, name): fact for name, fact in list(facts["servers"].items())}
    found = signs.judge(seen, memory, signs.Around(
        today=ledger.day_of(now, LEDGER.zone).toordinal(),
        known={key: (bool(item["opened"] and not item.get("closed")), (item["server"],) if item.get("server") else tuple(item.get("servers") or ())) for key, item in list(book.items.items()) if item["kind"] in signs.KINDS},
        there=there and there | {socket.gethostname().split(".")[0]}, ports=DEVICES.get("ports") or {},
        # Before anybody knows what the servers are, a virtual one would look like any other.
        real=lambda server: bool(facts["at"]) and not hardware.is_virtual(about.get(server, {}).get("vendor") or "", about.get(server, {}).get("model") or ""),
        by_switch=signs.told_by_switches(gear_view()),
    ), now)
    kept = devices.words(memory)
    book.seen.difference_update({word for word in list(book.seen) if signs.is_word(word)} - kept)
    book.seen.update(kept)
    return found


# What goes on inside the servers, for the screens and until the next look (inside.py). rested: server -> when somebody worked on it, or Slurm let it sleep, for the last time. said: server -> its last word, however long ago. programs: server -> the fingerprint of the program that tells all this.
INSIDE: dict[str, Any] = {"at": -math.inf, "found": alerts.Findings(), "servers": {}, "rested": {}, "said": {}, "programs": {}}
INSIDE_SECONDS = 55  # The servers write it down once a minute.


def unwatched() -> list[dict[str, str]]:
    """The services and folders of which nobody wants to hear: server ("" is every one of them) and what, a unit or a folder."""
    return [row for row in RUNTIME_CONFIG.get("unwatched") or [] if isinstance(row, dict) and all(isinstance(row.get(key), str) for key in ("server", "what"))]


def is_unwatched(server: str, what: str) -> bool:
    return any(row["what"] == what and (not row["server"] or care.one_name(row["server"]) == care.one_name(server)) for row in unwatched())


def inside_of(row: dict[str, Any]) -> dict[str, Any] | None:
    """What this server of the lists said last about its services, its folders and its last start. None: nothing, or that is long ago."""
    return next((INSIDE["servers"][name] for name in (row["name"], *sorted(names_of(row))) if name in INSIDE["servers"]), None) if time.monotonic() - INSIDE["at"] < inside.OLD else None


def look_at_inside() -> alerts.Findings:
    if not IS_WINDOWS and time.monotonic() - INSIDE["at"] >= INSIDE_SECONDS:
        rows = asked_strictly(inside.QUESTION)
        here = own_numbers(OWN_STATES)
        if rows is None and not here:
            return alerts.Findings()  # Everything stays as it was.
        INSIDE.update(found=judge_inside(rows or [], here or [], time.time()), at=time.monotonic())
    return INSIDE["found"]


def judge_inside(rows: list[dict[str, Any]], here: list[dict[str, Any]], now: float) -> alerts.Findings:
    """rows: what the servers wrote down, by Prometheus. here: the same of this one, out of its file."""
    names, book, own = hardware_names() or {}, WATCHER.problems, socket.gethostname().split(".")[0]
    named, own = names_in_lists(names), called_in_lists().get(own, own)
    servers = inside.read(rows, named)
    if set(servers) - {own}:
        ahead = {named(row["metric"]): row["value"] or 0 for row in prom_series_value("node_time_seconds - timestamp(node_time_seconds)")}
        for server, one in servers.items():
            if abs(ahead.get(server, 0)) > WRONG_CLOCK:
                inside.put_right(one, ahead[server])
    if here:
        servers[own] = inside.read(here, lambda _labels: own)[own]
    memory, hushed = inside.remembered(list(book.seen)), book.hushed(now)
    nodes_here = LOOKED["nodes"] or DEVICES["nodes"]  # The last ones that Slurm told, while it does not answer.
    asleep = {name for node in nodes_here if "POWER" in str(node["state"]).upper() for name in names_of(node)}
    # As inside.not_later(): the clock of this server may have been wrong until now.
    for name, new in (("rested", {server: now for server in servers if hushed(server) or server in asleep}), ("said", {})):
        INSIDE[name] = {server: min(when, now) for server, when in (INSIDE[name] | new).items()}
    off, name_of = servers_off(), name_of_host(LOOKED["servers"])

    def expected(server: str, at: float) -> bool:
        """Slurm needs a while to call a node down, and a problem is over only some minutes after its server is back. What had begun before the last word of the server is another trouble, such as an exporter that is silent for weeks."""
        since = INSIDE["said"].get(server, -math.inf) - 2 * alerts.INTERVAL
        told = (row for row in book.history() if row["server"] == server and row["kind"] in {"node.down", "server.down", "target.down"} and row["since"] >= since)
        return INSIDE["rested"].get(server, 0) > at - 1800 or any(row["since"] <= at + 300 and (row["ended"] is None or row["ended"] >= at - 600) for row in told)

    def goes_on(key: str) -> bool:
        return key in book.items and not book.items[key].get("ended")

    known = {key: is_open for key, is_open in book.known({*inside.KINDS, inside.FOLDER, inside.DRIVER}).items() if inside.thing_of(key)}
    found = inside.judge(servers, memory, inside.Around(
        own=own, nodes={name for node in nodes_here for name in names_of(node)} if nodes_here or "slurm" not in book.seen else None, open=goes_on, known=known, expected=expected,
        away=lambda kind, source: spaces.share_of(kind, source, "", name_of)[1] in off, ignored=is_unwatched, when=message_writer().when,
    ), now)
    INSIDE["said"].update({server: one.read for server, one in servers.items() if "start" in one.parts})  # While it starts, it has nothing to say yet.
    INSIDE.update(servers=inside.for_the_page(servers, memory, is_unwatched, now), programs={server: one.program for server, one in servers.items() if now - one.read <= inside.OLD})
    there = DEVICES.get("there")
    if there:  # Only when it is certain which servers there are.
        inside.forget_others(memory, there | {own})
        found.gone |= {key for key in known if not inside.is_several(server := inside.thing_of(key)[1]) and server not in {*there, own}}
    kept = inside.words(memory)
    book.seen.difference_update({word for word in list(book.seen) if inside.is_word(word)} - kept)
    book.seen.update(kept)
    return found


# Slurm goes on without it, so nobody is told before it was silent for some minutes: it may be busy or start again.
SLURMDBD: dict[str, Any] = {"at": -math.inf, "found": alerts.Findings(), "silent": None}
SLURMDBD_SECONDS, SLURMDBD_PATIENCE = 300, 300
SLURMDBD_SILENT = re.compile(r"persist|connection refused|timed out|unreachable|no route|connect failure|talking to the database|connect to (the )?database", re.I)


def slurmdbd_answers() -> bool | None:
    """Asks for the nodes that are away now, which is little. None: it cannot be told. Raises LookupError where Slurm does not use it."""
    try:
        slurm_jobs.active_client()
    except HTTPException:
        return None
    try:
        slurm_jobs.run_slurm(["sacctmgr", "-n", "-P", "show", "event", "format=Cluster"], timeout=8)
    except HTTPException as exc:
        if "supported accounting_storage" in str(exc.detail):
            raise LookupError from exc
        return False if exc.status_code == 504 or SLURMDBD_SILENT.search(str(exc.detail)) else None
    return True


def look_at_slurmdbd(now: float) -> alerts.Findings:
    state, seen, key = SLURMDBD, WATCHER.problems.seen, "slurm.down:slurmdbd weak"
    if not LOOKED["nodes"]:
        return alerts.Findings()  # Slurm itself is away or not here. That is told already, and every question to it would take long.
    if time.monotonic() - state["at"] < (SLURMDBD_SECONDS if state["silent"] is None else 0):
        return state["found"]
    found = alerts.Findings()
    try:
        answers = slurmdbd_answers()
    except LookupError:
        seen.discard("slurmdbd")
        answers, state["silent"] = None, None
        found.gone.add(key)
    if answers:
        seen.add("slurmdbd")
        state["silent"] = None
        found.good.add(key)
    elif answers is False and "slurmdbd" in seen:
        state["silent"] = state["silent"] or now
        if now - WATCHER.right(state["silent"]) >= SLURMDBD_PATIENCE:
            detail = "작업은 계속 실행되지만, 그동안 끝난 작업과 사용량이 기록되지 않습니다. slurmdbd 서비스와 데이터베이스가 실행 중인지 확인하세요."
            found.bad.append(alerts.Problem("slurm.down", "slurmdbd weak", "Slurm 기록 서비스(slurmdbd) 응답 없음", detail, state["silent"]))
    state.update(at=time.monotonic(), found=found)
    return found


def look_at_clusters() -> alerts.Findings:
    known = WATCHER.problems.known({"cluster.silent", "cluster.problem"})
    return alerts.judge_clusters(cluster_rows(), known, message_writer().when, clusters.OLD)


def look_at_parts() -> alerts.Findings:
    servers = parts_view() or []
    found = alerts.judge_parts(servers)
    # This part is only there while the board complains.
    found.good |= {f"part.failed:{server['name']}:other:{parts.STORAGE}" for server in servers if server["reach"] == "ok" and not server["parts"].get("other")}
    found.gone |= PARTS_LEFT.gone(parts_that_left(servers), time.monotonic())
    return found


def parts_that_left(servers: list[dict[str, Any]]) -> set[str]:
    """The same for the other parts. A list without a part counts only when it is a new one."""
    book, found = WATCHER.problems, set()
    if not servers or not files_were_read(ASKED_PARTS) or book.known({"slurm.down", "target.down"}).keys() & {"slurm.down:slurm", "target.down:prometheus"}:
        return found  # Who does not answer cannot say which servers there are.
    rows = {server["name"]: server for server in servers}
    for key in book.known({"part.failed"}):
        if signs.is_mine(key):
            continue  # No board lists these.
        place = key.split(":", 1)[1].removesuffix(" weak")
        server = rows.get(place.partition(":")[0])
        listed = {f"{server['name']}:{kind}:{part['name']}" for kind, several in server["parts"].items() for part in several} if server else set()
        without_account = server and server["source"] == "bmc" and server["reach"] == "none"
        if not server or without_account or listed and not server["old"] and place not in listed:
            found.add(key)
    return found


def look_at_gear() -> alerts.Findings:
    """Switches, UPS and the power units of the racks. They are asked in threads of their own, so this never waits."""
    ask_gear()
    problems = list(WATCHER.problems.items.items())
    # Whose cable is pulled says so itself, and for one that is down, asleep or in maintenance every port that leads to it is dark.
    heard = DEVICES["measured"] | LOOKED["quiet"] | {item["server"] for _key, item in problems if item["kind"] in {"node.down", "server.down", "storage.down"} and item.get("server") and not item.get("ended")}
    rows = gear_view()
    found = gear.findings(rows, heard.__contains__, {key: item["server"] for key, item in problems if item["kind"] in gear.ALL_KINDS and gear.is_gear(item.get("server"))})
    for place, problem in enumerate(found.bad):
        if problem.kind == gear.DOWN_KIND and not problem.place.endswith(" weak") and (alone := links.only_way(rows, problem.place, server_called())):
            found.bad[place] = replace(problem, detail=gear.one_line(problem.detail, f"이 스위치로만 연결된 서버 {len(alone)}대: {alerts.listed(alone)}"))
    return found


# The cables of InfiniBand, see links.py.
FABRIC, FABRIC_PATH = links.Fabric(), GENERATED_DIR / "fabric.json"
FABRIC_LOOK: dict[str, Any] = {"at": -math.inf, "found": alerts.Findings(), "read": False}
FABRIC_SECONDS = 55


def server_called() -> Callable[[str], str]:
    """What the lists call the server with this name. "" when there is no such server."""
    known = {name.split(".")[0].lower(): name for name in {*HARDWARE_FACTS["servers"], *DEVICES["measured"], *(row["name"] for row in LOOKED["nodes"] or DEVICES["nodes"])} if not watched.is_address(name)}
    known |= {name.split(".")[0].lower(): called for name, called in called_in_lists().items() if not watched.is_address(name)}
    return lambda name: known.get(name.split(".")[0].lower(), "")


def look_at_fabric() -> alerts.Findings:
    if not FABRIC_LOOK["read"]:
        FABRIC_LOOK["read"] = True
        try:
            FABRIC.load(json.loads(FABRIC_PATH.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            pass
    if IS_WINDOWS or time.monotonic() - FABRIC_LOOK["at"] < FABRIC_SECONDS:
        return FABRIC_LOOK["found"]
    rows = [*(asked_strictly(links.QUESTION) or []), *({**row, "metric": {**row["metric"], "instance": ""}} for row in own_numbers(OWN_FABRIC) or [])]
    if FABRIC.take(links.readings(rows)):
        keep_on_disk(FABRIC_PATH, json.dumps(FABRIC.as_data(), ensure_ascii=False))
    tell_themselves = {server for server, ports in DEVICES["ports"].items() if any(map(devices.is_infiniband, ports))}
    watched_switches = {word.lower() for row in gear_view() if row["reach"] != "new" and row["ports"] for word in (row.get("called"), row["name"]) if word}
    known = {key for key in WATCHER.problems.known({links.KIND}) if key.startswith(f"{links.KIND}:fabric ")}
    FABRIC_LOOK.update(found=links.judge(FABRIC, time.time(), server_called(), servers_off(), tell_themselves, watched_switches, known), at=time.monotonic())
    return FABRIC_LOOK["found"]


def has_links() -> bool:
    return bool(FABRIC.cables or HARDWARE_FACTS["switches"] or any(port.get("peer") for row in gear_view() for port in row["ports"].values()))


def look_at_services() -> alerts.Findings:
    """Web pages, ports and tasks that somebody put on the lists. The services are asked in a thread of their own, so this never waits."""
    now, when = time.time(), message_writer().when
    TASKS.was_away(WATCHER.began[1], WATCHER.began[0])
    known = [(key, item["kind"]) for key, item in list(WATCHER.problems.items.items())]
    own_port = certificates.TLS.port if certificates.TLS.on else 0
    found = services.judge(SERVICES.rows(now), [key for key, kind in known if kind in services.KINDS], now, lambda moment: ledger.day_of(moment, LEDGER.zone).isoformat(), own_port)
    found.add(tasks.judge(TASKS.rows(now), [key for key, kind in known if kind in tasks.KINDS], when))
    return found


def look_at_kubernetes() -> alerts.Findings:
    """Asked in a thread of its own as well."""
    known = {key for key, item in list(WATCHER.problems.items.items()) if item["kind"] in kube.KINDS}
    return kube.judge(KUBE.rows(), known, time.time(), server_called(), servers_off()) if known or typed_kubernetes() else alerts.Findings()


def look_at_own_files() -> alerts.Findings:
    """D-aquila itself. The graphs are written every 15 seconds, so they know first when nothing can be written any more, and when it works again."""
    AUDIT.again(AUDIT_LOG_PATH)
    found = own_files.judge_own(HISTORY.trouble or LEDGER.trouble or AUDIT.trouble, RUNTIME_CONFIG.get("restored") or {}, MONTHLY.worst(), time.time(), message_writer().when, BACKUPS.trouble, BACKUPS.damaged)
    certificates.TLS.look()
    found.add(certificates.TLS.judge(time.time()))
    found.add(copy_away.judge(copy_away.read(GENERATED_DIR), time.time(), message_writer().when, time.monotonic() - STARTED))
    return found


def all_jobs() -> list[dict[str, Any]]:
    # Not asked for by user: one account that was deleted would make squeue refuse the whole question.
    return slurm_jobs.queue(None, ["-t", "all"], sizes=False)


def finished_tasks(job_id: str) -> list[dict[str, Any]] | None:
    try:
        return slurm_jobs.accounting_jobs(None, [f"--jobs={job_id}"])
    except HTTPException:
        return None


def job_exit_code(job_id: str) -> str:
    try:
        return next((row["exit_code"] for row in slurm_jobs.controller_jobs(job_id, None)), "")
    except HTTPException:
        return ""


def message_writer() -> alerts.Writer:
    return alerts.Writer(configured_site_location()["name"] or socket.gethostname(), None if IS_WINDOWS else alerts.server_zone(accounts.host_root()), note_in_alarms)


# By the names in sight.py.
LOOKS = {
    "servers": alerts.Look(look_at_cluster), "space": alerts.Look(look_at_disks, alerts.DISKS_SILENT), "spaces": alerts.Look(look_at_spaces), "disks": alerts.Look(look_at_bays),
    "parts": alerts.Look(look_at_parts), "devices": alerts.Look(look_at_devices), "racks": alerts.Look(look_at_racks), "inside": alerts.Look(look_at_inside), "signs": alerts.Look(look_at_signs), "clusters": alerts.Look(look_at_clusters), "gear": alerts.Look(look_at_gear),
    "services": alerts.Look(look_at_services),
}


def last_seen() -> dict[str, float]:
    """How many seconds ago D-aquila saw each of these. A question without an answer leaves everything as it was, so this is the only sign that it is blind."""
    now, items = time.monotonic(), WATCHER.problems.items
    running = now - STARTED
    ages = {name: now - look.seen for name, look in LOOKS.items() if look.stuck is None or look.stuck.key not in items}
    if typed_services():
        ages["services"] = max(ages["services"], min(SERVICES.age(), running))
    if IS_WINDOWS:
        return ages
    ages.update(disks=max(ages["disks"], min(DISKS.age(), running)), parts=max(ages["parts"], min(PARTS.age(), running)))
    # Whether Prometheus answers at all is told already.
    if "prometheus" in WATCHER.problems.seen and "target.down:prometheus" not in items:
        ages["spaces"] = max(ages["spaces"], min(now - SPACES["at"], running))
    if server_has("lctl") and STORAGE_KNOWN.get("filesystems"):
        ages["lustre"] = min(now - STORAGE_SEEN["at"], running)
        if ages["lustre"] < sight.SEEN and STORAGE_SEEN["at"] > -math.inf:
            WATCHER.problems.seen.add(SAW_LUSTRE)
        elif SAW_LUSTRE not in WATCHER.problems.seen:
            del ages["lustre"]  # Here nobody could ever see it. That is a gap, but nothing that broke.
    return ages


SAW_LUSTRE = "saw:lustre"


def look_at_sight() -> alerts.Findings:
    return sight.judge(last_seen(), time.time(), message_writer().when)


def told_here() -> dict[str, Any]:
    """The alert settings as the watching uses them. On Windows somebody starts D-aquila by hand, so that it was off is no news there, and the screen has no switch for it."""
    channels = RUNTIME_CONFIG.get("alert_channels") or {}
    return {**channels, "enabled_events": [kind for kind in channels.get("enabled_events") or [] if kind in ON_WINDOWS]} if IS_WINDOWS else channels


WATCHER = alerts.Watcher(
    GENERATED_DIR,
    [*LOOKS.values(), alerts.Look(look_at_fabric), alerts.Look(look_at_kubernetes), alerts.Look(look_at_own_files), alerts.Look(look_at_sight)],
    lambda: told_here(),
    message_writer,
)
WATCHER.count_servers = lambda: (measured_lately(5).get("servers") or {}).get("all")
WATCHER.drill = drill.Drill(GENERATED_DIR / "alert-drill.json")
WATCHER.plans = lambda now: planned.pauses(RUNTIME_CONFIG.get("planned_work"), now, SERVER_ZONE)
NAMING.recall(WATCHER.problems.seen)
recall_resting()
if not IS_WINDOWS and not MODE.monitor:
    WATCHER.job_queue, WATCHER.job_history, WATCHER.job_exit = all_jobs, finished_tasks, job_exit_code


def only_from(query: str, instances: Iterable[str]) -> str:
    """The same question to the node_exporter of one server. For hundreds of servers Prometheus adds up every processor of all of them."""
    chosen = f'instance=~{json.dumps("|".join(re.escape(instance) for instance in sorted(instances)))}'
    return re.sub(r"\bnode_\w+(\{)?", lambda found: f"{found[0]}{chosen}," if found[1] else f"{found[0]}{{{chosen}}}", query)


def lines_of_servers(metric: str, first: int, step: int, count: int, only: Collection[str] = ()) -> tuple[dict[str, list[float | None]], str]:
    """One number of every server at these times, and what went wrong. It comes from Prometheus, and for this server also from D-aquila itself.

    only: the names of one server. The lines of the others may be missing then.
    """
    unit, query = NODE_QUERIES[metric]
    query = CARDS.ask_apart(query).replace("{window}", f"{max(step, 60)}s").replace("{rate}", f"{max(step, 120)}s")
    span = {"start": str(first), "end": str(first + (count - 1) * step), "step": str(step)}
    names, found, error = {}, [], ""
    try:
        # Asked for the whole period, so that a node that is off now still has its name.
        rows = prometheus("/api/v1/query_range", {"query": "node_uname_info", **span}).get("result", [])
        rows.sort(key=lambda row: float(row["values"][-1][0]) if row.get("values") else 0.0)  # The last name of an address counts.
        names = by_address({(instance := str(row["metric"].get("instance") or "")): NAMING.called(instance, str(row["metric"]["nodename"])) for row in rows if row.get("metric", {}).get("nodename")})
        its = {str(row["metric"].get("instance") or "") for row in rows if only and NAMING.in_lists(NAMING.cut(name_in(names, row["metric"]))) in only}
        found = prometheus("/api/v1/query_range", {"query": only_from(query, its) if its else query, **span}).get("result", [])
    except HTTPException as exc:
        error = str(exc.detail)
    lines: dict[str, list[float | None]] = {}
    metered: set[str] = set()  # The servers with a meter of their own.
    digits = 2 if unit == "%" else 1

    def called(labels: dict[str, Any]) -> str:
        # An exporter in a container may report the name of the container, so the node's own name comes first.
        name = server_of(labels, names) if metric == "power" else name_in(names, labels) or gpu_makers.server_in(labels) or host_of_instance(labels)
        return name if re.fullmatch(r"[\d.]+|\[.*\]", name) else NAMING.in_lists(NAMING.cut(name))

    if metric == "power":
        metered = {name_in(names, row.get("metric", {})) for row in found} - {""}
    for name, values in gpu_makers.of_each_server(found, called):
        cells = lines.setdefault(name, [None] * count)
        for when, value in values:
            place = round((when - first) / step)
            if 0 <= place < count and math.isfinite(value):
                cells[place] = round(percent(value) if unit == "%" else value, digits)
    kept = HISTORY.at(first, step, count, of_servers=metric == "power") if metric == "power" or metric in OWN_NUMBERS else {}
    for name, cells in own_lines(metric, kept).items():
        lines.setdefault(NAMING.in_lists(name), [None if cell is None else round(cell, digits) for cell in cells])
    boards = {name for name in lines if watched.is_address(name)}
    if twice(boards, metered, len(set(names.values()))):
        lines = {name: cells for name, cells in lines.items() if name not in boards}
    return lines, error


def known_metric(metric: str) -> str:
    if metric not in NODE_QUERIES:
        raise HTTPException(status_code=400, detail="지원하지 않는 항목입니다.")
    return metric


@app.get("/api/history/nodes")
def node_history(metric: str = "cpu", range: str = "6h", start: Moment = None, end: Moment = None, server: str = "") -> dict[str, Any]:
    """Return one number of every server over time, or only of one."""
    unit = NODE_QUERIES[known_metric(metric)][0]
    begin, until = metrics_history.period(range, start, end)
    if server:
        return {"metric": metric, "unit": unit, **line_of_server(server_asked_for(server), metric, begin, until)}
    if until - begin > LONG_AGO:
        return {"metric": metric, "unit": unit, **long_lines(metric, begin, until)}
    first, step, count = steps_between(begin, until)
    lines, error = lines_of_servers(metric, first, step, count)
    # Somebody chose a time. It can be older than what Prometheus keeps, which is 15 days unless somebody told it otherwise.
    hourly = add_older(metric, lines, first, step, count) if start is not None else None
    return {"metric": metric, "unit": unit, "start": first, "step": step, "count": count, "nodes": lines, **cut_short(metric, lines), **({"hourly": hourly} if hourly else {}), **error_of_prometheus(error), **(unread_ledger() if start is not None and metric in IN_LEDGER else {})}


def line_of_server(server: dict[str, Any], metric: str, begin: float, until: float) -> dict[str, Any]:
    """The same graph for the page of one server. Its line stands under its name in the lists, wherever it comes from."""
    names = [server["name"], *server["known_as"]]
    if until - begin > LONG_AGO:
        found = long_lines(metric, begin, until, names)
    else:
        first, step, count = steps_between(begin, until)
        lines, error = lines_of_servers(metric, first, step, count, names)
        found = {"start": first, "step": step, "count": count, "nodes": lines, **error_of_prometheus(error)}
    line = next((found["nodes"][name] for name in names if name in found["nodes"]), None)
    return {**found, "nodes": {server["name"]: line} if line else {}}


def steps_between(begin: float, until: float) -> tuple[int, int, int]:
    """The first moment, the step and the number of steps of a graph that Prometheus draws."""
    step = max(math.ceil((until - begin) / 160 / 15) * 15, 15)
    first = int(begin) // step * step + step
    return first, step, max(int(until) - first, 0) // step + 1


# Up to two days the picture of all servers comes from Prometheus. A longer one is made of the hours in the ledger: Prometheus forgets after 15 days, and to
# sum up weeks of every processor of 500 servers is more than it does for one question.
LONG_AGO = 2 * 86400
MOST_STEPS = 200
# The ledger has everything but the power of the graphics cards. Its network is in KB per second, and its temperature is the highest of the hour.
IN_LEDGER = {"cpu": "cpu", "memory": "memory", "gpu": "gpu", "gpu_temp": "gpu_heat", "network": "network", "power": "watts"}
LEDGER_TURN = threading.Lock()


def ledger_lines(metric: str, start: float, step: int, count: int, only: Iterable[str] | None = None) -> dict[str, list[float | None]]:
    """Three months of 500 servers take two seconds. When many ask at once they wait for each other, and not everything else for them."""
    if not LEDGER_TURN.acquire(timeout=15):
        raise HTTPException(status_code=503, detail="다른 사람이 연 지난 기록을 읽는 중입니다. 잠시 뒤 다시 시도하세요.")
    try:
        lines = LEDGER.lines(IN_LEDGER[metric], start, step, count, only)
    finally:
        LEDGER_TURN.release()
    return {name: [None if cell is None else cell * 1024 for cell in cells] for name, cells in lines.items()} if metric == "network" else lines


def start_of_step(when: float, step: int) -> int:
    """When the hour or the longer step began that this moment lies in, by the clock of the server."""
    shift = int(datetime.fromtimestamp(when, LEDGER.zone).astimezone(LEDGER.zone).utcoffset().total_seconds())
    return (int(when) + shift) // step * step - shift


def long_lines(metric: str, begin: float, until: float, only: Collection[str] = ()) -> dict[str, Any]:
    """Whole hours, and a step that ends at midnight of the server. Here a value speaks of the time after it, as in the numbers of the cluster. only: see lines_of_servers()."""
    hour = metrics_history.HOUR
    step = next((size for size in (1, 2, 3, 4, 6, 8, 12) if until - begin <= size * hour * MOST_STEPS), 24) * hour
    first = start_of_step(begin, step)
    count = math.ceil((until - first) / step)
    if metric not in IN_LEDGER:
        lines, error = lines_of_servers(metric, first + step, step, count, only)  # In Prometheus a value speaks of the time before it.
        return {"start": first, "step": step, "count": count, "nodes": lines, **error_of_prometheus(error)}
    lines = ledger_lines(metric, first, step, count, only or None)
    add_own_today(metric, lines, first, step, count)
    return {"start": first, "step": step, "count": count, "nodes": lines, **unread_ledger()}


def add_own_today(metric: str, lines: dict[str, list[float | None]], first: int, step: int, count: int) -> None:
    """The ledger takes the numbers of this server from the graphs when the day is over. Until then those that only the graphs have are missing there, such as its network without Prometheus."""
    last = min(count, LONG_AGO // step)
    if metric not in OWN_NUMBERS or first + count * step <= time.time() - LONG_AGO:
        return
    begins = count - last
    for name, cells in own_lines(metric, HISTORY.at(first + (begins + 1) * step, step, last)).items():
        line = lines.setdefault(name if name in lines else name_in_ledger()(name), [None] * count)
        for place, cell in enumerate(cells, begins):
            if line[place] is None and cell is not None:
                line[place] = round(cell, 2)


def add_older(metric: str, lines: dict[str, list[float | None]], first: int, step: int, count: int) -> float | None:
    """What Prometheus has forgotten comes from the ledger, one mean for each hour. Only before the first value of a server: later on a gap is a gap. Returns until when there are such values.

    The hour in which the first value lies stays out: the number may have been measured from then on, and its mean would stand in the minutes before as well.
    """
    if metric not in IN_LEDGER:
        return None
    older = ledger_lines(metric, first - step, step, count)
    called = name_in_ledger() if older.keys() - lines.keys() else str
    names, last = {called(name): name for name in lines}, -1
    for name, cells in older.items():
        line = lines.setdefault(names.get(name, name), [None] * count)
        begins = next((place for place, cell in enumerate(line) if cell is not None), count)
        until = start_of_step(first + (begins - 0.5) * step, metrics_history.HOUR) if begins < count else math.inf
        known = [place for place in range(begins) if cells[place] is not None and first + (place - 0.5) * step < until]
        for place in known:
            line[place] = cells[place]
        last = max([last, *known])
    return first + last * step if last >= 0 else None


# How many servers told their power when it was written down for the last time.
# own: those that only have a meter in the server itself, and no board that anybody knows. servers: how many there are at all.
# answers: whether Prometheus told those that only it knows.
METERED: dict[str, Any] = {"count": 0, "own": set(), "servers": 0, "answers": True}


def cut_short(metric: str, lines: dict[str, Any]) -> dict[str, int]:
    """D-aquila writes down the power of MOST_LINES servers. Where there are more, the screen says so."""
    return {"of": METERED["count"]} if metric == "power" and METERED["count"] > max(MOST_LINES, len(lines)) else {}


def own_lines(metric: str, kept: dict[str, list[float | None]]) -> dict[str, list[float | None]]:
    """What D-aquila wrote down itself. Without any program on the nodes the graph still has the line of this server."""
    if metric == "power":
        return {key.removeprefix("watts:"): cells for key, cells in kept.items() if key.startswith("watts:")}
    parts = [kept[key] for key in OWN_NUMBERS.get(metric, ()) if key in kept]
    if not parts or not any(cell is not None for cell in parts[0]):
        return {}
    return {socket.gethostname().split(".")[0]: [None if None in cell else sum(cell) for cell in zip(*parts)]}


# ---------------------------------------------------------------------------
# What happens right now. How it is measured is in live.py.
# ---------------------------------------------------------------------------


def hosts_of_today() -> dict[str, str]:
    """Name -> address, from the server itself. The container keeps the /etc/hosts of its start."""
    try:
        return watched.names_in(Path(f"{accounts.host_root()}/etc/hosts").read_text(encoding="utf-8", errors="replace"))
    except OSError:
        return {}


def is_loopback(host: str | None) -> bool:
    return bool(re.fullmatch(r"localhost(\..*)?|127(\.\d+){3}|::1", host or "", re.I))


def node_exporters() -> dict[str, str]:
    """Server -> address of its node_exporter, for those that answer Prometheus now."""
    if IS_WINDOWS:
        return {}
    LIVE.name = NAMING.in_lists(socket.gethostname().split(".")[0])
    names = {(row["metric"].get("job"), row["metric"].get("instance")): NAMING.in_lists(NAMING.called(str(row["metric"].get("instance") or ""), str(row["metric"].get("nodename") or ""))) for row in prom_vector("node_uname_info")}
    known, found, own = hosts_of_today(), {}, LIVE.name
    for target in prometheus("/api/v1/targets", {"state": "active"}).get("activeTargets", []):
        labels = target.get("labels", {})
        name = names.get((labels.get("job"), labels.get("instance")))
        if name and target.get("health") == "up":
            place = urllib.parse.urlsplit(str(target.get("scrapeUrl") or ""))
            if is_loopback(place.hostname):
                # Prometheus means the server that it runs on itself.
                there = urllib.parse.urlsplit(prometheus_base_url()).hostname or ""
                if is_loopback(there):
                    if name != own and not re.fullmatch(r"[0-9a-f]{12}", own):
                        continue  # It is asked through a tunnel. Whoever answers here is another one.
                else:
                    place = place._replace(netloc=(f"[{there}]" if ":" in there else there) + (f":{place.port}" if place.port else ""))
            address = known.get((place.hostname or "").lower()) if not is_loopback(place.hostname) else None
            if address:
                place = place._replace(netloc=(f"[{address}]" if ":" in address else address) + (f":{place.port}" if place.port else ""))
            found.setdefault(name, place.geturl())
    return found


def cards_right_now() -> dict[str, float]:
    return {} if not IS_WINDOWS and (prom_value(CARDS.ask("count({every heat} or {every usage})")) or why_hidden()) else own_cards()


LIVE = live.Live(socket.gethostname().split(".")[0], RECENT, node_exporters, cards_right_now, lambda: that_count())
LIVE_LINES: dict[tuple[str, int], InTime] = {}


class Drawn:
    """The last picture, and what it was drawn from. Live.wait tells everybody who looks when to ask again, so they all ask at the same moment, and ten people had the same lines drawn ten times."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._of: tuple[Any, ...] = ()
        self._picture = b""

    def take(self, of: tuple[Any, ...], draw: Callable[[], bytes]) -> bytes:
        with self._lock:  # The others wait for the first one.
            if of != self._of:
                self._picture, self._of = draw(), of
            return self._picture


LIVE_DRAWN: dict[tuple[str, int], Drawn] = {}


def live_grid(every: int) -> live.Grid:
    if every not in live.PACES:
        raise HTTPException(status_code=400, detail="지원하지 않는 항목입니다.")
    return LIVE.grid(every)


@app.get("/api/live")
def live_numbers(every: int = 5) -> JSONResponse:
    """The numbers of right now and of the minutes before: this server, all servers together, and what every single one does."""
    grid = live_grid(every)
    kept = [(when, {name: value for name, value in values.items() if not name.startswith("watts:")}) for when, values in HISTORY.rows(grid.since)]
    return JSONResponse({**grid._asdict(), "series": LIVE.lines(grid, kept), "servers": LIVE.newest(every), "next": LIVE.wait(grid)})


def kept_lines(metric: str, every: int) -> tuple[dict[str, live.Line], str]:
    """One number of every server in these minutes, as Prometheus and D-aquila wrote it down every 15 seconds."""
    grid, step = LIVE.grid(every), metrics_history.INTERVAL
    first = grid.since // step * step + step
    lines, error = lines_of_servers(metric, first, step, (grid.end - first) // step + 1)
    return {name: [(first + place * step, cell) for place, cell in enumerate(cells) if cell is not None] for name, cells in lines.items()}, error


@app.get("/api/live/nodes")
def live_nodes(metric: str = "cpu", every: int = 5) -> Response:
    """One number of every server in the same minutes."""
    grid = live_grid(every)
    if (known_metric(metric), every) not in LIVE_LINES:
        LIVE_LINES[metric, every] = InTime(lambda: kept_lines(metric, every), ({}, ""), good_for=metrics_history.INTERVAL)
    kept, error = LIVE_LINES[metric, every].take(4)
    more = {**cut_short(metric, kept), **({"error": error} if error else {})}

    def draw() -> bytes:
        return JSONResponse({"metric": metric, "unit": NODE_QUERIES[metric][0], **grid._asdict(), "nodes": LIVE.servers(metric, grid, kept), **more}).body

    return Response(LIVE_DRAWN.setdefault((metric, every), Drawn()).take((grid, LIVE.looks, kept, more), draw), media_type="application/json")


@app.get("/api/targets")
def targets() -> dict[str, Any]:
    if IS_WINDOWS:
        return {
            "targets": [
                {
                    "job": "windows-local",
                    "instance": socket.gethostname(),
                    "health": "up",
                    "lastError": "",
                    "scrapeUrl": "local psutil / Windows APIs",
                    "answered": True,
                }
            ]
        }
    data = prometheus("/api/v1/targets")
    active = data.get("activeTargets", [])
    return {
        "targets": [
            {
                "job": target.get("labels", {}).get("job", ""),
                "instance": target.get("labels", {}).get("instance", ""),
                "health": target.get("health", ""),
                "lastError": target.get("lastError", ""),
                "scrapeUrl": target.get("scrapeUrl", ""),
                "answered": has_answered({"health": target.get("health", ""), **{key: target.get("labels", {}).get(key, "") for key in ("instance", "job")}}),
            }
            for target in active
        ]
    }


def sum_of_sensors(readings: list[dict[str, Any]]) -> float:
    """What the boards draw together that only have sensors with names. A board has several of them for the same watts."""
    boards: dict[str, dict[str, float]] = {}
    for item in readings:
        boards.setdefault(item["instance"], {})[str(item["name"])] = item["value"]
    return sum(power.of_named(values) or 0.0 for values in boards.values())


@app.get("/api/ipmi")
def ipmi_details() -> dict[str, Any]:
    if IS_WINDOWS:
        gpu = read_nvidia_smi()
        sensors = [
            {
                "instance": socket.gethostname(),
                "name": f"GPU {item['index']} {item['name']} temperature",
                "type": "gpu_temperature",
                "value": item["temperature_celsius"],
            }
            for item in gpu.get("gpus", []) if item["temperature_celsius"] is not None
        ]
        power = [
            {
                "instance": socket.gethostname(),
                "name": f"GPU {item['index']} {item['name']} power",
                "type": "gpu_power",
                "value": item["power_watts"],
            }
            for item in gpu.get("gpus", []) if item["power_watts"] is not None
        ]
        return {
            "targets": [],
            "sensors": [*sensors, *power],
            "inlet_temperatures": [],
            "power_readings": power,
            "servers": [],
            "boards": boards_view(),
            "summary": {
                "targets": 0,
                "up": 0,
                "inlet_max": None,
                "power_sum": sum(item["value"] for item in power),
            },
        }
    targets_data = {"targets": []}
    try:
        targets_data = targets()
    except HTTPException:
        targets_data = {"targets": []}
    ipmi_targets = [target for target in targets_data.get("targets", []) if "ipmi" in target.get("job", "").lower()]
    # The exporter has a name of its own for temperatures and for power. The first one is for everything else.
    sensor_rows = prom_series_value('{__name__=~"ipmi_sensor_value|ipmi_temperature_celsius|ipmi_power_watts"}')
    sensors = []
    inlet = []
    power = []
    names = hardware_names()
    for row in sensor_rows:
        metric = row.get("metric", {})
        value = row.get("value")
        name = str(metric.get("name") or metric.get("sensor") or metric.get("id") or "").lower()
        sensor_type = str(metric.get("type") or metric.get("__name__") or "").lower()
        instance = str(metric.get("instance") or "")
        item = {
            "instance": instance,
            "server": server_of(metric, names or {}),
            "name": metric.get("name") or metric.get("sensor") or metric.get("id") or "-",
            "type": metric.get("type") or {"ipmi_temperature_celsius": "Temperature", "ipmi_power_watts": "Power"}.get(metric.get("__name__"), "-"),
            "value": value,
        }
        sensors.append(item)
        if value is None:
            continue
        if "temp" in sensor_type or "temp" in name:
            if any(word in name for word in ["inlet", "intake", "ambient", "front"]):
                inlet.append(item)
        elif "power" in sensor_type or "watt" in name or "pwr" in name or "power" in name:
            power.append(item)

    watts = server_watts(names)
    # The page has room for the first ones.
    for several in (inlet, power):
        several.sort(key=lambda item: (-item["value"], hardware.natural(item["server"])))
    return {
        "targets": ipmi_targets,
        "sensors": sensors[:200],
        "inlet_temperatures": inlet[:80],
        "power_readings": power[:80],
        "servers": [{"name": name, "watts": watts[name]} for name in sorted(with_a_name(watts), key=hardware.natural)],
        "boards": boards_view(),
        "summary": {
            "targets": len(ipmi_targets),
            "up": sum(1 for target in ipmi_targets if target.get("health") == "up"),
            "inlet_max": max([item["value"] for item in inlet if item.get("value") is not None], default=None),
            "inlets": len(inlet),
            "meters": len(power),
            "power_sum": sum_of_watts(watts) if watts else sum_of_sensors(power),
        },
    }


@app.get("/api/logs")
def logs(hours: int = 24) -> dict[str, Any]:
    if hours not in {1, 6, 24, 168}:
        raise HTTPException(status_code=400, detail="지원하지 않는 항목입니다.")
    LOGS.take(4)
    rows, calling = WATCHER.problems.history(at_once=True), WATCHER.problems.calling(WATCHER.time())
    return SERVER_LOGS.tell(hours, [{**row, "calm": f"{row['kind']}:{row['place']}" not in calling} for row in rows])


@app.get("/api/audit")
def audit_logs(limit: int = 120) -> dict[str, Any]:
    safe_limit = max(20, min(limit, 500))
    rows = read_audit(safe_limit)
    return {
        "audit": rows,
        "summary": {
            "total": len(rows),
            "failed": sum(1 for item in rows if item.get("status") != "ok"),
            "users": len({item.get("user") for item in rows if item.get("user")}),
        },
    }


@app.get("/api/partitions")
def partitions() -> dict[str, Any]:
    output = run_command(["sinfo", "-h", "-o", "%P|%C|%t|%N|%D|%G|%l|%f"])
    rows = []
    for line in output.splitlines():
        parts = line.split("|")
        if len(parts) < 8:
            continue
        rows.append(
            {
                "partition": parts[0].rstrip("*"),
                "default": parts[0].endswith("*"),
                "cpus": parts[1],
                "state": parts[2],
                "nodelist": parts[3],
                "nodes": int(parts[4]) if parts[4].isdigit() else 0,
                "gres": parts[5],
                "timelimit": parts[6],
                "features": parts[7],
            }
        )
    return {"partitions": rows}


@app.get("/api/jobs")
def jobs(user: str | None = None, state: str | None = None, username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    if IS_WINDOWS:
        return {"jobs": [], "edition": "windows", "message": "D-aquila Windows Edition에서는 Slurm을 쓰지 않습니다."}
    viewer = looker(username)
    if screens.is_screen(viewer):
        return {"jobs": [{key: row[key] for key in screens.OF_A_JOB if key in row} for row in slurm_jobs.queue(None)]}
    require_permission(viewer, "jobs.view")
    own_name = accounts.process_account().name if AUTH_MODE == "disabled" else viewer
    own_account = accounts.find(str(own_name))
    notebooks = slurm_jobs.jupyter_jobs(own_account) if own_account and not MODE.monitor else set()
    rows = []
    for row in slurm_jobs.queue(slurm_viewer(viewer)):
        if user and row["user"] != user:
            continue
        if state and row["status"] != state:
            continue
        mine = row["user"] == own_name
        rows.append({**row, "mine": mine, "jupyter": mine and row["id"] in notebooks})
    return {"jobs": rows}


@app.get("/api/jobs/history")
def job_history(days: int = 7, username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    user = session_user(username)
    require_permission(user, "jobs.view")
    return slurm_jobs.history(slurm_account(user), max(1, min(days, 365)))


@app.get("/api/submit-options")
def submit_options(username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    """Return everything the submit form needs, including why submitting is not possible."""
    user = session_user(username)
    account = slurm_account(user)
    policy = RUNTIME_CONFIG.get("job_policy") or default_policy()
    blocked = ""
    if not policy.get("enabled", ENABLE_SUBMIT):
        blocked = (
            "작업 제출이 꺼져 있습니다. 관리/설정의 '작업 제출'에서 켤 수 있습니다."
            if has_permission(user, "jobs.policy.manage")
            else "관리자가 작업 제출을 꺼 두었습니다. 필요하면 관리자에게 요청하세요."
        )
    elif not has_permission(user, "jobs.submit"):
        blocked = "이 계정에는 작업 제출 권한이 없습니다. 관리자에게 요청하세요."
    elif not slurm_jobs.can_run_as(account):
        blocked = f"D-aquila가 root 권한으로 실행되지 않아 '{account.name}' 계정으로 제출할 수 없습니다."
    allowed = [item.strip() for item in policy.get("allowed_partitions", []) if item.strip()]
    partitions_found = slurm_jobs.partition_choices(slurm_viewer(user))
    return {
        "username": account.name,
        "home": account.home,
        "blocked": blocked,
        "custom_script": bool(policy.get("allow_custom_script", True)) or has_permission(user, "templates.manage"),
        "needs_approval": not has_permission(user, "templates.manage"),
        "jupyter_blocked": jupyter_blocked(user),
        "last_jupyter": slurm_jobs.last_jupyter_request(account),
        "mail_ready": messages.mail_ready(RUNTIME_CONFIG.get("alert_channels") or {}),
        "last_email": slurm_jobs.last_notify_email(account),
        "limits": {key: policy.get(key) for key in ("max_cpu", "max_gpu", "max_memory_gb", "max_time_hours")},
        "partitions": [row for row in partitions_found if not allowed or row["name"] in allowed],
        "templates": RUNTIME_CONFIG.get("job_templates") or [],
        **slurm_jobs.association_choices(account),
    }


@app.get("/api/files")
def browse_files(path: str = "", hidden: bool = False, username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    user = session_user(username)
    return {
        **slurm_jobs.list_folder(file_account(user), path, hidden),
        "blocked": file_changes_blocked(user),
        "max_upload": file_transfer.MAX_UPLOAD_BYTES,
    }


@app.get("/api/files/script")
def open_script_file(path: str, username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    return slurm_jobs.read_script_file(file_account(session_user(username)), path)


@app.get("/api/files/text")
def open_text_file(path: str, username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    user = session_user(username)
    result = file_transfer.open_text(file_account(user), path)
    return {**result, "writable": result["writable"] and not file_changes_blocked(user)}


@app.get("/api/files/download")
async def download_file(path: str, username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> Response:
    return await file_transfer.send(await run_in_threadpool(lambda: file_manager(session_user(username))), path)


@app.put("/api/files/content")
async def upload_file(
    request: Request,
    path: str,
    overwrite: bool = False,
    version: str = "",
    parents: bool = False,
    username: str = Cookie(default=None, alias=SESSION_COOKIE),
) -> dict[str, Any]:
    """Store the request body as one file. Uploads and the editor both save this way."""
    account = await run_in_threadpool(lambda: file_manager(session_user(username)))
    length = request.headers.get("content-length", "")
    if not length.isdigit():
        raise HTTPException(status_code=411, detail="파일 크기를 알 수 없어 받을 수 없습니다.")
    if int(length) > file_transfer.MAX_UPLOAD_BYTES:
        limit = file_transfer.MAX_UPLOAD_BYTES / 1024**3
        raise HTTPException(status_code=413, detail=f"파일 하나에 최대 {limit:g}GB까지 올릴 수 있습니다.")
    return await file_transfer.receive(account, path, int(length), request.stream(), overwrite, version, parents)


@app.post("/api/files/folder")
def create_folder(request: FolderRequest, username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    return file_transfer.make_folder(file_manager(session_user(username)), request.path)


@app.post("/api/files/move")
def move_file(request: FileMoveRequest, username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    user = session_user(username)
    result = file_transfer.move(file_manager(user), request.path, request.new_path)
    audit("file.move", user, {"from": result["previous"], "to": result["path"]})
    return result


@app.post("/api/files/delete")
def delete_file(request: FileDeleteRequest, username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    user = session_user(username)
    account = file_manager(user)
    detail = {"path": request.path, "recursive": request.recursive}
    try:
        result = file_transfer.delete(account, request.path, request.recursive)
    except HTTPException as exc:
        audit("file.delete", user, {**detail, "error": exc.detail}, "error")
        raise
    audit("file.delete", user, detail)
    return result


def file_changes_blocked(user: str | None) -> str:
    """Return why this person may not transfer or change files, or an empty string."""
    policy = RUNTIME_CONFIG.get("job_policy") or default_policy()
    if not policy.get("enabled", ENABLE_SUBMIT):
        return "관리자가 작업 제출을 꺼 두어 파일을 보기만 할 수 있습니다."
    if not has_permission(user, "files.manage"):
        return "이 계정은 파일을 보기만 할 수 있습니다. 관리자에게 요청하세요."
    return ""


def file_manager(user: str | None) -> accounts.Account:
    account = file_account(user)
    blocked = file_changes_blocked(user)
    if blocked:
        raise HTTPException(status_code=403, detail=blocked)
    return account


def works_as_root(user: str | None) -> bool:
    """The page does not offer to root what file_account() would only refuse."""
    if IS_WINDOWS or MODE.monitor or not user:
        return False
    try:
        return (accounts.process_account() if AUTH_MODE == "disabled" else accounts.lookup_account(user)).uid == 0
    except HTTPException:
        return False


def file_account(user: str | None) -> accounts.Account:
    require_permission(user, "jobs.submit")
    account = slurm_account(user)
    if account.uid == 0:
        # As root, "whatever this user may read" would be the whole server.
        raise HTTPException(status_code=403, detail="root 계정으로는 파일을 열 수 없습니다. 일반 계정으로 로그인하세요.")
    return account


def shown_job(job_id: str, user: str | None, account: accounts.Account) -> dict[str, Any]:
    """A job as this person sees it. Where Slurm hides the jobs of others (PrivateData=jobs), operators see them the way they see the queue."""
    try:
        return slurm_jobs.find_job(job_id, account)
    except HTTPException as exc:
        if exc.status_code not in {400, 404} or slurm_viewer(user) is not None:
            raise
    return slurm_jobs.find_job(job_id, None)


@app.get("/api/jobs/{job_id}")
def job_detail(job_id: str, username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    user = session_user(username)
    require_permission(user, "jobs.view")
    if MODE.monitor:
        # Asked the same way as the queue, so that whoever sees a job there can open it.
        return {"job": {**slurm_jobs.find_job(job_id, slurm_viewer(user)), "mine": False, "jupyter": False}, "actions": []}
    account = slurm_account(user)
    job = shown_job(job_id, user, account)
    mine = job["user"] == account.name
    allowed = has_permission(user, "jobs.submit") if mine else has_permission(user, "jobs.cancel")
    notebook = mine and job["id"] in slurm_jobs.jupyter_jobs(account)
    return {"job": {**job, "mine": mine, "jupyter": notebook}, "actions": slurm_jobs.job_actions(job) if allowed else []}


@app.get("/api/jobs/{job_id}/output")
def job_output(job_id: str, stream: str = "stdout", offset: int = -1, username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    user = session_user(username)
    require_permission(user, "jobs.view")
    if stream not in {"stdout", "stderr"}:
        raise HTTPException(status_code=400, detail="출력은 stdout이나 stderr만 볼 수 있습니다.")
    account = slurm_account(user)
    job = shown_job(job_id, user, account)
    if account.uid == 0 and job["user"] != account.name:
        raise HTTPException(status_code=403, detail="root 계정으로는 다른 사용자의 출력을 열 수 없습니다.")
    return {"status": job["status"], **slurm_jobs.read_output(job, stream, account, offset)}


@app.get("/api/jobs/{job_id}/script")
def job_script(job_id: str, username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    user = session_user(username)
    require_permission(user, "jobs.view")
    return slurm_jobs.job_script(job_id, slurm_account(user))


@app.get("/api/nodes")
def shared_nodes() -> dict[str, Any]:
    return {**shared(NODES, 4.5), "labels": rack_layout()[3]}


def nodes() -> dict[str, Any]:
    if IS_WINDOWS:
        memory = psutil.virtual_memory()
        gpu = read_nvidia_smi()
        gpu_summary = gpu.get("summary", {})
        return {
            "nodes": [
                {
                    "name": socket.gethostname(),
                    "addr": local_ip() or "",
                    "hostname": socket.gethostname(),
                    "state": "MONITORED",
                    "slurm_state": "WINDOWS_LOCAL",
                    "partitions": "windows-standalone",
                    "gres": "gpu" if gpu_summary.get("count") else "",
                    "cpu_alloc": 0,
                    "cpu_total": psutil.cpu_count(logical=True) or 0,
                    "cpu_load": psutil.cpu_percent(interval=0.1),
                    "cpu_usage_percent": psutil.cpu_percent(interval=0.1),
                    "memory_usage_percent": round(memory.percent, 1),
                    "mem_total_mb": int(memory.total / 1024 / 1024),
                    "mem_free_mb": int(memory.available / 1024 / 1024),
                    "gpu_total": int(gpu_summary.get("count") or 0),
                    "gpu_alloc": sum(1 for item in gpu.get("gpus", []) if float(item.get("utilization_percent") or 0) > 0),
                    "reason": "D-aquila Windows Edition local server",
                    "boot_time": datetime.fromtimestamp(psutil.boot_time()).astimezone().isoformat(timespec="seconds"),
                    "slurmd_start_time": "",
                    "on": True,
                    "uptime_seconds": int(time.time() - psutil.boot_time()),
                }
            ],
            "edition": "windows",
            "labels": rack_layout()[3],
        }
    everything = every_server()
    return {**everything, "labels": rack_layout()[3], "disks": disks_in_short(everything["nodes"] + everything["others"])}


def slurm_node_rows(exporter_usage: dict[str, dict[str, float]] | None = None) -> list[dict[str, Any]]:
    output = run_command(["scontrol", "show", "node", "-d", "-o"])
    rows = []
    exporter_usage = exporter_usage or {}
    for line in output.splitlines():
        item = slurm_jobs.parse_node_fields(line)
        if not item.get("NodeName"):
            continue
        node_name = item.get("NodeName", "")
        names = (node_name.split(".")[0], item.get("NodeHostName", "").split(".")[0], item.get("NodeAddr", ""))
        usage = next((exporter_usage[name] for name in names if name in exporter_usage), {})
        state = item.get("State", "")
        display_state = "MONITORED" if is_login(node_name) and usage else state
        rows.append(
            {
                "name": node_name,
                "addr": item.get("NodeAddr", ""),
                "hostname": item.get("NodeHostName", ""),
                "state": display_state,
                "slurm_state": state,
                "partitions": item.get("Partitions", ""),
                "gres": item.get("Gres", ""),
                "cpu_alloc": int(item.get("CPUAlloc", "0") or 0),
                "cpu_total": int(item.get("CPUTot", "0") or 0),
                "cpu_load": measured(item.get("CPULoad")),
                "cpu_usage_percent": usage.get("cpu_usage_percent"),
                "memory_usage_percent": usage.get("memory_usage_percent"),
                "mem_total_mb": int(item.get("RealMemory", "0") or 0),
                "mem_free_mb": int(item.get("FreeMem", "0") or 0) if item.get("FreeMem", "0").isdigit() else 0,
                **slurm_jobs.cards_of_node(item),
                "reason": item.get("Reason", ""),
                "boot_time": slurm_jobs.parse_when(item.get("BootTime", "")) or "",
                "slurmd_start_time": slurm_jobs.parse_when(item.get("SlurmdStartTime", "")) or "",
                "version": item.get("Version", ""),
            }
        )
    if rows:
        NAMING.learn(rows)
    return rows


@app.post("/api/jobs/submit")
def submit_job(request: SubmitRequest, username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    user = session_user(username)
    require_permission(user, "jobs.submit")
    ready = apply_template_rules(request, user)
    if ready.script == request.script:  # Nobody can change the script of a template that is the only way here.
        slurm_jobs.refuse_two_answers(request.model_dump())
    return run_sbatch_request(ready, user)


def jupyter_blocked(user: str | None) -> str:
    """Return why this person may not open JupyterLab, or an empty string."""
    policy = RUNTIME_CONFIG.get("job_policy") or default_policy()
    if not jupyter.ENABLED:
        return "관리자가 Jupyter를 꺼 두었습니다."
    if not policy.get("allow_custom_script", True) and not has_permission(user, "templates.manage"):
        return "정해진 템플릿만 제출할 수 있는 클러스터라 Jupyter를 열 수 없습니다."
    return ""


def jupyter_account(user: str | None) -> accounts.Account:
    if not user:
        raise HTTPException(status_code=401, detail="로그인이 필요합니다.")
    account = file_account(user)
    if not jupyter.ENABLED:
        raise HTTPException(status_code=403, detail="관리자가 Jupyter를 꺼 두었습니다.")
    return account


@app.post("/api/jupyter")
def start_jupyter(request: JupyterRequest, username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    """Submit a job that runs JupyterLab. It follows the same limits as any other job."""
    user = session_user(username)
    jupyter_account(user)
    blocked = jupyter_blocked(user)
    if blocked:
        raise HTTPException(status_code=403, detail=blocked)
    choices = request.model_dump(exclude={"setup", "install"})
    job = SubmitRequest(
        **choices, name="jupyter", nodes=1, ntasks=1, output="jupyter-%j.log", script=jupyter.job_script(request.setup, request.install, request.language)
    )
    return run_sbatch_request(job, user, "jupyter.start", remember={"kind": "jupyter", "setup": request.setup, "install": request.install})


@app.get("/api/jupyter/{job_id}")
async def jupyter_status(job_id: str, username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    account = await run_in_threadpool(lambda: jupyter_account(session_user(username)))
    return await jupyter.status(account, job_id)


def jupyter_message(request: Request, status: int, detail: str) -> Response:
    reader = language.of_reader(request.cookies)
    detail = language.say(detail, reader)
    if "text/html" not in request.headers.get("accept", ""):
        return JSONResponse({"detail": detail, "message": detail}, status_code=status)
    page = (
        f"<!doctype html><html lang=\"{reader}\"><meta charset=\"utf-8\"><title>Jupyter</title>"
        "<body style=\"font-family:sans-serif;max-width:36rem;margin:20vh auto;padding:0 1rem;line-height:1.6\">"
        f"<h1 style=\"font-size:1.3rem\">{language.say('Jupyter를 열 수 없습니다', reader)}</h1><p>{html.escape(detail)}</p>"
        f"<p><a href=\"/\">{language.say('D-aquila로 돌아가기', reader)}</a></p>"
    )
    return HTMLResponse(page, status_code=status)


@app.api_route("/jupyter/{job_id}/{path:path}", methods=["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"], include_in_schema=False)
async def jupyter_http(job_id: str, request: Request) -> Response:
    user = await run_in_threadpool(session_user, request.cookies.get(SESSION_COOKIE))  # See auth_middleware, which leaves these pages out.
    if not user:
        return jupyter_message(request, 401, "로그인이 풀렸습니다. D-aquila에서 다시 로그인하세요.")
    try:
        account = await run_in_threadpool(jupyter_account, user)
        return await jupyter.pass_request(request, await jupyter.find_target(account, job_id))
    except jupyter.NotReady as exc:
        return jupyter_message(request, 503, exc.detail)
    except HTTPException as exc:
        return jupyter_message(request, exc.status_code, str(exc.detail))


@app.websocket("/jupyter/{job_id}/{path:path}")
async def jupyter_websocket(websocket: WebSocket, job_id: str) -> None:
    token = websocket.cookies.get(SESSION_COOKIE)
    user = await run_in_threadpool(session_user, token)
    if not user or not request_origin.same_origin(websocket.headers):
        await websocket.close(code=1008)
        return
    try:
        target = await jupyter.find_target(await run_in_threadpool(jupyter_account, user), job_id)
    except (jupyter.NotReady, HTTPException):
        await websocket.close(code=1011)
        return
    await jupyter.pass_websocket(websocket, target, lambda: session_user(token) == user)


def control_job(job_id: str, action: str, reason: str, user: str | None) -> dict[str, Any]:
    """Control one's own job as oneself. Only operators may control the jobs of others."""
    account = slurm_account(user)
    owner = slurm_jobs.job_owner(job_id)
    detail = {"job_id": job_id, "owner": owner, "reason": reason}
    if owner == account.name:
        require_permission(user, "jobs.submit")
        runner: accounts.Account | None = account
    elif has_permission(user, "jobs.cancel"):
        runner = None
    else:
        audit(f"job.{action}", user, detail, "denied")
        raise HTTPException(status_code=403, detail=f"{owner} 사용자의 작업입니다. 본인 작업만 다룰 수 있습니다.")
    slurm_jobs.control(job_id, action, runner)
    audit(f"job.{action}", user, detail, "ok")
    notify_event(f"job.{action}", {"user": user, **detail})
    return {"ok": True, "job_id": job_id, "action": action}


@app.post("/api/jobs/{job_id}/action")
def job_action(job_id: str, request: JobActionRequest, username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    return control_job(job_id, request.action, request.reason, session_user(username))


@app.post("/api/jobs/{job_id}/cancel")
def cancel_job(job_id: str, request: JobCancelRequest, username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    return {"cancelled": True, **control_job(job_id, "cancel", request.reason, session_user(username))}


@app.get("/api/job-policy")
def get_job_policy() -> dict[str, Any]:
    return {"policy": RUNTIME_CONFIG.get("job_policy") or default_policy()}


@app.post("/api/job-policy")
def set_job_policy(request: JobPolicyRequest, username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    user = session_user(username)
    require_permission(user, "jobs.policy.manage")
    with changing_settings("job_policy"):
        policy = after_others(request, get_job_policy()["policy"], get_job_policy).model_dump(exclude={"before"})
        policy["allowed_partitions"] = sorted(set(item.strip() for item in policy["allowed_partitions"] if item.strip()))
        RUNTIME_CONFIG["job_policy"] = policy
        save_runtime_config()
    audit("policy.update", user, policy, "ok")
    return {"policy": policy}


@app.get("/api/prometheus/config")
def get_prometheus_config() -> dict[str, Any]:
    now = watched_targets()
    return {"prometheus": now, "ports": {key: usual_port(key, now[key]) for key in EXPORTERS}, "read": lists_are_read(now)}


@app.post("/api/prometheus/config")
def set_prometheus_config(request: WatchedServersRequest, username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    """Which servers D-aquila's own Prometheus asks. It reads the lists again by itself within half a minute."""
    user = session_user(username)
    require_permission(user, "prometheus.manage")
    with LISTS_LOCK, changing_settings("prometheus"):
        now, lists = watched_targets(), {}
        for key in EXPORTERS:
            port = usual_port(key, now[key])
            shown = now[key] if request.before is None else parse_target_lines(request.before.get(key) or [])
            lists[key] = watched.after_a_choice(now[key], shown, typed_targets(getattr(request, key), port), *list_choices(key), port)
        remember_choices(lists)
        write_targets({key: item.targets for key, item in lists.items()})
    audit("prometheus.update", user, {key: len(item.targets) for key, item in lists.items()})
    return get_prometheus_config()


@app.post("/api/prometheus/address")
def set_prometheus_address(request: AddressRequest, username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    """Ask another Prometheus from now on. One that does not answer is refused, so that a slip does not end the watching."""
    user = session_user(username)
    if not has_permission(user, "prometheus.manage"):
        require_permission(user, "admin.manage")
    shown = lambda: {"url": prometheus_base_url()}
    address = after_others(request, shown(), shown).url.strip().rstrip("/") or PROMETHEUS_URL
    if not web_address(address):
        raise HTTPException(status_code=400, detail="http:// 또는 https://로 시작하는 주소를 적으세요.")
    result = prometheus_test(address)
    if not result["ok"]:
        raise HTTPException(status_code=400, detail=result["detail"])
    # The address of the installation is no choice of its own. It then follows the installation.
    with LISTS_LOCK, changing_settings("prometheus", "prometheus_read_url"):
        after_others(request, shown(), shown)  # The test took its time.
        if MODE.collects:
            RUNTIME_CONFIG["prometheus"] = chosen_prometheus({**{key: [] for key in EXPORTERS}, **(RUNTIME_CONFIG.get("prometheus") or {}), "url": address})
        else:
            RUNTIME_CONFIG["prometheus_read_url"] = "" if address == PROMETHEUS_URL else address
        save_runtime_config()
    audit("prometheus.address", user, {"url": address})
    return {"url": prometheus_base_url()}


@app.post("/api/site")
def set_site(request: SiteRequest, username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    """The name of this cluster and where it stands, for the overview and for the mails."""
    user = session_user(username)
    require_permission(user, "facility.manage")
    with changing_settings("site"):
        request = after_others(request, written_site(), lambda: {"site": written_site()})
        chosen = {"name": " ".join(request.name.split()), "facility": " ".join(request.facility.split())}
        # What the installation says is no choice of its own. It then follows the installation.
        RUNTIME_CONFIG["site"] = {key: value for key, value in chosen.items() if value and value != {"name": SITE_NAME, "facility": SITE_FACILITY}[key]}
        save_runtime_config()
    audit("site.update", user, chosen)
    return {"site": written_site()}


def written_site() -> dict[str, str]:
    """The name and the place that somebody wrote down, here or for the installation. Not what was guessed from the network."""
    site = configured_site_location()
    return {key: site[key] for key in ("name", "facility")}


@app.post("/api/ondemand")
def set_ondemand_url(request: AddressRequest, username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    user = session_user(username)
    require_permission(user, "admin.manage")
    with changing_settings("ondemand_url"):
        address = after_others(request, {"url": ondemand_url()}, lambda: {"ondemand_url": ondemand_url()}).url.strip()
        if address and not web_address(address):
            raise HTTPException(status_code=400, detail="http:// 또는 https://로 시작하는 주소를 적으세요.")
        # The address of the installation is no choice of its own. It then follows the installation.
        RUNTIME_CONFIG["ondemand_url"] = None if address == MODE.ondemand_url else address
        save_runtime_config()
    audit("ondemand.update", user, {"url": address})
    return {"ondemand_url": ondemand_url()}


def shown_access_model() -> dict[str, Any]:
    """The table without the permissions that nobody can have here, and who is an administrator because the installation says so."""
    model = RUNTIME_CONFIG.get("access_model") or default_access_model()
    permissions = {key: roles for key, roles in (model.get("permissions") or {}).items() if key not in MODE.off}
    return {**model, "permissions": permissions, "admins_only": MODE.admins_only, "installed_admins": {"users": sorted(MODE.admin_users), "groups": sorted(MODE.admin_groups)}}


@app.get("/api/access-model")
def get_access_model(username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    user = session_user(username)
    return {"access_model": shown_access_model(), "current_role": user_role(user)}


@app.get("/api/accounts")
def list_accounts(username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    """Names of this server to choose from, for whoever gives out the roles."""
    require_permission(session_user(username), "access.manage")
    return {"users": [], "groups": []} if AUTH_MODE == "disabled" else accounts.choices()


@app.get("/api/accounts/check")
def check_account(kind: Literal["user", "group"], name: str, username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    """Whether the server knows this name. A slip would otherwise give a role to nobody."""
    require_permission(session_user(username), "access.manage")
    if AUTH_MODE == "disabled" or not accounts.NAME.fullmatch(name):
        return {"name": ""}
    if kind == "group":
        return {"name": accounts.find_group(name)}
    account = accounts.find(name, fresh=True)
    return {"name": account.name if account else ""}


@app.post("/api/access-model")
def set_access_model(request: AccessModelRequest, username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    user = session_user(username)
    require_permission(user, "access.manage")
    with changing_settings("access_model"):
        model = keep_access_model(request, user)
    audit("access.update", user, model, "ok")
    return {"access_model": shown_access_model()}


def keep_access_model(request: AccessModelRequest, user: str | None) -> dict[str, Any]:
    model = request.model_dump(exclude={"before"})
    if request.before is not None:
        model, clashes = forms.join_people(model, request.before, shown_access_model())
        if clashes:
            raise forms.Clash(clashes, model, lambda: {"access_model": shown_access_model()})
    for key, value in list(model.items()):
        if key == "permissions":
            model[key] = {
                permission: sorted(set(role.strip() for role in roles if role.strip()))
                for permission, roles in value.items()
            }
        else:
            model[key] = sorted(set(item.strip() for item in value if item.strip()))
    # The screen did not show those that are off, so they stay as they were.
    saved = (RUNTIME_CONFIG.get("access_model") or {}).get("permissions") or {}
    hidden = {key: roles for key, roles in saved.items() if key in MODE.off}
    model["permissions"] = {**default_permission_matrix(), **(model.get("permissions") or {}), **hidden}
    before = RUNTIME_CONFIG.get("access_model")
    RUNTIME_CONFIG["access_model"] = model
    if not has_permission(user, "access.manage"):
        RUNTIME_CONFIG["access_model"] = before
        raise HTTPException(status_code=400, detail="이대로 저장하면 본인이 이 화면을 쓸 수 없게 됩니다. 다른 관리자가 대신 바꿔야 합니다.")
    save_runtime_config()
    return model


@app.get("/api/job-templates")
def get_job_templates() -> dict[str, Any]:
    return {"templates": RUNTIME_CONFIG.get("job_templates") or []}


@app.post("/api/job-templates")
def save_job_template(request: JobTemplateRequest, username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    user = session_user(username)
    require_permission(user, "templates.manage")
    with changing_settings("job_templates"):
        templates = RUNTIME_CONFIG.get("job_templates") or []
        known = {item.get("id"): item for item in templates}
        if request.before is not None and request.id and request.id not in known:
            raise HTTPException(status_code=409, detail="그사이에 다른 사람이 이 템플릿을 지웠습니다. 저장을 다시 누르면 새 템플릿으로 저장합니다.")
        request = after_others(request, known.get(request.id) or {}, get_job_templates)
        # Otherwise whoever picks the template would hear it when they submit.
        slurm_jobs.check_size(request.memory, request.time)
        template = request.model_dump(exclude={"before"})
        if template["id"] not in known:
            # Names in Korean leave little for an id, so two of them may lead to the same one.
            same = next((item["id"] for item in templates if item.get("name") == template["name"]), None)
            new = slug(template["name"])
            template["id"] = same or (new if new not in known else f"{new}-{secrets.token_hex(3)}")
        RUNTIME_CONFIG["job_templates"] = sorted([*(item for item in templates if item.get("id") != template["id"]), template], key=lambda item: item.get("name", ""))
        save_runtime_config()
    audit("template.save", user, {"template_id": template["id"], "name": template["name"]}, "ok")
    return {"template": template, "templates": RUNTIME_CONFIG["job_templates"]}


@app.post("/api/job-templates/{template_id}/delete")
def delete_job_template(template_id: str, username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    user = session_user(username)
    require_permission(user, "templates.manage")
    with changing_settings("job_templates"):
        templates = RUNTIME_CONFIG.get("job_templates") or []
        template = next((item for item in templates if item.get("id") == template_id), None)
        if not template:
            raise HTTPException(status_code=404, detail="템플릿을 찾을 수 없습니다.")
        RUNTIME_CONFIG["job_templates"] = [item for item in templates if item is not template]
        save_runtime_config()
    audit("template.delete", user, {"template_id": template_id, "name": template.get("name")})
    return {"templates": RUNTIME_CONFIG["job_templates"]}


@app.get("/api/approvals")
def get_approvals(username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    user = session_user(username)
    rows = RUNTIME_CONFIG.get("approvals") or []
    if not has_permission(user, "ops.view"):
        rows = [item for item in rows if item.get("requester") == user]
    return {"approvals": rows}


@app.post("/api/approvals")
def request_approval(request: ApprovalRequest, username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    user = session_user(username)
    require_permission(user, "approvals.request")
    template = next((item for item in RUNTIME_CONFIG.get("job_templates", []) if item.get("id") == request.template_id), None)
    if not template:
        raise HTTPException(status_code=404, detail="템플릿을 찾을 수 없습니다.")
    check_notify_email(str(request.parameters.get("notify_email") or "").strip())
    # Only what makes a job is kept, in the form in which it will be submitted. Everybody who works on approvals reads this list.
    job = submit_request_from_template(template, request.parameters)
    if request.parameters.get("script"):
        slurm_jobs.refuse_two_answers(job.model_dump())
    asked = {key: getattr(job, key) for key in ("name", "partition", "cpu", "gpu", "memory", "time", "script", *MAY_BE_ASKED) if request.parameters.get(key) is not None}
    if sum(item.get("requester") == user and item.get("status") == "pending" for item in RUNTIME_CONFIG.get("approvals") or []) >= MOST_WAITING:
        raise HTTPException(status_code=429, detail=f"승인을 기다리는 요청이 {MOST_WAITING}개 있습니다. 처리된 뒤에 다시 요청하세요.")
    approval = {
        "id": secrets.token_hex(8),
        "template_id": request.template_id,
        "template_name": template.get("name"),
        "requester": user,
        "status": "pending",
        "parameters": asked,
        "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
    }
    with changing_settings("approvals"):
        RUNTIME_CONFIG["approvals"] = [approval, *(RUNTIME_CONFIG.get("approvals") or [])]
        save_runtime_config()
    audit("approval.request", user, {"approval_id": approval["id"], "template_id": request.template_id}, "ok")
    notify_event("approval.request", approval)
    return {"approval": approval}


def save_if_possible() -> None:
    """The job is in. Whoever reads that something failed would send it again."""
    try:
        save_runtime_config()
    except OSError as exc:
        log.warning("The settings could not be saved after a job was submitted (%s). The next setting that is saved takes it along.", exc)


@app.post("/api/approvals/{approval_id}/decision")
def decide_approval(approval_id: str, request: ApprovalDecisionRequest, username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    user = session_user(username)
    require_permission(user, "approvals.decide")
    if request.action not in {"approve", "reject"}:
        raise HTTPException(status_code=400, detail="승인하거나 반려할 수만 있습니다.")
    approvals = RUNTIME_CONFIG.get("approvals") or []
    approval = next((item for item in approvals if item.get("id") == approval_id), None)
    if not approval:
        raise HTTPException(status_code=404, detail="승인 요청을 찾을 수 없습니다.")
    with APPROVAL_LOCK:
        if approval.get("status") != "pending":
            raise HTTPException(status_code=409, detail="이미 처리한 승인 요청입니다.")
        before = dict(approval)
        approval["status"] = "approved" if request.action == "approve" else "rejected"
        approval["reviewer"] = user
        approval["comment"] = request.comment
        approval["decided_at"] = datetime.now().astimezone().isoformat(timespec="seconds")
        try:
            save_runtime_config()
        except OSError:
            for key in approval.keys() - before.keys():
                approval.pop(key)
            approval.update(before)
            with suppress(OSError):
                save_runtime_config()  # See changing_settings.
            raise
        # Only now. What Slurm has cannot be taken back, and a job whose approval nobody could write down would be asked for again after the next start.
        if request.action == "approve" and (RUNTIME_CONFIG.get("job_policy") or default_policy()).get("auto_submit_approved"):
            try:
                submit_approved(approval)
                notify_event("approval.auto_submit", approval)
            except HTTPException as exc:
                # Still approved, so the requester can submit it after fixing the cause.
                approval["auto_submit_error"] = str(exc.detail)
            save_if_possible()
    audit("approval.decision", user, {"approval_id": approval_id, "action": request.action}, "ok")
    notify_event("approval.decision", approval)
    return {"approval": approval}


@app.post("/api/approvals/{approval_id}/submit")
def submit_approval(approval_id: str, username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    user = session_user(username)
    approval = next((item for item in RUNTIME_CONFIG.get("approvals") or [] if item.get("id") == approval_id), None)
    if not approval or approval.get("requester") != user:
        raise HTTPException(status_code=404, detail="승인 요청을 찾을 수 없습니다.")
    with APPROVAL_LOCK:
        if approval.get("status") != "approved":
            raise HTTPException(status_code=409, detail="승인된 요청만 제출할 수 있습니다.")
        save_runtime_config()  # A disk that is full by now must not find out after the job is in.
        submit_approved(approval)
        save_if_possible()
    return {"approval": approval}


# ---------------------------------------------------------------------------
# The rack view: what the servers are, how busy they are and where they stand. See hardware.py.
# ---------------------------------------------------------------------------

HARDWARE_FACTS: dict[str, Any] = {"at": 0.0, "servers": {}, "names": set(), "switches": {}}
HARDWARE_FACTS_SECONDS = 300


def exporter_versions(names: dict[str, str]) -> dict[str, dict[str, str]]:
    """What runs on the servers, as their exporters tell it right now."""
    found: dict[str, dict[str, str]] = {}
    for kind, query, labels in (
        ("kernel", "node_uname_info", ("release",)),
        ("os", "node_os_info", ("pretty_name", "name")),
        ("bios", "node_dmi_info", ("bios_version",)),
        ("bmc", "ipmi_bmc_info", ("firmware_revision",)),
        *(("nvidia_driver", question, (label,)) for question, label in CARDS.drivers()),
    ):
        for row in prom_vector(query):
            metric = row.get("metric", {})
            version = next((text for text in (hardware.clean(metric.get(label)) for label in labels) if text), "")
            if version:
                found.setdefault(server_of(metric, names), {})[kind] = version
    return found


BOARDS_AT: dict[str, dict[str, str]] = {"servers": {}}  # Address of a board -> its server, as an administrator wrote it down.


def server_of(labels: dict[str, Any], names: dict[str, str]) -> str:
    """The server that an exporter speaks of. One for the board management often stands under a name such as "gpu01-bmc"."""
    host = host_of_instance(labels)
    known = name_in(names, labels) or BOARDS_AT["servers"].get(alerts.host_of(host))
    if known:
        return known
    if gpu_makers.server_in(labels):
        return NAMING.cut(gpu_makers.server_in(labels))
    return host if re.fullmatch(r"[\d.]+", host) else re.sub(r"[-_.](ipmi|bmc|idrac|ilo|xcc|mgmt|oob)$", "", host.split(".")[0], flags=re.I)


# Slurm tells the size of its nodes. Of every other server only its own exporter knows it.
SIZES_OF_SERVERS = (("cores", sums.questions()["cores"], 1), ("memory_mb", sums.questions()["memory_total"], 1024**2))


def hardware_facts(names: dict[str, str]) -> dict[str, dict[str, Any]]:
    """Model, disks and versions of the servers. What was found stays known while Prometheus does not answer."""
    new = set(names.values()) - HARDWARE_FACTS["names"]  # Nobody waits minutes to see what a server is that just came in.
    if not new and HARDWARE_FACTS["at"] and time.monotonic() - HARDWARE_FACTS["at"] < HARDWARE_FACTS_SECONDS:
        return HARDWARE_FACTS["servers"]
    servers = HARDWARE_FACTS["servers"]
    HARDWARE_FACTS["names"] |= new
    if names:
        # Asked for the last day, so that a server that is off now is still known.
        for key, query, unit in SIZES_OF_SERVERS:
            for row in prom_series_value(query):
                name = name_in(names, row["metric"])
                if name and row["value"]:
                    servers.setdefault(name, {})[key] = int(row["value"] // unit)
        for row in prom_vector("last_over_time(node_dmi_info[1d])"):
            name = name_in(names, row.get("metric", {}))
            if name:
                servers.setdefault(name, {}).update(hardware.labels_model(row["metric"]), serial=hardware.clean(row["metric"].get("product_serial")))
        disks: dict[str, set[str]] = {}
        for row in prom_vector("group by (instance, device) (last_over_time(node_disk_info[1d]))"):
            name = name_in(names, row.get("metric", {}))
            if name:
                disks.setdefault(name, set()).add(str(row["metric"].get("device") or ""))
        for name, devices in disks.items():
            servers.setdefault(name, {})["disks"] = hardware.count_disks(devices)
        for name, versions in exporter_versions(names).items():
            servers.setdefault(name, {})["versions"] = versions
    own = hardware.own_windows_model() if IS_WINDOWS else hardware.own_model()
    mine = servers.setdefault(socket.gethostname().split(".")[0], {})
    mine.update(own if own["model"] else {})
    mine["serial"] = mine.get("serial") or ("" if IS_WINDOWS else hardware.own_serial())
    mine.setdefault("disks", hardware.own_disks())
    if not IS_WINDOWS:
        try:
            HARDWARE_FACTS["switches"] = hardware.leaf_switches(run_command(["scontrol", "show", "topology"]))
        except HTTPException:
            pass  # Most clusters have no topology.
    HARDWARE_FACTS["at"] = time.monotonic()
    return servers


def names_in_prometheus(back: str = "1d") -> dict[str, str] | None:
    """Address -> name of the servers, see by_address(). None when Prometheus does not answer."""
    try:
        return by_address({**noted_instances(), **names_of_instances(back)})
    except HTTPException:
        return None


def with_older(names: dict[str, str]) -> dict[str, str]:
    """Those as well that only D-aquila remembers: Prometheus forgets the name of a server that is off."""
    shared = shared_addresses(names)
    return {**{host: name for host, name in {**LEDGER.names(), **noted_servers()}.items() if host not in shared}, **names}


def hardware_names() -> dict[str, str] | None:
    """Address of an exporter -> name of the server, see by_address(). None when Prometheus does not answer."""
    fresh = None if IS_WINDOWS else names_in_prometheus()
    return None if fresh is None else with_older(fresh)


def hardware_gpus(names: dict[str, str]) -> dict[str, dict[str, dict[str, Any]]]:
    found: dict[str, dict[tuple[str, str], dict[str, Any]]] = {}
    known = gpu_makers.names_of_cards(prom_vector(gpu_makers.NAMES)) if "nvidia_smi" in CARDS.there else {}
    questions = {"usage": "max by ({card}) ({usage})", "temp": "max by ({card}) ({heat})", "watts": "max by ({card}) ({watts})"}
    for key, rows in zip(questions, at_once(*(partial(prom_series_value, CARDS.ask(question)) for question in questions.values()))):
        for row in rows:
            labels, host = row["metric"], host_of_instance(row["metric"])
            name = name_in(names, labels) or NAMING.cut(gpu_makers.server_in(labels) or host)
            if row["value"] is None:
                continue
            number, model = (gpu_makers.maker_in(labels), gpu_makers.card_in(labels, known)), gpu_makers.model_of(labels, known)
            gpu = found.setdefault(name, {}).setdefault(number, {"model": model})
            gpu[key] = round(row["value"], 1)
    return {name: gpu_makers.numbered_on(cards) for name, cards in found.items()}


CARDS_SEEN: dict[str, int] = {}  # Server -> how many cards it had when somebody looked last. The graphs look every 15 seconds.


def cards_now(names: dict[str, str] | None, own: bool = True) -> dict[str, dict[str, dict[str, Any]]]:
    """Server -> number of the card -> what it does. own: with those of this server, where no exporter speaks of them."""
    found = hardware_gpus(names) if names is not None else {}
    here = socket.gethostname().split(".")[0]
    if own and not found.get(here):
        for gpu in read_own_gpus()["gpus"]:
            found.setdefault(here, {})[str(gpu["index"])] = {"model": gpu["name"], "usage": gpu["utilization_percent"], "temp": gpu["temperature_celsius"], "watts": gpu["power_watts"]}
    if names is not None:
        for gone in set(CARDS_SEEN) - set(found):
            CARDS_SEEN.pop(gone, None)
        CARDS_SEEN.update({name: len(cards) for name, cards in found.items()})
    return found


def hardware_power(names: dict[str, str], metered: set[str] | None = None) -> dict[str, float]:
    """Power of whole servers from Prometheus. The exporter names the board management, often "gpu01-bmc". metered: gets those that only have a meter in the server itself."""
    found = {}
    for query, note in ((f"{power.METERS} < {power.TOO_MUCH}", set.update), ("ipmi_dcmi_power_consumption_watts", set.difference_update)):
        several = {server_of(row["metric"], names): round(row["value"], 1) for row in prom_series_value(f"max by (instance) ({query})") if row["value"]}
        found.update(several)
        if metered is not None:
            note(metered, several)
    return found


def twice(boards: Collection[str], metered: Collection[str], servers: int) -> bool:
    """Whether some boards that are known only by an address must be those of servers with a meter of their own: together they are more than there are servers. Then the same watts would count twice."""
    return bool(boards and metered) and len(boards) + len(metered) > servers


def boards_without_a_name(watts: dict[str, float]) -> set[str]:
    """Those that would count twice."""
    boards = {name for name in watts if watched.is_address(name)} - METERED["own"]
    return boards if twice(boards, METERED["own"], METERED["servers"]) else set()


def counted_once(watts: dict[str, float]) -> dict[str, float]:
    """For the sum: either such boards or the meters in the servers, whichever are more."""
    boards = boards_without_a_name(watts)
    left_out = METERED["own"] if boards and len(boards) >= len(METERED["own"]) else boards
    return {name: value for name, value in watts.items() if name not in left_out}


def with_a_name(watts: dict[str, float]) -> dict[str, float]:
    """For the lists: there the servers count, because an address says nothing to anybody."""
    boards = boards_without_a_name(watts)
    return {name: value for name, value in watts.items() if name not in boards}


PROCESSORS = power.Processors()
MOST_LINES = 400  # In the graph of the power, from what D-aquila writes down itself.
STARTED = time.monotonic()


def ask_board(command: list[str], password: str) -> str:
    try:
        done = accounts.on_server(command, timeout=90, secrets={"IPMI_PASSWORD": password})
    except HTTPException:
        return ""
    return (done.stdout + done.stderr).decode("utf-8", errors="replace")


READINGS = power.Readings(ask_board)


def secret_file(path: str) -> str:
    """The text of a file with passwords. One that others can read is not used: PermissionError."""
    file = Path(f"{accounts.host_root()}{path}")
    if file.stat().st_mode & 0o077:
        raise PermissionError(path)
    return file.read_text(encoding="utf-8", errors="replace")


def boards_in(path: str, understand: Callable[..., tuple[list[power.Board], list[int]]]) -> tuple[list[power.Board], dict[str, Any]]:
    """The boards in a file with passwords, and what the screen says about this file."""
    boards, wrong, file = [], [], path

    def read_accounts(other: str) -> str:
        nonlocal file
        file = other
        text = secret_file(other)
        file = path
        return text

    try:
        boards, wrong = understand(secret_file(path), read_accounts)
        state = "ok"
    except PermissionError:
        state = "open"
    except OSError:
        state = "none" if file == path else "lost"
    if path == power.BMC_FILE:
        BOARDS_AT["servers"] = {board.address.strip("[]"): disks.short(board.server) for board in boards}
    return boards, {"state": state, "count": len(boards), "wrong": wrong, "file": file}


def read_boards() -> dict[str, Any]:
    """Ask the board management of every server that an administrator wrote into the file."""
    boards, about = boards_in(power.BMC_FILE, power.boards)
    if about["state"] == "ok" and not server_has("ipmitool"):
        about["state"] = "tool"
    READINGS.look(boards if about["state"] == "ok" else [])
    return about


NO_BOARDS = {"state": "none", "count": 0, "wrong": [], "file": power.BMC_FILE}
BOARDS = InTime(read_boards, NO_BOARDS, good_for=20)


def boards_view() -> dict[str, Any]:
    """What the screen says about them: how many there are, and what is wrong with some."""
    return NO_BOARDS if IS_WINDOWS else {**BOARDS.take(0), "answered": len(READINGS.watts()), **READINGS.trouble()}


# --- the disks, bay by bay. See disks.py ------------------------------------------------------

DISKS_PATH = GENERATED_DIR / "disks.json"
DISKS_KNOWN: dict[str, Any] = {}
DISKS_SAVED = {"at": -math.inf, "states": "[]"}
DISKS_SAVED_SECONDS = 600
DISKS_FORGOTTEN = 7 * 86400  # A server that said nothing for so long was taken away.
# What the last look heard of cards that hide their disks, by server, without those that the board management knows. See disks.hidden_of().
DISKS_HIDDEN: dict[str, Any] = {"servers": {}}
SERVER_ZONE = None if IS_WINDOWS else alerts.server_zone(accounts.host_root())


def asker(sources: disks.Sources, path: str, understand: Callable[..., tuple[list[power.Board], list[int]]], typed: Callable[[], list[power.Board]] = list) -> InTime:
    """typed: those that an administrator wrote into the page and not into the file. They come first where a name is in both."""
    def ask() -> dict[str, Any]:
        written, about = boards_in(path, understand)
        boards = {board.server: board for board in [*written, *typed()]}
        sources.look(boards.values())
        sources.turns.leave(sources.ask, 5, boards.values())  # Whoever was taken out of the file, or has another password now.
        return {**about, "count": len(boards)}

    return InTime(ask, {**NO_BOARDS, "file": path}, good_for=20)


def typed_arrays() -> list[dict[str, str]]:
    return [row for row in RUNTIME_CONFIG.get("storage_arrays") or [] if isinstance(row, dict)]


def board_of(row: dict[str, str]) -> power.Board:
    return power.Board(row["name"], row["address"], row["username"], row["password"], "")


ARRAYS = disks.Arrays(disks.web(15), SERVER_ZONE)
TURNS = disks.Turns()  # The disks and the other parts are asked from the same boards.
BOARD_DISKS = disks.Boards(disks.web(20), SERVER_ZONE, TURNS)
ASKED_ARRAYS = asker(ARRAYS, disks.STORAGE_FILE, disks.arrays_in, lambda: [board_of(row) for row in typed_arrays()])
ASKED_BOARDS = asker(BOARD_DISKS, power.BMC_FILE, power.boards)


# What the timer on this server writes (scripts/setup-exporters.sh). Reading it here needs no Prometheus.
OWN_DISKS, OWN_STATES, OWN_FABRIC = (f"/var/lib/d-aquila/metrics/d-aquila-{name}.prom" for name in ("disks", "states", "fabric"))
METRIC_LINE = re.compile(r'(\w+)(?:\{(.*)\})?\s+(\S+)')
METRIC_LABEL = re.compile(r'(\w+)="((?:[^"\\]|\\.)*)"')


def own_numbers(file: str) -> list[dict[str, Any]] | None:
    """None: nobody writes that down here."""
    try:
        lines = Path(f"{accounts.host_root()}{file}").read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        return []
    rows = []
    for name, labels, value in (match.groups(default="") for match in map(METRIC_LINE.fullmatch, lines) if match):
        text = {key: re.sub(r"\\(.)", lambda sign: "\n" if sign[1] == "n" else sign[1], word) for key, word in METRIC_LABEL.findall(labels)}
        try:
            rows.append({"metric": {"__name__": name, **text}, "value": float(value)})
        except ValueError:
            continue
    return rows


WRONG_CLOCK = 30  # Seconds. Below that it does not matter here.


def clocks_ahead(names: dict[str, str]) -> dict[str, float]:
    """By how many seconds the clock of each server is ahead of the one of Prometheus."""
    return {server_of(row["metric"], names): row["value"] for row in prom_series_value("node_time_seconds - timestamp(node_time_seconds)") if row["value"] is not None}


def disks_of_servers(last: dict[str, list[dict[str, Any]]]) -> list[disks.Box]:
    """What the servers wrote down about their disks (scripts/disk-states.py). "last" keeps the newest word of each, for the time when it is silent."""
    names, now = hardware_names(), time.time()
    fresh: dict[str, list[dict[str, Any]]] = {}
    # Without the names every server would be another one, called by its address.
    for row in prom_series_value('{__name__=~"d_aquila_disks?(_[a-z_]+)?"}') if names is not None else ():
        server = server_of(row["metric"], names)
        labels = {key: value for key, value in row["metric"].items() if key not in {"instance", "job"}}
        fresh.setdefault(server, []).append({"metric": {**labels, "server": server}, "value": row["value"]})
    own = socket.gethostname().split(".")[0]
    here = own_numbers(OWN_DISKS)
    if here:
        fresh[own] = [{**row, "metric": {**row["metric"], "server": own}} for row in here]
    elif here is None and own not in fresh:
        last.pop(own, None)  # The installer was told not to look at them any more.
    ahead = clocks_ahead(names) if set(fresh) - {own} else {}
    for server, rows in fresh.items():
        # A server writes down the time of its own clock. When that is wrong, its news would look too old, or never get old.
        for row in rows if server != own and abs(ahead.get(server, 0)) > WRONG_CLOCK else ():
            if row["metric"].get("__name__") == "d_aquila_disks_read_seconds" and row["value"]:
                row["value"] -= ahead[server]
    last.update(fresh)
    for server, rows in list(last.items()):
        read = max((row["value"] or 0 for row in rows if row["metric"].get("__name__") == "d_aquila_disks_read_seconds"), default=0)
        if server not in fresh and (now - read > DISKS_FORGOTTEN or (names or {}).get(server, server) != server):
            del last[server]
    return disks.of_servers([row for rows in last.values() for row in rows], now, SERVER_ZONE)


# Bays of which somebody said that they stay empty: (box, number, serial number of the disk that was there). The next look takes it over.
STAY_EMPTY: list[tuple[str, int, str]] = []


def missing_disks(shelves: dict[str, Any], box: str, slot: int, serial: str) -> list[dict[str, Any]]:
    """What is remembered of the disk in this bay, when an array or a board does not list it any more. Not when a server still misses it itself: then its RAID or pool waits for it."""
    found = [disk for key, shelf in shelves.items() for number, disk in shelf["disks"].items() if disk.get("sure") and "gone" in disk
             and (disks.one_serial(serial, disks.serial_of(disk)) if serial else (key, number) == (box, str(slot)))]
    return [] if any(disk.get("told") for disk in found) else found


def leave_empty(shelves: dict[str, Any]) -> None:
    while STAY_EMPTY:
        for disk in missing_disks(shelves, *STAY_EMPTY[0]):
            disk["left_empty"] = True
        STAY_EMPTY.pop(0)


# Who had not said anything yet when the disks and the parts were read for the last time. A paper that somebody signs must not pass over them.
# "asking": the first round was not over, so that nobody knows yet who is on the list.
READ_WITHOUT: dict[str, dict[str, Any]] = {"disks": {"asking": True, "arrays": {}, "boards": {}}, "parts": {"asking": True}}


def first_round(*askers: InTime) -> list[InTime]:
    """Those that have not been through their whole list yet. To be asked before what they heard is taken."""
    return [one for one in askers if one.age() == math.inf]


def still_asking(begun: list[InTime]) -> bool:
    """With an empty list the first round is over at once, and nobody was missed."""
    return any(one.age() == math.inf or one.last["count"] for one in begun)


def read_disks() -> list[disks.Box]:
    """Everything that anybody knows about the disks. Arrays and boards are asked in threads of their own, so a slow one does not hold up the others."""
    if not DISKS_KNOWN:
        try:
            DISKS_KNOWN.update(json.loads(DISKS_PATH.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            pass
    ASKED_ARRAYS.take(0)
    ASKED_BOARDS.take(0)
    begun, without = first_round(ASKED_ARRAYS, ASKED_BOARDS), {"arrays": ARRAYS.unheard(), "boards": BOARD_DISKS.unheard()}
    leave_empty(DISKS_KNOWN.setdefault("boxes", {}).get("disks") or {})
    boards, servers = BOARD_DISKS.boxes(), disks_of_servers(DISKS_KNOWN.setdefault("servers", {}))
    boxes = hardware.name_boxes(disks.together([*ARRAYS.boxes(), *boards, *servers], DISKS_KNOWN.setdefault("boxes", {}), SERVER_ZONE))
    told = disks.told_by_boards(disks.known_to_boards(boards, DISKS_KNOWN["boxes"], BOARD_DISKS.asked()), servers, one_name)
    tell = {one_name(server): cards for server, cards in disks.hidden_of(row for rows in DISKS_KNOWN["servers"].values() for row in rows).items()}
    DISKS_HIDDEN["servers"] = {server: disks.still_hidden(cards, told.get(server, ())) for server, cards in tell.items()}
    for box, bay in ((box, bay) for box in boxes for bay in box["slots"]):
        if bay["state"] == "failed" and missing_disks(DISKS_KNOWN["boxes"].get("disks") or {}, box["id"], bay["slot"], disks.serial_of(bay)):
            bay["gone"] = True  # Somebody may have taken it out for good, and can say so.
        if disks.has_disk(bay) and bay["why"].startswith(disks.NO_NEWS):
            bay["silent"] = True  # Some disks never say how they are. This one did, and now nobody does.
        bay["why"] = disk_words.korean(bay["why"])
    # Temperatures change all the time, and nobody needs them after a restart. So most of the time nothing is written.
    states = json.dumps([[box["id"], *((bay["slot"], bay["state"], bay["serial"]) for bay in box["slots"])] for box in boxes])
    if states != DISKS_SAVED["states"] or time.monotonic() - DISKS_SAVED["at"] > DISKS_SAVED_SECONDS:
        if not (boxes or DISKS_PATH.exists()) or keep_on_disk(DISKS_PATH, json.dumps(DISKS_KNOWN, ensure_ascii=False)):
            DISKS_SAVED.update(states=states, at=time.monotonic())
    READ_WITHOUT["disks"] = {"asking": still_asking(begun), **without}
    return boxes


def unheard_in(sources: disks.Sources, then: dict[str, str]) -> dict[str, str]:
    """Whose disks are not on the list, and how the last look at each ended. "" is one of which more will be known in a moment. then: those that were missing when the list was made: who has answered since stands on the next one."""
    now = sources.unheard()
    return {name: now.get(name, "") for name in {**now, **then}}


DISKS = InTime(read_disks, None, good_for=20)


def disks_view() -> list[disks.Box] | None:
    """All boxes with disks. None: nobody looked yet since D-aquila was started."""
    boxes = [] if IS_WINDOWS else DISKS.take(0 if DISKS.last and DISKS.is_new(ANSWER_OLD) else 3)
    return boxes if not boxes or DISKS.is_new(ANSWER_OLD) else [nobody_knows(box, time.time() - DISKS.age()) for box in boxes]


def nobody_knows(box: disks.Box, since: float) -> disks.Box:
    """What was seen last is not how it is now. Which disks there are, and what was wrong with them, stays readable."""
    news = f"{disks.clock(since, SERVER_ZONE)}부터 새 소식 없음"
    return {**box, "old": True, "slots": [
        bay if bay["state"] == "empty" else {**bay, "state": "unknown", "gone": False, "silent": True, "heat": None, "percent": None, "why": " · ".join(filter(None, [news, bay["why"] and f"{bay['why']} (그 전 상태)"]))}
        for bay in box["slots"]
    ]}


def disk_pools() -> dict[str, list[dict[str, Any]] | None]:
    """What the last look at the disks heard about pools that miss one."""
    return {} if IS_WINDOWS else disks.pools_of([row for rows in list(DISKS_KNOWN.get("servers", {}).values()) for row in rows], time.time())


def pool_checks() -> dict[str, dict[str, Any]]:
    """What the servers know of the check of their RAID and ZFS pools, see disks.checks_of()."""
    return {} if IS_WINDOWS else disks.checks_of([row for rows in list(DISKS_KNOWN.get("servers", {}).values()) for row in rows], time.time())


def checked_pools() -> list[dict[str, Any]]:
    """The same as rows, for the report and the inspection."""
    labels = labels_by_one_name()
    return sorted(({**row, "server": labels.get(one_name(server)) or server} for server, about in pool_checks().items() for row in about["pools"]), key=lambda row: hardware.natural(f"{row['server']} {row['name']}"))


def one_name(server: str) -> str:
    """The one name of a server that has two: some write down that of Slurm, and its own programs tell the other."""
    return disks.short(NAMING.in_lists(disks.short(server)))


def labels_by_one_name() -> dict[str, str]:
    return {one_name(name): label for name, label in rack_layout()[3].items()}


def hidden_disks(only: str = "") -> list[dict[str, Any]]:
    """The servers with disks behind a card that nobody can see through. When one of these breaks, nobody hears of it. Those for which the same has to be done stand together. "only" is one server."""
    labels, boards = labels_by_one_name(), {one_name(name): state for name, state in BOARD_DISKS.asked().items()}
    found: dict[tuple[str, str], list[str]] = {}
    for server, cards in DISKS_HIDDEN["servers"].items():
        delicate = any(disk_words.DELICATE in card["card"] for card in cards)
        for card in cards if only in {"", server} else ():
            todo = disk_words.to_see_it(card["card"], card["tool"], card["why"], boards.get(server), power.BMC_FILE, delicate)
            found.setdefault((card["card"], todo), []).append(labels.get(server) or server)
    return [{"servers": sorted(set(names), key=hardware.natural), "card": card, "why": disk_words.behind(card), "todo": todo} for (card, todo), names in sorted(found.items())]


def with_hidden_disks() -> list[str]:
    """The names of all these servers, each of them once."""
    return sorted({name for row in hidden_disks() for name in row["servers"]}, key=hardware.natural)


def silent_disks(servers: Iterable[dict[str, Any]]) -> dict[str, int]:
    """Of how many disks nobody says any more how they are, by the server or array that they belong to. "servers" are those of every_server(): one that is off, or away altogether, is told of elsewhere."""
    labels, away = labels_by_one_name(), {one_name(row["name"]) for row in servers if row.get("on") is False}
    found: dict[str, int] = {}
    for box in disks_view() or []:
        count, host = sum(bool(bay.get("silent")) for bay in box["slots"]), one_name(box["host"]) if box["host"] else ""
        if count and host not in away:
            name = labels.get(host) or host or name_of_box(box, rack_layout()[3])
            found[name] = found.get(name, 0) + count
    return found


def fingerprint_of(program: str) -> str:
    """As the program itself makes it. "" when it is not here, and then nobody can compare."""
    try:
        return hashlib.sha256((ROOT / "scripts" / program).read_bytes()).hexdigest()[:12]
    except OSError:
        return ""


NEWEST = {program: fingerprint_of(program) for program in ("disk-states.py", "server-states.py")}


def with_older_programs() -> list[str]:
    """The servers on which another version of the two small programs runs than the one that this D-aquila brings along. One where they do not run at all, or that is silent, is not among them."""
    called = called_in_lists()
    rows = [row for rows in list(DISKS_KNOWN.get("servers", {}).values()) for row in rows]
    running = {"disk-states.py": disks.programs_of(rows, time.time()), "server-states.py": INSIDE["programs"] if time.monotonic() - INSIDE["at"] < inside.OLD else {}}
    return sorted({called.get(server, server) for program, servers in running.items() if NEWEST[program] for server, its in servers.items() if its != NEWEST[program]}, key=hardware.natural)


def disk_sources() -> dict[str, Any]:
    """The ways in which the disks are read, and what is wrong with them, for the screen of an administrator."""
    found: dict[str, set[str]] = {source: set() for source in ("array", "bmc", "server")}
    for box in disks_view() or []:
        found[box["source"]].add(box["host"] or box["name"])
    # The program that reads the disks is newer than the exporters of some installations. A server that has it says so, also when it has no disk.
    heard = {*DISKS_KNOWN.get("servers", {}), *found["bmc"]}
    return {
        "arrays": {**ASKED_ARRAYS.take(0), **ARRAYS.trouble()}, "boards": {**ASKED_BOARDS.take(0), **BOARD_DISKS.trouble()},
        "found": {source: sorted(names, key=hardware.natural) for source, names in found.items()},
        "unread": [server["name"] for server in storage_view()["servers"] if server["name"] not in heard] if MODE.collects and not IS_WINDOWS else [],
        "hidden": hidden_disks(), "old": [] if IS_WINDOWS else with_older_programs(),
        "typed": [{key: row[key] for key in ("name", "address", "username")} for row in typed_arrays()],  # The password goes in, but never out again.
    }


def ask_for_disks_again() -> None:
    """After somebody changed whom to ask. The new answer should be there before the page is drawn again."""
    for question, wait in ((ASKED_ARRAYS, 20), (DISKS, 5)):
        question.forget()
        question.take(wait)
    forget_shared_racks()


class EmptyBays(BaseModel):
    box: str = Field(max_length=200)
    slots: list[int] = Field(min_length=1, max_length=500)


@app.post("/api/storage/empty")
def keep_bays_empty(request: EmptyBays, username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    """Somebody took disks out for good. Without this they would be missed until their bays get others."""
    user = session_user(username)
    require_permission(user, "alerts.care")
    box = next((box for box in disks_view() or [] if box["id"] == request.box), None)
    gone = [bay for bay in (box or {}).get("slots", ()) if bay["slot"] in request.slots and bay.get("gone")]
    if not gone:
        raise HTTPException(status_code=409, detail="지금 이 슬롯에는 사라진 디스크가 없습니다. 화면을 새로 고쳐 확인하세요.")
    STAY_EMPTY.extend((box["id"], bay["slot"], disks.serial_of(bay)) for bay in gone)
    for _ in range(3):  # A look that is under way may have been past this point.
        DISKS.forget()
        DISKS.take(5)
        if not STAY_EMPTY:
            break
    forget_shared_racks()
    audit("disks.empty", user, {"box": name_of_box(box, rack_layout()[3]), "slots": [bay["slot"] for bay in gone]})
    return {"slots": [bay["slot"] for bay in gone]}


class ProgramRequest(BaseModel):
    name: Literal["slurm", "prometheus"]


@app.post("/api/programs/forget")
def forget_program(request: ProgramRequest, username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    """Slurm or a Prometheus was taken away for good. Without this it would be missed forever."""
    user = session_user(username)
    require_permission(user, "admin.manage")
    own = request.name == "prometheus" and MODE.collects  # That one is a part of D-aquila.
    silent = {"slurm": "slurm.down:slurm", "prometheus": "target.down:prometheus"}[request.name] in WATCHER.problems.items
    if own or not silent or request.name not in WATCHER.problems.seen:
        raise HTTPException(status_code=409, detail="지금 답하고 있거나 이미 목록에서 빠졌습니다.")
    give_up(request.name)
    audit("programs.forget", user, {"name": request.name})
    return {"forgotten": request.name}


def name_of_box(box: disks.Box, labels: dict[str, str]) -> str:
    """What people know a box by: the name that somebody gave it here, and the one it has by itself."""
    label = labels.get(box["host"] if box["inside"] else box["id"], "")
    return f"{label} ({box['called']})" if label else box["called"]


def name_of_disk(box: disks.Box, bay: disks.Bay, labels: dict[str, str]) -> str:
    """Within the server that it belongs to. Its front has the bare numbers. A second group of bays in it, such as the M.2 disks on a card, begins with 0 as well."""
    if not box["inside"]:
        return f"{name_of_box(box, labels)} {disks.name_of(bay)}"
    front = bay.get("called") or disks.short(box["called"]) == disks.short(box["host"])
    return disks.name_of(bay) if front else f"{box['called'].removeprefix(box['host']).strip()} {disks.name_of(bay)}"


def disks_in_short(servers: Iterable[dict[str, Any]] = ()) -> dict[str, Any]:
    """For the overview: how many disks there are, and in which boxes somebody has to look at some of them. "servers" is for silent_disks()."""
    labels, count, troubles = rack_layout()[3], 0, []
    for box in disks_view() or []:
        count += sum(map(disks.has_disk, box["slots"]))
        for state in ("failed", "warn"):
            bays = [bay for bay in box["slots"] if bay["state"] == state]
            if bays:
                named = any(bay.get("called") for bay in bays)
                troubles.append({"name": name_of_box(box, labels), "state": state, "slots": [disks.name_of(bay) if named else bay["slot"] for bay in bays], "named": named, "why": bays[0]["why"] if len(bays) == 1 else ""})
    # What concerns no single disk: many that fell at once, and pools that miss one nobody has seen.
    more = [
        {"title": one.title, "detail": one.detail, "state": "failed" if alerts.is_urgent(one.key) else "warn"}
        for one in look_at_bays().bad if one.place.removesuffix(" weak").endswith(alerts.OF_NO_BAY)]
    # Not one of them can be judged now. A few that never say how they are are another matter.
    unseen, silent = count > 0 and all(bay["state"] in {"empty", "unknown"} for box in disks_view() or [] for bay in box["slots"]), silent_disks(servers)
    return {
        "count": count, "troubles": sorted(troubles, key=lambda trouble: trouble["state"] != "failed"), "more": more, "hidden": len(with_hidden_disks()),
        "silent": {"count": sum(silent.values()), "at": sorted(silent, key=hardware.natural)}, **({"unseen": True} if unseen else {})}


# --- the other parts of the servers. See parts.py ---------------------------------------------

parts.BOOK.keep_in(GENERATED_DIR)
BOARD_PARTS = parts.Servers(disks.web(20), SERVER_ZONE, TURNS, parts.BOOK)
ASKED_PARTS = asker(BOARD_PARTS, power.BMC_FILE, power.boards)
DISK_LEVELS = {"failed": "bad", "warn": "warn", "rebuild": "note", "unknown": "unknown", "empty": "empty"}


def sensor_reports(names: dict[str, str]) -> dict[str, parts.Report]:
    """What ipmi_exporter knows of each server. It speaks under a name of its own, such as "gpu01-bmc"."""
    series = [{"metric": {**row["metric"], "server": server_of(row["metric"], names)}, "value": row["value"]} for row in prom_series_value(parts.SENSOR_QUERY)]
    now = time.time()
    found = parts.of_sensors(series, now)
    for server, report in found.items():
        report["parts"] = parts.BOOK.calm(server, report["parts"], now)
    return found


def disk_cells(labels: dict[str, str]) -> dict[str, dict[str, Any]]:
    """The disks of each server as one more kind of part. Those of a storage array belong to no server."""
    found: dict[str, list[dict[str, Any]]] = {}
    for box in disks_view() or []:
        if box["host"]:
            found.setdefault(disks.short(box["host"]), []).extend(
                {"name": name_of_disk(box, bay, labels), "level": DISK_LEVELS.get(bay["state"], "ok")} for bay in box["slots"] if bay["state"] == "empty" or disks.has_disk(bay)
            )
    return {server: parts.counted(several) for server, several in found.items() if any(one["level"] != "empty" for one in several)}


def numbered_disks(labels: dict[str, str]) -> dict[str, list[dict[str, str]]]:
    """The serial numbers of the disks in and at each server. No other part is sent back to the maker so often."""
    found: dict[str, list[dict[str, str]]] = {}
    for box in disks_view() or []:
        if box["host"]:
            found.setdefault(disks.short(box["host"]), []).extend(
                {"kind": "disk", "name": name_of_disk(box, bay, labels), "model": bay["model"], "maker": "", "serial": bay["serial"], "firmware": ""} for bay in box["slots"] if bay["serial"]
            )
    return found


STORAGE_SINCE: dict[str, float] = {}  # See parts.with_storage().


def disks_explain(cells: dict[str, dict[str, Any]]) -> set[str]:
    """The servers of which a trouble with the storage is known already, by a bay or by a pool."""
    return {server for server, cell in cells.items() if cell["bad"] or cell["warn"] or cell["note"]} | {
        disks.short(box["host"]) for box in disks_view() or [] if any(bay.get("lost") for bay in box["slots"])} | {
        server for server, pools in disk_pools().items() if any(pool["short"] for pool in pools or ())}


def read_parts() -> list[dict[str, Any]]:
    """Everything that anybody knows about the parts of the servers. The boards are asked in threads of their own."""
    ASKED_PARTS.take(0)
    begun = first_round(ASKED_PARTS)
    book, names, labels = parts.BOOK, hardware_names() or {}, rack_layout()[3]
    book.take(BOARD_PARTS.reports(), BOARD_PARTS.servers())
    sensors, asked, disk, now = sensor_reports(names), BOARD_PARTS.asked(), disk_cells(labels), time.time()
    own, own_bios = socket.gethostname().split(".")[0], hardware.own_bios()
    rows, called = {}, {}  # Slurm may call a server otherwise than it calls itself.
    for server in hardware_servers():
        if server["kind"] == hardware.BOX:
            continue
        versions, uptime = server["versions"], server.get("uptime_seconds")
        called[server["name"]] = server.get("known_as") or []
        rows[server["name"]] = {
            **{key: server[key] for key in ("name", "vendor", "model", "virtual", "serial")}, "bmc": versions.get("bmc"), "bios": versions.get("bios") or (own_bios if server["name"].split(".")[0] == own else ""),
            "power": {True: "on", False: "off"}.get(server.get("on"), ""), "started": now - uptime if uptime is not None else None, "watts": server["watts"] if server.get("watts_from") == "server" else None,
        }
    known = set().union(*called.values())
    rows.update({name: {"name": name} for name in asked if name not in known})  # Somebody wrote it into the file, so it is one of ours.
    entries: dict[str, list[dict[str, Any]]] = {}
    for entry in book.entries(now - 90 * parts.DAY):
        entries.setdefault(entry["server"], []).append(entry)
    found, explained = [], disks_explain(disk)
    for name in sorted(rows, key=hardware.natural):
        keys = called.get(name) or [disks.short(name)]
        report, sensed, state, heard, cell = (next((table[key] for key in keys if table.get(key)), None) for table in (book.reports, sensors, asked, entries, disk))
        report = report and parts.with_storage(report, not explained.isdisjoint(keys), STORAGE_SINCE, now)
        found.append(parts.one_server({**rows[name], "label": labels.get(name)}, report, sensed, state, heard or [], cell, now, SERVER_ZONE))
        found[-1]["asked_as"] = next((key for key in keys if key in asked or key in entries), keys[0])  # What the log of its board calls it.
    book.servers = found
    book.save(keep_on_disk)
    READ_WITHOUT["parts"] = {"asking": still_asking(begun)}
    return found


PARTS = InTime(read_parts, None, good_for=20)


def parts_view(wait: float | None = None) -> list[dict[str, Any]] | None:
    """All servers with their parts. None: nobody looked yet since D-aquila was started. A new name of a server counts at once."""
    servers, labels = [] if IS_WINDOWS else PARTS.take((0 if PARTS.last else 3) if wait is None else wait), rack_layout()[3]
    old = {} if PARTS.is_new(ANSWER_OLD) else {"old": True}
    return servers and [{**server, "label": labels.get(server["name"]) or server["name"], **old} for server in servers]


def part_boards() -> dict[str, Any]:
    """For the screen: whether there are accounts for the board management, and what is wrong with some."""
    return NO_BOARDS if IS_WINDOWS else {**ASKED_PARTS.take(0), **BOARD_PARTS.trouble()}


def noted_in_short(servers: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """How many parts are no trouble but not fine either, see parts.noted(), and the names of the first ones: (server, part)."""
    found = [(server["label"], one["name"]) for server in servers for one in parts.noted(server["parts"])]
    return {"count": len(found), "first": found[:5]}


def parts_in_short() -> dict[str, Any]:
    """For the overview, which asks every 15 seconds: how many parts there are, and the servers where somebody has to look at some. It has the disks from elsewhere."""
    servers = parts_view(0) or []
    count = sum(cell["count"] for server in servers for kind, cell in server["kinds"].items() if kind != "disk")
    found = []
    for server in servers:
        several = [one for one in parts.troubled(server["parts"]) if not one["quiet"]]
        levels = {level: sum(one["level"] == level for one in several) for level in parts.TROUBLES}
        found += [{"name": server["name"], "label": server["label"], **levels, "parts": several[:parts.MOST_NAMED]}] if several else []
    unseen = bool(servers) and not PARTS.is_new(ANSWER_OLD)
    return {"count": count, "troubles": found, "noted": noted_in_short(servers)["count"], "gear": gear.counted(gear_view()), "links": has_links(), **({"unseen": True} if unseen else {})}


@app.get("/api/parts")
def get_parts(inventory: bool = False, short: bool = False, username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    require_permission(session_user(username), "ops.view")
    if short:
        return parts_in_short()
    servers = parts_view()
    shown = [parts.in_short(server) for server in servers or []]
    if inventory:
        drives = numbered_disks(rack_layout()[3])
        for row, server in zip(shown, servers or []):
            store = parts.in_store(server)
            row.update(store, numbered=store["numbered"] + drives.get(disks.short(server["name"]), []))
    return {"ready": servers is not None, "boards": part_boards(), "kinds": [*parts.KINDS, "disk"], "servers": shown, "noted": noted_in_short(servers or []), "hidden": hidden_disks()}


@app.get("/api/parts/{server}")
def get_parts_of(server: str, username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    user = session_user(username)
    require_permission(user, "ops.view")
    found = next((one for one in parts_view() or [] if one["name"] == server), None)
    if not found:
        raise HTTPException(status_code=404, detail="이 이름의 서버를 찾지 못했습니다.")
    key = found.get("asked_as") or disks.short(server)
    # Only whoever may change things here gets the way to the page where a server can be switched off.
    address = BOARD_PARTS.address(key) if has_permission(user, "admin.manage") else ""
    return {**found, "log": parts.BOOK.entries(server=key)[:20], "log_since": parts.BOOK.since().get(key), "bmc_url": address, "hidden": hidden_disks(one_name(server))}


MOST_SHOWN = 2000


@app.get("/api/parts-log")
def get_parts_log(days: float = 30, server: str = "", username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    require_permission(session_user(username), "ops.view")
    servers = parts_view() or []
    labels = {one.get("asked_as") or disks.short(one["name"]): one["label"] for one in servers}
    server = next((one.get("asked_as") or server for one in servers if one["name"] == server), server)
    span = min(max(days, 0.0), parts.LONGEST_LOG / parts.DAY) * parts.DAY if days == days else 0.0
    entries = parts.BOOK.entries(time.time() - span, server=disks.short(server) if server else "")
    since = parts.BOOK.since()
    return {
        "entries": [{**entry, "label": labels.get(entry["server"]) or entry["server"]} for entry in entries[:MOST_SHOWN]], "more": max(len(entries) - MOST_SHOWN, 0),
        "servers": [{"name": name, "label": labels.get(name) or name, "since": since[name]} for name in sorted(since, key=hardware.natural)],
    }


def server_watts(names: dict[str, str] | None) -> dict[str, float]:
    """What whole servers draw. Their board management knows it best."""
    own = None if IS_WINDOWS else power.meter(Path(f"{accounts.host_root()}/sys/class/hwmon"))
    found = {socket.gethostname().split(".")[0]: round(own, 1)} if own else {}
    metered = set(found)
    if names is not None:
        found.update(hardware_power(names, metered))
    if not IS_WINDOWS:
        BOARDS.take(0)
        several = {disks.short(name): watts for name, watts in READINGS.watts().items()}
        found.update(several)
        metered -= several.keys()
    METERED.update(own=metered, servers=len({*(names or {}).values(), socket.gethostname().split(".")[0]}), answers=names is not None)
    return found


METER_NOTE = "meter:"
METER_LAST: dict[str, float] = {}  # When each meter told something for the last time, or when it was missed first since the start.
METER_KEPT = 3 * 86400  # After that the new state is the usual one.


def sum_of_watts(everything: dict[str, float]) -> float | None:
    """What all servers draw together. None while too many of the meters are silent that told something before: the sum of the others would look as if the servers had been switched off."""
    told, seen, now = counted_once(everything), WATCHER.problems.seen, time.monotonic()
    seen.update(METER_NOTE + name for name in told)
    METER_LAST.update(dict.fromkeys(told, now))
    usual = {word.removeprefix(METER_NOTE) for word in list(seen) if word.startswith(METER_NOTE)}
    # Somebody took these away, or an address has a name by now.
    given_up = {name for name in usual if now - METER_LAST.setdefault(name, now) > METER_KEPT and METERED["answers"] or name in everything and name not in told
                or name not in told and watched.is_address(name) and server_of({"instance": name}, LOOKED["servers"]) != name}
    seen.difference_update(METER_NOTE + name for name in given_up)
    asleep = {name for row in LOOKED["nodes"] if ASLEEP.search(str(row.get("state") or "")) for name in names_of(row)}
    usual -= given_up | (asleep - told.keys())
    names = LOOKED["servers"]
    off = (usual - told.keys()) & (LOOKED["quiet"] | {names.get(host, host) for host, on in LOOKED["reached"].items() if not on})
    # A server that is off draws nothing. But when most of them seem to be off, it is more likely that nobody can reach them.
    if 3 * len(told) < 2 * len(usual - off) or 2 * len(told) < len(usual):
        return None
    return sum(told.values())


def power_numbers() -> dict[str, float]:
    """Watts for the graphs: of all servers together, and of each one."""
    everything = server_watts(hardware_names())
    watts = with_a_name(everything)
    METERED["count"] = len(watts)
    values = {f"watts:{name}": watts[name] for name in sorted(watts, key=hardware.natural)[:MOST_LINES]}
    # Right after the start not every server has been asked yet. A sum without the others would look like a fall.
    if watts and time.monotonic() - STARTED > 90 and (whole := sum_of_watts(everything)) is not None:
        values["power"] = whole
    processors = PROCESSORS.watts(Path(f"{accounts.host_root()}/sys/class/powercap"), time.monotonic())
    if processors is not None:
        values["server_cpu_power"] = processors
    return values


def own_server_row() -> dict[str, Any]:
    memory = psutil.virtual_memory()
    gpus = read_own_gpus()["gpus"]
    return {
        "name": socket.gethostname(),
        "state": "MONITORED",
        "cpu_total": psutil.cpu_count(logical=True) or 0,
        "cpu_usage_percent": round(RECENT.rates().get("cpu", 0.0), 2),
        "memory_usage_percent": round(metrics_history.memory_percent(), 2),
        "mem_total_mb": int(memory.total / 1024 / 1024),
        "gpu_total": len(gpus),
        "boot_time": datetime.fromtimestamp(psutil.boot_time()).astimezone().isoformat(timespec="seconds"),
    }


STORAGE_CONDITIONS = {"ok": "linked", "spare": "linked", "back": "warn", "part": "warn", "away": "down"}


def names_of(row: dict[str, Any]) -> set[str]:
    """The same server can be known by its Slurm name, its host name and its address."""
    return {str(row.get(key) or "").split(".")[0] for key in ("name", "hostname")} | {str(row.get("addr") or "")} - {""}


def answers_of(names: dict[str, str] | None) -> dict[str, bool]:
    """Address of a server -> whether any of its exporters answers now."""
    answers: dict[str, bool] = {}
    afar = LOOKED.get("afar") or set()
    for row in prom_series_value("max by (instance, job) (up)" if afar else "max by (instance) (up)") if names else ():
        if (str(row["metric"].get("job") or ""), str(row["metric"].get("instance") or "")) in afar:
            continue
        for address in {host_of_instance(row["metric"]), str(row["metric"].get("instance") or "")}:
            answers[address] = answers.get(address, False) or bool(row["value"])
    return answers


def seconds_since(moment: Any) -> int | None:
    """How long ago a time was that Slurm tells. It says "None" or "Unknown" when it does not know it."""
    try:
        return max(int(time.time() - datetime.strptime(str(moment), "%Y-%m-%dT%H:%M:%S%z").timestamp()), 0)
    except ValueError:
        return None


# Slurm has switched this node off to save power. It wakes it up when a job needs it.
ASLEEP = re.compile(r"POWER(ED|ING)_DOWN|\bPOWER\b", re.I)


def is_resting(state: str) -> bool:
    return alerts.is_planned(state) or ASLEEP.search(state) is not None


STARTING = re.compile(r"POWER(ING)?_UP|REBOOT_ISSUED", re.I)


def add_uptime(rows: list[dict[str, Any]], names: dict[str, str] | None, usage: dict[str, dict[str, float]], answers: dict[str, bool]) -> None:
    """Whether each server itself is on, and for how long. None: nobody can tell.

    That is another question than the one that Slurm answers. When only its program on a node has stopped, it calls the node down, and the
    server runs on all the same.
    """
    own = socket.gethostname().split(".")[0]
    asked: dict[str, set[str]] = {}  # Name or address of a server -> its exporters. Made once, not for every server again.
    for host, name in (names or {}).items():
        if host in answers:
            asked.setdefault(host, set()).add(host)
            asked.setdefault(name, set()).add(host)
    for row in rows:
        here, state = names_of(row), str(row.get("state") or "")
        measured_here = next((usage[name] for name in (row.get("measured_as"), *sorted(here)) if name in usage), {})
        seconds = measured_here.get("uptime_seconds")
        heard = {answers[host] or server_answered(host) for name in here for host in asked.get(name, ())}
        kind = row.get("kind")
        there = state in {"ok", "spare", "back", "part"} if kind == "storage" else state == "MONITORED" if kind else alerts.node_condition(state) != "down" and not STARTING.search(state)
        if own in here:
            on, seconds = True, int(time.time() - psutil.boot_time())
        elif seconds is not None or True in heard:
            on = True
        elif ASLEEP.search(state):
            on = False
        elif there:
            on, seconds = True, seconds_since(row.get("boot_time"))
        else:
            on = False if heard else None
        row.update(on=on, uptime_seconds=seconds)


def beside_slurm(rows: list[dict[str, Any]], names: dict[str, str] | None, usage: dict[str, dict[str, float]], storage: dict[str, Any], answers: dict[str, bool]) -> list[dict[str, Any]]:
    """The servers that are no nodes of Slurm: those of the storage, others that Prometheus asks, and this one."""
    places: dict[str, int] = {}  # What a node may be called -> where it stands in the list.
    for place, row in enumerate(rows):
        for name in names_of(row):
            places.setdefault(name, place)
    known, own = set(places), socket.gethostname().split(".")[0]
    found = []
    for server in storage_servers(storage):
        about = {key: server[key] for key in ("state", "roles", "version", "disks")}
        names_here = {server["name"], server["address"]} - {""}
        nodes_here = [places[name] for name in names_here if name in places]
        if nodes_here:
            rows[min(nodes_here)]["storage"] = about  # One server can do both.
            continue
        known |= names_here
        measured_as = next((name for name in (server["name"], *((names or {}).get(host) for host in names_here)) if name in usage), server["name"])
        found.append({"name": server["name"], "addr": server["address"], "kind": "storage", "state": server["state"], "storage": about, "measured_as": measured_as, **(own_server_row() if server["name"] == own else {}), **usage.get(measured_as, {}), "gpu_total": 0})
        found[-1].update(name=server["name"], state=server["state"])
    for host, name in (names or {}).items():
        # A server that Prometheus no longer asks was taken away. One that does not answer is down.
        if not {name, host} & known and host in answers:
            known.add(name)
            found.append({"name": NAMING.in_lists(name), "hostname": name, "addr": host, "kind": "watched", "state": "MONITORED" if answers[host] else "SILENT" if server_answered(host) else "DOWN", "gpu_total": 0, **usage.get(name, {})})
    # While Prometheus does not answer, those that it asked are still there. How they are is only known of those that the live view hears.
    for host, name in asked_before().items() if not answers else ():
        if not {name, host} & known and name != own:
            known.add(name)
            found.append({"name": NAMING.in_lists(name), "hostname": name, "addr": host, "kind": "watched", "state": "MONITORED" if LIVE.hears(NAMING.in_lists(name)) else "UNKNOWN", "gpu_total": 0})
    # A container that does not share the network of the server is named after its id.
    if own not in known and not re.fullmatch(r"[0-9a-f]{12}", own):
        found.append({**own_server_row(), "name": own, "kind": "self"})
    return found


def add_spaces(rows: list[dict[str, Any]]) -> None:
    """How full the disks of each server were in the last look."""
    servers = SPACES["servers"] if time.monotonic() - SPACES["at"] < 10 * SPACES_SECONDS else {}
    for row in rows:
        row["spaces"] = next((servers[name] for name in (row.get("measured_as"), *sorted(names_of(row))) if name in servers), [])


def every_server() -> dict[str, Any]:
    """The nodes of Slurm, the other servers and the storage. Slurm may be away: the others are still there."""
    usage, error = node_exporter_usage_by_name(), ""
    try:
        rows = slurm_node_rows(usage)
    except HTTPException as exc:
        rows, error = [], str(exc.detail)
    storage, names = storage_view(), hardware_names()
    answers = answers_of(names)
    others = beside_slurm(rows, names, usage, storage, answers)
    add_own_use(rows)
    add_uptime(rows + others, names, usage, answers)
    add_sizes(rows, others)
    add_card_use(rows + others, names)
    add_spaces(rows + others)
    return {"nodes": rows, "others": others, "storage": storage, "error": error}


def add_own_use(rows: list[dict[str, Any]]) -> None:
    """This server can be a node of Slurm that no program for Prometheus measures. D-aquila does it itself."""
    own = socket.gethostname().split(".")[0]
    row = next((row for row in rows if own in names_of(row)), None)
    if row and row.get("cpu_usage_percent") is None and row.get("memory_usage_percent") is None:
        here = own_server_row()
        row.update({key: here[key] for key in ("cpu_usage_percent", "memory_usage_percent")})


def add_card_use(rows: list[dict[str, Any]], names: dict[str, str] | None) -> None:
    """How busy the graphics cards of each server are, and how many of them work. What Slurm gave to jobs is another number, and not every cluster has Slurm."""
    found = cards_now(names)
    for row in rows:
        cards = next((found[name] for name in keys_of(row) if found.get(name)), {})
        usage = [card["usage"] for card in cards.values() if card.get("usage") is not None]
        if usage:
            row["gpu_usage_percent"], row["gpu_busy"] = round(sum(usage) / len(usage), 1), sum(value > 0 for value in usage)


def keys_of(row: dict[str, Any]) -> list[str]:
    """What the others may call this server, the likeliest first."""
    return list(dict.fromkeys(filter(None, (disks.short(row["name"]), str(row.get("hostname") or "").split(".")[0], str(row.get("addr") or "")))))


def hardware_servers() -> list[dict[str, Any]]:
    everything = nodes()
    rows, others = everything["nodes"], everything.get("others") or []
    names = hardware_names()
    facts = hardware_facts(names or {})
    watts_of = server_watts(names)
    gpus = cards_now(names, socket.gethostname().split(".")[0] in set().union(*map(names_of, rows + others)))
    servers = {row["name"]: {**row, "kind": "windows" if IS_WINDOWS else "slurm"} for row in rows} | {row["name"]: row for row in others}

    def of(table: dict[str, Any], row: dict[str, Any]) -> Any:
        return next((table[key] for key in keys_of(row) if table.get(key)), None)

    result = []
    boxes = disks_view() or []
    at_host: dict[str, list[dict[str, Any]]] = {}
    for box in boxes:
        at_host.setdefault(box["host"], []).append(box)
    placed: set[str] = set()
    cards_there = {card["model"] for cards in gpus.values() for card in cards.values() if card["model"]}
    for row in servers.values():
        fact, cards, its_boxes = of(facts, row) or {}, of(gpus, row) or {}, of(at_host, row) or []
        cards = [{"index": index, **cards[index]} for index in sorted(cards, key=hardware.natural)]
        total = max(int(row.get("gpu_total") or 0), len(cards))
        named = re.search(r"gpu:([^:,(\s]*[a-z][^:,(\s]*)", str(row.get("gres") or ""), re.I)
        gpu_model = next((card["model"] for card in cards if card["model"]), "") or gpu_makers.whole_name(named.group(1) if named else "", cards_there)
        vendor, model = fact.get("vendor", ""), fact.get("model", "")
        units, units_from = hardware.height_of(vendor, model, total, gpu_model)
        whole_power, gpu_power = of(watts_of, row), sum(card.get("watts") or 0 for card in cards)
        state = str(row.get("state") or "")
        if row["kind"] == "storage":
            condition = STORAGE_CONDITIONS.get(state, "unknown")
        else:
            condition = "watched" if state in {"MONITORED", "SILENT"} else "unknown" if state == "UNKNOWN" and row["kind"] == "watched" else alerts.node_condition(state)
        by_name, switch = hardware.rack_of_name(row["name"]), HARDWARE_FACTS["switches"].get(row["name"])
        result.append(
            {
                "name": row["name"],
                "kind": row["kind"],
                "known_as": keys_of(row),
                "state": state,
                "condition": condition,
                "storage": row.get("storage"),
                "reason": "" if row.get("reason") in (None, "(null)") else str(row["reason"]),
                "partitions": row.get("partitions") or "",
                "vendor": vendor,
                "model": model,
                "virtual": hardware.is_virtual(vendor, model),
                "units": units,
                "units_from": units_from,
                "cpu_total": row.get("cpu_total") or 0,
                "cpu_alloc": row.get("cpu_alloc") or 0,
                "cpu_usage_percent": row.get("cpu_usage_percent"),
                "memory_usage_percent": row.get("memory_usage_percent"),
                "mem_total_mb": row.get("mem_total_mb") or 0,
                "measured_size": {key: fact.get(key) or 0 for key in ("cores", "memory_mb")},
                "gpu_total": total,
                "gpu_alloc": row.get("gpu_alloc") or 0,
                "gpu_slices": row.get("gpu_slices"),
                "gpu_model": gpu_model,
                "gpus": [{key: card.get(key) for key in ("index", "usage", "temp", "watts")} for card in cards],
                "disks": fact.get("disks"),
                "disks_hidden": list(dict.fromkeys(card["card"] for card in of(DISKS_HIDDEN["servers"], row) or [])),
                "watts": whole_power or round(gpu_power) or None,
                "watts_from": "server" if whole_power else "gpu" if gpu_power else "",
                "boot_time": row.get("boot_time") or "",
                "on": row.get("on"),
                "uptime_seconds": row.get("uptime_seconds"),
                "inside": inside_of(row),
                "serial": fact.get("serial") or "",
                "versions": {**(fact.get("versions") or {}), **({"slurm": row["version"]} if row.get("version") else {})},
                "group": {"name": by_name[0], "from": "name"} if by_name else {"name": switch, "from": "switch"} if switch else None,
                "seat": by_name[1] if by_name else None,
                "boxes": [box for box in its_boxes if box["inside"]],
            }
        )
        result += [hardware.shelf({**box, "host": row["name"]}, result[-1]["group"]) for box in its_boxes if not box["inside"]]
        placed.update(box["id"] for box in its_boxes)
    # Arrays with controllers of their own, and shelves at a server that nobody knows here.
    return [*result, *(hardware.shelf({**box, "host": ""}, None) for box in boxes if not box["inside"] and box["id"] not in placed)]


def saved_racks(layout: dict[str, Any]) -> list[dict[str, Any]]:
    # The rack of a new installation is an example, nobody measured it.
    racks = layout.get("racks") or []
    return [] if racks == default_facility_layout()["racks"] else racks


def rack_layout() -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]], dict[str, str]]:
    layout = RUNTIME_CONFIG.get("facility_layout") or default_facility_layout()
    devices = [row for row in layout.get("devices") or [] if isinstance(row, dict)]
    return layout, saved_racks(layout), devices, hardware.clean_labels(layout.get("labels"))


def in_the_racks() -> list[dict[str, Any]]:
    return [*hardware_servers(), *devices_in_racks()]


def devices_in_racks() -> list[dict[str, Any]]:
    """The switches and power devices as things in a rack. A power unit stands upright behind the servers and takes the place of none."""
    devices = []
    for row in gear_view():
        if row["kind"] == gear.PDU or not (row["reach"] == "ok" or row.get("model") or row["kind"] != gear.OTHER):  # Of a new one nobody knows what it is.
            continue
        by_name, power = hardware.rack_of_name(row["name"]), row["kind"] in {gear.UPS, gear.ATS}
        units, units_from = hardware.device_units(row.get("model") or "", 2 if row["kind"] == gear.UPS else 1, row["sockets"], len(row.get("serials") or []) + 1)
        devices.append({
            **hardware.NO_SERVER, "kind": hardware.GEAR, "name": row["id"], "called": row["name"], "host": "", "vendor": row.get("maker") or "", "model": row.get("model") or "", "units": units, "units_from": units_from, "disks": 0, "boxes": [],
            "group": {"name": by_name[0], "from": "name"} if by_name else None, "seat": by_name[1] if by_name else None, "near": row["near"], "high": not power, "condition": gear.condition(row), "gear": gear.for_the_racks(row),
        })
    return devices


def hardware_view(servers: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    servers = in_the_racks() if servers is None else servers  # First, because a server can get its name here.
    _layout, racks, devices, labels = rack_layout()
    shown = hardware.arrange(servers, racks, devices)
    for rack in shown:
        inside = [server for server in servers if server["rack"] == rack["id"] and server["kind"] != hardware.GEAR]
        measured = [server for server in inside if server["watts"]]
        rack["watts"], rack["meters"] = sum(server["watts"] for server in measured) or None, len(measured)
        rack["watts_from"] = "server" if measured and len(measured) == len(inside) and all(server["watts_from"] == "server" for server in inside) else "part" if measured else ""
    for server in servers:
        server["label"] = labels.get(server["name"]) or server.get("called") or server["name"]
    # Everybody may see the racks. Serial numbers and versions are for those who look after the servers.
    hidden = {"group", "seat", "serial", "versions", "known_as", "near", "high"}
    return {
        "servers": [{**{key: value for key, value in server.items() if key not in hidden}, "boxes": [short_box(box) for box in server.get("boxes") or []]} for server in servers],
        "racks": shown,
        "version": hardware.version_of(racks, devices, labels),
    }


def short_box(box: disks.Box) -> dict[str, Any]:
    """A box for the page. A thousand disks are many, so nothing is told that nobody knows."""
    kept = {key: box[key] for key in ("id", "inside", "called", "vendor", "model", "shape", "looked")}
    return {**kept, "slots": [{key: value for key, value in bay.items() if value not in (None, "")} for bay in box["slots"]]}


def without_secrets(view: dict[str, Any]) -> dict[str, Any]:
    """The same racks for everybody who only looks: without the serial numbers of the disks, and without what goes on inside the servers."""
    def plain(box: dict[str, Any]) -> dict[str, Any]:
        return {**box, "slots": [{key: value for key, value in bay.items() if key != "serial"} for bay in box["slots"]]}

    return {**view, "servers": [{**server, "inside": None, "boxes": [plain(box) for box in server["boxes"]]} for server in view["servers"]]}


class RackLayoutRequest(BaseModel):
    version: str = Field(max_length=64)
    racks: list[dict[str, Any]] | None = Field(default=None, max_length=hardware.MOST_RACKS)
    # Every server on the screen and where it was shown. "pinned" is false for those that nobody moved.
    servers: list[dict[str, Any]] = Field(default_factory=list, max_length=20000)
    labels: dict[str, str] = Field(default_factory=dict, max_length=20000)
    before: dict[str, Any] | None = None


# Everybody can look at the racks, and every open page asks again after 15 seconds. They share one answer
# for a moment, so that many readers do not mean many questions to Slurm and Prometheus.
RACKS_SHARED: dict[str, Any] = {"at": 0.0, "answer": {}}
RACKS_SHARED_SECONDS = 5
RACKS_LOCK = threading.Lock()


@app.get("/api/hardware")
def get_hardware(username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> Response:
    user = session_user(username)
    require_permission(user, "racks.view")
    with RACKS_LOCK:
        if not RACKS_SHARED["answer"] or time.monotonic() - RACKS_SHARED["at"] > RACKS_SHARED_SECONDS:
            view = hardware_view()
            RACKS_SHARED["answer"] = {True: JSONResponse(view).body, False: JSONResponse(without_secrets(view)).body}
            RACKS_SHARED["at"] = time.monotonic()
        return Response(RACKS_SHARED["answer"][has_permission(user, "ops.view")], media_type="application/json")


def forget_shared_racks() -> None:
    """The next reader sees what was just changed."""
    with RACKS_LOCK:
        RACKS_SHARED["answer"] = {}


def rename_servers(names: dict[str, str]) -> None:
    """A server that is known by another name from now on, instead of its address for example, keeps its place, its dates and what was written about it."""
    def renamed(rows: list[Any], key: str) -> list[Any]:
        there = {row[key] for row in rows if row.get(key)} - names.keys()
        return [{**row, key: names[row[key]]} if row.get(key) in names else row for row in rows if names.get(row.get(key)) not in there]

    with SETTINGS_LOCK:
        layout, _racks, devices, labels = rack_layout()
        upkeep_now = upkeep_settings()
        warranty = [row for row in upkeep_now["warranty_inventory"] if isinstance(row, dict)]
        moved = {**layout, "devices": renamed(devices, "name"), "labels": {names.get(name, name): label for name, label in sorted(labels.items(), key=lambda item: item[0] not in names)}}
        dated = {**upkeep_now, "warranty_inventory": renamed(warranty, "node")}
        plans = planned.checked(RUNTIME_CONFIG.get("planned_work"))
        work = planned.renamed(plans, names)
        notes = RUNTIME_CONFIG.get("server_notes") or {}
        written = {names.get(name, name): note for name, note in sorted(notes.items(), key=lambda item: item[0] not in names)}
        changed = (moved["devices"], moved["labels"], dated["warranty_inventory"], work, written) != (devices, labels, warranty, plans, notes)
        if changed:
            RUNTIME_CONFIG.update(facility_layout=moved, admin_lifecycle=dated, planned_work=work, server_notes=written)
            save_runtime_config()
    if changed:
        # Without the lock: whoever asks for the racks holds it while the servers are looked up, and that leads here.
        RACKS_SHARED["at"] = -math.inf


@app.post("/api/hardware/layout")
def set_hardware_layout(request: RackLayoutRequest, username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    user = session_user(username)
    if not has_permission(user, "racks.arrange"):
        raise HTTPException(status_code=403, detail="랙 배치와 서버 이름은 관리자만 바꿀 수 있습니다.")
    if request.before is not None:
        request = layout_after_others(request)
    servers = in_the_racks()
    with changing_settings("facility_layout"):
        done = keep_layout(request, servers)
    forget_shared_racks()
    audit("racks.arrange", user, done, "ok")
    return hardware_view(servers)


def layout_after_others(request: RackLayoutRequest) -> RackLayoutRequest:
    """The same for the racks, whose version tells whether anybody changed them at all."""
    if request.version == hardware.version_of(*rack_layout()[1:]):
        return request
    view = hardware_view()
    try:
        kept, places = hardware.check_layout(request.racks or [], request.servers)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    pinned = {str(server["name"]) for server in request.servers if server.get("pinned")}
    mine = {
        "racks": None if request.racks is None else [{"id": rack["id"], "name": rack["name"], "units": rack["units"], "pdu_watts": rack["watts_max"]} for rack in kept],
        "servers": [{**place, "pinned": place["name"] in pinned} for place in places], "labels": hardware.clean_labels(request.labels),
    }
    values, clashes = forms.join_racks(mine, request.before, forms.rack_form(view))
    if clashes:
        raise forms.Clash(clashes, values, lambda: view)
    return RackLayoutRequest(version=view["version"], **values)


def keep_layout(request: RackLayoutRequest, servers: list[dict[str, Any]]) -> dict[str, int]:
    layout, racks, devices, labels = rack_layout()
    if request.version != hardware.version_of(racks, devices, labels):
        raise HTTPException(status_code=409, detail="그사이에 다른 사람이 랙 배치를 바꿨습니다. 편집을 취소하고 새 배치를 확인한 뒤 다시 시도하세요.")
    # Places and names of servers that were not on the screen, such as one that is away for repair, are kept.
    names = {str(server.get("name") or "") for server in request.servers}
    away = [row for row in devices if row.get("name") not in names]
    try:
        kept, places = hardware.check_layout(request.racks if request.racks is not None else racks, request.servers)
        labels = hardware.check_labels({**{name: label for name, label in labels.items() if name not in names}, **request.labels}, names)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if request.racks is not None:
        # Rooms and other fields of a rack, which earlier versions had on a screen of their own, stay.
        before = {str(rack.get("id")): rack for rack in layout.get("racks") or [] if isinstance(rack, dict)}
        racks = [{**before.get(rack["id"], {}), "id": rack["id"], "name": rack["name"], "units": rack["units"], "pdu_watts": rack["watts_max"]} for rack in kept]
        layout = {**layout, "racks": racks}
    pinned = {str(server["name"]) for server in request.servers if server.get("pinned")}
    chosen = [place for place in places if place["name"] in pinned]
    # What was on the screen is what stays: a server that would stand elsewhere after the change keeps its place too.
    trial = [dict(server) for server in servers]
    hardware.arrange(trial, racks, [*chosen, *away])
    stands = {server["name"]: {key: server[key] for key in ("name", "rack", "start_u", "units")} for server in trial}
    chosen = [place for place in places if place["name"] in pinned or stands.get(place["name"], place) != place]
    RUNTIME_CONFIG["facility_layout"] = {**layout, "devices": [*chosen, *away], "labels": labels}
    save_runtime_config()
    return {"racks": len(racks), "devices": len(chosen), "labels": len(labels)}


class ServerNameRequest(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    label: str = Field(default="", max_length=400)
    before: dict[str, Any] | None = None


@app.post("/api/servers/name")
def set_server_name(request: ServerNameRequest, username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    """The name under which D-aquila shows one server. The server keeps its own."""
    user = session_user(username)
    if not has_permission(user, "racks.arrange"):
        raise HTTPException(status_code=403, detail="랙 배치와 서버 이름은 관리자만 바꿀 수 있습니다.")
    everything = nodes()
    names = {row["name"] for row in everything["nodes"] + (everything.get("others") or [])} | {box["id"] for box in disks_view() or [] if not box["inside"]} | {device["id"] for device in gear_view()}
    if request.name not in names:
        raise HTTPException(status_code=404, detail="지금은 이 서버를 찾을 수 없습니다. 잠시 뒤에 다시 시도하세요.")
    with changing_settings("facility_layout"):
        layout, racks, devices, labels = rack_layout()
        before, now = hardware.version_of(racks, devices, labels), {"label": labels.get(request.name, "")}
        request = after_others(request, now, lambda: now)
        try:
            labels = hardware.check_labels({**labels, request.name: request.label}, names)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        RUNTIME_CONFIG["facility_layout"] = {**layout, "labels": labels}
        save_runtime_config()
    forget_shared_racks()
    audit("servers.name", user, {"server": request.name, "label": labels.get(request.name, "")}, "ok")
    return {"labels": labels, "before": before, "version": hardware.version_of(racks, devices, labels)}


def alert_events() -> dict[str, str]:
    """What can be told here. Jobs and approvals only happen where D-aquila has them, and Windows has neither Slurm nor Prometheus."""
    if IS_WINDOWS:
        events = {kind: alerts.PROBLEMS[kind] for kind in ON_WINDOWS}
    else:
        events = alerts.PROBLEMS if MODE.monitor else alerts.EVENTS
    others = connected_clusters()
    # Of the last switch that somebody takes out of the list, people still hear that its problem is over.
    devices_there = bool(typed_gear()) or any(gear.is_gear(item.get("server")) for item in list(WATCHER.problems.items.values()))
    still = {item["kind"] for item in list(WATCHER.problems.items.values())}
    asked_for = {
        "cluster.silent": bool(others), "cluster.problem": any(row.get("tell") for row in others), **dict.fromkeys((gear.POWER_KIND, gear.FAILED_KIND, gear.DOWN_KIND), devices_there),
        **dict.fromkeys(services.KINDS, bool(typed_services() or still & set(services.KINDS))), **dict.fromkeys(tasks.KINDS, bool(typed_tasks() or still & set(tasks.KINDS))),
        **dict.fromkeys(kube.KINDS, bool(typed_kubernetes() or still & set(kube.KINDS))),
    }
    return {kind: words for kind, words in events.items() if asked_for.get(kind, True)}


def alert_limits() -> alerts.Limits:
    """From where on something is a problem, as an administrator chose it."""
    chosen = (RUNTIME_CONFIG.get("alert_channels") or {}).get("limits")
    chosen = chosen if isinstance(chosen, dict) else {}
    # Somebody may have written into the file. A limit that nothing reaches would silence the alarms.
    given = {name: int(chosen[name]) for name, (least, most) in alerts.LIMITS.items() if isinstance(chosen.get(name), (int, float)) and least <= chosen[name] <= most}
    (least, most), own = alerts.LIMITS["storage"], RUNTIME_CONFIG.get("storage_limits")
    # False would count as 0, and that silences the alarm.
    places = {place: int(value) for place, value in own.items() if type(value) in {int, float} and (value == 0 or least <= value <= most)} if isinstance(own, dict) else {}
    return alerts.Limits(**given, places=places)


def alert_problems() -> list[str]:
    return [kind for kind in alerts.PROBLEMS if kind in alert_events()]


def alarms_in_use() -> list[str]:
    """The ways in which somebody hears of a problem."""
    here = set(alert_problems())
    return [way.id for way in ways.of(RUNTIME_CONFIG.get("alert_channels") or {}) if here & set(way.kinds)]


def names_of_ways() -> dict[str, str]:
    return {way.id: alerts.name_of(way) for way in ways.of(RUNTIME_CONFIG.get("alert_channels") or {})}


def unheard_problems() -> list[str]:
    """The kinds of problems of which nobody hears, whatever the reason."""
    return ways.unheard(RUNTIME_CONFIG.get("alert_channels") or {}, alert_problems(), alerts.CAN_BE_URGENT)


def lost_problems() -> list[str]:
    """Those among them that somebody wants to hear of, because they are switched on."""
    wanted = set((RUNTIME_CONFIG.get("alert_channels") or {}).get("enabled_events") or [])
    return [kind for kind in unheard_problems() if kind in wanted]


def ways_in_use() -> dict[str, str]:
    """What every way that is set up is used for: "all" or "urgent" problems, "events" when it only hears of what people do, or "" for nothing."""
    channels = RUNTIME_CONFIG.get("alert_channels") or {}
    problems, events = set(alert_problems()), set(alert_events())
    # What people do is never urgent, and only the usual ways tell it.
    return {way.id: ("urgent" if way.urgent else "all") if problems & set(way.kinds) else "events" if events & set(way.kinds) and not way.urgent and not way.called else "" for way in ways.of(channels)}


def alert_settings(user: str | None) -> dict[str, Any]:
    channels = dict(RUNTIME_CONFIG.get("alert_channels") or {})
    status = WATCHER.status()
    channels["marks"] = secret_marks(channels) if has_permission(user, "alerts.manage") else {}
    # What opens a door goes in, but never out again.
    for secret in ("smtp_password", "telegram_token"):
        channels[f"{secret}_set"] = bool(channels.pop(secret, ""))
    if not has_permission(user, "alerts.manage"):
        for key in ("webhook_url", "slack_webhook_url", "teams_webhook_url", "smtp_username", "alive_url"):
            channels[key] = ""
        channels.update(telegram_chats=[], next_name="", next_mails=[], next_chats=[], places={})
        status = {**status, "next": None, "looks": {}}  # They say which address or chat was refused.
    channels["enabled_events"] = [event for event in channels.get("enabled_events") or [] if event in alert_events()]
    return {
        "alert_channels": channels, "in_use": alarms_in_use(), "ways": ways_in_use(), "events": alert_events(), "problem_events": alert_problems(),
        "urgent_events": [kind for kind in alert_problems() if kind in alerts.URGENT], "status": status, "lost": lost_problems(),
        "warranty_ways": [way.id for way in ways.of(RUNTIME_CONFIG.get("alert_channels") or {}) if "warranty.ends" in way.kinds and not way.urgent],
        "groups": [{"id": name, "name": label, "kinds": here} for name, (label, kinds) in ways.GROUPS.items() if (here := [kind for kind in kinds if kind in alert_problems()])],
        "drill": {"to": drill.receivers(told_here()), "now": WATCHER.drill.shown(), "last": WATCHER.drill.before(), "next": bool(hears.ways_to_next(told_here()))} if WATCHER.drill and has_permission(user, "alerts.manage") and set(drill.KINDS) & set(alert_problems()) else None,
        "limits": {name: {"value": getattr(alert_limits(), name), "usual": usual, "least": alerts.LIMITS[name][0], "most": alerts.LIMITS[name][1]} for name, usual in alerts.Limits().numbers().items()},
    }


# What everybody hears of: whatever keeps jobs and files from working. All the rest is for people who look after the servers.
FOR_EVERYBODY = {"node.down", "node.drain", "slurm.down", "server.down", "storage.down", "disk.full"}


@app.get("/api/problems")
def problems_now(username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    """What is wrong now, as the alarms see it: the screens and the alarms speak of the same. looked is None before the first look at the cluster."""
    return shown_problems(looker(username))


def shown_problems(user: str | None) -> dict[str, Any]:
    now = WATCHER.time()
    rows, mine = WATCHER.problems.now(now), has_permission(user, "ops.view")
    staff = mine and not screens.is_screen(user)  # A television shows every problem, but not who planned or paused what.
    if not mine:  # Who works here, and on what, is not for everybody.
        rows = [{**row, "taken": None} for row in rows if row["kind"] in FOR_EVERYBODY]
    plans = planned.shown(RUNTIME_CONFIG.get("planned_work"), now, SERVER_ZONE)
    works = [plan for plan in plans if plan["now"] and now < plan["now"]["end"]]
    # Which service or folder it is about: somebody can say that nobody has to watch it.
    rows = [{**row, "thing": thing[0].what} if (thing := inside.thing_of(row["key"])) and thing[0].what else row for row in rows]
    limits, change = alert_limits(), has_permission(user, "alerts.manage")
    # The page has its colours from these. The limit of a storage that is gone colours nothing, and only who can take it back gets to see it.
    places = limits.places if change else {place: limit for place, limit in limits.places.items() if seen_now(place)}
    return {
        "looked": WATCHER.looked, "problems": rows, "limits": {**limits.numbers(), "places": places},
        "own_limits": own_limits(limits) if limits.places and change else [], "pauses": WATCHER.pauses.now(now) if staff else [], "may": mine and has_permission(user, "alerts.care"),
        "unwatched": [{"server": row["server"], "what": row["what"]} for row in unwatched()] if staff else [],
        "drill": WATCHER.drill.shown() if staff and WATCHER.drill else None,  # No row among the problems, so that nothing counts it.
        "plans": plans if staff else [], "zone": time_zone_name(),
        # Everybody may know that somebody works on the servers, so that nobody wonders why one is away.
        "work": {"until": max(plan["now"]["end"] for plan in works), "all": any(not plan["servers"] for plan in works)} if works else None,
    }


def carer(username: str | None) -> str | None:
    """Who may take problems and pause messages. The names of the servers and of the others are part of the answer."""
    user = session_user(username)
    require_permission(user, "ops.view")
    require_permission(user, "alerts.care")
    return user


@app.post("/api/problems/take")
def take_problem(request: TakeRequest, username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    """Somebody looks after a problem, or does not any more. When two press at the same time, the first one has it."""
    user = carer(username)
    title = next((row["title"] for row in WATCHER.problems.now() if row["key"] == request.key), "")
    if not WATCHER.problems.take(request.key, (user or "D-aquila") if request.on else None, WATCHER.time()):
        raise HTTPException(status_code=404, detail="이미 끝난 장애입니다.")
    audit("alerts.take" if request.on else "alerts.release", user, {"name": title, "key": request.key}, "ok")
    return shown_problems(user)


@app.post("/api/drill")
def start_drill(request: DrillRequest, username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    """A made-up failure of this server, told on the real ways. Who gets a message stood on the page, and has not changed since then."""
    user = session_user(username)
    require_permission(user, "alerts.manage")
    everything, wanted, now = nodes(), care.one_name(request.server), WATCHER.time()
    server = next((row["name"] for row in everything["nodes"] + (everything.get("others") or []) if wanted in map(care.one_name, names_of(row))), "") if wanted else ""
    if not server:
        raise HTTPException(status_code=404, detail="지금은 이 서버를 찾을 수 없습니다. 잠시 뒤에 다시 시도하세요.")
    to = drill.receivers(told_here())
    try:
        drill.can_begin(server, WATCHER.problems.hushed(now)(server), {row["server"] for row in WATCHER.problems.now(now)}, to, request.to)
        WATCHER.drill.start(server, f"{server} 서버 응답 없음", user or "D-aquila", to, now)
    except drill.Refused as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    audit("drill.start", user, {"name": server, "channels": [row["name"] or row["id"] for row in to]}, "ok")
    return alert_settings(user)


@app.post("/api/drill/take")
def take_drill(username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    user = carer(username)
    if not WATCHER.drill.take(user or "D-aquila", WATCHER.time()):
        raise HTTPException(status_code=404, detail="이미 끝난 훈련입니다.")
    audit("drill.take", user, {"name": (WATCHER.drill.now or WATCHER.drill.last or {}).get("server", "")}, "ok")
    return shown_problems(user)


@app.post("/api/drill/stop")
def stop_drill(username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    user, server = carer(username), (WATCHER.drill.now or {}).get("server", "")
    if not WATCHER.drill.stop():
        raise HTTPException(status_code=404, detail="이미 끝난 훈련입니다.")
    audit("drill.stop", user, {"name": server}, "ok")
    return shown_problems(user)


def name_to_pause(wanted: str) -> str:
    """The name of a server as the lists have it. A name that nobody knows would silence nothing, and nobody would notice."""
    if not wanted:
        return ""
    name = care.one_name(wanted)
    known = {care.one_name(row["server"]): row["server"] for row in WATCHER.problems.now() if row["server"]}
    if name not in known:
        known = servers_to_pause()
    if not name or name not in known:
        raise HTTPException(status_code=404, detail="지금은 이 서버를 찾을 수 없습니다. 잠시 뒤에 다시 시도하세요.")
    return known[name]


def servers_to_pause() -> dict[str, str]:
    everything = nodes()
    known = {care.one_name(box["id"]): box["id"] for box in [*(box for box in disks_view() or [] if not box["inside"]), *gear_view()]}
    return known | {care.one_name(other): row["name"] for row in everything["nodes"] + (everything.get("others") or []) for other in names_of(row)}


@app.post("/api/problems/pause")
def pause_alerts(request: PauseRequest, username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    """Nobody is told of what begins at this server, or anywhere, until then. The screens show it all the same."""
    user, now = carer(username), time.time()
    if not now < request.until <= now + care.LONGEST + 60:  # Not a number is neither.
        raise HTTPException(status_code=422, detail="알림은 최대 30일 동안 멈출 수 있습니다.")
    server = name_to_pause(request.server)
    began = WATCHER.time()  # The page reckons by the clock of the server, however wrong that is.
    row = WATCHER.pauses.add(server, began + request.until - now, user or "D-aquila", request.why, began)
    audit("alerts.pause", user, {"name": server, "until": datetime.fromtimestamp(row["until"]).astimezone().isoformat(timespec="minutes"), "why": row["why"]}, "ok")
    return shown_problems(user)


@app.post("/api/problems/resume")
def resume_alerts(request: ResumeRequest, username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    """Whoever is second finds the pause ended already, and that is what they wanted."""
    user = carer(username)
    row = WATCHER.pauses.end(request.id, WATCHER.time())
    if row:
        audit("alerts.resume", user, {"name": row["server"]}, "ok")
    return shown_problems(user)


def names_to_plan(request: PlanRequest, before: list[str]) -> list[str]:
    """The servers of a plan by the names that the lists have. before: those that the plan has already. One of them may just be away."""
    if request.everything:
        return []
    typed = hardware.expand_hosts(re.sub(r"\s+(?![^\[]*\])", ",", request.more.strip()), planned.MOST_SERVERS)
    if request.more.strip() and not typed:
        raise HTTPException(status_code=422, detail="적은 서버 이름을 알아볼 수 없습니다. gpu01, gpu02 또는 gpu[01-16]처럼 적으세요.")
    wanted = [*request.servers, *typed]
    if not wanted:
        raise HTTPException(status_code=422, detail="서버를 하나 이상 고르세요.")
    known = {care.one_name(name): name for name in before}
    if any(care.one_name(name) not in known for name in wanted):
        known |= servers_to_pause()
    unknown = [name for name in wanted if care.one_name(name) not in known]
    if unknown:
        raise HTTPException(status_code=404, detail=f"찾을 수 없는 서버가 있습니다: {', '.join(unknown[:5])}. 이름을 확인하세요.")
    return sorted({known[care.one_name(name)] for name in wanted}, key=hardware.natural)[:planned.MOST_SERVERS]


def change_plan(user: str | None, action: str, wanted: str, change: Callable[[dict[str, Any], float], dict[str, Any] | None]) -> dict[str, Any]:
    """change: gives the plan as it is from now on, or None when it is taken away."""
    now = WATCHER.time()
    with changing_settings("planned_work"):
        rows = planned.checked(RUNTIME_CONFIG.get("planned_work"))
        before = next((row for row in rows if row["id"] == wanted), None)
        if not before:
            raise HTTPException(status_code=404, detail="이 점검은 이미 지워졌습니다.")
        after = change(before, now)
        RUNTIME_CONFIG["planned_work"] = [after if row is before else row for row in rows if row is not before or after]
        save_runtime_config()
    follow_plans(now)
    audit(action, user, about_plan(after or before), "ok")
    return shown_problems(user)


def away_on_purpose() -> Callable[[str], bool]:
    """Tells for a server that is away whether somebody works on it, as a plan or a pause of the alarms says."""
    now = WATCHER.time()
    return planned.on_purpose(planned.worked(LEDGER, WATCHER.pauses.now(now), now), WATCHER.problems.now(now), now)


def follow_plans(now: float) -> None:
    """At once, and not only in the next round."""
    WATCHER.pauses.follow(planned.pauses(RUNTIME_CONFIG.get("planned_work"), now, SERVER_ZONE))


def about_plan(plan: dict[str, Any]) -> dict[str, Any]:
    return {"name": plan["name"], "servers": ", ".join(plan["servers"][:20]), "count": len(plan["servers"]), **{key: plan[key] for key in ("begin", "end", "repeat")}}


@app.post("/api/plans")
def save_plan(request: PlanRequest, username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    """Another plan, or a change of one that is here."""
    user = carer(username)
    find = lambda: next((row for row in planned.checked(RUNTIME_CONFIG.get("planned_work")) if row["id"] == request.id), None)  # noqa: E731
    servers = names_to_plan(request, (find() or {}).get("servers") or [])  # Before the lock: Slurm may take a while.
    now = WATCHER.time()
    with changing_settings("planned_work"):
        before = find()
        if request.id and not before:
            raise HTTPException(status_code=404, detail="이 점검은 이미 지워졌습니다.")
        rows = [row for row in planned.kept(planned.checked(RUNTIME_CONFIG.get("planned_work")), now, SERVER_ZONE) if row["id"] != request.id]
        if len(planned.shown(rows, now, SERVER_ZONE)) >= planned.MOST:
            raise HTTPException(status_code=422, detail=f"점검은 {planned.MOST}개까지 잡을 수 있습니다. 필요 없는 것을 먼저 지우세요.")
        try:
            plan = planned.wanted({**request.model_dump(include={"name", "repeat", "days", "nth", "begin", "end"}), "servers": servers}, before, user or "D-aquila", now, SERVER_ZONE)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        RUNTIME_CONFIG["planned_work"] = [*rows, plan]
        save_runtime_config()
    follow_plans(now)
    audit("plans.change" if before else "plans.add", user, about_plan(plan), "ok")
    return shown_problems(user)


@app.post("/api/plans/skip")
def skip_plan(request: PlanTimeRequest, username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    """One time of a plan that comes back is left out, or it is not left out after all."""
    user = carer(username)

    def change(plan: dict[str, Any], now: float) -> dict[str, Any]:
        row = next((row for row in planned.shown([plan], now, SERVER_ZONE) for time in (row["next"], row["left_out"]) if time and time["key"] == request.key), None)
        if not row:
            raise HTTPException(status_code=409, detail="그사이에 점검이 시작되었거나 바뀌었습니다. 목록을 다시 확인하세요.")
        return planned.left_out(plan, request.key, now, SERVER_ZONE, 0 if request.skip else None)

    return change_plan(user, "plans.skip" if request.skip else "plans.unskip", request.id, change)


@app.post("/api/plans/end")
def end_plan(request: ResumeRequest, username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    """The work was done earlier. Whoever is second finds it ended already."""
    return change_plan(carer(username), "plans.end", request.id, lambda plan, now: planned.ended(plan, now, SERVER_ZONE) or plan)


@app.post("/api/plans/remove")
def remove_plan(request: ResumeRequest, username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    return change_plan(carer(username), "plans.remove", request.id, lambda _plan, _now: None)


@app.post("/api/problems/ignore")
def ignore_thing(request: IgnoreRequest, username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    """Somebody stopped a service on purpose, or took a folder away. Nobody has to hear of it from now on, at this server or at all of them."""
    user, about = carer(username), inside.thing_of(request.key)
    if not about or not about[0].what or request.key not in WATCHER.problems.items:
        raise HTTPException(status_code=404, detail="이미 끝난 장애입니다.")
    thing, server = about
    if request.everywhere or inside.is_several(server):
        server = ""
    with changing_settings("unwatched"):
        others = [row for row in unwatched() if row["what"] != thing.what or (server and care.one_name(row["server"]) != care.one_name(server))]
        RUNTIME_CONFIG["unwatched"] = [*others, {"server": server, "what": thing.what}]
        save_runtime_config()
    # The next look finds the same. Until then the page would still show it.
    known = {key: inside.thing_of(key) for key in WATCHER.problems.known({thing.kind})}
    over = {key for key, its in known.items() if its and its[0] == thing and (inside.is_several(its[1]) and not server or is_unwatched(its[1], thing.what))}
    WATCHER.problems.update(alerts.Findings(gone=over), WATCHER.time())
    INSIDE["at"] = -math.inf
    audit("alerts.ignore", user, {"name": " ".join(filter(None, [server, thing.what]))}, "ok")
    return shown_problems(user)


@app.post("/api/problems/watch")
def watch_thing(request: WatchRequest, username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    """The other way round. Whoever is second finds it done already, and that is what they wanted."""
    user, gone = carer(username), {"server": request.server, "what": request.what}
    if gone in ({"server": row["server"], "what": row["what"]} for row in unwatched()):
        with changing_settings("unwatched"):
            RUNTIME_CONFIG["unwatched"] = [row for row in unwatched() if {"server": row["server"], "what": row["what"]} != gone]
            save_runtime_config()
        INSIDE["at"] = -math.inf
        audit("alerts.watch", user, {"name": " ".join(filter(None, gone.values()))}, "ok")
    return shown_problems(user)


@app.post("/api/problems/clear")
def clear_ended(request: ClearRequest, username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    """What was over by then leaves the list on the page of the troubles, for everybody. Nothing is deleted: the reports and the log have all of it."""
    user = session_user(username)
    require_permission(user, "ops.view")
    require_permission(user, "admin.manage")
    now = time.time()
    with changing_settings("troubles_cleared"):
        # What ended since the list came stays, as nobody has seen it there. Neither has anybody seen what is just ending: it may come back, and is on no list until it is sure.
        RUNTIME_CONFIG["troubles_cleared"] = {"until": min(request.until, now), "by": user or "", "at": now, "kept": WATCHER.problems.ending(request.until)} if request.until else {}
        save_runtime_config()
    audit("alerts.clear" if request.until else "alerts.unclear", user)
    return {"cleared": RUNTIME_CONFIG["troubles_cleared"] or None}


def seen_now(place: str) -> bool:
    """Whether the last look at the disks found this storage, by the name that its problems have."""
    return any(place in look["places"] for look in HOW_FULL.values())


def is_storage(place: str) -> bool:
    """Whether D-aquila sees it. Before the first look at the disks it asks for those of this server."""
    if seen_now(place):
        return True
    return place in {disk["mountpoint"] for disk in every_disk(and_silent=True)} | {item["folder"] or item["name"] for item in storage_view()["filesystems"]}


def own_limits(limits: alerts.Limits) -> list[dict[str, Any]]:
    """For the list where an administrator takes them back. gone: D-aquila does not see that storage any more. now: whose limit counts for it since its file server is measured.

    The page waits for this, so it goes by the last looks and asks no disk. Before the first one nobody can tell.
    """
    rows, moved = [], HOW_FULL["afar"]["moved"]
    for place, limit in sorted(limits.places.items(), key=lambda row: hardware.natural(row[0])):
        look = HOW_FULL["afar" if spaces.place_of(f"disk.full:{place}") else "here"]
        rows.append({"place": place, "limit": limit, "gone": look["at"] > -math.inf and place not in look["places"] and place not in moved, "now": moved.get(place, "")})
    return rows


@app.post("/api/storage/limit")
def set_storage_limit(request: StorageLimitRequest, username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    """From where on one storage is too full, where it is not the same as for all others."""
    user, (least, most) = session_user(username), alerts.LIMITS["storage"]
    require_permission(user, "alerts.manage")
    if request.limit and not least <= request.limit <= most:
        raise HTTPException(status_code=400, detail=f"저장 공간: {least}%부터 {most}%까지 적을 수 있습니다.")
    place = request.place
    there = place in alert_limits().places or is_storage(place)
    with changing_settings("storage_limits"):
        was = alert_limits()
        own = was.places
        if place not in own and not there:
            raise HTTPException(status_code=404, detail="지금은 이 저장 공간을 찾을 수 없습니다. 잠시 뒤에 다시 시도하세요.")
        now = {"limit": own.get(place)}
        request = after_others(request, now, lambda: now)
        RUNTIME_CONFIG["storage_limits"] = {**{name: value for name, value in own.items() if name != place}, **({} if request.limit is None else {place: request.limit})}
        save_runtime_config()
    # Whoever raises a limit above what was just measured does not wait for the next look. Everything else that is known stays until that look, which may not be able to tell.
    limits, used = alert_limits(), {key: value for look in HOW_FULL.values() if time.monotonic() - look["at"] < JUST_MEASURED for key, value in look["used"].items()}
    over = alerts.Findings(good=alerts.over_by_limit(place, used, was.at(place), limits.at(place))) if limits.at(place).storage else alerts.Findings(gone=alerts.full_keys(place))
    WATCHER.problems.update(over, WATCHER.time())
    SPACES["at"] = min(SPACES["at"], time.monotonic() - SPACES_SECONDS)  # Its numbers still count, but the next round asks again.
    REPORTS.forget()  # The limits are in every report.
    audit("alerts.limit", user, {"name": place, "limit": request.limit}, "ok")
    return shown_problems(user)


ALARM_ADDRESSES = {"teams_webhook_url": "Teams", "slack_webhook_url": "Slack", "webhook_url": "다른 프로그램", "page_url": "D-aquila", "alive_url": "살아 있다는 신호"}


LIMIT_NAMES = {"gpu": ("GPU 온도", "°C"), "storage": ("저장 공간", "%"), "room": ("서버실 온도", "°C")}


def read_limits(wanted: AlertLimits | None) -> dict[str, int]:
    for name, value in (wanted.model_dump() if wanted else {}).items():
        (least, most), (label, unit) = alerts.LIMITS[name], LIMIT_NAMES[name]
        if not least <= value <= most:
            raise HTTPException(status_code=400, detail=f"{label}: {least}{unit}부터 {most}{unit}까지 적을 수 있습니다.")
    return wanted.model_dump() if wanted else alert_limits().numbers()


# So that the page can tell whether somebody saved another password or token, without learning anything about it. Another key after every start.
SECRET_KEY, SECRETS = secrets.token_bytes(32), ("smtp_password", "telegram_token")


def secret_marks(channels: dict[str, Any]) -> dict[str, str]:
    marked = lambda text: hmac.new(SECRET_KEY, text.encode(), "sha256").hexdigest()[:16]
    return {name: f"{marked('start')}:{marked(str(channels.get(name) or ''))}" for name in SECRETS}


MAIL_ACCOUNT = ("smtp_host", "smtp_port", "smtp_username", "smtp_password", "smtp_from", "smtp_tls", "smtp_verify")
CHANGED_SECRET = "\0"  # In the place of one that this page did not see. It never leaves the server.


def alert_form_after_others(request: AlertChannelsRequest, user: str | None) -> AlertChannelsRequest:
    """A mail account and its password belong together, and so do a bot and its chats. The page knows no password, only whether it is another one."""
    if request.before is None:
        return request
    stored, was = RUNTIME_CONFIG.get("alert_channels") or {}, request.before.get("marks")
    mine, now = request.model_dump(exclude_unset=True, exclude={"before"}), {**alert_settings(user)["alert_channels"], "limits": alert_limits().numbers()}
    before, typed = dict(request.before), {name: mine.get(name) for name in SECRETS}
    for name, mark in secret_marks(stored).items():
        seen = str(was.get(name) or "") if isinstance(was, dict) else ""
        # A mark from before a restart says nothing.
        other = seen.partition(":")[0] == mark.partition(":")[0] and seen != mark
        before[name], now[name] = "", CHANGED_SECRET if other and typed[name] != stored.get(name) else ""
        if typed[name] == stored.get(name) if typed[name] else typed[name] is None and not stored.get(name):  # Both did the same.
            mine[name] = now[name] = ""
    for form in (mine, before, now):  # Without a sender, the account is the sender.
        if "smtp_username" in form:
            form["smtp_from"] = form.get("smtp_from") or form["smtp_username"]
    bot = [("telegram_token", "telegram_chats")] if now["telegram_token"] or mine.get("telegram_token", "") != "" else []
    join = forms.Join()
    places = [form.pop("places", None) for form in (mine, before, now)]
    values = join.fields(mine, before, now, together=[MAIL_ACCOUNT, *bot])
    if places[0] is not None:
        seen = {name: row for name, row in places[1].items() if isinstance(row, dict)} if isinstance(places[1], dict) else {}
        values["places"] = join.rows(places[0], seen, places[2] or {}, ("places",), whole=True)
    if join.clashes:
        for clash in join.clashes:
            if clash["at"]:  # The address of a place is no secret for whoever sees this form.
                continue
            clash["now"].update({name: "" for name in SECRETS if name in clash["now"]})
            clash["mine"].update({name: "typed" for name in SECRETS if clash["mine"].get(name)})
        raise forms.Clash(join.clashes, {key: value for key, value in values.items() if key not in SECRETS}, lambda: alert_settings(user))
    values.update({name: "" for name in SECRETS if values.get(name) == CHANGED_SECRET})
    return with_values(request, values)


def read_alert_form(request: AlertChannelsRequest) -> dict[str, Any]:
    stored = RUNTIME_CONFIG.get("alert_channels") or {}
    channels = {key: value.strip() if isinstance(value, str) and key != "smtp_password" else value for key, value in request.model_dump(exclude={"before"}).items()}
    if channels["page_url"] and "://" not in channels["page_url"]:
        channels["page_url"] = f"http://{channels['page_url']}"
    for key, label in ALARM_ADDRESSES.items():
        if channels[key] and not messages.is_web_address(channels[key]):
            raise HTTPException(status_code=400, detail=f"{label}: {messages.NO_ADDRESS}")
    channels["urgent_only"] = [name for name in messages.CHANNELS if name in channels["urgent_only"]]
    # The screen does not know the stored token either. None comes from the button that forgets it.
    channels["telegram_token"] = "" if channels["telegram_token"] is None else channels["telegram_token"] or stored.get("telegram_token") or ""
    channels["telegram_chats"] = list({chat["id"]: chat for chat in channels["telegram_chats"]}.values())
    channels["email_recipients"] = sorted(set(item.strip() for item in channels["email_recipients"] if item.strip()))
    channels["limits"] = read_limits(request.limits)
    for name in ("remind", "again", "next_name", "next_mails", "next_chats", "next_after", "quiet", "quiet_from", "quiet_to", "quiet_weekend", "calm", "places"):
        if channels[name] is None:
            channels[name] = complete_alert_channels(stored)[name]
    # The first one comes on the next Monday, and not at once.
    channels["calm_from"] = stored.get("calm_from", 0) if channels["calm"] == stored.get("calm") else WATCHER.time() if channels["calm"] else 0
    if channels["quiet"] and channels["quiet_from"] == channels["quiet_to"]:
        raise HTTPException(status_code=400, detail="아침까지 기다리는 시간의 시작과 끝이 같습니다. 서로 다른 시각을 고르세요.")
    channels["next_mails"] = sorted({item.strip() for item in channels["next_mails"] if item.strip()})
    if channels["again"] and channels["next_name"] and not channels["next_mails"] and not channels["next_chats"]:
        raise HTTPException(status_code=400, detail=f"{channels['next_name']} 님께 알릴 메일 주소나 텔레그램 대화방이 없습니다. 하나를 정하거나 이름을 지우세요.")
    if channels["again"] and not channels["next_name"] and (channels["next_mails"] or channels["next_chats"]):
        raise HTTPException(status_code=400, detail="한 사람에게 더 알리려면 그 사람의 이름도 적으세요. 필요 없으면 메일 주소와 대화방을 비우세요.")
    hidden = set(stored.get("enabled_events") or []) & (set(alerts.EVENTS) - set(alert_events()))
    channels["enabled_events"] = sorted({item.strip() for item in channels["enabled_events"] if item.strip()} | hidden)
    channels["known_problems"] = sorted(alerts.PROBLEMS)
    wrong = next((item for item in [*channels["email_recipients"], *channels["next_mails"]] if not messages.valid_address(item)), None)
    if wrong:
        raise HTTPException(status_code=400, detail=f"메일 주소가 올바르지 않습니다: {wrong}")
    # The screen does not know the stored password, so an empty field means "as before". It is not for another mail server.
    same_account = all(channels[key] == (stored.get(key) or "") for key in ("smtp_host", "smtp_username"))
    if channels["smtp_username"] and not channels["smtp_password"] and same_account:
        channels["smtp_password"] = stored.get("smtp_password") or ""
    channels["places"] = {name: read_place(row, channels) for name, row in channels["places"].items()}
    names = [row["name"].lower() for row in channels["places"].values()]
    twice = next((row["name"] for row in channels["places"].values() if names.count(row["name"].lower()) > 1), None)
    if twice:
        raise HTTPException(status_code=400, detail=f"받는 곳 두 군데의 이름이 '{twice}'로 같습니다. 다른 이름을 적으세요.")
    return channels


def read_place(row: dict[str, Any], channels: dict[str, Any]) -> dict[str, Any]:
    """A place as it is kept. What belongs to another way than the chosen one is left out."""
    way, name = row["way"], " ".join(row["name"].split())
    wrong = lambda why: HTTPException(status_code=400, detail=why)  # noqa: E731
    if not name:
        raise wrong("더한 받는 곳의 이름을 적으세요. 필요 없으면 빼세요.")
    mails = sorted({item.strip() for item in row["mails"] if item.strip()}) if way == "mail" else []
    url = row["url"].strip() if way in messages.URL_SETTINGS else ""
    chats = list({chat["id"]: chat for chat in row["chats"]}.values()) if way == "telegram" else []
    if way == "mail" and not messages.mail_ready(channels):
        raise wrong(f"{name}: 메일로 알리려면 먼저 위의 '메일'에서 보내는 메일을 정하세요.")
    if way == "telegram" and not channels["telegram_token"]:
        raise wrong(f"{name}: 텔레그램으로 알리려면 먼저 위의 '텔레그램'에 봇 토큰을 적으세요.")
    if refused := next((item for item in mails if not messages.valid_address(item)), None):
        raise wrong(f"메일 주소가 올바르지 않습니다: {refused}")
    if way in messages.URL_SETTINGS and url and not messages.is_web_address(url):
        raise wrong(f"'{name}': {messages.NO_ADDRESS}")
    if not (mails or url or chats):
        raise wrong(f"'{name}'에 보낼 주소나 대화방이 없습니다. 하나를 정하거나 이 받는 곳을 빼세요.")
    groups = [group for group in ways.GROUPS if group in row["groups"]]
    if not groups:
        raise wrong(f"'{name}'에서 받을 장애의 종류를 하나 이상 켜세요.")
    return {"name": name, "way": way, "mails": mails, "url": url, "chats": chats, "groups": groups, "urgent": row["urgent"]}


@app.get("/api/alert-channels")
def get_alert_channels(username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    return alert_settings(session_user(username))


@app.post("/api/alert-channels")
def set_alert_channels(request: AlertChannelsRequest, username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    user = session_user(username)
    require_permission(user, "alerts.manage")
    with changing_settings("alert_channels"):
        before, channels = RUNTIME_CONFIG.get("alert_channels") or {}, read_alert_form(alert_form_after_others(request, user))
        RUNTIME_CONFIG["alert_channels"] = channels
        save_runtime_config()
    REPORTS.forget()  # The limits are in every report.
    WATCHER.retry.start_over([*ways.another_way(before, channels), *([] if hears.same_next(before, channels) else [hears.NEXT])])
    if hears.another_next(before, channels):
        WATCHER.problems.another_next()
    audit("alerts.update", user, {"enabled_events": channels["enabled_events"], "channels": [way.called or way.id for way in ways.of(channels)], "urgent_only": channels["urgent_only"], "smtp": messages.mail_ready(channels), "alive": bool(channels["alive_url"])}, "ok")
    return alert_settings(user)


@app.post("/api/alert-channels/telegram")
def find_telegram_chats(request: TelegramRequest, username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    """Whose bot the token is, and which chats it is in. Nobody knows the number of a chat by heart."""
    require_permission(session_user(username), "alerts.manage")
    token = request.token.strip() or str((RUNTIME_CONFIG.get("alert_channels") or {}).get("telegram_token") or "")
    if not token:
        raise HTTPException(status_code=400, detail="봇 토큰을 먼저 적으세요.")
    try:
        return messages.telegram_chats(token)
    except messages.SendError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


class ArrayRequest(BaseModel):
    name: str = Field(min_length=1, max_length=40)
    address: str = Field(min_length=1, max_length=255)
    second: str = Field(default="", max_length=255)
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=256)


class ArrayNameRequest(BaseModel):
    name: str = Field(min_length=1, max_length=255)


def why_not_an_array(row: dict[str, str]) -> str:
    """Ask a storage array once. "" when it tells about its disks."""
    trial = disks.Arrays(disks.web(8), SERVER_ZONE)
    trial.look([board_of(row)])
    trouble = trial.trouble()
    if trouble["refused"]:
        return "저장소 장비가 로그인을 거절했습니다. 계정과 비밀번호를 확인하세요."
    if trouble["without"]:
        return "이 주소의 장비는 디스크 상태를 알려 주지 않습니다. Dell PowerVault ME4, ME5와 HPE MSA의 관리 주소를 적을 수 있습니다."
    return "" if trial.boxes() else "이 주소에서 답이 없습니다. 관리 주소가 맞는지, 이 서버에서 그 주소로 연결되는지 확인하세요."


@app.post("/api/storage/arrays")
def add_array(request: ArrayRequest, username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    """A storage array with controllers of its own. It is asked first, so a wrong address or password is told right away."""
    user = session_user(username)
    require_permission(user, "admin.manage")
    name, addresses = " ".join(request.name.split()), [address.strip() for address in (request.address, request.second) if address.strip()]
    if not name or not addresses or not all(power.ADDRESS.fullmatch(address) for address in addresses):
        raise HTTPException(status_code=422, detail="관리 주소는 IP 주소나 서버 이름만 적으세요. 예: 192.0.2.21")
    row = {"name": name, "address": ",".join(addresses), "username": request.username.strip(), "password": request.password}
    problem = why_not_an_array(row)
    if problem:
        raise HTTPException(status_code=400, detail=problem)
    with changing_settings("storage_arrays"):
        RUNTIME_CONFIG["storage_arrays"] = [*(other for other in typed_arrays() if other["name"] != name), row]
        save_runtime_config()
    audit("storage.array.add", user, {"name": name, "address": row["address"]}, "ok")
    ask_for_disks_again()
    return disk_sources()


@app.post("/api/storage/arrays/remove")
def remove_array(request: ArrayNameRequest, username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    user = session_user(username)
    require_permission(user, "admin.manage")
    with changing_settings("storage_arrays"):
        if request.name not in {row["name"] for row in typed_arrays()}:
            raise HTTPException(status_code=404, detail="목록에 없는 저장소 장비입니다.")
        RUNTIME_CONFIG["storage_arrays"] = [row for row in typed_arrays() if row["name"] != request.name]
        save_runtime_config()
    audit("storage.array.remove", user, {"name": request.name}, "ok")
    ask_for_disks_again()
    return disk_sources()


def test_message(writer: alerts.Writer, reader: str, user: str | None, says: str) -> tuple[str, str]:
    writer.language = reader
    return writer.say("시험 알림"), "\n".join([writer.say(says), "", f"{writer.say('보낸 사람')}: {user}", f"{writer.say('시각')}: {writer.when(time.time())}"])


@app.post("/api/alert-channels/test")
def test_alert_channels(request: AlertChannelsRequest, username: str = Cookie(default=None, alias=SESSION_COOKIE), only: str = "") -> dict[str, Any]:
    """Send a test with what is in the form, saved or not, and say for every way how it went. only: to this one alone."""
    user = session_user(username)
    require_permission(user, "alerts.manage")
    channels = read_alert_form(request)
    there = [way for way in ways.of(channels) if only in {"", way.id}]
    saved = {way.id: way for way in ways.of(RUNTIME_CONFIG.get("alert_channels") or {})}
    if only and not there:
        raise HTTPException(status_code=404, detail="목록에 없는 받는 곳입니다. 화면을 새로 고치세요.")
    if not there and not channels["alive_url"]:
        if messages.mail_ready(channels):
            raise HTTPException(status_code=400, detail="메일을 받을 사람이 없습니다. 메일 주소를 하나 이상 적으세요.")
        if channels["telegram_token"]:
            raise HTTPException(status_code=400, detail="알림을 받을 텔레그램 대화방이 없습니다. '대화방 찾기'를 눌러 고르세요.")
        raise HTTPException(status_code=400, detail="아직 보낼 곳이 없습니다. 메일, Teams, 텔레그램, Slack 가운데 하나를 먼저 채우세요.")
    writer = message_writer()
    subject, text = test_message(writer, channels["language"], user, f"{writer.place}의 D-aquila가 보낸 시험 알림입니다. 이 알림이 보이면 장애가 났을 때도 여기로 옵니다.")
    results = []
    for way in there:
        error, partly = "", False
        try:
            messages.send(way.channel, way.settings, subject, text, "alert.test", {"message": "D-aquila alert channel test", "user": user})
        except messages.SendError as exc:
            error, partly = str(exc), isinstance(exc, messages.PartlySent)
        # Under the same name another way may be saved: a place that changed from mail to Slack.
        if way.id in saved and saved[way.id].channel == way.channel and messages.same_way(way.channel, way.settings, saved[way.id].settings):
            (WATCHER.retry.partly if partly else WATCHER.retry.record)(way.id, time.time(), error)
        target = ", ".join(way.settings["email_recipients"] if way.channel == "mail" else [chat["name"] for chat in way.settings["telegram_chats"]] if way.channel == "telegram" else [])
        results.append({"channel": way.id, "way": way.channel, "label": way.called or messages.CHANNELS[way.channel], "ok": not error, "partly": partly, "detail": error or target})
    if channels["alive_url"] and not only:
        try:
            messages.beat(channels["alive_url"])
            results.append({"channel": "alive", "label": "살아 있다는 신호", "ok": True, "detail": ""})
        except messages.SendError as exc:
            results.append({"channel": "alive", "label": "살아 있다는 신호", "ok": False, "detail": str(exc)})
    failed = [item["label"] for item in results if not item["ok"] and not item.get("partly")]
    audit("alerts.test", user, {"channels": [way.called or way.id for way in there], "failed": failed}, "error" if failed else "ok")
    return {"sent": not failed, "results": results}


@app.post("/api/alert-channels/test-next")
def test_next_person(request: AlertChannelsRequest, username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    """The same for the next person alone, who gets no message when somebody only tries the usual ways."""
    user = session_user(username)
    require_permission(user, "alerts.manage")
    channels = read_alert_form(request)
    if not hears.ways_to_next(channels):
        raise HTTPException(status_code=400, detail="다음 사람에게 알릴 방법이 없습니다. 이름을 적고, 메일 서버와 메일 주소 또는 텔레그램 대화방을 정하세요.")
    writer = message_writer()
    subject, text = test_message(writer, channels["language"], user, f"{writer.place}의 D-aquila가 보낸 시험 알림입니다. 급한 장애를 아무도 맡지 않으면 {channels['next_name']} 님께 이렇게 알립니다.")
    error, partly = "", False
    try:
        hears.send_to_next(channels, subject, text, "alert.test", {})
    except messages.SendError as exc:
        error, partly = str(exc), isinstance(exc, messages.PartlySent)
    if hears.same_next(channels, RUNTIME_CONFIG.get("alert_channels") or {}):
        (WATCHER.retry.partly if partly else WATCHER.retry.record)(hears.NEXT, time.time(), error)
    audit("alerts.test", user, {"channels": [hears.NEXT], "failed": [hears.NEXT] if error and not partly else []}, "error" if error and not partly else "ok")
    return {"sent": not error, "partly": partly, "detail": error}


# --- switches, UPS and the power units of the racks. See gear.py -------------------------------

GEAR_PATH = GENERATED_DIR / "gear.json"
ADDRESSES_OF_SERVERS: dict[str, str] = {}  # The address of every network card, and whose it is. A switch knows only the address.
GEAR = gear.Devices(lambda: ADDRESSES_OF_SERVERS)
GEAR_SAVED: dict[str, Any] = {"at": -math.inf, "read": False}
GEAR_LOCK = threading.Lock()


def typed_gear() -> list[dict[str, str]]:
    return [row for row in RUNTIME_CONFIG.get("gear") or [] if isinstance(row, dict)]


def asked_gear(row: dict[str, str]) -> gear.Asked:
    return gear.Asked(row["name"], row["address"], snmp.Account(**{key: str(row.get(key) or "") for key in snmp.Account._fields}))


def ask_gear() -> None:
    """Asks the devices that are due, and writes down what is usual for each, so that a restart of D-aquila forgets nothing."""
    with GEAR_LOCK:
        if not GEAR_SAVED["read"]:
            GEAR_SAVED["read"] = True
            try:
                GEAR.load(json.loads(GEAR_PATH.read_text(encoding="utf-8")))
            except (OSError, ValueError):
                pass
        rows = typed_gear()
        GEAR.look(map(asked_gear, rows))
        if GEAR.changed or rows and time.monotonic() - GEAR_SAVED["at"] > gear.Devices.SAVE_AGAIN:
            changed, text = GEAR.changed, json.dumps(GEAR.as_data(), ensure_ascii=False)
            if keep_on_disk(GEAR_PATH, text):
                GEAR_SAVED["at"] = time.monotonic()
            else:
                GEAR.changed = changed


def gear_view() -> list[dict[str, Any]]:
    """Every switch, UPS and power unit as it was at the last look, with the name that somebody gave it in the racks."""
    typed = sorted(typed_gear(), key=lambda row: hardware.natural(row["name"]))
    labels = rack_layout()[3] if typed else {}
    return [{**row, "id": gear.id_of(row["name"]), "label": labels.get(gear.id_of(row["name"])) or row["name"]} for row in GEAR.rows(map(asked_gear, typed))]


def gear_sources() -> list[dict[str, Any]]:
    """For the settings screen: which devices are asked, and whether they answer. A community or a password goes in, but never out again."""
    typed = sorted(typed_gear(), key=lambda row: hardware.natural(row["name"]))
    now = {row["name"]: row for row in GEAR.rows(map(asked_gear, typed))}
    return [
        {**{key: row[key] for key in ("name", "address")}, "username": str(row.get("user") or ""), "secret": bool(row.get("cipher")), **{key: now.get(row["name"], {}).get(key) for key in ("reach", "kind", "maker", "model", "since")}}
        for row in typed
    ]


@app.get("/api/gear")
def get_gear(username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    require_permission(session_user(username), "ops.view")
    return {"devices": [gear.in_short(row) for row in gear_view()]}


@app.get("/api/gear/{name:path}")
def get_one_gear(name: str, username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    require_permission(session_user(username), "ops.view")
    found = next((row for row in gear_view() if row["name"] == name), None)
    if not found:
        raise HTTPException(status_code=404, detail="이 이름의 장비를 찾지 못했습니다.")
    return {**gear.for_the_page(found), "history": gear_history(found["id"])}


# Which jobs run on which server, for the picture of the connections. Several who look at it share one question to Slurm.
JOBS_ON = {"at": -math.inf, "found": {}}


def jobs_on_servers() -> dict[str, list[str]]:
    if time.monotonic() - JOBS_ON["at"] > 15:
        found: dict[str, list[str]] = {}
        try:
            for job in slurm_jobs.queue(None, ["-t", "running"], sizes=False):
                for node in hardware.expand_hosts(job["nodelist"]):
                    found.setdefault(node, []).append(job["id"])
        except HTTPException:
            pass
        JOBS_ON.update(at=time.monotonic(), found=found)
    return JOBS_ON["found"]


@app.get("/api/links")
def get_links(username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    """How the servers and the switches are connected."""
    user = session_user(username)
    require_permission(user, "ops.view")
    nets = links.pictures(gear_view(), FABRIC, HARDWARE_FACTS["switches"], server_called(), servers_off(), rack_layout()[3], time.time())
    return {"nets": nets, "read": FABRIC.read or None, "jobs": jobs_on_servers() if nets and has_permission(user, "jobs.view") and LOOKED["nodes"] else {}}


def gear_history(device: str) -> dict[str, Any]:
    """The last day of a device for its graphs, five minutes a point."""
    step, now = metrics_history.COARSE_STEP, time.time()
    start = int(now - 86400) // step * step
    count, series = int(now - start) // step, {}
    for when, values in HISTORY.of_servers(start, now):
        for key, value in values.items():
            if key.rsplit(":", 1)[0] == device and 0 <= (place := (when - start) // step) < count:
                series.setdefault(key.rsplit(":", 1)[1], [None] * count)[place] = value
    return {"start": start, "step": step, "count": count, "series": series}


class GearAccount(BaseModel):
    community: str = Field(default="", max_length=64)
    username: str = Field(default="", max_length=64)
    password: str = Field(default="", max_length=256)
    secret: str = Field(default="", max_length=256)


class GearRequest(GearAccount):
    was: str = Field(default="", max_length=60)  # The device that somebody changes, by the name that it has until now.
    name: str = Field(default="", max_length=40)
    address: str = Field(min_length=1, max_length=255)


class GearSearch(GearAccount):
    addresses: str = Field(min_length=1, max_length=400)


class GearName(BaseModel):
    name: str = Field(min_length=1, max_length=60)


class GearPart(GearName):
    kind: str = Field(min_length=1, max_length=20)
    part: str = Field(min_length=1, max_length=200)


def why_not_gear(exc: snmp.Trouble) -> str:
    """What somebody has to change, in the words of the form."""
    if isinstance(exc, snmp.Closed):
        return "장비는 켜져 있지만 SNMP가 꺼져 있습니다. 장비의 관리 화면에서 SNMP를 켠 뒤 다시 시도하세요."
    if isinstance(exc, snmp.Refused):
        return {
            "user": "장비에 이 사용자가 없습니다. 장비의 SNMP 설정에 있는 사용자 이름을 그대로 적으세요.", "password": "비밀번호가 맞지 않습니다. 장비의 SNMP 사용자에 정한 인증 비밀번호를 적으세요.",
            "privacy": "암호화 비밀번호가 맞지 않습니다. 장비의 SNMP 사용자에 정한 암호화 비밀번호를 적으세요. 비밀번호가 맞다면 장비의 암호화 방식을 DES에서 AES로 바꾸세요.",
        }.get(str(exc), "장비가 이 계정에는 아무것도 보여 주지 않습니다. 비밀번호와 암호화 비밀번호를 모두 적었는지, 장비에서 읽기를 허용했는지 확인하세요.")
    if isinstance(exc, snmp.Broken):
        return "장비가 답했지만 D-aquila가 그 답을 읽지 못했습니다. 스위치나 UPS의 관리 주소가 맞는지 확인하세요."
    return "답이 없습니다. 주소와 커뮤니티 이름이 맞는지, 장비의 SNMP 설정에서 이 서버의 접속을 허용했는지 확인하세요."


def account_for(address: str, request: GearAccount) -> snmp.Account:
    return snmp.find_account(address, request.community.strip(), request.username.strip(), request.password, request.secret)


def meet_gear(address: str, request: GearAccount, account: snmp.Account | None = None, servers: dict[str, str] | None = None) -> tuple[snmp.Account, dict[str, Any], dict[str, Any]]:
    """The account that works, what the device is, and how it is. Raises snmp.Trouble."""
    try:
        account = account or account_for(address, request)
        return account, *gear.first_look(address, account, servers or {})
    except snmp.Trouble:
        raise
    except Exception as exc:  # noqa: BLE001 - one strange device must not end the search for all the others. The text may hold a secret, so it is not told.
        log.error("Could not understand what the device at %s says (%s)", address, type(exc).__name__)
        raise snmp.Broken("strange") from None


def needs_an_account(request: GearAccount) -> None:
    if not request.username.strip() and not request.community.strip():
        raise HTTPException(status_code=422, detail="커뮤니티 이름이나 사용자 이름을 적으세요. 장비의 SNMP 설정에 있습니다.")


def name_for_gear(typed: str, address: str, about: dict[str, Any], others: list[dict[str, str]]) -> str:
    """What a device is called: as somebody typed it, or as it calls itself. Two with one name would be one for the alarms."""
    taken, wanted = {row["name"]: row["address"] for row in others}, " ".join(typed.split())
    if wanted in taken:
        raise HTTPException(status_code=409, detail=f"같은 이름의 장비가 이미 있습니다: {wanted} ({taken[wanted]}). 다른 이름을 적으세요.")
    own, count = wanted or (about.get("called") or about.get("model") or address)[:34], 1
    name = own
    while name in taken:
        count += 1
        name = f"{own} ({count})"
    return name


@app.post("/api/gear")
def add_gear(request: GearRequest, username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    """A switch, a UPS or a power unit, or another name, address or account for one that is here. It is asked first, so a wrong address or password is told right away."""
    user = session_user(username)
    require_permission(user, "admin.manage")
    address = request.address.strip()
    if not power.ADDRESS.fullmatch(snmp.where(address)[0]):
        raise HTTPException(status_code=422, detail="관리 주소는 IP 주소나 장비 이름만 적으세요. 예: 192.0.2.21")
    before = next((row for row in typed_gear() if (row["name"] == request.was if request.was else row["address"] == address)), None)
    if request.was and not before:
        raise HTTPException(status_code=404, detail="목록에 없는 장비입니다.")
    if request.was and (other := next((row["name"] for row in typed_gear() if row["address"] == address and row is not before), "")):
        raise HTTPException(status_code=409, detail=f"이 주소의 장비가 이미 있습니다: {other} ({address}). 주소를 다시 확인하세요.")
    same = before is not None and not any((request.community, request.username, request.password, request.secret))
    if same and address != before["address"]:
        raise HTTPException(status_code=422, detail="주소를 바꿀 때는 계정을 다시 적으세요. 저장된 계정은 다른 주소로 보내지 않습니다.")
    account, learned, report = asked_gear(before).account if same else snmp.Account(), {}, {}
    if not same:  # Another name needs no answer of the device.
        needs_an_account(request)
        try:
            account, learned, report = meet_gear(address, request, None, ADDRESSES_OF_SERVERS)
        except snmp.Trouble as exc:
            raise HTTPException(status_code=400, detail=why_not_gear(exc)) from exc
    old = before["name"] if before else ""
    with GEAR_LOCK, changing_settings("gear"):  # Whoever asks the devices between the new list and the new name would forget what is usual for this one.
        others = [row for row in typed_gear() if row["name"] != old and row["address"] != address]
        name = name_for_gear(request.name or old, address, learned.get("about") or {}, others)
        row = {"name": name, "address": address, **{key: value for key, value in account._asdict().items() if value}}
        RUNTIME_CONFIG["gear"] = [*others, row]
        save_runtime_config()
        if old and old != name:
            GEAR.rename(old, name)
            for book in (WATCHER.problems, WATCHER.pauses):
                book.rename(gear.id_of(old), gear.id_of(name))
    if old and old != name:
        gear_days.rename(LEDGER, gear.id_of(old), gear.id_of(name))
        rename_servers({gear.id_of(old): gear.id_of(name)})
    dates_of_gear(name, True)
    audit("gear.change" if before else "gear.add", user, {"name": name, "address": address, **({"before": old} if old not in {"", name} else {})}, "ok")
    if learned:
        GEAR.take(asked_gear(row), learned, report)
    ask_gear()
    forget_shared_racks()
    # A device whose way to encrypt is too old for D-aquila is asked without it. Whoever typed a password for it has to know.
    return {"added": gear.in_short(next(row for row in gear_view() if row["name"] == name)), "plain": bool(request.secret and not account.cipher), "gear": gear_sources()}


@app.post("/api/gear/remove")
def remove_gear(request: GearName, username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    user = session_user(username)
    require_permission(user, "admin.manage")
    with changing_settings("gear"):
        if request.name not in {row["name"] for row in typed_gear()}:
            raise HTTPException(status_code=404, detail="목록에 없는 장비입니다.")
        RUNTIME_CONFIG["gear"] = [row for row in typed_gear() if row["name"] != request.name]
        save_runtime_config()
    dates_of_gear(request.name, False)
    audit("gear.remove", user, {"name": request.name}, "ok")
    ask_gear()
    forget_shared_racks()
    return {"gear": gear_sources()}


@app.post("/api/gear/accept")
def accept_gear(request: GearPart, username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    """Somebody pulled out a cable or a power supply on purpose. Without this the alarm would stay for a week."""
    user = session_user(username)
    require_permission(user, "admin.manage")
    if not GEAR.accept(request.name, request.kind, request.part):
        raise HTTPException(status_code=404, detail="지금은 여기에 문제가 없습니다. 화면을 새로 고쳐 보세요.")
    audit("gear.accept", user, {"name": request.name, "part": request.part}, "ok")
    ask_gear()
    return get_one_gear(request.name, username)


@app.post("/api/gear/search")
def search_gear(request: GearSearch, username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    """Which addresses answer, and what is there. Nothing is added yet."""
    user = session_user(username)
    require_permission(user, "admin.manage")
    needs_an_account(request)
    try:
        addresses = gear.addresses_in(request.addresses)
    except ValueError as exc:
        many = "too many" in str(exc)
        raise HTTPException(status_code=422, detail=f"한 번에 주소 {gear.MOST_ADDRESSES}개까지 찾을 수 있습니다. 범위를 나누어 적으세요." if many else "주소 범위를 읽지 못했습니다. 예: 192.0.2.10-192.0.2.40 또는 192.0.2.0/24") from exc
    names = {row["address"]: row["name"] for row in typed_gear()}

    def about(address: str) -> dict[str, Any]:
        try:
            _account, learned, _report = meet_gear(address, request)
        except snmp.Trouble as exc:
            return {"address": address, "known": names.get(address, ""), "why": why_not_gear(exc)}
        return {"address": address, "known": names.get(address, ""), "why": "", "kind": learned["kind"], **{key: learned["about"].get(key, "") for key in ("maker", "model", "called")}}

    answering = snmp.who_answers(addresses, "" if request.username.strip() else request.community.strip())
    with ThreadPoolExecutor(max_workers=16) as pool:
        found = list(pool.map(about, answering))
    audit("gear.search", user, {"addresses": request.addresses, "found": len(found)}, "ok")
    return {"asked": len(addresses), "found": found}


# ---------------------------------------------------------------------------
# Services that have to answer, and tasks that have to say when they are done. See services.py and tasks.py.
# ---------------------------------------------------------------------------


def typed_services() -> list[dict[str, Any]]:
    return [row for row in RUNTIME_CONFIG.get("services") or [] if isinstance(row, dict)]


def typed_tasks() -> list[dict[str, Any]]:
    return [row for row in RUNTIME_CONFIG.get("tasks") or [] if isinstance(row, dict)]


def services_known_to_be_away() -> set[str]:
    """The services on the list that have a problem of their own."""
    return {key.partition(":")[2].removesuffix(" weak") for key, item in list(WATCHER.problems.items.items()) if item["kind"] == services.DOWN and not item.get("ended")}


SERVICES = services.Services(typed_services, alone=services_known_to_be_away)
TASKS = tasks.Tasks(typed_tasks, GENERATED_DIR / "tasks.json", keep_on_disk, lambda: LEDGER.zone)


def own_address() -> str:
    """Where people open D-aquila, as far as this server knows. Behind a tunnel only this server itself can."""
    written = str((RUNTIME_CONFIG.get("alert_channels") or {}).get("page_url") or "")
    if written or certificates.TLS.on:
        return written or f"https://{socket.gethostname()}:{certificates.TLS.port}/"
    return f"http://{'127.0.0.1' if MODE.local_only or IS_WINDOWS else socket.gethostname()}:{certificates.PLAIN_PORT}/"


def services_to_add() -> list[dict[str, str]]:
    """What could be watched, and is not yet. Nothing is added by itself."""
    found = [("D-aquila", own_address()), ("Open OnDemand", ondemand_url()), *([] if IS_WINDOWS else services.used_here(server_file))]
    known, names, rows = {services.place_of(row["address"]) for row in typed_services()}, {row["name"] for row in typed_services()}, []
    for name, address in found:
        try:
            place = services.place_of(address)
        except ValueError:
            continue
        if place not in known:
            # One server can answer at two ports, and every name is there only once.
            name = next(one for one in (name[:40], f"{name[:34]} {place.port}", *(f"{name[:30]} {place.port} {number}" for number in range(2, 100))) if one not in names)
            known.add(place)
            names.add(name)
            rows.append({"name": name, "address": address})
    return rows


def services_view(user: str | None) -> dict[str, Any]:
    """An address can hold more than others should read, so only whoever may change it gets to see it."""
    now, mine = time.time(), has_permission(user, "admin.manage")
    rows, heard = (sorted(book.rows(now), key=lambda row: hardware.natural(row["name"])) for book in (SERVICES, TASKS))
    return {
        "services": [{key: value for key, value in row.items() if mine or key not in {"address", "word"}} for row in rows], "tasks": heard, "cut_off": any(row["lost"] for row in rows), "found": services_to_add() if mine else [],
        # For the line that goes into a script. A program cannot check the certificate that D-aquila made itself, so it takes the address without encryption.
        "way": {"host": socket.gethostname(), "port": certificates.PLAIN_PORT, "encrypted": certificates.TLS.on, "local_only": MODE.local_only or IS_WINDOWS},
    }


class ServiceTry(BaseModel):
    address: str = Field(min_length=1, max_length=500)
    word: str = Field(default="", max_length=200)


class ServiceRequest(ServiceTry):
    id: str = Field(default="", max_length=40)
    name: str = Field(min_length=1, max_length=40)
    minutes: Literal[1, 3, 5, 10, 30, 60] = 3
    urgent: bool = True
    certificate: bool = True


class TaskRequest(BaseModel):
    id: str = Field(default="", max_length=40)
    name: str = Field(min_length=1, max_length=40)
    every: Literal[1, 3, 6, 12, 24, 168, 744] = 24  # Hours. A month is as long as the longest.
    late: Literal[10, 30, 60, 180, 720, 1440] = 60  # Minutes.
    urgent: bool = True


class ListedRequest(BaseModel):
    id: str = Field(min_length=1, max_length=40)


def right_address(address: str) -> str:
    try:
        services.place_of(address)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return address.strip()


def one_more(rows: list[dict[str, Any]], wanted: str, name: str, most: int) -> list[dict[str, Any]]:
    """The others on the list. wanted: the id of the one that somebody changes, "" for a new one."""
    others = [row for row in rows if row["id"] != wanted]
    if wanted and len(others) == len(rows):
        raise HTTPException(status_code=404, detail="목록에 없습니다. 다른 사람이 이미 뺐을 수 있습니다.")
    if not name:
        raise HTTPException(status_code=422, detail="이름을 적으세요.")
    if name in {row["name"] for row in others}:
        raise HTTPException(status_code=409, detail=f"같은 이름이 이미 있습니다: {name}. 다른 이름을 적으세요.")
    if len(others) >= most:
        raise HTTPException(status_code=422, detail=f"{most}개까지 지켜볼 수 있습니다. 쓰지 않는 것을 먼저 빼세요.")
    return others


@app.get("/api/services")
def get_services(username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    user = session_user(username)
    require_permission(user, "ops.view")
    return services_view(user)


@app.get("/api/services/history")
def get_service_history(id: str, days: int = 1, username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    require_permission(session_user(username), "ops.view")
    if days not in service_days.STEPS:
        raise HTTPException(status_code=422, detail="하루, 30일, 1년 중에서 고르세요.")
    if id not in {row["id"] for row in typed_services()}:
        raise HTTPException(status_code=404, detail="목록에 없습니다. 다른 사람이 이미 뺐을 수 있습니다.")
    return service_days.history(LEDGER, id, days, time.time())


@app.post("/api/services/try")
def try_service(request: ServiceTry, username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    """What D-aquila sees there right now. Of the answer itself nothing is shown."""
    require_permission(session_user(username), "admin.manage")
    address = right_address(request.address)
    seen = services.look(address, request.word.strip())
    return {"ok": not seen["why"], "said": services.explain(seen["why"], seen["value"]) if seen["why"] else "", "ms": seen["ms"], "until": seen["ends"]}


@app.post("/api/services")
def add_service(request: ServiceRequest, username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    """Another service, or a change of one that is here. It is asked at once, but it is kept also while it does not answer: just then somebody may want to know when it is back."""
    user = session_user(username)
    require_permission(user, "admin.manage")
    name = " ".join(request.name.split())
    row = {"id": request.id or secrets.token_hex(6), "name": name, "address": right_address(request.address), **{key: getattr(request, key) for key in ("minutes", "urgent", "certificate")}, "word": request.word.strip()}
    with changing_settings("services"):
        RUNTIME_CONFIG["services"] = [*one_more(typed_services(), request.id, name, services.MOST), row]
        save_runtime_config()
    audit("services.change" if request.id else "services.add", user, {"name": name}, "ok")
    SERVICES.take(row, SERVICES.ask(row), time.time())
    return services_view(user)


@app.post("/api/services/remove")
def remove_service(request: ListedRequest, username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    user = session_user(username)
    require_permission(user, "admin.manage")
    with changing_settings("services"):
        name, RUNTIME_CONFIG["services"] = without(typed_services(), request.id)
        save_runtime_config()
    audit("services.remove", user, {"name": name}, "ok")
    return services_view(user)


def without(rows: list[dict[str, Any]], wanted: str) -> tuple[str, list[dict[str, Any]]]:
    gone = next((row for row in rows if row["id"] == wanted), None)
    if not gone:
        raise HTTPException(status_code=404, detail="목록에 없습니다. 다른 사람이 이미 뺐을 수 있습니다.")
    return gone["name"], [row for row in rows if row is not gone]


# ---------------------------------------------------------------------------
# Kubernetes, see kube.py
# ---------------------------------------------------------------------------


def typed_kubernetes() -> list[dict[str, Any]]:
    return [row for row in RUNTIME_CONFIG.get("kubernetes") or [] if isinstance(row, dict)]


KUBE = kube.Clusters(typed_kubernetes)


class KubernetesRequest(BaseModel):
    code: str = Field(min_length=1, max_length=60_000)
    name: str = Field(default="", max_length=40)


@app.get("/api/kubernetes")
def get_kubernetes(id: str = "", which: Literal["auto", "", "wrong", "gpu"] = "auto", find: str = Query(default="", max_length=100), username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    require_permission(session_user(username), "ops.view")
    rows, now = sorted(KUBE.rows(), key=lambda row: hardware.natural(row["name"])), time.time()
    row = next((row for row in rows if row["id"] == id), None) or next((row for row in rows if row["state"] == "bad"), rows[0] if rows else None)
    if which == "auto":  # What is wrong comes first, where anything is.
        which = "wrong" if row and not find and any(kube.is_wrong(pod, now) for pod in row["pods"]) else ""
    return {"clusters": [{key: row[key] for key in ("id", "name", "state")} for row in rows], "shown": kube.for_the_page(row, now, server_called(), which, find) if row else None, "which": which}


def kubernetes_settings() -> dict[str, Any]:
    """The key of a cluster is never shown again."""
    rows = [{**{key: row[key] for key in ("id", "name", "address", "state", "said")}, "nodes": len(row["nodes"]), "pods": len(row["pods"])} for row in KUBE.rows()]
    return {"clusters": sorted(rows, key=lambda row: hardware.natural(row["name"]))}


@app.get("/api/kubernetes/settings")
def get_kubernetes_settings(username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    require_permission(session_user(username), "admin.manage")
    return kubernetes_settings()


@app.post("/api/kubernetes")
def add_kubernetes(request: KubernetesRequest, username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    """Another cluster, or a new code for one that is here: that is the one with the same address. It is asked at once."""
    user = session_user(username)
    require_permission(user, "admin.manage")
    try:
        said = kube.read_code(request.code)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    with changing_settings("kubernetes"):
        before = next((row for row in typed_kubernetes() if row["address"] == said["address"]), None)
        name = " ".join(request.name.split()) or (before or said)["name"] or "kubernetes"
        row = {**said, "id": before["id"] if before else secrets.token_hex(6), "name": name, "added": time.time()}
        RUNTIME_CONFIG["kubernetes"] = [*one_more(typed_kubernetes(), row["id"] if before else "", name, kube.MOST), row]
        save_runtime_config()
    audit("kubernetes.change" if before else "kubernetes.add", user, {"name": name, "address": row["address"]}, "ok")
    KUBE.ask(row)
    return {**kubernetes_settings(), "added": row["id"]}


@app.post("/api/kubernetes/remove")
def remove_kubernetes(request: ListedRequest, username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    user = session_user(username)
    require_permission(user, "admin.manage")
    with changing_settings("kubernetes"):
        name, RUNTIME_CONFIG["kubernetes"] = without(typed_kubernetes(), request.id)
        save_runtime_config()
    audit("kubernetes.remove", user, {"name": name}, "ok")
    return kubernetes_settings()


@app.post("/api/tasks")
def add_task(request: TaskRequest, username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    """Another task, or a change of one that is here. The key of a new one is told this once and never again."""
    user = session_user(username)
    require_permission(user, "admin.manage")
    name, key = " ".join(request.name.split()), "" if request.id else tasks.new_key()
    with changing_settings("tasks"):
        others = one_more(typed_tasks(), request.id, name, tasks.MOST)
        before = next((row for row in typed_tasks() if row["id"] == request.id), {})
        row = {"id": request.id or secrets.token_hex(6), "name": name, "every": request.every, "late": request.late, "urgent": request.urgent, "key": before["key"] if before else tasks.fingerprint(key)}
        if before:
            TASKS.changed(before, row, time.time())
        RUNTIME_CONFIG["tasks"] = [*others, row]
        save_runtime_config()
    audit("tasks.change" if request.id else "tasks.add", user, {"name": name}, "ok")
    return {**services_view(user), "made": {"id": row["id"], "name": name, "key": key} if key else None}


@app.post("/api/tasks/key")
def new_key_of_task(request: ListedRequest, username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    """The old address is worth nothing from now on."""
    user = session_user(username)
    require_permission(user, "admin.manage")
    key = tasks.new_key()
    with changing_settings("tasks"):
        name, _others = without(typed_tasks(), request.id)
        RUNTIME_CONFIG["tasks"] = [{**row, "key": tasks.fingerprint(key)} if row["id"] == request.id else row for row in typed_tasks()]
        save_runtime_config()
    audit("tasks.key", user, {"name": name}, "ok")
    return {**services_view(user), "made": {"id": request.id, "name": name, "key": key}}


@app.post("/api/tasks/remove")
def remove_task(request: ListedRequest, username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    user = session_user(username)
    require_permission(user, "admin.manage")
    with changing_settings("tasks"):
        name, RUNTIME_CONFIG["tasks"] = without(typed_tasks(), request.id)
        save_runtime_config()
    TASKS.forget()
    audit("tasks.remove", user, {"name": name}, "ok")
    return services_view(user)


@app.api_route("/api/beat/{key}", methods=["GET", "HEAD", "POST"], include_in_schema=False)
@app.api_route("/api/beat/{key}/{code}", methods=["GET", "HEAD", "POST"], include_in_schema=False)
def task_is_done(key: str, code: str = "0") -> Response:
    """A script calls this when it is done. Nobody signs in here: the key is known to that script only. What it sends beside the address is not read."""
    known = TASKS.came(key, code, time.time())
    return Response("ok\n" if known else "unknown\n", status_code=200 if known else 404, media_type="text/plain")


# ---------------------------------------------------------------------------
# Looking after the cluster: checks, versions and warranties. See upkeep.py.
# ---------------------------------------------------------------------------


def upkeep_settings() -> dict[str, Any]:
    return RUNTIME_CONFIG.setdefault("admin_lifecycle", default_upkeep())


def upkeep_servers() -> list[dict[str, Any]]:
    labels = rack_layout()[3]
    return [{**server, "label": labels.get(server["name"]) or server.get("called") or server["name"]} for server in hardware_servers()]


def with_devices(servers: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Everything that can have a warranty: the servers and boxes, and the switches, UPS and power units."""
    return [*servers, *(
        {"name": row["id"], "label": row["label"], "kind": hardware.GEAR, "virtual": False, "vendor": row.get("maker") or "", "model": row.get("model") or "", "serial": row.get("serial") or "", "versions": {"firmware": row["firmware"]} if row.get("firmware") else {}}
        for row in gear_view()
    )]


def dates_of_gear(name: str, watched: bool) -> None:
    """Somebody may have written down the warranty of a switch before D-aquila watched it. It stays, now and also when it is not watched any more."""
    old, new = (("asset", name), ("node", gear.id_of(name)))[::1 if watched else -1]
    with SETTINGS_LOCK:
        now = upkeep_settings()
        rows = [row for row in now["warranty_inventory"] if isinstance(row, dict)]
        there = {(key, row.get(key)) for row in rows for key in ("asset", "node")}
        if old not in there or new in there:
            return
        moved = [{**{key: value for key, value in row.items() if key != old[0]}, new[0]: new[1]} if row.get(old[0]) == old[1] else row for row in rows]
        RUNTIME_CONFIG["admin_lifecycle"] = {**now, "warranty_inventory": moved}
        save_runtime_config()


def upkeep_checks(servers: list[dict[str, Any]], versions: list[dict[str, Any]], warranty: dict[str, Any]) -> list[dict[str, Any]]:
    rules = upkeep_settings()["compliance_rules"]

    def check(name: str, looked_at: int, wrong: list[str], **more: Any) -> dict[str, Any]:
        return upkeep.check(name, upkeep.is_on(rules, name), looked_at, wrong, **more)

    in_use, channels = alarms_in_use(), RUNTIME_CONFIG.get("alert_channels") or {}
    alarms = WATCHER.status()
    failed = {name: last for name, last in alarms["last"].items() if name in in_use and not last["ok"]}
    cut = [name for name, look in alarms["looks"].items() if name in in_use and look["wrong"] >= ways.WRONG_TWICE]  # Nothing was lost there yet, but the next message would be.
    lost = [alerts.PROBLEMS[kind] for kind in lost_problems() if kind in alerts.URGENT] if in_use else []
    dated = upkeep.ending(warranty)
    last = read_audit(1)
    found = [
        check("warranty-valid", len(dated), [row["label"] for row in dated if row["days"] <= upkeep.SOON], next=dated[0]["until"] if dated else ""),
        check("alerts-ready", len(in_use), sorted({*failed, *cut}) or lost, cut=bool(cut) and all(last.get("partly") for last in failed.values()), lost=lost, people=len(messages.recipients(channels)) if "mail" in in_use else 0, partly=bool(failed) and not cut and all(last.get("partly") for last in failed.values())),
        # A new installation has no entry yet, and nothing is wrong with that. A disk that became read-only is.
        check("audit-enabled", 1, [] if not AUDIT.trouble and os.access(AUDIT_LOG_PATH if AUDIT_LOG_PATH.exists() else AUDIT_LOG_PATH.parent, os.W_OK) else [AUDIT_LOG_PATH.name], last=last[0].get("time") if last else ""),
    ]
    watched_rows = [*SERVICES.rows(time.time()), *TASKS.rows(time.time())]
    if watched_rows:
        found.append(check("services-fine", sum(row["state"] != "new" for row in watched_rows), [row["name"] for row in watched_rows if row["state"] in {"bad", "late", "failed"}]))
    if not IS_WINDOWS and AUTH_MODE != "disabled":
        way = certificates.TLS.view()
        private = way["on"] or BEHIND_HTTPS or MODE.local_only
        found.append(check("login-private", 1 if private or way["wanted"] else 0, [] if private or not way["wanted"] else ["https"], by="own" if way["on"] else "proxy" if BEHIND_HTTPS else "tunnel"))
    if not IS_WINDOWS:
        used = WATCHER.problems.seen  # Where one of them never answered, it is not away: it is still to be set up.
        try:
            asked, no_values = targets()["targets"], ""
        except HTTPException:
            asked, no_values = [], "prometheus" if "prometheus" in used else ""
        names = (hardware_names() if asked else None) or {}
        labels = {server["name"]: server["label"] for server in servers}
        # Nobody is told of a program that stops with a node in maintenance or asleep, and it is no problem here either.
        resting = {server["name"] for server in servers if server["kind"] == "slurm" and is_resting(server["state"])}
        rests = lambda row: row["health"] != "up" and row.get("answered", True) and server_of(row, names) in resting  # noqa: E731

        def silent(rows: list[dict[str, Any]]) -> list[str]:
            return sorted({labels.get(name, name) for name in (server_of(row, names) for row in rows if row["health"] != "up" and not rests(row))}, key=hardware.natural)

        # The sensors have a check of their own, for whoever has none.
        sensors = [row for row in asked if "ipmi" in row["job"].lower()]
        programs = [row for row in asked if "ipmi" not in row["job"].lower()]
        # The board management that D-aquila asks by itself is one of them, too.
        boards = boards_view()
        mend = boards["state"] in {"open", "lost"} or bool(boards["wrong"]) or (boards["state"] == "tool" and boards["count"] > 0)
        asleep = sorted({*silent(sensors), *(labels.get(name, name) for name in boards["silent"] + boards["refused"])}, key=hardware.natural)
        planned_away = away_on_purpose()
        works = lambda server: alerts.is_planned(server["state"]) or server["condition"] in {"down", "warn"} and planned_away(server["name"])  # noqa: E731
        in_slurm = [server for server in servers if server["kind"] == "slurm"]
        all_of_them = [server for server in servers if server["kind"] != hardware.BOX]
        if slurm_here():
            found.append(check("nodes-up", len(in_slurm), [server["label"] for server in in_slurm if server["condition"] in {"down", "warn"} and not works(server)], away="slurm" if "slurm" in used and not in_slurm else "", planned=sum(map(works, in_slurm))))
        elif len(all_of_them) > 1:  # One alone is the one that D-aquila runs on, so there is nothing to ask.
            found.append(check("nodes-up", len(all_of_them), [server["label"] for server in all_of_them if server["condition"] == "down" and not works(server)], of="servers", planned=sum(map(works, all_of_them))))
        storage = [server for server in servers if server.get("storage")]
        compared = max((sum(len(version["servers"]) for version in row["versions"]) for row in versions), default=0)
        found += [
            check("prometheus-targets-up", len(programs), silent([row for row in programs if row.get("answered", True)]), away=no_values, missing=silent([row for row in programs if not row.get("answered", True)]), resting=sum(map(rests, programs))),
            check("ipmi-visible", len(sensors) + boards["count"] + mend, [boards["file"]] if mend else asleep, away="" if mend or boards["count"] else no_values, mend=mend, resting=sum(map(rests, sensors))),
            # One server alone has nothing to differ from.
            check("versions-match", compared if compared > 1 else 0, upkeep.different(versions), away="" if compared > 1 else no_values),
        ]
        boxes, blind = disks_view() or [], sorted({*with_hidden_disks(), *silent_disks(servers)}, key=hardware.natural)
        if boxes or blind:
            count, given = sum(disks.has_disk(bay) and not bay.get("silent") for box in boxes for bay in box["slots"]), rack_layout()[3]
            broken = [f"{name_of_box(box, given)} {bay.get('called') or '#%s' % bay['slot']}" for state in ("failed", "warn") for box in boxes for bay in box["slots"] if bay["state"] == state]
            found.append(check("disks-fine", count, broken, missing=blind))
        with_parts = parts_view() or []
        looked_at = [(server["label"], one) for server in with_parts for several in server["parts"].values() for one in several if one["level"] not in {"empty", "unknown"} and not one.get("quiet")]
        if looked_at:
            found.append(check("parts-fine", sum(one["level"] != "note" and not one.get("spare") for _, one in looked_at), [f"{label} {one['name']}" for level in parts.TROUBLES for label, one in looked_at if one["level"] == level], noted=noted_in_short(with_parts)))
        if storage:
            cut_off = [item["folder"] or item["name"] for item in storage_view()["filesystems"] if item["connected"] is False and not item.get("waiting")]
            found.append(check("storage-up", len(storage), cut_off + [server["label"] for server in storage if STORAGE_CONDITIONS.get(server["storage"]["state"]) in {"warn", "down"}]))
    order = {name: place for place, name in enumerate(upkeep.WINDOWS_CHECKS if IS_WINDOWS else upkeep.CHECKS)}
    return sorted(found, key=lambda row: order[row["id"]])


def newer_kernels(servers: list[dict[str, Any]]) -> list[dict[str, str]]:
    """Who has a newer kernel installed than the one that runs. It is only shown: many stay on theirs on purpose, for a storage or for the GPUs."""
    return [{"label": server["label"], "version": about["kernel"]} for server in servers if (about := inside_of(server)) and about.get("kernel")]


@app.get("/api/admin")
def upkeep_view(fresh: bool = False) -> dict[str, Any]:
    if fresh:
        HARDWARE_FACTS["at"] = 0.0
    servers = upkeep_servers()  # First, because this may give a server its name, also in the settings.
    settings = upkeep_settings()
    versions = [] if IS_WINDOWS else upkeep.compare(servers, settings["firmware_baseline"])
    warranty = upkeep.warranties(with_devices(servers), settings["warranty_inventory"], server_day())
    return {"checks": upkeep_checks(servers, versions, warranty), "versions": versions, "warranty": {**warranty, "soon": upkeep.SOON}, "kernels": newer_kernels(servers), "site": written_site(), "version": version.shown(OWN_VERSION)}


def names_people_use() -> list[str]:
    """This server may have a name that only the network knows. Whoever wrote down the address of D-aquila for the alarms told it."""
    try:
        written = [urllib.parse.urlsplit(str((RUNTIME_CONFIG.get("alert_channels") or {}).get("page_url") or "")).hostname or ""]
    except ValueError:
        written = []
    return [*os.getenv("D_AQUILA_ALLOWED_HOSTS", "").split(","), *written]


certificates.TLS.more_names = names_people_use


@app.get("/api/tls")
def way_here() -> dict[str, Any]:
    """Whether the way between here and the browsers is encrypted. For the settings screen."""
    return {**certificates.TLS.view(), "proxy": BEHIND_HTTPS, "local_only": MODE.local_only}


@app.get("/api/tls/authority")
def own_authority() -> Response:
    """The certificate with which D-aquila signs its own. Whoever makes it known to a PC is not warned there any more. The key is not in it."""
    text = certificates.TLS.authority_file()
    if not text:
        raise HTTPException(status_code=404, detail="D-aquila가 스스로 만든 인증서를 쓰지 않습니다.")
    return Response(text, media_type="application/x-x509-ca-cert", headers={"Content-Disposition": 'attachment; filename="d-aquila-authority.crt"'})


def dated_devices(today: date) -> list[dict[str, Any]]:
    """Every device whose warranty has a date, for the message before it ends."""
    if not any(isinstance(row, dict) and row.get("expires") for row in upkeep_settings()["warranty_inventory"]):
        return []
    servers = upkeep_servers()  # First, because this may give a server its name, also in the settings.
    return upkeep.ending(upkeep.warranties(with_devices(servers), upkeep_settings()["warranty_inventory"], today))


WATCHER.warranties = alerts.Warranties(GENERATED_DIR / "warranties-told.json", dated_devices)


def save_upkeep(user: str | None, action: str, change: Callable[[dict[str, Any]], tuple[dict[str, Any], dict[str, Any]]]) -> dict[str, Any]:
    """change: out of the settings of now, what is saved and what is written down about it."""
    with changing_settings("admin_lifecycle"):
        changes, detail = change(upkeep_settings())
        RUNTIME_CONFIG["admin_lifecycle"] = {**upkeep_settings(), **changes}
        save_runtime_config()
    audit(action, user, detail)
    return upkeep_view()


@app.post("/api/admin/check")
def switch_check(request: CheckRequest, username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    user = session_user(username)
    require_permission(user, "admin.manage")
    return save_upkeep(user, "admin.check", lambda now: ({"compliance_rules": upkeep.switch(now["compliance_rules"], request.id, request.on)}, {"check": request.id, "on": request.on}))


@app.post("/api/admin/version")
def choose_version(request: VersionRequest, username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    """Say which version is the right one."""
    user = session_user(username)
    require_permission(user, "admin.manage")

    def change(now: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
        chosen = upkeep.chosen_version(now["firmware_baseline"], request.kind, request.model)
        wanted = after_others(request, {"version": chosen}, upkeep_view)
        return {"firmware_baseline": upkeep.choose_version(now["firmware_baseline"], wanted.kind, wanted.model, wanted.version)}, wanted.model_dump(exclude={"before"})

    return save_upkeep(user, "admin.version", change)


@app.post("/api/admin/warranty")
def set_warranties(request: WarrantyRequest, username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    user = session_user(username)
    require_permission(user, "admin.manage")
    typed = {part: [{"name": " ".join(row.name.split()), "tag": row.tag.strip(), "until": str(row.until)} for row in rows] for part, rows in (("servers", request.servers), ("others", request.others))}
    [(name, times)] = Counter(row["name"] for rows in typed.values() for row in rows).most_common(1) or [("", 0)]
    if times > 1:
        raise HTTPException(status_code=400, detail=f"이름이 같은 장비가 있습니다. 서로 다른 이름을 적으세요: {name}")
    found = with_devices(upkeep_servers())
    boxes = [server for server in found if server["kind"] == hardware.BOX]

    def change(now: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
        rows, clashes = (typed, []) if request.before is None else forms.join_warranties(typed, request.before, upkeep.warranties(found, now["warranty_inventory"], server_day()))
        if clashes:
            raise forms.Clash(clashes, rows, upkeep_view)
        inventory = upkeep.keep_warranties(now["warranty_inventory"], rows["servers"], rows["others"], boxes)
        return {"warranty_inventory": inventory}, {"dates": sum(1 for row in inventory if row["expires"])}

    return save_upkeep(user, "admin.warranty", change)


# ---------------------------------------------------------------------------
# Copies of everything in here. See keeping.py.
# ---------------------------------------------------------------------------


BACKUPS = keeping.Nightly(lambda: GENERATED_DIR, OWN_VERSION, SERVER_ZONE)


def shown_backups() -> dict[str, Any]:
    return {"copies": keeping.copies(GENERATED_DIR), "trouble": BACKUPS.trouble, "folder": str(GENERATED_DIR) if IS_WINDOWS else "/opt/d-aquila/generated/backups", "keeps": keeping.MOST["night"], "away": copy_away.shown(GENERATED_DIR, time.time())}


@app.get("/api/backups")
def list_backups(username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    require_permission(session_user(username), "admin.manage")
    return shown_backups()


@app.post("/api/backups/make")
def make_backup(username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    """A new copy, whose name is in "made". The page fetches it with the next address."""
    user = session_user(username)
    require_permission(user, "admin.manage")
    try:
        made = BACKUPS.make("hand")
    except keeping.Trouble as exc:
        audit("backup.make", user, {"error": str(exc)}, "error")
        raise HTTPException(status_code=503, detail=str(exc)) from None
    audit("backup.make", user, {"name": made.name, "bytes": made.stat().st_size})
    return {**shown_backups(), "made": made.name}


@app.get("/api/backups/{name}")
def get_backup(name: str, username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> FileResponse:
    user = session_user(username)
    require_permission(user, "admin.manage")
    if name not in {copy["name"] for copy in keeping.copies(GENERATED_DIR)}:
        raise HTTPException(status_code=404, detail="그 사본은 이제 없습니다. 목록을 새로 고치세요.")
    audit("backup.download", user, {"name": name})
    # With the name of the server: somebody who looks after several of them would not know them apart.
    return FileResponse(GENERATED_DIR / keeping.FOLDER / name, media_type="application/gzip", filename=name.replace("d-aquila-", f"d-aquila-{slug(socket.gethostname().split('.')[0])}-", 1), headers={"Cache-Control": "no-store"})


# ---------------------------------------------------------------------------
# The report and the long memory behind it. See ledger.py and report.py.
# ---------------------------------------------------------------------------


# The mean or the highest of an hour, for the time before D-aquila was there. In the end each value speaks of the hour before it.
# A rate over the whole hour would be wrong in an hour of which only some minutes are known, so it is the mean of short ones.
CPU_NOW, NETWORK_NOW = sums.busy("5m"), NODE_QUERIES["network"][1].replace("{rate}", "5m")
PAST_QUERIES = {
    "cpu": f"avg_over_time(({CPU_NOW})[1h:5m])",
    "cpu_max": f"max_over_time(({CPU_NOW})[1h:5m])",
    "memory": "100 * (1 - avg_over_time(node_memory_MemAvailable_bytes[1h]) / node_memory_MemTotal_bytes)",
    "memory_max": "100 * (1 - min_over_time(node_memory_MemAvailable_bytes[1h]) / node_memory_MemTotal_bytes)",
    "gpu": "avg by ({server}) (max by ({card}) (avg_over_time({usage}[1h])))",
    "gpu_max": "max_over_time(avg by ({server}) (max by ({card}) ({usage}))[1h:1m])",
    "gpu_heat": "max by ({server}) (max_over_time({heat}[1h]))",
    "cpu_heat": 'max by (instance) (max_over_time(node_hwmon_temp_celsius[1h]) * on (instance, chip) group_left () max by (instance, chip) (last_over_time(node_hwmon_chip_names{chip_name=~"coretemp|k10temp|zenpower"}[1h])))',
    "air": 'max by (instance) (max_over_time(ipmi_temperature_celsius{name=~"(?i).*(inlet|ambient|intake).*"}[1h]))',
    "network": f"avg_over_time(({NETWORK_NOW})[1h:5m])",
    "watts": NODE_QUERIES["power"][1].replace("{window}", "1h"),
    "watts_max": NODE_QUERIES["power"][1].replace("avg_over_time", "max_over_time").replace("{window}", "1h"),
}
# What no other part of D-aquila asks every minute.
NOW_QUERIES = {"network": NETWORK_NOW, **{key: PAST_QUERIES[key].replace("[1h]", "[5m]") for key in ("cpu_heat", "air")}}
OF_SHARE = {"cpu", "cpu_max", "memory", "memory_max", "gpu", "gpu_max"}
LEDGER = ledger.Ledger(GENERATED_DIR / "ledger.sqlite3", SERVER_ZONE)


def in_ledger(key: str, value: float) -> float:
    return percent(value) if key in OF_SHARE else value / 1024 if key == "network" else value


def ledger_servers() -> list[dict[str, Any]]:
    """Every server as the ledger wants to know it, once a minute."""
    # Those of the last month once: a server can be off for weeks when a version comes that remembers the names.
    LEDGER.keep_names(names_in_prometheus("1d" if LEDGER.fact("names") else "30d:1h") or {})
    names = hardware_names() or {}
    more: dict[str, dict[str, float]] = {}
    for key, query in NOW_QUERIES.items() if names else ():
        for row in prom_series_value(query):
            if row["value"] is not None:
                more.setdefault(server_of(row["metric"], names), {})[key] = in_ledger(key, row["value"])
    rows, planned_away = [], away_on_purpose()
    for server in hardware_servers():
        if server["kind"] == hardware.BOX:
            continue
        state, cards, size, cut = server["state"], server["gpus"], server.get("measured_size") or {}, server.get("gpu_slices")
        # Slurm can have the server to sign in in its list. No job runs there, so its state in Slurm says nothing.
        kind = "watched" if server["kind"] == "slurm" and is_login(server["name"]) else server["kind"]
        temperatures, usage = ([card[key] for card in cards if card[key] is not None] for key in ("temp", "usage"))
        asleep = bool(ASLEEP.search(state))
        if kind != "slurm":
            slurm = None
        elif alerts.is_planned(state):
            slurm = "planned"
        else:
            slurm = {"down": "down", "warn": "drained"}.get(server["condition"], "usable")
        rows.append({
            "name": server["name"], "kind": kind, "on": None if asleep else server["on"], "slurm": slurm, ledger.AT_WORK: planned_away(server["name"]),
            "cpu": server["cpu_usage_percent"], "memory": server["memory_usage_percent"], "gpu": sum(usage) / len(usage) if usage else None,
            "gpu_given": min(100.0, 100 * server["gpu_alloc"] / server["gpu_total"]) if slurm in {"usable", "drained"} and server["gpu_total"] else None,
            "watts": server["watts"] if server["watts_from"] == "server" else None, "gpu_heat": max(temperatures, default=None),
            "slices": cut and cut["all"] + cut["whole"],  # What Slurm counts, where cards are cut.
            "uptime": server.get("uptime_seconds") if server.get("on") else None,
            **next((more[key] for key in server.get("known_as") or [server["name"]] if key in more), {}),
            "about": {**{key: server[key] for key in ("vendor", "model", "serial", "gpu_model", "versions")}, "cores": server["cpu_total"] or size.get("cores"), "memory_mb": server["mem_total_mb"] or size.get("memory_mb"), "gpus": server["gpu_total"]},
        })
    return rows


def name_in_ledger() -> Callable[[str], str]:
    """A server that is known by its host name in Prometheus can have another name in Slurm."""
    known = {name: row["name"] for row in every_server()["nodes"] for name in names_of(row)}
    return lambda name: known.get(name) or NAMING.in_lists(name)


def past_of_graphs(day: date) -> dict[str, ledger.Cells]:
    """What the graphs know about single servers: the watts of all, and everything about this one."""
    hours = ledger.hours_of(day, LEDGER.zone)
    rows = HISTORY.of_servers(hours[0][0], hours[-1][1])
    own, renamed = socket.gethostname().split(".")[0], name_in_ledger() if rows else str
    sums: dict[str, dict[str, list[list[float]]]] = {}
    for moment, row in rows:
        hour = datetime.fromtimestamp(moment, LEDGER.zone).hour
        here = {(own, "cpu"): row.get("server_cpu"), (own, "memory"): row.get("server_memory"), (own, "up"): 1.0}
        if "server_net_rx" in row and "server_net_tx" in row:
            here[own, "network"] = (row["server_net_rx"] + row["server_net_tx"]) / 1024
        here |= {(key.removeprefix("watts:"), "watts"): value for key, value in row.items() if key.startswith("watts:")}
        for (name, field), value in here.items():
            if value is not None:
                sums.setdefault(renamed(name), {}).setdefault(field, [[] for _ in range(24)])[hour].append(value)
    found: dict[str, ledger.Cells] = {}
    for name, fields in sums.items():
        cells = {field: [sum(values) / len(values) if values else None for values in table] for field, table in fields.items()}
        if "up" in fields:  # D-aquila ran, so the server did.
            cells["seen"] = cells["up"] = [min(60.0, 5.0 * len(values)) if values else None for values in fields["up"]]
        for mean, most in (("cpu", "cpu_max"), ("memory", "memory_max"), ("watts", "watts_max")):
            if mean in fields:
                cells[most] = [max(values, default=None) for values in fields[mean]]
        found[name] = cells
    return found


def past_of_prometheus(day: date) -> dict[str, ledger.Cells]:
    """The hours of one day as Prometheus remembers them. Raises when it does not answer."""
    hours = ledger.hours_of(day, LEDGER.zone)
    span = {"start": str(hours[0][1]), "end": str(hours[-1][1]), "step": "3600"}
    # Asked for a month, so that a server that was off for weeks has its name.
    names = by_address(names_of_instances("30d:1h", time=str(hours[-1][1])))
    if not names:
        return {}
    names = with_older(names)
    renamed = name_in_ledger()
    found: dict[str, ledger.Cells] = {}
    own_meters: set[str] = set()
    if not CARDS.there:
        CARDS.look(prom_vector(gpu_makers.FIND))

    def cells_of(query: str, known_only: bool = False, metered: set[str] | None = None) -> dict[str, list[float | None]]:
        lines: dict[str, list[float | None]] = {}
        rows = prometheus("/api/v1/query_range", {"query": query, **span}).get("result", [])
        if known_only:
            rows = [row for row in rows if name_in(names, row.get("metric", {}))]  # The board management answers also while its server is off.
        if metered is not None:
            metered.update({name_in(names, row.get("metric", {})) for row in rows} - {""})
        for name, values in gpu_makers.of_each_server(rows, lambda labels: renamed(server_of(labels, names))):
            line = lines.setdefault(name, [None] * 24)
            for moment, value in values:
                # By the clock, because a day with a change of the clock has 23 or 25 hours.
                place = datetime.fromtimestamp(moment - 1800, LEDGER.zone).hour
                if math.isfinite(value):
                    line[place] = value if line[place] is None else max(line[place], value)
        return lines

    answered, looks = (cells_of(f"max by (instance) ({how}(up[1h]))", known_only=True) for how in ("avg_over_time", "count_over_time"))
    counts = {name: sorted(count for count in line if count) for name, line in looks.items()}
    most_of_all = max((line[-1] for line in counts.values() if line), default=0)
    for name, line in answered.items():
        # Two hours with the same number of looks were whole hours. One that was seen for a moment is measured by the others.
        known = counts.get(name) or [0]
        most = known[-1] if len(known) > 1 and known[-2] >= 0.9 * known[-1] else most_of_all
        # How much of the hour Prometheus itself was there. Without this its own rest would look like that of the servers.
        there = [60 * min(1.0, count / most) if count and most else None for count in looks.get(name, [None] * 24)]
        found[name] = {
            "seen": there, "up": [None if value is None or minutes is None else minutes * value for value, minutes in zip(line, there)],
            "off": [None if value is None or minutes is None else minutes * (1 - value) for value, minutes in zip(line, there)],
        }
    for key, query in PAST_QUERIES.items():
        try:
            lines = cells_of(CARDS.ask_apart(query), metered=own_meters if key == "watts" else None)
        except HTTPException:
            continue  # Too much to ask at once on a large cluster. The others are still worth it.
        for name, line in lines.items():
            found.setdefault(name, {})[key] = [None if value is None else in_ledger(key, value) for value in line]
    boards = {name for name, cells in found.items() if "watts" in cells and watched.is_address(name)} - own_meters
    if twice(boards, own_meters, len(set(names.values()))):
        found = {name: cells for name, cells in found.items() if not watched.is_address(name) or name in names.values()}
    return found


def storage_now() -> list[dict[str, Any]]:
    """The total is what can be used, as df and every screen count it. "size" also has the room that only root may use."""
    return [{"place": disk["mountpoint"], "label": disk["label"], "kind": disk["fstype"], "total": disk["used_bytes"] + disk["free_bytes"], "used": disk["used_bytes"], "size": disk["total_bytes"]} for disk in every_disk()]


def past_of_storage(begin: date, end: date) -> dict[date, list[dict[str, Any]]]:
    """How full the storage was, day by day: what node_exporter of this server saw, and for shared storage what the graphs have."""
    now = {row["place"]: row for row in storage_now()}
    found: dict[date, dict[str, dict[str, Any]]] = {}
    folders = {item["name"]: item["folder"] or item["name"] for item in storage_view()["filesystems"]}
    for moment, row in HISTORY.hours(ledger.start_of(begin, LEDGER.zone), ledger.start_of(end + timedelta(days=1), LEDGER.zone)):
        for key, value in row.items():
            place = now.get(folders.get(key.removeprefix("storage:"), key.removeprefix("storage:"))) if key.startswith("storage:") else None
            if place:
                found.setdefault(ledger.day_of(moment, LEDGER.zone), {})[place["place"]] = {**place, "used": place["total"] * value / 100}
    if IS_WINDOWS:
        return {day: list(rows.values()) for day, rows in found.items()}
    names, own = hardware_names() or {}, socket.gethostname().split(".")[0]
    first = ledger.start_of(begin + timedelta(days=1), LEDGER.zone) - 60
    span = {"start": str(first), "end": str(first + 86400 * (end - begin).days), "step": "86400"}
    sizes: dict[str, dict[tuple[date, str], float]] = {"size": {}, "free": {}, "avail": {}}
    for key, table in sizes.items() if own in names.values() else ():
        for row in prometheus("/api/v1/query_range", {"query": f"last_over_time(node_filesystem_{key}_bytes[1d])", **span}).get("result", []):
            place = str(row["metric"].get("mountpoint") or "")
            if name_in(names, row["metric"]) == own and place in now:
                for moment, text in row.get("values", []):
                    table[ledger.day_of(float(moment), LEDGER.zone), place] = float(text)
    for (day, place), total in sizes["size"].items():
        # What root may still use is neither used nor free for the others.
        free, left = (sizes[key].get((day, place), math.nan) for key in ("free", "avail"))
        if total > 0 and 0 <= left <= free <= total:
            found.setdefault(day, {})[place] = {**now[place], "total": total - free + left, "used": total - free}
    return {day: list(rows.values()) for day, rows in found.items()}


def ledger_disks() -> list[dict[str, Any]]:
    labels = rack_layout()[3]
    return [{**box, "name": name_of_box(box, labels)} for box in disks_view() or []]


def ask_accounting(command: list[str], timeout: int) -> str:
    if IS_WINDOWS:
        raise HTTPException(status_code=503, detail=NO_SLURM_HERE)
    return slurm_jobs.run_slurm(command, timeout=timeout)


def own_troubles() -> list[dict[str, Any]]:
    """Without those that other clusters told: the report goes to the customer of this one."""
    return [row for row in WATCHER.problems.history() if not row["kind"].startswith("cluster.")]


NO_SLURM_HERE = "D-aquila Windows Edition에서는 Slurm을 쓰지 않습니다."
KEEPER = ledger.Keeper(LEDGER, ledger.Sources(
    servers=lambda: ledger_servers(), troubles=lambda: own_troubles(), storage=lambda: storage_now(), disks=lambda: ledger_disks(), graphs=lambda day: past_of_graphs(day),
    prometheus=lambda day: {} if IS_WINDOWS else past_of_prometheus(day), old_storage=lambda begin, end: past_of_storage(begin, end), slurm=lambda command, timeout: ask_accounting(command, timeout),
    stories=lambda: WATCHER.problems.stories(), beside={
        "work": lambda now: planned.note(LEDGER, WATCHER.pauses.now(WATCHER.time()), WATCHER.time()),
        "gear": lambda now: GEAR_DAYS.look(gear_view(), now, away_on_purpose()) if typed_gear() else None,
        "parts": lambda now: EXCHANGED.look(parts_view(0) or [], now),
        "services": lambda now: SERVICE_DAYS.look(SERVICES.rows(now), TASKS.rows(now), TASKS.counted(), now) if typed_services() or typed_tasks() else None,
    },
))
GEAR_DAYS = gear_days.Days(LEDGER)
EXCHANGED = exchanged.Parts(LEDGER)
SERVICE_DAYS = service_days.Days(LEDGER)


def report_settings() -> dict[str, Any]:
    return {**default_report(), **(RUNTIME_CONFIG.get("report") or {})}


def hardware_for_report(begin: float, end: float) -> dict[str, Any]:
    """What the board management of the servers says: {"events", "health", "noted", "inventory"}. Nothing where none of them ever answered."""
    looked = sum(bool(server["parts"]) for server in parts.BOOK.servers)
    if not looked:
        return {}
    return {"events": parts.events(begin, end), "health": parts.health(), "noted": parts.never_fine(), "inventory": parts.inventory(), "looked": looked, "unknown": len(parts.BOOK.servers) - looked}


def report_facts(begin: float, end: float) -> dict[str, Any]:
    """What is there now, beside the numbers of the ledger."""
    servers, view = upkeep_servers(), upkeep_view()
    devices = devices_in_racks()
    add_places([*servers, *devices])
    places = {device["name"]: device.get("place") or "" for device in devices}
    return {
        "cluster": message_writer().place, "servers": servers, "warranty": view["warranty"], "different": upkeep.different(view["versions"]),
        "disks": ledger_disks(), "hidden": with_hidden_disks(), "pools": checked_pools(), "alarms": bool(alarms_in_use()), "audit": AUDIT_LOG_PATH, "price": report_settings()["price"], "hardware": hardware_for_report(begin, end),
        "gear": [{**row, "rack": places.get(row["id"], "")} for row in gear_view()], "services": SERVICES.rows(time.time()), "tasks": TASKS.rows(time.time()),
    }


def add_places(servers: list[dict[str, Any]]) -> None:
    """Where each server stands in its rack, as somebody put it there. A place that D-aquila only guessed is not written into a report."""
    try:
        racks = {rack["id"]: rack["name"] for rack in hardware_view(servers)["racks"]}
    except Exception:  # noqa: BLE001 - the report is worth more than one column of it.
        log.exception("Could not find the places in the racks")
        return
    for server in servers:
        if server.get("pinned"):
            server["place"] = f"{racks.get(server['rack'], server['rack'])} · U{server['start_u']}"


def make_report(begin: date, end: date, tell: Callable[[float, str], None]) -> dict[str, Any]:
    span = (ledger.start_of(begin, LEDGER.zone), ledger.start_of(end + timedelta(days=1), LEDGER.zone))
    return report.make(LEDGER, HISTORY.hours, lambda: report_facts(*span), begin, end, tell, limits=alert_limits())


def server_day() -> date:
    return ledger.day_of(time.time(), LEDGER.zone)


REPORTS = report.Maker(make_report, server_day)


def report_time(begin: date, end: date) -> tuple[date, date]:
    """The days as they can be asked for. A report never goes beyond today."""
    end = min(end, server_day())
    if begin > end:
        raise HTTPException(status_code=422, detail="시작 날짜가 끝 날짜보다 늦습니다.")
    if (end - begin).days >= report.MOST_DAYS:
        raise HTTPException(status_code=422, detail=f"리포트 하나에는 {report.MOST_DAYS}일까지 담을 수 있습니다.")
    return begin, end


def shown_report_settings() -> dict[str, Any]:
    channels = RUNTIME_CONFIG.get("alert_channels") or {}
    return {**report_settings(), "mail_ready": messages.mail_ready(channels), "last": MONTHLY.outcome("whole"), "mails": report_mail.table(report_settings()), "outcomes": MONTHLY.outcomes(), "zone": time_zone_name(), "months": {"last": [day.isoformat() for day in report.last_month(server_day())], "today": server_day().isoformat()}, "first_day": LEDGER.first_day()}


@app.get("/api/report")
def get_report(begin: date, end: date, fresh: bool = False, username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    """The first question starts the work, the next ones say how far it is. The last one has the report."""
    begin, end = report_time(begin, end)
    answer = REPORTS.ask(begin, end, fresh)
    if answer["state"] != "ready":
        return answer
    settings = report_settings()
    cover = {key: settings[key] for key in ("customer", "company", "person", "phone")}
    return {"state": "ready", "report": {**answer["report"], "made": {**answer["report"]["made"], "by": session_user(username), "version": version.shown(OWN_VERSION)}, "cover": cover, "note": LEDGER.note(begin, end)}}


@app.get("/api/report.xlsx")
def get_report_file(request: Request, begin: date, end: date, kind: Literal["whole", "devices", "usage"] = "whole") -> Response:
    begin, end = report_time(begin, end)
    made = REPORTS.wait(begin, end)
    if made is None:
        raise HTTPException(status_code=503, detail="리포트를 만들지 못했습니다. 잠시 뒤 다시 시도하세요.")
    content = report.excel(made, language.of_reader(request.cookies), LEDGER.zone, kind)
    return Response(content, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", headers={"Content-Disposition": f'attachment; filename="{report.file_name(begin, end, kind)}.xlsx"'})


def time_zone_name() -> str:
    return str(getattr(LEDGER.zone, "key", "") or "")


@app.get("/api/report/settings")
def get_report_settings() -> dict[str, Any]:
    return shown_report_settings()


@app.post("/api/report/note")
def set_report_note(request: ReportNoteRequest, username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    """The opinion of the engineer about this time. An empty one takes it away."""
    user = session_user(username)
    require_permission(user, "admin.manage")
    begin, end = report_time(request.begin, request.end)
    shown = lambda: {"note": LEDGER.note(begin, end)}
    with SETTINGS_LOCK:
        request = after_others(request, {"text": (shown()["note"] or {}).get("text", "")}, shown)
        kept = LEDGER.keep_note(begin, end, request.text.strip(), user or "", time.time())
    if not kept:
        raise HTTPException(status_code=503, detail="의견을 저장하지 못했습니다. 서버의 디스크가 가득 찼거나 읽기 전용인지 확인하세요.")
    audit("report.note", user, {"begin": begin.isoformat(), "end": end.isoformat()})
    return {"note": LEDGER.note(begin, end)}


@app.post("/api/report/settings")
def set_report_settings(request: ReportSettingsRequest, username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    user = session_user(username)
    require_permission(user, "admin.manage")
    with changing_settings("report"):
        before = report_mail.wanted(report_settings())
        now = {**report_settings(), "mails": report_mail.table(report_settings())}
        values = read_report_form(after_others(request, now, shown_report_settings))
        RUNTIME_CONFIG["report"] = values
        save_runtime_config()
    MONTHLY.changed(before, time.time())
    REPORTS.forget()
    audit("report.settings", user, {"mails": {kind: row["when"] for kind, row in values["mails"].items() if row["when"] != "off"}, "recipients": len(values["recipients"])})
    return shown_report_settings()


def read_report_form(request: ReportSettingsRequest) -> dict[str, Any]:
    values = {key: " ".join(value.split()) if isinstance(value, str) else value for key, value in request.model_dump(exclude={"kind", "before"}).items()}
    kept = report_mail.table(report_settings())
    if values["mails"] is None:  # A page that knows only the one switch. What was chosen for the other kinds stays.
        whole = kept["whole"]
        values["mails"] = {**kept, "whole": {**whole, "when": ("off" if whole["when"] == "month" else whole["when"]) if not values["monthly"] else "month"}}
    values["mails"] = {**kept, **values["mails"]}  # A page may not know every kind.
    for kind, row in values["mails"].items():
        if row["when"] != "off" and row["when"] not in report_mail.KINDS[kind]:
            raise HTTPException(status_code=400, detail="이 리포트는 그렇게 자주 보낼 수 없습니다.")
        row["to"] = read_addresses(row["to"])
    values["mails"] = report_mail.table(values)
    values["recipients"] = read_addresses(values["recipients"])
    if not values["recipients"] and any(row["when"] != "off" and not row["to"] for row in values["mails"].values()):
        raise HTTPException(status_code=400, detail="리포트를 받을 메일 주소를 적으세요.")
    values["monthly"] = values["mails"]["whole"]["when"] == "month"  # An older version, after a way back, knows only this.
    return values


def read_addresses(typed: list[str]) -> list[str]:
    found = sorted({item.strip() for item in typed if item.strip()})
    wrong = next((item for item in found if not messages.valid_address(item)), None)
    if wrong:
        raise HTTPException(status_code=400, detail=f"메일 주소가 올바르지 않습니다: {wrong[:254]}")
    return found


def send_report(kind: str, when: str, begin: date, end: date, to: list[str], reader: str) -> None:
    """Raises messages.SendError with a reason that people understand. `when` tells how far back the inspection looks."""
    channels = RUNTIME_CONFIG.get("alert_channels") or {}
    if not messages.mail_ready(channels):
        raise messages.SendError("메일 서버가 설정되지 않았습니다.")
    place = message_writer().place
    if kind == "check":
        made = inspect({"day": 1, "week": 7}.get(when, 30), fresh=True)
        # It goes on where the last mail ended. That is longer ago when this one is late, after a month of 31 days, and after the day on which the clocks go back. And when one never went out, or the hour was changed.
        last = min(report_mail.at(begin, report_mail.table(report_settings())["check"]["hour"], SERVER_ZONE), LEDGER.fact("report_until:check") or math.inf)
        if last < made["past"]["begin"]:
            made = {**made, "past": inspection_past(made["days"], made["time"], last)}
        subject, text = inspection.short_form(made, place, reader, SERVER_ZONE)
        mail_report(channels, to, subject, subject, text, {"ok": "good", "bad": "bad"}.get(made["result"]["state"], "warn"), reader)
        return
    if kind == "devices":  # What is there now.
        begin = end = server_day()
    made = REPORTS.wait(begin, end)
    if made is None:
        raise messages.SendError("리포트를 만들지 못했습니다. 잠시 뒤 다시 시도하세요.")
    subject, text = report.short_form(made, LEDGER.note(begin, end), place, reader) if kind == "whole" else (report_mail.short_devices if kind == "devices" else report_mail.short_usage)(made, place, reader)
    light = made["glance"]["light"] if kind == "whole" else ""
    mail_report(channels, to, f"[D-aquila] {subject}", subject, text, light if light in mail_look.TONES else "plain", reader, {f"{report.file_name(begin, end, kind)}.xlsx": report.excel(made, reader, LEDGER.zone, kind)})


def mail_report(channels: dict[str, Any], to: list[str], subject: str, title: str, text: str, tone: str, reader: str, files: dict[str, bytes] | None = None) -> None:
    """With a button that opens the reports, when somebody has written down under which address people reach this page."""
    page = str(channels.get("page_url") or "").strip().partition("#")[0]
    link = (language.say("리포트 열기", reader), f"{page}#report" if page else "")
    messages.send_mail(channels, to, subject, f"{text}\n\n{': '.join(link)}" if page else text, files, drawn=mail_look.drawn(title, text, tone, reader, link))


@app.post("/api/report/test")
def test_report_mail(request: ReportTestRequest, username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    """Send one kind of report right now to the addresses in the form, saved or not. It is about the time that the next mail would be about."""
    user = session_user(username)
    require_permission(user, "admin.manage")
    values = read_report_form(request)
    row = values["mails"][request.kind]
    to = row["to"] or values["recipients"]
    if not to:
        raise HTTPException(status_code=400, detail="리포트를 받을 메일 주소를 적으세요.")
    when = row["when"] if row["when"] != "off" else report_mail.KINDS[request.kind][0] if request.kind == "check" else "month"
    begin, end = report.last_month(server_day())
    if request.kind == "check":  # It looks back from now.
        begin = end = server_day()
    elif when == "week":
        end = server_day() - timedelta(days=server_day().weekday() + 1)
        begin = end - timedelta(days=6)
    try:
        send_report(request.kind, when, begin, end, to, values["language"])
        partly = ""
    except messages.PartlySent as exc:  # The others have it, see Mails._look.
        partly = str(exc)
    except messages.SendError as exc:
        audit("report.test", user, {"kind": request.kind, "recipients": len(to)}, "error")
        return {"sent": False, "detail": str(exc)}
    MONTHLY.works_again(time.time())
    audit("report.test", user, {"kind": request.kind, "recipients": len(to)})
    return {"sent": True, "partly": bool(partly), "detail": partly or ", ".join(to)}


# ---------------------------------------------------------------------------
# The report about one trouble. See incident.py.
# ---------------------------------------------------------------------------


def lines_by_name(metric: str, first: int, step: int, count: int) -> dict[str, list[float | None]]:
    if metric in incident.OF_A_DEVICE:
        end = f":{'in' if metric == 'traffic' else metric}"
        return {key.removesuffix(end): cells for key, cells in HISTORY.at(first, step, count, of_servers=True).items() if gear.is_gear(key) and key.endswith(end)}
    lines, _ = lines_of_servers(metric, first, step, count)
    renamed = name_in_ledger()
    return {renamed(name): cells for name, cells in lines.items()}


def fill_of_place(place: str, first: int, step: int, count: int) -> list[float | None]:
    """How full a storage was, in percent, from the graphs. They know it by its name, the troubles by its folder."""
    folders = {item["name"]: item["folder"] or item["name"] for item in storage_view()["filesystems"]}
    kept = HISTORY.at(first, step, count)
    return next((cells for key, cells in kept.items() if key.startswith("storage:") and place in {folders.get(key.removeprefix("storage:")), key.removeprefix("storage:")}), [])


def servers_with_warranty() -> list[dict[str, Any]]:
    servers = with_devices(upkeep_servers())
    until = {row["name"]: row["until"] for row in upkeep.warranties(servers, upkeep_settings()["warranty_inventory"], server_day())["servers"]}
    return [
        {"name": server["name"], "model": " ".join(filter(None, (server["vendor"], server["model"]))), "serial": server["serial"], "until": until.get(server["name"], ""), "versions": server["versions"]}
        for server in servers if server["kind"] != hardware.BOX
    ]


def logs_around(begin: float, end: float, servers: set[str]) -> dict[str, Any] | None:
    LOGS.take(4)
    return SERVER_LOGS.around(begin, end, servers)


INCIDENTS = incident.Incidents(LEDGER, incident.Sources(
    troubles=lambda: own_troubles(), stories=lambda: WATCHER.problems.stories(), lines=lambda metric, first, step, count: lines_by_name(metric, first, step, count),
    storage=lambda place, first, step, count: fill_of_place(place, first, step, count), logs=lambda begin, end, servers: logs_around(begin, end, servers),
    slurm=lambda command, timeout: ask_accounting(command, timeout), servers=lambda: servers_with_warranty(),
))
NO_INCIDENT = "이 장애의 기록이 없습니다. 목록에서 다시 고르세요."


def with_cover(shown: dict[str, Any] | None, user: str | None) -> dict[str, Any]:
    if shown is None:
        raise HTTPException(status_code=404, detail=NO_INCIDENT)
    settings = report_settings()
    return {
        **shown, "zone": time_zone_name(), "cluster": message_writer().place, "version": version.shown(OWN_VERSION), "reader": user or "",
        "cover": {key: settings[key] for key in ("customer", "company", "person", "phone")}, "may": has_permission(user, "alerts.care"),
    }


@app.get("/api/incidents")
def list_incidents(days: int = 92) -> dict[str, Any]:
    """The troubles of so many days, each with the report that somebody wrote about it."""
    return {**INCIDENTS.overview(max(1, min(days, ledger.KEEP_DAYS)), time.time()), "zone": time_zone_name(), "cleared": RUNTIME_CONFIG.get("troubles_cleared") or None}


@app.get("/api/incidents/{name}")
def get_incident(name: str, username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    return with_cover(INCIDENTS.view(name, time.time()), session_user(username))


@app.get("/api/incidents/{name}/facts")
def get_incident_facts(name: str) -> dict[str, Any]:
    """What the logs, the graphs and Slurm say about it. This may take a while, so the page asks for it by itself."""
    found = INCIDENTS.facts(name, time.time())
    if found is None:
        raise HTTPException(status_code=404, detail=NO_INCIDENT)
    return found


@app.post("/api/incidents/{name}")
def save_incident(name: str, request: IncidentRequest, username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    """The page saves by itself while somebody writes. What another one changed meanwhile comes back as "clash"."""
    user, now = carer(username), time.time()
    texts = {field: text.model_dump() for field, text in request.texts.items() if field in incident.TEXTS}
    wanted = {"texts": texts, "add": [line.model_dump() for line in request.add], "remove": request.remove, "with": request.together}
    done = INCIDENTS.save(name, wanted, user or "D-aquila", now)
    if done is None:
        raise HTTPException(status_code=404, detail=NO_INCIDENT)
    if not done["saved"]:
        raise HTTPException(status_code=503, detail="보고서를 저장하지 못했습니다. 서버의 디스크가 가득 찼거나 읽기 전용인지 확인하세요.")
    if done["changed"]:
        REPORTS.forget()  # The report of the month has the cause and what was done.
    if done["changed"] and INCIDENTS.is_news(name, user or "", now):
        audit("report.incident", user, {"name": done["report"]["rows"][0]["title"], "id": name})
    return {"clash": done["clash"], "report": with_cover(done["report"], user)}


# ---------------------------------------------------------------------------
# Everything about one server on one page. See one_server.py.
# ---------------------------------------------------------------------------


def whole_servers() -> dict[str, dict[str, Any]]:
    servers = upkeep_servers()
    add_places(servers)
    return {server["name"]: server for server in servers}


# Every open page of a server asks again after 15 seconds. They share one answer, like those that look at the racks.
WHOLE_SERVERS = InTime(lambda: whole_servers(), {}, good_for=5)
MOST_IN_A_NOTE = 2000


def server_asked_for(name: str) -> dict[str, Any]:
    servers = WHOLE_SERVERS.take(10)
    if not servers:
        raise HTTPException(status_code=503, detail="서버 목록을 아직 읽지 못했습니다. 잠시 뒤에 다시 시도하세요.")
    found = servers.get(name)
    if not found or found["kind"] == hardware.BOX:
        raise HTTPException(status_code=404, detail="지금은 이 서버를 찾을 수 없습니다. 잠시 뒤에 다시 시도하세요.")
    return found


def note_in_alarms(server: str) -> str:
    """The first line of what stands on the page of this server. The alarms may call it otherwise than the lists do, but nobody may get the note of another server whose name begins like this one."""
    notes = RUNTIME_CONFIG.get("server_notes") or {}
    if server not in notes and notes:
        there = {name for name, about in LEDGER.servers().items() if about["last"] > time.time() - 86400}
        called = {name for name in there.union(notes) if care.one_name(name) == care.one_name(server)}
        server = called.pop() if len(called) == 1 else ""
    return one_server.first_line(one_server.note_in(notes, server))


@app.get("/api/servers/{name}")
def get_server(name: str, username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    """How this server is now, and what it is made of."""
    user, server = session_user(username), server_asked_for(name)
    size, dates = server.get("measured_size") or {}, upkeep.warranties([server], upkeep_settings()["warranty_inventory"], server_day())["servers"]
    kept = ("name", "label", "kind", "vendor", "model", "virtual", "serial", "versions", "gpu_total", "gpu_model", "gpus", "disks", "disks_hidden", "watts", "watts_from", "partitions", "boot_time", "inside")
    return {
        **{key: server.get(key) for key in kept}, "cores": server["cpu_total"] or size.get("cores") or None, "memory_mb": server["mem_total_mb"] or size.get("memory_mb") or None, "place": server.get("place") or "",
        "warranty": {key: dates[0][key] for key in ("tag", "until", "days")} if dates and dates[0]["until"] else None, "note": one_server.note_in(RUNTIME_CONFIG.get("server_notes"), name), "may": has_permission(user, "alerts.care"),
    }


@app.get("/api/servers/{name}/past")
def get_past_of_server(name: str, most: Annotated[int, Query(ge=1, le=20000)] = one_server.MOST_EVENTS) -> dict[str, Any]:
    """What happened to this server, the newest first."""
    server, now = server_asked_for(name), time.time()
    keys, others = {care.one_name(key) for key in {name, *server["known_as"]}}, WHOLE_SERVERS.last.keys() - {name}
    is_it = lambda called: called == name or bool(called) and called not in others and care.one_name(called) in keys
    boxes = {box["id"] for box in disks_view() or [] if box["host"] and is_it(box["host"])}
    started = now - server["uptime_seconds"] if server["on"] and server["uptime_seconds"] is not None else None
    found = one_server.events(LEDGER, is_it, boxes, now, started, (server["inside"] or {}).get("start"))
    since = min((about["first"] for known, about in LEDGER.servers().items() if is_it(known)), default=None)
    return {"events": found[:most], "more": max(0, len(found) - most), "since": since, **unread_ledger()}


class ServerNoteRequest(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    text: str = Field(default="", max_length=MOST_IN_A_NOTE)
    before: dict[str, Any] | None = None


@app.post("/api/servers/note")
def set_server_note(request: ServerNoteRequest, username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    """What the people know about this server. An empty note takes the old one away."""
    user = carer(username)
    name = server_asked_for(request.name)["name"]
    shown = lambda: {"note": one_server.note_in(RUNTIME_CONFIG.get("server_notes"), name)}
    with changing_settings("server_notes"):
        old = (shown()["note"] or {}).get("text", "")
        request = after_others(request, {"text": old}, shown)
        text = incident.clean_text(request.text, MOST_IN_A_NOTE)
        if text == old:
            return shown()
        notes = {key: note for key, note in (RUNTIME_CONFIG.get("server_notes") or {}).items() if key != name}
        RUNTIME_CONFIG["server_notes"] = {**notes, name: {"text": text, "by": user or "D-aquila", "time": time.time()}} if text else notes
        save_runtime_config()
    audit("servers.note", user, {"server": name, "text": text[:200]})
    return shown()


SUMMED_BY = 3  # By this hour the jobs of yesterday are counted, see ledger.SETTLED.


def ready_to_send(kind: str) -> bool:
    """Right after the start nobody knows yet how things are. When the first look does not come, the inspection goes out all the same and says so.

    A report with jobs that is due in the first hours of the night waits until those of the last day are counted.
    """
    if WATCHER.behind:
        return False  # By this clock a mail of last year may be due. After it the one of today would go out once more.
    if kind == "check":
        return LOOKED["at"] > -math.inf or time.monotonic() - STARTED > 900
    if kind == "devices" or datetime.now(LEDGER.zone).hour >= SUMMED_BY or (LEDGER.fact("accounting") or {}).get("ok") is False:
        return True
    return (server_day() - timedelta(days=1)).isoformat() in LEDGER.filled("jobs")


MONTHLY = report_mail.Mails(LEDGER, lambda: report_mail.wanted(report_settings()), lambda kind, when, begin, end, to: send_report(kind, when, begin, end, to, report_settings()["language"]), ready_to_send)


# ---------------------------------------------------------------------------
# The inspection: how everything is right now, for somebody who signs it. See inspection.py.
# ---------------------------------------------------------------------------


def places_with_disks(own: str) -> list[dict[str, Any]]:
    """How full every disk is that somebody measured just now, on all servers. What many servers share counts once."""
    found = [{"name": disk["mountpoint"], "percent": disk.get("usage_percent"), "silent": bool(disk.get("silent"))} for disk in every_disk(and_silent=True)]
    names, places = {place["name"] for place in found}, set()
    for server, several in (SPACES["servers"] if time.monotonic() - SPACES["at"] < 10 * SPACES_SECONDS else {}).items():
        for disk in several:
            folder = disk["folder"]
            place = SPACES.get("called", {}).get((server, folder), folder) if disk["shared"] else "" if server == own else f"{server}:{folder}"
            if not place or place in places | names:
                continue
            name = f"{server} {folder}" if not disk["shared"] else folder if folder not in names else place.removeprefix(spaces.SHARE)  # Two file servers can be mounted at the same folder.
            places.add(place)
            names.add(name)
            found.append({"name": name, "percent": disk["percent"], "silent": False, "place": place})
    return found


def bays_to_inspect() -> list[dict[str, Any]] | None:
    boxes, labels = disks_view(), rack_layout()[3]
    if boxes is None:
        return None
    return [
        {"place": f"{box['id']}:{bay['slot']}", "box": name_of_box(box, labels), "name": f"{name_of_box(box, labels)} {disks.name_of(bay)}", "state": bay["state"], "why": bay["why"], "nearly_worn": bay.get("nearly_worn", ""), "server": one_name(box["host"]) if box["host"] else "", "looked": box["looked"]}
        for box in boxes for bay in box["slots"]
    ]


def gear_to_inspect() -> list[dict[str, Any]]:
    return [
        {
            "server": row["id"], "label": row["label"], "kind": row["kind"], "reach": row["reach"], "load": row.get("load"),
            "wrong": [(gear.in_a_title(row["kind"], one), one["level"], f"{gear.kind_of(row, one)}:{row['name']}:{one['kind']}:{one['name']}") for one in row["parts"] if one["level"] in gear.TROUBLES]
            + [(gear.of_a_port(port), port["level"], f"{gear.LINK_KIND}:{row['name']}:port {port['name']}") for port in row["ports"].values() if port["level"] in gear.TROUBLES],
            "noted": gear.never_fine(row),
        }
        for row in gear_view()
    ]


def services_to_inspect() -> list[dict[str, Any]]:
    return [{key: row[key] for key in ("id", "name", "state")} for book in (SERVICES, TASKS) for row in book.rows(time.time())]


def parts_to_inspect() -> list[dict[str, Any]] | None:
    servers = parts_view()
    if servers is None:
        return None
    rows = []
    for server in servers:
        its, unused = [one for several in server["parts"].values() for one in several if one["level"] not in {"empty", "unknown"} and not one.get("spare")], parts.unused(server["parts"])
        if server["reach"] != "virtual" or its:
            rows.append({
                "name": server["name"], "label": server["label"], "count": len(its) - len(unused), "old": server["old"] or server["reach"] not in {"ok", "virtual", "none"},
                "noted": parts.noted(server["parts"]), "unused": unused,
                # With its kind, because a processor and its temperature can have the same name.
                **{level: [(kind, one["name"]) for kind, several in server["parts"].items() for one in several if one["level"] == level and not one.get("quiet")] for level in ("bad", "warn")},
            })
    return rows


def inspection_facts() -> inspection.Facts:
    """Everything that D-aquila knows already. A question that goes wrong leaves None behind, and its area is not called fine then."""
    now, own, seen = time.time(), socket.gethostname().split(".")[0], WATCHER.problems.seen

    def asked(name: str, question: Callable[[], Any]) -> Any:
        try:
            return question()
        except Exception as exc:  # noqa: BLE001 - one answer that is missing must not take away the others.
            log.warning("The inspection could not read something (%s): %s", name, exc)
            return None

    facts = inspection.Facts(now=now, zone=SERVER_ZONE, windows=IS_WINDOWS, limits=alert_limits())
    facts.looked = time.monotonic() - LOOKED["at"] if LOOKED["at"] > -math.inf else None
    facts.problems = [row for row in WATCHER.problems.now(now) if not row["kind"].startswith("cluster.")]
    # Slurm may have written down that it began earlier than D-aquila came to see it. The list of what happened says so, too.
    began = asked("record", lambda: {f"{row['kind']}:{row['place']}": row["since"] for row in report.troubles(LEDGER, now - 86400, now, now)["rows"] if row["open"]}) or {}
    facts.problems = [{**row, "since": min(row["since"], began.get(row["key"], row["since"]))} for row in facts.problems]
    if IS_WINDOWS:
        facts.programs = []
    else:
        try:
            rows = targets()["targets"]
            facts.prometheus = "ok"
            names = hardware_names() or {}
            facts.programs = [{"server": name, "name": f"{name} ({row['job']})", "up": row["health"] == "up", "answered": bool(row.get("answered", True))} for row in rows for name in [server_of(row, names)]]
        except HTTPException:
            facts.prometheus = "away" if "prometheus" in seen else "none"
            facts.programs = None if facts.prometheus == "away" else []
    everything = asked("servers", upkeep_servers)
    if everything is not None:
        servers = [server for server in everything if server["kind"] != hardware.BOX]
        planned_away = away_on_purpose()
        facts.problems = [row for row in facts.problems if not (row["kind"] in planned.ABSENT and planned_away(row["server"]))]
        resting = {server["name"] for server in servers if is_resting(server["state"]) or planned_away(server["name"])}
        facts.programs = facts.programs and [{**row, "resting": not row["up"] and row["answered"] and row["server"] in resting} for row in facts.programs]
        facts.servers = [
            {
                "name": server["name"], "label": server["label"], "on": server["on"], "own": server["name"].split(".")[0] == own, "virtual": server["virtual"], "gpu_total": server["gpu_total"], "gpus": len(server["gpus"]),
                "asleep": bool(ASLEEP.search(server["state"])), "planned": alerts.is_planned(server["state"]) or planned_away(server["name"]),
                "hottest": max((card["temp"] for card in server["gpus"] if card["temp"] is not None), default=None),
                "model": f"{server['vendor']} {server['model']}" if server["model"] else "", **(server.get("measured_size") or {}), "cards": 0 if server.get("gpu_slices") else server["gpu_total"],
            }
            for server in servers
        ]
        nodes_here = [server for server in servers if server["kind"] == "slurm"]
        facts.slurm = "ok" if nodes_here else "away" if "slurm" in seen else "none"
        facts.nodes = [{"name": server["name"], "condition": server["condition"], "planned": alerts.is_planned(server["state"]) or server["condition"] in {"down", "warn"} and planned_away(server["name"])} for server in nodes_here if server["condition"] != "watched"]  # A login server that Slurm lists takes no jobs.
        there = {name for server in servers for name in (server["name"], server["name"].split(".")[0])}
        facts.noted = [name for name, about in LEDGER.servers().items() if about["last"] > now - 86400 and not {name, name.split(".")[0]} & there]
        warranty = asked("warranty", lambda: upkeep.warranties(with_devices(everything), upkeep_settings()["warranty_inventory"], server_day()))
        if warranty is not None:
            facts.warranty = upkeep.ending(warranty)
            facts.undated = sum(row["days"] is None for several in warranty.values() for row in several)
        called = {name: node["name"] for node in LOOKED["nodes"] for name in names_of(node)}
        measured = {called.get(name, name) for name in list(SPACES["servers"])} if time.monotonic() - SPACES["at"] < 10 * SPACES_SECONDS else set()
        facts.spaces_of = {server["name"] for server in servers if {server["name"], server["name"].split(".")[0]} & measured}
        if time.monotonic() - INSIDE["at"] < inspection.OLD_LOOK:
            told = [(server["label"], inside_of(server)) for server in servers]
            facts.inside = {
                label: {part: [row[name] for row in about[part] if row["before"] and not row["ignored"]] for part, name in (("stopped", "unit"), ("missing", "folder"))}
                for label, about in told if about and about["stopped"] is not None and about["missing"] is not None
            }
            facts.drivers = {server["name"] for server in servers if (about := inside_of(server)) and about["driver"]}
    memory = devices.remembered(list(seen))
    facts.gpus = {server: int(count) for server, (count,) in memory["gpus"].items()}
    facts.links_known = len(memory["link"])
    fresh = facts.prometheus == "ok" and time.monotonic() - DEVICES["at"] < inspection.OLD_LOOK
    for server in facts.servers or []:
        ports = DEVICES.get("ports", {}).get(server["name"]) if fresh else None
        # The cards that were seen. Only where nobody measures them, how many Slurm was told to be there.
        server |= {"cards": max(server["gpus"], facts.gpus.get(server["name"], 0)) or server["cards"], "speeds": {name: port.speed for name, port in (ports or {}).items() if port.active}}
    if fresh:
        facts.clocks, facts.measured = len(DEVICES["measured"]), set(DEVICES["measured"])
        facts.links = sum(place.rpartition(":")[0] in DEVICES["measured"] for place in memory["link"])
    if facts.prometheus == "ok" and time.monotonic() - SIGNS["at"] < signs.EVERY + inspection.OLD_LOOK:
        facts.counted, facts.damage = SIGNS["counted"], SIGNS["lines"]
    facts.spaces = asked("disk space", lambda: places_with_disks(own))
    facts.storage = asked("storage", lambda: [] if IS_WINDOWS else [{"name": server["name"], "state": server["state"]} for server in storage_view()["servers"]])
    facts.disks = asked("disks", bays_to_inspect)
    if facts.disks is not None and not IS_WINDOWS:
        without = READ_WITHOUT["disks"]
        facts.asking, facts.arrays, facts.boards = without["asking"], unheard_in(ARRAYS, without["arrays"]), unheard_in(BOARD_DISKS, without["boards"])
        facts.arrays_locked = ASKED_ARRAYS.last["state"] in {"open", "lost"}
    facts.hidden = asked("hidden disks", hidden_disks) or []
    facts.tells = set(DISKS_HIDDEN["servers"])
    facts.unchecked = asked("checks of pools", lambda: [f"{row['server']} {row['name']}" for row in checked_pools() if row["state"] == "unchecked"]) or []
    facts.parts = asked("parts", parts_to_inspect)
    facts.gear = asked("devices", gear_to_inspect)
    facts.services = asked("services", services_to_inspect)
    facts.air = asked("air", lambda: {server["label"]: server["inlet"] for server in parts_view() or [] if server.get("inlet") is not None and now - (server.get("looked") or 0) < parts.Servers.GOOD_FOR})
    recent = asked("power", lambda: HISTORY.rows(now - 120))
    facts.watts = recent[-1][1].get("power") if recent else None
    facts.ways = asked("alarms", alarms_in_use)
    told = WATCHER.status()
    facts.ways_last, facts.ways_sent, facts.ways_named = told["last"], told["sent"], names_of_ways()
    facts.drill = WATCHER.drill.last if WATCHER.drill else None
    facts.unheard, facts.lost = ([alerts.PROBLEMS[kind] for kind in kinds] for kinds in (unheard_problems(), [kind for kind in lost_problems() if kind in alerts.URGENT]))
    facts.copies, facts.copy_trouble = asked("copies", lambda: keeping.copies(GENERATED_DIR)), BACKUPS.trouble
    facts.copied_away = (copy_away.read(GENERATED_DIR) or {}).get("last") or 0
    return facts


def inspection_past(days: int, now: float, last: float = math.inf) -> dict[str, Any]:
    begin = min(now - days * 86400, last)
    first = math.ceil(begin / 3600) * 3600
    hours = {when for when, _ in HISTORY.hours(first - 2 * 86400, now)}
    here = sorted(when for when in hours if when >= first)
    since = here[0] if here and len(here) == len(hours) else begin if hours else None  # Nothing before it: D-aquila came in this time.
    gaps = sum(hour not in hours for hour in range(first, int((now - 120) // 3600) * 3600, 3600))  # The hour that is just over is written down a little later.
    return inspection.past(report.troubles(LEDGER, begin, now, now)["rows"], LEDGER.disks(begin, now), begin, now, gaps, since)


INSPECTED: dict[int | str, dict[str, Any]] = {}  # "made": what the page shows. "draft": what is kept of it when somebody signs, and "id" the name of that, once it has one.
INSPECTION_LOCK = threading.Lock()
INSPECTION_SECONDS = 20  # Several people who open it at once get the same one.


def ends_of_problems(begin: float) -> list[inspection.End]:
    """How the problems ended since then. The ledger is written once a minute, and only when an end is sure. What stands on the screens as over is over here, too."""
    begin -= 900  # The ledger does not write down every minute when it saw one last.
    now = [(row["kind"], row["place"], row["server"], row["ended"], row.get("how") or "") for row in WATCHER.problems.history(at_once=True) if row["ended"] is not None and row["ended"] >= begin]
    return [*LEDGER.ends(begin), *now]


def inspect(days: int | str, fresh: bool = False, keeps: bool = False) -> dict[str, Any]:
    """days: how far it looks back. "last" is until the last paper that was kept, or one day where there is none. keeps: for somebody who may keep it. Nobody else needs a draft, and there is not room for many."""
    with INSPECTION_LOCK:
        known = INSPECTED.get(days)
        if not known or not 0 <= time.time() - known["made"]["time"] < (2 if fresh else INSPECTION_SECONDS):
            known = INSPECTED[days] = make_inspection(days)
        if keeps and not known["id"]:
            known["id"] = DRAFTS.add(papers.CHECK, known["draft"])
        return {**known["made"], "id": known["id"] if keeps else ""}


def make_inspection(days: int | str) -> dict[str, Any]:
    made = inspection.make(inspection_facts())
    now, last = made["time"], papers.Papers(LEDGER).last(papers.CHECK)
    back = 1 if days == "last" and not last else days
    past = inspection_past(0, now, max(last["time"], now - ledger.PAST_DAYS * 86400)) if back == "last" else inspection_past(back, now)
    since, things = inspection.since_last(last, made.pop("book"), ends_of_problems(last["time"]) if last else ())
    made |= {"days": back, "past": past, "since": since}
    return {"made": made, "draft": {"paper": {**made, **things}, "after": last["number"] if last else 0}, "id": ""}


def cover_of_a_paper(user: str | None) -> dict[str, Any]:
    settings = report_settings()
    return {"day": ledger.day_of(time.time(), LEDGER.zone).isoformat(), "place": message_writer().place, "zone": time_zone_name(), "by": user, "version": version.shown(OWN_VERSION), "cover": {key: settings[key] for key in ("customer", "company", "person", "phone")}}


@app.get("/api/inspection")
def get_inspection(days: Literal["last", "1", "7", "30"] = "1", fresh: bool = False, username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    user = session_user(username)
    return {**inspect(days if days == "last" else int(days), fresh, has_permission(user, "alerts.care")), **cover_of_a_paper(user)}


# ---------------------------------------------------------------------------
# Papers that are kept: see papers.py
# ---------------------------------------------------------------------------


DRAFTS = papers.Drafts()
PAPER_LOCK = threading.Lock()


@app.get("/api/papers/{kind}")
def get_papers(kind: papers.Kind) -> dict[str, Any]:
    return {"rows": papers.Papers(LEDGER).rows(kind), "zone": time_zone_name()}


@app.get("/api/papers/{kind}/{number}")
def get_paper(kind: papers.Kind, number: int = PathNumber(ge=1, le=10**9)) -> dict[str, Any]:
    paper = papers.Papers(LEDGER).get(kind, number)
    if paper is None:
        raise HTTPException(status_code=404, detail=papers.NOT_THERE)
    return handover.shown(paper) if kind == papers.HANDOVER else {key: value for key, value in paper.items() if key not in {"things", "dark"}}


@app.post("/api/papers/check")
def keep_inspection(request: papers.CheckRequest, username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    """Keep an inspection as it was shown, with what somebody wrote below it."""
    user, typed = carer(username), {name: text.strip() for name, text in request.typed.model_dump().items()}
    with PAPER_LOCK:
        book, draft = papers.Papers(LEDGER), DRAFTS.get(papers.CHECK, request.id)
        if draft is None:
            raise HTTPException(status_code=400, detail="만든 지 오래되었거나 D-aquila가 다시 켜져서, 이 점검은 더 보관할 수 없습니다. '다시 확인'을 누른 뒤에 보관하세요.")
        if draft.get("kept") == (user, typed):
            return {"number": draft["number"]}
        last = max((row["number"] for row in book.rows(papers.CHECK)), default=0)
        if last != draft["after"]:  # The comparison is with another paper than the last one.
            raise HTTPException(status_code=409, detail=f"그사이에 점검 보고서 제{last}호가 보관되었습니다. '다시 확인'을 누른 뒤에 보관하세요.")
        paper = {**draft["paper"], **cover_of_a_paper(user), "typed": typed}
        since = paper["since"]
        brief = {"checked": paper["time"], "state": paper["result"]["state"], "person": typed["by"], **({"changes": {name: since[name]["count"] for name in ("new", "solved", "still", "unsure")}} if since else {})}
        number = book.keep(papers.CHECK, time.time(), user or "", brief, paper)
        if number is None:
            raise HTTPException(status_code=503, detail=papers.NOT_WRITTEN)
        draft.update(kept=(user, typed), number=number)
    with INSPECTION_LOCK:
        INSPECTED.clear()  # The next one is compared with this paper.
    audit("report.check", user, {"number": number})
    return {"number": number}


def look_for_a_handover() -> dict[str, Any]:
    """Everything that the paper about a handover needs, as it is now. See handover.py."""
    facts = inspection_facts()
    made, view, servers = inspection.make(facts), upkeep_view(), upkeep_servers()
    add_places(servers)
    parts_now, labels = parts_view(), labels_by_one_name()
    paper = handover.draft(
        made, made.pop("book"), report.equipment(servers, view["warranty"]), {server["name"]: server.get("on") for server in servers}, gear_view(), parts_now, None if disks_view() is None else ledger_disks(),
        looked=facts.looked is not None, asking=facts.asking or not IS_WINDOWS and READ_WITHOUT["parts"]["asking"], arrays=facts.arrays, boards={labels.get(one_name(name)) or name: state for name, state in facts.boards.items()}, different=upkeep.different(view["versions"]), open_login=any(check["id"] == "login-private" and check["state"] in {"warn", "todo"} for check in view["checks"]), one_name=one_name,
    )
    return {"paper": paper, "away": {one_name(name) for name in facts.noted}, "blind": "away" in {facts.prometheus, facts.slurm}}


HANDED: dict[str, Any] = {}
HANDOVER_LOCK = threading.Lock()


def handed_over_now(fresh: bool = False, keeps: bool = False) -> dict[str, Any]:
    """Several people who open it at once get the same one. keeps: for somebody who may keep it, see inspect()."""
    with HANDOVER_LOCK:
        if not HANDED or not 0 <= time.monotonic() - HANDED["at"] < (2 if fresh else INSPECTION_SECONDS):
            found = look_for_a_handover()
            HANDED.update(found, at=time.monotonic(), id="")
        if keeps and not HANDED["id"]:
            HANDED["id"] = DRAFTS.add(papers.HANDOVER, {"paper": HANDED["paper"]})
        return {**HANDED, "id": HANDED["id"] if keeps else ""}


def paper_of_a_handover(number: int) -> dict[str, Any]:
    paper = papers.Papers(LEDGER).get(papers.HANDOVER, number)
    if paper is None:
        raise HTTPException(status_code=404, detail=papers.NOT_THERE)
    return paper


@app.get("/api/handover")
def get_handover(fresh: bool = False, username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    """The draft: what would stand in the paper if somebody kept it now."""
    user = session_user(username)
    now = handed_over_now(fresh, has_permission(user, "admin.manage"))
    return {**handover.shown(now["paper"]), "id": now["id"], **cover_of_a_paper(user)}


@app.post("/api/papers/handover")
def keep_handover(request: handover.HandoverRequest, username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    user, typed = session_user(username), request.typed.model_dump(mode="json")
    require_permission(user, "ops.view")
    require_permission(user, "admin.manage")
    if typed["logo"] and not handover.is_a_picture(typed["logo"]):
        raise HTTPException(status_code=400, detail="그림을 읽지 못했습니다. PNG나 JPEG 파일을 고르세요.")
    with PAPER_LOCK:
        draft = DRAFTS.get(papers.HANDOVER, request.id)
        if draft is None:
            raise HTTPException(status_code=400, detail="만든 지 오래되었거나 D-aquila가 다시 켜져서, 이 초안은 더 보관할 수 없습니다. '다시 확인'을 누른 뒤에 보관하세요.")
        paper = draft["paper"]
        if paper["waits"]:
            raise HTTPException(status_code=409, detail="부품과 디스크를 아직 다 읽지 못해서 보관할 수 없습니다. 잠시 뒤 '다시 확인'을 누르세요.")
        if "kept" in draft:
            if draft["kept"] == (user, typed):
                return {"number": draft["number"]}
            raise HTTPException(status_code=409, detail=f"이 초안은 제{draft['number']}호로 이미 보관되었습니다. '다시 확인'을 누른 뒤에 보관하세요.")
        paper = {**{key: value for key, value in paper.items() if key != "waits"}, **cover_of_a_paper(user), "typed": typed}
        brief = {"day": typed["day"], "giver": typed["giver"], "taker": typed["taker"], **{key: paper["sums"][key] for key in ("servers", "parts", "disks")}}
        number = papers.Papers(LEDGER).keep(papers.HANDOVER, time.time(), user or "", brief, paper)
        if number is None:
            raise HTTPException(status_code=503, detail=papers.NOT_WRITTEN)
        draft.update(kept=(user, typed), number=number)
    audit("report.handover", user, {"number": number})
    return {"number": number}


@app.get("/api/papers/handover/{number}/changes")
def get_changes_since_handover(number: int = PathNumber(ge=1, le=10**9)) -> dict[str, Any]:
    """What is different now from that paper."""
    paper, now = paper_of_a_handover(number), handed_over_now()
    found = handover.compare(paper, now["paper"], LEDGER.disks(paper["time"], time.time()), now["away"], now["blind"])
    return {**found, "time": now["paper"]["time"], "waits": now["paper"]["waits"], "number": number, "since": paper["time"], "zone": time_zone_name()}


@app.get("/api/papers/handover/{number}/excel")
def get_file_of_handover(request: Request, number: int = PathNumber(ge=1, le=10**9)) -> Response:
    content = handover.excel(paper_of_a_handover(number), language.of_reader(request.cookies), LEDGER.zone)
    return Response(content, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", headers={"Content-Disposition": f'attachment; filename="D-aquila-handover-{number}.xlsx"'})


# ---------------------------------------------------------------------------
# What somebody who helps would ask for first, as a text to read and to save. See support.py.
# ---------------------------------------------------------------------------


SUPPORT, SUPPORT_LOCK = support.Asked(), threading.Lock()


def support_self() -> list[support.Line]:
    memory, system, way = psutil.virtual_memory(), read_os_release(), certificates.TLS.view()
    return [
        ("버전", version.shown(OWN_VERSION) or "모름"), ("설치 방식", "Windows Edition" if IS_WINDOWS else "관제 전용" if MODE.monitor else "전체 설치"), ("켜진 뒤 지난 시간", human_duration(time.monotonic() - STARTED)),
        ("서버", socket.gethostname()), ("운영체제", " ".join(filter(None, [system.get("pretty_name"), platform.release(), platform.machine()]))),
        ("CPU와 메모리", f"{os.cpu_count()} CPU, {memory.total / 1024 ** 3:.0f} GB, {memory.available / 1024 ** 3:.1f} GB free"),
        ("HTTPS", [support.used(way["on"]), *([way["trouble"]] if way["trouble"] else [])]), ("로그인 확인 방법", AUTH_MODE), ("시간대", time_zone_name() or "모름"),
    ]


def support_links() -> list[support.Line]:
    if IS_WINDOWS:
        return []
    found = discovery()["prometheus"]
    rows: list[support.Line] = [("Prometheus", [found["url"], "|", "정상" if found["ready"] else found["problem"]])]
    if found["ready"]:
        with suppress(HTTPException):
            rows.append(("Prometheus 버전", str(prometheus("/api/v1/status/buildinfo").get("version") or "모름")))
        size = lambda name: f"{found['kept'][name] / 1024 ** 3:.1f} GB" if name in found["kept"] else "-"  # noqa: E731
        rows.append(("Prometheus가 보관하는 값", f"{found['kept'].get('days', '-')} d, {size('bytes')} (max {found['kept'].get('limit_days', '-')} d, {size('limit_bytes')})"))
        asked = targets()["targets"]
        rows += [(job, f"{sum(row['health'] == 'up' for row in asked if row['job'] == job)} / {number}") for job, number in sorted(Counter(row["job"] for row in asked).items())]
        silent = [row for row in asked if row["health"] != "up"]
        rows += [("", ["-", str(row["instance"]), str(row.get("lastError") or "")[:160]]) for row in silent[:20]]
    if slurm_here():
        try:
            rows.append(("Slurm", f"{slurm_jobs.run_slurm(['sinfo', '--version'], timeout=10).strip()[:80]} ({slurm_jobs.active_client()})"))
        except HTTPException as exc:
            rows.append(("Slurm", str(exc.detail)))
    boards = boards_view()
    return [*rows, ("서버 관리 보드 (BMC)", f"{boards['count']} ({boards['state']})")]


def support_files() -> list[support.Line]:
    disk = psutil.disk_usage(str(GENERATED_DIR))
    when, copies, away = message_writer().when, keeping.copies(GENERATED_DIR), copy_away.shown(GENERATED_DIR, time.time())
    trouble = HISTORY.trouble or LEDGER.trouble or AUDIT.trouble
    return [
        ("남은 공간", f"{disk.free / 1024 ** 3:.1f} GB / {disk.total / 1024 ** 3:.0f} GB"), ("기록", own_files.in_words(trouble) if trouble else "정상"),
        ("마지막 사본", [when(copies[0]["time"]) if copies else "없음", *([BACKUPS.trouble] if BACKUPS.trouble else [])]),
        ("다른 곳에 둔 사본", [when(away["last"]) if away["last"] else "없음", *([away["trouble"]] if away["trouble"] else [])] if away else "사용 안 함"),
        *((path.name, f"{path.stat().st_size / 1024 ** 2:.1f} MB") for path in sorted(GENERATED_DIR.iterdir()) if path.is_file() and not path.name.startswith(".")),
    ]


def support_looks() -> list[support.Line]:
    return [(sight.PLACES[name][0], f"{int(age)}초 전" if math.isfinite(age) else "아직 없음") for name, age in last_seen().items() if name in sight.PLACES]


def people_known() -> set[str]:
    """Who is signed in, and whose jobs ran here lately. A directory (LDAP) often lists nobody when it is asked for everybody."""
    today = server_day()
    return {str(session["username"]) for session in list(SESSIONS.values())} | {str(row[0]) for day in LEDGER.jobs(today - timedelta(days=90), today).values() for row in day["rows"]}


def support_text(reader: str) -> str:
    questions: dict[str, Callable[[], list[support.Line]]] = {
        "D-aquila": support_self, "점검 결과": lambda: support.inspected(inspect(1)), "연결": support_links, "마지막으로 확인한 때": support_looks, "자료": support_files,
        "설정": lambda: [("장애 알림을 보내는 길", ", ".join(sorted({way.channel for way in ways.of(RUNTIME_CONFIG.get("alert_channels") or {}) if way.id in alarms_in_use()})) or "없음"), *support.settings({key: value for key, value in RUNTIME_CONFIG.items() if not (MODE.monitor and key in {"job_policy", "job_templates"})})],
        "D-aquila가 켜진 뒤의 경고와 오류": lambda: support.HEARD.lines(lambda moment: inspection.moment(moment, SERVER_ZONE)) or [("", "없음")],
    }
    listed = "accounts of this server"  # Only to take their names out, wherever they stand.
    answers = SUPPORT(questions if IS_WINDOWS else {**questions, listed: lambda: {person["name"] for person in accounts.choices()["users"]}})
    people = answers.pop(listed, None)
    # The inspection asks Slurm as well, and that takes long just when Slurm is the trouble. What is wrong is known without it.
    if isinstance(answers.get("점검 결과"), (Exception, type(None))):
        answers["지금 이어지는 장애"] = [("", ["-", row["title"], *(["|", row["detail"]] if row["detail"] else [])]) for row in WATCHER.problems.now(time.time())]
    parts = [(title, [("", type(answer).__name__)] if isinstance(answer, Exception) else answer) for title in [*questions, "지금 이어지는 장애"] if (answer := answers.get(title))]
    typed = [row for name in ("storage_arrays", "gear", "services", "tasks", "clusters", "centers") for row in RUNTIME_CONFIG.get(name) or []]
    known = {socket.gethostname(), *(str(row.get("name") or "") for row in typed), *(str(row.get("address") or "") for row in [*typed_arrays(), *typed_gear()])}
    known |= {name for server in LOOKED["nodes"] for name in names_of(server)} | {name for plan in planned.checked(RUNTIME_CONFIG.get("planned_work")) for name in plan["servers"]}
    units = {str(row["unit"]) for about in list(INSIDE["servers"].values()) for row in about["stopped"] or []}
    clean = support.cleaner(support.typed(RUNTIME_CONFIG, complete_settings({})) | set(MODE.admin_users), known, people_known() | (people if isinstance(people, set) else set()), units)
    return support.text([("만든 때", [("", inspection.moment(time.time(), SERVER_ZONE))]), *parts], [title for title in questions if title not in answers], clean, lambda one: language.say(one, reader))


@app.get("/api/support")
def make_support_file(request: Request, username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, str]:
    """The page shows it, and saves what it shows. Nothing is sent anywhere."""
    user = session_user(username)
    require_permission(user, "admin.manage")
    if not SUPPORT_LOCK.acquire(blocking=False):
        raise HTTPException(status_code=409, detail="지금 다른 사람이 만들고 있습니다. 잠시 뒤 다시 누르세요.")
    try:
        said = support_text(language.of_reader(request.cookies))
    finally:
        SUPPORT_LOCK.release()
    audit("support.make", user, {})
    return {"text": said, "name": f"d-aquila-support-{server_day().isoformat()}.txt"}


# ---------------------------------------------------------------------------
# Several clusters on one screen, and somebody who notices when one goes silent. See clusters.py.
# ---------------------------------------------------------------------------


CLUSTERS_LOCK = threading.Lock()


def connected_clusters() -> list[dict[str, Any]]:
    """The clusters that may send their news here. Each row has the key, so it never goes to the page as it is."""
    return RUNTIME_CONFIG.get("clusters") or []


def centers() -> list[dict[str, Any]]:
    """Where this D-aquila sends its own news."""
    return RUNTIME_CONFIG.get("centers") or []


def own_cluster_name() -> str:
    return configured_site_location()["name"] or socket.gethostname().split(".")[0]


# --- what is sent ---


def installation_id() -> str:
    """Another one for every installation, also when somebody copied the settings or the whole disk to another server."""
    if not RUNTIME_CONFIG.get("installation"):
        RUNTIME_CONFIG["installation"] = secrets.token_hex(8)
        save_runtime_config()
    machine = server_file("/etc/machine-id").strip() or socket.gethostname()
    return hashlib.sha256(f"{RUNTIME_CONFIG['installation']} {machine}".encode()).hexdigest()[:16]


def count_parts() -> dict[str, int] | None:
    """Fans, power supplies, memory and so on, of all servers. The disks are counted on their own."""
    kinds = [several for server in parts_view() or [] for several in server["parts"].values()]
    if not kinds:
        return None
    found = Counter(part["level"] for several in kinds for part in several if not (part.get("quiet") or part["level"] == "unknown"))
    # "spare" says whether there is a spare fan or power supply. It is none itself.
    return {"all": sum(part["level"] != "empty" and not part.get("spare") for several in kinds for part in several), "failed": found["bad"], "warn": found["warn"]}


def measured_summary() -> dict[str, Any]:
    """The numbers of this cluster. Slurm is not asked for it: they come from the last look at the cluster, and from what the graphs are made of."""
    recent = HISTORY.rows(time.time() - 60)
    now = recent[-1][1] if recent else {}
    fresh = time.monotonic() - LOOKED["at"] < clusters.OLD
    rows, others, _ = ([], [{**own_server_row(), "on": True}], {}) if IS_WINDOWS else servers_of_last_look()
    conditions, everything = [alerts.node_condition(row["state"]) for row in rows], [*rows, *others]
    alone = len(everything) == 1 and socket.gethostname().split(".")[0] in names_of(everything[0])
    measured = [row for row in rows if not is_login(row["name"])] or others

    def share(name: str) -> float | None:
        # Of a cluster without exporters nobody knows this. The value of one server would look like that of all.
        return now.get(name, now.get(f"server_{name}") if alone else None)

    def total(name: str, of: list[dict[str, Any]]) -> int | None:
        return sum(int(row.get(name) or 0) for row in of) or None

    cards = total("gpu_total", everything)
    # Without Prometheus only the cards of this server are known.
    heat = max((LOOKED["heat"] if fresh and (alone or hardware_names() is not None) else {}).items(), key=lambda item: item[1], default=None)
    disks_here = disks_in_short()
    broken = {state: sum(len(trouble["slots"]) for trouble in disks_here["troubles"] if trouble["state"] == state) for state in ("failed", "warn")}
    limits = alert_limits()
    return {
        "nodes": {"all": len(rows), "usable": conditions.count("idle") + conditions.count("busy"), "busy": conditions.count("busy"), "idle": conditions.count("idle"),
                  "drained": conditions.count("warn"), "down": conditions.count("down")} if rows else None,
        "servers": {"all": len(everything), "up": sum(row.get("on") is True for row in everything), "unknown": sum(row.get("on") is None for row in everything)},
        "cpu": {"percent": share("cpu"), "all": total("cpu_total", measured), "used": sum(row["cpu_alloc"] for row in rows) if rows else None},
        "gpu": {"percent": now.get("gpu"), "all": cards, "used": round(sum(row["gpu_alloc"] for row in rows)) if rows and cards else None},
        "memory": {"percent": share("memory"), "total_bytes": (total("mem_total_mb", measured) or 0) * 1024**2 or None},
        "hottest": {"server": heat[0], "celsius": round(heat[1], 1)} if heat else None,
        "jobs": {"running": now.get("jobs_running"), "waiting": now.get("jobs_pending")},
        "storage": [{"name": disk["mountpoint"], "percent": disk["usage_percent"], "total_bytes": disk["total_bytes"], "limit": limits.at(disk["mountpoint"]).storage} for disk in sorted(every_disk(), key=lambda disk: -disk["usage_percent"])[:clusters.MOST_STORAGE]],
        "watts": now.get("power"),
        "disks": {"all": disks_here["count"], **broken} if disks_here["count"] else None,
        "parts": count_parts(),
        "alone": alone,
        "at": time.monotonic(),
    }


MEASURED = InTime(measured_summary, {}, good_for=15)


def measured_lately(wait: float) -> dict[str, Any]:
    measured = MEASURED.take(wait)
    return measured if time.monotonic() - measured.get("at", -math.inf) <= clusters.OLD else {}


def cluster_summary(wait: float = 20) -> dict[str, Any]:
    """What this cluster tells others: names of servers and numbers. What it heard from other clusters is not passed on,
    or two that watch each other would never stop."""
    measured = measured_lately(wait)
    # There is only room for some. What is urgent has to be among them, and then what is new.
    going_on = sorted((row for row in own_troubles() if row["ended"] is None), key=lambda row: (not alerts.is_urgent(f"{row['kind']}:{row['place']}"), -row["since"]))
    sent, rest = going_on[:clusters.MOST_PROBLEMS], going_on[clusters.MOST_PROBLEMS:]
    cared = WATCHER.problems.cared(WATCHER.time())  # Not by whom: the names of people stay here, also of who set the reason of a node.
    zone = SERVER_ZONE.key if SERVER_ZONE and SERVER_ZONE.key else datetime.now(SERVER_ZONE).astimezone(SERVER_ZONE).strftime("%z")
    return {
        "form": clusters.FORM, "name": own_cluster_name(), "time": round(time.time(), 1), "zone": zone, "build": PAGE_MARK, "version": OWN_VERSION.line if OWN_VERSION else "",
        **{key: value for key, value in measured.items() if key != "at"},
        "problems": [{"kind": row["kind"], "key": f"{row['kind']}:{row['place']}", "title": row["title"][:200], "detail": support.SET_BY.sub("", row["detail"])[:300], "since": round(row["since"], 1), "cared": f"{row['kind']}:{row['place']}" in cared} for row in sent],
        "more": [f"{row['kind']}:{row['place']}" for row in rest],
        "problems_all": max(len(alerts.as_one(going_on)), len(sent) + 1 if rest else 0),
    }


def tell_center(center: dict[str, Any]) -> dict[str, Any]:
    return CLUSTER_SENDER.send(center, {**cluster_summary(), "installation": installation_id(), "page": center.get("page") or ""})


def tell_centers() -> None:
    """Every center has a thread of its own, so that one that does not answer holds up nobody."""
    time.sleep(50)  # Until then the cluster was looked at once.
    reported = False
    while True:
        try:
            for center in list(centers()):
                if not CLUSTER_SENDER.busy(center["id"]):
                    threading.Thread(target=tell_center, args=(center,), name="cluster-news", daemon=True).start()
            reported = False
        except Exception:  # noqa: BLE001 - the server may have no process left for the moment. Without the next round every center would call this cluster silent.
            if not reported:
                log.exception("Could not tell the centers how this cluster is")
            reported = True
        time.sleep(clusters.EVERY)


# --- what arrives ---


def take_news(cluster: str, number: int, signed: str, body: bytes) -> tuple[int, dict[str, Any], str]:
    """Look at a message: the status, the answer, and the key to sign it with."""
    row = next((row for row in connected_clusters() if row["id"] == cluster), None)
    if not clusters.is_signed(row and row["key"], number, body, signed):
        return 403, {"reason": "code"}, ""
    reason = CLUSTER_BOOK.receive(cluster, number, body, time.time())
    if not reason:
        return 200, {"ok": True, "name": row["name"]}, row["key"]
    more = {"number": (CLUSTER_BOOK.last(cluster) or {"number": 0})["number"]} if reason == "number" else {}
    return 400 if reason == "form" else 409, {"reason": reason, **more}, row["key"]


async def read_at_most(request: Request, most: int) -> bytes | None:
    """The body, or None as soon as it is too long."""
    size = request.headers.get("content-length", "")
    if size and not (size.isdecimal() and len(size) < 10 and int(size) <= most):
        return None
    body = b""
    async for part in request.stream():
        body += part
        if len(body) > most:
            return None
    return body


@app.post(clusters.PATH)
async def cluster_news(request: Request) -> Response:
    """The summary of another cluster. Whoever sends it has no session here: it is signed with the key of its connection code.

    What is refused has to be refused cheaply, because anybody can send something here.
    """
    cluster, number, signed = (request.headers.get(name, "") for name in (clusters.ID_HEADER, clusters.NUMBER_HEADER, clusters.SIGNATURE_HEADER))
    if not clusters.well_formed(cluster, number, signed):
        return JSONResponse({"reason": "code"}, status_code=403)
    hang_up = {"Connection": "close"}  # Or the rest of the body would still be taken in, however long it is.
    try:
        body = await asyncio.wait_for(read_at_most(request, clusters.MOST_BYTES), clusters.TIMEOUT)
    except (asyncio.TimeoutError, ClientDisconnect):
        return JSONResponse({"reason": "slow"}, status_code=408, headers=hang_up)
    if body is None:
        return JSONResponse({"reason": "size"}, status_code=413, headers=hang_up)
    status, answer, key = await run_in_threadpool(take_news, cluster, int(number), signed, body)
    text = json.dumps(answer, ensure_ascii=False, separators=(",", ":")).encode()
    headers = {clusters.SIGNATURE_HEADER: clusters.signature(key, "answer", int(number), text)} if key else {}
    return Response(text, status_code=status, media_type="application/json", headers=headers)


# --- the screen of all clusters ---


def heard_of(row: dict[str, Any], now: float) -> dict[str, Any]:
    """The last news of a cluster, and for how long it has been quiet while this center was listening. None: the center has only just begun to listen.

    The clock of this server can be set back, and it goes on while a virtual machine rests. So the waiting is measured without it.
    """
    last, waited = CLUSTER_BOOK.last(row["id"]), CLUSTER_BOOK.waited(row["id"], STARTED)
    if not last:
        return {"heard": None, "quiet": None, "summary": {}}
    heard = last["heard"] if now - last["heard"] > waited - 5 else now - waited
    return {"heard": heard, "quiet": waited if waited > clusters.OLD or now - heard <= clusters.OLD else None, "summary": last["summary"]}


def cluster_rows() -> list[dict[str, Any]]:
    """The connected clusters for alerts.judge_clusters. Right after the start of this server nobody can be called silent."""
    now, rows = time.time(), []
    for row in connected_clusters():
        about = heard_of(row, now)
        shown = clusters.card(about["summary"], about["heard"] or now)
        known = about["quiet"] is not None
        rows.append({"id": row["id"], "name": row["name"], "tell": bool(row.get("tell")), "heard": about["heard"] if known else None, "quiet": about["quiet"],
                     "problems": shown["problems"], "problems_all": shown["problems_all"], "more": about["summary"].get("more")})
    return rows


def about_version(shown: dict[str, Any]) -> dict[str, Any]:
    """The version of another D-aquila beside this one. One from before versions were told is known only by its page, if at all."""
    theirs = version.read(shown["version"])
    age = version.compare(theirs, OWN_VERSION)
    return {"version": version.shown(theirs), "age": age, "same_build": age == "same" if age else not shown["build"] or shown["build"] == PAGE_MARK}


def shown_cluster(row: dict[str, Any], now: float) -> dict[str, Any]:
    about = heard_of(row, now)
    shown = clusters.each_once(clusters.card(about["summary"], about["heard"] or now))
    return {
        "id": row["id"], "name": row["name"], "here": False, "state": clusters.state_of(shown, about["heard"], about["quiet"]),
        "heard": about["heard"], "ago": None if about["heard"] is None else round(max(now - about["heard"], 0)), "old": about["heard"] is None or now - about["heard"] > clusters.OLD,
        "added": row.get("added"), "tell": bool(row.get("tell")), **shown, **about_version(shown),
    }


def this_cluster(now: float) -> dict[str, Any] | None:
    """The cluster of this D-aquila as one of them. None for a center that only looks after others."""
    recent = time.monotonic() - MEASURED.last.get("at", -math.inf) < clusters.EVERY
    summary = cluster_summary(0 if recent else 5)
    if summary.get("alone", True) and not summary.get("nodes") and not (summary.get("gpu") or {}).get("all"):
        return None
    shown = clusters.each_once(clusters.card(clusters.checked(summary), now))
    return {"id": "here", "name": summary["name"], "here": True, "state": clusters.state_of(shown, now, 0), "heard": now, "ago": 0, "old": False, "added": None, "tell": True, **shown, "version": version.shown(OWN_VERSION), "age": "same", "same_build": True}


@app.get("/api/clusters")
def all_clusters() -> dict[str, Any]:
    now = time.time()
    rows = [row for row in (this_cluster(now), *(shown_cluster(row, now) for row in connected_clusters())) if row]
    states = Counter(row["state"] for row in rows)
    return {"now": now, "every": clusters.EVERY, "counts": {"all": len(rows), **{state: states[state] for state in clusters.STATES}}, "sums": clusters.sums(rows), "clusters": rows}


@app.get("/api/clusters/curves")
def cluster_curves(hours: int = 24) -> dict[str, Any]:
    """The small curves of all clusters, at the same points."""
    if hours not in clusters.SPANS:
        raise HTTPException(status_code=400, detail="지원하지 않는 항목입니다.")
    now = time.time()
    begin, step, count = clusters.grid(hours, now)
    ids = {row["id"] for row in connected_clusters()}
    own = HISTORY.read(begin - step, now, count, now)["series"]
    names = {"cpu": "cpu", "gpu": "gpu", "memory": "memory", "running": "jobs_running", "waiting": "jobs_pending", "watts": "power"}
    here = {name: own[key][-count:] for name, key in names.items() if key in own}
    return {"start": begin, "step": step, "count": count, "clusters": {"here": here, **{cluster: lines for cluster, lines in CLUSTER_BOOK.curves(hours, now).items() if cluster in ids}}}


# --- setting it up ---


class ClusterAddRequest(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    address: str = Field(min_length=1, max_length=300)


class ClusterRequest(BaseModel):
    id: str = Field(max_length=40)


class ClusterCodeRequest(ClusterRequest):
    address: str = Field(default="", max_length=300)


class ClusterChangeRequest(ClusterRequest):
    name: str | None = Field(default=None, max_length=80)
    tell: bool | None = None
    before: dict[str, Any] | None = None


class CenterRequest(BaseModel):
    code: str = Field(min_length=1, max_length=2000)
    page: str = Field(default="", max_length=300)


class CenterPageRequest(ClusterRequest):
    page: str = Field(default="", max_length=300)
    before: dict[str, Any] | None = None


def address_in(text: str) -> str:
    try:
        return clusters.tidy_address(text)
    except clusters.Trouble as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def one_of(rows: list[dict[str, Any]], wanted: str) -> dict[str, Any]:
    row = next((row for row in rows if row["id"] == wanted), None)
    if not row:
        raise HTTPException(status_code=404, detail="목록에 없는 클러스터입니다. 화면을 새로 고치세요.")
    return row


def free_name(text: str, cluster: str = "") -> str:
    name = clusters.text_in(text, 80)
    if not name:
        raise HTTPException(status_code=400, detail="클러스터의 이름을 적으세요.")
    if name.casefold() in {row["name"].casefold() for row in connected_clusters() if row["id"] != cluster}:
        raise HTTPException(status_code=400, detail="이미 있는 이름입니다. 다른 이름을 적으세요.")
    return name


def in_the_open(address: str) -> bool:
    return bool(InTime(lambda: clusters.open_to_readers(address), False).take(3))


def cluster_settings() -> dict[str, Any]:
    """Both parts of the settings page. No key is in here."""
    now = time.time()
    rows = []
    for row in connected_clusters():
        about, new = heard_of(row, now), row.get("code_at") or 0
        waiting = about["heard"] is None or about["heard"] < new
        rows.append({"id": row["id"], "name": row["name"], "address": row["address"], "in_the_open": bool(row.get("in_the_open")), "added": row.get("added"), "tell": bool(row.get("tell")),
                     "waiting": waiting, "code_at": new or None, "heard": about["heard"], "ago": None if about["heard"] is None else round(max(now - about["heard"], 0)),
                     "own_name": about["summary"].get("name", ""), "state": "waiting" if waiting else shown_cluster(row, now)["state"]})
    sent = []
    for row in centers():
        last = CLUSTER_SENDER.last.get(row["id"])
        about = {key: last[key] for key in ("ok", "detail")} | {"ago": round(max(now - last["time"], 0)), "good_ago": None if last["good"] is None else round(max(now - last["good"], 0))} if last else None
        sent.append({"id": row["id"], "address": row["address"], "in_the_open": bool(row.get("in_the_open")), "page": row.get("page") or "", "added": row.get("added"), "name": (last or {}).get("name", ""), "last": about})
    return {
        "clusters": rows, "most_clusters": clusters.MOST_CLUSTERS, "centers": sent, "most_centers": clusters.MOST_CENTERS,
        "own_name": own_cluster_name(), "local_only": MODE.local_only,
    }


@app.get("/api/clusters/settings")
def get_cluster_settings(request: Request) -> dict[str, Any]:
    """With an address for the form, for somebody who came here through a tunnel and sees only localhost."""
    address, port = local_ip(), certificates.TLS.plain if certificates.TLS.on else (request.scope.get("server") or ("", 8000))[1]
    # The other clusters do not know the authority of this D-aquila. They go on sending to the usual port, which is open for their signed news.
    return {**cluster_settings(), "suggestion": f"http://{address}:{port}" if address and not MODE.local_only else "", "news_port": port if certificates.TLS.on and certificates.TLS.kind == "self" else None}


@app.get("/api/clusters/summary")
def get_cluster_summary() -> dict[str, Any]:
    """What is sent, for whoever wants to see it before or after."""
    shown = clusters.card(clusters.checked(cluster_summary()), time.time())
    return {"name": own_cluster_name(), "values": shown["values"], "problems": shown["problems"], "problems_all": shown["problems_all"], "every": clusters.EVERY}


def cluster_admin(token: str | None) -> str | None:
    user = session_user(token)
    require_permission(user, "admin.manage")
    return user


def address_for_news(text: str) -> str:
    """An address of this D-aquila to which another cluster can send. No other server knows the certificate that D-aquila made itself, even if the browser of the administrator does."""
    address, way = address_in(text), certificates.TLS
    parts = urllib.parse.urlsplit(address)
    if way.on and way.kind == "self" and way.current and parts.scheme == "https" and (parts.port or 443) == way.port and parts.hostname in way.current.names:
        host = f"[{parts.hostname}]" if ":" in parts.hostname else parts.hostname
        raise HTTPException(status_code=400, detail=f"다른 클러스터는 이 D-aquila가 스스로 만든 인증서를 확인할 수 없습니다. 이 주소를 적으세요: http://{host}:{way.plain}")
    return address


@app.post("/api/clusters/add")
def add_cluster(request: ClusterAddRequest, username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    """Let another cluster send its news here. The code is in this answer and in no other."""
    user, address = cluster_admin(username), address_for_news(request.address)
    row = {"id": clusters.new_id(), "key": clusters.new_key(), "address": address, "in_the_open": in_the_open(address), "added": time.time(), "code_at": time.time(), "tell": False}
    with CLUSTERS_LOCK, changing_settings("clusters"):
        if len(connected_clusters()) >= clusters.MOST_CLUSTERS:
            raise HTTPException(status_code=400, detail=f"클러스터는 {clusters.MOST_CLUSTERS}개까지 연결할 수 있습니다.")
        row["name"] = free_name(request.name)
        RUNTIME_CONFIG["clusters"] = [*connected_clusters(), row]
        save_runtime_config()
    audit("clusters.add", user, {"name": row["name"], "address": address})
    return {"id": row["id"], "code": clusters.make_code(address, row["id"], row["key"]), "settings": cluster_settings()}


@app.post("/api/clusters/code")
def renew_cluster_code(request: ClusterCodeRequest, username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    """Another code for the same cluster, also with another address. The old one stops working."""
    user = cluster_admin(username)
    address = address_for_news(request.address.strip() or one_of(connected_clusters(), request.id)["address"])
    changes = {"key": clusters.new_key(), "address": address, "in_the_open": in_the_open(address), "code_at": time.time()}
    with CLUSTERS_LOCK, changing_settings("clusters"):
        row = {**one_of(connected_clusters(), request.id), **changes}
        RUNTIME_CONFIG["clusters"] = [row if other["id"] == row["id"] else other for other in connected_clusters()]
        save_runtime_config()
    CLUSTER_BOOK.welcome_another(row["id"])
    audit("clusters.code", user, {"name": row["name"], "address": address})
    return {"id": row["id"], "code": clusters.make_code(address, row["id"], row["key"]), "settings": cluster_settings()}


@app.post("/api/clusters/change")
def change_cluster(request: ClusterChangeRequest, username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    """Another name, or whether its problems are told here, too."""
    user = cluster_admin(username)
    with CLUSTERS_LOCK, changing_settings("clusters"):
        row = dict(one_of(connected_clusters(), request.id))
        request = after_others(request, {"id": row["id"], "name": row["name"], "tell": bool(row.get("tell"))}, cluster_settings)
        if request.name is not None:
            row["name"] = free_name(request.name, row["id"])
        if request.tell is not None:
            row["tell"] = request.tell
        RUNTIME_CONFIG["clusters"] = [row if other["id"] == row["id"] else other for other in connected_clusters()]
        save_runtime_config()
    audit("clusters.change", user, {"name": row["name"], "tell": row["tell"]})
    return cluster_settings()


@app.post("/api/clusters/remove")
def remove_cluster(request: ClusterRequest, username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    user = cluster_admin(username)
    with CLUSTERS_LOCK, changing_settings("clusters"):
        row = one_of(connected_clusters(), request.id)
        RUNTIME_CONFIG["clusters"] = [other for other in connected_clusters() if other["id"] != row["id"]]
        save_runtime_config()
    CLUSTER_BOOK.forget(row["id"])
    audit("clusters.remove", user, {"name": row["name"]})
    return cluster_settings()


@app.post("/api/clusters/connect")
def connect_center(request: CenterRequest, username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    """Send the news of this cluster to the center that made this code, now and from now on.

    A center that does not answer yet is kept all the same: a firewall may still have to be opened. One that says no is not.
    """
    user = cluster_admin(username)
    try:
        code = clusters.read_code(request.code)
    except clusters.Trouble as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if code["id"] in {row["id"] for row in connected_clusters()}:
        raise HTTPException(status_code=400, detail="이 D-aquila에서 만든 코드입니다. 연결할 클러스터의 D-aquila에 붙여 넣으세요.")
    center = {**code, "page": address_in(request.page) if request.page.strip() else "", "in_the_open": in_the_open(code["address"]), "added": time.time()}
    # A new code of a center takes the place of the one before.
    others = [row for row in centers() if row["id"] != center["id"] and row["address"] != center["address"]]
    if len(others) >= clusters.MOST_CENTERS:
        raise HTTPException(status_code=400, detail=f"중앙은 {clusters.MOST_CENTERS}곳까지 연결할 수 있습니다.")
    result = tell_center(center)
    if result["final"]:
        if center["id"] not in {row["id"] for row in centers()}:
            CLUSTER_SENDER.forget(center["id"])
        raise HTTPException(status_code=400, detail=result["detail"])
    with CLUSTERS_LOCK, changing_settings("centers"):
        RUNTIME_CONFIG["centers"] = [*(row for row in centers() if row["id"] != center["id"] and row["address"] != center["address"]), center][:clusters.MOST_CENTERS]
        save_runtime_config()
    audit("clusters.connect", user, {"address": center["address"]}, "ok" if result["ok"] else "error")
    return {"ok": result["ok"], "detail": result["detail"], "name": result["name"], "settings": cluster_settings()}


@app.post("/api/clusters/page")
def set_center_page(request: CenterPageRequest, username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    """The address that opens this D-aquila from the screen of the center. It is sent at once, so this also tries the way again."""
    user = cluster_admin(username)
    with CLUSTERS_LOCK, changing_settings("centers"):
        before = one_of(centers(), request.id)
        request = after_others(request, {"id": request.id, "page": before.get("page") or ""}, lambda: {"settings": cluster_settings()})
        page = address_in(request.page) if request.page.strip() else ""
        center = {**before, "page": page}
        RUNTIME_CONFIG["centers"] = [center if row["id"] == center["id"] else row for row in centers()]
        save_runtime_config()
    if page != (before.get("page") or ""):
        audit("clusters.page", user, {"address": center["address"], "page": page})
    result = tell_center(center)
    return {"ok": result["ok"], "detail": result["detail"], "name": result["name"], "settings": cluster_settings()}


@app.post("/api/clusters/disconnect")
def disconnect_center(request: ClusterRequest, username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    user = cluster_admin(username)
    with CLUSTERS_LOCK, changing_settings("centers"):
        row = one_of(centers(), request.id)
        RUNTIME_CONFIG["centers"] = [other for other in centers() if other["id"] != row["id"]]
        save_runtime_config()
    CLUSTER_SENDER.forget(row["id"])
    audit("clusters.disconnect", user, {"address": row["address"]})
    return cluster_settings()


PAGE_FILES = {"answers.js", "app.js", "bays.js", "charts.js", "clash.js", "cluster3d.js", "clusters.js", "core3d.js", "dashboards.js", "directives.js", "english.js", "files.js", "find.js", "gear.js", "handover.js", "hardware3d.js", "hears.js", "incident.js", "index.html", "inspection.js", "jobs.js", "keep.js", "kubernetes.js", "lang.js", "limits.js", "links.js", "logs.js", "names.js", "news.js", "papers.js", "parts.js", "pauses.js", "plans.js", "racks.js", "ranges.js", "readers.js", "report.js", "report_kinds.js", "report_more.js", "scene-kit.js", "screens.js", "server.js", "services.js", "settings.js", "space3d.js", "styles.css", "tab.js", "together.js", "troubles.js", "troubles_page.js", "wall.js", "ways.js"}


def mark_of_page(folder: Path) -> str:
    """Another one after every change of the page. It stands in the page and comes with every answer, so that a page
    that stayed open during an update sees the difference and loads itself again (checkPage in app.js)."""
    whole = hashlib.sha256()
    for name in sorted(PAGE_FILES):
        whole.update(name.encode() + ((folder / name).read_bytes() if (folder / name).is_file() else b""))
    return whole.hexdigest()[:12]


PAGE_MARK = mark_of_page(ROOT)


def is_kept(path: str) -> bool:
    """The scripts, the styles and the pictures. The page that names them is sent anew every time."""
    return path.startswith(("/assets/", "/vendor/")) or (path[1:] in PAGE_FILES and path != "/index.html")


@app.get("/", include_in_schema=False)
def index_page() -> HTMLResponse:
    return HTMLResponse((ROOT / "index.html").read_text(encoding="utf-8").replace('data-page=""', f'data-page="{PAGE_MARK}"', 1))


# ---------------------------------------------------------------------------
# What came with the last update. See news.py.
# ---------------------------------------------------------------------------


# The Windows Edition has no page about the servers of a cluster.
NEWS = news.News([row for row in news.written() if not (IS_WINDOWS and row["go"] == "care:links")], GENERATED_DIR / "news.json", lambda path, text: write_whole(path, text, private=True))


def news_view() -> dict[str, Any]:
    return {"entries": NEWS.rows(), "old": news.days_old(OWN_VERSION.day, server_day()) if OWN_VERSION else None}


class NewsRequest(BaseModel):
    read: list[str] = Field(max_length=100)


@app.get("/api/news")
def get_news(username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    require_permission(session_user(username), "admin.manage")
    return news_view()


@app.post("/api/news")
def read_news(request: NewsRequest, username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    """An administrator has seen these. The others are not shown them any more either: what is to do is done once."""
    require_permission(session_user(username), "admin.manage")
    NEWS.read(request.read)
    return news_view()


# ---------------------------------------------------------------------------
# Televisions on the wall. See screens.py.
# ---------------------------------------------------------------------------


def screens_view() -> dict[str, Any]:
    return {"screens": sorted(SCREENS.rows(), key=lambda row: hardware.natural(row["name"]))}


def drop_screen(wanted: str, user: str | None) -> None:
    with changing_settings("screens"):
        name, RUNTIME_CONFIG["screens"] = without(typed_screens(), wanted)
        save_runtime_config()
    audit("screens.remove", user, {"name": name})


@app.post("/api/auth/screen")
def ask_for_screen(response: Response, connection: Request) -> dict[str, Any]:
    """A television wants to stay on the wall. It gets its key at once, which counts for nothing until an administrator has typed in the number."""
    if AUTH_MODE == "disabled":
        raise HTTPException(status_code=404, detail="로그인 없이 쓰는 D-aquila에서는 필요하지 않습니다.")
    asked = SCREENS.ask(connection.client.host if connection.client else "")
    if not asked:
        raise HTTPException(status_code=429, detail=f"번호를 받은 TV가 너무 많습니다. {screens.MINUTES}분 뒤에 다시 하세요.")
    give_cookie(response, asked[1], screens.KEPT)
    return {"number": asked[0], "minutes": screens.MINUTES}


class ScreenRequest(BaseModel):
    number: str = Field(min_length=1, max_length=20)
    name: str = Field(min_length=1, max_length=40)


@app.get("/api/screens")
def get_screens(username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    require_permission(session_user(username), "admin.manage")
    return screens_view()


@app.post("/api/screens")
def add_screen(request: ScreenRequest, username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    """The television that shows this number may stay from now on."""
    user = session_user(username)
    require_permission(user, "admin.manage")
    name, number = " ".join(request.name.split()), "".join(request.number.split())
    with changing_settings("screens"):
        shown = SCREENS.shows(number)
        if not shown:
            raise HTTPException(status_code=404, detail=f"이 번호가 나온 TV가 없습니다. 번호는 {screens.MINUTES}분 동안만 쓸 수 있으니, TV에 지금 나온 번호를 확인하세요.")
        if len(typed_screens()) >= screens.MOST:
            raise HTTPException(status_code=422, detail=f"TV는 {screens.MOST}대까지 연결할 수 있습니다. 쓰지 않는 것을 먼저 빼세요.")
        row = {"id": secrets.token_hex(6), "name": name, "made": round(time.time()), "from": shown["from"], "key": shown["key"]}
        RUNTIME_CONFIG["screens"] = [*one_more(typed_screens(), "", name, screens.MOST), row]
        save_runtime_config()
        SCREENS.settled(number)
    audit("screens.add", user, {"name": name, "from": shown["from"]})
    return {**screens_view(), "made": row["id"]}


@app.post("/api/screens/remove")
def remove_screen(request: ListedRequest, username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    user = session_user(username)
    require_permission(user, "admin.manage")
    drop_screen(request.id, user)
    return screens_view()


# ---------------------------------------------------------------------------
# What other programs read here. See readers.py.
# ---------------------------------------------------------------------------


def typed_readers() -> list[dict[str, Any]]:
    return [row for row in RUNTIME_CONFIG.get("readers") or [] if isinstance(row, dict)]


READERS = readers.Readers(typed_readers)


def readers_view() -> dict[str, Any]:
    return {
        "readers": sorted(READERS.rows(), key=lambda row: hardware.natural(row["name"])),
        "way": {"host": socket.gethostname(), "plain": certificates.PLAIN_PORT, "port": certificates.TLS.port if certificates.TLS.on else certificates.PLAIN_PORT, "encrypted": certificates.TLS.on, "local_only": MODE.local_only or IS_WINDOWS},
    }


class ReaderRequest(BaseModel):
    name: str = Field(min_length=1, max_length=40)


@app.get("/api/readers")
def get_readers(username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    require_permission(session_user(username), "admin.manage")
    return readers_view()


@app.post("/api/readers")
def add_reader(request: ReaderRequest, username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    """The key is told this once and never again."""
    user = session_user(username)
    require_permission(user, "admin.manage")
    name, key = " ".join(request.name.split()), tasks.new_key()
    row = {"id": secrets.token_hex(6), "name": name, "made": round(time.time()), "key": tasks.fingerprint(key)}
    with changing_settings("readers"):
        if len(typed_readers()) >= readers.MOST:
            raise HTTPException(status_code=422, detail=f"키는 {readers.MOST}개까지 만들 수 있습니다. 쓰지 않는 것을 먼저 빼세요.")
        RUNTIME_CONFIG["readers"] = [*one_more(typed_readers(), "", name, readers.MOST), row]
        save_runtime_config()
    audit("readers.add", user, {"name": name}, "ok")
    return {**readers_view(), "made": {"id": row["id"], "name": name, "key": key}}


@app.post("/api/readers/remove")
def remove_reader(request: ListedRequest, username: str = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    user = session_user(username)
    require_permission(user, "admin.manage")
    with changing_settings("readers"):
        name, RUNTIME_CONFIG["readers"] = without(typed_readers(), request.id)
        save_runtime_config()
    READERS.forget(request.id)
    audit("readers.remove", user, {"name": name}, "ok")
    return readers_view()


@app.get(readers.PATH, include_in_schema=False)
def numbers_for_programs(request: Request) -> Response:
    """Nobody signs in here. Whoever has a key may read numbers, and nothing else."""
    status = READERS.let_in(request.headers.get("authorization", ""))
    if status == 404:
        raise HTTPException(status_code=404, detail="없는 주소입니다.")
    if status == 429:
        return Response("Too many questions. Wait a minute.\n", status_code=429, media_type="text/plain", headers={"Retry-After": "60"})
    if status != 200:
        return Response("This needs a key: Authorization: Bearer KEY\n", status_code=401, media_type="text/plain", headers={"WWW-Authenticate": "Bearer"})
    now = WATCHER.time()
    text = readers.write(own_cluster_name(), OWN_VERSION.line if OWN_VERSION else "", measured_lately(5), WATCHER.problems.now(now), WATCHER.looked, now)
    return Response(text, headers={"Content-Type": readers.KIND})


SENDER = StaticFiles(directory=ROOT, check_dir=False)  # It knows how to tell a browser that its copy is still the same.


@app.get("/{name}", include_in_schema=False)
def page_file(name: str, request: Request) -> Response:
    # Everything else in the project folder stays private: settings, logs, job records.
    if name not in PAGE_FILES:
        raise HTTPException(status_code=404, detail="없는 주소입니다.")
    return index_page() if name == "index.html" else SENDER.file_response(ROOT / name, (ROOT / name).stat(), request.scope)


for folder in ("assets", "vendor"):
    app.mount(f"/{folder}", StaticFiles(directory=ROOT / folder, check_dir=False), name=folder)


# All there is where D-aquila only watches. A new part stays out of there until somebody puts it on this list.
WATCHING = {
    "GET": {
        "/", "/{name}", "/api/health", "/api/auth/me", "/api/access-model", "/api/accounts", "/api/accounts/check", "/api/admin",
        "/api/alert-channels", "/api/audit", "/api/backups", "/api/backups/{name}", "/api/clusters", "/api/clusters/curves", "/api/clusters/settings", "/api/clusters/summary", "/api/discovery",
        "/api/beat/{key}", "/api/beat/{key}/{code}", "/api/gear", "/api/gear/{name:path}", "/api/handover", "/api/hardware", "/api/history", "/api/history/nodes", "/api/history/troubles", "/api/incidents", "/api/incidents/{name}",
        "/api/incidents/{name}/facts", "/api/inspection", "/api/ipmi", "/api/jobs", "/api/jobs/{job_id}", "/api/kubernetes", "/api/kubernetes/settings", "/api/links", "/api/live", "/api/live/nodes", "/api/logs", "/api/news", "/api/nodes", "/api/papers/handover/{number}/changes",
        "/api/papers/handover/{number}/excel", "/api/papers/{kind}", "/api/papers/{kind}/{number}", "/api/partitions", "/api/parts", "/api/parts-log", "/api/parts/{server}", "/api/problems", "/api/readers", "/api/report", "/api/report.xlsx",
        "/api/report/settings", "/api/screens", "/api/servers/{name}", "/api/servers/{name}/past", "/api/services", "/api/services/history", "/api/summary", "/api/support", "/api/system", "/api/targets", "/api/tls", "/api/tls/authority", readers.PATH,
    },
    "HEAD": {"/api/beat/{key}", "/api/beat/{key}/{code}"},
    # These change D-aquila's own settings, and nothing else.
    "POST": {
        "/api/auth/login", "/api/auth/logout", "/api/auth/screen", "/api/access-model", "/api/admin/check", "/api/admin/version", "/api/admin/warranty",
        "/api/alert-channels", "/api/alert-channels/telegram", "/api/alert-channels/test", "/api/alert-channels/test-next", "/api/backups/make", "/api/clusters/add", "/api/clusters/change", "/api/clusters/code",
        "/api/clusters/connect", "/api/clusters/disconnect", "/api/clusters/news", "/api/clusters/page", "/api/clusters/remove", "/api/drill", "/api/drill/stop", "/api/drill/take", "/api/gear", "/api/gear/accept", "/api/gear/remove", "/api/gear/search", "/api/hardware/layout",
        "/api/incidents/{name}", "/api/news", "/api/ondemand", "/api/papers/check", "/api/papers/handover", "/api/problems/clear", "/api/problems/ignore", "/api/problems/pause", "/api/problems/resume", "/api/problems/take", "/api/problems/watch",
        "/api/programs/forget", "/api/prometheus/address", "/api/readers", "/api/readers/remove", "/api/report/note", "/api/report/settings", "/api/report/test", "/api/screens", "/api/screens/remove", "/api/servers/name", "/api/servers/note", "/api/site",
        "/api/plans", "/api/plans/end", "/api/plans/remove", "/api/plans/skip",
        "/api/beat/{key}", "/api/beat/{key}/{code}", "/api/kubernetes", "/api/kubernetes/remove", "/api/services", "/api/services/remove", "/api/services/try", "/api/tasks", "/api/tasks/key", "/api/tasks/remove",
        "/api/storage/arrays", "/api/storage/arrays/remove", "/api/storage/empty", "/api/storage/forget", "/api/storage/limit",
    },
}
COLLECTING = {
    "GET": {"/api/prometheus/config"},
    "POST": {"/api/prometheus/config"},
}


def only_watches(route: Any) -> bool:
    if route.path in {"/assets", "/vendor"}:
        return True
    methods = set(getattr(route, "methods", None) or ()) - {"HEAD"}
    return bool(methods) and all(
        route.path in WATCHING.get(method, ()) or (MODE.collects and route.path in COLLECTING.get(method, ())) for method in methods
    )


if MODE.monitor:
    app.router.routes[:] = [route for route in app.router.routes if only_watches(route)]
