import smtplib
import ssl
from contextlib import closing, suppress
from dataclasses import dataclass, field

from .base import (
    MAIL_TIMEOUT_SECONDS,
    DeliveryRejected,
    OutboxMessage,
    Receipt,
    mime_message,
)


@dataclass(frozen=True)
class SMTPDriver:
    host: str
    port: int
    security: str
    sender: str
    username: str
    password: str = field(repr=False)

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
