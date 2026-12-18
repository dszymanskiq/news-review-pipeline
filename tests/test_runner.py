import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import date, datetime, time
from pathlib import Path
from threading import Event
from unittest.mock import patch
from zoneinfo import ZoneInfo

from news_review.database import initialize_database
from news_review.discovery import DiscoveryResult
from news_review.runner import claim_discovery, discovery_date, process_queues, run_discovery
from news_review.settings import load_settings


class RunnerTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.database = Path(directory.name) / "news.sqlite3"
        initialize_database(self.database)
        self.settings = load_settings(Path(__file__).resolve().parents[1] / "news-review.example.toml")
        self.target = date(2026, 12, 17)

    def test_schedule_uses_local_yesterday_and_supports_a_fixed_date(self) -> None:
        now = datetime(2026, 12, 18, 7, 59, tzinfo=ZoneInfo("Europe/Warsaw"))
        self.assertIsNone(discovery_date(now, time(8), None))
        self.assertEqual(discovery_date(now.replace(hour=8), time(8), None), self.target)
        self.assertEqual(discovery_date(now, time(8), date(2026, 2, 1)), date(2026, 2, 1))

    def test_concurrent_discovery_claims_have_one_owner(self) -> None:
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(claim_discovery, self.database, self.target, 60)
            second = pool.submit(claim_discovery, self.database, self.target, 60)
            tokens = (first.result(), second.result())
        self.assertEqual(sum(token is not None for token in tokens), 1)

    def test_discovery_retries_after_a_failure_and_remembers_completion(self) -> None:
        result = DiscoveryResult(self.target, (), ())
        with patch(
            "news_review.runner.discover_articles", side_effect=[ValueError("Feed down"), result]
        ) as discover:
            with self.assertRaisesRegex(ValueError, "Feed down"):
                run_discovery(self.database, self.settings, self.target)
            run_discovery(self.database, self.settings, self.target)
            discover.assert_called_once()

            with closing(sqlite3.connect(self.database)) as connection, connection:
                connection.execute(
                    "UPDATE scheduled_discovery SET available_at = datetime('now', '-1 second')"
                )
            run_discovery(self.database, self.settings, self.target)
            run_discovery(self.database, self.settings, self.target)
            self.assertEqual(discover.call_count, 2)

    def test_one_failed_queue_does_not_block_the_other_stages(self) -> None:
        with (
            patch("news_review.runner.research_next", side_effect=ValueError("Audit unavailable")),
            patch("news_review.runner.summarize_next", return_value=None) as summarize,
            patch("news_review.runner.deliver_next", side_effect=["Sent detail-1", None]) as deliver,
            self.assertLogs("news_review.runner", level="INFO") as logs,
        ):
            worked = process_queues(
                self.database, self.settings, "review@example.com",
                "https://review.example.com", True, Event(),
            )
        self.assertTrue(worked)
        self.assertEqual(deliver.call_count, 2)
        summarize.assert_called_once()
        self.assertTrue(any("research: Audit unavailable" in entry for entry in logs.output))
