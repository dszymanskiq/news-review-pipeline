from dataclasses import dataclass, field
from urllib.parse import quote

from .base import DeliveryRejected, OutboxMessage, Receipt, mailbox
from .http import post_json

GRAPH_URL = "https://graph.microsoft.com/v1.0"


@dataclass(frozen=True)
class OutlookDriver:
    token: str = field(repr=False)
    sender_mailbox: str | None

    def send(self, message: OutboxMessage) -> Receipt:
        try:
            recipient = mailbox(message.recipient, "The queued recipient")
        except ValueError as error:
            raise DeliveryRejected(str(error)) from None
        account = f"users/{quote(self.sender_mailbox, safe='')}" if self.sender_mailbox else "me"
        status, _ = post_json(
            f"{GRAPH_URL}/{account}/sendMail",
            {
                "message": {
                    "subject": message.subject,
                    "body": {"contentType": "HTML", "content": message.as_html()},
                    "toRecipients": [{"emailAddress": {"address": recipient}}],
                },
            },
            provider="Microsoft Graph",
            token=self.token,
        )
        if status != 202:
            raise ValueError("Microsoft Graph did not return the expected HTTP 202 acknowledgement")
        return Receipt(detail="accepted by Microsoft Graph")
