-- ML layer: output of model/src/price.py, read by the dashboard's Predictions tab.
-- Built from gold (prices, card attributes) plus bronze game data joined by card_id.
-- Idempotent: safe to run on every model run.

CREATE SCHEMA IF NOT EXISTS ml;

-- One row per model run: what was trained, on which price date, and how well it did.
CREATE TABLE IF NOT EXISTS ml.model_runs (
    model_version   TEXT         PRIMARY KEY,         -- e.g. 'price-v1'
    trained_at      TIMESTAMPTZ  NOT NULL,
    price_date      DATE         NOT NULL,            -- latest gold price date used
    price_window_days INTEGER,                        -- target = median price over this many days
    price_days_max  INTEGER,                          -- most snapshots any card had in the window
    cards_used      INTEGER      NOT NULL,            -- priced cards that got a prediction
    cards_trained   INTEGER      NOT NULL,            -- the same, minus odd sales (used_in_training false)
    r2_log          NUMERIC      NOT NULL,            -- R² on log(price), out-of-fold
    median_abs_eur  NUMERIC      NOT NULL,            -- median |actual - predicted| in EUR
    within_2x       NUMERIC      NOT NULL,            -- share of cards predicted within 2x of actual
    baseline_r2_log NUMERIC      NOT NULL             -- same R² for "median price of its rarity"
);

-- One row per card and model version. A rerun of a version replaces its rows.
CREATE TABLE IF NOT EXISTS ml.predictions (
    card_id        TEXT     NOT NULL,                 -- gold.cards.card_id
    model_version  TEXT     NOT NULL REFERENCES ml.model_runs ON DELETE CASCADE,
    price_date     DATE     NOT NULL,                 -- latest price date in the window
    actual_eur     NUMERIC  NOT NULL,                 -- the target: median price_eur over the window
    latest_eur     NUMERIC,                           -- gold.cards.price_eur on price_date
    price_days     INTEGER,                           -- snapshots in the window for this card
    predicted_eur  NUMERIC  NOT NULL,                 -- out-of-fold: never trained on this card
    ratio          NUMERIC  NOT NULL,                 -- actual / predicted
    valuation      TEXT     NOT NULL CHECK (valuation IN ('overpriced', 'fair', 'underpriced')),
    is_outlier     BOOLEAN  NOT NULL,                 -- gold flag: price jumped vs its 7-day average
    used_in_training BOOLEAN,                         -- false: an outlier the USD price does not confirm
    PRIMARY KEY (card_id, model_version)
);

-- Columns added in price-v2 (median over a window of days): add them to databases created before.
ALTER TABLE ml.model_runs  ADD COLUMN IF NOT EXISTS price_window_days INTEGER;
ALTER TABLE ml.model_runs  ADD COLUMN IF NOT EXISTS price_days_max    INTEGER;
ALTER TABLE ml.predictions ADD COLUMN IF NOT EXISTS latest_eur        NUMERIC;
ALTER TABLE ml.predictions ADD COLUMN IF NOT EXISTS price_days        INTEGER;

-- Column added in price-v3 (outliers confirmed by the USD price stay in training).
ALTER TABLE ml.predictions ADD COLUMN IF NOT EXISTS used_in_training BOOLEAN;
