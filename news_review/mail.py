import os
import sqlite3
from contextlib import closing
from http.client import HTTPException
from pathlib import Path
from typing import Literal

from .database import initialize_database
from .mail_drivers import DRIVERS
from .mail_drivers.base import MAIL_TIMEOUT_SECONDS, DeliveryRejected, OutboxMessage
from .mail_drivers.console import preview
from .mail_drivers.n8n import N8N_PASSWORD_ENV as N8N_PASSWORD_ENV
from .mail_drivers.n8n import N8N_WEBHOOK_ENV as N8N_WEBHOOK_ENV

MAIL_DRIVER_ENV = "NEWS_REVIEW_MAIL_DRIVER"
MAIL_DRIVER_NAMES = ", ".join(("console", *DRIVERS))
EmailStage = Literal["summary", "detail"]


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
    database: Path, driver: str | None, stage: EmailStage, fallback_recipient: str | None
) -> OutboxMessage | None:
    with closing(sqlite3.connect(database)) as connection, connection:
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("BEGIN IMMEDIATE")
        if stage == "detail":
            enqueue_detailed_reports(connection, fallback_recipient=fallback_recipient)
        if driver is not None:
            connection.execute(
                """
                UPDATE email_outbox SET status = 'unknown'
                WHERE status = 'sending' AND available_at <= CURRENT_TIMESTAMP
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
        if driver is not None:
            connection.execute(
                """
                UPDATE email_outbox SET driver = ?, status = 'sending',
                    available_at = datetime('now', ?)
                WHERE delivery_id = ?
                """,
                (driver, f"+{2 * MAIL_TIMEOUT_SECONDS} seconds", row[0]),
            )
        return OutboxMessage(*row)


def update_delivery(
    database: Path,
    message: OutboxMessage,
    driver: str,
    status: str,
    provider_message_id: str | None = None,
) -> None:
    with closing(sqlite3.connect(database)) as connection, connection:
        updated = connection.execute(
            """
            UPDATE email_outbox
            SET status = ?, provider_message_id = ?, available_at = CURRENT_TIMESTAMP
            WHERE delivery_id = ? AND driver = ? AND status IN ('sending', 'unknown')
            """,
            (status, provider_message_id, message.delivery_id, driver),
        )
        if updated.rowcount != 1:
            raise ValueError(f"Delivery {message.delivery_id} could not be updated")


def deliver_next(
    database: Path, stage: EmailStage, fallback_recipient: str | None = None
) -> str | None:
    name = os.getenv(MAIL_DRIVER_ENV, "console")
    if name != "console" and name not in DRIVERS:
        raise ValueError(f"{MAIL_DRIVER_ENV} must be one of {MAIL_DRIVER_NAMES}")
    driver = None if name == "console" else DRIVERS[name]()
    initialize_database(database)
    message = next_message(database, name if driver is not None else None, stage, fallback_recipient)
    if message is None:
        return None
    if driver is None:
        return preview(message)

    try:
        receipt = driver.send(message)
    except DeliveryRejected:
        update_delivery(database, message, name, "queued")
        raise
    except (HTTPException, OSError, ValueError):
        update_delivery(database, message, name, "unknown")
        raise ValueError(
            f"Delivery {message.delivery_id} is unconfirmed. Check the {name} sender for the result."
        ) from None
    update_delivery(database, message, name, "sent", receipt.message_id)
    action = "Sent" if receipt.message_id is not None else "Submitted"
    return f"{action} {message.delivery_id} through {name} ({receipt.detail})"
