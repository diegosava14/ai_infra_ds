"""Tests for the price model's data handling (src/price.py). No database needed: fake cards."""

from datetime import date

import numpy as np
import pandas as pd
import pytest

import price


def card_row(card_id, **overrides) -> dict:
    """One row as CARDS_QUERY returns it."""
    row = {
        "card_id": card_id, "name": "Turtwig", "set_id": "pl2", "set_name": "Rising Rivals",
        "rarity": "Common", "types": ["Grass"], "stage": "Basic", "hp": 90, "dex_ids": [387],
        "price_date": date(2026, 12, 12), "latest_eur": 0.45, "target_eur": 0.35, "price_days": 2,
        "is_outlier": False, "latest_usd": 0.50,
    }
    row.update(overrides)
    return row


def payload(local_id="85", official=111, **overrides) -> dict:
    """A bronze card payload with the fields the model reads."""
    data = {
        "localId": local_id,
        "set": {"cardCount": {"total": 120, "official": official}},
        "retreat": 3,
        "attacks": [{"cost": ["Grass", "Colorless", "Colorless"], "damage": 30},
                    {"cost": ["Grass"], "damage": "20+"}],
        "abilities": [{"name": "Overgrow"}],
        "variants": {"normal": True, "reverse": True, "holo": False, "firstEdition": False},
    }
    data.update(overrides)
    return data


# --------------------------------------------------------------------------- #
# Small helpers
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("value, expected", [
    (30, 30), ("30+", 30), ("20×", 20), ("", 0), (None, 0),
])
def test_parse_damage(value, expected):
    assert price.parse_damage(value) == expected


@pytest.mark.parametrize("set_id, series, year", [
    ("swsh12pt5", "swsh", 2020),
    ("xyp", "xy", 2014),          # promo series takes its series' year
    ("tk-dp-l", "tk", 2010),
    ("2021swsh", "mcdonalds", 2021),
    ("30th", "30th", 2026),
    ("30th-c", "30th", 2026),
])
def test_set_series(set_id, series, year):
    assert price.set_series(set_id) == (series, year)


def test_set_series_unknown_has_no_year():
    series, year = price.set_series("zzz9")
    assert series == "zzz" and np.isnan(year)


@pytest.mark.parametrize("usd, eur, expected", [
    (514.27, 564.67, True),    # Palkia-EX: a real jump, both markets agree
    (6.48, 75.24, False),      # USD far below: the EUR price is an odd sale
    (None, 10.0, False),       # no USD price: nothing confirms it
    (1.0, 0, False),
])
def test_usd_confirms(usd, eur, expected):
    assert price.usd_confirms(usd, eur) is expected


def test_valuation_thresholds():
    labels = price.valuation([2.5, 2.0, 1.0, 0.5, 0.4])
    assert list(labels) == ["overpriced", "fair", "fair", "fair", "underpriced"]


# --------------------------------------------------------------------------- #
# Feature table
# --------------------------------------------------------------------------- #
def test_build_table_features():
    cards = pd.DataFrame([
        card_row("pl2-85"),
        card_row("pl2-120", dex_ids=[483, 484], rarity="Secret Rare"),   # two Pokémon, numbered 120/111
    ])
    payloads = {"pl2-85": payload(), "pl2-120": payload(local_id="120")}
    species = {387: (False, False), 483: (True, False), 484: (True, False)}

    df = price.build_table(cards, payloads, species).set_index("card_id")

    turtwig = df.loc["pl2-85"]
    assert turtwig["price_eur"] == 0.35            # the target is the median, not the latest price
    assert turtwig["latest_eur"] == 0.45
    assert turtwig["max_damage"] == 30
    assert turtwig["total_attack_cost"] == 4
    assert turtwig["n_abilities"] == 1
    assert turtwig["secret_number"] == 0
    assert turtwig["is_legendary"] == 0
    assert turtwig["era_year"] == 2009

    secret = df.loc["pl2-120"]
    assert secret["secret_number"] == 1
    assert secret["n_pokemon"] == 2
    assert secret["is_legendary"] == 1
    assert secret["pokemon"] == "483"               # first Pokémon on the card

    for col in price.CATEGORICAL:
        assert df[col].dtype == "category"


def test_outliers_left_out_unless_usd_confirms():
    cards = pd.DataFrame([
        card_row("normal"),
        card_row("odd-sale", is_outlier=True, latest_eur=75.24, latest_usd=6.48),
        card_row("real-jump", is_outlier=True, latest_eur=564.67, latest_usd=514.27),
    ])
    df = price.build_table(cards, {}, {}).set_index("card_id")
    assert df.loc["normal", "used_in_training"]
    assert not df.loc["odd-sale", "used_in_training"]
    assert df.loc["real-jump", "used_in_training"]


def test_card_missing_from_bronze_still_gets_a_row():
    df = price.build_table(pd.DataFrame([card_row("no-payload")]), {}, {})
    assert len(df) == 1 and df.loc[0, "n_attacks"] == 0


def test_build_table_rejects_duplicate_cards():
    cards = pd.DataFrame([card_row("pl2-85"), card_row("pl2-85")])
    with pytest.raises(RuntimeError, match="more than once"):
        price.build_table(cards, {}, {})


# --------------------------------------------------------------------------- #
# Metrics
# --------------------------------------------------------------------------- #
def test_metrics_perfect_and_off_by_3x():
    df = pd.DataFrame({"price_eur": [1.0, 10.0, 100.0]})
    perfect = price.metrics(df, np.log(df["price_eur"].to_numpy()))
    assert perfect["r2_log"] == pytest.approx(1.0)
    assert perfect["median_abs_eur"] == pytest.approx(0.0)
    assert perfect["within_2x"] == 1.0

    off = price.metrics(df, np.log(df["price_eur"].to_numpy() * 3))
    assert off["within_2x"] == 0.0
