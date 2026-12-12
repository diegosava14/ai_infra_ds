"""Postgres helpers shared by all stages."""

import logging

import psycopg

from common.config import Settings

log = logging.getLogger("db")


def connect(settings: Settings) -> psycopg.Connection:
    return psycopg.connect(
        host=settings.pg_host,
        port=settings.pg_port,
        user=settings.pg_user,
        password=settings.pg_password,
        dbname=settings.pg_db,
        connect_timeout=10,
        # Schema changes wait for anyone reading the table (dashboard, DBeaver...):
        # fail with a clear error after 30s instead of hanging forever.
        options="-c lock_timeout=30s",
    )


def apply_schema(conn: psycopg.Connection, settings: Settings, filename: str) -> None:
    """Run a schema file from database/ (all statements are CREATE ... IF NOT EXISTS)."""
    path = settings.database_dir / filename
    conn.execute(path.read_text(encoding="utf-8"))
    conn.commit()
    log.info("Applied schema %s", path)
