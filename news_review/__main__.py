import argparse
import sys
from datetime import date, datetime, timedelta
from email.errors import HeaderParseError
from email.headerregistry import Address
from pathlib import Path

from .database import initialize_database
from .discovery import collect_page_articles, save_candidates, select_candidates
from .feeds import collect_candidates
from .mail import MAIL_DRIVER_ENV, deliver_next
from .research import research_next
from .review_server import ReviewServer
from .reviews import DEFAULT_REVIEW_BASE_URL, DEFAULT_REVIEW_HOST, DEFAULT_REVIEW_PORT
from .settings import load_settings
from .summaries import (
    DEFAULT_SUMMARY_MAX_CHARS,
    SUMMARY_MAX_CHARS_ENV,
    refresh_summary_review_link,
    summarize_next,
)


def init_db_command(args: argparse.Namespace) -> None:
    initialize_database(args.database)
    print(f"SQLite database ready at {args.database}")


def email_recipient(value: str) -> str:
    try:
        address = Address(addr_spec=value)
    except (ValueError, HeaderParseError) as error:
        raise argparse.ArgumentTypeError("Enter one email address") from error
    if not address.domain or not address.username:
        raise argparse.ArgumentTypeError("Enter one email address")
    return address.addr_spec


def summarize_command(args: argparse.Namespace) -> None:
    result = summarize_next(
        args.database, load_settings(args.config), args.to, review_base_url=args.review_base_url
    )
    if result is None:
        print("No summary jobs are ready")
    elif result.email is None:
        print(f"Article {result.article_id} filtered out")
    else:
        print(result.email.preview())


def research_command(args: argparse.Namespace) -> None:
    result = research_next(args.database, load_settings(args.config))
    if result is None:
        print("No research jobs are ready")
    else:
        print(f"Saved research for article {result.article_id}\n\n{result.report}")


def deliver_command(args: argparse.Namespace) -> None:
    result = deliver_next(args.database, args.stage, args.to)
    print(result if result is not None else f"No {args.stage} emails are ready")


