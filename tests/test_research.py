import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from news_review.database import initialize_database
from news_review.fact_check import apply_fact_check, fact_check_prompt
from news_review.jobs import claim_next_job
from news_review.mail_drivers.base import email_html
from news_review.migrations import MIGRATIONS, RESEARCH_FACT_CHECK
from news_review.research import parse_report, research_next, save_draft, save_report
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
RESEARCH_ANSWER = json.dumps(REPORT_JSON)
AUDIT_ANSWER = '{"sources_read":[1],"sources_unavailable":[],"issues":[]}'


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
        instructions = replace(
            self.settings.prompts,
            research="Explain the impact on offline transcription workflows.",
            fact_check="Pay particular attention to memory requirements.",
        )
        configured = replace(self.settings, prompts=instructions)
        self.query(
            """
            INSERT INTO articles (source_url, canonical_url, title)
            VALUES ('https://example.com/other', 'https://example.com/other', 'Other article')
            """
        )
        self.query("INSERT INTO research_jobs (article_id, kind) VALUES (2, 'summarize')")
        self.query(
            """
            INSERT INTO email_outbox
                (delivery_id, article_id, stage, recipient, subject, text_body, driver)
            VALUES ('summary-1', 1, 'summary', 'review@example.com', 'Nova', 'Summary', 'console')
            """
        )
        with patch(
            "news_review.research.run_agent", side_effect=[RESEARCH_ANSWER, AUDIT_ANSWER]
        ) as agent:
            self.assertIsNone(research_next(self.database, self.settings))
            self.mark_interested()
            outcome = research_next(self.database, configured)
            self.assertIsNone(research_next(self.database, self.settings))

        self.assertEqual(agent.call_count, 2)
        first_call, audit_call = agent.call_args_list
        settings, prompt = first_call.args
        self.assertEqual(settings, self.settings.agent)
        self.assertTrue(first_call.kwargs["browse"])
        self.assertTrue(audit_call.kwargs["browse"])
        self.assertTrue(prompt.startswith(instructions.research))
        self.assertIn(ARTICLE, prompt)
        self.assertIn(SUMMARY, prompt)
        self.assertEqual(audit_call.args[0], settings)
        audit_prompt = audit_call.args[1]
        self.assertTrue(audit_prompt.startswith(instructions.fact_check))
        self.assertIn(ARTICLE + "#benchmarks", audit_prompt)
        self.assertIn("Open at most 3", audit_prompt)
        self.assertIn("Do not issue search queries", audit_prompt)
        self.assertEqual(outcome.article_id, 1)
        self.assertTrue(outcome.report.startswith("## Fact-check report"))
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
        self.assertEqual(
            self.query(
                "SELECT delivery_id, recipient, text_body, status FROM email_outbox WHERE stage = 'detail'"
            ),
            [("detail-1", "review@example.com", outcome.report, "queued")],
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
        with patch(
            "news_review.research.run_agent", side_effect=[RESEARCH_ANSWER, AUDIT_ANSWER]
        ):
            self.assertIsNotNone(research_next(self.database, self.settings))

    def test_unavailable_audit_retries_the_saved_draft_without_researching_again(self) -> None:
        self.mark_interested()
        unavailable = '{"sources_read":[],"sources_unavailable":[1],"issues":[]}'
        with (
            patch("news_review.research.run_agent", side_effect=[RESEARCH_ANSWER, unavailable]),
            self.assertRaisesRegex(ValueError, "No cited source could be read"),
        ):
            research_next(self.database, self.settings)

        draft = parse_report(RESEARCH_ANSWER)
        self.assertEqual(
            self.query("SELECT status, research_draft, detailed_report FROM articles"),
            [("pending_research", draft, None)],
        )
        self.assertEqual(self.query("SELECT status FROM research_jobs"), [("queued",)])
        with patch("news_review.research.run_agent", return_value=AUDIT_ANSWER) as agent:
            outcome = research_next(self.database, self.settings)
        agent.assert_called_once()
        self.assertIn("Audit this English research draft", agent.call_args.args[1])
        self.assertTrue(outcome.report.endswith(draft))

    def test_expired_claim_cannot_overwrite_saved_report(self) -> None:
        self.mark_interested()
        stale = claim_next_job(self.database, "research", lease_seconds=0)
        with patch(
            "news_review.research.run_agent", side_effect=[RESEARCH_ANSWER, AUDIT_ANSWER]
        ):
            outcome = research_next(self.database, self.settings)

        with self.assertRaisesRegex(ValueError, "picked up by another worker"):
            save_report(self.database, stale, "Stale result")
        with self.assertRaisesRegex(ValueError, "no longer claimed"):
            save_draft(self.database, stale, "Stale draft")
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
            patch(
                "news_review.research.run_agent", side_effect=[RESEARCH_ANSWER, AUDIT_ANSWER]
            ),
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

    def test_detailed_sections_keep_citations_through_audit_and_email(self) -> None:
        finding = {
            "assessment": "reported",
            "detail": "Nova can run on a device with 2 GB of RAM.",
            "source_ids": [1],
        }
        sections = [{"title": "Deployment trade-offs", "findings": [finding]}]
        response = dict(REPORT_JSON, sections=sections)
        draft = parse_report(json.dumps(response))
        audit = {
            "sources_read": [1],
            "sources_unavailable": [],
            "issues": [
                {
                    "kind": "error",
                    "claim": "2 GB of RAM",
                    "reason": "The release notes give a higher requirement.",
                    "replacement": "4 GB of RAM",
                    "source_ids": [1],
                },
            ],
        }
        body = email_html(apply_fact_check(draft, json.dumps(audit)))
        self.assertIn("<h2>Deployment trade-offs</h2>", body)
        self.assertIn("Nova can run on a device with 4 GB of RAM. [1]", body)
        self.assertIn(f'href="{ARTICLE}#benchmarks"', body)

        finding["source_ids"] = [2]
        with self.assertRaisesRegex(ValueError, "invalid source references"):
            parse_report(json.dumps(response))

    def test_migration_queues_previous_unreviewed_report_for_audit(self) -> None:
        self.database = self.database.with_name("previous.sqlite3")
        draft = parse_report(RESEARCH_ANSWER).replace("## Findings", "## Fact check")
        with closing(sqlite3.connect(self.database)) as connection, connection:
            previous_version = MIGRATIONS.index(RESEARCH_FACT_CHECK)
            for migration in MIGRATIONS[:previous_version]:
                for statement in migration:
                    connection.execute(statement)
            connection.execute(f"PRAGMA user_version = {previous_version}")
            connection.execute(
                """
                INSERT INTO articles (source_url, canonical_url, title, status, detailed_report)
                VALUES (?, ?, 'Nova launch', 'awaiting_detail_review', ?)
                """,
                (ARTICLE, ARTICLE, draft),
            )
            connection.execute(
                "INSERT INTO research_jobs (article_id, kind, status) VALUES (1, 'research', 'succeeded')"
            )
            connection.execute(
                """
                INSERT INTO articles (source_url, canonical_url, title, status, detailed_report)
                VALUES ('https://example.net/story', 'https://example.net/story',
                    'Previously sent', 'awaiting_detail_review', 'Sent report')
                """
            )
            connection.execute(
                "INSERT INTO research_jobs (article_id, kind, status) VALUES (2, 'research', 'succeeded')"
            )
            connection.execute(
                """
                INSERT INTO email_outbox
                    (delivery_id, article_id, stage, recipient, subject, text_body, driver, status)
                VALUES ('detail-2', 2, 'detail', 'review@example.com', 'Story', 'Sent report',
                    'console', 'sent')
                """
            )

        with patch("news_review.research.run_agent", return_value=AUDIT_ANSWER) as agent:
            outcome = research_next(self.database, self.settings)
        agent.assert_called_once()
        self.assertTrue(outcome.report.endswith(draft))
        self.assertEqual(
            self.query("SELECT status, research_draft, detailed_report FROM articles ORDER BY id"),
            [
                ("awaiting_detail_review", draft, outcome.report),
                ("awaiting_detail_review", None, "Sent report"),
            ],
        )
        self.assertIsNone(research_next(self.database, self.settings))


class FactCheckTests(unittest.TestCase):
    def setUp(self) -> None:
        self.draft = parse_report(RESEARCH_ANSWER)
        self.draft += "\n\n[2] Independent review\nhttps://example.net/review"

    def test_audit_edits_only_bad_claims_and_preserves_claims_from_unreadable_sources(self) -> None:
        self.draft = self.draft.replace("Uncertain — Results", "Verified — Results")
        audit = {
            "sources_read": [1],
            "sources_unavailable": [2],
            "issues": [
                {
                    "kind": "error",
                    "claim": "half the memory use",
                    "reason": "The release notes report a 25% reduction.",
                    "replacement": "75% of the memory use",
                    "source_ids": [1],
                },
                {
                    "kind": "missing_source",
                    "claim": "Results on longer recordings are unclear.",
                    "reason": "The release notes did not include longer recordings.",
                    "source_ids": [1],
                },
                {
                    "kind": "could_not_verify",
                    "claim": "released Nova on December 17.",
                    "reason": "The independent review was unavailable.",
                    "source_ids": [2],
                },
            ],
        }
        report = apply_fact_check(self.draft, json.dumps(audit))
        audit_section, remaining = report.split("\n\n", 1)
        self.assertIn("Correction", audit_section)
        self.assertIn("Unconfirmed", audit_section)
        self.assertIn("Could not verify", audit_section)
        expected = self.draft.replace("half the memory use", "75% of the memory use")
        expected = expected.replace(
            "Verified — Results on longer recordings are unclear.",
            "Uncertain — Results on longer recordings are unclear. [unconfirmed]",
        )
        self.assertEqual(remaining, expected)

    def test_audit_rejects_nonexistent_citations_and_more_than_three_sources(self) -> None:
        with self.assertRaisesRegex(ValueError, "invalid source references"):
            apply_fact_check(self.draft, '{"sources_read":[3],"sources_unavailable":[],"issues":[]}')
        self.draft += "\n\n[3] Third source\nhttps://example.net/third"
        self.draft += "\n\n[4] Fourth source\nhttps://example.net/fourth"
        with self.assertRaisesRegex(ValueError, "up to 3 distinct sources"):
            apply_fact_check(
                self.draft, '{"sources_read":[1,2],"sources_unavailable":[3,4],"issues":[]}'
            )

    def test_only_confirmed_findings_are_verified_with_the_auditors_citations(self) -> None:
        draft = self.draft.replace(
            "- Reported claim — " + REPORT_JSON["findings"][0]["detail"],
            "- Verified — The model card lists an audio encoder.",
        )
        draft = draft.replace("Uncertain — Results", "Verified — Results")
        audit = {
            "sources_read": [2],
            "sources_unavailable": [],
            "confirmations": [{"finding_id": 1, "source_ids": [2]}],
            "issues": [],
        }
        report = apply_fact_check(draft, json.dumps(audit))
        self.assertIn("Confirmed 1 finding against cited sources.", report)
        self.assertIn("- Verified — The model card lists an audio encoder. [2]", report)
        self.assertIn("- Results on longer recordings are unclear. [1]", report)
        self.assertNotIn("Verified — Results", report)

    def test_confirmation_requires_an_eligible_finding_and_a_read_source(self) -> None:
        draft = self.draft.replace("Uncertain — Results", "Verified — Results")
        prompt = fact_check_prompt(draft, ARTICLE)
        self.assertIn("[Finding 1] Verified — Results", prompt)
        self.assertNotIn("[Finding 1] Reported claim", prompt)
        self.assertNotIn("[Finding 2]", prompt)
        for confirmation, message in (
            ({"finding_id": 2, "source_ids": [1]}, "eligible finding"),
            ({"finding_id": 1, "source_ids": [2]}, "invalid source references"),
            ({"finding_id": 1, "source_ids": []}, "at least one source"),
        ):
            with self.subTest(confirmation=confirmation):
                audit = {
                    "sources_read": [1],
                    "sources_unavailable": [2],
                    "confirmations": [confirmation],
                    "issues": [],
                }
                with self.assertRaisesRegex(ValueError, message):
                    apply_fact_check(draft, json.dumps(audit))

    def test_a_confirmation_for_a_disputed_finding_is_ignored(self) -> None:
        draft = self.draft.replace("Reported claim —", "Verified —")
        audit = {
            "sources_read": [1, 2],
            "sources_unavailable": [],
            "confirmations": [{"finding_id": 1, "source_ids": [2]}],
            "issues": [{
                "kind": "missing_source",
                "claim": "half the memory use",
                "reason": "The release notes give no memory comparison.",
                "source_ids": [1],
            }],
        }
        report = apply_fact_check(draft, json.dumps(audit))
        self.assertIn("half the memory use [unconfirmed]", report)
        self.assertNotIn("- Verified — ", report)
