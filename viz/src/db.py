"""Read-only access to the gold layer and to the price model's output.

The dashboard reads the data from gold (medallion architecture: gold is the layer
shaped for the dashboard) and the model's results from the ml schema, which the
model container writes from gold. It never reads bronze or silver. Every query
lives here, so app.py only draws.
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


def pipeline_status() -> pd.Series:
    """What the dashboard is showing: latest price day, cards in gold and how many have a price."""
    return query(
        """
        SELECT (SELECT max(price_date) FROM gold.price_evolution) AS price_date,
               count(*)                                           AS cards,
               count(price_eur)                                   AS priced
        FROM gold.cards
        """
    ).iloc[0]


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


# --------------------------------------------------------------------------- #
# Pokédex of value (gold.pokemon_value + gold.cards)
# --------------------------------------------------------------------------- #
def pokedex() -> pd.DataFrame:
    """One row per Gen 4 Pokémon: its value on the latest day and a cover card for the grid.

    Values come from gold.pokemon_value (median EUR of its priced cards). Its max_eur
    includes prices gold flags as outliers (a few odd sales: Cherrim's would be 107 €
    instead of 9.70 €), so the max is recomputed from gold.price_evolution without them,
    as in the stock market.

    Each tile gets two covers, one per view: its most expensive card (top_*) and its
    typical card, the one whose price is closest to the median (typical_*). Both only
    use cards with an image and a normal price, preferring cards of that Pokémon alone
    so Tag Team cards don't repeat across tiles.
    """
    return query(
        """
        WITH value AS (
            SELECT dex_id, pokemon, cards_priced,
                   median_eur::float8 AS median_eur,
                   max_eur::float8    AS max_eur_raw
            FROM gold.pokemon_value
            WHERE price_date = (SELECT max(price_date) FROM gold.pokemon_value)
              AND dex_id BETWEEN %s AND %s
        ),
        max_clean AS (
            SELECT p.dex_id, max(pe.price_eur)::float8 AS max_eur
            FROM gold.price_evolution AS pe
            JOIN gold.cards AS c USING (card_id), unnest(c.dex_ids) AS p(dex_id)
            WHERE pe.price_date = (SELECT max(price_date) FROM gold.price_evolution)
              AND NOT pe.is_outlier
            GROUP BY p.dex_id
        ),
        candidates AS (  -- cards that can be a cover: with an image and a normal price
            SELECT p.dex_id, c.card_id, c.name, c.image_url, c.price_eur::float8 AS price_eur,
                   cardinality(c.dex_ids) > 1 AS shared  -- Tag Team card: several Pokémon
            FROM gold.cards AS c
            CROSS JOIN unnest(c.dex_ids) AS p(dex_id)
            LEFT JOIN gold.price_evolution AS pe
                   ON pe.card_id = c.card_id AND pe.price_date = c.price_date
            WHERE p.dex_id BETWEEN %s AND %s
              AND c.image_url IS NOT NULL
              AND NOT COALESCE(pe.is_outlier, false)
        ),
        top_card AS (  -- the card behind max_eur, with or without image
            SELECT DISTINCT ON (p.dex_id) p.dex_id, c.card_id, c.name,
                   c.image_url IS NOT NULL AS has_image
            FROM gold.price_evolution AS pe
            JOIN gold.cards AS c USING (card_id), unnest(c.dex_ids) AS p(dex_id)
            WHERE pe.price_date = (SELECT max(price_date) FROM gold.price_evolution)
              AND NOT pe.is_outlier AND pe.price_eur IS NOT NULL  -- DESC puts NULLs first
              AND p.dex_id BETWEEN %s AND %s
            ORDER BY p.dex_id, pe.price_eur DESC, c.card_id
        ),
        top_cover AS (  -- its most expensive card that can be a cover
            SELECT DISTINCT ON (dex_id) dex_id, card_id, name, image_url
            FROM candidates
            ORDER BY dex_id, shared, price_eur DESC NULLS LAST, card_id
        ),
        typical_cover AS (  -- the card whose price is closest to its median
            SELECT DISTINCT ON (k.dex_id) k.dex_id, k.card_id, k.name, k.image_url
            FROM candidates AS k JOIN value AS v USING (dex_id)
            WHERE k.price_eur IS NOT NULL
            ORDER BY k.dex_id, k.shared, abs(k.price_eur - v.median_eur), k.card_id
        )
        SELECT v.dex_id, v.pokemon, v.cards_priced, v.median_eur,
               COALESCE(m.max_eur, v.max_eur_raw) AS max_eur,  -- all its prices odd: keep gold's
               t.card_id AS top_card_id, t.name AS top_name, t.image_url AS top_image,
               -- when the cover isn't the card behind max_eur (no image, or a Tag Team card)
               r.card_id AS max_card_id, r.name AS max_card_name, r.has_image AS max_card_has_image,
               -- no priced card with an image: fall back to the top cover
               COALESCE(y.card_id, t.card_id)     AS typical_card_id,
               COALESCE(y.name, t.name)           AS typical_name,
               COALESCE(y.image_url, t.image_url) AS typical_image
        FROM value AS v
        LEFT JOIN max_clean AS m USING (dex_id)
        LEFT JOIN top_cover AS t USING (dex_id)
        LEFT JOIN top_card AS r USING (dex_id)
        LEFT JOIN typical_cover AS y USING (dex_id)
        ORDER BY v.dex_id
        """,
        GEN4 * 3,
    )


# --------------------------------------------------------------------------- #
# Price model (ml.model_runs + ml.predictions, written by the model container)
# --------------------------------------------------------------------------- #
def latest_model_run() -> pd.Series | None:
    """The most recent model run (one row per model_version), or None if the model never ran."""
    if not (table_exists("ml.model_runs") and table_exists("ml.predictions")):
        return None
    df = query(
        """
        SELECT model_version, trained_at, price_date, price_window_days, cards_used,
               cards_trained, r2_log::float8 AS r2_log, median_abs_eur::float8 AS median_abs_eur,
               within_2x::float8 AS within_2x, baseline_r2_log::float8 AS baseline_r2_log
        FROM ml.model_runs
        ORDER BY trained_at DESC
        LIMIT 1
        """
    )
    return None if df.empty else df.iloc[0]


def predictions(version: str) -> pd.DataFrame:
    """Every card the model priced, with what it is (from gold.cards): one row per card."""
    return query(
        """
        SELECT p.card_id, c.name, c.set_name, c.rarity, c.image_url,
               p.actual_eur::float8 AS actual_eur, p.predicted_eur::float8 AS predicted_eur,
               p.ratio::float8 AS ratio, p.valuation, p.is_outlier
        FROM ml.predictions AS p
        JOIN gold.cards AS c USING (card_id)
        WHERE p.model_version = %s
        """,
        (version,),
    )


def surprises(version: str, min_price: float, n: int, over: bool) -> pd.DataFrame:
    """Cards whose price the model explains worst: most over (or under) their predicted price.

    Leaves out prices gold flags as odd sales (is_outlier) and cheap cards, where a few cents
    make a huge ratio: either the real or the predicted price must reach min_price.
    """
    order = "DESC" if over else "ASC"  # fixed text, never user input
    return query(
        f"""
        SELECT p.card_id, c.name, c.set_name, c.rarity, c.image_url,
               p.actual_eur::float8 AS actual_eur, p.predicted_eur::float8 AS predicted_eur,
               p.ratio::float8 AS ratio
        FROM ml.predictions AS p
        JOIN gold.cards AS c USING (card_id)
        WHERE p.model_version = %s
          AND NOT p.is_outlier
          AND p.valuation = %s
          AND greatest(p.actual_eur, p.predicted_eur) >= %s
        ORDER BY p.ratio {order}, p.card_id
        LIMIT %s
        """,
        (version, "overpriced" if over else "underpriced", min_price, n),
    )


def card_prediction(card_id: str) -> pd.Series | None:
    """The latest model's prediction for one card, or None (no model yet, or a card without price)."""
    run = latest_model_run()
    if run is None:
        return None
    df = query(
        """
        SELECT predicted_eur::float8 AS predicted_eur, actual_eur::float8 AS actual_eur,
               ratio::float8 AS ratio, valuation
        FROM ml.predictions
        WHERE model_version = %s AND card_id = %s
        """,
        (run.model_version, card_id),
    )
    return None if df.empty else df.iloc[0]


