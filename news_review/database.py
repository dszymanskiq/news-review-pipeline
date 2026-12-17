import sqlite3
from contextlib import closing
from pathlib import Path

from .migrations import MIGRATIONS


def initialize_database(path: Path) -> None:
    """Apply pending migrations atomically under SQLite's write lock."""
    with closing(sqlite3.connect(path, isolation_level=None)) as connection:
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("BEGIN IMMEDIATE")
        with connection:
            version = connection.execute("PRAGMA user_version").fetchone()[0]
            if version > len(MIGRATIONS):
                raise ValueError(f"Database schema version {version} requires a newer release")

            for migration in MIGRATIONS[version:]:
                for statement in migration:
                    connection.execute(statement)

            if version < len(MIGRATIONS):
                connection.execute(f"PRAGMA user_version = {len(MIGRATIONS)}")
