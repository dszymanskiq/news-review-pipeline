import argparse
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

from .database import initialize_database
from .discovery import save_candidates, select_candidates
from .feeds import collect_candidates
from .settings import load_settings


def init_db_command(args: argparse.Namespace) -> None:
    initialize_database(args.database)
    print(f"SQLite database ready at {args.database}")


def discover_command(args: argparse.Namespace) -> None:
    settings = load_settings(args.config)
    target = args.date or datetime.now(settings.timezone).date() - timedelta(days=1)
    items, failures = collect_candidates(settings, target)
    for failure in failures:
        print(f"Feed failed: {failure}", file=sys.stderr)
    if len(failures) == len(settings.sources):
        raise ValueError("No configured feed could be read")

    if args.preview:
        for item in items:
            print(f"{item.source_name} | {item.title} | {item.source_url}")
        print(f"{len(items)} feed candidates for {target.isoformat()}")
        return

    selected = select_candidates(settings, target, items)
    inserted = save_candidates(args.database, selected) if selected else 0
    print(
        f"{target.isoformat()}: {len(items)} candidates, {len(selected)} selected, {inserted} new articles"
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
        help="Show feed candidates before agent selection",
    )
    discover.set_defaults(handler=discover_command)

    args = parser.parse_args()
    try:
        args.handler(args)
    except (OSError, ValueError) as error:
        parser.exit(1, f"news-review: {error}\n")


if __name__ == "__main__":
    main()
