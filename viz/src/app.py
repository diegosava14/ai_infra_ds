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


tab_explorer, tab_market, tab_prices, tab_ml = st.tabs(
    ["Card explorer", "Pokémon stock market", "Price evolution", "Predictions"]
)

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
# Pokémon stock market (gold.price_evolution): which cards are rising or falling?
# --------------------------------------------------------------------------- #
UP, DOWN = ("#3e5c3b", "#e4e8dc"), ("#a8743f", "#f6ead6")  # text, background (palette)


def pct_badge(pct: float) -> str:
    """A coloured ▲/▼ percentage, like a stock ticker."""
    fg, bg = UP if pct >= 0 else DOWN
    arrow = "▲" if pct >= 0 else "▼"
    return (
        f"<span style='color:{fg};background:{bg};padding:0.15rem 0.5rem;"
        f"border-radius:0.5rem;font-weight:700;white-space:nowrap'>{arrow} {abs(pct):.1f}%</span>"
    )


def mover_row(rank: int, card) -> None:
    """One line of a ranking: thumbnail, card, price now vs reference, change."""
    with st.container(border=True):
        img, text, change = st.columns([1, 4, 2], vertical_alignment="center")
        if pd.notna(card.image_url):
            # small image for the list: same TCGdex card, low-quality WebP
            img.image(card.image_url.replace("/high.png", "/low.webp"), width="stretch")
        text.markdown(
            f"**{rank}. {card['name']}**  \n"
            f"<span style='opacity:0.7;font-size:0.85rem'>{card.set_name} · {show(card.rarity)}</span>",
            unsafe_allow_html=True,
        )
        change.markdown(
            f"<div style='text-align:right'>{pct_badge(card.pct)}<br>"
            f"<span style='font-size:0.95rem;font-weight:600'>{card.price_eur:.2f} €</span>"
            f"<span style='opacity:0.6;font-size:0.8rem'> vs {card.reference_eur:.2f} €</span></div>",
            unsafe_allow_html=True,
        )


with tab_market:
    st.markdown("#### Which cards are rising or falling?")
    st.caption(
        "Today's Cardmarket price (trend, EUR) against the card's own average on Cardmarket. "
        "The averages come with every snapshot, so this works without waiting for days of history."
    )

    c_basis, c_min, c_n = st.columns([2, 2, 1])
    basis = c_basis.radio("Compare with", list(db.BASES), horizontal=True)
    min_price = c_min.select_slider(
        "Only cards worth at least",
        options=[0.5, 1, 2, 5, 10, 20, 50],
        value=1,
        format_func=lambda v: f"{v:g} €",
        help="Cheap cards jump a lot in % for a few cents, so they are left out of the rankings.",
    )
    n = c_n.selectbox("Show", [5, 10, 20], index=1, format_func=lambda v: f"Top {v}")

    summary = db.market_summary(basis, min_price)
    if not summary.cards:
        st.info("No priced cards match these filters.")
    else:
        m1, m2, m3, m4 = st.columns(4)
        m1.metric("Prices on", str(summary.price_date))
        m2.metric("Cards rising", f"▲ {summary.up}", f"{summary.up / summary.cards:.0%} of {summary.cards}", delta_color="off", delta_arrow="off")
        m3.metric("Cards falling", f"▼ {summary.down}", f"{summary.down / summary.cards:.0%} of {summary.cards}", delta_color="off", delta_arrow="off")
        m4.metric("Median change", f"{summary.median_pct:+.1f}%", f"vs {basis}", delta_color="off", delta_arrow="off")

        col_up, col_down = st.columns(2, gap="large")
        with col_up:
            st.markdown("##### ▲ Top risers")
            for rank, (_, card) in enumerate(db.movers(basis, min_price, n, rising=True).iterrows(), 1):
                mover_row(rank, card)
        with col_down:
            st.markdown("##### ▼ Top fallers")
            for rank, (_, card) in enumerate(db.movers(basis, min_price, n, rising=False).iterrows(), 1):
                mover_row(rank, card)

        st.caption(
            "Left out: cards flagged as outliers in gold (price more than double or less than half "
            "its 7-day average, usually a few odd sales) and cards below the minimum price."
        )

# --------------------------------------------------------------------------- #
# Next: price evolution (gold.price_evolution) and model output
# --------------------------------------------------------------------------- #
with tab_prices:
    st.info("Coming next: price of a card over time.")

with tab_ml:
    st.info("Coming next: the type classifier's results, once the model writes them to the database.")
