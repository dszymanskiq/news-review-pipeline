import gzip
import re
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date, datetime
from email.utils import parsedate_to_datetime
from html import unescape
from http.client import HTTPException
from urllib.parse import unquote_plus, urljoin, urlsplit, urlunsplit
from urllib.request import Request, urlopen

from .settings import DiscoverySettings, FeedSource

ATOM = "{http://www.w3.org/2005/Atom}"
XML_BASE = "{http://www.w3.org/XML/1998/namespace}base"
FEED_LIMIT = 4 * 1024 * 1024
TRACKING_PARAMETERS = {"fbclid", "gclid", "mc_cid", "mc_eid"}


@dataclass(frozen=True)
class Candidate:
    source_url: str
    canonical_url: str
    title: str
    source_name: str
    published_at: datetime
    snippet: str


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


def published_at(value: str) -> datetime:
    try:
        published = datetime.fromisoformat(value)
    except ValueError:
        published = parsedate_to_datetime(value)
    if published.utcoffset() is None:
        raise ValueError("Feed publication time has no timezone")
    return published


def plain_text(value: str, limit: int) -> str:
    text = re.sub(r"<[^>]*>", " ", unescape(value))
    return " ".join(text.split())[:limit]


def atom_snippet(entry: ET.Element) -> str:
    for tag in ("summary", "content"):
        element = entry.find(f"{ATOM}{tag}")
        if element is not None:
            snippet = plain_text(" ".join(element.itertext()), 500)
            if snippet:
                return snippet
    return ""


def parse_feed(
    content: bytes, source: FeedSource, response_url: str
) -> list[Candidate]:
    root = ET.fromstring(content)
    if root.tag not in {"rss", f"{ATOM}feed"}:
        raise ValueError("Expected an RSS 2.0 or Atom feed")
    atom = root.tag == f"{ATOM}feed"
    entries = root.findall(f"{ATOM}entry" if atom else "channel/item")
    prefix = ATOM if atom else ""
    base = urljoin(response_url, root.get(XML_BASE, ""))
    candidates = []
    for entry in entries:
        title = plain_text(entry.findtext(f"{prefix}title", ""), 240)
        timestamp = entry.findtext(f"{ATOM}published" if atom else "pubDate", "")
        if atom:
            snippet = atom_snippet(entry)
            link = next(
                (
                    child
                    for child in entry.findall(f"{ATOM}link")
                    if child.get("rel", "alternate") == "alternate"
                    and child.get("href")
                ),
                None,
            )
            if link is None:
                continue
            link_base = urljoin(base, entry.get(XML_BASE, ""))
            link_base = urljoin(link_base, link.get(XML_BASE, ""))
            address = urljoin(link_base, link.get("href", ""))
        else:
            snippet = plain_text(entry.findtext("description", ""), 500)
            link_text = entry.findtext("link", "").strip()
            address = (
                urljoin(urljoin(base, entry.get(XML_BASE, "")), link_text)
                if link_text
                else ""
            )
        if not title or not address or not timestamp.strip():
            continue
        try:
            key = canonical_url(address)
            publication = published_at(timestamp.strip())
        except (OverflowError, ValueError):
            continue
        candidates.append(
            Candidate(address, key, title, source.name, publication, snippet)
        )
    return candidates


def fetch_feed(source: FeedSource) -> list[Candidate]:
    request = Request(
        source.feed_url, headers={"User-Agent": "news-review-pipeline/0.1 (RSS reader)"}
    )
    with urlopen(request, timeout=12) as response:
        if response.headers.get("Content-Encoding", "").lower() == "gzip":
            with gzip.GzipFile(fileobj=response) as decoded:
                content = decoded.read(FEED_LIMIT + 1)
        else:
            content = response.read(FEED_LIMIT + 1)
        if len(content) > FEED_LIMIT:
            raise ValueError("Feed exceeds the 4 MiB limit")
        return parse_feed(content, source, response.url)


def collect_candidates(
    settings: DiscoverySettings, target: date
) -> tuple[list[Candidate], list[str]]:
    candidates: list[Candidate] = []
    failures = []
    with ThreadPoolExecutor(max_workers=min(6, len(settings.sources))) as pool:
        pending = {
            source: pool.submit(fetch_feed, source) for source in settings.sources
        }
        for source, future in pending.items():
            try:
                items = future.result()
            except (
                OSError,
                EOFError,
                HTTPException,
                ET.ParseError,
                ValueError,
            ) as error:
                failures.append(f"{source.name}: {error}")
                continue
            candidates.extend(
                item
                for item in items
                if item.published_at.astimezone(settings.timezone).date() == target
            )

    unique = {}
    for item in sorted(
        candidates, key=lambda candidate: candidate.published_at, reverse=True
    ):
        unique.setdefault(item.canonical_url, item)
    return list(unique.values())[: settings.max_candidates], failures
