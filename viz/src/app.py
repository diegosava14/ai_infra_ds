"""Pokémon TCG dashboard (Streamlit). Reads gold and the price model's output (ml schema).

Tabs: Pokédex of value, card explorer, stock market, price evolution, predictions.

Run locally (with the db container up):  cd viz && uv run streamlit run src/app.py
"""

from html import escape

import altair as alt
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

# Price model labels, used in the card explorer and the Predictions tab.
# One colour per label, from the palette and checked for colour blindness: green and ochre
# differ in lightness too, and "fair" is a neutral beige so the surprises stand out.
VALUATION = {  # label -> (colour, text shown)
    "underpriced": ("#356b2f", "Cheaper than expected"),
    "fair": ("#c9c2b1", "Fair"),
    "overpriced": ("#c27a18", "Pricier than expected"),
}


def show(value) -> str:
    """A cell for display: '–' when missing (None or NaN; NaN is truthy, so `or` misses it)."""
    return "–" if value is None or (isinstance(value, float) and pd.isna(value)) else str(value)


TAB_DEX, TAB_EXPLORER = "Pokédex of value", "Card explorer"
tab_dex, tab_explorer, tab_market, tab_prices, tab_ml = st.tabs(
    [TAB_DEX, TAB_EXPLORER, "Pokémon stock market", "Price evolution", "Predictions"],
    key="tab",
    on_change="rerun",  # tabs keep state, so a click in the Pokédex can open the card explorer
)

# --------------------------------------------------------------------------- #
# Pokédex of value (gold.pokemon_value): which Pokémon are worth the most?
# --------------------------------------------------------------------------- #
# 5 value tiers from cheap to valuable, from the palette (background, text)
TIERS = [("#ece7dc", "#1f2d1f"), ("#dfe3d3", "#1f2d1f"), ("#c5d0b4", "#1f2d1f"),
         ("#7c8f6a", "#f7f5ef"), ("#3e5c3b", "#f7f5ef")]
# view label -> (value column, cover prefix): each view shows the card that matches its number
DEX_METRICS = {
    "Typical card (median €)": ("median_eur", "typical"),
    "Most valuable card (max €)": ("max_eur", "top"),
}
PER_ROW = 7


def open_in_explorer(dex_id: int) -> None:
    """Button callback: switch to the card explorer with this Pokémon selected."""
    st.session_state["explorer_dex"] = dex_id
    st.session_state["tab"] = TAB_EXPLORER


def dex_tile(row, tier: int, metric: str, cover_kind: str) -> None:
    """One Pokédex square: cover card, number, name, value, coloured by its value tier.

    cover_kind is "typical" (card priced closest to the median) or "top" (most valuable).
    """
    image, card_name = row[f"{cover_kind}_image"], row[f"{cover_kind}_name"]
    bg, fg = TIERS[tier]
    if pd.notna(image):
        cover = (f'<img src="{image.replace("/high.png", "/low.webp")}" '
                 f'alt="{escape(card_name)}" title="{escape(card_name)}" '
                 'style="width:100%;aspect-ratio:63/88;object-fit:cover;border-radius:0.45rem;'
                 'box-shadow:0 2px 6px rgba(31,45,31,0.25)">')
    else:  # no card of this Pokémon has an image: keep the square the same size
        cover = ('<div style="width:100%;aspect-ratio:63/88;border-radius:0.45rem;'
                 'border:1px dashed #7c8f6a;display:flex;align-items:center;justify-content:center;'
                 'font-size:0.75rem;opacity:0.7">no image</div>')
    main = row[metric]
    other = row.max_eur if metric == "median_eur" else row.median_eur
    other_label = "top card" if metric == "median_eur" else "typical"
    # In the max view the price must belong to the card on screen. When it doesn't (the top card
    # has no image in TCGdex, or it's a card shared with other Pokémon), say which card it is.
    # Every tile in this view keeps room for two lines, so all squares stay the same height.
    note = ""
    if cover_kind == "top":
        text = ""
        if pd.notna(row.max_card_id) and row.max_card_id != row.top_card_id:
            why = "no image" if not row.max_card_has_image else "shared card"
            text = f"Top card: {escape(row.max_card_name)} ({why})"
        note = (f'<div style="font-size:0.68rem;font-style:italic;opacity:0.85;margin-top:0.2rem;'
                f'line-height:1.2;min-height:2.4em">{text}</div>')
    st.markdown(
        f"""
        <div style="background:{bg};color:{fg};border-radius:0.8rem;padding:0.55rem;
                    border:1px solid #d9d2c3;text-align:center">
          {cover}
          <div style="font-size:0.72rem;opacity:0.75;margin-top:0.35rem">#{row.dex_id}</div>
          <div style="font-weight:700;line-height:1.15">{escape(row.pokemon)}</div>
          <div style="font-size:1.05rem;font-weight:700;margin-top:0.15rem">{main:,.2f} €</div>
          <div style="font-size:0.72rem;opacity:0.8">{other_label} {other:,.2f} € · {row.cards_priced} cards</div>
          {note}
        </div>
        """,
        unsafe_allow_html=True,
    )
    st.button("See cards", key=f"dex_{row.dex_id}", on_click=open_in_explorer,
              args=(int(row.dex_id),), width="stretch")


