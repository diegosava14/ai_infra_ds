"""Bronze tests: TCGdex client, extraction to files and loading into bronze tables.

No network: the client's HTTP call is replaced by canned pages, and extract() gets a
fake client. Load tests use the tcg_test database from conftest.py.
"""

import dataclasses
import json

import pytest

from clients.tcgdex import TCGdexClient
from stages import bronze

DAY = "2026-12-12"


# --------------------------------------------------------------------------- #
# TCGdex client
# --------------------------------------------------------------------------- #
def client_with_pages(pages):
    """A real TCGdexClient whose get() returns the given list pages in order."""
    client = TCGdexClient(delay=0, workers=1)
    calls = []

    def fake_get(path, params=None):
        calls.append((path, params))
        return [{"id": card_id} for card_id in pages[len(calls) - 1]]

    client.get = fake_get
    return client, calls


def test_list_card_ids_paginates_until_a_short_page():
    client, calls = client_with_pages([["a-1", "a-2"], ["a-3", "a-4"], ["a-5"]])

    ids, pages = client.list_card_ids(448, page_size=2)

    assert ids == ["a-1", "a-2", "a-3", "a-4", "a-5"]
    assert pages == 3
    assert [p["pagination:page"] for _, p in calls] == [1, 2, 3]
    assert calls[0] == ("/cards", {"dexId": "eq:448", "pagination:page": 1, "pagination:itemsPerPage": 2})


def test_list_card_ids_stops_on_empty_page_and_removes_duplicates():
    client, _ = client_with_pages([["a-1", "a-2"], []])
    assert client.list_card_ids(448, page_size=2) == (["a-1", "a-2"], 2)

    client, _ = client_with_pages([["a-1", "a-2"], ["a-2"]])
    assert client.list_card_ids(448, page_size=2) == (["a-1", "a-2"], 2)


def test_client_retries_rate_limits_and_server_errors():
    retry = TCGdexClient(delay=0, workers=1).session.get_adapter("https://api.tcgdex.net").max_retries

    assert retry.total == 5
    assert retry.backoff_factor > 0  # waits between attempts, no tight loop
    assert {429, 500, 502, 503, 504} <= set(retry.status_forcelist)
    assert retry.respect_retry_after_header


def test_card_id_is_url_encoded():
    client = TCGdexClient(delay=0, workers=1)
    paths = []
    client.get = lambda path, params=None: paths.append(path) or {}

    client.card("exu-?")

    assert paths == ["/cards/exu-%3F"]


# --------------------------------------------------------------------------- #
# Extract: API -> files
# --------------------------------------------------------------------------- #
class FakeTCGdex:
    """Stands in for TCGdexClient in extract(): no network, records what was asked."""

    def __init__(self, cards_by_dex, fail=()):
        self.cards_by_dex, self.fail = cards_by_dex, set(fail)
        self.requests_made, self.card_calls = 0, []

    def list_card_ids(self, dex_id, page_size):
        self.requests_made += 1
        return [c["id"] for c in self.cards_by_dex[dex_id]], 1

    def card(self, card_id):
        self.requests_made += 1
        self.card_calls.append(card_id)
        if card_id in self.fail:
            raise RuntimeError("HTTP 500 after retries")
        return next(c for cards in self.cards_by_dex.values() for c in cards if c["id"] == card_id)


@pytest.fixture
def local_settings(settings, tmp_path):
    """The test settings with a bronze folder of this test's own."""
    return dataclasses.replace(settings, dex_range="448-449", dex_ids=[448, 449], bronze_dir=tmp_path)


def use_fake(monkeypatch, fake):
    monkeypatch.setattr(bronze, "TCGdexClient", lambda *args, **kwargs: fake)


LUCARIO = [{"id": "a-1", "name": "Lucario", "pricing": {"cardmarket": None, "tcgplayer": None}},
           {"id": "a-2", "name": "Lucario ex", "nested": {"list": [1, 2, 3]}}]
