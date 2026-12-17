import re
import tomllib
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .agents import AGENT_COMMANDS, AgentSettings


@dataclass(frozen=True)
class FeedSource:
    name: str
    feed_url: str


@dataclass(frozen=True)
class PageSource:
    name: str
    page_url: str
    article_domains: tuple[str, ...] = ()

    @property
    def publisher_domains(self) -> tuple[str, ...]:
        listing_domain = (urlsplit(self.page_url).hostname or "").removeprefix("www.")
        return (listing_domain, *self.article_domains)


@dataclass(frozen=True)
class DiscoverySettings:
    agent: AgentSettings
    timezone: ZoneInfo
    max_candidates: int
    interesting: tuple[str, ...]
    required: tuple[str, ...]
    not_interesting: tuple[str, ...]
    sources: tuple[FeedSource | PageSource, ...]


def text_list(value: object, key: str) -> tuple[str, ...]:
    if not isinstance(value, list) or not all(
        isinstance(item, str) and item.strip() for item in value
    ):
        raise ValueError(f"{key} must be a list of non-empty strings")
    return tuple(value)


def load_settings(path: Path) -> DiscoverySettings:
    with path.open("rb") as file:
        data = tomllib.load(file)

    try:
        agent = data["agent"]
        driver = agent["driver"]
        command = agent.get("command", [])
        if not isinstance(command, list) or not all(
            isinstance(part, str) for part in command
        ):
            raise ValueError("agent.command must be a list of strings")
        timeout = agent.get("timeout_seconds", 120)
        if driver not in (*AGENT_COMMANDS, "command"):
            raise ValueError(f"Unknown agent driver: {driver!r}")
        if driver == "command" and not command:
            raise ValueError("agent.command is required for the command driver")
        if command and (
            not command[0].strip() or command[0] in ("{prompt}", "{response_file}")
        ):
            raise ValueError("agent.command must start with an executable")
        if type(timeout) is not int or timeout < 1:
            raise ValueError("agent.timeout_seconds must be a positive integer")

        discovery = data["discovery"]
        timezone = ZoneInfo(discovery["timezone"])
        limit = discovery.get("max_candidates", 30)
        if type(limit) is not int or not 1 <= limit <= 60:
            raise ValueError("discovery.max_candidates must be an integer from 1 to 60")

        relevance = data["relevance"]
        interesting = text_list(relevance["interesting"], "relevance.interesting")
        if not interesting:
            raise ValueError("relevance.interesting must contain at least one topic")
        required = text_list(relevance["required"], "relevance.required")
        excluded = text_list(relevance["not_interesting"], "relevance.not_interesting")

        sources: list[FeedSource | PageSource] = []
        names = set()
        for source in data["sources"]:
            name = source["name"]
            has_page = "page_url" in source
            if has_page == ("feed_url" in source):
                raise ValueError(f"{name}: specify one page_url or feed_url")
            address = source["page_url" if has_page else "feed_url"]
            enabled = source.get("enabled", True)
            if not isinstance(name, str) or not name.strip() or name in names:
                raise ValueError("Source names must be non-empty and unique")
            url = urlsplit(address)
            if (
                url.scheme not in {"http", "https"}
                or not url.hostname
                or url.username is not None
            ):
                raise ValueError(f"Invalid HTTP source URL for {name}")
            if type(enabled) is not bool:
                raise ValueError(f"{name}: enabled must be true or false")
            domains = text_list(
                source.get("article_domains", []), f"{name}.article_domains"
            )
            if domains and (
                not has_page
                or any(
                    not re.fullmatch(r"[a-zA-Z0-9.-]+", domain) for domain in domains
                )
            ):
                raise ValueError(
                    f"{name}: article_domains must be hostnames for a page source"
                )
            names.add(name)
            if enabled:
                sources.append(
                    PageSource(
                        name,
                        address,
                        tuple(
                            domain.lower().removeprefix("www.") for domain in domains
                        ),
                    )
                    if has_page
                    else FeedSource(name, address)
                )
    except (AttributeError, KeyError, TypeError, ZoneInfoNotFoundError) as error:
        raise ValueError(f"Invalid discovery configuration: {error}") from error

    if not sources:
        raise ValueError("Enable at least one news source")
    return DiscoverySettings(
        agent=AgentSettings(driver, tuple(command), timeout),
        timezone=timezone,
        max_candidates=limit,
        interesting=interesting,
        required=required,
        not_interesting=excluded,
        sources=tuple(sources),
    )
