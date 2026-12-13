"""Quality checks in silver: what is normalised, what is rejected and what is recorded."""

import pytest

from stages import silver
from tests.conftest import insert_bronze_card, make_card

DAY1, DAY2 = "2026-12-08", "2026-12-09"
REJECTED, NULLED = "card rejected", "value set to NULL"


def issues(conn):
    return conn.execute(
        "SELECT card_id, field, value, action FROM silver.quality_issues ORDER BY run_date, card_id, field"
    ).fetchall()


def card_ids(conn):
    return [c for (c,) in conn.execute("SELECT card_id FROM silver.cards ORDER BY 1")]


def cm(**fields):
    return {"cardmarket": {"unit": "EUR", "low": 1, "trend": 2, "avg1": 2, "avg7": 2, "avg30": 2, **fields}}


def test_clean_data_records_nothing(conn, settings):
    insert_bronze_card(conn, DAY2, 448, make_card("a-1", pricing=cm()))

    result = silver.run(settings, DAY2)

    assert issues(conn) == []
    assert (result["cards_rejected"], result["values_nulled"]) == (0, 0)


def test_text_is_trimmed_and_empty_text_is_null(conn, settings):
    card = make_card("a-1", name="  Lucario   ex ", rarity=" ", stage=" Basic", types=[" Fighting "])
    card["set"]["name"] = " Set  one "
    insert_bronze_card(conn, DAY2, 448, card)

    silver.run(settings, DAY2)

    assert conn.execute("SELECT c.name, rarity, stage, types, s.name FROM silver.cards c "
                        "JOIN silver.sets s USING (set_id)").fetchall() == [
        ("Lucario ex", None, "Basic", ["Fighting"], "Set one")]
    assert issues(conn) == []


@pytest.mark.parametrize("field, change, value", [
    ("name", {"name": " "}, " "),
    ("name", {"name": None}, None),
    ("set.id", {"set": {"name": "x"}}, None),
    ("set.name", {"set": {"id": "x"}}, None),
    ("dexId", {"dexId": None}, None),
    ("dexId", {"dexId": []}, "[]"),
    ("dexId", {"dexId": 448}, "448"),
    ("dexId", {"dexId": [448, "abc"]}, '[448, "abc"]'),
    ("dexId", {"dexId": [0]}, "[0]"),
])
def test_card_without_a_valid_required_field_is_rejected(conn, settings, field, change, value):
    insert_bronze_card(conn, DAY2, 448, make_card("good", pricing=cm()))
    insert_bronze_card(conn, DAY2, 448, {**make_card("bad", pricing=cm()), **change})

    result = silver.run(settings, DAY2)

    assert card_ids(conn) == ["good"]
    assert issues(conn) == [("bad", field, value, REJECTED)]
    assert result["cards_rejected"] == 1


@pytest.mark.parametrize("hp", ["abc", -10, 0, 99999999999, 12.5])
def test_bad_hp_becomes_null_and_the_card_stays(conn, settings, hp):
    insert_bronze_card(conn, DAY2, 448, make_card("a-1", hp=hp))

    silver.run(settings, DAY2)

    assert conn.execute("SELECT hp FROM silver.cards").fetchall() == [(None,)]
    assert issues(conn) == [("a-1", "hp", str(hp), NULLED)]


def test_bad_image_url_becomes_null(conn, settings):
    insert_bronze_card(conn, DAY2, 448, make_card("a-1", image="not a url"))

    silver.run(settings, DAY2)

    assert conn.execute("SELECT image_url FROM silver.cards").fetchall() == [(None,)]
    assert issues(conn) == [("a-1", "image", "not a url", NULLED)]


