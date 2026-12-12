"""Pokémon TCG dashboard (Streamlit). Reads only from the gold layer.

Card explorer: search a Gen 4 Pokémon, list its cards, click one to see it.

Run locally (with the db container up):  cd viz && uv run streamlit run src/app.py
"""

import pandas as pd
import psycopg
import streamlit as st

import db

st.set_page_config(
    page_title="Pokémon TCG prices", page_icon="🃏", layout="wide", initial_sidebar_state="collapsed"
)
st.title("Pokémon TCG prices")
st.caption("Generation 4 Pokémon cards and their prices · data from TCGdex and PokéAPI")

# --------------------------------------------------------------------------- #
# Checks: fail with a clear message instead of a stack trace
# --------------------------------------------------------------------------- #
try:
    db.query("SELECT 1")
except psycopg.OperationalError as exc:
    st.error("Can't connect to Postgres. Is the `db` container running? (`docker compose up -d db`)")
    st.code(str(exc))
    st.stop()

if not db.table_exists("gold.cards"):
    st.info("The gold layer is empty. Run the pipeline first: `docker compose run --rm etl`")
    st.stop()

with st.sidebar:
    info = db.conninfo()
    st.markdown(f"**Database:** `{info['dbname']}` on `{info['host']}:{info['port']}`")
    if st.button("Refresh data"):
        st.cache_data.clear()
        st.rerun()

def show(value) -> str:
    """A cell for display: '–' when missing (None or NaN; NaN is truthy, so `or` misses it)."""
    return "–" if value is None or (isinstance(value, float) and pd.isna(value)) else str(value)


tab_explorer, tab_prices, tab_ml = st.tabs(["Card explorer", "Price evolution", "Predictions"])

# --------------------------------------------------------------------------- #
# Card explorer (gold.cards)
# --------------------------------------------------------------------------- #
with tab_explorer:
    pokemon = db.gen4_pokemon()
    labels = {
        row.dex_id: f"#{row.dex_id} {row.pokemon}  ·  {row.n_cards} cards"
        for row in pokemon.itertuples()
    }
    # A selectbox you can type in: it works as a search bar and only offers Pokémon that exist
    dex_id = st.selectbox(
        "Search a Pokémon",
        options=list(labels),
        format_func=labels.get,
        index=None,
        placeholder="Type a name, e.g. Garchomp or Lucario",
    )

    if dex_id is None:
        st.caption(f"{len(pokemon)} Generation 4 Pokémon with cards")
    else:
        cards = db.cards_of(dex_id)
        # list | card image | card details, so everything fits on a laptop screen
        col_list, col_img, col_info = st.columns([6, 3, 2], gap="medium")

        with col_list:
            st.caption(f"{len(cards)} cards, most expensive first · click a row to see the card")
            event = st.dataframe(
                cards,
                key=f"cards_{dex_id}",  # new Pokémon -> new table -> no stale selection
                on_select="rerun",
                selection_mode="single-row",
                hide_index=True,
                width="stretch",
                height=560,
                column_order=["name", "set_name", "rarity", "price_eur", "price_usd"],
                column_config={
                    "name": st.column_config.TextColumn("Card", width="medium"),
                    "set_name": st.column_config.TextColumn("Set", width="medium"),
                    "rarity": st.column_config.TextColumn("Rarity", width="small"),
                    "price_eur": st.column_config.NumberColumn("EUR", format="%.2f €", width="small"),
                    "price_usd": st.column_config.NumberColumn("USD", format="$%.2f", width="small"),
                },
            )

        rows = event.selection.rows
        if not rows:
            col_img.info("Click a card in the list to see it here.")
        else:
            card = cards.iloc[rows[0]]
            with col_img:
                if pd.notna(card.image_url):
                    st.image(card.image_url, width="stretch")
                else:
                    st.warning("TCGdex has no image for this card.")
            with col_info:
                st.subheader(card["name"])
                st.metric("Cardmarket (EUR)", f"{card.price_eur:.2f} €" if pd.notna(card.price_eur) else "–")
                st.metric("TCGPlayer (USD)", f"${card.price_usd:.2f}" if pd.notna(card.price_usd) else "–")
                st.markdown(
                    f"**Set:** {show(card.set_name)}  \n"
                    f"**Rarity:** {show(card.rarity)}  \n"
                    f"**Type:** {', '.join(card.types) if card.types else '–'}  \n"
                    f"**HP:** {show(int(card.hp)) if pd.notna(card.hp) else '–'}  \n"
                    f"**Stage:** {show(card.stage)}  \n"
                    f"**Prices from:** {card.price_date if pd.notna(card.price_date) else 'no price yet'}  \n"
                    f"**Card id:** `{card.card_id}`"
                )

# --------------------------------------------------------------------------- #
# Next: price evolution (gold.price_evolution) and model output
# --------------------------------------------------------------------------- #
with tab_prices:
    st.info("Coming next: price of a card over time, and the cards that rise or fall the most.")

with tab_ml:
    st.info("Coming next: the type classifier's results, once the model writes them to the database.")
