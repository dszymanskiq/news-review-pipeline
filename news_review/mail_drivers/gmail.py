from base64 import urlsafe_b64encode
from dataclasses import dataclass, field

from .base import OutboxMessage, Receipt, mime_message
from .http import gmail_receipt, post_json

GMAIL_SEND_URL = "https://gmail.googleapis.com/gmail/v1/users/me/messages/send"


@dataclass(frozen=True)
class GmailDriver:
    sender: str
    token: str = field(repr=False)

    def send(self, message: OutboxMessage) -> Receipt:
        email = mime_message(message, self.sender)
        raw = urlsafe_b64encode(email.as_bytes()).decode("ascii")
        _, body = post_json(GMAIL_SEND_URL, {"raw": raw}, provider="Gmail", token=self.token)
        return gmail_receipt(body, "Gmail")
