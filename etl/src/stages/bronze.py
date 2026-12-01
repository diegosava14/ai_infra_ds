"""Bronze stage: extract raw Pokémon card data from the TCGdex API and load it as-is.

Extract, for every Pokédex number in DEX_RANGE:
  1. page through   GET /cards?dexId=eq:<n>   to discover the card ids
  2. drop TCG Pocket cards (digital game, no market prices)
  3. GET /cards/<id> for each card (full card data + current prices)
  4. write the cards, unmodified, to  <BRONZE_DIR>/<run_date>/pokemon/<dex>.json
  5. write a manifest for this invocation: <BRONZE_DIR>/<run_date>/_manifest_<start>.json

Load (into Postgres, schema in database/bronze.sql):
  6. replace that run date's rows in bronze.raw_cards (one row per card per file)
  7. add the run date's manifests to bronze.extraction_runs

Bronze is append-only: every run date gets its own folder and older folders are
never touched (that is how the price history builds up). Rerunning on the same
day resumes: Pokémon whose file already exists are skipped, unless force=True.
"""

import json
import logging
import os
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

from psycopg.types.json import Jsonb

from clients.tcgdex import TCGdexClient
from common import db
from common.config import Settings

log = logging.getLogger("bronze")


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def set_prefix(card_id: str) -> str:
    """'A1-001' -> 'A1', 'P-A-001' -> 'P-A', 'sv03.5-006' -> 'sv03.5'."""
    return card_id.rsplit("-", 1)[0]


def write_json_atomic(data: dict, path: Path) -> None:
    """Write to a temp file and rename, so a half-written file never exists."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


# --------------------------------------------------------------------------- #
# Per-Pokémon extraction
# --------------------------------------------------------------------------- #
def extract_pokemon(
    client: TCGdexClient,
    pool: ThreadPoolExecutor,
    dex_id: int,
    out_path: Path,
    run_date: str,
    page_size: int,
    pocket_sets: set[str],
) -> dict:
    """Extract one Pokémon. Writes its file only if every card was fetched."""
    started = time.monotonic()

    all_ids, page_count = client.list_card_ids(dex_id, page_size)
    pocket_ids = [cid for cid in all_ids if set_prefix(cid) in pocket_sets]
    card_ids = [cid for cid in all_ids if set_prefix(cid) not in pocket_sets]

    def fetch(card_id: str):
        try:
            return card_id, {"fetched_at": utc_now(), "payload": client.card(card_id)}, None
        except Exception as exc:  # recorded below, the run carries on
            return card_id, None, f"{type(exc).__name__}: {exc}"

    cards, failed = [], {}
    for card_id, record, error in pool.map(fetch, card_ids):
        if error:
            failed[card_id] = error
        else:
            cards.append(record)

    result = {
        "dex_id": dex_id,
        "list_page_count": page_count,
        "pocket_excluded": len(pocket_ids),
        "cards_fetched": len(cards),
        "seconds": round(time.monotonic() - started, 2),
    }

    if failed:
        for card_id, error in failed.items():
            log.warning("dex %d: card %s failed: %s", dex_id, card_id, error)
        return {**result, "status": "failed", "failed_cards": failed}

    document = {
        "_meta": {
            "dex_id": dex_id,
            "run_date": run_date,
            "written_at": utc_now(),
            "list_page_count": page_count,
            "card_count": len(cards),
            "pocket_excluded_ids": pocket_ids,
        },
        "cards": cards,
    }
    write_json_atomic(document, out_path)
    return {**result, "status": "written"}


# --------------------------------------------------------------------------- #
# Extract: API -> files
# --------------------------------------------------------------------------- #
def extract(settings: Settings, run_date: str, force: bool = False) -> dict:
    run_dir = settings.bronze_dir / run_date
    pokemon_dir = run_dir / "pokemon"
    pokemon_dir.mkdir(parents=True, exist_ok=True)

    # Leftovers from a crashed run are never valid data
    for leftover in pokemon_dir.glob(".*.tmp"):
        leftover.unlink()

    client = TCGdexClient(settings.request_delay, settings.workers)
    started, t0 = datetime.now(timezone.utc), time.monotonic()

    pocket_sets = client.pocket_set_ids() if settings.exclude_pocket else set()
    log.info(
        "Bronze run %s: %d Pokémon (%s), %d Pocket sets excluded, output %s",
        run_date, len(settings.dex_ids), settings.dex_range, len(pocket_sets), run_dir,
    )

    written = skipped = cards_fetched = pocket_excluded = 0
    failed = []
    with ThreadPoolExecutor(max_workers=settings.workers) as pool:
        for i, dex_id in enumerate(settings.dex_ids, 1):
            out_path = pokemon_dir / f"{dex_id:04d}.json"
            prefix = f"[{i}/{len(settings.dex_ids)}] dex {dex_id}"

            if out_path.exists() and not force:
                log.info("%s: already extracted today, skipping", prefix)
                skipped += 1
                continue

            try:
                result = extract_pokemon(
                    client, pool, dex_id, out_path, run_date, settings.page_size, pocket_sets
                )
            except Exception as exc:  # e.g. a list page failed after all retries
                log.error("%s: failed: %s", prefix, exc)
                failed.append({"dex_id": dex_id, "error": f"{type(exc).__name__}: {exc}"})
                continue

            log.info(
                "%s: %s, %d cards (%d Pocket excluded, %d pages) in %.1fs",
                prefix, result["status"], result["cards_fetched"], result["pocket_excluded"],
                result["list_page_count"], result["seconds"],
            )
            if result["status"] == "written":
                written += 1
                cards_fetched += result["cards_fetched"]
                pocket_excluded += result["pocket_excluded"]
            else:
                failed.append({"dex_id": dex_id, "failed_cards": result["failed_cards"]})

    summary = {
        "stage": "bronze",
        "run_date": run_date,
        "dex_range": settings.dex_range,
        "started_at": started.isoformat(timespec="seconds"),
        "finished_at": utc_now(),
        "duration_seconds": round(time.monotonic() - t0, 1),
        "pokemon_written": written,
        "pokemon_skipped": skipped,
        "pokemon_failed": len(failed),
        "cards_fetched": cards_fetched,
        "pocket_cards_excluded": pocket_excluded,
        "http_requests": client.requests_made,
        "failed": failed,
    }
    # One manifest per invocation, so a same-day resume doesn't overwrite the first run's numbers
    write_json_atomic(summary, run_dir / f"_manifest_{started:%Y%m%dT%H%M%SZ}.json")
    return summary


# --------------------------------------------------------------------------- #
# Load: files -> Postgres (bronze schema)
# --------------------------------------------------------------------------- #
INSERT_CARD = """
    INSERT INTO bronze.raw_cards (run_date, dex_id, card_id, fetched_at, payload, source_file)
    VALUES (%s, %s, %s, %s, %s, %s)
