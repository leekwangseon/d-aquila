"""Linux accounts: who somebody is, and whether their password is right.

The server itself answers both questions, through its own name service and PAM setup.
Accounts from LDAP or Active Directory (SSSD, nslcd, winbind) therefore work like local
ones, and a changed password or a locked account counts at once. When D-aquila runs in a
container, "the server" is the file system mounted at HOST_ROOT.
"""

from __future__ import annotations

import hmac
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from fastapi import HTTPException


HOST_ROOT = os.getenv("D_AQUILA_HOST_ROOT", "/host").rstrip("/")
SHADOW_FALLBACK = os.getenv("D_AQUILA_AUTH_SHADOW_FALLBACK", "true").lower() in {"1", "true", "yes", "on"}
LOGIN_HELPER = Path(__file__).resolve().with_name("host_login.py")

LOOKUP_TIMEOUT = 20
LOGIN_TIMEOUT = 60
CACHE_SECONDS = 60
PATIENCE = 3  # How long a request waits for news about somebody who is known already.
# How long somebody stays who they were while the directory (LDAP) is out of reach: the length of a session, or less where that is not sure.
KEPT_SECONDS, UNSURE_SECONDS = 8 * 3600, 15 * 60

# Names may look like alice, alice@example.com or DOMAIN\alice.
NAME = re.compile(r"[^\s:/+\-\x00-\x1f\x7f][^:/\x00-\x1f\x7f]{0,119}")

SERVER_PYTHONS = (
    "/usr/bin/python3", "/usr/libexec/platform-python", "/usr/local/bin/python3", "/usr/bin/python2", "/usr/bin/python",
)

# PAM gives the same answer for a wrong password, a lock after too many mistakes, and often for an LDAP
# server that is down. The text for "wrong" therefore names all three.
REFUSALS = {
    "wrong": (401, "계정 또는 비밀번호가 맞지 않습니다. 맞는데도 계속되면 여러 번 틀려 잠겼거나 계정 서버(LDAP)에 문제가 있을 수 있습니다."),
    "refused": (403, "이 서버에 로그인할 수 없는 계정입니다. 잠겼거나 만료됐거나 접근이 허용되지 않았습니다. 관리자에게 문의하세요."),
    "renew": (403, "비밀번호를 새로 정해야 하는 계정입니다. 비밀번호를 바꾼 뒤 다시 로그인하세요."),
    "more": (403, "이 서버는 비밀번호 외에 추가 인증을 요구합니다. 관리자가 /etc/pam.d/d-aquila 설정을 만들어야 로그인할 수 있습니다."),
    "unavailable": (503, "계정 서버에 연결할 수 없습니다. 잠시 뒤 다시 시도하세요."),
}


@dataclass(frozen=True)
class Account:
    """A Linux account that commands can run as."""

    name: str
    uid: int
    gid: int
    groups: tuple[int, ...]
    home: str
    shell: str
    group_names: tuple[str, ...] = ()


def host_root() -> str:
    """Return where the server's file system is mounted, or "" when D-aquila runs on the server directly, as it always does on Windows."""
    if HOST_ROOT and hasattr(os, "geteuid") and os.geteuid() == 0 and Path(HOST_ROOT + "/etc/passwd").exists():
        return HOST_ROOT
    return ""


def server_command(command: list[str]) -> list[str]:
    """Make a command run with the server's own programs and files."""
    root = host_root()
    return [shutil.which("chroot") or "/usr/sbin/chroot", root, *command] if root else command


