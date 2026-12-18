import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from http.client import HTTPConnection
from pathlib import Path
from threading import Barrier, Thread
from urllib.parse import urlsplit

from news_review.database import initialize_database
from news_review.review_server import ReviewServer
from news_review.reviews import record_summary_decision
from news_review.summaries import refresh_summary_review_link


class SummaryReviewTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.database = Path(directory.name) / "news.sqlite3"
        initialize_database(self.database)
        with closing(sqlite3.connect(self.database)) as connection, connection:
            connection.execute(
                """
                INSERT INTO articles (source_url, canonical_url, title, status, short_summary)
                VALUES (?, ?, ?, 'awaiting_summary_review', ?)
                """,
                (
                    "https://example.com/nova",
                    "https://example.com/nova",
                    "Nova <script>",
                    "A model for laptops & desktops.",
                ),
            )
            connection.execute(
                """
                INSERT INTO email_outbox
                    (delivery_id, article_id, stage, recipient, subject, text_body, driver)
                VALUES ('summary-1', 1, 'summary', 'review@example.com', 'Nova', 'Preview', 'console')
                """
            )
        self.server = ReviewServer(("127.0.0.1", 0), self.database)
        self.addCleanup(self.server.server_close)
        thread = Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.server.shutdown)
        self.base_url = f"http://127.0.0.1:{self.server.server_port}"
        self.link = refresh_summary_review_link(self.database, 1, self.base_url)
        self.path = urlsplit(self.link).path

    def query(self, statement: str) -> list[tuple]:
        with closing(sqlite3.connect(self.database)) as connection, connection:
            return connection.execute(statement).fetchall()

    def request(
        self, method: str, decision: str | None = None, *, path: str | None = None
    ) -> tuple[int, str]:
        with closing(HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)) as client:
            body = f"decision={decision}" if decision is not None else None
            headers = {"Content-Type": "application/x-www-form-urlencoded"} if body else {}
            client.request(method, path or self.path, body, headers)
            response = client.getresponse()
            self.assertEqual(response.getheader("Cache-Control"), "no-store")
            self.assertEqual(response.getheader("Referrer-Policy"), "no-referrer")
            if response.status == 303:
                self.assertEqual(response.getheader("Location"), path)
            return response.status, response.read().decode("utf-8")

    def test_opening_the_link_does_not_decide_and_accept_is_idempotent(self) -> None:
        self.assertEqual(self.request("HEAD"), (200, ""))
        self.assertEqual(self.request("GET", path=f"{self.path}?decision=accepted")[0], 404)
        status, page = self.request("GET")
        self.assertEqual(status, 200)
        self.assertIn("Nova &lt;script&gt;", page)
        self.assertIn("A model for laptops &amp; desktops.", page)
        self.assertIn('<form method="post">', page)
        self.assertIn(">Interested</button>", page)
        self.assertIn(">Not interested</button>", page)
        self.assertEqual(self.query("SELECT decision FROM review_decisions"), [])
        self.assertEqual(self.query("SELECT kind FROM research_jobs"), [])

        status, page = self.request("POST", "accepted")
        self.assertEqual(status, 200)
        self.assertIn("Interested. Detailed research was queued.", page)
        self.assertEqual(self.request("POST", "declined"), (status, page))
        self.assertEqual(self.request("GET"), (status, page))
        self.assertEqual(self.query("SELECT status FROM articles"), [("pending_research",)])
        self.assertEqual(self.query("SELECT decision FROM review_decisions"), [("accepted",)])
        self.assertEqual(self.query("SELECT kind, status FROM research_jobs"), [("research", "queued")])

    def test_declined_article_stays_declined_without_starting_research(self) -> None:
        path = f"{self.path}/not-interested"
        self.assertEqual(self.request("POST", "declined", path=path), (303, ""))
        result = self.request("GET", path=path)
        self.assertIn("Not interested.", result[1])
        self.assertEqual(self.request("POST", "accepted"), result)
        self.assertEqual(self.query("SELECT status FROM articles"), [("declined",)])
        self.assertEqual(self.query("SELECT kind FROM research_jobs"), [])
        with self.assertRaisesRegex(ValueError, "is not waiting for summary review"):
            refresh_summary_review_link(self.database, 1, self.base_url)

    def test_email_actions_auto_submit_only_the_selected_choice(self) -> None:
        interested = f"{self.path}/interested"
        not_interested = f"{self.path}/not-interested"
        for path, choice in ((interested, "accepted"), (not_interested, "declined")):
            with self.subTest(choice=choice):
                self.assertEqual(self.request("HEAD", path=path), (200, ""))
                status, page = self.request("GET", path=path)
                self.assertEqual(status, 200)
                self.assertIn('<form id="review-decision" method="post" hidden>', page)
                self.assertIn(f'name="decision" value="{choice}"', page)
                self.assertIn('getElementById("review-decision").submit()', page)
                self.assertNotIn("<button", page)
        self.assertEqual(self.request("POST", "declined", path=interested)[0], 400)
        self.assertEqual(self.request("POST", "accepted", path=not_interested)[0], 400)
        self.assertEqual(self.query("SELECT decision FROM review_decisions"), [])
        self.assertEqual(self.query("SELECT kind FROM research_jobs"), [])

        self.assertEqual(self.request("POST", "accepted", path=interested), (303, ""))
        status, page = self.request("GET", path=interested)
        self.assertEqual(status, 200)
        self.assertIn("Interested. Detailed research was queued.", page)
        self.assertNotIn("review-decision", page)
        self.assertEqual(self.request("POST", "declined", path=not_interested), (303, ""))
        self.assertEqual(self.request("GET", path=not_interested), (status, page))
        self.assertEqual(self.query("SELECT kind FROM research_jobs"), [("research",)])

    def test_expired_or_replaced_links_cannot_decide(self) -> None:
        self.query("UPDATE summary_review_links SET expires_at = 0")
        path = f"{self.path}/interested"
        self.assertEqual(self.request("GET", path=path)[0], 404)
        self.assertEqual(self.request("POST", "accepted", path=path)[0], 404)
        self.assertEqual(self.query("SELECT decision FROM review_decisions"), [])

        new_link = refresh_summary_review_link(self.database, 1, self.base_url)
        self.assertNotEqual(new_link, self.link)
        self.assertEqual(self.request("GET", path=urlsplit(new_link).path)[0], 200)
        replacement = refresh_summary_review_link(self.database, 1, self.base_url)
        self.assertEqual(self.request("POST", "declined", path=urlsplit(new_link).path)[0], 404)
        self.assertEqual(self.request("GET", path=urlsplit(replacement).path)[0], 200)
        token = urlsplit(replacement).path.rsplit("/", 1)[1]
        [(digest,)] = self.query("SELECT token_hash FROM summary_review_links")
        self.assertEqual(len(digest), 64)
        self.assertNotEqual(digest, token)
        [(message,)] = self.query("SELECT text_body FROM email_outbox")
        self.assertEqual(
            message.splitlines()[-2:],
            [f"Interested: {replacement}/interested", f"Not interested: {replacement}/not-interested"],
        )
        self.assertNotIn(new_link, message)

    def test_invalid_form_does_not_record_a_decision(self) -> None:
        self.assertEqual(self.request("POST", "accept")[0], 400)
        self.assertEqual(self.request("POST", "accepted&decision=declined")[0], 400)
        self.assertEqual(self.request("POST")[0], 400)
        self.assertEqual(self.query("SELECT decision FROM review_decisions"), [])

    def test_concurrent_submissions_record_one_decision(self) -> None:
        both_ready = Barrier(2, timeout=5)

        def submit(decision: str) -> tuple[int, str]:
            both_ready.wait()
            return self.request("POST", decision)

        with ThreadPoolExecutor(max_workers=2) as pool:
            first, second = pool.map(submit, ("accepted", "declined"))

        self.assertEqual(first, second)
        self.assertEqual(first[0], 200)
        [(decision,)] = self.query("SELECT decision FROM review_decisions")
        expected_jobs = [("research",)] if decision == "accepted" else []
        self.assertEqual(self.query("SELECT kind FROM research_jobs"), expected_jobs)

    def test_a_failed_research_enqueue_rolls_back_the_decision(self) -> None:
        self.query(
            """
            CREATE TRIGGER reject_job BEFORE INSERT ON research_jobs
            BEGIN SELECT RAISE(ABORT, 'queue unavailable'); END
            """
        )
        token = self.path.rsplit("/", 1)[1]
        with self.assertRaisesRegex(sqlite3.IntegrityError, "queue unavailable"):
            record_summary_decision(self.database, token, "accepted")
        self.assertEqual(self.query("SELECT decision FROM review_decisions"), [])
        self.assertEqual(self.query("SELECT status FROM articles"), [("awaiting_summary_review",)])
        self.query("DROP TRIGGER reject_job")
        self.assertEqual(self.request("POST", "accepted")[0], 200)
