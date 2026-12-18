import sqlite3
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Literal
from uuid import uuid4

JobKind = Literal["summarize", "research"]
PENDING_STATUS = {"summarize": "pending_summary", "research": "pending_research"}


@dataclass(frozen=True)
class ArticleJob:
    job_id: int
    article_id: int
    url: str
    title: str
    source_name: str | None
    published_at: str | None
    excerpt: str | None
    short_summary: str | None
    research_draft: str | None
    read_original: bool
    token: str


def claim_next_job(
    database: Path, kind: JobKind, lease_seconds: int
) -> ArticleJob | None:
    with closing(sqlite3.connect(database)) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute(
            """
            SELECT j.id, a.id, a.source_url, a.title, a.source_name, a.published_at,
                a.source_excerpt, a.short_summary, a.research_draft, j.read_original
            FROM research_jobs AS j JOIN articles AS a ON a.id = j.article_id
            WHERE j.kind = ? AND a.status = ? AND (
                (j.status = 'queued' AND j.available_at <= CURRENT_TIMESTAMP)
                OR (j.status = 'running' AND j.claim_until <= CAST(strftime('%s', 'now') AS INTEGER))
            )
            ORDER BY j.id
            LIMIT 1
            """,
            (kind, PENDING_STATUS[kind]),
        ).fetchone()
        if row is None:
            return None
        token = uuid4().hex
        connection.execute(
            """
            UPDATE research_jobs
            SET status = 'running', claim_token = ?, claim_until = CAST(strftime('%s', 'now') AS INTEGER) + ?
            WHERE id = ?
            """,
            (token, lease_seconds, row[0]),
        )
        return ArticleJob(*row, token)


def release_claim(
    database: Path, job: ArticleJob, *, read_original: bool = False, retry_seconds: int = 0
) -> None:
    with closing(sqlite3.connect(database)) as connection, connection:
        connection.execute(
            """
            UPDATE research_jobs SET status = 'queued', claim_token = NULL, claim_until = NULL,
                read_original = MAX(read_original, ?), available_at = datetime('now', ?)
            WHERE id = ? AND status = 'running' AND claim_token = ?
            """,
            (read_original, f"+{retry_seconds} seconds", job.job_id, job.token),
        )


def finish_claim(connection: sqlite3.Connection, job: ArticleJob) -> None:
    """Mark the claimed job complete inside the caller's result transaction."""
    claimed = connection.execute(
        """
        UPDATE research_jobs SET status = 'succeeded', claim_token = NULL, claim_until = NULL
        WHERE id = ? AND status = 'running' AND claim_token = ?
        """,
        (job.job_id, job.token),
    )
    if claimed.rowcount != 1:
        raise ValueError(f"Job {job.job_id} was picked up by another worker")
