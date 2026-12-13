-- Silver transformation: bronze.raw_cards (+ bronze.raw_pokemon) -> silver tables.
-- Run by stages/silver.py inside ONE transaction, after it sets:
--   etl.run_date  today's run date ('YYYY-MM-DD')
--   etl.force     'true' to reprocess every bronze date
-- Re-running never duplicates anything.

-- 1. Dates to process: today, any bronze date silver has no prices for yet, or all with force.
CREATE TEMP TABLE _dates ON COMMIT DROP AS
SELECT DISTINCT run_date
FROM bronze.raw_cards
WHERE current_setting('etl.force')::boolean
   OR run_date = current_setting('etl.run_date')::date
   OR run_date NOT IN (SELECT DISTINCT price_date FROM silver.card_prices);

-- 2. One row per card and date (bronze repeats a card once per Pokémon it shows).
CREATE TEMP TABLE _cards ON COMMIT DROP AS
SELECT DISTINCT ON (run_date, card_id) run_date, card_id, payload
FROM bronze.raw_cards
WHERE run_date IN (SELECT run_date FROM _dates)
ORDER BY run_date, card_id, dex_id;

-- 2b. Quality checks. A card without a required field is rejected; a bad optional value becomes
--     NULL and the card stays. Both are recorded in silver.quality_issues.
DELETE FROM silver.quality_issues WHERE run_date IN (SELECT run_date FROM _dates);

INSERT INTO silver.quality_issues (run_date, card_id, field, value, rule, action)
SELECT c.run_date, c.card_id, r.field, r.value, r.rule, r.action
FROM _cards AS c
CROSS JOIN LATERAL (VALUES
    ('name', c.payload->>'name', 'required text', 'card rejected',
        silver.clean_text(c.payload->>'name') IS NULL),
    ('set.id', c.payload->'set'->>'id', 'required text', 'card rejected',
        silver.clean_text(c.payload->'set'->>'id') IS NULL),
    ('set.name', c.payload->'set'->>'name', 'required text', 'card rejected',
        silver.clean_text(c.payload->'set'->>'name') IS NULL),
    ('dexId', c.payload->>'dexId', 'required list of Pokédex numbers', 'card rejected',
        silver.clean_dex_ids(c.payload->'dexId') IS NULL),
    ('hp', c.payload->>'hp', 'whole number from 1 to 9999', 'value set to NULL',
        c.payload->>'hp' IS NOT NULL AND silver.clean_count(c.payload->>'hp') IS NULL),
    ('image', c.payload->>'image', 'https URL', 'value set to NULL',
        silver.clean_text(c.payload->>'image') !~ '^https://\S+$'),
    ('cardmarket.idProduct', c.payload->'pricing'->'cardmarket'->>'idProduct', 'whole number', 'value set to NULL',
        c.payload->'pricing'->'cardmarket'->>'idProduct' IS NOT NULL
        AND silver.clean_id(c.payload->'pricing'->'cardmarket'->>'idProduct') IS NULL)
) AS r (field, value, rule, action, failed)
WHERE r.failed;

-- Every price of the processed cards as text, one row per market, variant and field.
CREATE TEMP TABLE _prices ON COMMIT DROP AS
SELECT c.run_date, c.card_id, 'cardmarket' AS market, v.variant, v.field AS source_field,
       v.name AS field, m.cm->>v.field AS value, silver.clean_price(m.cm->>v.field) AS price,
       COALESCE(m.cm->>'unit', 'EUR') AS unit, 'EUR' AS currency
FROM _cards AS c
CROSS JOIN LATERAL (SELECT c.payload->'pricing'->'cardmarket' AS cm) AS m
CROSS JOIN (VALUES
    ('normal', 'low', 'low'),       ('holo', 'low-holo', 'low'),
    ('normal', 'trend', 'trend'),   ('holo', 'trend-holo', 'trend'),
    ('normal', 'avg1', 'avg1'),     ('holo', 'avg1-holo', 'avg1'),
    ('normal', 'avg7', 'avg7'),     ('holo', 'avg7-holo', 'avg7'),
    ('normal', 'avg30', 'avg30'),   ('holo', 'avg30-holo', 'avg30')
) AS v (variant, field, name)
WHERE jsonb_typeof(m.cm) = 'object' AND m.cm->>v.field IS NOT NULL
UNION ALL
SELECT c.run_date, c.card_id, 'tcgplayer', t.key, t.key || '.' || v.field,
       v.name, t.value->>v.field, silver.clean_price(t.value->>v.field),
       COALESCE(c.payload->'pricing'->'tcgplayer'->>'unit', 'USD'), 'USD'