HIPPOPOTAS = [{"id": "b-1", "name": "Hippopotas"}]


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def test_extract_saves_raw_payload_unchanged_and_a_manifest(local_settings, monkeypatch):
    use_fake(monkeypatch, FakeTCGdex({448: LUCARIO, 449: HIPPOPOTAS}))

    summary = bronze.extract(local_settings, DAY)

    document = read(local_settings.bronze_dir / DAY / "pokemon" / "0448.json")
    assert [card["payload"] for card in document["cards"]] == LUCARIO  # exactly as it arrived
    assert all(card["fetched_at"] for card in document["cards"])
    assert document["_meta"]["dex_id"] == 448 and document["_meta"]["card_count"] == 2

    manifests = list((local_settings.bronze_dir / DAY).glob("_manifest_*.json"))
    assert len(manifests) == 1
    manifest = read(manifests[0])
    assert (manifest["pokemon_written"], manifest["cards_fetched"], manifest["pokemon_failed"]) == (2, 3, 0)
    assert summary["http_requests"] == 5  # 2 list pages + 3 cards


def test_extract_does_not_write_a_pokemon_with_a_failed_card(local_settings, monkeypatch):
    use_fake(monkeypatch, FakeTCGdex({448: LUCARIO, 449: HIPPOPOTAS}, fail={"a-2"}))

    summary = bronze.extract(local_settings, DAY)

    pokemon_dir = local_settings.bronze_dir / DAY / "pokemon"
    assert not (pokemon_dir / "0448.json").exists()  # a partial file would look complete
    assert (pokemon_dir / "0449.json").exists()       # the others carry on
    assert summary["pokemon_failed"] == 1
    assert "a-2" in summary["failed"][0]["failed_cards"]


def test_extract_resumes_the_same_day_unless_forced(local_settings, monkeypatch):
    fake = FakeTCGdex({448: LUCARIO, 449: HIPPOPOTAS})
    use_fake(monkeypatch, fake)

    bronze.extract(local_settings, DAY)
    fake.card_calls.clear()
    second = bronze.extract(local_settings, DAY)

    assert (second["pokemon_skipped"], second["pokemon_written"]) == (2, 0)
    assert fake.card_calls == []  # nothing asked twice

    third = bronze.extract(local_settings, DAY, force=True)
    assert third["pokemon_written"] == 2
    assert sorted(fake.card_calls) == ["a-1", "a-2", "b-1"]
    assert len(list((local_settings.bronze_dir / DAY).glob("_manifest_*.json"))) >= 1


# --------------------------------------------------------------------------- #
# Load: files -> bronze tables
# --------------------------------------------------------------------------- #
def count(conn, table):
    return conn.execute(f"SELECT count(*) FROM bronze.{table}").fetchone()[0]


def test_load_twice_does_not_duplicate(conn, local_settings, monkeypatch):
    use_fake(monkeypatch, FakeTCGdex({448: LUCARIO, 449: HIPPOPOTAS}))
    bronze.extract(local_settings, DAY)

    first = bronze.load(local_settings, DAY)
    second = bronze.load(local_settings, DAY)

    assert first == {"rows_loaded": 3, "rows_replaced": 0, "manifests": 1}
    assert second == {"rows_loaded": 3, "rows_replaced": 3, "manifests": 1}
    assert count(conn, "raw_cards") == 3
    assert count(conn, "extraction_runs") == 1


def test_load_keeps_payload_and_lineage(conn, local_settings, monkeypatch):
    shared = {"id": "tag-1", "name": "Lucario & Hippopotas", "dexId": [448, 449]}
    use_fake(monkeypatch, FakeTCGdex({448: [shared], 449: [shared]}))
    bronze.extract(local_settings, DAY)

    bronze.load(local_settings, DAY)

    rows = conn.execute(
        "SELECT dex_id, card_id, payload, source_file FROM bronze.raw_cards ORDER BY dex_id"
    ).fetchall()
    # bronze keeps one row per Pokémon query, as the API returned it; silver de-duplicates
    assert rows == [(448, "tag-1", shared, f"{DAY}/pokemon/0448.json"),
                    (449, "tag-1", shared, f"{DAY}/pokemon/0449.json")]
