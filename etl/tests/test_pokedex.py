from stages.pokedex import fetch_missing_species
from tests.conftest import insert_bronze_card, make_card


class FakeClient:
    """Stands in for PokeAPIClient: no network, records which ids were asked for."""

    def __init__(self, fail=()):
        self.fail, self.calls = set(fail), []

    def species(self, dex_id):
        self.calls.append(dex_id)
        if dex_id in self.fail:
            raise RuntimeError("boom")
        return {"id": dex_id, "names": [{"language": {"name": "en"}, "name": f"Mon{dex_id}"}]}


def test_fetch_missing_species_only_fetches_missing(conn):
    insert_bronze_card(conn, "2026-12-09", 448, make_card("sm10-120", dex_ids=[448, 809]))
    insert_bronze_card(conn, "2026-12-09", 809, make_card("sm10-120", dex_ids=[448, 809]))
    conn.execute("INSERT INTO bronze.raw_pokemon (dex_id, fetched_at, payload) VALUES (448, now(), '{}')")
    conn.commit()
    client = FakeClient()

    result = fetch_missing_species(conn, client)

    assert client.calls == [809]
    assert result == {"species_fetched": 1, "species_failed": []}


def test_fetch_missing_species_records_failures(conn):
    insert_bronze_card(conn, "2026-12-09", 448, make_card("a-1", dex_ids=[448]))
    insert_bronze_card(conn, "2026-12-09", 449, make_card("a-2", dex_ids=[449]))

    result = fetch_missing_species(conn, FakeClient(fail={449}))

    assert result == {"species_fetched": 1, "species_failed": [449]}
    assert conn.execute("SELECT dex_id FROM bronze.raw_pokemon").fetchall() == [(448,)]


def test_fetch_missing_species_stops_after_consecutive_failures(conn):
    for dex_id in (448, 449, 450, 451, 452):
        insert_bronze_card(conn, "2026-12-09", dex_id, make_card(f"a-{dex_id}", dex_ids=[dex_id]))
    client = FakeClient(fail={448, 449, 450, 451, 452})

    result = fetch_missing_species(conn, client)

    assert client.calls == [448, 449, 450]  # PokéAPI looks down: stop asking
    assert result == {"species_fetched": 0, "species_failed": [448, 449, 450, 451, 452]}
