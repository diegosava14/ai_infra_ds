# Models

Two models on the pipeline's data. Both read Postgres; run the full ETL first.

| Script | Question | Reads | Writes |
|---|---|---|---|
| [`src/price.py`](src/price.py) | What should a card cost, and which cards cost more or less than that? | gold + bronze game data | `ml.model_runs`, `ml.predictions` |
| [`src/train.py`](src/train.py) | Can a card's energy type be predicted from its game data? | bronze | nothing (console and charts) |

## Run them

**Price model, whole pipeline in one command** (from the repository root):

```bash
docker compose build                  # first time and after code changes
docker compose run --rm model         # runs the ETL (bronze, silver, gold), then the price model
docker compose run --rm --no-deps model   # the price model only, on what gold already has
```

The `model` service waits for the `etl` service to finish successfully. If the ETL fails,
the model does not run and the previous predictions stay as they were.

**Locally, without Docker** (needs [uv](https://docs.astral.sh/uv/) and Postgres up with data):

```bash
cd model
uv run src/price.py                   # price model -> ml.predictions
uv run src/train.py                   # type classifier
uv run pytest                         # tests (no database needed)
```

`uv run` creates `model/.venv` from `uv.lock` the first time. Charts are written to
`model/output/` (git-ignored). Docker and local runs give identical results.

**Tests:** `tests/test_price.py` and `tests/test_train.py` (25 tests) check the feature building,
set years, the outlier rule, the labels and the metrics on fake cards, so they need no database.
The database connection gives up after 30 s if the `ml` tables are locked (same rule as the ETL).

# Price model (prototype, `price-v3`)

Predicts each card's Cardmarket price (EUR) from what the card is.
The gap between the real price and the prediction says whether a card is **over- or
under-priced for what it is**. That is what the dashboard's Predictions tab shows.

## Data

| Source | Used for |
|---|---|
| `gold.price_evolution` | `price_eur` per card and day (the target, see below); `is_outlier` and `price_usd` on the latest day (see "Odd sales") |
| `gold.cards` | rarity, set, types, stage, HP, Pokémon |
| `bronze.raw_cards` | attacks, abilities, retreat, print variants, card number, set size, joined by `card_id`. Silver and gold leave these in bronze; the team agreed models read them from there |
| `bronze.raw_pokemon` | legendary / mythical flags from PokéAPI |

Only priced cards are used (1,792 on 2026-12-12). TCG Pocket cards have no price, so they drop out.

### The target: a steadier price

The API only gives today's price, and prices move about 5% in a few days. So the target is
each card's **median `price_eur` over the snapshots of the last 7 days** (`PRICE_WINDOW_DAYS`),
not one day's price. With the 2026-12-09 and 2026-12-12 snapshots that is the average of the two.

### Odd sales

Gold flags a card as `is_outlier` when its price is more than double or less than half its
7-day average. That can be an odd sale or a real price jump. If TCGPlayer's USD price agrees
with the EUR price (0.5 to 2.5 USD per EUR, `USD_CONFIRMS`), it is treated as a real price and
kept in training; otherwise the card is left out of training (it still gets a prediction).
On 2026-12-12: 66 outliers, 27 confirmed and kept, 39 left out (`used_in_training = false`).

### One row per card

The table always has **one row per card**: several days are summarised into one price, never
added as extra rows. Otherwise the same card could be in training and in testing on different
days, and the scores would look better than they are. The script stops if a card appears twice.

## Features

- **Card:** rarity, set series (`dp`, `swsh`, `sv`…) and its rough first year (a lookup, plus
  McDonald's sets by the year in their id and the 30th-anniversary sets as 2026), promo or not,
  set size, numbered above the set's official count ("secret" print).
- **Pokémon:** which Pokémon, how many on the card, legendary, mythical.
- **Game data:** HP, first type, stage, retreat, number of attacks and abilities, max damage, attack cost.
- **Print variants:** normal, holo, reverse holo, first edition.

## Model and evaluation

- Gradient-boosted trees (`HistGradientBoostingRegressor`) on **log(price)**: prices go from
  €0.02 to €1,000, so errors are measured as ratios, not euros.
- **5-fold cross-validation:** every card is predicted by a model that never saw its price.
  Those out-of-fold predictions are the ones saved.
- Baseline: the median price of the card's rarity.

| 2026-12-12, 1,792 cards, median of 2 days | R² on log-price | Median error | Within 2x of the real price |
|---|---|---|---|
| Baseline (rarity median) | 0.56 | €0.58 | 39% |
| **Price model** | **0.82** | **€0.31** | **67%** |

These scores are for cards whose Pokémon and set the model has seen on other cards, which fits
the question "is this existing card over- or under-priced?". For new cards they are lower:

| Tested on | R² on log-price | Within 2x |
|---|---|---|
| Random cards (above) | 0.82 | 67% |
| Pokémon it never saw | 0.78 | 64% |
| Sets it never saw | 0.73 | 61% |

What matters most (drop in R² when the feature is shuffled, mean of the 5 folds): rarity (0.79),
set era (0.24), Pokémon (0.07), series (0.07), reverse-holo print (0.04), set size (0.02).

Valuation: `overpriced` if the real price is more than 2x the prediction, `underpriced` if
less than half, else `fair` (273 / 311 / 1,208 cards). The labels of cards close to the 2x
lines flip easily: between `price-v2` and `price-v3`, small changes moved 131 cards (7%)
between `fair` and the other two, none straight from over- to under-priced.

Results are reproducible: cards are read in a fixed order and the random seed is fixed.

## Output tables

Schema in [`database/ml.sql`](../database/ml.sql), applied by the script. Rerunning a model
version replaces its rows, in one transaction.

| Table | Grain | Contents |
|---|---|---|
| `ml.model_runs` | model version | when, latest price date, window (days), cards used, R², median error, within-2x, baseline R² |
| `ml.predictions` | card + model version | `actual_eur` (the median target), `latest_eur`, `price_days`, `predicted_eur`, `ratio`, `valuation`, `is_outlier`, `used_in_training` |

`actual_eur` is stored rounded to cents, so it can differ from the exact median by half a cent.

```sql
-- the most overpriced cards worth at least 1 EUR
SELECT g.name, g.set_name, p.actual_eur, p.predicted_eur, p.ratio
FROM ml.predictions p JOIN gold.cards g USING (card_id)
WHERE p.model_version = 'price-v3' AND p.actual_eur >= 1 AND p.used_in_training
ORDER BY p.ratio DESC LIMIT 10;
```

## Limits of the prototype

- **It can't see the artwork.** Alternate-art and special prints share rarity and stats with
  the normal card. Lost Origin's two Giratina V full arts have the same features, so each is
  predicted from the other's price (€792 alt art predicted at €13, €15 version at €333).
  113 cards share exactly the same features with another card.
  Several of the most extreme "overpriced" cards look like this, or are rare promos such as
  Special Delivery Bidoof (about €1,040).
- **Set era is a hand-written lookup** (`SERIES_YEAR`): TCGdex gives no release date on the card.
- **Short history.** The 7-day median uses whatever snapshots exist: today, 2 days. It gets
  steadier as the ETL runs daily. Price trends are not used as features yet.

# Type classifier (v1)

Given a Pokémon card's game data, predict its energy type (Grass, Water, Fire, … 11 classes).

## What it does

1. **Data:** reads the latest snapshot from `bronze.raw_cards`, one row per card
   (silver doesn't exist yet, so it reads the raw JSON `payload` directly).
   It leaves out **TCG Pocket** cards (the digital game, set ids like `A2`, `B1`, `P-A`):
   bronze keeps them on purpose, but they follow different rules. The handful of
   dual-type cards are skipped too.
2. **Features** (all from the payload):
   - stats: HP, retreat cost, number of attacks and abilities, max and total damage,
     total attack cost, evolution stage;
   - energy in attack costs: how many Grass, Fire, … energies the attacks need;
   - weakness and resistance types.
3. **Split by species:** every card of the same Pokémon goes to either train or test
   (75 / 25). Otherwise the model would just memorise "Turtwig is Grass".
4. **Model:** a random forest (300 trees, class-balanced), compared against a
   baseline that always predicts the most common type.

It is trained three times, dropping the features that nearly give the answer away.

## Results (2026-12-09 snapshot, 1,876 cards)

| Features | Accuracy | Macro-F1 |
|---|---|---|
| Baseline (most common type) | 11.5% | 0.02 |
| All features | 93.2% | 0.84 |
| No weakness / resistance | 85.4% | 0.64 |
| Stats only (no energy costs either) | 9.5% | 0.06 |

What this shows:

- **Attack costs carry the signal.** A card's attacks mostly cost its own energy type,
  so with them the model is right 85–94% of the time.
- **Weakness adds the rest** (Grass is weak to Fire, Water to Lightning, …).
- **Raw stats alone say almost nothing about type.** HP, damage and retreat cost look
  similar across types, so that version is no better than guessing.
- Most remaining mistakes are cards predicted as **Colorless**, which is also the type
  whose attacks use Colorless energy that any card can pay.

## Limits of v1

- **One random split, few test species** (28 Pokémon). Some types barely appear in the
  test set (1 Fire card, no Dragon), so the numbers move a lot with the seed.
  Cross-validation by species would give steadier numbers.
- **Attack and ability text isn't used.** Effects like "the Defending Pokémon is now
  Burned" would help the stats-only version.
- **Reads bronze directly.** Once silver exists, `load_cards` and `card_features`
  should read `silver.cards` instead.
