"""Pokémon TCG dashboard (Streamlit).

Skeleton: one tab per part of the pipeline. Tabs whose source tables don't
exist yet (gold, ML) show a placeholder until the other containers create them.

Run locally (with the db container up):  cd viz && uv run streamlit run src/app.py
"""

import psycopg
import streamlit as st

import db

st.set_page_config(page_title="Pokémon TCG prices", page_icon="🃏", layout="wide")
st.title("Pokémon TCG prices")
st.caption("Gen 4 cards and prices from TCGdex · bronze → silver → gold → ML")

# --------------------------------------------------------------------------- #
# Connection check: fail with a clear message instead of a stack trace
# --------------------------------------------------------------------------- #
try:
    db.query("SELECT 1")
except psycopg.OperationalError as exc:
    st.error(
        "Can't connect to Postgres. Is the `db` container running? "
        "(`docker compose up -d db`)"
    )
    st.code(str(exc))
    st.stop()

with st.sidebar:
    info = db.conninfo()
    st.markdown(f"**Database:** `{info['dbname']}` on `{info['host']}:{info['port']}`")
    if st.button("Refresh data"):
        st.cache_data.clear()
        st.rerun()

tab_pipeline, tab_cards, tab_prices, tab_ml = st.tabs(
    ["Pipeline", "Cards", "Price evolution", "Predictions"]
)

# --------------------------------------------------------------------------- #
# Pipeline: monitoring of the ETL runs (bronze.extraction_runs)
# --------------------------------------------------------------------------- #
with tab_pipeline:
    if not db.table_exists("bronze.extraction_runs"):
        st.info("No ETL runs yet. Run `docker compose run --rm etl` first.")
    else:
        runs = db.query(
            """
            SELECT started_at, run_date, dex_range, duration_seconds,
                   pokemon_written, pokemon_failed, cards_fetched, http_requests
            FROM bronze.extraction_runs
            ORDER BY started_at DESC
            """
        )
        last = runs.iloc[0] if len(runs) else None
        c1, c2, c3, c4 = st.columns(4)
        c1.metric("ETL runs", len(runs))
        c2.metric("Snapshots (days)", runs["run_date"].nunique())
        c3.metric("Cards in last run", int(last["cards_fetched"]) if last is not None else 0)
        c4.metric("Failures in last run", int(last["pokemon_failed"]) if last is not None else 0)
        st.dataframe(runs, hide_index=True, width="stretch")

# --------------------------------------------------------------------------- #
# Cards: explore the latest snapshot.
# TODO: read silver.cards / silver.card_prices once the transform stage exists.
# --------------------------------------------------------------------------- #
with tab_cards:
    if not db.table_exists("bronze.raw_cards"):
        st.info("No card data yet.")
    else:
        name = st.text_input("Search by card name", placeholder="e.g. Lucario")
        cards = db.query(
            """
            SELECT DISTINCT ON (card_id)
                   card_id,
                   payload->>'name'   AS name,
                   payload->'set'->>'name' AS set_name,
                   payload->>'rarity' AS rarity,
                   (payload->'pricing'->'tcgplayer'->'holofoil'->>'marketPrice')::float8
                       AS usd_holofoil_market
            FROM bronze.raw_cards
            WHERE run_date = (SELECT max(run_date) FROM bronze.raw_cards)
              AND payload->>'name' ILIKE %s
            ORDER BY card_id
            """,
            (f"%{name}%",),
        )
        st.caption(f"{len(cards)} cards in the latest snapshot (bronze, raw)")
        st.dataframe(
            cards.sort_values("usd_holofoil_market", ascending=False, na_position="last"),
            hide_index=True,
            width="stretch",
        )

# --------------------------------------------------------------------------- #
# Price evolution: needs gold tables (transform stage)
# --------------------------------------------------------------------------- #
with tab_prices:
    # TODO: agree the table name and columns with the transform stage
    if not db.table_exists("gold.price_evolution"):
        st.info("Waiting for the gold tables (transform stage).")
    else:
        st.write("TODO: line chart of price per card and date")

# --------------------------------------------------------------------------- #
# Predictions: needs the ML container's output
# --------------------------------------------------------------------------- #
with tab_ml:
    # TODO: agree the table name and columns with the ML stage
    if not db.table_exists("ml.predictions"):
        st.info("Waiting for the ML predictions.")
    else:
        st.write("TODO: predicted vs actual prices")