with tab_dex:
    st.markdown("#### Which Pokémon are worth the most?")
    st.caption(
        "Every Generation 4 Pokémon, shown with the card that matches the value you pick: "
        "the one priced closest to its median, or its most valuable one. "
        "Colour = value tier among the 107 Pokémon. Click *See cards* to open its cards."
    )
    dex = db.pokedex()

    c_metric, c_sort = st.columns([3, 2])
    metric_label = c_metric.radio("Value", list(DEX_METRICS), horizontal=True,
                                  help="Median: what a typical card of this Pokémon costs. "
                                       "Max: its single most expensive card.")
    metric, cover_kind = DEX_METRICS[metric_label]
    order = c_sort.radio("Order", ["Pokédex number", "Most valuable first"], horizontal=True)

    # Tiers by quintile: prices are very skewed (most Pokémon have a median under 2 €),
    # so equal-width bins would paint almost every square the same colour
    edges = dex[metric].quantile([0.2, 0.4, 0.6, 0.8]).tolist()
    dex["tier"] = dex[metric].apply(lambda v: sum(v > e for e in edges))

    # Headline numbers
    top_median = dex.loc[dex.median_eur.idxmax()]
    top_max = dex.loc[dex.max_eur.idxmax()]
    m1, m2, m3 = st.columns(3)
    m1.metric("Highest typical card", f"{top_median.pokemon}", f"median {top_median.median_eur:.2f} €",
              delta_color="off", delta_arrow="off")
    m2.metric("Most expensive single card", f"{top_max.pokemon}", f"{top_max.max_eur:,.2f} €",
              delta_color="off", delta_arrow="off")
    m3.metric("Typical Gen 4 Pokémon", f"{dex.median_eur.median():.2f} €", "median of the medians",
              delta_color="off", delta_arrow="off")

    # Legend: what each colour means
    bounds = [dex[metric].min(), *edges, dex[metric].max()]
    legend = "".join(
        f"<span style='background:{bg};color:{fg};padding:0.15rem 0.55rem;border-radius:0.4rem;"
        f"margin-right:0.35rem;font-size:0.8rem;border:1px solid #d9d2c3'>"
        f"{bounds[i]:,.2f}–{bounds[i + 1]:,.2f} €</span>"
        for i, (bg, fg) in enumerate(TIERS)
    )
    st.markdown(f"<div style='margin:0.3rem 0 0.9rem'>{legend}</div>", unsafe_allow_html=True)

    shown = dex.sort_values(metric, ascending=False) if order == "Most valuable first" else dex
    rows = [shown.iloc[i:i + PER_ROW] for i in range(0, len(shown), PER_ROW)]
    for chunk in rows:
        cols = st.columns(PER_ROW, gap="small")
        for col, (_, row) in zip(cols, chunk.iterrows()):
            with col:
                dex_tile(row, int(row.tier), metric, cover_kind)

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
        key="explorer_dex",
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
                pred = db.card_prediction(card.card_id)
                if pred is not None:  # the price model's view of this card (see the Predictions tab)
                    colour, label = VALUATION[pred.valuation]
                    st.markdown(
                        f"**Model expects:** {pred.predicted_eur:,.2f} €  \n"
                        f"<span style='border-left:4px solid {colour};padding-left:0.4rem'>{label}</span>",
                        unsafe_allow_html=True,
                    )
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

