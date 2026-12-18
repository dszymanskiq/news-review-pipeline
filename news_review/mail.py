import json
import os
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from html import escape
from http.client import HTTPException
from pathlib import Path
from typing import Literal
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .articles import canonical_url
from .database import initialize_database

MAIL_DRIVER_ENV = "NEWS_REVIEW_MAIL_DRIVER"
N8N_WEBHOOK_ENV = "NEWS_REVIEW_N8N_WEBHOOK_URL"
N8N_PASSWORD_ENV = "NEWS_REVIEW_N8N_PASSWORD"
N8N_TIMEOUT_SECONDS = 30
EmailStage = Literal["summary", "detail"]


@dataclass(frozen=True)
class OutboxMessage:
    delivery_id: str
    recipient: str
    subject: str
    text_body: str | None
    html_body: str | None


class DeliveryRejected(ValueError):
    """The webhook rejected the request before accepting the message."""


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def enqueue_detailed_reports(
    connection: sqlite3.Connection,
    *,
    article_id: int | None = None,
    fallback_recipient: str | None = None,
) -> None:
    connection.execute(
        """
        INSERT INTO email_outbox (delivery_id, article_id, stage, recipient, subject, text_body, driver)
        SELECT 'detail-' || a.id, a.id, 'detail', COALESCE(summary.recipient, ?),
            'Detailed research: ' || trim(replace(replace(a.title, char(13), ' '), char(10), ' ')),
            a.detailed_report, 'console'
        FROM articles AS a
        LEFT JOIN email_outbox AS summary ON summary.delivery_id = 'summary-' || a.id
        WHERE (? IS NULL OR a.id = ?) AND a.status = 'awaiting_detail_review'
            AND a.detailed_report IS NOT NULL AND a.research_draft IS NOT NULL
            AND (summary.recipient IS NOT NULL OR ? IS NOT NULL)
            AND NOT EXISTS (
                SELECT 1 FROM email_outbox AS detail
                WHERE detail.article_id = a.id AND detail.stage = 'detail'
            )
        ON CONFLICT(delivery_id) DO NOTHING
        """,
        (fallback_recipient, article_id, article_id, fallback_recipient),
    )


def next_message(
    database: Path, driver: str, stage: EmailStage, fallback_recipient: str | None
) -> OutboxMessage | None:
    with closing(sqlite3.connect(database)) as connection, connection:
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("BEGIN IMMEDIATE")
        if stage == "detail":
            enqueue_detailed_reports(connection, fallback_recipient=fallback_recipient)
        if driver == "n8n":
            connection.execute(
                """
                UPDATE email_outbox SET status = 'unknown'
                WHERE driver = 'n8n' AND status = 'sending' AND available_at <= CURRENT_TIMESTAMP
                """
            )
        row = connection.execute(
            """
            SELECT e.delivery_id, e.recipient, e.subject, e.text_body, e.html_body
            FROM email_outbox AS e JOIN articles AS a ON a.id = e.article_id
            LEFT JOIN summary_review_links AS l ON l.article_id = e.article_id
            WHERE e.stage = ? AND e.status = 'queued' AND e.available_at <= CURRENT_TIMESTAMP
                AND (e.stage = 'detail' OR (a.status = 'awaiting_summary_review'
                    AND l.expires_at > CAST(strftime('%s', 'now') AS INTEGER)))
            ORDER BY e.available_at, e.article_id LIMIT 1
            """,
            (stage,),
        ).fetchone()
        if row is None:
            return None
        if driver == "n8n":
            connection.execute(
                """
                UPDATE email_outbox SET driver = ?, status = 'sending',
                    available_at = datetime('now', ?)
                WHERE delivery_id = ?
                """,
                (driver, f"+{2 * N8N_TIMEOUT_SECONDS} seconds", row[0]),
            )
        return OutboxMessage(*row)


def update_delivery(
    database: Path, message: OutboxMessage, status: str, provider_message_id: str | None = None
) -> None:
    with closing(sqlite3.connect(database)) as connection, connection:
        updated = connection.execute(
            """
            UPDATE email_outbox
            SET status = ?, provider_message_id = ?, available_at = CURRENT_TIMESTAMP
            WHERE delivery_id = ? AND driver = 'n8n' AND status IN ('sending', 'unknown')
            """,
            (status, provider_message_id, message.delivery_id),
        )
        if updated.rowcount != 1:
            raise ValueError(f"Delivery {message.delivery_id} could not be updated")


