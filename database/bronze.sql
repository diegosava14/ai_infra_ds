-- Bronze layer: raw TCGdex data, exactly as the API returned it, plus lineage columns.
-- Idempotent: safe to run on every ETL start.

CREATE SCHEMA IF NOT EXISTS bronze;

-- One row per card, per Pokémon query, per extraction date.
-- A Tag Team card appears once for each of its Pokémon (as the API returned it);
-- silver de-duplicates by card_id.
CREATE TABLE IF NOT EXISTS bronze.raw_cards (
    run_date     DATE         NOT NULL,               -- snapshot date (bronze folder name)
    dex_id       INTEGER      NOT NULL,               -- Pokédex number that was queried (_meta.dex_id)
    card_id      TEXT         NOT NULL,               -- payload->>'id', copied out for the key
    fetched_at   TIMESTAMPTZ  NOT NULL,               -- when the API returned this card
    payload      JSONB        NOT NULL,               -- untouched API response
    source_file  TEXT         NOT NULL,               -- e.g. '2026-11-30/pokemon/0445.json'
    loaded_at    TIMESTAMPTZ  NOT NULL DEFAULT now(),
    PRIMARY KEY (run_date, dex_id, card_id)
);

CREATE INDEX IF NOT EXISTS raw_cards_card_id_idx ON bronze.raw_cards (card_id);

-- One row per extraction invocation (a same-day resume is a separate row).
CREATE TABLE IF NOT EXISTS bronze.extraction_runs (
    started_at             TIMESTAMPTZ  PRIMARY KEY,  -- identifies the invocation
    run_date               DATE         NOT NULL,
    finished_at            TIMESTAMPTZ  NOT NULL,
    dex_range              TEXT         NOT NULL,
    duration_seconds       NUMERIC      NOT NULL,
    pokemon_written        INTEGER      NOT NULL,
    pokemon_skipped        INTEGER      NOT NULL,
    pokemon_failed         INTEGER      NOT NULL,
    cards_fetched          INTEGER      NOT NULL,
    http_requests          INTEGER      NOT NULL,
    manifest               JSONB        NOT NULL,     -- the whole manifest file, raw
    source_file            TEXT         NOT NULL,
    loaded_at              TIMESTAMPTZ  NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS extraction_runs_run_date_idx ON bronze.extraction_runs (run_date);

-- Raw PokéAPI pokemon-species responses, one per Pokédex number seen in any card's dexId.
-- Fetched once per number (only missing ones); silver takes the English name from it.
CREATE TABLE IF NOT EXISTS bronze.raw_pokemon (
    dex_id      INTEGER      PRIMARY KEY,
    fetched_at  TIMESTAMPTZ  NOT NULL,
    payload     JSONB        NOT NULL,                -- untouched API response
    loaded_at   TIMESTAMPTZ  NOT NULL DEFAULT now()
);
