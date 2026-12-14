"""Tests for the dashboard's display helpers (viz/src/helpers.py). No database or Streamlit needed."""

from types import SimpleNamespace

import pandas as pd
import pytest

from helpers import GREEN, RED, card_meta, pct_badge, show, tier_edges, tier_of, times_badge


# --------------------------------------------------------------------------- #
# show: missing values become "–"
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("value", [None, float("nan"), "None"])
def test_show_missing_values_become_a_dash(value):
    # "None" is the text TCGdex writes as the rarity of cards without a rarity symbol
    assert show(value) == "–"


@pytest.mark.parametrize("value, expected", [("Rare", "Rare"), (120, "120"), (0, "0"), ("", "")])
def test_show_keeps_real_values(value, expected):
    # 0 and "" are real values, not missing ones
    assert show(value) == expected


# --------------------------------------------------------------------------- #
# card_meta: "Set · Rarity" under a card's name
# --------------------------------------------------------------------------- #
def test_card_meta_with_rarity():
    card = SimpleNamespace(set_name="Plasma Blast", rarity="Ultra Rare")
    assert card_meta(card) == "Plasma Blast · Ultra Rare"


@pytest.mark.parametrize("rarity", [None, "None", float("nan")])
def test_card_meta_without_rarity_shows_only_the_set(rarity):
    card = SimpleNamespace(set_name="SM Black Star Promos", rarity=rarity)
    assert card_meta(card) == "SM Black Star Promos"


def test_card_meta_escapes_html():
    # the text goes into HTML with unsafe_allow_html, so it must not be able to add tags
    card = SimpleNamespace(set_name="<b>Set</b>", rarity="Rare & Holo")
    assert card_meta(card) == "&lt;b&gt;Set&lt;/b&gt; · Rare &amp; Holo"


# --------------------------------------------------------------------------- #
# pct_badge: stock market change
# --------------------------------------------------------------------------- #
def test_pct_badge_rise_is_green_with_up_arrow():
    html = pct_badge(12.345)
    assert "▲ 12.3%" in html and GREEN[0] in html


def test_pct_badge_fall_is_red_with_down_arrow_and_no_minus_sign():
    html = pct_badge(-7.25)
    assert "▼ 7.2%" in html and RED[0] in html
    assert "-" not in html.split(">")[1]  # the arrow already says it fell


def test_pct_badge_no_change_counts_as_up():
    assert "▲ 0.0%" in pct_badge(0.0)


# --------------------------------------------------------------------------- #
# times_badge: real price against the model's prediction
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "ratio, text, colour",
    [
        (3.4, "× 3.4", RED),         # pricier than expected
        (2001.0, "× 2,001", RED),    # big ratios without decimals, with a thousands separator
        (0.25, "÷ 4.0", GREEN),      # cheaper than expected: shown as a division
        (0.05, "÷ 20", GREEN),
        (1.0, "× 1.0", RED),         # exactly as expected
    ],
)
def test_times_badge(ratio, text, colour):
    html = times_badge(ratio)
    assert text in html and colour[0] in html


# --------------------------------------------------------------------------- #
# tier_edges / tier_of: colour tiers of the Pokédex of value
# --------------------------------------------------------------------------- #
def test_tiers_split_values_into_equal_groups():
    values = pd.Series(range(1, 101), dtype=float)  # 1..100
    edges = tier_edges(values, 5)
    assert len(edges) == 4
    tiers = values.apply(tier_of, edges=edges)
    assert sorted(tiers.unique()) == [0, 1, 2, 3, 4]
    assert tiers.value_counts().tolist() == [20] * 5  # 20 values in each tier


def test_tiers_handle_skewed_prices():
    # most Pokémon are cheap and a few are very expensive: every tier still gets used
    values = pd.Series([0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.8, 1.0, 50.0, 500.0])
    tiers = values.apply(tier_of, edges=tier_edges(values))
    assert tiers.min() == 0 and tiers.max() == 4
    assert tiers.is_monotonic_increasing  # a higher price never gets a lower tier


def test_tier_of_edges():
    edges = [1.0, 2.0, 3.0, 4.0]
    assert tier_of(0.5, edges) == 0
    assert tier_of(1.0, edges) == 0  # a value on an edge stays in the lower tier
    assert tier_of(4.5, edges) == 4
