import re
import sqlite3
from contextlib import closing
from dataclasses import dataclass, replace
from hashlib import sha256
from pathlib import Path
from secrets import token_urlsafe
from typing import Literal
from urllib.parse import urlsplit, urlunsplit

DEFAULT_REVIEW_HOST = "127.0.0.1"
DEFAULT_REVIEW_PORT = 8765
DEFAULT_REVIEW_BASE_URL = f"http://{DEFAULT_REVIEW_HOST}:{DEFAULT_REVIEW_PORT}"
REVIEW_LINK_LIFETIME_SECONDS = 7 * 24 * 60 * 60
REVIEW_PATH = re.compile(r"/review/([A-Za-z0-9_-]{43})(?:/(interested|not-interested))?")
ReviewDecision = Literal["accepted", "declined"]


@dataclass(frozen=True)
class SummaryReview:
    article_id: int
    title: str
    summary: str
    source_url: str
    decision: ReviewDecision | None


def validate_review_base_url(value: str) -> str:
    message = "Use an HTTPS review base URL or a loopback HTTP URL, without a path"
    if "\\" in value or any(char.isspace() or ord(char) < 32 for char in value):
        raise ValueError(message)
    try:
        url = urlsplit(value)
        hostname, port = url.hostname, url.port
    except ValueError as error:
        raise ValueError(message) from error
    local_http = url.scheme == "http" and hostname in {"127.0.0.1", "::1", "localhost"}
    if (
        not hostname
        or (url.scheme != "https" and not local_http)
        or port == 0
        or url.username is not None
        or url.path not in {"", "/"}
        or url.query
        or url.fragment
    ):
        raise ValueError(message)
    return urlunsplit((url.scheme, url.netloc, "", "", ""))


def token_hash(token: str) -> str:
    return sha256(token.encode("ascii")).hexdigest()


def issue_summary_link(
    connection: sqlite3.Connection, article_id: int, base_url: str
) -> str:
    """Issue a link inside the caller's SQLite transaction."""
    token = token_urlsafe(32)
    connection.execute(
        """
        INSERT INTO summary_review_links (article_id, token_hash, expires_at)
        VALUES (?, ?, CAST(strftime('%s', 'now') AS INTEGER) + ?)
        ON CONFLICT(article_id) DO UPDATE SET
            token_hash = excluded.token_hash, expires_at = excluded.expires_at
        """,
        (article_id, token_hash(token), REVIEW_LINK_LIFETIME_SECONDS),
    )
    return f"{base_url}/review/{token}"


def find_summary_review(
    connection: sqlite3.Connection, token: str
) -> SummaryReview | None:
    row = connection.execute(
        """
        SELECT a.id, a.title, a.short_summary, a.source_url, d.decision
        FROM summary_review_links AS l
        JOIN articles AS a ON a.id = l.article_id
        LEFT JOIN review_decisions AS d ON d.article_id = a.id AND d.stage = 'summary'
        WHERE l.token_hash = ? AND l.expires_at > CAST(strftime('%s', 'now') AS INTEGER)
            AND a.short_summary IS NOT NULL
            AND (a.status = 'awaiting_summary_review' OR d.decision IS NOT NULL)
        """,
        (token_hash(token),),
    ).fetchone()
    return SummaryReview(*row) if row is not None else None


def get_summary_review(database: Path, token: str) -> SummaryReview | None:
    with closing(sqlite3.connect(database)) as connection:
        return find_summary_review(connection, token)


def record_summary_decision(
    database: Path, token: str, decision: ReviewDecision
) -> SummaryReview | None:
    with closing(sqlite3.connect(database)) as connection, connection:
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("BEGIN IMMEDIATE")
        review = find_summary_review(connection, token)
        if review is None or review.decision is not None:
            return review

        connection.execute(
            "INSERT INTO review_decisions (article_id, stage, decision) VALUES (?, 'summary', ?)",
            (review.article_id, decision),
        )
        connection.execute(
            "UPDATE articles SET status = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
            ("pending_research" if decision == "accepted" else "declined", review.article_id),
        )
        if decision == "accepted":
            connection.execute(
                """
                INSERT INTO research_jobs (article_id, kind) VALUES (?, 'research')
                ON CONFLICT(article_id, kind) DO NOTHING
                """,
                (review.article_id,),
            )
        return replace(review, decision=decision)
