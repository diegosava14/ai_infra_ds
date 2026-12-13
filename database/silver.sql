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
-- only cardmarket_id, has_price, first_seen and last_seen change afterwards.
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
    cardmarket_id INTEGER,                         -- Cardmarket product whose prices TCGdex gives the card
    has_price   BOOLEAN  NOT NULL DEFAULT false,  -- has a price row on its last_seen date
    first_seen  DATE     NOT NULL,
    last_seen   DATE     NOT NULL
);

-- image_url was added after the first release: add it to databases created before.
-- It is a base URL: append '/high.png' or '/low.webp' (done in gold, not stored here).
ALTER TABLE silver.cards ADD COLUMN IF NOT EXISTS image_url TEXT;

-- cardmarket_id was added later too. It is not unique: TCGdex links some different cards to the
-- same product, so they get the same euro price (gold flags them with is_shared_price).
ALTER TABLE silver.cards ADD COLUMN IF NOT EXISTS cardmarket_id INTEGER;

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

-- What the quality checks of silver_transform.sql found: one row per bad field of a card and
-- day, with the value as it came. Nothing is fixed or dropped silently. No foreign key to
-- silver.cards: a rejected card is not there. bronze keeps the full original payload.
CREATE TABLE IF NOT EXISTS silver.quality_issues (
    run_date  DATE  NOT NULL,
    card_id   TEXT  NOT NULL,
    field     TEXT  NOT NULL,   -- e.g. 'name', 'hp', 'cardmarket.trend'
    value     TEXT,             -- the bad value, NULL if it was missing
    rule      TEXT  NOT NULL,   -- what was expected
    action    TEXT  NOT NULL CHECK (action IN ('card rejected', 'value set to NULL')),
    PRIMARY KEY (run_date, card_id, field)
);

-- Cleaning functions used by silver_transform.sql. They return NULL instead of failing.

-- Text: trimmed, inner spaces collapsed, empty -> NULL. Casing is kept as the source writes it.
CREATE OR REPLACE FUNCTION silver.clean_text(value TEXT) RETURNS TEXT
LANGUAGE sql IMMUTABLE AS $$
    SELECT NULLIF(btrim(regexp_replace(value, '\s+', ' ', 'g')), '')
$$;

-- Price: a number >= 0 (0 is how the source says "no sales").
CREATE OR REPLACE FUNCTION silver.clean_price(value TEXT) RETURNS NUMERIC
LANGUAGE sql IMMUTABLE AS $$
    SELECT CASE WHEN value ~ '^\d+(\.\d+)?$' THEN value::numeric END
$$;

-- Whole number from 1 to 9999 (hit points, cards in a set).
CREATE OR REPLACE FUNCTION silver.clean_count(value TEXT) RETURNS INTEGER
LANGUAGE sql IMMUTABLE AS $$
    SELECT CASE WHEN value ~ '^\d{1,4}$' AND value !~ '^0+$' THEN value::int END
$$;

-- Rarity: TCGdex writes the text 'None' for cards without a rarity symbol.
CREATE OR REPLACE FUNCTION silver.clean_rarity(value TEXT) RETURNS TEXT
LANGUAGE sql IMMUTABLE AS $$
    SELECT NULLIF(silver.clean_text(value), 'None')
$$;

-- Product id: a whole number (up to 9 digits).
CREATE OR REPLACE FUNCTION silver.clean_id(value TEXT) RETURNS INTEGER
LANGUAGE sql IMMUTABLE AS $$
    SELECT CASE WHEN value ~ '^\d{1,9}$' THEN value::int END
$$;

-- dexId: a non-empty list of Pokédex numbers; anything else -> NULL.
CREATE OR REPLACE FUNCTION silver.clean_dex_ids(value JSONB) RETURNS INTEGER[]
LANGUAGE sql IMMUTABLE AS $$
    SELECT CASE WHEN count(*) > 0 AND count(*) = count(silver.clean_count(e))
                THEN array_agg(DISTINCT silver.clean_count(e)) END
    FROM jsonb_array_elements_text(
        CASE WHEN jsonb_typeof(value) = 'array' THEN value ELSE '[]'::jsonb END) AS e
$$;
