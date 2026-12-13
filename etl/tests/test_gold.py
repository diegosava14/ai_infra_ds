from datetime import date
from decimal import Decimal as D

import pytest
from psycopg.types.json import Jsonb

from stages import gold, silver
from tests.conftest import insert_bronze_card, make_card

DAY1, DAY2, DAY4 = "2026-12-08", "2026-12-09", "2026-12-11"  # no run on the 10th


def cm(trend, avg7=None, **extra):
    """A Cardmarket pricing block (EUR)."""
    return {"cardmarket": {"unit": "EUR", "low": 1, "trend": trend, "avg1": trend,
                           "avg7": avg7 if avg7 is not None else trend, "avg30": trend, **extra}}


def tcp(**variants):
    """A TCGPlayer pricing block (USD): variant=market price."""
    return {"tcgplayer": {"unit": "USD", **{v: {"marketPrice": p} for v, p in variants.items()}}}


def add_species(conn, dex_id, name):
    conn.execute("INSERT INTO bronze.raw_pokemon (dex_id, fetched_at, payload) VALUES (%s, now(), %s)",
                 (dex_id, Jsonb({"names": [{"language": {"name": "en"}, "name": name}]})))
    conn.commit()


def build(settings, day=DAY2):
    silver.run(settings, day)
    return gold.run(settings, day)


def rows(conn, query):
    return conn.execute(query).fetchall()


def test_price_evolution_compares_with_previous_available_day(conn, settings):
    insert_bronze_card(conn, DAY2, 448, make_card("a-1", pricing=cm(10)))
    insert_bronze_card(conn, DAY4, 448, make_card("a-1", pricing=cm(15, avg7=12)))

    build(settings, DAY4)

    assert rows(conn, "SELECT price_date, price_eur, prev_date, pct_vs_prev, pct_vs_avg7 "
                      "FROM gold.price_evolution ORDER BY price_date") == [
        (date(2026, 12, 9), D("10"), None, None, D("0.00")),
        (date(2026, 12, 11), D("15"), date(2026, 12, 9), D("50.00"), D("25.00"))]


def test_price_evolution_keeps_cards_with_one_market(conn, settings):
    insert_bronze_card(conn, DAY2, 448, make_card("eur", pricing=cm(10)))
    insert_bronze_card(conn, DAY2, 448, make_card("usd", pricing=tcp(normal=5)))
    insert_bronze_card(conn, DAY2, 448, make_card("none"))

    build(settings)

    assert rows(conn, "SELECT card_id, price_eur, price_usd, is_outlier FROM gold.price_evolution ORDER BY 1") == [
        ("eur", D("10"), None, False), ("usd", None, D("5"), False)]


def test_usd_price_is_the_cheapest_variant(conn, settings):
    pricing = {**cm(10), **tcp(**{"holofoil": 9, "reverse-holofoil": 4, "normal": 0})}
    insert_bronze_card(conn, DAY2, 448, make_card("a-1", pricing=pricing))

    build(settings)

    assert rows(conn, "SELECT price_usd, usd_variant FROM gold.price_evolution") == [
        (D("4"), "reverse-holofoil")]


def test_zero_prices_mean_no_data(conn, settings):
    insert_bronze_card(conn, DAY2, 448, make_card("a-1", pricing={**cm(0), **tcp(normal=5)}))
    insert_bronze_card(conn, DAY2, 448, make_card("a-2", pricing=cm(10, avg7=0)))

    build(settings)

    assert rows(conn, "SELECT card_id, price_eur, avg7_eur, pct_vs_avg7, is_outlier "
                      "FROM gold.price_evolution ORDER BY 1") == [
        ("a-1", None, None, None, False), ("a-2", D("10"), None, None, False)]


@pytest.mark.parametrize("trend, expected", [(21, True), (20, False), (5, False), (4, True)])
def test_outlier_is_more_than_double_or_less_than_half_avg7(conn, settings, trend, expected):
    insert_bronze_card(conn, DAY2, 448, make_card("a-1", pricing=cm(trend, avg7=10)))

    build(settings)

    assert rows(conn, "SELECT is_outlier FROM gold.price_evolution") == [(expected,)]


