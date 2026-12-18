import os
from collections.abc import Callable
from urllib.parse import urlsplit

from .mail_drivers.base import MailDriver, mailbox
from .mail_drivers.gmail import GmailDriver
from .mail_drivers.n8n import N8nDriver
from .mail_drivers.outlook import OutlookDriver
from .mail_drivers.smtp import SMTPDriver

MAIL_DRIVER_ENV = "NEWS_REVIEW_MAIL_DRIVER"
MAIL_FROM_ENV = "NEWS_REVIEW_MAIL_FROM"
N8N_WEBHOOK_ENV = "NEWS_REVIEW_N8N_WEBHOOK_URL"
N8N_PASSWORD_ENV = "NEWS_REVIEW_N8N_PASSWORD"
GMAIL_ACCESS_TOKEN_ENV = "NEWS_REVIEW_GMAIL_ACCESS_TOKEN"
OUTLOOK_ACCESS_TOKEN_ENV = "NEWS_REVIEW_OUTLOOK_ACCESS_TOKEN"
OUTLOOK_MAILBOX_ENV = "NEWS_REVIEW_OUTLOOK_MAILBOX"
SMTP_HOST_ENV = "NEWS_REVIEW_SMTP_HOST"
SMTP_PORT_ENV = "NEWS_REVIEW_SMTP_PORT"
SMTP_SECURITY_ENV = "NEWS_REVIEW_SMTP_SECURITY"
SMTP_USERNAME_ENV = "NEWS_REVIEW_SMTP_USERNAME"
SMTP_PASSWORD_ENV = "NEWS_REVIEW_SMTP_PASSWORD"
SMTP_PORTS = {"starttls": 587, "tls": 465, "none": 25}


def _required(name: str) -> str:
    value = os.getenv(name)
    if not value or not value.strip():
        raise ValueError(f"Set {name} to use the selected mail driver")
    return value


def _sender() -> str:
    return mailbox(_required(MAIL_FROM_ENV), MAIL_FROM_ENV)


def _bearer_token(name: str) -> str:
    token = _required(name)
    if not token.isascii() or any(char.isspace() or not char.isprintable() for char in token):
        raise ValueError(f"{name} must contain a valid bearer token")
    return token


def _n8n() -> N8nDriver:
    url = _required(N8N_WEBHOOK_ENV)
    invalid_url = f"{N8N_WEBHOOK_ENV} must be a valid HTTPS webhook URL"
    try:
        parsed = urlsplit(url)
        hostname, port = parsed.hostname, parsed.port
    except ValueError:
        raise ValueError(invalid_url) from None
    local_http = parsed.scheme == "http" and hostname in {"127.0.0.1", "::1", "localhost"}
    if (
        not hostname or port == 0 or parsed.username is not None or parsed.fragment
        or (parsed.scheme != "https" and not local_http)
        or "\\" in url or any(char.isspace() or not char.isprintable() for char in url)
    ):
        raise ValueError(invalid_url)
    return N8nDriver(url, _required(N8N_PASSWORD_ENV))


def _gmail() -> GmailDriver:
    return GmailDriver(_sender(), _bearer_token(GMAIL_ACCESS_TOKEN_ENV))


def _outlook() -> OutlookDriver:
    sender = os.getenv(OUTLOOK_MAILBOX_ENV, "").strip() or None
    if sender in {".", ".."}:
        raise ValueError(f"{OUTLOOK_MAILBOX_ENV} must be a mailbox address or user ID")
    return OutlookDriver(_bearer_token(OUTLOOK_ACCESS_TOKEN_ENV), sender)


def _smtp() -> SMTPDriver:
    security = os.getenv(SMTP_SECURITY_ENV, "starttls")
    if security not in SMTP_PORTS:
        raise ValueError(f"{SMTP_SECURITY_ENV} must be starttls, tls, or none")
    try:
        port = int(os.getenv(SMTP_PORT_ENV) or str(SMTP_PORTS[security]))
    except ValueError:
        raise ValueError(f"{SMTP_PORT_ENV} must be a port from 1 to 65535") from None
    if not 1 <= port <= 65535:
        raise ValueError(f"{SMTP_PORT_ENV} must be a port from 1 to 65535")
    host = _required(SMTP_HOST_ENV)
    if any(char.isspace() or not char.isprintable() for char in host):
        raise ValueError(f"{SMTP_HOST_ENV} must be a hostname or IP address")
    username = os.getenv(SMTP_USERNAME_ENV, "")
    password = os.getenv(SMTP_PASSWORD_ENV, "")
    if bool(username) != bool(password):
        raise ValueError(f"Set both {SMTP_USERNAME_ENV} and {SMTP_PASSWORD_ENV} to log in")
    if username and security == "none":
        raise ValueError("SMTP login requires starttls or tls")
    return SMTPDriver(host, port, security, _sender(), username, password)


DRIVERS: dict[str, Callable[[], MailDriver]] = {
    "n8n": _n8n,
    "gmail": _gmail,
    "outlook": _outlook,
    "smtp": _smtp,
}
MAIL_DRIVER_NAMES = ", ".join(("console", *DRIVERS))


def load_mail_driver() -> tuple[str, MailDriver | None]:
    name = os.getenv(MAIL_DRIVER_ENV, "console")
    if name == "console":
        return name, None
    if name not in DRIVERS:
        raise ValueError(f"{MAIL_DRIVER_ENV} must be one of {MAIL_DRIVER_NAMES}")
    return name, DRIVERS[name]()
