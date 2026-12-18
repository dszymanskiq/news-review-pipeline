import os
from dataclasses import dataclass
from email.errors import HeaderParseError
from email.headerregistry import Address
from email.message import EmailMessage
from email.policy import SMTP
from email.utils import formatdate
from html import escape
from typing import Protocol

from ..articles import canonical_url

MAIL_TIMEOUT_SECONDS = 30
MAIL_FROM_ENV = "NEWS_REVIEW_MAIL_FROM"


@dataclass(frozen=True)
class OutboxMessage:
    delivery_id: str
    recipient: str
    subject: str
    text_body: str | None
    html_body: str | None

    def as_html(self) -> str:
        return self.html_body or email_html(self.text_body or "")


@dataclass(frozen=True)
class Receipt:
    message_id: str | None = None
    detail: str = "accepted"


class MailDriver(Protocol):
    def send(self, message: OutboxMessage) -> Receipt: ...


class DeliveryRejected(ValueError):
    """The provider did not accept the message, so it can be retried."""


def required_env(name: str) -> str:
    value = os.getenv(name)
    if not value or not value.strip():
        raise ValueError(f"Set {name} to use the selected mail driver")
    return value


def mailbox(value: str, label: str) -> str:
    try:
        address = Address(addr_spec=value)
    except (ValueError, HeaderParseError):
        raise ValueError(f"{label} must be a single email address") from None
    if not address.domain or not address.username:
        raise ValueError(f"{label} must be a single email address")
    return address.addr_spec


def configured_sender() -> str:
    return mailbox(required_env(MAIL_FROM_ENV), MAIL_FROM_ENV)


def mime_message(message: OutboxMessage, sender: str) -> EmailMessage:
    email = EmailMessage(policy=SMTP)
    try:
        email["From"] = sender
        email["To"] = mailbox(message.recipient, "The queued recipient")
        email["Subject"] = message.subject
        email["Date"] = formatdate(usegmt=True)
        if message.text_body is None:
            email.set_content(message.as_html(), subtype="html", cte="quoted-printable")
        else:
            email.set_content(message.text_body, cte="quoted-printable")
            email.add_alternative(message.as_html(), subtype="html", cte="quoted-printable")
    except (ValueError, HeaderParseError) as error:
        raise DeliveryRejected("The queued message has an invalid email header or body") from error
    return email


def email_html(body: str) -> str:
    lines = []
    for line in body.splitlines():
        if line.startswith("## "):
            lines.append(f"<h2>{escape(line.removeprefix('## '))}</h2>")
            continue
        prefix, space, url = line.rpartition(" ")
        try:
            canonical_url(url)
        except ValueError:
            lines.append(f"{escape(line)}<br>")
        else:
            link = escape(url)
            lines.append(f'{escape(prefix)}{space}<a href="{link}">{link}</a><br>')
    return "<div>" + "\n".join(lines) + "</div>"
