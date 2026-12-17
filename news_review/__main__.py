import argparse
from pathlib import Path

from .database import initialize_database


def main() -> None:
    parser = argparse.ArgumentParser(prog="news-review")
    commands = parser.add_subparsers(required=True)
    init_db = commands.add_parser("init-db", help="Create or migrate a SQLite database")
    init_db.add_argument("--database", type=Path, required=True, help="Path to the SQLite file")
    args = parser.parse_args()

    initialize_database(args.database)
    print(f"SQLite database ready at {args.database}")


if __name__ == "__main__":
    main()