def test_bad_prices_become_null_and_good_ones_stay(conn, settings):
    pricing = {**cm(trend=-5, avg7="n/a"),
               "tcgplayer": {"unit": "USD", "normal": {"lowPrice": 1, "marketPrice": -2}}}
    insert_bronze_card(conn, DAY2, 448, make_card("a-1", pricing=pricing))

    result = silver.run(settings, DAY2)

    assert conn.execute("SELECT variant, market, low, trend, avg7, avg30, market_price "
                        "FROM silver.card_prices ORDER BY market").fetchall() == [
        ("normal", "cardmarket", 1, None, None, 2, None), ("normal", "tcgplayer", 1, None, None, None, None)]
    assert issues(conn) == [
        ("a-1", "cardmarket.avg7", "n/a", NULLED),
        ("a-1", "cardmarket.trend", "-5", NULLED),
        ("a-1", "tcgplayer.normal.marketPrice", "-2", NULLED)]
    assert result["values_nulled"] == 3


def test_prices_in_an_unexpected_currency_are_not_loaded(conn, settings):
    insert_bronze_card(conn, DAY2, 448, make_card("a-1", pricing=cm(unit="GBP")))

    silver.run(settings, DAY2)

    assert conn.execute("SELECT count(*) FROM silver.card_prices").fetchone() == (0,)
    assert issues(conn) == [("a-1", "cardmarket.unit", "GBP", NULLED)]


def test_issues_are_not_duplicated_on_rerun_and_keep_other_days(conn, settings):
    insert_bronze_card(conn, DAY1, 448, make_card("a-1", hp="abc"))
    insert_bronze_card(conn, DAY2, 448, make_card("a-1", hp="abc"))

    silver.run(settings, DAY1)
    silver.run(settings, DAY2)
    silver.run(settings, DAY2, force=True)

    assert len(issues(conn)) == 2


def test_too_many_rejected_cards_stop_the_stage_and_leave_silver_untouched(conn, settings):
    insert_bronze_card(conn, DAY1, 448, make_card("good"))
    silver.run(settings, DAY1)
    for i in range(20):
        insert_bronze_card(conn, DAY2, 448, make_card(f"b-{i}", name=None))

    with pytest.raises(RuntimeError, match="2026-12-09: 20 of 20 cards rejected"):
        silver.run(settings, DAY2)

    assert card_ids(conn) == ["good"]
    assert issues(conn) == []


def test_rarity_none_is_missing_also_in_cards_loaded_before(conn, settings):
    insert_bronze_card(conn, DAY1, 448, make_card("a-1", rarity="None"))
    insert_bronze_card(conn, DAY1, 448, make_card("a-2", rarity="Rare"))
    silver.run(settings, DAY1)
    assert conn.execute("SELECT rarity FROM silver.cards ORDER BY card_id").fetchall() == [(None,), ("Rare",)]

    conn.execute("UPDATE silver.cards SET rarity = 'None' WHERE card_id = 'a-1'")  # as the first version left it
    insert_bronze_card(conn, DAY2, 448, make_card("a-1", rarity="None"))
    silver.run(settings, DAY2)

    assert conn.execute("SELECT rarity FROM silver.cards ORDER BY card_id").fetchall() == [(None,), ("Rare",)]
    assert issues(conn) == []


def cardmarket_id(conn):
    return conn.execute("SELECT cardmarket_id FROM silver.cards").fetchone()[0]


def test_cardmarket_id_follows_the_latest_day_that_has_one(conn, settings):
    insert_bronze_card(conn, DAY1, 448, make_card("a-1", pricing=cm(idProduct=111)))
    insert_bronze_card(conn, DAY2, 448, make_card("a-1", pricing=cm(idProduct=222)))
    insert_bronze_card(conn, "2026-12-10", 448, make_card("a-1"))

    silver.run(settings, DAY2)
    assert cardmarket_id(conn) == 222

    silver.run(settings, DAY1)  # reprocessing an older day does not bring the old id back
    assert cardmarket_id(conn) == 222


def test_bad_cardmarket_id_becomes_null(conn, settings):
    insert_bronze_card(conn, DAY2, 448, make_card("a-1", pricing=cm(idProduct="x")))

    silver.run(settings, DAY2)

    assert cardmarket_id(conn) is None
    assert issues(conn) == [("a-1", "cardmarket.idProduct", "x", NULLED)]
