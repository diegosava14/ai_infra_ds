-- Silver layer: clean, typed tables built from bronze by database/silver_transform.sql.
-- Tables are joined by ids (dex_id, card_id, set_id), never by name.
-- Idempotent: safe to run on every ETL start.

CREATE SCHEMA IF NOT EXISTS silver;

-- One row per Pokédex number that appears in any card's dexId (not only DEX_RANGE:
-- shared cards bring in other generations). name comes from PokéAPI and stays NULL
-- until bronze.raw_pokemon has that number.
CREATE TABLE IF NOT EXISTS silver.pokemon (
    dex_id     INTEGER      PRIMARY KEY,
    name       TEXT,
    loaded_at  TIMESTAMPTZ  NOT NULL DEFAULT now()
);

-- One row per collection, inserted the first time it is seen.
CREATE TABLE IF NOT EXISTS silver.sets (
    set_id               TEXT     PRIMARY KEY,
    name                 TEXT     NOT NULL,
    card_count_total     INTEGER,
    card_count_official  INTEGER,
    first_seen           DATE     NOT NULL
);

-- One row per card. Static fields keep the values of the first day the card was seen;
-- only has_price, first_seen and last_seen change afterwards.
CREATE TABLE IF NOT EXISTS silver.cards (
    card_id     TEXT     PRIMARY KEY,
    name        TEXT     NOT NULL,
    set_id      TEXT     NOT NULL REFERENCES silver.sets,
    local_id    TEXT,
    category    TEXT,
    rarity      TEXT,
    hp          INTEGER,
    types       TEXT[],
    stage       TEXT,
    image_url   TEXT,                              -- TCGdex base URL, NULL if the card has none
    has_price   BOOLEAN  NOT NULL DEFAULT false,  -- has a price row on its last_seen date
    first_seen  DATE     NOT NULL,
    last_seen   DATE     NOT NULL
);

-- image_url was added after the first release: add it to databases created before.
-- It is a base URL: append '/high.png' or '/low.webp' (done in gold, not stored here).
ALTER TABLE silver.cards ADD COLUMN IF NOT EXISTS image_url TEXT;

-- Bridge: which Pokémon each card shows. A Tag Team card has one row per Pokémon.
CREATE TABLE IF NOT EXISTS silver.card_pokemon (
    card_id  TEXT     NOT NULL REFERENCES silver.cards,
    dex_id   INTEGER  NOT NULL REFERENCES silver.pokemon,
    PRIMARY KEY (card_id, dex_id)
);

CREATE INDEX IF NOT EXISTS card_pokemon_dex_id_idx ON silver.card_pokemon (dex_id);

-- One row per card, day, market and variant: the only table that grows every day.
--   cardmarket (EUR): variants normal / holo -> low, trend, avg1, avg7, avg30
--   tcgplayer  (USD): variants normal / holofoil / reverse-holofoil / ... -> low, mid, high, market_price
CREATE TABLE IF NOT EXISTS silver.card_prices (
    card_id       TEXT     NOT NULL REFERENCES silver.cards,
    price_date    DATE     NOT NULL,                 -- bronze run_date
    market        TEXT     NOT NULL CHECK (market IN ('cardmarket', 'tcgplayer')),
    variant       TEXT     NOT NULL,
    currency      TEXT     NOT NULL,
    low           NUMERIC,
    mid           NUMERIC,
    high          NUMERIC,
    market_price  NUMERIC,
    trend         NUMERIC,
    avg1          NUMERIC,
    avg7          NUMERIC,
    avg30         NUMERIC,
    PRIMARY KEY (card_id, price_date, market, variant)
);

CREATE INDEX IF NOT EXISTS card_prices_price_date_idx ON silver.card_prices (price_date);
