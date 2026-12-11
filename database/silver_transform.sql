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

-- 3. Pokémon: every dexId in bronze, named from PokéAPI when available.
INSERT INTO silver.pokemon (dex_id, name)
SELECT d.dex_id,
       (SELECT n->>'name'
        FROM jsonb_array_elements(p.payload->'names') AS n
        WHERE n->'language'->>'name' = 'en'
        LIMIT 1)
FROM (SELECT DISTINCT e::int AS dex_id
      FROM bronze.raw_cards, jsonb_array_elements_text(payload->'dexId') AS e) AS d
LEFT JOIN bronze.raw_pokemon AS p USING (dex_id)
ON CONFLICT (dex_id) DO UPDATE
    SET name = EXCLUDED.name, loaded_at = now()
    WHERE silver.pokemon.name IS NULL AND EXCLUDED.name IS NOT NULL;

-- 4. Sets: inserted once; first_seen moves back if an older date is processed later.
INSERT INTO silver.sets (set_id, name, card_count_total, card_count_official, first_seen)
SELECT DISTINCT ON (payload->'set'->>'id')
       payload->'set'->>'id',
       payload->'set'->>'name',
       (payload->'set'->'cardCount'->>'total')::int,
       (payload->'set'->'cardCount'->>'official')::int,
       run_date
FROM _cards
ORDER BY payload->'set'->>'id', run_date
ON CONFLICT (set_id) DO UPDATE
    SET first_seen = LEAST(silver.sets.first_seen, EXCLUDED.first_seen);

-- 5. Cards: static fields from the earliest date; afterwards only first/last_seen change,
--    and image_url is filled in if it was still NULL (cards loaded before the column existed,
--    or a card whose image appeared later).
INSERT INTO silver.cards (card_id, name, set_id, local_id, category, rarity, hp, types, stage,
                          image_url, first_seen, last_seen)
SELECT DISTINCT ON (card_id)
       card_id,
       payload->>'name',
       payload->'set'->>'id',
       payload->>'localId',
       payload->>'category',
       payload->>'rarity',
       (payload->>'hp')::int,
       CASE WHEN jsonb_typeof(payload->'types') = 'array'
            THEN ARRAY(SELECT jsonb_array_elements_text(payload->'types')) END,
       payload->>'stage',
       -- first day that has an image: several dates can be processed at once
       first_value(NULLIF(payload->>'image', '')) OVER (
           PARTITION BY card_id ORDER BY NULLIF(payload->>'image', '') IS NULL, run_date),
       min(run_date) OVER (PARTITION BY card_id),
       max(run_date) OVER (PARTITION BY card_id)
FROM _cards
ORDER BY card_id, run_date
ON CONFLICT (card_id) DO UPDATE
    SET first_seen = LEAST(silver.cards.first_seen, EXCLUDED.first_seen),
        last_seen  = GREATEST(silver.cards.last_seen, EXCLUDED.last_seen),
        image_url  = COALESCE(silver.cards.image_url, EXCLUDED.image_url);

-- 6. Card <-> Pokémon bridge.
INSERT INTO silver.card_pokemon (card_id, dex_id)
SELECT DISTINCT card_id, e::int
FROM _cards, jsonb_array_elements_text(payload->'dexId') AS e
ON CONFLICT DO NOTHING;

-- 7. Prices of the processed dates: replaced, never appended twice.
DELETE FROM silver.card_prices WHERE price_date IN (SELECT run_date FROM _dates);

-- 7a. Cardmarket (EUR): a 'normal' row and, when any -holo field is set, a 'holo' row.
INSERT INTO silver.card_prices (card_id, price_date, market, variant, currency,
                                low, trend, avg1, avg7, avg30)
SELECT c.card_id, c.run_date, 'cardmarket', v.variant, 'EUR', v.low, v.trend, v.avg1, v.avg7, v.avg30
FROM _cards AS c
CROSS JOIN LATERAL (SELECT c.payload->'pricing'->'cardmarket' AS cm) AS x
CROSS JOIN LATERAL (VALUES
    ('normal', (x.cm->>'low')::numeric, (x.cm->>'trend')::numeric, (x.cm->>'avg1')::numeric,
               (x.cm->>'avg7')::numeric, (x.cm->>'avg30')::numeric),
    ('holo',   (x.cm->>'low-holo')::numeric, (x.cm->>'trend-holo')::numeric, (x.cm->>'avg1-holo')::numeric,
               (x.cm->>'avg7-holo')::numeric, (x.cm->>'avg30-holo')::numeric)
) AS v (variant, low, trend, avg1, avg7, avg30)
WHERE jsonb_typeof(x.cm) = 'object'
  AND num_nonnulls(v.low, v.trend, v.avg1, v.avg7, v.avg30) > 0;

-- 7b. TCGPlayer (USD): one row per variant object (keys other than unit / updated).
INSERT INTO silver.card_prices (card_id, price_date, market, variant, currency,
                                low, mid, high, market_price)
SELECT c.card_id, c.run_date, 'tcgplayer', t.key, 'USD',
       (t.value->>'lowPrice')::numeric, (t.value->>'midPrice')::numeric,
       (t.value->>'highPrice')::numeric, (t.value->>'marketPrice')::numeric
FROM _cards AS c
CROSS JOIN LATERAL jsonb_each(
    CASE WHEN jsonb_typeof(c.payload->'pricing'->'tcgplayer') = 'object'
         THEN c.payload->'pricing'->'tcgplayer' ELSE '{}'::jsonb END) AS t
WHERE jsonb_typeof(t.value) = 'object'
  AND num_nonnulls(t.value->>'lowPrice', t.value->>'midPrice',
                   t.value->>'highPrice', t.value->>'marketPrice') > 0;

-- 8. has_price: does the card have a price row on the last day it was seen?
UPDATE silver.cards AS c
SET has_price = EXISTS (SELECT 1 FROM silver.card_prices AS p
                        WHERE p.card_id = c.card_id AND p.price_date = c.last_seen)
WHERE c.card_id IN (SELECT card_id FROM _cards);
