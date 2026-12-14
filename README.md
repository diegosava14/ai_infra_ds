# Artificial intelligence infrastructures and data management

Pokémon TCG ETL is a Dockerised pipeline that follows the trading cards of the Generation 4 Pokémon.
It pulls card data and prices from the [TCGdex API](https://tcgdex.dev), adds Pokémon names from
[PokéAPI](https://pokeapi.co), and loads everything into PostgreSQL in three layers, following a
**medallion architecture** (bronze → silver → gold). A price model and a Streamlit dashboard,
*Sinnoh Card Market*, sit on top of gold. Sinnoh is the Generation 4 region, hence the name.

| Stage | What it does |
|---|---|
| **Bronze** | Extracts raw card data from the API, saves it as JSON files and loads it unchanged into Postgres |
| **Silver** | Turns the raw JSON into clean tables joined by ids: Pokémon, sets, cards, card ↔ Pokémon, prices per day, plus every quality issue found |
| **Gold** | Three general-purpose materialized views that the dashboard and the model read: cards, price evolution, value per Pokémon |
| **Viz** | Streamlit dashboard *Sinnoh Card Market* at http://localhost:8501, which reads gold and the model's output: Pokédex of value, card explorer, stock market, predictions and how it works |

The rest of this README follows the data. It starts with the questions the project answers, then
explains how to run the pipeline, walks through each layer from bronze to the dashboard, and ends
with how to query the database, how the repository is organised and how to run the tests.

## Questions the dashboard answers

The project asks what the cards of the Generation 4 Pokémon are worth and where their prices are
going. Each tab of the dashboard answers one part of that question:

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
                 │  gold:   materialized views (silver ──► gold)                 │      silver, gold, ml
                 └───────────────────────────────────────────────────────────────┘
                                                 │
                                                 ▼
                 model container: gold + bronze game data ──► ml.model_runs, ml.predictions
                                                 │
                                                 ▼
                 viz container: reads gold and ml ──► dashboard at http://localhost:8501
```

The pipeline runs as four Docker Compose services. The `etl` service is a Python 3.12 image
(`etl/Dockerfile`) that runs once and exits. Its dependencies are installed with
[uv](https://docs.astral.sh/uv/) from `etl/uv.lock`, so every build gets exactly the same package
versions. The database is the official `postgres:16` image in the `db` service, and its data is kept
in the named volume `pgdata`.

After the ETL, the `model` service (also Python 3.12, `model/Dockerfile`) trains the price model on
gold, writes `ml.model_runs` and `ml.predictions`, and exits; [`model/README.md`](model/README.md)
describes it. Last comes `viz`, the Streamlit dashboard (`viz/Dockerfile`). It is the only
long-running service, published on `localhost:8501`, and it is read-only: it never writes to the
database.

Every service waits until Postgres is healthy. On top of that, the model waits for the ETL to
finish, and viz waits for the model.

## Data source

The data comes from TCGdex, at `https://api.tcgdex.net/v2/en`, which is free and needs no API key.
The scope is every card of the **Generation 4 Pokémon** (National Pokédex #387–493), and `DEX_RANGE`
changes it.

Bronze keeps every card the API returns, including cards without prices (e.g. TCG Pocket, a digital
game); deciding which cards to use is silver's job. TCGdex only gives Pokédex numbers (`dexId`), so
the Pokémon names come from PokéAPI's `pokemon-species` endpoint.

Each card includes its **current** TCGPlayer (USD) and Cardmarket (EUR) prices. The API keeps no
history, so the ETL is meant to run **once a day**: each run is stored as a separate snapshot, and
the history builds up from those.

## Running the pipeline

### Requirements

You need Docker Desktop (or another Docker engine with Compose v2) and an internet connection, since
the ETL calls the APIs. Ports 5432 (Postgres) and 8501 (dashboard) must be free on your machine; if
you already run a local Postgres, stop it first. For local development,
[uv](https://docs.astral.sh/uv/) is also useful, though optional.

The ETL's dependencies live in `etl/pyproject.toml` and are locked in `etl/uv.lock`:

```bash
cd etl
uv add <package>     # add a dependency and update uv.lock
uv sync              # create etl/.venv for your editor (select it as the Python interpreter)
```

After changing dependencies, rebuild the image with `docker compose build`.

### Quick start

Clone the repository at the delivered version:

```bash
git clone https://github.com/diegosava14/ai_infra_ds.git
cd ai_infra_ds
git checkout v1.0
```

From the repository root, **one command** runs the whole pipeline and starts the dashboard. No
configuration is needed, since every setting has a default (see [Configuration](#configuration)):

```bash
docker compose up -d --build   # db -> etl (bronze, silver, gold) -> model -> viz
```

Then open http://localhost:8501. Compose starts the services in order: Postgres first, then the
ETL once Postgres is healthy, then the price model once the ETL **has finished successfully**, and
finally the dashboard once the model has finished successfully too. If any stage fails, the services
after it are not started, and `docker compose logs etl` or `docker compose logs model` shows why.

A full Gen 4 run takes about 2 minutes (~2,200 cards, ~2,300 HTTP requests). Running it again on
the same day only takes seconds, because Pokémon already extracted today are skipped.

The data is not in the repository: the first run downloads it from the APIs into `data/bronze/`.
Prices are a daily snapshot, not live, so yours will be those of the day you run it and the counts
will differ slightly from ours. The dashboard shows the latest day the ETL ran, and running it once
a day builds up the price history.

### Other ways to run it

Each part of the pipeline can also run on its own:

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
docker compose stop      # stop every service (data kept)
docker compose down      # remove containers (data kept in the pgdata volume)
docker compose down -v   # remove everything, including the database ⚠️
```

### Configuration

Settings are environment variables with sensible defaults. To change them, copy `.env.example` to
`.env` and edit it, or pass `-e VAR=value` to `docker compose run`.

| Variable | Default | Description |
|---|---|---|
| `DEX_RANGE` | `387-493` | Pokédex numbers to extract (`start-end` or a single number) |
| `WORKERS` | `4` | Card detail requests running in parallel |
| `REQUEST_DELAY` | `0.1` | Pause after each request, in seconds |
| `PAGE_SIZE` | `50` | Cards per page when listing a Pokémon's cards |
| `BRONZE_DIR` | `/data/bronze` | Output folder inside the container (`./data/bronze` on the host) |
| `POSTGRES_USER` / `POSTGRES_PASSWORD` / `POSTGRES_DB` | `tcg` / `tcg` / `tcg` | Database credentials |

## Bronze stage

Bronze is the raw layer: it saves what the API sent, exactly as it arrived, so that silver and gold
can always be rebuilt without calling the API again.

### Extract (API → files)

For each Pokédex number, the ETL does three things:

1. **List** its cards with `GET /cards?dexId=eq:<n>`, paginated (`pagination:page`, `pagination:itemsPerPage`). The API returns no total count, so pagination stops at the first page with fewer items than the page size.
2. **Fetch** each card's full details with `GET /cards/<id>`. This includes attacks, types, rarity and prices, when the card has them.
3. **Write** one JSON file per Pokémon.

Requests that get a `429` or `5xx` response are retried automatically with exponential backoff,
honouring `Retry-After`, and a short delay after every request keeps the load on the API low. If any
card of a Pokémon fails, that Pokémon's file is not written; it is listed in the manifest instead, to
be retried.

Each day gets its own folder:

```
data/bronze/2026-11-30/
  pokemon/0387.json ... 0493.json     # {"_meta": {...}, "cards": [{"fetched_at", "payload"}, ...]}
  _manifest_20261130T191611Z.json     # one per run: duration, counts, failures, HTTP requests
```

`payload` is the API response, unmodified. `_meta`, `fetched_at` and the manifests are lineage and
monitoring metadata.

### Load (files → Postgres)

The schema is in [`database/bronze.sql`](database/bronze.sql). The ETL applies it on every run, and
applying it is idempotent.

| Table | Grain | Contents |
|---|---|---|
| `bronze.raw_cards` | one row per card, per Pokémon, per day | `run_date`, `dex_id`, `card_id`, `fetched_at`, `payload` (JSONB), `source_file`, `loaded_at` |
| `bronze.extraction_runs` | one row per ETL run | duration, counts, HTTP requests and the full manifest (JSONB) |
| `bronze.raw_pokemon` | one row per Pokédex number seen in any card | the PokéAPI `pokemon-species` response (JSONB) |

Once the cards are loaded, bronze asks PokéAPI only for the Pokédex numbers not yet in
`bronze.raw_pokemon` (about 112 requests the first time, almost none afterwards). A failed number is
logged and retried on the next run; it never stops the ETL.

Loading a day replaces that day's rows in a single transaction, so reloading never creates duplicates.

### Reruns

On the same day, Pokémon already extracted are skipped, which also lets a crashed run resume where
it stopped; `--force` re-fetches them. A new day creates a new folder and new rows, and older days
are never modified. Cards featuring two Pokémon (e.g. Tag Team cards) appear once per Pokémon in
bronze; silver de-duplicates them.

## Silver stage

Silver turns the raw JSON into clean, typed tables. The whole transformation is SQL that runs
inside Postgres ([`database/silver_transform.sql`](database/silver_transform.sql)); Python only
starts it. The tables are defined in [`database/silver.sql`](database/silver.sql) and are joined by
ids, never by name.

| Table | Grain | Contents | Refresh |
|---|---|---|---|
| `silver.pokemon` | Pokédex number | English name from PokéAPI (NULL until fetched) | every number seen in any card, including other generations on shared cards |
| `silver.sets` | collection | name, card counts, `first_seen` | new collections only |
| `silver.cards` | card | name, set, rarity, HP, types, stage, `cardmarket_id`, `has_price`, `first_seen`, `last_seen` | new cards inserted; existing ones only update `cardmarket_id`, `has_price` and the dates |
| `silver.card_pokemon` | card + Pokémon | which Pokémon a card shows (a Tag Team card has two rows) | with each new card |
| `silver.card_prices` | card + day + market + variant | Cardmarket (EUR): low, trend, avg1, avg7, avg30 · TCGPlayer (USD): low, mid, high, market_price | every run |
| `silver.quality_issues` | day + card + field | every value that failed a quality check, and what was done with it | every run |

Cards without a price are kept, with `has_price = false` (e.g. TCG Pocket cards). A card that shows
two Pokémon appears twice in bronze but only once in `silver.cards`.

Each run processes today plus any bronze day silver has not processed yet, and `--force`
reprocesses every day. A day's prices are replaced, never appended twice, and everything runs in one
transaction. Attacks, weaknesses, resistances and retreat cost are not in silver; they stay in
bronze's JSON.

### Data quality

Every card is checked on its way from bronze to silver, and nothing is dropped or changed silently:
each problem becomes a row in `silver.quality_issues` with the original value, the rule and the
action taken.

| Check | Rule | If it fails |
|---|---|---|
| Required fields | card name, set id, set name and at least one valid Pokédex number | the card is rejected for that day |
| Types and ranges | HP is a whole number from 1 to 9999; prices are numbers ≥ 0 | the value becomes NULL, the card stays |
| Currency | Cardmarket in EUR, TCGPlayer in USD | that market's prices are not loaded |
| Image and Cardmarket id | an `https://` URL; a whole number | the value becomes NULL |
| Text | trimmed, repeated spaces collapsed, empty text becomes NULL, as does the rarity `None` (TCGdex's text for cards without a rarity symbol) | normalised, not an issue |
| Whole day | at most 10% of today's cards rejected (once 10 or more are) | the stage fails with a clear message and silver is left untouched |

Rejected cards are not lost. Bronze keeps the original payload, so after fixing a rule,
`--stages silver,gold --force` processes them again. Casing is kept as the source writes it, because
rarities such as `Rare Holo LV.X` are names, not free text. A price of 0 is valid in silver (the
source uses it for "no sales"), and gold reads it as "no data".

```sql
SELECT run_date, field, rule, action, count(*) FROM silver.quality_issues GROUP BY 1, 2, 3, 4;
```

On the snapshots checked so far (9, 11 and 13 December 2026, 2,203 cards each) there were no issues.

### Personal data (GDPR)

The project stores no data about users, buyers or sellers, since prices are market aggregates. The
only personal data in the source is the **illustrator's name**, which is public and printed on the
card. No question of the project needs it, so silver and gold leave it out (data minimisation). It
exists only inside bronze's raw payload, which is kept unchanged by design.

## Gold stage

Gold is the layer the dashboard and the model read, so neither of them needs silver or bronze
tables for prices. Instead of one table per chart, gold has three general-purpose **materialized
views**, defined in [`database/gold.sql`](database/gold.sql). A new chart is a filter, a sort or a
`GROUP BY` over one of them.

| View | Grain | Use it for |
|---|---|---|
| `gold.cards` | card (priced or not) | galleries with images, search, comparing rarities, types or sets, features for a model |
| `gold.price_evolution` | card + day | price over time, biggest movers, USD vs EUR |
| `gold.pokemon_value` | Pokémon + day | most valuable Pokémon and how they change |

We chose materialized views because their rows are computed once per ETL run and stored, so the
dashboard reads them fast however long the price history gets. Each run rebuilds them from silver in
one transaction (that is the refresh). Readers therefore never see a half-built gold, a change to
`gold.sql` is picked up on the next run, and a unique index on each view enforces its grain. The
flip side is that gold only changes when the gold stage runs: after changing silver by hand or
running `--stages silver`, run `--stages gold` too.

A few rules decide what the numbers in gold mean:

- **Reference price:** `price_eur` is Cardmarket's `trend` (normal variant). `price_usd` is TCGPlayer's market price for the cheapest variant. Each stays in its own currency; nothing is converted.
- **Changes (%):** `pct_vs_prev` compares with the previous day *we have* (`prev_date`), which may not be yesterday. `pct_vs_avg7` and `pct_vs_avg30` compare with Cardmarket's own averages, so they work from the first day.
- **Outliers:** `is_outlier` is true when the price is more than double or less than half its 7-day average (a few odd sales distort it, about 4% of cards). Filter them out of rankings.
- **Shared prices:** `is_shared_price` is true when TCGdex links the card to the same Cardmarket product (`cardmarket_id`) as another card, so both show the same euro price, e.g. the Common and the Secret Rare Piplup of Cosmic Eclipse (142 cards, 64 products). The source does not say which card the price belongs to, so they are flagged, not corrected. TCGPlayer links are far more reliable (2 shared products out of 1,736), so `price_usd` is the better price for these cards.
- **Tag Team cards** count for each of their Pokémon in `gold.pokemon_value`, so don't add that view up across Pokémon.
- **Sets:** we only have Gen 4 Pokémon, around 10% of a typical set, so a sum per set is not the value of the set.

Some queries that show how to use the views:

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

## Price model

Between gold and the dashboard, the `model` service learns what a card should cost from what it is,
and compares that with its real price. It reads gold (plus some game data from bronze), writes its
runs to `ml.model_runs` and its predictions to `ml.predictions`, and the dashboard's Predictions tab
shows the result. How it works, how to run it on its own and how it is evaluated are in
[`model/README.md`](model/README.md).

## Dashboard (viz)

```bash
docker compose up -d viz      # runs the ETL and the model, then starts the dashboard at http://localhost:8501
docker compose logs -f viz    # see its logs
docker compose stop viz       # stop it
```

As the medallion architecture requires, the dashboard reads the data **only from gold**, plus the
price model's output in the `ml` schema (which the model container writes). It never reads bronze or
silver. All its queries are in [`viz/src/db.py`](viz/src/db.py), and [`viz/src/app.py`](viz/src/app.py)
only draws.

| Tab | Source | What it shows |
|---|---|---|
| Pokédex of value | `gold.pokemon_value`, `gold.cards`, `gold.price_evolution` | which Pokémon are worth the most: a grid of all 107 Gen 4 Pokémon, each with its typical (median) or top price and a thumbnail of the matching card, coloured by value tier; *See cards* opens it in the card explorer |
| Card explorer | `gold.cards`, `gold.price_evolution`, `ml.predictions` | search a Gen 4 Pokémon, list its cards (most expensive first), click one to see the card image, its prices in EUR and USD and its details |
| Pokémon stock market | `gold.price_evolution` | top risers and fallers of the latest snapshot: today's Cardmarket price against its 30- or 7-day average, with how many cards rose or fell and the median change |
| Predictions | `ml.predictions`, `ml.model_runs`, `gold.cards` | what makes a card expensive: how much the price model explains (R² vs rarity alone, share within 2×, typical error), real vs expected price for every card, and the cards whose price rarity and set don't explain. The card explorer also shows the model's expected price |
| How it works | `gold.cards`, `gold.pokemon_value`, `gold.price_evolution` | the pipeline behind the dashboard for the presentation: one box per stage (sources → bronze → silver → gold → price model → dashboard), live counts of what it has built, and why it's built this way |

The card explorer's search is a select box you can type in, so it works as a search bar and only
offers Pokémon that have cards (all 107 Gen 4 Pokémon, #387–493, have at least one).

In the Pokédex of value, the colour is the Pokémon's quintile (5 groups of ~21), not a fixed € scale,
because prices are very skewed: most Pokémon have a median under 2 € and a few over 10 €. The *max*
leaves out prices gold flags as `is_outlier` (Cherrim would be 107 € for a one-off sale instead of
9.70 €). The thumbnail follows the view: the card priced closest to the median, or the most valuable
one. It is always one with an image and a normal price, preferring cards of that Pokémon alone so a
Tag Team card isn't repeated across tiles. When the card behind the *max* price isn't the one shown
(10 have no image in TCGdex, 6 are shared with other Pokémon), the tile names it, so the price never
seems to belong to the wrong card.

The stock market compares with Cardmarket's own averages (`pct_vs_avg30`, `pct_vs_avg7`), which come
with every snapshot, so it works from the first run. It leaves out cards flagged `is_outlier` and
cards below a minimum price (1 € by default), as a few cents look like a huge % on cheap cards.

Predictions always shows the latest run (`ORDER BY trained_at DESC`). Its surprise lists leave out
prices flagged `is_outlier` and cards where neither the real nor the expected price reaches the
minimum (5 € by default). They aren't buying tips, since the model can't see artwork or special
editions. If the model hasn't run yet, the tab says how to run it instead of failing.

Some prices are shared between cards: TCGdex links a few different cards to the same Cardmarket
product, so they get the same euro price (e.g. Garchomp and Garchomp & Giratina GX from Unified
Minds). Gold flags them with `is_shared_price` and keeps the product id (`cardmarket_id`), so viz
names the other card(s) behind each shared price. Instead of hiding them, the stock market, the
Predictions surprises and the card explorer label them *price shared with another card*.

The browser loads card images straight from TCGdex (`image_url` in gold); about 4% of cards have none
and show a notice instead. Query results are cached for 5 minutes, and *Refresh data* in the sidebar
clears them. The colours are set in [`viz/.streamlit/config.toml`](viz/.streamlit/config.toml): the
slides' palette (Pokédex red, ink and paper), also used for charts.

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

A few queries to start with, from bronze to silver:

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

-- Lucario's cards with their set and latest prices (silver)
SELECT c.name, s.name AS set, pr.market, pr.variant, pr.currency, pr.trend, pr.market_price
FROM silver.pokemon p
JOIN silver.card_pokemon cp ON cp.dex_id  = p.dex_id
JOIN silver.cards c         ON c.card_id  = cp.card_id
JOIN silver.sets s          ON s.set_id   = c.set_id
JOIN silver.card_prices pr  ON pr.card_id = c.card_id
WHERE p.name = 'Lucario' AND pr.price_date = (SELECT max(price_date) FROM silver.card_prices);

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

Each part of the pipeline has its own folder: the SQL of every layer in `database/`, the ETL in
`etl/`, the models in `model/` and the dashboard in `viz/`.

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
│   ├── pyproject.toml        # dependencies: streamlit, psycopg, pandas, altair (dev: pytest)
│   ├── uv.lock
│   ├── .streamlit/config.toml # theme (project colour palette) and server settings
│   ├── scripts/draw_icon.py     # draws src/favicon.png (the dashboard icon)
│   ├── scripts/install_icon.py  # build step: our tab icon in every format browsers ask for
│   ├── src/
│   │   ├── app.py            # dashboard layout (Pokédex, card explorer, stock market, …)
│   │   ├── style.css         # custom CSS (Pokédex hover effect, entrance animation)
│   │   ├── favicon.png       # browser tab icon (a card with a rising price line)
│   │   ├── helpers.py        # display helpers (badges, "–" for missing values, value tiers)
│   │   └── db.py             # read-only queries on gold (cached 5 min)
│   └── tests/                # pytest, no database needed
└── data/                     # bronze output (git-ignored)
```

## Tests

Every stage has its own tests, and none of them calls the real APIs: where a test needs one, the
HTTP layer is replaced by fake responses.

The ETL tests need the database container and [uv](https://docs.astral.sh/uv/). They use their own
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
| `test_silver_quality.py` | Silver | Quality checks: text normalised, cards without a required field rejected, bad values set to NULL, prices in the wrong currency not loaded, issues not duplicated on reruns, the stage stopped when too many cards are rejected |
| `test_gold.py` | Gold | Price rules, outliers, latest prices, per-Pokémon values, one row per key |
| `test_db.py` | Database | Lock timeout setting |
| `test_harness.py` | Test setup | The helper that inserts fake bronze cards works |

The model and the dashboard need neither the database nor Docker for their tests:

```bash
cd model
uv run pytest
cd ../viz
uv run pytest
```

| File | Stage | What it checks |
|---|---|---|
| `model/tests/test_price.py` | Price model | Damage parsing, set series, card features, outliers left out unless the USD price confirms them, valuation thresholds, cards missing from bronze kept, duplicate cards rejected, the evaluation metrics |
| `model/tests/test_train.py` | Type classifier | TCG Pocket sets recognised, card features, Pocket and dual-type cards left out |
| `viz/tests/test_helpers.py` | Visualization | Missing values shown as "–" (including TCGdex's "None" rarity), HTML escaping, the ▲/▼ and ×/÷ badges and their colours, the Pokédex value tiers |

## Next steps

- **Schedule the daily run.** It is started by hand today, and a day the ETL does not run is lost,
  since the API keeps no history.
- **Add more generations.** Only `DEX_RANGE` changes (for example `1-493` for Gen 1 to 4).
- **Chart each card's price** once the ETL has run daily for a few weeks; with three snapshots the
  lines are still flat.
- **Improve the price model:** leave cards with a shared Cardmarket price out of training, and
  predict how prices move, not only what a card should cost.