# --------------------------------------------------------------------------- #
# Price model (ml.model_runs, ml.predictions): what makes a card expensive?
# --------------------------------------------------------------------------- #
OVER, UNDER = ("#8a5410", "#f6ead6"), ("#356b2f", "#e4e8dc")  # badge text, background


def times_badge(ratio: float) -> str:
    """How many times the real price is over (or under) the predicted one, e.g. ×12.3 or ÷8.1."""
    fg, bg = OVER if ratio >= 1 else UNDER
    times = ratio if ratio >= 1 else 1 / ratio
    times_txt = f"{times:,.0f}" if times >= 10 else f"{times:.1f}"  # ×2,001 but ×3.4
    text = f"× {times_txt}" if ratio >= 1 else f"÷ {times_txt}"
    return (
        f"<span style='color:{fg};background:{bg};padding:0.15rem 0.5rem;"
        f"border-radius:0.5rem;font-weight:700;white-space:nowrap'>{text}</span>"
    )


def surprise_row(rank: int, card) -> None:
    """One card the model can't explain: thumbnail, card, real vs expected price."""
    with st.container(border=True):
        img, text, value = st.columns([1, 4, 2], vertical_alignment="center")
        if pd.notna(card.image_url):
            img.image(card.image_url.replace("/high.png", "/low.webp"), width="stretch")
        else:  # keep the row's shape when TCGdex has no image
            img.markdown(
                "<div style='aspect-ratio:63/88;border:1px dashed #7c8f6a;border-radius:0.3rem;"
                "display:flex;align-items:center;justify-content:center;font-size:0.65rem;opacity:0.7;"
                "text-align:center'>no image</div>",
                unsafe_allow_html=True,
            )
        text.markdown(
            f"**{rank}. {escape(card['name'])}**  \n"
            f"<span style='opacity:0.7;font-size:0.85rem'>{escape(card.set_name)} · {show(card.rarity)}</span>",
            unsafe_allow_html=True,
        )
        value.markdown(
            f"<div style='text-align:right'>{times_badge(card.ratio)}<br>"
            f"<span style='font-size:0.95rem;font-weight:600'>{card.actual_eur:,.2f} €</span><br>"
            f"<span style='opacity:0.6;font-size:0.8rem;white-space:nowrap'>expected {card.predicted_eur:,.2f} €</span></div>",
            unsafe_allow_html=True,
        )


def actual_vs_predicted(df: pd.DataFrame) -> alt.LayerChart:
    """Scatter of real vs predicted price (log-log) with the 'fair' band: y = x, 2x and x/2."""
    lo = max(0.01, min(df.actual_eur.min(), df.predicted_eur.min()))
    hi = max(df.actual_eur.max(), df.predicted_eur.max())
    xs = [lo, hi]
    guides = pd.DataFrame(
        [{"x": x, "y": x * k, "line": name} for k, name in [(1, "same price"), (2, "2× expected"), (0.5, "½ expected")] for x in xs]
    )
    scale = alt.Scale(type="log", domain=[lo, hi], nice=False)
    # one grid line and label per power of ten: the default log axis draws a dense mesh
    ticks = [v for v in [0.01, 0.1, 1, 10, 100, 1000, 10000] if lo <= v <= hi]
    axis = dict(values=ticks, format="~g")
    lines = (
        alt.Chart(guides)
        .mark_line(strokeWidth=1.5, color="#7c8f6a")
        .encode(
            x=alt.X("x:Q", scale=scale),
            y=alt.Y("y:Q", scale=scale),
            detail="line:N",
            strokeDash=alt.condition(alt.datum.line == "same price", alt.value([1, 0]), alt.value([5, 4])),
        )
    )
    order = list(VALUATION)
    points = (
        alt.Chart(df.assign(label=df.valuation.map(lambda v: VALUATION[v][1])))
        .mark_circle(size=46, opacity=0.8, stroke="#f7f5ef", strokeWidth=1)
        .encode(
            x=alt.X("predicted_eur:Q", scale=scale, axis=alt.Axis(**axis), title="Price the model expects (€, log scale)"),
            y=alt.Y("actual_eur:Q", scale=scale, axis=alt.Axis(**axis), title="Real price (€, log scale)"),
            color=alt.Color(
                "label:N",
                scale=alt.Scale(domain=[VALUATION[v][1] for v in order], range=[VALUATION[v][0] for v in order]),
                legend=alt.Legend(title=None, orient="top"),
            ),
            # draw "fair" first, so the surprises sit on top
            order=alt.Order("rank:Q"),
            tooltip=[
                alt.Tooltip("name:N", title="Card"),
                alt.Tooltip("set_name:N", title="Set"),
                alt.Tooltip("rarity:N", title="Rarity"),
                alt.Tooltip("actual_eur:Q", title="Real €", format=",.2f"),
                alt.Tooltip("predicted_eur:Q", title="Expected €", format=",.2f"),
                alt.Tooltip("ratio:Q", title="Real / expected", format=",.2f"),
            ],
        )
        .transform_calculate(rank="datum.valuation == 'fair' ? 0 : 1")
    )
    return (
        alt.layer(lines, points)
        .properties(height=520)
        .configure_axis(grid=True, gridColor="#ece7dc", domainColor="#d9d2c3", tickColor="#d9d2c3",
                        labelColor="#1f2d1f", titleColor="#1f2d1f")
        .configure_view(stroke=None)
    )