def on_server(command: list[str], request: bytes = b"", timeout: int = LOOKUP_TIMEOUT, secrets: dict[str, str] | None = None) -> subprocess.CompletedProcess[bytes]:
    """`secrets` reach the program as variables. Only root can read those, and a list of programs shows only the command."""
    try:
        return subprocess.run(
            server_command(command),
            check=False,
            capture_output=True,
            input=request,
            timeout=timeout,
            cwd="/",
            env={"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "LANG": "C.UTF-8", **(secrets or {})},
        )
    except subprocess.TimeoutExpired as exc:
        raise HTTPException(status_code=503, detail=REFUSALS["unavailable"][1]) from exc


# ---------------------------------------------------------------------------
# Who somebody is
# ---------------------------------------------------------------------------


def _answer(command: list[str]) -> str:
    done = on_server(command)
    # chroot says 125 to 127 when it could not start the program, and below 0 somebody ended it. Neither means that nobody has this name.
    if done.returncode < 0 or done.returncode >= 125:
        raise HTTPException(status_code=503, detail=REFUSALS["unavailable"][1])
    return done.stdout.decode("utf-8", errors="replace").strip()


def _find(name: str) -> Account | None:
    if not NAME.fullmatch(name):
        return None
    key = name
    if name.isdigit():
        # getent reads a number as a uid, but student numbers are common account names.
        key = _answer(["id", "-u", "--", name])
        if not key.isdigit():
            return None
    entry = _answer(["getent", "passwd", "--", key]).split("\n")[0].split(":")
    if len(entry) < 7 or not (entry[2].isdigit() and entry[3].isdigit()):
        return None
    real_name, uid, gid = entry[0], int(entry[2]), int(entry[3])
    if name.isdigit() and real_name != name:
        return None
    groups = {gid, *(int(word) for word in _answer(["id", "-G", "--", real_name]).split() if word.isdigit())}
    names = []
    for line in _answer(["getent", "group", "--", *(str(group) for group in sorted(groups))]).split("\n"):
        fields = line.split(":")
        if len(fields) >= 3 and fields[2].isdigit() and int(fields[2]) in groups:
            names.append(fields[0])
    return Account(
        name=real_name,
        uid=uid,
        gid=gid,
        groups=tuple(sorted(groups)),
        home=entry[5] or "/",
        shell=entry[6] or "/bin/bash",
        group_names=tuple(names),
    )


@dataclass
class Known:
    """What the server said about an account, and when."""

    account: Account
    asked: float  # Since then a new question waits for CACHE_SECONDS.
    here: bool  # An account of the server itself, in /etc/passwd, and not of a directory.
    away: float | None = None  # Since when it says less than before, which may only mean that the directory is out of reach.
    over: bool = False  # It does not count any more: it is gone, or nobody could say for too long.
    gone: bool = False  # The server is sure that there is no such account.

    def now(self) -> Account | None:
        return None if self.over else self.account


_cache: dict[str, Known] = {}
_asking: dict[str, threading.Thread] = {}
_asking_lock = threading.Lock()


def _own_names(file: str) -> set[str]:
    """The names in /etc/passwd or /etc/group of the server. What a directory (LDAP) knows is not in there."""
    try:
        lines = Path(f"{host_root()}/etc/{file}").read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return set()
    return {line.split(":")[0] for line in lines if ":" in line}


def _looks_in(book: str) -> str:
    """Where the server looks for its people or groups, for example "files sss", as /etc/nsswitch.conf says it. "" when it does not."""
    try:
        lines = Path(f"{host_root()}/etc/nsswitch.conf").read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return ""
    return next((where.split("#")[0].strip() for name, colon, where in (line.partition(":") for line in lines) if colon and name.strip() == book), "")


def _answers(group: str) -> bool:
    """Whether the directory knows this group now. nscd would go on answering for an hour after it was heard last, and is not asked when getent is told where to look."""
    where = _looks_in("group")
    try:
        return bool(find_group(group, *(("-s", f"group:{where}") if where else ())))
    except HTTPException:
        return False


def _kept_for(known: Known, now: Account | None) -> int:
    """How long the last answer goes on counting although this one says less, in seconds. 0: the account did change.

    getent says "nobody" in both cases: somebody was taken out of the directory, or the directory is out of reach. In the
    second one all of its groups are gone as well.
    """
    if not now and known.here:
        return 0
    own = _own_names("group")
    lost = set(known.account.group_names) - set(now.group_names if now else ()) - own
    if now and (not lost or set(now.group_names) - own):
        return 0
    if any(_answers(group) for group in lost):
        return 0
    # Many people have a group of their own name, which goes with them. It says nothing about the directory. One thing alone may
    # have been deleted. When several are gone at the same moment, it is the directory.
    gone = len(lost - {known.account.name}) + (not now)
    return KEPT_SECONDS if gone > 1 else UNSURE_SECONDS


def _ask_again(name: str) -> None:
    """Ask about somebody who is known already. While the directory does not answer, they stay who they were."""
    known, silent, account = _cache.get(name), False, None
    if not known:
        return
    try:
        account = _find(name)
    except Exception:
        silent = True
    now = time.monotonic()
    keep = KEPT_SECONDS if silent else _kept_for(known, account) if account != known.account else 0
    if keep and not known.over and (known.away is None or now - known.away < keep):
        known.asked, known.away = now, now if known.away is None else known.away
    elif account:
        _remember(name, account)
    else:  # It stays on the list, so that a page that is still open asks the server once a minute and not with every question.
        _cache[name] = replace(known, asked=now, over=True, gone=known.gone or not keep)


def _remember(name: str, account: Account) -> None:
    now = time.monotonic()
    _cache[name] = _cache[account.name] = Known(account, now, account.name in _own_names("passwd"))


def find(name: str, fresh: bool = False) -> Account | None:
    """Look an account up. Answers are kept for a minute, because every request needs them.

    An account server that is out of reach for a while must not throw out whoever is signed in: just then
    somebody has to look. So the last answer goes on counting (see _kept_for), and nobody waits long for a new one.
    """
    known = _cache.get(name)
    if fresh or not known:
        account = _find(name)
        # Whoever signs in is asked about anew. When nobody is found, that alone does not end the sessions of this person.
        if account:
            _remember(name, account)
        return account
    if time.monotonic() - known.asked < CACHE_SECONDS:
        return known.now()
    with _asking_lock:
        thread = _asking.get(name)
        if not thread or not thread.is_alive():
            thread = _asking[name] = threading.Thread(target=_ask_again, args=(name,), daemon=True)
            thread.start()
    thread.join(PATIENCE)
    if thread.is_alive():
        known.asked = time.monotonic()  # The others need not wait as well.
    known = _cache.get(name)
    return known.now() if known else None


def is_gone(name: str) -> bool:
    """Whether the server is sure that there is no such account any more. It is not while nobody can be asked."""
    if find(name):
        return False
    known = _cache.get(name)
    return not known or known.gone


def find_group(name: str, *how: str) -> str:
    """The name of this group as the server writes it, or "" when there is none. how: options for getent."""
    if not NAME.fullmatch(name):
        return ""
    found = _answer(["getent", *how, "group", "--", name]).split("\n")[0].split(":")
    # getent reads a number as a group id.
    return found[0] if len(found) >= 3 and found[2] != name else ""


def choices(most: int = 2000) -> dict[str, list[dict[str, str]]]:
    """People and groups to choose from. A directory such as LDAP often lists nobody: those names have to be typed."""

    def rows(database: str, fields: int) -> list[list[str]]:
        lines = [line.split(":") for line in _answer(["getent", database]).split("\n")]
        # Everything below 1000 belongs to programs, except for root. 65534 is "nobody".
        return [line for line in lines if len(line) >= fields and line[2].isdigit() and (line[2] == "0" or int(line[2]) >= 1000) and line[2] != "65534"]

    people = [{"name": line[0], "full_name": line[4].split(",")[0]} for line in rows("passwd", 7) if not line[6].endswith(("/nologin", "/false"))]
    names = {person["name"] for person in people}
    # The administrators of a server are in one of these. Most people have a group of their own name, which nobody would choose.
    groups = {line[0] for line in rows("group", 4) if line[0] not in names} | {name for name in ("wheel", "sudo") if find_group(name)}
    return {"users": people[:most], "groups": [{"name": name} for name in sorted(groups)[:most]]}


def lookup_account(name: str) -> Account:
    account = find(name)
    if not account:
        raise HTTPException(status_code=403, detail=f"서버에서 '{name}' 계정을 찾을 수 없습니다.")
    return account


def process_account() -> Account:
    import pwd

    entry = pwd.getpwuid(os.geteuid())
    return Account(
        name=entry.pw_name,
        uid=entry.pw_uid,
        gid=entry.pw_gid,
        groups=tuple(os.getgrouplist(entry.pw_name, entry.pw_gid)),
        home=entry.pw_dir or "/",
        shell=entry.pw_shell or "/bin/bash",
    )


# ---------------------------------------------------------------------------
# Whether the password is right
# ---------------------------------------------------------------------------


_checker: dict[str, Any] = {"python": None, "service": "", "expires_at": 0.0}


def _run_login_helper(python: str, request: dict[str, Any], timeout: int) -> dict[str, Any]:
    command = [python, "-E", "-s", "-S", "-c", LOGIN_HELPER.read_text(encoding="utf-8")]
    proc = on_server(command, json.dumps(request).encode() + b"\n", timeout)
    try:
        answer = json.loads(proc.stdout.decode("utf-8", errors="replace").strip().split("\n")[-1])
    except json.JSONDecodeError:
        answer = None
    # SIGALRM: the answer was complete, but making the home folder took too long.
    if proc.returncode not in {0, -signal.SIGALRM} or not isinstance(answer, dict):
        return {"result": "error"}
    return answer


def pam_service() -> str:
    """Return the PAM service that checks passwords, or "" when the server's PAM cannot be used."""
    if _checker["expires_at"] > time.monotonic():
        return _checker["service"]
    root = host_root()
    pythons = [path for path in SERVER_PYTHONS if os.path.lexists(root + path)] if root else [sys.executable]
    # Once PAM has worked, a failed check must not open the simpler way past the server's rules.
    found = {"python": _checker["python"], "service": _checker["service"]}
    for python in pythons:
        answer = _run_login_helper(python, {"op": "ready"}, LOOKUP_TIMEOUT)
        if answer["result"] == "ready":
            found = {"python": python, "service": answer["service"]}
            break
    _checker.update(found, expires_at=time.monotonic() + CACHE_SECONDS)
    return _checker["service"]


def _shadow_hash(name: str) -> str:
    """Return the password hash of a local account that may log in, or ""."""
    try:
        lines = Path(host_root() + "/etc/shadow").read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return ""
    for line in lines:
        fields = line.split(":")
        if fields[0] == name and len(fields) >= 8:
            expired = fields[7].isdigit() and int(fields[7]) <= time.time() // 86400
            return "" if expired or fields[1][:1] in {"!", "*"} else fields[1]
    return ""


def shadow_available() -> bool:
    if not SHADOW_FALLBACK:
        return False
    try:
        import crypt  # noqa: F401
    except ImportError:
        return False
    return os.access(host_root() + "/etc/shadow", os.R_OK)


def _check_shadow(name: str, password: str) -> str:
    import crypt

    stored = _shadow_hash(name)
    checked = crypt.crypt(password, stored) if stored else None
    return "ok" if checked and hmac.compare_digest(checked, stored) else "wrong"


def sign_in(name: str, password: str, peer: str = "", make_home: bool = True) -> str:
    """Check a password and return the account's real name. Raises when the login is refused."""
    if not NAME.fullmatch(name) or "\0" in password:
        raise HTTPException(status_code=401, detail=REFUSALS["wrong"][1])
    account = find(name, fresh=True)
    # The usual way to keep an account out of a terminal. This page replaces the terminal, so it counts here too.
    has_shell = bool(account) and os.path.basename(account.shell) not in {"nologin", "false"}
    if pam_service():
        request = {
            "op": "login",
            "user": account.name if account else name,
            "password": password,
            "peer": peer,
            "home": account.home if has_shell and make_home else "",
        }
        # Unknown names are asked about as well, so the answer takes as long and the server logs the attempt.
        result = _run_login_helper(_checker["python"], request, LOGIN_TIMEOUT)["result"]
    elif shadow_available():
        result = _check_shadow(account.name, password) if account else "wrong"
    else:
        raise HTTPException(status_code=503, detail="이 서버의 PAM을 사용할 수 없어 로그인을 확인하지 못합니다. 서버에 python3가 있는지 확인하세요.")
    if not account and result in {"ok", "refused", "renew"}:
        result = "wrong"
    if result == "ok" and not has_shell:
        result = "refused"
    if result != "ok":
        status, detail = REFUSALS.get(result, (503, "서버의 로그인 설정(PAM)에서 오류가 났습니다. 관리자가 서버의 인증 로그를 확인해야 합니다."))
        raise HTTPException(status_code=status, detail=detail)
    return account.name
