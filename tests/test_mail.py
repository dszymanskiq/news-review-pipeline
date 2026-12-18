import json
import os
import sqlite3
import tempfile
import unittest
from base64 import urlsafe_b64decode
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from email import policy
from email.parser import BytesParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from smtplib import SMTPRecipientsRefused, SMTPServerDisconnected
from threading import Barrier, Thread
from unittest.mock import patch

from news_review.database import initialize_database
from news_review.mail import (
    MAIL_DRIVER_ENV,
    N8N_PASSWORD_ENV,
    N8N_WEBHOOK_ENV,
    deliver_next,
)
from news_review.mail_config import load_mail_driver
from news_review.mail_drivers.outlook import OutlookDriver
from news_review.mail_drivers.smtp import SMTPDriver

REPORT = "## Fact-check report\nA finding with <em>literal markup</em>.\n\nhttps://example.com/nova"


class MailTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.database = Path(directory.name) / "news.sqlite3"
        initialize_database(self.database)
        self.query(
            """
            INSERT INTO articles (
                source_url, canonical_url, title, status, research_draft, detailed_report
            ) VALUES ('https://example.com/nova', 'https://example.com/nova', 'Nova launch',
                'awaiting_detail_review', 'Original draft', ?)
            """,
            (REPORT,),
        )
        self.query(
            """
            INSERT INTO email_outbox
                (delivery_id, article_id, stage, recipient, subject, text_body, driver)
            VALUES ('summary-1', 1, 'summary', 'review@example.com', 'Nova', 'Summary', 'console')
            """
        )

    def query(self, statement: str, values: tuple = ()) -> list[tuple]:
        with closing(sqlite3.connect(self.database)) as connection, connection:
            return connection.execute(statement, values).fetchall()

    def start_webhook(self, status: int, response: dict) -> list[dict]:
        received = []

        class FakeN8n(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                body = self.rfile.read(int(self.headers["Content-Length"]))
                received.append(json.loads(body))
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(response).encode())

            def log_message(self, format: str, *args: object) -> None:
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), FakeN8n)
        self.addCleanup(server.server_close)
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        settings = patch.dict(
            os.environ,
            {
                MAIL_DRIVER_ENV: "n8n",
                N8N_WEBHOOK_ENV: f"http://127.0.0.1:{server.server_port}/webhook/send",
                N8N_PASSWORD_ENV: "test-password",
            },
        )
        settings.start()
        self.addCleanup(settings.stop)
        return received

    def test_console_previews_a_saved_report_without_consuming_it(self) -> None:
        with patch.dict(os.environ, {MAIL_DRIVER_ENV: "console"}):
            preview = deliver_next(self.database, "detail")
            self.assertEqual(deliver_next(self.database, "detail"), preview)
        self.assertIn("To: review@example.com", preview)
        self.assertIn(REPORT, preview)
        self.assertEqual(
            self.query("SELECT status FROM email_outbox WHERE stage = 'detail'"),
            [("queued",)],
        )
        self.assertEqual(self.query("SELECT * FROM review_decisions"), [])

    def test_environment_loads_only_the_selected_provider_settings(self) -> None:
        settings = {
            MAIL_DRIVER_ENV: "outlook",
            "NEWS_REVIEW_OUTLOOK_ACCESS_TOKEN": "test-outlook-token",
            "NEWS_REVIEW_MAIL_FROM": "sender@example.com",
            "NEWS_REVIEW_SMTP_HOST": "smtp.example.com",
            "NEWS_REVIEW_SMTP_SECURITY": "invalid",
            "NEWS_REVIEW_SMTP_PORT": "",
        }
        with patch.dict(os.environ, settings, clear=True):
            name, driver = load_mail_driver()
            self.assertEqual(name, "outlook")
            self.assertIsInstance(driver, OutlookDriver)
            os.environ[MAIL_DRIVER_ENV] = "smtp"
            with self.assertRaisesRegex(ValueError, "NEWS_REVIEW_SMTP_SECURITY"):
                load_mail_driver()
            os.environ["NEWS_REVIEW_SMTP_SECURITY"] = "tls"
            name, driver = load_mail_driver()
            self.assertEqual(name, "smtp")
            self.assertIsInstance(driver, SMTPDriver)
            self.assertEqual(driver.port, 465)

    def test_n8n_delivers_the_report_once_and_saves_the_gmail_id(self) -> None:
        received = self.start_webhook(200, {"id": "gmail-123", "threadId": "thread-123"})
        start = Barrier(2, timeout=5)

        def deliver() -> str | None:
            start.wait()
            return deliver_next(self.database, "detail")

        with ThreadPoolExecutor(max_workers=2) as pool:
            attempts = [pool.submit(deliver) for _ in range(2)]
            self.assertCountEqual(
                [attempt.result(timeout=10) for attempt in attempts],
                ["Sent detail-1 through n8n (Gmail ID gmail-123)", None],
            )
        self.assertIsNone(deliver_next(self.database, "detail"))
        [message] = received
        self.assertEqual(set(message), {"recipient", "subject", "html_body", "password"})
        self.assertEqual(message["recipient"], "review@example.com")
        self.assertEqual(message["subject"], "Detailed research: Nova launch")
        self.assertEqual(message["password"], "test-password")
        self.assertIn("<h2>Fact-check report</h2>", message["html_body"])
        self.assertIn("&lt;em&gt;literal markup&lt;/em&gt;", message["html_body"])
        self.assertIn('<a href="https://example.com/nova">', message["html_body"])
        self.assertNotIn("/review/", message["html_body"])
        self.assertEqual(
            self.query(
                "SELECT status, driver, provider_message_id FROM email_outbox WHERE stage = 'detail'"
            ),
            [("sent", "n8n", "gmail-123")],
        )

    def test_webhook_rejection_leaves_the_report_queued_for_retry(self) -> None:
        received = self.start_webhook(401, {"message": "Unauthorized"})
        with self.assertRaisesRegex(ValueError, "HTTP 401"):
            deliver_next(self.database, "detail")
        self.assertEqual(len(received), 1)
        self.assertEqual(
            self.query("SELECT status, text_body FROM email_outbox WHERE stage = 'detail'"),
            [("queued", REPORT)],
        )

    def test_missing_acknowledgement_is_recorded_without_resending(self) -> None:
        received = self.start_webhook(200, {"message": "No Gmail result"})
        with self.assertRaisesRegex(ValueError, "unconfirmed"):
            deliver_next(self.database, "detail")
        self.assertIsNone(deliver_next(self.database, "detail"))
        self.assertEqual(len(received), 1)
        self.assertEqual(
            self.query("SELECT status, text_body FROM email_outbox WHERE stage = 'detail'"),
            [("unknown", REPORT)],
        )

    def test_gmail_sends_mime_and_records_its_message_id(self) -> None:
        settings = {
            MAIL_DRIVER_ENV: "gmail",
            "NEWS_REVIEW_MAIL_FROM": "sender@example.com",
            "NEWS_REVIEW_GMAIL_ACCESS_TOKEN": "test-gmail-token",
        }
        with (
            patch.dict(os.environ, settings),
            patch(
                "news_review.mail_drivers.gmail.post_json", return_value=(200, b'{"id":"direct-1"}')
            ) as request,
        ):
            self.assertIn("Gmail ID direct-1", deliver_next(self.database, "detail"))

        request.assert_called_once()
        url, payload = request.call_args.args
        self.assertEqual(url, "https://gmail.googleapis.com/gmail/v1/users/me/messages/send")
        self.assertEqual(request.call_args.kwargs["token"], "test-gmail-token")
        message = BytesParser(policy=policy.default).parsebytes(urlsafe_b64decode(payload["raw"]))
        self.assertEqual(message["From"], "sender@example.com")
        self.assertEqual(message["To"], "review@example.com")
        self.assertEqual(message["Subject"], "Detailed research: Nova launch")
        text = message.get_body(preferencelist=("plain",)).get_content()
        self.assertEqual(text.splitlines(), REPORT.splitlines())
        self.assertIn("<h2>Fact-check report</h2>", message.get_body().get_content())
        self.assertEqual(
            self.query(
                "SELECT status, driver, provider_message_id FROM email_outbox WHERE stage = 'detail'"
            ),
            [("sent", "gmail", "direct-1")],
        )

    def test_outlook_accepts_graph_response_without_a_message_id(self) -> None:
        settings = {
            MAIL_DRIVER_ENV: "outlook",
            "NEWS_REVIEW_OUTLOOK_ACCESS_TOKEN": "test-outlook-token",
            "NEWS_REVIEW_OUTLOOK_MAILBOX": "sender@example.com",
        }
        with (
            patch.dict(os.environ, settings),
            patch("news_review.mail_drivers.outlook.post_json", return_value=(202, b"")) as request,
        ):
            self.assertIn("accepted by Microsoft Graph", deliver_next(self.database, "detail"))
            self.assertIsNone(deliver_next(self.database, "detail"))

        request.assert_called_once()
        url, payload = request.call_args.args
        self.assertEqual(url, "https://graph.microsoft.com/v1.0/users/sender%40example.com/sendMail")
        self.assertEqual(request.call_args.kwargs["token"], "test-outlook-token")
        self.assertEqual(
            payload["message"]["toRecipients"],
            [{"emailAddress": {"address": "review@example.com"}}],
        )
        self.assertEqual(payload["message"]["body"]["contentType"], "HTML")
        self.assertEqual(
            self.query(
                "SELECT status, driver, provider_message_id FROM email_outbox WHERE stage = 'detail'"
            ),
            [("sent", "outlook", None)],
        )

    def smtp_settings(self) -> dict[str, str]:
        return {
            MAIL_DRIVER_ENV: "smtp",
            "NEWS_REVIEW_MAIL_FROM": "sender@example.com",
            "NEWS_REVIEW_SMTP_HOST": "smtp.example.com",
            "NEWS_REVIEW_SMTP_SECURITY": "starttls",
            "NEWS_REVIEW_SMTP_PORT": "587",
            "NEWS_REVIEW_SMTP_USERNAME": "test-user",
            "NEWS_REVIEW_SMTP_PASSWORD": "test-password",
        }

    def test_smtp_logs_in_after_tls_and_submits_a_mime_message(self) -> None:
        with (
            patch.dict(os.environ, self.smtp_settings()),
            patch("news_review.mail_drivers.smtp.smtplib.SMTP") as connection,
        ):
            self.assertIn("accepted by SMTP relay", deliver_next(self.database, "detail"))

        connection.assert_called_once_with("smtp.example.com", 587, timeout=30)
        client = connection.return_value
        self.assertEqual(
            [entry[0] for entry in client.method_calls],
            ["starttls", "login", "send_message", "quit", "close"],
        )
        client.login.assert_called_once_with("test-user", "test-password")
        message = client.send_message.call_args.args[0]
        self.assertEqual(message["To"], "review@example.com")
        self.assertEqual(message["From"], "sender@example.com")
        self.assertTrue(message.is_multipart())

    def test_smtp_rejection_can_retry_but_disconnect_requires_reconciliation(self) -> None:
        with (
            patch.dict(os.environ, self.smtp_settings()),
            patch("news_review.mail_drivers.smtp.smtplib.SMTP") as connection,
        ):
            client = connection.return_value
            client.send_message.side_effect = [
                SMTPRecipientsRefused({"review@example.com": (550, b"Rejected")}),
                SMTPServerDisconnected("Connection lost"),
            ]
            with self.assertRaisesRegex(ValueError, "SMTP server rejected"):
                deliver_next(self.database, "detail")
            self.assertEqual(
                self.query("SELECT status FROM email_outbox WHERE stage = 'detail'"),
                [("queued",)],
            )
            with self.assertRaisesRegex(ValueError, "unconfirmed"):
                deliver_next(self.database, "detail")
            self.assertIsNone(deliver_next(self.database, "detail"))
        self.assertEqual(client.send_message.call_count, 2)
        self.assertEqual(
            self.query("SELECT status FROM email_outbox WHERE stage = 'detail'"),
            [("unknown",)],
        )
