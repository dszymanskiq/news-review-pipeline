import os
import smtplib
import ssl
from contextlib import closing, suppress
from dataclasses import dataclass, field

from .base import (
    MAIL_TIMEOUT_SECONDS,
    DeliveryRejected,
    OutboxMessage,
    Receipt,
    configured_sender,
    mime_message,
    required_env,
)

SMTP_HOST_ENV = "NEWS_REVIEW_SMTP_HOST"
SMTP_PORT_ENV = "NEWS_REVIEW_SMTP_PORT"
SMTP_SECURITY_ENV = "NEWS_REVIEW_SMTP_SECURITY"
SMTP_USERNAME_ENV = "NEWS_REVIEW_SMTP_USERNAME"
SMTP_PASSWORD_ENV = "NEWS_REVIEW_SMTP_PASSWORD"
DEFAULT_PORTS = {"starttls": 587, "tls": 465, "none": 25}


@dataclass(frozen=True)
class SMTPDriver:
    host: str
    port: int
    security: str
    sender: str
    username: str
    password: str = field(repr=False)

    @classmethod
    def from_env(cls) -> "SMTPDriver":
        security = os.getenv(SMTP_SECURITY_ENV, "starttls")
        if security not in DEFAULT_PORTS:
            raise ValueError(f"{SMTP_SECURITY_ENV} must be starttls, tls, or none")
        try:
            port = int(os.getenv(SMTP_PORT_ENV, str(DEFAULT_PORTS[security])))
        except ValueError:
            raise ValueError(f"{SMTP_PORT_ENV} must be a port from 1 to 65535") from None
        if not 1 <= port <= 65535:
            raise ValueError(f"{SMTP_PORT_ENV} must be a port from 1 to 65535")
        host = required_env(SMTP_HOST_ENV)
        if any(char.isspace() or not char.isprintable() for char in host):
            raise ValueError(f"{SMTP_HOST_ENV} must be a hostname or IP address")
        username = os.getenv(SMTP_USERNAME_ENV, "")
        password = os.getenv(SMTP_PASSWORD_ENV, "")
        if bool(username) != bool(password):
            raise ValueError(f"Set both {SMTP_USERNAME_ENV} and {SMTP_PASSWORD_ENV} to log in")
        if username and security == "none":
            raise ValueError("SMTP login requires starttls or tls")
        return cls(host, port, security, configured_sender(), username, password)

    def connect(self) -> smtplib.SMTP:
        try:
            if self.security == "tls":
                return smtplib.SMTP_SSL(
                    self.host, self.port, timeout=MAIL_TIMEOUT_SECONDS,
                    context=ssl.create_default_context(),
                )
            return smtplib.SMTP(self.host, self.port, timeout=MAIL_TIMEOUT_SECONDS)
        except OSError:
            raise DeliveryRejected("SMTP connection failed before sending") from None

    def send(self, message: OutboxMessage) -> Receipt:
        email = mime_message(message, self.sender)
        with closing(self.connect()) as client:
            try:
                if self.security == "starttls":
                    client.starttls(context=ssl.create_default_context())
                if self.username:
                    client.login(self.username, self.password)
            except (OSError, ValueError):
                raise DeliveryRejected("SMTP setup or login failed before sending") from None
            try:
                client.send_message(email)
            except (
                smtplib.SMTPDataError,
                smtplib.SMTPHeloError,
                smtplib.SMTPNotSupportedError,
                smtplib.SMTPRecipientsRefused,
                smtplib.SMTPSenderRefused,
            ):
                raise DeliveryRejected("The SMTP server rejected the message") from None
            # The relay has already accepted DATA. A missing QUIT response cannot undo it.
            with suppress(OSError):
                client.quit()
        return Receipt(detail="accepted by SMTP relay")
