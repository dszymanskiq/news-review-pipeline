import gzip
import re
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date, datetime
from email.utils import parsedate_to_datetime
from html import unescape
from html.parser import HTMLParser
from http.client import HTTPException
from urllib.parse import urljoin, urlsplit
from urllib.request import (
    HTTPRedirectHandler,
    OpenerDirector,
    Request,
    build_opener,
    urlopen,
)

from .articles import Article, canonical_url
from .settings import DiscoverySettings, FeedSource, PageSource

ATOM = "{http://www.w3.org/2005/Atom}"
RSS_CONTENT = "{http://purl.org/rss/1.0/modules/content/}encoded"
XML_BASE = "{http://www.w3.org/XML/1998/namespace}base"
FEED_LIMIT = 4 * 1024 * 1024
HTML_HEAD_LIMIT = 256 * 1024
FEED_TYPES = {"application/rss+xml", "application/atom+xml"}
READ_ERRORS = (OSError, EOFError, HTTPException, ET.ParseError, ValueError)


@dataclass(frozen=True)
class Candidate(Article):
    published_at: datetime
    snippet: str


class FeedLinks(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.in_head = True
        self.base = ""
        self.links: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "body":
            self.in_head = False
        if not self.in_head:
            return
        fields = dict(attrs)
        href = fields.get("href")
        if tag == "base" and href and not self.base:
            self.base = href
        if tag == "link" and href:
            rel = (fields.get("rel") or "").lower().split()
            mime = (fields.get("type") or "").partition(";")[0].strip().lower()
            if "alternate" in rel and mime in FEED_TYPES:
                self.links.append(href)

    def handle_endtag(self, tag: str) -> None:
        if tag == "head":
            self.in_head = False


def publisher_url(address: str, domains: tuple[str, ...]) -> bool:
    try:
        canonical = canonical_url(address)
    except ValueError:
        return False
    host = (urlsplit(canonical).hostname or "").removeprefix("www.")
    return any(host == domain or host.endswith(f".{domain}") for domain in domains)


class PublisherRedirects(HTTPRedirectHandler):
    def __init__(self, domains: tuple[str, ...]) -> None:
        self.domains = domains

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not publisher_url(newurl, self.domains):
            return None
        return super().redirect_request(req, fp, code, msg, headers, newurl)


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


def entry_snippet(entry: ET.Element, *tags: str) -> str:
    for tag in tags:
        element = entry.find(tag)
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
            snippet = entry_snippet(entry, f"{ATOM}summary", f"{ATOM}content")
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
            snippet = entry_snippet(entry, "description", RSS_CONTENT)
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


def request_url(address: str) -> Request:
    return Request(
        address, headers={"User-Agent": "news-review-pipeline/0.1 (RSS reader)"}
    )


def read_content(response, limit: int) -> bytes:
    if response.headers.get("Content-Encoding", "").lower() == "gzip":
        with gzip.GzipFile(fileobj=response) as decoded:
            return decoded.read(limit)
    return response.read(limit)


def read_feed(response, source: FeedSource) -> list[Candidate]:
    content = read_content(response, FEED_LIMIT + 1)
    if len(content) > FEED_LIMIT:
        raise ValueError("Feed exceeds the 4 MiB limit")
    return parse_feed(content, source, response.url)


def fetch_feed(
    source: FeedSource, opener: OpenerDirector | None = None
) -> list[Candidate]:
    open_url = opener.open if opener is not None else urlopen
    with open_url(request_url(source.feed_url), timeout=12) as response:
        return read_feed(response, source)


def discover_page_feed(source: PageSource) -> list[Candidate] | None:
    with urlopen(request_url(source.page_url), timeout=12) as response:
        address = response.url
        mime = (
            response.headers.get("Content-Type", "").partition(";")[0].strip().lower()
        )
        if mime in FEED_TYPES | {"application/xml", "text/xml"}:
            return read_feed(response, FeedSource(source.name, address)) or None
        document = read_content(response, HTML_HEAD_LIMIT).decode(
            "utf-8", errors="replace"
        )

    links = FeedLinks()
    links.feed(document)
    final_host = (urlsplit(address).hostname or "").removeprefix("www.")
    domains = (*source.publisher_domains, final_host)
    try:
        base = urljoin(address, links.base)
    except ValueError:
        base = address
    allowed = []
    for href in links.links:
        try:
            link = urljoin(base, href)
        except ValueError:
            continue
        if publisher_url(link, domains):
            allowed.append(link)
    opener = build_opener(PublisherRedirects(domains))
    for link in list(dict.fromkeys(allowed))[:4]:
        try:
            items = fetch_feed(FeedSource(source.name, link), opener)
        except READ_ERRORS:
            continue
        if items:
            return items
    return None


def fetch_source_feed(source: FeedSource | PageSource) -> list[Candidate] | None:
    if isinstance(source, FeedSource):
        return fetch_feed(source)
    if source.feed_url is not None:
        try:
            items = fetch_feed(FeedSource(source.name, source.feed_url))
        except READ_ERRORS:
            pass
        else:
            if items:
                return items
    return discover_page_feed(source)


def collect_candidates(
    settings: DiscoverySettings, target: date
) -> tuple[list[Candidate], list[PageSource], list[str]]:
    candidates: list[Candidate] = []
    pages = []
    failures = []
    with ThreadPoolExecutor(max_workers=min(6, len(settings.sources))) as pool:
        pending = {
            source: pool.submit(fetch_source_feed, source)
            for source in settings.sources
        }
        for source, future in pending.items():
            try:
                items = future.result()
            except READ_ERRORS as error:
                if isinstance(source, FeedSource):
                    failures.append(f"{source.name}: {error}")
                items = None
            if items is None:
                if isinstance(source, PageSource):
                    pages.append(source)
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
    return list(unique.values())[: settings.max_candidates], pages, failures
