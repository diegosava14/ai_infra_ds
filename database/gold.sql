-- Gold layer: three general-purpose MATERIALIZED views, read directly by the dashboard and the model.
--   gold.cards            one row per card            (galleries, rarity / type / set comparisons, ML)
--   gold.price_evolution  one row per card and day    (anything over time, movers, USD vs EUR)
--   gold.pokemon_value    one row per Pokémon and day (Pokémon rankings)
-- A new chart should be a filter, sort or group by over one of them.
--
-- Materialized: the rows are computed once per ETL run and stored, so reading gold stays fast
-- as the price history grows. Gold only changes when the gold stage runs (after silver).
--
-- The gold stage runs this whole file in ONE transaction: the three views are dropped and
-- rebuilt from silver, which is their refresh. Readers keep seeing the previous version until
-- it commits. Rebuilding (instead of REFRESH) also picks up any change to a definition below:
-- to add a column, edit it here and run the ETL. Only these three are dropped; anything else
-- in the gold schema is left alone. A unique index on each one enforces its grain.

CREATE SCHEMA IF NOT EXISTS gold;

-- The first version of gold used plain views with these names, and DROP MATERIALIZED VIEW
-- refuses to drop those: remove them from databases created back then.
DO $$
BEGIN
    IF EXISTS (SELECT FROM pg_views WHERE schemaname = 'gold' AND viewname = 'price_evolution') THEN
        DROP VIEW IF EXISTS gold.pokemon_value, gold.cards, gold.price_evolution;
    END IF;
END $$;

-- Drop the previous version (dependants first) so it can be rebuilt below.
DROP MATERIALIZED VIEW IF EXISTS gold.pokemon_value, gold.cards, gold.price_evolution;

-- One row per card and day with a price in either market (the other one is NULL).
-- A price of 0 means "no data" in the source, so it is treated as NULL.
CREATE MATERIALIZED VIEW gold.price_evolution AS
WITH eur AS (  -- Cardmarket, normal variant; price_eur = trend is the reference price
    SELECT card_id,
           price_date,
           trend            AS price_eur,
           NULLIF(low, 0)   AS low_eur,
           NULLIF(avg1, 0)  AS avg1_eur,
           NULLIF(avg7, 0)  AS avg7_eur,
           NULLIF(avg30, 0) AS avg30_eur,
           lag(price_date) OVER w AS prev_date,  -- previous day we have, maybe not yesterday
           lag(trend)      OVER w AS prev_price_eur
    FROM silver.card_prices
    WHERE market = 'cardmarket' AND variant = 'normal' AND trend > 0
    WINDOW w AS (PARTITION BY card_id ORDER BY price_date)
),
usd AS (  -- TCGPlayer, cheapest variant: the closest one to the basic version of the card
    SELECT DISTINCT ON (card_id, price_date)
           card_id, price_date, market_price AS price_usd, variant AS usd_variant
    FROM silver.card_prices
    WHERE market = 'tcgplayer' AND market_price > 0
    ORDER BY card_id, price_date, market_price, variant
)
SELECT card_id,
       price_date,
       c.name,
       s.name AS set_name,
       c.rarity,
       c.image_url || '/high.png' AS image_url,
       price_eur,
       low_eur,
       avg1_eur,
       avg7_eur,
       avg30_eur,
       price_usd,
       usd_variant,
       prev_date,
       round((price_eur / prev_price_eur - 1) * 100, 2) AS pct_vs_prev,
       round((price_eur / avg7_eur - 1) * 100, 2)       AS pct_vs_avg7,
       round((price_eur / avg30_eur - 1) * 100, 2)      AS pct_vs_avg30,
       -- a few odd sales distort the trend of some cards: leave these out of rankings
       COALESCE(price_eur > avg7_eur * 2 OR price_eur < avg7_eur / 2, false) AS is_outlier,
       c.cardmarket_id,
       -- TCGdex links some different cards to one Cardmarket product, so they all get its euro
       -- price and we cannot tell which card it belongs to: flagged, not removed
       c.cardmarket_id IS NOT NULL AND price_eur IS NOT NULL
           AND count(price_eur) OVER (PARTITION BY c.cardmarket_id, price_date) > 1 AS is_shared_price
FROM eur
FULL JOIN usd USING (card_id, price_date)
JOIN silver.cards AS c USING (card_id)
JOIN silver.sets AS s USING (set_id);

CREATE UNIQUE INDEX gold_price_evolution_key ON gold.price_evolution (card_id, price_date);
CREATE INDEX gold_price_evolution_date_idx ON gold.price_evolution (price_date);

-- One row per card, priced or not. Prices are those of price_date, its latest priced day.
CREATE MATERIALIZED VIEW gold.cards AS
SELECT c.card_id,
       c.name,
       p.pokemon,
       p.dex_ids,
       c.set_id,
       s.name AS set_name,
       c.category,
       c.rarity,
       c.hp,
       c.types,
       c.stage,
       c.image_url || '/high.png' AS image_url,
       c.has_price,
       c.first_seen,
       c.last_seen,
       latest.price_date,
       latest.price_eur,
       latest.price_usd,
       c.cardmarket_id,
       COALESCE(latest.is_shared_price, false) AS is_shared_price
FROM silver.cards AS c
JOIN silver.sets AS s USING (set_id)
LEFT JOIN (
    SELECT cp.card_id,
           array_agg(COALESCE(pk.name, 'Pokédex #' || cp.dex_id) ORDER BY cp.dex_id) AS pokemon,
           array_agg(cp.dex_id ORDER BY cp.dex_id) AS dex_ids
    FROM silver.card_pokemon AS cp
    JOIN silver.pokemon AS pk USING (dex_id)
    GROUP BY cp.card_id
) AS p USING (card_id)
LEFT JOIN (
    SELECT DISTINCT ON (card_id) card_id, price_date, price_eur, price_usd, is_shared_price
    FROM gold.price_evolution
    ORDER BY card_id, price_date DESC
) AS latest USING (card_id);

CREATE UNIQUE INDEX gold_cards_key ON gold.cards (card_id);

-- One row per Pokémon and day, from the reference price (EUR). A Tag Team card counts for
-- each of its Pokémon, so never add this view up across Pokémon: use price_evolution.
CREATE MATERIALIZED VIEW gold.pokemon_value AS
SELECT cp.dex_id,
       COALESCE(pk.name, 'Pokédex #' || cp.dex_id) AS pokemon,
       pe.price_date,
       count(*)                    AS cards_priced,
       sum(pe.price_eur)           AS total_eur,
       round(avg(pe.price_eur), 2) AS avg_eur,
       round(percentile_cont(0.5) WITHIN GROUP (ORDER BY pe.price_eur)::numeric, 2) AS median_eur,
       max(pe.price_eur)           AS max_eur,
       (array_agg(pe.card_id ORDER BY pe.price_eur DESC, pe.card_id))[1] AS top_card_id
FROM gold.price_evolution AS pe
JOIN silver.card_pokemon AS cp USING (card_id)
JOIN silver.pokemon AS pk USING (dex_id)
WHERE pe.price_eur IS NOT NULL
GROUP BY cp.dex_id, pk.name, pe.price_date;

CREATE UNIQUE INDEX gold_pokemon_value_key ON gold.pokemon_value (dex_id, price_date);
