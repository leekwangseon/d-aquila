"""The certificate with which D-aquila encrypts the way between it and the browsers.

"self": D-aquila has a small authority of its own and makes the certificate for all names and addresses of this server itself.
"own": somebody has a certificate for this server, and D-aquila uses that.
Without either D-aquila answers without encryption, as before. When something is wrong with the certificate it does so, too, and says why:
a screen without encryption is worth more than none.

backend/serve.py prepares all this before the program is loaded. The program `openssl` makes the certificates.
"""

from __future__ import annotations

import errno
import ipaddress
import logging
import os
import re
import shutil
import socket
import ssl
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import psutil

from backend import accounts
from backend.alerts import Findings, Problem
from backend.own_files import write_whole


log = logging.getLogger("uvicorn.error")

PLAIN_PORT = 8000
DAY = 86400
AUTHORITY_DAYS = 3650
# Phones and Macs take no certificate for longer.
SERVER_DAYS = 825
RENEW_DAYS = 60
# From here on somebody has to hear of it.
SOON_DAYS = 14
LOOK_EVERY = 600
# A server whose battery is empty starts with a clock that is years off. An authority that people made known to their PCs is not thrown away for that.
CLOCK_IS_RIGHT_AFTER = 3600
# The clock of a PC may be behind the one of this server. A certificate from this minute would be one from the future there.
EARLIER = DAY
MOST_NAMES = 100
MOST_BYTES = 1 << 20
COMMAND_TIMEOUT = 30

NO_PROGRAM = "이 서버의 D-aquila에 openssl 프로그램이 없어 인증서를 다룰 수 없습니다."
NOT_MADE = "인증서를 만들지 못했습니다."


class Trouble(Exception):
    """Why there is no certificate. The text is for the person who reads the screen."""


# ---------------------------------------------------------------------------
# What a certificate says
# ---------------------------------------------------------------------------


@dataclass
class Certificate:
    text: str  # The key and the certificates behind it, as one text. So the two never come from different times.
    context: ssl.SSLContext
    begins: float
    until: float
    names: frozenset[str]
    fingerprint: str

    def days_left(self, now: float) -> float:
        return (self.until - now) / DAY


BLOCK = re.compile(r"-----BEGIN ([A-Z0-9 ]+)-----.*?-----END \1-----", re.S)


def blocks(text: str, kind: str) -> list[str]:
    return [match[0] for match in BLOCK.finditer(text) if match[1].endswith(kind)]


def openssl(*args: str, folder: str | None = None) -> str:
    program = shutil.which("openssl")
    if not program:
        raise Trouble(NO_PROGRAM)
    # A server that is short of memory for a moment is no reason to throw away a certificate that people have made known to their PCs.
    for left in (2, 1, 0):
        try:
            done = subprocess.run([program, *args], check=False, capture_output=True, stdin=subprocess.DEVNULL, timeout=COMMAND_TIMEOUT, cwd=folder, env={**os.environ, "LC_ALL": "C"})
            if done.returncode >= 0:
                break
            why: Any = f"signal {-done.returncode}"
        except (OSError, subprocess.TimeoutExpired) as exc:
            why = exc
        log.error("openssl did not work: %s", why)
        if not left:
            raise Trouble(NOT_MADE)
        time.sleep(1)
    if done.returncode:
        log.error("openssl %s failed: %s", args[0], done.stderr.decode("utf-8", "replace").strip()[:1000])
        raise Trouble(NOT_MADE)
    return done.stdout.decode("utf-8", "replace")


def one_name(text: str) -> str:
    """A name or address in the one way of writing it. An IPv6 address has many."""
    text = text.strip().lower().rstrip(".")
    try:
        return str(ipaddress.ip_address(text))
    except ValueError:
        return text