FROM _cards AS c
CROSS JOIN LATERAL jsonb_each(
    CASE WHEN jsonb_typeof(c.payload->'pricing'->'tcgplayer') = 'object'
         THEN c.payload->'pricing'->'tcgplayer' ELSE '{}'::jsonb END) AS t
CROSS JOIN (VALUES ('lowPrice', 'low'), ('midPrice', 'mid'),
                   ('highPrice', 'high'), ('marketPrice', 'market_price')) AS v (field, name)
WHERE jsonb_typeof(t.value) = 'object' AND t.value->>v.field IS NOT NULL;

INSERT INTO silver.quality_issues (run_date, card_id, field, value, rule, action)
SELECT run_date, card_id, market || '.' || source_field, value, 'number >= 0', 'value set to NULL'
FROM _prices WHERE price IS NULL
UNION ALL
SELECT DISTINCT run_date, card_id, market || '.unit', unit, 'prices in ' || currency, 'value set to NULL'
FROM _prices WHERE unit <> currency;

DELETE FROM _prices WHERE price IS NULL OR unit <> currency;

-- From here on, only cards that passed.
CREATE TEMP TABLE _rejected ON COMMIT DROP AS
SELECT DISTINCT run_date, card_id FROM silver.quality_issues
WHERE action = 'card rejected' AND run_date IN (SELECT run_date FROM _dates);

CREATE TEMP TABLE _checked ON COMMIT DROP AS
SELECT run_date, count(*) AS cards,
       count(*) FILTER (WHERE (run_date, card_id) IN (SELECT run_date, card_id FROM _rejected)) AS rejected
FROM _cards GROUP BY run_date;

DELETE FROM _cards  WHERE (run_date, card_id) IN (SELECT run_date, card_id FROM _rejected);
DELETE FROM _prices WHERE (run_date, card_id) IN (SELECT run_date, card_id FROM _rejected);

-- 3. Pokémon: every dexId in bronze, named from PokéAPI when available.
INSERT INTO silver.pokemon (dex_id, name)
SELECT d.dex_id,
       (SELECT n->>'name'
        FROM jsonb_array_elements(p.payload->'names') AS n
        WHERE n->'language'->>'name' = 'en'
        LIMIT 1)
FROM (SELECT DISTINCT unnest(silver.clean_dex_ids(payload->'dexId')) AS dex_id
      FROM bronze.raw_cards) AS d
LEFT JOIN bronze.raw_pokemon AS p USING (dex_id)
ON CONFLICT (dex_id) DO UPDATE
    SET name = EXCLUDED.name, loaded_at = now()
    WHERE silver.pokemon.name IS NULL AND EXCLUDED.name IS NOT NULL;

-- 4. Sets: inserted once; first_seen moves back if an older date is processed later.
INSERT INTO silver.sets (set_id, name, card_count_total, card_count_official, first_seen)
SELECT DISTINCT ON (silver.clean_text(payload->'set'->>'id'))
       silver.clean_text(payload->'set'->>'id'),
       silver.clean_text(payload->'set'->>'name'),
       silver.clean_count(payload->'set'->'cardCount'->>'total'),
       silver.clean_count(payload->'set'->'cardCount'->>'official'),
       run_date
FROM _cards
ORDER BY silver.clean_text(payload->'set'->>'id'), run_date
ON CONFLICT (set_id) DO UPDATE
    SET first_seen = LEAST(silver.sets.first_seen, EXCLUDED.first_seen);