# --------------------------------------------------------------------------- #
# Prices shared between cards (a TCGdex data issue)
# --------------------------------------------------------------------------- #
SHARED_MIN_EUR = 0.25  # below this, prices sit on Cardmarket's floor and coincide by chance


def shared_prices() -> dict[str, str]:
    """Cards whose Cardmarket price is really another card's: {card_id: 'the other card(s)'}.

    TCGdex sometimes links different cards to the same Cardmarket product, so they get the
    same euro price. gold doesn't keep the product id, but the copy is easy to spot: on the
    latest day the cards have exactly the same five Cardmarket figures (trend, low, 1-, 7- and
    30-day averages). Checked against the product ids in bronze on 2026-12-13: from 0.25 € up
    it finds all 109 cards that share a product, and no other card.
    """
    df = query(
        """
        WITH latest AS (
            SELECT pe.card_id, c.name, c.set_name,
                   pe.price_eur, pe.low_eur, pe.avg1_eur, pe.avg7_eur, pe.avg30_eur
            FROM gold.price_evolution AS pe
            JOIN gold.cards AS c USING (card_id)
            WHERE pe.price_date = (SELECT max(price_date) FROM gold.price_evolution)
              AND pe.price_eur >= %s
        )
        SELECT a.card_id, string_agg(b.name || ' (' || b.set_name || ')', ', ' ORDER BY b.card_id) AS twins
        FROM latest AS a
        JOIN latest AS b
          ON b.card_id <> a.card_id
         AND (b.price_eur, b.low_eur, b.avg1_eur, b.avg7_eur, b.avg30_eur)
           = (a.price_eur, a.low_eur, a.avg1_eur, a.avg7_eur, a.avg30_eur)
        GROUP BY a.card_id
        """,
        (SHARED_MIN_EUR,),
    )
    return dict(zip(df.card_id, df.twins))


# --------------------------------------------------------------------------- #
# How it works: a few live numbers about the pipeline (from gold and ml only)
# --------------------------------------------------------------------------- #
def pipeline_facts() -> pd.Series:
    """Size of what the pipeline has built: cards, Pokémon, days of prices, price rows."""
    return query(
        """
        SELECT (SELECT count(*) FROM gold.cards)                             AS cards,
               (SELECT count(DISTINCT dex_id) FROM gold.pokemon_value
                 WHERE dex_id BETWEEN %s AND %s)                              AS pokemon,
               (SELECT count(DISTINCT price_date) FROM gold.price_evolution)  AS price_days,
               (SELECT count(*) FROM gold.price_evolution)                    AS price_rows
        """,
        GEN4,
    ).iloc[0]