def understand(text: str) -> Certificate:
    """Raises ssl.SSLError when the key and the certificate do not belong together."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    with tempfile.TemporaryDirectory(prefix="d-aquila-") as folder:
        file = Path(folder) / "both.pem"
        with open(os.open(file, os.O_WRONLY | os.O_CREAT, 0o600), "w", encoding="utf-8") as stream:
            stream.write(text)
        context.load_cert_chain(file, password="")  # Without a password it would ask for one at the terminal.
        said = openssl("x509", "-in", str(file), "-noout", "-dates", "-fingerprint", "-sha256", "-ext", "subjectAltName")
    dates = {name: ssl.cert_time_to_seconds(re.search(rf"^{name}=(.+)$", said, re.M)[1]) for name in ("notBefore", "notAfter")}
    names = re.findall(r"(?:DNS|IP Address):([^,\s]+)", said)
    return Certificate(text, context, dates["notBefore"], dates["notAfter"], frozenset(map(one_name, names)), re.search(r"ingerprint=([0-9A-F:]+)", said)[1])


# ---------------------------------------------------------------------------
# The names and addresses of this server
# ---------------------------------------------------------------------------


# Networks of containers and virtual machines. No other computer reaches them, and they come and go.
INNER_CARDS = re.compile(r"docker|br-|veth|virbr|cni|flannel|cali|podman|lxc|tap|vnet")
NAME = re.compile(r"(?=.{1,253}$)[a-z0-9_]([a-z0-9_-]{0,62})(\.[a-z0-9_]([a-z0-9_-]{0,62}))*")
IPV6 = Path("/proc/net/if_inet6")


def passing_addresses() -> set[str]:
    """Those that a server takes for its own way to the internet. Every day there is a new one, and nobody opens D-aquila there."""
    try:
        rows = [row.split() for row in IPV6.read_text(encoding="ascii").splitlines()]
    except OSError:
        return set()
    return {str(ipaddress.ip_address(bytes.fromhex(row[0]))) for row in rows if len(row) > 4 and int(row[4], 16) & 1}


def names_of_server(more: Iterable[str] = ()) -> list[str]:
    """The most important ones first, because there is an end to what a certificate holds."""
    found = ["localhost", "127.0.0.1", "::1", socket.gethostname(), socket.gethostname().split(".")[0], *more]
    with_full_name = socket.getfqdn()
    if with_full_name.split(".")[0].lower() == socket.gethostname().split(".")[0].lower():
        found.append(with_full_name)
    for card, addresses in sorted(psutil.net_if_addrs().items()):
        if not INNER_CARDS.match(card):
            found += [row.address.partition("%")[0] for row in addresses if row.family in {socket.AF_INET, socket.AF_INET6}]
    kept, passing = [], passing_addresses()
    for name in map(one_name, found):
        try:
            fine = not ipaddress.ip_address(name).is_link_local and name not in passing
        except ValueError:
            fine = bool(NAME.fullmatch(name))
        if fine and name not in kept:
            kept.append(name)
    return kept[:MOST_NAMES]


# ---------------------------------------------------------------------------
# Making one
# ---------------------------------------------------------------------------


CONFIG = """
[ca]
default_ca = here
[here]
dir = .
database = index.txt
new_certs_dir = .
rand_serial = yes
unique_subject = no
default_md = sha256
policy = any
[any]
organizationName = optional
commonName = supplied
[req]
distinguished_name = nobody
prompt = no
string_mask = utf8only
[nobody]
[authority]
basicConstraints = critical, CA:TRUE, pathlen:0
keyUsage = critical, keyCertSign, cRLSign
subjectKeyIdentifier = hash
[server]
basicConstraints = critical, CA:FALSE
keyUsage = critical, digitalSignature
extendedKeyUsage = serverAuth
subjectKeyIdentifier = hash
authorityKeyIdentifier = keyid
subjectAltName = @names
[names]
"""


def make(kind: str, title: str, begins: float, until: float, names: Iterable[str] = (), authority: str = "") -> str:
    """A new key and its certificate. kind: "authority" signs itself, "server" is signed by `authority`."""
    def when(moment: float) -> str:
        return datetime.fromtimestamp(moment, timezone.utc).strftime("%Y%m%d%H%M%SZ")

    names = [f"{'IP' if is_address(name) else 'DNS'}.{number} = {name}" for number, name in enumerate(names, 1)]
    with tempfile.TemporaryDirectory(prefix="d-aquila-") as folder:  # Nobody else may look into it.
        place = Path(folder)
        (place / "config").write_text(CONFIG + "\n".join(names) + "\n", encoding="utf-8")
        (place / "index.txt").touch()
        openssl("genpkey", "-algorithm", "EC", "-pkeyopt", "ec_paramgen_curve:P-256", "-out", "key", folder=folder)
        openssl("req", "-new", "-config", "config", "-key", "key", "-subj", f"/O=D-aquila/CN={title[:64]}", "-out", "asked", folder=folder)
        signer = ["-selfsign", "-keyfile", "key"]
        if authority:
            with open(os.open(place / "signer", os.O_WRONLY | os.O_CREAT, 0o600), "w", encoding="utf-8") as stream:
                stream.write(authority)
            signer = ["-cert", "signer", "-keyfile", "signer"]
        openssl("ca", "-batch", "-notext", "-config", "config", *signer, "-extensions", kind, "-startdate", when(begins), "-enddate", when(until), "-in", "asked", "-out", "made", folder=folder)
        return (place / "key").read_text(encoding="ascii") + (place / "made").read_text(encoding="ascii")


def is_address(name: str) -> bool:
    try:
        return bool(ipaddress.ip_address(name))
    except ValueError:
        return False


def signed_by(text: str, authority: str) -> bool:
    with tempfile.TemporaryDirectory(prefix="d-aquila-") as folder:
        for name, whole in (("one", text), ("by", authority)):
            (Path(folder) / name).write_text("\n".join(blocks(whole, "CERTIFICATE")), encoding="ascii")
        try:
            openssl("verify", "-no_check_time", "-CAfile", "by", "one", folder=folder)
        except Trouble:
            return False
    return True


# ---------------------------------------------------------------------------
# A certificate that somebody brought along
# ---------------------------------------------------------------------------


def read_on_server(path: str) -> str:
    """Such a file is often a link to another place on the server, which has another name in here. So the server reads it."""
    if not path.startswith("/") and os.name != "nt":
        raise Trouble(f"파일의 전체 경로를 /부터 적어야 합니다: {path}")
    try:
        if accounts.host_root():
            done = subprocess.run(accounts.server_command(["head", "-c", str(MOST_BYTES + 1), "--", path]), check=False, capture_output=True, timeout=COMMAND_TIMEOUT, cwd="/",
                                  env={"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "LC_ALL": "C"})
            if done.returncode:
                raise OSError(done.stderr.decode("utf-8", "replace").strip().rpartition(": ")[2])
            data = done.stdout
        else:
            with open(path, "rb") as stream:
                data = stream.read(MOST_BYTES + 1)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise Trouble(f"파일을 읽을 수 없습니다: {path} ({getattr(exc, 'strerror', None) or exc})") from exc
    if len(data) > MOST_BYTES:
        raise Trouble(f"인증서 파일이 아닙니다: {path}")
    return data.decode("utf-8", "replace")


def brought_along(certificate: str, key: str) -> Certificate:
    """The two files as one, when they can be used."""
    if not certificate:
        raise Trouble("인증서 파일의 경로(D_AQUILA_TLS_CERT)를 적지 않았습니다.")
    chain, secret = read_on_server(certificate), read_on_server(key or certificate)
    chained, keys = blocks(chain, "CERTIFICATE"), blocks(secret, "PRIVATE KEY")
    if not chained:
        raise Trouble(f"인증서 파일이 아닙니다: {certificate}")
    if not keys:
        raise Trouble(f"키 파일이 아닙니다: {key or certificate}")
    if "ENCRYPTED" in keys[0].split("\n\n")[0]:
        raise Trouble(f"키 파일에 비밀번호가 걸려 있습니다: {key or certificate}. 비밀번호를 뺀 키가 필요합니다.")
    try:
        found = understand("\n".join([keys[0], *chained]) + "\n")
    except ssl.SSLError as exc:
        if exc.reason == "KEY_VALUES_MISMATCH" or "MISMATCH" in str(exc):
            raise Trouble("인증서와 키가 서로 맞지 않습니다. 함께 받은 두 파일인지, 이 서버의 인증서가 파일의 맨 앞에 있는지 확인하세요.") from exc
        raise Trouble(f"인증서나 키를 쓸 수 없습니다. ({exc.reason or exc})") from exc
    except (OSError, ValueError, TypeError) as exc:
        raise Trouble(f"인증서나 키를 쓸 수 없습니다. ({type(exc).__name__})") from exc
    now = time.time()
    if found.until <= now:
        raise Trouble("기간이 이미 끝난 인증서입니다. 새 인증서를 받으세요.")
    if found.begins > now:
        raise Trouble("아직 쓸 수 없는 인증서입니다. 시작하는 날이 되지 않았거나, 이 서버의 시계가 틀립니다.")
    return found


# ---------------------------------------------------------------------------
# What D-aquila does with them
# ---------------------------------------------------------------------------


def wanted(settings: Mapping[str, str]) -> tuple[str, int]:
    """"self", "own" or "", and the port. Stops the program when a setting makes no sense, as mode.py does."""
    said = (settings.get("D_AQUILA_TLS") or "").strip().lower()
    if said not in {"", "self", "own", "off", "false", "no", "0", "true", "yes", "on", "1"}:
        raise SystemExit(f"D_AQUILA_TLS must be self or off, not {said}.")
    files = any((settings.get(name) or "").strip() for name in ("D_AQUILA_TLS_CERT", "D_AQUILA_TLS_KEY"))
    if said in {"off", "false", "no", "0"} or not said and not files:
        return "", 0
    port = (settings.get("D_AQUILA_TLS_PORT") or "").strip() or "8443"
    if not re.fullmatch(r"[0-9]{1,5}", port) or not 0 < int(port) < 65536 or int(port) == PLAIN_PORT:
        raise SystemExit(f"D_AQUILA_TLS_PORT must be a port other than {PLAIN_PORT}, not {port}.")
    return "own" if files or said == "own" else "self", int(port)


@dataclass
class Door:
    """The encrypted way in. Until prepare() found a certificate there is none, and everything is as it always was."""

    folder: Path = Path(__file__).resolve().parents[1] / "generated" / "tls"
    kind: str = ""
    port: int = 0
    plain: int = PLAIN_PORT
    files: tuple[str, str] = ("", "")
    current: Certificate | None = None
    authority: Certificate | None = None
    trouble: str = ""  # Why there is no certificate, or why the last try to get a new one did not work.
    taken: bool = False  # Whether another program has the port.
    listener: socket.socket | None = None
    more_names: Callable[[], Iterable[str]] = lambda: ()
    changed: Callable[[], None] = lambda: None  # What to do when there is a new certificate while D-aquila runs.
    looked: float = 0.0
    started: float = field(default_factory=time.monotonic)
    lock: threading.Lock = field(default_factory=threading.Lock)

    @property
    def on(self) -> bool:
        return self.listener is not None

    def prepare(self, settings: Mapping[str, str], bind: str) -> None:
        """At the start, before the program is loaded. The name of the cookie hangs on it."""
        self.kind, self.port = wanted(settings)
        self.files = tuple((settings.get(name) or "").strip() for name in ("D_AQUILA_TLS_CERT", "D_AQUILA_TLS_KEY"))
        if not self.kind:
            return
        try:
            self.renew()
            if self.current is None:
                raise Trouble(self.trouble)
            self.listen(bind)
        except Trouble as exc:
            self.trouble = str(exc)
        except Exception:  # noqa: BLE001 - D-aquila has to start, whatever is wrong with a certificate.
            log.exception("Could not prepare the certificate")
            self.trouble = NOT_MADE
        if self.listener is None:
            self.current = None
            log.error("HTTPS is off: %s", in_english(self.trouble))

    def listen(self, bind: str) -> None:
        six = ":" in bind
        listener = socket.socket(socket.AF_INET6 if six else socket.AF_INET)
        try:
            if os.name == "posix":
                listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            if six:
                listener.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)  # As asyncio does for the other port.
            listener.bind((bind, self.port))
        except OSError as exc:
            listener.close()
            if exc.errno == errno.EADDRNOTAVAIL:  # The usual port cannot be opened there either. Docker starts D-aquila again until the address is there.
                raise SystemExit(f"This server does not have the address {bind} (yet).") from exc
            self.taken = exc.errno == errno.EADDRINUSE
            raise Trouble(f"다른 프로그램이 {self.port} 포트를 쓰고 있습니다." if self.taken else f"{self.port} 포트를 열 수 없습니다. ({exc.strerror or exc})") from exc
        listener.setblocking(False)
        self.listener = listener

    # --- getting a certificate, and a new one in time ---

    def kept(self, name: str) -> Certificate | None:
        """What lies there from before, whatever its dates are."""
        try:
            return understand((self.folder / name).read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        except (OSError, ValueError, TypeError, Trouble) as exc:
            log.warning("The certificate in %s cannot be used: %s", self.folder / name, exc)
            return None

    def keep(self, name: str, text: str) -> bool:
        try:
            self.folder.mkdir(parents=True, exist_ok=True)
            self.folder.chmod(0o700)
            write_whole(self.folder / name, text, private=True)
        except OSError as exc:
            log.warning("Could not keep the certificate: %s", exc)
            return False
        return True

    def renew(self) -> None:
        """Sees to it that `current` is good, and makes or fetches a new one where that is needed."""
        with self.lock:
            before = self.current
            self.looked = time.monotonic()
            self.trouble = ""
            try:
                (self.renew_brought if self.kind == "own" else self.renew_self)()
            except Trouble as exc:
                self.trouble = str(exc)
                log.warning("The certificate is not renewed: %s", in_english(self.trouble))
        if before and before.text != self.current.text:
            self.changed()

    def renew_brought(self) -> None:
        # The copy goes on when the files are away for a moment, or when somebody put wrong ones there.
        if self.current is None and (copy := self.kept("own.pem")) and copy.until > time.time():
            self.current = copy
        found = brought_along(*self.files)
        if self.current is None or found.text != self.current.text or not (self.folder / "own.pem").exists():
            if not self.keep("own.pem", found.text):
                self.trouble = "인증서의 사본을 저장하지 못했습니다. D-aquila가 있는 저장 공간을 확인하세요."
            self.current = found

    def renew_self(self) -> None:
        now, names = time.time(), names_of_server(self.more_names())
        saved = True
        self.authority = self.authority or self.kept("authority.pem")
        self.current = self.current or self.kept("server.pem")
        strange = self.authority is None or self.authority.begins > now or self.authority.days_left(now) < RENEW_DAYS
        if self.authority is None or strange and time.monotonic() - self.started > CLOCK_IS_RIGHT_AFTER:
            title = "D-aquila " + re.sub(r"[^\w-]", "", socket.gethostname().split(".")[0], flags=re.A)
            self.authority = understand(make("authority", title, now - EARLIER, now + AUTHORITY_DAYS * DAY))
            saved = self.keep("authority.pem", self.authority.text)
        current = self.current
        if current is None or current.begins > now or current.days_left(now) < RENEW_DAYS or not current.names.issuperset(names) or not signed_by(current.text, self.authority.text):
            until = max(min(now + (SERVER_DAYS - 1) * DAY, self.authority.until), now + DAY)
            self.current = understand(make("server", names[3] if len(names) > 3 else names[0], now - EARLIER, until, names, self.authority.text))
            saved = self.keep("server.pem", self.current.text) and saved
            log.info("Made a certificate for %s", ", ".join(names))
        if not saved:
            self.trouble = "인증서를 저장하지 못했습니다. D-aquila를 다시 켜면 인증서를 새로 만들기 때문에 브라우저가 다시 경고합니다."

    def look(self) -> None:
        """Once in a while: an address may have changed, the certificate may end soon, or somebody put a new one there."""
        if self.on and time.monotonic() - self.looked > LOOK_EVERY:
            try:
                self.renew()
            except Exception:  # noqa: BLE001 - the watching must go on.
                log.exception("Could not look after the certificate")

    # --- for the screen and the alarms ---

    def view(self) -> dict[str, Any]:
        current = self.current
        return {
            "wanted": self.kind, "on": self.on, "trouble": self.trouble, "taken": self.taken, "port": self.port,
            "until": current.until if current else None, "names": sorted(current.names) if current else [],
            "authority": bool(self.on and self.kind == "self" and self.authority), "fingerprint": self.authority.fingerprint if self.on and self.authority else "",
        }

    def authority_file(self) -> str:
        """Only the certificate. The key stays here."""
        return "\n".join(blocks(self.authority.text, "CERTIFICATE")) + "\n" if self.on and self.authority else ""

    def judge(self, now: float) -> Findings:
        found, left = Findings(), self.current.days_left(now) if self.current else 0.0

        def why(text: str) -> str:
            return f"{self.trouble} · {text}" if self.trouble else text

        if not self.kind:
            found.gone.add("aquila.trouble:certificate")
        elif not self.on:
            found.bad.append(Problem("aquila.trouble", "certificate", "D-aquila 접속이 암호화되지 않음", why("로그인 비밀번호가 암호화되지 않은 채 오갑니다. 고친 뒤 D-aquila를 다시 켜세요.")))
        elif left <= 0:
            found.bad.append(Problem("aquila.trouble", "certificate", "D-aquila 인증서 기간이 끝남", why("브라우저가 경고하고 D-aquila를 열지 않을 수 있습니다. 새 인증서가 필요합니다.")))
        elif left < SOON_DAYS:
            found.bad.append(Problem("aquila.trouble", "certificate", "D-aquila 인증서 기간이 곧 끝남", why(f"{int(left)}일 뒤에 끝납니다. 끝나면 브라우저가 경고하고 D-aquila를 열지 않을 수 있습니다." if left >= 1 else "하루 안에 끝납니다. 끝나면 브라우저가 경고하고 D-aquila를 열지 않을 수 있습니다.")))
        else:
            found.good.add("aquila.trouble:certificate")
        return found


def in_english(text: str) -> str:
    from backend import language  # Here, because the reason is only needed in the log when something is wrong.
    return language.say(text, "en")


TLS = Door()
