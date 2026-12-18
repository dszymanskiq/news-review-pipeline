"""Ordered schema migrations. Add new revisions to the end of MIGRATIONS."""

INITIAL_SCHEMA = (
    """
    CREATE TABLE articles (
        id INTEGER PRIMARY KEY,
        source_url TEXT NOT NULL,
        canonical_url TEXT NOT NULL UNIQUE,
        title TEXT NOT NULL,
        legacy_n8n_row_id INTEGER UNIQUE,
        status TEXT NOT NULL DEFAULT 'pending_summary' CHECK (
            status IN (
                'pending_summary', 'filtered_out', 'awaiting_summary_review',
                'pending_research', 'awaiting_detail_review', 'ready_for_episode', 'declined'
            )
        ),
        short_summary TEXT,
        classification TEXT CHECK (classification IN ('technology', 'rejected')),
        detailed_report TEXT,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    )
    """,
    """
    CREATE TABLE review_decisions (
        article_id INTEGER NOT NULL REFERENCES articles(id),
        stage TEXT NOT NULL CHECK (stage IN ('summary', 'detail')),
        decision TEXT NOT NULL CHECK (decision IN ('accepted', 'declined')),
        decided_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY (article_id, stage)
    )
    """,
    """
    CREATE TABLE research_jobs (
        id INTEGER PRIMARY KEY,
        article_id INTEGER NOT NULL REFERENCES articles(id),
        kind TEXT NOT NULL CHECK (kind IN ('summarize', 'research')),
        status TEXT NOT NULL DEFAULT 'queued' CHECK (
            status IN ('queued', 'running', 'succeeded', 'failed')
        ),
        available_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        UNIQUE (article_id, kind)
    )
    """,
    """
    CREATE TABLE email_outbox (
        delivery_id TEXT PRIMARY KEY NOT NULL,
        article_id INTEGER NOT NULL REFERENCES articles(id),
        stage TEXT NOT NULL CHECK (stage IN ('summary', 'detail')),
        recipient TEXT NOT NULL,
        subject TEXT NOT NULL,
        text_body TEXT,
        html_body TEXT,
        driver TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'queued' CHECK (
            status IN ('queued', 'sending', 'sent', 'failed', 'unknown')
        ),
        provider_message_id TEXT,
        available_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        CHECK (text_body IS NOT NULL OR html_body IS NOT NULL)
    )
    """,
    "CREATE INDEX research_jobs_ready ON research_jobs (status, available_at)",
    "CREATE INDEX email_outbox_ready ON email_outbox (status, available_at)",
)

DISCOVERY_METADATA = (
    "ALTER TABLE articles ADD COLUMN source_name TEXT",
    "ALTER TABLE articles ADD COLUMN published_at TEXT",
)

SUMMARY_JOBS = (
    "ALTER TABLE articles ADD COLUMN source_excerpt TEXT",
    "ALTER TABLE research_jobs ADD COLUMN claim_token TEXT",
    "ALTER TABLE research_jobs ADD COLUMN claim_until INTEGER",
    "ALTER TABLE research_jobs ADD COLUMN read_original INTEGER NOT NULL DEFAULT 0",
)

SUMMARY_REVIEW_LINKS = (
    """
    CREATE TABLE summary_review_links (
        article_id INTEGER PRIMARY KEY REFERENCES articles(id),
        token_hash TEXT NOT NULL UNIQUE,
        expires_at INTEGER NOT NULL
    )
    """,
)

MIGRATIONS = (INITIAL_SCHEMA, DISCOVERY_METADATA, SUMMARY_JOBS, SUMMARY_REVIEW_LINKS)
