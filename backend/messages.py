"""Sends mail and webhook messages, and says in plain words why one could not be sent."""

from __future__ import annotations

import json
import re
import smtplib
import socket
import ssl
import urllib.error
import urllib.request
from email.header import Header
from email.mime.text import MIMEText
from email.utils import formataddr, formatdate, make_msgid, parseaddr
from typing import Any


# A mail server that looks up names on a network without DNS can take a while to say hello.
TIMEOUT = 30
CHANNELS = {"mail": "이메일", "webhook": "Webhook", "slack": "Slack", "teams": "Teams"}
URL_SETTINGS = {"webhook": "webhook_url", "slack": "slack_webhook_url", "teams": "teams_webhook_url"}
MAIL_SETTINGS = ("smtp_host", "smtp_port", "smtp_username", "smtp_password", "smtp_from", "smtp_tls", "smtp_verify", "email_recipients")
ADDRESS = re.compile(r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?")


class SendError(Exception):
    """A message was not sent. The text is the reason, for the person who reads the screen."""


class PartlySent(SendError):
    """Some of the addresses were refused. Sending again would give the others the same mail twice."""


def valid_address(text: str) -> bool:
    return len(text) <= 254 and ADDRESS.fullmatch(text) is not None


def recipients(settings: dict[str, Any]) -> list[str]:
    return [item.strip() for item in settings.get("email_recipients") or [] if item.strip()]


def mail_ready(settings: dict[str, Any]) -> bool:
    return bool(str(settings.get("smtp_host") or "").strip())


def channels_in_use(settings: dict[str, Any]) -> list[str]:
    """Return the ways that are set up to tell the operators something."""
    ready = ["mail"] if mail_ready(settings) and recipients(settings) else []
    return ready + [name for name, key in URL_SETTINGS.items() if str(settings.get(key) or "").strip()]


def same_way(name: str, one: dict[str, Any], other: dict[str, Any]) -> bool:
    """Whether a message goes out in the same way with both settings, so that how it went for one tells about the other."""
    return all((one.get(key) or "") == (other.get(key) or "") for key in (MAIL_SETTINGS if name == "mail" else (URL_SETTINGS[name],)))


def _said(answer: Any) -> str:
    text = answer.decode("utf-8", "replace") if isinstance(answer, bytes) else str(answer)
    return " ".join(text.split())[:200]


def explain_mail_error(exc: Exception, host: str, port: int) -> str:
    place = f"{host}:{port}"
    if isinstance(exc, smtplib.SMTPAuthenticationError):
        return f"메일 서버가 계정이나 비밀번호를 거절했습니다. 2단계 인증을 쓰는 계정은 앱 비밀번호가 필요할 수 있습니다. ({_said(exc.smtp_error)})"
    if isinstance(exc, smtplib.SMTPRecipientsRefused):
        refused = "; ".join(f"{name}: {_said(answer[1])}" for name, answer in exc.recipients.items())
        return f"메일 서버가 받는 사람을 거절했습니다. ({refused[:300]})"
    if isinstance(exc, smtplib.SMTPSenderRefused):
        return f"메일 서버가 보내는 주소({exc.sender})를 거절했습니다. ({_said(exc.smtp_error)})"
    if isinstance(exc, smtplib.SMTPNotSupportedError):
        if "STARTTLS" in str(exc):
            return "메일 서버가 이 포트에서 암호화(TLS)를 지원하지 않습니다. 포트를 확인하거나, 믿을 수 있는 사내망이라면 '보내는 주소와 암호화'에서 '암호화해서 보내기'를 끄세요."
        return f"메일 서버가 이 방식을 지원하지 않습니다. 로그인이 필요 없는 서버라면 계정을 비우세요. ({_said(exc)})"
    if isinstance(exc, ssl.SSLCertVerificationError):
        return f"메일 서버의 인증서를 확인할 수 없습니다. 사내 서버라서 괜찮다면 '보내는 주소와 암호화'에서 '메일 서버의 인증서 확인'을 끄세요. ({_said(exc.verify_message)})"
    if isinstance(exc, ssl.SSLError):
        return f"메일 서버와 암호화 연결을 맺지 못했습니다. 포트 465는 처음부터 암호화하고 587과 25는 연결한 뒤에 암호화합니다. ({_said(exc.reason or exc)})"
    if isinstance(exc, socket.gaierror):
        return f"메일 서버 이름 '{host}'을 찾을 수 없습니다. 주소와 DNS를 확인하세요."
    if isinstance(exc, TimeoutError) or "timed out" in str(exc):
        return f"메일 서버({place})가 응답하지 않습니다. 포트 번호와 방화벽을 확인하세요."
    if isinstance(exc, ConnectionRefusedError):
        return f"메일 서버({place})가 연결을 받지 않습니다. 포트 번호를 확인하세요."
    if isinstance(exc, smtplib.SMTPServerDisconnected):
        return f"메일 서버({place})가 연결을 끊었습니다. ({_said(exc)})"
    if isinstance(exc, smtplib.SMTPResponseException):
        return f"메일 서버가 메일을 받지 않았습니다. ({exc.smtp_code} {_said(exc.smtp_error)})"
    if isinstance(exc, UnicodeError):
        return "메일 서버 주소, 계정, 비밀번호에 쓸 수 없는 글자가 있습니다."
    return f"메일을 보내지 못했습니다. ({_said(exc)})"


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


def send_mail(settings: dict[str, Any], to: list[str], subject: str, text: str) -> None:
    host, port = str(settings.get("smtp_host") or "").strip(), int(settings.get("smtp_port") or 587)
    if not host:
        raise SendError("메일 서버가 설정되지 않았습니다.")
    wrong = [item for item in to if not valid_address(item)]
    if wrong or not to:
        raise SendError(f"메일 주소가 올바르지 않습니다: {wrong[0]}" if wrong else "받는 사람이 없습니다.")
    user = str(settings.get("smtp_username") or "").strip()
    sender = str(settings.get("smtp_from") or "").strip() or user or f"d-aquila@{socket.gethostname()}"
    name, address = parseaddr(sender)
    if not valid_address(address):
        raise SendError(f"보내는 주소가 올바르지 않습니다: {sender}")
    # EmailMessage loses spaces when it wraps a long Korean subject. This older way does not.
    mail = MIMEText(text, "plain", "utf-8")
    mail["Subject"] = Header(" ".join(subject.split()), "utf-8")
    mail["From"] = formataddr((name, address))
    mail["To"] = ", ".join(to)
    mail["Date"] = formatdate(localtime=True)
    mail["Message-ID"] = make_msgid("d-aquila", address.rsplit("@", 1)[1])
    # Keeps out-of-office replies from answering a machine.
    mail["Auto-Submitted"] = "auto-generated"
    try:
        with _connect(settings, host, port) as smtp:
            if user:
                smtp.login(user, str(settings.get("smtp_password") or ""))
            refused = smtp.send_message(mail, from_addr=address, to_addrs=to)
    except (OSError, smtplib.SMTPException, UnicodeError, ValueError) as exc:
        raise SendError(explain_mail_error(exc, host, port)) from exc
    if refused:
        names = ", ".join(refused)
        raise PartlySent(f"일부에게만 보냈습니다. 메일 서버가 거절한 주소: {names}")


def post(url: str, body: dict[str, Any]) -> None:
    if not url.lower().startswith(("http://", "https://")):
        raise SendError("주소는 http:// 나 https:// 로 시작해야 합니다.")
    data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    try:
        request = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(request, timeout=TIMEOUT) as answer:
            answer.read(4096)
    except urllib.error.HTTPError as exc:
        raise SendError(f"받는 쪽이 거절했습니다. (HTTP {exc.code})") from exc
    except urllib.error.URLError as exc:
        raise SendError(f"연결하지 못했습니다. ({_said(exc.reason)})") from exc
    except (OSError, ValueError) as exc:
        raise SendError(f"보내지 못했습니다. ({_said(exc)})") from exc


def send(channel: str, settings: dict[str, Any], subject: str, text: str, event: str, payload: dict[str, Any]) -> None:
    """Send one message to the operators through one channel. Raises SendError."""
    if channel == "mail":
        send_mail(settings, recipients(settings), f"[D-aquila] {subject}", text)
        return
    url = str(settings.get(URL_SETTINGS[channel]) or "").strip()
    post(url, {"event": event, "payload": payload} if channel == "webhook" else {"text": f"{subject}\n{text}"})
