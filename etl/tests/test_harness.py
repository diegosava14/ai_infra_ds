from tests.conftest import insert_bronze_card, make_card


def test_harness_inserts_bronze_card(conn):
    insert_bronze_card(conn, "2026-12-09", 448, make_card("sv01-001"))
    assert conn.execute("SELECT count(*) FROM bronze.raw_cards").fetchone()[0] == 1
