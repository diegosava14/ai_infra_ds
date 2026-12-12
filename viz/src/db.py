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


# --------------------------------------------------------------------------- #
# Pokémon stock market (gold.price_evolution)
# --------------------------------------------------------------------------- #
# What a card's price today is compared with. Cardmarket's own 30- and 7-day averages
# work from the first run; the previous day we have needs at least two runs per card.
# The keys map to fixed column names, so no user text ever reaches the SQL.
BASES = {
    "30-day average": "pct_vs_avg30",
    "7-day average": "pct_vs_avg7",
}

# Rankings leave out cards where a few odd sales distort the price (is_outlier) and
# very cheap cards, where a few cents already look like a huge percentage.
_MARKET = """
    FROM gold.price_evolution
    WHERE price_date = (SELECT max(price_date) FROM gold.price_evolution)
      AND NOT is_outlier
      AND price_eur >= %s
      AND {pct} IS NOT NULL
"""


def market_summary(basis: str, min_price: float) -> pd.Series:
    """How the whole market moved: cards up / down / flat and the median change."""
    pct = BASES[basis]
    df = query(
        f"""
        SELECT max(price_date)                                         AS price_date,
               count(*)                                                AS cards,
               count(*) FILTER (WHERE {pct} > 0)                       AS up,
               count(*) FILTER (WHERE {pct} < 0)                       AS down,
               percentile_cont(0.5) WITHIN GROUP (ORDER BY {pct})::float8 AS median_pct
        {_MARKET.format(pct=pct)}
        """,
        (min_price,),
    )
    return df.iloc[0]


def movers(basis: str, min_price: float, n: int, rising: bool) -> pd.DataFrame:
    """The n cards whose price rose (or fell) the most against the chosen basis."""
    pct = BASES[basis]
    avg = {"pct_vs_avg30": "avg30_eur", "pct_vs_avg7": "avg7_eur"}[pct]
    order = "DESC" if rising else "ASC"
    return query(
        f"""
        SELECT card_id, name, set_name, rarity, image_url,
               price_eur::float8 AS price_eur,
               {avg}::float8     AS reference_eur,
               {pct}::float8     AS pct
        {_MARKET.format(pct=pct)}
        ORDER BY {pct} {order}, card_id
        LIMIT %s
        """,
        (min_price, n),
    )
