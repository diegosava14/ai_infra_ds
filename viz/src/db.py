"""Read-only access to the gold layer.

The dashboard reads ONLY from gold (medallion architecture: gold is the layer
shaped for the dashboard). Every query lives here, so app.py only draws.
"""

import os

import pandas as pd
import psycopg
import streamlit as st

GEN4 = (387, 493)  # National Pokédex numbers of Generation 4, the project's scope


def conninfo() -> dict:
    """Connection settings from environment variables (same names as the etl container)."""
    return {
        "host": os.getenv("POSTGRES_HOST", "localhost"),  # "db" inside Compose
        "port": int(os.getenv("POSTGRES_PORT", "5432")),
        "user": os.getenv("POSTGRES_USER", "tcg"),
        "password": os.getenv("POSTGRES_PASSWORD", "tcg"),
        "dbname": os.getenv("POSTGRES_DB", "tcg"),
    }


@st.cache_data(ttl=300, show_spinner=False)  # re-query at most every 5 minutes
def query(sql: str, params: tuple = ()) -> pd.DataFrame:
    """Run a SELECT and return the result as a DataFrame."""
    with psycopg.connect(**conninfo(), connect_timeout=5) as conn, conn.cursor() as cur:
        cur.execute(sql, params)
        columns = [c.name for c in cur.description]
        return pd.DataFrame(cur.fetchall(), columns=columns)


@st.cache_data(ttl=300, show_spinner=False)
def table_exists(qualified_name: str) -> bool:
    """True if e.g. 'gold.cards' exists (tables and materialized views)."""
    df = query("SELECT to_regclass(%s) IS NOT NULL AS ok", (qualified_name,))
    return bool(df.loc[0, "ok"])


# --------------------------------------------------------------------------- #
# Card explorer
# --------------------------------------------------------------------------- #
def gen4_pokemon() -> pd.DataFrame:
    """Gen 4 Pokémon that have at least one card, with how many cards each has.

    gold.cards has one row per card and the arrays dex_ids / pokemon (a Tag Team
    card shows two Pokémon), so they are unnested to get one row per Pokémon.
    """
    return query(
        """
        SELECT p.dex_id, p.name AS pokemon, count(*) AS n_cards
        FROM gold.cards AS c, unnest(c.dex_ids, c.pokemon) AS p(dex_id, name)
        WHERE p.dex_id BETWEEN %s AND %s
        GROUP BY p.dex_id, p.name
        ORDER BY p.dex_id
        """,
        GEN4,
    )


def cards_of(dex_id: int) -> pd.DataFrame:
    """Every card that shows this Pokémon, most expensive first (EUR, then USD)."""
    return query(
        """
        SELECT card_id, name, set_name, rarity, hp, types, stage,
               price_eur::float8 AS price_eur, price_usd::float8 AS price_usd,
               price_date, image_url
        FROM gold.cards
        WHERE %s = ANY (dex_ids)
        ORDER BY price_eur DESC NULLS LAST, price_usd DESC NULLS LAST, card_id
        """,
        (dex_id,),
    )
