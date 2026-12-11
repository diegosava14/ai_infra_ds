"""Shared test fixtures: a throwaway `tcg_test` database in the Compose Postgres.

Start the database first:  docker compose up -d db   (from the repository root)
"""

from pathlib import Path

import psycopg
import pytest
from psycopg import sql
from psycopg.types.json import Jsonb

from common import db
from common.config import Settings

REPO_ROOT = Path(__file__).resolve().parents[2]
TEST_DB = "tcg_test"


@pytest.fixture(scope="session")
def settings(tmp_path_factory) -> Settings:
    return Settings(
        dex_range="448",
        dex_ids=[448],
        workers=1,
        request_delay=0.0,
        page_size=50,
        bronze_dir=tmp_path_factory.mktemp("bronze"),
        database_dir=REPO_ROOT / "database",
        pg_host="127.0.0.1",  # not "localhost": on Windows it tries IPv6 ::1 first and stalls
        pg_port=5432,
        pg_user="tcg",
        pg_password="tcg",
        pg_db=TEST_DB,
    )


@pytest.fixture(scope="session")
def _test_database(settings: Settings) -> None:
    """Drop and recreate tcg_test once per test session, with the bronze schema."""
    with psycopg.connect(
        host=settings.pg_host, port=settings.pg_port, user=settings.pg_user,
        password=settings.pg_password, dbname="tcg", autocommit=True, connect_timeout=10,
    ) as admin:
        admin.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(TEST_DB)))
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(TEST_DB)))
    with db.connect(settings) as conn:
        db.apply_schema(conn, settings, "bronze.sql")


@pytest.fixture
def conn(settings: Settings, _test_database):
    """A connection to tcg_test with every bronze and silver table emptied."""
    with db.connect(settings) as conn:
        tables = conn.execute(
            "SELECT format('%I.%I', schemaname, tablename) FROM pg_tables "
            "WHERE schemaname IN ('bronze', 'silver')"
        ).fetchall()
        if tables:
            conn.execute("TRUNCATE " + ", ".join(t for (t,) in tables) + " CASCADE")
        conn.commit()
        # Each SELECT in a test must release its locks at once: the stages run on their own
        # connection and their schema changes (ALTER TABLE, DROP VIEW) would wait forever.
        conn.autocommit = True
        yield conn


def make_card(
    card_id: str,
    name: str = "Lucario",
    set_id: str = "sv01",
    dex_ids: list[int] | None = None,
    pricing: dict | None | str = "absent",
    **extra,
) -> dict:
    """A TCGdex-shaped card payload. pricing="absent" leaves the key out."""
    card = {
        "id": card_id,
        "localId": card_id.rsplit("-", 1)[-1],
        "name": name,
        "category": "Pokemon",
        "rarity": "Common",
        "hp": 120,
        "types": ["Fighting"],
        "stage": "Basic",
        "set": {"id": set_id, "name": f"Set {set_id}", "cardCount": {"total": 100, "official": 90}},
        "dexId": dex_ids if dex_ids is not None else [448],
    }
    if pricing != "absent":
        card["pricing"] = pricing
    card.update(extra)
    return card


def insert_bronze_card(conn, run_date: str, dex_id: int, payload: dict) -> None:
    conn.execute(
        "INSERT INTO bronze.raw_cards (run_date, dex_id, card_id, fetched_at, payload, source_file) "
        "VALUES (%s, %s, %s, now(), %s, 'test')",
        (run_date, dex_id, payload["id"], Jsonb(payload)),
    )
    conn.commit()
