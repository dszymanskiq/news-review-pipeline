import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from news_review.database import initialize_database
from news_review.jobs import claim_next_job
from news_review.research import parse_report, research_next, save_report
from news_review.reviews import DEFAULT_REVIEW_BASE_URL, record_summary_decision
from news_review.settings import load_settings
from news_review.summaries import refresh_summary_review_link

ARTICLE = "https://example.com/nova"
SUMMARY = "Example Labs released Nova, a model for on-device speech recognition."
REPORT_JSON = {
    "what_happened": "Example Labs released Nova on December 17.",
    "why_it_matters": "The smaller model could let users transcribe audio offline.",
    "findings": [
        {
            "assessment": "reported",
            "detail": "Example Labs measured half the memory use of its previous model.",
            "source_ids": [1],
        },
        {
            "assessment": "uncertain",
            "detail": "Results on longer recordings are unclear.",
            "source_ids": [1],
        },
    ],
    "open_questions": ["Does accuracy hold on longer recordings?"],
    "sources": [{"title": "Nova release notes", "url": ARTICLE + "#benchmarks"}],
}


class ResearchWorkerTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.database = Path(directory.name) / "news.sqlite3"
        initialize_database(self.database)
        self.settings = load_settings(
            Path(__file__).resolve().parents[1] / "news-review.example.toml"
        )
        self.query(
            """
            INSERT INTO articles (
                source_url, canonical_url, title, source_name, published_at, status, short_summary
            ) VALUES (?, ?, 'Nova launch', 'Example Labs', '2026-12-17', 'awaiting_summary_review', ?)
            """,
            (ARTICLE, ARTICLE, SUMMARY),
        )

    def query(self, statement: str, values: tuple = ()) -> list[tuple]:
        with closing(sqlite3.connect(self.database)) as connection, connection:
            return connection.execute(statement, values).fetchall()

    def mark_interested(self) -> None:
        url = refresh_summary_review_link(self.database, 1, DEFAULT_REVIEW_BASE_URL)
        record_summary_decision(self.database, url.rsplit("/", 1)[1], "accepted")

    def test_only_interested_articles_are_researched_and_saved_once(self) -> None:
        self.query(
            """
            INSERT INTO articles (source_url, canonical_url, title)
            VALUES ('https://example.com/other', 'https://example.com/other', 'Other article')
            """
        )
        self.query("INSERT INTO research_jobs (article_id, kind) VALUES (2, 'summarize')")
        with patch("news_review.research.run_agent", return_value=json.dumps(REPORT_JSON)) as agent:
            self.assertIsNone(research_next(self.database, self.settings))
            self.mark_interested()
            outcome = research_next(self.database, self.settings)
            self.assertIsNone(research_next(self.database, self.settings))

        agent.assert_called_once()
        settings, prompt = agent.call_args.args
        self.assertEqual(settings, self.settings.agent)
        self.assertTrue(agent.call_args.kwargs["browse"])
        self.assertIn(ARTICLE, prompt)
        self.assertIn(SUMMARY, prompt)
        self.assertEqual(outcome.article_id, 1)
        self.assertIn("## Why it matters", outcome.report)
        self.assertIn("Reported claim", outcome.report)
        self.assertIn("Uncertain", outcome.report)
        self.assertIn("## Open questions", outcome.report)
        self.assertIn(ARTICLE + "#benchmarks", outcome.report)
        self.assertEqual(
            self.query("SELECT status, detailed_report FROM articles WHERE id = 1"),
            [("awaiting_detail_review", outcome.report)],
        )
        self.assertEqual(
            self.query("SELECT kind, status FROM research_jobs ORDER BY id"),
            [("summarize", "queued"), ("research", "succeeded")],
        )

    def test_unusable_output_and_agent_failure_leave_research_retryable(self) -> None:
        self.mark_interested()
        for response, error in (
            ("not JSON", "valid research JSON"),
            ('{"insufficient_evidence":true}', "insufficient evidence"),
            (ValueError("The agent timed out"), "timed out"),
        ):
            with self.subTest(error=error):
                mock_args = (
                    {"side_effect": response}
                    if isinstance(response, ValueError)
                    else {"return_value": response}
                )
                with (
                    patch("news_review.research.run_agent", **mock_args),
                    self.assertRaisesRegex(ValueError, error),
                ):
                    research_next(self.database, self.settings)
                self.assertEqual(
                    self.query("SELECT status, claim_token, claim_until FROM research_jobs"),
                    [("queued", None, None)],
                )
                self.assertEqual(
                    self.query("SELECT status, detailed_report FROM articles"),
                    [("pending_research", None)],
                )
        with patch("news_review.research.run_agent", return_value=json.dumps(REPORT_JSON)):
            self.assertIsNotNone(research_next(self.database, self.settings))

    def test_expired_claim_cannot_overwrite_saved_report(self) -> None:
        self.mark_interested()
        stale = claim_next_job(self.database, "research", lease_seconds=0)
        with patch("news_review.research.run_agent", return_value=json.dumps(REPORT_JSON)):
            outcome = research_next(self.database, self.settings)

        with self.assertRaisesRegex(ValueError, "picked up by another worker"):
            save_report(self.database, stale, "Stale result")
        self.assertEqual(
            self.query("SELECT detailed_report FROM articles"), [(outcome.report,)]
        )

    def test_report_and_job_completion_are_atomic(self) -> None:
        self.mark_interested()
        self.query(
            """
            CREATE TRIGGER reject_report BEFORE UPDATE OF detailed_report ON articles
            BEGIN SELECT RAISE(ABORT, 'report unavailable'); END
            """
        )
        with (
            patch("news_review.research.run_agent", return_value=json.dumps(REPORT_JSON)),
            self.assertRaisesRegex(sqlite3.IntegrityError, "report unavailable"),
        ):
            research_next(self.database, self.settings)
        self.assertEqual(self.query("SELECT status FROM research_jobs"), [("queued",)])
        self.assertEqual(
            self.query("SELECT status, detailed_report FROM articles"),
            [("pending_research", None)],
        )

    def test_report_requires_valid_source_links_and_references(self) -> None:
        findings = [dict(REPORT_JSON["findings"][0], source_ids=[2])]
        with self.assertRaisesRegex(ValueError, "invalid source references"):
            parse_report(json.dumps(dict(REPORT_JSON, findings=findings)))
        sources = [{"title": "Unusable URL", "url": "file:///tmp/notes"}]
        with self.assertRaisesRegex(ValueError, "valid HTTP URL"):
            parse_report(json.dumps(dict(REPORT_JSON, sources=sources)))
