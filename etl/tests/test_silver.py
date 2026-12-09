from datetime import date
from decimal import Decimal

from psycopg.types.json import Jsonb

from stages import silver
from tests.conftest import insert_bronze_card, make_card

DAY1, DAY2 = "2026-12-08", "2026-12-09"

CM = {"cardmarket": {"unit": "EUR", "avg": 28.31, "low": 6, "trend": 28.44, "avg1": 39.72, "avg7": 26.94,
      "avg30": 26.43, "avg-holo": None, "low-holo": None, "trend-holo": 9.06, "avg1-holo": 9,
      "avg7-holo": 7.43, "avg30-holo": 7.16}}
CM_NO_HOLO = {"cardmarket": {**CM["cardmarket"], "trend-holo": None, "avg1-holo": None,
              "avg7-holo": None, "avg30-holo": None}}
TCP = {"tcgplayer": {"unit": "USD", "updated": "x",
       "holofoil": {"productId": 1, "lowPrice": 25.5, "midPrice": 33.41, "highPrice": 129.99, "marketPrice": 32.11},
       "reverse-holofoil": {"productId": 2, "lowPrice": None, "midPrice": None, "highPrice": None,
                            "marketPrice": None}}}


def rows(conn, query, params=()):
    return conn.execute(query, params).fetchall()


def count(conn, table):
    return conn.execute(f"SELECT count(*) FROM silver.{table}").fetchone()[0]


def price(conn, card_id, variant, column, day=DAY2):
    return conn.execute(
        f"SELECT {column} FROM silver.card_prices WHERE card_id = %s AND variant = %s AND price_date = %s",
        (card_id, variant, day),
    ).fetchone()[0]


def has_price(conn, card_id):
    return conn.execute("SELECT has_price FROM silver.cards WHERE card_id = %s", (card_id,)).fetchone()[0]


def test_multi_pokemon_card_deduplicated(conn, settings):
    card = make_card("sm10-120", name="Lucario & Melmetal GX", dex_ids=[448, 809], pricing=CM)
    insert_bronze_card(conn, DAY2, 448, card)
    insert_bronze_card(conn, DAY2, 809, card)

    silver.run(settings, DAY2)

    assert count(conn, "cards") == 1
    assert rows(conn, "SELECT card_id, dex_id FROM silver.card_pokemon ORDER BY dex_id") == [
        ("sm10-120", 448), ("sm10-120", 809)]
    assert rows(conn, "SELECT dex_id FROM silver.pokemon ORDER BY dex_id") == [(448,), (809,)]
    assert count(conn, "card_prices") == 2


def test_cardmarket_normal_and_holo(conn, settings):
    insert_bronze_card(conn, DAY2, 448, make_card("a-1", pricing=CM))

    silver.run(settings, DAY2)

    normal = rows(conn, "SELECT market, currency, low, trend, avg1, avg7, avg30, mid, high, market_price "
                        "FROM silver.card_prices WHERE variant = 'normal'")
    assert normal == [("cardmarket", "EUR", Decimal("6"), Decimal("28.44"), Decimal("39.72"),
                       Decimal("26.94"), Decimal("26.43"), None, None, None)]
    assert price(conn, "a-1", "holo", "trend") == Decimal("9.06")
    assert price(conn, "a-1", "holo", "avg7") == Decimal("7.43")
    assert price(conn, "a-1", "holo", "low") is None


def test_holo_skipped_when_all_holo_null(conn, settings):
    insert_bronze_card(conn, DAY2, 448, make_card("a-1", pricing=CM_NO_HOLO))

    silver.run(settings, DAY2)

    assert rows(conn, "SELECT variant FROM silver.card_prices") == [("normal",)]


def test_tcgplayer_one_row_per_variant(conn, settings):
    insert_bronze_card(conn, DAY2, 448, make_card("a-1", pricing=TCP))

    silver.run(settings, DAY2)

    assert rows(conn, "SELECT market, variant, currency, low, mid, high, market_price, trend "
                      "FROM silver.card_prices") == [
        ("tcgplayer", "holofoil", "USD", Decimal("25.5"), Decimal("33.41"), Decimal("129.99"),
         Decimal("32.11"), None)]


def test_pricing_missing_or_null(conn, settings):
    insert_bronze_card(conn, DAY2, 448, make_card("a-1", pricing="absent"))
    insert_bronze_card(conn, DAY2, 448, make_card("a-2", pricing=None))
    insert_bronze_card(conn, DAY2, 448, make_card("a-3", pricing={"cardmarket": None, **TCP}))

    silver.run(settings, DAY2)

    assert count(conn, "cards") == 3
    assert rows(conn, "SELECT card_id, count(*) FROM silver.card_prices GROUP BY card_id") == [("a-3", 1)]
    assert [has_price(conn, c) for c in ("a-1", "a-2", "a-3")] == [False, False, True]