def test_cards_has_every_card_with_names_image_and_latest_price(conn, settings):
    add_species(conn, 448, "Lucario")
    tag = {"name": "Lucario & Melmetal GX", "dex_ids": [809, 448], "image": "https://x/sm10/120"}
    insert_bronze_card(conn, DAY1, 448, make_card("sm10-120", pricing=cm(10), **tag))
    insert_bronze_card(conn, DAY2, 448, make_card("sm10-120", pricing={**cm(12), **tcp(holofoil=14)}, **tag))
    insert_bronze_card(conn, DAY2, 448, make_card("a-1"))

    build(settings)

    assert rows(conn, "SELECT card_id, pokemon, dex_ids, set_name, image_url, has_price, "
                      "price_date, price_eur, price_usd FROM gold.cards ORDER BY 1") == [
        ("a-1", ["Lucario"], [448], "Set sv01", None, False, None, None, None),
        ("sm10-120", ["Lucario", "Pokédex #809"], [448, 809], "Set sv01", "https://x/sm10/120/high.png",
         True, date(2026, 12, 9), D("12"), D("14"))]


def test_pokemon_value_counts_tag_team_for_each_pokemon(conn, settings):
    add_species(conn, 448, "Lucario")
    add_species(conn, 809, "Melmetal")
    insert_bronze_card(conn, DAY2, 448, make_card("tag", dex_ids=[448, 809], pricing=cm(30)))
    insert_bronze_card(conn, DAY2, 448, make_card("a-1", pricing=cm(10)))
    insert_bronze_card(conn, DAY2, 448, make_card("a-2", pricing=cm(2)))
    insert_bronze_card(conn, DAY2, 448, make_card("usd", pricing=tcp(normal=99)))

    build(settings)

    assert rows(conn, "SELECT pokemon, cards_priced, total_eur, avg_eur, median_eur, max_eur, top_card_id "
                      "FROM gold.pokemon_value ORDER BY dex_id") == [
        ("Lucario", 3, D("42"), D("14.00"), D("10.00"), D("30"), "tag"),
        ("Melmetal", 1, D("30"), D("30.00"), D("30.00"), D("30"), "tag")]


def test_rerun_keeps_counts_and_other_gold_objects(conn, settings):
    insert_bronze_card(conn, DAY2, 448, make_card("a-1", pricing=cm(10)))
    first = build(settings)
    conn.execute("CREATE TABLE IF NOT EXISTS gold.someone_elses (x int)")
    conn.commit()

    assert build(settings) == first
    assert (first["cards"], first["price_evolution"], first["pokemon_value"]) == (1, 1, 1)
    assert rows(conn, "SELECT to_regclass('gold.someone_elses') IS NOT NULL") == [(True,)]


def test_empty_silver_gives_empty_views(conn, settings):
    result = build(settings)

    assert (result["cards"], result["price_evolution"], result["pokemon_value"]) == (0, 0, 0)


def test_check_unique_fails_naming_the_view(conn):
    conn.execute("CREATE TEMP VIEW dup AS SELECT 1 AS id UNION ALL SELECT 1")

    with pytest.raises(RuntimeError, match="dup.*id"):
        gold.check_unique(conn, "dup", "id")


def test_replaces_the_plain_views_of_the_first_gold_version(conn, settings):
    build(settings)
    conn.execute("DROP MATERIALIZED VIEW gold.pokemon_value, gold.cards, gold.price_evolution")
    conn.execute("CREATE VIEW gold.price_evolution AS SELECT 1 AS x")
    conn.execute("CREATE VIEW gold.cards AS SELECT * FROM gold.price_evolution")
    conn.execute("CREATE VIEW gold.pokemon_value AS SELECT * FROM gold.price_evolution")

    build(settings)

    assert rows(conn, "SELECT count(*) FROM pg_matviews WHERE schemaname = 'gold'") == [(3,)]


def test_cards_linked_to_the_same_cardmarket_product_are_flagged(conn, settings):
    insert_bronze_card(conn, DAY2, 448, make_card("twin-1", pricing=cm(10, idProduct=7)))
    insert_bronze_card(conn, DAY2, 448, make_card("twin-2", pricing=cm(10, idProduct=7)))
    insert_bronze_card(conn, DAY2, 448, make_card("same-price", pricing=cm(10, idProduct=8)))
    insert_bronze_card(conn, DAY2, 448, make_card("no-id-1", pricing=cm(10)))
    insert_bronze_card(conn, DAY2, 448, make_card("no-id-2", pricing=tcp(normal=5)))
    insert_bronze_card(conn, DAY2, 448, make_card("unpriced"))

    build(settings)

    flagged = {"twin-1": 7, "twin-2": 7}
    for view in ("price_evolution", "cards"):
        assert dict(rows(conn, f"SELECT card_id, cardmarket_id FROM gold.{view} WHERE is_shared_price")) == flagged
        assert rows(conn, f"SELECT count(*) FROM gold.{view} WHERE is_shared_price IS NULL") == [(0,)]
