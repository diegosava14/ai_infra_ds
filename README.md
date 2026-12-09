# Artificial intelligence infrastructures and data management

Pokémon TCG ETL: a Dockerised pipeline that pulls Pokémon trading card data and prices
from the [TCGdex API](https://tcgdex.dev) and loads it into PostgreSQL using a
**medallion architecture** (bronze → silver → gold).

| Stage | Status | What it does |
|---|---|---|
| **Bronze** | ✅ Done | Extracts raw card data from the API, saves it as JSON files and loads it unchanged into Postgres |
| **Silver** | ⏳ Placeholder | Will clean, type and normalise the data (cards, prices per date) |
| **Gold** | ⏳ Placeholder | Will build analytics tables (price evolution, top movers, USD vs EUR) |
| **Viz** | 🚧 Skeleton | Streamlit dashboard at http://localhost:8501, reads the tables above |

## Architecture

```
                 ┌──────────────────────── etl container ────────────────────────┐
TCGdex API  ──►  │  bronze: extract ──► data/bronze/<date>/*.json ──► load       │ ──►  db container
(REST, JSON)     │  silver: (todo)                                               │      (PostgreSQL 16)
                 │  gold:   (todo)                                               │      schemas: bronze, …
                 └───────────────────────────────────────────────────────────────┘
```

- **`etl`**: Python 3.12 image (`etl/Dockerfile`). Dependencies are installed with [uv](https://docs.astral.sh/uv/) from `etl/uv.lock`, so every build gets exactly the same package versions. Runs once and exits.
- **`db`**: official `postgres:16` image. Data is kept in the named volume `pgdata`.
- **`viz`**: Streamlit dashboard (`viz/Dockerfile`). Long-running, published on `localhost:8501`. Read-only: it never writes to the database.
- The ETL and viz wait until Postgres is healthy before starting.

## Data source

- **API:** TCGdex, `https://api.tcgdex.net/v2/en`. Free, no API key needed.
- **Scope:** every card of **Generation 4 Pokémon** (National Pokédex #387–493), configurable via `DEX_RANGE`.
- **No filtering in bronze:** every card the API returns is kept, including cards without prices (e.g. TCG Pocket, a digital game). Silver will decide which cards to use.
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

From the repository root:

```bash
docker compose build          # needed the first time and after code changes
docker compose run --rm etl   # extract Gen 4 + load into Postgres
```

A full Gen 4 run takes about 2 minutes (~1,900 cards, ~2,000 HTTP requests).

### Other ways to run it

```bash
docker compose run --rm -e DEX_RANGE=445 etl              # a single Pokémon (quick test)
docker compose run --rm -e DEX_RANGE=1-493 etl            # Gen 1–4
docker compose run --rm etl --force                       # re-fetch everything for today
docker compose run --rm etl --stages bronze,silver,gold   # run all stages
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

Loading a day replaces that day's rows in a single transaction, so reloading never creates duplicates.

### Reruns

- **Same day:** Pokémon already extracted are skipped (resume after a crash). `--force` re-fetches them.
- **New day:** a new folder and new rows are created. Older days are never modified.
- **Duplicates:** cards featuring two Pokémon (e.g. Tag Team cards) appear once per Pokémon in bronze. Silver will de-duplicate them.

## Dashboard (viz)

```bash
docker compose up -d viz      # starts db + dashboard, then open http://localhost:8501
docker compose logs -f viz    # see its logs
docker compose stop viz       # stop it
```

Tabs:

| Tab | Source | Status |
|---|---|---|
| Pipeline | `bronze.extraction_runs` | ✅ ETL runs, cards and failures |
| Cards | `bronze.raw_cards` (latest snapshot) | ✅ search by name, TCGPlayer holofoil price. Will move to silver |
| Price evolution | `gold.price_evolution` | ⏳ placeholder until gold exists |
| Predictions | `ml.predictions` | ⏳ placeholder until the ML container exists |

Tabs whose table doesn't exist yet show a message instead of failing. The table
names for gold and ML are provisional and must match what those stages create.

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

-- run history
SELECT started_at, dex_range, duration_seconds, cards_fetched, pokemon_failed
FROM bronze.extraction_runs
ORDER BY started_at;
```

## Project structure

```
.
├── docker-compose.yml        # etl + db services, pgdata volume
├── .env.example              # configuration template
├── database/
│   └── bronze.sql            # bronze schema (silver.sql, gold.sql to come)
├── etl/
│   ├── Dockerfile            # installs dependencies with uv from uv.lock
│   ├── pyproject.toml        # dependencies: requests, psycopg
│   ├── uv.lock               # exact pinned versions of every package
│   ├── .python-version       # 3.12 (same as the image)
│   └── src/
│       ├── etl.py            # entry point: runs the stages in order (--stages, --force)
│       ├── clients/
│       │   └── tcgdex.py     # TCGdex API client: retries, delay, pagination
│       ├── common/
│       │   ├── config.py     # settings from environment variables
│       │   └── db.py         # Postgres connection + schema application
│       └── stages/
│           ├── bronze.py     # extract (API → files) + load (files → bronze tables)
│           ├── silver.py     # placeholder
│           └── gold.py       # placeholder
├── viz/
│   ├── Dockerfile            # Streamlit on port 8501, dependencies with uv from uv.lock
│   ├── pyproject.toml        # dependencies: streamlit, psycopg, pandas
│   ├── uv.lock
│   └── src/
│       ├── app.py            # dashboard: one tab per pipeline stage
│       └── db.py             # read-only queries (cached 5 min)
└── data/                     # bronze output (git-ignored)
```

## Next steps

- **Silver:**
  - `silver.cards`, one row per card with typed attributes;
  - `silver.card_prices`, one row per card, market, variant and date;
  - child tables for types, attacks and weaknesses.
- **Gold:** price evolution per card and per set, top movers, USD vs EUR comparison.
- **Scheduling:** run the ETL daily to build the price history.