"""

INSERT_RUN = """
    INSERT INTO bronze.extraction_runs (
        started_at, run_date, finished_at, dex_range, duration_seconds,
        pokemon_written, pokemon_skipped, pokemon_failed, cards_fetched,
        pocket_cards_excluded, http_requests, manifest, source_file
    )
    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
    ON CONFLICT (started_at) DO NOTHING
"""


def load(settings: Settings, run_date: str) -> dict:
    """Load every file of one run date into the bronze tables.

    Cards: that date's rows are deleted and re-inserted in one transaction, so
    loading the same date twice never creates duplicates.
    Runs: each manifest is inserted once (ON CONFLICT DO NOTHING).
    """
    run_dir = settings.bronze_dir / run_date

    card_rows = []
    for path in sorted((run_dir / "pokemon").glob("*.json")):
        document = json.loads(path.read_text(encoding="utf-8"))
        source_file = str(path.relative_to(settings.bronze_dir))
        for card in document["cards"]:
            card_rows.append((
                run_date,
                document["_meta"]["dex_id"],
                card["payload"]["id"],
                card["fetched_at"],
                Jsonb(card["payload"]),
                source_file,
            ))

    run_rows = []
    for path in sorted(run_dir.glob("_manifest*.json")):
        m = json.loads(path.read_text(encoding="utf-8"))
        run_rows.append((
            m["started_at"], m["run_date"], m["finished_at"], m["dex_range"], m["duration_seconds"],
            m["pokemon_written"], m["pokemon_skipped"], m["pokemon_failed"], m["cards_fetched"],
            m["pocket_cards_excluded"], m["http_requests"], Jsonb(m),
            str(path.relative_to(settings.bronze_dir)),
        ))

    with db.connect(settings) as conn:
        db.apply_schema(conn, settings, "bronze.sql")
        with conn.transaction(), conn.cursor() as cur:
            cur.execute("DELETE FROM bronze.raw_cards WHERE run_date = %s", (run_date,))
            deleted = cur.rowcount
            cur.executemany(INSERT_CARD, card_rows)
            for row in run_rows:
                cur.execute(INSERT_RUN, row)

    log.info(
        "Loaded %s: %d card rows into bronze.raw_cards (replaced %d), %d manifest(s) checked",
        run_date, len(card_rows), deleted, len(run_rows),
    )
    return {"rows_loaded": len(card_rows), "rows_replaced": deleted, "manifests": len(run_rows)}


# --------------------------------------------------------------------------- #
# Stage entry point
# --------------------------------------------------------------------------- #
def run(settings: Settings, run_date: str, force: bool = False) -> dict:
    """Bronze = extract (API -> files) + load (files -> bronze tables)."""
    summary = extract(settings, run_date, force=force)
    summary.update(load(settings, run_date))
    return summary