with tab_ml:
    st.markdown("#### What makes a card expensive?")
    run = db.latest_model_run()
    if run is None:
        st.info(
            "The price model hasn't run yet. Run the whole pipeline with `docker compose up -d --build`, "
            "or only the model with `docker compose run --rm --no-deps model`."
        )
    else:
        st.caption(
            "Boris's price model predicts what a card should cost from what it is (rarity, set, age, "
            "Pokémon, print…) and compares it with its real Cardmarket price. Each card is predicted by "
            "a model that never saw its price."
        )

        # ① How much can we trust it?
        m1, m2, m3, m4 = st.columns(4)
        m1.metric("Price explained (R²)", f"{run.r2_log:.2f}", f"rarity alone: {run.baseline_r2_log:.2f}",
                  delta_color="off", delta_arrow="off",
                  help="Share of the variation in (log) price the model explains. The baseline predicts "
                       "every card at the typical price of its rarity.")
        m2.metric("Within 2× of the real price", f"{run.within_2x:.0%}", "of the cards",
                  delta_color="off", delta_arrow="off")
        m3.metric("Typical error", f"{run.median_abs_eur:.2f} €", "median, in euros",
                  delta_color="off", delta_arrow="off")
        m4.metric("Model", run.model_version, f"{run.cards_used:,} cards · {run.trained_at:%d %b %Y}",
                  delta_color="off", delta_arrow="off")

        # ② Real vs expected price
        preds = db.predictions(run.model_version)
        st.altair_chart(actual_vs_predicted(preds), width="stretch")
        counts = preds.valuation.value_counts()
        st.caption(
            f"Each dot is a card. On the solid line the real price is exactly what the model expects; "
            f"between the dashed lines (half to double) it counts as fair: {counts.get('fair', 0):,} cards. "
            f"Above: {counts.get('overpriced', 0):,} pricier than expected. "
            f"Below: {counts.get('underpriced', 0):,} cheaper than expected."
        )

        # ③ The cards the model can't explain
        st.markdown("##### The surprises: prices that rarity and set don't explain")
        c_min, c_n = st.columns([3, 1])
        min_price = c_min.select_slider(
            "Only cards worth at least (real or expected price)",
            options=[0.5, 1, 2, 5, 10, 20, 50],
            value=5,
            format_func=lambda v: f"{v:g} €",
            key="ml_min_price",
            help="Cheap cards make huge ratios for a few cents, so they are left out.",
        )
        n = c_n.selectbox("Show", [5, 10, 20], index=1, format_func=lambda v: f"Top {v}", key="ml_n")
        col_over, col_under = st.columns(2, gap="large")
        for col, over, title in [(col_over, True, "Pricier than expected"),
                                 (col_under, False, "Cheaper than expected")]:
            with col:
                st.markdown(f"###### {title}")
                rows = db.surprises(run.model_version, min_price, n, over)
                if rows.empty:
                    st.info("No cards match this filter.")
                for rank, (_, card) in enumerate(rows.iterrows(), 1):
                    surprise_row(rank, card)
        st.caption(
            "These aren't buying tips: the model can't see the artwork or the story of a card, so a "
            "special promo or an alternate-art version looks like any other card to it. Left out: prices "
            "flagged as outliers in gold. Some cards share a Cardmarket product in TCGdex, so their euro "
            "price may belong to another card."
        )
