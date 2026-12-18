import logging
import sqlite3
from contextlib import closing
from datetime import date, datetime, time, timedelta
from pathlib import Path
from threading import Event, Thread
from uuid import uuid4

from .database import initialize_database
from .discovery import discover_articles
from .mail import deliver_next
from .mail_config import load_mail_driver
from .research import research_next
from .review_server import ReviewServer
from .reviews import validate_review_base_url
from .settings import DiscoverySettings
from .summaries import summarize_next, summary_character_limit

logger = logging.getLogger(__name__)
QUEUE_RETRY_SECONDS = 60
DISCOVERY_RETRY_SECONDS = 300


def discovery_date(now: datetime, discover_at: time, fixed_date: date | None) -> date | None:
    if fixed_date is not None:
        return fixed_date
    if now.time() >= discover_at:
        return now.date() - timedelta(days=1)
    return None


def claim_discovery(database: Path, target: date, lease_seconds: int) -> str | None:
    token = uuid4().hex
    with closing(sqlite3.connect(database)) as connection, connection:
        result = connection.execute(
            """
            INSERT INTO scheduled_discovery (publication_date, claim_token, available_at)
            VALUES (?, ?, datetime('now', ?))
            ON CONFLICT(publication_date) DO UPDATE SET
                claim_token = excluded.claim_token, available_at = excluded.available_at
            WHERE scheduled_discovery.completed_at IS NULL
                AND scheduled_discovery.available_at <= CURRENT_TIMESTAMP
            """,
            (target.isoformat(), token, f"+{lease_seconds} seconds"),
        )
        return token if result.rowcount else None


def run_discovery(database: Path, settings: DiscoverySettings, target: date) -> None:
    # The longest scan may open every configured page before selecting feed entries.
    lease = (len(settings.sources) + 1) * settings.agent.timeout_seconds + 300
    token = claim_discovery(database, target, lease)
    if token is None:
        return
    try:
        result = discover_articles(
            database, settings, target_date=target, on_warning=logger.warning
        )
    except (OSError, ValueError, sqlite3.Error):
        with closing(sqlite3.connect(database)) as connection, connection:
            connection.execute(
                """
                UPDATE scheduled_discovery
                SET claim_token = NULL, available_at = datetime('now', ?)
                WHERE publication_date = ? AND claim_token = ?
                """,
                (f"+{DISCOVERY_RETRY_SECONDS} seconds", target.isoformat(), token),
            )
        raise
    with closing(sqlite3.connect(database)) as connection, connection:
        connection.execute(
            """
            UPDATE scheduled_discovery SET claim_token = NULL, completed_at = CURRENT_TIMESTAMP
            WHERE publication_date = ? AND claim_token = ?
            """,
            (target.isoformat(), token),
        )
    logger.info("Discovery for %s queued %s new articles", target, result.inserted)


def poll_discovery(
    database: Path,
    settings: DiscoverySettings,
    discover_at: time,
    fixed_date: date | None,
    poll_seconds: int,
    stop: Event,
) -> None:
    while not stop.is_set():
        target = discovery_date(datetime.now(settings.timezone), discover_at, fixed_date)
        if target is not None:
            try:
                run_discovery(database, settings, target)
            except (OSError, ValueError, sqlite3.Error) as error:
                logger.error("Discovery for %s: %s", target, error)
        stop.wait(poll_seconds)


def process_queues(
    database: Path,
    settings: DiscoverySettings,
    recipient: str,
    review_base_url: str,
    send_mail: bool,
    stop: Event,
) -> bool:
    stages = [
        ("research", lambda: research_next(database, settings, retry_seconds=QUEUE_RETRY_SECONDS)),
        ("summary", lambda: summarize_next(
            database, settings, recipient, review_base_url=review_base_url,
            retry_seconds=QUEUE_RETRY_SECONDS,
        )),
    ]
    if send_mail:
        stages = [
            ("detail delivery", lambda: deliver_next(
                database, "detail", recipient, retry_seconds=QUEUE_RETRY_SECONDS,
            )),
            ("summary delivery", lambda: deliver_next(
                database, "summary", retry_seconds=QUEUE_RETRY_SECONDS,
            )),
            *stages,
        ]
    worked = False
    for name, operation in stages:
        if stop.is_set():
            break
        try:
            outcome = operation()
        except (OSError, ValueError, sqlite3.Error) as error:
            logger.error("%s: %s", name, error)
            continue
        if outcome is not None:
            worked = True
            if isinstance(outcome, str):
                logger.info("%s", outcome)
            else:
                logger.info("%s processed article %s", name, outcome.article_id)
    return worked


def poll_queues(
    database: Path,
    settings: DiscoverySettings,
    recipient: str,
    review_base_url: str,
    send_mail: bool,
    poll_seconds: int,
    stop: Event,
) -> None:
    while not stop.is_set():
        if not process_queues(database, settings, recipient, review_base_url, send_mail, stop):
            stop.wait(poll_seconds)


def run_pipeline(
    database: Path,
    settings: DiscoverySettings,
    *,
    recipient: str,
    review_base_url: str,
    review_address: tuple[str, int],
    discover_at: time,
    fixed_date: date | None,
    poll_seconds: int,
) -> None:
    review_base_url = validate_review_base_url(review_base_url)
    summary_character_limit()
    driver_name, driver = load_mail_driver()
    initialize_database(database)
    stop = Event()
    with ReviewServer(review_address, database) as server:
        discovery = Thread(
            target=poll_discovery, name="discovery", daemon=True,
            args=(database, settings, discover_at, fixed_date, poll_seconds, stop),
        )
        queues = Thread(
            target=poll_queues, name="queues", daemon=True,
            args=(database, settings, recipient, review_base_url, driver is not None, poll_seconds, stop),
        )
        logger.info("Review server listening on %s:%s, mail driver %s", *review_address, driver_name)
        discovery.start()
        queues.start()
        try:
            server.serve_forever()
        finally:
            stop.set()
