from dataclasses import dataclass, field

from .base import OutboxMessage, Receipt
from .http import gmail_receipt, post_json


@dataclass(frozen=True)
class N8nDriver:
    url: str
    password: str = field(repr=False)

    def send(self, message: OutboxMessage) -> Receipt:
        _, body = post_json(
            self.url,
            {
                "recipient": message.recipient,
                "subject": message.subject,
                "html_body": message.as_html(),
                "password": self.password,
            },
            provider="n8n",
            rejected_statuses=frozenset({401, 403, 404, 405, 429}),
        )
        return gmail_receipt(body, "n8n")
