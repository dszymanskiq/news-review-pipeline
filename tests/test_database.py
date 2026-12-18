import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

from news_review.database import initialize_database
from news_review.migrations import INITIAL_SCHEMA, MIGRATIONS


class DatabaseTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "news.sqlite3"

    def test_initialization_creates_schema_and_preserves_existing_rows(self) -> None:
        initialize_database(self.path)
        url = "https://example.com/news/article"
        with closing(sqlite3.connect(self.path)) as connection, connection:
            connection.execute(
                "INSERT INTO articles (source_url, canonical_url, title) VALUES (?, ?, ?)",
                (url + "?ref=feed", url, "Example article"),
            )

        initialize_database(self.path)

        with closing(sqlite3.connect(self.path)) as connection:
            self.assertEqual(
                connection.execute("PRAGMA user_version").fetchone(), (len(MIGRATIONS),)
            )
            tables = connection.execute(
                "SELECT name FROM sqlite_schema WHERE type = 'table'"
            )
            self.assertEqual(
                {name for (name,) in tables},
                {
                    "articles",
                    "review_decisions",
                    "research_jobs",
                    "email_outbox",
                    "summary_review_links",
                    "scheduled_discovery",
                },
            )
            self.assertEqual(
                connection.execute(
                    "SELECT canonical_url, status FROM articles"
                ).fetchall(),
                [(url, "pending_summary")],
            )
            with self.assertRaises(sqlite3.IntegrityError):
                connection.execute(
                    "INSERT INTO articles (source_url, canonical_url, title) VALUES (?, ?, ?)",
                    (url + "?ref=other", url, "Duplicate article"),
                )

    def test_concurrent_initialization(self) -> None:
        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(initialize_database, [self.path, self.path]))

        with closing(sqlite3.connect(self.path)) as connection:
            self.assertEqual(
                connection.execute("PRAGMA user_version").fetchone(), (len(MIGRATIONS),)
            )

    def test_upgrades_existing_schema_without_losing_articles(self) -> None:
        url = "https://example.com/news/article"
        with closing(sqlite3.connect(self.path)) as connection, connection:
            for statement in INITIAL_SCHEMA:
                connection.execute(statement)
            connection.execute(
                "INSERT INTO articles (source_url, canonical_url, title) VALUES (?, ?, ?)",
                (url, url, "Existing article"),
            )
            connection.execute("PRAGMA user_version = 1")

        initialize_database(self.path)

        with closing(sqlite3.connect(self.path)) as connection:
            self.assertEqual(
                connection.execute("PRAGMA user_version").fetchone(), (len(MIGRATIONS),)
            )
            self.assertEqual(
                connection.execute(
                    "SELECT title, source_name, published_at FROM articles"
                ).fetchall(),
                [("Existing article", None, None)],
            )

    def test_failed_migration_rolls_back(self) -> None:
        with closing(sqlite3.connect(self.path)) as connection:
            connection.execute("CREATE TABLE research_jobs (note TEXT)")

        with self.assertRaises(sqlite3.OperationalError):
            initialize_database(self.path)

        with closing(sqlite3.connect(self.path)) as connection:
            self.assertEqual(connection.execute("PRAGMA user_version").fetchone(), (0,))
            tables = connection.execute(
                "SELECT name FROM sqlite_schema WHERE type = 'table'"
            )
            self.assertEqual(tables.fetchall(), [("research_jobs",)])

    def test_refuses_a_newer_schema(self) -> None:
        with closing(sqlite3.connect(self.path)) as connection:
            connection.execute("PRAGMA user_version = 9999")

        with self.assertRaisesRegex(ValueError, "requires a newer release"):
            initialize_database(self.path)

        with closing(sqlite3.connect(self.path)) as connection:
            self.assertEqual(
                connection.execute("PRAGMA user_version").fetchone(), (9999,)
            )
