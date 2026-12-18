import json
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .base import MAIL_TIMEOUT_SECONDS, DeliveryRejected, Receipt, required_env

REJECTED_REQUESTS = frozenset({400, 401, 403, 404, 405, 413, 415, 422, 429})
MAX_RESPONSE_BYTES = 65_536


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def bearer_token(name: str) -> str:
    token = required_env(name)
    if not token.isascii() or any(char.isspace() or not char.isprintable() for char in token):
        raise ValueError(f"{name} must contain a valid bearer token")
    return token


def post_json(
    url: str,
    payload: dict,
    *,
    provider: str,
    token: str | None = None,
    rejected_statuses: frozenset[int] = REJECTED_REQUESTS,
) -> tuple[int, bytes]:
    headers = {"Content-Type": "application/json"}
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    request = Request(
        url, data=json.dumps(payload, ensure_ascii=False).encode("utf-8"), headers=headers
    )
    try:
        with build_opener(NoRedirect()).open(request, timeout=MAIL_TIMEOUT_SECONDS) as response:
            status, body = response.status, response.read(MAX_RESPONSE_BYTES + 1)
    except HTTPError as error:
        error.close()
        if error.code in rejected_statuses:
            raise DeliveryRejected(f"{provider} rejected delivery (HTTP {error.code})") from None
        raise ValueError(f"{provider} did not confirm delivery (HTTP {error.code})") from None
    if len(body) > MAX_RESPONSE_BYTES:
        raise ValueError(f"{provider} returned an oversized delivery response")
    return status, body


def gmail_receipt(body: bytes, provider: str) -> Receipt:
    error_message = f"{provider} did not return a Gmail message ID"
    try:
        result = json.loads(body)
    except ValueError:
        raise ValueError(error_message) from None
    message_id = result.get("id") if isinstance(result, dict) else None
    if not isinstance(message_id, str) or not message_id.strip() or not message_id.isprintable():
        raise ValueError(error_message)
    return Receipt(message_id, f"Gmail ID {message_id}")
