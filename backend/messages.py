"""Sends mail and messages to Teams, Telegram and Slack, and says in plain words why one could not be sent."""

from __future__ import annotations

import errno
import html
import http.client
import json
import re
import smtplib
import socket
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Mapping
from email.header import Header
from email.mime.application import MIMEApplication
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.utils import formataddr, formatdate, make_msgid, parseaddr
from typing import Any

from backend import language, mail_look


# A mail server that looks up names on a network without DNS can take a while to say hello.
TIMEOUT = 30
# Once it has the whole mail, it may look for viruses before it says so, and some servers wait for 30 seconds on purpose. Whoever hangs up before that sends the same mail again.
TAKING_TIMEOUT = 120
CHANNELS = {"mail": "메일", "teams": "Teams", "telegram": "텔레그램", "slack": "Slack", "webhook": "Webhook"}
# People look at these on a phone, so they get a short text, and at first only what is urgent.
MESSENGERS = ("teams", "telegram", "slack")
URL_SETTINGS = {"teams": "teams_webhook_url", "slack": "slack_webhook_url", "webhook": "webhook_url"}
SETTINGS = {
    "mail": ("smtp_host", "smtp_port", "smtp_username", "smtp_password", "smtp_from", "smtp_tls", "smtp_verify", "email_recipients"),
    "telegram": ("telegram_token", "telegram_chats"),
    **{name: (key,) for name, key in URL_SETTINGS.items()},
}
TELEGRAM = "https://api.telegram.org"
TOKEN = re.compile(r"\d{3,20}:[A-Za-z0-9_-]{20,80}")
# How a message looks where it can have a colour: when something breaks, when it works again, and when there is something to do one of these days.
TONES = {"alert.started": "bad", "alert.ended": "good", "alert.warranty": "warn", "alert.reminder": "bad", "alert.again": "bad", "alert.next": "bad", "alert.calm": "good", "drill.started": "bad", "drill.ended": "good"}
MARKS = {"bad": "🔴 ", "good": "🟢 ", "warn": "🟡 "}
NO_ADDRESS = "주소가 올바르지 않습니다. 'https://'부터 끝까지 다시 복사하세요."
ADDRESS = re.compile(r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?")


class SendError(Exception):
    """A message was not sent. The text is the reason, for the person who reads the screen."""


class NoWay(SendError):
    """It is the mail server or the way to it, and not the address. The next message would come no further."""


class NoSignIn(NoWay):
    """The mail server refused the account or its password. Whoever tries that too often may find the account locked."""


class NoSender(NoWay):
    """The mail server lets nothing out from this address. A look without a message does not notice that."""


class PartlySent(SendError):
    """Some of the addresses were refused. Sending again would give the others the same mail twice."""


def valid_address(text: str) -> bool:
    return len(text) <= 254 and ADDRESS.fullmatch(text) is not None


def recipients(settings: Mapping[str, Any]) -> list[str]:
    return [item.strip() for item in settings.get("email_recipients") or [] if item.strip()]


def mail_ready(settings: Mapping[str, Any]) -> bool:
    return bool(str(settings.get("smtp_host") or "").strip())


def is_ready(name: str, settings: Mapping[str, Any]) -> bool:
    if name == "mail":
        return mail_ready(settings) and bool(recipients(settings))
    if name == "telegram":
        return bool(settings.get("telegram_token") and settings.get("telegram_chats"))
    return bool(str(settings.get(URL_SETTINGS[name]) or "").strip())


def channels_in_use(settings: Mapping[str, Any]) -> list[str]:
    """Return the ways that are set up to tell the operators something."""
    return [name for name in CHANNELS if is_ready(name, settings)]


def same_way(name: str, one: Mapping[str, Any], other: Mapping[str, Any]) -> bool:
    """Whether a message goes out in the same way with both settings, so that how it went for one tells about the other."""
    return all((one.get(key) or "") == (other.get(key) or "") for key in SETTINGS[name])


def _said(answer: Any) -> str:
    text = answer.decode("utf-8", "replace") if isinstance(answer, bytes) else str(answer)
    return " ".join(text.split())[:200]


def explain_mail_error(exc: Exception, host: str, port: int) -> str:
    place = f"{host}:{port}"
    if isinstance(exc, smtplib.SMTPAuthenticationError):
        return f"메일 서버가 계정이나 비밀번호를 거절했습니다. 2단계 인증을 쓰는 계정은 앱 비밀번호가 필요할 수 있습니다. ({_said(exc.smtp_error)})"
    if isinstance(exc, smtplib.SMTPRecipientsRefused):
        refused = "; ".join(f"{name}: {_said(answer[1])}" for name, answer in exc.recipients.items())
        return f"메일 서버가 받는 사람 주소를 거절했습니다. ({refused[:300]})"
    if isinstance(exc, smtplib.SMTPSenderRefused):
        return f"메일 서버가 보내는 주소({exc.sender})를 거절했습니다. ({_said(exc.smtp_error)})"
    if isinstance(exc, smtplib.SMTPNotSupportedError):
        if "STARTTLS" in str(exc):
            return "메일 서버가 이 포트에서 암호화(TLS)를 지원하지 않습니다. 포트를 확인하거나, 믿을 수 있는 사내망이라면 '보내는 주소와 암호화'에서 '암호화해서 보내기'를 끄세요."
        return f"메일 서버가 이 방식을 지원하지 않습니다. 로그인이 필요 없는 서버라면 계정 칸을 비워 두세요. ({_said(exc)})"
    if isinstance(exc, ssl.SSLCertVerificationError):
        return f"메일 서버의 인증서를 확인할 수 없습니다. 사내 서버라서 괜찮다면 '보내는 주소와 암호화'에서 '메일 서버의 인증서 확인'을 끄세요. ({_said(exc.verify_message)})"
    if isinstance(exc, ssl.SSLError):
        return f"메일 서버와 암호화 연결을 맺지 못했습니다. 포트 465는 처음부터 암호화하고 587과 25는 연결한 뒤에 암호화합니다. ({_said(exc.reason or exc)})"
    if isinstance(exc, socket.gaierror):
        return f"메일 서버 '{host}'의 이름을 찾을 수 없습니다. 주소와 DNS를 확인하세요."
    if isinstance(exc, TimeoutError) or "timed out" in str(exc):
        return f"메일 서버({place})가 응답하지 않습니다. 포트 번호와 방화벽을 확인하세요."
    if isinstance(exc, ConnectionRefusedError):
        return f"메일 서버({place})가 연결을 거부합니다. 포트 번호를 확인하세요."
    if isinstance(exc, smtplib.SMTPServerDisconnected):
        return f"메일 서버({place})가 연결을 끊었습니다. ({_said(exc)})"
    if isinstance(exc, smtplib.SMTPResponseException):
        return f"메일 서버가 메일을 받지 않았습니다. ({exc.smtp_code} {_said(exc.smtp_error)})"
    if isinstance(exc, UnicodeError):
        return "메일 서버 주소, 계정, 비밀번호에 쓸 수 없는 글자가 있습니다."
    return f"메일을 보내지 못했습니다. ({_said(exc)})"


# Of what smtplib says, these have nothing to do with who gets the mail. Other errors than its own come from the network.
SAME_FOR_ALL = (smtplib.SMTPAuthenticationError, smtplib.SMTPConnectError, smtplib.SMTPHeloError, smtplib.SMTPNotSupportedError, smtplib.SMTPSenderRefused, smtplib.SMTPServerDisconnected)


def _mail_server(settings: dict[str, Any]) -> tuple[str, int, str]:
    """Its address, the port and the account."""
    return str(settings.get("smtp_host") or "").strip(), int(settings.get("smtp_port") or 587), str(settings.get("smtp_username") or "").strip()


def _connect(settings: dict[str, Any], host: str, port: int) -> smtplib.SMTP:
    context = ssl.create_default_context()
    if not settings.get("smtp_verify", True):
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
    if port == 465:
        return smtplib.SMTP_SSL(host, port, timeout=TIMEOUT, context=context)
    smtp = smtplib.SMTP(host, port, timeout=TIMEOUT)
    try:
        if settings.get("smtp_tls", True):
            smtp.starttls(context=context)
    except BaseException:
        smtp.close()
        raise
    return smtp


def send_mail(settings: dict[str, Any], to: list[str], subject: str, text: str, files: dict[str, bytes] | None = None, drawn: str = "") -> None:
    """files: what goes with the mail, by the name that the reader sees. drawn: the same words as a page (mail_look.py), for the programs that can show one."""
    host, port, user = _mail_server(settings)
    if not host:
        raise SendError("메일 서버가 설정되지 않았습니다.")
    wrong = [item for item in to if not valid_address(item)]
    if wrong or not to:
        raise SendError(f"메일 주소가 올바르지 않습니다: {wrong[0]}" if wrong else "받는 사람이 없습니다.")
    sender = str(settings.get("smtp_from") or "").strip() or user or f"d-aquila@{socket.gethostname()}"
    name, address = parseaddr(sender)
    if not valid_address(address):
        raise SendError(f"보내는 주소가 올바르지 않습니다: {sender}")
    # EmailMessage loses spaces when it wraps a long Korean subject. This older way does not.
    mail: MIMEText | MIMEMultipart = MIMEText(text, "plain", "utf-8")
    if drawn:
        both = MIMEMultipart("alternative")  # A program shows the last one that it knows.
        both.attach(mail)
        both.attach(MIMEText(drawn, "html", "utf-8"))
        mail = both
    if files:
        whole = MIMEMultipart()
        whole.attach(mail)
        for title, content in files.items():
            part = MIMEApplication(content)
            part.add_header("Content-Disposition", "attachment", filename=title)
            whole.attach(part)
        mail = whole
    mail["Subject"] = Header(" ".join(subject.split()), "utf-8")
    mail["From"] = formataddr((name, address))
    mail["To"] = ", ".join(to)
    mail["Date"] = formatdate(localtime=True)
    mail["Message-ID"] = make_msgid("d-aquila", address.rsplit("@", 1)[1])
    # Keeps out-of-office replies from answering a machine.
    mail["Auto-Submitted"] = "auto-generated"
    refused = None
    try:
        with _connect(settings, host, port) as smtp:
            if user:
                smtp.login(user, str(settings.get("smtp_password") or ""))
            smtp.sock.settimeout(TAKING_TIMEOUT)
            refused = smtp.send_message(mail, from_addr=address, to_addrs=to)
            smtp.sock.settimeout(TIMEOUT)
    except (OSError, smtplib.SMTPException, UnicodeError, ValueError) as exc:
        if refused is None:  # Otherwise the server has the mail, and only says goodbye in a way of its own.
            away = isinstance(exc, SAME_FOR_ALL) or isinstance(exc, OSError) and not isinstance(exc, smtplib.SMTPException)
            kind = {smtplib.SMTPAuthenticationError: NoSignIn, smtplib.SMTPSenderRefused: NoSender}.get(type(exc), NoWay if away else SendError)
            raise kind(explain_mail_error(exc, host, port)) from exc
    if refused:
        names = ", ".join(refused)
        raise PartlySent(f"일부에게만 보냈습니다. 메일 서버가 거절한 주소: {names}")


# --- a look without a message -------------------------------------------------

# Only these can be asked. The address of a channel in Teams or Slack does nothing but take messages, so without one it would prove nothing.
CAN_BE_ASKED = ("mail", "telegram")


def look(name: str, settings: dict[str, Any]) -> None:
    """Whether a message would find its way now, as far as that shows without one. Raises SendError when it would not, and NoWay when it is the server or the account."""
    (_look_at_mail if name == "mail" else _look_at_telegram)(settings)


def _look_at_mail(settings: dict[str, Any]) -> None:
    host, port, user = _mail_server(settings)
    try:
        with _connect(settings, host, port) as smtp:
            if user:
                smtp.login(user, str(settings.get("smtp_password") or ""))
            smtp.noop()
    except (OSError, smtplib.SMTPException, UnicodeError, ValueError) as exc:
        raise (NoSignIn if isinstance(exc, smtplib.SMTPAuthenticationError) else NoWay)(explain_mail_error(exc, host, port)) from exc


def _look_at_telegram(settings: dict[str, Any]) -> None:
    token, chats, gone = str(settings.get("telegram_token") or "").strip(), settings.get("telegram_chats") or [], []
    try:
        telegram(token, "getMe")
        for chat in chats:
            try:
                telegram(token, "getChat", chat_id=chat["id"])
            except Refused as exc:
                if exc.wait is not None:
                    raise  # It has no time now, and that says nothing about the chat.
                if not exc.moved_to:  # A group that got another number still gets its messages.
                    gone.append(f"{chat.get('name') or chat['id']}: {exc}")
    except SendError as exc:
        raise NoWay(str(exc)) from exc
    if gone:
        raise SendError(gone[0]) if len(gone) == len(chats) else PartlySent(f"알림이 가지 않는 대화방이 있습니다. {gone[0]}")


def explain_web_error(exc: Exception, host: str) -> str:
    """Why nothing went to a web address, for the person who typed it in."""
    if isinstance(exc, urllib.error.HTTPError):
        if exc.code in {401, 403}:
            return f"받는 쪽이 이 주소를 거절했습니다. 주소가 중간에 잘리지 않았는지 보고, 처음부터 끝까지 다시 복사하세요. (HTTP {exc.code})"
        if exc.code in {404, 410}:
            return f"받는 쪽에 이 주소가 없습니다. 채널이나 워크플로를 지웠다면 새 주소를 만드세요. (HTTP {exc.code})"
        if exc.code == 429:
            return "너무 자주 보내서 받는 쪽이 잠시 막았습니다. 조금 지나면 풀립니다. (HTTP 429)"
        if exc.code in MOVED:
            return f"이 주소는 다른 곳으로 넘어갑니다: {leads_to(exc)}. 넘어가면 내용이 사라지므로 보내지 않았습니다. 받는 쪽에서 새 주소를 받아 적으세요. (HTTP {exc.code})"
        return f"받는 쪽이 거절했습니다. (HTTP {exc.code})"
    reason = getattr(exc, "reason", exc)
    if isinstance(reason, ssl.SSLCertVerificationError):
        return f"받는 쪽({host})의 인증서를 확인할 수 없습니다. ({_said(reason.verify_message)})"
    if isinstance(reason, socket.gaierror):
        return f"'{host}' 이름을 찾을 수 없습니다. 주소가 맞다면 이 서버가 인터넷에 연결되어 있는지, DNS가 되는지 확인하세요."
    if isinstance(reason, TimeoutError) or "timed out" in str(reason):
        return f"받는 쪽({host})이 응답하지 않습니다. 이 서버에서 밖으로 나가는 연결을 방화벽이 막는지 확인하세요."
    if isinstance(reason, ConnectionRefusedError):
        return f"받는 쪽({host})이 연결을 거부합니다. 주소를 확인하세요."
    if isinstance(reason, OSError) and reason.errno in {errno.ENETUNREACH, errno.EHOSTUNREACH}:
        return f"이 서버에서 {host}에 연결할 수 없습니다. 인터넷에 연결되어 있는지 확인하세요."
    if isinstance(reason, (ValueError, http.client.InvalidURL)):  # What Python says about it repeats the address, and the address is a secret.
        return "주소에 쓸 수 없는 글자가 있습니다. 처음부터 끝까지 다시 복사하세요."
    return f"보내지 못했습니다. ({_said(reason)})"


class StayHere(urllib.request.HTTPRedirectHandler):
    """A message that is sent on to another address would arrive there as an empty question, and nobody would notice."""

    def redirect_request(self, *_: Any) -> None:
        return None


POST = urllib.request.build_opener(StayHere)
MOVED = {301, 302, 303, 307, 308}


def leads_to(exc: urllib.error.HTTPError) -> str:
    """The server behind a redirection. The rest of an address can be a secret."""
    try:
        place = urllib.parse.urlsplit(urllib.parse.urljoin(exc.url or "", exc.headers.get("Location") or ""))
        return _said(f"{place.scheme}://{place.hostname}{f':{place.port}' if place.port else ''}") if place.hostname else "?"
    except ValueError:
        return "?"


def _ask(request: urllib.request.Request, host: str, timeout: float = TIMEOUT) -> bytes:
    try:
        with (POST.open if request.data is not None else urllib.request.urlopen)(request, timeout=timeout) as answer:
            return answer.read(4 << 20)
    except (OSError, ValueError, http.client.HTTPException) as exc:
        raise SendError(explain_web_error(exc, host)) from exc


def host_of(url: str) -> str:
    """The name of the server in an address of the web. "" when it is none."""
    if re.fullmatch(r"https?://[!-~]+", url, re.IGNORECASE):
        try:
            address = urllib.parse.urlsplit(url)
            return (address.hostname or "") if address.port is None or address.port else ""
        except ValueError:
            pass
    return ""


def is_web_address(url: str) -> bool:
    return bool(host_of(url))


def _web_address(url: str) -> str:
    host = host_of(url)
    if not host:
        raise SendError(NO_ADDRESS)
    return host


def post(url: str, body: dict[str, Any]) -> None:
    host = _web_address(url)
    data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    _ask(urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"}, method="POST"), host)


def beat(url: str) -> None:
    """Tell a service elsewhere that this server is alive. It raises the alarm when it hears nothing any more."""
    _ask(urllib.request.Request(url, headers={"User-Agent": "D-aquila"}), _web_address(url), timeout=10)


# --- Telegram ---------------------------------------------------------------


class Refused(SendError):
    """Telegram heard the question and said no. wait: after so many seconds it may say yes. None: it says no for good. for_all: to every chat, because it is the bot or Telegram itself."""

    def __init__(self, reason: str, moved_to: Any = None, wait: float | None = None, for_all: bool = False) -> None:
        super().__init__(reason)
        self.moved_to = moved_to
        self.wait = wait
        self.for_all = for_all


def _telegram_says(code: int, words: str) -> str:
    if code in {401, 404}:
        return "텔레그램이 이 봇 토큰을 모릅니다. @BotFather에서 토큰을 다시 복사하세요."
    if code == 403:
        return "봇이 대화방에 없거나 차단되었습니다. 대화방에 봇을 다시 초대하세요."
    if code == 409:
        return "다른 프로그램이 이 봇을 쓰고 있어 대화방을 찾을 수 없습니다. 알림에만 쓸 봇을 새로 만드세요."
    if code == 429:
        return "알림을 너무 자주 보내서 텔레그램이 잠시 막았습니다. 조금 지나면 풀립니다."
    if "chat not found" in words:
        return "텔레그램이 이 대화방을 모릅니다. '대화방 찾기'를 다시 눌러 고르세요."
    return f"텔레그램이 거절했습니다. ({_said(words) or code})"


def telegram(token: str, method: str, **fields: Any) -> Any:
    """Ask Telegram for something. The token is part of the address, so an address must never stand in what is told about an error."""
    if not TOKEN.fullmatch(token):
        raise SendError("봇 토큰이 아닙니다. @BotFather가 보낸 토큰을 처음부터 끝까지 복사하세요. 숫자와 콜론(:)으로 시작합니다.")
    data = json.dumps(fields, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(f"{TELEGRAM}/bot{token}/{method}", data=data, headers={"Content-Type": "application/json"}, method="POST")
    try:
        answer = _ask(request, "api.telegram.org")
    except SendError as exc:
        refusal = exc.__cause__
        if not isinstance(refusal, urllib.error.HTTPError) or refusal.code in MOVED:
            raise
        said = _object(refusal.read(65536))
        more, wait = said.get("parameters") or {}, SOON if refusal.code >= 500 else None
        if refusal.code == 429:
            wait = max(more["retry_after"], 1) if isinstance(more.get("retry_after"), int) else SOON
        raise Refused(_telegram_says(refusal.code, str(said.get("description") or "")), more.get("migrate_to_chat_id"), wait, refusal.code in {401, 404} or refusal.code >= 500) from None
    return _object(answer).get("result")


def _object(answer: bytes) -> dict[str, Any]:
    try:
        said = json.loads(answer)
    except ValueError:
        return {}
    return said if isinstance(said, dict) else {}


def telegram_chats(token: str) -> dict[str, Any]:
    """Who the bot is, and where people talked to it or invited it. Telegram remembers that for a day."""
    bot = telegram(token, "getMe") or {}
    found: dict[str, dict[str, str]] = {}
    for update in telegram(token, "getUpdates", allowed_updates=["message", "channel_post", "my_chat_member"]) or []:
        news = update.get("message") or update.get("channel_post") or update.get("my_chat_member") or {}
        chat = news.get("chat") or {}
        place = str(chat.get("id") or "")
        if not place:
            continue
        if news.get("migrate_to_chat_id") or ((news.get("new_chat_member") or {}).get("status") if "my_chat_member" in update else "") in {"left", "kicked"}:
            found.pop(place, None)  # The group got another number, or the bot is not in it any more.
            continue
        name = chat.get("title") or " ".join(str(chat[part]) for part in ("first_name", "last_name") if chat.get(part)) or chat.get("username") or place
        found[place] = {"id": place, "name": _said(name), "kind": "person" if chat.get("type") == "private" else "group"}
    return {"bot": {"name": _said(bot.get("first_name") or ""), "username": _said(bot.get("username") or "")}, "chats": list(found.values())}


SOON, PATIENCE = 3, 20  # Seconds until a chat is tried once more, and how long that may take at most: the next message to Telegram waits behind this one.


def _opens(exc: SendError) -> float | None:
    """After how many seconds a chat may take the message after all. None: it will not, or nobody can wait for so long."""
    wait = exc.wait if isinstance(exc, Refused) else SOON
    return wait if wait is not None and wait <= PATIENCE else None


def send_telegram(settings: dict[str, Any], words: str) -> None:
    token, sent = str(settings.get("telegram_token") or "").strip(), 0
    message = {"text": words, "parse_mode": "HTML", "link_preview_options": {"is_disabled": True}}
    failed: list[tuple[dict[str, Any], SendError]] = []

    def to(chat: dict[str, Any]) -> None:
        try:
            telegram(token, "sendMessage", chat_id=chat["id"], **message)
        except Refused as exc:
            if not exc.moved_to:
                raise
            telegram(token, "sendMessage", chat_id=exc.moved_to, **message)  # A group that grows gets another number.

    for chat in settings.get("telegram_chats") or []:
        try:
            to(chat)
            sent += 1
        except SendError as exc:
            if not sent and not isinstance(exc, Refused):
                raise NoWay(str(exc)) from exc  # Without a way to Telegram the others need not be tried.
            failed.append((chat, exc))
    # Once one chat has it, it counts as told and is not sent again. So a chat that was only out of reach for a moment gets its second chance here.
    again = [(chat, _opens(exc)) for chat, exc in failed if sent and _opens(exc)]
    if again:
        time.sleep(max(wait for _chat, wait in again))
    for chat, _wait in again:
        failed = [row for row in failed if row[0] is not chat]
        try:
            to(chat)
        except SendError as exc:
            failed.append((chat, exc))
    if failed:
        chat, exc = failed[0]
        wrong = f"{chat.get('name') or chat['id']}: {exc}"
        if sent:
            raise PartlySent(f"일부 대화방에만 보냈습니다. {wrong}")
        raise (NoWay if isinstance(exc, Refused) and exc.for_all else SendError)(wrong)


# --- the same message in the form of each messenger --------------------------


def paragraphs(text: str) -> list[tuple[str, list[str]]]:
    """Cut a message into its paragraphs: a title and the lines below it. Only what is listed ("- gpu03 꺼짐") has a title."""
    found = []
    for part in re.split(r"\n[ \t]*\n", text.strip()):
        lines = [line.strip() for line in part.split("\n") if line.strip()]
        if lines:
            title = _short(lines.pop(0)[2:]) if lines[0].startswith("- ") else ""
            found.append((title, [_short(line) for line in lines]))
    return found


def _short(text: str, most: int = 300) -> str:
    return text if len(text) <= most else f"{text[:most - 1]}…"


def tone_of(event: str, payload: dict[str, Any]) -> str:
    """One of mail_look.TONES. What only is not watched any more was not repaired, so its end is no good news."""
    rows = payload.get("problems") or []
    if event == "alert.calm" and rows:
        return "warn"
    return "plain" if event == "alert.ended" and rows and not any(row["solved"] for row in rows) else TONES.get(event, "plain")


def telegram_text(subject: str, text: str, tone: str, link: tuple[str, str]) -> str:
    def plain(words: str) -> str:
        return html.escape(words, quote=False)

    parts = [f"{MARKS.get(tone, '')}<b>{plain(_short(subject))}</b>"]
    parts += ["\n".join(([f"<b>{plain(title)}</b>"] if title else []) + [plain(line) for line in lines]) for title, lines in paragraphs(text)]
    whole = ""
    for part in parts + ([plain(": ".join(link))] if link[1] else []):
        if len(whole) + len(part) > 3900:  # Telegram takes 4096 letters.
            return f"{whole}\n\n…"
        whole += f"\n\n{part}" if whole else part
    return whole


def teams_card(subject: str, text: str, tone: str, link: tuple[str, str]) -> dict[str, Any]:
    def block(words: str, **look: Any) -> dict[str, Any]:
        # Teams makes a link of "[name](address)". The name of a job may look like that, so something that nobody sees goes in between.
        return {"type": "TextBlock", "text": words.replace("](", "]\u200b("), "wrap": True, **look}

    style = {"bad": "attention", "good": "good", "warn": "warning"}.get(tone, "emphasis")
    body = [{"type": "Container", "style": style, "bleed": True, "items": [block(_short(subject), size="medium", weight="bolder")]}]
    for title, lines in paragraphs(text):
        if title:
            body.append(block(title, weight="bolder", separator=True, spacing="medium"))
        body += [block(line, spacing="none" if title or number else "medium", isSubtle=bool(title)) for number, line in enumerate(lines)]
    card: dict[str, Any] = {"$schema": "http://adaptivecards.io/schemas/adaptive-card.json", "type": "AdaptiveCard", "version": "1.2", "body": body, "msteams": {"width": "Full"}}
    if link[1]:
        card["actions"] = [{"type": "Action.OpenUrl", "title": link[0], "url": link[1]}]
    return {"type": "message", "attachments": [{"contentType": "application/vnd.microsoft.card.adaptive", "contentUrl": None, "content": card}]}


def slack_message(subject: str, text: str, tone: str, link: tuple[str, str]) -> dict[str, Any]:
    def plain(words: str) -> str:
        return html.escape(words, quote=False)

    parts = ["\n".join(([f"*{plain(title)}*"] if title else []) + [plain(line) for line in lines]) for title, lines in paragraphs(text)]
    if link[1]:
        parts.append(f"<{link[1]}|{plain(link[0])}>")
    blocks = [{"type": "section", "text": {"type": "mrkdwn", "text": part[:3000]}} for part in parts[:50]]
    return {"text": f"{MARKS.get(tone, '')}{plain(_short(subject))}", "attachments": [{"color": mail_look.TONES[tone][0], "blocks": blocks}]}


def is_old_teams(url: str) -> bool:
    """Whether the address belongs to the connectors of Microsoft 365. They are gone since May 2026, and a workflow has to take their place."""
    host = host_of(url).lower()
    return host == "outlook.office.com" or host.endswith("webhook.office.com")


def send(channel: str, settings: dict[str, Any], subject: str, text: str, event: str, payload: dict[str, Any]) -> None:
    """Send one message to the operators through one channel. Raises SendError."""
    reader, tone = settings.get("language") or "ko", tone_of(event, payload)
    link = (language.say("화면 열기", reader), str(settings.get("page_url") or "").strip())
    if channel == "mail":
        send_mail(settings, recipients(settings), f"[D-aquila] {subject}", f"{text}\n\n{': '.join(link)}" if link[1] else text, drawn=mail_look.drawn(subject, text, tone, reader, link))
        return
    if channel == "telegram":
        send_telegram(settings, telegram_text(subject, text, tone, link))
        return
    url = str(settings.get(URL_SETTINGS[channel]) or "").strip()
    if channel == "webhook":
        post(url, {"event": event, "payload": payload})
    elif channel == "slack":
        post(url, slack_message(subject, text, tone, link))
    elif is_old_teams(url):
        raise SendError("Microsoft가 없앤 예전 방식의 Teams 주소입니다. Teams의 워크플로에서 새 주소를 만들어 바꾸세요.")
    else:
        post(url, teams_card(subject, text, tone, link))
