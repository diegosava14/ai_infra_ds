"""Bronze follow-up: fetch PokéAPI species for every Pokédex number seen in the cards.

TCGdex tells us which Pokédex numbers a card belongs to (dexId) but not the
Pokémon's name. Only numbers not yet in bronze.raw_pokemon are fetched, so
after the first run this costs almost no requests. A failed number is logged
and retried on the next run; it never stops the ETL. After 3 failures in a row
PokéAPI is treated as down and the remaining numbers wait for the next run.
"""

import logging
from datetime import datetime, timezone

from psycopg.types.json import Jsonb

from clients.pokeapi import PokeAPIClient
from common import db
from common.config import Settings

log = logging.getLogger("pokedex")

# After this many failures in a row PokéAPI is probably down: stop asking, retry next run.
MAX_CONSECUTIVE_FAILURES = 3

MISSING_DEX_IDS = """
    SELECT DISTINCT d::int AS dex_id
    FROM bronze.raw_cards, jsonb_array_elements_text(payload->'dexId') AS d
    WHERE d::int NOT IN (SELECT dex_id FROM bronze.raw_pokemon)
    ORDER BY dex_id
"""

INSERT_SPECIES = """
    INSERT INTO bronze.raw_pokemon (dex_id, fetched_at, payload)
    VALUES (%s, %s, %s)
    ON CONFLICT (dex_id) DO NOTHING
"""


def fetch_missing_species(conn, client) -> dict:
    missing = [dex_id for (dex_id,) in conn.execute(MISSING_DEX_IDS).fetchall()]
    fetched, failed, in_a_row = 0, [], 0
    for i, dex_id in enumerate(missing):
        try:
            payload = client.species(dex_id)
        except Exception as exc:
            log.warning("dex %d: PokéAPI species failed: %s: %s", dex_id, type(exc).__name__, exc)
            failed.append(dex_id)
            in_a_row += 1
            if in_a_row >= MAX_CONSECUTIVE_FAILURES:
                log.warning("PokéAPI failed %d times in a row, skipping the rest until the next run", in_a_row)
                failed.extend(missing[i + 1:])
                break
            continue
        in_a_row = 0
        conn.execute(INSERT_SPECIES, (dex_id, datetime.now(timezone.utc), Jsonb(payload)))
        conn.commit()
        fetched += 1
    log.info("PokéAPI: %d species fetched, %d failed (of %d missing)", fetched, len(failed), len(missing))
    return {"species_fetched": fetched, "species_failed": failed}


def run(settings: Settings) -> dict:
    with db.connect(settings) as conn:
        return fetch_missing_species(conn, PokeAPIClient(settings.request_delay))
