# Artificial intelligence infrastructures and data management

Pokémon TCG ETL: a Dockerised pipeline that pulls Pokémon trading card data and prices
from the [TCGdex API](https://tcgdex.dev) (plus Pokémon names from [PokéAPI](https://pokeapi.co))
and loads it into PostgreSQL using a
**medallion architecture** (bronze → silver → gold).

| Stage | Status | What it does |
|---|---|---|
| **Bronze** | ✅ Done | Extracts raw card data from the API, saves it as JSON files and loads it unchanged into Postgres |
| **Silver** | ✅ Done | Turns the raw JSON into clean tables joined by ids: Pokémon, sets, cards, card ↔ Pokémon, prices per day |
| **Gold** | ✅ Done | Three general-purpose materialized views that the dashboard and the model read: cards, price evolution, value per Pokémon |
| **Viz** | ✅ Done | Streamlit dashboard *Sinnoh Card Market* at http://localhost:8501 (Sinnoh is the Generation 4 region), reads gold and the model's output: Pokédex of value, card explorer, stock market, predictions and how it works |

## Questions the dashboard answers

Every tab of the dashboard answers one of the project's questions about Generation 4 Pokémon cards:

| Question | Tab | Source |
|---|---|---|
| 1. Which Pokémon and cards are the most valuable? | Pokédex of value, Card explorer | `gold.pokemon_value`, `gold.cards` |
| 2. Which cards are rising or falling? | Pokémon stock market | `gold.price_evolution` |
| 3. Which cards are over- or under-priced for what they are? | Predictions | `ml.predictions`, `ml.model_runs` (price model) |

Question 2 compares today's price with Cardmarket's own 7- and 30-day averages, so it works without
waiting for weeks of snapshots. A chart of each card's price over the days we saved would only show
a few points so far; it can be added once the ETL has run daily for a while.

## Architecture

```
                 ┌──────────────────────── etl container ────────────────────────┐
TCGdex API  ──►  │  bronze: extract ──► data/bronze/<date>/*.json ──► load       │ ──►  db container
PokéAPI     ──►  │          + Pokédex names (only missing numbers)               │      (PostgreSQL 16)
(REST, JSON)     │  silver: SQL inside Postgres (bronze tables ──► silver)       │      schemas: bronze,
                 │  gold:   materialized views (silver ──► gold)                 │      silver, gold
                 └───────────────────────────────────────────────────────────────┘
```

- **`etl`**: Python 3.12 image (`etl/Dockerfile`). Dependencies are installed with [uv](https://docs.astral.sh/uv/) from `etl/uv.lock`, so every build gets exactly the same package versions. Runs once and exits.
- **`db`**: official `postgres:16` image. Data is kept in the named volume `pgdata`.
- **`model`**: Python 3.12 image (`model/Dockerfile`). Trains the price model on gold and writes `ml.model_runs` and `ml.predictions`. Runs once after the ETL and exits; see [`model/README.md`](model/README.md).
- **`viz`**: Streamlit dashboard (`viz/Dockerfile`). Long-running, published on `localhost:8501`. Read-only: it never writes to the database.
- Every service waits until Postgres is healthy; the model waits for the ETL to finish, and viz for the model.

## Data source

- **API:** TCGdex, `https://api.tcgdex.net/v2/en`. Free, no API key needed.
- **Scope:** every card of **Generation 4 Pokémon** (National Pokédex #387–493), configurable via `DEX_RANGE`.
- **No filtering in bronze:** every card the API returns is kept, including cards without prices (e.g. TCG Pocket, a digital game). Silver will decide which cards to use.
- **Pokémon names:** TCGdex only gives Pokédex numbers (`dexId`), so names come from PokéAPI's `pokemon-species` endpoint.
- **Prices:** each card includes its **current** TCGPlayer (USD) and Cardmarket (EUR) prices. The API keeps no history, so the ETL is meant to run **once a day**. Each run is stored as a separate snapshot, and the history builds up from those.

## Requirements

- Docker Desktop (or another Docker engine with Compose v2)
- Optional, for local development: [uv](https://docs.astral.sh/uv/)

### Managing dependencies

Dependencies live in `etl/pyproject.toml` and are locked in `etl/uv.lock`:

```bash
cd etl
uv add <package>     # add a dependency and update uv.lock
uv sync              # create etl/.venv for your editor (select it as the Python interpreter)
```

After changing dependencies, rebuild the image with `docker compose build`.

## Quick start

From the repository root, **one command** runs the whole pipeline and opens the dashboard:

```bash
docker compose up -d --build   # db -> etl (bronze, silver, gold) -> model -> viz
```

Then open http://localhost:8501. Compose starts the services in order: Postgres first, then the
ETL once Postgres is healthy, then the price model once the ETL **has finished successfully**, then
the dashboard once the model has finished successfully too. If any stage fails, the services after
it are not started; see why with `docker compose logs etl` or `docker compose logs model`.

A full Gen 4 run takes about 2 minutes (~2,200 cards, ~2,300 HTTP requests). Running it again on
the same day only takes seconds: Pokémon already extracted today are skipped.

Prices are a daily snapshot, not live: the dashboard shows the latest day the ETL ran. Run it once
a day to build up the price history.

### Other ways to run it

```bash
docker compose run --rm etl                               # only the pipeline (e.g. the daily update)
docker compose run --rm model                             # the pipeline, then the price model (no dashboard)
docker compose run --rm --no-deps model                   # only the price model, on the data already loaded
docker compose up -d --no-deps viz                        # only the dashboard, with the data already loaded
docker compose run --rm -e DEX_RANGE=445 etl              # a single Pokémon (quick test)
docker compose run --rm -e DEX_RANGE=1-493 etl            # Gen 1–4
docker compose run --rm etl --force                       # re-fetch everything for today
docker compose run --rm etl --stages bronze               # bronze only
docker compose run --rm etl --stages silver,gold          # rebuild from what bronze already has, no API calls
```

### Stopping

```bash
docker compose stop      # stop the database (data kept)
docker compose down      # remove containers (data kept in the pgdata volume)
docker compose down -v   # remove everything, including the database ⚠️
```

## Configuration

Settings are environment variables with sensible defaults. To change them, copy
`.env.example` to `.env` and edit it, or pass `-e VAR=value` to `docker compose run`.

| Variable | Default | Description |
|---|---|---|
| `DEX_RANGE` | `387-493` | Pokédex numbers to extract (`start-end` or a single number) |
| `WORKERS` | `4` | Card detail requests running in parallel |
| `REQUEST_DELAY` | `0.1` | Pause after each request, in seconds |
| `PAGE_SIZE` | `50` | Cards per page when listing a Pokémon's cards |
| `BRONZE_DIR` | `/data/bronze` | Output folder inside the container (`./data/bronze` on the host) |
| `POSTGRES_USER` / `POSTGRES_PASSWORD` / `POSTGRES_DB` | `tcg` / `tcg` / `tcg` | Database credentials |

## Bronze stage

### Extract (API → files)

For each Pokédex number:

1. **List** its cards with `GET /cards?dexId=eq:<n>`, paginated (`pagination:page`, `pagination:itemsPerPage`). The API returns no total count, so pagination stops at the first page with fewer items than the page size.
2. **Fetch** each card's full details with `GET /cards/<id>`. This includes attacks, types, rarity and prices, when the card has them.
3. **Write** one JSON file per Pokémon.

Handling of the API:

- **Retries:** automatic on `429` and `5xx` responses, with exponential backoff, honouring `Retry-After`.
- **Politeness:** a short delay after every request.
- **Failures:** a Pokémon with any failed card is not written, and is listed in the manifest to be retried.

Output, one folder per day:

```
data/bronze/2026-11-30/
  pokemon/0387.json ... 0493.json     # {"_meta": {...}, "cards": [{"fetched_at", "payload"}, ...]}
  _manifest_20261130T191611Z.json     # one per run: duration, counts, failures, HTTP requests
```

`payload` is the API response, unmodified. `_meta`, `fetched_at` and the manifests are lineage and monitoring metadata.

### Load (files → Postgres)

The schema is in [`database/bronze.sql`](database/bronze.sql). The ETL applies it on every run, and it is idempotent.

| Table | Grain | Contents |
|---|---|---|
| `bronze.raw_cards` | one row per card, per Pokémon, per day | `run_date`, `dex_id`, `card_id`, `fetched_at`, `payload` (JSONB), `source_file`, `loaded_at` |
| `bronze.extraction_runs` | one row per ETL run | duration, counts, HTTP requests and the full manifest (JSONB) |
| `bronze.raw_pokemon` | one row per Pokédex number seen in any card | the PokéAPI `pokemon-species` response (JSONB) |

After loading, bronze asks PokéAPI only for the Pokédex numbers not yet in `bronze.raw_pokemon`
(about 112 requests the first time, almost none afterwards). A failed number is logged and retried
on the next run; it never stops the ETL.

Loading a day replaces that day's rows in a single transaction, so reloading never creates duplicates.

### Reruns

- **Same day:** Pokémon already extracted are skipped (resume after a crash). `--force` re-fetches them.
- **New day:** a new folder and new rows are created. Older days are never modified.
- **Duplicates:** cards featuring two Pokémon (e.g. Tag Team cards) appear once per Pokémon in bronze. Silver will de-duplicate them.

## Silver stage

Silver turns the raw JSON into clean, typed tables. The whole transformation is SQL that runs
inside Postgres ([`database/silver_transform.sql`](database/silver_transform.sql)); Python only
starts it. Tables are defined in [`database/silver.sql`](database/silver.sql) and are joined by
ids, never by name. A diagram is in [`docs/silver-diagram.html`](docs/silver-diagram.html) and
the design in [`docs/superpowers/specs/`](docs/superpowers/specs/).

| Table | Grain | Contents | Refresh |
|---|---|---|---|
| `silver.pokemon` | Pokédex number | English name from PokéAPI (NULL until fetched) | every number seen in any card, including other generations on shared cards |
| `silver.sets` | collection | name, card counts, `first_seen` | new collections only |
| `silver.cards` | card | name, set, rarity, HP, types, stage, `cardmarket_id`, `has_price`, `first_seen`, `last_seen` | new cards inserted; existing ones only update `cardmarket_id`, `has_price` and the dates |
| `silver.card_pokemon` | card + Pokémon | which Pokémon a card shows (a Tag Team card has two rows) | with each new card |
| `silver.card_prices` | card + day + market + variant | Cardmarket (EUR): low, trend, avg1, avg7, avg30 · TCGPlayer (USD): low, mid, high, market_price | every run |
| `silver.quality_issues` | day + card + field | every value that failed a quality check, and what was done with it | every run |

- **Cards without price** are kept, with `has_price = false` (e.g. TCG Pocket cards).
- **Duplicates:** a card that shows two Pokémon appears twice in bronze but once in `silver.cards`.
- **Which days:** today, plus any bronze day silver has not processed yet. `--force` reprocesses every day.
- **Reruns:** a day's prices are replaced, never appended twice. Everything runs in one transaction.
- **Not in silver:** attacks, weaknesses, resistances and retreat cost; they stay in bronze's JSON.

### Data quality

Every card is checked on its way from bronze to silver. Nothing is dropped or changed silently:
each problem is a row in `silver.quality_issues` with the original value, the rule and the action.

| Check | Rule | If it fails |
|---|---|---|
| Required fields | card name, set id, set name and at least one valid Pokédex number | the card is rejected for that day |
| Types and ranges | HP is a whole number from 1 to 9999; prices are numbers ≥ 0 | the value becomes NULL, the card stays |
| Currency | Cardmarket in EUR, TCGPlayer in USD | that market's prices are not loaded |
| Image and Cardmarket id | an `https://` URL; a whole number | the value becomes NULL |
| Text | trimmed, repeated spaces collapsed, empty text becomes NULL, as does the rarity `None` (TCGdex's text for cards without a rarity symbol) | normalised, not an issue |
| Whole day | at most 10% of today's cards rejected (once 10 or more are) | the stage fails with a clear message and silver is left untouched |

Rejected cards are not lost: bronze keeps the original payload, so after fixing a rule
`--stages silver,gold --force` processes them again. Casing is kept as the source writes it, because
rarities such as `Rare Holo LV.X` are names, not free text. A price of 0 is valid in silver (the source
uses it for "no sales") and gold reads it as "no data".

```sql
SELECT run_date, field, rule, action, count(*) FROM silver.quality_issues GROUP BY 1, 2, 3, 4;
```

On the snapshots checked so far (9, 11 and 13 December 2026, 2,203 cards each) there were no issues.

### Personal data (GDPR)

The project stores no data about users, buyers or sellers: prices are market aggregates. The only
personal data in the source is the **illustrator's name**, which is public and printed on the card.
No question of the project needs it, so silver and gold leave it out (data minimisation); it exists only
inside bronze's raw payload, which is kept unchanged by design.

## Gold stage

Gold is what the dashboard and the model read, so they never need silver or bronze tables for prices.
Instead of one table per chart there are three general-purpose **materialized views**, defined in
[`database/gold.sql`](database/gold.sql): a new chart is a filter, a sort or a `GROUP BY` over one of them.

| View | Grain | Use it for |
|---|---|---|
| `gold.cards` | card (priced or not) | galleries with images, search, comparing rarities, types or sets, features for a model |
| `gold.price_evolution` | card + day | price over time, biggest movers, USD vs EUR |
| `gold.pokemon_value` | Pokémon + day | most valuable Pokémon and how they change |

- **Why materialized views:** their rows are computed once per ETL run and stored, so the dashboard reads them fast however long the price history gets. Each run rebuilds them from silver in one transaction (that is the refresh), so readers never see a half-built gold, a change to `gold.sql` is picked up on the next run, and a unique index on each view enforces its grain.
- **Freshness:** gold only changes when the gold stage runs. After changing silver by hand or running `--stages silver`, run `--stages gold` too.
- **Reference price:** `price_eur` is Cardmarket's `trend` (normal variant). `price_usd` is TCGPlayer's market price for the cheapest variant. Each stays in its own currency; nothing is converted.
- **Changes (%):** `pct_vs_prev` compares with the previous day *we have* (`prev_date`), which may not be yesterday. `pct_vs_avg7` and `pct_vs_avg30` compare with Cardmarket's own averages, so they work from the first day.
- **Outliers:** `is_outlier` is true when the price is more than double or less than half its 7-day average (a few odd sales distort it, about 4% of cards). Filter them out of rankings.
- **Shared prices:** `is_shared_price` is true when TCGdex links the card to the same Cardmarket product (`cardmarket_id`) as another card, so both show the same euro price, e.g. the Common and the Secret Rare Piplup of Cosmic Eclipse (142 cards, 64 products). The source does not say which card the price belongs to, so they are flagged, not corrected. TCGPlayer links are far more reliable (2 shared products out of 1,736), so `price_usd` is the better price for these cards.
- **Tag Team cards** count for each of their Pokémon in `gold.pokemon_value`, so don't add that view up across Pokémon.
- **Sets:** we only have Gen 4 Pokémon, around 10% of a typical set, so a sum per set is not the value of the set.

Recipes:

```sql
-- price of one card over time
SELECT price_date, price_eur, price_usd FROM gold.price_evolution
WHERE card_id = 'sm10-120' ORDER BY price_date;

-- biggest risers on the latest day
SELECT name, set_name, price_eur, pct_vs_prev FROM gold.price_evolution
WHERE price_date = (SELECT max(price_date) FROM gold.price_evolution)
  AND NOT is_outlier AND price_eur >= 1 AND pct_vs_prev IS NOT NULL
ORDER BY pct_vs_prev DESC LIMIT 10;

-- typical price by rarity
SELECT rarity, count(*), percentile_cont(0.5) WITHIN GROUP (ORDER BY price_eur) AS median_eur
FROM gold.cards WHERE price_eur IS NOT NULL GROUP BY rarity ORDER BY median_eur DESC;

-- price by energy type (types is an array: unnest it)
SELECT type, round(avg(price_eur), 2) FROM gold.cards, unnest(types) AS type GROUP BY type ORDER BY 2 DESC;

-- most valuable Pokémon on the latest day
SELECT pokemon, total_eur, median_eur FROM gold.pokemon_value
WHERE price_date = (SELECT max(price_date) FROM gold.pokemon_value)
ORDER BY total_eur DESC LIMIT 10;
```

## Dashboard (viz)

```bash
docker compose up -d viz      # runs the ETL and the model, then starts the dashboard at http://localhost:8501
docker compose logs -f viz    # see its logs
docker compose stop viz       # stop it
```

The dashboard reads the data **only from gold**, as the medallion architecture requires, plus the
price model's output in the `ml` schema (which the model writes from gold). It never reads bronze or silver. All its
queries are in [`viz/src/db.py`](viz/src/db.py); [`viz/src/app.py`](viz/src/app.py) only draws.

| Tab | Source | Status |
|---|---|---|
| Pokédex of value | `gold.pokemon_value`, `gold.cards`, `gold.price_evolution` | ✅ which Pokémon are worth the most: a grid of all 107 Gen 4 Pokémon, each with its typical (median) or top price and a thumbnail of the matching card, coloured by value tier; *See cards* opens it in the card explorer |
| Card explorer | `gold.cards` | ✅ search a Gen 4 Pokémon, list its cards (most expensive first), click one to see the card image, its prices in EUR and USD and its details |
| Pokémon stock market | `gold.price_evolution` | ✅ top risers and fallers of the latest snapshot: today's Cardmarket price against its 30- or 7-day average, with how many cards rose or fell and the median change |
| Predictions | `ml.predictions`, `ml.model_runs`, `gold.cards` | ✅ what makes a card expensive: how much the price model explains (R² vs rarity alone, share within 2×, typical error), real vs expected price for every card, and the cards whose price rarity and set don't explain. The card explorer also shows the model's expected price |
| How it works | `gold.cards`, `gold.pokemon_value`, `gold.price_evolution` | ✅ the pipeline behind the dashboard for the presentation: one box per stage (sources → bronze → silver → gold → price model → dashboard), live counts of what it has built, and why it's built this way |

- **Search:** a select box you can type in, so it works as a search bar and only offers
  Pokémon that have cards (all 107 Gen 4 Pokémon, #387–493, have at least one).
- **Pokédex of value:** the colour is the Pokémon's quintile (5 groups of ~21), not a fixed € scale,
  because prices are very skewed: most Pokémon have a median under 2 € and a few over 10 €. The *max*
  leaves out prices gold flags as `is_outlier` (Cherrim would be 107 € for a one-off sale instead of
  9.70 €). The thumbnail follows the view: the card priced closest to the median, or the most
  valuable one; always one with an image and a normal price, preferring cards of that Pokémon alone
  so a Tag Team card isn't repeated across tiles. When the card behind the *max* price isn't the
  one shown (10 have no image in TCGdex, 6 are shared with other Pokémon), the tile names it, so the
  price never seems to belong to the wrong card.
- **Predictions:** always the latest run (`ORDER BY trained_at DESC`). The surprise lists leave out
  prices flagged `is_outlier` and cards where neither the real nor the expected price reaches the
  minimum (5 € by default). They aren't buying tips: the model can't see artwork or special
  editions. If the model hasn't run yet, the tab says how to run it instead of failing.
- **Prices shared between cards:** TCGdex links some different cards to the same Cardmarket product,
  so they get the same euro price (e.g. Garchomp and Garchomp & Giratina GX from Unified Minds). gold
  doesn't keep the product id, so viz spots them from gold alone: same five Cardmarket figures (trend,
  low, 1-, 7- and 30-day averages) on the latest day, from 0.25 € up (below that, cent prices
  coincide by chance). Checked against the product ids in bronze: it finds all 109 such cards and no
  other. They are labelled *price shared with another card* in the stock market, the Predictions
  surprises and the card explorer, not hidden. The real fix belongs in silver.
- **Stock market:** it compares with Cardmarket's own averages (`pct_vs_avg30`, `pct_vs_avg7`), which
  come with every snapshot, so it works from the first run. Cards flagged `is_outlier` and cards
  below a minimum price (1 € by default) are left out, as a few cents look like a huge % on cheap cards.
- **Images** are loaded by the browser straight from TCGdex (`image_url` in gold); about 4% of
  cards have none and show a notice instead.
- **Cache:** query results are kept for 5 minutes; *Refresh data* in the sidebar clears them.
- **Theme:** colours are set in [`viz/.streamlit/config.toml`](viz/.streamlit/config.toml) (forest palette, also used for charts).

For development without rebuilding the image (with the db container up):

```bash
cd viz
uv sync
uv run streamlit run src/app.py   # connects to localhost:5432
```

## Querying the database

Postgres is exposed on `localhost:5432`, from this machine only.

| Setting | Value |
|---|---|
| Host / Port | `localhost` / `5432` |
| Database / User / Password | `tcg` / `tcg` / `tcg` |

You can connect with DBeaver, the PostgreSQL extension for VS Code, or `psql`:

```bash
docker compose exec db psql -U tcg -d tcg
```

Example queries:

```sql
-- cards per snapshot
SELECT run_date, count(*) FROM bronze.raw_cards GROUP BY run_date;

-- most valuable Lucario cards (TCGPlayer holofoil market price, USD)
SELECT card_id,
       payload->>'name' AS name,
       (payload->'pricing'->'tcgplayer'->'holofoil'->>'marketPrice')::numeric AS usd
FROM bronze.raw_cards
WHERE dex_id = 448
ORDER BY usd DESC NULLS LAST
LIMIT 5;

-- Lucario's cards with their set and today's prices (silver)
SELECT c.name, s.name AS set, pr.market, pr.variant, pr.currency, pr.trend, pr.market_price
FROM silver.pokemon p
JOIN silver.card_pokemon cp ON cp.dex_id  = p.dex_id
JOIN silver.cards c         ON c.card_id  = cp.card_id
JOIN silver.sets s          ON s.set_id   = c.set_id
JOIN silver.card_prices pr  ON pr.card_id = c.card_id
WHERE p.name = 'Lucario' AND pr.price_date = CURRENT_DATE;

-- the 10 most valuable cards by Cardmarket trend (EUR) on the latest day (silver)
SELECT c.card_id, c.name, pr.trend
FROM silver.card_prices pr
JOIN silver.cards c USING (card_id)
WHERE pr.market = 'cardmarket' AND pr.variant = 'normal'
  AND pr.price_date = (SELECT max(price_date) FROM silver.card_prices)
ORDER BY pr.trend DESC
LIMIT 10;

-- run history
SELECT started_at, dex_range, duration_seconds, cards_fetched, pokemon_failed
FROM bronze.extraction_runs
ORDER BY started_at;
```

## Project structure

```
.
├── docker-compose.yml        # db + etl + model + viz services, pgdata volume
├── .env.example              # configuration template
├── database/
│   ├── bronze.sql            # bronze schema
│   ├── silver.sql            # silver schema
│   ├── silver_transform.sql  # bronze -> silver, SQL run inside Postgres
│   ├── gold.sql              # gold materialized views, built only from silver
│   └── ml.sql                # ml schema: the price model's runs and predictions
├── etl/
│   ├── Dockerfile            # installs dependencies with uv from uv.lock
│   ├── pyproject.toml        # dependencies: requests, psycopg (dev: pytest)
│   ├── uv.lock               # exact pinned versions of every package
│   ├── .python-version       # 3.12 (same as the image)
│   ├── src/
│   │   ├── etl.py            # entry point: runs the stages in order (--stages, --force)
│   │   ├── clients/
│   │   │   ├── tcgdex.py     # TCGdex API client: retries, delay, pagination
│   │   │   └── pokeapi.py    # PokéAPI client: Pokémon names by Pokédex number
│   │   ├── common/
│   │   │   ├── config.py     # settings from environment variables
│   │   │   └── db.py         # Postgres connection + schema application
│   │   └── stages/
│   │       ├── bronze.py     # extract (API → files) + load (files → bronze tables)
│   │       ├── pokedex.py    # bronze follow-up: PokéAPI species for new Pokédex numbers
│   │       ├── silver.py     # runs database/silver_transform.sql in one transaction
│   │       └── gold.py       # rebuilds the gold materialized views and checks their keys
│   └── tests/                # pytest, against a throwaway tcg_test database
├── model/                    # models on the pipeline's data (see model/README.md)
│   ├── Dockerfile            # the `model` service: runs src/price.py after the ETL
│   ├── src/
│   │   ├── price.py          # price model: gold + bronze -> ml.model_runs, ml.predictions
│   │   ├── train.py          # type classifier on bronze
│   │   └── db.py             # Postgres connection
│   └── tests/                # pytest, no database needed
├── viz/
│   ├── Dockerfile            # Streamlit on port 8501, dependencies with uv from uv.lock
│   ├── pyproject.toml        # dependencies: streamlit, psycopg, pandas
│   ├── uv.lock
│   ├── .streamlit/config.toml # theme (project colour palette) and server settings
│   ├── scripts/draw_icon.py     # draws src/favicon.png (the dashboard icon)
│   ├── scripts/install_icon.py  # build step: our tab icon in every format browsers ask for
│   └── src/
│       ├── app.py            # dashboard layout (Pokédex, card explorer, stock market, …)
│       ├── style.css         # custom CSS (Pokédex hover effect, entrance animation)
│       ├── favicon.png       # browser tab icon (a card with a rising price line)
│       └── db.py             # read-only queries on gold (cached 5 min)
├── docs/                     # design docs and the silver diagram
└── data/                     # bronze output (git-ignored)
```

## Tests

The tests need the database container and [uv](https://docs.astral.sh/uv/). They use their own
database, `tcg_test`, so your data is never touched.

```bash
docker compose up -d db
cd etl
uv run pytest
```

| File | Stage | What it checks |
|---|---|---|
| `test_bronze.py` | Bronze (TCGdex) | Pagination, retry settings, raw payload saved unchanged, failed cards, same-day resume, idempotent load |
| `test_pokedex.py` | Bronze (PokéAPI) | Only missing species fetched, failures retried later, stop when PokéAPI is down |
| `test_silver.py` | Silver | De-duplication, price reshaping, typing, images, idempotent reruns |
| `test_gold.py` | Gold | Price rules, outliers, latest prices, per-Pokémon values, one row per key |
| `test_db.py` | Database | Lock timeout setting |

No test calls the real APIs: the HTTP layer is replaced by fake responses.

## Next steps

- **Scheduling:** run the ETL daily to build the price history.
