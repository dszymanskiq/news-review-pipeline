from dataclasses import dataclass, field
from urllib.parse import urlsplit

from .base import OutboxMessage, Receipt, required_env
from .http import gmail_receipt, post_json

N8N_WEBHOOK_ENV = "NEWS_REVIEW_N8N_WEBHOOK_URL"
N8N_PASSWORD_ENV = "NEWS_REVIEW_N8N_PASSWORD"


@dataclass(frozen=True)
class N8nDriver:
    url: str
    password: str = field(repr=False)

    @classmethod
    def from_env(cls) -> "N8nDriver":
        url = required_env(N8N_WEBHOOK_ENV)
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
        return cls(url, required_env(N8N_PASSWORD_ENV))

    def send(self, message: OutboxMessage) -> Receipt:
        _, body = post_json(
            self.url,
            {
                "to": message.recipient,
                "title": message.subject,
                "message": message.as_html(),
                "password": self.password,
            },
            provider="n8n",
            rejected_statuses=frozenset({401, 403, 404, 405, 429}),
        )
        return gmail_receipt(body, "n8n")
