"""Postgres connection for the model scripts (same defaults as the ETL, see .env.example)."""

import os

import psycopg


def connect() -> psycopg.Connection:
    return psycopg.connect(
        host=os.getenv("POSTGRES_HOST", "localhost"),
        port=int(os.getenv("POSTGRES_PORT", "5432")),
        user=os.getenv("POSTGRES_USER", "tcg"),
        password=os.getenv("POSTGRES_PASSWORD", "tcg"),
        dbname=os.getenv("POSTGRES_DB", "tcg"),
        connect_timeout=10,
        # Same rule as the ETL: if someone is reading the ml tables (dashboard, DBeaver...),
        # fail with a clear error after 30s instead of waiting forever.
        options="-c lock_timeout=30s",
    )
