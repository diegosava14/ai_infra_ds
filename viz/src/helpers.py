"""Small display helpers for the dashboard, without Streamlit or the database.

They live apart from app.py so the tests can import them (importing app.py would start the
whole dashboard). app.py does the drawing; this file only turns values into text and HTML.
"""

from html import escape

import pandas as pd

# Colours of the up / down badges (text, background), from the slides' palette
GREEN = ("#356b2f", "#e4e8dc")
RED = ("#a3221a", "#f2e0da")


def show(value) -> str:
    """A cell for display: '–' when missing (None or NaN; NaN is truthy, so `or` misses it).

    TCGdex also writes the text "None" as the rarity of cards without a rarity symbol
    (some promos and trainer kits), so that counts as missing too.
    """
    missing = value is None or value == "None" or (isinstance(value, float) and pd.isna(value))
    return "–" if missing else str(value)


def card_meta(card) -> str:
    """'Set · Rarity' under a card's name in the rankings, without the rarity when there is none."""
    rarity = show(card.rarity)
    return escape(card.set_name) + (f" · {escape(rarity)}" if rarity != "–" else "")


def badge(text: str, colours: tuple[str, str]) -> str:
    """A small coloured label, as used in the rankings."""
    fg, bg = colours
    return (
        f"<span style='color:{fg};background:{bg};padding:0.15rem 0.5rem;"
        f"border-radius:0.5rem;font-weight:700;white-space:nowrap'>{text}</span>"
    )


def pct_badge(pct: float) -> str:
    """A coloured ▲/▼ percentage, like a stock ticker: green when the price rose, red when it fell."""
    if pct >= 0:
        return badge(f"▲ {pct:.1f}%", GREEN)
    return badge(f"▼ {abs(pct):.1f}%", RED)


def times_badge(ratio: float) -> str:
    """How many times the real price is over (or under) the predicted one, e.g. × 12 or ÷ 8.1.

    Pricier than expected is red and cheaper is green, as in the Predictions chart.
    """
    times = ratio if ratio >= 1 else 1 / ratio
    times_txt = f"{times:,.0f}" if times >= 10 else f"{times:.1f}"  # × 2,001 but × 3.4
    if ratio >= 1:
        return badge(f"× {times_txt}", RED)
    return badge(f"÷ {times_txt}", GREEN)


def tier_edges(values: pd.Series, n_tiers: int = 5) -> list[float]:
    """Edges between value tiers, by quantile (for 5 tiers: the 20th, 40th, 60th and 80th percentiles).

    Prices are very skewed (most Pokémon have a median under 2 €), so equal-width bins would
    paint almost every square the same colour; quantiles put about as many Pokémon in each tier.
    """
    return values.quantile([i / n_tiers for i in range(1, n_tiers)]).tolist()


def tier_of(value: float, edges: list[float]) -> int:
    """The tier of a value: 0 (cheapest) to len(edges) (most valuable)."""
    return sum(value > e for e in edges)