def serve_reviews_command(args: argparse.Namespace) -> None:
    initialize_database(args.database)
    with ReviewServer((args.host, args.port), args.database) as server:
        print(f"Review server listening on {args.host}:{server.server_port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


def review_link_command(args: argparse.Namespace) -> None:
    print(refresh_summary_review_link(args.database, args.article_id, args.review_base_url))


def add_review_base_url(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--review-base-url",
        default=DEFAULT_REVIEW_BASE_URL,
        help=f"Origin for review links (default: {DEFAULT_REVIEW_BASE_URL})",
    )


def tcp_port(value: str) -> int:
    try:
        port = int(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError("Enter a port from 1 to 65535") from error
    if not 1 <= port <= 65535:
        raise argparse.ArgumentTypeError("Enter a port from 1 to 65535")
    return port


def discover_command(args: argparse.Namespace) -> None:
    settings = load_settings(args.config)
    target = args.date or datetime.now(settings.timezone).date() - timedelta(days=1)
    items, page_sources, feed_failures = collect_candidates(settings, target)
    for failure in feed_failures:
        print(f"Feed failed: {failure}", file=sys.stderr)

    if args.preview:
        for source in page_sources:
            print(f"Agent page scan | {source.name} | {source.page_url}")
        for item in items:
            print(f"{item.source_name} | {item.title} | {item.source_url}")
        if len(feed_failures) == len(settings.sources):
            raise ValueError("No configured feed could be read")
        print(
            f"{target.isoformat()}: {len(page_sources)} pages for the agent, {len(items)} feed candidates"
        )
        return

    page_articles, page_failures = collect_page_articles(settings, target, page_sources)
    for failure in page_failures:
        print(f"Page scan failed: {failure}", file=sys.stderr)
    if len(feed_failures) + len(page_failures) == len(settings.sources):
        raise ValueError("No configured news source could be read")

    try:
        feed_articles = select_candidates(settings, target, items)
    except ValueError as error:
        if len(page_failures) == len(page_sources):
            raise
        print(f"Feed selection failed: {error}", file=sys.stderr)
        feed_articles = []
    unique = {}
    for article in [*page_articles, *feed_articles]:
        unique.setdefault(article.canonical_url, article)
    selected = list(unique.values())[: settings.max_candidates]
    inserted = save_candidates(args.database, selected) if selected else 0
    if page_sources:
        print(
            f"Agent read {len(page_sources) - len(page_failures)} of {len(page_sources)} configured pages"
        )
    print(
        f"{target.isoformat()}: {len(items)} feed candidates, {len(page_articles)} page matches, "
        f"{len(selected)} selected, {inserted} new articles"
    )


def main() -> None:
    parser = argparse.ArgumentParser(prog="news-review")
    commands = parser.add_subparsers(required=True)

    init_db = commands.add_parser("init-db", help="Create or migrate a SQLite database")
    init_db.add_argument(
        "--database", type=Path, required=True, help="Path to the SQLite file"
    )
    init_db.set_defaults(handler=init_db_command)

    discover = commands.add_parser(
        "discover", help="Find relevant news and queue summaries"
    )
    discover.add_argument(
        "--config", type=Path, required=True, help="Path to the TOML configuration"
    )
    discover.add_argument("--database", type=Path, default=Path("news.sqlite3"))
    discover.add_argument(
        "--date", type=date.fromisoformat, help="Publication date (default: yesterday)"
    )
    discover.add_argument(
        "--preview",
        action="store_true",
        help="Show pages to scan and feed candidates without invoking the agent",
    )
    discover.set_defaults(handler=discover_command)

    summarize = commands.add_parser(
        "summarize",
        help="Summarize one queued article and preview its review email",
        epilog=f"Set {SUMMARY_MAX_CHARS_ENV} to change the {DEFAULT_SUMMARY_MAX_CHARS}-character preview cap.",
    )
    summarize.add_argument(
        "--config", type=Path, required=True, help="Path to the TOML configuration"
    )
    summarize.add_argument("--database", type=Path, default=Path("news.sqlite3"))
    summarize.add_argument(
        "--to",
        type=email_recipient,
        required=True,
        help="Recipient shown in the console preview",
    )
    add_review_base_url(summarize)
    summarize.set_defaults(handler=summarize_command)

    research = commands.add_parser(
        "research", help="Research and fact-check one Interested story"
    )
    research.add_argument(
        "--config", type=Path, required=True, help="Path to the TOML configuration"
    )
    research.add_argument("--database", type=Path, default=Path("news.sqlite3"))
    research.set_defaults(handler=research_command)

    deliver = commands.add_parser(
        "deliver",
        help="Preview or deliver one queued email",
        epilog=f"Set {MAIL_DRIVER_ENV}=n8n to send through the configured n8n webhook.",
    )
    deliver.add_argument("--database", type=Path, default=Path("news.sqlite3"))
    deliver.add_argument("--stage", choices=("detail", "summary"), default="detail")
    deliver.add_argument(
        "--to", type=email_recipient, help="Fallback address for reports without a summary recipient"
    )
    deliver.set_defaults(handler=deliver_command)

    serve_reviews = commands.add_parser(
        "serve-reviews", help="Serve Interested and Not interested links for short summaries"
    )
    serve_reviews.add_argument("--database", type=Path, default=Path("news.sqlite3"))
    serve_reviews.add_argument("--host", default=DEFAULT_REVIEW_HOST, help="Bind address")
    serve_reviews.add_argument("--port", type=tcp_port, default=DEFAULT_REVIEW_PORT)
    serve_reviews.set_defaults(handler=serve_reviews_command)

    review_link = commands.add_parser(
        "review-link", help="Issue a new link for a short summary awaiting a decision"
    )
    review_link.add_argument("--database", type=Path, default=Path("news.sqlite3"))
    review_link.add_argument("--article-id", type=int, required=True)
    add_review_base_url(review_link)
    review_link.set_defaults(handler=review_link_command)

    args = parser.parse_args()
    try:
        args.handler(args)
    except (OSError, ValueError) as error:
        parser.exit(1, f"news-review: {error}\n")


if __name__ == "__main__":
    main()