def email_html(body: str) -> str:
    lines = []
    for line in body.splitlines():
        if line.startswith("## "):
            lines.append(f"<h2>{escape(line.removeprefix('## '))}</h2>")
            continue
        prefix, space, url = line.rpartition(" ")
        try:
            canonical_url(url)
        except ValueError:
            lines.append(f"{escape(line)}<br>")
        else:
            link = escape(url)
            lines.append(f'{escape(prefix)}{space}<a href="{link}">{link}</a><br>')
    return "<div>" + "\n".join(lines) + "</div>"


def n8n_credentials() -> tuple[str, str]:
    url = os.getenv(N8N_WEBHOOK_ENV, "")
    password = os.getenv(N8N_PASSWORD_ENV, "")
    if not url or not password:
        raise ValueError(f"Set {N8N_WEBHOOK_ENV} and {N8N_PASSWORD_ENV} to deliver through n8n")
    try:
        parsed = urlsplit(url)
        hostname, port = parsed.hostname, parsed.port
    except ValueError:
        raise ValueError(f"{N8N_WEBHOOK_ENV} must be a valid HTTPS webhook URL") from None
    local_http = parsed.scheme == "http" and hostname in {"127.0.0.1", "::1", "localhost"}
    if (
        not hostname or port == 0 or parsed.username is not None or parsed.fragment
        or (parsed.scheme != "https" and not local_http)
        or "\\" in url or any(char.isspace() or not char.isprintable() for char in url)
    ):
        raise ValueError(f"{N8N_WEBHOOK_ENV} must be a valid HTTPS webhook URL")
    return url, password


def send_with_n8n(message: OutboxMessage, url: str, password: str) -> str:
    payload = {
        "to": message.recipient,
        "title": message.subject,
        "message": message.html_body or email_html(message.text_body or ""),
        "password": password,
    }
    request = Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    try:
        with build_opener(NoRedirect()).open(request, timeout=N8N_TIMEOUT_SECONDS) as response:
            body = response.read(65_537)
    except HTTPError as error:
        if error.code in {401, 403, 404, 405, 429}:
            raise DeliveryRejected(f"n8n rejected delivery (HTTP {error.code})") from None
        raise ValueError(f"n8n did not confirm delivery (HTTP {error.code})") from None
    if len(body) > 65_536:
        raise ValueError("n8n returned an oversized delivery response")
    try:
        result = json.loads(body)
    except ValueError:
        raise ValueError("n8n did not return a Gmail message ID") from None
    message_id = result.get("id") if isinstance(result, dict) else None
    if not isinstance(message_id, str) or not message_id.strip() or not message_id.isprintable():
        raise ValueError("n8n did not return a Gmail message ID")
    return message_id


def deliver_next(
    database: Path, stage: EmailStage, fallback_recipient: str | None = None
) -> str | None:
    driver = os.getenv(MAIL_DRIVER_ENV, "console")
    if driver not in {"console", "n8n"}:
        raise ValueError(f"{MAIL_DRIVER_ENV} must be console or n8n")
    credentials = n8n_credentials() if driver == "n8n" else None
    initialize_database(database)
    message = next_message(database, driver, stage, fallback_recipient)
    if message is None:
        return None
    if credentials is None:
        body = message.text_body or message.html_body or ""
        return f"To: {message.recipient}\nSubject: {message.subject}\n\n{body}"

    try:
        message_id = send_with_n8n(message, *credentials)
    except DeliveryRejected:
        update_delivery(database, message, "queued")
        raise
    except (HTTPException, OSError, ValueError):
        update_delivery(database, message, "unknown")
        raise ValueError(
            f"Delivery {message.delivery_id} is unconfirmed. Check n8n for the Gmail result."
        ) from None
    update_delivery(database, message, "sent", message_id)
    return f"Sent {message.delivery_id} through n8n (Gmail ID {message_id})"