-- 5. Cards: static fields from the earliest date; afterwards only first/last_seen change,
--    and image_url is filled in if it was still NULL (cards loaded before the column existed,
--    or a card whose image appeared later).
INSERT INTO silver.cards (card_id, name, set_id, local_id, category, rarity, hp, types, stage,
                          image_url, first_seen, last_seen)
SELECT DISTINCT ON (card_id)
       card_id,
       silver.clean_text(payload->>'name'),
       silver.clean_text(payload->'set'->>'id'),
       silver.clean_text(payload->>'localId'),
       silver.clean_text(payload->>'category'),
       silver.clean_rarity(payload->>'rarity'),
       silver.clean_count(payload->>'hp'),
       CASE WHEN jsonb_typeof(payload->'types') = 'array'
            THEN ARRAY(SELECT silver.clean_text(t) FROM jsonb_array_elements_text(payload->'types') AS t) END,
       silver.clean_text(payload->>'stage'),
       -- first day that has an image: several dates can be processed at once
       first_value(substring(silver.clean_text(payload->>'image') FROM '^https://\S+$')) OVER (
           PARTITION BY card_id
           ORDER BY substring(silver.clean_text(payload->>'image') FROM '^https://\S+$') IS NULL, run_date),
       min(run_date) OVER (PARTITION BY card_id),
       max(run_date) OVER (PARTITION BY card_id)
FROM _cards
ORDER BY card_id, run_date
ON CONFLICT (card_id) DO UPDATE
    SET first_seen = LEAST(silver.cards.first_seen, EXCLUDED.first_seen),
        last_seen  = GREATEST(silver.cards.last_seen, EXCLUDED.last_seen),
        image_url  = COALESCE(silver.cards.image_url, EXCLUDED.image_url),
        rarity     = silver.clean_rarity(silver.cards.rarity);  -- 'None' stored by earlier versions

-- 5b. Cardmarket product: from the latest bronze day that has one, whatever days are being
--     processed, so a link corrected by TCGdex is picked up and an old one never comes back.
UPDATE silver.cards AS c
SET cardmarket_id = l.id
FROM (SELECT DISTINCT ON (card_id) card_id, p.id
      FROM bronze.raw_cards
      CROSS JOIN LATERAL (
          SELECT silver.clean_id(payload->'pricing'->'cardmarket'->>'idProduct') AS id) AS p
      WHERE p.id IS NOT NULL
      ORDER BY card_id, run_date DESC) AS l
WHERE c.card_id = l.card_id AND c.cardmarket_id IS DISTINCT FROM l.id;

-- 6. Card <-> Pokémon bridge.
INSERT INTO silver.card_pokemon (card_id, dex_id)
SELECT DISTINCT card_id, unnest(silver.clean_dex_ids(payload->'dexId'))
FROM _cards
ON CONFLICT DO NOTHING;

-- 7. Prices of the processed dates: replaced, never appended twice.
DELETE FROM silver.card_prices WHERE price_date IN (SELECT run_date FROM _dates);

--    One row per market and variant that has at least one price:
--    Cardmarket (EUR) has 'normal' and 'holo'; TCGPlayer (USD) has its own variant names.
INSERT INTO silver.card_prices (card_id, price_date, market, variant, currency,
                                low, mid, high, market_price, trend, avg1, avg7, avg30)
SELECT card_id, run_date, market, variant, currency,
       max(price) FILTER (WHERE field = 'low'),
       max(price) FILTER (WHERE field = 'mid'),
       max(price) FILTER (WHERE field = 'high'),
       max(price) FILTER (WHERE field = 'market_price'),
       max(price) FILTER (WHERE field = 'trend'),
       max(price) FILTER (WHERE field = 'avg1'),
       max(price) FILTER (WHERE field = 'avg7'),
       max(price) FILTER (WHERE field = 'avg30')
FROM _prices
GROUP BY card_id, run_date, market, variant, currency;

-- 8. has_price: does the card have a price row on the last day it was seen?
UPDATE silver.cards AS c
SET has_price = EXISTS (SELECT 1 FROM silver.card_prices AS p
                        WHERE p.card_id = c.card_id AND p.price_date = c.last_seen)
WHERE c.card_id IN (SELECT card_id FROM _cards);
