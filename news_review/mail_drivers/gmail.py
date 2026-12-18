from base64 import urlsafe_b64encode
from dataclasses import dataclass, field

from .base import OutboxMessage, Receipt, configured_sender, mime_message
from .http import bearer_token, gmail_receipt, post_json

GMAIL_ACCESS_TOKEN_ENV = "NEWS_REVIEW_GMAIL_ACCESS_TOKEN"
GMAIL_SEND_URL = "https://gmail.googleapis.com/gmail/v1/users/me/messages/send"


@dataclass(frozen=True)
class GmailDriver:
    sender: str
    token: str = field(repr=False)

    @classmethod
    def from_env(cls) -> "GmailDriver":
        return cls(configured_sender(), bearer_token(GMAIL_ACCESS_TOKEN_ENV))

    def send(self, message: OutboxMessage) -> Receipt:
        email = mime_message(message, self.sender)
        raw = urlsafe_b64encode(email.as_bytes()).decode("ascii")
        _, body = post_json(GMAIL_SEND_URL, {"raw": raw}, provider="Gmail", token=self.token)
        return gmail_receipt(body, "Gmail")
