import argparse
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

from .database import initialize_database
from .discovery import collect_page_articles, save_candidates, select_candidates
from .feeds import collect_candidates
from .settings import PageSource, load_settings


def init_db_command(args: argparse.Namespace) -> None:
    initialize_database(args.database)
    print(f"SQLite database ready at {args.database}")


def discover_command(args: argparse.Namespace) -> None:
    settings = load_settings(args.config)
    target = args.date or datetime.now(settings.timezone).date() - timedelta(days=1)
    page_sources = [
        source for source in settings.sources if isinstance(source, PageSource)
    ]
    items, feed_failures = collect_candidates(settings, target)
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

    page_articles, page_failures = collect_page_articles(settings, target)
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

    args = parser.parse_args()
    try:
        args.handler(args)
    except (OSError, ValueError) as error:
        parser.exit(1, f"news-review: {error}\n")


if __name__ == "__main__":
    main()
