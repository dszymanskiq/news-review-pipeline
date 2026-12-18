import json
import os
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from threading import Event
from unittest.mock import patch

from news_review.discovery import save_candidates
from news_review.feeds import Candidate
from news_review.reviews import get_summary_review
from news_review.settings import load_settings
from news_review.summaries import (
    SUMMARY_MAX_CHARS_ENV,
    claim_next_summary,
    parse_summary,
    summarize_next,
)

SUMMARY = "Example Labs released a smaller AI model. It runs locally on laptops."
MATCH = json.dumps({"match": True, "summary": SUMMARY})
RECIPIENT = "review@example.com"


class SummaryTests(unittest.TestCase):
    def setUp(self) -> None:
        environment = patch.dict(os.environ, {SUMMARY_MAX_CHARS_ENV: "320"})
        environment.start()
        self.addCleanup(environment.stop)
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.database = Path(directory.name) / "news.sqlite3"
        self.settings = load_settings(
            Path(__file__).resolve().parents[1] / "news-review.example.toml"
        )
        self.candidate = Candidate(
            "https://example.com/nova",
            "https://example.com/nova",
            "Example Labs releases Nova",
            "Example Labs",
            datetime(2026, 12, 17, tzinfo=UTC),
            "Example Labs released Nova, a smaller AI model that can run on a laptop. "
            "The company published benchmark results comparing it with the previous version.",
        )
        save_candidates(self.database, [self.candidate])

    def test_saves_one_compact_preview_and_reuses_the_feed_excerpt(self) -> None:
        with patch("news_review.summaries.run_agent", return_value=MATCH) as agent:
            outcome = summarize_next(self.database, self.settings, RECIPIENT)
            self.assertIsNone(summarize_next(self.database, self.settings, RECIPIENT))

        agent.assert_called_once()
        prompt = agent.call_args.args[1]
        self.assertIn(self.candidate.snippet, prompt)
        self.assertNotIn(self.candidate.source_url, prompt)
        self.assertIn("at most 320 characters", prompt)
        self.assertIn("a benchmark with its comparator", prompt)
        self.assertTrue(agent.call_args.kwargs["compact"])
        self.assertFalse(agent.call_args.kwargs["browse"])
        preview, actions = outcome.email.body.rsplit("\n\n", 1)
        self.assertEqual(preview, f"{SUMMARY}\n\n{self.candidate.source_url}")
        interested, not_interested = actions.splitlines()
        base_link = interested.removeprefix("Interested: ").removesuffix("/interested")
        self.assertEqual(
            not_interested, f"Not interested: {base_link}/not-interested"
        )
        self.assertRegex(
            interested, r"^Interested: http://127\.0\.0\.1:8765/review/[\w-]{43}/interested$"
        )
        token = base_link.rsplit("/", 1)[1]
        self.assertEqual(get_summary_review(self.database, token).summary, SUMMARY)
        self.assertIn(f"To: {RECIPIENT}", outcome.email.preview())
        with closing(sqlite3.connect(self.database)) as connection:
            self.assertEqual(
                connection.execute(
                    "SELECT short_summary, classification, status FROM articles"
                ).fetchall(),
                [(SUMMARY, "technology", "awaiting_summary_review")],
            )
            self.assertEqual(
                connection.execute(
                    "SELECT stage, driver, recipient, status, text_body FROM email_outbox"
                ).fetchall(),
                [("summary", "console", RECIPIENT, "queued", outcome.email.body)],
            )
            self.assertEqual(
                connection.execute("SELECT status FROM research_jobs").fetchall(),
                [("succeeded",)],
            )

    def test_excluded_article_creates_no_review_email(self) -> None:
        with patch("news_review.summaries.run_agent", return_value='{"match":false}'):
            outcome = summarize_next(self.database, self.settings, RECIPIENT)

        self.assertIsNone(outcome.email)
        with closing(sqlite3.connect(self.database)) as connection:
            self.assertEqual(
                connection.execute(
                    "SELECT status, classification FROM articles"
                ).fetchall(),
                [("filtered_out", "rejected")],
            )
            self.assertEqual(
                connection.execute("SELECT COUNT(*) FROM email_outbox").fetchone(), (0,)
            )
            self.assertEqual(
                connection.execute("SELECT COUNT(*) FROM summary_review_links").fetchone(), (0,)
            )

    def test_invalid_response_leaves_job_retryable_without_delivering_mail(
        self,
    ) -> None:
        with (
            patch(
                "news_review.summaries.run_agent",
                return_value='{"match":true,"summary":[]}',
            ) as agent,
            self.assertRaisesRegex(ValueError, "invalid summary"),
        ):
            summarize_next(self.database, self.settings, RECIPIENT)

        agent.assert_called_once()
        with closing(sqlite3.connect(self.database)) as connection:
            self.assertEqual(
                connection.execute(
                    "SELECT status, claim_token, claim_until FROM research_jobs"
                ).fetchall(),
                [("queued", None, None)],
            )
            self.assertEqual(
                connection.execute(
                    "SELECT status, short_summary FROM articles"
                ).fetchall(),
                [("pending_summary", None)],
            )
            self.assertEqual(
                connection.execute("SELECT COUNT(*) FROM email_outbox").fetchone(), (0,)
            )

        with patch("news_review.summaries.run_agent", return_value=MATCH):
            self.assertIsNotNone(
                summarize_next(self.database, self.settings, RECIPIENT).email
            )

    def test_inconclusive_excerpt_opens_the_original_on_a_later_run(self) -> None:
        with patch(
            "news_review.summaries.run_agent", side_effect=['{"match":null}', MATCH]
        ) as agent:
            with self.assertRaisesRegex(ValueError, "next run will read the original"):
                summarize_next(self.database, self.settings, RECIPIENT)
            agent.assert_called_once()

            outcome = summarize_next(self.database, self.settings, RECIPIENT)

        self.assertIsNotNone(outcome.email)
        first, second = agent.call_args_list
        self.assertFalse(first.kwargs["browse"])
        self.assertTrue(second.kwargs["browse"])
        self.assertIn(self.candidate.source_url, second.args[1])

    def test_uses_the_environment_cap_in_the_prompt_and_the_validator(self) -> None:
        example = Path(__file__).resolve().parents[1] / "news-review.example.toml"
        config = self.database.with_name("news-review.toml")
        config.write_text(
            example.read_text(encoding="utf-8").replace(
                "[prompts]",
                '[prompts]\nsummary = """\nDescribe the practical impact.\nUse one supported detail.\n"""',
                1,
            ),
            encoding="utf-8",
        )
        settings = load_settings(config)
        with (
            patch.dict(os.environ, {SUMMARY_MAX_CHARS_ENV: "60"}),
            patch("news_review.summaries.run_agent", return_value=MATCH) as agent,
            self.assertRaisesRegex(ValueError, "exceeded 60 characters"),
        ):
            summarize_next(self.database, settings, RECIPIENT)

        prompt = agent.call_args.args[1]
        self.assertTrue(prompt.startswith("Describe the practical impact.\nUse one supported detail."))
        self.assertIn('{"match":true,"summary":', prompt)
        self.assertIn("at most 60 characters", prompt)
        with closing(sqlite3.connect(self.database)) as connection:
            self.assertEqual(
                connection.execute("SELECT status FROM research_jobs").fetchall(),
                [("queued",)],
            )
            self.assertEqual(
                connection.execute("SELECT COUNT(*) FROM email_outbox").fetchone(), (0,)
            )

    def test_accepts_more_than_35_words_when_the_text_fits_the_character_cap(
        self,
    ) -> None:
        summary = (
            "Nova is an open model for fast speech to text on a laptop. The team says it can run on a "
            "small GPU with half the RAM of the last model and gets the same score on its main test."
        )
        self.assertGreater(len(summary.split()), 35)
        answer = json.dumps({"match": True, "summary": summary})

        self.assertEqual(parse_summary(answer, len(summary)), summary)
        with self.assertRaisesRegex(
            ValueError, f"exceeded {len(summary) - 1} characters"
        ):
            parse_summary(answer, len(summary) - 1)

    def test_invalid_environment_cap_fails_before_invoking_the_agent(self) -> None:
        for value in ("0", "-1", "invalid"):
            with (
                self.subTest(value=value),
                patch.dict(os.environ, {SUMMARY_MAX_CHARS_ENV: value}),
                patch("news_review.summaries.run_agent") as agent,
                self.assertRaisesRegex(
                    ValueError, f"{SUMMARY_MAX_CHARS_ENV} must be a positive integer"
                ),
            ):
                summarize_next(self.database, self.settings, RECIPIENT)
            agent.assert_not_called()

    def test_two_workers_do_not_run_the_same_summary_job(self) -> None:
        started, finish = Event(), Event()

        def run(*_args, **_kwargs):
            started.set()
            if not finish.wait(5):
                raise TimeoutError("Summary worker did not resume")
            return MATCH

        with (
            patch("news_review.summaries.run_agent", side_effect=run) as agent,
            ThreadPoolExecutor(max_workers=2) as pool,
        ):
            future = pool.submit(
                summarize_next, self.database, self.settings, RECIPIENT
            )
            try:
                self.assertTrue(started.wait(5))
                self.assertIsNone(
                    summarize_next(self.database, self.settings, RECIPIENT)
                )
            finally:
                finish.set()
            self.assertIsNotNone(future.result(timeout=5).email)

        agent.assert_called_once()

    def test_expired_claim_is_recovered(self) -> None:
        self.assertIsNotNone(claim_next_summary(self.database, lease_seconds=0))
        with patch("news_review.summaries.run_agent", return_value=MATCH):
            outcome = summarize_next(self.database, self.settings, RECIPIENT)
        self.assertIsNotNone(outcome.email)
