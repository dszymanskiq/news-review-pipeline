from dataclasses import dataclass
from datetime import date
from urllib.parse import unquote_plus, urlsplit, urlunsplit

TRACKING_PARAMETERS = {"fbclid", "gclid", "mc_cid", "mc_eid"}


@dataclass(frozen=True)
class Article:
    source_url: str
    canonical_url: str
    title: str
    source_name: str
    published_at: date


def canonical_url(address: str) -> str:
    url = urlsplit(address)
    if (
        url.scheme not in {"http", "https"}
        or not url.hostname
        or url.username is not None
    ):
        raise ValueError("Invalid article URL")
    hostname = url.hostname
    if ":" in hostname:
        hostname = f"[{hostname}]"
    port = url.port
    if port is not None and (url.scheme, port) not in {("http", 80), ("https", 443)}:
        hostname = f"{hostname}:{port}"
    fields = []
    for field in url.query.split("&"):
        key = unquote_plus(field.partition("=")[0]).lower()
        if not key.startswith("utm_") and key not in TRACKING_PARAMETERS:
            fields.append(field)
    return urlunsplit((url.scheme, hostname, url.path or "/", "&".join(fields), ""))