def test_rerun_is_idempotent(conn, settings):
    card = make_card("sm10-120", dex_ids=[448, 809], pricing={**CM, **TCP})
    insert_bronze_card(conn, DAY2, 448, card)
    insert_bronze_card(conn, DAY2, 809, card)
    tables = ("pokemon", "sets", "cards", "card_pokemon", "card_prices")

    silver.run(settings, DAY2)
    first = [count(conn, t) for t in tables]
    silver.run(settings, DAY2)

    assert [count(conn, t) for t in tables] == first


def test_card_gains_price_later(conn, settings):
    insert_bronze_card(conn, DAY1, 448, make_card("a-1", name="Lucario", pricing="absent"))
    silver.run(settings, DAY1)
    assert has_price(conn, "a-1") is False

    insert_bronze_card(conn, DAY2, 448, make_card("a-1", name="Lucario NEW", pricing=CM))
    silver.run(settings, DAY2)

    assert rows(conn, "SELECT name, has_price, first_seen, last_seen FROM silver.cards") == [
        ("Lucario", True, date(2026, 12, 8), date(2026, 12, 9))]


def test_processes_missing_dates_and_force(conn, settings):
    insert_bronze_card(conn, DAY1, 448, make_card("a-1", pricing=CM_NO_HOLO))
    insert_bronze_card(conn, DAY2, 448, make_card("a-1", pricing=CM_NO_HOLO))

    result = silver.run(settings, DAY2)
    assert result["dates_processed"] == [DAY1, DAY2]
    assert rows(conn, "SELECT price_date FROM silver.card_prices ORDER BY 1") == [
        (date(2026, 12, 8),), (date(2026, 12, 9),)]

    conn.execute("UPDATE bronze.raw_cards SET payload = jsonb_set(payload, '{pricing,cardmarket,trend}', '2') "
                 "WHERE run_date = %s", (DAY1,))
    conn.commit()
    silver.run(settings, DAY2)
    assert price(conn, "a-1", "normal", "trend", DAY1) == Decimal("28.44")

    silver.run(settings, DAY2, force=True)
    assert price(conn, "a-1", "normal", "trend", DAY1) == Decimal("2")


def test_pokemon_name_filled_later(conn, settings):
    insert_bronze_card(conn, DAY2, 448, make_card("a-1"))

    silver.run(settings, DAY2)
    assert rows(conn, "SELECT name FROM silver.pokemon WHERE dex_id = 448") == [(None,)]

    species = {"id": 448, "names": [{"language": {"name": "ja"}, "name": "ルカリオ"},
                                    {"language": {"name": "en"}, "name": "Lucario"}]}
    conn.execute("INSERT INTO bronze.raw_pokemon (dex_id, fetched_at, payload) VALUES (448, now(), %s)",
                 (Jsonb(species),))
    conn.commit()
    silver.run(settings, DAY2)

    assert rows(conn, "SELECT name FROM silver.pokemon WHERE dex_id = 448") == [("Lucario",)]


IMG = "https://assets.tcgdex.net/en/dp/dp2/122"


def test_image_url_base_or_null(conn, settings):
    insert_bronze_card(conn, DAY2, 448, make_card("a-1", image=IMG))
    insert_bronze_card(conn, DAY2, 448, make_card("a-2"))             # no image key
    insert_bronze_card(conn, DAY2, 448, make_card("a-3", image=""))   # empty string

    silver.run(settings, DAY2)

    assert rows(conn, "SELECT card_id, image_url FROM silver.cards ORDER BY card_id") == [
        ("a-1", IMG), ("a-2", None), ("a-3", None)]


def test_image_url_filled_later_but_not_overwritten(conn, settings):
    insert_bronze_card(conn, DAY1, 448, make_card("a-1"))             # no image on day 1
    insert_bronze_card(conn, DAY1, 448, make_card("a-2", image=IMG))
    silver.run(settings, DAY1)

    insert_bronze_card(conn, DAY2, 448, make_card("a-1", image=IMG))
    insert_bronze_card(conn, DAY2, 448, make_card("a-2", image=IMG + "-changed"))
    silver.run(settings, DAY2)

    assert rows(conn, "SELECT card_id, image_url FROM silver.cards ORDER BY card_id") == [
        ("a-1", IMG), ("a-2", IMG)]


def test_types_and_hp_typed(conn, settings):
    insert_bronze_card(conn, DAY2, 448, make_card("a-1"))
    bare = make_card("a-2")
    del bare["hp"], bare["types"]
    insert_bronze_card(conn, DAY2, 448, bare)

    silver.run(settings, DAY2)

    assert rows(conn, "SELECT card_id, hp, types FROM silver.cards ORDER BY card_id") == [
        ("a-1", 120, ["Fighting"]), ("a-2", None, None)]
