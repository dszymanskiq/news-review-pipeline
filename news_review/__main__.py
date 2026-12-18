import argparse
import logging
import sys
from datetime import date, time
from pathlib import Path

from .database import initialize_database
from .discovery import discover_articles
from .mail import deliver_next
from .mail_config import MAIL_DRIVER_ENV, MAIL_DRIVER_NAMES
from .mail_drivers.base import mailbox
from .research import research_next
from .review_server import ReviewServer
from .reviews import DEFAULT_REVIEW_BASE_URL, DEFAULT_REVIEW_HOST, DEFAULT_REVIEW_PORT
from .runner import run_pipeline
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
        return mailbox(value, "Recipient")
    except ValueError as error:
        raise argparse.ArgumentTypeError("Enter one email address") from error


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


def run_command(args: argparse.Namespace) -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        run_pipeline(
            args.database, load_settings(args.config),
            recipient=args.to, review_base_url=args.review_base_url,
            review_address=(args.host, args.port), discover_at=args.discover_at,
            fixed_date=args.date, poll_seconds=args.poll_seconds,
        )
    except KeyboardInterrupt:
        pass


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


def discovery_time(value: str) -> time:
    try:
        parsed = time.fromisoformat(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError("Enter a local time as HH:MM") from error
    if parsed.strftime("%H:%M") != value:
        raise argparse.ArgumentTypeError("Enter a local time as HH:MM")
    return parsed


def discover_command(args: argparse.Namespace) -> None:
    result = discover_articles(
        args.database,
        load_settings(args.config),
        target_date=args.date,
        preview=args.preview,
        on_warning=lambda message: print(message, file=sys.stderr),
    )
    target = result.target_date.isoformat()
    if args.preview:
        for source in result.page_sources:
            print(f"Agent page scan | {source.name} | {source.page_url}")
        for item in result.feed_candidates:
            print(f"{item.source_name} | {item.title} | {item.source_url}")
        print(
            f"{target}: {len(result.page_sources)} pages for the agent, "
            f"{len(result.feed_candidates)} feed candidates"
        )
        return

    if result.page_sources:
        print(
            f"Agent read {result.pages_read} of {len(result.page_sources)} configured pages"
        )
    print(
        f"{target}: {len(result.feed_candidates)} feed candidates, {result.page_matches} page matches, "
        f"{len(result.articles)} selected, {result.inserted} new articles"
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
        epilog=f"{MAIL_DRIVER_ENV} choices are {MAIL_DRIVER_NAMES}. See .env.example for settings.",
    )
    deliver.add_argument("--database", type=Path, default=Path("news.sqlite3"))
    deliver.add_argument("--stage", choices=("detail", "summary"), default="detail")
    deliver.add_argument(
        "--to", type=email_recipient, help="Fallback address for reports without a summary recipient"
    )
    deliver.set_defaults(handler=deliver_command)

    run = commands.add_parser(
        "run", help="Run daily discovery, queue processing, email delivery, and the review server"
    )
    run.add_argument("--config", type=Path, required=True, help="Path to the TOML configuration")
    run.add_argument("--database", type=Path, default=Path("news.sqlite3"))
    run.add_argument("--to", type=email_recipient, required=True)
    run.add_argument("--host", default=DEFAULT_REVIEW_HOST, help="Review server bind address")
    run.add_argument("--port", type=tcp_port, default=DEFAULT_REVIEW_PORT)
    run.add_argument(
        "--discover-at", type=discovery_time, default=time(8),
        help="Daily discovery time in the configured timezone (default: 08:00)",
    )
    run.add_argument(
        "--date", type=date.fromisoformat,
        help="Discover this publication date once instead of running daily discovery",
    )
    run.add_argument("--poll-seconds", type=int, choices=range(1, 3601), metavar="SECONDS", default=15)
    add_review_base_url(run)
    run.set_defaults(handler=run_command)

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
